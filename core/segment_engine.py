"""Единый движок временных сегментов и генерации FFmpeg-команд.

Используется как автономно (ShortsCutterDialog), так и внутри Transcoder 2.0:
- единая модель Segment (совместима с таблицей episode_markers и JSON от OBS-плагина);
- парсинг таймстампов (текст, JSON/JSONL, записи БД), валидация и инверсия отрезков;
- генерация аргументов FFmpeg для Trim, Cut+Concat, Split, Concat demuxer, Audio, Chapters.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field

from core.config import _
from core.transcoder import (
    TranscodeTask,
    _strip_rate_control,
    get_profile_by_key,
    get_profile_output_ext,
    get_vaapi_device,
)

__all__ = [
    "Segment",
    "BuiltCommand",
    "parse_timestamp",
    "format_timestamp",
    "sanitize_filename",
    "segments_from_db_markers",
    "segment_to_db_kwargs",
    "parse_timestamps_text",
    "load_obs_markers_json",
    "load_segments_from_file",
    "validate_segments",
    "invert_segments",
    "build_trim_command",
    "build_cut_concat_command",
    "build_split_tasks",
    "build_concat_files_command",
    "build_audio_command",
    "build_chapters_command",
]

# Минимальная допустимая длина отрезка (сек)
MIN_SEGMENT_DURATION = 0.05

_TS_TOKEN = r"(?:\d{1,2}:)?\d{1,2}:\d{1,2}(?:[.,]\d+)?"
_RANGE_RE = re.compile(
    rf"^\s*(?P<start>{_TS_TOKEN})\s*(?:-|–|—|\.\.|->)\s*(?P<end>{_TS_TOKEN})(?:\s+(?P<label>.+))?$"
)
_SINGLE_RE = re.compile(
    rf"^\s*(?P<start>{_TS_TOKEN})(?:\s+(?P<label>.+))?$"
)
_INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


# ------------------------------------------------------------------ модели

@dataclass
class Segment:
    """Единая модель временного отрезка / маркера."""
    start: float
    end: float
    label: str = ""
    marker_type: str = "chapter"   # chapter | short | cut | note
    screenshot_path: str = ""
    source: str = "manual"         # manual | obs | file | auto
    marker_id: int | None = None

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def is_valid(self) -> bool:
        return self.start >= 0.0 and self.end > self.start + 1e-6

    def start_hms(self, with_ms: bool = True) -> str:
        return format_timestamp(self.start, with_ms=with_ms)

    def end_hms(self, with_ms: bool = True) -> str:
        return format_timestamp(self.end, with_ms=with_ms)

    def duration_hms(self, with_ms: bool = True) -> str:
        return format_timestamp(self.duration, with_ms=with_ms)


@dataclass
class BuiltCommand:
    """Собранная команда FFmpeg (аргументы без бинарника) + метаданные для очереди."""
    args: list[str]
    expected_duration: float = 0.0
    temp_files: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ время и имена

def parse_timestamp(value: str | int | float) -> float:
    """Парсит секунды из числа или строки формата SS, MM:SS, HH:MM:SS(.ms)."""
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = (value or "").strip().replace(",", ".")
    if not text:
        raise ValueError("Empty timestamp")
    parts = text.split(":")
    if len(parts) == 1:
        sec = float(parts[0])
    elif len(parts) == 2:
        sec = int(parts[0]) * 60 + float(parts[1])
    elif len(parts) == 3:
        sec = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    else:
        raise ValueError(f"Invalid timestamp: {value}")
    if sec < 0:
        raise ValueError(f"Negative timestamp: {value}")
    return sec


def format_timestamp(seconds: float, with_ms: bool = False) -> str:
    """Форматирует секунды в HH:MM:SS или HH:MM:SS.mmm."""
    seconds = max(0.0, float(seconds))
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    h, rest = divmod(total_s, 3600)
    m, s = divmod(rest, 60)
    if with_ms:
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{h:02d}:{m:02d}:{s:02d}"


def sanitize_filename(name: str, fallback: str = "clip") -> str:
    cleaned = _INVALID_FS_CHARS.sub("_", (name or "").strip()).strip(". ")
    return cleaned[:80] if cleaned else fallback


# ------------------------------------------------------------------ импорт / экспорт маркеров

def segments_from_db_markers(
    markers: list[dict],
    default_duration: float = 60.0,
    media_duration: float | None = None,
) -> list[Segment]:
    """Преобразует строки из core.db.episodes_repo.get_episode_markers() в Segment."""
    result: list[Segment] = []
    for row in markers:
        start = float(row.get("start_sec") or 0.0)
        raw_end = row.get("end_sec")
        if raw_end is not None:
            end = float(raw_end)
        else:
            end = start + max(MIN_SEGMENT_DURATION, default_duration)
        if media_duration and media_duration > 0:
            end = min(end, media_duration)
        result.append(
            Segment(
                start=start,
                end=end,
                label=row.get("label") or "",
                marker_type=row.get("marker_type") or "chapter",
                screenshot_path=row.get("screenshot_path") or "",
                source=row.get("source") or "manual",
                marker_id=row.get("id"),
            )
        )
    return result


def segment_to_db_kwargs(seg: Segment) -> dict:
    """Готовит kwargs для core.db.episodes_repo.add_episode_marker(episode_id, **kwargs)."""
    return {
        "start_sec": seg.start,
        "end_sec": seg.end if seg.end > seg.start else None,
        "label": seg.label,
        "marker_type": seg.marker_type,
        "screenshot_path": seg.screenshot_path,
        "source": seg.source,
    }


def parse_timestamps_text(
    text: str,
    default_duration: float = 60.0,
    media_duration: float | None = None,
    marker_type: str = "short",
) -> list[Segment]:
    """Парсит текстовый список таймкодов.

    Поддерживаемые форматы строк:
    - '00:12:30 - 00:13:15 Босс-файт'
    - '12:30 Крутой момент' (длительность = default_duration)
    """
    segments: list[Segment] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m_range = _RANGE_RE.match(line)
        if m_range:
            start = parse_timestamp(m_range.group("start"))
            end = parse_timestamp(m_range.group("end"))
            label = (m_range.group("label") or "").strip(" -–—")
        else:
            m_single = _SINGLE_RE.match(line)
            if not m_single:
                continue
            start = parse_timestamp(m_single.group("start"))
            end = start + max(MIN_SEGMENT_DURATION, default_duration)
            label = (m_single.group("label") or "").strip(" -–—")

        if media_duration and media_duration > 0:
            end = min(end, media_duration)
        segments.append(
            Segment(start=start, end=end, label=label, marker_type=marker_type, source="file")
        )
    return segments


def _parse_obs_entry(
    entry: dict,
    default_duration: float,
    media_duration: float | None,
) -> Segment | None:
    raw_start = (
        entry.get("start_sec")
        if entry.get("start_sec") is not None
        else entry.get("start", entry.get("time", entry.get("timestamp")))
    )
    if raw_start is None:
        return None
    try:
        start = parse_timestamp(raw_start)
    except ValueError:
        return None

    raw_end = entry.get("end_sec", entry.get("end"))
    raw_dur = entry.get("duration")
    if raw_end is not None:
        end = parse_timestamp(raw_end)
    elif raw_dur is not None:
        end = start + parse_timestamp(raw_dur)
    else:
        end = start + max(MIN_SEGMENT_DURATION, default_duration)

    if media_duration and media_duration > 0:
        end = min(end, media_duration)

    return Segment(
        start=start,
        end=end,
        label=str(entry.get("label") or entry.get("title") or entry.get("name") or "").strip(),
        marker_type=str(entry.get("marker_type") or entry.get("type") or "short"),
        screenshot_path=str(entry.get("screenshot_path") or entry.get("screenshot") or ""),
        source="obs",
    )


def load_obs_markers_json(
    path: str,
    default_duration: float = 60.0,
    media_duration: float | None = None,
) -> list[Segment]:
    """Читает маркеры из JSON-массива, JSON-объекта ({markers: [...]}) или JSONL (построчный JSON).

    Поддержка JSONL заложена специально под будущий OBS-плагин (дописывание строки по хоткею).
    """
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return []

    entries: list[dict] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            entries = [e for e in parsed if isinstance(e, dict)]
        elif isinstance(parsed, dict):
            nested = parsed.get("markers") or parsed.get("events") or parsed.get("timestamps")
            if isinstance(nested, list):
                entries = [e for e in nested if isinstance(e, dict)]
            else:
                entries = [parsed]
    except json.JSONDecodeError:
        # Фолбэк на JSONL (одна JSON-запись на строку)
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    entries.append(obj)
            except json.JSONDecodeError:
                continue

    segments: list[Segment] = []
    for entry in entries:
        seg = _parse_obs_entry(entry, default_duration, media_duration)
        if seg is not None:
            segments.append(seg)
    return segments


def load_segments_from_file(
    path: str,
    default_duration: float = 60.0,
    media_duration: float | None = None,
) -> list[Segment]:
    """Автоматически выбирает парсер по расширению файла (.json/.jsonl или текст)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".json", ".jsonl"):
        return load_obs_markers_json(path, default_duration, media_duration)
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return parse_timestamps_text(f.read(), default_duration, media_duration)


