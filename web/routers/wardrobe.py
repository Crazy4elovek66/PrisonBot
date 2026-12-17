import asyncio
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update

from client.api.raids import RaidsAPI
from core.database import get_engine, get_or_create_config, get_session, save_player_snapshot
from core.drop_parser import CURRENCY_LABELS, DropParser
from core.models import (
    Account,
    ActionLog,
    BossFriendDamageLog,
    BossPreset,
    BotConfig,
    CachedRaidPost,
    FriendStats,
    FriendsCountSnapshot,
    Notification,
    PlayerSnapshot,
    SentFriendRequest,
    TrackedCandidate,
)
from telegram.raid_channel_scanner import RaidChannelScanner
from web.auth import (
    get_client_ip,
    is_admin_request,
    issue_live_ticket,
    require_admin,
    verify_admin,
    verify_live_stream_auth,
)
from web.deps import (
    ALLOWED_ROUTINE_TARGETS,
    ALLOWED_WEAPONS,
    _finalize_resource_deltas,
    _flight_cache,
    _get_game_http_client,
    _get_hub,
    _hub_source_tag,
    _last_live_biz_data,
    _last_live_player_data,
    _log_action,
    _ping_probe_lock,
    _schedule_hub_refresh,
    _update_game_resources_hub,
    get_runtime,
    global_state_hub,
    invalidate_subcaches,
)
from web.routers.assets import _proxy_asset_url
from web.routers.profile import _build_character_layers

logger = logging.getLogger(__name__)
router = APIRouter()

def _classify_wardrobe_source(desc: str, sdesc: str, sname: str) -> str:
    src_text = f"{desc} {sdesc}".lower()
    full_text = f"{src_text} {sname}".lower()
    # Сначала проверяем точный источник получения (desc / sourceDescription), чтобы имя сета вроде «Кости» не перебивало «Тюрьмы»
    if any(k in src_text for k in ["тюрьм", "ходк", "а. централ", "централ", "крест", "бутырк", "софийк", "в. пятак", "пятак"]):
        return "prisons"
    if "убийство" in src_text or "босс" in src_text:
        return "bosses"
    if "комбо" in full_text:
        return "combo"
    if "слепого кольщика" in full_text or "кольщик" in full_text:
        return "kolsik"
    if any(k in src_text for k in ["покер", "карт", "колес", "фартов", "чемодан", "игр", "бросок кост", "в кост"]):
        return "gambling"
    if "заруб" in full_text:
        return "zaruby"
    if "лагер" in full_text:
        return "camps"
    if "баул" in full_text:
        return "baul"
    if "убийство" in full_text or "босс" in full_text:
        return "bosses"
    if any(k in full_text for k in ["тюрьм", "ходк", "зон", "централ", "крест", "бутырк"]):
        return "prisons"
    if "мастер" in full_text:
        return "masters"
    if "достижен" in full_text:
        return "achievements"
    if "посылк" in full_text:
        return "parcels"
    if any(k in full_text for k in ["акци", "событи", "варить", "шкафчик"]):
        return "events"
    return "other"


def _is_blind_kolsik(item: Dict[str, Any]) -> bool:
    desc = (item.get("description") or "").lower()
    sdesc = (item.get("sourceDescription") or "").lower()
    sname = (item.get("setName") or "").lower()
    img = (item.get("imageUrl") or "").lower()
    rew = (item.get("rewardPreviewUrl") or "").lower()
    return (
        "слепого кольщика" in desc
        or "слепого кольщика" in sdesc
        or "tattoos/kolsik" in img
        or "kolsik.png" in rew
        or "слепой кольщик" in sname
        or "tattoos/skull" in img
        or sname == 'комплект "череп"'
    )


SET_TIER_STAT_MAP = {
    "яду": "poison",
    "яда": "poison",
    "самопалу": "gunshot",
    "самопала": "gunshot",
    "финке": "knife",
    "финки": "knife",
    "энергии": "energy",
}

SET_TIER_STAT_PATTERNS = [
    (re.compile(r"яд", re.I), "poison"),
    (re.compile(r"самопал", re.I), "gunshot"),
    (re.compile(r"финк", re.I), "knife"),
    (re.compile(r"энерги", re.I), "energy"),
    (re.compile(r"бицух", re.I), "biceps"),
    (re.compile(r"лимит\s+атаки\s+босс", re.I), "bossAttackLimit"),
]


