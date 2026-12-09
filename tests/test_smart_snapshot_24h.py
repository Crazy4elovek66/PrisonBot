import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from core.admin_logs import SanitizedRotatingFileHandler, iter_sanitized_logs_since
from core.admin_snapshot import analyze_24h_logs_streaming, build_admin_diagnostic_snapshot_md
from core.admin_telemetry import (
    build_metrics_hourly_and_anomalies,
    prune_system_metrics_history,
    record_system_metrics_tick,
    register_global_metrics_history_job,
)
from core.config import settings
from core.db.engine import init_db
from core.models import SystemMetricsHistory
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine


@pytest_asyncio.fixture
async def db_engine():
    eng = await create_test_pg_engine()
    try:
        yield eng
    finally:
        await dispose_test_pg_engine(eng)


def test_rotating_file_handler_sanitizes_and_streams_rotated_logs(tmp_path):
    """SanitizedRotatingFileHandler маскирует секреты, а iter_sanitized_logs_since читает .1 -> .log и склеивает Traceback."""
    log_file = tmp_path / "runtime.log"
    rotated_1 = tmp_path / "runtime.log.1"

    now_utc = datetime.now(timezone.utc)
    old_ts = (now_utc - timedelta(hours=30)).isoformat()
    recent_ts_1 = (now_utc - timedelta(hours=2)).isoformat()

    rotated_1.write_text(
        f"[{old_ts}] [INFO] test.old: Старая запись должна быть отсечена\n"
        f"[{recent_ts_1}] [INFO] test.rot: Запись из ротированного файла\n",
        encoding="utf-8",
    )

    handler = SanitizedRotatingFileHandler(log_path=log_file, max_bytes=1024 * 1024, backup_count=2)
    logger = logging.getLogger("test.smart_snapshot")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        with patch.object(settings, "WEB_ADMIN_TOKEN", "super_secret_admin_tok"):
            logger.info("Auth Bearer abcdef123456 token=super_secret_admin_tok jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig123")
            try:
                raise RuntimeError("boom_test_err")
            except RuntimeError:
                logger.exception("Сбой в задаче")
    finally:
        logger.removeHandler(handler)
        handler.close()

    content = log_file.read_text(encoding="utf-8")
    assert "super_secret_admin_tok" not in content
    assert "abcdef123456" not in content
    assert "eyJhbGciOiJIUzI1NiJ9" not in content
    assert "<REDACTED" in content

    entries = list(iter_sanitized_logs_since(now_utc - timedelta(hours=24), log_path=log_file))
    messages = [e["message"] for e in entries]
    assert not any("Старая запись должна быть отсечена" in m for m in messages)
    assert any("Запись из ротированного файла" in m for m in messages)
    tb_entries = [e for e in entries if "Сбой в задаче" in e["message"]]
    assert len(tb_entries) == 1
    assert "Traceback (most recent call last):" in tb_entries[0]["message"]
    assert "RuntimeError: boom_test_err" in tb_entries[0]["message"]


@pytest.mark.asyncio
async def test_system_metrics_history_tick_prune_and_anomalies(db_engine):
    """Идемпотентность system_metrics_history, запись тика, очистка >48ч, почасовая таблица и детектор аномалий."""
    await init_db(db_engine)
    await init_db(db_engine)

    fake_os = {
        "process": {"rss_mb": 340.0, "cpu_percent": 4.2},
        "system": {"mem_used_mb": 900.0, "swap_used_mb": 100.0, "cpu_percent": 15.0},
        "other_services": {"services": [{"service_name": "postgresql.service", "ram_mb": 140.5}]},
    }
    with patch("core.admin_telemetry._collect_os_process_metrics", return_value=fake_os), \
         patch("core.admin_telemetry._collect_recent_active_modules", return_value=["boss", "routine"]):
        res = await record_system_metrics_tick(db_engine)

    assert res is not None
    assert res["bot_rss_mb"] == pytest.approx(340.0)
    assert res["pg_pss_mb"] == pytest.approx(140.5)

    # Вставим старую (>48ч) и тестовую (свежую) строки, проверим очистку
    old_dt = datetime.now(timezone.utc) - timedelta(hours=50)
    async with db_engine.begin() as conn:
        await conn.execute(
            SystemMetricsHistory.__table__.insert().values(
                recorded_at=old_dt,
                vps_ram_mb=800.0,
                swap_mb=50.0,
                bot_rss_mb=300.0,
                pg_pss_mb=120.0,
                cpu_pct=10.0,
                bot_cpu_pct=2.0,
                tasks_count=10,
                sse_clients=0,
                active_accounts=2,
                errors_delta=0,
                warnings_delta=0,
                active_modules_json="[]",
            )
        )

    deleted = await prune_system_metrics_history(db_engine, max_age_hours=48)
    assert deleted >= 1

    # Проверяем почасовую агрегацию и детектор аномалий
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    rows = [
        {"recorded_at": t0, "bot_rss_mb": 340.0, "pg_pss_mb": 140.0, "swap_mb": 100.0, "cpu_pct": 12.0, "tasks_count": 20, "errors_delta": 0, "warnings_delta": 0, "active_modules": ["routine"]},
        {"recorded_at": t0 + timedelta(minutes=2), "bot_rss_mb": 380.0, "pg_pss_mb": 142.0, "swap_mb": 100.0, "cpu_pct": 75.0, "tasks_count": 25, "errors_delta": 1, "warnings_delta": 0, "active_modules": ["boss"]},
        {"recorded_at": t0 + timedelta(minutes=4), "bot_rss_mb": 345.0, "pg_pss_mb": 142.0, "swap_mb": 100.0, "cpu_pct": 14.0, "tasks_count": 18, "errors_delta": 0, "warnings_delta": 1, "active_modules": []},
    ]
    analysis = build_metrics_hourly_and_anomalies(rows)
    assert len(analysis["hourly"]) == 1
    assert analysis["hourly"][0]["bot_rss_min"] == 340.0
    assert analysis["hourly"][0]["bot_rss_max"] == 380.0
    assert analysis["hourly"][0]["errors"] == 1

    all_events_text = " | ".join(ev for a in analysis["anomalies"] for ev in a["events"])
    assert "+40 МБ" in all_events_text
    assert "-35 МБ" in all_events_text
    assert "75.0%" in all_events_text
    assert "Ошибки в тике: 1" in all_events_text

    # Проверяем регистрацию глобальной задачи раз в 120с
    sched = MagicMock()
    jid = register_global_metrics_history_job(sched, db_engine)
    assert jid == "global_system_metrics_history"
    sched.add_job.assert_called_once()
    assert sched.add_job.call_args.kwargs["seconds"] == 120


