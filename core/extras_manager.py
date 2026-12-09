import os
import re
import sys
import json
import shutil
import logging
import platform
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from core.config import BASE_DIR, get_current_language


def get_extras_dir() -> str:
    """Возвращает путь к папке extras рядом с .exe или в корне проекта."""
    if getattr(sys, "frozen", False):
        base_path = os.path.dirname(sys.executable)
    else:
        base_path = BASE_DIR
    return os.path.join(base_path, "extras")


def _normalize_lang(code: str) -> str:
    return (code or "").strip().lower().replace("-", "_")


@dataclass
class ExtraTool:
    app_id: str                  # "obs" (часть до первого _)
    folder_name: str             # "obs_markers"
    folder_path: str             # полный путь к папке утилиты
    name: str                    # красивое имя из meta.json или folder_name
    version: str = "1.0.0"
    files: List[str] = field(default_factory=list)
    readme_map: Dict[str, str] = field(default_factory=dict)

    def get_readme(self, lang_code: Optional[str] = None) -> str:
        """Возвращает описание на текущем языке, иначе на английском."""
        if not self.readme_map:
            return ""

        normalized = {_normalize_lang(k): v for k, v in self.readme_map.items()}
        target = _normalize_lang(lang_code or get_current_language())

        if target in normalized:
            return normalized[target]
        if "en_us" in normalized:
            return normalized["en_us"]
        if "en" in normalized:
            return normalized["en"]
        # Если английского вдруг нет — берем первый доступный
        return next(iter(normalized.values()), "")


def scan_extras() -> Dict[str, List[ExtraTool]]:
    """
    Сканирует папку extras/ и группирует утилиты по программам.
    Формат имени подпапки: <program>_<tool_name> (например, obs_markers).
    """
    extras_dir = get_extras_dir()
    grouped: Dict[str, List[ExtraTool]] = {}

    if not os.path.isdir(extras_dir):
        logging.info(f"Папка extras не найдена: {extras_dir}")
        return grouped

    for entry in sorted(os.listdir(extras_dir)):
        full_path = os.path.join(extras_dir, entry)
        if not os.path.isdir(full_path):
            continue

        if "_" in entry:
            app_id, _tool_part = entry.split("_", 1)
        else:
            app_id = "other"

        app_key = app_id.upper() if len(app_id) <= 3 else app_id.capitalize()

        meta_path = os.path.join(full_path, "meta.json")
        name = entry
        version = "—"
        files: List[str] = []
        readme_map: Dict[str, str] = {}

        if os.path.isfile(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                name = meta.get("name") or entry
                version = str(meta.get("version") or "—")
                files = meta.get("files") if isinstance(meta.get("files"), list) else []
                if isinstance(meta.get("readme"), dict):
                    readme_map = meta["readme"]
            except Exception as e:
                logging.error(f"Ошибка чтения {meta_path}: {e}")

        # Если files не указаны в meta.json — берем все файлы кроме meta.json и readme*
        if not files:
            files = [
                f for f in os.listdir(full_path)
                if os.path.isfile(os.path.join(full_path, f))
                and f.lower() != "meta.json"
                and not f.lower().startswith("readme")
            ]

        tool = ExtraTool(
            app_id=app_id.lower(),
            folder_name=entry,
            folder_path=full_path,
            name=name,
            version=version,
            files=files,
            readme_map=readme_map,
        )
        grouped.setdefault(app_key, []).append(tool)

    return grouped


# --- ПОИСК И УСТАНОВКА ДЛЯ OBS ---

OBS_SCRIPTS_REL = os.path.join("data", "obs-plugins", "frontend-tools", "scripts")


def _get_steam_library_paths() -> List[str]:
    """Ищет пути к библиотекам Steam (включая дополнительные диски через libraryfolders.vdf)."""
    candidates: List[str] = []
    system = platform.system()

    if system == "Windows":
        steam_roots = [
            r"C:\Program Files (x86)\Steam",
            r"C:\Program Files\Steam",
        ]
        try:
            import winreg
            for hive, subkey in [
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
            ]:
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, "SteamPath")
                        if val:
                            steam_roots.append(os.path.normpath(val))
                except OSError:
                    continue
        except ImportError:
            pass
    else:
        home = os.path.expanduser("~")
        steam_roots = [
            os.path.join(home, ".local", "share", "Steam"),
            os.path.join(home, ".steam", "steam"),
            os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".local", "share", "Steam"),
        ]

    seen = set()
    for root in steam_roots:
        if not os.path.isdir(root):
            continue
        norm_root = os.path.normpath(root)
        if norm_root not in seen:
            seen.add(norm_root)
            candidates.append(norm_root)

        vdf_path = os.path.join(norm_root, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf_path):
            try:
                with open(vdf_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                for match in re.findall(r'"path"\s+"([^"]+)"', content):
                    lib_path = os.path.normpath(match.replace("\\\\", "\\"))
                    if os.path.isdir(lib_path) and lib_path not in seen:
                        seen.add(lib_path)
                        candidates.append(lib_path)
            except OSError:
                pass

    return candidates


def find_obs_scripts_dir() -> Optional[str]:
    """
    Ищет папку скриптов OBS Studio:
    1. Стандартные пути (и реестр Windows)
    2. Установка через Steam (включая доп. библиотеки)
    Возвращает путь к папке scripts или None.
    """
    obs_roots: List[str] = []
    system = platform.system()

    # 1. Стандартные пути
    if system == "Windows":
        obs_roots.extend([
            r"C:\Program Files\obs-studio",
            r"C:\Program Files (x86)\obs-studio",
        ])
        try:
            import winreg
            for subkey in [r"SOFTWARE\OBS Studio", r"SOFTWARE\WOW6432Node\OBS Studio"]:
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, "")
                        if val:
                            obs_roots.insert(0, os.path.normpath(val))
                except OSError:
                    continue
        except ImportError:
            pass
    else:
        linux_direct = [
            "/usr/share/obs/obs-plugins/frontend-tools/scripts",
            "/usr/local/share/obs/obs-plugins/frontend-tools/scripts",
            "/var/lib/flatpak/app/com.obsproject.Studio/current/active/files/share/obs/obs-plugins/frontend-tools/scripts",
            os.path.expanduser("~/.local/share/flatpak/app/com.obsproject.Studio/current/active/files/share/obs/obs-plugins/frontend-tools/scripts"),
        ]
        for path in linux_direct:
            if os.path.isdir(path):
                return path

    # 2. Пути Steam
    for steam_lib in _get_steam_library_paths():
        obs_roots.append(os.path.join(steam_lib, "steamapps", "common", "OBS Studio"))

    # Проверяем собранные корни OBS
    for root in obs_roots:
        scripts_dir = os.path.join(root, OBS_SCRIPTS_REL)
        if os.path.isdir(scripts_dir):
            return scripts_dir

    return None


