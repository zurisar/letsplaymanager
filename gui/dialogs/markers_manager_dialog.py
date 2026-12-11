"""Диалог управления и редактирования маркеров эпизода («Обновить маркеры»)."""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.config import _, open_path
from core.db.episodes_repo import (
    get_episode_markers,
    get_episode_paths,
    has_episode_markers,
)
from core.integrations.obs_markers import (
    check_markers_diff,
    find_episode_markers_file,
    import_markers_from_json_file,
    save_markers_to_db,
)
from core.segment_engine import format_timestamp, parse_timestamp

MARKER_TYPES: list[tuple[str, str]] = [
    ("chapter", "marker_type_chapter"),
    ("short", "marker_type_short"),
    ("cut", "marker_type_cut"),
    ("note", "marker_type_note"),
]


def _fmt_sec_for_cell(sec: float | None) -> str:
    if sec is None:
        return ""
    val = max(0.0, float(sec))
    has_ms = abs(val - round(val)) > 1e-3
    return format_timestamp(val, with_ms=has_ms)


class MarkersManagerDialog(QDialog):
    """Окно просмотра, редактирования и импорта маркеров эпизода."""

    COL_START = 0
    COL_END = 1
    COL_TYPE = 2
    COL_LABEL = 3
    COL_SCREENSHOT = 4

    def __init__(
        self,
        episode_id: int,
        episode_folder: str = "",
        video_path: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.episode_id = episode_id
        db_folder, db_video = get_episode_paths(episode_id)
        self.episode_folder = episode_folder or db_folder
        self.video_path = video_path or db_video
        self.markers_changed = False

        self.setWindowTitle(_("markers_mgr_title"))
        self.resize(780, 480)
        self._build_ui()
        self._reload_data()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Панель статусов
        status_frame = QFrame(self)
        status_frame.setFrameShape(QFrame.Shape.StyledPanel)
        status_layout = QVBoxLayout(status_frame)
        status_layout.setContentsMargins(10, 8, 10, 8)
        status_layout.setSpacing(4)

        row_status = QHBoxLayout()
        self.lbl_db_status = QLabel(self)
        self.lbl_file_status = QLabel(self)
        row_status.addWidget(self.lbl_db_status)
        row_status.addSpacing(20)
        row_status.addWidget(self.lbl_file_status)
        row_status.addStretch()
        status_layout.addLayout(row_status)

        # Зарезервированный баннер для будущей проверки расхождений БД / файла
        self.lbl_diff_notice = QLabel(self)
        self.lbl_diff_notice.setWordWrap(True)
        self.lbl_diff_notice.setStyleSheet("color: #d97706; font-weight: 500;")
        self.lbl_diff_notice.setVisible(False)
        status_layout.addWidget(self.lbl_diff_notice)

        root.addWidget(status_frame)

        # Подсказка по формату ввода
        hint = QLabel(_("markers_mgr_hint"), self)
        hint.setStyleSheet("color: gray; font-size: 11px;")
        root.addWidget(hint)

        # Таблица маркеров
        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels([
            _("markers_col_start"),
            _("markers_col_end"),
            _("markers_col_type"),
            _("markers_col_label"),
            _("markers_col_screenshot"),
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.COL_START, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_END, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_TYPE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_LABEL, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self.COL_SCREENSHOT, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(self.COL_SCREENSHOT, 170)

        root.addWidget(self.table, stretch=1)

        # Кнопки управления строками и импорта
        tools_row = QHBoxLayout()
        self.btn_add = QPushButton(_("markers_btn_add"), self)
        self.btn_add.clicked.connect(self._on_add_row)

        self.btn_delete = QPushButton(_("markers_btn_delete"), self)
        self.btn_delete.clicked.connect(self._on_delete_row)

        self.btn_import = QPushButton(_("markers_btn_import_file"), self)
        self.btn_import.clicked.connect(self._on_import_from_file)

        tools_row.addWidget(self.btn_add)
        tools_row.addWidget(self.btn_delete)
        tools_row.addStretch()
        tools_row.addWidget(self.btn_import)
        root.addLayout(tools_row)

        # Кнопки диалога
        btn_row = QHBoxLayout()
        btn_row.addStretch()

        self.btn_save = QPushButton(_("markers_btn_save"), self)
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self._on_save)

        self.btn_cancel = QPushButton(_("btn_cancel"), self)
        self.btn_cancel.clicked.connect(self.reject)

        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

    # ------------------------------------------------------------------ загрузка данных

    def _reload_data(self) -> None:
        markers = get_episode_markers(self.episode_id)
        self.table.setRowCount(0)
        for m in markers:
            self._append_row(
                start_sec=m.get("start_sec", 0.0),
                end_sec=m.get("end_sec"),
                marker_type=m.get("marker_type") or "note",
                label=m.get("label") or "",
                screenshot_path=m.get("screenshot_path") or "",
                source=m.get("source") or "manual",
            )
        self._refresh_statuses()

    def _refresh_statuses(self) -> None:
        in_db = has_episode_markers(self.episode_id)
        db_count = self.table.rowCount() if in_db else 0
        if in_db:
            self.lbl_db_status.setText(_("markers_status_db_ok").format(count=db_count))
            self.lbl_db_status.setStyleSheet("color: #16a34a; font-weight: 600;")
        else:
            self.lbl_db_status.setText(_("markers_status_db_empty"))
            self.lbl_db_status.setStyleSheet("color: gray;")

        json_path = find_episode_markers_file(
            self.episode_id, self.episode_folder, self.video_path
        )
        if json_path:
            self.lbl_file_status.setText(
                _("markers_status_file_ok").format(name=os.path.basename(json_path))
            )
            self.lbl_file_status.setStyleSheet("color: #16a34a; font-weight: 600;")
            self.lbl_file_status.setToolTip(json_path)
        else:
            self.lbl_file_status.setText(_("markers_status_file_missing"))
            self.lbl_file_status.setStyleSheet("color: gray;")
            self.lbl_file_status.setToolTip("")

        # Заглушка проверки расхождения БД и файла
        diff = check_markers_diff(self.episode_id, json_path)
        if diff.get("supported") and diff.get("has_diff"):
            self.lbl_diff_notice.setText(diff.get("details") or _("markers_diff_warning"))
            self.lbl_diff_notice.setVisible(True)
        else:
            self.lbl_diff_notice.setVisible(False)

    def _resolve_screenshot_path(self, rel_or_abs: str) -> str:
        if not rel_or_abs:
            return ""
        if os.path.isabs(rel_or_abs):
            return rel_or_abs
        if self.episode_folder:
            return os.path.join(self.episode_folder, rel_or_abs)
        return rel_or_abs

    def _open_screenshot(self, rel_or_abs: str) -> None:
        full_path = self._resolve_screenshot_path(rel_or_abs)
        if full_path and os.path.isfile(full_path):
            open_path(full_path)
        else:
            QMessageBox.warning(
                self,
                _("msg_title_error"),
                _("markers_screenshot_not_found"),
            )

    def _append_row(
        self,
        start_sec: float = 0.0,
        end_sec: float | None = None,
        marker_type: str = "note",
        label: str = "",
        screenshot_path: str = "",
        source: str = "manual",
    ) -> int:
        row = self.table.rowCount()
        self.table.insertRow(row)

        start_item = QTableWidgetItem(_fmt_sec_for_cell(start_sec))
        start_item.setData(Qt.ItemDataRole.UserRole, source)
        self.table.setItem(row, self.COL_START, start_item)

        end_item = QTableWidgetItem(_fmt_sec_for_cell(end_sec))
        self.table.setItem(row, self.COL_END, end_item)

        combo = QComboBox(self.table)
        selected_idx = 0
        for idx, (key, tr_key) in enumerate(MARKER_TYPES):
            combo.addItem(_(tr_key), key)
            if key == marker_type:
                selected_idx = idx
        combo.setCurrentIndex(selected_idx)
        self.table.setCellWidget(row, self.COL_TYPE, combo)

        self.table.setItem(row, self.COL_LABEL, QTableWidgetItem(label))

        # Храним относительный путь в UserRole ячейки, а отображаем кнопку просмотра
        ss_item = QTableWidgetItem("")
        ss_item.setFlags(ss_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        ss_item.setData(Qt.ItemDataRole.UserRole, screenshot_path)
        self.table.setItem(row, self.COL_SCREENSHOT, ss_item)

        btn_ss = QPushButton("🖼️", self.table)
        btn_ss.setFixedWidth(40)
        full_ss = self._resolve_screenshot_path(screenshot_path)
        if full_ss and os.path.isfile(full_ss):
            btn_ss.setEnabled(True)
            btn_ss.setToolTip(f"{_('markers_tooltip_open_screenshot')}\n{screenshot_path}")
            btn_ss.clicked.connect(lambda _chk=False, p=screenshot_path: self._open_screenshot(p))
        else:
            btn_ss.setEnabled(False)
            btn_ss.setToolTip(_("markers_tooltip_no_screenshot"))
        self.table.setCellWidget(row, self.COL_SCREENSHOT, btn_ss)

        return row

    # ------------------------------------------------------------------ действия

    def _on_add_row(self) -> None:
        row = self._append_row(start_sec=0.0, end_sec=None, marker_type="note", source="manual")
        self.table.selectRow(row)
        self.table.editItem(self.table.item(row, self.COL_START))

    def _on_delete_row(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def _on_import_from_file(self) -> None:
        start_dir = self.episode_folder if os.path.isdir(self.episode_folder) else ""
        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            _("markers_import_dialog_title"),
            start_dir,
            _("markers_import_filter"),
        )
        if not file_path:
            return

        # Проверяем, есть ли рядом папка со скриншотами ss_<stem>
        copy_ss = False
        stem = os.path.basename(file_path)
        if stem.lower().endswith(".markers.json"):
            stem = stem[:-len(".markers.json")]
        else:
            stem = os.path.splitext(stem)[0]
        cand_ss_dir = os.path.join(os.path.dirname(os.path.abspath(file_path)), f"ss_{stem}")
        if os.path.isdir(cand_ss_dir):
            ans = QMessageBox.question(
                self,
                _("markers_import_dialog_title"),
                _("markers_import_copy_ss_prompt"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            copy_ss = ans == QMessageBox.StandardButton.Yes

        try:
            res = import_markers_from_json_file(
                episode_id=self.episode_id,
                json_path=file_path,
                episode_folder=self.episode_folder,
                copy_to_episode=True,
                copy_screenshots=copy_ss,
                screenshots_src_dir=cand_ss_dir if copy_ss else "",
            )
        except Exception as exc:
            QMessageBox.critical(
                self,
                _("msg_title_error"),
                _("markers_import_error").format(error=str(exc)),
            )
            return

        self.markers_changed = True
        self._reload_data()
        QMessageBox.information(
            self,
            _("markers_mgr_title"),
            _("markers_import_success").format(count=res.get("imported_count", 0)),
        )

    def _collect_markers_from_table(self) -> list[dict] | None:
        markers: list[dict] = []
        for row in range(self.table.rowCount()):
            start_item = self.table.item(row, self.COL_START)
            end_item = self.table.item(row, self.COL_END)
            label_item = self.table.item(row, self.COL_LABEL)
            ss_item = self.table.item(row, self.COL_SCREENSHOT)
            combo = self.table.cellWidget(row, self.COL_TYPE)

            start_text = (start_item.text() if start_item else "").strip()
            end_text = (end_item.text() if end_item else "").strip()

            try:
                start_sec = parse_timestamp(start_text)
            except ValueError:
                QMessageBox.warning(
                    self,
                    _("msg_title_error"),
                    _("markers_err_invalid_start").format(row=row + 1, value=start_text),
                )
                self.table.selectRow(row)
                return None

            end_sec: float | None = None
            if end_text:
                try:
                    end_sec = parse_timestamp(end_text)
                except ValueError:
                    QMessageBox.warning(
                        self,
                        _("msg_title_error"),
                        _("markers_err_invalid_end").format(row=row + 1, value=end_text),
                    )
                    self.table.selectRow(row)
                    return None
                if end_sec <= start_sec:
                    QMessageBox.warning(
                        self,
                        _("msg_title_error"),
                        _("markers_err_end_before_start").format(row=row + 1),
                    )
                    self.table.selectRow(row)
                    return None

            marker_type = combo.currentData() if isinstance(combo, QComboBox) else "chapter"
            source = (start_item.data(Qt.ItemDataRole.UserRole) if start_item else None) or "manual"

            markers.append(
                {
                    "start_sec": start_sec,
                    "end_sec": end_sec,
                    "marker_type": marker_type,
                    "label": (label_item.text() if label_item else "").strip(),
                    "screenshot_path": (
                        (ss_item.data(Qt.ItemDataRole.UserRole) or "") if ss_item else ""
                    ).strip(),
                    "source": source,
                }
            )

        markers.sort(key=lambda m: m["start_sec"])
        return markers

    def _on_save(self) -> None:
        markers = self._collect_markers_from_table()
        if markers is None:
            return
        save_markers_to_db(self.episode_id, markers)
        self.markers_changed = True
        self.accept()