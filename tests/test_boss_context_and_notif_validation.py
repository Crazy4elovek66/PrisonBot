from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from bot.notifier import TelegramNotifier
from client.api.boss import resolve_boss_battle_metadata
from core.config import settings
from core.database import get_or_create_config, get_session, init_db, validate_notification_payload
from core.drop_parser import DropParser
from core.models import Account, Notification
from web.app import app
from workers.boss_worker import BossWorker, format_boss_outcome_telegram_message
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


@pytest.mark.asyncio
async def test_boss_context_persists_across_worker_restart(tmp_path):
    db_path = tmp_path / "boss_restart.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000003", nickname="restart_tester"))
    await get_or_create_config(1, engine)

    # Worker #1 starts a fight with Циклоп (id=5 or catalog boss) and saves context to SQLite
    boss_api_1 = AsyncMock()
    player_api_1 = AsyncMock()
    w1 = BossWorker(account_id=1, boss_api=boss_api_1, player_api=player_api_1, db_engine=engine)
    started_iso = (datetime.now(timezone.utc) - timedelta(seconds=231)).isoformat()
    await w1._save_active_boss_context(
        boss_id=10,
        boss_key="cyclops",
        boss_name="Циклоп",
        mode="pacansky",
        session_id="sess_cyclops_1939",
        started_at=started_iso,
    )

    # Worker #2 is a brand new instance with empty in-memory state
    boss_api_2 = AsyncMock()
    boss_api_2.claim_reward = AsyncMock(return_value={
        "success": True,
        "rewards": {"sugar": 50, "authority": 100, "keys": 1},
    })
    player_api_2 = AsyncMock()
    w2 = BossWorker(account_id=1, boss_api=boss_api_2, player_api=player_api_2, db_engine=engine)

    # Simulate check-session returning claimId without bossName or startedAt
    persisted = await w2._load_active_boss_context()
    meta = resolve_boss_battle_metadata(
        session_payload={"sessionId": "sess_cyclops_1939", "canClaim": True},
        claim_payload={"success": True, "rewards": {"sugar": 50}},
        cached_context={},
        persisted_context=persisted,
    )
    assert meta["boss_name"] == "Циклоп"
    assert meta["mode"] == "pacansky"
    assert meta["mode_title"] == "Пацанский"
    assert meta["duration_seconds"] is not None and meta["duration_seconds"] >= 200
    assert meta["duration_formatted"] != "00:00:00"

    tg_msg = format_boss_outcome_telegram_message(
        victories=[{
            "boss_name": meta["boss_name"],
            "mode": meta["mode"],
            "rewards": [
                {"currency": "sugar", "label": "Сахар", "amount": 50},
                {"currency": "authority", "label": "Авторитет", "amount": 100},
                {"currency": "keys", "label": "Ключи", "amount": 1},
            ],
            "drops": [],
            "duration_sec": meta["duration_seconds"],
            "duration_formatted": meta["duration_formatted"],
        }],
        defeats=[],
    )
    assert "Циклоп (Пацанский)" in tg_msg
    assert "Бой продлился:" in tg_msg
    assert "00:00:00" not in tg_msg

    await dispose_test_pg_engine(engine)


def test_manual_boss_without_started_at_omits_zero_duration():
    meta = resolve_boss_battle_metadata(
        session_payload={"bossId": 2, "mode": "pacansky", "sessionId": "manual_1"},
        claim_payload={"success": True, "rewards": {"cigarettes": 100}},
        cached_context={},
        persisted_context={},
    )
    assert meta["boss_name"] == "Сизый"
    assert meta["duration_seconds"] is None
    assert meta["duration_formatted"] is None

    tg_msg = format_boss_outcome_telegram_message(
        victories=[{
            "boss_name": meta["boss_name"],
            "mode": meta["mode"],
            "rewards": [{"currency": "cigarettes", "label": "Папиросы", "amount": 100}],
            "drops": [],
            "duration_sec": meta["duration_seconds"],
            "duration_formatted": meta["duration_formatted"],
        }],
        defeats=[],
    )
    assert "Сизый (Пацанский)" in tg_msg
    assert "Бой продлился" not in tg_msg
    assert "00:00:00" not in tg_msg


