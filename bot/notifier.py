import asyncio
import html
import logging
import re
import time
from typing import Any, Dict, Optional, Set

logger = logging.getLogger(__name__)

_BLOCKED_CHAT_COOLDOWN_SEC = 6 * 3600.0
_BLOCKED_CHATS: Dict[int, float] = {}


def is_chat_blocked(chat_id: int) -> bool:
    """Проверяет, находится ли chat_id в кулдауне из-за блокировки бота пользователем."""
    cid = int(chat_id or 0)
    if cid <= 0:
        return False
    ts = _BLOCKED_CHATS.get(cid)
    if ts is None:
        return False
    if (time.monotonic() - ts) >= _BLOCKED_CHAT_COOLDOWN_SEC:
        _BLOCKED_CHATS.pop(cid, None)
        return False
    return True


def clear_blocked_chat(chat_id: int) -> None:
    """Снимает пометку блокировки при новом взаимодействии пользователя с ботом (/start или WebApp)."""
    cid = int(chat_id or 0)
    if cid > 0:
        _BLOCKED_CHATS.pop(cid, None)

_HTML_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|tg-spoiler|blockquote|span)(?:\s+[^>]*)?>",
    re.IGNORECASE,
)


def strip_html_tags(text: str) -> str:
    """Удаляет HTML-теги и декодирует HTML-сущности для plain-text fallback."""
    cleaned = _HTML_TAG_RE.sub("", text or "")
    return html.unescape(cleaned)


class TelegramNotifier:
    """
    Сервис проактивных уведомлений владельца бота.
    Если bot is None или admin_id <= 0, работает в безопасном no-op режиме.
    Все ошибки отправки перехватываются, предотвращая сбои игровых воркеров.
    """

    def __init__(self, bot: Optional[Any] = None, admin_id: int = 0):
        self.bot = bot
        self.admin_id = admin_id

    async def notify_validated(
        self,
        category: str,
        title: str,
        text: str,
        drops: Optional[list] = None,
        rewards: Optional[list] = None,
        meta: Optional[dict] = None,
    ) -> bool:
        """Проверяет уведомление через validate_notification_payload перед отправкой в Telegram."""
        from core.database import validate_notification_payload

        ok, reason = validate_notification_payload(
            category=category,
            title=title,
            message=text,
            drops=drops,
            meta=meta,
            rewards=rewards,
        )
        if not ok:
            logger.warning("TelegramNotifier: отклонено уведомление (category=%s, reason=%s)", category, reason)
            return False
        return await self.notify(text)

    async def notify(self, text: str) -> bool:
        """Безопасная отправка сообщения владельцу в HTML-разметке с fallback и retry."""
        clean_text = strip_html_tags(text or "").strip()
        if not clean_text:
            logger.warning("TelegramNotifier: попытка отправки пустого уведомления заблокирована.")
            return False
        if self.bot is None or self.admin_id <= 0:
            logger.warning(
                "TelegramNotifier: отправка пропущена (bot_ready=%s, chat_id=%s)",
                self.bot is not None,
                self.admin_id,
            )
            return False
        if is_chat_blocked(self.admin_id):
            logger.debug(
                "TelegramNotifier: отправка пропущена (chat_id=%s в кулдауне блокировки бота)",
                self.admin_id,
            )
            return False

        max_attempts = 3
        use_html = True
        payload_text = text

        for attempt in range(1, max_attempts + 1):
            try:
                kwargs: dict[str, Any] = {
                    "chat_id": self.admin_id,
                    "text": payload_text,
                }
                if use_html:
                    kwargs["parse_mode"] = "HTML"
                await self.bot.send_message(**kwargs)
                logger.info(
                    "Уведомление отправлено в Telegram (chat_id=%s, parse_mode=%s, len=%d)",
                    self.admin_id,
                    "HTML" if use_html else "plain",
                    len(payload_text),
                )
                return True
            except Exception as e:
                err_name = type(e).__name__
                err_msg = str(e)
                err_low = err_msg.lower()

                is_permanent_blocked = (
                    err_name == "TelegramForbiddenError"
                    or any(
                        marker in err_low
                        for marker in (
                            "bot was blocked by the user",
                            "user is deactivated",
                            "chat not found",
                            "forbidden",
                        )
                    )
                )
                if is_permanent_blocked:
                    _BLOCKED_CHATS[int(self.admin_id)] = time.monotonic()
                    logger.warning(
                        "Пользователь (chat_id=%s) заблокировал бота в Telegram или чат недоступен - отправка уведомлений приостановлена",
                        self.admin_id,
                    )
                    return False

                is_bad_request = (
                    err_name == "TelegramBadRequest"
                    or "can't parse entities" in err_low
                    or "bad request" in err_low
                )
                if is_bad_request and use_html:
                    logger.warning(
                        "TelegramBadRequest при отправке HTML, переключаемся на plain-text fallback: %s",
                        e,
                    )
                    use_html = False
                    payload_text = strip_html_tags(text)
                    continue

                is_transient = (
                    isinstance(e, (TimeoutError, asyncio.TimeoutError, OSError))
                    or err_name in ("TelegramNetworkError", "TelegramServerError", "ClientError")
                )
                if is_transient and attempt < max_attempts:
                    logger.warning(
                        "Сетевая ошибка при отправке в Telegram (chat_id=%s, попытка %d/%d): %s",
                        self.admin_id,
                        attempt,
                        max_attempts,
                        e,
                    )
                    await asyncio.sleep(1.0)
                    continue

                logger.error(
                    "Не удалось отправить уведомление в Telegram (chat_id=%s, attempt=%d/%d): %s",
                    self.admin_id,
                    attempt,
                    max_attempts,
                    e,
                )
                return False

        return False


