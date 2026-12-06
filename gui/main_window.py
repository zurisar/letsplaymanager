import sys
import logging
import os
import re
import shutil
import webbrowser
import math
import subprocess
import webbrowser

from PyQt6.QtCore import Qt, QRect
from PyQt6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QTableWidget, QTableWidgetItem,
                             QComboBox, QLabel, QHeaderView, QInputDialog, 
                             QLineEdit, QMessageBox, QMenu, QDialog, QCheckBox,
                             QMenu, QMenuBar, QApplication)
from PyQt6.QtGui import (QColor, QAction, QIcon)

# --- НАШИ МОДУЛИ ---
from core.config import _, load_config, save_config, load_language, APP_VERSION, BASE_DIR, get_color, open_path, set_content_mode
from core.ffmpeg_worker import FFmpegWorker, FileMoveWorker, get_tool_path
from core.update_checker import UpdateCheckerThread
from core.profile_manager import ProfileManager
from core.templates import TemplateManager
from core.deletion_manager import DeletionManager, DeleteMode
from core.plugin_manager import (
    SandboxedFS, SafeDBFacade, PluginUIHooks, PluginEventBus, AppContext, PluginManager
)
from core.transcoder import TranscodeQueueManager

from database import (
    add_game, get_games, add_episode_if_not_exists, add_planned_episode,
    get_episodes, get_episodes_full, get_uploads, toggle_upload, update_episode_metadata,
    get_videohostings, update_episode_custom_title, get_upload_url,
    update_game_ai_url, update_episode_publish_date, update_upload_url,
    mark_episode_deleted, delete_game_full, update_game, check_unpublished_shorts,
    is_game_archived, update_episode_metadata_full, get_episode_metadata,
    get_game_playlists, update_game_playlists, refresh_published_statuses, APP_DATA_DIR,
    IS_SANDBOX
)

# --- ОКНА (ДИАЛОГИ) ---
from gui.dialogs.settings_dialog import SettingsDialog
from gui.dialogs.about_dialog import AboutDialog
from gui.dialogs.progress_dialog import ProgressDialog
from gui.dialogs.calendar_dialog import CalendarDialog
from gui.dialogs.game_dialog import GameDialog
from gui.dialogs.add_episode_dialog import AddEpisodeDialog
from gui.dialogs.compress_dialog import CompressDialog
from gui.shorts_manager import ShortsManagerDialog
from gui.dialogs.shorts_cutter_dialog import ShortsCutterDialog
from gui.dialogs.schedule_dialog import ScheduleDialog
from gui.dialogs.select_episode_dialog import SelectEpisodeDialog
from gui.dialogs.profile_settings_dialog import ProfileSettingsDialog
from gui.dialogs.episode_metadata_dialog import EpisodeMetadataDialog
from gui.dialogs.plugins_dialog import PluginsDialog
from gui.dialogs.transcoder_dialog import TranscoderDialog

# --- ВИДЖЕТЫ ---
from gui.widgets.episodes_table import EpisodesTableWidget

