import sys
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import pytest_asyncio
import httpx
from sqlalchemy import select
from core.database import get_engine, init_db, get_session
from core.models import Account, SessionData, PlayerSnapshot, ActionLog, BotConfig
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from client.api.player import PlayerAPI
from workers.routine_worker import RoutineWorker


@pytest_asyncio.fixture
async def worker_setup():
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        acc = Account(phone="+79998887766", nickname="WorkerHero")
        session.add(acc)
        await session.flush()
        sess = SessionData(
            account_id=acc.id,
            access_token="mock_valid_token",
            access_exp=9999999999,
        )
        session.add(sess)
        cfg = BotConfig(
            account_id=acc.id,
            auto_toilet_paper=True,
            auto_business=True,
            auto_beard=True,
            auto_podogrev=True,
        )
        session.add(cfg)
        acc_id = acc.id
    yield engine, acc_id
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_routine_worker_full_cycle_with_paper(worker_setup):
    """Проверка выполнения полного цикла, когда туалетная бумага и бизнесы готовы к сбору."""
    engine, acc_id = worker_setup
    calls = []

    # Бизнесы собраны 9 часов назад (> 480 минут)
    five_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=9)).isoformat()

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/player/init":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "level": 15,
                    "authority": 12500,
                    "biceps": 45,
                    "energy": 80,
                    "maxEnergy": 100,
                    "canClaimToiletPaper": True,
                    "lastBusinessCollectTime": five_hours_ago,
                    "currencies": {
                        "cigarettes": 300,
                        "sugar": 50,
                        "rubles": 100,
                        "paper": 5,
                        "soap": 2,
                    },
                },
            )
        elif request.url.path == "/api/daily/toilet-paper":
            return httpx.Response(200, json={"success": True, "balance": 6})
        elif request.url.path == "/api/player/business/all":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "lastCollectTime": five_hours_ago,
                    "playerBusinesses": [{"id": 1, "level": 2}],
                },
            )
        elif request.url.path == "/api/player/business/collect":
            return httpx.Response(200, json={"success": True, "rewards": {"cigarettes": 50}})
        elif request.url.path == "/api/beard/update":
            return httpx.Response(200, json={"success": True, "beardPhase": 1})
        elif request.url.path == "/api/podogrev/collect/all":
            return httpx.Response(200, json={"success": True, "appliedEnergy": 10, "leftQuota": 5})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)

    worker = RoutineWorker(
        account_id=acc_id,
        player_api=player_api,
        db_engine=engine,
        enable_jitter=False,
    )

    cycle_result = await worker.run_cycle()

    assert cycle_result["snapshot_saved"] is True
    assert cycle_result["toilet_paper_claimed"] is True
    assert cycle_result["business_collected"] is True
    assert cycle_result["beard_updated"] is True
    assert cycle_result["podogrev_collected"] is True
    assert len(cycle_result["errors"]) == 0

    assert ("POST", "/api/player/init") in calls
    assert ("POST", "/api/daily/toilet-paper") in calls
    assert ("GET", "/api/player/business/all") in calls
    assert ("POST", "/api/player/business/collect") in calls
    assert ("POST", "/api/beard/update") in calls
    assert ("POST", "/api/podogrev/collect/all") in calls

    async with get_session(engine) as session:
        stmt = select(PlayerSnapshot).where(PlayerSnapshot.account_id == acc_id)
        snaps = (await session.execute(stmt)).scalars().all()
        assert len(snaps) == 1
        s = snaps[0]
        assert s.level == 15
        assert s.authority == 12500
        assert s.paper == 5
        assert s.can_claim_toilet_paper is True

        log_stmt = select(ActionLog).where(ActionLog.account_id == acc_id)
        logs = (await session.execute(log_stmt)).scalars().all()
        action_types = [l.action_type for l in logs]
        assert "init_player" in action_types
        assert "claim_toilet_paper" in action_types
        assert "collect_business" in action_types
        assert "update_beard" in action_types
        assert "collect_podogrev" in action_types


