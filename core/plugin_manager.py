import builtins
import logging
import os
import shutil
import types
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QDialog, QWidget
import database as db


# --- ЭТАЛОННЫЙ ПРИМЕР ПЛАГИНА (создаётся при первом запуске) ---

DEFAULT_EXAMPLE_PLUGIN = '''from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QLineEdit, QPushButton, QHBoxLayout, QMessageBox
)


class ExampleHelloPlugin(BasePlugin):
    plugin_id = "example_hello"
    version = "1.0.0"
    has_settings = True

    def __init__(self, ctx):
        super().__init__(ctx)
        self.name = self._t("plugin_example_name", "Пример: Hello World", "Example: Hello World")
        self.description = self._t(
            "plugin_example_desc",
            "Демонстрационный плагин с окном настроек и пунктом в контекстном меню серии.",
            "Demo plugin with a settings dialog and an episode context menu action.",
        )
        self.action_label = self._t(
            "plugin_example_action",
            "👋 Сказать Hello World",
            "👋 Say Hello World",
        )

    def _t(self, key: str, ru_text: str, en_text: str) -> str:
        translated = self.ctx.translate(key)
        if translated != key:
            return translated
        lang = self.ctx.config.get("language", "ru_ru")
        return ru_text if lang == "ru_ru" else en_text

    def on_enable(self) -> None:
        self.ctx.ui.add_episode_context_action(self.action_label, self._say_hello)

    def on_disable(self) -> None:
        self.ctx.ui.remove_episode_context_action(self.action_label)

    def _say_hello(self, ep_id: int, ep_folder: str) -> None:
        default_msg = self._t(
            "plugin_example_default_msg",
            "Hello World из плагина LPM!",
            "Hello World from LPM plugin!",
        )
        greeting = self.settings.get("greeting", default_msg)

        dlg = QDialog()
        dlg.setWindowTitle(self.name)
        dlg.resize(380, 140)
        layout = QVBoxLayout(dlg)

        lbl_ep = self._t("plugin_example_ep_id", "ID серии", "Episode ID")
        lbl_dir = self._t("plugin_example_folder", "Папка", "Folder")
        layout.addWidget(QLabel(f"<b>{greeting}</b><br><br>{lbl_ep}: {ep_id}<br>{lbl_dir}: {ep_folder}"))

        ok_btn = QPushButton(self._t("btn_ok", "ОК", "OK"))
        ok_btn.clicked.connect(dlg.accept)
        layout.addWidget(ok_btn)

        self.ctx.ui.show_dialog(dlg)

    def open_settings(self, parent=None) -> None:
        dlg = QDialog(parent)
        title_prefix = self._t("btn_plugin_settings", "Настройки", "Settings")
        dlg.setWindowTitle(f"{title_prefix} — {self.name}")
        dlg.resize(420, 140)
        layout = QVBoxLayout(dlg)

        layout.addWidget(QLabel(
            self._t("plugin_example_lbl_greeting", "Текст приветствия:", "Greeting text:")
        ))

        default_msg = self._t(
            "plugin_example_default_msg",
            "Hello World из плагина LPM!",
            "Hello World from LPM plugin!",
        )
        text_input = QLineEdit(self.settings.get("greeting", default_msg))
        layout.addWidget(text_input)

        btn_layout = QHBoxLayout()
        save_btn = QPushButton(self._t("btn_save", "Сохранить", "Save"))
        cancel_btn = QPushButton(self._t("btn_cancel", "Отмена", "Cancel"))
        save_btn.clicked.connect(dlg.accept)
        cancel_btn.clicked.connect(dlg.reject)

        btn_layout.addStretch()
        btn_layout.addWidget(save_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.settings["greeting"] = text_input.text().strip()
            self.save_settings()
            QMessageBox.information(
                parent,
                self.name,
                self._t(
                    "plugin_example_saved",
                    "Настройки плагина обновлены!",
                    "Plugin settings updated!",
                ),
            )
'''


# --- 1. ПЕСОЧНИЦА ФАЙЛОВОЙ СИСТЕМЫ И ИМПОРТОВ ---

