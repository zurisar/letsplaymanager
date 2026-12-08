import json
import sqlite3
from core.db.connection import get_connection


# --- Видеохостинги ---

def get_videohostings():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, key, display_name FROM videohostings")
        return cursor.fetchall()


def add_videohosting(key, display_name):
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO videohostings (key, display_name) VALUES (?, ?)",
                (key, display_name),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def delete_videohosting(hosting_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM videohostings WHERE id = ?", (hosting_id,))


# --- Плагины ---

def get_plugins_state() -> dict[str, dict]:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT plugin_id, is_enabled, settings_json FROM plugins")
        result = {}
        for pid, is_enabled, settings_raw in cursor.fetchall():
            try:
                settings = json.loads(settings_raw) if settings_raw else {}
            except json.JSONDecodeError:
                settings = {}
            result[pid] = {
                "is_enabled": bool(is_enabled),
                "settings": settings,
            }
        return result


def upsert_plugin_record(plugin_id: str, is_enabled: bool, is_builtin: bool, file_path: str):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO plugins (plugin_id, is_enabled, is_builtin, file_path)
            VALUES (?, ?, ?, ?)
            """,
            (plugin_id, int(is_enabled), int(is_builtin), file_path),
        )


def set_plugin_enabled_db(plugin_id: str, is_enabled: bool):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE plugins SET is_enabled = ? WHERE plugin_id = ?",
            (int(is_enabled), plugin_id),
        )


def save_plugin_settings_db(plugin_id: str, settings: dict):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE plugins SET settings_json = ? WHERE plugin_id = ?",
            (json.dumps(settings, ensure_ascii=False), plugin_id),
        )


def delete_plugin_record(plugin_id: str):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM plugins WHERE plugin_id = ?", (plugin_id,))


# --- Профили транскодера ---

DEFAULT_TRANSCODE_PROFILES = [
    ("move_only", "profile_move_only", "move", [], [], 1, 10, "", "none", "profile_move_only_desc", []),
    ("remux", "profile_remux", "ffmpeg",
     ["-c", "copy", "-movflags", "+faststart"], [], 1, 20, "", "none", "profile_remux_desc", []),
    ("amf_hevc", "profile_amf_hevc", "ffmpeg",
     ["-c:v", "hevc_amf", "-quality", "speed", "-rc", "cqp", "-qp_p", "22", "-qp_i", "22",
      "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 30, ".mp4", "amf", "profile_amf_hevc_desc", []),
    ("amf_h264", "profile_amf_h264", "ffmpeg",
     ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_p", "20", "-qp_i", "20",
      "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 35, ".mp4", "amf", "profile_amf_h264_desc", []),
    ("nvenc_hevc", "profile_nvenc_hevc", "ffmpeg",
     ["-c:v", "hevc_nvenc", "-preset", "p4", "-cq", "23", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 40, ".mp4", "nvenc", "profile_nvenc_hevc_desc", []),
    ("nvenc_h264", "profile_nvenc_h264", "ffmpeg",
     ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 45, ".mp4", "nvenc", "profile_nvenc_h264_desc", []),
    ("vaapi_hevc", "profile_vaapi_hevc", "ffmpeg",
     ["-c:v", "hevc_vaapi", "-qp", "24", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 50, ".mp4", "vaapi", "profile_vaapi_hevc_desc",
     ["-vf", "format=nv12,hwupload"]),
    ("vaapi_h264", "profile_vaapi_h264", "ffmpeg",
     ["-c:v", "h264_vaapi", "-qp", "22", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 55, ".mp4", "vaapi", "profile_vaapi_h264_desc",
     ["-vf", "format=nv12,hwupload"]),
    ("cpu_x264", "profile_cpu_x264", "ffmpeg",
     ["-c:v", "libx264", "-preset", "fast", "-crf", "21", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 60, ".mp4", "none", "profile_cpu_x264_desc", []),
    ("cpu_x265", "profile_cpu_x265", "ffmpeg",
     ["-c:v", "libx265", "-preset", "fast", "-crf", "23", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 65, ".mp4", "none", "profile_cpu_x265_desc", []),
    ("qsv_hevc", "profile_qsv_hevc", "ffmpeg",
     ["-c:v", "hevc_qsv", "-preset", "medium", "-global_quality", "23", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 46, ".mp4", "qsv", "profile_qsv_hevc_desc", []),
    ("qsv_h264", "profile_qsv_h264", "ffmpeg",
     ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "21", "-movflags", "+faststart"],
     ["-c:a", "aac", "-b:a", "320k"], 1, 48, ".mp4", "qsv", "profile_qsv_h264_desc", []),
]


def ensure_default_transcode_profiles():
    with get_connection() as conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO transcode_profiles
                (profile_key, name, mode, video_args_json, audio_args_json, filter_args_json,
                 is_builtin, sort_order, ext, hwaccel, description)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (k, n, m, json.dumps(v), json.dumps(a), json.dumps(f), b, o, e, h, d)
                for k, n, m, v, a, b, o, e, h, d, f in DEFAULT_TRANSCODE_PROFILES
            ],
        )


def get_transcode_profiles() -> list[dict]:
    ensure_default_transcode_profiles()
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT profile_key, name, mode, video_args_json, audio_args_json, filter_args_json,
                   is_builtin, sort_order, ext, hwaccel, description
            FROM transcode_profiles
            ORDER BY sort_order ASC, rowid ASC
            """
        )
        profiles = []
        for (key, name, mode, v_raw, a_raw, f_raw, is_builtin, order, ext, hwaccel, desc) in cursor.fetchall():
            profiles.append(
                {
                    "key": key,
                    "name": name,
                    "mode": mode,
                    "video_args": json.loads(v_raw) if v_raw else [],
                    "audio_args": json.loads(a_raw) if a_raw else [],
                    "filter_args": json.loads(f_raw) if f_raw else [],
                    "is_builtin": bool(is_builtin),
                    "sort_order": order,
                    "ext": ext or "",
                    "hwaccel": hwaccel or "none",
                    "description": desc or "",
                }
            )
        return profiles


