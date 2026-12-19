import asyncio
from datetime import datetime, timedelta
import inspect
import json
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update

from client.api.raids import RaidsAPI
from core.database import get_engine, get_or_create_config, get_session, save_player_snapshot
from core.feature_flags import get_user_feature_snapshot, load_feature_flags_config
from core.ui_appearance import DEFAULT_UI_APPEARANCE, get_ui_appearance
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
    resolve_auth_principal,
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
    resolve_request_user_identity,
)

logger = logging.getLogger(__name__)
router = APIRouter()
public_subrouter = APIRouter()


def _get_seasonal_events_safe() -> Dict[str, Any]:
    """Возвращает текущее состояние сезонных событий без сетевых запросов."""
    try:
        from core.event_lifecycle import event_lifecycle_service

        return event_lifecycle_service.get_all_events_state()
    except Exception:
        return {}


async def _get_subscription_gate_safe(account_id: int, eng: Any) -> Dict[str, Any]:
    """Возвращает состояние подписочного гейта для GET /api/v1/state без лишних сетевых запросов."""
    try:
        from datetime import datetime, timedelta, timezone
        from core.channel_subscription import channel_subscription_service
        from core.database import get_account_by_id

        cfg = await channel_subscription_service.get_settings(db_engine=eng)
        acc = await get_account_by_id(int(account_id), engine=eng)
        targeted = channel_subscription_service.is_user_targeted(
            getattr(acc, "owner_tg_id", None) if acc is not None else None,
            account_id=int(account_id),
            settings_dict=cfg,
        )
        paused_at = getattr(acc, "subscription_paused_at", None) if acc is not None else None
        is_paused = bool(paused_at is not None) and targeted
        del_in_sec: Optional[int] = None
        if is_paused and paused_at is not None:
            p_aware = paused_at if paused_at.tzinfo is not None else paused_at.replace(tzinfo=timezone.utc)
            deadline = p_aware + timedelta(hours=int(cfg["grace_hours"]))
            del_in_sec = max(0, int((deadline - datetime.now(timezone.utc)).total_seconds()))
        return {
            "required": bool(targeted),
            "paused": is_paused,
            "channel_username": cfg["channel_username"],
            "channel_url": cfg["channel_url"],
            "delete_in_sec": del_in_sec,
        }
    except Exception:
        return {
            "required": False,
            "paused": False,
            "channel_username": "@obwak_channel",
            "channel_url": "https://t.me/obwak_channel",
            "delete_in_sec": None,
        }


@public_subrouter.get("/ui/appearance")
async def get_public_ui_appearance():
    """Публичный легкий эндпоинт глобальной сезонной темы оформления."""
    try:
        from bot.handlers import bot_context

        eng = getattr(bot_context, "db_engine", None) or get_engine()
        data = await get_ui_appearance(engine=eng)
    except Exception:
        data = dict(DEFAULT_UI_APPEARANCE)
    return JSONResponse(content=data, headers={"Cache-Control": "no-store"})

@router.get("/ping")
async def get_system_ping(account_id: int = 1) -> Dict[str, Any]:
    """
    Эндпоинт проверки работоспособности и реальной EWMA-задержки до игрового сервера.
    При холодном старте или простое > 60с делает один легкий замер под Lock.
    """
    from web.deps import get_ping_probe_lock

    p_api = getattr(get_runtime(account_id), "player_api", None)
    http_cli = getattr(p_api, "http", None) if p_api is not None else None
    stats = http_cli.get_ping_stats() if (http_cli is not None and hasattr(http_cli, "get_ping_stats")) else {}

    ewma = stats.get("ewma_ping_ms")
    age_sec = stats.get("age_sec")
    measured_fallback: Optional[int] = None
    if p_api is not None and (ewma is None or (age_sec is not None and age_sec > 60.0)):
        probe_lock = get_ping_probe_lock(account_id)
        async with probe_lock:
            stats = http_cli.get_ping_stats() if (http_cli is not None and hasattr(http_cli, "get_ping_stats")) else {}
            ewma = stats.get("ewma_ping_ms")
            age_sec = stats.get("age_sec")
            if ewma is None or (age_sec is not None and age_sec > 60.0):
                t0_probe = time.perf_counter()
                try:
                    await asyncio.wait_for(p_api.get_me(), timeout=3.0)
                    measured_fallback = max(1, int(round((time.perf_counter() - t0_probe) * 1000.0)))
                except Exception:
                    pass
                stats = http_cli.get_ping_stats() if (http_cli is not None and hasattr(http_cli, "get_ping_stats")) else {}

    final_ping = stats.get("ewma_ping_ms")
    if final_ping is None:
        final_ping = measured_fallback if measured_fallback is not None else 0

    return {
        "ok": True,
        "game_ping_ms": int(final_ping),
        "game_ping_last_ms": stats.get("last_ping_ms") if stats.get("last_ping_ms") is not None else int(final_ping),
        "game_ping_age_sec": stats.get("age_sec"),
        "server_ts": round(time.time(), 3),
        "timestamp": datetime.utcnow().isoformat() + "Z",
    }



async def _build_user_beta_context(request: Optional[Request], ver_info: Dict[str, Any]) -> Dict[str, Any]:
    await load_feature_flags_config()
    tg_username, tg_id = await resolve_request_user_identity(request)
    snap = get_user_feature_snapshot(tg_username=tg_username, tg_id=tg_id)
    is_beta = bool(snap.get("is_beta_tester", False))
    features = dict(snap.get("features") or {})
    raw_beta_build = int((ver_info or {}).get("beta_build") or 0)
    public_ver = str((ver_info or {}).get("version") or "3.0.0")
    beta_build = raw_beta_build if is_beta else 0
    effective_ui_version = f"{public_ver}-beta.{beta_build}" if (is_beta and beta_build > 0) else public_ver
    return {
        "is_beta_tester": is_beta,
        "features": features,
        "beta_build": beta_build,
        "effective_ui_version": effective_ui_version,
    }


