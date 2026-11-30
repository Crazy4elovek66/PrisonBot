import base64
import hashlib
import logging
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from core.config import settings

logger = logging.getLogger(__name__)

ENC_PREFIX = "enc:v1:"
_warned_fallback = False


def _derive_fernet_key(secret_material: str) -> bytes:
    """Derives a 32-byte urlsafe-base64 Fernet key from arbitrary secret material."""
    digest = hashlib.sha256(secret_material.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def get_secrets_fernet() -> Fernet:
    """Returns a Fernet instance configured from SECRETS_ENCRYPTION_KEY or a deterministic fallback."""
    global _warned_fallback
    raw_key = (getattr(settings, "SECRETS_ENCRYPTION_KEY", "") or "").strip()
    if raw_key:
        material = f"prisonbot-key-v1:{raw_key}"
    else:
        if not _warned_fallback:
            logger.warning("SECRETS_ENCRYPTION_KEY не задан - используется производный ключ")
            _warned_fallback = True
        fallback_secret = (getattr(settings, "WEB_ADMIN_TOKEN", "") or "local").strip() or "local"
        material = f"prisonbot-fallback-v1:{fallback_secret}"
    return Fernet(_derive_fernet_key(material))


def is_encrypted_secret(value: Optional[str]) -> bool:
    """Checks whether a stored secret string already carries the enc:v1: prefix."""
    return isinstance(value, str) and value.startswith(ENC_PREFIX)


def encrypt_secret(value: Optional[str]) -> Optional[str]:
    """Encrypts a secret string with Fernet, preserving None/empty and already encrypted values."""
    if value is None or value == "":
        return value
    if is_encrypted_secret(value):
        return value
    token = get_secrets_fernet().encrypt(value.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_secret(value: Optional[str]) -> Optional[str]:
    """Decrypts an enc:v1: secret, or returns legacy plaintext values as-is."""
    if value is None or value == "":
        return value
    if not is_encrypted_secret(value):
        return value
    token_part = value[len(ENC_PREFIX):]
    try:
        return get_secrets_fernet().decrypt(token_part.encode("ascii")).decode("utf-8")
    except InvalidToken:
        logger.error("Не удалось расшифровать токен сессии (InvalidToken) - потребуется обновление сессии")
        return None
    except Exception as e:
        logger.error(f"Ошибка расшифровки токена сессии: {e}")
        return None
