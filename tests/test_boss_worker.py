import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import pytest_asyncio
import httpx
from sqlalchemy import select
from core.database import get_engine, init_db, get_session
from core.models import Account, SessionData, ActionLog, BotConfig
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from client.api.boss import BossAPI
from workers.boss_worker import BossWorker


@pytest_asyncio.fixture
async def boss_setup():
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    async with get_session(engine) as session:
        acc = Account(phone="+79997776655", nickname="BossHero")
        session.add(acc)
        await session.flush()
        sess = SessionData(
            account_id=acc.id,
            access_token="valid_boss_token",
            access_exp=9999999999,
        )
        session.add(sess)
        cfg = BotConfig(account_id=acc.id, auto_boss_hits=True)
        session.add(cfg)
        acc_id = acc.id
    yield engine, acc_id
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_vorkuta_0859_expired_defeat_not_classified_as_victory(tmp_path):
    """
    Воспроизведение инцидента 08:59 (Воркута Пацанский, 08:01:01):
    claim возвращает {"success": True, "status": "claimed", "rewards": {"result": "defeat", ...}},
    таймер истёк, last_hp > 0, дельта профиля 0 -> строго defeat, без ложной победы и без 'получены'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_vorkuta_defeat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    vorkuta_claim = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b7d5b677e19377f0da45d4f52a",
        "rewards": {
            "mode": "pacansky",
            "time": "2026-11-26T05:58:42.0221039Z",
            "title": "Воркута",
            "bossId": 39,
            "result": "defeat",
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
        },
    }
    started_iso = (datetime.now(timezone.utc) - timedelta(hours=8, minutes=1, seconds=1)).isoformat()
    ends_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 39,
            "title": "Воркута",
            "mode": "pacansky",
            "currentHp": 149444357,
            "maxHp": 400000000,
            "personalDamage": 67,
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
            "startedAt": started_iso,
            "endsAt": ends_iso,
        },
        "unclaimedRewards": [{"claimId": "01a214b7d5b677e19377f0da45d4f52a", "bossId": 39}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value=vorkuta_claim),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"currencies": {"cigarettes": 5000, "sugar": 30000, "rubles": 200, "paper": 100, "soap": 12}})
    )
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res.get("victories") or []) == 0
    assert len(res.get("defeats") or []) == 1
    df = res["defeats"][0]
    assert df["boss_name"] == "Воркута"
    assert df["remaining_hp"] == 149444357
    assert df["max_hp"] == 400000000
    assert df["personal_damage"] == 67

    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Поражение от босса: Воркута (Пацанский)" in tg_msg
    assert "Победа над боссом" not in tg_msg
    assert "получены" not in tg_msg

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert notifs[0].meta_json["outcome"] == "defeat"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_victory_empty_claim_uses_fresh_profile_currencies_delta(tmp_path):
    """
    Победа с явным victory=True без массива rewards в ответе claim:
    свежий запрос player_api.init_player() возвращает currencies -> дельта дополняет награды в TG и Web.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_delta_currencies.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock())
    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"currencies": {"cigarettes": 1000, "sugar": 100, "authority": 500}, "authority": 500}
        return {"currencies": {"cigarettes": 1150, "sugar": 130, "authority": 1000}, "authority": 1000}

    bootstrap = {
        "state": "reward",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_delta_cur"},
        "unclaimedRewards": [{"claimId": "cid_delta_cur", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value={"success": True, "victory": True}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res["victories"]) == 1
    cur_map = {r["currency"]: r["amount"] for r in res["victories"][0]["rewards"]}
    assert cur_map["cigarettes"] == 150
    assert cur_map["sugar"] == 30
    assert cur_map["authority"] == 500

    tg_msg = notifier.notify.call_args[0][0]
    assert "Папиросы +150" in tg_msg
    assert "Сахар +30" in tg_msg
    assert "Авторитет +500" in tg_msg
    assert "получены" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_night_mode_windows_msk_and_worker_isolation():
    """Проверка окон Ночного режима по МСК и того, что is_worker_active не блокирует другие воркеры."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from core.database import is_night_mode_active, is_worker_active

    # 23:00-08:00 МСК: 02:30 МСК = 23:30 UTC предыдущего дня
    cfg_cross = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=23, sleep_end_hour=8)
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)) is False  # 12:00 МСК
    assert is_worker_active(cfg_cross) is True

    # 00:00-08:00 МСК: 03:00 МСК = 00:00 UTC
    cfg_same = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=0, sleep_end_hour=8)
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) is False  # 08:00 МСК
    assert is_worker_active(cfg_same) is True

    # start == end -> не блокирует 24/7
    cfg_eq = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=5, sleep_end_hour=5)
    assert is_night_mode_active(cfg_eq, now_utc=datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_boss_worker_night_mode_allows_claim_blocks_summon_and_attack(tmp_path, monkeypatch):
    """В Ночной режим BossWorker забирает награды (claim), но не призывает и не атакует боссов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config, get_session
    from core.models import BotConfig
    import workers.boss_worker as bw_mod

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as s:
        db_cfg = await s.get(BotConfig, cfg.id)
        db_cfg.sleep_mode_enabled = True
        db_cfg.sleep_start_hour = 0
        db_cfg.sleep_end_hour = 8
        db_cfg.auto_boss_enabled = True
        db_cfg.auto_boss_summon = True
        db_cfg.auto_boss_hits = True
        db_cfg.boss_auto_melee = True
        db_cfg.boss_targets = [1]
        await s.commit()

    monkeypatch.setattr(bw_mod, "is_night_mode_active", lambda c: True)

    bootstraps = [
        # 1. Завершенный бой с наградой -> должен быть заклеймлен ночью!
        {
            "state": "reward",
            "battle": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_night_1"},
            "prisons": [],
        },
        # 2. После клейма слот свободен -> призывать нового ночью НЕЛЬЗЯ!
        {
            "state": "idle",
            "battle": None,
            "prisons": [],
        },
    ]
    claim_mock = AsyncMock(return_value={
        "success": True,
        "rewards": {"result": "victory", "globalReward": {"cigarettes": 100}},
    })
    summon_mock = AsyncMock()
    attack_mock = AsyncMock()
    notifier = SimpleNamespace(notify=AsyncMock())

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=lambda: bootstraps.pop(0) if len(bootstraps) > 1 else bootstraps[0]),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=claim_mock,
        start_boss=summon_mock,
        attack_boss=attack_mock,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"cigarettes": 500, "sugar": 0, "rubles": 0, "paper": 0, "soap": 0, "authority": 0}}))

    worker = BossWorker(account_id=1, boss_api=boss_api, player_api=player_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 1
    assert res.get("night_mode_paused") is True
    assert claim_mock.await_count == 1
    assert summon_mock.await_count == 0
    assert attack_mock.await_count == 0
    assert notifier.notify.await_count == 1
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_finalizing_retry_profile_delta_duration_and_tg_format(tmp_path):
    """
    Быстрая победа между опросами + 'Reward is being finalized' ->
    система НЕ шлет поражение, ретраит claim, дополняет награды из дельты профиля,
    считает длительность ЧЧ:ММ:СС и шлет строгий TG-формат победы без промежуточных атак/призывов.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_finalizing.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    claim_calls = 0

    async def _claim(cid=None):
        nonlocal claim_calls
        claim_calls += 1
        if claim_calls == 1:
            return {"success": False, "status": "not_ready", "message": "Reward is being finalized", "retryAfterMs": 500}
        return {
            "success": True,
            "rewards": [{"type": "cigarettes", "amount": 200}],
            "tattoo": {"id": 12, "name": "Перстень", "set": "Мафия"},
        }

    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"player": {"resources": {"cigarettes": 1000, "authority": 500, "sugar": 10}}}
        return {"player": {"resources": {"cigarettes": 1200, "authority": 550, "sugar": 25}}}

    started_iso = (datetime.now(timezone.utc) - timedelta(seconds=95)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 1,
            "title": "Кирпич",
            "mode": "pacansky",
            "currentHp": 891,
            "maxHp": 1000,
            "sessionId": "sess_kirpich_fast",
            "startedAt": started_iso,
        },
        "unclaimedRewards": [{"claimId": "cid_fast_1", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=_claim,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert claim_calls == 2
    assert len(res.get("defeats") or []) == 0
    assert len(res["victories"]) == 1
    vic = res["victories"][0]
    assert vic["boss_name"] == "Кирпич"
    assert vic["duration_sec"] >= 90
    assert ":" in vic["duration_formatted"]

    # Проверяем, что дельта профиля добавила authority (+50) и sugar (+15) без дублирования cigarettes (+200)
    cur_map = {r["currency"]: r["amount"] for r in vic["rewards"]}
    assert cur_map["cigarettes"] == 200
    assert cur_map["authority"] == 50
    assert cur_map["sugar"] == 15

    # Проверяем строгий формат TG-уведомления
    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Победа над боссом: Кирпич (Пацанский)" in tg_msg
    assert "🔥 Награды:" in tg_msg
    assert "⏱️ Бой продлился:" in tg_msg
    assert "Битва с боссом:" not in tg_msg
    assert "Призвано боссов:" not in tg_msg

    # Проверяем сохранение в БД для Web
    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert "Победа над боссом: Кирпич (Пацанский)" in notifs[0].title
        assert notifs[0].meta_json.get("duration_formatted")
        assert len(notifs[0].meta_json.get("rewards") or []) >= 3

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_vorkuta_0859_expired_defeat_not_classified_as_victory(tmp_path):
    """
    Воспроизведение инцидента 08:59 (Воркута Пацанский, 08:01:01):
    claim возвращает {"success": True, "status": "claimed", "rewards": {"result": "defeat", ...}},
    таймер истёк, last_hp > 0, дельта профиля 0 -> строго defeat, без ложной победы и без 'получены'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_vorkuta_defeat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    vorkuta_claim = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b7d5b677e19377f0da45d4f52a",
        "rewards": {
            "mode": "pacansky",
            "time": "2026-11-26T05:58:42.0221039Z",
            "title": "Воркута",
            "bossId": 39,
            "result": "defeat",
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
        },
    }
    started_iso = (datetime.now(timezone.utc) - timedelta(hours=8, minutes=1, seconds=1)).isoformat()
    ends_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 39,
            "title": "Воркута",
            "mode": "pacansky",
            "currentHp": 149444357,
            "maxHp": 400000000,
            "personalDamage": 67,
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
            "startedAt": started_iso,
            "endsAt": ends_iso,
        },
        "unclaimedRewards": [{"claimId": "01a214b7d5b677e19377f0da45d4f52a", "bossId": 39}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value=vorkuta_claim),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"currencies": {"cigarettes": 5000, "sugar": 30000, "rubles": 200, "paper": 100, "soap": 12}})
    )
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res.get("victories") or []) == 0
    assert len(res.get("defeats") or []) == 1
    df = res["defeats"][0]
    assert df["boss_name"] == "Воркута"
    assert df["remaining_hp"] == 149444357
    assert df["max_hp"] == 400000000
    assert df["personal_damage"] == 67

    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Поражение от босса: Воркута (Пацанский)" in tg_msg
    assert "Победа над боссом" not in tg_msg
    assert "получены" not in tg_msg

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert notifs[0].meta_json["outcome"] == "defeat"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_victory_empty_claim_uses_fresh_profile_currencies_delta(tmp_path):
    """
    Победа с явным victory=True без массива rewards в ответе claim:
    свежий запрос player_api.init_player() возвращает currencies -> дельта дополняет награды в TG и Web.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_delta_currencies.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock())
    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"currencies": {"cigarettes": 1000, "sugar": 100, "authority": 500}, "authority": 500}
        return {"currencies": {"cigarettes": 1150, "sugar": 130, "authority": 1000}, "authority": 1000}

    bootstrap = {
        "state": "reward",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_delta_cur"},
        "unclaimedRewards": [{"claimId": "cid_delta_cur", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value={"success": True, "victory": True}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res["victories"]) == 1
    cur_map = {r["currency"]: r["amount"] for r in res["victories"][0]["rewards"]}
    assert cur_map["cigarettes"] == 150
    assert cur_map["sugar"] == 30
    assert cur_map["authority"] == 500

    tg_msg = notifier.notify.call_args[0][0]
    assert "Папиросы +150" in tg_msg
    assert "Сахар +30" in tg_msg
    assert "Авторитет +500" in tg_msg
    assert "получены" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_night_mode_windows_msk_and_worker_isolation():
    """Проверка окон Ночного режима по МСК и того, что is_worker_active не блокирует другие воркеры."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from core.database import is_night_mode_active, is_worker_active

    # 23:00-08:00 МСК: 02:30 МСК = 23:30 UTC предыдущего дня
    cfg_cross = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=23, sleep_end_hour=8)
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)) is False  # 12:00 МСК
    assert is_worker_active(cfg_cross) is True

    # 00:00-08:00 МСК: 03:00 МСК = 00:00 UTC
    cfg_same = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=0, sleep_end_hour=8)
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) is False  # 08:00 МСК
    assert is_worker_active(cfg_same) is True

    # start == end -> не блокирует 24/7
    cfg_eq = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=5, sleep_end_hour=5)
    assert is_night_mode_active(cfg_eq, now_utc=datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_boss_worker_night_mode_allows_claim_blocks_summon_and_attack(tmp_path, monkeypatch):
    """В Ночной режим BossWorker забирает награды (claim), но не призывает и не атакует боссов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config, get_session
    from core.models import BotConfig
    import workers.boss_worker as bw_mod

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as s:
        db_cfg = await s.get(BotConfig, cfg.id)
        db_cfg.sleep_mode_enabled = True
        db_cfg.sleep_start_hour = 0
        db_cfg.sleep_end_hour = 8
        db_cfg.auto_boss_enabled = True
        db_cfg.auto_boss_summon = True
        db_cfg.auto_boss_hits = True
        db_cfg.boss_auto_melee = True
        db_cfg.boss_targets = [1]
        await s.commit()

    monkeypatch.setattr(bw_mod, "is_night_mode_active", lambda c: True)

    bootstraps = [
        # 1. Завершенный бой с наградой -> должен быть заклеймлен ночью!
        {
            "state": "reward",
            "battle": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_night_1"},
            "prisons": [],
        },
        # 2. После клейма слот свободен -> призывать нового ночью НЕЛЬЗЯ!
        {
            "state": "idle",
            "battle": None,
            "prisons": [],
        },
    ]
    claim_mock = AsyncMock(return_value={
        "success": True,
        "rewards": {"result": "victory", "globalReward": {"cigarettes": 100}},
    })
    summon_mock = AsyncMock()
    attack_mock = AsyncMock()
    notifier = SimpleNamespace(notify=AsyncMock())

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=lambda: bootstraps.pop(0) if len(bootstraps) > 1 else bootstraps[0]),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=claim_mock,
        start_boss=summon_mock,
        attack_boss=attack_mock,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"cigarettes": 500, "sugar": 0, "rubles": 0, "paper": 0, "soap": 0, "authority": 0}}))

    worker = BossWorker(account_id=1, boss_api=boss_api, player_api=player_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 1
    assert res.get("night_mode_paused") is True
    assert claim_mock.await_count == 1
    assert summon_mock.await_count == 0
    assert attack_mock.await_count == 0
    assert notifier.notify.await_count == 1
    await dispose_test_pg_engine(engine)



@pytest.mark.asyncio
async def test_boss_worker_melee_cooldowns_and_hits(boss_setup):
    """
    Тест расчета кулдаунов:
    - 4 рукопашных удара:
      - punchChest: lastTime 9 часов назад (откатился, cooldown 8ч = 28800с) -> ГОТОВ
      - kickBalls: lastTime 1 час назад (на кулдауне) -> НЕ ГОТОВ
      - pokeEyes: lastTime 10 часов назад (откатился) -> ГОТОВ
      - kneeEar: отсутствует в equippedSlots -> НЕ ДОСТУПЕН
    - Воркер должен отправить ровно 2 удара: punchChest и pokeEyes.
    - Никакого платного оружия (poison, gunshot, knife).
    """
    engine, acc_id = boss_setup
    calls = []
    used_weapons = []

    nine_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=9)).isoformat()
    one_hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    ten_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "state": "active",
                    "hasReward": False,
                    "unclaimedRewards": [],
                    "session": {
                        "sessionId": "session_123",
                        "currentHp": 50000,
                        "maxHp": 100000,
                    },
                    "weaponStatsEffective": {
                        "punchChestCooldownSec": 28800,
                        "kickBallsCooldownSec": 28800,
                        "pokeEyesCooldownSec": 28800,
                        "kneeEarCooldownSec": 28800,
                    },
                },
            )
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(
                200,
                json={
                    "userId": 9000000000466709,
                    # В экипированных слотах только punchChest, kickBalls, pokeEyes (kneeEar отсутствует!)
                    "equippedSlots": ["punchChest", "kickBalls", "pokeEyes", "poison", "gunshot"],
                    "lastPunchChestTime": nine_hours_ago,
                    "lastKickBallsTime": one_hour_ago,
                    "lastPokeEyesTime": ten_hours_ago,
                    "lastKneeEarTime": None,
                },
            )
        elif request.url.path == "/api/boss/use-weapon":
            import json
            body = json.loads(request.content)
            w = body.get("weapon")
            used_weapons.append(w)
            return httpx.Response(200, json={"success": True, "currentHp": 45000})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()

    assert res["boss_active"] is True
    assert len(res["hits_performed"]) == 2
    assert used_weapons == ["punchChest", "pokeEyes"]
    # Проверяем отсутствие платного оружия
    assert "poison" not in used_weapons
    assert "gunshot" not in used_weapons
    assert "knife" not in used_weapons

    # Проверяем ActionLog
    async with get_session(engine) as session:
        log_stmt = select(ActionLog).where(
            ActionLog.account_id == acc_id,
            ActionLog.action_type == "boss_melee_hit",
        )
        logs = (await session.execute(log_stmt)).scalars().all()
        assert len(logs) == 2
        logged_weapons = [l.details["weapon"] for l in logs]
        assert logged_weapons == ["punchChest", "pokeEyes"]


@pytest.mark.asyncio
async def test_boss_worker_no_active_boss(boss_setup):
    """Тест отсутствия активного босса: при state != 'active' удары не отправляются."""
    engine, acc_id = boss_setup
    calls = []

    def mock_handler(request: httpx.Request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "state": "idle",
                    "hasReward": False,
                    "session": None,
                },
            )
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()

    assert res["boss_active"] is False
    assert len(res["hits_performed"]) == 0
    assert ("POST", "/api/boss/use-weapon") not in calls
    assert ("GET", "/api/boss/weapons") not in calls


@pytest.mark.asyncio
async def test_boss_worker_claims_reward(boss_setup):
    """Тест сбора награды: при hasReward == True или наличии unclaimedRewards вызывается claim_reward()."""
    engine, acc_id = boss_setup
    claims = []

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "state": "reward",
                    "hasReward": True,
                    "unclaimedRewards": ["reward_abc_1", "reward_abc_2"],
                    "session": {"currentHp": 0},
                },
            )
        elif request.url.path == "/api/boss/claim":
            import json
            claims.append(json.loads(request.content) if request.content else {})
            return httpx.Response(200, json={"success": True, "rewards": {"soap": 10, "authority": 500}})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 2
    assert claims == [{"claimId": "reward_abc_1"}, {"claimId": "reward_abc_2"}]

    async with get_session(engine) as session:
        log_stmt = select(ActionLog).where(
            ActionLog.account_id == acc_id,
            ActionLog.action_type == "claim_boss_reward",
        )
        logs = (await session.execute(log_stmt)).scalars().all()
        assert len(logs) == 2


@pytest.mark.asyncio
async def test_boss_api_get_all_bosses():
    """Тест get_all_bosses(): опрашивает категории 1, 2, 3 и возвращает дедуплицированный список с режимами и HP."""
    from unittest.mock import AsyncMock
    requested_cats = []

    def mock_handler(request: httpx.Request):
        cat = request.url.params.get("categoryId")
        requested_cats.append(cat)
        if cat == "1":
            return httpx.Response(200, json={
                "bosses": [
                    {"id": 2, "name": "Сизый", "hp": 1500, "categoryId": 1, "keyRequirement": 0},
                ]
            })
        elif cat == "4":
            return httpx.Response(200, json={
                "bosses": [
                    {"id": 59, "name": "Кирпич", "hp": 500, "categoryId": 4, "keyRequirement": 0},
                ]
            })
        elif cat == "2":
            return httpx.Response(200, json={
                "bosses": [
                    {"id": 9, "name": "Палыч", "hp": 100000, "categoryId": 2, "keyRequirement": 0},
                ]
            })
        elif cat == "3":
            return httpx.Response(200, json={
                "bosses": [
                    {"id": 30, "name": "Жестянщики", "hp": 50000000, "categoryId": 3, "keyRequirement": 5},
                ]
            })
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    mock_auth = AsyncMock()
    mock_auth.get_valid_token.return_value = "test_token"
    http_client = GameHttpClient(auth_provider=mock_auth, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    all_bosses = await boss_api.get_all_bosses()

    assert set(requested_cats) == {"1", "2", "3", "4"}
    # Полный каталог игры насчитывает 61 босса
    assert len(all_bosses) == 61

    brick = next(b for b in all_bosses if b["id"] == 59)
    assert brick["name"] == "Кирпич"
    assert brick["categoryName"] == "Засекречено"
    assert brick["requiredKeyBossId"] is None
    assert brick["requiredKeysCount"] == 0

    sizy = next(b for b in all_bosses if b["id"] == 2)
    assert sizy["name"] == "Сизый"
    assert sizy["baseHp"] == 1500
    assert sizy["requiredKeyBossId"] is None
    assert sizy["requiredKeysCount"] == 0

    makhno = next(b for b in all_bosses if b["id"] == 3)
    assert makhno["name"] == "Махно"
    assert makhno["baseHp"] == 50000
    assert makhno["requiredKeyBossId"] == 2
    assert makhno["requiredKeysCount"] == 3
    assert makhno["requiredKeyBossName"] == "Сизый"

    vorkuta = next(b for b in all_bosses if b["id"] == 39)
    assert vorkuta["name"] == "Воркута"
    assert vorkuta["baseHp"] == 400000000

    palych = next(b for b in all_bosses if b["id"] == 9)
    assert palych["name"] == "Палыч"
    assert palych["categoryName"] == "Надзиратели"
    assert palych["baseHp"] == 100000


@pytest.mark.asyncio
async def test_boss_worker_auto_boss_enabled_summon_and_queue(boss_setup):
    """Тест авто-призыва босса из очереди при активном тумблере auto_boss_enabled."""
    engine, acc_id = boss_setup
    summon_calls = []

    # Обновляем конфиг: auto_boss_enabled=True, цель Кирпич в режиме blotnoy
    async with get_session(engine) as session:
        cfg_stmt = select(BotConfig).where(BotConfig.account_id == acc_id)
        cfg = (await session.execute(cfg_stmt)).scalar_one()
        cfg.auto_boss_enabled = True
        cfg.boss_targets = [{"bossId": 59, "mode": "blotnoy", "enabled": True}]
        await session.commit()

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            # До призыва боя нет
            if not summon_calls:
                return httpx.Response(200, json={"success": True, "state": "inactive", "session": None})
            # После призыва активный бой
            return httpx.Response(200, json={
                "success": True,
                "state": "active",
                "session": {"sessionId": "sess_1", "bossId": 59, "currentHp": 1500, "maxHp": 1500},
                "weaponStatsEffective": {"punchChestCooldownSec": 28800},
            })
        elif request.url.path == "/api/boss/start-attack":
            import json
            body = json.loads(request.content)
            summon_calls.append(body)
            return httpx.Response(200, json={"success": True, "state": "active"})
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": [], "lastPunchChestTime": None})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()

    assert len(summon_calls) == 1
    assert summon_calls[0]["bossId"] == 59 and summon_calls[0]["mode"] == "blotnoy"
    assert res["boss_active"] is True


@pytest.mark.asyncio
async def test_boss_worker_required_key_boss_mapping(boss_setup):
    """
    Тест строгого маппинга ключей:
    При keys = {"1": 0, "2": 14}:
    - Сизый (id=2, requiredKeyBossId=1, count=3): 0 ключей -> авто-призыв невозможен.
    - Махно (id=3, requiredKeyBossId=2, count=3): 14 ключей -> авто-призыв разрешен.
    """
    engine, acc_id = boss_setup
    summon_calls = []

    async with get_session(engine) as session:
        cfg_stmt = select(BotConfig).where(BotConfig.account_id == acc_id)
        cfg = (await session.execute(cfg_stmt)).scalar_one()
        cfg.auto_boss_enabled = True
        # В очереди сначала Лютый (нужны ключи от Махно), потом Махно (нужны ключи от Сизого)
        cfg.boss_targets = [
            {"bossId": 4, "mode": "pacansky", "enabled": True},
            {"bossId": 3, "mode": "pacansky", "enabled": True},
        ]
        await session.commit()

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            if not summon_calls:
                return httpx.Response(200, json={
                    "success": True,
                    "state": "inactive",
                    "session": None,
                    "playerStats": {
                        "keys": {"3": 0, "2": 14},  # 0 ключей от Махно, 14 от Сизого
                        "dailyWins": {},
                    }
                })
            return httpx.Response(200, json={
                "success": True,
                "state": "active",
                "session": {"sessionId": "sess_makhno", "bossId": 3, "currentHp": 50000, "maxHp": 50000},
            })
        elif request.url.path == "/api/boss/start-attack":
            import json
            body = json.loads(request.content)
            summon_calls.append(body)
            return httpx.Response(200, json={"success": True, "state": "active"})
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": [], "lastPunchChestTime": None})
        elif request.url.path.startswith("/api/boss/list"):
            return httpx.Response(200, json={"bosses": []})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()

    # Сизый пропущен из-за нехватки ключей Кирпича, призван Махно (было 14 ключей Сизого)
    assert len(summon_calls) == 1
    assert summon_calls[0]["bossId"] == 3
    assert res["boss_active"] is True


def test_boss_catalog_58_order_and_modes():
    """
    Тест каталога 58 боссов:
    - строго 58 боссов;
    - точный порядок sortOrder (0..57);
    - разбивка по категориям: 25 Беспредельщиков, 20 Надзирателей, 13 Рецидивистов;
    - правильный порядок имен;
    - различные реальные HP для режимов pacansky, blotnoy, avtoritetny;
    - наличие таблиц loot (currencies + items).
    """
    from client.api.boss import _load_bosses_catalog

    catalog = _load_bosses_catalog()
    assert len(catalog) == 61, f"Expected 61 bosses, got {len(catalog)}"

    # Проверка непрерывности sortOrder 0..60
    sort_orders = [b.get("sortOrder") for b in catalog]
    assert sort_orders == list(range(61)), "Bosses must be strictly sorted by sortOrder 0..60"

    # Разделение по категориям
    cat1 = [b for b in catalog if b["categoryId"] == 1]
    cat2 = [b for b in catalog if b["categoryId"] == 2]
    cat3 = [b for b in catalog if b["categoryId"] == 3]
    cat4 = [b for b in catalog if b["categoryId"] == 4]

    assert len(cat1) == 27, f"Expected 27 Беспредельщиков, got {len(cat1)}"
    assert len(cat2) == 20, f"Expected 20 Надзирателей, got {len(cat2)}"
    assert len(cat3) == 13, f"Expected 13 Рецидивистов, got {len(cat3)}"
    assert len(cat4) == 1, f"Expected 1 Засекречено, got {len(cat4)}"
    assert cat4[0]["id"] == 59 and cat4[0]["name"] == "Кирпич"

    # Проверка порядка в Беспредельщиках (начинается с Сизого)
    expected_cat1 = [
        "Сизый", "Махно", "Лютый", "Гастролёр", "Шайба", "Бурят", "Дядя Миша",
        "Бандяк", "Абу", "Гризли", "Феня", "Север", "Мазай", "Хирург", "Пресс",
        "Немой", "Бидон", "Воркута", "Старшой", "Полтос", "Бугор", "Ява", "Беня", "Кощей", "Змей", "Гвоздь", "Тротил"
    ]
    actual_cat1 = [b["name"] for b in cat1]
    assert actual_cat1 == expected_cat1, f"Cat 1 names mismatch:\nExpected: {expected_cat1}\nActual: {actual_cat1}"

    # Проверка Сизого: режимы pacansky (10 000), blotnoy (30 000), avtoritetny (60 000)
    siziy = next(b for b in catalog if b["name"] == "Сизый")
    assert siziy["modes"]["pacansky"]["hp"] == 10000
    assert siziy["modes"]["blotnoy"]["hp"] == 30000
    assert siziy["modes"]["avtoritetny"]["hp"] == 60000

    # Проверка лута Сизого в пацанском режиме
    pac_loot = siziy["modes"]["pacansky"]
    assert "currencies" in pac_loot
    assert "items" in pac_loot
    assert any(c["currency"] == "authority" for c in pac_loot["currencies"])
    assert any(it["name"] == "Комплект \"Биомеханика\"" for it in pac_loot["items"])


@pytest.mark.asyncio
async def test_boss_worker_skips_locked_boss_target(boss_setup):
    """Тест пропуска заблокированных боссов (isLocked == True) воркером BossWorker при автоатаке."""
    engine, acc_id = boss_setup
    start_calls = []

    # Конфиг: включен авто-босс, в очереди заблокированный босс (например Тротил, id 56)
    async with get_session(engine) as session:
        cfg_stmt = select(BotConfig).where(BotConfig.account_id == acc_id)
        cfg = (await session.execute(cfg_stmt)).scalar_one()
        cfg.auto_boss_enabled = True
        cfg.boss_targets = [{"bossId": 56, "mode": "pacansky", "enabled": True}]
        await session.commit()

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={"success": True, "state": "inactive", "session": None})
        elif request.url.path == "/api/boss/start-attack":
            start_calls.append(request)
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()

    # Заблокированный босс Тротил должен быть пропущен, атака не вызывается
    assert len(start_calls) == 0
    assert res["boss_active"] is False


@pytest.mark.asyncio
async def test_boss_presets_schedule_and_execution(boss_setup):
    """
    Тест запуска пресетов по расписанию МСК и защиты от повторного запуска в те же сутки.
    """
    from core.models import BossPreset

    engine, acc_id = boss_setup
    today_date = "2026-11-23"
    utc_time_0900_msk = datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc)
    utc_time_0905_msk = datetime(2026, 11, 23, 6, 5, tzinfo=timezone.utc)

    preset_id = None
    async with get_session(engine) as session:
        preset = BossPreset(
            account_id=acc_id,
            name="Утренний фарм",
            schedule_time_msk="09:00",
            daily_enabled=True,
            items=[{"boss_id": 1, "mode": "pacansky", "count": 1}],
            is_running=False,
            current_step_index=0,
            last_run_date_msk=None,
        )
        session.add(preset)
        await session.commit()
        await session.refresh(preset)
        preset_id = preset.id

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={"success": True, "state": "inactive", "session": None})
        elif request.url.path == "/api/boss/start-attack":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    # 1. Запуск в 09:00 МСК -> пресет должен запуститься
    launched = await worker.check_scheduled_presets(now_utc=utc_time_0900_msk)
    assert launched is not None
    assert launched["preset_id"] == preset_id

    # Проверяем last_run_date_msk в БД
    async with get_session(engine) as session:
        p = await session.get(BossPreset, preset_id)
        assert p.last_run_date_msk == today_date

    # 2. Повторный вызов в 09:05 МСК того же дня -> защита от повтора, не должен запускаться
    repeat = await worker.check_scheduled_presets(now_utc=utc_time_0905_msk)
    assert repeat is None


@pytest.mark.asyncio
async def test_boss_preset_skip_locked_boss_step(boss_setup):
    """
    Тест пропуска заблокированного босса внутри пресета с записью в ActionLog и переходом к следующему шагу.
    """
    from core.models import BossPreset
    from unittest.mock import AsyncMock

    engine, acc_id = boss_setup

    preset_id = None
    async with get_session(engine) as session:
        preset = BossPreset(
            account_id=acc_id,
            name="Цепочка боссов",
            schedule_time_msk="10:00",
            daily_enabled=True,
            items=[
                {"boss_id": 4, "mode": "pacansky", "count": 1},  # Лютый (заблокирован)
                {"boss_id": 1, "mode": "pacansky", "count": 1},  # Кирпич (доступен)
            ],
            is_running=True,
            current_step_index=0,
        )
        session.add(preset)
        await session.commit()
        await session.refresh(preset)
        preset_id = preset.id

    def mock_handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={"success": True, "state": "inactive", "session": None})
        elif request.url.path == "/api/boss/start-attack":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    # Мокируем get_all_bosses, чтобы Лютый был заблокирован, а Кирпич открыт
    boss_api.get_all_bosses = AsyncMock(return_value=[
        {"id": 4, "name": "Лютый", "isLocked": True, "unlockReason": "Нужно 2 дневные ходки в Кресты"},
        {"id": 1, "name": "Кирпич", "isLocked": False},
    ])

    worker = BossWorker(
        account_id=acc_id,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
    )

    # Запускаем цикл выполнения пресета
    res = await worker.run_cycle()

    # Проверяем, что первый шаг (Лютый) был пропущен, и current_step_index продвинулся
    async with get_session(engine) as session:
        p = await session.get(BossPreset, preset_id)
        assert p.current_step_index >= 1

        # Проверяем запись в ActionLog
        stmt = select(ActionLog).where(
            ActionLog.account_id == acc_id,
            ActionLog.action_type == "boss_preset_step_skip"
        )
        skip_log = (await session.execute(stmt)).scalar_one_or_none()
        assert skip_log is not None
        assert "Лютый" in skip_log.details["boss"]
        assert "Кресты" in skip_log.details["reason"]


@pytest.mark.asyncio
async def test_boss_preset_pause_and_sleep(boss_setup):
    """Тест: планировщик пресетов не запускает пресеты при паузе или неактивности воркера."""
    from core.models import BossPreset
    from unittest.mock import MagicMock

    engine, acc_id = boss_setup
    async with get_session(engine) as session:
        p = BossPreset(
            account_id=acc_id,
            name="Тестовый",
            schedule_time_msk="09:00",
            daily_enabled=True,
            items=[{"boss_id": 1, "mode": "pacansky", "count": 1}],
            is_running=False,
        )
        session.add(p)
        await session.commit()

    boss_api = MagicMock()
    worker = BossWorker(account_id=acc_id, boss_api=boss_api, db_engine=engine, enable_jitter=False)

    # Ставим паузу
    worker.is_paused = True
    res = await worker.check_scheduled_presets(now_utc=datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc))
    assert res is None


@pytest.mark.asyncio
async def test_boss_worker_conveyor_claim_and_next_summon(boss_setup):
    """
    Конвейер: при сборе награды (state='reward') или убийстве босса ударом
    BossWorker немедленно призывает следующего босса в том же цикле run_cycle().
    """
    from core.models import BossPreset

    engine, acc_id = boss_setup
    summoned_ids = []
    claimed_ids = []

    async with get_session(engine) as session:
        preset = BossPreset(
            account_id=acc_id,
            name="Конвейер",
            schedule_time_msk="09:00",
            daily_enabled=False,
            items=[
                {"boss_id": 1, "mode": "odin", "count": 1},
                {"boss_id": 1, "mode": "pacansky", "count": 1},
                {"boss_id": 1, "mode": "blotnoy", "count": 1},
            ],
            is_running=True,
            current_step_index=0,
        )
        session.add(preset)
        await session.commit()

    # Начинаем со старого state="reward" -> claim_reward -> сразу призыв #1 ->
    # смертельный удар -> claim_reward -> сразу призыв #2 в том же цикле!
    phase = "reward1"

    def mock_handler(request: httpx.Request):
        nonlocal phase
        import json as _json
        if request.url.path == "/api/boss/bootstrap":
            if phase == "reward1":
                return httpx.Response(200, json={
                    "success": True,
                    "state": "reward",
                    "hasReward": True,
                    "claimId": "claim_prev",
                    "currentBattle": {"sessionId": "s0", "bossId": 1, "currentHp": 0, "maxHp": 1000},
                })
            elif phase == "idle_for_1":
                return httpx.Response(200, json={"success": True, "state": "idle", "session": None})
            elif phase == "battle_1":
                return httpx.Response(200, json={
                    "success": True,
                    "state": "active",
                    "currentBattle": {"sessionId": "s1", "bossId": 1, "currentHp": 500, "maxHp": 1000},
                })
            elif phase == "idle_for_2":
                return httpx.Response(200, json={"success": True, "state": "idle", "session": None})
            else:
                return httpx.Response(200, json={
                    "success": True,
                    "state": "active",
                    "currentBattle": {"sessionId": "s2", "bossId": 1, "mode": "blotnoy", "currentHp": 3000, "maxHp": 3000},
                })
        elif request.url.path == "/api/boss/claim":
            body = _json.loads(request.content) if request.content else {}
            claimed_ids.append(body.get("claimId"))
            if phase == "reward1":
                phase = "idle_for_1"
            return httpx.Response(200, json={"success": True, "rewards": {"cigarettes": 50}})
        elif request.url.path == "/api/boss/start-attack":
            body = _json.loads(request.content)
            summoned_ids.append((body.get("bossId"), body.get("mode")))
            if phase == "idle_for_1":
                phase = "battle_1"
            elif phase == "idle_for_2":
                phase = "battle_2"
            return httpx.Response(200, json={"success": True, "state": "active"})
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": ["punchChest"], "lastPunchChestTime": None})
        elif request.url.path == "/api/boss/use-weapon":
            if phase == "battle_1":
                phase = "idle_for_2"
                return httpx.Response(200, json={"success": True, "currentHp": 0, "bossDefeated": True, "claimId": "claim_b1"})
            return httpx.Response(200, json={"success": True, "currentHp": 2500})
        elif request.url.path.startswith("/api/boss/list"):
            return httpx.Response(200, json={"bosses": [{"id": 1, "name": "Кирпич", "isLocked": False}]})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)

    worker = BossWorker(account_id=acc_id, boss_api=boss_api, db_engine=engine, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 2
    assert claimed_ids == ["claim_prev", "claim_b1"]
    assert summoned_ids == [(1, "pacansky"), (1, "blotnoy")]
    assert res["boss_active"] is True


@pytest.mark.asyncio
async def test_boss_worker_manual_force_ignores_pause(boss_setup):
    """Ручной запуск run_cycle(force_manual=True) работает даже при is_paused=True в BotConfig."""
    engine, acc_id = boss_setup
    summoned = []

    async with get_session(engine) as session:
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
        cfg.is_paused = True
        cfg.auto_boss_enabled = True
        cfg.boss_targets = [1]  # Проверяем также нормализацию raw int ID
        await session.commit()

    def mock_handler(request: httpx.Request):
        import json as _json
        if request.url.path == "/api/boss/bootstrap":
            if not summoned:
                return httpx.Response(200, json={"success": True, "state": "idle", "session": None})
            return httpx.Response(200, json={
                "success": True,
                "state": "active",
                "currentBattle": {"sessionId": "s_man", "bossId": 1, "currentHp": 1000, "maxHp": 1000},
            })
        elif request.url.path == "/api/boss/start-attack":
            summoned.append(_json.loads(request.content))
            return httpx.Response(200, json={"success": True})
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": []})
        elif request.url.path.startswith("/api/boss/list"):
            return httpx.Response(200, json={"bosses": [{"id": 1, "name": "Кирпич"}]})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    worker = BossWorker(account_id=acc_id, boss_api=BossAPI(http_client=http_client), db_engine=engine, enable_jitter=False)

    # Авто-тик на паузе пропускает
    res_auto = await worker.run_cycle(force_manual=False)
    assert res_auto["status"] == "skipped"
    assert len(summoned) == 0

    # Ручной запуск с force_manual=True призывает босса даже на паузе
    res_manual = await worker.run_cycle(force_manual=True)
    assert res_manual["boss_active"] is True
    assert len(summoned) == 1 and summoned[0]["bossId"] == 1


@pytest.mark.asyncio
async def test_boss_worker_prisons_data_unlocks_boss(boss_setup):
    """Передача prison_api разблокирует боссов с requiredPrisonId (не маркирует их ложно isLocked=True)."""
    from client.api.prison import PrisonAPI

    engine, acc_id = boss_setup
    summoned = []

    async with get_session(engine) as session:
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
        cfg.auto_boss_enabled = True
        # Сизый (id=2): требует прохождения Бутырки (id=1) и/или ключей
        # Лютый (id=4): требует ходки в Крестах (prison_id=2)
        cfg.boss_targets = [{"bossId": 4, "mode": "pacansky", "enabled": True}]
        await session.commit()

    def mock_handler(request: httpx.Request):
        import json as _json
        if request.url.path == "/api/prisons/all":
            return httpx.Response(200, json={
                "success": True,
                "prisons": [
                    {"id": 1, "name": "Бутырка", "dayRuns": 20, "nightRuns": 20, "isUnlocked": True},
                    {"id": 4, "name": "Кресты", "dayRuns": 5, "nightRuns": 0, "isUnlocked": True},
                ],
            })
        elif request.url.path == "/api/boss/bootstrap":
            if not summoned:
                return httpx.Response(200, json={
                    "success": True,
                    "state": "idle",
                    "session": None,
                    "playerStats": {"keys": {"1": 10, "2": 10, "3": 10}, "wins": {"1": 5, "2": 5, "3": 5}, "dailyWins": {}},
                })
            return httpx.Response(200, json={
                "success": True,
                "state": "active",
                "session": {"sessionId": "s4", "bossId": 4, "currentHp": 100000, "maxHp": 100000},
            })
        elif request.url.path == "/api/boss/start-attack":
            summoned.append(_json.loads(request.content))
            return httpx.Response(200, json={"success": True})
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": []})
        elif request.url.path.startswith("/api/boss/list"):
            return httpx.Response(200, json={"bosses": []})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    worker = BossWorker(
        account_id=acc_id,
        boss_api=BossAPI(http_client=http_client),
        prison_api=PrisonAPI(http_client=http_client),
        db_engine=engine,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(summoned) == 1
    assert summoned[0]["bossId"] == 4
    assert res["boss_active"] is True


@pytest.mark.asyncio
async def test_boss_worker_auto_melee_and_preset_defeat_reset(boss_setup):
    """Проверка авто-рукопашной (boss_auto_melee) и сброса пресета на поражении + очистки в state_hub."""
    from core.models import BossPreset, Notification
    from core.state_hub import LiveStateHub

    engine, acc_id = boss_setup
    hits = []
    hub = LiveStateHub()

    async with get_session(engine) as session:
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
        cfg.boss_auto_melee = True
        cfg.auto_boss_hits = False
        preset = BossPreset(
            account_id=acc_id,
            name="Defeat Test",
            items=[{"bossId": 1, "bossName": "Кирпич", "mode": "pacansky", "count": 2}],
            is_running=True,
            current_step_index=0,
            last_status="В процессе",
        )
        session.add(preset)
        await session.commit()
        await session.refresh(preset)
        preset_id = preset.id

    def mock_handler(request: httpx.Request):
        import json as _json
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={
                "success": True,
                "state": "active",
                "session": {"sessionId": "s_melee", "bossId": 1, "bossName": "Кирпич", "mode": "pacansky", "currentHp": 5000, "maxHp": 10000},
                "weaponStatsEffective": {"punchChestCooldownSec": 28800},
            })
        elif request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={
                "equippedSlots": ["punchChest", "kickBalls"],
                "lastPunchChestTime": None,
                "lastKickBallsTime": "2020-01-01T00:00:00Z",
            })
        elif request.url.path == "/api/boss/use-weapon":
            body = _json.loads(request.content)
            hits.append(body.get("weapon"))
            return httpx.Response(200, json={"success": True, "currentHp": 4000})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    worker = BossWorker(
        account_id=acc_id,
        boss_api=BossAPI(http_client=http_client),
        db_engine=engine,
        enable_jitter=False,
        state_hub=hub,
    )

    hub.update_slice(acc_id, "boss", {"meleeTimestamps": {}, "session": {"currentHp": 5000}})
    melee_res = await worker.trigger_auto_melee()
    assert len(hits) == 2
    assert set(hits) == {"punchChest", "kickBalls"}
    assert melee_res["boss_hp_remaining"] == 4000

    # Проверяем сброс пресета и сохранение уведомления при поражении
    async with get_session(engine) as session:
        p_loaded = await session.get(BossPreset, preset_id)

    await worker.on_boss_fight_finished(
        {
            "outcome": "defeat",
            "bossName": "Кирпич",
            "mode": "pacansky",
            "remainingHp": 4000,
            "maxHp": 10000,
            "sessionId": "s_melee",
        },
        active_preset=p_loaded,
        preset_steps=[{"bossId": 1, "bossName": "Кирпич", "mode": "pacansky"}] * 2,
    )

    async with get_session(engine) as session:
        p_after = await session.get(BossPreset, preset_id)
        assert p_after.is_running is False
        assert "поражение" in (p_after.last_status or "").lower()
        defeat_notif = (
            await session.execute(select(Notification).where(Notification.title.like("%Поражение%")))
        ).scalar_one_or_none()
        assert defeat_notif is not None
        assert defeat_notif.meta_json["outcome"] == "defeat"
        assert defeat_notif.meta_json["remaining_hp"] == 4000
        assert defeat_notif.meta_json["max_hp"] == 10000
    presets_slice = hub.get_slice(acc_id, "presets")
    assert presets_slice is not None
    assert presets_slice.data["activeRun"] is None


@pytest.mark.asyncio
async def test_boss_claim_defeat_does_not_emit_false_victory(tmp_path):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    from core.database import get_engine, get_session, init_db
    from core.models import Account, Notification
    from core.state_hub import state_hub
    from sqlalchemy import select
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_defeat_claim.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    state_hub.clear(1)
    q = state_hub.subscribe(1)
    notifier = SimpleNamespace(notify=AsyncMock())
    boss_api = SimpleNamespace(
        claim_reward=AsyncMock(return_value={"result": "defeat", "isWin": False, "message": "Время боя вышло"}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    worker = BossWorker(account_id=1, boss_api=boss_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    bootstrap = {
        "state": "reward",
        "session": {"bossId": 39, "title": "Воркута", "mode": "pacansky", "currentHp": 120000, "maxHp": 400000000, "sessionId": "sess_vorkuta_loss"},
        "unclaimedRewards": [{"claimId": "cid_loss_1", "bossId": 39}],
    }
    results = {"rewards_claimed": 0, "hits_performed": [], "summoned_bosses": [], "boss_hp_remaining": 120000, "victories": [], "defeats": [], "errors": []}
    claimed = set()
    await worker._claim_pending_rewards(bootstrap, results, None, [], claimed)

    assert results["victories"] == []
    assert results["rewards_claimed"] == 0
    assert len(results["defeats"]) == 1
    assert results["defeats"][0]["boss_name"] == "Воркута"

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert "Босс повержен" not in notifs[0].title
        assert "Победа над боссом" not in notifs[0].title

    evts = []
    while not q.empty():
        evts.append(q.get_nowait())
    sync_evts = [e for e in evts if e.get("type") == "domain_sync"]
    assert any(set(e.get("domains", [])) >= {"boss", "profile", "talents", "notifications"} for e in sync_evts)
    state_hub.unsubscribe(1, q)
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_vorkuta_0859_expired_defeat_not_classified_as_victory(tmp_path):
    """
    Воспроизведение инцидента 08:59 (Воркута Пацанский, 08:01:01):
    claim возвращает {"success": True, "status": "claimed", "rewards": {"result": "defeat", ...}},
    таймер истёк, last_hp > 0, дельта профиля 0 -> строго defeat, без ложной победы и без 'получены'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_vorkuta_defeat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    vorkuta_claim = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b7d5b677e19377f0da45d4f52a",
        "rewards": {
            "mode": "pacansky",
            "time": "2026-11-26T05:58:42.0221039Z",
            "title": "Воркута",
            "bossId": 39,
            "result": "defeat",
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
        },
    }
    started_iso = (datetime.now(timezone.utc) - timedelta(hours=8, minutes=1, seconds=1)).isoformat()
    ends_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 39,
            "title": "Воркута",
            "mode": "pacansky",
            "currentHp": 149444357,
            "maxHp": 400000000,
            "personalDamage": 67,
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
            "startedAt": started_iso,
            "endsAt": ends_iso,
        },
        "unclaimedRewards": [{"claimId": "01a214b7d5b677e19377f0da45d4f52a", "bossId": 39}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value=vorkuta_claim),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"currencies": {"cigarettes": 5000, "sugar": 30000, "rubles": 200, "paper": 100, "soap": 12}})
    )
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res.get("victories") or []) == 0
    assert len(res.get("defeats") or []) == 1
    df = res["defeats"][0]
    assert df["boss_name"] == "Воркута"
    assert df["remaining_hp"] == 149444357
    assert df["max_hp"] == 400000000
    assert df["personal_damage"] == 67

    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Поражение от босса: Воркута (Пацанский)" in tg_msg
    assert "Победа над боссом" not in tg_msg
    assert "получены" not in tg_msg

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert notifs[0].meta_json["outcome"] == "defeat"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_victory_empty_claim_uses_fresh_profile_currencies_delta(tmp_path):
    """
    Победа с явным victory=True без массива rewards в ответе claim:
    свежий запрос player_api.init_player() возвращает currencies -> дельта дополняет награды в TG и Web.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_delta_currencies.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock())
    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"currencies": {"cigarettes": 1000, "sugar": 100, "authority": 500}, "authority": 500}
        return {"currencies": {"cigarettes": 1150, "sugar": 130, "authority": 1000}, "authority": 1000}

    bootstrap = {
        "state": "reward",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_delta_cur"},
        "unclaimedRewards": [{"claimId": "cid_delta_cur", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value={"success": True, "victory": True}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res["victories"]) == 1
    cur_map = {r["currency"]: r["amount"] for r in res["victories"][0]["rewards"]}
    assert cur_map["cigarettes"] == 150
    assert cur_map["sugar"] == 30
    assert cur_map["authority"] == 500

    tg_msg = notifier.notify.call_args[0][0]
    assert "Папиросы +150" in tg_msg
    assert "Сахар +30" in tg_msg
    assert "Авторитет +500" in tg_msg
    assert "получены" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_night_mode_windows_msk_and_worker_isolation():
    """Проверка окон Ночного режима по МСК и того, что is_worker_active не блокирует другие воркеры."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from core.database import is_night_mode_active, is_worker_active

    # 23:00-08:00 МСК: 02:30 МСК = 23:30 UTC предыдущего дня
    cfg_cross = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=23, sleep_end_hour=8)
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)) is False  # 12:00 МСК
    assert is_worker_active(cfg_cross) is True

    # 00:00-08:00 МСК: 03:00 МСК = 00:00 UTC
    cfg_same = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=0, sleep_end_hour=8)
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) is False  # 08:00 МСК
    assert is_worker_active(cfg_same) is True

    # start == end -> не блокирует 24/7
    cfg_eq = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=5, sleep_end_hour=5)
    assert is_night_mode_active(cfg_eq, now_utc=datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_boss_worker_night_mode_allows_claim_blocks_summon_and_attack(tmp_path, monkeypatch):
    """В Ночной режим BossWorker забирает награды (claim), но не призывает и не атакует боссов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config, get_session
    from core.models import BotConfig
    import workers.boss_worker as bw_mod

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as s:
        db_cfg = await s.get(BotConfig, cfg.id)
        db_cfg.sleep_mode_enabled = True
        db_cfg.sleep_start_hour = 0
        db_cfg.sleep_end_hour = 8
        db_cfg.auto_boss_enabled = True
        db_cfg.auto_boss_summon = True
        db_cfg.auto_boss_hits = True
        db_cfg.boss_auto_melee = True
        db_cfg.boss_targets = [1]
        await s.commit()

    monkeypatch.setattr(bw_mod, "is_night_mode_active", lambda c: True)

    bootstraps = [
        # 1. Завершенный бой с наградой -> должен быть заклеймлен ночью!
        {
            "state": "reward",
            "battle": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_night_1"},
            "prisons": [],
        },
        # 2. После клейма слот свободен -> призывать нового ночью НЕЛЬЗЯ!
        {
            "state": "idle",
            "battle": None,
            "prisons": [],
        },
    ]
    claim_mock = AsyncMock(return_value={
        "success": True,
        "rewards": {"result": "victory", "globalReward": {"cigarettes": 100}},
    })
    summon_mock = AsyncMock()
    attack_mock = AsyncMock()
    notifier = SimpleNamespace(notify=AsyncMock())

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=lambda: bootstraps.pop(0) if len(bootstraps) > 1 else bootstraps[0]),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=claim_mock,
        start_boss=summon_mock,
        attack_boss=attack_mock,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"cigarettes": 500, "sugar": 0, "rubles": 0, "paper": 0, "soap": 0, "authority": 0}}))

    worker = BossWorker(account_id=1, boss_api=boss_api, player_api=player_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 1
    assert res.get("night_mode_paused") is True
    assert claim_mock.await_count == 1
    assert summon_mock.await_count == 0
    assert attack_mock.await_count == 0
    assert notifier.notify.await_count == 1
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_finalizing_retry_profile_delta_duration_and_tg_format(tmp_path):
    """
    Быстрая победа между опросами + 'Reward is being finalized' ->
    система НЕ шлет поражение, ретраит claim, дополняет награды из дельты профиля,
    считает длительность ЧЧ:ММ:СС и шлет строгий TG-формат победы без промежуточных атак/призывов.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_finalizing.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    claim_calls = 0

    async def _claim(cid=None):
        nonlocal claim_calls
        claim_calls += 1
        if claim_calls == 1:
            return {"success": False, "status": "not_ready", "message": "Reward is being finalized", "retryAfterMs": 500}
        return {
            "success": True,
            "rewards": [{"type": "cigarettes", "amount": 200}],
            "tattoo": {"id": 12, "name": "Перстень", "set": "Мафия"},
        }

    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"player": {"resources": {"cigarettes": 1000, "authority": 500, "sugar": 10}}}
        return {"player": {"resources": {"cigarettes": 1200, "authority": 550, "sugar": 25}}}

    started_iso = (datetime.now(timezone.utc) - timedelta(seconds=95)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 1,
            "title": "Кирпич",
            "mode": "pacansky",
            "currentHp": 891,
            "maxHp": 1000,
            "sessionId": "sess_kirpich_fast",
            "startedAt": started_iso,
        },
        "unclaimedRewards": [{"claimId": "cid_fast_1", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=_claim,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert claim_calls == 2
    assert len(res.get("defeats") or []) == 0
    assert len(res["victories"]) == 1
    vic = res["victories"][0]
    assert vic["boss_name"] == "Кирпич"
    assert vic["duration_sec"] >= 90
    assert ":" in vic["duration_formatted"]

    # Проверяем, что дельта профиля добавила authority (+50) и sugar (+15) без дублирования cigarettes (+200)
    cur_map = {r["currency"]: r["amount"] for r in vic["rewards"]}
    assert cur_map["cigarettes"] == 200
    assert cur_map["authority"] == 50
    assert cur_map["sugar"] == 15

    # Проверяем строгий формат TG-уведомления
    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Победа над боссом: Кирпич (Пацанский)" in tg_msg
    assert "🔥 Награды:" in tg_msg
    assert "⏱️ Бой продлился:" in tg_msg
    assert "Битва с боссом:" not in tg_msg
    assert "Призвано боссов:" not in tg_msg

    # Проверяем сохранение в БД для Web
    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert "Победа над боссом: Кирпич (Пацанский)" in notifs[0].title
        assert notifs[0].meta_json.get("duration_formatted")
        assert len(notifs[0].meta_json.get("rewards") or []) >= 3

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_vorkuta_0859_expired_defeat_not_classified_as_victory(tmp_path):
    """
    Воспроизведение инцидента 08:59 (Воркута Пацанский, 08:01:01):
    claim возвращает {"success": True, "status": "claimed", "rewards": {"result": "defeat", ...}},
    таймер истёк, last_hp > 0, дельта профиля 0 -> строго defeat, без ложной победы и без 'получены'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_vorkuta_defeat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    vorkuta_claim = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b7d5b677e19377f0da45d4f52a",
        "rewards": {
            "mode": "pacansky",
            "time": "2026-11-26T05:58:42.0221039Z",
            "title": "Воркута",
            "bossId": 39,
            "result": "defeat",
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
        },
    }
    started_iso = (datetime.now(timezone.utc) - timedelta(hours=8, minutes=1, seconds=1)).isoformat()
    ends_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 39,
            "title": "Воркута",
            "mode": "pacansky",
            "currentHp": 149444357,
            "maxHp": 400000000,
            "personalDamage": 67,
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
            "startedAt": started_iso,
            "endsAt": ends_iso,
        },
        "unclaimedRewards": [{"claimId": "01a214b7d5b677e19377f0da45d4f52a", "bossId": 39}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value=vorkuta_claim),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"currencies": {"cigarettes": 5000, "sugar": 30000, "rubles": 200, "paper": 100, "soap": 12}})
    )
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res.get("victories") or []) == 0
    assert len(res.get("defeats") or []) == 1
    df = res["defeats"][0]
    assert df["boss_name"] == "Воркута"
    assert df["remaining_hp"] == 149444357
    assert df["max_hp"] == 400000000
    assert df["personal_damage"] == 67

    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Поражение от босса: Воркута (Пацанский)" in tg_msg
    assert "Победа над боссом" not in tg_msg
    assert "получены" not in tg_msg

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert notifs[0].meta_json["outcome"] == "defeat"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_victory_empty_claim_uses_fresh_profile_currencies_delta(tmp_path):
    """
    Победа с явным victory=True без массива rewards в ответе claim:
    свежий запрос player_api.init_player() возвращает currencies -> дельта дополняет награды в TG и Web.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_delta_currencies.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock())
    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"currencies": {"cigarettes": 1000, "sugar": 100, "authority": 500}, "authority": 500}
        return {"currencies": {"cigarettes": 1150, "sugar": 130, "authority": 1000}, "authority": 1000}

    bootstrap = {
        "state": "reward",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_delta_cur"},
        "unclaimedRewards": [{"claimId": "cid_delta_cur", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value={"success": True, "victory": True}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res["victories"]) == 1
    cur_map = {r["currency"]: r["amount"] for r in res["victories"][0]["rewards"]}
    assert cur_map["cigarettes"] == 150
    assert cur_map["sugar"] == 30
    assert cur_map["authority"] == 500

    tg_msg = notifier.notify.call_args[0][0]
    assert "Папиросы +150" in tg_msg
    assert "Сахар +30" in tg_msg
    assert "Авторитет +500" in tg_msg
    assert "получены" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_night_mode_windows_msk_and_worker_isolation():
    """Проверка окон Ночного режима по МСК и того, что is_worker_active не блокирует другие воркеры."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from core.database import is_night_mode_active, is_worker_active

    # 23:00-08:00 МСК: 02:30 МСК = 23:30 UTC предыдущего дня
    cfg_cross = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=23, sleep_end_hour=8)
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)) is False  # 12:00 МСК
    assert is_worker_active(cfg_cross) is True

    # 00:00-08:00 МСК: 03:00 МСК = 00:00 UTC
    cfg_same = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=0, sleep_end_hour=8)
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) is False  # 08:00 МСК
    assert is_worker_active(cfg_same) is True

    # start == end -> не блокирует 24/7
    cfg_eq = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=5, sleep_end_hour=5)
    assert is_night_mode_active(cfg_eq, now_utc=datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_boss_worker_night_mode_allows_claim_blocks_summon_and_attack(tmp_path, monkeypatch):
    """В Ночной режим BossWorker забирает награды (claim), но не призывает и не атакует боссов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config, get_session
    from core.models import BotConfig
    import workers.boss_worker as bw_mod

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as s:
        db_cfg = await s.get(BotConfig, cfg.id)
        db_cfg.sleep_mode_enabled = True
        db_cfg.sleep_start_hour = 0
        db_cfg.sleep_end_hour = 8
        db_cfg.auto_boss_enabled = True
        db_cfg.auto_boss_summon = True
        db_cfg.auto_boss_hits = True
        db_cfg.boss_auto_melee = True
        db_cfg.boss_targets = [1]
        await s.commit()

    monkeypatch.setattr(bw_mod, "is_night_mode_active", lambda c: True)

    bootstraps = [
        # 1. Завершенный бой с наградой -> должен быть заклеймлен ночью!
        {
            "state": "reward",
            "battle": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_night_1"},
            "prisons": [],
        },
        # 2. После клейма слот свободен -> призывать нового ночью НЕЛЬЗЯ!
        {
            "state": "idle",
            "battle": None,
            "prisons": [],
        },
    ]
    claim_mock = AsyncMock(return_value={
        "success": True,
        "rewards": {"result": "victory", "globalReward": {"cigarettes": 100}},
    })
    summon_mock = AsyncMock()
    attack_mock = AsyncMock()
    notifier = SimpleNamespace(notify=AsyncMock())

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=lambda: bootstraps.pop(0) if len(bootstraps) > 1 else bootstraps[0]),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=claim_mock,
        start_boss=summon_mock,
        attack_boss=attack_mock,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"cigarettes": 500, "sugar": 0, "rubles": 0, "paper": 0, "soap": 0, "authority": 0}}))

    worker = BossWorker(account_id=1, boss_api=boss_api, player_api=player_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 1
    assert res.get("night_mode_paused") is True
    assert claim_mock.await_count == 1
    assert summon_mock.await_count == 0
    assert attack_mock.await_count == 0
    assert notifier.notify.await_count == 1
    await dispose_test_pg_engine(engine)



@pytest.mark.asyncio
async def test_boss_defeat_hp_cascade_all_cases(tmp_path):
    """
    Проверка каскада определения оставшегося HP при поражении от босса:
    1. Сервер вернул нули после таймаута, но есть живой снимок (18 500 / 50 000 -> 37%).
    2. Сервер вернул totalDamage без hp/maxHp -> max_hp из каталога, remaining_hp = max_hp - total_damage.
    3. Рестарт воркера -> живой снимок восстановлен из SQLite.
    4. Малый остаток HP (5 / 100 000) -> <0.1%, не 0%.
    5. Данных нет вообще -> hp_known=False, remaining_hp=None, 'нет данных'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from core.drop_parser import DropParser
    from workers.boss_worker import BossWorker, resolve_defeat_boss_hp

    db_path = tmp_path / "boss_defeat_cascade.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    # Кейс 1 + Кейс 3 (перезапуск воркера): сохраняем снимок первым инстансом, читаем вторым
    notifier = SimpleNamespace(notify=AsyncMock())
    boss_api = SimpleNamespace(
        claim_reward=AsyncMock(return_value={"result": "defeat", "isWin": False, "message": "Время боя вышло"}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    worker1 = BossWorker(account_id=1, boss_api=boss_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    await worker1._save_live_battle_snapshot(
        {"bossId": 3, "title": "Махно", "mode": "pacansky", "currentHp": 18500, "maxHp": 50000, "sessionId": "sess_makhno_1"},
        boss_name="Махно",
    )
    # Имитация перезапуска: новый BossWorker с пустой памятью
    worker2 = BossWorker(account_id=1, boss_api=boss_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    bootstrap_zeroed = {
        "state": "reward",
        "session": {"bossId": 3, "title": "Махно", "mode": "pacansky", "currentHp": 0, "maxHp": 0, "sessionId": "sess_makhno_1"},
        "unclaimedRewards": [{"claimId": "cid_makhno_1", "bossId": 3}],
    }
    results = {"rewards_claimed": 0, "hits_performed": [], "summoned_bosses": [], "boss_hp_remaining": None, "victories": [], "defeats": [], "errors": []}
    await worker2._claim_pending_rewards(bootstrap_zeroed, results, None, [], set())

    assert len(results["defeats"]) == 1
    df1 = results["defeats"][0]
    assert df1["remaining_hp"] == 18500
    assert df1["max_hp"] == 50000
    assert df1["hp_percent"] == 37.0
    assert df1["hp_known"] is True

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        meta = notifs[0].meta_json
        assert meta["remaining_hp"] == 18500
        assert meta["max_hp"] == 50000
        assert meta["hp_percent"] == 37.0
        assert meta["hp_known"] is True

    # Кейс 2: сервер вернул totalDamage без hp/maxHp -> max_hp из каталога (Воркута pacansky = 400_000_000)
    res2 = resolve_defeat_boss_hp(
        server_payload={"totalDamage": 125000000},
        battle=None,
        snapshot=None,
        boss_id=39,
        boss_name="Воркута",
        mode="pacansky",
    )
    assert res2["hp_known"] is True
    assert res2["max_hp"] == 400000000
    assert res2["remaining_hp"] == 275000000

    # Кейс 4: малый остаток HP (5 / 100 000) -> <0.1%, не 0%
    assert DropParser.format_hp_percent(5, 100000) == "<0.1%"
    assert DropParser.format_space_num(18500) == "18 500"

    # Кейс 5: данных нет вообще -> hp_known=False, remaining_hp=None
    res5 = resolve_defeat_boss_hp(server_payload={}, battle={"currentHp": 0, "maxHp": 0}, snapshot=None, boss_id=99999, boss_name="Неизвестный", mode="pacansky")
    assert res5["hp_known"] is False
    assert res5["remaining_hp"] is None
    parsed5 = DropParser.parse_boss_defeat(boss_name="Неизвестный", mode="pacansky", remaining_hp=res5["remaining_hp"], max_hp=res5["max_hp"], hp_known=res5["hp_known"])
    assert parsed5["meta_json"]["hp_known"] is False
    assert parsed5["meta_json"]["remaining_hp"] is None
    assert parsed5["meta_json"]["max_hp"] is None

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_vorkuta_0859_expired_defeat_not_classified_as_victory(tmp_path):
    """
    Воспроизведение инцидента 08:59 (Воркута Пацанский, 08:01:01):
    claim возвращает {"success": True, "status": "claimed", "rewards": {"result": "defeat", ...}},
    таймер истёк, last_hp > 0, дельта профиля 0 -> строго defeat, без ложной победы и без 'получены'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_vorkuta_defeat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    vorkuta_claim = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b7d5b677e19377f0da45d4f52a",
        "rewards": {
            "mode": "pacansky",
            "time": "2026-11-26T05:58:42.0221039Z",
            "title": "Воркута",
            "bossId": 39,
            "result": "defeat",
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
        },
    }
    started_iso = (datetime.now(timezone.utc) - timedelta(hours=8, minutes=1, seconds=1)).isoformat()
    ends_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 39,
            "title": "Воркута",
            "mode": "pacansky",
            "currentHp": 149444357,
            "maxHp": 400000000,
            "personalDamage": 67,
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
            "startedAt": started_iso,
            "endsAt": ends_iso,
        },
        "unclaimedRewards": [{"claimId": "01a214b7d5b677e19377f0da45d4f52a", "bossId": 39}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value=vorkuta_claim),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"currencies": {"cigarettes": 5000, "sugar": 30000, "rubles": 200, "paper": 100, "soap": 12}})
    )
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res.get("victories") or []) == 0
    assert len(res.get("defeats") or []) == 1
    df = res["defeats"][0]
    assert df["boss_name"] == "Воркута"
    assert df["remaining_hp"] == 149444357
    assert df["max_hp"] == 400000000
    assert df["personal_damage"] == 67

    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Поражение от босса: Воркута (Пацанский)" in tg_msg
    assert "Победа над боссом" not in tg_msg
    assert "получены" not in tg_msg

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert notifs[0].meta_json["outcome"] == "defeat"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_victory_empty_claim_uses_fresh_profile_currencies_delta(tmp_path):
    """
    Победа с явным victory=True без массива rewards в ответе claim:
    свежий запрос player_api.init_player() возвращает currencies -> дельта дополняет награды в TG и Web.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_delta_currencies.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock())
    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"currencies": {"cigarettes": 1000, "sugar": 100, "authority": 500}, "authority": 500}
        return {"currencies": {"cigarettes": 1150, "sugar": 130, "authority": 1000}, "authority": 1000}

    bootstrap = {
        "state": "reward",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_delta_cur"},
        "unclaimedRewards": [{"claimId": "cid_delta_cur", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value={"success": True, "victory": True}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res["victories"]) == 1
    cur_map = {r["currency"]: r["amount"] for r in res["victories"][0]["rewards"]}
    assert cur_map["cigarettes"] == 150
    assert cur_map["sugar"] == 30
    assert cur_map["authority"] == 500

    tg_msg = notifier.notify.call_args[0][0]
    assert "Папиросы +150" in tg_msg
    assert "Сахар +30" in tg_msg
    assert "Авторитет +500" in tg_msg
    assert "получены" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_night_mode_windows_msk_and_worker_isolation():
    """Проверка окон Ночного режима по МСК и того, что is_worker_active не блокирует другие воркеры."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from core.database import is_night_mode_active, is_worker_active

    # 23:00-08:00 МСК: 02:30 МСК = 23:30 UTC предыдущего дня
    cfg_cross = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=23, sleep_end_hour=8)
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)) is False  # 12:00 МСК
    assert is_worker_active(cfg_cross) is True

    # 00:00-08:00 МСК: 03:00 МСК = 00:00 UTC
    cfg_same = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=0, sleep_end_hour=8)
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) is False  # 08:00 МСК
    assert is_worker_active(cfg_same) is True

    # start == end -> не блокирует 24/7
    cfg_eq = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=5, sleep_end_hour=5)
    assert is_night_mode_active(cfg_eq, now_utc=datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_boss_worker_night_mode_allows_claim_blocks_summon_and_attack(tmp_path, monkeypatch):
    """В Ночной режим BossWorker забирает награды (claim), но не призывает и не атакует боссов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config, get_session
    from core.models import BotConfig
    import workers.boss_worker as bw_mod

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as s:
        db_cfg = await s.get(BotConfig, cfg.id)
        db_cfg.sleep_mode_enabled = True
        db_cfg.sleep_start_hour = 0
        db_cfg.sleep_end_hour = 8
        db_cfg.auto_boss_enabled = True
        db_cfg.auto_boss_summon = True
        db_cfg.auto_boss_hits = True
        db_cfg.boss_auto_melee = True
        db_cfg.boss_targets = [1]
        await s.commit()

    monkeypatch.setattr(bw_mod, "is_night_mode_active", lambda c: True)

    bootstraps = [
        # 1. Завершенный бой с наградой -> должен быть заклеймлен ночью!
        {
            "state": "reward",
            "battle": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_night_1"},
            "prisons": [],
        },
        # 2. После клейма слот свободен -> призывать нового ночью НЕЛЬЗЯ!
        {
            "state": "idle",
            "battle": None,
            "prisons": [],
        },
    ]
    claim_mock = AsyncMock(return_value={
        "success": True,
        "rewards": {"result": "victory", "globalReward": {"cigarettes": 100}},
    })
    summon_mock = AsyncMock()
    attack_mock = AsyncMock()
    notifier = SimpleNamespace(notify=AsyncMock())

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=lambda: bootstraps.pop(0) if len(bootstraps) > 1 else bootstraps[0]),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=claim_mock,
        start_boss=summon_mock,
        attack_boss=attack_mock,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"cigarettes": 500, "sugar": 0, "rubles": 0, "paper": 0, "soap": 0, "authority": 0}}))

    worker = BossWorker(account_id=1, boss_api=boss_api, player_api=player_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 1
    assert res.get("night_mode_paused") is True
    assert claim_mock.await_count == 1
    assert summon_mock.await_count == 0
    assert attack_mock.await_count == 0
    assert notifier.notify.await_count == 1
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_finalizing_retry_profile_delta_duration_and_tg_format(tmp_path):
    """
    Быстрая победа между опросами + 'Reward is being finalized' ->
    система НЕ шлет поражение, ретраит claim, дополняет награды из дельты профиля,
    считает длительность ЧЧ:ММ:СС и шлет строгий TG-формат победы без промежуточных атак/призывов.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_finalizing.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    claim_calls = 0

    async def _claim(cid=None):
        nonlocal claim_calls
        claim_calls += 1
        if claim_calls == 1:
            return {"success": False, "status": "not_ready", "message": "Reward is being finalized", "retryAfterMs": 500}
        return {
            "success": True,
            "rewards": [{"type": "cigarettes", "amount": 200}],
            "tattoo": {"id": 12, "name": "Перстень", "set": "Мафия"},
        }

    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"player": {"resources": {"cigarettes": 1000, "authority": 500, "sugar": 10}}}
        return {"player": {"resources": {"cigarettes": 1200, "authority": 550, "sugar": 25}}}

    started_iso = (datetime.now(timezone.utc) - timedelta(seconds=95)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 1,
            "title": "Кирпич",
            "mode": "pacansky",
            "currentHp": 891,
            "maxHp": 1000,
            "sessionId": "sess_kirpich_fast",
            "startedAt": started_iso,
        },
        "unclaimedRewards": [{"claimId": "cid_fast_1", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=_claim,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert claim_calls == 2
    assert len(res.get("defeats") or []) == 0
    assert len(res["victories"]) == 1
    vic = res["victories"][0]
    assert vic["boss_name"] == "Кирпич"
    assert vic["duration_sec"] >= 90
    assert ":" in vic["duration_formatted"]

    # Проверяем, что дельта профиля добавила authority (+50) и sugar (+15) без дублирования cigarettes (+200)
    cur_map = {r["currency"]: r["amount"] for r in vic["rewards"]}
    assert cur_map["cigarettes"] == 200
    assert cur_map["authority"] == 50
    assert cur_map["sugar"] == 15

    # Проверяем строгий формат TG-уведомления
    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Победа над боссом: Кирпич (Пацанский)" in tg_msg
    assert "🔥 Награды:" in tg_msg
    assert "⏱️ Бой продлился:" in tg_msg
    assert "Битва с боссом:" not in tg_msg
    assert "Призвано боссов:" not in tg_msg

    # Проверяем сохранение в БД для Web
    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert "Победа над боссом: Кирпич (Пацанский)" in notifs[0].title
        assert notifs[0].meta_json.get("duration_formatted")
        assert len(notifs[0].meta_json.get("rewards") or []) >= 3

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_vorkuta_0859_expired_defeat_not_classified_as_victory(tmp_path):
    """
    Воспроизведение инцидента 08:59 (Воркута Пацанский, 08:01:01):
    claim возвращает {"success": True, "status": "claimed", "rewards": {"result": "defeat", ...}},
    таймер истёк, last_hp > 0, дельта профиля 0 -> строго defeat, без ложной победы и без 'получены'.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from datetime import datetime, timezone, timedelta
    from core.database import get_engine, init_db, get_session
    from core.models import Account, Notification
    from workers.boss_worker import BossWorker
    from sqlalchemy import select

    db_path = tmp_path / "boss_vorkuta_defeat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="79001112233", nickname="Test"))
        await session.commit()

    notifier = SimpleNamespace(notify=AsyncMock())
    vorkuta_claim = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b7d5b677e19377f0da45d4f52a",
        "rewards": {
            "mode": "pacansky",
            "time": "2026-11-26T05:58:42.0221039Z",
            "title": "Воркута",
            "bossId": 39,
            "result": "defeat",
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
        },
    }
    started_iso = (datetime.now(timezone.utc) - timedelta(hours=8, minutes=1, seconds=1)).isoformat()
    ends_iso = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    bootstrap = {
        "state": "reward",
        "session": {
            "bossId": 39,
            "title": "Воркута",
            "mode": "pacansky",
            "currentHp": 149444357,
            "maxHp": 400000000,
            "personalDamage": 67,
            "sessionId": "01a214b7d5b677e19377f0da45d4f52a",
            "startedAt": started_iso,
            "endsAt": ends_iso,
        },
        "unclaimedRewards": [{"claimId": "01a214b7d5b677e19377f0da45d4f52a", "bossId": 39}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value=vorkuta_claim),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"currencies": {"cigarettes": 5000, "sugar": 30000, "rubles": 200, "paper": 100, "soap": 12}})
    )
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res.get("victories") or []) == 0
    assert len(res.get("defeats") or []) == 1
    df = res["defeats"][0]
    assert df["boss_name"] == "Воркута"
    assert df["remaining_hp"] == 149444357
    assert df["max_hp"] == 400000000
    assert df["personal_damage"] == 67

    notifier.notify.assert_awaited_once()
    tg_msg = notifier.notify.call_args[0][0]
    assert "Поражение от босса: Воркута (Пацанский)" in tg_msg
    assert "Победа над боссом" not in tg_msg
    assert "получены" not in tg_msg

    async with get_session(engine) as session:
        notifs = (await session.execute(select(Notification))).scalars().all()
        assert len(notifs) == 1
        assert notifs[0].title == "Поражение от босса: Воркута (Пацанский)"
        assert notifs[0].meta_json["outcome"] == "defeat"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_victory_empty_claim_uses_fresh_profile_currencies_delta(tmp_path):
    """
    Победа с явным victory=True без массива rewards в ответе claim:
    свежий запрос player_api.init_player() возвращает currencies -> дельта дополняет награды в TG и Web.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_delta_currencies.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock())
    init_calls = 0

    async def _init_player():
        nonlocal init_calls
        init_calls += 1
        if init_calls == 1:
            return {"currencies": {"cigarettes": 1000, "sugar": 100, "authority": 500}, "authority": 500}
        return {"currencies": {"cigarettes": 1150, "sugar": 130, "authority": 1000}, "authority": 1000}

    bootstrap = {
        "state": "reward",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_delta_cur"},
        "unclaimedRewards": [{"claimId": "cid_delta_cur", "bossId": 1}],
    }
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=AsyncMock(return_value={"success": True, "victory": True}),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=_init_player)
    worker = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        enable_jitter=False,
    )

    res = await worker.run_cycle()
    assert len(res["victories"]) == 1
    cur_map = {r["currency"]: r["amount"] for r in res["victories"][0]["rewards"]}
    assert cur_map["cigarettes"] == 150
    assert cur_map["sugar"] == 30
    assert cur_map["authority"] == 500

    tg_msg = notifier.notify.call_args[0][0]
    assert "Папиросы +150" in tg_msg
    assert "Сахар +30" in tg_msg
    assert "Авторитет +500" in tg_msg
    assert "получены" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_night_mode_windows_msk_and_worker_isolation():
    """Проверка окон Ночного режима по МСК и того, что is_worker_active не блокирует другие воркеры."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from core.database import is_night_mode_active, is_worker_active

    # 23:00-08:00 МСК: 02:30 МСК = 23:30 UTC предыдущего дня
    cfg_cross = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=23, sleep_end_hour=8)
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_cross, now_utc=datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)) is False  # 12:00 МСК
    assert is_worker_active(cfg_cross) is True

    # 00:00-08:00 МСК: 03:00 МСК = 00:00 UTC
    cfg_same = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=0, sleep_end_hour=8)
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc)) is True
    assert is_night_mode_active(cfg_same, now_utc=datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) is False  # 08:00 МСК
    assert is_worker_active(cfg_same) is True

    # start == end -> не блокирует 24/7
    cfg_eq = SimpleNamespace(is_paused=False, sleep_mode_enabled=True, sleep_start_hour=5, sleep_end_hour=5)
    assert is_night_mode_active(cfg_eq, now_utc=datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc)) is False


@pytest.mark.asyncio
async def test_boss_worker_night_mode_allows_claim_blocks_summon_and_attack(tmp_path, monkeypatch):
    """В Ночной режим BossWorker забирает награды (claim), но не призывает и не атакует боссов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config, get_session
    from core.models import BotConfig
    import workers.boss_worker as bw_mod

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    cfg = await get_or_create_config(1, engine)
    async with get_session(engine) as s:
        db_cfg = await s.get(BotConfig, cfg.id)
        db_cfg.sleep_mode_enabled = True
        db_cfg.sleep_start_hour = 0
        db_cfg.sleep_end_hour = 8
        db_cfg.auto_boss_enabled = True
        db_cfg.auto_boss_summon = True
        db_cfg.auto_boss_hits = True
        db_cfg.boss_auto_melee = True
        db_cfg.boss_targets = [1]
        await s.commit()

    monkeypatch.setattr(bw_mod, "is_night_mode_active", lambda c: True)

    bootstraps = [
        # 1. Завершенный бой с наградой -> должен быть заклеймлен ночью!
        {
            "state": "reward",
            "battle": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 0, "maxHp": 1000, "sessionId": "s_night_1"},
            "prisons": [],
        },
        # 2. После клейма слот свободен -> призывать нового ночью НЕЛЬЗЯ!
        {
            "state": "idle",
            "battle": None,
            "prisons": [],
        },
    ]
    claim_mock = AsyncMock(return_value={
        "success": True,
        "rewards": {"result": "victory", "globalReward": {"cigarettes": 100}},
    })
    summon_mock = AsyncMock()
    attack_mock = AsyncMock()
    notifier = SimpleNamespace(notify=AsyncMock())

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=lambda: bootstraps.pop(0) if len(bootstraps) > 1 else bootstraps[0]),
        get_all_bosses=AsyncMock(return_value=[]),
        get_weapons=AsyncMock(return_value={}),
        claim_reward=claim_mock,
        start_boss=summon_mock,
        attack_boss=attack_mock,
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    player_api = SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"cigarettes": 500, "sugar": 0, "rubles": 0, "paper": 0, "soap": 0, "authority": 0}}))

    worker = BossWorker(account_id=1, boss_api=boss_api, player_api=player_api, db_engine=engine, notifier=notifier, enable_jitter=False)
    res = await worker.run_cycle()

    assert res["rewards_claimed"] == 1
    assert res.get("night_mode_paused") is True
    assert claim_mock.await_count == 1
    assert summon_mock.await_count == 0
    assert attack_mock.await_count == 0
    assert notifier.notify.await_count == 1
    await dispose_test_pg_engine(engine)






