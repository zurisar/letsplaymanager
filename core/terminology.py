CONTENT_PRESETS = {
    "ru_ru": {
        "gaming": {
            "label": "🎮 Игры / Эпизоды",
            "p_nom": "игра", "p_gen": "игры", "p_acc": "игру",
            "p_prep": "игре", "p_pl_nom": "игры", "p_pl_ins": "играми",
            "e_nom": "эпизод", "e_gen": "эпизода", "e_acc": "эпизод",
            "e_prep": "эпизоде", "e_pl_nom": "эпизоды", "e_pl_gen": "эпизодов",
        },
        "education": {
            "label": "🎓 Курсы / Уроки",
            "p_nom": "курс", "p_gen": "курса", "p_acc": "курс",
            "p_prep": "курсе", "p_pl_nom": "курсы", "p_pl_ins": "курсами",
            "e_nom": "урок", "e_gen": "урока", "e_acc": "урок",
            "e_prep": "уроке", "e_pl_nom": "уроки", "e_pl_gen": "уроков",
        },
        "vlog": {
            "label": "🎥 Рубрики / Выпуски",
            "p_nom": "рубрика", "p_gen": "рубрики", "p_acc": "рубрику",
            "p_prep": "рубрике", "p_pl_nom": "рубрики", "p_pl_ins": "рубриками",
            "e_nom": "выпуск", "e_gen": "выпуска", "e_acc": "выпуск",
            "e_prep": "выпуске", "e_pl_nom": "выпуски", "e_pl_gen": "выпусков",
        },
        "media": {
            "label": "🎬 Проекты / Выпуски",
            "p_nom": "проект", "p_gen": "проекта", "p_acc": "проект",
            "p_prep": "проекте", "p_pl_nom": "проекты", "p_pl_ins": "проектами",
            "e_nom": "выпуск", "e_gen": "выпуска", "e_acc": "выпуск",
            "e_prep": "выпуске", "e_pl_nom": "выпуски", "e_pl_gen": "выпусков",
        },
    },
    "en_us": {
        "gaming": {
            "label": "🎮 Games / Episodes",
            "p_nom": "game", "p_pl": "games",
            "e_nom": "episode", "e_pl": "episodes",
        },
        "education": {
            "label": "🎓 Courses / Lessons",
            "p_nom": "course", "p_pl": "courses",
            "e_nom": "lesson", "e_pl": "lessons",
        },
        "vlog": {
            "label": "🎥 Series / Videos",
            "p_nom": "series", "p_pl": "series",
            "e_nom": "video", "e_pl": "videos",
        },
        "media": {
            "label": "🎬 Projects / Episodes",
            "p_nom": "project", "p_pl": "projects",
            "e_nom": "episode", "e_pl": "episodes",
        },
    },
}

CUSTOM_MODE_LABELS = {
    "ru_ru": "✏️ Свои названия",
    "en_us": "✏️ Custom terms",
}


def _capitalize_first(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def get_preset_choices(lang: str = "ru_ru") -> list[tuple[str, str]]:
    """Список (mode_key, display_label) для комбобоксов выбора формата."""
    pack = CONTENT_PRESETS.get(lang, CONTENT_PRESETS["en_us"])
    choices = [(key, data["label"]) for key, data in pack.items()]
    choices.append(("custom", CUSTOM_MODE_LABELS.get(lang, CUSTOM_MODE_LABELS["en_us"])))
    return choices


def get_preset_badge(mode: str, lang: str = "ru_ru", custom_terms: dict | None = None) -> str:
    """Короткая подпись формата для карточки профиля."""
    if mode == "custom":
        ct = custom_terms or {}
        p = (ct.get("project") or "").strip()
        e = (ct.get("episode") or "").strip()
        if p and e:
            return f"✏️ {_capitalize_first(p)} / {_capitalize_first(e)}"
        return CUSTOM_MODE_LABELS.get(lang, CUSTOM_MODE_LABELS["en_us"])

    pack = CONTENT_PRESETS.get(lang, CONTENT_PRESETS["en_us"])
    preset = pack.get(mode) or pack["gaming"]
    return preset["label"]


def build_term_map(mode: str = "gaming", lang: str = "ru_ru", custom_terms: dict | None = None) -> dict[str, str]:
    """Собирает словарь падежных и регистровых подстановок для _()."""
    lang_key = lang if lang in CONTENT_PRESETS else "en_us"
    pack = CONTENT_PRESETS[lang_key]

    if mode == "custom":
        ct = custom_terms or {}
        fallback = pack["media"]
        p_raw = (ct.get("project") or fallback["p_nom"]).strip()
        e_raw = (ct.get("episode") or fallback["e_nom"]).strip()
        p_low = p_raw.lower()
        e_low = e_raw.lower()

        if lang_key == "ru_ru":
            base = {
                "p_nom": p_low, "p_gen": p_low, "p_acc": p_low,
                "p_prep": p_low, "p_pl_nom": p_low, "p_pl_ins": p_low,
                "e_nom": e_low, "e_gen": e_low, "e_acc": e_low,
                "e_prep": e_low, "e_pl_nom": e_low, "e_pl_gen": e_low,
            }
        else:
            base = {
                "p_nom": p_low, "p_pl": p_low,
                "e_nom": e_low, "e_pl": e_low,
            }
    else:
        preset = pack.get(mode) or pack["gaming"]
        base = {k: v for k, v in preset.items() if k != "label"}

    # Для en_us дублируем короткие алиасы, если вдруг встретятся падежные ключи
    if lang_key == "en_us":
        base.setdefault("p_gen", base["p_nom"])
        base.setdefault("p_acc", base["p_nom"])
        base.setdefault("p_prep", base["p_nom"])
        base.setdefault("p_pl_nom", base["p_pl"])
        base.setdefault("p_pl_ins", base["p_pl"])
        base.setdefault("e_gen", base["e_nom"])
        base.setdefault("e_acc", base["e_nom"])
        base.setdefault("e_prep", base["e_nom"])
        base.setdefault("e_pl_nom", base["e_pl"])
        base.setdefault("e_pl_gen", base["e_pl"])

    # Добавляем варианты с заглавной буквы: p_nom -> P_nom, e_gen -> E_gen
    result = dict(base)
    for k, v in base.items():
        cap_key = k[0].upper() + k[1:]
        result[cap_key] = _capitalize_first(v)
    return result