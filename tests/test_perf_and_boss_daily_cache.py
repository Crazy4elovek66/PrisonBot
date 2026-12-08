"""Регрессионные тесты для кэша daily_limit_reached в BossWorker, обработки HTTP 429 и кэша HTML."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from client.http_client import GameHttpClient
from core.server_health import ServerHealthMonitor, is_transient_upstream_error
from workers.boss_worker import BossWorker
from workers.routine_worker import RoutineWorker


def _make_boss_worker(boss_list_side_effect, *, daily_wins_map=None):
    boss_api = MagicMock()
    boss_api.get_bootstrap = AsyncMock(
        return_value={
            "state": "idle",
            "session": None,
            "hasReward": False,
            "playerStats": {"keys": {}, "dailyWins": daily_wins_map or {}},
        }
    )
    boss_api.get_all_bosses = AsyncMock(side_effect=boss_list_side_effect)
    boss_api.get_boss_list = boss_api.get_all_bosses
    prison_api = MagicMock()
    prison_api.get_prisons = AsyncMock(return_value=[])
    bw = BossWorker(account_id=1, boss_api=boss_api, prison_api=prison_api, enable_jitter=False)
    bw._load_fresh_boss_config = AsyncMock(return_value=None)
    bw._load_active_preset = AsyncMock(return_value=(None, []))
    return bw, boss_api


@pytest.mark.asyncio
async def test_boss_worker_caches_only_daily_limit_reached(monkeypatch):
    """
    1) Если все боссы в очереди уперлись в daily_limit_reached -> 2-й цикл пропускает get_all_bosses, но вызывает bootstrap.
    2) Если хотя бы один босс пропущен из-за auto_buy_disabled -> кэш НЕ выставляется.
    3) При смене суток МСК, смене конфига или force_manual=True кэш сбрасывается.
    """
    monkeypatch.setattr("workers.boss.summon.is_night_mode_active", lambda cfg: False)
    monkeypatch.setattr("workers.boss_worker.is_night_mode_active", lambda cfg: False)

    # 1. Все боссы на daily_limit_reached
    async def _all_daily_limit():
        return [
            {"id": 2, "name": "Сизый", "dailyWins": 7, "dailyLimit": 7, "canAttack": False, "modesAccess": {"pacansky": {"canAttack": False, "reason": "daily_limit"}}},
            {"id": 9, "name": "Палыч", "dailyWins": 7, "dailyLimit": 7, "canAttack": False, "modesAccess": {"pacansky": {"canAttack": False, "reason": "daily_limit"}}},
        ]

    bw, boss_api = _make_boss_worker(_all_daily_limit, daily_wins_map={"2": 7, "9": 7})
    cfg = SimpleNamespace(
        is_running=True,
        sleep_until=None,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_auto_buy_keys=False,
        boss_targets=[
            {"bossId": 2, "mode": "pacansky", "limit": 7},
            {"bossId": 9, "mode": "pacansky", "limit": 7},
        ],
        boss_queue_cursor=0,
        boss_buy_blocklist={},
    )

    bw._load_fresh_boss_config = AsyncMock(return_value=cfg)
    await bw.run_cycle()
    assert boss_api.get_bootstrap.await_count == 1
    assert boss_api.get_all_bosses.await_count == 1

    # 2-й цикл в те же сутки: bootstrap вызывается, get_all_bosses пропущен
    await bw.run_cycle()
    assert boss_api.get_bootstrap.await_count == 2
    assert boss_api.get_all_bosses.await_count == 1

    # force_manual=True сбрасывает кэш
    await bw.run_cycle(force_manual=True)
    assert boss_api.get_all_bosses.await_count == 2

    # Смена конфига сбрасывает кэш
    cfg2 = SimpleNamespace(**{**cfg.__dict__, "boss_targets": [{"bossId": 2, "mode": "pacansky", "limit": 7}]})
    bw._load_fresh_boss_config = AsyncMock(return_value=cfg2)
    await bw.run_cycle()
    assert boss_api.get_all_bosses.await_count == 3

    # Имитация смены суток МСК: кэш со вчерашней датой пропускает запрос заново
    bw._daily_limit_cache = (
        "2026-01-01",
        bw._build_boss_summon_signature(
            cfg2, None, [], bootstrap={"playerStats": {"dailyWins": {"2": 7, "9": 7}}}
        ),
    )
    await bw.run_cycle()
    assert boss_api.get_all_bosses.await_count == 4

    # 2. Если хотя бы 1 босс пропущен из-за нехватки ключей (auto_buy_disabled) -> НЕ кэшируется
    async def _missing_keys():
        return [
            {"id": 2, "name": "Сизый", "dailyWins": 7, "dailyLimit": 7, "canAttack": False},
            {
                "id": 3,
                "name": "Махно",
                "dailyWins": 1,
                "dailyLimit": 7,
                "requiredKeysCount": 2,
                "requiredKeyBossId": 2,
                "missingKeysCount": 2,
                "canAttack": False,
            },
        ]

    bw2, boss_api2 = _make_boss_worker(_missing_keys, daily_wins_map={"2": 7, "3": 1})
    cfg_keys = SimpleNamespace(
        is_running=True,
        sleep_until=None,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_auto_buy_keys=False,
        boss_targets=[
            {"bossId": 2, "mode": "pacansky", "limit": 7},
            {"bossId": 3, "mode": "pacansky", "limit": 7},
        ],
        boss_queue_cursor=0,
        boss_buy_blocklist={},
    )
    bw2._load_fresh_boss_config = AsyncMock(return_value=cfg_keys)
    await bw2.run_cycle()
    await bw2.run_cycle()
    assert boss_api2.get_all_bosses.await_count == 2


@pytest.mark.asyncio
async def test_http_client_429_retry_and_routine_worker_logs_warning(monkeypatch, caplog):
    """GameHttpClient делает мягкий retry на 429 POST, а RoutineWorker логирует устойчивый 429 как WARNING."""
    sleep_mock = AsyncMock()
    monkeypatch.setattr("client.http_client.asyncio.sleep", sleep_mock)

    auth = MagicMock()
    auth.get_valid_token = AsyncMock(return_value="tok")
    hm = ServerHealthMonitor()

    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "Too Many Requests"}, request=request)
        return httpx.Response(200, json={"success": True}, request=request)

    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(_handler)) as hc:
        client = GameHttpClient(auth_provider=auth, base_url="https://example.test", custom_client=hc, health_monitor=hm, enable_rate_limiter=False)
        resp = await client.post("/api/podogrev/collect/all")

    assert resp.status_code == 200
    assert attempts == 2
    assert sleep_mock.await_count >= 1

    # Устойчивый 429 в RoutineWorker -> WARNING без ERROR
    req = httpx.Request("POST", "https://example.test/api/podogrev/collect/all")
    err_429 = httpx.HTTPStatusError("Client error '429 Too Many Requests'", request=req, response=httpx.Response(429, request=req))
    assert is_transient_upstream_error(err_429) is True

    fake_player_api = MagicMock()
    fake_player_api.init_player = AsyncMock(return_value={"level": 10, "authority": 100, "energy": 10, "maxEnergy": 100})
    fake_player_api.collect_all_podogrev = AsyncMock(side_effect=err_429)

    rw = RoutineWorker(account_id=1, player_api=fake_player_api, db_engine=None, enable_jitter=False)
    rw._log_action = AsyncMock()
    monkeypatch.setattr("workers.routine_worker.save_player_snapshot", AsyncMock(return_value=(None, {})))
    monkeypatch.setattr("workers.routine_worker.is_worker_active", lambda c: True)
    cfg = SimpleNamespace(
        is_running=True,
        sleep_until=None,
        auto_toilet_paper=False,
        auto_business=False,
        auto_beard=False,
        auto_podogrev=True,
        auto_podogrev_send=False,
        auto_katala=False,
        auto_biceps=False,
        auto_spit_balanda=False,
        auto_throw_yeast=False,
        auto_prison=False,
        auto_masters=False,
    )
    monkeypatch.setattr("workers.routine_worker.get_or_create_config", AsyncMock(return_value=cfg))
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="workers.routine_worker"):
        res = await rw.run_cycle()

    assert any("collect_podogrev" in e for e in res["errors"])
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


@pytest.mark.asyncio
async def test_web_app_caches_index_and_admin_html_by_mtime(tmp_path, monkeypatch):
    """Повторные запросы к / и /admin отдают HTML из памяти без повторного чтения диска до смены mtime."""
    from fastapi.testclient import TestClient
    from pathlib import Path
    import os
    import web.app as web_app_mod

    static_dir = Path(web_app_mod.__file__).resolve().parent / "static"
    index_path = static_dir / "index.html"
    admin_path = static_dir / "admin" / "index.html"

    read_calls = {"index": 0, "admin": 0}
    orig_read_text = Path.read_text

    def _spy_read_text(self, *args, **kwargs):
        if self == index_path:
            read_calls["index"] += 1
        elif self == admin_path:
            read_calls["admin"] += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _spy_read_text)

    with TestClient(web_app_mod.app) as client:
        r1 = client.get("/")
        after_r1 = read_calls["index"]
        r2 = client.get("/")
        assert r1.status_code == 200 and r2.status_code == 200
        assert read_calls["index"] == after_r1
        assert read_calls["index"] <= 1

        a1 = client.get("/admin")
        after_a1 = read_calls["admin"]
        a2 = client.get("/admin")
        assert a1.status_code == 200 and a2.status_code == 200
        assert read_calls["admin"] == after_a1
        assert read_calls["admin"] <= 1
