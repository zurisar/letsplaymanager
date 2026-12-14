"""Движок субтитров для Transcoder 2.0 (Issue #32).

Поддерживает два режима:
1. Полное перекодирование видео с вшиванием .srt / .ass файла.
2. Быстрый кусочный хардсаб (smart-render): перекодируются только фрагменты
   вокруг вставок по границам ключевых кадров (I-frames), остальное видео
   копируется без потерь и собирается через concat demuxer.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field

from core.config import _
from core.ffmpeg_process import MediaInfo, get_tool_path, subprocess_flags
from core.segment_engine import BuiltCommand, _prepare_profile_args, _resolve_encode_profile, format_timestamp

__all__ = [
    "SubtitleStyle",
    "SubtitleEntry",
    "SmartChunk",
    "escape_ffmpeg_filter_path",
    "hex_to_ass_color",
    "build_ass_content",
    "build_burn_subtitles_command",
    "probe_keyframes_near",
    "plan_smart_segments",
    "build_smart_subtitles_pipeline",
]

_ALIGNMENT_MAP = {
    "bottom": 2,
    "middle": 5,
    "top": 8,
}

# Запас поиска ключевых кадров вокруг каждого отрезка субтитров (сек)
_KEYFRAME_SEARCH_MARGIN = 15.0
_MIN_CHUNK_DURATION = 0.05


@dataclass
class SubtitleStyle:
    font_name: str = "Arial"
    font_size: int = 48
    color_hex: str = "#FFFFFF"
    alignment: str = "bottom"  # bottom | middle | top
    outline: int = 3
    shadow: int = 1


@dataclass
class SubtitleEntry:
    start: float
    duration: float
    text: str

    @property
    def end(self) -> float:
        return self.start + max(0.0, self.duration)

    @property
    def is_valid(self) -> bool:
        return self.start >= 0.0 and self.duration >= 0.1 and bool((self.text or "").strip())


@dataclass
class SmartChunk:
    start: float
    end: float
    needs_encode: bool
    entries: list[SubtitleEntry] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


# ------------------------------------------------------------------ утилиты ASS и экранирования

def escape_ffmpeg_filter_path(path: str) -> str:
    """Экранирует путь к файлу для фильтров FFmpeg subtitles= / ass= (Windows + Linux)."""
    normalized = os.path.abspath(path).replace("\\", "/")
    # В filtergraph двоеточие (C:/) и спецсимволы должны быть экранированы
    escaped = (
        normalized
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )
    return escaped


def hex_to_ass_color(color_hex: str, alpha: int = 0) -> str:
    """Конвертирует #RRGGBB в ASS-формат &HAABBGGRR."""
    raw = (color_hex or "#FFFFFF").strip().lstrip("#")
    if len(raw) != 6:
        raw = "FFFFFF"
    r, g, b = raw[0:2], raw[2:4], raw[4:6]
    return f"&H{alpha:02X}{b.upper()}{g.upper()}{r.upper()}"


