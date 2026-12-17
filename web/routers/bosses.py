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
import httpx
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

logger = logging.getLogger(__name__)
router = APIRouter()

def _enrich_boss_mode_rewards(
    boss: Dict[str, Any],
    owned_cameras_set: set,
    owned_clothing_set: set,
    owned_tattoos_set: set,
) -> None:
    """Рассчитывает точный порежимный прогресс (modeOwnedCount/modeTotalCount) и общий прогресс сета."""
    modes = boss.get("modes") or {}
    # Сначала собираем общий пул ID каждого сета (setName + pool_type) по всем режимам босса
    set_pools: Dict[tuple, set] = {}
    for _mk, m_data in modes.items():
        if not isinstance(m_data, dict):
            continue
        for item in m_data.get("items", []):
            kind = str(item.get("kind") or "")
            if kind in ("clothing_set", "clothing", "tattoo_set", "tattoo", "tattoo_pool"):
                pool_type = "clothing" if kind in ("clothing_set", "clothing") else "tattoo"
                sname = str(item.get("setName") or item.get("name") or "")
                raw_ids = item.get("modeItemIds") or item.get("itemIds") or []
                if sname and isinstance(raw_ids, list):
                    bucket = set_pools.setdefault((pool_type, sname), set())
                    for x in raw_ids:
                        if str(x).isdigit():
                            bucket.add(int(x))

    for mk, m_data in modes.items():
        if not isinstance(m_data, dict):
            continue
        m_data["isSolo"] = (mk == "odin")
        cam_obj = m_data.get("camera")
        if isinstance(cam_obj, dict) and cam_obj.get("id") is not None:
            cam_obj["owned"] = int(cam_obj["id"]) in owned_cameras_set

        from core.drop_parser import is_stashed_gear_item
        for item in (m_data.get("items") or []) + (m_data.get("sets") or []):
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            item_id = item.get("id")
            if kind in ("stash", "stashed_gear", "stash_gear", "stashgear", "stashgear_reward") and is_stashed_gear_item(
                name=item.get("name"),
                kind=kind,
                icon=item.get("previewUrl"),
                drop=item,
            ):
                item["kind"] = "stashed_gear"
                item["bonusText"] = "Заныканный шмот"
                item["previewUrl"] = "/static/assets/icons/stashed_gear.webp"
                continue
            if kind == "camera":
                is_owned = (int(item_id) in owned_cameras_set) if item_id is not None and str(item_id).isdigit() else False
                item["owned"] = is_owned
                item["modeOwnedCount"] = 1 if is_owned else 0
                item["modeTotalCount"] = 1
                item["ownedCount"] = item["modeOwnedCount"]
                item["totalCount"] = 1
                if not item.get("previewUrl") and item_id is not None and str(item_id).isdigit():
                    DropParser.load_cosmetic_catalog()
                    cam_meta = getattr(DropParser, "_camera_by_id", {}).get(int(item_id)) or {}
                    item["previewUrl"] = cam_meta.get("imageUrl") or "/static/assets/icons/room_reward.webp"
            elif kind in ("clothing_set", "clothing", "tattoo_set", "tattoo", "tattoo_pool"):
                pool_type = "clothing" if kind in ("clothing_set", "clothing") else "tattoo"
                owned_pool = owned_clothing_set if pool_type == "clothing" else owned_tattoos_set
                raw_ids = item.get("modeItemIds") or item.get("itemIds")
                if isinstance(raw_ids, list) and raw_ids:
                    mode_ids = [int(x) for x in raw_ids if str(x).isdigit()]
                    mode_set = set(mode_ids)
                    owned_cnt = len(mode_set & owned_pool)
                    total_cnt = len(mode_set)
                    item["modeItemIds"] = mode_ids
                    item["itemIds"] = mode_ids
                    item["modeOwnedCount"] = owned_cnt
                    item["modeTotalCount"] = total_cnt
                    item["ownedCount"] = owned_cnt
                    item["totalCount"] = total_cnt
                    item["owned"] = bool(total_cnt > 0 and owned_cnt >= total_cnt)
                    sname = str(item.get("setName") or item.get("name") or "")
                    full_pool = set_pools.get((pool_type, sname), mode_set)
                    item["setOwnedCount"] = len(full_pool & owned_pool)
                    if not item.get("setTotalCount"):
                        item["setTotalCount"] = len(full_pool)
                    for dt in item.get("itemsDetail") or []:
                        if isinstance(dt, dict) and dt.get("id") is not None and str(dt["id"]).isdigit():
                            dt["owned"] = int(dt["id"]) in owned_pool

                    # Обогащаем previewParts реальными спрайтами, zone и kind для Примерочной
                    DropParser.load_cosmetic_catalog()
                    cos_map = DropParser._clothing_by_id if pool_type == "clothing" else DropParser._tattoo_by_id
                    enriched_parts = []
                    for pid in mode_ids:
                        cmeta = cos_map.get(pid) or {}
                        p_url = cmeta.get("cardPreviewUrl") or cmeta.get("previewUrl") or ""
                        img_url = cmeta.get("imageUrl") or p_url
                        part_obj = {
                            "id": pid,
                            "kind": pool_type,
                            "zone": int(cmeta.get("zone") or 1),
                            "name": cmeta.get("name") or f"{'Вещь' if pool_type == 'clothing' else 'Наколка'} #{pid}",
                            "previewUrl": p_url,
                            "imageUrl": img_url,
                            "imageBackUrl": cmeta.get("imageBackUrl") or "",
                            "owned": pid in owned_pool,
                        }
                        if pool_type == "clothing":
                            part_obj["clothingId"] = pid
                        else:
                            part_obj["tattooId"] = pid
                        enriched_parts.append(part_obj)
                    if enriched_parts:
                        item["previewParts"] = enriched_parts
                        if not item.get("previewUrl"):
                            item["previewUrl"] = enriched_parts[0].get("previewUrl") or enriched_parts[0].get("imageUrl") or ""
                else:
                    is_owned = (int(item_id) in owned_pool) if item_id is not None and str(item_id).isdigit() else False
                    item["owned"] = is_owned
                    item["modeOwnedCount"] = 1 if is_owned else 0
                    item["modeTotalCount"] = int(item.get("modeTotalCount") or item.get("totalCount") or 1)
                    item["ownedCount"] = item["modeOwnedCount"]
                    item["totalCount"] = item["modeTotalCount"]

    boss["modeRewards"] = modes
    boss["battleModes"] = boss.get("battleModes") or list(modes.keys())



@router.get("/bosses/catalog")
async def get_bosses_catalog(account_id: int = 1) -> Dict[str, Any]:
    """Прямой эндпоинт получения каталога всех боссов и статистики игрока (per-account TTL-кэш 45с)."""
    from core.db.combo_repo import (
        compute_reserved_wins_from_data,
        current_msk_date,
        get_auto_combo_settings,
        get_today_combo_counts,
    )
    from web.routers.profile import _build_catalogs_uncached

    data = await _flight_cache.get_or_set(
        f"boss_catalog_full:{account_id}",
        45.0,
        lambda: _build_catalogs_uncached(account_id),
    )
    if isinstance(data, dict) and isinstance(data.get("bosses"), list):
        try:
            from core.feature_flags import is_feature_enabled_for_account_id
            engine = get_engine()
            ac_feature_on = await is_feature_enabled_for_account_id("auto_combo", account_id, engine=engine)
            ac_cfg = await get_auto_combo_settings(engine, account_id) if ac_feature_on else {"enabled": False}
            enabled = bool(ac_feature_on and ac_cfg.get("enabled"))
            counts_map = await get_today_combo_counts(engine, account_id, date_msk=current_msk_date()) if enabled else {}
            reserved_map = compute_reserved_wins_from_data(ac_cfg, counts_map) if enabled else {}
            quota_by_boss: Dict[int, Dict[str, int]] = {}
            if enabled:
                for tgt in ac_cfg.get("targets") or []:
                    bid = int(tgt.get("boss_id") or 0)
                    if bid <= 0:
                        continue
                    qs = tgt.get("quotas") or {}
                    q_tot = sum(max(0, int(qs.get(m) or 0)) for m in ("pacansky", "blotnoy", "avtoritetny"))
                    d_tot = sum(max(0, int(counts_map.get((bid, m), 0))) for m in ("pacansky", "blotnoy", "avtoritetny"))
                    quota_by_boss[bid] = {"quota": q_tot, "done": min(q_tot, d_tot), "reserved": int(reserved_map.get(bid, 0))}
            enriched_bosses = []
            for b in data["bosses"]:
                if isinstance(b, dict):
                    b_copy = dict(b)
                    bid = int(b_copy.get("id") or 0)
                    q_info = quota_by_boss.get(bid)
                    if enabled and q_info and q_info["quota"] > 0:
                        b_copy["auto_combo_badge"] = {"enabled": True, **q_info}
                    else:
                        b_copy["auto_combo_badge"] = None
                    enriched_bosses.append(b_copy)
                else:
                    enriched_bosses.append(b)
            return {**data, "bosses": enriched_bosses}
        except Exception:
            pass
    return data



