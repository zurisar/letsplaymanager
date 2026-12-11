"""Интеграция с OBS-плагином obs_markers.lua.

Отвечает за:
- быстрый поиск артефактов OBS рядом с видео (<stem>.markers.json и ss_<stem>/);
- парсинг JSON/JSONL-файлов маркеров с сохранением различия точка (end_sec=None) / отрезок;
- копирование бэкапа .markers.json и опционально папки скриншотов в папку эпизода;
- единый резолвер маркеров (БД -> файл в папке эпизода -> None для диалога выбора);
- синхронизацию любых правок таймкодов обратно в SQLite;
- форматирование маркеров в YouTube-таймкоды и заглушку проверки расхождений БД/файла.
"""

from __future__ import annotations

import json
import os
import shutil
import re
from dataclasses import dataclass

from core.db.episodes_repo import (
    get_episode_extra_data,
    get_episode_markers,
    get_episode_paths,
    has_episode_markers,
    replace_episode_markers,
    set_episode_extra_data,
)
from core.segment_engine import (
    MIN_SEGMENT_DURATION,
    Segment,
    parse_timestamp,
)

EXTRA_DATA_NAMESPACE = "obs_markers"


@dataclass
class ObsArtifacts:
    """Найденные рядом с видеофайлом артефакты OBS-плагина."""
    json_path: str
    screenshots_dir: str = ""
    markers_count: int = 0
    screenshots_count: int = 0

    @property
    def has_screenshots(self) -> bool:
        return bool(self.screenshots_dir) and os.path.isdir(self.screenshots_dir)


@dataclass
class MarkersResolveResult:
    """Результат единого поиска маркеров эпизода."""
    source: str          # "db" | "file" | "none"
    markers: list[dict]
    json_path: str = ""


# ------------------------------------------------------------------ поиск артефактов

