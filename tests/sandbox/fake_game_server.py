"""
Локальная переиспользуемая песочница игрового сервера Тюряга для E2E-тестов
на базе httpx.MockTransport без единого реального сетевого запроса.
"""

from __future__ import annotations

import base64
import fnmatch
import json as _json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from client.api.boss import BossAPI
from client.api.combo import COMBO_MELEE_KEYS, COMBO_WEAPON_COSTS


def make_mock_jwt(account_id: int) -> str:
    """Генерирует валидный по структуре mock-JWT с exp через 2 часа."""
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
    exp_ts = int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp())
    pl = base64.urlsafe_b64encode(_json.dumps({"sub": str(account_id), "exp": exp_ts}).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{pl}.sig"


@dataclass
class SandboxRequestRecord:
    """Запись перехваченного HTTP-запроса в песочнице."""

    method: str
    path: str
    account_id: int
    request_json: Dict[str, Any]
    status_code: int
    response_json: Any = None


@dataclass
class FakeAccountState:
    """Изолированное состояние одного игрового аккаунта внутри песочницы."""

    account_id: int
    user_id: Optional[int] = None
    rubles: int = 500
    cigarettes: int = 0
    sugar: int = 0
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
    extra: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.user_id is None:
            self.user_id = 10000 + int(self.account_id)


SimAccountState = FakeAccountState


class FakePrisonGameServer:
    """In-memory симулятор API игры Тюряга для многопользовательских E2E-тестов без реального трафика."""

    def __init__(self) -> None:
        self.accounts: Dict[int, FakeAccountState] = {}
        self.secret_combos: Dict[Tuple[int, str], List[str]] = {}
        self.combo_rewards: Dict[Tuple[int, str], Dict[str, Any]] = {}
        self.bosses_catalog: Dict[int, Dict[str, Any]] = {
            1: {"id": 1, "name": "Кирпич", "categoryId": 1, "dailyLimit": 7, "baseHp": 1000, "modes": {"pacansky": {"hp": 1000}, "blotnoy": {"hp": 3000}, "avtoritetny": {"hp": 6000}}},
            2: {"id": 2, "name": "Сизый", "categoryId": 1, "dailyLimit": 7, "baseHp": 2000, "modes": {"pacansky": {"hp": 2000}, "blotnoy": {"hp": 6000}, "avtoritetny": {"hp": 12000}}},
            3: {"id": 3, "name": "Махно", "categoryId": 1, "dailyLimit": 7, "baseHp": 3000, "requiredKeyBossId": 2, "requiredKeysCount": 1, "modes": {"pacansky": {"hp": 3000}, "blotnoy": {"hp": 9000}, "avtoritetny": {"hp": 18000}}},
            5: {"id": 5, "name": "Шайба", "categoryId": 1, "dailyLimit": 7, "baseHp": 5000, "modes": {"pacansky": {"hp": 5000}, "blotnoy": {"hp": 15000}, "avtoritetny": {"hp": 30000}}},
            8: {"id": 8, "name": "Хирург", "categoryId": 1, "dailyLimit": 7, "baseHp": 12000, "modes": {"pacansky": {"hp": 12000}, "blotnoy": {"hp": 36000}, "avtoritetny": {"hp": 72000}}},
        }
        self._seq = 100
        self.fault_hook: Optional[Callable[[FakeAccountState, str, Dict[str, Any]], Any]] = None
        self._custom_routes: List[Tuple[str, str, Callable[..., Any]]] = []
        self._fault_rules: List[Dict[str, Any]] = []
        self.requests: List[SandboxRequestRecord] = []

    def add_account(self, account_id: int, **kwargs: Any) -> FakeAccountState:
        """Регистрирует или заменяет аккаунт в песочнице."""
        st = FakeAccountState(account_id=account_id, **kwargs)
        self.accounts[account_id] = st
        return st

    def register_account(self, account_id: int, **kwargs: Any) -> FakeAccountState:
        """Синоним add_account для обратной совместимости."""
        return self.add_account(account_id, **kwargs)

    def get_account(self, account_id: int) -> FakeAccountState:
        """Возвращает состояние аккаунта по account_id."""
        if account_id not in self.accounts:
            raise KeyError(f"Account {account_id} is not registered in FakePrisonGameServer")
        return self.accounts[account_id]

    def register_route(
        self,
        method: str,
        path_pattern: str,
        handler: Callable[[FakeAccountState, httpx.Request, Dict[str, Any]], Any],
    ) -> None:
        """Регистрирует или переопределяет обработчик маршрута (поддерживает glob-шаблоны и '*' для метода)."""
        norm_method = str(method or "*").upper()
        for idx, (m, pat, _) in enumerate(self._custom_routes):
            if m == norm_method and pat == path_pattern:
                self._custom_routes[idx] = (norm_method, path_pattern, handler)
                return
        self._custom_routes.append((norm_method, path_pattern, handler))

    def inject_429(
        self,
        path: str,
        *,
        count: int = 1,
        account_id: Optional[int] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Инъецирует HTTP 429 Too Many Requests на указанный путь."""
        self._fault_rules.append({
            "kind": "response",
            "path": path,
            "account_id": account_id,
            "remaining": max(1, int(count)),
            "status_code": 429,
            "payload": payload or {"success": False, "message": "Too Many Requests"},
        })

    def inject_error(
        self,
        path: str,
        *,
        status_code: int = 400,
        payload: Optional[Dict[str, Any]] = None,
        count: int = 1,
        account_id: Optional[int] = None,
    ) -> None:
        """Инъецирует произвольную HTTP-ошибку на указанный путь."""
        self._fault_rules.append({
            "kind": "response",
            "path": path,
            "account_id": account_id,
            "remaining": max(1, int(count)),
            "status_code": int(status_code),
            "payload": payload if payload is not None else {"success": False, "message": "Injected error"},
        })

    def inject_timeout(
        self,
        path: str,
        *,
        applied_on_server: bool = False,
        count: int = 1,
        account_id: Optional[int] = None,
    ) -> None:
        """Инъецирует httpx.ReadTimeout: до обработки на сервере либо после применения эффекта на сервере."""
        self._fault_rules.append({
            "kind": "timeout",
            "path": path,
            "account_id": account_id,
            "remaining": max(1, int(count)),
            "applied_on_server": bool(applied_on_server),
        })

    def get_requests(
        self,
        *,
        path: Optional[str] = None,
        account_id: Optional[int] = None,
        method: Optional[str] = None,
    ) -> List[SandboxRequestRecord]:
        """Возвращает перехваченные запросы с опциональной фильтрацией."""
        out: List[SandboxRequestRecord] = []
        m_up = method.upper() if method else None
        for rec in self.requests:
            if path is not None and not fnmatch.fnmatch(rec.path, path):
                continue
            if account_id is not None and rec.account_id != account_id:
                continue
            if m_up is not None and rec.method != m_up:
                continue
            out.append(rec)
        return out

    def count_requests(
        self,
        *,
        path: Optional[str] = None,
        account_id: Optional[int] = None,
        method: Optional[str] = None,
    ) -> int:
        """Считает количество перехваченных запросов по фильтру."""
        return len(self.get_requests(path=path, account_id=account_id, method=method))

    def clear_requests(self) -> None:
        """Очищает журнал перехваченных запросов."""
        self.requests.clear()

    def kill_active_boss(self, account_id: int) -> None:
        """Досрочно завершает активный бой (например, босс добит друзьями) и создает pending_claim."""
        st = self.accounts[account_id]
        if st.session:
            st.session["currentHp"] = 0
            st.session["isCompleted"] = True
            st.pending_claim = {
                "claimId": f"cid_{st.session['sessionId']}",
                "bossId": st.session["bossId"],
                "victory": True,
            }

    def kill_active_boss_by_friends(self, account_id: int) -> None:
        """Синоним kill_active_boss для обратной совместимости."""
        self.kill_active_boss(account_id)

    def _pop_matching_fault(self, path: str, account_id: int) -> Optional[Dict[str, Any]]:
        for idx, rule in enumerate(self._fault_rules):
            if rule["account_id"] is not None and rule["account_id"] != account_id:
                continue
            if fnmatch.fnmatch(path, rule["path"]):
                rule["remaining"] -= 1
                matched = dict(rule)
                if rule["remaining"] <= 0:
                    self._fault_rules.pop(idx)
                return matched
        return None

    def _dispatch_builtin_or_custom(
        self,
        st: FakeAccountState,
        account_id: int,
        request: httpx.Request,
        path: str,
        body: Dict[str, Any],
    ) -> httpx.Response:
        req_method = request.method.upper()
        for r_method, r_pat, r_handler in reversed(self._custom_routes):
            if r_method in ("*", req_method) and fnmatch.fnmatch(path, r_pat):
                res = r_handler(st, request, body)
                if isinstance(res, httpx.Response):
                    return res
                return httpx.Response(200, json=res if res is not None else {}, request=request)

        if path in ("/api/auth/refresh", "/api/auth/login"):
            return httpx.Response(
                200,
                json={"accessToken": make_mock_jwt(account_id), "refreshToken": f"ref_e2e_{account_id}"},
                request=request,
            )

        if path in ("/api/player/init", "/api/player/me"):
            return httpx.Response(
                200,
                json={
                    "userId": st.user_id,
                    "guildId": st.guild_id,
                    "currencies": {
                        "rubles": st.rubles,
                        "cigarettes": st.cigarettes,
                        "sugar": st.sugar,
                        "paper": st.paper,
                    },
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
                    "currencies": {
                        "rubles": st.rubles,
                        "cigarettes": st.cigarettes,
                        "sugar": st.sugar,
                        "paper": st.paper,
                    },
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

            cmode = st.session.get("comboMode")
            combo_reward_payload: Optional[Dict[str, Any]] = None
            if cmode and not st.session.get("comboCompleted") and (int(st.session["bossId"]), cmode) in self.secret_combos:
                secret = self.secret_combos[(int(st.session["bossId"]), cmode)]
                idx = len(st.session["comboRevealed"])
                if idx < len(secret):
                    if canon == secret[idx]:
                        st.session["comboRevealed"].append(canon)
                        if len(st.session["comboRevealed"]) == len(secret):
                            st.session["comboCompleted"] = True
                            rw_spec = self.combo_rewards.get((int(st.session["bossId"]), cmode))
                            if isinstance(rw_spec, dict) and rw_spec:
                                combo_reward_payload = dict(rw_spec)
                                if rw_spec.get("cigarettes"):
                                    st.cigarettes += int(rw_spec["cigarettes"])
                                if rw_spec.get("rubles"):
                                    st.rubles += int(rw_spec["rubles"])
                                if rw_spec.get("sugar"):
                                    st.sugar += int(rw_spec["sugar"])
                                for wk in ("poison", "gunshot", "knife"):
                                    if rw_spec.get(wk):
                                        st.weapons[wk] = int(st.weapons.get(wk) or 0) + int(rw_spec[wk])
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
                    "comboReward": combo_reward_payload,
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

    def make_transport_handler(self, account_id: int) -> Callable[[httpx.Request], httpx.Response]:
        """Создает синхронный обработчик запросов для httpx.MockTransport."""

        def _handler(request: httpx.Request) -> httpx.Response:
            st = self.accounts[account_id]
            path = request.url.path
            method = request.method.upper()
            body: Dict[str, Any] = {}
            if request.content:
                try:
                    body = _json.loads(request.content.decode("utf-8"))
                except Exception:
                    body = {}

            def _record(resp: httpx.Response) -> httpx.Response:
                resp_json: Any = None
                try:
                    resp_json = _json.loads(resp.content.decode("utf-8")) if resp.content else None
                except Exception:
                    resp_json = None
                self.requests.append(
                    SandboxRequestRecord(
                        method=method,
                        path=path,
                        account_id=account_id,
                        request_json=dict(body) if isinstance(body, dict) else {},
                        status_code=int(resp.status_code),
                        response_json=resp_json,
                    )
                )
                return resp

            if self.fault_hook is not None:
                try:
                    injected = self.fault_hook(st, path, body)
                except Exception as exc:
                    self.requests.append(
                        SandboxRequestRecord(
                            method=method,
                            path=path,
                            account_id=account_id,
                            request_json=dict(body) if isinstance(body, dict) else {},
                            status_code=0,
                            response_json={"exception": type(exc).__name__},
                        )
                    )
                    raise
                if isinstance(injected, Exception):
                    self.requests.append(
                        SandboxRequestRecord(
                            method=method,
                            path=path,
                            account_id=account_id,
                            request_json=dict(body) if isinstance(body, dict) else {},
                            status_code=0,
                            response_json={"exception": type(injected).__name__},
                        )
                    )
                    raise injected
                if isinstance(injected, httpx.Response):
                    return _record(injected)

            fault = self._pop_matching_fault(path, account_id)
            if fault is not None:
                if fault["kind"] == "response":
                    return _record(httpx.Response(fault["status_code"], json=fault["payload"], request=request))
                if fault["kind"] == "timeout":
                    if fault.get("applied_on_server"):
                        resp_applied = self._dispatch_builtin_or_custom(st, account_id, request, path, body)
                        _record(resp_applied)
                    else:
                        self.requests.append(
                            SandboxRequestRecord(
                                method=method,
                                path=path,
                                account_id=account_id,
                                request_json=dict(body) if isinstance(body, dict) else {},
                                status_code=0,
                                response_json={"exception": "ReadTimeout", "applied_on_server": False},
                            )
                        )
                    raise httpx.ReadTimeout("Simulated timeout", request=request)

            resp = self._dispatch_builtin_or_custom(st, account_id, request, path, body)
            return _record(resp)

        return _handler

    def build_transport(self, account_id: int) -> httpx.MockTransport:
        """Создает httpx.MockTransport для указанного account_id."""
        return httpx.MockTransport(self.make_transport_handler(account_id))

    def create_http_client(
        self,
        account_id: int,
        *,
        base_url: str = "https://oldprison-prod.luckygem.online",
    ) -> httpx.AsyncClient:
        """Создает изолированный httpx.AsyncClient, подключенный к песочнице."""
        return httpx.AsyncClient(transport=self.build_transport(account_id), base_url=base_url)
