import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from core.database import (
    count_outreach_sent_last_24h,
    get_or_create_config,
    get_outreach_excluded_ids,
    get_session,
    init_db,
    record_outreach_history,
)
from core.models import TrackedCandidate
from workers.friend_outreach_worker import FriendOutreachWorker, filter_outreach_candidates
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def test_filter_outreach_candidates_all_rules_and_sorting():
    now = datetime(2026, 11, 28, 12, 0, 0)
    cands = [
        {"userId": 1, "nickname": "Self", "damage": 5_000_000, "authority": 1000, "source": "weekly_top", "last_seen_at": (now - timedelta(minutes=1)).isoformat()},
        {"userId": 2, "nickname": "AlreadyFriend", "damage": 5_000_000, "authority": 1000, "source": "weekly_top", "last_seen_at": now.isoformat()},
        {"userId": 3, "nickname": "AlreadySent", "damage": 5_000_000, "authority": 1000, "source": "weekly_top", "last_seen_at": now.isoformat()},
        {"userId": 4, "nickname": "LowDmg", "damage": 50_000, "authority": 1000, "source": "weekly_top", "last_seen_at": now.isoformat()},
        {"userId": 5, "nickname": "HighDmg", "damage": 900_000_000, "authority": 1000, "source": "weekly_top", "last_seen_at": now.isoformat()},
        {"userId": 6, "nickname": "LowAuth", "damage": 1_000_000, "authority": 50, "source": "weekly_top", "last_seen_at": now.isoformat()},
        {"userId": 7, "nickname": "WrongSource", "damage": 1_000_000, "authority": 500, "source": "news_ad", "last_seen_at": now.isoformat()},
        {"userId": 8, "nickname": "BadTag ЧС", "damage": 2_000_000, "authority": 500, "source": "weekly_top", "last_seen_at": now.isoformat()},
        {"userId": 9, "nickname": "ValidA", "damage": 2_000_000, "authority": 500, "source": "weekly_top", "last_seen_at": (now - timedelta(hours=2)).isoformat()},
        {"userId": 10, "nickname": "ValidB", "damage": 8_000_000, "authority": 900, "source": "tg_channel", "last_seen_at": (now - timedelta(hours=1)).isoformat()},
    ]
    criteria = {
        "min_damage": 100_000,
        "max_damage": 100_000_000,
        "min_authority": 100,
        "max_authority": 10_000,
        "sources": ["weekly_top", "tg_channel"],
        "exclude_keywords": "ЧС, враг",
        "sort_by": "damage",
    }
    matched, stats = filter_outreach_candidates(
        cands,
        criteria=criteria,
        excluded_ids={3},
        friend_ids={2},
        self_id=1,
    )
    assert [m["userId"] for m in matched] == [10, 9]
    assert stats["self_skipped"] == 1
    assert stats["already_friend"] == 1
    assert stats["already_sent"] == 1
    assert stats["damage_out_of_range"] == 2
    assert stats["authority_out_of_range"] == 1
    assert stats["source_filtered"] == 1
    assert stats["keyword_excluded"] == 1

    # Сортировка по authority и fresh
    matched_auth, _ = filter_outreach_candidates(cands, {**criteria, "sort_by": "authority"}, {3}, {2}, 1)
    assert [m["userId"] for m in matched_auth] == [10, 9]
    matched_fresh, _ = filter_outreach_candidates(cands, {**criteria, "sort_by": "fresh"}, {3}, {2}, 1)
    assert [m["userId"] for m in matched_fresh] == [10, 9]


