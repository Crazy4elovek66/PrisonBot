import pytest
from unittest.mock import AsyncMock

from client.api.poker import (
    evaluate_poker_hand,
    choose_best_poker_draw,
    is_free_poker_available,
    format_poker_rewards,
    play_free_poker_game,
)


def test_evaluate_poker_hand_rankings():
    pair = [{"rank": "10", "suit": "spades"}, {"rank": "10", "suit": "hearts"}, {"rank": "2", "suit": "diamonds"}, {"rank": "5", "suit": "clubs"}, {"rank": "9", "suit": "spades"}]
    two_pair = [{"rank": "10", "suit": "spades"}, {"rank": "10", "suit": "hearts"}, {"rank": "5", "suit": "diamonds"}, {"rank": "5", "suit": "clubs"}, {"rank": "9", "suit": "spades"}]
    flush = [{"rank": "2", "suit": "hearts"}, {"rank": "6", "suit": "hearts"}, {"rank": "9", "suit": "hearts"}, {"rank": "J", "suit": "hearts"}, {"rank": "A", "suit": "hearts"}]
    assert evaluate_poker_hand(pair)["rank_index"] < evaluate_poker_hand(two_pair)["rank_index"] < evaluate_poker_hand(flush)["rank_index"]


def test_choose_best_poker_draw_keeps_pair_or_flush():
    hand = [
        {"rank": "A", "suit": "spades"},
        {"rank": "A", "suit": "hearts"},
        {"rank": "3", "suit": "diamonds"},
        {"rank": "7", "suit": "clubs"},
        {"rank": "9", "suit": "spades"},
    ]
    plan = choose_best_poker_draw(hand)
    assert plan["action"] == "draw"
    # Must keep the pair of Aces (indices 0 and 1)
    assert 0 not in plan["replace_indexes"] and 1 not in plan["replace_indexes"]
    assert len(plan["replace_indexes"]) >= 2


def test_is_free_poker_available():
    assert is_free_poker_available({"chips": 1}) == (True, "ok_red_chip")
    assert is_free_poker_available({"chips": 0, "soapPlaysUsedToday": 0}) == (False, "no_red_chips")
    assert is_free_poker_available({}) == (False, "invalid_or_empty_state")


def test_format_poker_rewards():
    txt = format_poker_rewards({"pink_matches": 25})
    assert any("25" in item for item in txt)


@pytest.mark.asyncio
async def test_play_free_poker_game_blocks_when_no_chips_and_trips_guard_on_rubles_decrease():
    api = AsyncMock()
    api.get_state.return_value = {"chips": 0, "level": 5, "handActive": False}
    res_no_chip = await play_free_poker_game(poker_api=api, player_api=AsyncMock(), allow_paid=False)
    assert res_no_chip["success"] is False
    api.start_game.assert_not_called()

    # Guard trips when rubles decrease unexpectedly
    api.get_state.return_value = {"chips": 1, "level": 25, "handActive": False}
    api.start_game.return_value = {"cards": [{"rank": "A", "suit": "spades"}, {"rank": "A", "suit": "hearts"}, {"rank": "2", "suit": "diamonds"}, {"rank": "4", "suit": "clubs"}, {"rank": "9", "suit": "spades"}]}
    api.draw_cards.return_value = {"cards": [{"rank": "A", "suit": "spades"}, {"rank": "A", "suit": "hearts"}, {"rank": "A", "suit": "diamonds"}, {"rank": "4", "suit": "clubs"}, {"rank": "9", "suit": "spades"}]}
    api.finish_game.return_value = {"combination": "Сет", "rewards": {"pink_matches": 10}}

    player_api = AsyncMock()
    player_api.init_player.side_effect = [
        {"success": True, "currencies": {"rubles": 100, "soap": 10}},
        {"success": True, "currencies": {"rubles": 90, "soap": 10}},
    ]
    res_guard = await play_free_poker_game(poker_api=api, player_api=player_api, allow_paid=False)
    assert res_guard.get("status") == "guard_tripped" or res_guard.get("guard_tripped") is True


