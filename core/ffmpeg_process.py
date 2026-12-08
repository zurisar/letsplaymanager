"""Неблокирующие обёртки QProcess для ffmpeg/ffprobe.

Заменяет синхронный subprocess-подход (core/ffmpeg_worker.py) для транскодера:
- прогресс читается из stdout (-progress pipe:1), stderr остаётся под логи и ошибки;
- отмена — QProcess.kill() с grace-таймером, без зомби и без блокировки UI;
- probe асинхронный, длительность не подвешивает интерфейс на пачке файлов.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import deque
from dataclasses import dataclass, field

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal

from core.config import BASE_DIR, _

__all__ = [
    "get_tool_path", "subprocess_flags", "MediaInfo", "ProgressSnapshot",
    "probe_media", "parse_probe_json", "FFprobeProcess", "FFmpegProcess",
    "humanize_stderr",
]

_CREATE_NO_WINDOW = 0x08000000


# ------------------------------------------------------------------ утилиты

def get_tool_path(tool_name: str) -> str:
    """Локальный ffmpeg/ffprobe из bin/, иначе системный бинарник."""
    ext = ".exe" if os.name == "nt" else ""
    local = os.path.join(BASE_DIR, "bin", f"{tool_name}{ext}")
    return local if os.path.exists(local) else tool_name


def subprocess_flags() -> int:
    return _CREATE_NO_WINDOW if os.name == "nt" else 0


def format_command(cmd: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(cmd)
    return " ".join(cmd)


def _prepare_process(proc: QProcess) -> None:
    """Общие настройки: раздельные каналы, отсутствие цвета в логе."""
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
    env = QProcessEnvironment.systemEnvironment()
    env.insert("AV_LOG_FORCE_NOCOLOR", "1")
    env.insert("AV_LOG_FORCE_NO_WIN32_CONSOLE", "1")
    proc.setProcessEnvironment(env)


def _no_console_window(args) -> None:
    """CREATE_NO_WINDOW для дочернего процесса в frozen-сборке (иначе мигает консоль)."""
    try:
        args.flags = args.flags | QProcess.CreateProcessArgumentFlag.CreateNoWindow
    except (TypeError, AttributeError):
        try:
            args.flags = _CREATE_NO_WINDOW
        except (TypeError, AttributeError):
            pass


def _to_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


_HMS_RE = re.compile(r"(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)")
_FPS_RE = re.compile(r"^(\d+)/(\d+)$")
_RE_DURATION = re.compile(r"Duration:\s*(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)")


def parse_hms(text: str) -> float:
    m = _HMS_RE.search(text or "")
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def parse_fps(value: str) -> float:
    if not value:
        return 0.0
    m = _FPS_RE.match(value.strip())
    if m:
        den = int(m.group(2))
        return int(m.group(1)) / den if den else 0.0
    return _to_float(value)


# ------------------------------------------------------------------ probe

@dataclass
class MediaInfo:
    path: str = ""
    duration: float = 0.0
    size: int = 0
    bitrate: int = 0
    container: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    acodec: str = ""
    has_video: bool = False
    has_audio: bool = False
    audio_channels: int = 0
    sample_rate: int = 0
    raw: dict = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return self.duration > 0 and (self.has_video or self.has_audio)

    @property
    def resolution_label(self) -> str:
        return f"{self.width}x{self.height}" if self.width and self.height else ""


_PROBE_ARGS = ["-v", "error", "-print_format", "json", "-show_format", "-show_streams"]


def parse_probe_json(raw: str, path: str = "") -> MediaInfo | None:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return None

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    info = MediaInfo(path=path, raw=data)
    info.duration = _to_float(fmt.get("duration"))
    info.size = _to_int(fmt.get("size"))
    info.bitrate = _to_int(fmt.get("bit_rate"))
    fmt_names = [x.strip().lower() for x in (fmt.get("format_name") or "").split(",") if x.strip()]
    ext = os.path.splitext(path)[1].lstrip(".").lower() if path else ""
    if ext and ext in fmt_names:
        info.container = ext
    elif ext == "mkv" and "matroska" in fmt_names:
        info.container = "mkv"
    else:
        info.container = fmt_names[0] if fmt_names else ext

    for st in streams:
        kind = st.get("codec_type")
        if kind == "video" and not info.has_video:
            # обложку аудиофайла не считаем видеопотоком
            if (st.get("disposition") or {}).get("attached_pic") == 1:
                continue
            info.has_video = True
            info.vcodec = st.get("codec_name") or ""
            info.width = _to_int(st.get("width"))
            info.height = _to_int(st.get("height"))
            info.fps = parse_fps(st.get("avg_frame_rate") or st.get("r_frame_rate") or "")
        elif kind == "audio" and not info.has_audio:
            info.has_audio = True
            info.acodec = st.get("codec_name") or ""
            info.audio_channels = _to_int(st.get("channels"))
            info.sample_rate = _to_int(st.get("sample_rate"))

    if info.duration <= 0:
        # mkv/mov иногда не имеют format.duration — берём из потока
        for st in streams:
            info.duration = _to_float(st.get("duration"))
            if info.duration > 0:
                break

    return info


def probe_media(path: str, timeout: int = 20) -> MediaInfo | None:
    """Синхронный probe. Для UI-потока — только на один файл, пачку гонять через FFprobeProcess."""
    if not path or not os.path.exists(path):
        return None
    try:
        res = subprocess.run(
            [get_tool_path("ffprobe"), *_PROBE_ARGS, path],
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_probe_json(res.stdout.decode("utf-8", "ignore"), path)


class FFprobeProcess(QObject):
    """Асинхронный ffprobe: не блокирует UI при постановке пачки файлов в очередь."""

    finished = pyqtSignal(bool, object)  # ok, MediaInfo | None

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.path = path
        self._buf = b""
        self._done = False
        self._proc = QProcess(self)
        _prepare_process(self._proc)
        self._proc.setProgram(get_tool_path("ffprobe"))
        self._proc.setArguments([*_PROBE_ARGS, path])
        self._proc.readyReadStandardOutput.connect(self._read)
        self._proc.errorOccurred.connect(self._on_error)
        self._proc.finished.connect(self._on_finished)

    def start(self) -> "FFprobeProcess":
        self._proc.start()
        return self

    def cancel(self) -> None:
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()

    def _read(self) -> None:
        self._buf += bytes(self._proc.readAllStandardOutput())

    def _on_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._emit(False, None)

    def _on_finished(self, code, status) -> None:
        self._buf += bytes(self._proc.readAllStandardOutput())
        ok = code == 0 and status == QProcess.ExitStatus.NormalExit
        info = parse_probe_json(self._buf.decode("utf-8", "ignore"), self.path) if ok else None
        self._emit(bool(info and info.is_valid), info)

    def _emit(self, ok: bool, info) -> None:
        if self._done:
            return
        self._done = True
        self.finished.emit(ok, info)


# ------------------------------------------------------------------ progress

@dataclass
class ProgressSnapshot:
    percent: float = 0.0
    out_time: float = 0.0
    duration: float = 0.0
    fps: float = 0.0
    speed: str = ""
    speed_value: float = 0.0
    eta_sec: int = 0
    bitrate: str = ""
    size: int = 0
    frame: int = 0
    state: str = ""  # continue | end

    @property
    def eta_text(self) -> str:
        if self.eta_sec <= 0:
            return ""
        h, rest = divmod(int(self.eta_sec), 3600)
        m, s = divmod(rest, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    @property
    def speed_text(self) -> str:
        return "" if self.speed in ("", "N/A") else self.speed


# ------------------------------------------------------------------ ffmpeg

_ERROR_HINTS = (
    (re.compile(r"No such file or directory", re.I), "err_source_not_found"),
    (re.compile(r"No space left on device", re.I), "err_no_space"),
    (re.compile(r"Permission denied", re.I), "err_permission_denied"),
    (re.compile(r"Unknown encoder|Encoder .*not found|Unknown decoder", re.I), "err_unknown_encoder"),
    (re.compile(r"Invalid data found when processing input", re.I), "err_invalid_input"),
    (re.compile(r"does not contain any stream|Output file .* is empty", re.I), "err_no_stream"),
)

_NOISE = re.compile(
    r"^(configuration:|lib(av|sw|postproc)|built with|  (lib|encoder|decoder)|"
    r"Press \[q\]|At least one output file)", re.I
)


def _last_meaningful(lines) -> str:
    for line in reversed(list(lines)):
        stripped = line.strip()
        if not stripped or _NOISE.match(stripped):
            continue
        return stripped[:300]
    return ""


def humanize_stderr(lines) -> str:
    """Превращает хвост stderr в понятное сообщение + строку для лога."""
    text = "\n".join(lines)
    for pattern, key in _ERROR_HINTS:
        if pattern.search(text):
            detail = _last_meaningful(lines)
            return f"{_(key)}: {detail}" if detail else _(key)
    detail = _last_meaningful(lines)
    return f"{_('err_ffmpeg_failed')}: {detail}" if detail else _("err_ffmpeg_failed")


class FFmpegProcess(QObject):
    """Один запуск ffmpeg. Не блокирует поток, в котором создан."""

    progress = pyqtSignal(object)      # ProgressSnapshot (переиспользуемый объект — копируй, если хранишь)
    log_line = pyqtSignal(str)
    finished = pyqtSignal(bool, str)   # ok, message

    def __init__(self, args: list[str], duration: float = 0.0, program: str | None = None, parent=None):
        super().__init__(parent)
        self._args = list(args)
        self._program = program or get_tool_path("ffmpeg")
        self._duration = max(0.0, _to_float(duration))
        self._snap = ProgressSnapshot(duration=self._duration)
        self._pending: dict[str, str] = {}
        self._stderr: deque[str] = deque(maxlen=100)
        self._stderr_buf = ""
        self._canceled = False
        self._done = False
        self._kill_timer: QTimer | None = None

        self._proc = QProcess(self)
        _prepare_process(self._proc)
        self._proc.readyReadStandardOutput.connect(self._read_progress)
        self._proc.readyReadStandardError.connect(self._read_stderr)
        self._proc.finished.connect(self._on_finished)
        self._proc.errorOccurred.connect(self._on_error)

    @classmethod
    def from_command(cls, cmd: list[str], duration: float = 0.0, parent=None) -> "FFmpegProcess":
        """cmd — полная команда, где cmd[0] это путь к ffmpeg."""
        return cls(cmd[1:], duration=duration, program=cmd[0], parent=parent)

    @property
    def was_canceled(self) -> bool:
        return self._canceled

    @property
    def stderr_tail(self) -> list[str]:
        return list(self._stderr)

    # -- запуск

    def start(self) -> "FFmpegProcess":
        args = self._args
        if "-progress" not in args:
            args = ["-hide_banner", "-nostats", "-nostdin", "-progress", "pipe:1", *args]
        self.log_line.emit("CMD: " + format_command([self._program, *args]))
        self._proc.setProgram(self._program)
        self._proc.setArguments(args)
        self._proc.start()
        return self

    def cancel(self) -> None:
        if self._canceled:
            return
        self._canceled = True
        if self._proc.state() == QProcess.ProcessState.NotRunning:
            return
        if os.name == "nt":
            # WM_CLOSE консольному ffmpeg не доставляется — убиваем сразу
            self._proc.kill()
            return
        self._proc.terminate()          # SIGTERM
        if self._kill_timer is None:
            self._kill_timer = QTimer(self)
            self._kill_timer.setSingleShot(True)
            self._kill_timer.timeout.connect(self._force_kill)
        self._kill_timer.start(2500)

    def _force_kill(self) -> None:
        if self._proc.state() != QProcess.ProcessState.NotRunning:
            self._proc.kill()

    # -- чтение каналов

    def _read_progress(self) -> None:
        chunk = bytes(self._proc.readAllStandardOutput()).decode("utf-8", "ignore")
        if not chunk:
            return
        for raw in chunk.splitlines():
            line = raw.strip()
            if not line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if key == "progress":
                self._emit_snapshot(value)
            elif key:
                self._pending[key] = value

    def _emit_snapshot(self, state: str) -> None:
        snap, p = self._snap, self._pending
        if "out_time_us" in p:
            snap.out_time = _to_float(p["out_time_us"]) / 1_000_000.0
        elif "out_time" in p:
            snap.out_time = parse_hms(p["out_time"])
        if "fps" in p:
            snap.fps = _to_float(p["fps"])
        if "speed" in p:
            snap.speed = p["speed"]
            snap.speed_value = _to_float(snap.speed.rstrip("x"))
        if "bitrate" in p:
            snap.bitrate = p["bitrate"]
        if "total_size" in p:
            snap.size = _to_int(p["total_size"])
        if "frame" in p:
            snap.frame = _to_int(p["frame"])

        snap.duration = self._duration
        if self._duration > 0:
            snap.percent = min(100.0, max(0.0, snap.out_time * 100.0 / self._duration))
            if snap.speed_value > 0 and snap.out_time < self._duration:
                snap.eta_sec = int((self._duration - snap.out_time) / snap.speed_value)
        if state == "end":
            snap.percent = 100.0
            snap.eta_sec = 0
        snap.state = state

        self._pending.clear()
        self.progress.emit(snap)

    def _read_stderr(self) -> None:
        self._consume_stderr(bytes(self._proc.readAllStandardError()).decode("utf-8", "ignore"))

    def _consume_stderr(self, chunk: str) -> None:
        if not chunk:
            return
        self._stderr_buf += chunk
        *lines, self._stderr_buf = self._stderr_buf.split("\n")
        if len(self._stderr_buf) > 8192:
            self._stderr_buf = self._stderr_buf[-8192:]
        for line in lines:
            self._handle_line(line.rstrip())

    def _handle_line(self, line: str) -> None:
        if not line.strip():
            return
        self._stderr.append(line)
        if self._duration <= 0:
            m = _RE_DURATION.search(line)
            if m:
                self._duration = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                                  + float(m.group(3)))
                self._snap.duration = self._duration
        self.log_line.emit(line)

    # -- завершение

    def _on_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self.log_line.emit("failed to start: " + self._program)
            self._emit_finished(False, _("err_ffmpeg_start"))

    def _on_finished(self, code, status) -> None:
        if self._kill_timer is not None:
            self._kill_timer.stop()
        self._read_stderr()
        if self._stderr_buf:
            self._handle_line(self._stderr_buf.rstrip())
            self._stderr_buf = ""

        if self._canceled:
            self._emit_finished(False, _("status_canceled"))
            return
        if status == QProcess.ExitStatus.CrashExit:
            self._emit_finished(False, _("err_ffmpeg_crashed"))
            return
        if code == 0:
            self._snap.percent = 100.0
            self._snap.eta_sec = 0
            self._snap.state = "end"
            self.progress.emit(self._snap)
            self._emit_finished(True, _("status_done"))
            return
        self._emit_finished(False, humanize_stderr(self._stderr))

    def _emit_finished(self, ok: bool, message: str) -> None:
        if self._done:
            return
        self._done = True
        self.finished.emit(ok, message)