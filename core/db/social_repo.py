from datetime import datetime, timedelta
import logging
import math
import random
import time
from typing import Any, Dict, List, Optional, Set
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_engine, get_session
from core.models import (
    Account,
    FriendOutreachHistory,
    FriendStats,
    IncomingFriendRequest,
    SentFriendRequest,
    TrackedCandidate,
)

logger = logging.getLogger(__name__)

DAILY_OUTREACH_LIMIT = 100
DEFAULT_OUTREACH_SOURCES = ["weekly_top", "achievements", "tg_raids", "brigades"]

OUTREACH_SOURCE_LABELS = {
    "weekly_top": "Топ недели",
    "achievements": "Топ ачивок",
    "tg_raids": "TG-каналы",
    "brigades": "Бригады",
}

_OUTREACH_SOURCE_ALIAS_MAP = {
    "weekly_top": "weekly_top",
    "weekly": "weekly_top",
    "top_weekly": "weekly_top",
    "radar": "weekly_top",
    "achievements": "achievements",
    "ach": "achievements",
    "top_achievements": "achievements",
    "boss_top": "achievements",
    "tg_raids": "tg_raids",
    "tg": "tg_raids",
    "tg_channel": "tg_raids",
    "tg_channels": "tg_raids",
    "telegram": "tg_raids",
    "telegram_raid": "tg_raids",
    "raid_channel": "tg_raids",
    "channel": "tg_raids",
    "brigades": "brigades",
    "brigade": "brigades",
    "guild": "brigades",
    "guilds": "brigades",
    "guild_scan": "brigades",
    "clan": "brigades",
}


def normalize_outreach_source(raw_source: Any) -> str:
    """Приводит ключ источника кандидатов к единому каноническому виду."""
    raw = str(raw_source or "weekly_top").strip().lower()
    return _OUTREACH_SOURCE_ALIAS_MAP.get(raw, raw or "weekly_top")


def normalize_outreach_criteria(raw: Any = None, cfg: Any = None) -> dict:
    """
    Нормализует и валидирует JSON-критерии авто-рассылки заявок в друзья,
    совмещая `BotConfig.outreach_criteria` и legacy-поля `BotConfig`.
    """
    base = {
        "enabled": bool(getattr(cfg, "auto_friend_outreach", False)) if cfg is not None else False,
        "daily_limit": int(getattr(cfg, "friend_outreach_daily_limit", DAILY_OUTREACH_LIMIT) or DAILY_OUTREACH_LIMIT) if cfg is not None else DAILY_OUTREACH_LIMIT,
        "min_damage": int(getattr(cfg, "friend_outreach_min_damage", 0) or 0) if cfg is not None else 0,
        "max_damage": int(getattr(cfg, "friend_outreach_max_damage", 0) or 0) if cfg is not None else 0,
        "min_authority": 0,
        "max_authority": 0,
        "sources": list(DEFAULT_OUTREACH_SOURCES),
        "sort_by": "fresh",
        "batch_size": 5,
        "delay_between_requests_sec": 3.0,
        "cycle_interval_sec": 300,
        "exclude_keywords": "",
        "obshak_filter": "any",
    }
    if isinstance(raw, dict):
        for k in base:
            if k in raw and raw[k] is not None:
                base[k] = raw[k]
    if cfg is not None and "auto_friend_outreach" in getattr(cfg, "__dict__", {}):
        # Синхронизируем enabled с legacy-флагом, если raw не переопределял его явно
        if not isinstance(raw, dict) or "enabled" not in raw:
            base["enabled"] = bool(getattr(cfg, "auto_friend_outreach", False))

    base["enabled"] = bool(base["enabled"])
    base["daily_limit"] = max(1, min(DAILY_OUTREACH_LIMIT, int(base["daily_limit"] or DAILY_OUTREACH_LIMIT)))
    base["min_damage"] = max(0, int(base["min_damage"] or 0))
    base["max_damage"] = max(0, int(base["max_damage"] or 0))
    if base["max_damage"] > 0 and base["min_damage"] > base["max_damage"]:
        base["min_damage"], base["max_damage"] = base["max_damage"], base["min_damage"]

    base["min_authority"] = max(0, int(base["min_authority"] or 0))
    base["max_authority"] = max(0, int(base["max_authority"] or 0))
    if base["max_authority"] > 0 and base["min_authority"] > base["max_authority"]:
        base["min_authority"], base["max_authority"] = base["max_authority"], base["min_authority"]

    raw_sources = base.get("sources")
    if isinstance(raw_sources, list):
        seen_s = []
        for s in raw_sources:
            ns = normalize_outreach_source(s)
            if ns and ns not in seen_s:
                seen_s.append(ns)
        base["sources"] = seen_s if raw_sources == [] else (seen_s if seen_s else list(DEFAULT_OUTREACH_SOURCES))
    else:
        base["sources"] = list(DEFAULT_OUTREACH_SOURCES)

    sort_by = str(base.get("sort_by") or "fresh").lower().strip()
    base["sort_by"] = sort_by if sort_by in ("fresh", "damage", "authority") else "fresh"
    base["batch_size"] = max(1, min(20, int(base["batch_size"] or 5)))
    base["delay_between_requests_sec"] = max(1.0, min(30.0, float(base["delay_between_requests_sec"] or 3.0)))
    base["cycle_interval_sec"] = max(60, min(3600, int(base["cycle_interval_sec"] or 300)))
    base["exclude_keywords"] = str(base.get("exclude_keywords") or "").strip()
    obf = str(base.get("obshak_filter") or "any").strip().lower()
    base["obshak_filter"] = obf if obf in ("any", "has_any", "has_obshak", "pacan", "blat", "vor", "avtoritet", "none", "no_obshak") else "any"
    return base


async def count_outreach_sent_last_24h(
    account_id: int = 1,
    now_ts: Optional[float] = None,
    engine: Optional[AsyncEngine] = None,
) -> int:
    """Считает количество успешно отправленных заявок (`status == 'sent'`) за скользящие 24 часа."""
    cur_ts = float(now_ts if now_ts is not None else time.time())
    cutoff_ts = cur_ts - 86400.0
    async with get_session(engine) as session:
        res_hist = await session.execute(
            select(FriendOutreachHistory.target_id).where(
                FriendOutreachHistory.account_id == account_id,
                FriendOutreachHistory.status.in_(["sent", "accepted"]),
                FriendOutreachHistory.sent_at >= cutoff_ts,
            )
        )
        hist_ids = {int(r) for r in res_hist.scalars().all() if r is not None}

        cutoff_dt = datetime.utcfromtimestamp(cutoff_ts)
        res_legacy = await session.execute(
            select(SentFriendRequest.target_user_id).where(
                SentFriendRequest.account_id == account_id,
                SentFriendRequest.status.in_(["sent", "accepted"]),
                SentFriendRequest.created_at >= cutoff_dt,
            )
        )
        legacy_ids = {int(r) for r in res_legacy.scalars().all() if r is not None}
    return len(hist_ids | legacy_ids)