def resolve_obs_target_dir(selected_path: str) -> Optional[str]:
    """
    Если пользователь выбрал корень OBS Studio — возвращает подпапку scripts.
    Иначе использует выбранную папку напрямую.
    """
    if not selected_path:
        return None

    selected_path = os.path.normpath(selected_path)
    if not os.path.isdir(selected_path):
        return None

    candidate = os.path.join(selected_path, OBS_SCRIPTS_REL)
    if os.path.isdir(candidate):
        return candidate
    return selected_path


def install_tool_files(tool: ExtraTool, target_dir: str) -> Tuple[str, str]:
    """
    Копирует файлы утилиты в target_dir с проверкой размера до и после записи.
    Возвращает кортеж (status, detail):
      - ("ok", target_dir)
      - ("permission_error", target_dir)
      - ("empty_source", rel_file)
      - ("no_files", "")
      - ("error", str(exception))
    """
    if not tool.files:
        return "no_files", ""

    try:
        os.makedirs(target_dir, exist_ok=True)
        for rel_file in tool.files:
            src = os.path.join(tool.folder_path, rel_file)
            if not os.path.isfile(src):
                return "error", f"File not found: {src}"

            src_size = os.path.getsize(src)
            if src_size == 0:
                logging.error(f"Исходный файл пустой (0 байт): {src}")
                return "empty_source", src

            dst = os.path.join(target_dir, os.path.basename(rel_file))
            with open(src, "rb") as f_src:
                data = f_src.read()

            with open(dst, "wb") as f_dst:
                f_dst.write(data)
                f_dst.flush()
                os.fsync(f_dst.fileno())

            dst_size = os.path.getsize(dst)
            if dst_size != src_size:
                logging.error(
                    f"Несовпадение размера после копирования: src={src_size}, dst={dst_size} ({dst})"
                )
                try:
                    os.remove(dst)
                except OSError:
                    pass
                return "error", f"Write verification failed ({dst_size}/{src_size} bytes)"

        return "ok", target_dir
    except PermissionError:
        logging.warning(f"Нет прав на запись в {target_dir} при установке {tool.folder_name}")
        return "permission_error", target_dir
    except Exception as e:
        logging.error(f"Ошибка установки {tool.folder_name} в {target_dir}: {e}")
        return "error", str(e)
