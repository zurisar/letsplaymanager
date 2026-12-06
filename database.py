from contextlib import contextmanager
import sqlite3
import os
import json

# --- ИСПОЛЬЗУЕМ ПАПКУ "ДОКУМЕНТЫ" (Documents) ---
DOCUMENTS_DIR = os.path.join(os.path.expanduser('~'), 'Documents')
APP_DATA_DIR = os.path.join(DOCUMENTS_DIR, 'LetsPlayManager')

# Создаем папку, если ее нет
os.makedirs(APP_DATA_DIR, exist_ok=True)

# По умолчанию путь к стандартной БД (чтобы ничего не сломалось при запуске)
db_path = os.path.join(APP_DATA_DIR, "letsplay.db")

def set_db_filename(filename):
    """Принимает только имя файла (например letsplay_123.db) и строит полный путь внутри APP_DATA_DIR"""
    global db_path
    db_path = os.path.join(APP_DATA_DIR, filename)

def init_db():
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS videohostings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            folder_path TEXT NOT NULL,
            ai_url TEXT DEFAULT '',
            steam_id TEXT DEFAULT '',
            release_date TEXT DEFAULT '',
            desc_template TEXT DEFAULT '',
            playlist_link TEXT DEFAULT '',
            default_tags TEXT DEFAULT ''
        )
    ''')

    cursor.execute('''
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
            sources_deleted BOOLEAN DEFAULT 0,
            FOREIGN KEY (game_id) REFERENCES games(id) ON DELETE CASCADE
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS episode_uploads (
            episode_id INTEGER,
            videohosting_id INTEGER,
            is_uploaded BOOLEAN DEFAULT 0,
            url TEXT DEFAULT '',
            PRIMARY KEY (episode_id, videohosting_id),
            FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE, 
            FOREIGN KEY (videohosting_id) REFERENCES videohostings(id) ON DELETE CASCADE
        )
    ''')

    # Таблица для шортсов
    cursor.execute('''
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
    ''')

    # Таблица для загрузок шортсов на хостинги
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS shorts_uploads (
            short_id INTEGER,
            videohosting_id TEXT,
            is_uploaded INTEGER DEFAULT 0,
            url TEXT DEFAULT '',
            PRIMARY KEY (short_id, videohosting_id),
            FOREIGN KEY(short_id) REFERENCES shorts(id)
        )
    ''')

    # Таблица для связи плейлистов и видеохостингов
    cursor.execute('''
                CREATE TABLE IF NOT EXISTS game_playlists (
                    game_id INTEGER,
                    videohosting_id INTEGER,
                    playlist_url TEXT,
                    PRIMARY KEY (game_id, videohosting_id),
                    FOREIGN KEY(game_id) REFERENCES games(id) ON DELETE CASCADE,
                    FOREIGN KEY(videohosting_id) REFERENCES videohostings(id) ON DELETE CASCADE
                )
            ''')

    cursor.execute("INSERT OR IGNORE INTO videohostings (key, display_name) VALUES ('youtube', 'YouTube')")
    cursor.execute("INSERT OR IGNORE INTO videohostings (key, display_name) VALUES ('rutube', 'RuTube')")

    # Таблица плагинов
    cursor.execute('''
            CREATE TABLE IF NOT EXISTS plugins (
                plugin_id TEXT PRIMARY KEY,
                is_enabled INTEGER DEFAULT 1,
                is_builtin INTEGER DEFAULT 0,
                file_path TEXT,
                settings_json TEXT DEFAULT '{}'
            )
        ''')
    
    # Таблица профилей транскодера
    cursor.execute('''
            CREATE TABLE IF NOT EXISTS transcode_profiles (
                profile_key    TEXT PRIMARY KEY,
                name           TEXT NOT NULL,
                mode           TEXT NOT NULL DEFAULT 'ffmpeg',
                video_args_json  TEXT NOT NULL DEFAULT '[]',
                audio_args_json  TEXT NOT NULL DEFAULT '[]',
                filter_args_json TEXT NOT NULL DEFAULT '[]',
                is_builtin     INTEGER NOT NULL DEFAULT 0,
                sort_order     INTEGER NOT NULL DEFAULT 100,
                ext            TEXT DEFAULT '',
                hwaccel        TEXT DEFAULT 'none',   -- none | nvenc | qsv | amf | vaapi
                description    TEXT DEFAULT ''
            )
        ''')

    conn.commit()
    conn.close()
    print(f"База данных успешно инициализирована по пути: {db_path}")

