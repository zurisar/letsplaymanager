import os
from PyQt6.QtCore import QTime, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QTextEdit, QTimeEdit, QVBoxLayout, QWidget,
)

from core.config import _
from core.ffmpeg_process import FFmpegProcess, FFprobeProcess, MediaInfo, ProgressSnapshot
from core.integrations.obs_markers import (
    import_markers_from_json_file,
    markers_to_segments,
    resolve_episode_markers,
    save_segments_to_db,
)
from core.segment_engine import (
    Segment,
    build_split_tasks,
    format_timestamp,
    load_segments_from_file,
    validate_segments,
)
from core.transcoder import TranscodeTask, get_all_profiles


class CutRowWidget(QWidget):
    """Виджет одной строки отрезка (начало, длительность, быстрые кнопки, метка)."""

    removed = pyqtSignal(object)

    def __init__(self, index: int, segment: Segment | None = None, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)

        self.lbl_index = QLabel(f"{index}.")
        self.lbl_index.setFixedWidth(24)
        layout.addWidget(self.lbl_index)

        layout.addWidget(QLabel(_("lbl_start")))
        self.time_start = QTimeEdit()
        self.time_start.setDisplayFormat("HH:mm:ss")
        layout.addWidget(self.time_start)

        layout.addWidget(QLabel(_("lbl_duration")))
        self.time_duration = QTimeEdit()
        self.time_duration.setDisplayFormat("HH:mm:ss")
        self.time_duration.setTime(QTime(0, 1, 0))
        layout.addWidget(self.time_duration)

        for secs, key in ((15, "btn_add_15s"), (30, "btn_add_30s"), (60, "btn_add_1m")):
            btn = QPushButton(_(key))
            btn.setFixedWidth(52)
            btn.clicked.connect(lambda _chk=False, s=secs: self.add_seconds_to_duration(s))
            layout.addWidget(btn)

        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText(_("placeholder_segment_label"))
        layout.addWidget(self.label_edit, 1)

        btn_del = QPushButton("✕")
        btn_del.setFixedWidth(28)
        btn_del.setToolTip(_("btn_remove_fragment"))
        btn_del.clicked.connect(lambda: self.removed.emit(self))
        layout.addWidget(btn_del)

        if segment is not None:
            self.set_segment(segment)

    def set_index(self, index: int) -> None:
        self.lbl_index.setText(f"{index}.")

    def add_seconds_to_duration(self, secs: int) -> None:
        self.time_duration.setTime(self.time_duration.time().addSecs(secs))

    def set_segment(self, seg: Segment) -> None:
        self.time_start.setTime(QTime(0, 0, 0).addSecs(int(round(seg.start))))
        dur = max(1, int(round(seg.duration)))
        self.time_duration.setTime(QTime(0, 0, 0).addSecs(dur))
        self.label_edit.setText(seg.label or "")

    def to_segment(self) -> Segment:
        zero = QTime(0, 0, 0)
        start_sec = float(zero.secsTo(self.time_start.time()))
        dur_sec = float(zero.secsTo(self.time_duration.time()))
        return Segment(
            start=start_sec,
            end=start_sec + dur_sec,
            label=self.label_edit.text().strip(),
            marker_type="short",
        )


