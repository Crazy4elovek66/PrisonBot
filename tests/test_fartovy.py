import pytest
from datetime import datetime, timezone
from client.api.fartovy import FARTOVY_REGEN_INTERVAL_SEC, parse_fartovy_state, analyze_spin_bonuses
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def test_parse_fartovy_state_calculates_exact_regen_interval():
    assert FARTOVY_REGEN_INTERVAL_SEC == 5760  # 1h 36m
    now = datetime(2026, 11, 26, 21, 0, 0, tzinfo=timezone.utc)
    payload = {
        "success": True,
        "data": {
            "state": {
                "bet": 1,
                "level": 2,
                "slotsRed": 4,
                "slotsGrass": 10,
                "energyRegenCap": 15,
                "energyTsUtc": "2026-11-26T20:34:17Z",
                "freeSpins": 2,
                "bonusActive": False,
                "bonusBoxesRemaining": 0,
            }
        },
    }
    parsed = parse_fartovy_state(payload, now_utc=now)
    assert parsed["green_matches"] == 10
    assert parsed["max_green_matches"] == 15
    assert parsed["red_matches"] == 4
    assert parsed["free_spins_left"] == 2
    assert parsed["next_green_match_at"] == "2026-11-26T22:10:17+00:00"
    assert parsed["seconds_to_next_green_match"] == 4217


def test_parse_fartovy_state_at_cap_has_no_timer():
    payload = {
        "success": True,
        "data": {
            "state": {
                "slotsGrass": 15,
                "energyRegenCap": 15,
                "energyTsUtc": "2026-11-26T20:34:17Z",
                "freeSpins": 0,
            }
        },
    }
    parsed = parse_fartovy_state(payload)
    assert parsed["next_green_match_at"] is None
    assert parsed["seconds_to_next_green_match"] == 0


def test_analyze_spin_bonuses_detects_all_4_features():
    spin_resp = {
        "data": {
            "reels": ["stalin", "top", "bell", "goat", "matches"],
            "freeSpins": 3,
            "multiplier": 2,
            "bonusActive": True,
            "bonusBoxesRemaining": 2,
            "comboId": 6,
            "hasWild": True,
        }
    }
    res = analyze_spin_bonuses(spin_resp)
    assert res["is_stalin_jackpot"] is True
    assert res["has_wild_top"] is True
    assert res["is_bell_freespins"] is True
    assert res["is_goat_bonus"] is True


@pytest.mark.asyncio
async def test_fartovy_goat_bonus_notification_dedup_and_reset(tmp_path):
    """
    Проверяет оповещение в Telegram + WebApp при выпадении бонуса «Козёл» в Фартовом:
    - inactive -> active отправляет ровно 1 уведомление через dispatch_notification;
    - повторная проверка при том же активном бонусе не шлет дубль;
    - после завершения бонуса (active -> inactive) и нового выпадения уведомление уходит снова.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from sqlalchemy import func, select
    from core.database import get_engine, get_session, init_db
    from core.models import Notification
    from workers.fartovy_worker import notify_fartovy_goat_bonus_if_needed

    db_path = tmp_path / "fartovy_goat.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    notifier = SimpleNamespace(notify=AsyncMock(return_value=True))
    hub = MagicMock()
    hub.notify_mutation = MagicMock()

    active_payload = {"data": {"state": {"bonusActive": True, "bonusBoxesRemaining": 3, "multiplier": 2}}}
    inactive_payload = {"data": {"state": {"bonusActive": False, "bonusBoxesRemaining": 0}}}

    # 1. Первое обнаружение -> уведомление ушло в TG + БД + SSE
    sent1 = await notify_fartovy_goat_bonus_if_needed(
        1, active_payload, db_engine=engine, notifier=notifier, state_hub=hub
    )
    assert sent1 is True
    notifier.notify.assert_awaited_once()
    hub.notify_mutation.assert_called_once()

    # 2. Повторный тик пока бонус активен -> дубля НЕТ
    notifier.notify.reset_mock()
    sent2 = await notify_fartovy_goat_bonus_if_needed(
        1, active_payload, db_engine=engine, notifier=notifier, state_hub=hub
    )
    assert sent2 is False
    notifier.notify.assert_not_awaited()

    # 3. Бонус завершился -> сброс трекера
    sent3 = await notify_fartovy_goat_bonus_if_needed(
        1, inactive_payload, db_engine=engine, notifier=notifier, state_hub=hub
    )
    assert sent3 is False

    # 4. Новое выпадение «Козла» -> снова отправляет уведомление
    sent4 = await notify_fartovy_goat_bonus_if_needed(
        1, active_payload, db_engine=engine, notifier=notifier, state_hub=hub
    )
    assert sent4 is True
    notifier.notify.assert_awaited_once()

    async with get_session(engine) as session:
        cnt = (await session.execute(select(func.count(Notification.id)))).scalar_one()
        assert cnt == 2

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_fartovy_bonus_opens_unopened_boxes_before_supergame():
    """FartovyWorker сначала открывает все неоткрытые boxId (1..4), и только потом superGame."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from workers.fartovy_worker import FartovyWorker

    states = [
        {"data": {"state": {"slotsGrass": 0, "bonusActive": True, "bonusBoxesRemaining": 2, "bonusBoxes": [1, 0, 0, 1]}}},
        {"data": {"state": {"slotsGrass": 0, "bonusActive": True, "bonusBoxesRemaining": 1, "bonusBoxes": [1, 1, 0, 1]}}},
        {"data": {"state": {"slotsGrass": 0, "bonusActive": True, "bonusBoxesRemaining": 0, "bonusBoxes": [1, 1, 1, 1]}}},
        {"data": {"state": {"slotsGrass": 0, "bonusActive": False, "bonusBoxesRemaining": 0}}},
    ]
    opened_calls = []

    class _FakeFartovyAPI:
        async def get_state(self):
            return states.pop(0) if len(states) > 1 else states[0]

        async def open_bonus_box(self, side="left", super_game=True, box_id=None):
            opened_calls.append({"box_id": box_id, "super_game": super_game, "side": side})
            return {"success": True, "data": {"win": 50}}

    worker = FartovyWorker(account_id=1, fartovy_api=_FakeFartovyAPI(), enable_jitter=False)
    cfg = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_fartovy_enabled=True)
    res = await worker.run_cycle(config=cfg)
    assert res["status"] == "ok"
    assert res["bonuses_triggered"] == 3
    assert opened_calls[0]["box_id"] == 2
    assert opened_calls[1]["box_id"] == 3
    assert opened_calls[2]["box_id"] is None and opened_calls[2]["super_game"] is True


