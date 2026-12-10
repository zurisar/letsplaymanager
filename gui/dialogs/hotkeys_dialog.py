from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QKeySequence
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.config import _


class HotkeysDialog(QDialog):
    """Окно-шпаргалка по горячим клавишам программы и активных плагинов."""

    def __init__(self, parent, hotkey_manager):
        super().__init__(parent)
        self.hotkey_manager = hotkey_manager

        self.setWindowTitle(_("title_hotkeys_help", "Горячие клавиши"))
        self.resize(560, 400)
        self._setup_ui()
        self._populate()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        hint_lbl = QLabel(
            _(
                "lbl_hotkeys_hint",
                "Системные сочетания LPM фиксированы. Клавиши плагинов можно изменить в их настройках.",
            )
        )
        hint_lbl.setWordWrap(True)
        layout.addWidget(hint_lbl)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([
            _("col_hk_action", "Действие"),
            _("col_hk_shortcut", "Сочетание"),
            _("col_hk_source", "Источник"),
        ])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        layout.addWidget(self.table)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton(_("btn_close", "Закрыть"))
        close_btn.setMinimumWidth(110)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _populate(self) -> None:
        rows = self.hotkey_manager.get_all_shortcuts() if self.hotkey_manager else []
        rows.append({
            "label": _("hk_close_dialogs", "Закрыть всплывающее или диалоговое окно"),
            "key_seq": "Esc",
            "source": "LPM",
            "locked": True,
        })

        bold_font = QFont()
        bold_font.setBold(True)

        self.table.setRowCount(len(rows))
        for row_idx, item in enumerate(rows):
            action_item = QTableWidgetItem(item["label"])

            native_seq = QKeySequence(item["key_seq"]).toString(
                QKeySequence.SequenceFormat.NativeText
            ) or item["key_seq"]
            key_item = QTableWidgetItem(native_seq)
            key_item.setFont(bold_font)
            key_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            source_item = QTableWidgetItem(item["source"])
            source_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            self.table.setItem(row_idx, 0, action_item)
            self.table.setItem(row_idx, 1, key_item)
            self.table.setItem(row_idx, 2, source_item)