"""Префлайт-анализ аудиодорожек через ffprobe + ffmpeg volumedetect (Issue #23)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass

from PyQt6.QtCore import QThread, pyqtSignal

from core.config import _
from core.ffmpeg_process import get_tool_path, subprocess_flags

__all__ = ["AudioTrackReport", "AudioPreflightWorker"]

_MEAN_RE = re.compile(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")
_MAX_RE = re.compile(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")

# Пороги оценки громкости (dB)
_SILENT_MAX_DB = -60.0
_CLIPPING_MAX_DB = -0.5
_QUIET_MEAN_DB = -32.0


@dataclass
class AudioTrackReport:
    audio_index: int
    title: str = ""
    codec: str = ""
    channels: int = 0
    sample_rate: int = 0
    mean_volume: float | None = None
    max_volume: float | None = None
    status: str = "ok"  # ok | silent | quiet | clipping | error

    @property
    def label(self) -> str:
        base = f"#{self.audio_index + 1}"
        if self.title:
            base += f" ({self.title})"
        meta = " ".join(p for p in (self.codec.upper() if self.codec else "", f"{self.channels}ch" if self.channels else "") if p)
        return f"{base} — {meta}" if meta else base


def _classify_volume(mean_db: float | None, max_db: float | None) -> str:
    if max_db is None or max_db <= _SILENT_MAX_DB:
        return "silent"
    if max_db >= _CLIPPING_MAX_DB:
        return "clipping"
    if mean_db is not None and mean_db < _QUIET_MEAN_DB:
        return "quiet"
    return "ok"


class AudioPreflightWorker(QThread):
    """Асинхронно проверяет все аудиодорожки файла через volumedetect."""

    progress = pyqtSignal(int, int)       # current_idx (1-based), total_tracks
    finished = pyqtSignal(bool, object, str)  # ok, list[AudioTrackReport], error_msg

    def __init__(self, filepath: str, parent=None):
        super().__init__(parent)
        self.filepath = filepath
        self._canceled = False
        self._proc: subprocess.Popen | None = None

    def cancel(self) -> None:
        self._canceled = True
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.kill()
            except OSError:
                pass

    def _probe_audio_streams(self) -> list[dict]:
        cmd = [
            get_tool_path("ffprobe"),
            "-v", "error",
            "-select_streams", "a",
            "-show_streams",
            "-print_format", "json",
            self.filepath,
        ]
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=20,
            creationflags=subprocess_flags(),
        )
        if res.returncode != 0:
            return []
        data = json.loads(res.stdout.decode("utf-8", "ignore") or "{}")
        return data.get("streams") or []

    def _analyze_track(self, audio_idx: int) -> tuple[float | None, float | None, bool]:
        cmd = [
            get_tool_path("ffmpeg"),
            "-hide_banner",
            "-nostats",
            "-nostdin",
            "-i", self.filepath,
            "-map", f"0:a:{audio_idx}",
            "-vn", "-sn", "-dn",
            "-af", "volumedetect",
            "-f", "null",
            "-",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess_flags(),
        )
        _out, err = self._proc.communicate()
        rc = self._proc.returncode
        self._proc = None

        if self._canceled or rc != 0:
            return None, None, False

        text = (err or b"").decode("utf-8", "ignore")
        m_mean = _MEAN_RE.search(text)
        m_max = _MAX_RE.search(text)
        mean_db = float(m_mean.group(1)) if m_mean else None
        max_db = float(m_max.group(1)) if m_max else None
        return mean_db, max_db, True

    def run(self) -> None:
        if not self.filepath or not os.path.exists(self.filepath):
            self.finished.emit(False, [], _("err_source_not_found"))
            return

        try:
            streams = self._probe_audio_streams()
        except Exception as e:
            self.finished.emit(False, [], str(e))
            return

        if not streams:
            self.finished.emit(False, [], _("err_no_audio_streams"))
            return

        reports: list[AudioTrackReport] = []
        total = len(streams)

        for idx, st in enumerate(streams):
            if self._canceled:
                self.finished.emit(False, [], _("status_canceled"))
                return

            self.progress.emit(idx + 1, total)
            tags = st.get("tags") or {}
            title = tags.get("title") or tags.get("handler_name") or ""
            report = AudioTrackReport(
                audio_index=idx,
                title=title.strip(),
                codec=st.get("codec_name") or "",
                channels=int(st.get("channels") or 0),
                sample_rate=int(st.get("sample_rate") or 0),
            )

            mean_db, max_db, ok = self._analyze_track(idx)
            if self._canceled:
                self.finished.emit(False, [], _("status_canceled"))
                return

            if not ok:
                report.status = "error"
            else:
                report.mean_volume = mean_db
                report.max_volume = max_db
                report.status = _classify_volume(mean_db, max_db)

            reports.append(report)

        self.finished.emit(True, reports, "")