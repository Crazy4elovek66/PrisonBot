"""Роутер модуля Комбо: суточная таблица комбо, принудительное обновление и безопасное выполнение."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, HTTPException, Query

from client.api.boss import _load_bosses_catalog
from client.api.combo import (
    COMBO_STEP_LABELS_RU,
    VALID_COMBO_MODES,
    _extract_melee_cooldowns,
    _extract_weapons_inventory,
    calculate_combo_cost_rubles,
    compute_combo_execution_check,
    execute_combo_sequence,
    extract_active_battle_info,
    normalize_combo_rewards,
    sync_daily_combos_from_game,
)
from core.database import get_engine, save_player_snapshot
from core.db.combo_repo import current_msk_date, get_daily_combos, seconds_until_msk_midnight
from core.db.config_repo import get_skip_combo_confirm, set_skip_combo_confirm
from core.runtime_registry import get_lifecycle_manager
from telegram.combo_chat_scanner import get_last_scan_status
from web.deps import TenantScopedAPIRoute, _flight_cache, _get_hub, _hub_source_tag, _schedule_hub_refresh, get_runtime, invalidate_subcaches

logger = logging.getLogger(__name__)
router = APIRouter(route_class=TenantScopedAPIRoute)
_LAST_MANUAL_CHAT_SCAN_MONO: float = 0.0
_CHAT_SCAN_COOLDOWN_SEC: float = 60.0
_COMBO_CTX_LOCKS: Dict[int, asyncio.Lock] = {}
_COMBO_CTX_CACHE: Dict[int, Tuple[float, Dict[str, Any]]] = {}
_LAST_GOOD_USER_CONTEXT: Dict[int, Tuple[float, Dict[str, Any]]] = {}
_COMBO_CTX_TTL_SEC: float = 45.0
_LAST_GOOD_CTX_TTL_SEC: float = 600.0


def _get_combo_ctx_lock(account_id: int) -> asyncio.Lock:
    aid = int(account_id or 1)
    lock = _COMBO_CTX_LOCKS.get(aid)
    if lock is None:
        lock = asyncio.Lock()
        _COMBO_CTX_LOCKS[aid] = lock
    return lock


def _extract_boss_ctx_entry(
    b_item: Dict[str, Any],
    keys_map: Optional[Dict[str, Any]] = None,
    *,
    require_owned: bool = False,
) -> Optional[Dict[str, Any]]:
    """Извлекает реальные ключи и лимиты босса из результата evaluate_bosses_availability() / LiveStateHub."""
    req_cnt = int(b_item.get("requiredKeysCount") or 0)
    avail_k = b_item.get("ownedKeys")
    if avail_k is None:
        avail_k = b_item.get("availableKeys")

    if avail_k is None or req_cnt <= 0:
        reqs = ((b_item.get("availability") or {}).get("requirements") if isinstance(b_item.get("availability"), dict) else None) or []
        for req_row in reqs:
            if isinstance(req_row, dict) and req_row.get("type") == "keys":
                if avail_k is None and req_row.get("current") is not None:
                    avail_k = req_row.get("current")
                if req_cnt <= 0 and req_row.get("required") is not None:
                    req_cnt = int(req_row.get("required") or 0)
                break

    if avail_k is None and isinstance(keys_map, dict):
        req_k_bid = b_item.get("requiredKeyBossId")
        if req_k_bid is not None and str(req_k_bid) in keys_map:
            avail_k = keys_map.get(str(req_k_bid))

    if require_owned and req_cnt > 0 and avail_k is None:
        return None

    owned_val = max(0, int(avail_k or 0)) if avail_k is not None else 0
    combos_raw = b_item.get("combos") if isinstance(b_item.get("combos"), dict) else (b_item.get("comboModes") or {})
    combo_keys_map = {
        str(mk).strip().lower(): int((mv or {}).get("keys") or (mv or {}).get("keysCount") or (mv or {}).get("requiredKeys") or 0)
        for mk, mv in combos_raw.items()
        if isinstance(mv, dict)
    }
    return {
        "owned_keys": owned_val,
        "keys_boss_name": str(b_item.get("requiredKeyBossName") or b_item.get("keyBoss") or ""),
        "required_keys": req_cnt,
        "required_keys_by_mode": {
            mk: int((mv or {}).get("keys") or req_cnt)
            for mk, mv in (b_item.get("modes") or {}).items()
            if isinstance(mv, dict)
        },
        "required_combo_keys": combo_keys_map,
        "combo_extra_keys": combo_keys_map,
        "daily_wins": int(b_item.get("dailyWins") or 0),
        "daily_limit": int(b_item.get("dailyLimit") or 7),
    }


def invalidate_combo_user_context(account_id: int) -> None:
    """Сбрасывает per-account кэш контекста комбо (после траты/покупки ключей или боя)."""
    aid = int(account_id or 1)
    _COMBO_CTX_CACHE.pop(aid, None)
    _flight_cache.invalidate(
        f"combo_boot:{aid}",
        f"combo_player:{aid}",
        f"boss_weapons:{aid}",
        f"boss_catalog_full:{aid}",
    )


def _enrich_combo_items(
    rows: List[Dict[str, Any]],
    user_context: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    catalog = _load_bosses_catalog()
    by_id = {int(b.get("id") or 0): b for b in catalog if b.get("id") is not None}
    ctx = user_context if isinstance(user_context, dict) else {}
    owned_tattoos = ctx.get("owned_tattoos") or []
    live_combos = ctx.get("live_boss_combos") if isinstance(ctx.get("live_boss_combos"), dict) else {}
    live_reward_sets = ctx.get("live_boss_reward_sets") if isinstance(ctx.get("live_boss_reward_sets"), dict) else {}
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
        c_mode = str(r.get("combo_mode") or "").strip().lower()
        live_mode_rewards = ((live_combos.get(str(bid)) or {}).get(c_mode) if isinstance(live_combos.get(str(bid)), dict) else None)
        cat_mode_rewards = ((b_meta.get("combos") or {}).get(c_mode)) if isinstance(b_meta.get("combos"), dict) else None
        raw_rewards = live_mode_rewards or r.get("rewards") or cat_mode_rewards or {}
        boss_reward_sets = live_reward_sets.get(str(bid)) if isinstance(live_reward_sets.get(str(bid)), list) else b_meta.get("rewardSets")
        boss_name = r.get("boss_name") or b_meta.get("name") or f"Босс #{bid}"
        rewards = normalize_combo_rewards(
            raw_rewards,
            boss_id=bid,
            boss_name=boss_name,
            combo_mode=c_mode,
            owned_tattoos=owned_tattoos,
            reward_sets=boss_reward_sets,
        )
        out.append(
            {
                **r,
                "boss_name": boss_name,
                "category_id": b_meta.get("categoryId"),
                "category_name": b_meta.get("categoryName") or "",
                "rewards": rewards,
                "steps_labeled": steps_labeled,
            }
        )
    return out


async def _build_combo_user_context(account_id: int) -> Dict[str, Any]:
    """
    Собирает per-account контекст (ресурсы, активный бой, ключи/лимиты боссов) из LiveStateHub и кэша,
    с параллельным fallback-дозапросом недостающих частей, last-known-good снимком и флагом context_ready.
    """
    aid = int(account_id or 1)
    skip_confirm = False
    try:
        skip_confirm = await get_skip_combo_confirm(aid, engine=get_engine())
    except Exception:
        skip_confirm = False

    async with _get_combo_ctx_lock(aid):
        cached_entry = _COMBO_CTX_CACHE.get(aid)
        if cached_entry is not None and (time.monotonic() - cached_entry[0]) <= _COMBO_CTX_TTL_SEC:
            cached_ctx = cached_entry[1]
            if isinstance(cached_ctx, dict) and cached_ctx.get("context_ready") is True:
                return {**cached_ctx, "skip_combo_confirm": bool(skip_confirm)}

        ctx: Dict[str, Any] = {
            "account_id": aid,
            "skip_combo_confirm": bool(skip_confirm),
            "context_ready": False,
            "rubles": None,
            "weapons": {},
            "owned_tattoos": [],
            "live_boss_combos": {},
            "live_boss_reward_sets": {},
            "melee_cooldowns": {"punchChest": 0, "kickBalls": 0, "pokeEyes": 0, "kneeEar": 0},
            "active_battle": {
                "boss_id": 0,
                "boss_name": "",
                "mode": None,
                "combo_mode": None,
                "combo_completed": False,
                "combo_revealed_count": 0,
                "has_pending_reward": False,
            },
            "bosses": {},
        }

        try:
            hub = _get_hub(aid)
            tag = _hub_source_tag(aid)
            prof_entry = hub.get_slice(aid, "profile", max_age_seconds=120.0, source_tag=tag)
            if prof_entry is not None and isinstance(prof_entry.data, dict):
                res_obj = prof_entry.data.get("resources") if isinstance(prof_entry.data.get("resources"), dict) else prof_entry.data
                if isinstance(res_obj, dict) and res_obj.get("rubles") is not None:
                    ctx["rubles"] = int(res_obj.get("rubles") or 0)
                prof_weapons = _extract_weapons_inventory(prof_entry.data)
                if prof_weapons:
                    ctx["weapons"].update(prof_weapons)

            boss_entry = hub.get_slice(aid, "boss", max_age_seconds=90.0, source_tag=tag)
            boss_data = boss_entry.data if (boss_entry is not None and isinstance(boss_entry.data, dict)) else None
            if boss_data is not None:
                ctx["active_battle"] = extract_active_battle_info(boss_data)
                ctx["melee_cooldowns"] = _extract_melee_cooldowns(boss_data)
                boss_weapons = _extract_weapons_inventory(boss_data)
                for wk, wv in boss_weapons.items():
                    ctx["weapons"].setdefault(wk, wv)
                hub_keys_map = ((boss_data.get("playerStats") or {}).get("keys") if isinstance(boss_data.get("playerStats"), dict) else None)
                for b_item in (boss_data.get("bosses") or []):
                    if not isinstance(b_item, dict):
                        continue
                    bid = int(b_item.get("id") or 0)
                    if not bid:
                        continue
                    parsed_entry = _extract_boss_ctx_entry(b_item, hub_keys_map, require_owned=True)
                    if parsed_entry is not None:
                        ctx["bosses"][str(bid)] = parsed_entry
                    b_combos = b_item.get("combos") if isinstance(b_item.get("combos"), dict) else b_item.get("comboModes")
                    if isinstance(b_combos, dict) and b_combos:
                        ctx["live_boss_combos"][str(bid)] = b_combos
                    if isinstance(b_item.get("rewardSets"), list):
                        ctx["live_boss_reward_sets"][str(bid)] = b_item["rewardSets"]

            rt = get_runtime(aid)
            need_rubles = ctx["rubles"] is None
            need_weapons = not all(k in ctx["weapons"] for k in ("poison", "gunshot", "knife"))
            need_bosses = len(ctx["bosses"]) == 0
            need_boot = need_bosses or (
                ctx["active_battle"]["boss_id"] > 0
                and not (isinstance(boss_data, dict) and isinstance(boss_data.get("combo"), dict))
            )
            need_player = need_rubles or need_weapons
            need_weapons_api = need_weapons or boss_data is None
            need_wardrobe = bool(rt and rt.player_api and hasattr(rt.player_api, "get_wardrobe_inventory"))

            if rt and (need_player or need_weapons_api or need_boot or need_bosses or need_wardrobe):
                async def _get_player_safe():
                    if not (need_player and rt.player_api):
                        return None
                    return await _flight_cache.get_or_set(f"combo_player:{aid}", 30.0, lambda: rt.player_api.get_me())

                async def _get_weapons_safe():
                    if not (need_weapons_api and rt.boss_api):
                        return None
                    return await _flight_cache.get_or_set(f"boss_weapons:{aid}", 30.0, lambda: rt.boss_api.get_weapons())

                async def _get_boot_safe():
                    if not (need_boot and rt.boss_api):
                        return None
                    return await _flight_cache.get_or_set(f"combo_boot:{aid}", 15.0, lambda: rt.boss_api.get_bootstrap())

                async def _get_all_bosses_safe():
                    if not (need_bosses and rt.boss_api):
                        return None
                    return await _flight_cache.get_or_set(f"boss_list:{aid}", 60.0, lambda: rt.boss_api.get_all_bosses())

                async def _get_wardrobe_inv_safe():
                    if not (rt.player_api and hasattr(rt.player_api, "get_wardrobe_inventory")):
                        return None
                    try:
                        return await _flight_cache.get_or_set(
                            f"wardrobe_inv:{aid}",
                            600.0,
                            lambda: rt.player_api.get_wardrobe_inventory(),
                        )
                    except Exception:
                        return None

                p_res, w_res, boot_res, bosses_res, wardrobe_res = await asyncio.gather(
                    _get_player_safe(),
                    _get_weapons_safe(),
                    _get_boot_safe(),
                    _get_all_bosses_safe(),
                    _get_wardrobe_inv_safe(),
                    return_exceptions=True,
                )
                if isinstance(wardrobe_res, dict):
                    ctx["owned_tattoos"] = [int(x) for x in (wardrobe_res.get("ownedTattoos") or []) if str(x).isdigit()]

                for part_name, part_val in (
                    ("player_me", p_res),
                    ("boss_weapons", w_res),
                    ("boss_bootstrap", boot_res),
                    ("boss_list", bosses_res),
                ):
                    if isinstance(part_val, Exception):
                        logger.warning(
                            "[COMBO] Ошибка загрузки %s для account_id=%s: %s: %s",
                            part_name,
                            aid,
                            type(part_val).__name__,
                            part_val,
                        )

                if isinstance(p_res, dict):
                    p_data = p_res.get("data") if isinstance(p_res.get("data"), dict) else {}
                    p_res_obj = p_res.get("resources") if isinstance(p_res.get("resources"), dict) else {}
                    p_player = p_res.get("player") if isinstance(p_res.get("player"), dict) else {}
                    r_raw = None
                    for cand in (p_res, p_data, p_res_obj, p_player):
                        if isinstance(cand, dict) and cand.get("rubles") is not None:
                            r_raw = cand.get("rubles")
                            break
                    if r_raw is not None:
                        ctx["rubles"] = max(0, int(r_raw))
                    p_weapons = _extract_weapons_inventory(p_res)
                    if p_weapons:
                        ctx["weapons"].update(p_weapons)

                if isinstance(w_res, dict):
                    ext_w = _extract_weapons_inventory(w_res)
                    if ext_w:
                        ctx["weapons"].update(ext_w)

                if isinstance(p_res, dict) or isinstance(w_res, dict):
                    for k in ("poison", "gunshot", "knife"):
                        ctx["weapons"].setdefault(k, 0)

                if isinstance(boot_res, dict):
                    ctx["active_battle"] = extract_active_battle_info(boot_res)
                    boot_w = _extract_weapons_inventory(boot_res)
                    for wk, wv in boot_w.items():
                        ctx["weapons"].setdefault(wk, wv)

                if isinstance(w_res, dict) or isinstance(boot_res, dict):
                    ctx["melee_cooldowns"] = _extract_melee_cooldowns(
                        w_res if isinstance(w_res, dict) else boss_data,
                        boot_res if isinstance(boot_res, dict) else boss_data,
                    )

                if isinstance(bosses_res, list) and len(bosses_res) > 0:
                    from client.api.boss import BossAPI
                    boot_for_eval = boot_res if isinstance(boot_res, dict) else (boss_data if isinstance(boss_data, dict) else None)
                    evaluated = BossAPI.evaluate_bosses_availability(
                        bosses_res,
                        bootstrap=boot_for_eval,
                    )
                    eval_keys_map = ((boot_for_eval or {}).get("playerStats") or {}).get("keys") if isinstance(boot_for_eval, dict) else None
                    for b_item in evaluated:
                        if not isinstance(b_item, dict):
                            continue
                        bid = int(b_item.get("id") or 0)
                        if not bid:
                            continue
                        parsed_entry = _extract_boss_ctx_entry(b_item, eval_keys_map, require_owned=False)
                        if parsed_entry is not None:
                            ctx["bosses"][str(bid)] = parsed_entry
                        b_combos = b_item.get("combos") if isinstance(b_item.get("combos"), dict) else b_item.get("comboModes")
                        if isinstance(b_combos, dict) and b_combos:
                            ctx["live_boss_combos"][str(bid)] = b_combos
                        if isinstance(b_item.get("rewardSets"), list):
                            ctx["live_boss_reward_sets"][str(bid)] = b_item["rewardSets"]
                elif isinstance(boot_res, dict):
                    p_stats = boot_res.get("playerStats") if isinstance(boot_res.get("playerStats"), dict) else None
                    if isinstance(p_stats, dict):
                        keys_map = p_stats.get("keys") if isinstance(p_stats.get("keys"), dict) else {}
                        dw_map = p_stats.get("dailyWins") if isinstance(p_stats.get("dailyWins"), dict) else {}
                        d_lim = int(p_stats.get("dailyBossBattleLimit") or 7)
                        for b_meta in _load_bosses_catalog():
                            combos_map = b_meta.get("combos")
                            if not isinstance(combos_map, dict) or not combos_map:
                                continue
                            bid = int(b_meta.get("id") or 0)
                            req_k_bid = b_meta.get("requiredKeyBossId")
                            owned_k = int(keys_map.get(str(req_k_bid), 0)) if req_k_bid is not None else 0
                            ctx["bosses"][str(bid)] = {
                                "owned_keys": owned_k,
                                "keys_boss_name": str(b_meta.get("requiredKeyBossName") or b_meta.get("keyBoss") or ""),
                                "required_keys": int(b_meta.get("requiredKeysCount") or 0),
                                "required_keys_by_mode": {
                                    mk: int((mv or {}).get("keys") or b_meta.get("requiredKeysCount") or 0)
                                    for mk, mv in (b_meta.get("modes") or {}).items()
                                    if isinstance(mv, dict)
                                },
                                "required_combo_keys": {
                                    mk: int((mv or {}).get("keys") or 0)
                                    for mk, mv in combos_map.items()
                                    if isinstance(mv, dict)
                                },
                                "daily_wins": int(dw_map.get(str(bid), 0)),
                                "daily_limit": d_lim,
                            }

            rubles_ok = isinstance(ctx.get("rubles"), (int, float))
            weapons_ok = isinstance(ctx.get("weapons"), dict) and all(
                isinstance(ctx["weapons"].get(k), (int, float)) for k in ("poison", "gunshot", "knife")
            )
            bosses_ok = isinstance(ctx.get("bosses"), dict) and len(ctx["bosses"]) > 0
            if rubles_ok and weapons_ok and bosses_ok:
                ctx["context_ready"] = True
                now_m = time.monotonic()
                _LAST_GOOD_USER_CONTEXT[aid] = (now_m, dict(ctx))
                _COMBO_CTX_CACHE[aid] = (now_m, dict(ctx))
                return ctx

            last_entry = _LAST_GOOD_USER_CONTEXT.get(aid)
            if last_entry is not None and (time.monotonic() - last_entry[0]) <= _LAST_GOOD_CTX_TTL_SEC:
                snap = dict(last_entry[1])
                snap["skip_combo_confirm"] = bool(skip_confirm)
                snap["context_ready"] = True
                snap["stale_fallback"] = True
                return snap

        except Exception as exc:
            logger.warning("[COMBO] Не удалось собрать user_context account_id=%s: %s: %s", aid, type(exc).__name__, exc)

        return ctx


@router.get("/combo/daily")
async def get_combo_daily(
    account_id: int = 1,
    combo_mode: Optional[str] = Query(None),
    boss_id: Optional[int] = Query(None),
    only_solved: bool = Query(False),
) -> Dict[str, Any]:
    """Возвращает общую суточную таблицу комбо строго за текущую дату по МСК и per-account user_context."""
    engine = get_engine()
    today_msk = current_msk_date()
    rows = await get_daily_combos(engine, day_msk=today_msk, boss_id=boss_id, combo_mode=combo_mode)
    if not rows and boss_id is None and not combo_mode:
        await sync_daily_combos_from_game(engine, lifecycle_manager=get_lifecycle_manager())
        rows = await get_daily_combos(engine, day_msk=today_msk)

    user_context = await _build_combo_user_context(account_id)
    items = _enrich_combo_items(rows, user_context=user_context)
    for it in items:
        ec = compute_combo_execution_check(it, user_context)
        it["execution_check"] = ec
        it["personal_cost"] = ec.get("personal_cost")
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
        "user_context": user_context,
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
    invalidate_combo_user_context(account_id)
    user_context = await _build_combo_user_context(account_id)
    items = _enrich_combo_items(rows, user_context=user_context)
    for it in items:
        ec = compute_combo_execution_check(it, user_context)
        it["execution_check"] = ec
        it["personal_cost"] = ec.get("personal_cost")
    return {
        "success": bool(res.get("success", True)),
        "day_msk": today_msk,
        "seconds_until_reset": seconds_until_msk_midnight(),
        "sync": res,
        "chat_scan": chat_res,
        "total_count": len(items),
        "solved_count": sum(1 for it in items if it.get("is_solved")),
        "user_context": user_context,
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
    fight_mode = str(payload.get("fight_mode") or payload.get("mode") or "pacansky").strip().lower() or "pacansky"
    allow_paid_resets = bool(payload.get("allow_paid_resets", False))
    suppress_confirm = bool(payload.get("suppress_confirm", False))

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
            msg = "Комбинация на сегодня еще не разгадана или не найдена"
            return {"success": False, "code": "not_solved", "message": msg, "error": msg}
        sequence = matched["sequence"]
        if not combo_mode:
            combo_mode = matched.get("combo_mode")

    rt = get_runtime(account_id)
    boss_api = rt.boss_api
    if not boss_api:
        raise HTTPException(status_code=503, detail="BossAPI not available")

    import asyncio as _asyncio
    import httpx as _httpx

    try:
        eng_exec = getattr(rt, "db_engine", None) or get_engine()
        try:
            res = await execute_combo_sequence(
                boss_api,
                sequence,
                boss_id=boss_id,
                combo_mode=combo_mode,
                fight_mode=fight_mode,
                allow_paid_resets=allow_paid_resets,
                account_id=account_id,
                auto_start_battle=True,
                player_api=rt.player_api,
                db_engine=eng_exec,
            )
        except (_httpx.ProtocolError, _httpx.TimeoutException, _httpx.TransportError, _asyncio.TimeoutError) as net_exc:
            logger.warning(
                "[COMBO] Сетевой/протокольный сбой в POST /combo/execute (account_id=%s, boss_id=%s): %s",
                account_id,
                boss_id,
                net_exc,
            )
            msg = "Временный сетевой сбой при выполнении комбо. Нажмите «Добить комбо», чтобы продолжить с текущего шага."
            return {
                "success": False,
                "code": "network_error",
                "status": "partial",
                "completed_steps": 0,
                "executed_steps": 0,
                "message": msg,
                "error": msg,
            }
        if not res.get("success"):
            logger.info(
                "[COMBO] Выполнение отклонено pre-flight/сервером (account_id=%s, boss_id=%s, code=%s): %s",
                account_id,
                boss_id,
                res.get("code") or res.get("blocked_reason") or "rejected",
                res.get("message") or res.get("error"),
            )
            return {"success": False, **res}
        if suppress_confirm:
            try:
                await set_skip_combo_confirm(account_id, True, engine=get_engine())
            except Exception as pref_err:
                logger.debug("[COMBO] Не удалось сохранить skip_combo_confirm: %s", pref_err)
        invalidate_combo_user_context(account_id)
        invalidate_subcaches(account_id, "boss_catalog_full", "boss_list", "boss_weapons", "combo_boot", "combo_player", "state")
        if rt.player_api and hasattr(rt.player_api, "get_me"):
            try:
                me_data = await rt.player_api.get_me()
                if isinstance(me_data, dict) and me_data:
                    eng = getattr(rt, "db_engine", None) or get_engine()
                    if eng is not None:
                        await save_player_snapshot(eng, account_id, me_data)
                    hub = _get_hub(account_id)
                    tag = _hub_source_tag(account_id)
                    prof_slice = hub.get_slice(account_id, "profile", max_age_seconds=3600.0, source_tag=tag)
                    if prof_slice is not None and isinstance(prof_slice.data, dict):
                        updated_prof = dict(prof_slice.data)
                        updated_prof["weapons"] = {
                            "poisonCount": int(me_data.get("poisonCount") or 0),
                            "gunshotCount": int(me_data.get("gunshotCount") or 0),
                            "knifeCount": int(me_data.get("knifeCount") or 0),
                        }
                        if me_data.get("rubles") is not None:
                            res_d = dict(updated_prof.get("resources") or {})
                            res_d["rubles"] = int(me_data.get("rubles") or 0)
                            updated_prof["resources"] = res_d
                        hub.update_slice(account_id, "profile", updated_prof, source_tag=tag)
            except Exception as prof_err:
                logger.debug("[COMBO] Не удалось сразу обновить профиль после комбо (account_id=%s): %s", account_id, prof_err)
        _schedule_hub_refresh(account_id, "boss")
        _schedule_hub_refresh(account_id, "profile")
        return {"success": True, **res}
    finally:
        _flight_cache.invalidate(
            f"boss:{account_id}",
            f"boss_bootstrap:{account_id}",
            f"combo_boot:{account_id}",
            f"boss_weapons:{account_id}",
            f"boss_catalog_full:{account_id}",
        )
        invalidate_combo_user_context(account_id)
        invalidate_subcaches(account_id, "boss_weapons")
        _schedule_hub_refresh(account_id, "boss", "profile")


@router.post("/combo/preferences")
async def post_combo_preferences(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Сохраняет per-account настройки вкладки Комбо (например, skip_combo_confirm)."""
    skip = bool(payload.get("skip_combo_confirm", False))
    saved = await set_skip_combo_confirm(account_id, skip, engine=get_engine())
    return {"success": True, "account_id": int(account_id or 1), "skip_combo_confirm": saved}


