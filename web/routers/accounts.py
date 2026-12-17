"""Роутер профиля пользователя, саморегистрации, слотов и листа ожидания."""

from __future__ import annotations

import hmac
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select

from bot.handlers import bot_context
from core.config import settings
from core.database import (
    ensure_primary_admin_account,
    get_account_by_id,
    get_account_by_tg_id,
    get_engine,
    get_session,
    get_slot_capacity_stats,
    get_waitlist_position,
    register_or_get_telegram_user,
)
from core.db.accounts_repo import touch_webapp_open
from core.models import Account, SessionData
from core.onboarding import (
    OnboardingError,
    TelegramOnboardingManager,
    connect_account_via_game_input,
    telegram_onboarding_manager,
)
from core.runtime_registry import get_lifecycle_manager
from web.auth import (
    AuthPrincipal,
    is_admin_token_allowed,
    parse_telegram_init_data,
    resolve_auth_principal,
)

public_subrouter = APIRouter(tags=["account"])


def _resolve_db_engine():
    return getattr(bot_context, "db_engine", None) or get_engine()


async def _require_account_caller(
    request: Request,
    x_telegram_init_data: Optional[str],
    x_admin_token: Optional[str],
) -> AuthPrincipal:
    from web.auth import _log_auth_failure, _verify_init_data_hmac_and_date_with_reason

    if x_admin_token:
        if not is_admin_token_allowed():
            if not x_telegram_init_data:
                _log_auth_failure(request, status.HTTP_403_FORBIDDEN, "invalid_admin_token")
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Admin access disabled with insecure default token",
                )
        elif settings.WEB_ADMIN_TOKEN and hmac.compare_digest(x_admin_token, settings.WEB_ADMIN_TOKEN):
            principal = await resolve_auth_principal(request=request, x_admin_token=x_admin_token)
            if principal is not None:
                return principal
        if not x_telegram_init_data:
            _log_auth_failure(request, status.HTTP_401_UNAUTHORIZED, "invalid_admin_token")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Invalid admin token")

    if x_telegram_init_data:
        principal = await resolve_auth_principal(request=request, x_telegram_init_data=x_telegram_init_data)
        if principal is None:
            _, reason, tg_id_hint, age_sec = _verify_init_data_hmac_and_date_with_reason(
                x_telegram_init_data, settings.TG_BOT_TOKEN
            )
            if reason in ("expired_auth_date", "future_auth_date"):
                _log_auth_failure(
                    request,
                    status.HTTP_401_UNAUTHORIZED,
                    reason,
                    tg_id=tg_id_hint,
                    auth_date_age_sec=age_sec,
                )
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"Unauthorized: {reason}",
                )
            _log_auth_failure(
                request,
                status.HTTP_403_FORBIDDEN,
                reason if reason != "ok" else "bad_hmac",
                tg_id=tg_id_hint,
                auth_date_age_sec=age_sec,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Invalid Telegram WebApp signature",
            )
        return principal

    _log_auth_failure(request, status.HTTP_401_UNAUTHORIZED, "missing_init_data")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Authentication required (X-Telegram-Init-Data or X-Admin-Token)",
    )


