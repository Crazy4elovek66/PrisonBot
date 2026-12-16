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
import httpx
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update

from client.api.raids import RaidsAPI
from core.database import get_engine, get_or_create_config, get_session, save_player_snapshot
from core.drop_parser import CURRENCY_LABELS, DropParser
from core.runtime_registry import get_account_runtime
from core.server_health import is_client_closed_error, log_upstream_exception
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
from web.routers.bosses import _enrich_boss_mode_rewards

logger = logging.getLogger(__name__)
router = APIRouter()

@router.get("/catalogs")
async def get_catalogs(account_id: int = 1) -> Dict[str, Any]:
    """Получение справочников тюрем, боссов и мастеров с параллельной загрузкой."""
    return await _build_catalogs_uncached(account_id)


async def _build_catalogs_uncached(account_id: int = 1) -> Dict[str, Any]:
    """Собирает справочники тюрем, боссов и мастеров параллельно через asyncio.gather."""
    prisons_data = []
    bosses_data = []
    masters_data = []
    player_stats = {}
    boot: Dict[str, Any] = {}

    rt = get_runtime(account_id)

    async def _fetch_prisons():
        if not rt.prison_api:
            return []
        try:
            from client.api.prison import fetch_enriched_prisons_list
            hub = _get_hub(account_id)
            tag = _hub_source_tag(account_id)
            p_entry = hub.get_slice(account_id, "prisons", max_age_seconds=90.0, source_tag=tag)
            p_dom = hub.get_domain_state(account_id, "prisons")
            if p_entry is not None and not p_dom.dirty and isinstance(p_entry.data, dict):
                cached_p = p_entry.data.get("prisons") or []
                if any(isinstance(x, dict) and "dayRuns" in x for x in cached_p):
                    return cached_p
            res_p = await fetch_enriched_prisons_list(rt.prison_api)
            if res_p:
                hub.set_domain_data(account_id, "prisons", {"success": True, "prisons": res_p})
                return res_p
            if p_entry is not None and isinstance(p_entry.data, dict):
                return p_entry.data.get("prisons") or []
        except Exception as e:
            logger.warning("Ошибка получения каталога тюрем: %s", e)
        return []

    async def _fetch_bosses():
        if not rt.boss_api:
            return []
        try:
            return await rt.boss_api.get_all_bosses()
        except Exception as e:
            logger.warning("Ошибка получения каталога боссов: %s", e)
            return []

    async def _fetch_boot():
        if not rt.boss_api:
            return {}
        try:
            res = await rt.boss_api.get_bootstrap()
            return res if isinstance(res, dict) else {}
        except Exception as e:
            logger.warning("Ошибка получения playerStats боссов: %s", e)
            return {}

    async def _fetch_wardrobe():
        if not rt.player_api:
            return None
        try:
            return await rt.player_api.get_wardrobe_inventory()
        except Exception as e:
            logger.warning("Ошибка получения wardrobe_inventory в get_catalogs: %s", e)
            return None

    async def _fetch_masters():
        if not rt.prison_api:
            return []
        try:
            m_res = await rt.prison_api.get_masters()
            return m_res.get("masters", []) if isinstance(m_res, dict) else m_res
        except Exception as e:
            logger.warning("Ошибка получения каталога мастеров: %s", e)
            return []

    prisons_data, bosses_data, boot, wardrobe_inv, masters_data = await asyncio.gather(
        _fetch_prisons(),
        _fetch_bosses(),
        _fetch_boot(),
        _fetch_wardrobe(),
        _fetch_masters(),
    )

    if isinstance(boot, dict):
        p_stats = boot.get("playerStats")
        if isinstance(p_stats, dict):
            player_stats = p_stats

    # Fallback каталог боссов если API недоступно
    if not bosses_data:
        from client.api.boss import FALLBACK_BOSSES
        bosses_data = [dict(b) for b in FALLBACK_BOSSES]

    # Точная серверная оценка доступности и блокировок боссов
    from client.api.boss import BossAPI
    bosses_data = BossAPI.evaluate_bosses_availability(bosses_data, bootstrap=boot, prisons_data=prisons_data)

    owned_cameras_set = set()
    owned_tattoos_set = set()
    owned_clothing_set = set()
    if isinstance(wardrobe_inv, dict):
        owned_cameras_set = {int(x) for x in wardrobe_inv.get("ownedCameras", []) if str(x).isdigit()}
        owned_tattoos_set = {int(x) for x in wardrobe_inv.get("ownedTattoos", []) if str(x).isdigit()}
        owned_clothing_set = {int(x) for x in wardrobe_inv.get("ownedClothing", []) if str(x).isdigit()}

    # Маппинг ключей строго по requiredKeyBossId, счетчики побед и динамическое владение лутом
    if not isinstance(player_stats, dict):
        player_stats = {}
    keys_raw = player_stats.get("keys")
    keys_map = keys_raw if isinstance(keys_raw, dict) else {}
    wins_raw = player_stats.get("wins")
    wins_map = wins_raw if isinstance(wins_raw, dict) else {}
    daily_wins_raw = player_stats.get("dailyWins")
    daily_wins_map = daily_wins_raw if isinstance(daily_wins_raw, dict) else {}
    daily_limit_val = player_stats.get("dailyBossBattleLimit", 7)
    try:
        daily_limit = int(daily_limit_val)
    except (ValueError, TypeError):
        daily_limit = 7
    for b in bosses_data:
        b_id_str = str(b.get("id"))
        req_id = b.get("requiredKeyBossId")
        req_count = b.get("requiredKeysCount", 0)
        if req_id is not None and req_count > 0:
            b["availableKeys"] = int(keys_map.get(str(req_id), 0))
        else:
            b["availableKeys"] = None
        b["droppedKeysOwned"] = int(keys_map.get(b_id_str, 0))
        d_wins = int(daily_wins_map.get(b_id_str, 0))
        t_wins = max(int(wins_map.get(b_id_str, 0)), d_wins)
        b["totalWins"] = t_wins
        b["dailyWins"] = d_wins
        b["dailyLimit"] = daily_limit

        # Динамический расчет владения предметами (хаты, шмот, тату) строго по modeItemIds режима
        _enrich_boss_mode_rewards(b, owned_cameras_set, owned_clothing_set, owned_tattoos_set)

    return {
        "success": True,
        "prisons": prisons_data,
        "bosses": bosses_data,
        "masters": masters_data,
        "playerStats": player_stats,
    }



