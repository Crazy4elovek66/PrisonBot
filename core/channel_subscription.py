"""Сервис обязательной подписки на официальный Telegram-канал @obwak_channel."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

import httpx
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import settings

logger = logging.getLogger(__name__)

_KEY_REQUIRED = "channel_sub_required"
_KEY_USERNAME = "channel_sub_username"
_KEY_URL = "channel_sub_url"
_KEY_GRACE_HOURS = "channel_sub_grace_hours"
_KEY_TEST_TG_IDS = "channel_sub_test_tg_ids"
_KEY_EXEMPT_TG_IDS = "channel_sub_exempt_tg_ids"

_DEFAULT_USERNAME = "@obwak_channel"
_DEFAULT_URL = "https://t.me/obwak_channel"
_DEFAULT_GRACE_HOURS = 72
_SUBSCRIBED_CACHE_TTL_SEC = 60.0
_ADMIN_ERROR_ALERT_COOLDOWN_SEC = 900.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_bool(raw: Optional[str], default: bool = False) -> bool:
    if raw is None:
        return default
    val = str(raw).strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _normalize_username(raw: Optional[str]) -> str:
    val = str(raw or "").strip()
    if not val:
        return _DEFAULT_USERNAME
    if val.startswith("https://t.me/"):
        val = "@" + val[len("https://t.me/"):].strip("/")
    elif val.startswith("http://t.me/"):
        val = "@" + val[len("http://t.me/"):].strip("/")
    elif not val.startswith("@") and not val.lstrip("-").isdigit():
        val = "@" + val
    return val


def _normalize_url(raw: Optional[str], username: str) -> str:
    val = str(raw or "").strip()
    if val.startswith("https://") or val.startswith("http://"):
        return val
    uname = username.lstrip("@").strip()
    if uname and not uname.lstrip("-").isdigit():
        return f"https://t.me/{uname}"
    return _DEFAULT_URL


def parse_test_tg_ids(raw: Any) -> List[int]:
    """Разбирает и валидирует список тестовых Telegram ID (пусто -> [])."""
    if raw is None:
        return []
    tokens: List[Any]
    if isinstance(raw, (list, tuple, set)):
        tokens = list(raw)
    else:
        txt = str(raw).strip()
        if not txt:
            return []
        tokens = [t for t in re.split(r"[,\s]+", txt) if t]

    result: List[int] = []
    seen: set[int] = set()
    for item in tokens:
        if isinstance(item, bool):
            raise ValueError(f"Некорректный Telegram ID: {item!r}")
        if isinstance(item, int):
            val = item
        else:
            s = str(item).strip()
            if not s or not re.fullmatch(r"\d+", s):
                raise ValueError(f"Некорректный Telegram ID: {item!r}")
            val = int(s)
        if val <= 0:
            raise ValueError(f"Telegram ID должен быть положительным: {val}")
        if val not in seen:
            seen.add(val)
            result.append(val)
    return result


class ChannelSubscriptionService:
    """Управляет проверкой подписки, паузой при отписке и авто-удалением через 72 часа."""

    def __init__(self) -> None:
        self._audit_lock = asyncio.Lock()
        self._sub_cache: Dict[int, tuple[float, Literal["subscribed", "unsubscribed", "error"]]] = {}
        self._cached_settings: Optional[Dict[str, Any]] = None
        self._last_audit_at: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_error_at: Optional[str] = None
        self._last_audit_errors: int = 0
        self._last_bot_source: str = "none"
        self._last_error_alert_mono: float = 0.0
        self._http_client: Optional[httpx.AsyncClient] = None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=8.0)
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            try:
                await self._http_client.aclose()
            except Exception:
                pass
        self._http_client = None

    def _set_last_error(self, message: str) -> None:
        self._last_error = str(message)
        self._last_error_at = _utcnow().isoformat()

    def get_last_error(self) -> Optional[str]:
        return self._last_error

    def get_last_audit_errors(self) -> int:
        return int(self._last_audit_errors or 0)

    def get_last_bot_source(self) -> str:
        return str(self._last_bot_source or "none")

    def invalidate_cache(self, tg_user_id: Optional[int] = None) -> None:
        if tg_user_id is None:
            self._sub_cache.clear()
            self._cached_settings = None
        else:
            self._sub_cache.pop(int(tg_user_id), None)

    @staticmethod
    def is_admin_exempt(
        *,
        account_id: Optional[int] = None,
        tg_user_id: Optional[int] = None,
    ) -> bool:
        if account_id is not None:
            try:
                if int(account_id) == 1:
                    return True
            except (TypeError, ValueError):
                pass
        if tg_user_id is not None:
            try:
                admin_tg = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
                if admin_tg > 0 and int(tg_user_id) == admin_tg:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    def is_user_targeted(
        self,
        tg_user_id: Optional[int],
        account_id: Optional[int] = None,
        settings_dict: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Проверяет, попадает ли пользователь под действие проверки подписки с учетом exempt_tg_ids и test_tg_ids."""
        cfg = settings_dict if settings_dict is not None else (self._cached_settings or {})
        if not bool(cfg.get("enabled", False)):
            return False
        if self.is_admin_exempt(account_id=account_id, tg_user_id=tg_user_id):
            return False
        exempt_ids = cfg.get("exempt_tg_ids") or []
        if tg_user_id is not None:
            try:
                if int(tg_user_id) in exempt_ids:
                    return False
            except (TypeError, ValueError):
                pass
        test_ids = cfg.get("test_tg_ids") or []
        if not test_ids:
            return True
        if tg_user_id is None:
            return False
        try:
            return int(tg_user_id) in test_ids
        except (TypeError, ValueError):
            return False

    def _notify_admin_error_once(self, message: str) -> None:
        now_m = time.monotonic()
        if (now_m - self._last_error_alert_mono) < _ADMIN_ERROR_ALERT_COOLDOWN_SEC:
            return
        self._last_error_alert_mono = now_m
        try:
            from core.admin_observer import emit_admin_event
            emit_admin_event(
                "WARNING",
                "Канал подписки",
                message,
                dedup_key="channel_sub_api_error",
            )
        except Exception:
            pass

    async def get_settings(
        self,
        *,
        db_engine: Optional[AsyncEngine] = None,
        force_db: bool = False,
    ) -> Dict[str, Any]:
        if self._cached_settings is not None and not force_db:
            return dict(self._cached_settings)

        from core.db.accounts_repo import get_platform_setting

        raw_req = await get_platform_setting(_KEY_REQUIRED, engine=db_engine)
        raw_user = await get_platform_setting(_KEY_USERNAME, engine=db_engine)
        raw_url = await get_platform_setting(_KEY_URL, engine=db_engine)
        raw_grace = await get_platform_setting(_KEY_GRACE_HOURS, engine=db_engine)
        raw_test_ids = await get_platform_setting(_KEY_TEST_TG_IDS, engine=db_engine)
        raw_exempt_ids = await get_platform_setting(_KEY_EXEMPT_TG_IDS, engine=db_engine)

        enabled = _parse_bool(raw_req, default=False)
        channel_username = _normalize_username(raw_user)
        channel_url = _normalize_url(raw_url, channel_username)
        try:
            grace_hours = max(1, int(raw_grace)) if raw_grace is not None else _DEFAULT_GRACE_HOURS
        except (TypeError, ValueError):
            grace_hours = _DEFAULT_GRACE_HOURS
        try:
            test_tg_ids = parse_test_tg_ids(raw_test_ids)
        except ValueError:
            test_tg_ids = []
        try:
            exempt_tg_ids = parse_test_tg_ids(raw_exempt_ids)
        except ValueError:
            exempt_tg_ids = []

        cfg = {
            "enabled": enabled,
            "channel_username": channel_username,
            "channel_url": channel_url,
            "grace_hours": grace_hours,
            "test_tg_ids": test_tg_ids,
            "test_tg_ids_raw": ", ".join(str(x) for x in test_tg_ids),
            "exempt_tg_ids": exempt_tg_ids,
            "exempt_tg_ids_raw": ", ".join(str(x) for x in exempt_tg_ids),
            "scope_mode": "test_only" if test_tg_ids else "all_users",
        }
        self._cached_settings = dict(cfg)
        return cfg

    async def update_settings(
        self,
        *,
        enabled: Optional[bool] = None,
        channel_username: Optional[str] = None,
        channel_url: Optional[str] = None,
        grace_hours: Optional[int] = None,
        test_tg_ids: Optional[Any] = None,
        exempt_tg_ids: Optional[Any] = None,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
        trigger_audit: bool = True,
    ) -> Dict[str, Any]:
        from core.db.accounts_repo import set_platform_setting

        prev = await self.get_settings(db_engine=db_engine, force_db=True)
        prev_enabled = bool(prev.get("enabled", False))
        prev_test_ids = list(prev.get("test_tg_ids") or [])
        prev_exempt_ids = list(prev.get("exempt_tg_ids") or [])

        new_enabled = prev_enabled if enabled is None else bool(enabled)
        new_username = (
            _normalize_username(channel_username)
            if channel_username is not None
            else prev["channel_username"]
        )
        new_url = (
            _normalize_url(channel_url, new_username)
            if channel_url is not None
            else _normalize_url(prev["channel_url"], new_username)
        )
        new_grace = prev["grace_hours"] if grace_hours is None else max(1, int(grace_hours))
        new_test_ids = prev_test_ids if test_tg_ids is None else parse_test_tg_ids(test_tg_ids)
        new_exempt_ids = prev_exempt_ids if exempt_tg_ids is None else parse_test_tg_ids(exempt_tg_ids)

        await set_platform_setting(_KEY_REQUIRED, "true" if new_enabled else "false", engine=db_engine)
        await set_platform_setting(_KEY_USERNAME, new_username, engine=db_engine)
        await set_platform_setting(_KEY_URL, new_url, engine=db_engine)
        await set_platform_setting(_KEY_GRACE_HOURS, str(new_grace), engine=db_engine)
        await set_platform_setting(_KEY_TEST_TG_IDS, ",".join(str(x) for x in new_test_ids), engine=db_engine)
        await set_platform_setting(_KEY_EXEMPT_TG_IDS, ",".join(str(x) for x in new_exempt_ids), engine=db_engine)

        self._cached_settings = {
            "enabled": new_enabled,
            "channel_username": new_username,
            "channel_url": new_url,
            "grace_hours": new_grace,
            "test_tg_ids": list(new_test_ids),
            "test_tg_ids_raw": ", ".join(str(x) for x in new_test_ids),
            "exempt_tg_ids": list(new_exempt_ids),
            "exempt_tg_ids_raw": ", ".join(str(x) for x in new_exempt_ids),
            "scope_mode": "test_only" if new_test_ids else "all_users",
        }
        self._sub_cache.clear()

        added_exempt = [uid for uid in new_exempt_ids if uid not in prev_exempt_ids]
        if new_exempt_ids and (added_exempt or new_exempt_ids != prev_exempt_ids):
            await self._resume_exempt_paused_accounts(
                new_exempt_ids,
                db_engine=db_engine,
                lifecycle_manager=lifecycle_manager,
            )

        if new_enabled and trigger_audit and (not prev_enabled or new_test_ids != prev_test_ids):
            try:
                asyncio.create_task(
                    self.run_global_subscription_audit(
                        db_engine=db_engine,
                        lifecycle_manager=lifecycle_manager,
                    )
                )
            except RuntimeError:
                pass
        elif prev_enabled and not new_enabled:
            await self._resume_all_subscription_paused(
                db_engine=db_engine,
                lifecycle_manager=lifecycle_manager,
            )

        return dict(self._cached_settings)

    def _get_bot(self, bot: Optional[Any] = None) -> Optional[Any]:
        if bot is not None:
            return bot
        try:
            from bot.handlers import bot_context
            b = getattr(bot_context, "bot", None)
            if b is not None:
                return b
            notifier = getattr(bot_context, "notifier", None)
            if notifier is not None and getattr(notifier, "bot", None) is not None:
                return notifier.bot
            return None
        except Exception:
            return None

    @staticmethod
    def _get_public_bot_token() -> str:
        return str(
            getattr(settings, "PUBLIC_BOT_TOKEN", "")
            or getattr(settings, "TG_BOT_TOKEN", "")
            or ""
        ).strip()

    async def check_member_status(
        self,
        tg_user_id: int,
        *,
        force: bool = False,
        bot: Optional[Any] = None,
        db_engine: Optional[AsyncEngine] = None,
    ) -> Literal["subscribed", "unsubscribed", "error"]:
        try:
            uid = int(tg_user_id)
        except (TypeError, ValueError):
            self._set_last_error(f"Некорректный tg_user_id={tg_user_id!r}")
            return "error"
        if uid <= 0:
            self._set_last_error(f"Невалидный tg_user_id={uid}")
            return "error"

        if self.is_admin_exempt(tg_user_id=uid):
            return "subscribed"

        now_m = time.monotonic()
        invalid_cache = getattr(self, "_invalid_uid_cache", None)
        if invalid_cache is None:
            invalid_cache = {}
            self._invalid_uid_cache = invalid_cache
        if not force:
            inv_ts = invalid_cache.get(uid)
            if inv_ts is not None and (now_m - inv_ts) < 1800.0:
                return "error"
            cached = self._sub_cache.get(uid)
            if cached is not None:
                ts_m, cached_status = cached
                if cached_status == "subscribed" and (now_m - ts_m) < _SUBSCRIBED_CACHE_TTL_SEC:
                    return "subscribed"

        cfg = await self.get_settings(db_engine=db_engine)
        chat_id = cfg["channel_username"]
        tg_bot = self._get_bot(bot)

        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            try:
                if tg_bot is not None:
                    self._last_bot_source = "bot_instance"
                    member = await tg_bot.get_chat_member(chat_id=chat_id, user_id=uid)
                    raw_status = getattr(member, "status", None)
                    status_str = str(getattr(raw_status, "value", raw_status) or "").strip().lower()
                    is_member = getattr(member, "is_member", None)
                else:
                    token = self._get_public_bot_token()
                    if not token:
                        err_msg = "PUBLIC_BOT_TOKEN / TG_BOT_TOKEN не настроен"
                        self._last_bot_source = "missing_token"
                        self._set_last_error(err_msg)
                        logger.warning("ChannelSubscriptionService: %s, fail-open", err_msg)
                        return "error"
                    self._last_bot_source = "public_bot_token"
                    client = self._get_http_client()
                    resp = await client.get(
                        f"https://api.telegram.org/bot{token}/getChatMember",
                        params={"chat_id": chat_id, "user_id": uid},
                    )
                    if resp.status_code == 429 or resp.status_code >= 500:
                        retry_after = 0.5 * attempt
                        try:
                            j_err = resp.json()
                            ra = (j_err.get("parameters") or {}).get("retry_after")
                            if ra is not None:
                                retry_after = min(3.0, max(0.2, float(ra)))
                        except Exception:
                            pass
                        if attempt < max_attempts:
                            await asyncio.sleep(retry_after)
                            continue
                        raise RuntimeError(f"Telegram Bot API HTTP {resp.status_code}")
                    data = resp.json()
                    if not isinstance(data, dict) or not data.get("ok"):
                        err_code = (data or {}).get("error_code") or resp.status_code
                        desc = str((data or {}).get("description") or f"HTTP {resp.status_code}")
                        raise RuntimeError(f"Telegram API {err_code}: {desc}")
                    res = data.get("result") or {}
                    raw_status = res.get("status")
                    status_str = str(getattr(raw_status, "value", raw_status) or "").strip().lower()
                    is_member = res.get("is_member")

                if "." in status_str:
                    status_str = status_str.split(".")[-1]

                invalid_cache.pop(uid, None)
                if status_str in ("member", "administrator", "creator"):
                    self._sub_cache[uid] = (now_m, "subscribed")
                    return "subscribed"
                if status_str == "restricted":
                    if is_member is True:
                        self._sub_cache[uid] = (now_m, "subscribed")
                        return "subscribed"
                    self._sub_cache.pop(uid, None)
                    return "unsubscribed"
                if status_str in ("left", "kicked"):
                    self._sub_cache.pop(uid, None)
                    return "unsubscribed"

                err_msg = f"Неожиданный статус getChatMember={status_str!r} для user_id={uid}"
                self._set_last_error(err_msg)
                logger.warning("%s, fail-open", err_msg)
                return "error"
            except Exception as exc:
                err_msg = str(exc) or exc.__class__.__name__
                err_low = err_msg.lower()
                is_invalid_participant = (
                    "participant_id_invalid" in err_low
                    or "user_id_invalid" in err_low
                    or "member not found" in err_low
                )
                if is_invalid_participant:
                    prev_ts = invalid_cache.get(uid)
                    invalid_cache[uid] = now_m
                    self._set_last_error(f"Недействительный Telegram ID {uid}: {err_msg}")
                    if prev_ts is None or (now_m - prev_ts) >= 1800.0:
                        logger.info(
                            "Проверка подписки для user_id=%s в %s пропущена (fail-open): %s",
                            uid,
                            chat_id,
                            err_msg,
                        )
                    return "error"

                retry_after_attr = getattr(exc, "retry_after", None)
                is_transient = (
                    isinstance(exc, (TimeoutError, asyncio.TimeoutError, OSError))
                    or retry_after_attr is not None
                    or any(m in err_low for m in ("429", "too many requests", "timed out", "network", "server error"))
                )
                if is_transient and attempt < max_attempts:
                    delay = min(3.0, max(0.3, float(retry_after_attr))) if retry_after_attr is not None else 0.5 * attempt
                    await asyncio.sleep(delay)
                    continue

                self._set_last_error(err_msg)
                logger.warning("Ошибка getChatMember для chat_id=%s user_id=%s (fail-open): %s", chat_id, uid, err_msg)
                self._notify_admin_error_once(
                    f"Ошибка проверки подписки в {chat_id}: {err_msg}. Включен fail-open (пауза не применяется)."
                )
                return "error"
        return "error"

    def _emit_sse_subscription_status(
        self,
        account_id: int,
        *,
        paused: bool,
        subscribed: bool,
        channel_username: str,
        channel_url: str,
        delete_in_sec: Optional[int] = None,
    ) -> None:
        try:
            from core.state_hub import state_hub
            state_hub._broadcast(
                int(account_id),
                {
                    "type": "subscription_status",
                    "accountId": int(account_id),
                    "paused": bool(paused),
                    "subscribed": bool(subscribed),
                    "channel_username": channel_username,
                    "channel_url": channel_url,
                    "delete_in_sec": delete_in_sec,
                },
            )
        except Exception:
            pass

    async def _send_tg_message(
        self,
        tg_user_id: int,
        text: str,
        *,
        reply_markup: Optional[InlineKeyboardMarkup] = None,
        bot: Optional[Any] = None,
    ) -> bool:
        tg_bot = self._get_bot(bot)
        if tg_bot is not None:
            try:
                await tg_bot.send_message(
                    chat_id=int(tg_user_id),
                    text=text,
                    reply_markup=reply_markup,
                )
                return True
            except Exception as exc:
                logger.warning("Ошибка отправки через bot_context.bot user_id=%s: %s", tg_user_id, exc)

        token = self._get_public_bot_token()
        if not token:
            logger.warning("Не удалось отправить TG-уведомление user_id=%s: TG_BOT_TOKEN не настроен", tg_user_id)
            return False

        payload: Dict[str, Any] = {"chat_id": int(tg_user_id), "text": str(text)}
        if reply_markup is not None:
            try:
                if hasattr(reply_markup, "model_dump"):
                    payload["reply_markup"] = reply_markup.model_dump(exclude_none=True)
                elif isinstance(reply_markup, dict):
                    payload["reply_markup"] = reply_markup
            except Exception:
                pass
        try:
            client = self._get_http_client()
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
            )
            data = resp.json() if resp.content else {}
            if resp.status_code == 200 and isinstance(data, dict) and data.get("ok"):
                return True
            desc = (data or {}).get("description") if isinstance(data, dict) else resp.text
            logger.warning(
                "Не удалось отправить TG-уведомление user_id=%s через Bot API (HTTP %s): %s",
                tg_user_id,
                resp.status_code,
                desc,
            )
            return False
        except Exception as exc:
            logger.warning("Не удалось отправить TG-уведомление user_id=%s через Bot API: %s", tg_user_id, exc)
            return False

    async def pause_account_for_subscription(
        self,
        account_id: int,
        tg_user_id: Optional[int],
        *,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
        bot: Optional[Any] = None,
    ) -> bool:
        acc_id = int(account_id)
        if self.is_admin_exempt(account_id=acc_id, tg_user_id=tg_user_id):
            return False

        from core.database import get_engine, get_session
        from core.models import Account, BotConfig
        from core.runtime_registry import get_lifecycle_manager

        engine = db_engine or get_engine()
        mgr = lifecycle_manager or get_lifecycle_manager()
        if mgr is not None:
            try:
                await mgr.stop_account(acc_id)
            except Exception as exc:
                logger.warning("Ошибка stop_account(%s) при паузе по подписке: %s", acc_id, exc)

        now_utc = _utcnow()
        cfg = await self.get_settings(db_engine=engine)
        already_notified = False
        target_chat_id = tg_user_id
        async with get_session(engine) as session:
            acc = (await session.execute(select(Account).where(Account.id == acc_id))).scalar_one_or_none()
            if acc is None:
                return False
            if not target_chat_id:
                target_chat_id = acc.owner_tg_id
            if not target_chat_id:
                bcfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one_or_none()
                if bcfg is not None and getattr(bcfg, "tg_chat_id", None):
                    target_chat_id = int(bcfg.tg_chat_id)
            already_notified = acc.subscription_notified_at is not None
            acc.status = "paused"
            if acc.subscription_paused_at is None:
                acc.subscription_paused_at = now_utc
            if not already_notified:
                acc.subscription_notified_at = now_utc
            await session.commit()
            paused_at = _as_aware_utc(acc.subscription_paused_at) or now_utc

        delete_in_sec = max(
            0,
            int((paused_at + timedelta(hours=int(cfg["grace_hours"])) - now_utc).total_seconds()),
        )

        if not already_notified and target_chat_id:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text=f"Подписаться на {cfg['channel_username']}", url=cfg["channel_url"])],
                    [InlineKeyboardButton(text="Я подписался - проверить", callback_data="channel_sub_check")],
                ]
            )
            msg = (
                f"Работа бота приостановлена: вы не подписаны на канал {cfg['channel_username']}. "
                f"Чтобы продолжить пользоваться ботом, подпишитесь на канал и нажмите кнопку проверки ниже. "
                f"Если не возобновить подписку в течение 3 суток, аккаунт будет автоматически удален из системы."
            )
            await self._send_tg_message(int(target_chat_id), msg, reply_markup=kb, bot=bot)

        self._emit_sse_subscription_status(
            acc_id,
            paused=True,
            subscribed=False,
            channel_username=cfg["channel_username"],
            channel_url=cfg["channel_url"],
            delete_in_sec=delete_in_sec,
        )
        return True

    async def resume_account_after_subscription(
        self,
        account_id: int,
        tg_user_id: Optional[int],
        *,
        notify_user: bool = True,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
        bot: Optional[Any] = None,
    ) -> bool:
        acc_id = int(account_id)
        from core.database import get_engine, get_session
        from core.models import Account
        from core.runtime_registry import get_lifecycle_manager

        engine = db_engine or get_engine()
        mgr = lifecycle_manager or get_lifecycle_manager()
        cfg = await self.get_settings(db_engine=engine)

        was_paused = False
        blocked_by_paid_sub = False
        acc_snap: Dict[str, Any] = {}
        async with get_session(engine) as session:
            acc = (await session.execute(select(Account).where(Account.id == acc_id))).scalar_one_or_none()
            if acc is None:
                return False
            blocked_by_paid_sub = getattr(acc, "paid_sub_paused_at", None) is not None
            was_paused = (
                not blocked_by_paid_sub
                and (acc.subscription_paused_at is not None or str(acc.status or "").lower() == "paused")
            )
            acc_snap = {
                "owner_tg_id": acc.owner_tg_id,
                "owner_username": acc.owner_username,
                "nickname": acc.nickname,
                "game_user_id": acc.game_user_id,
            }
            acc.subscription_paused_at = None
            acc.subscription_notified_at = None
            if not blocked_by_paid_sub and str(acc.status or "").lower() == "paused":
                acc.status = "active"
            await session.commit()

        if blocked_by_paid_sub:
            return False

        if mgr is not None and was_paused:
            try:
                await mgr.start_account(acc_id)
            except Exception as exc:
                logger.warning("Ошибка start_account(%s) после подтверждения подписки: %s", acc_id, exc)

        if was_paused and notify_user:
            notify_tg = tg_user_id or acc_snap.get("owner_tg_id")
            if notify_tg:
                await self._send_tg_message(
                    int(notify_tg),
                    f"Подписка на {cfg['channel_username']} подтверждена! Бот снова запущен в работу.",
                    bot=bot,
                )
            try:
                from core.admin_observer import notify_channel_subscription
                notify_channel_subscription(
                    channel_username=cfg["channel_username"],
                    context="возобновление после паузы",
                    account_id=acc_id,
                    tg_id=notify_tg,
                    username=acc_snap.get("owner_username"),
                    nickname=acc_snap.get("nickname"),
                    game_user_id=acc_snap.get("game_user_id"),
                )
            except Exception:
                pass

        self._emit_sse_subscription_status(
            acc_id,
            paused=False,
            subscribed=True,
            channel_username=cfg["channel_username"],
            channel_url=cfg["channel_url"],
            delete_in_sec=None,
        )
        return was_paused

    async def _resume_all_subscription_paused(
        self,
        *,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
    ) -> int:
        from core.database import get_engine, get_session
        from core.models import Account

        engine = db_engine or get_engine()
        async with get_session(engine) as session:
            rows = (
                await session.execute(
                    select(Account.id, Account.owner_tg_id).where(Account.subscription_paused_at.is_not(None))
                )
            ).all()
        resumed = 0
        for acc_id, tg_id in rows:
            if await self.resume_account_after_subscription(
                int(acc_id),
                tg_id,
                notify_user=True,
                db_engine=engine,
                lifecycle_manager=lifecycle_manager,
            ):
                resumed += 1
        return resumed

    async def _resume_exempt_paused_accounts(
        self,
        exempt_tg_ids: List[int],
        *,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
    ) -> int:
        if not exempt_tg_ids:
            return 0
        from core.database import get_engine, get_session
        from core.models import Account

        engine = db_engine or get_engine()
        async with get_session(engine) as session:
            rows = (
                await session.execute(
                    select(Account.id, Account.owner_tg_id).where(
                        Account.owner_tg_id.in_([int(x) for x in exempt_tg_ids]),
                        Account.subscription_paused_at.is_not(None),
                    )
                )
            ).all()
        resumed = 0
        for acc_id, tg_id in rows:
            if await self.resume_account_after_subscription(
                int(acc_id),
                tg_id,
                notify_user=False,
                db_engine=engine,
                lifecycle_manager=lifecycle_manager,
            ):
                resumed += 1
        return resumed

    async def delete_expired_unsubscribed_account(
        self,
        account_id: int,
        tg_user_id: Optional[int],
        *,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
        bot: Optional[Any] = None,
    ) -> bool:
        acc_id = int(account_id)
        if self.is_admin_exempt(account_id=acc_id, tg_user_id=tg_user_id):
            return False

        from core.account_purge import purge_account_completely
        from core.database import get_engine

        engine = db_engine or get_engine()
        cfg = await self.get_settings(db_engine=engine)
        res = await purge_account_completely(
            acc_id,
            engine=engine,
            lifecycle_manager=lifecycle_manager,
        )
        if not res.get("deleted"):
            return False

        if tg_user_id:
            await self._send_tg_message(
                int(tg_user_id),
                f"Ваш аккаунт был автоматически удален из системы, так как подписка на канал {cfg['channel_username']} "
                f"отсутствовала более 3 суток. Вы всегда можете подключиться заново после подписки.",
                bot=bot,
            )
        return True

    async def verify_user_now(
        self,
        tg_user_id: int,
        *,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
        bot: Optional[Any] = None,
    ) -> Dict[str, Any]:
        from core.database import get_engine, get_session
        from core.models import Account

        uid = int(tg_user_id)
        engine = db_engine or get_engine()
        cfg = await self.get_settings(db_engine=engine)

        if not self.is_user_targeted(uid, settings_dict=cfg):
            return {
                "subscribed": True,
                "resumed": False,
                "status": "subscribed",
                "channel_username": cfg["channel_username"],
                "channel_url": cfg["channel_url"],
            }

        status = await self.check_member_status(uid, force=True, bot=bot, db_engine=engine)
        if status == "error":
            return {
                "subscribed": True,
                "resumed": False,
                "status": "error",
                "channel_username": cfg["channel_username"],
                "channel_url": cfg["channel_url"],
            }

        if status != "subscribed":
            return {
                "subscribed": False,
                "resumed": False,
                "status": "unsubscribed",
                "channel_username": cfg["channel_username"],
                "channel_url": cfg["channel_url"],
            }

        resumed = False
        async with get_session(engine) as session:
            rows = (
                await session.execute(
                    select(Account.id).where(
                        Account.owner_tg_id == uid,
                        Account.subscription_paused_at.is_not(None),
                    )
                )
            ).all()
        for (acc_id,) in rows:
            if await self.resume_account_after_subscription(
                int(acc_id),
                uid,
                notify_user=True,
                db_engine=engine,
                lifecycle_manager=lifecycle_manager,
                bot=bot,
            ):
                resumed = True

        if not resumed:
            acc_obj = None
            try:
                async with get_session(engine) as session:
                    acc_obj = (
                        await session.execute(select(Account).where(Account.owner_tg_id == uid))
                    ).scalar_one_or_none()
            except Exception:
                acc_obj = None
            try:
                from core.admin_observer import notify_channel_subscription
                notify_channel_subscription(
                    channel_username=cfg["channel_username"],
                    context="первый вход",
                    account_id=acc_obj.id if acc_obj is not None else None,
                    tg_id=uid,
                    username=getattr(acc_obj, "owner_username", None) if acc_obj is not None else None,
                    nickname=getattr(acc_obj, "nickname", None) if acc_obj is not None else None,
                    game_user_id=getattr(acc_obj, "game_user_id", None) if acc_obj is not None else None,
                )
            except Exception:
                pass

        return {
            "subscribed": True,
            "resumed": resumed,
            "status": "subscribed",
            "channel_username": cfg["channel_username"],
            "channel_url": cfg["channel_url"],
        }

    async def run_global_subscription_audit(
        self,
        *,
        db_engine: Optional[AsyncEngine] = None,
        lifecycle_manager: Optional[Any] = None,
        bot: Optional[Any] = None,
    ) -> Dict[str, Any]:
        if self._audit_lock.locked():
            return {"status": "busy", "checked": 0, "paused": 0, "resumed": 0, "deleted": 0, "errors": 0}

        async with self._audit_lock:
            from core.database import get_engine, get_session
            from core.models import Account, Subscription

            engine = db_engine or get_engine()
            cfg = await self.get_settings(db_engine=engine, force_db=True)
            if not cfg["enabled"]:
                return {"status": "disabled", "checked": 0, "paused": 0, "resumed": 0, "deleted": 0, "errors": 0}

            grace_delta = timedelta(hours=int(cfg["grace_hours"]))
            now_utc = _utcnow()
            stats = {"status": "ok", "checked": 0, "paused": 0, "resumed": 0, "deleted": 0, "errors": 0}

            async with get_session(engine) as session:
                rows = (
                    await session.execute(
                        select(Account).where(
                            Account.id != 1,
                            Account.owner_tg_id.is_not(None),
                            Account.status.in_(["active", "paused"]),
                        )
                    )
                ).scalars().all()
                paid_sub_tg_ids = {
                    int(tg_id)
                    for (tg_id,) in (
                        await session.execute(
                            select(Subscription.telegram_id).where(
                                Subscription.status == "active",
                                Subscription.expires_at > now_utc,
                            )
                        )
                    ).all()
                }

            for idx, acc in enumerate(rows):
                if self.is_admin_exempt(account_id=acc.id, tg_user_id=acc.owner_tg_id):
                    continue
                if acc.owner_tg_id is not None and int(acc.owner_tg_id) in paid_sub_tg_ids:
                    # Активная платная подписка освобождает от контроля канала
                    continue
                paused_at = _as_aware_utc(getattr(acc, "subscription_paused_at", None))
                if not self.is_user_targeted(acc.owner_tg_id, acc.id, settings_dict=cfg):
                    if paused_at is not None:
                        if await self.resume_account_after_subscription(
                            acc.id,
                            acc.owner_tg_id,
                            notify_user=False,
                            db_engine=engine,
                            lifecycle_manager=lifecycle_manager,
                            bot=bot,
                        ):
                            stats["resumed"] += 1
                    continue
                if idx > 0:
                    await asyncio.sleep(0.15)
                stats["checked"] += 1

                member_status = await self.check_member_status(
                    int(acc.owner_tg_id),
                    force=True,
                    bot=bot,
                    db_engine=engine,
                )
                if member_status == "error":
                    stats["errors"] += 1
                    continue

                paused_at = _as_aware_utc(getattr(acc, "subscription_paused_at", None))
                if member_status == "subscribed":
                    if paused_at is not None:
                        if await self.resume_account_after_subscription(
                            acc.id,
                            acc.owner_tg_id,
                            notify_user=True,
                            db_engine=engine,
                            lifecycle_manager=lifecycle_manager,
                            bot=bot,
                        ):
                            stats["resumed"] += 1
                else:
                    if paused_at is None:
                        if await self.pause_account_for_subscription(
                            acc.id,
                            acc.owner_tg_id,
                            db_engine=engine,
                            lifecycle_manager=lifecycle_manager,
                            bot=bot,
                        ):
                            stats["paused"] += 1
                    elif (now_utc - paused_at) >= grace_delta:
                        if await self.delete_expired_unsubscribed_account(
                            acc.id,
                            acc.owner_tg_id,
                            db_engine=engine,
                            lifecycle_manager=lifecycle_manager,
                            bot=bot,
                        ):
                            stats["deleted"] += 1

            self._last_audit_at = _utcnow().isoformat()
            self._last_audit_errors = int(stats["errors"])
            if stats["errors"] == 0:
                self._last_error = None
                self._last_error_at = None
            stats["last_error"] = self._last_error
            stats["bot_source"] = self._last_bot_source
            logger.info(
                "Аудит подписки на канал завершен: checked=%s paused=%s resumed=%s deleted=%s errors=%s bot_source=%s",
                stats["checked"],
                stats["paused"],
                stats["resumed"],
                stats["deleted"],
                stats["errors"],
                self._last_bot_source,
            )
            return stats

    def get_last_audit_at(self) -> Optional[str]:
        return self._last_audit_at