@pytest.mark.asyncio
async def test_kresty_day_2_unlocks_lyutyy_for_catalog_and_boss_worker():
    """
    Регрессия бага: get_all_prisons() не содержит dayRuns/nightRuns,
    поэтому fetch_enriched_prisons_list + BossWorker._fetch_prisons_safe обязаны
    подтягивать dayRuns из get_prison_state(pid) и разблокировать Лютого при День: 2.
    """
    from unittest.mock import AsyncMock
    from client.api.boss import BossAPI, _load_bosses_catalog
    from client.api.prison import fetch_enriched_prisons_list
    from core.state_hub import state_hub

    state_hub.clear(1)
    prison_api = AsyncMock()
    prison_api.get_all_prisons.return_value = {
        "prisons": [
            {"id": 4, "name": "КРЕСТЫ", "isUnlocked": True},
        ]
    }
    # Кейс 1: Кресты День 2 -> Лютый (id=4, requiredPrisonId=4, requiredRuns=2) разблокирован!
    # Имитируем реальный ответ /api/player/prison/4 с обёрткой {"success": True, "data": {...}}
    prison_api.get_prison_state.return_value = {"success": True, "data": {"dayRuns": 2, "nightRuns": 0}}
    enriched_2 = await fetch_enriched_prisons_list(prison_api)
    assert enriched_2[0]["dayRuns"] == 2

    lyutyy = next(dict(b) for b in _load_bosses_catalog() if b["id"] == 4)
    boot = {"playerStats": {"keys": {"3": 8}, "wins": {}, "dailyWins": {}, "dailyBossBattleLimit": 7}}
    res_unlocked = BossAPI.evaluate_bosses_availability([dict(lyutyy)], bootstrap=boot, prisons_data=enriched_2)
    assert res_unlocked[0]["isLocked"] is False
    assert res_unlocked[0]["canAttack"] is True

    # Кейс 2: Даже при День 1 -> Лютый открыт (локальные requiredPrisonId больше не блокируют боссов)
    prison_api.get_prison_state.return_value = {"dayRuns": 1, "nightRuns": 0}
    enriched_1 = await fetch_enriched_prisons_list(prison_api)
    res_unlocked_day1 = BossAPI.evaluate_bosses_availability([dict(lyutyy)], bootstrap=boot, prisons_data=enriched_1)
    assert res_unlocked_day1[0]["isLocked"] is False
    assert res_unlocked_day1[0]["canAttack"] is True

    # Кейс 3: BossWorker._fetch_prisons_safe после prison_completed (dirty=True)
    prison_api.get_prison_state.return_value = {"dayRuns": 2, "nightRuns": 0}
    state_hub.notify_mutation(1, "prison_completed", reason="test_2nd_run")
    bw = BossWorker(account_id=1, boss_api=AsyncMock(), prison_api=prison_api, enable_jitter=False)
    pr_for_worker = await bw._fetch_prisons_safe()
    assert pr_for_worker["prisons"][0]["dayRuns"] == 2



