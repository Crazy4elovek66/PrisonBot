import asyncio
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, Dict, List, Optional

import httpx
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

logger = logging.getLogger(__name__)
router = APIRouter()

async def _sync_after_inventory_mutation(account_id: int, refresh_poker: bool = True) -> None:
    """Обновляет баланс и фишки покера в StateHub и сбрасывает кэш /state после мутаций инвентаря."""
    hub = _get_hub(account_id)
    hub.invalidate_slice(account_id, "state")
    hub.invalidate_slice(account_id, "profile")
    _flight_cache.invalidate("state", "profile", account_id=account_id)

    rt = get_runtime(account_id)
    if refresh_poker:
        try:
            from client.api.poker import PokerAPI
            p_api = getattr(rt, "poker_api", None)
            if p_api is None:
                hc = _get_game_http_client(account_id)
                if hc is not None:
                    p_api = PokerAPI(hc)
            if p_api is not None and hasattr(p_api, "get_state"):
                p_st = await p_api.get_state()
                if isinstance(p_st, dict):
                    _update_game_resources_hub(
                        account_id,
                        {
                            "poker_chips": int(p_st.get("chips") or 0),
                            "poker_level": int(p_st.get("level") or 0),
                        },
                    )
        except Exception as pe:
            logger.debug("Post-mutation poker refresh failed: %s", pe)

    p_cli = getattr(rt, "player_api", None)
    db_eng = getattr(rt, "db_engine", None)
    if p_cli is not None and db_eng is not None and hasattr(p_cli, "get_me"):
        try:
            me = await p_cli.get_me()
            if isinstance(me, dict) and me:
                from core.database import save_player_snapshot
                await save_player_snapshot(db_eng, account_id, me)
        except Exception as me_err:
            logger.debug("Post-mutation player snapshot refresh failed: %s", me_err)