async def get_outreach_excluded_ids(
    account_id: int = 1,
    engine: Optional[AsyncEngine] = None,
) -> set[int]:
    """Возвращает множество target_id, которым уже отправлялась заявка или они недоступны."""
    excluded: set[int] = set()
    async with get_session(engine) as session:
        res_h = await session.execute(
            select(FriendOutreachHistory.target_id, FriendOutreachHistory.status, FriendOutreachHistory.sent_at).where(
                FriendOutreachHistory.account_id == account_id,
                FriendOutreachHistory.status.in_([
                    "sent", "already_friend", "already_pending",
                    "privacy_blocked", "accepted", "removed_friend",
                    "skipped_max_friends",
                ]),
            )
        )
        now_ts = time.time()
        max_friends_cooldown_sec = 14 * 86400.0
        for uid, st, s_at in res_h.all():
            if uid is None:
                continue
            if str(st or "") == "skipped_max_friends" and s_at is not None:
                if (now_ts - float(s_at)) > max_friends_cooldown_sec:
                    continue
            excluded.add(int(uid))

        # Глобальный 14-дневный кулдаун для игроков с лимитом 5000 друзей (для всех аккаунтов)
        res_max_f = await session.execute(
            select(FriendOutreachHistory.target_id, FriendOutreachHistory.sent_at).where(
                FriendOutreachHistory.status == "skipped_max_friends",
                FriendOutreachHistory.sent_at.is_not(None),
                FriendOutreachHistory.sent_at >= (now_ts - max_friends_cooldown_sec),
            )
        )
        for uid, _ in res_max_f.all():
            if uid is not None:
                excluded.add(int(uid))

        res_l = await session.execute(
            select(SentFriendRequest.target_user_id).where(
                SentFriendRequest.account_id == account_id,
            )
        )
        for uid in res_l.scalars().all():
            if uid is not None:
                excluded.add(int(uid))
    return excluded