@pytest.mark.asyncio
async def test_notification_validation_and_deduplication(tmp_path):
    db_path = tmp_path / "notif_gate.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000004", nickname="notif_tester"))

    # 1. Empty drops & empty title blocked
    assert validate_notification_payload("bosses", "Победа над боссом: Циклоп", "", drops=[], rewards=[])[0] is False
    assert validate_notification_payload("other", "   ", "text", drops=[], rewards=[])[0] is False
    assert validate_notification_payload("bosses", "Победа над боссом: Босс", "", drops=[], rewards=[{"currency": "sugar", "amount": 10}], meta={})[0] is False

    res_empty = await DropParser.save_notification(
        1,
        {"category": "bosses", "title": "Победа над боссом: Циклоп", "rewards": [], "drops": []},
        db_engine=engine,
    )
    assert res_empty is None

    # 2. TelegramNotifier blocks empty text & invalid drop payloads
    mock_bot = AsyncMock()
    notifier = TelegramNotifier(bot=mock_bot, admin_id=123456)
    assert await notifier.notify("   ") is False
    assert await notifier.notify_validated("bosses", "Победа над боссом: Циклоп", "Победа", drops=[], rewards=[]) is False
    mock_bot.send_message.assert_not_awaited()

    # 3. Valid notification saved once; duplicate signature within 90s is deduplicated
    valid_payload = {
        "category": "bosses",
        "title": "Победа над боссом: Циклоп (Пацанский)",
        "subtitle": "Босс повержен",
        "rewards": [{"currency": "sugar", "label": "Сахар", "amount": 50}],
        "drops": [],
        "meta_json": {"type": "boss_victory", "boss_id": 5, "boss_name": "Циклоп", "mode": "pacansky"},
        "event_key": "boss_claim_s1",
    }
    n1 = await DropParser.save_notification(1, valid_payload, db_engine=engine)
    assert n1 is not None
    # Same signature, different event_key within 90s -> deduplicated!
    valid_payload_dup = {**valid_payload, "event_key": "boss_claim_s1_dup"}
    n2 = await DropParser.save_notification(1, valid_payload_dup, db_engine=engine)
    assert n2.id == n1.id

    async with get_session(engine) as session:
        rows = (await session.execute(select(Notification))).scalars().all()
        assert len(rows) == 1

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_api_notifications_filters_empty_and_normalizes_legacy(tmp_path, monkeypatch):
    db_path = tmp_path / "notif_api.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000005", nickname="api_tester"))
        # Legacy empty record
        session.add(Notification(account_id=1, category="other", title="Уведомление", subtitle="", rewards=[], drops=[], meta_json={}))
        # Legacy broken boss record with boss_id=2 and 00:00:00
        session.add(Notification(
            account_id=1,
            category="bosses",
            title="Победа над боссом: Босс (Пацанский)",
            subtitle="Бой продлился: 00:00:00",
            rewards=[{"currency": "sugar", "label": "Сахар", "amount": 25}],
            drops=[],
            meta_json={"type": "boss_victory", "boss_id": 2, "duration_sec": 0, "duration_formatted": "00:00:00"},
        ))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_admin_token")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/v1/notifications", headers={"X-Admin-Token": "test_admin_token"})
            assert res.status_code == 200
            notifs = res.json()["notifications"]
            assert len(notifs) == 1
            assert notifs[0]["title"] == "Победа над боссом: Сизый (Пацанский)"
            assert notifs[0]["meta_json"]["duration_formatted"] is None
            assert notifs[0]["meta_json"]["duration_sec"] is None
            assert notifs[0]["subtitle"] is None or "00:00:00" not in notifs[0]["subtitle"]
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)
