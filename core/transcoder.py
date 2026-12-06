import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from core.config import BASE_DIR, _
from core.ffmpeg_process import (
    FFmpegProcess, FFprobeProcess, MediaInfo, ProgressSnapshot,
    format_command, get_tool_path, probe_media,  # get_tool_path реэкспортируется для совместимости
)
import database as db


def get_tool_path(tool_name: str) -> str:
    """Возвращает путь к локальному ffmpeg/ffprobe в bin/, либо системный бинарник."""
    ext = ".exe" if os.name == "nt" else ""
    local_path = os.path.join(BASE_DIR, "bin", f"{tool_name}{ext}")
    if os.path.exists(local_path):
        return local_path
    return tool_name


def _subprocess_flags() -> int:
    return 0x08000000 if os.name == "nt" else 0


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


def get_all_profiles() -> list[dict]:
    profiles = db.get_transcode_profiles()
    for p in profiles:
        p["display_name"] = _(p["name"]) if p.get("is_builtin") else p["name"]
        desc = p.get("description") or ""
        p["display_description"] = _(desc) if p.get("is_builtin") and desc else desc
    return profiles


def get_profile_output_ext(profile_key: str, source_path: str = "", fallback: str = ".mp4") -> str:
    """Расширение выходного файла: из профиля, иначе из исходника, иначе .mp4."""
    ext = (get_profile_by_key(profile_key).get("ext") or "").strip()
    if ext:
        return ext if ext.startswith(".") else "." + ext
    if source_path:
        src_ext = os.path.splitext(source_path)[1].lower()
        if src_ext:
            return src_ext
    return fallback


def get_profile_by_key(profile_key: str) -> dict:
    """Находит профиль в БД по ключу; если не найден — возвращает remux."""
    profiles = get_all_profiles()
    for p in profiles:
        if p["key"] == profile_key:
            return p
    for p in profiles:
        if p["key"] == "remux":
            return p
    return profiles[0] if profiles else {
        "key": "remux",
        "name": "profile_remux",
        "display_name": _("profile_remux"),
        "mode": "ffmpeg",
        "video_args": ["-c", "copy", "-movflags", "+faststart"],
        "audio_args": [],
        "is_builtin": True,
    }

def get_vaapi_device() -> str:
    """Render-узел для VAAPI. Пустая строка, если устройств нет (обычно Windows/macOS)."""
    override = os.environ.get("LPM_VAAPI_DEVICE", "").strip()
    if override:
        return override
    for pattern in ("/dev/dri/renderD*", "/dev/dri/card*"):
        found = sorted(glob.glob(pattern))
        if found:
            return found[0]
    return ""


def profile_requirement_error(profile: dict) -> str:
    """i18n-ключ ошибки, если профиль физически не может работать здесь. '' — всё ок."""
    video_args = profile.get("video_args") or []
    if profile.get("hwaccel") == "vaapi":
        if "-vaapi_device" not in video_args and not get_vaapi_device():
            return "err_vaapi_unavailable"
    return ""

def get_media_duration(filepath: str) -> float:
    """Совместимость: длительность через ffprobe (синхронно, для одного файла)."""
    info = probe_media(filepath)
    return info.duration if info else 0.0


RATE_CONTROL_ARGS = frozenset({
    "-b:v", "-maxrate", "-minrate", "-bufsize", "-crf", "-cq", "-qp",
    "-qp_i", "-qp_p", "-qscale:v", "-q:v", "-rc", "-global_quality",
})


def _strip_rate_control(args: list[str]) -> list[str]:
    """Убирает управление битрейтом из профиля: все флаги из набора принимают значение."""
    out: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in RATE_CONTROL_ARGS:
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


def build_ffmpeg_command(
    input_path: str,
    output_path: str,
    profile_key: str = "remux",
    bitrate_mbps: int | None = None,
    custom_args: list[str] | None = None,
    info: MediaInfo | None = None,
) -> list[str]:
    """CLI-команда FFmpeg из профиля БД."""
    if custom_args is not None:
        return [get_tool_path("ffmpeg"), "-y", "-i", input_path, *custom_args, output_path]

    profile = get_profile_by_key(profile_key)
    video_args = list(profile.get("video_args") or [])
    filter_args = list(profile.get("filter_args") or [])
    audio_args = list(profile.get("audio_args") or [])

    if bitrate_mbps:
        video_args = _strip_rate_control(video_args)
        rate = f"{bitrate_mbps}M"
        video_args += ["-b:v", rate, "-maxrate", rate, "-bufsize", f"{bitrate_mbps * 2}M"]

    # -vaapi_device — входная опция, строго до -i
    input_args: list[str] = []
    if profile.get("hwaccel") == "vaapi" and "-vaapi_device" not in video_args:
        device = get_vaapi_device()
        if device:
            input_args = ["-vaapi_device", device]

    return [get_tool_path("ffmpeg"), "-y", *input_args, "-i", input_path,
            *video_args, *filter_args, *audio_args, output_path]


