"""
Модуль парсинга, калькулятора затрат и безопасного выполнения комбо боссов.

Контракты проверены по bundle.js (class Zr / applyComboState / IR):
- Режимы комбо: "pacansky", "blotnoy", "avtoritetny".
- При старте боя POST /api/boss/start-attack принимает {"bossId", "mode", "comboMode"}.
- Игровой сервер НЕ отдает неразгаданные последовательности комбо без атак:
  в /api/boss/bootstrap и /api/boss/use-weapon сервер возвращает `combo.revealed`
  и `combo.lastOutcome` ("hit" / "completed").
- Сброс перезарядки рукопашного удара: POST /api/boss/restore-free-hit {"weaponType": PascalCase} (3 руб.).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import time
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.combo_repo import (
    current_msk_date,
    get_daily_combos,
    purge_old_daily_combos,
    upsert_daily_combo,
)
from core.game_action_feedback import classify_game_action_feedback, is_expected_game_rejection

logger = logging.getLogger(__name__)

VALID_COMBO_MODES = ("pacansky", "blotnoy", "avtoritetny")

COMBO_MODE_RU_LABELS: Dict[str, str] = {
    "pacansky": "Пацанское",
    "blotnoy": "Блатное",
    "avtoritetny": "Авторитетное",
}


def format_combo_mode_ru(mode: Optional[str]) -> str:
    """Возвращает русское название режима комбо без сырых английских ключей."""
    norm = str(mode or "").strip().lower()
    return COMBO_MODE_RU_LABELS.get(norm, "Авторитетное")

COMBO_WEAPON_COSTS: Dict[str, int] = {
    "poison": 18,
    "gunshot": 5,
    "knife": 4,
}
COMBO_MELEE_RESET_COST: int = 3
COMBO_MELEE_KEYS = ("punchChest", "kickBalls", "pokeEyes", "kneeEar")

COMBO_STEP_LABELS_RU: Dict[str, str] = {
    "poison": "Яд",
    "gunshot": "Самопал",
    "knife": "Финка",
    "punchChest": "В грудь",
    "kickBalls": "В пах",
    "pokeEyes": "В глаз",
    "kneeEar": "В ухо",
}

COMBO_STEP_PASCAL: Dict[str, str] = {
    "punchChest": "PunchChest",
    "kickBalls": "KickBalls",
    "pokeEyes": "PokeEyes",
    "kneeEar": "KneeEar",
    "poison": "Poison",
    "gunshot": "Gunshot",
    "knife": "Knife",
}


def normalize_combo_step(raw_step: Any) -> str:
    """Нормализует код удара комбо по правилам IR(t) из bundle.js."""
    s = str(raw_step or "").strip()
    compact = s.replace("_", "").replace("-", "").replace(" ", "").lower()
    mapping = {
        "punchchest": "punchChest",
        "kickballs": "kickBalls",
        "pokeeyes": "pokeEyes",
        "kneeear": "kneeEar",
        "samopal": "gunshot",
        "gun": "gunshot",
        "gunshot": "gunshot",
        "finka": "knife",
        "knife": "knife",
        "yad": "poison",
        "poison": "poison",
    }
    return mapping.get(compact, s)


def normalize_combo_mode(raw: Optional[str]) -> Optional[str]:
    """Нормализует режим комбо (pacansky / blotnoy / avtoritetny) или возвращает None."""
    val = str(raw or "").strip().lower()
    if not val:
        return None
    aliases = {
        "pacansky": "pacansky",
        "пацанский": "pacansky",
        "blotnoy": "blotnoy",
        "blatnoy": "blotnoy",
        "блатной": "blotnoy",
        "avtoritetny": "avtoritetny",
        "avtoritetniy": "avtoritetny",
        "авторитетный": "avtoritetny",
    }
    norm = aliases.get(val, val)
    return norm if norm in VALID_COMBO_MODES else None


def is_boss_combo_supported(boss_meta: Optional[Dict[str, Any]], combo_mode: Optional[str] = None) -> bool:
    """Проверяет по данным каталога (поле combos / comboModes), есть ли у босса механика комбо."""
    if not isinstance(boss_meta, dict):
        return False
    combos_map = boss_meta.get("combos") or boss_meta.get("comboModes")
    if not isinstance(combos_map, dict) or not combos_map:
        return False
    if combo_mode is not None:
        mk = normalize_combo_mode(combo_mode)
        return bool(mk and mk in combos_map and isinstance(combos_map.get(mk), dict))
    return any(
        normalize_combo_mode(k) in VALID_COMBO_MODES and isinstance(v, dict)
        for k, v in combos_map.items()
    )


def get_combo_supported_boss_ids() -> set[int]:
    """Возвращает множество boss_id, у которых в каталоге игры реально есть механика комбо."""
    from client.api.boss import FALLBACK_BOSSES, _load_bosses_catalog
    catalog = _load_bosses_catalog() or FALLBACK_BOSSES
    return {
        int(b["id"])
        for b in catalog
        if isinstance(b, dict) and b.get("id") is not None and is_boss_combo_supported(b)
    }


def calculate_combo_cost_rubles(
    sequence: List[Any],
    melee_cooldowns: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Рассчитывает точную стоимость серии ударов комбо в рублях:
    - poison (Яд): 18 руб. за удар
    - gunshot (Самопал): 5 руб. за удар
    - knife (Финка): 4 руб. за удар
    - Рукопашные (punchChest, kickBalls, pokeEyes, kneeEar):
      1-е применение конкретного типа = 0 руб. (если не на КД), каждое повторное (или на КД) = 3 руб.
    """
    steps = [normalize_combo_step(x) for x in (sequence or []) if str(x or "").strip()]
    poison_cnt = 0
    gunshot_cnt = 0
    knife_cnt = 0
    melee_counts: Dict[str, int] = {}
    melee_resets = 0
    cds = melee_cooldowns if isinstance(melee_cooldowns, dict) else {}

    for st in steps:
        if st == "poison":
            poison_cnt += 1
        elif st == "gunshot":
            gunshot_cnt += 1
        elif st == "knife":
            knife_cnt += 1
        elif st in COMBO_MELEE_KEYS:
            prev = melee_counts.get(st, 0)
            on_cd = int(cds.get(st) or 0) > 0
            if prev >= 1 or (prev == 0 and on_cd):
                melee_resets += 1
            melee_counts[st] = prev + 1

    poison_rub = poison_cnt * COMBO_WEAPON_COSTS["poison"]
    gunshot_rub = gunshot_cnt * COMBO_WEAPON_COSTS["gunshot"]
    knife_rub = knife_cnt * COMBO_WEAPON_COSTS["knife"]
    melee_rub = melee_resets * COMBO_MELEE_RESET_COST
    total = poison_rub + gunshot_rub + knife_rub + melee_rub

    items: List[Dict[str, Any]] = []
    if poison_cnt:
        items.append({"key": "poison", "label": "Яд", "count": poison_cnt, "unit_rubles": 18, "rubles": poison_rub})
    if gunshot_cnt:
        items.append({"key": "gunshot", "label": "Самопал", "count": gunshot_cnt, "unit_rubles": 5, "rubles": gunshot_rub})
    if knife_cnt:
        items.append({"key": "knife", "label": "Финка", "count": knife_cnt, "unit_rubles": 4, "rubles": knife_rub})
    if melee_resets:
        items.append({"key": "melee_reset", "label": "Сброс КД рукопашки", "count": melee_resets, "unit_rubles": 3, "rubles": melee_rub})

    return {
        "total_rubles": total,
        "breakdown": {
            "steps_count": len(steps),
            "poison_count": poison_cnt,
            "gunshot_count": gunshot_cnt,
            "knife_count": knife_cnt,
            "melee_resets_count": melee_resets,
            "melee_counts": melee_counts,
            "items": items,
        },
    }


def _extract_combo_sequence_from_payload(combo_payload: Dict[str, Any]) -> List[str]:
    """Извлекает полную разгаданную последовательность из объекта combo (если она завершена или полностью открыта)."""
    if not isinstance(combo_payload, dict):
        return []
    inner = combo_payload.get("combo") if isinstance(combo_payload.get("combo"), dict) else combo_payload
    revealed = inner.get("revealed")
    if not isinstance(revealed, list):
        revealed = combo_payload.get("revealed")
    if not isinstance(revealed, list) or not revealed:
        return []
    req = int(combo_payload.get("comboRequiredHits") or combo_payload.get("required") or inner.get("required") or 0)
    last_outcome = str(inner.get("lastOutcome") or combo_payload.get("lastOutcome") or "").strip().lower()
    if last_outcome == "completed" or (req > 0 and len(revealed) >= req):
        return [normalize_combo_step(x) for x in revealed if str(x or "").strip()]
    return []


async def record_live_combo_progress(
    engine: Optional[AsyncEngine],
    boss_id: int,
    boss_name: str,
    combo_payload: Optional[Dict[str, Any]],
    solver_name: Optional[str] = None,
) -> bool:
    """Если в бою полностью разгадано комбо, сохраняет его в общую суточную базу платформы."""
    if engine is None or not isinstance(combo_payload, dict) or not boss_id:
        return False
    seq = _extract_combo_sequence_from_payload(combo_payload)
    if not seq:
        return False
    c_mode = str(
        combo_payload.get("selectedComboType")
        or combo_payload.get("selectedType")
        or combo_payload.get("comboMode")
        or ""
    ).strip().lower()
    if c_mode not in VALID_COMBO_MODES:
        return False

    from client.api.boss import _load_bosses_catalog
    catalog = _load_bosses_catalog()
    b_meta = next((b for b in catalog if int(b.get("id") or 0) == int(boss_id)), None)
    rewards = ((b_meta or {}).get("combos") or {}).get(c_mode) or {}
    final_name = boss_name or (b_meta or {}).get("name") or f"Босс #{boss_id}"
    cost_info = calculate_combo_cost_rubles(seq)

    await upsert_daily_combo(
        engine,
        day_msk=current_msk_date(),
        boss_id=int(boss_id),
        boss_name=final_name,
        combo_mode=c_mode,
        sequence=seq,
        rewards=rewards,
        cost_rubles=cost_info["total_rubles"],
        cost_breakdown=cost_info["breakdown"],
        source="solved_live",
        solver_name=solver_name,
    )
    logger.info("[COMBO] Записана разгаданная комбинация boss_id=%s (%s) mode=%s (%d шагов)", boss_id, final_name, c_mode, len(seq))
    return True


