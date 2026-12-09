import logging
from typing import Any, Dict, List, Optional

from core.drops.constants import (
    _normalize_set_token,
    _parse_set_bonuses,
    format_set_bonus_text,
    resolve_zone_label,
)

logger = logging.getLogger("core.drop_parser")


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
        from core.drops import DropParser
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


class DropCatalogMixin:
    """Загрузка и индексация каталогов одежды, наколок, камер и коллекций."""

    @classmethod
    def invalidate_cosmetic_catalog(cls) -> None:
        """Сбрасывает in-memory кэш косметики и индекс сетов для перечитывания с диска."""
        cls._cosmetic_cache_loaded = False
        cls._tattoo_by_id.clear()
        cls._clothing_by_id.clear()
        cls._camera_by_id.clear()
        cls._clothing_set_ids.clear()
        cls._tattoo_set_ids.clear()
        SetCatalogIndex.reset_cache()

    @classmethod
    def load_cosmetic_catalog(cls) -> None:
        """Загружает справочник татуировок, шмота и камер из storage/tattoo_clothing_cache.json."""
        if cls._cosmetic_cache_loaded:
            return
        cls._cosmetic_cache_loaded = True
        try:
            from pathlib import Path
            from core.catalog_cache import get_tattoo_clothing_cache
            cache_path = Path(__file__).resolve().parent.parent.parent / "storage" / "tattoo_clothing_cache.json"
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


    @classmethod
    def load_collection_catalog(cls, path: Optional[str] = None) -> None:
        """Загружает локальный каталог коллекций из JSON-файла при холодном старте."""
        if cls._collection_catalog_loaded and path is None:
            return
        cls._collection_catalog_loaded = True
        try:
            from pathlib import Path
            from core.catalog_cache import get_collections_catalog
            p = Path(path) if path else (Path(__file__).resolve().parent.parent.parent / "storage" / "collections_catalog.json")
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

