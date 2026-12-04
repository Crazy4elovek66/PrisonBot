import json
import logging
from datetime import datetime
from typing import Any, Optional, Tuple

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_engine, get_session
from core.models import BotConfig, GlobalSetting

logger = logging.getLogger(__name__)

STATUS_GUARD_GLOBAL_KEY = "status_guard_global"

# Кэш вида (engine_id, enabled_bool), чтобы не смешивать разные test engines
_STATUS_GUARD_CACHE: Optional[Tuple[int, bool]] = None


def invalidate_status_guard_cache() -> None:
    """Сбрасывает in-memory кэш глобального выключателя StatusGuard."""
    global _STATUS_GUARD_CACHE
    _STATUS_GUARD_CACHE = None


async def _read_global_enabled_from_session(session: AsyncSession) -> Tuple[bool, bool]:
    row = (
        await session.execute(
            select(GlobalSetting).where(GlobalSetting.key == STATUS_GUARD_GLOBAL_KEY)
        )
    ).scalar_one_or_none()
    if row is not None and row.value_json:
        try:
            parsed = json.loads(row.value_json)
            if isinstance(parsed, dict) and "enabled" in parsed:
                return bool(parsed["enabled"]), True
        except Exception:
            pass

    # Инициализация при отсутствии записи: True, только если хотя бы у одного BotConfig уже включен status_guard_enabled
    any_enabled = (
        await session.execute(
            select(BotConfig.id).where(BotConfig.status_guard_enabled == True).limit(1)
        )
    ).scalar_one_or_none()
    return bool(any_enabled is not None), False


async def get_global_status_guard_enabled(
    session: Optional[AsyncSession] = None,
    *,
    engine: Optional[Any] = None,
) -> bool:
    """Возвращает глобальное состояние тумблера StatusGuard (True = включен, False = выключен)."""
    global _STATUS_GUARD_CACHE
    if session is not None:
        try:
            val, _ = await _read_global_enabled_from_session(session)
            return val
        except Exception as e:
            logger.debug("Ошибка чтения status_guard_global из сессии: %s", e)
            return False

    eng = engine or get_engine()
    eng_id = id(eng)
    if _STATUS_GUARD_CACHE is not None and _STATUS_GUARD_CACHE[0] == eng_id:
        return bool(_STATUS_GUARD_CACHE[1])

    try:
        async with get_session(eng) as db_sess:
            val, has_row = await _read_global_enabled_from_session(db_sess)
            if has_row:
                _STATUS_GUARD_CACHE = (eng_id, bool(val))
            return bool(val)
    except Exception as e:
        logger.debug("Ошибка чтения status_guard_global из БД: %s", e)
        return False


async def set_global_status_guard_enabled(
    enabled: bool,
    *,
    engine: Optional[Any] = None,
    sync_all_configs: bool = True,
) -> bool:
    """Сохраняет глобальный флаг StatusGuard в global_settings и синхронизирует все BotConfig."""
    global _STATUS_GUARD_CACHE
    val = bool(enabled)
    eng = engine or get_engine()
    payload_str = json.dumps({"enabled": val}, ensure_ascii=False)

    async with get_session(eng) as session:
        row = (
            await session.execute(
                select(GlobalSetting).where(GlobalSetting.key == STATUS_GUARD_GLOBAL_KEY)
            )
        ).scalar_one_or_none()
        if row is None:
            session.add(
                GlobalSetting(
                    key=STATUS_GUARD_GLOBAL_KEY,
                    value_json=payload_str,
                    updated_at=datetime.utcnow(),
                )
            )
        else:
            row.value_json = payload_str
            row.updated_at = datetime.utcnow()

        if sync_all_configs:
            await session.execute(
                update(BotConfig).values(status_guard_enabled=val)
            )
        await session.commit()

    _STATUS_GUARD_CACHE = (id(eng), val)
    return val
