import re
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from client.api.katala import _parse_iso_utc_safe, is_free_game_available
from core.admin_logs import sanitize_log_message
from core.admin_snapshot import build_admin_diagnostic_snapshot_md
from core.db.engine import init_db
from core.db.social_repo import bulk_upsert_tracked_candidates, get_outreach_excluded_ids
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from workers.friend_outreach_worker import FriendOutreachWorker


@pytest_asyncio.fixture
async def db_engine():
    eng = await create_test_pg_engine()
    try:
        yield eng
    finally:
        await dispose_test_pg_engine(eng)


def test_sanitize_log_message_masks_telegram_bot_token():
    raw = "HTTP Request: POST https://api.telegram.org/bot123456789:AAFakeTokenValue1234567890abcdef/sendMessage"
    sanitized = sanitize_log_message(raw)
    assert "AAFakeTokenValue1234567890abcdef" not in sanitized
    assert "https://api.telegram.org/bot<REDACTED_TG_TOKEN>/sendMessage" in sanitized


@pytest.mark.asyncio
async def test_snapshot_section13_clean_and_section12_deduplicates_httpx_pair(db_engine, tmp_path):
    await init_db(db_engine)
    now_utc = datetime.now(timezone.utc)
    log_file = tmp_path / "runtime.log"

    t0 = now_utc - timedelta(minutes=3)
    lines = [
        f"[{t0.isoformat()}] [INFO] httpx: HTTP Request: POST https://api.telegram.org/bot987654321:BBFakeSecretTokenXYZ1234567890/sendMessage \"HTTP/2 200 OK\"",
        f"[{(t0 + timedelta(seconds=1)).isoformat()}] [INFO] apscheduler.scheduler: Adding job tentatively -- acc_1_boss",
        f"[{(t0 + timedelta(seconds=2)).isoformat()}] [INFO] apscheduler.scheduler: Added job \"Boss Worker\" to job store \"default\"",
        f"[{(t0 + timedelta(seconds=3)).isoformat()}] [INFO] workers.boss_worker: Активен бой с боссом! Оставшееся HP: 12000",
        f"[{(t0 + timedelta(seconds=4)).isoformat()}] [INFO] workers.boss_worker: Пропуск босса #12 (кулдаун)",
        f"[{(t0 + timedelta(seconds=5)).isoformat()}] [INFO] workers.boss_worker: === [Аккаунт 1] Цикл проверки боссов завершен ===",
        f"[{(t0 + timedelta(seconds=6)).isoformat()}] [INFO] workers.boss_worker: Босс повержен! Награда получена",
        f"[{(t0 + timedelta(seconds=7)).isoformat()}] [INFO] workers.routine_worker: Туалетная бумага успешно собрана!",
        f"[{(t0 + timedelta(seconds=10)).isoformat()}] [INFO] httpx: HTTP Request: POST https://example.com/api/friendship/send-request?uid=123 \"HTTP/2 400 Bad Request\"",
        f"[{(t0 + timedelta(seconds=11)).isoformat()}] [WARNING] client.http_client: API 400 на /api/friendship/send-request?uid=123: {{\"message\":\"У этого игрока уже максимальное количество друзей (5000).\"}}",
    ]
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    md = await build_admin_diagnostic_snapshot_md(engine=db_engine, log_path=log_file)

    assert not re.search(r"bot\d+:[A-Za-z0-9_-]{20,}", md)

    sec13 = md.split("## 13. Хронология значимых событий")[1]
    assert "Adding job tentatively" not in sec13
    assert "Added job" not in sec13
    assert "Активен бой с боссом! Оставшееся HP" not in sec13
    assert "Пропуск босса #" not in sec13
    assert "Цикл проверки боссов завершен" not in sec13
    assert "Босс повержен! Награда получена" in sec13
    assert "Туалетная бумага успешно собрана!" in sec13

    sec12 = md.split("## 12. Черный ящик ошибок и предупреждений за 24ч")[1].split("## 13.")[0]
    assert "#### Инцидент #1" in sec12
    assert "#### Инцидент #2" not in sec12
    assert "client.http_client" in sec12


