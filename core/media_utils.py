import math
import os
import subprocess
import sys

from core.config import _
from core.ffmpeg_worker import get_tool_path
from database import update_episode_metadata

DEFAULT_VIDEO_EXTENSIONS = (".mkv", ".mp4", ".mov", ".avi")


def find_episode_video(
    ep_folder: str,
    extensions: tuple[str, ...] = DEFAULT_VIDEO_EXTENSIONS,
    prefer_ext: str | None = ".mp4",
) -> str | None:
    """Ищет видеофайл в папке эпизода с опциональным приоритетом расширения."""
    if not ep_folder or not os.path.isdir(ep_folder):
        return None

    exts = tuple(e.lower() for e in extensions)
    pref = prefer_ext.lower() if prefer_ext else None
    video_file = None

    for fname in os.listdir(ep_folder):
        lower_name = fname.lower()
        if lower_name.endswith(exts):
            video_file = os.path.join(ep_folder, fname)
            if pref and lower_name.endswith(pref):
                break

    return video_file


def format_file_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "0 B"
    size_names = ("B", "KB", "MB", "GB", "TB")
    i = min(int(math.floor(math.log(size_bytes, 1024))), len(size_names) - 1)
    p = math.pow(1024, i)
    return f"{round(size_bytes / p, 2)} {size_names[i]}"


def get_video_duration(filepath: str) -> str:
    try:
        kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = 0x08000000

        result = subprocess.run(
            [
                get_tool_path("ffprobe"),
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                filepath,
            ],
            **kwargs,
        )
        seconds = float(result.stdout.strip())
        m, s = divmod(int(seconds), 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"
    except Exception:
        return _("status_error")


def probe_and_save_video_meta(ep_id: int, video_file: str) -> tuple[str, str]:
    size_text = format_file_size(os.path.getsize(video_file))
    duration_text = get_video_duration(video_file)
    update_episode_metadata(ep_id, size_text, duration_text)
    return size_text, duration_text


def get_folder_size(folder_path: str) -> int:
    """Рекурсивно возвращает размер папки в байтах (0, если папки нет)."""
    if not folder_path or not os.path.isdir(folder_path):
        return 0
    total = 0
    stack = [folder_path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return total