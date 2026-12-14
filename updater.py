import sqlite3
import logging

def _ver(value: str) -> tuple[int, ...]:
    """Версия в сравниваемый кортеж: "0.9.0-rc1" -> (0, 9, 0)."""
    base = str(value or "0").split("-", 1)[0]
    parts = []
    for chunk in base.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)

# profile_key -> метаданные встроенного профиля (пользовательские сюда не попадают)
BUILTIN_PROFILE_META = {
    "move_only":  {"sort_order": 10, "ext": "",     "hwaccel": "none",  "description": "profile_move_only_desc"},
    "remux":      {"sort_order": 20, "ext": "",     "hwaccel": "none",  "description": "profile_remux_desc"},
    "amf_hevc":   {"sort_order": 30, "ext": ".mp4", "hwaccel": "amf",   "description": "profile_amf_hevc_desc"},
    "amf_h264":   {"sort_order": 35, "ext": ".mp4", "hwaccel": "amf",   "description": "profile_amf_h264_desc"},
    "nvenc_hevc": {"sort_order": 40, "ext": ".mp4", "hwaccel": "nvenc", "description": "profile_nvenc_hevc_desc"},
    "nvenc_h264": {"sort_order": 45, "ext": ".mp4", "hwaccel": "nvenc", "description": "profile_nvenc_h264_desc"},
    "vaapi_hevc": {"sort_order": 50, "ext": ".mp4", "hwaccel": "vaapi", "description": "profile_vaapi_hevc_desc"},
    "vaapi_h264": {"sort_order": 55, "ext": ".mp4", "hwaccel": "vaapi", "description": "profile_vaapi_h264_desc"},
    "cpu_x264":   {"sort_order": 60, "ext": ".mp4", "hwaccel": "none",  "description": "profile_cpu_x264_desc"},
    "cpu_x265":   {"sort_order": 65, "ext": ".mp4", "hwaccel": "none",  "description": "profile_cpu_x265_desc"},
}