@pytest.mark.asyncio
async def test_boss_worker_live_mode_change_between_battles(boss_setup):
    """
    Live-смена режима атаки между боями без перезапуска воркера:
    бой 1 в pacansky -> обновление boss_targets на avtoritetny -> следующий бой в avtoritetny.
    """
    from core.database import get_or_create_config

    engine, acc_id = boss_setup
    async with get_session(engine) as session:
        cfg = await get_or_create_config(acc_id, engine)
        cfg.is_paused = False
        cfg.sleep_mode_enabled = False
        cfg.auto_boss_enabled = True
        cfg.auto_boss_summon = True
        cfg.auto_boss_hits = True
        cfg.boss_auto_melee = True
        cfg.boss_targets = [{"bossId": 59, "mode": "pacansky", "limit": 7, "enabled": True}]
        session.add(cfg)
        await session.commit()

    start_calls = []
    boot_state = {"phase": 0}

    def mock_handler(request: httpx.Request):
        path = request.url.path
        if path == "/api/boss/bootstrap":
            if boot_state["phase"] == 0:
                return httpx.Response(200, json={"success": True, "state": "idle", "session": None, "playerStats": {"keys": {}, "dailyWins": {}}})
            if boot_state["phase"] == 1:
                return httpx.Response(200, json={
                    "success": True,
                    "state": "active",
                    "session": {
                        "sessionId": "s_live_1",
                        "bossId": 59,
                        "mode": "pacansky",
                        "currentHp": 100,
                        "maxHp": 500,
                        "weapons": {},
                    },
                    "weaponStats": {"punchChestCooldownSec": 28800, "kickBallsCooldownSec": 28800, "pokeEyesCooldownSec": 28800, "kneeEarCooldownSec": 28800},
                })
            if boot_state["phase"] == 2:
                return httpx.Response(200, json={"success": True, "state": "idle", "session": None, "playerStats": {"keys": {}, "dailyWins": {}}})
            return httpx.Response(200, json={
                "success": True,
                "state": "active",
                "session": {
                    "sessionId": "s_live_2",
                    "bossId": 59,
                    "mode": "avtoritetny",
                    "currentHp": 1000,
                    "maxHp": 1000,
                    "weapons": {},
                },
                "weaponStats": {"punchChestCooldownSec": 28800, "kickBallsCooldownSec": 28800, "pokeEyesCooldownSec": 28800, "kneeEarCooldownSec": 28800},
            })
        if path == "/api/boss/all":
            return httpx.Response(200, json={"bosses": [{"id": 59, "name": "Кирпич", "isLocked": False, "canAttack": True}]})
        if path == "/api/boss/start-attack":
            import json as _json
            body = _json.loads(request.content.decode("utf-8"))
            start_calls.append(body)
            boot_state["phase"] = 1 if len(start_calls) == 1 else 3
            return httpx.Response(200, json={"success": True})
        if path == "/api/boss/use-weapon":
            boot_state["phase"] = 2
            return httpx.Response(200, json={"success": True, "currentHp": 0, "bossDefeated": True, "state": "reward", "claimId": "c_live_1"})
        if path == "/api/boss/claim-reward":
            return httpx.Response(200, json={"success": True, "rewards": []})
        if path == "/api/player/bootstrap":
            return httpx.Response(200, json={"cigarettes": 100})
        if path == "/api/boss/friend-damage":
            return httpx.Response(200, json={"items": []})
        return httpx.Response(200, json={"success": True})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)
    worker = BossWorker(account_id=acc_id, boss_api=boss_api, db_engine=engine, enable_jitter=False)

    # Перехватываем _claim_reward_with_retry / окончание боя: меняем режим в БД между 1-й и 2-й атакой
    orig_load = worker._load_fresh_boss_config

    async def _switching_load():
        if len(start_calls) == 1 and boot_state["phase"] == 2:
            async with get_session(engine) as s:
                c = await get_or_create_config(acc_id, engine)
                c.boss_targets = [{"bossId": 59, "mode": "avtoritetny", "limit": 7, "enabled": True}]
                s.add(c)
                await s.commit()
        return await orig_load()

    worker._load_fresh_boss_config = _switching_load  # type: ignore[method-assign]

    res = await worker.run_cycle()
    assert len(start_calls) >= 2
    assert start_calls[0]["mode"] == "pacansky"
    assert start_calls[1]["mode"] == "avtoritetny"
    assert res["summoned_bosses"][0]["mode"] == "pacansky"
    assert res["summoned_bosses"][1]["mode"] == "avtoritetny"


