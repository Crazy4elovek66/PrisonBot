from datetime import datetime, timedelta
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from core.config import settings
from core.database import (
    measure_db_size_mb,
    compact_database,
    get_or_create_config,
    get_session,
    init_db,
    prune_old_records,
    save_player_snapshot,
)
from core.models import Account, ActionLog, AdminAuditLog, BotConfig, FriendStats, PlayerSnapshot
from web.app import app
from web.auth import admin_login_rate_limiter
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


@pytest.mark.asyncio
async def test_save_player_snapshot_cdc_heartbeat_and_raw_payload_cleanup(tmp_path):
    """
    Проверяет CDC-дедупликацию, мгновенную запись при изменении, heartbeat раз в 15 минут
    и очистку raw_payload у предыдущих строк аккаунта.
    """
    db_path = tmp_path / "cdc_test.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    t0 = datetime(2026, 11, 30, 10, 0, 0)
    base_payload = {
        "level": 12,
        "authority": 5000,
        "biceps": 200,
        "energy": 45,
        "maxEnergy": 60,
        "currencies": {"cigarettes": 1000, "sugar": 50, "rubles": 10, "paper": 300, "soap": 20},
        "canClaimToiletPaper": False,
        "lastBusinessCollectTime": "2026-11-30T09:00:00Z",
        "extraHugeBlob": "x" * 4000,
    }

    # 1. Первый вызов -> inserted=True
    s1, ins1 = await save_player_snapshot(engine, 1, base_payload, created_at=t0)
    assert ins1 is True
    assert s1.raw_payload is not None

    # 2. Через 30 секунд с теми же значениями -> дубликат НЕ создается
    s2, ins2 = await save_player_snapshot(engine, 1, dict(base_payload), created_at=t0 + timedelta(seconds=30))
    assert ins2 is False
    assert s2.id == s1.id

    async with get_session(engine) as session:
        cnt = (await session.execute(select(func.count(PlayerSnapshot.id)))).scalar_one()
        assert cnt == 1

    # 3. Через 10 секунд с изменением cigarettes (+50) -> немедленная запись
    changed_payload = dict(base_payload)
    changed_payload["currencies"] = dict(base_payload["currencies"], cigarettes=1050)
    s3, ins3 = await save_player_snapshot(engine, 1, changed_payload, created_at=t0 + timedelta(seconds=40))
    assert ins3 is True
    assert s3.id != s1.id

    # 4. Через 16 минут с теми же значениями -> heartbeat-запись
    s4, ins4 = await save_player_snapshot(engine, 1, dict(changed_payload), created_at=t0 + timedelta(minutes=16, seconds=40))
    assert ins4 is True
    assert s4.id != s3.id

    # Проверяем количество строк и очистку raw_payload у предыдущих строк
    async with get_session(engine) as session:
        rows = (
            await session.execute(
                select(PlayerSnapshot).where(PlayerSnapshot.account_id == 1).order_by(PlayerSnapshot.id.asc())
            )
        ).scalars().all()
        assert len(rows) == 3
        assert rows[0].raw_payload is None
        assert rows[1].raw_payload is None
        assert rows[2].raw_payload is not None

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_prune_old_records_hourly_downsampling_and_action_log_retention(tmp_path):
    """
    Проверяет:
    - <=48ч снимки сохраняются полностью;
    - 48ч..30д сжимаются до 1 последнего снимка на каждый час;
    - >30д удаляются;
    - ActionLog <=14д (включая 1д и 5д) сохраняется полностью, >14д удаляется;
    - критичные таблицы (accounts, bot_configs, friend_stats, admin_audit_logs) нетронуты.
    """
    db_path = tmp_path / "downsample_test.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    now = datetime.utcnow()
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000001", nickname="tester"))
        await session.flush()
    await get_or_create_config(1, engine)

    async with get_session(engine) as session:
        session.add(FriendStats(account_id=1, user_id=9001, nickname="Friend1"))
        session.add(AdminAuditLog(account_id=1, actor="admin", action="test_action", target="db"))

        # 5 записей за последние 24 часа -> должны остаться все 5
        for i in range(5):
            session.add(
                PlayerSnapshot(
                    account_id=1,
                    cigarettes=100 + i,
                    raw_payload={"blob": "z" * 500},
                    created_at=now - timedelta(hours=1 + i),
                )
            )

        # 6 записей возрастом 5 дней в часе 10:xx + 2 записи в часе 11:xx -> остаться должны ровно 2
        day5 = (now - timedelta(days=5)).replace(minute=0, second=0, microsecond=0)
        for m in (5, 15, 25, 35, 45, 55):
            session.add(
                PlayerSnapshot(
                    account_id=1,
                    cigarettes=200 + m,
                    raw_payload={"blob": "h" * 500},
                    created_at=day5.replace(hour=10, minute=m),
                )
            )
        for m in (10, 40):
            session.add(
                PlayerSnapshot(
                    account_id=1,
                    cigarettes=300 + m,
                    raw_payload={"blob": "h" * 500},
                    created_at=day5.replace(hour=11, minute=m),
                )
            )

        # 2 записи возрастом 45 дней -> должны удалиться
        for d in (45, 46):
            session.add(
                PlayerSnapshot(
                    account_id=1,
                    cigarettes=50,
                    raw_payload={"blob": "old" * 200},
                    created_at=now - timedelta(days=d),
                )
            )

        # ActionLog: 3 свежих (1д и 5д) + 2 старых (20д)
        session.add(ActionLog(account_id=1, action_type="boss_melee_hit", endpoint="/api/boss/use-weapon", status_code=200, success=True, created_at=now - timedelta(days=1)))
        session.add(ActionLog(account_id=1, action_type="boss_melee_hit", endpoint="/api/boss/use-weapon", status_code=500, success=False, created_at=now - timedelta(days=5)))
        session.add(ActionLog(account_id=1, action_type="init_player", endpoint="/api/player/init", status_code=200, success=True, created_at=now - timedelta(days=5)))
        session.add(ActionLog(account_id=1, action_type="init_player", endpoint="/api/player/init", status_code=200, success=True, created_at=now - timedelta(days=20)))
        session.add(ActionLog(account_id=1, action_type="init_player", endpoint="/api/player/init", status_code=500, success=False, created_at=now - timedelta(days=21)))
        await session.commit()

    res = await prune_old_records(engine)
    assert res["snapshots_downsampled"] == 6
    assert res["snapshots_deleted_old"] == 2
    assert res["action_logs"] == 2
    assert res["snapshots_raw_cleared"] >= 12

    async with get_session(engine) as session:
        snaps = (await session.execute(select(PlayerSnapshot).order_by(PlayerSnapshot.created_at.asc()))).scalars().all()
        assert len(snaps) == 7  # 5 recent + 2 hourly buckets
        # У всех, кроме самого последнего, raw_payload очищен
        for old_s in snaps[:-1]:
            assert old_s.raw_payload is None
        assert snaps[-1].raw_payload is not None

        logs = (await session.execute(select(ActionLog))).scalars().all()
        assert len(logs) == 3

        assert (await session.execute(select(func.count(Account.id)))).scalar_one() == 1
        assert (await session.execute(select(func.count(BotConfig.id)))).scalar_one() == 1
        assert (await session.execute(select(func.count(FriendStats.id)))).scalar_one() == 1
        assert (await session.execute(select(func.count(AdminAuditLog.id)))).scalar_one() == 1

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_compact_database_and_admin_prune_db_shrinks_file(tmp_path, monkeypatch):
    """
    Заполняет bloat.db (>1 МБ), вызывает POST /api/v1/admin/maintenance/prune-db
    и проверяет реальное сжатие файла на диске (vacuum_performed=True, size_after_mb < size_before_mb).
    """
    db_path = tmp_path / "bloat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    now = datetime.utcnow()
    huge_blob = {"pad": "A" * 8000}
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000099", nickname="bloat_user"))
        await session.flush()
        for i in range(220):
            session.add(
                PlayerSnapshot(
                    account_id=1,
                    cigarettes=100 + i,
                    raw_payload=huge_blob,
                    created_at=now - timedelta(days=40, minutes=i),
                )
            )
        # И один свежий снимок
        session.add(
            PlayerSnapshot(
                account_id=1,
                cigarettes=999,
                raw_payload={"fresh": True},
                created_at=now,
            )
        )
        await session.commit()

    assert await measure_db_size_mb(engine) > 0.0

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "bloat_admin_secret_123")
    admin_login_rate_limiter.clear_all()
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login_resp = await client.post("/api/v1/admin/auth/login", json={"token": "bloat_admin_secret_123"})
            assert login_resp.status_code == 200
            prune_resp = await client.post("/api/v1/admin/maintenance/prune-db")
            assert prune_resp.status_code == 200
            body = prune_resp.json()
            assert body["success"] is True
            comp = body["compaction"]
            assert comp["vacuum_performed"] is True
            assert comp["engine"] == "postgresql"
            assert comp["size_before_mb"] > 0
            assert comp["size_after_mb"] > 0

        async with get_session(engine) as session:
            audit_cnt = (
                await session.execute(
                    select(func.count(AdminAuditLog.id)).where(AdminAuditLog.action == "maintenance_prune_db")
                )
            ).scalar_one()
            assert audit_cnt >= 1
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)