class SandboxedFS:
    def __init__(self, allowed_roots: list[str | Path]):
        self._roots = [Path(r).resolve() for r in allowed_roots if r]

    def update_roots(self, allowed_roots: list[str | Path]) -> None:
        self._roots = [Path(r).resolve() for r in allowed_roots if r]

    def _validate(self, target: str | Path) -> Path:
        resolved = Path(target).resolve()
        if not any(resolved.is_relative_to(root) for root in self._roots):
            raise PermissionError(f"Песочница LPM: доступ к '{resolved}' запрещен!")
        return resolved

    def safe_open(self, file: str | Path, mode: str = "r", *args, **kwargs):
        return open(self._validate(file), mode, *args, **kwargs)

    def exists(self, path: str | Path) -> bool:
        return self._validate(path).exists()

    def is_dir(self, path: str | Path) -> bool:
        return self._validate(path).is_dir()

    def list_dir(self, path: str | Path) -> list[str]:
        p = self._validate(path)
        return [item.name for item in p.iterdir()] if p.is_dir() else []

    def read_text(self, path: str | Path, encoding: str = "utf-8") -> str:
        return self._validate(path).read_text(encoding=encoding)

    def write_text(self, path: str | Path, content: str, encoding: str = "utf-8") -> None:
        p = self._validate(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding=encoding)


_safe_os = types.ModuleType("os")
_safe_os.name, _safe_os.sep, _safe_os.linesep = os.name, os.sep, os.linesep
_safe_path = types.ModuleType("os.path")
for _attr in ("join", "split", "splitext", "basename", "dirname", "normpath"):
    setattr(_safe_path, _attr, getattr(os.path, _attr))
_safe_os.path = _safe_path

FORBIDDEN_MODULES = {
    "subprocess", "shutil", "sqlite3", "ctypes", "socket", "pathlib",
    "urllib", "http", "requests", "sys", "importlib", "database", "builtins"
}


def _make_guarded_import():
    orig_import = builtins.__import__

    def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        base = name.split(".")[0]
        if base in FORBIDDEN_MODULES:
            raise ImportError(f"Импорт '{name}' запрещен песочницей. Используйте self.ctx!")
        if name == "os":
            return _safe_os
        if name == "os.path":
            return _safe_path
        return orig_import(name, globals, locals, fromlist, level)

    return _guarded_import


# --- 2. ФАСАДЫ БД, СОБЫТИЙ И UI ---

class SafeDBFacade:
    """Белый список методов БД."""
    get_games = staticmethod(db.get_games)
    get_episodes = staticmethod(db.get_episodes)
    get_episode_metadata = staticmethod(db.get_episode_metadata)
    update_episode_metadata_full = staticmethod(db.update_episode_metadata_full)
    update_episode_title = staticmethod(db.update_episode_title)
    update_episode_publish_date = staticmethod(db.update_episode_publish_date)
    get_shorts = staticmethod(db.get_shorts)
    update_short_field = staticmethod(db.update_short_field)


class PluginEventBus(QObject):
    episode_added = pyqtSignal(int, str)      # ep_id, ep_folder
    episode_deleted = pyqtSignal(int)         # ep_id
    game_selected = pyqtSignal(int, str)      # game_id, game_folder


class PluginUIHooks:
    def __init__(self, main_window: QWidget):
        self._mw = main_window
        self.episode_ctx_actions: list[tuple[str, Callable[[int, str], None]]] = []
        self.short_ctx_actions: list[tuple[str, Callable[[int, int], None]]] = []
        self.game_ctx_actions: list[tuple[str, Callable[[int, str], None]]] = []

    def add_episode_context_action(self, label: str, callback: Callable[[int, str], None]) -> None:
        self.episode_ctx_actions.append((label, callback))

    def remove_episode_context_action(self, label: str) -> None:
        self.episode_ctx_actions = [item for item in self.episode_ctx_actions if item[0] != label]

    def add_short_context_action(self, label: str, callback: Callable[[int, int], None]) -> None:
        self.short_ctx_actions.append((label, callback))

    def remove_short_context_action(self, label: str) -> None:
        self.short_ctx_actions = [item for item in self.short_ctx_actions if item[0] != label]

    def add_game_context_action(self, label: str, callback: Callable[[int, str], None]) -> None:
        self.game_ctx_actions.append((label, callback))

    def remove_game_context_action(self, label: str) -> None:
        self.game_ctx_actions = [item for item in self.game_ctx_actions if item[0] != label]

    def show_dialog(self, dialog: QDialog) -> int:
        dialog.setParent(self._mw, dialog.windowFlags())
        return dialog.exec()


@dataclass
class AppContext:
    fs: SandboxedFS
    db: SafeDBFacade
    ui: PluginUIHooks
    events: PluginEventBus
    translate: Callable[[str], str]
    config: dict


class BasePlugin(ABC):
    plugin_id: str = ""
    name: str = ""
    version: str = "1.0"
    description: str = ""
    has_settings: bool = False

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.is_enabled: bool = False
        self.file_path: Path | None = None
        self.settings: dict = {}

    def save_settings(self) -> None:
        """Сохраняет словарь self.settings плагина в таблицу plugins в SQLite."""
        if self.plugin_id:
            db.save_plugin_settings_db(self.plugin_id, self.settings)

    @abstractmethod
    def on_enable(self) -> None:
        pass

    def on_disable(self) -> None:
        pass

    def open_settings(self, parent: QWidget | None = None) -> None:
        pass


