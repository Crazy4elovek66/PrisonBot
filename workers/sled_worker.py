"""
Отдельный многопользовательский воркер события «Санки» (SledWorker):
автослив накопленной дыхалки (>= 10), выбор силы толчка (weak/normal/strong),
динамическое пробуждение к моменту восстановления 10 дыхалки и мгновенное обновление StateHub.

Fail-Closed: никаких покупок дыхалки, санок, деталей или ремонта за платные валюты.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

import httpx
from sqlalchemy import update

from client.api.sled import (
    SledAPI,
    get_min_unlocked_sled_cost,
    normalize_sled_build_preset,
    normalize_sled_push_power,
    parse_race_result,
    parse_sled_state,
    resolve_sled_preset,
    select_best_affordable_sled,
)
from core.database import get_or_create_config, get_session, is_worker_active
from core.models import ActionLog, BotConfig
from core.server_health import GameMaintenanceError, server_health_monitor

logger = logging.getLogger(__name__)


class SledWorker:
    MAX_RACES_PER_CYCLE = 25
    INTER_RACE_DELAY_SEC = 0.6
    BOOST_WAIT_BUFFER_SEC = 0.4
    MAX_BOOST_WAIT_SEC = 8.0
    MIN_WAKEUP_DELAY_SEC = 30.0

    def __init__(
        self,
        account_id: int,
        sled_api: SledAPI,
        db_engine: Optional[Any] = None,
        notifier: Optional[Any] = None,
        on_wakeup_schedule: Optional[Callable[[str, datetime], Any]] = None,
        state_hub: Optional[Any] = None,
        inter_race_delay_sec: float = INTER_RACE_DELAY_SEC,
    ) -> None:
        self.account_id = account_id
        self.sled_api = sled_api
        self.db_engine = db_engine
        self.notifier = notifier
        self.on_wakeup_schedule = on_wakeup_schedule
        self.state_hub = state_hub
        self.inter_race_delay_sec = max(0.0, float(inter_race_delay_sec))
        self._lock = asyncio.Lock()
        self._config_cache: Optional[Dict[str, Any]] = None
        self._cached_run_id: Optional[int] = None
        self._last_race_summary: Optional[Dict[str, Any]] = None
        self._breath_anchor: Optional[Dict[str, Any]] = None
        self._bad_request_backoff_until: float = 0.0

    SAFETY_SYNC_TTL_SEC = 2700.0  # 45 мин

    def _update_breath_anchor(self, parsed: Dict[str, Any]) -> None:
        if not isinstance(parsed, dict):
            return
        breath = parsed.get("breath") or {}
        now_ts = int(time.time())
        self._breath_anchor = {
            "active": bool(parsed.get("active")),
            "stamina": max(0, int(breath.get("current") or 0)),
            "max_stamina": max(1, int(breath.get("max") or 200)),
            "cost": max(1, int(breath.get("cost_per_race") or 10)),
            "interval_sec": max(1, int(breath.get("regen_interval_sec") or 144)),
            "next_regen_at_ts": breath.get("next_regen_at_ts"),
            "next_regen_in_sec": int(breath.get("next_regen_in_sec") or 0),
            "synced_ts": int(parsed.get("server_now_ts") or now_ts),
            "synced_mono": time.monotonic(),
            "parsed": parsed,
        }

    def _predict_stamina_from_anchor(self) -> Optional[Dict[str, Any]]:
        anchor = self._breath_anchor
        if anchor is None and self.state_hub is not None and hasattr(self.state_hub, "get_domain_state"):
            dom = self.state_hub.get_domain_state(self.account_id, "sled")
            if dom is not None and isinstance(getattr(dom, "data", None), dict) and dom.data:
                mono_ts = float(getattr(dom, "monotonic_ts", 0.0) or 0.0)
                if mono_ts > 0.0 and (time.monotonic() - mono_ts) < self.SAFETY_SYNC_TTL_SEC:
                    self._update_breath_anchor(dom.data)
                    anchor = self._breath_anchor
        if anchor is None:
            return None
        if (time.monotonic() - float(anchor["synced_mono"])) >= self.SAFETY_SYNC_TTL_SEC:
            return None
        if not anchor["active"]:
            return {"active": False, "predicted": 0, "cost": anchor["cost"], "wait_sec": 0}

        cur = anchor["stamina"]
        max_b = anchor["max_stamina"]
        cost = anchor["cost"]
        interval_sec = anchor["interval_sec"]
        now_ts = int(time.time())
        next_at = anchor.get("next_regen_at_ts")
        if cur < max_b:
            if next_at is not None:
                next_at_i = int(next_at)
                if now_ts >= next_at_i:
                    gained = ((now_ts - next_at_i) // interval_sec) + 1
                    cur = min(max_b, cur + gained)
                    next_rem = max(1, interval_sec - ((now_ts - next_at_i) % interval_sec))
                else:
                    next_rem = max(1, next_at_i - now_ts)
            else:
                elapsed = max(0, now_ts - int(anchor["synced_ts"]))
                gained = elapsed // interval_sec
                cur = min(max_b, cur + gained)
                next_rem = max(1, interval_sec - (elapsed % interval_sec))
        else:
            next_rem = 0

        needed = max(0, cost - cur)
        wait_sec = (next_rem + max(0, needed - 1) * interval_sec) if needed > 0 else 0
        return {"active": True, "predicted": cur, "cost": cost, "wait_sec": wait_sec}

    def _publish_state(self, parsed: Dict[str, Any], reason: str = "sled_updated", emit_mutation: bool = True) -> None:
        self._update_breath_anchor(parsed)
        hub = self.state_hub
        if hub is None:
            return
        try:
            if emit_mutation and hasattr(hub, "notify_mutation"):
                hub.notify_mutation(self.account_id, reason, extra_domains=["player", "sled"])
            if hasattr(hub, "set_domain_data"):
                hub.set_domain_data(self.account_id, "sled", parsed)
            if hasattr(hub, "update_slice"):
                breath = parsed.get("breath") or {}
                hub.update_slice(
                    self.account_id,
                    "sled",
                    {
                        "sled_active": bool(parsed.get("active")),
                        "sled_breath_current": int(breath.get("current") or 0),
                        "sled_breath_max": int(breath.get("max") or 200),
                        "sled_tokens": int(parsed.get("tokens") or 0),
                        "sled_tokens_by_kind": dict(parsed.get("tokens_by_kind") or {}),
                        "sled_parts": int(parsed.get("parts") or 0),
                        "sled_level": int(parsed.get("level") or 0),
                        "sled_durability": int((parsed.get("sled") or {}).get("durability") or 0),
                        "sled_max_durability": int((parsed.get("sled") or {}).get("max_durability") or 0),
                    },
                )
        except Exception as exc:
            logger.debug("SledWorker publish_state failed: %s", exc)

    async def _log_race_action(self, summary: Dict[str, Any]) -> None:
        if self.db_engine is None:
            return
        try:
            async with get_session(self.db_engine) as session:
                session.add(
                    ActionLog(
                        account_id=self.account_id,
                        action_type="sled_race",
                        endpoint="/api/sani/race/result",
                        status_code=200,
                        success=True,
                        details=summary,
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.debug("SledWorker ActionLog failed: %s", exc)

    def _schedule_next_breath_wakeup(self, parsed: Dict[str, Any]) -> Optional[datetime]:
        if self.on_wakeup_schedule is None or not parsed.get("active"):
            return None
        breath = parsed.get("breath") or {}
        cost = max(1, int(breath.get("cost_per_race") or 10))
        current = int(breath.get("current") or 0)
        if current >= cost:
            return None

        interval_sec = max(1, int(breath.get("regen_interval_sec") or 144))
        next_in = int(breath.get("next_regen_in_sec") or interval_sec)
        needed = max(1, cost - current)
        wait_sec = max(
            self.MIN_WAKEUP_DELAY_SEC,
            float(next_in + (needed - 1) * interval_sec + 5),
        )
        wakeup_dt = datetime.now(timezone.utc) + timedelta(seconds=wait_sec)
        try:
            self.on_wakeup_schedule("sled", wakeup_dt)
        except Exception as exc:
            logger.debug("SledWorker wakeup schedule failed: %s", exc)
        return wakeup_dt

    async def _ensure_event_config(self, raw_state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        run_id = raw_state.get("runId")
        if self._config_cache is None or (run_id is not None and run_id != self._cached_run_id):
            if hasattr(self.sled_api, "get_config"):
                try:
                    cfg_data = await self.sled_api.get_config()
                    if isinstance(cfg_data, dict) and cfg_data:
                        self._config_cache = cfg_data
                        self._cached_run_id = run_id
                except GameMaintenanceError:
                    raise
                except Exception as exc:
                    logger.debug("SledWorker get_config fallback to defaults: %s", exc)
        return self._config_cache

    async def _persist_tracked_sled(
        self,
        config: Optional[Any],
        tracked_id: Optional[int],
        tracked_durability: int,
    ) -> None:
        dur_val = max(0, int(tracked_durability or 0))
        if config is not None:
            try:
                setattr(config, "sled_tracked_durability", dur_val)
                if tracked_id is not None:
                    setattr(config, "sled_tracked_id", int(tracked_id))
            except Exception:
                pass
        if self.db_engine is None:
            return
        try:
            vals: Dict[str, Any] = {"sled_tracked_durability": dur_val}
            if tracked_id is not None:
                vals["sled_tracked_id"] = int(tracked_id)
            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(**vals)
                )
                await session.commit()
        except Exception as exc:
            logger.debug("SledWorker _persist_tracked_sled failed: %s", exc)

    async def _log_buy_action(self, sled_id: int, price: int, durability: int) -> None:
        if self.db_engine is None:
            return
        try:
            async with get_session(self.db_engine) as session:
                session.add(
                    ActionLog(
                        account_id=self.account_id,
                        action_type="sled_buy",
                        endpoint="/api/sani/shop/sled",
                        status_code=200,
                        success=True,
                        details={"sled_id": int(sled_id), "price": int(price), "durability": int(durability)},
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.debug("SledWorker ActionLog sled_buy failed: %s", exc)

    async def _log_part_install_action(self, part_id: int, slot: str, price: int, preset_key: str) -> None:
        if self.db_engine is None:
            return
        try:
            async with get_session(self.db_engine) as session:
                session.add(
                    ActionLog(
                        account_id=self.account_id,
                        action_type="sled_part_install",
                        endpoint="/api/sani/shop/part",
                        status_code=200,
                        success=True,
                        details={
                            "part_id": int(part_id),
                            "slot": str(slot),
                            "price_details": int(price),
                            "preset": str(preset_key),
                        },
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.debug("SledWorker ActionLog sled_part_install failed: %s", exc)

    async def apply_build_preset(
        self,
        raw_state: Dict[str, Any],
        parsed: Dict[str, Any],
        config: Optional[Any],
        *,
        force_preset_key: Optional[str] = None,
        force_enable: bool = False,
    ) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        """
        Проверяет 4 слота саней и при необходимости устанавливает недостающие детали пресета.
        Fail-Closed: тратит только шестеренки (details), никогда не покупает уже установленную деталь.
        Если все 4 детали уже установлены -> 0 запросов к игре.
        """
        if not force_enable and (config is None or not bool(getattr(config, "sled_auto_build", False))):
            return raw_state, parsed, {"applied": False, "reason": "disabled", "installed_count": 0}

        sled_info = parsed.get("sled") or {}
        if sled_info.get("on_plank") or parsed.get("active_race") is not None:
            return raw_state, parsed, {"applied": False, "reason": "on_plank_or_active_race", "installed_count": 0}

        preset_key = normalize_sled_build_preset(
            force_preset_key if force_preset_key is not None else getattr(config, "sled_build_preset", "best_efficiency")
        )
        current_parts = list(sled_info.get("parts") or [])
        resolved = resolve_sled_preset(self._config_cache, preset_key, current_part_ids=current_parts)
        if not resolved.get("parts"):
            return raw_state, parsed, {"applied": False, "reason": "no_parts_in_config", "installed_count": 0}
        if resolved.get("already_installed"):
            return raw_state, parsed, {"applied": False, "reason": "already_installed", "installed_count": 0}

        level = int(parsed.get("level") or 0)
        details = int(parsed.get("parts") or 0)
        merged_raw = dict(raw_state)
        installed_parts: List[int] = []

        for part in resolved["parts"]:
            if part.get("installed"):
                continue
            if str(part.get("currency") or "").lower() != "details":
                continue
            min_lvl = int(part.get("min_level") or 0)
            price = max(0, int(part.get("price") or 0))
            if level < min_lvl or details < price:
                continue
            try:
                res = await self.sled_api.buy_part(int(part["part_id"]))
                await server_health_monitor.record_success()
            except GameMaintenanceError:
                raise
            except Exception as exc:
                logger.warning(
                    "SledWorker buy_part(%s) failed for account %s: %s",
                    part.get("part_id"),
                    self.account_id,
                    exc,
                )
                continue

            if not isinstance(res, dict) or res.get("error") or res.get("success") is False:
                continue

            for key in ("sled", "details"):
                if key in res and res[key] is not None:
                    merged_raw[key] = res[key]
            if "details" in res and res["details"] is not None:
                details = int(res["details"])
            else:
                details = max(0, details - price)

            installed_parts.append(int(part["part_id"]))
            await self._log_part_install_action(int(part["part_id"]), str(part["slot"]), price, preset_key)
            if self.inter_race_delay_sec > 0:
                await asyncio.sleep(min(0.6, max(0.4, self.inter_race_delay_sec * 0.4)))

        if not installed_parts:
            return raw_state, parsed, {"applied": False, "reason": "insufficient_gears_or_level", "installed_count": 0}

        new_parsed = parse_sled_state(
            merged_raw,
            config_payload=self._config_cache,
            last_race=self._last_race_summary,
        )
        self._publish_state(new_parsed, reason="sled_updated")
        return merged_raw, new_parsed, {
            "applied": True,
            "preset": preset_key,
            "installed_count": len(installed_parts),
            "installed_part_ids": installed_parts,
        }

    async def _ensure_sled_before_race(
        self,
        raw_state: Dict[str, Any],
        parsed: Dict[str, Any],
        config: Optional[Any],
    ) -> tuple[bool, Dict[str, Any], Dict[str, Any], Optional[str]]:
        """
        При auto_sled_buy_sled == True проверяет прочность («отметку») до старта заезда.
        Если санки сломаны/отсутствуют и хватает шестеренок - покупает самые дорогие доступные.
        Возвращает (ok_to_race, raw_state, parsed, reason).
        """
        if config is None or not bool(getattr(config, "auto_sled_buy_sled", False)):
            return True, raw_state, parsed, None

        sled_info = parsed.get("sled") or {}
        cur_dur = int(sled_info.get("durability") or 0)
        max_dur = int(sled_info.get("max_durability") or 0)
        tracked_dur = int(getattr(config, "sled_tracked_durability", 0) or 0)

        # Если есть активные санки с ненулевой прочностью - фиксируем отметку и едем
        if cur_dur > 0 and max_dur > 0 and tracked_dur > 0:
            return True, raw_state, parsed, None

        # Если в игре прочность есть, но отметка еще не синхронизирована - синхронизируем
        if cur_dur > 0 and max_dur > 0:
            await self._persist_tracked_sled(config, getattr(config, "sled_tracked_id", None), cur_dur)
            return True, raw_state, parsed, None

        # Санки сломаны или отсутствуют (cur_dur <= 0 или max_dur <= 0 или tracked_dur <= 0)
        level = int(parsed.get("level") or 0)
        details = int(parsed.get("parts") or 0)
        best = select_best_affordable_sled(self._config_cache, level=level, details=details)
        if best is None:
            min_cost = get_min_unlocked_sled_cost(self._config_cache, level=level)
            if min_cost is not None and details >= min_cost:
                return False, raw_state, parsed, "sled_buy_blocked"
            # Шестеренок пока не хватает на самые дешевые санки -> 1 заезд для фарма шестеренок
            return True, raw_state, parsed, None

        try:
            buy_res = await self.sled_api.buy_sled(best["sled_id"])
            await server_health_monitor.record_success()
        except GameMaintenanceError:
            raise
        except Exception as exc:
            logger.warning("SledWorker buy_sled failed for account %s: %s", self.account_id, exc)
            return False, raw_state, parsed, "sled_buy_failed"

        if not isinstance(buy_res, dict) or buy_res.get("error") or buy_res.get("success") is False:
            return False, raw_state, parsed, "sled_buy_failed"

        merged_raw = dict(raw_state)
        for key in ("sled", "details"):
            if key in buy_res and buy_res[key] is not None:
                merged_raw[key] = buy_res[key]

        new_parsed = parse_sled_state(
            merged_raw,
            config_payload=self._config_cache,
            last_race=self._last_race_summary,
        )
        new_dur = int((new_parsed.get("sled") or {}).get("durability") or best["durability"] or 0)
        await self._persist_tracked_sled(config, best["sled_id"], new_dur)
        await self._log_buy_action(best["sled_id"], best["price"], new_dur)
        self._publish_state(new_parsed, reason="sled_updated")
        return True, merged_raw, new_parsed, None

    async def execute_single_race(
        self,
        raw_state: Dict[str, Any],
        push_power: str = "normal",
        config: Optional[Any] = None,
    ) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        """Выполняет 1 полный заезд (start -> boost -> wait -> result) и возвращает (new_raw_state, parsed, summary)."""
        norm_power = normalize_sled_push_power(push_power)
        race_obj = raw_state.get("race") if isinstance(raw_state.get("race"), dict) else None

        if race_obj is None:
            start_res = await self.sled_api.start_race()
            await server_health_monitor.record_success()
            if isinstance(start_res, dict):
                if isinstance(start_res.get("race"), dict):
                    race_obj = start_res["race"]
                if "breath" in start_res:
                    raw_state["breath"] = start_res["breath"]
                if "breathAt" in start_res:
                    raw_state["breathAt"] = start_res["breathAt"]

        # Выбор силы толчка (weak / normal / strong)
        await self.sled_api.select_boost(norm_power)

        # Ожидание окончания окна выбора буста (если сервер вернул boostUntilMs в будущем)
        if isinstance(race_obj, dict):
            boost_until_ms = int(race_obj.get("boostUntilMs") or 0)
            if boost_until_ms > 0:
                now_ms = int(time.time() * 1000)
                wait_sec = (boost_until_ms - now_ms) / 1000.0 + self.BOOST_WAIT_BUFFER_SEC
                if 0.0 < wait_sec <= self.MAX_BOOST_WAIT_SEC:
                    await asyncio.sleep(wait_sec)

        # Получение результата (с коротким ретраем, если окно буста закрывается с лагом)
        res_raw: Dict[str, Any] = {}
        for attempt in range(3):
            res_raw = await self.sled_api.finish_race()
            err_val = str((res_raw or {}).get("error") or "").lower()
            if err_val in ("busy", "boost_window", "race_not_ready") and attempt < 2:
                await asyncio.sleep(1.0)
                continue
            break

        await server_health_monitor.record_success()
        summary = parse_race_result(res_raw)
        self._last_race_summary = summary

        # Обновляем сырое состояние из ответа результата (или запрашиваем get_state при необходимости)
        merged_raw = dict(raw_state)
        merged_raw["race"] = None
        for key in ("points", "level", "details", "tokens", "sled", "streak", "breath", "breathAt"):
            if key in res_raw and res_raw[key] is not None:
                merged_raw[key] = res_raw[key]

        if "breath" not in res_raw:
            cost = int((self._config_cache or {}).get("breath", {}).get("raceCost") or 10)
            merged_raw["breath"] = max(0, int(merged_raw.get("breath") or 0) - cost)

        parsed = parse_sled_state(
            merged_raw,
            config_payload=self._config_cache,
            last_race=summary,
        )
        # Обновляем «отметку» прочности после каждого заезда
        sled_after = parsed.get("sled") or {}
        if summary.get("outcome") == "destroy" or int(sled_after.get("durability") or 0) <= 0:
            await self._persist_tracked_sled(config, getattr(config, "sled_tracked_id", None) if config else None, 0)
        else:
            await self._persist_tracked_sled(
                config,
                getattr(config, "sled_tracked_id", None) if config else None,
                int(sled_after.get("durability") or 0),
            )
        self._publish_state(parsed, reason="sled_race")
        await self._log_race_action(summary)
        return merged_raw, parsed, summary

    async def run_cycle(self, config: Optional[Any] = None, force: bool = False) -> Dict[str, Any]:
        if server_health_monitor.is_maintenance:
            return {"status": "skipped", "reason": "maintenance"}

        from core.event_lifecycle import event_lifecycle_service
        if not event_lifecycle_service.is_event_active("sled"):
            return {"status": "ok", "active": False, "ended": True, "races_done": 0}

        async with self._lock:
            if config is None and self.db_engine is not None:
                config = await get_or_create_config(self.account_id, self.db_engine)
            if not force and config is not None and not is_worker_active(config):
                return {"status": "skipped", "reason": "paused"}
            if not force and config is not None and not getattr(config, "auto_sled_enabled", False):
                return {"status": "skipped", "reason": "disabled"}

            if not force and time.monotonic() < getattr(self, "_bad_request_backoff_until", 0.0):
                return {"status": "skipped", "reason": "backoff_400"}

            if not force:
                pred = self._predict_stamina_from_anchor()
                if pred is not None:
                    if not pred["active"]:
                        return {"status": "ok", "active": False, "races_done": 0, "skipped_local_accumulation": True}
                    if pred["predicted"] < pred["cost"]:
                        mm = pred["wait_sec"] // 60
                        ss = pred["wait_sec"] % 60
                        logger.debug(
                            "[Sled Acc %s] Копим дыхалку локально: ~%s/%s, до заезда ~%02d:%02d",
                            self.account_id,
                            pred["predicted"],
                            pred["cost"],
                            mm,
                            ss,
                        )
                        if self.on_wakeup_schedule is not None and pred["wait_sec"] > 0:
                            try:
                                w_sec = max(self.MIN_WAKEUP_DELAY_SEC, float(pred["wait_sec"] + 5))
                                self.on_wakeup_schedule("sled", datetime.now(timezone.utc) + timedelta(seconds=w_sec))
                            except Exception:
                                pass
                        return {
                            "status": "ok",
                            "active": True,
                            "races_done": 0,
                            "skipped_local_accumulation": True,
                            "predicted_stamina": pred["predicted"],
                        }

            try:
                raw_state = await self.sled_api.get_state()
                if isinstance(raw_state, dict) and raw_state.get("ended"):
                    return {"status": "ok", "active": False, "ended": True, "races_done": 0}
                await server_health_monitor.record_success()
                await self._ensure_event_config(raw_state)
                parsed = parse_sled_state(
                    raw_state,
                    config_payload=self._config_cache,
                    last_race=self._last_race_summary,
                )
                self._publish_state(parsed, reason="sled_updated", emit_mutation=False)

                if not parsed["active"]:
                    return {"status": "ok", "active": False, "races_done": 0, "state": parsed}

                # Синхронизация «отметки» прочности при входе в цикл
                if config is not None:
                    cur_dur = int((parsed.get("sled") or {}).get("durability") or 0)
                    max_dur = int((parsed.get("sled") or {}).get("max_durability") or 0)
                    synced_dur = cur_dur if (cur_dur > 0 and max_dur > 0) else 0
                    await self._persist_tracked_sled(config, getattr(config, "sled_tracked_id", None), synced_dur)

                push_power = normalize_sled_push_power(getattr(config, "sled_push_power", "normal"))
                cost = max(1, int(parsed["breath"]["cost_per_race"] or 10))
                races_done = 0
                build_checked_in_cycle = False

                while (
                    (parsed.get("active_race") is not None or parsed["breath"]["current"] >= cost)
                    and races_done < self.MAX_RACES_PER_CYCLE
                ):
                    if parsed.get("active_race") is None:
                        ok_to_race, raw_state, parsed, stop_reason = await self._ensure_sled_before_race(
                            raw_state, parsed, config
                        )
                        if not ok_to_race:
                            return {
                                "status": "error",
                                "reason": stop_reason or "sled_buy_failed",
                                "races_done": races_done,
                                "state": parsed,
                            }
                        if not build_checked_in_cycle:
                            build_checked_in_cycle = True
                            raw_state, parsed, _ = await self.apply_build_preset(raw_state, parsed, config)
                    raw_state, parsed, _ = await self.execute_single_race(
                        raw_state, push_power=push_power, config=config
                    )
                    races_done += 1
                    if (
                        (parsed.get("active_race") is not None or parsed["breath"]["current"] >= cost)
                        and races_done < self.MAX_RACES_PER_CYCLE
                        and self.inter_race_delay_sec > 0
                    ):
                        await asyncio.sleep(self.inter_race_delay_sec)

                wakeup_dt = self._schedule_next_breath_wakeup(parsed)
                return {
                    "status": "ok",
                    "active": True,
                    "races_done": races_done,
                    "last_race": self._last_race_summary,
                    "wakeup_at": wakeup_dt.isoformat() if wakeup_dt else None,
                    "state": parsed,
                }
            except GameMaintenanceError:
                return {"status": "skipped", "reason": "maintenance"}
            except httpx.HTTPStatusError as exc:
                sc = exc.response.status_code if exc.response is not None else 0
                if sc == 429:
                    backoff_sec = 90
                    logger.warning(
                        "SledWorker HTTP 429 for account %s, backoff %ss (anchor preserved): %s",
                        self.account_id,
                        backoff_sec,
                        exc,
                    )
                    if self.on_wakeup_schedule is not None:
                        try:
                            self.on_wakeup_schedule("sled", datetime.now(timezone.utc) + timedelta(seconds=backoff_sec))
                        except Exception:
                            pass
                    return {"status": "rate_limited", "retry_after_sec": backoff_sec, "error": str(exc)}
                if sc == 400:
                    backoff_sec = 600
                    self._bad_request_backoff_until = time.monotonic() + backoff_sec
                    logger.warning(
                        "[Аккаунт %s] SledWorker HTTP 400, backoff %ss: %s",
                        self.account_id,
                        backoff_sec,
                        exc,
                    )
                    if self.on_wakeup_schedule is not None:
                        try:
                            self.on_wakeup_schedule("sled", datetime.now(timezone.utc) + timedelta(seconds=backoff_sec))
                        except Exception:
                            pass
                    return {"status": "backoff", "retry_after_sec": backoff_sec, "error": str(exc)}
                logger.warning("SledWorker error for account %s: %s", self.account_id, exc)
                return {"status": "error", "error": str(exc)}
            except Exception as exc:
                logger.warning("SledWorker error for account %s: %s", self.account_id, exc)
                return {"status": "error", "error": str(exc)}
