import os
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QHeaderView, QPushButton, QMessageBox
)

from core.config import _
from core.media_utils import get_folder_size, format_file_size
from database import get_archived_games, restore_game


class ArchiveDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("title_games_archive", "Архив игр"))
        self.resize(820, 420)
        self.changed = False

        layout = QVBoxLayout(self)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            _("col_game", "Игра"),
            _("col_episodes_count", "Эпизоды"),
            _("col_last_episode_date", "Последний выпуск"),
            _("col_archived_date", "Дата архивации"),
            _("col_folder_size", "Вес папки"),
        ])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)

        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table)

        btn_layout = QHBoxLayout()
        self.restore_btn = QPushButton(f"♻️ {_('btn_restore_game', 'Вернуть из архива')}")
        self.restore_btn.clicked.connect(self._on_restore)

        self.delete_btn = QPushButton(f"🗑 {_('btn_delete_forever', 'Удалить навсегда')}")
        self.delete_btn.setStyleSheet("color: #c0392b; font-weight: bold;")
        self.delete_btn.clicked.connect(self._on_delete)

        close_btn = QPushButton(_("btn_close"))
        close_btn.clicked.connect(self.accept)

        btn_layout.addWidget(self.restore_btn)
        btn_layout.addWidget(self.delete_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        self.load_data()

    def load_data(self):
        games = get_archived_games()
        self.table.setRowCount(len(games))

        for row, g in enumerate(games):
            name_item = QTableWidgetItem(g["name"])
            name_item.setData(Qt.ItemDataRole.UserRole, g)

            ep_item = QTableWidgetItem(str(g["episodes_count"]))
            ep_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            last_date_item = QTableWidgetItem(g["last_publish_date"] or "-")
            last_date_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            arch_date_item = QTableWidgetItem(g["archived_at"] or "-")
            arch_date_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            folder = g["folder_path"]
            size_text = format_file_size(get_folder_size(folder)) if folder and os.path.isdir(folder) else "-"
            size_item = QTableWidgetItem(size_text)
            size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, ep_item)
            self.table.setItem(row, 2, last_date_item)
            self.table.setItem(row, 3, arch_date_item)
            self.table.setItem(row, 4, size_item)

        self._update_buttons()

    def _selected_game(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_buttons(self):
        has_sel = self._selected_game() is not None
        self.restore_btn.setEnabled(has_sel)
        self.delete_btn.setEnabled(has_sel)

    def _on_restore(self):
        g = self._selected_game()
        if not g:
            return
        restore_game(g["id"])
        self.changed = True
        QMessageBox.information(
            self,
            _("msg_title_success"),
            f"{_('msg_game')} '{g['name']}' {_('msg_game_restored', 'возвращена из архива.')}",
        )
        self.load_data()

    def _on_delete(self):
        g = self._selected_game()
        if not g:
            return
        parent = self.parent()
        if hasattr(parent, "confirm_and_delete_game"):
            if parent.confirm_and_delete_game(g["id"], g["name"], g["folder_path"]):
                self.changed = True
                self.load_data()