@pytest.mark.asyncio
async def test_outreach_sliding_24h_limit_and_worker_cycle(tmp_path):
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    now_ts = time.time()
    # Старая запись (> 24ч) не должна блокировать лимит, но исключает повторную отправку тому же игроку
    await record_outreach_history(1, 1001, "OldPlayer", "weekly_top", 500_000, 100, status="sent", sent_at=now_ts - 90000, engine=engine)
    # Свежая запись (< 24ч) учитывается в скользящем окне
    await record_outreach_history(1, 1002, "RecentPlayer", "weekly_top", 500_000, 100, status="sent", sent_at=now_ts - 100, engine=engine)

    assert await count_outreach_sent_last_24h(1, now_ts=now_ts, engine=engine) == 1
    excluded = await get_outreach_excluded_ids(1, engine=engine)
    assert {1001, 1002}.issubset(excluded)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as session:
        cfg_db = await session.merge(cfg)
        cfg_db.is_paused = False
        cfg_db.auto_friend_outreach = False
        cfg_db.outreach_criteria = {"enabled": False, "daily_limit": 2, "min_damage": 100_000, "sources": ["weekly_top"], "batch_size": 5}
        session.add_all([
            TrackedCandidate(user_id=2001, nickname="Cand1", total_damage=1_000_000, authority=500, source="weekly_top"),
            TrackedCandidate(user_id=2002, nickname="Cand2", total_damage=2_000_000, authority=600, source="weekly_top"),
            TrackedCandidate(user_id=2003, nickname="Cand3", total_damage=3_000_000, authority=700, source="weekly_top"),
        ])
        await session.commit()

    social_api = AsyncMock()
    social_api.get_all_friend_ids.return_value = set()
    social_api.send_friend_request.side_effect = [
        {"success": False, "code": "already_friends", "message": "Уже в друзьях"},
        {"success": True, "message": "OK"},
    ]
    player_api = AsyncMock()
    player_api.get_me.return_value = {"id": 999999}

    worker = FriendOutreachWorker(1, social_api=social_api, player_api=player_api, db_engine=engine, enable_jitter=False)

    # 1. При enabled=False авто-цикл не шлет заявки
    res_skip = await worker.run_cycle(manual=False)
    assert res_skip["status"] == "skipped"
    social_api.send_friend_request.assert_not_awaited()

    # 2. Включаем enabled=True -> remaining = 2 - 1 = 1; первый already_friends не сжигает лимит, второй уходит и закрывает лимит
    async with get_session(engine) as session:
        cfg_db = await session.merge(cfg)
        cfg_db.auto_friend_outreach = True
        cfg_db.outreach_criteria = {"enabled": True, "daily_limit": 2, "min_damage": 100_000, "sources": ["weekly_top"], "batch_size": 5}
        await session.commit()

    res_ok = await worker.run_cycle(manual=False)
    assert res_ok["status"] == "success"
    assert res_ok["sent_count"] == 1
    assert res_ok["sent_24h"] == 2

    # 3. Следующий цикл видит лимит 2/2
    res_lim = await worker.run_cycle(manual=False)
    assert res_lim["status"] == "limit_reached"
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_outreach_worker_429_backoff(tmp_path):
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as session:
        cfg_db = await session.merge(cfg)
        cfg_db.is_paused = False
        cfg_db.auto_friend_outreach = True
        cfg_db.outreach_criteria = {"enabled": True, "daily_limit": 50, "sources": ["weekly_top"], "batch_size": 5}
        session.add(TrackedCandidate(user_id=3001, nickname="Cand429", total_damage=500_000, authority=100, source="weekly_top"))
        await session.commit()

    social_api = AsyncMock()
    social_api.get_all_friend_ids.return_value = set()
    social_api.send_friend_request.side_effect = RuntimeError("429 Too Many Requests")
    worker = FriendOutreachWorker(1, social_api=social_api, db_engine=engine, enable_jitter=False)

    res = await worker.run_cycle(manual=False)
    assert res["sent_count"] == 0
    assert worker.cooldown_until_ts > time.time()
    assert "429" in worker.last_error
    res_cd = await worker.run_cycle(manual=False)
    assert res_cd["status"] == "cooldown"
    await dispose_test_pg_engine(engine)


def test_outreach_obshak_filter_evaluation():
    from workers.friend_outreach_worker import evaluate_outreach_candidate

    cand_vor = {"userId": 501, "nickname": "VorPlayer", "damage": 500000, "authority": 100, "source": "brigades", "has_obshak": True, "obshak_type": "vor"}
    cand_none = {"userId": 502, "nickname": "NoObPlayer", "damage": 500000, "authority": 100, "source": "brigades", "has_obshak": False, "obshak_type": "none"}

    ev1 = evaluate_outreach_candidate(cand_vor, {"sources": ["brigades"], "obshak_filter": "has_obshak"}, excluded_ids=set(), friend_ids=set(), sent_status_map={})
    assert ev1["matches_criteria"] is True

    ev2 = evaluate_outreach_candidate(cand_none, {"sources": ["brigades"], "obshak_filter": "has_obshak"}, excluded_ids=set(), friend_ids=set(), sent_status_map={})
    assert ev2["matches_criteria"] is False

    ev3 = evaluate_outreach_candidate(cand_vor, {"sources": ["brigades"], "obshak_filter": "vor"}, excluded_ids=set(), friend_ids=set(), sent_status_map={})
    assert ev3["matches_criteria"] is True

    ev4 = evaluate_outreach_candidate(cand_none, {"sources": ["brigades"], "obshak_filter": "no_obshak"}, excluded_ids=set(), friend_ids=set(), sent_status_map={})
    assert ev4["matches_criteria"] is True