@contextmanager
def get_connection():
    """Контекстный менеджер: включает внешние ключи, коммитит транзакцию и гарантированно закрывает коннект."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()  # Авто-коммит, если внутри блока with не вылетело исключение
    except Exception:
        conn.rollback()  # Откатываем изменения при любой ошибке
        raise
    finally:
        conn.close()  # Железобетонно закрываем файл БД даже при падении

def add_game(name, folder_path, ai_url="", steam_id="", release_date="", desc_template="", default_tags=""):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO games (name, folder_path, ai_url, steam_id, release_date, desc_template, default_tags) 
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (name, folder_path, ai_url, steam_id, release_date, desc_template, default_tags))
    new_id = cursor.lastrowid # Получаем ID новой игры
    conn.commit()
    conn.close()
    return new_id

def get_games():
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('SELECT id, name, folder_path, ai_url, steam_id, desc_template, default_tags FROM games')
    games = cursor.fetchall()
    conn.close()
    return games

def update_game(game_id, name, ai_url, steam_id, desc_template="", default_tags=""):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE games 
        SET name = ?, ai_url = ?, steam_id = ?, desc_template = ?, default_tags = ? 
        WHERE id = ?
    ''', (name, ai_url, steam_id, desc_template, default_tags, game_id))
    conn.commit()
    conn.close()


def update_game_ai_url(game_id, url):
    """Быстрое обновление ссылки на ИИ-чат для конкретной игры"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('UPDATE games SET ai_url = ? WHERE id = ?', (url, game_id))
    conn.commit()
    conn.close()

# --- Функции эпизодов ---

def add_episode_if_not_exists(game_id, number):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            'SELECT id, sources_deleted FROM episodes WHERE game_id = ? AND number = ?', 
            (game_id, number)
        )
        row = cursor.fetchone()
        
        if not row:
            cursor.execute(
                'INSERT INTO episodes (game_id, number, sources_deleted) VALUES (?, ?, 0)', 
                (game_id, number)
            )
        elif row[1] == 1:
            # Фикс бага #14: папка снова на диске — воскрешаем эпизод для календаря
            cursor.execute(
                'UPDATE episodes SET sources_deleted = 0 WHERE id = ?', 
                (row[0],)
            )

def get_episodes(game_id):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    # Добавляем подсчет шортсов через LEFT JOIN
    cursor.execute('''
        SELECT e.id, e.number, e.title, e.file_size, e.duration, e.publish_date, COUNT(s.id) as shorts_count
        FROM episodes e
        LEFT JOIN shorts s ON e.id = s.episode_id
        WHERE e.game_id = ? 
        GROUP BY e.id
        ORDER BY e.number
    ''', (game_id,))
    episodes = cursor.fetchall()
    conn.close()
    return episodes

def update_episode_title(episode_id, title):
    """Обновление кастомного названия эпизода (Пункт 5)"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('UPDATE episodes SET title = ? WHERE id = ?', (title, episode_id))
    conn.commit()
    conn.close()

def update_episode_publish_date(episode_id, date_str):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('UPDATE episodes SET publish_date = ? WHERE id = ?', (date_str, episode_id))
    conn.commit()
    conn.close()

def update_episode_metadata(episode_id, file_size, duration):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('UPDATE episodes SET file_size = ?, duration = ? WHERE id = ?', (file_size, duration, episode_id))
    conn.commit()
    conn.close()

def update_episode_metadata_full(episode_id, custom_title, custom_desc, timecodes, custom_tags):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE episodes 
        SET custom_title = ?, custom_desc = ?, timecodes = ?, custom_tags = ? 
        WHERE id = ?
    ''', (custom_title, custom_desc, timecodes, custom_tags, episode_id))
    conn.commit()
    conn.close()

def get_episode_metadata(episode_id):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT custom_title, custom_desc, timecodes, custom_tags 
        FROM episodes WHERE id = ?
    ''', (episode_id,))
    row = cursor.fetchone()
    conn.close()
    return row if row else ('', '', '', '')

def mark_episode_deleted(episode_id):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE episodes 
            SET sources_deleted = 1, file_size = "0", duration = "0" 
            WHERE id = ?
        ''', (episode_id,))

# --- Функции видеохостингов ---

def get_videohostings():
    """Получить список всех доступных хостингов для динамических колонок в таблице (Пункт 3)"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('SELECT id, key, display_name FROM videohostings')
    hostings = cursor.fetchall()
    conn.close()
    return hostings

