import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from client.api.player import PlayerAPI
from core.config import settings
from core.database import get_or_create_config, get_session, init_db
from core.models import Account, FriendOutreachHistory
from telegram.combo_chat_scanner import parse_combo_message_with_reason
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.boss.melee import _MELEE_COOLDOWN_BY_ACCOUNT, _parse_melee_cooldown_from_message
from workers.boss_worker import BossWorker
from workers.friend_outreach_worker import FriendOutreachWorker
from workers.routine_worker import RoutineWorker


@pytest.mark.asyncio
async def test_buy_baul_stops_immediately_on_bad_request_and_handles_429():
    calls = 0

    class FakeHTTP:
        async def post(self, path, json=None):
            nonlocal calls
            calls += 1
            req = httpx.Request("POST", "https://test.local/api/bauls/buy")
            resp = httpx.Response(400, json={"success": False, "error": "bad_request"}, request=req)
            raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)

    api = PlayerAPI.__new__(PlayerAPI)
    api.http = FakeHTTP()

    with pytest.raises(httpx.HTTPStatusError):
        await api.buy_baul(baul_id=1, count=10)
    assert calls == 1

    # Soft JSON success=False stops immediately as well
    calls2 = 0

    class FakeHTTP2:
        async def post(self, path, json=None):
            nonlocal calls2
            calls2 += 1
            req = httpx.Request("POST", "https://test.local/api/bauls/buy")
            return httpx.Response(200, json={"success": False, "error": "bad_request"}, request=req)

    api.http = FakeHTTP2()
    res = await api.buy_baul(baul_id=1, count=5)
    assert res["bought"] == 0
    assert calls2 == 1