@dataclass
class TranscodeTask:
    title: str
    input_path: str
    output_path: str
    profile_key: str = "remux"
    bitrate_mbps: int | None = None
    custom_args: list[str] | None = None
    delete_source: bool = False
    meta: dict = field(default_factory=dict)

    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: TaskStatus = TaskStatus.QUEUED
    progress: int = 0
    speed: str = ""
    eta: str = ""
    fps: float = 0.0
    duration: float = 0.0
    out_time: float = 0.0
    error_message: str = ""
    logs: list[str] = field(default_factory=list)


class _CopyWorker(QThread):
    """Профили с mode='move': перенос файла вне UI-потока (ffmpeg не нужен)."""

    progress = pyqtSignal(object)     # ProgressSnapshot
    log = pyqtSignal(str)
    done = pyqtSignal(bool, str)      # ok, message

    def __init__(self, task: TranscodeTask):
        super().__init__()
        self.task = task
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        src = os.path.abspath(self.task.input_path)
        dst = os.path.abspath(self.task.output_path)
        try:
            if os.path.normcase(src) == os.path.normcase(dst):
                self.done.emit(True, _("status_done"))
                return
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.replace(src, dst)
                self.progress.emit(ProgressSnapshot(percent=100.0, state="end"))
                self.done.emit(True, _("status_done"))
                return
            except OSError:
                pass

            total = os.path.getsize(src)
            copied = 0
            started = time.monotonic()
            chunk = 16 * 1024 * 1024
            snap = ProgressSnapshot(duration=float(total), state="continue")

            with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
                while not self._cancel:
                    buf = fsrc.read(chunk)
                    if not buf:
                        break
                    fdst.write(buf)
                    copied += len(buf)
                    elapsed = max(0.01, time.monotonic() - started)
                    snap.out_time = float(copied)
                    snap.percent = min(99.0, copied * 100.0 / total) if total else 0.0
                    snap.eta_sec = int((total - copied) / (copied / elapsed)) if copied else 0
                    snap.speed = f"{(copied / (1024 * 1024)) / elapsed:.0f} MB/s"
                    self.progress.emit(snap)

            if self._cancel:
                if os.path.exists(dst):
                    try:
                        os.remove(dst)
                    except OSError:
                        pass
                self.done.emit(False, _("status_canceled"))
                return

            shutil.copystat(src, dst)
            os.remove(src)
            self.progress.emit(ProgressSnapshot(percent=100.0, state="end"))
            self.done.emit(True, _("status_done"))
        except Exception as e:
            self.done.emit(False, str(e))


