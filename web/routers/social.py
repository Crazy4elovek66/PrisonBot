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
from sqlalchemy import String, and_, cast, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import load_only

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
from web.routers.assets import _proxy_asset_url

logger = logging.getLogger(__name__)
router = APIRouter()
public_subrouter = APIRouter()

@router.get("/friendship/requests")
async def get_friendship_requests(
    page: int = Query(0, ge=0),
    page_size: int = Query(50, ge=1, le=100),
    account_id: int = 1,
    force: bool = Query(False),
) -> Dict[str, Any]:
    """Получение списка входящих заявок в друзья с обогащенными статами кандидатов."""
    social_api = get_runtime(account_id).social_api
    player_api = get_runtime(account_id).player_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force and page == 0:
        warm = hub.get_slice(account_id, "friend_requests", max_age_seconds=120.0, source_tag=tag)
        if warm is not None:
            return warm.data

    try:
        candidates = await social_api.get_enriched_friend_requests(
            page=page,
            page_size=page_size,
            player_api=player_api,
        )
        payload = {"success": True, "requests": candidates, "total": len(candidates)}
        if page == 0:
            hub.update_slice(account_id, "friend_requests", payload, source_tag=tag)
        return payload
    except Exception as e:
        logger.error("Error fetching friend requests: %s", e)
        raise HTTPException(status_code=500, detail=str(e))



def _sync_social_request_decision(account_id: int, target_uid: int, accepted: bool) -> None:
    """Мгновенно очищает обработанную заявку из кэша StateHub и пушит social_updated/domain_sync в UI."""
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    req_entry = hub.get_slice(account_id, "friend_requests")
    updated_reqs: Optional[List[Dict[str, Any]]] = None
    if req_entry is not None and isinstance(req_entry.data, dict):
        raw_reqs = req_entry.data.get("requests") or []
        updated_reqs = [
            r for r in raw_reqs
            if int(r.get("userId") or r.get("fromUserId") or r.get("id") or 0) != int(target_uid)
        ]
        new_payload = {**req_entry.data, "requests": updated_reqs, "total": len(updated_reqs)}
        hub.update_slice(account_id, "friend_requests", new_payload, source_tag=tag)
    if accepted:
        hub.invalidate_slice(account_id, "friends")
    _flight_cache.invalidate("friends", "social", f"friends:{account_id}")
    hub.notify_mutation(account_id, "social_changed", extra_domains=["social", "player"])
    social_patch: Dict[str, Any] = {
        "accepted_ids": [int(target_uid)] if accepted else [],
        "rejected_ids": [] if accepted else [int(target_uid)],
    }
    if updated_reqs is not None:
        social_patch["incoming_requests"] = updated_reqs
        social_patch["incoming_count"] = len(updated_reqs)
    hub.emit_change(account_id, ["social"], patch={"social": social_patch}, reason="manual_friend_action")


async def _get_current_friends_count(account_id: int) -> Optional[int]:
    engine = get_runtime(account_id).db_engine
    if not engine:
        return None
    try:
        async with get_session(engine) as session:
            cnt = (
                await session.execute(
                    select(func.count(FriendStats.id)).where(
                        FriendStats.account_id == account_id,
                        FriendStats.is_current_friend == True,
                    )
                )
            ).scalar()
            return int(cnt or 0)
    except Exception:
        return None


async def _handle_friendship_decision(
    *,
    account_id: int,
    from_user_id: int,
    accepted: bool,
) -> Dict[str, Any]:
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    action_type = "accept_friend" if accepted else "decline_friend"
    endpoint = (
        f"/api/friendship/accept-request?fromUserId={from_user_id}"
        if accepted
        else f"/api/friendship/decline-request?fromUserId={from_user_id}"
    )

    try:
        res = (
            await social_api.accept_friend(int(from_user_id))
            if accepted
            else await social_api.decline_friend(int(from_user_id))
        )
        if isinstance(res, dict) and res.get("success") is False:
            code = str(res.get("code") or "bad_request")
            msg = str(res.get("message") or "Не удалось обработать заявку")
            remove_from_list = bool(res.get("remove_from_list", False))
            status_code = int(res.get("status_code") or 400)
            if code == "target_friends_limit_reached":
                logger.info("Пропуск accept_friend для account_id=%s fromUserId=%s: лимит 5000 у отправителя", account_id, from_user_id)
            else:
                await _log_action(account_id, action_type, endpoint, status_code, False, {"code": code, "message": msg})
            if remove_from_list:
                _sync_social_request_decision(account_id, int(from_user_id), accepted=(code == "already_friends"))
            friends_count = await _get_current_friends_count(account_id)
            return {
                "success": False,
                "code": code,
                "message": msg,
                "remove_from_list": remove_from_list,
                "friends_count": friends_count,
            }

        await _log_action(account_id, action_type, endpoint, 200, True, res)
        _sync_social_request_decision(account_id, int(from_user_id), accepted=accepted)
        friends_count = await _get_current_friends_count(account_id)
        if accepted:
            if get_runtime(account_id).social_api and hasattr(get_runtime(account_id).social_api, "get_friends"):
                try:
                    fr_res = await get_runtime(account_id).social_api.get_friends(page=1, page_size=1)
                    if isinstance(fr_res, dict):
                        live_total = fr_res.get("total") or fr_res.get("totalCount") or fr_res.get("count")
                        if live_total is not None:
                            friends_count = int(live_total)
                except Exception:
                    if friends_count is not None:
                        friends_count += 1
            elif friends_count is not None:
                friends_count += 1
        return {
            "success": True,
            "code": "ok",
            "message": "Заявка принята" if accepted else "Заявка отклонена",
            "remove_from_list": True,
            "friends_count": friends_count,
            "friendsCount": friends_count,
            "result": res,
        }
    except Exception as e:
        from client.api.social import SocialAPI
        import httpx
        if isinstance(e, httpx.HTTPStatusError) and e.response is not None:
            try:
                err_json = e.response.json()
            except Exception:
                err_json = None
            classified = SocialAPI.classify_friendship_error(e.response.status_code, e.response.text or "", err_json)
            if classified.get("code") == "target_friends_limit_reached":
                logger.info("Пропуск accept_friend (HTTPStatusError) для account_id=%s fromUserId=%s: лимит 5000 у отправителя", account_id, from_user_id)
            else:
                await _log_action(account_id, action_type, endpoint, e.response.status_code, False, classified)
            if classified.get("remove_from_list"):
                _sync_social_request_decision(account_id, int(from_user_id), accepted=(classified.get("code") == "already_friends"))
            return {
                "success": False,
                "code": classified["code"],
                "message": classified["message"],
                "remove_from_list": bool(classified.get("remove_from_list")),
                "friends_count": await _get_current_friends_count(account_id),
            }
        await _log_action(account_id, action_type, endpoint, 500, False, {"error": str(e)})
        return {
            "success": False,
            "code": "temporary_error",
            "message": "Временная ошибка при обращении к серверу игры. Повторите попытку.",
            "remove_from_list": False,
            "friends_count": await _get_current_friends_count(account_id),
        }