channel_subscription_service = ChannelSubscriptionService()


def get_next_audit_at(scheduler: Any) -> Optional[str]:
    """Возвращает ISO-время следующего запуска global_channel_subscription_audit из планировщика."""
    if scheduler is None:
        return None
    try:
        job = scheduler.get_job("global_channel_subscription_audit")
        if job is not None and getattr(job, "next_run_time", None) is not None:
            return job.next_run_time.isoformat()
    except Exception:
        pass
    return None


def register_global_channel_subscription_job(
    scheduler: Any,
    *,
    lifecycle_manager: Optional[Any] = None,
    db_engine: Optional[AsyncEngine] = None,
) -> None:
    """Регистрирует единую глобальную задачу аудита подписки на канал (раз в 10 минут)."""
    from apscheduler.triggers.interval import IntervalTrigger

    job_id = "global_channel_subscription_audit"
    try:
        existing = scheduler.get_job(job_id)
    except Exception:
        existing = None
    if existing is not None:
        return

    async def _job() -> None:
        try:
            await channel_subscription_service.run_global_subscription_audit(
                db_engine=db_engine,
                lifecycle_manager=lifecycle_manager,
            )
        except Exception as exc:
            logger.warning("Ошибка в global_channel_subscription_audit: %s", exc)

    scheduler.add_job(
        _job,
        trigger=IntervalTrigger(minutes=10),
        id=job_id,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
