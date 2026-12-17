"""Глобальная конфигурация pytest для изоляции и очистки схем PostgreSQL 18."""

from __future__ import annotations

import asyncio
import os

import pytest

from core.config import settings
from core.db.engine import reset_engine_cache
from core.server_health import HealthSnapshot, server_health_monitor
from tests._db_helpers import cleanup_stale_test_schemas, get_test_db_url

_TEST_URL = get_test_db_url()
os.environ["DB_URL"] = _TEST_URL
settings.DB_URL = _TEST_URL
if not getattr(settings, "SECRETS_ENCRYPTION_KEY", ""):
    settings.SECRETS_ENCRYPTION_KEY = "pytest-local-secrets-key-0123456789abcdef"
if not getattr(settings, "WEB_COOKIE_SECRET", ""):
    settings.WEB_COOKIE_SECRET = "pytest-local-cookie-secret-0123456789abcdef"
reset_engine_cache()


def _run_cleanup_safely() -> None:
    reset_engine_cache()
    try:
        asyncio.run(cleanup_stale_test_schemas())
    except Exception:
        pass


@pytest.fixture(scope="session", autouse=True)
def _enforce_test_db_url_session():
    """Гарантирует изоляцию settings.DB_URL на prisonbot_test на протяжении всей сессии pytest."""
    test_url = get_test_db_url()
    os.environ["DB_URL"] = test_url
    settings.DB_URL = test_url
    reset_engine_cache()
    yield
    reset_engine_cache()


def _reset_health_monitor_state() -> None:
    """Сбрасывает глобальный server_health_monitor в чистое состояние online."""
    task = getattr(server_health_monitor, "_watchdog_task", None)
    if task is not None and not task.done():
        try:
            task.cancel()
        except Exception:
            pass
    server_health_monitor._watchdog_task = None
    server_health_monitor._state = HealthSnapshot()
    server_health_monitor._failure_timestamps.clear()
    server_health_monitor._scoped_states.clear()
    server_health_monitor._last_probe_mono = 0.0
    try:
        from core.state_hub import state_hub
        state_hub.clear()
    except Exception:
        pass
    server_health_monitor._last_skip_log_mono = 0.0
    server_health_monitor.probe_fn = None
    server_health_monitor.refresh_token_fn = None
    server_health_monitor.on_maintenance_start = None
    server_health_monitor.on_maintenance_end = None
    try:
        server_health_monitor._wake_event.clear()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_server_health_monitor():
    """Гарантирует изоляцию глобального server_health_monitor между тестами."""
    _reset_health_monitor_state()
    try:
        yield
    finally:
        _reset_health_monitor_state()


def _clear_rate_limiters() -> None:
    try:
        from web.auth import admin_login_rate_limiter, api_post_rate_limiter, onboarding_rate_limiter
        onboarding_rate_limiter.clear_all()
        api_post_rate_limiter.clear_all()
        admin_login_rate_limiter.clear_all()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _reset_rate_limiters():
    """Сбрасывает бакеты rate-limiter между тестами для предотвращения ложных 429 в быстром CI."""
    _clear_rate_limiters()
    try:
        yield
    finally:
        _clear_rate_limiters()


def pytest_sessionstart(session) -> None:
    test_url = get_test_db_url()
    os.environ["DB_URL"] = test_url
    settings.DB_URL = test_url


def pytest_sessionfinish(session, exitstatus) -> None:
    _run_cleanup_safely()


@pytest.fixture
def game_sandbox():
    """Создает свежий изолированный экземпляр FakePrisonGameServer для E2E-тестов без реального трафика."""
    from tests.sandbox import FakePrisonGameServer

    return FakePrisonGameServer()