@pytest.mark.asyncio
async def test_routine_worker_skips_paper_when_not_ready(worker_setup):
    """Проверка пропуска сбора туалетной бумаги, когда canClaimToiletPaper = False."""
    engine, acc_id = worker_setup
    calls = []

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/player/init":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "level": 10,
                    "authority": 5000,
                    "biceps": 20,
                    "energy": 50,
                    "maxEnergy": 100,
                    "canClaimToiletPaper": False,
                    "currencies": {},
                },
            )
        elif request.url.path == "/api/player/business/all":
            return httpx.Response(200, json={"success": True, "playerBusinesses": []})
        elif request.url.path == "/api/beard/update":
            return httpx.Response(200, json={"success": True, "beardPhase": 0})
        elif request.url.path == "/api/podogrev/collect/all":
            return httpx.Response(200, json={"success": True, "appliedEnergy": 0})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)

    worker = RoutineWorker(
        account_id=acc_id,
        player_api=player_api,
        db_engine=engine,
        enable_jitter=False,
    )

    cycle_result = await worker.run_cycle()

    assert cycle_result["snapshot_saved"] is True
    assert cycle_result["toilet_paper_claimed"] is False
    assert ("POST", "/api/daily/toilet-paper") not in calls


@pytest.mark.asyncio
async def test_routine_worker_skips_business_on_cooldown(worker_setup):
    """Тест пропуска сбора бизнесов, если lastCollectTime был 10 минут назад (< 60 минут)."""
    engine, acc_id = worker_setup
    calls = []

    ten_minutes_ago = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"success": True, "canClaimToiletPaper": False})
        elif request.url.path == "/api/player/business/all":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "lastCollectTime": ten_minutes_ago,
                    "playerBusinesses": [{"id": 1, "level": 1}],
                },
            )
        elif request.url.path == "/api/beard/update":
            return httpx.Response(200, json={"success": True})
        elif request.url.path == "/api/podogrev/collect/all":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)

    worker = RoutineWorker(
        account_id=acc_id,
        player_api=player_api,
        db_engine=engine,
        enable_jitter=False,
    )

    cycle_result = await worker.run_cycle()

    # Сбор бизнесов должен быть пропущен
    assert cycle_result["business_collected"] is False
    assert ("POST", "/api/player/business/collect") not in calls


@pytest.mark.asyncio
async def test_routine_worker_handles_business_400_gracefully(worker_setup):
    """Тест обработки 400 Bad Request от сервера при сборе бизнесов: запись в ActionLog и продолжение цикла."""
    engine, acc_id = worker_setup
    calls = []

    nine_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=9)).isoformat()

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"success": True, "canClaimToiletPaper": False})
        elif request.url.path == "/api/player/business/all":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "lastCollectTime": nine_hours_ago,
                    "playerBusinesses": [{"id": 1, "level": 2}],
                },
            )
        elif request.url.path == "/api/player/business/collect":
            # Сервер отвечает 400 Bad Request
            return httpx.Response(400, json={"success": False, "message": "cooldown_not_passed"})
        elif request.url.path == "/api/beard/update":
            return httpx.Response(200, json={"success": True})
        elif request.url.path == "/api/podogrev/collect/all":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)

    worker = RoutineWorker(
        account_id=acc_id,
        player_api=player_api,
        db_engine=engine,
        enable_jitter=False,
    )

    cycle_result = await worker.run_cycle()

    # Цикл не должен упасть!
    assert cycle_result["business_collected"] is False
    assert cycle_result["beard_updated"] is True
    assert cycle_result["podogrev_collected"] is True
    assert any("collect_business (HTTP 400)" in e for e in cycle_result["errors"])

    # Проверяем запись в ActionLog с success=False и status_code=400
    async with get_session(engine) as session:
        log_stmt = select(ActionLog).where(
            ActionLog.account_id == acc_id,
            ActionLog.action_type == "collect_business"
        )
        log = (await session.execute(log_stmt)).scalar_one_or_none()
        assert log is not None
        assert log.success is False
        assert log.status_code == 400
        assert "cooldown_not_passed" in str(log.details)


