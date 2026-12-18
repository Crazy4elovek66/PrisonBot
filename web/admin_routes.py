import asyncio
import hmac
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update

from bot.handlers import bot_context
from core.admin_logs import admin_log_buffer
from core.admin_telemetry import (
    collect_admin_stats,
    collect_global_candidates_summary,
    collect_system_telemetry,
)
from core.config import settings
from core.database import (
    compact_database,
    get_engine,
    get_game_guard_state,
    get_katala_guard_state,
    get_or_create_config,
    get_session,
    is_module_admin_enabled,
    is_night_mode_active,
    log_admin_action,
    prune_old_notifications,
    prune_old_records,
    reset_game_guard,
    reset_katala_rubles_guard,
)
from core.models import Account, ActionLog, AdminAuditLog, BotConfig, Notification, SessionData
from core.module_registry import module_registry
from core.version import get_version_info
from web.auth import (
    ADMIN_SESSION_COOKIE_NAME,
    ADMIN_SESSION_TTL_SEC,
    admin_login_rate_limiter,
    create_admin_session_cookie,
    get_admin_actor,
    get_client_ip,
    is_admin_token_allowed,
    require_admin,
)

logger = logging.getLogger(__name__)

admin_auth_router = APIRouter(prefix="/api/v1/admin/auth", tags=["admin-auth"])
admin_router = APIRouter(
    prefix="/api/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


class AdminLoginPayload(BaseModel):
    token: str = ""


class MasterSwitchPayload(BaseModel):
    paused: bool


class ModuleTogglePayload(BaseModel):
    enabled: bool


class ModuleIntervalPayload(BaseModel):
    intervalMinutes: Optional[int] = None
    interval_minutes: Optional[int] = None


class StatusGuardUpdatePayload(BaseModel):
    enabled: Optional[bool] = None
    text: Optional[str] = None
    interval_minutes: Optional[int] = None
    intervalMinutes: Optional[int] = None


class StatusGuardApplyPayload(BaseModel):
    text: Optional[str] = None


class UiAppearanceUpdatePayload(BaseModel):
    season: Literal["none", "winter"]
    winter_snow: Optional[bool] = None
    winter_garland: Optional[bool] = None


class FeatureFlagStagePayload(BaseModel):
    stage: Optional[str] = None


class BetaTestersUpdatePayload(BaseModel):
    testers: Optional[List[str]] = None
    add: Optional[str] = None
    remove: Optional[str] = None


def _get_engine():
    return getattr(bot_context, "db_engine", None) or get_engine()


def _clean_status_guard_text(raw: str) -> str:
    return re.sub(r"<.*?>", "", str(raw or "")).replace("\r", " ").replace("\n", " ").strip()


def _resolve_observed_status(cfg: Optional[BotConfig]) -> Optional[str]:
    """Единый источник актуальной наблюдаемой мысли персонажа для верхнего блока и таблицы /admin."""
    if cfg is None:
        return None
    seen = getattr(cfg, "thoughts_last_seen_text", None)
    if seen is not None:
        return str(seen)
    obs = getattr(cfg, "status_guard_last_observed", None)
    if obs is not None and str(obs) != "":
        return str(obs)
    return None


def _serialize_status_guard(cfg: BotConfig) -> Dict[str, Any]:
    from client.api.player import MAX_STATUS_MESSAGE_LENGTH

    observed = _resolve_observed_status(cfg)
    last_enforced = getattr(cfg, "thoughts_last_applied_at", None) or getattr(cfg, "status_guard_last_enforced_at", None)
    last_checked = getattr(cfg, "thoughts_last_checked_at", None)
    return {
        "enabled": bool(getattr(cfg, "status_guard_enabled", False)),
        "text": str(getattr(cfg, "status_guard_text", "") or ""),
        "intervalMinutes": int(getattr(cfg, "status_guard_interval_minutes", 3) or 3),
        "lastObserved": observed if observed is not None else "",
        "last_observed": observed,
        "lastEnforcedAt": (last_enforced.isoformat() + "Z") if last_enforced else None,
        "lastCheckedAt": (last_checked.isoformat() + "Z") if last_checked else None,
        "maxLength": MAX_STATUS_MESSAGE_LENGTH,
    }


async def _resolve_admin_account(engine: Any, requested_account_id: int = 1) -> tuple[int, Optional[Account]]:
    """Находит единственный админский аккаунт (по requested_account_id или по is_account_admin / owner_tg_id)."""
    from workers.status_guard_worker import is_account_admin

    req_id = int(requested_account_id or 1)
    async with get_session(engine) as session:
        req_acc = (await session.execute(select(Account).where(Account.id == req_id))).scalar_one_or_none()
        if req_acc is not None and is_account_admin(req_acc):
            return int(req_acc.id), req_acc

        all_accs = (await session.execute(select(Account).order_by(Account.id.asc()))).scalars().all()
        admin_accs = [a for a in all_accs if is_account_admin(a)]
        if admin_accs:
            # Приоритет аккаунту владельца 437225657, иначе первый по id
            for a in admin_accs:
                try:
                    if a.owner_tg_id is not None and int(a.owner_tg_id) == 437225657:
                        return int(a.id), a
                except (TypeError, ValueError):
                    pass
            return int(admin_accs[0].id), admin_accs[0]
    return req_id, req_acc


def _get_account_player_api(account_id: int) -> Any:
    try:
        from core.runtime_registry import runtime_registry
        rt = runtime_registry.get(account_id)
        if rt is not None and getattr(rt, "player_api", None) is not None:
            return rt.player_api
    except Exception:
        pass
    return getattr(bot_context, "player_api", None)


def _get_account_sg_worker(account_id: int) -> Any:
    try:
        from core.runtime_registry import runtime_registry
        rt = runtime_registry.get(account_id)
        if rt is not None and getattr(rt, "status_guard_worker", None) is not None:
            return rt.status_guard_worker
    except Exception:
        pass
    return getattr(bot_context, "status_guard_worker", None)


def _update_state_hub_status(account_id: int, status_text: str) -> None:
    """Обновляет срез profile в StateHub (если есть в памяти), чтобы профиль и /admin сразу видели новый текст."""
    hubs = []
    try:
        from core.runtime_registry import runtime_registry
        rt = runtime_registry.get(account_id)
        if rt is not None and getattr(rt, "state_hub", None) is not None:
            hubs.append(rt.state_hub)
    except Exception:
        pass
    ctx_hub = getattr(bot_context, "state_hub", None)
    if ctx_hub is not None and ctx_hub not in hubs:
        hubs.append(ctx_hub)
    try:
        from core.state_hub import state_hub as global_hub
        if global_hub is not None and global_hub not in hubs:
            hubs.append(global_hub)
    except Exception:
        pass

    for hub in hubs:
        try:
            if hasattr(hub, "get_slice"):
                sl = hub.get_slice(account_id, "profile")
                if sl is not None and isinstance(sl.data, dict):
                    sl.data["statusMessage"] = status_text
        except Exception:
            pass
    _notify_hub(account_id, "player_updated", ["player", "state"])


def _invalidate_web_cache(account_id: Optional[int] = None) -> None:
    try:
        from web.routes import _flight_cache
        _flight_cache.invalidate("state", "config", account_id=account_id)
    except Exception:
        pass


def _notify_hub(account_id: int, reason: str, domains: Optional[List[str]] = None) -> None:
    try:
        from core.state_hub import state_hub
        hub = getattr(bot_context, "state_hub", None) or state_hub
        if hasattr(hub, "notify_mutation"):
            hub.notify_mutation(account_id, reason, extra_domains=domains or ["state"])
    except Exception:
        pass


async def _collect_guards_snapshot(account_id: int, engine: Any) -> List[Dict[str, Any]]:
    guards: List[Dict[str, Any]] = []

    # 1. Server health monitor
    shm = getattr(bot_context, "server_health", None)
    if shm is None:
        try:
            from core.server_health import server_health_monitor
            shm = server_health_monitor
        except Exception:
            shm = None
    is_maint = bool(shm and getattr(shm, "is_maintenance", False))
    err_streak = int(getattr(shm, "_consecutive_failures", 0) or 0) if shm else 0
    maint_reason = str(getattr(shm, "maintenance_reason", "") or "") if shm else ""
    guards.append({
        "key": "server_health",
        "title": "Игровой сервер",
        "status": "tripped" if is_maint else "ok",
        "reason": maint_reason if is_maint else "Соединение с игровым сервером в норме",
        "details": {"maintenance": is_maint, "consecutive_failures": err_streak},
        "can_reset": is_maint,
    })

    # 2. Katala guard
    k_state = await get_katala_guard_state(account_id, engine)
    k_tripped = bool(k_state.get("rubles_guard_tripped"))
    guards.append({
        "key": "katala_guard",
        "title": "Защита Каталы (рубли)",
        "status": "tripped" if k_tripped else "ok",
        "reason": str(k_state.get("guard_reason") or "Защита активна") if k_tripped else "Лимит не срабатывал",
        "details": {
            "last_free_day_msk": k_state.get("last_free_day_msk"),
            "tripped_at": k_state.get("tripped_at"),
        },
        "can_reset": k_tripped,
    })

    # 3. Game guards (poker, fartovy, wheel)
    game_titles = {
        "poker": "Покер (GameGuard)",
        "fartovy": "Фартовый (GameGuard)",
        "wheel": "Колесо (GameGuard)",
    }
    for g_key, g_title in game_titles.items():
        gs = await get_game_guard_state(account_id, g_key, engine)
        g_tripped = bool(gs.get("guard_tripped"))
        guards.append({
            "key": f"game_guard_{g_key}",
            "title": g_title,
            "status": "tripped" if g_tripped else "ok",
            "reason": str(gs.get("guard_reason") or "Защита сработала") if g_tripped else "Сбоев нет",
            "details": {"tripped_at": gs.get("tripped_at")},
            "can_reset": g_tripped,
        })

    # 4. Boss buy blocklist
    cfg = await get_or_create_config(account_id, engine)
    raw_bl = getattr(cfg, "boss_buy_blocklist", None) or {}
    if not isinstance(raw_bl, dict):
        raw_bl = {}
    blocked_map = raw_bl.get("blocked") if isinstance(raw_bl.get("blocked"), dict) else (
        {} if "date_msk" in raw_bl else raw_bl
    )
    from client.api.boss import FALLBACK_BOSSES, _load_bosses_catalog
    from core.admin_snapshot import sanitize_guard_reason, translate_boss_mode_ru
    boss_names_map = {int(b["id"]): str(b.get("name") or f"Босс #{b['id']}") for b in (_load_bosses_catalog() or FALLBACK_BOSSES) if b.get("id") is not None}
    blocked_items: List[Dict[str, Any]] = []
    for bk, bv in blocked_map.items():
        parts = str(bk).split(":", 1)
        try:
            bid_val = int(parts[0])
        except (TypeError, ValueError):
            bid_val = 0
        mode_val = parts[1] if len(parts) > 1 else ""
        info_v = bv if isinstance(bv, dict) else {"reason": str(bv)}
        blocked_items.append({
            "boss_id": bid_val,
            "boss_name": str(info_v.get("boss_name") or boss_names_map.get(bid_val) or f"Босс #{bid_val}"),
            "mode": mode_val,
            "mode_label": translate_boss_mode_ru(mode_val),
            "account_id": int(account_id),
            "reason": sanitize_guard_reason(str(info_v.get("reason") or "blocked")),
            "blocked_at": info_v.get("at"),
        })
    bl_count = len(blocked_items)
    guards.append({
        "key": "boss_buy_blocklist",
        "title": "Блок-лист докупки ключей",
        "status": "tripped" if bl_count > 0 else "ok",
        "reason": f"Заблокировано боссов: {bl_count}" if bl_count > 0 else "Блок-лист пуст",
        "details": {"blocked_bosses": raw_bl, "blocked_items": blocked_items},
        "can_reset": bl_count > 0,
    })

    # 5. StatusGuard cooldown
    sg_worker = getattr(bot_context, "status_guard_worker", None)
    sg_cd_until = float(getattr(sg_worker, "_cooldown_until", 0.0) or 0.0) if sg_worker else 0.0
    sg_rem = max(0, int(round(sg_cd_until - time.monotonic())))
    guards.append({
        "key": "status_guard_cooldown",
        "title": "Кулдаун StatusGuard",
        "status": "cooldown" if sg_rem > 0 else "ok",
        "reason": f"Пауза после ошибки: {sg_rem} сек." if sg_rem > 0 else "Кулдаун не активен",
        "details": {"remaining_sec": sg_rem},
        "can_reset": sg_rem > 0,
    })

    # 6. Friend outreach guard
    fo_worker = getattr(bot_context, "friend_outreach_worker", None)
    fo_cd_until = float(getattr(fo_worker, "_cooldown_until", 0.0) or 0.0) if fo_worker else 0.0
    fo_rem = max(0, int(round(fo_cd_until - time.monotonic())))
    guards.append({
        "key": "friend_outreach_guard",
        "title": "Ограничитель рассылки друзей",
        "status": "cooldown" if fo_rem > 0 else "ok",
        "reason": f"Активен кулдаун: {fo_rem} сек." if fo_rem > 0 else "Ограничений нет",
        "details": {"remaining_sec": fo_rem},
        "can_reset": fo_rem > 0,
    })

    return guards


# ============================================================================
# AUTH ENDPOINTS (/api/v1/admin/auth/*)
# ============================================================================

def _resolve_admin_cookie_path(request: Request) -> str:
    """Narrows the admin cookie path to /api/v1/admin (respecting reverse-proxy prefix)."""
    from urllib.parse import urlparse

    fwd_prefix = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    if fwd_prefix.startswith("/"):
        return f"{fwd_prefix}/api/v1/admin"

    pub_url = str(getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
    if pub_url:
        pub_path = urlparse(pub_url).path.rstrip("/")
        if pub_path and pub_path != "/":
            return f"{pub_path}/api/v1/admin"

    referer = (request.headers.get("referer") or "").strip()
    if referer:
        ref_path = urlparse(referer).path
        idx = ref_path.rfind("/admin")
        if idx > 0:
            return f"{ref_path[:idx].rstrip('/')}/api/v1/admin"

    return "/api/v1/admin"


@admin_auth_router.post("/login")
async def admin_login(payload: AdminLoginPayload, request: Request, response: Response) -> Dict[str, Any]:
    ip = get_client_ip(request)
    allowed, retry_after = admin_login_rate_limiter.check_allowed(ip)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Слишком много неудачных попыток входа. Повторите через {retry_after} сек.",
            headers={"Retry-After": str(retry_after)},
        )

    if not is_admin_token_allowed():
        logger.error("Admin login blocked: WEB_ADMIN_TOKEN is default/empty while DEBUG=False")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Вход в админ-панель отключен: задайте надежный WEB_ADMIN_TOKEN в .env",
        )

    expected = str(settings.WEB_ADMIN_TOKEN or "").strip()
    provided = str(payload.token or "").strip()
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        still_ok, ra = admin_login_rate_limiter.record_failure(ip)
        if not still_ok:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Слишком много неудачных попыток входа. Повторите через {ra} сек.",
                headers={"Retry-After": str(ra)},
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Неверный ключ администратора",
        )

    admin_login_rate_limiter.reset(ip)
    cookie_val = create_admin_session_cookie(ADMIN_SESSION_TTL_SEC)
    cookie_path = _resolve_admin_cookie_path(request)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    host_name = str(request.url.hostname or "").lower()
    is_local_http = host_name in ("localhost", "127.0.0.1", "testserver", "test")
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        value=cookie_val,
        max_age=ADMIN_SESSION_TTL_SEC,
        path=cookie_path,
        httponly=True,
        samesite="strict",
        secure=bool(is_https or (not getattr(settings, "DEBUG", False) and not is_local_http)),
    )
    if cookie_path != "/":
        response.delete_cookie(key=ADMIN_SESSION_COOKIE_NAME, path="/")
    try:
        await log_admin_action(_get_engine(), 1, "cookie_admin", "login", target="admin_session", ip_address=ip)
    except Exception as exc:
        logger.debug("Audit log login failed: %s", exc)
    return {"success": True, "authenticated": True, "actor": "cookie_admin"}


