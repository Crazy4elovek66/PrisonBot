import logging
import asyncio
import copy
import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple
import httpx
from core.config import MSK_TZ
from client.http_client import GameHttpClient

logger = logging.getLogger(__name__)


class AmbiguousPurchaseError(RuntimeError):
    """Исключение при неопределенном результате неидемпотентной покупки (таймаут, 5xx, обрыв соединения)."""

    def __init__(
        self,
        message: str,
        *,
        boss_id: Optional[int] = None,
        status_code: Optional[int] = None,
        cause: Optional[BaseException] = None,
    ) -> None:
        super().__init__(message)
        self.boss_id = boss_id
        self.status_code = status_code
        self.cause = cause
        self.status = "ambiguous"
        self.result_unknown = True

CATEGORY_NAMES = {
    1: "Беспредельщики",
    2: "Надзиратели",
    3: "Рецидивисты",
    4: "Засекречено",
}

_LIVE_BOSS_OVERLAY: Dict[int, Dict[str, Any]] = {}
_NOT_IN_GUILD_BUFF_UNTIL: Dict[int, float] = {}
_NOT_IN_GUILD_COOLDOWN_SEC = 2700.0


def is_account_not_in_guild(account_id: int) -> bool:
    """Проверяет, активен ли per-account TTL-кэш отсутствия бригады."""
    if not account_id:
        return False
    return _NOT_IN_GUILD_BUFF_UNTIL.get(int(account_id), 0.0) > time.monotonic()


def mark_account_not_in_guild(account_id: int, ttl_sec: float = _NOT_IN_GUILD_COOLDOWN_SEC) -> None:
    """Записывает per-account флаг отсутствия бригады в TTL-кэш (по умолчанию 45 мин)."""
    if not account_id:
        return
    _NOT_IN_GUILD_BUFF_UNTIL[int(account_id)] = time.monotonic() + max(60.0, float(ttl_sec))


def clear_account_not_in_guild(account_id: int) -> None:
    """Снимает per-account флаг отсутствия бригады при появлении guildId."""
    if not account_id:
        return
    _NOT_IN_GUILD_BUFF_UNTIL.pop(int(account_id), None)


def is_not_in_guild_error(err_or_msg: Any) -> bool:
    """Распознает ошибку сервера о том, что игрок не состоит в бригаде."""
    if err_or_msg is None:
        return False
    parts = [str(err_or_msg)]
    resp = getattr(err_or_msg, "response", None)
    if resp is not None:
        parts.append(str(getattr(resp, "text", "") or ""))
    low = " ".join(parts).lower()
    return any(
        tok in low
        for tok in (
            "not_in_guild",
            "нужно состоять в бригаде",
            "не состоите в бригаде",
            "не состоите",
            "только участникам бригады",
            "состоять в бригаде",
        )
    )


def is_brigade_boss_meta(boss_meta: Dict[str, Any], mode: Optional[str] = None) -> bool:
    """Определяет, требует ли босс (или выбранный режим) членства в бригаде."""
    if not isinstance(boss_meta, dict):
        return str(mode or "").strip().lower() == "brigade"
    mode_key = str(mode or "").strip().lower()
    if mode_key == "brigade":
        return True
    if boss_meta.get("isBrigade") or boss_meta.get("guildOnly") or boss_meta.get("requiresGuild"):
        return True
    if str(boss_meta.get("category") or "").strip().lower() in ("brigade", "guild", "бригада"):
        return True
    acc = boss_meta.get("access") if isinstance(boss_meta.get("access"), dict) else {}
    if acc.get("unavailableReason") == "not_in_guild":
        return True
    b_modes = [str(x).strip().lower() for x in (boss_meta.get("battleModes") or []) if x]
    raw_modes = [str(k).strip().lower() for k in (boss_meta.get("modes") or {}).keys()] if isinstance(boss_meta.get("modes"), dict) else []
    if b_modes == ["brigade"] or raw_modes == ["brigade"]:
        return True
    return False

BOSS_MODE_LABELS = {
    "pacansky": "Пацанский",
    "blotnoy": "Блатной",
    "avtoritetny": "Авторитетный",
    "vorovskoy": "Воровской",
    "odin": "В одного",
}

BOSS_MODE_MULTIPLIERS = {
    "pacansky": 1,
    "blotnoy": 3,
    "avtoritetny": 6,
    "vorovskoy": 12,
    "odin": 1,
}

VALID_BOSS_MODES = set(BOSS_MODE_LABELS.keys())

CATALOG_PATH = Path(__file__).resolve().parent.parent.parent / "storage" / "bosses_catalog.json"

# Правила склонения русского языка (соответствуют fS и bS из parsed_js/bundle.js)
NEED_DAY = ["Нужна", "Нужно", "Нужно"]
RUNS_DAY = ["дневная ходка", "дневные ходки", "дневных ходок"]
NEED_NIGHT = ["Нужен", "Нужно", "Нужно"]
RUNS_NIGHT = ["ночной бунт", "ночных бунта", "ночных бунтов"]


def decline_ru(count: int, forms: List[str]) -> str:
    """Склонение числительных русского языка (1 ходка, 2 ходки, 5 ходок)."""
    n = abs(int(count or 0))
    r = n % 100
    a = n % 10
    if 11 <= r <= 14:
        return forms[2]
    if a == 1:
        return forms[0]
    if 2 <= a <= 4:
        return forms[1]
    return forms[2]


def invalidate_boss_live_overlay() -> None:
    """Сбрасывает in-memory оверлей живых данных боссов при обновлении каталога."""
    _LIVE_BOSS_OVERLAY.clear()


_CURRENCY_LABELS_RU = {
    "cigarettes": "Папиросы",
    "sugar": "Сахар",
    "rubles": "Рубли",
    "paper": "Туалетка",
    "soap": "Мыло",
    "authority": "Авторитет",
    "keys": "Ключи",
    "sprats": "Шпроты",
    "gold": "Золото",
}


def _extract_global_reward_currencies(boss_data: Dict[str, Any], item: Dict[str, Any]) -> List[Dict[str, Any]]:
    gr = boss_data.get("globalReward") or item.get("globalReward")
    if not isinstance(gr, dict):
        return []
    out: List[Dict[str, Any]] = []
    if int(gr.get("authority") or 0) > 0:
        out.append({"currency": "authority", "label": "Авторитет", "amount": int(gr["authority"])})
    if int(gr.get("keys") or 0) > 0:
        out.append({"currency": "keys", "label": "Ключи", "amount": int(gr["keys"])})
    for c in gr.get("currencies") or []:
        if not isinstance(c, dict):
            continue
        c_type = str(c.get("type") or c.get("currency") or "").strip().lower()
        amt = int(c.get("amount") or 0)
        if c_type and amt > 0:
            out.append({
                "currency": c_type,
                "label": c.get("label") or _CURRENCY_LABELS_RU.get(c_type, c_type),
                "amount": amt,
            })
    return out


