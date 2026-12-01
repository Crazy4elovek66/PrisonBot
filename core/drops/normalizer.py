import logging
import re
from typing import Any, Dict, List, Optional, Set

from core.drops.catalog import SetCatalogIndex
from core.drops.constants import (
    _normalize_set_token,
    clean_stashed_gear_name,
    is_stashed_gear_item,
    resolve_zone_label,
)

logger = logging.getLogger("core.drop_parser")


class DropNormalizerMixin:
    """Нормализация дропов, прогресс сетов X/N и diff инвентаря."""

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