class _TranscodeRunner(QObject):
    """Одна задача: probe → ffmpeg → проверка выхода → (опционально) удаление исходника."""

    progress = pyqtSignal(object)           # ProgressSnapshot
    log = pyqtSignal(str)
    done = pyqtSignal(bool, str, bool)      # ok, message, canceled

    def __init__(self, task: TranscodeTask, parent=None):
        super().__init__(parent)
        self.task = task
        self._profile: dict = {}
        self._probe: FFprobeProcess | None = None
        self._ffmpeg: FFmpegProcess | None = None
        self._copy: _CopyWorker | None = None
        self._info: MediaInfo | None = None
        self._duration = 0.0
        self._canceled = False
        self._done = False

    # -- жизненный цикл

    def start(self) -> None:
        try:
            self._profile = get_profile_by_key(self.task.profile_key)
            self.task.status = TaskStatus.RUNNING
            self.task.progress = 0
            self.task.error_message = ""

            if self._profile.get("mode") == "move" and self.task.custom_args is None:
                self._start_copy()
                return
            if self._same_paths():
                self._finish(False, _("err_same_paths"))
                return
            if not os.path.exists(self.task.input_path):
                self._finish(False, _("err_source_not_found"))
                return
            requirement_error = profile_requirement_error(self._profile)
            if requirement_error:
                self._finish(False, _(requirement_error))
                return

            self.log.emit("PROBE: " + self.task.input_path)
            self._probe = FFprobeProcess(self.task.input_path, parent=self)
            self._probe.finished.connect(self._on_probed)
            self._probe.start()
        except Exception as e:
            self.log.emit(f"START ERROR: {e}")
            self._finish(False, str(e))

    def cancel(self) -> None:
        self._canceled = True
        if self._ffmpeg is not None:
            self._ffmpeg.cancel()
        elif self._probe is not None:
            self._probe.cancel()
        elif self._copy is not None:
            self._copy.cancel()
        else:
            self._finish(False, _("status_canceled"), canceled=True)

    # -- move-режим

    def _start_copy(self) -> None:
        self._copy = _CopyWorker(self.task)
        self._copy.progress.connect(self._on_progress)
        self._copy.log.connect(self.log)
        self._copy.done.connect(self._on_copy_done)
        self._copy.start()

    def _on_copy_done(self, ok: bool, message: str) -> None:
        self._finish(ok, message, canceled=(not ok and message == _("status_canceled")))

    # -- ffmpeg

    def _on_probed(self, ok: bool, info) -> None:
        if self._canceled:
            self._finish(False, _("status_canceled"), canceled=True)
            return
        self._info = info if ok else None
        self._duration = self._info.duration if self._info else 0.0
        self.task.duration = self._duration
        self._start_ffmpeg()

    def _start_ffmpeg(self) -> None:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.task.output_path)), exist_ok=True)
        except OSError as e:
            self._finish(False, str(e))
            return

        cmd = build_ffmpeg_command(
            input_path=self.task.input_path,
            output_path=self.task.output_path,
            profile_key=self.task.profile_key,
            bitrate_mbps=self.task.bitrate_mbps,
            custom_args=self.task.custom_args,
            info=self._info,
        )
        self._ffmpeg = FFmpegProcess.from_command(cmd, duration=self._duration, parent=self)
        self._ffmpeg.progress.connect(self._on_progress)
        self._ffmpeg.log_line.connect(self.log)
        self._ffmpeg.finished.connect(self._on_ffmpeg_finished)
        self._ffmpeg.start()

    def _on_progress(self, snap: ProgressSnapshot) -> None:
        if snap.duration > 0 and self._duration <= 0:
            self._duration = snap.duration
        self.task.duration = self._duration
        self.task.out_time = snap.out_time
        self.progress.emit(snap)

    def _on_ffmpeg_finished(self, ok: bool, message: str) -> None:
        canceled = self._ffmpeg is not None and self._ffmpeg.was_canceled
        if canceled or self._canceled:
            self._cleanup_partial()
            self._finish(False, _("status_canceled"), canceled=True)
            return
        if not ok:
            self._cleanup_partial()
            self._finish(False, message or _("status_conversion_error"))
            return
        try:
            out_ok = os.path.getsize(self.task.output_path) > 1024
        except OSError:
            out_ok = False
        if not out_ok:
            self._cleanup_partial()
            self._finish(False, _("status_conversion_error"))
            return
        if self.task.delete_source:
            self._safe_remove_source()
        self._finish(True, _("status_done"))

    # -- файлы

    def _same_paths(self) -> bool:
        src = os.path.normcase(os.path.abspath(self.task.input_path))
        dst = os.path.normcase(os.path.abspath(self.task.output_path))
        return src == dst

    def _cleanup_partial(self) -> None:
        if self._same_paths():
            return
        if os.path.exists(self.task.output_path):
            try:
                os.remove(self.task.output_path)
            except OSError:
                pass

    def _safe_remove_source(self) -> None:
        if self._same_paths() or not os.path.exists(self.task.input_path):
            return
        try:
            from send2trash import send2trash
            send2trash(os.path.normpath(self.task.input_path))
        except ImportError:
            try:
                os.remove(self.task.input_path)
            except OSError:
                pass
        except OSError:
            pass

    def _finish(self, ok: bool, message: str, canceled: bool = False) -> None:
        if self._done:
            return
        self._done = True
        self.done.emit(ok, message, canceled)

