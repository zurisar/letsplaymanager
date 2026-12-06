from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from core.config import _, get_color


class GameDetailsPanel(QWidget):
    """Панель действий текущего проекта со слотом расширения для плагинов."""

    ai_chat_clicked = pyqtSignal()
    schedule_clicked = pyqtSignal()

    def __init__(self, config: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self._current_ai_url: str = ""
        self._plugin_widgets: list[QWidget] = []

        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 10)

        self.ai_chat_btn = QPushButton(_("lbl_ai_chat"))
        self.ai_chat_btn.setFixedWidth(200)
        self.ai_chat_btn.clicked.connect(self.ai_chat_clicked.emit)

        self.schedule_btn = QPushButton(f"📅 {_('btn_publish_calendar')}")
        self.schedule_btn.setFixedWidth(200)
        self.schedule_btn.clicked.connect(self.schedule_clicked.emit)

        layout.addWidget(self.ai_chat_btn)
        layout.addWidget(self.schedule_btn)

        # Выделенный слот для виджетов плагинов (кнопок Steam и др.)
        self.plugin_actions_layout = QHBoxLayout()
        self.plugin_actions_layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self.plugin_actions_layout)

        layout.addStretch()

    def update_game(self, game_data: dict | None) -> None:
        """Обновляет базовые кнопки под выбранный проект и очищает слот плагинов."""
        self.clear_plugin_actions()

        if not game_data:
            self._current_ai_url = ""
            self.ai_chat_btn.setVisible(False)
            return

        self.ai_chat_btn.setVisible(True)
        self._current_ai_url = game_data.get("ai_url", "") or ""
        self._refresh_ai_button_style()

    def _refresh_ai_button_style(self) -> None:
        current_theme = self.config.get("theme", "dark")
        if self._current_ai_url:
            self.ai_chat_btn.setText(_("lbl_ai_chat_open"))
            bg_hex = get_color("deleted_folder", current_theme).name()
            self.ai_chat_btn.setStyleSheet(f"background-color: {bg_hex}; font-weight: bold;")
        else:
            self.ai_chat_btn.setText(_("lbl_ai_chat_add"))
            self.ai_chat_btn.setStyleSheet("")

    def add_plugin_widget(self, widget: QWidget) -> None:
        """Добавляет кнопку или виджет от плагина в слот действий."""
        widget.setParent(self)
        self.plugin_actions_layout.addWidget(widget)
        self._plugin_widgets.append(widget)

    def clear_plugin_actions(self) -> None:
        """Удаляет все виджеты плагинов перед перерисовкой под новый проект."""
        for widget in self._plugin_widgets:
            self.plugin_actions_layout.removeWidget(widget)
            widget.deleteLater()
        self._plugin_widgets.clear()

    def retranslate_ui(self) -> None:
        self.schedule_btn.setText(f"📅 {_('btn_publish_calendar')}")
        self._refresh_ai_button_style()