async def record_outreach_history(
    account_id: int,
    target_id: int,
    nickname: str = "",
    source: str = "radar",
    damage: int = 0,
    authority: int = 0,
    status: str = "sent",
    error_message: Optional[str] = None,
    sent_at: Optional[float] = None,
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Сохраняет или обновляет запись в `friend_outreach_history` (upsert по account_id + target_id)."""
    ts = float(sent_at if sent_at is not None else time.time())
    async with get_session(engine) as session:
        stmt = select(FriendOutreachHistory).where(
            FriendOutreachHistory.account_id == account_id,
            FriendOutreachHistory.target_id == int(target_id),
        )
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing:
            existing.nickname = nickname or existing.nickname
            existing.source = source or existing.source
            existing.damage = max(int(existing.damage or 0), int(damage or 0))
            existing.authority = max(int(existing.authority or 0), int(authority or 0))
            existing.status = status
            existing.error_message = error_message[:255] if error_message else None
            existing.sent_at = ts
        else:
            session.add(
                FriendOutreachHistory(
                    account_id=account_id,
                    target_id=int(target_id),
                    nickname=nickname or f"Игрок #{target_id}",
                    source=source or "radar",
                    damage=int(damage or 0),
                    authority=int(authority or 0),
                    status=status,
                    error_message=error_message[:255] if error_message else None,
                    sent_at=ts,
                )
            )
        await session.commit()


async def record_incoming_friend_request(
    account_id: int,
    user_id: int,
    nickname: str = "",
    status: str = "pending",
    damage: int = 0,
    received_at: Optional[float] = None,
    resolved_at: Optional[float] = None,
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Фиксирует входящую заявку в друзья (`pending` | `accepted` | `declined`) в SQLite."""
    now_ts = float(received_at if received_at is not None else time.time())
    res_ts = float(resolved_at) if resolved_at is not None else (now_ts if status in ("accepted", "declined") else None)
    async with get_session(engine) as session:
        row = (
            await session.execute(
                select(IncomingFriendRequest).where(
                    IncomingFriendRequest.account_id == account_id,
                    IncomingFriendRequest.user_id == int(user_id),
                )
            )
        ).scalar_one_or_none()
        if row:
            if nickname:
                row.nickname = nickname
            if int(damage or 0) > int(row.damage or 0):
                row.damage = int(damage)
            row.status = status
            if res_ts is not None:
                row.resolved_at = res_ts
        else:
            session.add(
                IncomingFriendRequest(
                    account_id=account_id,
                    user_id=int(user_id),
                    nickname=nickname or f"Игрок #{user_id}",
                    status=status,
                    received_at=now_ts,
                    resolved_at=res_ts,
                    damage=int(damage or 0),
                )
            )
        await session.commit()


async def mark_friends_removed_in_outreach(
    account_id: int,
    user_ids: list[int],
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Помечает удалённых корешей как `removed_friend`, чтобы исключить повторный спам."""
    clean_ids = [int(uid) for uid in (user_ids or []) if uid]
    if not clean_ids:
        return
    now_ts = time.time()
    async with get_session(engine) as session:
        rows = (
            await session.execute(
                select(FriendOutreachHistory).where(
                    FriendOutreachHistory.account_id == account_id,
                    FriendOutreachHistory.target_id.in_(clean_ids),
                )
            )
        ).scalars().all()
        found = set()
        for r in rows:
            found.add(int(r.target_id))
            r.status = "removed_friend"
            r.error_message = "Удалён при чистке корешей"
        for uid in clean_ids:
            if uid not in found:
                session.add(
                    FriendOutreachHistory(
                        account_id=account_id,
                        target_id=uid,
                        nickname=f"Игрок #{uid}",
                        source="cleanup",
                        status="removed_friend",
                        error_message="Удалён при чистке корешей",
                        sent_at=now_ts,
                    )
                )
        await session.commit()


async def reconcile_friend_requests_with_friends(
    account_id: int,
    friend_ids: set[int],
    damage_by_friend: Optional[dict[int, int]] = None,
    now_ts: Optional[float] = None,
    engine: Optional[AsyncEngine] = None,
) -> dict:
    """
    Сверяет исходящие (`friend_outreach_history` + `sent_friend_requests`) и входящие (`incoming_friend_requests`)
    заявки с реальным списком корешей игры: переводит принятые заявки в `accepted` и помечает протухшие (>72ч) `ignored`.
    """
    cur_ts = float(now_ts if now_ts is not None else time.time())
    cur_dt = datetime.utcfromtimestamp(cur_ts)
    dmg_map = damage_by_friend or {}
    f_set = {int(uid) for uid in (friend_ids or set())}
    accepted_out = 0
    ignored_out = 0

    async with get_session(engine) as session:
        hist_rows = (
            await session.execute(
                select(FriendOutreachHistory).where(FriendOutreachHistory.account_id == account_id)
            )
        ).scalars().all()
        for h in hist_rows:
            uid = int(h.target_id)
            if uid in f_set and h.status in ("sent", "already_pending", "ignored"):
                h.status = "accepted"
                h.accepted_at = h.accepted_at or cur_ts
                accepted_out += 1
            elif uid not in f_set and h.status in ("sent", "already_pending") and (cur_ts - float(h.sent_at or 0)) > 72 * 3600:
                h.status = "ignored"
                ignored_out += 1
            if uid in dmg_map and int(dmg_map[uid] or 0) > int(h.damage or 0):
                h.damage = int(dmg_map[uid])

        sent_rows = (
            await session.execute(
                select(SentFriendRequest).where(SentFriendRequest.account_id == account_id)
            )
        ).scalars().all()
        for req in sent_rows:
            uid = int(req.target_user_id)
            if uid in f_set and req.status in ("sent", "ignored"):
                req.status = "accepted"
                req.resolved_at = req.resolved_at or cur_dt
                accepted_out += 1
            elif uid not in f_set and req.status == "sent" and req.created_at and (cur_dt - req.created_at).total_seconds() > 72 * 3600:
                req.status = "ignored"
                req.resolved_at = req.resolved_at or cur_dt
                ignored_out += 1

        inc_rows = (
            await session.execute(
                select(IncomingFriendRequest).where(IncomingFriendRequest.account_id == account_id)
            )
        ).scalars().all()
        for inc in inc_rows:
            uid = int(inc.user_id)
            if uid in f_set and inc.status == "pending":
                inc.status = "accepted"
                inc.resolved_at = inc.resolved_at or cur_ts
            if uid in dmg_map and int(dmg_map[uid] or 0) > int(inc.damage or 0):
                inc.damage = int(dmg_map[uid])

        await session.commit()

    return {"accepted": accepted_out, "ignored": ignored_out}


async def get_friends_source_analytics(
    account_id: int = 1,
    engine: Optional[AsyncEngine] = None,
) -> list[dict]:
    """
    Возвращает сквозную аналитику конверсии по всем источникам исходящих заявок
    (`friend_outreach_history` + `sent_friend_requests` с дедупликацией) + отдельную строку `incoming` («Входящие заявки»).
    """
    async with get_session(engine) as session:
        hist_rows = (
            await session.execute(select(FriendOutreachHistory).where(FriendOutreachHistory.account_id == account_id))
        ).scalars().all()
        sent_rows = (
            await session.execute(select(SentFriendRequest).where(SentFriendRequest.account_id == account_id))
        ).scalars().all()
        inc_rows = (
            await session.execute(select(IncomingFriendRequest).where(IncomingFriendRequest.account_id == account_id))
        ).scalars().all()

        target_ids = (
            {int(h.target_id) for h in hist_rows if h.target_id is not None}
            | {int(s.target_user_id) for s in sent_rows if s.target_user_id is not None}
            | {int(inc.user_id) for inc in inc_rows if inc.user_id is not None}
        )
        if target_ids:
            cand_dmg_map = {
                int(uid): int(dmg or 0)
                for uid, dmg in (
                    await session.execute(
                        select(TrackedCandidate.user_id, TrackedCandidate.total_damage).where(
                            TrackedCandidate.user_id.in_(list(target_ids))
                        )
                    )
                ).all()
                if uid is not None
            }
        else:
            cand_dmg_map = {}
        friend_rows = (
            await session.execute(
                select(FriendStats.user_id, FriendStats.total_damage_to_my_bosses, FriendStats.boss_hits_count, FriendStats.is_current_friend).where(
                    FriendStats.account_id == account_id
                )
            )
        ).all()

    friend_avg_dmg: dict[int, int] = {}
    friend_total_dmg: dict[int, int] = {}
    current_friend_ids: set[int] = set()
    for uid, tot_dmg, hits, is_cur in friend_rows:
        if uid is None:
            continue
        u = int(uid)
        if is_cur:
            current_friend_ids.add(u)
        h_cnt = int(hits or 0)
        t_dmg = int(tot_dmg or 0)
        friend_total_dmg[u] = t_dmg
        friend_avg_dmg[u] = round(t_dmg / h_cnt) if h_cnt > 0 else t_dmg

    status_rank = {"accepted": 4, "sent": 3, "already_pending": 2, "ignored": 1, "removed_friend": 1}

    def _norm_analytics_source(raw: str) -> str:
        s = str(raw or "").strip().lower()
        if s in ("manual", "import", "raid"):
            return "manual"
        if s in ("radar", "radar_batch"):
            return "weekly_top"
        if s == "auto_outreach":
            return "weekly_top"
        return normalize_outreach_source(s)

    dedup: dict[int, dict] = {}
    for s in sent_rows:
        if s.target_user_id is None:
            continue
        uid = int(s.target_user_id)
        st = "accepted" if (s.status == "accepted" or uid in current_friend_ids) else str(s.status or "sent")
        if st == "failed":
            continue
        dedup[uid] = {
            "source": _norm_analytics_source(s.source),
            "status": st,
            "damage": friend_avg_dmg.get(uid) or cand_dmg_map.get(uid) or 0,
        }

    for h in hist_rows:
        if h.target_id is None:
            continue
        uid = int(h.target_id)
        if h.status in ("error", "privacy_blocked", "already_friend"):
            continue
        st = "accepted" if (h.status == "accepted" or uid in current_friend_ids) else str(h.status or "sent")
        src = _norm_analytics_source(h.source)
        prev = dedup.get(uid)
        if not prev or status_rank.get(st, 0) >= status_rank.get(prev["status"], 0):
            dedup[uid] = {
                "source": src,
                "status": st,
                "damage": friend_avg_dmg.get(uid) or int(h.damage or 0) or cand_dmg_map.get(uid) or 0,
            }

    buckets: dict[str, dict] = {}
    for uid, rec in dedup.items():
        src = rec["source"]
        b = buckets.setdefault(src, {"source": src, "sent": 0, "accepted": 0, "ignored": 0, "pending": 0, "accepted_damages": []})
        b["sent"] += 1
        st = rec["status"]
        if st == "accepted":
            b["accepted"] += 1
            if rec["damage"] > 0:
                b["accepted_damages"].append(rec["damage"])
        elif st in ("ignored", "removed_friend"):
            b["ignored"] += 1
        else:
            b["pending"] += 1

    out_list = []
    for src, b in buckets.items():
        sent_cnt = b["sent"]
        acc_cnt = b["accepted"]
        conv = round((acc_cnt / sent_cnt) * 100.0, 1) if sent_cnt > 0 else 0.0
        avg_d = int(sum(b["accepted_damages"]) / len(b["accepted_damages"])) if b["accepted_damages"] else 0
        out_list.append({
            "source": src,
            "source_label": OUTREACH_SOURCE_LABELS.get(src, "Ручная отправка" if src == "manual" else src),
            "sent": sent_cnt,
            "accepted": acc_cnt,
            "ignored": b["ignored"],
            "pending": b["pending"],
            "conversionRate": conv,
            "avgDamage": avg_d,
        })

    out_list.sort(key=lambda x: (x["conversionRate"], x["accepted"], x["sent"]), reverse=True)

    # Агрегированная строка исходящих заявок из Новостей и рейдов
    outreach_sent = 0
    outreach_accepted = 0
    outreach_ignored = 0
    outreach_pending = 0
    outreach_total_dmg = 0
    outreach_active_hitters = 0
    outreach_dmgs_for_avg = []
    for uid, rec in dedup.items():
        if rec["source"] == "manual":
            continue
        outreach_sent += 1
        st = rec["status"]
        if st == "accepted":
            outreach_accepted += 1
            t_d = int(friend_total_dmg.get(uid, 0))
            if t_d > 0:
                outreach_total_dmg += t_d
                outreach_active_hitters += 1
            if rec["damage"] > 0:
                outreach_dmgs_for_avg.append(rec["damage"])
        elif st in ("ignored", "removed_friend"):
            outreach_ignored += 1
        else:
            outreach_pending += 1

    outreach_accept_pct = round((outreach_accepted / outreach_sent) * 100.0, 1) if outreach_sent > 0 else 0.0
    outreach_combat_pct = round((outreach_active_hitters / outreach_accepted) * 100.0, 1) if outreach_accepted > 0 else 0.0
    outreach_avg_dmg = int(outreach_total_dmg / outreach_accepted) if outreach_accepted > 0 and outreach_total_dmg > 0 else (
        int(sum(outreach_dmgs_for_avg) / len(outreach_dmgs_for_avg)) if outreach_dmgs_for_avg else 0
    )
    out_list.append({
        "key": "outreach_news_raids",
        "source": "outreach_news_raids",
        "label": "Исходящие заявки (Новости и рейды)",
        "source_label": "Исходящие заявки (Новости и рейды)",
        "sent": outreach_sent,
        "sent_count": outreach_sent,
        "accepted": outreach_accepted,
        "accepted_count": outreach_accepted,
        "ignored": outreach_ignored,
        "pending": outreach_pending,
        "conversionRate": outreach_accept_pct,
        "accept_conversion_pct": outreach_accept_pct,
        "totalDamage": outreach_total_dmg,
        "total_damage": outreach_total_dmg,
        "avgDamage": outreach_avg_dmg,
        "avg_damage": outreach_avg_dmg,
        "activeFriends": outreach_active_hitters,
        "active_friends": outreach_active_hitters,
        "combat_conversion_pct": outreach_combat_pct,
    })

    # Строка входящих заявок
    inc_received = len(inc_rows)
    inc_accepted = 0
    inc_declined = 0
    inc_pending = 0
    inc_dmgs = []
    for inc in inc_rows:
        uid = int(inc.user_id)
        if inc.status == "accepted" or uid in current_friend_ids:
            inc_accepted += 1
            d = friend_avg_dmg.get(uid) or int(inc.damage or 0)
            if d > 0:
                inc_dmgs.append(d)
        elif inc.status == "declined":
            inc_declined += 1
        else:
            inc_pending += 1

    inc_conv = round((inc_accepted / inc_received) * 100.0, 1) if inc_received > 0 else 0.0
    inc_avg = int(sum(inc_dmgs) / len(inc_dmgs)) if inc_dmgs else 0
    out_list.append({
        "source": "incoming",
        "source_label": "Входящие заявки",
        "sent": inc_received,
        "received": inc_received,
        "accepted": inc_accepted,
        "declined": inc_declined,
        "pending": inc_pending,
        "ignored": inc_declined,
        "conversionRate": inc_conv,
        "avgDamage": inc_avg,
    })

    return out_list


def _safe_int(val: Any, default: int = 0) -> int:
    """Безопасно преобразует число или строку в int; для None, bool, dict, list и мусора возвращает default."""
    if val is None or isinstance(val, (bool, dict, list, tuple, set)):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return default
        return int(val)
    try:
        s = str(val).strip().replace("\xa0", "").replace(" ", "")
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            f = float(s.replace(",", "."))
            if math.isnan(f) or math.isinf(f):
                return default
            return int(f)
    except (TypeError, ValueError, OverflowError):
        return default


_INT32_MAX = 2_147_483_647


def _clamp_int32(val: int) -> int:
    return min(_INT32_MAX, max(0, val))


def _extract_camp_activity(raw: Any) -> int:
    """
    Извлекает числовую активность в лагере (campActivity).
    По контракту bundle.js (wY/SY) сервер возвращает объект {"total", "attacks", "damage", "fortify"}
    либо числовое значение. Никогда не выбрасывает TypeError/ValueError.
    """
    if isinstance(raw, dict):
        if "campActivity" in raw or "camp_activity" in raw:
            val = raw.get("campActivity") if raw.get("campActivity") is not None else raw.get("camp_activity")
        elif any(k in raw for k in ("userId", "user_id", "playerId", "id", "nickname", "name")):
            return 0
        else:
            val = raw
    else:
        val = raw

    if isinstance(val, dict):
        for key in ("total", "points", "score", "value", "count", "activity"):
            if val.get(key) is not None:
                return _clamp_int32(_safe_int(val.get(key), 0))
        total_sum = 0
        for sub_v in val.values():
            if not isinstance(sub_v, (bool, dict, list, tuple, set)):
                total_sum += max(0, _safe_int(sub_v, 0))
        return _clamp_int32(total_sum)
    return _clamp_int32(_safe_int(val, 0))


async def upsert_tracked_candidate(
    account_id: int,
    user_id: int,
    *,
    nickname: Optional[str] = None,
    source: Optional[str] = None,
    authority: Optional[int] = None,
    level: Optional[int] = None,
    total_damage: Optional[int] = None,
    poison_damage: Optional[int] = None,
    brigade_name: Optional[str] = None,
    has_obshak: Optional[bool] = None,
    obshak_type: Optional[str] = None,
    obshak_checked_at: Optional[float] = None,
    is_active_recently: Optional[bool] = None,
    engine: Optional[Any] = None,
) -> None:
    """
    Атомарный глобальный upsert кандидата в `tracked_candidates` (уникальность по user_id).
    НИКОГДА не затирает уже известное значение `obshak_type != "unknown"` значением `"unknown"`.
    """
    from sqlalchemy import case

    eng = engine or get_engine()
    now_dt = datetime.utcnow()
    uid = _safe_int(user_id)
    if uid <= 0:
        return
    norm_src = normalize_outreach_source(source) if source else None
    new_ob_type = str(obshak_type or "unknown").strip().lower() if obshak_type is not None else "unknown"
    eff_nick = (str(nickname or "").strip() or f"Игрок {uid}")[:100]
    eff_auth = max(0, _safe_int(authority, 0))
    eff_lvl = max(0, _safe_int(level, 0))
    eff_tot_dmg = max(0, _safe_int(total_damage, 0))
    eff_poi_dmg = max(0, _safe_int(poison_damage, 0))
    eff_has_ob = bool(has_obshak) if new_ob_type != "unknown" else False
    try:
        eff_chk_at = float(obshak_checked_at if obshak_checked_at is not None else now_dt.timestamp()) if new_ob_type != "unknown" else None
    except (TypeError, ValueError):
        eff_chk_at = float(now_dt.timestamp()) if new_ob_type != "unknown" else None
    eff_active = bool(is_active_recently) if is_active_recently is not None else False

    stmt = pg_insert(TrackedCandidate).values(
        user_id=uid,
        nickname=eff_nick,
        source=norm_src or "weekly_top",
        authority=eff_auth,
        level=eff_lvl,
        total_damage=eff_tot_dmg,
        poison_damage=eff_poi_dmg,
        brigade_name=brigade_name,
        has_obshak=eff_has_ob,
        obshak_type=new_ob_type,
        obshak_checked_at=eff_chk_at,
        is_active_recently=eff_active,
        first_seen_at=now_dt,
        last_seen_at=now_dt,
        last_snapshot_at=now_dt,
    )

    update_set: Dict[str, Any] = {
        "last_seen_at": now_dt,
        "authority": func.greatest(func.coalesce(TrackedCandidate.authority, 0), eff_auth),
        "level": func.greatest(func.coalesce(TrackedCandidate.level, 0), eff_lvl),
        "total_damage": func.greatest(func.coalesce(TrackedCandidate.total_damage, 0), eff_tot_dmg),
        "poison_damage": func.greatest(func.coalesce(TrackedCandidate.poison_damage, 0), eff_poi_dmg),
    }
    if nickname:
        update_set["nickname"] = str(nickname).strip()
    if norm_src:
        update_set["source"] = norm_src
    if brigade_name:
        update_set["brigade_name"] = brigade_name
    if is_active_recently:
        update_set["is_active_recently"] = True
    if new_ob_type != "unknown":
        update_set["has_obshak"] = bool(has_obshak)
        update_set["obshak_type"] = new_ob_type
        update_set["obshak_checked_at"] = float(obshak_checked_at or now_dt.timestamp())
        update_set["enriched_at"] = now_dt
    else:
        update_set["obshak_type"] = case(
            (TrackedCandidate.obshak_type == "", "unknown"),
            else_=TrackedCandidate.obshak_type,
        )

    stmt = stmt.on_conflict_do_update(index_elements=["user_id"], set_=update_set)
    async with get_session(eng) as session:
        await session.execute(stmt)
        await session.commit()


async def get_candidates_needing_profile_enrichment(
    account_id: int = 1,
    limit: int = 35,
    ttl_sec: int = 7 * 86400,
    prioritized_sources: Optional[List[str]] = None,
    engine: Optional[Any] = None,
    exclude_user_ids: Optional[Set[int]] = None,
) -> List[Any]:
    """
    Возвращает кандидатов из глобального `tracked_candidates` с фильтрацией и сортировкой в SQL:
    1. Приоритет 1: первично необогащенные (obshak_checked_at IS NULL или obshak_type IN ('', 'unknown')),
       отсортированные по убыванию authority и свежести last_seen_at.
    2. Приоритет 2 (только если очередь Приоритета 1 не заполнила limit): устаревшие (> ttl_sec),
       отсортированные от самых старых obshak_checked_at.
    """
    from sqlalchemy import or_

    eng = engine or get_engine()
    eff_limit = max(1, int(limit or 35))
    now_ts = time.time()
    excl_ids = [int(u) for u in (exclude_user_ids or set()) if u]

    async with get_session(eng) as session:
        un_stmt = select(TrackedCandidate).where(
            or_(
                TrackedCandidate.obshak_checked_at.is_(None),
                TrackedCandidate.obshak_type.is_(None),
                TrackedCandidate.obshak_type.in_(["", "unknown"]),
            )
        )
        if excl_ids:
            un_stmt = un_stmt.where(TrackedCandidate.user_id.notin_(excl_ids))
        un_stmt = un_stmt.order_by(
            TrackedCandidate.authority.desc(),
            TrackedCandidate.last_seen_at.desc(),
            TrackedCandidate.user_id.asc(),
        ).limit(eff_limit)
        unknown_rows = list((await session.execute(un_stmt)).scalars().all())

        if len(unknown_rows) >= eff_limit:
            return unknown_rows[:eff_limit]

        rem = eff_limit - len(unknown_rows)
        picked_ids = excl_ids + [int(r.user_id) for r in unknown_rows if getattr(r, "user_id", None) is not None]
        cutoff_ts = now_ts - float(ttl_sec)
        stale_stmt = select(TrackedCandidate).where(
            TrackedCandidate.obshak_checked_at.isnot(None),
            TrackedCandidate.obshak_checked_at < cutoff_ts,
        )
        if picked_ids:
            stale_stmt = stale_stmt.where(TrackedCandidate.user_id.notin_(picked_ids))
        stale_stmt = stale_stmt.order_by(
            TrackedCandidate.obshak_checked_at.asc(),
            TrackedCandidate.user_id.asc(),
        ).limit(rem)
        stale_rows = list((await session.execute(stale_stmt)).scalars().all())

    return unknown_rows + stale_rows


async def count_candidates_needing_enrichment(engine: Optional[Any] = None) -> int:
    """Возвращает количество первично необогащенных профилей в глобальной очереди."""
    from sqlalchemy import or_

    eng = engine or get_engine()
    if not eng:
        return 0
    async with get_session(eng) as session:
        stmt = select(func.count(TrackedCandidate.id)).where(
            or_(
                TrackedCandidate.obshak_checked_at.is_(None),
                TrackedCandidate.obshak_type.is_(None),
                TrackedCandidate.obshak_type.in_(["", "unknown"]),
            )
        )
        return int((await session.scalar(stmt)) or 0)


async def get_obshak_coverage_stats(
    account_id: int = 1,
    engine: Optional[Any] = None,
) -> Dict[str, Any]:
    """Возвращает статистику покрытия общаком по всем уникальным `TrackedCandidate` аккаунта."""
    eng = engine or get_engine()
    by_type = {"pacan": 0, "blat": 0, "vor": 0, "avtoritet": 0, "none": 0, "unknown": 0}
    if not eng:
        return {"total": 0, "checked": 0, "unknown": 0, "by_type": by_type}

    async with get_session(eng) as session:
        rows = (
            await session.execute(
                select(TrackedCandidate.user_id, TrackedCandidate.obshak_type)
            )
        ).all()

    seen: Dict[int, str] = {}
    for uid, ob_raw in rows:
        if uid is None:
            continue
        u = int(uid)
        ob = str(ob_raw or "unknown").strip().lower()
        if ob not in by_type:
            ob = "unknown"
        if u not in seen or (seen[u] == "unknown" and ob != "unknown"):
            seen[u] = ob

    for ob in seen.values():
        by_type[ob] = by_type.get(ob, 0) + 1

    total = len(seen)
    unknown = by_type["unknown"]
    checked = max(0, total - unknown)
    return {"total": total, "checked": checked, "unknown": unknown, "by_type": by_type}


async def select_outreach_candidates_for_account(
    account_id: int = 1,
    *,
    limit: int = 20,
    exclude_ids: Optional[Set[int]] = None,
    engine: Optional[Any] = None,
) -> List[TrackedCandidate]:
    """
    Подбирает кандидатов из глобального `tracked_candidates` для конкретного `account_id`:
    исключает собственный `Account.game_user_id`, друзей из `friend_stats`,
    `sent_friend_requests` и `friend_outreach_history` этого аккаунта.
    Для защиты от одновременного «залпа» перемешивает топ-окно `max(limit * 4, 60)`.
    """
    eng = engine or get_engine()
    acc_id = int(account_id or 1)
    lim = max(1, int(limit or 20))
    window_size = max(lim * 4, 60)

    personal_excl: Set[int] = set(int(x) for x in (exclude_ids or set()) if x is not None)
    personal_excl.update(await get_outreach_excluded_ids(acc_id, engine=eng))

    async with get_session(eng) as session:
        self_uid = (
            await session.execute(select(Account.game_user_id).where(Account.id == acc_id))
        ).scalar_one_or_none()
        if self_uid is not None:
            personal_excl.add(int(self_uid))

        f_rows = (
            await session.execute(
                select(FriendStats.user_id).where(
                    FriendStats.account_id == acc_id,
                    FriendStats.is_current_friend == True,
                )
            )
        ).scalars().all()
        for uid in f_rows:
            if uid is not None:
                personal_excl.add(int(uid))

        s_rows = (
            await session.execute(
                select(SentFriendRequest.target_user_id).where(
                    SentFriendRequest.account_id == acc_id
                )
            )
        ).scalars().all()
        for uid in s_rows:
            if uid is not None:
                personal_excl.add(int(uid))

        stmt = select(TrackedCandidate).order_by(
            TrackedCandidate.score.desc(),
            TrackedCandidate.last_seen_at.desc(),
            TrackedCandidate.id.desc(),
        )
        if personal_excl:
            stmt = stmt.where(TrackedCandidate.user_id.notin_(list(personal_excl)))
        window = list((await session.execute(stmt.limit(window_size))).scalars().all())

    if len(window) > 1:
        random.shuffle(window)
    return window[:lim]


NEGATIVE_INTERACTION_TYPES: Set[str] = {
    "spit_balanda",
    "spit",
    "spit_soup",
    "harknut",
    "throw_yeast",
    "yeast",
    "add_yeast",
    "tossdroj",
    "stress_victim",
    "harass",
    "raid_victim",
    "terpila",
    "fight",
}


async def bulk_upsert_tracked_candidates(
    players: List[Dict[str, Any]],
    source: str = "friends_harvest",
    engine: Optional[Any] = None,
    return_stats: bool = False,
) -> Any:
    """
    Пакетное пополнение глобального справочника `tracked_candidates` без N+1 запросов.
    Дедуплицирует входной список по user_id, чтобы PostgreSQL ON CONFLICT DO UPDATE
    никогда не падал с CardinalityViolationError, и не затирает обогащенные данные.
    """
    from sqlalchemy import case

    if not isinstance(players, list) or not players:
        return 0

    from client.api.social import parse_obshak_info

    norm_src = normalize_outreach_source(source) if source else "friends_harvest"
    dedup: Dict[int, Dict[str, Any]] = {}
    now_dt = datetime.utcnow()

    for raw in players:
        if not isinstance(raw, dict):
            continue
        try:
            raw_uid = (
                raw.get("userId")
                if raw.get("userId") is not None
                else (
                    raw.get("user_id")
                    if raw.get("user_id") is not None
                    else (raw.get("playerId") if raw.get("playerId") is not None else raw.get("id"))
                )
            )
            uid = _safe_int(raw_uid, 0)
            if uid <= 0:
                continue

            nick = str(raw.get("nickname") or raw.get("name") or "").strip()
            auth = max(0, _safe_int(raw.get("authority"), 0))
            lvl = _clamp_int32(_safe_int(raw.get("level") or raw.get("lvl"), 0))
            photo = str(raw.get("photoUrl") or raw.get("photo_url") or raw.get("avatarUrl") or "").strip() or None
            wep = raw.get("weaponDamage") or raw.get("WeaponDamage") or {}
            poi = _clamp_int32(_safe_int(raw.get("poisonDamage") or (wep.get("poison") if isinstance(wep, dict) else 0), 0))
            gun = _clamp_int32(_safe_int(raw.get("gunshotDamage") or (wep.get("gunshot") if isinstance(wep, dict) else 0), 0))
            kni = _clamp_int32(_safe_int(raw.get("knifeDamage") or (wep.get("knife") if isinstance(wep, dict) else 0), 0))
            tot_dmg = max(
                0,
                _safe_int(
                    raw.get("totalDamage")
                    or raw.get("bossDamage")
                    or raw.get("damage")
                    or raw.get("activityRating"),
                    0,
                )
                or (poi + gun + kni),
            )
            gid_raw = _safe_int(raw.get("guildId") or raw.get("guild_id"), 0)
            gid_val = _clamp_int32(gid_raw) if 0 < gid_raw <= _INT32_MAX else None
            gname_val = str(raw.get("guildName") or raw.get("guild_name") or "").strip()[:100] or None
            camp_act = _extract_camp_activity(raw)
            talents_val = _clamp_int32(_safe_int(raw.get("talents") or raw.get("talentsCount"), 0))
            ob_info = parse_obshak_info(raw)
            ob_tier = str(ob_info.get("obshak_tier") or raw.get("obshak_type") or "unknown").strip().lower()
            if ob_tier in ("", "none") and not ob_info.get("has_obshak"):
                ob_tier = "none" if raw.get("obshak_type") == "none" else "unknown"
            has_ob = bool(ob_info.get("has_obshak")) if ob_tier not in ("unknown", "none") else False
        except Exception as item_err:
            logger.debug("Пропуск некорректного элемента в bulk_upsert_tracked_candidates: %s", item_err)
            continue

        prev = dedup.get(uid)
        if prev is None:
            dedup[uid] = {
                "user_id": uid,
                "nickname": (nick or f"Игрок {uid}")[:100],
                "photo_url": photo,
                "guild_id": gid_val,
                "guild_name": gname_val,
                "authority": auth,
                "prev_authority": auth,
                "level": lvl,
                "poison_damage": poi,
                "gunshot_damage": gun,
                "knife_damage": kni,
                "total_damage": tot_dmg,
                "prev_total_damage": tot_dmg,
                "camp_activity": camp_act,
                "talents": talents_val,
                "has_obshak": has_ob,
                "obshak_type": ob_tier,
                "obshak_checked_at": float(now_dt.timestamp()) if ob_tier != "unknown" else None,
                "source": norm_src,
                "is_active_recently": bool(camp_act > 0),
                "first_seen_at": now_dt,
                "last_seen_at": now_dt,
                "last_snapshot_at": now_dt,
            }
        else:
            if nick and prev["nickname"].startswith("Игрок "):
                prev["nickname"] = nick[:100]
            elif nick:
                prev["nickname"] = nick[:100]
            if photo:
                prev["photo_url"] = photo
            if gid_val:
                prev["guild_id"] = gid_val
            if gname_val:
                prev["guild_name"] = gname_val
            if auth > prev["authority"]:
                prev["authority"] = auth
                prev["prev_authority"] = auth
            if lvl > prev["level"]:
                prev["level"] = lvl
            if tot_dmg > prev["total_damage"]:
                prev["total_damage"] = tot_dmg
                prev["prev_total_damage"] = tot_dmg
            if poi > prev["poison_damage"]:
                prev["poison_damage"] = poi
            if gun > prev["gunshot_damage"]:
                prev["gunshot_damage"] = gun
            if kni > prev["knife_damage"]:
                prev["knife_damage"] = kni
            if camp_act > prev["camp_activity"]:
                prev["camp_activity"] = camp_act
                prev["is_active_recently"] = True
            if talents_val > prev["talents"]:
                prev["talents"] = talents_val
            if ob_tier != "unknown":
                prev["obshak_type"] = ob_tier
                prev["has_obshak"] = has_ob
                prev["obshak_checked_at"] = float(now_dt.timestamp())

    if not dedup:
        return {"total_seen": 0, "new_added": 0, "updated": 0} if return_stats else 0

    eng = engine or get_engine()
    rows = list(dedup.values())
    all_uids = list(dedup.keys())
    existing_uids: Set[int] = set()
    chunk_size = 300
    async with get_session(eng) as session:
        if return_stats and all_uids:
            for i in range(0, len(all_uids), 500):
                uid_chunk = all_uids[i : i + 500]
                ex_res = await session.execute(
                    select(TrackedCandidate.user_id).where(TrackedCandidate.user_id.in_(uid_chunk))
                )
                existing_uids.update(int(u) for u in ex_res.scalars().all())
        for i in range(0, len(rows), chunk_size):
            chunk = rows[i : i + chunk_size]
            ins = pg_insert(TrackedCandidate).values(chunk)
            stmt = ins.on_conflict_do_update(
                index_elements=["user_id"],
                set_={
                    "nickname": case(
                        (
                            func.length(func.trim(ins.excluded.nickname)) > 0,
                            case(
                                (ins.excluded.nickname.like("Игрок %"), TrackedCandidate.nickname),
                                else_=ins.excluded.nickname,
                            ),
                        ),
                        else_=TrackedCandidate.nickname,
                    ),
                    "photo_url": func.coalesce(
                        func.nullif(ins.excluded.photo_url, ""),
                        TrackedCandidate.photo_url,
                    ),
                    "guild_id": func.coalesce(ins.excluded.guild_id, TrackedCandidate.guild_id),
                    "guild_name": func.coalesce(
                        func.nullif(ins.excluded.guild_name, ""),
                        TrackedCandidate.guild_name,
                    ),
                    "authority": case(
                        (ins.excluded.authority > 0, ins.excluded.authority),
                        else_=TrackedCandidate.authority,
                    ),
                    "level": func.greatest(func.coalesce(TrackedCandidate.level, 0), ins.excluded.level),
                    "poison_damage": func.greatest(func.coalesce(TrackedCandidate.poison_damage, 0), ins.excluded.poison_damage),
                    "gunshot_damage": func.greatest(func.coalesce(TrackedCandidate.gunshot_damage, 0), ins.excluded.gunshot_damage),
                    "knife_damage": func.greatest(func.coalesce(TrackedCandidate.knife_damage, 0), ins.excluded.knife_damage),
                    "total_damage": func.greatest(func.coalesce(TrackedCandidate.total_damage, 0), ins.excluded.total_damage),
                    "camp_activity": func.greatest(func.coalesce(TrackedCandidate.camp_activity, 0), ins.excluded.camp_activity),
                    "talents": func.greatest(func.coalesce(TrackedCandidate.talents, 0), ins.excluded.talents),
                    "authority_delta": case(
                        (
                            (TrackedCandidate.last_snapshot_at <= now_dt - timedelta(hours=6)) & (ins.excluded.authority > 0),
                            func.greatest(0, ins.excluded.authority - func.coalesce(TrackedCandidate.prev_authority, 0)),
                        ),
                        else_=TrackedCandidate.authority_delta,
                    ),
                    "damage_delta": case(
                        (
                            TrackedCandidate.last_snapshot_at <= now_dt - timedelta(hours=6),
                            func.greatest(0, ins.excluded.total_damage - func.coalesce(TrackedCandidate.prev_total_damage, 0)),
                        ),
                        else_=TrackedCandidate.damage_delta,
                    ),
                    "is_active_recently": case(
                        (
                            TrackedCandidate.last_snapshot_at <= now_dt - timedelta(hours=6),
                            (
                                ((ins.excluded.authority > 0) & (ins.excluded.authority > func.coalesce(TrackedCandidate.prev_authority, 0)))
                                | (ins.excluded.total_damage > func.coalesce(TrackedCandidate.prev_total_damage, 0))
                                | (ins.excluded.camp_activity > 0)
                                | TrackedCandidate.is_active_recently
                            ),
                        ),
                        else_=(ins.excluded.camp_activity > 0) | TrackedCandidate.is_active_recently,
                    ),
                    "obshak_type": case(
                        (ins.excluded.obshak_type != "unknown", ins.excluded.obshak_type),
                        else_=case(
                            (TrackedCandidate.obshak_type == "", "unknown"),
                            else_=TrackedCandidate.obshak_type,
                        ),
                    ),
                    "has_obshak": case(
                        (ins.excluded.obshak_type != "unknown", ins.excluded.has_obshak),
                        else_=TrackedCandidate.has_obshak,
                    ),
                    "obshak_checked_at": case(
                        (ins.excluded.obshak_type != "unknown", ins.excluded.obshak_checked_at),
                        else_=TrackedCandidate.obshak_checked_at,
                    ),
                    "last_seen_at": now_dt,
                },
            )
            await session.execute(stmt)
        await session.commit()
    if return_stats:
        new_cnt = sum(1 for u in all_uids if u not in existing_uids)
        return {"total_seen": len(rows), "new_added": new_cnt, "updated": len(rows) - new_cnt}
    return len(rows)


DISCOVERY_CURSOR_SETTING_KEY = "discovery_cursor_state"


async def get_discovery_cursor_state(engine: Optional[Any] = None) -> Dict[str, Any]:
    """Читает глобальное состояние курсора обхода бригад и источников из GlobalSetting."""
    import json
    from core.models import GlobalSetting

    eng = engine or get_engine()
    default_state: Dict[str, Any] = {
        "guild_cursor": 0,
        "guild_scanned_at": {},
        "masters_cursor": 0,
        "last_guild_scan_ts": 0.0,
        "last_tops_scan_ts": 0.0,
        "source_stats": {},
    }
    try:
        async with get_session(eng) as session:
            row = (
                await session.execute(
                    select(GlobalSetting).where(GlobalSetting.key == DISCOVERY_CURSOR_SETTING_KEY)
                )
            ).scalar_one_or_none()
            if row and row.value_json:
                parsed = json.loads(row.value_json)
                if isinstance(parsed, dict):
                    default_state.update(parsed)
    except Exception as e:
        logger.debug("Ошибка чтения discovery_cursor_state: %s", e)
    return default_state


async def save_discovery_cursor_state(state: Dict[str, Any], engine: Optional[Any] = None) -> Dict[str, Any]:
    """Атомарно сохраняет глобальное состояние курсора обхода в GlobalSetting."""
    import json
    from core.models import GlobalSetting

    eng = engine or get_engine()
    payload = dict(state or {})
    gs = payload.get("guild_scanned_at")
    if isinstance(gs, dict) and len(gs) > 2000:
        sorted_items = sorted(gs.items(), key=lambda kv: float(kv[1] or 0), reverse=True)[:2000]
        payload["guild_scanned_at"] = dict(sorted_items)

    raw_json = json.dumps(payload, ensure_ascii=False)
    async with get_session(eng) as session:
        ins = pg_insert(GlobalSetting).values(
            key=DISCOVERY_CURSOR_SETTING_KEY,
            value_json=raw_json,
            updated_at=datetime.utcnow(),
        )
        stmt = ins.on_conflict_do_update(
            index_elements=["key"],
            set_={
                "value_json": ins.excluded.value_json,
                "updated_at": ins.excluded.updated_at,
            },
        )
        await session.execute(stmt)
        await session.commit()
    return payload


async def select_interaction_targets_for_account(
    account_id: int,
    action_type: str = "UpgradeBiceps",
    limit: int = 80,
    *,
    negative: Optional[bool] = None,
    exclude_ids: Optional[Set[int]] = None,
    exclude_friends: bool = False,
    day_msk: Optional[str] = None,
    engine: Optional[Any] = None,
) -> List[int]:
    """
    Выбирает цели для авто-взаимодействий из глобального `tracked_candidates`.
    Для негативных действий (Harknut, TossDroj, Fight и др.) сортирует строго:
    1) Сначала игроки с известным authority > 0 по authority ASC, user_id ASC;
    2) Игроки с authority = 0 / NULL - только в конце (после исчерпания пула с authority > 0).
    """
    from datetime import datetime, timedelta, timedelta
    from sqlalchemy import case
    from core.models import DailyInteractionTarget

    eng = engine or get_engine()
    acc_id = int(account_id or 1)
    lim = max(1, int(limit or 80))
    act_norm = str(action_type or "").strip().lower()
    is_neg = bool(negative) if negative is not None else (act_norm in NEGATIVE_INTERACTION_TYPES)
    action_group = "negative" if is_neg else "biceps"
    eff_day = day_msk or (datetime.utcnow() + timedelta(hours=3)).strftime("%Y-%m-%d")

    excl: Set[int] = set(int(x) for x in (exclude_ids or set()) if x is not None and int(x) > 0)

    async with get_session(eng) as session:
        self_uid = (
            await session.execute(select(Account.game_user_id).where(Account.id == acc_id))
        ).scalar_one_or_none()
        if self_uid is not None and int(self_uid) > 0:
            excl.add(int(self_uid))

        done_rows = (
            await session.execute(
                select(DailyInteractionTarget.target_id).where(
                    DailyInteractionTarget.account_id == acc_id,
                    DailyInteractionTarget.day_msk == eff_day,
                    DailyInteractionTarget.action_group == action_group,
                )
            )
        ).scalars().all()
        for uid in done_rows:
            if uid is not None and int(uid) > 0:
                excl.add(int(uid))

        if exclude_friends:
            fr_rows = (
                await session.execute(
                    select(FriendStats.user_id).where(
                        FriendStats.account_id == acc_id,
                        FriendStats.is_current_friend == True,
                    )
                )
            ).scalars().all()
            for uid in fr_rows:
                if uid is not None and int(uid) > 0:
                    excl.add(int(uid))

        stmt = select(TrackedCandidate.user_id).where(TrackedCandidate.user_id > 0)
        if excl:
            stmt = stmt.where(TrackedCandidate.user_id.notin_(list(excl)))

        if is_neg:
            stmt = stmt.order_by(
                case((func.coalesce(TrackedCandidate.authority, 0) > 0, 0), else_=1).asc(),
                func.coalesce(TrackedCandidate.authority, 0).asc(),
                TrackedCandidate.user_id.asc(),
            )
        else:
            stmt = stmt.order_by(
                TrackedCandidate.last_seen_at.desc(),
                TrackedCandidate.id.desc(),
            )

        rows = (await session.execute(stmt.limit(lim))).scalars().all()
    return [int(u) for u in rows if u is not None and int(u) > 0]
