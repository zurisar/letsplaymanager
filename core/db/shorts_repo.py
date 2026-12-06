from core.db.connection import get_connection


def get_shorts(episode_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, number, file_size, duration, custom_title, tags, publish_date
            FROM shorts WHERE episode_id = ? ORDER BY number
            """,
            (episode_id,),
        )
        return cursor.fetchall()


def add_short_to_db(episode_id, number, file_size="0", duration="0"):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO shorts (episode_id, number, file_size, duration) VALUES (?, ?, ?, ?)",
            (episode_id, number, file_size, duration),
        )


def update_short_field(short_id, field, value):
    allowed_fields = ("custom_title", "tags", "publish_date")
    if field not in allowed_fields:
        return
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(f"UPDATE shorts SET {field} = ? WHERE id = ?", (value, short_id))


def get_short_uploads(short_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT videohosting_id, is_uploaded, url FROM shorts_uploads WHERE short_id = ?",
            (short_id,),
        )
        return cursor.fetchall()


def update_short_upload_status(short_id, hosting_id, status):
    with get_connection() as conn:
        cursor = conn.cursor()
        if status == 1:
            cursor.execute(
                "SELECT 1 FROM shorts_uploads WHERE short_id = ? AND videohosting_id = ?",
                (short_id, hosting_id),
            )
            if not cursor.fetchone():
                cursor.execute(
                    "INSERT INTO shorts_uploads (short_id, videohosting_id, url) VALUES (?, ?, '')",
                    (short_id, hosting_id),
                )
        else:
            cursor.execute(
                "DELETE FROM shorts_uploads WHERE short_id = ? AND videohosting_id = ?",
                (short_id, hosting_id),
            )


def update_short_url(short_id, hosting_id, url):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM shorts_uploads WHERE short_id = ? AND videohosting_id = ?",
            (short_id, hosting_id),
        )
        if cursor.fetchone():
            cursor.execute(
                "UPDATE shorts_uploads SET url = ? WHERE short_id = ? AND videohosting_id = ?",
                (url, short_id, hosting_id),
            )
        else:
            cursor.execute(
                "INSERT INTO shorts_uploads (short_id, videohosting_id, url) VALUES (?, ?, ?)",
                (short_id, hosting_id, url),
            )


def get_all_shorts_for_schedule():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT s.id, g.name, e.number, s.number, s.custom_title, s.publish_date
            FROM shorts s
            JOIN episodes e ON s.episode_id = e.id
            JOIN games g ON e.game_id = g.id
            WHERE e.sources_deleted = 0
            """
        )
        return cursor.fetchall()