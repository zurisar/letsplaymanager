import os

from PyQt6.QtCore import QTime, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QMessageBox, QProgressBar, QPushButton, QRadioButton, QScrollArea,
    QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
    QTabWidget, QTextEdit, QTimeEdit, QVBoxLayout, QWidget, QColorDialog,
    QFontComboBox
)

from core.config import _, save_config
from core.ffmpeg_process import FFprobeProcess, MediaInfo, probe_media
from core.segment_engine import (
    Segment,
    build_audio_command,
    build_chapters_command,
    build_concat_files_command,
    build_cut_concat_command,
    build_trim_command,
    format_timestamp,
    invert_segments,
    load_segments_from_file,
    validate_segments,
)
from core.transcoder import (
    TaskStatus,
    TranscodeQueueManager,
    TranscodeTask,
    describe_profile_target,
    estimate_output_size_bytes,
    format_filesize,
    format_profile_audio_summary,
    get_profile_by_key,
    get_profile_output_ext,
    get_sorted_profiles,
    pick_default_profile_key,
)
from core.integrations.obs_markers import (
    import_markers_from_json_file,
    markers_to_segments,
    resolve_episode_markers,
    save_segments_to_db,
)
from core.subtitle_engine import (
    SubtitleEntry,
    SubtitleStyle,
    build_burn_subtitles_command,
    build_smart_subtitles_pipeline,
)
from core.audio_preflight import AudioPreflightWorker, AudioTrackReport
from gui.dialogs.shorts_cutter_dialog import SegmentSplitWidget
from gui.dialogs.transcode_preset_dialog import TranscodePresetDialog

_VIDEO_FILTER = "Video Files (*.mp4 *.mkv *.mov *.avi *.flv *.ts *.webm);;All Files (*.*)"
_AUDIO_FILTER = "Audio Files (*.wav *.mp3 *.flac *.aac *.ogg *.m4a *.opus);;All Files (*.*)"
_SUBS_FILTER = "Subtitles (*.srt *.ass *.ssa);;All Files (*.*)"


class _RangeRowWidget(QWidget):
    """Строка интервала (От / До / Подпись) для вырезания фрагментов и записи глав."""

    def __init__(self, with_label: bool = False, segment: Segment | None = None, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)

        layout.addWidget(QLabel(_("lbl_start")))
        self.start_edit = QTimeEdit()
        self.start_edit.setDisplayFormat("HH:mm:ss")
        layout.addWidget(self.start_edit)

        layout.addWidget(QLabel(_("lbl_end")))
        self.end_edit = QTimeEdit()
        self.end_edit.setDisplayFormat("HH:mm:ss")
        self.end_edit.setTime(QTime(0, 1, 0))
        layout.addWidget(self.end_edit)

        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText(_("placeholder_chapter_title"))
        self.label_edit.setVisible(with_label)
        layout.addWidget(self.label_edit, 1)

        self.btn_del = QPushButton("✕")
        self.btn_del.setFixedWidth(28)
        layout.addWidget(self.btn_del)

        if segment is not None:
            self.start_edit.setTime(QTime(0, 0, 0).addSecs(int(round(segment.start))))
            self.end_edit.setTime(QTime(0, 0, 0).addSecs(int(round(segment.end))))
            self.label_edit.setText(segment.label or "")

    def to_segment(self) -> Segment:
        zero = QTime(0, 0, 0)
        return Segment(
            start=float(zero.secsTo(self.start_edit.time())),
            end=float(zero.secsTo(self.end_edit.time())),
            label=self.label_edit.text().strip(),
        )