def _read_json_raw_entries(json_path: str) -> tuple[dict, list[dict]]:
    """Читает JSON-объект/массив или JSONL. Возвращает (root_meta, raw_entries)."""
    with open(json_path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return {}, []

    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return {}, [e for e in parsed if isinstance(e, dict)]
        if isinstance(parsed, dict):
            nested = parsed.get("markers") or parsed.get("events") or parsed.get("timestamps")
            if isinstance(nested, list):
                return parsed, [e for e in nested if isinstance(e, dict)]
            return {}, [parsed]
    except json.JSONDecodeError:
        entries: list[dict] = []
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
        return {}, entries

    return {}, []


def find_obs_artifacts(video_path: str) -> ObsArtifacts | None:
    """Быстро проверяет наличие <stem>.markers.json и ss_<stem>/ рядом с видео.

    Выполняет 1 проверку файла, если JSON нет — сразу возвращает None.
    """
    if not video_path:
        return None
    video_dir = os.path.dirname(os.path.abspath(video_path))
    video_stem = os.path.splitext(os.path.basename(video_path))[0]
    if not video_stem:
        return None

    json_path = os.path.join(video_dir, f"{video_stem}.markers.json")
    if not os.path.isfile(json_path):
        return None

    try:
        meta, entries = _read_json_raw_entries(json_path)
    except OSError:
        return None

    # Определяем папку скриншотов: из метаданных JSON или стандартную ss_<stem>
    ss_dir_name = str(meta.get("screenshots_dir") or f"ss_{video_stem}").strip()
    ss_dir_path = os.path.join(video_dir, ss_dir_name) if ss_dir_name else ""
    if ss_dir_path and not os.path.isdir(ss_dir_path):
        ss_dir_path = ""

    ss_count = 0
    if ss_dir_path:
        try:
            ss_count = sum(
                1 for entry in os.scandir(ss_dir_path) if entry.is_file()
            )
        except OSError:
            ss_count = 0

    return ObsArtifacts(
        json_path=json_path,
        screenshots_dir=ss_dir_path,
        markers_count=len(entries),
        screenshots_count=ss_count,
    )


def find_episode_markers_file(
    episode_id: int,
    episode_folder: str = "",
    video_path: str = "",
) -> str:
    """Ищет .markers.json в папке эпизода (через extra_data -> имя видео -> сканирование папки)."""
    if not episode_folder or not video_path:
        db_folder, db_video = get_episode_paths(episode_id)
        episode_folder = episode_folder or db_folder
        video_path = video_path or db_video

    if not episode_folder or not os.path.isdir(episode_folder):
        return ""

    # 1. Проверяем сохранённое имя файла в extra_data
    meta = get_episode_extra_data(episode_id, EXTRA_DATA_NAMESPACE)
    saved_name = str(meta.get("json_file") or "").strip()
    if saved_name:
        candidate = os.path.join(episode_folder, saved_name)
        if os.path.isfile(candidate):
            return candidate

    # 2. Проверяем по имени видеофайла
    if video_path:
        stem = os.path.splitext(os.path.basename(video_path))[0]
        candidate = os.path.join(episode_folder, f"{stem}.markers.json")
        if os.path.isfile(candidate):
            return candidate

    # 3. Фолбэк: первый попавшийся *.markers.json в папке эпизода
    try:
        for entry in os.scandir(episode_folder):
            if entry.is_file() and entry.name.lower().endswith(".markers.json"):
                return entry.path
    except OSError:
        pass

    return ""


# ------------------------------------------------------------------ парсинг

def parse_obs_markers_file(
    json_path: str,
    keep_screenshots: bool = True,
    default_marker_type: str = "note",
) -> list[dict]:
    """Парсит файл маркеров OBS в список словарей формата таблицы episode_markers.

    Для одиночных точек сохраняет end_sec = None.
    """
    _meta, entries = _read_json_raw_entries(json_path)
    result: list[dict] = []

    for entry in entries:
        raw_start = (
            entry.get("start_sec")
            if entry.get("start_sec") is not None
            else entry.get("start", entry.get("time", entry.get("timestamp")))
        )
        if raw_start is None:
            continue
        try:
            start_sec = parse_timestamp(raw_start)
        except ValueError:
            continue

        raw_end = entry.get("end_sec", entry.get("end"))
        raw_dur = entry.get("duration")
        end_sec: float | None = None
        if raw_end is not None:
            try:
                parsed_end = parse_timestamp(raw_end)
                if parsed_end > start_sec:
                    end_sec = parsed_end
            except ValueError:
                end_sec = None
        elif raw_dur is not None:
            try:
                dur = parse_timestamp(raw_dur)
                if dur > 0:
                    end_sec = start_sec + dur
            except ValueError:
                end_sec = None

        marker_type = str(entry.get("marker_type") or entry.get("type") or default_marker_type)
        label = str(entry.get("label") or entry.get("title") or entry.get("name") or "").strip()
        ss_path = str(entry.get("screenshot_path") or entry.get("screenshot") or "").strip()
        if not keep_screenshots:
            ss_path = ""

        result.append(
            {
                "start_sec": start_sec,
                "end_sec": end_sec,
                "marker_type": marker_type,
                "label": label,
                "screenshot_path": ss_path,
                "source": "obs",
            }
        )

    result.sort(key=lambda m: m["start_sec"])
    return result


def parse_obs_markers_to_segments(
    json_path: str,
    default_duration: float = 60.0,
    media_duration: float | None = None,
) -> list[Segment]:
    """Парсит файл маркеров OBS напрямую в список Segment (для Транскодера / Шортсов)."""
    markers = parse_obs_markers_file(json_path, keep_screenshots=True, default_marker_type="short")
    return markers_to_segments(markers, default_duration=default_duration, media_duration=media_duration)


def markers_to_segments(
    markers: list[dict],
    default_duration: float = 60.0,
    media_duration: float | None = None,
) -> list[Segment]:
    """Конвертирует словари маркеров (из БД или JSON) в Segment с валидной длительностью."""
    segments: list[Segment] = []
    for row in markers:
        start = float(row.get("start_sec") or 0.0)
        raw_end = row.get("end_sec")
        if raw_end is not None and float(raw_end) > start:
            end = float(raw_end)
        else:
            end = start + max(MIN_SEGMENT_DURATION, default_duration)
        if media_duration and media_duration > 0:
            end = min(end, media_duration)
        segments.append(
            Segment(
                start=start,
                end=end,
                label=str(row.get("label") or ""),
                marker_type=str(row.get("marker_type") or "chapter"),
                screenshot_path=str(row.get("screenshot_path") or ""),
                source=str(row.get("source") or "obs"),
                marker_id=row.get("id"),
            )
        )
    return segments


# ------------------------------------------------------------------ копирование и импорт

def _safe_copy_file(src: str, dst: str) -> None:
    if os.path.abspath(src) == os.path.abspath(dst):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)


