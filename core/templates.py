import os
import logging
from database import APP_DATA_DIR
from core.config import APP_VERSION

# TEMPLATES_VERSION = "0.8" - deprecated

# Словари дефолтов под языки
DEFAULT_TEMPLATES = {
    "ru_ru": {
        "readme": (
            "=== ДОСТУПНЫЕ ПЕРЕМЕННЫЕ ДЛЯ ШАБЛОНОВ ===\n"
            "{game_name}       - Название игры\n"
            "{ep_number}       - Номер эпизода\n"
            "{custom_title}    - Уникальное название серии\n"
            "{custom_desc}     - Описание серии\n"
            "{timecodes}       - Таймкоды серии\n"
            "{default_tags}    - Базовые теги игры\n"
            "{unique_tags}     - Склеенные теги без дубликатов\n"
            "{max_title_len}   - Допустимая длина заголовка до лимита в 100 знаков\n"
            "{game_desc}       - Базовое описание игры (из БД)\n"
            "{game_playlist}   - Ссылка на плейлист для текущего хостинга\n"
            "{profile_links}   - Глобальные ссылки профиля\n"
            "{profile_cta}     - Глобальный призыв к действию\n\n"
            "=== ВНУТРЕННИЕ БЛОКИ ===\n"
            "{block_timecodes} - Собранный блок таймкодов\n"
            "{block_links}     - Собранный блок ссылок\n"
        ),
        "timecodes": "⏱️ Таймкоды:\n{timecodes}",
        "links": "🔗 Ссылки:\nПлейлист: {game_playlist}\n{profile_links}",
        "video": (
            "{custom_title} | {game_name} (Эпизод {ep_number})\n\n"
            "{custom_desc}\n\n"
            "{game_desc}\n\n"
            "{block_timecodes}\n\n"
            "{block_links}\n\n"
            "{profile_cta}\n\n"
            "{unique_tags}"
        ),
        "shorts": "{game_desc}\n\n{block_links}\n\n{profile_cta}",
        "ai": (
            "Игра: «{game_name}», серия №{ep_number}.\n\n"
            "КОНТЕКСТ СЕРИИ:\n"
            "Черновик: {custom_desc}\n"
            "Таймкоды событий (только для понимания сюжета):\n"
            "{timecodes}\n\n"
            "ЗАДАЧА (выведи ответ строго 3 отдельными блоками, сами таймкоды в ответе НЕ выводи):\n\n"
            "БЛОК 1 — Заголовки (5 вариантов):\n"
            "  - Придумай 5 цепляющих, кликабельных названий по событиям серии.\n"
            "  - Без названия игры и номера серии.\n"
            "  - Длина каждого — строго ДО {max_title_len} символов.\n\n"
            "БЛОК 2 — Описание:\n"
            "  - Напиши бодрое SEO-описание для зрителей по сути серии (2-4 абзаца, сплошным текстом без таймкодов).\n\n"
            "БЛОК 3 — Хештеги:\n"
            "  - Сгенерируй 5-8 уникальных тегов строго под события этой серии.\n"
            "  - НЕ используй и НЕ дублируй базовые теги игры (они уже прописаны в шаблоне): {unique_tags}"
        ),
        "ai_game": (
            "Привет! Я начинаю новое прохождение игры «{game_name}» на своём канале.\n"
            "В этом чате мы будем оформлять выпуски этого летсплея (придумывать заголовки, "
            "описания и теги к каждой серии).\n\n"
            "ИСХОДНЫЕ ДАННЫЕ ПО ИГРЕ:\n"
            "Черновик описания / аннотация: {game_desc}\n"
            "Набросок тегов: {default_tags}\n\n"
            "ЗАДАЧА ДЛЯ СТАРТА (выведи ответ строго 2 отдельными блоками):\n\n"
            "БЛОК 1 — Базовое SEO-описание игры (пойдёт в шаблон под каждое видео):\n"
            "  - На основе черновика (или своих знаний об игре «{game_name}», если черновик пустой) "
            "напиши увлекательное, оптимизированное под поиск описание игры на 1-2 абзаца.\n"
            "  - Текст должен быть универсальным, без привязки к конкретной серии.\n\n"
            "БЛОК 2 — Базовые хештеги игры:\n"
            "  - Сгенерируй 8-12 базовых хештегов по названию игры (на русском и английском), жанру и тематике.\n"
            "  - Выведи их в одну строку через пробел с символом #.\n\n"
            "После этого ответа мы будем работать над сериями по мере их выхода."
        ),
    },
    "en_us": {
        "readme": (
            "=== AVAILABLE TEMPLATE VARIABLES ===\n"
            "{game_name}       - Game title\n"
            "{ep_number}       - Episode number\n"
            "{custom_title}    - Custom episode title\n"
            "{custom_desc}     - Episode description\n"
            "{timecodes}       - Episode timecodes\n"
            "{default_tags}    - Basic game tags\n"
            "{unique_tags}     - Combined tags without duplicates\n"
            "{max_title_len}   - Allowed title length up to 100 chars limit\n"
            "{game_desc}       - Base game description (from DB)\n"
            "{game_playlist}   - Playlist URL for selected platform\n"
            "{profile_links}   - Global profile links\n"
            "{profile_cta}     - Global call to action\n\n"
            "=== INTERNAL BLOCKS ===\n"
            "{block_timecodes} - Formatted timecodes block\n"
            "{block_links}     - Formatted links block\n"
        ),
        "timecodes": "⏱️ Timestamps:\n{timecodes}",
        "links": "🔗 Links:\nPlaylist: {game_playlist}\n{profile_links}",
        "video": (
            "{custom_title} | {game_name} (Episode {ep_number})\n\n"
            "{custom_desc}\n\n"
            "{game_desc}\n\n"
            "{block_timecodes}\n\n"
            "{block_links}\n\n"
            "{profile_cta}\n\n"
            "{unique_tags}"
        ),
        "shorts": "{game_desc}\n\n{block_links}\n\n{profile_cta}",
        "ai": (
            "Game: \"{game_name}\", episode #{ep_number}.\n\n"
            "EPISODE CONTEXT:\n"
            "Draft notes: {custom_desc}\n"
            "Event timestamps (for context only):\n"
            "{timecodes}\n\n"
            "TASK (output strictly in 3 separate blocks, do NOT include timestamps in the output):\n\n"
            "BLOCK 1 — Titles (5 options):\n"
            "  - Generate 5 catchy, click-worthy titles based on the episode events.\n"
            "  - Do NOT include the game title or episode number.\n"
            "  - Strict maximum length: up to {max_title_len} characters each.\n\n"
            "BLOCK 2 — Description:\n"
            "  - Write an engaging SEO-optimized description based on the notes and events (2-4 paragraphs, plain text without timestamps).\n\n"
            "BLOCK 3 — Hashtags:\n"
            "  - Generate 5-8 unique tags strictly relevant to this episode's events.\n"
            "  - Do NOT use or duplicate these base game tags (already in template): {unique_tags}"
        ),
        "ai_game": (
            "Hi! I'm starting a new Let's Play series for \"{game_name}\" on my channel.\n"
            "In this chat, we will craft metadata (titles, SEO descriptions, and tags) for each episode.\n\n"
            "INITIAL GAME DATA:\n"
            "Draft description / synopsis: {game_desc}\n"
            "Draft tags: {default_tags}\n\n"
            "INITIAL TASK (output strictly in 2 separate blocks):\n\n"
            "BLOCK 1 — Base SEO Game Description (used in the template under every video):\n"
            "  - Based on the draft (or your knowledge of \"{game_name}\" if empty), "
            "write an engaging, SEO-optimized game overview in 1-2 paragraphs.\n"
            "  - Keep it universal so it fits any episode of the playthrough.\n\n"
            "BLOCK 2 — Base Game Hashtags:\n"
            "  - Generate 8-12 core hashtags covering the game title, genre, and theme.\n"
            "  - Format them on a single line separated by spaces with the # symbol.\n\n"
            "After this, wait for me to send context and timestamps for Episode 1."
        ),
    }
}

class SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"

class TemplateManager:
    def __init__(self, config):
        self.config = config
        self.lang = config.get("language", "ru_ru")
        
        self.tpl_dir = os.path.join(APP_DATA_DIR, "templates", self.lang)
        self._ensure_folders_and_defaults()

    def _ensure_folders_and_defaults(self):
        os.makedirs(self.tpl_dir, exist_ok=True)
        version_marker = os.path.join(self.tpl_dir, ".version")
        
        current_tpl_version = "0.0"
        if os.path.exists(version_marker):
            with open(version_marker, "r", encoding="utf-8") as f:
                current_tpl_version = f.read().strip()

        # Неравенство вместо '<', чтобы не споткнуться о "0.10" vs "0.9"
        need_force_update = current_tpl_version != APP_VERSION
        
        tpl_pack = DEFAULT_TEMPLATES.get(self.lang, DEFAULT_TEMPLATES["en_us"])

        readme_path = os.path.join(self.tpl_dir, "_README_VARIABLES.txt")
        if not os.path.exists(readme_path) or need_force_update:
            with open(readme_path, "w", encoding="utf-8") as f:
                f.write(tpl_pack["readme"])

        self._write_template("_timecodes.tpl", tpl_pack["timecodes"], need_force_update)
        self._write_template("_links.tpl", tpl_pack["links"], need_force_update)
        self._write_template("publish_video.tpl", tpl_pack["video"], need_force_update)
        self._write_template("publish_shorts.tpl", tpl_pack["shorts"], need_force_update)
        self._write_template("ai_prompt.tpl", tpl_pack["ai"], need_force_update)
        self._write_template("ai_game_init.tpl", tpl_pack["ai_game"], need_force_update)

        with open(version_marker, "w", encoding="utf-8") as f:
            f.write(APP_VERSION)

    def _write_template(self, filename, default_content, force_update=False):
        filepath = os.path.join(self.tpl_dir, filename)
        if not os.path.exists(filepath):
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(default_content)
        elif force_update:
            bak_path = filepath + ".bak"
            try:
                # os.replace атомарно перезапишет старый .bak на всех ОС
                os.replace(filepath, bak_path)
                with open(filepath, "w", encoding="utf-8") as f:
                    f.write(default_content)
            except OSError as e:
                logging.error(f"Не удалось обновить шаблон {filename}: {e}")

    def read_template(self, filename, custom_folder=None):
        if custom_folder:
            custom_path = os.path.join(custom_folder, filename)
            if os.path.exists(custom_path):
                with open(custom_path, 'r', encoding='utf-8') as f:
                    return '\n'.join(f.read().splitlines())
                    
        filepath = os.path.join(self.tpl_dir, filename)
        if not os.path.exists(filepath):
            return ""
            
        with open(filepath, 'r', encoding='utf-8') as f:
            return '\n'.join(f.read().splitlines())

    def render(
        self,
        template_name,
        data_dict,
        custom_folder=None,
        plugin_manager=None,
        game_data=None,
    ):
        main_tpl = self.read_template(template_name, custom_folder)
        if not main_tpl:
            return f"[Ошибка: Шаблон {template_name} не найден]"

        merged_data = {}
        if plugin_manager is not None and game_data is not None:
            merged_data.update(plugin_manager.collect_template_vars(game_data))
        merged_data.update(data_dict)

        context = SafeDict(merged_data)

        if "{block_timecodes}" in main_tpl:
            timecodes_val = str(context.get("timecodes") or "").strip()
            if timecodes_val:
                tc_tpl = self.read_template("_timecodes.tpl", custom_folder)
                context["block_timecodes"] = tc_tpl.format_map(context) if tc_tpl else timecodes_val
            else:
                context["block_timecodes"] = ""

        if "{block_links}" in main_tpl:
            links_tpl = self.read_template("_links.tpl", custom_folder)
            context["block_links"] = links_tpl.format_map(context) if links_tpl else ""

        final_text = main_tpl.format_map(context)

        while "\n\n\n" in final_text:
            final_text = final_text.replace("\n\n\n", "\n\n")

        return final_text.strip()
    