@public_subrouter.get("/account/me")
async def get_account_me(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Возвращает профиль доступа текущего Telegram-пользователя или суперадмина и сводку слотов."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()

    if getattr(principal, "is_demo", False):
        donor_id = int(principal.account_id or getattr(settings, "DEMO_DEFAULT_ACCOUNT_ID", 30) or 30)
        donor_acc = await get_account_by_id(donor_id, engine=eng)
        slots = await get_slot_capacity_stats(engine=eng, cleanup_stale=False)
        cur_offer_ver = str(getattr(settings, "CURRENT_TERMS_VERSION", "v1") or "v1").strip()
        return {
            "ok": True,
            "registered": True,
            "account_id": donor_id,
            "tg_id": principal.tg_id,
            "role": "demo",
            "status": "active",
            "tier": "demo",
            "priority_score": 0,
            "waitlist_position": None,
            "is_superadmin": False,
            "is_demo": True,
            "demo_expires_at": getattr(principal, "demo_expires_at", None),
            "nickname": getattr(donor_acc, "nickname", None) if donor_acc is not None else f"Демо #{donor_id}",
            "has_game_session": True,
            "has_tg_session": False,
            "offer_accepted": True,
            "offer_accepted_version": cur_offer_ver,
            "current_offer_version": cur_offer_ver,
            "onboarding_step": "completed",
            "requires_onboarding": False,
            "is_running": True,
            "telethon_available": False,
            "slots": slots,
            "channel_sub_required": False,
            "channel_subscribed": True,
            "subscription_paused": False,
        }

    acc = None
    if principal.tg_id is not None:
        acc = await get_account_by_tg_id(principal.tg_id, engine=eng)
    if acc is None and principal.account_id is not None:
        acc = await get_account_by_id(principal.account_id, engine=eng)

    waitlist_pos = None
    if acc is not None and acc.status == "waitlisted":
        waitlist_pos = await get_waitlist_position(acc.id, engine=eng)

    has_game_session = False
    has_tg_session = bool(acc is not None and acc.session_name)
    if acc is not None:
        if x_telegram_init_data:
            await touch_webapp_open(acc.id, throttle_sec=5.0, engine=eng)
        async with get_session(eng) as session:
            s_res = await session.execute(select(SessionData).where(SessionData.account_id == acc.id))
            sess = s_res.scalar_one_or_none()
            has_game_session = bool(sess and (sess.access_token or sess.refresh_token))

    mgr = get_lifecycle_manager()
    is_running = bool(acc is not None and mgr is not None and acc.id in getattr(mgr, "_runtimes", {}))
    slots = await get_slot_capacity_stats(engine=eng, cleanup_stale=False)
    cur_offer_ver = str(getattr(settings, "CURRENT_TERMS_VERSION", "v1") or "v1").strip()
    acc_offer_ver = getattr(acc, "terms_version", None) if acc is not None else None
    offer_accepted = bool(
        principal.is_superadmin
        or (
            acc is not None
            and getattr(acc, "terms_accepted_at", None) is not None
            and str(acc_offer_ver or cur_offer_ver) == cur_offer_ver
        )
    )
    ob_st = telegram_onboarding_manager.get_onboarding_status(
        acc,
        has_game_session=has_game_session,
        tg_user_id=principal.tg_id,
    )
    sub_ctx = await _get_subscription_context(principal, acc, eng)
    eff_step = ob_st.get("onboarding_step")
    if eff_step not in ("offer", "completed") and sub_ctx["channel_sub_required"] and not sub_ctx["channel_subscribed"]:
        eff_step = "subscribe_channel"
    return {
        "ok": True,
        "registered": acc is not None,
        "account_id": acc.id if acc is not None else principal.account_id,
        "tg_id": principal.tg_id,
        "role": acc.role if acc is not None else principal.role,
        "status": acc.status if acc is not None else principal.account_status,
        "tier": acc.tier if acc is not None else principal.tier,
        "priority_score": int(acc.priority_score) if acc is not None else 0,
        "waitlist_position": waitlist_pos,
        "is_superadmin": bool(principal.is_superadmin),
        "is_demo": False,
        "demo_expires_at": None,
        "nickname": acc.nickname if acc is not None else None,
        "has_game_session": has_game_session,
        "has_tg_session": has_tg_session,
        "offer_accepted": offer_accepted,
        "offer_accepted_version": acc_offer_ver,
        "current_offer_version": cur_offer_ver,
        "onboarding_step": eff_step,
        "requires_onboarding": bool(not (acc is not None and (acc.status == "active" or principal.is_superadmin))),
        "is_running": is_running,
        "telethon_available": TelegramOnboardingManager.is_telethon_available(),
        "slots": slots,
        **sub_ctx,
    }


async def _get_subscription_context(
    principal: Any,
    acc: Optional[Account],
    eng: Any,
) -> Dict[str, Any]:
    from datetime import datetime, timedelta, timezone
    from core.channel_subscription import channel_subscription_service

    cfg = await channel_subscription_service.get_settings(db_engine=eng)
    targeted = channel_subscription_service.is_user_targeted(
        principal.tg_id,
        account_id=acc.id if acc is not None else principal.account_id,
        settings_dict=cfg,
    ) and not bool(getattr(principal, "is_superadmin", False))

    if targeted and principal.tg_id is not None:
        member_st = await channel_subscription_service.check_member_status(int(principal.tg_id), db_engine=eng)
        subscribed = member_st != "unsubscribed"
    else:
        subscribed = True

    paused_at = getattr(acc, "subscription_paused_at", None) if acc is not None else None
    sub_paused = bool(paused_at is not None) and targeted
    del_in_sec: Optional[int] = None
    paused_at_iso: Optional[str] = None
    if sub_paused and paused_at is not None:
        p_aware = paused_at if paused_at.tzinfo is not None else paused_at.replace(tzinfo=timezone.utc)
        paused_at_iso = p_aware.isoformat()
        deadline = p_aware + timedelta(hours=int(cfg["grace_hours"]))
        del_in_sec = max(0, int((deadline - datetime.now(timezone.utc)).total_seconds()))

    return {
        "channel_sub_required": bool(targeted),
        "channel_subscribed": bool(subscribed),
        "channel_username": cfg["channel_username"],
        "channel_url": cfg["channel_url"],
        "subscription_paused": sub_paused,
        "subscription_paused_at": paused_at_iso,
        "subscription_delete_in_sec": del_in_sec,
    }


async def _ensure_channel_subscription_gate(principal: Any, acc: Optional[Account], eng: Any) -> None:
    sub_ctx = await _get_subscription_context(principal, acc, eng)
    if sub_ctx["channel_sub_required"] and not sub_ctx["channel_subscribed"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "detail": "subscription_required",
                "code": "subscription_required",
                "channel_url": sub_ctx["channel_url"],
                "channel_username": sub_ctx["channel_username"],
            },
        )


