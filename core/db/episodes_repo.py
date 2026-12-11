import json
import uuid
from datetime import date
from datetime import date, datetime, timedelta
from core.db.connection import get_connection
from core.db.schema import _is_future_date


# --- Эпизоды ---

def add_episode_if_not_exists(game_id, number, folder_path="", video_path=""):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, sources_deleted, status FROM episodes WHERE game_id = ? AND number = ?",
            (game_id, number),
        )
        row = cursor.fetchone()

        if not row:
            cursor.execute(
                """
                INSERT INTO episodes (
                    game_id, number, sources_deleted, status, folder_path, video_path, sync_uuid
                )
                VALUES (?, ?, 0, 'draft', ?, ?, ?)
                """,
                (game_id, number, folder_path, video_path, str(uuid.uuid4())),
            )
        else:
            ep_id, sources_deleted, status = row
            if sources_deleted == 1:
                cursor.execute("UPDATE episodes SET sources_deleted = 0 WHERE id = ?", (ep_id,))
            if video_path and status == "planned":
                cursor.execute(
                    "UPDATE episodes SET folder_path = ?, video_path = ? WHERE id = ?",
                    (folder_path, video_path, ep_id),
                )
                recalculate_episode_status(ep_id, conn=conn)


def add_planned_episode(
    game_id: int,
    number: int,
    custom_title: str = "",
    publish_date: str = "",
    folder_path: str = "",
) -> int:
    """Создаёт запланированный эпизод без видеофайла (status='planned', video_path='')."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO episodes (
                game_id, number, custom_title, publish_date, status,
                folder_path, video_path, sources_deleted, sync_uuid
            )
            VALUES (?, ?, ?, ?, 'planned', ?, '', 0, ?)
            """,
            (game_id, number, custom_title, publish_date, folder_path, str(uuid.uuid4())),
        )
        return cursor.lastrowid


