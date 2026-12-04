from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from bot.handlers import bot_context
from core.config import settings
from core.database import get_session, init_db
from core.models import AdminAuditLog
from core.ui_appearance import invalidate_ui_appearance_cache
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from web.app import app


@pytest.mark.asyncio
async def test_seasonal_appearance_api_rbac_audit_and_cache(monkeypatch):
    """Проверяет публичный GET /api/v1/ui/appearance, админские GET/POST /api/v1/admin/appearance и аудит."""
    invalidate_ui_appearance_cache()
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        await ensure_test_account(engine, 1, nickname="AdminAcc")
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "winter_test_token")
        bot_context.db_engine = engine

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. По умолчанию season == "none"
            r_pub0 = await client.get("/api/v1/ui/appearance")
            assert r_pub0.status_code == 200
            assert r_pub0.headers.get("cache-control") == "no-store"
            assert r_pub0.json() == {"season": "none", "winter_snow": True, "winter_garland": False}

            # 2. Без токена администратора -> 403
            r_unauth = await client.post("/api/v1/admin/appearance", json={"season": "winter"})
            assert r_unauth.status_code == 403

            # 3. Невалидное значение season -> 422
            r_bad = await client.post(
                "/api/v1/admin/appearance",
                headers={"X-Admin-Token": "winter_test_token"},
                json={"season": "invalid"},
            )
            assert r_bad.status_code == 422

            # 4. Включение зимней темы -> 200, кэш сброшен, аудит записан
            r_on = await client.post(
                "/api/v1/admin/appearance",
                headers={"X-Admin-Token": "winter_test_token"},
                json={"season": "winter"},
            )
            assert r_on.status_code == 200
            assert r_on.json()["season"] == "winter"

            r_adm_get = await client.get(
                "/api/v1/admin/appearance",
                headers={"X-Admin-Token": "winter_test_token"},
            )
            assert r_adm_get.status_code == 200
            assert r_adm_get.json()["season"] == "winter"

            r_pub1 = await client.get("/api/v1/ui/appearance")
            assert r_pub1.status_code == 200
            assert r_pub1.json()["season"] == "winter"

            async with get_session(engine) as session:
                logs = (
                    await session.execute(
                        select(AdminAuditLog).where(AdminAuditLog.action == "set_ui_appearance")
                    )
                ).scalars().all()
                assert len(logs) == 1
                assert logs[0].before_json["season"] == "none"
                assert logs[0].after_json["season"] == "winter"

            # 5. Выключение обратно в none
            r_off = await client.post(
                "/api/v1/admin/appearance",
                headers={"X-Admin-Token": "winter_test_token"},
                json={"season": "none"},
            )
            assert r_off.status_code == 200
            assert r_off.json()["season"] == "none"

            r_pub2 = await client.get("/api/v1/ui/appearance")
            assert r_pub2.status_code == 200
            assert r_pub2.json()["season"] == "none"
    finally:
        invalidate_ui_appearance_cache()
        bot_context.db_engine = None
        await dispose_test_pg_engine(engine)


def test_winter_theme_isolation_admin_only_toggle_and_snow_controller():
    """Проверяет изоляцию theme_winter.css, наличие тумблера только в /admin и логику snow-контроллера."""
    root = Path(__file__).resolve().parent.parent
    admin_html = (root / "web" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    client_html = (root / "web" / "static" / "index.html").read_text(encoding="utf-8")
    winter_css = (root / "web" / "static" / "theme_winter.css").read_text(encoding="utf-8")
    snow_js = (root / "web" / "static" / "js" / "seasonal_effects.js").read_text(encoding="utf-8")

    assert 'id="cfg-winter-season"' in admin_html
    assert 'id="admin-appearance-badge"' in admin_html
    assert "cfg-winter-season" not in client_html
    assert "seasonal-theme-toggle" not in client_html

    assert 'theme_winter.css?v=' in client_html
    assert 'js/seasonal_effects.js?v=' in client_html
    assert "overscroll-behavior-y: none" not in winter_css
    assert "overflow-x: clip;" in winter_css
    assert 'html[data-season="winter"]' in winter_css
    for selector_token in (".drawer", ".drawer-header", ".drawer-item", ".drawer-footer", "#btn-logout-token", ".cc-barbed-wire"):
        assert selector_token in winter_css

    assert "seasonal-snow-layer" in snow_js
    assert "winter-flake" in snow_js
    assert "requestAnimationFrame" not in snow_js
    assert "visibilitychange" in snow_js
    assert "prefers-reduced-motion: reduce" in snow_js
    assert "#seasonal-snow-layer" in winter_css
    assert "translate3d(" in winter_css
    assert "pointer-events: none;" in winter_css
    assert ".terms-modal-card" in winter_css
    assert ".thoughts-custom-input" in winter_css
