import asyncio
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update

from client.api.raids import RaidsAPI
from core.database import get_engine, get_or_create_config, get_session, save_player_snapshot
from core.drop_parser import CURRENCY_LABELS, DropParser
from core.models import (
    Account,
    ActionLog,
    BossFriendDamageLog,
    BossPreset,
    BotConfig,
    CachedRaidPost,
    FriendStats,
    FriendsCountSnapshot,
    Notification,
    PlayerSnapshot,
    SentFriendRequest,
    TrackedCandidate,
)
from telegram.raid_channel_scanner import RaidChannelScanner
from web.auth import (
    get_client_ip,
    is_admin_request,
    issue_live_ticket,
    require_admin,
    verify_admin,
    verify_live_stream_auth,
)
from web.deps import (
    ALLOWED_ROUTINE_TARGETS,
    ALLOWED_WEAPONS,
    _finalize_resource_deltas,
    _flight_cache,
    _get_game_http_client,
    _get_hub,
    _hub_source_tag,
    _last_live_biz_data,
    _last_live_player_data,
    _log_action,
    _ping_probe_lock,
    _schedule_hub_refresh,
    _update_game_resources_hub,
    get_runtime,
    global_state_hub,
    invalidate_subcaches,
)

logger = logging.getLogger(__name__)
router = APIRouter()

