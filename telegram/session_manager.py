import os
import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable, List, Optional
from telethon import TelegramClient
from telethon.sessions import StringSession
from core.config import settings
from core.version import get_telethon_client_metadata

logger = logging.getLogger(__name__)


class TelegramSessionNotAuthorizedError(Exception):
    """Выбрасывается, когда сессия Telethon не авторизована."""
    pass


def _harden_telethon_sqlite_session(client: Any, session_path: Optional[str] = None) -> None:
    """Защищает сохранение состояния Telethon (в т.ч. при отмене _keepalive_loop) от sqlite3.OperationalError."""
    sess = getattr(client, "session", None)
    path_label = str(session_path or getattr(sess, "filename", "") or "unknown")

    for method_name in ("set_update_state", "save"):
        orig_fn = getattr(sess, method_name, None) if sess is not None else None
        if callable(orig_fn) and not getattr(orig_fn, "_safe_sqlite_wrapped", False):
            def _make_sync_wrapper(fn: Callable[..., Any], m_name: str) -> Callable[..., Any]:
                def _wrapped(*args: Any, **kwargs: Any) -> Any:
                    try:
                        return fn(*args, **kwargs)
                    except sqlite3.OperationalError as exc:
                        logger.warning("Ошибка записи SQLite-сессии (%s, %s): %s", m_name, path_label, exc)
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
            try:
                return orig_save_states(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                logger.warning("SQLite readonly/locked при сохранении состояния Telethon (%s): %s", path_label, exc)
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
    try:
        await client.disconnect()
    except sqlite3.OperationalError as exc:
        logger.warning("Ошибка SQLite при отключении Telethon (%s): %s", session_path or "unknown", exc)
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


def get_telegram_client(
    session_path: Optional[str] = None,
    session_string: Optional[str] = None,
) -> TelegramClient:
    """Создает и настраивает экземпляр TelegramClient (файловая сессия или StringSession)."""
    meta = get_telethon_client_metadata()
    if session_string and str(session_string).strip():
        return TelegramClient(
            StringSession(str(session_string).strip()),
            api_id=settings.TG_API_ID,
            api_hash=settings.TG_API_HASH,
            lang_code=settings.CLIENT_LANGUAGE,
            system_lang_code=settings.CLIENT_LANGUAGE,
            **meta,
        )

    path = session_path or settings.TG_SESSION_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    client = TelegramClient(
        path,
        api_id=settings.TG_API_ID,
        api_hash=settings.TG_API_HASH,
        lang_code=settings.CLIENT_LANGUAGE,
        system_lang_code=settings.CLIENT_LANGUAGE,
        **meta,
    )
    _harden_telethon_sqlite_session(client, path)
    return client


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