@pytest.mark.asyncio
async def test_daily_blocklist_circuit_breaker_ignores_transient_db_and_network_errors(caplog):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="+70000000001", nickname="Hero"))
            await session.commit()
        cfg = await get_or_create_config(1, eng)

        w = BossWorker(account_id=1, boss_api=MagicMock(), db_engine=eng, enable_jitter=False)

        # 1. DB error (OperationalError / ConnectionDoesNotExistError) must NOT blocklist
        db_exc = OperationalError("SELECT 1", {}, Exception("ConnectionDoesNotExistError: connection was closed"))
        with caplog.at_level(logging.WARNING):
            await w._record_daily_buy_block(cfg, 3, "avtoritetny", "db_error", exc=db_exc)
        bl = w._get_daily_buy_blocklist(cfg)
        assert "3:avtoritetny" not in bl["blocked"]

        # 2. Timeout / ConnectError must NOT blocklist
        net_exc = httpx.ConnectError("network down")
        await w._record_daily_buy_block(cfg, 3, "avtoritetny", "connect error", exc=net_exc)
        bl = w._get_daily_buy_blocklist(cfg)
        assert "3:avtoritetny" not in bl["blocked"]

        # 3. Business HTTP 400 rejection MUST blocklist
        req = httpx.Request("POST", "https://test.local/api/boss/buy-keys")
        biz_exc = httpx.HTTPStatusError("400", request=req, response=httpx.Response(400, text="Недостаточно рублей", request=req))
        await w._record_daily_buy_block(cfg, 3, "avtoritetny", "HTTP 400: Недостаточно рублей", exc=biz_exc)
        bl = w._get_daily_buy_blocklist(cfg)
        assert "3:avtoritetny" in bl["blocked"]
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_melee_server_cooldown_and_insufficient_weapon_stops_repeats():
    assert _parse_melee_cooldown_from_message("Перезарядка kneeear (осталось: 07:59:58)") == pytest.approx(7 * 3600 + 59 * 60 + 58)

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="+70000000001", nickname="Hero"))
            await session.commit()

        _MELEE_COOLDOWN_BY_ACCOUNT.clear()
        hit_calls = []

        async def fake_hit_boss(weapon, count=1):
            hit_calls.append(weapon)
            req = httpx.Request("POST", "https://test.local/api/boss/use-weapon")
            resp = httpx.Response(400, text="Перезарядка kneeear (осталось: 07:59:58)", request=req)
            raise httpx.HTTPStatusError("400", request=req, response=resp)

        from datetime import datetime, timezone
        now_iso = datetime.now(timezone.utc).isoformat()
        mock_api = MagicMock()
        mock_api.get_weapons = AsyncMock(
            return_value={
                "lastPunchChestTime": now_iso,
                "lastKickBallsTime": now_iso,
                "lastPokeEyesTime": now_iso,
            }
        )
        mock_api.hit_boss = fake_hit_boss

        w = BossWorker(account_id=1, boss_api=mock_api, db_engine=eng, enable_jitter=False)
        cfg = SimpleNamespace(boss_auto_melee=True, auto_boss_enabled=True, is_paused=False)
        bs = {"state": "active", "session": {"sessionId": "s_cd_1", "bossId": 1, "currentHp": 10000}}

        await w.trigger_auto_melee(bootstrap=bs, config=cfg)
        await w.trigger_auto_melee(bootstrap=bs, config=cfg)
        assert hit_calls == ["kneeEar"]  # 2nd cycle blocked by parsed server cooldown

        # При смене боя (s_cd_1 -> s_cd_2) старый КД сбрасывается, а повторный вызов внутри s_cd_2 снова блокируется новым КД
        bs2 = {"state": "active", "session": {"sessionId": "s_cd_2", "bossId": 2, "currentHp": 10000}}
        await w.trigger_auto_melee(bootstrap=bs2, config=cfg)
        assert hit_calls == ["kneeEar", "kneeEar"]
        await w.trigger_auto_melee(bootstrap=bs2, config=cfg)
        assert hit_calls == ["kneeEar", "kneeEar"]
    finally:
        _MELEE_COOLDOWN_BY_ACCOUNT.clear()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_routine_limit_and_outreach_already_sent_logs_info(caplog, monkeypatch):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="+70000000001", nickname="Hero", game_user_id=10))
            await session.commit()

        # 1. Routine limit_reached=True logs INFO, not ERROR
        req = httpx.Request("POST", "https://test.local/api/interaction/perform")
        resp_400 = httpx.Response(400, text="limit_reached", request=req)
        fake_social = MagicMock()
        fake_social.get_friends_list = AsyncMock(return_value={"friends": [{"id": 500}]})
        fake_social.perform_interaction = AsyncMock(
            side_effect=httpx.HTTPStatusError("400", request=req, response=resp_400)
        )

        fake_player = MagicMock()
        fake_player.get_me = AsyncMock(return_value={"id": 10})
        fake_player.init_player = AsyncMock(return_value={"user": {"id": 10}})
        rw = RoutineWorker(account_id=1, player_api=fake_player, social_api=fake_social, db_engine=eng, enable_jitter=False)
        cfg = SimpleNamespace(
            is_paused=False,
            auto_biceps=True,
            auto_balanda_spit=False,
            auto_yeast_throw=False,
            auto_biceps_pump=True,
            disabled_modules=[],
        )
        with caplog.at_level(logging.INFO, logger="workers.routine_worker"):
            monkeypatch.setattr(rw, "collect_interaction_targets", AsyncMock(return_value=[500]))
            await rw.process_auto_interactions(config=cfg, player_data={"userId": 10})
        assert not any(r.levelno >= logging.ERROR and "limit_reached=True" in r.message for r in caplog.records)
        assert any(r.levelno == logging.INFO and "limit_reached=True" in r.message for r in caplog.records)

        # 2. FriendOutreach HTTP 400 "Заявка уже отправлена, повторно нельзя" -> recorded as already_pending
        req_fr = httpx.Request("POST", "https://test.local/api/friendship/send")
        resp_fr = httpx.Response(400, text="Заявка уже отправлена, повторно нельзя", request=req_fr)
        fake_social_fr = MagicMock()
        fake_social_fr.get_friends_list = AsyncMock(return_value={"friends": []})
        fake_social_fr.send_friend_request = AsyncMock(
            side_effect=httpx.HTTPStatusError("400", request=req_fr, response=resp_fr)
        )
        from core.models import TrackedCandidate
        async with get_session(eng) as session:
            session.add(TrackedCandidate(user_id=777001, nickname="Target1", source="radar", total_damage=100, authority=100, score=10.0))
            await session.commit()
        cfg_fw = await get_or_create_config(1, eng)
        async with get_session(eng) as session:
            from sqlalchemy import update
            from core.models import BotConfig
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == 1)
                .values(auto_friends=True, is_paused=False)
            )
            await session.commit()

        fw = FriendOutreachWorker(account_id=1, social_api=fake_social_fr, player_api=MagicMock(), db_engine=eng, enable_jitter=False)
        monkeypatch.setattr("workers.friend_outreach_worker.count_outreach_sent_last_24h", AsyncMock(return_value=0))
        monkeypatch.setattr("workers.friend_outreach_worker.get_outreach_excluded_ids", AsyncMock(return_value=set()))
        with caplog.at_level(logging.INFO, logger="workers.friend_outreach_worker"):
            await fw.run_cycle(manual=True)

        async with get_session(eng) as session:
            from sqlalchemy import select
            hist = (
                await session.execute(
                    select(FriendOutreachHistory).where(FriendOutreachHistory.target_id == 777001)
                )
            ).scalar_one_or_none()
            assert hist is not None
            assert hist.status == "already_pending"
    finally:
        await dispose_test_pg_engine(eng)


