"""Сервис гибридного онбординга игроков: initData/URL/refreshToken и Telegram (код/2FA/QR)."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import unquote

import httpx
import segno
from sqlalchemy import select
from telethon import functions
from telethon.errors import (
    AuthRestartError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberBannedError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)

from core.config import settings
from core.crypto import decrypt_secret, encrypt_secret
from core.db.engine import PROJECT_ROOT, get_engine, get_session
from core.models import Account, BotConfig, SessionData
from core.runtime_registry import get_lifecycle_manager
from telegram.session_manager import get_telegram_client
from telegram.webview import WebViewExtractor

logger = logging.getLogger(__name__)


class OnboardingError(Exception):
    """Понятная ошибка онбординга для отображения пользователю."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "onboarding_error",
        flood_wait_sec: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.flood_wait_sec = flood_wait_sec


def mask_phone_number(raw: Optional[str]) -> Optional[str]:
    """Маскирует номер телефона для логов и UI (+7999***4567)."""
    if not raw:
        return None
    digits = re.sub(r"\D+", "", str(raw))
    if not digits:
        return None
    if len(digits) <= 6:
        return "***"
    return f"+{digits[:4]}***{digits[-4:]}"


def _map_telethon_error(exc: BaseException, *, default_msg: str) -> OnboardingError:
    """Преобразует исключения Telethon MTProto в понятные русскоязычные ошибки."""
    if isinstance(exc, OnboardingError):
        return exc
    if isinstance(exc, PhoneNumberInvalidError):
        return OnboardingError(
            "Неверный формат номера. Укажите номер с кодом страны, например +79991234567.",
            status_code=400,
            code="phone_number_invalid",
        )
    if isinstance(exc, PhoneCodeInvalidError):
        return OnboardingError(
            "Неверный код. Проверьте 5 цифр из сообщения от Telegram и попробуйте снова.",
            status_code=400,
            code="phone_code_invalid",
        )
    if isinstance(exc, PhoneCodeExpiredError):
        return OnboardingError(
            'Код устарел. Нажмите "Отправить код повторно".',
            status_code=400,
            code="phone_code_expired",
        )
    if isinstance(exc, PasswordHashInvalidError):
        return OnboardingError(
            "Неверный облачный пароль (2FA). Проверьте раскладку и попробуйте снова.",
            status_code=400,
            code="password_invalid",
        )
    if isinstance(exc, FloodWaitError):
        secs = max(1, int(getattr(exc, "seconds", 60) or 60))
        return OnboardingError(
            f"Слишком много попыток. Повторите через {secs} сек.",
            status_code=429,
            code="flood_wait",
            flood_wait_sec=secs,
        )
    if isinstance(exc, PhoneNumberBannedError):
        return OnboardingError(
            "Этот номер телефона заблокирован в Telegram.",
            status_code=403,
            code="phone_banned",
        )
    if isinstance(exc, AuthRestartError):
        return OnboardingError(
            "Telegram перезапустил процесс входа. Запросите код заново.",
            status_code=400,
            code="auth_restart",
        )
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, OSError, ConnectionError)):
        return OnboardingError(
            "Временная ошибка соединения с Telegram. Попробуйте еще раз.",
            status_code=503,
            code="tg_network_error",
        )
    return OnboardingError(default_msg, status_code=400, code="tg_auth_error")


def normalize_phone_number(raw: str) -> str:
    """Умная нормализация номера телефона для входа в Telegram."""
    s = str(raw or "").strip()
    has_plus = s.startswith("+")
    digits = re.sub(r"\D+", "", s)
    if not digits:
        raise OnboardingError("Введите номер телефона.")
    if has_plus:
        if not (10 <= len(digits) <= 15):
            raise OnboardingError("Некорректная длина номера телефона (ожидается 10-15 цифр).")
        return f"+{digits}"
    if len(digits) == 10:
        return f"+7{digits}"
    if len(digits) == 11 and digits[0] in ("7", "8"):
        return f"+7{digits[1:]}"
    if 10 <= len(digits) <= 15:
        return f"+{digits}"
    raise OnboardingError("Проверьте номер телефона (например: +7 999 123-45-67 или 9991234567).")


def extract_game_credentials_from_input(raw_input: str) -> Dict[str, str]:
    """Извлекает initData или refreshToken из ссылки WebView, сырого initData, JWT или JSON."""
    cleaned = str(raw_input or "").strip()
    if not cleaned:
        raise OnboardingError("Введите ссылку из игры, строку initData или refreshToken.")

    if cleaned.startswith("{"):
        try:
            payload = json.loads(cleaned)
        except Exception:
            payload = None
        if isinstance(payload, dict):
            init_val = payload.get("initData") or payload.get("init_data")
            if isinstance(init_val, str) and init_val.strip():
                return extract_game_credentials_from_input(init_val)
            refresh_val = payload.get("refreshToken") or payload.get("refresh_token") or payload.get("refresh")
            if isinstance(refresh_val, str) and refresh_val.strip():
                return {"mode": "refresh_token", "refresh_token": refresh_val.strip()}

    if "tgWebAppData=" in cleaned:
        target_part = cleaned
        if "#" in cleaned:
            target_part = cleaned.split("#", 1)[1]
        elif "?" in cleaned:
            target_part = cleaned.split("?", 1)[1]

        match = re.search(r"tgWebAppData=([^#?]+)", target_part)
        if not match:
            raise OnboardingError("Не удалось извлечь tgWebAppData из ссылки.")

        raw_val = match.group(1)
        sub_match = re.search(r"^(.*?)(?:&tgWebApp[a-zA-Z0-9_]*=|$)", raw_val)
        if sub_match:
            raw_val = sub_match.group(1)

        decoded = raw_val
        for _ in range(2):
            decoded = unquote(decoded)
            if "hash=" in decoded and ("user=" in decoded or "query_id=" in decoded or "auth_date=" in decoded):
                break

        if "hash=" in decoded and ("user=" in decoded or "query_id=" in decoded):
            return {"mode": "init_data", "init_data": decoded.strip()}

    if "hash=" in cleaned and ("user=" in cleaned or "query_id=" in cleaned):
        return {"mode": "init_data", "init_data": cleaned}

    if "=" not in cleaned and len(cleaned) >= 40 and len(cleaned.split(".")) == 3:
        return {"mode": "refresh_token", "refresh_token": cleaned}

    raise OnboardingError(
        "Не удалось распознать ссылку или данные игры. Вставьте полную ссылку с tgWebAppData или строку initData."
    )


