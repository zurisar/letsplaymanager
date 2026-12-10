import uuid
import logging
from datetime import date, datetime
from core.db.connection import get_connection, get_db_path

# Допустимые статусы эпизода (хранятся как TEXT, список легко расширять без миграции)
EPISODE_STATUSES = ("planned", "draft", "ready", "uploaded", "published", "archived")
# Допустимые статусы игры
GAME_STATUSES = ("active", "shorts_only", "archived")


def _get_table_columns(cursor, table_name: str) -> set[str]:
    cursor.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cursor.fetchall()}


def _backfill_sync_uuids(cursor, table_name: str) -> None:
    cursor.execute(f"SELECT id FROM {table_name} WHERE sync_uuid IS NULL OR sync_uuid = ''")
    rows = cursor.fetchall()
    if rows:
        cursor.executemany(
            f"UPDATE {table_name} SET sync_uuid = ? WHERE id = ?",
            [(str(uuid.uuid4()), row[0]) for row in rows],
        )


def _backfill_episode_statuses(cursor) -> None:
    """Проставляет корректный status для эпизодов из старых БД (0.8.x) и чинит ошибочные planned у архивных."""
    cursor.execute("SELECT COUNT(*) FROM videohostings")
    total_hostings = cursor.fetchone()[0]
    today_iso = date.today().isoformat()

    cursor.execute(
        """
        SELECT e.id, e.has_desc, e.has_preview, e.publish_date, e.video_path,
               e.file_size, e.sources_deleted,
               COUNT(CASE WHEN eu.is_uploaded = 1 THEN 1 END) AS uploaded_cnt
        FROM episodes e
        LEFT JOIN episode_uploads eu ON eu.episode_id = e.id
        WHERE e.status IS NULL
           OR e.status = ''
           OR (e.status = 'planned' AND e.sources_deleted = 1)
        GROUP BY e.id
        """
    )
    rows = cursor.fetchall()
    if not rows:
        return

    updates = []
    for ep_id, has_desc, has_preview, pub_date, video_path, file_size, deleted, uploaded_cnt in rows:
        if total_hostings > 0 and uploaded_cnt >= total_hostings:
            status = "uploaded" if _is_future_date(pub_date) else "published"
        elif deleted == 1:
            # Исходники уже удалены: если хоть куда-то выкладывали — published, иначе archived
            status = "published" if uploaded_cnt > 0 else "archived"
        elif has_desc and has_preview:
            status = "ready"
        else:
            status = "draft"

        updates.append((status, ep_id))

    cursor.executemany("UPDATE episodes SET status = ? WHERE id = ?", updates)


def _is_future_date(date_str: str) -> bool:
    """Корректно сравнивает даты форматов dd.MM.yyyy и YYYY-MM-DD с сегодняшним днём."""
    if not date_str:
        return False
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_str.strip(), fmt).date() > date.today()
        except ValueError:
            continue
    return False


