import re
from typing import Any, Dict, List, Optional

CLOTHING_ZONE_LABELS: Dict[int, str] = {
    1: "Головной убор",
    2: "Лицо / Маска",
    3: "Аксессуар",
    4: "Верх / Куртка",
    5: "Штаны",
    6: "Рука / Кисть",
    7: "Обувь",
    8: "На плечо / Спутник",
}

TATTOO_ZONE_LABELS: Dict[int, str] = {
    **{z: f"Тело (зона {z})" for z in range(1, 23)},
    **{z: f"Спина (зона {z})" for z in range(23, 43)},
}


def resolve_zone_label(kind: str, zone: Any) -> str:
    """Возвращает человекочитаемое название зоны одежды (1..8) или наколки (1..42)."""
    try:
        z = int(zone)
    except (TypeError, ValueError):
        return ""
    k = str(kind or "").lower()
    if k in ("clothing", "clothing_set", "complect", "cloth", "wear"):
        return CLOTHING_ZONE_LABELS.get(z, f"Зона {z}")
    if k in ("tattoo", "tattoo_set"):
        return TATTOO_ZONE_LABELS.get(z, f"Спина (зона {z})" if z >= 23 else f"Тело (зона {z})")
    return f"Зона {z}"


_STASHED_PREFIX_RE = re.compile(
    r"^(?:заныканный\s+шмот|заныканый\s+шмот|нычка)\s*[:\-–—]?\s*",
    re.IGNORECASE,
)
_STASHED_SUFFIX_RE = re.compile(
    r"\s*\((?:заныканный\s+шмот|заныканый\s+шмот|нычка)\)\s*$",
    re.IGNORECASE,
)


STASH_GEAR_NAMES = {
    "гвоздь",
    "шуруп",
    "пропеллер",
    "скотч",
    "камень",
    "зажигалка",
    "советский конструктор",
    "лезвие",
    "паяльник",
    "пушистая верёвка",
    "пушистая веревка",
    "мыло душистое",
    "тряпка",
    "пенопласт",
    "пластиковая бутылка",
    "охотничьи спички",
    "струна",
    "пакет",
    "фольга",
    "нитка",
    "мини-бар",
    "шайтан",
    "подкидыш",
    "клей",
    "ножницы",
    "кожаный ботинок",
    "напильник",
    "спички",
    "вонючая фреза",
    "робин гуд",
    "взрыватель",
    "двустволка",
    "ядовуха",
    "тесак",
    "пугач",
}


def is_stashed_gear_item(
    name: Any = None,
    kind: Any = None,
    icon: Any = None,
    drop: Optional[Dict[str, Any]] = None,
) -> bool:
    """Точно определяет, относится ли предмет к деталям Заныканного шмота (stashgear)."""
    k = str(kind or "").lower().strip()
    if k in ("stash", "nycka", "hides"):
        return False
    if k in ("stashed_gear", "stash_gear", "stashgear", "stashgear_reward", "hidden_item", "zanykanny"):
        return True
    ic = str(icon or "").lower()
    if "stashed_gear" in ic or "stashgear" in ic:
        return True
    if isinstance(drop, dict):
        if drop.get("_explicit_stash"):
            return False
        if (
            drop.get("stashGearId") is not None
            or drop.get("stashgearId") is not None
            or drop.get("partId") is not None
            or drop.get("craftPartId") is not None
            or drop.get("stashItems") is not None
        ):
            return True
    clean = clean_stashed_gear_name(name).lower().strip()
    if clean and clean in STASH_GEAR_NAMES:
        # Если это не явный дроп коллекции тюрьмы (где есть collectionId/collectionTitle)
        if not (isinstance(drop, dict) and (drop.get("collectionId") or drop.get("collectionTitle") or drop.get("prisonId"))):
            return True
    return False


def clean_stashed_gear_name(raw_name: Any) -> str:
    """Циклически очищает название заныканного шмота от дублирующихся префиксов и суффиксов."""
    s = str(raw_name or "").strip()
    if not s:
        return ""
    for _ in range(10):
        prev = s
        s = _STASHED_PREFIX_RE.sub("", s).strip()
        s = _STASHED_SUFFIX_RE.sub("", s).strip()
        if s == prev:
            break
    s = re.sub(r"\s+", " ", s).strip(" :-")
    if s.lower() in ("заныканный шмот", "заныканый шмот", "нычка"):
        return ""
    return s


