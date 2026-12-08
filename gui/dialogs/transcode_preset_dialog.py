import re
import shlex
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

import database as db
from core.config import _
from core.transcoder import get_all_profiles

_VIDEO_ENCODERS = [
    ("CPU — H.264 (libx264)", "libx264", "none", "crf", ("ultrafast", "veryfast", "fast", "medium", "slow")),
    ("CPU — H.265 (libx265)", "libx265", "none", "crf", ("ultrafast", "veryfast", "fast", "medium", "slow")),
    ("NVIDIA NVENC — H.264", "h264_nvenc", "nvenc", "cq", ("p1", "p2", "p3", "p4", "p5", "p6", "p7")),
    ("NVIDIA NVENC — H.265", "hevc_nvenc", "nvenc", "cq", ("p1", "p2", "p3", "p4", "p5", "p6", "p7")),
    ("AMD AMF — H.264", "h264_amf", "amf", "qp_amf", ("speed", "balanced", "quality")),
    ("AMD AMF — H.265", "hevc_amf", "amf", "qp_amf", ("speed", "balanced", "quality")),
    ("Intel QSV — H.264", "h264_qsv", "qsv", "global_quality", ("veryfast", "faster", "fast", "medium", "slow")),
    ("Intel QSV — H.265", "hevc_qsv", "qsv", "global_quality", ("veryfast", "faster", "fast", "medium", "slow")),
    ("Linux VAAPI — H.264", "h264_vaapi", "vaapi", "qp", ()),
    ("Linux VAAPI — H.265", "hevc_vaapi", "vaapi", "qp", ()),
    ("Copy (Remux)", "copy", "none", "none", ()),
]

_AUDIO_CODECS = [
    ("AAC", "aac"),
    ("MP3 (libmp3lame)", "libmp3lame"),
    ("Copy (оригинал)", "copy"),
    ("Opus", "libopus"),
    ("FLAC", "flac"),
]


