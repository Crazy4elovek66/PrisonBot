"""Канонический хелпер полного удаления аккаунта пользователя и всех его данных."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import settings

logger = logging.getLogger(__name__)


def remove_account_session_files(account_id: int, session_name: Optional[str] = None) -> List[str]:
    """Безопасно удаляет файлы персональной Telethon-сессии строго внутри storage/sessions/."""
    import core.db.engine as db_engine_mod

    acc_id = int(account_id)
    project_root = Path(db_engine_mod.PROJECT_ROOT).resolve()
    sessions_dir = (project_root / "storage" / "sessions").resolve()
    prefix = f"acc_{acc_id}"

    base_candidates: List[Path] = [(sessions_dir / prefix).resolve()]
    if session_name:
        raw_path = Path(str(session_name).strip())
        cand = raw_path if raw_path.is_absolute() else (project_root / raw_path)
        try:
            resolved = cand.resolve()
            if resolved.is_relative_to(sessions_dir) and resolved.name.startswith(prefix):
                if resolved not in base_candidates:
                    base_candidates.append(resolved)
        except Exception:
            pass

    suffixes = ("", ".session", ".session-journal", ".session-wal", ".session-shm")
    removed: List[str] = []
    seen_files: set[Path] = set()
    for base in base_candidates:
        if not base.is_relative_to(sessions_dir) or not base.name.startswith(prefix):
            continue
        for suf in suffixes:
            target = base if suf == "" else Path(f"{base}{suf}")
            try:
                res_target = target.resolve()
            except Exception:
                continue
            if res_target in seen_files:
                continue
            seen_files.add(res_target)
            if res_target.is_file():
                try:
                    res_target.unlink(missing_ok=True)
                    removed.append(res_target.name)
                except Exception as exc:
                    logger.warning("Не удалось удалить файл сессии %s: %s", res_target.name, exc)
    return removed


async def purge_account_completely(
    account_id: int,
    *,
    engine: Optional[AsyncEngine] = None,
    lifecycle_manager: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Единый канонический пайплайн полного удаления аккаунта:
    останавливает воркеры, очищает онбординг, тикеты, кэши, StateHub, файлы сессии и каскадно БД.
    Запрещает удаление superadmin / id == 1.
    """
    from core.database import (
        clear_last_known_resources,
        delete_account_completely,
        get_account_by_id,
    )
    from core.onboarding import telegram_onboarding_manager
    from core.runtime_registry import get_lifecycle_manager
    from core.state_hub import state_hub

    acc_id = int(account_id)
    acc = await get_account_by_id(acc_id, engine=engine)
    if acc is None:
        return {"deleted": False, "reason": "not_found"}
    if acc_id == 1 or str(getattr(acc, "role", "") or "").strip().lower() == "superadmin":
        raise ValueError("Нельзя удалить аккаунт суперадмина")

    try:
        await telegram_onboarding_manager.clear_account_onboarding(
            acc_id,
            tg_user_id=getattr(acc, "owner_tg_id", None),
        )
    except Exception as exc:
        logger.debug("clear_account_onboarding error for acc_id=%s: %s", acc_id, exc)

    mgr = lifecycle_manager or get_lifecycle_manager()
    if mgr is not None and acc_id in getattr(mgr, "_runtimes", {}):
        await mgr.stop_account(acc_id)

    del_res = await delete_account_completely(acc_id, engine=engine)
    if not del_res.get("deleted"):
        return {"deleted": False, "reason": "not_found"}

    clear_last_known_resources(acc_id)
    try:
        from web.auth import revoke_live_tickets_for_account
        revoke_live_tickets_for_account(acc_id)
    except Exception:
        pass
    try:
        from web.deps import invalidate_subcaches
        invalidate_subcaches(acc_id)
    except Exception:
        pass
    try:
        state_hub.clear_account(acc_id)
    except Exception:
        pass

    snap = del_res.get("snapshot") or {}
    removed_files = remove_account_session_files(acc_id, snap.get("session_name"))
    return {
        "deleted": True,
        "account_id": acc_id,
        "deleted_rows": int(del_res.get("deleted_rows", 0)),
        "session_files_removed": removed_files,
        "snapshot": snap,
    }