def test_combo_chat_scanner_parses_all_real_formats_and_rejects_noise():
    from telegram.combo_chat_scanner import _parse_steps_from_lines, _split_inline_numbered_lines

    # 1. Incomplete message with trailing '12.' parses 11 steps cleanly without unknown_step
    msg_incomplete = "Пресс авто. 1.финка 2.глаз 3.грудь 4.ухо 5. Самапал 6.ухо 7.яд 8.пах 9. Самапал 10. Пах. 11.глаз 12."
    split_lines = _split_inline_numbered_lines(msg_incomplete)
    steps_11, reason_11, _ = _parse_steps_from_lines(split_lines)
    assert reason_11 is None and steps_11 is not None and len(steps_11) == 11
    assert steps_11[4] == "gunshot" and steps_11[8] == "gunshot"

    # 2. Full combo message with catalog-valid length (Хирург пац = 10 steps)
    msg_full = (
        "Хирург пац 1. Удар в пах 2. Тычок в глаза 3. Коленом в ухо 4. Финка 5. Удар в пах "
        "6. Тычок в глаза 7. Удар в грудь 8. Самапал 9. Яд 10. Удар в пах"
    )
    res, reason = parse_combo_message_with_reason(msg_full)
    assert res is not None, f"Failed to parse {msg_full!r}: reason={reason}"
    assert res["sequence"] == [
        "kickBalls", "pokeEyes", "kneeEar", "knife", "kickBalls",
        "pokeEyes", "punchChest", "gunshot", "poison", "kickBalls",
    ]

    # Check Бурят & Хирург inline step parsing without unknown_step
    for line_msg, exp_len in (
        ("Хирург авто 1. Удар в пах 2. Тычок в глаза 3. Коленом в ухо 4. Финка 5. Удар в пах 6. Тычок в глаза", 6),
        ("Бурят авто 1. Финка 2. Яд 3. Удар в пах 4. Самопал 5. Удар в пах 6. Яд 7. Удар в грудь 8. Финка", 8),
    ):
        s_steps, s_reason, _ = _parse_steps_from_lines(_split_inline_numbered_lines(line_msg))
        assert s_reason is None and s_steps is not None and len(s_steps) == exp_len

    # 3. Check question / noise still rejected
    res_q, reason_q = parse_combo_message_with_reason("Хирург авто 1. Удар в пах?")
    assert res_q is None and reason_q == "question"

    res_short, reason_short = parse_combo_message_with_reason("1. Финка\n2. Яд")
    assert res_short is None and reason_short == "too_short"


@pytest.mark.asyncio
async def test_drop_storage_empty_drops_logs_debug_not_warning(caplog):
    from core.drop_parser import DropParser

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        with caplog.at_level(logging.DEBUG, logger="core.drop_parser"):
            res = await DropParser.save_notification(
                1,
                {
                    "category": "fartovy",
                    "title": "Фартовый: бонус-игра «Козёл»!",
                    "subtitle": "Бонус активен",
                    "drops": [],
                    "rewards": [],
                },
                db_engine=eng,
            )
        assert res is None
        assert not any(r.levelno >= logging.WARNING and "empty_drops" in r.message for r in caplog.records)
        assert any(r.levelno == logging.DEBUG and "empty_drops" in r.message for r in caplog.records)
    finally:
        await dispose_test_pg_engine(eng)
