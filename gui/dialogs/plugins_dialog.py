from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QHeaderView, QPushButton, QFileDialog, QMessageBox
)
from core.config import _


class PluginsDialog(QDialog):
    def __init__(self, parent, config: dict, plugin_manager):
        super().__init__(parent)
        self.config = config
        self.pm = plugin_manager
        self.setWindowTitle(_("title_plugins_manager"))
        self.resize(760, 420)

        layout = QVBoxLayout(self)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([
            _("col_plugin_enabled"),
            _("col_plugin_name"),
            _("col_plugin_version"),
            _("col_plugin_description"),
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        self.table.itemChanged.connect(self.on_item_changed)
        self.table.itemSelectionChanged.connect(self.update_buttons_state)
        layout.addWidget(self.table)

        btn_layout = QHBoxLayout()
        self.add_btn = QPushButton(f"➕ {_('btn_add_plugin')}")
        self.add_btn.clicked.connect(self.on_add_plugin)

        self.settings_btn = QPushButton(f"⚙️ {_('btn_plugin_settings')}")
        self.settings_btn.setEnabled(False)
        self.settings_btn.clicked.connect(self.on_open_settings)

        self.remove_btn = QPushButton(f"🗑️ {_('btn_delete')}")
        self.remove_btn.setEnabled(False)
        self.remove_btn.clicked.connect(self.on_remove_plugin)

        close_btn = QPushButton(_("btn_close"))
        close_btn.clicked.connect(self.accept)

        btn_layout.addWidget(self.add_btn)
        btn_layout.addWidget(self.settings_btn)
        btn_layout.addWidget(self.remove_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        self.refresh_table()

    def refresh_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(0)

        for row, (pid, plugin) in enumerate(self.pm.plugins.items()):
            self.table.insertRow(row)

            chk_item = QTableWidgetItem()
            chk_item.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            chk_item.setCheckState(
                Qt.CheckState.Checked if plugin.is_enabled else Qt.CheckState.Unchecked
            )
            chk_item.setData(Qt.ItemDataRole.UserRole, pid)

            name_item = QTableWidgetItem(plugin.name or pid)
            ver_item = QTableWidgetItem(plugin.version)
            ver_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            desc_item = QTableWidgetItem(plugin.description)

            self.table.setItem(row, 0, chk_item)
            self.table.setItem(row, 1, name_item)
            self.table.setItem(row, 2, ver_item)
            self.table.setItem(row, 3, desc_item)

        self.table.blockSignals(False)
        self.update_buttons_state()

    def _get_selected_pid(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def update_buttons_state(self):
        pid = self._get_selected_pid()
        plugin = self.pm.plugins.get(pid) if pid else None
        if not plugin:
            self.settings_btn.setEnabled(False)
            self.remove_btn.setEnabled(False)
            return

        self.settings_btn.setEnabled(bool(plugin.has_settings and plugin.is_enabled))
        self.remove_btn.setEnabled(not plugin.is_builtin)

    def on_item_changed(self, item: QTableWidgetItem):
        if item.column() != 0:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        enabled = item.checkState() == Qt.CheckState.Checked
        try:
            self.pm.set_plugin_enabled(pid, enabled)
            self.update_buttons_state()
        except Exception as e:
            QMessageBox.critical(self, _("msg_title_error"), str(e))
            self.refresh_table()

    def on_add_plugin(self):
        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            _("dlg_select_plugin_file"),
            "",
            "Python Plugin (*.py)"
        )
        if not file_path:
            return
        try:
            self.pm.install_plugin(file_path)
            self.refresh_table()
        except Exception as e:
            QMessageBox.critical(self, _("msg_title_error"), str(e))

    def on_open_settings(self):
        pid = self._get_selected_pid()
        plugin = self.pm.plugins.get(pid) if pid else None
        if plugin and plugin.has_settings:
            try:
                plugin.open_settings(self)
            except Exception as e:
                QMessageBox.critical(self, _("msg_title_error"), str(e))

    def on_remove_plugin(self):
        pid = self._get_selected_pid()
        plugin = self.pm.plugins.get(pid) if pid else None
        if not plugin or plugin.is_builtin:
            return

        reply = QMessageBox.question(
            self,
            _("title_confirm_delete"),
            f"{_('msg_confirm_delete_plugin')} «{plugin.name or pid}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                self.pm.uninstall_plugin(pid)
                self.refresh_table()
            except Exception as e:
                QMessageBox.critical(self, _("msg_title_error"), str(e))