class SegmentSplitWidget(QWidget):
    """Переиспользуемый виджет нарезки файла на сегменты.

    - is_shorts=True: режим Shorts (папка <dir>/shorts/, по умолчанию для файла эпизода).
    - is_shorts=False: произвольное разделение (любой файл, папка рядом или на выбор).
    """

    def __init__(
        self,
        config: dict | None = None,
        source_file: str = "",
        is_shorts: bool = True,
        episode_id: int | None = None,
        allow_mode_switch: bool = False,
        show_profile_selector: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.config = config or {}
        self.is_shorts = is_shorts
        self.episode_id = episode_id
        self.media_info: MediaInfo | None = None
        self._probe: FFprobeProcess | None = None
        self.rows: list[CutRowWidget] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Исходный файл + длительность
        file_row = QHBoxLayout()
        self.file_input = QLineEdit(source_file)
        self.file_input.setReadOnly(True)
        btn_browse = QPushButton(_("btn_browse"))
        btn_browse.clicked.connect(self.browse_file)
        self.duration_label = QLabel("")
        self.duration_label.setMinimumWidth(90)

        file_row.addWidget(QLabel(_("lbl_source_file")))
        file_row.addWidget(self.file_input, 1)
        file_row.addWidget(self.duration_label)
        file_row.addWidget(btn_browse)
        layout.addLayout(file_row)

        # Режим isShorts + папка вывода (для транскодера и режима is_shorts=False)
        out_row = QHBoxLayout()
        self.shorts_mode_chk = QCheckBox(_("chk_shorts_mode"))
        self.shorts_mode_chk.setToolTip(_("tooltip_shorts_mode"))
        self.shorts_mode_chk.setChecked(self.is_shorts)
        self.shorts_mode_chk.toggled.connect(self._on_mode_toggled)
        self.shorts_mode_chk.setVisible(allow_mode_switch)
        out_row.addWidget(self.shorts_mode_chk)

        self.out_dir_label = QLabel(_("lbl_output_folder"))
        self.out_dir_input = QLineEdit()
        self.out_dir_input.setPlaceholderText(_("placeholder_same_folder"))
        self.btn_out_dir = QPushButton(_("btn_browse"))
        self.btn_out_dir.clicked.connect(self._browse_output_dir)

        out_row.addWidget(self.out_dir_label)
        out_row.addWidget(self.out_dir_input, 1)
        out_row.addWidget(self.btn_out_dir)
        layout.addLayout(out_row)

        # Панель управления отрезками + импорт таймстампов
        ctrl_row = QHBoxLayout()
        btn_add = QPushButton(f"➕ {_('btn_add_fragment')}")
        btn_add.clicked.connect(lambda: self.add_row())
        ctrl_row.addWidget(btn_add)

        btn_import = QPushButton(f"📥 {_('btn_import_timestamps')}")
        btn_import.setToolTip(_("tooltip_import_timestamps"))
        btn_import.clicked.connect(self._import_markers)
        ctrl_row.addWidget(btn_import)

        self.btn_save_db = QPushButton(f"💾 {_('btn_save_markers_db')}")
        self.btn_save_db.clicked.connect(lambda: self._save_markers_to_db(silent=False))
        ctrl_row.addWidget(self.btn_save_db)

        ctrl_row.addStretch()

        btn_clear = QPushButton(_("btn_clear_segments"))
        btn_clear.clicked.connect(self.clear_rows)
        ctrl_row.addWidget(btn_clear)
        layout.addLayout(ctrl_row)

        # Список строк
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.rows_container = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_container)
        self.rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll_area.setWidget(self.rows_container)
        layout.addWidget(self.scroll_area, 1)

        # Опции кодирования: быстрая копия или точный рендер / 60 FPS + профиль
        opt_row = QHBoxLayout()
        self.precise_chk = QCheckBox(_("chk_precise_cut"))
        self.precise_chk.setToolTip(_("tooltip_precise_cut"))
        self.precise_chk.toggled.connect(self._update_encode_controls)
        opt_row.addWidget(self.precise_chk)

        self.fps_chk = QCheckBox(_("chk_normalize_fps"))
        self.fps_chk.setToolTip(_("tooltip_normalize_fps"))
        self.fps_chk.toggled.connect(self._update_encode_controls)
        opt_row.addWidget(self.fps_chk)

        opt_row.addSpacing(12)
        self.profile_label = QLabel(_("lbl_transcode_profile"))
        self.profile_combo = QComboBox()
        self._populate_profiles()
        self.profile_label.setVisible(show_profile_selector)
        self.profile_combo.setVisible(show_profile_selector)
        opt_row.addWidget(self.profile_label)
        opt_row.addWidget(self.profile_combo, 1)
        layout.addLayout(opt_row)

        self._on_mode_toggled(self.is_shorts)
        self._update_encode_controls()
        self._update_db_button()
        self.add_row()

        opt_row.addSpacing(12)
        self.profile_label = QLabel(_("lbl_transcode_profile"))
        self.profile_combo = QComboBox()
        self._populate_profiles()
        self.profile_label.setVisible(show_profile_selector)
        self.profile_combo.setVisible(show_profile_selector)
        opt_row.addWidget(self.profile_label)
        opt_row.addWidget(self.profile_combo, 1)
        layout.addLayout(opt_row)

        if source_file and os.path.exists(source_file):
            self._start_probe(source_file)

    # -- настройка UI

    def _populate_profiles(self) -> None:
        from core.transcoder import get_sorted_profiles, pick_default_profile_key

        self.profile_combo.clear()
        profiles = get_sorted_profiles(
            default_codec=self.config.get("default_codec", ""),
            exclude_keys=("move_only", "remux"),
        )
        default_key = pick_default_profile_key(self.config, profiles)
        default_idx = 0
        for prof in profiles:
            self.profile_combo.addItem(prof["display_name"], prof["key"])
            if prof["key"] == default_key:
                default_idx = self.profile_combo.count() - 1
        if self.profile_combo.count() > 0:
            self.profile_combo.setCurrentIndex(default_idx)

    def _on_mode_toggled(self, checked: bool) -> None:
        self.is_shorts = checked
        show_out = not checked
        self.out_dir_label.setVisible(show_out)
        self.out_dir_input.setVisible(show_out)
        self.btn_out_dir.setVisible(show_out)

    def _update_encode_controls(self) -> None:
        need_encode = self.precise_chk.isChecked() or self.fps_chk.isChecked()
        self.profile_combo.setEnabled(need_encode)

    # -- файлы и probe

    def browse_file(self) -> None:
        start_dir = (
            os.path.dirname(self.file_input.text().strip())
            or self.config.get("renders_folder", "")
            or self.config.get("recordings_folder", "")
        )
        flt = _("filter_video_files")
        if "(*." not in flt:
            flt = "Video Files (*.mp4 *.mkv *.mov *.avi *.flv *.ts *.webm);;All Files (*.*)"
        file, _flt = QFileDialog.getOpenFileName(
            self, _("dialog_select_source"), start_dir, flt
        )
        if file:
            self.set_episode_id(None)
            self.set_source_file(file)

    def set_source_file(self, path: str) -> None:
        self.file_input.setText(path)
        self.media_info = None
        self.duration_label.setText("")
        if path and os.path.exists(path):
            self._start_probe(path)

    def set_episode_id(self, episode_id: int | None) -> None:
        self.episode_id = episode_id
        self._update_db_button()

    def _update_db_button(self) -> None:
        has_ep = self.episode_id is not None
        self.btn_save_db.setEnabled(has_ep)
        self.btn_save_db.setToolTip("" if has_ep else _("tooltip_save_markers_db_disabled"))

    def _browse_output_dir(self) -> None:
        start_dir = self.out_dir_input.text().strip() or os.path.dirname(self.file_input.text().strip())
        folder = QFileDialog.getExistingDirectory(self, _("dlg_select_output_folder"), start_dir)
        if folder:
            self.out_dir_input.setText(folder)

    def _start_probe(self, path: str) -> None:
        if self._probe is not None:
            self._probe.cancel()
        self.duration_label.setText("...")
        self._probe = FFprobeProcess(path, parent=self)
        self._probe.finished.connect(self._on_probed)
        self._probe.start()

    def _on_probed(self, ok: bool, info) -> None:
        self.media_info = info if ok else None
        if self.media_info and self.media_info.duration > 0:
            self.duration_label.setText(format_timestamp(self.media_info.duration, False))
        else:
            self.duration_label.setText("")

    # -- строки отрезков

    def add_row(self, segment: Segment | None = None) -> CutRowWidget:
        row = CutRowWidget(len(self.rows) + 1, segment=segment, parent=self.rows_container)
        row.removed.connect(self._remove_specific_row)
        self.rows.append(row)
        self.rows_layout.addWidget(row)
        return row

    def _remove_specific_row(self, row: CutRowWidget) -> None:
        if len(self.rows) <= 1:
            return
        if row in self.rows:
            self.rows.remove(row)
            self.rows_layout.removeWidget(row)
            row.deleteLater()
            self._reindex_rows()

    def clear_rows(self) -> None:
        for row in self.rows:
            self.rows_layout.removeWidget(row)
            row.deleteLater()
        self.rows.clear()
        self.add_row()

    def set_segments(self, segments: list[Segment]) -> None:
        for row in self.rows:
            self.rows_layout.removeWidget(row)
            row.deleteLater()
        self.rows.clear()
        if not segments:
            self.add_row()
            return
        for seg in segments:
            self.add_row(seg)

    def _reindex_rows(self) -> None:
        for idx, row in enumerate(self.rows, start=1):
            row.set_index(idx)

    # -- импорт таймстампов

    def _import_markers(self) -> None:
        """Единый импорт маркеров: БД -> файл в папке эпизода -> диалог выбора файла."""
        src = self.file_input.text().strip()
        ep_folder = os.path.dirname(src) if src else ""
        dur = self.media_info.duration if self.media_info else None

        if self.episode_id is not None:
            resolved = resolve_episode_markers(
                self.episode_id,
                episode_folder=ep_folder,
                video_path=src,
                auto_import_to_db=True,
            )
            if resolved.markers:
                segments = markers_to_segments(
                    resolved.markers,
                    default_duration=60.0,
                    media_duration=dur,
                )
                self.set_segments(segments)
                return

        path, _flt = QFileDialog.getOpenFileName(
            self,
            _("dlg_import_timestamps"),
            ep_folder,
            "Timestamps (*.markers.json *.json *.jsonl *.txt);;All Files (*.*)",
        )
        if not path:
            return

        ext = os.path.splitext(path)[1].lower()
        try:
            if ext in (".json", ".jsonl") and self.episode_id is not None:
                import_markers_from_json_file(
                    episode_id=self.episode_id,
                    json_path=path,
                    episode_folder=ep_folder,
                    copy_to_episode=True,
                    copy_screenshots=False,
                )
                resolved = resolve_episode_markers(
                    self.episode_id,
                    episode_folder=ep_folder,
                    video_path=src,
                    auto_import_to_db=False,
                )
                segments = markers_to_segments(
                    resolved.markers,
                    default_duration=60.0,
                    media_duration=dur,
                )
            else:
                segments = load_segments_from_file(path, default_duration=60.0, media_duration=dur)
        except OSError as e:
            QMessageBox.warning(self, _("msg_title_error"), str(e))
            return

        if not segments:
            QMessageBox.information(self, _("msg_title_info"), _("msg_no_timestamps_found"))
            return
        self.set_segments(segments)

    def _save_markers_to_db(self, silent: bool = False) -> None:
        if self.episode_id is None:
            return
        segments = [s for s in self.get_segments() if s.is_valid]
        if not segments:
            return
        for s in segments:
            s.marker_type = "short" if self.is_shorts else "chapter"
            s.source = "manual"
        count = save_segments_to_db(self.episode_id, segments)
        if not silent:
            QMessageBox.information(
                self,
                _("markers_mgr_title"),
                _("msg_markers_saved_db").format(count=count),
            )

    # -- сборка задач через SegmentEngine

    def get_segments(self) -> list[Segment]:
        return [row.to_segment() for row in self.rows]

    def build_tasks(self, profile_key_override: str | None = None) -> tuple[list[TranscodeTask], list[str]]:
        input_file = self.file_input.text().strip()
        if not input_file or not os.path.exists(input_file):
            return [], [_("err_source_not_found")]

        segments = self.get_segments()
        dur = self.media_info.duration if self.media_info else None
        errors = validate_segments(segments, media_duration=dur, allow_overlap=True)
        if errors:
            return [], errors

        if self.episode_id is not None:
            self._save_markers_to_db(silent=True)

        target_fps = 60 if self.fps_chk.isChecked() else None
        precise = self.precise_chk.isChecked()
        profile_key = profile_key_override or self.profile_combo.currentData() or "cpu_x264"

        tasks = build_split_tasks(
            input_path=input_file,
            segments=segments,
            is_shorts=self.is_shorts,
            output_dir=self.out_dir_input.text().strip(),
            precise=precise,
            profile_key=profile_key,
            target_fps=target_fps,
        )
        return tasks, []

    def cancel_probe(self) -> None:
        if self._probe is not None:
            self._probe.cancel()