def ensure_schema_migrations(conn) -> None:
    """Идемпотентная автомиграция схемы под 0.9.0 / 1.0.0 (PRAGMA table_info + ALTER TABLE + бэкфилл)."""
    cursor = conn.cursor()

    # 1. Новые колонки в games
    game_cols = _get_table_columns(cursor, "games")
    if "extra_data" not in game_cols:
        cursor.execute("ALTER TABLE games ADD COLUMN extra_data TEXT DEFAULT '{}'")
    if "cover_path" not in game_cols:
        cursor.execute("ALTER TABLE games ADD COLUMN cover_path TEXT DEFAULT ''")
    if "sync_uuid" not in game_cols:
        cursor.execute("ALTER TABLE games ADD COLUMN sync_uuid TEXT DEFAULT ''")

    # 2. Новые колонки в episodes
    ep_cols = _get_table_columns(cursor, "episodes")
    status_was_added = False

    if "publish_date" not in ep_cols:
        cursor.execute("ALTER TABLE episodes ADD COLUMN publish_date TEXT DEFAULT ''")
    if "title" not in ep_cols:
        cursor.execute("ALTER TABLE episodes ADD COLUMN title TEXT DEFAULT ''")
    if "status" not in ep_cols:
        # Сначала добавляем с пустым дефолтом, чтобы бэкфилл отличил старые строки от новых
        cursor.execute("ALTER TABLE episodes ADD COLUMN status TEXT DEFAULT ''")
        status_was_added = True
    if "folder_path" not in ep_cols:
        cursor.execute("ALTER TABLE episodes ADD COLUMN folder_path TEXT DEFAULT ''")
    if "video_path" not in ep_cols:
        cursor.execute("ALTER TABLE episodes ADD COLUMN video_path TEXT DEFAULT ''")
    if "extra_data" not in ep_cols:
        cursor.execute("ALTER TABLE episodes ADD COLUMN extra_data TEXT DEFAULT '{}'")
    if "sync_uuid" not in ep_cols:
        cursor.execute("ALTER TABLE episodes ADD COLUMN sync_uuid TEXT DEFAULT ''")

    # 3. Таблица маркеров эпизода (таймкоды, шортсы, точки реза транскодера, OBS)
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS episode_markers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            episode_id INTEGER NOT NULL,
            start_sec REAL NOT NULL DEFAULT 0,
            end_sec REAL DEFAULT NULL,
            marker_type TEXT NOT NULL DEFAULT 'chapter',
            label TEXT DEFAULT '',
            screenshot_path TEXT DEFAULT '',
            source TEXT DEFAULT 'manual',
            sync_uuid TEXT DEFAULT '',
            FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
        )
        """
    )
    
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_episode_markers_episode_id ON episode_markers(episode_id)"
    )

    # 4. Бэкфилл sync_uuid и статусов
    _backfill_sync_uuids(cursor, "games")
    _backfill_sync_uuids(cursor, "episodes")
    _backfill_sync_uuids(cursor, "episode_markers")

    if status_was_added:
        _backfill_episode_statuses(cursor)
    else:
        # На случай, если в какой-то строке статус остался пустым
        _backfill_episode_statuses(cursor)

    # 5. Индексы (частичные UNIQUE по sync_uuid + индекс по episode_id для маркеров)
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_games_sync_uuid "
        "ON games(sync_uuid) WHERE sync_uuid != ''"
    )
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_episodes_sync_uuid "
        "ON episodes(sync_uuid) WHERE sync_uuid != ''"
    )
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_markers_sync_uuid "
        "ON episode_markers(sync_uuid) WHERE sync_uuid != ''"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_markers_episode_id "
        "ON episode_markers(episode_id, start_sec)"
    )

    # 5. Статусы игры, архивация игр

    if "status" not in game_cols:
        cursor.execute("ALTER TABLE games ADD COLUMN status TEXT DEFAULT 'active'")
        # Бэкфилл: игры, где все эпизоды удалены с диска (режим только шортсы) -> shorts_only
        cursor.execute(
            """
            UPDATE games
            SET status = 'shorts_only'
            WHERE id IN (
                SELECT game_id FROM episodes
                GROUP BY game_id
                HAVING COUNT(*) > 0 AND SUM(CASE WHEN sources_deleted = 0 THEN 1 ELSE 0 END) = 0
            )
            """
        )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS archived_games (
            game_id INTEGER PRIMARY KEY,
            archived_at TEXT NOT NULL,
            FOREIGN KEY (game_id) REFERENCES games(id) ON DELETE CASCADE
        )
        """
    )