class TranscodePresetDialog(QDialog):
    """Менеджер и конструктор пользовательских пресетов кодирования (SQLite)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("title_preset_manager"))
        self.resize(780, 480)
        self._current_key: str | None = None
        self._current_is_builtin: bool = False
        self.changed: bool = False

        root = QHBoxLayout(self)

        # Левая колонка: список пресетов
        left = QVBoxLayout()
        left.addWidget(QLabel(_("lbl_presets_list")))
        self.list_widget = QListWidget()
        self.list_widget.currentItemChanged.connect(self._on_item_selected)
        left.addWidget(self.list_widget, 1)

        left_btns = QHBoxLayout()
        self.btn_new = QPushButton(f"➕ {_('btn_preset_new')}")
        self.btn_new.clicked.connect(self._on_new)
        self.btn_clone = QPushButton(f"📋 {_('btn_preset_clone')}")
        self.btn_clone.clicked.connect(self._on_clone)
        self.btn_delete = QPushButton(f"🗑️ {_('btn_delete')}")
        self.btn_delete.clicked.connect(self._on_delete)
        left_btns.addWidget(self.btn_new)
        left_btns.addWidget(self.btn_clone)
        left_btns.addWidget(self.btn_delete)
        left.addLayout(left_btns)
        root.addLayout(left, 2)

        # Правая колонка: редактор параметров
        right_box = QWidget()
        right = QVBoxLayout(right_box)
        self.form = QFormLayout()

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(_("placeholder_preset_name"))
        self.form.addRow(_("lbl_preset_name"), self.name_edit)

        self.desc_edit = QLineEdit()
        self.form.addRow(_("lbl_preset_desc"), self.desc_edit)

        self.encoder_combo = QComboBox()
        for label, codec, hw, rc_kind, presets in _VIDEO_ENCODERS:
            self.encoder_combo.addItem(label, (codec, hw, rc_kind, presets))
        self.encoder_combo.currentIndexChanged.connect(self._on_encoder_changed)
        self.form.addRow(_("lbl_video_codec"), self.encoder_combo)

        self.speed_combo = QComboBox()
        self.form.addRow(_("lbl_encoder_speed"), self.speed_combo)

        self.rc_mode_combo = QComboBox()
        self.rc_mode_combo.addItem(_("rc_mode_quality"), "quality")
        self.rc_mode_combo.addItem(_("rc_mode_bitrate"), "bitrate")
        self.rc_mode_combo.currentIndexChanged.connect(self._on_rc_mode_changed)
        self.form.addRow(_("lbl_rate_control"), self.rc_mode_combo)

        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(10, 45)
        self.quality_spin.setValue(22)
        self.form.addRow(_("lbl_quality_value"), self.quality_spin)

        self.bitrate_spin = QSpinBox()
        self.bitrate_spin.setRange(1, 200)
        self.bitrate_spin.setValue(20)
        self.bitrate_spin.setSuffix(" Mbps")
        self.form.addRow(_("lbl_target_bitrate"), self.bitrate_spin)

        self.audio_combo = QComboBox()
        for label, codec in _AUDIO_CODECS:
            self.audio_combo.addItem(label, codec)
        self.audio_combo.currentIndexChanged.connect(self._on_audio_changed)
        self.form.addRow(_("lbl_audio_codec"), self.audio_combo)

        self.audio_bitrate_combo = QComboBox()
        for br in ("128k", "192k", "256k", "320k"):
            self.audio_bitrate_combo.addItem(br, br)
        self.audio_bitrate_combo.setCurrentText("320k")
        self.form.addRow(_("lbl_audio_bitrate"), self.audio_bitrate_combo)

        self.ext_combo = QComboBox()
        for ext in (".mp4", ".mkv", ".mov"):
            self.ext_combo.addItem(ext, ext)
        self.form.addRow(_("lbl_container_ext"), self.ext_combo)

        self.extra_args_edit = QLineEdit()
        self.extra_args_edit.setPlaceholderText("-pix_fmt yuv420p ...")
        self.form.addRow(_("lbl_extra_ffmpeg_args"), self.extra_args_edit)

        right.addLayout(self.form)

        self.builtin_hint = QLabel(_("hint_builtin_readonly"))
        self.builtin_hint.setStyleSheet("color: #f0ad4e;")
        self.builtin_hint.setWordWrap(True)
        right.addWidget(self.builtin_hint)

        right.addStretch()

        bottom_btns = QHBoxLayout()
        self.btn_save = QPushButton(f"💾 {_('btn_save')}")
        self.btn_save.clicked.connect(self._on_save)
        btn_close = QPushButton(_("btn_close"))
        btn_close.clicked.connect(self.accept)
        bottom_btns.addStretch()
        bottom_btns.addWidget(self.btn_save)
        bottom_btns.addWidget(btn_close)
        right.addLayout(bottom_btns)

        root.addWidget(right_box, 3)

        self._reload_list()

    # -- загрузка списка

    def _reload_list(self, select_key: str | None = None) -> None:
        self.list_widget.clear()
        for prof in get_all_profiles():
            if prof["key"] == "move_only":
                continue
            prefix = "★ " if not prof.get("is_builtin") else ""
            item = QListWidgetItem(f"{prefix}{prof['display_name']}")
            item.setData(Qt.ItemDataRole.UserRole, prof)
            self.list_widget.addItem(item)
            if select_key and prof["key"] == select_key:
                self.list_widget.setCurrentItem(item)
        if self.list_widget.currentRow() < 0 and self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _on_item_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        prof = current.data(Qt.ItemDataRole.UserRole)
        self._load_profile_into_form(prof)

    def _load_profile_into_form(self, prof: dict) -> None:
        self._current_key = prof["key"]
        self._current_is_builtin = bool(prof.get("is_builtin"))

        self.name_edit.setText(prof.get("display_name") or prof.get("name") or "")
        self.desc_edit.setText(prof.get("display_description") or prof.get("description") or "")

        v_args = list(prof.get("video_args") or [])
        a_args = list(prof.get("audio_args") or [])

        # Определяем видеокодек
        v_codec = self._extract_arg(v_args, ("-c:v", "-vcodec", "-c")) or "libx264"
        enc_idx = 0
        for i in range(self.encoder_combo.count()):
            if self.encoder_combo.itemData(i)[0] == v_codec:
                enc_idx = i
                break
        self.encoder_combo.setCurrentIndex(enc_idx)
        self._on_encoder_changed()

        # Пресет скорости
        spd = self._extract_arg(v_args, ("-preset", "-quality"))
        if spd and self.speed_combo.findText(spd) >= 0:
            self.speed_combo.setCurrentText(spd)

        # Режим битрейта / качества
        bv = self._extract_arg(v_args, ("-b:v",))
        if bv:
            self.rc_mode_combo.setCurrentIndex(1)
            m = re.match(r"(\d+)", bv)
            if m:
                self.bitrate_spin.setValue(max(1, int(m.group(1))))
        else:
            self.rc_mode_combo.setCurrentIndex(0)
            q = self._extract_arg(v_args, ("-crf", "-cq", "-qp", "-qp_p", "-global_quality"))
            if q and q.isdigit():
                self.quality_spin.setValue(int(q))

        # Аудио
        a_codec = self._extract_arg(a_args, ("-c:a", "-acodec")) or ("copy" if v_codec == "copy" else "aac")
        a_idx = self.audio_combo.findData(a_codec)
        self.audio_combo.setCurrentIndex(a_idx if a_idx >= 0 else 0)
        abr = self._extract_arg(a_args, ("-b:a",))
        if abr and self.audio_bitrate_combo.findData(abr) >= 0:
            self.audio_bitrate_combo.setCurrentText(abr)

        ext = prof.get("ext") or ".mp4"
        e_idx = self.ext_combo.findData(ext)
        self.ext_combo.setCurrentIndex(e_idx if e_idx >= 0 else 0)

        self.extra_args_edit.setText("")
        self._set_editable(not self._current_is_builtin)

    @staticmethod
    def _extract_arg(args: list[str], flags: tuple[str, ...]) -> str:
        for i, tok in enumerate(args):
            if tok in flags and i + 1 < len(args):
                return args[i + 1]
        return ""

    def _set_editable(self, editable: bool) -> None:
        for w in (
            self.name_edit, self.desc_edit, self.encoder_combo, self.speed_combo,
            self.rc_mode_combo, self.quality_spin, self.bitrate_spin,
            self.audio_combo, self.audio_bitrate_combo, self.ext_combo,
            self.extra_args_edit, self.btn_save, self.btn_delete,
        ):
            w.setEnabled(editable)
        self.builtin_hint.setVisible(not editable)
        if editable:
            self._on_encoder_changed()

    def _on_encoder_changed(self) -> None:
        data = self.encoder_combo.currentData()
        if not data:
            return
        codec, _hw, rc_kind, presets = data
        self.speed_combo.clear()
        for p in presets:
            self.speed_combo.addItem(p)
        is_copy = codec == "copy"
        editable = not self._current_is_builtin
        self.speed_combo.setEnabled(editable and bool(presets))
        self.rc_mode_combo.setEnabled(editable and not is_copy)
        self._on_rc_mode_changed()
        self._on_audio_changed()

    def _on_rc_mode_changed(self) -> None:
        data = self.encoder_combo.currentData()
        is_copy = bool(data and data[0] == "copy")
        editable = not self._current_is_builtin and not is_copy
        is_quality = self.rc_mode_combo.currentData() == "quality"
        self.quality_spin.setEnabled(editable and is_quality)
        self.bitrate_spin.setEnabled(editable and not is_quality)

    def _on_audio_changed(self) -> None:
        editable = not self._current_is_builtin
        a_codec = self.audio_combo.currentData()
        self.audio_bitrate_combo.setEnabled(editable and a_codec not in ("copy", "flac"))

    # -- действия CRUD

    def _on_new(self) -> None:
        self._current_key = f"custom_{uuid.uuid4().hex[:8]}"
        self._current_is_builtin = False
        self.name_edit.setText("")
        self.desc_edit.setText("")
        self.encoder_combo.setCurrentIndex(0)
        self.rc_mode_combo.setCurrentIndex(0)
        self.quality_spin.setValue(21)
        self.audio_combo.setCurrentIndex(0)
        self.audio_bitrate_combo.setCurrentText("320k")
        self.ext_combo.setCurrentText(".mp4")
        self.extra_args_edit.setText("")
        self._set_editable(True)
        self.btn_delete.setEnabled(False)
        self.name_edit.setFocus()

    def _on_clone(self) -> None:
        base_name = self.name_edit.text().strip() or "Preset"
        self._current_key = f"custom_{uuid.uuid4().hex[:8]}"
        self._current_is_builtin = False
        self.name_edit.setText(f"{base_name} (Copy)")
        self._set_editable(True)
        self.btn_delete.setEnabled(False)
        self.name_edit.setFocus()

    def _on_save(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, _("msg_title_error"), _("err_preset_name_empty"))
            return

        codec, hwaccel, rc_kind, presets = self.encoder_combo.currentData()
        filter_args: list[str] = []

        if codec == "copy":
            video_args = ["-c", "copy", "-movflags", "+faststart"]
            audio_args: list[str] = []
        else:
            video_args = ["-c:v", codec]
            spd = self.speed_combo.currentText()
            if spd and presets:
                flag = "-quality" if hwaccel == "amf" else "-preset"
                video_args += [flag, spd]

            if self.rc_mode_combo.currentData() == "bitrate":
                mbps = self.bitrate_spin.value()
                video_args += ["-b:v", f"{mbps}M", "-maxrate", f"{mbps}M", "-bufsize", f"{mbps * 2}M"]
            else:
                q = str(self.quality_spin.value())
                if rc_kind == "crf":
                    video_args += ["-crf", q]
                elif rc_kind == "cq":
                    video_args += ["-cq", q]
                elif rc_kind == "qp_amf":
                    video_args += ["-rc", "cqp", "-qp_p", q, "-qp_i", q]
                elif rc_kind == "global_quality":
                    video_args += ["-global_quality", q]
                elif rc_kind == "qp":
                    video_args += ["-qp", q]

            if hwaccel == "vaapi":
                filter_args = ["-vf", "format=nv12,hwupload"]

            extra = self.extra_args_edit.text().strip()
            if extra:
                try:
                    video_args += shlex.split(extra)
                except ValueError as e:
                    QMessageBox.warning(self, _("msg_title_error"), str(e))
                    return

            ext = self.ext_combo.currentData() or ".mp4"
            if ext in (".mp4", ".mov") and "-movflags" not in video_args:
                video_args += ["-movflags", "+faststart"]

            a_codec = self.audio_combo.currentData() or "aac"
            if a_codec in ("copy", "flac"):
                audio_args = ["-c:a", a_codec]
            else:
                audio_args = ["-c:a", a_codec, "-b:a", self.audio_bitrate_combo.currentData() or "320k"]

        key = self._current_key or f"custom_{uuid.uuid4().hex[:8]}"
        try:
            db.save_custom_transcode_profile(
                profile_key=key,
                name=name,
                video_args=video_args,
                audio_args=audio_args,
                mode="ffmpeg",
                sort_order=200,
                filter_args=filter_args,
                ext=self.ext_combo.currentData() or ".mp4",
                hwaccel=hwaccel,
                description=self.desc_edit.text().strip(),
            )
        except Exception as e:
            QMessageBox.warning(self, _("msg_title_error"), str(e))
            return

        self.changed = True
        self._reload_list(select_key=key)

    def _on_delete(self) -> None:
        if not self._current_key or self._current_is_builtin:
            return
        reply = QMessageBox.question(
            self,
            _("title_preset_manager"),
            _("msg_confirm_delete_preset").format(name=self.name_edit.text().strip()),
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        db.delete_custom_transcode_profile(self._current_key)
        self.changed = True
        self._reload_list()