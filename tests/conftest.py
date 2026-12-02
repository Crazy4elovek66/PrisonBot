"""Глобальная конфигурация pytest для изоляции и очистки схем PostgreSQL 18."""

from __future__ import annotations

import asyncio

from core.db.engine import reset_engine_cache
from tests._db_helpers import cleanup_stale_test_schemas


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