TIME_MSK_REGEX = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@router.get("/live/boss")
async def get_live_boss(account_id: int = 1, force: bool = Query(False)) -> Dict[str, Any]:
    """Получение состояния боя с боссом, сессии, эффективного урона оружия, откатов и статуса доступности всех 58 боссов."""
    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "boss", max_age_seconds=90.0, source_tag=tag)
        if warm is not None:
            return warm.data

    async def _safe_bootstrap():
        return await boss_api.get_bootstrap()

    async def _safe_weapons():
        try:
            return await boss_api.get_weapons()
        except Exception:
            return {}

    async def _safe_all_bosses():
        try:
            res = await boss_api.get_all_bosses()
            if res:
                return res
        except Exception:
            pass
        from client.api.boss import _load_bosses_catalog, FALLBACK_BOSSES
        return [dict(b) for b in (_load_bosses_catalog() or FALLBACK_BOSSES)]

    async def _safe_prisons():
        if get_runtime(account_id).prison_api:
            try:
                p_res = await get_runtime(account_id).prison_api.get_all_prisons()
                return p_res.get("prisons", []) if isinstance(p_res, dict) else p_res
            except Exception:
                return []
        return []

    async def _safe_wardrobe_inv():
        if get_runtime(account_id).player_api:
            try:
                return await get_runtime(account_id).player_api.get_wardrobe_inventory()
            except Exception:
                return None
        return None

    async def _fetch_bootstrap_now():
        if force:
            return await _safe_bootstrap()
        return await _flight_cache.get_or_set(f"boss_bootstrap:{account_id}", 2.0, _safe_bootstrap)

    try:
        bootstrap, weapons_data, raw_bosses, prisons_data, w_inv = await asyncio.gather(
            _fetch_bootstrap_now(),
            _flight_cache.get_or_set(f"boss_weapons:{account_id}", 300.0, _safe_weapons),
            _flight_cache.get_or_set(f"boss_list:{account_id}", 300.0, _safe_all_bosses),
            _flight_cache.get_or_set(f"prisons_all:{account_id}", 300.0, _safe_prisons),
            _flight_cache.get_or_set(f"wardrobe_inv:{account_id}", 600.0, _safe_wardrobe_inv),
        )
    except Exception as e:
        from core.server_health import GameMaintenanceError
        if isinstance(e, GameMaintenanceError):
            logger.info("Game maintenance while fetching boss live data (account_id=%s): %s", account_id, e)
            raise e
        logger.error("Error fetching boss live data: %s", e)
        raise HTTPException(status_code=502, detail=f"Failed to fetch boss data: {e}")

    # Оценка доступности боссов через точный резолвер
    from client.api.boss import BossAPI
    bosses = BossAPI.evaluate_bosses_availability(raw_bosses, bootstrap=bootstrap, prisons_data=prisons_data)
    try:
        if isinstance(w_inv, dict):
            oc = {int(x) for x in w_inv.get("ownedCameras", []) if str(x).isdigit()}
            ot = {int(x) for x in w_inv.get("ownedTattoos", []) if str(x).isdigit()}
            ocl = {int(x) for x in w_inv.get("ownedClothing", []) if str(x).isdigit()}
            for b_item in bosses:
                _enrich_boss_mode_rewards(b_item, oc, ocl, ot)
    except Exception:
        pass

    session_data = bootstrap.get("session") or bootstrap.get("currentBattle") or bootstrap.get("activeBoss")
    has_reward = bool(bootstrap.get("hasReward", False))
    state = bootstrap.get("state") or ("active" if session_data else "none")
    active_mode = str((session_data.get("mode") if isinstance(session_data, dict) else "") or "").lower().strip()
    is_solo_active = (active_mode == "odin")
    if isinstance(session_data, dict):
        session_data["isSolo"] = is_solo_active

    if not isinstance(weapons_data, dict):
        weapons_data = {}
    if not isinstance(bootstrap, dict):
        bootstrap = {}
    weapon_stats = weapons_data.get("weaponStatsEffective") or bootstrap.get("weaponStatsEffective") or {}
    if not isinstance(weapon_stats, dict):
        weapon_stats = {}

    def _pick_freshest_iso(*candidates: Optional[str]) -> Optional[str]:
        best_val: Optional[str] = None
        best_dt = None
        for cand in candidates:
            if not cand or not isinstance(cand, str):
                continue
            s = cand.strip()
            if not s:
                continue
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    from datetime import timezone
                    dt = dt.replace(tzinfo=timezone.utc)
                if best_dt is None or dt > best_dt:
                    best_dt = dt
                    best_val = s
            except Exception:
                if best_val is None:
                    best_val = s
        return best_val

    cooldowns = {
        "punchChestCooldownSec": weapons_data.get("punchChestCooldownSec", 28800),
        "kickBallsCooldownSec": weapons_data.get("kickBallsCooldownSec", 28800),
        "pokeEyesCooldownSec": weapons_data.get("pokeEyesCooldownSec", 28800),
        "kneeEarCooldownSec": weapons_data.get("kneeEarCooldownSec", 28800),
    }

    hub_boss_entry = hub.get_slice(account_id, "boss")
    hub_melee_ts = (hub_boss_entry.data.get("meleeTimestamps") or {}) if (hub_boss_entry and isinstance(hub_boss_entry.data, dict)) else {}

    bw = getattr(get_runtime(account_id), "boss_worker", None)
    worker_ts_map: Dict[str, Optional[str]] = {}
    if bw is not None and getattr(bw, "account_id", account_id) == account_id:
        ready_map = getattr(bw, "melee_ready_at", None) or {}
        now_epoch = time.time()
        from datetime import timezone
        for w_name, ts_key, cd_key in (
            ("punchChest", "lastPunchChestTime", "punchChestCooldownSec"),
            ("kickBalls", "lastKickBallsTime", "kickBallsCooldownSec"),
            ("pokeEyes", "lastPokeEyesTime", "pokeEyesCooldownSec"),
            ("kneeEar", "lastKneeEarTime", "kneeEarCooldownSec"),
        ):
            ready_ts = float(ready_map.get(w_name, 0.0) or 0.0)
            if ready_ts > now_epoch:
                cd_val = int(cooldowns.get(cd_key, 28800) or 28800)
                inferred_dt = datetime.fromtimestamp(ready_ts - cd_val, tz=timezone.utc)
                worker_ts_map[ts_key] = inferred_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    melee_ts = {
        k: _pick_freshest_iso(weapons_data.get(k), bootstrap.get(k), hub_melee_ts.get(k), worker_ts_map.get(k))
        for k in ("lastPunchChestTime", "lastKickBallsTime", "lastPokeEyesTime", "lastKneeEarTime")
    }

    player_stats = bootstrap.get("playerStats") or {}

    # Расчет эффективного урона оружия за 1 удар (базовые: Яд 250, Самопал 60, Финка 30)
    poi_dmg = int(weapon_stats.get("poison") or weapon_stats.get("poisonDamage") or weapons_data.get("poisonDamage") or 250)
    gun_dmg = int(weapon_stats.get("gunshot") or weapon_stats.get("gunshotDamage") or weapons_data.get("gunshotDamage") or 60)
    kni_dmg = int(weapon_stats.get("knife") or weapon_stats.get("knifeDamage") or weapons_data.get("knifeDamage") or 30)
    if poi_dmg <= 0:
        poi_dmg = 250
    if gun_dmg <= 0:
        gun_dmg = 60
    if kni_dmg <= 0:
        kni_dmg = 30
    weapon_damages = {
        "poison": poi_dmg,
        "gunshot": gun_dmg,
        "knife": kni_dmg,
    }

    # Загрузка активного пресета (при наличии)
    active_preset_info = None
    engine = get_runtime(account_id).db_engine or get_engine()
    if engine:
        try:
            async with get_session(engine) as session:
                stmt_act = select(BossPreset).where(BossPreset.account_id == account_id, BossPreset.is_running == True)
                act_p = (await session.execute(stmt_act)).scalar_one_or_none()
                if act_p:
                    active_preset_info = {
                        "id": act_p.id,
                        "name": act_p.name,
                        "items": act_p.items or [],
                        "daily_enabled": act_p.daily_enabled,
                        "schedule_time_msk": act_p.schedule_time_msk,
                        "is_running": act_p.is_running,
                        "current_step_index": act_p.current_step_index,
                        "last_status": act_p.last_status,
                    }
        except Exception:
            pass

    from client.http_client import get_game_now_ts
    payload = {
        "success": True,
        "server_now_ts": round(get_game_now_ts(), 3),
        "state": state,
        "hasReward": has_reward,
        "isSolo": is_solo_active,
        "session": session_data,
        "combo": bootstrap.get("combo"),
        "weaponStatsEffective": weapon_stats,
        "weaponDamages": weapon_damages,
        "meleeTimestamps": melee_ts,
        "cooldowns": cooldowns,
        "playerStats": player_stats,
        "bosses": bosses,
        "activePreset": active_preset_info,
    }
    hub.update_slice(account_id, "boss", payload, source_tag=tag)
    return payload


