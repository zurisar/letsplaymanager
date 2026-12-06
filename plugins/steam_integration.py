import logging
import os

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QLineEdit, QPushButton


class SteamCapsuleWorker(QThread):
    """Фоновая загрузка обложки (header_image) через безопасную прослойку ctx.net."""

    capsule_downloaded = pyqtSignal(int, str)  # game_id, local_img_path

    def __init__(self, ctx, game_id: int, steam_id: str, target_folder: str):
        super().__init__()
        self.ctx = ctx
        self.game_id = game_id
        self.steam_id = steam_id
        self.target_folder = target_folder

    def run(self) -> None:
        api_url = f"https://store.steampowered.com/api/appdetails?appids={self.steam_id}"
        try:
            payload = self.ctx.net.get_json(api_url, timeout=8)
            app_entry = payload.get(str(self.steam_id)) if isinstance(payload, dict) else None
            if not app_entry or not app_entry.get("success"):
                logging.warning(f"[SteamPlugin] Steam API не нашёл игру с AppID {self.steam_id}")
                return

            img_url = app_entry.get("data", {}).get("header_image")
            if not img_url:
                logging.warning(f"[SteamPlugin] У AppID {self.steam_id} отсутствует header_image")
                return

            img_path = os.path.join(self.target_folder, "steam_capsule.jpg")
            self.ctx.net.download_file(img_url, img_path, timeout=10)
            logging.info(f"[SteamPlugin] Обложка Steam успешно скачана: {img_path}")
            self.capsule_downloaded.emit(self.game_id, img_path)
        except Exception as e:
            logging.error(f"[SteamPlugin] Ошибка при загрузке капсулы для AppID {self.steam_id}: {e}")


class SteamIntegrationPlugin(BasePlugin):
    plugin_id = "steam_integration"
    version = "1.0.0"
    has_settings = False
    supported_modes = ["gaming"]

    def __init__(self, ctx):
        super().__init__(ctx)
        self.name = self._t("plugin_steam_name", "Интеграция со Steam", "Steam Integration")
        self.description = self._t(
            "plugin_steam_desc",
            "Добавляет поле Steam AppID, загрузку обложки (capsule) и кнопки запуска/магазина Steam.",
            "Adds Steam AppID input, automatic capsule cover download, and Steam Store / Launch buttons.",
        )
        self._workers: list[SteamCapsuleWorker] = []

    def _t(self, key: str, ru_text: str, en_text: str) -> str:
        translated = self.ctx.translate(key)
        if translated != key:
            return translated
        lang = self.ctx.config.get("language", "ru_ru")
        return ru_text if lang == "ru_ru" else en_text

    def on_enable(self) -> None:
        pass

    def on_disable(self) -> None:
        pass

    # --- Вспомогательные методы ---

    def _get_steam_id(self, game_data: dict) -> str:
        """Читает steam_id из extra_data с фоллбэком на старую колонку games.steam_id."""
        if not game_data:
            return ""

        game_id = game_data.get("id")
        if game_id is not None:
            extra = self.get_game_extra(game_id)
            if "steam_id" in extra:
                return str(extra["steam_id"] or "").strip()

        return str(game_data.get("steam_id") or "").strip()

    def _start_capsule_download(self, game_id: int, steam_id: str, folder: str) -> None:
        worker = SteamCapsuleWorker(self.ctx, game_id, steam_id, folder)
        worker.capsule_downloaded.connect(self._on_capsule_downloaded)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._workers.append(worker)
        worker.start()

    def _on_capsule_downloaded(self, game_id: int, img_path: str) -> None:
        try:
            self.ctx.db.update_game_cover(game_id, img_path)
        except Exception as e:
            logging.error(f"[SteamPlugin] Не удалось обновить cover_path в БД: {e}")

    def _cleanup_worker(self, worker: SteamCapsuleWorker) -> None:
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()

    # --- Хуки расширения UI и шаблонов ---

    def on_game_dialog_init(self, dialog, game_data: dict) -> None:
        current_steam_id = self._get_steam_id(game_data)

        steam_input = QLineEdit(current_steam_id)
        steam_input.setPlaceholderText(
            self._t("placeholder_steam_id", "Например: 1091500", "e.g., 1091500")
        )
        dialog.add_general_field(
            self._t("lbl_steam_id", "Steam AppID:", "Steam AppID:"),
            steam_input,
        )

        if not hasattr(dialog, "_plugin_widgets"):
            dialog._plugin_widgets = {}
        dialog._plugin_widgets[self.plugin_id] = steam_input

    def on_game_saved(self, game_id: int, game_data: dict, dialog) -> None:
        plugin_widgets = getattr(dialog, "_plugin_widgets", {})
        steam_input = plugin_widgets.get(self.plugin_id)
        if steam_input is None:
            return

        new_steam_id = steam_input.text().strip()
        old_steam_id = self._get_steam_id(game_data)

        self.set_game_extra(game_id, {"steam_id": new_steam_id})

        folder = game_data.get("path") or game_data.get("folder") or ""
        if new_steam_id and folder:
            capsule_path = os.path.join(folder, "steam_capsule.jpg")
            try:
                has_capsule = self.ctx.fs.exists(capsule_path)
            except PermissionError:
                has_capsule = False

            if new_steam_id != old_steam_id or not has_capsule:
                self._start_capsule_download(game_id, new_steam_id, folder)

    def on_game_selected(self, panel, game_data: dict) -> None:
        steam_id = self._get_steam_id(game_data)
        if not steam_id:
            return

        store_btn = QPushButton("🌐 Steam")
        store_btn.clicked.connect(
            lambda _checked=False, sid=steam_id: self.ctx.ui.open_url(
                f"https://store.steampowered.com/app/{sid}"
            )
        )

        play_label = self._t("btn_play", "Играть", "Play")
        play_btn = QPushButton(f"🎮 {play_label}")
        play_btn.clicked.connect(
            lambda _checked=False, sid=steam_id: self.ctx.ui.open_url(
                f"steam://rungameid/{sid}"
            )
        )

        panel.add_plugin_widget(store_btn)
        panel.add_plugin_widget(play_btn)

    def get_template_vars(self, game_data: dict) -> dict[str, str]:
        steam_id = self._get_steam_id(game_data)
        return {
            "steam_id": steam_id,
            "steam_url": f"https://store.steampowered.com/app/{steam_id}" if steam_id else "",
        }