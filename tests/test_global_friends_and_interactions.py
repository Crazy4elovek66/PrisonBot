import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from core.database import (
    bulk_upsert_tracked_candidates,
    get_session,
    init_db,
    select_interaction_targets_for_account,
)
from core.models import Account, DailyInteractionTarget, TrackedCandidate
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


@pytest.mark.asyncio
async def test_bulk_upsert_tracked_candidates_dedup_and_preserve_enriched():
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1)
        await ensure_test_account(eng, 2)

        # Батч с дублями внутри одного вызова и обогащенными полями
        cnt1 = await bulk_upsert_tracked_candidates(
            [
                {"userId": 7001, "nickname": "VorHero", "authority": 50000, "level": 40, "vpiTier": "vor"},
                {"userId": 7001, "nickname": "VorHero", "authority": 0, "level": 0},
                {"userId": 7002, "nickname": "WeakOne", "authority": 350, "level": 5},
                {"userId": 0, "nickname": "InvalidZero"},
                {"userId": -5, "nickname": "InvalidNeg"},
            ],
            source="friends_harvest",
            engine=eng,
        )
        assert cnt1 == 2

        # Повторный батч от второго аккаунта с нулевым authority и unknown общаком не затирает обогащенные данные
        cnt2 = await bulk_upsert_tracked_candidates(
            [
                {"userId": 7001, "nickname": "", "authority": 0, "obshak_type": "unknown"},
                {"userId": 7003, "nickname": "NewFriend", "authority": 1200, "vpiTier": "blat"},
            ],
            source="friends_harvest",
            engine=eng,
        )
        assert cnt2 == 2

        async with get_session(eng) as session:
            rows = {
                r.user_id: r
                for r in (await session.execute(select(TrackedCandidate))).scalars().all()
            }
            assert set(rows.keys()) == {7001, 7002, 7003}
            assert rows[7001].authority == 50000
            assert rows[7001].obshak_type == "vor"
            assert rows[7001].has_obshak is True
            assert rows[7001].nickname == "VorHero"
            assert rows[7003].obshak_type == "blat"
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_social_worker_harvest_friends_multi_page_and_cooldown():
    from workers.social_worker import SocialWorker, _LAST_FRIENDS_HARVEST_AT

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1)
        await ensure_test_account(eng, 2)
        _LAST_FRIENDS_HARVEST_AT.clear()

        api1 = MagicMock()
        api1.get_friend_profiles = AsyncMock(
            side_effect=[
                [{"userId": 8001 + i, "nickname": f"F{i}", "authority": 100 + i} for i in range(100)],
                [{"userId": 8101, "nickname": "F100", "authority": 500}],
            ]
        )
        sw1 = SocialWorker(account_id=1, social_api=api1, db_engine=eng, enable_jitter=False)
        n1 = await sw1.harvest_friends_to_global_db(page_size=100)
        assert n1 == 101
        assert api1.get_friend_profiles.await_count == 2

        # Повторный вызов в пределах cooldown (6ч) не делает повторный обход
        n1_repeat = await sw1.harvest_friends_to_global_db(page_size=100)
        assert n1_repeat == 0
        assert api1.get_friend_profiles.await_count == 2

        # Второй аккаунт независимо пополняет ту же общую базу
        api2 = MagicMock()
        api2.get_friend_profiles = AsyncMock(
            return_value=[{"userId": 8201, "nickname": "Acc2Friend", "authority": 250}]
        )
        sw2 = SocialWorker(account_id=2, social_api=api2, db_engine=eng, enable_jitter=False)
        n2 = await sw2.harvest_friends_to_global_db(page_size=100)
        assert n2 == 1

        async with get_session(eng) as session:
            total = len((await session.execute(select(TrackedCandidate.user_id))).scalars().all())
            assert total == 102
    finally:
        _LAST_FRIENDS_HARVEST_AT.clear()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_select_interaction_targets_negative_authority_asc_and_isolation():
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1)
        await ensure_test_account(eng, 2)

        async with get_session(eng) as session:
            acc2 = await session.get(Account, 2)
            acc2.game_user_id = 9001
            session.add(acc2)
            await session.commit()

        await bulk_upsert_tracked_candidates(
            [
                {"userId": 9001, "nickname": "SelfAcc2", "authority": 100},
                {"userId": 9002, "nickname": "HighAuth", "authority": 50000},
                {"userId": 9003, "nickname": "MidLowAuth", "authority": 1200},
                {"userId": 9004, "nickname": "WeakestAuth", "authority": 350},
                {"userId": 9005, "nickname": "UnknownAuth", "authority": 0},
                {"userId": 9006, "nickname": "MidAuth", "authority": 8000},
            ],
            source="friends_harvest",
            engine=eng,
        )

        # Запишем в суточную историю для аккаунта #1 цель 9004 — это не должно мешать аккаунту #2
        async with get_session(eng) as session:
            from datetime import datetime, timedelta
            day_msk = (datetime.utcnow() + timedelta(hours=3)).strftime("%Y-%m-%d")
            session.add(
                DailyInteractionTarget(
                    account_id=1,
                    day_msk=day_msk,
                    action_group="negative",
                    target_id=9004,
                    action_type="Harknut",
                )
            )
            await session.commit()

        ordered_acc2 = await select_interaction_targets_for_account(
            2,
            action_type="Harknut",
            limit=20,
            negative=True,
            engine=eng,
        )
        # Ожидаем строго: 350 (9004), 1200 (9003), 8000 (9006), 50000 (9002), 0 (9005); 9001 (self) исключен
        assert ordered_acc2 == [9004, 9003, 9006, 9002, 9005]
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_routine_worker_uses_global_candidates_authority_asc_for_empty_friends():
    from workers.routine_worker import RoutineWorker

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 2)

        await bulk_upsert_tracked_candidates(
            [
                {"userId": 9101, "nickname": "Strong", "authority": 40000},
                {"userId": 9102, "nickname": "Weak", "authority": 200},
                {"userId": 9103, "nickname": "ZeroAuth", "authority": 0},
                {"userId": 9104, "nickname": "Mid", "authority": 1500},
            ],
            source="friends_harvest",
            engine=eng,
        )

        player_api = MagicMock()
        player_api.init_player = AsyncMock(return_value={"userId": 99999, "currencies": {}})

        social_api = MagicMock()
        social_api.get_all_friend_profiles = AsyncMock(return_value=[])
        performed: list[int] = []

        async def _perform(from_uid, to_uid, act_type):
            performed.append(int(to_uid))
            return {"success": True, "remaining": max(0, 4 - len(performed))}

        social_api.perform_interaction = AsyncMock(side_effect=_perform)

        cfg = SimpleNamespace(
            is_paused=False,
            sleep_mode_enabled=False,
            auto_biceps=False,
            auto_spit_balanda=True,
            auto_throw_yeast=False,
        )
        rw = RoutineWorker(
            account_id=2,
            player_api=player_api,
            social_api=social_api,
            db_engine=eng,
            enable_jitter=False,
        )
        res = await rw.process_auto_interactions(config=cfg, player_data={"userId": 99999})
        assert res["actions"]["Harknut"]["done"] == 4
        # Строго от слабого (200 -> 9102) к сильному (1500 -> 9104, 40000 -> 9101), неизвестный (0 -> 9103) последним
        assert performed == [9102, 9104, 9101, 9103]
    finally:
        await dispose_test_pg_engine(eng)


