import re
import logging
import time
from typing import Dict, Optional, Set
from urllib.parse import unquote
from telethon import functions
from core.config import settings
from telegram.session_manager import (
    TelegramFloodWaitError,
    TelegramSessionNotAuthorizedError,
    build_telethon_session_key,
    managed_telegram_client,
)

logger = logging.getLogger(__name__)

_SESSION_FLOOD_WAIT_UNTIL: Dict[str, float] = {}
_SESSION_NEEDS_REAUTH: Set[str] = set()


def clear_webview_session_state(session_key: Optional[str] = None) -> None:
    """Сбрасывает локальный карантин FloodWait/needs_reauth (при переавторизации или в тестах)."""
    if session_key is None:
        _SESSION_FLOOD_WAIT_UNTIL.clear()
        _SESSION_NEEDS_REAUTH.clear()
    else:
        _SESSION_FLOOD_WAIT_UNTIL.pop(session_key, None)
        _SESSION_NEEDS_REAUTH.discard(session_key)


class WebViewExtractor:
    """Извлечение и парсинг initData из Telegram Mini App через MTProto."""

    @staticmethod
    def parse_tg_web_app_data_from_url(url: str) -> str:
        """
        Извлекает и декодирует строку tgWebAppData из URL (фрагмента или query).
        Корректно обрабатывает как URL-encoded формат, так и составные параметры Telegram.
        """
        if not url:
            raise ValueError("URL cannot be empty")

        if "#" in url:
            target_part = url.split("#", 1)[1]
        elif "?" in url:
            target_part = url.split("?", 1)[1]
        else:
            target_part = url

        match = re.search(r"tgWebAppData=([^#?]+)", target_part)
        if not match:
            raise ValueError(f"tgWebAppData not found in URL: {url}")

        raw_val = match.group(1)
        sub_match = re.search(r"^(.*?)(?:&tgWebApp[a-zA-Z0-9_]*=|$)", raw_val)
        if sub_match:
            raw_val = sub_match.group(1)

        return unquote(raw_val)

    async def fetch_fresh_init_data(
        self,
        session_path: Optional[str] = None,
        *,
        session_string: Optional[str] = None,
        proxy_url: Optional[str] = None,
        account_id: Optional[int] = None,
    ) -> str:
        """
        Подключается к Telegram через managed_telegram_client (с per-session lock, прокси и обработкой FloodWait/слета сессии),
        запрашивает свежий initData через RequestWebViewRequest и гарантированно закрывает соединение.
        """
        s_key = build_telethon_session_key(
            session_path=session_path,
            session_string=session_string,
            account_id=account_id,
        )

        fw_until = float(_SESSION_FLOOD_WAIT_UNTIL.get(s_key, 0.0) or 0.0)
        now_m = time.monotonic()
        if fw_until > now_m:
            rem = max(1.0, fw_until - now_m)
            raise TelegramFloodWaitError(
                rem,
                f"Превышен лимит запросов Telegram (FloodWait). Повторите через {int(rem)}с.",
            )

        if s_key in _SESSION_NEEDS_REAUTH:
            raise TelegramSessionNotAuthorizedError(
                "Сессия Telegram требует повторного входа в Mini App (статус: needs_reauth)."
            )

        logger.info("Подключение к Telegram MTProto для запроса свежего initData...")
        try:
            async with managed_telegram_client(
                session_path=session_path,
                session_string=session_string,
                proxy_url=proxy_url,
                account_id=account_id,
            ) as client:
                if not await client.is_user_authorized():
                    _SESSION_NEEDS_REAUTH.add(s_key)
                    raise TelegramSessionNotAuthorizedError(
                        "Сессия Telegram не авторизована. Выполните повторный вход через Mini App (needs_reauth)."
                    )

                logger.info(f"Запрос RequestWebViewRequest для бота @{settings.BOT_USERNAME}...")
                result = await client(
                    functions.messages.RequestWebViewRequest(
                        peer=settings.BOT_USERNAME,
                        bot=settings.BOT_USERNAME,
                        platform=settings.CLIENT_PLATFORM,
                        from_bot_menu=False,
                        url=settings.WEBAPP_URL,
                    )
                )

                if not hasattr(result, "url") or not result.url:
                    raise ValueError("Telegram сервер не вернул URL веб-приложения в RequestWebViewRequest.")

                init_data = self.parse_tg_web_app_data_from_url(result.url)
                _SESSION_FLOOD_WAIT_UNTIL.pop(s_key, None)
                logger.info("Свежий initData успешно получен.")
                return init_data
        except (TelegramFloodWaitError, TelegramSessionNotAuthorizedError):
            raise
        except Exception as exc:
            exc_name = type(exc).__name__
            if "FloodWait" in exc_name:
                wait_sec = max(1.0, float(getattr(exc, "seconds", 60) or 60)) + 2.0
                _SESSION_FLOOD_WAIT_UNTIL[s_key] = time.monotonic() + wait_sec
                logger.warning("WebViewExtractor FloodWait (%ss) для %s", int(wait_sec), s_key)
                raise TelegramFloodWaitError(
                    wait_sec,
                    f"Ограничение Telegram FloodWait ({int(wait_sec)}с). Повторите позже.",
                ) from exc
            if any(marker in exc_name for marker in ("AuthKeyDuplicated", "SessionRevoked", "Unauthorized", "UserDeactivated")):
                _SESSION_NEEDS_REAUTH.add(s_key)
                logger.warning("WebViewExtractor: сессия %s отозвана (%s), статус needs_reauth", s_key, exc_name)
                raise TelegramSessionNotAuthorizedError(
                    "Сессия Telegram была сброшена или отозвана. Переподключите аккаунт в Mini App (needs_reauth)."
                ) from exc
            raise
