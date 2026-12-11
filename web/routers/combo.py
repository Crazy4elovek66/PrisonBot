"""Роутер модуля Комбо: суточная таблица комбо, принудительное обновление и безопасное выполнение."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Query

from client.api.boss import _load_bosses_catalog
from client.api.combo import (
    COMBO_STEP_LABELS_RU,
    VALID_COMBO_MODES,
    calculate_combo_cost_rubles,
    execute_combo_sequence,
    sync_daily_combos_from_game,
)
from core.database import get_engine
from core.db.combo_repo import current_msk_date, get_daily_combos, seconds_until_msk_midnight
from core.runtime_registry import get_lifecycle_manager
from telegram.combo_chat_scanner import get_last_scan_status
from web.deps import TenantScopedAPIRoute, _flight_cache, _schedule_hub_refresh, get_runtime, invalidate_subcaches

logger = logging.getLogger(__name__)
router = APIRouter(route_class=TenantScopedAPIRoute)
_LAST_MANUAL_CHAT_SCAN_MONO: float = 0.0
_CHAT_SCAN_COOLDOWN_SEC: float = 60.0


def _enrich_combo_items(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    catalog = _load_bosses_catalog()
    by_id = {int(b.get("id") or 0): b for b in catalog if b.get("id") is not None}
    out: List[Dict[str, Any]] = []
    for r in rows:
        bid = int(r.get("boss_id") or 0)
        b_meta = by_id.get(bid, {})
        seq = r.get("sequence") or []
        steps_labeled = [
            {
                "step": st,
                "label": COMBO_STEP_LABELS_RU.get(st, st),
            }
            for st in seq
        ]
        rewards = r.get("rewards") or ((b_meta.get("combos") or {}).get(r.get("combo_mode")) or {})
        out.append(
            {
                **r,
                "boss_name": r.get("boss_name") or b_meta.get("name") or f"Босс #{bid}",
                "category_id": b_meta.get("categoryId"),
                "category_name": b_meta.get("categoryName") or "",
                "rewards": rewards,
                "steps_labeled": steps_labeled,
            }
        )
    return out


@router.get("/combo/daily")
async def get_combo_daily(
    account_id: int = 1,
    combo_mode: Optional[str] = Query(None),
    boss_id: Optional[int] = Query(None),
    only_solved: bool = Query(False),
) -> Dict[str, Any]:
    """Возвращает общую суточную таблицу комбо строго за текущую дату по МСК."""
    engine = get_engine()
    today_msk = current_msk_date()
    rows = await get_daily_combos(engine, day_msk=today_msk, boss_id=boss_id, combo_mode=combo_mode)
    if not rows and boss_id is None and not combo_mode:
        await sync_daily_combos_from_game(engine, lifecycle_manager=get_lifecycle_manager())
        rows = await get_daily_combos(engine, day_msk=today_msk)

    items = _enrich_combo_items(rows)
    if only_solved:
        items = [it for it in items if it.get("is_solved")]

    return {
        "success": True,
        "day_msk": today_msk,
        "seconds_until_reset": seconds_until_msk_midnight(),
        "tariffs": {
            "poison": 18,
            "gunshot": 5,
            "knife": 4,
            "melee_reset": 3,
        },
        "total_count": len(items),
        "solved_count": sum(1 for it in items if it.get("is_solved")),
        "chat_scan_status": get_last_scan_status(),
        "items": items,
    }


@router.post("/combo/refresh")
async def post_combo_refresh(account_id: int = 1) -> Dict[str, Any]:
    """Очищает устаревшие сутки и обновляет суточную базу комбо из игры и чата (кулдаун чата 60с)."""
    global _LAST_MANUAL_CHAT_SCAN_MONO
    engine = get_engine()
    res = await sync_daily_combos_from_game(engine, lifecycle_manager=get_lifecycle_manager())

    chat_res: Dict[str, Any] = {"skipped": True, "chat_status": "cooldown_60s", "reason": "cooldown_60s"}
    now_m = time.monotonic()
    if (now_m - _LAST_MANUAL_CHAT_SCAN_MONO) >= _CHAT_SCAN_COOLDOWN_SEC:
        _LAST_MANUAL_CHAT_SCAN_MONO = now_m
        try:
            from telegram.combo_chat_scanner import scan_combo_chat_today
            chat_res = await scan_combo_chat_today(engine, force=True)
        except Exception as exc:
            chat_res = {"success": False, "skipped": True, "chat_status": "error", "reason": str(exc)}

    today_msk = current_msk_date()
    rows = await get_daily_combos(engine, day_msk=today_msk)
    items = _enrich_combo_items(rows)
    return {
        "success": bool(res.get("success", True)),
        "day_msk": today_msk,
        "seconds_until_reset": seconds_until_msk_midnight(),
        "sync": res,
        "chat_scan": chat_res,
        "total_count": len(items),
        "solved_count": sum(1 for it in items if it.get("is_solved")),
        "items": items,
    }


@router.post("/combo/execute")
async def post_combo_execute(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Выполняет известную серию комбо в активном бою текущего аккаунта с защитой allow_paid_resets."""
    raw_boss_id = payload.get("boss_id") if payload.get("boss_id") is not None else payload.get("bossId")
    if raw_boss_id is None:
        raise HTTPException(status_code=400, detail="boss_id обязателен")
    boss_id = int(raw_boss_id)
    combo_mode = str(payload.get("combo_mode") or payload.get("comboMode") or "").strip().lower() or None
    if combo_mode and combo_mode not in VALID_COMBO_MODES:
        raise HTTPException(status_code=400, detail=f"Недопустимый режим комбо '{combo_mode}'")
    allow_paid_resets = bool(payload.get("allow_paid_resets", False))

    sequence = payload.get("sequence")
    if not isinstance(sequence, list) or not sequence:
        engine = get_engine()
        rows = await get_daily_combos(
            engine,
            day_msk=current_msk_date(),
            boss_id=boss_id,
            combo_mode=combo_mode,
        )
        matched = next((r for r in rows if r.get("is_solved") and r.get("sequence")), None)
        if not matched:
            raise HTTPException(status_code=400, detail="Комбинация на сегодня еще не разгадана или не найдена")
        sequence = matched["sequence"]
        if not combo_mode:
            combo_mode = matched.get("combo_mode")

    boss_api = get_runtime(account_id).boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    try:
        res = await execute_combo_sequence(
            boss_api,
            sequence,
            boss_id=boss_id,
            combo_mode=combo_mode,
            allow_paid_resets=allow_paid_resets,
        )
        if res.get("blocked_reason") == "paid_reset_not_confirmed":
            return {"success": False, **res}
        if not res.get("success"):
            raise HTTPException(status_code=400, detail=res.get("error") or "Ошибка выполнения комбо")
        return {"success": True, **res}
    finally:
        _flight_cache.invalidate(f"boss:{account_id}", f"boss_bootstrap:{account_id}", f"boss_weapons:{account_id}")
        invalidate_subcaches(account_id, "boss_weapons")
        _schedule_hub_refresh(account_id, "boss", "profile")
