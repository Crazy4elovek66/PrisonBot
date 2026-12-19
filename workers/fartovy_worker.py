"""
Независимый реальновременной воркер Фартового (строго по зеленым спичкам и бесплатным бонусам).
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
import weakref
import httpx
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from core.database import get_game_guard_state, get_or_create_config, get_session, is_worker_active, trip_game_guard
from core.drop_parser import DropParser
from core.server_health import GameMaintenanceError, server_health_monitor
from client.api.fartovy import FartovyAPI, analyze_spin_bonuses, is_fartovy_goat_bonus_active, parse_fartovy_state

logger = logging.getLogger(__name__)


def _parse_iso_utc_safe(value: str) -> datetime:
    raw = str(value or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def _fetch_rubles_safe(player_api: Any) -> Optional[int]:
    if not player_api or not hasattr(player_api, "init_player"):
        return None
    try:
        try:
            d = await player_api.init_player(force=True)
        except TypeError:
            d = await player_api.init_player()
        cur = (d.get("currencies") if isinstance(d, dict) else None) or {}
        if cur.get("rubles") is not None:
            return int(cur["rubles"])
    except Exception:
        pass
    return None


_MEM_GOAT_NOTIFIED: Dict[int, bool] = {}
_MEM_GOAT_LAST_SENT: Dict[int, tuple[float, str]] = {}
_MEM_GOAT_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[int, asyncio.Lock]]" = weakref.WeakKeyDictionary()


def _get_goat_notify_lock(account_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _MEM_GOAT_LOCKS.get(loop)
    if per_loop is None:
        per_loop = {}
        _MEM_GOAT_LOCKS[loop] = per_loop
    lock = per_loop.get(account_id)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[account_id] = lock
    return lock


async def notify_fartovy_goat_bonus_if_needed(
    account_id: int,
    payload: Any,
    *,
    db_engine: Optional[Any] = None,
    notifier: Optional[Any] = None,
    state_hub: Optional[Any] = None,
    config: Optional[Any] = None,
) -> bool:
    """
    Детектирует переход бонуса «Козёл» inactive -> active и отправляет ровно 1 уведомление
    через dispatch_notification (Telegram + WebApp). При active -> inactive сбрасывает флаг.
    Возвращает True, если уведомление было отправлено в этом вызове.
    """
    async with _get_goat_notify_lock(account_id):
        return await _notify_fartovy_goat_bonus_locked(
            account_id,
            payload,
            db_engine=db_engine,
            notifier=notifier,
            state_hub=state_hub,
            config=config,
        )


async def _notify_fartovy_goat_bonus_locked(
    account_id: int,
    payload: Any,
    *,
    db_engine: Optional[Any] = None,
    notifier: Optional[Any] = None,
    state_hub: Optional[Any] = None,
    config: Optional[Any] = None,
) -> bool:
    from bot.notifier import dispatch_notification, format_fartovy_goat_bonus_telegram_message

    active, details = is_fartovy_goat_bonus_active(payload)

    was_notified = bool(_MEM_GOAT_NOTIFIED.get(account_id, False))
    if not was_notified and db_engine is not None:
        try:
            from sqlalchemy import select
            from core.models import BotConfig
            async with get_session(db_engine) as session:
                db_val = await session.scalar(
                    select(BotConfig.fartovy_goat_bonus_notified).where(BotConfig.account_id == account_id)
                )
                if db_val is not None:
                    was_notified = bool(db_val)
        except Exception:
            if config is not None:
                was_notified = bool(getattr(config, "fartovy_goat_bonus_notified", False))
    elif not was_notified and config is not None:
        was_notified = bool(getattr(config, "fartovy_goat_bonus_notified", False))

    if not active:
        _MEM_GOAT_LAST_SENT.pop(account_id, None)
        if was_notified or _MEM_GOAT_NOTIFIED.get(account_id, False):
            _MEM_GOAT_NOTIFIED[account_id] = False
            if config is not None:
                try:
                    config.fartovy_goat_bonus_notified = False
                except Exception:
                    pass
            if db_engine is not None:
                try:
                    cfg_row = await get_or_create_config(account_id, db_engine)
                    async with get_session(db_engine) as session:
                        db_cfg = await session.get(type(cfg_row), cfg_row.id)
                        if db_cfg is not None:
                            db_cfg.fartovy_goat_bonus_notified = False
                            await session.commit()
                except Exception:
                    pass
        return False

    bonus_id_str = str(details.get("bonus_id") or "")
    last_sent = _MEM_GOAT_LAST_SENT.get(account_id)
    if was_notified or (last_sent is not None and (time.monotonic() - last_sent[0]) < 60.0 and last_sent[1] == bonus_id_str):
        _MEM_GOAT_NOTIFIED[account_id] = True
        return False

    _MEM_GOAT_NOTIFIED[account_id] = True
    _MEM_GOAT_LAST_SENT[account_id] = (time.monotonic(), bonus_id_str)
    if config is not None:
        try:
            config.fartovy_goat_bonus_notified = True
        except Exception:
            pass
    if db_engine is not None:
        try:
            cfg_row = await get_or_create_config(account_id, db_engine)
            async with get_session(db_engine) as session:
                db_cfg = await session.get(type(cfg_row), cfg_row.id)
                if db_cfg is not None:
                    db_cfg.fartovy_goat_bonus_notified = True
                    await session.commit()
        except Exception:
            pass

    boxes = int(details.get("bonus_boxes_remaining") or 0)
    body = (
        f"Активен бонус «Козёл»! Осталось сундуков: {boxes}. Откройте сундуки в разделе Фартовый."
        if boxes > 0
        else "Активен бонус «Козёл»! Зайдите в раздел Фартовый, чтобы открыть бонусные сундуки."
    )
    tg_text = format_fartovy_goat_bonus_telegram_message(details)
    parsed_notif = {
        "category": "other",
        "event_type": "fartovy_goat_bonus",
        "title": "Фартовый: активен бонус Козёл!",
        "subtitle": body,
        "body": body,
        "drops": [{"kind": "bonus", "type": "bonus", "title": "Бонус «Козёл»", "subtitle": body}],
        "meta_json": {
            "event_type": "fartovy_goat_bonus",
            **details,
        },
    }
    await dispatch_notification(
        account_id,
        parsed_notif,
        db_engine=db_engine,
        notifier=notifier,
        state_hub=state_hub,
        tg_text=tg_text,
        config=config,
        tg_flag="tg_fartovy_goat_bonus",
    )
    return True


class FartovyWorker:
    def __init__(
        self,
        account_id: int,
        fartovy_api: FartovyAPI,
        player_api: Optional[Any] = None,
        db_engine: Optional[Any] = None,
        notifier: Optional[Any] = None,
        on_wakeup_schedule: Optional[Callable[[str, datetime], Any]] = None,
        enable_jitter: bool = True,
        state_hub: Optional[Any] = None,
    ) -> None:
        self.account_id = account_id
        self.fartovy_api = fartovy_api
        self.player_api = player_api
        self.db_engine = db_engine
        self.notifier = notifier
        self.on_wakeup_schedule = on_wakeup_schedule
        self.enable_jitter = enable_jitter
        self.state_hub = state_hub
        self._lock = asyncio.Lock()

    async def _notify_bonus(
        self,
        title: str,
        body: str,
        event_type: str,
        meta: Dict[str, Any],
        send_tg: bool = True,
    ) -> None:
        from bot.notifier import dispatch_notification
        await dispatch_notification(
            self.account_id,
            {
                "category": "business",
                "event_type": event_type,
                "title": title,
                "subtitle": body,
                "body": body,
                "meta_json": {"event_type": event_type, **(meta or {})},
            },
            db_engine=self.db_engine,
            notifier=(self.notifier if send_tg else None),
            state_hub=self.state_hub,
            tg_text=f"<b>{title}</b>\n{body}",
        )

    async def run_cycle(self, config: Optional[Any] = None) -> Dict[str, Any]:
        if server_health_monitor.is_maintenance:
            return {"status": "skipped", "reason": "maintenance"}

        async with self._lock:
            if config is None and self.db_engine is not None:
                config = await get_or_create_config(self.account_id, self.db_engine)
            if config is not None and not is_worker_active(config):
                return {"status": "skipped", "reason": "paused"}
            if config is not None and not getattr(config, "auto_fartovy_enabled", False):
                return {"status": "skipped", "reason": "disabled"}

            if self.db_engine is not None:
                guard = await get_game_guard_state(self.account_id, "fartovy", engine=self.db_engine)
                if guard.get("guard_tripped"):
                    return {"status": "skipped", "reason": "guard_tripped"}

            try:
                from core.runtime_registry import get_account_currency_lock
                async with get_account_currency_lock(self.account_id):
                    return await self._run_cycle_locked(config)
            except GameMaintenanceError:
                return {"status": "skipped", "reason": "maintenance"}
            except Exception as e:
                logger.warning("FartovyWorker error: %s", e)
                return {"status": "error", "error": str(e)}

    async def _run_cycle_locked(self, config: Optional[Any]) -> Dict[str, Any]:
        rubles_before: Optional[int] = None
        rubles_fetched = False

        async def _ensure_rubles_before() -> None:
            nonlocal rubles_before, rubles_fetched
            if not rubles_fetched:
                rubles_fetched = True
                rubles_before = await _fetch_rubles_safe(self.player_api)

        spins_done = 0
        free_spins_done = 0
        bonuses_triggered = 0
        opened_box_ids: set[int] = set()
        bonus_sync_retries = 0

        for _ in range(30):
                    raw_info = await self.fartovy_api.get_state()
                    st = parse_fartovy_state(raw_info)
                    try:
                        await notify_fartovy_goat_bonus_if_needed(
                            self.account_id,
                            raw_info,
                            db_engine=self.db_engine,
                            notifier=self.notifier,
                            state_hub=self.state_hub,
                            config=config,
                        )
                    except Exception as notify_err:
                        logger.debug("[Аккаунт %s] FartovyWorker goat notify error: %s", self.account_id, notify_err)

                    # 1. Активная бонус-игра «Козёл» (сначала все закрытые коробки boxId 1..4, затем superGame)
                    if st["bonus_active"] or st["bonus_boxes_remaining"] > 0:
                        unopened_ids = [
                            int(bid)
                            for bid in (st.get("unopened_bonus_box_ids") or [])
                            if int(bid) not in opened_box_ids
                        ]
                        if not unopened_ids and (st["bonus_boxes_remaining"] > 0 or bonus_sync_retries > 0):
                            unopened_ids = [bid for bid in (1, 2, 3, 4) if bid not in opened_box_ids]

                        target_box_id: Optional[int] = unopened_ids[0] if unopened_ids else None
                        await _ensure_rubles_before()
                        try:
                            if target_box_id is not None:
                                box_res = await self.fartovy_api.open_bonus_box(box_id=target_box_id)
                                opened_box_ids.add(target_box_id)
                            else:
                                box_res = await self.fartovy_api.open_bonus_box(side="left", super_game=True)
                        except httpx.HTTPStatusError as box_err:
                            sc = box_err.response.status_code if box_err.response is not None else 0
                            err_txt = str(getattr(box_err.response, "text", "") or box_err).lower()
                            if sc == 429:
                                logger.warning("Фартовый: HTTP 429 при открытии бонусного ящика, завершаем цикл.")
                                break
                            if "open_all_bonus_boxes_first" in err_txt:
                                bonus_sync_retries += 1
                                if bonus_sync_retries <= 4:
                                    logger.debug("Фартовый: нужно сначала открыть обычные коробки, перечитываем состояние.")
                                    if self.enable_jitter:
                                        await asyncio.sleep(random.uniform(0.6, 1.0))
                                    continue
                                logger.debug("Фартовый: бонус-игра требует закрытия коробок (%s), завершение цикла.", err_txt[:120])
                                break
                            if sc == 400:
                                if any(
                                    code in err_txt
                                    for code in (
                                        "no_active_bonus",
                                        "bonus_not_active",
                                        "bonus_already_finished",
                                        "invalid_box",
                                        "box_already_opened",
                                        "not_found",
                                    )
                                ):
                                    logger.debug(
                                        "Фартовый: терминальный HTTP 400 в бонус-игре (%s), завершаем цикл.",
                                        err_txt[:120],
                                    )
                                    break
                                if target_box_id is not None:
                                    opened_box_ids.add(target_box_id)
                                    bonus_sync_retries += 1
                                    if bonus_sync_retries <= 4:
                                        if self.enable_jitter:
                                            await asyncio.sleep(random.uniform(0.6, 1.0))
                                        continue
                                logger.debug("Фартовый: бонус-игра требует закрытия шага (%s), завершение цикла.", err_txt[:120])
                                break
                            raise
                        bonus_sync_retries = 0
                        bonuses_triggered += 1
                        b_data = (box_res.get("data") if isinstance(box_res, dict) else None) or box_res or {}
                        win_amt = int(b_data.get("win") or b_data.get("redWin") or 0)
                        if target_box_id is None:
                            try:
                                await self._notify_bonus(
                                    "Фартовый: бонус-игра «Козёл»!",
                                    f"Бонус пройден автоматически. Получено красных спичек: +{win_amt}",
                                    "fartovy_goat",
                                    box_res if isinstance(box_res, dict) else {},
                                    send_tg=False,
                                )
                            except Exception as notify_err:
                                logger.debug("[Аккаунт %s] FartovyWorker bonus notify error: %s", self.account_id, notify_err)
                        if self.enable_jitter:
                            await asyncio.sleep(random.uniform(0.6, 1.0))
                        continue

                    # 2. Фриспины «Колокол воли» или зеленые спички
                    spin_cost = max(1, int(st.get("spin_cost") or st.get("bet") or 1))
                    allow_green = bool(getattr(config, "auto_fartovy_green_matches", True))
                    can_free_spin = st["free_spins_left"] > 0
                    can_green_spin = allow_green and st["green_matches"] >= spin_cost
                    if can_free_spin or can_green_spin:
                        is_free_spin = can_free_spin
                        await _ensure_rubles_before()
                        try:
                            spin_res = await self.fartovy_api.spin(bet=spin_cost, allow_paid=False)
                        except httpx.HTTPStatusError as spin_err:
                            err_txt = str(getattr(spin_err.response, "text", "") or spin_err).lower()
                            if "open_all_bonus_boxes_first" in err_txt:
                                bonus_sync_retries += 1
                                if bonus_sync_retries <= 2:
                                    continue
                                break
                            if (
                                spin_err.response is not None
                                and spin_err.response.status_code == 400
                                and any(
                                    code in err_txt
                                    for code in (
                                        "not_enough_slots_grass",
                                        "insufficient_slots_grass",
                                        "not_enough_grass",
                                        "not_enough_free_spins",
                                    )
                                )
                            ):
                                logger.debug(
                                    "Фартовый: недостаточно ресурса для спина (%s), завершаем цикл.",
                                    err_txt[:120],
                                )
                                if self.on_wakeup_schedule is not None and st.get("next_green_match_at"):
                                    try:
                                        wake_dt = _parse_iso_utc_safe(st["next_green_match_at"]) + timedelta(seconds=3)
                                        self.on_wakeup_schedule("fartovy", wake_dt)
                                    except Exception:
                                        pass
                                break
                            raise
                        if isinstance(spin_res, dict) and spin_res.get("skipped"):
                            break
                        if is_free_spin:
                            free_spins_done += 1
                        else:
                            spins_done += 1

                        bon = analyze_spin_bonuses(spin_res)
                        if bon["is_goat_bonus"]:
                            try:
                                await notify_fartovy_goat_bonus_if_needed(
                                    self.account_id,
                                    spin_res,
                                    db_engine=self.db_engine,
                                    notifier=self.notifier,
                                    state_hub=self.state_hub,
                                    config=config,
                                )
                            except Exception as notify_err:
                                logger.debug("[Аккаунт %s] FartovyWorker goat spin notify error: %s", self.account_id, notify_err)
                        if bon["is_stalin_jackpot"]:
                            bonuses_triggered += 1
                            try:
                                await self._notify_bonus(
                                    "Фартовый: выпал «Отец народов»!",
                                    f"Получено: +{bon['win_red'] or 1000} красных спичек",
                                    "fartovy_stalin",
                                    spin_res if isinstance(spin_res, dict) else {},
                                )
                            except Exception as notify_err:
                                logger.debug("[Аккаунт %s] FartovyWorker stalin notify error: %s", self.account_id, notify_err)
                        if self.enable_jitter:
                            await asyncio.sleep(1.0)
                        continue

                    # Спички закончились -> ставим точный real-time wake-up
                    if self.on_wakeup_schedule is not None and st.get("next_green_match_at"):
                        try:
                            wake_dt = _parse_iso_utc_safe(st["next_green_match_at"]) + timedelta(seconds=3)
                            self.on_wakeup_schedule("fartovy", wake_dt)
                        except Exception:
                            pass
                    break

        did_any_action = (spins_done > 0 or free_spins_done > 0 or bonuses_triggered > 0)
        if (spins_done > 0 or free_spins_done > 0):
            try:
                from core.state_hub import state_hub
                state_hub.notify_mutation(self.account_id, "fartovy_spun", reason="fartovy_worker")
            except Exception:
                pass
        if did_any_action:
            rubles_after = await _fetch_rubles_safe(self.player_api)
            if rubles_before is not None and rubles_after is not None and rubles_after < rubles_before:
                cb_msg = f"rubles {rubles_before}->{rubles_after}"
                logger.critical("CRITICAL: Фартовый списал рубли! %s", cb_msg)
                if self.db_engine is not None:
                    await trip_game_guard(self.account_id, "fartovy", cb_msg, engine=self.db_engine)

        return {
            "status": "ok",
            "spins_done": spins_done,
            "free_spins_done": free_spins_done,
            "bonuses_triggered": bonuses_triggered,
        }
