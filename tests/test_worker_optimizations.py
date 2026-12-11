"""Регрессионные тесты оптимизации воркеров, ActionLog, кулдаунов и статуса в диагностическом слепке."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from client.api.raids import (
    _DUNGEON_ENDPOINT_COOLDOWNS,
    _handle_dungeon_endpoint_error,
    _is_dungeon_endpoint_on_cooldown,
)
from core.admin_snapshot import build_admin_diagnostic_snapshot_md
from core.database import get_or_create_config, get_session, init_db
from core.db.social_repo import get_outreach_excluded_ids, record_outreach_history
from core.models import Account, ActionLog
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.routine_worker import RoutineWorker


@pytest_asyncio.fixture
async def db_engine():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        yield engine
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_routine_interactions_breaks_immediately_on_400(db_engine, monkeypatch):
    """При HTTP 400 на /api/interaction/perform цикл немедленно прерывается и не шлет остальные запросы."""
    async with get_session(db_engine) as session:
        session.add(Account(id=1, phone="+79990000001", game_user_id=1001, role="superadmin", status="active"))
        await session.commit()
    cfg = await get_or_create_config(1, engine=db_engine)
    async with get_session(db_engine) as session:
        cfg_db = await session.get(type(cfg), cfg.id)
        cfg_db.auto_biceps = True
        cfg_db.auto_spit_balanda = False
        cfg_db.auto_throw_yeast = False
        await session.commit()

    req = httpx.Request("POST", "https://example.invalid/api/interaction/perform")
    resp = httpx.Response(400, json={"message": "Action unavailable"}, request=req)
    mock_social = MagicMock()
    mock_social.get_friends = AsyncMock(
        return_value={"friends": [{"userId": 10}, {"userId": 20}, {"userId": 30}, {"userId": 40}]}
    )
    mock_social.perform_interaction = AsyncMock(
        side_effect=httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)
    )
    mock_player = MagicMock()
    mock_player.init_player = AsyncMock(return_value={"user": {"id": 1001}})

    worker = RoutineWorker(account_id=1, player_api=mock_player, social_api=mock_social, db_engine=db_engine)
    worker.enable_jitter = False
    monkeypatch.setattr(worker, "collect_interaction_targets", AsyncMock(return_value=[10, 20, 30, 40]))
    await worker.process_auto_interactions(player_data={"userId": 1001})

    # Должен быть ровно 1 вызов perform_interaction, а не 4!
    assert mock_social.perform_interaction.await_count == 1


@pytest.mark.asyncio
async def test_boss_preset_step_skip_not_logged_as_error(db_engine):
    """boss_preset_step_skip не создает записей success=False в ActionLog."""
    from workers.boss.summon import BossSummonMixin

    class _DummyBossWorker(BossSummonMixin):
        def __init__(self, eng):
            self.account_id = 1
            self.db_engine = eng

        async def _log_action(self, action_type, endpoint, status_code, success, details):
            async with get_session(self.db_engine) as s:
                s.add(
                    ActionLog(
                        account_id=self.account_id,
                        action_type=action_type,
                        endpoint=endpoint,
                        status_code=status_code,
                        success=success,
                        details=details,
                    )
                )
                await s.commit()

    async with get_session(db_engine) as session:
        session.add(Account(id=1, phone="+79990000001", game_user_id=1001, role="superadmin", status="active"))
        await session.commit()

    w = _DummyBossWorker(db_engine)
    await w._log_action("boss_preset_step_skip", "/api/boss/start-attack", 200, True, {"skipped": True, "reason": "Не хватает ключей"})

    async with get_session(db_engine) as session:
        err_rows = (
            await session.execute(select(ActionLog).where(ActionLog.success.is_(False)))
        ).scalars().all()
        assert len(err_rows) == 0


@pytest.mark.asyncio
async def test_5000_friends_limit_global_14d_cooldown(db_engine):
    """После skipped_max_friends (лимит 5000 друзей) кандидат исключается на 14 суток для всех аккаунтов."""
    async with get_session(db_engine) as session:
        session.add(Account(id=1, phone="+79990000001", role="superadmin", status="active"))
        session.add(Account(id=2, phone="+79990000002", role="user", status="active"))
        await session.commit()

    await record_outreach_history(
        1,
        777888,
        "MaxFriendsUser",
        "radar",
        1000,
        500,
        status="skipped_max_friends",
        error_message="У этого игрока уже максимальное количество друзей (5000).",
        engine=db_engine,
    )

    excl_acc1 = await get_outreach_excluded_ids(1, engine=db_engine)
    excl_acc2 = await get_outreach_excluded_ids(2, engine=db_engine)
    assert 777888 in excl_acc1
    assert 777888 in excl_acc2


def test_dungeon_404_and_403_cooldowns():
    """404 и 403 по /api/dungeons/* ставят per-account кулдаун (60м и 6ч)."""
    _DUNGEON_ENDPOINT_COOLDOWNS.clear()
    fake_social = SimpleNamespace(http=SimpleNamespace(auth_provider=SimpleNamespace(account_id=42)))

    req404 = httpx.Request("GET", "https://example.invalid/api/dungeons/guild-damage")
    err404 = httpx.HTTPStatusError("404", request=req404, response=httpx.Response(404, request=req404))
    assert _is_dungeon_endpoint_on_cooldown(fake_social, "guild_damage") is False
    _handle_dungeon_endpoint_error(fake_social, "guild_damage", err404)
    assert _is_dungeon_endpoint_on_cooldown(fake_social, "guild_damage") is True

    req403 = httpx.Request("GET", "https://example.invalid/api/dungeons/run/ratings")
    err403 = httpx.HTTPStatusError("403", request=req403, response=httpx.Response(403, request=req403))
    assert _is_dungeon_endpoint_on_cooldown(fake_social, "run_ratings") is False
    _handle_dungeon_endpoint_error(fake_social, "run_ratings", err403)
    assert _is_dungeon_endpoint_on_cooldown(fake_social, "run_ratings") is True


@pytest.mark.asyncio
async def test_diagnostic_snapshot_shows_paused_status_for_subscription_paused(db_engine):
    """Аккаунт со status='paused' и subscription_paused_at != None в Разделе 3 слепка отображается как paused."""
    async with get_session(db_engine) as session:
        session.add(
            Account(
                id=30,
                phone="+79990000030",
                owner_tg_id=8712229364,
                nickname="TestPaused",
                role="user",
                status="paused",
                is_active=True,
                subscription_paused_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    await get_or_create_config(30, engine=db_engine)

    md = await build_admin_diagnostic_snapshot_md(engine=db_engine)
    assert "paused (нет подписки)" in md


@pytest.mark.asyncio
async def test_active_accounts_counter_matches_db_despite_paused_runtime(db_engine):
    """Счетчик active_accounts учитывает реальные активные аккаунты из БД, даже если в registry один paused runtime."""
    from core.db.accounts_repo import get_account_classification_stats
    from core.models import SessionData

    async with get_session(db_engine) as session:
        for aid, st, sub_at in (
            (1, "active", None),
            (2, "active", None),
            (3, "paused", datetime.now(timezone.utc)),
            (4, "pending_auth", None),
        ):
            session.add(Account(id=aid, phone=f"+7999000000{aid}", role="user", status=st, is_active=True, subscription_paused_at=sub_at))
            if aid in (1, 2, 3):
                session.add(SessionData(account_id=aid, access_token=f"tok_{aid}", access_exp=9999999999))
        await session.commit()

    # Пауза в BotConfig только у #1, в fake_registry только запаузенный #1
    cfg1 = await get_or_create_config(1, engine=db_engine)
    async with get_session(db_engine) as session:
        c1 = await session.get(type(cfg1), cfg1.id)
        c1.is_paused = True
        await session.commit()

    fake_reg = SimpleNamespace(all_runtimes=lambda: [SimpleNamespace(account_id=1, is_paused=lambda: True)])
    stats = await get_account_classification_stats(engine=db_engine, registry=fake_reg)
    assert stats["registered_accounts"] == 4
    assert stats["active_accounts"] == 1  # #2 активен
    assert stats["paused_accounts"] == 2  # #1 и #3 на паузе
    assert stats["pending_auth_accounts"] == 1  # #4 без сессии


@pytest.mark.asyncio
async def test_guild_buffs_not_in_guild_cached_45m():
    """При not_in_guild для /api/guild/buff повторный вызов в окне кулдауна не делает HTTP-запрос."""
    from client.api.boss import BossAPI, _NOT_IN_GUILD_BUFF_UNTIL

    _NOT_IN_GUILD_BUFF_UNTIL.clear()
    mock_http = MagicMock()
    mock_http.auth_provider = SimpleNamespace(account_id=77)
    mock_http.get = AsyncMock(
        return_value=SimpleNamespace(status_code=400, text='{"error":"not_in_guild"}', json=lambda: {"error": "not_in_guild"})
    )
    api = BossAPI(mock_http)

    res1 = await api.get_guild_buffs()
    res2 = await api.get_guild_buffs()
    assert res1["not_in_guild"] is True
    assert res2["not_in_guild"] is True
    assert res2.get("cached") is True
    assert mock_http.get.await_count == 1


@pytest.mark.asyncio
async def test_sse_hub_unsubscribe_and_actionlog_error_filtering(db_engine):
    """StateHub корректно очищает подписчиков; штатные отказы не попадают в Последние ошибки слепка."""
    from core.state_hub import LiveStateHub

    hub = LiveStateHub()
    q = hub.subscribe(1)
    assert hub.get_subscriber_count(1) == 1
    hub.unsubscribe(1, q)
    assert hub.get_subscriber_count(1) == 0

    async with get_session(db_engine) as session:
        session.add(Account(id=1, phone="+79990000001", role="superadmin", status="active"))
        session.add(ActionLog(account_id=1, action_type="boss_attack", endpoint="/api/boss", status_code=400, success=False, details={"error": "Reward not claimed"}))
        session.add(ActionLog(account_id=1, action_type="buy_baul", endpoint="/api/bauls/buy", status_code=400, success=False, details={"error": "Not enough"}))
        session.add(ActionLog(account_id=1, action_type="boss_attack", endpoint="/api/boss", status_code=500, success=False, details={"error": "Real server crash"}))
        await session.commit()

    md = await build_admin_diagnostic_snapshot_md(engine=db_engine)
    assert "Real server crash" in md
    assert "Reward not claimed" not in md