@pytest.mark.asyncio
async def test_run_profile_enrichment_pass_and_429_backoff_and_coverage(tmp_path):
    from sqlalchemy import select
    from core.database import get_obshak_coverage_stats

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    await get_or_create_config(1, engine)

    now_dt = datetime.utcnow()
    async with get_session(engine) as session:
        session.add(TrackedCandidate(user_id=6001, nickname="Unk1", source="weekly_top", obshak_type="unknown", last_seen_at=now_dt, total_damage=100))
        session.add(TrackedCandidate(user_id=6002, nickname="Unk2", source="weekly_top", obshak_type="unknown", last_seen_at=now_dt - timedelta(seconds=10), total_damage=50))
        session.add(TrackedCandidate(user_id=6003, nickname="FreshNone", source="weekly_top", has_obshak=False, obshak_type="none", obshak_checked_at=time.time()))
        await session.commit()

    social_api = AsyncMock()
    player_api = AsyncMock()
    player_api.get_player_view.side_effect = [
        {"userId": 6001, "nickname": "VorLoaded", "authority": 90000, "vpiTier": "vorovskoy", "guild": {"name": "TopClan"}},
        RuntimeError("429 Too Many Requests"),
    ]
    worker = FriendOutreachWorker(1, social_api=social_api, player_api=player_api, db_engine=engine, enable_jitter=False)

    res = await worker.run_profile_enrichment_pass(batch_size=10, delay_sec=0.0)
    assert res["status"] == "rate_limited"
    assert res["updated"] == 1
    assert worker.enrichment_cooldown_until_ts > time.time()

    cov = await get_obshak_coverage_stats(1, engine=engine)
    assert cov["total"] == 3
    assert cov["checked"] == 2
    assert cov["unknown"] == 1
    assert cov["by_type"]["vor"] == 1
    assert cov["by_type"]["none"] == 1

    async with get_session(engine) as session:
        c1 = (await session.execute(select(TrackedCandidate).where(TrackedCandidate.user_id == 6001))).scalar_one()
        assert c1.authority == 90000
        assert c1.obshak_type == "vor"
        assert c1.brigade_name == "TopClan"
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_discovery_pass_runs_even_when_enrichment_locked_or_skipped():
    from unittest.mock import MagicMock
    from sqlalchemy import select
    from client.api.raids import RaidsAPI
    from client.api.social import SocialAPI
    from core.models import Account

    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, phone="+79990000777", nickname="DiscAcc"))
            await session.commit()
        await get_or_create_config(1, engine)

        mock_social = MagicMock(spec=SocialAPI)
        mock_social.get_weekly_top = AsyncMock(return_value={"top": []})
        mock_social.get_top_achievements = AsyncMock(return_value={"achievements": []})
        mock_social.get_friend_top100 = AsyncMock(return_value=[])
        mock_social.get_prisons_tops_all = AsyncMock(return_value={"tops": []})
        mock_social.get_dungeon_run_ratings = AsyncMock(return_value={"items": []})
        mock_social.get_masters_list = AsyncMock(return_value=[])
        mock_social.get_recruitment_list = AsyncMock(return_value={"data": [{"guildId": 77, "name": "FastGuild", "membersCount": 5}]})
        mock_social.get_dungeon_guild_damage = AsyncMock(return_value={"items": []})
        mock_social.get_guild_members = AsyncMock(return_value={"members": [{"userId": 88771, "nickname": "FastDiscovered", "authority": 12000}]})

        raids_api = RaidsAPI()
        worker = FriendOutreachWorker(1, social_api=mock_social, player_api=None, raids_api=raids_api, db_engine=engine, enable_jitter=False)

        # Имитируем занятый/заблокированный контур enrichment
        async with worker._enrichment_lock:
            disc_res = await worker.run_discovery_pass()
            assert disc_res["guilds"]["newAdded"] == 1

        async with get_session(engine) as session:
            cand = (await session.execute(select(TrackedCandidate).where(TrackedCandidate.user_id == 88771))).scalar_one_or_none()
            assert cand is not None
            assert cand.nickname == "FastDiscovered"
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_enrichment_anti_dup_404_skip_timeout_and_disabled_outreach():
    import asyncio
    import httpx
    from client.api.raids import RaidsAPI, _IN_FLIGHT_ENRICHMENT_IDS
    from core.models import Account

    _IN_FLIGHT_ENRICHMENT_IDS.clear()
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, phone="+79990000801", nickname="Enr1"))
            session.add(Account(id=3, phone="+79990000803", nickname="Enr3"))
            await session.commit()
        cfg1 = await get_or_create_config(1, engine)
        cfg3 = await get_or_create_config(3, engine)
        assert cfg1.auto_friend_outreach is False
        assert cfg3.auto_friend_outreach is False

        async with get_session(engine) as session:
            session.add_all([
                TrackedCandidate(user_id=95001, nickname="P1", authority=50000, obshak_type="unknown", obshak_checked_at=None),
                TrackedCandidate(user_id=95002, nickname="P2", authority=40000, obshak_type="unknown", obshak_checked_at=None),
                TrackedCandidate(user_id=95003, nickname="P404", authority=30000, obshak_type="unknown", obshak_checked_at=None),
                TrackedCandidate(user_id=95004, nickname="P4", authority=20000, obshak_type="unknown", obshak_checked_at=None),
            ])
            await session.commit()

        requested_by_1 = []
        requested_by_3 = []

        async def _pv_1(uid: int):
            requested_by_1.append(uid)
            await asyncio.sleep(0.05)
            if uid == 95003:
                req = httpx.Request("GET", f"https://game.test/api/player/view/{uid}")
                raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
            return {"userId": uid, "nickname": f"Ok{uid}", "authority": 55000, "vpiTier": "blatnoi"}

        async def _pv_3(uid: int):
            requested_by_3.append(uid)
            await asyncio.sleep(0.05)
            if uid == 95003:
                req = httpx.Request("GET", f"https://game.test/api/player/view/{uid}")
                raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
            return {"userId": uid, "nickname": f"Ok{uid}", "authority": 45000, "vpiTier": "pacan"}

        s1, s3 = AsyncMock(), AsyncMock()
        p1, p3 = AsyncMock(), AsyncMock()
        p1.get_player_view = AsyncMock(side_effect=_pv_1)
        p3.get_player_view = AsyncMock(side_effect=_pv_3)

        w1 = FriendOutreachWorker(1, social_api=s1, player_api=p1, raids_api=RaidsAPI(), db_engine=engine, enable_jitter=False)
        w3 = FriendOutreachWorker(3, social_api=s3, player_api=p3, raids_api=RaidsAPI(), db_engine=engine, enable_jitter=False)

        # Параллельный запуск от account 1 и account 3 -> не пересекаются и send_friend_request = 0
        r1, r3 = await asyncio.gather(
            w1.run_profile_enrichment_pass(batch_size=2, delay_sec=0.0),
            w3.run_profile_enrichment_pass(batch_size=2, delay_sec=0.0),
        )
        assert r1["status"] == "success"
        assert r3["status"] == "success"
        assert set(requested_by_1).isdisjoint(set(requested_by_3))
        assert set(requested_by_1) | set(requested_by_3) == {95001, 95002, 95003, 95004}
        s1.send_friend_request.assert_not_awaited()
        s3.send_friend_request.assert_not_awaited()

        # 404 профиль (95003) помечен проверенным (obshak_checked_at != None), очередь не зацикливается
        from sqlalchemy import select
        async with get_session(engine) as session:
            c404 = (await session.execute(select(TrackedCandidate).where(TrackedCandidate.user_id == 95003))).scalar_one()
            assert c404.obshak_checked_at is not None
            assert c404.obshak_type == "none"

        # Устойчивость к ReadTimeout: не роняет джобу исключением
        async with get_session(engine) as session:
            session.add(TrackedCandidate(user_id=95005, nickname="PTimeout", authority=90000, obshak_type="unknown", obshak_checked_at=None))
            await session.commit()
        p1.get_player_view = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
        r_to = await w1.run_profile_enrichment_pass(batch_size=2, delay_sec=0.0)
        assert r_to["status"] == "success"
        assert r_to["failed_or_skipped"] >= 1
    finally:
        _IN_FLIGHT_ENRICHMENT_IDS.clear()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_discovery_pass_global_lock_and_cooldown_skips_parallel_accounts(monkeypatch):
    """Два параллельных run_discovery_pass от разных аккаунтов не сканируют бригады одновременно."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    import client.api.raids as raids_mod
    from client.api.raids import RaidsAPI
    from workers.friend_outreach_worker import FriendOutreachWorker
    import workers.friend_outreach_worker as fow_mod

    raids_mod._GLOBAL_DISCOVERY_LAST_RUN_MONO = 0.0
    raids_api = RaidsAPI()
    calls = {"tops": 0, "guilds": 0}

    async def slow_tops(**kwargs):
        calls["tops"] += 1
        await asyncio.sleep(0.05)
        return {"success": True}

    async def slow_guilds(**kwargs):
        calls["guilds"] += 1
        await asyncio.sleep(0.05)
        return {"success": True}

    raids_api.sync_weekly_top_and_achievements = slow_tops
    raids_api.scan_active_guilds = slow_guilds

    monkeypatch.setattr(fow_mod, "get_or_create_config", AsyncMock(return_value=SimpleNamespace(is_paused=False, friends_parser_tier="accessible")))
    w1 = FriendOutreachWorker(account_id=1, raids_api=raids_api, social_api=MagicMock(), db_engine="fake")
    w3 = FriendOutreachWorker(account_id=3, raids_api=raids_api, social_api=MagicMock(), db_engine="fake")

    r1, r3 = await asyncio.gather(w1.run_discovery_pass(), w3.run_discovery_pass())
    assert calls["tops"] == 1
    assert calls["guilds"] == 1
    statuses = {r.get("status") for r in (r1, r3)}
    assert "skipped" in statuses
    # Повторный последовательный вызов в пределах глобального cooldown тоже пропускается
    r_cd = await w3.run_discovery_pass()
    assert r_cd["status"] == "skipped"
    assert r_cd["reason"] == "global_discovery_cooldown"
    raids_mod._GLOBAL_DISCOVERY_LAST_RUN_MONO = 0.0


@pytest.mark.asyncio
async def test_outreach_daily_limit_100_continues_past_50_and_not_blocked_by_discovery_lock():
    """При sent_today == 50 рассылка продолжает отправку до 100 и не блокируется _GLOBAL_DISCOVERY_LOCK."""
    import time
    from unittest.mock import AsyncMock, MagicMock
    from client.api.raids import _GLOBAL_DISCOVERY_LOCK
    from core.models import Account, FriendOutreachHistory, TrackedCandidate
    from workers.friend_outreach_worker import FriendOutreachWorker

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        now_ts = time.time()
        async with get_session(engine) as session:
            session.add(Account(id=1, phone="tg:1", nickname="Hero", status="active", is_active=True))
            await session.commit()

        cfg = await get_or_create_config(1, engine)
        assert int(cfg.friend_outreach_daily_limit) == 100
        async with get_session(engine) as session:
            db_cfg = await session.get(type(cfg), cfg.id)
            db_cfg.auto_friend_outreach = True
            db_cfg.outreach_criteria = {"enabled": True, "daily_limit": 100, "batch_size": 10, "delay_between_requests_sec": 1.0}
            for i in range(50):
                session.add(
                    FriendOutreachHistory(
                        account_id=1,
                        target_id=10000 + i,
                        nickname=f"Old{i}",
                        source="weekly_top",
                        status="sent",
                        sent_at=now_ts - 60,
                    )
                )
            for i in range(5):
                session.add(
                    TrackedCandidate(
                        user_id=20000 + i,
                        nickname=f"Fresh{i}",
                        source="weekly_top",
                        total_damage=50000,
                        authority=10000,
                    )
                )
            await session.commit()

        sent_uids = []
        mock_social = MagicMock()
        mock_social.get_all_friend_ids = AsyncMock(return_value=set())

        async def fake_send(uid: int):
            sent_uids.append(uid)
            return {"success": True}

        mock_social.send_friend_request = AsyncMock(side_effect=fake_send)
        worker = FriendOutreachWorker(account_id=1, social_api=mock_social, db_engine=engine, enable_jitter=False)
        # Даже если _GLOBAL_DISCOVERY_LOCK удерживается другим аккаунтом, отправка заявок идет без задержки
        async with _GLOBAL_DISCOVERY_LOCK:
            res = await worker.run_cycle(manual=False)

        assert res["status"] == "success"
        assert res["daily_limit"] == 100
        assert res["sent_count"] == 5
        assert res["sent_24h"] == 55
        assert len(sent_uids) == 5
    finally:
        await dispose_test_pg_engine(engine)
