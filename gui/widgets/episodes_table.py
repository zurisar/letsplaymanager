import os
import webbrowser

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QMenu, QCheckBox
)

from core.config import _, get_color, open_path
from core.media_utils import find_episode_video


class EpisodesTableWidget(QWidget):
    """Самодостаточный блок таблицы эпизодов + нижней панели действий."""

    DEFAULT_COL_WIDTHS = {
        "title": 400,         # ~3/4 от 60–70 символов; полное название в тултипе
        "size": 100,
        "time": 75,
        "media": 85,
        "desc": 95,
        "preview": 65,
        "publish_date": 100,
        "shorts": 110,
    }
    DEFAULT_HOSTING_WIDTH = 95

    # Сигналы нижней панели
    add_episode_requested = pyqtSignal()
    plan_episode_requested = pyqtSignal()
    compress_requested = pyqtSignal()

    # Сигналы действий по строкам
    edit_title_requested = pyqtSignal(int, int, str)       # ep_id, ep_number, current_title
    edit_date_requested = pyqtSignal(int, str)             # ep_id, current_date
    open_metadata_requested = pyqtSignal(int, int)         # ep_id, ep_number
    open_notes_requested = pyqtSignal(str)                 # notes_path
    open_preview_requested = pyqtSignal(str)               # prev_path
    open_shorts_requested = pyqtSignal(int, int)           # ep_id, ep_number
    cut_shorts_requested = pyqtSignal(str)                 # ep_folder
    refresh_video_data_requested = pyqtSignal(int, str)    # ep_id, ep_folder
    attach_video_requested = pyqtSignal(int)               # ep_number
    delete_episode_requested = pyqtSignal(int, str)        # ep_id, ep_folder
    copy_title_requested = pyqtSignal(int, int)            # ep_id, ep_number
    copy_desc_requested = pyqtSignal(int, int, str)        # ep_id, ep_number, hosting_key
    upload_toggled = pyqtSignal(int, int, bool)            # ep_id, hosting_id, is_checked
    edit_upload_url_requested = pyqtSignal(int, int, str)  # ep_id, hosting_id, hosting_name
    plugin_action_triggered = pyqtSignal(object, int, str) # callback, ep_id, ep_folder
    transcode_episode_requested = pyqtSignal(str)          # ep_folder
    update_markers_requested = pyqtSignal(int)             # ep_id

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self._hostings = []
        self._plugin_actions = []
        self._col_keys: list[str] = []
        self._applied_col_keys: list[str] = []
        self._pending_select_ep_id: int | None = None
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, 8)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(55)

        layout.addWidget(self.table)

        # Нижняя панель кнопок управления эпизодами
        bottom_panel = QHBoxLayout()

        self.add_episode_btn = QPushButton(_("btn_add_episode"))
        self.add_episode_btn.clicked.connect(self.add_episode_requested.emit)

        self.plan_episode_btn = QPushButton(f"📅 {_('btn_plan_episode', 'Запланировать эпизод')}")
        self.plan_episode_btn.clicked.connect(self.plan_episode_requested.emit)

        self.render_btn = QPushButton(_("btn_compress"))
        self.render_btn.clicked.connect(self.compress_requested.emit)

        bottom_panel.addWidget(self.add_episode_btn)
        bottom_panel.addWidget(self.plan_episode_btn)
        bottom_panel.addWidget(self.render_btn)

        layout.addLayout(bottom_panel)

    def _apply_column_widths(self, col_keys: list[str]):
        """Применяет сохранённые или дефолтные ширины один раз (и при изменении списка хостингов)."""
        if col_keys == self._applied_col_keys:
            return

        saved = self.config.get("table_column_widths")
        saved = saved if isinstance(saved, dict) else {}

        for idx, key in enumerate(col_keys):
            default_w = self.DEFAULT_COL_WIDTHS.get(key, self.DEFAULT_HOSTING_WIDTH)
            raw_w = saved.get(key, default_w)
            try:
                width = int(raw_w)
            except (TypeError, ValueError):
                width = default_w
            self.table.setColumnWidth(idx, max(55, width))

        self._applied_col_keys = list(col_keys)

    def get_column_widths(self) -> dict[str, int]:
        """Возвращает текущие ширины столбцов для сохранения в config.json."""
        if not self._col_keys or self.table.columnCount() != len(self._col_keys):
            return {}
        return {
            key: self.table.columnWidth(idx)
            for idx, key in enumerate(self._col_keys)
            if self.table.columnWidth(idx) >= 55
        }
    
    def set_archived(self, is_archived: bool):
        self.add_episode_btn.setEnabled(not is_archived)
        self.plan_episode_btn.setEnabled(not is_archived)
        tooltip = _("tooltip_game_archived") if is_archived else ""
        self.add_episode_btn.setToolTip(tooltip)
        self.plan_episode_btn.setToolTip(tooltip)

    def retranslate_ui(self):
        self.add_episode_btn.setText(_("btn_add_episode"))
        self.plan_episode_btn.setText(f"📅 {_('btn_plan_episode', 'Запланировать эпизод')}")
        self.render_btn.setText(_("btn_compress"))

    def populate(
        self,
        episodes: list[dict],
        hostings: list[tuple],
        game_folder: str,
        uploads_map: dict[int, set[int]],
        urls_map: dict[tuple[int, int], str],
        probe_callback=None,
        plugin_actions: list | None = None,
    ):
        """Отрисовывает таблицу эпизодов."""
        self._hostings = hostings
        self._plugin_actions = plugin_actions or []
        current_theme = self.config.get("theme", "dark")

        headers = [
            _("col_episode_title", "Название серии"),
            _("col_size"),
            _("col_time"),
            _("col_media"),
            _("col_desc"),
            _("col_preview"),
            _("col_publish_date"),
            _("col_shorts"),
        ] + [h_display for h_id, h_key, h_display in hostings]

        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self._col_keys = [
            "title", "size", "time", "media", "desc", "preview", "publish_date", "shorts"
        ] + [f"host_{h_key}" for h_id, h_key, h_display in hostings]
        self._apply_column_widths(self._col_keys)
        self.table.clearContents()
        self.table.setRowCount(len(episodes))

        # Номер серии выводим в вертикальном заголовке строк (без дублирования «Эпизод N»)
        self.table.setVerticalHeaderLabels([str(ep["number"]) for ep in episodes])

        notes_name = self.config.get("notes_name", "notes.txt")
        prev_name = self.config.get("preview_name", "preview.jpg")
        deleted_bg = get_color("deleted_folder", current_theme)

        for row_idx, ep in enumerate(episodes):
            ep_id = ep["id"]
            ep_number = ep["number"]
            ep_status = ep.get("status") or "draft"
            ep_title = (ep.get("custom_title") or ep.get("title") or "").strip()
            db_size = ep.get("file_size") or "0"
            db_duration = ep.get("duration") or "0"
            pub_date = ep.get("publish_date") or ""
            shorts_count = ep.get("shorts_count", 0)
            has_desc = bool((ep.get("custom_desc") or "").strip())

            ep_folder = ep.get("folder_path") or os.path.join(game_folder, f"ep{ep_number}")
            folder_exists = os.path.exists(ep_folder)

            video_file = find_episode_video(ep_folder) if folder_exists else None

            # --- Колонка 0: Название серии ---
            if ep_title:
                ep_item = QTableWidgetItem(ep_title)
            else:
                ep_item = QTableWidgetItem(_("lbl_untitled", "Без названия"))
                ep_item.setForeground(QColor("#888888"))
                font = ep_item.font()
                font.setItalic(True)
                ep_item.setFont(font)

            tooltip_parts = []
            if ep_title:
                tooltip_parts.append(ep_title)
            if not folder_exists:
                ep_item.setBackground(deleted_bg)
                tooltip_parts.append(_("tooltip_sources_deleted_from_disk"))
            if tooltip_parts:
                ep_item.setToolTip("\n".join(tooltip_parts))
            self.table.setItem(row_idx, 0, ep_item)

            ep_item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    "id": ep_id,
                    "number": ep_number,
                    "title": ep_title,
                    "folder": ep_folder,
                    "pub_date": pub_date,
                    "has_video": bool(video_file),
                    "folder_exists": folder_exists,
                    "status": ep_status,
                },
            )

            if not folder_exists:
                ep_item.setBackground(deleted_bg)
                ep_item.setToolTip(_("tooltip_sources_deleted_from_disk"))
            self.table.setItem(row_idx, 0, ep_item)

            if folder_exists:
                # --- Колонки 1–2: Размер и длительность ---
                if video_file:
                    if db_size != "0" and db_duration != "0":
                        size_text, duration_text = db_size, db_duration
                    elif probe_callback:
                        size_text, duration_text = probe_callback(ep_id, video_file)
                    else:
                        size_text, duration_text = "...", "..."
                    self.table.setItem(row_idx, 1, QTableWidgetItem(size_text))
                    self.table.setItem(row_idx, 2, QTableWidgetItem(duration_text))
                else:
                    is_planned = ep_status == "planned"
                    size_label = (
                        f"📅 {_('status_planned', 'Запланирован')}"
                        if is_planned
                        else _("lbl_no_file")
                    )
                    size_item = QTableWidgetItem(size_label)
                    if is_planned:
                        size_item.setForeground(QColor("#3498db"))
                    self.table.setItem(row_idx, 1, size_item)

                    attach_btn = QPushButton("+ 🎬")
                    attach_btn.setToolTip(_("tooltip_attach_video", "Добавить видеофайл"))
                    attach_btn.clicked.connect(
                        lambda checked, enum=ep_number: self.attach_video_requested.emit(enum)
                    )
                    self.table.setCellWidget(row_idx, 2, attach_btn)

                # --- Колонка 3: Медиакнопки ---
                media_widget = QWidget()
                media_layout = QHBoxLayout(media_widget)
                media_layout.setContentsMargins(4, 2, 4, 2)

                folder_btn = QPushButton("📁")
                folder_btn.setToolTip(_("tooltip_open_episode_folder"))
                folder_btn.setFixedWidth(30)
                folder_btn.clicked.connect(lambda checked, p=ep_folder: open_path(p))

                play_btn = QPushButton("▶️")
                play_btn.setToolTip(_("tooltip_watch_video"))
                play_btn.setFixedWidth(30)
                if video_file:
                    play_btn.clicked.connect(lambda checked, p=video_file: open_path(p))
                else:
                    play_btn.setEnabled(False)

                media_layout.addWidget(folder_btn)
                media_layout.addWidget(play_btn)
                media_layout.addStretch()
                self.table.setCellWidget(row_idx, 3, media_widget)

                # --- Колонка 4: Описание и заметки ---
                notes_path = os.path.join(ep_folder, notes_name)
                prev_path = os.path.join(ep_folder, prev_name)

                desc_widget = QWidget()
                desc_layout = QHBoxLayout(desc_widget)
                desc_layout.setContentsMargins(2, 2, 2, 2)
                desc_layout.setSpacing(5)

                btn_meta = QPushButton("📝")
                btn_meta.setToolTip(f"{_('tooltip_description')} (БД)")
                btn_meta.setFixedWidth(35)
                btn_meta.clicked.connect(
                    lambda checked, eid=ep_id, enum=ep_number: self.open_metadata_requested.emit(eid, enum)
                )

                btn_notes = QPushButton("🗒")
                btn_notes.setToolTip(f"{_('tooltip_description')} ({notes_name})")
                btn_notes.setFixedWidth(35)
                btn_notes.clicked.connect(
                    lambda checked, p=notes_path: self.open_notes_requested.emit(p)
                )

                desc_layout.addWidget(btn_meta)
                desc_layout.addWidget(btn_notes)
                desc_layout.addStretch()

                bg_color = "lightgreen" if has_desc else "lightcoral"
                desc_widget.setStyleSheet(
                    f"""
                    QWidget {{ background-color: {bg_color}; }}
                    QPushButton {{ background-color: white; font-size: 14px; border: 1px solid #ccc; border-radius: 3px; }}
                    QPushButton:hover {{ background-color: #f0f0f0; }}
                    """
                )
                self.table.setCellWidget(row_idx, 4, desc_widget)

                # --- Колонка 5: Превью ---
                prev_exists = os.path.exists(prev_path)
                prev_empty = prev_exists and os.path.getsize(prev_path) < 1024

                prev_btn = QPushButton("🖼️")
                prev_btn.setToolTip(f"{_('tooltip_preview')} ({prev_name})")
                if not prev_exists:
                    prev_btn.setStyleSheet("background-color: lightcoral; font-size: 14px;")
                elif prev_empty:
                    prev_btn.setStyleSheet("background-color: #ffd700; font-size: 14px;")
                else:
                    prev_btn.setStyleSheet("background-color: lightgreen; font-size: 14px;")

                prev_btn.clicked.connect(
                    lambda checked, p=prev_path: self.open_preview_requested.emit(p)
                )
                self.table.setCellWidget(row_idx, 5, prev_btn)

                # --- Колонка 6: Дата публикации ---
                self.table.setItem(row_idx, 6, QTableWidgetItem(pub_date if pub_date else _("lbl_not_set")))

                # --- Колонка 7: Шортсы ---
                shorts_btn = QPushButton()
                if shorts_count > 0:
                    shorts_btn.setText(f"{_('lbl_shorts_count')}: {shorts_count}")
                    shorts_btn.setStyleSheet("background-color: #90ee90; color: black;")
                else:
                    shorts_btn.setText(f"+ {_('btn_add')}")

                if not video_file and shorts_count == 0:
                    shorts_btn.setEnabled(False)
                    shorts_btn.setToolTip(_("tooltip_no_video_for_shorts", "Сначала добавьте видеофайл"))
                else:
                    shorts_btn.clicked.connect(
                        lambda checked, eid=ep_id, enum=ep_number: self.open_shorts_requested.emit(eid, enum)
                    )
                self.table.setCellWidget(row_idx, 7, shorts_btn)

            else:
                size_item = QTableWidgetItem(db_size if db_size and db_size != "0" else _("lbl_deleted"))
                dur_item = QTableWidgetItem(db_duration if db_duration and db_duration != "0" else "-")
                media_item = QTableWidgetItem("-")
                desc_item = QTableWidgetItem(_("lbl_deleted"))
                prev_item = QTableWidgetItem(_("lbl_deleted"))
                pub_item = QTableWidgetItem(pub_date if pub_date else _("lbl_not_set"))
                shorts_item = QTableWidgetItem("-")

                for it in (size_item, dur_item, media_item, desc_item, prev_item, pub_item, shorts_item):
                    it.setBackground(deleted_bg)

                self.table.setItem(row_idx, 1, size_item)
                self.table.setItem(row_idx, 2, dur_item)
                self.table.setItem(row_idx, 3, media_item)
                self.table.setItem(row_idx, 4, desc_item)
                self.table.setItem(row_idx, 5, prev_item)
                self.table.setItem(row_idx, 6, pub_item)
                self.table.setItem(row_idx, 7, shorts_item)

            # --- Динамические столбцы видеохостингов (8+) ---
            ep_uploads = uploads_map.get(ep_id, set())
            for col_offset, (h_id, h_key, h_display_name) in enumerate(hostings):
                cell_widget = QWidget()
                cell_layout = QHBoxLayout(cell_widget)
                cell_layout.setContentsMargins(4, 2, 4, 2)

                cb = QCheckBox()
                cb.setToolTip(_("tooltip_video_uploaded"))
                cb.setChecked(h_id in ep_uploads)
                cb.toggled.connect(
                    lambda checked, eid=ep_id, hid=h_id: self.upload_toggled.emit(eid, hid, checked)
                )

                current_url = urls_map.get((ep_id, h_id), "")
                link_btn = QPushButton()
                link_btn.setFixedWidth(35)

                if current_url:
                    link_btn.setText("🌐")
                    bg_hex = deleted_bg.name()
                    link_btn.setStyleSheet(f"background-color: {bg_hex};")
                    link_btn.setToolTip(f"{_('tooltip_watch_on')} {h_display_name}\n{_('lbl_open_change')}")
                    link_btn.clicked.connect(lambda checked, url=current_url: webbrowser.open(url))
                else:
                    link_btn.setText("✏️")
                    link_btn.setToolTip(f"{_('tooltip_enter_change_link')} {h_display_name}")
                    link_btn.clicked.connect(
                        lambda checked, eid=ep_id, hid=h_id, name=h_display_name: self.edit_upload_url_requested.emit(
                            eid, hid, name
                        )
                    )

                link_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                link_btn.customContextMenuRequested.connect(
                    lambda pos, eid=ep_id, hid=h_id, name=h_display_name: self.edit_upload_url_requested.emit(
                        eid, hid, name
                    )
                )

                cell_layout.addWidget(cb)
                cell_layout.addWidget(link_btn)
                cell_layout.addStretch()

                self.table.setCellWidget(row_idx, 8 + col_offset, cell_widget)

        if self._pending_select_ep_id is not None:
            target_id = self._pending_select_ep_id
            self._pending_select_ep_id = None
            QTimer.singleShot(0, lambda eid=target_id: self.select_episode(eid))
        elif episodes:
            QTimer.singleShot(0, self.table.scrollToBottom)

    def _get_row_meta(self, row: int) -> dict | None:
        item = self.table.item(row, 0)
        if not item:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _on_cell_double_clicked(self, row: int, column: int):
        meta = self._get_row_meta(row)
        if not meta:
            return

        if column == 0:
            self.edit_title_requested.emit(meta["id"], meta["number"], meta["title"])
        elif column == 6:
            date_item = self.table.item(row, 6)
            current_date = date_item.text() if date_item else ""
            self.edit_date_requested.emit(meta["id"], current_date)

    def _show_context_menu(self, pos):
        item = self.table.itemAt(pos)
        if not item:
            return

        row = item.row()
        meta = self._get_row_meta(row)
        if not meta:
            return

        ep_id = meta["id"]
        ep_number = meta["number"]
        ep_folder = meta["folder"]
        has_video = meta["has_video"]

        menu = QMenu(self)

        meta_action = menu.addAction(f"📝 {_('menu_meta_templates')}")
        copy_title_action = menu.addAction(f"📋 {_('menu_copy_title', 'Копировать название')}")

        copy_menu = menu.addMenu(f"📋 {_('menu_copy_desc_for')}")
        copy_actions = {}
        for h_id, h_key, h_name in self._hostings:
            act = copy_menu.addAction(h_name)
            copy_actions[act] = h_key

        menu.addSeparator()

        refresh_action = None
        attach_video_action = None
        if has_video:
            refresh_action = menu.addAction(f"🔄 {_('menu_refresh_video_data')}")
        else:
            attach_video_action = menu.addAction(f"🎬 {_('menu_attach_video', 'Добавить видео')}")
            attach_video_action.setEnabled(meta["folder_exists"])

        date_action = menu.addAction(f"📅 {_('menu_change_publish_date')}")

        cut_shorts_action = menu.addAction(f"✂️ {_('menu_cut_shorts')}")
        cut_shorts_action.setEnabled(has_video)

        transcode_action = menu.addAction(f"🎞️ {_('menu_open_in_transcoder')}")
        transcode_action.setEnabled(has_video)

        markers_action = menu.addAction(f"🏷️ {_('markers_mgr_title')}")

        plugin_actions = {}
        if self._plugin_actions:
            menu.addSeparator()
            for label, callback in self._plugin_actions:
                p_act = menu.addAction(label)
                plugin_actions[p_act] = callback

        menu.addSeparator()
        delete_action = menu.addAction(f"🗑️ {_('menu_delete_episode_folder')}")

        action = menu.exec(self.table.viewport().mapToGlobal(pos))
        if not action:
            return

        if action == meta_action:
            self.open_metadata_requested.emit(ep_id, ep_number)
        elif action == copy_title_action:
            self.copy_title_requested.emit(ep_id, ep_number)
        elif action in copy_actions:
            self.copy_desc_requested.emit(ep_id, ep_number, copy_actions[action])
        elif action == refresh_action:
            self.refresh_video_data_requested.emit(ep_id, ep_folder)
        elif attach_video_action and action == attach_video_action:
            self.attach_video_requested.emit(ep_number)
        elif action == date_action:
            date_item = self.table.item(row, 6)
            self.edit_date_requested.emit(ep_id, date_item.text() if date_item else "")
        elif action == cut_shorts_action:
            self.cut_shorts_requested.emit(ep_folder)
        elif action == transcode_action:
            self.transcode_episode_requested.emit(ep_folder)
        elif action == markers_action:
            self.update_markers_requested.emit(ep_id)
        elif action in plugin_actions:
            self.plugin_action_triggered.emit(plugin_actions[action], ep_id, ep_folder)
        elif action == delete_action:
            self.delete_episode_requested.emit(ep_id, ep_folder)

    def get_selected_episode_meta(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        return self._get_row_meta(row)

    def set_pending_select_episode(self, ep_id: int | None) -> None:
        self._pending_select_ep_id = ep_id

    def select_episode(self, ep_id: int) -> bool:
        """Выделяет строку нужного эпизода и прокручивает таблицу к ней."""
        for row in range(self.table.rowCount()):
            meta = self._get_row_meta(row)
            if meta and meta.get("id") == ep_id:
                self.table.selectRow(row)
                item = self.table.item(row, 0)
                if item:
                    self.table.scrollToItem(item, QTableWidget.ScrollHint.PositionAtCenter)
                return True
        return False