@pytest.mark.asyncio
async def test_boss_worker_live_priority_reorder_and_removal(boss_setup):
    """
    Live-смена приоритета ротации и удаление босса из очереди:
    1) Кирпич -> Сизый меняем на Сизый -> Кирпич => воркер призывает Сизого.
    2) Удаляем Сизого из очереди => следующий призыв выбирает Кирпича.
    """
    from core.database import get_or_create_config

    engine, acc_id = boss_setup
    async with get_session(engine) as session:
        cfg = await get_or_create_config(acc_id, engine)
        cfg.is_paused = False
        cfg.sleep_mode_enabled = False
        cfg.auto_boss_enabled = True
        cfg.auto_boss_summon = True
        cfg.auto_boss_hits = False
        cfg.boss_auto_melee = False
        cfg.boss_targets = [
            {"bossId": 59, "mode": "pacansky", "limit": 7, "enabled": True},
            {"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True},
        ]
        session.add(cfg)
        await session.commit()

    start_calls = []

    def mock_handler(request: httpx.Request):
        path = request.url.path
        if path == "/api/boss/bootstrap":
            return httpx.Response(200, json={"success": True, "state": "idle", "session": None, "playerStats": {"keys": {}, "dailyWins": {}}})
        if path == "/api/boss/all":
            return httpx.Response(200, json={
                "bosses": [
                    {"id": 59, "name": "Кирпич", "isLocked": False, "canAttack": True},
                    {"id": 2, "name": "Сизый", "isLocked": False, "canAttack": True},
                ]
            })
        if path == "/api/boss/start-attack":
            import json as _json
            body = _json.loads(request.content.decode("utf-8"))
            start_calls.append(body)
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"success": True})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    auth_provider = AuthProvider(account_id=acc_id, http_client=mock_client, db_engine=engine)
    http_client = GameHttpClient(auth_provider=auth_provider, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)
    worker = BossWorker(account_id=acc_id, boss_api=boss_api, db_engine=engine, enable_jitter=False)

    # 1. Меняем приоритет на Сизый (2) -> Кирпич (59)
    async with get_session(engine) as session:
        cfg = await get_or_create_config(acc_id, engine)
        cfg.boss_targets = [
            {"bossId": 2, "mode": "avtoritetny", "limit": 7, "enabled": True},
            {"bossId": 59, "mode": "pacansky", "limit": 7, "enabled": True},
        ]
        session.add(cfg)
        await session.commit()

    await worker.run_cycle()
    assert len(start_calls) == 1
    assert start_calls[0]["bossId"] == 2
    assert start_calls[0]["mode"] == "avtoritetny"

    # 2. Удаляем Сизого (2) из очереди -> остается только Кирпич (59)
    async with get_session(engine) as session:
        cfg = await get_or_create_config(acc_id, engine)
        cfg.boss_targets = [
            {"bossId": 59, "mode": "blotnoy", "limit": 7, "enabled": True},
        ]
        session.add(cfg)
        await session.commit()

    await worker.run_cycle()
    assert len(start_calls) == 2
    assert start_calls[1]["bossId"] == 59
    assert start_calls[1]["mode"] == "blotnoy"