def get_episodes(game_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT e.id, e.number, e.title, e.file_size, e.duration, e.publish_date, COUNT(s.id) as shorts_count
            FROM episodes e
            LEFT JOIN shorts s ON e.id = s.episode_id
            WHERE e.game_id = ?
            GROUP BY e.id
            ORDER BY e.number
            """,
            (game_id,),
        )
        return cursor.fetchall()


def get_episodes_full(
    game_id: int | None = None,
    statuses: tuple[str, ...] | list[str] | None = None,
    has_publish_date: bool | None = None,
    only_active_games: bool = True,
    limit: int | None = None,
) -> list[dict]:
    """Расширенная выборка эпизодов со статусом, метаданными, данными игры и счётчиками."""
    conditions: list[str] = []
    params: list = []

    if game_id is not None:
        conditions.append("e.game_id = ?")
        params.append(game_id)
    elif only_active_games:
        conditions.append("COALESCE(g.status, 'active') != 'archived'")

    if statuses:
        placeholders = ", ".join("?" for _ in statuses)
        conditions.append(f"COALESCE(e.status, 'draft') IN ({placeholders})")
        params.extend(statuses)

    if has_publish_date is True:
        conditions.append("COALESCE(TRIM(e.publish_date), '') != ''")
    elif has_publish_date is False:
        conditions.append("COALESCE(TRIM(e.publish_date), '') = ''")

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    order_clause = "ORDER BY e.number" if game_id is not None else "ORDER BY g.name COLLATE NOCASE, e.number"
    limit_clause = ""
    if limit is not None and int(limit) > 0:
        limit_clause = "LIMIT ?"
        params.append(int(limit))

    query = f"""
        SELECT e.id, e.game_id, COALESCE(g.name, '') AS game_name, COALESCE(g.folder_path, '') AS game_folder,
               e.number, e.title, e.custom_title, e.custom_desc, COALESCE(e.custom_tags, '') AS custom_tags,
               e.status, e.folder_path, e.video_path,
               e.file_size, e.duration, e.publish_date, e.has_desc, e.has_preview,
               e.sources_deleted, e.sync_uuid,
               (SELECT COUNT(*) FROM shorts s WHERE s.episode_id = e.id) AS shorts_count,
               (SELECT COUNT(*) FROM episode_markers m WHERE m.episode_id = e.id) AS markers_count
        FROM episodes e
        LEFT JOIN games g ON g.id = e.game_id
        {where_clause}
        {order_clause}
        {limit_clause}
    """

    keys = (
        "id", "game_id", "game_name", "game_folder",
        "number", "title", "custom_title", "custom_desc", "custom_tags",
        "status", "folder_path", "video_path",
        "file_size", "duration", "publish_date", "has_desc", "has_preview",
        "sources_deleted", "sync_uuid", "shorts_count", "markers_count",
    )
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        return [dict(zip(keys, row)) for row in cursor.fetchall()]


def get_episodes_count(
    status: str | None = None,
    statuses: tuple[str, ...] | list[str] | None = None,
    game_id: int | None = None,
    only_active_games: bool = True,
) -> int | dict[str, int]:
    """
    Считает количество эпизодов без выгрузки строк.
    - Если status и statuses не заданы — возвращает словарь {status: count}.
    - Если передан status или statuses — возвращает int.
    """
    conditions: list[str] = []
    params: list = []

    if game_id is not None:
        conditions.append("e.game_id = ?")
        params.append(game_id)
    elif only_active_games:
        conditions.append("COALESCE(g.status, 'active') != 'archived'")

    filter_statuses: list[str] = []
    if status:
        filter_statuses = [status]
    elif statuses:
        filter_statuses = list(statuses)

    if filter_statuses:
        placeholders = ", ".join("?" for _ in filter_statuses)
        conditions.append(f"COALESCE(e.status, 'draft') IN ({placeholders})")
        params.extend(filter_statuses)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with get_connection() as conn:
        cursor = conn.cursor()
        if filter_statuses:
            cursor.execute(
                f"""
                SELECT COUNT(*)
                FROM episodes e
                LEFT JOIN games g ON g.id = e.game_id
                {where_clause}
                """,
                params,
            )
            return int(cursor.fetchone()[0])

        cursor.execute(
            f"""
            SELECT COALESCE(e.status, 'draft') AS st, COUNT(*)
            FROM episodes e
            LEFT JOIN games g ON g.id = e.game_id
            {where_clause}
            GROUP BY st
            """,
            params,
        )
        return {row[0]: int(row[1]) for row in cursor.fetchall()}


def update_episode_title(episode_id, title):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE episodes SET title = ? WHERE id = ?", (title, episode_id))


def update_episode_custom_title(episode_id: int, custom_title: str) -> None:
    """Обновляет название серии (custom_title)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE episodes SET custom_title = ? WHERE id = ?", (custom_title, episode_id))


def update_episode_publish_date(episode_id, date_str):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE episodes SET publish_date = ? WHERE id = ?", (date_str, episode_id))
        recalculate_episode_status(episode_id, conn=conn)


def update_episode_metadata(episode_id, file_size, duration):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE episodes SET file_size = ?, duration = ? WHERE id = ?",
            (file_size, duration, episode_id),
        )