# --- 3. ЗАГРУЗЧИК И МЕНЕДЖЕР ПЛАГИНОВ ---

class PluginManager:
    def __init__(self, ctx: AppContext, user_data_dir: str | Path):
        self.ctx = ctx
        self.plugins_dir = Path(user_data_dir) / "plugins"
        self.plugins: dict[str, BasePlugin] = {}

    def _ensure_plugins_dir(self) -> None:
        """Если папки plugins в Моих документах ещё нет — создаёт её и кладёт пример плагина."""
        if not self.plugins_dir.exists():
            self.plugins_dir.mkdir(parents=True, exist_ok=True)
            example_path = self.plugins_dir / "example_hello.py"
            example_path.write_text(DEFAULT_EXAMPLE_PLUGIN.strip() + "\n", encoding="utf-8")

    def discover_and_load(self) -> None:
        self.plugins.clear()
        self._ensure_plugins_dir()
        db_state = db.get_plugins_state()

        for item in sorted(self.plugins_dir.iterdir()):
            if item.is_file() and item.suffix == ".py" and not item.name.startswith("_"):
                self._load_file(item, db_state=db_state, raise_errors=False)

    def _load_file(
        self,
        path: Path,
        db_state: dict[str, dict],
        raise_errors: bool = False
    ) -> BasePlugin | None:
        mod_name = f"lpm_plugin_{path.stem}"
        try:
            code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
            custom_builtins = builtins.__dict__.copy()
            custom_builtins["__import__"] = _make_guarded_import()

            mod = types.ModuleType(mod_name)
            mod.__file__ = str(path)
            mod.__builtins__ = custom_builtins
            mod.BasePlugin = BasePlugin

            exec(code, mod.__dict__)

            plugin_cls = next(
                (
                    v for v in vars(mod).values()
                    if isinstance(v, type) and issubclass(v, BasePlugin) and v is not BasePlugin
                ),
                None,
            )
            if not plugin_cls:
                return None

            pid = plugin_cls.plugin_id or path.stem
            if pid in self.plugins:
                logging.warning(f"Плагин с ID '{pid}' ({path.name}) уже зарегистрирован, пропуск.")
                return None

            instance = plugin_cls(self.ctx)
            instance.plugin_id = pid
            instance.file_path = path

            saved = db_state.get(pid)
            if saved is None:
                should_enable = True
                instance.settings = {}
                db.upsert_plugin_record(pid, True, False, str(path))
            else:
                should_enable = saved["is_enabled"]
                instance.settings = dict(saved["settings"])

            if should_enable:
                instance.on_enable()
                instance.is_enabled = True

            self.plugins[pid] = instance
            logging.info(f"[PLUGINS] Загружен плагин: {instance.name} v{instance.version} ({pid})")
            return instance

        except Exception as e:
            logging.error(f"Сбой загрузки плагина {path.name}: {e}", exc_info=True)
            if raise_errors:
                raise
            return None

    def set_plugin_enabled(self, pid: str, enabled: bool) -> None:
        plugin = self.plugins.get(pid)
        if not plugin or plugin.is_enabled == enabled:
            return
        if enabled:
            plugin.on_enable()
            plugin.is_enabled = True
        else:
            plugin.on_disable()
            plugin.is_enabled = False
        db.set_plugin_enabled_db(pid, enabled)

    def install_plugin(self, source_py_path: str | Path) -> BasePlugin:
        """Копирует .py файл в папку plugins в Моих документах, регистрирует в БД и загружает."""
        src = Path(source_py_path)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        dest = self.plugins_dir / src.name
        if dest.exists():
            raise FileExistsError(f"Файл '{src.name}' уже существует в папке плагинов.")
        shutil.copy2(src, dest)
        try:
            plugin = self._load_file(dest, db_state={}, raise_errors=True)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        if not plugin:
            dest.unlink(missing_ok=True)
            raise ValueError("Выбранный файл не содержит корректного класса наследника BasePlugin.")
        return plugin

    def uninstall_plugin(self, pid: str) -> None:
        """Выключает плагин, удаляет запись из БД и .py файл из папки plugins."""
        plugin = self.plugins.get(pid)
        if not plugin:
            return
        if plugin.is_enabled:
            plugin.on_disable()
        if plugin.file_path and plugin.file_path.exists():
            plugin.file_path.unlink(missing_ok=True)
        db.delete_plugin_record(pid)
        del self.plugins[pid]