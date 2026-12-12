"""Тесты классификатора штатных бизнес-отказов игры и отсутствия ложных ERROR-логов."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from client.api.player import PlayerAPI
from core.game_action_feedback import classify_game_action_feedback


def _make_400(message: str, **extra) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://oldprison-prod.luckygem.online/api/test")
    payload = {"message": message, **extra}
    resp = httpx.Response(400, json=payload, request=req)
    return httpx.HTTPStatusError("Client error '400 Bad Request'", request=req, response=resp)


@pytest.mark.asyncio
async def test_send_all_podogrev_400_logs_info_not_error(caplog):
    """Штатный HTTP 400 при отправке подогревов не пишет ERROR и возвращает info-оповещение."""
    fake_http = MagicMock()
    player_api = PlayerAPI(fake_http)
    player_api.get_podogrev_friends = AsyncMock(return_value={"friends": [{"id": 123, "canSend": True}]})
    player_api.send_podogrev = AsyncMock(side_effect=_make_400("Подогрев уже отправлен сегодня."))

    with caplog.at_level(logging.INFO, logger="client.api.player"):
        res = await player_api.send_all_podogrev()

    assert res["success"] is False
    assert res["already_done"] is True
    assert res["code"] == "already_done"
    assert res["notice_type"] == "info"
    assert res["message"] == "Подогревы уже отправлены сегодня"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_classify_game_action_feedback_all_manual_actions():
    """Проверка классификации штатных ответов игры для всех основных ручных действий."""
    cases = [
        (_make_400("Подогрев уже отправлен сегодня."), "podogrev_send", "already_done", "Подогревы уже отправлены сегодня"),
        (_make_400("Нет доступных подогревов"), "podogrev", "already_done", "Новых подогревов пока нет"),
        (_make_400("Персонаж уже побрит"), "beard", "already_done", "Персонаж уже побрит"),
        (_make_400("Туалетная бумага уже получена сегодня"), "toilet_paper", "already_done", "Туалетная бумага уже собрана сегодня"),
        (_make_400("Прибыль еще не накопилась", timeLeft=5400), "business", "cooldown", "Прибыль с бизнесов еще копится (осталось 1ч 30м)"),
        (_make_400("Ежедневный бонус уже забран"), "daily_bonus", "already_done", "Ежедневный бонус уже забран сегодня"),
        (_make_400("Достигнут дневной лимит"), "", "limit_reached", "Дневной лимит для этого действия уже выполнен"),
        (_make_400("Бесплатная попытка уже использована"), "katala", "already_done", "Бесплатная суточная попытка уже использована"),
        (_make_400("Превышено количество переворотов"), "katala", "limit_reached", "Превышено количество переворотов"),
        (_make_400("У игрока максимальное количество друзей 5000"), "friends", "limit_reached", "У игрока уже максимальное количество друзей (5000)"),
        (_make_400("Вы не состоите в бригаде"), "guild", "not_available", "Вы не состоите в бригаде"),
        (_make_400("Талант невозможно прокачать"), "talent", "not_available", "Талант сейчас невозможно прокачать (не хватает ресурсов или достигнут предел)"),
    ]
    for err, hint, exp_code, exp_msg in cases:
        fb = classify_game_action_feedback(err, action_hint=hint)
        assert fb["code"] == exp_code
        assert fb["notice_type"] == "info"
        assert fb["message"] == exp_msg


@pytest.mark.asyncio
async def test_routine_collect_router_returns_info_on_400(monkeypatch):
    """POST /api/v1/actions/routine/collect при штатном HTTP 400 возвращает notice_type='info' без HTTP 500."""
    from core.config import settings
    from web.app import app
    from web.routers import profile as profile_router

    fake_player = SimpleNamespace(
        claim_toilet_paper=AsyncMock(side_effect=_make_400("Туалетная бумага уже собрана сегодня"))
    )
    fake_rt = SimpleNamespace(player_api=fake_player, social_api=None, db_engine=None)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_fb_admin")
    monkeypatch.setattr(profile_router, "get_runtime", lambda acc_id=1: fake_rt)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/actions/routine/collect",
            json={"target": "toilet_paper"},
            headers={"X-Admin-Token": "test_fb_admin"},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["success"] is False
    assert data["already_done"] is True
    assert data["notice_type"] == "info"
    assert data["message"] == "Туалетная бумага уже собрана сегодня"