async def sync_daily_combos_from_game(
    engine: Optional[AsyncEngine],
    *,
    lifecycle_manager: Optional[Any] = None,
    http_client: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Ежедневная синхронизация (00:00 МСК и фоновый поллинг):
    1) Удаляет устаревшие записи прошлых суток (day_msk < today_msk).
    2) Инициализирует записи на сегодня для всех боссов с comboModes из каталога.
    3) Опрашивает живого клиента (/api/boss/bootstrap и /api/boss/list) БЕЗ траты оружия
       для сбора доступных разгаданных комбинаций в общую базу.
    """
    if engine is None:
        return {"success": False, "error": "db_engine_unavailable"}

    today_msk = current_msk_date()
    purged = await purge_old_daily_combos(engine, today_msk=today_msk)

    from client.api.boss import _load_bosses_catalog, BossAPI
    catalog = _load_bosses_catalog()
    seeded_count = 0
    for b in catalog:
        combos_map = b.get("combos")
        if not isinstance(combos_map, dict) or not combos_map:
            continue
        bid = int(b.get("id") or 0)
        bname = str(b.get("name") or f"Босс #{bid}")
        for mode_key, mode_meta in combos_map.items():
            mk = str(mode_key or "").strip().lower()
            if mk not in VALID_COMBO_MODES or not isinstance(mode_meta, dict):
                continue
            await upsert_daily_combo(
                engine,
                day_msk=today_msk,
                boss_id=bid,
                boss_name=bname,
                combo_mode=mk,
                sequence=[],
                rewards=mode_meta,
                cost_rubles=0,
                cost_breakdown={},
                source="pending",
            )
            seeded_count += 1

    from core.catalog_sync import CatalogSyncService
    clients_list, checked = CatalogSyncService._iter_active_http_clients(
        lifecycle_manager=lifecycle_manager,
        explicit_client=http_client,
    )
    solved_from_api = 0
    client_found = len(clients_list) > 0

    for acc_id, client in clients_list[:3]:
        try:
            b_api = BossAPI(client)
            boot = await b_api.get_bootstrap(force=True)
            sess = boot.get("session") or {}
            b_id = int(sess.get("bossId") or 0)
            b_title = str(sess.get("title") or "")
            if b_id and boot.get("combo"):
                if await record_live_combo_progress(engine, b_id, b_title, boot.get("combo"), solver_name=f"account_{acc_id or 1}"):
                    solved_from_api += 1
            # Также проверяем список боссов на случай раскрытых комбинаций в ответе сервера
            for cid in (1, 2, 3, 4):
                try:
                    lst_res = await b_api.get_boss_list(category_id=cid)
                    if not isinstance(lst_res, dict):
                        continue
                    for item in (lst_res.get("bosses") or lst_res.get("items") or []):
                        if not isinstance(item, dict):
                            continue
                        bd = item.get("boss") if isinstance(item.get("boss"), dict) else item
                        bid_item = int(bd.get("id") or bd.get("bossId") or 0)
                        bname_item = str(bd.get("name") or "")
                        if bid_item and isinstance(item.get("combo"), dict):
                            if await record_live_combo_progress(engine, bid_item, bname_item, item.get("combo")):
                                solved_from_api += 1
                except Exception:
                    continue
            if solved_from_api > 0:
                break
        except Exception as exc:
            logger.debug("[COMBO_SYNC] Ошибка опроса клиента acc_id=%s: %s", acc_id, exc)

    rows = await get_daily_combos(engine, day_msk=today_msk)
    return {
        "success": True,
        "day_msk": today_msk,
        "purged_old": purged,
        "seeded_slots": seeded_count,
        "solved_from_api": solved_from_api,
        "total_today": len(rows),
        "solved_today": sum(1 for r in rows if r.get("is_solved")),
        "client_found": client_found,
        "checked_runtimes": checked,
    }


_COMBO_EXEC_LOCKS: Dict[int, asyncio.Lock] = {}

_RESOURCE_LABELS_RU: Dict[str, str] = {
    "poison": "Яд",
    "gunshot": "Самопал",
    "knife": "Финка",
    "rubles": "Рубли",
}

_MODE_LABELS_RU: Dict[str, str] = {
    "pacansky": "Пацанский",
    "blotnoy": "Блатной",
    "avtoritetny": "Авторитетный",
    "odin": "В одного",
}


def get_combo_exec_lock(account_id: int) -> asyncio.Lock:
    """Возвращает per-account asyncio.Lock для предотвращения двойного запуска комбо."""
    aid = int(account_id or 1)
    lock = _COMBO_EXEC_LOCKS.get(aid)
    if lock is None:
        lock = asyncio.Lock()
        _COMBO_EXEC_LOCKS[aid] = lock
    return lock


_WEAPON_FIELD_ALIASES: Dict[str, tuple] = {
    "poison": ("poison", "poisonCount", "poison_count", "yad"),
    "gunshot": ("gunshot", "gunshotCount", "gunshot_count", "gun", "shot", "samopal"),
    "knife": ("knife", "knifeCount", "knife_count", "shilo", "finka"),
}
_WEAPON_ITEM_KEY_MAP: Dict[str, str] = {
    alias.lower(): canon
    for canon, aliases in _WEAPON_FIELD_ALIASES.items()
    for alias in aliases
}


def _extract_int_val(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    if isinstance(raw, dict):
        for sub_k in ("count", "amount", "quantity", "available", "owned", "value"):
            if sub_k in raw and raw[sub_k] is not None:
                parsed = _extract_int_val(raw[sub_k])
                if parsed is not None:
                    return parsed
        return None
    s = str(raw).strip()
    if s and s.lstrip("-").isdigit():
        return max(0, int(s))
    return None


def _extract_weapons_inventory(weapons_payload: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """Извлекает доступное количество платного оружия из ответа /api/boss/weapons, /api/player/me или bootstrap."""
    out: Dict[str, int] = {}
    if not isinstance(weapons_payload, dict):
        return out

    sources: List[Any] = [
        weapons_payload.get("inventory"),
        weapons_payload.get("counts"),
        weapons_payload.get("weapons"),
        weapons_payload.get("items"),
        weapons_payload.get("resources"),
        weapons_payload.get("data"),
        weapons_payload.get("player"),
        weapons_payload.get("playerStats"),
        weapons_payload,
    ]
    nested_data = weapons_payload.get("data")
    if isinstance(nested_data, dict):
        sources.extend([
            nested_data.get("inventory"),
            nested_data.get("counts"),
            nested_data.get("weapons"),
            nested_data.get("items"),
            nested_data.get("resources"),
        ])

    for src in sources:
        if isinstance(src, dict):
            src_low = {str(k).strip().lower(): v for k, v in src.items()}
            for canon, aliases in _WEAPON_FIELD_ALIASES.items():
                if canon in out:
                    continue
                for alias in aliases:
                    val_raw = src_low.get(alias.lower())
                    if val_raw is not None:
                        val = _extract_int_val(val_raw)
                        if val is not None:
                            out[canon] = val
                            break
        elif isinstance(src, list):
            for entry in src:
                if not isinstance(entry, dict):
                    continue
                raw_name = (
                    entry.get("key")
                    or entry.get("type")
                    or entry.get("weapon")
                    or entry.get("id")
                    or entry.get("slug")
                    or entry.get("name")
                )
                canon = _WEAPON_ITEM_KEY_MAP.get(str(raw_name or "").strip().lower())
                if not canon or canon in out:
                    continue
                val = _extract_int_val(entry)
                if val is not None:
                    out[canon] = val
    return out


def _parse_ts_epoch(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return v / 1000.0 if v > 1e12 else v
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _extract_melee_cooldowns(
    weapons_payload: Optional[Dict[str, Any]],
    bootstrap_payload: Optional[Dict[str, Any]] = None,
    *,
    now_epoch: Optional[float] = None,
) -> Dict[str, int]:
    """Извлекает оставшиеся секунды КД для 4 рукопашных ударов (0 = готов прямо сейчас)."""
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    out: Dict[str, int] = {k: 0 for k in COMBO_MELEE_KEYS}
    payloads = [p for p in (weapons_payload, bootstrap_payload) if isinstance(p, dict)]
    if not payloads:
        return out

    key_pairs = (
        ("punchChest", "lastPunchChestTime", "punchChestCooldownSec"),
        ("kickBalls", "lastKickBallsTime", "kickBallsCooldownSec"),
        ("pokeEyes", "lastPokeEyesTime", "pokeEyesCooldownSec"),
        ("kneeEar", "lastKneeEarTime", "kneeEarCooldownSec"),
    )

    for w_key, last_key, cd_sec_key in key_pairs:
        best_rem = 0
        for p in payloads:
            for container in (p, p.get("melee"), p.get("cooldowns"), p.get("weapons")):
                if not isinstance(container, dict):
                    continue
                entry = container.get(w_key)
                if isinstance(entry, dict):
                    if entry.get("isReady") is True:
                        best_rem = max(best_rem, 0)
                        continue
                    for rem_k in ("cooldownLeft", "cooldownSec", "cooldownSeconds", "cooldown", "remainingSec"):
                        if rem_k in entry and entry[rem_k] is not None:
                            rv = _extract_int_val(entry[rem_k])
                            if rv is not None:
                                best_rem = max(best_rem, rv)
                                break
                    for until_k in ("cooldownUntil", "availableAt", "nextAvailableAt", "readyAt"):
                        if until_k in entry and entry[until_k] is not None:
                            ets = _parse_ts_epoch(entry[until_k])
                            if ets is not None:
                                best_rem = max(best_rem, max(0, int(ets - now_ts)))

            cd_total = 28800
            for cd_src in (p, p.get("cooldowns")):
                if isinstance(cd_src, dict) and cd_src.get(cd_sec_key) is not None:
                    cv = _extract_int_val(cd_src.get(cd_sec_key))
                    if cv and cv > 0:
                        cd_total = cv
                        break

            last_ts = None
            for ts_src in (p, p.get("meleeTimestamps")):
                if isinstance(ts_src, dict) and ts_src.get(last_key):
                    last_ts = _parse_ts_epoch(ts_src.get(last_key))
                    if last_ts is not None:
                        break
            if last_ts is not None:
                rem = int((last_ts + cd_total) - now_ts)
                if rem > 0:
                    best_rem = max(best_rem, rem)
        out[w_key] = best_rem
    return out


def extract_active_battle_info(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Нормализует активный бой, режим боя, выбранный режим комбо, прогресс и награду."""
    empty = {
        "boss_id": 0,
        "boss_name": "",
        "mode": None,
        "combo_mode": None,
        "combo_completed": False,
        "combo_revealed_count": 0,
        "has_pending_reward": False,
    }
    if not isinstance(payload, dict):
        return empty
    sess = payload.get("session") or payload.get("currentBattle") or payload.get("activeBoss") or payload.get("battle") or {}
    if not isinstance(sess, dict):
        sess = {}
    combo_st = payload.get("combo") if isinstance(payload.get("combo"), dict) else (
        payload.get("comboState") if isinstance(payload.get("comboState"), dict) else {}
    )
    inner_combo = combo_st.get("combo") if isinstance(combo_st.get("combo"), dict) else {}
    sess_combo = sess.get("combo") if isinstance(sess.get("combo"), dict) else {}

    boss_id = int(sess.get("bossId") or sess.get("id") or 0)
    boss_name = str(sess.get("title") or sess.get("bossName") or sess.get("name") or "")
    mode_raw = str(sess.get("mode") or "").strip().lower() or None

    # Уровень 1: явное поле режима комбо в API (включая вложенный combo_st.combo из bundle.js)
    raw_cm = (
        combo_st.get("selectedComboType")
        or combo_st.get("selectedType")
        or combo_st.get("comboMode")
        or combo_st.get("mode")
        or combo_st.get("difficulty")
        or inner_combo.get("selectedComboType")
        or inner_combo.get("selectedType")
        or inner_combo.get("comboMode")
        or inner_combo.get("mode")
        or sess_combo.get("selectedComboType")
        or sess_combo.get("selectedType")
        or sess_combo.get("comboMode")
        or sess_combo.get("mode")
        or sess_combo.get("difficulty")
        or sess.get("comboMode")
        or sess.get("selectedComboType")
        or payload.get("selectedComboType")
        or payload.get("selectedType")
        or payload.get("comboMode")
    )
    combo_mode = normalize_combo_mode(raw_cm)
    if combo_mode is None and isinstance(raw_cm, int) and raw_cm in (1, 2, 3):
        combo_mode = {1: "pacansky", 2: "blotnoy", 3: "avtoritetny"}[raw_cm]

    revealed = (
        inner_combo.get("revealed")
        if isinstance(inner_combo.get("revealed"), list)
        else (
            combo_st.get("revealed")
            if isinstance(combo_st.get("revealed"), list)
            else (
                sess_combo.get("revealed")
                if isinstance(sess_combo.get("revealed"), list)
                else (payload.get("revealed") if isinstance(payload.get("revealed"), list) else None)
            )
        )
    )
    revealed_count = (
        len(revealed)
        if isinstance(revealed, list)
        else int(
            inner_combo.get("revealedCount")
            or combo_st.get("revealedCount")
            or inner_combo.get("hitsCount")
            or combo_st.get("hitsCount")
            or inner_combo.get("progress")
            or combo_st.get("progress")
            or 0
        )
    )
    req_hits = int(
        combo_st.get("comboRequiredHits")
        or combo_st.get("required")
        or combo_st.get("total")
        or inner_combo.get("comboRequiredHits")
        or inner_combo.get("required")
        or inner_combo.get("total")
        or sess_combo.get("total")
        or payload.get("comboRequiredHits")
        or sess_combo.get("required")
        or 0
    )

    # Уровень 2: детерминированное сопоставление по длине combo.total / наградам для данного boss_id
    b_meta = None
    if boss_id > 0:
        from client.api.boss import _load_bosses_catalog
        b_meta = next((b for b in _load_bosses_catalog() if int(b.get("id") or 0) == boss_id), None)

    combos_meta = (b_meta or {}).get("combos") if isinstance((b_meta or {}).get("combos"), dict) else None
    if combo_mode is None and combos_meta:
        if req_hits > 0:
            for mk, mv in combos_meta.items():
                if isinstance(mv, dict) and int(mv.get("length") or 0) == req_hits:
                    combo_mode = normalize_combo_mode(mk)
                    break
        if combo_mode is None:
            rew_auth = int(
                (combo_st.get("rewards") or {}).get("authority")
                if isinstance(combo_st.get("rewards"), dict)
                else (combo_st.get("authority") or 0)
            )
            if rew_auth > 0:
                for mk, mv in combos_meta.items():
                    if isinstance(mv, dict) and int(mv.get("authority") or 0) == rew_auth:
                        combo_mode = normalize_combo_mode(mk)
                        break

    # Уровень 3: игровой дефолт "pacansky" для 11 комбо-боссов (в игре нельзя снять галочку комбо)
    if combo_mode is None and boss_id > 0 and combos_meta:
        combo_mode = "pacansky"

    last_out = str(
        inner_combo.get("lastOutcome")
        or combo_st.get("lastOutcome")
        or sess_combo.get("lastOutcome")
        or payload.get("lastOutcome")
        or ""
    ).strip().lower()
    st_str = str(
        inner_combo.get("status")
        or combo_st.get("status")
        or sess_combo.get("status")
        or ""
    ).strip().lower()
    cur_step = int(inner_combo.get("currentStep") or combo_st.get("currentStep") or sess_combo.get("currentStep") or 0)
    tot_steps = int(inner_combo.get("totalSteps") or combo_st.get("totalSteps") or sess_combo.get("totalSteps") or 0)
    combo_completed = bool(
        inner_combo.get("completed")
        or inner_combo.get("isCompleted")
        or inner_combo.get("finished")
        or inner_combo.get("isFinished")
        or inner_combo.get("rewardClaimed")
        or combo_st.get("completed")
        or combo_st.get("isCompleted")
        or combo_st.get("finished")
        or combo_st.get("isFinished")
        or combo_st.get("rewardClaimed")
        or sess_combo.get("completed")
        or sess_combo.get("isCompleted")
        or sess_combo.get("finished")
        or sess_combo.get("isFinished")
        or sess_combo.get("rewardClaimed")
        or st_str in ("completed", "finished", "done")
        or last_out == "completed"
        or (req_hits > 0 and revealed_count >= req_hits)
        or (tot_steps > 0 and cur_step >= tot_steps)
    )

    return {
        "boss_id": boss_id,
        "boss_name": boss_name,
        "mode": mode_raw,
        "combo_mode": combo_mode,
        "combo_completed": combo_completed,
        "combo_revealed_count": revealed_count,
        "has_pending_reward": bool(payload.get("hasReward", False)),
    }


