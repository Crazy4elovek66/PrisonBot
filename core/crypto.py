import base64
import hashlib
import logging
import os
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from core.config import settings

logger = logging.getLogger(__name__)

ENC_PREFIX = "enc:v1:"
_warned_dev_ephemeral = False
_warned_legacy_fallback = False
_DEV_EPHEMERAL_FERNET_KEY: Optional[bytes] = None


def _derive_fernet_key(secret_material: str) -> bytes:
    """Derives a 32-byte urlsafe-base64 Fernet key from arbitrary secret material."""
    digest = hashlib.sha256(secret_material.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _build_fernet_from_key(raw_key: str) -> Fernet:
    return Fernet(_derive_fernet_key(f"prisonbot-key-v1:{raw_key}"))


def validate_secrets_config(*, require_cookie_secret: bool = False) -> None:
    """Fail-fast проверка конфигурации ключей шифрования при DEBUG=False."""
    if getattr(settings, "DEBUG", False):
        return
    raw_key = (getattr(settings, "SECRETS_ENCRYPTION_KEY", "") or "").strip()
    admin_tok = (getattr(settings, "WEB_ADMIN_TOKEN", "") or "").strip()
    if not raw_key or raw_key in ("prison_local_admin", "local", "change_me_secret_key"):
        raise RuntimeError(
            "SECRETS_ENCRYPTION_KEY must be configured with a strong secret when DEBUG=False"
        )
    if admin_tok and raw_key == admin_tok:
        raise RuntimeError(
            "SECRETS_ENCRYPTION_KEY must not equal WEB_ADMIN_TOKEN when DEBUG=False"
        )
    cookie_secret = (
        getattr(settings, "WEB_COOKIE_SECRET", "")
        or getattr(settings, "ADMIN_COOKIE_SECRET", "")
        or ""
    ).strip()
    if require_cookie_secret:
        if not cookie_secret or cookie_secret in ("local", "prison_local_admin"):
            raise RuntimeError(
                "WEB_COOKIE_SECRET must be configured with a strong secret when DEBUG=False"
            )
    if cookie_secret and cookie_secret == raw_key:
        raise RuntimeError(
            "WEB_COOKIE_SECRET must not equal SECRETS_ENCRYPTION_KEY when DEBUG=False"
        )


def _get_primary_fernet() -> Fernet:
    global _warned_dev_ephemeral, _DEV_EPHEMERAL_FERNET_KEY
    raw_key = (getattr(settings, "SECRETS_ENCRYPTION_KEY", "") or "").strip()
    if raw_key:
        if not getattr(settings, "DEBUG", False):
            admin_tok = (getattr(settings, "WEB_ADMIN_TOKEN", "") or "").strip()
            if raw_key in ("prison_local_admin", "local") or (admin_tok and raw_key == admin_tok):
                raise RuntimeError(
                    "SECRETS_ENCRYPTION_KEY is invalid or matches WEB_ADMIN_TOKEN when DEBUG=False"
                )
        return _build_fernet_from_key(raw_key)

    if not getattr(settings, "DEBUG", False):
        raise RuntimeError(
            "SECRETS_ENCRYPTION_KEY is required when DEBUG=False (legacy WEB_ADMIN_TOKEN fallback is disabled)"
        )

    if not _warned_dev_ephemeral:
        logger.warning("DEBUG=True и SECRETS_ENCRYPTION_KEY не задан - используется временный dev-ключ в памяти")
        _warned_dev_ephemeral = True
    if _DEV_EPHEMERAL_FERNET_KEY is None:
        _DEV_EPHEMERAL_FERNET_KEY = Fernet.generate_key()
    return Fernet(_DEV_EPHEMERAL_FERNET_KEY)


def get_secrets_keyring() -> MultiFernet:
    """Возвращает MultiFernet keyring: [primary, *previous_keys, optional_legacy_admin_fallback]."""
    global _warned_legacy_fallback
    keys: List[Fernet] = [_get_primary_fernet()]

    prev_raw = str(getattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", "") or "").strip()
    if prev_raw:
        for item in prev_raw.split(","):
            k = item.strip()
            if not k:
                continue
            keys.append(_build_fernet_from_key(k))

    if bool(getattr(settings, "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK", False)):
        if not _warned_legacy_fallback:
            logger.warning(
                "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK=True: включено read-only чтение старых секретов на базе WEB_ADMIN_TOKEN"
            )
            _warned_legacy_fallback = True
        fallback_secret = (getattr(settings, "WEB_ADMIN_TOKEN", "") or "local").strip() or "local"
        keys.append(Fernet(_derive_fernet_key(f"prisonbot-fallback-v1:{fallback_secret}")))

    return MultiFernet(keys)


def get_secrets_fernet() -> MultiFernet:
    """Совместимый алиас для получения активного MultiFernet keyring."""
    return get_secrets_keyring()


def is_encrypted_secret(value: Optional[str]) -> bool:
    """Checks whether a stored secret string already carries the enc:v1: prefix."""
    return isinstance(value, str) and value.startswith(ENC_PREFIX)


def is_encrypted_with_primary(value: Optional[str]) -> bool:
    """Проверяет, расшифровывается ли значение текущим основным ключом без fallback/previous."""
    if not is_encrypted_secret(value):
        return False
    token_part = value[len(ENC_PREFIX):]
    try:
        _get_primary_fernet().decrypt(token_part.encode("ascii"))
        return True
    except Exception:
        return False


def encrypt_secret(value: Optional[str]) -> Optional[str]:
    """Encrypts a secret string with the primary Fernet key, preserving None/empty and already encrypted values."""
    if value is None or value == "":
        return value
    if is_encrypted_secret(value):
        return value
    token = _get_primary_fernet().encrypt(value.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def reencrypt_secret(value: Optional[str]) -> Optional[str]:
    """Расшифровывает секрет (keyring или legacy plaintext) и шифрует основным SECRETS_ENCRYPTION_KEY."""
    if value is None or value == "":
        return value
    plain = decrypt_secret(value)
    if plain is None:
        return None
    token = _get_primary_fernet().encrypt(plain.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_secret(value: Optional[str]) -> Optional[str]:
    """Decrypts an enc:v1: secret via keyring, or returns legacy plaintext values as-is."""
    if value is None or value == "":
        return value
    if not is_encrypted_secret(value):
        return value
    token_part = value[len(ENC_PREFIX):]
    try:
        return get_secrets_keyring().decrypt(token_part.encode("ascii")).decode("utf-8")
    except InvalidToken:
        logger.error("Не удалось расшифровать токен сессии (InvalidToken) - потребуется обновление сессии")
        return None
    except Exception as e:
        logger.error(f"Ошибка расшифровки токена сессии: {e}")
        return None
