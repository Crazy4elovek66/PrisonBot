"""
Независимый реальновременной воркер Зарубов:
автозапуск выбранного тира, сбор наград и выполнение ТОЛЬКО безопасных бесплатных задач.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from core.database import get_or_create_config, is_worker_active
from core.drop_parser import DropParser
from core.server_health import GameMaintenanceError, server_health_monitor
from client.api.zaruby import ZarubyAPI, parse_zaruby_state

logger = logging.getLogger(__name__)


class ZarubyWorker:
    def __init__(
        self,
        account_id: int,
        zaruby_api: ZarubyAPI,
        player_api: Optional[Any] = None,
        fartovy_worker: Optional[Any] = None,
        db_engine: Optional[Any] = None,
        notifier: Optional[Any] = None,
        on_wakeup_schedule: Optional[Callable[[str, datetime], Any]] = None,
        state_hub: Optional[Any] = None,
    ) -> None:
        self.account_id = account_id
        self.zaruby_api = zaruby_api
        self.player_api = player_api
        self.fartovy_worker = fartovy_worker
        self.db_engine = db_engine
        self.notifier = notifier
        self.on_wakeup_schedule = on_wakeup_schedule
        self.state_hub = state_hub
        self._lock = asyncio.Lock()

    async def run_cycle(self, config: Optional[Any] = None) -> Dict[str, Any]:
        if server_health_monitor.is_maintenance:
            return {"status": "skipped", "reason": "maintenance"}

        async with self._lock:
            if config is None and self.db_engine is not None:
                config = await get_or_create_config(self.account_id, self.db_engine)
            if config is not None and not is_worker_active(config):
                return {"status": "skipped", "reason": "paused"}
            if config is not None and not getattr(config, "auto_zaruby_enabled", False):
                return {"status": "skipped", "reason": "disabled"}

            try:
                raw_st = await self.zaruby_api.get_state()
                res_health = server_health_monitor.record_success()
                if inspect.isawaitable(res_health):
                    await res_health
                parsed = parse_zaruby_state(raw_st, config=config)

                claimed = False
                started = False
                safe_actions_done = 0

                def _is_reward_pending_err(err_or_res: Any) -> bool:
                    if isinstance(err_or_res, dict):
                        err_code = str(err_or_res.get("error") or err_or_res.get("code") or "").lower()
                        msg = str(err_or_res.get("message") or "").lower()
                        return err_code == "reward_pending" or "reward_pending" in msg
                    resp = getattr(err_or_res, "response", None)
                    body = str(getattr(resp, "text", "") or "") if resp is not None else ""
                    return "reward_pending" in f"{err_or_res} {body}".lower()

                async def _claim_and_refresh(cur_parsed: Dict[str, Any]) -> Dict[str, Any]:
                    nonlocal claimed
                    c_res = await self.zaruby_api.claim_reward()
                    claimed = True
                    from bot.notifier import dispatch_notification
                    await dispatch_notification(
                        self.account_id,
                        {
                            "category": "business",
                            "event_type": "zaruby_claim",
                            "title": "Зарубы: награда собрана",
                            "body": f"Режим: {cur_parsed['tier_title']}",
                            "meta_json": c_res if isinstance(c_res, dict) else {},
                        },
                        db_engine=self.db_engine,
                        notifier=self.notifier,
                        state_hub=self.state_hub,
                        tg_text=f"<b>Зарубы: награда собрана!</b>\nРежим: {cur_parsed['tier_title']}",
                        config=config,
                    )
                    fresh_raw = await self.zaruby_api.get_state()
                    return parse_zaruby_state(fresh_raw, config=config)

                # 1. Забор награды за завершенный заруб
                if parsed.get("pending_reward") or parsed.get("can_claim"):
                    try:
                        parsed = await _claim_and_refresh(parsed)
                    except GameMaintenanceError:
                        raise
                    except Exception as ce:
                        logger.warning("Zaruby claim error: %s", ce)

                # 2. Старт нового заруба, если активного нет (с автодобором reward_pending и 1 повтором)
                if not parsed["active"]:
                    tier = str(getattr(config, "auto_zaruby_tier", "pacan") or "pacan")
                    for _attempt in range(2):
                        try:
                            s_res = await self.zaruby_api.start_zarub(tier=tier)
                            if isinstance(s_res, dict) and s_res.get("success") is False and _is_reward_pending_err(s_res):
                                if _attempt == 0:
                                    parsed = await _claim_and_refresh(parsed)
                                    continue
                                logger.warning("Zaruby start вернул reward_pending после сбора награды.")
                                break
                            started = True
                            raw_st = await self.zaruby_api.get_state()
                            parsed = parse_zaruby_state(raw_st, config=config)
                            break
                        except GameMaintenanceError:
                            raise
                        except Exception as se:
                            if _is_reward_pending_err(se) and _attempt == 0:
                                logger.info("Zaruby start вернул reward_pending - забираем награду и повторяем старт.")
                                try:
                                    parsed = await _claim_and_refresh(parsed)
                                    continue
                                except GameMaintenanceError:
                                    raise
                                except Exception as ce:
                                    logger.warning("Zaruby claim при reward_pending завершился ошибкой: %s", ce)
                                    break
                            if _is_reward_pending_err(se):
                                logger.warning("Zaruby start повторно вернул reward_pending после сбора награды - пропуск тика.")
                                break
                            raise

                # 3. Выполнение только safe_auto задач (без урона, платных и конфликта энергии)
                for task in parsed.get("tasks") or []:
                    if task.get("completed"):
                        continue
                    if task.get("classification") != "safe_auto":
                        continue
                    t_type = int(task.get("type") or 0)
                    if t_type == 13 and self.fartovy_worker is not None:
                        fw_res = await self.fartovy_worker.run_cycle(config=config)
                        if (fw_res.get("spins_done") or 0) > 0:
                            safe_actions_done += 1

                # 4. Планируем точный real-time wake-up только в будущем
                if self.on_wakeup_schedule is not None and parsed.get("end_unix", 0) > 0:
                    wake_dt = datetime.fromtimestamp(int(parsed["end_unix"]) + 5, tz=timezone.utc)
                    if wake_dt > datetime.now(timezone.utc):
                        self.on_wakeup_schedule("zaruby", wake_dt)

                try:
                    from core.state_hub import state_hub
                    state_hub.set_domain_data(self.account_id, "zaruby", parsed)
                    if claimed or started or safe_actions_done > 0:
                        state_hub.notify_mutation(self.account_id, "zarub_updated", reason="zaruby_worker")
                except Exception:
                    pass

                return {
                    "status": "ok",
                    "claimed": claimed,
                    "started": started,
                    "safe_actions_done": safe_actions_done,
                    "summary_label": parsed["summary_label"],
                    "active": parsed["active"],
                }
            except GameMaintenanceError:
                return {"status": "skipped", "reason": "maintenance"}
            except Exception as e:
                logger.warning("ZarubyWorker error: %s", e)
                return {"status": "error", "error": str(e)}