def calculate_personal_combo_cost(
    sequence: List[Any],
    user_context: Optional[Dict[str, Any]],
    *,
    revealed_count: int = 0,
) -> Dict[str, Any]:
    """Рассчитывает индивидуальные затраты пользователя с учетом инвентаря оружия, КД рукопашки и остатка шагов."""
    seq = [normalize_combo_step(x) for x in (sequence or []) if str(x or "").strip()]
    ctx = user_context if isinstance(user_context, dict) else {}
    melee_cds = ctx.get("melee_cooldowns") if isinstance(ctx.get("melee_cooldowns"), dict) else None
    base_rubles = int(calculate_combo_cost_rubles(seq, melee_cooldowns=melee_cds).get("total_rubles") or 0)

    rev = max(0, int(revealed_count or 0))
    eff_seq = seq[rev:] if (rev > 0 and rev <= len(seq)) else ([] if rev > len(seq) else seq)
    rem_bd = calculate_combo_cost_rubles(eff_seq, melee_cooldowns=melee_cds).get("breakdown") or {}

    need = {
        "poison": int(rem_bd.get("poison_count") or 0),
        "gunshot": int(rem_bd.get("gunshot_count") or 0),
        "knife": int(rem_bd.get("knife_count") or 0),
    }
    melee_resets = int(rem_bd.get("melee_resets_count") or 0)
    melee_reset_rubles = melee_resets * COMBO_MELEE_RESET_COST

    if ctx.get("context_ready") is False or not ctx:
        return {
            "available": False,
            "base_rubles": base_rubles,
            "personal_rubles": base_rubles,
            "melee_reset_rubles": melee_reset_rubles,
            "missing_weapons_rubles": 0,
            "saved_rubles": 0,
            "melee_resets": melee_resets,
            "weapons_to_spend": {"poison": 0, "gunshot": 0, "knife": 0},
            "weapons_missing": {"poison": 0, "gunshot": 0, "knife": 0},
            "remaining_steps": len(eff_seq),
        }

    weapons = ctx.get("weapons") if isinstance(ctx.get("weapons"), dict) else {}
    weapons_to_spend: Dict[str, int] = {}
    weapons_missing: Dict[str, int] = {}
    missing_weapons_rubles = 0

    for w in ("poison", "gunshot", "knife"):
        owned = max(0, int(weapons.get(w) or 0))
        nw = need[w]
        weapons_to_spend[w] = min(owned, nw)
        miss = max(0, nw - owned)
        weapons_missing[w] = miss
        missing_weapons_rubles += miss * COMBO_WEAPON_COSTS[w]

    personal_rubles = melee_reset_rubles + missing_weapons_rubles
    saved_rubles = max(0, base_rubles - personal_rubles)

    return {
        "available": True,
        "base_rubles": base_rubles,
        "personal_rubles": personal_rubles,
        "melee_reset_rubles": melee_reset_rubles,
        "missing_weapons_rubles": missing_weapons_rubles,
        "saved_rubles": saved_rubles,
        "melee_resets": melee_resets,
        "weapons_to_spend": weapons_to_spend,
        "weapons_missing": weapons_missing,
        "remaining_steps": len(eff_seq),
    }


