"""
Комплексное E2E-тестирование модуля Авто-комбо через честный in-memory симулятор
игрового сервера FakePrisonGameServer (httpx.MockTransport) поверх реальной PostgreSQL 18.7.
Ни одного реального HTTP-запроса на боевой сервер игры или Telegram не отправляется.
"""

from __future__ import annotations

import base64
import json as _json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from client.api.boss import BossAPI
from client.api.combo import COMBO_MELEE_KEYS, COMBO_WEAPON_COSTS, run_auto_combo_execution
from client.api.player import PlayerAPI
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from core.database import get_session, init_db
from core.db.combo_repo import (
    compute_combo_hash,
    current_msk_date,
    get_daily_combos,
    get_execution_by_session,
    get_today_combo_counts,
    save_auto_combo_settings,
    upsert_daily_combo,
)
from core.feature_flags import (
    invalidate_feature_flags_cache,
    save_feature_flags_config,
    set_feature_override,
)
from core.models import Account, BossPreset, BotConfig, SessionData
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from workers.boss_worker import BossWorker


def _make_mock_jwt(account_id: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
    exp_ts = int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp())
    pl = base64.urlsafe_b64encode(_json.dumps({"sub": str(account_id), "exp": exp_ts}).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{pl}.sig"
@dataclass
class SimAccountState:
    account_id: int
    rubles: int = 500
    paper: int = 100
    guild_id: Optional[int] = 10
    keys: Dict[str, int] = field(default_factory=lambda: {"4": 20, "7": 20})
    weapons: Dict[str, int] = field(default_factory=lambda: {"poison": 2, "gunshot": 2, "knife": 2})
    daily_wins: Dict[str, int] = field(default_factory=dict)
    wins: Dict[str, int] = field(default_factory=lambda: {"1": 1, "2": 1, "3": 1, "4": 1, "5": 1, "6": 1, "7": 1})
    melee_cooldowns: Dict[str, bool] = field(default_factory=dict)
    session: Optional[Dict[str, Any]] = None
    pending_claim: Optional[Dict[str, Any]] = None
    hit_log: List[Dict[str, Any]] = field(default_factory=list)
    buy_key_log: List[int] = field(default_factory=list)
    start_log: List[Dict[str, Any]] = field(default_factory=list)


class FakePrisonGameServer:
    """In-memory симулятор API игры Тюряга для многопользовательских E2E-тестов без реального трафика."""

    def __init__(self) -> None:
        self.accounts: Dict[int, SimAccountState] = {}
        self.secret_combos: Dict[Tuple[int, str], List[str]] = {}
        self.bosses_catalog: Dict[int, Dict[str, Any]] = {
            1: {"id": 1, "name": "Кирпич", "categoryId": 1, "dailyLimit": 7, "baseHp": 1000, "modes": {"pacansky": {"hp": 1000}, "blotnoy": {"hp": 3000}, "avtoritetny": {"hp": 6000}}},
            2: {"id": 2, "name": "Сизый", "categoryId": 1, "dailyLimit": 7, "baseHp": 2000, "modes": {"pacansky": {"hp": 2000}, "blotnoy": {"hp": 6000}, "avtoritetny": {"hp": 12000}}},
            3: {"id": 3, "name": "Махно", "categoryId": 1, "dailyLimit": 7, "baseHp": 3000, "requiredKeyBossId": 2, "requiredKeysCount": 1, "modes": {"pacansky": {"hp": 3000}, "blotnoy": {"hp": 9000}, "avtoritetny": {"hp": 18000}}},
            5: {"id": 5, "name": "Шайба", "categoryId": 1, "dailyLimit": 7, "baseHp": 5000, "modes": {"pacansky": {"hp": 5000}, "blotnoy": {"hp": 15000}, "avtoritetny": {"hp": 30000}}},
            8: {"id": 8, "name": "Хирург", "categoryId": 1, "dailyLimit": 7, "baseHp": 12000, "modes": {"pacansky": {"hp": 12000}, "blotnoy": {"hp": 36000}, "avtoritetny": {"hp": 72000}}},
        }
        self._seq = 100
        # Fault injection: callable(account_state, path, body, step_idx) -> Optional[Response | Exception]
        self.fault_hook: Optional[Callable[[SimAccountState, str, Dict[str, Any]], Any]] = None

    def register_account(self, account_id: int, **kwargs: Any) -> SimAccountState:
        st = SimAccountState(account_id=account_id, **kwargs)
        self.accounts[account_id] = st
        return st

    def kill_active_boss_by_friends(self, account_id: int) -> None:
        st = self.accounts[account_id]
        if st.session:
            st.session["currentHp"] = 0
            st.session["isCompleted"] = True
            st.pending_claim = {
                "claimId": f"cid_{st.session['sessionId']}",
                "bossId": st.session["bossId"],
                "victory": True,
            }

    def make_transport_handler(self, account_id: int) -> Callable[[httpx.Request], httpx.Response]:
        def _handler(request: httpx.Request) -> httpx.Response:
            st = self.accounts[account_id]
            path = request.url.path
            body: Dict[str, Any] = {}
            if request.content:
                try:
                    body = _json.loads(request.content.decode("utf-8"))
                except Exception:
                    body = {}

            if self.fault_hook is not None:
                injected = self.fault_hook(st, path, body)
                if isinstance(injected, Exception):
                    raise injected
                if isinstance(injected, httpx.Response):
                    return injected

            if path in ("/api/auth/refresh", "/api/auth/login"):
                return httpx.Response(
                    200,
                    json={"accessToken": _make_mock_jwt(account_id), "refreshToken": f"ref_e2e_{account_id}"},
                    request=request,
                )

            if path == "/api/player/init":
                return httpx.Response(
                    200,
                    json={
                        "userId": 10000 + account_id,
                        "guildId": st.guild_id,
                        "currencies": {"rubles": st.rubles, "paper": st.paper},
                        "playerStats": {"keys": dict(st.keys), "dailyWins": dict(st.daily_wins), "wins": dict(st.wins)},
                    },
                    request=request,
                )

            if path == "/api/boss/bootstrap":
                state_str = "idle"
                unclaimed = []
                if st.pending_claim:
                    state_str = "reward"
                    unclaimed = [dict(st.pending_claim)]
                elif st.session and not st.session.get("isCompleted"):
                    state_str = "active"
                combo_payload = None
                if st.session and st.session.get("comboMode"):
                    combo_payload = {
                        "comboMode": st.session["comboMode"],
                        "revealed": list(st.session.get("comboRevealed") or []),
                        "comboCompleted": bool(st.session.get("comboCompleted")),
                    }
                return httpx.Response(
                    200,
                    json={
                        "state": state_str,
                        "session": dict(st.session) if st.session else None,
                        "combo": combo_payload,
                        "unclaimedRewards": unclaimed,
                        "currencies": {"rubles": st.rubles, "paper": st.paper},
                        "playerStats": {"keys": dict(st.keys), "dailyWins": dict(st.daily_wins), "wins": dict(st.wins)},
                    },
                    request=request,
                )

            if path == "/api/boss/list":
                cat_id = int(request.url.params.get("categoryId") or 1)
                bs = [dict(b) for b in self.bosses_catalog.values() if int(b.get("categoryId") or 1) == cat_id]
                return httpx.Response(200, json={"bosses": bs}, request=request)

            if path == "/api/boss/weapons":
                return httpx.Response(
                    200,
                    json={
                        "equippedSlots": [{"type": w} for w in COMBO_MELEE_KEYS],
                        "inventory": dict(st.weapons),
                        "cooldowns": dict(st.melee_cooldowns),
                    },
                    request=request,
                )

            if path == "/api/boss/buy-keys":
                bid = int(body.get("bossId") or 0)
                spec = BossAPI.get_buyable_key_spec(bid)
                if not spec:
                    return httpx.Response(400, json={"success": False, "message": "Нельзя купить ключ"}, request=request)
                price = int(spec["price"])
                if st.rubles < price:
                    return httpx.Response(400, json={"success": False, "message": "Недостаточно рублей"}, request=request)
                st.rubles -= price
                kbid = str(spec["keyBossId"])
                st.keys[kbid] = int(st.keys.get(kbid) or 0) + 1
                st.buy_key_log.append(bid)
                return httpx.Response(200, json={"success": True}, request=request)

            if path == "/api/boss/start-attack":
                if st.pending_claim:
                    return httpx.Response(400, json={"success": False, "code": "PENDING_REWARD", "message": "Reward not claimed"}, request=request)
                if st.session and not st.session.get("isCompleted"):
                    return httpx.Response(400, json={"success": False, "message": "Session already active"}, request=request)
                bid = int(body.get("bossId") or 0)
                mode = str(body.get("mode") or "pacansky").lower()
                cmode = body.get("comboMode") or body.get("combo_mode")
                b_meta = self.bosses_catalog.get(bid) or {"id": bid, "name": f"Босс #{bid}", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}}
                req_kbid = b_meta.get("requiredKeyBossId")
                req_kcnt = int(b_meta.get("requiredKeysCount") or 0)
                if req_kbid and req_kcnt > 0:
                    have_k = int(st.keys.get(str(req_kbid)) or 0)
                    if have_k < req_kcnt:
                        return httpx.Response(400, json={"success": False, "message": "Не хватает ключей"}, request=request)
                    st.keys[str(req_kbid)] = have_k - req_kcnt

                self._seq += 1
                hp = int((b_meta.get("modes") or {}).get(mode, {}).get("hp") or b_meta.get("baseHp") or 1000)
                st.melee_cooldowns = {w: False for w in COMBO_MELEE_KEYS}
                st.session = {
                    "sessionId": f"sim_sess_{account_id}_{self._seq}",
                    "bossId": bid,
                    "title": b_meta.get("name"),
                    "mode": mode,
                    "comboMode": str(cmode).lower() if cmode else None,
                    "comboRevealed": [],
                    "comboCompleted": False,
                    "currentHp": hp,
                    "maxHp": hp,
                    "isCompleted": False,
                    "startedAt": datetime.now(timezone.utc).isoformat(),
                    "endsAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                }
                st.start_log.append({"bossId": bid, "mode": mode, "comboMode": cmode, "sessionId": st.session["sessionId"]})
                return httpx.Response(200, json={"success": True, "session": dict(st.session)}, request=request)

            if path == "/api/boss/restore-free-hit":
                w = str(body.get("weaponType") or "")
                canon = {"PunchChest": "punchChest", "KickBalls": "kickBalls", "PokeEyes": "pokeEyes", "KneeEar": "kneeEar"}.get(w, w)
                if st.rubles < 3:
                    return httpx.Response(400, json={"success": False, "message": "Недостаточно рублей"}, request=request)
                st.rubles -= 3
                st.melee_cooldowns[canon] = False
                return httpx.Response(200, json={"success": True}, request=request)

            if path == "/api/boss/use-weapon":
                weapon = str(body.get("weaponType") or body.get("weapon") or "")
                # Нормализуем PascalCase если пришел из старого метода
                canon = {"PunchChest": "punchChest", "KickBalls": "kickBalls", "PokeEyes": "pokeEyes", "KneeEar": "kneeEar"}.get(weapon, weapon)
                if not st.session or st.session.get("isCompleted"):
                    return httpx.Response(400, json={"success": False, "message": "Сессия не найдена или завершена"}, request=request)

                if canon in COMBO_MELEE_KEYS:
                    if st.melee_cooldowns.get(canon):
                        return httpx.Response(400, json={"success": False, "message": "Удар на перезарядке (cooldown)"}, request=request)
                    st.melee_cooldowns[canon] = True
                elif canon in COMBO_WEAPON_COSTS:
                    have_w = int(st.weapons.get(canon) or 0)
                    if have_w > 0:
                        st.weapons[canon] = have_w - 1
                    else:
                        cost = int(COMBO_WEAPON_COSTS[canon])
                        if st.rubles < cost:
                            return httpx.Response(400, json={"success": False, "message": "Недостаточно рублей"}, request=request)
                        st.rubles -= cost

                st.hit_log.append({"sessionId": st.session["sessionId"], "weapon": canon, "is_melee": canon in COMBO_MELEE_KEYS})

                # Проверка комбо-шага, если активен comboMode
                cmode = st.session.get("comboMode")
                if cmode and not st.session.get("comboCompleted") and (int(st.session["bossId"]), cmode) in self.secret_combos:
                    secret = self.secret_combos[(int(st.session["bossId"]), cmode)]
                    idx = len(st.session["comboRevealed"])
                    if idx < len(secret):
                        if canon == secret[idx]:
                            st.session["comboRevealed"].append(canon)
                            if len(st.session["comboRevealed"]) == len(secret):
                                st.session["comboCompleted"] = True
                        elif canon not in COMBO_MELEE_KEYS or canon in secret:
                            return httpx.Response(
                                400,
                                json={"success": False, "code": "combo_failed", "message": "Неверный удар, комбо сбито"},
                                request=request,
                            )

                dmg = 1200 if canon in COMBO_WEAPON_COSTS else 200
                st.session["currentHp"] = max(0, int(st.session["currentHp"]) - dmg)
                if st.session["currentHp"] <= 0:
                    st.session["isCompleted"] = True
                    st.pending_claim = {
                        "claimId": f"cid_{st.session['sessionId']}",
                        "bossId": st.session["bossId"],
                        "victory": True,
                    }
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "currentHp": st.session["currentHp"],
                        "isCompleted": st.session["isCompleted"],
                        "combo": {
                            "comboMode": cmode,
                            "revealed": list(st.session["comboRevealed"]),
                            "comboCompleted": st.session["comboCompleted"],
                        } if cmode else None,
                    },
                    request=request,
                )

            if path in ("/api/boss/claim", "/api/boss/claim-reward"):
                if not st.pending_claim:
                    return httpx.Response(400, json={"success": False, "message": "Нет награды"}, request=request)
                bid = str(st.pending_claim["bossId"])
                st.daily_wins[bid] = int(st.daily_wins.get(bid) or 0) + 1
                st.wins[bid] = int(st.wins.get(bid) or 0) + 1
                st.pending_claim = None
                st.session = None
                return httpx.Response(200, json={"success": True, "victory": True, "rewards": [{"currency": "cigarettes", "amount": 50}]}, request=request)

            if path == "/api/boss/friend-damage":
                return httpx.Response(200, json={"friends": []}, request=request)

            return httpx.Response(200, json={}, request=request)

        return _handler


