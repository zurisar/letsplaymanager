import os
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTextEdit, QTreeWidget, QTreeWidgetItem, QMessageBox,
    QFileDialog, QHeaderView, QWidget
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont

from core.config import _, open_path
from core.extras_manager import (
    ExtraTool,
    OBS_SCRIPTS_REL,
    scan_extras,
    find_obs_scripts_dir,
    resolve_obs_target_dir,
    install_tool_files,
)


class ExtraInfoDialog(QDialog):
    """Окно подробной информации об утилите и её установки."""

    def __init__(self, tool: ExtraTool, parent=None):
        super().__init__(parent)
        self.tool = tool
        self.setWindowTitle(f"{tool.name} — {_('extras_info_title')}")
        self.resize(540, 420)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)

        # Шапка: название и версия
        header_layout = QHBoxLayout()

        name_label = QLabel(self.tool.name)
        name_font = QFont()
        name_font.setPointSize(12)
        name_font.setBold(True)
        name_label.setFont(name_font)

        version_label = QLabel(f"{_('extras_version_label')}: {self.tool.version}")
        version_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        header_layout.addWidget(name_label)
        header_layout.addStretch()
        header_layout.addWidget(version_label)
        layout.addLayout(header_layout)

        # Поле с описанием из meta.json
        readme_text = self.tool.get_readme() or _("extras_no_readme")
        self.readme_view = QTextEdit()
        self.readme_view.setReadOnly(True)
        self.readme_view.setPlainText(readme_text)
        layout.addWidget(self.readme_view)

        # Кнопки
        btn_layout = QHBoxLayout()

        self.open_folder_btn = QPushButton(_("extras_btn_open_folder"))
        self.open_folder_btn.clicked.connect(self._on_open_folder)

        self.install_btn = QPushButton(_("extras_btn_install"))
        self.install_btn.clicked.connect(self._on_install)

        self.close_btn = QPushButton(_("extras_btn_close"))
        self.close_btn.clicked.connect(self.reject)

        btn_layout.addWidget(self.open_folder_btn)
        btn_layout.addWidget(self.install_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(self.close_btn)

        layout.addLayout(btn_layout)

    def _on_open_folder(self):
        if os.path.isdir(self.tool.folder_path):
            open_path(self.tool.folder_path)
        else:
            QMessageBox.warning(
                self,
                _("extras_error_title"),
                _("extras_folder_not_found")
            )

    def _ask_obs_path_manually(self) -> str | None:
        """Показывает подсказку с относительным путём скриптов OBS и просит выбрать папку."""
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setWindowTitle(_("extras_obs_not_found_title"))
        text = _("extras_obs_not_found_text").replace("{path}", OBS_SCRIPTS_REL)
        msg.setText(text)

        btn_dir = msg.addButton(_("extras_btn_select_plugins_dir"), QMessageBox.ButtonRole.AcceptRole)
        msg.addButton(_("extras_btn_cancel"), QMessageBox.ButtonRole.RejectRole)
        msg.exec()

        if msg.clickedButton() == btn_dir:
            dir_path = QFileDialog.getExistingDirectory(
                self,
                _("extras_select_plugins_dir_title")
            )
            return resolve_obs_target_dir(dir_path) if dir_path else None

        return None

    def _on_install(self):
        target_dir = None

        if self.tool.app_id == "obs":
            target_dir = find_obs_scripts_dir()
            if not target_dir:
                target_dir = self._ask_obs_path_manually()
                if not target_dir:
                    return
        elif status == "empty_source":
            QMessageBox.warning(
                self,
                _("extras_error_title"),
                f"{_('extras_empty_source_error')}\n\n{detail}"
            )
        else:
            # Для будущих программ без автопоиска — выбор целевой папки вручную
            target_dir = QFileDialog.getExistingDirectory(
                self,
                _("extras_select_plugins_dir_title")
            )
            if not target_dir:
                return

        status, detail = install_tool_files(self.tool, target_dir)

        if status == "ok":
            QMessageBox.information(
                self,
                _("extras_install_success_title"),
                f"{_('extras_install_success_text')}\n\n{detail}"
            )
        elif status == "permission_error":
            QMessageBox.warning(
                self,
                _("extras_permission_error_title"),
                f"{_('extras_permission_error_text')}\n\n{detail}"
            )
        elif status == "no_files":
            QMessageBox.warning(
                self,
                _("extras_error_title"),
                _("extras_no_files_to_install")
            )
        else:
            QMessageBox.critical(
                self,
                _("extras_error_title"),
                f"{_('extras_install_error_text')}\n{detail}"
            )


class ExtrasManagerDialog(QDialog):
    """Окно со списком дополнительных утилит из папки extras."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("extras_manager_title"))
        self.resize(520, 400)
        self._init_ui()
        self._load_extras()

    def _init_ui(self):
        layout = QVBoxLayout(self)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)

        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

        layout.addWidget(self.tree)

        # Нижняя панель
        bottom_layout = QHBoxLayout()
        bottom_layout.addStretch()

        close_btn = QPushButton(_("extras_btn_close"))
        close_btn.clicked.connect(self.accept)
        bottom_layout.addWidget(close_btn)

        layout.addLayout(bottom_layout)

    def _load_extras(self):
        self.tree.clear()
        grouped = scan_extras()

        if not grouped:
            empty_item = QTreeWidgetItem([_("extras_empty_list"), ""])
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.tree.addTopLevelItem(empty_item)
            return

        bold_font = QFont()
        bold_font.setBold(True)

        for app_name, tools in grouped.items():
            app_item = QTreeWidgetItem([app_name, ""])
            app_item.setFont(0, bold_font)
            app_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tree.addTopLevelItem(app_item)

            for tool in tools:
                tool_item = QTreeWidgetItem([tool.name, ""])
                tool_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                app_item.addChild(tool_item)

                # Кнопка "Информация" в правой колонке
                btn_container = QWidget()
                btn_layout = QHBoxLayout(btn_container)
                btn_layout.setContentsMargins(4, 2, 4, 2)

                info_btn = QPushButton(_("extras_btn_info"))
                info_btn.clicked.connect(lambda checked=False, t=tool: self._open_info(t))
                btn_layout.addWidget(info_btn)

                self.tree.setItemWidget(tool_item, 1, btn_container)

            app_item.setExpanded(True)

    def _open_info(self, tool: ExtraTool):
        dlg = ExtraInfoDialog(tool, self)
        dlg.exec()