def update_episode_metadata_full(episode_id, custom_title, custom_desc, timecodes, custom_tags):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE episodes
            SET custom_title = ?, custom_desc = ?, timecodes = ?, custom_tags = ?
            WHERE id = ?
            """,
            (custom_title, custom_desc, timecodes, custom_tags, episode_id),
        )


def get_episode_metadata(episode_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT custom_title, custom_desc, timecodes, custom_tags FROM episodes WHERE id = ?",
            (episode_id,),
        )
        row = cursor.fetchone()
        return row if row else ("", "", "", "")


def update_episode_paths(episode_id: int, folder_path: str | None = None, video_path: str | None = None) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        if folder_path is not None and video_path is not None:
            cursor.execute(
                "UPDATE episodes SET folder_path = ?, video_path = ? WHERE id = ?",
                (folder_path, video_path, episode_id),
            )
        elif folder_path is not None:
            cursor.execute("UPDATE episodes SET folder_path = ? WHERE id = ?", (folder_path, episode_id))
        elif video_path is not None:
            cursor.execute("UPDATE episodes SET video_path = ? WHERE id = ?", (video_path, episode_id))
        recalculate_episode_status(episode_id, conn=conn)


def update_episode_status(episode_id: int, status: str) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE episodes SET status = ? WHERE id = ?", (status, episode_id))


def recalculate_episode_status(episode_id: int, conn=None) -> str:
    """Пересчитывает и сохраняет статус эпизода: planned / draft / ready / uploaded / published / archived."""
    def _calc(c) -> str:
        cur = c.cursor()
        cur.execute(
            """
            SELECT status, video_path, file_size, has_desc, has_preview, publish_date, sources_deleted
            FROM episodes WHERE id = ?
            """,
            (episode_id,),
        )
        row = cur.fetchone()
        if not row:
            return "draft"

        current_status, video_path, file_size, has_desc, has_preview, pub_date, deleted = row

        cur.execute("SELECT COUNT(*) FROM videohostings")
        total_hostings = cur.fetchone()[0]
        cur.execute(
            "SELECT COUNT(*) FROM episode_uploads WHERE episode_id = ? AND is_uploaded = 1",
            (episode_id,),
        )
        uploaded_cnt = cur.fetchone()[0]

        has_video = bool(video_path) or (file_size not in (None, "", "0")) or (current_status != "planned")

        if total_hostings > 0 and uploaded_cnt >= total_hostings:
            today_iso = date.today().isoformat()
            new_status = "uploaded" if _is_future_date(pub_date) else "published"
        elif deleted == 1:
            new_status = "published" if uploaded_cnt > 0 else "archived"
        elif not has_video:
            new_status = "planned"
        elif has_desc and has_preview:
            new_status = "ready"
        else:
            new_status = "draft"

        if new_status != current_status:
            cur.execute("UPDATE episodes SET status = ? WHERE id = ?", (new_status, episode_id))
        return new_status

    if conn is not None:
        return _calc(conn)
    with get_connection() as own_conn:
        return _calc(own_conn)


def refresh_published_statuses() -> int:
    """Переводит в 'published' все эпизоды со статусом 'uploaded', у которых наступила publish_date."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, publish_date FROM episodes WHERE status = 'uploaded'")
        to_publish = [(ep_id,) for ep_id, pub_date in cursor.fetchall() if not _is_future_date(pub_date)]
        if to_publish:
            cursor.executemany("UPDATE episodes SET status = 'published' WHERE id = ?", to_publish)
        return len(to_publish)


def get_episode_extra_data(episode_id: int, namespace: str | None = None) -> dict:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT extra_data FROM episodes WHERE id = ?", (episode_id,))
        row = cursor.fetchone()
    if not row or not row[0]:
        return {}
    try:
        parsed = json.loads(row[0])
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    if namespace is not None:
        sub = parsed.get(namespace, {})
        return sub if isinstance(sub, dict) else {}
    return parsed


def set_episode_extra_data(episode_id: int, namespace: str, data: dict) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT extra_data FROM episodes WHERE id = ?", (episode_id,))
        row = cursor.fetchone()
        try:
            current = json.loads(row[0]) if row and row[0] else {}
        except json.JSONDecodeError:
            current = {}
        if not isinstance(current, dict):
            current = {}
        current[namespace] = data
        cursor.execute(
            "UPDATE episodes SET extra_data = ? WHERE id = ?",
            (json.dumps(current, ensure_ascii=False), episode_id),
        )