async def _exchange_credentials_with_game_server(
    creds: Dict[str, str],
    *,
    proxy_url: Optional[str] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """Выполняет логин/рефреш на игровом сервере и проверяет профиль через /api/player/init."""
    owns_client = http_client is None
    client = http_client
    if client is None:
        use_http2 = importlib.util.find_spec("h2") is not None
        kwargs: Dict[str, Any] = {
            "base_url": settings.API_BASE_URL,
            "http2": use_http2,
            "headers": settings.default_headers,
            "timeout": httpx.Timeout(15.0, connect=5.0),
        }
        if proxy_url:
            kwargs["proxy"] = proxy_url
        client = httpx.AsyncClient(**kwargs)

    try:
        mode = creds["mode"]
        if mode == "init_data":
            resp = await client.post(
                "/api/auth/login",
                json={"initData": creds["init_data"]},
                headers=settings.default_headers,
            )
            init_data_val: Optional[str] = creds["init_data"]
        else:
            resp = await client.post(
                "/api/auth/refresh",
                json={"refresh": creds["refresh_token"]},
                headers=settings.default_headers,
            )
            init_data_val = None

        if resp.status_code != 200:
            raise OnboardingError(
                f"Игровой сервер отклонил данные входа (HTTP {resp.status_code}). Проверьте актуальность ссылки.",
                status_code=400,
                code="game_auth_rejected",
            )

        login_data = resp.json() if resp.content else {}
        access_token = login_data.get("accessToken") or login_data.get("access")
        refresh_token = login_data.get("refreshToken") or login_data.get("refresh") or creds.get("refresh_token")
        access_exp = int(login_data.get("accessExp", time.time() + 86400))

        if not access_token:
            raise OnboardingError("Игровой сервер не вернул токен доступа.")

        auth_headers = {**settings.default_headers, "Authorization": f"Bearer {access_token}"}
        init_resp = await client.post("/api/player/init", json={}, headers=auth_headers)
        if init_resp.status_code != 200:
            raise OnboardingError(
                f"Не удалось проверить игровой профиль (HTTP {init_resp.status_code}).",
                status_code=400,
                code="game_init_failed",
            )
        init_payload = init_resp.json() if init_resp.content else {}
        player_obj = init_payload.get("player") if isinstance(init_payload.get("player"), dict) else init_payload

        raw_uid = (
            (player_obj.get("userId") if isinstance(player_obj, dict) else None)
            or (player_obj.get("id") if isinstance(player_obj, dict) else None)
            or login_data.get("userId")
        )
        raw_nick = (
            (player_obj.get("nickname") if isinstance(player_obj, dict) else None)
            or login_data.get("nickname")
        )
        game_user_id = int(raw_uid) if raw_uid is not None else None
        nickname = str(raw_nick).strip()[:100] if raw_nick else None

        return {
            "access_token": str(access_token),
            "refresh_token": str(refresh_token) if refresh_token else None,
            "access_exp": access_exp,
            "init_data": init_data_val,
            "game_user_id": game_user_id,
            "nickname": nickname,
        }
    except OnboardingError:
        raise
    except Exception as exc:
        logger.warning("Ошибка связи с игровым сервером при онбординге: %s", exc)
        raise OnboardingError("Не удалось подключиться к игровому серверу. Попробуйте еще раз.", status_code=502)
    finally:
        if owns_client and client is not None:
            await client.aclose()


async def _finalize_account_connection(
    account_id: int,
    auth_result: Dict[str, Any],
    *,
    session_name: Optional[str] = None,
    db_engine: Optional[Any] = None,
    lifecycle_manager: Optional[Any] = None,
) -> Dict[str, Any]:
    eng = db_engine or get_engine()
    acc_id = int(account_id)
    game_user_id = auth_result.get("game_user_id")
    nickname = auth_result.get("nickname")

    async with get_session(eng) as session:
        try:
            from sqlalchemy import text
            if getattr(getattr(eng, "dialect", None), "name", "") == "postgresql":
                await session.execute(text("SELECT pg_advisory_xact_lock(918273645)"))
        except Exception:
            pass

        acc_res = await session.execute(select(Account).where(Account.id == acc_id).with_for_update())
        acc = acc_res.scalar_one_or_none()
        if acc is None:
            raise OnboardingError("Аккаунт не найден.", status_code=404, code="account_not_found")
        if acc.status in ("waitlisted", "suspended", "deleting"):
            raise OnboardingError("Доступ к подключению для текущего статуса ограничен.", status_code=403, code="forbidden_status")

        if acc.status != "active" and getattr(acc, "role", "user") != "superadmin":
            from core.db.accounts_repo import _compute_slots_in_session
            slots_now = await _compute_slots_in_session(session)
            max_slots = int(slots_now.get("max_active_slots") or 0)
            active_cnt_res = await session.execute(
                select(Account.id).where(
                    Account.status == "active",
                    Account.role != "superadmin",
                    Account.id != acc_id,
                )
            )
            active_others = len(active_cnt_res.all())
            if active_others >= max_slots:
                raise OnboardingError(
                    "Свободные слоты закончились. Заявка переведена в ожидание.",
                    status_code=409,
                    code="slots_full",
                )

        if game_user_id is not None:
            dup_res = await session.execute(
                select(Account).where(
                    Account.game_user_id == int(game_user_id),
                    Account.id != acc_id,
                    Account.status == "active",
                ).with_for_update()
            )
            if dup_res.scalar_one_or_none() is not None:
                raise OnboardingError(
                    "Этот игровой аккаунт уже подключен к другому профилю.",
                    status_code=409,
                    code="duplicate_game_account",
                )

        sess_res = await session.execute(select(SessionData).where(SessionData.account_id == acc_id))
        sess = sess_res.scalar_one_or_none()
        if sess is None:
            sess = SessionData(account_id=acc_id)
            session.add(sess)

        sess.access_token = encrypt_secret(auth_result["access_token"])
        if auth_result.get("refresh_token"):
            sess.refresh_token = encrypt_secret(auth_result["refresh_token"])
        sess.access_exp = int(auth_result["access_exp"])
        if auth_result.get("init_data"):
            sess.init_data = encrypt_secret(auth_result["init_data"])

        if game_user_id is not None:
            acc.game_user_id = int(game_user_id)
        if nickname:
            acc.nickname = nickname
        if session_name:
            acc.session_name = session_name
        acc.status = "active"
        acc.is_active = True

        cfg_res = await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))
        if cfg_res.scalar_one_or_none() is None:
            session.add(BotConfig(account_id=acc_id))

        await session.flush()

    mgr = lifecycle_manager if lifecycle_manager is not None else get_lifecycle_manager()
    if mgr is not None:
        running = getattr(mgr, "_runtimes", {})
        if acc_id in running:
            await mgr.reload_account(acc_id)
        else:
            await mgr.start_account(acc_id)

    return {
        "success": True,
        "account_id": acc_id,
        "status": "active",
        "game_user_id": game_user_id,
        "nickname": nickname,
        "has_tg_session": bool(session_name),
    }


