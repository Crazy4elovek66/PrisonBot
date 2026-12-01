import logging
import re
from typing import Dict, Any, List, Optional, Set
from core.database import get_session
from core.models import Notification

logger = logging.getLogger(__name__)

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


class SetCatalogIndex:
    """Единый индекс сетов наколок и комплектов одежды из реального каталога игры."""

    _cached_instance: Optional["SetCatalogIndex"] = None

    def __init__(self, tattoos: List[Dict[str, Any]], clothing: List[Dict[str, Any]]) -> None:
        self.tattoo_sets: Dict[str, Dict[str, Any]] = {}
        self.clothing_sets: Dict[str, Dict[str, Any]] = {}
        self.by_tattoo_id: Dict[int, Dict[str, Any]] = {}
        self.by_clothing_id: Dict[int, Dict[str, Any]] = {}
        self.by_name: Dict[tuple, Dict[str, Any]] = {}
        self._build(tattoos, clothing)

    @classmethod
    def get_instance(cls) -> "SetCatalogIndex":
        if cls._cached_instance is None:
            DropParser.load_cosmetic_catalog()
            cls._cached_instance = cls(
                list(DropParser._tattoo_by_id.values()),
                list(DropParser._clothing_by_id.values()),
            )
        return cls._cached_instance

    @classmethod
    def reset_cache(cls) -> None:
        cls._cached_instance = None

    def _build(self, tattoos: List[Dict[str, Any]], clothing: List[Dict[str, Any]]) -> None:
        for kind_key, items, target_sets, id_map in (
            ("tattoo_set", tattoos, self.tattoo_sets, self.by_tattoo_id),
            ("clothing_set", clothing, self.clothing_sets, self.by_clothing_id),
        ):
            grouped: Dict[str, Dict[str, Any]] = {}
            for item in items:
                if not isinstance(item, dict) or item.get("id") is None:
                    continue
                sname = str(item.get("setName") or "").strip()
                if not sname or (kind_key == "tattoo_set" and item.get("isSet") is False):
                    continue
                entry = grouped.setdefault(sname, {
                    "set_id": sname,
                    "set_name": sname,
                    "set_kind": kind_key,
                    "part_ids": set(),
                    "descriptions": [],
                })
                try:
                    entry["part_ids"].add(int(item["id"]))
                except (TypeError, ValueError):
                    pass
                desc = str(item.get("setDescription") or "").strip()
                if desc and desc not in entry["descriptions"]:
                    entry["descriptions"].append(desc)

            for sname, entry in grouped.items():
                desc = entry["descriptions"][0] if entry["descriptions"] else ""
                bonuses = _parse_set_bonuses(desc)
                bonus_text = ", ".join(b["label"] for b in bonuses if b.get("label"))
                info = {
                    "set_id": sname,
                    "set_name": sname,
                    "set_kind": kind_key,
                    "part_ids": entry["part_ids"],
                    "total_parts": len(entry["part_ids"]),
                    "bonuses": bonuses,
                    "bonus_text": bonus_text,
                    "raw_description": desc,
                }
                target_sets[sname] = info
                self.by_name[(kind_key, sname.lower())] = info
                norm_key = _normalize_set_token(sname)
                if norm_key:
                    self.by_name[(kind_key, norm_key)] = info
                for pid in entry["part_ids"]:
                    id_map[pid] = info

    def resolve(self, item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(item, dict):
            return None
        kind = str(item.get("kind") or item.get("type") or "").lower()
        is_tattoo = kind in ("tattoo", "tattoo_set")
        is_clothing = kind in ("clothing", "clothing_set", "complect")

        for k in ("tattooId", "clothingId", "itemId", "id"):
            val = item.get(k)
            if val is not None:
                try:
                    ival = int(val)
                    if is_tattoo and ival in self.by_tattoo_id:
                        return self.by_tattoo_id[ival]
                    if is_clothing and ival in self.by_clothing_id:
                        return self.by_clothing_id[ival]
                except (TypeError, ValueError):
                    pass

        raw_name = str(item.get("setName") or item.get("set_name") or item.get("setId") or "").strip()
        if not raw_name:
            raw_title = str(item.get("title") or "").strip()
            if ":" in raw_title:
                raw_name = raw_title.split(":", 1)[0].strip()
            else:
                raw_name = raw_title
        if raw_name:
            set_kind = "tattoo_set" if is_tattoo else ("clothing_set" if is_clothing else "")
            if set_kind:
                found = self.by_name.get((set_kind, raw_name.lower())) or self.by_name.get((set_kind, _normalize_set_token(raw_name)))
                if found:
                    return found
        return None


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


class DropParser:
    """
    Универсальный парсер наград, валют, нычек, татуировок и предметов
    из сырых JSON-ответов сервера.
    """

    _cosmetic_cache_loaded: bool = False
    _tattoo_by_id: Dict[int, Dict[str, Any]] = {}
    _clothing_by_id: Dict[int, Dict[str, Any]] = {}
    _camera_by_id: Dict[int, Dict[str, Any]] = {}
    _clothing_set_ids: Dict[str, List[int]] = {}
    _tattoo_set_ids: Dict[str, List[int]] = {}

    @classmethod
    def load_cosmetic_catalog(cls) -> None:
        """Загружает справочник татуировок, шмота и камер из storage/tattoo_clothing_cache.json."""
        if cls._cosmetic_cache_loaded:
            return
        cls._cosmetic_cache_loaded = True
        try:
            from pathlib import Path
            from core.catalog_cache import get_tattoo_clothing_cache
            cache_path = Path(__file__).resolve().parent.parent / "storage" / "tattoo_clothing_cache.json"
            data = get_tattoo_clothing_cache(cache_path)
            if not data:
                return
            for t in data.get("tattoos") or []:
                if isinstance(t, dict) and t.get("id") is not None:
                    try:
                        tid = int(t["id"])
                        cls._tattoo_by_id[tid] = t
                        sname = str(t.get("setName") or "").strip()
                        if sname:
                            cls._tattoo_set_ids.setdefault(sname, []).append(tid)
                    except (TypeError, ValueError):
                        pass
            for c in data.get("clothing") or []:
                if isinstance(c, dict) and c.get("id") is not None:
                    try:
                        cid = int(c["id"])
                        cls._clothing_by_id[cid] = c
                        sname = str(c.get("setName") or "").strip()
                        if sname:
                            cls._clothing_set_ids.setdefault(sname, []).append(cid)
                    except (TypeError, ValueError):
                        pass
            for cam in data.get("cameras") or []:
                if isinstance(cam, dict) and cam.get("id") is not None:
                    try:
                        cls._camera_by_id[int(cam["id"])] = cam
                    except (TypeError, ValueError):
                        pass
        except Exception as e:
            logger.debug("Не удалось загрузить cosmetic catalog в DropParser: %s", e)

    @classmethod
    def _build_cosmetic_drop(cls, raw_item: Any, default_kind: str) -> Optional[Dict[str, Any]]:
        cls.load_cosmetic_catalog()
        kind = default_kind
        if kind in ("cloth", "wear", "clothing_set"):
            kind = "clothing"
        elif kind in ("camera", "chamber", "hata"):
            kind = "room"
        elif kind in ("tattoo_set",):
            kind = "tattoo"

        item_id: Optional[int] = None
        obj: Dict[str, Any] = {}
        if isinstance(raw_item, dict):
            obj = raw_item
            raw_id = obj.get("tattooId") or obj.get("clothingId") or obj.get("cameraId") or obj.get("roomId") or obj.get("itemId") or obj.get("id")
            if raw_id is not None and str(raw_id).strip().isdigit():
                item_id = int(str(raw_id).strip())
        elif isinstance(raw_item, (int, str)) and str(raw_item).strip().isdigit():
            item_id = int(str(raw_item).strip())
        elif isinstance(raw_item, str) and raw_item.strip():
            nm_str = raw_item.strip()
            if kind == "tattoo":
                title = f"Наколка: {nm_str}" if not nm_str.lower().startswith("наколка") else nm_str
                return {"kind": "tattoo", "type": "tattoo", "name": nm_str, "title": title, "subtitle": "Наколка", "count": 1, "icon": "/prison/assets/icons/complect.webp"}
            if kind == "clothing":
                title = f"Шмот: {nm_str}" if not nm_str.lower().startswith("шмот") else nm_str
                return {"kind": "clothing", "type": "clothing", "name": nm_str, "title": title, "subtitle": "Шмот", "count": 1, "icon": "/prison/assets/icons/complect.webp"}
            title = f"Хата «{nm_str}»" if not nm_str.lower().startswith("хата") else nm_str
            return {"kind": "room", "type": "room", "name": nm_str, "title": title, "subtitle": "Камера", "count": 1, "icon": "/prison/assets/icons/room_reward.webp"}
        else:
            return None

        if kind == "tattoo":
            meta = cls._tattoo_by_id.get(item_id) if item_id is not None else None
            zone = obj.get("zone") if obj.get("zone") is not None else (meta.get("zone") if meta else None)
            try:
                zone_int = int(zone) if zone is not None else None
            except (TypeError, ValueError):
                zone_int = None
            is_back_zone = bool(zone_int is not None and zone_int >= 23)
            zone_label = resolve_zone_label("tattoo", zone_int)
            raw_name = obj.get("name") or obj.get("tattoo") or obj.get("item") or (meta.get("name") if meta else None)
            set_name = obj.get("setName") or obj.get("set") or obj.get("title") or (meta.get("setName") if meta else None)
            set_ids = cls._tattoo_set_ids.get(str(set_name or "").strip(), []) if set_name else []
            set_total = obj.get("total") or (len(set_ids) if set_ids else None)
            set_owned = obj.get("owned")

            is_tautology = bool(
                set_name
                and raw_name
                and _normalize_set_token(raw_name) == _normalize_set_token(set_name)
            )
            display_part = zone_label if (not raw_name or is_tautology) and zone_label else raw_name

            if obj.get("owned") is not None and obj.get("total") is not None and obj.get("title"):
                raw_title = str(obj["title"])
                title = raw_title if raw_title.startswith("Комплект") else f'Комплект "{raw_title}"'
                item_label = display_part or "Элемент сета"
                subtitle = f"{item_label} ({obj['owned']}/{obj['total']} сета)"
                name = item_label
            elif set_name and display_part:
                title = f"{set_name}: {display_part}"
                subtitle = f"Наколка {set_owned}/{set_total}" if (set_owned is not None and set_total) else (f"Часть комплекта ({set_total} шт.)" if set_total else "Наколка")
                name = display_part
            elif set_name:
                title = f"Наколка из «{set_name}»"
                name = set_name
                subtitle = f"Часть комплекта ({set_total} шт.)" if set_total else "Наколка"
            elif display_part:
                title = f"Наколка: {display_part}" if not str(display_part).lower().startswith("наколка") else str(display_part)
                name = display_part
                subtitle = zone_label or "Наколка"
            else:
                name = f"Татуировка #{item_id}" if item_id is not None else "Татуировка"
                title = f"Наколка: {name}"
                subtitle = zone_label or "Наколка"

            img = obj.get("imageUrl") or obj.get("previewUrl") or (meta.get("cardPreviewUrl") or meta.get("imageUrl") if meta else "") or ""
            return {
                "kind": "tattoo",
                "type": "tattoo",
                "id": item_id,
                "itemId": item_id,
                "tattooId": item_id,
                "zone": zone_int,
                "zoneLabel": zone_label,
                "isBackZone": is_back_zone,
                "set_name": set_name,
                "setName": set_name,
                "setId": obj.get("setId") or set_name,
                "setTotalCount": set_total,
                "setOwnedCount": set_owned,
                "name": name,
                "title": title,
                "subtitle": subtitle,
                "count": 1,
                "icon": "/prison/assets/icons/complect.webp",
                "imageUrl": img,
            }

        if kind == "clothing":
            meta = cls._clothing_by_id.get(item_id) if item_id is not None else None
            zone = obj.get("zone") if obj.get("zone") is not None else (meta.get("zone") if meta else None)
            try:
                zone_int = int(zone) if zone is not None else None
            except (TypeError, ValueError):
                zone_int = None
            zone_label = resolve_zone_label("clothing", zone_int)
            raw_name = obj.get("name") or obj.get("title") or (meta.get("name") if meta else None)
            set_name = obj.get("setName") or obj.get("set") or (meta.get("setName") if meta else None)
            set_ids = cls._clothing_set_ids.get(str(set_name or "").strip(), []) if set_name else []
            set_total = obj.get("total") or (len(set_ids) if set_ids else None)
            set_owned = obj.get("owned")

            is_tautology = bool(
                set_name
                and raw_name
                and _normalize_set_token(raw_name) == _normalize_set_token(set_name)
            )
            display_part = zone_label if (not raw_name or is_tautology) and zone_label else (
                raw_name or (f"Шмотка #{item_id}" if item_id is not None else "Шмот")
            )
            if set_name and _normalize_set_token(set_name) not in _normalize_set_token(display_part):
                title = f"{set_name}: {display_part}"
            elif set_name:
                title = f"{set_name}: {zone_label}" if zone_label else str(set_name)
            else:
                title = f"Шмот: {display_part}" if not str(display_part).lower().startswith("шмот") else str(display_part)

            if set_owned is not None and set_total:
                subtitle = f"Шмот {set_owned}/{set_total}"
            elif set_total:
                subtitle = f"Часть комплекта ({set_total} шт.)"
            else:
                subtitle = zone_label or "Шмот"

            img = obj.get("imageUrl") or obj.get("previewUrl") or (meta.get("cardPreviewUrl") or meta.get("imageUrl") if meta else "") or ""
            img_back = obj.get("imageBackUrl") or (meta.get("imageBackUrl") if meta else "") or ""
            return {
                "kind": "clothing",
                "type": "clothing",
                "id": item_id,
                "itemId": item_id,
                "clothingId": item_id,
                "zone": zone_int,
                "zoneLabel": zone_label,
                "isBackZone": False,
                "set_name": set_name,
                "setName": set_name,
                "setId": obj.get("setId") or set_name,
                "setTotalCount": set_total,
                "setOwnedCount": set_owned,
                "name": display_part,
                "title": title,
                "subtitle": subtitle,
                "count": 1,
                "icon": "/prison/assets/icons/complect.webp",
                "imageUrl": img,
                "imageBackUrl": img_back,
            }

        meta = cls._camera_by_id.get(item_id) if item_id is not None else None
        raw_cam_name = obj.get("name") or obj.get("title") or (meta.get("title") or meta.get("name") if meta else None)
        if not raw_cam_name or str(raw_cam_name).startswith("Можно получить"):
            raw_cam_name = f"Камера #{item_id}" if item_id is not None else "Хата"
        name = raw_cam_name
        title = f"Хата «{name}»" if not str(name).lower().startswith("хата") else str(name)
        img = obj.get("imageUrl") or obj.get("previewUrl") or (meta.get("imageUrl") if meta else "") or ""
        return {
            "kind": "room",
            "type": "room",
            "id": item_id,
            "itemId": item_id,
            "cameraId": item_id,
            "roomId": item_id,
            "name": name,
            "title": title,
            "subtitle": "Хата",
            "count": 1,
            "icon": "/prison/assets/icons/room_reward.webp",
            "imageUrl": img,
            "bundleUrl": (meta.get("bundleUrl") if meta else "") or "",
        }

    clean_stashed_gear_name = staticmethod(clean_stashed_gear_name)

    @classmethod
    def normalize_drop_item(cls, drop: Dict[str, Any]) -> Dict[str, Any]:
        """
        Идемпотентная нормализация и переклассификация элемента дропа:
        - Заныканный шмот (stashed_gear) всегда получает kind="stashed_gear",
          иконку stashed_gear.webp, подпись без «Нычки» и previewable=False.
        - Коллекционные нычки (stash) получают kind="stash", stash.webp, previewable=False.
        - Примеряемые предметы (clothing/tattoo/room) получают previewable=True только при наличии ID.
        """
        if not isinstance(drop, dict):
            return drop

        kind = str(drop.get("kind") or drop.get("type") or "").lower().strip()
        icon = str(drop.get("icon") or "").lower()
        title = str(drop.get("title") or drop.get("name") or "")
        subtitle = str(drop.get("subtitle") or "")
        combined_text = f"{title} {subtitle}".lower()

        is_stashed_gear = (
            is_stashed_gear_item(name=drop.get("item_name") or drop.get("name") or title, kind=kind, icon=icon, drop=drop)
            or "заныкан" in combined_text
            or "stashgear" in combined_text
            or "stash_gear" in combined_text
        )
        if is_stashed_gear:
            raw_item_name = drop.get("item_name") or drop.get("name") or title
            clean_name = clean_stashed_gear_name(raw_item_name)
            if not clean_name and title:
                clean_name = clean_stashed_gear_name(title)
            display_name = clean_name or "Предмет"
            return {
                **drop,
                "kind": "stashed_gear",
                "type": "stashed_gear",
                "name": display_name,
                "item_name": display_name,
                "title": display_name,
                "label": f"Заныканный шмот: {display_name}",
                "subtitle": "Заныканный шмот",
                "icon": "/static/assets/icons/stashed_gear.webp",
                "previewable": False,
            }

        if kind in ("stash", "nycka", "hides"):
            clean_d = {k: v for k, v in drop.items() if k != "_explicit_stash"}
            return {
                **clean_d,
                "kind": "stash",
                "type": "stash",
                "icon": "/static/assets/icons/stash.webp",
                "previewable": False,
            }

        if kind in ("clothing", "clothing_set", "complect", "tattoo", "tattoo_set", "room", "camera"):
            has_target = any(
                drop.get(k) is not None
                for k in ("itemId", "id", "clothingId", "tattooId", "cameraId", "roomId", "setId")
            )
            return {
                **drop,
                "previewable": bool(has_target) if drop.get("previewable") is not False else False,
            }

        return {
            **drop,
            "previewable": False,
        }

    @classmethod
    def reclassify_drop_items(cls, drops: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Идемпотентно переклассифицирует список дропов (включая старые записи из БД)."""
        if not isinstance(drops, list):
            return []
        return [cls.normalize_drop_item(d) if isinstance(d, dict) else d for d in drops]

    @classmethod
    def enrich_drop(
        cls,
        drop: Dict[str, Any],
        owned_clothing: Optional[Set[int]] = None,
        owned_tattoos: Optional[Set[int]] = None,
        owned_cameras: Optional[Set[int]] = None,
    ) -> Dict[str, Any]:
        """Обогащает существующий drop-объект (включая старые записи из БД) метаданными зон и убирает тавтологии."""
        if not isinstance(drop, dict):
            return drop
        drop = cls.normalize_drop_item(drop)
        cls.load_cosmetic_catalog()
        kind = str(drop.get("kind") or drop.get("type") or "").lower()
        if kind not in ("clothing", "clothing_set", "complect", "tattoo", "tattoo_set", "room", "camera"):
            return drop

        rebuilt = cls._build_cosmetic_drop(drop, kind)
        if not rebuilt:
            return drop

        merged = {**drop, **rebuilt}
        sname = str(merged.get("setName") or merged.get("set_name") or "").strip()
        if merged.get("kind") == "clothing" and sname:
            set_ids = cls._clothing_set_ids.get(sname, [])
            if set_ids:
                merged["setTotalCount"] = len(set_ids)
                if owned_clothing is not None:
                    owned_cnt = sum(1 for cid in set_ids if cid in owned_clothing)
                    merged["setOwnedCount"] = owned_cnt
                    merged["subtitle"] = f"Шмот {owned_cnt}/{len(set_ids)}"
        elif merged.get("kind") == "tattoo" and sname:
            set_ids = cls._tattoo_set_ids.get(sname, [])
            if set_ids:
                merged["setTotalCount"] = len(set_ids)
                if owned_tattoos is not None:
                    owned_cnt = sum(1 for tid in set_ids if tid in owned_tattoos)
                    merged["setOwnedCount"] = owned_cnt
                    merged["subtitle"] = f"Наколка {owned_cnt}/{len(set_ids)}"
        elif merged.get("kind") == "room":
            cam_id = merged.get("cameraId") or merged.get("itemId")
            if owned_cameras is not None and cam_id is not None:
                merged["isOwned"] = int(cam_id) in owned_cameras
        return merged

    @classmethod
    def enrich_drops_with_set_progress(
        cls,
        drops: Any,
        owned_tattoo_ids: Optional[Set[int]] = None,
        owned_clothing_ids: Optional[Set[int]] = None,
        raw_claim_payload: Optional[Dict[str, Any]] = None,
        before_tattoo_ids: Optional[Set[int]] = None,
        before_clothing_ids: Optional[Set[int]] = None,
        already_completed_set_ids: Optional[Set[str]] = None,
        preserve_existing_progress: bool = False,
    ) -> List[Dict[str, Any]]:
        """Обогащает дропы наколок и одежды точным прогрессом X/N, эффектами сета и флагом полного сбора."""
        if not isinstance(drops, list):
            return []
        idx = SetCatalogIndex.get_instance()
        payload = raw_claim_payload if isinstance(raw_claim_payload, dict) else {}
        payload_completed_flag = bool(payload.get("setCompleted") or payload.get("isSetCompleted"))
        payload_completed_names = {
            str(x).strip().lower()
            for x in (payload.get("completedSets") or [])
            if isinstance(x, (str, int))
        }
        skip_completed_ids = {str(x).strip() for x in (already_completed_set_ids or set()) if x is not None}

        out: List[Dict[str, Any]] = []
        for raw_drop in drops:
            if not isinstance(raw_drop, dict):
                out.append(raw_drop)
                continue
            d = cls.normalize_drop_item(raw_drop)
            kind = str(d.get("kind") or d.get("type") or "").lower()
            if kind not in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect"):
                out.append(d)
                continue

            rebuilt = cls._build_cosmetic_drop(d, kind)
            merged = {**d, **rebuilt} if rebuilt else dict(d)
            set_info = idx.resolve(merged)

            is_tattoo = kind in ("tattoo", "tattoo_set")
            raw_id = merged.get("tattooId") if is_tattoo else merged.get("clothingId")
            if raw_id is None:
                raw_id = merged.get("itemId") or merged.get("id")
            try:
                item_id_int = int(raw_id) if raw_id is not None else None
            except (TypeError, ValueError):
                item_id_int = None

            part_ids: Set[int] = set(set_info["part_ids"]) if set_info else set()
            total_parts = (set_info["total_parts"] if set_info else None) or merged.get("total_parts") or merged.get("setTotalCount") or merged.get("total")
            try:
                total_parts = int(total_parts) if total_parts is not None else None
            except (TypeError, ValueError):
                total_parts = None

            owned_set_arg = owned_tattoo_ids if is_tattoo else owned_clothing_ids
            before_set_arg = before_tattoo_ids if is_tattoo else before_clothing_ids
            owned_count: Optional[int] = None
            owned_before: Optional[int] = None
            prev_owned_raw = merged.get("owned_count") if merged.get("owned_count") is not None else merged.get("setOwnedCount")
            if preserve_existing_progress and prev_owned_raw is not None:
                try:
                    owned_count = int(prev_owned_raw)
                    if total_parts:
                        owned_count = min(total_parts, max(0, owned_count))
                except (TypeError, ValueError):
                    owned_count = None
            if owned_count is None and owned_set_arg is not None:
                owned_ints = {int(x) for x in owned_set_arg if x is not None}
                matched = (owned_ints & part_ids) if part_ids else set()
                if item_id_int is not None and (not part_ids or item_id_int in part_ids):
                    matched = matched | {item_id_int}
                owned_count = min(total_parts, len(matched)) if total_parts else len(matched)
                if before_set_arg is not None and part_ids:
                    before_ints = {int(x) for x in before_set_arg if x is not None}
                    owned_before = min(total_parts, len(before_ints & part_ids)) if total_parts else len(before_ints & part_ids)
            elif owned_count is None:
                if prev_owned_raw is not None:
                    try:
                        owned_count = int(prev_owned_raw)
                        if total_parts:
                            owned_count = min(total_parts, max(0, owned_count))
                    except (TypeError, ValueError):
                        owned_count = None

            set_name = (
                (set_info["set_name"] if set_info else None)
                or merged.get("set_name")
                or merged.get("setName")
                or merged.get("name")
                or "Комплект"
            )
            set_id = (set_info["set_id"] if set_info else None) or merged.get("set_id") or merged.get("setId") or set_name
            set_bonuses = (set_info["bonuses"] if set_info else None) or merged.get("set_bonuses") or []
            set_bonus_text = (set_info["bonus_text"] if set_info else "") or str(merged.get("set_bonus_text") or "").strip()

            already_completed = False
            if total_parts and total_parts > 0 and owned_before is not None and owned_before >= total_parts:
                already_completed = True
            elif str(set_id) in skip_completed_ids:
                already_completed = True

            if already_completed:
                continue

            set_progress = f"{owned_count}/{total_parts}" if (owned_count is not None and total_parts) else None
            set_completed = bool(
                (total_parts and total_parts > 0 and owned_count is not None and owned_count >= total_parts and (owned_before is None or owned_before < total_parts))
                or merged.get("set_completed") is True
                or (payload_completed_flag and len(drops) == 1)
                or (str(set_name).strip().lower() in payload_completed_names)
            )

            if set_progress and set_bonus_text:
                display_name = f"{set_name} {set_progress} - {set_bonus_text}"
            elif set_progress:
                display_name = f"{set_name} {set_progress}"
            elif total_parts and set_bonus_text:
                display_name = f"{set_name} ({total_parts} шт.) - {set_bonus_text}"
            elif set_bonus_text:
                display_name = f"{set_name} - {set_bonus_text}"
            else:
                display_name = str(set_name)

            merged.update({
                "set_id": set_id,
                "setId": set_id,
                "set_name": set_name,
                "setName": set_name,
                "owned_count": owned_count,
                "setOwnedCount": owned_count,
                "total_parts": total_parts,
                "setTotalCount": total_parts,
                "set_progress": set_progress,
                "set_bonus_text": set_bonus_text,
                "set_bonuses": set_bonuses,
                "set_completed": set_completed,
                "display_name": display_name,
                "part_name": merged.get("part_name") or merged.get("name") or merged.get("zoneLabel") or "",
                "title": display_name,
                "subtitle": set_bonus_text or (f"Прогресс {set_progress}" if set_progress else ""),
                "previewable": bool(item_id_int is not None or merged.get("setId") is not None) if merged.get("previewable") is not False else False,
            })
            out.append(merged)
        return out

    @classmethod
    def enrich_drops(
        cls,
        drops: Any,
        owned_clothing: Optional[Set[int]] = None,
        owned_tattoos: Optional[Set[int]] = None,
        owned_cameras: Optional[Set[int]] = None,
    ) -> List[Dict[str, Any]]:
        if not isinstance(drops, list):
            return []
        return [
            cls.enrich_drop(
                d,
                owned_clothing=owned_clothing,
                owned_tattoos=owned_tattoos,
                owned_cameras=owned_cameras,
            )
            for d in drops
        ]

    @classmethod
    def merge_inventory_diff_drops(
        cls,
        parsed: Dict[str, Any],
        new_clothing_ids: Any = (),
        new_tattoo_ids: Any = (),
        new_camera_ids: Any = (),
    ) -> int:
        """
        Страховочный Pre/Post-Claim Inventory Diff: добавляет выпавшие вещи комплекта,
        наколки и хаты в parsed['drops'] без дубликатов по (kind, itemId).
        """
        drops = parsed.setdefault("drops", [])
        existing_keys = {
            (str(d.get("kind") or d.get("type") or "").lower(), str(d.get("itemId") or d.get("id") or ""))
            for d in drops
            if isinstance(d, dict) and (d.get("itemId") is not None or d.get("id") is not None)
        }
        added = 0
        for kind_name, id_pool in (
            ("clothing", new_clothing_ids or ()),
            ("tattoo", new_tattoo_ids or ()),
            ("room", new_camera_ids or ()),
        ):
            for raw_id in id_pool:
                try:
                    iid = int(raw_id)
                except (TypeError, ValueError):
                    continue
                if (kind_name, str(iid)) in existing_keys:
                    continue
                built = cls._build_cosmetic_drop(iid, kind_name)
                if built:
                    drops.append(built)
                    existing_keys.add((kind_name, str(iid)))
                    added += 1

        if added > 0:
            meta_j = parsed.setdefault("meta_json", {})
            meta_j["reward_lines"] = cls.format_boss_rewards_lines(parsed)
        return added

    @staticmethod
    def _resolve_boss_name(payload: Dict[str, Any], boss_name: Optional[str] = None) -> str:
        if boss_name and str(boss_name).strip() and str(boss_name).strip().lower() != "босс":
            return str(boss_name).strip()
        boss_obj = payload.get("boss") if isinstance(payload.get("boss"), dict) else {}
        for cand in (
            payload.get("bossName"),
            payload.get("title"),
            boss_obj.get("name"),
            boss_obj.get("title"),
        ):
            if cand and str(cand).strip() and str(cand).strip().lower() != "босс":
                return str(cand).strip()
        bid = payload.get("bossId") or boss_obj.get("id")
        if bid is not None:
            try:
                from client.api.boss import _load_bosses_catalog, FALLBACK_BOSSES
                for item in (_load_bosses_catalog() or FALLBACK_BOSSES):
                    if str(item.get("id")) == str(bid):
                        nm = item.get("name") or item.get("title")
                        if nm:
                            return str(nm)
            except Exception:
                pass
            return f"Босс #{bid}"
        return "Босс"

    @staticmethod
    def _normalize_currency(key: str) -> Optional[str]:
        k = key.lower().strip()
        if k.startswith("reward"):
            k = k[6:].strip()
        if k in ("authority", "auth"):
            return "authority"
        if k in ("respect",):
            return "respect"
        if k in ("cigarettes", "cigs"):
            return "cigarettes"
        if k in ("sugar",):
            return "sugar"
        if k in ("rubles", "rub", "coins"):
            return "rubles"
        if k in ("paper", "toiletpaper", "toilet_paper"):
            return "paper"
        if k in ("authority", "auth", "avtoritet"):
            return "authority"
        if k in ("soap",):
            return "soap"
        if k in ("keys", "key"):
            return "keys"
        if k in ("energy",):
            return "energy"
        if k in ("biceps", "bic"):
            return "biceps"
        if k in ("intellect", "intel"):
            return "intellect"
        if k in ("rating",):
            return "rating"
        if k in ("talents", "talentpoints", "talent_points", "freepoints"):
            return "talents"
        if k in ("poison", "yad"):
            return "poison"
        if k in ("knife", "finka"):
            return "knife"
        if k in ("gunshot", "samopal", "pistol"):
            return "gunshot"
        if k in ("experience", "exp"):
            return "experience"
        if k in ("signet", "signets"):
            return "signets"
        if k in ("chips",):
            return "chips"
        if k in ("votes", "vote"):
            return "votes"
        if k in ("stew", "tushenka"):
            return "stew"
        if k in ("sprats", "sprat", "shproty"):
            return "sprats"
        if k in ("condensed_milk", "milk", "sgushenka"):
            return "condensed_milk"
        if k in ("hides", "hide", "nyachki"):
            return "hides"
        if k in ("armband_5", "armband"):
            return "armband_5"
        return None

    @staticmethod
    def format_boss_mode(mode: Optional[Any] = None, is_solo: bool = False) -> str:
        if is_solo:
            return "В одного"
        if mode is None:
            return ""
        raw = str(mode).strip()
        if not raw:
            return ""
        return MODE_TITLES.get(raw.lower(), raw)

    @staticmethod
    def format_boss_rewards_lines(parsed: Dict[str, Any]) -> List[str]:
        cur_emoji = {
            "cigarettes": "🚬",
            "authority": "🤘",
            "rubles": "💵",
            "sugar": "🍬",
            "paper": "🧻",
            "soap": "🧼",
            "keys": "🔑",
            "respect": "⭐",
            "energy": "⚡",
            "talents": "🧠",
            "poison": "☠️",
            "knife": "🔪",
            "gunshot": "🔫",
            "sprats": "🐟",
            "stew": "🥫",
            "condensed_milk": "🥛",
        }
        lines: List[str] = []
        for rw in parsed.get("rewards") or []:
            em = cur_emoji.get(rw.get("currency"), "🎁")
            lines.append(f"{em} {rw.get('label')}: +{rw.get('amount')}")
        for dr in parsed.get("drops") or []:
            kind = str(dr.get("kind") or dr.get("type") or "").lower()
            em = (
                "📦" if kind == "stash"
                else ("🎒" if kind == "stashed_gear"
                else ("🏠" if kind == "room"
                else ("👕" if kind == "clothing"
                else ("🧩" if kind in ("tattoo", "complect") else "🎁"))))
            )
            if kind == "stashed_gear":
                clean_nm = clean_stashed_gear_name(dr.get("item_name") or dr.get("name") or dr.get("title") or "") or "Предмет"
                lines.append(f"{em} Заныканный шмот: {clean_nm}")
            elif kind in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect"):
                disp = dr.get("display_name") or dr.get("title") or dr.get("name") or "Предмет"
                lines.append(f"{em} {str(disp).replace('—', '-')}")
            else:
                title = dr.get("title") or dr.get("name") or "Предмет"
                sub = dr.get("subtitle") or dr.get("set_name")
                if sub and sub.lower() not in title.lower():
                    lines.append(f"{em} {title} ({sub})")
                else:
                    lines.append(f"{em} {title}")
        return lines

    @staticmethod
    def format_boss_rewards_inline(parsed: Dict[str, Any], *, include_drops: bool = True) -> str:
        """Форматирует награды (и опционально выпавшие предметы) в одну строку для Telegram."""
        parts: List[str] = []
        for rw in parsed.get("rewards") or []:
            lbl = rw.get("label") or rw.get("name") or rw.get("currency") or "Ресурс"
            amt = rw.get("amount") or 0
            parts.append(f"{lbl} +{amt}")
        if not include_drops:
            return ", ".join(parts)
        for dr in parsed.get("drops") or []:
            kind = str(dr.get("kind") or dr.get("type") or "").lower()
            if kind == "stashed_gear":
                clean_nm = clean_stashed_gear_name(dr.get("item_name") or dr.get("name") or dr.get("title") or "") or "Предмет"
                parts.append(f"Заныканный шмот: {clean_nm}")
            elif kind in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect"):
                disp = dr.get("display_name") or dr.get("title") or dr.get("name") or "Предмет"
                parts.append(str(disp).replace("—", "-"))
            else:
                title = dr.get("title") or dr.get("name") or "Предмет"
                sub = dr.get("subtitle")
                if sub and sub.lower() not in title.lower():
                    parts.append(f"{title} ({sub})")
                else:
                    parts.append(str(title))
        return ", ".join(parts)

    @classmethod
    def parse_boss_claim(
        cls,
        payload: Dict[str, Any],
        boss_name: Optional[str] = None,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Парсинг ответа при сборе награды за босса (POST /api/boss/claim)."""
        rewards: List[Dict[str, Any]] = []
        drops: List[Dict[str, Any]] = []

        raw_rewards = payload.get("rewards") or payload.get("reward") or {}

        # 1. Если награды в виде массива [{"type": "authority", "amount": 1000}, ...]
        if isinstance(raw_rewards, list):
            for item in raw_rewards:
                if isinstance(item, dict):
                    t = item.get("type") or item.get("currency")
                    amt = item.get("amount") or item.get("value") or 0
                    c_key = cls._normalize_currency(str(t))
                    if c_key and amt > 0:
                        rewards.append({
                            "currency": c_key,
                            "label": CURRENCY_LABELS.get(c_key, c_key),
                            "amount": int(amt),
                        })
                    elif str(t).lower() in ("keys", "key", "vbox", "chest"):
                        drops.append({
                            "kind": "item",
                            "title": "Ключи" if "key" in str(t).lower() else "Сундук",
                            "subtitle": f"+{amt} шт.",
                        })

        # 2. Если награды в виде словаря
        source_dict = raw_rewards if isinstance(raw_rewards, dict) and raw_rewards else payload
        for k, v in source_dict.items():
            c_key = cls._normalize_currency(k)
            if c_key and isinstance(v, (int, float)) and v > 0:
                # Избегаем дубликатов
                if not any(r["currency"] == c_key for r in rewards):
                    rewards.append({
                        "currency": c_key,
                        "label": CURRENCY_LABELS.get(c_key, c_key),
                        "amount": int(v),
                    })

        # Также проверяем сам payload на случай, если часть валют лежит на верхнем уровне
        if source_dict is not payload:
            for k, v in payload.items():
                c_key = cls._normalize_currency(k)
                if c_key and isinstance(v, (int, float)) and v > 0:
                    if not any(r["currency"] == c_key for r in rewards):
                        rewards.append({
                            "currency": c_key,
                            "label": CURRENCY_LABELS.get(c_key, c_key),
                            "amount": int(v),
                        })

        # 3. Валюты внутри payload / data / result / rewards / globalReward / personalReward / loot
        data_sub = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        result_sub = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        rw_dict = raw_rewards if isinstance(raw_rewards, dict) else {}
        containers = [
            payload,
            data_sub,
            result_sub,
            rw_dict,
            payload.get("globalReward") if isinstance(payload.get("globalReward"), dict) else {},
            payload.get("personalReward") if isinstance(payload.get("personalReward"), dict) else {},
            payload.get("loot") if isinstance(payload.get("loot"), dict) else {},
            rw_dict.get("globalReward") if isinstance(rw_dict.get("globalReward"), dict) else {},
            rw_dict.get("personalReward") if isinstance(rw_dict.get("personalReward"), dict) else {},
            rw_dict.get("loot") if isinstance(rw_dict.get("loot"), dict) else {},
            rw_dict.get("reward") if isinstance(rw_dict.get("reward"), dict) else {},
            rw_dict.get("garant") if isinstance(rw_dict.get("garant"), dict) else {},
            rw_dict.get("guaranteed") if isinstance(rw_dict.get("guaranteed"), dict) else {},
            rw_dict.get("chance") if isinstance(rw_dict.get("chance"), dict) else {},
            rw_dict.get("bonus") if isinstance(rw_dict.get("bonus"), dict) else {},
            rw_dict.get("resources") if isinstance(rw_dict.get("resources"), dict) else {},
            data_sub.get("globalReward") if isinstance(data_sub.get("globalReward"), dict) else {},
            result_sub.get("globalReward") if isinstance(result_sub.get("globalReward"), dict) else {},
        ]
        consumed_keys = {
            "success", "result", "status", "outcome", "win", "isWin", "isVictory", "victory", "won", "isDefeat",
            "bossId", "bossName", "title", "mode", "solo", "isSolo", "sessionId", "claimId",
            "rewards", "reward", "currencies", "globalReward", "personalReward", "loot", "drops", "items",
            "droppedItems", "newItems", "resources", "garant", "guaranteed", "chance", "bonus", "stats",
            "rewardSets", "soloSetReward", "tattoo", "tattoos", "clothing", "clothes", "wardrobe",
            "complect", "complects", "room", "rooms", "camera", "chambers", "hata",
            "collectionDrop", "collections", "stashes", "nyachki", "caches",
            "hiddenItems", "stashedGear", "stashGear", "stashGearReward", "stashGearDrops",
            "stashgearDrops", "stashGearDrop", "stashgearDrop", "stashParts", "craftParts",
            "bossChestDrop", "zanykanny", "chests", "bauls",
            "topDamage", "rublesByDamage", "authorityByDamage", "bonusKeysByDamage",
            "playerStats", "combosForBoss", "newAchievements", "lastKillers", "lastComboSolver",
            "boss", "player", "message", "error", "time", "startedAt", "endsAt", "hp", "maxHp", "currentHp",
        }
        def _add_reward_amt(c_key: str, amt_val: Any) -> None:
            try:
                amt_int = int(float(amt_val))
            except (TypeError, ValueError):
                return
            if amt_int <= 0:
                return
            for existing_rw in rewards:
                if existing_rw["currency"] == c_key:
                    return
            rewards.append({
                "currency": c_key,
                "label": CURRENCY_LABELS.get(c_key, c_key),
                "amount": amt_int,
            })

        def _add_or_sum_reward(c_key: str, amt_val: Any) -> None:
            try:
                amt_int = int(float(amt_val))
            except (TypeError, ValueError):
                return
            if amt_int <= 0:
                return
            for existing_rw in rewards:
                if existing_rw["currency"] == c_key:
                    existing_rw["amount"] = int(existing_rw["amount"]) + amt_int
                    return
            rewards.append({
                "currency": c_key,
                "label": CURRENCY_LABELS.get(c_key, c_key),
                "amount": amt_int,
            })

        for container in containers:
            if not container:
                continue
            for block_name in ("currencies", "resources"):
                cur_block = container.get(block_name)
                if isinstance(cur_block, dict):
                    for k, v in cur_block.items():
                        raw_k = str(k or "").strip()
                        c_key = cls._normalize_currency(raw_k) or (raw_k.lower() if raw_k else None)
                        if c_key:
                            _add_reward_amt(c_key, v)
                elif isinstance(cur_block, list):
                    for item in cur_block:
                        if isinstance(item, dict):
                            t = item.get("type") or item.get("currency") or item.get("key") or item.get("name")
                            amt = item.get("amount") or item.get("value") or item.get("count") or item.get("quantity") or 0
                            raw_t = str(t or "").strip()
                            c_key = cls._normalize_currency(raw_t) or (raw_t.lower() if raw_t else None)
                            if c_key:
                                _add_reward_amt(c_key, amt)
            for k in (
                "authority", "cigarettes", "rubles", "sugar", "toiletPaper", "paper",
                "soap", "keys", "respect", "energy", "talents", "talentPoints",
                "poison", "knife", "gunshot", "experience", "exp", "signet", "signets",
                "chips", "votes", "sprats", "Sprats", "stew", "condensed_milk",
            ):
                val = container.get(k)
                if val is not None and not isinstance(val, (bool, dict, list)):
                    c_key = cls._normalize_currency(k)
                    if c_key:
                        _add_reward_amt(c_key, val)

        # Доп. бонусы за урон из rewards (rublesByDamage, authorityByDamage, bonusKeysByDamage)
        for dmg_src in (payload, rw_dict, data_sub, result_sub):
            if not dmg_src:
                continue
            if dmg_src.get("rublesByDamage"):
                _add_or_sum_reward("rubles", dmg_src.get("rublesByDamage"))
            if dmg_src.get("authorityByDamage"):
                _add_or_sum_reward("authority", dmg_src.get("authorityByDamage"))
            if dmg_src.get("bonusKeysByDamage"):
                _add_or_sum_reward("keys", dmg_src.get("bonusKeysByDamage"))

        # 3.1. Нычки / предметы коллекций, заныканный шмот, баулы
        if not cls._collection_item_map:
            cls.load_collection_catalog()
        for c_src in containers:
            if not c_src:
                continue
            for stash_key in ("collectionDrop", "collections", "stashes", "nyachki", "caches"):
                raw_st = c_src.get(stash_key)
                if not raw_st:
                    continue
                st_list = raw_st if isinstance(raw_st, list) else [raw_st]
                for st in st_list:
                    if isinstance(st, (int, str)):
                        st = {"itemId": st}
                    if not isinstance(st, dict):
                        continue
                    sid = st.get("itemId") or st.get("id")
                    s_img = str(st.get("imageUrl") or st.get("image") or "").strip()
                    col_lbl = (
                        (cls._collection_item_map.get(str(sid)) if sid is not None else None)
                        or (cls._collection_image_map.get(s_img) if s_img else None)
                        or (cls._collection_image_map.get(s_img.rsplit("/", 1)[-1]) if s_img else None)
                    )
                    s_name = st.get("name") or st.get("title") or (f"Нычка: {col_lbl}" if col_lbl else f"Нычка #{sid or ''}".strip())
                    drops.append(cls.normalize_drop_item({
                        "kind": "stash",
                        "type": "stash",
                        "_explicit_stash": True,
                        "title": s_name if str(s_name).startswith("Нычка") else f"Нычка: {s_name}",
                        "subtitle": f"Коллекция «{col_lbl}»" if col_lbl else "Предмет коллекции",
                        "itemId": sid,
                        "icon": "/static/assets/icons/stash.webp",
                        "imageUrl": s_img or None,
                    }))

            for gear_key in (
                "hiddenItems", "stashedGear", "stashGear", "stashGearReward",
                "stashGearDrops", "stashgearDrops", "stashGearDrop", "stashgearDrop",
                "stashParts", "craftParts", "bossChestDrop", "zanykanny", "chests", "bauls",
            ):
                raw_gr = c_src.get(gear_key)
                if not raw_gr:
                    continue
                gr_list = raw_gr if isinstance(raw_gr, list) else [raw_gr]
                for gr in gr_list:
                    if isinstance(gr, dict):
                        g_name = gr.get("name") or gr.get("title") or "Трофей"
                        g_cnt = gr.get("count") or gr.get("amount") or gr.get("qty") or 1
                        prefix = "Баул / Сундук" if gear_key in ("chests", "bauls", "bossChestDrop") else "Заныканный шмот"
                        drops.append({
                            "kind": "stashed_gear",
                            "type": "stashed_gear",
                            "title": f"{prefix}: {g_name}",
                            "subtitle": f"x{g_cnt}" if int(g_cnt or 1) > 1 else prefix,
                            "icon": "/static/assets/icons/stashed_gear.webp",
                            "itemId": gr.get("id") or gr.get("itemId") or gr.get("partId"),
                            "previewable": False,
                        })
                    elif isinstance(gr, (str, int)):
                        drops.append({
                            "kind": "stashed_gear",
                            "type": "stashed_gear",
                            "title": f"Заныканный шмот: {gr}",
                            "subtitle": "Заныканный шмот",
                            "icon": "/static/assets/icons/stashed_gear.webp",
                            "previewable": False,
                        })

        # 4. Разбор дропов татуировок, шмота и хат по всем контейнерам (с дедупликацией)
        cosmetic_drops: List[Dict[str, Any]] = []
        seen_cosmetics: set = set()

        def _push_cosmetic(c_item: Optional[Dict[str, Any]]) -> None:
            if not c_item:
                return
            dedup_key = (str(c_item.get("kind")), str(c_item.get("itemId") or ""), str(c_item.get("title") or ""))
            if dedup_key in seen_cosmetics:
                return
            seen_cosmetics.add(dedup_key)
            drops.append(c_item)
            cosmetic_drops.append(c_item)

        for c_src in containers:
            if not c_src:
                continue
            r_sets = c_src.get("rewardSets")
            if isinstance(r_sets, list):
                for r_set in r_sets:
                    if isinstance(r_set, dict):
                        r_kind = str(r_set.get("kind") or r_set.get("type") or "tattoo").lower()
                        _push_cosmetic(cls._build_cosmetic_drop(r_set, r_kind))
                    elif isinstance(r_set, str):
                        _push_cosmetic(cls._build_cosmetic_drop(r_set, "tattoo"))

            s_set = c_src.get("soloSetReward")
            if isinstance(s_set, dict):
                _push_cosmetic(cls._build_cosmetic_drop(s_set, str(s_set.get("kind") or s_set.get("type") or "tattoo").lower()))

            for key_name, default_kind in (
                ("tattoo", "tattoo"), ("tattoos", "tattoo"), ("newTattoos", "tattoo"),
                ("droppedTattoos", "tattoo"), ("tattooId", "tattoo"), ("tattooIds", "tattoo"),
                ("clothing", "clothing"), ("clothes", "clothing"), ("cloth", "clothing"),
                ("newClothes", "clothing"), ("droppedClothing", "clothing"), ("setItem", "clothing"),
                ("clothingId", "clothing"), ("clothingIds", "clothing"),
                ("room", "room"), ("rooms", "room"), ("newRooms", "room"),
                ("camera", "room"), ("cameras", "room"), ("droppedCamera", "room"),
                ("cameraId", "room"), ("roomId", "room"), ("roomCameraId", "room"),
            ):
                raw_cos = c_src.get(key_name)
                if not raw_cos:
                    continue
                cos_list = raw_cos if isinstance(raw_cos, list) else [raw_cos]
                for entry in cos_list:
                    _push_cosmetic(cls._build_cosmetic_drop(entry, default_kind))

            for list_key in ("rewards", "reward", "items", "drops", "droppedItems", "newItems"):
                raw_items = c_src.get(list_key)
                if not isinstance(raw_items, list):
                    continue
                for entry in raw_items:
                    if not isinstance(entry, dict):
                        continue
                    e_type = str(entry.get("type") or entry.get("kind") or "").lower()
                    if (
                        e_type in ("stashed_gear", "stash_gear", "stashgear", "stashgear_reward", "hidden_item", "zanykanny")
                        or entry.get("stashGearId") is not None
                        or entry.get("stashgearId") is not None
                        or entry.get("partId") is not None
                        or entry.get("craftPartId") is not None
                    ):
                        g_name = entry.get("name") or entry.get("title") or "Часть снаряжения"
                        g_cnt = entry.get("count") or entry.get("amount") or entry.get("qty") or 1
                        drops.append({
                            "kind": "stashed_gear",
                            "type": "stashed_gear",
                            "title": g_name if str(g_name).startswith("Заныкан") else f"Заныканный шмот: {g_name}",
                            "subtitle": f"x{g_cnt}" if int(g_cnt or 1) > 1 else "Заныканный шмот",
                            "icon": "/static/assets/icons/stashed_gear.webp",
                            "itemId": entry.get("id") or entry.get("itemId") or entry.get("partId"),
                            "previewable": False,
                        })
                    elif e_type in ("stash", "nycka", "hides"):
                        s_name = entry.get("name") or entry.get("title") or "Нычка"
                        drops.append({
                            "kind": "stash",
                            "type": "stash",
                            "title": s_name if str(s_name).startswith("Нычка") else f"Нычка: {s_name}",
                            "subtitle": "Предмет коллекции",
                            "icon": "/static/assets/icons/stash.webp",
                            "itemId": entry.get("id") or entry.get("itemId"),
                            "previewable": False,
                        })
                    elif e_type in ("tattoo", "tattoo_set", "clothing", "clothing_set", "cloth", "wear", "room", "camera", "chamber"):
                        _push_cosmetic(cls._build_cosmetic_drop(entry, e_type))
                    elif entry.get("tattooId") is not None:
                        _push_cosmetic(cls._build_cosmetic_drop(entry, "tattoo"))
                    elif entry.get("clothingId") is not None:
                        _push_cosmetic(cls._build_cosmetic_drop(entry, "clothing"))
                    elif entry.get("cameraId") is not None or entry.get("roomId") is not None:
                        _push_cosmetic(cls._build_cosmetic_drop(entry, "room"))

        # Ключи за победу
        keys_won = payload.get("keys") or (raw_rewards.get("keys") if isinstance(raw_rewards, dict) else None)
        if isinstance(keys_won, (int, float)) and keys_won > 0:
            if not any(r["currency"] == "keys" for r in rewards):
                rewards.append({
                    "currency": "keys",
                    "label": "Ключи",
                    "amount": int(keys_won),
                })

        # Zero-loss fallback для любых новых/нестандартных полей внутри raw_rewards / loot
        for extra_src in (raw_rewards if isinstance(raw_rewards, dict) else {}, payload.get("loot") if isinstance(payload.get("loot"), dict) else {}):
            for ek, ev in extra_src.items():
                if ek in consumed_keys or cls._normalize_currency(ek):
                    continue
                if isinstance(ev, (int, float)) and ev > 0:
                    logger.warning("DropParser zero-loss fallback numeric key=%s val=%s", ek, ev)
                    drops.append({"kind": "other", "type": "other", "title": str(ek), "subtitle": f"+{int(ev)}"})
                elif isinstance(ev, dict) and ev:
                    nm = ev.get("name") or ev.get("title") or str(ek)
                    logger.warning("DropParser zero-loss fallback dict key=%s", ek)
                    drops.append({"kind": "other", "type": "other", "title": str(nm), "subtitle": str(ek)})

        drops = cls.reclassify_drop_items(drops)

        # Заголовок в едином формате: "Победа над боссом: <Имя> (<Режим>)"
        mode_str = cls.format_boss_mode(mode, is_solo=bool(payload.get("isSolo") or payload.get("solo")))
        b_name = cls._resolve_boss_name(payload, boss_name)
        title = f"Победа над боссом: {b_name}" + (f" ({mode_str})" if mode_str else "")
        reward_lines = cls.format_boss_rewards_lines({"rewards": rewards, "drops": drops})
        subtitle = "Босс повержен" if reward_lines else "Нет данных о наградах от сервера"
        meta_rewards = [
            {
                "type": "currency",
                "key": rw["currency"],
                "name": rw["label"],
                "amount": rw["amount"],
                "icon": f"assets/icons/{rw['currency']}.webp",
            }
            for rw in rewards
        ] + [
            {
                "type": dr.get("kind") or dr.get("type") or "item",
                "key": str(dr.get("itemId") or dr.get("setId") or dr.get("title") or "item"),
                "name": dr.get("title") or dr.get("name") or "Предмет",
                "amount": 1,
                "icon": dr.get("imageUrl") or "",
            }
            for dr in drops
        ]

        return {
            "category": "bosses",
            "title": title,
            "subtitle": subtitle,
            "rewards": rewards,
            "drops": drops,
            "meta_json": {
                "type": "boss_victory",
                "outcome": "victory",
                "boss_name": b_name,
                "mode": mode_str or mode,
                "rewards": meta_rewards,
                "cosmetic_drops": cosmetic_drops,
                "reward_lines": reward_lines,
            },
        }

    @classmethod
    def format_space_num(cls, value: int) -> str:
        """Форматирует целое число с пробелами-разделителями разрядов."""
        return f"{int(value):,}".replace(",", " ")

    @classmethod
    def format_hp_percent(cls, remaining_hp: int, max_hp: int) -> str:
        """Форматирует процент оставшегося HP, не схлопывая малые остатки > 0 в 0%."""
        pct = round((remaining_hp / max_hp) * 100.0, 1)
        if pct < 0.1:
            return "<0.1%"
        if pct.is_integer():
            return f"{int(pct)}%"
        return f"{pct:.1f}%"

    @classmethod
    def parse_boss_defeat(
        cls,
        boss_name: Optional[str] = None,
        mode: Optional[str] = None,
        remaining_hp: Optional[int] = None,
        max_hp: Optional[int] = None,
        reason: str = "Время боя вышло, босс не повержен",
        my_damage: Optional[int] = None,
        hp_percent: Optional[float] = None,
        hp_known: Optional[bool] = None,
        personal_damage: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Формирует структурированное уведомление о поражении от босса с достоверным остатком HP."""
        mode_str = cls.format_boss_mode(mode)
        b_name = boss_name.strip() if boss_name and boss_name.strip() else "Босс"
        title = f"Поражение от босса: {b_name}" + (f" ({mode_str})" if mode_str else "")

        raw_rem = int(remaining_hp) if remaining_hp is not None else 0
        raw_max = int(max_hp) if max_hp is not None else 0
        is_valid = raw_rem > 0 and raw_max > 1 and (hp_known is not False)
        rem: Optional[int] = raw_rem if is_valid else None
        mx: Optional[int] = raw_max if raw_max > 1 else None
        pct: Optional[float] = None
        if is_valid and rem is not None and mx is not None:
            pct = float(hp_percent) if hp_percent is not None else round((rem / mx) * 100.0, 1)

        p_dmg = personal_damage if personal_damage is not None else my_damage
        p_dmg_val = int(p_dmg) if p_dmg is not None and int(p_dmg) > 0 else None

        return {
            "category": "bosses",
            "title": title,
            "subtitle": reason,
            "rewards": [],
            "drops": [],
            "meta_json": {
                "type": "boss_defeat",
                "outcome": "defeat",
                "boss_name": b_name,
                "mode": mode_str or mode,
                "remaining_hp": rem,
                "max_hp": mx,
                "boss_hp": rem,
                "hp_percent": pct,
                "hp_known": bool(is_valid),
                "personal_damage": p_dmg_val,
            },
        }

    _collection_item_map: Dict[str, str] = {}
    _collection_image_map: Dict[str, str] = {}
    _collection_catalog_loaded: bool = False
    _last_prune_ts: float = 0.0

    @classmethod
    def load_collection_catalog(cls, path: Optional[str] = None) -> None:
        """Загружает локальный каталог коллекций из JSON-файла при холодном старте."""
        if cls._collection_catalog_loaded and path is None:
            return
        cls._collection_catalog_loaded = True
        try:
            from pathlib import Path
            from core.catalog_cache import get_collections_catalog
            p = Path(path) if path else (Path(__file__).resolve().parent.parent / "storage" / "collections_catalog.json")
            data = get_collections_catalog(p)
            if data:
                cls.update_collection_cache(data)
        except Exception as e:
            logger.debug("Не удалось загрузить каталог коллекций %s: %s", path, e)

    @classmethod
    def update_collection_cache(cls, payload: Any) -> None:
        """Индексирует каталог коллекций (/api/collection/player/full) для точных названий дропов."""
        cols = payload.get("collections", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        for p_group in cols:
            if not isinstance(p_group, dict):
                continue
            prison_title = str(p_group.get("prison") or "").strip()
            for col in p_group.get("collections") or []:
                if not isinstance(col, dict):
                    continue
                col_name = str(col.get("name") or col.get("title") or "").strip()
                if not col_name:
                    continue
                label = f"{col_name} ({prison_title})" if prison_title else col_name
                for itm in col.get("items") or []:
                    if not isinstance(itm, dict):
                        continue
                    iid = itm.get("id")
                    if iid is not None:
                        cls._collection_item_map[str(iid)] = f"{col_name}"
                    img = str(itm.get("image") or itm.get("imageUrl") or "").strip()
                    if img:
                        cls._collection_image_map[img] = label
                        cls._collection_image_map[img.rsplit("/", 1)[-1]] = label

    @classmethod
    def parse_prison_work(
        cls,
        payload: Dict[str, Any],
        prison_name: Optional[str] = None,
        works_count: int = 1,
        is_day: bool = True,
        stage_num: Optional[int] = None,
        prison_id: Optional[int] = None,
        collection_catalog: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Парсинг ответа выполнения ходки в тюрьме (POST /api/player/prison/{id}/work)."""
        rewards: List[Dict[str, Any]] = []
        drops: List[Dict[str, Any]] = []

        cigs = payload.get("rewardCigarettes") or payload.get("cigarettes") or 0
        if cigs > 0:
            rewards.append({
                "currency": "cigarettes",
                "label": "Сигареты",
                "amount": int(cigs),
            })

        auth = payload.get("rewardAuthority") or payload.get("authority") or 0
        if auth > 0:
            rewards.append({
                "currency": "authority",
                "label": "Авторитет",
                "amount": int(auth),
            })

        rating = payload.get("rewardRating") or payload.get("rating") or payload.get("respect") or 0
        if rating > 0:
            rewards.append({
                "currency": "respect" if payload.get("respect") else "rating",
                "label": "Уважение",
                "amount": int(rating),
            })

        rubles = payload.get("rewardRubles") or payload.get("rubles") or 0
        if rubles > 0:
            rewards.append({
                "currency": "rubles",
                "label": "Рубли",
                "amount": int(rubles),
            })

        # Дропы нычек и предметов
        if payload.get("stash") or payload.get("stashes") or payload.get("stashDrop"):
            drops.append({
                "kind": "stash",
                "title": "Нычка",
                "subtitle": "Работа в тюрьме",
            })

        if payload.get("collectionDrop"):
            if collection_catalog is not None:
                cls.update_collection_cache(collection_catalog)
            elif not cls._collection_item_map:
                cls.load_collection_catalog()
            raw_cd = payload["collectionDrop"]
            cd_list = raw_cd if isinstance(raw_cd, list) else [raw_cd]
            for c_drop in cd_list:
                if isinstance(c_drop, (int, str)):
                    c_drop = {"itemId": c_drop}
                elif not isinstance(c_drop, dict):
                    c_drop = {"title": str(c_drop)}
                c_id = c_drop.get("itemId") or c_drop.get("id")
                c_img = str(c_drop.get("imageUrl") or c_drop.get("image") or "").strip()
                col_label = (
                    (cls._collection_item_map.get(str(c_id)) if c_id is not None else None)
                    or (cls._collection_image_map.get(c_img) if c_img else None)
                    or (cls._collection_image_map.get(c_img.rsplit("/", 1)[-1]) if c_img else None)
                )
                c_name = (
                    c_drop.get("title")
                    or c_drop.get("name")
                    or c_drop.get("itemName")
                    or c_drop.get("collectionName")
                    or (f"Коллекция «{col_label}»" if col_label else None)
                    or (f"Предмет коллекции ({prison_name})" if prison_name else "Предмет коллекции")
                )
                sub_txt = f"Нычка: {col_label}" if col_label else (f"Нычка ({prison_name})" if prison_name else "Нычка")
                drops.append({
                    "kind": "stash",
                    "type": "stash",
                    "title": c_name,
                    "subtitle": sub_txt,
                    "itemId": c_id,
                    "imageUrl": c_img or None,
                })

        if payload.get("weaponDrop"):
            w_drop = payload["weaponDrop"]
            w_name = w_drop.get("title") or w_drop.get("weaponType") or "Оружие"
            drops.append({
                "kind": "weapon",
                "title": w_name,
                "subtitle": "Выпало оружие",
            })

        p_name = prison_name or "Тюрьма"
        shift_word = "День" if is_day else "Ночь"
        title = f"{p_name}: {shift_word} {stage_num}" if stage_num else f"{p_name}: {shift_word}"
        return {
            "category": "prisons",
            "title": title,
            "subtitle": f"Кликов: {works_count}",
            "rewards": rewards,
            "drops": drops,
            "meta_json": {
                "type": "prison_action",
                "prison_id": prison_id,
                "prison_name": p_name,
                "is_day": bool(is_day),
                "stage": stage_num,
                "clicks": int(works_count),
            },
        }

    @classmethod
    def parse_business_collect(cls, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Парсинг ответа сбора прибыли бизнесов (POST /api/player/business/collect)."""
        rewards: List[Dict[str, Any]] = []

        rew = payload.get("rewards") or payload
        if isinstance(rew, dict):
            for k, v in rew.items():
                c_key = cls._normalize_currency(k)
                if c_key and isinstance(v, (int, float)) and v > 0:
                    rewards.append({
                        "currency": c_key,
                        "label": CURRENCY_LABELS.get(c_key, c_key),
                        "amount": int(v),
                    })

        return {
            "category": "business",
            "title": "Сбор с тюрем",
            "subtitle": "Прибыль с бизнесов",
            "rewards": rewards,
            "drops": [],
        }

    @classmethod
    def parse_kolsik_roll(cls, payload: Dict[str, Any], currency: str = "paper") -> Dict[str, Any]:
        """Парсинг результата прокрутки у Кольщика."""
        drops: List[Dict[str, Any]] = []
        reward = payload.get("reward") or payload.get("tattoo") or payload
        t_name = reward.get("name") or reward.get("title") or "Наколка"
        t_id = reward.get("id") or reward.get("tattooId")
        sub = f"ID тату: {t_id}" if t_id else "Новая татуировка"
        drops.append({
            "kind": "tattoo",
            "title": t_name,
            "subtitle": sub,
        })
        cur_name = "туалетную бумагу" if currency == "paper" else "рубли"
        return {
            "category": "other",
            "title": "Кольщик (Наколка)",
            "subtitle": f"Набита наколка за {cur_name}",
            "rewards": [],
            "drops": drops,
        }

    @classmethod
    def parse_monthly_claim(cls, payload: Dict[str, Any], tier: Optional[Any] = None) -> Dict[str, Any]:
        """Парсинг наград из ответа сбора Месячных делюг."""
        rewards: List[Dict[str, Any]] = []
        drops: List[Dict[str, Any]] = []

        raw_rewards = payload.get("rewards") or payload.get("reward") or payload
        if isinstance(raw_rewards, list):
            for item in raw_rewards:
                if isinstance(item, dict):
                    t = item.get("type") or item.get("currency")
                    amt = item.get("amount") or item.get("value") or 0
                    c_key = cls._normalize_currency(str(t))
                    if c_key and amt > 0:
                        rewards.append({
                            "currency": c_key,
                            "label": CURRENCY_LABELS.get(c_key, c_key),
                            "amount": int(amt),
                        })
                    else:
                        drops.append({
                            "kind": "item",
                            "title": item.get("name") or str(t),
                            "subtitle": f"+{amt}" if amt else "Награда",
                        })
        elif isinstance(raw_rewards, dict):
            for k, v in raw_rewards.items():
                c_key = cls._normalize_currency(k)
                if c_key and isinstance(v, (int, float)) and v > 0:
                    rewards.append({
                        "currency": c_key,
                        "label": CURRENCY_LABELS.get(c_key, c_key),
                        "amount": int(v),
                    })

        sub = f"Награда за этап {tier}" if tier is not None else "Сбор наград за выполненные этапы"
        return {
            "category": "other",
            "title": "Месячные делюги",
            "subtitle": sub,
            "rewards": rewards,
            "drops": drops,
        }

    @classmethod
    def parse_other(
        cls,
        title: str,
        subtitle: Optional[str] = None,
        rewards: Optional[List[Dict[str, Any]]] = None,
        drops: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Универсальное формирование карточки для категории 'other'."""
        return {
            "category": "other",
            "title": title,
            "subtitle": subtitle,
            "rewards": rewards or [],
            "drops": drops or [],
        }

    @classmethod
    async def save_notification(
        cls,
        account_id: int,
        parsed_data: Dict[str, Any],
        db_engine: Optional[Any] = None,
    ) -> Optional[Notification]:
        """Сохранение уведомления в БД с валидацией и дедупликацией по event_key и сигнатуре боя."""
        from datetime import datetime, timedelta
        from core.database import validate_notification_payload

        category = str(parsed_data.get("category") or "other")
        title = str(parsed_data.get("title") or "")
        subtitle = parsed_data.get("subtitle")
        rewards = parsed_data.get("rewards") or []
        drops = parsed_data.get("drops") or []
        meta_json = parsed_data.get("meta_json") or {}

        is_valid, reason = validate_notification_payload(
            category=category,
            title=title,
            message=subtitle,
            drops=drops,
            meta=meta_json,
            rewards=rewards,
        )
        if not is_valid:
            logger.warning(
                "Отклонено некорректное уведомление (category=%s, title=%r, reason=%s)",
                category,
                title,
                reason,
            )
            return None

        event_key = parsed_data.get("event_key")
        async with get_session(db_engine) as session:
            from sqlalchemy import select
            if event_key:
                existing = await session.scalar(
                    select(Notification).where(
                        Notification.account_id == account_id,
                        Notification.event_key == event_key,
                    )
                )
                if existing:
                    logger.debug("Пропуск дубликата уведомления: event_key=%s", event_key)
                    return existing

            # Дополнительная дедупликация побед над боссом в окне 90 секунд по (boss_id, mode, rewards_signature)
            if category == "bosses" and isinstance(meta_json, dict) and meta_json.get("type") == "boss_victory":
                cutoff_dt = datetime.utcnow() - timedelta(seconds=90)
                recent_rows = (
                    await session.execute(
                        select(Notification).where(
                            Notification.account_id == account_id,
                            Notification.category == "bosses",
                            Notification.created_at >= cutoff_dt,
                        ).order_by(Notification.id.desc()).limit(10)
                    )
                ).scalars().all()
                cur_sig = (
                    str(meta_json.get("boss_id") or meta_json.get("boss_name") or ""),
                    str(meta_json.get("mode") or ""),
                    tuple(sorted((str(r.get("currency")), int(r.get("amount") or 0)) for r in rewards if isinstance(r, dict))),
                )
                for prev in recent_rows:
                    pm = prev.meta_json if isinstance(prev.meta_json, dict) else {}
                    prev_sig = (
                        str(pm.get("boss_id") or pm.get("boss_name") or ""),
                        str(pm.get("mode") or ""),
                        tuple(sorted((str(r.get("currency")), int(r.get("amount") or 0)) for r in (prev.rewards or []) if isinstance(r, dict))),
                    )
                    if prev_sig == cur_sig:
                        logger.debug("Пропуск дубликата победы над боссом в окне 90с: sig=%s", cur_sig)
                        return prev

            notif = Notification(
                account_id=account_id,
                category=category,
                title=title,
                subtitle=subtitle,
                rewards=rewards,
                drops=drops,
                meta_json=meta_json,
                event_key=event_key,
                is_read=False,
            )
            session.add(notif)
            await session.commit()
            await session.refresh(notif)

            unread_cnt = None
            try:
                from sqlalchemy import func, select as sa_select
                unread_cnt = await session.scalar(
                    sa_select(func.count(Notification.id)).where(
                        Notification.account_id == account_id,
                        Notification.is_read == False,  # noqa: E712
                    )
                )
            except Exception:
                unread_cnt = None

        try:
            from core.state_hub import state_hub
            notif_payload = {
                "id": notif.id,
                "category": notif.category,
                "title": notif.title,
                "subtitle": notif.subtitle,
                "rewards": notif.rewards or [],
                "drops": notif.drops or [],
                "meta_json": notif.meta_json or {},
                "event_key": notif.event_key,
                "is_read": bool(notif.is_read),
                "created_at": notif.created_at.isoformat() if notif.created_at else None,
            }
            state_hub.push_notification(account_id, notif_payload, unread_count=unread_cnt)
        except Exception as hub_err:
            logger.debug("StateHub push_notification skipped: %s", hub_err)

        import time
        now_ts = time.monotonic()
        if db_engine is not None and (now_ts - cls._last_prune_ts) >= 600.0:
            cls._last_prune_ts = now_ts
            try:
                from core.config import settings
                from core.database import prune_old_notifications
                await prune_old_notifications(db_engine, days=settings.NOTIFICATIONS_RETENTION_DAYS)
            except Exception as pe:
                logger.debug("Ошибка фоновой очистки старых уведомлений: %s", pe)

        return notif

enrich_drops_with_set_progress = DropParser.enrich_drops_with_set_progress
