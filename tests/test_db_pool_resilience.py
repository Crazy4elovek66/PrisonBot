import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import settings
from core.db.engine import _build_pg_connect_args, get_session, init_db
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine


def test_pg_connect_args_server_settings_and_sqlite_compatibility(monkeypatch):
    monkeypatch.setattr(settings, "DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", 15000)
    monkeypatch.setattr(settings, "DB_STATEMENT_TIMEOUT_MS", 20000)
    monkeypatch.setattr(settings, "DB_LOCK_TIMEOUT_MS", 5000)

    pg_ca = _build_pg_connect_args("postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot")
    assert pg_ca["server_settings"]["idle_in_transaction_session_timeout"] == "15000"
    assert pg_ca["server_settings"]["statement_timeout"] == "20000"
    assert pg_ca["server_settings"]["lock_timeout"] == "5000"

    sqlite_ca = _build_pg_connect_args("sqlite+aiosqlite:///storage/prison_bot.db")
    assert "server_settings" not in sqlite_ca


@pytest.mark.asyncio
async def test_get_session_invalidates_poisoned_asyncpg_and_cancelled_error(monkeypatch):
    class InternalClientError(Exception):
        pass

    for exc_factory in (
        lambda: InternalClientError("cannot switch to state 12; another operation (2) is in progress"),
        lambda: asyncio.CancelledError(),
    ):
        inv_calls = 0
        rollback_calls = 0
        close_calls = 0

        class FakeConn:
            def invalidate(self):
                nonlocal inv_calls
                inv_calls += 1

        class FakeSyncSession:
            def get_transaction(self):
                return SimpleNamespace(_connections={"default": (FakeConn(), None)})

        class FakeSession:
            sync_session = FakeSyncSession()

            async def commit(self):
                pass

            async def rollback(self):
                nonlocal rollback_calls
                rollback_calls += 1

            async def close(self):
                nonlocal close_calls
                close_calls += 1

        class FakeFactory:
            def __call__(self):
                return self

            async def __aenter__(self):
                return FakeSession()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        monkeypatch.setattr("core.db.engine.get_session_factory", lambda _eng=None: FakeFactory())
        fake_eng = SimpleNamespace(sync_engine=SimpleNamespace(pool=None))

        with pytest.raises(BaseException):
            async with get_session(fake_eng):
                raise exc_factory()

        assert inv_calls == 1
        assert rollback_calls == 0
        assert close_calls == 1


@pytest.mark.asyncio
async def test_get_session_rolls_back_on_regular_exception_and_next_session_works():
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        with pytest.raises(RuntimeError, match="boom"):
            async with get_session(eng) as session:
                await session.execute(__import__("sqlalchemy").text("SELECT 1"))
                raise RuntimeError("boom")

        async with get_session(eng) as session:
            val = (await session.execute(__import__("sqlalchemy").text("SELECT 42"))).scalar_one()
            assert val == 42
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_ensure_daily_resource_baseline_isolated_safe_and_deduplicated(monkeypatch):
    from core.db import snapshots_repo

    snapshots_repo._BASELINE_INFLIGHT_KEYS.clear()
    snapshots_repo._BASELINE_BG_TASKS.clear()

    calls = 0

    async def fake_ensure(day_msk, resources, captured_at=None, engine=None, account_id=1):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        raise RuntimeError("simulated db failure")

    monkeypatch.setattr(snapshots_repo, "ensure_daily_resource_baseline", fake_ensure)

    res_payload = {"cigarettes": 100, "sugar": 50, "rubles": 10, "paper": 5, "soap": 2}
    t1 = snapshots_repo.schedule_daily_resource_baseline("2026-12-16", res_payload, account_id=77)
    t2 = snapshots_repo.schedule_daily_resource_baseline("2026-12-16", res_payload, account_id=77)
    assert t1 is not None
    assert t2 is None  # deduplicated while in-flight

    await t1
    assert calls == 1
    assert (77, "2026-12-16") not in snapshots_repo._BASELINE_INFLIGHT_KEYS


@pytest.mark.asyncio
async def test_pure_asgi_forwarded_prefix_middleware_and_client_disconnect():
    from web.app import ForwardedPrefixMiddleware

    async def inner_app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json")],
        })
        await send({
            "type": "http.response.body",
            "body": b'{"url":"/api/v1/state"}',
            "more_body": False,
        })

    mw = ForwardedPrefixMiddleware(inner_app, static_dir=Path("web/static"), cache={})
    sent = []

    async def fake_receive():
        return {"type": "http.disconnect"}

    async def fake_send(msg):
        sent.append(msg)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/meta",
        "client": ("127.0.0.1", 12345),
        "headers": [(b"x-forwarded-prefix", b"/prison")],
    }
    await mw(scope, fake_receive, fake_send)
    assert sent[0]["status"] == 200
    assert sent[1]["body"] == b'{"url":"/prison/api/v1/state"}'

    # Disconnect mid-stream before response completes does not raise RuntimeError: No response returned
    async def disconnect_app(scope, receive, send):
        raise asyncio.CancelledError()

    mw_disc = ForwardedPrefixMiddleware(disconnect_app, static_dir=Path("web/static"), cache={})
    with pytest.raises(asyncio.CancelledError):
        await mw_disc(scope, fake_receive, fake_send)


@pytest.mark.asyncio
async def test_bg_db_job_semaphore_limits_concurrency(monkeypatch):
    from core.module_registry import _WORKER_SEMAPHORES, get_worker_semaphore

    _WORKER_SEMAPHORES.clear()
    monkeypatch.setattr(settings, "BG_DB_JOB_MAX_CONCURRENCY", 3)

    active = 0
    max_active = 0

    async def run_job():
        nonlocal active, max_active
        sem = get_worker_semaphore("bg_db_job")
        assert sem is not None
        async with sem:
            active += 1
            if active > max_active:
                max_active = active
            await asyncio.sleep(0.04)
            active -= 1

    await asyncio.gather(*(run_job() for _ in range(12)))
    assert max_active <= 3