@router.post("/actions/friendship/accept")
async def action_accept_friend(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручное принятие заявки в друзья."""
    from_user_id = payload.get("fromUserId") or payload.get("userId")
    if not from_user_id:
        raise HTTPException(status_code=400, detail="fromUserId обязателен")
    return await _handle_friendship_decision(account_id=account_id, from_user_id=int(from_user_id), accepted=True)


@router.post("/actions/friendship/decline")
async def action_decline_friend(payload: Dict[str, Any] = Body(...), account_id: int = 1) -> Dict[str, Any]:
    """Ручное отклонение заявки в друзья."""
    from_user_id = payload.get("fromUserId") or payload.get("userId")
    if not from_user_id:
        raise HTTPException(status_code=400, detail="fromUserId обязателен")
    return await _handle_friendship_decision(account_id=account_id, from_user_id=int(from_user_id), accepted=False)



_raids_api = RaidsAPI()


@router.get("/news")
async def get_official_news(
    limit: int = Query(12, ge=1, le=30),
    before: Optional[int] = Query(None),
    refresh: bool = Query(False),
) -> Dict[str, Any]:
    """Лента новостей официального Telegram-канала @itheprison с кэшированием и пагинацией."""
    from telegram.news_feed_service import news_feed_service

    return await news_feed_service.get_feed(limit=limit, before=before, force_refresh=refresh)


@public_subrouter.get("/news/media/{media_id}")
async def get_official_news_media(media_id: str, request: Request):
    """Публичный прокси-кэш медиафайлов новостей (для <img>/<video> без Bearer) с поддержкой HTTP Range (206)."""
    import re as _re
    from fastapi.responses import FileResponse, Response
    from telegram.news_feed_service import news_feed_service

    if not _re.fullmatch(r"[a-fA-F0-9]{8,64}", str(media_id or "")):
        raise HTTPException(status_code=404, detail="News media not found")

    file_path, ctype = await news_feed_service.get_or_fetch_media(media_id)
    if not file_path or not file_path.exists():
        raise HTTPException(status_code=404, detail="News media not found")

    total_len = file_path.stat().st_size
    etag = f'"{media_id}-{total_len}"'
    base_headers = {
        "Cache-Control": "public, max-age=86400, immutable",
        "Accept-Ranges": "bytes",
        "ETag": etag,
    }

    range_header = request.headers.get("range") or request.headers.get("Range")
    if range_header and range_header.lower().startswith("bytes="):
        spec = range_header.split("=", 1)[1].strip().split(",")[0].strip()
        start_str, _, end_str = spec.partition("-")
        try:
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else (total_len - 1)
            start = max(0, min(start, max(0, total_len - 1)))
            end = max(start, min(end, max(0, total_len - 1)))
            length = max(0, end - start + 1)
            with open(file_path, "rb") as fh:
                fh.seek(start)
                chunk = fh.read(length)
            headers = {
                **base_headers,
                "Content-Range": f"bytes {start}-{end}/{total_len}",
                "Content-Length": str(len(chunk)),
            }
            return Response(content=chunk, status_code=206, media_type=ctype or "application/octet-stream", headers=headers)
        except ValueError:
            pass

    return FileResponse(file_path, media_type=ctype or "application/octet-stream", headers=base_headers)


async def _get_candidate_source_counts(session, normalize_fn) -> tuple[Dict[str, int], int]:
    """Агрегирует количество кандидатов по источникам одним SQL GROUP BY без выгрузки ORM-строк."""
    from core.database import DEFAULT_OUTREACH_SOURCES
    src_rows = (
        await session.execute(
            select(TrackedCandidate.source, func.count(TrackedCandidate.id)).group_by(TrackedCandidate.source)
        )
    ).all()
    source_counts: Dict[str, int] = {k: 0 for k in DEFAULT_OUTREACH_SOURCES}
    total_candidates = 0
    for raw_src, cnt in src_rows:
        n = int(cnt or 0)
        total_candidates += n
        cs = normalize_fn(raw_src)
        source_counts[cs] = source_counts.get(cs, 0) + n
    return source_counts, total_candidates


@router.get("/raids/players")
async def get_unified_raids_players(
    sort: str = Query("fresh"),
    sort_by: Optional[str] = Query(None),
    source: str = Query("all"),
    sources: Optional[str] = Query(None),
    min_damage: Optional[int] = Query(None, ge=0),
    max_damage: Optional[int] = Query(None, ge=0),
    min_authority: Optional[int] = Query(None, ge=0),
    max_authority: Optional[int] = Query(None, ge=0),
    obshak_filter: Optional[str] = Query(None),
    exclude_keywords: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    status_filter: str = Query("all"),
    apply_criteria: bool = Query(True),
    limit: int = Query(200, ge=1, le=500),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Единый дедуплицированный список активных игроков с каноническими источниками и серверной фильтрацией."""
    from client.api.social import _OBSHAK_TIERS
    from client.http_client import get_game_now_ts
    from core.database import (
        DEFAULT_OUTREACH_SOURCES,
        OUTREACH_SOURCE_LABELS,
        count_outreach_sent_last_24h,
        get_outreach_excluded_ids,
        normalize_outreach_criteria,
        normalize_outreach_source,
    )
    from core.models import FriendOutreachHistory, FriendStats, SentFriendRequest, TrackedCandidate
    from workers.friend_outreach_worker import evaluate_outreach_candidate

    now_ts = get_game_now_ts()
    engine = get_runtime(account_id).db_engine
    empty_counts = {k: 0 for k in DEFAULT_OUTREACH_SOURCES}
    if not engine:
        return {
            "success": True,
            "server_now_ts": round(now_ts, 3),
            "players": [],
            "total": 0,
            "filtered_total": 0,
            "total_candidates": 0,
            "source_counts": empty_counts,
            "sent_24h": 0,
            "daily_limit": 50,
            "matched_count": 0,
            "criteria": normalize_outreach_criteria(),
            "outreach_status": {"worker_status": "Ожидание", "last_run_ts": 0, "last_error": "", "last_sent_player": None},
            "auto_invite": {"enabled": False, "sentLast24h": 0, "dailyLimit": 50},
        }

    cfg = await get_or_create_config(account_id, engine)
    saved_criteria = normalize_outreach_criteria(getattr(cfg, "outreach_criteria", None), cfg=cfg)
    daily_limit = int(saved_criteria["daily_limit"])
    sent_24h = await count_outreach_sent_last_24h(account_id, now_ts=now_ts, engine=engine)
    excluded_ids = await get_outreach_excluded_ids(account_id, engine=engine)

    # Формируем эффективные критерии из query-параметров (если переданы) или из сохранённых
    eff_criteria = dict(saved_criteria)
    explicit_sources: Optional[List[str]] = None
    if sources is not None:
        explicit_sources = [normalize_outreach_source(s) for s in sources.split(",") if s.strip()]
        eff_criteria["sources"] = explicit_sources
    elif source and source != "all":
        explicit_sources = [normalize_outreach_source(source)]
        eff_criteria["sources"] = explicit_sources
    if min_damage is not None:
        eff_criteria["min_damage"] = int(min_damage)
    if max_damage is not None:
        eff_criteria["max_damage"] = int(max_damage)
    if min_authority is not None:
        eff_criteria["min_authority"] = int(min_authority)
    if max_authority is not None:
        eff_criteria["max_authority"] = int(max_authority)
    if obshak_filter is not None:
        eff_criteria["obshak_filter"] = str(obshak_filter).strip().lower()
    if exclude_keywords is not None:
        eff_criteria["exclude_keywords"] = str(exclude_keywords)
    eff_sort = str(sort_by or sort or eff_criteria.get("sort_by") or "fresh").lower()
    eff_criteria["sort_by"] = eff_sort if eff_sort in ("fresh", "damage", "authority", "source") else "fresh"

    async with get_session(engine) as session:
        source_counts, _ = await _get_candidate_source_counts(session, normalize_outreach_source)

        cand_stmt = select(TrackedCandidate).options(
            load_only(
                TrackedCandidate.user_id,
                TrackedCandidate.nickname,
                TrackedCandidate.authority,
                TrackedCandidate.poison_damage,
                TrackedCandidate.total_damage,
                TrackedCandidate.source,
                TrackedCandidate.brigade_name,
                TrackedCandidate.has_obshak,
                TrackedCandidate.obshak_type,
                TrackedCandidate.obshak_checked_at,
                TrackedCandidate.last_seen_at,
            )
        )
        search_q_sql = str(search or "").strip()
        if search_q_sql:
            like_pat = f"%{search_q_sql}%"
            cand_stmt = cand_stmt.where(
                or_(
                    TrackedCandidate.nickname.ilike(like_pat),
                    cast(TrackedCandidate.user_id, String).ilike(like_pat),
                )
            )
        eff_obshak_sql = str(eff_criteria.get("obshak_filter") or "any").lower()
        if obshak_filter is not None or apply_criteria:
            if eff_obshak_sql == "has_obshak":
                cand_stmt = cand_stmt.where(
                    or_(
                        TrackedCandidate.has_obshak == True,
                        TrackedCandidate.obshak_type.in_(["pacan", "blat", "avtoritet", "vor"]),
                    )
                )
            elif eff_obshak_sql == "no_obshak":
                cand_stmt = cand_stmt.where(TrackedCandidate.obshak_type == "none")
            elif eff_obshak_sql in ("pacan", "blat", "avtoritet", "vor"):
                cand_stmt = cand_stmt.where(TrackedCandidate.obshak_type == eff_obshak_sql)
        if apply_criteria:
            if int(eff_criteria.get("min_damage") or 0) > 0:
                md = int(eff_criteria["min_damage"])
                cand_stmt = cand_stmt.where(or_(TrackedCandidate.total_damage >= md, TrackedCandidate.poison_damage >= md))
            if int(eff_criteria.get("max_damage") or 0) > 0:
                mxd = int(eff_criteria["max_damage"])
                cand_stmt = cand_stmt.where(and_(TrackedCandidate.total_damage <= mxd, TrackedCandidate.poison_damage <= mxd))
            if int(eff_criteria.get("min_authority") or 0) > 0:
                cand_stmt = cand_stmt.where(TrackedCandidate.authority >= int(eff_criteria["min_authority"]))
            if int(eff_criteria.get("max_authority") or 0) > 0:
                cand_stmt = cand_stmt.where(TrackedCandidate.authority <= int(eff_criteria["max_authority"]))

        if eff_sort == "damage":
            cand_stmt = cand_stmt.order_by(TrackedCandidate.total_damage.desc(), TrackedCandidate.authority.desc())
        elif eff_sort == "authority":
            cand_stmt = cand_stmt.order_by(TrackedCandidate.authority.desc(), TrackedCandidate.total_damage.desc())
        elif eff_sort == "source":
            cand_stmt = cand_stmt.order_by(TrackedCandidate.source.asc(), TrackedCandidate.total_damage.desc())
        else:
            cand_stmt = cand_stmt.order_by(TrackedCandidate.last_seen_at.desc(), TrackedCandidate.total_damage.desc())

        sql_fetch_limit = max(int(limit or 200) + 200, 500)
        all_rows = (
            await session.execute(cand_stmt.limit(sql_fetch_limit))
        ).scalars().all()

        sent_rows = (
            await session.execute(
                select(SentFriendRequest.target_user_id, SentFriendRequest.status).where(
                    SentFriendRequest.account_id == account_id
                )
            )
        ).all()
        sent_map = {int(uid): str(st or "sent") for uid, st in sent_rows if uid is not None}

        hist_rows = (
            await session.execute(
                select(FriendOutreachHistory.target_id, FriendOutreachHistory.status).where(
                    FriendOutreachHistory.account_id == account_id
                )
            )
        ).all()
        for uid, st in hist_rows:
            if uid is not None and st:
                sent_map[int(uid)] = str(st)

        friend_rows = (
            await session.execute(
                select(FriendStats.user_id).where(
                    FriendStats.account_id == account_id,
                    FriendStats.is_current_friend == True,
                )
            )
        ).scalars().all()
        friend_ids = {int(uid) for uid in friend_rows if uid is not None}

    # Дедупликация отобранных кандидатов (source_counts уже агрегирован в SQL по всей БД)
    dedup: Dict[int, Dict[str, Any]] = {}
    for c in all_rows:
        uid = int(c.user_id)
        dmg = max(int(c.poison_damage or 0), int(c.total_damage or 0))
        auth = int(c.authority or 0)
        ts = c.last_seen_at.isoformat() if c.last_seen_at else ""
        canon_src = normalize_outreach_source(c.source)
        if uid in dedup:
            existing = dedup[uid]
            if canon_src not in existing["sources"]:
                existing["sources"].append(canon_src)
            if dmg > existing["damage"]:
                existing["damage"] = dmg
            if auth > existing["authority"]:
                existing["authority"] = auth
            if ts > existing["last_seen_at"]:
                existing["last_seen_at"] = ts
            if getattr(c, "brigade_name", None) and not existing.get("brigade_name"):
                existing["brigade_name"] = c.brigade_name
            if getattr(c, "obshak_type", None) and existing.get("obshak_type") in (None, "unknown"):
                o_type = str(c.obshak_type or "unknown")
                o_meta = _OBSHAK_TIERS.get(o_type)
                existing["has_obshak"] = bool(getattr(c, "has_obshak", False))
                existing["obshak_type"] = o_type
                existing["obshak_label"] = o_meta[1] if o_meta else ("Без общака" if o_type == "none" else "Не проверен")
                existing["obshak_icon"] = o_meta[2] if o_meta else None
                o_chk = getattr(c, "obshak_checked_at", None)
                existing["obshak_checked_at"] = o_chk.isoformat() + "Z" if hasattr(o_chk, "isoformat") else o_chk
        else:
            o_type = str(getattr(c, "obshak_type", None) or "unknown")
            o_meta = _OBSHAK_TIERS.get(o_type)
            dedup[uid] = {
                "userId": uid,
                "nickname": c.nickname or f"Игрок #{uid}",
                "authority": auth,
                "damage": dmg,
                "poisonDamage": int(c.poison_damage or 0),
                "totalDamage": int(c.total_damage or 0),
                "biceps": int(getattr(c, "biceps", 0) or 0),
                "source": canon_src,
                "source_label": OUTREACH_SOURCE_LABELS.get(canon_src, canon_src),
                "sources": [canon_src],
                "brigade_name": getattr(c, "brigade_name", None) or "",
                "has_obshak": bool(getattr(c, "has_obshak", False)) if getattr(c, "has_obshak", None) is not None else None,
                "obshak_type": o_type,
                "obshak_label": o_meta[1] if o_meta else ("Без общака" if o_type == "none" else "Не проверен"),
                "obshak_icon": o_meta[2] if o_meta else None,
                "obshak_checked_at": (lambda v: v.isoformat() + "Z" if hasattr(v, "isoformat") else v)(getattr(c, "obshak_checked_at", None)),
                "last_seen_at": ts,
            }

    # Оценка каждого игрока по эффективным критериям
    evaluated: List[Dict[str, Any]] = []
    matched_count = 0
    skip_stats = {
        "self_skipped": 0,
        "already_friend": 0,
        "already_sent": 0,
        "damage_out_of_range": 0,
        "authority_out_of_range": 0,
        "source_filtered": 0,
        "keyword_excluded": 0,
    }
    for item in dedup.values():
        ev = evaluate_outreach_candidate(
            item,
            criteria=eff_criteria,
            excluded_ids=excluded_ids,
            friend_ids=friend_ids,
            sent_status_map=sent_map,
        )
        sk = ev.pop("_skip_key", None)
        if ev["matches_criteria"]:
            matched_count += 1
        elif sk and sk in skip_stats:
            skip_stats[sk] += 1

        # Совместимость поля status для старых клиентов/тестов
        ost = ev["outreach_status"]
        legacy_status = "friend" if ost == "already_friend" else ("none" if ost in ("matched", "filtered_out") else ost)
        enriched_item = {
            **item,
            "source": ev["source"],
            "source_label": ev["source_label"],
            "sources": ev["sources"],
            "status": legacy_status,
            "outreach_status": ost,
            "filter_reason": ev["filter_reason"],
            "matches_criteria": ev["matches_criteria"],
            "matchesCriteria": ev["matches_criteria"],
        }
        evaluated.append(enriched_item)

    # Применяем серверные фильтры до LIMIT
    filtered: List[Dict[str, Any]] = []
    search_q = str(search or "").strip().lower()
    st_flt = str(status_filter or "all").lower()
    allowed_src_set = set(eff_criteria["sources"]) if eff_criteria.get("sources") is not None else set(DEFAULT_OUTREACH_SOURCES)
    kw_list = [kw.strip().lower() for kw in str(eff_criteria.get("exclude_keywords") or "").split(",") if kw.strip()]

    for p in evaluated:
        # 1. Фильтр источника (обязательно при explicit_sources или при apply_criteria)
        if explicit_sources is not None:
            if not (set(p["sources"]) & set(explicit_sources)):
                continue
        elif apply_criteria:
            if not (set(p["sources"]) & allowed_src_set):
                continue

        # 2. Фильтры диапазонов / стоп-слов / общака при apply_criteria (или явный obshak_filter)
        eff_obshak = str(eff_criteria.get("obshak_filter") or "any").lower()
        if obshak_filter is not None or apply_criteria:
            p_ob = str(p.get("obshak_type") or "unknown").lower()
            p_has = p.get("has_obshak")
            if eff_obshak == "has_obshak" and not (p_has is True or p_ob in ("pacan", "blat", "avtoritet", "vor")):
                continue
            elif eff_obshak == "no_obshak" and p_ob != "none":
                continue
            elif eff_obshak in ("pacan", "blat", "avtoritet", "vor") and p_ob != eff_obshak:
                continue

        if apply_criteria:
            if p["damage"] < eff_criteria["min_damage"]:
                continue
            if eff_criteria["max_damage"] > 0 and p["damage"] > eff_criteria["max_damage"]:
                continue
            if p["authority"] < eff_criteria["min_authority"]:
                continue
            if eff_criteria["max_authority"] > 0 and p["authority"] > eff_criteria["max_authority"]:
                continue
            if kw_list and any(kw in p["nickname"].lower() for kw in kw_list):
                continue

        # 3. Быстрый поиск по нику / ID
        if search_q:
            if search_q not in p["nickname"].lower() and search_q not in str(p["userId"]):
                continue

        # 4. Фильтр по статусу
        ost = p["outreach_status"]
        if st_flt == "matched" and ost != "matched":
            continue
        elif st_flt == "sent" and ost not in ("sent", "already_pending", "ignored"):
            continue
        elif st_flt == "already_friend" and ost != "already_friend":
            continue
        elif st_flt == "excluded" and ost not in ("filtered_out", "privacy_blocked", "ignored"):
            continue

        filtered.append(p)

    if eff_sort == "damage":
        filtered.sort(key=lambda x: (x["damage"], x["authority"]), reverse=True)
    elif eff_sort == "authority":
        filtered.sort(key=lambda x: (x["authority"], x["damage"]), reverse=True)
    elif eff_sort == "source":
        filtered.sort(key=lambda x: (x["source"], -x["damage"]))
    else:
        filtered.sort(key=lambda x: (x["last_seen_at"], x["damage"]), reverse=True)

    ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
    telemetry = ow.get_telemetry() if ow is not None else {
        "worker_status": "Активен" if saved_criteria["enabled"] else "Выключен",
        "last_run_ts": 0,
        "last_error": "",
        "last_sent_player": None,
        "cooldown_until_ts": 0,
        "skip_stats": skip_stats,
    }
    if not telemetry.get("skip_stats"):
        telemetry["skip_stats"] = skip_stats

    from core.database import get_obshak_coverage_stats
    ob_cov = await get_obshak_coverage_stats(account_id=account_id, engine=engine)
    ob_cov["in_progress"] = bool(telemetry.get("enrichment_in_progress", False))

    return {
        "success": True,
        "server_now_ts": round(now_ts, 3),
        "players": filtered[:limit],
        "total": len(filtered),
        "filtered_total": len(filtered),
        "total_candidates": len(dedup),
        "source_counts": source_counts,
        "obshak_coverage": ob_cov,
        "sent_24h": sent_24h,
        "daily_limit": daily_limit,
        "matched_count": matched_count,
        "criteria": saved_criteria,
        "outreach_status": telemetry,
        **telemetry,
        "auto_invite": {
            "enabled": bool(saved_criteria["enabled"]),
            "sentLast24h": sent_24h,
            "dailyLimit": daily_limit,
        },
    }


async def _build_outreach_status_payload(account_id: int = 1) -> Dict[str, Any]:
    from client.http_client import get_game_now_ts
    from core.database import (
        DEFAULT_OUTREACH_SOURCES,
        count_outreach_sent_last_24h,
        get_outreach_excluded_ids,
        normalize_outreach_criteria,
        normalize_outreach_source,
    )
    from core.models import FriendStats, TrackedCandidate
    from workers.friend_outreach_worker import filter_outreach_candidates

    now_ts = get_game_now_ts()
    engine = get_runtime(account_id).db_engine
    if not engine:
        crit = normalize_outreach_criteria()
        return {
            "success": True,
            "server_now_ts": round(now_ts, 3),
            "sent_24h": 0,
            "daily_limit": crit["daily_limit"],
            "matched_count": 0,
            "total_candidates": 0,
            "source_counts": {k: 0 for k in DEFAULT_OUTREACH_SOURCES},
            "criteria": crit,
            "worker_status": "БД недоступна",
            "last_run_ts": 0,
            "last_error": "",
            "last_sent_player": None,
            "skip_stats": {},
        }

    cfg = await get_or_create_config(account_id, engine)
    criteria = normalize_outreach_criteria(getattr(cfg, "outreach_criteria", None), cfg=cfg)
    sent_24h = await count_outreach_sent_last_24h(account_id, now_ts=now_ts, engine=engine)
    excluded_ids = await get_outreach_excluded_ids(account_id, engine=engine)

    async with get_session(engine) as session:
        source_counts, _ = await _get_candidate_source_counts(session, normalize_outreach_source)
        all_rows = (
            await session.execute(
                select(TrackedCandidate).options(
                    load_only(
                        TrackedCandidate.user_id,
                        TrackedCandidate.nickname,
                        TrackedCandidate.authority,
                        TrackedCandidate.poison_damage,
                        TrackedCandidate.total_damage,
                        TrackedCandidate.source,
                        TrackedCandidate.has_obshak,
                        TrackedCandidate.obshak_type,
                        TrackedCandidate.last_seen_at,
                    )
                )
            )
        ).scalars().all()
        f_rows = (
            await session.execute(
                select(FriendStats.user_id).where(
                    FriendStats.account_id == account_id,
                    FriendStats.is_current_friend == True,
                )
            )
        ).scalars().all()
        friend_ids = {int(uid) for uid in f_rows if uid is not None}

    matched, skip_stats = filter_outreach_candidates(
        all_rows, criteria=criteria, excluded_ids=excluded_ids, friend_ids=friend_ids
    )
    ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
    telemetry = ow.get_telemetry() if ow is not None else {
        "worker_status": "Активен" if criteria["enabled"] else "Выключен",
        "last_run_ts": 0,
        "last_error": "",
        "last_sent_player": None,
        "cooldown_until_ts": 0,
        "skip_stats": skip_stats,
    }
    if not telemetry.get("skip_stats"):
        telemetry["skip_stats"] = skip_stats

    from core.database import get_obshak_coverage_stats
    ob_cov = await get_obshak_coverage_stats(account_id=account_id, engine=engine)
    ob_cov["in_progress"] = bool(telemetry.get("enrichment_in_progress", False))

    return {
        "success": True,
        "server_now_ts": round(now_ts, 3),
        "sent_24h": sent_24h,
        "daily_limit": criteria["daily_limit"],
        "matched_count": len(matched),
        "total_candidates": len(all_rows),
        "source_counts": source_counts,
        "obshak_coverage": ob_cov,
        "criteria": criteria,
        **telemetry,
    }


@router.get("/outreach/status")
async def get_outreach_status(account_id: int = 1) -> Dict[str, Any]:
    """Текущий статус, критерии и телеметрия воркера авто-рассылки заявок в друзья."""
    return await _build_outreach_status_payload(account_id=account_id)


@router.patch("/outreach/criteria")
async def patch_outreach_criteria(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Валидация и сохранение критериев авто-рассылки + немедленный пересчет matched_count."""
    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    from core.database import normalize_outreach_criteria

    async with get_session(engine) as session:
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == account_id))).scalar_one_or_none()
        if not cfg:
            cfg = BotConfig(account_id=account_id)
            session.add(cfg)

        merged_raw = dict(getattr(cfg, "outreach_criteria", None) or {})
        for k, v in (payload or {}).items():
            if v is not None:
                merged_raw[k] = v

        criteria = normalize_outreach_criteria(merged_raw, cfg=cfg)
        cfg.outreach_criteria = criteria
        cfg.auto_friend_outreach = bool(criteria["enabled"])
        cfg.friend_outreach_daily_limit = int(criteria["daily_limit"])
        cfg.friend_outreach_min_damage = int(criteria["min_damage"])
        cfg.friend_outreach_max_damage = int(criteria["max_damage"])
        cfg.updated_at = datetime.utcnow()
        await session.commit()

    out_payload = await _build_outreach_status_payload(account_id=account_id)
    hub = _get_hub(account_id)
    hub.update_slice(account_id, "outreach", out_payload, source_tag=_hub_source_tag(account_id))
    hub.emit_change(account_id, ["outreach", "config"], patch={"outreach": out_payload}, reason="outreach_criteria_update")

    if criteria["enabled"] and not getattr(cfg, "is_paused", False):
        ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
        if ow is not None:
            asyncio.create_task(ow.run_cycle())

    return out_payload


@router.post("/outreach/run-now")
async def run_outreach_now(account_id: int = 1) -> Dict[str, Any]:
    """Ручной запуск одного безопасного цикла FriendOutreachWorker."""
    ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
    if ow is None:
        from workers.friend_outreach_worker import FriendOutreachWorker
        if not get_runtime(account_id).social_api:
            raise HTTPException(status_code=503, detail="SocialAPI not available")
        ow = FriendOutreachWorker(
            account_id=account_id,
            social_api=get_runtime(account_id).social_api,
            player_api=get_runtime(account_id).player_api,
            raids_api=_raids_api,
            db_engine=get_runtime(account_id).db_engine,
            state_hub=_get_hub(account_id),
            enable_jitter=False,
        )
        get_runtime(account_id).friend_outreach_worker = ow

    res = await ow.run_cycle(manual=True)
    return res


@router.get("/raids")
async def get_raids_overview(account_id: int = 1) -> Dict[str, Any]:
    """Получение списка активных рейдов из кэшированных постов TG-каналов (без внешнего ProPrisonBot)."""
    tg_raids = []
    engine = get_runtime(account_id).db_engine
    if engine:
        try:
            async with get_session(engine) as session:
                from datetime import timedelta
                cutoff = datetime.utcnow() - timedelta(hours=72)
                stmt = (
                    select(CachedRaidPost)
                    .where(
                        CachedRaidPost.account_id == account_id,
                        CachedRaidPost.created_at >= cutoff,
                    )
                    .order_by(CachedRaidPost.created_at.desc())
                    .limit(20)
                )
                posts = (await session.execute(stmt)).scalars().all()
                for p in posts:
                    tg_raids.append({
                        "id": p.id,
                        "channelUsername": p.channel_username,
                        "messageId": p.message_id,
                        "title": p.title,
                        "postDate": p.post_date.isoformat() if p.post_date else None,
                        "rawPreview": p.raw_preview,
                        "participants": p.participants or [],
                        "createdAt": p.created_at.isoformat() if p.created_at else None,
                    })
        except Exception as e:
            logger.warning(f"Ошибка получения CachedRaidPost: {e}")

    return {
        "success": True,
        "sourceStatus": "ok",
        "isPaywalled": False,
        "raids": [],
        "telegramRaids": tg_raids,
        "tgScanCooldownSec": _raids_api.rate_guard.can_scan_tg()[1],
    }


@router.get("/raids/active-players")
async def get_active_players(
    source: str = Query("all"),
    minDamage: int = Query(0),
    maxDamage: int = Query(0),
    minAuthority: int = Query(0),
    maxAuthority: int = Query(0),
    tier: Optional[str] = Query(None),
    limit: int = Query(50),
    excludeFriends: bool = Query(False),
    account_id: int = 1,
    force: bool = Query(False),
) -> Dict[str, Any]:
    """Получение активных дамагеров из локальной БД и официального топа с детектором активности за 24ч."""
    social_api = get_runtime(account_id).social_api
    player_api = get_runtime(account_id).player_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    is_default_radar = (
        source == "all" and minDamage == 0 and maxDamage == 0
        and minAuthority == 0 and maxAuthority == 0 and tier is None
        and not excludeFriends and limit == 50
    )
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if is_default_radar and not force:
        warm = hub.get_slice(account_id, "radar", max_age_seconds=180.0, source_tag=tag)
        if warm is not None:
            return warm.data

    async def _fetch_my_uid():
        if not player_api:
            return None
        try:
            my_info = await player_api.get_me()
            return my_info.get("id") or my_info.get("userId")
        except Exception:
            return None

    async def _fetch_friends():
        f_ids = set()
        try:
            friends_res = await social_api.get_friends_list()
            raw_friends = friends_res if isinstance(friends_res, list) else friends_res.get("friends", []) if isinstance(friends_res, dict) else []
            for f in raw_friends:
                f_id = f.get("userId") or f.get("id")
                if f_id:
                    f_ids.add(int(f_id))
        except Exception:
            pass
        return f_ids

    async def _fetch_sent_ids():
        s_ids = set()
        if get_runtime(account_id).db_engine:
            try:
                async with get_session(get_runtime(account_id).db_engine) as session:
                    result = await session.execute(
                        select(SentFriendRequest.target_user_id).where(SentFriendRequest.account_id == account_id)
                    )
                    for row in result.scalars().all():
                        s_ids.add(int(row))
            except Exception:
                pass
        return s_ids

    my_uid, friend_ids, sent_ids = await asyncio.gather(_fetch_my_uid(), _fetch_friends(), _fetch_sent_ids())

    players = await _raids_api.get_active_players_radar(
        social_api=social_api,
        player_api=player_api,
        db_engine=get_runtime(account_id).db_engine,
        account_id=account_id,
        current_user_id=my_uid,
        friend_ids=friend_ids,
        sent_user_ids=sent_ids,
        source=source,
        min_damage=minDamage,
        max_damage=maxDamage,
        limit=limit,
        exclude_friends=excludeFriends,
        tier=tier,
        min_authority=minAuthority,
        max_authority=maxAuthority,
    )
    for p in players:
        if p.get("photoUrl"):
            p["photoUrl"] = _proxy_asset_url(str(p["photoUrl"]))

    cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine)
    safety = await _raids_api.rate_guard.get_safety_status(
        account_id=account_id,
        daily_limit=getattr(cfg, "friend_outreach_daily_limit", 100),
        db_engine=get_runtime(account_id).db_engine,
    )

    payload = {
        "success": True,
        "total": len(players),
        "players": players,
        "safety": safety,
    }
    if is_default_radar:
        hub.update_slice(account_id, "radar", payload, source_tag=tag)
    return payload


@router.post("/raids/scan-guilds")
async def scan_guilds_endpoint(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручной запуск сканера активных бригад (до 8 шт.) с серверным кулдауном 300с."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    force = bool(payload.get("force", False))
    max_guilds = int(payload.get("maxGuilds", 8))
    cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine) if get_runtime(account_id).db_engine else None
    tier = str(payload.get("tier") or getattr(cfg, "friends_parser_tier", "accessible") or "accessible")
    min_auth = int(payload.get("minAuthority") if payload.get("minAuthority") is not None else (getattr(cfg, "friends_parser_min_authority", 0) or 0))
    max_auth = int(payload.get("maxAuthority") if payload.get("maxAuthority") is not None else (getattr(cfg, "friends_parser_max_authority", 0) or 0))

    res = await _raids_api.scan_active_guilds(
        social_api=social_api,
        db_engine=get_runtime(account_id).db_engine,
        account_id=account_id,
        max_guilds=max_guilds,
        delay_range=(1.5, 3.0),
        force=force,
        tier=tier,
        min_authority=min_auth,
        max_authority=max_auth,
    )
    return res


@router.post("/raids/scan-channels")
async def scan_channels_endpoint(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Read-Only проверка публичных Telegram-каналов на наличие постов с рейдами."""
    channels = payload.get("channels")
    if channels is None:
        cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine)
        channels = getattr(cfg, "raid_tg_channels", []) or RaidChannelScanner.DEFAULT_RECOMMENDED_CHANNELS

    force = bool(payload.get("force", False))
    scanner = RaidChannelScanner()
    res = await scanner.scan_channels(
        channels=channels,
        db_engine=get_runtime(account_id).db_engine,
        raids_api=_raids_api,
        account_id=account_id,
        force=force,
    )
    ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
    if ow is not None and hasattr(ow, "wake_enrichment"):
        ow.wake_enrichment(batch_size=25)
    return res


@router.get("/raids/safety-status")
async def get_safety_status_endpoint(account_id: int = 1) -> Dict[str, Any]:
    """Получение статуса лимитов набора друзей и предохранителя Circuit Breaker."""
    cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine)
    safety = await _raids_api.rate_guard.get_safety_status(
        account_id=account_id,
        daily_limit=getattr(cfg, "friend_outreach_daily_limit", 100),
        db_engine=get_runtime(account_id).db_engine,
    )
    return {"success": True, "safety": safety}