@public_subrouter.post("/account/accept-offer")
async def post_account_accept_offer(
    request: Request,
    payload: Dict[str, Any] = Body(default_factory=dict),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Фиксирует принятие пользовательского соглашения строго до авторизации."""
    from datetime import datetime
    from sqlalchemy import or_, update

    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    cur_ver = str((payload or {}).get("version") or getattr(settings, "CURRENT_TERMS_VERSION", "v1") or "v1").strip()[:32]
    now_dt = datetime.utcnow()

    async with get_session(eng) as session:
        upd_res = await session.execute(
            update(Account)
            .where(
                Account.id == acc.id,
                or_(
                    Account.terms_accepted_at.is_(None),
                    Account.terms_version.is_(None),
                    Account.terms_version != cur_ver,
                ),
            )
            .values(terms_accepted_at=now_dt, terms_version=cur_ver)
        )
        await session.commit()

    if int(getattr(upd_res, "rowcount", 0) or 0) == 1:
        try:
            from core.admin_observer import notify_terms_accepted
            notify_terms_accepted(
                account_id=int(acc.id),
                tg_id=getattr(acc, "owner_tg_id", None),
                username=getattr(acc, "owner_username", None),
                version=cur_ver,
                full_name=getattr(principal, "full_name", None),
                nickname=getattr(acc, "nickname", None),
                game_user_id=getattr(acc, "game_user_id", None),
            )
        except Exception:
            pass

    return {
        "success": True,
        "offer_accepted": True,
        "terms_version": cur_ver,
        "terms_accepted_at": now_dt.isoformat(),
    }


@public_subrouter.post("/account/register")
async def post_account_register(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Открытая саморегистрация из Telegram Mini App (выделяет слот или ставит в лист ожидания)."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()

    if principal.actor_type == "admin_token" and principal.tg_id is None:
        acc = await ensure_primary_admin_account(engine=eng)
        slots = await get_slot_capacity_stats(engine=eng, cleanup_stale=False)
        return {
            "ok": True,
            "registered": True,
            "created": False,
            "account_id": acc.id,
            "tg_id": acc.owner_tg_id,
            "role": acc.role,
            "status": acc.status,
            "tier": acc.tier,
            "priority_score": int(acc.priority_score),
            "waitlist_position": None,
            "registration_closed": False,
            "is_superadmin": True,
            "slots": slots,
        }

    username: Optional[str] = None
    nickname: Optional[str] = None
    if x_telegram_init_data:
        parsed = parse_telegram_init_data(x_telegram_init_data, settings.TG_BOT_TOKEN)
        if parsed and isinstance(parsed.get("user"), dict):
            user_obj = parsed["user"]
            username = user_obj.get("username")
            first_name = str(user_obj.get("first_name") or "").strip()
            last_name = str(user_obj.get("last_name") or "").strip()
            nickname = " ".join(p for p in (first_name, last_name) if p) or None

    res = await register_or_get_telegram_user(
        tg_id=int(principal.tg_id),
        username=username,
        nickname=nickname,
        engine=eng,
    )
    acc = res["account"]
    if acc is not None and x_telegram_init_data:
        await touch_webapp_open(acc.id, force=bool(res.get("created")), throttle_sec=5.0, engine=eng)
    if res.get("created") and principal.tg_id is not None:
        from core.admin_observer import notify_first_webapp_open
        notify_first_webapp_open(
            tg_id=int(principal.tg_id),
            username=username,
            full_name=nickname,
            account_id=res.get("account_id"),
            platform="telegram_webapp",
        )
    return {
        "ok": not res["registration_closed"],
        "registered": acc is not None,
        "created": bool(res["created"]),
        "account_id": res["account_id"],
        "tg_id": principal.tg_id,
        "role": res["role"],
        "status": res["status"],
        "tier": res["tier"],
        "priority_score": int(res["priority_score"]),
        "waitlist_position": res["waitlist_position"],
        "registration_closed": bool(res["registration_closed"]),
        "is_superadmin": bool(res["role"] == "superadmin"),
        "slots": res["slots"],
    }


class InitDataConnectPayload(BaseModel):
    raw_input: Optional[str] = None
    init_data: Optional[str] = None
    url: Optional[str] = None


class TgPhoneStartPayload(BaseModel):
    phone: str


class TgPhoneVerifyPayload(BaseModel):
    flow_id: str
    code: Optional[str] = None
    password: Optional[str] = None


class TgQrPollPayload(BaseModel):
    flow_id: str
    password: Optional[str] = None


class TgCancelPayload(BaseModel):
    flow_id: Optional[str] = None


class OnboardingPhoneVerifyPayload(BaseModel):
    flow_id: Optional[str] = None
    code: Optional[str] = None
    password: Optional[str] = None


class OnboardingPhone2faPayload(BaseModel):
    password: str
    flow_id: Optional[str] = None


async def _resolve_connectable_account(principal: AuthPrincipal, eng: Any) -> Account:
    acc = None
    if principal.tg_id is not None:
        acc = await get_account_by_tg_id(principal.tg_id, engine=eng)
    if acc is None and principal.account_id is not None:
        acc = await get_account_by_id(principal.account_id, engine=eng)
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Аккаунт не зарегистрирован")
    if acc.status in ("waitlisted", "suspended") and not principal.is_superadmin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Подключение недоступно для текущего статуса аккаунта",
        )
    return acc


def _raise_onboarding_http(exc: OnboardingError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.message)


@public_subrouter.post("/account/connect/init-data")
async def post_account_connect_init_data(
    payload: InitDataConnectPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Подключение или переподключение игрового аккаунта по ссылке WebView, initData или refreshToken."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    await _ensure_channel_subscription_gate(principal, acc, eng)
    raw = payload.raw_input or payload.init_data or payload.url or ""
    try:
        res = await connect_account_via_game_input(
            acc.id,
            raw,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        if isinstance(res, dict) and res.get("success", True):
            from core.admin_observer import notify_user_authorized
            notify_user_authorized(
                account_id=int(acc.id),
                tg_id=getattr(acc, "owner_tg_id", None),
                username=getattr(acc, "owner_username", None),
                full_name=getattr(acc, "nickname", None),
                game_user_id=res.get("game_user_id"),
                nickname=res.get("nickname"),
                method="init_data",
                is_new=bool(getattr(acc, "game_user_id", None) is None),
            )
        return res
    except OnboardingError as exc:
        _raise_onboarding_http(exc)


@public_subrouter.post("/account/connect/tg/phone/start")
async def post_account_connect_tg_phone_start(
    payload: TgPhoneStartPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    await _ensure_channel_subscription_gate(principal, acc, eng)
    try:
        res = await telegram_onboarding_manager.start_phone_login(acc.id, payload.phone)
        return {"success": True, **res}
    except OnboardingError as exc:
        _raise_onboarding_http(exc)


@public_subrouter.post("/account/connect/tg/phone/verify")
async def post_account_connect_tg_phone_verify(
    payload: TgPhoneVerifyPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    try:
        res = await telegram_onboarding_manager.verify_phone_code(
            acc.id,
            payload.flow_id,
            code=payload.code,
            password=payload.password,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        if isinstance(res, dict) and res.get("status") in ("connected", "ok", "authorized", None) and res.get("game_user_id"):
            from core.admin_observer import notify_user_authorized
            notify_user_authorized(
                account_id=int(acc.id),
                tg_id=getattr(acc, "owner_tg_id", None),
                username=getattr(acc, "owner_username", None),
                full_name=getattr(acc, "nickname", None),
                game_user_id=res.get("game_user_id"),
                nickname=res.get("nickname"),
                method="tg_phone",
                is_new=bool(getattr(acc, "game_user_id", None) is None),
            )
        return {"success": True, **res}
    except OnboardingError as exc:
        _raise_onboarding_http(exc)


@public_subrouter.post("/account/connect/tg/qr/start")
async def post_account_connect_tg_qr_start(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    if not principal.is_superadmin and getattr(acc, "terms_accepted_at", None) is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Сначала примите пользовательское соглашение.",
        )
    await _ensure_channel_subscription_gate(principal, acc, eng)
    try:
        res = await telegram_onboarding_manager.start_qr_login(
            acc.id,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        return {"success": True, **res}
    except OnboardingError as exc:
        _raise_onboarding_http(exc)


@public_subrouter.post("/account/connect/tg/qr/poll")
async def post_account_connect_tg_qr_poll(
    payload: TgQrPollPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    try:
        res = await telegram_onboarding_manager.poll_qr_login(
            acc.id,
            payload.flow_id,
            password=payload.password,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        if isinstance(res, dict) and res.get("game_user_id"):
            from core.admin_observer import notify_user_authorized
            notify_user_authorized(
                account_id=int(acc.id),
                tg_id=getattr(acc, "owner_tg_id", None),
                username=getattr(acc, "owner_username", None),
                full_name=getattr(acc, "nickname", None),
                game_user_id=res.get("game_user_id"),
                nickname=res.get("nickname"),
                method="tg_qr",
                is_new=bool(getattr(acc, "game_user_id", None) is None),
            )
        return {"success": True, **res}
    except OnboardingError as exc:
        _raise_onboarding_http(exc)


@public_subrouter.post("/account/connect/cancel")
async def post_account_connect_cancel(
    request: Request,
    payload: Optional[TgCancelPayload] = Body(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    await telegram_onboarding_manager.cancel_flow(acc.id, flow_id=payload.flow_id if payload else None)
    return {"success": True}


@public_subrouter.post("/account/disconnect")
async def post_account_disconnect(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Останавливает рантайм аккаунта, очищает токены и переводит в pending_auth."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)

    await telegram_onboarding_manager.cancel_flow(acc.id)
    mgr = get_lifecycle_manager()
    if mgr is not None and acc.id in getattr(mgr, "_runtimes", {}):
        await mgr.stop_account(acc.id)

    async with get_session(eng) as session:
        s_res = await session.execute(select(SessionData).where(SessionData.account_id == acc.id))
        sess = s_res.scalar_one_or_none()
        if sess is not None:
            sess.access_token = None
            sess.refresh_token = None
            sess.init_data = None
            sess.access_exp = 0
        a_res = await session.execute(select(Account).where(Account.id == acc.id))
        db_acc = a_res.scalar_one_or_none()
        if db_acc is not None:
            db_acc.session_name = None
            if db_acc.role != "superadmin":
                db_acc.status = "pending_auth"
                db_acc.is_active = True

    return {
        "success": True,
        "account_id": acc.id,
        "status": "active" if acc.role == "superadmin" else "pending_auth",
    }


def _onboarding_error_response(exc: OnboardingError) -> JSONResponse:
    payload: Dict[str, Any] = {
        "success": False,
        "detail": exc.message,
        "code": exc.code,
    }
    if exc.flood_wait_sec is not None:
        payload["flood_wait_sec"] = int(exc.flood_wait_sec)
    return JSONResponse(status_code=exc.status_code, content=payload)


@public_subrouter.get("/onboarding/status")
async def get_onboarding_status_route(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Возвращает текущий шаг онбординга, состояние phone/2FA/QR потока и принятый контакт."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = None
    if principal.tg_id is not None:
        acc = await get_account_by_tg_id(principal.tg_id, engine=eng)
    if acc is None and principal.account_id is not None:
        acc = await get_account_by_id(principal.account_id, engine=eng)

    has_game_session = False
    if acc is not None:
        if x_telegram_init_data:
            await touch_webapp_open(acc.id, throttle_sec=5.0, engine=eng)
        async with get_session(eng) as session:
            s_res = await session.execute(select(SessionData).where(SessionData.account_id == acc.id))
            sess = s_res.scalar_one_or_none()
            has_game_session = bool(sess and (sess.access_token or sess.refresh_token))

    st = telegram_onboarding_manager.get_onboarding_status(
        acc,
        has_game_session=has_game_session,
        tg_user_id=principal.tg_id,
    )
    sub_ctx = await _get_subscription_context(principal, acc, eng)
    if st.get("onboarding_step") not in ("offer", "completed") and sub_ctx["channel_sub_required"] and not sub_ctx["channel_subscribed"]:
        st["onboarding_step"] = "subscribe_channel"
    return {
        "success": True,
        "registered": acc is not None,
        "account_id": acc.id if acc is not None else principal.account_id,
        "status": acc.status if acc is not None else principal.account_status,
        "telethon_available": TelegramOnboardingManager.is_telethon_available(),
        **st,
        **sub_ctx,
    }


@public_subrouter.post("/account/subscription/check")
async def post_account_subscription_check(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Проверяет подписку пользователя на канал и при необходимости снимает аккаунт с паузы."""
    from core.channel_subscription import channel_subscription_service

    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    if principal.tg_id is None:
        cfg = await channel_subscription_service.get_settings(db_engine=eng)
        return {
            "subscribed": True,
            "resumed": False,
            "channel_url": cfg["channel_url"],
            "channel_username": cfg["channel_username"],
        }
    res = await channel_subscription_service.verify_user_now(
        int(principal.tg_id),
        db_engine=eng,
        lifecycle_manager=get_lifecycle_manager(),
    )
    return {
        "subscribed": bool(res.get("subscribed", False)),
        "resumed": bool(res.get("resumed", False)),
        "channel_url": str(res.get("channel_url") or ""),
        "channel_username": str(res.get("channel_username") or ""),
    }


@public_subrouter.post("/onboarding/phone/start")
async def post_onboarding_phone_start(
    payload: TgPhoneStartPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    if not principal.is_superadmin and getattr(acc, "terms_accepted_at", None) is None:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "success": False,
                "detail": "Сначала примите пользовательское соглашение.",
                "code": "offer_required",
                "onboarding_step": "offer",
            },
        )
    sub_ctx = await _get_subscription_context(principal, acc, eng)
    if sub_ctx["channel_sub_required"] and not sub_ctx["channel_subscribed"]:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "success": False,
                "detail": "subscription_required",
                "code": "subscription_required",
                "onboarding_step": "subscribe_channel",
                "channel_url": sub_ctx["channel_url"],
                "channel_username": sub_ctx["channel_username"],
            },
        )
    try:
        res = await telegram_onboarding_manager.start_phone_login(acc.id, payload.phone)
        return {"success": True, **res}
    except OnboardingError as exc:
        return _onboarding_error_response(exc)