@pytest.mark.asyncio
async def test_boss_availability_all_categories_and_no_false_lock_when_defeated():
    """
    1) Лютый с победами (dailyWins=3) никогда не помечается Закрыт даже при пустом prisons_data.
    2) Надзиратели (Циклоп, Раиса) и Рецидивисты (Отбой) имеют единую live-проверку доступности
       и структурированный объект availability.
    """
    from client.api.boss import BossAPI, _load_bosses_catalog

    catalog = [dict(b) for b in _load_bosses_catalog() if b["id"] in (4, 10, 11, 33)]
    # Кейс 1: prisons_data пуст, но у Лютого есть 3 дневные победы (и 0 в wins -> totalWins >= dailyWins)
    boot = {
        "playerStats": {
            "wins": {"4": 0},
            "dailyWins": {"4": 3},
            "keys": {"9": 3, "10": 0, "32": 0},
            "dailyBossBattleLimit": 7,
        }
    }
    res1 = BossAPI.evaluate_bosses_availability([dict(b) for b in catalog], bootstrap=boot, prisons_data=[])
    by_id1 = {b["id"]: b for b in res1}
    assert by_id1[4]["isLocked"] is False
    assert by_id1[4]["totalWins"] == 3
    assert by_id1[4]["dailyWins"] == 3
    assert by_id1[4]["availability"]["is_unlocked"] is True

    # Кейс 2: prisons_data с 0 ночных бунтов -> Циклоп (10) и Раиса (11) НЕ блокируются локальным requiredPrisonId
    prisons_0 = [
        {"id": 2, "name": "Красная Пресня", "dayRuns": 2, "nightRuns": 0},
        {"id": 3, "name": "Софийка", "dayRuns": 0, "nightRuns": 2},
    ]
    res2 = BossAPI.evaluate_bosses_availability([dict(b) for b in catalog], bootstrap=boot, prisons_data=prisons_0)
    by_id2 = {b["id"]: b for b in res2}
    assert by_id2[10]["isLocked"] is False
    assert by_id2[10]["canAttack"] is True
    assert by_id2[11]["isLocked"] is False
    # Серверная блокировка через access.available=False по-прежнему уважается
    locked_cyclop = dict(next(b for b in catalog if b["id"] == 10))
    locked_cyclop["access"] = {"available": False, "unavailableReason": "boss_not_open"}
    res_srv_lock = BossAPI.evaluate_bosses_availability([locked_cyclop], bootstrap=boot, prisons_data=prisons_0)
    assert res_srv_lock[0]["isLocked"] is True
    # Отбой (Рецидивисты) имеет структурированное требование ключей
    assert any(r["type"] == "keys" for r in by_id2[33]["availability"]["requirements"])

    # Кейс 3: 2 ночных бунта в Красной Пресне -> Циклоп (10) открывается динамически
    prisons_ok = [
        {"id": 2, "name": "Красная Пресня", "dayRuns": 2, "nightRuns": 2},
        {"id": 3, "name": "Софийка", "dayRuns": 2, "nightRuns": 2},
    ]
    res3 = BossAPI.evaluate_bosses_availability([dict(b) for b in catalog], bootstrap=boot, prisons_data=prisons_ok)
    by_id3 = {b["id"]: b for b in res3}
    assert by_id3[10]["isLocked"] is False
    assert by_id3[10]["canAttack"] is True
    assert by_id3[11]["isLocked"] is False



