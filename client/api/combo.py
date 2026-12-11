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
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.combo_repo import (
    current_msk_date,
    get_daily_combos,
    purge_old_daily_combos,
    upsert_daily_combo,
)

logger = logging.getLogger(__name__)

VALID_COMBO_MODES = ("pacansky", "blotnoy", "avtoritetny")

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


def calculate_combo_cost_rubles(sequence: List[Any]) -> Dict[str, Any]:
    """
    Рассчитывает точную стоимость серии ударов комбо в рублях:
    - poison (Яд): 18 руб. за удар
    - gunshot (Самопал): 5 руб. за удар
    - knife (Финка): 4 руб. за удар
    - Рукопашные (punchChest, kickBalls, pokeEyes, kneeEar):
      1-е применение конкретного типа = 0 руб., каждое повторное применение = 3 руб. (сброс КД).
    """
    steps = [normalize_combo_step(x) for x in (sequence or []) if str(x or "").strip()]
    poison_cnt = 0
    gunshot_cnt = 0
    knife_cnt = 0
    melee_counts: Dict[str, int] = {}
    melee_resets = 0

    for st in steps:
        if st == "poison":
            poison_cnt += 1
        elif st == "gunshot":
            gunshot_cnt += 1
        elif st == "knife":
            knife_cnt += 1
        elif st in COMBO_MELEE_KEYS:
            prev = melee_counts.get(st, 0)
            if prev >= 1:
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


async def execute_combo_sequence(
    boss_api: Any,
    sequence: List[Any],
    *,
    boss_id: int,
    combo_mode: Optional[str] = None,
    allow_paid_resets: bool = False,
    step_delay_sec: float = 0.25,
) -> Dict[str, Any]:
    """
    Последовательно выполняет известную серию ударов комбо в активном бою.
    Fail-Closed защита рублей: повторное применение рукопашного удара (сброс КД за 3 руб.)
    выполняется ТОЛЬКО при allow_paid_resets=True.
    """
    steps = [normalize_combo_step(x) for x in (sequence or []) if str(x or "").strip()]
    if not steps:
        return {"success": False, "error": "Пустая последовательность комбо", "executed_steps": 0}

    cost_info = calculate_combo_cost_rubles(steps)
    boot = await boss_api.get_bootstrap(force=True)
    sess = (boot or {}).get("session") or {}
    active_boss_id = int(sess.get("bossId") or 0)
    if active_boss_id != int(boss_id):
        return {
            "success": False,
            "error": f"Нет активного боя с боссом #{boss_id} (текущий: {active_boss_id or 'нет'})",
            "executed_steps": 0,
        }

    if combo_mode:
        combo_state = (boot or {}).get("combo") or {}
        active_cm = str(combo_state.get("selectedComboType") or combo_state.get("selectedType") or "").strip().lower()
        if active_cm and active_cm != str(combo_mode).strip().lower():
            return {
                "success": False,
                "error": f"Активен другой режим комбо ({active_cm} != {combo_mode})",
                "executed_steps": 0,
            }

    # Если нужны платные сбросы КД и пользователь не подтвердил -> блокируем до первого платного списания
    melee_resets_needed = int(cost_info["breakdown"].get("melee_resets_count") or 0)
    if melee_resets_needed > 0 and not allow_paid_resets:
        return {
            "success": False,
            "blocked_reason": "paid_reset_not_confirmed",
            "error": f"Для выполнения комбо требуется {melee_resets_needed} платных сбросов рукопашки ({melee_resets_needed * 3} руб.). Подтвердите списание.",
            "cost_rubles": cost_info["total_rubles"],
            "cost_breakdown": cost_info["breakdown"],
            "executed_steps": 0,
        }

    weapons_state = await boss_api.get_weapons()
    melee_used_in_run: Dict[str, int] = {}
    executed = 0
    resets_done = 0

    for idx, step in enumerate(steps):
        if step in COMBO_MELEE_KEYS:
            # Проверяем КД или повторное применение в этой серии
            cd_map = (weapons_state or {}).get("cooldowns") or (weapons_state or {}).get("meleeCooldowns") or {}
            on_cooldown = bool(cd_map.get(step)) or melee_used_in_run.get(step, 0) >= 1
            if on_cooldown:
                if not allow_paid_resets:
                    return {
                        "success": False,
                        "blocked_reason": "paid_reset_not_confirmed",
                        "error": f"Шаг {idx + 1} ({step}) требует платного сброса КД (3 руб.)",
                        "executed_steps": executed,
                    }
                pascal_name = COMBO_STEP_PASCAL.get(step, step)
                reset_resp = await boss_api.http.post("/api/boss/restore-free-hit", json={"weaponType": pascal_name})
                reset_resp.raise_for_status()
                reset_json = reset_resp.json()
                if isinstance(reset_json, dict) and reset_json.get("success") is False:
                    return {
                        "success": False,
                        "error": reset_json.get("message") or "Ошибка сброса КД рукопашного удара",
                        "executed_steps": executed,
                    }
                resets_done += 1
            melee_used_in_run[step] = melee_used_in_run.get(step, 0) + 1

        use_resp = await boss_api.use_weapon(step, count=1)
        if isinstance(use_resp, dict) and use_resp.get("success") is False:
            return {
                "success": False,
                "error": use_resp.get("message") or f"Сервер отклонил удар {step} на шаге {idx + 1}",
                "executed_steps": executed,
            }
        executed += 1
        if step_delay_sec > 0 and idx < len(steps) - 1:
            await asyncio.sleep(step_delay_sec)

    return {
        "success": True,
        "executed_steps": executed,
        "resets_done": resets_done,
        "cost_rubles": cost_info["total_rubles"],
        "cost_breakdown": cost_info["breakdown"],
    }
