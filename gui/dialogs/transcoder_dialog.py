import os
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem,
    QHeaderView, QPushButton, QProgressBar, QFileDialog, QComboBox,
    QLabel, QCheckBox, QSpinBox, QTextEdit, QFormLayout, QMessageBox
)
from core.config import _
from core.transcoder import (
    TranscodeQueueManager, TranscodeTask, TaskStatus,
    get_all_profiles, get_profile_by_key, get_profile_output_ext,
)


class _AddFilesToQueueDialog(QDialog):
    """Мини-диалог для ручного добавления одного или нескольких видеофайлов в очередь."""
    def __init__(self, parent, config: dict):
        super().__init__(parent)
        self.config = config
        self.selected_files: list[str] = []
        self.setWindowTitle(_("title_add_transcode_files"))
        self.resize(520, 230)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        # Выбор файлов
        files_row = QHBoxLayout()
        self.files_label = QLabel(_("lbl_no_files_selected"))
        self.files_label.setWordWrap(True)
        browse_btn = QPushButton(_("btn_browse"))
        browse_btn.clicked.connect(self._pick_files)
        files_row.addWidget(self.files_label, 1)
        files_row.addWidget(browse_btn)
        form.addRow(_("lbl_source_files"), files_row)

        # Профиль кодирования из БД
        self.profile_combo = QComboBox()
        default_key = self.config.get("default_codec", "amf_hevc")
        default_idx = 0
        for idx, prof in enumerate(get_all_profiles()):
            if prof["key"] == "move_only":
                continue
            self.profile_combo.addItem(prof["display_name"], prof["key"])
            if prof["key"] == default_key:
                default_idx = self.profile_combo.count() - 1
        self.profile_combo.setCurrentIndex(default_idx)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        form.addRow(_("lbl_transcode_profile"), self.profile_combo)

        # Опциональный битрейт (0 = использовать настройки самого профиля)
        self.bitrate_spin = QSpinBox()
        self.bitrate_spin.setRange(0, 150)
        self.bitrate_spin.setValue(0)
        self.bitrate_spin.setSpecialValueText(_("lbl_bitrate_auto_profile"))
        self.bitrate_spin.setSuffix(" Mbps")
        form.addRow(_("lbl_target_bitrate"), self.bitrate_spin)

        # Удаление исходника после успеха
        self.delete_src_chk = QCheckBox(_("chk_delete_source_after"))
        form.addRow("", self.delete_src_chk)

        layout.addLayout(form)
        layout.addStretch()

        btns = QHBoxLayout()
        ok_btn = QPushButton(_("btn_add_to_queue"))
        cancel_btn = QPushButton(_("btn_cancel"))
        ok_btn.clicked.connect(self._on_accept)
        cancel_btn.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        layout.addLayout(btns)

        self._on_profile_changed()

    def _pick_files(self):
        start_dir = self.config.get("renders_folder", "") or self.config.get("recordings_folder", "")
        files, _flt = QFileDialog.getOpenFileNames(
            self,
            _("dlg_select_video_files"),
            start_dir,
            "Video Files (*.mp4 *.mkv *.mov *.avi *.flv *.ts *.webm);;All Files (*.*)",
        )
        if files:
            self.selected_files = files
            if len(files) == 1:
                self.files_label.setText(os.path.basename(files[0]))
            else:
                self.files_label.setText(f"{len(files)} {_('lbl_files_count_suffix')}")

    def _on_profile_changed(self):
        is_remux = self.profile_combo.currentData() == "remux"
        self.bitrate_spin.setEnabled(not is_remux)

    def _on_accept(self):
        if not self.selected_files:
            QMessageBox.warning(self, _("msg_title_error"), _("msg_no_source_file_selected"))
            return
        self.accept()