def get_uploads(episode_id):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('SELECT videohosting_id FROM episode_uploads WHERE episode_id = ? AND is_uploaded = 1', (episode_id,))
    uploads = [row[0] for row in cursor.fetchall()]
    conn.close()
    return uploads

def get_upload_url(episode_id, videohosting_id):
    """Получить сохраненную ссылку на опубликованное видео (Пункт 7)"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('SELECT url FROM episode_uploads WHERE episode_id = ? AND videohosting_id = ?', (episode_id, videohosting_id))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else ''

def update_upload_url(episode_id, videohosting_id, url):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    # Проверяем, есть ли уже запись для этого эпизода и хостинга
    cursor.execute('SELECT 1 FROM episode_uploads WHERE episode_id = ? AND videohosting_id = ?', (episode_id, videohosting_id))
    if cursor.fetchone():
        cursor.execute('UPDATE episode_uploads SET url = ? WHERE episode_id = ? AND videohosting_id = ?', (url, episode_id, videohosting_id))
    else:
        cursor.execute('INSERT INTO episode_uploads (episode_id, videohosting_id, is_uploaded, url) VALUES (?, ?, 0, ?)', (episode_id, videohosting_id, url))
    conn.commit()
    conn.close()

def toggle_upload(episode_id, videohosting_id, is_uploaded, url=''):
    """Установка статуса загрузки и опционально ссылки (Пункт 3 и 7)"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    if is_uploaded:
        cursor.execute('''
            INSERT INTO episode_uploads (episode_id, videohosting_id, is_uploaded, url) 
            VALUES (?, ?, 1, ?)
            ON CONFLICT(episode_id, videohosting_id) 
            DO UPDATE SET is_uploaded = 1
        ''', (episode_id, videohosting_id, url))
    else:
        cursor.execute('''
            UPDATE episode_uploads 
            SET is_uploaded = 0, url = '' 
            WHERE episode_id = ? AND videohosting_id = ?
        ''', (episode_id, videohosting_id))
    conn.commit()
    conn.close()

def add_videohosting(key, display_name):
    """Добавляет новый хостинг в БД. Возвращает True, если успешно, и False, если такой ключ уже есть."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    try:
        cursor.execute('INSERT INTO videohostings (key, display_name) VALUES (?, ?)', (key, display_name))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()

def delete_videohosting(hosting_id):
    """Удаляет хостинг и все связанные с ним галочки/ссылки (благодаря ON DELETE CASCADE)"""
    conn = sqlite3.connect(db_path)
    # Обязательно включаем внешние ключи, чтобы каскадное удаление сработало
    conn.execute("PRAGMA foreign_keys = ON;")
    cursor = conn.cursor()
    cursor.execute('DELETE FROM videohostings WHERE id = ?', (hosting_id,))
    conn.commit()
    conn.close()

def get_game_playlists(game_id):
    """Возвращает словарь { 'youtube': 'url', 'rutube': 'url' }"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT v.key, gp.playlist_url 
        FROM game_playlists gp
        JOIN videohostings v ON gp.videohosting_id = v.id
        WHERE gp.game_id = ?
    ''', (game_id,))
    playlists = {row[0]: row[1] for row in cursor.fetchall()}
    conn.close()
    return playlists

def update_game_playlists(game_id, playlists_dict):
    """Обновляет ссылки. playlists_dict = {'youtube': 'url', 'rutube': 'url'}"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    # Получаем id хостингов по их ключам
    cursor.execute('SELECT id, key FROM videohostings')
    hostings = {row[1]: row[0] for row in cursor.fetchall()}
    
    for key, url in playlists_dict.items():
        if key in hostings:
            h_id = hostings[key]
            # Используем UPSERT (вставка или обновление при конфликте ключей)
            cursor.execute('''
                INSERT INTO game_playlists (game_id, videohosting_id, playlist_url)
                VALUES (?, ?, ?)
                ON CONFLICT(game_id, videohosting_id) DO UPDATE SET playlist_url = ?
            ''', (game_id, h_id, url, url))
            
    conn.commit()
    conn.close()

# --- ФУНКЦИИ ДЛЯ ШОРТСОВ ---

def get_shorts(episode_id):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT id, number, file_size, duration, custom_title, tags, publish_date 
        FROM shorts WHERE episode_id = ? ORDER BY number
    ''', (episode_id,))
    shorts = cursor.fetchall()
    conn.close()
    return shorts