async def _build_worker_with_server(
    engine: Any,
    server: FakePrisonGameServer,
    account_id: int,
    *,
    beta_enabled: bool = True,
) -> Tuple[BossWorker, httpx.AsyncClient]:
    await ensure_test_account(engine, account_id)
    async with get_session(engine) as session:
        acc = await session.get(Account, account_id)
        acc.owner_username = "crazy4elovek" if beta_enabled else "regular_user"
        session.add(
            SessionData(
                account_id=account_id,
                access_token=_make_mock_jwt(account_id),
                refresh_token=f"ref_e2e_{account_id}",
            )
        )
        await session.commit()

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(server.make_transport_handler(account_id)),
        base_url="https://oldprison-prod.luckygem.online",
    )
    auth = AuthProvider(account_id=account_id, http_client=client, db_engine=engine)
    http_cli = GameHttpClient(auth_provider=auth, custom_client=client, base_url="https://oldprison-prod.luckygem.online")
    b_api = BossAPI(http_client=http_cli)
    p_api = PlayerAPI(http_client=http_cli)
    worker = BossWorker(account_id=account_id, boss_api=b_api, player_api=p_api, db_engine=engine, enable_jitter=False)
    return worker, client


@pytest.mark.asyncio
async def test_e2e_scenario_1_night_reservation_before_solution():
    """Сценарий 1: Пока разгадки нет, автоатака закрывает ровно 4 победы на A (бронь 3 из 7) и уходит на B; квота 7/7 не трогает A."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    st = server.register_account(1, rubles=500)

    worker, client = await _build_worker_with_server(engine, server, 1, beta_enabled=True)
    try:
        # Босс A = Хирург (id=8, квота 3), Босс B = Сизый (id=2)
        await save_auto_combo_settings(
            engine,
            1,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 3}}]},
        )
        async with get_session(engine) as session:
            session.add(
                BotConfig(
                    account_id=1,
                    auto_boss_enabled=True,
                    boss_auto_melee=True,
                    boss_targets=[
                        {"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True},
                        {"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True},
                    ],
                )
            )
            await session.commit()

        # Прогоняем 5 полных циклов (призыв -> убийство -> сбор награды)
        for _ in range(5):
            worker.invalidate_bootstrap_cache()
            worker.api._bootstrap_cache = None
            worker.api._bootstrap_cache_ts = 0.0
            await worker.run_cycle()
            if st.session:
                server.kill_active_boss_by_friends(1)
                worker.invalidate_bootstrap_cache()
                worker.api._bootstrap_cache = None
                worker.api._bootstrap_cache_ts = 0.0
                await worker.run_cycle()

        assert st.daily_wins.get("8", 0) == 4  # ровно 4 победы, 3 в брони!
        assert st.daily_wins.get("2", 0) == 1  # 5-я атака ушла на Сизого

        # Квота 7/7 на Шайбу (id=5) -> ни автоатака, ни пресет ее не трогают
        await save_auto_combo_settings(
            engine,
            1,
            {"enabled": True, "targets": [{"boss_id": 5, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}}]},
        )
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == 1))).scalar_one()
            cfg.boss_targets = [{"bossId": 5, "mode": "pacansky", "limit": 7, "enabled": True}]
            await session.commit()
        st.start_log.clear()
        await worker.run_cycle()
        assert [x for x in st.start_log if x["bossId"] == 5] == []
    finally:
        await client.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_e2e_scenario_2_two_in_one_and_melee_double_lock():
    """Сценарий 2: Полный цикл 2-в-1 (режим blotnoy из автоатаки + Авто-комбо avtoritetny), двойной замок рукопашки и default avtoritetny."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    st = server.register_account(2, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
    secret_seq = ["punchChest", "poison", "knife"]
    server.secret_combos[(8, "avtoritetny")] = list(secret_seq)

    worker, client = await _build_worker_with_server(engine, server, 2, beta_enabled=True)
    try:
        today = current_msk_date()
        await upsert_daily_combo(
            engine,
            day_msk=today,
            boss_id=8,
            boss_name="Хирург",
            combo_mode="avtoritetny",
            sequence=secret_seq,
            rewards={},
            cost_rubles=22,
            cost_breakdown={},
            source="community",
        )
        await save_auto_combo_settings(
            engine,
            2,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 3}}]},
        )
        async with get_session(engine) as session:
            session.add(
                BotConfig(
                    account_id=2,
                    auto_boss_enabled=True,
                    boss_auto_melee=True,
                    boss_targets=[{"bossId": 8, "mode": "blotnoy", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        # Тик 1: призыв в blotnoy + запуск комбо (внутри боя 1 удар пойдет сразу, рукопашка молчит пока статус in_progress)
        await worker.run_cycle()
        assert len(st.start_log) == 1
        assert st.start_log[0]["bossId"] == 8
        assert st.start_log[0]["mode"] == "blotnoy"
        assert st.start_log[0]["comboMode"] == "avtoritetny"

        # Тик 2: комбо выполняется до done, только ПОСЛЕ этого на следующем тике рукопашка добивает свободные удары
        worker.invalidate_bootstrap_cache()
        worker.api._bootstrap_cache = None
        worker.api._bootstrap_cache_ts = 0.0
        await worker.run_cycle()
        assert [h["weapon"] for h in st.hit_log[:3]] == secret_seq
        assert st.session["comboCompleted"] is True

        worker.invalidate_bootstrap_cache()
        worker.api._bootstrap_cache = None
        worker.api._bootstrap_cache_ts = 0.0
        await worker.run_cycle()
        # После done рукопашка нанесла оставшиеся удары (kickBalls / pokeEyes / kneeEar)
        after_combo_hits = [h["weapon"] for h in st.hit_log[3:]]
        assert len(after_combo_hits) >= 1
        assert all(w in COMBO_MELEE_KEYS for w in after_combo_hits)

        # Завершение боя -> сбор награды -> done_today == 1
        server.kill_active_boss_by_friends(2)
        worker.invalidate_bootstrap_cache()
        worker.api._bootstrap_cache = None
        worker.api._bootstrap_cache_ts = 0.0
        await worker.run_cycle()
        counts = await get_today_combo_counts(engine, 2, date_msk=today)
        assert counts[(8, "avtoritetny")] in (1, 2)

        # Если босса нет ни в автоатаке, ни в пресете -> режим боя строго avtoritetny
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == 2))).scalar_one()
            cfg.boss_targets = []
            await session.commit()
        if st.session:
            server.kill_active_boss_by_friends(2)
        st.start_log.clear()
        worker.invalidate_bootstrap_cache()
        worker.api._bootstrap_cache = None
        worker.api._bootstrap_cache_ts = 0.0
        await worker.run_cycle()
        assert st.start_log[0]["mode"] == "avtoritetny"
    finally:
        await client.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_e2e_scenario_3_faults_429_and_both_timeouts():
    """Сценарий 3: HTTP 429 + Timeout (не дошел) + Timeout (дошел и засчитался) без лишней траты оружия."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    seq = ["punchChest", "poison", "gunshot", "knife"]
    server.secret_combos[(8, "avtoritetny")] = list(seq)
    today = current_msk_date()
    await upsert_daily_combo(
        engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
        sequence=seq, rewards={}, cost_rubles=27, cost_breakdown={}, source="community",
    )

    # 3a: HTTP 429 на шаге 1 (poison) -> повтор именно poison
    st_a = server.register_account(31, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
    w_a, c_a = await _build_worker_with_server(engine, server, 31, beta_enabled=True)
    try:
        hit_cnt_429 = 0

        def _hook_429(st: SimAccountState, path: str, body: Dict[str, Any]) -> Any:
            nonlocal hit_cnt_429
            if path == "/api/boss/use-weapon" and body.get("weaponType") == "poison":
                hit_cnt_429 += 1
                if hit_cnt_429 == 1:
                    return httpx.Response(429, json={"message": "Too many requests"})
            return None

        server.fault_hook = _hook_429
        await w_a.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        res_a = await run_auto_combo_execution(
            account_id=31, session_id=st_a.session["sessionId"], boss_id=8, boss_mode="avtoritetny",
            combo_mode="avtoritetny", boss_api=w_a.api, db_engine=engine, step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert res_a["status"] == "done"
        assert st_a.weapons == {"poison": 0, "gunshot": 0, "knife": 0}

        # 3b: TimeoutException (удар НЕ дошел) на шаге 1 (poison) -> сверка с сервером (revealed=1) -> повтор poison
        st_b = server.register_account(32, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
        w_b, c_b = await _build_worker_with_server(engine, server, 32, beta_enabled=True)
        to_b = 0

        def _hook_to_lost(st: SimAccountState, path: str, body: Dict[str, Any]) -> Any:
            nonlocal to_b
            if path == "/api/boss/use-weapon" and body.get("weaponType") == "poison":
                to_b += 1
                if to_b == 1:
                    return httpx.ReadTimeout("timeout_before_server")
            return None

        server.fault_hook = _hook_to_lost
        await w_b.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        res_b = await run_auto_combo_execution(
            account_id=32, session_id=st_b.session["sessionId"], boss_id=8, boss_mode="avtoritetny",
            combo_mode="avtoritetny", boss_api=w_b.api, db_engine=engine, step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert res_b["status"] == "done"
        assert st_b.weapons == {"poison": 0, "gunshot": 0, "knife": 0}
        await c_b.aclose()

        # 3c: TimeoutException (удар ДОШЕЛ и засчитался на сервере, ответ потерялся) на шаге 1 (poison)
        st_c = server.register_account(33, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
        w_c, c_c = await _build_worker_with_server(engine, server, 33, beta_enabled=True)
        to_c = 0

        def _hook_to_applied(st: SimAccountState, path: str, body: Dict[str, Any]) -> Any:
            nonlocal to_c
            if path == "/api/boss/use-weapon" and body.get("weaponType") == "poison":
                to_c += 1
                if to_c == 1:
                    # Эмулируем: сервер принял удар, списал 1 яд и добавил в revealed, но ответ оборвался
                    st.weapons["poison"] -= 1
                    st.session["comboRevealed"].append("poison")
                    st.hit_log.append({"sessionId": st.session["sessionId"], "weapon": "poison", "is_melee": False})
                    return httpx.ReadTimeout("response_lost_after_apply")
            return None

        server.fault_hook = _hook_to_applied
        await w_c.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        res_c = await run_auto_combo_execution(
            account_id=33, session_id=st_c.session["sessionId"], boss_id=8, boss_mode="avtoritetny",
            combo_mode="avtoritetny", boss_api=w_c.api, db_engine=engine, step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert res_c["status"] == "done"
        # Ровно 1 poison потрачен (повторно НЕ бил!)
        assert [h["weapon"] for h in st_c.hit_log] == seq
        assert st_c.weapons == {"poison": 0, "gunshot": 0, "knife": 0}
        await c_c.aclose()
    finally:
        server.fault_hook = None
        await c_a.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_e2e_scenario_4_collective_fuse_two_accounts():
    """Сценарий 4: X ловит брак на шаге N=1 -> U встает на paused_waiting_fix -> фикс с префиксом (done) и без (aborted)."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    server.secret_combos[(8, "avtoritetny")] = ["punchChest", "gunshot", "knife"]
    bad_seq = ["punchChest", "poison", "knife"]
    today = current_msk_date()

    await upsert_daily_combo(
        engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
        sequence=bad_seq, rewards={}, cost_rubles=22, cost_breakdown={}, source="community",
    )

    st_x = server.register_account(41, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
    st_u1 = server.register_account(42, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
    st_u2 = server.register_account(43, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
    w_x, c_x = await _build_worker_with_server(engine, server, 41, beta_enabled=True)
    w_u1, c_u1 = await _build_worker_with_server(engine, server, 42, beta_enabled=True)
    w_u2, c_u2 = await _build_worker_with_server(engine, server, 43, beta_enabled=True)

    try:
        # U1 и U2 уже успели сделать шаг 0 (punchChest) до того, как X дошел до шага 1 (poison)
        await w_u1.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        await w_u1.api.hit_boss("punchChest", count=1)
        from core.db.combo_repo import upsert_execution
        bad_hash = compute_combo_hash(bad_seq)
        await upsert_execution(
            engine, account_id=42, session_id=st_u1.session["sessionId"], date_msk=today,
            boss_id=8, boss_mode="avtoritetny", combo_mode="avtoritetny", combo_hash=bad_hash,
            status="in_progress", current_step=1, applied_steps=["punchChest"],
        )

        await w_u2.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        await w_u2.api.hit_boss("punchChest", count=1)
        await upsert_execution(
            engine, account_id=43, session_id=st_u2.session["sessionId"], date_msk=today,
            boss_id=8, boss_mode="avtoritetny", combo_mode="avtoritetny", combo_hash=bad_hash,
            status="in_progress", current_step=1, applied_steps=["punchChest"],
        )

        # X бьет с шага 0 -> падает на шаге 1 (poison) -> broken_at_step=1, knife НЕ тратится!
        await w_x.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        res_x = await run_auto_combo_execution(
            account_id=41, session_id=st_x.session["sessionId"], boss_id=8, boss_mode="avtoritetny",
            combo_mode="avtoritetny", boss_api=w_x.api, db_engine=engine, step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert res_x["status"] == "failed"
        assert res_x["broken_at_step"] == 1
        assert st_x.weapons["knife"] == 1

        # U1 проверяет статус -> встает на paused_waiting_fix, рукопашка молчит
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=42, boss_auto_melee=True, auto_boss_enabled=False))
            session.add(BotConfig(account_id=43, boss_auto_melee=True, auto_boss_enabled=False))
            await session.commit()
        res_u1_pause = await w_u1.run_cycle()
        assert res_u1_pause.get("auto_combo_locked") is True
        ex_u1 = await get_execution_by_session(engine, 42, st_u1.session["sessionId"])
        assert ex_u1["status"] == "paused_waiting_fix"

        # 4a: Приходит фикс с совпадающим префиксом (шаг 0 = punchChest) -> U1 продолжает с шага 1 и завершает комбо
        await upsert_daily_combo(
            engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
            sequence=["punchChest", "gunshot", "knife"], rewards={}, cost_rubles=9, cost_breakdown={},
            source="community", allow_overwrite_by_consensus=True,
        )
        await w_u1.run_cycle()
        ex_u1_done = await get_execution_by_session(engine, 42, st_u1.session["sessionId"])
        assert ex_u1_done["status"] == "done"
        assert st_u1.session["comboCompleted"] is True

        # 4b: Приходит фикс с другим префиксом (шаг 0 = kickBalls) -> U2 переходит в aborted без траты оружия
        await upsert_execution(
            engine, account_id=43, session_id=st_u2.session["sessionId"], status="paused_waiting_fix",
        )
        await upsert_daily_combo(
            engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
            sequence=["kickBalls", "gunshot", "knife"], rewards={}, cost_rubles=9, cost_breakdown={},
            source="community", allow_overwrite_by_consensus=True,
        )
        await w_u2.run_cycle()
        ex_u2_aborted = await get_execution_by_session(engine, 43, st_u2.session["sessionId"])
        assert ex_u2_aborted["status"] == "aborted"
        assert st_u2.weapons == {"poison": 1, "gunshot": 1, "knife": 1}
    finally:
        await c_x.aclose()
        await c_u1.aclose()
        await c_u2.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_e2e_scenario_5_early_boss_death_by_friends_mid_combo():
    """Сценарий 5: Досрочная смерть босса на шаге 2 из 5 НЕ помечает комбо бракованным, останавливает трату оружия и собирает награду."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    seq = ["punchChest", "kickBalls", "poison", "gunshot", "knife"]
    server.secret_combos[(8, "avtoritetny")] = list(seq)
    today = current_msk_date()
    await upsert_daily_combo(
        engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
        sequence=seq, rewards={}, cost_rubles=27, cost_breakdown={}, source="community",
    )

    st = server.register_account(51, rubles=500, weapons={"poison": 1, "gunshot": 1, "knife": 1})
    worker, client = await _build_worker_with_server(engine, server, 51, beta_enabled=True)
    try:
        poison_seen = 0

        def _kill_mid_combo(s: SimAccountState, path: str, body: Dict[str, Any]) -> Any:
            nonlocal poison_seen
            w_name = body.get("weaponType") or body.get("weapon")
            if path == "/api/boss/use-weapon" and w_name == "poison":
                poison_seen += 1
                if poison_seen == 1:
                    server.kill_active_boss_by_friends(51)
            return None

        server.fault_hook = _kill_mid_combo
        await worker.api.start_battle(8, mode="avtoritetny", combo_mode="avtoritetny")
        res = await run_auto_combo_execution(
            account_id=51, session_id=st.session["sessionId"], boss_id=8, boss_mode="avtoritetny",
            combo_mode="avtoritetny", boss_api=worker.api, db_engine=engine, step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert res["status"] == "aborted"
        # Шаги 3..4 (gunshot, knife) не отправлялись и оружие не потрачено
        assert st.weapons == {"poison": 1, "gunshot": 1, "knife": 1}
        # Комбинация в общей БД НЕ помечена как бракованная!
        rows = await get_daily_combos(engine, day_msk=today, boss_id=8, combo_mode="avtoritetny")
        assert rows[0]["broken_at_step"] is None

        # Воркер собирает награду за убитого босса
        server.fault_hook = None
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=51, auto_boss_enabled=False))
            await session.commit()
        w_res = await worker.run_cycle()
        assert w_res["rewards_claimed"] == 1
    finally:
        server.fault_hook = None
        await client.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_e2e_scenario_6_safety_guards_rubles_weapons_keys():
    """Сценарий 6: Ограничители max_rubles_per_combo, общий резерв рублей, allow_auto_buy_weapons=False, allow_auto_buy_keys=False."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    seq = ["punchChest", "poison", "knife"]  # стоимость missing weapons: 18 + 4 = 22 руб.
    today = current_msk_date()
    await upsert_daily_combo(
        engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
        sequence=seq, rewards={}, cost_rubles=22, cost_breakdown={}, source="community",
    )
    await upsert_daily_combo(
        engine, day_msk=today, boss_id=3, boss_name="Махно", combo_mode="avtoritetny",
        sequence=["punchChest"], rewards={}, cost_rubles=0, cost_breakdown={}, source="community",
    )

    st = server.register_account(61, rubles=100, keys={"2": 0}, weapons={"poison": 0, "gunshot": 0, "knife": 0})
    worker, client = await _build_worker_with_server(engine, server, 61, beta_enabled=True)
    try:
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=61, auto_boss_enabled=False, boss_auto_buy_min_rubles=90))
            await session.commit()

        # 6a: max_rubles_per_combo=10 < 22 -> не запускает
        await save_auto_combo_settings(
            engine, 61,
            {"enabled": True, "max_rubles_per_combo": 10, "allow_auto_buy_weapons": True, "targets": [{"boss_id": 8, "quotas": {"avtoritetny": 1}}]},
        )
        await worker.run_cycle()
        assert st.start_log == [] and st.rubles == 100

        # 6b: max_rubles_per_combo=50, но 100 - 22 = 78 < резерв 90 -> не запускает
        await save_auto_combo_settings(
            engine, 61,
            {"enabled": True, "max_rubles_per_combo": 50, "allow_auto_buy_weapons": True, "targets": [{"boss_id": 8, "quotas": {"avtoritetny": 1}}]},
        )
        await worker.run_cycle()
        assert st.start_log == [] and st.rubles == 100

        # 6c: allow_auto_buy_weapons=False при 0 оружия -> не запускает
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == 61))).scalar_one()
            cfg.boss_auto_buy_min_rubles = 0
            await session.commit()
        await save_auto_combo_settings(
            engine, 61,
            {"enabled": True, "allow_auto_buy_weapons": False, "targets": [{"boss_id": 8, "quotas": {"avtoritetny": 1}}]},
        )
        await worker.run_cycle()
        assert st.start_log == [] and st.rubles == 100

        # 6d: allow_auto_buy_keys=False при 0 ключей на Махно (id=3) -> ключ не покупает, бой не запускает
        await save_auto_combo_settings(
            engine, 61,
            {"enabled": True, "allow_auto_buy_keys": False, "targets": [{"boss_id": 3, "quotas": {"avtoritetny": 1}}]},
        )
        await worker.run_cycle()
        assert st.buy_key_log == [] and st.start_log == []
    finally:
        await client.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_e2e_scenario_7_beta_isolation_for_regular_account(monkeypatch):
    """Сценарий 7: Для не-бета аккаунта Z бронь и Авто-комбо не действуют, обычная автоатака и рукопашка работают штатно, API -> 403."""
    import web.routers.combo as combo_router

    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    server = FakePrisonGameServer()
    st = server.register_account(71, rubles=500)
    today = current_msk_date()
    await upsert_daily_combo(
        engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
        sequence=["punchChest"], rewards={}, cost_rubles=0, cost_breakdown={}, source="community",
    )

    worker, client = await _build_worker_with_server(engine, server, 71, beta_enabled=False)
    try:
        # В БД остались включенные настройки Авто-комбо (квота 7 на Хирурга)
        await save_auto_combo_settings(
            engine, 71, {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"avtoritetny": 7}}]}
        )
        async with get_session(engine) as session:
            session.add(
                BotConfig(
                    account_id=71,
                    auto_boss_enabled=True,
                    boss_auto_melee=True,
                    boss_targets=[{"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        await worker.run_cycle()
        # Запустилась обычная автоатака в pacansky БЕЗ comboMode и без брони!
        assert len(st.start_log) == 1
        assert st.start_log[0]["bossId"] == 8
        assert st.start_log[0]["mode"] == "pacansky"
        assert st.start_log[0]["comboMode"] is None
        assert len(st.hit_log) >= 1  # рукопашка работает штатно

        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        with pytest.raises(HTTPException) as exc:
            await combo_router.get_combo_auto_settings(account_id=71)
        assert exc.value.status_code == 403
    finally:
        await client.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)