def _parse_set_bonuses(set_description: str) -> List[Dict[str, Any]]:
    """Разбирает строку setDescription из каталога игры в структурированный список бонусов."""
    desc = str(set_description or "").strip()
    if not desc or "не даёт боевых преимуществ" in desc.lower() or "не дает боевых преимуществ" in desc.lower():
        return []
    bonuses: List[Dict[str, Any]] = []
    for raw_line in re.split(r"\n+", desc):
        line = raw_line.strip()
        if not line:
            continue
        m_atk = re.search(r'Увеличивает\s+урон\s+атаки\s+"([^"]+)"\s+на\s+(\d+)', line, re.IGNORECASE)
        if m_atk:
            atk_name = m_atk.group(1).strip()
            val = int(m_atk.group(2))
            bonuses.append({"stat": atk_name, "value": val, "label": f"{atk_name} +{val}"})
            continue
        m_eng = re.search(r"Увеличивает\s+максимальн(?:ую|ый\s+показатель)\s+энерги[ию]\s+на\s+(\d+)", line, re.IGNORECASE)
        if m_eng:
            val = int(m_eng.group(1))
            bonuses.append({"stat": "energy", "value": val, "label": f"Энергия +{val}"})
            continue
        m_bic = re.search(r"Увеличивает\s+максимальный\s+показатель\s+бицухи\s+на\s+(\d+)", line, re.IGNORECASE)
        if m_bic:
            val = int(m_bic.group(1))
            bonuses.append({"stat": "biceps", "value": val, "label": f"Бицуха +{val}"})
            continue
        m_lim = re.search(r"Увеличивает\s+лимит\s+атаки\s+боссов\s+на\s+(\d+)", line, re.IGNORECASE)
        if m_lim:
            val = int(m_lim.group(1))
            bonuses.append({"stat": "boss_limit", "value": val, "label": f"Лимит боссов +{val}"})
            continue
        m_combo = re.search(r"Дает\s+шанс\s+(\d+)%\s+не\s+провалить\s+комбо", line, re.IGNORECASE)
        if m_combo:
            val = int(m_combo.group(1))
            bonuses.append({"stat": "combo_save", "value": val, "label": f"Шанс комбо {val}%"})
            continue
        if "без ключей" in line.lower():
            bonuses.append({"stat": "no_keys", "value": 1, "label": "Боссы без ключей"})
            continue
        if "конфиската" in line.lower():
            bonuses.append({"stat": "confiscate", "value": 1, "label": "Ништяки в Конфискате 1/день"})
            continue
        cleaned = re.sub(r"\s*\(эффект\s+за[^)]*\)", "", line, flags=re.IGNORECASE).strip(" .")
        if cleaned:
            bonuses.append({"stat": "special", "value": 1, "label": cleaned})
    return bonuses


def format_set_bonus_text(set_description: str) -> str:
    """Возвращает короткую читаемую строку бонусов сета (например, Подкинуть яда +120)."""
    bonuses = _parse_set_bonuses(set_description)
    return ", ".join(b["label"] for b in bonuses if b.get("label"))


def _normalize_set_token(value: Any) -> str:
    raw = str(value or "").lower()
    raw = re.sub(r"\bкомплект\b", "", raw)
    raw = re.sub(r"[\s\"'«»\-—:.,!?()]+", "", raw)
    return raw.strip()

CURRENCY_LABELS = {
    "authority": "Авторитет",
    "respect": "Уважение",
    "cigarettes": "Папиросы",
    "sugar": "Сахар",
    "rubles": "Рубли",
    "paper": "Туалетная бумага",
    "soap": "Мыло",
    "keys": "Ключи",
    "energy": "Энергия",
    "biceps": "Бицуха",
    "intellect": "Интеллект",
    "rating": "Уважение",
    "stash": "Нычка",
    "talents": "Очки талантов",
    "poison": "Яд",
    "knife": "Финка",
    "gunshot": "Самопал",
    "experience": "Опыт",
    "signet": "Печатки",
    "signets": "Печатки",
    "chips": "Фишки",
    "votes": "Голоса",
    "stew": "Тушенка",
    "sprats": "Шпроты",
    "condensed_milk": "Сгущёнка",
    "hides": "Нычки",
    "armband_5": "Повязки",
}

MODE_TITLES = {
    "pacansky": "Пацанский",
    "patsansky": "Пацанский",
    "normal": "Пацанский",
    "1": "Пацанский",
    "blotnoy": "Блатной",
    "blatnoy": "Блатной",
    "hard": "Блатной",
    "2": "Блатной",
    "avtoritetny": "Авторитетный",
    "epic": "Авторитетный",
    "3": "Авторитетный",
    "vorovskoy": "Воровской",
    "odin": "В одного",
    "solo": "В одного",
    "alone": "В одного",
    "brigade": "Бригадный",
}

