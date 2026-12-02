"""Утилита безопасного переноса данных из SQLite в PostgreSQL 18 с проверкой и синхронизацией sequences."""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Boolean, DateTime, Float, Integer, JSON, BigInteger, text
from sqlalchemy.ext.asyncio import AsyncEngine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.db.engine import get_engine, init_db
from core.models import Base

RAW_TABLES = ("daily_resource_snapshots", "monthly_tasks_schedule")


def _parse_naive_utc(val: Any) -> Optional[datetime]:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            return val.astimezone(timezone.utc).replace(tzinfo=None)
        return val
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _convert_orm_value(col_type: Any, val: Any) -> Any:
    if val is None:
        return None
    if isinstance(col_type, Boolean):
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        return str(val).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(col_type, DateTime):
        return _parse_naive_utc(val)
    if isinstance(col_type, JSON):
        if isinstance(val, (dict, list)):
            return val
        if isinstance(val, str):
            try:
                return json.loads(val)
            except Exception:
                return val
        return val
    if isinstance(col_type, (Integer, BigInteger)):
        return int(val)
    if isinstance(col_type, Float):
        return float(val)
    return val


def _convert_raw_value(table_name: str, col_name: str, val: Any) -> Any:
    if val is None:
        return None
    if table_name == "daily_resource_snapshots":
        if col_name in ("day_msk", "captured_at"):
            return str(val)
        return int(val)
    if table_name == "monthly_tasks_schedule":
        if col_name in ("day_num", "target_value", "progress_value"):
            return int(val)
        if col_name == "updated_at":
            return float(val)
        return str(val)
    return val


def _sqlite_existing_tables(sqlite_conn: sqlite3.Connection) -> set[str]:
    cur = sqlite_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {str(r[0]) for r in cur.fetchall()}


def _sqlite_table_columns(sqlite_conn: sqlite3.Connection, table_name: str) -> List[str]:
    cur = sqlite_conn.execute(f'PRAGMA table_info("{table_name}")')
    return [str(r[1]) for r in cur.fetchall()]