@admin_auth_router.post("/logout")
async def admin_logout(request: Request, response: Response) -> Dict[str, Any]:
    actor = await get_admin_actor(request=request)
    ip = get_client_ip(request)
    cookie_path = _resolve_admin_cookie_path(request)
    response.delete_cookie(key=ADMIN_SESSION_COOKIE_NAME, path=cookie_path)
    if cookie_path != "/":
        response.delete_cookie(key=ADMIN_SESSION_COOKIE_NAME, path="/")
    if actor:
        try:
            await log_admin_action(_get_engine(), 1, actor, "logout", target="admin_session", ip_address=ip)
        except Exception as exc:
            logger.debug("Audit log logout failed: %s", exc)
    return {"success": True}


@admin_auth_router.get("/me")
async def admin_me(request: Request) -> Dict[str, Any]:
    actor = await get_admin_actor(
        request=request,
        x_telegram_init_data=request.headers.get("X-Telegram-Init-Data"),
        x_admin_token=request.headers.get("X-Admin-Token"),
    )
    if not actor:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Admin session required",
        )
    return {"success": True, "authenticated": True, "actor": actor}


# ============================================================================
# OVERVIEW & MASTER SWITCH
# ============================================================================

_GLOBAL_CANDIDATES_CACHE_TTL_SEC = 6.0
_global_candidates_cache_ts: float = 0.0
_global_candidates_cache_val: Optional[Dict[str, int]] = None
_global_candidates_cache_engine_id: Optional[int] = None


def _invalidate_admin_overview_cache() -> None:
    global _global_candidates_cache_ts, _global_candidates_cache_val, _global_candidates_cache_engine_id
    _global_candidates_cache_ts = 0.0
    _global_candidates_cache_val = None
    _global_candidates_cache_engine_id = None


async def _get_cached_global_candidates_summary(engine: Any) -> Dict[str, int]:
    global _global_candidates_cache_ts, _global_candidates_cache_val, _global_candidates_cache_engine_id
    now_m = time.monotonic()
    eng_id = id(engine)
    if (
        _global_candidates_cache_val is not None
        and _global_candidates_cache_engine_id == eng_id
        and (now_m - _global_candidates_cache_ts) < _GLOBAL_CANDIDATES_CACHE_TTL_SEC
    ):
        return dict(_global_candidates_cache_val)
    fresh = await collect_global_candidates_summary(engine)
    _global_candidates_cache_val = dict(fresh) if isinstance(fresh, dict) else {}
    _global_candidates_cache_ts = now_m
    _global_candidates_cache_engine_id = eng_id
    return dict(_global_candidates_cache_val)


@admin_router.get("/overview")
async def get_admin_overview(account_id: int = 1) -> Dict[str, Any]:
    engine = _get_engine()
    cfg = await get_or_create_config(account_id, engine)
    scheduler = getattr(bot_context, "scheduler", None)
    controller = getattr(bot_context, "scheduler_controller", None)
    shm = getattr(bot_context, "server_health", None)
    workers_map = {
        "routine": getattr(bot_context, "routine_worker", None),
        "boss": getattr(bot_context, "boss_worker", None),
        "prison": getattr(bot_context, "prison_worker", None),
        "social": getattr(bot_context, "social_worker", None),
        "friend_outreach": getattr(bot_context, "friend_outreach_worker", None),
        "poker": getattr(bot_context, "poker_worker", None),
        "fartovy": getattr(bot_context, "fartovy_worker", None),
        "zaruby": getattr(bot_context, "zaruby_worker", None),
        "sled": getattr(bot_context, "sled_worker", None),
        "status_guard": getattr(bot_context, "status_guard_worker", None),
    }
    modules = await module_registry.get_modules_snapshot(
        account_id=account_id,
        db_engine=engine,
        scheduler=scheduler,
        controller=controller,
        health_monitor=shm,
        workers_map=workers_map,
    )
    guards = await _collect_guards_snapshot(account_id, engine)
    accounts_total = 0
    authorized_accounts = 0
    pending_auth_accounts = 0
    waitlisted_accounts = 0
    suspended_accounts = 0
    paused_accounts = 0
    active_accounts = 0
    slots: Dict[str, Any] = {}
    try:
        from core.db.accounts_repo import get_account_classification_stats, get_slot_capacity_stats
        acc_stats = await get_account_classification_stats(engine=engine)
        accounts_total = int(acc_stats.get("registered_accounts") or 0)
        authorized_accounts = int(acc_stats.get("authorized_accounts") or 0)
        pending_auth_accounts = int(acc_stats.get("pending_auth_accounts") or 0)
        waitlisted_accounts = int(acc_stats.get("waitlisted_accounts") or 0)
        suspended_accounts = int(acc_stats.get("suspended_accounts") or 0)
        paused_accounts = int(acc_stats.get("paused_accounts") or 0)
        active_accounts = int(acc_stats.get("active_accounts") or 0)
        slots = await get_slot_capacity_stats(engine=engine, cleanup_stale=False)
    except Exception:
        pass
    global_candidates = await _get_cached_global_candidates_summary(engine)
    counts = {
        "total": len(modules),
        "running": sum(1 for m in modules if m["state"] == "running"),
        "disabled_by_admin": sum(1 for m in modules if m["state"] == "disabled_by_admin"),
        "error": sum(1 for m in modules if m["state"] == "error"),
        "tripped_guards": sum(1 for g in guards if g["status"] != "ok"),
    }
    return {
        "success": True,
        "is_paused": bool(getattr(cfg, "is_paused", False)),
        "night_mode_active": is_night_mode_active(cfg),
        "maintenance": bool(shm and getattr(shm, "is_maintenance", False)),
        "app_version": get_version_info(),
        "accounts_total": accounts_total,
        "authorized_accounts": authorized_accounts,
        "pending_auth_accounts": pending_auth_accounts,
        "waitlisted_accounts": waitlisted_accounts,
        "suspended_accounts": suspended_accounts,
        "paused_accounts": paused_accounts,
        "active_accounts": active_accounts,
        "slots": slots,
        "global_candidates": global_candidates,
        "module_counts": counts,
        "modules": modules,
        "guards": guards,
        "status_guard": _serialize_status_guard(cfg),
    }


@admin_router.post("/master-switch")
async def post_master_switch(
    payload: MasterSwitchPayload,
    request: Request,
    account_id: int = 1,
) -> Dict[str, Any]:
    engine = _get_engine()
    cfg = await get_or_create_config(account_id, engine)
    before = {"is_paused": bool(cfg.is_paused)}
    want_paused = bool(payload.paused)

    async with get_session(engine) as session:
        await session.execute(
            update(BotConfig)
            .where(BotConfig.account_id == account_id)
            .values(is_paused=want_paused)
        )

    if not want_paused:
        ctrl = getattr(bot_context, "scheduler_controller", None)
        if ctrl is not None:
            for m_name in ("trigger_routine_now", "trigger_boss_now", "trigger_prison_now"):
                fn = getattr(ctrl, m_name, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
            if getattr(cfg, "status_guard_enabled", False) and hasattr(ctrl, "trigger_status_guard_now"):
                try:
                    ctrl.trigger_status_guard_now()
                except Exception:
                    pass

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "master_switch",
        target="bot_config.is_paused",
        before=before,
        after={"is_paused": want_paused},
        ip_address=get_client_ip(request),
    )
    _invalidate_web_cache()
    _invalidate_admin_overview_cache()
    _notify_hub(account_id, "config_updated", ["state"])
    return {"success": True, "is_paused": want_paused}


# ============================================================================
# MODULE REGISTRY ENDPOINTS (/api/v1/admin/modules/*)
# ============================================================================