DEFAULT_TG_NOTIFY_MODULES: Dict[str, bool] = {
    "bosses": True,
    "boss_auto_combo": True,
    "events": True,
    "income": True,
    "runs": True,
    "games": True,
    "social": True,
    "system": True,
}


def normalize_tg_notify_modules(raw: Any) -> Dict[str, bool]:
    """Нормализует словарь модулей TG-уведомлений, сохраняя дефолт True для отсутствующих ключей."""
    out = dict(DEFAULT_TG_NOTIFY_MODULES)
    if isinstance(raw, dict):
        for k in DEFAULT_TG_NOTIFY_MODULES:
            if k in raw and raw[k] is not None:
                out[k] = bool(raw[k])
    return out


def resolve_tg_notify_module(category: str = "other", tg_flag: Optional[str] = None) -> str:
    """Определяет ключ пользовательского модуля TG-уведомлений по категории или tg_flag."""
    cat = str(category or "other").strip().lower()
    flag = str(tg_flag or "").strip().lower()
    if flag == "boss_auto_combo":
        return "boss_auto_combo"
    if cat in ("bosses", "boss", "boss_victory", "boss_defeat") or "boss" in flag:
        return "bosses"
    if cat in ("business", "income", "beard", "toilet_paper", "menyala") or any(x in flag for x in ("business", "income", "paper", "beard")):
        return "income"
    if cat in ("prisons", "prison", "runs", "masters", "podogrev") or any(x in flag for x in ("prison", "master", "podogrev")):
        return "runs"
    if cat in ("games", "poker", "fartovy", "wheel", "katala", "zaruby") or any(x in flag for x in ("poker", "fartovy", "wheel", "katala", "zaruby")):
        return "games"
    if cat in ("social", "friends", "outreach") or "friend" in flag:
        return "social"
    if cat in ("system", "auth", "security", "status_guard") or any(x in flag for x in ("auth", "system", "session")):
        return "system"
    return "events"


def should_send_telegram_for_notification(
    config: Optional[Any],
    category: str = "other",
    tg_flag: Optional[str] = None,
) -> bool:
    """Проверяет, разрешена ли отправка уведомления в Telegram согласно настройкам BotConfig."""
    if config is None:
        return True
    if getattr(config, "tg_notifications_enabled", True) is False:
        return False
    if tg_flag and getattr(config, tg_flag, True) is False:
        return False
    raw_mods = getattr(config, "tg_notify_modules", None)
    if isinstance(raw_mods, dict):
        mod_key = resolve_tg_notify_module(category=category, tg_flag=tg_flag)
        if mod_key == "boss_auto_combo":
            if raw_mods.get("bosses", True) is False or raw_mods.get("boss_auto_combo", True) is False:
                return False
        elif raw_mods.get(mod_key, True) is False:
            return False
    return True


