"""Глобальная конфигурация pytest для изоляции и очистки схем PostgreSQL 18."""

from __future__ import annotations

import asyncio
import os

import pytest

from core.config import settings
from core.db.engine import reset_engine_cache
from tests._db_helpers import cleanup_stale_test_schemas, get_test_db_url

_TEST_URL = get_test_db_url()
os.environ["DB_URL"] = _TEST_URL
settings.DB_URL = _TEST_URL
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


def pytest_sessionstart(session) -> None:
    test_url = get_test_db_url()
    os.environ["DB_URL"] = test_url
    settings.DB_URL = test_url
    _run_cleanup_safely()


def pytest_sessionfinish(session, exitstatus) -> None:
    _run_cleanup_safely()