def parse_set_description(desc: str, has_item_bonuses: bool = False) -> Optional[Dict[str, Any]]:
    """Парсинг пороговых бонусов сета из setDescription (Module 980493 в Тюряге)."""
    if not desc:
        return None
    m1 = re.search(r"бонус\s+за\s+(\d+)\s+[^:\n]*:\s*([^\n]+)", desc, re.I)
    if m1:
        try:
            threshold = int(m1.group(1))
            bonus_str = m1.group(2)
            bonus: Dict[str, int] = {}
            for bm in re.finditer(r"\+(\d+)\s*к\s+([а-яё]+)", bonus_str, re.I):
                stat_word = bm.group(2).lower()
                stat_key = SET_TIER_STAT_MAP.get(stat_word)
                if stat_key:
                    bonus[stat_key] = bonus.get(stat_key, 0) + int(bm.group(1))
            if bonus and threshold > 0:
                return {"threshold": threshold, "bonus": bonus}
        except Exception:
            pass

    if has_item_bonuses:
        return None

    bonus: Dict[str, int] = {}
    threshold = 0
    for m2 in re.finditer(
        r"увеличивает\s+([^\n]+?)\s+на\s+(\d+)[^\n(]*\(эффект\s+за\s+(?:полный\s+комплект\s+из\s+)?(\d+)",
        desc,
        re.I,
    ):
        stat_raw = m2.group(1)
        val = int(m2.group(2))
        th = int(m2.group(3))
        for pat, stat_key in SET_TIER_STAT_PATTERNS:
            if pat.search(stat_raw):
                bonus[stat_key] = bonus.get(stat_key, 0) + val
                threshold = max(threshold, th)
                break
    if threshold > 0 and bonus:
        return {"threshold": threshold, "bonus": bonus}
    return None


def _extract_item_bonuses(itm: Dict[str, Any]) -> Dict[str, int]:
    """Извлекает все реальные игровые показатели предмета (авторитет, бицуха, энергия, оружие, особые)."""
    bonuses: Dict[str, int] = {}

    def _add_bonus(raw_k: str, raw_v: Any) -> None:
        try:
            val = int(raw_v or 0)
        except (TypeError, ValueError):
            return
        if val <= 0:
            return
        k_low = str(raw_k or "").strip()
        if k_low in ("maxEnergy", "maxenergy"):
            norm_k = "energy"
        elif k_low in ("authorityValue", "giveAuthority", "avtoritet"):
            norm_k = "authority"
        elif k_low in ("rating",):
            norm_k = "respect"
        else:
            norm_k = k_low
        bonuses[norm_k] = bonuses.get(norm_k, 0) + val

    for src_key in ("combat_stats_bonus", "bonuses", "stats"):
        src = itm.get(src_key)
        if isinstance(src, dict):
            for bk, bv in src.items():
                _add_bonus(bk, bv)

    for top_key in (
        "authorityValue", "authority", "giveAuthority",
        "biceps", "energy", "maxEnergy", "respect", "rating",
        "knife", "poison", "gunshot",
    ):
        if itm.get(top_key) is not None:
            # authorityValue и authority не дублируем, берем первый ненулевой
            if top_key in ("authorityValue", "authority", "giveAuthority") and "authority" in bonuses:
                continue
            _add_bonus(top_key, itm.get(top_key))

    return bonuses


