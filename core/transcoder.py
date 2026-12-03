import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from PyQt6.QtCore import QObject, QThread, pyqtSignal
from core.config import BASE_DIR, _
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
    """Возвращает профили из БД с локализованным display_name только для встроенных."""
    profiles = db.get_transcode_profiles()
    for p in profiles:
        p["display_name"] = _(p["name"]) if p["is_builtin"] else p["name"]
    return profiles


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


def get_media_duration(filepath: str) -> float:
    """Определяет длительность медиафайла в секундах через ffprobe."""
    if not os.path.exists(filepath):
        return 0.0
    cmd = [
        get_tool_path("ffprobe"),
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        filepath,
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=_subprocess_flags(),
            timeout=15,
        )
        val = res.stdout.strip()
        return float(val) if val else 0.0
    except Exception:
        return 0.0


def build_ffmpeg_command(
    input_path: str,
    output_path: str,
    profile_key: str = "remux",
    bitrate_mbps: int | None = None,
    custom_args: list[str] | None = None,
) -> list[str]:
    """Собирает CLI-команду FFmpeg из профиля БД и опциональных переопределений."""
    cmd = [get_tool_path("ffmpeg"), "-y", "-i", input_path]

    if custom_args is not None:
        cmd.extend(custom_args)
        cmd.append(output_path)
        return cmd

    profile = get_profile_by_key(profile_key)
    video_args = list(profile.get("video_args", []))
    audio_args = list(profile.get("audio_args", []))

    if bitrate_mbps and profile.get("key") != "remux":
        cleaned = []
        skip_next = False
        for arg in video_args:
            if skip_next:
                skip_next = False
                continue
            if arg in ("-rc", "-qp_p", "-qp_i", "-cq", "-crf", "-b:v", "-maxrate", "-bufsize"):
                skip_next = True
                continue
            cleaned.append(arg)
        bitrate_str = f"{bitrate_mbps}M"
        bufsize_str = f"{bitrate_mbps * 2}M"
        cleaned.extend(["-b:v", bitrate_str, "-maxrate", bitrate_str, "-bufsize", bufsize_str])
        video_args = cleaned

    cmd.extend(video_args)
    cmd.extend(audio_args)
    cmd.append(output_path)
    return cmd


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
    error_message: str = ""
    logs: list[str] = field(default_factory=list)


