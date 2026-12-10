import logging
from dataclasses import dataclass
from typing import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWidgets import QWidget


@dataclass
class _ShortcutEntry:
    action_id: str
    key_seq: str
    callback: Callable[[], None] | None
    locked: bool
    label: str
    source: str
    shortcut: QShortcut | None = None
    action: QAction | None = None


class HotkeyManager:
    """Централизованный менеджер горячих клавиш приложения и плагинов."""

    def __init__(self, parent: QWidget):
        self._parent = parent
        self._entries: dict[str, _ShortcutEntry] = {}

    @staticmethod
    def normalize(key_seq: str) -> str:
        """Приводит сочетание клавиш к единому виду (например, 'ctrl+d' -> 'Ctrl+D')."""
        raw = (key_seq or "").strip()
        if not raw:
            return ""
        seq = QKeySequence(raw)
        return seq.toString(QKeySequence.SequenceFormat.PortableText)

    def find_conflict(self, key_seq: str, exclude_id: str = "") -> str | None:
        """Возвращает читаемое описание владельца, если сочетание уже занято, иначе None."""
        norm = self.normalize(key_seq)
        if not norm:
            return None
        for aid, entry in self._entries.items():
            if aid != exclude_id and entry.key_seq and entry.key_seq == norm:
                title = entry.label or aid
                return f"{title} [{entry.source}]" if entry.source else title
        return None

    def _create_qt_shortcut(self, norm_seq: str, callback: Callable[[], None]) -> QShortcut | None:
        if not norm_seq:
            return None
        sc = QShortcut(QKeySequence(norm_seq), self._parent)
        sc.setContext(Qt.ShortcutContext.WindowShortcut)
        sc.activated.connect(callback)
        return sc

    def _destroy_qt_shortcut(self, entry: _ShortcutEntry) -> None:
        if entry.shortcut is not None:
            entry.shortcut.setEnabled(False)
            entry.shortcut.setParent(None)
            entry.shortcut.deleteLater()
            entry.shortcut = None

    def register_action(
        self,
        action_id: str,
        action: QAction,
        key_seq: str,
        label: str = "",
        source: str = "LPM",
    ) -> bool:
        """Привязывает зашитый хоткей к пункту меню QAction (с поддержкой пересоздания меню)."""
        if not action_id or action is None:
            return False

        norm = self.normalize(key_seq)
        conflict = self.find_conflict(norm, exclude_id=action_id)
        if conflict is not None:
            logging.warning(
                f"[HOTKEYS] Конфликт хоткея '{norm}' для '{action_id}': "
                f"уже занят '{conflict}'."
            )
            return False

        existing = self._entries.get(action_id)
        if existing:
            self._destroy_qt_shortcut(existing)

        action.setShortcut(QKeySequence(norm) if norm else QKeySequence())
        action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)

        clean_label = (label or action.text()).replace("&", "").strip()
        self._entries[action_id] = _ShortcutEntry(
            action_id=action_id,
            key_seq=norm,
            callback=None,
            locked=True,
            label=clean_label,
            source=source or "LPM",
            shortcut=None,
            action=action,
        )
        return True

    def register(
        self,
        action_id: str,
        key_seq: str,
        callback: Callable[[], None],
        locked: bool = False,
        label: str = "",
        source: str = "Plugin",
    ) -> bool:
        """Регистрирует хоткей через QShortcut. Возвращает False при конфликте."""
        if not action_id:
            return False

        existing = self._entries.get(action_id)
        if existing and existing.locked:
            logging.warning(f"[HOTKEYS] Попытка перезаписать защищённый хоткей '{action_id}'.")
            return False

        norm = self.normalize(key_seq)
        conflict = self.find_conflict(norm, exclude_id=action_id)
        if conflict is not None:
            logging.warning(
                f"[HOTKEYS] Конфликт хоткея '{norm}' для '{action_id}': "
                f"уже занят '{conflict}'."
            )
            return False

        if existing:
            self._destroy_qt_shortcut(existing)

        sc = self._create_qt_shortcut(norm, callback)
        self._entries[action_id] = _ShortcutEntry(
            action_id=action_id,
            key_seq=norm,
            callback=callback,
            locked=locked,
            label=(label or action_id).strip(),
            source=(source or "Plugin").strip(),
            shortcut=sc,
            action=None,
        )
        return True

    def update(self, action_id: str, new_key_seq: str, label: str | None = None) -> bool:
        """Обновляет сочетание клавиш для уже зарегистрированного (не locked) действия."""
        entry = self._entries.get(action_id)
        if not entry or entry.locked:
            return False

        norm = self.normalize(new_key_seq)
        conflict = self.find_conflict(norm, exclude_id=action_id)
        if conflict is not None:
            logging.warning(
                f"[HOTKEYS] Не удалось обновить '{action_id}' на '{norm}': "
                f"занято '{conflict}'."
            )
            return False

        self._destroy_qt_shortcut(entry)
        entry.key_seq = norm
        if label is not None:
            entry.label = label.strip()
        if entry.callback is not None:
            entry.shortcut = self._create_qt_shortcut(norm, entry.callback)
        return True

    def unregister(self, action_id: str) -> None:
        """Удаляет незащищённый хоткей (вызывается при отключении плагина)."""
        entry = self._entries.get(action_id)
        if not entry or entry.locked:
            return
        self._destroy_qt_shortcut(entry)
        del self._entries[action_id]

    def get_all_shortcuts(self) -> list[dict]:
        """Возвращает список всех зарегистрированных сочетаний для отображения в справке."""
        result = []
        for entry in self._entries.values():
            if not entry.key_seq:
                continue
            result.append({
                "action_id": entry.action_id,
                "key_seq": entry.key_seq,
                "label": entry.label or entry.action_id,
                "source": entry.source,
                "locked": entry.locked,
            })
        result.sort(key=lambda item: (0 if item["locked"] else 1, item["source"].lower(), item["label"].lower()))
        return result