class ShortsCutterDialog(QDialog):
    """Автономный диалог нарезки Shorts на базе SegmentEngine и FFmpegProcess."""

    def __init__(self, parent, source_file: str = "", episode_id: int | None = None):
        super().__init__(parent)
        self.setWindowTitle(_("title_shorts_cutter"))
        self.resize(840, 500)

        self.config = parent.config if hasattr(parent, "config") else {}
        self._tasks: list[TranscodeTask] = []
        self._current_index: int = 0
        self._current_proc: FFmpegProcess | None = None
        self._canceled: bool = False

        layout = QVBoxLayout(self)

        self.split_widget = SegmentSplitWidget(
            config=self.config,
            source_file=source_file,
            is_shorts=True,
            episode_id=episode_id,
            allow_mode_switch=False,
            parent=self,
        )
        layout.addWidget(self.split_widget, 1)

        # Прогресс и лог (показываются при запуске)
        self.status_label = QLabel("")
        self.status_label.setVisible(False)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(120)
        self.log_box.setVisible(False)
        layout.addWidget(self.log_box)

        btn_row = QHBoxLayout()
        self.btn_cut = QPushButton(_("btn_cut"))
        self.btn_cut.setStyleSheet(
            "background-color: #2e7d32; color: white; font-weight: bold; padding: 8px 16px;"
        )
        self.btn_cut.clicked.connect(self.start_cutting)

        self.btn_cancel = QPushButton(_("btn_cancel"))
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)

        btn_row.addWidget(self.btn_cut)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_cancel)
        layout.addLayout(btn_row)

    def start_cutting(self) -> None:
        tasks, errors = self.split_widget.build_tasks()
        if errors:
            QMessageBox.warning(self, _("msg_title_error"), "\n".join(errors))
            return
        if not tasks:
            return

        self._tasks = tasks
        self._current_index = 0
        self._canceled = False

        self.split_widget.setEnabled(False)
        self.btn_cut.setEnabled(False)
        self.status_label.setVisible(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.log_box.setVisible(True)
        self.log_box.clear()

        self._run_next()

    def _run_next(self) -> None:
        if self._canceled or self._current_index >= len(self._tasks):
            self._finish_all()
            return

        task = self._tasks[self._current_index]
        os.makedirs(os.path.dirname(os.path.abspath(task.output_path)), exist_ok=True)

        total = len(self._tasks)
        num = self._current_index + 1
        self.status_label.setText(f"[{num}/{total}] {task.title}")
        self.log_box.append(_("msg_cutting_fragment").format(out_name=task.title))

        self._current_proc = FFmpegProcess(
            task.raw_args or [],
            duration=task.expected_duration or 0.0,
            parent=self,
        )
        self._current_proc.progress.connect(self._on_progress)
        self._current_proc.finished.connect(self._on_task_finished)
        self._current_proc.start()

    def _on_progress(self, snap: ProgressSnapshot) -> None:
        total = max(1, len(self._tasks))
        overall = ((self._current_index + snap.percent / 100.0) / total) * 100.0
        self.progress_bar.setValue(int(overall))

        task = self._tasks[self._current_index]
        stats = " · ".join(
            p for p in (snap.speed_text, f"ETA {snap.eta_text}" if snap.eta_text else "") if p
        )
        suffix = f" ({stats})" if stats else ""
        self.status_label.setText(
            f"[{self._current_index + 1}/{total}] {task.title} — {int(snap.percent)}%{suffix}"
        )

    def _on_task_finished(self, ok: bool, message: str) -> None:
        task = self._tasks[self._current_index]
        if not ok:
            self.log_box.append(_("msg_error").format(message=message))
            if self._canceled and os.path.exists(task.output_path):
                try:
                    os.remove(task.output_path)
                except OSError:
                    pass
        self._current_proc = None
        self._current_index += 1
        self._run_next()

    def _finish_all(self) -> None:
        self.split_widget.setEnabled(True)
        self.btn_cut.setEnabled(True)
        if self._canceled:
            self.status_label.setText(_("status_canceled"))
            self.log_box.append(_("status_canceled"))
        else:
            self.progress_bar.setValue(100)
            self.status_label.setText(_("msg_all_fragments_cut"))
            self.log_box.append(_("msg_all_fragments_cut"))

    def _on_cancel_clicked(self) -> None:
        if self._current_proc is not None:
            self._canceled = True
            self._current_proc.cancel()
        else:
            self.reject()

    def closeEvent(self, event) -> None:
        self.split_widget.cancel_probe()
        if self._current_proc is not None:
            self._canceled = True
            self._current_proc.cancel()
        super().closeEvent(event)