def test_katala_date_parsing_variants_and_fail_closed():
    ref_now = datetime(2026, 12, 9, 17, 0, 0, tzinfo=timezone.utc)

    # Unix timestamp в секундах (> 24ч назад) и миллисекундах (< 24ч назад)
    old_sec = int((ref_now - timedelta(hours=30)).timestamp())
    recent_ms = int((ref_now - timedelta(hours=2)).timestamp() * 1000)
    assert _parse_iso_utc_safe(old_sec) is not None
    assert _parse_iso_utc_safe(str(recent_ms)) is not None

    ok_old, reason_old = is_free_game_available({"lastFreePlayTime": old_sec}, now_utc=ref_now)
    assert ok_old is True and reason_old == "ok_24h_elapsed"

    ok_rec, reason_rec = is_free_game_available({"lastFreePlayTime": recent_ms}, now_utc=ref_now)
    assert ok_rec is False and reason_rec.startswith("cooldown_24h_")

    # .NET DateTime.MinValue трактуется как «еще не играл» при price == 0
    ok_min, reason_min = is_free_game_available({"lastFreePlayTime": "0001-01-01T00:00:00Z"}, now_utc=ref_now)
    assert ok_min is True and reason_min == "ok_never_played_min_date"

    # Но Fail-Closed при платной цене
    ok_paid, reason_paid = is_free_game_available({"lastFreePlayTime": "0001-01-01T00:00:00Z", "price": 50}, now_utc=ref_now)
    assert ok_paid is False and "non_zero_cost" in reason_paid

    # Пробел и 3 цифры дробных секунд
    dt_space = _parse_iso_utc_safe("2026-12-08 10:00:00.123")
    assert dt_space == datetime(2026, 12, 8, 10, 0, 0, 123000, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_friend_outreach_excludes_target_with_5000_friends_limit(db_engine):
    await init_db(db_engine)
    await ensure_test_account(db_engine, account_id=13)

    await bulk_upsert_tracked_candidates(
        [
            {"userId": 6088314486, "nickname": "Переполненный", "totalDamage": 50000, "authority": 10000, "source": "weekly_top"},
            {"userId": 777000111, "nickname": "Доступный", "totalDamage": 45000, "authority": 9000, "source": "weekly_top"},
        ],
        source="weekly_top",
        engine=db_engine,
    )

    social_api = MagicMock()
    social_api.get_friends_summary = AsyncMock(return_value={"friends": [], "totalFriends": 0})
    social_api.send_friend_request = AsyncMock(
        side_effect=[
            {"success": False, "message": "У этого игрока уже максимальное количество друзей (5000)."},
            {"success": True},
        ]
    )

    worker = FriendOutreachWorker(
        account_id=13,
        social_api=social_api,
        db_engine=db_engine,
        enable_jitter=False,
    )

    from core.database import get_or_create_config, get_session
    async with get_session(db_engine) as s:
        cfg = await get_or_create_config(13, db_engine)
        cfg.is_paused = False
        cfg.auto_friend_outreach = True
        cfg.friend_outreach_daily_limit = 20
        cfg.friend_outreach_batch_limit = 10
        s.add(cfg)
        await s.commit()

    res1 = await worker.run_cycle(manual=True)
    assert res1["sent_count"] == 1
    assert social_api.send_friend_request.await_count == 2

    excluded = await get_outreach_excluded_ids(13, engine=db_engine)
    assert 6088314486 in excluded
    assert 777000111 in excluded

    social_api.send_friend_request.reset_mock()
    res2 = await worker.run_cycle(manual=True)
    assert res2["sent_count"] == 0
    social_api.send_friend_request.assert_not_awaited()