def add_short_to_db(episode_id, number, file_size="0", duration="0"):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO shorts (episode_id, number, file_size, duration) 
        VALUES (?, ?, ?, ?)
    ''', (episode_id, number, file_size, duration))
    conn.commit()
    conn.close()

def update_short_field(short_id, field, value):
    """Универсальная функция для обновления текстовых полей шортса"""
    allowed_fields = ['custom_title', 'tags', 'publish_date']
    if field in allowed_fields:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute(f'UPDATE shorts SET {field} = ? WHERE id = ?', (value, short_id))
        conn.commit()
        conn.close()

def get_short_uploads(short_id):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('SELECT videohosting_id, is_uploaded, url FROM shorts_uploads WHERE short_id = ?', (short_id,))
    uploads = cursor.fetchall()
    conn.close()
    return uploads

def update_short_upload_status(short_id, hosting_id, status):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    if status == 1:
        # Используем правильное имя колонки: videohosting_id
        cursor.execute('SELECT 1 FROM shorts_uploads WHERE short_id = ? AND videohosting_id = ?', (short_id, hosting_id))
        if not cursor.fetchone():
            cursor.execute('INSERT INTO shorts_uploads (short_id, videohosting_id, url) VALUES (?, ?, "")', (short_id, hosting_id))
    else:
        cursor.execute('DELETE FROM shorts_uploads WHERE short_id = ? AND videohosting_id = ?', (short_id, hosting_id))
        
    conn.commit()
    conn.close()

def update_short_url(short_id, hosting_id, url):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    cursor.execute('SELECT 1 FROM shorts_uploads WHERE short_id = ? AND videohosting_id = ?', (short_id, hosting_id))
    if cursor.fetchone():
        cursor.execute('UPDATE shorts_uploads SET url = ? WHERE short_id = ? AND videohosting_id = ?', (url, short_id, hosting_id))
    else:
        cursor.execute('INSERT INTO shorts_uploads (short_id, videohosting_id, url) VALUES (?, ?, ?)', (short_id, hosting_id, url))
        
    conn.commit()
    conn.close()

def delete_game_full(game_id):
    """Удаление игры за 4 плоских запроса без N+1 и сирот в episode_uploads"""
    with get_connection() as conn:
        cursor = conn.cursor()
        
        # Чистим таблицы шортсов (т.к. в текущей схеме у них нет ON DELETE CASCADE)
        cursor.execute('''
            DELETE FROM shorts_uploads 
            WHERE short_id IN (
                SELECT s.id FROM shorts s
                JOIN episodes e ON s.episode_id = e.id
                WHERE e.game_id = ?
            )
        ''', (game_id,))
        
        cursor.execute('''
            DELETE FROM shorts 
            WHERE episode_id IN (SELECT id FROM episodes WHERE game_id = ?)
        ''', (game_id,))
        
        # episode_uploads и game_playlists снесутся сами каскадом благодаря PRAGMA foreign_keys = ON
        cursor.execute('DELETE FROM games WHERE id = ?', (game_id,))

def check_unpublished_shorts(game_id):
    # Проверяем наличие неопубликованных шортсов
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute('''
            SELECT COUNT(*) FROM shorts s
            LEFT JOIN shorts_uploads su ON s.id = su.short_id
            WHERE s.episode_id IN (SELECT id FROM episodes WHERE game_id = ?)
            AND (su.is_uploaded = 0 OR su.is_uploaded IS NULL)
        ''', (game_id,))
        unpublished_shorts = cursor.fetchone()[0]
        conn.close()
        return unpublished_shorts

def get_all_episodes_for_schedule():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT e.id, g.name, g.folder_path, e.number, e.title, e.publish_date
            FROM episodes e
            JOIN games g ON e.game_id = g.id
            WHERE e.sources_deleted = 0
        ''')
        return cursor.fetchall()
    