class TranscodeQueueManager(QObject):
    """Управляет очередью задач транскодирования и последовательным запуском воркеров."""
    queue_updated = pyqtSignal()
    task_started = pyqtSignal(str)
    task_progress = pyqtSignal(str, int, str, str)  # task_id, percent, speed, eta
    task_finished = pyqtSignal(str, bool, str)       # task_id, success, message
    queue_finished = pyqtSignal()

    task_stats = pyqtSignal(str, object)   # task_id, ProgressSnapshot — для FPS/ETA в UI

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tasks: list[TranscodeTask] = []
        self._current_runner: _TranscodeRunner | None = None
        self._current_task: TranscodeTask | None = None
        self.is_paused: bool = False

    @property
    def has_active_tasks(self) -> bool:
        return self._current_runner is not None or any(
            t.status == TaskStatus.QUEUED for t in self.tasks
        )

    def enqueue(self, task: TranscodeTask, auto_start: bool = True) -> TranscodeTask:
        self.tasks.append(task)
        self.queue_updated.emit()
        if auto_start and not self.is_paused and self._current_runner is None:
            self.start_next()
        return task

    def get_task(self, task_id: str) -> TranscodeTask | None:
        return next((t for t in self.tasks if t.task_id == task_id), None)
        
    def start_next(self) -> None:
        if self._current_runner is not None or self.is_paused:
            return
        next_task = next((t for t in self.tasks if t.status == TaskStatus.QUEUED), None)
        if not next_task:
            self.queue_finished.emit()
            return

        self._current_task = next_task
        self._current_runner = _TranscodeRunner(next_task, parent=self)
        self._current_runner.progress.connect(self._on_runner_progress)
        self._current_runner.log.connect(self._on_runner_log)
        self._current_runner.done.connect(self._on_runner_done)

        self.task_started.emit(next_task.task_id)
        self.queue_updated.emit()
        self._current_runner.start()

    def _on_runner_progress(self, snap: ProgressSnapshot) -> None:
        task = self._current_task
        if task is None:
            return
        task.progress = int(snap.percent)
        task.speed = snap.speed_text
        task.eta = snap.eta_text
        task.fps = snap.fps
        task.duration = snap.duration or task.duration
        task.out_time = snap.out_time
        self.task_progress.emit(task.task_id, task.progress, task.speed, task.eta)
        self.task_stats.emit(task.task_id, snap)

    def _on_runner_log(self, line: str) -> None:
        task = self._current_task
        if task is None:
            return
        task.logs.append(line)
        if len(task.logs) > 2000:
            del task.logs[:1000]

    def _on_runner_done(self, ok: bool, message: str, canceled: bool) -> None:
        task = self._current_task
        if task is not None:
            if canceled:
                task.status = TaskStatus.CANCELED
            elif ok:
                task.status = TaskStatus.COMPLETED
                task.progress = 100
            else:
                task.status = TaskStatus.FAILED
                task.error_message = message
        self._current_runner = None
        self._current_task = None
        self.task_finished.emit(task.task_id if task else "", ok, message)
        self.queue_updated.emit()
        self.start_next()

    def cancel_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if not task:
            return
        if task.status == TaskStatus.QUEUED:
            task.status = TaskStatus.CANCELED
            self.queue_updated.emit()
        elif task.status == TaskStatus.RUNNING and self._current_runner:
            self._current_runner.cancel()

    def retry_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task and task.status in (TaskStatus.FAILED, TaskStatus.CANCELED):
            task.status = TaskStatus.QUEUED
            task.progress = 0
            task.speed = ""
            task.eta = ""
            task.error_message = ""
            task.logs.clear()
            self.queue_updated.emit()
            if not self.is_paused and self._current_runner is None:
                self.start_next()

    def remove_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if not task or task.status == TaskStatus.RUNNING:
            return
        self.tasks = [t for t in self.tasks if t.task_id != task_id]
        self.queue_updated.emit()

    def clear_finished(self) -> None:
        self.tasks = [
            t for t in self.tasks
            if t.status in (TaskStatus.QUEUED, TaskStatus.RUNNING)
        ]
        self.queue_updated.emit()

    def pause(self) -> None:
        self.is_paused = True
        self.queue_updated.emit()

    def resume(self) -> None:
        self.is_paused = False
        if self._current_runner is None:
            self.start_next()

    def cancel_all(self) -> None:
        if self._current_runner is not None:
            self._current_runner.cancel()
        for t in self.tasks:
            if t.status == TaskStatus.QUEUED:
                t.status = TaskStatus.CANCELED
        self.queue_updated.emit()

    def shutdown(self) -> None:
        """Вызывать из closeEvent главного окна, чтобы ffmpeg не остался сиротой."""
        if self._current_runner is not None:
            self._current_runner.cancel()

    def overall_progress(self) -> tuple[int, int]:
        """(готовых, всего) — под общий прогрессбар в диалоге."""
        total = len(self.tasks)
        done = sum(1 for t in self.tasks
                   if t.status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELED))
        return done, total