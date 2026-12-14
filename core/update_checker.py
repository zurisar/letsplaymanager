import logging
import requests
import re
from PyQt6.QtCore import QThread, pyqtSignal
from core.config import APP_VERSION

class UpdateCheckerThread(QThread):
    update_available = pyqtSignal(str, str)

    def run(self):
        try:
            url = "https://api.github.com/repos/zurisar/letsplaymanager/releases"
            
            headers = {
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "LetsPlayManager-UpdateChecker"
            }
            
            response = requests.get(url, headers=headers, timeout=5)
            
            if response.status_code == 200:
                releases = response.json()
                if releases and isinstance(releases, list):
                    latest_data = self._pick_target_release(releases)
                    if not latest_data:
                        return
                    
                    latest_version = latest_data.get("tag_name", "").replace("v", "")
                    release_url = "https://lpm-app.ru/#download"
                    
                    if self.is_newer_version(APP_VERSION, latest_version):
                        self.update_available.emit(latest_version, release_url)
            elif response.status_code == 403:
                # Читаем текст ошибки напрямую, чтобы подтвердить Rate Limit
                logging.warning(f"GitHub API 403 Forbidden. Ответ сервера: {response.text}")
            else:
                logging.warning(f"GitHub API вернул статус: {response.status_code}")
                    
        except Exception as e:
            logging.warning(f"Не удалось проверить обновления: {e}")

    def _pick_target_release(self, releases: list[dict]) -> dict | None:
        is_current_pre = "-" in APP_VERSION
        for rel in releases:
            if rel.get("draft"):
                continue
            if rel.get("prerelease") and not is_current_pre:
                continue
            return rel
        return None

    def is_newer_version(self, current: str, latest: str) -> bool:
        """Сравнивает semver с учётом суффиксов: 0.9.0-rc1 < 0.9.0-rc2 < 0.9.0."""
        def parse_version(v: str) -> tuple[tuple[int, ...], int, int]:
            clean = (v or "0").strip().lstrip("vV")
            base, sep, pre = clean.partition("-")
            nums = tuple(int(x) for x in re.findall(r"\d+", base)) or (0,)
            # Стабильный релиз (1) всегда новее pre-release (0) с тем же номером
            if not sep:
                return (nums, 1, 0)
            pre_nums = re.findall(r"\d+", pre)
            pre_num = int(pre_nums[0]) if pre_nums else 0
            return (nums, 0, pre_num)

        return parse_version(latest) > parse_version(current)