async def _build_auto_combo_overview(account_id: int) -> Dict[str, Any]:
    """Собирает настройки Авто-комбо, суточный прогресс квот, режим боя 2-в-1 и статус готовности."""
    from client.api.combo import (
        _extract_weapons_inventory,
        calculate_personal_combo_cost,
        resolve_auto_combo_battle_mode,
    )
    from core.db.combo_repo import (
        compute_reserved_wins_from_data,
        current_msk_date,
        get_auto_combo_settings,
        get_daily_combos,
        get_today_combo_counts,
    )
    from core.models import BossPreset, ComboExecution
    from core.database import get_or_create_config, get_session
    from sqlalchemy import select

    engine = get_engine()
    today_msk = current_msk_date()
    ac_cfg = await get_auto_combo_settings(engine, account_id)
    counts_map = await get_today_combo_counts(engine, account_id, date_msk=today_msk)
    reserved_by_boss = compute_reserved_wins_from_data(ac_cfg, counts_map)

    combos_rows = await get_daily_combos(engine, day_msk=today_msk)
    combos_by_key = {(int(c["boss_id"]), str(c["combo_mode"]).lower()): c for c in combos_rows}

    boss_targets: List[Dict[str, Any]] = []
    preset_steps: List[Dict[str, Any]] = []
    preset_step_index = 0
    paused_boss_modes: set = set()

    cfg = await get_or_create_config(account_id, engine)
    boss_targets = list(getattr(cfg, "boss_targets", None) or [])
    async with get_session(engine) as session:
        p_row = (
            await session.execute(
                select(BossPreset)
                .where(BossPreset.account_id == int(account_id), BossPreset.is_running == True)
                .limit(1)
            )
        ).scalar_one_or_none()
        if p_row is not None:
            preset_steps = list(getattr(p_row, "items", None) or [])
            preset_step_index = int(getattr(p_row, "current_step_index", 0) or 0)
        active_exec_rows = (
            await session.execute(
                select(ComboExecution.boss_id, ComboExecution.combo_mode, ComboExecution.status).where(
                    ComboExecution.account_id == int(account_id),
                    ComboExecution.date_msk == today_msk,
                    ComboExecution.status.in_(("in_progress", "paused_waiting_fix")),
                )
            )
        ).all()
        paused_boss_modes = {(int(b), str(cm).lower()) for b, cm, st in active_exec_rows if st == "paused_waiting_fix"}
        in_progress_boss_modes = {(int(b), str(cm).lower()) for b, cm, st in active_exec_rows if st == "in_progress"}

    rt = get_runtime(account_id)
    weapons_inv: Dict[str, int] = {}
    rubles_have: Optional[int] = None
    if rt and getattr(rt, "boss_api", None):
        try:
            w_state = await rt.boss_api.get_weapons()
            weapons_inv = _extract_weapons_inventory(w_state)
        except Exception:
            weapons_inv = {}

    from client.api.boss import CATEGORY_NAMES, _load_bosses_catalog, FALLBACK_BOSSES
    from client.api.combo import get_combo_supported_boss_ids, is_boss_combo_supported
    catalog = _load_bosses_catalog() or FALLBACK_BOSSES
    cat_by_id = {int(b["id"]): b for b in catalog if b.get("id") is not None}
    supported_ids = get_combo_supported_boss_ids()

    def _resolve_mode_with_source(bid: int) -> tuple[str, str]:
        if preset_steps:
            for st in preset_steps[max(0, preset_step_index):]:
                if not isinstance(st, dict):
                    continue
                try:
                    st_bid = int(st.get("bossId") if st.get("bossId") is not None else (st.get("boss_id") or 0))
                except (TypeError, ValueError):
                    continue
                if st_bid == bid:
                    return str(st.get("mode") or "avtoritetny").strip().lower(), "preset"
        for t in boss_targets:
            if not isinstance(t, dict) or not t.get("enabled", True):
                continue
            try:
                t_bid = int(t.get("bossId") if t.get("bossId") is not None else (t.get("boss_id") or t.get("id") or 0))
            except (TypeError, ValueError):
                continue
            if t_bid == bid:
                bm = resolve_auto_combo_battle_mode(bid, preset_steps=[], boss_targets=boss_targets)
                return bm, "auto_attack"
        return "avtoritetny", "default"

    def _calc_mode_status(bid: int, cmode: str, q_val: int, done_val: int) -> str:
        c_row = combos_by_key.get((bid, cmode))
        if q_val > 0 and done_val >= q_val:
            return "done"
        if (bid, cmode) in in_progress_boss_modes:
            return "in_progress"
        if (bid, cmode) in paused_boss_modes or (c_row and c_row.get("broken_at_step") is not None):
            return "paused_waiting_fix"
        if not c_row or not c_row.get("is_solved"):
            return "waiting_solution"
        seq = c_row.get("sequence") or []
        pc = calculate_personal_combo_cost(seq, {"weapons": weapons_inv, "melee_cooldowns": {}, "is_active_battle": False})
        miss_rub = int(pc.get("missing_weapons_rubles") or 0)
        max_rub = ac_cfg.get("max_rubles_per_combo")
        if miss_rub > 0 and not ac_cfg.get("allow_auto_buy_weapons", True):
            return "insufficient_resources"
        if max_rub is not None and miss_rub > int(max_rub):
            return "insufficient_resources"
        if rubles_have is not None and rubles_have < miss_rub:
            return "insufficient_resources"
        return "ready"

    targets_by_boss = {int(t.get("boss_id") or 0): t.get("quotas") or {} for t in (ac_cfg.get("targets") or []) if int(t.get("boss_id") or 0) > 0}

    items_out: List[Dict[str, Any]] = []
    for tgt in ac_cfg.get("targets") or []:
        bid = int(tgt.get("boss_id") or 0)
        if bid not in supported_ids:
            continue
        b_cat = cat_by_id.get(bid, {})
        b_name = b_cat.get("title") or b_cat.get("name") or f"Босс #{bid}"
        d_limit = int(b_cat.get("dailyLimit") or 7)
        battle_mode, mode_source = _resolve_mode_with_source(bid)
        quotas_status: Dict[str, Any] = {}
        for cmode in ("pacansky", "blotnoy", "avtoritetny"):
            q_val = max(0, int((tgt.get("quotas") or {}).get(cmode) or 0))
            if q_val <= 0:
                continue
            done_val = max(0, int(counts_map.get((bid, cmode), 0)))
            st = _calc_mode_status(bid, cmode, q_val, done_val)
            quotas_status[cmode] = {
                "quota": q_val,
                "done_today": done_val,
                "reserved": max(0, q_val - done_val),
                "status": st,
            }
        items_out.append({
            "boss_id": bid,
            "boss_name": b_name,
            "daily_limit": d_limit,
            "battle_mode": battle_mode,
            "resolved_battle_mode": battle_mode,
            "battle_mode_source": mode_source,
            "reserved_wins": int(reserved_by_boss.get(bid, 0)),
            "quotas": quotas_status,
        })

    bosses_out: List[Dict[str, Any]] = []
    sorted_cat = sorted(
        [b for b in catalog if b.get("id") is not None and is_boss_combo_supported(b)],
        key=lambda x: (int(x.get("categoryId") or 1), int(x.get("sortOrder") or 999), int(x.get("id") or 0)),
    )
    for b in sorted_cat:
        bid = int(b["id"])
        cat_id = int(b.get("categoryId") or 1)
        d_limit = int(b.get("dailyLimit") or 7)
        battle_mode, mode_source = _resolve_mode_with_source(bid)
        q_raw = targets_by_boss.get(bid) or {}
        quotas_map = {m: max(0, int(q_raw.get(m) or 0)) for m in ("pacansky", "blotnoy", "avtoritetny")}
        done_map = {m: max(0, int(counts_map.get((bid, m), 0))) for m in ("pacansky", "blotnoy", "avtoritetny")}
        mode_statuses = {m: _calc_mode_status(bid, m, quotas_map[m], done_map[m]) for m in ("pacansky", "blotnoy", "avtoritetny")}

        active_modes = [m for m in ("pacansky", "blotnoy", "avtoritetny") if quotas_map[m] > 0]
        if active_modes and all(done_map[m] >= quotas_map[m] for m in active_modes):
            overall_status = "done"
        elif any(mode_statuses[m] == "in_progress" for m in (active_modes or ("pacansky", "blotnoy", "avtoritetny"))):
            overall_status = "in_progress"
        elif any(mode_statuses[m] == "paused_waiting_fix" for m in active_modes):
            overall_status = "paused_waiting_fix"
        elif active_modes:
            if any(mode_statuses[m] == "ready" for m in active_modes):
                overall_status = "ready"
            elif any(mode_statuses[m] == "insufficient_resources" for m in active_modes):
                overall_status = "insufficient_resources"
            else:
                overall_status = "waiting_solution"
        else:
            overall_status = "idle"

        bosses_out.append({
            "boss_id": bid,
            "name": b.get("title") or b.get("name") or f"Босс #{bid}",
            "category_id": cat_id,
            "category": CATEGORY_NAMES.get(cat_id, "Боссы"),
            "daily_limit": d_limit,
            "resolved_battle_mode": battle_mode,
            "battle_mode_source": mode_source,
            "quotas": quotas_map,
            "done_today": done_map,
            "mode_statuses": mode_statuses,
            "status": overall_status,
            "reserved_wins": int(reserved_by_boss.get(bid, 0)),
        })

    return {
        "success": True,
        "day_msk": today_msk,
        **ac_cfg,
        "today_counts": {f"{bid}:{cm}": cnt for (bid, cm), cnt in counts_map.items()},
        "reserved_by_boss": {str(bid): cnt for bid, cnt in reserved_by_boss.items()},
        "items": items_out,
        "bosses": bosses_out,
    }


