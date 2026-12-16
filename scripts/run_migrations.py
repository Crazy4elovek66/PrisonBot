"""Безопасный запуск Alembic-миграций с автоопределением существующей БД без alembic_version."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import settings  # noqa: E402
from core.db.engine import normalize_db_url  # noqa: E402

logger = logging.getLogger(__name__)
BASELINE_REVISION = "0001_baseline_schema"


def _make_alembic_config(db_url: str, schema: Optional[str] = None) -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    if schema:
        cfg.cmd_opts = argparse.Namespace(x=[f"schema={schema}"])
    return cfg


def _inspect_and_migrate_sync(conn, cfg: Config, schema: Optional[str]) -> Dict[str, Any]:
    if schema:
        conn.execute(text(f'SET search_path TO "{schema}"'))

    insp = inspect(conn)
    target_schema = schema or None
    has_accounts = insp.has_table("accounts", schema=target_schema)
    has_alembic = insp.has_table("alembic_version", schema=target_schema)

    alembic_empty = True
    if has_alembic:
        row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).first()
        alembic_empty = row is None

    stamped_baseline = False
    cfg.attributes["connection"] = conn
    try:
        if has_accounts and (not has_alembic or alembic_empty):
            command.stamp(cfg, BASELINE_REVISION)
            stamped_baseline = True
        command.upgrade(cfg, "head")
        row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).first()
        current_rev = str(row[0]) if row else ""
    finally:
        cfg.attributes.pop("connection", None)

    return {
        "stamped_baseline": stamped_baseline,
        "upgraded_to": "head",
        "current_rev": current_rev,
    }


async def run_migrations(
    *,
    db_url: Optional[str] = None,
    schema: Optional[str] = None,
) -> Dict[str, Any]:
    url = normalize_db_url(db_url or settings.DB_URL)
    cfg = _make_alembic_config(url, schema=schema)
    connect_args = {"server_settings": {"search_path": schema}} if schema else {}
    eng = create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    try:
        async with eng.connect() as conn:
            result = await conn.run_sync(_inspect_and_migrate_sync, cfg, schema)
            await conn.commit()
            return result
    finally:
        await eng.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run PrisonBot Alembic migrations safely.")
    parser.add_argument("--db-url", default=None, help="Override DB_URL")
    parser.add_argument("--schema", default=None, help="Optional PostgreSQL schema")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    res = asyncio.run(run_migrations(db_url=args.db_url, schema=args.schema))
    print(f"Migrations OK: {res}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
