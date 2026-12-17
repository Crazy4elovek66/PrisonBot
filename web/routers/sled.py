"""
Per-account веб-API модуля «Санки» (/api/v1/sled/*).
Строго изолирован по account_id через TenantScopedAPIRoute и RuntimeRegistry.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, HTTPException
from sqlalchemy import select

from client.api.sled import (
    SledAPI,
    VALID_SLED_BUILD_PRESETS,
    VALID_SLED_PUSH_POWERS,
    build_current_sled_parts_summary,
    build_sled_presets_summary,
    normalize_sled_build_preset,
    normalize_sled_push_power,
    parse_sled_state,
)
from core.database import get_or_create_config, get_session
from core.models import BotConfig
from web.deps import (
    _flight_cache,
    _get_game_http_client,
    _get_hub,
    _hub_source_tag,
    get_runtime,
)
from workers.sled_worker import SledWorker

logger = logging.getLogger(__name__)
router = APIRouter()


def _get_sled_api(account_id: int) -> SledAPI:
    rt = get_runtime(account_id)
    api = getattr(rt, "sled_api", None)
    if api is not None:
        return api
    hc = _get_game_http_client(account_id)
    if hc is None:
        raise HTTPException(status_code=503, detail="SledAPI not available")
    return SledAPI(hc)


def _get_sled_worker(account_id: int, sled_api: SledAPI) -> SledWorker:
    rt = get_runtime(account_id)
    worker = getattr(rt, "sled_worker", None)
    if worker is not None:
        return worker
    return SledWorker(
        account_id=account_id,
        sled_api=sled_api,
        db_engine=getattr(rt, "db_engine", None),
        state_hub=_get_hub(account_id),
    )


def _is_domain_fresh(dom: Any) -> bool:
    """Проверяет актуальность DomainState по реальным полям (data, dirty, monotonic_ts, stale_after_sec)."""
    if dom is None or not isinstance(getattr(dom, "data", None), dict) or not dom.data:
        return False
    if bool(getattr(dom, "dirty", False)):
        return False
    mono_ts = float(getattr(dom, "monotonic_ts", 0.0) or 0.0)
    if mono_ts <= 0.0:
        return False
    ttl = float(getattr(dom, "stale_after_sec", 60.0) or 60.0)
    return (time.monotonic() - mono_ts) < ttl


def _refresh_cached_breath(cached_parsed: Dict[str, Any]) -> Dict[str, Any]:
    """Пересчитывает текущую дыхалку и таймер до +1 на текущий момент now_ts при чтении из кэша."""
    out = copy.deepcopy(cached_parsed)
    now_ts = int(time.time())
    out["server_now_ts"] = now_ts
    if not out.get("active"):
        return out
    breath = out.get("breath")
    if not isinstance(breath, dict):
        return out

    cur_b = max(0, int(breath.get("current") or 0))
    max_b = max(1, int(breath.get("max") or 200))
    interval_sec = max(1, int(breath.get("regen_interval_sec") or 144))
    next_at = breath.get("next_regen_at_ts")

    if cur_b >= max_b:
        breath["next_regen_in_sec"] = 0
        breath["next_regen_at_ts"] = None
        breath["full_at_ts"] = None
        return out

    if next_at is not None:
        next_at_i = int(next_at)
        if now_ts >= next_at_i:
            extra = ((now_ts - next_at_i) // interval_sec) + 1
            cur_b = min(max_b, cur_b + extra)
            breath["current"] = cur_b
            if cur_b >= max_b:
                breath["next_regen_in_sec"] = 0
                breath["next_regen_at_ts"] = None
                breath["full_at_ts"] = None
            else:
                new_next_at = next_at_i + extra * interval_sec
                breath["next_regen_at_ts"] = new_next_at
                breath["next_regen_in_sec"] = max(1, new_next_at - now_ts)
                breath["full_at_ts"] = new_next_at + (max_b - cur_b - 1) * interval_sec
        else:
            breath["next_regen_in_sec"] = max(1, next_at_i - now_ts)
            breath["full_at_ts"] = next_at_i + (max_b - cur_b - 1) * interval_sec
    return out


_SLED_STATE_LOCKS: Dict[tuple, asyncio.Lock] = {}
_SLED_LAST_FORCE_FETCH_TS: Dict[int, float] = {}
SLED_FORCE_COOLDOWN_SEC: float = 5.0
SLED_NORMAL_CACHE_TTL_SEC: float = 60.0


def _get_sled_state_lock(account_id: int) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    key = (int(account_id), loop_id)
    lock = _SLED_STATE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _SLED_STATE_LOCKS[key] = lock
    return lock


@router.get("/sled/state")
async def get_sled_state(force: bool = False, account_id: int = 1) -> Dict[str, Any]:
    """Возвращает состояние события «Санки» для текущего account_id (из StateHub с локальным пересчетом или из игры с single-flight и cooldown)."""
    from core.event_lifecycle import event_lifecycle_service

    if not event_lifecycle_service.is_event_active("sled"):
        st = event_lifecycle_service.get_event_state("sled")
        return {
            "success": True,
            "account_id": account_id,
            "active": False,
            "ended": True,
            "event_key": "sled",
            "reason": st.get("status_reason") or "ended",
            "message": "Событие «Санки» завершено",
        }

    rt = get_runtime(account_id)
    cfg = await get_or_create_config(account_id, rt.db_engine) if rt.db_engine is not None else None
    hub = _get_hub(account_id)

    def _try_cached_from_hub(max_age: float, allow_dirty: bool) -> Optional[Dict[str, Any]]:
        dom = hub.get_domain_state(account_id, "sled")
        if dom is None or not isinstance(getattr(dom, "data", None), dict) or not dom.data:
            return None
        if not allow_dirty and bool(getattr(dom, "dirty", False)):
            return None
        mono_ts = float(getattr(dom, "monotonic_ts", 0.0) or 0.0)
        if mono_ts <= 0.0:
            return None
        if (time.monotonic() - mono_ts) < max_age:
            return _refresh_cached_breath(dom.data)
        return None

    def _can_use_force_cooldown() -> bool:
        last_f = _SLED_LAST_FORCE_FETCH_TS.get((id(hub), int(account_id)), 0.0)
        return last_f > 0.0 and (time.monotonic() - last_f) < SLED_FORCE_COOLDOWN_SEC

    parsed: Optional[Dict[str, Any]] = None
    if force:
        if _can_use_force_cooldown():
            parsed = _try_cached_from_hub(SLED_FORCE_COOLDOWN_SEC, allow_dirty=True)
    else:
        parsed = _try_cached_from_hub(SLED_NORMAL_CACHE_TTL_SEC, allow_dirty=False)

    if parsed is None:
        async with _get_sled_state_lock(account_id):
            if force:
                if _can_use_force_cooldown():
                    parsed = _try_cached_from_hub(SLED_FORCE_COOLDOWN_SEC, allow_dirty=True)
            else:
                parsed = _try_cached_from_hub(SLED_NORMAL_CACHE_TTL_SEC, allow_dirty=False)
            if parsed is None:
                s_api = _get_sled_api(account_id)
                worker = _get_sled_worker(account_id, s_api)
                raw_state = await s_api.get_state()
                if isinstance(raw_state, dict) and raw_state.get("ended"):
                    return {
                        "success": True,
                        "account_id": account_id,
                        "active": False,
                        "ended": True,
                        "event_key": "sled",
                        "reason": raw_state.get("reason") or "endpoint_404",
                        "message": raw_state.get("message") or "Событие «Санки» завершено",
                    }
                cfg_payload = await worker._ensure_event_config(raw_state)
                parsed = parse_sled_state(
                    raw_state,
                    config_payload=cfg_payload,
                    last_race=getattr(worker, "_last_race_summary", None),
                )
                worker._publish_state(parsed, reason="sled_updated", emit_mutation=False)
                if force:
                    _SLED_LAST_FORCE_FETCH_TS[(id(hub), int(account_id))] = time.monotonic()

    cfg_payload = getattr(rt.sled_worker, "_config_cache", None) if getattr(rt, "sled_worker", None) is not None else None
    if cfg_payload is None:
        try:
            s_api_tmp = _get_sled_api(account_id)
            if hasattr(s_api_tmp, "get_config"):
                from client.api.sled import _SLED_CONFIG_CACHE
                cfg_payload = _SLED_CONFIG_CACHE
        except Exception:
            cfg_payload = None

    current_parts_ids = list((parsed.get("sled") or {}).get("parts") or [])
    build_preset_val = normalize_sled_build_preset(getattr(cfg, "sled_build_preset", "best_efficiency")) if cfg is not None else "best_efficiency"
    return {
        "success": True,
        "account_id": account_id,
        "auto_sled_enabled": bool(getattr(cfg, "auto_sled_enabled", False)) if cfg is not None else False,
        "auto_sled_buy_sled": bool(getattr(cfg, "auto_sled_buy_sled", False)) if cfg is not None else False,
        "sled_auto_build": bool(getattr(cfg, "sled_auto_build", False)) if cfg is not None else False,
        "sled_build_preset": build_preset_val,
        "auto_build": bool(getattr(cfg, "sled_auto_build", False)) if cfg is not None else False,
        "build_preset": build_preset_val,
        "presets": build_sled_presets_summary(cfg_payload, current_part_ids=current_parts_ids),
        "current_build": {
            "parts": build_current_sled_parts_summary(cfg_payload, current_part_ids=current_parts_ids),
            "stats": {
                "speed": int((parsed.get("sled") or {}).get("speed") or 0),
                "reliability": int((parsed.get("sled") or {}).get("reliability") or 0),
                "handling": int((parsed.get("sled") or {}).get("handling") or 0),
                "durability": int((parsed.get("sled") or {}).get("durability") or 0),
                "max_durability": int((parsed.get("sled") or {}).get("max_durability") or 0),
            },
        },
        "sled_push_power": normalize_sled_push_power(getattr(cfg, "sled_push_power", "normal")) if cfg is not None else "normal",
        "sled_tracked_id": getattr(cfg, "sled_tracked_id", None) if cfg is not None else None,
        "sled_tracked_durability": int(getattr(cfg, "sled_tracked_durability", 0) or 0) if cfg is not None else 0,
        **parsed,
    }


@router.post("/sled/race")
async def post_sled_race(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручной запуск 1 заезда в событии «Санки» (требует >= 10 дыхалки, без платных покупок)."""
    from core.event_lifecycle import event_lifecycle_service
    if not event_lifecycle_service.is_event_active("sled"):
        raise HTTPException(status_code=409, detail="Событие «Санки» завершено")
    rt = get_runtime(account_id)
    cfg = await get_or_create_config(account_id, rt.db_engine) if rt.db_engine is not None else None
    s_api = _get_sled_api(account_id)
    worker = _get_sled_worker(account_id, s_api)

    raw_power = payload.get("push_power") if isinstance(payload, dict) else None
    if raw_power is not None:
        raw_norm = str(raw_power).strip().lower()
        if raw_norm not in VALID_SLED_PUSH_POWERS:
            raise HTTPException(status_code=422, detail="sled_push_power must be 'weak', 'normal', or 'strong'")
        push_power = raw_norm
    else:
        push_power = normalize_sled_push_power(getattr(cfg, "sled_push_power", "normal")) if cfg is not None else "normal"

    async with worker._lock:
        raw_state = await s_api.get_state()
        cfg_payload = await worker._ensure_event_config(raw_state)
        parsed_before = parse_sled_state(raw_state, config_payload=cfg_payload)
        if not parsed_before["active"]:
            raise HTTPException(status_code=400, detail="Событие «Санки» сейчас неактивно")

        cost = max(1, int(parsed_before["breath"]["cost_per_race"] or 10))
        if parsed_before.get("active_race") is None and parsed_before["breath"]["current"] < cost:
            raise HTTPException(
                status_code=400,
                detail=f"Недостаточно дыхалки: нужно {cost}, сейчас {parsed_before['breath']['current']}",
            )

        _, parsed_after, summary = await worker.execute_single_race(raw_state, push_power=push_power, config=cfg)

    return {
        "success": True,
        "account_id": account_id,
        "push_power": push_power,
        "race_result": summary,
        "auto_sled_enabled": bool(getattr(cfg, "auto_sled_enabled", False)) if cfg is not None else False,
        "auto_sled_buy_sled": bool(getattr(cfg, "auto_sled_buy_sled", False)) if cfg is not None else False,
        "sled_push_power": normalize_sled_push_power(getattr(cfg, "sled_push_power", "normal")) if cfg is not None else "normal",
        "sled_tracked_id": getattr(cfg, "sled_tracked_id", None) if cfg is not None else None,
        "sled_tracked_durability": int(getattr(cfg, "sled_tracked_durability", 0) or 0) if cfg is not None else 0,
        **parsed_after,
    }


