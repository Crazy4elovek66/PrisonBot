import time
import asyncio
import importlib.util
import logging
import random
from typing import Optional, Dict, Any
import httpx
from sqlalchemy import select
from core.config import settings
from core.crypto import decrypt_secret, encrypt_secret
from core.database import get_session
from core.models import Account, SessionData
from telegram.webview import WebViewExtractor
from client.proxy_coordinator import get_proxy_coordinator

logger = logging.getLogger(__name__)

_EXPIRY_NOTIFY_COOLDOWN_SEC = 6 * 3600
_EXPIRY_NOTIFY_LAST_TS: Dict[int, float] = {}


class AuthError(Exception):
    """Общая ошибка аутентификации."""
    pass


class AuthProvider:
    """
    Двухуровневый провайдер авторизации:
    1. Кэшированный accessToken (с проверкой времени жизни).
    2. Обновление через refreshToken (POST /api/auth/refresh).
    3. Fallback: on-demand получение initData через Telethon и вход (POST /api/auth/login).
    """

    def __init__(
        self,
        account_id: int,
        http_client: Optional[httpx.AsyncClient] = None,
        webview_extractor: Optional[WebViewExtractor] = None,
        db_engine: Optional[Any] = None,
        proxy_url: Optional[str] = None,
        session_path: Optional[str] = None,
    ):
        self.account_id = account_id
        self._custom_http = http_client
        self._http_client: Optional[httpx.AsyncClient] = None
        self.webview_extractor = webview_extractor or WebViewExtractor()
        self.db_engine = db_engine
        self.proxy_url: Optional[str] = str(proxy_url).strip() if proxy_url else None
        self.proxy_coordinator = get_proxy_coordinator(self.proxy_url)
        self.session_path: Optional[str] = str(session_path).strip() if session_path else None
        self._lock = asyncio.Lock()
        self._cached_access_token: Optional[str] = None
        self._cached_access_exp: float = 0.0

    def __repr__(self) -> str:
        return (
            f"AuthProvider(account_id={self.account_id!r}, "
            f"has_proxy={bool(self.proxy_url)}, "
            f"session_path={self.session_path!r})"
        )

    async def _get_client(self) -> httpx.AsyncClient:
        if self._custom_http:
            return self._custom_http
        if self._http_client is None or self._http_client.is_closed:
            use_http2 = importlib.util.find_spec("h2") is not None
            kwargs: Dict[str, Any] = {
                "base_url": settings.API_BASE_URL,
                "http2": use_http2,
                "headers": settings.default_headers,
                "transport": self.proxy_coordinator.get_transport(),
                "timeout": httpx.Timeout(15.0, connect=4.0),
            }
            self._http_client = httpx.AsyncClient(**kwargs)
        return self._http_client

    async def aclose(self) -> None:
        self._cached_access_token = None
        self._cached_access_exp = 0.0
        if self._http_client is not None and not self._http_client.is_closed and self._http_client is not self._custom_http:
            await self._http_client.aclose()
            self._http_client = None

    async def _reset_http_client(self) -> None:
        if self._http_client is not None and self._http_client is not self._custom_http:
            try:
                if not self._http_client.is_closed:
                    await self._http_client.aclose()
            except Exception:
                pass
            self._http_client = None

    async def _post_with_h2_recovery(self, path: str, *, json: Dict[str, Any], headers: Dict[str, str]) -> httpx.Response:
        await self.proxy_coordinator.acquire(endpoint_group="auth", use_rate_limiter=(self._custom_http is None))
        client = await self._get_client()
        try:
            resp = await client.post(path, json=json, headers=headers)
            if resp.status_code == 429:
                self.proxy_coordinator.record_429(resp.headers.get("Retry-After"), endpoint_group="auth")
            elif resp.status_code < 500:
                self.proxy_coordinator.record_success(endpoint_group="auth")
            return resp
        except (httpx.LocalProtocolError, httpx.RemoteProtocolError) as proto_err:
            logger.warning(
                "HTTP/2 protocol error in AuthProvider (%s, account_id=%s), resetting client and retrying once: %s",
                path,
                self.account_id,
                proto_err,
            )
            await self._reset_http_client()
            if getattr(self.proxy_coordinator, "proxy_key", "direct") != "direct":
                await self.proxy_coordinator.reset_transport()
            await asyncio.sleep(random.uniform(0.2, 0.5))
            fresh_client = await self._get_client()
            return await fresh_client.post(path, json=json, headers=headers)

    async def get_valid_token(self) -> str:
        """Возвращает действующий access_token, обновляя его при необходимости (с lock-free RAM-кэшем)."""
        now_fast = time.time()
        if self._cached_access_token and (self._cached_access_exp - now_fast) > 300:
            return self._cached_access_token

        async with self._lock:
            now_locked = time.time()
            if self._cached_access_token and (self._cached_access_exp - now_locked) > 300:
                return self._cached_access_token

            # 1. Читаем текущее состояние сессии из БД
            async with get_session(self.db_engine) as session:
                stmt = select(SessionData).where(SessionData.account_id == self.account_id)
                res = await session.execute(stmt)
                sess = res.scalar_one_or_none()

                now = time.time()
                # Если токен есть и до истечения более 300 секунд (5 минут)
                decrypted_access = decrypt_secret(sess.access_token) if sess else None
                if sess and decrypted_access and (sess.access_exp - now) > 300:
                    self._cached_access_token = decrypted_access
                    self._cached_access_exp = float(sess.access_exp)
                    return decrypted_access

            # 2. Если токен истек или отсутствует, вызываем обновление
            return await self._refresh_or_relogin_locked(force=False)

    async def refresh_or_relogin(self, force: bool = False, failed_token: Optional[str] = None) -> str:
        """Публичный метод принудительного обновления или релогина под блокировкой."""
        async with self._lock:
            return await self._refresh_or_relogin_locked(force=force, failed_token=failed_token)

    async def _refresh_or_relogin_locked(self, force: bool = False, failed_token: Optional[str] = None) -> str:
        """Внутренний метод обновления/входа, вызываемый строго под self._lock."""
        client = await self._get_client()

        now_pre = time.time()
        if (
            failed_token
            and self._cached_access_token
            and self._cached_access_token != failed_token
            and (self._cached_access_exp - now_pre) > 60
        ):
            return self._cached_access_token

        # Читаем данные сессии
        refresh_token: Optional[str] = None
        init_data: Optional[str] = None
        access_token: Optional[str] = None
        access_exp: int = 0

        async with get_session(self.db_engine) as session:
            stmt = select(SessionData).where(SessionData.account_id == self.account_id)
            res = await session.execute(stmt)
            sess = res.scalar_one_or_none()
            if sess:
                refresh_token = decrypt_secret(sess.refresh_token)
                init_data = decrypt_secret(sess.init_data)
                access_token = decrypt_secret(sess.access_token)
                access_exp = sess.access_exp

        now = time.time()
        # Проверяем, не обновил ли токен другой поток, пока мы ждали lock
        if failed_token and access_token and access_token != failed_token and (access_exp - now) > 60:
            self._cached_access_token = access_token
            self._cached_access_exp = float(access_exp)
            return access_token
        if not force and access_token and (access_exp - now) > 300:
            self._cached_access_token = access_token
            self._cached_access_exp = float(access_exp)
            return access_token

        # Шаг 1: Пробуем продлить через refresh_token
        if refresh_token:
            logger.info(f"Попытка обновления токена через refresh для аккаунта {self.account_id}...")
            try:
                resp = await self._post_with_h2_recovery(
                    "/api/auth/refresh",
                    json={"refresh": refresh_token},
                    headers=settings.default_headers,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    new_access = data.get("accessToken") or data.get("access")
                    new_refresh = data.get("refreshToken") or data.get("refresh") or refresh_token
                    new_exp = int(data.get("accessExp", now + 86400))

                    if new_access:
                        await self._save_session(
                            access_token=new_access,
                            refresh_token=new_refresh,
                            access_exp=new_exp,
                        )
                        logger.info(f"Токен успешно обновлен через refresh для аккаунта {self.account_id}.")
                        return new_access
                else:
                    logger.warning(
                        f"Обновление через refresh отклонено сервером (HTTP {resp.status_code}): {resp.text[:250]}"
                    )
                    from core.server_health import server_health_monitor
                    await server_health_monitor.record_failure(
                        status_code=resp.status_code,
                        content_type=resp.headers.get("content-type", ""),
                        body_text=resp.text[:800],
                    )
            except Exception as e:
                logger.warning(f"Ошибка сетевого запроса refresh: {e}")
                from core.server_health import server_health_monitor
                await server_health_monitor.record_failure(exc=e)

        # Шаг 2: Fallback - вход через initData (строго с персональной сессией)
        acc_session_name: Optional[str] = self.session_path
        acc_owner_tg_id: Optional[int] = None
        async with get_session(self.db_engine) as session:
            acc_res = await session.execute(select(Account).where(Account.id == self.account_id))
            acc = acc_res.scalar_one_or_none()
            if acc is not None:
                if acc.session_name:
                    acc_session_name = str(acc.session_name).strip()
                if acc.owner_tg_id:
                    acc_owner_tg_id = int(acc.owner_tg_id)

        if int(self.account_id) != 1 and not acc_session_name:
            await self._notify_session_expired(acc_owner_tg_id)
            raise AuthError("Game session expired: manual reconnect required")

        logger.info(f"Запуск резервного входа (fallback login) для аккаунта {self.account_id}...")
        try:
            fresh_init_data = await self.webview_extractor.fetch_fresh_init_data(
                session_path=acc_session_name,
                proxy_url=self.proxy_url,
                account_id=self.account_id,
            )
        except TypeError:
            fresh_init_data = await self.webview_extractor.fetch_fresh_init_data(session_path=acc_session_name)

        resp = await self._post_with_h2_recovery(
            "/api/auth/login",
            json={"initData": fresh_init_data},
            headers=settings.default_headers,
        )
        if resp.status_code != 200:
            from core.server_health import server_health_monitor
            await server_health_monitor.record_failure(
                status_code=resp.status_code,
                content_type=resp.headers.get("content-type", ""),
                body_text=resp.text[:800],
            )
            raise AuthError(f"Ошибка входа /api/auth/login (HTTP {resp.status_code}): {resp.text[:250]}")

        data = resp.json()
        new_access = data.get("accessToken") or data.get("access")
        new_refresh = data.get("refreshToken") or data.get("refresh")
        new_exp = int(data.get("accessExp", now + 86400))
        user_id = data.get("userId")
        nickname = data.get("nickname")

        if not new_access:
            raise AuthError(f"Сервер не вернул accessToken при логине: {data}")

        await self._save_session(
            access_token=new_access,
            refresh_token=new_refresh,
            access_exp=new_exp,
            init_data=fresh_init_data,
            game_user_id=user_id,
            nickname=nickname,
        )
        logger.info(f"Успешный вход через initData для аккаунта {self.account_id} (userId: {user_id}).")
        return new_access

    async def _save_session(
        self,
        access_token: str,
        refresh_token: Optional[str],
        access_exp: int,
        init_data: Optional[str] = None,
        game_user_id: Optional[int] = None,
        nickname: Optional[str] = None,
    ) -> None:
        """Сохраняет обновленные данные сессии и аккаунта в SQLite."""
        async with get_session(self.db_engine) as session:
            # 1. Обновляем сессию
            stmt = select(SessionData).where(SessionData.account_id == self.account_id)
            res = await session.execute(stmt)
            sess = res.scalar_one_or_none()
            if not sess:
                sess = SessionData(account_id=self.account_id)
                session.add(sess)

            sess.access_token = encrypt_secret(access_token)
            if refresh_token:
                sess.refresh_token = encrypt_secret(refresh_token)
            sess.access_exp = access_exp
            if init_data:
                sess.init_data = encrypt_secret(init_data)

            self._cached_access_token = access_token
            self._cached_access_exp = float(access_exp)

            # 2. Обновляем аккаунт при наличии данных
            if game_user_id or nickname:
                acc_stmt = select(Account).where(Account.id == self.account_id)
                acc_res = await session.execute(acc_stmt)
                acc = acc_res.scalar_one_or_none()
                if acc:
                    if game_user_id:
                        acc.game_user_id = game_user_id
                    if nickname:
                        acc.nickname = nickname

    async def _notify_session_expired(self, owner_tg_id: Optional[int]) -> None:
        """Отправляет rate-limited уведомление в Telegram об истечении игровой сессии."""
        now = time.time()
        last_ts = _EXPIRY_NOTIFY_LAST_TS.get(int(self.account_id), 0.0)
        if (now - last_ts) < _EXPIRY_NOTIFY_COOLDOWN_SEC:
            return
        _EXPIRY_NOTIFY_LAST_TS[int(self.account_id)] = now
        try:
            from core.admin_observer import notify_session_expired
            notify_session_expired(int(self.account_id), owner_tg_id=owner_tg_id, reason="401 / refresh failed")
        except Exception:
            pass
        if not owner_tg_id:
            return

        bot = None
        try:
            from core.runtime_registry import runtime_registry
            for candidate_id in (self.account_id, 1):
                rt = runtime_registry.get(candidate_id)
                notifier = getattr(rt, "notifier", None) if rt is not None else None
                if notifier is not None and getattr(notifier, "bot", None) is not None:
                    bot = notifier.bot
                    break
        except Exception:
            bot = None

        if bot is None:
            return

        text = (
            "Игровая сессия истекла, и автоматическое продление больше недоступно.\n"
            "Откройте панель и переподключите игровой аккаунт за 10 секунд."
        )
        reply_markup = None
        public_url = str(getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
        if public_url.startswith("https://"):
            try:
                from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
                reply_markup = InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="Переподключить игру", web_app=WebAppInfo(url=public_url))]]
                )
            except Exception:
                reply_markup = None
        try:
            await bot.send_message(chat_id=int(owner_tg_id), text=text, reply_markup=reply_markup)
        except Exception as exc:
            logger.warning("Не удалось отправить уведомление об истечении сессии аккаунту %s: %s", self.account_id, exc)
