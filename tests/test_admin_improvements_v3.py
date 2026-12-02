from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from bot.handlers import bot_context
from core.admin_logs import admin_log_buffer
from core.config import settings
from core.database import get_session, init_db
from core.models import Account, ActionLog, BotConfig, Notification, TrackedCandidate
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from web.app import app


@pytest.mark.asyncio
async def test_admin_improvements_v3_all_endpoints(monkeypatch):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1, nickname="Кодер")
        await ensure_test_account(eng, 2, nickname="wick_mode")
        await ensure_test_account(eng, 3, nickname="ThirdUser")

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_admin_v3_token")
        bot_context.db_engine = eng

        async with get_session(eng) as session:
            # 1. TrackedCandidate: 5 записей (3 обогащенных с authority > 0, 2 необработанных)
            now_dt = datetime.utcnow()
            session.add_all([
                TrackedCandidate(user_id=101, nickname="C1", authority=5000, obshak_type="vor", enriched_at=now_dt, last_seen_at=now_dt),
                TrackedCandidate(user_id=102, nickname="C2", authority=1200, obshak_type="blat", enriched_at=now_dt, last_seen_at=now_dt),
                TrackedCandidate(user_id=103, nickname="C3", authority=300, obshak_type="pacan", enriched_at=now_dt, last_seen_at=now_dt),
                TrackedCandidate(user_id=104, nickname="C4", authority=0, obshak_type="unknown", last_seen_at=now_dt),
                TrackedCandidate(user_id=105, nickname="C5", authority=0, obshak_type="unknown", last_seen_at=now_dt),
            ])

            # 2. ActionLog: 14 разных action_type
            for idx in range(14):
                session.add(
                    ActionLog(
                        account_id=1,
                        action_type=f"custom_mod_action_{idx}",
                        endpoint="/api/test",
                        status_code=200 if idx % 3 != 0 else 400,
                        success=(idx % 3 != 0),
                    )
                )

            # 5. BotConfig StatusGuard для 2 из 3 аккаунтов
            session.add(BotConfig(account_id=1, status_guard_enabled=True, status_guard_text="Мысль 1"))
            session.add(BotConfig(account_id=2, status_guard_enabled=False, status_guard_text="Мысль 2"))
            session.add(BotConfig(account_id=3, status_guard_enabled=False, status_guard_text=""))

            # 6. Notifications для ленты действий пользователей
            session.add(Notification(account_id=1, category="business", title="Собрал прибыль", created_at=datetime(2026, 2, 11, 16, 1, 0)))
            session.add(Notification(account_id=2, category="bosses", title="Победа над боссом: Хирург (Блатной)", created_at=datetime(2026, 2, 11, 16, 0, 0)))
            await session.commit()

        # 4. Логи: 350 тестовых строк
        with admin_log_buffer._lock:
            admin_log_buffer._buffer.clear()
        import logging
        rec_logger = logging.getLogger("test.admin_v3")
        for i in range(350):
            rec = logging.LogRecord("test.admin_v3", logging.INFO, __file__, 1, f"log line #{i}", (), None)
            admin_log_buffer.emit(rec)

        headers = {"X-Admin-Token": "test_admin_v3_token"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Проверка 1: /overview -> global_candidates
            r_ov = await client.get("/api/v1/admin/overview", headers=headers)
            assert r_ov.status_code == 200
            gc = r_ov.json()["global_candidates"]
            assert gc["total_candidates"] == 5
            assert gc["enriched_candidates"] >= 3
            assert gc["with_authority"] == 3

            # Проверка 2: /stats -> все 14 типов без обрезки + by_module
            r_st = await client.get("/api/v1/admin/stats?range=24h", headers=headers)
            assert r_st.status_code == 200
            acts = r_st.json()["actions"]
            assert len(acts["by_action"]) == 14
            assert len(acts["by_module"]) >= 1

            # Проверка 3: /system -> host, obwakbot, other_services без cmdline
            r_sys = await client.get("/api/v1/admin/system", headers=headers)
            assert r_sys.status_code == 200
            sys_d = r_sys.json()
            assert "host" in sys_d and "cpu_cores" in sys_d["host"]
            assert "obwakbot" in sys_d and sys_d["obwakbot"]["pid"] > 0
            assert "other_services" in sys_d
            raw_sys_text = r_sys.text.lower()
            assert "cmdline" not in raw_sys_text

            # Проверка 4: /logs -> 200 по умолчанию и 350 при limit=1000
            r_logs_def = await client.get("/api/v1/admin/logs", headers=headers)
            assert r_logs_def.status_code == 200
            assert len(r_logs_def.json()["logs"]) == 200

            r_logs_max = await client.get("/api/v1/admin/logs?limit=1000", headers=headers)
            assert r_logs_max.status_code == 200
            assert len(r_logs_max.json()["logs"]) == 350

            # Проверка 5: /status-guard -> total_accounts=3, customized_accounts=2
            r_sg = await client.get("/api/v1/admin/status-guard", headers=headers)
            assert r_sg.status_code == 200
            sg_d = r_sg.json()
            assert sg_d["total_accounts"] == 3
            assert sg_d["customized_accounts"] == 2
            assert sg_d["enabled_accounts"] == 1

            # Проверка 6: /audit/user-actions -> 403 без токена, все пользователи и фильтр по account_id=2
            r_ua_unauth = await client.get("/api/v1/admin/audit/user-actions")
            assert r_ua_unauth.status_code == 403

            r_ua_all = await client.get("/api/v1/admin/audit/user-actions", headers=headers)
            assert r_ua_all.status_code == 200
            ua_items = r_ua_all.json()["items"]
            assert len(ua_items) == 2
            assert ua_items[0]["formatted_line"] == "Кодер: Собрал прибыль 19:01 11.02.2026"
            assert ua_items[1]["formatted_line"] == "wick_mode: Победа над боссом: Хирург (Блатной) 19:00 11.02.2026"

            r_ua_2 = await client.get("/api/v1/admin/audit/user-actions?account_id=2", headers=headers)
            assert r_ua_2.status_code == 200
            assert len(r_ua_2.json()["items"]) == 1
            assert r_ua_2.json()["items"][0]["account_id"] == 2

            # Проверка 7: favicon.svg отдается 200 OK
            r_fav = await client.get("/static/admin/favicon.svg")
            assert r_fav.status_code == 200
            assert "<rect" in r_fav.text and "<path" in r_fav.text
    finally:
        bot_context.db_engine = None
        await dispose_test_pg_engine(eng)


def test_admin_favicon_and_html_integration():
    root = Path(__file__).resolve().parent.parent
    fav = (root / "web" / "static" / "admin" / "favicon.svg").read_text(encoding="utf-8")
    assert "<svg" in fav and "<rect" in fav and "<path" in fav
    html = (root / "web" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    assert "static/admin/favicon.svg" in html
    assert "Общак Бот - Админ-панель" in html
    assert "audit-subpane-users" in html
    assert 'value="1000"' in html