def get_all_shorts_for_schedule():
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT s.id, g.name, e.number, s.number, s.custom_title, s.publish_date
            FROM shorts s
            JOIN episodes e ON s.episode_id = e.id
            JOIN games g ON e.game_id = g.id
            WHERE e.sources_deleted = 0
        ''')
        return cursor.fetchall()
    
def is_game_archived(game_id):
    """Проверяет, переведена ли игра в режим архива (исходники удалены, но игра оставлена)"""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    # 1. Считаем, сколько эпизодов у игры вообще в базе
    cursor.execute('SELECT COUNT(*) FROM episodes WHERE game_id = ?', (game_id,))
    total_episodes = cursor.fetchone()[0]
    
    # 2. Считаем, сколько из них живые (не удаленные)
    cursor.execute('SELECT COUNT(*) FROM episodes WHERE game_id = ? AND sources_deleted = 0', (game_id,))
    active_episodes = cursor.fetchone()[0]
    conn.close()
    
    # Если у игры еще вообще нет эпизодов (новая игра), она точно НЕ в архиве
    if total_episodes == 0:
        return False
        
    # Если эпизоды когда-то были, но живых больше не осталось — это архив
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
                    (new_path, game_id)
                )

def get_plugins_state() -> dict[str, dict]:
    """Возвращает словарь {plugin_id: {'is_enabled': bool, 'settings': dict}}."""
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
    """Регистрирует новый плагин в БД (если уже есть — не перезаписывает статус и настройки)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR IGNORE INTO plugins (plugin_id, is_enabled, is_builtin, file_path)
            VALUES (?, ?, ?, ?)
        ''', (plugin_id, int(is_enabled), int(is_builtin), file_path))


def set_plugin_enabled_db(plugin_id: str, is_enabled: bool):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE plugins SET is_enabled = ? WHERE plugin_id = ?",
            (int(is_enabled), plugin_id)
        )


def save_plugin_settings_db(plugin_id: str, settings: dict):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE plugins SET settings_json = ? WHERE plugin_id = ?",
            (json.dumps(settings, ensure_ascii=False), plugin_id)
        )


def delete_plugin_record(plugin_id: str):
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM plugins WHERE plugin_id = ?", (plugin_id,))
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM plugins WHERE plugin_id = ?", (plugin_id,))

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
]

def ensure_default_transcode_profiles():
    with get_connection() as conn:
        conn.executemany('''
            INSERT OR IGNORE INTO transcode_profiles
                (profile_key, name, mode, video_args_json, audio_args_json, filter_args_json,
                 is_builtin, sort_order, ext, hwaccel, description)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', [
            (k, n, m, json.dumps(v), json.dumps(a), json.dumps(f), b, o, e, h, d)
            for k, n, m, v, a, b, o, e, h, d, f in DEFAULT_TRANSCODE_PROFILES
        ])

def get_transcode_profiles() -> list[dict]:
    """Возвращает все профили транскодирования (стандартные + пользовательские)."""
    ensure_default_transcode_profiles()
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT profile_key, name, mode, video_args_json, audio_args_json, filter_args_json,
                   is_builtin, sort_order, ext, hwaccel, description
            FROM transcode_profiles
            ORDER BY sort_order ASC, rowid ASC
        ''')
        profiles = []
        for (key, name, mode, v_raw, a_raw, f_raw,
             is_builtin, order, ext, hwaccel, desc) in cursor.fetchall():
            profiles.append({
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
            })
        return profiles

def save_custom_transcode_profile(
    profile_key: str,
    name: str,
    video_args: list[str],
    audio_args: list[str],
    mode: str = "ffmpeg",
    sort_order: int = 200,
) -> None:
    """Создаёт или обновляет пользовательский профиль (стандартные защищены от перезаписи)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT is_builtin FROM transcode_profiles WHERE profile_key = ?", (profile_key,))
        row = cursor.fetchone()
        if row and row[0] == 1:
            raise PermissionError("Стандартные профили нельзя изменять.")

        cursor.execute('''
            INSERT INTO transcode_profiles
            (profile_key, name, mode, video_args_json, audio_args_json, is_builtin, sort_order)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(profile_key) DO UPDATE SET
                name = excluded.name,
                mode = excluded.mode,
                video_args_json = excluded.video_args_json,
                audio_args_json = excluded.audio_args_json,
                sort_order = excluded.sort_order
        ''', (
            profile_key,
            name,
            mode,
            json.dumps(video_args, ensure_ascii=False),
            json.dumps(audio_args, ensure_ascii=False),
            sort_order,
        ))

def delete_custom_transcode_profile(profile_key: str) -> None:
    """Удаляет пользовательский профиль (стандартные защищены)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM transcode_profiles WHERE profile_key = ? AND is_builtin = 0",
            (profile_key,)
        )

# Блок проверки: этот код выполнится только если запустить этот файл напрямую
if __name__ == "__main__":
    init_db()