@admin_router.post("/modules/{module_key}/toggle")
async def toggle_admin_module(
    module_key: str,
    payload: ModuleTogglePayload,
    request: Request,
    account_id: int = 1,
) -> Dict[str, Any]:
    defn = module_registry.get_definition(module_key)
    if not defn:
        raise HTTPException(status_code=404, detail=f"Неизвестный модуль: {module_key}")

    engine = _get_engine()
    cfg = await get_or_create_config(account_id, engine)
    raw_disabled = list(getattr(cfg, "admin_disabled_modules", None) or [])
    norm_set = [str(x).strip().lower() for x in raw_disabled if x]
    before_enabled = is_module_admin_enabled(cfg, defn.key)
    want_enabled = bool(payload.enabled)

    if want_enabled:
        next_disabled = [k for k in norm_set if k != defn.key]
    else:
        next_disabled = norm_set if defn.key in norm_set else norm_set + [defn.key]

    updates: Dict[str, Any] = {"admin_disabled_modules": next_disabled}
    if defn.key == "status_guard":
        updates["status_guard_enabled"] = want_enabled

    async with get_session(engine) as session:
        await session.execute(
            update(BotConfig)
            .where(BotConfig.account_id == account_id)
            .values(**updates)
        )

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "module_toggle",
        target=defn.key,
        before={"admin_enabled": before_enabled},
        after={"admin_enabled": want_enabled},
        ip_address=get_client_ip(request),
    )
    _invalidate_web_cache()
    _invalidate_admin_overview_cache()
    _notify_hub(account_id, "config_updated", ["state"])
    return {"success": True, "key": defn.key, "admin_enabled": want_enabled}


@admin_router.post("/modules/{module_key}/run")
async def run_admin_module_now(
    module_key: str,
    request: Request,
    account_id: int = 1,
) -> Dict[str, Any]:
    defn = module_registry.get_definition(module_key)
    if not defn:
        raise HTTPException(status_code=404, detail=f"Неизвестный модуль: {module_key}")

    from core.runtime_registry import runtime_registry

    acc_rt = runtime_registry.get(account_id, fallback_default=False)
    if acc_rt is None:
        raise HTTPException(status_code=404, detail=f"Рантайм аккаунта #{account_id} не найден или остановлен")

    target_registry = getattr(acc_rt, "module_registry", None) or module_registry
    rt = target_registry.get_runtime(defn.key, account_id=account_id)
    if rt.get("is_running"):
        raise HTTPException(status_code=409, detail=f"Модуль '{defn.name}' уже выполняется")

    worker = getattr(acc_rt, defn.worker_attr, None) if defn.worker_attr else None
    if worker is None:
        raise HTTPException(status_code=409, detail=f"Воркер '{defn.key}' недоступен для аккаунта #{account_id}")

    worker_acc_id = getattr(worker, "account_id", None)
    if worker_acc_id is not None and int(worker_acc_id) != int(account_id):
        raise HTTPException(
            status_code=409,
            detail=f"Конфликт изоляции воркера: ожидался account_id={account_id}, получен {worker_acc_id}",
        )

    engine = _get_engine()
    asyncio.create_task(
        target_registry.run_managed(
            defn.key,
            worker.run_cycle,
            account_id=account_id,
            db_engine=engine,
            force=True,
        )
    )

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "module_run",
        target=defn.key,
        after={"triggered": True},
        ip_address=get_client_ip(request),
    )
    return {"success": True, "key": defn.key, "started": True}


@admin_router.patch("/modules/{module_key}/interval")
async def update_admin_module_interval(
    module_key: str,
    payload: ModuleIntervalPayload,
    request: Request,
    account_id: int = 1,
) -> Dict[str, Any]:
    defn = module_registry.get_definition(module_key)
    if not defn:
        raise HTTPException(status_code=404, detail=f"Неизвестный модуль: {module_key}")
    if not defn.interval_configurable:
        raise HTTPException(status_code=400, detail=f"Модуль '{defn.key}' не поддерживает смену интервала")

    raw_iv = payload.intervalMinutes if payload.intervalMinutes is not None else payload.interval_minutes
    try:
        iv = int(raw_iv)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Интервал должен быть целым числом от 1 до 1440")
    if iv < 1 or iv > 1440:
        raise HTTPException(status_code=422, detail="Интервал должен быть от 1 до 1440 минут")

    engine = _get_engine()
    ctrl = getattr(bot_context, "scheduler_controller", None)
    if ctrl is not None and hasattr(ctrl, "reschedule_module_interval"):
        ctrl.reschedule_module_interval(defn.key, iv)

    if defn.key == "status_guard":
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == account_id)
                .values(status_guard_interval_minutes=iv)
            )

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "module_interval",
        target=defn.key,
        after={"intervalMinutes": iv},
        ip_address=get_client_ip(request),
    )
    return {"success": True, "key": defn.key, "intervalMinutes": iv}


# ============================================================================
# CIRCUIT BREAKERS (/api/v1/admin/guards*)
# ============================================================================

@admin_router.get("/guards")
async def get_admin_guards(account_id: int = 1) -> Dict[str, Any]:
    engine = _get_engine()
    guards = await _collect_guards_snapshot(account_id, engine)
    return {"success": True, "guards": guards}


@admin_router.post("/guards/{guard_key}/reset")
async def reset_admin_guard(
    guard_key: str,
    request: Request,
    account_id: int = 1,
) -> Dict[str, Any]:
    engine = _get_engine()
    key = str(guard_key or "").strip().lower()

    if key == "server_health":
        shm = getattr(bot_context, "server_health", None)
        if shm is None:
            from core.server_health import server_health_monitor
            shm = server_health_monitor
        if hasattr(shm, "record_success"):
            import inspect
            res_rec = shm.record_success()
            if inspect.isawaitable(res_rec):
                await res_rec
        else:
            shm.is_maintenance = False
    elif key == "katala_guard":
        await reset_katala_rubles_guard(account_id, engine)
    elif key.startswith("game_guard_"):
        g_name = key.replace("game_guard_", "", 1)
        if g_name not in ("poker", "fartovy", "wheel"):
            raise HTTPException(status_code=404, detail=f"Неизвестный предохранитель: {guard_key}")
        await reset_game_guard(account_id, g_name, engine)
    elif key == "boss_buy_blocklist":
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == account_id)
                .values(boss_buy_blocklist={})
            )
    elif key == "status_guard_cooldown":
        sg_worker = getattr(bot_context, "status_guard_worker", None)
        if sg_worker is not None:
            sg_worker._cooldown_until = 0.0
    elif key == "friend_outreach_guard":
        fo_worker = getattr(bot_context, "friend_outreach_worker", None)
        if fo_worker is not None:
            fo_worker._cooldown_until = 0.0
    else:
        raise HTTPException(status_code=404, detail=f"Неизвестный предохранитель: {guard_key}")

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "guard_reset",
        target=key,
        after={"status": "ok"},
        ip_address=get_client_ip(request),
    )
    _invalidate_web_cache()
    guards = await _collect_guards_snapshot(account_id, engine)
    return {"success": True, "key": key, "guards": guards}


# ============================================================================
# AUDIT LOG (/api/v1/admin/audit)
# ============================================================================