@pytest.mark.asyncio
async def test_exchange_collection_uses_player_vparit_without_dead_404_fallback():
    """exchange_collection ходит строго в /api/collection/player/vparit с userId и не дергает /api/collection/vparit."""
    from unittest.mock import AsyncMock, MagicMock
    from client.api.player import PlayerAPI

    posted = []

    async def fake_post(url, json=None):
        posted.append((url, json))
        return MagicMock(raise_for_status=lambda: None, json=lambda: {"success": True})

    http = MagicMock()
    http.post = AsyncMock(side_effect=fake_post)
    p_api = PlayerAPI(http)
    p_api.init_player = AsyncMock(return_value={"userId": 777123})

    res = await p_api.exchange_collection(collection_id=15, prison_id=4)
    assert res["success"] is True
    assert len(posted) == 1
    assert posted[0][0] == "/api/collection/player/vparit"
    assert posted[0][1] == {"collectionId": 15, "prisonId": 4, "userId": 777123}


@pytest.mark.asyncio
async def test_fartovy_goat_bonus_dedup_and_open_box_pause(monkeypatch):
    """Уведомление о бонусе Козел не дублируется при параллельных/повторных вызовах, а между open-box выдерживается пауза."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import workers.fartovy_worker as fw_mod
    from workers.fartovy_worker import FartovyWorker, _MEM_GOAT_LAST_SENT, _MEM_GOAT_NOTIFIED, notify_fartovy_goat_bonus_if_needed

    _MEM_GOAT_NOTIFIED.pop(44, None)
    _MEM_GOAT_LAST_SENT.pop(44, None)

    sent_notifs = []

    async def _fake_dispatch(acc_id, notif, **kwargs):
        sent_notifs.append(notif["title"])

    import bot.notifier as notifier_mod
    monkeypatch.setattr(notifier_mod, "dispatch_notification", _fake_dispatch)

    payload = {"bonusActive": True, "bonusBoxesRemaining": 2, "bonusSessionId": "goat_44"}
    cfg = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_fartovy_enabled=True, fartovy_goat_bonus_notified=False)
    r1, r2 = await asyncio.gather(
        notify_fartovy_goat_bonus_if_needed(44, payload, config=cfg),
        notify_fartovy_goat_bonus_if_needed(44, payload, config=cfg),
    )
    assert [r1, r2].count(True) == 1
    assert len(sent_notifs) == 1

    sleeps = []

    async def _fake_sleep(sec):
        sleeps.append(sec)

    monkeypatch.setattr(fw_mod.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(fw_mod, "get_game_guard_state", AsyncMock(return_value={"guard_tripped": False}))

    states = [
        {"bonusActive": True, "bonusBoxes": [False, False, True, True], "bonusBoxesRemaining": 2, "greenMatches": 0},
        {"bonusActive": True, "bonusBoxes": [True, False, True, True], "bonusBoxesRemaining": 1, "greenMatches": 0},
        {"bonusActive": False, "bonusBoxes": [True, True, True, True], "bonusBoxesRemaining": 0, "greenMatches": 0},
    ]
    idx = 0

    async def _get_state():
        nonlocal idx
        s = states[min(idx, len(states) - 1)]
        idx += 1
        return s

    worker = FartovyWorker(
        account_id=44,
        fartovy_api=SimpleNamespace(
            get_state=AsyncMock(side_effect=_get_state),
            open_bonus_box=AsyncMock(return_value={"success": True, "data": {"win": 5}}),
        ),
        player_api=SimpleNamespace(init_player=AsyncMock(return_value={"currencies": {"rubles": 100}})),
        enable_jitter=True,
    )
    res = await worker.run_cycle(config=cfg)
    assert res["bonuses_triggered"] == 2
    assert len(sleeps) >= 2
    assert all(0.6 <= s <= 1.0 for s in sleeps)

    _MEM_GOAT_NOTIFIED.pop(44, None)
    _MEM_GOAT_LAST_SENT.pop(44, None)