async def _require_auto_combo_feature(account_id: int) -> None:
    """Проверяет доступность бета-флага auto_combo для account_id (403 если выключен)."""
    from core.feature_flags import is_feature_enabled_for_account_id
    if not await is_feature_enabled_for_account_id("auto_combo", account_id, engine=get_engine()):
        raise HTTPException(status_code=403, detail="Функция Авто-комбо доступна только в бета-режиме")


@router.get("/combo/auto-settings")
async def get_combo_auto_settings(account_id: int = 1) -> Dict[str, Any]:
    """Возвращает per-account настройки Авто-комбо, прогресс по квотам и статусы готовности."""
    await _require_auto_combo_feature(account_id)
    return await _build_auto_combo_overview(account_id)


@router.post("/combo/auto-settings")
async def post_combo_auto_settings(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Валидирует и сохраняет per-account настройки Авто-комбо."""
    await _require_auto_combo_feature(account_id)
    from client.api.boss import _load_bosses_catalog, FALLBACK_BOSSES
    from client.api.combo import get_combo_supported_boss_ids
    from core.db.combo_repo import save_auto_combo_settings

    raw_targets = payload.get("targets")
    if raw_targets is not None and not isinstance(raw_targets, list):
        raise HTTPException(status_code=400, detail="targets должен быть списком")

    catalog = _load_bosses_catalog() or FALLBACK_BOSSES
    cat_limits = {int(b["id"]): int(b.get("dailyLimit") or 7) for b in catalog if b.get("id") is not None}
    supported_ids = get_combo_supported_boss_ids()

    raw_max_rub = payload.get("max_rubles_per_combo")
    if raw_max_rub is not None and str(raw_max_rub).strip() != "":
        try:
            if int(raw_max_rub) < 0:
                raise HTTPException(status_code=400, detail="max_rubles_per_combo не может быть отрицательным")
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Некорректный max_rubles_per_combo")

    sum_by_boss: Dict[int, int] = {}
    for tgt in (raw_targets or []):
        if not isinstance(tgt, dict):
            continue
        try:
            bid = int(tgt.get("boss_id") if tgt.get("boss_id") is not None else tgt.get("bossId"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Некорректный boss_id в targets")
        if bid not in supported_ids:
            raise HTTPException(status_code=400, detail=f"У босса #{bid} отсутствует механика комбо")
        quotas = tgt.get("quotas") or {}
        if not isinstance(quotas, dict):
            raise HTTPException(status_code=400, detail="quotas должен быть объектом")
        for cmode in ("pacansky", "blotnoy", "avtoritetny"):
            raw_q = quotas.get(cmode, 0)
            try:
                q_int = int(raw_q or 0)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"Некорректная квота {cmode} для босса #{bid}")
            if q_int < 0:
                raise HTTPException(status_code=400, detail=f"Квота {cmode} не может быть отрицательной")
            sum_by_boss[bid] = sum_by_boss.get(bid, 0) + q_int

        daily_limit = cat_limits.get(bid, 7)
        if sum_by_boss[bid] > daily_limit:
            raise HTTPException(
                status_code=400,
                detail=f"Сумма квот комбо для босса #{bid} ({sum_by_boss[bid]}) превышает дневной лимит ({daily_limit})",
            )

    engine = get_engine()
    await save_auto_combo_settings(engine, account_id, payload)
    _flight_cache.invalidate(f"boss_catalog_full:{account_id}", f"boss:{account_id}")
    return await _build_auto_combo_overview(account_id)