@admin_router.get("/audit")
async def get_admin_audit_logs(account_id: int = 1, limit: int = 50) -> Dict[str, Any]:
    engine = _get_engine()
    safe_limit = max(1, min(200, int(limit or 50)))
    async with get_session(engine) as session:
        stmt = (
            select(AdminAuditLog)
            .where(AdminAuditLog.account_id == account_id)
            .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .limit(safe_limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
    items = []
    for row in rows:
        dt = row.created_at
        if dt is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        items.append({
            "id": row.id,
            "actor": row.actor,
            "action": row.action,
            "target": row.target,
            "before": row.before_json,
            "after": row.after_json,
            "ip_address": row.ip_address,
            "created_at": dt.isoformat() if dt else None,
        })
    return {"success": True, "logs": items}


@admin_router.get("/audit/user-actions")
async def get_admin_user_actions_audit(
    account_id: Optional[int] = Query(None),
    category: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> Dict[str, Any]:
    """Хронологическая лента пользовательских событий из notifications по всем или выбранному аккаунту."""
    from datetime import timedelta
    from sqlalchemy import and_

    engine = _get_engine()
    msk_tz = timezone(timedelta(hours=3))
    cat_norm_map = {
        "boss": "bosses",
        "bosses": "bosses",
        "prison": "prisons",
        "prisons": "prisons",
        "business": "business",
        "other": "other",
    }
    eff_cat = cat_norm_map.get(str(category or "").strip().lower()) if category and str(category).lower() != "all" else None

    async with get_session(engine) as session:
        all_accs = (
            await session.execute(select(Account).order_by(Account.id.asc()))
        ).scalars().all()
        acc_map: Dict[int, Account] = {int(a.id): a for a in all_accs}

        conds = []
        if account_id is not None:
            conds.append(Notification.account_id == int(account_id))
        if eff_cat is not None:
            conds.append(Notification.category == eff_cat)

        total_stmt = select(func.count(Notification.id))
        if conds:
            total_stmt = total_stmt.where(and_(*conds))
        total_cnt = int((await session.scalar(total_stmt)) or 0)

        stmt = (
            select(Notification)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .offset(int(offset))
            .limit(int(limit))
        )
        if conds:
            stmt = stmt.where(and_(*conds))
        rows = (await session.execute(stmt)).scalars().all()

    def _acc_label(acc_obj: Optional[Account], aid: int) -> str:
        if acc_obj is None:
            return f"Аккаунт #{aid}"
        nick = str(getattr(acc_obj, "nickname", "") or "").strip()
        if nick:
            return nick
        uname = str(getattr(acc_obj, "owner_username", "") or "").strip()
        if uname:
            return f"@{uname.lstrip('@')}"
        return f"Аккаунт #{aid}"

    items: List[Dict[str, Any]] = []
    for n in rows:
        aid = int(n.account_id)
        user_label = _acc_label(acc_map.get(aid), aid)
        dt = n.created_at
        if dt is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_msk = dt.astimezone(msk_tz) if dt is not None else datetime.now(msk_tz)
        fmt_time = dt_msk.strftime("%H:%M %d.%m.%Y")
        clean_title = str(n.title or n.subtitle or "Событие").strip()
        items.append(
            {
                "id": int(n.id),
                "account_id": aid,
                "user_label": user_label,
                "category": str(n.category or "other"),
                "title": clean_title,
                "subtitle": n.subtitle,
                "created_at_iso": dt.isoformat() if dt else None,
                "formatted_time_msk": fmt_time,
                "formatted_line": f"{user_label}: {clean_title} {fmt_time}",
            }
        )

    accounts_list = [{"id": int(a.id), "label": _acc_label(a, int(a.id))} for a in all_accs]
    return {
        "success": True,
        "items": items,
        "accounts": accounts_list,
        "total": total_cnt,
    }


# ============================================================================
# STATUS GUARD ENDPOINTS (/api/v1/admin/status-guard*)
# ============================================================================

@admin_router.get("/status-guard")
async def get_admin_status_guard(account_id: int = 1) -> Dict[str, Any]:
    """Возвращает настройки и состояние авто-контроля мысли персонажа + статистику по всем аккаунтам."""
    engine = _get_engine()
    target_account_id, _ = await _resolve_admin_account(engine, account_id)
    cfg = await get_or_create_config(target_account_id, engine)

    total_accounts = 0
    enabled_accounts = 0
    customized_accounts = 0
    applied_accounts = 0
    users_list: List[Dict[str, Any]] = []
    global_enabled = False
    try:
        from sqlalchemy import or_
        from core.status_guard_settings import get_global_status_guard_enabled
        from workers.status_guard_worker import build_thoughts_payload, is_account_admin

        global_enabled = await get_global_status_guard_enabled(engine=engine)
        async with get_session(engine) as session:
            # Один оптимизированный SQL-запрос только по авторизованным аккаунтам (без запросов к игровому API)
            auth_stmt = (
                select(Account, BotConfig)
                .join(SessionData, SessionData.account_id == Account.id)
                .outerjoin(BotConfig, BotConfig.account_id == Account.id)
                .where(
                    Account.status != "deleted",
                    or_(
                        (SessionData.access_token.isnot(None) & (SessionData.access_token != "")),
                        (SessionData.refresh_token.isnot(None) & (SessionData.refresh_token != "")),
                        (SessionData.init_data.isnot(None) & (SessionData.init_data != "")),
                    ),
                )
            )
            auth_rows = (await session.execute(auth_stmt)).all()
            if auth_rows:
                total_accounts = len(auth_rows)
                for _, cfg_row in auth_rows:
                    if cfg_row is None:
                        continue
                    is_en = bool(getattr(cfg_row, "status_guard_enabled", False))
                    has_txt = bool(str(getattr(cfg_row, "status_guard_text", "") or "").strip())
                    if is_en:
                        enabled_accounts += 1
                    if is_en or has_txt:
                        customized_accounts += 1
            else:
                # Fallback для синтетических тестов без SessionData (исключая pending_auth и deleted)
                fallback_rows = (
                    await session.execute(
                        select(Account, BotConfig)
                        .outerjoin(BotConfig, BotConfig.account_id == Account.id)
                        .where(Account.status.notin_(["deleted", "pending_auth"]))
                    )
                ).all()
                total_accounts = len(fallback_rows)
                for _, cfg_row in fallback_rows:
                    if cfg_row is None:
                        continue
                    is_en = bool(getattr(cfg_row, "status_guard_enabled", False))
                    has_txt = bool(str(getattr(cfg_row, "status_guard_text", "") or "").strip())
                    if is_en:
                        enabled_accounts += 1
                    if is_en or has_txt:
                        customized_accounts += 1

            for acc_row, cfg_row in auth_rows:
                is_adm = is_account_admin(acc_row)
                is_paused = bool(getattr(cfg_row, "is_paused", False)) if cfg_row is not None else False
                if cfg_row is not None:
                    th_payload = build_thoughts_payload(cfg_row, is_admin=is_adm, guard_enabled=global_enabled)
                    raw_mode = th_payload.get("mode", "full")
                    mode_val = "disabled" if not global_enabled else ("admin" if is_adm else ("signature" if raw_mode == "custom" else "full"))
                    if getattr(cfg_row, "status_guard_enabled", False) and str(getattr(cfg_row, "status_guard_text", "") or "").strip() and global_enabled:
                        target_th = str(cfg_row.status_guard_text).strip()
                    else:
                        target_th = str(th_payload.get("effective_preview") or "")
                    seen_th = _resolve_observed_status(cfg_row)
                    chk_dt = getattr(cfg_row, "thoughts_last_checked_at", None)
                    app_dt = getattr(cfg_row, "thoughts_last_applied_at", None) or getattr(cfg_row, "status_guard_last_enforced_at", None)
                else:
                    mode_val = "disabled" if not global_enabled else ("admin" if is_adm else "full")
                    target_th = ""
                    seen_th = None
                    chk_dt = None
                    app_dt = None

                is_synced = bool(
                    seen_th is not None
                    and target_th
                    and " ".join(str(seen_th).split()).strip() == " ".join(str(target_th).split()).strip()
                )
                if is_synced and not is_adm:
                    applied_accounts += 1
                disp_name = acc_row.nickname or acc_row.owner_username or f"#{acc_row.id}"
                users_list.append({
                    "account_id": int(acc_row.id),
                    "display_name": str(disp_name),
                    "game_user_id": str(acc_row.game_user_id) if acc_row.game_user_id is not None else None,
                    "owner_tg_id": acc_row.owner_tg_id,
                    "is_admin": is_adm,
                    "exempt": is_adm,
                    "is_paused": is_paused,
                    "guard_enabled": global_enabled,
                    "mode": mode_val,
                    "current_thought": seen_th,
                    "in_game_text": seen_th,
                    "target_thought": target_th,
                    "is_synced": is_synced,
                    "last_checked_at": (chk_dt.isoformat() + "Z") if chk_dt else None,
                    "last_applied_at": (app_dt.isoformat() + "Z") if app_dt else None,
                    "_chk_ts": chk_dt.timestamp() if chk_dt else -1.0,
                })

            users_list.sort(key=lambda u: (u["is_paused"], -u["_chk_ts"], u["account_id"]))
            for u in users_list:
                u.pop("_chk_ts", None)
    except Exception:
        pass

    sg_data = _serialize_status_guard(cfg)
    sg_data["enabled"] = global_enabled
    return {
        "success": True,
        "total_accounts": total_accounts,
        "enabled_accounts": enabled_accounts,
        "customized_accounts": customized_accounts,
        "applied_accounts": applied_accounts,
        "authorized_accounts": len(users_list),
        "users": users_list,
        **sg_data,
    }


@admin_router.patch("/status-guard")
@admin_router.post("/status-guard")
async def update_admin_status_guard(
    payload: StatusGuardUpdatePayload,
    request: Request,
    account_id: int = 1,
) -> Dict[str, Any]:
    """Обновляет настройки авто-контроля мысли персонажа (только админ)."""
    from client.api.player import MAX_STATUS_MESSAGE_LENGTH

    engine = _get_engine()
    target_account_id, _ = await _resolve_admin_account(engine, account_id)
    prev_cfg = await get_or_create_config(target_account_id, engine)
    before = _serialize_status_guard(prev_cfg)
    updates: Dict[str, Any] = {}

    if payload.enabled is not None:
        from core.status_guard_settings import set_global_status_guard_enabled
        await set_global_status_guard_enabled(bool(payload.enabled), engine=engine, sync_all_configs=True)
        updates["status_guard_enabled"] = bool(payload.enabled)

    if payload.text is not None:
        cleaned = _clean_status_guard_text(payload.text)
        if len(cleaned) > MAX_STATUS_MESSAGE_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Текст мысли не должен превышать {MAX_STATUS_MESSAGE_LENGTH} символов (сейчас {len(cleaned)})",
            )
        updates["status_guard_text"] = cleaned

    raw_interval = payload.interval_minutes if payload.interval_minutes is not None else payload.intervalMinutes
    if raw_interval is not None:
        try:
            iv = int(raw_interval)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Интервал должен быть целым числом от 1 до 1440 минут",
            )
        if iv < 1 or iv > 1440:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Интервал должен быть от 1 до 1440 минут",
            )
        updates["status_guard_interval_minutes"] = iv

    if updates:
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == target_account_id)
                .values(**updates)
            )
            if "status_guard_interval_minutes" in updates:
                await session.execute(
                    update(BotConfig).values(status_guard_interval_minutes=updates["status_guard_interval_minutes"])
                )

    cfg = await get_or_create_config(target_account_id, engine)
    ctrl = getattr(bot_context, "scheduler_controller", None)
    if "status_guard_interval_minutes" in updates:
        new_sg_iv = int(cfg.status_guard_interval_minutes)
        seen_ctrls = set()
        if ctrl is not None and hasattr(ctrl, "reschedule_status_guard"):
            ctrl.reschedule_status_guard(new_sg_iv)
            seen_ctrls.add(id(ctrl))
        try:
            from core.runtime_registry import runtime_registry
            for rt_item in runtime_registry.all_runtimes().values():
                rt_ctrl = getattr(rt_item, "scheduler_controller", None)
                if rt_ctrl is not None and id(rt_ctrl) not in seen_ctrls and hasattr(rt_ctrl, "reschedule_status_guard"):
                    rt_ctrl.reschedule_status_guard(new_sg_iv)
                    seen_ctrls.add(id(rt_ctrl))
        except Exception:
            pass

    should_trigger = (
        updates.get("status_guard_enabled") is True
        or ("status_guard_text" in updates and bool(getattr(cfg, "status_guard_enabled", False)))
    )
    if should_trigger and ctrl is not None and hasattr(ctrl, "trigger_status_guard_now"):
        ctrl.trigger_status_guard_now()

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        target_account_id,
        actor,
        "status_guard_update",
        target="status_guard",
        before=before,
        after=_serialize_status_guard(cfg),
        ip_address=get_client_ip(request),
    )
    _invalidate_web_cache()
    try:
        from core.state_hub import state_hub as _global_hub
        _global_hub.invalidate_slice(target_account_id, "state")
    except Exception:
        pass
    return {"success": True, **_serialize_status_guard(cfg)}


@admin_router.post("/status-guard/sync")
async def sync_admin_status_guard(request: Request, account_id: int = 1) -> Dict[str, Any]:
    """Считывает актуальную мысль персонажа из игры для всех авторизованных пользователей (только админ)."""
    from sqlalchemy import and_, or_
    from core.models import SessionData

    engine = _get_engine()
    target_account_id, _ = await _resolve_admin_account(engine, account_id)
    await get_or_create_config(target_account_id, engine)

    # Собираем все авторизованные аккаунты с валидной SessionData (и не deleted)
    async with get_session(engine) as session:
        auth_rows = (
            await session.execute(
                select(Account.id)
                .join(SessionData, SessionData.account_id == Account.id)
                .where(
                    Account.status != "deleted",
                    or_(
                        and_(SessionData.access_token.isnot(None), SessionData.access_token != ""),
                        and_(SessionData.refresh_token.isnot(None), SessionData.refresh_token != ""),
                        and_(SessionData.init_data.isnot(None), SessionData.init_data != ""),
                    ),
                )
                .order_by(Account.id.asc())
            )
        ).scalars().all()
        auth_ids = [int(aid) for aid in auth_rows if aid is not None]

    if target_account_id not in auth_ids:
        auth_ids.insert(0, target_account_id)

    try:
        from core.runtime_registry import runtime_registry
    except Exception:
        runtime_registry = None

    synced_accounts: List[Dict[str, Any]] = []
    target_observed = ""
    target_synced = False
    now_dt = datetime.utcnow()

    for aid in auth_ids:
        worker = None
        player_api = None
        if runtime_registry is not None:
            try:
                rt = runtime_registry.get(aid, fallback_default=False)
                if rt is not None:
                    worker = getattr(rt, "status_guard_worker", None)
                    player_api = getattr(rt, "player_api", None)
            except Exception:
                pass
        if aid == target_account_id:
            if worker is None:
                worker = _get_account_sg_worker(aid)
            if player_api is None:
                player_api = _get_account_player_api(aid)

        observed_val: Optional[str] = None
        if worker is not None and int(getattr(worker, "account_id", aid)) == aid:
            try:
                observed_val = str(await worker.sync_from_game() or "")
            except Exception as sync_err:
                logger.debug("status_guard_sync worker error for account_id=%s: %s", aid, sync_err)
        elif player_api is not None:
            try:
                observed_val = str(await player_api.get_status_message(force=True) or "")
            except Exception as api_err:
                logger.debug("status_guard_sync player_api error for account_id=%s: %s", aid, api_err)

        if observed_val is None:
            continue

        obs_clean = observed_val[:128]
        await get_or_create_config(aid, engine)
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == aid)
                .values(
                    thoughts_last_seen_text=obs_clean,
                    status_guard_last_observed=obs_clean,
                    thoughts_last_checked_at=now_dt,
                )
            )
            await session.commit()
        _update_state_hub_status(aid, observed_val)
        synced_accounts.append({"account_id": aid, "observed": obs_clean})
        if aid == target_account_id:
            target_observed = observed_val
            target_synced = True

    if not target_synced and not synced_accounts:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="PlayerAPI недоступен")

    cfg = await get_or_create_config(target_account_id, engine)
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        target_account_id,
        actor,
        "status_guard_sync",
        target="status_guard",
        after={"observed": target_observed[:128], "synced_count": len(synced_accounts)},
        ip_address=get_client_ip(request),
    )
    return {
        "success": True,
        "observed": target_observed,
        "synced_count": len(synced_accounts),
        "synced_accounts": synced_accounts,
        **_serialize_status_guard(cfg),
    }