@router.patch("/sled/config")
async def patch_sled_config(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Обновляет настройки события «Санки» (auto_sled_enabled, sled_push_power) для текущего account_id."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    rt = get_runtime(account_id)
    engine = rt.db_engine
    if engine is None:
        raise HTTPException(status_code=503, detail="Database not available")

    updates: Dict[str, Any] = {}
    if "auto_sled_enabled" in payload:
        updates["auto_sled_enabled"] = bool(payload["auto_sled_enabled"])
    if "auto_sled_buy_sled" in payload:
        updates["auto_sled_buy_sled"] = bool(payload["auto_sled_buy_sled"])
    if "sled_auto_build" in payload:
        updates["sled_auto_build"] = bool(payload["sled_auto_build"])

    if "sled_build_preset" in payload:
        raw_preset = str(payload["sled_build_preset"] or "").strip().lower()
        if raw_preset not in VALID_SLED_BUILD_PRESETS:
            raise HTTPException(
                status_code=422,
                detail=f"sled_build_preset must be one of {VALID_SLED_BUILD_PRESETS}",
            )
        updates["sled_build_preset"] = raw_preset

    if "sled_push_power" in payload:
        raw_power = str(payload["sled_push_power"] or "").strip().lower()
        if raw_power not in VALID_SLED_PUSH_POWERS:
            raise HTTPException(
                status_code=422,
                detail="sled_push_power must be 'weak', 'normal', or 'strong'",
            )
        updates["sled_push_power"] = raw_power

    if not updates:
        raise HTTPException(status_code=400, detail="No valid fields to update")

    async with get_session(engine) as session:
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == account_id))).scalar_one_or_none()
        if cfg is None:
            cfg = BotConfig(account_id=account_id)
            session.add(cfg)
        for k, v in updates.items():
            setattr(cfg, k, v)
        cfg.updated_at = datetime.utcnow()
        await session.commit()
        await session.refresh(cfg)
        res_enabled = bool(getattr(cfg, "auto_sled_enabled", False))
        res_buy_sled = bool(getattr(cfg, "auto_sled_buy_sled", False))
        res_auto_build = bool(getattr(cfg, "sled_auto_build", False))
        res_build_preset = normalize_sled_build_preset(getattr(cfg, "sled_build_preset", "best_efficiency"))
        res_power = normalize_sled_push_power(getattr(cfg, "sled_push_power", "normal"))
        is_paused = bool(getattr(cfg, "is_paused", False))

    _flight_cache.invalidate("state", "config", account_id=account_id)
    hub = _get_hub(account_id)
    hub.invalidate_slice(account_id, "config")
    hub.emit_change(
        account_id,
        ["config"],
        patch={
            "config": {
                "auto_sled_enabled": res_enabled,
                "auto_sled_buy_sled": res_buy_sled,
                "sled_auto_build": res_auto_build,
                "sled_build_preset": res_build_preset,
                "sled_push_power": res_power,
            }
        },
        reason="sled_config_update",
    )

    if (updates.get("auto_sled_enabled") is True or updates.get("auto_sled_buy_sled") is True) and not is_paused and res_enabled:
        ctrl = getattr(rt, "scheduler_controller", None)
        if ctrl is not None and hasattr(ctrl, "schedule_wakeup"):
            ctrl.schedule_wakeup("sled", datetime.utcnow())
        elif getattr(rt, "sled_worker", None) is not None:
            asyncio.create_task(rt.sled_worker.run_cycle())

    return {
        "success": True,
        "account_id": account_id,
        "auto_sled_enabled": res_enabled,
        "auto_sled_buy_sled": res_buy_sled,
        "sled_auto_build": res_auto_build,
        "sled_build_preset": res_build_preset,
        "sled_push_power": res_power,
    }