def mark_episode_deleted(episode_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE episodes
            SET sources_deleted = 1, file_size = '0', duration = '0', video_path = ''
            WHERE id = ?
            """,
            (episode_id,),
        )


# --- Загрузки на хостинги ---

def get_uploads(episode_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT videohosting_id FROM episode_uploads WHERE episode_id = ? AND is_uploaded = 1",
            (episode_id,),
        )
        return [row[0] for row in cursor.fetchall()]


def get_upload_url(episode_id, videohosting_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT url FROM episode_uploads WHERE episode_id = ? AND videohosting_id = ?",
            (episode_id, videohosting_id),
        )
        row = cursor.fetchone()
        return row[0] if row else ""


def update_upload_url(episode_id, videohosting_id, url):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM episode_uploads WHERE episode_id = ? AND videohosting_id = ?",
            (episode_id, videohosting_id),
        )
        if cursor.fetchone():
            cursor.execute(
                "UPDATE episode_uploads SET url = ? WHERE episode_id = ? AND videohosting_id = ?",
                (url, episode_id, videohosting_id),
            )
        else:
            cursor.execute(
                "INSERT INTO episode_uploads (episode_id, videohosting_id, is_uploaded, url) VALUES (?, ?, 0, ?)",
                (episode_id, videohosting_id, url),
            )


def toggle_upload(episode_id, videohosting_id, is_uploaded, url=""):
    with get_connection() as conn:
        cursor = conn.cursor()
        if is_uploaded:
            cursor.execute(
                """
                INSERT INTO episode_uploads (episode_id, videohosting_id, is_uploaded, url)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(episode_id, videohosting_id)
                DO UPDATE SET is_uploaded = 1
                """,
                (episode_id, videohosting_id, url),
            )
        else:
            cursor.execute(
                """
                UPDATE episode_uploads
                SET is_uploaded = 0, url = ''
                WHERE episode_id = ? AND videohosting_id = ?
                """,
                (episode_id, videohosting_id),
            )
        recalculate_episode_status(episode_id, conn=conn)


def get_all_episodes_for_schedule():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT e.id, g.name, g.folder_path, e.number, e.title, e.publish_date
            FROM episodes e
            JOIN games g ON e.game_id = g.id
            WHERE e.sources_deleted = 0
            """
        )
        return cursor.fetchall()


# --- Маркеры эпизода (таймкоды, шортсы, точки реза, заметки OBS) ---

def add_episode_marker(
    episode_id: int,
    start_sec: float,
    label: str = "",
    marker_type: str = "chapter",
    end_sec: float | None = None,
    screenshot_path: str = "",
    source: str = "manual",
) -> int:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO episode_markers (
                episode_id, start_sec, end_sec, marker_type,
                label, screenshot_path, source, sync_uuid
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                episode_id,
                float(start_sec),
                float(end_sec) if end_sec is not None else None,
                marker_type,
                label,
                screenshot_path,
                source,
                str(uuid.uuid4()),
            ),
        )
        return cursor.lastrowid


def get_episode_markers(episode_id: int, marker_type: str | None = None) -> list[dict]:
    with get_connection() as conn:
        cursor = conn.cursor()
        if marker_type:
            cursor.execute(
                """
                SELECT id, episode_id, start_sec, end_sec, marker_type, label, screenshot_path, source, sync_uuid
                FROM episode_markers
                WHERE episode_id = ? AND marker_type = ?
                ORDER BY start_sec ASC, id ASC
                """,
                (episode_id, marker_type),
            )
        else:
            cursor.execute(
                """
                SELECT id, episode_id, start_sec, end_sec, marker_type, label, screenshot_path, source, sync_uuid
                FROM episode_markers
                WHERE episode_id = ?
                ORDER BY start_sec ASC, id ASC
                """,
                (episode_id,),
            )
        keys = ("id", "episode_id", "start_sec", "end_sec", "marker_type", "label", "screenshot_path", "source", "sync_uuid")
        return [dict(zip(keys, row)) for row in cursor.fetchall()]


def update_episode_marker(marker_id: int, **fields) -> None:
    allowed = {"start_sec", "end_sec", "marker_type", "label", "screenshot_path", "source"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [marker_id]
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE episode_markers SET {set_clause} WHERE id = ?", values)


def delete_episode_marker(marker_id: int) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM episode_markers WHERE id = ?", (marker_id,))

def get_episode_paths(episode_id: int) -> tuple[str, str]:
    """Возвращает (folder_path, video_path) эпизода."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COALESCE(folder_path, ''), COALESCE(video_path, '') FROM episodes WHERE id = ?",
            (episode_id,),
        )
        row = cursor.fetchone()
        return (row[0], row[1]) if row else ("", "")


def has_episode_markers(episode_id: int) -> bool:
    """Быстрая проверка наличия маркеров в БД без выборки строк и обращений к ФС."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM episode_markers WHERE episode_id = ? LIMIT 1",
            (episode_id,),
        )
        return cursor.fetchone() is not None