async def connect_account_via_game_input(
    account_id: int,
    raw_input: str,
    *,
    db_engine: Optional[Any] = None,
    lifecycle_manager: Optional[Any] = None,
    http_client: Optional[httpx.AsyncClient] = None,
    session_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Подключает или переподключает аккаунт по ссылке/initData/refreshToken и сразу запускает рантайм."""
    eng = db_engine or get_engine()
    acc_id = int(account_id)
    proxy_url: Optional[str] = None

    async with get_session(eng) as session:
        acc_res = await session.execute(select(Account).where(Account.id == acc_id))
        acc = acc_res.scalar_one_or_none()
        if acc is None:
            raise OnboardingError("Аккаунт не найден.", status_code=404, code="account_not_found")
        if acc.status in ("waitlisted", "suspended"):
            raise OnboardingError("Подключение недоступно для текущего статуса.", status_code=403, code="forbidden_status")
        if acc.proxy_url:
            proxy_url = decrypt_secret(acc.proxy_url)

    creds = extract_game_credentials_from_input(raw_input)
    auth_result = await _exchange_credentials_with_game_server(
        creds,
        proxy_url=proxy_url,
        http_client=http_client,
    )
    return await _finalize_account_connection(
        acc_id,
        auth_result,
        session_name=session_name,
        db_engine=eng,
        lifecycle_manager=lifecycle_manager,
    )


@dataclass
class _TgOnboardingFlow:
    flow_id: str
    account_id: int
    mode: str  # "phone" | "qr"
    state: str  # "awaiting_code" | "awaiting_qr" | "awaiting_2fa" | "connecting_game" | "completed" | "error"
    client: Any
    session_path: str
    session_name: str
    created_at: float = field(default_factory=time.monotonic)
    phone: Optional[str] = None
    phone_code_hash: Optional[str] = None
    resend_available_at: float = 0.0
    flood_wait_until: float = 0.0
    password_hint: Optional[str] = None
    tg_session_saved: bool = False
    qr_login: Optional[Any] = None
    qr_url: Optional[str] = None
    qr_svg_data_uri: Optional[str] = None
    bg_task: Optional[asyncio.Task] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    cancelled: bool = False


_STEP_LABELS_RU: Dict[str, str] = {
    "offer": "Оферта",
    "choose_method": "Выбор способа",
    "waiting_code": "Ждет код",
    "waiting_2fa": "Ждет 2FA",
    "waiting_qr": "Сканирует QR",
    "connecting_game": "Подключение к игре",
    "game_connect_error": "Ошибка входа в игру",
    "error": "Ошибка входа",
    "completed": "Подключен",
}


class TelegramOnboardingManager:
    """Менеджер временных Telethon-сессий онбординга (номер+код+2FA и QR) с TTL 600с."""

    FLOW_TTL_SEC = 600.0
    CONTACT_TTL_SEC = 300.0
    RESEND_COOLDOWN_SEC = 60.0
    GAME_CONNECT_RETRIES = 2
    GAME_CONNECT_RETRY_DELAY_SEC = 2.0

    def __init__(self) -> None:
        self._flows: Dict[str, _TgOnboardingFlow] = {}
        self._account_flow: Dict[int, str] = {}
        self._account_locks: Dict[int, asyncio.Lock] = {}
        self._received_contacts: Dict[int, tuple] = {}
        self._lock = asyncio.Lock()

    def _get_account_lock(self, account_id: int) -> asyncio.Lock:
        acc_id = int(account_id)
        lock = self._account_locks.get(acc_id)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[acc_id] = lock
        return lock

    def store_received_contact(self, tg_user_id: int, phone: str) -> str:
        """Сохраняет номер из Telegram requestContact во временный буфер (TTL 5 мин)."""
        clean = normalize_phone_number(phone)
        self._received_contacts[int(tg_user_id)] = (clean, time.time() + self.CONTACT_TTL_SEC)
        return clean

    def get_received_contact(self, tg_user_id: int, *, consume: bool = False) -> Optional[str]:
        entry = self._received_contacts.get(int(tg_user_id))
        if not entry:
            return None
        phone, exp_ts = entry
        if time.time() > exp_ts:
            self._received_contacts.pop(int(tg_user_id), None)
            return None
        if consume:
            self._received_contacts.pop(int(tg_user_id), None)
        return phone

    def get_onboarding_status(
        self,
        acc: Optional[Account],
        *,
        has_game_session: bool = False,
        tg_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Возвращает детальный этап онбординга и состояние активного потока (для UI и админки)."""
        now = time.time()
        acc_id = int(acc.id) if acc is not None else None
        flow: Optional[_TgOnboardingFlow] = None
        if acc_id is not None:
            fid = self._account_flow.get(acc_id)
            if fid:
                cand = self._flows.get(fid)
                if cand is not None and (time.monotonic() - cand.created_at) <= self.FLOW_TTL_SEC:
                    flow = cand

        step = "choose_method"
        if acc is not None:
            if acc.status == "active" and has_game_session:
                step = "completed"
            elif flow is not None:
                st_map = {
                    "awaiting_code": "waiting_code",
                    "awaiting_2fa": "waiting_2fa",
                    "awaiting_qr": "waiting_qr",
                    "connecting_game": "connecting_game",
                    "completed": "completed",
                    "error": "game_connect_error" if flow.tg_session_saved else "error",
                }
                step = st_map.get(flow.state, "choose_method")
            elif not getattr(acc, "terms_accepted_at", None):
                step = "offer"
            elif getattr(acc, "session_name", None) and not has_game_session:
                step = "game_connect_error"

        resend_after = max(0, int(round(flow.resend_available_at - now))) if flow and flow.resend_available_at > now else 0
        flood_wait = max(0, int(round(flow.flood_wait_until - now))) if flow and flow.flood_wait_until > now else 0
        rec_phone = self.get_received_contact(int(tg_user_id)) if tg_user_id is not None else None

        return {
            "onboarding_step": step,
            "onboarding_step_label": _STEP_LABELS_RU.get(step, step),
            "flow_id": flow.flow_id if flow is not None else None,
            "mode": flow.mode if flow is not None else None,
            "masked_phone": mask_phone_number(flow.phone) if flow is not None else None,
            "resend_after_sec": resend_after,
            "flood_wait_sec": flood_wait,
            "password_hint": flow.password_hint if flow is not None else None,
            "received_contact_phone": rec_phone,
            "received_contact_masked": mask_phone_number(rec_phone),
            "can_retry_game": bool(
                (flow is not None and flow.tg_session_saved)
                or (acc is not None and getattr(acc, "session_name", None) and not has_game_session)
            ),
            "error": flow.error if flow is not None else None,
        }

    @staticmethod
    def is_telethon_available() -> bool:
        return bool(getattr(settings, "TG_API_ID", 0) and getattr(settings, "TG_API_HASH", ""))

    @staticmethod
    def session_name_for_account(account_id: int) -> str:
        return f"storage/sessions/acc_{int(account_id)}"

    @staticmethod
    def get_session_path(account_id: int) -> Path:
        sessions_dir = PROJECT_ROOT / "storage" / "sessions"
        sessions_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(sessions_dir, 0o700)
        except Exception:
            pass
        return sessions_dir / f"acc_{int(account_id)}"

    @staticmethod
    def make_qr_svg_data_uri(qr_url: str) -> str:
        qr = segno.make(qr_url, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", scale=6, border=2, dark="#1f1a17", light="#f5efe6")
        return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    async def _close_flow(self, flow_id: str) -> None:
        flow = self._flows.pop(flow_id, None)
        if flow is None:
            return
        flow.cancelled = True
        if self._account_flow.get(flow.account_id) == flow_id:
            self._account_flow.pop(flow.account_id, None)
        if flow.bg_task is not None and flow.bg_task is not asyncio.current_task() and not flow.bg_task.done():
            flow.bg_task.cancel()
        from telegram.session_manager import safe_disconnect_client
        await safe_disconnect_client(flow.client, getattr(flow, "session_path", None))

    async def _cleanup_expired(self) -> None:
        now = time.monotonic()
        expired = [fid for fid, fl in self._flows.items() if (now - fl.created_at) > self.FLOW_TTL_SEC]
        for fid in expired:
            await self._close_flow(fid)

    async def cancel_flow(self, account_id: int, flow_id: Optional[str] = None) -> None:
        async with self._lock:
            target_id = flow_id or self._account_flow.get(int(account_id))
            if target_id and target_id in self._flows:
                if self._flows[target_id].account_id == int(account_id):
                    await self._close_flow(target_id)

    async def clear_account_onboarding(self, account_id: int, tg_user_id: Optional[int] = None) -> None:
        """Полностью закрывает активные потоки онбординга и очищает буфер контакта при удалении аккаунта."""
        await self.cancel_flow(int(account_id))
        if tg_user_id is not None:
            self._received_contacts.pop(int(tg_user_id), None)

    async def _extract_init_data_from_client(self, client: Any) -> str:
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
            raise OnboardingError("Telegram не вернул ссылку игры при входе.")
        return WebViewExtractor.parse_tg_web_app_data_from_url(result.url)

    async def _save_tg_session_record(
        self,
        account_id: int,
        session_name: str,
        *,
        db_engine: Optional[Any] = None,
    ) -> None:
        eng = db_engine or get_engine()
        try:
            async with get_session(eng) as session:
                res = await session.execute(select(Account).where(Account.id == int(account_id)))
                acc = res.scalar_one_or_none()
                if acc is not None and session_name:
                    acc.session_name = session_name
                    await session.flush()
        except Exception as exc:
            logger.debug("Не удалось предсохранить session_name для аккаунта %s: %s", account_id, exc)

    async def _finalize_tg_and_connect_game(
        self,
        flow: _TgOnboardingFlow,
        *,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        retry_delay_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Единый сквозной авто-дожим TG -> Game (для Phone и QR) с сохранением TG-сессии и ретраями."""
        flow.state = "connecting_game"
        flow.tg_session_saved = True
        flow.error = None
        await self._save_tg_session_record(flow.account_id, flow.session_name, db_engine=db_engine)

        delay = self.GAME_CONNECT_RETRY_DELAY_SEC if retry_delay_sec is None else max(0.0, float(retry_delay_sec))
        last_exc: Optional[Exception] = None
        attempts = max(1, int(self.GAME_CONNECT_RETRIES) + 1)

        try:
            for attempt in range(attempts):
                try:
                    if webview_extractor is not None:
                        init_data = await webview_extractor.fetch_fresh_init_data(session_path=flow.session_path)
                    else:
                        init_data = await self._extract_init_data_from_client(flow.client)

                    res = await connect_account_via_game_input(
                        flow.account_id,
                        init_data,
                        db_engine=db_engine,
                        lifecycle_manager=lifecycle_manager,
                        http_client=http_client,
                        session_name=flow.session_name,
                    )
                    flow.state = "completed"
                    flow.result = res
                    await self._close_flow(flow.flow_id)
                    return res
                except OnboardingError as exc:
                    if exc.status_code in (403, 404, 409):
                        flow.state = "error"
                        flow.error = exc.message
                        await self._close_flow(flow.flow_id)
                        raise
                    last_exc = exc
                except Exception as exc:
                    last_exc = exc

                if attempt + 1 < attempts and delay > 0:
                    await asyncio.sleep(delay)

            # Все попытки подключения к игре исчерпаны: TG-сессия сохранена, клиент закрываем
            flow.state = "error"
            msg = (
                last_exc.message
                if isinstance(last_exc, OnboardingError)
                else "Telegram подключен, но игра временно недоступна. Нажмите «Повторить подключение к игре»."
            )
            flow.error = msg
            try:
                await flow.client.disconnect()
            except Exception:
                pass
            raise OnboardingError(msg, status_code=502, code="game_connect_retryable")
        except OnboardingError:
            raise
        except Exception as exc:
            flow.state = "error"
            flow.error = "Не удалось завершить подключение к игре."
            try:
                await flow.client.disconnect()
            except Exception:
                pass
            raise OnboardingError(flow.error, status_code=502, code="game_connect_retryable") from exc

    async def _complete_tg_flow(
        self,
        flow: _TgOnboardingFlow,
        *,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        retry_delay_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        return await self._finalize_tg_and_connect_game(
            flow,
            db_engine=db_engine,
            lifecycle_manager=lifecycle_manager,
            webview_extractor=webview_extractor,
            http_client=http_client,
            retry_delay_sec=retry_delay_sec,
        )

    async def retry_game_connection(
        self,
        account_id: int,
        *,
        client_factory: Optional[Callable[[str], Any]] = None,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        retry_delay_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Повторная попытка подключения игры по уже сохраненной Telegram-сессии без повторного ввода кода."""
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            sess_path = str(self.get_session_path(acc_id))
            sess_name = self.session_name_for_account(acc_id)
            client = client_factory(sess_path) if client_factory else get_telegram_client(sess_path)
            try:
                if webview_extractor is None:
                    await client.connect()
                flow = _TgOnboardingFlow(
                    flow_id=uuid.uuid4().hex,
                    account_id=acc_id,
                    mode="phone",
                    state="connecting_game",
                    client=client,
                    session_path=sess_path,
                    session_name=sess_name,
                    tg_session_saved=True,
                )
                return await self._finalize_tg_and_connect_game(
                    flow,
                    db_engine=db_engine,
                    lifecycle_manager=lifecycle_manager,
                    webview_extractor=webview_extractor,
                    http_client=http_client,
                    retry_delay_sec=retry_delay_sec,
                )
            finally:
                from telegram.session_manager import safe_disconnect_client
                await safe_disconnect_client(client, sess_path)

    async def start_phone_login(
        self,
        account_id: int,
        phone: str,
        *,
        client_factory: Optional[Callable[[str], Any]] = None,
    ) -> Dict[str, Any]:
        if not self.is_telethon_available() and client_factory is None:
            raise OnboardingError("Вход через Telegram временно недоступен.", status_code=503, code="telethon_unavailable")

        clean_phone = normalize_phone_number(phone)
        masked = mask_phone_number(clean_phone)

        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            await self._cleanup_expired()
            prev_fid = self._account_flow.get(acc_id)
            if prev_fid:
                await self._close_flow(prev_fid)

            sess_path = str(self.get_session_path(acc_id))
            sess_name = self.session_name_for_account(acc_id)
            client = client_factory(sess_path) if client_factory else get_telegram_client(sess_path)
            try:
                await client.connect()
                sent = await client.send_code_request(clean_phone)
            except Exception as exc:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                mapped = _map_telethon_error(exc, default_msg="Не удалось отправить код в Telegram. Проверьте номер телефона.")
                logger.warning("Ошибка отправки кода Telegram для аккаунта %s (%s): %s", acc_id, masked, mapped.code)
                raise mapped

            flow_id = uuid.uuid4().hex
            now_ts = time.time()
            flow = _TgOnboardingFlow(
                flow_id=flow_id,
                account_id=acc_id,
                mode="phone",
                state="awaiting_code",
                client=client,
                session_path=sess_path,
                session_name=sess_name,
                phone=clean_phone,
                phone_code_hash=getattr(sent, "phone_code_hash", None),
                resend_available_at=now_ts + self.RESEND_COOLDOWN_SEC,
            )
            self._flows[flow_id] = flow
            self._account_flow[acc_id] = flow_id
            return {
                "flow_id": flow_id,
                "state": "awaiting_code",
                "onboarding_step": "waiting_code",
                "masked_phone": masked,
                "resend_after_sec": int(self.RESEND_COOLDOWN_SEC),
                "expires_at": int(now_ts + self.FLOW_TTL_SEC),
            }

    async def resend_phone_code(self, account_id: int, flow_id: Optional[str] = None) -> Dict[str, Any]:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            await self._cleanup_expired()
            fid = flow_id or self._account_flow.get(acc_id)
            flow = self._flows.get(fid) if fid else None
            if flow is None or flow.account_id != acc_id or flow.mode != "phone" or not flow.phone:
                raise OnboardingError("Сессия входа истекла. Укажите номер телефона заново.", status_code=400, code="flow_expired")

            now_ts = time.time()
            if flow.resend_available_at > now_ts:
                rem = max(1, int(round(flow.resend_available_at - now_ts)))
                raise OnboardingError(
                    f"Повторная отправка кода будет доступна через {rem} сек.",
                    status_code=429,
                    code="resend_cooldown",
                    flood_wait_sec=rem,
                )

            try:
                sent = await flow.client.send_code_request(flow.phone)
            except Exception as exc:
                mapped = _map_telethon_error(exc, default_msg="Не удалось повторно отправить код в Telegram.")
                if mapped.flood_wait_sec:
                    flow.flood_wait_until = time.time() + mapped.flood_wait_sec
                logger.warning("Ошибка повторной отправки кода Telegram для аккаунта %s (%s): %s", acc_id, mask_phone_number(flow.phone), mapped.code)
                raise mapped

            flow.phone_code_hash = getattr(sent, "phone_code_hash", None)
            flow.resend_available_at = time.time() + self.RESEND_COOLDOWN_SEC
            flow.state = "awaiting_code"
            flow.error = None
            return {
                "flow_id": flow.flow_id,
                "state": "awaiting_code",
                "onboarding_step": "waiting_code",
                "masked_phone": mask_phone_number(flow.phone),
                "resend_after_sec": int(self.RESEND_COOLDOWN_SEC),
            }

    async def verify_phone_code(
        self,
        account_id: int,
        flow_id: Optional[str] = None,
        code: Optional[str] = None,
        password: Optional[str] = None,
        *,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        retry_delay_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            await self._cleanup_expired()
            fid = flow_id or self._account_flow.get(acc_id)
            flow = self._flows.get(fid) if fid else None
            if flow is None or flow.account_id != acc_id or flow.mode != "phone":
                raise OnboardingError("Сессия входа истекла. Запросите код заново.", status_code=400, code="flow_expired")

            try:
                if flow.state == "awaiting_2fa":
                    if not password:
                        raise OnboardingError("Введите облачный пароль (2FA).")
                    await flow.client.sign_in(password=str(password))
                else:
                    clean_code = re.sub(r"[\s\-]+", "", str(code or "").strip())
                    if not clean_code:
                        raise OnboardingError("Введите код подтверждения из Telegram.")
                    try:
                        await flow.client.sign_in(
                            phone=flow.phone,
                            code=clean_code,
                            phone_code_hash=flow.phone_code_hash,
                        )
                    except SessionPasswordNeededError:
                        if password:
                            await flow.client.sign_in(password=str(password))
                        else:
                            flow.state = "awaiting_2fa"
                            hint = None
                            try:
                                pwd_info = await flow.client(functions.account.GetPasswordRequest())
                                hint = getattr(pwd_info, "hint", None) or None
                            except Exception:
                                pass
                            flow.password_hint = hint
                            return {
                                "flow_id": flow.flow_id,
                                "state": "awaiting_2fa",
                                "status": "waiting_2fa",
                                "onboarding_step": "waiting_2fa",
                                "password_hint": hint,
                                "masked_phone": mask_phone_number(flow.phone),
                            }
            except OnboardingError:
                raise
            except Exception as exc:
                mapped = _map_telethon_error(exc, default_msg="Неверный код или пароль 2FA. Проверьте данные и попробуйте снова.")
                if mapped.flood_wait_sec:
                    flow.flood_wait_until = time.time() + mapped.flood_wait_sec
                flow.error = mapped.message
                logger.warning("Ошибка подтверждения входа Telegram для аккаунта %s: %s", acc_id, mapped.code)
                raise mapped

            return await self._finalize_tg_and_connect_game(
                flow,
                db_engine=db_engine,
                lifecycle_manager=lifecycle_manager,
                webview_extractor=webview_extractor,
                http_client=http_client,
                retry_delay_sec=retry_delay_sec,
            )

    async def verify_phone_2fa(
        self,
        account_id: int,
        password: str,
        *,
        flow_id: Optional[str] = None,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        retry_delay_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        return await self.verify_phone_code(
            account_id,
            flow_id=flow_id,
            password=password,
            db_engine=db_engine,
            lifecycle_manager=lifecycle_manager,
            webview_extractor=webview_extractor,
            http_client=http_client,
            retry_delay_sec=retry_delay_sec,
        )

    async def _finalize_qr_flow(
        self,
        flow: _TgOnboardingFlow,
        *,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        try:
            if webview_extractor is not None:
                init_data = await webview_extractor.fetch_fresh_init_data(session_path=flow.session_path)
            else:
                init_data = await self._extract_init_data_from_client(flow.client)
        finally:
            try:
                await flow.client.disconnect()
            except Exception:
                pass

        return await connect_account_via_game_input(
            flow.account_id,
            init_data,
            db_engine=db_engine,
            lifecycle_manager=lifecycle_manager,
            http_client=http_client,
            session_name=flow.session_name,
        )

    async def _run_qr_wait_loop(
        self,
        flow: _TgOnboardingFlow,
        *,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        deadline = flow.created_at + self.FLOW_TTL_SEC
        try:
            while not flow.cancelled and time.monotonic() < deadline:
                try:
                    await flow.qr_login.wait(timeout=28.0)
                    if flow.cancelled:
                        return
                    res = await self._finalize_qr_flow(
                        flow,
                        db_engine=db_engine,
                        lifecycle_manager=lifecycle_manager,
                        webview_extractor=webview_extractor,
                        http_client=http_client,
                    )
                    flow.result = res
                    flow.state = "completed"
                    return
                except asyncio.TimeoutError:
                    if flow.cancelled or time.monotonic() >= deadline:
                        break
                    try:
                        await flow.qr_login.recreate()
                        new_url = await self._extract_qr_url(flow.qr_login)
                        if new_url is None:
                            res = await self._finalize_qr_flow(
                                flow,
                                db_engine=db_engine,
                                lifecycle_manager=lifecycle_manager,
                                webview_extractor=webview_extractor,
                                http_client=http_client,
                            )
                            flow.result = res
                            flow.state = "completed"
                            return
                        flow.qr_url = new_url
                        flow.qr_svg_data_uri = self.make_qr_svg_data_uri(new_url)
                    except Exception as rec_exc:
                        logger.warning("Ошибка обновления QR-токена для аккаунта %s: %s", flow.account_id, rec_exc)
                        flow.error = "Не удалось обновить QR-код."
                        flow.state = "error"
                        return
                except SessionPasswordNeededError:
                    flow.state = "awaiting_2fa"
                    return
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    logger.warning("Ошибка фонового QR-входа для аккаунта %s: %s", flow.account_id, exc)
                    flow.error = "Не удалось завершить вход по QR-коду."
                    flow.state = "error"
                    try:
                        await flow.client.disconnect()
                    except Exception:
                        pass
                    return

            if not flow.cancelled and flow.state == "awaiting_qr":
                flow.error = "QR-код истек. Сгенерируйте новый."
                flow.state = "error"
                try:
                    await flow.client.disconnect()
                except Exception:
                    pass
        except asyncio.CancelledError:
            return

    @staticmethod
    def _is_login_token_success(qr_login: Any) -> bool:
        resp = getattr(qr_login, "_resp", None)
        return resp is not None and type(resp).__name__ == "LoginTokenSuccess"

    @staticmethod
    async def _extract_qr_url(qr_login: Any) -> Optional[str]:
        """Безопасно извлекает tg://login?... URL из qr_login, обрабатывая LoginTokenSuccess/LoginTokenMigrateTo."""
        if TelegramOnboardingManager._is_login_token_success(qr_login):
            return None
        try:
            url = qr_login.url
            return str(url) if url else None
        except AttributeError as exc:
            if "logintokensuccess" in str(exc).lower():
                return None
            resp = getattr(qr_login, "_resp", None)
            if resp is not None and type(resp).__name__ == "LoginTokenSuccess":
                return None
            if resp is not None and type(resp).__name__ == "LoginTokenMigrateTo" and hasattr(qr_login, "recreate"):
                await qr_login.recreate()
                if TelegramOnboardingManager._is_login_token_success(qr_login):
                    return None
                url = qr_login.url
                return str(url) if url else None
            raise

    async def start_qr_login(
        self,
        account_id: int,
        *,
        client_factory: Optional[Callable[[str], Any]] = None,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        if not self.is_telethon_available() and client_factory is None:
            raise OnboardingError("Вход через Telegram временно недоступен.", status_code=503, code="telethon_unavailable")

        acc_id = int(account_id)
        async with self._lock:
            await self._cleanup_expired()
            prev_fid = self._account_flow.get(acc_id)
            if prev_fid:
                await self._close_flow(prev_fid)

            sess_path = str(self.get_session_path(acc_id))
            sess_name = self.session_name_for_account(acc_id)
            client = client_factory(sess_path) if client_factory else get_telegram_client(sess_path)
            qr_login: Any = None
            qr_url: Optional[str] = None
            already_authorized = False
            try:
                await client.connect()
                is_auth_fn = getattr(client, "is_user_authorized", None)
                if callable(is_auth_fn):
                    try:
                        auth_res = await is_auth_fn()
                        if isinstance(auth_res, bool) and auth_res:
                            already_authorized = True
                    except Exception:
                        pass

                if not already_authorized:
                    qr_login = await client.qr_login()
                    qr_url = await self._extract_qr_url(qr_login)
                    if qr_url is None:
                        already_authorized = True
            except Exception as exc:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                logger.warning("Ошибка запуска QR-входа Telegram для аккаунта %s: %s", acc_id, exc)
                raise OnboardingError("Не удалось создать QR-код для входа.")

            flow_id = uuid.uuid4().hex
            if already_authorized:
                flow = _TgOnboardingFlow(
                    flow_id=flow_id,
                    account_id=acc_id,
                    mode="qr",
                    state="finalizing",
                    client=client,
                    session_path=sess_path,
                    session_name=sess_name,
                    qr_login=qr_login,
                )
                res = await self._finalize_qr_flow(
                    flow,
                    db_engine=db_engine,
                    lifecycle_manager=lifecycle_manager,
                    webview_extractor=webview_extractor,
                    http_client=http_client,
                )
                flow.result = res
                flow.state = "completed"
                self._flows[flow_id] = flow
                self._account_flow[acc_id] = flow_id
                return {
                    "flow_id": flow_id,
                    "state": "completed",
                    "status": "authorized",
                    "already_authorized": True,
                    "qr_url": None,
                    "qr_svg_data_uri": None,
                    "expires_at": int(time.time() + self.FLOW_TTL_SEC),
                    **res,
                }

            qr_svg = self.make_qr_svg_data_uri(qr_url)
            flow = _TgOnboardingFlow(
                flow_id=flow_id,
                account_id=acc_id,
                mode="qr",
                state="awaiting_qr",
                client=client,
                session_path=sess_path,
                session_name=sess_name,
                qr_login=qr_login,
                qr_url=qr_url,
                qr_svg_data_uri=qr_svg,
            )
            flow.bg_task = asyncio.create_task(
                self._run_qr_wait_loop(
                    flow,
                    db_engine=db_engine,
                    lifecycle_manager=lifecycle_manager,
                    webview_extractor=webview_extractor,
                    http_client=http_client,
                )
            )
            self._flows[flow_id] = flow
            self._account_flow[acc_id] = flow_id
            return {
                "flow_id": flow_id,
                "state": "awaiting_qr",
                "qr_url": flow.qr_url,
                "qr_svg_data_uri": flow.qr_svg_data_uri,
                "expires_at": int(time.time() + self.FLOW_TTL_SEC),
            }

    async def poll_qr_login(
        self,
        account_id: int,
        flow_id: str,
        password: Optional[str] = None,
        *,
        db_engine: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        webview_extractor: Optional[Any] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        acc_id = int(account_id)
        async with self._lock:
            await self._cleanup_expired()
            flow = self._flows.get(flow_id)
            if flow is None or flow.account_id != acc_id or flow.mode != "qr":
                raise OnboardingError("QR-код истек. Сгенерируйте новый.", status_code=400, code="flow_expired")

            if flow.state == "completed" and flow.result is not None:
                res = dict(flow.result)
                await self._close_flow(flow_id)
                return res

            if flow.state == "error":
                err_msg = flow.error or "Не удалось завершить вход по QR-коду."
                await self._close_flow(flow_id)
                raise OnboardingError(err_msg)

            if flow.state == "awaiting_2fa":
                if not password:
                    return {"flow_id": flow_id, "state": "awaiting_2fa"}
                try:
                    await flow.client.sign_in(password=str(password))
                except Exception as exc:
                    logger.warning("Ошибка 2FA при QR-входе для аккаунта %s: %s", acc_id, exc)
                    raise OnboardingError("Неверный пароль 2FA. Проверьте данные и попробуйте снова.")
                return await self._complete_tg_flow(
                    flow,
                    db_engine=db_engine,
                    lifecycle_manager=lifecycle_manager,
                    webview_extractor=webview_extractor,
                    http_client=http_client,
                )

            return {
                "flow_id": flow_id,
                "state": "awaiting_qr",
                "qr_url": flow.qr_url,
                "qr_svg_data_uri": flow.qr_svg_data_uri,
            }

    async def close_account_flow(self, account_id: int) -> bool:
        """Принудительно закрывает и отключает активный Telethon-клиент онбординга для account_id."""
        acc_id = int(account_id)
        async with self._lock:
            fid = self._account_flow.get(acc_id)
            if not fid:
                return False
            await self._close_flow(fid)
            return True


telegram_onboarding_manager = TelegramOnboardingManager()