@admin_router.post("/status-guard/apply")
async def apply_admin_status_guard(
    request: Request,
    payload: Optional[StatusGuardApplyPayload] = Body(default=None),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Принудительно применяет целевую мысль админского аккаунта в игре вручную из /admin."""
    from fastapi.responses import JSONResponse
    from client.api.player import MAX_STATUS_MESSAGE_LENGTH, _is_garbage_status_message

    engine = _get_engine()
    target_account_id, _ = await _resolve_admin_account(engine, account_id)

    cfg = await get_or_create_config(target_account_id, engine)

    if payload is not None and payload.text is not None:
        target = _clean_status_guard_text(payload.text)
        if len(target) > MAX_STATUS_MESSAGE_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Текст мысли не должен превышать {MAX_STATUS_MESSAGE_LENGTH} символов",
            )
        if _is_garbage_status_message(target):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Недопустимая синтетическая строка мысли",
            )
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == target_account_id)
                .values(status_guard_text=target)
            )
    else:
        target = str(getattr(cfg, "status_guard_text", "") or "").strip()

    if not target:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Укажите текст мысли персонажа",
        )
    if _is_garbage_status_message(target):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Недопустимая синтетическая строка мысли",
        )

    player_api = _get_account_player_api(target_account_id)
    if player_api is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="PlayerAPI недоступен")

    try:
        res = await player_api.update_status_message(
            target,
            source="admin_manual_apply",
            account_id=target_account_id,
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(ve))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc) or "Игровой сервер отклонил обновление статуса",
        )

    if isinstance(res, dict) and res.get("success") is False:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=res.get("message") or "Игровой сервер отклонил обновление статуса",
        )

    # Пост-верификация фактической мысли в игре через get_status_message(force=True)
    observed_text = ""
    if hasattr(player_api, "get_status_message"):
        try:
            obs_raw = await player_api.get_status_message(force=True)
            observed_text = str(obs_raw or "").strip()
        except Exception as obs_err:
            logger.warning("[STATUS_VERIFY_ERROR] account_id=%s err=%s", target_account_id, obs_err)
    if not observed_text and isinstance(res, dict) and res.get("statusMessage") is not None:
        observed_text = str(res.get("statusMessage") or "").strip()

    norm_target = " ".join(target.split()).strip()
    norm_observed = " ".join(observed_text.split()).strip()
    verified = bool(norm_observed == norm_target)
    now_dt = datetime.utcnow()
    observed_clean = observed_text[:128]

    if not verified:
        logger.warning(
            "[STATUS_VERIFY_FAILED] account_id=%s target=%r observed=%r raw_resp=%r",
            target_account_id,
            target,
            observed_text,
            res,
        )
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == target_account_id)
                .values(
                    thoughts_last_seen_text=observed_clean,
                    status_guard_last_observed=observed_clean,
                    thoughts_last_checked_at=now_dt,
                )
            )
            session.add(
                ActionLog(
                    account_id=target_account_id,
                    action_type="status_guard_enforce",
                    endpoint="/api/player/set-status",
                    status_code=200,
                    success=False,
                    details={
                        "target": target,
                        "observed": observed_text,
                        "verified": False,
                        "manual": True,
                        "raw_resp": res if isinstance(res, dict) else str(res),
                    },
                )
            )
            await session.commit()

        _update_state_hub_status(target_account_id, observed_text)
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={
                "success": False,
                "verified": False,
                "observed": observed_text,
                "target": target,
                "detail": f"Игра не сохранила новую мысль: фактически в игре '{observed_text or '-'}'",
            },
        )

    async with get_session(engine) as session:
        await session.execute(
            update(BotConfig)
            .where(BotConfig.account_id == target_account_id)
            .values(
                thoughts_last_seen_text=observed_clean,
                status_guard_last_observed=observed_clean,
                thoughts_last_checked_at=now_dt,
                thoughts_last_applied_at=now_dt,
                status_guard_last_enforced_at=now_dt,
            )
        )
        session.add(
            ActionLog(
                account_id=target_account_id,
                action_type="status_guard_enforce",
                endpoint="/api/player/set-status",
                status_code=200,
                success=True,
                details={"target": target, "applied": observed_text, "verified": True, "manual": True},
            )
        )

    _update_state_hub_status(target_account_id, observed_text)
    cfg = await get_or_create_config(target_account_id, engine)
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        target_account_id,
        actor,
        "status_guard_apply",
        target="status_guard",
        after={"applied": observed_clean},
        ip_address=get_client_ip(request),
    )
    return {
        "success": True,
        "verified": True,
        "observed": observed_text,
        "target": target,
        "applied": observed_text,
        **_serialize_status_guard(cfg),
    }


# ============================================================================
# OBSERVABILITY: TELEMETRY, STATS, LIVE LOGS (SSE) & MAINTENANCE
# ============================================================================

@admin_router.get("/telemetry")
async def get_admin_telemetry() -> Dict[str, Any]:
    engine = _get_engine()
    hub = getattr(bot_context, "state_hub", None)
    if hub is None:
        try:
            from core.state_hub import state_hub
            hub = state_hub
        except Exception:
            hub = None

    acm = None
    try:
        from core.asset_cache import get_asset_cache_manager
        acm = get_asset_cache_manager()
    except Exception:
        acm = None

    shm = getattr(bot_context, "server_health", None)
    if shm is None:
        try:
            from core.server_health import server_health_monitor
            shm = server_health_monitor
        except Exception:
            shm = None

    data = await collect_system_telemetry(
        db_engine=engine,
        state_hub=hub,
        asset_cache_manager=acm,
        health_monitor=shm,
        scheduler=getattr(bot_context, "scheduler", None),
    )
    return {"success": True, **data}


@admin_router.get("/system")
async def get_admin_system() -> Dict[str, Any]:
    """Развернутый мониторинг сервера VPS, проекта Общак Бот и сторонних сервисов."""
    return await get_admin_telemetry()


@admin_router.get("/export/snapshot")
async def export_admin_snapshot(
    request: Request,
    log_limit: int = Query(1000, ge=100, le=1000),
    account_id: int = 1,
) -> Response:
    """Формирует и отдает полный диагностический слепок панели в формате Markdown (.md)."""
    from datetime import timedelta
    from core.admin_snapshot import build_admin_diagnostic_snapshot_md

    engine = _get_engine()
    scheduler = getattr(bot_context, "scheduler", None)
    controller = getattr(bot_context, "scheduler_controller", None)
    shm = getattr(bot_context, "server_health", None)
    workers_map = {
        "routine": getattr(bot_context, "routine_worker", None),
        "boss": getattr(bot_context, "boss_worker", None),
        "prison": getattr(bot_context, "prison_worker", None),
        "social": getattr(bot_context, "social_worker", None),
        "friend_outreach": getattr(bot_context, "friend_outreach_worker", None),
        "poker": getattr(bot_context, "poker_worker", None),
        "fartovy": getattr(bot_context, "fartovy_worker", None),
        "zaruby": getattr(bot_context, "zaruby_worker", None),
        "sled": getattr(bot_context, "sled_worker", None),
        "status_guard": getattr(bot_context, "status_guard_worker", None),
    }
    modules = await module_registry.get_modules_snapshot(
        account_id=account_id,
        db_engine=engine,
        scheduler=scheduler,
        controller=controller,
        health_monitor=shm,
        workers_map=workers_map,
    )
    guards = await _collect_guards_snapshot(account_id, engine)

    md_text = await build_admin_diagnostic_snapshot_md(
        engine=engine,
        log_limit=log_limit,
        account_id=account_id,
        guards_snapshot=guards,
        modules_snapshot=modules,
    )

    try:
        await log_admin_action(
            actor=await get_admin_actor(request),
            action="export_snapshot",
            target="diagnostic_snapshot",
            before=None,
            after={"log_limit": int(log_limit), "bytes": len(md_text.encode("utf-8"))},
            ip_address=get_client_ip(request),
            account_id=account_id,
            engine=engine,
        )
    except Exception:
        pass

    msk_now = datetime.now(timezone(timedelta(hours=3)))
    filename = f"obwakbot-snapshot-{msk_now.strftime('%Y-%m-%d_%H-%M')}.md"
    return Response(
        content=md_text,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@admin_router.get("/appearance")
async def get_admin_ui_appearance():
    """Возвращает текущие глобальные настройки сезонного оформления."""
    from core.ui_appearance import get_ui_appearance

    return await get_ui_appearance(engine=_get_engine())


@admin_router.post("/appearance")
async def update_admin_ui_appearance(payload: UiAppearanceUpdatePayload, request: Request):
    """Обновляет глобальную сезонную тему оформления WebApp и пишет аудит."""
    from core.ui_appearance import set_ui_appearance

    engine = _get_engine()
    before, after = await set_ui_appearance(
        engine=engine,
        season=payload.season,
        winter_snow=payload.winter_snow,
        winter_garland=payload.winter_garland,
    )
    await log_admin_action(
        actor=await get_admin_actor(request),
        action="set_ui_appearance",
        target="ui_appearance",
        before=before,
        after=after,
        ip_address=get_client_ip(request),
        account_id=1,
        engine=engine,
    )
    return after


@admin_router.get("/feature-flags")
async def get_admin_feature_flags():
    """Возвращает список фича-флагов и список бета-тестеров."""
    from core.feature_flags import (
        DEFAULT_BETA_TESTERS,
        get_beta_testers,
        list_feature_flags_admin_view,
        load_feature_flags_config,
    )

    await load_feature_flags_config(engine=_get_engine(), force=True)
    return {
        "flags": list_feature_flags_admin_view(),
        "beta_testers": get_beta_testers(),
        "default_beta_testers": list(DEFAULT_BETA_TESTERS),
    }


@admin_router.post("/feature-flags/{feature_key}")
async def update_admin_feature_flag(
    feature_key: str,
    payload: FeatureFlagStagePayload,
    request: Request,
):
    """Устанавливает или сбрасывает стадию фича-флага (off, beta, public или сброс)."""
    from core.feature_flags import (
        FEATURE_REGISTRY,
        VALID_STAGES,
        get_beta_testers,
        list_feature_flags_admin_view,
        load_feature_flags_config,
        set_feature_override,
    )

    if feature_key not in FEATURE_REGISTRY:
        raise HTTPException(status_code=404, detail=f"Unknown feature flag: {feature_key}")

    raw_stage = str(payload.stage or "").strip().lower()
    next_stage: Optional[str] = None if raw_stage in ("", "default", "reset", "none") else raw_stage
    if next_stage is not None and next_stage not in VALID_STAGES:
        raise HTTPException(status_code=400, detail=f"Invalid stage: {payload.stage}")

    engine = _get_engine()
    before_cfg = await load_feature_flags_config(engine=engine, force=True)
    before_stage = (before_cfg.get("feature_overrides") or {}).get(feature_key)
    after_cfg = await set_feature_override(feature_key, next_stage, engine=engine)

    await log_admin_action(
        actor=await get_admin_actor(request),
        action="set_feature_flag",
        target=feature_key,
        before={"stage": before_stage},
        after={"stage": (after_cfg.get("feature_overrides") or {}).get(feature_key)},
        ip_address=get_client_ip(request),
        account_id=1,
        engine=engine,
    )
    return {
        "success": True,
        "flags": list_feature_flags_admin_view(),
        "beta_testers": get_beta_testers(),
    }


@admin_router.post("/beta-testers")
async def update_admin_beta_testers(
    payload: BetaTestersUpdatePayload,
    request: Request,
):
    """Обновляет список бета-тестеров (полная замена, добавление или удаление)."""
    from core.feature_flags import (
        get_beta_testers,
        list_feature_flags_admin_view,
        load_feature_flags_config,
        normalize_tester_identifier,
        set_beta_testers,
    )

    engine = _get_engine()
    await load_feature_flags_config(engine=engine, force=True)
    before_list = get_beta_testers()

    if payload.testers is not None:
        next_list = list(payload.testers)
    else:
        next_list = list(before_list)
        if payload.add:
            norm_add = normalize_tester_identifier(payload.add)
            if norm_add and norm_add not in next_list:
                next_list.append(norm_add)
        if payload.remove:
            norm_rem = normalize_tester_identifier(payload.remove)
            next_list = [t for t in next_list if t != norm_rem]

    after_cfg = await set_beta_testers(next_list, engine=engine)
    await log_admin_action(
        actor=await get_admin_actor(request),
        action="set_beta_testers",
        target="beta_testers",
        before={"beta_testers": before_list},
        after={"beta_testers": after_cfg.get("beta_testers", [])},
        ip_address=get_client_ip(request),
        account_id=1,
        engine=engine,
    )
    return {
        "success": True,
        "beta_testers": get_beta_testers(),
        "flags": list_feature_flags_admin_view(),
    }


@admin_router.get("/stats")
async def get_admin_stats(
    range: str = Query("24h"),
    account_id: int = 1,
) -> Dict[str, Any]:
    if range not in ("24h", "7d"):
        raise HTTPException(status_code=422, detail="Параметр range должен быть '24h' или '7d'")
    data = await collect_admin_stats(_get_engine(), range_key=range, account_id=account_id)
    return {"success": True, **data}


@admin_router.get("/logs")
async def get_admin_logs(
    level: str = Query("ALL"),
    q: str = Query(""),
    limit: int = Query(200, ge=1, le=1000),
) -> Dict[str, Any]:
    entries = await asyncio.to_thread(admin_log_buffer.get_recent, level=level, q=q, limit=limit)
    return {"success": True, "logs": entries, "total": len(entries)}


@admin_router.get("/logs/stream")
async def stream_admin_logs(
    request: Request,
    level: str = Query("ALL"),
    q: str = Query(""),
    limit: int = Query(200, ge=1, le=1000),
):
    import json as _json

    lvl = str(level or "ALL").strip().upper()
    needle = str(q or "").strip().lower()
    init_limit = max(1, min(1000, int(limit) if isinstance(limit, (int, float, str)) else 200))

    async def _event_gen():
        loop = asyncio.get_running_loop()
        queue = admin_log_buffer.subscribe(loop)
        try:
            init_logs = admin_log_buffer.get_recent(level=lvl, q=needle, limit=init_limit)
            yield f"event: init\ndata: {_json.dumps({'logs': init_logs}, ensure_ascii=False)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    entry = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if lvl != "ALL" and entry.get("level") != lvl:
                    continue
                if needle:
                    hay = f"{entry.get('logger', '')} {entry.get('message', '')}".lower()
                    if needle not in hay:
                        continue
                yield f"event: log\ndata: {_json.dumps(entry, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            admin_log_buffer.unsubscribe(loop, queue)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@admin_router.post("/maintenance/prune-asset-cache")
async def maintenance_prune_asset_cache(request: Request, account_id: int = 1) -> Dict[str, Any]:
    from core.asset_cache import get_asset_cache_manager

    acm = get_asset_cache_manager()
    removed = await asyncio.to_thread(acm.prune_lru_sync)
    stats = await acm.get_stats(force=True)
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        _get_engine(),
        account_id,
        actor,
        "maintenance_prune_asset_cache",
        target="asset_cache",
        after={"removed": int(removed or 0), "stats": stats},
        ip_address=get_client_ip(request),
    )
    return {"success": True, "removed": int(removed or 0), "stats": stats}


@admin_router.post("/maintenance/warmup-hub")
async def maintenance_warmup_hub(request: Request, account_id: int = 1) -> Dict[str, Any]:
    ctrl = getattr(bot_context, "scheduler_controller", None)
    started = False
    if ctrl is not None and hasattr(ctrl, "warmup_all"):
        asyncio.create_task(ctrl.warmup_all())
        started = True
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        _get_engine(),
        account_id,
        actor,
        "maintenance_warmup_hub",
        target="live_state_hub",
        after={"started": started},
        ip_address=get_client_ip(request),
    )
    return {"success": True, "started": started}


@admin_router.post("/maintenance/refresh-game-token")
async def maintenance_refresh_game_token(request: Request, account_id: int = 1) -> Dict[str, Any]:
    engine = _get_engine()
    auth_provider = getattr(bot_context, "auth_provider", None)
    refreshed = False
    status_msg = "ok"
    if auth_provider is not None and hasattr(auth_provider, "refresh_or_relogin"):
        try:
            await asyncio.wait_for(auth_provider.refresh_or_relogin(force=True), timeout=15.0)
            refreshed = True
        except Exception as exc:
            status_msg = str(exc)[:200]
    else:
        status_msg = "auth_provider_unavailable"

    access_exp: Optional[int] = None
    try:
        async with get_session(engine) as session:
            sess = (
                await session.execute(
                    select(SessionData).where(SessionData.account_id == account_id)
                )
            ).scalar_one_or_none()
            if sess is not None:
                access_exp = int(sess.access_exp or 0)
    except Exception:
        pass

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "maintenance_refresh_game_token",
        target="session_data",
        after={"refreshed": refreshed, "status": status_msg, "access_exp": access_exp},
        ip_address=get_client_ip(request),
    )
    return {"success": True, "refreshed": refreshed, "status": status_msg, "access_exp": access_exp}


@admin_router.post("/maintenance/prune-db")
async def maintenance_prune_db(request: Request, account_id: int = 1) -> Dict[str, Any]:
    engine = _get_engine()
    notif_removed = 0
    pruned: Dict[str, Any] = {}
    compaction: Dict[str, Any] = {
        "vacuum_performed": False,
        "size_before_mb": 0.0,
        "size_after_mb": 0.0,
        "freed_mb": 0.0,
    }
    try:
        notif_removed = int(await prune_old_notifications(engine, days=settings.NOTIFICATIONS_RETENTION_DAYS) or 0)
    except Exception:
        pass
    try:
        pruned = await prune_old_records(engine)
    except Exception:
        pass
    try:
        compaction = await compact_database(engine)
    except Exception as ce:
        compaction["warning"] = str(ce)

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "maintenance_prune_db",
        target="postgresql_db",
        after={
            "notifications_removed": notif_removed,
            "pruned": pruned,
            "before_mb": compaction.get("size_before_mb", 0.0),
            "after_mb": compaction.get("size_after_mb", 0.0),
            "freed_mb": compaction.get("freed_mb", 0.0),
            "vacuum_performed": compaction.get("vacuum_performed", False),
        },
        ip_address=get_client_ip(request),
    )
    return {
        "success": True,
        "notifications_removed": notif_removed,
        "records_removed": pruned,
        "pruned": pruned,
        "compaction": compaction,
    }


# ============================================================================
# ПОЛЬЗОВАТЕЛИ И СЛОТЫ (/api/v1/admin/accounts*, /api/v1/admin/slots*)
# ============================================================================


class AdminAccountActionPayload(BaseModel):
    action: str


class AdminAccountTierPayload(BaseModel):
    tier: str
    priority_score: Optional[int] = None
    expires_days: Optional[int] = None


class AdminSlotsConfigPayload(BaseModel):
    max_active_user_slots: Optional[int] = None
    registration_mode: Optional[str] = None


@admin_router.get("/accounts")
async def get_admin_accounts() -> Dict[str, Any]:
    """Возвращает сводку слотов, состояние рантаймов и список аккаунтов без секретов."""
    engine = _get_engine()
    from core.database import get_slot_capacity_stats, list_accounts
    from core.runtime_registry import get_lifecycle_manager

    slots = await get_slot_capacity_stats(engine=engine)
    accounts = await list_accounts(engine=engine)
    mgr = get_lifecycle_manager()
    lifecycle_snapshot = mgr.get_status_snapshot() if mgr is not None else {
        "running_account_ids": [],
        "total_running": 0,
        "accounts": {},
    }

    from core.db.accounts_repo import get_account_classification_stats
    from core.onboarding import telegram_onboarding_manager

    session_acc_ids: set[int] = set()
    cfg_paused_map: Dict[int, bool] = {}
    async with get_session(engine) as session:
        s_res = await session.execute(
            select(SessionData.account_id, SessionData.access_token, SessionData.refresh_token, SessionData.init_data)
        )
        for aid, atok, rtok, idata in s_res.all():
            if str(atok or "").strip() or str(rtok or "").strip() or str(idata or "").strip():
                session_acc_ids.add(int(aid))
        c_res = await session.execute(select(BotConfig.account_id, BotConfig.is_paused))
        for aid, c_paused in c_res.all():
            if aid is not None:
                cfg_paused_map[int(aid)] = bool(c_paused)

    acc_summary = await get_account_classification_stats(engine=engine)
    rt_accounts = lifecycle_snapshot.get("accounts") or {}
    items: List[Dict[str, Any]] = []
    for acc in accounts:
        rt_info = rt_accounts.get(acc.id, {})
        eff_paused = bool(
            rt_info.get("is_paused", False)
            or cfg_paused_map.get(int(acc.id), False)
            or acc.status == "paused"
        )
        eff_status = "paused" if (eff_paused and acc.status == "active") else acc.status
        created_dt = getattr(acc, "created_at", None)
        first_login_msk = None
        if created_dt is not None:
            dt_utc = created_dt.replace(tzinfo=timezone.utc) if created_dt.tzinfo is None else created_dt.astimezone(timezone.utc)
            dt_msk = dt_utc.astimezone(timezone(timedelta(hours=3)))
            first_login_msk = dt_msk.strftime("%d.%m.%Y %H:%M")
        last_open_dt = getattr(acc, "last_webapp_open_at", None)
        last_webapp_open_msk = None
        if last_open_dt is not None:
            lo_utc = last_open_dt.replace(tzinfo=timezone.utc) if last_open_dt.tzinfo is None else last_open_dt.astimezone(timezone.utc)
            lo_msk = lo_utc.astimezone(timezone(timedelta(hours=3)))
            last_webapp_open_msk = lo_msk.strftime("%d.%m.%Y %H:%M")
        ob_st = telegram_onboarding_manager.get_onboarding_status(
            acc,
            has_game_session=(acc.id in session_acc_ids),
            tg_user_id=getattr(acc, "owner_tg_id", None),
        )
        pending_auth_expires_in_sec = None
        if str(acc.status or "").strip().lower() == "pending_auth":
            ttl_sec = int(getattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", 3600) or 3600)
            if ttl_sec > 0:
                notified_dt = getattr(acc, "waitlist_notified_at", None)
                terms_dt = getattr(acc, "terms_accepted_at", None)
                ref_dt = notified_dt
                if ref_dt is None:
                    if created_dt is not None and terms_dt is not None:
                        c_utc = created_dt.replace(tzinfo=timezone.utc) if created_dt.tzinfo is None else created_dt.astimezone(timezone.utc)
                        t_utc = terms_dt.replace(tzinfo=timezone.utc) if terms_dt.tzinfo is None else terms_dt.astimezone(timezone.utc)
                        ref_dt = max(c_utc, t_utc)
                    else:
                        ref_dt = created_dt or terms_dt
                if ref_dt is not None:
                    ref_utc = ref_dt.replace(tzinfo=timezone.utc) if ref_dt.tzinfo is None else ref_dt.astimezone(timezone.utc)
                    elapsed = (datetime.now(timezone.utc) - ref_utc).total_seconds()
                    pending_auth_expires_in_sec = max(0, int(ttl_sec - elapsed))

        items.append({
            "id": acc.id,
            "owner_tg_id": acc.owner_tg_id,
            "owner_username": acc.owner_username,
            "nickname": acc.nickname,
            "game_user_id": acc.game_user_id,
            "role": acc.role,
            "status": eff_status,
            "db_status": acc.status,
            "tier": acc.tier,
            "priority_score": int(acc.priority_score or 0),
            "has_proxy": bool(acc.proxy_url),
            "has_tg_session": bool(acc.session_name),
            "has_game_session": acc.id in session_acc_ids,
            "terms_accepted_at": acc.terms_accepted_at.isoformat() if getattr(acc, "terms_accepted_at", None) else None,
            "terms_version": getattr(acc, "terms_version", None),
            "is_running": acc.id in rt_accounts,
            "is_paused": eff_paused,
            "jobs_count": int(rt_info.get("jobs_count", 0)),
            "expires_at": acc.expires_at.isoformat() if acc.expires_at else None,
            "created_at": created_dt.isoformat() if created_dt else None,
            "first_login_at": created_dt.isoformat() if created_dt else None,
            "first_login_msk": first_login_msk,
            "last_webapp_open_at": last_open_dt.isoformat() if last_open_dt else None,
            "last_webapp_open_msk": last_webapp_open_msk,
            "onboarding_step": ob_st.get("onboarding_step"),
            "onboarding_step_label": ob_st.get("onboarding_step_label"),
            "pending_auth_expires_in_sec": pending_auth_expires_in_sec,
            "subscription_paused": getattr(acc, "subscription_paused_at", None) is not None,
            "subscription_paused_at": acc.subscription_paused_at.isoformat() if getattr(acc, "subscription_paused_at", None) else None,
            "subscription_delete_in_sec": (
                max(0, int(((acc.subscription_paused_at if acc.subscription_paused_at.tzinfo else acc.subscription_paused_at.replace(tzinfo=timezone.utc)) + timedelta(hours=72) - datetime.now(timezone.utc)).total_seconds()))
                if getattr(acc, "subscription_paused_at", None) is not None
                else None
            ),
        })

    return {
        "success": True,
        "slots": slots,
        "summary": {
            "registered_accounts": int(acc_summary.get("registered_accounts") or 0),
            "authorized_accounts": int(acc_summary.get("authorized_accounts") or 0),
            "pending_auth_accounts": int(acc_summary.get("pending_auth_accounts") or 0),
            "waitlisted_accounts": int(acc_summary.get("waitlisted_accounts") or 0),
            "suspended_accounts": int(acc_summary.get("suspended_accounts") or 0),
            "paused_accounts": int(acc_summary.get("paused_accounts") or 0),
            "active_accounts": int(acc_summary.get("active_accounts") or 0),
        },
        "lifecycle": lifecycle_snapshot,
        "accounts": items,
    }


@admin_router.post("/accounts/promote-next")
async def post_admin_promote_next(request: Request) -> Dict[str, Any]:
    """Продвигает самого приоритетного пользователя из листа ожидания в pending_auth."""
    engine = _get_engine()
    from core.db.accounts_repo import (
        get_slot_capacity_stats,
        notify_waitlist_promoted_user,
        promote_next_from_waitlist,
    )

    promoted = await promote_next_from_waitlist(engine=engine)
    slots = await get_slot_capacity_stats(engine=engine)
    if promoted is None:
        return {
            "success": True,
            "promoted": None,
            "message": "Нет свободных слотов или очередь пуста",
            "slots": slots,
        }

    notified = await notify_waitlist_promoted_user(promoted)
    _invalidate_admin_overview_cache()

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        promoted.id,
        actor,
        "admin_promote_waitlist",
        target=str(promoted.id),
        after={"status": promoted.status, "notified": notified},
        ip_address=get_client_ip(request),
    )
    return {
        "success": True,
        "promoted": {
            "id": promoted.id,
            "owner_tg_id": promoted.owner_tg_id,
            "owner_username": promoted.owner_username,
            "status": promoted.status,
            "tier": promoted.tier,
        },
        "notified": notified,
        "slots": slots,
    }


@admin_router.post("/accounts/{account_id}/action")
async def post_admin_account_action(
    account_id: int,
    payload: AdminAccountActionPayload,
    request: Request,
) -> Dict[str, Any]:
    """Управляет статусом аккаунта и его рантаймом на лету."""
    engine = _get_engine()
    from core.db.accounts_repo import get_account_by_id, update_account_status
    from core.runtime_registry import get_lifecycle_manager

    action = str(payload.action or "").strip().lower()
    if action not in ("pause", "resume", "activate", "suspend", "reload", "stop"):
        raise HTTPException(status_code=422, detail=f"Неподдерживаемое действие: {action}")

    acc = await get_account_by_id(account_id, engine=engine)
    if acc is None:
        raise HTTPException(status_code=404, detail="Аккаунт не найден")

    if action in ("resume", "activate"):
        from core.db.accounts_repo import has_valid_session
        async with get_session(engine) as session:
            sess_row = (
                await session.execute(select(SessionData).where(SessionData.account_id == account_id))
            ).scalar_one_or_none()
        if not has_valid_session(sess_row):
            raise HTTPException(status_code=400, detail="У пользователя нет сохраненной игровой сессии")

    before_status = acc.status
    new_status = before_status
    if action == "pause" or action == "stop":
        new_status = "paused"
    elif action in ("resume", "activate"):
        new_status = "active"
    elif action == "suspend":
        new_status = "suspended"

    if new_status != before_status:
        acc = await update_account_status(account_id, new_status, engine=engine)

    mgr = get_lifecycle_manager()
    if mgr is not None:
        running = getattr(mgr, "_runtimes", {})
        if action == "pause" and account_id in running:
            await mgr.pause_account(account_id)
        elif action == "resume":
            if account_id in running:
                await mgr.resume_account(account_id)
            else:
                await mgr.start_account(account_id)
        elif action == "activate":
            if account_id not in running:
                await mgr.start_account(account_id)
            else:
                await mgr.resume_account(account_id)
        elif action in ("suspend", "stop") and account_id in running:
            await mgr.stop_account(account_id)
        elif action == "reload":
            await mgr.reload_account(account_id)

    actor = await get_admin_actor(request=request) or "admin"
    try:
        from core.admin_observer import notify_account_lifecycle
        notify_account_lifecycle(
            f"Действие с аккаунтом: {action}",
            int(account_id),
            {"Статус": f"{before_status} -> {new_status}", "Актор": actor},
        )
    except Exception:
        pass
    await log_admin_action(
        engine,
        account_id,
        actor,
        "admin_account_action",
        target=action,
        before={"status": before_status},
        after={"status": new_status, "action": action},
        ip_address=get_client_ip(request),
    )
    _invalidate_admin_overview_cache()
    return {"success": True, "account_id": account_id, "action": action, "status": new_status}


@admin_router.post("/accounts/{account_id}/tier")
async def post_admin_account_tier(
    account_id: int,
    payload: AdminAccountTierPayload,
    request: Request,
) -> Dict[str, Any]:
    """Обновляет тариф, приоритет и срок действия аккаунта."""
    engine = _get_engine()
    from datetime import timedelta
    from core.db.accounts_repo import get_account_by_id, upgrade_account_tier_and_priority

    clean_tier = str(payload.tier or "").strip().lower()
    if clean_tier not in ("free", "paid", "vip", "admin"):
        raise HTTPException(status_code=422, detail="Допустимые тарифы: free, paid, vip, admin")

    before_acc = await get_account_by_id(account_id, engine=engine)
    if before_acc is None:
        raise HTTPException(status_code=404, detail="Аккаунт не найден")

    expires_at = None
    if payload.expires_days is not None and int(payload.expires_days) > 0:
        expires_at = datetime.utcnow() + timedelta(days=int(payload.expires_days))

    updated = await upgrade_account_tier_and_priority(
        account_id,
        tier=clean_tier,
        priority_score=payload.priority_score,
        expires_at=expires_at,
        engine=engine,
    )
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        account_id,
        actor,
        "admin_account_tier",
        target=clean_tier,
        before={"tier": before_acc.tier, "priority_score": before_acc.priority_score},
        after={"tier": updated.tier, "priority_score": updated.priority_score},
        ip_address=get_client_ip(request),
    )
    return {
        "success": True,
        "account_id": account_id,
        "tier": updated.tier,
        "priority_score": int(updated.priority_score),
        "expires_at": updated.expires_at.isoformat() if updated.expires_at else None,
    }


@admin_router.post("/slots/config")
async def post_admin_slots_config(
    payload: AdminSlotsConfigPayload,
    request: Request,
) -> Dict[str, Any]:
    """Оперативно обновляет лимит активных слотов и режим регистрации."""
    engine = _get_engine()
    from core.database import get_slot_capacity_stats
    from core.db.accounts_repo import (
        get_max_slots,
        promote_available_waitlist_slots,
        set_max_slots,
        set_platform_setting,
    )

    before_max = await get_max_slots(engine=engine)
    before_mode = str(getattr(settings, "REGISTRATION_MODE", "open"))

    if payload.max_active_user_slots is not None:
        val = int(payload.max_active_user_slots)
        if val < 0 or val > 10000:
            raise HTTPException(status_code=422, detail="Лимит слотов должен быть от 0 до 10000")
        await set_max_slots(val, engine=engine)

    if payload.registration_mode is not None:
        mode = str(payload.registration_mode).strip().lower()
        if mode not in ("open", "waitlist_only", "closed"):
            raise HTTPException(status_code=422, detail="Допустимые режимы: open, waitlist_only, closed")
        await set_platform_setting("registration_mode", mode, engine=engine)
        settings.REGISTRATION_MODE = mode

    slots = await get_slot_capacity_stats(engine=engine)
    promoted_from_waitlist: List[Dict[str, Any]] = []
    if (
        payload.max_active_user_slots is not None
        and int(payload.max_active_user_slots) > int(before_max)
        and int(slots.get("free_slots_left") or 0) > 0
    ):
        promoted_from_waitlist = await promote_available_waitlist_slots(engine=engine, notify=True)
        if promoted_from_waitlist:
            slots = await get_slot_capacity_stats(engine=engine, cleanup_stale=False)

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        "admin_slots_config",
        target="slots",
        before={"max_active_user_slots": before_max, "registration_mode": before_mode},
        after={"max_active_user_slots": settings.MAX_ACTIVE_USER_SLOTS, "registration_mode": settings.REGISTRATION_MODE},
        ip_address=get_client_ip(request),
    )
    _invalidate_admin_overview_cache()
    return {"success": True, "slots": slots, "promoted_from_waitlist": promoted_from_waitlist}


def remove_account_session_files(account_id: int, session_name: Optional[str] = None) -> List[str]:
    """Безопасно удаляет файлы персональной Telethon-сессии строго внутри storage/sessions/."""
    from pathlib import Path
    import core.db.engine as db_engine_mod

    acc_id = int(account_id)
    project_root = Path(db_engine_mod.PROJECT_ROOT).resolve()
    sessions_dir = (project_root / "storage" / "sessions").resolve()
    prefix = f"acc_{acc_id}"

    base_candidates: List[Path] = [(sessions_dir / prefix).resolve()]
    if session_name:
        raw_path = Path(str(session_name).strip())
        cand = raw_path if raw_path.is_absolute() else (project_root / raw_path)
        try:
            resolved = cand.resolve()
            if resolved.is_relative_to(sessions_dir) and resolved.name.startswith(prefix):
                if resolved not in base_candidates:
                    base_candidates.append(resolved)
        except Exception:
            pass

    removed: List[str] = []
    seen_files: set[Path] = set()
    suffixes = ("", ".session", ".session-journal", ".session-wal", ".session-shm")
    for base in base_candidates:
        if not base.is_relative_to(sessions_dir) or not base.name.startswith(prefix):
            continue
        for suf in suffixes:
            target = base if suf == "" else Path(f"{base}{suf}")
            try:
                res_target = target.resolve()
            except Exception:
                continue
            if res_target in seen_files:
                continue
            seen_files.add(res_target)
            if res_target.is_file():
                try:
                    res_target.unlink(missing_ok=True)
                    removed.append(res_target.name)
                except Exception as exc:
                    logger.warning("Не удалось удалить файл сессии %s: %s", res_target.name, exc)
    return removed


@admin_router.delete("/accounts/{account_id}")
async def delete_admin_account(account_id: int, request: Request) -> Dict[str, Any]:
    """Полностью удаляет пользователя, его рантайм, файлы сессии и все записи в БД (кроме superadmin)."""
    engine = _get_engine()
    from core.account_purge import purge_account_completely
    from core.database import get_slot_capacity_stats

    acc_id = int(account_id)
    try:
        del_res = await purge_account_completely(acc_id, engine=engine)
    except ValueError:
        raise HTTPException(status_code=400, detail="Нельзя удалить аккаунт суперадмина")

    if not del_res.get("deleted"):
        raise HTTPException(status_code=404, detail="Аккаунт не найден")

    snap = del_res.get("snapshot") or {}
    removed_files = del_res.get("session_files_removed") or []

    actor = await get_admin_actor(request=request) or "admin"
    try:
        from core.admin_observer import notify_account_lifecycle
        notify_account_lifecycle(
            "Удаление аккаунта",
            acc_id,
            {"TG ID": snap.get("owner_tg_id"), "Ник": snap.get("nickname"), "Актор": actor},
        )
    except Exception:
        pass
    await log_admin_action(
        engine,
        1,
        actor,
        "account_delete",
        target=f"account:{acc_id}",
        before={
            "owner_tg_id": snap.get("owner_tg_id"),
            "nickname": snap.get("nickname"),
            "status_before": snap.get("status"),
        },
        after={
            "deleted_rows": int(del_res.get("deleted_rows", 0)),
            "session_files_removed": len(removed_files),
        },
        ip_address=get_client_ip(request),
    )
    from core.db.accounts_repo import promote_available_waitlist_slots
    promoted_from_waitlist = await promote_available_waitlist_slots(engine=engine, notify=True)
    slots = await get_slot_capacity_stats(engine=engine, cleanup_stale=False)
    _invalidate_admin_overview_cache()
    return {
        "success": True,
        "deleted_account_id": acc_id,
        "deleted_rows": int(del_res.get("deleted_rows", 0)),
        "session_files_removed": len(removed_files),
        "slots": slots,
        "promoted_from_waitlist": promoted_from_waitlist,
    }


@admin_router.get("/events")
async def get_admin_events():
    """Возвращает состояние сезонных игровых событий."""
    from core.event_lifecycle import event_lifecycle_service

    engine = getattr(bot_context, "db_engine", None) or get_engine()
    if not getattr(event_lifecycle_service, "_loaded", False):
        await event_lifecycle_service.load_from_db(db_engine=engine)
    return {"events": event_lifecycle_service.get_all_events_state()}


class AdminEventActionPayload(BaseModel):
    action: Literal["enable", "disable", "reset", "check"] = "reset"


@admin_router.post("/events/{event_key}/state")
async def post_admin_event_state(
    event_key: str,
    payload: AdminEventActionPayload,
    request: Request,
):
    """Ручное управление статусом сезонного события или немедленная проверка."""
    from core.event_lifecycle import event_lifecycle_service
    from core.lifecycle_manager import lifecycle_manager

    engine = getattr(bot_context, "db_engine", None) or get_engine()
    if not getattr(event_lifecycle_service, "_loaded", False):
        await event_lifecycle_service.load_from_db(db_engine=engine)

    key = str(event_key or "").strip().lower()
    if not key:
        raise HTTPException(status_code=422, detail="event_key is required")

    before = event_lifecycle_service.get_event_state(key)
    check_res: Optional[Dict[str, Any]] = None
    if payload.action == "enable":
        after = await event_lifecycle_service.set_manual_override(key, True, db_engine=engine)
    elif payload.action == "disable":
        after = await event_lifecycle_service.set_manual_override(key, False, db_engine=engine)
    elif payload.action == "reset":
        after = await event_lifecycle_service.set_manual_override(key, None, db_engine=engine)
    else:
        check_res = await event_lifecycle_service.run_global_check(
            lifecycle_manager=lifecycle_manager,
            db_engine=engine,
        )
        after = event_lifecycle_service.get_event_state(key)

    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        f"event_{payload.action}",
        target=f"event:{key}",
        before=before,
        after=after,
        ip_address=get_client_ip(request),
    )
    return {"success": True, "event": after, "check": check_res}


class ChannelSubscriptionPayload(BaseModel):
    enabled: Optional[bool] = None
    channel_username: Optional[str] = None
    channel_url: Optional[str] = None
    grace_hours: Optional[int] = None
    test_tg_ids: Optional[Any] = None
    exempt_tg_ids: Optional[Any] = None


@admin_router.get("/channel-subscription")
async def get_admin_channel_subscription() -> Dict[str, Any]:
    """Возвращает настройки и статистику обязательной подписки на канал."""
    from core.channel_subscription import channel_subscription_service, get_next_audit_at
    from core.runtime_registry import get_lifecycle_manager

    engine = _get_engine()
    cfg = await channel_subscription_service.get_settings(db_engine=engine, force_db=True)
    async with get_session(engine) as session:
        paused_count = (
            await session.execute(
                select(func.count(Account.id)).where(Account.subscription_paused_at.is_not(None))
            )
        ).scalar_one()
    mgr = get_lifecycle_manager()
    sched = getattr(mgr, "scheduler", None) if mgr is not None else None
    return {
        "enabled": bool(cfg["enabled"]),
        "channel_username": cfg["channel_username"],
        "channel_url": cfg["channel_url"],
        "grace_hours": int(cfg["grace_hours"]),
        "test_tg_ids": list(cfg.get("test_tg_ids") or []),
        "test_tg_ids_raw": str(cfg.get("test_tg_ids_raw") or ""),
        "exempt_tg_ids": list(cfg.get("exempt_tg_ids") or []),
        "exempt_tg_ids_raw": str(cfg.get("exempt_tg_ids_raw") or ""),
        "scope_mode": str(cfg.get("scope_mode") or "all_users"),
        "paused_count": int(paused_count or 0),
        "last_audit_at": channel_subscription_service.get_last_audit_at(),
        "next_audit_at": get_next_audit_at(sched),
        "last_error": channel_subscription_service.get_last_error(),
        "last_audit_errors": channel_subscription_service.get_last_audit_errors(),
        "bot_source": channel_subscription_service.get_last_bot_source(),
    }


@admin_router.post("/channel-subscription")
async def post_admin_channel_subscription(
    payload: ChannelSubscriptionPayload,
    request: Request,
) -> Dict[str, Any]:
    """Сохраняет настройки обязательной подписки на канал и запускает аудит или снятие пауз."""
    from core.channel_subscription import channel_subscription_service
    from core.runtime_registry import get_lifecycle_manager

    engine = _get_engine()
    before = await channel_subscription_service.get_settings(db_engine=engine, force_db=True)
    try:
        after = await channel_subscription_service.update_settings(
            enabled=payload.enabled,
            channel_username=payload.channel_username,
            channel_url=payload.channel_url,
            grace_hours=payload.grace_hours,
            test_tg_ids=payload.test_tg_ids,
            exempt_tg_ids=payload.exempt_tg_ids,
            db_engine=engine,
            lifecycle_manager=get_lifecycle_manager(),
            trigger_audit=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        "channel_subscription_config",
        target="platform_settings:channel_sub",
        before=before,
        after=after,
        ip_address=get_client_ip(request),
    )
    return {"success": True, **after}


@admin_router.post("/channel-subscription/check-now")
async def post_admin_channel_subscription_check_now(request: Request) -> Dict[str, Any]:
    """Принудительно запускает глобальный цикл проверки подписки на канал."""
    from core.channel_subscription import channel_subscription_service
    from core.runtime_registry import get_lifecycle_manager

    engine = _get_engine()
    stats = await channel_subscription_service.run_global_subscription_audit(
        db_engine=engine,
        lifecycle_manager=get_lifecycle_manager(),
    )
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        "channel_subscription_check_now",
        target="platform_settings:channel_sub",
        after=stats,
        ip_address=get_client_ip(request),
    )
    return {"success": True, **stats}


_CATALOG_SYNC_ENDPOINT_LOCK: Optional[asyncio.Lock] = None


def _get_catalog_sync_lock() -> asyncio.Lock:
    global _CATALOG_SYNC_ENDPOINT_LOCK
    if _CATALOG_SYNC_ENDPOINT_LOCK is None:
        _CATALOG_SYNC_ENDPOINT_LOCK = asyncio.Lock()
    return _CATALOG_SYNC_ENDPOINT_LOCK


@admin_router.get("/catalog/status")
async def get_admin_catalog_status() -> Dict[str, Any]:
    """Возвращает текущее состояние каталога боссов и статус последней синхронизации."""
    import json
    from pathlib import Path
    from core.catalog_sync import get_catalog_sync_service

    svc = get_catalog_sync_service()
    bosses_path = Path(__file__).resolve().parent.parent / "storage" / "bosses_catalog.json"
    bosses_count = 0
    catalog_mtime = None
    if bosses_path.exists():
        try:
            loaded = json.loads(bosses_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                bosses_count = len(loaded)
        except Exception:
            bosses_count = 0
        try:
            from datetime import datetime, timezone
            catalog_mtime = datetime.fromtimestamp(
                bosses_path.stat().st_mtime, tz=timezone.utc
            ).isoformat()
        except OSError:
            catalog_mtime = None

    from core.runtime_registry import get_lifecycle_manager

    acc_used, active_client, _ = svc._resolve_active_http_client_with_meta(
        lifecycle_manager=get_lifecycle_manager(),
    )
    return {
        "success": True,
        "status": svc.last_status,
        "client_found": active_client is not None,
        "account_id_used": acc_used,
        "warnings": [svc.last_error] if svc.last_error else [],
        "bosses_count": bosses_count,
        "catalog_updated_at": catalog_mtime,
        "last_sync_at": svc.last_sync_at,
        "last_status": svc.last_status,
        "last_error": svc.last_error,
        "in_progress": _get_catalog_sync_lock().locked(),
    }


class ProxyPoolConfigPayload(BaseModel):
    checker_enabled: bool
    redirect_enabled: bool


@admin_router.get("/proxy-pool/status")
async def get_admin_proxy_pool_status() -> Dict[str, Any]:
    """Возвращает текущее состояние и метрики ProxyPool."""
    from core.proxy_pool import proxy_pool_manager

    return proxy_pool_manager.get_status()


@admin_router.post("/proxy-pool/config")
async def post_admin_proxy_pool_config(payload: ProxyPoolConfigPayload, request: Request) -> Dict[str, Any]:
    """Обновляет тумблеры ProxyPool, сохраняет их в БД и возвращает актуальный статус."""
    from core.proxy_pool import proxy_pool_manager

    if payload.redirect_enabled and not payload.checker_enabled:
        raise HTTPException(status_code=400, detail="Нельзя включить редирект при выключенной проверке прокси")

    before = proxy_pool_manager.get_status()
    try:
        after = await proxy_pool_manager.configure(
            checker_enabled=payload.checker_enabled,
            redirect_enabled=payload.redirect_enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    engine = _get_engine()
    await proxy_pool_manager.save_to_db(engine=engine)
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        "proxy_pool_config",
        target="proxy_pool",
        before={"checker_enabled": before.get("checker_enabled"), "redirect_enabled": before.get("redirect_enabled")},
        after={"checker_enabled": after.get("checker_enabled"), "redirect_enabled": after.get("redirect_enabled")},
        ip_address=get_client_ip(request),
    )
    return after


@admin_router.post("/proxy-pool/refresh")
async def post_admin_proxy_pool_refresh(request: Request) -> Dict[str, Any]:
    """Запускает внеочередной цикл проверки ProxyPool."""
    from core.proxy_pool import proxy_pool_manager

    if not proxy_pool_manager.checker_enabled:
        raise HTTPException(status_code=400, detail="Сначала включите сбор и проверку прокси")

    st = await proxy_pool_manager.run_check_cycle()
    engine = _get_engine()
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        "proxy_pool_refresh",
        target="proxy_pool",
        after={"active_count": st.get("active_count"), "quarantined_count": st.get("quarantined_count")},
        ip_address=get_client_ip(request),
    )
    return st


@admin_router.post("/catalog/sync")
async def post_admin_catalog_sync(request: Request) -> Dict[str, Any]:
    """Запускает синхронизацию боссов, режимов и наград из game_api и @itheprison."""
    from core.catalog_sync import get_catalog_sync_service
    from core.runtime_registry import get_lifecycle_manager

    lock = _get_catalog_sync_lock()
    if lock.locked():
        raise HTTPException(status_code=409, detail="Синхронизация каталога уже выполняется")

    svc = get_catalog_sync_service()
    try:
        async with lock:
            result = await svc.sync_bosses_and_rewards(
                lifecycle_manager=get_lifecycle_manager(),
            )
    except Exception as exc:
        logger.exception("[ADMIN] Ошибка при синхронизации каталога: %s", exc)
        return {
            "success": False,
            "ok": False,
            "status": "error",
            "client_found": False,
            "account_id_used": None,
            "error": str(exc),
            "warnings": [f"catalog_sync_error: {exc}"],
        }

    engine = _get_engine()
    actor = await get_admin_actor(request=request) or "admin"
    await log_admin_action(
        engine,
        1,
        actor,
        "catalog_sync",
        target="catalog:bosses_and_rewards",
        after=result,
        ip_address=get_client_ip(request),
    )
    is_ok = bool(result.get("status") not in ("no_client", "error"))
    return {"success": is_ok, **result}

