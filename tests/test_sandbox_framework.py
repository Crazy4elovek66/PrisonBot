"""Тесты переиспользуемого фреймворка локальной песочницы tests/sandbox."""

from __future__ import annotations

import httpx
import pytest

from tests.sandbox import FakeAccountState, FakePrisonGameServer, SandboxRequestRecord


@pytest.mark.asyncio
async def test_sandbox_multi_account_isolation_and_fixture(game_sandbox: FakePrisonGameServer):
    """Фикстура game_sandbox изолирует состояние разных аккаунтов внутри одного сервера."""
    s1 = game_sandbox.add_account(1, user_id=101, rubles=300, cigarettes=50, sugar=10)
    s2 = game_sandbox.add_account(2, user_id=202, rubles=900, cigarettes=0, sugar=5)

    assert isinstance(s1, FakeAccountState)
    assert game_sandbox.get_account(1).rubles == 300
    assert game_sandbox.get_account(2).rubles == 900

    async with game_sandbox.create_http_client(1) as c1, game_sandbox.create_http_client(2) as c2:
        r1 = await c1.get("/api/player/me")
        r2 = await c2.get("/api/player/init")

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["userId"] == 101
    assert r1.json()["currencies"]["cigarettes"] == 50
    assert r2.json()["userId"] == 202
    assert r2.json()["currencies"]["rubles"] == 900


@pytest.mark.asyncio
async def test_sandbox_register_route_custom_and_override(game_sandbox: FakePrisonGameServer):
    """register_route позволяет добавлять новые эндпоинты и переопределять встроенные."""
    st = game_sandbox.add_account(10, rubles=100, extra={"event_points": 0})

    game_sandbox.register_route(
        "POST",
        "/api/event/spin",
        lambda acc, req, body: {"ok": True, "spent": int(body.get("bet") or 0), "acc": acc.account_id},
    )
    game_sandbox.register_route(
        "GET",
        "/api/player/init",
        lambda acc, req, body: {"userId": acc.user_id, "customOverride": True},
    )

    async with game_sandbox.create_http_client(10) as client:
        r_ev = await client.post("/api/event/spin", json={"bet": 25})
        r_init = await client.get("/api/player/init")

    assert r_ev.status_code == 200
    assert r_ev.json() == {"ok": True, "spent": 25, "acc": 10}
    assert r_init.status_code == 200
    assert r_init.json() == {"userId": st.user_id, "customOverride": True}


@pytest.mark.asyncio
async def test_sandbox_fault_injection_429_error_and_both_timeouts(game_sandbox: FakePrisonGameServer):
    """Проверяет inject_429, inject_error и оба режима inject_timeout."""
    st = game_sandbox.add_account(5, rubles=100)
    game_sandbox.register_route(
        "POST",
        "/api/custom/charge",
        lambda acc, req, body: {"charged": acc.rubles - 10}
        if not setattr(acc, "rubles", acc.rubles - 10)
        else {},
    )

    game_sandbox.inject_429("/api/custom/charge", count=1, account_id=5)
    game_sandbox.inject_error("/api/custom/charge", status_code=503, payload={"err": "down"}, count=1, account_id=5)
    game_sandbox.inject_timeout("/api/custom/charge", applied_on_server=False, count=1, account_id=5)
    game_sandbox.inject_timeout("/api/custom/charge", applied_on_server=True, count=1, account_id=5)

    async with game_sandbox.create_http_client(5) as client:
        r1 = await client.post("/api/custom/charge", json={"step": 1})
        assert r1.status_code == 429
        assert st.rubles == 100

        r2 = await client.post("/api/custom/charge", json={"step": 2})
        assert r2.status_code == 503
        assert r2.json() == {"err": "down"}
        assert st.rubles == 100

        with pytest.raises(httpx.ReadTimeout):
            await client.post("/api/custom/charge", json={"step": 3})
        assert st.rubles == 100  # applied_on_server=False -> сервер не списал рубли

        with pytest.raises(httpx.ReadTimeout):
            await client.post("/api/custom/charge", json={"step": 4})
        assert st.rubles == 90   # applied_on_server=True -> сервер успел выполнить операцию до таймаута

        r5 = await client.post("/api/custom/charge", json={"step": 5})
        assert r5.status_code == 200
        assert st.rubles == 80


@pytest.mark.asyncio
async def test_sandbox_request_audit_and_clear(game_sandbox: FakePrisonGameServer):
    """Журнал запросов фиксирует вызовы и поддерживает фильтрацию и очистку."""
    game_sandbox.add_account(1)
    game_sandbox.add_account(2)

    async with game_sandbox.create_http_client(1) as c1, game_sandbox.create_http_client(2) as c2:
        await c1.get("/api/player/init")
        await c1.post("/api/boss/start-attack", json={"bossId": 2, "mode": "pacansky"})
        await c2.get("/api/boss/bootstrap")

    assert game_sandbox.count_requests() == 3
    assert game_sandbox.count_requests(account_id=1) == 2
    assert game_sandbox.count_requests(method="POST", path="/api/boss/*") == 1

    recs = game_sandbox.get_requests(account_id=1, path="/api/boss/start-attack")
    assert len(recs) == 1
    assert isinstance(recs[0], SandboxRequestRecord)
    assert recs[0].request_json == {"bossId": 2, "mode": "pacansky"}
    assert recs[0].status_code == 200

    game_sandbox.clear_requests()
    assert game_sandbox.count_requests() == 0
