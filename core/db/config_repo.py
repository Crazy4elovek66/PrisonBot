from datetime import datetime, timezone
import json
from typing import Any, Dict, List, Optional
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import MSK_TZ
from core.db.engine import get_session
from core.models import AdminAuditLog, BotConfig

_VALID_BOSS_MODES = {"pacansky", "blotnoy", "avtoritetny"}
_BOSS_MODE_ALIASES = {
    "pacansky": "pacansky",
    "pacan": "pacansky",
    "пацанский": "pacansky",
    "blotnoy": "blotnoy",
    "blatnoy": "blotnoy",
    "блатной": "blotnoy",
    "avtoritetny": "avtoritetny",
    "authority": "avtoritetny",
    "авторитетный": "avtoritetny",
}


async def get_or_create_config(account_id: int, engine: Optional[AsyncEngine] = None):
    """Получение или атомарное создание динамического конфига BotConfig для аккаунта."""
    async with get_session(engine) as session:
        stmt = select(BotConfig).where(BotConfig.account_id == account_id)
        res = await session.execute(stmt)
        cfg = res.scalar_one_or_none()
        if not cfg:
            from core.status_guard_settings import get_global_status_guard_enabled
            global_sg = await get_global_status_guard_enabled(session=session)
            ins_stmt = (
                pg_insert(BotConfig)
                .values(account_id=account_id, status_guard_enabled=global_sg)
                .on_conflict_do_nothing(index_elements=["account_id"])
            )
            await session.execute(ins_stmt)
            await session.commit()
            res = await session.execute(stmt)
            cfg = res.scalar_one()
        return cfg


def normalize_boss_mode(mode: Any, default: str = "pacansky") -> str:
    """Нормализует режим атаки босса к каноническому виду."""
    if not mode:
        return default
    key = str(mode).strip().lower()
    return _BOSS_MODE_ALIASES.get(key, default if default in _VALID_BOSS_MODES else "pacansky")


def normalize_boss_targets(raw_targets: Any) -> List[Dict[str, Any]]:
    """
    Нормализует и дедуплицирует очередь целей боссов.
    Удаляет устаревшие записи (boss_id == 1 - старый Кирпич, перенесенный в «Засекречено»)
    и гарантирует единый контракт элементов и синхронизированный монотонный priority (0..N-1).
    """
    if not isinstance(raw_targets, list):
        return []

    normalized: List[Dict[str, Any]] = []
    seen_ids: set[int] = set()
    obsolete_ids = {1}

    for item in raw_targets:
        if isinstance(item, dict):
            if item.get("enabled") is False:
                continue
            raw_id = (
                item.get("bossId")
                if item.get("bossId") is not None
                else (item.get("boss_id") if item.get("boss_id") is not None else item.get("id"))
            )
            if raw_id is None:
                continue
            try:
                boss_id = int(raw_id)
            except (ValueError, TypeError):
                continue
            if boss_id <= 0 or boss_id in obsolete_ids or boss_id in seen_ids:
                continue
            seen_ids.add(boss_id)

            mode = normalize_boss_mode(item.get("mode"), default="pacansky")
            raw_limit = item.get("limit") if item.get("limit") is not None else item.get("daily_limit")
            try:
                limit_val = max(1, min(50, int(raw_limit if raw_limit is not None else 7)))
            except (ValueError, TypeError):
                limit_val = 7

            name_val = item.get("name") or item.get("bossName")
            entry: Dict[str, Any] = {
                "bossId": boss_id,
                "mode": mode,
                "limit": limit_val,
                "enabled": True,
                "priority": len(normalized),
            }
            if name_val:
                entry["name"] = str(name_val)
            normalized.append(entry)
        elif isinstance(item, (int, str)) and str(item).strip().isdigit():
            boss_id = int(str(item).strip())
            if boss_id <= 0 or boss_id in obsolete_ids or boss_id in seen_ids:
                continue
            seen_ids.add(boss_id)
            normalized.append({
                "bossId": boss_id,
                "mode": "pacansky",
                "limit": 7,
                "enabled": True,
                "priority": len(normalized),
            })

    return normalized


def is_worker_active(config) -> bool:
    """Проверка глобальной активности воркера (без учета ночного режима боссов)."""
    return not bool(getattr(config, "is_paused", False))


def is_module_admin_enabled(cfg: Any, module_key: str) -> bool:
    """Возвращает False, если модуль принудительно отключен администратором."""
    if not cfg or not module_key:
        return True
    raw = getattr(cfg, "admin_disabled_modules", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = []
    if not isinstance(raw, (list, tuple, set)):
        return True
    key_norm = str(module_key).strip().lower()
    return key_norm not in {str(x).strip().lower() for x in raw if x}


async def log_admin_action(
    engine: Optional[AsyncEngine],
    account_id: int,
    actor: str,
    action: str,
    target: Optional[str] = None,
    before: Any = None,
    after: Any = None,
    ip_address: Optional[str] = None,
):
    """Записывает действие администратора в таблицу admin_audit_logs."""
    entry = AdminAuditLog(
        account_id=int(account_id or 1),
        actor=str(actor or "admin")[:64],
        action=str(action or "unknown")[:64],
        target=str(target)[:128] if target is not None else None,
        before_json=before,
        after_json=after,
        ip_address=str(ip_address)[:64] if ip_address else None,
    )
    async with get_session(engine) as session:
        session.add(entry)
        await session.commit()
        await session.refresh(entry)
    return entry


def is_night_mode_active(config, now_utc=None) -> bool:
    """
    Проверка активности Ночного режима (строго по МСК, Europe/Moscow).
    Отключает ТОЛЬКО автопризыв и автоатаку боссов.
    """
    if not getattr(config, "sleep_mode_enabled", False):
        return False

    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    now_msk = ref_utc.astimezone(MSK_TZ)
    current_hour = now_msk.hour

    start = int(getattr(config, "sleep_start_hour", 2) or 0) % 24
    end = int(getattr(config, "sleep_end_hour", 7) or 0) % 24

    if start == end:
        return False
    if start < end:
        return start <= current_hour < end
    return current_hour >= start or current_hour < end


async def get_skip_combo_confirm(account_id: int, engine: Optional[AsyncEngine] = None) -> bool:
    """Возвращает per-account флаг отключения модалки подтверждения запуска комбо."""
    try:
        cfg = await get_or_create_config(int(account_id or 1), engine=engine)
        return bool(getattr(cfg, "skip_combo_confirm", False))
    except Exception:
        return False


async def set_skip_combo_confirm(
    account_id: int,
    skip: bool,
    engine: Optional[AsyncEngine] = None,
) -> bool:
    """Сохраняет per-account флаг отключения модалки подтверждения запуска комбо."""
    aid = int(account_id or 1)
    await get_or_create_config(aid, engine=engine)
    async with get_session(engine) as session:
        stmt = select(BotConfig).where(BotConfig.account_id == aid)
        cfg = (await session.execute(stmt)).scalar_one_or_none()
        if cfg is not None:
            cfg.skip_combo_confirm = bool(skip)
            await session.commit()
    return bool(skip)