def test_mouth_clothing_znai_nashih_render_and_api_contract():
    root = Path(__file__).resolve().parent.parent
    cache = json.loads((root / "storage" / "tattoo_clothing_cache.json").read_text(encoding="utf-8"))
    znai_mouth = next(
        (c for c in (cache.get("clothing") or []) if int(c.get("id") or 0) == 80),
        None,
    )
    assert znai_mouth is not None
    assert int(znai_mouth["zone"]) == 3
    assert "Clotch/Zone3/2/" in znai_mouth["imageUrl"]

    fitting_js = (root / "web" / "static" / "js" / "fitting_room.js").read_text(encoding="utf-8")
    assert "mouthOffsets" in fitting_js
    assert "Clotch\\/Zone3\\/" in fitting_js

    # Проверяем в Node VM, что Zone 3 (Zone3/2/) грузится через loadAtlas с mouthOffsets[2],
    # скрывает базовый face.mouth на front, и не рисуется на back
    node_script = """
    const fs = require('fs');
    const code = fs.readFileSync('web/static/js/fitting_room.js', 'utf8');
    const startIdx = code.indexOf('const FITTING_CONFIG = {');
    const endIdx = code.indexOf('function getResolutionDensity');
    if (startIdx === -1 || endIdx === -1) throw new Error('FITTING_CONFIG not found');
    const cfgCode = code.slice(startIdx, endIdx).replace('const FITTING_CONFIG', 'global.FITTING_CONFIG');
    eval(cfgCode);
    if (!FITTING_CONFIG.mouthOffsets || !FITTING_CONFIG.mouthOffsets[2]) {
      throw new Error('mouthOffsets[2] missing');
    }
    if (FITTING_CONFIG.mouthOffsets[2].x !== -326 || FITTING_CONFIG.mouthOffsets[2].y !== -595) {
      throw new Error('unexpected mouthOffsets[2]: ' + JSON.stringify(FITTING_CONFIG.mouthOffsets[2]));
    }
    if (!code.includes('if (!zone3Rendered)') || !code.includes('loadAtlas(rawFolder, String(mouthId), "clothing")')) {
      throw new Error('Zone3 atlas rendering or mouth suppression missing');
    }
    console.log('ZONE3_MOUTH_CONTRACT_OK');
    """
    res = subprocess.run(["node"], input=node_script, capture_output=True, text=True, encoding="utf-8", cwd=str(root))
    assert res.returncode == 0, f"Node check failed: {res.stderr}"
    assert "ZONE3_MOUTH_CONTRACT_OK" in res.stdout
