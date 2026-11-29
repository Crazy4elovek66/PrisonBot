import asyncio
import html
import logging
import re
from typing import Optional, Any

logger = logging.getLogger(__name__)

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
                "TelegramNotifier: отправка пропущена (bot_ready=%s, admin_id=%s)",
                self.bot is not None,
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
                    "Уведомление отправлено в Telegram (admin_id=%s, parse_mode=%s, len=%d)",
                    self.admin_id,
                    "HTML" if use_html else "plain",
                    len(payload_text),
                )
                return True
            except Exception as e:
                err_name = type(e).__name__
                err_msg = str(e)
                is_bad_request = (
                    err_name == "TelegramBadRequest"
                    or "can't parse entities" in err_msg.lower()
                    or "bad request" in err_msg.lower()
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
                        "Сетевая ошибка при отправке в Telegram (попытка %d/%d): %s",
                        attempt,
                        max_attempts,
                        e,
                    )
                    await asyncio.sleep(1.0)
                    continue

                logger.error(
                    "Не удалось отправить уведомление в Telegram (admin_id=%s, attempt=%d/%d): %s",
                    self.admin_id,
                    attempt,
                    max_attempts,
                    e,
                )
                return False

        return False
