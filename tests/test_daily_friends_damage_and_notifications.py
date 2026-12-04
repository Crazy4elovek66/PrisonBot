from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select

from bot.handlers import bot_context
from bot.notifier import dispatch_notification, should_send_telegram_for_notification
from core.config import MSK_TZ
from core.daily_stats import get_daily_friends_damage, record_daily_friends_damage
from core.database import cleanup_old_notifications, get_or_create_config, get_session, init_db
from core.models import Notification
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from web.app import app


@pytest.mark.asyncio
async def test_daily_friends_damage_per_account_delta_and_msk_reset():
    """Проверяет per-account учет суточного урона от друзей, дельту боя и сброс в 00:00 МСК."""
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        await ensure_test_account(engine, 1, nickname="Acc1")
        await ensure_test_account(engine, 2, nickname="Acc2")

        day1 = datetime(2026, 12, 3, 23, 50, tzinfo=MSK_TZ)
        day2 = datetime(2026, 12, 4, 0, 5, tzinfo=MSK_TZ)

        # Повторные опросы того же боя fight_A -> прибавляется только положительная дельта
        v1 = await record_daily_friends_damage(1, "fight_A", 1000, engine=engine, now_msk=day1)
        assert v1 == 1000
        v2 = await record_daily_friends_damage(1, "fight_A", 1000, engine=engine, now_msk=day1)
        assert v2 == 1000
        v3 = await record_daily_friends_damage(1, "fight_A", 1600, engine=engine, now_msk=day1)
        assert v3 == 1600

        # Второй аккаунт полностью изолирован
        v_acc2 = await record_daily_friends_damage(2, "fight_B", 500, engine=engine, now_msk=day1)
        assert v_acc2 == 500
        assert (await get_daily_friends_damage(1, engine=engine, now_msk=day1))["daily_friends_damage"] == 1600

        # Переход через полночь МСК: тот же бой fight_A не должен зачислить вчерашние 1600 повторно
        v_d2_same = await record_daily_friends_damage(1, "fight_A", 1600, engine=engine, now_msk=day2)
        assert v_d2_same == 0
        v_d2_more = await record_daily_friends_damage(1, "fight_A", 2000, engine=engine, now_msk=day2)
        assert v_d2_more == 400
        # Новый бой в день 2 прибавляет полный урон
        v_d2_new = await record_daily_friends_damage(1, "fight_C", 750, engine=engine, now_msk=day2)
        assert v_d2_new == 1150
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_notifications_48h_retention_and_api_state_daily_damage(monkeypatch):
    """Проверяет авточистку оповещений старше 48 часов, фильтр API и выдачу daily_friends_damage в /state."""
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        await ensure_test_account(engine, 1, nickname="Acc1")
        now_utc = datetime.utcnow()

        async with get_session(engine) as session:
            session.add(
                Notification(
                    account_id=1,
                    category="bosses",
                    title="Старое 49ч",
                    created_at=now_utc - timedelta(hours=49),
                )
            )
            session.add(
                Notification(
                    account_id=1,
                    category="bosses",
                    title="Свежее 47ч",
                    created_at=now_utc - timedelta(hours=47),
                )
            )
            await session.commit()

        await record_daily_friends_damage(1, "fight_state_1", 1245600, engine=engine)

        removed = await cleanup_old_notifications(engine, retention_hours=48)
        assert removed == 1

        async with get_session(engine) as session:
            titles = [n.title for n in (await session.execute(select(Notification))).scalars().all()]
            assert titles == ["Свежее 47ч"]

        monkeypatch.setattr("core.config.settings.WEB_ADMIN_TOKEN", "test_state_tok")
        bot_context.db_engine = engine
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_notifs = await client.get("/api/v1/notifications", headers={"X-Admin-Token": "test_state_tok"})
            assert r_notifs.status_code == 200
            items = r_notifs.json().get("notifications") or r_notifs.json().get("items") or []
            assert [i["title"] for i in items] == ["Свежее 47ч"]

            r_state = await client.get("/api/v1/state", headers={"X-Admin-Token": "test_state_tok"})
            assert r_state.status_code == 200
            assert r_state.json()["daily_friends_damage"] == 1245600
    finally:
        bot_context.db_engine = None
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_tg_notify_modules_filtering_per_account():
    """Проверяет главный тумблер и модульные фильтры TG-уведомлений в bot/notifier.py."""
    cfg_off = SimpleNamespace(tg_notifications_enabled=False, tg_notify_modules={"bosses": True, "events": True})
    assert should_send_telegram_for_notification(cfg_off, category="bosses") is False
    assert should_send_telegram_for_notification(cfg_off, category="other") is False

    cfg_partial = SimpleNamespace(tg_notifications_enabled=True, tg_notify_modules={"bosses": False, "events": True})
    assert should_send_telegram_for_notification(cfg_partial, category="bosses") is False
    assert should_send_telegram_for_notification(cfg_partial, category="other") is True

    mock_notifier = MagicMock()
    mock_notifier.notify = AsyncMock(return_value=True)

    res_blocked = await dispatch_notification(
        1,
        {"category": "bosses", "title": "Босс повержен"},
        notifier=mock_notifier,
        config=cfg_partial,
        tg_text="Босс повержен",
    )
    assert res_blocked["tg_sent"] is False
    mock_notifier.notify.assert_not_awaited()

    res_allowed = await dispatch_notification(
        1,
        {"category": "other", "title": "Новость игры"},
        notifier=mock_notifier,
        config=cfg_partial,
        tg_text="Новость игры",
    )
    assert res_allowed["tg_sent"] is True
    mock_notifier.notify.assert_awaited_once()


def test_client_ui_widgets_and_admin_strings_removed():
    """Проверяет наличие виджетов урона/TG-настроек и удаление технических подписей из client HTML."""
    html_text = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'id="home-daily-friends-damage"' in html_text
    assert 'id="boss-daily-friends-damage"' in html_text
    assert 'id="cfg-tg_notifications_enabled"' in html_text
    assert 'data-module="bosses"' in html_text
    assert 'data-module="events"' in html_text

    for forbidden in ("WEB_ADMIN_TOKEN", "Ключ доступа администратора", "SQLite", "Настройки (Мозг)"):
        assert forbidden not in html_text