def _build_character_layers(init_data: Dict[str, Any], cameras_list: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Формирует полную структуру слоев и атласов персонажа для анимированной Примерочной."""
    face = init_data.get("face") or {}
    beard_phase = init_data.get("beardPhase") or 0
    room_camera_url = init_data.get("roomCameraUrl") or ""
    clothing_zones = init_data.get("clothingZones") or {}
    clothing_back_zones = init_data.get("clothingBackZones") or {}
    clothing_front_ids = init_data.get("clothingFrontIds") or {}
    tattoo_zones = init_data.get("tattooZones") or {}

    face_resolved = {}
    eyes_raw = (face.get("eyes") or face.get("eyesUrl") or "").strip()
    if eyes_raw:
        clean_eyes = eyes_raw.rstrip("/")
        if "EyesAnim" in clean_eyes:
            fname = clean_eyes.split("/")[-1]
            face_resolved["eyes"] = _proxy_asset_url(f"{clean_eyes}/{fname}.png")
            face_resolved["eyesAtlas"] = _proxy_asset_url(f"{clean_eyes}/{fname}.json")
            face_resolved["eyesConfig"] = _proxy_asset_url(f"{clean_eyes}/{fname}_config.json")
        else:
            face_resolved["eyes"] = _proxy_asset_url(clean_eyes)
        face_resolved["eyesUrl"] = face_resolved["eyes"]
        face_resolved["eyesRaw"] = eyes_raw

    nose_raw = (face.get("nose") or face.get("noseUrl") or "").strip()
    if nose_raw:
        face_resolved["nose"] = _proxy_asset_url(nose_raw)
        face_resolved["noseUrl"] = face_resolved["nose"]
        face_resolved["noseRaw"] = nose_raw

    mouth_raw = (face.get("mouth") or face.get("mouthUrl") or "").strip()
    if mouth_raw:
        face_resolved["mouth"] = _proxy_asset_url(mouth_raw)
        face_resolved["mouthUrl"] = face_resolved["mouth"]
        face_resolved["mouthRaw"] = mouth_raw

    resolved_clothing = {}
    clothing_raw_zones = {}
    for z, path_val in clothing_zones.items():
        if not path_val:
            continue
        if isinstance(path_val, dict):
            c_str = str(path_val.get("imageUrl") or path_val.get("url") or "").strip()
        else:
            c_str = str(path_val).strip()
        if not c_str:
            continue
        clothing_raw_zones[str(z)] = c_str
        if c_str.endswith("/"):
            clean_p = c_str.rstrip("/")
            fname = clean_p.split("/")[-1]
            c_str = f"{clean_p}/Brush{fname}.webp"
        resolved_clothing[str(z)] = _proxy_asset_url(c_str)

    resolved_tattoos = {}
    for z, path_val in tattoo_zones.items():
        if not path_val:
            continue
        z_int = int(z) if str(z).isdigit() else 1
        side = "back" if z_int >= 23 else "front"
        if isinstance(path_val, dict):
            p_url = path_val.get("imageUrl") or path_val.get("url") or ""
            resolved_tattoos[str(z)] = {
                "imageUrl": _proxy_asset_url(p_url),
                "raw": p_url,
                "side": side,
                "zone": z_int,
            }
        else:
            resolved_tattoos[str(z)] = {
                "imageUrl": _proxy_asset_url(str(path_val)),
                "raw": str(path_val),
                "side": side,
                "zone": z_int,
            }

    resolved_clothing_back = {}
    for z, path_val in clothing_back_zones.items():
        if not path_val:
            continue
        if isinstance(path_val, dict):
            c_url = path_val.get("imageUrl") or path_val.get("url") or ""
        else:
            c_url = str(path_val).strip()
        if c_url:
            resolved_clothing_back[str(z)] = _proxy_asset_url(c_url)

    fallback_cam = (cameras_list[0]["imageUrl"] if cameras_list else "/api/v1/assets/proxy?path=assets/PrisonV3/RoomCameraUrl/1/1.png")
    cam_url = _proxy_asset_url(room_camera_url) if room_camera_url else fallback_cam

    return {
        "roomCameraUrl": cam_url,
        "roomCameraRaw": room_camera_url,
        "face": face_resolved,
        "faceRaw": face,
        "beardPhase": beard_phase,
        "tattooZones": resolved_tattoos,
        "clothingZones": resolved_clothing,
        "clothingRawZones": clothing_raw_zones,
        "clothingBackZones": resolved_clothing_back,
        "clothingFrontIds": clothing_front_ids,
        "basePlayerSprite": "/static/assets/icons/PlayerSprite.png",
        "basePlayerSpriteBack": "/static/assets/icons/PlayerSpriteBack.png",
        "backMask": "/static/assets/icons/back_Mask.webp",
        "rotateButton": "/static/assets/icons/back_poworot.webp",
    }



@router.get("/live/profile")
async def get_live_profile(account_id: int = 1, force: bool = Query(False)) -> Dict[str, Any]:
    """Получение живого профиля, статов, валют, инвентаря оружия и бизнесов."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "profile", max_age_seconds=90.0, source_tag=tag)
        if warm is not None:
            return warm.data

    # Параллельные вызовы init_player и get_businesses
    async def _safe_init():
        return await player_api.init_player()

    async def _safe_biz():
        try:
            return await player_api.get_businesses()
        except Exception as be:
            logger.warning("Error calling get_businesses: %s", be)
            return {}

    async def _fetch_profile():
        return await asyncio.gather(_safe_init(), _safe_biz())

    try:
        player_data, businesses_data = await _flight_cache.get_or_set(
            f"profile:{account_id}", 5.0, _fetch_profile
        )
        _last_live_player_data[account_id] = player_data
        _last_live_biz_data[account_id] = businesses_data
    except Exception as e:
        is_429 = isinstance(e, httpx.HTTPStatusError) and e.response is not None and e.response.status_code == 429
        if account_id in _last_live_player_data:
            logger.warning("Using cached player profile due to error: %s", e)
            player_data = _last_live_player_data[account_id]
            businesses_data = _last_live_biz_data.get(account_id, {})
        else:
            hub_slice = hub.get_slice(account_id, "profile", max_age_seconds=3600.0, source_tag=tag)
            if is_429 and hub_slice is not None and isinstance(hub_slice.data, dict):
                logger.warning("Using StateHub profile cache due to upstream 429: %s", e)
                return hub_slice.data
            if is_429:
                logger.warning("Upstream HTTP 429 in live profile gather: %s", e)
                raise HTTPException(
                    status_code=429,
                    detail="Игровой сервер временно ограничил частоту запросов. Попробуйте через несколько секунд.",
                )
            log_upstream_exception(logger, "Error in live profile gather: %s", e)
            if is_client_closed_error(e):
                raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
            raise HTTPException(status_code=502, detail=f"Failed to fetch player profile: {e}")

    currencies = player_data.get("currencies", {})
    can_claim_paper = bool(player_data.get("canClaimToiletPaper", False))
    last_collect = str(
        (businesses_data.get("lastCollectTime") if isinstance(businesses_data, dict) else "")
        or player_data.get("lastBusinessCollectTime")
        or ""
    )

    from workers.routine_worker import parse_iso_utc
    business_cooldown_total = 8 * 3600
    last_collect_dt = parse_iso_utc(last_collect)
    next_collect_at = ""
    business_cooldown_sec = 0
    if last_collect_dt is not None:
        from datetime import timedelta as _td, timezone as _tz
        next_dt = last_collect_dt + _td(seconds=business_cooldown_total)
        next_collect_at = next_dt.isoformat()
        business_cooldown_sec = max(0, int((next_dt - datetime.now(_tz.utc)).total_seconds()))

    # Сохраняем свежий снимок в SQLite с CDC-дедупликацией (без дублей при неизменном состоянии)
    engine = get_runtime(account_id).db_engine
    if engine:
        try:
            await save_player_snapshot(
                engine,
                account_id,
                player_data,
            )
        except Exception as e:
            logger.warning("Could not save PlayerSnapshot: %s", e)

    # Инвентарь оружия
    raw_weapons = player_data.get("weapons") or {}
    raw_items = player_data.get("items") or {}
    poison_cnt = player_data.get("poisonCount") or raw_weapons.get("poison") or raw_items.get("poison") or 0
    gunshot_cnt = player_data.get("gunshotCount") or raw_weapons.get("gunshot") or raw_items.get("gunshot") or 0
    knife_cnt = player_data.get("knifeCount") or raw_weapons.get("knife") or raw_items.get("knife") or 0

    # Слияние справочника businesses и playerBusinesses с расчетом реальных уровней и прибыли
    raw_biz_configs = businesses_data.get("businesses", []) if isinstance(businesses_data, dict) else []
    player_biz_list = businesses_data.get("playerBusinesses", []) if isinstance(businesses_data, dict) else []

    player_biz_map = {}
    for pb in player_biz_list:
        if isinstance(pb, dict):
            b_id = pb.get("businessId") or pb.get("id")
            p_id = pb.get("prisonId", 1)
            player_biz_map[(b_id, p_id)] = pb
            player_biz_map[b_id] = pb

    prison_names_map: Dict[int, str] = {}
    prisons_slice = hub.get_slice(account_id, "prisons", max_age_seconds=3600.0, source_tag=tag)
    if prisons_slice and isinstance(prisons_slice.data, dict):
        for p_item in prisons_slice.data.get("prisons") or []:
            if isinstance(p_item, dict) and p_item.get("id") is not None:
                prison_names_map[int(p_item["id"])] = str(p_item.get("name") or f"Тюрьма #{p_item['id']}")
    elif get_runtime(account_id).prison_api is not None:
        try:
            p_res = await get_runtime(account_id).prison_api.get_all_prisons()
            p_list = p_res.get("prisons", []) if isinstance(p_res, dict) else (p_res if isinstance(p_res, list) else [])
            for p_item in p_list:
                if isinstance(p_item, dict) and p_item.get("id") is not None:
                    prison_names_map[int(p_item["id"])] = str(p_item.get("name") or f"Тюрьма #{p_item['id']}")
        except Exception:
            pass

    merged_businesses = []
    pending_resources = {"authority": 0, "cigarettes": 0, "rubles": 0, "rating": 0}

    for b in raw_biz_configs:
        if not isinstance(b, dict):
            continue
        b_id = b.get("businessId") or b.get("id")
        p_id = b.get("prisonId", 1)
        pb = player_biz_map.get((b_id, p_id)) or player_biz_map.get(b_id) or {}
        real_level = pb.get("level", b.get("level", 0))

        rew_per_lvl = b.get("rewardPerLevel", 0)
        rew_type = b.get("rewardType", "cigarettes")
        cur_reward = real_level * rew_per_lvl
        next_reward = (real_level + 1) * rew_per_lvl

        if real_level > 0 and cur_reward > 0:
            norm_type = DropParser._normalize_currency(rew_type) or rew_type
            pending_resources[norm_type] = pending_resources.get(norm_type, 0) + cur_reward

        p_name = prison_names_map.get(int(p_id)) if p_id is not None else None
        merged_businesses.append({
            "businessId": b_id,
            "prisonId": p_id,
            "prisonName": p_name or f"Тюрьма #{p_id}",
            "title": b.get("title") or b.get("name") or f"Бизнес #{b_id}",
            "level": real_level,
            "maxLevel": b.get("maxLevel", 8),
            "rewardType": rew_type,
            "rewardPerLevel": rew_per_lvl,
            "currentReward": cur_reward,
            "nextReward": next_reward,
            "upgradeCost": b.get("upgradeCost", 0),
        })

    active_businesses = [b for b in merged_businesses if b["level"] > 0]
    result_biz = active_businesses if active_businesses else merged_businesses

    t_state = player_data.get("talentState") or {}
    t_pts = int(
        player_data.get("talentPointsTotal")
        or player_data.get("talents")
        or (int(t_state.get("spentPoints", 0)) + int(t_state.get("unspentPoints", 0)))
        or 0
    )
    last_energy_restore = player_data.get("lastEnergyRestoreTime") or player_data.get("energyRestoreTime")
    from workers.routine_worker import get_toilet_paper_reset_info
    tp_info = get_toilet_paper_reset_info(can_claim_paper)

    parcels_progress = None
    if getattr(get_runtime(account_id), "player_api", None) is not None and hasattr(get_runtime(account_id).player_api, "get_stew_status"):
        try:
            from client.api.player import PlayerAPI
            stew_raw = await get_runtime(account_id).player_api.get_stew_status()
            parcels_progress = PlayerAPI.parse_parcels_progress(stew_raw)
            if parcels_progress is not None:
                hub.update_slice(account_id, "parcels_progress", parcels_progress, source_tag=tag)
        except Exception as st_err:
            logger.debug("get_stew_status in get_live_profile failed: %s", st_err)

    stew_val = (
        parcels_progress["stew_count"]
        if isinstance(parcels_progress, dict) and "stew_count" in parcels_progress
        else int(currencies.get("stew", 0) or 0)
    )
    game_res_entry = hub.get_slice(account_id, "game_resources", max_age_seconds=300.0, source_tag=tag)
    game_res_data = game_res_entry.data if (game_res_entry and isinstance(game_res_entry.data, dict)) else {}

    currencies_payload = {
        "cigarettes": currencies.get("cigarettes", 0),
        "sugar": currencies.get("sugar", 0),
        "rubles": currencies.get("rubles", 0),
        "paper": currencies.get("paper", 0),
        "soap": currencies.get("soap", 0),
        "stew": stew_val,
        "keys": currencies.get("keys", 0),
        "weapon_poison": poison_cnt,
        "weapon_gunshot": gunshot_cnt,
        "weapon_knife": knife_cnt,
    }
    if currencies.get("fortune_tickets") is not None:
        currencies_payload["wheel_tickets"] = currencies.get("fortune_tickets")
    elif game_res_data.get("wheel_tickets") is not None:
        currencies_payload["wheel_tickets"] = game_res_data.get("wheel_tickets")
    if currencies.get("blue_matches") is not None:
        currencies_payload["match_blue"] = currencies.get("blue_matches")
    elif game_res_data.get("wheel_blue_matches") is not None:
        currencies_payload["match_blue"] = game_res_data.get("wheel_blue_matches")
    if game_res_data.get("fartovy_red") is not None:
        currencies_payload["match_red"] = game_res_data.get("fartovy_red")
    if game_res_data.get("fartovy_green") is not None:
        currencies_payload["match_green"] = game_res_data.get("fartovy_green")
    if game_res_data.get("poker_chips") is not None:
        currencies_payload["poker_chips"] = game_res_data.get("poker_chips")
    resource_deltas = None
    is_valid_player = bool(player_data.get("id") or int(player_data.get("level") or 0) > 0)
    if is_valid_player:
        try:
            from core.database import compute_daily_resource_deltas
            resource_deltas = _finalize_resource_deltas(
                await compute_daily_resource_deltas(currencies_payload, engine=engine, account_id=account_id)
            )
        except Exception as rd_err:
            logger.debug("compute_daily_resource_deltas in get_live_profile failed: %s", rd_err)

    from client.http_client import get_game_now_ts
    from client.api.menyala import _parse_iso_ts
    srv_now_ts = round(get_game_now_ts(), 3)
    energy_cur = int(player_data.get("energy", 0) or 0)
    energy_max = int(player_data.get("maxEnergy", 50) or 50)
    energy_interval = int(player_data.get("energyRestoreIntervalSeconds") or 300)
    last_energy_ts = _parse_iso_ts(last_energy_restore)
    next_energy_at_ts = None
    full_energy_at_ts = None
    if last_energy_ts and energy_cur < energy_max and energy_interval > 0:
        elapsed = max(0.0, srv_now_ts - float(last_energy_ts))
        rem_to_next = energy_interval - (elapsed % energy_interval)
        next_energy_at_ts = round(srv_now_ts + rem_to_next, 3)
        ticks_needed = max(0, energy_max - energy_cur - 1)
        full_energy_at_ts = round(next_energy_at_ts + ticks_needed * energy_interval, 3)

    payload = {
        "success": True,
        "server_now_ts": srv_now_ts,
        "profile": {
            "id": player_data.get("id"),
            "nickname": player_data.get("nickname") or player_data.get("name") or "Арестант",
            "level": player_data.get("level", 0),
            "authority": player_data.get("authority", 0),
            "biceps": player_data.get("biceps", 0),
            "energy": energy_cur,
            "maxEnergy": energy_max,
            "guild": player_data.get("guild") or player_data.get("clan") or {},
            "talents": t_pts,
            "talentPointsTotal": t_pts,
            "lastEnergyRestoreTime": last_energy_restore,
            "energyRestoreIntervalSeconds": energy_interval,
            "next_energy_at_ts": next_energy_at_ts,
            "full_energy_at_ts": full_energy_at_ts,
            "beardDays": player_data.get("beardDays", 0),
            "canClaimToiletPaper": can_claim_paper,
            "toiletPaper": tp_info,
        },
        "toiletPaper": tp_info,
        "currencies": currencies_payload,
        "resource_deltas": resource_deltas,
        "parcels_progress": parcels_progress,
        "weapons": {
            "poisonCount": poison_cnt,
            "gunshotCount": gunshot_cnt,
            "knifeCount": knife_cnt,
        },
        "businesses": result_biz,
        "pendingResources": pending_resources,
        "lastBusinessCollectTime": last_collect,
        "lastCollectTime": last_collect,
        "nextBusinessCollectAt": next_collect_at,
        "businessCooldownSec": business_cooldown_sec,
        "businessCooldownTotalSec": business_cooldown_total,
        "characterLayers": _build_character_layers(player_data),
    }
    hub.update_slice(account_id, "profile", payload, source_tag=tag)
    return payload



@router.post("/actions/routine/collect")
async def action_routine_collect(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручной запуск сбора прибыли, туалетной бумаги, бороды, подогревов, подарков или календаря."""
    target = payload.get("target")
    if not target or target not in ALLOWED_ROUTINE_TARGETS:
        raise HTTPException(
            status_code=400,
            detail=f"Недопустимая цель '{target}'. Разрешено: {sorted(list(ALLOWED_ROUTINE_TARGETS))}",
        )

    player_api = get_runtime(account_id).player_api
    social_api = get_runtime(account_id).social_api
    engine = get_runtime(account_id).db_engine

    res: Dict[str, Any] = {}
    parsed: Dict[str, Any] = {}
    endpoint = ""

    try:
        if target == "business":
            if not player_api:
                raise HTTPException(503, "PlayerAPI not available")
            endpoint = "/api/player/business/collect"
            res = await player_api.collect_business_rewards()
            parsed = DropParser.parse_business_collect(res)
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target == "toilet_paper":
            if not player_api:
                raise HTTPException(503, "PlayerAPI not available")
            endpoint = "/api/daily/toilet-paper"
            res = await player_api.claim_toilet_paper()
            parsed = DropParser.parse_other(
                title="Туалетная бумага",
                subtitle="Ежедневный рулон собран",
                rewards=[{"currency": "paper", "label": "Бумага", "amount": 1}],
            )
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target == "beard":
            if not player_api:
                raise HTTPException(503, "PlayerAPI not available")
            endpoint = "/api/beard/update"
            res = await player_api.update_beard()
            if hasattr(player_api, "invalidate_init_cache"):
                try:
                    player_api.invalidate_init_cache()
                except Exception:
                    pass
            _flight_cache.invalidate(f"wardrobe_overview:{account_id}")
            _flight_cache.invalidate(f"profile:{account_id}")
            new_phase = int(res.get("beardPhase") or 0) if isinstance(res, dict) else 0
            try:
                _get_hub(account_id).patch_profile_resources(account_id, beardPhase=new_phase)
            except Exception:
                pass
            parsed = DropParser.parse_other(
                title="Бритье бороды",
                subtitle="Борода успешно сбрита",
                rewards=[],
            )
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target == "podogrev":
            if not player_api:
                raise HTTPException(503, "PlayerAPI not available")
            endpoint = "/api/podogrev/collect/all"
            res = await player_api.collect_all_podogrev()
            rew_list = []
            for k, v in res.items():
                c_k = DropParser._normalize_currency(k)
                if c_k and isinstance(v, (int, float)) and v > 0:
                    rew_list.append({
                        "currency": c_k,
                        "label": CURRENCY_LABELS.get(c_k, c_k),
                        "amount": int(v),
                    })
            parsed = DropParser.parse_other(
                title="Подогревы от корешей",
                subtitle="Все подогревы собраны",
                rewards=rew_list,
            )
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target == "gifts":
            if not social_api:
                raise HTTPException(503, "SocialAPI not available")
            endpoint = "/api/gifts/claim"
            inbox = await social_api.get_gifts_inbox()
            gifts_list = inbox.get("gifts") or inbox.get("items") or []
            claimed = 0
            for g in gifts_list:
                g_id = g.get("id") or g.get("giftId")
                if g_id:
                    try:
                        await social_api.claim_gift(g_id)
                        claimed += 1
                    except Exception:
                        pass
            res = {"claimed": claimed, "total": len(gifts_list)}
            parsed = DropParser.parse_other(
                title="Посылки от корешей",
                subtitle=f"Собрано посылок: {claimed}",
                rewards=[],
            )
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target == "friends":
            if not social_api:
                raise HTTPException(503, "SocialAPI not available")
            endpoint = "/api/friendship/accept-request"
            reqs = await social_api.get_friend_requests()
            flist = reqs.get("requests") or reqs.get("items") or []
            accepted = 0
            for req in flist:
                u_id = req.get("fromUserId") or req.get("userId") or req.get("id")
                if u_id:
                    try:
                        await social_api.accept_friend(int(u_id))
                        accepted += 1
                    except Exception:
                        pass
            res = {"accepted": accepted, "total": len(flist)}
            parsed = DropParser.parse_other(
                title="Заявки в кореша",
                subtitle=f"Принято заявок: {accepted}",
                rewards=[],
            )
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target == "monthly":
            if not social_api:
                raise HTTPException(503, "SocialAPI not available")
            endpoint = "/api/monthly/claim"
            st = await social_api.get_monthly_state()
            claimable_tiers = (
                st.get("user", {}).get("claimableTiers", [])
                if isinstance(st.get("user"), dict)
                else st.get("claimableTiers", [])
            )
            claimed_results = []
            if claimable_tiers:
                for t in claimable_tiers:
                    try:
                        c_res = await social_api.claim_monthly_reward(int(t))
                        claimed_results.append(c_res)
                    except Exception as e:
                        logger.warning("Error claiming tier %s: %s", t, e)
                res = {"claimed": len(claimed_results), "results": claimed_results}
                parsed = DropParser.parse_monthly_claim({"rewards": claimed_results}, tier="все доступные")
            else:
                tier = st.get("currentTier") or st.get("tier") or 1
                try:
                    res = await social_api.claim_monthly_reward(int(tier))
                except Exception:
                    res = {"claimed": 0, "message": "no_claimable_tiers"}
                parsed = DropParser.parse_monthly_claim(res, tier=tier)

            if engine:
                await DropParser.save_notification(account_id, parsed, engine)

        elif target in ("paper_roll", "kolsik"):
            if not player_api:
                raise HTTPException(503, "PlayerAPI not available")
            endpoint = "/api/kolsik/roll-paper"
            res = await player_api.roll_kolsik("paper")
            parsed = DropParser.parse_kolsik_roll(res, "paper")
            if engine:
                await DropParser.save_notification(account_id, parsed, engine)


        await _log_action(account_id, f"manual_{target}_collect", endpoint, 200, True, {
            "target": target, "result": res, "parsed": parsed
        })
        return {"success": True, "target": target, "result": res, "parsed": parsed}

    except httpx.HTTPStatusError as he:
        from core.game_action_feedback import classify_game_action_feedback, is_expected_game_rejection
        if is_expected_game_rejection(he):
            fb = classify_game_action_feedback(he, action_hint=target)
            logger.info("[ROUTINE] Штатный отказ игры (%s): %s", target, fb["message"])
            await _log_action(account_id, f"manual_{target}_collect", endpoint, fb["status_code"] or 400, True, {"skipped": True, **fb})
            return {"success": False, "target": target, **fb}
        await _log_action(account_id, f"manual_{target}_collect", endpoint, 500, False, {
            "target": target, "error": str(he)
        })
        raise HTTPException(status_code=500, detail=str(he))
    except HTTPException:
        raise
    except Exception as e:
        await _log_action(account_id, f"manual_{target}_collect", endpoint, 500, False, {
            "target": target, "error": str(e)
        })
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# НОВЫЕ ХУКИ ИГРЫ (БИЗНЕСЫ, КОРЕША, БАФФЫ, ТАЛАНТЫ, КОЛЛЕКЦИИ, БАУЛЫ)
# ============================================================================

_MAX_LEVEL_BUSINESSES: set[tuple[int, int, int]] = set()


@router.post("/actions/business/upgrade")
async def action_upgrade_business(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручная прокачка уровня бизнеса (с кэшированием максимального уровня)."""
    business_id = payload.get("businessId")
    prison_id = payload.get("prisonId", 1)
    if not business_id:
        raise HTTPException(status_code=400, detail="businessId обязателен")

    bid = int(business_id)
    pid = int(prison_id)
    max_key = (int(account_id), bid, pid)
    if max_key in _MAX_LEVEL_BUSINESSES:
        raise HTTPException(status_code=400, detail="Достигнут максимальный уровень")

    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    try:
        res = await player_api.upgrade_business(bid, pid)
        await _log_action(account_id, "upgrade_business", f"/api/player/business/upgrade?businessId={bid}&prisonId={pid}", 200, True, res)
        return {"success": True, "result": res}
    except httpx.HTTPStatusError as he:
        sc = int(getattr(getattr(he, "response", None), "status_code", 400) or 400)
        resp_text = str(getattr(getattr(he, "response", None), "text", "") or he)
        if 400 <= sc < 500:
            if "максимальный уровень" in resp_text.lower() or "max level" in resp_text.lower():
                _MAX_LEVEL_BUSINESSES.add(max_key)
            await _log_action(account_id, "upgrade_business", f"/api/player/business/upgrade?businessId={bid}&prisonId={pid}", sc, True, {"skipped": True, "reason": resp_text})
            raise HTTPException(status_code=sc, detail=resp_text)
        await _log_action(account_id, "upgrade_business", f"/api/player/business/upgrade?businessId={bid}&prisonId={pid}", 500, False, {"error": str(he)})
        raise HTTPException(status_code=500, detail=str(he))
    except Exception as e:
        await _log_action(account_id, "upgrade_business", f"/api/player/business/upgrade?businessId={bid}&prisonId={pid}", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))



@router.get("/monthly/state")
async def get_monthly_state(account_id: int = 1, force: bool = Query(False)) -> Dict[str, Any]:
    """Получение актуального состояния Месячных делюг, полного календаря на месяц и этапных наград."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "monthly", max_age_seconds=180.0, source_tag=tag)
        if warm is not None and isinstance(warm.data, dict) and "schedule" in warm.data:
            return warm.data

    try:
        from datetime import datetime as _dt
        from core.config import MSK_TZ
        from core.database import get_monthly_tasks, upsert_monthly_tasks
        from client.api.monthly import parse_monthly_state

        st = await social_api.get_monthly_state()
        engine = get_runtime(account_id).db_engine
        cur_ym = _dt.now(MSK_TZ).strftime("%Y-%m")
        if isinstance(st, dict) and isinstance(st.get("global"), dict):
            gy = st["global"].get("year")
            gm = st["global"].get("month")
            if gy and gm:
                cur_ym = f"{int(gy):04d}-{int(gm):02d}"

        history_rows = await get_monthly_tasks(cur_ym, engine=engine, account_id=account_id) if engine else []
        parsed = parse_monthly_state(st, history_rows=history_rows)

        if engine and parsed.get("schedule"):
            try:
                await upsert_monthly_tasks(
                    parsed["year_month"],
                    parsed["schedule"],
                    source="api",
                    engine=engine,
                    account_id=account_id,
                )
            except Exception as db_err:
                logger.debug("upsert_monthly_tasks in get_monthly_state failed: %s", db_err)

        if isinstance(st, dict):
            user_m = st.get("user") or {}
            global_m = st.get("global") or {}
            active_day_id = user_m.get("activeDayId")
            user_days = user_m.get("days") or {}
            days_defs = global_m.get("days") or []
            today_def = next((d for d in days_defs if isinstance(d, dict) and d.get("dayId") == active_day_id), None)
            day_prog = user_days.get(str(active_day_id)) or user_days.get(active_day_id) or {}
            today_cur = int(day_prog.get("progress") or 0)
            today_tgt = int((today_def or {}).get("target") or 0)
            today_obj = st.get("today")
            if isinstance(today_obj, dict):
                today_obj.setdefault("current", today_cur)
                if today_tgt > 0:
                    today_obj.setdefault("target", today_tgt)
            elif today_def:
                st["today"] = {
                    "dayId": active_day_id,
                    "title": today_def.get("title") or today_def.get("action") or "",
                    "action": today_def.get("action") or "",
                    "current": today_cur,
                    "target": today_tgt,
                    "completed": bool(day_prog.get("completed", False)),
                }

        payload = {"success": True, "state": st, **parsed}
        hub.update_slice(account_id, "monthly", payload, source_tag=tag)
        return payload
    except Exception as e:
        log_upstream_exception(logger, "Error fetching monthly state: %s", e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/monthly/claim")
async def post_monthly_claim(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручной сбор готовой этапной награды Месячных делюг."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")
    tier_raw = payload.get("tier") or payload.get("reward_id")
    if tier_raw is None:
        raise HTTPException(status_code=400, detail="Не указан tier награды")
    try:
        tier = int(tier_raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Некорректный tier награды")

    try:
        res = await social_api.claim_monthly_reward(tier)
        engine = get_runtime(account_id).db_engine
        if engine:
            try:
                parsed_drop = DropParser.parse_monthly_claim(res if isinstance(res, dict) else {}, tier=tier)
                await DropParser.save_notification(account_id, parsed_drop, engine)
            except Exception as ne:
                logger.debug("save_notification for monthly claim failed: %s", ne)

        hub = _get_hub(account_id)
        hub.invalidate_slice(account_id, "monthly")
        fresh = await get_monthly_state(account_id=account_id, force=True)
        hub.notify_mutation(account_id, "routine_action", reason="manual_monthly_claim")
        return {"success": True, "result": res, **fresh}
    except httpx.HTTPStatusError as he:
        from core.game_action_feedback import classify_game_action_feedback, is_expected_game_rejection
        if is_expected_game_rejection(he):
            fb = classify_game_action_feedback(he, action_hint=target)
            logger.info("[ROUTINE] Штатный отказ игры (%s): %s", target, fb["message"])
            await _log_action(account_id, f"manual_{target}_collect", endpoint, fb["status_code"] or 400, True, {"skipped": True, **fb})
            return {"success": False, "target": target, **fb}
        await _log_action(account_id, f"manual_{target}_collect", endpoint, 500, False, {
            "target": target, "error": str(he)
        })
        raise HTTPException(status_code=500, detail=str(he))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/actions/kolsik/roll")
async def action_kolsik_roll(payload: Optional[Dict[str, Any]] = Body(None), account_id: int = 1) -> Dict[str, Any]:
    """Ручная прокрутка/покупка наколки у Кольщика за туалетную бумагу или за рубли."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    engine = get_runtime(account_id).db_engine
    body = payload or {}
    currency = str(body.get("currency") or "paper").lower().strip()
    if currency not in ("paper", "rubles"):
        raise HTTPException(status_code=400, detail="currency must be 'paper' or 'rubles'")

    endpoint = "/api/kolsik/roll" if currency == "rubles" else "/api/kolsik/roll-paper"
    try:
        res = await player_api.roll_kolsik(currency)
        parsed = DropParser.parse_kolsik_roll(res, currency)
        if engine:
            await DropParser.save_notification(account_id, parsed, engine)
        await _log_action(account_id, "manual_kolsik_roll", endpoint, 200, True, {
            "currency": currency, "result": res, "parsed": parsed
        })
        return {"success": True, "currency": currency, "result": res, "parsed": parsed}
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        await _log_action(account_id, "manual_kolsik_roll", endpoint, 500, False, {
            "currency": currency, "error": str(e)
        })
        raise HTTPException(status_code=500, detail=str(e))



@router.get("/talents")
async def get_talents(account_id: int = 1) -> Dict[str, Any]:
    """Получение состояния дерева талантов."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    try:
        res = await player_api.get_talents_status()
        state = res.get("state") or {}
        raw_config = res.get("config") or []
        spent = int(state.get("spentPoints") or 0)
        unspent = int(state.get("unspentPoints") or 0)
        total_points = spent + unspent
        current_damage = int(state.get("currentDamage") or 0)
        required_damage = int(res.get("requiredDamage") or state.get("requiredDamage") or 0)
        talent_levels = state.get("talentLevels") or {}
        biceps = int(res.get("biceps") or 0)

        talents_list = []
        if isinstance(raw_config, list):
            for t_cfg in raw_config:
                if not isinstance(t_cfg, dict):
                    continue
                tid = int(t_cfg.get("id", 0))
                cur_lvl = int(talent_levels.get(str(tid), talent_levels.get(tid, t_cfg.get("currentLevel", 0))))
                talents_list.append({
                    "id": tid,
                    "name": t_cfg.get("name") or f"Талант {tid}",
                    "description": t_cfg.get("description") or "",
                    "currentLevel": cur_lvl,
                    "maxLevel": int(t_cfg.get("maxLevel") or t_cfg.get("levels") or 5),
                    "icon": t_cfg.get("icon") or "",
                    "cost": t_cfg.get("cost") or 1,
                })
        elif isinstance(raw_config, dict):
            for t_id_str, t_cfg in raw_config.items():
                try:
                    tid = int(t_id_str)
                except ValueError:
                    continue
                cur_lvl = int(talent_levels.get(t_id_str, talent_levels.get(tid, 0)))
                talents_list.append({
                    "id": tid,
                    "name": t_cfg.get("name") or f"Талант {tid}",
                    "description": t_cfg.get("description") or "",
                    "currentLevel": cur_lvl,
                    "maxLevel": int(t_cfg.get("maxLevel") or t_cfg.get("levels") or 5),
                    "icon": t_cfg.get("icon") or "",
                    "cost": t_cfg.get("cost") or 1,
                })

        talents_list.sort(key=lambda x: x["id"])

        state_obj = {
            "spentPoints": spent,
            "unspentPoints": unspent,
            "totalPoints": total_points,
            "currentDamage": current_damage,
            "requiredDamage": required_damage,
            "biceps": biceps,
            "talentLevels": talent_levels,
        }
        protected_state = _get_hub(account_id).merge_talents_state(int(account_id), state_obj, source_tag=_hub_source_tag(account_id)) or state_obj

        return {
            "success": True,
            "state": protected_state,
            "talents": talents_list,
            "raw": res,
        }
    except Exception as e:
        log_upstream_exception(logger, "Error fetching talents: %s", e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/actions/talents/upgrade")
async def action_upgrade_talent(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Прокачка таланта."""
    talent_id = payload.get("talentId")
    if not talent_id:
        raise HTTPException(status_code=400, detail="talentId обязателен")

    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    try:
        res = await player_api.upgrade_talent(int(talent_id))
        await _log_action(account_id, "upgrade_talent", "/api/talent/upgrade", 200, True, res)
        return {"success": True, "result": res}
    except Exception as e:
        await _log_action(account_id, "upgrade_talent", "/api/talent/upgrade", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


async def _fetch_collections_for_account(account_id: int, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Чистая сервисная функция получения/сборки коллекций строго для указанного account_id."""
    acc_id = int(account_id)
    rt = get_account_runtime(acc_id, fallback_default=False)
    player_api = getattr(rt, "player_api", None) if rt is not None else None
    if player_api is None and acc_id == 1:
        player_api = getattr(get_runtime(1), "player_api", None)
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    uid = user_id or 0
    try:
        res = await player_api.get_collections(uid)
        raw_collections = res.get("collections") or []
        player_progress = res.get("playerProgress") or {}
        progress_data = player_progress.get("data") or {}

        stashes = []
        stash_items = []
        try:
            init_data = await player_api.init_player()
            stashes = init_data.get("stashes") or []
        except Exception:
            pass

        try:
            sg = await player_api.get_stashgear_all()
            if isinstance(sg, dict):
                stash_items = (sg.get("camera") or []) + (sg.get("baryga") or [])
        except Exception:
            pass

        parsed_prisons = []
        for entry in raw_collections:
            # Двухуровневая структура: внешний элемент - тюрьма со списком collections: [...]
            if isinstance(entry, dict) and "collections" in entry and isinstance(entry["collections"], list):
                p_id = entry.get("prisonid") or entry.get("prisonId") or 0
                p_name = entry.get("prison") or entry.get("name") or f"Тюрьма #{p_id}"
                prison_progress = progress_data.get(str(p_id)) or progress_data.get(p_id) or {}
                if not isinstance(prison_progress, dict):
                    prison_progress = {}

                for col in entry["collections"]:
                    c_id = col.get("id") or col.get("collectionid") or col.get("collectionId") or 0
                    col_name = col.get("name") or f"Коллекция #{c_id}"
                    col_items = col.get("items") or []
                    col_progress = prison_progress.get(str(c_id)) or prison_progress.get(c_id) or {}
                    if not isinstance(col_progress, dict):
                        col_progress = {}

                    col_items_map = col_progress.get("items") if isinstance(col_progress.get("items"), dict) else col_progress

                    collected_items = 0
                    total_items = len(col_items) if col_items else 7
                    items_detail = []
                    all_ge_1 = True

                    for itm in col_items:
                        itm_id = itm.get("id") or itm.get("itemId")
                        cnt = int(col_items_map.get(str(itm_id), col_items_map.get(itm_id, 0)))
                        if cnt > 0:
                            collected_items += 1
                        else:
                            all_ge_1 = False

                        raw_img = itm.get("image") or itm.get("imageUrl") or itm.get("icon") or f"assets/PrisonV3/collections/{p_id}/{c_id}/{itm_id}.webp"
                        img_proxied = _proxy_asset_url(raw_img)

                        items_detail.append({
                            "id": itm_id,
                            "name": itm.get("name") or f"Предмет #{itm_id}",
                            "count": cnt,
                            "icon": img_proxied,
                            "imageUrl": img_proxied,
                            "owned": cnt > 0,
                        })

                    can_exchange = bool(total_items > 0 and collected_items >= total_items and all_ge_1)

                    parsed_prisons.append({
                        "prisonId": p_id,
                        "prisonName": p_name,
                        "collectionId": c_id,
                        "name": col_name,
                        "reward": col.get("rewards") or col.get("reward") or {},
                        "collected": collected_items,
                        "total": total_items,
                        "canExchange": can_exchange,
                        "items": items_detail,
                    })
            else:
                # Одноуровневая структура (для совместимости с плоскими моками)
                col = entry
                p_id = col.get("prisonid") or col.get("prisonId") or 0
                c_id = col.get("id") or col.get("collectionid") or col.get("collectionId") or 0
                col_name = col.get("name") or f"Коллекция #{c_id}"
                col_items = col.get("items") or []

                col_progress = progress_data.get(str(p_id), {}).get(str(c_id), {}) if isinstance(progress_data.get(str(p_id)), dict) else progress_data
                if not isinstance(col_progress, dict):
                    col_progress = {}

                col_items_map = col_progress.get("items") if isinstance(col_progress.get("items"), dict) else col_progress

                collected_items = 0
                total_items = len(col_items) if col_items else 7
                items_detail = []
                all_ge_1 = True

                for itm in col_items:
                    itm_id = itm.get("id") or itm.get("itemId")
                    cnt = int(col_items_map.get(str(itm_id), col_items_map.get(itm_id, 0)))
                    if cnt > 0:
                        collected_items += 1
                    else:
                        all_ge_1 = False

                    raw_img = itm.get("image") or itm.get("imageUrl") or itm.get("icon") or f"assets/PrisonV3/collections/{p_id}/{c_id}/{itm_id}.webp"
                    img_proxied = _proxy_asset_url(raw_img)

                    items_detail.append({
                        "id": itm_id,
                        "name": itm.get("name") or f"Предмет #{itm_id}",
                        "count": cnt,
                        "icon": img_proxied,
                        "imageUrl": img_proxied,
                        "owned": cnt > 0,
                    })

                can_exchange = bool(total_items > 0 and collected_items >= total_items and all_ge_1)

                parsed_prisons.append({
                    "prisonId": p_id,
                    "prisonName": f"Тюрьма #{p_id}",
                    "collectionId": c_id,
                    "name": col_name,
                    "reward": col.get("rewards") or col.get("reward") or {},
                    "collected": collected_items,
                    "total": total_items,
                    "canExchange": can_exchange,
                    "items": items_detail,
                })

        # Ранжирование: коллекции, доступные для обмена прямо сейчас (canExchange == True), всегда первыми
        parsed_prisons.sort(
            key=lambda c: (
                0 if c.get("canExchange") else 1,
                -(c.get("collected", 0) / max(1, c.get("total", 1))),
                c.get("prisonId", 0),
                c.get("collectionId", 0),
            )
        )

        return {
            "success": True,
            "collections": parsed_prisons,
            "stashes": stashes,
            "stashItems": stash_items,
        }
    except Exception as e:
        import secrets
        err_id = secrets.token_hex(4)
        log_upstream_exception(logger, "Error fetching collections [err_id=%s]: %s", err_id, e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=f"Ошибка загрузки коллекций (код: {err_id})")


@router.get("/collections")
async def get_collections(user_id: Optional[int] = Query(None), account_id: int = 1) -> Dict[str, Any]:
    """Получение коллекций игрока (справочник, прогресс и нычки)."""
    return await _fetch_collections_for_account(account_id=account_id, user_id=user_id)


@router.get("/live/collections")
async def get_live_collections(
    user_id: Optional[int] = Query(None),
    account_id: int = 1,
    force: bool = Query(False),
) -> Dict[str, Any]:
    """Алиас для получения коллекций игрока (с приоритетом готовых к обмену)."""
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if user_id is None and not force:
        warm = hub.get_slice(account_id, "collections", max_age_seconds=180.0, source_tag=tag)
        if warm is not None:
            return warm.data
    res = await _fetch_collections_for_account(account_id=account_id, user_id=user_id)
    if user_id is None and isinstance(res, dict):
        hub.update_slice(account_id, "collections", res, source_tag=tag)
    return res


@router.post("/daily/toilet-paper")
async def action_claim_toilet_paper(account_id: int = 1) -> Dict[str, Any]:
    """Ручной сбор бесплатной туалетной бумаги."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    try:
        from workers.routine_worker import get_toilet_paper_reset_info
        res = await player_api.claim_toilet_paper()
        _flight_cache.invalidate(f"profile:{account_id}")
        can_claim_after = bool(res.get("canClaimToiletPaper", False)) if isinstance(res, dict) else False
        return {
            "success": True,
            "result": res,
            "toiletPaper": get_toilet_paper_reset_info(can_claim_after),
        }
    except httpx.HTTPStatusError as he:
        from core.game_action_feedback import classify_game_action_feedback, is_expected_game_rejection
        from workers.routine_worker import get_toilet_paper_reset_info
        if is_expected_game_rejection(he):
            fb = classify_game_action_feedback(he, action_hint="toilet_paper")
            logger.info("[DAILY] Штатный отказ сбора туалетной бумаги: %s", fb["message"])
            return {"success": False, **fb, "toiletPaper": get_toilet_paper_reset_info(False)}
        log_upstream_exception(logger, "Ошибка сбора туалетной бумаги: %s", he)
        raise HTTPException(status_code=500, detail=str(he))
    except Exception as e:
        log_upstream_exception(logger, "Ошибка сбора туалетной бумаги: %s", e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/daily/podogrev-send")
async def action_send_podogrev(account_id: int = 1) -> Dict[str, Any]:
    """Ручная отправка бесплатных суточных подогревов друзьям."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    try:
        res = await player_api.send_all_podogrev()
        if isinstance(res, dict) and (res.get("success") is False or res.get("already_done")):
            return {
                "success": bool(res.get("success", False)),
                "already_done": bool(res.get("already_done", False)),
                "code": res.get("code", "already_done"),
                "notice_type": res.get("notice_type", "info"),
                "message": res.get("message") or "Подогревы уже отправлены сегодня",
                "result": res,
            }
        return {"success": True, "notice_type": "success", "result": res}
    except httpx.HTTPStatusError as he:
        from core.game_action_feedback import classify_game_action_feedback, is_expected_game_rejection
        if is_expected_game_rejection(he):
            fb = classify_game_action_feedback(he, action_hint="podogrev_send")
            logger.info("[DAILY] Штатный отказ отправки подогревов: %s", fb["message"])
            return {"success": False, **fb}
        log_upstream_exception(logger, "Ошибка отправки подогревов: %s", he)
        raise HTTPException(status_code=500, detail=str(he))
    except Exception as e:
        log_upstream_exception(logger, "Ошибка отправки подогревов: %s", e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/daily/katala-status")
async def get_katala_status(account_id: int = 1) -> JSONResponse:
    """Read-only проверка статуса бесплатной игры у Каталы (без траты рублей, строго fail-closed)."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from client.api.katala import KatalaAPI, is_free_game_available, _parse_iso_utc_safe
    from core.database import get_katala_guard_state
    from core.config import MSK_TZ

    no_store = {"Cache-Control": "no-store"}
    now_utc = _dt.now(_tz.utc)
    today_msk = now_utc.astimezone(MSK_TZ).strftime("%Y-%m-%d")

    guard: Dict[str, Any] = {}
    if get_runtime(account_id).db_engine:
        try:
            guard = await get_katala_guard_state(account_id=account_id, engine=get_runtime(account_id).db_engine)
        except Exception as g_err:
            logger.warning("Ошибка чтения guard_state Каталы: %s", g_err)

    guard_tripped = bool(guard.get("rubles_guard_tripped"))
    last_free_day_msk = guard.get("last_free_day_msk")
    played_today_msk = bool(last_free_day_msk == today_msk)

    player_api = get_runtime(account_id).player_api
    game_client = (
        getattr(player_api, "http", None)
        or getattr(player_api, "client", None)
        or getattr(player_api, "_client", None)
    ) if player_api else None
    if not game_client and hasattr(get_runtime(account_id), "game_client"):
        game_client = get_runtime(account_id).game_client

    if not player_api or not game_client:
        return JSONResponse(
            status_code=200,
            headers=no_store,
            content={
                "success": False,
                "free_available": False,
                "server_free_ok": False,
                "guard_tripped": guard_tripped,
                "already_played_today": played_today_msk,
                "played_today_msk": played_today_msk,
                "last_free_day_msk": last_free_day_msk,
                "seconds_left": None,
                "next_free_at_msk": None,
                "reason": "player_api_unavailable",
                "error": "PlayerAPI not available",
                "guard": guard,
            },
        )

    try:
        katala_api = KatalaAPI(client=game_client)
        raw_state = await katala_api.get_state()
        free_ok, free_reason = is_free_game_available(raw_state, now_utc=now_utc)

        seconds_left: Optional[int] = None
        next_free_at_msk: Optional[str] = None
        if not free_ok and isinstance(raw_state, dict):
            import re as _re
            m_cd = _re.search(r"_(\d+)s$", free_reason or "")
            if m_cd:
                seconds_left = int(m_cd.group(1))
            else:
                for cd_key in ("cooldownSec", "secondsLeft", "remainingSec", "nextFreeInSec"):
                    if raw_state.get(cd_key) is not None:
                        try:
                            val = int(float(raw_state[cd_key]))
                            if val > 0:
                                seconds_left = val
                                break
                        except (TypeError, ValueError):
                            pass

            last_play_raw = (
                raw_state.get("lastFreePlayTime")
                or raw_state.get("lastGameTime")
                or raw_state.get("lastFreeGameAt")
                or raw_state.get("lastPlayTime")
            )
            last_dt = _parse_iso_utc_safe(str(last_play_raw)) if last_play_raw else None
            if last_dt is not None:
                next_dt = last_dt + _td(hours=24)
                if seconds_left is None:
                    rem = int((next_dt - now_utc).total_seconds())
                    if rem > 0:
                        seconds_left = rem
                next_free_at_msk = next_dt.astimezone(MSK_TZ).strftime("%Y-%m-%d %H:%M МСК")
            elif seconds_left is not None and seconds_left > 0:
                next_free_at_msk = (now_utc + _td(seconds=seconds_left)).astimezone(MSK_TZ).strftime("%Y-%m-%d %H:%M МСК")

        already_played_today = bool(played_today_msk or not free_ok)
        resolved_reason = (
            "rubles_guard_tripped"
            if guard_tripped
            else ("already_played_today_msk" if played_today_msk and free_ok else free_reason)
        )
        return JSONResponse(
            status_code=200,
            headers=no_store,
            content={
                "success": True,
                "free_available": bool(free_ok and not played_today_msk and not guard_tripped),
                "server_free_ok": bool(free_ok),
                "guard_tripped": guard_tripped,
                "already_played_today": already_played_today,
                "played_today_msk": played_today_msk,
                "last_free_day_msk": last_free_day_msk,
                "seconds_left": seconds_left,
                "next_free_at_msk": next_free_at_msk,
                "reason": resolved_reason,
                "guard": guard,
                "state": raw_state,
            },
        )
    except Exception as e:
        logger.warning("Ошибка чтения статуса Каталы (fail-closed): %s", e)
        return JSONResponse(
            status_code=200,
            headers=no_store,
            content={
                "success": False,
                "free_available": False,
                "server_free_ok": False,
                "guard_tripped": guard_tripped,
                "already_played_today": played_today_msk,
                "played_today_msk": played_today_msk,
                "last_free_day_msk": last_free_day_msk,
                "seconds_left": None,
                "next_free_at_msk": None,
                "reason": "katala_state_error",
                "error": str(e),
                "guard": guard,
            },
        )



@router.post("/daily/katala-guard/reset")
async def reset_katala_guard(account_id: int = 1) -> Dict[str, Any]:
    """Ручной сброс Circuit Breaker Каталы пользователем."""
    if not get_runtime(account_id).db_engine:
        raise HTTPException(status_code=503, detail="Database not initialized")
    from core.database import reset_katala_rubles_guard
    await reset_katala_rubles_guard(account_id=account_id, engine=get_runtime(account_id).db_engine)
    return {"success": True, "message": "Circuit Breaker Каталы сброшен"}


@router.post("/daily/katala-play")
async def action_play_katala(account_id: int = 1) -> Dict[str, Any]:
    """Ручной запуск бесплатной суточной игры у Каталы (строго allow_paid=False)."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    try:
        from client.api.katala import KatalaAPI, play_free_daily_game
        game_client = (
            getattr(player_api, "http", None)
            or getattr(player_api, "client", None)
            or getattr(player_api, "_client", None)
        )
        if not game_client and hasattr(get_runtime(account_id), "game_client"):
            game_client = get_runtime(account_id).game_client
        katala_api = KatalaAPI(client=game_client)
        res = await play_free_daily_game(
            katala_api=katala_api,
            player_api=player_api,
            account_id=account_id,
            allow_paid=False,
            db_engine=get_runtime(account_id).db_engine,
        )
        return {"success": True, "result": res}
    except Exception as e:
        log_upstream_exception(logger, "Ошибка игры у Каталы: %s", e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/daily/monthly-claim")
async def action_claim_monthly(account_id: int = 1) -> Dict[str, Any]:
    """Ручной запуск проверки и сбора наград за выполненные тиры месячных делюг."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    try:
        state = await player_api.get_monthly_state(track_open=True)
        tiers_data = state.get("tiers") or state.get("items") or []
        claimable = state.get("claimableTiers") or []
        if not claimable and isinstance(tiers_data, list):
            for t in tiers_data:
                if isinstance(t, dict) and t.get("completed") and not t.get("claimed"):
                    t_id = t.get("tier") or t.get("id") or t.get("tierId")
                    if t_id is not None:
                        claimable.append(int(t_id))

        claimed = []
        for t_id in claimable:
            try:
                c_res = await player_api.claim_monthly_tier(t_id)
                claimed.append({"tier": t_id, "result": c_res})
            except Exception as e:
                logger.warning("Ошибка сбора тира %s месячных делюг: %s", t_id, e)

        return {"success": True, "claimableCount": len(claimable), "claimed": claimed}
    except Exception as e:
        log_upstream_exception(logger, "Ошибка сбора месячных делюг: %s", e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=str(e))



@router.post("/actions/collections/exchange")
async def action_exchange_collection(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Обмен (впаривание) собранной коллекции."""
    collection_id = payload.get("collectionId")
    if not collection_id:
        raise HTTPException(status_code=400, detail="collectionId обязателен")
    prison_id = payload.get("prisonId")
    user_id = payload.get("userId")

    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    try:
        res = await player_api.exchange_collection(int(collection_id), prison_id=prison_id, user_id=user_id)
        await _log_action(account_id, "exchange_collection", "/api/collection/player/vparit", 200, True, res)
        return {"success": True, "result": res}
    except httpx.HTTPStatusError as e:
        sc = e.response.status_code if e.response is not None else 502
        detail = str(e)
        try:
            err_json = e.response.json() if e.response is not None else {}
            if isinstance(err_json, dict) and (err_json.get("error") or err_json.get("message") or err_json.get("detail")):
                detail = str(err_json.get("error") or err_json.get("message") or err_json.get("detail"))
        except Exception:
            pass
        await _log_action(account_id, "exchange_collection", "/api/collection/player/vparit", sc, False, {"error": detail})
        raise HTTPException(status_code=sc if 400 <= sc < 500 else 502, detail=detail)
    except Exception as e:
        await _log_action(account_id, "exchange_collection", "/api/collection/player/vparit", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/bauls")
async def get_bauls(account_id: int = 1, force: bool = Query(False)) -> Dict[str, Any]:
    """Получение статистики баулов с обогащенными иконками и подписями наград."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "bauls", max_age_seconds=180.0, source_tag=tag)
        if warm is not None:
            return warm.data
    try:
        res = await player_api.get_bauls_stat()
        data = res.get("data") if isinstance(res.get("data"), dict) and "stats" in res.get("data", {}) else res
        stats = data.get("stats") or {}
        lvl = int(stats.get("level") or 0)
        max_lvl = int(stats.get("maxLevel") or stats.get("max") or 30)
        cur_exp = int(stats.get("currentExp") or 0)
        exp_next = int(stats.get("expToNext") or 0)
        is_active = bool(stats.get("active", True))
        raw_pending = stats.get("pendingRewards") or []

        currency_names = {
            "authority": "Авторитет",
            "cigarettes": "Сигареты",
            "sugar": "Сахар",
            "rubles": "Рубли",
            "paper": "Бумага",
            "soap": "Мыло",
            "signet": "Перстни",
            "ore_signet": "Рудные перстни",
            "keys": "Ключи",
            "biceps": "Бицуха",
            "energy": "Энергия",
        }

        weapon_names = {
            "knife": "Финка",
            "poison": "Яд",
            "gunshot": "Самопал",
        }

        enriched_pending = []
        for item in raw_pending:
            if not isinstance(item, dict):
                continue
            t = str(item.get("type", "")).lower()
            i_id = str(item.get("id", ""))
            amt = int(item.get("amount") or 0)

            label = ""
            icon_key = ""
            img_url = None

            if t == "currency":
                label = currency_names.get(i_id, i_id.capitalize())
                icon_key = i_id
            elif t == "weapon":
                label = weapon_names.get(i_id, i_id.capitalize())
                icon_key = i_id
            elif t == "key":
                from client.api.boss import FALLBACK_BOSSES
                boss_map = {str(b["id"]): b["name"] for b in FALLBACK_BOSSES}
                b_title = item.get("bossTitle") or boss_map.get(str(i_id)) or f"Босс #{i_id}"
                label = f"Ключ: {b_title}"
                icon_key = "keys"
            elif t == "stash":
                label = "Нычка"
                icon_key = "stash"
            elif t == "tattoo":
                t_name = item.get("tattooName") or f"Тату #{i_id}"
                label = f"Тату: {t_name}"
                icon_key = "kolsik"
                raw_img = item.get("image")
                if raw_img:
                    img_url = _proxy_asset_url(str(raw_img))
            else:
                label = i_id or t or "Награда"
                icon_key = "boss"

            enriched_pending.append({
                **item,
                "type": t,
                "id": i_id,
                "amount": amt,
                "label": label,
                "iconKey": icon_key,
                "imageUrl": img_url,
            })

        payload = {
            "success": True,
            "stats": {
                "active": is_active,
                "level": lvl,
                "maxLevel": max_lvl,
                "currentExp": cur_exp,
                "expToNext": exp_next,
                "pendingRewards": enriched_pending,
                "isMaxLevel": lvl >= max_lvl,
            },
            "raw": res,
        }
        hub.update_slice(account_id, "bauls", payload, source_tag=tag)
        return payload
    except Exception as e:
        import secrets
        err_id = secrets.token_hex(4)
        log_upstream_exception(logger, "Error fetching bauls [err_id=%s]: %s", err_id, e)
        if is_client_closed_error(e):
            raise HTTPException(status_code=503, detail="Аккаунт перезапускается, повторите запрос.")
        raise HTTPException(status_code=500, detail=f"Ошибка загрузки баулов (код: {err_id})")


@router.post("/actions/bauls/buy")
async def action_buy_baul(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Покупка / открытие баула."""
    baul_id = payload.get("baulId", 1)
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    try:
        res = await player_api.buy_baul(int(baul_id))
        await _log_action(account_id, "buy_baul", "/api/bauls/buy", 200, True, res)
        return {"success": True, "result": res}
    except httpx.HTTPStatusError as he:
        sc = int(getattr(getattr(he, "response", None), "status_code", 400) or 400)
        if 400 <= sc < 500:
            await _log_action(account_id, "buy_baul", "/api/bauls/buy", sc, True, {"skipped": True, "reason": str(he)})
            raise HTTPException(status_code=sc, detail=str(he))
        await _log_action(account_id, "buy_baul", "/api/bauls/buy", 500, False, {"error": str(he)})
        raise HTTPException(status_code=500, detail=str(he))
    except Exception as e:
        await _log_action(account_id, "buy_baul", "/api/bauls/buy", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))