@public_subrouter.post("/onboarding/phone/verify")
async def post_onboarding_phone_verify(
    payload: OnboardingPhoneVerifyPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    try:
        res = await telegram_onboarding_manager.verify_phone_code(
            acc.id,
            flow_id=payload.flow_id,
            code=payload.code,
            password=payload.password,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        if isinstance(res, dict) and res.get("game_user_id"):
            from core.admin_observer import notify_user_authorized
            notify_user_authorized(
                account_id=int(acc.id),
                tg_id=getattr(acc, "owner_tg_id", None),
                username=getattr(acc, "owner_username", None),
                full_name=getattr(acc, "nickname", None),
                game_user_id=res.get("game_user_id"),
                nickname=res.get("nickname"),
                method="tg_phone",
                is_new=bool(getattr(acc, "game_user_id", None) is None),
            )
        return {"success": True, **res}
    except OnboardingError as exc:
        return _onboarding_error_response(exc)


@public_subrouter.post("/onboarding/phone/2fa")
async def post_onboarding_phone_2fa(
    payload: OnboardingPhone2faPayload,
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    try:
        res = await telegram_onboarding_manager.verify_phone_2fa(
            acc.id,
            payload.password,
            flow_id=payload.flow_id,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        if isinstance(res, dict) and res.get("game_user_id"):
            from core.admin_observer import notify_user_authorized
            notify_user_authorized(
                account_id=int(acc.id),
                tg_id=getattr(acc, "owner_tg_id", None),
                username=getattr(acc, "owner_username", None),
                full_name=getattr(acc, "nickname", None),
                game_user_id=res.get("game_user_id"),
                nickname=res.get("nickname"),
                method="tg_phone",
                is_new=bool(getattr(acc, "game_user_id", None) is None),
            )
        return {"success": True, **res}
    except OnboardingError as exc:
        return _onboarding_error_response(exc)


@public_subrouter.post("/onboarding/phone/resend")
async def post_onboarding_phone_resend(
    request: Request,
    payload: Optional[TgCancelPayload] = Body(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    try:
        res = await telegram_onboarding_manager.resend_phone_code(
            acc.id,
            flow_id=payload.flow_id if payload else None,
        )
        return {"success": True, **res}
    except OnboardingError as exc:
        return _onboarding_error_response(exc)


@public_subrouter.post("/onboarding/phone/cancel")
async def post_onboarding_phone_cancel(
    request: Request,
    payload: Optional[TgCancelPayload] = Body(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    await telegram_onboarding_manager.cancel_flow(acc.id, flow_id=payload.flow_id if payload else None)
    return {"success": True, "onboarding_step": "choose_method"}


@public_subrouter.post("/onboarding/game/retry")
async def post_onboarding_game_retry(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
):
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()
    acc = await _resolve_connectable_account(principal, eng)
    try:
        res = await telegram_onboarding_manager.retry_game_connection(
            acc.id,
            db_engine=eng,
            lifecycle_manager=get_lifecycle_manager(),
        )
        return {"success": True, **res}
    except OnboardingError as exc:
        return _onboarding_error_response(exc)