@router.get("/notifications")
async def get_notifications(
    category: str = Query("all"),
    limit: int = Query(50, ge=1, le=200),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Получение списка уведомлений с фильтрацией по категории и счетчиками."""
    engine = get_runtime(account_id).db_engine

    async with get_session(engine) as session:
        from core.config import settings
        from datetime import timedelta as _td
        cutoff = datetime.utcnow() - _td(hours=int(getattr(settings, "NOTIFICATIONS_RETENTION_HOURS", 48) or 48))
        base_filter = (
            Notification.account_id == account_id,
            Notification.created_at >= cutoff,
        )
        stmt = select(Notification).where(*base_filter)
        if category == "unread":
            stmt = stmt.where(Notification.is_read.is_(False))
        elif category in ("bosses", "prisons", "business", "other"):
            stmt = stmt.where(Notification.category == category)

        stmt = stmt.order_by(Notification.id.desc()).limit(limit)
        items = (await session.execute(stmt)).scalars().all()

        # Единый подсчет счетчиков
        from core.drops.storage import compute_notification_counts
        counts = await compute_notification_counts(session, account_id)

    from core.config import MSK_TZ
    from datetime import timezone as _tz

    def _to_msk_iso(dt_val):
        if not dt_val:
            return None
        if dt_val.tzinfo is None:
            dt_val = dt_val.replace(tzinfo=_tz.utc)
        return dt_val.astimezone(MSK_TZ).isoformat()

    from core.drop_parser import DropParser
    live_inv = _last_live_player_data.get(account_id) or {}
    owned_cl = {int(x) for x in (live_inv.get("ownedClothing") or []) if str(x).isdigit()} or None
    owned_tt = {int(x) for x in (live_inv.get("ownedTattoos") or []) if str(x).isdigit()} or None
    owned_cm = {int(x) for x in (live_inv.get("ownedCameras") or []) if str(x).isdigit()} or None

    from client.api.boss import _load_bosses_catalog, FALLBACK_BOSSES
    boss_name_by_id = {
        str(b.get("id")): str(b.get("name") or b.get("title") or "")
        for b in (_load_bosses_catalog() or FALLBACK_BOSSES)
        if isinstance(b, dict) and b.get("id") is not None
    }

    def _normalize_notif_meta(raw_meta: Any) -> Dict[str, Any]:
        meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
        if isinstance(meta.get("cosmetic_drops"), list):
            reclassified = DropParser.reclassify_drop_items(meta["cosmetic_drops"])
            meta["cosmetic_drops"] = [
                d for d in reclassified
                if isinstance(d, dict) and d.get("previewable") is not False
                and str(d.get("kind") or "").lower() not in ("stashed_gear", "stash")
            ]
        dur_sec = meta.get("duration_sec")
        dur_fmt = str(meta.get("duration_formatted") or "").strip()
        if dur_fmt == "00:00:00" or (dur_sec is not None and int(dur_sec or 0) <= 0):
            meta["duration_sec"] = None
            meta["duration_formatted"] = None
        return meta

    def _normalize_notif_title(raw_title: Any, meta: Dict[str, Any]) -> str:
        t = str(raw_title or "").strip()
        if meta.get("boss_id") is not None:
            real_name = boss_name_by_id.get(str(meta.get("boss_id")))
            if real_name:
                if t == "Победа над боссом: Босс":
                    return f"Победа над боссом: {real_name}"
                if t.startswith("Победа над боссом: Босс ("):
                    return t.replace("Победа над боссом: Босс (", f"Победа над боссом: {real_name} (", 1)
        return t

    result = []
    for n in items:
        norm_meta = _normalize_notif_meta(getattr(n, "meta_json", None))
        norm_title = _normalize_notif_title(n.title, norm_meta)
        norm_rewards = n.rewards or []
        enriched_drops = DropParser.enrich_drops(
            n.drops or [],
            owned_clothing=owned_cl,
            owned_tattoos=owned_tt,
            owned_cameras=owned_cm,
        )
        norm_drops = DropParser.enrich_drops_with_set_progress(
            enriched_drops,
            owned_tattoo_ids=owned_tt,
            owned_clothing_ids=owned_cl,
            preserve_existing_progress=True,
        )
        if not norm_meta.get("completed_sets"):
            cs_list = []
            seen_cs = set()
            for dr in norm_drops:
                if isinstance(dr, dict) and dr.get("set_completed") is True:
                    dk = (str(dr.get("kind") or ""), str(dr.get("set_id") or dr.get("set_name") or "").lower())
                    if dk not in seen_cs:
                        seen_cs.add(dk)
                        cs_list.append({
                            "set_id": dr.get("set_id") or dr.get("setId") or dr.get("set_name"),
                            "set_name": dr.get("set_name") or dr.get("setName") or "Комплект",
                            "owned_count": dr.get("owned_count"),
                            "total_parts": dr.get("total_parts"),
                            "bonus_text": dr.get("set_bonus_text") or "",
                            "kind": str(dr.get("kind") or "tattoo"),
                        })
            if cs_list:
                norm_meta["completed_sets"] = cs_list
        norm_sub = str(n.subtitle or "").replace("Бой продлился: 00:00:00", "").strip() or None
        # Фильтруем полностью пустые старые записи без наград и осмысленного текста
        if not norm_rewards and not norm_drops and (not norm_title or norm_title in ("Уведомление", "Босс", "Событие")) and not norm_sub:
            continue
        result.append({
            "id": n.id,
            "category": n.category,
            "title": norm_title,
            "subtitle": norm_sub,
            "rewards": norm_rewards,
            "drops": norm_drops,
            "meta_json": norm_meta,
            "is_read": n.is_read,
            "created_at": _to_msk_iso(n.created_at),
        })

    from core.state_hub import state_hub
    notif_rev = int(state_hub.get_domain_revisions(account_id).get("notifications", 0))
    return {
        "success": True,
        "category": category,
        "counts": counts,
        "unread_count": int(counts.get("unread", 0)),
        "revision": notif_rev,
        "notifications": result,
    }


@router.post("/notifications/read-all")
async def mark_all_notifications_read(account_id: int = 1) -> Dict[str, Any]:
    """Пометка всех уведомлений как прочитанных с мгновенной синхронизацией StateHub."""
    engine = get_runtime(account_id).db_engine
    from core.drops.storage import compute_notification_counts
    from core.state_hub import state_hub

    async with get_session(engine) as session:
        stmt = (
            update(Notification)
            .where(Notification.account_id == account_id, Notification.is_read.is_(False))
            .values(is_read=True)
        )
        await session.execute(stmt)
        await session.commit()
        counts = await compute_notification_counts(session, account_id)

    rev = state_hub.push_notification_sync(account_id, counts, reason="notifications_read_all")
    return {
        "success": True,
        "counts": counts,
        "unread_count": int(counts.get("unread", 0)),
        "revision": rev,
    }


@router.post("/notifications/{notif_id}/read")
async def mark_notification_read(notif_id: int, account_id: int = 1) -> Dict[str, Any]:
    """Пометка одного уведомления прочитанным с синхронизацией счетчиков."""
    engine = get_runtime(account_id).db_engine
    from core.drops.storage import compute_notification_counts
    from core.state_hub import state_hub

    async with get_session(engine) as session:
        stmt = (
            update(Notification)
            .where(
                Notification.account_id == account_id,
                Notification.id == int(notif_id),
                Notification.is_read.is_(False),
            )
            .values(is_read=True)
        )
        await session.execute(stmt)
        await session.commit()
        counts = await compute_notification_counts(session, account_id)

    rev = state_hub.push_notification_sync(account_id, counts, reason="notification_read")
    return {
        "success": True,
        "counts": counts,
        "unread_count": int(counts.get("unread", 0)),
        "revision": rev,
    }


@router.delete("/notifications")
async def delete_notifications(
    read_only: bool = Query(True),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Удаление прочитанных (или всех) уведомлений."""
    engine = get_runtime(account_id).db_engine

    async with get_session(engine) as session:
        stmt = delete(Notification).where(Notification.account_id == account_id)
        if read_only:
            stmt = stmt.where(Notification.is_read.is_(True))
        await session.execute(stmt)
        await session.commit()

    return {"success": True}

