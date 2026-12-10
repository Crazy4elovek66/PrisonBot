"""
API-клиент и детерминированный парсер состояния события «Санки» (/api/sani/*).
Контракты сняты с живой игры через Chrome DevTools:
- GET  /api/sani/state
- GET  /api/sani/config
- POST /api/sani/race/start
- POST /api/sani/race/boost   ({"boostId": 1|2|3})
- POST /api/sani/race/result

Fail-Closed: платные покупки (/coffee, /shop/sled, /shop/part, /repair, /chests/open) запрещены.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SLED_RACE_COST = 10
SLED_DEFAULT_MAX_BREATH = 200
SLED_DEFAULT_RESTORE_SEC = 144
SLED_DEFAULT_BOOST_WINDOW_SEC = 5

SLED_BOOST_IDS: Dict[str, int] = {
    "weak": 1,
    "normal": 2,
    "strong": 3,
}

SLED_BOOST_LABELS: Dict[str, str] = {
    "weak": "Слабо",
    "normal": "Нормально",
    "strong": "Сильно",
}

VALID_SLED_PUSH_POWERS = ("weak", "normal", "strong")

SLED_PART_SLOTS = ("wheel", "frame", "runners", "kit")
SLED_PART_SLOT_LABELS: Dict[str, str] = {
    "wheel": "Руль",
    "frame": "Сиденье",
    "runners": "Полозья",
    "kit": "Спойлер",
}
VALID_SLED_BUILD_PRESETS = ("best_efficiency", "ideal_balance", "max_speed", "max_reliability")
SLED_BUILD_PRESET_META: Dict[str, Dict[str, Any]] = {
    "best_efficiency": {
        "key": "best_efficiency",
        "title": "Лучший КПД",
        "subtitle": "Быстрый баланс",
        "recommended": True,
        "description": "Оптимальный фарм: высокий разгон (+70) при сохранении надежности и управляемости.",
    },
    "ideal_balance": {
        "key": "ideal_balance",
        "title": "Идеальный баланс",
        "subtitle": "Стабильный ход",
        "recommended": False,
        "description": "Уверенный прирост скорости (+30) с высокой надежностью и управляемостью.",
    },
    "max_speed": {
        "key": "max_speed",
        "title": "Макс. скорость",
        "subtitle": "Предельный разгон",
        "recommended": False,
        "description": "Максимальный разгон (+105) для быстрого прорыва по трассе.",
    },
    "max_reliability": {
        "key": "max_reliability",
        "title": "Макс. надежность",
        "subtitle": "Максимум прочности",
        "recommended": False,
        "description": "Максимальная надежность и прочность саней для долгих серий заездов.",
    },
}


def normalize_sled_build_preset(value: Optional[str]) -> str:
    raw = str(value or "").strip().lower()
    if raw in VALID_SLED_BUILD_PRESETS:
        return raw
    return "best_efficiency"


def normalize_sled_push_power(value: Optional[str]) -> str:
    raw = str(value or "").strip().lower()
    if raw in VALID_SLED_PUSH_POWERS:
        return raw
    if raw in ("1", "слабо", "слабый"):
        return "weak"
    if raw in ("3", "сильно", "сильный"):
        return "strong"
    return "normal"


def resolve_boost_id(push_power: Any) -> int:
    if isinstance(push_power, int) and push_power in (1, 2, 3):
        return push_power
    norm = normalize_sled_push_power(str(push_power or "normal"))
    return SLED_BOOST_IDS.get(norm, 2)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or isinstance(val, bool):
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


def parse_sled_state(
    raw_payload: Optional[Dict[str, Any]],
    config_payload: Optional[Dict[str, Any]] = None,
    now_utc: Optional[datetime] = None,
    last_race: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Чистый детерминированный парсер состояния события «Санки»."""
    now_ts = int(now_utc.timestamp()) if now_utc is not None else int(time.time())
    raw = raw_payload if isinstance(raw_payload, dict) else {}
    cfg = config_payload if isinstance(config_payload, dict) else {}

    breath_cfg = cfg.get("breath") if isinstance(cfg.get("breath"), dict) else {}
    race_cfg = cfg.get("race") if isinstance(cfg.get("race"), dict) else {}

    max_breath = max(1, _safe_int(breath_cfg.get("max"), SLED_DEFAULT_MAX_BREATH))
    restore_sec = max(1, _safe_int(breath_cfg.get("restoreSecondsPerPoint"), SLED_DEFAULT_RESTORE_SEC))
    race_cost = max(1, _safe_int(breath_cfg.get("raceCost"), SLED_RACE_COST))
    boost_window_sec = max(1, _safe_int(race_cfg.get("boostWindowSeconds"), SLED_DEFAULT_BOOST_WINDOW_SEC))

    err_code = str(raw.get("error") or "").strip().lower()
    phase = str(raw.get("phase") or "").strip().lower()
    active_until = raw.get("activeUntil")
    ends_at_ts = _safe_int(active_until, 0) or None
    claim_until_ts = _safe_int(raw.get("claimUntil"), 0) or None

    is_active = bool(
        raw
        and err_code != "no_event"
        and phase == "active"
        and (ends_at_ts is None or ends_at_ts > now_ts)
    )

    raw_breath = max(0, _safe_int(raw.get("breath"), 0))
    breath_at = _safe_int(raw.get("breathAt"), now_ts)
    if breath_at <= 0:
        breath_at = now_ts

    if not is_active:
        current_breath = raw_breath
        next_regen_in_sec = 0
        next_regen_at_ts = None
        full_at_ts = None
    elif raw_breath >= max_breath:
        current_breath = raw_breath
        next_regen_in_sec = 0
        next_regen_at_ts = None
        full_at_ts = None
    else:
        elapsed = max(0, now_ts - breath_at)
        gained = elapsed // restore_sec
        current_breath = min(max_breath, raw_breath + gained)
        if current_breath >= max_breath:
            next_regen_in_sec = 0
            next_regen_at_ts = None
            full_at_ts = None
        else:
            last_tick_ts = breath_at + gained * restore_sec
            next_regen_at_ts = last_tick_ts + restore_sec
            next_regen_in_sec = max(1, next_regen_at_ts - now_ts)
            full_at_ts = last_tick_ts + (max_breath - current_breath) * restore_sec

    raw_tokens = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else {}
    tokens_by_kind = {
        "pacan": max(0, _safe_int(raw_tokens.get("pacan"), 0)),
        "blatnoy": max(0, _safe_int(raw_tokens.get("blatnoy"), 0)),
        "avtoritet": max(0, _safe_int(raw_tokens.get("avtoritet"), 0)),
        "ponty": max(0, _safe_int(raw_tokens.get("ponty"), 0)),
    }
    tokens_total = sum(tokens_by_kind.values())

    level = max(0, _safe_int(raw.get("level"), 0))
    xp = max(0, _safe_int(raw.get("points"), 0))
    parts = max(0, _safe_int(raw.get("details"), 0))

    xp_need = 0
    levels_list = cfg.get("levels") if isinstance(cfg.get("levels"), list) else []
    for lv_row in levels_list:
        if isinstance(lv_row, dict) and _safe_int(lv_row.get("level"), 0) == level + 1:
            xp_need = max(0, _safe_int(lv_row.get("minPoints"), 0))
            break

    sled_raw = raw.get("sled") if isinstance(raw.get("sled"), dict) else {}
    stats_raw = sled_raw.get("stats") if isinstance(sled_raw.get("stats"), dict) else {}
    sled_parts = list(sled_raw.get("parts") or [])
    sled_info = {
        "parts": sled_parts,
        "on_plank": len(sled_parts) == 0,
        "speed": _safe_int(stats_raw.get("speed"), 0),
        "reliability": _safe_int(stats_raw.get("reliability"), 0),
        "handling": _safe_int(stats_raw.get("handling"), 0),
        "durability": max(0, _safe_int(sled_raw.get("durability"), 0)),
        "max_durability": max(0, _safe_int(sled_raw.get("maxDurability"), 0)),
    }

    raw_race = raw.get("race") if isinstance(raw.get("race"), dict) else None
    active_race = None
    if raw_race is not None:
        active_race = {
            "seq": _safe_int(raw_race.get("seq"), 0),
            "started_at_ms": _safe_int(raw_race.get("startedAtMs"), 0),
            "boost_until_ms": _safe_int(raw_race.get("boostUntilMs"), 0),
            "boost": raw_race.get("boost"),
            "opponents": list(raw_race.get("opponents") or []),
        }

    return {
        "active": is_active,
        "phase": phase or ("no_event" if not is_active else "active"),
        "run_id": _safe_int(raw.get("runId"), 0) or None,
        "day": _safe_int(raw.get("day"), 0) or None,
        "ends_at_ts": ends_at_ts,
        "claim_until_ts": claim_until_ts,
        "server_now_ts": now_ts,
        "boost_window_sec": boost_window_sec,
        "breath": {
            "current": current_breath,
            "max": max_breath,
            "cost_per_race": race_cost,
            "regen_interval_sec": restore_sec,
            "next_regen_in_sec": next_regen_in_sec,
            "next_regen_at_ts": next_regen_at_ts,
            "full_at_ts": full_at_ts,
            "breath_at": breath_at,
        },
        "tokens": tokens_total,
        "tokens_by_kind": tokens_by_kind,
        "parts": parts,
        "level": level,
        "xp": xp,
        "xp_need": xp_need,
        "streak": max(0, _safe_int(raw.get("streak"), 0)),
        "sled": sled_info,
        "active_race": active_race,
        "last_race": last_race,
    }