def replace_episode_markers(episode_id: int, markers: list[dict]) -> int:
    """Атомарно перезаписывает маркеры эпизода в БД. Возвращает число сохранённых записей."""
    rows = []
    for item in markers:
        raw_start = item.get("start_sec")
        if raw_start is None:
            continue
        raw_end = item.get("end_sec")
        rows.append(
            (
                episode_id,
                float(raw_start),
                float(raw_end) if raw_end is not None else None,
                str(item.get("marker_type") or "chapter"),
                str(item.get("label") or ""),
                str(item.get("screenshot_path") or ""),
                str(item.get("source") or "manual"),
                str(item.get("sync_uuid") or uuid.uuid4()),
            )
        )

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM episode_markers WHERE episode_id = ?", (episode_id,))
        if rows:
            cursor.executemany(
                """
                INSERT INTO episode_markers (
                    episode_id, start_sec, end_sec, marker_type,
                    label, screenshot_path, source, sync_uuid
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    return len(rows)

# --- Массовый сдвиг расписания ---

_SHIFT_EXCLUDED_STATUSES = ("published", "archived")


def _parse_publish_date(date_str: str | None) -> date | None:
    if not date_str:
        return None
    raw = str(date_str).strip()
    if not raw:
        return None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _select_shiftable_episodes(
    conn,
    game_id: int | None = None,
    start_date: date | None = None,
) -> list[dict]:
    """Внутренняя выборка неопубликованных будущих эпизодов (включая сегодня) с датой выхода."""
    today = date.today()
    effective_start = max(start_date, today) if start_date is not None else today

    conditions = [
        "e.sources_deleted = 0",
        "COALESCE(TRIM(e.publish_date), '') != ''",
        "COALESCE(e.status, 'draft') NOT IN ('published', 'archived')",
    ]
    params: list = []

    if game_id is not None:
        conditions.append("e.game_id = ?")
        params.append(game_id)
    else:
        conditions.append("COALESCE(g.status, 'active') != 'archived'")

    query = f"""
        SELECT e.id, e.game_id, COALESCE(g.name, '') AS game_name,
               e.number, e.publish_date, COALESCE(e.status, 'draft') AS status
        FROM episodes e
        LEFT JOIN games g ON g.id = e.game_id
        WHERE {' AND '.join(conditions)}
    """
    cursor = conn.cursor()
    cursor.execute(query, params)

    result: list[dict] = []
    for ep_id, g_id, g_name, ep_num, pub_date_str, status in cursor.fetchall():
        parsed = _parse_publish_date(pub_date_str)
        if parsed is None or parsed < effective_start:
            continue
        result.append({
            "id": ep_id,
            "game_id": g_id,
            "game_name": g_name,
            "number": ep_num,
            "publish_date": pub_date_str,
            "parsed_date": parsed,
            "status": status,
        })

    result.sort(key=lambda item: (item["parsed_date"], item["game_name"].lower(), item["number"]))
    return result


def get_episodes_for_schedule_shift(
    game_id: int | None = None,
    start_date: date | None = None,
) -> list[dict]:
    """Возвращает список эпизодов, попадающих под сдвиг расписания (для превью и расчёта лимита)."""
    with get_connection() as conn:
        return _select_shiftable_episodes(conn, game_id=game_id, start_date=start_date)


def shift_episodes_schedule(
    days_delta: int,
    game_id: int | None = None,
    start_date: date | None = None,
) -> int:
    """
    Сдвигает publish_date всех подходящих эпизодов на days_delta дней в одной транзакции.
    Блокирует уход любой даты в прошлое (< today). Возвращает количество обновлённых записей.
    """
    if days_delta == 0:
        return 0

    today = date.today()
    delta = timedelta(days=int(days_delta))

    with get_connection() as conn:
        episodes = _select_shiftable_episodes(conn, game_id=game_id, start_date=start_date)
        if not episodes:
            return 0

        updates: list[tuple[str, int]] = []
        for ep in episodes:
            new_date = ep["parsed_date"] + delta
            if new_date < today:
                raise ValueError("Cannot shift episode publish date into the past")
            updates.append((new_date.strftime("%d.%m.%Y"), ep["id"]))

        cursor = conn.cursor()
        cursor.executemany(
            "UPDATE episodes SET publish_date = ? WHERE id = ?",
            updates,
        )
        for _, ep_id in updates:
            recalculate_episode_status(ep_id, conn=conn)

        return len(updates)