@pytest.mark.asyncio
async def test_adaptive_battle_poll_interval_and_watcher_tick():
    """
    Проверка адаптивного интервала активного боя (fast/normal/heavy/degraded)
    и легковесного watch_active_battle_tick без тяжелых запросов и с обновлением StateHub.
    """
    from unittest.mock import AsyncMock
    from workers.boss_worker import compute_adaptive_battle_poll_interval
    from core.state_hub import state_hub

    assert compute_adaptive_battle_poll_interval(1000, 1000, False) == 2.0
    assert compute_adaptive_battle_poll_interval(150_000, 1_000_000, False) == 2.0
    assert compute_adaptive_battle_poll_interval(500_000, 1_000_000, False) == 4.0
    assert compute_adaptive_battle_poll_interval(5_000_000, 10_000_000, False) == 8.0
    assert compute_adaptive_battle_poll_interval(1000, 1000, True) == 5.0

    state_hub.clear(1)
    state_hub.update_slice(1, "boss", {"state": "active", "session": {"bossId": 1, "currentHp": 1000, "maxHp": 1000}})

    boss_api = AsyncMock()
    boss_api.get_bootstrap.return_value = {
        "state": "active",
        "session": {"bossId": 1, "currentHp": 450, "maxHp": 1000, "personalDamage": 550},
    }
    import time as _time
    bw = BossWorker(account_id=1, boss_api=boss_api, state_hub=state_hub, enable_jitter=False)
    bw.melee_ready_at = {"punchChest": _time.time() + 1000.0}
    tick = await bw.watch_active_battle_tick()
    assert tick["active"] is True
    assert tick["current_hp"] == 450
    assert tick["needs_action"] is False
    boss_api.get_all_bosses.assert_not_called()
    assert state_hub.get_slice(1, "boss").data["session"]["currentHp"] == 450

    boss_api.get_bootstrap.return_value = {"state": "reward", "session": {"bossId": 1, "currentHp": 0}}
    tick_done = await bw.watch_active_battle_tick()
    assert tick_done["needs_action"] is True


@pytest.mark.asyncio
async def test_player_init_ttl_cache_and_invalidation():
    from client.api.player import PlayerAPI

    calls = 0

    def handler(request: httpx.Request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"currencies": {"rubles": 100 * calls, "paper": 50}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://test.local") as client:
        api = PlayerAPI(http_client=client)
        d1 = await api.init_player(ttl_sec=6.0)
        d2 = await api.init_player(ttl_sec=6.0)
        assert calls == 1
        assert d1["currencies"]["rubles"] == 100
        assert d2["currencies"]["rubles"] == 100

        api.invalidate_init_cache()
        d3 = await api.init_player(ttl_sec=6.0)
        assert calls == 2
        assert d3["currencies"]["rubles"] == 200

        d4 = await api.init_player(force=True, ttl_sec=6.0)
        assert calls == 3
        assert d4["currencies"]["rubles"] == 300


@pytest.mark.asyncio
async def test_boss_auto_buy_keys_whitelist_and_reserve(boss_setup):
    from unittest.mock import AsyncMock
    from client.api.player import PlayerAPI

    engine, acc_id = boss_setup

    # Белый список запрещает покупку для боссов > Лютого / > Беса / Кат. 3
    api_guard = BossAPI(http_client=AsyncMock())
    for forbidden_id in (1, 5, 6, 9, 13, 58):
        with pytest.raises(ValueError):
            await api_guard.buy_key(forbidden_id)

    buy_calls = []
    summon_calls = []
    rubles_balance = {"val": 26}

    def handler(request: httpx.Request):
        import json as _json
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"currencies": {"rubles": rubles_balance["val"], "paper": 30}})
        if request.url.path == "/api/boss/buy-keys":
            body = _json.loads(request.content)
            buy_calls.append(body["bossId"])
            rubles_balance["val"] -= 6
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/api/boss/start-attack":
            summon_calls.append(_json.loads(request.content))
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={
                "state": "active" if summon_calls else "idle",
                "session": {"sessionId": "s3", "bossId": 3, "currentHp": 100, "maxHp": 100} if summon_calls else None,
                "playerStats": {"keys": {"2": 1 + len(buy_calls)}, "wins": {}, "dailyWins": {}},
            })
        if request.url.path.startswith("/api/boss/list"):
            return httpx.Response(200, json={"bosses": []})
        if request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": []})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://test.local") as client:
        auth_provider = AuthProvider(account_id=acc_id, http_client=client, db_engine=engine)
        http_client = GameHttpClient(auth_provider=auth_provider, custom_client=client)
        p_api = PlayerAPI(http_client=http_client)
        b_api = BossAPI(http_client=http_client)
        bw = BossWorker(account_id=acc_id, boss_api=b_api, player_api=p_api, db_engine=engine, enable_jitter=False)

        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
            cfg.auto_boss_enabled = True
            cfg.auto_boss_summon = True
            cfg.boss_auto_buy_keys = True
            cfg.boss_auto_buy_keys_ids = "[3]"
            cfg.boss_auto_buy_min_rubles = 15  # 26 - 2*6 = 14 < 15 -> не должен покупать!
            cfg.boss_targets = [{"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True}]
            await session.commit()

        boot = {"state": "idle", "playerStats": {"keys": {"2": 1}, "wins": {}, "dailyWins": {}}}
        ok1, _, _ = await bw._try_summon_next_boss(boot, cfg, None, None, [], {"summoned_bosses": []})
        assert ok1 is False
        assert buy_calls == []

        # Понижаем резерв до 14 -> 26 - 12 = 14 >= 14 -> покупает 2 ключа для Махно (id=3) и призывает Махно (id=3)
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
            cfg.boss_auto_buy_min_rubles = 14
            await session.commit()

        ok2, _, _ = await bw._try_summon_next_boss(boot, cfg, None, None, [], {"summoned_bosses": []})
        assert ok2 is True
        assert buy_calls == [3, 3]
        assert len(summon_calls) == 1
        assert summon_calls[0]["bossId"] == 3


@pytest.mark.asyncio
async def test_boss_auto_buy_keys_cat2_paper_and_daily_limit(boss_setup):
    from client.api.player import PlayerAPI

    engine, acc_id = boss_setup
    buy_calls = []
    summon_calls = []

    def handler(request: httpx.Request):
        import json as _json
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"currencies": {"rubles": 0, "paper": 11}})
        if request.url.path == "/api/boss/buy-keys":
            buy_calls.append(_json.loads(request.content)["bossId"])
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/api/boss/start-attack":
            summon_calls.append(_json.loads(request.content))
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={
                "state": "active" if summon_calls else "idle",
                "session": {"sessionId": "s11", "bossId": 11, "currentHp": 100, "maxHp": 100} if summon_calls else None,
                "playerStats": {"keys": {"10": len(buy_calls)}, "wins": {}, "dailyWins": {}},
            })
        if request.url.path.startswith("/api/boss/list"):
            return httpx.Response(200, json={"bosses": []})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://test.local") as client:
        auth_provider = AuthProvider(account_id=acc_id, http_client=client, db_engine=engine)
        http_client = GameHttpClient(auth_provider=auth_provider, custom_client=client)
        bw = BossWorker(
            account_id=acc_id,
            boss_api=BossAPI(http_client=http_client),
            player_api=PlayerAPI(http_client=http_client),
            db_engine=engine,
            enable_jitter=False,
        )
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
            cfg.auto_boss_enabled = True
            cfg.auto_boss_summon = True
            cfg.boss_auto_buy_keys = True
            cfg.boss_auto_buy_keys_ids = "[11]"
            cfg.boss_auto_buy_min_paper = 5
            cfg.boss_targets = [{"bossId": 11, "mode": "pacansky", "limit": 7, "enabled": True}]
            await session.commit()

        # При 7/7 победах ключи не покупаются
        boot_limit = {"state": "idle", "playerStats": {"keys": {"10": 0}, "wins": {"11": 7}, "dailyWins": {"11": 7}}}
        ok_lim, _, _ = await bw._try_summon_next_boss(boot_limit, cfg, None, None, [], {"summoned_bosses": []})
        assert ok_lim is False
        assert buy_calls == []

        # При 0/7 победах покупает 1 ключ для Раисы (id=11, 6 бумаги, остаток 5 >= 5) и призывает Раису (id=11)
        boot_ok = {"state": "idle", "playerStats": {"keys": {"10": 0}, "wins": {}, "dailyWins": {}}}
        ok_go, _, _ = await bw._try_summon_next_boss(boot_ok, cfg, None, None, [], {"summoned_bosses": []})
        assert ok_go is True
        assert buy_calls == [11]
        assert summon_calls[0]["bossId"] == 11


@pytest.mark.asyncio
async def test_shayba_mode_split_and_all_58_bosses_invariant():
    from core.catalog_cache import clear_catalog_cache
    from client.api.boss import _load_bosses_catalog
    from web.routes import _enrich_boss_mode_rewards

    clear_catalog_cache()
    catalog = _load_bosses_catalog()
    assert len(catalog) == 61

    shayba = next(dict(b) for b in catalog if b["id"] == 5)
    assert "odin" in shayba["modes"]
    assert "odin" in shayba.get("battleModes", [])

    # Симулируем владение только вещью 61 (из Пацанского режима Шайбы)
    _enrich_boss_mode_rewards(shayba, owned_cameras_set=set(), owned_clothing_set={61}, owned_tattoos_set=set())

    pac_cloth = next(i for i in shayba["modes"]["pacansky"]["items"] if i["kind"] == "clothing_set")
    blo_cloth = next(i for i in shayba["modes"]["blotnoy"]["items"] if i["kind"] == "clothing_set")
    odi_cloth = next(i for i in shayba["modes"]["odin"]["items"] if i["kind"] == "clothing_set")
    odi_solo = next(i for i in shayba["modes"]["odin"]["items"] if i["kind"] == "tattoo_pool")

    assert pac_cloth["modeTotalCount"] == 1 and pac_cloth["modeOwnedCount"] == 1
    assert blo_cloth["modeTotalCount"] == 1 and blo_cloth["modeOwnedCount"] == 0
    assert odi_cloth["modeTotalCount"] == 1 and odi_cloth["modeOwnedCount"] == 0
    assert pac_cloth["setOwnedCount"] == 1 and pac_cloth["setTotalCount"] == 3
    assert odi_solo["modeTotalCount"] == 1 and odi_solo["modeOwnedCount"] == 0
    assert any(i["kind"] == "camera" for i in shayba["modes"]["blotnoy"]["items"])

    # Инвариант по всем 58 боссам: для каждого режима с odin есть modesAccess["odin"] и modeRewards["odin"]
    eval_list = BossAPI.evaluate_bosses_availability([dict(b) for b in catalog], bootstrap={"playerStats": {}})
    for b in eval_list:
        _enrich_boss_mode_rewards(b, set(), set(), set())
        if "odin" in (b.get("battleModes") or []):
            assert "odin" in b["modesAccess"]
            assert b["modesAccess"]["odin"]["isSolo"] is True
            assert "odin" in b["modeRewards"]
        # Проверка, что одинаковые наборы шмота не дублируются между режимами
        seen_cloth_tuples = []
        for mk, mv in (b.get("modes") or {}).items():
            for it in mv.get("items", []):
                if it.get("kind") == "clothing_set" and it.get("modeItemIds"):
                    tup = tuple(sorted(it["modeItemIds"]))
                    assert tup not in seen_cloth_tuples, f"Duplicate clothing set in boss {b['id']} mode {mk}"
                    seen_cloth_tuples.append(tup)


@pytest.mark.asyncio
async def test_boss_worker_odin_skips_friend_damage(boss_setup):
    engine, acc_id = boss_setup
    friend_dmg_calls = 0

    def handler(request: httpx.Request):
        nonlocal friend_dmg_calls
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={
                "state": "active",
                "session": {"sessionId": "s_odin", "bossId": 5, "mode": "odin", "currentHp": 1000, "maxHp": 500000},
                "playerStats": {},
            })
        if request.url.path == "/api/boss/friend-damage":
            friend_dmg_calls += 1
            return httpx.Response(200, json={"items": []})
        if request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": []})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://test.local") as client:
        auth_provider = AuthProvider(account_id=acc_id, http_client=client, db_engine=engine)
        http_client = GameHttpClient(auth_provider=auth_provider, custom_client=client)
        bw = BossWorker(account_id=acc_id, boss_api=BossAPI(http_client=http_client), db_engine=engine, enable_jitter=False)
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
            cfg.is_paused = False
            cfg.auto_boss_enabled = False
            await session.commit()

        await bw.run_cycle()
        assert friend_dmg_calls == 0


@pytest.mark.asyncio
async def test_boss_worker_inventory_diff_captures_missing_claim_items(boss_setup):
    from unittest.mock import AsyncMock
    from client.api.player import PlayerAPI

    engine, acc_id = boss_setup
    inv_calls = 0

    def handler(request: httpx.Request):
        if request.url.path == "/api/boss/bootstrap":
            return httpx.Response(200, json={
                "state": "reward",
                "hasReward": True,
                "claimId": "c_diff_1",
                "session": {"sessionId": "s_diff_1", "bossId": 8, "mode": "pacansky", "currentHp": 0},
            })
        if request.url.path == "/api/boss/claim":
            # Сервер вернул только валюты и заныканный шмот, без clothingId
            return httpx.Response(200, json={
                "success": True,
                "rewards": {"authority": 500, "stashGear": [{"id": 5, "name": "Шуруп"}]},
            })
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"currencies": {"authority": 1000}})
        if request.url.path == "/api/boss/weapons":
            return httpx.Response(200, json={"equippedSlots": []})
        return httpx.Response(200, json={})

    mock_player = AsyncMock(spec=PlayerAPI)
    mock_player.init_player.return_value = {"currencies": {"authority": 1000}}

    async def fake_inv():
        nonlocal inv_calls
        inv_calls += 1
        if inv_calls == 1:
            return {"ownedClothing": [66], "ownedTattoos": [], "ownedCameras": []}
        return {"ownedClothing": [66, 68], "ownedTattoos": [], "ownedCameras": [15]}

    mock_player.get_wardrobe_inventory.side_effect = fake_inv
    notifier = AsyncMock()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://test.local") as client:
        auth_provider = AuthProvider(account_id=acc_id, http_client=client, db_engine=engine)
        http_client = GameHttpClient(auth_provider=auth_provider, custom_client=client)
        bw = BossWorker(
            account_id=acc_id,
            boss_api=BossAPI(http_client=http_client),
            player_api=mock_player,
            notifier=notifier,
            db_engine=engine,
            enable_jitter=False,
        )
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one()
            cfg.is_paused = False
            cfg.auto_boss_enabled = False
            await session.commit()

        res = await bw.run_cycle()
        assert res["rewards_claimed"] == 1
        v_drops = res["victories"][0]["drops"]
        assert any(d.get("kind") == "clothing" and d.get("itemId") == 68 for d in v_drops)
        assert any(d.get("kind") == "room" and d.get("itemId") == 15 for d in v_drops)
        notifier.notify.assert_awaited_once()
        tg_text = notifier.notify.call_args.args[0]
        assert "Шмот комплекта:" in tg_text
        assert "Хата:" in tg_text