def parse_race_result(raw_result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Извлекает сводку результата заезда из POST /api/sani/race/result."""
    res = raw_result if isinstance(raw_result, dict) else {}
    reward = res.get("reward") if isinstance(res.get("reward"), dict) else {}
    rw_tokens = reward.get("tokens") if isinstance(reward.get("tokens"), dict) else {}
    tokens_gained = sum(max(0, _safe_int(v, 0)) for v in rw_tokens.values())
    outcome = str(res.get("outcome") or "unknown").strip().lower()
    return {
        "seq": _safe_int(res.get("seq"), 0),
        "outcome": outcome,
        "won": outcome == "win",
        "tokens_gained": tokens_gained,
        "tokens_gained_by_kind": {str(k): max(0, _safe_int(v, 0)) for k, v in rw_tokens.items()},
        "xp_gained": max(0, _safe_int(reward.get("points"), 0)),
        "parts_gained": max(0, _safe_int(reward.get("details"), 0)),
        "points": max(0, _safe_int(res.get("points"), 0)),
        "level": max(0, _safe_int(res.get("level"), 0)),
        "details": max(0, _safe_int(res.get("details"), 0)),
        "tokens": res.get("tokens") if isinstance(res.get("tokens"), dict) else {},
        "streak": max(0, _safe_int(res.get("streak"), 0)),
    }


def extract_sled_catalog(config_payload: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Извлекает каталог санок из GET /api/sani/config с расчетом minLevel и прочности."""
    cfg = config_payload if isinstance(config_payload, dict) else {}
    sleds_raw = cfg.get("sleds") if isinstance(cfg.get("sleds"), list) else []
    parts_raw = cfg.get("parts") if isinstance(cfg.get("parts"), list) else []
    base_stats = cfg.get("baseStats") if isinstance(cfg.get("baseStats"), dict) else {}

    part_by_id: Dict[int, Dict[str, Any]] = {}
    for p in parts_raw:
        if isinstance(p, dict):
            pid = _safe_int(p.get("partId") or p.get("id"), 0)
            if pid > 0:
                part_by_id[pid] = p

    base_dur = _safe_int(base_stats.get("durability"), 10)
    base_spd = _safe_int(base_stats.get("speed"), 60)
    base_rel = _safe_int(base_stats.get("reliability"), 140)
    base_han = _safe_int(base_stats.get("handling"), 140)

    catalog: List[Dict[str, Any]] = []
    for item in sleds_raw:
        if not isinstance(item, dict):
            continue
        sled_id = _safe_int(item.get("sledId") or item.get("id"), 0)
        if sled_id <= 0:
            continue
        # Fail-Closed: принимаем только санки за детальки (шестеренки)
        if item.get("priceSoap") or item.get("priceRubles") or item.get("priceSugar"):
            continue
        currency = str(item.get("currency") or "details").strip().lower()
        if currency not in ("details", "detail", "gears"):
            continue
        price = _safe_int(item.get("price") if item.get("price") is not None else item.get("cost"), 0)
        if price <= 0:
            continue

        part_ids = [_safe_int(pid, 0) for pid in (item.get("parts") or []) if _safe_int(pid, 0) > 0]
        if item.get("minLevel") is not None or item.get("unlockLevel") is not None:
            min_level = _safe_int(item.get("minLevel") if item.get("minLevel") is not None else item.get("unlockLevel"), 0)
        else:
            min_level = max((_safe_int(part_by_id.get(pid, {}).get("minLevel"), 0) for pid in part_ids), default=0)

        if item.get("durability") is not None:
            durability = _safe_int(item.get("durability"), 0)
        else:
            durability = base_dur + sum(_safe_int(part_by_id.get(pid, {}).get("durability"), 0) for pid in part_ids)

        spd = base_spd + sum(_safe_int(part_by_id.get(pid, {}).get("speed"), 0) for pid in part_ids)
        rel = base_rel + sum(_safe_int(part_by_id.get(pid, {}).get("reliability"), 0) for pid in part_ids)
        han = base_han + sum(_safe_int(part_by_id.get(pid, {}).get("handling"), 0) for pid in part_ids)

        catalog.append({
            "sled_id": sled_id,
            "price": price,
            "currency": "details",
            "min_level": max(0, min_level),
            "durability": max(0, durability),
            "speed": spd,
            "reliability": rel,
            "handling": han,
            "parts": part_ids,
        })
    return catalog


def get_min_unlocked_sled_cost(config_payload: Optional[Dict[str, Any]], level: int) -> Optional[int]:
    """Возвращает минимальную цену доступных по уровню санок за шестеренки."""
    lvl = max(0, _safe_int(level, 0))
    prices = [s["price"] for s in extract_sled_catalog(config_payload) if s["min_level"] <= lvl]
    return min(prices) if prices else None


def select_best_affordable_sled(
    config_payload: Optional[Dict[str, Any]],
    level: int,
    details: int,
) -> Optional[Dict[str, Any]]:
    """
    Выбирает самые дорогие доступные санки строго за детальки (шестеренки):
    1) currency == "details" (без платных валют);
    2) min_level <= level;
    3) price <= details;
    4) max(price), при равенстве - max(durability) и суммы статов.
    """
    lvl = max(0, _safe_int(level, 0))
    det = max(0, _safe_int(details, 0))
    candidates = [
        s for s in extract_sled_catalog(config_payload)
        if s["min_level"] <= lvl and s["price"] <= det
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda s: (s["price"], s["durability"], s["speed"] + s["reliability"] + s["handling"]),
        reverse=True,
    )
    return candidates[0]


def extract_parts_catalog(config_payload: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Извлекает каталог деталей саней по 4 слотам строго за шестеренки (details)."""
    cfg = config_payload if isinstance(config_payload, dict) else {}
    parts_raw = cfg.get("parts") if isinstance(cfg.get("parts"), list) else []
    catalog: List[Dict[str, Any]] = []
    for item in parts_raw:
        if not isinstance(item, dict):
            continue
        pid = _safe_int(item.get("partId") or item.get("id"), 0)
        slot = str(item.get("slot") or item.get("type") or "").strip().lower()
        if pid <= 0 or slot not in SLED_PART_SLOTS:
            continue
        if item.get("priceSoap") or item.get("priceRubles") or item.get("priceSugar"):
            continue
        currency = str(item.get("currency") or "details").strip().lower()
        if currency not in ("details", "detail", "gears"):
            continue
        price = max(0, _safe_int(item.get("price") if item.get("price") is not None else item.get("cost"), 0))
        rank = max(0, _safe_int(item.get("rank"), 0))
        min_level = max(0, _safe_int(item.get("minLevel") if item.get("minLevel") is not None else item.get("unlockLevel"), 0))
        spd = _safe_int(item.get("speed"), 0)
        rel = _safe_int(item.get("reliability"), 0)
        han = _safe_int(item.get("handling"), 0)
        dur = _safe_int(item.get("durability"), 0)
        slot_label = SLED_PART_SLOT_LABELS.get(slot, slot)
        catalog.append({
            "part_id": pid,
            "slot": slot,
            "slot_label": slot_label,
            "name": str(item.get("name") or f"{slot_label} ({price})"),
            "rank": rank,
            "price": price,
            "currency": "details",
            "min_level": min_level,
            "speed": spd,
            "reliability": rel,
            "handling": han,
            "durability": dur,
        })
    return catalog


def compute_sled_stats_from_parts(
    config_payload: Optional[Dict[str, Any]],
    part_ids: List[int],
) -> Dict[str, int]:
    """Считает характеристики саней по формуле игры из baseStats и выбранных деталей."""
    cfg = config_payload if isinstance(config_payload, dict) else {}
    base_stats = cfg.get("baseStats") if isinstance(cfg.get("baseStats"), dict) else {}
    spd = _safe_int(base_stats.get("speed"), 60)
    rel = _safe_int(base_stats.get("reliability"), 140)
    han = _safe_int(base_stats.get("handling"), 140)
    dur = _safe_int(base_stats.get("durability"), 10)
    if not part_ids:
        return {"speed": 0, "reliability": 0, "handling": 0, "durability": 0}
    by_id = {p["part_id"]: p for p in extract_parts_catalog(cfg)}
    for pid in part_ids:
        p = by_id.get(_safe_int(pid, 0))
        if p:
            spd = max(1, spd + p["speed"])
            rel = max(1, rel + p["reliability"])
            han = max(1, han + p["handling"])
            dur = max(1, dur + p["durability"])
    return {
        "speed": max(1, spd),
        "reliability": max(1, rel),
        "handling": max(1, han),
        "durability": max(1, dur),
    }


def _pick_slot_part(
    slot_parts: List[Dict[str, Any]],
    *,
    target_price: Optional[int] = None,
    top: bool = False,
    best_reliability: bool = False,
) -> Optional[Dict[str, Any]]:
    if not slot_parts:
        return None
    ordered = sorted(slot_parts, key=lambda p: (p["price"], p["rank"], p["part_id"]))
    if top:
        return max(ordered, key=lambda p: (p["rank"], p["price"], p["part_id"]))
    if best_reliability:
        return max(ordered, key=lambda p: (p["reliability"], p["durability"], p["speed"], -p["price"]))
    if target_price is not None:
        exact = [p for p in ordered if p["price"] == int(target_price)]
        if exact:
            return exact[0]
        return min(ordered, key=lambda p: (abs(p["price"] - int(target_price)), -p["rank"]))
    return ordered[-1]


def resolve_sled_preset(
    config_payload: Optional[Dict[str, Any]],
    preset_key: Optional[str],
    current_part_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Разрешает целевые 4 детали пресета поверх /api/sani/config и оценивает остаток стоимости."""
    norm_key = normalize_sled_build_preset(preset_key)
    meta = dict(SLED_BUILD_PRESET_META[norm_key])
    catalog = extract_parts_catalog(config_payload)
    by_slot: Dict[str, List[Dict[str, Any]]] = {s: [] for s in SLED_PART_SLOTS}
    for p in catalog:
        by_slot[p["slot"]].append(p)

    current_set = {_safe_int(pid, 0) for pid in (current_part_ids or []) if _safe_int(pid, 0) > 0}

    chosen: Dict[str, Optional[Dict[str, Any]]] = {}
    if norm_key == "best_efficiency":
        chosen["wheel"] = _pick_slot_part(by_slot["wheel"], target_price=300)
        chosen["frame"] = _pick_slot_part(by_slot["frame"], target_price=300)
        chosen["runners"] = _pick_slot_part(by_slot["runners"], top=True)
        chosen["kit"] = _pick_slot_part(by_slot["kit"], target_price=700)
    elif norm_key == "ideal_balance":
        chosen["wheel"] = _pick_slot_part(by_slot["wheel"], target_price=300)
        chosen["frame"] = _pick_slot_part(by_slot["frame"], top=True)
        chosen["runners"] = _pick_slot_part(by_slot["runners"], top=True)
        chosen["kit"] = _pick_slot_part(by_slot["kit"], target_price=700)
    elif norm_key == "max_speed":
        chosen["wheel"] = _pick_slot_part(by_slot["wheel"], target_price=200)
        chosen["frame"] = _pick_slot_part(by_slot["frame"], target_price=500)
        chosen["runners"] = _pick_slot_part(by_slot["runners"], top=True)
        chosen["kit"] = _pick_slot_part(by_slot["kit"], target_price=700)
    else:  # max_reliability
        for slot in SLED_PART_SLOTS:
            chosen[slot] = _pick_slot_part(by_slot[slot], best_reliability=True)

    parts_list: List[Dict[str, Any]] = []
    chosen_ids: List[int] = []
    missing_cost = 0
    total_cost = 0
    for slot in SLED_PART_SLOTS:
        p = chosen.get(slot)
        if p is None:
            continue
        is_inst = p["part_id"] in current_set
        total_cost += p["price"]
        if not is_inst:
            missing_cost += p["price"]
        chosen_ids.append(p["part_id"])
        parts_list.append({**p, "installed": is_inst})

    stats = compute_sled_stats_from_parts(config_payload, chosen_ids) if chosen_ids else {
        "speed": 0, "reliability": 0, "handling": 0, "durability": 0
    }
    already_installed = bool(parts_list) and all(p["installed"] for p in parts_list)
    return {
        **meta,
        "parts": parts_list,
        "part_ids": chosen_ids,
        "stats": stats,
        "total_cost": total_cost,
        "missing_cost": missing_cost,
        "already_installed": already_installed,
    }


def build_sled_presets_summary(
    config_payload: Optional[Dict[str, Any]],
    current_part_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    return [
        resolve_sled_preset(config_payload, key, current_part_ids=current_part_ids)
        for key in VALID_SLED_BUILD_PRESETS
    ]


def build_current_sled_parts_summary(
    config_payload: Optional[Dict[str, Any]],
    current_part_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    by_id = {p["part_id"]: p for p in extract_parts_catalog(config_payload)}
    out: List[Dict[str, Any]] = []
    for pid in current_part_ids or []:
        p = by_id.get(_safe_int(pid, 0))
        if p:
            out.append(dict(p))
    slot_order = {s: i for i, s in enumerate(SLED_PART_SLOTS)}
    out.sort(key=lambda p: slot_order.get(p["slot"], 99))
    return out


_SLED_CONFIG_CACHE: Optional[Dict[str, Any]] = None
_SLED_CONFIG_CACHE_TS: float = 0.0
_SLED_CONFIG_LOCKS: Dict[int, asyncio.Lock] = {}
SLED_CONFIG_TTL_SEC: float = 1800.0


def clear_sled_config_cache() -> None:
    """Сбрасывает глобальный кэш /api/sani/config (для тестов и принудительного обновления)."""
    global _SLED_CONFIG_CACHE, _SLED_CONFIG_CACHE_TS
    _SLED_CONFIG_CACHE = None
    _SLED_CONFIG_CACHE_TS = 0.0


class SledAPI:
    """Асинхронный клиент API события «Санки» (/api/sani/*)."""

    def __init__(self, http_client: Any) -> None:
        self._http = http_client

    async def get_state(self, bypass_lifecycle: bool = False) -> Dict[str, Any]:
        from core.event_lifecycle import event_lifecycle_service

        if not bypass_lifecycle and not event_lifecycle_service.is_event_active("sled"):
            st = event_lifecycle_service.get_event_state("sled")
            return {
                "active": False,
                "ended": True,
                "event_key": "sled",
                "reason": st.get("status_reason") or "ended",
                "message": "Событие «Санки» завершено",
            }
        try:
            resp = await self._http.get("/api/sani/state")
            if getattr(resp, "status_code", 200) in (404, 410):
                await event_lifecycle_service.mark_event_ended("sled", reason="endpoint_404")
                return {
                    "active": False,
                    "ended": True,
                    "event_key": "sled",
                    "reason": "endpoint_404",
                    "message": "Событие «Санки» завершено",
                }
            resp.raise_for_status()
            data = resp.json()
            out = data if isinstance(data, dict) else {}
            if not bypass_lifecycle:
                await event_lifecycle_service.sync_from_state_payload("sled", out)
            return out
        except Exception as exc:
            resp_obj = getattr(exc, "response", None)
            if resp_obj is not None and getattr(resp_obj, "status_code", None) in (404, 410):
                await event_lifecycle_service.mark_event_ended("sled", reason="endpoint_404")
                return {
                    "active": False,
                    "ended": True,
                    "event_key": "sled",
                    "reason": "endpoint_404",
                    "message": "Событие «Санки» завершено",
                }
            raise

    async def get_config(self, force: bool = False) -> Dict[str, Any]:
        global _SLED_CONFIG_CACHE, _SLED_CONFIG_CACHE_TS
        now_m = time.monotonic()
        if not force and _SLED_CONFIG_CACHE is not None and (now_m - _SLED_CONFIG_CACHE_TS) < SLED_CONFIG_TTL_SEC:
            return copy.deepcopy(_SLED_CONFIG_CACHE)

        loop_id = id(asyncio.get_running_loop())
        lock = _SLED_CONFIG_LOCKS.get(loop_id)
        if lock is None:
            lock = asyncio.Lock()
            _SLED_CONFIG_LOCKS[loop_id] = lock

        async with lock:
            now_m = time.monotonic()
            if not force and _SLED_CONFIG_CACHE is not None and (now_m - _SLED_CONFIG_CACHE_TS) < SLED_CONFIG_TTL_SEC:
                return copy.deepcopy(_SLED_CONFIG_CACHE)
            resp = await self._http.get("/api/sani/config")
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and data:
                _SLED_CONFIG_CACHE = copy.deepcopy(data)
                _SLED_CONFIG_CACHE_TS = time.monotonic()
                return copy.deepcopy(_SLED_CONFIG_CACHE)
            return data if isinstance(data, dict) else {}

    async def start_race(self) -> Dict[str, Any]:
        resp = await self._http.post("/api/sani/race/start", json={})
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def select_boost(self, push_power: Any) -> Dict[str, Any]:
        boost_id = resolve_boost_id(push_power)
        resp = await self._http.post("/api/sani/race/boost", json={"boostId": boost_id})
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def finish_race(self) -> Dict[str, Any]:
        resp = await self._http.post("/api/sani/race/result", json={})
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def buy_sled(self, sled_id: int) -> Dict[str, Any]:
        """Покупка санок строго за шестеренки (детальки) через POST /api/sani/shop/sled."""
        resp = await self._http.post("/api/sani/shop/sled", json={"sledId": int(sled_id)})
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def buy_part(self, part_id: int) -> Dict[str, Any]:
        """Покупка/установка детали саней строго за шестеренки через POST /api/sani/shop/part."""
        resp = await self._http.post("/api/sani/shop/part", json={"partId": int(part_id)})
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}