# ============================================================================
# ПРЕСЕТЫ БОССОВ (CRUD, РАСПИСАНИЕ МСК, RUN / STOP)
# ============================================================================

@router.get("/boss/presets")
async def get_boss_presets(account_id: int = 1) -> Dict[str, Any]:
    """Получение всех сохраненных пресетов боссов для аккаунта."""
    engine = get_runtime(account_id).db_engine or get_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with get_session(engine) as session:
        stmt = select(BossPreset).where(BossPreset.account_id == account_id).order_by(BossPreset.id.asc())
        presets = (await session.execute(stmt)).scalars().all()

        return {
            "success": True,
            "presets": [
                {
                    "id": p.id,
                    "name": p.name,
                    "items": [
                        it for it in (p.items or [])
                        if not (isinstance(it, dict) and int(it.get("bossId") or it.get("boss_id") or it.get("id") or 0) == 1)
                    ],
                    "totalSteps": sum(
                        max(1, int(it.get("count") or 1))
                        for it in (p.items or [])
                        if isinstance(it, dict) and int(it.get("bossId") or it.get("boss_id") or it.get("id") or 0) != 1
                    ),
                    "daily_enabled": bool(p.daily_enabled),
                    "schedule_time_msk": p.schedule_time_msk,
                    "last_run_date_msk": p.last_run_date_msk,
                    "is_running": bool(p.is_running),
                    "current_step_index": p.current_step_index,
                    "last_status": p.last_status,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                    "updated_at": p.updated_at.isoformat() if p.updated_at else None,
                }
                for p in presets
            ],
        }


