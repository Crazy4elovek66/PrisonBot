import logging
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from bot.handlers import bot_context
from core.admin_logs import admin_log_buffer
from core.admin_snapshot import format_http_error_short, sanitize_guard_reason
from core.config import MSK_TZ, settings
from core.database import get_session, init_db
from core.models import ActionLog, BotConfig, Notification, TrackedCandidate
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from web.app import app


def test_format_http_error_short_and_sanitize_legacy_mozilla_tail():
    req = httpx.Request("POST", "https://oldprison-prod.luckygem.online/api/boss/start-attack")
    resp = httpx.Response(400, json={"message": "Недостаточно ключей для призыва"}, request=req)
    exc = httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)

    short = format_http_error_short(exc)
    assert short == "HTTP 400: Недостаточно ключей для призыва"
    assert "developer.mozilla.org" not in short

    legacy = (
        "Client error '400 Bad Request' for url 'https://oldprison-prod.luckygem.online/api/boss/start-attack' "
        "For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/400"
    )
    cleaned = sanitize_guard_reason(legacy)
    assert "developer.mozilla.org" not in cleaned
    assert "HTTP 400 (/api/boss/start-attack)" in cleaned


@pytest.mark.asyncio
async def test_guards_clean_reasons_and_snapshot_export_with_zero_secret_leaks(monkeypatch):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1, nickname="Кодер")
        today_msk = datetime.now(MSK_TZ).strftime("%Y-%m-%d")

        legacy_err = (
            "Client error '400 Bad Request' for url 'https://oldprison-prod.luckygem.online/api/boss/start-attack' "
            "For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/400"
        )
        async with get_session(eng) as session:
            session.add(
                BotConfig(
                    account_id=1,
                    status_guard_enabled=True,
                    status_guard_text="Тест",
                    boss_buy_blocklist={
                        "date_msk": today_msk,
                        "blocked": {
                            "4:avtoritetny": {"reason": legacy_err, "at": "2026-12-02T17:00:00+03:00"}
                        },
                    },
                )
            )
            session.add(TrackedCandidate(user_id=501, nickname="Cand1", authority=1500, obshak_type="blat", enriched_at=datetime.utcnow()))
            session.add(ActionLog(account_id=1, action_type="boss_auto_summon", endpoint="/api/boss/start-attack", status_code=400, success=False, details={"error": legacy_err}))
            session.add(Notification(account_id=1, category="business", title="Собрал прибыль"))
            await session.commit()

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "super_secret_admin_tok_999")
        bot_context.db_engine = eng

        with admin_log_buffer._lock:
            admin_log_buffer._buffer.clear()
        lgr = logging.getLogger("test.snapshot.sec")
        rec1 = logging.LogRecord(
            "test.snapshot.sec",
            logging.INFO,
            __file__,
            1,
            "req with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.SECRET_PAYLOAD_ABC.SIG_XYZ and ?token=my_secret_123",
            (),
            None,
        )
        rec2 = logging.LogRecord(
            "test.snapshot.sec",
            logging.ERROR,
            __file__,
            2,
            "dsn=postgresql+asyncpg://postgres:db_pass_777@127.0.0.1:5432/prisonbot token=super_secret_admin_tok_999",
            (),
            None,
        )
        admin_log_buffer.emit(rec1)
        admin_log_buffer.emit(rec2)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Guards API
            r_g = await client.get("/api/v1/admin/guards", headers={"X-Admin-Token": "super_secret_admin_tok_999"})
            assert r_g.status_code == 200
            bl = next(g for g in r_g.json()["guards"] if g["key"] == "boss_buy_blocklist")
            item = bl["details"]["blocked_items"][0]
            assert item["mode_label"] == "Авторитетный"
            assert "developer.mozilla.org" not in item["reason"]
            assert "HTTP 400 (/api/boss/start-attack)" in item["reason"]

            # 2. Export Snapshot ACL
            r_403 = await client.get("/api/v1/admin/export/snapshot")
            assert r_403.status_code == 403

            # 3. Export Snapshot 200 OK & Zero Secret Leaks
            r_md = await client.get(
                "/api/v1/admin/export/snapshot?log_limit=1000",
                headers={"X-Admin-Token": "super_secret_admin_tok_999"},
            )
            assert r_md.status_code == 200
            assert "text/markdown" in r_md.headers.get("content-type", "")
            cd = r_md.headers.get("content-disposition", "")
            assert 'attachment; filename="obwakbot-snapshot-' in cd and cd.endswith('.md"')

            md = r_md.text
            for sec_hdr in (
                "## 1. Шапка слепка",
                "## 2. Система и Сервис",
                "## 3. Общая база игроков и аккаунты платформы",
                "## 4. Состояние модулей планировщика",
                "## 5. Предохранители (Guards / Circuit Breakers)",
                "## 6. Статистика действий (24ч) и последние ошибки",
                "## 7. Мысль персонажа (StatusGuard)",
                "## 8. Последние действия пользователей",
                "## 9. Системные логи",
            ):
                assert sec_hdr in md

            assert "SECRET_PAYLOAD_ABC" not in md
            assert "my_secret_123" not in md
            assert "db_pass_777" not in md
            assert "super_secret_admin_tok_999" not in md
            assert "<REDACTED>" in md
    finally:
        bot_context.db_engine = None
        await dispose_test_pg_engine(eng)


def test_admin_ui_has_snapshot_export_button():
    root = Path(__file__).resolve().parent.parent
    html = (root / "web" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    js = (root / "web" / "static" / "admin" / "admin.js").read_text(encoding="utf-8")
    assert 'id="btn-admin-export-snapshot"' in html
    assert "/api/v1/admin/export/snapshot?log_limit=1000" in js
    assert "mode_label" in js


@pytest.mark.asyncio
async def test_snapshot_status_guard_applied_never_exceeds_enabled():
    """Проверяет, что в разделе 7 слепка Применено в игре не превышает Включено."""
    from datetime import datetime
    from core.admin_snapshot import build_admin_diagnostic_snapshot_md
    from core.database import get_session, init_db
    from core.models import Account, BotConfig, SessionData
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine

    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        now_dt = datetime.utcnow()
        async with get_session(eng) as session:
            for aid in (1, 3, 5, 7):
                session.add(Account(id=aid, phone=f"tg:{aid}", nickname=f"Acc{aid}", status="active", is_active=True))
            await session.flush()
            for aid in (1, 3, 5, 7):
                session.add(SessionData(account_id=aid, access_token=f"tok{aid}"))
                session.add(BotConfig(
                    account_id=aid,
                    status_guard_enabled=(aid in (3, 5)),
                    status_guard_last_enforced_at=now_dt,
                ))
            await session.commit()

        md = await build_admin_diagnostic_snapshot_md(eng)
        assert "Включено: `2` | Применено в игре: `2`" in md
    finally:
        await dispose_test_pg_engine(eng)