def save_custom_transcode_profile(
    profile_key: str,
    name: str,
    video_args: list[str],
    audio_args: list[str],
    mode: str = "ffmpeg",
    sort_order: int = 200,
    filter_args: list[str] | None = None,
    ext: str = ".mp4",
    hwaccel: str = "none",
    description: str = "",
) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT is_builtin FROM transcode_profiles WHERE profile_key = ?", (profile_key,))
        row = cursor.fetchone()
        if row and row[0] == 1:
            raise PermissionError("Стандартные профили нельзя изменять.")

        cursor.execute(
            """
            INSERT INTO transcode_profiles
            (profile_key, name, mode, video_args_json, audio_args_json, filter_args_json,
             is_builtin, sort_order, ext, hwaccel, description)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
            ON CONFLICT(profile_key) DO UPDATE SET
                name = excluded.name,
                mode = excluded.mode,
                video_args_json = excluded.video_args_json,
                audio_args_json = excluded.audio_args_json,
                filter_args_json = excluded.filter_args_json,
                sort_order = excluded.sort_order,
                ext = excluded.ext,
                hwaccel = excluded.hwaccel,
                description = excluded.description
            """,
            (
                profile_key,
                name,
                mode,
                json.dumps(video_args, ensure_ascii=False),
                json.dumps(audio_args, ensure_ascii=False),
                json.dumps(filter_args or [], ensure_ascii=False),
                sort_order,
                ext or ".mp4",
                hwaccel or "none",
                description or "",
            ),
        )


def delete_custom_transcode_profile(profile_key: str) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM transcode_profiles WHERE profile_key = ? AND is_builtin = 0",
            (profile_key,),
        )