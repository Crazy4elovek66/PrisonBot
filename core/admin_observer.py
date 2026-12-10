import asyncio
from collections import deque
from datetime import datetime
import html
import logging
import os
import re
import threading
import time
import traceback
from typing import Any, Deque, Dict, Optional, Tuple

import httpx

from core.config import MSK_TZ, STATUS_GUARD_EXEMPT_TG_IDS, settings

logger = logging.getLogger(__name__)

_MAX_MESSAGE_LEN = 3800
_NEW_ERROR_TTL_SEC = 1800.0
_MAX_TRACKED_SIGNATURES = 200
_MAX_COOLDOWN_KEYS = 512

_URL_CREDS_RE = re.compile(r"(://[^:/\s@]+:)([^@/\s]+)(@)")
_BEARER_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*")
_KV_SECRET_RE = re.compile(
    r'(?i)(["\']?(?:access_token|refresh_token|init_data|initData|tg_session_string|password|secret|web_admin_token|tg_bot_token|tg_admin_bot_token|authorization|tgWebAppData)["\']?\s*[:=]\s*["\']?)([^"\'\s,&;}\]]+)'
)
_QUERY_HASH_RE = re.compile(r"(?i)([?&](?:hash|signature|token|access_token|refresh_token)=)([^&\s]+)")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_LONG_NUM_RE = re.compile(r"\b\d{4,}\b")