class LetsPlayManager(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config = load_config()

        # --- ИНИЦИАЛИЗАЦИЯ МЕНЕДЖЕРА ПРОФИЛЕЙ ---
        self.pm = ProfileManager()

        # ЗАГРУЖАЕМ ЯЗЫК
        load_language(self.config.get("language", "ru_ru"))
        
        # Настройки самого окна
        title_suffix = " [SANDBOX]" if IS_SANDBOX else ""
        self.setWindowTitle(f"{_('app_title')}{title_suffix}")
        self.setMinimumSize(1280, 720)
        self._restore_window_geometry()

        icon_path = os.path.join(BASE_DIR, "assets", "icon.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        # Инициализация плагинов
        allowed_roots = [
            self.config.get("renders_folder", ""),
            self.config.get("recordings_folder", ""),
        ]
        self.plugin_ctx = AppContext(
            fs=SandboxedFS(allowed_roots),
            db=SafeDBFacade(),
            ui=PluginUIHooks(self),
            events=PluginEventBus(),
            translate=_,
            config=self.config,
        )
        self.plugin_manager = PluginManager(self.plugin_ctx, APP_DATA_DIR)
        self.plugin_manager.discover_and_load()

        # Центральный виджет (основа окна)
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        # Главный вертикальный слой (все элементы будут идти сверху вниз)
        main_layout = QVBoxLayout(central_widget)

        # Инициализируем верхнее меню
        self.setup_menu()

        # --- 1. Верхняя панель (Выбор игры) ---
        # Горизонтальный слой (элементы идут слева направо)
        top_panel = QHBoxLayout()

        self.select_game_lbl = QLabel(_("lbl_select_game"))
        top_panel.addWidget(self.select_game_lbl)

        # Выпадающий список (теперь без заглушек)
        self.game_selector = QComboBox()
        self.game_selector.currentIndexChanged.connect(self.update_table)
        #self.game_selector.resize(600, 50)
        self.game_selector.setMinimumWidth(600) # Переключить на этот вариант если размер будет уезжать
        top_panel.addWidget(self.game_selector)

        self.add_game_btn = QPushButton(_("btn_add_game"))
        # Привязываем нажатие кнопки к нашей новой функции
        self.add_game_btn.clicked.connect(self.add_new_game) 
        top_panel.addWidget(self.add_game_btn)

        # --- НОВАЯ КНОПКА РЕДАКТИРОВАНИЯ ---
        self.edit_game_btn = QPushButton(f"✏ {_('btn_edit')}")
        self.edit_game_btn.clicked.connect(self.edit_current_game)
        top_panel.addWidget(self.edit_game_btn)
        # -----------------------------------

        # --- НОВАЯ КНОПКА УДАЛЕНИЯ ---
        self.delete_game_btn = QPushButton(f"🗑 {_('btn_delete_game')}")
        self.delete_game_btn.setStyleSheet("color: #c0392b; font-weight: bold;") # Сделаем её красной для привлечения внимания
        self.delete_game_btn.clicked.connect(self.delete_current_game)
        top_panel.addWidget(self.delete_game_btn)
        # -----------------------------

        # Пружина, которая прижмет все элементы панели к левому краю
        top_panel.addStretch() 

        # Добавляем верхнюю панель в главный вертикальный слой
        main_layout.addLayout(top_panel)

        # --- ПАНЕЛЬ ИНСТРУМЕНТОВ ТЕКУЩЕЙ ИГРЫ ---
        self.game_tools_panel = QHBoxLayout()
        self.game_tools_panel.setContentsMargins(0, 0, 0, 10) # Отступ снизу
        
        self.ai_chat_btn = QPushButton(_("lbl_ai_chat"))
        self.ai_chat_btn.setFixedWidth(200)
        self.ai_chat_btn.clicked.connect(self.handle_ai_btn_click)

        self.schedule_btn = QPushButton(f"📅 {_('btn_publish_calendar')}")
        self.schedule_btn.setFixedWidth(200)
        self.schedule_btn.clicked.connect(self.open_schedule)

        self.steam_store_btn = QPushButton("🌐 Steam")
        self.steam_store_btn.clicked.connect(self.open_steam_store)
        self.steam_store_btn.setVisible(False) # Скрываем по умолчанию
        
        self.steam_play_btn = QPushButton(f"🎮 {_('btn_play')}")
        self.steam_play_btn.clicked.connect(self.play_steam_game)
        self.steam_play_btn.setVisible(False) # Скрываем по умолчанию

        self.game_tools_panel.addWidget(self.ai_chat_btn)
        self.game_tools_panel.addWidget(self.schedule_btn)
        self.game_tools_panel.addWidget(self.steam_store_btn)
        self.game_tools_panel.addWidget(self.steam_play_btn)
        
        self.game_tools_panel.addStretch() # Прижимаем кнопку влево
        main_layout.addLayout(self.game_tools_panel)

        # --- 2–3. Блок таблицы эпизодов и нижней панели управления ---
        self.episodes_panel = EpisodesTableWidget(self.config, self)
        self.episodes_panel.add_episode_requested.connect(self.show_add_episode_dialog)
        self.episodes_panel.plan_episode_requested.connect(self.show_plan_episode_dialog)
        self.episodes_panel.compress_requested.connect(self.open_transcoder_dialog)
        self.episodes_panel.edit_title_requested.connect(self.on_edit_episode_title)
        self.episodes_panel.edit_date_requested.connect(self.on_edit_publish_date)
        self.episodes_panel.open_metadata_requested.connect(self.open_metadata_dialog)
        self.episodes_panel.open_notes_requested.connect(self.open_notepad)
        self.episodes_panel.open_preview_requested.connect(self.open_gimp)
        self.episodes_panel.open_shorts_requested.connect(self.open_shorts_manager)
        self.episodes_panel.cut_shorts_requested.connect(self.open_shorts_cutter)
        self.episodes_panel.refresh_video_data_requested.connect(self.refresh_episode_data)
        self.episodes_panel.delete_episode_requested.connect(self.delete_episode_folder)
        self.episodes_panel.copy_title_requested.connect(self._on_copy_title_requested)
        self.episodes_panel.copy_desc_requested.connect(self._on_copy_desc_requested)
        self.episodes_panel.upload_toggled.connect(self.on_upload_toggled)
        self.episodes_panel.edit_upload_url_requested.connect(self.open_url_dialog)
        self.episodes_panel.plugin_action_triggered.connect(
            lambda cb, eid, folder: cb(eid, folder)
        )
        main_layout.addWidget(self.episodes_panel)

        # Обновляем статусы uploaded -> published по сегодняшней дате
        refresh_published_statuses()

        # Загружаем игры при старте
        self.load_games()

        # Проверка первого запуска (если папки не указаны)
        if not self.config.get("renders_folder") or not self.config.get("recordings_folder"):
            QMessageBox.information(self, _("msg_settings"), _("msg_choose_base_dirs"))
            self.open_settings()

        # --- ПРОВЕРКА ОБНОВЛЕНИЙ ---
        self.update_checker = UpdateCheckerThread()
        self.update_checker.update_available.connect(self.show_update_notification)
        self.update_checker.start()

    def _apply_default_window_geometry(self):
        screen = QApplication.primaryScreen()
        if not screen:
            self.resize(1280, 720)
            return

        avail = screen.availableGeometry()
        width = max(900, int(avail.width() * 0.75))
        height = max(560, int(avail.height() * 0.75))
        self.resize(width, height)

        qr = self.frameGeometry()
        qr.moveCenter(avail.center())
        self.move(qr.topLeft())

    def _restore_window_geometry(self):
        geom = self.config.get("window_geometry")
        if not isinstance(geom, dict):
            self._apply_default_window_geometry()
            return

        try:
            x = int(geom.get("x", 0))
            y = int(geom.get("y", 0))
            w = int(geom.get("width", 0))
            h = int(geom.get("height", 0))
            maximized = bool(geom.get("maximized", False))
        except (TypeError, ValueError):
            self._apply_default_window_geometry()
            return

        # Защита от «сворачивания в пиксель» и невалидных размеров
        if w < 800 or h < 500:
            self._apply_default_window_geometry()
            return

        saved_rect = QRect(x, y, w, h)
        # Проверяем, что хотя бы заголовок/часть окна попадает на один из активных мониторов
        visible_on_any_screen = any(
            screen.availableGeometry().intersects(saved_rect.adjusted(20, 20, -20, -20))
            for screen in QApplication.screens()
        )
        if not visible_on_any_screen:
            self._apply_default_window_geometry()
            return

        self.setGeometry(saved_rect)
        if maximized:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)

    def _save_window_state(self):
        # Если окно свёрнуто в панель задач, не затираем прошлую валидную геометрию
        if not self.isMinimized():
            rect = self.normalGeometry() if self.isMaximized() else self.geometry()
            if rect.width() >= 800 and rect.height() >= 500:
                self.config["window_geometry"] = {
                    "x": rect.x(),
                    "y": rect.y(),
                    "width": rect.width(),
                    "height": rect.height(),
                    "maximized": self.isMaximized(),
                }

        col_widths = self.episodes_panel.get_column_widths()
        if col_widths:
            self.config["table_column_widths"] = col_widths

        save_config(self.config)

    def setup_menu(self):
        # Используем встроенный метод QMainWindow для создания меню
        self.menu_bar = self.menuBar()
        
        # --- 1. Меню "Игра" ---
        game_menu = self.menu_bar.addMenu(_("menu_game"))
        
        add_game_act = QAction(_("menu_add_game"), self)
        add_game_act.triggered.connect(self.add_new_game) # Привязываем к существующему методу
        game_menu.addAction(add_game_act)
        
        edit_game_act = QAction(_("menu_edit_game"), self)
        edit_game_act.triggered.connect(self.edit_current_game) 
        game_menu.addAction(edit_game_act)
        
        game_menu.addSeparator() # Визуальный разделитель
        
        delete_game_act = QAction(_("menu_delete_game"), self)
        delete_game_act.triggered.connect(self.delete_current_game)
        game_menu.addAction(delete_game_act)

        # --- 2. Меню "Видео" ---
        video_menu = self.menu_bar.addMenu(_("menu_video"))
        
        add_ep_act = QAction(_("menu_add_episode"), self)
        add_ep_act.triggered.connect(self.show_add_episode_dialog)
        video_menu.addAction(add_ep_act)

        plan_ep_act = QAction(_("menu_plan_episode", "Запланировать эпизод"), self)
        plan_ep_act.triggered.connect(self.show_plan_episode_dialog)
        video_menu.addAction(plan_ep_act)

        # --- 3. Меню "Шортсы" ---
        shorts_menu = self.menu_bar.addMenu(_("menu_shorts"))
        
        shorts_manager_act = QAction(_("menu_shorts_manager"), self)
        shorts_manager_act.triggered.connect(self.open_shorts_manager)
        shorts_menu.addAction(shorts_manager_act)

        # --- 4. Меню "Инструменты" ---
        tools_menu = self.menu_bar.addMenu(_("menu_tools"))
        
        transcoder_act = QAction(_("menu_transcoder"), self)
        transcoder_act.triggered.connect(self.open_transcoder_dialog)
        tools_menu.addAction(transcoder_act)
        
        schedule_act = QAction(_("menu_publish_calendar"), self)
        schedule_act.triggered.connect(self.open_schedule)
        tools_menu.addAction(schedule_act)

        # --- 5. Меню "Настройки" ---
        settings_menu = self.menu_bar.addMenu(_("menu_settings"))
        
        app_settings_act = QAction(_("menu_app_settings"), self)
        app_settings_act.triggered.connect(self.open_settings)
        settings_menu.addAction(app_settings_act)
        
        profile_settings_act = QAction(_("menu_profile_manager"), self)
        profile_settings_act.triggered.connect(self.open_profile_settings)
        settings_menu.addAction(profile_settings_act)

        settings_menu.addSeparator()

        plugins_act = QAction(_("menu_plugins"), self)
        plugins_act.triggered.connect(self.open_plugins_dialog)
        settings_menu.addAction(plugins_act)

        # --- 6. Меню "О программе" ---
        about_menu = self.menu_bar.addMenu(_("menu_about"))
        
        about_act = QAction(_("menu_about"), self)
        about_act.triggered.connect(self.open_about)
        about_menu.addAction(about_act)
        
        about_menu.addSeparator()
        
        github_act = QAction("GitHub", self)
        github_act.triggered.connect(lambda: webbrowser.open("https://github.com/zurisar/letsplaymanager"))
        about_menu.addAction(github_act)
        
        vk_act = QAction(_("menu_vk_group"), self)
        vk_act.triggered.connect(lambda: webbrowser.open("https://vk.ru/zarubagames")) 
        about_menu.addAction(vk_act)

    def open_schedule(self):
        dialog = ScheduleDialog(self, self.config)
        dialog.exec()
    
    def edit_current_game(self):
        current_index = self.game_selector.currentIndex()
        if current_index == -1: return
        
        game_name = self.game_selector.currentText()
        game_data = self.game_selector.itemData(current_index)
        game_id = game_data['id']
        folder = game_data['path']
        old_steam_id = game_data.get('steam_id', '')
        
        # --- ВЫЗЫВАЕМ НОВЫЙ ОБЪЕДИНЕННЫЙ ДИАЛОГ ---
        from gui.dialogs.game_dialog import GameDialog 
        dialog = GameDialog(self, self.config, game_name=game_name, game_data=game_data)
        
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # --- ИСПОЛЬЗУЕМ НОВЫЙ МЕТОД СБОРА ДАННЫХ ---
            data = dialog.get_data()
            
            new_name = data.get('name', '').strip()
            new_ai = data.get('ai_url', '').strip()
            new_steam = data.get('steam_id', '').strip()
            
            # Извлекаем новые метаданные для шаблонов
            desc_template = data.get("desc_template", "")
            default_tags = data.get("default_tags", "")
            
            if not new_name:
                QMessageBox.warning(self, _("msg_title_error"), _("msg_game_name_cannot_be_empty"))
                return
                
            # Если ввели/изменили Steam ID - скачиваем капсулу
            if new_steam and new_steam != old_steam_id:
                # --- Скачиваем капсулу через Steam API ---
                import requests
                api_url = f"https://store.steampowered.com/api/appdetails?appids={new_steam}"
                try:
                    # Сначала получаем JSON от Steam
                    response = requests.get(api_url, timeout=5).json()
                    
                    # Проверяем, что игра найдена и запрос успешен
                    if response and str(new_steam) in response and response[str(new_steam)].get("success"):
                        # Достаем актуальную ссылку на картинку
                        img_url = response[str(new_steam)]["data"]["header_image"]
                        
                        # Скачиваем саму картинку
                        img_resp = requests.get(img_url, timeout=5)
                        if img_resp.status_code == 200:
                            img_path = os.path.join(folder, "steam_capsule.jpg")
                            with open(img_path, 'wb') as f:
                                f.write(img_resp.content)
                            logging.info(f"Обложка Steam успешно скачана через API: {img_path}")
                    else:
                        logging.warning(f"Steam API не нашел игру с ID {new_steam}")
                except Exception as e:
                    logging.error(f"Ошибка при работе со Steam API: {e}")
            
            # Обновляем БД с учетом новых полей шаблонов
            update_game(
                game_id=game_id, 
                name=new_name, 
                ai_url=new_ai, 
                steam_id=new_steam,
                desc_template=data.get("desc_template", ""),
                default_tags=data.get("default_tags", "")
            )
            update_game_playlists(game_id, data.get("playlists", {}))
            
            # Перезагружаем список игр и возвращаем фокус на ту же игру
            self.load_games()
            
            # Ищем нашу игру по ID, чтобы вернуть на нее выпадающий список
            for i in range(self.game_selector.count()):
                if self.game_selector.itemData(i)['id'] == game_id:
                    self.game_selector.setCurrentIndex(i)
                    break

    def delete_current_game(self):
        current_index = self.game_selector.currentIndex()
        if current_index == -1:
            return

        game_name = self.game_selector.currentText().replace(" (S)", "")
        game_data = self.game_selector.itemData(current_index)
        game_id = game_data['id']
        game_folder = game_data['path']

        # Единый префлайт-аудит всей игры через менеджер
        report = DeletionManager.inspect_game(game_id, game_folder)

        dialog = QDialog(self)
        dialog.setWindowTitle(_("title_delete_game"))
        layout = QVBoxLayout(dialog)

        msg = (
            f"<b>{_('lbl_warning')}</b> {_('msg_delete_warning_1')}<br>"
            f"- <b>{_('msg_delete_warning_2')}</b><br>"
            f"- {_('msg_delete_irreversible_notice')}<br><br>"
            f"{_('msg_delete_warning_3')} <i>{game_name}</i>"
        )

        # Выводим все найденные риски красным блоком
        risk_lines = []
        if report.unpublished_episodes > 0:
            risk_lines.append(f"• {_('warn_unpublished_eps_count')}: {report.unpublished_episodes}")
        if report.unpublished_shorts > 0:
            risk_lines.append(f"• {_('msg_found')} {report.unpublished_shorts} {_('msg_unpublished_shorts')}!")
        if report.untracked_shorts_files > 0:
            risk_lines.append(f"• {_('warn_untracked_shorts_files')}: {report.untracked_shorts_files}")

        if risk_lines:
            msg += f"<br><br><span style='color:#c0392b;'><b>{'<br>'.join(risk_lines)}</b></span>"

        info_label = QLabel(msg)
        info_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(info_label)

        name_input = QLineEdit()
        layout.addWidget(name_input)

        has_any_shorts_risk = (report.unpublished_shorts > 0 or report.untracked_shorts_files > 0)
        keep_shorts_cb = QCheckBox(_("lbl_stay_game_only_for_shorts"))
        keep_shorts_cb.setChecked(has_any_shorts_risk)
        if not has_any_shorts_risk:
            keep_shorts_cb.hide()
        layout.addWidget(keep_shorts_cb)

        btn_layout = QHBoxLayout()
        del_btn = QPushButton(_("btn_delete"))
        del_btn.setStyleSheet("background-color: lightcoral;")
        del_btn.clicked.connect(dialog.accept)
        cancel_btn = QPushButton(_("btn_cancel"))
        cancel_btn.clicked.connect(dialog.reject)

        btn_layout.addWidget(del_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            if name_input.text().strip() != game_name:
                QMessageBox.warning(self, _('msg_cancel'), _('msg_name_error_game_not_delete'))
                return

            keep_shorts = keep_shorts_cb.isChecked() and has_any_shorts_risk
            try:
                DeletionManager.execute_game(game_id, game_folder, keep_shorts=keep_shorts)
                if keep_shorts:
                    logging.info(f"Игра '{game_name}' переведена в архив, папки шортсов сохранены.")
                    QMessageBox.information(
                        self, _("msg_title_success"),
                        f"{_('msg_source_deleted_shorts_saved')}\n{_('msg_game_moved_to_archive')}"
                    )
                else:
                    logging.info(f"Игра '{game_name}' и папка {game_folder} полностью удалены.")
                    QMessageBox.information(
                        self, _("msg_title_success"),
                        f"{_('msg_game')} '{game_name}' {_('msg_game_deleted_full')}"
                    )
                self.load_games()
            except Exception as e:
                logging.error(f"Ошибка при удалении игры '{game_name}' ({game_folder}): {e}")
                QMessageBox.critical(
                    self, _("msg_title_error"),
                    f"{_('msg_cant_delete_folder_from_disk')}\n{_('msg_check_files_may_be_open')}\n\n{e}"
                )
    
    def open_about(self):
        dialog = AboutDialog(self)
        dialog.exec()

    def show_update_notification(self, latest_version, url):
        reply = QMessageBox.information(
            self, 
            _('msg_update_avaliable'), 
            f"{_('msg_update_new_version_release')} LetsPlayManager: <b>v{latest_version}</b>\n\n"
            f"{_('msg_update_current_version')}: v{APP_VERSION}\n\n"
            f"{_('msg_update_want_to_update')}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply == QMessageBox.StandardButton.Yes:
            webbrowser.open(url)

    def open_shorts_cutter(self, ep_folder):
        if not os.path.exists(ep_folder):
            QMessageBox.warning(self, _("msg_title_error"), _("msg_ep_folder_not_found"))
            return
            
        video_file = None
        for file in os.listdir(ep_folder):
            if file.endswith(('.mkv', '.mp4')):
                video_file = os.path.join(ep_folder, file)
                if file.endswith('.mp4'): break
                
        if video_file:
            dialog = ShortsCutterDialog(self, video_file)
            dialog.exec()
            self.update_table()
        else:
            QMessageBox.warning(self, _("msg_title_error"), _("msg_source_video_not_found"))
    
    def refresh_episode_data(self, ep_id, ep_folder):
        if not os.path.exists(ep_folder):
            QMessageBox.warning(self, _("msg_title_error"), _("msg_ep_folder_not_found"))
            return
        
        video_file = None
        for file in os.listdir(ep_folder):
            if file.endswith(('.mkv', '.mp4')):
                video_file = os.path.join(ep_folder, file)
                if file.endswith('.mp4'): break
        
        if video_file:
            size_bytes = os.path.getsize(video_file)
            size_text = self.get_format_size(size_bytes)
            duration_text = self.get_video_duration(video_file)
            update_episode_metadata(ep_id, size_text, duration_text)
            self.update_table()
            QMessageBox.information(self, _("msg_title_done"), f"{_('msg_data_updated')}\n{_('col_size')}: {size_text}\n{_('col_time')}: {duration_text}")
        else:
            QMessageBox.warning(self, _("msg_title_error"), _("msg_source_video_not_found"))

    def delete_episode_folder(self, ep_id: int, ep_folder: str):
        report = DeletionManager.inspect_episode(ep_id, ep_folder)

        if not report.target_path_exists:
            QMessageBox.information(self, _('msg_title_info'), _("msg_folder_already_deleted"))
            mark_episode_deleted(ep_id)
            self.update_table()
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(_("title_confirm_clear"))
        layout = QVBoxLayout(dialog)

        # Собираем блок предупреждений, если сработал префлайт
        warnings = []
        if report.unpublished_episodes > 0:
            warnings.append(f"⚠️ {_('warn_ep_unpublished')}")
        if report.unpublished_shorts > 0:
            warnings.append(f"⚠️ {_('warn_unpublished_shorts_count')}: {report.unpublished_shorts}")
        if report.untracked_shorts_files > 0:
            warnings.append(f"⚠️ {_('warn_untracked_shorts_files')}: {report.untracked_shorts_files}")

        msg = ""
        if warnings:
            msg += f"<span style='color:#c0392b;'><b>{'<br>'.join(warnings)}</b></span><br><br>"

        msg += (
            f"{_('msg_confirm_delete_folder')}:<br><b>{ep_folder}</b><br><br>"
            f"<i>{_('msg_delete_irreversible_notice')}</i>"
        )

        info_label = QLabel(msg)
        info_label.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(info_label)

        # Дропдаун с режимами: первым (по умолчанию) идет стандартная архивация папки
        layout.addWidget(QLabel(f"{_('msg_select_delete_mode')}:"))
        mode_combo = QComboBox()
        # Храним сам Enum прямо в userData комбобокса, чтобы не мапить по индексам
        mode_combo.addItem(_("opt_del_archive"), DeleteMode.ARCHIVE_FOLDER)
        mode_combo.addItem(_("opt_del_video_only"), DeleteMode.VIDEO_ONLY)
        mode_combo.addItem(_("opt_del_hard"), DeleteMode.HARD_EPISODE)
        layout.addWidget(mode_combo)

        btn_layout = QHBoxLayout()
        del_btn = QPushButton(_("btn_delete"))
        del_btn.setStyleSheet("background-color: lightcoral;")
        del_btn.clicked.connect(dialog.accept)

        cancel_btn = QPushButton(_("btn_cancel"))
        cancel_btn.clicked.connect(dialog.reject)
        cancel_btn.setDefault(True)  # Фокус по умолчанию на Отмене от случайного Enter

        btn_layout.addStretch()
        btn_layout.addWidget(del_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected_mode = mode_combo.currentData()
            try:
                DeletionManager.execute_episode(ep_id, ep_folder, selected_mode)
                self.update_table()
                QMessageBox.information(self, _("msg_title_success"), _("msg_folder_deleted_success"))
            except Exception as e:
                logging.error(f"Ошибка при удалении эпизода {ep_id} ({ep_folder}): {e}")
                QMessageBox.critical(self, _("msg_title_error"), f"{_('msg_folder_delete_error')}:\n{e}")
    
    def open_url_dialog(self, ep_id, host_id, host_name):
        current_url = get_upload_url(ep_id, host_id)
        new_url, ok = QInputDialog.getText(
            self, f"{_('lbl_link')}: {host_name}",
            _('msg_enter_published_link'),
            QLineEdit.EchoMode.Normal, current_url or ""
        )
        if ok:
            update_upload_url(ep_id, host_id, new_url.strip())
            self.update_table()

    def retranslate_ui(self):
        title_suffix = " [SANDBOX]" if IS_SANDBOX else ""
        self.setWindowTitle(f"{_('app_title')}{title_suffix}")
        self.select_game_lbl.setText(_("lbl_select_game"))
        self.add_game_btn.setText(_("btn_add_game"))
        self.edit_game_btn.setText(f"✏ {_('btn_edit')}")
        self.delete_game_btn.setText(f"🗑 {_('btn_delete_game')}")
        self.schedule_btn.setText(f"📅 {_('btn_publish_calendar')}")
        self.menuBar().clear()
        self.setup_menu()
        self.episodes_panel.retranslate_ui()

    def _probe_and_save_video_meta(self, ep_id: int, video_file: str) -> tuple[str, str]:
        size_text = self.get_format_size(os.path.getsize(video_file))
        duration_text = self.get_video_duration(video_file)
        update_episode_metadata(ep_id, size_text, duration_text)
        return size_text, duration_text

    def on_edit_episode_title(self, ep_id: int, ep_number: int, current_title: str):
        new_title, ok = QInputDialog.getText(
            self,
            _("lbl_episode_title"),
            f"{_('lbl_enter_episode_title')} {ep_number}:",
            QLineEdit.EchoMode.Normal,
            current_title,
        )
        if ok:
            update_episode_custom_title(ep_id, new_title.strip())
            self.update_table()

    def on_edit_publish_date(self, ep_id: int, current_date: str):
        dialog = CalendarDialog(self, current_date)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            update_episode_publish_date(ep_id, dialog.selected_date_str)
            self.update_table()

    def on_upload_toggled(self, ep_id: int, hosting_id: int, is_checked: bool):
        toggle_upload(ep_id, hosting_id, is_checked)

    def _on_copy_title_requested(self, ep_id: int, ep_number: int):
        if self.game_selector.currentIndex() == -1:
            return
        self.copy_title_to_clipboard(ep_id, self.game_selector.currentText(), ep_number)

    def _on_copy_desc_requested(self, ep_id: int, ep_number: int, hosting_key: str):
        idx = self.game_selector.currentIndex()
        if idx == -1:
            return
        game_data = self.game_selector.itemData(idx)
        self.copy_desc_to_clipboard(ep_id, hosting_key, self.game_selector.currentText(), ep_number, game_data)

    def show_plan_episode_dialog(self):
        games = get_games()
        current_index = self.game_selector.currentIndex()
        if current_index == -1:
            QMessageBox.warning(self, _("msg_title_error"), _("msg_add_game_first"))
            return

        current_game_id = self.game_selector.itemData(current_index)["id"]
        dialog = AddEpisodeDialog(self, games, current_game_id, self.config, plan_mode=True)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            game_data = dialog.game_selector.itemData(dialog.game_selector.currentIndex())
            game_id = game_data["id"]
            ep_number = dialog.ep_spinbox.value()
            ep_title = dialog.title_input.text().strip()
            ep_folder = os.path.join(game_data["path"], f"ep{ep_number}")

            existing = [ep["number"] for ep in get_episodes_full(game_id)]
            if ep_number in existing:
                QMessageBox.warning(
                    self,
                    _("msg_title_error"),
                    _("msg_episode_already_exists", "Эпизод с таким номером уже существует!"),
                )
                return

            os.makedirs(ep_folder, exist_ok=True)
            add_planned_episode(
                game_id=game_id,
                number=ep_number,
                custom_title=ep_title,
                folder_path=ep_folder,
            )
            self.update_table()

    def get_transcode_queue(self) -> TranscodeQueueManager:
        """Возвращает единый менеджер очереди транскодирования (ленивая инициализация)."""
        if not hasattr(self, "_transcode_queue") or self._transcode_queue is None:
            self._transcode_queue = TranscodeQueueManager(self)
        return self._transcode_queue

    def open_transcoder_dialog(self):
        """Открывает немодальное окно очереди транскодирования."""
        qm = self.get_transcode_queue()
        if not hasattr(self, "_transcoder_dialog") or self._transcoder_dialog is None:
            self._transcoder_dialog = TranscoderDialog(self, self.config, qm)
        self._transcoder_dialog.show()
        self._transcoder_dialog.raise_()
        self._transcoder_dialog.activateWindow()

    def closeEvent(self, event):
        qm = getattr(self, "_transcode_queue", None)
        if qm is not None and qm.has_active_tasks:
            reply = QMessageBox.question(
                self,
                _("msg_title_confirm"),
                _("msg_confirm_close_transcoding"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            qm.shutdown()

        dlg = getattr(self, "_transcoder_dialog", None)
        if dlg is not None:
            dlg.close()
        
        self._save_window_state()
        event.accept()
        
    def show_add_episode_dialog(self):
        games = get_games()
        current_index = self.game_selector.currentIndex()
        if current_index == -1:
            QMessageBox.warning(self, _("msg_title_error"), _("msg_add_game_first"))
            return
            
        current_game_data = self.game_selector.itemData(current_index)
        current_game_id = current_game_data['id']

        dialog = AddEpisodeDialog(self, games, current_game_id, self.config)
        
        if dialog.exec() == QDialog.DialogCode.Accepted:
            input_file = dialog.file_input.text()
            if not input_file:
                QMessageBox.warning(self, _("msg_title_error"), _("msg_no_source_file_selected"))
                return
                
            game_data = dialog.game_selector.itemData(dialog.game_selector.currentIndex())
            game_name = dialog.game_selector.currentText()
            ep_number = dialog.ep_spinbox.value()
            base_folder = game_data['path']
            
            # Читаем индекс выбранного режима (0 — только перемещение, 1 — ремукс, 2 — перекодирование)
            process_mode = dialog.process_mode_combo.currentIndex()

            ignored, ext = os.path.splitext(input_file)

            # Меняем расширение на .mp4 только если выбран ремукс или перекодирование
            if process_mode > 0:
                ext = '.mp4'
            
            ep_folder = os.path.join(base_folder, f"ep{ep_number}")
            os.makedirs(ep_folder, exist_ok=True)
            
            out_filename = f"{game_name} - Ep.{ep_number}{ext}"
            output_file = os.path.join(ep_folder, out_filename)

            if process_mode > 0:
                if process_mode == 1:
                    cmd = [get_tool_path('ffmpeg'), '-y', '-i', input_file, '-c', 'copy', output_file]
                
                elif process_mode == 2:
                    codec_choice = self.config.get("default_codec", "h264_cpu")
                    encoders = {
                        "h264_cpu":   ['-c:v', 'libx264', '-preset', 'fast'],
                        "h264_nvenc": ['-c:v', 'h264_nvenc', '-preset', 'fast'],
                        "h264_amf":   ['-c:v', 'h264_amf', '-quality', 'speed'],
                        "hevc_nvenc": ['-c:v', 'hevc_nvenc', '-preset', 'fast'],
                        "hevc_amf":   ['-c:v', 'hevc_amf', '-quality', 'speed']
                    }
                    video_flags = encoders.get(codec_choice, encoders["h264_cpu"])

                    cmd = [get_tool_path('ffmpeg'), '-y', '-i', input_file]
                    cmd.extend(video_flags)
                    cmd.extend([
                        '-b:v', '30M',       
                        '-g', '30',          
                        '-c:a', 'aac', '-b:a', '320k', 
                        output_file
                    ])

                self.worker = FFmpegWorker(cmd)
            else:
                norm_input = os.path.normpath(input_file)
                norm_output = os.path.normpath(output_file)
                
                if norm_input == norm_output:
                    QMessageBox.information(self, _("msg_title_done"), _("lbl_video_convert_exist"))
                    self.update_table()
                    return
                
                self.worker = FileMoveWorker(norm_input, norm_output)

            self.progress_dialog = ProgressDialog(self)
            self.worker.progress.connect(self.progress_dialog.append_log)
            self.worker.finished.connect(self.on_ffmpeg_finished)
            
            self.worker.start()
            self.progress_dialog.exec()

    def on_ffmpeg_finished(self, success, message):
        # Закрываем окно с логами, когда воркер закончил
        self.progress_dialog.accept() 
        
        if success:
            QMessageBox.information(self, _("msg_title_success"), _("msg_video_added_and_remuxed"))
            self.update_table() 
        else:
            QMessageBox.critical(self, _("msg_title_conversion_error"), f"{_('msg_error_occurred')}:\n{message}")

    # Загрузка игр из БД в выпадающий список
    def load_games(self):
        self.game_selector.blockSignals(True)
        self.game_selector.clear()
        games = get_games()
        
        # Распаковываем все 8 полей, которые теперь возвращает get_games()
        for game_id, name, folder_path, ai_url, steam_id, desc_template, default_tags in games:
            display_name = name
            
            # Умная проверка: если исходников нет, но есть шортсы, ставим маркер (S)
            if is_game_archived(game_id) and check_unpublished_shorts(game_id) > 0:
                display_name = f"{name} (S)"

            playlists = get_game_playlists(game_id)
                
            # Добавляем новые текстовые шаблоны в словарь userData
            self.game_selector.addItem(display_name, userData={
                'id': game_id, 
                'path': folder_path, 
                'ai_url': ai_url, 
                'steam_id': steam_id,
                'desc_template': desc_template,
                'default_tags': default_tags,
                'playlists': playlists # Передаем словарь в userData
            })
            
        self.game_selector.blockSignals(False)
        
        if self.game_selector.count() > 0:
            self.update_table()

    # Функция добавления новой игры
    def add_new_game(self):
        # Если импорт GameDialog у тебя в начале файла, эту строку можно опустить
        from gui.dialogs.game_dialog import GameDialog 
        
        dialog = GameDialog(self, self.config)
        
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # --- ИСПОЛЬЗУЕМ НОВЫЙ МЕТОД СБОРА ДАННЫХ ---
            data = dialog.get_data()
            
            name = data.get("name", "")
            folder = data.get("folder", "")
            ai_url = data.get("ai_url", "")
            steam_id = data.get("steam_id", "")
            
            # Извлекаем новые метаданные
            desc_template = data.get("desc_template", "")
            default_tags = data.get("default_tags", "")
            
            
            if not name or not folder:
                QMessageBox.warning(self, _("status_error"), _("msg_name_folder_game_need"))
                return
                
            # Если папки еще нет на диске — создаем её автоматически
            if not os.path.exists(folder):
                try:
                    os.makedirs(folder)
                    logging.info(f"Создана новая папка для игры: {folder}")
                except Exception as e:
                    QMessageBox.critical(self, _("status_error"), f"{_('msg_cant_create_folder')}\n{e}")
                    return
            
            # --- Скачиваем капсулу через Steam API ---
            if steam_id:
                import requests
                api_url = f"https://store.steampowered.com/api/appdetails?appids={steam_id}"
                try:
                    # Сначала получаем JSON от Steam
                    response = requests.get(api_url, timeout=5).json()
                    
                    # Проверяем, что игра найдена и запрос успешен
                    if response and str(steam_id) in response and response[str(steam_id)].get("success"):
                        # Достаем актуальную ссылку на картинку
                        img_url = response[str(steam_id)]["data"]["header_image"]
                        
                        # Скачиваем саму картинку
                        img_resp = requests.get(img_url, timeout=5)
                        if img_resp.status_code == 200:
                            img_path = os.path.join(folder, "steam_capsule.jpg")
                            with open(img_path, 'wb') as f:
                                f.write(img_resp.content)
                            logging.info(f"Обложка Steam успешно скачана через API: {img_path}")
                    else:
                        logging.warning(f"Steam API не нашел игру с ID {steam_id}")
                except Exception as e:
                    logging.error(f"Ошибка при работе со Steam API: {e}")
            
            # Сохраняем в БД с новыми параметрами шаблонов
            new_game_id = add_game(
                name=name, 
                folder_path=folder, 
                ai_url=ai_url, 
                steam_id=steam_id,
                desc_template=data.get("desc_template", ""),
                default_tags=data.get("default_tags", "")
            ) 

            update_game_playlists(new_game_id, data.get("playlists", {}))
            
            self.load_games()
            self.game_selector.setCurrentIndex(self.game_selector.count() - 1)

    def handle_ai_btn_click(self):
        current_index = self.game_selector.currentIndex()
        if current_index == -1:
            return
        
        game_data = self.game_selector.itemData(current_index)
        ai_url = game_data.get('ai_url', '')
        
        if ai_url:
            # Открываем чат в браузере
            webbrowser.open(ai_url)
        else:
            # Если ссылки нет, предлагаем её добавить
            url, ok = QInputDialog.getText(
                self, _("title_ai_chat_add"), 
                _("lbl_ai_chat_enter_link_to_dialogue"), 
                QLineEdit.EchoMode.Normal
            )
            if ok and url.strip():
                update_game_ai_url(game_data['id'], url.strip())
                # Мгновенно обновляем данные текущей игры в памяти
                game_data['ai_url'] = url.strip()
                self.game_selector.setItemData(current_index, game_data)
                self.update_table() # Обновит цвет кнопки

    def update_table(self):
        current_index = self.game_selector.currentIndex()
        if current_index == -1:
            return

        self.ai_chat_btn.setVisible(True)
        game_data = self.game_selector.itemData(current_index)
        game_id = game_data["id"]
        folder_path = game_data["path"]
        ai_url = game_data.get("ai_url", "")
        current_theme = self.config.get("theme", "dark")

        # Блокировка архивов
        self.episodes_panel.set_archived(is_game_archived(game_id))

        # Подсветка кнопки ИИ
        if ai_url:
            self.ai_chat_btn.setText(_("lbl_ai_chat_open"))
            bg_hex = get_color("deleted_folder", current_theme).name()
            self.ai_chat_btn.setStyleSheet(f"background-color: {bg_hex}; font-weight: bold;")
        else:
            self.ai_chat_btn.setText(_("lbl_ai_chat_add"))
            self.ai_chat_btn.setStyleSheet("")

        # Кнопки Steam
        steam_id = game_data.get("steam_id", "")
        self.steam_store_btn.setVisible(bool(steam_id))
        self.steam_play_btn.setVisible(bool(steam_id))

        # Синхронизируем папки на диске с БД (и переводим planned -> draft при появлении видео)
        if os.path.exists(folder_path):
            for item in os.listdir(folder_path):
                full_path = os.path.join(folder_path, item)
                if os.path.isdir(full_path) and item.startswith("ep"):
                    match = re.search(r"\d+", item)
                    if match:
                        ep_number = int(match.group())
                        video_file = ""
                        for fname in os.listdir(full_path):
                            if fname.endswith((".mkv", ".mp4")):
                                video_file = os.path.join(full_path, fname)
                                if fname.endswith(".mp4"):
                                    break
                        add_episode_if_not_exists(
                            game_id, ep_number, folder_path=full_path, video_path=video_file
                        )

        hostings = get_videohostings()
        episodes = get_episodes_full(game_id)

        uploads_map = {}
        urls_map = {}
        for ep in episodes:
            eid = ep["id"]
            uploads_map[eid] = set(get_uploads(eid))
            for h_id, h_key, h_name in hostings:
                urls_map[(eid, h_id)] = get_upload_url(eid, h_id)

        self.episodes_panel.populate(
            episodes=episodes,
            hostings=hostings,
            game_folder=folder_path,
            uploads_map=uploads_map,
            urls_map=urls_map,
            probe_callback=self._probe_and_save_video_meta,
            plugin_actions=self.plugin_ctx.ui.episode_ctx_actions,
        )
    
    def open_notepad(self, file_path):
        if not os.path.exists(file_path):
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write("")
        
        # Достаем путь из конфига (по умолчанию 'notepad.exe')
        editor = self.config.get("notepad_path", "notepad.exe")
        
        try:
            # Если поле пустое, fallback на стандартное приложение Windows
            if not editor.strip():
                open_path(file_path)
            else:
                # Запускаем выбранный редактор и передаем ему файл
                subprocess.Popen([editor, file_path])
        except Exception as e:
            logging.error(f"{_('log_failed_to_open_editor')}: {e}")
            
        self.update_table()

    def open_gimp(self, file_path):
        gimp_path = self.config.get("gimp_path", "").strip()
        
        # Если путь к графическому редактору не указан
        if not gimp_path:
            if os.path.exists(file_path):
                open_path(file_path) # Откроет стандартным просмотрщиком фото
            else:
                # Если картинки нет, откроем папку эпизода
                open_path(os.path.dirname(file_path)) 
            return
            
        # Если редактор (GIMP, Photoshop) указан
        try:
            if os.path.exists(file_path):
                subprocess.Popen([gimp_path, file_path])
            else:
                # Если файла нет, просто запускаем редактор
                subprocess.Popen([gimp_path])
        except Exception as e:
            logging.error(f"{_('log_failed_to_start_gimp')}: {e}")

    def get_format_size(self, size_bytes):
        if size_bytes == 0:
            return "0 B"
        # Массив суффиксов
        size_name = ("B", "KB", "MB", "GB", "TB")
        # Высчитываем порядок (0 для B, 1 для KB, 2 для MB и т.д.)
        i = int(math.floor(math.log(size_bytes, 1024)))
        p = math.pow(1024, i)
        s = round(size_bytes / p, 2)
        return f"{s} {size_name[i]}"

    def get_video_duration(self, filepath):
        try:
            # Запускаем ffprobe (он идет в комплекте с ffmpeg)
            # creationflags=0x08000000 скрывает всплывающее черное окно консоли в Windows
            result = subprocess.run(
                [get_tool_path('ffprobe'), '-v', 'error', '-show_entries', 
                 'format=duration', '-of', 
                 'default=noprint_wrappers=1:nokey=1', filepath],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                creationflags=0x08000000
            )
            # Получаем время в секундах (float)
            seconds = float(result.stdout.strip())
            
            # Конвертируем в HH:MM:SS
            m, s = divmod(int(seconds), 60)
            h, m = divmod(m, 60)
            if h > 0:
                return f"{h:02d}:{m:02d}:{s:02d}"
            else:
                return f"{m:02d}:{s:02d}"
        except Exception as e:
            # Если ffprobe не найден или файл сломан
            return _("status_error")
        
    def open_shorts_manager(self, ep_id=None, ep_number=None):
        current_index = self.game_selector.currentIndex()
        if current_index == -1: return
        
        game_data = self.game_selector.itemData(current_index)
        
        # Перехватываем вызов из верхнего меню
        if isinstance(ep_id, bool) or ep_id is None:
            # Передаем ID текущей игры в диалог
            dialog = SelectEpisodeDialog(self, game_data['id'])
            if dialog.exec() == QDialog.DialogCode.Accepted:
                ep_id = dialog.selected_ep_id
                ep_number = dialog.selected_ep_number
            else:
                return # Отмена
                
        game_name = self.game_selector.currentText()
        ep_folder = os.path.join(game_data['path'], f"ep{ep_number}")
        ai_url = game_data.get('ai_url', '')

        # Получаем размер и длительность эпизода из базы
        episodes = get_episodes(game_data['id'])
        ep = next((e for e in episodes if e[0] == ep_id), None)
        if not ep: return
        db_size, db_dur = ep[3], ep[4]

        dialog = ShortsManagerDialog(self, ep_id, ep_number, ep_folder, game_name, db_size, db_dur, ai_url, self.config, get_videohostings())
        dialog.exec()
        
        # Когда окно закроется, обновляем главную таблицу
        self.update_table()

    def open_steam_store(self):
        current_index = self.game_selector.currentIndex()
        if current_index == -1: return
        steam_id = self.game_selector.itemData(current_index).get('steam_id', '')
        if steam_id:
            webbrowser.open(f"https://store.steampowered.com/app/{steam_id}")

    def play_steam_game(self):
        current_index = self.game_selector.currentIndex()
        if current_index == -1: return
        steam_id = self.game_selector.itemData(current_index).get('steam_id', '')
        if steam_id:
            # Магия протокола steam:// - запускает игру напрямую без браузера
            webbrowser.open(f"steam://rungameid/{steam_id}")

    def open_settings(self):
        dialog = SettingsDialog(self, self.config)
        if dialog.exec() == QDialog.DialogCode.Accepted:

            # Забираем язык (через currentData получаем "ru_ru" или "en_us")
            self.config["language"] = dialog.lang_selector.currentData()

            # Если нажали "Сохранить", обновляем словарь
            self.config["recordings_folder"] = dialog.recordings_input.text()
            self.config["renders_folder"] = dialog.renders_input.text()
            self.config["notepad_path"] = dialog.text_editor_input.text()
            self.config["gimp_path"] = dialog.gimp_input.text()
            self.config["notes_name"] = dialog.notes_input.text()
            self.config["preview_name"] = dialog.prev_input.text()
            self.config["default_codec"] = dialog.codec_combo.currentData()
            
            # Сохраняем в файл json
            save_config(self.config)

            # ЗАГРУЖАЕМ НОВЫЙ СЛОВАРЬ В ПАМЯТЬ
            load_language(self.config["language"])

            # МГНОВЕННО ОБНОВЛЯЕМ ИНТЕРФЕЙС
            self.retranslate_ui()
            
            # Перерисовываем таблицу, чтобы новые имена файлов применились
            self.update_table()

    def open_profile_settings(self):
        # Нам нужен экземпляр ProfileManager для передачи в диалог
        dialog = ProfileSettingsDialog(self, self.pm)
        dialog.exec()

    def open_plugins_dialog(self):
            dlg = PluginsDialog(self, self.config, self.plugin_manager)
            dlg.exec()

    def open_metadata_dialog(self, ep_id, ep_number):
        current_index = self.game_selector.currentIndex()
        if current_index == -1: return
        
        game_data = self.game_selector.itemData(current_index)
        game_name = self.game_selector.currentText()
        
        from gui.dialogs.episode_metadata_dialog import EpisodeMetadataDialog
        from database import get_episode_metadata, update_episode_metadata_full, get_videohostings
        
        ep_meta = get_episode_metadata(ep_id)
        active_profile_id = self.pm.data.get("last_used_profile", "default")
        profile_data = self.pm.data["profiles"].get(active_profile_id, {})
        
        raw_hostings = get_videohostings()
        hostings_list = [(h[1], h[2]) for h in raw_hostings]

        dialog = EpisodeMetadataDialog(
            self, 
            game_name=game_name, 
            ep_number=ep_number,
            game_data=game_data,
            profile_data=profile_data,
            episode_data=ep_meta,
            hostings=hostings_list
        )

        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_data()
            update_episode_metadata_full(
                ep_id, 
                data["custom_title"], 
                data["custom_desc"], 
                data["timecodes"], 
                data["custom_tags"]
            )
            # Перерисовываем таблицу, чтобы цвет ячейки мгновенно поменялся на зеленый
            self.update_table()
    
    def copy_desc_to_clipboard(self, ep_id, hosting_key, game_name, ep_number, game_data):
        
        ep_meta = get_episode_metadata(ep_id)
        title, desc, timecodes, ep_tags = ep_meta
        
        # Получаем данные профиля
        active_profile_id = self.pm.data.get("last_used_profile", "default")
        profile_data = self.pm.data["profiles"].get(active_profile_id, {})
        
        # Склейка тегов без дубликатов
        game_tags = game_data.get("default_tags", "")
        combined_tags = f"{game_tags} {ep_tags}".replace(',', ' ')
        all_tags = [t.strip() for t in combined_tags.split() if t.strip()]
        unique_tags = " ".join(list(dict.fromkeys(all_tags))) 
        
        # Собираем единый словарь сырых данных
        raw_data = {
            "game_name": game_name,
            "ep_number": ep_number,
            "custom_title": title,
            "custom_desc": desc,
            "timecodes": timecodes,
            "unique_tags": unique_tags,
            "game_desc": game_data.get("desc_template", ""),
            "game_playlist": game_data.get("playlists", {}).get(hosting_key, ""),
            "profile_links": profile_data.get("channel_links", ""),
            "profile_cta": profile_data.get("global_desc", "")
        }
        
        # Генерируем текст через шаблонизатор
        tm = TemplateManager(self.config)
        text_to_copy = tm.render("publish_video.tpl", raw_data)
        
        # Отправляем в буфер обмена
        QApplication.clipboard().setText(text_to_copy)
        
        import logging
        logging.info(f"Описание для '{hosting_key}' успешно скопировано в буфер обмена.")

    def copy_title_to_clipboard(self, ep_id, game_name, ep_number):
        
        ep_meta = get_episode_metadata(ep_id)
        
        # Безопасное извлечение названия (если данных еще нет)
        ep_title = ep_meta[0] if ep_meta else ""
        
        if ep_title:
            full_title = f"{ep_title} | {game_name} ({_('lbl_episode')} {ep_number})"
        else:
            full_title = f"{game_name} | {_('lbl_walkthrough', 'Прохождение')} ({_('lbl_episode')} {ep_number})"
            
        QApplication.clipboard().setText(full_title)
        
        import logging
        logging.info(f"Название эпизода {ep_number} успешно скопировано в буфер обмена.")
   
    def center_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen:
            qr = self.frameGeometry()
            cp = screen.availableGeometry().center()
            qr.moveCenter(cp)
            self.move(qr.topLeft())