@pytest.mark.asyncio
async def test_boss_melee_storm_protection_400_429_and_battle_ended(tmp_path):
    """Защита BossWorker от шторма boss_melee_hit при 400 (КД), 429 и завершенном бое."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import httpx
    from core.database import get_engine, init_db
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_melee_guard.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    bootstrap_active = {
        "state": "active",
        "session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky", "currentHp": 5000, "maxHp": 10000, "sessionId": "s_melee_1"},
    }
    weapons_payload = {
        "equippedSlots": [{"type": "punchChest"}, {"type": "kickBalls"}, {"type": "pokeEyes"}, {"type": "kneeEar"}],
    }

    rescheduled_waits = []

    def _on_resched(w):
        rescheduled_waits.append(float(w))

    # Case 1: 400 cooldown on punchChest -> next tick does NOT re-send punchChest, reschedule >= 5s
    hit_calls = []

    async def _hit_400_cd(weapon, count=1):
        hit_calls.append(weapon)
        if weapon == "punchChest":
            req = httpx.Request("POST", "https://test.local/api/boss/use-weapon")
            resp = httpx.Response(400, json={"message": "Оружие на перезарядке"}, request=req)
            raise httpx.HTTPStatusError("400", request=req, response=resp)
        return {"currentHp": 4500}

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap_active),
        get_weapons=AsyncMock(return_value=weapons_payload),
        hit_boss=AsyncMock(side_effect=_hit_400_cd),
    )
    bw = BossWorker(
        account_id=1,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
        on_melee_reschedule=_on_resched,
    )
    await bw.trigger_auto_melee()
    assert hit_calls == ["punchChest", "kickBalls", "pokeEyes", "kneeEar"]
    assert all(w >= 5.0 for w in rescheduled_waits)

    # Next tick within backoff: punchChest must NOT be called again
    hit_calls.clear()
    await bw.trigger_auto_melee()
    assert "punchChest" not in hit_calls

    # Case 2: 429 Too Many Requests -> immediate break, remaining 3 not sent, next tick skipped
    hit_calls_429 = []

    async def _hit_429(weapon, count=1):
        hit_calls_429.append(weapon)
        req = httpx.Request("POST", "https://test.local/api/boss/use-weapon")
        resp = httpx.Response(429, headers={"Retry-After": "60"}, json={"message": "Too Many Requests"}, request=req)
        raise httpx.HTTPStatusError("429", request=req, response=resp)

    rescheduled_429 = []
    bw2 = BossWorker(
        account_id=1,
        boss_api=SimpleNamespace(
            get_bootstrap=AsyncMock(return_value=bootstrap_active),
            get_weapons=AsyncMock(return_value=weapons_payload),
            hit_boss=AsyncMock(side_effect=_hit_429),
        ),
        db_engine=engine,
        enable_jitter=False,
        on_melee_reschedule=lambda w: rescheduled_429.append(w),
    )
    await bw2.trigger_auto_melee()
    assert hit_calls_429 == ["punchChest"]
    assert len(rescheduled_429) == 1 and rescheduled_429[0] == pytest.approx(60.0, abs=0.5)
    hit_calls_429.clear()
    await bw2.trigger_auto_melee()
    assert hit_calls_429 == []

    # Case 3: 400 battle ended -> immediate break without remaining 3 weapons
    hit_calls_end = []

    async def _hit_ended(weapon, count=1):
        hit_calls_end.append(weapon)
        req = httpx.Request("POST", "https://test.local/api/boss/use-weapon")
        resp = httpx.Response(400, json={"message": "Бой уже завершен"}, request=req)
        raise httpx.HTTPStatusError("400", request=req, response=resp)

    bw3 = BossWorker(
        account_id=1,
        boss_api=SimpleNamespace(
            get_bootstrap=AsyncMock(return_value=bootstrap_active),
            get_weapons=AsyncMock(return_value=weapons_payload),
            hit_boss=AsyncMock(side_effect=_hit_ended),
        ),
        db_engine=engine,
        enable_jitter=False,
    )
    await bw3.trigger_auto_melee()
    assert hit_calls_end == ["punchChest"]
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_melee_event_driven_reset_and_zero_polling(tmp_path):
    """
    Проверяет событийную модель рукопашки:
    1) Старый lastTime из прошлого боя (< startedAt нового боя) -> все 4 удара готовы немедленно.
    2) Смена sessionId мгновенно сбрасывает КД и reject-таймеры прошлого боя.
    3) Повторные тики run_cycle() в том же бою при КД не вызывают get_weapons() и hit_boss().
    4) По истечении КД одного удара бьется только он после 1 разового get_weapons().
    """
    from datetime import datetime, timezone, timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import get_engine, init_db, get_or_create_config
    from workers.boss_worker import BossWorker

    db_path = tmp_path / "boss_melee_event.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    async with engine.begin():
        cfg = await get_or_create_config(1, engine)
        from core.database import get_session
        async with get_session(engine) as sess:
            c_row = await sess.get(type(cfg), cfg.id)
            c_row.is_paused = False
            c_row.boss_auto_melee = True
            c_row.auto_boss_enabled = True
            await sess.commit()

    now_utc = datetime.now(timezone.utc)
    old_fight_hit_iso = (now_utc - timedelta(hours=5, minutes=30)).isoformat()
    new_fight_start_iso = (now_utc - timedelta(hours=1, minutes=9)).isoformat()
    new_fight_end_iso = (now_utc + timedelta(hours=6, minutes=51)).isoformat()

    # 1. Кейс «Хирург»: lastTime из прошлого боя (5.5ч назад), но текущий бой sessionId=202 стартовал 1.15ч назад
    bootstrap_202 = {
        "state": "active",
        "session": {
            "sessionId": 202,
            "bossId": 12,
            "title": "Хирург",
            "mode": "pacansky",
            "currentHp": 50000,
            "maxHp": 100000,
            "startedAt": new_fight_start_iso,
            "endTime": new_fight_end_iso,
        },
    }
    weapons_old_ts = {
        "equippedSlots": [{"type": "punchChest"}, {"type": "kickBalls"}, {"type": "pokeEyes"}, {"type": "kneeEar"}],
        "lastPunchChestTime": old_fight_hit_iso,
        "lastKickBallsTime": old_fight_hit_iso,
        "lastPokeEyesTime": old_fight_hit_iso,
        "lastKneeEarTime": old_fight_hit_iso,
        "punchChestCooldownSec": 3600,
        "kickBallsCooldownSec": 3600,
        "pokeEyesCooldownSec": 3600,
        "kneeEarCooldownSec": 3600,
    }

    hits_log = []
    weapons_calls = 0

    async def _get_weapons():
        nonlocal weapons_calls
        weapons_calls += 1
        return dict(weapons_old_ts)

    async def _hit_boss(weapon, count=1):
        hits_log.append(weapon)
        return {"currentHp": 49000}

    resched_calls = []
    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value=bootstrap_202),
        get_weapons=AsyncMock(side_effect=_get_weapons),
        hit_boss=AsyncMock(side_effect=_hit_boss),
        get_friend_damage=AsyncMock(return_value={"friends": []}),
    )
    bw = BossWorker(
        account_id=1,
        boss_api=boss_api,
        db_engine=engine,
        enable_jitter=False,
        on_melee_reschedule=lambda s: resched_calls.append(float(s)),
    )

    res1 = await bw.run_cycle()
    assert [h["weapon"] for h in res1["hits_performed"]] == ["punchChest", "kickBalls", "pokeEyes", "kneeEar"]
    assert hits_log == ["punchChest", "kickBalls", "pokeEyes", "kneeEar"]
    assert weapons_calls == 1
    assert resched_calls and resched_calls[-1] > 3590.0

    # 3. Повторные 3 тика run_cycle() в том же бою 202: 0 запросов get_weapons и 0 ударов hit_boss
    hits_log.clear()
    weapons_calls = 0
    for _ in range(3):
        res_idle = await bw.run_cycle()
        assert res_idle["hits_performed"] == []
    assert weapons_calls == 0
    assert hits_log == []

    # 4. Пробуждение по истечении КД только для punchChest
    bw._melee_next_ready_at["punchChest"] = datetime.now(timezone.utc) - timedelta(seconds=2)
    bw.melee_ready_at["punchChest"] = 0.0
    now_after_cd = datetime.now(timezone.utc)
    weapons_old_ts["lastPunchChestTime"] = (now_after_cd - timedelta(seconds=3605)).isoformat()
    weapons_old_ts["lastKickBallsTime"] = (now_after_cd - timedelta(minutes=5)).isoformat()
    weapons_old_ts["lastPokeEyesTime"] = (now_after_cd - timedelta(minutes=5)).isoformat()
    weapons_old_ts["lastKneeEarTime"] = (now_after_cd - timedelta(minutes=5)).isoformat()

    res_wake = await bw.run_cycle()
    assert weapons_calls == 1
    assert [h["weapon"] for h in res_wake["hits_performed"]] == ["punchChest"]

    # 2. Смена sessionId (202 -> 203) при наличии reject_until мгновенно сбрасывает КД и бьет все 4 удара
    bw._melee_reject_until["kickBalls"] = 9999999999.0
    hits_log.clear()
    weapons_calls = 0
    bootstrap_203 = {
        "state": "active",
        "session": {
            "sessionId": 203,
            "bossId": 12,
            "title": "Хирург",
            "mode": "pacansky",
            "currentHp": 50000,
            "maxHp": 100000,
            "startedAt": (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(),
            "endTime": (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat(),
        },
    }
    # На сервере в weapons все еще лежат недавние удары из боя 202 (5 мин назад)!
    weapons_old_ts["lastPunchChestTime"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    boss_api.get_bootstrap = AsyncMock(return_value=bootstrap_203)

    res_new_fight = await bw.run_cycle()
    assert weapons_calls == 1
    assert [h["weapon"] for h in res_new_fight["hits_performed"]] == ["punchChest", "kickBalls", "pokeEyes", "kneeEar"]
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_scheduler_reschedule_boss_melee_dedup_and_cancel():
    """Проверяет SchedulerController.reschedule_boss_melee_in: дедупликация, порог >=5s и отмена при 0."""
    import asyncio
    from types import SimpleNamespace
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from core.scheduler import SchedulerController

    ctrl = SchedulerController(
        scheduler=AsyncIOScheduler(),
        routine_worker=SimpleNamespace(account_id=1),
        boss_worker=SimpleNamespace(account_id=1),
    )

    ctrl.reschedule_boss_melee_in(120.0)
    first_task = ctrl._melee_timer_task
    assert first_task is not None and not first_task.done()

    # Повторный вызов с почти тем же временем не сбрасывает и не пересоздает задачу
    ctrl.reschedule_boss_melee_in(119.0)
    assert ctrl._melee_timer_task is first_task

    # Вызов с 0 отменяет задачу
    ctrl.reschedule_boss_melee_in(0.0)
    assert ctrl._melee_timer_task is None
    assert ctrl._melee_timer_target_mono is None
    await asyncio.sleep(0)
    assert first_task.cancelled() or first_task.done()


@pytest.mark.asyncio
async def test_boss_claim_updates_state_hub_and_sse_before_telegram():
    """Проверяет, что при завершении боя с боссом StateHub и SSE обновляются ДО отправки в Telegram и без лишних HTTP-запросов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from core.state_hub import LiveStateHub
    from workers.boss_worker import BossWorker

    engine = await create_test_pg_engine()
    hub = LiveStateHub()
    q_acc1 = hub.subscribe(1)
    hub.update_slice(1, "boss", {
        "success": True,
        "session": {"bossId": 10, "currentHp": 50, "maxHp": 1000, "title": "Кирпич"},
        "hasReward": True,
    })
    while not q_acc1.empty():
        q_acc1.get_nowait()

    timeline = []
    orig_update_slice = hub.update_slice

    def tracked_update_slice(acc_id, slice_name, data, source_tag=None):
        res = orig_update_slice(acc_id, slice_name, data, source_tag=source_tag)
        if slice_name == "boss":
            timeline.append(("sse_boss_update", acc_id, data.get("session"), data.get("hasReward")))
        return res

    hub.update_slice = tracked_update_slice

    async def fake_dispatch(*args, **kwargs):
        timeline.append(("telegram_dispatch", args[0]))
        return {"saved": SimpleNamespace(id=1), "tg_sent": True}

    boss_api = SimpleNamespace(
        get_bootstrap=AsyncMock(return_value={
            "state": "reward",
            "hasReward": True,
            "battle": {"bossId": 10, "sessionId": "s10", "currentHp": 0, "maxHp": 1000, "mode": "pacansky"},
            "bosses": [{"id": 10, "name": "Кирпич", "hp": 1000}],
        }),
        claim_reward=AsyncMock(return_value={
            "success": True,
            "won": True,
            "rewards": [{"currency": "cigarettes", "amount": 100}],
            "drops": [],
        }),
        get_weapons=AsyncMock(return_value={}),
    )
    player_api = SimpleNamespace(
        init_player=AsyncMock(return_value={"profile": {"cigarettes": 100}}),
        invalidate_init_cache=lambda: None,
    )
    notifier = SimpleNamespace(notify=AsyncMock(return_value=True))
    bw = BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
        notifier=notifier,
        state_hub=hub,
        enable_jitter=False,
    )
    bw._load_live_battle_snapshot = AsyncMock(return_value=None)
    bw._clear_live_battle_snapshot = AsyncMock(return_value=None)
    bw._clear_active_boss_context = AsyncMock(return_value=None)

    with patch("bot.notifier.dispatch_notification", side_effect=fake_dispatch):
        claimed_cnt, _ = await bw._claim_pending_rewards(
            bootstrap=await boss_api.get_bootstrap(),
            results={"rewards_claimed": 0, "errors": []},
            active_preset=None,
            preset_steps=[],
            claimed_keys_in_cycle=set(),
        )

    assert claimed_cnt == 1
    assert timeline[0][0] == "sse_boss_update"
    assert timeline[0][2] is None  # session обнулена
    assert timeline[0][3] is False  # hasReward сброшен
    assert ("telegram_dispatch", 1) in timeline
    assert timeline.index(timeline[0]) < timeline.index(("telegram_dispatch", 1))
    assert boss_api.claim_reward.await_count == 1

    events = []
    while not q_acc1.empty():
        events.append(q_acc1.get_nowait())
    assert any(e.get("type") == "slice_update" and e.get("slice") == "boss" and e.get("data", {}).get("session") is None for e in events)
    assert any(e.get("type") == "domain_sync" and "boss" in (e.get("domains") or []) for e in events)

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_boss_queue_persistent_cursor_rotation_and_account_isolation():
    """
    Проверяет строгий персистентный курсор автоочереди боссов (A -> B -> C -> A),
    пропуск босса при исчерпании лимита и полную изоляцию курсора между account_id=1 и account_id=3.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from sqlalchemy import select
    from core.database import get_or_create_config
    from core.models import Account, BotConfig
    from workers.boss_worker import BossWorker

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="tg:1", nickname="Acc1", status="active", is_active=True),
                Account(id=3, phone="tg:3", nickname="Acc3", status="active", is_active=True),
            ])
            await session.flush()
            queue_targets = [
                {"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Сизый"},
                {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Махно"},
                {"bossId": 4, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Лютый"},
            ]
            session.add_all([
                BotConfig(account_id=1, auto_boss_enabled=True, auto_boss_summon=True, boss_targets=queue_targets, boss_queue_cursor=0),
                BotConfig(account_id=3, auto_boss_enabled=True, auto_boss_summon=True, boss_targets=queue_targets, boss_queue_cursor=0),
            ])
            await session.commit()

        def _mk_boss(bid, name, wins=0):
            return {
                "id": bid,
                "name": name,
                "dailyWins": wins,
                "dailyLimit": 7,
                "requiredKeyBossId": None,
                "requiredKeysCount": 0,
                "ownedKeysCount": 0,
                "missingKeysCount": 0,
                "isLocked": False,
                "canAttack": wins < 7,
                "modesAccess": {"pacansky": {"available": True, "canAttack": wins < 7, "requiredKeysCount": 0}},
            }

        boss_api_1 = MagicMock()
        boss_api_1.get_all_bosses = AsyncMock(return_value=[_mk_boss(2, "Сизый"), _mk_boss(3, "Махно"), _mk_boss(4, "Лютый")])
        boss_api_1.start_battle = AsyncMock(return_value={"success": True, "sessionId": "s1"})
        bw1 = BossWorker(account_id=1, boss_api=boss_api_1, db_engine=engine, enable_jitter=False)
        bw1._fetch_bootstrap_ready = AsyncMock(return_value={"playerStats": {"keys": {}, "dailyWins": {"2": 0, "3": 0, "4": 0}}})

        boot_ok = {"playerStats": {"keys": {}, "dailyWins": {"2": 0, "3": 0, "4": 0}}}
        cfg1 = await get_or_create_config(1, engine)
        # Строго поэтапный порядок: пока #1 (id=2 Сизый) доступен -> выбирается строго #1
        summoned_order = []
        for _ in range(4):
            ok, _, _ = await bw1._try_summon_next_boss(boot_ok, cfg1, {"prisons": []}, None, [], {"summoned_bosses": []})
            assert ok is True
            summoned_order.append(boss_api_1.start_battle.await_args.kwargs["boss_id"])
            cfg1 = await get_or_create_config(1, engine)
        assert summoned_order == [2, 2, 2, 2]

        # Проверяем изоляцию account_id=3 (независимо берет #1 = Сизый)
        boss_api_3 = MagicMock()
        boss_api_3.get_all_bosses = AsyncMock(return_value=[_mk_boss(2, "Сизый"), _mk_boss(3, "Махно"), _mk_boss(4, "Лютый")])
        boss_api_3.start_battle = AsyncMock(return_value={"success": True, "sessionId": "s3"})
        bw3 = BossWorker(account_id=3, boss_api=boss_api_3, db_engine=engine, enable_jitter=False)
        bw3._fetch_bootstrap_ready = AsyncMock(return_value=boot_ok)
        cfg3 = await get_or_create_config(3, engine)
        assert int(cfg3.boss_queue_cursor) == 0
        ok3, _, _ = await bw3._try_summon_next_boss(boot_ok, cfg3, {"prisons": []}, None, [], {"summoned_bosses": []})
        assert ok3 is True
        assert boss_api_3.start_battle.await_args.kwargs["boss_id"] == 2

        # Когда #1 (id=2) достиг лимита -> строго переходит к #2 (id=3 Махно), а не к #3
        boss_api_1.get_all_bosses = AsyncMock(return_value=[_mk_boss(2, "Сизый", wins=7), _mk_boss(3, "Махно"), _mk_boss(4, "Лютый")])
        boot_lim1 = {"playerStats": {"keys": {}, "dailyWins": {"2": 7, "3": 0, "4": 0}}}
        ok_step2, _, _ = await bw1._try_summon_next_boss(boot_lim1, await get_or_create_config(1, engine), {"prisons": []}, None, [], {"summoned_bosses": []})
        assert ok_step2 is True
        assert boss_api_1.start_battle.await_args.kwargs["boss_id"] == 3

        # Когда #1 и #2 достигли лимита -> строго переходит к #3 (id=4 Лютый)
        boss_api_1.get_all_bosses = AsyncMock(return_value=[_mk_boss(2, "Сизый", wins=7), _mk_boss(3, "Махно", wins=7), _mk_boss(4, "Лютый")])
        boot_lim2 = {"playerStats": {"keys": {}, "dailyWins": {"2": 7, "3": 7, "4": 0}}}
        ok_step3, _, _ = await bw1._try_summon_next_boss(boot_lim2, await get_or_create_config(1, engine), {"prisons": []}, None, [], {"summoned_bosses": []})
        assert ok_step3 is True
        assert boss_api_1.start_battle.await_args.kwargs["boss_id"] == 4
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_secret_kirpich_cat4_has_nonzero_hp_and_drops():
    """Проверяет, что засекреченный Кирпич (id=59, categoryId=4) имеет ненулевые HP и дроп даже при активной сессии."""
    from unittest.mock import AsyncMock, MagicMock
    from client.api.boss import BossAPI

    http = MagicMock()
    api = BossAPI(http)

    async def fake_list(category_id=1):
        if category_id == 4:
            return {"success": False, "message": "Session in progress"}
        return {"bosses": []}

    api.get_boss_list = AsyncMock(side_effect=fake_list)
    bosses = await api.get_all_bosses()
    sec = [b for b in bosses if b.get("id") == 59]
    assert len(sec) == 1
    b59 = sec[0]
    assert b59["categoryId"] == 4
    assert b59["baseHp"] > 0
    assert b59["modes"]["pacansky"]["hp"] > 0
    assert len(b59["modes"]["pacansky"]["items"]) > 0
    assert b59["modes"]["blotnoy"]["hp"] > 0
    assert len(b59["modes"]["blotnoy"]["items"]) > 0


@pytest.mark.asyncio
async def test_boss_bootstrap_single_flight_and_short_ttl():
    """Два одновременных вызова get_bootstrap(force=False) делают ровно 1 HTTP-запрос, force=True обновляет."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from client.api.boss import BossAPI

    calls = 0

    async def fake_get(url):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.03)
        return MagicMock(raise_for_status=lambda: None, json=lambda: {"state": "idle", "calls": calls})

    http = MagicMock()
    http.get = AsyncMock(side_effect=fake_get)
    api = BossAPI(http)

    r1, r2 = await asyncio.gather(api.get_bootstrap(force=False), api.get_bootstrap(force=False))
    assert calls == 1
    assert r1["calls"] == 1 and r2["calls"] == 1

    r3 = await api.get_bootstrap(force=True)
    assert calls == 2
    assert r3["calls"] == 2