# ------------------------------------------------------------------ валидация и математика

def validate_segments(
    segments: list[Segment],
    media_duration: float | None = None,
    allow_overlap: bool = True,
) -> list[str]:
    """Возвращает список локализованных ошибок валидации (пустой список = всё ок)."""
    errors: list[str] = []
    if not segments:
        return [_("err_seg_empty")]

    for idx, seg in enumerate(segments, start=1):
        if seg.start < 0 or seg.end <= seg.start:
            errors.append(
                _("err_seg_invalid_bounds").format(
                    idx=idx, start=seg.start_hms(False), end=seg.end_hms(False)
                )
            )
            continue
        if seg.duration < MIN_SEGMENT_DURATION:
            errors.append(_("err_seg_too_short").format(idx=idx))
        if media_duration and media_duration > 0:
            if seg.start >= media_duration:
                errors.append(
                    _("err_seg_out_of_range").format(
                        idx=idx, limit=format_timestamp(media_duration, False)
                    )
                )
            elif seg.end > media_duration + 0.5:
                errors.append(
                    _("err_seg_exceeds_duration").format(
                        idx=idx, limit=format_timestamp(media_duration, False)
                    )
                )

    if not allow_overlap and len(segments) > 1:
        ordered = sorted(enumerate(segments, start=1), key=lambda pair: pair[1].start)
        for (i1, s1), (i2, s2) in zip(ordered, ordered[1:]):
            if s2.start < s1.end - 1e-3:
                errors.append(_("err_seg_overlap").format(a=i1, b=i2))

    return errors