def _build_wardrobe_sets(
    items: List[Dict[str, Any]],
    owned_ids: set,
    equipped_zones: Dict[str, Any],
    clothing_front_ids: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    sets_map: Dict[str, Dict[str, Any]] = {}
    front_ids_map = clothing_front_ids if isinstance(clothing_front_ids, dict) else {}
    for itm in items:
        sname = itm.get("setName") or itm.get("name") or "Без сета"
        src_boss_match = re.search(r'за\s+убийство\s+"([^"]+)"', str(itm.get("description") or ""), re.IGNORECASE)
        src_tag = src_boss_match.group(1).strip().lower() if src_boss_match else ""
        set_key = sname
        if set_key in sets_map:
            existing_desc = str(sets_map[set_key].get("description") or "")
            existing_match = re.search(r'за\s+убийство\s+"([^"]+)"', existing_desc, re.IGNORECASE)
            existing_tag = existing_match.group(1).strip().lower() if existing_match else ""
            if src_tag and existing_tag and src_tag != existing_tag:
                set_key = f"{sname}::{src_tag}"
        if set_key not in sets_map:
            sets_map[set_key] = {
                "name": sname,
                "setName": sname,
                "setDescription": itm.get("setDescription") or "",
                "description": itm.get("description") or itm.get("sourceDescription") or "",
                "sourceCategory": _classify_wardrobe_source(itm.get("description") or "", itm.get("sourceDescription") or "", sname),
                "sourceText": itm.get("description") or itm.get("sourceDescription") or "",
                "isSet": bool(itm.get("isSet", True)),
                "parts": [],
            }

        part_source = _classify_wardrobe_source(itm.get("description") or "", itm.get("sourceDescription") or "", sname)
        if sets_map[set_key]["sourceCategory"] == "other" and part_source != "other":
            sets_map[set_key]["sourceCategory"] = part_source
            if not sets_map[set_key]["sourceText"]:
                sets_map[set_key]["sourceText"] = itm.get("description") or itm.get("sourceDescription") or ""

        iid = itm.get("id")
        is_owned = iid in owned_ids
        zone = itm.get("zone") or 1
        raw_item_url = (itm.get("imageUrl") or "").strip()
        zone_info = equipped_zones.get(str(zone)) or equipped_zones.get(zone) or {}
        eq_url = ""
        if isinstance(zone_info, dict):
            eq_id = zone_info.get("tattooId") or zone_info.get("clothingId")
            eq_url = str(zone_info.get("imageUrl") or zone_info.get("url") or "").strip()
        elif isinstance(zone_info, int):
            eq_id = zone_info
        elif isinstance(zone_info, str):
            eq_id = front_ids_map.get(str(zone)) or front_ids_map.get(zone)
            eq_url = zone_info.strip()
        else:
            eq_id = None
        is_equipped = bool(
            (eq_id and eq_id == iid)
            or (
                eq_url
                and raw_item_url
                and eq_url.lstrip("/") == raw_item_url.lstrip("/")
            )
        )

        price = itm.get("price") or 0
        currency = itm.get("currency") or ""
        can_buy = bool(not is_owned and price > 0 and currency)

        z_int = int(zone) if str(zone).isdigit() else 1
        side = "back" if z_int >= 23 else "front"
        back_url = itm.get("imageBackUrl") or itm.get("backImageUrl") or ""

        part_bonuses = _extract_item_bonuses(itm)
        sets_map[set_key]["parts"].append({
            "id": iid,
            "name": itm.get("name") or "",
            "zone": z_int,
            "side": side,
            "hasBack": bool(back_url),
            "imageBackUrl": _proxy_asset_url(back_url) if back_url else "",
            "owned": is_owned,
            "equipped": is_equipped,
            "canBuy": can_buy,
            "price": price,
            "currency": currency,
            "rarity": itm.get("rarity") or "B2",
            "imageUrl": _proxy_asset_url(raw_item_url),
            "rawImageUrl": raw_item_url,
            "isAnimated": bool(raw_item_url and ("Clotch/Zone3/" in raw_item_url or "Clotch/BrushAnim/" in raw_item_url)),
            "cardPreviewUrl": _proxy_asset_url(itm.get("cardPreviewUrl") or ""),
            "authorityValue": int(itm.get("authorityValue") or part_bonuses.get("authority") or 0),
            "bonuses": part_bonuses,
            "description": itm.get("description") or "",
        })

    set_list = []
    for sname, sdata in sets_map.items():
        parts = sdata["parts"]
        total_p = len(parts)
        owned_p = sum(1 for p in parts if p["owned"])

        col_bonus: Dict[str, int] = {}
        max_bonus: Dict[str, int] = {}
        for p in parts:
            for b_key, b_val in (p["bonuses"] or {}).items():
                norm_key = "energy" if b_key == "maxEnergy" else b_key
                max_bonus[norm_key] = max_bonus.get(norm_key, 0) + int(b_val)
                if p["owned"]:
                    col_bonus[norm_key] = col_bonus.get(norm_key, 0) + int(b_val)

        tier_info = parse_set_description(sdata.get("setDescription") or "", has_item_bonuses=bool(max_bonus))
        sdata["bonusTier"] = tier_info
        if tier_info:
            t_thresh = tier_info["threshold"]
            t_bonus = tier_info["bonus"]
            for b_key, b_val in t_bonus.items():
                norm_key = "energy" if b_key in ("maxEnergy", "maxenergy") else b_key
                max_bonus[norm_key] = max_bonus.get(norm_key, 0) + int(b_val)
                if owned_p >= t_thresh:
                    col_bonus[norm_key] = col_bonus.get(norm_key, 0) + int(b_val)

        sdata["totalParts"] = total_p
        sdata["ownedParts"] = owned_p
        sdata["progress"] = f"{owned_p}/{total_p}"
        sdata["isComplete"] = bool(owned_p == total_p and total_p > 0)
        sdata["collectedBonus"] = col_bonus
        sdata["maxBonus"] = max_bonus
        set_list.append(sdata)

    return set_list


def _calc_wardrobe_summary(sets: List[Dict[str, Any]]) -> Dict[str, Any]:
    collected: Dict[str, int] = {
        "knife": 0, "poison": 0, "gunshot": 0, "energy": 0,
        "biceps": 0, "punchChest": 0, "kickBalls": 0, "pokeEyes": 0, "kneeEar": 0,
    }
    max_b: Dict[str, int] = {
        "knife": 0, "poison": 0, "gunshot": 0, "energy": 0,
        "biceps": 0, "punchChest": 0, "kickBalls": 0, "pokeEyes": 0, "kneeEar": 0,
    }
    special: Dict[str, Dict[str, int]] = {
        "bossAttackLimit": {"collected": 0, "max": 0},
        "comboSaveChance": {"collected": 0, "max": 0},
    }

    for s in sets:
        for k, v in (s.get("collectedBonus") or {}).items():
            if k in collected:
                collected[k] += int(v)
            elif k in special:
                special[k]["collected"] += int(v)
        for k, v in (s.get("maxBonus") or {}).items():
            if k in max_b:
                max_b[k] += int(v)
            elif k in special:
                special[k]["max"] += int(v)

    if special["bossAttackLimit"]["max"] == 0:
        special["bossAttackLimit"]["max"] = 1
    if special["comboSaveChance"]["max"] == 0:
        special["comboSaveChance"]["max"] = 5

    missing: Dict[str, int] = {}
    for k, v in max_b.items():
        missing[k] = max(0, v - collected.get(k, 0))

    return {
        "collected": collected,
        "max": max_b,
        "missing": missing,
        "special": special,
    }


@router.get("/wardrobe/overview")
async def get_wardrobe_overview(account_id: int = 1) -> Dict[str, Any]:
    """
    Агрегированный обзор гардероба «Тату и Шмот»:
    - сеты татуировок и одежды
    - разделение на обычные сеты и 'Слепого кольщика' без дублирования ID
    - сводная таблица бонусов 'Собрано' / 'Не собрано' / 'Особое'
    - камеры (Хаты) и слои персонажа для визуальной Примерочной
    Кэшируется через _SingleFlightCache на 30 секунд.
    """
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    async def _compute_wardrobe_overview() -> Dict[str, Any]:
        try:
            init_res, inv_res, cam_res, tattoos_cat, clothing_cat = await asyncio.gather(
                player_api.init_player(),
                player_api.get_wardrobe_inventory(),
                player_api.get_cameras(),
                player_api.get_tattoos_catalog(),
                player_api.get_clothing_catalog(),
                return_exceptions=True,
            )

            init_data = init_res if isinstance(init_res, dict) else {}
            if not init_data:
                cached_p = _last_live_player_data.get(account_id)
                if isinstance(cached_p, dict) and cached_p:
                    init_data = cached_p
                elif get_runtime(account_id).db_engine:
                    try:
                        async with get_session(get_runtime(account_id).db_engine) as _s:
                            snap_stmt = (
                                select(PlayerSnapshot)
                                .where(PlayerSnapshot.account_id == account_id)
                                .order_by(PlayerSnapshot.id.desc())
                                .limit(1)
                            )
                            snap_row = (await _s.execute(snap_stmt)).scalar_one_or_none()
                            if snap_row and isinstance(snap_row.raw_payload, dict) and snap_row.raw_payload:
                                init_data = snap_row.raw_payload
                    except Exception:
                        pass
            else:
                _last_live_player_data[account_id] = init_data

            inv_data = inv_res if isinstance(inv_res, dict) else {}
            cam_data = cam_res if isinstance(cam_res, dict) else {}
            tattoos_raw = tattoos_cat if isinstance(tattoos_cat, list) else []
            clothing_raw = clothing_cat if isinstance(clothing_cat, list) else []

            # Fallback to local cache file if catalog calls returned empty
            if not tattoos_raw or not clothing_raw:
                from core.catalog_cache import get_tattoo_clothing_cache
                cdata = get_tattoo_clothing_cache()
                if cdata:
                    if not tattoos_raw:
                        tattoos_raw = cdata.get("tattoos", [])
                    if not clothing_raw:
                        clothing_raw = cdata.get("clothing", [])
                    if not cam_data or not cam_data.get("cameras"):
                        cam_data = {"cameras": cdata.get("cameras", [])}

            owned_tattoos = set(inv_data.get("ownedTattoos") or [])
            owned_clothing = set(inv_data.get("ownedClothing") or [])
            owned_cameras = set(inv_data.get("ownedCameras") or [])

            tattoo_zones = init_data.get("tattooZones") or {}
            clothing_zones = init_data.get("clothingZones") or {}
            clothing_front_ids = init_data.get("clothingFrontIds") or {}
            face = init_data.get("face") or {}
            beard_phase = init_data.get("beardPhase") or 0
            room_camera_url = init_data.get("roomCameraUrl") or ""

            # Строгое разделение без пересечений
            reg_tattoos = [t for t in tattoos_raw if not _is_blind_kolsik(t)]
            blind_tattoos = [t for t in tattoos_raw if _is_blind_kolsik(t)]

            reg_clothing = [c for c in clothing_raw if not _is_blind_kolsik(c)]
            blind_clothing = [c for c in clothing_raw if _is_blind_kolsik(c)]

            reg_tattoo_sets = _build_wardrobe_sets(reg_tattoos, owned_tattoos, tattoo_zones)
            blind_tattoo_sets = _build_wardrobe_sets(blind_tattoos, owned_tattoos, tattoo_zones)

            reg_clothing_sets = _build_wardrobe_sets(reg_clothing, owned_clothing, clothing_zones, clothing_front_ids)
            blind_clothing_sets = _build_wardrobe_sets(blind_clothing, owned_clothing, clothing_zones, clothing_front_ids)

            summ_reg_tattoos = _calc_wardrobe_summary(reg_tattoo_sets)
            summ_reg_clothing = _calc_wardrobe_summary(reg_clothing_sets)
            summ_blind_tattoos = _calc_wardrobe_summary(blind_tattoo_sets)
            summ_blind_clothing = _calc_wardrobe_summary(blind_clothing_sets)

            raw_cameras = cam_data.get("cameras") or []
            cameras_list = []
            for cam in raw_cameras:
                cid = cam.get("id")
                is_owned = bool(cid in owned_cameras or cam.get("owned", False) or cid == 1)
                raw_c_img = cam.get("imageUrl") or ""
                img_url = _proxy_asset_url(raw_c_img)
                m_folder = re.search(r"RoomCameraUrl/([^/]+)/|room_(\d+)\.(?:webp|png)", str(raw_c_img))
                folder_id = (m_folder.group(1) or m_folder.group(2)) if m_folder else str(cid)
                is_equipped = bool(raw_c_img and raw_c_img == room_camera_url) or (not room_camera_url and cid == 1)
                cameras_list.append({
                    "id": cid,
                    "folderId": folder_id,
                    "name": cam.get("name") or f"Камера #{cid}",
                    "owned": is_owned,
                    "equipped": is_equipped,
                    "price": cam.get("price") or 0,
                    "currency": cam.get("currency") or "",
                    "imageUrl": img_url,
                    "rawImageUrl": raw_c_img,
                    "currencyIconUrl": cam.get("currencyIconUrl") or "",
                })

            character_layers = _build_character_layers(init_data, cameras_list)

            return {
                "success": True,
                "sets": {
                    "regular": {
                        "tattoos": reg_tattoo_sets,
                        "clothing": reg_clothing_sets,
                    },
                    "blind_kolsik": {
                        "tattoos": blind_tattoo_sets,
                        "clothing": blind_clothing_sets,
                    },
                },
                "summaryStats": {
                    "sets_tattoos": summ_reg_tattoos,
                    "sets_clothing": summ_reg_clothing,
                    "blind_tattoos": summ_blind_tattoos,
                    "blind_clothing": summ_blind_clothing,
                },
                "cameras": cameras_list,
                "ownedCamerasCount": sum(1 for c in cameras_list if c["owned"]),
                "totalCamerasCount": len(cameras_list),
                "characterLayers": character_layers,
            }
        except Exception as e:
            logger.error("Error building wardrobe overview: %s", e)
            raise HTTPException(status_code=500, detail=str(e))

    return await _flight_cache.get_or_set(f"wardrobe_overview:{account_id}", 30.0, _compute_wardrobe_overview)


def _zone_matches_expected(
    zone_val: Any,
    expected_id: int,
    expected_url: str,
    front_id: Any = None,
) -> bool:
    """Проверяет соответствие надетого слота из init_player целевому предмету."""
    from client.api.player import PlayerAPI

    clean_expected = PlayerAPI._unwrap_game_asset_url(expected_url).lstrip("/")
    if isinstance(zone_val, dict):
        actual_id = zone_val.get("tattooId") or zone_val.get("clothingId") or zone_val.get("id") or 0
        actual_url = PlayerAPI._unwrap_game_asset_url(str(zone_val.get("imageUrl") or zone_val.get("url") or "")).lstrip("/")
        if expected_id > 0 and actual_id and int(actual_id) == expected_id:
            return True
        if clean_expected and actual_url and actual_url == clean_expected:
            return True
        return False
    if isinstance(zone_val, int):
        return expected_id > 0 and zone_val == expected_id
    if isinstance(zone_val, str):
        actual_url = PlayerAPI._unwrap_game_asset_url(zone_val).lstrip("/")
        if front_id is not None and expected_id > 0:
            try:
                if int(front_id) == expected_id:
                    return True
            except (TypeError, ValueError):
                pass
        if clean_expected and actual_url and actual_url == clean_expected:
            return True
    return False


@router.post("/actions/wardrobe/equip")
async def action_wardrobe_equip(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Надевание / снятие отдельного предмета, сета или выбор хаты с пост-верификацией."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    kind = payload.get("kind")
    action = payload.get("action", "equip")
    item_id = payload.get("id")
    set_name = payload.get("setName") or payload.get("set_name") or ""

    if not kind:
        raise HTTPException(status_code=400, detail="kind обязателен ('tattoo', 'clothing', 'tattoo_set', 'clothing_set', 'camera')")

    expected_zones: Dict[str, Dict[str, Any]] = {}
    expected_count = 1
    try:
        async def _execute_equip() -> Any:
            nonlocal expected_count
            expected_zones.clear()
            if kind == "tattoo":
                zone = int(payload.get("zone", 1))
                image_url = payload.get("rawImageUrl") or payload.get("imageUrl", "")
                if action == "unequip":
                    return await player_api.unequip_tattoo(zone)
                tid = int(item_id or 0)
                expected_zones[str(zone)] = {"id": tid, "imageUrl": image_url}
                return await player_api.equip_tattoo(zone, tid, image_url)
            if kind == "tattoo_set":
                zones_map = payload.get("zonesMap", {})
                if not isinstance(zones_map, dict) or not zones_map:
                    return {
                        "__early__": True,
                        "ok": False,
                        "success": False,
                        "applied_count": 0,
                        "expected_count": 0,
                        "failed_items": [],
                        "message": "Нет собранных частей комплекта татуировок для надевания",
                    }
                for zk, zv in zones_map.items():
                    if isinstance(zv, dict):
                        zid = int(zv.get("tattooId") or zv.get("id") or zv.get("item_id") or 0)
                        zurl = str(zv.get("rawImageUrl") or zv.get("imageUrl") or "")
                        if zid > 0:
                            expected_zones[str(zk)] = {"id": zid, "imageUrl": zurl}
                expected_count = len(expected_zones)
                if expected_count == 0:
                    return {
                        "__early__": True,
                        "ok": False,
                        "success": False,
                        "applied_count": 0,
                        "expected_count": 0,
                        "failed_items": [],
                        "message": "В комплекте нет валидных наколок для надевания",
                    }
                return await player_api.equip_tattoo_set(zones_map)
            if kind == "clothing":
                zone = int(payload.get("zone", 1))
                image_url = payload.get("rawImageUrl") or payload.get("imageUrl", "")
                if action == "unequip":
                    return await player_api.unequip_clothing(zone)
                cid = int(item_id or 0)
                expected_zones[str(zone)] = {"id": cid, "imageUrl": image_url}
                return await player_api.equip_clothing(zone, cid, image_url)
            if kind == "clothing_set":
                zones_map = payload.get("zonesMap", {})
                if not isinstance(zones_map, dict) or not zones_map:
                    return {
                        "__early__": True,
                        "ok": False,
                        "success": False,
                        "applied_count": 0,
                        "expected_count": 0,
                        "failed_items": [],
                        "message": "Нет собранных вещей комплекта одежды для надевания",
                    }
                for zk, zv in zones_map.items():
                    if isinstance(zv, dict):
                        zid = int(zv.get("clothingId") or zv.get("id") or zv.get("item_id") or 0)
                        zurl = str(zv.get("rawImageUrl") or zv.get("imageUrl") or "")
                        if zid > 0:
                            expected_zones[str(zk)] = {"id": zid, "imageUrl": zurl}
                expected_count = len(expected_zones)
                if expected_count == 0:
                    return {
                        "__early__": True,
                        "ok": False,
                        "success": False,
                        "applied_count": 0,
                        "expected_count": 0,
                        "failed_items": [],
                        "message": "В комплекте нет валидных вещей для надевания",
                    }
                return await player_api.equip_clothing_set(zones_map)
            if kind == "camera":
                return await player_api.select_camera(int(item_id))
            raise HTTPException(status_code=400, detail=f"Неизвестный kind: {kind}")

        async def _refresh_wardrobe_ownership() -> None:
            _flight_cache.invalidate("wardrobe_overview", account_id=account_id)
            if hasattr(player_api, "get_wardrobe_inventory"):
                try:
                    await player_api.get_wardrobe_inventory()
                except Exception:
                    pass
            if hasattr(player_api, "init_player"):
                try:
                    await player_api.init_player()
                except Exception:
                    pass

        try:
            res = await _execute_equip()
        except Exception as first_err:
            if isinstance(first_err, HTTPException):
                raise
            logger.info("Первая попытка equip(%s, %s) не удалась (%s) - обновляем инвентарь и повторяем", kind, item_id, first_err)
            await _refresh_wardrobe_ownership()
            res = await _execute_equip()

        if isinstance(res, dict) and res.pop("__early__", False):
            return res

        if isinstance(res, dict) and res.get("success") is False and action == "equip":
            logger.info("equip(%s, %s) вернул success=False (%s) - обновляем гардероб и повторяем", kind, item_id, res.get("message"))
            await _refresh_wardrobe_ownership()
            res = await _execute_equip()

        _flight_cache.invalidate("wardrobe_overview", "profile", account_id=account_id)

        if isinstance(res, dict) and res.get("success") is False:
            fallback_err = "Не удалось применить комплект наколок" if kind == "tattoo_set" else "Сервер игры отклонил изменение гардероба"
            err_msg = str(res.get("message") or res.get("error") or res.get("detail") or fallback_err)
            log_details = dict(res)
            log_details.setdefault("error", err_msg)
            log_details.setdefault("message", err_msg)
            await _log_action(account_id, f"wardrobe_{action}_{kind}", f"/api/{kind}/{action}", 200, False, log_details)
            return {
                "ok": False,
                "success": False,
                "applied_count": 0,
                "expected_count": expected_count,
                "failed_items": list(expected_zones.keys()),
                "message": err_msg,
                "result": res,
            }

        # Пост-верификация реального состояния на сервере игры
        verify_init: Optional[Dict[str, Any]] = None
        try:
            cand = await player_api.init_player()
            if isinstance(cand, dict) and (
                "tattooZones" in cand or "clothingZones" in cand or "roomCameraUrl" in cand
            ):
                verify_init = cand
        except Exception as ver_err:
            logger.debug("Wardrobe post-verify init_player failed: %s", ver_err)

        applied_count = expected_count
        failed_items: List[str] = []
        equipped_snapshot: Dict[str, Any] = {}
        ok = True
        msg = "Гардероб обновлён"

        if verify_init is not None:
            _last_live_player_data[account_id] = verify_init
            t_zones = verify_init.get("tattooZones") or {}
            c_zones = verify_init.get("clothingZones") or {}
            c_front = verify_init.get("clothingFrontIds") or {}
            room_url = verify_init.get("roomCameraUrl") or ""
            equipped_snapshot = {
                "tattooZones": t_zones,
                "clothingZones": c_zones,
                "clothingFrontIds": c_front,
                "roomCameraUrl": room_url,
            }

            if kind in ("tattoo", "tattoo_set"):
                if action == "unequip":
                    z_str = str(int(payload.get("zone", 1)))
                    still_there = bool(t_zones.get(z_str))
                    applied_count = 0 if still_there else 1
                    ok = not still_there
                    if not ok:
                        failed_items.append(z_str)
                    msg = "Наколка снята" if ok else "Не удалось снять наколку"
                else:
                    applied_count = 0
                    for zk, zinfo in expected_zones.items():
                        if _zone_matches_expected(t_zones.get(zk), zinfo["id"], zinfo["imageUrl"]):
                            applied_count += 1
                        else:
                            failed_items.append(zk)
                    ok = applied_count == expected_count and expected_count > 0
                    label = f"«{set_name}» " if set_name else ""
                    if ok:
                        msg = (
                            f"Комплект {label}надет ({applied_count}/{expected_count})"
                            if kind == "tattoo_set"
                            else "Наколка надета"
                        )
                    else:
                        msg = f"Надето {applied_count} из {expected_count} частей (сервер не подтвердил: зоны {', '.join(failed_items[:5])})"
            elif kind in ("clothing", "clothing_set"):
                if action == "unequip":
                    z_str = str(int(payload.get("zone", 1)))
                    val = c_zones.get(z_str)
                    still_there = bool(val) and not (isinstance(val, dict) and int(val.get("clothingId") or 0) == 0)
                    applied_count = 0 if still_there else 1
                    ok = not still_there
                    if not ok:
                        failed_items.append(z_str)
                    msg = "Вещь снята" if ok else "Не удалось снять вещь"
                else:
                    applied_count = 0
                    for zk, zinfo in expected_zones.items():
                        if _zone_matches_expected(
                            c_zones.get(zk),
                            zinfo["id"],
                            zinfo["imageUrl"],
                            front_id=c_front.get(zk),
                        ):
                            applied_count += 1
                        else:
                            failed_items.append(zk)
                    ok = applied_count == expected_count and expected_count > 0
                    label = f"«{set_name}» " if set_name else ""
                    if ok:
                        msg = (
                            f"Комплект одежды {label}надет ({applied_count}/{expected_count})"
                            if kind == "clothing_set"
                            else "Вещь надета"
                        )
                    else:
                        msg = f"Надето {applied_count} из {expected_count} вещей (не подтверждены зоны: {', '.join(failed_items[:5])})"
            elif kind == "camera":
                resp_room = res.get("roomCameraUrl") if isinstance(res, dict) else None
                ok = bool(room_url) and (not resp_room or room_url == resp_room)
                applied_count = 1 if ok else 0
                if not ok:
                    failed_items.append(str(item_id))
                msg = "Хата выбрана" if ok else "Сервер игры не подтвердил смену хаты"

        _flight_cache.invalidate("wardrobe", "profile", account_id=account_id)
        try:
            patch_data: Dict[str, Any] = {}
            if equipped_snapshot:
                patch_data["wardrobe"] = {
                    "equipped": equipped_snapshot,
                    "characterLayers": _build_character_layers(verify_init or {}),
                }
            _get_hub(account_id).emit_change(
                account_id,
                ["wardrobe", "profile"],
                patch=patch_data or None,
                reason=f"wardrobe_{action}_{kind}",
            )
        except Exception as hub_err:
            logger.debug("Wardrobe StateHub emit_change error: %s", hub_err)

        log_details = dict(res) if isinstance(res, dict) else {"result": res}
        if not ok:
            fallback_err = "Не удалось применить комплект наколок" if kind == "tattoo_set" else "Не удалось обновить гардероб"
            raw_reason = (
                (res.get("message") or res.get("error") or res.get("detail")) if isinstance(res, dict) else None
            ) or msg or fallback_err
            log_details["error"] = str(raw_reason)
            log_details.setdefault("message", str(raw_reason))
        await _log_action(account_id, f"wardrobe_{action}_{kind}", f"/api/{kind}/{action}", 200, ok, log_details)
        return {
            "ok": ok,
            "success": ok,
            "applied_count": applied_count,
            "expected_count": expected_count,
            "failed_items": failed_items,
            "equipped": equipped_snapshot,
            "message": msg,
            "result": res,
        }
    except Exception as e:
        await _log_action(account_id, f"wardrobe_{action}_{kind}", f"/api/{kind}/{action}", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/actions/wardrobe/buy")
async def action_wardrobe_buy(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Покупка разблокированного предмета или хаты."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    kind = payload.get("kind")
    item_id = payload.get("id")
    if not kind or item_id is None:
        raise HTTPException(status_code=400, detail="kind и id обязательны")

    try:
        if kind == "tattoo":
            res = await player_api.buy_tattoo(int(item_id))
        elif kind == "clothing":
            res = await player_api.buy_clothing(int(item_id))
        elif kind == "camera":
            res = await player_api.buy_camera(int(item_id))
        else:
            raise HTTPException(status_code=400, detail=f"Неизвестный kind для покупки: {kind}")

        await _log_action(account_id, f"wardrobe_buy_{kind}", f"/api/{kind}/buy", 200, True, res)
        return {"success": True, "result": res}
    except Exception as e:
        await _log_action(account_id, f"wardrobe_buy_{kind}", f"/api/{kind}/buy", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))



_SPINE_ROOM_IDS = set(range(27, 38))
_SPINE_ALT_ROOT_IDS = {30, 31, 32, 33, 34, 35, 37}
_BUNDLE_ROOM_IDS = {39, 40, 41, 42, 44, 45, 54}
_EFFECT_ROOM_IDS = (
    set(range(1, 11))
    | {14, 15}
    | set(range(18, 27))
    | {42, 43, 46, 47, 48}
)


@router.get("/wardrobe/room-render/{room_id}")
async def get_room_render_info(room_id: int) -> Dict[str, Any]:
    """Дескриптор подлинного рендера комнаты (Spine 4.2/4.3, room.bundle MovieClip, effect_config, static)."""
    preview_url = _proxy_asset_url(f"assets/PrisonV3/RoomCameraUrl/{room_id}/1.png")
    is_spine = room_id in _SPINE_ROOM_IDS
    is_bundle = room_id in _BUNDLE_ROOM_IDS
    has_effects = (room_id in _EFFECT_ROOM_IDS) and (not is_spine) and (not is_bundle or room_id == 42)
    is_animated = is_spine or is_bundle or has_effects

    render_mode = "spine" if is_spine else "bundle" if is_bundle else "effects" if has_effects else "static"

    spine_info = None
    if is_spine:
        spine_info = {
            "skeletonUrl": _proxy_asset_url(f"assets/PrisonV3/RoomCameraUrl/{room_id}/skeleton.json"),
            "atlasUrl": _proxy_asset_url(f"assets/PrisonV3/RoomCameraUrl/{room_id}/skeleton.atlas"),
            "textureUrl": _proxy_asset_url(f"assets/PrisonV3/RoomCameraUrl/{room_id}/skeleton.webp"),
            "altRootOffset": room_id in _SPINE_ALT_ROOT_IDS,
        }

    bundle_url = _proxy_asset_url(f"assets/PrisonV3/RoomCameraUrl/{room_id}/room.bundle") if is_bundle else None
    effect_config_url = (
        _proxy_asset_url(f"assets/PrisonV3/RoomCameraUrl/{room_id}/effect_config.json")
        if has_effects
        else None
    )

    return {
        "success": True,
        "roomId": room_id,
        "renderMode": render_mode,
        "previewUrl": preview_url,
        "hasForeground": (room_id == 54),
        "foregroundSource": "room.bundle:gameBirthday_back_front" if room_id == 54 else None,
        "bundleUrl": bundle_url,
        "effectConfigUrl": effect_config_url,
        "isAnimated": is_animated,
        "spine": spine_info,
    }