@router.post("/boss/presets")
async def create_boss_preset(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Создание нового пресета боссов с валидацией имени, шагов и времени МСК."""
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Имя пресета не может быть пустым")
    if len(name) > 100:
        raise HTTPException(status_code=400, detail="Имя пресета слишком длинное (макс 100 символов)")

    time_msk = str(payload.get("schedule_time_msk") or "09:00").strip()
    if not TIME_MSK_REGEX.match(time_msk):
        raise HTTPException(status_code=400, detail="Неверный формат времени (ожидается HH:MM, например '09:00')")

    items = payload.get("items")
    if not isinstance(items, list) or len(items) == 0:
        raise HTTPException(status_code=400, detail="Список шагов пресета не может быть пустым")

    cleaned_items = []
    for itm in items:
        if not isinstance(itm, dict):
            continue
        bid = itm.get("bossId") or itm.get("boss_id")
        if not bid or int(bid) == 1:
            continue
        cleaned_items.append({
            "bossId": int(bid),
            "bossName": str(itm.get("bossName") or itm.get("name") or f"Босс #{bid}").strip(),
            "mode": str(itm.get("mode") or "pacansky").strip(),
            "count": max(1, min(100, int(itm.get("count") or 1))),
        })

    if not cleaned_items:
        raise HTTPException(status_code=400, detail="Список шагов пресета должен содержать хотя бы одного валидного босса")

    daily_enabled = bool(payload.get("daily_enabled", False))

    engine = get_runtime(account_id).db_engine or get_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with get_session(engine) as session:
        preset = BossPreset(
            account_id=account_id,
            name=name,
            items=cleaned_items,
            daily_enabled=daily_enabled,
            schedule_time_msk=time_msk,
            is_running=False,
            current_step_index=0,
            last_status="Ожидание запуска",
        )
        session.add(preset)
        await session.commit()
        await session.refresh(preset)

        return {
            "success": True,
            "preset": {
                "id": preset.id,
                "name": preset.name,
                "items": preset.items,
                "daily_enabled": preset.daily_enabled,
                "schedule_time_msk": preset.schedule_time_msk,
                "last_run_date_msk": preset.last_run_date_msk,
                "is_running": preset.is_running,
                "current_step_index": preset.current_step_index,
                "last_status": preset.last_status,
                "created_at": preset.created_at.isoformat() if preset.created_at else None,
                "updated_at": preset.updated_at.isoformat() if preset.updated_at else None,
            },
        }


@router.patch("/boss/presets/{preset_id}")
async def update_boss_preset(
    preset_id: int,
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Обновление параметров существующего пресета боссов."""
    engine = get_runtime(account_id).db_engine or get_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with get_session(engine) as session:
        preset = await session.get(BossPreset, preset_id)
        if not preset or preset.account_id != account_id:
            raise HTTPException(status_code=404, detail="Пресет не найден")

        if "name" in payload:
            name = str(payload["name"]).strip()
            if not name:
                raise HTTPException(status_code=400, detail="Имя пресета не может быть пустым")
            if len(name) > 100:
                raise HTTPException(status_code=400, detail="Имя пресета слишком длинное (макс 100 символов)")
            preset.name = name

        if "schedule_time_msk" in payload:
            time_msk = str(payload["schedule_time_msk"]).strip()
            if not TIME_MSK_REGEX.match(time_msk):
                raise HTTPException(status_code=400, detail="Неверный формат времени (ожидается HH:MM)")
            preset.schedule_time_msk = time_msk

        if "daily_enabled" in payload:
            preset.daily_enabled = bool(payload["daily_enabled"])

        if "items" in payload:
            items = payload["items"]
            if not isinstance(items, list) or len(items) == 0:
                raise HTTPException(status_code=400, detail="Список шагов пресета не может быть пустым")
            cleaned_items = []
            for itm in items:
                if not isinstance(itm, dict):
                    continue
                bid = itm.get("bossId") or itm.get("boss_id")
                if not bid:
                    continue
                cleaned_items.append({
                    "bossId": int(bid),
                    "bossName": str(itm.get("bossName") or itm.get("name") or f"Босс #{bid}").strip(),
                    "mode": str(itm.get("mode") or "pacansky").strip(),
                    "count": max(1, min(100, int(itm.get("count") or 1))),
                })
            if not cleaned_items:
                raise HTTPException(status_code=400, detail="Список шагов пресета должен содержать хотя бы одного валидного босса")
            preset.items = cleaned_items

        preset.updated_at = datetime.utcnow()
        session.add(preset)
        await session.commit()
        await session.refresh(preset)

        return {
            "success": True,
            "preset": {
                "id": preset.id,
                "name": preset.name,
                "items": preset.items,
                "daily_enabled": preset.daily_enabled,
                "schedule_time_msk": preset.schedule_time_msk,
                "last_run_date_msk": preset.last_run_date_msk,
                "is_running": preset.is_running,
                "current_step_index": preset.current_step_index,
                "last_status": preset.last_status,
                "created_at": preset.created_at.isoformat() if preset.created_at else None,
                "updated_at": preset.updated_at.isoformat() if preset.updated_at else None,
            },
        }


@router.delete("/boss/presets/{preset_id}")
async def delete_boss_preset(preset_id: int, account_id: int = 1) -> Dict[str, Any]:
    """Удаление пресета боссов."""
    engine = get_runtime(account_id).db_engine or get_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with get_session(engine) as session:
        preset = await session.get(BossPreset, preset_id)
        if not preset or preset.account_id != account_id:
            raise HTTPException(status_code=404, detail="Пресет не найден")

        await session.delete(preset)
        await session.commit()

    return {"success": True, "message": "Preset deleted"}


@router.post("/boss/presets/{preset_id}/run")
async def run_boss_preset(preset_id: int, account_id: int = 1) -> Dict[str, Any]:
    """Ручной запуск пресета боссов."""
    engine = get_runtime(account_id).db_engine or get_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with get_session(engine) as session:
        # Останавливаем другие запущенные пресеты
        stmt_all = select(BossPreset).where(BossPreset.account_id == account_id, BossPreset.is_running == True)
        running_presets = (await session.execute(stmt_all)).scalars().all()
        for rp in running_presets:
            rp.is_running = False
            rp.last_status = "Остановлен (запущен другой пресет)"
            session.add(rp)

        preset = await session.get(BossPreset, preset_id)
        if not preset or preset.account_id != account_id:
            raise HTTPException(status_code=404, detail="Пресет не найден")

        preset.is_running = True
        preset.current_step_index = 0
        preset.last_status = "Запущен вручную"
        session.add(preset)
        await session.commit()
        await session.refresh(preset)

    bw = getattr(get_runtime(account_id), "boss_worker", None)
    if bw is not None and hasattr(bw, "invalidate_daily_limit_cache"):
        bw.invalidate_daily_limit_cache()
    ctrl = getattr(get_runtime(account_id), "scheduler_controller", None)
    if ctrl is not None:
        ctrl.trigger_boss_now(force_manual=True)
    elif bw:
        asyncio.create_task(bw.run_cycle(force_manual=True))

    _flight_cache.invalidate(f"boss:{account_id}")
    total_steps = sum(max(1, int(it.get("count") or 1)) for it in (preset.items or []) if isinstance(it, dict))
    hub = _get_hub(account_id)
    if hasattr(hub, "set_preset_state"):
        presets_res = await get_boss_presets(account_id=account_id)
        hub.set_preset_state(
            account_id,
            preset.id,
            current_step=preset.current_step_index,
            total_steps=total_steps,
            status="running",
            presets_list=presets_res.get("presets", []),
        )
    _schedule_hub_refresh(account_id, "boss", "presets")

    return {
        "success": True,
        "message": "Пресет запущен",
        "preset": {
            "id": preset.id,
            "name": preset.name,
            "items": preset.items,
            "totalSteps": total_steps,
            "daily_enabled": preset.daily_enabled,
            "schedule_time_msk": preset.schedule_time_msk,
            "is_running": preset.is_running,
            "current_step_index": preset.current_step_index,
            "last_status": preset.last_status,
        },
    }


@router.post("/boss/presets/{preset_id}/stop")
async def stop_boss_preset(preset_id: int, account_id: int = 1) -> Dict[str, Any]:
    """Остановка выполнения пресета боссов."""
    engine = get_runtime(account_id).db_engine or get_engine()
    if not engine:
        raise HTTPException(status_code=503, detail="Database unavailable")

    async with get_session(engine) as session:
        preset = await session.get(BossPreset, preset_id)
        if not preset or preset.account_id != account_id:
            raise HTTPException(status_code=404, detail="Пресет не найден")

        preset.is_running = False
        preset.last_status = "Остановлен пользователем"
        session.add(preset)
        await session.commit()
        await session.refresh(preset)

    _flight_cache.invalidate(f"boss:{account_id}")
    hub = _get_hub(account_id)
    if hasattr(hub, "set_preset_state"):
        presets_res = await get_boss_presets(account_id=account_id)
        hub.set_preset_state(
            account_id,
            None,
            status="stopped",
            presets_list=presets_res.get("presets", []),
        )
    _schedule_hub_refresh(account_id, "boss", "presets")

    return {
        "success": True,
        "message": "Пресет остановлен",
        "preset": {
            "id": preset.id,
            "name": preset.name,
            "is_running": preset.is_running,
            "last_status": preset.last_status,
        },
    }



@router.post("/actions/boss/buy-key")
async def action_boss_buy_key(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручная покупка 1 ключа босса (строго по белому списку до Лютого/Беса)."""
    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")
    raw_id = payload.get("bossId") if isinstance(payload, dict) else None
    try:
        boss_id = int(raw_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="bossId is required")

    from client.api.boss import BossAPI as _BossAPI
    spec = _BossAPI.get_buyable_key_spec(boss_id)
    if not spec:
        raise HTTPException(status_code=400, detail="Покупка ключей для этого босса запрещена")

    try:
        from core.runtime_registry import get_account_currency_lock
        async with get_account_currency_lock(account_id):
            res = await boss_api.buy_key(boss_id)
        if get_runtime(account_id).player_api and hasattr(get_runtime(account_id).player_api, "invalidate_init_cache"):
            get_runtime(account_id).player_api.invalidate_init_cache()
        await _log_action(account_id, "buy_boss_key", "/api/boss/buy-keys", 200, True, {
            "boss_id": boss_id,
            "boss_name": spec["name"],
            "currency": spec["currency"],
            "price": spec["price"],
        })
        _flight_cache.invalidate("boss", "state", account_id=account_id)
        invalidate_subcaches(account_id, "boss_list", "boss_weapons", "boss_catalog_full", "combo_user_context", "combo_boot", "combo_player")
        _schedule_hub_refresh(account_id, "boss")
        if get_runtime(account_id).player_api is not None:
            _schedule_hub_refresh(account_id, "profile")
        return {"success": True, "bossId": boss_id, "spec": spec, "data": res}
    except Exception as e:
        await _log_action(account_id, "buy_boss_key", "/api/boss/buy-keys", 400, False, {
            "boss_id": boss_id,
            "error": str(e),
        })
        raise HTTPException(status_code=502, detail=f"Ошибка покупки ключа: {e}")


BOSS_ACTION_LOCK_TIMEOUT_SEC = 5.0


class _BossCycleLockGuard:
    """Асинхронный контекстный менеджер для безопасного захвата boss_worker._cycle_lock с таймаутом."""

    def __init__(self, account_id: int, timeout_sec: float = BOSS_ACTION_LOCK_TIMEOUT_SEC) -> None:
        self.account_id = int(account_id or 1)
        self.timeout_sec = float(timeout_sec)
        self._lock: Optional[asyncio.Lock] = None
        self._acquired: bool = False

    async def __aenter__(self) -> None:
        bw = getattr(get_runtime(self.account_id), "boss_worker", None)
        lock = getattr(bw, "_cycle_lock", None) if bw is not None else None
        if lock is None:
            return
        self._lock = lock
        try:
            await asyncio.wait_for(lock.acquire(), timeout=self.timeout_sec)
            self._acquired = True
        except asyncio.TimeoutError:
            raise HTTPException(
                status_code=409,
                detail="Босс сейчас обрабатывается фоновым модулем, повторите через пару секунд",
            )

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._acquired and self._lock is not None and self._lock.locked():
            self._lock.release()
            self._acquired = False


@router.post("/actions/boss/hit")
async def action_boss_hit(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Нанесение ручного удара по боссу (рукопашная или оружие)."""
    weapon = payload.get("weapon")
    count = int(payload.get("count", 1))
    if not weapon or weapon not in ALLOWED_WEAPONS:
        raise HTTPException(
            status_code=400,
            detail=f"Недопустимое оружие '{weapon}'. Разрешено: {sorted(list(ALLOWED_WEAPONS))}",
        )

    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    async with _BossCycleLockGuard(account_id):
        return await _execute_action_boss_hit(account_id, boss_api, weapon, count)


async def _execute_action_boss_hit(account_id: int, boss_api: Any, weapon: str, count: int) -> Dict[str, Any]:

    try:
        res = await boss_api.hit_boss(weapon, count)
        await _log_action(account_id, "manual_boss_hit", "/api/boss/use-weapon", 200, True, {
            "weapon": weapon, "count": count, "result": res
        })
        from datetime import timezone
        melee_key_map = {
            "punchChest": ("lastPunchChestTime", "punchChestCooldownSec"),
            "kickBalls": ("lastKickBallsTime", "kickBallsCooldownSec"),
            "pokeEyes": ("lastPokeEyesTime", "pokeEyesCooldownSec"),
            "kneeEar": ("lastKneeEarTime", "kneeEarCooldownSec"),
        }
        now_utc = datetime.now(timezone.utc)
        resp_payload: Dict[str, Any] = {"success": True, "result": res, "server_now_ts": now_utc.timestamp()}
        if isinstance(res, dict) and res.get("currentHp") is not None:
            resp_payload["currentHp"] = res.get("currentHp")
        if weapon in melee_key_map:
            ts_key, cd_key = melee_key_map[weapon]
            raw_ts = res.get(ts_key) or res.get("hitTimestamp") if isinstance(res, dict) else None
            hit_ts = str(raw_ts) if raw_ts else now_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            cd_sec = 28800
            if isinstance(res, dict) and res.get(cd_key) is not None:
                try:
                    cd_sec = max(60, int(res.get(cd_key) or 28800))
                except (TypeError, ValueError):
                    cd_sec = 28800

            bw = getattr(get_runtime(account_id), "boss_worker", None)
            if bw is not None and getattr(bw, "account_id", account_id) == account_id:
                ready_dt = now_utc + timedelta(seconds=cd_sec)
                if hasattr(bw, "melee_ready_at") and isinstance(bw.melee_ready_at, dict):
                    bw.melee_ready_at[weapon] = max(float(bw.melee_ready_at.get(weapon, 0.0)), ready_dt.timestamp())
                if hasattr(bw, "_melee_next_ready_at") and isinstance(bw._melee_next_ready_at, dict):
                    bw._melee_next_ready_at[weapon] = ready_dt

            hub = _get_hub(account_id)
            boss_entry = hub.get_slice(account_id, "boss")
            melee_ts_map = dict((boss_entry.data.get("meleeTimestamps") or {}) if (boss_entry and isinstance(boss_entry.data, dict)) else {})
            melee_ts_map[ts_key] = hit_ts
            if boss_entry and isinstance(boss_entry.data, dict):
                patched = dict(boss_entry.data)
                patched["meleeTimestamps"] = melee_ts_map
                if resp_payload.get("currentHp") is not None and isinstance(patched.get("session"), dict):
                    sess_copy = dict(patched["session"])
                    sess_copy["currentHp"] = resp_payload["currentHp"]
                    patched["session"] = sess_copy
                hub.update_slice(account_id, "boss", patched)
            hub.emit_change(account_id, ["boss"], patch={"meleeTimestamps": melee_ts_map}, reason="manual_boss_hit")
            resp_payload["hitTimestamp"] = hit_ts
            resp_payload["cooldownSec"] = cd_sec
            resp_payload["meleeTimestamps"] = melee_ts_map
        return resp_payload
    except Exception as e:
        await _log_action(account_id, "manual_boss_hit", "/api/boss/use-weapon", 500, False, {
            "weapon": weapon, "count": count, "error": str(e)
        })
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _flight_cache.invalidate(f"boss:{account_id}", f"boss_bootstrap:{account_id}", f"boss_weapons:{account_id}")
        invalidate_subcaches(account_id, "boss_weapons")
        _schedule_hub_refresh(account_id, "boss", "profile")


_MANUAL_BOSS_START_INFLIGHT: set[int] = set()
_MANUAL_BOSS_START_LAST_TS: Dict[int, float] = {}
MANUAL_BOSS_START_COOLDOWN_SEC = 2.0


def _is_session_already_active_error(err_or_res: Any) -> bool:
    """Распознает ошибку сервера о том, что бой с боссом уже активен."""
    if isinstance(err_or_res, dict):
        msg = str(err_or_res.get("message") or err_or_res.get("error") or err_or_res.get("detail") or "").lower()
        code = str(err_or_res.get("code") or "").lower()
        return "session already active" in msg or "already active" in msg or code == "session_already_active"
    resp = getattr(err_or_res, "response", None)
    body = str(getattr(resp, "text", "") or "") if resp is not None else ""
    combined = f"{err_or_res} {body}".lower()
    return "session already active" in combined or "already active" in combined


@router.post("/actions/boss/start")
async def action_boss_start(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручной призыв / запуск боя с боссом."""
    boss_id = payload.get("bossId")
    mode = str(payload.get("mode", "pacansky") or "pacansky").lower().strip()
    raw_combo_mode = payload.get("comboMode") if payload.get("comboMode") is not None else payload.get("combo_mode")
    combo_mode = str(raw_combo_mode).lower().strip() if raw_combo_mode else None
    if combo_mode == "":
        combo_mode = None
    if not boss_id:
        raise HTTPException(status_code=400, detail="bossId обязателен")

    from client.api.boss import VALID_BOSS_MODES
    from client.api.combo import VALID_COMBO_MODES
    if mode not in VALID_BOSS_MODES:
        raise HTTPException(status_code=400, detail=f"Недопустимый режим боя '{mode}'")
    if combo_mode is not None and combo_mode not in VALID_COMBO_MODES:
        raise HTTPException(status_code=400, detail=f"Недопустимый режим комбо '{combo_mode}'")

    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    # Проверка блокировки босса перед запуском боя
    from client.api.boss import _load_bosses_catalog, FALLBACK_BOSSES
    catalog = _load_bosses_catalog() or FALLBACK_BOSSES
    b_meta = next((b for b in catalog if b.get("id") == int(boss_id)), None)
    if b_meta and b_meta.get("isLocked"):
        reason = b_meta.get("unlockReason") or "Босс временно заблокирован"
        raise HTTPException(status_code=400, detail=reason)

    now_m = time.monotonic()
    if account_id in _MANUAL_BOSS_START_INFLIGHT or (now_m - _MANUAL_BOSS_START_LAST_TS.get(account_id, 0.0)) < MANUAL_BOSS_START_COOLDOWN_SEC:
        return {
            "success": False,
            "code": "start_in_progress",
            "already_in_progress": True,
            "message": "Запуск боя уже выполняется, подождите 2 сек.",
        }

    lock_guard = _BossCycleLockGuard(account_id)
    await lock_guard.__aenter__()
    _MANUAL_BOSS_START_INFLIGHT.add(account_id)
    boot_cached: Optional[Dict[str, Any]] = None
    try:
        if hasattr(boss_api, "get_bootstrap"):
            try:
                boot_cached = await boss_api.get_bootstrap()
            except Exception:
                boot_cached = None

        if isinstance(boot_cached, dict) and b_meta:
            p_stats = boot_cached.get("playerStats") if isinstance(boot_cached.get("playerStats"), dict) else {}
            keys_map = p_stats.get("keys") if isinstance(p_stats.get("keys"), dict) else {}
            daily_wins_map = p_stats.get("dailyWins") if isinstance(p_stats.get("dailyWins"), dict) else {}
            req_kbid = b_meta.get("requiredKeyBossId")
            req_kcnt = int(b_meta.get("requiredKeysCount") or 0)
            if req_kbid and req_kcnt > 0:
                have_k = int(keys_map.get(str(req_kbid)) or keys_map.get(req_kbid) or 0)
                if have_k < req_kcnt:
                    msg = f"Не хватает ключей для атаки: требуется {req_kcnt}, в наличии {have_k}"
                    await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 400, False, {
                        "bossId": boss_id, "mode": mode, "code": "insufficient_keys", "error": msg
                    })
                    return {
                        "success": False,
                        "code": "insufficient_keys",
                        "required_keys": req_kcnt,
                        "available_keys": have_k,
                        "message": msg,
                    }
            daily_lim = int(b_meta.get("dailyLimit") or 0)
            if daily_lim > 0:
                dw_cnt = int(daily_wins_map.get(str(boss_id)) or daily_wins_map.get(int(boss_id)) or 0)
                if dw_cnt >= daily_lim:
                    msg = f"Достигнут дневной лимит побед на этого босса ({dw_cnt}/{daily_lim})"
                    await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 400, False, {
                        "bossId": boss_id, "mode": mode, "code": "daily_limit_reached", "error": msg
                    })
                    return {
                        "success": False,
                        "code": "daily_limit_reached",
                        "daily_wins": dw_cnt,
                        "daily_limit": daily_lim,
                        "message": msg,
                    }

        if combo_mode:
            res = await boss_api.start_battle(int(boss_id), str(mode), combo_mode=combo_mode)
        else:
            res = await boss_api.start_battle(int(boss_id), str(mode))
        if isinstance(res, dict) and res.get("success") is False:
            if _is_session_already_active_error(res):
                await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 400, False, {
                    "bossId": boss_id, "mode": mode, "error": "Бой уже идет", "raw": res
                })
                return {"success": False, "code": "session_already_active", "message": "Бой уже идет"}
            from core.game_action_feedback import classify_game_action_feedback
            fb = classify_game_action_feedback(res, action_hint="boss_start")
            err_text = fb["message"] if fb.get("code") in ("insufficient_resources", "limit_reached") else str(res.get("message") or res.get("error") or "Не удалось запустить бой")
            out_code = "insufficient_keys" if ("ключ" in err_text.lower()) else ("daily_limit_reached" if fb.get("code") == "limit_reached" else fb.get("code"))
            await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 400, False, {
                "bossId": boss_id, "mode": mode, "code": out_code, "error": err_text
            })
            return {"success": False, "code": out_code, "message": err_text, "result": res}
        await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 200, True, {
            "bossId": boss_id, "mode": mode, "comboMode": combo_mode, "result": res
        })
        ctrl = getattr(get_runtime(account_id), "scheduler_controller", None)
        if ctrl is not None and hasattr(ctrl, "set_boss_fast_mode"):
            try:
                ctrl.set_boss_fast_mode(True)
            except Exception:
                pass
        engine = get_runtime(account_id).db_engine
        if engine and get_runtime(account_id).boss_worker:
            cfg = await get_or_create_config(account_id, engine)
            if getattr(cfg, "boss_auto_melee", False) and not getattr(cfg, "is_paused", False):
                asyncio.create_task(get_runtime(account_id).boss_worker.trigger_auto_melee())
        return {"success": True, "result": res}
    except Exception as e:
        if _is_session_already_active_error(e):
            await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 400, False, {
                "bossId": boss_id, "mode": mode, "error": "Бой уже идет"
            })
            return {"success": False, "code": "session_already_active", "message": "Бой уже идет"}
        from core.game_action_feedback import classify_game_action_feedback, is_expected_game_rejection
        if is_expected_game_rejection(e):
            fb = classify_game_action_feedback(e, action_hint="boss_start")
            err_msg = fb["message"]
            out_code = "insufficient_keys" if ("ключ" in err_msg.lower()) else ("daily_limit_reached" if fb.get("code") == "limit_reached" else fb.get("code"))
            await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", 400, False, {
                "bossId": boss_id, "mode": mode, "code": out_code, "error": err_msg
            })
            return {"success": False, "code": out_code, "message": err_msg}
        status_code = getattr(getattr(e, "response", None), "status_code", None) if isinstance(e, httpx.HTTPStatusError) else None
        await _log_action(account_id, "manual_boss_start", "/api/boss/start-attack", int(status_code or 500), False, {
            "bossId": boss_id, "mode": mode, "error": str(e)
        })
        raise HTTPException(status_code=int(status_code or 500), detail=str(e))
    finally:
        await lock_guard.__aexit__(None, None, None)
        _MANUAL_BOSS_START_INFLIGHT.discard(account_id)
        _MANUAL_BOSS_START_LAST_TS[account_id] = time.monotonic()
        _flight_cache.invalidate(f"boss:{account_id}", f"boss_bootstrap:{account_id}", f"boss_weapons:{account_id}", f"boss_list:{account_id}", f"boss_catalog_full:{account_id}", f"combo_user_context:{account_id}", f"combo_boot:{account_id}")
        invalidate_subcaches(account_id, "boss_list", "boss_weapons", "boss_catalog_full", "combo_user_context", "combo_boot", "combo_player")
        _schedule_hub_refresh(account_id, "boss", "profile")


@router.post("/actions/boss/claim")
async def action_boss_claim(payload: Optional[Dict[str, Any]] = Body(None), account_id: int = 1) -> Dict[str, Any]:
    """Ручной сбор награды за поверженного босса."""
    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    claim_id = payload.get("claimId") if payload else None
    boss_name = payload.get("bossName") if payload else None
    mode = payload.get("mode") if payload else None
    async with _BossCycleLockGuard(account_id):
        return await _execute_action_boss_claim(account_id, boss_api, claim_id, boss_name, mode)


async def _execute_action_boss_claim(
    account_id: int,
    boss_api: Any,
    claim_id: Optional[Any],
    boss_name: Optional[str],
    mode: Optional[str],
) -> Dict[str, Any]:
    try:
        if not boss_name:
            try:
                bs = await boss_api.get_bootstrap()
                b_obj = (bs.get("session") or bs.get("currentBattle") or bs.get("activeBoss") or {}) if isinstance(bs, dict) else {}
                boss_name = b_obj.get("bossName") or b_obj.get("title") or bs.get("title")
                mode = mode or b_obj.get("mode")
            except Exception:
                pass
        before_inv = None
        if get_runtime(account_id).player_api and hasattr(get_runtime(account_id).player_api, "get_wardrobe_inventory"):
            try:
                before_inv = await get_runtime(account_id).player_api.get_wardrobe_inventory()
            except Exception:
                before_inv = None
        res = await boss_api.claim_reward(claim_id)
        bw = getattr(get_runtime(account_id), "boss_worker", None)
        if bw is not None and hasattr(bw, "on_boss_session_finished"):
            bw.on_boss_session_finished(str(claim_id) if claim_id is not None else None)
        else:
            from workers.boss.melee import clear_melee_cooldowns_for_account
            clear_melee_cooldowns_for_account(account_id, new_session_key=None)
        invalidate_subcaches(account_id, "wardrobe_inv", "boss_list", "boss_weapons", "boss_catalog_full", "combo_user_context", "combo_boot", "combo_player")
        parsed = DropParser.parse_boss_claim(res, boss_name=boss_name, mode=mode)
        if isinstance(before_inv, dict) and get_runtime(account_id).player_api and hasattr(get_runtime(account_id).player_api, "get_wardrobe_inventory"):
            try:
                after_inv = await get_runtime(account_id).player_api.get_wardrobe_inventory()
                if isinstance(after_inv, dict):
                    before_cl = {int(x) for x in before_inv.get("ownedClothing", []) if str(x).isdigit()}
                    before_tt = {int(x) for x in before_inv.get("ownedTattoos", []) if str(x).isdigit()}
                    after_cl = {int(x) for x in after_inv.get("ownedClothing", []) if str(x).isdigit()}
                    after_tt = {int(x) for x in after_inv.get("ownedTattoos", []) if str(x).isdigit()}
                    new_cl = after_cl - before_cl
                    new_tt = after_tt - before_tt
                    new_cm = {int(x) for x in after_inv.get("ownedCameras", []) if str(x).isdigit()} - {int(x) for x in before_inv.get("ownedCameras", []) if str(x).isdigit()}
                    DropParser.merge_inventory_diff_drops(parsed, new_cl, new_tt, new_cm)
                    parsed["drops"] = DropParser.enrich_drops_with_set_progress(
                        parsed.get("drops") or [],
                        owned_tattoo_ids=after_tt,
                        owned_clothing_ids=after_cl,
                        raw_claim_payload=res if isinstance(res, dict) else None,
                        before_tattoo_ids=before_tt,
                        before_clothing_ids=before_cl,
                    )
                    if isinstance(parsed.get("meta_json"), dict):
                        parsed["meta_json"]["reward_lines"] = DropParser.format_boss_rewards_lines(parsed)
                        parsed["meta_json"]["completed_sets"] = [
                            {
                                "set_id": dr.get("set_id") or dr.get("setId"),
                                "set_name": dr.get("set_name") or dr.get("setName") or dr.get("title") or "Комплект",
                                "owned_count": dr.get("owned_count"),
                                "total_parts": dr.get("total_parts"),
                                "bonus_text": dr.get("set_bonus_text") or "",
                                "kind": str(dr.get("kind") or "tattoo"),
                            }
                            for dr in (parsed.get("drops") or [])
                            if isinstance(dr, dict) and dr.get("set_completed") is True
                        ]
            except Exception:
                pass
        engine = get_runtime(account_id).db_engine
        from bot.notifier import dispatch_notification
        from workers.boss_worker import format_boss_outcome_telegram_message

        notifier = getattr(get_runtime(account_id), "notifier", None) or (
            getattr(get_runtime(account_id).boss_worker, "notifier", None)
            if getattr(get_runtime(account_id), "boss_worker", None) is not None
            else None
        )
        boss_w = getattr(get_runtime(account_id), "boss_worker", None)
        notified_keys = getattr(boss_w, "_notified_victory_keys", None) if boss_w is not None else None
        meta_p = parsed.get("meta_json") or {} if isinstance(parsed, dict) else {}
        ev_key = str((parsed.get("event_key") if isinstance(parsed, dict) else None) or f"boss_claim_{claim_id or meta_p.get('session_id') or ''}")
        if isinstance(parsed, dict) and ev_key:
            parsed["event_key"] = ev_key
        tg_msg = ""
        if isinstance(parsed, dict) and (
            parsed.get("outcome") == "victory" or "Победа над боссом" in str(parsed.get("title") or "")
        ):
            vic_item = {
                "boss_name": meta_p.get("boss_name") or boss_name or "Босс",
                "mode": meta_p.get("mode") or mode,
                "rewards": parsed.get("rewards") or [],
                "drops": parsed.get("drops") or [],
                "duration_formatted": meta_p.get("duration_formatted") or "00:00:00",
            }
            tg_msg = format_boss_outcome_telegram_message([vic_item], [])

        await dispatch_notification(
            account_id,
            parsed if isinstance(parsed, dict) else {},
            db_engine=engine,
            notifier=notifier,
            state_hub=_get_hub(account_id),
            tg_text=tg_msg or None,
            dedup_keys=notified_keys if isinstance(notified_keys, set) else None,
        )
        _flight_cache.invalidate("wardrobe_overview", "profile", account_id=account_id)
        _get_hub(account_id).notify_mutation(account_id, "boss_claimed", extra_domains=["boss", "profile", "notifications", "wardrobe"])
        await _log_action(account_id, "manual_boss_claim", "/api/boss/claim", 200, True, {
            "result": res, "parsed": parsed
        })
        return {"success": True, "result": res, "parsed": parsed}
    except Exception as e:
        await _log_action(account_id, "manual_boss_claim", "/api/boss/claim", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _flight_cache.invalidate(f"boss:{account_id}")
        invalidate_subcaches(account_id, "boss_weapons")
        _schedule_hub_refresh(account_id, "boss", "profile")


@router.get("/boss/friend-damage")
@router.post("/actions/boss/friend-damage")
async def action_boss_friend_damage(account_id: int = 1) -> Dict[str, Any]:
    """Сбор / получение урона от друзей на боссах."""
    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")
    try:
        res = await boss_api.get_friend_damage()
        await _log_action(account_id, "friend_damage", "/api/boss/friend-damage", 200, True, res)
        return {"success": True, "result": res}
    except Exception as e:
        await _log_action(account_id, "friend_damage", "/api/boss/friend-damage", 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))



@router.get("/boss/buffs")
async def get_boss_buffs(account_id: int = 1) -> Dict[str, Any]:
    """Получение каталога баффов на боссах с реальной проверкой доступности бригадных усилений."""
    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")
    try:
        tasks = [
            boss_api.get_boss_buffs(),
            boss_api.get_bootstrap(),
        ]
        has_guild_status = hasattr(boss_api, "get_guild_status") and callable(getattr(boss_api, "get_guild_status"))
        has_guild_buffs = hasattr(boss_api, "get_guild_buffs") and callable(getattr(boss_api, "get_guild_buffs"))
        has_shodnyak_buffs = hasattr(boss_api, "get_shodnyak_buffs") and callable(getattr(boss_api, "get_shodnyak_buffs"))

        tasks.append(boss_api.get_guild_status() if has_guild_status else asyncio.sleep(0, result={}))
        tasks.append(boss_api.get_guild_buffs() if has_guild_buffs else asyncio.sleep(0, result={}))
        tasks.append(boss_api.get_shodnyak_buffs() if has_shodnyak_buffs else asyncio.sleep(0, result={}))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        buffs_res, boot_res, guild_status_res, guild_buffs_res, shodnyak_res = results

        resp = buffs_res if isinstance(buffs_res, dict) else {}
        boot = boot_res if isinstance(boot_res, dict) else {}
        guild_status = guild_status_res if isinstance(guild_status_res, dict) else {}
        guild_buffs = guild_buffs_res if isinstance(guild_buffs_res, dict) else {}
        shodnyak_data = shodnyak_res if isinstance(shodnyak_res, dict) else {}

        raw_buffs = resp.get("data", {}).get("buffs") or resp.get("buffs") or []
        if isinstance(raw_buffs, dict):
            raw_buffs = list(raw_buffs.values())

        active_by_cat = boot.get("activeBuffsByCategory") or {}
        active_ids = set()
        for cat, items in active_by_cat.items():
            if isinstance(items, list):
                for it in items:
                    bid = it.get("id") if isinstance(it, dict) else str(it)
                    if bid:
                        active_ids.add(str(bid))

        buff_cooldowns = boot.get("buffCooldowns") or []
        cd_map = {}
        if isinstance(buff_cooldowns, list):
            for cd in buff_cooldowns:
                if isinstance(cd, dict):
                    cid = cd.get("id") or cd.get("buffId")
                    if cid:
                        cd_map[str(cid)] = cd.get("endsAt") or cd.get("cooldownEndsAt")

        normalized = []
        for buff in raw_buffs:
            if not isinstance(buff, dict):
                continue
            b_id = str(buff.get("id", ""))
            icon_path = buff.get("icon") or ""
            icon_url = _proxy_asset_url(icon_path) if icon_path else ""
            category = buff.get("category") or buff.get("type") or "temporary"
            title = buff.get("titleRu") or buff.get("title") or buff.get("name") or b_id
            desc = buff.get("descriptionRu") or buff.get("description") or ""

            normalized.append({
                "id": b_id,
                "title": title,
                "titleRu": title,
                "description": desc,
                "descriptionRu": desc,
                "category": category,
                "icon": icon_path,
                "iconUrl": icon_url,
                "priceTp": int(buff.get("priceTp", 0)),
                "cooldownSeconds": int(buff.get("cooldownSeconds", 0)),
                "durationHits": int(buff.get("durationHits", 0)),
                "isPurchasable": bool(buff.get("isPurchasable", False)),
                "stats": buff.get("buffs", []),
                "isActive": b_id in active_ids,
                "cooldownEndsAt": cd_map.get(b_id),
            })

        # Живой статус гильдии и привилегий
        in_guild = bool(guild_status.get("inGuild") or guild_status.get("guild"))
        guild_info = guild_status.get("guild") or {}
        guild_level = int(guild_info.get("level", 0))
        my_rank = guild_status.get("myRank") or {}
        my_rank_id = int(my_rank.get("rankId", 99))
        my_privileges = guild_status.get("myPrivileges") or []
        has_guild_privilege = (my_rank_id <= 3) or ("activateGuildBuff" in my_privileges)

        # Статусы баффов гильдии из /api/guild/buff
        gb_items = guild_buffs.get("buffs") or guild_buffs.get("data", {}).get("buffs") or []
        gb_status_map = {}
        if isinstance(gb_items, list):
            for gb in gb_items:
                if isinstance(gb, dict):
                    gid = gb.get("id") or gb.get("buffId")
                    if gid:
                        gb_status_map[str(gid)] = gb
        elif isinstance(gb_items, dict):
            gb_status_map = {str(k): v for k, v in gb_items.items() if isinstance(v, dict)}

        # Хелпер расчета состояния усиления бригады (Навались, Смотри не разбей)
        def _calc_guild_buff_state(buff_id: str, req_level: int, title: str, desc: str, icon: str) -> Dict[str, Any]:
            live_gb = gb_status_map.get(buff_id, {})
            is_act = bool(live_gb.get("isActive") or buff_id in active_ids)
            cd_val = live_gb.get("cooldownEndsAt") or cd_map.get(buff_id)

            if not in_guild:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"Нужен уровень бригады {req_level}",
                    "requiredGuildLevel": req_level,
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": True,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": "Вы не состоите в бригаде",
                    "cooldownEndsAt": None,
                }
            if guild_level < req_level:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"Нужен уровень бригады {req_level}",
                    "requiredGuildLevel": req_level,
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": True,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": f"Нужен уровень бригады {req_level} (сейчас {guild_level})",
                    "cooldownEndsAt": None,
                }
            if is_act:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"Нужен уровень бригады {req_level}",
                    "requiredGuildLevel": req_level,
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": False,
                    "isActive": True,
                    "canActivate": False,
                    "unlockReason": "Усиление уже активно",
                    "cooldownEndsAt": cd_val,
                }
            if cd_val:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"Нужен уровень бригады {req_level}",
                    "requiredGuildLevel": req_level,
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": False,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": "На перезарядке (откат)",
                    "cooldownEndsAt": cd_val,
                }
            if not has_guild_privilege:
                rank_name = my_rank.get("name") or f"ранг {my_rank_id}"
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"Нужен уровень бригады {req_level}",
                    "requiredGuildLevel": req_level,
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": False,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": f"Требуются полномочия в бригаде (ваш ранг: {rank_name})",
                    "cooldownEndsAt": None,
                }
            return {
                "id": buff_id,
                "title": title,
                "description": desc,
                "requirement": f"Нужен уровень бригады {req_level}",
                "requiredGuildLevel": req_level,
                "icon": icon,
                "iconUrl": icon,
                "isLocked": False,
                "isActive": False,
                "canActivate": True,
                "unlockReason": None,
                "cooldownEndsAt": None,
            }

        # Живой сходняк из /api/shodnyak/buffs
        shodnyak_buffs_list = shodnyak_data.get("buffs") or shodnyak_data.get("data", {}).get("buffs") or []
        shod_map = {}
        if isinstance(shodnyak_buffs_list, list):
            for sb in shodnyak_buffs_list:
                if isinstance(sb, dict):
                    sid = sb.get("id") or sb.get("buffId")
                    if sid:
                        shod_map[str(sid)] = sb
        elif isinstance(shodnyak_buffs_list, dict):
            shod_map = {str(k): v for k, v in shodnyak_buffs_list.items() if isinstance(v, dict)}

        # Ранг / место сходняка бригады
        shodnyak_rank = shodnyak_data.get("place") or shodnyak_data.get("rank") or guild_info.get("shodnyakRank")

        def _calc_shodnyak_buff_state(buff_id: str, place_req: str, min_p: int, max_p: int, title: str, desc: str, icon: str) -> Dict[str, Any]:
            live_sb = shod_map.get(buff_id, {})
            is_act = bool(live_sb.get("isActive") or buff_id in active_ids)
            cd_val = live_sb.get("cooldownEndsAt") or cd_map.get(buff_id)
            is_unlocked = bool(live_sb.get("unlocked") or live_sb.get("available") or (shodnyak_rank and min_p <= int(shodnyak_rank) <= max_p))

            if not in_guild:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"{place_req} место в Сходняке",
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": True,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": "Вы не состоите в бригаде",
                    "cooldownEndsAt": None,
                }
            if not is_unlocked and not is_act:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"{place_req} место в Сходняке",
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": True,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": f"Закрыто (требуется {place_req} место в Сходняке)",
                    "cooldownEndsAt": None,
                }
            if is_act:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"{place_req} место в Сходняке",
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": False,
                    "isActive": True,
                    "canActivate": False,
                    "unlockReason": "Усиление активно",
                    "cooldownEndsAt": cd_val,
                }
            if cd_val:
                return {
                    "id": buff_id,
                    "title": title,
                    "description": desc,
                    "requirement": f"{place_req} место в Сходняке",
                    "icon": icon,
                    "iconUrl": icon,
                    "isLocked": False,
                    "isActive": False,
                    "canActivate": False,
                    "unlockReason": "На перезарядке (откат)",
                    "cooldownEndsAt": cd_val,
                }
            return {
                "id": buff_id,
                "title": title,
                "description": desc,
                "requirement": f"{place_req} место в Сходняке",
                "icon": icon,
                "iconUrl": icon,
                "isLocked": False,
                "isActive": False,
                "canActivate": True,
                "unlockReason": None,
                "cooldownEndsAt": None,
            }

        brigade_buffs = [
            {
                "category": "guild",
                "categoryTitle": "Усиление бригады",
                "description": "Бонусы по уровню вашей бригады",
                "items": [
                    _calc_guild_buff_state(
                        "guild_buff_poison", 50, "Навались", "Увеличивает урон ядом на 10%",
                        "/static/assets/icons/guild_buff_poison.png"
                    ),
                    _calc_guild_buff_state(
                        "guild_buff_gunshot", 40, "Смотри не разбей", "Увеличивает урон самопалом на 10%",
                        "/static/assets/icons/guild_buff_gunshot.png"
                    ),
                ],
            },
            {
                "category": "shodnyak_1",
                "categoryTitle": "Сходняк 1",
                "description": "Награда за 1-е место в Сходняке",
                "items": [
                    _calc_shodnyak_buff_state(
                        "shodnyak_zloba", "1", 1, 1, "Злоба (Яд)", "+2500 к урону ядом",
                        "/static/assets/icons/shodnyak_zloba.webp"
                    ),
                    _calc_shodnyak_buff_state(
                        "shodnyak_pepel", "1", 1, 1, "Пепел (Самопал)", "+2500 к урону самопалом",
                        "/static/assets/icons/shodnyak_pepel.webp"
                    ),
                ],
            },
            {
                "category": "shodnyak_2",
                "categoryTitle": "Сходняк 2",
                "description": "Награда за 2-е место в Сходняке",
                "items": [
                    _calc_shodnyak_buff_state(
                        "shodnyak_zhalo", "2", 2, 2, "Жало (Яд)", "+1500 к урону ядом",
                        "/static/assets/icons/shodnyak_zhalo.webp"
                    ),
                    _calc_shodnyak_buff_state(
                        "shodnyak_vzryvchatka", "2", 2, 2, "Взрывчатка (Самопал)", "+1500 к урону самопалом",
                        "/static/assets/icons/shodnyak_vzryvchatka.webp"
                    ),
                ],
            },
            {
                "category": "shodnyak_3",
                "categoryTitle": "Сходняк 3",
                "description": "Награда за 3-е место в Сходняке",
                "items": [
                    _calc_shodnyak_buff_state(
                        "shodnyak_zhestokiy", "3", 3, 3, "Жестокий (Яд)", "+1000 к урону ядом",
                        "/static/assets/icons/shodnyak_zhestokiy.webp"
                    ),
                    _calc_shodnyak_buff_state(
                        "shodnyak_shrapnel", "3", 3, 3, "Шрапнель (Самопал)", "+1000 к урону самопалом",
                        "/static/assets/icons/shodnyak_shrapnel.webp"
                    ),
                ],
            },
            {
                "category": "shodnyak_4_10",
                "categoryTitle": "Сходняк 4-10",
                "description": "Награда за 4-10 места в Сходняке",
                "items": [
                    _calc_shodnyak_buff_state(
                        "shodnyak_otrava", "4-10", 4, 10, "Отрава (Яд)", "+500 к урону ядом",
                        "/static/assets/icons/shodnyak_otrava.webp"
                    ),
                ],
            },
            {
                "category": "shodnyak_11_20",
                "categoryTitle": "Сходняк 11-20",
                "description": "Награда за 11-20 места в Сходняке",
                "items": [
                    _calc_shodnyak_buff_state(
                        "shodnyak_kislota", "11-20", 11, 20, "Кислота (Яд)", "+250 к урону ядом",
                        "/static/assets/icons/shodnyak_kislota.webp"
                    ),
                ],
            },
        ]

        return {
            "success": True,
            "ordinary": normalized,
            "brigade": brigade_buffs,
            "buffs": normalized,
        }
    except Exception as e:
        logger.error("Error fetching boss buffs: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/actions/boss/buffs/activate")
async def action_activate_boss_buff(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Активация обычного или бригадного усиления."""
    buff_id = payload.get("buffId") or payload.get("buff_id") or payload.get("id")
    if not buff_id:
        raise HTTPException(status_code=400, detail="buffId обязателен")
    buff_id_str = str(buff_id)

    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    engine = get_runtime(account_id).db_engine
    endpoint = "/api/boss-buffs/activate"
    try:
        if buff_id_str.startswith("guild_buff_"):
            endpoint = "/api/guild/buff/activate"
            guild_id = int(payload.get("guildId", 1))
            res = await boss_api.activate_guild_buff(guild_id, buff_id_str)
        elif buff_id_str.startswith("shodnyak_"):
            endpoint = "/api/shodnyak/buffs/activate"
            res = await boss_api.activate_shodnyak_buff(buff_id_str)
        else:
            res = await boss_api.activate_boss_buff(buff_id_str)

        await _log_action(account_id, "activate_boss_buff", endpoint, 200, True, res)
        if engine:
            parsed = DropParser.parse_other(
                title="Активация усиления",
                subtitle=f"Усиление {buff_id_str} успешно активировано",
                rewards=[],
            )
            await DropParser.save_notification(account_id, parsed, engine)
        return {"success": True, "result": res}
    except Exception as e:
        await _log_action(account_id, "activate_boss_buff", endpoint, 500, False, {"error": str(e)})
        raise HTTPException(status_code=500, detail=str(e))