@pytest.mark.asyncio
async def test_smart_snapshot_24h_black_box_http_and_noise_filter(db_engine, tmp_path):
    """Умный слепок 24ч: HTTP-сводка, Черный ящик 8-до/5-после с метриками, фильтр шума и отсутствие секретов."""
    await init_db(db_engine)
    now_utc = datetime.now(timezone.utc)

    # Точка метрик рядом со сбоем
    async with db_engine.begin() as conn:
        await conn.execute(
            SystemMetricsHistory.__table__.insert().values(
                recorded_at=now_utc - timedelta(minutes=5),
                vps_ram_mb=910.0,
                swap_mb=520.0,
                bot_rss_mb=361.0,
                pg_pss_mb=142.0,
                cpu_pct=14.2,
                bot_cpu_pct=3.1,
                tasks_count=24,
                sse_clients=1,
                active_accounts=3,
                errors_delta=1,
                warnings_delta=0,
                active_modules_json=json.dumps(["boss"]),
            )
        )

    log_file = tmp_path / "runtime.log"
    lines = []
    for i in range(10):
        t = (now_utc - timedelta(minutes=6, seconds=30 - i)).isoformat()
        lines.append(f"[{t}] [INFO] workers.boss_worker: Контекст перед сбоем шаг {i}")
    lines.append(f"[{ (now_utc - timedelta(minutes=5, seconds=50)).isoformat() }] [INFO] httpx: HTTP Request: POST https://example.com/api/boss/123/hit \"HTTP/2 200 OK\"")
    lines.append(f"[{ (now_utc - timedelta(minutes=5, seconds=49)).isoformat() }] [INFO] apscheduler.executors.default: Running job acc_1_boss")
    lines.append(f"[{ (now_utc - timedelta(minutes=5)).isoformat() }] [ERROR] workers.boss_worker: Ошибка удара по боссу Bearer secret_tok_999")
    for j in range(6):
        t = (now_utc - timedelta(minutes=4, seconds=50 - j)).isoformat()
        lines.append(f"[{t}] [INFO] workers.routine_worker: Контекст после сбоя шаг {j}")
    lines.append(f"[{ (now_utc - timedelta(minutes=3)).isoformat() }] [INFO] workers.routine_worker: [00:01 МСК] Туалетная бумага успешно собрана!")
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    md = await build_admin_diagnostic_snapshot_md(
        engine=db_engine,
        log_path=log_file,
    )

    assert "## 9. Системные логи" in md
    assert "## 10. Динамика ресурсов системы за 24ч" in md
    assert "## 11. Сводка HTTP-трафика за 24ч" in md
    assert "`POST /api/boss/{id}/hit`" in md
    assert "## 12. Черный ящик ошибок и предупреждений за 24ч" in md
    assert "Bot RSS=361 МБ, PG PSS=142 МБ, Swap=520 МБ, CPU=14.2%" in md
    assert "Контекст перед сбоем шаг 9" in md
    assert "Контекст после сбоя шаг 4" in md
    assert "## 13. Хронология значимых событий за 24ч" in md
    assert "Туалетная бумага успешно собрана!" in md
    assert "Running job acc_1_boss" not in md.split("## 13. Хронология значимых событий")[1]
    assert "secret_tok_999" not in md
    assert len(md.encode("utf-8")) <= 1_500_000