def _safe_copy_tree(src_dir: str, dst_dir: str) -> None:
    if os.path.abspath(src_dir) == os.path.abspath(dst_dir):
        return
    shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)


def import_obs_artifacts_to_episode(
    episode_id: int,
    source_video_path: str,
    episode_folder: str,
    copy_screenshots: bool = False,
) -> dict:
    """Копирует .markers.json (и опционально ss_*) в папку эпизода и импортирует маркеры в БД.

    Возвращает словарь со статистикой: {"found", "imported_count", "json_dest", "screenshots_copied"}.
    """
    artifacts = find_obs_artifacts(source_video_path)
    if not artifacts:
        return {
            "found": False,
            "imported_count": 0,
            "json_dest": "",
            "screenshots_copied": False,
        }

    return import_markers_from_json_file(
        episode_id=episode_id,
        json_path=artifacts.json_path,
        episode_folder=episode_folder,
        copy_to_episode=True,
        copy_screenshots=copy_screenshots,
        screenshots_src_dir=artifacts.screenshots_dir,
    )


def import_markers_from_json_file(
    episode_id: int,
    json_path: str,
    episode_folder: str = "",
    copy_to_episode: bool = True,
    copy_screenshots: bool = False,
    screenshots_src_dir: str = "",
) -> dict:
    """Импортирует маркеры из указанного .markers.json в БД эпизода (с опциональным бэкапом файла)."""
    if not json_path or not os.path.isfile(json_path):
        return {
            "found": False,
            "imported_count": 0,
            "json_dest": "",
            "screenshots_copied": False,
        }

    if not episode_folder:
        episode_folder, _ = get_episode_paths(episode_id)

    json_dest = json_path
    json_filename = os.path.basename(json_path)

    # Бэкап .markers.json в папку эпизода
    if copy_to_episode and episode_folder and os.path.isdir(episode_folder):
        json_dest = os.path.join(episode_folder, json_filename)
        _safe_copy_file(json_path, json_dest)

    # Опциональное копирование папки скриншотов
    ss_copied = False
    ss_dir_name = ""
    if copy_screenshots and episode_folder and os.path.isdir(episode_folder):
        if not screenshots_src_dir:
            meta, _ = _read_json_raw_entries(json_path)
            guessed_name = str(meta.get("screenshots_dir") or "").strip()
            if guessed_name:
                cand = os.path.join(os.path.dirname(os.path.abspath(json_path)), guessed_name)
                if os.path.isdir(cand):
                    screenshots_src_dir = cand
        if screenshots_src_dir and os.path.isdir(screenshots_src_dir):
            ss_dir_name = os.path.basename(os.path.normpath(screenshots_src_dir))
            _safe_copy_tree(screenshots_src_dir, os.path.join(episode_folder, ss_dir_name))
            ss_copied = True

    markers = parse_obs_markers_file(json_dest, keep_screenshots=ss_copied)
    imported_count = replace_episode_markers(episode_id, markers)

    set_episode_extra_data(
        episode_id,
        EXTRA_DATA_NAMESPACE,
        {
            "json_file": os.path.basename(json_dest),
            "screenshots_dir": ss_dir_name,
            "screenshots_copied": ss_copied,
        },
    )

    return {
        "found": True,
        "imported_count": imported_count,
        "json_dest": json_dest,
        "screenshots_copied": ss_copied,
    }


# ------------------------------------------------------------------ единый резолвер и сохранение