def _norm_set_label(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    for prefix in ("комплект", "набор", "сет"):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    return s.strip(' "\'«»„“')


def normalize_combo_rewards(
    raw_rewards: Optional[Dict[str, Any]],
    *,
    boss_id: int = 0,
    boss_name: str = "",
    combo_mode: Optional[str] = None,
    owned_tattoos: Optional[Any] = None,
    tattoo_catalog: Optional[List[Dict[str, Any]]] = None,
    clothing_catalog: Optional[List[Dict[str, Any]]] = None,
    reward_sets: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Нормализует награды комбо: ресурсы, ключи с босса, сеты наколок с owned/total и шмот."""
    base = dict(raw_rewards) if isinstance(raw_rewards, dict) else {}
    owned_set = {int(x) for x in (owned_tattoos or []) if str(x).isdigit()}

    # 1. Ключи с босса
    keys_out: List[Dict[str, Any]] = []
    seen_key_bids: set = set()

    def _add_key(k_bid: Any, k_bname: Any, k_cnt: Any, k_icon: Any = None) -> None:
        cnt = _extract_int_val(k_cnt)
        if not cnt or cnt <= 0:
            return
        bid_int = int(k_bid or boss_id or 0)
        if bid_int in seen_key_bids:
            return
        seen_key_bids.add(bid_int)
        bname_str = str(k_bname or boss_name or (f"Босс #{bid_int}" if bid_int else "Босс")).strip()
        keys_out.append({
            "boss_id": bid_int,
            "boss_name": bname_str,
            "count": cnt,
            "icon": str(k_icon or "assets/icons/keys.webp"),
        })

    raw_keys = base.get("keys")
    if isinstance(raw_keys, list):
        for ke in raw_keys:
            if isinstance(ke, dict):
                _add_key(
                    ke.get("boss_id") or ke.get("bossId") or ke.get("keyBossId"),
                    ke.get("boss_name") or ke.get("bossName") or ke.get("keyBossName") or ke.get("name"),
                    ke.get("count") or ke.get("amount") or ke.get("quantity") or 1,
                    ke.get("icon") or ke.get("iconUrl"),
                )
    elif isinstance(raw_keys, dict):
        _add_key(
            raw_keys.get("boss_id") or raw_keys.get("bossId") or raw_keys.get("keyBossId"),
            raw_keys.get("boss_name") or raw_keys.get("bossName") or raw_keys.get("keyBossName") or raw_keys.get("name"),
            raw_keys.get("count") or raw_keys.get("amount") or raw_keys.get("quantity") or 1,
            raw_keys.get("icon") or raw_keys.get("iconUrl"),
        )
    elif isinstance(raw_keys, (int, float)) and int(raw_keys) > 0:
        _add_key(
            base.get("keyBossId") or boss_id,
            base.get("keyBossName") or boss_name,
            int(raw_keys),
        )

    for k_alias in ("rewardKeys", "reward_keys", "key", "bossKey", "bossKeys"):
        rk = base.get(k_alias)
        if isinstance(rk, (int, float)) and int(rk) > 0:
            _add_key(
                base.get("keyBossId") or boss_id,
                base.get("keyBossName") or boss_name,
                int(rk),
            )
        elif isinstance(rk, dict):
            _add_key(
                rk.get("boss_id") or rk.get("bossId") or rk.get("keyBossId"),
                rk.get("boss_name") or rk.get("bossName") or rk.get("keyBossName") or rk.get("name"),
                rk.get("count") or rk.get("amount") or 1,
                rk.get("icon") or rk.get("iconUrl"),
            )
        elif isinstance(rk, list):
            for ke in rk:
                if isinstance(ke, dict):
                    _add_key(
                        ke.get("boss_id") or ke.get("bossId") or ke.get("keyBossId"),
                        ke.get("boss_name") or ke.get("bossName") or ke.get("keyBossName") or ke.get("name"),
                        ke.get("count") or ke.get("amount") or 1,
                        ke.get("icon") or ke.get("iconUrl"),
                    )

    for c_entry in (base.get("currencyChoice") or base.get("currencies") or []):
        if isinstance(c_entry, dict) and str(c_entry.get("type") or c_entry.get("currency") or "").lower() in ("keys", "key"):
            _add_key(
                c_entry.get("boss_id") or c_entry.get("bossId") or c_entry.get("keyBossId") or boss_id,
                c_entry.get("boss_name") or c_entry.get("bossName") or c_entry.get("keyBossName") or boss_name,
                c_entry.get("amount") or c_entry.get("count") or 1,
            )

    # Индекс каталога татуировок и одежды по нормализованному имени сета и ID
    sets_by_norm: Dict[str, List[Dict[str, Any]]] = {}
    tattoos_by_id: Dict[int, Dict[str, Any]] = {}
    clothing_by_id: Dict[int, Dict[str, Any]] = {}
    if tattoo_catalog is None or clothing_catalog is None:
        try:
            from core.catalog_cache import get_tattoo_clothing_cache
            tc_cache = get_tattoo_clothing_cache() or {}
            if tattoo_catalog is None:
                tattoo_catalog = tc_cache.get("tattoos") or []
            if clothing_catalog is None:
                clothing_catalog = tc_cache.get("clothing") or []
        except Exception:
            if tattoo_catalog is None:
                tattoo_catalog = []
            if clothing_catalog is None:
                clothing_catalog = []
    for t_row in (tattoo_catalog or []):
        if not isinstance(t_row, dict):
            continue
        tid_raw = t_row.get("id")
        if tid_raw is not None and str(tid_raw).isdigit():
            tattoos_by_id[int(tid_raw)] = t_row
        sn = _norm_set_label(t_row.get("setName"))
        if sn:
            sets_by_norm.setdefault(sn, []).append(t_row)
    for c_row in (clothing_catalog or []):
        if not isinstance(c_row, dict):
            continue
        cid_raw = c_row.get("id")
        if cid_raw is not None and str(cid_raw).isdigit():
            clothing_by_id[int(cid_raw)] = c_row

    # 2. Сеты наколок и 3. Шмот/предметы
    tattoo_sets_out: List[Dict[str, Any]] = []
    seen_set_names: set = set()
    items_out: List[Dict[str, Any]] = []

    def _add_tattoo_set(raw_s: Dict[str, Any]) -> None:
        raw_name = str(raw_s.get("setName") or raw_s.get("name") or raw_s.get("title") or "").strip()
        norm_name = _norm_set_label(raw_name)
        sid = str(raw_s.get("setId") or raw_s.get("tattooSetId") or raw_s.get("id") or raw_name or "set")
        dedup_key = norm_name or sid
        if not dedup_key or dedup_key in seen_set_names:
            return
        seen_set_names.add(dedup_key)

        matched_rows = sets_by_norm.get(norm_name, []) if norm_name else []
        total_cnt = int(
            raw_s.get("totalCount")
            or raw_s.get("total")
            or raw_s.get("setTotalCount")
            or raw_s.get("setTotal")
            or len(matched_rows)
            or 0
        )
        if matched_rows:
            owned_cnt = sum(1 for r in matched_rows if int(r.get("id") or 0) in owned_set)
            if total_cnt <= 0:
                total_cnt = len(matched_rows)
            sample = matched_rows[0]
            bonus = str(raw_s.get("bonusText") or raw_s.get("bonus") or raw_s.get("setDescription") or raw_s.get("description") or sample.get("setDescription") or "")
            icon = str(raw_s.get("icon") or raw_s.get("previewUrl") or raw_s.get("imageUrl") or sample.get("cardPreviewUrl") or sample.get("rewardPreviewUrl") or "")
            display_name = raw_name or str(sample.get("setName") or sid)
        else:
            owned_cnt = int(raw_s.get("owned") or raw_s.get("ownedCount") or raw_s.get("setOwned") or 0)
            bonus = str(raw_s.get("bonusText") or raw_s.get("bonus") or raw_s.get("setDescription") or raw_s.get("description") or "")
            icon = str(raw_s.get("icon") or raw_s.get("previewUrl") or raw_s.get("imageUrl") or "")
            display_name = raw_name or sid

        tattoo_sets_out.append({
            "id": sid,
            "name": display_name,
            "owned": owned_cnt,
            "total": total_cnt,
            "icon": icon or "assets/PrisonV3/Tattoos/kolsik.png",
            "bonus": bonus,
        })

    for s_key in ("tattoo_sets", "tattooSets", "tattooSet", "tattoo_pool", "tattooPool", "set"):
        sv = base.get(s_key)
        if isinstance(sv, dict):
            _add_tattoo_set(sv)
        elif isinstance(sv, list):
            for se in sv:
                if isinstance(se, dict):
                    _add_tattoo_set(se)

    norm_cm = normalize_combo_mode(combo_mode)
    if isinstance(reward_sets, list):
        for rs in reward_sets:
            if not isinstance(rs, dict):
                continue
            if str(rs.get("scope") or "").strip().lower() != "combo":
                continue
            rs_mode = normalize_combo_mode(rs.get("mode")) or str(rs.get("mode") or "").strip().lower()
            if norm_cm and rs_mode and rs_mode != norm_cm:
                continue
            if str(rs.get("kind") or "tattoo").strip().lower() == "tattoo":
                _add_tattoo_set(rs)

    for it_key in ("items", "loot", "drops"):
        raw_items = base.get(it_key)
        if isinstance(raw_items, dict):
            # Формат live /api/boss/list: combos[mode].items = {"tattoos": [...], "clothing": [...], "cameras": [...]}
            for t_it in (raw_items.get("tattoos") or []):
                if isinstance(t_it, dict):
                    tid = _extract_int_val(t_it.get("id") or t_it.get("tattooId"))
                    t_row = tattoos_by_id.get(tid) if tid else None
                    if t_row and t_row.get("setName"):
                        _add_tattoo_set({
                            "setName": t_row.get("setName"),
                            "setId": t_row.get("setId") or t_row.get("setName"),
                            "previewUrl": t_it.get("previewUrl") or "",
                        })
                    elif t_it.get("setName") or t_it.get("name"):
                        _add_tattoo_set(t_it)
                elif str(t_it).isdigit():
                    t_row = tattoos_by_id.get(int(t_it))
                    if t_row and t_row.get("setName"):
                        _add_tattoo_set({
                            "setName": t_row.get("setName"),
                            "setId": t_row.get("setId") or t_row.get("setName"),
                        })
            for c_it in (raw_items.get("clothing") or []):
                if isinstance(c_it, dict):
                    cid = _extract_int_val(c_it.get("id") or c_it.get("clothingId"))
                    c_row = clothing_by_id.get(cid) if cid else None
                    items_out.append({
                        "kind": "clothing",
                        "id": cid or c_it.get("id"),
                        "name": str(c_it.get("name") or (c_row or {}).get("name") or (c_row or {}).get("setName") or "Шмот"),
                        "count": max(1, int(c_it.get("count") or c_it.get("amount") or 1)),
                        "icon": str(c_it.get("icon") or c_it.get("previewUrl") or (c_row or {}).get("cardPreviewUrl") or (c_row or {}).get("imageUrl") or ""),
                    })
            for cam_it in (raw_items.get("cameras") or []):
                if isinstance(cam_it, dict):
                    cam_id = _extract_int_val(cam_it.get("id") or cam_it.get("cameraId"))
                    items_out.append({
                        "kind": "camera",
                        "id": cam_id or cam_it.get("id"),
                        "name": str(cam_it.get("name") or cam_it.get("title") or "Камера"),
                        "count": max(1, int(cam_it.get("count") or cam_it.get("amount") or 1)),
                        "icon": str(cam_it.get("icon") or cam_it.get("previewUrl") or cam_it.get("imageUrl") or ""),
                    })
            continue
        if not isinstance(raw_items, list):
            continue
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            kind = str(it.get("kind") or it.get("type") or "").strip().lower()
            if kind in ("keys", "key", "boss_key"):
                _add_key(
                    it.get("boss_id") or it.get("bossId") or it.get("keyBossId"),
                    it.get("boss_name") or it.get("bossName") or it.get("name"),
                    it.get("count") or it.get("amount") or 1,
                    it.get("icon") or it.get("iconUrl"),
                )
            elif kind in ("tattoo_pool", "tattoo_set", "tattooset", "set") or it.get("tattooSetId") or it.get("setId"):
                _add_tattoo_set(it)
            else:
                items_out.append({
                    "kind": kind or "item",
                    "id": it.get("id") or it.get("itemId") or it.get("clothingId") or it.get("cameraId"),
                    "name": str(it.get("name") or it.get("title") or it.get("setName") or "Предмет"),
                    "count": max(1, int(it.get("count") or it.get("amount") or 1)),
                    "icon": str(it.get("icon") or it.get("previewUrl") or it.get("imageUrl") or ""),
                })

    base["keys"] = keys_out
    base["tattoo_sets"] = tattoo_sets_out
    base["items"] = items_out
    return base


def compute_combo_execution_check(
    item: Dict[str, Any],
    user_context: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Рассчитывает per-account готовность ресурсов, ключей, лимитов и активного боя для карточки комбо."""
    seq = [normalize_combo_step(x) for x in (item.get("sequence") or []) if str(x or "").strip()]
    ctx = user_context if isinstance(user_context, dict) else {}
    context_ready = ctx.get("context_ready", True)
    weapons_have = ctx.get("weapons") if isinstance(ctx.get("weapons"), dict) else {}
    rubles_have_raw = ctx.get("rubles")
    melee_cds = ctx.get("melee_cooldowns") if isinstance(ctx.get("melee_cooldowns"), dict) else None

    boss_id = int(item.get("boss_id") or 0)
    boss_name = str(item.get("boss_name") or f"Босс #{boss_id}")
    combo_mode_raw = str(item.get("combo_mode") or "").strip().lower()
    combo_mode = normalize_combo_mode(combo_mode_raw) or combo_mode_raw

    from client.api.boss import _load_bosses_catalog
    b_meta = next((b for b in _load_bosses_catalog() if int(b.get("id") or 0) == boss_id), {}) or {}

    active = ctx.get("active_battle") if isinstance(ctx.get("active_battle"), dict) else {}
    active_bid = int(active.get("boss_id") or 0)
    active_bname = str(active.get("boss_name") or (f"Босс #{active_bid}" if active_bid else ""))
    active_cm = normalize_combo_mode(active.get("combo_mode"))
    combo_completed = bool(active.get("combo_completed", False))
    revealed_cnt = max(0, int(active.get("combo_revealed_count") or 0))
    has_pending_reward = bool(active.get("has_pending_reward", False))

    is_same_battle = bool(
        active_bid
        and active_bid == boss_id
        and active_cm is not None
        and combo_mode is not None
        and active_cm == combo_mode
    )

    eff_seq = seq
    if is_same_battle and revealed_cnt > 0:
        eff_seq = seq[revealed_cnt:] if revealed_cnt <= len(seq) else []

    if is_same_battle or melee_cds or not isinstance(item.get("cost_breakdown"), dict) or not item.get("cost_breakdown"):
        bd = calculate_combo_cost_rubles(eff_seq, melee_cooldowns=melee_cds).get("breakdown") or {}
    else:
        bd = item.get("cost_breakdown") or {}

    need_poison = int(bd.get("poison_count") or 0)
    need_gunshot = int(bd.get("gunshot_count") or 0)
    need_knife = int(bd.get("knife_count") or 0)
    need_resets = int(bd.get("melee_resets_count") or 0)
    need_rubles = int(need_resets * COMBO_MELEE_RESET_COST)

    required = {
        "poison": need_poison,
        "gunshot": need_gunshot,
        "knife": need_knife,
        "melee_resets": need_resets,
        "rubles": need_rubles,
    }

    bosses_meta = ctx.get("bosses") if isinstance(ctx.get("bosses"), dict) else {}
    b_ctx_raw = bosses_meta.get(str(boss_id))
    if not isinstance(b_ctx_raw, dict):
        b_ctx_raw = bosses_meta.get(boss_id)
    b_ctx = b_ctx_raw if isinstance(b_ctx_raw, dict) else {}
    owned_keys_raw = b_ctx.get("owned_keys") if "owned_keys" in b_ctx else b_ctx.get("available_keys")

    combo_extra_map = b_ctx.get("combo_extra_keys") if isinstance(b_ctx.get("combo_extra_keys"), dict) else (b_ctx.get("required_combo_keys") or {})
    req_combo_keys = int(
        combo_extra_map.get(combo_mode)
        or (combo_extra_map.get("blatnoy") if combo_mode == "blotnoy" else 0)
        or (((b_meta.get("combos") or {}).get(combo_mode) or {}).get("keys"))
        or (((b_meta.get("combos") or {}).get(combo_mode) or {}).get("keysCount"))
        or 0
    )
    req_fight_keys = int(
        b_ctx.get("required_keys")
        if b_ctx.get("required_keys") is not None
        else (
            ((b_ctx.get("required_keys_by_mode") or {}).get("pacansky"))
            or (((b_meta.get("modes") or {}).get("pacansky") or {}).get("keys"))
            or b_meta.get("requiredKeysCount")
            or 0
        )
    )
    total_keys_need = req_combo_keys + req_fight_keys
    daily_wins = int(b_ctx.get("daily_wins") or 0)
    daily_limit = int(b_ctx.get("daily_limit") or 0)
    keys_boss_name = str(b_ctx.get("keys_boss_name") or b_meta.get("requiredKeyBossName") or b_meta.get("keyBoss") or "")

    keys_required = 0 if is_same_battle else total_keys_need
    keys_owned = int(owned_keys_raw or 0) if owned_keys_raw is not None else 0

    personal_cost = calculate_personal_combo_cost(
        seq,
        ctx,
        revealed_count=(revealed_cnt if is_same_battle else 0),
    )

    if context_ready is False:
        return {
            "required": required,
            "personal_cost": personal_cost,
            "missing_resources": [],
            "has_enough_resources": False,
            "has_enough_keys": False,
            "keys_required": keys_required,
            "keys_owned": keys_owned,
            "keys_boss_name": keys_boss_name,
            "daily_wins": daily_wins,
            "daily_limit": daily_limit,
            "is_same_battle": is_same_battle,
            "is_same_active_battle": is_same_battle,
            "can_execute": False,
            "context_ready": False,
            "blocking_reason": "context_unavailable",
            "blocking_message": "Проверка ключей и ресурсов...",
        }

    missing_resources: List[Dict[str, Any]] = []
    for k, need_val in (("poison", need_poison), ("gunshot", need_gunshot), ("knife", need_knife)):
        if need_val > 0 and (k in weapons_have or bool(weapons_have)):
            have_val = int(weapons_have.get(k) or 0)
            if have_val < need_val:
                missing_resources.append({
                    "key": k,
                    "label": _RESOURCE_LABELS_RU[k],
                    "need": need_val,
                    "have": have_val,
                })
    if need_rubles > 0 and rubles_have_raw is not None:
        have_rub = int(rubles_have_raw or 0)
        if have_rub < need_rubles:
            missing_resources.append({
                "key": "rubles",
                "label": _RESOURCE_LABELS_RU["rubles"],
                "need": need_rubles,
                "have": have_rub,
            })

    has_enough_resources = len(missing_resources) == 0

    # Строгая проверка ключей без fail-open: если требуются ключи и нет активного боя, проверяем keys_owned >= keys_required
    has_enough_keys = True if (is_same_battle or keys_required <= 0) else (keys_owned >= keys_required)

    blocking_reason: Optional[str] = None
    blocking_message: Optional[str] = None
    mismatch_kind: Optional[str] = None
    can_execute = False

    if has_pending_reward:
        blocking_reason = "pending_reward"
        blocking_message = "Сначала заберите награду за прошлый бой"
    elif active_bid and not is_same_battle:
        blocking_reason = "battle_already_active"
        if active_bid == boss_id:
            if active_cm is None:
                mismatch_kind = "no_combo_mode"
                blocking_message = f"Бой с боссом «{active_bname}» запущен без режима комбо"
            else:
                mismatch_kind = "other_combo_mode"
                active_cm_ru = _MODE_LABELS_RU.get(active_cm, active_cm)
                blocking_message = f"В текущем бое выбран режим комбо «{active_cm_ru}»"
        else:
            blocking_message = f"Сейчас идет бой с боссом «{active_bname}»"
    elif is_same_battle and combo_completed:
        blocking_reason = "combo_already_completed"
        blocking_message = "Комбо в текущем бое уже пробито"
    elif not is_same_battle and daily_limit > 0 and daily_wins >= daily_limit:
        blocking_reason = "daily_limit_reached"
        blocking_message = f"Суточный лимит побед ({daily_wins}/{daily_limit})"
    elif not has_enough_keys:
        blocking_reason = "insufficient_keys"
        blocking_message = f"Ключи: нужно {keys_required} (есть {keys_owned})"
        if not has_enough_resources:
            blocking_message = f"{blocking_message}; не хватает ресурсов"
    elif not has_enough_resources:
        blocking_reason = "insufficient_resources"
        parts = [f"{m['label']} {m['need']} (есть {m['have']})" for m in missing_resources]
        blocking_message = f"Нужно: {', '.join(parts)}"
    else:
        can_execute = True

    return {
        "required": required,
        "personal_cost": personal_cost,
        "missing_resources": missing_resources,
        "has_enough_resources": has_enough_resources,
        "has_enough_keys": has_enough_keys,
        "keys_required": keys_required,
        "keys_owned": keys_owned,
        "keys_boss_name": keys_boss_name,
        "daily_wins": daily_wins,
        "daily_limit": daily_limit,
        "is_same_battle": is_same_battle,
        "is_same_active_battle": is_same_battle,
        "mismatch_kind": mismatch_kind,
        "combo_completed": combo_completed if is_same_battle else False,
        "can_execute": can_execute,
        "context_ready": True,
        "blocking_reason": blocking_reason,
        "blocking_message": blocking_message,
    }


def _build_melee_cooldown_map(
    weapons_state: Optional[Dict[str, Any]],
    bootstrap: Optional[Dict[str, Any]] = None,
) -> Dict[str, bool]:
    """Объединяет явные флаги cooldowns/meleeCooldowns и реальные таймстампы /api/boss/weapons."""
    cd_map: Dict[str, bool] = {}
    if isinstance(weapons_state, dict):
        raw_cd = weapons_state.get("cooldowns") or weapons_state.get("meleeCooldowns") or {}
        if isinstance(raw_cd, dict):
            for k, v in raw_cd.items():
                if v:
                    cd_map[str(k)] = True
    try:
        sec_map = extract_melee_cooldowns_sec(weapons_state, bootstrap)
        for k, rem_sec in sec_map.items():
            if int(rem_sec or 0) > 0:
                cd_map[k] = True
    except Exception:
        pass
    return cd_map


def _detect_revealed_step_count(
    boot: Optional[Dict[str, Any]],
    steps: List[str],
) -> int:
    """Определяет число уже засчитанных игрой шагов комбо по активному bootstrap."""
    if not isinstance(boot, dict) or not steps:
        return 0
    combo_state = boot.get("combo") if isinstance(boot.get("combo"), dict) else {}
    inner_combo = combo_state.get("combo") if isinstance(combo_state.get("combo"), dict) else {}
    for revealed_raw in (combo_state.get("revealed"), inner_combo.get("revealed")):
        if isinstance(revealed_raw, list) and revealed_raw:
            revealed_norm = [normalize_combo_step(x) for x in revealed_raw if str(x or "").strip()]
            if len(revealed_norm) <= len(steps) and steps[:len(revealed_norm)] == revealed_norm:
                return len(revealed_norm)
    b_info = extract_active_battle_info(boot)
    cnt = max(0, int(b_info.get("combo_revealed_count") or 0))
    return min(cnt, len(steps))


async def _fetch_player_rubles_for_combo(
    bootstrap: Optional[Dict[str, Any]],
    boss_api: Any,
    player_api: Optional[Any] = None,
) -> Optional[int]:
    """Извлекает актуальный баланс рублей: из bootstrap -> player_api -> fresh bootstrap."""
    def _extract_rub(src: Any) -> Optional[int]:
        if not isinstance(src, dict):
            return None
        for cur_map in (
            src.get("currencies"),
            (src.get("player") or {}).get("currencies") if isinstance(src.get("player"), dict) else None,
            src.get("resources"),
        ):
            if isinstance(cur_map, dict) and cur_map.get("rubles") is not None:
                try:
                    return int(cur_map.get("rubles") or 0)
                except (TypeError, ValueError):
                    pass
        if src.get("rubles") is not None:
            try:
                return int(src.get("rubles") or 0)
            except (TypeError, ValueError):
                pass
        return None

    rub = _extract_rub(bootstrap)
    if rub is not None:
        return rub

    if player_api is not None:
        for meth_name, kwargs in (("init_player", {"force": True}), ("get_me", {})):
            meth = getattr(player_api, meth_name, None)
            if meth is None:
                continue
            try:
                p_data = await meth(**kwargs)
                rub = _extract_rub(p_data)
                if rub is not None:
                    return rub
            except Exception as bal_err:
                logger.warning("[COMBO] Не удалось получить баланс рублей через player_api.%s: %s", meth_name, bal_err)

    if boss_api is not None and hasattr(boss_api, "get_bootstrap"):
        try:
            fresh_bs = await boss_api.get_bootstrap(force=True)
            rub = _extract_rub(fresh_bs)
            if rub is not None:
                return rub
        except Exception:
            pass
    return None


def _is_melee_cooldown_error(err_or_res: Any) -> bool:
    """Распознает ошибку КД рукопашного удара в ответе или исключении игры."""
    if isinstance(err_or_res, dict):
        text = f"{err_or_res.get('code') or ''} {err_or_res.get('error') or ''} {err_or_res.get('message') or ''}".lower()
    else:
        resp = getattr(err_or_res, "response", None)
        body = str(getattr(resp, "text", "") or "") if resp is not None else ""
        text = f"{err_or_res} {body}".lower()
    return any(tok in text for tok in ("cooldown", "кулдаун", "перезаряд", "not ready", "free_hit", "restore"))


async def execute_combo_sequence(
    boss_api: Any,
    sequence: List[Any],
    *,
    boss_id: int,
    combo_mode: Optional[str] = None,
    fight_mode: Optional[str] = None,
    allow_paid_resets: bool = False,
    step_delay_sec: float = 0.25,
    account_id: int = 1,
    auto_start_battle: bool = True,
    player_api: Optional[Any] = None,
    db_engine: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Последовательно выполняет известную серию ударов комбо (с автозапуском боя при необходимости).
    Выполняет pre-flight проверки ресурсов, ключей, лимита и активного боя под per-account asyncio.Lock.
    """
    steps = [normalize_combo_step(x) for x in (sequence or []) if str(x or "").strip()]
    if not steps:
        return {"success": False, "code": "empty_sequence", "error": "Пустая последовательность комбо", "message": "Пустая последовательность комбо", "executed_steps": 0}

    combo_mode_norm = str(combo_mode or "").strip().lower() or None
    fight_mode_norm = str(fight_mode or "pacansky").strip().lower() or "pacansky"

    async with get_combo_exec_lock(account_id):
        cost_info = calculate_combo_cost_rubles(steps)
        boot = await boss_api.get_bootstrap(force=True)
        boot = boot if isinstance(boot, dict) else {}

        if bool(boot.get("hasReward", False)):
            msg = "Завершите прошлый бой: сначала заберите награду за босса, затем запускайте комбо."
            return {"success": False, "code": "pending_reward", "error": msg, "message": msg, "executed_steps": 0}

        sess = boot.get("session") or boot.get("currentBattle") or boot.get("activeBoss") or {}
        if not isinstance(sess, dict):
            sess = {}
        active_boss_id = int(sess.get("bossId") or 0)
        combo_state = boot.get("combo") or {}
        if not isinstance(combo_state, dict):
            combo_state = {}
        active_cm = str(combo_state.get("selectedComboType") or combo_state.get("selectedType") or "").strip().lower()

        from client.api.boss import _load_bosses_catalog
        b_meta = next((b for b in _load_bosses_catalog() if int(b.get("id") or 0) == int(boss_id)), {}) or {}
        boss_name = str(b_meta.get("name") or f"Босс #{boss_id}")

        if active_boss_id and active_boss_id != int(boss_id):
            active_name = str(sess.get("title") or sess.get("bossName") or f"Босс #{active_boss_id}")
            msg = f"Сейчас уже идет бой с боссом «{active_name}». Завершите текущий бой, чтобы запустить комбо на «{boss_name}»."
            return {"success": False, "code": "battle_already_active", "error": msg, "message": msg, "executed_steps": 0}

        if active_boss_id == int(boss_id) and combo_mode_norm and active_cm and active_cm != combo_mode_norm:
            msg = f"Сейчас уже идет бой с боссом «{boss_name}» в другом режиме комбо ({active_cm})."
            return {"success": False, "code": "battle_already_active", "error": msg, "message": msg, "executed_steps": 0}

        # Проверка инвентаря оружия, рублей, лимита и ключей (если данные присутствуют в ответе)
        weapons_state = await boss_api.get_weapons()
        weapons_inv = _extract_weapons_inventory(weapons_state)
        rubles_have: Optional[int] = None
        if player_api is not None:
            try:
                p_data = await player_api.init_player(force=True)
                if isinstance(p_data, dict):
                    cur_map = p_data.get("currencies") or (p_data.get("player") or {}).get("currencies") or {}
                    r_raw = cur_map.get("rubles") if isinstance(cur_map, dict) else None
                    if r_raw is None:
                        r_raw = p_data.get("rubles") or ((p_data.get("resources") or {}).get("rubles") if isinstance(p_data.get("resources"), dict) else None)
                    if r_raw is not None:
                        rubles_have = int(r_raw)
            except Exception as bal_err:
                logger.warning("[COMBO] Не удалось получить свежий баланс рублей (boss_id=%s): %s", boss_id, bal_err)
                rubles_have = None

        bd = cost_info["breakdown"]
        # Учитываем только оставшиеся шаги, если бой с тем же боссом и combo_mode уже идет
        start_idx = 0
        if active_boss_id == int(boss_id):
            start_idx = _detect_revealed_step_count(boot, steps)

        remaining_steps = steps[start_idx:]
        rem_cost_info = calculate_combo_cost_rubles(remaining_steps) if remaining_steps else {"total_rubles": 0, "breakdown": {"poison_count": 0, "gunshot_count": 0, "knife_count": 0, "melee_resets_count": 0}}
        rem_bd = dict(rem_cost_info["breakdown"])

        # Учитываем реальные КД рукопашки (и уже выполненные шаги 0..start_idx-1)
        cd_map_exec = _build_melee_cooldown_map(weapons_state, boot)
        melee_used_before: Dict[str, int] = {}
        for prev_s in steps[:start_idx]:
            if prev_s in COMBO_MELEE_KEYS:
                melee_used_before[prev_s] = melee_used_before.get(prev_s, 0) + 1
        eff_resets_need = 0
        sim_used = dict(melee_used_before)
        for st_rem in remaining_steps:
            if st_rem in COMBO_MELEE_KEYS:
                if cd_map_exec.get(st_rem) or sim_used.get(st_rem, 0) >= 1:
                    eff_resets_need += 1
                sim_used[st_rem] = sim_used.get(st_rem, 0) + 1
        rem_bd["melee_resets_count"] = max(int(rem_bd.get("melee_resets_count") or 0), eff_resets_need)

        missing_parts: List[str] = []
        for w_key, bd_key in (("poison", "poison_count"), ("gunshot", "gunshot_count"), ("knife", "knife_count")):
            need_w = int(rem_bd.get(bd_key) or 0)
            if need_w > 0 and w_key in weapons_inv and weapons_inv[w_key] < need_w:
                missing_parts.append(f"{_RESOURCE_LABELS_RU[w_key]} {need_w} (есть {weapons_inv[w_key]})")
        need_rub_rem = int(rem_bd.get("melee_resets_count") or 0) * COMBO_MELEE_RESET_COST
        if need_rub_rem > 0 and rubles_have is not None and rubles_have < need_rub_rem:
            missing_parts.append(f"Рубли {need_rub_rem} (есть {rubles_have})")

        if missing_parts:
            msg = f"Не хватает ресурсов для выполнения комбо: {', '.join(missing_parts)}."
            return {
                "success": False,
                "code": "insufficient_resources",
                "error": msg,
                "message": msg,
                "executed_steps": 0,
            }

        # Проверка ключей и суточного лимита, если бой еще не начат
        if active_boss_id == 0:
            p_stats = boot.get("playerStats") if isinstance(boot.get("playerStats"), dict) else {}
            daily_wins_map = p_stats.get("dailyWins") if isinstance(p_stats.get("dailyWins"), dict) else {}
            keys_map = p_stats.get("keys") if isinstance(p_stats.get("keys"), dict) else {}
            if daily_wins_map:
                d_wins = int(daily_wins_map.get(str(boss_id)) or 0)
                d_lim = int(p_stats.get("dailyBossBattleLimit") or 7)
                if d_lim > 0 and d_wins >= d_lim:
                    msg = f"Достигнут суточный лимит побед над боссом «{boss_name}» ({d_wins}/{d_lim})."
                    return {"success": False, "code": "daily_limit_reached", "error": msg, "message": msg, "executed_steps": 0}
            req_key_bid = b_meta.get("requiredKeyBossId")
            req_fight_keys = int(b_meta.get("requiredKeysCount") or 0)
            req_combo_keys = int((((b_meta.get("combos") or {}).get(combo_mode_norm or "")) or {}).get("keys") or 0)
            total_keys_need = req_fight_keys + req_combo_keys
            if keys_map and req_key_bid is not None and total_keys_need > 0:
                have_keys = int(keys_map.get(str(req_key_bid)) or 0)
                if have_keys < total_keys_need:
                    mode_ru = _MODE_LABELS_RU.get(combo_mode_norm or "", combo_mode_norm or "")
                    msg = f"Не хватает ключей для босса «{boss_name}» ({mode_ru}): нужно {total_keys_need}, у вас {have_keys}."
                    return {
                        "success": False,
                        "code": "insufficient_keys",
                        "need": total_keys_need,
                        "have": have_keys,
                        "error": msg,
                        "message": msg,
                        "executed_steps": 0,
                    }

        # Если нужны платные сбросы КД и пользователь не подтвердил -> блокируем до старта боя / первого списания
        melee_resets_needed = int(rem_bd.get("melee_resets_count") or 0)
        if melee_resets_needed > 0 and not allow_paid_resets:
            msg = f"Для выполнения комбо требуется {melee_resets_needed} платных сбросов рукопашки ({melee_resets_needed * 3} руб.). Подтвердите списание."
            return {
                "success": False,
                "code": "paid_reset_not_confirmed",
                "blocked_reason": "paid_reset_not_confirmed",
                "error": msg,
                "message": msg,
                "cost_rubles": rem_cost_info["total_rubles"],
                "cost_breakdown": rem_bd,
                "executed_steps": 0,
            }

        started_new_battle = False
        if active_boss_id == 0:
            if not auto_start_battle:
                msg = f"Нет активного боя с боссом #{boss_id} (текущий: нет)"
                return {"success": False, "code": "no_active_battle", "notice_type": "info", "error": msg, "message": msg, "executed_steps": 0}
            try:
                start_resp = await boss_api.start_battle(
                    int(boss_id),
                    mode=fight_mode_norm,
                    combo_mode=combo_mode_norm,
                )
            except httpx.HTTPStatusError as exc:
                if is_expected_game_rejection(exc):
                    fb = classify_game_action_feedback(exc, action_hint="boss_combo")
                    logger.info("[COMBO] Штатный отказ start_battle (boss_id=%s): %s", boss_id, fb["message"])
                    return {"success": False, **fb, "error": fb["message"], "executed_steps": 0}
                raise
            if isinstance(start_resp, dict) and start_resp.get("success") is False:
                fb = classify_game_action_feedback(start_resp, action_hint="boss_combo")
                return {"success": False, **fb, "error": fb["message"], "executed_steps": 0}
            started_new_battle = True

        melee_used_in_run: Dict[str, int] = dict(melee_used_before)
        executed = 0
        resets_done = 0

        for idx, step in enumerate(remaining_steps):
            if step in COMBO_MELEE_KEYS:
                on_cooldown = bool(cd_map_exec.get(step)) or melee_used_in_run.get(step, 0) >= 1
                if on_cooldown:
                    if not allow_paid_resets:
                        msg = f"Шаг {start_idx + idx + 1} ({step}) требует платного сброса КД (3 руб.)"
                        return {
                            "success": False,
                            "code": "paid_reset_not_confirmed",
                            "notice_type": "warning",
                            "blocked_reason": "paid_reset_not_confirmed",
                            "error": msg,
                            "message": msg,
                            "executed_steps": executed,
                            "completed_steps": start_idx + executed,
                            "total_steps": len(steps),
                        }
                    pascal_name = COMBO_STEP_PASCAL.get(step, step)
                    try:
                        reset_resp = await boss_api.http.post(
                            "/api/boss/restore-free-hit",
                            json={"weaponType": pascal_name},
                        )
                        reset_resp.raise_for_status()
                        reset_json = reset_resp.json()
                    except httpx.HTTPStatusError as exc:
                        if is_expected_game_rejection(exc):
                            fb = classify_game_action_feedback(exc, action_hint="boss_combo")
                            logger.info("[COMBO] Штатный отказ restore-free-hit (account_id=%s, boss_id=%s, step=%s/%s, weapon=%s): %s", account_id, boss_id, start_idx + idx + 1, len(steps), step, fb["message"])
                            return {"success": False, **fb, "error": fb["message"], "executed_steps": executed, "completed_steps": start_idx + executed, "total_steps": len(steps)}
                        return {
                            "success": False,
                            "code": "network_error",
                            "status": "partial" if executed > 0 else "error",
                            "error": f"Ошибка сброса КД (HTTP {exc.response.status_code if exc.response else 0})",
                            "message": f"Сетевой сбой при сбросе КД на шаге {start_idx + idx + 1}/{len(steps)}. Пробито: {start_idx + executed}/{len(steps)}. Попробуйте добить комбо.",
                            "executed_steps": executed,
                            "completed_steps": start_idx + executed,
                            "total_steps": len(steps),
                        }
                    except (httpx.ProtocolError, httpx.TimeoutException, httpx.TransportError, asyncio.TimeoutError) as net_exc:
                        logger.warning("[COMBO] Сетевой сбой restore-free-hit (account_id=%s, boss_id=%s, step=%s/%s, weapon=%s): %s", account_id, boss_id, start_idx + idx + 1, len(steps), step, net_exc)
                        return {
                            "success": False,
                            "code": "network_error",
                            "status": "partial" if executed > 0 else "error",
                            "error": str(net_exc),
                            "message": f"Временный сетевой сбой на шаге {start_idx + idx + 1}/{len(steps)}. Пробито: {start_idx + executed}/{len(steps)}. Нажмите «Добить комбо» для продолжения.",
                            "executed_steps": executed,
                            "completed_steps": start_idx + executed,
                            "total_steps": len(steps),
                        }
                    if isinstance(reset_json, dict) and reset_json.get("success") is False:
                        err_msg = reset_json.get("message") or "Ошибка сброса КД рукопашного удара"
                        return {"success": False, "code": "restore_failed", "notice_type": "info", "error": err_msg, "message": err_msg, "executed_steps": executed, "completed_steps": start_idx + executed, "total_steps": len(steps)}
                    resets_done += 1
                    cd_map_exec[step] = False

            try:
                use_resp = await boss_api.hit_boss(step, count=1)
            except httpx.HTTPStatusError as exc:
                if is_expected_game_rejection(exc):
                    fb = classify_game_action_feedback(exc, action_hint="boss_combo")
                    logger.info("[COMBO] Штатный отказ hit_boss (account_id=%s, boss_id=%s, step=%s/%s, weapon=%s): %s", account_id, boss_id, start_idx + idx + 1, len(steps), step, fb["message"])
                    return {"success": False, **fb, "error": fb["message"], "executed_steps": executed, "completed_steps": start_idx + executed, "total_steps": len(steps)}
                return {
                    "success": False,
                    "code": "network_error",
                    "status": "partial" if executed > 0 else "error",
                    "error": f"Ошибка удара (HTTP {exc.response.status_code if exc.response else 0})",
                    "message": f"Сетевой сбой на шаге {start_idx + idx + 1}/{len(steps)}. Пробито: {start_idx + executed}/{len(steps)}. Нажмите «Добить комбо».",
                    "executed_steps": executed,
                    "completed_steps": start_idx + executed,
                    "total_steps": len(steps),
                }
            except (httpx.ProtocolError, httpx.TimeoutException, httpx.TransportError, asyncio.TimeoutError) as net_exc:
                logger.warning("[COMBO] Сетевой сбой hit_boss (account_id=%s, boss_id=%s, step=%s/%s, weapon=%s): %s", account_id, boss_id, start_idx + idx + 1, len(steps), step, net_exc)
                return {
                    "success": False,
                    "code": "network_error",
                    "status": "partial" if executed > 0 else "error",
                    "error": str(net_exc),
                    "message": f"Временный сетевой сбой на шаге {start_idx + idx + 1}/{len(steps)}. Пробито: {start_idx + executed}/{len(steps)}. Нажмите «Добить комбо».",
                    "executed_steps": executed,
                    "completed_steps": start_idx + executed,
                    "total_steps": len(steps),
                }
            if isinstance(use_resp, dict) and use_resp.get("success") is False:
                fb = classify_game_action_feedback(use_resp, action_hint="boss_combo")
                return {"success": False, **fb, "error": fb["message"], "executed_steps": executed, "completed_steps": start_idx + executed, "total_steps": len(steps)}
            if step in COMBO_MELEE_KEYS:
                melee_used_in_run[step] = melee_used_in_run.get(step, 0) + 1
                cd_map_exec[step] = True
            executed += 1
            if step_delay_sec > 0 and idx < len(remaining_steps) - 1:
                await asyncio.sleep(step_delay_sec)

        # Синхронизируем combo_executions при завершении допробития вручную
        active_sess_id = str(sess.get("sessionId") or sess.get("fightId") or sess.get("battleId") or sess.get("id") or "").strip()
        if db_engine is not None and active_sess_id and (start_idx + executed) >= len(steps):
            try:
                from core.db.combo_repo import compute_combo_hash, current_msk_date, upsert_execution
                await upsert_execution(
                    db_engine,
                    account_id=account_id,
                    session_id=active_sess_id,
                    date_msk=current_msk_date(),
                    boss_id=int(boss_id),
                    boss_mode=fight_mode_norm,
                    combo_mode=combo_mode_norm or "avtoritetny",
                    combo_hash=compute_combo_hash(steps),
                    status="done",
                    current_step=len(steps),
                    applied_steps=steps,
                    error_reason="",
                )
            except Exception as sync_err:
                logger.debug("[COMBO] Не удалось обновить combo_executions после ручного допробития: %s", sync_err)

        return {
            "success": True,
            "started_battle": started_new_battle,
            "skipped_revealed_steps": start_idx,
            "executed_steps": executed,
            "completed_steps": start_idx + executed,
            "total_steps": len(steps),
            "resets_done": resets_done,
            "cost_rubles": cost_info["total_rubles"],
            "cost_breakdown": cost_info["breakdown"],
        }


AUTO_COMBO_BATTLE_MODE_PRIORITY: Dict[str, int] = {
    "avtoritetny": 4,
    "vorovskoy": 3,
    "blotnoy": 2,
    "pacansky": 1,
    "odin": 0,
}


def resolve_auto_combo_battle_mode(
    boss_id: int,
    *,
    preset_steps: Optional[List[Dict[str, Any]]] = None,
    preset_step_index: int = 0,
    boss_targets: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Определяет режим боя '2 в 1' для Авто-комбо:
    1) режим незавершенного шага активного пресета (если босс есть в пресете);
    2) режим из очереди обычной автоатаки (с приоритетом avtoritetny -> blotnoy -> pacansky);
    3) иначе 'avtoritetny' по умолчанию.
    """
    from client.api.boss import VALID_BOSS_MODES

    bid = int(boss_id)
    if preset_steps:
        start_i = max(0, int(preset_step_index or 0))
        for st in preset_steps[start_i:]:
            if not isinstance(st, dict):
                continue
            try:
                st_bid = int(st.get("bossId") if st.get("bossId") is not None else (st.get("boss_id") or 0))
            except (TypeError, ValueError):
                continue
            if st_bid == bid:
                mode = str(st.get("mode") or "avtoritetny").strip().lower()
                if mode in VALID_BOSS_MODES:
                    return mode

    if boss_targets:
        matched_modes: List[str] = []
        for t in boss_targets:
            if not isinstance(t, dict) or not t.get("enabled", True):
                continue
            try:
                t_bid = int(t.get("bossId") if t.get("bossId") is not None else (t.get("boss_id") or t.get("id") or 0))
            except (TypeError, ValueError):
                continue
            if t_bid == bid:
                m = str(t.get("mode") or "avtoritetny").strip().lower()
                if m in VALID_BOSS_MODES:
                    matched_modes.append(m)
        if matched_modes:
            matched_modes.sort(key=lambda m: AUTO_COMBO_BATTLE_MODE_PRIORITY.get(m, 0), reverse=True)
            return matched_modes[0]

    return "avtoritetny"


def is_battle_ended_error(err_or_res: Any) -> bool:
    """Определяет, что бой/сессия уже завершены (босс убит друзьями или вышло время)."""
    if isinstance(err_or_res, dict):
        if err_or_res.get("isCompleted") is True:
            return True
        sess = err_or_res.get("session") if isinstance(err_or_res.get("session"), dict) else {}
        if sess.get("isCompleted") is True:
            return True
        hp = err_or_res.get("currentHp") if err_or_res.get("currentHp") is not None else sess.get("currentHp")
        if hp is not None and int(hp) <= 0:
            return True
        code = str(err_or_res.get("code") or err_or_res.get("error") or "").lower()
        msg = str(err_or_res.get("message") or "").lower()
        text = f"{code} {msg}"
    else:
        resp = getattr(err_or_res, "response", None)
        body = str(getattr(resp, "text", "") or "") if resp is not None else ""
        text = f"{err_or_res} {body}".lower()
    return any(
        tok in text
        for tok in (
            "сессия не найдена",
            "бой уже завершен",
            "бой завершен",
            "уже повержен",
            "босс повержен",
            "session_not_found",
            "session not found",
            "session_completed",
            "battle_ended",
            "already_defeated",
        )
    )


def is_combo_wrong_hit_error(err_or_res: Any) -> bool:
    """Распознает ошибку неверного удара / сбоя комбинации (в отличие от смерти босса, нехватки оружия, КД или 429)."""
    if is_battle_ended_error(err_or_res):
        return False
    if isinstance(err_or_res, dict):
        code = str(err_or_res.get("code") or err_or_res.get("error") or "").lower()
        msg = str(err_or_res.get("message") or "").lower()
        combo_obj = err_or_res.get("combo") if isinstance(err_or_res.get("combo"), dict) else {}
        outcome = str(combo_obj.get("lastOutcome") or err_or_res.get("lastOutcome") or "").lower()
        if combo_obj.get("failed") is True or err_or_res.get("comboFailed") is True:
            return True
        text = f"{code} {msg} {outcome}"
    else:
        resp = getattr(err_or_res, "response", None)
        body = str(getattr(resp, "text", "") or "") if resp is not None else ""
        text = f"{err_or_res} {body}".lower()

    if any(
        skip in text
        for skip in (
            "not_enough",
            "not enough",
            "insufficient",
            "не хватает",
            "недостаточно",
            "cooldown",
            "кулдаун",
            "session",
            "too many requests",
            "завершен",
            "не найдена",
            "повержен",
        )
    ):
        return False
    return any(
        tok in text
        for tok in (
            "wrong",
            "miss",
            "неверн",
            "неправильн",
            "сбит",
            "broken",
            "mismatch",
            "invalid_combo",
            "combo_failed",
            "combo_broken",
            "fail",
        )
    )


def is_insufficient_weapon_error(err_or_res: Any) -> bool:
    """Распознает отказ сервера из-за нехватки платного оружия (HTTP 400 / success=False)."""
    if isinstance(err_or_res, dict):
        code = str(err_or_res.get("code") or err_or_res.get("error") or "").lower()
        msg = str(err_or_res.get("message") or err_or_res.get("detail") or "").lower()
        text = f"{code} {msg}"
    else:
        resp = getattr(err_or_res, "response", None)
        body = str(getattr(resp, "text", "") or "") if resp is not None else ""
        text = f"{err_or_res} {body}".lower()
    return any(
        tok in text
        for tok in (
            "недостаточно",
            "не хватает",
            "insufficient",
            "not enough",
            "not_enough",
        )
    )


async def run_auto_combo_execution(
    *,
    account_id: int,
    session_id: str,
    boss_id: int,
    boss_mode: str,
    combo_mode: str,
    boss_api: Any,
    db_engine: Any,
    weapons_state: Optional[Dict[str, Any]] = None,
    bootstrap: Optional[Dict[str, Any]] = None,
    player_api: Optional[Any] = None,
    allow_paid_resets: bool = True,
    max_rubles_per_combo: Optional[int] = None,
    reserve_rubles: int = 0,
    spent_rubles: int = 0,
    step_delay_sec: float = 0.35,
    retry_delay_sec: float = 2.0,
    day_msk: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Пошаговый движок Авто-комбо с сохранением каждого шага в combo_executions,
    защитой от таймаута (сверка статуса у игры без сброса на шаг 0) и коллективным предохранителем.
    """
    async with get_combo_exec_lock(account_id):
        return await _run_auto_combo_execution_locked(
            account_id=account_id,
            session_id=session_id,
            boss_id=boss_id,
            boss_mode=boss_mode,
            combo_mode=combo_mode,
            boss_api=boss_api,
            db_engine=db_engine,
            weapons_state=weapons_state,
            bootstrap=bootstrap,
            player_api=player_api,
            allow_paid_resets=allow_paid_resets,
            max_rubles_per_combo=max_rubles_per_combo,
            reserve_rubles=reserve_rubles,
            spent_rubles=spent_rubles,
            step_delay_sec=step_delay_sec,
            retry_delay_sec=retry_delay_sec,
            day_msk=day_msk,
        )


async def _run_auto_combo_execution_locked(
    *,
    account_id: int,
    session_id: str,
    boss_id: int,
    boss_mode: str,
    combo_mode: str,
    boss_api: Any,
    db_engine: Any,
    weapons_state: Optional[Dict[str, Any]] = None,
    bootstrap: Optional[Dict[str, Any]] = None,
    player_api: Optional[Any] = None,
    allow_paid_resets: bool = True,
    max_rubles_per_combo: Optional[int] = None,
    reserve_rubles: int = 0,
    spent_rubles: int = 0,
    step_delay_sec: float = 0.35,
    retry_delay_sec: float = 2.0,
    day_msk: Optional[str] = None,
) -> Dict[str, Any]:
    from core.db.combo_repo import (
        compute_combo_hash,
        current_msk_date,
        get_daily_combos,
        get_execution_by_session,
        mark_combo_broken,
        upsert_execution,
    )

    target_day = day_msk or current_msk_date()
    cmode_norm = normalize_combo_mode(combo_mode) or "avtoritetny"
    sess_str = str(session_id)

    execution = await get_execution_by_session(db_engine, account_id, sess_str)
    if execution and execution.get("status") in ("done", "aborted"):
        return {"status": execution["status"], "execution": execution, "executed_steps": 0}
    if execution and execution.get("status") == "failed":
        if str(execution.get("error_reason") or "") != "balance_unknown_fail_closed":
            return {"status": "failed", "execution": execution, "executed_steps": 0}

    if execution and execution.get("date_msk"):
        target_day = str(execution["date_msk"])

    async def _load_combo_row() -> Optional[Dict[str, Any]]:
        rows = await get_daily_combos(db_engine, day_msk=target_day, boss_id=int(boss_id), combo_mode=cmode_norm)
        return rows[0] if rows else None

    combo_row = await _load_combo_row()
    seq_raw = (combo_row or {}).get("sequence") or []
    steps = [normalize_combo_step(s) for s in seq_raw if normalize_combo_step(s)]
    combo_hash = (combo_row or {}).get("combo_hash") or compute_combo_hash(steps)
    broken_at = (combo_row or {}).get("broken_at_step")

    if execution and execution.get("status") == "paused_waiting_fix":
        cur_step = int(execution.get("current_step") or 0)
        old_hash = execution.get("combo_hash") or ""
        if not steps or not combo_hash or combo_hash == old_hash or (broken_at is not None and cur_step >= int(broken_at)):
            return {"status": "paused_waiting_fix", "execution": execution, "executed_steps": 0}
        applied = [normalize_combo_step(s) for s in (execution.get("applied_steps") or [])]
        if len(steps) >= cur_step and steps[:cur_step] == applied[:cur_step]:
            execution = await upsert_execution(
                db_engine,
                account_id=account_id,
                session_id=sess_str,
                date_msk=target_day,
                boss_id=int(boss_id),
                boss_mode=boss_mode,
                combo_mode=cmode_norm,
                combo_hash=combo_hash,
                status="in_progress",
                current_step=cur_step,
                applied_steps=applied,
                error_reason="",
            )
        else:
            execution = await upsert_execution(
                db_engine,
                account_id=account_id,
                session_id=sess_str,
                status="aborted",
                error_reason="combo_prefix_mismatch",
            )
            return {"status": "aborted", "execution": execution, "executed_steps": 0}

    if not steps:
        return {"status": "waiting_solution", "execution": execution, "executed_steps": 0}

    if execution is None:
        battle_info = extract_active_battle_info(bootstrap) if isinstance(bootstrap, dict) else {}
        init_step = max(0, int(battle_info.get("combo_revealed_count") or 0))
        init_step = min(init_step, len(steps))
        execution = await upsert_execution(
            db_engine,
            account_id=account_id,
            session_id=sess_str,
            date_msk=target_day,
            boss_id=int(boss_id),
            boss_mode=boss_mode,
            combo_mode=cmode_norm,
            combo_hash=combo_hash,
            status="in_progress",
            current_step=init_step,
            applied_steps=steps[:init_step],
        )

    step_idx = int(execution.get("current_step") or 0)
    # Синхронизируем прогресс вверх по фактическому состоянию комбо от сервера игры (не повторяем уже засчитанные шаги)
    live_revealed = _detect_revealed_step_count(bootstrap, steps)
    if live_revealed > step_idx:
        step_idx = live_revealed
    applied_steps: List[str] = [normalize_combo_step(s) for s in (execution.get("applied_steps") or [])]
    while len(applied_steps) < step_idx and len(applied_steps) < len(steps):
        applied_steps.append(steps[len(applied_steps)])

    if weapons_state is None and hasattr(boss_api, "get_weapons"):
        try:
            weapons_state = await boss_api.get_weapons()
        except Exception:
            weapons_state = {}

    cd_map = _build_melee_cooldown_map(weapons_state, bootstrap)
    weapons_inv = _extract_weapons_inventory(weapons_state)
    if isinstance(bootstrap, dict):
        for w_k, w_cnt in _extract_weapons_inventory(bootstrap).items():
            if w_k not in weapons_inv:
                weapons_inv[w_k] = w_cnt
    melee_used_counts: Dict[str, int] = {}
    for prev_s in applied_steps[:step_idx]:
        if prev_s in COMBO_MELEE_KEYS:
            melee_used_counts[prev_s] = melee_used_counts.get(prev_s, 0) + 1

    cached_rubles: Optional[int] = None
    executed_now = 0
    last_hit_resp: Optional[Dict[str, Any]] = None

    while step_idx < len(steps):
        # Коллективный предохранитель перед каждым шагом
        fresh_row = await _load_combo_row()
        if fresh_row:
            fresh_broken = fresh_row.get("broken_at_step")
            if fresh_broken is not None and step_idx >= int(fresh_broken):
                execution = await upsert_execution(
                    db_engine,
                    account_id=account_id,
                    session_id=sess_str,
                    status="paused_waiting_fix",
                    current_step=step_idx,
                    applied_steps=applied_steps,
                    error_reason=f"broken_at_step_{fresh_broken}",
                )
                return {"status": "paused_waiting_fix", "execution": execution, "executed_steps": executed_now}

        step = steps[step_idx]

        # Pre-flight проверка остатка платного оружия до отправки POST /api/boss/use-weapon
        if step in ("poison", "gunshot", "knife") and bool(weapons_inv) and weapons_inv.get(step, 0) <= 0:
            execution = await upsert_execution(
                db_engine,
                account_id=account_id,
                session_id=sess_str,
                status="failed",
                current_step=step_idx,
                applied_steps=applied_steps,
                error_reason=f"insufficient_weapon:{step}",
            )
            return {"status": "failed", "execution": execution, "executed_steps": executed_now}

        # Проверка КД рукопашки внутри комбо (если удар уже на КД или повторно в этом бою)
        if step in COMBO_MELEE_KEYS:
            on_cd = bool(cd_map.get(step)) or melee_used_counts.get(step, 0) >= 1
            if on_cd:
                is_conflicted_row = str((combo_row or {}).get("verification_status") or "").lower() == "conflict"
                limit_val = int(max_rubles_per_combo) if max_rubles_per_combo is not None else None
                if not allow_paid_resets or is_conflicted_row or (limit_val is not None and limit_val == 0):
                    reason_str = (
                        "conflicted_combo_no_spend"
                        if is_conflicted_row
                        else ("budget_limit_zero" if limit_val == 0 else "paid_reset_not_allowed")
                    )
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="failed",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=reason_str,
                    )
                    return {"status": "failed", "execution": execution, "executed_steps": executed_now}
                if limit_val is not None and (spent_rubles + COMBO_MELEE_RESET_COST) > limit_val:
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="failed",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason="budget_limit_exceeded",
                    )
                    return {"status": "failed", "execution": execution, "executed_steps": executed_now}

                if cached_rubles is None:
                    cached_rubles = await _fetch_player_rubles_for_combo(bootstrap, boss_api, player_api)
                cur_rub_avail = cached_rubles

                min_res = max(0, int(reserve_rubles or 0))
                if cur_rub_avail is None:
                    logger.warning(
                        "[AUTO_COMBO] Временная пауза: неизвестен баланс рублей (account_id=%s, boss_id=%s, session_id=%s, step=%s/%s, weapon=%s, reason=balance_unknown_retry)",
                        account_id,
                        boss_id,
                        sess_str,
                        step_idx + 1,
                        len(steps),
                        step,
                    )
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="in_progress",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason="balance_unknown_retry",
                    )
                    return {
                        "status": "in_progress",
                        "result_status": "partial",
                        "execution": execution,
                        "executed_steps": executed_now,
                        "error_reason": "balance_unknown_retry",
                    }
                if (cur_rub_avail - COMBO_MELEE_RESET_COST) < min_res:
                    reason_str = "reserve_limit_reached"
                    logger.info(
                        "[AUTO_COMBO] Остановка по лимиту резерва (account_id=%s, boss_id=%s, session_id=%s, step=%s/%s, weapon=%s, rubles=%s, reserve=%s, reason=%s)",
                        account_id,
                        boss_id,
                        sess_str,
                        step_idx + 1,
                        len(steps),
                        step,
                        cur_rub_avail,
                        min_res,
                        reason_str,
                    )
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="failed",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=reason_str,
                    )
                    return {
                        "status": "failed",
                        "result_status": "blocked_resources",
                        "execution": execution,
                        "executed_steps": executed_now,
                        "error_reason": reason_str,
                    }

                pascal_name = COMBO_STEP_PASCAL.get(step, step)
                try:
                    reset_resp = await boss_api.http.post(
                        "/api/boss/restore-free-hit",
                        json={"weaponType": pascal_name},
                        max_retries=0,
                        allow_retry_on_ambiguous=False,
                    )
                    reset_resp.raise_for_status()
                    spent_rubles += COMBO_MELEE_RESET_COST
                    cached_rubles = max(0, int(cached_rubles) - COMBO_MELEE_RESET_COST)
                    cd_map[step] = False
                    if isinstance(bootstrap, dict):
                        b_cur = bootstrap.get("currencies")
                        if isinstance(b_cur, dict) and b_cur.get("rubles") is not None:
                            b_cur["rubles"] = max(0, int(b_cur["rubles"]) - COMBO_MELEE_RESET_COST)
                except Exception as reset_exc:
                    logger.warning(
                        "[AUTO_COMBO] Сбой restore-free-hit (account_id=%s, boss_id=%s, session_id=%s, step=%s/%s, weapon=%s, reason=%s)",
                        account_id,
                        boss_id,
                        sess_str,
                        step_idx + 1,
                        len(steps),
                        step,
                        reset_exc,
                    )
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="in_progress",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=f"restore_hit_error:{reset_exc}",
                    )
                    return {
                        "status": "in_progress",
                        "result_status": "partial",
                        "execution": execution,
                        "executed_steps": executed_now,
                        "error_reason": f"restore_hit_error:{reset_exc}",
                    }

        # Отправка удара с защитой от 429, смерти босса и таймаута
        step_succeeded = False
        battle_ended_early = False
        for attempt in range(3):
            try:
                use_resp = await boss_api.hit_boss(step, count=1)
                if isinstance(use_resp, dict) and use_resp.get("success") is False:
                    if is_battle_ended_error(use_resp):
                        execution = await upsert_execution(
                            db_engine,
                            account_id=account_id,
                            session_id=sess_str,
                            status="aborted",
                            current_step=step_idx,
                            applied_steps=applied_steps,
                            error_reason="battle_ended_early",
                        )
                        return {"status": "aborted", "execution": execution, "executed_steps": executed_now}
                    if is_insufficient_weapon_error(use_resp):
                        execution = await upsert_execution(
                            db_engine,
                            account_id=account_id,
                            session_id=sess_str,
                            status="failed",
                            current_step=step_idx,
                            applied_steps=applied_steps,
                            error_reason=f"insufficient_weapon:{step}",
                        )
                        return {"status": "failed", "execution": execution, "executed_steps": executed_now}
                    if is_combo_wrong_hit_error(use_resp):
                        err_msg = str(use_resp.get("message") or use_resp.get("error") or "combo_wrong_hit")
                        execution = await upsert_execution(
                            db_engine,
                            account_id=account_id,
                            session_id=sess_str,
                            status="failed",
                            current_step=step_idx,
                            applied_steps=applied_steps,
                            error_reason=err_msg,
                        )
                        await mark_combo_broken(
                            db_engine,
                            boss_id=int(boss_id),
                            combo_mode=cmode_norm,
                            day_msk=target_day,
                            combo_hash=combo_hash,
                            step_index=step_idx,
                        )
                        return {"status": "failed", "execution": execution, "executed_steps": executed_now, "broken_at_step": step_idx}
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="in_progress",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=str(use_resp.get("message") or use_resp.get("error") or "hit_rejected"),
                    )
                    return {"status": "in_progress", "execution": execution, "executed_steps": executed_now}

                if isinstance(use_resp, dict) and is_combo_wrong_hit_error(use_resp):
                    err_msg = str(use_resp.get("message") or "combo_broken_outcome")
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="failed",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=err_msg,
                    )
                    await mark_combo_broken(
                        db_engine,
                        boss_id=int(boss_id),
                        combo_mode=cmode_norm,
                        day_msk=target_day,
                        combo_hash=combo_hash,
                        step_index=step_idx,
                    )
                    return {"status": "failed", "execution": execution, "executed_steps": executed_now, "broken_at_step": step_idx}

                if isinstance(use_resp, dict) and is_battle_ended_error(use_resp) and (step_idx + 1) < len(steps):
                    battle_ended_early = True

                if isinstance(use_resp, dict):
                    last_hit_resp = use_resp
                step_succeeded = True
                break
            except (httpx.TimeoutException, asyncio.TimeoutError):
                # Таймаут: обязательно сверяем реальный статус боя/комбо у игры, не сбрасывая на шаг 0
                try:
                    fresh_boot = await boss_api.get_bootstrap(force=True)
                    fresh_info = extract_active_battle_info(fresh_boot)
                    fresh_rev_cnt = int(fresh_info.get("combo_revealed_count") or 0)
                    if fresh_rev_cnt > step_idx:
                        step_succeeded = True
                        break
                    if int(fresh_info.get("boss_id") or 0) > 0 and attempt < 2:
                        if retry_delay_sec > 0:
                            await asyncio.sleep(min(retry_delay_sec, 1.0))
                        continue
                except Exception:
                    pass
                execution = await upsert_execution(
                    db_engine,
                    account_id=account_id,
                    session_id=sess_str,
                    status="in_progress",
                    current_step=step_idx,
                    applied_steps=applied_steps,
                    error_reason="timeout_status_unclear",
                )
                return {"status": "in_progress", "execution": execution, "executed_steps": executed_now}
            except httpx.HTTPStatusError as http_exc:
                sc = http_exc.response.status_code if http_exc.response is not None else 0
                if sc == 429:
                    if attempt < 2:
                        if retry_delay_sec > 0:
                            await asyncio.sleep(retry_delay_sec)
                        continue
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="in_progress",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason="http_429_retry_later",
                    )
                    return {"status": "in_progress", "execution": execution, "executed_steps": executed_now}
                if is_battle_ended_error(http_exc):
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="aborted",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason="battle_ended_early",
                    )
                    return {"status": "aborted", "execution": execution, "executed_steps": executed_now}
                if is_insufficient_weapon_error(http_exc):
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="failed",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=f"insufficient_weapon:{step}",
                    )
                    return {"status": "failed", "execution": execution, "executed_steps": executed_now}
                if is_combo_wrong_hit_error(http_exc):
                    err_msg = str(getattr(http_exc.response, "text", "") or http_exc)[:240]
                    execution = await upsert_execution(
                        db_engine,
                        account_id=account_id,
                        session_id=sess_str,
                        status="failed",
                        current_step=step_idx,
                        applied_steps=applied_steps,
                        error_reason=err_msg,
                    )
                    await mark_combo_broken(
                        db_engine,
                        boss_id=int(boss_id),
                        combo_mode=cmode_norm,
                        day_msk=target_day,
                        combo_hash=combo_hash,
                        step_index=step_idx,
                    )
                    return {"status": "failed", "execution": execution, "executed_steps": executed_now, "broken_at_step": step_idx}
                execution = await upsert_execution(
                    db_engine,
                    account_id=account_id,
                    session_id=sess_str,
                    status="in_progress",
                    current_step=step_idx,
                    applied_steps=applied_steps,
                    error_reason=f"http_{sc}",
                )
                return {"status": "in_progress", "execution": execution, "executed_steps": executed_now}
            except httpx.TransportError:
                if attempt < 2:
                    if retry_delay_sec > 0:
                        await asyncio.sleep(retry_delay_sec)
                    continue
                execution = await upsert_execution(
                    db_engine,
                    account_id=account_id,
                    session_id=sess_str,
                    status="in_progress",
                    current_step=step_idx,
                    applied_steps=applied_steps,
                    error_reason="transport_error_retry_later",
                )
                return {"status": "in_progress", "execution": execution, "executed_steps": executed_now}

        if not step_succeeded:
            return {"status": "in_progress", "execution": execution, "executed_steps": executed_now}

        if step in COMBO_MELEE_KEYS:
            melee_used_counts[step] = melee_used_counts.get(step, 0) + 1
            cd_map[step] = True
        elif step in ("poison", "gunshot", "knife") and step in weapons_inv:
            weapons_inv[step] = max(0, int(weapons_inv[step]) - 1)
        applied_steps.append(step)
        step_idx += 1
        executed_now += 1
        execution = await upsert_execution(
            db_engine,
            account_id=account_id,
            session_id=sess_str,
            status="aborted" if battle_ended_early else "in_progress",
            current_step=step_idx,
            applied_steps=applied_steps,
            error_reason="battle_ended_early" if battle_ended_early else None,
        )
        if battle_ended_early:
            return {"status": "aborted", "execution": execution, "executed_steps": executed_now}
        if step_delay_sec > 0 and step_idx < len(steps):
            await asyncio.sleep(step_delay_sec)

    execution = await upsert_execution(
        db_engine,
        account_id=account_id,
        session_id=sess_str,
        status="done",
        current_step=len(steps),
        applied_steps=applied_steps,
        error_reason="",
    )
    return {
        "status": "done",
        "execution": execution,
        "executed_steps": executed_now,
        "steps_done": len(applied_steps),
        "steps_total": len(steps),
        "final_response": last_hit_resp,
    }

