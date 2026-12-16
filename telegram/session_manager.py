import asyncio
from contextlib import asynccontextmanager
import hashlib
import os
import logging
import sqlite3
import urllib.parse
import weakref
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from telethon import TelegramClient
from telethon.sessions import StringSession
from core.config import settings
from core.version import get_telethon_client_metadata

logger = logging.getLogger(__name__)


class TelegramSessionNotAuthorizedError(Exception):
    """Выбрасывается, когда сессия Telethon не авторизована."""
    pass


class TelegramFloodWaitError(Exception):
    """Выбрасывается, когда сессия находится в активном FloodWait-карантине."""

    def __init__(self, seconds: float, message: Optional[str] = None) -> None:
        self.seconds = max(1.0, float(seconds or 1.0))
        super().__init__(message or f"FloodWait active ({int(self.seconds)}s)")


_ACTIVE_CLIENTS_BY_PATH: Dict[str, List[Any]] = {}
_SESSION_LOCKS_BY_LOOP: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()


def _mask_proxy_url(proxy_url: Optional[str]) -> str:
    raw = str(proxy_url or "").strip()
    if not raw:
        return ""
    try:
        p = urllib.parse.urlparse(raw)
        host = p.hostname or "unknown"
        port = f":{p.port}" if p.port else ""
        scheme = p.scheme or "proxy"
        return f"{scheme}://{host}{port}"
    except Exception:
        return "<invalid-proxy>"


def parse_telethon_proxy(proxy_url: Optional[str]) -> Optional[Dict[str, Any]]:
    """Парсит socks5://, socks4://, http:// (включая user:pass@host:port) в формат Telethon proxy."""
    raw = str(proxy_url or "").strip()
    if not raw:
        return None
    try:
        parsed = urllib.parse.urlparse(raw)
        scheme = (parsed.scheme or "").lower().strip()
        if scheme in ("socks5", "socks5h"):
            ptype = "socks5"
        elif scheme in ("socks4", "socks4a"):
            ptype = "socks4"
        elif scheme in ("http", "https"):
            ptype = "http"
        else:
            logger.warning("Неподдерживаемая схема прокси для Telethon: %s", _mask_proxy_url(raw))
            return None
        host = parsed.hostname
        port = parsed.port
        if not host or not port or int(port) <= 0 or int(port) > 65535:
            logger.warning("Некорректный host/port прокси для Telethon: %s", _mask_proxy_url(raw))
            return None
        res: Dict[str, Any] = {
            "proxy_type": ptype,
            "addr": host,
            "port": int(port),
            "rdns": True,
        }
        if parsed.username:
            res["username"] = urllib.parse.unquote(parsed.username)
        if parsed.password:
            res["password"] = urllib.parse.unquote(parsed.password)
        return res
    except Exception as exc:
        logger.warning("Ошибка парсинга proxy_url для Telethon (%s): %s", _mask_proxy_url(raw), exc)
        return None


def build_telethon_session_key(
    session_path: Optional[str] = None,
    session_string: Optional[str] = None,
    account_id: Optional[int] = None,
) -> str:
    """Возвращает стабильный ключ блокировки/реестра для файловой сессии или StringSession."""
    s_str = str(session_string or "").strip()
    if s_str:
        digest = hashlib.sha256(s_str.encode("utf-8")).hexdigest()[:12]
        acc_part = str(int(account_id)) if account_id is not None else "anon"
        return f"str:{acc_part}:{digest}"
    raw_path = str(session_path or settings.TG_SESSION_PATH or "storage/user_session").strip()
    norm = raw_path.replace("\\", "/").removesuffix(".session")
    return norm or f"acc:{account_id or 'default'}"


def get_session_lock(session_key: str) -> asyncio.Lock:
    """Возвращает per-session asyncio.Lock для текущего event loop."""
    loop = asyncio.get_running_loop()
    bucket = _SESSION_LOCKS_BY_LOOP.get(loop)
    if bucket is None:
        bucket = {}
        _SESSION_LOCKS_BY_LOOP[loop] = bucket
    lock = bucket.get(session_key)
    if lock is None:
        lock = asyncio.Lock()
        bucket[session_key] = lock
    return lock


def register_telethon_client(client: Any, session_path: Optional[str] = None) -> None:
    """Регистрирует активный Telethon-клиент в пуле для гарантированного отключения при очистке слота."""
    if client is None:
        return
    key = str(session_path or getattr(getattr(client, "session", None), "filename", "") or "").strip()
    if not key:
        return
    bucket = _ACTIVE_CLIENTS_BY_PATH.get(key)
    if bucket is None:
        bucket = []
        _ACTIVE_CLIENTS_BY_PATH[key] = bucket
    if client not in bucket:
        bucket.append(client)


def unregister_telethon_client(client: Any) -> None:
    """Удаляет Telethon-клиент из in-memory пула."""
    if client is None:
        return
    for key, bucket in list(_ACTIVE_CLIENTS_BY_PATH.items()):
        try:
            if client in bucket:
                bucket.remove(client)
            if not bucket:
                _ACTIVE_CLIENTS_BY_PATH.pop(key, None)
        except Exception:
            pass