@pytest.mark.asyncio
async def test_routine_worker_auto_kolsik_roll(worker_setup):
    """
    Тест автопокупки у Кольщика в RoutineWorker:
    1. При auto_kolsik=True и kolsik_currency="rubles" отправляется POST /api/kolsik/roll и создается Notification.
    2. При auto_kolsik=False прокрутка не выполняется.
    """
    from core.models import Notification

    engine, acc_id = worker_setup
    calls = []

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={
                "success": True,
                "canClaimToiletPaper": False,
                "currencies": {"paper": 50, "rubles": 30},
            })
        elif request.url.path == "/api/kolsik/roll":
            return httpx.Response(200, json={
                "success": True,
                "reward": {"id": 12, "name": "Звезда воровская", "cardPreviewUrl": "assets/tattoos/star.png"}
            })
        elif request.url.path == "/api/beard/update":
            return httpx.Response(200, json={"success": True})
        elif request.url.path == "/api/podogrev/collect/all":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)

    # 1. auto_kolsik = True, kolsik_currency = "rubles"
    async with get_session(engine) as session:
        stmt = select(BotConfig).where(BotConfig.account_id == acc_id)
        cfg = (await session.execute(stmt)).scalar_one()
        cfg.auto_kolsik = True
        cfg.kolsik_currency = "rubles"
        await session.commit()

    worker = RoutineWorker(
        account_id=acc_id,
        player_api=player_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert res["kolsik_rolled"] is True
    assert ("POST", "/api/kolsik/roll") in calls

    # Проверяем сохранение Notification
    async with get_session(engine) as session:
        stmt = select(Notification).where(Notification.title == "Кольщик (Наколка)")
        notif = (await session.execute(stmt)).scalar_one_or_none()
        assert notif is not None
        assert notif.category == "other"
        assert notif.drops[0]["title"] == "Звезда воровская"

    # 2. auto_kolsik = False -> запрос не отправляется
    calls.clear()
    async with get_session(engine) as session:
        stmt = select(BotConfig).where(BotConfig.account_id == acc_id)
        cfg = (await session.execute(stmt)).scalar_one()
        cfg.auto_kolsik = False
        await session.commit()

    res2 = await worker.run_cycle()
    assert res2["kolsik_rolled"] is False
    assert ("POST", "/api/kolsik/roll") not in calls


@pytest.mark.asyncio
async def test_toilet_paper_reset_info_and_scheduled_claim(worker_setup):
    """Тест расчета сброса 00:00 МСК и планового автосбора claim_daily_toilet_paper_if_ready()."""
    from workers.routine_worker import get_toilet_paper_reset_info

    # 1. Проверка расчета таймера до 00:00 МСК (23:50 MSK == 20:50 UTC -> 600 секунд до сброса)
    ref_utc = datetime(2026, 11, 24, 20, 50, 0, tzinfo=timezone.utc)
    info_wait = get_toilet_paper_reset_info(can_claim=False, now_utc=ref_utc)
    assert info_wait["canClaim"] is False
    assert info_wait["resetMode"] == "midnight_msk"
    assert info_wait["secondsUntilReset"] == 600
    assert info_wait["nextResetAt"].startswith("2026-11-25T00:00:00+03:00")

    info_ready = get_toilet_paper_reset_info(can_claim=True, now_utc=ref_utc)
    assert info_ready["canClaim"] is True
    assert info_ready["secondsUntilReset"] == 0

    # 2. Проверка планового сбора (сначала доступно -> собирает, повторно -> already_claimed)
    engine, acc_id = worker_setup
    state = {"can_claim": True}
    tp_posts = []

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"success": True, "canClaimToiletPaper": state["can_claim"]})
        elif request.url.path == "/api/daily/toilet-paper":
            tp_posts.append(1)
            state["can_claim"] = False
            return httpx.Response(200, json={"success": True, "balance": 101})
        return httpx.Response(200, json={})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)

    async with get_session(engine) as session:
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
        cfg.auto_toilet_paper = True
        await session.commit()

    worker = RoutineWorker(account_id=acc_id, player_api=player_api, db_engine=engine, enable_jitter=False)

    r1 = await worker.claim_daily_toilet_paper_if_ready()
    assert r1["status"] == "claimed"
    assert len(tp_posts) == 1

    # Повторный вызов в те же сутки не дергает /api/daily/toilet-paper
    r2 = await worker.claim_daily_toilet_paper_if_ready()
    assert r2["status"] == "already_claimed"
    assert len(tp_posts) == 1