@router.get("/state")
async def get_state(
    account_id: int = 1,
    force: bool = Query(False),
    is_admin: bool = Depends(is_admin_request),
    request: Request = None,
    response: Response = None,
) -> Dict[str, Any]:
    """Возвращает текущее состояние персонажа, конфиг, статус планировщика и счетчики уведомлений."""
    if response is not None:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "state", max_age_seconds=15.0, source_tag=tag)
        if warm is not None:
            cached = dict(warm.data)
            cached["is_admin"] = bool(is_admin)
            beta_ctx = await _build_user_beta_context(request, cached.get("app_version") or {})
            cached.update(beta_ctx)
            if isinstance(cached.get("app_version"), dict):
                cached["app_version"] = {**cached["app_version"], **beta_ctx}
            return cached

    rt = get_runtime(account_id)
    engine = rt.db_engine

    # Мягкая живая досинхронизация ресурсов и фишек покера при force=True или раз в 20с
    live_sync_entry = None if force else hub.get_slice(account_id, "state_live_sync", max_age_seconds=20.0, source_tag=tag)
    if live_sync_entry is None:
        hub.update_slice(account_id, "state_live_sync", {"ts": time.time()}, source_tag=tag)
        p_api = getattr(rt, "player_api", None)
        if p_api is not None and engine is not None and hasattr(p_api, "get_me"):
            try:
                me_data = await p_api.get_me()
                if isinstance(me_data, dict) and me_data:
                    await save_player_snapshot(engine, account_id, me_data)
            except Exception as me_err:
                logger.debug("Live player snapshot refresh in get_state skipped: %s", me_err)
        pk_api = getattr(rt, "poker_api", None)
        if pk_api is not None and hasattr(pk_api, "get_state"):
            try:
                pk_st = await pk_api.get_state()
                if isinstance(pk_st, dict) and "chips" in pk_st:
                    _update_game_resources_hub(
                        account_id,
                        {
                            "poker_chips": int(pk_st.get("chips") or 0),
                            "poker_level": int(pk_st.get("level") or 0),
                        },
                    )
            except Exception as pk_err:
                logger.debug("Live poker refresh in get_state skipped: %s", pk_err)

    acc_terms_at = None
    acc_terms_ver = None
    acc_obj = None
    cfg = await get_or_create_config(account_id, engine)
    async with get_session(engine) as session:
        acc_obj = (
            await session.execute(select(Account).where(Account.id == account_id))
        ).scalar_one_or_none()
        if acc_obj is not None:
            acc_terms_at = getattr(acc_obj, "terms_accepted_at", None)
            acc_terms_ver = getattr(acc_obj, "terms_version", None)

        # 1. Последний снимок игрока
        snap_stmt = select(PlayerSnapshot).where(PlayerSnapshot.account_id == account_id).order_by(PlayerSnapshot.id.desc()).limit(1)
        snap_res = await session.execute(snap_stmt)
        snapshot = snap_res.scalar_one_or_none()

        # 2. Счетчики уведомлений (единый источник правды)
        from core.drops.storage import compute_notification_counts
        counts = await compute_notification_counts(session, account_id)

    # Формирование ответа
    snap_data = None
    if snapshot:
        snap_energy = int(snapshot.energy or 0)
        snap_max_energy = int(snapshot.max_energy or 0)
        if snap_max_energy <= 0:
            prof_slice = hub.get_slice(account_id, "profile", max_age_seconds=3600.0, source_tag=tag)
            prof_obj = (prof_slice.data or {}).get("profile") if (prof_slice and isinstance(prof_slice.data, dict)) else None
            if isinstance(prof_obj, dict) and int(prof_obj.get("maxEnergy") or 0) > 0:
                snap_energy = int(prof_obj.get("energy") or 0)
                snap_max_energy = int(prof_obj.get("maxEnergy") or 0)
        snap_data = {
            "level": snapshot.level,
            "authority": snapshot.authority,
            "biceps": snapshot.biceps,
            "energy": snap_energy,
            "maxEnergy": snap_max_energy,
            "cigarettes": snapshot.cigarettes,
            "sugar": snapshot.sugar,
            "rubles": snapshot.rubles,
            "paper": snapshot.paper,
            "soap": snapshot.soap,
            "updatedAt": snapshot.created_at.isoformat() if snapshot.created_at else None,
        }

    from core.database import normalize_boss_targets

    def _parse_buy_keys_ids(raw_v: Any) -> List[int]:
        from client.api.boss import BossAPI
        allowed = set(BossAPI.BUYABLE_BOSS_KEYS_SPEC.keys())
        arr = []
        if isinstance(raw_v, str):
            try:
                parsed = json.loads(raw_v)
                if isinstance(parsed, list):
                    arr = parsed
            except Exception:
                arr = []
        elif isinstance(raw_v, list):
            arr = raw_v
        out: List[int] = []
        for x in arr:
            try:
                ix = int(x)
                if ix in allowed and ix not in out:
                    out.append(ix)
            except (TypeError, ValueError):
                pass
        return out

    cfg_data = {c.name: getattr(cfg, c.name) for c in BotConfig.__table__.columns}
    cfg_data["boss_targets"] = normalize_boss_targets(cfg.boss_targets or [])
    cfg_data["boss_auto_buy_keys_ids"] = _parse_buy_keys_ids(getattr(cfg, "boss_auto_buy_keys_ids", "[]"))
    cfg_data["config_updated_at"] = cfg.updated_at.isoformat() if getattr(cfg, "updated_at", None) else None
    cfg_data["auto_boss_enabled"] = bool(
        getattr(cfg, "auto_boss_enabled", False) or cfg.auto_boss_hits or cfg.auto_boss_summon
    )

    from core.database import is_night_mode_active, get_katala_guard_state
    from core.config import MSK_TZ
    from datetime import datetime as _dt
    night_active = is_night_mode_active(cfg)
    today_msk = _dt.now(MSK_TZ).strftime("%Y-%m-%d")
    katala_guard = await get_katala_guard_state(account_id=account_id, engine=engine)
    katala_guard["today_msk"] = today_msk
    katala_guard["played_today_msk"] = bool(katala_guard.get("last_free_day_msk") == today_msk)
    rt_cur = get_runtime(account_id)
    eff_is_paused = bool(getattr(cfg, "is_paused", False) or rt_cur.is_paused())
    scheduler_status = "paused" if eff_is_paused else "active"

    parcels_entry = hub.get_slice(account_id, "parcels_progress", max_age_seconds=90.0, source_tag=tag)
    parcels_progress = parcels_entry.data if parcels_entry else None
    if parcels_progress is None and getattr(get_runtime(account_id), "player_api", None) is not None and hasattr(get_runtime(account_id).player_api, "get_stew_status"):
        try:
            from client.api.player import PlayerAPI
            stew_raw = await get_runtime(account_id).player_api.get_stew_status()
            parcels_progress = PlayerAPI.parse_parcels_progress(stew_raw)
            if parcels_progress is not None:
                hub.update_slice(account_id, "parcels_progress", parcels_progress, source_tag=tag)
        except Exception as st_err:
            logger.debug("get_stew_status in get_state failed: %s", st_err)

    game_res_entry = hub.get_slice(account_id, "game_resources", max_age_seconds=300.0, source_tag=tag)
    game_res_data = game_res_entry.data if (game_res_entry and isinstance(game_res_entry.data, dict)) else {}

    resource_deltas = None
    if snap_data and int(snap_data.get("level") or 0) > 0:
        try:
            from core.database import compute_daily_resource_deltas
            delta_input = dict(snap_data)
            if isinstance(parcels_progress, dict) and "stew_count" in parcels_progress:
                delta_input["stew"] = parcels_progress["stew_count"]
                snap_data["stew"] = parcels_progress["stew_count"]
            prof_entry = hub.get_slice(account_id, "profile", max_age_seconds=300.0, source_tag=tag)
            prof_weapons = (prof_entry.data or {}).get("weapons") if (prof_entry and isinstance(prof_entry.data, dict)) else {}
            if isinstance(prof_weapons, dict):
                if prof_weapons.get("poisonCount") is not None:
                    delta_input["weapon_poison"] = prof_weapons["poisonCount"]
                if prof_weapons.get("gunshotCount") is not None:
                    delta_input["weapon_gunshot"] = prof_weapons["gunshotCount"]
                if prof_weapons.get("knifeCount") is not None:
                    delta_input["weapon_knife"] = prof_weapons["knifeCount"]
            for gr_k, dst_k in (
                ("fartovy_red", "match_red"),
                ("fartovy_green", "match_green"),
                ("wheel_blue_matches", "match_blue"),
                ("wheel_tickets", "wheel_tickets"),
                ("poker_chips", "poker_chips"),
            ):
                if game_res_data.get(gr_k) is not None:
                    delta_input[dst_k] = game_res_data[gr_k]
            resource_deltas = _finalize_resource_deltas(
                await compute_daily_resource_deltas(delta_input, engine=engine, account_id=account_id)
            )
        except Exception as rd_err:
            logger.debug("compute_daily_resource_deltas in get_state failed: %s", rd_err)

    from core.daily_stats import get_daily_friends_damage
    from bot.notifier import normalize_tg_notify_modules

    daily_fd = {"daily_friends_damage": 0, "daily_friends_damage_date_msk": ""}
    if engine:
        daily_fd = await get_daily_friends_damage(account_id, engine=engine)
    if isinstance(cfg_data, dict):
        cfg_data["tg_notify_modules"] = normalize_tg_notify_modules(cfg_data.get("tg_notify_modules"))

    from core.server_health import server_health_monitor
    from core.version import get_version_info, get_client_asset_version, get_frontend_hash
    from client.http_client import get_game_now_ts
    ver_info = get_version_info()
    asset_ver = get_client_asset_version()
    frontend_hash = get_frontend_hash()
    sync_meta = hub.get_domains_telemetry(account_id)
    from core.config import settings as _cfg_settings
    from core.status_guard_settings import get_global_status_guard_enabled
    from workers.status_guard_worker import (
        build_thoughts_payload,
        ensure_thoughts_pool_values,
        is_account_admin,
    )
    terms_ver = str(getattr(_cfg_settings, "CURRENT_TERMS_VERSION", "v1") or "v1")
    terms_required = bool(acc_terms_at is None)

    is_acc_adm = is_account_admin(acc_obj)
    guard_enabled = await get_global_status_guard_enabled(engine=engine)
    t_sig, t_full, t_changed = ensure_thoughts_pool_values(
        getattr(cfg, "thoughts_short_signature", None),
        getattr(cfg, "thoughts_full_phrase", None),
    )
    if t_changed and engine is not None:
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == account_id)
                .values(thoughts_short_signature=t_sig, thoughts_full_phrase=t_full)
            )
            await session.commit()
        cfg.thoughts_short_signature = t_sig
        cfg.thoughts_full_phrase = t_full
    thoughts_data = build_thoughts_payload(cfg, is_admin=is_acc_adm, guard_enabled=guard_enabled)

    payload = {
        "success": True,
        "server_now_ts": round(get_game_now_ts(), 3),
        "terms_required": terms_required,
        "terms_version": acc_terms_ver or terms_ver,
        "terms_accepted_at": acc_terms_at.isoformat() if acc_terms_at else None,
        "thoughts": thoughts_data,
        "asset_version": asset_ver,
        "frontend_hash": frontend_hash,
        "app_version": {
            "version": ver_info.get("version", "3.0.0"),
            "git_sha": ver_info.get("git_sha", ""),
            "deployed_at": ver_info.get("deployed_at", ""),
            "last_bump_type": ver_info.get("last_bump_type", "patch"),
            "summary": ver_info.get("summary", ""),
            "asset_version": asset_ver,
            "frontend_hash": frontend_hash,
            "beta_build": int(ver_info.get("beta_build") or 0),
        },
        "snapshot": snap_data,
        "daily_friends_damage": int(daily_fd.get("daily_friends_damage", 0)),
        "daily_friends_damage_date_msk": daily_fd.get("daily_friends_damage_date_msk", ""),
        "resource_deltas": resource_deltas,
        "parcels_progress": parcels_progress,
        "game_resources": game_res_entry.data if game_res_entry else None,
        "domain_revisions": sync_meta["domain_revisions"],
        "sync_meta": sync_meta,
        "config": cfg_data,
        "katala_guard": katala_guard,
        "maintenance": server_health_monitor.to_dict(),
        "seasonal_events": _get_seasonal_events_safe(),
        "subscription_gate": await _get_subscription_gate_safe(account_id, engine),
        "scheduler": {
            "is_paused": eff_is_paused,
            "status": scheduler_status,
            "night_mode_active": night_active,
        },
        "counts": counts,
    }
    hub.update_slice(account_id, "state", payload, source_tag=tag)
    beta_ctx = await _build_user_beta_context(request, ver_info)
    app_ver_out = {**payload["app_version"], **beta_ctx}
    return {**payload, "app_version": app_ver_out, **beta_ctx, "is_admin": bool(is_admin)}


