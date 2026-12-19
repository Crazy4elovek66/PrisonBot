"""
Sprint OPT-4: Нормализация игровых воркеров, устранение дублей запросов и гигиена.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.database import get_or_create_config, get_session, init_db
from core.models import Account, BossPreset, BotConfig
from core.server_health import ServerHealthMonitor
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.boss_worker import BossWorker
from workers.fartovy_worker import FartovyWorker, _parse_iso_utc_safe
from workers.routine_worker import MSK_TZ, RoutineWorker
from workers.sled_worker import SledWorker
from workers.social_worker import SocialWorker
from workers.zaruby_worker import ZarubyWorker


def _make_http_error(
    status_code: int,
    body: str,
    url: str = "https://oldprison-prod.luckygem.online/api/test",
) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", url)
    resp = httpx.Response(status_code, text=body, request=req)
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=resp)


async def _create_test_account(engine, account_id: int) -> None:
    async with get_session(engine) as session:
        session.add(
            Account(
                id=account_id,
                phone=f"+7999000{account_id:04d}",
                nickname=f"TestAcc{account_id}",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_boss_invalid_boss_or_mode_cooldown_prevents_retry():
    boss_api = MagicMock()
    boss_api.get_bootstrap = AsyncMock(return_value={"state": "idle", "bosses": [{"id": 2, "keys": 5, "unlocked": True}]})
    boss_api.get_all_bosses = AsyncMock(
        return_value=[{"id": 2, "isLocked": False, "canAttack": True, "access": {"available": True}}]
    )
    boss_api.start_battle = AsyncMock(
        side_effect=_make_http_error(
            400,
            '{"error":"Invalid boss or mode"}',
            "https://oldprison-prod.luckygem.online/api/boss/start-attack",
        )
    )

    worker = BossWorker(account_id=101, boss_api=boss_api, db_engine=None, enable_jitter=False)
    cfg = SimpleNamespace(
        is_paused=False,
        sleep_enabled=False,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_targets=[{"bossId": 2, "mode": "pacansky"}],
        boss_auto_buy_keys=False,
        auto_combo_enabled=False,
    )
    bootstrap = {"state": "idle", "bosses": [{"id": 2, "isLocked": False, "canAttack": True}]}
    results1 = {"errors": []}

    ok1, _, _ = await worker._try_summon_next_boss(
        bootstrap=bootstrap,
        config=cfg,
        prisons_data=None,
        active_preset=None,
        preset_steps=[],
        results=results1,
    )
    assert ok1 is False
    assert boss_api.start_battle.await_count == 1
    assert (2, "pacansky") in worker._invalid_boss_mode_cooldowns

    # На следующем тике эта пара на кулдауне — повторный POST /api/boss/start-attack не уходит
    results2 = {"errors": []}
    ok2, _, _ = await worker._try_summon_next_boss(
        bootstrap=bootstrap,
        config=cfg,
        prisons_data=None,
        active_preset=None,
        preset_steps=[],
        results=results2,
    )
    assert ok2 is False
    assert boss_api.start_battle.await_count == 1


@pytest.mark.asyncio
async def test_scheduled_multistep_boss_preset_stays_running_after_step1():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        await _create_test_account(engine, 202)
        now_utc = datetime.now(timezone.utc)
        now_msk = now_utc.astimezone(MSK_TZ)
        sched_hhmm = now_msk.strftime("%H:%M")

        cfg = await get_or_create_config(202, engine)
        async with get_session(engine) as session:
            row = await session.get(BotConfig, cfg.id)
            row.is_paused = False
            row.sleep_enabled = False
            preset = BossPreset(
                account_id=202,
                name="TwoStep",
                items=[
                    {"bossId": 2, "bossName": "Кирпич", "mode": "pacansky", "count": 1},
                    {"bossId": 2, "bossName": "Кирпич", "mode": "pacansky", "count": 1},
                ],
                daily_enabled=True,
                schedule_time_msk=sched_hhmm,
                last_run_date_msk=None,
                is_running=False,
                current_step_index=0,
            )
            session.add(preset)
            await session.commit()
            preset_id = preset.id

        boss_api = MagicMock()
        boss_api.get_bootstrap = AsyncMock(
            return_value={
                "state": "idle",
                "bosses": [{"id": 1, "keys": 5, "unlocked": True}, {"id": 2, "keys": 5, "unlocked": True}],
            }
        )
        boss_api.get_boss_list = AsyncMock(
            return_value={"bosses": [{"id": 1, "keys": 5, "unlocked": True}, {"id": 2, "keys": 5, "unlocked": True}]}
        )
        boss_api.start_attack = AsyncMock(return_value={"success": True, "session": {"id": "s1", "bossId": 1}})

        worker = BossWorker(account_id=202, boss_api=boss_api, db_engine=engine, enable_jitter=False)
        worker.run_cycle = AsyncMock(return_value={"status": "ok", "summoned": True})

        res = await worker.check_scheduled_presets(now_utc=now_utc)
        assert res is not None

        async with get_session(engine) as session:
            p_after = await session.get(BossPreset, preset_id)
            assert p_after is not None
            assert p_after.is_running is True
            assert p_after.last_run_date_msk == now_msk.strftime("%Y-%m-%d")
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_zaruby_mode_locked_and_limit_reached_backoff():
    api = MagicMock()
    api.get_state = AsyncMock(
        return_value={
            "active": False,
            "current": None,
            "modes": [{"tier": "medium", "locked": False}, {"tier": "easy", "locked": False}],
            "limits": {"medium": {"remaining": 3}, "easy": {"remaining": 3}},
        }
    )
    api.start_zarub = AsyncMock(return_value={"success": False, "error": "mode_locked"})

    worker = ZarubyWorker(account_id=303, zaruby_api=api, db_engine=None)
    cfg = SimpleNamespace(is_paused=False, sleep_enabled=False, auto_zaruby_enabled=True, auto_zaruby_tier="medium")

    res1 = await worker.run_cycle(config=cfg)
    assert res1.get("started") is False
    assert api.start_zarub.await_count == 1
    assert worker._start_backoff_until > 0

    # Следующий тик с тем же тиром пропускает start_zarub
    res2 = await worker.run_cycle(config=cfg)
    assert res2.get("started") is False
    assert api.start_zarub.await_count == 1

    # Смена тира сбрасывает backoff и позволяет попробовать другой тир
    api.start_zarub = AsyncMock(side_effect=_make_http_error(400, '{"error":"limit_reached"}'))
    cfg_easy = SimpleNamespace(is_paused=False, sleep_enabled=False, auto_zaruby_enabled=True, auto_zaruby_tier="easy")
    res3 = await worker.run_cycle(config=cfg_easy)
    assert res3.get("started") is False
    assert api.start_zarub.await_count == 1
    assert worker._start_backoff_tier == "easy"
    assert worker._start_backoff_until > 0


@pytest.mark.asyncio
async def test_sled_http_400_sets_backoff_and_skips_next_tick(monkeypatch):
    from core.event_lifecycle import event_lifecycle_service

    monkeypatch.setattr(event_lifecycle_service, "is_event_active", lambda name: True)

    api = MagicMock()
    api.get_state = AsyncMock(side_effect=_make_http_error(400, '{"error":"bad_request"}'))

    worker = SledWorker(account_id=404, sled_api=api, db_engine=None, inter_race_delay_sec=0.0)
    cfg = SimpleNamespace(is_paused=False, sleep_enabled=False, auto_sled_enabled=True, sled_push_power="normal")

    res1 = await worker.run_cycle(config=cfg)
    assert res1.get("status") == "backoff"
    assert api.get_state.await_count == 1

    # Следующий тик пропускается без вызова API
    res2 = await worker.run_cycle(config=cfg)
    assert res2 == {"status": "skipped", "reason": "backoff_400"}
    assert api.get_state.await_count == 1


def test_fartovy_naive_iso_parsed_as_utc():
    dt = _parse_iso_utc_safe("2026-12-19T12:00:00")
    assert dt.tzinfo == timezone.utc
    assert dt.hour == 12
    assert dt.minute == 0

    dt_z = _parse_iso_utc_safe("2026-12-19T15:30:00Z")
    assert dt_z.tzinfo == timezone.utc
    assert dt_z.hour == 15
    assert dt_z.minute == 30


@pytest.mark.asyncio
async def test_fartovy_terminal_400_breaks_immediately_and_notifier_failure_isolated():
    api = MagicMock()
    api.get_state = AsyncMock(
        return_value={
            "state": {
                "greenMatches": 0,
                "freeSpins": 0,
                "bonusActive": True,
                "bonusBoxesRemaining": 2,
                "bonusBoxes": [{"id": 1, "opened": False}, {"id": 2, "opened": False}],
            }
        }
    )
    api.open_bonus_box = AsyncMock(side_effect=_make_http_error(400, '{"error":"no_active_bonus"}'))

    broken_notifier = MagicMock()
    broken_notifier.notify = AsyncMock(side_effect=RuntimeError("tg down"))

    worker = FartovyWorker(
        account_id=505,
        fartovy_api=api,
        notifier=broken_notifier,
        db_engine=None,
        enable_jitter=False,
    )
    cfg = SimpleNamespace(is_paused=False, sleep_enabled=False, auto_fartovy_enabled=True, auto_fartovy_green_matches=True)

    res = await worker.run_cycle(config=cfg)
    assert res["status"] == "ok"
    assert api.open_bonus_box.await_count == 1


@pytest.mark.asyncio
async def test_social_worker_no_duplicate_monthly_or_friend_ids_and_safe_notifier():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        await _create_test_account(engine, 606)
        cfg = await get_or_create_config(606, engine)
        async with get_session(engine) as session:
            row = await session.get(BotConfig, cfg.id)
            row.is_paused = False
            row.auto_events = True
            row.auto_gifts = True
            row.auto_friend_requests = False
            row.auto_friend_outreach = False
            await session.commit()

        api = MagicMock()
        api.get_all_friend_profiles = AsyncMock(return_value=[{"userId": 1001, "nickname": "Bro", "authority": 500}])
        api.get_all_friend_ids = AsyncMock(return_value={1001, 1002})
        api.get_gifts_inbox = AsyncMock(return_value={"gifts": [{"id": 77, "fromUserId": 1001}]})
        api.claim_gift = AsyncMock(return_value={"success": True})
        api.get_monthly_state = AsyncMock(return_value={"claimableTiers": [1]})

        broken_notifier = MagicMock()
        broken_notifier.notify = AsyncMock(side_effect=RuntimeError("tg failed"))

        worker = SocialWorker(account_id=606, social_api=api, notifier=broken_notifier, db_engine=engine, enable_jitter=False)
        res = await worker.run_cycle()

        assert res["gifts_claimed"] == 1
        assert api.get_monthly_state.await_count == 0
        assert api.get_all_friend_ids.await_count == 0
        assert broken_notifier.notify.await_count == 1
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_routine_worker_skips_force_init_after_tp_claimed_and_safe_notifier():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        await _create_test_account(engine, 707)
        cfg = await get_or_create_config(707, engine)
        async with get_session(engine) as session:
            row = await session.get(BotConfig, cfg.id)
            row.is_paused = False
            row.auto_toilet_paper = True
            row.auto_business = False
            row.auto_beard = False
            row.auto_podogrev = False
            row.auto_podogrev_send = False
            row.auto_katala = False
            row.auto_events = False
            row.auto_kolsik = False
            await session.commit()

        init_calls: list[bool] = []

        async def _fake_init_player(force: bool = False):
            init_calls.append(bool(force))
            return {
                "userId": 707,
                "level": 10,
                "authority": 100,
                "energy": 50,
                "maxEnergy": 100,
                "canClaimToiletPaper": len(init_calls) == 1,
                "currencies": {"rubles": 100, "paper": 5},
            }

        player_api = MagicMock()
        player_api.init_player = AsyncMock(side_effect=_fake_init_player)
        player_api.claim_toilet_paper = AsyncMock(return_value={"success": True, "balance": 6})

        broken_notifier = MagicMock()
        broken_notifier.notify = AsyncMock(side_effect=RuntimeError("tg failed"))

        worker = RoutineWorker(
            account_id=707,
            player_api=player_api,
            notifier=broken_notifier,
            db_engine=engine,
            enable_jitter=False,
        )

        res1 = await worker.run_cycle()
        assert res1["toilet_paper_claimed"] is True
        assert init_calls == [True]
        assert broken_notifier.notify.await_count == 1

        # Повторный цикл в тот же день МСК: force=False!
        res2 = await worker.run_cycle()
        assert res2["toilet_paper_claimed"] is False
        assert init_calls == [True, False]
    finally:
        await dispose_test_pg_engine(engine)


def test_server_health_scoped_states_capped_at_256():
    mon = ServerHealthMonitor()
    for i in range(300):
        mon._record_scoped_failure_unlocked(
            f"proxy_{i}",
            "default",
            immediate=False,
            reason="test",
            now_mono=float(i),
        )
    assert len(mon._scoped_states) <= 256
    assert ("proxy_0", "default") not in mon._scoped_states
    assert ("proxy_299", "default") in mon._scoped_states