@pytest.mark.asyncio
async def test_routine_worker_monthly_negative_quests_weakest_first(worker_setup):
    """Тест process_monthly_quests: сортирует друзей по возрастанию authority, бьет ровно remaining и проверяет папиросы."""
    import json as _json
    from client.api.social import SocialAPI

    engine, acc_id = worker_setup
    interactions = []
    claimed_tiers = []

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/monthly/state":
            return httpx.Response(200, json={
                "active": True,
                "global": {"days": [{"dayId": 24, "action": "StressVictim", "mode": "Count", "target": 5, "title": "Напряги терпилу"}]},
                "user": {
                    "activeDayId": 24,
                    "days": {"24": {"progress": 3, "completed": False, "expired": False}},
                    "claimableTiers": [10] if len(interactions) >= 2 else [],
                },
            })
        elif request.url.path == "/api/player/init":
            return httpx.Response(200, json={"userId": 999, "currencies": {"cigarettes": 500}})
        elif request.url.path == "/api/friendship/profiles":
            return httpx.Response(200, json={
                "profiles": [
                    {"userId": 103, "authority": 500000},
                    {"userId": 101, "authority": 100},
                    {"userId": 102, "authority": 2000},
                ],
                "total": 3,
            })
        elif request.url.path == "/api/interaction/perform":
            body = _json.loads(request.content)
            interactions.append(body)
            return httpx.Response(200, json={"success": True})
        elif request.url.path == "/api/monthly/claim":
            body = _json.loads(request.content)
            claimed_tiers.append(body.get("Tier"))
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    player_api = PlayerAPI(http_client=http_client)
    social_api = SocialAPI(http_client=http_client)

    worker = RoutineWorker(
        account_id=acc_id,
        player_api=player_api,
        social_api=social_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.process_monthly_quests()
    # remaining = 5 - 3 = 2, слабейшие: 101 (100), затем 102 (2000)
    assert res["actions_performed"] == 2
    assert len(interactions) == 2
    assert [i["toUserId"] for i in interactions] == [101, 102]
    assert all(i["type"] == "Fight" and i["fromUserId"] == 999 for i in interactions)
    assert claimed_tiers == [10]


@pytest.mark.asyncio
async def test_interaction_perform_400_logs_debug_not_warning(caplog):
    """Штатный HTTP 400 на /api/interaction/perform ('уже сегодня...') пишется в DEBUG, а не в WARNING."""
    import logging
    from unittest.mock import AsyncMock, MagicMock
    from client.api.social import SocialAPI

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"success": False, "message": "Ты уже сегодня качнул бицуху этому игроку"}, request=request)

    fake_auth = MagicMock()
    fake_auth.get_valid_token = AsyncMock(return_value="tok_inter")
    http = GameHttpClient(
        auth_provider=fake_auth,
        base_url="https://game.test",
        custom_client=httpx.AsyncClient(base_url="https://game.test", transport=httpx.MockTransport(_handler)),
    )
    s_api = SocialAPI(http_client=http)
    try:
        with caplog.at_level(logging.DEBUG, logger="client.http_client"):
            with pytest.raises(httpx.HTTPStatusError):
                await s_api.perform_interaction(1001, 2002, "UpgradeBiceps")
        warn_recs = [r for r in caplog.records if r.levelno >= logging.WARNING and "interaction/perform" in r.getMessage()]
        dbg_recs = [r for r in caplog.records if r.levelno == logging.DEBUG and "interaction/perform" in r.getMessage()]
        assert warn_recs == []
        assert len(dbg_recs) == 1
    finally:
        await http.aclose()