_SLED_APPLY_PRESET_TS: Dict[int, float] = {}


@router.post("/sled/apply-preset")
async def post_sled_apply_preset(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручное применение выбранного пресета сборки саней (per-account lock + 5s cooldown)."""
    from core.event_lifecycle import event_lifecycle_service

    if not event_lifecycle_service.is_event_active("sled"):
        raise HTTPException(status_code=409, detail="Событие «Санки» завершено.")

    now_m = time.monotonic()
    last_ts = _SLED_APPLY_PRESET_TS.get(int(account_id), 0.0)
    if last_ts > 0.0 and (now_m - last_ts) < 5.0:
        raise HTTPException(status_code=429, detail="Подождите несколько секунд перед повторной сборкой.")

    rt = get_runtime(account_id)
    cfg = await get_or_create_config(account_id, rt.db_engine) if rt.db_engine is not None else None
    raw_preset = payload.get("preset") if isinstance(payload, dict) else None
    if raw_preset is not None:
        norm_p = str(raw_preset).strip().lower()
        if norm_p not in VALID_SLED_BUILD_PRESETS:
            raise HTTPException(status_code=422, detail=f"preset must be one of {VALID_SLED_BUILD_PRESETS}")
        preset_key = norm_p
    else:
        preset_key = normalize_sled_build_preset(getattr(cfg, "sled_build_preset", "best_efficiency")) if cfg is not None else "best_efficiency"

    s_api = _get_sled_api(account_id)
    worker = _get_sled_worker(account_id, s_api)
    _SLED_APPLY_PRESET_TS[int(account_id)] = now_m

    async with worker._lock:
        raw_state = await s_api.get_state()
        cfg_payload = await worker._ensure_event_config(raw_state)
        parsed_before = parse_sled_state(raw_state, config_payload=cfg_payload)
        if not parsed_before["active"]:
            raise HTTPException(status_code=400, detail="Событие «Санки» сейчас неактивно")
        if (parsed_before.get("sled") or {}).get("on_plank"):
            raise HTTPException(status_code=400, detail="Сначала купите санки, затем устанавливайте детали")
        _, parsed_after, apply_res = await worker.apply_build_preset(
            raw_state,
            parsed_before,
            cfg,
            force_preset_key=preset_key,
            force_enable=True,
        )

    current_parts_ids = list((parsed_after.get("sled") or {}).get("parts") or [])
    return {
        "success": True,
        "account_id": account_id,
        "preset": preset_key,
        "apply_result": apply_res,
        "presets": build_sled_presets_summary(cfg_payload, current_part_ids=current_parts_ids),
        **parsed_after,
    }