def invert_segments(cut_segments: list[Segment], media_duration: float) -> list[Segment]:
    """Преобразует список вырезаемых кусков в список оставляемых сегментов."""
    if media_duration <= 0:
        return []
    valid = [
        Segment(start=max(0.0, s.start), end=min(media_duration, s.end))
        for s in cut_segments
        if s.end > s.start
    ]
    if not valid:
        return [Segment(start=0.0, end=media_duration)]

    valid.sort(key=lambda s: s.start)
    # Сливаем пересекающиеся вырезаемые интервалы
    merged: list[Segment] = [valid[0]]
    for seg in valid[1:]:
        if seg.start <= merged[-1].end:
            merged[-1].end = max(merged[-1].end, seg.end)
        else:
            merged.append(seg)

    keep: list[Segment] = []
    cursor = 0.0
    for cut in merged:
        if cut.start - cursor >= MIN_SEGMENT_DURATION:
            keep.append(Segment(start=cursor, end=cut.start))
        cursor = max(cursor, cut.end)
    if media_duration - cursor >= MIN_SEGMENT_DURATION:
        keep.append(Segment(start=cursor, end=media_duration))
    return keep


# ------------------------------------------------------------------ вспомогательные сборки профиля

def _resolve_encode_profile(profile_key: str) -> dict:
    """Гарантирует профиль с перекодированием (если передан remux/move — фолбэк на cpu_x264)."""
    prof = get_profile_by_key(profile_key)
    v_args = prof.get("video_args") or []
    is_copy = prof.get("mode") == "move" or (
        "-c" in v_args and "copy" in v_args
    ) or (
        "-c:v" in v_args and "copy" in v_args
    )
    if is_copy:
        return get_profile_by_key("cpu_x264")
    return prof