@router.post("/raids/parse-text")
async def parse_raid_post(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Парсинг скопированного текста рейда."""
    text_content = payload.get("text", "")
    player_api = get_runtime(account_id).player_api

    friend_ids = set()
    social_api = get_runtime(account_id).social_api
    if social_api:
        try:
            friends_res = await social_api.get_friends_list()
            raw_friends = friends_res if isinstance(friends_res, list) else friends_res.get("friends", []) if isinstance(friends_res, dict) else []
            for f in raw_friends:
                f_id = f.get("userId") or f.get("id")
                if f_id:
                    friend_ids.add(int(f_id))
        except Exception:
            pass

    sent_ids = set()
    if get_runtime(account_id).db_engine:
        async with get_session(get_runtime(account_id).db_engine) as session:
            result = await session.execute(
                select(SentFriendRequest.target_user_id).where(SentFriendRequest.account_id == account_id)
            )
            for row in result.scalars().all():
                sent_ids.add(int(row))

    my_uid = None
    if player_api:
        try:
            my_info = await player_api.get_me()
            my_uid = my_info.get("id") or my_info.get("userId")
        except Exception:
            pass

    parsed = await _raids_api.parse_raid_text(
        raw_text=text_content,
        player_api=player_api,
        friend_ids=friend_ids,
        sent_user_ids=sent_ids,
        current_user_id=my_uid,
    )
    return {"success": True, "result": parsed}


@router.post("/actions/friendship/send")
async def action_send_friend_request(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Отправка одиночной заявки в друзья с проверкой суточного лимита и Circuit Breaker."""
    to_user_id = payload.get("toUserId")
    if not to_user_id:
        raise HTTPException(status_code=400, detail="toUserId is required")

    nickname = payload.get("nickname")
    source = payload.get("source", "radar")

    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine)
    allowed, rem, reason = await _raids_api.rate_guard.can_send(
        account_id=account_id,
        daily_limit=getattr(cfg, "friend_outreach_daily_limit", 100),
        db_engine=get_runtime(account_id).db_engine,
    )
    if not allowed:
        return {
            "success": False,
            "message": reason,
            "limitReached": True,
            "userId": to_user_id,
        }

    try:
        res = await social_api.send_friend_request(int(to_user_id))
        is_ok = bool(res.get("success", True)) if isinstance(res, dict) else True
        msg = res.get("message", "Заявка отправлена") if isinstance(res, dict) else "Заявка отправлена"

        if "лимит" in msg.lower() or "limit" in msg.lower():
            _raids_api.rate_guard.record_friends_limit_reached()

        async with get_session(get_runtime(account_id).db_engine) as session:
            sent_rec = SentFriendRequest(
                account_id=account_id,
                target_user_id=int(to_user_id),
                target_nickname=nickname,
                source=source,
                status="sent" if is_ok else "failed",
            )
            session.add(sent_rec)
            await session.commit()

        if is_ok:
            _raids_api.rate_guard.record_success()

        await _log_action(account_id, "send_friend_request", f"/api/friendship/send-request?toUserId={to_user_id}", 200, is_ok, res)
        return {"success": is_ok, "message": msg, "userId": to_user_id}
    except Exception as e:
        err_str = str(e)
        if "429" in err_str:
            _raids_api.rate_guard.record_error(429)
        elif "limit" in err_str.lower() or "лимит" in err_str.lower():
            _raids_api.rate_guard.record_friends_limit_reached()
        else:
            _raids_api.rate_guard.record_error(500)
        await _log_action(account_id, "send_friend_request", f"/api/friendship/send-request?toUserId={to_user_id}", 500, False, {"error": err_str})
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/actions/friendship/send-batch")
async def action_send_friend_batch(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Безопасная пакетная отправка заявок в друзья с джиттером и защитой от лимитов."""
    user_ids = payload.get("userIds", [])
    req_max_count = int(payload.get("maxCount", 15))
    min_delay = float(payload.get("minDelay", 2.5))
    max_delay = float(payload.get("maxDelay", 4.5))
    source = payload.get("source", "radar")

    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    cfg = await get_or_create_config(account_id, get_runtime(account_id).db_engine)
    allowed, rem, reason = await _raids_api.rate_guard.can_send(
        account_id=account_id,
        daily_limit=getattr(cfg, "friend_outreach_daily_limit", 100),
        db_engine=get_runtime(account_id).db_engine,
    )
    if not allowed:
        return {
            "success": False,
            "sentCount": 0,
            "skippedCount": 0,
            "failedCount": 0,
            "limitReached": True,
            "message": reason,
            "results": [],
        }

    max_count = min(req_max_count, rem, 15)

    if not user_ids or max_count <= 0:
        return {"success": True, "sentCount": 0, "skippedCount": 0, "failedCount": 0, "limitReached": False, "results": []}

    sent_ids = set()
    async with get_session(get_runtime(account_id).db_engine) as session:
        result = await session.execute(
            select(SentFriendRequest.target_user_id).where(SentFriendRequest.account_id == account_id)
        )
        for row in result.scalars().all():
            sent_ids.add(int(row))

    friend_ids = set()
    try:
        friends_res = await social_api.get_friends_list()
        raw_friends = friends_res if isinstance(friends_res, list) else friends_res.get("friends", []) if isinstance(friends_res, dict) else []
        for f in raw_friends:
            f_id = f.get("userId") or f.get("id")
            if f_id:
                friend_ids.add(int(f_id))
    except Exception:
        pass

    results = []
    sent_count = 0
    skipped_count = 0
    failed_count = 0
    limit_reached = False

    for uid in user_ids:
        if sent_count >= max_count:
            break

        uid_int = int(uid)
        if uid_int in friend_ids or uid_int in sent_ids:
            skipped_count += 1
            results.append({"userId": uid_int, "status": "skipped", "reason": "already_friend_or_sent"})
            continue

        if sent_count > 0:
            delay = random.uniform(min_delay, max_delay)
            await asyncio.sleep(delay)

        try:
            res = await social_api.send_friend_request(uid_int)
            is_ok = bool(res.get("success", True)) if isinstance(res, dict) else True
            msg = res.get("message", "") if isinstance(res, dict) else ""

            if "лимит" in msg.lower() or "limit" in msg.lower():
                limit_reached = True
                _raids_api.rate_guard.record_friends_limit_reached()

            async with get_session(get_runtime(account_id).db_engine) as session:
                sent_rec = SentFriendRequest(
                    account_id=account_id,
                    target_user_id=uid_int,
                    source=source,
                    status="sent" if is_ok else "failed",
                )
                session.add(sent_rec)
                await session.commit()
            sent_ids.add(uid_int)

            if is_ok:
                sent_count += 1
                _raids_api.rate_guard.record_success()
                results.append({"userId": uid_int, "status": "sent", "message": msg})
            else:
                failed_count += 1
                results.append({"userId": uid_int, "status": "failed", "message": msg})

            if limit_reached:
                break
        except Exception as e:
            failed_count += 1
            err_str = str(e)
            results.append({"userId": uid_int, "status": "failed", "error": err_str})
            if "429" in err_str:
                limit_reached = True
                _raids_api.rate_guard.record_error(429)
                break
            elif "limit" in err_str.lower() or "лимит" in err_str.lower():
                limit_reached = True
                _raids_api.rate_guard.record_friends_limit_reached()
                break
            else:
                _raids_api.rate_guard.record_error(500)

    await _log_action(account_id, "send_friend_batch", "/api/friendship/send-batch", 200, True, {
        "sentCount": sent_count, "skippedCount": skipped_count, "failedCount": failed_count, "limitReached": limit_reached
    })

    return {
        "success": True,
        "sentCount": sent_count,
        "skippedCount": skipped_count,
        "failedCount": failed_count,
        "limitReached": limit_reached,
        "results": results,
    }


@router.get("/friends/summary")
async def get_friends_summary(account_id: int = 1, force: bool = Query(False)) -> Dict[str, Any]:
    """
    Возвращает сводку по друзьям: актуальное число друзей, суточную дельту (за 24ч) и конверсию по источникам.
    Кэшируется в LiveStateHub и _SingleFlightCache.
    """
    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force:
        warm = hub.get_slice(account_id, "friends", max_age_seconds=15.0, source_tag=tag)
        if warm is not None:
            return warm.data

    async def _compute_summary() -> Dict[str, Any]:
        now = datetime.utcnow()
        target_ts = now - timedelta(hours=24)

        async with get_session(engine) as session:
            # 1. Проверяем наличие снимков в БД
            snaps_count_stmt = select(func.count(FriendsCountSnapshot.id)).where(
                FriendsCountSnapshot.account_id == account_id
            )
            snaps_count = int((await session.execute(snaps_count_stmt)).scalar() or 0)

            # 2. Актуальное число друзей (при пустом FriendStats или устаревшем снимке > 15 мин синхронизируем с API)
            cur_stmt = select(func.count(FriendStats.id)).where(
                FriendStats.account_id == account_id,
                FriendStats.is_current_friend == True,
            )
            total_friends = int((await session.execute(cur_stmt)).scalar() or 0)
            latest_snap = (
                await session.execute(
                    select(FriendsCountSnapshot)
                    .where(FriendsCountSnapshot.account_id == account_id)
                    .order_by(FriendsCountSnapshot.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            need_sync = (
                total_friends == 0
                or force
                or latest_snap is None
                or (now - latest_snap.created_at).total_seconds() >= 900
            )
            if need_sync and get_runtime(account_id).social_api:
                synced_cnt = await _sync_friends_stats_to_db(account_id, engine, force=force)
                if synced_cnt > 0:
                    total_friends = synced_cnt
                    snaps_count = max(snaps_count, 1)

            if total_friends == 0 and latest_snap is not None:
                total_friends = int(latest_snap.friends_count)

            # Быстрая досинхронизация ID друзей при открытии вкладки «Кореша» (если прошло >= 60с и не срабатывал полный sync)
            social_api_inst = getattr(get_runtime(account_id), "social_api", None)
            if not need_sync and social_api_inst is not None and hasattr(social_api_inst, "get_all_friend_ids"):
                fast_sync_entry = hub.get_slice(account_id, "friends_ids_fast_sync", max_age_seconds=60.0, source_tag=tag)
                if fast_sync_entry is None:
                    try:
                        live_ids = await social_api_inst.get_all_friend_ids()
                        if isinstance(live_ids, (set, list)) and live_ids:
                            live_int_ids = {int(x) for x in live_ids if x is not None}
                            hub.update_slice(account_id, "friends_ids_fast_sync", {"count": len(live_int_ids)}, source_tag=tag)
                            if live_int_ids:
                                await reconcile_friend_requests_with_friends(
                                    account_id=account_id,
                                    friend_ids=live_int_ids,
                                    engine=engine,
                                )
                    except Exception as fs_err:
                        logger.debug("Fast friend IDs reconcile in get_friends_summary skipped: %s", fs_err)

            # 3. Поиск снимка за 24ч
            snap_24h_stmt = select(FriendsCountSnapshot).where(
                FriendsCountSnapshot.account_id == account_id,
                FriendsCountSnapshot.created_at <= target_ts,
            ).order_by(FriendsCountSnapshot.created_at.desc()).limit(1)
            snap_24h = (await session.execute(snap_24h_stmt)).scalar_one_or_none()

            has_24h_history = True
            if snap_24h:
                baseline_count = snap_24h.friends_count
                baseline_at = snap_24h.created_at.isoformat() + "Z"
            else:
                # Если истории за 24ч еще нет, берем самый ранний доступный снимок
                earliest_snap_stmt = select(FriendsCountSnapshot).where(
                    FriendsCountSnapshot.account_id == account_id
                ).order_by(FriendsCountSnapshot.created_at.asc()).limit(1)
                earliest_snap = (await session.execute(earliest_snap_stmt)).scalar_one_or_none()
                if earliest_snap:
                    baseline_count = earliest_snap.friends_count
                    baseline_at = earliest_snap.created_at.isoformat() + "Z"
                    has_24h_history = False
                else:
                    baseline_count = total_friends
                    baseline_at = now.isoformat() + "Z"
                    has_24h_history = False

            delta_24h = total_friends - baseline_count

            # 3. Кросс-модульная сверка заявок с текущими друзьями и аналитика конверсии
            from client.http_client import get_game_now_ts
            from core.database import get_friends_source_analytics, reconcile_friend_requests_with_friends

            stats_stmt = select(FriendStats.user_id, FriendStats.total_damage_to_my_bosses, FriendStats.is_current_friend).where(
                FriendStats.account_id == account_id
            )
            stats_rows = (await session.execute(stats_stmt)).all()
            current_friend_ids = {int(r[0]) for r in stats_rows if r[0] is not None and bool(r[2])}
            stat_dmg_map = {int(r[0]): int(r[1] or 0) for r in stats_rows if r[0] is not None}

        if current_friend_ids:
            await reconcile_friend_requests_with_friends(
                account_id=account_id,
                friend_ids=current_friend_ids,
                damage_by_friend=stat_dmg_map,
                engine=engine,
            )

        conversion_by_source = await get_friends_source_analytics(account_id=account_id, engine=engine)

        return {
            "totalFriends": total_friends,
            "friendsCount": total_friends,
            "delta24h": delta_24h,
            "baselineCount": baseline_count,
            "baselineAt": baseline_at,
            "snapshotAt": baseline_at,
            "has24hHistory": has_24h_history,
            "conversionBySource": conversion_by_source,
            "server_now_ts": round(get_game_now_ts(), 3),
        }

    if force:
        summary_payload = await _compute_summary()
    else:
        summary_payload = await _flight_cache.get_or_set(f"friends_summary:{account_id}", 10.0, _compute_summary)
    hub.update_slice(account_id, "friends", summary_payload, source_tag=tag)
    return summary_payload


_FRIENDS_STATS_SYNC_LOCKS: Dict[int, asyncio.Lock] = {}


def _get_friends_stats_sync_lock(account_id: int) -> asyncio.Lock:
    aid = int(account_id)
    lock = _FRIENDS_STATS_SYNC_LOCKS.get(aid)
    if lock is None:
        lock = asyncio.Lock()
        _FRIENDS_STATS_SYNC_LOCKS[aid] = lock
    return lock


async def _sync_friends_stats_to_db(account_id: int, engine: Any, force: bool = False) -> int:
    async with _get_friends_stats_sync_lock(account_id):
        return await _sync_friends_stats_to_db_locked(account_id, engine, force=force)


async def _sync_friends_stats_to_db_locked(account_id: int, engine: Any, force: bool = False) -> int:
    """
    Синхронизирует актуальный список друзей (профили + ID), урон по боссам и статус отправленных заявок
    в таблицы FriendStats, BossFriendDamageLog, FriendsCountSnapshot и SentFriendRequest.
    """
    social_api = get_runtime(account_id).social_api
    if not social_api:
        return 0

    now = datetime.utcnow()
    profiles_by_id: Dict[int, Dict[str, Any]] = {}
    current_friend_ids: set = set()

    try:
        if hasattr(social_api, "get_all_friend_profiles"):
            raw_profiles = await social_api.get_all_friend_profiles()
            if isinstance(raw_profiles, list):
                if raw_profiles and engine is not None:
                    try:
                        from core.db.social_repo import bulk_upsert_tracked_candidates
                        await bulk_upsert_tracked_candidates(
                            raw_profiles,
                            source="friends_harvest",
                            engine=engine,
                        )
                    except Exception:
                        pass
                for p in raw_profiles:
                    if isinstance(p, dict) and p.get("userId") is not None:
                        try:
                            uid_int = int(p["userId"])
                            current_friend_ids.add(uid_int)
                            profiles_by_id[uid_int] = p
                        except (ValueError, TypeError):
                            pass
    except Exception as e:
        logger.debug("Sync friend profiles error: %s", e)

    try:
        if hasattr(social_api, "get_all_friend_ids"):
            ids_res = await social_api.get_all_friend_ids()
            if isinstance(ids_res, (set, list)):
                for uid in ids_res:
                    try:
                        current_friend_ids.add(int(uid))
                    except (ValueError, TypeError):
                        pass
    except Exception as e:
        logger.debug("Sync friend ids error: %s", e)

    # Подтягиваем живой урон друзей по текущему боссу (если доступно)
    boss_dmg_map: Dict[int, Dict[str, Any]] = {}
    boss_sess_id: Optional[str] = None
    if get_runtime(account_id).boss_api and hasattr(get_runtime(account_id).boss_api, "get_friend_damage"):
        try:
            fd_res = await get_runtime(account_id).boss_api.get_friend_damage()
            if isinstance(fd_res, dict):
                boss_sess_id = str(fd_res.get("sessionId") or "") or None
                items = fd_res.get("items") or fd_res.get("damage") or []
            elif isinstance(fd_res, list):
                items = fd_res
            else:
                items = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                uid = it.get("userId") or it.get("id")
                dmg = int(it.get("damage") or it.get("totalDamage") or it.get("recordedDamage") or 0)
                if uid and dmg > 0:
                    try:
                        boss_dmg_map[int(uid)] = {
                            "damage": dmg,
                            "nickname": it.get("nickname") or it.get("name"),
                            "photoUrl": it.get("photoUrl") or it.get("avatarUrl"),
                        }
                    except (ValueError, TypeError):
                        pass
        except Exception as e:
            logger.debug("Sync boss friend damage error: %s", e)

    if not current_friend_ids and not boss_dmg_map:
        return 0

    from client.api.social import calculate_level_from_authority

    async with get_session(engine) as session:
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.exc import IntegrityError

        existing_stats = (
            await session.execute(select(FriendStats).where(FriendStats.account_id == account_id))
        ).scalars().all()
        stats_map = {s.user_id: s for s in existing_stats}
        new_friend_rows: List[Dict[str, Any]] = []

        for uid in current_friend_ids:
            p = profiles_by_id.get(uid, {})
            b_info = boss_dmg_map.get(uid, {})
            nick = p.get("nickname") or p.get("name") or b_info.get("nickname")
            photo = p.get("photoUrl") or p.get("avatarUrl") or p.get("photo") or b_info.get("photoUrl")
            auth = int(p.get("authority") or 0)
            lvl = int(p.get("level") or p.get("lvl") or 0)
            if lvl == 0 and auth > 0:
                lvl = calculate_level_from_authority(auth)

            if uid in stats_map:
                fs = stats_map[uid]
                fs.is_current_friend = True
                if nick:
                    fs.nickname = nick
                if photo:
                    fs.photo_url = photo
                if lvl > 0:
                    fs.level = lvl
                if auth > 0:
                    if auth > (fs.authority or 0):
                        fs.last_active_at = now
                        fs.prev_authority = fs.authority or 0
                    fs.authority = auth
                fs.updated_at = now
            else:
                new_friend_rows.append({
                    "account_id": account_id,
                    "user_id": uid,
                    "nickname": nick or f"Кореш {uid}",
                    "photo_url": photo,
                    "level": lvl,
                    "authority": auth,
                    "prev_authority": auth,
                    "total_damage_to_my_bosses": 0,
                    "boss_hits_count": 0,
                    "last_active_at": now,
                    "is_whitelisted": False,
                    "is_current_friend": True,
                    "first_seen_at": now,
                    "updated_at": now,
                })

        if new_friend_rows:
            for i in range(0, len(new_friend_rows), 200):
                chunk = new_friend_rows[i : i + 200]
                stmt_fs = (
                    pg_insert(FriendStats)
                    .values(chunk)
                    .on_conflict_do_nothing(index_elements=["account_id", "user_id"])
                )
                await session.execute(stmt_fs)
            refreshed = (
                await session.execute(select(FriendStats).where(FriendStats.account_id == account_id))
            ).scalars().all()
            stats_map = {s.user_id: s for s in refreshed}

        if current_friend_ids:
            for uid, fs in stats_map.items():
                if uid not in current_friend_ids and fs.is_current_friend:
                    fs.is_current_friend = False
                    fs.updated_at = now

        # Урон по текущему боссу в BossFriendDamageLog + FriendStats
        if boss_dmg_map and boss_sess_id:
            for uid, b_info in boss_dmg_map.items():
                cur_dmg = b_info["damage"]
                log_entry = (
                    await session.execute(
                        select(BossFriendDamageLog).where(
                            BossFriendDamageLog.account_id == account_id,
                            BossFriendDamageLog.boss_session_id == boss_sess_id,
                            BossFriendDamageLog.user_id == uid,
                        )
                    )
                ).scalar_one_or_none()
                delta = 0
                is_new_hit = False
                if not log_entry:
                    is_new_hit = True
                    delta = cur_dmg
                    session.add(
                        BossFriendDamageLog(
                            account_id=account_id,
                            boss_session_id=boss_sess_id,
                            user_id=uid,
                            recorded_damage=cur_dmg,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                else:
                    delta = max(0, cur_dmg - int(log_entry.recorded_damage or 0))
                    if delta > 0:
                        log_entry.recorded_damage = cur_dmg
                        log_entry.updated_at = now
                fs = stats_map.get(uid)
                if fs:
                    if is_new_hit:
                        fs.boss_hits_count = int(fs.boss_hits_count or 0) + 1
                    if delta > 0:
                        fs.total_damage_to_my_bosses = int(fs.total_damage_to_my_bosses or 0) + delta
                        fs.last_boss_hit_at = now
                        fs.last_active_at = now

        # Сверка SentFriendRequest(status="sent")
        if current_friend_ids:
            pending_reqs = (
                await session.execute(
                    select(SentFriendRequest).where(
                        SentFriendRequest.account_id == account_id,
                        SentFriendRequest.status == "sent",
                    )
                )
            ).scalars().all()
            for req in pending_reqs:
                if req.target_user_id in current_friend_ids:
                    req.status = "accepted"
                    req.resolved_at = now
                elif req.created_at and (now - req.created_at).total_seconds() > 72 * 3600:
                    req.status = "ignored"
                    req.resolved_at = now

        # Снимок количества друзей
        total_now = len(current_friend_ids)
        if total_now > 0:
            last_snap = (
                await session.execute(
                    select(FriendsCountSnapshot)
                    .where(FriendsCountSnapshot.account_id == account_id)
                    .order_by(FriendsCountSnapshot.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if last_snap is None or last_snap.friends_count != total_now or (now - last_snap.created_at).total_seconds() >= 900:
                session.add(FriendsCountSnapshot(account_id=account_id, friends_count=total_now, created_at=now))

        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            logger.debug("Concurrent IntegrityError resolved gracefully in _sync_friends_stats_to_db (account_id=%s)", account_id)
    return len(current_friend_ids)


@router.get("/friends/stats")
@router.get("/friends/audit")
async def get_friends_stats(
    sort: str = Query("damage_7d"),
    sort_by: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=1000),
    account_id: int = 1,
    force: bool = Query(False),
) -> Dict[str, Any]:
    """
    Выгрузка списка друзей с боевой статистикой, уроном за 7 дней, средним уроном,
    процентом участия в боях и категоризацией для безопасной чистки.
    """
    from client.http_client import get_game_now_ts

    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    eff_sort = str(sort_by or sort or "damage_7d").strip().lower()
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    if not force and eff_sort == "damage_7d" and limit == 500:
        warm = hub.get_slice(account_id, "friends_stats", max_age_seconds=15.0, source_tag=tag)
        if warm is not None:
            return warm.data

    now = datetime.utcnow()
    week_ago = now - timedelta(days=7)
    cfg = await get_or_create_config(account_id, engine)
    grace_days = int(getattr(cfg, "friend_cleanup_inactive_days", 14) or 14)

    async with get_session(engine) as session:
        cur_cnt = int(
            (
                await session.execute(
                    select(func.count(FriendStats.id)).where(
                        FriendStats.account_id == account_id,
                        FriendStats.is_current_friend == True,
                    )
                )
            ).scalar()
            or 0
        )

    if (cur_cnt == 0 or force) and get_runtime(account_id).social_api:
        await _sync_friends_stats_to_db(account_id, engine, force=force)

    async with get_session(engine) as session:
        stmt = select(FriendStats).where(
            FriendStats.account_id == account_id,
            FriendStats.is_current_friend == True,
        )
        friends = (await session.execute(stmt)).scalars().all()

        tracked_battles = int(
            (
                await session.execute(
                    select(func.count(func.distinct(BossFriendDamageLog.boss_session_id))).where(
                        BossFriendDamageLog.account_id == account_id,
                        BossFriendDamageLog.recorded_damage > 0,
                    )
                )
            ).scalar()
            or 0
        )

        dmg_7d_stmt = (
            select(BossFriendDamageLog.user_id, func.sum(BossFriendDamageLog.recorded_damage))
            .where(
                BossFriendDamageLog.account_id == account_id,
                BossFriendDamageLog.updated_at >= week_ago,
                BossFriendDamageLog.recorded_damage > 0,
            )
            .group_by(BossFriendDamageLog.user_id)
        )
        dmg_7d_rows = (await session.execute(dmg_7d_stmt)).all()
        dmg_7d_map = {row[0]: int(row[1] or 0) for row in dmg_7d_rows}

        summary_counts = {
            "total": len(friends),
            "active": 0,
            "low_damage": 0,
            "newbie_protected": 0,
            "whitelisted": 0,
            "candidates": 0,
            "tracked_battles": tracked_battles,
            "grace_days": grace_days,
            "updated_at": now.isoformat() + "Z",
        }

        results = []
        for f in friends:
            d7 = dmg_7d_map.get(f.user_id, 0)
            tot_dmg = int(f.total_damage_to_my_bosses or 0)
            hits_cnt = int(f.boss_hits_count or 0)
            avg_dmg = round(tot_dmg / hits_cnt) if hits_cnt > 0 else 0
            conv_pct = round(min(100.0, (hits_cnt / tracked_battles) * 100.0), 1) if tracked_battles > 0 else 0.0
            wep_power = (f.poison_damage or 0) + (f.gunshot_damage or 0) + (f.knife_damage or 0)
            days_inactive = (now - f.last_active_at).days if f.last_active_at else 0
            days_added = (now - f.first_seen_at).days if f.first_seen_at else 0

            if f.is_whitelisted:
                f_status = "whitelisted"
                f_reason = "В белом списке — защищён от чистки"
                summary_counts["whitelisted"] += 1
            elif f.first_seen_at and days_added < grace_days and tot_dmg <= 0:
                f_status = "newbie_protected"
                f_reason = f"Новичок (в друзьях {days_added} дн., защита {grace_days} дн.)"
                summary_counts["newbie_protected"] += 1
            elif tot_dmg > 0 or d7 > 0:
                if hits_cnt <= 1 and tot_dmg < 10000:
                    f_status = "low_damage"
                    f_reason = f"Слабый урон: {tot_dmg} за {hits_cnt} бой"
                    summary_counts["low_damage"] += 1
                else:
                    f_status = "active"
                    f_reason = f"Активный: бьёт боссов ({hits_cnt} боёв, {conv_pct}% конв.)"
                    summary_counts["active"] += 1
            else:
                f_status = "candidate"
                f_reason = "0 урона по вашим боссам"
                summary_counts["candidates"] += 1

            results.append({
                "userId": f.user_id,
                "nickname": f.nickname or f"Кореш {f.user_id}",
                "photoUrl": f.photo_url,
                "level": f.level,
                "authority": f.authority,
                "biceps": f.biceps,
                "talents": f.talents,
                "weaponPower": wep_power,
                "poisonDamage": f.poison_damage,
                "gunshotDamage": f.gunshot_damage,
                "knifeDamage": f.knife_damage,
                "damage7d": d7,
                "totalDamageToMyBosses": tot_dmg,
                "avgDamage": avg_dmg,
                "bossHitsCount": hits_cnt,
                "conversionPct": conv_pct,
                "lastBossHitAt": f.last_boss_hit_at.isoformat() + "Z" if f.last_boss_hit_at else None,
                "lastActiveAt": f.last_active_at.isoformat() + "Z" if f.last_active_at else None,
                "daysInactive": days_inactive,
                "daysSinceAdded": days_added,
                "isWhitelisted": f.is_whitelisted,
                "status": f_status,
                "statusReason": f_reason,
            })

        if eff_sort == "candidates_first":
            order_map = {"candidate": 0, "low_damage": 1, "newbie_protected": 2, "active": 3, "whitelisted": 4}
            results.sort(key=lambda x: (order_map.get(x["status"], 9), x["totalDamageToMyBosses"], -x["daysInactive"]))
        elif eff_sort in ("conversion_desc", "usefulness_desc"):
            results.sort(key=lambda x: (x["conversionPct"], x["totalDamageToMyBosses"], x["bossHitsCount"]), reverse=True)
        elif eff_sort in ("conversion_asc", "usefulness_asc"):
            results.sort(key=lambda x: (x["conversionPct"], x["totalDamageToMyBosses"], -x["daysInactive"]))
        elif eff_sort == "total_damage":
            results.sort(key=lambda x: (x["totalDamageToMyBosses"], x["damage7d"]), reverse=True)
        elif eff_sort == "avg_damage":
            results.sort(key=lambda x: (x["avgDamage"], x["totalDamageToMyBosses"]), reverse=True)
        elif eff_sort == "hits":
            results.sort(key=lambda x: (x["bossHitsCount"], x["totalDamageToMyBosses"]), reverse=True)
        elif eff_sort == "authority":
            results.sort(key=lambda x: (x["authority"], x["level"]), reverse=True)
        elif eff_sort in ("inactive", "inactive_days"):
            results.sort(key=lambda x: x["daysInactive"], reverse=True)
        else:
            results.sort(key=lambda x: (x["damage7d"], x["totalDamageToMyBosses"]), reverse=True)

        payload = {
            "success": True,
            "total": len(results),
            "sortBy": eff_sort,
            "summary": summary_counts,
            "friends": results[:limit],
            "server_now_ts": round(get_game_now_ts(), 3),
        }
        if eff_sort == "damage_7d" and limit == 500:
            hub.update_slice(account_id, "friends_stats", payload, source_tag=tag)
        return payload


@router.post("/friends/whitelist")
async def toggle_friend_whitelist(
    payload: Dict[str, Any] = Body(...),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Добавление/удаление друга из белого списка (защита от авто-кика)."""
    user_id = payload.get("userId")
    if user_id is None:
        raise HTTPException(status_code=400, detail="userId is required")
    whitelisted = bool(payload.get("whitelisted", True))

    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    async with get_session(engine) as session:
        stmt = select(FriendStats).where(
            FriendStats.account_id == account_id,
            FriendStats.user_id == int(user_id),
        )
        fs = (await session.execute(stmt)).scalar_one_or_none()
        if fs:
            fs.is_whitelisted = whitelisted
            fs.updated_at = datetime.utcnow()
        else:
            fs = FriendStats(
                account_id=account_id,
                user_id=int(user_id),
                is_whitelisted=whitelisted,
                is_current_friend=True,
            )
            session.add(fs)
        await session.commit()

    return {
        "success": True,
        "userId": int(user_id),
        "isWhitelisted": whitelisted,
    }


@router.get("/friends/cleanup/preview")
async def preview_friends_cleanup(account_id: int = 1) -> Dict[str, Any]:
    """
    Предпросмотр кандидатов на удаление по текущим правилам BotConfig.
    """
    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    cfg = await get_or_create_config(account_id, engine)
    inactive_days = getattr(cfg, "friend_cleanup_inactive_days", 14) or 14
    daily_limit = min(getattr(cfg, "friend_cleanup_daily_limit", 5) or 5, 15)

    now = datetime.utcnow()
    day_ago = now - timedelta(hours=24)
    week_ago = now - timedelta(days=7)

    async with get_session(engine) as session:
        action_stmt = select(ActionLog).where(
            ActionLog.account_id == account_id,
            ActionLog.action_type == "friend_remove",
            ActionLog.created_at >= day_ago,
            ActionLog.success == True,
        )
        removed_24h = len((await session.execute(action_stmt)).scalars().all())
        remaining_budget = max(0, daily_limit - removed_24h)

        stmt = select(FriendStats).where(
            FriendStats.account_id == account_id,
            FriendStats.is_current_friend == True,
            FriendStats.is_whitelisted == False,
            FriendStats.total_damage_to_my_bosses <= 0,
        )
        all_candidates = (await session.execute(stmt)).scalars().all()

        eligible = []
        for cand in all_candidates:
            if cand.first_seen_at and (now - cand.first_seen_at).days < inactive_days:
                continue
            if cand.last_active_at and (now - cand.last_active_at).days < inactive_days:
                continue

            dmg_stmt = select(BossFriendDamageLog).where(
                BossFriendDamageLog.account_id == account_id,
                BossFriendDamageLog.user_id == cand.user_id,
                BossFriendDamageLog.updated_at >= week_ago,
                BossFriendDamageLog.recorded_damage > 0,
            )
            recent_logs = (await session.execute(dmg_stmt)).scalars().all()
            if recent_logs:
                continue

            days_inactive = (now - cand.last_active_at).days if cand.last_active_at else 0
            days_added = (now - cand.first_seen_at).days if cand.first_seen_at else 0
            wep_power = (cand.poison_damage or 0) + (cand.gunshot_damage or 0) + (cand.knife_damage or 0)

            eligible.append({
                "userId": cand.user_id,
                "nickname": cand.nickname or f"Кореш {cand.user_id}",
                "photoUrl": cand.photo_url,
                "daysInactive": days_inactive,
                "daysSinceAdded": days_added,
                "totalDamageToMyBosses": cand.total_damage_to_my_bosses,
                "weaponPower": wep_power,
                "_sort_key": (
                    cand.total_damage_to_my_bosses or 0,
                    wep_power,
                    cand.last_active_at or datetime.min,
                )
            })

        eligible.sort(key=lambda x: x["_sort_key"])
        for e in eligible:
            del e["_sort_key"]

    return {
        "success": True,
        "totalEligible": len(eligible),
        "dailyLimit": daily_limit,
        "removedLast24h": removed_24h,
        "remainingDailyLimit": remaining_budget,
        "candidates": eligible,
    }


@router.post("/friends/cleanup/run")
async def run_friends_cleanup(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручной запуск чистки неактивных друзей."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    cfg = await get_or_create_config(account_id, engine)
    user_ids = payload.get("userIds")

    from workers.social_worker import SocialWorker
    worker = get_runtime(account_id).social_worker or SocialWorker(
        account_id=account_id,
        social_api=social_api,
        db_engine=engine,
        enable_jitter=False,
    )

    removed_ids: List[int] = []
    skipped_ids: List[int] = []
    errors: List[Dict[str, Any]] = []

    if user_ids and isinstance(user_ids, list):
        now = datetime.utcnow()
        day_ago = now - timedelta(hours=24)
        daily_limit = min(getattr(cfg, "friend_cleanup_daily_limit", 5) or 5, 15)

        async with get_session(engine) as session:
            action_stmt = select(ActionLog).where(
                ActionLog.account_id == account_id,
                ActionLog.action_type == "friend_remove",
                ActionLog.created_at >= day_ago,
                ActionLog.success == True,
            )
            removed_24h = len((await session.execute(action_stmt)).scalars().all())
            budget = max(0, daily_limit - removed_24h)

        if budget <= 0:
            raise HTTPException(status_code=429, detail=f"Суточный лимит удалений ({daily_limit}) исчерпан.")

        removed_count = 0
        for uid in user_ids[:budget]:
            uid_int = int(uid)
            try:
                async with get_session(engine) as session:
                    fs = (await session.execute(
                        select(FriendStats).where(FriendStats.account_id == account_id, FriendStats.user_id == uid_int)
                    )).scalar_one_or_none()
                    if fs and fs.is_whitelisted:
                        skipped_ids.append(uid_int)
                        continue

                res = await social_api.remove_friend(uid_int)
                is_ok = bool(res.get("success", True)) if isinstance(res, dict) else True
                is_already_gone = isinstance(res, dict) and bool(res.get("remove_from_list"))
                if is_ok or is_already_gone:
                    if is_ok:
                        removed_count += 1
                        removed_ids.append(uid_int)
                    else:
                        skipped_ids.append(uid_int)
                    async with get_session(engine) as session:
                        fs_upd = (await session.execute(
                            select(FriendStats).where(FriendStats.account_id == account_id, FriendStats.user_id == uid_int)
                        )).scalar_one_or_none()
                        if fs_upd:
                            fs_upd.is_current_friend = False
                            fs_upd.updated_at = datetime.utcnow()
                        log_entry = ActionLog(
                            account_id=account_id,
                            action_type="friend_remove",
                            endpoint=f"/api/friendship/remove-friend?friendUserId={uid_int}",
                            status_code=200,
                            success=True,
                            details={"userId": uid_int, "manual": True},
                        )
                        session.add(log_entry)
                        await session.commit()
                else:
                    errors.append({"userId": uid_int, "message": (res or {}).get("message") or "Ошибка удаления"})
                await asyncio.sleep(0.35)
            except Exception as e:
                logger.warning("Ошибка ручного удаления друга %s: %s", uid_int, e)
                errors.append({"userId": uid_int, "message": str(e)})
    else:
        removed_count = await worker.cleanup_inactive_friends(config=cfg)

    if removed_ids:
        from core.database import mark_friends_removed_in_outreach
        await mark_friends_removed_in_outreach(account_id=account_id, user_ids=removed_ids, engine=engine)

    hub = _get_hub(account_id)
    hub.invalidate_slice(account_id, "friends_stats")
    hub.invalidate_slice(account_id, "friends")
    hub.invalidate_slice(account_id, "outreach")
    hub.emit_change(account_id, ["friends", "friends_stats", "outreach"], reason="friends_cleanup")

    return {
        "success": True,
        "removedCount": removed_count,
        "removedIds": removed_ids,
        "skippedIds": skipped_ids,
        "errors": errors,
        "message": f"Удалено: {removed_count}, пропущено/ошибок: {len(skipped_ids) + len(errors)}.",
    }


@router.post("/raids/scan-news")
async def scan_news_endpoint(account_id: int = 1) -> Dict[str, Any]:
    """Ручной триггер парсинга постов /api/news и объявлений /api/news-ads."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    engine = get_runtime(account_id).db_engine
    res = await _raids_api.scan_news_for_candidates(
        game_http_client=social_api.http,
        db_engine=engine,
        account_id=account_id,
        force=True,
    )
    return res


@router.post("/raids/sync-top")
async def sync_top_endpoint(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручной запуск синхронизации с еженедельным топом и достижениями."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    engine = get_runtime(account_id).db_engine
    force = bool(payload.get("force", True))
    res = await _raids_api.sync_weekly_top_and_achievements(
        social_api=social_api,
        db_engine=engine,
        account_id=account_id,
        force=force,
    )
    ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
    if ow is not None and hasattr(ow, "wake_enrichment"):
        ow.wake_enrichment(batch_size=25)
    return res


@router.post("/raids/brigades/scan")
async def scan_brigades_top_endpoint(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Ручной запуск парсинга активных игроков из топа бригад (/api/guild/recruitment/list + members)."""
    social_api = get_runtime(account_id).social_api
    if not social_api:
        raise HTTPException(status_code=503, detail="SocialAPI not available")

    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    top_limit = max(1, min(30, int(payload.get("top_brigades_limit") or 15)))
    self_id = None
    if get_runtime(account_id).player_api:
        try:
            me = await get_runtime(account_id).player_api.get_me()
            if isinstance(me, dict):
                self_id = me.get("id") or me.get("userId")
        except Exception:
            pass

    res = await _raids_api.collect_top_brigades_candidates(
        social_api=social_api,
        db_engine=engine,
        account_id=account_id,
        top_brigades_limit=top_limit,
        self_id=self_id,
    )
    if res.get("success"):
        hub = _get_hub(account_id)
        hub.invalidate_slice(account_id, "outreach")
        hub.emit_change(account_id, ["outreach"], reason="brigades_scan")
        ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
        if ow is not None and hasattr(ow, "wake_enrichment"):
            ow.wake_enrichment(batch_size=25)
    return res


@router.post("/raids/players/check-obshak")
async def check_players_obshak_endpoint(
    payload: Dict[str, Any] = Body(default_factory=dict),
    account_id: int = 1,
) -> Dict[str, Any]:
    """Безопасная проверка наличия общака и статов профиля (единый lock с фоновым обогащением)."""
    player_api = get_runtime(account_id).player_api
    if not player_api:
        raise HTTPException(status_code=503, detail="PlayerAPI not available")

    engine = get_runtime(account_id).db_engine
    if not engine:
        raise HTTPException(status_code=503, detail="Database engine not available")

    raw_ids = payload.get("user_ids") or payload.get("userIds")
    user_ids = [int(x) for x in raw_ids if str(x).isdigit()] if isinstance(raw_ids, list) else None
    max_profiles = max(1, min(50, int(payload.get("max_profiles") or 25)))

    ow = getattr(get_runtime(account_id), "friend_outreach_worker", None)
    if ow is not None and hasattr(ow, "run_profile_enrichment_pass") and getattr(ow, "player_api", None) is not None:
        res = await ow.run_profile_enrichment_pass(batch_size=max_profiles, user_ids=user_ids)
        return res

    res = await _raids_api.enrich_candidates_profiles_and_obshak(
        player_api=player_api,
        db_engine=engine,
        account_id=account_id,
        user_ids=user_ids,
        max_profiles=max_profiles,
    )
    from core.database import get_obshak_coverage_stats
    res["obshak_coverage"] = await get_obshak_coverage_stats(account_id=account_id, engine=engine)
    if res.get("success"):
        hub = _get_hub(account_id)
        hub.invalidate_slice(account_id, "outreach")
        hub.emit_change(account_id, ["outreach", "active_players"], patch={"obshak_coverage": res["obshak_coverage"]}, reason="obshak_check")
    return res

