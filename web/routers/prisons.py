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

logger = logging.getLogger(__name__)
router = APIRouter()

@router.get("/live/prisons")
async def get_live_prisons(account_id: int = 1, force: bool = Query(False), force_catalog: bool = Query(False)) -> Dict[str, Any]:
    """Получение каталога тюрем, состояния выбранной тюрьмы, чекпоинтов и мастеров."""
    prison_api = get_runtime(account_id).prison_api
    if not prison_api:
        raise HTTPException(status_code=503, detail="PrisonAPI not available")

    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "prisons", max_age_seconds=120.0, source_tag=tag)
        if warm is not None:
            return warm.data

    engine = get_runtime(account_id).db_engine
    cfg = await get_or_create_config(account_id, engine) if engine else None
    is_day = not getattr(cfg, "prison_prefer_night", False)

    async def _safe_prisons():
        return await prison_api.get_all_prisons()

    async def _safe_masters():
        try:
            return await prison_api.get_masters()
        except Exception:
            return {}

    async def _safe_state(tid: int):
        try:
            res = await prison_api.get_prison_state(tid)
            if isinstance(res, dict) and isinstance(res.get("data"), dict):
                return res["data"]
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    async def _safe_checkpoints(tid: int):
        try:
            cp = await prison_api.get_checkpoints(tid, is_day)
            if isinstance(cp, dict):
                data_cp = cp.get("data")
                if isinstance(data_cp, list):
                    return data_cp
                fallback_cp = cp.get("checkpoints")
                if isinstance(fallback_cp, list):
                    return fallback_cp
                return []
            return cp if isinstance(cp, list) else []
        except Exception:
            return []

    async def _fetch_prisons_payload():
        prisons_res, masters_res = await asyncio.gather(_safe_prisons(), _safe_masters())
        raw_prisons = prisons_res.get("prisons", []) if isinstance(prisons_res, dict) else prisons_res
        masters = masters_res.get("masters", []) if isinstance(masters_res, dict) else masters_res

        if not isinstance(raw_prisons, list):
            raw_prisons = []

        target_id = getattr(cfg, "prison_target_id", None)
        if not target_id and raw_prisons:
            unlocked = [p.get("id") for p in raw_prisons if isinstance(p, dict) and p.get("isUnlocked", True)]
            target_id = max(unlocked) if unlocked else raw_prisons[0].get("id", 1)
        target_id = target_id or 1

        # Fetch states for all unlocked prisons (for accurate dayRuns / nightRuns on every card)
        unlocked_ids = [
            int(p["id"]) for p in raw_prisons
            if isinstance(p, dict) and p.get("id") is not None and p.get("isUnlocked", True)
        ]
        if target_id not in unlocked_ids:
            unlocked_ids.append(int(target_id))

        from client.api.prison import (
            compute_prison_shift_energy,
            get_cached_prison_checkpoints,
            set_cached_prison_checkpoints,
            get_cached_master_enter,
            set_cached_master_enter,
            get_master_energy_details,
            merge_prisons_energy_preserve,
        )

        sem = asyncio.Semaphore(2)

        async def _safe_checkpoints_for(tid: int, day_flag: bool):
            cached = get_cached_prison_checkpoints(tid, day_flag, max_age=0.0 if (force or force_catalog) else 43200.0)
            if cached is not None:
                return cached
            try:
                async with sem:
                    cp = await prison_api.get_checkpoints(tid, day_flag)
                    await asyncio.sleep(0.05)
                res_list = []
                if isinstance(cp, dict):
                    data_cp = cp.get("data")
                    if isinstance(data_cp, list):
                        res_list = data_cp
                    else:
                        fallback_cp = cp.get("checkpoints")
                        if isinstance(fallback_cp, list):
                            res_list = fallback_cp
                elif isinstance(cp, list):
                    res_list = cp
                if res_list:
                    set_cached_prison_checkpoints(tid, day_flag, res_list)
                    return res_list
            except Exception:
                pass
            return get_cached_prison_checkpoints(tid, day_flag, max_age=86400.0) or []

        async def _fetch_pstate_and_cps(pid: int):
            async with sem:
                st = await _safe_state(pid)
            cp_d, cp_n = await asyncio.gather(
                _safe_checkpoints_for(pid, True),
                _safe_checkpoints_for(pid, False),
            )
            return pid, st, cp_d, cp_n

        bundle_results = await asyncio.gather(*(_fetch_pstate_and_cps(pid) for pid in unlocked_ids))
        states_by_id = {pid: st for pid, st, _, _ in bundle_results}
        cps_day_by_id = {pid: cp_d for pid, _, cp_d, _ in bundle_results}
        cps_night_by_id = {pid: cp_n for pid, _, _, cp_n in bundle_results}
        state_data = states_by_id.get(int(target_id), {})
        checkpoints = cps_day_by_id.get(int(target_id), []) if is_day else cps_night_by_id.get(int(target_id), [])
        if not checkpoints:
            checkpoints = await _safe_checkpoints(target_id)

        enriched_prisons = []
        for idx, p in enumerate(raw_prisons):
            if not isinstance(p, dict):
                continue
            p_copy = dict(p)
            pid = p_copy.get("id")
            st = states_by_id.get(int(pid)) if pid is not None else None
            if isinstance(st, dict):
                p_copy["dayRuns"] = int(st.get("dayRuns", p_copy.get("dayRuns", 0)) or 0)
                p_copy["nightRuns"] = int(st.get("nightRuns", p_copy.get("nightRuns", 0)) or 0)
                d_full, d_rem = compute_prison_shift_energy(
                    cps_day_by_id.get(int(pid), []),
                    completed_cps=int(st.get("dayCurrentCheckpoint") or 0),
                    current_clicks=int(st.get("dayClicksInCheckpoint") or 0),
                )
                n_full, n_rem = compute_prison_shift_energy(
                    cps_night_by_id.get(int(pid), []),
                    completed_cps=int(st.get("nightCurrentCheckpoint") or 0),
                    current_clicks=int(st.get("nightClicksInCheckpoint") or 0),
                )
                p_copy["day_full_energy"] = d_full
                p_copy["day_remaining_energy"] = d_rem
                p_copy["night_full_energy"] = n_full
                p_copy["night_remaining_energy"] = n_rem
            else:
                p_copy.setdefault("dayRuns", 0)
                p_copy.setdefault("nightRuns", 0)
                p_copy["day_full_energy"] = 0
                p_copy["day_remaining_energy"] = 0
                p_copy["night_full_energy"] = 0
                p_copy["night_remaining_energy"] = 0

            if not p_copy.get("isUnlocked", True):
                req_text = p_copy.get("unlockRequirement") or p_copy.get("unlock_requirement")
                if not req_text and idx > 0 and isinstance(raw_prisons[idx - 1], dict):
                    prev_p = raw_prisons[idx - 1]
                    prev_name = prev_p.get("name") or f"Тюрьме #{prev_p.get('id')}"
                    req_text = f"Пройдите ходку в «{prev_name}»"
                if not req_text:
                    req_text = "Пройдите предыдущую тюрьму"
                p_copy["unlockRequirement"] = req_text
                p_copy["unlock_requirement"] = req_text
            enriched_prisons.append(p_copy)

        active_master_id = int(getattr(cfg, "master_target_id", 0) or 0) if cfg else 0
        if isinstance(masters, list) and masters:
            async def _enrich_master(m: Any) -> None:
                if not isinstance(m, dict):
                    return
                mid = m.get("id")
                if mid is not None and not (m.get("checkpoints") or m.get("steps")):
                    mid_int = int(mid)
                    is_active_master = (active_master_id > 0 and mid_int == active_master_id)
                    m_max_age = (0.0 if (force and is_active_master) or force_catalog else (120.0 if is_active_master else 43200.0))
                    m_enter = get_cached_master_enter(account_id, mid_int, max_age=m_max_age)
                    # Для уже известного заблокированного мастера не спамим сервер чаще чем раз в 12 часов
                    if m_enter is None:
                        locked_cached = get_cached_master_enter(account_id, mid_int, max_age=43200.0)
                        if locked_cached and locked_cached.get("locked"):
                            m_enter = locked_cached
                    if m_enter is None:
                        try:
                            async with sem:
                                m_enter = await prison_api.enter_master(mid_int)
                                await asyncio.sleep(0.05)
                            if isinstance(m_enter, dict) and (m_enter.get("checkpoints") or m_enter.get("locked")):
                                set_cached_master_enter(account_id, mid_int, m_enter)
                        except Exception:
                            m_enter = get_cached_master_enter(account_id, mid_int, max_age=86400.0)
                    if isinstance(m_enter, dict):
                        if m_enter.get("locked"):
                            m["locked"] = True
                            if m_enter.get("requiredMasterId") is not None:
                                m["requiredMasterId"] = m_enter.get("requiredMasterId")
                            if m_enter.get("error"):
                                m["unlock_requirement"] = str(m_enter["error"])
                        else:
                            m["locked"] = False
                        if isinstance(m_enter.get("checkpoints"), list):
                            m["checkpoints"] = m_enter["checkpoints"]
                        if isinstance(m_enter.get("data"), dict) and isinstance(m_enter["data"].get("progress"), dict):
                            m["progress"] = m_enter["data"]["progress"]
                            if m_enter["data"]["progress"].get("level") is not None:
                                m["level"] = m_enter["data"]["progress"].get("level")
                details = get_master_energy_details(m)
                m.update(details)

            await asyncio.gather(*(_enrich_master(m) for m in masters))

        completed_cps = int(
            (state_data.get("dayCurrentCheckpoint") if is_day else state_data.get("nightCurrentCheckpoint"))
            or 0
        ) if isinstance(state_data, dict) else 0
        current_clicks = int(
            (state_data.get("dayClicksInCheckpoint") if is_day else state_data.get("nightClicksInCheckpoint"))
            or 0
        ) if isinstance(state_data, dict) else 0
        total_cps = len(checkpoints) if isinstance(checkpoints, list) else 0
        active_cp = None
        if total_cps > 0:
            active_idx = min(max(completed_cps, 0), total_cps - 1)
            active_cp = checkpoints[active_idx] if isinstance(checkpoints[active_idx], dict) else {}
        req_clicks = int((active_cp or {}).get("clicksRequired") or 1)
        energy_cost = int((active_cp or {}).get("energyCost") or 5)
        total_progress = 0.0
        if total_cps > 0:
            if completed_cps >= total_cps:
                total_progress = 100.0
            else:
                total_progress = min(
                    100.0,
                    max(0.0, ((completed_cps + (current_clicks / max(req_clicks, 1))) / max(total_cps, 1)) * 100.0),
                )

        from client.http_client import get_game_now_ts
        payload_out = {
            "success": True,
            "server_now_ts": round(get_game_now_ts(), 3),
            "prisons": enriched_prisons,
            "targetId": target_id,
            "targetMasterId": int(getattr(cfg, "master_target_id", 1) or 1),
            "isDay": is_day,
            "state": state_data,
            "checkpoints": checkpoints,
            "masters": masters,
            "progressInfo": {
                "completedCheckpoints": completed_cps,
                "currentStageNumber": min(total_cps, completed_cps + 1) if total_cps > 0 else 0,
                "totalCheckpoints": total_cps,
                "currentClicks": current_clicks,
                "requiredClicks": req_clicks,
                "energyCost": energy_cost,
                "progressPercent": round(total_progress, 1),
            },
        }
        prev_slice = hub.get_slice(account_id, "prisons", max_age_seconds=86400.0, source_tag=tag)
        if prev_slice is not None and isinstance(prev_slice.data, dict):
            payload_out = merge_prisons_energy_preserve(prev_slice.data, payload_out)
        return payload_out

    target_cfg = getattr(cfg, "prison_target_id", None)
    payload = await _flight_cache.get_or_set(f"prisons:{account_id}:{target_cfg}:{is_day}", 5.0, _fetch_prisons_payload)
    _, saved_entry = hub.update_slice(account_id, "prisons", payload, source_tag=tag)
    return saved_entry.data