@pytest.mark.asyncio
async def test_boss_preset_pending_reward_claims_and_retries_once():
    """При 400 PENDING_REWARD на шаге пресета воркер забирает награду и повторяет призыв босса 1 раз без зацикливания."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.database import init_db, get_session
    from core.models import BossPreset, BotConfig
    from workers.boss_worker import BossWorker

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    try:
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=1, auto_boss_enabled=False))
            session.add(
                BossPreset(
                    account_id=1,
                    name="Тч",
                    is_running=True,
                    daily_enabled=False,
                    items=[{"bossId": 1, "bossName": "Кирпич", "mode": "pacansky", "count": 1}],
                    current_step_index=0,
                )
            )
            await session.commit()

        start_calls = 0
        claim_calls = 0

        async def _start_battle(boss_id, mode="pacansky", **kwargs):
            nonlocal start_calls
            start_calls += 1
            if start_calls == 1:
                req = httpx.Request("POST", "https://game.test/api/boss/start-attack")
                resp = httpx.Response(
                    400,
                    json={"success": False, "code": "PENDING_REWARD", "message": "Reward not claimed"},
                    request=req,
                )
                raise httpx.HTTPStatusError("400 PENDING_REWARD", request=req, response=resp)
            return {"success": True, "session": {"bossId": boss_id, "mode": mode, "currentHp": 1000, "maxHp": 1000}}

        async def _get_bootstrap(force=False):
            if force and claim_calls == 0:
                return {
                    "state": "reward",
                    "unclaimedRewards": [{"claimId": "cid_pending_1", "bossId": 1}],
                    "playerStats": {"dailyWins": {}},
                }
            return {"state": "idle", "playerStats": {"dailyWins": {}}}

        async def _claim_reward(cid=None):
            nonlocal claim_calls
            claim_calls += 1
            return {"success": True, "victory": True, "rewards": []}

        boss_api = SimpleNamespace(
            get_bootstrap=AsyncMock(side_effect=_get_bootstrap),
            get_all_bosses=AsyncMock(return_value=[{"id": 1, "name": "Кирпич", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}}]),
            get_weapons=AsyncMock(return_value={}),
            claim_reward=AsyncMock(side_effect=_claim_reward),
            start_battle=AsyncMock(side_effect=_start_battle),
        )
        worker = BossWorker(
            account_id=1,
            boss_api=boss_api,
            player_api=SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {}})),
            db_engine=engine,
            enable_jitter=False,
        )
        res = await worker.run_cycle()
        assert claim_calls >= 1
        assert start_calls == 2
        assert len(res["summoned_bosses"]) == 1
        assert res["summoned_bosses"][0]["bossId"] == 1
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_brigade_boss_not_in_guild_cache_per_account_no_breaker_spam():
    """Ошибка отсутствия бригады для #65 кэшируется per-account, пропускает бригадные боссы без спама и не влияет на #66."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from client.api.boss import clear_account_not_in_guild, is_account_not_in_guild
    from core.database import init_db, get_session
    from core.models import ActionLog, BotConfig
    from workers.boss_worker import BossWorker
    from workers.boss.summon import _GUILD_REQUIRED_BOSS_MODES

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 65)
    await ensure_test_account(engine, 66)
    clear_account_not_in_guild(65)
    clear_account_not_in_guild(66)
    _GUILD_REQUIRED_BOSS_MODES.discard((99, "pacansky"))

    try:
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=65, auto_boss_enabled=True, boss_targets=[{"bossId": 99, "mode": "pacansky", "limit": 7}]))
            session.add(BotConfig(account_id=66, auto_boss_enabled=True, boss_targets=[{"bossId": 99, "mode": "pacansky", "limit": 7}]))
            await session.commit()

        start_65 = 0

        async def _start_65(boss_id, mode="pacansky", **kwargs):
            nonlocal start_65
            start_65 += 1
            req = httpx.Request("POST", "https://game.test/api/boss/start-attack")
            resp = httpx.Response(400, json={"success": False, "message": "Для атаки этого босса нужно состоять в бригаде"}, request=req)
            raise httpx.HTTPStatusError("400 not_in_guild", request=req, response=resp)

        api_65 = SimpleNamespace(
            get_bootstrap=AsyncMock(return_value={"state": "idle", "playerStats": {"dailyWins": {}}}),
            get_all_bosses=AsyncMock(return_value=[{"id": 99, "name": "Бригадный Босс", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}}]),
            get_weapons=AsyncMock(return_value={}),
            start_battle=AsyncMock(side_effect=_start_65),
        )
        w65 = BossWorker(account_id=65, boss_api=api_65, player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)

        await w65.run_cycle()
        assert start_65 == 1
        assert is_account_not_in_guild(65) is True
        assert is_account_not_in_guild(66) is False

        # Повторный тик #65 не делает HTTP-запрос старта боя и не пишет boss_buy_circuit_breaker
        await w65.run_cycle()
        assert start_65 == 1

        async with get_session(engine) as session:
            breakers = (
                await session.execute(
                    select(ActionLog).where(ActionLog.account_id == 65, ActionLog.action_type == "boss_buy_circuit_breaker")
                )
            ).scalars().all()
            assert breakers == []

        # Аккаунт #66 в бригаде не затронут кэшем #65 и спокойно запускает бой
        api_66 = SimpleNamespace(
            get_bootstrap=AsyncMock(return_value={"state": "idle", "playerStats": {"dailyWins": {}}}),
            get_all_bosses=AsyncMock(return_value=[{"id": 99, "name": "Бригадный Босс", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}}]),
            get_weapons=AsyncMock(return_value={}),
            start_battle=AsyncMock(return_value={"success": True, "session": {"bossId": 99, "mode": "pacansky", "currentHp": 1000, "maxHp": 1000}}),
        )
        w66 = BossWorker(account_id=66, boss_api=api_66, player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        res66 = await w66.run_cycle()
        assert len(res66["summoned_bosses"]) == 1
    finally:
        clear_account_not_in_guild(65)
        clear_account_not_in_guild(66)
        _GUILD_REQUIRED_BOSS_MODES.discard((99, "pacansky"))
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_manual_boss_start_inflight_lock_and_wardrobe_error_message(monkeypatch):
    """Проверка per-account блокировки дабл-клика ручного старта боя и реальной причины ошибки в wardrobe_equip_tattoo_set."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from core.database import init_db, get_session
    from core.models import ActionLog
    import web.routers.bosses as bosses_router
    import web.routers.wardrobe as wardrobe_router

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 88)

    bosses_router._MANUAL_BOSS_START_INFLIGHT.clear()
    bosses_router._MANUAL_BOSS_START_LAST_TS.clear()

    try:
        start_calls = 0

        async def _slow_start(boss_id, mode="pacansky", **kwargs):
            nonlocal start_calls
            start_calls += 1
            await asyncio.sleep(0.05)
            return {"success": True, "session": {"bossId": boss_id}}

        rt_boss = SimpleNamespace(
            boss_api=SimpleNamespace(start_battle=AsyncMock(side_effect=_slow_start)),
            player_api=SimpleNamespace(
                equip_tattoo_set=AsyncMock(return_value={"success": False, "message": "Наколка не найдена в гардеробе"})
            ),
            db_engine=engine,
            boss_worker=None,
            scheduler_controller=None,
        )
        logged_actions = []

        async def _fake_log_action(acc_id, action_type, endpoint, status_code, success, details):
            logged_actions.append({
                "account_id": acc_id,
                "action_type": action_type,
                "endpoint": endpoint,
                "status_code": status_code,
                "success": success,
                "details": details,
            })

        monkeypatch.setattr(bosses_router, "get_runtime", lambda acc_id: rt_boss)
        monkeypatch.setattr(wardrobe_router, "get_runtime", lambda acc_id: rt_boss)
        monkeypatch.setattr(wardrobe_router, "_log_action", _fake_log_action)

        r1, r2 = await asyncio.gather(
            bosses_router.action_boss_start({"bossId": 1, "mode": "pacansky"}, account_id=88),
            bosses_router.action_boss_start({"bossId": 1, "mode": "pacansky"}, account_id=88),
        )
        assert start_calls == 1
        assert {r1.get("success"), r2.get("success")} == {True, False}
        assert (r1.get("code") == "start_in_progress") or (r2.get("code") == "start_in_progress")

        res_w = await wardrobe_router.action_wardrobe_equip(
            {
                "kind": "tattoo_set",
                "action": "equip",
                "zonesMap": {"1": {"tattooId": 77, "imageUrl": "https://img/77.png"}},
            },
            account_id=88,
        )
        assert res_w["success"] is False
        assert "Наколка не найдена" in res_w["message"]

        w_logs = [x for x in logged_actions if x["action_type"] == "wardrobe_equip_tattoo_set"]
        assert len(w_logs) >= 1
        assert w_logs[-1]["details"].get("error") == "Наколка не найдена в гардеробе"
    finally:
        bosses_router._MANUAL_BOSS_START_INFLIGHT.clear()
        bosses_router._MANUAL_BOSS_START_LAST_TS.clear()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_insufficient_funds_hub_balance_and_ttl_skips_player_init():
    """При insufficient_funds повторный тик в пределах TTL не дергает player/init, а при росте баланса в StateHub автодокуп срабатывает."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from core.state_hub import LiveStateHub
    from workers.boss_worker import BossWorker
    from workers.boss.summon import _INSUFFICIENT_FUNDS_COOLDOWN

    _INSUFFICIENT_FUNDS_COOLDOWN.clear()
    hub = LiveStateHub()
    hub.update_slice(77, "profile", {"currencies": {"rubles": 105}})

    init_calls = 0

    async def _init_player(force=False):
        nonlocal init_calls
        init_calls += 1
        return {"currencies": {"rubles": 105}}

    buy_calls = 0

    async def _buy_key(boss_id):
        nonlocal buy_calls
        buy_calls += 1
        return {"success": True}

    worker = BossWorker(
        account_id=77,
        boss_api=SimpleNamespace(buy_key=AsyncMock(side_effect=_buy_key)),
        player_api=SimpleNamespace(init_player=AsyncMock(side_effect=_init_player)),
        db_engine=None,
        state_hub=hub,
        enable_jitter=False,
    )
    cfg = SimpleNamespace(
        boss_auto_buy_keys=True,
        boss_auto_buy_keys_ids="[3]",
        boss_auto_buy_min_rubles=300,
        boss_auto_buy_min_paper=0,
        boss_buy_blocklist={},
    )
    b_meta = {
        "id": 3,
        "name": "Махно",
        "requiredKeyBossId": 2,
        "requiredKeysCount": 1,
        "ownedKeysCount": 0,
        "missingKeysCount": 1,
        "dailyLimit": 7,
        "dailyWins": 0,
    }
    boot = {"playerStats": {"keys": {"2": 0}, "dailyWins": {"3": 0}}}

    ok1 = await worker._maybe_auto_buy_keys_for_boss(cfg, dict(b_meta), boot, mode="pacansky")
    assert ok1 is False
    assert "insufficient_funds" in worker._last_buy_skip_reason
    assert init_calls == 0  # свежий баланс взят из LiveStateHub["profile"] без player/init

    ok2 = await worker._maybe_auto_buy_keys_for_boss(cfg, dict(b_meta), boot, mode="pacansky")
    assert ok2 is False
    assert "cached=True" in worker._last_buy_skip_reason
    assert init_calls == 0
    assert buy_calls == 0

    # Баланс в StateHub вырос выше reserve + need -> кулдаун сбрасывается и ключ покупается
    hub.update_slice(77, "profile", {"currencies": {"rubles": 500}})
    ok3 = await worker._maybe_auto_buy_keys_for_boss(cfg, dict(b_meta), boot, mode="pacansky")
    assert ok3 is True, f"skip_reason={getattr(worker, '_last_buy_skip_reason', '')}"
    assert buy_calls == 1
    assert init_calls == 0
    _INSUFFICIENT_FUNDS_COOLDOWN.clear()


@pytest.mark.asyncio
async def test_session_already_active_does_not_trigger_daily_blocklist():
    """Ошибка 400 Session already active при start-attack не заносит босса в daily_blocklist_circuit_breaker и завершает цикл призыва."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from sqlalchemy import select
    from core.database import init_db, get_session
    from core.models import ActionLog, BotConfig
    from workers.boss_worker import BossWorker

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 18)

    try:
        async with get_session(engine) as session:
            session.add(
                BotConfig(
                    account_id=18,
                    auto_boss_enabled=True,
                    boss_targets=[
                        {"bossId": 1, "mode": "pacansky", "limit": 7},
                        {"bossId": 2, "mode": "pacansky", "limit": 7},
                    ],
                )
            )
            await session.commit()

        started_ids = []

        async def _start_battle(boss_id, mode="pacansky", **kwargs):
            started_ids.append(boss_id)
            req = httpx.Request("POST", "https://game.test/api/boss/start-attack")
            resp = httpx.Response(400, json={"success": False, "message": "Session already active"}, request=req)
            raise httpx.HTTPStatusError("400 Session already active", request=req, response=resp)

        boss_api = SimpleNamespace(
            get_bootstrap=AsyncMock(return_value={"state": "idle", "playerStats": {"dailyWins": {}}}),
            get_all_bosses=AsyncMock(
                return_value=[
                    {"id": 1, "name": "Кирпич", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}},
                    {"id": 2, "name": "Сизый", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}},
                ]
            ),
            get_weapons=AsyncMock(return_value={}),
            start_battle=AsyncMock(side_effect=_start_battle),
        )
        worker = BossWorker(account_id=18, boss_api=boss_api, player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        await worker.run_cycle()

        # Остановился сразу на первом запущенном боссе, не пытаясь призывать остальных
        assert len(started_ids) == 1

        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == 18))).scalar_one()
            assert not ((cfg.boss_buy_blocklist or {}).get("blocked"))
            breakers = (
                await session.execute(
                    select(ActionLog).where(ActionLog.account_id == 18, ActionLog.action_type == "boss_buy_circuit_breaker")
                )
            ).scalars().all()
            assert breakers == []
    finally:
        await dispose_test_pg_engine(engine)


