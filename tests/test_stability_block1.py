import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from core.config import settings
from core.database import get_session, init_db
from core.models import Account, BossFriendDamageLog, FriendStats
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.boss_worker import BossWorker


@pytest.mark.asyncio
async def test_record_friends_damage_batch_and_concurrent_upsert():
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="+70000000001", nickname="Hero", game_user_id=999999))
            await session.commit()

        mock_api = MagicMock()
        mock_api.get_friend_damage = AsyncMock(
            side_effect=[
                {
                    "items": [
                        {"userId": 101, "damage": 500, "nickname": "FriendA"},
                        {"userId": 102, "damage": 300, "nickname": "FriendB"},
                    ]
                },
                {
                    "items": [
                        {"userId": 101, "damage": 1200, "nickname": "FriendA"},
                        {"userId": 102, "damage": 300, "nickname": "FriendB"},
                    ]
                },
            ]
        )

        w = BossWorker(account_id=1, boss_api=mock_api, db_engine=eng, enable_jitter=False)
        bs = {"state": "active", "session": {"sessionId": "sess_batch_1", "bossId": 1, "currentHp": 100000}}

        cnt1 = await w.record_friends_damage(bs, force=True)
        assert cnt1 == 2

        cnt2 = await w.record_friends_damage(bs, force=True)
        assert cnt2 == 2

        async with get_session(eng) as session:
            logs = (
                await session.execute(
                    select(BossFriendDamageLog).where(BossFriendDamageLog.boss_session_id == "sess_batch_1")
                )
            ).scalars().all()
            by_uid = {int(r.user_id): r for r in logs}
            assert by_uid[101].recorded_damage == 1200
            assert by_uid[102].recorded_damage == 300

            fs_rows = (await session.execute(select(FriendStats))).scalars().all()
            fs_map = {int(r.user_id): r for r in fs_rows}
            assert fs_map[101].total_damage_to_my_bosses == 1200
            assert fs_map[101].boss_hits_count == 1
            assert fs_map[102].total_damage_to_my_bosses == 300

        # Concurrent calls for same (session_id, user_id) -> no UniqueViolationError
        mock_api_c1 = MagicMock(get_friend_damage=AsyncMock(return_value={"items": [{"userId": 201, "damage": 700, "nickname": "RaceA"}]}))
        mock_api_c2 = MagicMock(get_friend_damage=AsyncMock(return_value={"items": [{"userId": 201, "damage": 900, "nickname": "RaceA"}]}))
        w1 = BossWorker(account_id=1, boss_api=mock_api_c1, db_engine=eng, enable_jitter=False)
        w2 = BossWorker(account_id=1, boss_api=mock_api_c2, db_engine=eng, enable_jitter=False)
        bs_race = {"state": "active", "session": {"sessionId": "sess_race_1", "bossId": 1, "currentHp": 50000}}

        r1, r2 = await asyncio.gather(
            w1.record_friends_damage(bs_race, force=True),
            w2.record_friends_damage(bs_race, force=True),
        )
        assert r1 == 1 and r2 == 1
        async with get_session(eng) as session:
            race_log = (
                await session.execute(
                    select(BossFriendDamageLog).where(
                        BossFriendDamageLog.boss_session_id == "sess_race_1",
                        BossFriendDamageLog.user_id == 201,
                    )
                )
            ).scalar_one()
            assert race_log.recorded_damage == 900
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_scan_active_guilds_releases_cursor_lock_before_io_and_sleep(monkeypatch):
    from client.api import raids as raids_mod
    from client.api.raids import RaidsAPI

    api = RaidsAPI.__new__(RaidsAPI)
    api._guild_cursor = 0
    api.rate_guard = SimpleNamespace(
        can_scan_guilds=lambda force=False: (True, 0.0),
        is_circuit_open=lambda: False,
        record_guild_scan=lambda: None,
        record_error=lambda _code: None,
    )

    guilds_payload = {
        "guilds": [
            {"id": i, "name": f"G{i}", "level": 10, "membersCount": 10, "maxMembersCount": 20}
            for i in range(1, 7)
        ]
    }
    scanned_by_call = []

    class FakeSocialAPI:
        async def get_recruitment_list(self, limit=100):
            return guilds_payload

    async def fake_fetch_members(_social_api, gid):
        scanned_by_call.append(gid)
        await asyncio.sleep(0.12)
        return {"members": [{"userId": gid * 100, "nickname": f"P{gid}"}]}

    monkeypatch.setattr(raids_mod, "_fetch_guild_members_with_retry", fake_fetch_members)

    t0 = time.monotonic()
    res1, res2 = await asyncio.gather(
        api.scan_active_guilds(FakeSocialAPI(), db_engine=None, max_guilds=2, delay_range=(0.0, 0.0)),
        api.scan_active_guilds(FakeSocialAPI(), db_engine=None, max_guilds=2, delay_range=(0.0, 0.0)),
    )
    elapsed = time.monotonic() - t0

    assert res1["success"] is True and res2["success"] is True
    # Concurrent HTTP sleeps ran in parallel (~0.24s instead of ~0.48s)
    assert elapsed < 0.35
    # Disjoint guild slices reserved without overlap
    assert len(scanned_by_call) == 4
    assert len(set(scanned_by_call)) == 4


@pytest.mark.asyncio
async def test_diagnostic_snapshot_nonblocking_and_io_timeout(monkeypatch):
    from core import admin_snapshot
    from core.admin_snapshot import build_admin_diagnostic_snapshot_md

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        monkeypatch.setattr(settings, "SNAPSHOT_IO_TIMEOUT_SEC", 3)

        def slow_log_analyzer(*args, **kwargs):
            time.sleep(0.15)
            return {
                "source": "test",
                "total_lines": 10,
                "total_errors": 0,
                "unique_errors": [],
                "errors_by_hour": {},
                "timeline": [],
                "raw_tail": ["[ok] line"],
            }

        monkeypatch.setattr(admin_snapshot, "analyze_24h_logs_streaming", slow_log_analyzer)

        ticks = 0
        stop_ticker = False

        async def ticker():
            nonlocal ticks
            while not stop_ticker:
                ticks += 1
                await asyncio.sleep(0.02)

        t_task = asyncio.create_task(ticker())
        try:
            md = await build_admin_diagnostic_snapshot_md(engine=eng, account_id=1)
        finally:
            stop_ticker = True
            await t_task

        assert ticks >= 3
        assert "## 1." in md and "## 2. Система и Сервис" in md and "## 9. Системные логи" in md

        # Timeout fallback test
        async def timeout_to_thread(fn, *args, **kwargs):
            raise asyncio.TimeoutError()

        monkeypatch.setattr(admin_snapshot.asyncio, "to_thread", timeout_to_thread)
        md_timeout = await build_admin_diagnostic_snapshot_md(engine=eng, account_id=1)
        assert "Таймаут чтения системных логов" in md_timeout
    finally:
        await dispose_test_pg_engine(eng)