def format_fartovy_goat_bonus_telegram_message(details: Optional[Dict[str, Any]] = None) -> str:
    """Форматирует HTML-сообщение для Telegram при активации бонуса «Козёл» в Фартовом."""
    info = details if isinstance(details, dict) else {}
    boxes = int(info.get("bonus_boxes_remaining") or 0)
    mult = info.get("multiplier")
    lines = ["🐐 <b>Фартовый: активен бонус «Козёл»!</b>"]
    if boxes > 0:
        lines.append(f"🎁 Осталось сундуков: <b>{boxes}</b>")
    if mult:
        lines.append(f"✨ Множитель: <b>x{html.escape(str(mult), quote=False)}</b>")
    lines.append("🎲 Зайдите в раздел «Игры» -> «Фартовый», чтобы открыть бонусные сундуки.")
    return "\n".join(lines)


def _format_fallback_tg_text(parsed_data: Dict[str, Any]) -> str:
    """Формирует компактное HTML-уведомление для Telegram из parsed_data, если явный tg_text не передан."""
    title = html.escape(str(parsed_data.get("title") or "").strip(), quote=False)
    subtitle = html.escape(str(parsed_data.get("subtitle") or "").strip(), quote=False)
    lines = []
    if title:
        lines.append(f"<b>{title}</b>")
    if subtitle:
        lines.append(subtitle)
    meta = parsed_data.get("meta_json") if isinstance(parsed_data.get("meta_json"), dict) else {}
    reward_lines = meta.get("reward_lines") or []
    for rl in reward_lines:
        rl_str = html.escape(str(rl or "").strip(), quote=False)
        if rl_str:
            lines.append(rl_str)
    return "\n".join(lines).strip()


