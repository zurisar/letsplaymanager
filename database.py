"""
Фасад обратной совместимости для пакета core.db.
Все новые модули могут импортировать функции напрямую из core.db.*,
существующие импорты `from database import ...` продолжают работать без изменений.
"""

from core.db import *  # noqa: F401, F403
from core.db import connection as _db_connection


def __getattr__(name: str):
    # Гарантирует, что `database.db_path` всегда возвращает актуальный путь после set_db_filename()
    if name == "db_path":
        return _db_connection.get_db_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    init_db()