@router.post("/auth/accept-terms")
async def accept_terms(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Фиксирует принятие пользовательского соглашения для текущего аккаунта."""
    from core.config import settings as _cfg_settings
    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not initialized")
    terms_ver = str(
        (payload or {}).get("version") or getattr(_cfg_settings, "CURRENT_TERMS_VERSION", "v1") or "v1"
    ).strip()[:32]
    now_dt = datetime.utcnow()
    from sqlalchemy import or_
    async with get_session(engine) as session:
        acc_row = (await session.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
        upd_res = await session.execute(
            update(Account)
            .where(
                Account.id == account_id,
                or_(
                    Account.terms_accepted_at.is_(None),
                    Account.terms_version.is_(None),
                    Account.terms_version != terms_ver,
                ),
            )
            .values(terms_accepted_at=now_dt, terms_version=terms_ver)
        )
        await session.commit()

    if int(getattr(upd_res, "rowcount", 0) or 0) == 1:
        try:
            from core.admin_observer import notify_terms_accepted
            notify_terms_accepted(
                account_id=int(account_id),
                tg_id=getattr(acc_row, "owner_tg_id", None) if acc_row is not None else None,
                username=getattr(acc_row, "owner_username", None) if acc_row is not None else None,
                version=terms_ver,
                nickname=getattr(acc_row, "nickname", None) if acc_row is not None else None,
                game_user_id=getattr(acc_row, "game_user_id", None) if acc_row is not None else None,
            )
        except Exception:
            pass

    hub = _get_hub(account_id)
    hub.invalidate_slice(account_id, "state")
    _flight_cache.invalidate("state", account_id=account_id)
    return {
        "success": True,
        "terms_required": False,
        "terms_version": terms_ver,
        "terms_accepted_at": now_dt.isoformat(),
    }


@router.get("/version")
async def get_app_version(request: Request) -> JSONResponse:
    """Текущая версия SemVer, метаданные сборки и история релизов из version.json."""
    from core.version import get_version_info, get_client_asset_version, get_frontend_hash

    info = dict(get_version_info() or {})
    principal = resolve_auth_principal(request)
    if inspect.isawaitable(principal):
        principal = await principal
    is_sup = bool(principal and getattr(principal, "is_superadmin", False))
    tg_username = getattr(principal, "tg_username", None) if principal else None
    tg_id = getattr(principal, "tg_id", None) if principal else None
    if tg_username is None and tg_id is None:
        tg_username, tg_id = await resolve_request_user_identity(request, principal=principal)

    await load_feature_flags_config()
    snap = get_user_feature_snapshot(tg_username=tg_username, tg_id=tg_id)
    is_beta = bool(snap.get("is_beta_tester", False))
    features = dict(snap.get("features") or {})

    raw_beta_build = int(info.get("beta_build") or 0)
    public_ver = str(info.get("version") or "3.0.0")
    beta_build = raw_beta_build if is_beta else 0
    effective_ui_version = f"{public_ver}-beta.{beta_build}" if (is_beta and beta_build > 0) else public_ver

    if not is_beta:
        info["beta_build"] = 0
        info["beta_updated_at"] = ""
        info["beta_updated_at_msk"] = "—"
        info["beta_note"] = ""
    else:
        info["beta_build"] = beta_build

    full_hist = list(info.get("history") or [])
    history_total = len(full_hist)
    history_truncated = False
    if not is_sup and history_total > 4:
        info["history"] = full_hist[:4]
        history_truncated = True
    info["history_truncated"] = history_truncated
    info["history_total"] = history_total
    return JSONResponse(
        content={
            "success": True,
            "asset_version": get_client_asset_version(),
            "frontend_hash": get_frontend_hash(),
            **info,
            "is_beta_tester": is_beta,
            "is_demo": bool(principal and getattr(principal, "is_demo", False)),
            "demo_expires_at": getattr(principal, "demo_expires_at", None) if principal else None,
            "features": features,
            "beta_build": beta_build,
            "effective_ui_version": effective_ui_version,
        },
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@router.get("/config")
async def get_bot_config(account_id: int = 1) -> Dict[str, Any]:
    """Получение текущей конфигурации BotConfig."""
    engine = get_runtime(account_id).db_engine
    if not engine:
        return {"success": False, "config": {}}
    from core.database import normalize_boss_targets

    cfg = await get_or_create_config(account_id, engine)
    cfg_dict = {c.name: getattr(cfg, c.name) for c in BotConfig.__table__.columns}
    cfg_dict["boss_targets"] = normalize_boss_targets(cfg.boss_targets or [])
    from client.api.boss import BossAPI as _BossAPI
    _raw_bk = getattr(cfg, "boss_auto_buy_keys_ids", "[]")
    try:
        _parsed_bk = json.loads(_raw_bk) if isinstance(_raw_bk, str) else (_raw_bk or [])
    except Exception:
        _parsed_bk = []
    cfg_dict["boss_auto_buy_keys_ids"] = [int(x) for x in _parsed_bk if str(x).isdigit() and int(x) in _BossAPI.BUYABLE_BOSS_KEYS_SPEC]
    from bot.notifier import normalize_tg_notify_modules
    from core.status_guard_settings import get_global_status_guard_enabled
    from workers.status_guard_worker import (
        build_thoughts_payload,
        ensure_thoughts_pool_values,
        is_account_admin,
    )
    cfg_dict["tg_notify_modules"] = normalize_tg_notify_modules(getattr(cfg, "tg_notify_modules", None))
    cfg_dict["config_updated_at"] = cfg.updated_at.isoformat() if getattr(cfg, "updated_at", None) else None

    async with get_session(engine) as session:
        acc_obj = (await session.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()
    guard_enabled = await get_global_status_guard_enabled(engine=engine)
    t_sig, t_full, t_changed = ensure_thoughts_pool_values(
        getattr(cfg, "thoughts_short_signature", None),
        getattr(cfg, "thoughts_full_phrase", None),
    )
    if t_changed:
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == account_id)
                .values(thoughts_short_signature=t_sig, thoughts_full_phrase=t_full)
            )
            await session.commit()
        cfg.thoughts_short_signature = t_sig
        cfg.thoughts_full_phrase = t_full
    thoughts_data = build_thoughts_payload(cfg, is_admin=is_account_admin(acc_obj), guard_enabled=guard_enabled)

    return {"success": True, "config": cfg_dict, "thoughts": thoughts_data}


@router.patch("/thoughts")
async def update_thoughts(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Сохраняет пользовательский текст мыслей (с учетом лимита 55 символов и флага guard_enabled) и применяет в игре."""
    rt = get_runtime(account_id)
    engine = rt.db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not initialized")

    from core.config import THOUGHTS_MAX_LEN
    from core.status_guard_settings import get_global_status_guard_enabled
    from workers.status_guard_worker import (
        build_thoughts_payload,
        ensure_thoughts_pool_values,
        get_user_thoughts_max_len,
        is_account_admin,
        strip_known_thought_suffix,
    )

    cfg = await get_or_create_config(account_id, engine)
    async with get_session(engine) as session:
        acc_obj = (await session.execute(select(Account).where(Account.id == account_id))).scalar_one_or_none()

    is_adm = is_account_admin(acc_obj)
    guard_enabled = await get_global_status_guard_enabled(engine=engine)
    sig, full_phrase, _ = ensure_thoughts_pool_values(
        getattr(cfg, "thoughts_short_signature", None),
        getattr(cfg, "thoughts_full_phrase", None),
    )
    raw_input = str(payload.get("custom_text") if payload.get("custom_text") is not None else "")
    clean = " ".join(raw_input.strip().split())
    if not guard_enabled:
        clipped = clean[:THOUGHTS_MAX_LEN].rstrip()
    else:
        if not is_adm:
            clean = strip_known_thought_suffix(clean, sig)
        max_user = get_user_thoughts_max_len(is_adm, sig)
        clipped = clean[:max_user].rstrip()

    async with get_session(engine) as session:
        await session.execute(
            update(BotConfig)
            .where(BotConfig.account_id == account_id)
            .values(
                thoughts_custom_text=clipped,
                thoughts_short_signature=sig,
                thoughts_full_phrase=full_phrase,
            )
        )
        await session.commit()

    cfg.thoughts_custom_text = clipped
    cfg.thoughts_short_signature = sig
    cfg.thoughts_full_phrase = full_phrase
    thoughts_data = build_thoughts_payload(cfg, is_admin=is_adm, guard_enabled=guard_enabled)

    apply_result: Dict[str, Any] = {"status": "saved"}
    sg_worker = getattr(rt, "status_guard_worker", None)
    if guard_enabled and sg_worker is not None and getattr(sg_worker, "player_api", None) is not None:
        try:
            apply_result = await sg_worker.run_cycle(force=False)
        except Exception as sg_err:
            apply_result = {"status": "deferred", "reason": str(sg_err)}
    elif not is_adm and getattr(rt, "player_api", None) is not None:
        try:
            p_api = rt.player_api
            if hasattr(p_api, "update_status_message"):
                res = await p_api.update_status_message(
                    thoughts_data["effective_preview"],
                    source="thoughts_patch",
                    account_id=account_id,
                )
                if isinstance(res, dict) and res.get("success") is False:
                    raise RuntimeError(res.get("message") or "Game rejected status update")
                now_ap = datetime.utcnow()
                async with get_session(engine) as session:
                    await session.execute(
                        update(BotConfig)
                        .where(BotConfig.account_id == account_id)
                        .values(
                            status_guard_last_observed=thoughts_data["effective_preview"][:128],
                            status_guard_last_enforced_at=now_ap,
                            thoughts_last_seen_text=thoughts_data["effective_preview"][:128],
                            thoughts_last_checked_at=now_ap,
                            thoughts_last_applied_at=now_ap,
                        )
                    )
                    await session.commit()
                apply_result = {"status": "ok", "enforced": True}
        except Exception as p_err:
            apply_result = {"status": "deferred", "reason": str(p_err)}

    hub = _get_hub(account_id)
    hub.invalidate_slice(account_id, "state")
    _flight_cache.invalidate("state", "config", account_id=account_id)
    return {"success": True, "thoughts": thoughts_data, "apply_status": apply_result}


@router.patch("/config")
async def update_config(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Живое обновление параметров BotConfig."""
    engine = get_runtime(account_id).db_engine

    allowed_fields = {
        "is_paused", "sleep_mode_enabled", "sleep_start_hour", "sleep_end_hour",
        "auto_toilet_paper", "auto_business", "auto_beard", "auto_podogrev",
        "auto_boss_enabled", "auto_boss_hits", "auto_boss_summon", "boss_auto_melee", "boss_allow_paid_weapons", "boss_targets",
        "boss_auto_buy_keys", "boss_auto_buy_keys_ids", "boss_auto_buy_min_rubles", "boss_auto_buy_min_paper",
        "auto_prison", "prison_target_id", "prison_prefer_night", "prison_min_energy",
        "auto_masters", "master_target_id", "auto_gifts", "auto_friends", "auto_events",
        "friend_accept_all", "friend_min_level", "friend_min_authority", "friend_min_biceps",
        "friend_min_talents", "friend_min_poison_damage", "friend_min_total_damage", "friend_auto_decline_below",
        "friend_require_obshak", "friend_min_obshak_type",
        "auto_kolsik", "kolsik_currency",
        "auto_friend_outreach", "friend_outreach_daily_limit", "friend_outreach_min_damage",
        "friend_outreach_max_damage", "friend_outreach_only_active", "raid_tg_channels",
        "friends_parser_tier", "friends_parser_min_authority", "friends_parser_max_authority",
        "friend_filter_mode", "auto_parse_news_raids", "auto_friend_cleanup",
        "friend_cleanup_inactive_days", "friend_cleanup_daily_limit", "friend_cleanup_trigger_threshold",
        "auto_podogrev_send", "auto_katala", "auto_biceps", "auto_spit_balanda", "auto_throw_yeast", "auto_monthly_tasks",
        "auto_poker_enabled", "auto_fartovy_enabled", "auto_zaruby_enabled", "auto_zaruby_tier",
        "auto_sled_enabled", "auto_sled_buy_sled", "sled_push_power",
        "tg_notifications_enabled", "tg_notify_modules",
    }

    updates = {k: v for k, v in payload.items() if k in allowed_fields}
    if not updates:
        raise HTTPException(status_code=400, detail="No valid fields to update")

    if "tg_notifications_enabled" in updates:
        updates["tg_notifications_enabled"] = bool(updates["tg_notifications_enabled"])
    if "tg_notify_modules" in updates:
        if not isinstance(updates["tg_notify_modules"], dict):
            raise HTTPException(status_code=400, detail="tg_notify_modules must be an object")
        from bot.notifier import normalize_tg_notify_modules
        updates["tg_notify_modules"] = normalize_tg_notify_modules(updates["tg_notify_modules"])

    if "friend_min_obshak_type" in updates:
        raw_ob = str(updates["friend_min_obshak_type"] or "pacan").strip().lower()
        updates["friend_min_obshak_type"] = raw_ob if raw_ob in ("pacan", "blat", "avtoritet", "vor") else "pacan"
    if "boss_targets" in updates:
        if not isinstance(updates["boss_targets"], list):
            raise HTTPException(status_code=400, detail="boss_targets must be a list")
        from core.database import normalize_boss_targets
        updates["boss_targets"] = normalize_boss_targets(updates["boss_targets"])

    if "boss_auto_buy_keys" in updates:
        updates["boss_auto_buy_keys"] = bool(updates["boss_auto_buy_keys"])

    if "boss_auto_buy_keys_ids" in updates:
        from client.api.boss import BossAPI as _BossAPI
        raw_ids = updates["boss_auto_buy_keys_ids"]
        if isinstance(raw_ids, str):
            try:
                raw_ids = json.loads(raw_ids)
            except Exception:
                raise HTTPException(status_code=400, detail="boss_auto_buy_keys_ids must be a list")
        if not isinstance(raw_ids, list):
            raise HTTPException(status_code=400, detail="boss_auto_buy_keys_ids must be a list")
        clean_ids: List[int] = []
        for x in raw_ids:
            try:
                ix = int(x)
            except (TypeError, ValueError):
                continue
            if ix in _BossAPI.BUYABLE_BOSS_KEYS_SPEC and ix not in clean_ids:
                clean_ids.append(ix)
        updates["boss_auto_buy_keys_ids"] = json.dumps(clean_ids)

    for _res_field in ("boss_auto_buy_min_rubles", "boss_auto_buy_min_paper"):
        if _res_field in updates:
            try:
                val_r = int(updates[_res_field])
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail=f"{_res_field} must be an integer")
            updates[_res_field] = max(0, val_r)

    if "auto_boss_enabled" in updates:
        is_enb = bool(updates["auto_boss_enabled"])
        updates["auto_boss_hits"] = is_enb
        updates["auto_boss_summon"] = is_enb

    if "sled_push_power" in updates:
        raw_sp = str(updates["sled_push_power"] or "").strip().lower()
        if raw_sp not in ("weak", "normal", "strong"):
            raise HTTPException(status_code=422, detail="sled_push_power must be 'weak', 'normal', or 'strong'")
        updates["sled_push_power"] = raw_sp
    if "auto_sled_enabled" in updates:
        updates["auto_sled_enabled"] = bool(updates["auto_sled_enabled"])
    if "auto_sled_buy_sled" in updates:
        updates["auto_sled_buy_sled"] = bool(updates["auto_sled_buy_sled"])

    if "kolsik_currency" in updates:
        val = str(updates["kolsik_currency"]).lower().strip()
        if val not in ("paper", "rubles"):
            raise HTTPException(status_code=400, detail="kolsik_currency must be 'paper' or 'rubles'")
        updates["kolsik_currency"] = val

    if "friend_outreach_daily_limit" in updates:
        try:
            val_lim = int(updates["friend_outreach_daily_limit"])
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="friend_outreach_daily_limit must be an integer")
        if not (1 <= val_lim <= 500):
            raise HTTPException(status_code=400, detail="friend_outreach_daily_limit must be between 1 and 500")
        updates["friend_outreach_daily_limit"] = val_lim

    if "raid_tg_channels" in updates:
        tg_ch = updates["raid_tg_channels"]
        if not isinstance(tg_ch, list) or len(tg_ch) > 10:
            raise HTTPException(status_code=400, detail="raid_tg_channels must be a list of at most 10 items")

    if "friend_filter_mode" in updates:
        m = str(updates["friend_filter_mode"]).lower().strip()
        if m not in ("and", "or"):
            raise HTTPException(status_code=400, detail="friend_filter_mode must be 'and' or 'or'")
        updates["friend_filter_mode"] = m

    if "friend_cleanup_inactive_days" in updates:
        try:
            val_inact = int(updates["friend_cleanup_inactive_days"])
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="friend_cleanup_inactive_days must be an integer")
        if not (1 <= val_inact <= 365):
            raise HTTPException(status_code=400, detail="friend_cleanup_inactive_days must be between 1 and 365")
        updates["friend_cleanup_inactive_days"] = val_inact

    if "friend_cleanup_daily_limit" in updates:
        try:
            val_lim = int(updates["friend_cleanup_daily_limit"])
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="friend_cleanup_daily_limit must be an integer")
        if not (1 <= val_lim <= 50):
            raise HTTPException(status_code=400, detail="friend_cleanup_daily_limit must be between 1 and 50")
        updates["friend_cleanup_daily_limit"] = val_lim

    if "friend_cleanup_trigger_threshold" in updates:
        try:
            val_trig = int(updates["friend_cleanup_trigger_threshold"])
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="friend_cleanup_trigger_threshold must be an integer")
        if val_trig < 0:
            raise HTTPException(status_code=400, detail="friend_cleanup_trigger_threshold must be >= 0")
        updates["friend_cleanup_trigger_threshold"] = val_trig

    if "auto_parse_news_raids" in updates:
        updates["auto_parse_news_raids"] = bool(updates["auto_parse_news_raids"])

    if "auto_friend_cleanup" in updates:
        updates["auto_friend_cleanup"] = bool(updates["auto_friend_cleanup"])

    if "boss_auto_melee" in updates:
        updates["boss_auto_melee"] = bool(updates["boss_auto_melee"])

    if "friends_parser_tier" in updates:
        tier_val = str(updates["friends_parser_tier"]).lower().strip()
        if tier_val not in ("accessible", "mid", "top", "custom"):
            raise HTTPException(status_code=400, detail="friends_parser_tier must be accessible, mid, top, or custom")
        updates["friends_parser_tier"] = tier_val

    for auth_k in ("friends_parser_min_authority", "friends_parser_max_authority"):
        if auth_k in updates:
            try:
                updates[auth_k] = max(0, int(updates[auth_k] or 0))
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail=f"{auth_k} must be a non-negative integer")

    from core.database import normalize_boss_targets, normalize_energy_target_flags

    # Проверка активности платной подписки при попытке включить бота (под флагом subscriptions_enforcement)
    if updates.get("is_paused") is False:
        from core.models import Account as _Account
        from core.subscription_enforcer import (
            SUBSCRIPTION_REQUIRED_MESSAGE,
            check_user_subscription_allowed,
        )
        async with get_session(engine) as _sub_sess:
            _acc_row = (
                await _sub_sess.execute(select(_Account).where(_Account.id == account_id))
            ).scalar_one_or_none()
        _owner_tg_id = getattr(_acc_row, "owner_tg_id", None) if _acc_row is not None else None
        _owner_username = getattr(_acc_row, "owner_username", None) if _acc_row is not None else None
        _allowed, _sub_reason = await check_user_subscription_allowed(
            _owner_tg_id,
            tg_username=_owner_username,
            engine=engine,
        )
        if not _allowed:
            raise HTTPException(
                status_code=403,
                detail=SUBSCRIPTION_REQUIRED_MESSAGE,
            )

    disabled_conflict_target: Optional[str] = None
    async with get_session(engine) as session:
        stmt = select(BotConfig).where(BotConfig.account_id == account_id)
        res = await session.execute(stmt)
        cfg = res.scalar_one_or_none()
        if not cfg:
            cfg = BotConfig(account_id=account_id)
            session.add(cfg)

        if "auto_prison" in updates or "auto_masters" in updates:
            prev_ap = bool(getattr(cfg, "auto_prison", False))
            prev_am = bool(getattr(cfg, "auto_masters", False))
            req_ap = bool(updates.get("auto_prison", prev_ap))
            req_am = bool(updates.get("auto_masters", prev_am))
            norm_ap, norm_am, disabled_conflict_target = normalize_energy_target_flags(
                req_ap, req_am, prev_auto_prison=prev_ap, prev_auto_masters=prev_am
            )
            updates["auto_prison"] = norm_ap
            updates["auto_masters"] = norm_am

        for k, v in updates.items():
            setattr(cfg, k, v)
        if any(k in updates for k in ("auto_friend_outreach", "friend_outreach_daily_limit", "friend_outreach_min_damage", "friend_outreach_max_damage")):
            from core.database import normalize_outreach_criteria
            crit = normalize_outreach_criteria(getattr(cfg, "outreach_criteria", None), cfg=cfg)
            if "auto_friend_outreach" in updates:
                crit["enabled"] = bool(updates["auto_friend_outreach"])
            if "friend_outreach_daily_limit" in updates:
                crit["daily_limit"] = int(updates["friend_outreach_daily_limit"])
            if "friend_outreach_min_damage" in updates:
                crit["min_damage"] = int(updates["friend_outreach_min_damage"])
            if "friend_outreach_max_damage" in updates:
                crit["max_damage"] = int(updates["friend_outreach_max_damage"])
            cfg.outreach_criteria = crit
        cfg.updated_at = datetime.utcnow()
        await session.commit()
        await session.refresh(cfg)
        cfg_dict = {k: getattr(cfg, k) for k in allowed_fields}
        cfg_dict["boss_targets"] = normalize_boss_targets(cfg_dict.get("boss_targets") or [])
        from client.api.boss import BossAPI as _BossAPI
        _raw_bk2 = cfg_dict.get("boss_auto_buy_keys_ids") or "[]"
        try:
            _parsed_bk2 = json.loads(_raw_bk2) if isinstance(_raw_bk2, str) else (_raw_bk2 or [])
        except Exception:
            _parsed_bk2 = []
        cfg_dict["boss_auto_buy_keys_ids"] = [int(x) for x in _parsed_bk2 if str(x).isdigit() and int(x) in _BossAPI.BUYABLE_BOSS_KEYS_SPEC]
        cfg_dict["config_updated_at"] = cfg.updated_at.isoformat() if cfg.updated_at else None
        if disabled_conflict_target:
            cfg_dict["disabled_conflict_target"] = disabled_conflict_target

    _flight_cache.invalidate("state", "config", account_id=account_id)

    hub = _get_hub(account_id)
    prison_cfg_keys = {
        "prison_target_id", "master_target_id", "prison_prefer_night", "auto_prison", "auto_masters",
    }
    if any(k in updates for k in prison_cfg_keys):
        _flight_cache.invalidate("prisons", account_id=account_id)
        hub.invalidate_slice(account_id, "prisons")
        hub.notify_mutation(account_id, "prisons_config_updated", extra_domains=["prisons"])

    boss_cfg_keys = {
        "boss_targets", "auto_boss_enabled", "auto_boss_hits",
        "auto_boss_summon", "boss_auto_melee", "boss_allow_paid_weapons",
        "boss_auto_buy_keys", "boss_auto_buy_keys_ids",
        "boss_auto_buy_min_rubles", "boss_auto_buy_min_paper",
    }
    if any(k in updates for k in boss_cfg_keys):
        hub.notify_mutation(account_id, "boss_config_updated", extra_domains=["boss"])
    boss_dom_rev = hub.get_domain_state(account_id, "boss").revision
    cfg_dict["boss_config_version"] = boss_dom_rev

    # Синхронизируем per-account состояние паузы в lifecycle_manager, рантайме, контроллере и StateHub при изменении is_paused
    from core.runtime_registry import get_lifecycle_manager
    rt_obj = get_runtime(account_id)
    ctrl_obj = getattr(rt_obj, "scheduler_controller", None)
    lifecycle_mgr = get_lifecycle_manager()
    want_paused = bool(getattr(cfg, "is_paused", False))
    if "is_paused" in updates:
        if want_paused:
            if lifecycle_mgr is not None and hasattr(lifecycle_mgr, "pause_account"):
                await lifecycle_mgr.pause_account(account_id)
            if hasattr(rt_obj, "pause"):
                rt_obj.pause()
            else:
                rt_obj._is_paused = True
            if ctrl_obj is not None and hasattr(ctrl_obj, "pause"):
                ctrl_obj.pause()
        else:
            if lifecycle_mgr is not None and hasattr(lifecycle_mgr, "resume_account"):
                await lifecycle_mgr.resume_account(account_id)
            if hasattr(rt_obj, "resume"):
                rt_obj.resume()
            else:
                rt_obj._is_paused = False
            if ctrl_obj is not None and hasattr(ctrl_obj, "resume"):
                ctrl_obj.resume()
        hub.invalidate_slice(account_id, "state")

    hub.update_slice(account_id, "config", cfg_dict, source_tag=_hub_source_tag(account_id))
    emit_domains = ["config", "state"] if "is_paused" in updates else ["config"]
    emit_patch: Dict[str, Any] = {"config": cfg_dict}
    if "is_paused" in updates:
        emit_patch["scheduler"] = {"is_paused": want_paused, "status": "paused" if want_paused else "active"}
    hub.emit_change(account_id, emit_domains, patch=emit_patch, reason="config_update")

    # Мгновенное пробуждение воркеров при активации авто-боссов, авто-рукопашной, тюрем или фильтров друзей
    if not getattr(cfg, "is_paused", False):
        ctrl = getattr(get_runtime(account_id), "scheduler_controller", None)
        should_wake_social_reqs = bool(
            updates.get("auto_friends")
            or any(k.startswith("friend_") for k in updates.keys())
        )
        should_wake_boss = bool(
            updates.get("auto_boss_enabled")
            or updates.get("auto_boss_summon")
            or updates.get("boss_auto_melee")
            or ("boss_targets" in updates and (cfg.auto_boss_enabled or cfg.auto_boss_summon or cfg.boss_auto_melee))
        )
        should_wake_prison = bool(
            updates.get("auto_prison")
            or updates.get("auto_masters")
            or (cfg.auto_prison and ("prison_target_id" in updates or "prison_prefer_night" in updates))
            or (cfg.auto_masters and "master_target_id" in updates)
        )
        should_wake_routine = bool(
            updates.get("auto_monthly_tasks")
            or updates.get("auto_business")
            or updates.get("auto_toilet_paper")
            or updates.get("auto_podogrev_send")
            or updates.get("auto_katala")
            or updates.get("auto_biceps")
            or updates.get("auto_spit_balanda")
            or updates.get("auto_throw_yeast")
        )
        if should_wake_boss:
            bw = getattr(get_runtime(account_id), "boss_worker", None)
            if bw is not None and hasattr(bw, "invalidate_daily_limit_cache"):
                bw.invalidate_daily_limit_cache()
            if updates.get("boss_auto_melee") and bw is not None:
                asyncio.create_task(bw.execute_ready_melee_hits(config=cfg))
                if updates.get("auto_boss_enabled") and ctrl is not None:
                    ctrl.trigger_boss_now(force_manual=False)
            elif ctrl is not None:
                ctrl.trigger_boss_now(force_manual=False)
            elif bw is not None:
                asyncio.create_task(bw.run_cycle())
        if should_wake_prison:
            if ctrl is not None:
                ctrl.trigger_prison_now()
            elif get_runtime(account_id).prison_worker is not None:
                asyncio.create_task(get_runtime(account_id).prison_worker.run_cycle())
        if updates.get("auto_friend_outreach"):
            ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
            if ow is not None:
                asyncio.create_task(ow.run_cycle())
        if updates.get("is_paused") is False and getattr(cfg, "status_guard_enabled", False):
            if ctrl is not None and hasattr(ctrl, "trigger_status_guard_now"):
                ctrl.trigger_status_guard_now()
            elif getattr(get_runtime(account_id), "status_guard_worker", None) is not None:
                asyncio.create_task(get_runtime(account_id).status_guard_worker.run_cycle())
        if should_wake_routine:
            if ctrl is not None and hasattr(ctrl, "trigger_routine_now"):
                ctrl.trigger_routine_now()
            elif get_runtime(account_id).routine_worker is not None:
                asyncio.create_task(get_runtime(account_id).routine_worker.run_cycle())
        if updates.get("auto_sled_enabled"):
            if ctrl is not None and hasattr(ctrl, "schedule_wakeup"):
                ctrl.schedule_wakeup("sled", datetime.utcnow())
            elif getattr(get_runtime(account_id), "sled_worker", None) is not None:
                asyncio.create_task(get_runtime(account_id).sled_worker.run_cycle())
        if should_wake_social_reqs:
            if ctrl is not None and hasattr(ctrl, "trigger_social_requests_now"):
                ctrl.trigger_social_requests_now()
            elif get_runtime(account_id).social_worker is not None:
                asyncio.create_task(get_runtime(account_id).social_worker.check_incoming_friend_requests())

    return {
        "success": True,
        "config": cfg_dict,
        "boss_config_version": boss_dom_rev,
        "config_updated_at": cfg_dict.get("config_updated_at"),
    }



@router.post("/actions/run-now")
async def run_actions_now(account_id: int = 1) -> Dict[str, Any]:
    """Запуск внеочередного цикла всех воркеров."""
    async def _run():
        try:
            if get_runtime(account_id).routine_worker:
                await get_runtime(account_id).routine_worker.run_cycle()
            if get_runtime(account_id).boss_worker:
                await get_runtime(account_id).boss_worker.run_cycle()
            if get_runtime(account_id).prison_worker:
                await get_runtime(account_id).prison_worker.run_cycle()
            if hasattr(get_runtime(account_id), "social_worker") and get_runtime(account_id).social_worker:
                await get_runtime(account_id).social_worker.run_cycle()
        except Exception as e:
            logger.error("Ошибка при внеочередном прогоне: %s", e)

    asyncio.create_task(_run())
    return {"success": True, "message": "Manual run initiated"}



@router.get("/server-health")
async def get_server_health() -> JSONResponse:
    """Текущее состояние доступности игрового сервера (online / maintenance)."""
    from core.server_health import server_health_monitor
    return JSONResponse(
        status_code=200,
        headers={"Cache-Control": "no-store"},
        content=server_health_monitor.to_dict(),
    )


@router.post("/server-health/check")
async def check_server_health_now() -> JSONResponse:
    """Внеочередная живая проверка доступности игрового сервера (кнопка 'Проверить снова')."""
    from core.server_health import server_health_monitor
    res = await server_health_monitor.probe_now(bypass_debounce=False)
    return JSONResponse(
        status_code=200,
        headers={"Cache-Control": "no-store"},
        content=res,
    )



@router.get("/workers/status")
async def get_workers_status(account_id: int = 1) -> Dict[str, Any]:
    """Диагностическая сводка по всем независимым real-time воркерам и свежести доменов StateHub."""
    ctrl = getattr(get_runtime(account_id), "scheduler_controller", None)
    statuses = dict(getattr(ctrl, "worker_status", {}) or {}) if ctrl else {}
    hub = _get_hub(account_id)
    sync_meta = hub.get_domains_telemetry(account_id)
    return {
        "success": True,
        "workers": statuses,
        "state_revision": sync_meta["state_revision"],
        "domain_revisions": sync_meta["domain_revisions"],
        "domains": sync_meta["domains"],
    }



async def refresh_hub_slice(account_id: int = 1, slice_name: str = "profile", force: bool = True) -> Any:
    """
    Обновляет срез в LiveStateHub под single-flight защитой.
    Вызывается фоновым SchedulerController и мутациями без дублирования запросов к игре.
    """
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)

    async def _do_refresh():
        from web.routers.bosses import get_boss_presets, get_live_boss
        from web.routers.prisons import get_live_prisons
        from web.routers.profile import (
            get_bauls,
            get_live_collections,
            get_live_profile,
            get_monthly_state,
            get_talents,
        )
        from web.routers.social import (
            get_active_players,
            get_friends_stats,
            get_friends_summary,
            get_friendship_requests,
        )

        if slice_name == "profile":
            return await get_live_profile(account_id=account_id, force=force)
        elif slice_name == "state":
            return await get_state(account_id=account_id, force=force)
        elif slice_name == "boss":
            return await get_live_boss(account_id=account_id, force=force)
        elif slice_name == "talents":
            return await get_talents(account_id=account_id)
        elif slice_name == "presets":
            res_p = await get_boss_presets(account_id=account_id)
            hub.update_slice(account_id, "presets", res_p, source_tag=tag)
            return res_p
        elif slice_name == "prisons":
            return await get_live_prisons(account_id=account_id, force=force)
        elif slice_name == "friends":
            return await get_friends_summary(account_id=account_id, force=force)
        elif slice_name == "friend_requests":
            return await get_friendship_requests(page=0, page_size=50, account_id=account_id, force=force)
        elif slice_name == "friends_stats":
            return await get_friends_stats(sort="damage_7d", limit=100, account_id=account_id, force=force)
        elif slice_name == "radar":
            return await get_active_players(
                source="all",
                minDamage=0,
                maxDamage=0,
                limit=50,
                excludeFriends=False,
                account_id=account_id,
                force=force,
            )
        elif slice_name == "collections":
            return await get_live_collections(user_id=None, account_id=account_id, force=force)
        elif slice_name == "monthly":
            return await get_monthly_state(account_id=account_id, force=force)
        elif slice_name == "bauls":
            return await get_bauls(account_id=account_id, force=force)
        elif slice_name == "routine":
            m_res = None
            b_res = None
            if get_runtime(account_id).social_api:
                try:
                    m_res = await get_monthly_state(account_id=account_id, force=force)
                except Exception:
                    pass
            if get_runtime(account_id).player_api:
                try:
                    b_res = await get_bauls(account_id=account_id, force=force)
                except Exception:
                    pass
            bundle = {"monthly": m_res, "bauls": b_res}
            hub.update_slice(account_id, "routine", bundle, source_tag=tag)
            return bundle
        return None

    try:
        return await hub.run_single_flight(f"refresh:{account_id}:{slice_name}", _do_refresh)
    except HTTPException:
        return None
    except Exception as e:
        logger.debug("refresh_hub_slice('%s') error: %s", slice_name, e)
        return None


def _parse_client_versions(versions_raw: Optional[str]) -> Dict[str, int]:
    if not versions_raw:
        return {}
    raw = versions_raw.strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return {str(k): int(v or 0) for k, v in obj.items()}
        except Exception:
            return {}
    parsed: Dict[str, int] = {}
    for pair in raw.split(","):
        if ":" in pair:
            k, v = pair.split(":", 1)
            k = k.strip()
            if k:
                try:
                    parsed[k] = int(v.strip() or 0)
                except ValueError:
                    pass
    return parsed


@router.get("/live/delta")
async def get_live_delta(
    versions: Optional[str] = Query(None, description="JSON map or comma-separated slice:version"),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Fallback-эндпоинт: возвращает только срезы, чья version новее версии клиента."""
    hub = _get_hub(account_id)
    parsed_versions = _parse_client_versions(versions)
    delta = hub.get_delta(account_id, parsed_versions)
    return {"success": True, **delta}


@router.post("/live/ticket")
async def create_live_stream_ticket(request: Request = None) -> Dict[str, Any]:
    """Выпускает одноразовый короткоживущий тикет для безопасного подключения SSE без ?token= в URL."""
    principal = getattr(request.state, "principal", None) if request is not None else None
    effective_acc_id = int(principal.account_id) if (principal and principal.account_id is not None) else 1
    is_sup = bool(principal.is_superadmin) if principal is not None else True
    is_demo = bool(getattr(principal, "is_demo", False)) if principal is not None else False
    tg_id = getattr(principal, "tg_id", None) if principal is not None else None
    return {
        "ok": True,
        "ticket": issue_live_ticket(
            ttl_sec=60.0,
            account_id=effective_acc_id,
            is_superadmin=is_sup,
            is_demo=is_demo,
            tg_id=tg_id,
        ),
        "ttl_sec": 60,
        "account_id": effective_acc_id,
    }


@public_subrouter.get("/live/stream", dependencies=[Depends(verify_live_stream_auth)])
async def stream_live_state(
    request: Request,
    account_id: Optional[int] = Query(None),
    once: bool = Query(False),
) -> StreamingResponse:
    """
    Поток Server-Sent Events (SSE) для мгновенной синхронизации всех вкладок UI без мерцаний:
    - Немедленно отправляет event: snapshot со всеми прогретыми срезами.
    - Пушит event: slice_update при реальном изменении содержимого любого среза.
    - Шлет `: ping` каждые 25 секунд для удержания соединения за reverse-proxy.
    """
    principal = getattr(request.state, "principal", None)
    sse_info = getattr(request.state, "sse_ticket_info", None)
    if sse_info is not None:
        allowed_acc_id = int(sse_info["account_id"])
        is_sup = bool(sse_info["is_superadmin"])
    elif principal is not None:
        allowed_acc_id = int(principal.account_id or 1)
        is_sup = bool(principal.is_superadmin)
    else:
        allowed_acc_id = 1
        is_sup = True

    if account_id is None:
        effective_account_id = allowed_acc_id
    else:
        if not is_sup and int(account_id) != allowed_acc_id:
            raise HTTPException(status_code=403, detail="Forbidden: Cross-tenant SSE stream access denied")
        effective_account_id = int(account_id)

    hub = _get_hub(effective_account_id)

    # Если хаб ещё пустой, запускаем неблокирующий фоновый прогрев
    if not hub.get_versions(effective_account_id):
        ctrl = getattr(get_runtime(effective_account_id), "scheduler_controller", None)
        if ctrl is not None:
            try:
                asyncio.create_task(ctrl.warmup_all())
            except RuntimeError:
                pass

    async def event_generator():
        q = hub.subscribe(effective_account_id)
        idle_ticks = 0
        is_demo_stream = bool(getattr(principal, "is_demo", False) and getattr(principal, "tg_id", None))
        last_demo_check_mono = time.monotonic()
        try:
            snap = hub.get_snapshot(effective_account_id)
            yield f"event: snapshot\ndata: {json.dumps(snap, ensure_ascii=False, default=str)}\n\n"
            if once or hub.is_shutting_down:
                return

            while not hub.is_shutting_down:
                if await request.is_disconnected():
                    break
                if is_demo_stream and (time.monotonic() - last_demo_check_mono) >= 15.0:
                    last_demo_check_mono = time.monotonic()
                    try:
                        from core.demo_access import get_active_demo_grant
                        active_grant = await get_active_demo_grant(int(principal.tg_id))
                    except Exception:
                        active_grant = None
                    if active_grant is None:
                        yield f"event: demo_expired\ndata: {json.dumps({'reason': 'demo_revoked_or_expired'})}\n\n"
                        break
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=2.0)
                    if evt is None or hub.is_shutting_down:
                        break
                    idle_ticks = 0
                    evt_type = evt.get("type", "slice_update")
                    yield f"event: {evt_type}\ndata: {json.dumps(evt, ensure_ascii=False, default=str)}\n\n"
                except asyncio.TimeoutError:
                    idle_ticks += 1
                    if idle_ticks >= 12:
                        idle_ticks = 0
                        yield ": ping\n\n"
        except (asyncio.CancelledError, GeneratorExit):
            return
        finally:
            hub.unsubscribe(effective_account_id, q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ==============================================================================
# ADMIN STATUS GUARD (Авто-контроль мысли персонажа)
# ==============================================================================

class StatusGuardUpdatePayload(BaseModel):
    enabled: Optional[bool] = None
    text: Optional[str] = None
    interval_minutes: Optional[int] = None
    intervalMinutes: Optional[int] = None


class StatusGuardApplyPayload(BaseModel):
    text: Optional[str] = None