class TranscoderDialog(QDialog):
    """Немодальное окно управления очередью транскодирования."""
    def __init__(self, parent, config: dict, queue_manager: TranscodeQueueManager):
        super().__init__(parent)
        self.config = config
        self.qm = queue_manager
        self.setWindowTitle(_("title_transcoder_queue"))
        self.resize(860, 460)
        # Немодальное окно: можно свернуть или переключиться в главное окно LPM
        self.setModal(False)

        layout = QVBoxLayout(self)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([
            _("col_task_title"),
            _("col_task_profile"),
            _("col_task_progress"),
            _("col_task_speed_eta"),
            _("col_task_status"),
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 160)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table)

        # Общий прогресс очереди
        overall_layout = QHBoxLayout()
        self.overall_label = QLabel(_("lbl_overall_progress").format(done=0, total=0))
        self.overall_pbar = QProgressBar()
        self.overall_pbar.setRange(0, 100)
        self.overall_pbar.setValue(0)
        self.overall_pbar.setFixedHeight(16)
        overall_layout.addWidget(self.overall_label)
        overall_layout.addWidget(self.overall_pbar, 1)
        layout.addLayout(overall_layout)

        btn_layout = QHBoxLayout()

        self.add_btn = QPushButton(f"➕ {_('btn_add_files')}")
        self.add_btn.clicked.connect(self.on_add_files)

        self.pause_btn = QPushButton(f"⏸️ {_('btn_pause_queue')}")
        self.pause_btn.clicked.connect(self.on_toggle_pause)

        self.cancel_btn = QPushButton(f"⏹️ {_('btn_cancel_task')}")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.on_cancel_task)

        self.cancel_all_btn = QPushButton(f"🛑 {_('btn_cancel_all')}")
        self.cancel_all_btn.setEnabled(False)
        self.cancel_all_btn.clicked.connect(self.on_cancel_all)

        self.retry_btn = QPushButton(f"🔄 {_('btn_retry_task')}")
        self.retry_btn.setEnabled(False)
        self.retry_btn.clicked.connect(self.on_retry_task)

        self.log_btn = QPushButton(f"📄 {_('btn_view_log')}")
        self.log_btn.setEnabled(False)
        self.log_btn.clicked.connect(self.on_view_log)

        self.clear_btn = QPushButton(f"🧹 {_('btn_clear_finished')}")
        self.clear_btn.clicked.connect(self.qm.clear_finished)

        close_btn = QPushButton(_("btn_close"))
        close_btn.clicked.connect(self.hide)

        btn_layout.addWidget(self.add_btn)
        btn_layout.addWidget(self.pause_btn)
        btn_layout.addWidget(self.cancel_btn)
        btn_layout.addWidget(self.cancel_all_btn)
        btn_layout.addWidget(self.retry_btn)
        btn_layout.addWidget(self.log_btn)
        btn_layout.addWidget(self.clear_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        # Подписка на сигналы менеджера очереди
        self.qm.queue_updated.connect(self.refresh_table)
        self.qm.task_progress.connect(self.on_task_progress)
        self.qm.task_stats.connect(self.on_task_stats)

        self.refresh_table()

    def _status_text(self, status: TaskStatus) -> str:
        mapping = {
            TaskStatus.QUEUED: f"⏳ {_('status_queued')}",
            TaskStatus.RUNNING: f"⚙️ {_('status_running')}",
            TaskStatus.COMPLETED: f"✅ {_('status_done')}",
            TaskStatus.FAILED: f"❌ {_('status_conversion_error')}",
            TaskStatus.CANCELED: f"🚫 {_('status_canceled')}",
        }
        return mapping.get(status, status.value)

    def refresh_table(self):
        selected_id = self._get_selected_task_id()
        self.table.setRowCount(0)

        for row, task in enumerate(self.qm.tasks):
            self.table.insertRow(row)

            title_item = QTableWidgetItem(task.title)
            title_item.setData(Qt.ItemDataRole.UserRole, task.task_id)
            title_item.setToolTip(f"{task.input_path}\n→ {task.output_path}")

            prof = get_profile_by_key(task.profile_key)
            prof_name = prof.get("display_name", task.profile_key)
            if task.bitrate_mbps:
                prof_name += f" ({task.bitrate_mbps}M)"
            prof_item = QTableWidgetItem(prof_name)

            pbar = QProgressBar()
            pbar.setRange(0, 100)
            pbar.setValue(task.progress)
            pbar.setTextVisible(True)

            spd_eta = self._format_stats(task.speed, task.fps, task.eta)
            spd_item = QTableWidgetItem(spd_eta)
            spd_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            status_item = QTableWidgetItem(self._status_text(task.status))
            if task.status == TaskStatus.FAILED and task.error_message:
                status_item.setToolTip(task.error_message)

            self.table.setItem(row, 0, title_item)
            self.table.setItem(row, 1, prof_item)
            self.table.setCellWidget(row, 2, pbar)
            self.table.setItem(row, 3, spd_item)
            self.table.setItem(row, 4, status_item)

            if task.task_id == selected_id:
                self.table.setCurrentCell(row, 0)

        self._update_buttons()
        self._update_overall_bar()

    def _format_stats(self, speed: str, fps: float, eta: str) -> str:
        parts = [p for p in (speed, f"{fps:.0f} fps" if fps else "", f"ETA {eta}" if eta else "") if p]
        return "  ·  ".join(parts) if parts else "—"

    def _update_overall_bar(self):
        done, total = self.qm.overall_progress()
        self.overall_label.setText(_("lbl_overall_progress").format(done=done, total=total))
        if total == 0:
            self.overall_pbar.setValue(0)
        else:
            # Учитываем процент текущей активной задачи для плавности общего бара
            running_frac = sum(
                t.progress / 100.0 for t in self.qm.tasks if t.status == TaskStatus.RUNNING
            )
            self.overall_pbar.setValue(int(((done + running_frac) / total) * 100))

        self.cancel_all_btn.setEnabled(self.qm.has_active_tasks)
        if self.qm.is_paused:
            self.pause_btn.setText(f"▶️ {_('btn_resume_queue')}")
        else:
            self.pause_btn.setText(f"⏸️ {_('btn_pause_queue')}")

    def on_task_progress(self, task_id: str, percent: int, speed: str, eta: str):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == task_id:
                pbar = self.table.cellWidget(row, 2)
                if isinstance(pbar, QProgressBar):
                    pbar.setValue(percent)
                break
        self._update_overall_bar()

    def on_task_stats(self, task_id: str, snap):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == task_id:
                spd_item = self.table.item(row, 3)
                if spd_item:
                    spd_item.setText(self._format_stats(snap.speed_text, snap.fps, snap.eta_text))
                break

    def on_toggle_pause(self):
        if self.qm.is_paused:
            self.qm.resume()
        else:
            self.qm.pause()
        self._update_overall_bar()

    def on_cancel_all(self):
        self.qm.cancel_all()

    def _get_selected_task_id(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        row = rows[0].row() if rows else self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_buttons(self):
        tid = self._get_selected_task_id()
        task = self.qm.get_task(tid) if tid else None
        if not task:
            self.cancel_btn.setEnabled(False)
            self.retry_btn.setEnabled(False)
            self.log_btn.setEnabled(False)
            return

        self.cancel_btn.setEnabled(task.status in (TaskStatus.QUEUED, TaskStatus.RUNNING))
        self.retry_btn.setEnabled(task.status in (TaskStatus.FAILED, TaskStatus.CANCELED))
        self.log_btn.setEnabled(True)

    def on_add_files(self):
        dlg = _AddFilesToQueueDialog(self, self.config)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            prof_key = dlg.profile_combo.currentData()
            bitrate = dlg.bitrate_spin.value() or None
            del_src = dlg.delete_src_chk.isChecked()

            for filepath in dlg.selected_files:
                directory, filename = os.path.split(filepath)
                name_no_ext, _ext = os.path.splitext(filename)
                suffix = f" ({bitrate}M)" if bitrate else " (transcoded)"
                out_ext = get_profile_output_ext(prof_key, filepath)
                out_path = os.path.join(directory, f"{name_no_ext}{suffix}{out_ext}")

                task = TranscodeTask(
                    title=filename,
                    input_path=filepath,
                    output_path=out_path,
                    profile_key=prof_key,
                    bitrate_mbps=bitrate,
                    delete_source=del_src,
                )
                self.qm.enqueue(task)

    def on_cancel_task(self):
        tid = self._get_selected_task_id()
        if tid:
            self.qm.cancel_task(tid)

    def on_retry_task(self):
        tid = self._get_selected_task_id()
        if tid:
            self.qm.retry_task(tid)

    def on_view_log(self):
        tid = self._get_selected_task_id()
        task = self.qm.get_task(tid) if tid else None
        if not task:
            return

        dlg = QDialog(self)
        dlg.setWindowTitle(f"FFmpeg Log — {task.title}")
        dlg.resize(720, 440)
        layout = QVBoxLayout(dlg)

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setPlainText("\n".join(task.logs) if task.logs else task.error_message or "—")
        layout.addWidget(text_edit)

        close_btn = QPushButton(_("btn_close"))
        close_btn.clicked.connect(dlg.accept)
        layout.addWidget(close_btn)
        dlg.exec()