class _SubtitleRowWidget(QWidget):
    """Строка ручного субтитра: начало, длительность (сек), текст, удаление."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)

        layout.addWidget(QLabel(_("lbl_start")))
        self.start_edit = QTimeEdit()
        self.start_edit.setDisplayFormat("HH:mm:ss")
        layout.addWidget(self.start_edit)

        layout.addWidget(QLabel(_("lbl_duration")))
        self.dur_spin = QSpinBox()
        self.dur_spin.setRange(1, 300)
        self.dur_spin.setValue(4)
        self.dur_spin.setSuffix(f" {_('unit_sec_short')}")
        layout.addWidget(self.dur_spin)

        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText(_("placeholder_subtitle_text"))
        layout.addWidget(self.text_edit, 1)

        self.btn_del = QPushButton("✕")
        self.btn_del.setFixedWidth(28)
        layout.addWidget(self.btn_del)

    def to_entry(self) -> SubtitleEntry:
        zero = QTime(0, 0, 0)
        return SubtitleEntry(
            start=float(zero.secsTo(self.start_edit.time())),
            duration=float(self.dur_spin.value()),
            text=self.text_edit.text().strip(),
        )

class TranscoderDialog(QDialog):
    """Немодальное окно Transcoder 2.0: вкладки операций, общая панель профиля и очередь."""

    def __init__(self, parent, config: dict, queue_manager: TranscodeQueueManager):
        super().__init__(parent)
        self.config = config
        self.qm = queue_manager
        self._trim_media_info: MediaInfo | None = None
        self._tc_media_info: MediaInfo | None = None
        self._tc_probe: FFprobeProcess | None = None
        self._trim_probe: FFprobeProcess | None = None
        self._cut_rows: list[_RangeRowWidget] = []
        self._chapter_rows: list[_RangeRowWidget] = []
        self._batch_files: list[str] = []
        self._episode_id: int | None = None
        self._subs_rows: list[_SubtitleRowWidget] = []
        self._subs_color_hex: str = "#FFFFFF"
        self._subs_media_info: MediaInfo | None = None
        self._subs_probe: FFprobeProcess | None = None
        self._preflight_worker: AudioPreflightWorker | None = None

        self.setWindowTitle(_("title_transcoder_queue"))
        self.resize(980, 720)
        self.setModal(False)

        root = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Vertical)

        # Верхняя область: вкладки операций + общая панель выбора профиля
        top_container = QWidget()
        top_layout = QVBoxLayout(top_container)
        top_layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_transcode_tab(), f"🎞️ {_('tab_transcode')}")
        self.tabs.addTab(self._build_trim_tab(), f"✂️ {_('tab_trim_cut')}")
        self.tabs.addTab(self._build_concat_tab(), f"🔗 {_('tab_concat')}")
        self.tabs.addTab(self._build_audio_tab(), f"🎵 {_('tab_audio')}")
        self.tabs.addTab(self._build_split_tab(), f"📐 {_('tab_split')}")
        self.tabs.addTab(self._build_subtitles_tab(), f"💬 {_('tab_subtitles')}")
        top_layout.addWidget(self.tabs, 1)

        top_layout.addWidget(self._build_global_profile_bar())
        splitter.addWidget(top_container)

        # Нижняя область: очередь задач
        splitter.addWidget(self._build_queue_panel())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter)

        # Подписка на сигналы очереди
        self.qm.queue_updated.connect(self.refresh_table)
        self.qm.task_progress.connect(self.on_task_progress)
        self.qm.task_stats.connect(self.on_task_stats)

        self._reload_all_profile_combos()
        self.refresh_table()

    # ================================================================
    # Общая панель профиля (между вкладками и очередью)
    # ================================================================

    def _build_global_profile_bar(self) -> QFrame:
        bar = QFrame()
        bar.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 6, 8, 6)

        lbl = QLabel(f"<b>{_('lbl_transcode_profile')}</b>")
        layout.addWidget(lbl)

        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._on_global_profile_changed)
        layout.addWidget(self.profile_combo, 1)

        btn_presets = QPushButton(f"⚙️ {_('btn_manage_presets')}")
        btn_presets.clicked.connect(self._open_preset_manager)
        layout.addWidget(btn_presets)
        return bar

    def _default_dir(self) -> str:
        return self.config.get("renders_folder", "") or self.config.get("recordings_folder", "")

    def _remember_profile(self, profile_key: str) -> None:
        if not profile_key or self.config.get("last_transcoder_profile") == profile_key:
            return
        self.config["last_transcoder_profile"] = profile_key
        parent = self.parent()
        if parent is not None and hasattr(parent, "save_current_config"):
            parent.save_current_config()
        else:
            cfg_file = getattr(parent, "config_filename", "config.json") if parent else "config.json"
            save_config(self.config, cfg_file)

    def _active_profile_key(self, require_encode: bool = False) -> str:
        """Возвращает выбранный профиль; при require_encode подменяет remux на лучший кодирующий."""
        key = self.profile_combo.currentData() or "remux"
        if not require_encode or key != "remux":
            return key
        encode_profiles = get_sorted_profiles(
            default_codec=self.config.get("default_codec", ""),
            exclude_keys=("move_only", "remux"),
        )
        return encode_profiles[0]["key"] if encode_profiles else "cpu_x264"

    def _reload_all_profile_combos(self) -> None:
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        profiles = get_sorted_profiles(
            default_codec=self.config.get("default_codec", ""),
            exclude_keys=("move_only",),
        )
        default_key = pick_default_profile_key(self.config, profiles)
        selected_idx = 0
        for prof in profiles:
            prefix = "★ " if not prof.get("is_builtin") else ""
            self.profile_combo.addItem(f"{prefix}{prof['display_name']}", prof["key"])
            if prof["key"] == default_key:
                selected_idx = self.profile_combo.count() - 1
        if self.profile_combo.count() > 0:
            self.profile_combo.setCurrentIndex(selected_idx)
        self.profile_combo.blockSignals(False)
        self._on_global_profile_changed()

    def _on_global_profile_changed(self) -> None:
        prof_key = self.profile_combo.currentData() or "remux"
        is_remux = prof_key == "remux"
        self.tc_bitrate_spin.setEnabled(not is_remux)
        self.tc_fps_combo.setEnabled(not is_remux)
        self._remember_profile(prof_key)

        prof = get_profile_by_key(prof_key)
        self.aud_profile_info_lbl.setText(
            _("lbl_current_profile_audio").format(
                profile=prof.get("display_name", prof_key),
                audio=format_profile_audio_summary(prof),
            )
        )

        self._update_tc_preview_panels()

    def _open_preset_manager(self) -> None:
        dlg = TranscodePresetDialog(self)
        dlg.exec()
        if dlg.changed:
            self._reload_all_profile_combos()

    def load_source_file(
        self,
        filepath: str,
        tab_index: int = 0,
        episode_id: int | None = None,
    ) -> None:
        """Подставляет выбранный файл эпизода во вкладки транскодера."""
        if not filepath or not os.path.exists(filepath):
            return

        self._episode_id = episode_id
        self._update_db_marker_buttons()

        # Вкладка 0: Транскодирование
        self._set_tc_files([filepath])

        # Вкладка 1: Обрезка / Главы (+ асинхронный probe)
        self.trim_file_edit.setText(filepath)
        self._trim_media_info = None
        self.trim_dur_lbl.setText("...")
        if self._trim_probe is not None:
            self._trim_probe.cancel()
        self._trim_probe = FFprobeProcess(filepath, parent=self)
        self._trim_probe.finished.connect(self._on_trim_probed)
        self._trim_probe.start()

        # Вкладка 3: Аудио
        self.aud_video_edit.setText(filepath)

        # Вкладка 4: Нарезка
        self.split_widget.set_source_file(filepath)
        if hasattr(self.split_widget, "set_episode_id"):
            self.split_widget.set_episode_id(episode_id)

        # Вкладка 5: Субтитры
        self._subs_set_video(filepath)

        if 0 <= tab_index < self.tabs.count():
            self.tabs.setCurrentIndex(tab_index)

    # ================================================================
    # Вкладка 1: Транскодирование (#21)
    # ================================================================

    def _build_transcode_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        form = QFormLayout()

        files_row = QHBoxLayout()
        self.tc_files_label = QLabel(_("lbl_no_files_selected"))
        self.tc_files_label.setWordWrap(True)
        btn_pick = QPushButton(_("btn_browse"))
        btn_pick.clicked.connect(self._tc_pick_files)
        files_row.addWidget(self.tc_files_label, 1)
        files_row.addWidget(btn_pick)
        form.addRow(_("lbl_source_files"), files_row)

        params_row = QHBoxLayout()
        self.tc_bitrate_spin = QSpinBox()
        self.tc_bitrate_spin.setRange(0, 150)
        self.tc_bitrate_spin.setValue(0)
        self.tc_bitrate_spin.setSpecialValueText(_("lbl_bitrate_auto_profile"))
        self.tc_bitrate_spin.setSuffix(" Mbps")

        self.tc_fps_combo = QComboBox()
        self.tc_fps_combo.addItem(_("fps_original"), None)
        self.tc_fps_combo.addItem("30 FPS", 30)
        self.tc_fps_combo.addItem("60 FPS", 60)

        params_row.addWidget(QLabel(_("lbl_target_bitrate")))
        params_row.addWidget(self.tc_bitrate_spin)
        params_row.addSpacing(16)
        params_row.addWidget(QLabel(_("lbl_target_fps")))
        params_row.addWidget(self.tc_fps_combo)
        params_row.addStretch()
        form.addRow("", params_row)

        out_row = QHBoxLayout()
        self.tc_out_dir = QLineEdit()
        self.tc_out_dir.setPlaceholderText(_("placeholder_same_folder"))
        btn_out = QPushButton(_("btn_browse"))
        btn_out.clicked.connect(lambda: self._pick_dir(self.tc_out_dir))
        out_row.addWidget(self.tc_out_dir, 1)
        out_row.addWidget(btn_out)
        form.addRow(_("lbl_output_folder"), out_row)

        self.tc_delete_src_chk = QCheckBox(_("chk_delete_source_after"))
        form.addRow("", self.tc_delete_src_chk)

        layout.addLayout(form)
        self.tc_bitrate_spin.valueChanged.connect(self._update_tc_preview_panels)
        self.tc_fps_combo.currentIndexChanged.connect(self._update_tc_preview_panels)

        # Панели сравнения: Исходное видео | После кодирования
        compare_frame = QFrame()
        compare_frame.setFrameShape(QFrame.Shape.StyledPanel)
        compare_row = QHBoxLayout(compare_frame)
        compare_row.setContentsMargins(10, 8, 10, 8)

        left_col = QVBoxLayout()
        left_title = QLabel(f"<b>{_('lbl_source_params')}</b>")
        self.tc_before_lbl = QLabel(_("lbl_no_files_selected"))
        self.tc_before_lbl.setWordWrap(True)
        self.tc_before_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        left_col.addWidget(left_title)
        left_col.addWidget(self.tc_before_lbl, 1)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)

        right_col = QVBoxLayout()
        right_title = QLabel(f"<b>{_('lbl_target_params')}</b>")
        self.tc_after_lbl = QLabel("—")
        self.tc_after_lbl.setWordWrap(True)
        self.tc_after_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        right_col.addWidget(right_title)
        right_col.addWidget(self.tc_after_lbl, 1)

        compare_row.addLayout(left_col, 1)
        compare_row.addWidget(sep)
        compare_row.addLayout(right_col, 1)
        layout.addWidget(compare_frame, 1)

        action_row = QHBoxLayout()
        action_row.addStretch()
        btn_add = QPushButton(f"➕ {_('btn_add_to_queue')}")
        btn_add.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        btn_add.clicked.connect(self._tc_enqueue)
        action_row.addWidget(btn_add)
        layout.addLayout(action_row)
        return w

    def _tc_pick_files(self) -> None:
        files, _flt = QFileDialog.getOpenFileNames(
            self, _("dlg_select_video_files"), self._default_dir(), _VIDEO_FILTER
        )
        if files:
            self._set_tc_files(files)

    def _set_tc_files(self, files: list[str]) -> None:
        self._batch_files = list(files)
        self._tc_media_info = None
        if self._tc_probe is not None:
            self._tc_probe.cancel()
            self._tc_probe = None

        if not self._batch_files:
            self.tc_files_label.setText(_("lbl_no_files_selected"))
        elif len(self._batch_files) == 1:
            path = self._batch_files[0]
            self.tc_files_label.setText(os.path.basename(path))
            self.tc_before_lbl.setText(_("lbl_analyzing_file"))
            self._tc_probe = FFprobeProcess(path, parent=self)
            self._tc_probe.finished.connect(self._on_tc_probed)
            self._tc_probe.start()
        else:
            self.tc_files_label.setText(f"{len(self._batch_files)} {_('lbl_files_count_suffix')}")

        self._update_tc_preview_panels()

    def _on_tc_probed(self, ok: bool, info) -> None:
        self._tc_media_info = info if ok else None
        self._update_tc_preview_panels()

    def _update_tc_preview_panels(self) -> None:
        files = self._batch_files
        prof_key = self.profile_combo.currentData() or "remux"
        prof = get_profile_by_key(prof_key)
        bitrate = self.tc_bitrate_spin.value() or None
        target_fps = self.tc_fps_combo.currentData()

        # --- Левая панель (исходник) ---
        if not files:
            self.tc_before_lbl.setText(_("lbl_no_files_selected"))
        elif len(files) > 1:
            total_bytes = sum(os.path.getsize(p) for p in files if os.path.exists(p))
            self.tc_before_lbl.setText(
                f"{_('lbl_files_count')}: {len(files)}\n"
                f"{_('lbl_total_size')}: {format_filesize(total_bytes)}"
            )
        else:
            path = files[0]
            info = self._tc_media_info
            if info is None:
                size_bytes = os.path.getsize(path) if os.path.exists(path) else 0
                self.tc_before_lbl.setText(
                    f"{_('lbl_size')}: {format_filesize(size_bytes)}\n{_('lbl_analyzing_file')}"
                )
            else:
                v_br = f"{info.bitrate / 1_000_000:.1f} Mbps" if info.bitrate else "—"
                fps_txt = f"{info.fps:.2f} FPS" if info.fps else "—"
                size_bytes = info.size or (os.path.getsize(path) if os.path.exists(path) else 0)
                lines = [
                    f"{_('lbl_container_ext')} {info.container.upper() or '—'}  |  {info.resolution_label or '—'}  |  {fps_txt}",
                    f"{_('lbl_video_codec')} {info.vcodec or '—'}  |  {_('lbl_audio_codec')} {info.acodec or '—'}",
                    f"{_('lbl_bitrate_current')}: {v_br}  |  {_('lbl_duration')} {format_timestamp(info.duration, False)}",
                    f"{_('lbl_size')}: {format_filesize(size_bytes)}",
                ]
                self.tc_before_lbl.setText("\n".join(lines))

        # --- Правая панель (после кодирования) ---
        src_sample = files[0] if len(files) == 1 else ""
        target = describe_profile_target(
            prof, bitrate_mbps=bitrate, target_fps=target_fps, source_path=src_sample
        )
        right_lines = [
            f"{_('lbl_container_ext')} {target['container']}  |  {target['fps_text']}",
            f"{_('lbl_video_codec')} {target['vcodec']}  |  {target['rate_text']}",
            f"{_('lbl_audio_codec')} {target['audio_text']}",
        ]

        if len(files) > 1:
            right_lines.append("")
            right_lines.append(_("msg_batch_estimate_warning"))
        elif len(files) == 1 and self._tc_media_info is not None:
            est_bytes = estimate_output_size_bytes(
                self._tc_media_info, prof, bitrate_mbps=bitrate, source_path=src_sample
            )
            if est_bytes is not None:
                orig_bytes = self._tc_media_info.size or (
                    os.path.getsize(src_sample) if os.path.exists(src_sample) else 0
                )
                diff_txt = ""
                if orig_bytes > 0:
                    diff_pct = ((est_bytes - orig_bytes) / orig_bytes) * 100.0
                    sign = "+" if diff_pct > 0 else ""
                    diff_txt = f" ({sign}{diff_pct:.0f}%)"
                right_lines.append(f"{_('lbl_maybe_weight')}: ~{format_filesize(est_bytes)}{diff_txt}")
            else:
                right_lines.append(f"{_('lbl_maybe_weight')}: {_('msg_vbr_estimate_unavailable')}")

        self.tc_after_lbl.setText("\n".join(right_lines))

    def _tc_enqueue(self) -> None:
        if not self._batch_files:
            QMessageBox.warning(self, _("msg_title_error"), _("msg_no_source_file_selected"))
            return
        prof_key = self._active_profile_key(require_encode=False)
        bitrate = self.tc_bitrate_spin.value() or None
        target_fps = self.tc_fps_combo.currentData()
        del_src = self.tc_delete_src_chk.isChecked()
        custom_out_dir = self.tc_out_dir.text().strip()

        for filepath in self._batch_files:
            directory, filename = os.path.split(filepath)
            out_dir = custom_out_dir or directory
            name_no_ext, _ext = os.path.splitext(filename)
            suffix = f" ({bitrate}M)" if bitrate else " (transcoded)"
            out_ext = get_profile_output_ext(prof_key, filepath)
            out_path = os.path.join(out_dir, f"{name_no_ext}{suffix}{out_ext}")

            self.qm.enqueue(
                TranscodeTask(
                    title=filename,
                    input_path=filepath,
                    output_path=out_path,
                    profile_key=prof_key,
                    bitrate_mbps=bitrate,
                    target_fps=target_fps,
                    delete_source=del_src,
                )
            )

        self._set_tc_files([])
        self.tc_files_label.setText(_("lbl_no_files_selected"))


    # ================================================================
    # Вкладка 2: Обрезка / Вырезание / Главы (#22 + #7)
    # ================================================================

    def _build_trim_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        file_row = QHBoxLayout()
        self.trim_file_edit = QLineEdit()
        self.trim_file_edit.setReadOnly(True)
        self.trim_dur_lbl = QLabel("")
        self.trim_dur_lbl.setMinimumWidth(85)
        btn_pick = QPushButton(_("btn_browse"))
        btn_pick.clicked.connect(self._trim_pick_file)
        file_row.addWidget(QLabel(_("lbl_source_file")))
        file_row.addWidget(self.trim_file_edit, 1)
        file_row.addWidget(self.trim_dur_lbl)
        file_row.addWidget(btn_pick)
        layout.addLayout(file_row)

        mode_row = QHBoxLayout()
        self.rb_mode_trim = QRadioButton(_("mode_trim_edges"))
        self.rb_mode_cut = QRadioButton(_("mode_cut_fragments"))
        self.rb_mode_chapters = QRadioButton(_("mode_write_chapters"))
        self.rb_mode_trim.setChecked(True)
        self.rb_mode_trim.toggled.connect(self._on_trim_mode_changed)
        self.rb_mode_cut.toggled.connect(self._on_trim_mode_changed)
        self.rb_mode_chapters.toggled.connect(self._on_trim_mode_changed)
        mode_row.addWidget(self.rb_mode_trim)
        mode_row.addWidget(self.rb_mode_cut)
        mode_row.addWidget(self.rb_mode_chapters)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        self.trim_stack = QStackedWidget()

        # Страница 0: Trim
        p_trim = QWidget()
        pt_lay = QFormLayout(p_trim)
        t_row = QHBoxLayout()
        self.trim_start = QTimeEdit()
        self.trim_start.setDisplayFormat("HH:mm:ss")
        self.trim_end = QTimeEdit()
        self.trim_end.setDisplayFormat("HH:mm:ss")
        t_row.addWidget(QLabel(_("lbl_start")))
        t_row.addWidget(self.trim_start)
        t_row.addSpacing(16)
        t_row.addWidget(QLabel(_("lbl_end")))
        t_row.addWidget(self.trim_end)
        t_row.addStretch()
        pt_lay.addRow(_("lbl_keep_range"), t_row)

        self.trim_precise_chk = QCheckBox(_("chk_precise_cut"))
        self.trim_precise_chk.setToolTip(_("tooltip_precise_cut"))
        pt_lay.addRow("", self.trim_precise_chk)
        self.trim_stack.addWidget(p_trim)

        # Страница 1: Cut & Concat
        p_cut = QWidget()
        pc_lay = QVBoxLayout(p_cut)
        pc_lay.setContentsMargins(0, 0, 0, 0)
        pc_ctrl = QHBoxLayout()
        pc_ctrl.addWidget(QLabel(_("lbl_fragments_to_remove")))
        btn_add_cut = QPushButton(f"➕ {_('btn_add_fragment')}")
        btn_add_cut.clicked.connect(lambda: self._add_range_row(self._cut_rows, self.cut_rows_layout, False))
        btn_imp_cut = QPushButton(f"📥 {_('btn_import_timestamps')}")
        btn_imp_cut.clicked.connect(self._import_cut_markers)
        self.btn_save_cut_db = QPushButton(f"💾 {_('btn_save_markers_db')}")
        self.btn_save_cut_db.clicked.connect(lambda: self._save_cut_markers_to_db(silent=False))
        pc_ctrl.addWidget(btn_add_cut)
        pc_ctrl.addWidget(btn_imp_cut)
        pc_ctrl.addWidget(self.btn_save_cut_db)
        pc_ctrl.addStretch()
        pc_lay.addLayout(pc_ctrl)

        cut_scroll = QScrollArea()
        cut_scroll.setWidgetResizable(True)
        cut_cont = QWidget()
        self.cut_rows_layout = QVBoxLayout(cut_cont)
        self.cut_rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        cut_scroll.setWidget(cut_cont)
        pc_lay.addWidget(cut_scroll, 1)
        self.trim_stack.addWidget(p_cut)

        # Страница 2: Chapters
        p_ch = QWidget()
        pch_lay = QVBoxLayout(p_ch)
        pch_lay.setContentsMargins(0, 0, 0, 0)
        pch_ctrl = QHBoxLayout()
        btn_add_ch = QPushButton(f"➕ {_('btn_add_chapter')}")
        btn_add_ch.clicked.connect(lambda: self._add_range_row(self._chapter_rows, self.ch_rows_layout, True))
        btn_imp_ch = QPushButton(f"📥 {_('btn_import_timestamps')}")
        btn_imp_ch.clicked.connect(self._import_chapters_file)
        self.btn_save_ch_db = QPushButton(f"💾 {_('btn_save_markers_db')}")
        self.btn_save_ch_db.clicked.connect(lambda: self._save_chapters_to_db(silent=False))
        pch_ctrl.addWidget(btn_add_ch)
        pch_ctrl.addWidget(btn_imp_ch)
        pch_ctrl.addWidget(self.btn_save_ch_db)
        pch_ctrl.addStretch()
        pch_lay.addLayout(pch_ctrl)

        ch_scroll = QScrollArea()
        ch_scroll.setWidgetResizable(True)
        ch_cont = QWidget()
        self.ch_rows_layout = QVBoxLayout(ch_cont)
        self.ch_rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        ch_scroll.setWidget(ch_cont)
        pch_lay.addWidget(ch_scroll, 1)
        self.trim_stack.addWidget(p_ch)

        layout.addWidget(self.trim_stack, 1)

        bottom = QHBoxLayout()
        bottom.addStretch()
        btn_go = QPushButton(f"➕ {_('btn_add_to_queue')}")
        btn_go.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        btn_go.clicked.connect(self._trim_enqueue)
        bottom.addWidget(btn_go)
        layout.addLayout(bottom)

        self._add_range_row(self._cut_rows, self.cut_rows_layout, False)
        self._add_range_row(self._chapter_rows, self.ch_rows_layout, True)
        self._on_trim_mode_changed()
        self._update_db_marker_buttons()
        return w

    def _add_range_row(
        self,
        store: list[_RangeRowWidget],
        target_layout: QVBoxLayout,
        with_label: bool,
        segment: Segment | None = None,
    ) -> None:
        row = _RangeRowWidget(with_label=with_label, segment=segment)
        row.btn_del.clicked.connect(lambda: self._remove_range_row(store, target_layout, row))
        store.append(row)
        target_layout.addWidget(row)

    @staticmethod
    def _remove_range_row(
        store: list[_RangeRowWidget], target_layout: QVBoxLayout, row: _RangeRowWidget
    ) -> None:
        if len(store) <= 1:
            return
        if row in store:
            store.remove(row)
            target_layout.removeWidget(row)
            row.deleteLater()

    def _trim_pick_file(self) -> None:
        path, _flt = QFileDialog.getOpenFileName(
            self, _("dialog_select_source"), self._default_dir(), _VIDEO_FILTER
        )
        if not path:
            return
        self._episode_id = None
        self._update_db_marker_buttons()
        self.trim_file_edit.setText(path)
        self._trim_media_info = None
        self.trim_dur_lbl.setText("...")
        if self._trim_probe is not None:
            self._trim_probe.cancel()
        self._trim_probe = FFprobeProcess(path, parent=self)
        self._trim_probe.finished.connect(self._on_trim_probed)
        self._trim_probe.start()

    def _on_trim_probed(self, ok: bool, info) -> None:
        self._trim_media_info = info if ok else None
        if self._trim_media_info and self._trim_media_info.duration > 0:
            dur = self._trim_media_info.duration
            self.trim_dur_lbl.setText(format_timestamp(dur, False))
            self.trim_end.setTime(QTime(0, 0, 0).addSecs(int(round(dur))))
        else:
            self.trim_dur_lbl.setText("")

    def _on_trim_mode_changed(self) -> None:
        if self.rb_mode_trim.isChecked():
            self.trim_stack.setCurrentIndex(0)
        elif self.rb_mode_cut.isChecked():
            self.trim_stack.setCurrentIndex(1)
        else:
            self.trim_stack.setCurrentIndex(2)

    def _update_db_marker_buttons(self) -> None:
        has_ep = self._episode_id is not None
        tip = "" if has_ep else _("tooltip_save_markers_db_disabled")
        for btn in (getattr(self, "btn_save_cut_db", None), getattr(self, "btn_save_ch_db", None)):
            if btn is not None:
                btn.setEnabled(has_ep)
                btn.setToolTip(tip)

    def _resolve_or_pick_segments(self, default_duration: float = 60.0) -> list[Segment]:
        """Единый импорт маркеров: БД -> файл в папке эпизода -> диалог выбора файла."""
        src = self.trim_file_edit.text().strip()
        ep_folder = os.path.dirname(src) if src else ""
        dur = self._trim_media_info.duration if self._trim_media_info else None

        if self._episode_id is not None:
            resolved = resolve_episode_markers(
                self._episode_id,
                episode_folder=ep_folder,
                video_path=src,
                auto_import_to_db=True,
            )
            if resolved.markers:
                return markers_to_segments(
                    resolved.markers,
                    default_duration=default_duration,
                    media_duration=dur,
                )

        path, _flt = QFileDialog.getOpenFileName(
            self,
            _("dlg_import_timestamps"),
            ep_folder or self._default_dir(),
            "Timestamps (*.markers.json *.json *.jsonl *.txt);;All Files (*.*)",
        )
        if not path:
            return []

        ext = os.path.splitext(path)[1].lower()
        try:
            if ext in (".json", ".jsonl") and self._episode_id is not None:
                import_markers_from_json_file(
                    episode_id=self._episode_id,
                    json_path=path,
                    episode_folder=ep_folder,
                    copy_to_episode=True,
                    copy_screenshots=False,
                )
                resolved = resolve_episode_markers(
                    self._episode_id,
                    episode_folder=ep_folder,
                    video_path=src,
                    auto_import_to_db=False,
                )
                return markers_to_segments(
                    resolved.markers,
                    default_duration=default_duration,
                    media_duration=dur,
                )
            return load_segments_from_file(path, default_duration=default_duration, media_duration=dur)
        except OSError as e:
            QMessageBox.warning(self, _("msg_title_error"), str(e))
            return []

    def _import_cut_markers(self) -> None:
        segs = self._resolve_or_pick_segments(default_duration=15.0)
        if not segs:
            return
        segs.sort(key=lambda s: s.start)
        for row in self._cut_rows:
            self.cut_rows_layout.removeWidget(row)
            row.deleteLater()
        self._cut_rows.clear()
        for seg in segs:
            self._add_range_row(self._cut_rows, self.cut_rows_layout, False, segment=seg)

    def _import_chapters_file(self) -> None:
        segs = self._resolve_or_pick_segments(default_duration=60.0)
        if not segs:
            return
        dur = self._trim_media_info.duration if self._trim_media_info else None
        segs.sort(key=lambda s: s.start)
        for i in range(len(segs) - 1):
            if segs[i + 1].start > segs[i].start:
                segs[i].end = segs[i + 1].start
        if dur and dur > segs[-1].start:
            segs[-1].end = dur

        for row in self._chapter_rows:
            self.ch_rows_layout.removeWidget(row)
            row.deleteLater()
        self._chapter_rows.clear()
        for seg in segs:
            self._add_range_row(self._chapter_rows, self.ch_rows_layout, True, segment=seg)

    def _save_cut_markers_to_db(self, silent: bool = False) -> None:
        if self._episode_id is None:
            return
        segs = [r.to_segment() for r in self._cut_rows]
        for s in segs:
            s.marker_type = "cut"
            s.source = "manual"
        valid = [s for s in segs if s.is_valid]
        if not valid:
            return
        count = save_segments_to_db(self._episode_id, valid)
        if not silent:
            QMessageBox.information(
                self,
                _("markers_mgr_title"),
                _("msg_markers_saved_db").format(count=count),
            )

    def _save_chapters_to_db(self, silent: bool = False) -> None:
        if self._episode_id is None:
            return
        segs = [r.to_segment() for r in self._chapter_rows]
        for s in segs:
            s.marker_type = "chapter"
            s.source = "manual"
        valid = [s for s in segs if s.is_valid]
        if not valid:
            return
        count = save_segments_to_db(self._episode_id, valid)
        if not silent:
            QMessageBox.information(
                self,
                _("markers_mgr_title"),
                _("msg_markers_saved_db").format(count=count),
            )

    def _trim_enqueue(self) -> None:
        src = self.trim_file_edit.text().strip()
        if not src or not os.path.exists(src):
            QMessageBox.warning(self, _("msg_title_error"), _("err_source_not_found"))
            return

        dur = self._trim_media_info.duration if self._trim_media_info else 0.0
        has_audio = self._trim_media_info.has_audio if self._trim_media_info else True
        directory, filename = os.path.split(src)
        base_name, src_ext = os.path.splitext(filename)
        encode_prof = self._active_profile_key(require_encode=True)

        if self.rb_mode_trim.isChecked():
            zero = QTime(0, 0, 0)
            start = float(zero.secsTo(self.trim_start.time()))
            end = float(zero.secsTo(self.trim_end.time()))
            errors = validate_segments([Segment(start, end)], media_duration=dur or None)
            if errors:
                QMessageBox.warning(self, _("msg_title_error"), "\n".join(errors))
                return
            precise = self.trim_precise_chk.isChecked()
            out_ext = get_profile_output_ext(encode_prof, src) if precise else (src_ext or ".mp4")
            out_path = os.path.join(directory, f"{base_name} (trimmed){out_ext}")
            built = build_trim_command(src, out_path, start, end, precise=precise, profile_key=encode_prof)
            eff_prof = encode_prof if precise else "remux"
            title = f"{filename} [Trim]"

        elif self.rb_mode_cut.isChecked():
            if dur <= 0:
                info = probe_media(src)
                dur = info.duration if info else 0.0
                has_audio = info.has_audio if info else True
            if dur <= 0:
                QMessageBox.warning(self, _("msg_title_error"), _("err_invalid_input"))
                return
            cuts = [r.to_segment() for r in self._cut_rows]
            errors = validate_segments(cuts, media_duration=dur)
            if errors:
                QMessageBox.warning(self, _("msg_title_error"), "\n".join(errors))
                return
            keep = invert_segments(cuts, dur)
            if not keep:
                QMessageBox.warning(self, _("msg_title_error"), _("err_nothing_left_after_cut"))
                return
            if self._episode_id is not None:
                self._save_cut_markers_to_db(silent=True)

            out_ext = get_profile_output_ext(encode_prof, src)
            out_path = os.path.join(directory, f"{base_name} (cut){out_ext}")
            built = build_cut_concat_command(
                src, out_path, keep, profile_key=encode_prof, has_audio=has_audio
            )
            eff_prof = encode_prof
            title = f"{filename} [Cut]"

        else:
            chapters = [r.to_segment() for r in self._chapter_rows]
            errors = validate_segments(chapters, media_duration=dur or None, allow_overlap=False)
            if errors:
                QMessageBox.warning(self, _("msg_title_error"), "\n".join(errors))
                return
            if self._episode_id is not None:
                self._save_chapters_to_db(silent=True)

            out_path = os.path.join(directory, f"{base_name} (chapters){src_ext or '.mp4'}")
            built = build_chapters_command(src, out_path, chapters, duration=dur)
            eff_prof = "remux"
            title = f"{filename} [Chapters]"

        self.qm.enqueue(
            TranscodeTask(
                title=title,
                input_path=src,
                output_path=out_path,
                profile_key=eff_prof,
                raw_args=built.args,
                expected_duration=built.expected_duration,
                temp_files=built.temp_files,
            )
        )

    # ================================================================
    # Вкладка 3: Склейка файлов — Concat demuxer (#22)
    # ================================================================

    def _build_concat_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        hint = QLabel(_("hint_concat_demuxer"))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        body = QHBoxLayout()
        self.concat_list = QListWidget()
        body.addWidget(self.concat_list, 1)

        side = QVBoxLayout()
        btn_add = QPushButton(f"➕ {_('btn_add_files')}")
        btn_add.clicked.connect(self._concat_add_files)
        btn_up = QPushButton("⬆️")
        btn_up.clicked.connect(lambda: self._concat_move(-1))
        btn_down = QPushButton("⬇️")
        btn_down.clicked.connect(lambda: self._concat_move(1))
        btn_rem = QPushButton(f"🗑️ {_('btn_delete')}")
        btn_rem.clicked.connect(self._concat_remove)
        btn_clr = QPushButton(_("btn_clear_segments"))
        btn_clr.clicked.connect(self.concat_list.clear)
        for b in (btn_add, btn_up, btn_down, btn_rem, btn_clr):
            side.addWidget(b)
        side.addStretch()
        body.addLayout(side)
        layout.addLayout(body, 1)

        out_row = QHBoxLayout()
        self.concat_out_edit = QLineEdit()
        self.concat_out_edit.setPlaceholderText(_("placeholder_concat_output"))
        btn_out = QPushButton(_("btn_browse"))
        btn_out.clicked.connect(self._concat_pick_output)
        out_row.addWidget(QLabel(_("lbl_output_file")))
        out_row.addWidget(self.concat_out_edit, 1)
        out_row.addWidget(btn_out)
        btn_go = QPushButton(f"➕ {_('btn_add_to_queue')}")
        btn_go.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        btn_go.clicked.connect(self._concat_enqueue)
        out_row.addWidget(btn_go)
        layout.addLayout(out_row)
        return w

    def _concat_add_files(self) -> None:
        files, _flt = QFileDialog.getOpenFileNames(
            self, _("dlg_select_video_files"), self._default_dir(), _VIDEO_FILTER
        )
        for path in files:
            self.concat_list.addItem(path)

    def _concat_move(self, delta: int) -> None:
        row = self.concat_list.currentRow()
        new_row = row + delta
        if row < 0 or new_row < 0 or new_row >= self.concat_list.count():
            return
        item = self.concat_list.takeItem(row)
        self.concat_list.insertItem(new_row, item)
        self.concat_list.setCurrentRow(new_row)

    def _concat_remove(self) -> None:
        row = self.concat_list.currentRow()
        if row >= 0:
            self.concat_list.takeItem(row)

    def _concat_pick_output(self) -> None:
        path, _flt = QFileDialog.getSaveFileName(
            self, _("dlg_save_output_file"), self._default_dir(), _VIDEO_FILTER
        )
        if path:
            self.concat_out_edit.setText(path)

    def _concat_enqueue(self) -> None:
        paths = [self.concat_list.item(i).text() for i in range(self.concat_list.count())]
        if len(paths) < 2:
            QMessageBox.warning(self, _("msg_title_error"), _("err_concat_need_two"))
            return

        out_path = self.concat_out_edit.text().strip()
        if not out_path:
            d, fn = os.path.split(paths[0])
            base, ext = os.path.splitext(fn)
            out_path = os.path.join(d, f"{base} (merged){ext or '.mp4'}")

        total_dur = 0.0
        for p in paths:
            info = probe_media(p, timeout=5)
            if info:
                total_dur += info.duration

        built = build_concat_files_command(paths, out_path, total_duration=total_dur)
        self.qm.enqueue(
            TranscodeTask(
                title=f"{os.path.basename(out_path)} [Concat ×{len(paths)}]",
                input_path=paths[0],
                output_path=out_path,
                profile_key="remux",
                raw_args=built.args,
                expected_duration=built.expected_duration,
                temp_files=built.temp_files,
            )
        )

    # ================================================================
    # Вкладка 4: Аудио — замена / наложение (#22)
    # ================================================================

    def _build_audio_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        form = QFormLayout()

        v_row = QHBoxLayout()
        self.aud_video_edit = QLineEdit()
        self.aud_video_edit.setReadOnly(True)
        btn_v = QPushButton(_("btn_browse"))
        btn_v.clicked.connect(lambda: self._pick_single_file(self.aud_video_edit, _VIDEO_FILTER))
        v_row.addWidget(self.aud_video_edit, 1)
        v_row.addWidget(btn_v)
        form.addRow(_("lbl_source_file"), v_row)

        a_row = QHBoxLayout()
        self.aud_audio_edit = QLineEdit()
        self.aud_audio_edit.setReadOnly(True)
        btn_a = QPushButton(_("btn_browse"))
        btn_a.clicked.connect(lambda: self._pick_single_file(self.aud_audio_edit, _AUDIO_FILTER))
        a_row.addWidget(self.aud_audio_edit, 1)
        a_row.addWidget(btn_a)
        form.addRow(_("lbl_audio_file"), a_row)

        mode_row = QHBoxLayout()
        self.rb_audio_replace = QRadioButton(_("audio_mode_replace"))
        self.rb_audio_mix = QRadioButton(_("audio_mode_mix"))
        self.rb_audio_replace.setChecked(True)
        self.rb_audio_replace.toggled.connect(self._on_audio_mode_changed)
        mode_row.addWidget(self.rb_audio_replace)
        mode_row.addWidget(self.rb_audio_mix)
        mode_row.addStretch()
        form.addRow(_("lbl_audio_mode"), mode_row)

        vol_row = QHBoxLayout()
        self.orig_vol_spin = QDoubleSpinBox()
        self.orig_vol_spin.setRange(0.0, 3.0)
        self.orig_vol_spin.setSingleStep(0.1)
        self.orig_vol_spin.setValue(1.0)

        self.extra_vol_spin = QDoubleSpinBox()
        self.extra_vol_spin.setRange(0.0, 3.0)
        self.extra_vol_spin.setSingleStep(0.1)
        self.extra_vol_spin.setValue(1.0)

        vol_row.addWidget(QLabel(_("lbl_orig_volume")))
        vol_row.addWidget(self.orig_vol_spin)
        vol_row.addSpacing(16)
        vol_row.addWidget(QLabel(_("lbl_extra_volume")))
        vol_row.addWidget(self.extra_vol_spin)
        vol_row.addStretch()
        form.addRow(_("lbl_volume_balance"), vol_row)

        layout.addLayout(form)
        # Префлайт-проверка аудиодорожек (#23)
        preflight_frame = QFrame()
        preflight_frame.setFrameShape(QFrame.Shape.StyledPanel)
        pf_layout = QVBoxLayout(preflight_frame)
        pf_layout.setContentsMargins(8, 6, 8, 6)

        pf_head = QHBoxLayout()
        pf_head.addWidget(QLabel(f"<b>{_('lbl_audio_preflight')}</b>"))
        self.aud_preflight_status = QLabel(_("hint_audio_preflight"))
        self.aud_preflight_status.setStyleSheet("color: #9aa0a6;")
        pf_head.addWidget(self.aud_preflight_status, 1)

        self.btn_audio_preflight = QPushButton(f"🔍 {_('btn_check_audio')}")
        self.btn_audio_preflight.clicked.connect(self._audio_toggle_preflight)
        pf_head.addWidget(self.btn_audio_preflight)
        pf_layout.addLayout(pf_head)

        self.aud_preflight_table = QTableWidget(0, 4)
        self.aud_preflight_table.setHorizontalHeaderLabels([
            _("col_audio_track"),
            _("col_audio_mean"),
            _("col_audio_peak"),
            _("col_audio_status"),
        ])
        self.aud_preflight_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            self.aud_preflight_table.horizontalHeader().setSectionResizeMode(
                col, QHeaderView.ResizeMode.ResizeToContents
            )
        self.aud_preflight_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.aud_preflight_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.aud_preflight_table.setMaximumHeight(130)
        self.aud_preflight_table.setVisible(False)
        pf_layout.addWidget(self.aud_preflight_table)

        layout.addWidget(preflight_frame)
        layout.addStretch()

        bottom_row = QHBoxLayout()
        self.aud_profile_info_lbl = QLabel("")
        self.aud_profile_info_lbl.setStyleSheet("color: #9aa0a6;")
        bottom_row.addWidget(self.aud_profile_info_lbl, 1)

        btn_go = QPushButton(f"➕ {_('btn_add_to_queue')}")
        btn_go.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        btn_go.clicked.connect(self._audio_enqueue)
        bottom_row.addWidget(btn_go)
        layout.addLayout(bottom_row)

        self._on_audio_mode_changed()
        return w

    def _on_audio_mode_changed(self) -> None:
        is_mix = self.rb_audio_mix.isChecked()
        self.orig_vol_spin.setEnabled(is_mix)
        self.extra_vol_spin.setEnabled(is_mix)

    def _audio_enqueue(self) -> None:
        v_path = self.aud_video_edit.text().strip()
        a_path = self.aud_audio_edit.text().strip()
        if not v_path or not os.path.exists(v_path) or not a_path or not os.path.exists(a_path):
            QMessageBox.warning(self, _("msg_title_error"), _("err_audio_files_required"))
            return

        mode = "mix" if self.rb_audio_mix.isChecked() else "replace"
        d, fn = os.path.split(v_path)
        base, ext = os.path.splitext(fn)
        suffix = " (audio mix)" if mode == "mix" else " (audio replaced)"
        out_path = os.path.join(d, f"{base}{suffix}{ext or '.mp4'}")

        info = probe_media(v_path, timeout=5)
        dur = info.duration if info else 0.0

        built = build_audio_command(
            video_path=v_path,
            audio_path=a_path,
            output_path=out_path,
            mode=mode,
            orig_volume=self.orig_vol_spin.value(),
            extra_volume=self.extra_vol_spin.value(),
            duration=dur,
        )
        self.qm.enqueue(
            TranscodeTask(
                title=f"{fn} [Audio: {mode}]",
                input_path=v_path,
                output_path=out_path,
                profile_key="remux",
                raw_args=built.args,
                expected_duration=built.expected_duration,
            )
        )

    def _audio_toggle_preflight(self) -> None:
        if self._preflight_worker is not None and self._preflight_worker.isRunning():
            self._preflight_worker.cancel()
            return

        v_path = self.aud_video_edit.text().strip()
        if not v_path or not os.path.exists(v_path):
            QMessageBox.warning(self, _("msg_title_error"), _("err_source_not_found"))
            return

        self.aud_preflight_table.setRowCount(0)
        self.aud_preflight_table.setVisible(False)
        self.aud_preflight_status.setText(_("status_audio_checking"))
        self.btn_audio_preflight.setText(f"⏹️ {_('btn_cancel')}")

        self._preflight_worker = AudioPreflightWorker(v_path, parent=self)
        self._preflight_worker.progress.connect(self._on_preflight_progress)
        self._preflight_worker.finished.connect(self._on_preflight_finished)
        self._preflight_worker.start()

    def _on_preflight_progress(self, current: int, total: int) -> None:
        self.aud_preflight_status.setText(
            _("status_audio_checking_track").format(current=current, total=total)
        )

    def _on_preflight_finished(self, ok: bool, reports: list[AudioTrackReport], error: str) -> None:
        self.btn_audio_preflight.setText(f"🔍 {_('btn_check_audio')}")
        self._preflight_worker = None

        if not ok:
            self.aud_preflight_status.setText(error or _("status_error"))
            return

        status_map = {
            "ok": f"✅ {_('audio_status_ok')}",
            "silent": f"❌ {_('audio_status_silent')}",
            "quiet": f"⚠️ {_('audio_status_quiet')}",
            "clipping": f"🔴 {_('audio_status_clipping')}",
            "error": f"❌ {_('status_error')}",
        }

        self.aud_preflight_table.setRowCount(len(reports))
        issues_count = 0
        for row, rep in enumerate(reports):
            if rep.status != "ok":
                issues_count += 1
            mean_txt = f"{rep.mean_volume:.1f} dB" if rep.mean_volume is not None else "—"
            max_txt = f"{rep.max_volume:.1f} dB" if rep.max_volume is not None else "—"

            self.aud_preflight_table.setItem(row, 0, QTableWidgetItem(rep.label))
            self.aud_preflight_table.setItem(row, 1, QTableWidgetItem(mean_txt))
            self.aud_preflight_table.setItem(row, 2, QTableWidgetItem(max_txt))
            self.aud_preflight_table.setItem(row, 3, QTableWidgetItem(status_map.get(rep.status, rep.status)))

        self.aud_preflight_table.setVisible(True)
        if issues_count == 0:
            self.aud_preflight_status.setText(_("status_audio_all_ok").format(count=len(reports)))
        else:
            self.aud_preflight_status.setText(
                _("status_audio_issues_found").format(issues=issues_count, total=len(reports))
            )

    # ================================================================
    # Вкладка 5: Нарезка (общий SegmentSplitWidget, профиль из общей панели)
    # ================================================================

    def _build_split_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        self.split_widget = SegmentSplitWidget(
            config=self.config,
            source_file="",
            is_shorts=False,
            allow_mode_switch=True,
            show_profile_selector=False,
            parent=w,
        )
        layout.addWidget(self.split_widget, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_go = QPushButton(f"➕ {_('btn_add_to_queue')}")
        btn_go.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        btn_go.clicked.connect(self._split_enqueue)
        btn_row.addWidget(btn_go)
        layout.addLayout(btn_row)
        return w

    def _split_enqueue(self) -> None:
        need_encode = self.split_widget.precise_chk.isChecked() or self.split_widget.fps_chk.isChecked()
        prof_key = self._active_profile_key(require_encode=need_encode)
        tasks, errors = self.split_widget.build_tasks(profile_key_override=prof_key)
        if errors:
            QMessageBox.warning(self, _("msg_title_error"), "\n".join(errors))
            return
        for task in tasks:
            self.qm.enqueue(task)

    # ================================================================
    # Вкладка 6: Субтитры (каркас UI под файл .srt/.ass и ручной режим)
    # ================================================================

    def _build_subtitles_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        form = QFormLayout()

        v_row = QHBoxLayout()
        self.subs_video_edit = QLineEdit()
        self.subs_video_edit.setReadOnly(True)
        self.subs_dur_lbl = QLabel("")
        self.subs_dur_lbl.setMinimumWidth(85)
        btn_v = QPushButton(_("btn_browse"))
        btn_v.clicked.connect(self._subs_pick_video)
        v_row.addWidget(self.subs_video_edit, 1)
        v_row.addWidget(self.subs_dur_lbl)
        v_row.addWidget(btn_v)
        form.addRow(_("lbl_source_file"), v_row)

        self.subs_mode_combo = QComboBox()
        self.subs_mode_combo.addItem(_("subs_mode_file"), "file")
        self.subs_mode_combo.addItem(_("subs_mode_manual"), "manual")
        self.subs_mode_combo.currentIndexChanged.connect(self._on_subs_mode_changed)
        form.addRow(_("lbl_subs_mode"), self.subs_mode_combo)
        layout.addLayout(form)

        self.subs_stack = QStackedWidget()

        # Режим 0: из .srt / .ass файла (полное перекодирование)
        p_file = QWidget()
        pf_lay = QFormLayout(p_file)
        s_row = QHBoxLayout()
        self.subs_file_edit = QLineEdit()
        self.subs_file_edit.setReadOnly(True)
        btn_s = QPushButton(_("btn_browse"))
        btn_s.clicked.connect(lambda: self._pick_single_file(self.subs_file_edit, _SUBS_FILTER))
        s_row.addWidget(self.subs_file_edit, 1)
        s_row.addWidget(btn_s)
        pf_lay.addRow(_("lbl_subs_file"), s_row)

        hint_file = QLabel(_("hint_subs_file_mode"))
        hint_file.setWordWrap(True)
        hint_file.setStyleSheet("color: #9aa0a6;")
        pf_lay.addRow("", hint_file)
        self.subs_stack.addWidget(p_file)

        # Режим 1: ручное добавление (умный кусочный хардсаб)
        p_manual = QWidget()
        pm_lay = QVBoxLayout(p_manual)
        pm_lay.setContentsMargins(0, 0, 0, 0)

        warn_lbl = QLabel(f"💡 {_('hint_subs_manual_warning')}")
        warn_lbl.setWordWrap(True)
        warn_lbl.setStyleSheet(
            "background-color: rgba(255, 193, 7, 0.12); "
            "border: 1px solid rgba(255, 193, 7, 0.45); "
            "border-radius: 4px; padding: 6px 8px;"
        )
        pm_lay.addWidget(warn_lbl)

        # Общий стиль субтитров
        style_row = QHBoxLayout()
        style_row.addWidget(QLabel(_("lbl_subs_font")))
        self.subs_font_combo = QFontComboBox()
        self.subs_font_combo.setCurrentText("Arial")
        style_row.addWidget(self.subs_font_combo, 1)

        style_row.addWidget(QLabel(_("lbl_subs_size")))
        self.subs_size_spin = QSpinBox()
        self.subs_size_spin.setRange(16, 160)
        self.subs_size_spin.setValue(48)
        style_row.addWidget(self.subs_size_spin)

        self.subs_color_btn = QPushButton(_("btn_subs_color"))
        self.subs_color_btn.clicked.connect(self._subs_pick_color)
        self._update_subs_color_button()
        style_row.addWidget(self.subs_color_btn)

        style_row.addWidget(QLabel(_("lbl_subs_position")))
        self.subs_pos_combo = QComboBox()
        self.subs_pos_combo.addItem(_("subs_pos_bottom"), "bottom")
        self.subs_pos_combo.addItem(_("subs_pos_middle"), "middle")
        self.subs_pos_combo.addItem(_("subs_pos_top"), "top")
        style_row.addWidget(self.subs_pos_combo)
        pm_lay.addLayout(style_row)

        # Панель добавления строк
        ctrl_row = QHBoxLayout()
        btn_add_sub = QPushButton(f"➕ {_('btn_add_subtitle')}")
        btn_add_sub.clicked.connect(self._subs_add_row)
        ctrl_row.addWidget(btn_add_sub)
        ctrl_row.addStretch()
        pm_lay.addLayout(ctrl_row)

        subs_scroll = QScrollArea()
        subs_scroll.setWidgetResizable(True)
        subs_cont = QWidget()
        self.subs_rows_layout = QVBoxLayout(subs_cont)
        self.subs_rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        subs_scroll.setWidget(subs_cont)
        pm_lay.addWidget(subs_scroll, 1)

        self.subs_stack.addWidget(p_manual)
        layout.addWidget(self.subs_stack, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.subs_enqueue_btn = QPushButton(f"➕ {_('btn_add_to_queue')}")
        self.subs_enqueue_btn.setStyleSheet("font-weight: bold; padding: 6px 16px;")
        self.subs_enqueue_btn.clicked.connect(self._subs_enqueue)
        btn_row.addWidget(self.subs_enqueue_btn)
        layout.addLayout(btn_row)

        self._subs_add_row()
        self._on_subs_mode_changed()
        return w

    def _subs_pick_video(self) -> None:
        path, _flt = QFileDialog.getOpenFileName(
            self, _("dialog_select_source"), self._default_dir(), _VIDEO_FILTER
        )
        if path:
            self._subs_set_video(path)

    def _subs_set_video(self, path: str) -> None:
        self.subs_video_edit.setText(path)
        self._subs_media_info = None
        self.subs_dur_lbl.setText("...")
        if self._subs_probe is not None:
            self._subs_probe.cancel()
        self._subs_probe = FFprobeProcess(path, parent=self)
        self._subs_probe.finished.connect(self._on_subs_probed)
        self._subs_probe.start()

    def _on_subs_probed(self, ok: bool, info) -> None:
        self._subs_media_info = info if ok else None
        if self._subs_media_info and self._subs_media_info.duration > 0:
            self.subs_dur_lbl.setText(format_timestamp(self._subs_media_info.duration, False))
        else:
            self.subs_dur_lbl.setText("")

    def _subs_pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._subs_color_hex), self, _("dlg_select_subs_color"))
        if color.isValid():
            self._subs_color_hex = color.name().upper()
            self._update_subs_color_button()

    def _update_subs_color_button(self) -> None:
        c = QColor(self._subs_color_hex)
        text_col = "#000000" if c.lightness() > 128 else "#FFFFFF"
        self.subs_color_btn.setStyleSheet(
            f"background-color: {self._subs_color_hex}; color: {text_col}; padding: 3px 10px;"
        )

    def _subs_add_row(self) -> None:
        row = _SubtitleRowWidget()
        row.btn_del.clicked.connect(lambda: self._subs_remove_row(row))
        self._subs_rows.append(row)
        self.subs_rows_layout.addWidget(row)

    def _subs_remove_row(self, row: _SubtitleRowWidget) -> None:
        if len(self._subs_rows) <= 1:
            return
        if row in self._subs_rows:
            self._subs_rows.remove(row)
            self.subs_rows_layout.removeWidget(row)
            row.deleteLater()

    def _subs_enqueue(self) -> None:
        v_path = self.subs_video_edit.text().strip()
        if not v_path or not os.path.exists(v_path):
            QMessageBox.warning(self, _("msg_title_error"), _("err_source_not_found"))
            return

        directory, filename = os.path.split(v_path)
        base_name, src_ext = os.path.splitext(filename)
        mode = self.subs_mode_combo.currentData()

        if mode == "file":
            s_path = self.subs_file_edit.text().strip()
            if not s_path or not os.path.exists(s_path):
                QMessageBox.warning(self, _("msg_title_error"), _("err_subs_file_required"))
                return

            encode_prof = self._active_profile_key(require_encode=True)
            out_ext = get_profile_output_ext(encode_prof, v_path)
            out_path = os.path.join(directory, f"{base_name} (hardsub){out_ext}")
            dur = self._subs_media_info.duration if self._subs_media_info else 0.0

            built = build_burn_subtitles_command(
                input_path=v_path,
                subs_path=s_path,
                output_path=out_path,
                profile_key=encode_prof,
                duration=dur,
            )
            self.qm.enqueue(
                TranscodeTask(
                    title=f"{filename} [Subtitles]",
                    input_path=v_path,
                    output_path=out_path,
                    profile_key=encode_prof,
                    raw_args=built.args,
                    expected_duration=built.expected_duration,
                    temp_files=built.temp_files,
                )
            )
            return

        # Режим ручного кусочного хардсаба
        entries = [r.to_entry() for r in self._subs_rows]
        valid_entries = [e for e in entries if e.is_valid]
        if not valid_entries:
            QMessageBox.warning(self, _("msg_title_error"), _("err_subs_empty"))
            return

        dur = self._subs_media_info.duration if self._subs_media_info else 0.0
        if dur > 0:
            for idx, e in enumerate(valid_entries, start=1):
                if e.start >= dur:
                    QMessageBox.warning(
                        self,
                        _("msg_title_error"),
                        _("err_seg_out_of_range").format(idx=idx, limit=format_timestamp(dur, False)),
                    )
                    return

        style = SubtitleStyle(
            font_name=self.subs_font_combo.currentFont().family(),
            font_size=self.subs_size_spin.value(),
            color_hex=self._subs_color_hex,
            alignment=self.subs_pos_combo.currentData() or "bottom",
        )
        out_path = os.path.join(directory, f"{base_name} (hardsub){src_ext or '.mp4'}")

        self.qm.enqueue(
            TranscodeTask(
                title=f"{filename} [Smart Hardsub ×{len(valid_entries)}]",
                input_path=v_path,
                output_path=out_path,
                profile_key="remux",
                pipeline_builder=lambda info, ip=v_path, op=out_path, ents=valid_entries, st=style: (
                    build_smart_subtitles_pipeline(ip, op, ents, st, info)
                ),
            )
        )

    def _on_subs_mode_changed(self) -> None:
        self.subs_stack.setCurrentIndex(0 if self.subs_mode_combo.currentData() == "file" else 1)

    # ================================================================
    # Общие диалоги выбора файлов/папок
    # ================================================================

    def _pick_single_file(self, target: QLineEdit, file_filter: str) -> None:
        path, _flt = QFileDialog.getOpenFileName(
            self, _("dialog_select_source"), self._default_dir(), file_filter
        )
        if path:
            target.setText(path)

    def _pick_dir(self, target: QLineEdit) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, _("dlg_select_output_folder"), target.text().strip() or self._default_dir()
        )
        if folder:
            target.setText(folder)

    # ================================================================
    # Нижняя панель: Очередь задач
    # ================================================================

    def _build_queue_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 6, 0, 0)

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
        layout.addWidget(self.table, 1)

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
        self.pause_btn = QPushButton(f"⏸️ {_('btn_pause_queue')}")
        self.pause_btn.setToolTip(_("tooltip_pause_queue"))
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

        for b in (
            self.pause_btn, self.cancel_btn, self.cancel_all_btn,
            self.retry_btn, self.log_btn, self.clear_btn,
        ):
            btn_layout.addWidget(b)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)
        return panel

    def _status_text(self, status: TaskStatus) -> str:
        mapping = {
            TaskStatus.QUEUED: f"⏳ {_('status_queued')}",
            TaskStatus.RUNNING: f"⚙️ {_('status_running')}",
            TaskStatus.COMPLETED: f"✅ {_('status_done')}",
            TaskStatus.FAILED: f"❌ {_('status_conversion_error')}",
            TaskStatus.CANCELED: f"🚫 {_('status_canceled')}",
        }
        return mapping.get(status, status.value)

    def refresh_table(self) -> None:
        selected_id = self._get_selected_task_id()
        self.table.setRowCount(0)

        for row, task in enumerate(self.qm.tasks):
            self.table.insertRow(row)

            title_item = QTableWidgetItem(task.title)
            title_item.setData(Qt.ItemDataRole.UserRole, task.task_id)
            title_item.setToolTip(f"{task.input_path}\n→ {task.output_path}")

            prof = get_profile_by_key(task.profile_key)
            prof_name = prof.get("display_name", task.profile_key)
            extras = []
            if task.bitrate_mbps:
                extras.append(f"{task.bitrate_mbps}M")
            if task.target_fps:
                extras.append(f"{task.target_fps}fps")
            if extras:
                prof_name += f" ({', '.join(extras)})"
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

    @staticmethod
    def _format_stats(speed: str, fps: float, eta: str) -> str:
        parts = [p for p in (speed, f"{fps:.0f} fps" if fps else "", f"ETA {eta}" if eta else "") if p]
        return "  ·  ".join(parts) if parts else "—"

    def _update_overall_bar(self) -> None:
        done, total = self.qm.overall_progress()
        label = _("lbl_overall_progress").format(done=done, total=total)
        if self.qm.is_paused:
            label += f"  ·  ⏸️ {_('status_queue_paused')}"
        self.overall_label.setText(label)

        if total == 0:
            self.overall_pbar.setValue(0)
        else:
            running_frac = sum(
                t.progress / 100.0 for t in self.qm.tasks if t.status == TaskStatus.RUNNING
            )
            self.overall_pbar.setValue(int(((done + running_frac) / total) * 100))

        self.cancel_all_btn.setEnabled(self.qm.has_active_tasks)
        if self.qm.is_paused:
            self.pause_btn.setText(f"▶️ {_('btn_resume_queue')}")
            self.pause_btn.setStyleSheet("background-color: #b26a00; color: white; font-weight: bold;")
        else:
            self.pause_btn.setText(f"⏸️ {_('btn_pause_queue')}")
            self.pause_btn.setStyleSheet("")

    def on_task_progress(self, task_id: str, percent: int, _speed: str, _eta: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == task_id:
                pbar = self.table.cellWidget(row, 2)
                if isinstance(pbar, QProgressBar):
                    pbar.setValue(percent)
                break
        self._update_overall_bar()

    def on_task_stats(self, task_id: str, snap) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == task_id:
                spd_item = self.table.item(row, 3)
                if spd_item:
                    spd_item.setText(self._format_stats(snap.speed_text, snap.fps, snap.eta_text))
                break

    def on_toggle_pause(self) -> None:
        if self.qm.is_paused:
            self.qm.resume()
        else:
            self.qm.pause()
        self._update_overall_bar()

    def on_cancel_all(self) -> None:
        self.qm.cancel_all()

    def _get_selected_task_id(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        row = rows[0].row() if rows else self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_buttons(self) -> None:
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

    def on_cancel_task(self) -> None:
        tid = self._get_selected_task_id()
        if tid:
            self.qm.cancel_task(tid)

    def on_retry_task(self) -> None:
        tid = self._get_selected_task_id()
        if not tid:
            return
        if self.qm.is_paused:
            reply = QMessageBox.question(
                self,
                _("title_transcoder_queue"),
                _("msg_retry_while_paused"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            self.qm.retry_task(tid)
            if reply == QMessageBox.StandardButton.Yes:
                self.qm.resume()
            return
        self.qm.retry_task(tid)

    def on_view_log(self) -> None:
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

    def closeEvent(self, event) -> None:
        if self._trim_probe is not None:
            self._trim_probe.cancel()
        if self._tc_probe is not None:
            self._tc_probe.cancel()
        if self._subs_probe is not None:
            self._subs_probe.cancel()
        if self._preflight_worker is not None and self._preflight_worker.isRunning():
            self._preflight_worker.cancel()
        self.split_widget.cancel_probe()
        super().closeEvent(event)