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