def sanitize_text(text: Any, max_len: int = _MAX_MESSAGE_LEN) -> str:
    """Маскирует токены, пароли и секреты и ограничивает длину текста под лимит Telegram."""
    raw = str(text if text is not None else "")
    if not raw:
        return ""

    cleaned = _URL_CREDS_RE.sub(r"\1***\3", raw)
    cleaned = _BEARER_RE.sub(r"\1 ***", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1***", cleaned)
    cleaned = _QUERY_HASH_RE.sub(r"\1***", cleaned)

    for attr_name in (
        "TG_BOT_TOKEN",
        "TG_ADMIN_BOT_TOKEN",
        "WEB_ADMIN_TOKEN",
        "SECRETS_ENCRYPTION_KEY",
        "ADMIN_COOKIE_SECRET",
    ):
        secret_val = str(getattr(settings, attr_name, "") or "").strip()
        if len(secret_val) >= 6 and secret_val in cleaned:
            cleaned = cleaned.replace(secret_val, "***")

    if len(cleaned) > max_len:
        cleaned = cleaned[: max(0, max_len - 3)].rstrip() + "..."
    return cleaned


def _format_msk_now() -> str:
    return datetime.now(MSK_TZ).strftime("%d.%m.%Y %H:%M:%S МСК")


def _normalize_signature_msg(msg: str) -> str:
    s = sanitize_text(msg, max_len=300)
    s = _UUID_RE.sub("<UUID>", s)
    s = _LONG_NUM_RE.sub("<N>", s)
    return " ".join(s.split())[:180]


def _format_event_html(
    category: str,
    title: str,
    details: Any = None,
) -> str:
    cat_safe = html.escape(sanitize_text(category, max_len=64))
    title_safe = html.escape(sanitize_text(title, max_len=200))
    lines = [f"<b>[{cat_safe}] {title_safe}</b>"]

    if isinstance(details, dict):
        for k, v in details.items():
            if v is None or v == "":
                continue
            k_safe = html.escape(sanitize_text(k, max_len=64))
            v_str = sanitize_text(v, max_len=1200)
            v_safe = html.escape(v_str)
            if k_safe == "Username" and v_str.startswith("@"):
                lines.append(f"{k_safe}: {v_safe}")
            elif "\n" in v_str or len(v_str) > 90:
                lines.append(f"<b>{k_safe}:</b>\n<code>{v_safe}</code>")
            else:
                lines.append(f"{k_safe}: <code>{v_safe}</code>")
    elif details is not None and str(details).strip():
        lines.append(f"<code>{html.escape(sanitize_text(details, max_len=2400))}</code>")

    lines.append(f"Время: <code>{_format_msk_now()}</code>")
    full = "\n".join(lines)
    if len(full) > _MAX_MESSAGE_LEN:
        full = full[: _MAX_MESSAGE_LEN - 3].rstrip() + "..."
    return full


class AdminObserver:
    """
    Легкий изолированный fire-and-forget наблюдатель для админского Telegram-бота.
    Не блокирует основной event loop, использует ограниченную очередь (maxsize=256) и httpx.
    """

    def __init__(self, maxsize: int = 256) -> None:
        self._maxsize = maxsize
        self._queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._client: Optional[httpx.AsyncClient] = None
        self._cooldowns: Dict[str, float] = {}
        self._allow_in_tests: bool = False

    def resolve_recipient_chat_id(self) -> int:
        try:
            cfg_id = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
            if cfg_id > 0:
                return cfg_id
        except (TypeError, ValueError):
            pass
        return int(STATUS_GUARD_EXEMPT_TG_IDS[0]) if STATUS_GUARD_EXEMPT_TG_IDS else 437225657

    def is_enabled(self) -> bool:
        if not bool(getattr(settings, "ADMIN_OBSERVER_ENABLED", True)):
            return False
        token = str(getattr(settings, "TG_ADMIN_BOT_TOKEN", "") or "").strip()
        return bool(token) and self.resolve_recipient_chat_id() > 0

    async def start(self, http_client: Optional[httpx.AsyncClient] = None) -> None:
        if self._worker_task is not None and not self._worker_task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=self._maxsize)
        if http_client is not None:
            self._client = http_client
            self._allow_in_tests = True
        elif self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        task = self._worker_task
        if task is not None and not task.done():
            if self._queue is not None:
                try:
                    self._queue.put_nowait(None)
                except asyncio.QueueFull:
                    task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                task.cancel()
        self._worker_task = None
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None
        self._queue = None
        self._loop = None
        self._allow_in_tests = False

    def _check_and_set_cooldown(self, dedup_key: Optional[str], cooldown_sec: float) -> bool:
        if not dedup_key or cooldown_sec <= 0:
            return True
        now = time.monotonic()
        until = self._cooldowns.get(dedup_key, 0.0)
        if now < until:
            return False
        if len(self._cooldowns) >= _MAX_COOLDOWN_KEYS:
            expired = [k for k, v in self._cooldowns.items() if v <= now]
            for k in expired:
                self._cooldowns.pop(k, None)
            if len(self._cooldowns) >= _MAX_COOLDOWN_KEYS:
                oldest = next(iter(self._cooldowns))
                self._cooldowns.pop(oldest, None)
        self._cooldowns[dedup_key] = now + float(cooldown_sec)
        return True

    def emit(
        self,
        category: str,
        title: str,
        details: Any = None,
        *,
        level: str = "INFO",
        dedup_key: Optional[str] = None,
        cooldown_sec: float = 0.0,
    ) -> bool:
        """Неблокирующая постановка события в очередь наблюдателя (< 0.05 ms)."""
        try:
            if not self.is_enabled():
                return False
            if not self._check_and_set_cooldown(dedup_key, cooldown_sec):
                return False
            if self._queue is None or self._loop is None or self._loop.is_closed():
                return False

            text = _format_event_html(category, title, details)

            def _enqueue() -> None:
                if self._queue is not None:
                    try:
                        self._queue.put_nowait(text)
                    except asyncio.QueueFull:
                        pass

            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None

            if running_loop is self._loop:
                _enqueue()
            else:
                self._loop.call_soon_threadsafe(_enqueue)
            return True
        except Exception:
            return False

    async def _worker_loop(self) -> None:
        while True:
            try:
                if self._queue is None:
                    break
                item = await self._queue.get()
                if item is None:
                    self._queue.task_done()
                    break
                await self._send_message(str(item))
                self._queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    async def _send_message(self, html_text: str) -> bool:
        try:
            if os.environ.get("PYTEST_CURRENT_TEST") and not self._allow_in_tests:
                return False
            token = str(getattr(settings, "TG_ADMIN_BOT_TOKEN", "") or "").strip()
            chat_id = self.resolve_recipient_chat_id()
            if not token or chat_id <= 0 or self._client is None:
                return False

            url = f"https://api.telegram.org/bot{token}/sendMessage"
            payload = {
                "chat_id": chat_id,
                "text": html_text[:_MAX_MESSAGE_LEN],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            resp = await self._client.post(url, json=payload)
            if resp.status_code == 429:
                retry_after = 2.0
                try:
                    data = resp.json()
                    retry_after = float((data.get("parameters") or {}).get("retry_after") or 2.0)
                except Exception:
                    pass
                await asyncio.sleep(min(max(0.5, retry_after), 10.0))
                resp = await self._client.post(url, json=payload)
            return 200 <= resp.status_code < 300
        except Exception:
            return False


class AdminObserverLogHandler(logging.Handler):
    """
    Умный перехватчик ошибок (ERROR/CRITICAL):
    - немедленный алерт при новой нестандартной ошибке;
    - детектор учащения повторяющихся ошибок (>= N за окно T с антифлуд-cooldown);
    - игнорирует собственные логи core.admin_observer и httpx.
    """

    def __init__(self, observer: AdminObserver) -> None:
        super().__init__(level=logging.ERROR)
        self.observer = observer
        self._seen_at: Dict[str, float] = {}
        self._spikes: Dict[str, Deque[float]] = {}
        self._spike_cooldown_until: Dict[str, float] = {}
        self._transient_aiogram_ts: Deque[float] = deque()

    @staticmethod
    def _is_transient_aiogram_error(rec_name: str, exc_type: str, msg_raw: str, tb_tail: str) -> bool:
        if not (rec_name == "aiogram.dispatcher" or rec_name.startswith("aiogram.dispatcher.")):
            return False
        haystack = f"{exc_type} {msg_raw} {tb_tail}".lower()
        transient_markers = (
            "telegramnetworkerror",
            "telegramservererror",
            "telegramretryafter",
            "connection reset by peer",
            "serverdisconnectederror",
            "bad gateway",
            "clientoserror",
            "cannot connect to host",
        )
        return any(m in haystack for m in transient_markers)

    def _evict_if_needed(self) -> None:
        while len(self._seen_at) >= _MAX_TRACKED_SIGNATURES:
            oldest_key = min(self._seen_at, key=lambda k: self._seen_at[k])
            self._seen_at.pop(oldest_key, None)
            self._spikes.pop(oldest_key, None)
            self._spike_cooldown_until.pop(oldest_key, None)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            rec_name = str(getattr(record, "name", "") or "")
            if rec_name.startswith("core.admin_observer") or rec_name.startswith("httpx"):
                return
            if not self.observer.is_enabled():
                return

            exc_type = "Error"
            tb_tail = ""
            if record.exc_info and record.exc_info[0] is not None:
                exc_type = str(record.exc_info[0].__name__)
                tb_lines = traceback.format_exception(*record.exc_info)
                tb_tail = sanitize_text("".join(tb_lines[-6:]), max_len=900)

            msg_raw = record.getMessage()
            norm_msg = _normalize_signature_msg(msg_raw)
            sig = f"{rec_name}|{exc_type}|{norm_msg}"

            now = time.monotonic()
            spike_count = max(2, int(getattr(settings, "ADMIN_OBSERVER_ERROR_SPIKE_COUNT", 5) or 5))
            spike_window = max(30, int(getattr(settings, "ADMIN_OBSERVER_ERROR_SPIKE_WINDOW_SEC", 300) or 300))
            spike_cooldown = max(60, int(getattr(settings, "ADMIN_OBSERVER_ERROR_COOLDOWN_SEC", 900) or 900))

            if self._is_transient_aiogram_error(rec_name, exc_type, msg_raw, tb_tail):
                q_tr = self._transient_aiogram_ts
                q_tr.append(now)
                cutoff_tr = now - spike_window
                while q_tr and q_tr[0] < cutoff_tr:
                    q_tr.popleft()
                if len(q_tr) < 3:
                    return
                tr_key = "aiogram.dispatcher|transient_polling"
                if now >= self._spike_cooldown_until.get(tr_key, 0.0):
                    self._spike_cooldown_until[tr_key] = now + spike_cooldown
                    tr_details: Dict[str, Any] = {
                        "Модуль": rec_name or "aiogram.dispatcher",
                        "Тип": exc_type,
                        "Детали": sanitize_text(msg_raw, max_len=400),
                        "Повторов": f"{len(q_tr)} за {max(1, spike_window // 60)} мин",
                    }
                    if tb_tail:
                        tr_details["Фрагмент"] = tb_tail
                    self.observer.emit(
                        "УЧАЩЕНИЕ ОШИБКИ",
                        f"{rec_name} ({len(q_tr)}x)",
                        tr_details,
                        level="ERROR",
                    )
                return

            last_seen = self._seen_at.get(sig)
            is_new = last_seen is None or (now - last_seen) > _NEW_ERROR_TTL_SEC

            if sig not in self._seen_at:
                self._evict_if_needed()
            self._seen_at[sig] = now

            q = self._spikes.setdefault(sig, deque())
            q.append(now)
            cutoff = now - spike_window
            while q and q[0] < cutoff:
                q.popleft()

            details: Dict[str, Any] = {
                "Модуль": rec_name or "root",
                "Тип": exc_type,
                "Детали": sanitize_text(msg_raw, max_len=400),
            }
            if tb_tail:
                details["Фрагмент"] = tb_tail

            if is_new:
                self.observer.emit("НОВАЯ ОШИБКА", rec_name or "system", details, level="ERROR")
                return

            if len(q) >= spike_count and now >= self._spike_cooldown_until.get(sig, 0.0):
                self._spike_cooldown_until[sig] = now + spike_cooldown
                details["Повторов"] = f"{len(q)} за {spike_window // 60} мин"
                self.observer.emit(
                    "УЧАЩЕНИЕ ОШИБКИ",
                    f"{rec_name or 'system'} ({len(q)}x)",
                    details,
                    level="ERROR",
                )
        except Exception:
            pass


admin_observer = AdminObserver()


def emit_admin_event(
    category: str,
    title: str,
    details: Any = None,
    *,
    level: str = "INFO",
    dedup_key: Optional[str] = None,
    cooldown_sec: float = 0.0,
) -> bool:
    return admin_observer.emit(
        category,
        title,
        details,
        level=level,
        dedup_key=dedup_key,
        cooldown_sec=cooldown_sec,
    )


def _fmt_who(tg_id: Optional[int], username: Optional[str], full_name: Optional[str]) -> str:
    name_part = str(full_name or "").strip() or "Без имени"
    uname = str(username or "").strip().lstrip("@")
    return f"{name_part} (@{uname})" if uname else name_part


def format_admin_user_lines(
    *,
    full_name: Optional[str] = None,
    username: Optional[str] = None,
    tg_id: Optional[int] = None,
    account_id: Optional[int] = None,
    nickname: Optional[str] = None,
    game_user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Единый порядок полей для всех пользовательских админ-уведомлений (каждый показатель с новой строки)."""
    out: Dict[str, Any] = {}
    name_clean = str(full_name or "").strip()
    if name_clean:
        out["Имя"] = name_clean
    uname = str(username or "").strip().lstrip("@")
    if uname:
        out["Username"] = f"@{uname}"
    if tg_id is not None:
        out["TG ID"] = int(tg_id)
    if account_id is not None:
        out["account_id"] = int(account_id)
    nick_clean = str(nickname or "").strip()
    if nick_clean and nick_clean != "-":
        out["Ник"] = nick_clean
    if game_user_id is not None and str(game_user_id).strip() not in ("", "-", "0"):
        out["Игровой профиль"] = str(game_user_id).strip()
    return out


def notify_new_bot_user(
    tg_id: int,
    username: Optional[str] = None,
    full_name: Optional[str] = None,
    is_first_visit: bool = True,
    account_id: Optional[int] = None,
) -> bool:
    if not is_first_visit:
        return False
    details = format_admin_user_lines(
        full_name=full_name,
        username=username,
        tg_id=tg_id,
        account_id=account_id,
    )
    return emit_admin_event(
        "НОВЫЙ ПОЛЬЗОВАТЕЛЬ",
        "Первый вход в бота",
        details,
        dedup_key=f"bot_first:{tg_id}",
        cooldown_sec=3600.0,
    )


def notify_first_webapp_open(
    tg_id: int,
    username: Optional[str] = None,
    full_name: Optional[str] = None,
    account_id: Optional[int] = None,
    platform: str = "webapp",
) -> bool:
    details = format_admin_user_lines(
        full_name=full_name,
        username=username,
        tg_id=tg_id,
        account_id=account_id,
    )
    details["Платформа"] = platform
    return emit_admin_event(
        "MINI APP",
        "Первое открытие WebApp",
        details,
        dedup_key=f"webapp_first:{tg_id}",
        cooldown_sec=3600.0,
    )


def notify_user_authorized(
    account_id: int,
    tg_id: Optional[int] = None,
    username: Optional[str] = None,
    full_name: Optional[str] = None,
    game_user_id: Optional[int] = None,
    nickname: Optional[str] = None,
    method: str = "init_data",
    is_new: bool = False,
) -> bool:
    details = format_admin_user_lines(
        full_name=full_name,
        username=username,
        tg_id=tg_id,
        account_id=account_id,
        nickname=nickname,
        game_user_id=game_user_id,
    )
    details["Метод"] = method
    details["Статус"] = "новый" if is_new else "повторный вход"
    return emit_admin_event(
        "АВТОРИЗАЦИЯ",
        "Авторизация в боте" if not is_new else "Новая авторизация в игре",
        details,
    )


_TERMS_DEDUP_CACHE: Dict[tuple[int, str], float] = {}
_TERMS_DEDUP_LOCK = threading.Lock()
_TERMS_DEDUP_TTL_SEC = 600.0


def notify_terms_accepted(
    account_id: int,
    tg_id: Optional[int] = None,
    username: Optional[str] = None,
    version: str = "v1",
    full_name: Optional[str] = None,
    nickname: Optional[str] = None,
    game_user_id: Optional[int] = None,
) -> bool:
    ver_clean = str(version or "v1").strip() or "v1"
    dedup_pair = (int(account_id), ver_clean)
    now_m = time.monotonic()
    with _TERMS_DEDUP_LOCK:
        exp = _TERMS_DEDUP_CACHE.get(dedup_pair, 0.0)
        if exp > now_m:
            return False
        if len(_TERMS_DEDUP_CACHE) > 2048:
            for k in [kk for kk, vv in _TERMS_DEDUP_CACHE.items() if vv <= now_m]:
                _TERMS_DEDUP_CACHE.pop(k, None)
        _TERMS_DEDUP_CACHE[dedup_pair] = now_m + _TERMS_DEDUP_TTL_SEC

    details = format_admin_user_lines(
        full_name=full_name,
        username=username,
        tg_id=tg_id,
        account_id=account_id,
        nickname=nickname,
        game_user_id=game_user_id,
    )
    details["Версия"] = ver_clean
    return emit_admin_event(
        "СОГЛАШЕНИЕ",
        "Приняты условия использования",
        details,
        dedup_key=f"terms_acc:{int(account_id)}:{ver_clean}",
        cooldown_sec=_TERMS_DEDUP_TTL_SEC,
    )


def notify_channel_subscription(
    *,
    channel_username: str,
    context: str,
    account_id: Optional[int] = None,
    tg_id: Optional[int] = None,
    username: Optional[str] = None,
    full_name: Optional[str] = None,
    nickname: Optional[str] = None,
    game_user_id: Optional[int] = None,
) -> bool:
    details = format_admin_user_lines(
        full_name=full_name,
        username=username,
        tg_id=tg_id,
        account_id=account_id,
        nickname=nickname,
        game_user_id=game_user_id,
    )
    details["Канал"] = channel_username
    details["Контекст"] = context
    dedup_uid = tg_id if tg_id is not None else account_id
    return emit_admin_event(
        "ПОДПИСКА",
        "Подписка на канал подтверждена",
        details,
        dedup_key=f"channel_sub_ok:{dedup_uid}:{context}",
        cooldown_sec=300.0,
    )


def notify_account_lifecycle(action: str, account_id: int, details: Optional[Dict[str, Any]] = None) -> bool:
    payload = {"account_id": account_id}
    if isinstance(details, dict):
        payload.update(details)
    return emit_admin_event("АККАУНТ", action, payload)


def notify_session_expired(
    account_id: int,
    owner_tg_id: Optional[int] = None,
    reason: str = "401 / refresh failed",
) -> bool:
    return emit_admin_event(
        "СЕССИЯ",
        "Потеря игровой сессии",
        {
            "account_id": account_id,
            "TG ID": owner_tg_id,
            "Причина": reason,
        },
        level="WARNING",
        dedup_key=f"session_expired:{account_id}",
        cooldown_sec=1800.0,
    )


async def collect_lifecycle_account_counts(
    db_engine: Optional[Any] = None,
    registry: Optional[Any] = None,
) -> Tuple[int, int]:
    """Возвращает (authorized_accounts, active_accounts) по данным БД и RuntimeRegistry."""
    if registry is None:
        try:
            from core.runtime_registry import runtime_registry
            registry = runtime_registry
        except Exception:
            registry = None

    runtimes = list(registry.all_runtimes()) if registry is not None else []
    active_rt_ids = [
        int(getattr(rt, "account_id", 0) or 0)
        for rt in runtimes
        if not (
            rt.is_paused()
            if callable(getattr(rt, "is_paused", None))
            else bool(getattr(rt, "_is_paused", False))
        )
    ]
    active_accounts = len(active_rt_ids)
    authorized_accounts = 0

    if db_engine is None:
        try:
            from core.context import bot_context
            db_engine = getattr(bot_context, "db_engine", None)
        except Exception:
            db_engine = None
    if db_engine is None:
        for rt in runtimes:
            cand = getattr(rt, "db_engine", None)
            if cand is not None:
                db_engine = cand
                break

    if db_engine is not None:
        try:
            from core.db.accounts_repo import get_account_classification_stats

            stats = await get_account_classification_stats(engine=db_engine, registry=registry)
            authorized_accounts = int(stats.get("authorized_accounts") or 0)
            active_accounts = int(stats.get("active_accounts") or 0)
        except Exception as e:
            logger.debug("Ошибка подсчета аккаунтов для lifecycle-уведомления: %s", e)

    return authorized_accounts, active_accounts


def notify_system_lifecycle(
    event: str,
    version: str = "",
    authorized_accounts: Optional[int] = None,
    active_accounts: Optional[int] = None,
    registry: Optional[Any] = None,
) -> bool:
    if active_accounts is None:
        if registry is None:
            try:
                from core.runtime_registry import runtime_registry
                registry = runtime_registry
            except Exception:
                registry = None
        if registry is not None:
            active_accounts = sum(
                1
                for rt in registry.all_runtimes()
                if not (
                    rt.is_paused()
                    if callable(getattr(rt, "is_paused", None))
                    else bool(getattr(rt, "_is_paused", False))
                )
            )
        else:
            active_accounts = 0

    if authorized_accounts is None:
        authorized_accounts = int(active_accounts or 0)

    return emit_admin_event(
        "СИСТЕМА",
        event,
        {
            "Версия": version or "-",
            "Авторизовано аккаунтов": int(authorized_accounts),
            "Активных аккаунтов": int(active_accounts),
        },
    )