def resolve_episode_markers(
    episode_id: int,
    episode_folder: str = "",
    video_path: str = "",
    auto_import_to_db: bool = True,
) -> MarkersResolveResult:
    """Единая точка получения маркеров для всех диалогов LPM.

    Порядок:
    1. Проверка БД (быстро, без ФС).
    2. Поиск .markers.json в папке эпизода (с автоимпортом в БД при auto_import_to_db=True).
    3. Если нигде нет -> source='none' (UI открывает диалог выбора файла).
    """
    if has_episode_markers(episode_id):
        db_markers = get_episode_markers(episode_id)
        json_file = find_episode_markers_file(episode_id, episode_folder, video_path)
        return MarkersResolveResult(source="db", markers=db_markers, json_path=json_file)

    json_file = find_episode_markers_file(episode_id, episode_folder, video_path)
    if json_file:
        meta = get_episode_extra_data(episode_id, EXTRA_DATA_NAMESPACE)
        keep_ss = bool(meta.get("screenshots_copied", False))
        markers = parse_obs_markers_file(json_file, keep_screenshots=keep_ss)
        if auto_import_to_db and markers:
            replace_episode_markers(episode_id, markers)
            markers = get_episode_markers(episode_id)
        return MarkersResolveResult(source="file", markers=markers, json_path=json_file)

    return MarkersResolveResult(source="none", markers=[], json_path="")


def save_markers_to_db(episode_id: int, markers: list[dict]) -> int:
    """Сохраняет отредактированный список маркеров (dict) в БД эпизода."""
    return replace_episode_markers(episode_id, markers)


def save_segments_to_db(episode_id: int, segments: list[Segment]) -> int:
    """Сохраняет отредактированные Segment (из Транскодера / Шортсов) в БД эпизода."""
    payload = [
        {
            "start_sec": seg.start,
            "end_sec": seg.end if seg.end > seg.start else None,
            "marker_type": seg.marker_type,
            "label": seg.label,
            "screenshot_path": seg.screenshot_path,
            "source": seg.source or "manual",
        }
        for seg in segments
    ]
    return replace_episode_markers(episode_id, payload)


# ------------------------------------------------------------------ таймкоды и заглушка diff

def format_timecode_short(seconds: float) -> str:
    """Форматирует секунды в MM:SS (до 1 часа) или HH:MM:SS (от 1 часа) для YouTube."""
    total_s = int(round(max(0.0, float(seconds))))
    h, rest = divmod(total_s, 3600)
    m, s = divmod(rest, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


_DEFAULT_OBS_LABEL_RE = re.compile(r"^(?:Marker|Segment)\s*#\d+$", re.IGNORECASE)


def is_default_marker_label(label: str) -> bool:
    """Возвращает True, если подпись пустая или дефолтная от OBS-плагина."""
    text = (label or "").strip()
    return not text or bool(_DEFAULT_OBS_LABEL_RE.match(text))


def format_markers_for_timecodes(markers: list[dict], include_labels: bool = True) -> str:
    """Формирует построчный список таймкодов для окна метаданных.

    Если подпись изменена пользователем — выводит '04:15 - Босс-файт'.
    Если подпись пустая или дефолтная ('Marker #1', 'Segment #2') — выводит '04:15 - '.
    """
    lines: list[str] = []
    ordered = sorted(markers, key=lambda m: float(m.get("start_sec") or 0.0))
    for m in ordered:
        tc = format_timecode_short(float(m.get("start_sec") or 0.0))
        raw_label = str(m.get("label") or "").strip()
        if include_labels and not is_default_marker_label(raw_label):
            lines.append(f"{tc} - {raw_label}")
        else:
            lines.append(f"{tc} - ")
    return "\n".join(lines)


def check_markers_diff(episode_id: int, json_path: str) -> dict:
    """Заглушка для будущего сравнения маркеров в БД с файлом .markers.json.

    TODO: реализовать сравнение списков (start_sec, end_sec) и уведомление в UI.
    """
    _ = (episode_id, json_path)
    return {
        "supported": False,
        "has_diff": False,
        "details": "",
    }