async def dispatch_notification(
    account_id: int,
    parsed_data: Dict[str, Any],
    *,
    db_engine: Optional[Any] = None,
    notifier: Optional[TelegramNotifier] = None,
    state_hub: Optional[Any] = None,
    tg_text: Optional[str] = None,
    config: Optional[Any] = None,
    tg_flag: Optional[str] = None,
    dedup_keys: Optional[Set[str]] = None,
    force_tg: bool = False,
) -> Dict[str, Any]:
    """
    Единый синхронный диспетчер уведомлений (SQLite + WebApp SSE + Telegram):
    1. Сохраняет уведомление в SQLite с валидацией и дедупликацией.
    2. Одновременно (asyncio.gather) отправляет SSE-обновление в LiveStateHub и сообщение в Telegram
       (с проверкой BotConfig и изоляцией сетевых ошибок Telegram).
    """
    from core.drop_parser import DropParser

    if config is None and db_engine is not None:
        try:
            from core.database import get_or_create_config
            config = await get_or_create_config(account_id, db_engine)
        except Exception:
            config = None

    ev_key = str(parsed_data.get("event_key") or "").strip()
    already_sent_tg = bool(ev_key and isinstance(dedup_keys, set) and ev_key in dedup_keys)
    category = str(parsed_data.get("category") or "other")
    allow_tg = bool(
        notifier is not None
        and not already_sent_tg
        and (force_tg or should_send_telegram_for_notification(config, category=category, tg_flag=tg_flag))
    )
    final_tg_text = (tg_text if tg_text is not None else _format_fallback_tg_text(parsed_data)).strip()

    if allow_tg and final_tg_text:
        meta = dict(parsed_data.get("meta_json") or {})
        meta.setdefault("tg_delivery", "pending")
        meta.setdefault("tg_text", final_tg_text[:2000])
        if ev_key:
            meta.setdefault("event_key", ev_key)
        parsed_data = {**parsed_data, "meta_json": meta}

    saved_notif = None
    if db_engine is not None:
        try:
            saved_notif = await DropParser.save_notification(account_id, parsed_data, db_engine)
        except Exception as db_err:
            logger.warning("dispatch_notification: ошибка записи в БД: %s", db_err)

    async def _mark_tg_delivery(status_val: str) -> None:
        if db_engine is None or not saved_notif or not isinstance(saved_notif, dict) or not saved_notif.get("id"):
            return
        try:
            from core.database import get_session
            from core.models import Notification
            async with get_session(db_engine) as session:
                row = await session.get(Notification, int(saved_notif["id"]))
                if row is not None:
                    cur_meta = dict(row.meta_json or {})
                    cur_meta["tg_delivery"] = status_val
                    row.meta_json = cur_meta
                    await session.commit()
        except Exception:
            pass

    async def _push_sse() -> bool:
        if state_hub is None:
            return False
        try:
            if hasattr(state_hub, "notify_mutation"):
                state_hub.notify_mutation(account_id, "notification_created", extra_domains=["notifications"])
                return True
            if hasattr(state_hub, "emit_change"):
                state_hub.emit_change(account_id, ["notifications"], reason="notification_created")
                return True
        except Exception as sse_err:
            logger.debug("dispatch_notification: ошибка SSE push: %s", sse_err)
        return False

    async def _send_tg() -> bool:
        if not allow_tg or not final_tg_text:
            return False
        try:
            sent = await notifier.notify(final_tg_text)
            if sent:
                if ev_key and isinstance(dedup_keys, set):
                    dedup_keys.add(ev_key)
                await _mark_tg_delivery("sent")
            else:
                await _mark_tg_delivery("failed")
            return bool(sent)
        except Exception as tg_err:
            logger.warning("dispatch_notification: ошибка отправки в Telegram: %s", tg_err)
            await _mark_tg_delivery("failed")
            return False

    sse_res, tg_res = await asyncio.gather(_push_sse(), _send_tg(), return_exceptions=True)
    return {
        "saved": saved_notif,
        "sse_pushed": bool(sse_res) if not isinstance(sse_res, Exception) else False,
        "tg_sent": bool(tg_res) if not isinstance(tg_res, Exception) else False,
    }


async def flush_pending_notifications(
    db_engine: Any,
    notifier: Any,
    *,
    account_id: Optional[int] = None,
    max_age_sec: int = 3600,
    dedup_keys: Optional[Set[str]] = None,
) -> int:
    """Досылает свежие уведомления со статусом tg_delivery='pending'/'failed' при старте или в фоне (без дублей)."""
    if db_engine is None or notifier is None:
        return 0
    from datetime import datetime, timedelta
    from sqlalchemy import select
    from core.database import get_session
    from core.models import Notification

    cutoff_dt = datetime.utcnow() - timedelta(seconds=max(60, int(max_age_sec)))
    sent_count = 0
    async with get_session(db_engine) as session:
        stmt = select(Notification).where(Notification.created_at >= cutoff_dt).order_by(Notification.id.asc())
        if account_id is not None:
            stmt = stmt.where(Notification.account_id == int(account_id))
        rows = (await session.execute(stmt)).scalars().all()
        for row in rows:
            meta = dict(row.meta_json or {})
            if meta.get("tg_delivery") not in ("pending", "failed"):
                continue
            ev_key = str(meta.get("event_key") or row.event_key or "").strip()
            if ev_key and isinstance(dedup_keys, set) and ev_key in dedup_keys:
                meta["tg_delivery"] = "sent"
                row.meta_json = meta
                continue
            text_to_send = str(meta.get("tg_text") or "").strip()
            if not text_to_send:
                text_to_send = _format_fallback_tg_text({"title": row.title, "body": row.subtitle})
            if not text_to_send:
                continue
            try:
                ok = await notifier.notify(text_to_send)
                if ok:
                    meta["tg_delivery"] = "sent"
                    row.meta_json = meta
                    if ev_key and isinstance(dedup_keys, set):
                        dedup_keys.add(ev_key)
                    sent_count += 1
            except Exception as err:
                logger.debug("flush_pending_notifications(id=%s) failed: %s", row.id, err)
        await session.commit()
    return sent_count
