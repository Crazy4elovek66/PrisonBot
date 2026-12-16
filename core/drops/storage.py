import logging
from typing import Any, Dict, List, Optional

from core.database import get_session
from core.models import Notification

logger = logging.getLogger("core.drop_parser")


async def compute_notification_counts(session: Any, account_id: int) -> Dict[str, int]:
    """Единый источник правды для счетчиков уведомлений (all, unread, по категориям)."""
    from datetime import datetime, timedelta
    from sqlalchemy import func, select as sa_select
    from core.config import settings

    cutoff = datetime.utcnow() - timedelta(hours=int(getattr(settings, "NOTIFICATIONS_RETENTION_HOURS", 48) or 48))
    counts: Dict[str, int] = {
        "all": 0,
        "unread": 0,
        "bosses": 0,
        "prisons": 0,
        "business": 0,
        "other": 0,
    }
    stmt = (
        sa_select(Notification.category, Notification.is_read, func.count(Notification.id))
        .where(
            Notification.account_id == account_id,
            Notification.created_at >= cutoff,
        )
        .group_by(Notification.category, Notification.is_read)
    )
    for cat, is_read, cnt in (await session.execute(stmt)).all():
        n_cnt = int(cnt or 0)
        counts["all"] += n_cnt
        if not is_read:
            counts["unread"] += n_cnt
        if cat in counts:
            counts[cat] += n_cnt
    return counts


class DropStorageMixin:
    """Сохранение уведомлений в БД и публикация в StateHub."""

    @classmethod
    async def save_notification(
        cls,
        account_id: int,
        parsed_data: Dict[str, Any],
        db_engine: Optional[Any] = None,
    ) -> Optional[Notification]:
        """Сохранение уведомления в БД с валидацией и дедупликацией по event_key и сигнатуре боя."""
        from datetime import datetime, timedelta
        from core.database import validate_notification_payload

        category = str(parsed_data.get("category") or "other")
        title = str(parsed_data.get("title") or "")
        subtitle = parsed_data.get("subtitle")
        rewards = parsed_data.get("rewards") or []
        drops = parsed_data.get("drops") or []
        meta_json = parsed_data.get("meta_json") or {}

        is_valid, reason = validate_notification_payload(
            category=category,
            title=title,
            message=subtitle,
            drops=drops,
            meta=meta_json,
            rewards=rewards,
        )
        if not is_valid:
            log_fn = logger.debug if reason == "empty_drops" else logger.warning
            log_fn(
                "Отклонено некорректное уведомление (category=%s, title=%r, reason=%s)",
                category,
                title,
                reason,
            )
            return None

        event_key = parsed_data.get("event_key")
        async with get_session(db_engine) as session:
            from sqlalchemy import select
            if event_key:
                existing = await session.scalar(
                    select(Notification).where(
                        Notification.account_id == account_id,
                        Notification.event_key == event_key,
                    )
                )
                if existing:
                    logger.debug("Пропуск дубликата уведомления: event_key=%s", event_key)
                    return existing

            # Дополнительная дедупликация побед над боссом в окне 90 секунд по (boss_id, mode, rewards_signature)
            if category == "bosses" and isinstance(meta_json, dict) and meta_json.get("type") == "boss_victory":
                cutoff_dt = datetime.utcnow() - timedelta(seconds=90)
                recent_rows = (
                    await session.execute(
                        select(Notification).where(
                            Notification.account_id == account_id,
                            Notification.category == "bosses",
                            Notification.created_at >= cutoff_dt,
                        ).order_by(Notification.id.desc()).limit(10)
                    )
                ).scalars().all()
                cur_sig = (
                    str(meta_json.get("boss_id") or meta_json.get("boss_name") or ""),
                    str(meta_json.get("mode") or ""),
                    tuple(sorted((str(r.get("currency")), int(r.get("amount") or 0)) for r in rewards if isinstance(r, dict))),
                )
                for prev in recent_rows:
                    pm = prev.meta_json if isinstance(prev.meta_json, dict) else {}
                    prev_sig = (
                        str(pm.get("boss_id") or pm.get("boss_name") or ""),
                        str(pm.get("mode") or ""),
                        tuple(sorted((str(r.get("currency")), int(r.get("amount") or 0)) for r in (prev.rewards or []) if isinstance(r, dict))),
                    )
                    if prev_sig == cur_sig:
                        logger.debug("Пропуск дубликата победы над боссом в окне 90с: sig=%s", cur_sig)
                        return prev

            notif = Notification(
                account_id=account_id,
                category=category,
                title=title,
                subtitle=subtitle,
                rewards=rewards,
                drops=drops,
                meta_json=meta_json,
                event_key=event_key,
                is_read=False,
            )
            session.add(notif)
            await session.commit()
            await session.refresh(notif)

            unread_cnt = None
            counts_map = None
            try:
                counts_map = await compute_notification_counts(session, account_id)
                unread_cnt = counts_map.get("unread", 0)
            except Exception:
                unread_cnt = None
                counts_map = None

        try:
            from core.state_hub import state_hub
            notif_payload = {
                "id": notif.id,
                "category": notif.category,
                "title": notif.title,
                "subtitle": notif.subtitle,
                "rewards": notif.rewards or [],
                "drops": notif.drops or [],
                "meta_json": notif.meta_json or {},
                "event_key": notif.event_key,
                "is_read": bool(notif.is_read),
                "created_at": notif.created_at.isoformat() if notif.created_at else None,
            }
            state_hub.push_notification(
                account_id,
                notif_payload,
                unread_count=unread_cnt,
                counts=counts_map,
            )
            state_hub.invalidate_slice(account_id, "state")
        except Exception as hub_err:
            logger.debug("StateHub push_notification skipped: %s", hub_err)

        import time
        now_ts = time.monotonic()
        if db_engine is not None and (now_ts - cls._last_prune_ts) >= 900.0:
            cls._last_prune_ts = now_ts
            try:
                from core.config import settings
                from core.database import cleanup_old_notifications
                await cleanup_old_notifications(
                    db_engine,
                    retention_hours=int(getattr(settings, "NOTIFICATIONS_RETENTION_HOURS", 48) or 48),
                )
            except Exception as pe:
                logger.debug("Ошибка фоновой очистки старых уведомлений: %s", pe)

        return notif