class PrisonDrainRequest(BaseModel):
    prisonId: Optional[int] = None
    isDay: Optional[bool] = None
    mode: Optional[str] = None
    collectPodogrev: bool = False


@router.post("/prisons/drain")
async def drain_prison_energy_endpoint(
    payload: PrisonDrainRequest = Body(default_factory=PrisonDrainRequest),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Непрерывный слив всей доступной энергии игрока в выбранной тюрьме."""
    prison_worker = get_runtime(account_id).prison_worker
    prison_api = get_runtime(account_id).prison_api
    if not prison_worker and not prison_api:
        raise HTTPException(status_code=503, detail="PrisonAPI / PrisonWorker not available")

    hub = _get_hub(account_id)
    if prison_worker is None:
        from workers.prison_worker import PrisonWorker
        prison_worker = PrisonWorker(
            account_id=account_id,
            prison_api=prison_api,
            player_api=get_runtime(account_id).player_api,
            db_engine=get_runtime(account_id).db_engine,
            state_hub=hub,
            enable_jitter=False,
        )
    elif prison_worker.state_hub is None:
        prison_worker.state_hub = hub

    resolved_mode = payload.mode
    if resolved_mode is None and payload.isDay is not None:
        resolved_mode = "day" if payload.isDay else "night"

    result = await prison_worker.drain_all_energy(
        prison_id=payload.prisonId,
        mode=resolved_mode,
        collect_podogrev=payload.collectPodogrev,
        source="manual",
    )
    if result.get("status") == "error":
        raise HTTPException(status_code=502, detail=result.get("error", "Drain error"))

    _flight_cache.invalidate(account_id=account_id)
    _schedule_hub_refresh(account_id, "prisons")
    if get_runtime(account_id).player_api is not None:
        _schedule_hub_refresh(account_id, "profile")

    return {"success": True, **result}



@router.post("/actions/prison/work")
async def action_prison_work(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Выполнение серии ручных ходок в тюрьме с агрегацией наград и фиксацией в Notifications."""
    prison_id = payload.get("prisonId")
    if not prison_id:
        raise HTTPException(status_code=400, detail="prisonId обязателен")

    is_day = bool(payload.get("isDay", True))
    if payload.get("drainAll"):
        drain_req = PrisonDrainRequest(prisonId=int(prison_id), isDay=is_day, collectPodogrev=bool(payload.get("collectPodogrev", False)))
        return await drain_prison_energy_endpoint(payload=drain_req, account_id=account_id)

    raw_count = int(payload.get("count", 1))
    count = max(1, min(15, raw_count))

    prison_api = get_runtime(account_id).prison_api
    if not prison_api:
        raise HTTPException(status_code=503, detail="PrisonAPI not available")

    completed = 0
    last_res = {}
    rewards_map: Dict[str, int] = {}
    drops_list: List[Dict[str, Any]] = []
    errors: List[str] = []

    for i in range(count):
        try:
            work_res = await prison_api.do_prison_work(int(prison_id), is_day)
            completed += 1
            last_res = work_res

            for k, v in work_res.items():
                if isinstance(v, (int, float)) and v > 0:
                    norm_k = DropParser._normalize_currency(k)
                    if norm_k:
                        rewards_map[norm_k] = rewards_map.get(norm_k, 0) + int(v)

            if work_res.get("stash"):
                drops_list.append({"kind": "stash", "title": "Нычка", "subtitle": "Работа в тюрьме"})
            if work_res.get("collectionDrop"):
                c_drop = work_res["collectionDrop"]
                drops_list.append({
                    "kind": "item",
                    "title": c_drop.get("title") or "Предмет коллекции",
                    "subtitle": "Коллекция",
                })
            if work_res.get("weaponDrop"):
                w_drop = work_res["weaponDrop"]
                drops_list.append({
                    "kind": "weapon",
                    "title": w_drop.get("title") or "Оружие",
                    "subtitle": "Оружие",
                })

            if i < count - 1:
                await asyncio.sleep(random.uniform(0.4, 0.8))
        except Exception as e:
            logger.warning("Ошибка при выполнении ручной ходки %d: %s", i + 1, e)
            errors.append(str(e))
            break

    if completed == 0 and errors:
        await _log_action(account_id, "manual_prison_work", f"/api/player/prison/{prison_id}/work", 500, False, {
            "error": errors[0]
        })
        raise HTTPException(status_code=500, detail=errors[0])

    rewards_list = [
        {
            "currency": k,
            "label": CURRENCY_LABELS.get(k, k),
            "amount": v,
        }
        for k, v in rewards_map.items()
    ]

    prison_name = payload.get("prisonName")
    stage_num = payload.get("stageNum")
    if not prison_name:
        try:
            p_res = await prison_api.get_all_prisons()
            plist = p_res.get("prisons", []) if isinstance(p_res, dict) else p_res
            for p_item in (plist or []):
                if isinstance(p_item, dict) and str(p_item.get("id")) == str(prison_id):
                    prison_name = p_item.get("name")
                    break
        except Exception:
            pass
    if stage_num is None:
        try:
            st = await prison_api.get_prison_state(int(prison_id))
            st_in = st.get("data", st) if isinstance(st, dict) else {}
            cp_v = int((st_in.get("dayCurrentCheckpoint" if is_day else "nightCurrentCheckpoint")) or 0)
            stage_num = cp_v + 1 if cp_v >= 0 else None
        except Exception:
            pass

    p_title_name = prison_name or f"Тюрьма #{prison_id}"
    if completed > 0:
        _get_hub(account_id).notify_mutation(account_id, "prison_completed", reason="manual_prison_work")
    shift_word = "День" if is_day else "Ночь"
    parsed = {
        "category": "prisons",
        "title": f"{p_title_name}: {shift_word} {stage_num}" if stage_num else f"{p_title_name}: {shift_word}",
        "subtitle": f"Кликов: {completed}",
        "rewards": rewards_list,
        "drops": drops_list,
        "meta_json": {
            "type": "prison_action",
            "prison_id": int(prison_id),
            "prison_name": p_title_name,
            "is_day": is_day,
            "stage": stage_num,
            "clicks": completed,
        },
    }

    engine = get_runtime(account_id).db_engine
    if engine and completed > 0:
        await DropParser.save_notification(account_id, parsed, engine)

    await _log_action(account_id, "manual_prison_work", f"/api/player/prison/{prison_id}/work", 200, True, {
        "prisonId": prison_id, "isDay": is_day, "completed": completed, "rewards": rewards_list, "drops": drops_list
    })

    if isinstance(last_res, dict) and last_res.get("energy") is not None:
        _get_hub(account_id).patch_profile_resources(account_id, energy=last_res.get("energy"), lastEnergyRestoreTime=last_res.get("lastEnergyRestoreTime"))
    _flight_cache.invalidate(account_id=account_id)
    _schedule_hub_refresh(account_id, "prisons", "profile")

    return {
        "success": True,
        "completed": completed,
        "requested": count,
        "parsed": parsed,
        "lastResponse": last_res,
    }


_MASTER_WORK_429_UNTIL: Dict[tuple, float] = {}


@router.post("/actions/master/work")
async def action_master_work(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручная тренировка у мастера (с защитой от шторма HTTP 429)."""
    master_id = payload.get("masterId")
    if not master_id:
        raise HTTPException(status_code=400, detail="masterId обязателен")

    mid = int(master_id)
    cd_key = (int(account_id), mid)
    now_m = time.monotonic()
    until_m = float(_MASTER_WORK_429_UNTIL.get(cd_key, 0.0) or 0.0)
    if until_m > now_m:
        rem = max(1, int(until_m - now_m))
        raise HTTPException(status_code=429, detail=f"Слишком частые запросы к мастеру, повторите через {rem}с")

    prison_api = get_runtime(account_id).prison_api
    if not prison_api:
        raise HTTPException(status_code=503, detail="PrisonAPI not available")

    try:
        res = await prison_api.do_master_work(mid)
        _MASTER_WORK_429_UNTIL.pop(cd_key, None)
        await _log_action(account_id, "manual_master_work", f"/api/player/masters/{mid}/work", 200, True, {
            "masterId": mid, "result": res
        })
        from client.api.prison import invalidate_master_enter_cache
        invalidate_master_enter_cache(account_id, mid)
        if isinstance(res, dict) and res.get("energy") is not None:
            _get_hub(account_id).patch_profile_resources(
                account_id,
                energy=res.get("energy"),
                lastEnergyRestoreTime=res.get("lastEnergyRestoreTime"),
            )
        _flight_cache.invalidate("prisons", account_id=account_id)
        _schedule_hub_refresh(account_id, "prisons", "profile")
        return {"success": True, "result": res}
    except httpx.HTTPStatusError as he:
        sc = int(getattr(getattr(he, "response", None), "status_code", 400) or 400)
        if sc == 429:
            retry_after = 5.0
            try:
                ra = he.response.headers.get("Retry-After") if he.response is not None else None
                if ra:
                    retry_after = max(2.0, min(30.0, float(str(ra).strip())))
            except Exception:
                pass
            _MASTER_WORK_429_UNTIL[cd_key] = time.monotonic() + retry_after
            await _log_action(account_id, "manual_master_work", f"/api/player/masters/{mid}/work", 429, False, {
                "masterId": mid, "error": "rate_limited", "retry_after": retry_after
            })
            raise HTTPException(status_code=429, detail=f"Сервер ограничил частоту тренировок, подождите {int(retry_after)}с")
        if 400 <= sc < 500:
            await _log_action(account_id, "manual_master_work", f"/api/player/masters/{mid}/work", sc, True, {
                "masterId": mid, "skipped": True, "reason": str(he)
            })
            raise HTTPException(status_code=sc, detail=str(he))
        await _log_action(account_id, "manual_master_work", f"/api/player/masters/{mid}/work", 500, False, {
            "masterId": mid, "error": str(he)
        })
        raise HTTPException(status_code=500, detail=str(he))
    except Exception as e:
        await _log_action(account_id, "manual_master_work", f"/api/player/masters/{master_id}/work", 500, False, {
            "masterId": master_id, "error": str(e)
        })
        raise HTTPException(status_code=500, detail=str(e))


class MasterDrainRequest(BaseModel):
    masterId: Optional[int] = None


@router.post("/actions/master/drain")
async def action_master_drain(
    payload: MasterDrainRequest = Body(default_factory=MasterDrainRequest),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Непрерывный слив всей доступной энергии игрока на тренировки у выбранного мастера."""
    prison_worker = get_runtime(account_id).prison_worker
    prison_api = get_runtime(account_id).prison_api
    if not prison_worker and not prison_api:
        raise HTTPException(status_code=503, detail="PrisonAPI / PrisonWorker not available")

    hub = _get_hub(account_id)
    if prison_worker is None:
        from workers.prison_worker import PrisonWorker
        prison_worker = PrisonWorker(
            account_id=account_id,
            prison_api=prison_api,
            player_api=get_runtime(account_id).player_api,
            db_engine=get_runtime(account_id).db_engine,
            state_hub=hub,
            enable_jitter=False,
        )
    elif prison_worker.state_hub is None:
        prison_worker.state_hub = hub

    result = await prison_worker.drain_master_energy(master_id=payload.masterId, source="manual")
    if isinstance(result, dict) and result.get("energy") is not None:
        hub.patch_profile_resources(account_id, energy=result.get("energy"))
    _flight_cache.invalidate("prisons", account_id=account_id)
    _schedule_hub_refresh(account_id, "prisons", "profile")
    return {"success": True, **result}