def apply_migrations(db_path, old_version, new_version):
    """
    Применяет миграции к базе данных в зависимости от версии.
    """
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    try:
        # --- МИГРАЦИЯ ДО ВЕРСИИ 0.3 ---
        if _ver(old_version) < _ver("0.3"):
            logging.info(f"Запуск обновления БД: с {old_version} до 0.3...")
            
            # Получаем список существующих колонок в таблице games
            cursor.execute("PRAGMA table_info(games)")
            columns = [row[1] for row in cursor.fetchall()]
            
            # Добавляем новые колонки, если их еще нет (Пункт 2 из ваших задач)
            if "ai_url" not in columns:
                cursor.execute("ALTER TABLE games ADD COLUMN ai_url TEXT DEFAULT ''")
            if "steam_id" not in columns:
                cursor.execute("ALTER TABLE games ADD COLUMN steam_id TEXT DEFAULT ''")
            if "release_date" not in columns:
                cursor.execute("ALTER TABLE games ADD COLUMN release_date TEXT DEFAULT ''")
                
            conn.commit()
            logging.info("База данных успешно обновлена до версии 0.3")

        # --- МИГРАЦИЯ ДО ВЕРСИИ 0.4 ---
        if _ver(old_version) < _ver("0.4"):
            logging.info(f"Запуск обновления БД: с {old_version} до 0.4...")
            cursor.execute("PRAGMA table_info(episodes)")
            columns = [row[1] for row in cursor.fetchall()]
            if "publish_date" not in columns:
                cursor.execute("ALTER TABLE episodes ADD COLUMN publish_date TEXT DEFAULT ''")
            conn.commit()

        # --- МИГРАЦИЯ ДО ВЕРСИИ 0.5 (Шортсы) ---
        if _ver(old_version) < _ver("0.5"):
            logging.info(f"Запуск обновления БД: с {old_version} до 0.5 (Создание таблиц Shorts)...")
            # Просто вызываем init_db, так как мы добавили туда IF NOT EXISTS
            from database import init_db
            init_db()

        # --- МИГРАЦИЯ ДО ВЕРСИИ 0.7 (Шаблоны и метаданные) ---
        if _ver(old_version) < _ver("0.7"):
            logging.info(f"Запуск обновления БД: с {old_version} до 0.7...")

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
            
            # Проверяем колонки в games
            cursor.execute("PRAGMA table_info(games)")
            game_cols = [row[1] for row in cursor.fetchall()]
            if "desc_template" not in game_cols:
                cursor.execute("ALTER TABLE games ADD COLUMN desc_template TEXT DEFAULT ''")
            if "default_tags" not in game_cols:
                cursor.execute("ALTER TABLE games ADD COLUMN default_tags TEXT DEFAULT ''")
                
            # Проверяем колонки в episodes
            cursor.execute("PRAGMA table_info(episodes)")
            ep_cols = [row[1] for row in cursor.fetchall()]
            if "custom_title" not in ep_cols:
                cursor.execute("ALTER TABLE episodes ADD COLUMN custom_title TEXT DEFAULT ''")
            if "custom_desc" not in ep_cols:
                cursor.execute("ALTER TABLE episodes ADD COLUMN custom_desc TEXT DEFAULT ''")
            if "timecodes" not in ep_cols:
                cursor.execute("ALTER TABLE episodes ADD COLUMN timecodes TEXT DEFAULT ''")
            if "custom_tags" not in ep_cols:
                cursor.execute("ALTER TABLE episodes ADD COLUMN custom_tags TEXT DEFAULT ''")

            # Удаление временного столбца playlist_link (для локальной базы)
            try:
                cursor.execute("PRAGMA table_info(games)")
                game_cols = [row[1] for row in cursor.fetchall()]
                if "playlist_link" in game_cols:
                    cursor.execute("ALTER TABLE games DROP COLUMN playlist_link")
                    logging.info("Столбец playlist_link успешно удален.")
            except Exception as e:
                logging.warning(f"Пропуск удаления playlist_link: {e}")
                
            conn.commit()
            logging.info("База данных успешно обновлена до версии 0.7")

        # --- МИГРАЦИЯ ДО ВЕРСИИ 0.9 (Профили кодирования, Transcoder 2.0, схема 0.9/1.0) ---
        if _ver(old_version) < _ver("0.9"):
            logging.info(f"Запуск обновления БД: с {old_version} до 0.9...")

            # Гарантируем наличие всех таблиц, не создавая вложенный коннект с блокировкой
            conn.commit()
            from core.db.schema import init_db
            init_db(target_path=db_path)

            cursor.execute("PRAGMA table_info(transcode_profiles)")
            prof_cols = [row[1] for row in cursor.fetchall()]

            if prof_cols:
                if "ext" not in prof_cols:
                    cursor.execute("ALTER TABLE transcode_profiles ADD COLUMN ext TEXT DEFAULT ''")
                if "hwaccel" not in prof_cols:
                    cursor.execute("ALTER TABLE transcode_profiles ADD COLUMN hwaccel TEXT DEFAULT 'none'")
                if "description" not in prof_cols:
                    cursor.execute("ALTER TABLE transcode_profiles ADD COLUMN description TEXT DEFAULT ''")
                if "filter_args_json" not in prof_cols:
                    cursor.execute(
                        "ALTER TABLE transcode_profiles "
                        "ADD COLUMN filter_args_json TEXT NOT NULL DEFAULT '[]'"
                    )

                for key, meta in BUILTIN_PROFILE_META.items():
                    cursor.execute(
                        "UPDATE transcode_profiles "
                        "   SET sort_order = ?, ext = ?, hwaccel = ?, description = ? "
                        " WHERE profile_key = ? AND is_builtin = 1",
                        (meta["sort_order"], meta["ext"], meta["hwaccel"],
                         meta["description"], key),
                    )

            conn.commit()
            logging.info("База данных успешно обновлена до версии 0.9")

        # Идемпотентная доводка схемы (безопасна для любых версий, включая dev-БД 0.9.x)
        from core.db.schema import ensure_schema_migrations
        ensure_schema_migrations(conn)
        conn.commit()
            
    except Exception as e:
        logging.error(f"Критическая ошибка при обновлении БД: {e}")
        conn.rollback() # Откатываем изменения в случае сбоя
    finally:
        conn.close()