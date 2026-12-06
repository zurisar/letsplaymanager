import os
import json
import uuid
from core.db.connection import get_connection


def add_game(
    name,
    folder_path,
    ai_url="",
    steam_id="",
    release_date="",
    desc_template="",
    default_tags="",
    cover_path="",
    extra_data: dict | None = None,
):
    extra_json = json.dumps(extra_data or {}, ensure_ascii=False)
    sync_uuid = str(uuid.uuid4())
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO games (
                name, folder_path, ai_url, steam_id, release_date,
                desc_template, default_tags, cover_path, extra_data, sync_uuid
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                folder_path,
                ai_url,
                steam_id,
                release_date,
                desc_template,
                default_tags,
                cover_path,
                extra_json,
                sync_uuid,
            ),
        )
        return cursor.lastrowid


def get_games():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name, folder_path, ai_url, steam_id, desc_template, default_tags FROM games"
        )
        return cursor.fetchall()


def update_game(game_id, name, ai_url, steam_id, desc_template="", default_tags="", cover_path=None):
    with get_connection() as conn:
        cursor = conn.cursor()
        if cover_path is None:
            cursor.execute(
                """
                UPDATE games
                SET name = ?, ai_url = ?, steam_id = ?, desc_template = ?, default_tags = ?
                WHERE id = ?
                """,
                (name, ai_url, steam_id, desc_template, default_tags, game_id),
            )
        else:
            cursor.execute(
                """
                UPDATE games
                SET name = ?, ai_url = ?, steam_id = ?, desc_template = ?, default_tags = ?, cover_path = ?
                WHERE id = ?
                """,
                (name, ai_url, steam_id, desc_template, default_tags, cover_path, game_id),
            )


def update_game_ai_url(game_id, url):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE games SET ai_url = ? WHERE id = ?", (url, game_id))


def update_game_cover(game_id: int, cover_path: str) -> None:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE games SET cover_path = ? WHERE id = ?", (cover_path, game_id))


def get_game_extra_data(game_id: int, namespace: str | None = None) -> dict:
    """Возвращает extra_data игры целиком или изолированный раздел конкретного плагина."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT extra_data FROM games WHERE id = ?", (game_id,))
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


def set_game_extra_data(game_id: int, namespace: str, data: dict) -> None:
    """Безопасно обновляет только ключ namespace (например plugin_id) внутри games.extra_data."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT extra_data FROM games WHERE id = ?", (game_id,))
        row = cursor.fetchone()
        try:
            current = json.loads(row[0]) if row and row[0] else {}
        except json.JSONDecodeError:
            current = {}
        if not isinstance(current, dict):
            current = {}
        current[namespace] = data
        cursor.execute(
            "UPDATE games SET extra_data = ? WHERE id = ?",
            (json.dumps(current, ensure_ascii=False), game_id),
        )


def get_game_playlists(game_id):
    """Возвращает словарь {'youtube': 'url', 'rutube': 'url'}."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT v.key, gp.playlist_url
            FROM game_playlists gp
            JOIN videohostings v ON gp.videohosting_id = v.id
            WHERE gp.game_id = ?
            """,
            (game_id,),
        )
        return {row[0]: row[1] for row in cursor.fetchall()}


def update_game_playlists(game_id, playlists_dict):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, key FROM videohostings")
        hostings = {row[1]: row[0] for row in cursor.fetchall()}

        for key, url in playlists_dict.items():
            if key in hostings:
                h_id = hostings[key]
                cursor.execute(
                    """
                    INSERT INTO game_playlists (game_id, videohosting_id, playlist_url)
                    VALUES (?, ?, ?)
                    ON CONFLICT(game_id, videohosting_id) DO UPDATE SET playlist_url = ?
                    """,
                    (game_id, h_id, url, url),
                )


def delete_game_full(game_id):
    """Удаление игры за 4 плоских запроса без N+1 и сирот в episode_uploads."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            DELETE FROM shorts_uploads
            WHERE short_id IN (
                SELECT s.id FROM shorts s
                JOIN episodes e ON s.episode_id = e.id
                WHERE e.game_id = ?
            )
            """,
            (game_id,),
        )
        cursor.execute(
            """
            DELETE FROM shorts
            WHERE episode_id IN (SELECT id FROM episodes WHERE game_id = ?)
            """,
            (game_id,),
        )
        # episode_uploads, episode_markers и game_playlists удаляются каскадом (ON DELETE CASCADE)
        cursor.execute("DELETE FROM games WHERE id = ?", (game_id,))


def check_unpublished_shorts(game_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT COUNT(*) FROM shorts s
            LEFT JOIN shorts_uploads su ON s.id = su.short_id
            WHERE s.episode_id IN (SELECT id FROM episodes WHERE game_id = ?)
            AND (su.is_uploaded = 0 OR su.is_uploaded IS NULL)
            """,
            (game_id,),
        )
        return cursor.fetchone()[0]


def is_game_archived(game_id):
    """Проверяет, переведена ли игра в режим архива (исходники удалены, но игра оставлена)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM episodes WHERE game_id = ?", (game_id,))
        total_episodes = cursor.fetchone()[0]
        if total_episodes == 0:
            return False
        cursor.execute(
            "SELECT COUNT(*) FROM episodes WHERE game_id = ? AND sources_deleted = 0",
            (game_id,),
        )
        active_episodes = cursor.fetchone()[0]
        return active_episodes == 0


def relocate_games_root(new_renders_folder: str):
    """Переносит пути всех игр в новую корневую папку VideoRenders, сохраняя имя папки самой игры."""
    if not new_renders_folder:
        return
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, folder_path FROM games")
        for game_id, old_path in cursor.fetchall():
            if not old_path:
                continue
            game_dir_name = os.path.basename(os.path.normpath(old_path))
            new_path = os.path.join(new_renders_folder, game_dir_name)
            if os.path.normpath(old_path) != os.path.normpath(new_path):
                cursor.execute(
                    "UPDATE games SET folder_path = ? WHERE id = ?",
                    (new_path, game_id),
                )