def _format_ass_time(seconds: float) -> str:
    """Форматирует секунды в H:MM:SS.cc (сотые доли секунды для ASS)."""
    seconds = max(0.0, float(seconds))
    total_cs = int(round(seconds * 100))
    cs = total_cs % 100
    total_s = total_cs // 100
    h, rest = divmod(total_s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace("\r\n", "\\N").replace("\n", "\\N")


def build_ass_content(
    entries: list[SubtitleEntry],
    style: SubtitleStyle,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
    time_offset: float = 0.0,
) -> str:
    """Генерирует текст .ass файла. time_offset сдвигает таймкоды для вырезанного куска."""
    res_x = play_res_x if play_res_x > 0 else 1920
    res_y = play_res_y if play_res_y > 0 else 1080
    align = _ALIGNMENT_MAP.get(style.alignment, 2)
    primary_color = hex_to_ass_color(style.color_hex, alpha=0)
    outline_color = "&H00000000"
    back_color = "&H80000000"
    margin_v = max(24, int(res_y * 0.05))

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {res_x}",
        f"PlayResY: {res_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{style.font_name},{int(style.font_size)},{primary_color},&H000000FF,"
        f"{outline_color},{back_color},0,0,0,0,100,100,0,0,1,{style.outline},{style.shadow},"
        f"{align},30,30,{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    for entry in entries:
        if not entry.is_valid:
            continue
        local_start = max(0.0, entry.start - time_offset)
        local_end = max(local_start + 0.1, entry.end - time_offset)
        text = _escape_ass_text(entry.text.strip())
        lines.append(
            f"Dialogue: 0,{_format_ass_time(local_start)},{_format_ass_time(local_end)},"
            f"Default,,0,0,0,,{text}"
        )

    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ Режим 1: Полное вшивание .srt/.ass

def build_burn_subtitles_command(
    input_path: str,
    subs_path: str,
    output_path: str,
    profile_key: str = "cpu_x264",
    bitrate_mbps: int | None = None,
    target_fps: int | None = None,
    duration: float = 0.0,
) -> BuiltCommand:
    """Полное перекодирование видео с вшиванием .srt или .ass субтитров."""
    profile = _resolve_encode_profile(profile_key)
    in_args, v_args, f_args, a_args = _prepare_profile_args(
        profile, bitrate_mbps=bitrate_mbps, target_fps=target_fps, include_filters=True
    )

    ext = os.path.splitext(subs_path)[1].lower()
    escaped_subs = escape_ffmpeg_filter_path(subs_path)
    sub_filter = f"ass='{escaped_subs}'" if ext in (".ass", ".ssa") else f"subtitles='{escaped_subs}'"

    # Встраиваем фильтр субтитров перед существующими -vf (особенно важно для VAAPI hwupload)
    merged_f_args: list[str] = []
    injected = False
    i = 0
    while i < len(f_args):
        if f_args[i] in ("-vf", "-filter:v") and i + 1 < len(f_args):
            merged_f_args.extend([f_args[i], f"{sub_filter},{f_args[i + 1]}"])
            injected = True
            i += 2
            continue
        merged_f_args.append(f_args[i])
        i += 1
    if not injected:
        merged_f_args = ["-vf", sub_filter, *merged_f_args]

    args = [
        "-y",
        *in_args,
        "-i", input_path,
        *v_args,
        *merged_f_args,
        *a_args,
        output_path,
    ]
    return BuiltCommand(args=args, expected_duration=duration)


# ------------------------------------------------------------------ Режим 2: Кусочный хардсаб (Smart-render)

def probe_keyframes_near(
    input_path: str,
    windows: list[tuple[float, float]],
    timeout: int = 45,
) -> list[float]:
    """Ищет таймкоды ключевых кадров (I-frames) только в заданных временных окнах."""
    if not windows or not os.path.exists(input_path):
        return []

    # Сливаем пересекающиеся окна поиска
    ordered = sorted((max(0.0, s), max(0.0, e)) for s, e in windows if e > s)
    merged: list[tuple[float, float]] = [ordered[0]]
    for s, e in ordered[1:]:
        if s <= merged[-1][1] + 1.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    intervals_arg = ",".join(f"{s:.3f}%{e:.3f}" for s, e in merged)
    cmd = [
        get_tool_path("ffprobe"),
        "-v", "error",
        "-select_streams", "v:0",
        "-skip_frame", "nokey",
        "-read_intervals", intervals_arg,
        "-show_entries", "frame=pts_time,pkt_pts_time",
        "-of", "csv=p=0",
        input_path,
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return []

    keyframes: set[float] = set()
    for raw_line in res.stdout.decode("utf-8", "ignore").splitlines():
        for token in raw_line.strip().split(","):
            token = token.strip()
            if not token or token == "N/A":
                continue
            try:
                val = float(token)
                if val >= 0.0:
                    keyframes.add(val)
                    break
            except ValueError:
                continue
    return sorted(keyframes)


def plan_smart_segments(
    entries: list[SubtitleEntry],
    keyframes: list[float],
    media_duration: float,
) -> list[SmartChunk]:
    """Разбивает видео на нетронутые (-c copy) и перекодируемые (с хардсабом) куски по I-frames."""
    valid = sorted((e for e in entries if e.is_valid), key=lambda e: e.start)
    if not valid or media_duration <= 0:
        return []

    kfs = sorted({0.0, *keyframes, media_duration})

    def _prev_kf(t: float) -> float:
        prev = 0.0
        for kf in kfs:
            if kf <= t + 1e-3:
                prev = kf
            else:
                break
        return prev

    def _next_kf(t: float) -> float:
        for kf in kfs:
            if kf >= t - 1e-3:
                return kf
        return media_duration

    # 1. Расширяем каждый субтитр до ближайших ключевых кадров
    raw_encode_zones: list[tuple[float, float, list[SubtitleEntry]]] = []
    for entry in valid:
        s = _prev_kf(min(entry.start, media_duration))
        e = _next_kf(min(entry.end, media_duration))
        if e <= s:
            e = min(media_duration, s + max(1.0, entry.duration))
        raw_encode_zones.append((s, e, [entry]))

    # 2. Сливаем пересекающиеся или вплотную прилегающие зоны перекодирования
    merged_zones: list[tuple[float, float, list[SubtitleEntry]]] = [raw_encode_zones[0]]
    for s, e, ents in raw_encode_zones[1:]:
        prev_s, prev_e, prev_ents = merged_zones[-1]
        if s <= prev_e + _MIN_CHUNK_DURATION:
            merged_zones[-1] = (prev_s, max(prev_e, e), prev_ents + ents)
        else:
            merged_zones.append((s, e, ents))

    # 3. Строим полную последовательность кусков от 0 до media_duration
    chunks: list[SmartChunk] = []
    cursor = 0.0
    for s, e, ents in merged_zones:
        if s - cursor >= _MIN_CHUNK_DURATION:
            chunks.append(SmartChunk(start=cursor, end=s, needs_encode=False))
        chunks.append(SmartChunk(start=s, end=e, needs_encode=True, entries=ents))
        cursor = e
    if media_duration - cursor >= _MIN_CHUNK_DURATION:
        chunks.append(SmartChunk(start=cursor, end=media_duration, needs_encode=False))

    return chunks


def _extract_video_stream_params(info: MediaInfo | None) -> tuple[list[str], str]:
    """Подбирает совместимый кодер и pix_fmt строго под кодек исходного видео."""
    vcodec = (info.vcodec if info else "").lower()
    pix_fmt = "yuv420p"

    if info and info.raw:
        for st in info.raw.get("streams") or []:
            if st.get("codec_type") == "video" and (st.get("disposition") or {}).get("attached_pic") != 1:
                if st.get("pix_fmt"):
                    pix_fmt = st["pix_fmt"]
                break

    if vcodec in ("h264", "avc", "avc1"):
        v_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
    elif vcodec in ("hevc", "h265", "hev1", "hvc1"):
        v_args = ["-c:v", "libx265", "-preset", "veryfast", "-crf", "20"]
    elif vcodec == "vp9":
        v_args = ["-c:v", "libvpx-vp9", "-crf", "24", "-b:v", "0"]
    elif vcodec == "av1":
        v_args = ["-c:v", "libsvtav1", "-crf", "26", "-preset", "8"]
    else:
        v_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]

    return v_args, pix_fmt


def build_smart_subtitles_pipeline(
    input_path: str,
    output_path: str,
    entries: list[SubtitleEntry],
    style: SubtitleStyle,
    info: MediaInfo | None,
) -> tuple[list[BuiltCommand], list[str]]:
    """Строит многошаговый пайплайн: нарезка кусков -> хардсаб нужных кусков -> concat.

    Возвращает (steps, temp_dirs).
    """
    duration = info.duration if info and info.duration > 0 else 0.0
    if duration <= 0:
        raise ValueError(_("err_invalid_input"))

    valid_entries = [e for e in entries if e.is_valid]
    if not valid_entries:
        raise ValueError(_("err_subs_empty"))

    windows = [
        (max(0.0, e.start - _KEYFRAME_SEARCH_MARGIN), min(duration, e.end + _KEYFRAME_SEARCH_MARGIN))
        for e in valid_entries
    ]
    keyframes = probe_keyframes_near(input_path, windows)
    chunks = plan_smart_segments(valid_entries, keyframes, duration)
    if not chunks:
        raise ValueError(_("err_subs_empty"))

    temp_dir = tempfile.mkdtemp(prefix="lpm_smart_subs_")
    src_ext = os.path.splitext(input_path)[1].lower() or ".mp4"
    v_args, pix_fmt = _extract_video_stream_params(info)
    res_x = info.width if info and info.width > 0 else 1920
    res_y = info.height if info and info.height > 0 else 1080
    has_audio = info.has_audio if info else True

    steps: list[BuiltCommand] = []
    chunk_paths: list[str] = []

    for idx, chunk in enumerate(chunks):
        chunk_path = os.path.join(temp_dir, f"chunk_{idx:03d}{src_ext}")
        chunk_paths.append(chunk_path)
        start_s = format_timestamp(chunk.start, with_ms=True)
        dur_s = format_timestamp(chunk.duration, with_ms=True)

        if not chunk.needs_encode:
            args = [
                "-y",
                "-ss", start_s,
                "-i", input_path,
                "-t", dur_s,
                "-map", "0:v:0",
                *(["-map", "0:a?"] if has_audio else ["-an"]),
                "-c", "copy",
                "-avoid_negative_ts", "make_zero",
                chunk_path,
            ]
            steps.append(BuiltCommand(args=args, expected_duration=chunk.duration))
        else:
            ass_path = os.path.join(temp_dir, f"chunk_{idx:03d}.ass")
            ass_text = build_ass_content(
                entries=chunk.entries,
                style=style,
                play_res_x=res_x,
                play_res_y=res_y,
                time_offset=chunk.start,
            )
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass_text)

            escaped_ass = escape_ffmpeg_filter_path(ass_path)
            args = [
                "-y",
                "-ss", start_s,
                "-i", input_path,
                "-t", dur_s,
                "-map", "0:v:0",
                *(["-map", "0:a?"] if has_audio else ["-an"]),
                "-vf", f"ass='{escaped_ass}'",
                *v_args,
                "-pix_fmt", pix_fmt,
                *(["-c:a", "copy"] if has_audio else []),
                "-avoid_negative_ts", "make_zero",
                chunk_path,
            ]
            steps.append(BuiltCommand(args=args, expected_duration=chunk.duration))

    # Финальный шаг: склейка всех кусков без перекодирования
    concat_list_path = os.path.join(temp_dir, "concat_list.txt")
    with open(concat_list_path, "w", encoding="utf-8") as f:
        for cp in chunk_paths:
            abs_p = os.path.abspath(cp).replace("\\", "/").replace("'", "'\\''")
            f.write(f"file '{abs_p}'\n")

    concat_args = [
        "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", concat_list_path,
        "-c", "copy",
        "-movflags", "+faststart",
        output_path,
    ]
    steps.append(BuiltCommand(args=concat_args, expected_duration=duration))

    return steps, [temp_dir]