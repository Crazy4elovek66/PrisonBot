"""Тесты единого глобального справочника игроков (tracked_candidates), изоляции рассылки, anti-stampede и 90-дневной гигиены."""

from __future__ import annotations

from datetime import datetime, timedelta
import time

import pytest
from sqlalchemy import inspect, select, text

from core.db import (
    delete_account_completely,
    get_candidates_needing_profile_enrichment,
    get_session,
    init_db,
    prune_old_records,
    select_outreach_candidates_for_account,
    upsert_tracked_candidate,
)
from core.models import Account, FriendOutreachHistory, FriendStats, SentFriendRequest, TrackedCandidate
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine


@pytest.mark.asyncio
async def test_global_tracked_candidates_idempotent_migration_and_dedup():
    """1. Идемпотентная миграция старой tracked_candidates с account_id -> дедупликация, удаление account_id и UNIQUE(user_id)."""
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    """
                    CREATE TABLE tracked_candidates (
                        id SERIAL PRIMARY KEY,
                        account_id INTEGER NOT NULL,
                        user_id BIGINT NOT NULL,
                        nickname VARCHAR(100),
                        photo_url TEXT,
                        guild_id INTEGER,
                        guild_name VARCHAR(100),
                        obshak_type VARCHAR(24) NOT NULL DEFAULT 'unknown',
                        has_obshak BOOLEAN NOT NULL DEFAULT FALSE,
                        level INTEGER NOT NULL DEFAULT 0,
                        authority BIGINT NOT NULL DEFAULT 0,
                        prev_authority BIGINT NOT NULL DEFAULT 0,
                        authority_delta BIGINT NOT NULL DEFAULT 0,
                        poison_damage INTEGER NOT NULL DEFAULT 0,
                        gunshot_damage INTEGER NOT NULL DEFAULT 0,
                        knife_damage INTEGER NOT NULL DEFAULT 0,
                        total_damage BIGINT NOT NULL DEFAULT 0,
                        score INTEGER NOT NULL DEFAULT 0,
                        enriched_at TIMESTAMP NULL,
                        source VARCHAR(50) NOT NULL DEFAULT 'guild',
                        is_active_recently BOOLEAN NOT NULL DEFAULT FALSE,
                        first_seen_at TIMESTAMP NOT NULL DEFAULT NOW(),
                        last_seen_at TIMESTAMP NOT NULL DEFAULT NOW(),
                        last_snapshot_at TIMESTAMP NOT NULL DEFAULT NOW(),
                        CONSTRAINT uq_tracked_candidate_acc_user UNIQUE (account_id, user_id)
                    );
                    """
                )
            )
            await conn.execute(
                text("CREATE INDEX idx_tracked_candidates_acc_obshak_seen ON tracked_candidates (account_id, obshak_type, last_seen_at);")
            )
            # Дубль user_id=7001: у acc=1 более свежая и полная запись, у acc=2 устаревшая
            await conn.execute(
                text(
                    "INSERT INTO tracked_candidates (account_id, user_id, nickname, obshak_type, authority, score, enriched_at, last_seen_at) "
                    "VALUES (1, 7001, 'Fresh7001', 'vor', 5000, 900, '2026-12-02 10:00:00', '2026-12-02 10:00:00'), "
                    "       (2, 7001, 'Old7001', 'unknown', 100, 10, NULL, '2026-11-01 10:00:00'), "
                    "       (1, 7002, 'Unique7002', 'blat', 2000, 400, '2026-12-01 10:00:00', '2026-12-01 10:00:00');"
                )
            )

        await init_db(eng)
        # Повторный вызов полностью идемпотентен
        await init_db(eng)

        async with eng.connect() as conn:
            cols = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("tracked_candidates")})
            assert "account_id" not in cols
            assert "user_id" in cols

        async with get_session(eng) as session:
            rows = (await session.execute(select(TrackedCandidate).order_by(TrackedCandidate.user_id.asc()))).scalars().all()
            assert len(rows) == 2
            assert rows[0].user_id == 7001 and rows[0].nickname == "Fresh7001" and rows[0].obshak_type == "vor"
            assert rows[1].user_id == 7002 and rows[1].nickname == "Unique7002"
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_global_tracked_candidates_shared_pool_and_personal_exclusions():
    """2. Общий пул кандидатов для #1 и #2, но строгая изоляция self_game_user_id, друзей и отправленных заявок."""
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", game_user_id=9001, role="superadmin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:2", game_user_id=9002, role="user", status="active", is_active=True))
            await session.commit()

        # Аккаунт #1 добавляет 10 игроков (включая 9002 - игровой ID второго аккаунта!)
        for i in range(1, 10):
            await upsert_tracked_candidate(
                account_id=1,
                user_id=8000 + i,
                nickname=f"P{i}",
                total_damage=1000 * i,
                authority=500 * i,
                engine=eng,
            )
        await upsert_tracked_candidate(account_id=1, user_id=9002, nickname="SelfOfAcc2", total_damage=99999, engine=eng)

        # Аккаунт #1 отправил заявку P1 (8001), а у #2 игрок P2 (8002) уже в друзьях
        async with get_session(eng) as session:
            session.add(SentFriendRequest(account_id=1, target_user_id=8001, status="sent"))
            session.add(FriendOutreachHistory(account_id=1, target_id=8001, status="sent", sent_at=time.time()))
            session.add(FriendStats(account_id=2, user_id=8002, is_current_friend=True))
            await session.commit()

        cands_1 = await select_outreach_candidates_for_account(1, limit=20, engine=eng)
        cands_2 = await select_outreach_candidates_for_account(2, limit=20, engine=eng)
        uids_1 = {c.user_id for c in cands_1}
        uids_2 = {c.user_id for c in cands_2}

        # #1 не видит 8001 (уже отправлено #1), но видит 8002 и 9002
        assert 8001 not in uids_1
        assert 8002 in uids_1
        assert 9002 in uids_1

        # #2 видит 8001 (история #1 не мешает #2!), НЕ видит 8002 (друг #2) и НЕ видит 9002 (свой собственный ID)
        assert 8001 in uids_2
        assert 8002 not in uids_2
        assert 9002 not in uids_2
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_global_tracked_candidates_anti_stampede_and_shared_enrichment():
    """3. Перемешивание топ-окна (anti-stampede) и общее обогащение профилей с TTL."""
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", role="superadmin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:2", role="user", status="active", is_active=True))
            for i in range(1, 51):
                session.add(
                    TrackedCandidate(
                        user_id=50000 + i,
                        nickname=f"Top_{i}",
                        score=1000 + i,
                        obshak_type="unknown",
                    )
                )
            await session.commit()

        # Anti-stampede: повторные выборки из 50 кандидатов дают разный порядок топ-окна
        orders = []
        for _ in range(6):
            picked = await select_outreach_candidates_for_account(1, limit=10, engine=eng)
            orders.append(tuple(c.user_id for c in picked))
        assert len(set(orders)) > 1

        # Общее обогащение: #1 обогащает 50005 -> #2 сразу видит его свежим и не берет повторно
        await upsert_tracked_candidate(
            account_id=1,
            user_id=50005,
            has_obshak=True,
            obshak_type="avtoritet",
            obshak_checked_at=time.time(),
            engine=eng,
        )
        need_2 = await get_candidates_needing_profile_enrichment(account_id=2, limit=100, ttl_sec=43200, engine=eng)
        assert 50005 not in {c.user_id for c in need_2}
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_global_tracked_candidates_survives_account_delete_and_90d_prune():
    """4. Удаление аккаунта #2 не трогает tracked_candidates, а prune_old_records(stale_candidate_days=90) чистит старых."""
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        now_dt = datetime.utcnow()
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", role="superadmin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:2", role="user", status="active", is_active=True))
            session.add(SentFriendRequest(account_id=2, target_user_id=60001, status="sent"))
            session.add(TrackedCandidate(user_id=60001, nickname="FreshPlayer", last_seen_at=now_dt - timedelta(days=5)))
            session.add(TrackedCandidate(user_id=60002, nickname="StalePlayer", last_seen_at=now_dt - timedelta(days=95)))
            await session.commit()

        del_res = await delete_account_completely(2, engine=eng)
        assert del_res["deleted"] is True

        async with get_session(eng) as session:
            cands_after_del = (await session.execute(select(TrackedCandidate))).scalars().all()
            assert {c.user_id for c in cands_after_del} == {60001, 60002}

        prune_res = await prune_old_records(eng, stale_candidate_days=90)
        assert prune_res["stale_candidates_deleted"] == 1

        async with get_session(eng) as session:
            cands_after_prune = (await session.execute(select(TrackedCandidate))).scalars().all()
            assert [c.user_id for c in cands_after_prune] == [60001]
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_global_bulk_upsert_dedup_and_per_account_daily_limit_unchanged():
    """5. bulk_upsert_tracked_candidates дедуплицирует общий пул, а суточные лимиты заявок остаются строго per-account."""
    from core.db.social_repo import bulk_upsert_tracked_candidates
    from client.api.raids import OutreachRateGuard

    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:11", role="superadmin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:12", role="user", status="active", is_active=True))
            session.add(SentFriendRequest(account_id=1, target_user_id=70001, status="sent"))
            await session.commit()

        st1 = await bulk_upsert_tracked_candidates(
            [{"userId": 70001, "nickname": "Shared1"}, {"userId": 70002, "nickname": "Shared2"}],
            source="guild",
            engine=eng,
            return_stats=True,
        )
        assert st1["total_seen"] == 2
        assert st1["new_added"] == 2

        st2 = await bulk_upsert_tracked_candidates(
            [{"userId": 70002, "nickname": "Shared2"}, {"userId": 70003, "nickname": "Shared3"}],
            source="guild",
            engine=eng,
            return_stats=True,
        )
        assert st2["total_seen"] == 2
        assert st2["new_added"] == 1

        guard = OutreachRateGuard()
        ok1, rem1, _ = await guard.can_send(1, daily_limit=1, db_engine=eng)
        ok2, rem2, _ = await guard.can_send(2, daily_limit=1, db_engine=eng)
        assert ok1 is False and rem1 == 0
        assert ok2 is True and rem2 == 1
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_bulk_upsert_handles_dict_camp_activity_and_malformed_items():
    """6. bulk_upsert_tracked_candidates безопасно парсит campActivity как dict/None/str/int и изолирует битые элементы."""
    from core.db.social_repo import bulk_upsert_tracked_candidates, _safe_int, _extract_camp_activity

    assert _safe_int({"bad": 1}, 0) == 0
    assert _safe_int([1, 2], 7) == 7
    assert _safe_int(True, 0) == 0
    assert _safe_int(" 12 500 ", 0) == 12500
    assert _extract_camp_activity({"campActivity": {"total": 420, "attacks": 100, "damage": 200, "fortify": 120}}) == 420
    assert _extract_camp_activity({"campActivity": {"attacks": 10, "damage": 25, "fortify": 5}}) == 40
    assert _extract_camp_activity({"campActivity": {}}) == 0
    assert _extract_camp_activity({"campActivity": None}) == 0
    assert _extract_camp_activity({"campActivity": "350"}) == 350
    assert _extract_camp_activity({"campActivity": 180}) == 180

    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        players = [
            {"userId": None, "nickname": "BrokenNoId"},
            {"userId": {"bad": 1}, "nickname": "BrokenDictId"},
            {
                "userId": 81001,
                "nickname": "DictCamp",
                "authority": {"bad": 1},
                "level": "42",
                "campActivity": {"total": 510, "attacks": 200, "damage": 210, "fortify": 100},
            },
            {
                "userId": 81002,
                "nickname": "EmptyDictCamp",
                "campActivity": {},
            },
            {
                "userId": 81003,
                "nickname": "NoneCamp",
                "campActivity": None,
            },
            {
                "userId": 81004,
                "nickname": "StrIntCamp",
                "campActivity": "95",
                "talents": [1, 2],
            },
        ]
        stats = await bulk_upsert_tracked_candidates(players, source="guild", engine=eng, return_stats=True)
        assert stats["total_seen"] == 4
        assert stats["new_added"] == 4

        async with get_session(eng) as session:
            rows = {
                int(c.user_id): c
                for c in (await session.execute(select(TrackedCandidate))).scalars().all()
            }
            assert rows[81001].camp_activity == 510
            assert rows[81001].authority == 0
            assert rows[81001].level == 42
            assert rows[81002].camp_activity == 0
            assert rows[81003].camp_activity == 0
            assert rows[81004].camp_activity == 95
            assert rows[81004].talents == 0
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_enrichment_queue_priority_sql_order_and_cache_bounds():
    """7. Очередь обогащения строго выбирает первично необогащенных по authority DESC раньше устаревших (>7д)."""
    import time as _t
    from core.db.social_repo import get_candidates_needing_profile_enrichment, count_candidates_needing_enrichment
    from client.api.prison import _MASTER_ENTER_CACHE, _MAX_MASTER_CACHE, set_cached_master_enter, invalidate_master_enter_cache

    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        stale_ts = _t.time() - (8 * 86400)
        fresh_ts = _t.time() - 60
        async with get_session(eng) as session:
            session.add_all([
                TrackedCandidate(user_id=82001, nickname="StaleOld", authority=999999, obshak_type="pacan", obshak_checked_at=stale_ts),
                TrackedCandidate(user_id=82002, nickname="FreshOk", authority=888888, obshak_type="vor", obshak_checked_at=fresh_ts),
                TrackedCandidate(user_id=82003, nickname="UnenrichedLow", authority=1000, obshak_type="unknown", obshak_checked_at=None),
                TrackedCandidate(user_id=82004, nickname="UnenrichedHigh", authority=50000, obshak_type="unknown", obshak_checked_at=None),
            ])
            await session.commit()

        assert await count_candidates_needing_enrichment(eng) == 2
        batch = await get_candidates_needing_profile_enrichment(limit=3, ttl_sec=7 * 86400, engine=eng)
        assert [int(c.user_id) for c in batch] == [82004, 82003, 82001]

        # Проверка верхней границы кэша master_enter
        invalidate_master_enter_cache()
        for mid in range(_MAX_MASTER_CACHE + 25):
            set_cached_master_enter(999, mid, {"id": mid})
        assert len(_MASTER_ENTER_CACHE) <= _MAX_MASTER_CACHE
        invalidate_master_enter_cache(999)
        assert all(k[0] != 999 for k in _MASTER_ENTER_CACHE)
    finally:
        await dispose_test_pg_engine(eng)