def init_db(target_path: str | None = None) -> None:
    """Создаёт базовые таблицы, запускает автомиграции и сидит дефолтные хостинги."""
    resolved_path = target_path or get_db_path()
    with get_connection(resolved_path) as conn:
        cursor = conn.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS videohostings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                folder_path TEXT NOT NULL,
                ai_url TEXT DEFAULT '',
                steam_id TEXT DEFAULT '',
                release_date TEXT DEFAULT '',
                desc_template TEXT DEFAULT '',
                playlist_link TEXT DEFAULT '',
                default_tags TEXT DEFAULT '',
                extra_data TEXT DEFAULT '{}',
                cover_path TEXT DEFAULT '',
                sync_uuid TEXT DEFAULT '',
                status TEXT DEFAULT 'active'
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                number INTEGER NOT NULL,
                title TEXT DEFAULT '',
                custom_title TEXT DEFAULT '',
                custom_desc TEXT DEFAULT '',
                timecodes TEXT DEFAULT '',
                custom_tags TEXT DEFAULT '',
                has_desc BOOLEAN DEFAULT 0,
                has_preview BOOLEAN DEFAULT 0,
                file_size TEXT DEFAULT '0',
                duration TEXT DEFAULT '0',
                publish_date TEXT DEFAULT '',
                sources_deleted BOOLEAN DEFAULT 0,
                status TEXT DEFAULT 'ready',
                folder_path TEXT DEFAULT '',
                video_path TEXT DEFAULT '',
                extra_data TEXT DEFAULT '{}',
                sync_uuid TEXT DEFAULT '',
                FOREIGN KEY (game_id) REFERENCES games(id) ON DELETE CASCADE
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS episode_uploads (
                episode_id INTEGER,
                videohosting_id INTEGER,
                is_uploaded BOOLEAN DEFAULT 0,
                url TEXT DEFAULT '',
                PRIMARY KEY (episode_id, videohosting_id),
                FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE,
                FOREIGN KEY (videohosting_id) REFERENCES videohostings(id) ON DELETE CASCADE
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS shorts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER,
                number INTEGER,
                file_size TEXT DEFAULT '0',
                duration TEXT DEFAULT '0',
                custom_title TEXT DEFAULT '',
                tags TEXT DEFAULT '',
                publish_date TEXT DEFAULT '',
                FOREIGN KEY(episode_id) REFERENCES episodes(id)
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS shorts_uploads (
                short_id INTEGER,
                videohosting_id TEXT,
                is_uploaded INTEGER DEFAULT 0,
                url TEXT DEFAULT '',
                PRIMARY KEY (short_id, videohosting_id),
                FOREIGN KEY(short_id) REFERENCES shorts(id)
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS game_playlists (
                game_id INTEGER,
                videohosting_id INTEGER,
                playlist_url TEXT,
                PRIMARY KEY (game_id, videohosting_id),
                FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE,
                FOREIGN KEY(videohosting_id) REFERENCES videohostings(id) ON DELETE CASCADE
            )
            """
        )

        cursor.execute("INSERT OR IGNORE INTO videohostings (key, display_name) VALUES ('youtube', 'YouTube')")
        cursor.execute("INSERT OR IGNORE INTO videohostings (key, display_name) VALUES ('rutube', 'RuTube')")

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS plugins (
                plugin_id TEXT PRIMARY KEY,
                is_enabled INTEGER DEFAULT 1,
                is_builtin INTEGER DEFAULT 0,
                file_path TEXT,
                settings_json TEXT DEFAULT '{}'
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS transcode_profiles (
                profile_key      TEXT PRIMARY KEY,
                name             TEXT NOT NULL,
                mode             TEXT NOT NULL DEFAULT 'ffmpeg',
                video_args_json  TEXT NOT NULL DEFAULT '[]',
                audio_args_json  TEXT NOT NULL DEFAULT '[]',
                filter_args_json TEXT NOT NULL DEFAULT '[]',
                is_builtin       INTEGER NOT NULL DEFAULT 0,
                sort_order       INTEGER NOT NULL DEFAULT 100,
                ext              TEXT DEFAULT '',
                hwaccel          TEXT DEFAULT 'none',
                description      TEXT DEFAULT ''
            )
            """
        )

        ensure_schema_migrations(conn)

    logging.info(f"База данных успешно инициализирована по пути: {resolved_path}")