def _prepare_profile_args(
    profile: dict,
    bitrate_mbps: int | None = None,
    target_fps: int | None = None,
    include_filters: bool = True,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Возвращает (input_args, video_args, filter_args, audio_args) для профиля."""
    video_args = list(profile.get("video_args") or [])
    filter_args = list(profile.get("filter_args") or []) if include_filters else []
    audio_args = list(profile.get("audio_args") or [])

    if bitrate_mbps:
        video_args = _strip_rate_control(video_args)
        rate = f"{bitrate_mbps}M"
        video_args += ["-b:v", rate, "-maxrate", rate, "-bufsize", f"{bitrate_mbps * 2}M"]

    if target_fps and target_fps > 0:
        # Убираем существующий -r, если был
        cleaned: list[str] = []
        i = 0
        while i < len(video_args):
            if video_args[i] == "-r":
                i += 2
                continue
            cleaned.append(video_args[i])
            i += 1
        video_args = cleaned + ["-r", str(int(target_fps))]

    input_args: list[str] = []
    if profile.get("hwaccel") == "vaapi" and "-vaapi_device" not in video_args:
        device = get_vaapi_device()
        if device:
            input_args = ["-vaapi_device", device]

    return input_args, video_args, filter_args, audio_args


# ------------------------------------------------------------------ генераторы FFmpeg

def build_trim_command(
    input_path: str,
    output_path: str,
    start: float,
    end: float,
    precise: bool = False,
    profile_key: str = "remux",
    target_fps: int | None = None,
    bitrate_mbps: int | None = None,
) -> BuiltCommand:
    """Обрезка «до» и «после»: быстрая (-c copy) или покадровая с перекодированием."""
    seg = Segment(start=max(0.0, start), end=max(0.0, end))
    dur = seg.duration
    start_s = seg.start_hms(with_ms=True)
    dur_s = seg.duration_hms(with_ms=True)

    need_encode = precise or bool(target_fps) or bool(bitrate_mbps)
    if not need_encode:
        args = [
            "-y",
            "-ss", start_s,
            "-i", input_path,
            "-t", dur_s,
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            output_path,
        ]
        return BuiltCommand(args=args, expected_duration=dur)

    profile = _resolve_encode_profile(profile_key)
    in_args, v_args, f_args, a_args = _prepare_profile_args(
        profile, bitrate_mbps=bitrate_mbps, target_fps=target_fps
    )
    args = [
        "-y",
        *in_args,
        "-ss", start_s,
        "-i", input_path,
        "-t", dur_s,
        *v_args,
        *f_args,
        *a_args,
        output_path,
    ]
    return BuiltCommand(args=args, expected_duration=dur)


def build_cut_concat_command(
    input_path: str,
    output_path: str,
    keep_segments: list[Segment],
    profile_key: str = "cpu_x264",
    target_fps: int | None = None,
    bitrate_mbps: int | None = None,
    has_audio: bool = True,
) -> BuiltCommand:
    """Фрагментарное вырезание и склейка оставляемых сегментов через filter_complex."""
    valid = [s for s in keep_segments if s.is_valid]
    if not valid:
        raise ValueError("No valid segments to keep")

    # Если остался ровно один отрезок — достаточно обычного точного trim
    if len(valid) == 1:
        return build_trim_command(
            input_path=input_path,
            output_path=output_path,
            start=valid[0].start,
            end=valid[0].end,
            precise=True,
            profile_key=profile_key,
            target_fps=target_fps,
            bitrate_mbps=bitrate_mbps,
        )

    profile = _resolve_encode_profile(profile_key)
    in_args, v_args, _f_args, a_args = _prepare_profile_args(
        profile, bitrate_mbps=bitrate_mbps, target_fps=target_fps, include_filters=False
    )

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for idx, seg in enumerate(valid):
        filter_parts.append(
            f"[0:v]trim=start={seg.start:.3f}:end={seg.end:.3f},setpts=PTS-STARTPTS[v{idx}]"
        )
        if has_audio:
            filter_parts.append(
                f"[0:a]atrim=start={seg.start:.3f}:end={seg.end:.3f},asetpts=PTS-STARTPTS[a{idx}]"
            )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        else:
            concat_inputs.append(f"[v{idx}]")

    n = len(valid)
    v_label = "[vout_pre]" if profile.get("hwaccel") == "vaapi" else "[vout]"
    if has_audio:
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=1{v_label}[aout]")
    else:
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0{v_label}")

    # Для VAAPI загрузка на GPU должна быть внутри того же filter_complex (вместо -vf)
    if profile.get("hwaccel") == "vaapi":
        filter_parts.append("[vout_pre]format=nv12,hwupload[vout]")

    filter_complex = ";".join(filter_parts)
    args = [
        "-y",
        *in_args,
        "-i", input_path,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
    ]
    if has_audio:
        args += ["-map", "[aout]"]
    args += [*v_args, *(a_args if has_audio else ["-an"]), output_path]

    total_dur = sum(s.duration for s in valid)
    return BuiltCommand(args=args, expected_duration=total_dur)


def build_split_tasks(
    input_path: str,
    segments: list[Segment],
    is_shorts: bool = True,
    output_dir: str = "",
    precise: bool = False,
    profile_key: str = "remux",
    target_fps: int | None = None,
    bitrate_mbps: int | None = None,
) -> list[TranscodeTask]:
    """Создаёт список TranscodeTask для нарезки файла на сегменты.

    is_shorts=True  -> сохранение в <папка_эпизода>/shorts/
    is_shorts=False -> сохранение в output_dir или рядом с исходным файлом
    """
    src_dir = os.path.dirname(os.path.abspath(input_path))
    base_name, src_ext = os.path.splitext(os.path.basename(input_path))

    if is_shorts:
        target_dir = os.path.join(src_dir, "shorts")
    else:
        target_dir = output_dir.strip() or src_dir

    need_encode = precise or bool(target_fps) or bool(bitrate_mbps)
    if need_encode:
        eff_profile = _resolve_encode_profile(profile_key)
        out_ext = get_profile_output_ext(eff_profile["key"], input_path, fallback=".mp4")
    else:
        eff_profile = get_profile_by_key("remux")
        out_ext = src_ext or ".mp4"

    tasks: list[TranscodeTask] = []
    for idx, seg in enumerate(segments, start=1):
        if not seg.is_valid:
            continue
        suffix = sanitize_filename(seg.label, fallback=f"Cut {idx}") if seg.label else f"Cut {idx}"
        out_name = f"{base_name} - {suffix}{out_ext}"
        out_path = os.path.join(target_dir, out_name)

        built = build_trim_command(
            input_path=input_path,
            output_path=out_path,
            start=seg.start,
            end=seg.end,
            precise=precise,
            profile_key=eff_profile["key"],
            target_fps=target_fps,
            bitrate_mbps=bitrate_mbps,
        )
        tasks.append(
            TranscodeTask(
                title=out_name,
                input_path=input_path,
                output_path=out_path,
                profile_key=eff_profile["key"],
                bitrate_mbps=bitrate_mbps,
                target_fps=target_fps,
                raw_args=built.args,
                expected_duration=built.expected_duration,
                temp_files=built.temp_files,
                meta={"operation": "shorts_split" if is_shorts else "split", "segment_index": idx},
            )
        )
    return tasks


def build_concat_files_command(
    input_paths: list[str],
    output_path: str,
    total_duration: float = 0.0,
) -> BuiltCommand:
    """Склейка нескольких однородных файлов через concat demuxer без перекодирования."""
    if len(input_paths) < 2:
        raise ValueError("Need at least 2 files to concatenate")

    lines: list[str] = []
    for path in input_paths:
        abs_path = os.path.abspath(path).replace("\\", "/")
        escaped = abs_path.replace("'", "'\\''")
        lines.append(f"file '{escaped}'")

    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix="_concat.txt", encoding="utf-8", delete=False
    )
    try:
        tmp.write("\n".join(lines) + "\n")
    finally:
        tmp.close()

    args = [
        "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", tmp.name,
        "-c", "copy",
        "-movflags", "+faststart",
        output_path,
    ]
    return BuiltCommand(args=args, expected_duration=total_duration, temp_files=[tmp.name])


def build_audio_command(
    video_path: str,
    audio_path: str,
    output_path: str,
    mode: str = "replace",
    orig_volume: float = 1.0,
    extra_volume: float = 1.0,
    duration: float = 0.0,
) -> BuiltCommand:
    """Замена или наложение звуковой дорожки без перекодирования видео.

    mode:
      - 'replace': полная замена аудио на audio_path
      - 'mix': наложение audio_path поверх оригинального звука (amix)
    """
    if mode == "mix":
        v0 = max(0.0, float(orig_volume))
        v1 = max(0.0, float(extra_volume))
        fc = (
            f"[0:a]volume={v0:.2f}[a0];"
            f"[1:a]volume={v1:.2f}[a1];"
            f"[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
        args = [
            "-y",
            "-i", video_path,
            "-i", audio_path,
            "-filter_complex", fc,
            "-map", "0:v:0",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "320k",
            "-movflags", "+faststart",
            output_path,
        ]
    else:
        args = [
            "-y",
            "-i", video_path,
            "-i", audio_path,
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "320k",
            "-shortest",
            "-movflags", "+faststart",
            output_path,
        ]
    return BuiltCommand(args=args, expected_duration=duration)


def _escape_ffmeta(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace(";", "\\;")
        .replace("#", "\\#")
        .replace("\n", "\\\n")
    )


def build_chapters_command(
    input_path: str,
    output_path: str,
    segments: list[Segment],
    duration: float = 0.0,
) -> BuiltCommand:
    """Внедряет главы (chapters) в контейнер через FFMETADATA1 без перекодирования."""
    ordered = sorted((s for s in segments if s.is_valid), key=lambda s: s.start)
    if not ordered:
        raise ValueError("No valid chapters")

    lines = [";FFMETADATA1"]
    for idx, seg in enumerate(ordered, start=1):
        start_ms = int(round(seg.start * 1000))
        end_ms = int(round(seg.end * 1000))
        title = _escape_ffmeta(seg.label or f"Chapter {idx}")
        lines.extend([
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={start_ms}",
            f"END={end_ms}",
            f"title={title}",
        ])

    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix="_chapters.ffmeta", encoding="utf-8", delete=False
    )
    try:
        tmp.write("\n".join(lines) + "\n")
    finally:
        tmp.close()

    args = [
        "-y",
        "-i", input_path,
        "-i", tmp.name,
        "-map", "0",
        "-map_metadata", "1",
        "-c", "copy",
        "-movflags", "+faststart",
        output_path,
    ]
    return BuiltCommand(args=args, expected_duration=duration, temp_files=[tmp.name])