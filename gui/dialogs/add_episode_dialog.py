import os
from PyQt6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLineEdit, QPushButton, QFileDialog, QComboBox, QSpinBox, QCheckBox, QLabel
from core.config import _
from database import get_episodes
from core.integrations.obs_markers import find_obs_artifacts

class AddEpisodeDialog(QDialog):
    def __init__(
        self,
        parent,
        games,
        current_game_id,
        config,
        plan_mode: bool = False,
        locked_ep_number: int | None = None,
    ):
        super().__init__(parent)
        self.config = config
        self.plan_mode = plan_mode
        self.locked_ep_number = locked_ep_number
        self.obs_artifacts = None

        if plan_mode:
            self.setWindowTitle(_("title_plan_episode", "Запланировать эпизод"))
            self.resize(460, 170)
        else:
            self.setWindowTitle(f"{_('title_add_episode')} (MKV -> MP4)")
            self.resize(500, 200)

        layout = QFormLayout(self)

        if not plan_mode:
            file_layout = QHBoxLayout()
            self.file_input = QLineEdit()
            self.file_input.setReadOnly(True)
            file_btn = QPushButton(_("btn_select_file"))
            file_btn.clicked.connect(self.select_file)
            file_layout.addWidget(self.file_input)
            file_layout.addWidget(file_btn)
            layout.addRow(_("lbl_source_file"), file_layout)

        self.game_selector = QComboBox()
        for game_id, name, folder_path, ai_url, steam_id, desc_template, default_tags in games:
            self.game_selector.addItem(name, userData={"id": game_id, "path": folder_path})
            if game_id == current_game_id:
                self.game_selector.setCurrentIndex(self.game_selector.count() - 1)

        layout.addRow(_("lbl_game"), self.game_selector)

        self.ep_spinbox = QSpinBox()
        self.ep_spinbox.setMinimum(1)
        self.ep_spinbox.setMaximum(9999)
        layout.addRow(_("lbl_episode_number"), self.ep_spinbox)

        self.game_selector.currentIndexChanged.connect(self.update_episode_number)
        self.update_episode_number()

        if self.locked_ep_number is not None:
            self.ep_spinbox.setValue(self.locked_ep_number)
            self.ep_spinbox.setEnabled(False)
            self.game_selector.setEnabled(False)

        if plan_mode:
            self.title_input = QLineEdit()
            self.title_input.setPlaceholderText(
                _("placeholder_planned_ep_title", "Название серии (необязательно)")
            )
            layout.addRow(_("lbl_episode_title", "Название серии"), self.title_input)
        else:
            self.process_mode_combo = QComboBox()
            self.process_mode_combo.addItems([
                _("mode_move_only"),
                _("mode_fast_remux"),
                _("mode_optimize_edit"),
            ])
            layout.addRow(f"{_('lbl_action')}:", self.process_mode_combo)
            self.markers_info_label = QLabel()
            self.markers_info_label.setWordWrap(True)
            self.markers_info_label.setStyleSheet("color: #16a34a; font-weight: 500;")
            self.markers_info_label.setVisible(False)
            layout.addRow(self.markers_info_label)

            self.copy_screenshots_cb = QCheckBox(_("chk_copy_obs_screenshots"))
            self.copy_screenshots_cb.setChecked(False)
            self.copy_screenshots_cb.setVisible(False)
            layout.addRow(self.copy_screenshots_cb)

        btn_layout = QHBoxLayout()
        confirm_text = _("btn_plan_confirm", "Запланировать") if plan_mode else _("btn_add_and_convert")
        self.add_btn = QPushButton(confirm_text)
        self.add_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton(_("btn_cancel"))
        cancel_btn.clicked.connect(self.reject)

        btn_layout.addWidget(self.add_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addRow(btn_layout)

    def select_file(self):
        start_dir = self.config.get("recordings_folder", "") 
        # Добавляем ключи перевода для диалога выбора файла
        file, ignored = QFileDialog.getOpenFileName(
            self, 
            _("title_select_source_video"), 
            start_dir, 
            f"{_('lbl_video_files')} (*.mkv *.mp4 *.avi)"
        )
        if file:
            self.file_input.setText(file)
            
            # --- ИСПРАВЛЕННАЯ ЛОГИКА ---
            # Если это уже mp4, ставим индекс 0 ("Только перемещение")
            if file.lower().endswith('.mp4'):
                self.process_mode_combo.setCurrentIndex(0)
            # Если это mkv или avi, ставим индекс 1 ("Быстрый Remux")
            else:
                self.process_mode_combo.setCurrentIndex(1)
            self._check_obs_markers(file)

    def update_episode_number(self):
        if self.locked_ep_number is not None:
            return
        current_index = self.game_selector.currentIndex()
        if current_index == -1:
            return
            
        game_data = self.game_selector.itemData(current_index)
        game_id = game_data['id']
        
        episodes = get_episodes(game_id)
        if episodes:
            max_ep = max(ep[1] for ep in episodes)
            self.ep_spinbox.setValue(max_ep + 1)
        else:
            self.ep_spinbox.setValue(1)

    def _check_obs_markers(self, video_path: str) -> None:
        self.obs_artifacts = find_obs_artifacts(video_path)
        if self.obs_artifacts:
            json_name = os.path.basename(self.obs_artifacts.json_path)
            self.markers_info_label.setText(
                _("lbl_obs_markers_found").format(
                    name=json_name,
                    count=self.obs_artifacts.markers_count,
                )
            )
            self.markers_info_label.setVisible(True)

            if self.obs_artifacts.has_screenshots:
                self.copy_screenshots_cb.setText(
                    _("chk_copy_obs_screenshots_count").format(
                        count=self.obs_artifacts.screenshots_count
                    )
                )
                self.copy_screenshots_cb.setChecked(False)
                self.copy_screenshots_cb.setVisible(True)
            else:
                self.copy_screenshots_cb.setChecked(False)
                self.copy_screenshots_cb.setVisible(False)
        else:
            self.markers_info_label.setVisible(False)
            self.copy_screenshots_cb.setChecked(False)
            self.copy_screenshots_cb.setVisible(False)

    def has_obs_markers(self) -> bool:
        return self.obs_artifacts is not None

    def should_copy_screenshots(self) -> bool:
        return bool(
            self.obs_artifacts
            and self.obs_artifacts.has_screenshots
            and self.copy_screenshots_cb.isChecked()
        )