def test_midnight_cron_jitter_distribution():
    """Проверяет равномерный детерминированный разброс Daily Auto Interactions (00:00:15..00:03:55 МСК) и полночных задач."""
    from core.scheduler import compute_midnight_account_second, compute_midnight_auto_interactions_slot

    slots = [compute_midnight_auto_interactions_slot(acc_id) for acc_id in range(1, 22)]
    assert len(set(slots)) == 21
    for m, s in slots:
        total_sec = m * 60 + s
        assert 15 <= total_sec <= 235
        assert 0 <= s <= 59
    assert len({m for m, _ in slots}) >= 3

    secs = [compute_midnight_account_second(acc_id, salt=2) for acc_id in range(1, 22)]
    assert all(0 <= sec <= 59 for sec in secs)
    assert len(set(secs)) == 21


@pytest.mark.asyncio
async def test_auto_interactions_fail_fast_on_400_and_429_series():
    """Цикл /api/interaction/perform останавливается на первом HTTP 400 и прерывается после 3 подряд HTTP 429."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from workers.routine_worker import RoutineWorker

    calls_400 = []

    async def _perform_400(from_uid, to_uid, action_type):
        calls_400.append((to_uid, action_type))
        req = httpx.Request("POST", "https://game.test/api/interaction/perform")
        resp = httpx.Response(
            400,
            json={"success": False, "message": "Лимит негативных действий уже исчерпан"},
            request=req,
        )
        raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)

    social_400 = SimpleNamespace(
        get_all_friend_profiles=AsyncMock(return_value=[{"userId": i} for i in range(101, 115)]),
        get_weekly_top=AsyncMock(return_value={"top": []}),
        perform_interaction=AsyncMock(side_effect=_perform_400),
    )
    rw_400 = RoutineWorker(
        account_id=501,
        player_api=SimpleNamespace(),
        social_api=social_400,
        db_engine=None,
        enable_jitter=False,
    )
    cfg_400 = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_biceps=True,
        auto_spit_balanda=False,
        auto_throw_yeast=False,
    )
    res_400 = await rw_400.process_auto_interactions(config=cfg_400, player_data={"userId": 9001})
    assert len(calls_400) == 1
    assert res_400["actions"]["UpgradeBiceps"]["limit_reached"] is True

    calls_429 = []

    async def _perform_429(from_uid, to_uid, action_type):
        calls_429.append((to_uid, action_type))
        req = httpx.Request("POST", "https://game.test/api/interaction/perform")
        resp = httpx.Response(429, json={"message": "Too many requests. Slow down."}, request=req)
        raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)

    social_429 = SimpleNamespace(
        get_all_friend_profiles=AsyncMock(return_value=[{"userId": i} for i in range(201, 220)]),
        get_weekly_top=AsyncMock(return_value={"top": []}),
        perform_interaction=AsyncMock(side_effect=_perform_429),
    )
    rw_429 = RoutineWorker(
        account_id=502,
        player_api=SimpleNamespace(),
        social_api=social_429,
        db_engine=None,
        enable_jitter=False,
    )
    cfg_429 = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_biceps=True,
        auto_spit_balanda=True,
        auto_throw_yeast=False,
    )
    await rw_429.process_auto_interactions(config=cfg_429, player_data={"userId": 9002})
    assert len(calls_429) == 3