async def migrate_sqlite_to_postgres(
    sqlite_path: str,
    pg_url: str,
    *,
    truncate_target: bool = False,
    verify_only: bool = False,
    batch_size: int = 500,
    pg_engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    src_path = Path(sqlite_path)
    if not src_path.exists():
        raise FileNotFoundError(f"SQLite file not found: {src_path}")

    owns_engine = pg_engine is None
    eng = pg_engine or get_engine(pg_url, use_null_pool=True)
    sqlite_conn = sqlite3.connect(str(src_path))
    sqlite_conn.row_factory = sqlite3.Row

    try:
        if not verify_only:
            await init_db(eng)

        orm_tables = list(Base.metadata.sorted_tables)
        orm_table_map = {t.name: t for t in orm_tables}
        ordered_table_names = [t.name for t in orm_tables] + list(RAW_TABLES)
        sqlite_tables = _sqlite_existing_tables(sqlite_conn)

        if not verify_only and truncate_target:
            async with eng.begin() as conn:
                tbl_list = ", ".join(f'"{name}"' for name in ordered_table_names)
                await conn.execute(text(f"TRUNCATE TABLE {tbl_list} RESTART IDENTITY CASCADE"))

        inserted_counts: Dict[str, int] = {}

        if not verify_only:
            for table_name in ordered_table_names:
                if table_name not in sqlite_tables:
                    inserted_counts[table_name] = 0
                    continue

                sqlite_cols = _sqlite_table_columns(sqlite_conn, table_name)
                if table_name in orm_table_map:
                    table_obj = orm_table_map[table_name]
                    target_cols = [c.name for c in table_obj.columns if c.name in sqlite_cols]
                    col_types = {c.name: c.type for c in table_obj.columns}
                else:
                    target_cols = list(sqlite_cols)
                    col_types = {}

                if not target_cols:
                    inserted_counts[table_name] = 0
                    continue

                cols_sql = ", ".join(f'"{c}"' for c in target_cols)
                cur = sqlite_conn.execute(f'SELECT {cols_sql} FROM "{table_name}"')
                total_copied = 0

                while True:
                    rows = cur.fetchmany(batch_size)
                    if not rows:
                        break
                    payload: List[Dict[str, Any]] = []
                    for row in rows:
                        item: Dict[str, Any] = {}
                        for col_name in target_cols:
                            raw_val = row[col_name]
                            if table_name in orm_table_map:
                                item[col_name] = _convert_orm_value(col_types[col_name], raw_val)
                            else:
                                item[col_name] = _convert_raw_value(table_name, col_name, raw_val)
                        payload.append(item)

                    if table_name in orm_table_map:
                        async with eng.begin() as conn:
                            await conn.execute(orm_table_map[table_name].insert(), payload)
                    else:
                        placeholders = ", ".join(f":{c}" for c in target_cols)
                        async with eng.begin() as conn:
                            await conn.execute(
                                text(f'INSERT INTO "{table_name}" ({cols_sql}) VALUES ({placeholders})'),
                                payload,
                            )
                    total_copied += len(payload)

                inserted_counts[table_name] = total_copied

            # Синхронизация sequences для таблиц с serial/identity колонкой id
            async with eng.begin() as conn:
                for table_obj in orm_tables:
                    if "id" in table_obj.columns:
                        seq_res = await conn.execute(
                            text("SELECT pg_get_serial_sequence(:tbl, 'id')"),
                            {"tbl": table_obj.name},
                        )
                        seq_name = seq_res.scalar()
                        if seq_name:
                            await conn.execute(
                                text(
                                    f'SELECT setval(:seq, COALESCE((SELECT MAX(id) FROM "{table_obj.name}"), 1), '
                                    f'(SELECT MAX(id) IS NOT NULL FROM "{table_obj.name}"))'
                                ),
                                {"seq": seq_name},
                            )

        # Сверка COUNT(*) по всем таблицам
        report: List[Dict[str, Any]] = []
        all_matched = True
        async with eng.connect() as conn:
            for table_name in ordered_table_names:
                if table_name in sqlite_tables:
                    src_cnt = int(sqlite_conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0])
                else:
                    src_cnt = 0
                pg_res = await conn.execute(text(f'SELECT COUNT(*) FROM "{table_name}"'))
                dst_cnt = int(pg_res.scalar() or 0)
                matched = src_cnt == dst_cnt
                if not matched:
                    all_matched = False
                report.append(
                    {
                        "table": table_name,
                        "sqlite_count": src_cnt,
                        "postgres_count": dst_cnt,
                        "matched": matched,
                    }
                )

        return {
            "all_matched": all_matched,
            "tables": report,
            "inserted_counts": inserted_counts,
        }
    finally:
        sqlite_conn.close()
        if owns_engine:
            await eng.dispose()


def _print_report(result: Dict[str, Any]) -> None:
    print(f"{'Table':<30} {'SQLite':>10} {'PostgreSQL':>12} {'Status':>10}")
    print("-" * 66)
    for row in result["tables"]:
        status = "OK" if row["matched"] else "MISMATCH"
        print(f"{row['table']:<30} {row['sqlite_count']:>10} {row['postgres_count']:>12} {status:>10}")
    print("-" * 66)
    print("RESULT:", "100% MATCHED" if result["all_matched"] else "MISMATCH DETECTED")


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate PrisonBot data from SQLite to PostgreSQL 18.")
    parser.add_argument("--sqlite", default="storage/prison_bot.db", help="Path to source SQLite DB")
    parser.add_argument("--postgres", required=True, help="Target PostgreSQL connection URL")
    parser.add_argument("--truncate-target", action="store_true", help="Truncate target PG tables before import")
    parser.add_argument("--verify-only", action="store_true", help="Only compare row counts without writing")
    parser.add_argument("--batch-size", type=int, default=500, help="Batch size for inserts")
    args = parser.parse_args()

    result = asyncio.run(
        migrate_sqlite_to_postgres(
            sqlite_path=args.sqlite,
            pg_url=args.postgres,
            truncate_target=args.truncate_target,
            verify_only=args.verify_only,
            batch_size=args.batch_size,
        )
    )
    _print_report(result)
    return 0 if result["all_matched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
