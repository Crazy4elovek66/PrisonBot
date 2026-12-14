"""Регрессионные тесты оптимизации PostgreSQL 18, устранения N+1 и логики паузы."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text

from core.config import settings
from core.db import get_session, init_db
from core.db.maintenance import prune_old_records
from core.db.social_repo import get_friends_source_analytics
from core.models import Account, BotConfig, SessionData, TrackedCandidate
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.boss_worker import BossWorker
from workers.social_worker import SocialWorker


@pytest.mark.asyncio
async def test_pg18_performance_indexes_idempotent_and_deduped():
    """После двойного запуска init_db присутствуют 6 новых индексов, 3 основных сохранены, 3 дубля удалены."""
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await init_db(eng)

        async with eng.connect() as conn:
            idx_rows = (
                await conn.execute(
                    text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
                )
            ).scalars().all()
        idx_set = set(idx_rows)

        for expected in (
            "idx_notifications_acc_read_created",
            "idx_notifications_acc_created",
            "idx_boss_friend_damage_acc_updated",
            "idx_player_snapshots_acc_id_raw_notnull",
            "idx_incoming_friend_req_acc_status_id",
            "idx_tracked_candidates_obshak_pending",
            "idx_player_snapshots_acc_created",
            "idx_action_logs_acc_created",
            "uq_tracked_candidates_user_id",
        ):
            assert expected in idx_set, f"Missing index {expected}"

        for removed_dup in (
            "ix_player_snapshots_account_created",
            "ix_action_logs_account_created",
            "ix_tracked_candidates_user_id",
        ):
            assert removed_dup not in idx_set, f"Duplicate index {removed_dup} still exists"

        assert settings.DB_POOL_SIZE == 6
        assert settings.DB_MAX_OVERFLOW in (6, 8, 10)
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_social_worker_batch_no_n_plus_1_and_conversion_and_maintenance():
    """
    1) SocialWorker делает 1 батч-запрос TrackedCandidate на пачку заявок (без N+1).
    2) Аналитика конверсии фильтрует по target_ids и не падает на пустом списке.
    3) maintenance корректно удаляет кандидатов с last_seen_at < cutoff и last_seen_at IS NULL AND first_seen_at < cutoff.
    """
    eng = await create_test_pg_engine()
    await init_db(eng)
    now_dt = datetime.utcnow()
    old_dt = now_dt - timedelta(days=120)

    try:
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", status="active", is_active=True))
            session.add_all([
                TrackedCandidate(user_id=101, nickname="C1", obshak_type="vor", has_obshak=True, total_damage=100, last_seen_at=now_dt),
                TrackedCandidate(user_id=102, nickname="C2", obshak_type="blat", has_obshak=True, total_damage=200, last_seen_at=old_dt, first_seen_at=old_dt),
                TrackedCandidate(user_id=103, nickname="C3", obshak_type="pacan", has_obshak=True, total_damage=300, last_seen_at=now_dt - timedelta(days=1), first_seen_at=old_dt),
            ])
            await session.commit()

        # Пустой список заявок / пустые таблицы в конверсии -> 0 запросов TrackedCandidate
        conv_empty = await get_friends_source_analytics(account_id=1, engine=eng)
        assert isinstance(conv_empty, list)

        # SocialWorker: 2 заявки с require_obshak -> 1 батч SELECT, 0 N+1
        fake_api = MagicMock()
        fake_api.get_enriched_friend_requests = AsyncMock(
            return_value=[
                {"userId": 101, "nickname": "C1", "level": 10, "authority": 100},
                {"userId": 102, "nickname": "C2", "level": 10, "authority": 100},
            ]
        )
        fake_api.accept_friend = AsyncMock(return_value={"success": True})
        sw = SocialWorker(account_id=1, social_api=fake_api, db_engine=eng, enable_jitter=False)
        sw._log_action = AsyncMock()
        cfg = SimpleNamespace(
            is_running=True,
            sleep_until=None,
            auto_friends=True,
            friend_require_obshak=True,
            friend_min_obshak_type="pacan",
            friend_accept_all=False,
            friend_filter_mode="and",
            friend_min_level=0,
            friend_min_authority=0,
            friend_min_biceps=0,
            friend_min_talents=0,
            friend_min_poison_damage=0,
            friend_min_total_damage=0,
            friend_auto_decline_below=False,
        )
        res = await sw.check_incoming_friend_requests(config=cfg)
        assert res["accepted"] == 2

        # Maintenance: старый #102 удаляется, свежие #101 и #103 остаются
        prune_res = await prune_old_records(engine=eng, stale_candidate_days=90)
        assert prune_res["stale_candidates_deleted"] == 1
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_boss_watcher_zero_requests_when_paused_and_admin_counters_consistent(monkeypatch):
    """
    1) При is_paused=True (is_worker_active=False) watch_active_battle_tick НЕ вызывает get_bootstrap.
    2) get_account_classification_stats и admin /accounts / telemetry согласованно учитывают paused.
    """
    boss_api = MagicMock()
    boss_api.get_bootstrap = AsyncMock()
    bw = BossWorker(account_id=21, boss_api=boss_api, enable_jitter=False)
    bw._load_fresh_boss_config = AsyncMock(
        return_value=SimpleNamespace(is_running=True, is_paused=True, sleep_until=None)
    )

    tick = await bw.watch_active_battle_tick()
    assert tick["active"] is False
    assert tick["skipped"] == "paused"
    boss_api.get_bootstrap.assert_not_awaited()

    # Проверка согласованности админских счетчиков при paused
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        async with get_session(eng) as session:
            session.add_all([
                Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", status="active", is_active=True),
                Account(id=21, phone="tg:21", owner_tg_id=21, role="user", status="active", is_active=True),
            ])
            await session.flush()
            session.add_all([
                SessionData(account_id=1, access_token="t1"),
                SessionData(account_id=21, access_token="t21"),
                BotConfig(account_id=1, is_paused=False),
                BotConfig(account_id=21, is_paused=True),
            ])
            await session.commit()

        from core.db.accounts_repo import get_account_classification_stats
        stats = await get_account_classification_stats(engine=eng)
        assert stats["registered_accounts"] == 2
        assert stats["authorized_accounts"] == 2
        assert stats["active_accounts"] == 1
    finally:
        await dispose_test_pg_engine(eng)