def _normalize_live_boss_modes(
    boss_data: Dict[str, Any],
    item: Dict[str, Any],
    base_hp: int,
    existing_modes: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    merged_modes: Dict[str, Any] = dict(existing_modes or {})
    global_cur = _extract_global_reward_currencies(boss_data, item)
    solo_set = boss_data.get("soloSetReward") or item.get("soloSetReward")

    raw_modes = (
        boss_data.get("modes")
        or boss_data.get("battleModes")
        or item.get("modes")
        or item.get("battleModes")
    )
    if isinstance(raw_modes, list):
        modes_dict: Dict[str, Any] = {}
        for m_key in raw_modes:
            mk = str(m_key or "").strip().lower()
            if mk:
                modes_dict[mk] = {"hp": int(base_hp * BOSS_MODE_MULTIPLIERS.get(mk, 1)) if base_hp > 0 else 0}
        raw_modes = modes_dict

    if isinstance(raw_modes, dict) and raw_modes:
        for mk, mv in raw_modes.items():
            mk_low = str(mk or "").strip().lower()
            if not mk_low or not isinstance(mv, dict):
                continue
            cur_m = dict(merged_modes.get(mk_low) or {})
            m_hp = int(mv.get("hp") or mv.get("maxHp") or 0)
            if m_hp > 0:
                cur_m["hp"] = m_hp
            elif base_hp > 0 and int(cur_m.get("hp") or 0) <= 0:
                cur_m["hp"] = int(base_hp * BOSS_MODE_MULTIPLIERS.get(mk_low, 1))
            if "isSolo" in mv:
                cur_m["isSolo"] = bool(mv["isSolo"])
            elif mk_low == "odin":
                cur_m["isSolo"] = True
            for fk in ("currencies", "items", "rewards", "access"):
                if fk in mv and mv[fk]:
                    cur_m[fk] = mv[fk]
            if isinstance(mv.get("rewards"), list) and mv["rewards"] and not cur_m.get("items"):
                norm_items = []
                norm_cur = list(cur_m.get("currencies") or [])
                for rw in mv["rewards"]:
                    if not isinstance(rw, dict):
                        continue
                    r_type = str(rw.get("type") or rw.get("kind") or "").lower()
                    if r_type in ("currency", "cigarettes", "sugar", "rubles", "paper", "soap", "authority", "sprats", "keys"):
                        c_code = str(rw.get("currency") or r_type).lower()
                        norm_cur.append({
                            "currency": c_code,
                            "label": rw.get("label") or rw.get("name") or _CURRENCY_LABELS_RU.get(c_code, c_code),
                            "amount": int(rw.get("amount") or 0),
                        })
                    else:
                        norm_items.append({
                            "kind": r_type or "item",
                            "id": rw.get("tattooId") or rw.get("clothingId") or rw.get("cameraId") or rw.get("id"),
                            "name": rw.get("name") or rw.get("title") or "Награда",
                            "previewUrl": rw.get("previewUrl") or rw.get("imageUrl") or "",
                        })
                if norm_items:
                    cur_m["items"] = norm_items
                if norm_cur:
                    cur_m["currencies"] = norm_cur
            if global_cur and not cur_m.get("currencies"):
                cur_m["currencies"] = list(global_cur)
            if mk_low == "odin" and isinstance(solo_set, dict) and solo_set.get("tattooId") and not cur_m.get("items"):
                cur_m["items"] = [{
                    "kind": "tattoo_pool",
                    "id": solo_set["tattooId"],
                    "name": solo_set.get("name") or f"Сет наколок #{solo_set['tattooId']}",
                    "isSoloReward": True,
                }]
            merged_modes[mk_low] = cur_m
    elif not merged_modes:
        for mk in ("pacansky", "blotnoy", "avtoritetny", "odin"):
            merged_modes[mk] = {
                "hp": int(base_hp * BOSS_MODE_MULTIPLIERS.get(mk, 1)) if base_hp > 0 else 0,
                "isSolo": mk == "odin",
                "currencies": list(global_cur),
                "items": (
                    [{
                        "kind": "tattoo_pool",
                        "id": solo_set["tattooId"],
                        "name": solo_set.get("name") or f"Сет наколок #{solo_set['tattooId']}",
                        "isSoloReward": True,
                    }]
                    if (mk == "odin" and isinstance(solo_set, dict) and solo_set.get("tattooId"))
                    else []
                ),
            }
    return merged_modes


def _load_bosses_catalog() -> List[Dict[str, Any]]:
    """Загружает полный эталонный каталог 58 боссов игры из storage/bosses_catalog.json (через единый RAM-кэш)."""
    from core.catalog_cache import get_bosses_catalog
    return get_bosses_catalog(CATALOG_PATH)


FALLBACK_BOSSES = _load_bosses_catalog()


class BossAPI:
    """
    Методы взаимодействия с боссами и боевой системой:
    - /api/boss/bootstrap (состояние активного боя, сессия, награды, статы)
    - /api/boss/weapons (инвентарь, время последних ударов, экипированные слоты)
    - /api/boss/use-weapon (нанесение удара оружием / рукопашной атакой)
    - /api/boss/claim (получение награды за поверженного босса)
    - /api/boss/friend-damage (получение урона друзей)
    """

    def __init__(self, http_client: GameHttpClient):
        self.http = http_client
        self._bootstrap_lock = asyncio.Lock()
        self._bootstrap_cache: Optional[Dict[str, Any]] = None
        self._bootstrap_cache_ts: float = 0.0
        self._bootstrap_ttl_sec: float = 4.0

    def invalidate_bootstrap_cache(self) -> None:
        """Сбрасывает короткий TTL-кэш /api/boss/bootstrap после мутаций боя."""
        self._bootstrap_cache = None
        self._bootstrap_cache_ts = 0.0

    async def get_bootstrap(self, force: bool = False) -> Dict[str, Any]:
        """Получение текущего состояния босса, сессии боя и наград (per-account single-flight + TTL)."""
        async with self._bootstrap_lock:
            now_m = time.monotonic()
            if (
                not force
                and self._bootstrap_cache is not None
                and (now_m - self._bootstrap_cache_ts) < self._bootstrap_ttl_sec
            ):
                return copy.deepcopy(self._bootstrap_cache)
            resp = await self.http.get("/api/boss/bootstrap")
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict):
                self._bootstrap_cache = copy.deepcopy(data)
                self._bootstrap_cache_ts = time.monotonic()
            return data

    async def get_weapons(self) -> Dict[str, Any]:
        """Получение состояния оружия, таймеров ударов и экипированных слотов."""
        resp = await self.http.get("/api/boss/weapons")
        resp.raise_for_status()
        return resp.json()

    async def hit_boss(self, weapon: str, count: int = 1, *, max_retries: int = 0) -> Dict[str, Any]:
        """
        Нанесение удара по боссу.
        :param weapon: Название оружия / рукопашной атаки (punchChest, kickBalls, pokeEyes, kneeEar)
        :param count: Количество атак (по умолчанию 1)
        :param max_retries: По умолчанию 0, т.к. удар неидемпотентен при таймауте ответа
        """
        payload = {"weapon": weapon, "count": count}
        resp = await self.http.post("/api/boss/use-weapon", json=payload, max_retries=max_retries)
        resp.raise_for_status()
        self.invalidate_bootstrap_cache()
        return resp.json()

    async def claim_reward(self, claim_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Сбор награды за победу над боссом.
        :param claim_id: Идентификатор конкретной награды (при наличии)
        """
        payload = {"claimId": claim_id} if claim_id else {}
        resp = await self.http.post("/api/boss/claim", json=payload)
        resp.raise_for_status()
        self.invalidate_bootstrap_cache()
        return resp.json()

    async def get_friend_damage(self) -> Dict[str, Any]:
        """Получение урона, нанесенного друзьями."""
        resp = await self.http.get("/api/boss/friend-damage")
        resp.raise_for_status()
        return resp.json()

    async def get_boss_list(self, category_id: int = 1) -> Dict[str, Any]:
        """Получение списка боссов выбранной категории."""
        resp = await self.http.get(f"/api/boss/list?categoryId={category_id}")
        resp.raise_for_status()
        return resp.json()

    async def get_all_bosses(self) -> List[Dict[str, Any]]:
        """
        Загрузка всех 58 боссов игры по всем трем категориям (1: Беспредельщики, 2: Надзиратели, 3: Рецидивисты).
        Использует эталонный каталог storage/bosses_catalog.json с реальным HP (без выдуманных множителей),
        опрашивает категории API игры для обновления живого статуса и возвращает точные контракты ключей.
        """
        # Базовый эталонный каталог всех боссов
        catalog = _load_bosses_catalog()
        bosses_by_id = {b["id"]: dict(b) for b in catalog}

        # Опрос API игры для живых данных сессий/наград
        categories = [1, 2, 3, 4]
        tasks = [self.get_boss_list(category_id=cid) for cid in categories]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for cid, res in zip(categories, results):
            if isinstance(res, Exception) or not isinstance(res, dict):
                continue
            raw_list = res.get("bosses") or res.get("items") or []
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                boss_data = item.get("boss") if isinstance(item.get("boss"), dict) else item
                b_id = boss_data.get("id") or boss_data.get("bossId")
                if not b_id:
                    continue

                if b_id in bosses_by_id:
                    target = bosses_by_id[b_id]
                    live_base_hp = int(boss_data.get("baseHp") or boss_data.get("hp") or 0)
                    if live_base_hp > 0:
                        target["baseHp"] = live_base_hp
                        target["hp"] = live_base_hp
                    target["modes"] = _normalize_live_boss_modes(
                        boss_data,
                        item,
                        live_base_hp or int(target.get("baseHp") or 0),
                        existing_modes=target.get("modes"),
                    )
                    if cid == 4 and int(target.get("baseHp") or 0) > 0:
                        _LIVE_BOSS_OVERLAY[int(b_id)] = {
                            "baseHp": int(target.get("baseHp") or 0),
                            "hp": int(target.get("hp") or target.get("baseHp") or 0),
                            "modes": dict(target.get("modes") or {}),
                        }
                    if isinstance(boss_data.get("battleModes"), list) and boss_data["battleModes"]:
                        target["battleModes"] = list(boss_data["battleModes"])
                    if "keysRequired" in boss_data:
                        kr = boss_data["keysRequired"] or {}
                        target["requiredKeyBossId"] = kr.get("bossId") if isinstance(kr, dict) else None
                        target["requiredKeyBossName"] = kr.get("bossName") if isinstance(kr, dict) else None
                        target["requiredKeysCount"] = int(kr.get("count", 0) or 0) if isinstance(kr, dict) else 0
                        target["keyLabel"] = f"от {kr.get('bossName')}" if (isinstance(kr, dict) and kr.get("bossName")) else "Без ключей"
                    if "dailyLimit" in item and item["dailyLimit"] is not None:
                        target["dailyLimit"] = int(item["dailyLimit"])
                    elif "dailyLimit" in boss_data and boss_data["dailyLimit"] is not None:
                        target["dailyLimit"] = int(boss_data["dailyLimit"])
                    if "dailyWins" in item and item["dailyWins"] is not None:
                        target["dailyWins"] = int(item["dailyWins"])
                    elif "dailyWins" in boss_data and boss_data["dailyWins"] is not None:
                        target["dailyWins"] = int(boss_data["dailyWins"])
                    # Извлечение объекта access (из item или boss_data)
                    acc_obj = item.get("access") or boss_data.get("access")
                    if acc_obj:
                        target["access"] = acc_obj
                    if isinstance(acc_obj, dict) and acc_obj.get("available") is True:
                        target["isLocked"] = False
                        target["unlockReason"] = None
                    elif isinstance(acc_obj, dict) and acc_obj.get("available") is False:
                        target["isLocked"] = True
                        if acc_obj.get("message") or acc_obj.get("unavailableReason"):
                            target["unlockReason"] = str(acc_obj.get("message") or acc_obj.get("unavailableReason"))
                    elif "isLocked" in boss_data:
                        target["isLocked"] = bool(boss_data["isLocked"])
                        if not target["isLocked"]:
                            target["unlockReason"] = None
                    elif "locked" in boss_data:
                        target["isLocked"] = bool(boss_data["locked"])
                        if not target["isLocked"]:
                            target["unlockReason"] = None
                    elif "available" in boss_data:
                        target["isLocked"] = not bool(boss_data["available"])
                        if not target["isLocked"]:
                            target["unlockReason"] = None
                    if "unlockReason" in boss_data and boss_data["unlockReason"] and target.get("isLocked"):
                        target["unlockReason"] = str(boss_data["unlockReason"])
                    if "cooldownSeconds" in boss_data:
                        target["cooldownSeconds"] = int(boss_data["cooldownSeconds"] or 0)
                    else:
                        target["cooldownSeconds"] = 0
                    if isinstance(boss_data.get("combos"), dict):
                        target["combos"] = boss_data["combos"]
                    elif isinstance(item.get("combos"), dict):
                        target["combos"] = item["combos"]
                    if isinstance(target.get("combos"), dict):
                        target["comboModes"] = target["combos"]
                    if isinstance(boss_data.get("rewardSets"), list):
                        target["rewardSets"] = boss_data["rewardSets"]
                    elif isinstance(item.get("rewardSets"), list):
                        target["rewardSets"] = item["rewardSets"]
                else:
                    base_hp = int(boss_data.get("hp") or boss_data.get("baseHp") or 0)
                    kr = boss_data.get("keysRequired") or {}
                    acc_obj = item.get("access") or boss_data.get("access")
                    parsed_modes = _normalize_live_boss_modes(boss_data, item, base_hp)
                    live_combos = boss_data.get("combos") if isinstance(boss_data.get("combos"), dict) else (item.get("combos") if isinstance(item.get("combos"), dict) else None)
                    bosses_by_id[b_id] = {
                        "id": b_id,
                        "name": boss_data.get("name") or boss_data.get("title") or f"Босс #{b_id}",
                        "title": boss_data.get("title") or boss_data.get("name") or f"Босс #{b_id}",
                        "categoryId": cid,
                        "categoryName": CATEGORY_NAMES.get(cid, "Прочие"),
                        "baseHp": base_hp,
                        "hp": base_hp,
                        "modes": parsed_modes,
                        "combos": live_combos,
                        "comboModes": live_combos,
                        "rewardSets": boss_data.get("rewardSets") if isinstance(boss_data.get("rewardSets"), list) else (item.get("rewardSets") if isinstance(item.get("rewardSets"), list) else None),
                        "requiredKeyBossId": kr.get("bossId"),
                        "requiredKeyBossName": kr.get("bossName"),
                        "requiredKeysCount": kr.get("count", 0),
                        "keyLabel": f"от {kr.get('bossName')}" if kr.get("bossName") else "Без ключей",
                        "dailyLimit": 7,
                        "access": acc_obj,
                        "isLocked": bool(boss_data.get("isLocked") or boss_data.get("locked") or (boss_data.get("available") is False)),
                        "unlockReason": boss_data.get("unlockReason"),
                        "cooldownSeconds": int(boss_data.get("cooldownSeconds") or 0),
                    }

        for ov_id, ov_data in _LIVE_BOSS_OVERLAY.items():
            if ov_id in bosses_by_id:
                tgt = bosses_by_id[ov_id]
                if int(tgt.get("baseHp") or 0) <= 0 and int(ov_data.get("baseHp") or 0) > 0:
                    tgt["baseHp"] = ov_data["baseHp"]
                    tgt["hp"] = ov_data["hp"]
                if isinstance(ov_data.get("modes"), dict) and ov_data["modes"]:
                    tgt["modes"] = dict(ov_data["modes"])

        all_bosses = list(bosses_by_id.values())
        all_bosses.sort(key=lambda x: (x.get("categoryId", 1), x.get("sortOrder", 999), x.get("id", 0)))
        return all_bosses

    @staticmethod
    def evaluate_bosses_availability(
        bosses: List[Dict[str, Any]],
        bootstrap: Optional[Dict[str, Any]] = None,
        prisons_data: Optional[Any] = None,
        player_init: Optional[Dict[str, Any]] = None,
        arrivals_data: Optional[Dict[str, Any]] = None,
        guild_status: Optional[Dict[str, Any]] = None,
        account_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Точная серверная оценка доступности и блокировок для всех 58 боссов игры и каждого режима боя.
        Проверяет по приоритету:
        1. Серверный запрет (access.available === false, unavailableReason);
        2. Требования по дневным ходкам и ночным бунтам (с реальным прогрессом X из Y и склонением);
        3. Требование победы над предыдущим боссом (requiredBossId);
        4. Ивентовые окна прихода (arrivals: Тротил, Гастролёр, Конвой, Воркута);
        5. Нехватка ключей (requiredKeyBossId / requiredKeysCount против инвентаря игрока);
        6. Кулдауны (cooldownSeconds > 0) и суточные лимиты (dailyWins >= dailyLimit);
        7. Раздельный статус каждого режима боя (modesAccess).
        """
        bootstrap = bootstrap or {}
        player_init = player_init or {}

        # 1. Построение карты прогресса тюрем
        prisons_map: Dict[int, Dict[str, Any]] = {}
        raw_prisons = []
        if isinstance(prisons_data, dict):
            raw_prisons = prisons_data.get("prisons") or []
        elif isinstance(prisons_data, list):
            raw_prisons = prisons_data

        if not raw_prisons:
            raw_prisons = player_init.get("prisons") or bootstrap.get("prisons") or []

        for p in raw_prisons:
            if not isinstance(p, dict):
                continue
            pid = p.get("id") or p.get("prisonId")
            if pid:
                try:
                    pid_int = int(pid)
                    day_val = (
                        p.get("dayRuns")
                        if p.get("dayRuns") is not None
                        else (p.get("dayCount") or p.get("dayCompletions") or p.get("completedDay") or p.get("runs") or 0)
                    )
                    night_val = (
                        p.get("nightRuns")
                        if p.get("nightRuns") is not None
                        else (p.get("nightCount") or p.get("nightCompletions") or p.get("completedNight") or 0)
                    )
                    prisons_map[pid_int] = {
                        "name": p.get("name") or p.get("title") or f"тюрьме {pid_int}",
                        "dayRuns": int(day_val or 0),
                        "nightRuns": int(night_val or 0),
                    }
                except (ValueError, TypeError):
                    pass

        # 2. Карты игрока: ключи, суточные победы, общие победы, arrivals
        p_stats = bootstrap.get("playerStats") or {}
        keys_map: Dict[str, int] = {}
        raw_keys = p_stats.get("keys")
        if isinstance(raw_keys, dict):
            keys_map = {str(k): int(v) for k, v in raw_keys.items() if str(v).isdigit()}

        daily_wins_map: Dict[str, int] = {}
        raw_dw = p_stats.get("dailyWins")
        if isinstance(raw_dw, dict):
            daily_wins_map = {str(k): int(v) for k, v in raw_dw.items() if str(v).isdigit()}

        daily_attacks_map: Dict[str, int] = {}
        raw_da = (
            p_stats.get("dailyAttacks")
            or player_init.get("dailyAttacks")
            or (bootstrap.get("player") or {}).get("dailyAttacks")
        )
        if isinstance(raw_da, dict):
            daily_attacks_map = {str(k): int(v) for k, v in raw_da.items() if str(v).lstrip("-").isdigit()}

        wins_map: Dict[str, int] = {}
        raw_w = p_stats.get("wins")
        if isinstance(raw_w, dict):
            wins_map = {str(k): int(v) for k, v in raw_w.items() if str(v).isdigit()}

        arrivals_map: Dict[int, Dict[str, Any]] = {}
        raw_arr = arrivals_data or bootstrap.get("arrivals") or {}
        if isinstance(raw_arr, dict):
            for ak, av in raw_arr.items():
                if isinstance(av, dict):
                    try:
                        arrivals_map[int(ak)] = av
                    except (ValueError, TypeError):
                        pass

        # Гильдия / бригада
        acc_key = int(account_id or 0)
        g_data = guild_status or bootstrap.get("guild") or player_init.get("guild") or {}
        has_guild_id = bool(g_data.get("inGuild", False) or g_data.get("guildId") or player_init.get("guildId"))
        if has_guild_id:
            in_guild = True
            if acc_key:
                clear_account_not_in_guild(acc_key)
        else:
            in_guild = False
            if acc_key and player_init and ("guildId" in player_init or isinstance(guild_status, dict)):
                mark_account_not_in_guild(acc_key)
            elif acc_key and is_account_not_in_guild(acc_key):
                in_guild = False

        for boss in bosses:
            b_id = int(boss.get("id") or 0)
            daily_wins = int(daily_wins_map.get(str(b_id), 0))
            daily_attacks = max(daily_wins, int(daily_attacks_map.get(str(b_id), 0)))
            total_wins = max(int(wins_map.get(str(b_id), 0)), daily_wins)
            already_defeated = (total_wins > 0 or daily_wins > 0)

            is_locked = False
            unlock_reason = None
            progress_text = None
            unlock_progress = None
            requirements: List[Dict[str, Any]] = []

            # А. Проверка серверного объекта access
            acc = boss.get("access")
            if isinstance(acc, dict):
                if acc.get("available") is False:
                    reason_code = acc.get("unavailableReason")
                    if reason_code == "prison_runs_required" and isinstance(acc.get("prison"), dict):
                        p_info = acc["prison"]
                        shift = p_info.get("shift", "day")
                        req_runs = int(p_info.get("requiredRuns") or p_info.get("requiredNightRuns") or 0)
                        cur_runs = int(p_info.get("runs") or p_info.get("nightRuns") or 0)
                        p_name = p_info.get("prisonName") or f"тюрьме {p_info.get('prisonId')}"
                        s_need = decline_ru(req_runs, NEED_DAY if shift == "day" else NEED_NIGHT)
                        s_runs = decline_ru(req_runs, RUNS_DAY if shift == "day" else RUNS_NIGHT)
                        progress_text = f"{cur_runs} из {req_runs}"
                        unlock_progress = {"current": cur_runs, "required": req_runs}
                        unlock_reason = f"{s_need} {req_runs} {s_runs} в {p_name}, пройдено {cur_runs} ({progress_text})"
                        requirements.append({
                            "type": "prison_runs",
                            "label": f"{'Дневные ходки' if shift == 'day' else 'Ночные бунты'} в {p_name}",
                            "current": cur_runs,
                            "required": req_runs,
                            "completed": cur_runs >= req_runs,
                        })
                        if not already_defeated:
                            is_locked = True
                    elif reason_code == "guild_level_too_low":
                        req_lvl = acc.get("requiredGuildLevel", 50)
                        unlock_reason = f"Нужен уровень бригады {req_lvl}"
                        is_locked = True
                    elif reason_code == "not_in_guild":
                        unlock_reason = "Бригадный режим доступен только участникам бригады"
                        is_locked = True
                    elif reason_code == "boss_not_open":
                        unlock_reason = "Босс сейчас недоступен"
                        is_locked = True
                    else:
                        unlock_reason = str(acc.get("message") or reason_code or "Босс недоступен")
                        is_locked = True
                elif acc.get("available") is True:
                    is_locked = False

            if not is_locked and not in_guild and is_brigade_boss_meta(boss):
                is_locked = True
                unlock_reason = "Для атаки этого босса нужно состоять в бригаде"

            # Б. Локальные требования по тюрьмам (requiredPrisonId) из каталога устарели:
            # сервер открыл боссов напрямую через /api/boss/list (access=null), поэтому
            # ориентируемся только на серверный объект access (блок А).

            # В. Проверка требования победы над предыдущим боссом
            req_boss_id = boss.get("requiredBossId")
            if req_boss_id:
                prev_wins = int(wins_map.get(str(req_boss_id), 0))
                req_name = boss.get("requiredBossName") or f"Босс #{req_boss_id}"
                requirements.append({
                    "type": "prev_boss",
                    "label": f"Победа над «{req_name}»",
                    "current": prev_wins,
                    "required": 1,
                    "completed": prev_wins >= 1 or already_defeated,
                })
                if not is_locked and not already_defeated and prev_wins < 1:
                    unlock_reason = f"Победите босса «{req_name}»"
                    is_locked = True

            # Г. Проверка ивентовых окон прихода (arrivals)
            if (boss.get("isArrival") or b_id in (19, 20, 39, 56)) and not is_locked:
                arr = arrivals_map.get(b_id)
                if arr and arr.get("isOpen") is False:
                    is_locked = True
                    unlock_reason = "Босс сейчас недоступен (вне окна прихода)"
                    requirements.append({
                        "type": "arrival",
                        "label": "Окно прихода босса",
                        "current": 0,
                        "required": 1,
                        "completed": False,
                    })

            # Д. Проверка ключей
            req_key_boss_id = boss.get("requiredKeyBossId")
            req_keys_count = int(boss.get("requiredKeysCount") or 0)
            if req_key_boss_id and keys_map:
                owned_keys = int(keys_map.get(str(req_key_boss_id), 0))
            elif boss.get("ownedKeys") is not None:
                owned_keys = int(boss.get("ownedKeys") or 0)
            elif boss.get("availableKeys") is not None:
                owned_keys = int(boss.get("availableKeys") or 0)
            else:
                owned_keys = 0
            missing_keys = max(0, req_keys_count - owned_keys) if (req_key_boss_id and req_keys_count > 0) else 0
            key_boss_name = boss.get("requiredKeyBossName") or (f"#{req_key_boss_id}" if req_key_boss_id else "")
            if req_key_boss_id and req_keys_count > 0:
                requirements.append({
                    "type": "keys",
                    "label": f"Ключи от {key_boss_name}",
                    "current": owned_keys,
                    "required": req_keys_count,
                    "completed": owned_keys >= req_keys_count,
                })

            # Е. Проверка кулдауна и дневного лимита (СТРОГО ДО проверки нехватки ключей!)
            cooldown_seconds = int(boss.get("cooldownSeconds") or 0)
            daily_limit = int(boss.get("dailyLimit") or 7)
            attempts_left = boss.get("attemptsLeft")
            srv_limit_reached = bool(boss.get("isDailyLimitReached")) or (
                attempts_left is not None and int(attempts_left) <= 0
            )
            daily_count = max(daily_wins, daily_attacks)

            if is_locked:
                can_attack = False
                attack_block_reason = unlock_reason
            elif cooldown_seconds > 0:
                can_attack = False
                attack_block_reason = f"Кулдаун {cooldown_seconds} сек."
            elif srv_limit_reached or daily_count >= daily_limit:
                can_attack = False
                attack_block_reason = f"Достигнут дневной лимит побед ({daily_count}/{daily_limit})"
            elif missing_keys > 0:
                can_attack = False
                attack_block_reason = f"Не хватает ключей от {key_boss_name} ({owned_keys}/{req_keys_count})"
            else:
                can_attack = True
                attack_block_reason = None

            # Ж. Раздельная оценка режимов боя (modesAccess)
            raw_modes = dict(boss.get("modes") or {"pacansky": {"hp": boss.get("baseHp", 1000)}, "odin": {"hp": boss.get("baseHp", 1000)}})
            for bm_key in (boss.get("battleModes") or []):
                if bm_key != "brigade" and bm_key not in raw_modes:
                    mult = BOSS_MODE_MULTIPLIERS.get(bm_key, 1)
                    raw_modes[bm_key] = {"hp": int((boss.get("baseHp") or 1000) * mult), "isSolo": bm_key == "odin"}
            modes_access: Dict[str, Any] = {}

            for mode_name, m_info in raw_modes.items():
                m_hp = m_info.get("hp", boss.get("baseHp", 1000))
                m_acc = m_info.get("access") if isinstance(m_info.get("access"), dict) else {}
                is_solo = (mode_name == "odin")

                if is_locked:
                    modes_access[mode_name] = {
                        "available": False,
                        "canAttack": False,
                        "reason": unlock_reason,
                        "hp": m_hp,
                        "isSolo": is_solo,
                    }
                elif m_acc.get("available") is False:
                    m_reason = m_acc.get("unavailableReason")
                    if m_reason == "guild_level_too_low":
                        m_msg = f"Нужен уровень бригады {m_acc.get('requiredGuildLevel', 50)}"
                    elif m_reason == "not_in_guild":
                        m_msg = "Бригадный режим доступен только участникам бригады"
                    else:
                        m_msg = "Режим сейчас недоступен"
                    modes_access[mode_name] = {
                        "available": False,
                        "canAttack": False,
                        "reason": m_msg,
                        "hp": m_hp,
                        "isSolo": is_solo,
                    }
                elif mode_name == "brigade" and not in_guild:
                    modes_access[mode_name] = {
                        "available": False,
                        "canAttack": False,
                        "reason": "Бригадный режим доступен только участникам бригады",
                        "hp": m_hp,
                        "isSolo": False,
                    }
                elif not can_attack:
                    modes_access[mode_name] = {
                        "available": True,
                        "canAttack": False,
                        "reason": attack_block_reason,
                        "hp": m_hp,
                        "isSolo": is_solo,
                    }
                else:
                    modes_access[mode_name] = {
                        "available": True,
                        "canAttack": True,
                        "reason": None,
                        "hp": m_hp,
                        "isSolo": is_solo,
                    }

            boss["isLocked"] = is_locked
            boss["canAttack"] = can_attack
            boss["unlockReason"] = unlock_reason
            boss["attackBlockReason"] = attack_block_reason
            boss["progressText"] = progress_text
            boss["ownedKeys"] = owned_keys
            boss["availableKeys"] = owned_keys
            boss["missingKeysCount"] = missing_keys
            boss["modesAccess"] = modes_access
            boss["totalWins"] = total_wins
            boss["dailyWins"] = daily_wins
            boss["dailyAttacks"] = daily_attacks
            boss["dailyLimit"] = daily_limit
            boss["isDailyLimitReached"] = bool(srv_limit_reached or daily_count >= daily_limit)
            boss["availability"] = {
                "is_unlocked": not is_locked,
                "unlock_progress": unlock_progress,
                "unlock_requirements_text": unlock_reason,
                "requirements": requirements,
                "available_modes": [m for m, ma in modes_access.items() if ma.get("available")],
            }

        return bosses

    async def start_battle(
        self,
        boss_id: int,
        mode: str = "pacansky",
        combo_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Призыв / запуск боя с боссом.
        :param boss_id: ID босса
        :param mode: Режим боя (pacansky, blotnoy, avtoritetny, vorovskoy, odin)
        :param combo_mode: Опциональный комбо-режим
        """
        payload = {
            "bossId": boss_id,
            "mode": mode,
            "comboMode": combo_mode,
        }
        resp = await self.http.post("/api/boss/start-attack", json=payload)
        resp.raise_for_status()
        self.invalidate_bootstrap_cache()
        return resp.json()

    async def get_boss_buffs(self) -> Dict[str, Any]:
        """Получение списка доступных баффов на боссах."""
        resp = await self.http.get("/api/boss-buffs")
        resp.raise_for_status()
        return resp.json()

    async def get_guild_status(self) -> Dict[str, Any]:
        """Получение статуса гильдии / бригады игрока (членство, уровень, ранг, полномочия)."""
        resp = await self.http.get("/api/guild/status")
        resp.raise_for_status()
        return resp.json()

    async def activate_boss_buff(self, buff_id: str) -> Dict[str, Any]:
        """Активация выбранного баффа босса по строковому идентификатору (напр. 'buff_skuns')."""
        resp = await self.http.post("/api/boss-buffs/activate", json={"buffId": str(buff_id)})
        resp.raise_for_status()
        return resp.json()

    async def get_guild_buffs(self) -> Dict[str, Any]:
        """Получение баффов гильдии / бригады с per-account кулдауном при not_in_guild."""
        acc_key = int(getattr(getattr(self.http, "auth_provider", None), "account_id", None) or id(self))
        if is_account_not_in_guild(acc_key):
            return {"buffs": [], "not_in_guild": True, "cached": True}

        resp = await self.http.get("/api/guild/buff", quiet_statuses=(400, 403))
        if getattr(resp, "status_code", 200) in (400, 403):
            low_txt = str(getattr(resp, "text", "") or "").lower()
            if is_not_in_guild_error(low_txt) or resp.status_code == 403:
                mark_account_not_in_guild(acc_key)
                logger.info("Аккаунт #%s не состоит в бригаде (not_in_guild) - /api/guild/buff кэширован на 45 мин.", acc_key)
                return {"buffs": [], "not_in_guild": True}
        resp.raise_for_status()
        return resp.json()

    async def activate_guild_buff(self, guild_id: int, buff_id: str) -> Dict[str, Any]:
        """Активация баффа бригады."""
        payload = {"guildId": guild_id, "buffId": buff_id}
        resp = await self.http.post("/api/guild/buff/activate", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def get_shodnyak_buffs(self) -> Dict[str, Any]:
        """Получение баффов сходняка."""
        resp = await self.http.get("/api/shodnyak/buffs")
        resp.raise_for_status()
        return resp.json()

    async def activate_shodnyak_buff(self, buff_id: str) -> Dict[str, Any]:
        """Активация баффа сходняка."""
        payload = {"buffId": buff_id}
        resp = await self.http.post("/api/shodnyak/buffs/activate", json=payload)
        resp.raise_for_status()
        return resp.json()

    async def buy_weapon(self, weapon_type: str, count: int = 1) -> Dict[str, Any]:
        """Покупка оружия у барыги."""
        payload = {"weaponType": weapon_type, "count": count}
        resp = await self.http.post("/api/boss/weapon/buy", json=payload)
        resp.raise_for_status()
        return resp.json()

    # Строгий белый список боссов, для которых разрешена покупка ключей:
    # Ключи словаря - ID ЦЕЛЕВОГО босса (bossId в POST /api/boss/buy-keys),
    # keyBossId - ID босса-донора, чей ключ зачисляется в playerStats.keys.
    # Кат. 1 (Беспредельщики) до Лютого включительно (рубли) и Кат. 2 (Надзиратели) до Беса включительно (бумага).
    BUYABLE_BOSS_KEYS_SPEC: Dict[int, Dict[str, Any]] = {
        3: {"bossId": 3, "keyBossId": 2, "name": "Махно", "categoryId": 1, "currency": "rubles", "price": 6},
        4: {"bossId": 4, "keyBossId": 3, "name": "Лютый", "categoryId": 1, "currency": "rubles", "price": 18},
        10: {"bossId": 10, "keyBossId": 9, "name": "Циклоп", "categoryId": 2, "currency": "paper", "price": 3},
        11: {"bossId": 11, "keyBossId": 10, "name": "Раиса", "categoryId": 2, "currency": "paper", "price": 6},
        12: {"bossId": 12, "keyBossId": 11, "name": "Бес", "categoryId": 2, "currency": "paper", "price": 18},
    }

    @classmethod
    def get_buyable_key_spec(cls, boss_id: int) -> Optional[Dict[str, Any]]:
        try:
            return cls.BUYABLE_BOSS_KEYS_SPEC.get(int(boss_id))
        except (TypeError, ValueError):
            return None

    async def buy_key(self, boss_id: int) -> Dict[str, Any]:
        """Покупка 1 ключа целевого босса (POST /api/boss/buy-keys): ретрай только на 429, fail-closed при 5xx/сетевых обрывах."""
        bid = int(boss_id)
        if bid not in self.BUYABLE_BOSS_KEYS_SPEC:
            raise ValueError(f"Покупка ключей для босса ID={bid} запрещена (вне белого списка до Лютого/Беса)")

        max_retries = 2
        for attempt in range(max_retries + 1):
            try:
                try:
                    resp = await self.http.post(
                        "/api/boss/buy-keys",
                        json={"bossId": bid},
                        max_retries=0,
                        allow_retry_on_ambiguous=False,
                    )
                except TypeError:
                    # Совместимость со старыми тестовыми моками FakeHTTP.post(url, json=...)
                    resp = await self.http.post("/api/boss/buy-keys", json={"bossId": bid})
            except httpx.TransportError as exc:
                raise AmbiguousPurchaseError(
                    f"Неопределенный результат покупки ключа босса ID={bid}: {exc}",
                    boss_id=bid,
                    cause=exc,
                ) from exc

            if resp.status_code == 429 and attempt < max_retries:
                delay = random.uniform(2.0, 3.5)
                retry_after_raw = resp.headers.get("Retry-After") if hasattr(resp, "headers") and resp.headers else None
                if retry_after_raw is not None:
                    try:
                        retry_after = float(str(retry_after_raw).strip())
                        if retry_after > 0:
                            delay = min(15.0, max(delay, retry_after))
                    except (TypeError, ValueError):
                        pass
                logger.warning(
                    f"HTTP 429 при покупке ключа для босса ID={bid} "
                    f"(попытка {attempt + 1}/{max_retries + 1}), пауза {delay:.2f}с"
                )
                await asyncio.sleep(delay)
                continue
            if resp.status_code >= 500:
                raise AmbiguousPurchaseError(
                    f"Сервер вернул HTTP {resp.status_code} при покупке ключа босса ID={bid}; результат не определен",
                    boss_id=bid,
                    status_code=resp.status_code,
                )
            resp.raise_for_status()
            return resp.json()
        raise RuntimeError("unreachable")


def check_boss_attack_eligibility(
    boss_info: Optional[Dict[str, Any]],
    mode: str,
    boss_state: Optional[Dict[str, Any]] = None,
    now_msk: Optional[datetime] = None,
    blocked_registry: Optional[Dict[str, Any]] = None,
    user_limit: Optional[int] = None,
) -> Tuple[bool, str]:
    """
    Чистый fail-closed предикат проверки доступности босса и его суточного лимита.
    Вызывается ДО любой попытки докупки ключей за рубли/бумагу.
    Возвращает `(can_attack, reason)`.
    """
    if not isinstance(boss_info, dict) or not boss_info:
        return False, "limit_unknown_fail_closed"

    b_id = boss_info.get("id") or boss_info.get("bossId")
    mode_key = str(mode or "pacansky").strip().lower()
    ref_msk = now_msk or datetime.now(MSK_TZ)
    today_msk = ref_msk.strftime("%Y-%m-%d")

    # 1. Персистентный суточный блок-лист отказов (Circuit Breaker)
    if isinstance(blocked_registry, dict) and b_id is not None:
        reg_date = blocked_registry.get("date_msk")
        blocked_map = blocked_registry.get("blocked")
        if reg_date == today_msk and isinstance(blocked_map, dict):
            if f"{b_id}:{mode_key}" in blocked_map or f"{b_id}:*" in blocked_map:
                return False, "daily_blocklist_circuit_breaker"

    # 2. Заблокирован ли босс (требования побед/ходов/уровня)
    if boss_info.get("isLocked") is True or boss_info.get("locked") is True or boss_info.get("available") is False:
        return False, str(boss_info.get("unlockReason") or "boss_locked")

    # 3. Кулдаун
    cooldown_sec = int(boss_info.get("cooldownSeconds") or boss_info.get("cooldown") or 0)
    if cooldown_sec > 0:
        return False, f"cooldown_{cooldown_sec}s"

    # 4. Подтверждение суточного лимита (fail-closed, если данных о лимите нет)
    if boss_info.get("isDailyLimitReached") is True:
        return False, "daily_limit_reached"

    attempts_left = boss_info.get("attemptsLeft")
    if attempts_left is not None:
        try:
            if int(attempts_left) <= 0:
                return False, "daily_limit_reached"
        except (TypeError, ValueError):
            return False, "limit_unknown_fail_closed"

    raw_limit = boss_info.get("dailyLimit")
    if raw_limit is None:
        return False, "limit_unknown_fail_closed"
    try:
        server_limit = int(raw_limit)
    except (TypeError, ValueError):
        return False, "limit_unknown_fail_closed"

    raw_wins = boss_info.get("dailyWins")
    raw_attacks = boss_info.get("dailyAttacks")
    raw_today = boss_info.get("todayKills") if boss_info.get("todayKills") is not None else boss_info.get("killsToday")
    if raw_wins is None and raw_attacks is None and raw_today is None and attempts_left is None:
        return False, "limit_unknown_fail_closed"

    daily_count = max(
        int(raw_wins or 0),
        int(raw_attacks or 0),
        int(raw_today or 0),
    )
    effective_limit = min(server_limit, int(user_limit)) if user_limit is not None else server_limit
    if daily_count >= effective_limit:
        return False, f"daily_limit_reached ({daily_count}/{effective_limit})"

    # 5. Проверка конкретного режима (modesAccess / modes)
    modes_access = boss_info.get("modesAccess") or {}
    if isinstance(modes_access, dict) and mode_key in modes_access:
        m_acc = modes_access[mode_key]
        if isinstance(m_acc, dict):
            if m_acc.get("available") is False:
                return False, str(m_acc.get("reason") or "mode_unavailable")
            if m_acc.get("isDailyLimitReached") is True:
                return False, "mode_daily_limit_reached"
            m_left = m_acc.get("attemptsLeft")
            if m_left is not None and int(m_left) <= 0:
                return False, "mode_daily_limit_reached"
            if m_acc.get("dailyLimit") is not None:
                m_cnt = max(int(m_acc.get("dailyWins") or 0), int(m_acc.get("dailyAttacks") or 0))
                if m_cnt >= int(m_acc["dailyLimit"]):
                    return False, "mode_daily_limit_reached"
            if m_acc.get("canAttack") is False:
                m_reason = str(m_acc.get("reason") or "")
                m_low = m_reason.lower()
                is_key_shortage = ("ключ" in m_low) or ("key" in m_low) or (not m_low and int(boss_info.get("missingKeysCount") or 0) > 0)
                if not is_key_shortage:
                    return False, m_reason or "mode_cannot_attack"

    # 6. Если canAttack=False по причине, отличной от нехватки ключей -> блок
    if boss_info.get("canAttack") is False:
        b_reason = str(boss_info.get("attackBlockReason") or "")
        b_low = b_reason.lower()
        is_key_shortage = ("ключ" in b_low) or ("key" in b_low) or (not b_low and int(boss_info.get("missingKeysCount") or 0) > 0)
        if not is_key_shortage:
            return False, b_reason or "boss_cannot_attack"

    return True, "eligible"


def _parse_iso_utc_ts(val: Any) -> Optional[float]:
    if not val:
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        return v / 1000.0 if v > 1e12 else v
    try:
        s = str(val).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def resolve_boss_battle_metadata(
    session_payload: Optional[Dict[str, Any]] = None,
    claim_payload: Optional[Dict[str, Any]] = None,
    cached_context: Optional[Dict[str, Any]] = None,
    persisted_context: Optional[Dict[str, Any]] = None,
    catalog_map: Optional[Any] = None,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Многоуровневый резолвер метаданных боя с боссом:
    последовательно извлекает boss_id / boss_key / boss_name / mode / session_id / started_at
    из session_payload -> claim_payload -> cached_context -> persisted_context,
    обогащает официальным именем из каталога боссов и вычисляет реальную длительность.
    """
    from core.drop_parser import DropParser

    sources: List[Dict[str, Any]] = []
    for raw_src in (session_payload, claim_payload, cached_context, persisted_context):
        if isinstance(raw_src, dict):
            sources.append(raw_src)
            for sub_key in ("session", "boss", "battle", "activeBattle", "data", "reward", "rewards"):
                sub = raw_src.get(sub_key)
                if isinstance(sub, dict):
                    sources.append(sub)

    boss_id: Optional[int] = None
    boss_key: Optional[str] = None
    boss_name: Optional[str] = None
    mode: Optional[str] = None
    session_id: Optional[str] = None

    for src in sources:
        if boss_id is None:
            raw_bid = src.get("bossId") if src.get("bossId") is not None else src.get("boss_id")
            if raw_bid is None and ("health" in src or "dailyLimit" in src or "baseHp" in src):
                raw_bid = src.get("id")
            if raw_bid is not None:
                try:
                    boss_id = int(raw_bid)
                except (TypeError, ValueError):
                    pass
        if not boss_key:
            bk = src.get("bossKey") or src.get("boss_key") or src.get("key")
            if bk and isinstance(bk, str) and bk.strip():
                boss_key = bk.strip()
        if not boss_name:
            for nk in ("bossName", "boss_name", "title", "name"):
                nv = src.get(nk)
                if nv and isinstance(nv, str):
                    clean_n = nv.strip()
                    if clean_n and clean_n.lower() not in ("босс", "boss", "unknown"):
                        boss_name = clean_n
                        break
        if not mode:
            mv = src.get("mode") or src.get("battleMode")
            if mv and isinstance(mv, str) and mv.strip():
                mode = mv.strip().lower()
        if not session_id:
            sv = src.get("sessionId") or src.get("session_id") or src.get("claimId") or src.get("battleId")
            if sv is not None and str(sv).strip():
                session_id = str(sv).strip()

    # Разрешение имени босса по каталогу
    cat_items: List[Dict[str, Any]] = []
    if isinstance(catalog_map, dict):
        cat_items = [v for v in catalog_map.values() if isinstance(v, dict)]
    elif isinstance(catalog_map, list):
        cat_items = [v for v in catalog_map if isinstance(v, dict)]
    else:
        cat_items = list(_load_bosses_catalog() or FALLBACK_BOSSES)

    for item in cat_items:
        i_id = item.get("id")
        i_key = str(item.get("key") or item.get("bossKey") or "").strip().lower()
        matched = False
        if boss_id is not None and i_id is not None and str(i_id) == str(boss_id):
            matched = True
        elif boss_key and i_key and i_key == boss_key.lower():
            matched = True
            if boss_id is None and i_id is not None:
                try:
                    boss_id = int(i_id)
                except (TypeError, ValueError):
                    pass
        if matched:
            cat_name = str(item.get("name") or item.get("title") or "").strip()
            if cat_name and cat_name.lower() not in ("босс", "boss"):
                boss_name = cat_name
            if not boss_key and i_key:
                boss_key = i_key
            break

    if not boss_name and boss_id is not None:
        boss_name = f"Босс #{boss_id}"

    # Приоритет времени начала боя: 1) серверное из session/claim; 2) cached/persisted
    server_start_ts: Optional[float] = None
    server_started_iso: Optional[str] = None
    for raw_src in (session_payload, claim_payload):
        if not isinstance(raw_src, dict):
            continue
        sub_list = [raw_src] + [raw_src.get(k) for k in ("session", "battle", "activeBattle", "data") if isinstance(raw_src.get(k), dict)]
        for sub in sub_list:
            for tk in ("startedAt", "createdAt", "startTime", "started_at"):
                ts = _parse_iso_utc_ts(sub.get(tk))
                if ts is not None:
                    server_start_ts = ts
                    server_started_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
                    break
            if server_start_ts is not None:
                break
        if server_start_ts is not None:
            break

    if server_start_ts is None:
        for raw_src in (cached_context, persisted_context):
            if not isinstance(raw_src, dict):
                continue
            for tk in ("started_at", "startedAt", "createdAt", "startTime"):
                ts = _parse_iso_utc_ts(raw_src.get(tk))
                if ts is not None:
                    server_start_ts = ts
                    server_started_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
                    break
            if server_start_ts is not None:
                break

    ref_now = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
    duration_seconds: Optional[int] = None
    duration_formatted: Optional[str] = None
    if server_start_ts is not None:
        diff = int(ref_now - server_start_ts)
        if diff > 0:
            duration_seconds = diff
            h = diff // 3600
            m = (diff % 3600) // 60
            s = diff % 60
            duration_formatted = f"{h:02d}:{m:02d}:{s:02d}"

    mode_title = DropParser.format_boss_mode(mode) if mode else ""

    return {
        "boss_id": boss_id,
        "boss_key": boss_key,
        "boss_name": boss_name or "Босс",
        "mode": mode,
        "mode_title": mode_title,
        "session_id": session_id,
        "started_at": server_started_iso,
        "duration_seconds": duration_seconds,
        "duration_formatted": duration_formatted,
    }


