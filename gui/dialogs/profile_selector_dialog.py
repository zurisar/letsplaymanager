import os
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QWidget, QHBoxLayout, QPushButton, QFormLayout, QLineEdit,
    QComboBox, QMessageBox
)
from PyQt6.QtGui import QPixmap, QPainter, QPainterPath, QCursor
from PyQt6.QtCore import Qt, QSize

from core.config import _, get_current_language
from core.terminology import get_preset_choices, get_preset_badge


class CreateProfileDialog(QDialog):
    """Быстрое создание нового профиля со стартового экрана с выбором content_mode."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("title_create_profile", "Новый профиль"))
        self.setFixedWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(12)

        self.name_input = QLineEdit()
        self.name_input.setMaxLength(25)
        self.name_input.setPlaceholderText(_("placeholder_new_profile_name", "Например: Мой канал"))
        form.addRow(_("lbl_profile_name"), self.name_input)

        self.mode_combo = QComboBox()
        for mode_key, mode_label in get_preset_choices(get_current_language()):
            self.mode_combo.addItem(mode_label, userData=mode_key)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow(_("lbl_content_mode", "Формат контента:"), self.mode_combo)

        layout.addLayout(form)

        self.custom_widget = QWidget()
        custom_form = QFormLayout(self.custom_widget)
        custom_form.setContentsMargins(0, 4, 0, 0)
        custom_form.setSpacing(8)

        self.custom_project_input = QLineEdit()
        self.custom_project_input.setPlaceholderText(_("placeholder_custom_project", "Например: Подкаст"))
        custom_form.addRow(_("lbl_custom_project", "Раздел (вместо «Игра»):"), self.custom_project_input)

        self.custom_episode_input = QLineEdit()
        self.custom_episode_input.setPlaceholderText(_("placeholder_custom_episode", "Например: Выпуск"))
        custom_form.addRow(_("lbl_custom_episode", "Элемент (вместо «Эпизод»):"), self.custom_episode_input)

        self.custom_widget.setVisible(False)
        layout.addWidget(self.custom_widget)

        btn_layout = QHBoxLayout()
        btn_create = QPushButton(_("btn_create"))
        btn_create.setStyleSheet("background-color: #4CAF50; color: white; padding: 6px 16px;")
        btn_create.clicked.connect(self._on_accept)
        btn_cancel = QPushButton(_("btn_cancel"))
        btn_cancel.clicked.connect(self.reject)

        btn_layout.addStretch()
        btn_layout.addWidget(btn_create)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

    def _on_mode_changed(self):
        self.custom_widget.setVisible(self.mode_combo.currentData() == "custom")
        self.adjustSize()

    def _on_accept(self):
        if not self.name_input.text().strip():
            QMessageBox.warning(self, _("msg_title_error"), _("msg_profile_error_empty_name"))
            return
        if self.mode_combo.currentData() == "custom":
            if not self.custom_project_input.text().strip() or not self.custom_episode_input.text().strip():
                QMessageBox.warning(
                    self,
                    _("msg_title_error"),
                    _("msg_custom_terms_required", "Укажите оба названия для пользовательского режима!"),
                )
                return
        self.accept()

    def get_data(self) -> dict:
        mode = self.mode_combo.currentData() or "gaming"
        custom_terms = {}
        if mode == "custom":
            custom_terms = {
                "project": self.custom_project_input.text().strip(),
                "episode": self.custom_episode_input.text().strip(),
            }
        return {
            "name": self.name_input.text().strip(),
            "content_mode": mode,
            "custom_terms": custom_terms,
        }


class ProfileSelectorDialog(QDialog):
    def __init__(self, profile_manager, parent=None):
        super().__init__(parent)
        self.pm = profile_manager
        self.selected_profile_id = None

        self.setWindowTitle(_("title_select_profile", "Выберите профиль"))
        self.setFixedSize(450, 620)
        self.setStyleSheet("background-color: #1e1e1e; color: #ffffff;")

        self.setup_ui()

    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(30, 30, 30, 24)

        title = QLabel(_("lbl_who_is_working", "Кто сейчас работает?"))
        title.setStyleSheet("font-size: 24px; font-weight: bold; margin-bottom: 16px;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(title)

        self.list_widget = QListWidget()
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.list_widget.setStyleSheet("""
            QListWidget {
                border: none;
                background-color: transparent;
                outline: none;
            }
            QListWidget::item {
                background-color: #2a2a2a;
                border-radius: 12px;
                margin-bottom: 10px;
            }
            QListWidget::item:hover {
                background-color: #3a3a3a;
                border: 1px solid #4CAF50;
            }
            QListWidget::item:selected {
                background-color: #3a3a3a;
                border: 1px solid #4CAF50;
                color: #ffffff;
            }
        """)

        self.populate_profiles()
        self.list_widget.itemClicked.connect(self.on_item_clicked)
        main_layout.addWidget(self.list_widget)

        btn_new = QPushButton(f"➕ {_('btn_new_profile', 'Новый профиль')}")
        btn_new.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_new.setStyleSheet("""
            QPushButton {
                background-color: #2a2a2a;
                color: #ffffff;
                border: 1px solid #4CAF50;
                border-radius: 8px;
                padding: 10px;
                font-size: 14px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #3a3a3a; }
        """)
        btn_new.clicked.connect(self.create_new_profile)
        main_layout.addWidget(btn_new)

    def populate_profiles(self):
        self.list_widget.clear()
        profiles = self.pm.get_all_profiles()
        lang = get_current_language()

        for p_id, p_data in profiles.items():
            item = QListWidgetItem(self.list_widget)
            item.setSizeHint(QSize(0, 120))
            item.setData(Qt.ItemDataRole.UserRole, p_id)

            row_widget = QWidget()
            row_widget.setStyleSheet("background-color: transparent;")
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(20, 15, 20, 15)
            row_layout.setSpacing(20)

            avatar_label = QLabel()
            avatar_label.setFixedSize(80, 80)
            avatar_label.setPixmap(self.get_rounded_pixmap(p_data.get("avatar_path", "")))

            display_name = p_data["name"]
            if len(display_name) > 25:
                display_name = display_name[:23] + "..."

            text_col = QVBoxLayout()
            text_col.setSpacing(4)
            text_col.addStretch()

            name_label = QLabel(display_name)
            name_label.setStyleSheet("font-size: 18px; font-weight: bold; background: transparent;")
            text_col.addWidget(name_label)

            badge_text = get_preset_badge(
                p_data.get("content_mode", "gaming"),
                lang,
                p_data.get("custom_terms"),
            )
            badge_label = QLabel(badge_text)
            badge_label.setStyleSheet("font-size: 12px; color: #aaaaaa; background: transparent;")
            text_col.addWidget(badge_label)
            text_col.addStretch()

            row_layout.addWidget(avatar_label)
            row_layout.addLayout(text_col)
            row_layout.addStretch()

            self.list_widget.setItemWidget(item, row_widget)

    def create_new_profile(self):
        dlg = CreateProfileDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.get_data()
            new_id = self.pm.create_profile(
                name=data["name"],
                content_mode=data["content_mode"],
                custom_terms=data["custom_terms"],
            )
            self.selected_profile_id = new_id
            self.pm.set_last_used(new_id)
            self.accept()

    def get_rounded_pixmap(self, image_path):
        size = 80
        radius = 20

        target = QPixmap(size, size)
        target.fill(Qt.GlobalColor.transparent)

        painter = QPainter(target)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        path = QPainterPath()
        path.addRoundedRect(0, 0, size, size, radius, radius)
        painter.setClipPath(path)

        if image_path and os.path.exists(image_path):
            pixmap = QPixmap(image_path).scaled(
                size, size,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(0, 0, pixmap)
        else:
            painter.fillRect(0, 0, size, size, Qt.GlobalColor.darkGray)

        painter.end()
        return target

    def on_item_clicked(self, item):
        p_id = item.data(Qt.ItemDataRole.UserRole)
        self.selected_profile_id = p_id
        self.pm.set_last_used(p_id)
        self.accept()