@pytest.mark.asyncio
async def test_auto_poker_external_soap_drop_does_not_trip_guard(caplog):
    import logging

    api = AsyncMock()
    api.get_state.side_effect = [
        {"chips": 1, "level": 25, "handActive": False, "soapPlaysUsedToday": 0},
        {"chips": 0, "level": 25, "handActive": False, "soapPlaysUsedToday": 0},
    ]
    api.start_game.return_value = {
        "cards": [
            {"rank": "A", "suit": "spades"},
            {"rank": "A", "suit": "hearts"},
            {"rank": "2", "suit": "diamonds"},
            {"rank": "4", "suit": "clubs"},
            {"rank": "9", "suit": "spades"},
        ]
    }
    api.draw_cards.return_value = {
        "cards": [
            {"rank": "A", "suit": "spades"},
            {"rank": "A", "suit": "hearts"},
            {"rank": "A", "suit": "diamonds"},
            {"rank": "4", "suit": "clubs"},
            {"rank": "9", "suit": "spades"},
        ]
    }
    api.finish_game.return_value = {"handLabel": "Сет", "reward": {"pink_matches": 10}}

    player_api = AsyncMock()
    player_api.init_player.side_effect = [
        {"success": True, "currencies": {"soap": 344, "rubles": 610}},
        {"success": True, "currencies": {"soap": 69, "rubles": 1239}},
    ]

    with caplog.at_level(logging.INFO, logger="client.api.poker"):
        res = await play_free_poker_game(poker_api=api, player_api=player_api, allow_paid=False)

    assert res["success"] is True
    assert res["guard_tripped"] is False
    assert res["status"] == "success"
    assert res["chips_left"] == 0
    assert not any(r.levelno >= logging.CRITICAL for r in caplog.records)


@pytest.mark.asyncio
async def test_auto_poker_real_paid_spend_trips_guard():
    # Вариант 1: chips не уменьшились (1 -> 1) при soap 344 -> 339
    api = AsyncMock()
    api.get_state.side_effect = [
        {"chips": 1, "level": 10, "handActive": False, "soapPlaysUsedToday": 0},
        {"chips": 1, "level": 10, "handActive": False, "soapPlaysUsedToday": 0},
    ]
    api.start_game.return_value = {"cards": []}
    api.finish_game.return_value = {"handLabel": "Пара", "reward": {}}

    player_api = AsyncMock()
    player_api.init_player.side_effect = [
        {"success": True, "currencies": {"soap": 344, "rubles": 610}},
        {"success": True, "currencies": {"soap": 339, "rubles": 610}},
    ]
    res1 = await play_free_poker_game(poker_api=api, player_api=player_api, allow_paid=False)
    assert res1["guard_tripped"] is True
    assert res1["status"] == "guard_tripped"

    # Вариант 2: вырос счетчик платных игр soapPlaysUsedToday (0 -> 1)
    api2 = AsyncMock()
    api2.get_state.side_effect = [
        {"chips": 1, "level": 10, "handActive": False, "soapPlaysUsedToday": 0},
        {"chips": 0, "level": 10, "handActive": False, "soapPlaysUsedToday": 1},
    ]
    api2.start_game.return_value = {"cards": []}
    api2.finish_game.return_value = {"handLabel": "Пара", "reward": {}}

    player_api2 = AsyncMock()
    player_api2.init_player.side_effect = [
        {"success": True, "currencies": {"soap": 10, "rubles": 100}},
        {"success": True, "currencies": {"soap": 5, "rubles": 100}},
    ]
    res2 = await play_free_poker_game(poker_api=api2, player_api=player_api2, allow_paid=False)
    assert res2["guard_tripped"] is True


@pytest.mark.asyncio
async def test_manual_poker_soap_mode_checks_balance_without_guard(monkeypatch, caplog):
    import logging
    from fastapi import HTTPException
    from web.deps import _last_live_player_data
    from web.routers.games import post_poker_play

    acc_id = 777
    _last_live_player_data.pop(acc_id, None)
    _last_live_player_data[acc_id] = {"currencies": {"soap": 3}}

    with caplog.at_level(logging.WARNING, logger="web.routers.games"):
        with pytest.raises(HTTPException) as exc_info:
            await post_poker_play({"mode": "soap", "confirm_paid": True}, account_id=acc_id)
    assert exc_info.value.status_code == 400
    assert "Недостаточно мыла" in exc_info.value.detail
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)

    # При soap >= 5 играет без триггера GameGuard
    _last_live_player_data[acc_id] = {"currencies": {"soap": 10}}
    fake_api = AsyncMock()
    fake_api.get_state.side_effect = [
        {"chips": 0, "level": 10, "handActive": False, "soapPlaysUsedToday": 0},
        {"chips": 0, "level": 10, "handActive": False, "soapPlaysUsedToday": 1},
    ]
    fake_api.start_game.return_value = {"cards": []}
    fake_api.finish_game.return_value = {"handLabel": "Пара", "reward": {"pink_matches": 5}}

    fake_rt = type("RT", (), {"poker_api": fake_api, "player_api": None, "db_engine": None, "state_hub": None})()
    monkeypatch.setattr("web.routers.games.get_runtime", lambda _aid: fake_rt)
    monkeypatch.setattr("web.routers.games._sync_after_inventory_mutation", AsyncMock())
    monkeypatch.setattr("web.routers.games._update_game_resources_hub", lambda *a, **kw: None)

    out = await post_poker_play({"mode": "soap", "confirm_paid": True}, account_id=acc_id)
    assert out["success"] is True
    assert out["result"]["guard_tripped"] is False
    _last_live_player_data.pop(acc_id, None)