class _TranscodeWorker(QThread):
    progress_updated = pyqtSignal(str, int, str, str)  # task_id, percent, speed, eta
    log_line = pyqtSignal(str, str)                    # task_id, line
    task_completed = pyqtSignal(str, bool, str)        # task_id, success, message

    _RE_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
    _RE_SPEED = re.compile(r"speed=\s*([\d.]+x)")
    _RE_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")

    def __init__(self, task: TranscodeTask):
        super().__init__()
        self.task = task
        self._process: subprocess.Popen | None = None
        self._cancel_requested = False

    def cancel(self) -> None:
        self._cancel_requested = True
        if self._process and self._process.poll() is None:
            try:
                self._process.terminate()
                self._process.wait(timeout=3)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass

    def _same_paths(self) -> bool:
        src = os.path.normcase(os.path.normpath(self.task.input_path))
        dst = os.path.normcase(os.path.normpath(self.task.output_path))
        return src == dst

    def _cleanup_partial_output(self) -> None:
        # Никогда не удаляем output_path, если он совпадает с исходником
        if self._same_paths():
            return
        if os.path.exists(self.task.output_path):
            try:
                os.remove(self.task.output_path)
            except OSError:
                pass

    def _safe_remove_source(self) -> None:
        """Безопасно отправляет исходник в Корзину (или удаляет) только после проверки выходного файла."""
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

    def _run_move_only(self) -> None:
        src = os.path.normpath(self.task.input_path)
        dst = os.path.normpath(self.task.output_path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)

        if self._same_paths():
            self.progress_updated.emit(self.task.task_id, 100, "", "00:00")
            self.task_completed.emit(self.task.task_id, True, _("status_done"))
            return

        total_size = os.path.getsize(src)
        try:
            os.replace(src, dst)
            self.progress_updated.emit(self.task.task_id, 100, "instant", "00:00")
            self.task_completed.emit(self.task.task_id, True, _("status_done"))
            return
        except OSError:
            pass

        chunk_size = 16 * 1024 * 1024
        copied = 0
        start_ts = time.monotonic()

        with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
            while True:
                if self._cancel_requested:
                    break
                buf = fsrc.read(chunk_size)
                if not buf:
                    break
                fdst.write(buf)
                copied += len(buf)

                if total_size > 0:
                    pct = min(99, int(copied * 100 / total_size))
                    elapsed = max(0.01, time.monotonic() - start_ts)
                    mb_sec = (copied / (1024 * 1024)) / elapsed
                    rem_bytes = total_size - copied
                    eta_sec = int(rem_bytes / (copied / elapsed)) if copied > 0 else 0
                    eta_str = f"{eta_sec // 60:02d}:{eta_sec % 60:02d}"
                    self.progress_updated.emit(self.task.task_id, pct, f"{mb_sec:.0f} MB/s", eta_str)

        if self._cancel_requested:
            self._cleanup_partial_output()
            self.task_completed.emit(self.task.task_id, False, _("status_canceled"))
            return

        shutil.copystat(src, dst)
        os.remove(src)
        self.progress_updated.emit(self.task.task_id, 100, "", "00:00")
        self.task_completed.emit(self.task.task_id, True, _("status_done"))

    def run(self) -> None:
        try:
            profile = get_profile_by_key(self.task.profile_key)
            if profile.get("mode") == "move" and self.task.custom_args is None:
                self._run_move_only()
                return

            if self._same_paths():
                self.task_completed.emit(
                    self.task.task_id, False, "Input and output paths cannot be identical"
                )
                return

            os.makedirs(os.path.dirname(os.path.abspath(self.task.output_path)), exist_ok=True)
            duration = get_media_duration(self.task.input_path)

            cmd = build_ffmpeg_command(
                input_path=self.task.input_path,
                output_path=self.task.output_path,
                profile_key=self.task.profile_key,
                bitrate_mbps=self.task.bitrate_mbps,
                custom_args=self.task.custom_args,
            )

            self.log_line.emit(self.task.task_id, "CMD: " + " ".join(cmd))

            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                creationflags=_subprocess_flags(),
            )

            last_speed = ""
            for raw_line in self._process.stdout:
                if self._cancel_requested:
                    break
                line = raw_line.strip()
                if not line:
                    continue

                self.log_line.emit(self.task.task_id, line)

                if duration <= 0:
                    m_dur = self._RE_DURATION.search(line)
                    if m_dur:
                        h, m, s = float(m_dur.group(1)), float(m_dur.group(2)), float(m_dur.group(3))
                        duration = h * 3600 + m * 60 + s

                m_spd = self._RE_SPEED.search(line)
                if m_spd:
                    last_speed = m_spd.group(1)

                m_time = self._RE_TIME.search(line)
                if m_time and duration > 0:
                    h, m, s = float(m_time.group(1)), float(m_time.group(2)), float(m_time.group(3))
                    cur_sec = h * 3600 + m * 60 + s
                    pct = max(0, min(99, int(cur_sec * 100 / duration)))

                    eta_str = ""
                    if last_speed.endswith("x"):
                        try:
                            spd_val = float(last_speed[:-1])
                            if spd_val > 0:
                                rem_sec = max(0, int((duration - cur_sec) / spd_val))
                                eta_str = f"{rem_sec // 60:02d}:{rem_sec % 60:02d}"
                        except ValueError:
                            pass

                    self.progress_updated.emit(self.task.task_id, pct, last_speed, eta_str)

            self._process.wait()

            if self._cancel_requested:
                self._cleanup_partial_output()
                self.task_completed.emit(self.task.task_id, False, _("status_canceled"))
                return

            if self._process.returncode == 0:
                out_ok = (
                    os.path.exists(self.task.output_path)
                    and os.path.getsize(self.task.output_path) > 1024
                )
                if not out_ok:
                    self.task_completed.emit(
                        self.task.task_id, False, _("status_conversion_error")
                    )
                    return

                if self.task.delete_source:
                    self._safe_remove_source()

                self.progress_updated.emit(self.task.task_id, 100, last_speed, "00:00")
                self.task_completed.emit(self.task.task_id, True, _("status_done"))
            else:
                self._cleanup_partial_output()
                tail = "\n".join(self.task.logs[-8:])
                self.task_completed.emit(self.task.task_id, False, tail or _("status_conversion_error"))

        except Exception as e:
            self._cleanup_partial_output()
            self.task_completed.emit(self.task.task_id, False, str(e))