@router.get("/poker/state")
async def get_poker_state(account_id: int = 1) -> Dict[str, Any]:
    from client.api.poker import PokerAPI, POKER_COMBO_META
    from core.database import get_game_guard_state
    poker_api = getattr(get_runtime(account_id), "poker_api", None)
    if poker_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="PokerAPI not available")
        poker_api = PokerAPI(hc)
    try:
        st = await poker_api.get_state()
        try:
            payouts = await poker_api.get_hand_payouts()
        except Exception:
            payouts = {"rows": []}
        guard_obj = await get_game_guard_state(account_id, "poker", engine=get_runtime(account_id).db_engine) if get_runtime(account_id).db_engine else None
        guard = {
            "guard_tripped": bool(getattr(guard_obj, "guard_tripped", False)) if guard_obj else False,
            "guard_reason": getattr(guard_obj, "guard_reason", None) if guard_obj else None,
        }
        _update_game_resources_hub(account_id, {"poker_chips": int(st.get("chips") or 0), "poker_level": int(st.get("level") or 0)})
        return {
            "success": True,
            "state": st,
            "payouts": payouts.get("rows") or [],
            "combo_meta": [
                {"rank": k, "code": v[0], "title": v[1]} for k, v in sorted(POKER_COMBO_META.items(), reverse=True)
            ],
            "guard": guard,
            "guard_tripped": guard["guard_tripped"],
            "guard_reason": guard["guard_reason"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def _resolve_account_soap_balance(account_id: int) -> Optional[int]:
    """Читает баланс мыла из кэша слепка профиля или последнего PlayerSnapshot в БД без лишних запросов к игре."""
    cached = _last_live_player_data.get(int(account_id))
    if isinstance(cached, dict):
        cur = cached.get("currencies")
        if not isinstance(cur, dict) and isinstance(cached.get("player"), dict):
            cur = cached["player"].get("currencies")
        if isinstance(cur, dict) and cur.get("soap") is not None:
            try:
                return int(cur["soap"])
            except (TypeError, ValueError):
                pass
        snap_c = cached.get("snapshot")
        if isinstance(snap_c, dict) and snap_c.get("soap") is not None:
            try:
                return int(snap_c["soap"])
            except (TypeError, ValueError):
                pass

    rt = get_runtime(account_id)
    db_eng = getattr(rt, "db_engine", None)
    if db_eng is not None:
        try:
            async with get_session(db_eng) as session:
                soap_val = (
                    await session.execute(
                        select(PlayerSnapshot.soap)
                        .where(PlayerSnapshot.account_id == int(account_id))
                        .order_by(PlayerSnapshot.id.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if soap_val is not None:
                    return int(soap_val)
        except Exception as exc:
            logger.debug("Snapshot soap lookup failed for account_id=%s: %s", account_id, exc)

    p_cli = getattr(rt, "player_api", None)
    if p_cli is not None and hasattr(p_cli, "init_player"):
        try:
            init_data = await p_cli.init_player()
            cur = (init_data.get("currencies") if isinstance(init_data, dict) else None) or {}
            if not cur and isinstance(init_data, dict) and isinstance(init_data.get("player"), dict):
                cur = init_data["player"].get("currencies") or {}
            if cur.get("soap") is not None:
                return int(cur["soap"])
        except Exception as exc:
            logger.debug("Fallback init_player soap lookup failed for account_id=%s: %s", account_id, exc)
    return None


@router.post("/poker/play")
async def post_poker_play(payload: Dict[str, Any] = Body(default_factory=dict), account_id: int = 1) -> Dict[str, Any]:
    from client.api.poker import PokerAPI, play_free_poker_game
    mode = str(payload.get("mode") or "chips").lower().strip()
    allow_paid = bool(payload.get("allow_paid", False) or payload.get("confirm_paid", False))
    if mode != "chips" and not allow_paid:
        raise HTTPException(status_code=400, detail="Платная игра в Покер за мыло требует явного подтверждения")
    if mode == "soap":
        soap_balance = await _resolve_account_soap_balance(account_id)
        if soap_balance is not None and soap_balance < 5:
            logger.debug("Ручной покер за мыло account_id=%s: недостаточно мыла (%s < 5)", account_id, soap_balance)
            raise HTTPException(status_code=400, detail="Недостаточно мыла для игры (нужно 5 мыла)")
    poker_api = getattr(get_runtime(account_id), "poker_api", None)
    if poker_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="PokerAPI not available")
        poker_api = PokerAPI(hc)
    import httpx
    from core.runtime_registry import get_account_currency_lock
    try:
        async with get_account_currency_lock(account_id):
            res = await play_free_poker_game(
                poker_api=poker_api,
                player_api=getattr(get_runtime(account_id), "player_api", None),
                account_id=account_id,
                allow_paid=allow_paid,
                mode=mode,
                db_engine=get_runtime(account_id).db_engine,
            )
    except httpx.HTTPStatusError as e:
        detail = "Ошибка игры в Покер"
        if e.response is not None:
            try:
                err_json = e.response.json()
                if isinstance(err_json, dict):
                    detail = str(err_json.get("message") or err_json.get("error") or err_json.get("detail") or detail)
            except Exception:
                txt = str(getattr(e.response, "text", "") or "").strip()
                if txt:
                    detail = txt[:240]
        status_out = e.response.status_code if e.response is not None and 400 <= e.response.status_code < 500 else 400
        raise HTTPException(status_code=status_out, detail=detail)
    if res.get("success"):
        _update_game_resources_hub(account_id, {"poker_chips": int(res.get("chips_left") or 0)})
        await _sync_after_inventory_mutation(account_id, refresh_poker=False)
        _get_hub(account_id).notify_mutation(account_id, "poker_played", reason="manual_poker")
    return {"success": bool(res.get("success")), "result": res}


@router.post("/poker/box/open")
async def post_poker_box_open(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    from client.api.poker import PokerAPI
    case_id = int(payload.get("caseId") or 1)
    poker_api = getattr(get_runtime(account_id), "poker_api", None) or PokerAPI(_get_game_http_client(account_id))
    res = await poker_api.open_box(case_id)
    await _sync_after_inventory_mutation(account_id, refresh_poker=True)
    _get_hub(account_id).notify_mutation(account_id, "poker_box_opened", reason="manual_poker_box")
    return {"success": True, "result": res}


@router.get("/fartovy/state")
async def get_fartovy_state(account_id: int = 1) -> Dict[str, Any]:
    from client.api.fartovy import FartovyAPI, parse_fartovy_state
    from core.database import get_game_guard_state
    f_api = getattr(get_runtime(account_id), "fartovy_api", None)
    if f_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="FartovyAPI not available")
        f_api = FartovyAPI(hc)
    try:
        raw = await f_api.get_state()
        parsed = parse_fartovy_state(raw)
        try:
            from workers.fartovy_worker import notify_fartovy_goat_bonus_if_needed
            await notify_fartovy_goat_bonus_if_needed(
                account_id,
                raw,
                db_engine=get_runtime(account_id).db_engine,
                notifier=getattr(get_runtime(account_id), "notifier", None),
                state_hub=_get_hub(account_id),
            )
        except Exception as fg_err:
            logger.debug("notify_fartovy_goat_bonus_if_needed(state) failed: %s", fg_err)
        guard_obj = await get_game_guard_state(account_id, "fartovy", engine=get_runtime(account_id).db_engine) if get_runtime(account_id).db_engine else None
        guard = {
            "guard_tripped": bool(getattr(guard_obj, "guard_tripped", False)) if guard_obj else False,
            "guard_reason": getattr(guard_obj, "guard_reason", None) if guard_obj else None,
        }
        _update_game_resources_hub(account_id, {
            "fartovy_green": parsed["green_matches"],
            "fartovy_max_green": parsed["max_green_matches"],
            "fartovy_next_green_at": parsed["next_green_match_at"],
            "fartovy_seconds_to_next": parsed["seconds_to_next_green_match"],
            "fartovy_red": parsed["red_matches"],
        })
        from client.http_client import get_game_now_ts
        return {
            "success": True,
            "server_now_ts": round(get_game_now_ts(), 3),
            "state": parsed,
            "guard": guard,
            "guard_tripped": guard["guard_tripped"],
            "guard_reason": guard["guard_reason"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/fartovy/spin")
async def post_fartovy_spin(account_id: int = 1) -> Dict[str, Any]:
    from client.api.fartovy import FartovyAPI, analyze_spin_bonuses, parse_fartovy_state
    from core.runtime_registry import get_account_currency_lock
    f_api = getattr(get_runtime(account_id), "fartovy_api", None) or FartovyAPI(_get_game_http_client(account_id))
    async with get_account_currency_lock(account_id):
        res = await f_api.spin(bet=1, allow_paid=False)
    if isinstance(res, dict) and res.get("skipped"):
        return {"success": False, "skipped": True, "reason": res.get("reason"), "message": "Нет зеленых спичек"}
    bon = analyze_spin_bonuses(res)
    raw_after = await f_api.get_state()
    parsed = parse_fartovy_state(raw_after)
    try:
        from workers.fartovy_worker import notify_fartovy_goat_bonus_if_needed
        await notify_fartovy_goat_bonus_if_needed(
            account_id,
            res if bon.get("is_goat_bonus") else raw_after,
            db_engine=get_runtime(account_id).db_engine,
            notifier=getattr(get_runtime(account_id), "notifier", None),
            state_hub=_get_hub(account_id),
        )
    except Exception as fg_err:
        logger.debug("notify_fartovy_goat_bonus_if_needed(spin) failed: %s", fg_err)
    _update_game_resources_hub(account_id, {
        "fartovy_green": parsed["green_matches"],
        "fartovy_max_green": parsed["max_green_matches"],
        "fartovy_next_green_at": parsed["next_green_match_at"],
        "fartovy_seconds_to_next": parsed["seconds_to_next_green_match"],
        "fartovy_red": parsed["red_matches"],
    })
    _get_hub(account_id).notify_mutation(account_id, "fartovy_spun", reason="manual_fartovy")
    return {"success": True, "spin": res, "bonuses": bon, "state": parsed}


@router.post("/fartovy/chest/open")
async def post_fartovy_chest_open(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    from client.api.fartovy import FartovyAPI
    chest_id = int(payload.get("chestId") or 1)
    f_api = getattr(get_runtime(account_id), "fartovy_api", None) or FartovyAPI(_get_game_http_client(account_id))
    return {"success": True, "result": await f_api.open_chest(chest_id)}


@router.get("/wheel/state")
async def get_wheel_state(account_id: int = 1) -> Dict[str, Any]:
    from client.api.wheel import WheelAPI, parse_wheel_state
    w_api = getattr(get_runtime(account_id), "wheel_api", None)
    if w_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="WheelAPI not available")
        w_api = WheelAPI(hc)
    try:
        parsed = parse_wheel_state(await w_api.get_state())
        _update_game_resources_hub(account_id, {
            "wheel_tickets": parsed["tickets"],
            "wheel_blue_matches": parsed["blue_matches"],
        })
        return {"success": True, "state": parsed}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/wheel/spin")
async def post_wheel_spin(account_id: int = 1) -> Dict[str, Any]:
    from client.api.wheel import WheelAPI, parse_wheel_state
    from core.runtime_registry import get_account_currency_lock
    w_api = getattr(get_runtime(account_id), "wheel_api", None) or WheelAPI(_get_game_http_client(account_id))
    async with get_account_currency_lock(account_id):
        res = await w_api.spin(allow_buy=False)
    if isinstance(res, dict) and res.get("skipped"):
        return {"success": False, "skipped": True, "reason": res.get("reason"), "message": "Нет билетиков Колеса фортуны"}
    parsed = parse_wheel_state(await w_api.get_state())
    _update_game_resources_hub(account_id, {
        "wheel_tickets": parsed["tickets"],
        "wheel_blue_matches": parsed["blue_matches"],
    })
    _get_hub(account_id).notify_mutation(account_id, "wheel_spun", reason="manual_wheel")
    return {"success": True, "spin": res, "state": parsed}


@router.post("/wheel/case/open")
async def post_wheel_case_open(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    from client.api.wheel import WheelAPI
    case_id = int(payload.get("caseId") or 1)
    w_api = getattr(get_runtime(account_id), "wheel_api", None) or WheelAPI(_get_game_http_client(account_id))
    return {"success": True, "result": await w_api.open_case(case_id)}


@router.get("/zaruby/state")
async def get_zaruby_state(account_id: int = 1) -> Dict[str, Any]:
    from client.api.zaruby import ZarubyAPI, parse_zaruby_state
    z_api = getattr(get_runtime(account_id), "zaruby_api", None)
    if z_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="ZarubyAPI not available")
        z_api = ZarubyAPI(hc)
    try:
        cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine) if get_runtime(account_id).db_engine else None
        raw = await z_api.get_state()
        hub = _get_hub(account_id)
        p_snap = (hub.get_domain_state(account_id, "player").data or {}) if hasattr(hub, "get_domain_state") else {}
        cur_uid = p_snap.get("userId") or p_snap.get("id")
        parsed = parse_zaruby_state(raw, config=cfg, current_user_id=cur_uid)
        try:
            well = await z_api.get_well_state()
        except Exception:
            well = {}
        hub.set_domain_data(account_id, "zaruby", parsed)
        _update_game_resources_hub(account_id, {
            "zaruby_summary_label": parsed["summary_label"],
            "zaruby_active": parsed["active"],
            "zaruby_seconds_left": parsed["seconds_left"],
        })
        from client.http_client import get_game_now_ts
        return {"success": True, "server_now_ts": round(get_game_now_ts(), 3), "state": parsed, "well": well}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _extract_http_error_detail(exc: httpx.HTTPStatusError) -> str:
    resp = getattr(exc, "response", None)
    if resp is not None:
        try:
            data = resp.json()
            if isinstance(data, dict):
                for key in ("message", "error", "detail"):
                    val = data.get(key)
                    if val is not None and str(val).strip():
                        return str(val).strip()
        except Exception:
            pass
        txt = str(getattr(resp, "text", "") or "").strip()
        if txt:
            return txt[:300]
    return str(exc) or "Ошибка игрового сервера"


@router.post("/zaruby/start")
async def post_zaruby_start(payload: Dict[str, Any] = Body(default_factory=dict), account_id: int = 1) -> Dict[str, Any]:
    from client.api.zaruby import ZarubyAPI, parse_zaruby_state
    tier = str(payload.get("tier") or "pacan")
    z_api = getattr(get_runtime(account_id), "zaruby_api", None) or ZarubyAPI(_get_game_http_client(account_id))
    try:
        res = await z_api.start_zarub(tier=tier)
        cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine) if get_runtime(account_id).db_engine else None
        hub = _get_hub(account_id)
        p_snap = (hub.get_domain_state(account_id, "player").data or {}) if hasattr(hub, "get_domain_state") else {}
        parsed = parse_zaruby_state(await z_api.get_state(), config=cfg, current_user_id=p_snap.get("userId") or p_snap.get("id"))
        hub.set_domain_data(account_id, "zaruby", parsed)
        hub.notify_mutation(account_id, "zarub_started", reason="manual_zaruby_start")
        return {"success": True, "result": res, "state": parsed}
    except httpx.HTTPStatusError as he:
        sc = int(getattr(getattr(he, "response", None), "status_code", 400) or 400)
        detail = _extract_http_error_detail(he)
        if 400 <= sc < 500:
            logger.info("Заруба не запущена (HTTP %s, account_id=%s, tier=%s): %s", sc, account_id, tier, detail)
            raise HTTPException(status_code=sc, detail=detail)
        logger.warning("Ошибка запуска зарубы (HTTP %s, account_id=%s): %s", sc, account_id, detail)
        raise HTTPException(status_code=502, detail=detail)


@router.post("/zaruby/claim")
async def post_zaruby_claim(account_id: int = 1) -> Dict[str, Any]:
    from client.api.zaruby import ZarubyAPI, parse_zaruby_state
    z_api = getattr(get_runtime(account_id), "zaruby_api", None) or ZarubyAPI(_get_game_http_client(account_id))
    try:
        res = await z_api.claim_reward()
        cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine) if get_runtime(account_id).db_engine else None
        hub = _get_hub(account_id)
        p_snap = (hub.get_domain_state(account_id, "player").data or {}) if hasattr(hub, "get_domain_state") else {}
        parsed = parse_zaruby_state(await z_api.get_state(), config=cfg, current_user_id=p_snap.get("userId") or p_snap.get("id"))
        hub.set_domain_data(account_id, "zaruby", parsed)
        hub.notify_mutation(account_id, "zarub_claimed", reason="manual_zaruby_claim")
        return {"success": True, "result": res, "state": parsed}
    except httpx.HTTPStatusError as he:
        sc = int(getattr(getattr(he, "response", None), "status_code", 400) or 400)
        detail = _extract_http_error_detail(he)
        if 400 <= sc < 500:
            logger.info("Награда зарубы не получена (HTTP %s, account_id=%s): %s", sc, account_id, detail)
            raise HTTPException(status_code=sc, detail=detail)
        logger.warning("Ошибка получения награды зарубы (HTTP %s, account_id=%s): %s", sc, account_id, detail)
        raise HTTPException(status_code=502, detail=detail)


@router.get("/menyala/state")
async def get_menyala_state(account_id: int = 1) -> Dict[str, Any]:
    """Возвращает состояние Менялы и Акций (приехал/таймер, 4 набора, обмены)."""
    from client.api.menyala import MenyalaAPI, parse_menyala_state
    m_api = getattr(get_runtime(account_id), "menyala_api", None)
    if m_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="MenyalaAPI not available")
        m_api = MenyalaAPI(hc)
    try:
        raw = await m_api.get_state()
        parsed = parse_menyala_state(raw)
        hub = _get_hub(account_id)
        hub.set_domain_data(account_id, "menyala", parsed)
        hub.update_slice(account_id, "menyala", parsed)
        from client.http_client import get_game_now_ts
        return {"success": True, "server_now_ts": round(get_game_now_ts(), 3), **parsed}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/menyala/promo/claim")
async def post_menyala_promo_claim(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Получение бесплатного набора или покупка платного акционного набора у Менялы."""
    from client.api.menyala import MenyalaAPI, parse_menyala_state
    promo_id = str(payload.get("promo_id") or payload.get("code") or "free").strip()
    m_api = getattr(get_runtime(account_id), "menyala_api", None)
    if m_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="MenyalaAPI not available")
        m_api = MenyalaAPI(hc)

    try:
        cur_state = parse_menyala_state(await m_api.get_state())
        if not cur_state.get("is_active"):
            raise HTTPException(status_code=400, detail="Меняла сейчас неактивен")
        target = next(
            (p for p in cur_state.get("promos", []) if p["id"] == promo_id or p["code"].lower() == promo_id.lower()),
            None,
        )
        if not target:
            raise HTTPException(status_code=400, detail=f"Неизвестный набор: {promo_id}")
        if target.get("claimed"):
            raise HTTPException(status_code=400, detail="Набор уже получен")
        price_rub = int(target.get("price_rubles") or 0)
        bal_rub = int((cur_state.get("balances") or {}).get("rubles") or 0)
        if price_rub > 0 and bal_rub < price_rub:
            raise HTTPException(status_code=400, detail=f"Недостаточно рублей: нужно {price_rub}, доступно {bal_rub}")

        res = await m_api.claim_or_buy_promo(promo_id)
        updated = parse_menyala_state(await m_api.get_state())
        hub = _get_hub(account_id)
        hub.set_domain_data(account_id, "menyala", updated)
        hub.update_slice(account_id, "menyala", updated)
        await _sync_after_inventory_mutation(account_id, refresh_poker=True)
        hub.notify_mutation(account_id, "menyala_changed", reason="manual_menyala_promo")
        return {"success": True, "result": res, "state": updated, **updated}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/menyala/exchange")
async def post_menyala_exchange(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Выполнение обмена ресурсов у Менялы."""
    from client.api.menyala import MenyalaAPI, parse_menyala_state
    exchange_id = str(payload.get("exchange_id") or payload.get("to") or "").strip()
    try:
        amount = int(payload.get("amount") or 1)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Некорректное количество")
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Количество должно быть больше 0")

    m_api = getattr(get_runtime(account_id), "menyala_api", None)
    if m_api is None:
        hc = _get_game_http_client(account_id)
        if not hc:
            raise HTTPException(status_code=503, detail="MenyalaAPI not available")
        m_api = MenyalaAPI(hc)

    try:
        cur_state = parse_menyala_state(await m_api.get_state())
        if not cur_state.get("is_active"):
            raise HTTPException(status_code=400, detail="Меняла сейчас неактивен")
        matched = next(
            (e for e in cur_state.get("exchanges", []) if e["id"] == exchange_id or e["to_resource"] == exchange_id),
            None,
        )
        if not matched:
            raise HTTPException(status_code=400, detail=f"Недоступное направление обмена: {exchange_id}")
        need_from = amount * int(matched["rate_from"])
        bal_from = int(matched.get("from_balance") or 0)
        if bal_from < need_from:
            raise HTTPException(status_code=400, detail=f"Недостаточно ресурсов: нужно {need_from}, доступно {bal_from}")

        res = await m_api.exchange_resource(matched["id"], amount, rate_from=matched["rate_from"])
        updated = parse_menyala_state(await m_api.get_state())
        hub = _get_hub(account_id)
        hub.set_domain_data(account_id, "menyala", updated)
        hub.update_slice(account_id, "menyala", updated)
        await _sync_after_inventory_mutation(account_id, refresh_poker=True)
        hub.notify_mutation(account_id, "menyala_changed", reason="manual_menyala_exchange")
        return {"success": True, "result": res, "state": updated, **updated}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

