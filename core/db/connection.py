import os
import sqlite3
from contextlib import contextmanager

DOCUMENTS_DIR = os.path.join(os.path.expanduser("~"), "Documents")
_CUSTOM_DATA_DIR = os.environ.get("LPM_DATA_DIR", "").strip()
IS_SANDBOX = bool(_CUSTOM_DATA_DIR)
APP_DATA_DIR = (
    os.path.abspath(_CUSTOM_DATA_DIR)
    if IS_SANDBOX
    else os.path.join(DOCUMENTS_DIR, "LetsPlayManager")
)
os.makedirs(APP_DATA_DIR, exist_ok=True)

db_path = os.path.join(APP_DATA_DIR, "letsplay.db")


def get_db_path() -> str:
    return db_path


def set_db_filename(filename: str) -> None:
    """Принимает имя файла БД (например letsplay_123.db) и строит полный путь в APP_DATA_DIR."""
    global db_path
    db_path = os.path.join(APP_DATA_DIR, filename)


@contextmanager
def get_connection(target_path: str | None = None):
    """Контекстный менеджер: включает FK, коммитит транзакцию и гарантированно закрывает коннект."""
    conn = sqlite3.connect(target_path or db_path)
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()