class TranscodeQueueManager(QObject):
    """Управляет очередью задач транскодирования и последовательным запуском воркеров."""
    queue_updated = pyqtSignal()
    task_started = pyqtSignal(str)
    task_progress = pyqtSignal(str, int, str, str)  # task_id, percent, speed, eta
    task_finished = pyqtSignal(str, bool, str)       # task_id, success, message
    queue_finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tasks: list[TranscodeTask] = []
        self._current_worker: _TranscodeWorker | None = None
        self._current_task: TranscodeTask | None = None
        self.is_paused: bool = False

    def enqueue(self, task: TranscodeTask, auto_start: bool = True) -> TranscodeTask:
        self.tasks.append(task)
        self.queue_updated.emit()
        if auto_start and not self.is_paused and self._current_worker is None:
            self.start_next()
        return task

    def get_task(self, task_id: str) -> TranscodeTask | None:
        return next((t for t in self.tasks if t.task_id == task_id), None)

    def start_next(self) -> None:
        if self._current_worker is not None or self.is_paused:
            return

        next_task = next((t for t in self.tasks if t.status == TaskStatus.QUEUED), None)
        if not next_task:
            self.queue_finished.emit()
            return

        self._current_task = next_task
        next_task.status = TaskStatus.RUNNING
        next_task.progress = 0
        next_task.error_message = ""

        worker = _TranscodeWorker(next_task)
        worker.progress_updated.connect(self._on_worker_progress)
        worker.log_line.connect(self._on_worker_log)
        worker.task_completed.connect(self._on_worker_completed)
        self._current_worker = worker

        self.task_started.emit(next_task.task_id)
        self.queue_updated.emit()
        worker.start()

    def _on_worker_progress(self, task_id: str, percent: int, speed: str, eta: str) -> None:
        task = self.get_task(task_id)
        if task:
            task.progress = percent
            task.speed = speed
            task.eta = eta
        self.task_progress.emit(task_id, percent, speed, eta)

    def _on_worker_log(self, task_id: str, line: str) -> None:
        task = self.get_task(task_id)
        if task:
            task.logs.append(line)
            if len(task.logs) > 500:
                task.logs = task.logs[-500:]

    def _on_worker_completed(self, task_id: str, success: bool, message: str) -> None:
        task = self.get_task(task_id)
        if task:
            if message == _("status_canceled"):
                task.status = TaskStatus.CANCELED
            elif success:
                task.status = TaskStatus.COMPLETED
                task.progress = 100
            else:
                task.status = TaskStatus.FAILED
                task.error_message = message

        self._current_worker = None
        self._current_task = None
        self.task_finished.emit(task_id, success, message)
        self.queue_updated.emit()
        self.start_next()

    def cancel_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if not task:
            return
        if task.status == TaskStatus.QUEUED:
            task.status = TaskStatus.CANCELED
            self.queue_updated.emit()
        elif task.status == TaskStatus.RUNNING and self._current_worker:
            self._current_worker.cancel()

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
            if not self.is_paused and self._current_worker is None:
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