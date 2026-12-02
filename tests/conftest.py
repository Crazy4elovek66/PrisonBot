"""Глобальная конфигурация pytest для изоляции и очистки схем PostgreSQL 18."""

from __future__ import annotations

import asyncio

from core.config import settings
from core.db.engine import reset_engine_cache
from tests._db_helpers import cleanup_stale_test_schemas, get_test_db_url

if str(getattr(settings, "DB_URL", "")).strip().lower().startswith("sqlite"):
    settings.DB_URL = get_test_db_url()


def _run_cleanup_safely() -> None:
    reset_engine_cache()
    try:
        asyncio.run(cleanup_stale_test_schemas())
    except Exception:
        pass


def pytest_sessionstart(session) -> None:
    _run_cleanup_safely()


def pytest_sessionfinish(session, exitstatus) -> None:
    _run_cleanup_safely()