async def disconnect_clients_for_session(session_key: Optional[str]) -> int:
    """Отключает и выгружает из памяти все Telethon-клиенты, привязанные к указанному пути/имени сессии."""
    needle = str(session_key or "").strip()
    if not needle:
        return 0
    needle_norm = needle.replace("\\", "/").removesuffix(".session")
    targets: List[tuple[str, Any]] = []
    for path_key, bucket in list(_ACTIVE_CLIENTS_BY_PATH.items()):
        pk_norm = str(path_key).replace("\\", "/").removesuffix(".session")
        if pk_norm == needle_norm or pk_norm.endswith("/" + needle_norm) or needle_norm.endswith("/" + pk_norm):
            for cli in list(bucket):
                targets.append((path_key, cli))
    count = 0
    for path_key, cli in targets:
        await safe_disconnect_client(cli, path_key)
        unregister_telethon_client(cli)
        count += 1
    return count


def _schedule_orphan_disconnect(client: Any, path_label: str) -> None:
    """Планирует немедленную выгрузку осиротевшего Telethon-клиента при readonly/удаленной БД."""
    unregister_telethon_client(client)
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(safe_disconnect_client(client, path_label))
    except RuntimeError:
        pass


def _harden_telethon_sqlite_session(client: Any, session_path: Optional[str] = None) -> None:
    """Защищает сохранение состояния Telethon (в т.ч. при отмене _keepalive_loop) от sqlite3.OperationalError."""
    sess = getattr(client, "session", None)
    path_label = str(session_path or getattr(sess, "filename", "") or "unknown")
    register_telethon_client(client, path_label)

    def _handle_sqlite_err(m_name: str, exc: Exception) -> None:
        low = str(exc).lower()
        is_dead_db = ("readonly" in low) or ("no such table" in low) or ("unable to open" in low)
        if is_dead_db:
            if not getattr(client, "_orphaned_disconnected", False):
                try:
                    setattr(client, "_orphaned_disconnected", True)
                except Exception:
                    pass
                logger.warning(
                    "Осиротевшая SQLite-сессия (%s, %s): %s - принудительно отключаем клиент",
                    m_name,
                    path_label,
                    exc,
                )
            _schedule_orphan_disconnect(client, path_label)
        else:
            logger.warning("Ошибка записи SQLite-сессии (%s, %s): %s", m_name, path_label, exc)

    for method_name in ("set_update_state", "save"):
        orig_fn = getattr(sess, method_name, None) if sess is not None else None
        if callable(orig_fn) and not getattr(orig_fn, "_safe_sqlite_wrapped", False):
            def _make_sync_wrapper(fn: Callable[..., Any], m_name: str) -> Callable[..., Any]:
                def _wrapped(*args: Any, **kwargs: Any) -> Any:
                    if getattr(client, "_orphaned_disconnected", False):
                        return None
                    try:
                        return fn(*args, **kwargs)
                    except sqlite3.OperationalError as exc:
                        _handle_sqlite_err(m_name, exc)
                        return None
                setattr(_wrapped, "_safe_sqlite_wrapped", True)
                return _wrapped
            try:
                setattr(sess, method_name, _make_sync_wrapper(orig_fn, method_name))
            except Exception:
                pass

    orig_save_states = getattr(client, "_save_states_and_entities", None)
    if callable(orig_save_states) and not getattr(orig_save_states, "_safe_sqlite_wrapped", False):
        def _safe_save_states(*args: Any, **kwargs: Any) -> Any:
            if getattr(client, "_orphaned_disconnected", False):
                return None
            try:
                return orig_save_states(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                _handle_sqlite_err("save_states", exc)
                return None
        setattr(_safe_save_states, "_safe_sqlite_wrapped", True)
        try:
            setattr(client, "_save_states_and_entities", _safe_save_states)
        except Exception:
            pass


async def safe_disconnect_client(client: Any, session_path: Optional[str] = None) -> None:
    """Безопасно отключает Telethon-клиент, перехватывая sqlite3.OperationalError при закрытии."""
    if client is None:
        return
    unregister_telethon_client(client)
    try:
        await client.disconnect()
    except sqlite3.OperationalError as exc:
        logger.debug("Ошибка SQLite при отключении Telethon (%s): %s", session_path or "unknown", exc)
    except Exception as exc:
        logger.debug("Ошибка при отключении Telethon (%s): %s", session_path or "unknown", exc)


def resolve_session_file_path(
    raw_path: Optional[str],
    base_dir: Optional[Path] = None,
    checked_paths: Optional[List[str]] = None,
) -> Optional[Path]:
    """
    Нормализует путь к файлу Telethon-сессии (.session) относительно корня проекта
    и стандартных директорий storage/ и storage/sessions/.
    """
    raw = str(raw_path or "").strip()
    if not raw:
        return None

    root = base_dir or Path(__file__).resolve().parents[1]
    p = Path(raw)

    base_candidates: List[Path] = []
    if p.is_absolute():
        base_candidates.append(p)
    else:
        base_candidates.append(root / p)
        if base_dir is None:
            base_candidates.append(p)
        if p.parent == Path("."):
            base_candidates.append(root / "storage" / p.name)
            base_candidates.append(root / "storage" / "sessions" / p.name)

    expanded: List[Path] = []
    seen = set()
    for cand in base_candidates:
        variants = [cand]
        if cand.suffix != ".session":
            variants.append(Path(f"{cand}.session"))
        else:
            variants.insert(0, Path(f"{cand}"))
        for v in variants:
            key = str(v)
            if key not in seen:
                seen.add(key)
                expanded.append(v)

    for v in expanded:
        if checked_paths is not None:
            s_v = str(v)
            if s_v not in checked_paths:
                checked_paths.append(s_v)
        if v.exists() and v.is_file():
            return v
    return None


def _harden_session_file_permissions(path_str: Optional[str]) -> None:
    """На POSIX выставляет 0o700 на каталог и 0o600 на .session-файл (на Windows пропускается)."""
    if os.name == "nt" or not path_str:
        return
    try:
        p = Path(path_str)
        if p.parent.exists():
            os.chmod(p.parent, 0o700)
        for cand in (p, Path(f"{p}.session")):
            if cand.exists() and cand.is_file():
                os.chmod(cand, 0o600)
    except OSError:
        pass


def get_telegram_client(
    session_path: Optional[str] = None,
    session_string: Optional[str] = None,
    *,
    proxy_url: Optional[str] = None,
    account_id: Optional[int] = None,
) -> TelegramClient:
    """Создает и настраивает экземпляр TelegramClient (файловая сессия или StringSession, с прокси)."""
    meta = get_telethon_client_metadata()
    proxy_cfg = parse_telethon_proxy(proxy_url) if proxy_url else None
    client_kwargs: Dict[str, Any] = {
        "api_id": settings.TG_API_ID,
        "api_hash": settings.TG_API_HASH,
        "lang_code": settings.CLIENT_LANGUAGE,
        "system_lang_code": settings.CLIENT_LANGUAGE,
        **meta,
    }
    if proxy_cfg is not None:
        client_kwargs["proxy"] = proxy_cfg

    if session_string and str(session_string).strip():
        s_str = str(session_string).strip()
        client = TelegramClient(StringSession(s_str), **client_kwargs)
        s_key = build_telethon_session_key(session_string=s_str, account_id=account_id)
        register_telethon_client(client, s_key)
        return client

    path = session_path or settings.TG_SESSION_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _harden_session_file_permissions(path)

    client = TelegramClient(path, **client_kwargs)
    _harden_telethon_sqlite_session(client, path)
    _harden_session_file_permissions(path)
    return client


@asynccontextmanager
async def managed_telegram_client(
    session_path: Optional[str] = None,
    session_string: Optional[str] = None,
    *,
    proxy_url: Optional[str] = None,
    account_id: Optional[int] = None,
    client_factory: Optional[Callable[..., Any]] = None,
):
    """Безопасный контекст-менеджер Telethon: per-session Lock -> connect в try -> гарантированный disconnect + unregister."""
    s_key = build_telethon_session_key(
        session_path=session_path,
        session_string=session_string,
        account_id=account_id,
    )
    lock = get_session_lock(s_key)
    async with lock:
        if client_factory is not None:
            client = client_factory()
        else:
            client = get_telegram_client(
                session_path=session_path,
                session_string=session_string,
                proxy_url=proxy_url,
                account_id=account_id,
            )
        register_telethon_client(client, s_key)
        try:
            is_conn = client.is_connected() if hasattr(client, "is_connected") else False
            if not is_conn:
                await client.connect()
            yield client
        finally:
            await safe_disconnect_client(client, s_key)
            unregister_telethon_client(client)


async def interactive_login(
    session_path: Optional[str] = None,
    phone: Optional[str] = None,
    code_callback: Optional[Callable[[], str]] = None,
    password_callback: Optional[Callable[[], str]] = None,
) -> None:
    """Интерактивная авторизация в Telegram для создания .session файла."""
    client = get_telegram_client(session_path)
    await client.connect()

    try:
        target_phone = phone or settings.TG_PHONE
        if not target_phone:
            target_phone = input("Введите номер телефона (с кодом страны, например +79991234567): ").strip()

        if not await client.is_user_authorized():
            logger.info(f"Запрос кода авторизации для {target_phone}...")
            await client.send_code_request(target_phone)

            if code_callback:
                code = code_callback()
            else:
                code = input("Введите полученный код подтверждения: ").strip()

            try:
                await client.sign_in(target_phone, code)
            except Exception as e:
                # Если включена 2FA (облачный пароль)
                if "Two-steps verification" in str(e) or "SessionPasswordNeededError" in type(e).__name__:
                    if password_callback:
                        pwd = password_callback()
                    else:
                        pwd = input("Введите 2FA облачный пароль: ").strip()
                    await client.sign_in(password=pwd)
                else:
                    raise e

        me = await client.get_me()
        logger.info(f"Успешная авторизация в Telegram! Пользователь: {me.first_name} (@{me.username}) [ID: {me.id}]")
    finally:
        await safe_disconnect_client(client, session_path)
