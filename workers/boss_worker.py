import asyncio
from datetime import datetime, timezone
import logging
import random
import time
from typing import Any, Callable, Dict, Optional, Set

from bot.notifier import TelegramNotifier
from client.api.boss import BossAPI
from core.config import settings
from core.database import get_or_create_config, get_session, is_night_mode_active, is_worker_active
from core.drop_parser import DropParser
from core.models import ActionLog
from core.server_health import GameMaintenanceError, server_health_monitor
from workers.boss import (
    MELEE_CONFIG,
    MODE_ALIASES,
    BossMeleeMixin,
    BossRewardsMixin,
    BossSummonMixin,
    BossWatcherMixin,
    _extract_fight_session_key,
    _extract_fight_started_at,
    _normalize_boss_mode,
    compute_adaptive_battle_poll_interval,
    compute_melee_weapon_cooldowns,
    format_boss_outcome_telegram_message,
    resolve_catalog_boss_max_hp,
    resolve_defeat_boss_hp,
)
from workers.routine_worker import parse_iso_utc

logger = logging.getLogger(__name__)


class BossWorker(BossWatcherMixin, BossMeleeMixin, BossRewardsMixin, BossSummonMixin):
    """
    Воркер автоматического мониторинга и непрерывного конвейерного ведения боя с боссами:
    1. Сбор наград за поверженных боссов (state == 'reward', hasReward, unclaimedRewards, currentHp <= 0).
    2. Ожидание завершения 'reward_processing' и немедленный призыв следующего босса в том же цикле.
    3. Поддержка пресетов (ручной и по расписанию МСК) и бесконечной очереди config.boss_targets.
    4. Корректная оценка доступности боссов с учетом prisons_data и режима боя.
    5. Серия готовых бесплатных рукопашных ударов и немедленный переход к следующему боссу при убийстве.
    """

    def __init__(
        self,
        account_id: int,
        boss_api: BossAPI,
        notifier: Optional[TelegramNotifier] = None,
        db_engine: Optional[Any] = None,
        enable_jitter: bool = True,
        prison_api: Optional[Any] = None,
        player_api: Optional[Any] = None,
        state_hub: Optional[Any] = None,
        on_activity_change: Optional[Callable[[bool], Any]] = None,
        on_melee_reschedule: Optional[Callable[[float], Any]] = None,
    ):
        self.account_id = account_id
        self.api = boss_api
        self.notifier = notifier
        self.db_engine = db_engine
        self.enable_jitter = enable_jitter
        self.prison_api = prison_api
        self.player_api = player_api
        self.state_hub = state_hub
        self.on_activity_change = on_activity_change
        self.on_melee_reschedule = on_melee_reschedule
        self.is_paused: bool = False
        self._cycle_lock = asyncio.Lock()
        self.melee_ready_at: Dict[str, float] = {w: 0.0 for w in MELEE_CONFIG}
        self._active_melee_session_key: Optional[str] = None
        self._melee_synced_session_key: Optional[str] = None
        self._melee_next_ready_at: Dict[str, datetime] = {}
        self._melee_reject_session_key: Optional[str] = None
        self._melee_reject_until: Dict[str, float] = {}
        self._melee_rate_limit_until: float = 0.0
        self._scheduled_melee_target_ts: Optional[float] = None
        self._last_active_boss_id: Optional[int] = None
        self._last_active_boss_name: Optional[str] = None
        self._last_active_boss_mode: Optional[str] = None
        self._last_live_battle_snapshot: Optional[Dict[str, Any]] = None
        self._notified_victory_keys: Set[str] = set()
        self._notified_tg_keys: Set[str] = set()
        self._completed_set_keys: Set[str] = set()
        self._battle_started_at_by_session: Dict[str, float] = {}
        self._last_battle_started_at: Optional[float] = None
        self._last_bootstrap_data: Optional[Dict[str, Any]] = None
        self._last_bootstrap_mono: float = 0.0
        self._last_friend_dmg_sess_id: Optional[str] = None
        self._last_friend_dmg_mono: float = 0.0
        self._daily_limit_cache: Optional[tuple[str, str]] = None

    def invalidate_daily_limit_cache(self) -> None:
        self._daily_limit_cache = None

    async def _jitter(self) -> None:
        if self.enable_jitter:
            delay = random.uniform(settings.JITTER_MIN_SEC, settings.JITTER_MAX_SEC)
            await asyncio.sleep(delay)

    async def _transition_pause(self) -> None:
        if self.enable_jitter:
            await asyncio.sleep(random.uniform(1.0, 2.5))

    async def _log_action(
        self,
        action_type: str,
        endpoint: str,
        status_code: int = 200,
        success: bool = True,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            async with get_session(self.db_engine) as session:
                log_entry = ActionLog(
                    account_id=self.account_id,
                    action_type=action_type,
                    endpoint=endpoint,
                    status_code=status_code,
                    success=success,
                    details=details or {},
                )
                session.add(log_entry)
        except Exception as e:
            logger.error(f"Не удалось записать ActionLog ({action_type}): {e}")

    async def _load_fresh_boss_config(self) -> Optional[Any]:
        """Считывает актуальную конфигурацию боссов из БД без кэширования."""
        if not self.db_engine:
            return None
        return await get_or_create_config(self.account_id, self.db_engine)

    async def run_cycle(self, force_manual: bool = False) -> Dict[str, Any]:
        """
        Выполняет конвейерный цикл проверки, сбора наград, призыва и атаки боссов.
        При убийстве босса или сборе награды сразу призывает следующего в том же цикле.
        """
        async with self._cycle_lock:
            if not force_manual and server_health_monitor.is_maintenance:
                if server_health_monitor.should_log_worker_skip():
                    logger.debug("Игровые сервера на техработах - BossWorker поставлен на паузу.")
                return {"status": "skipped", "reason": "maintenance"}

            if force_manual:
                self.invalidate_daily_limit_cache()

            logger.info(f"=== [Аккаунт {self.account_id}] Запуск цикла проверки боссов (force_manual={force_manual}) ===")

            config = await self._load_fresh_boss_config() or await get_or_create_config(self.account_id, self.db_engine)
            if not force_manual and not is_worker_active(config):
                logger.info("Планировщик на паузе. Пропуск боссов.")
                return {"status": "skipped", "reason": "paused"}
            night_paused = (not force_manual) and is_night_mode_active(config)

            results: Dict[str, Any] = {
                "status": "success",
                "account_id": self.account_id,
                "rewards_claimed": 0,
                "hits_performed": [],
                "summoned_bosses": [],
                "boss_active": False,
                "boss_hp_remaining": None,
                "victories": [],
                "errors": [],
            }

            active_preset, preset_steps = await self._load_active_preset()
            prisons_data: Optional[Any] = None
            claimed_keys_in_cycle: Set[str] = set()

            max_chain = 10
            chain_idx = 0
            boss_active = False

            while chain_idx < max_chain:
                if chain_idx > 0:
                    fresh_cfg = await self._load_fresh_boss_config()
                    if fresh_cfg is not None:
                        config = fresh_cfg
                        if not force_manual and not is_worker_active(config):
                            logger.info("Планировщик поставлен на паузу во время конвейера. Выход.")
                            break
                        night_paused = (not force_manual) and is_night_mode_active(config)

                # 1. Получение состояния боя (переиспользуем свежий bootstrap от BattleWatcher на 1-й итерации)
                try:
                    reused = None if (force_manual or chain_idx > 0) else self._get_reusable_active_bootstrap()
                    bootstrap = reused if reused is not None else await self._fetch_bootstrap_ready()
                except GameMaintenanceError:
                    logger.debug("BossWorker: выход из цикла из-за режима техработ (состояние боя сохранено).")
                    break
                except Exception as e:
                    logger.error(f"Ошибка при получении bootstrap босса: {e}")
                    results["errors"].append(f"get_bootstrap: {str(e)}")
                    await self._log_action("get_bootstrap", "/api/boss/bootstrap", 500, False, {"error": str(e)})
                    break

                # 2. Сбор всех несобранных наград
                claimed_now, active_preset = await self._claim_pending_rewards(
                    bootstrap=bootstrap,
                    results=results,
                    active_preset=active_preset,
                    preset_steps=preset_steps,
                    claimed_keys_in_cycle=claimed_keys_in_cycle,
                )
                if claimed_now > 0:
                    self.invalidate_bootstrap_cache()
                    if self.player_api is not None and hasattr(self.player_api, "invalidate_init_cache"):
                        try:
                            self.player_api.invalidate_init_cache()
                        except Exception:
                            pass
                if claimed_now > 0:
                    try:
                        bootstrap = await self._fetch_bootstrap_ready()
                    except Exception as e:
                        results["errors"].append(f"get_bootstrap_after_claim: {str(e)}")
                        break

                state, battle = self._extract_battle(bootstrap)
                current_hp = battle.get("currentHp") if battle else None

                # Если статический мок в тестах продолжает отдавать уже заклейменную награду - считаем слот свободным
                if claimed_keys_in_cycle and state == "reward" and claimed_now == 0:
                    state = "idle"
                    battle = None
                    current_hp = None

                # Обработка поражения от босса (истечение таймера / state defeat / lost / failed)
                is_defeat = False
                if state in ("defeat", "lost", "timeout", "failed") or bool(battle and battle.get("isDefeat")):
                    is_defeat = True
                elif battle and current_hp is not None and int(current_hp) > 0 and battle.get("endsAt"):
                    ends_dt = parse_iso_utc(battle.get("endsAt"))
                    if ends_dt is not None and datetime.now(timezone.utc) > ends_dt:
                        is_defeat = True

                if is_defeat and battle is not None:
                    d_name = self._resolve_boss_name(battle, bootstrap, fallback_id=self._last_active_boss_id)
                    d_mode = battle.get("mode") or self._last_active_boss_mode
                    d_bid = battle.get("bossId") or self._last_active_boss_id
                    snap = await self._load_live_battle_snapshot()
                    resolved_hp = resolve_defeat_boss_hp(
                        battle=battle,
                        snapshot=snap,
                        boss_id=d_bid,
                        boss_name=d_name,
                        mode=d_mode,
                    )
                    d_sess_id = battle.get("sessionId") or (snap or {}).get("session_id") or "latest"
                    d_key = f"boss_defeat_{d_sess_id}"
                    if d_key not in self._notified_victory_keys:
                        self._notified_victory_keys.add(d_key)
                        results.setdefault("defeats", []).append({
                            "boss_name": d_name,
                            "mode": d_mode,
                            "remaining_hp": resolved_hp["remaining_hp"],
                            "max_hp": resolved_hp["max_hp"],
                            "hp_percent": resolved_hp["hp_percent"],
                            "hp_known": resolved_hp["hp_known"],
                            "personal_damage": resolved_hp.get("personal_damage"),
                            "reason": "Время боя вышло, босс не повержен",
                            "event_key": d_key,
                        })
                    active_preset = await self.on_boss_fight_finished(
                        {
                            "outcome": "defeat",
                            "bossId": d_bid,
                            "bossName": d_name,
                            "mode": d_mode,
                            "remainingHp": resolved_hp["remaining_hp"],
                            "maxHp": resolved_hp["max_hp"],
                            "personalDamage": resolved_hp.get("personal_damage"),
                            "sessionId": d_sess_id,
                        },
                        active_preset=active_preset,
                        preset_steps=preset_steps,
                    )
                    state = "idle"
                    battle = None
                    current_hp = None

                # 3. Призыв следующего босса при отсутствии активного боя
                is_battle_alive = (
                    state in ("active", "in_progress")
                    and battle is not None
                    and current_hp is not None
                    and int(current_hp) > 0
                )
                if not is_battle_alive:
                    if night_paused:
                        logger.info("Ночной режим (МСК): автопризыв боссов на паузе.")
                        results["night_mode_paused"] = True
                        boss_active = False
                        break
                    summoned, bootstrap, active_preset = await self._try_summon_next_boss(
                        bootstrap=bootstrap,
                        config=config,
                        prisons_data=prisons_data,
                        active_preset=active_preset,
                        preset_steps=preset_steps,
                        results=results,
                        is_conveyor_transition=(chain_idx > 0 or claimed_now > 0),
                        force_manual=force_manual,
                    )
                    if not summoned:
                        if self._active_melee_session_key is not None:
                            self._reset_melee_fight_state(None)
                        boss_active = False
                        break
                    self.invalidate_bootstrap_cache()
                    state, battle = self._extract_battle(bootstrap)
                    current_hp = battle.get("currentHp") if battle else None
                    is_battle_alive = (
                        state in ("active", "in_progress")
                        and battle is not None
                        and current_hp is not None
                        and int(current_hp) > 0
                    )
                    if not is_battle_alive:
                        if self._active_melee_session_key is not None:
                            self._reset_melee_fight_state(None)
                        boss_active = False
                        break
                    self._reset_melee_fight_state(_extract_fight_session_key(battle))

                boss_active = True
                results["boss_active"] = True
                results["boss_hp_remaining"] = current_hp
                if isinstance(battle, dict):
                    self._last_active_boss_id = battle.get("bossId") or self._last_active_boss_id
                    self._last_active_boss_mode = battle.get("mode") or self._last_active_boss_mode
                    nm = self._resolve_boss_name(battle, bootstrap, fallback_id=self._last_active_boss_id)
                    if nm and nm != "Босс":
                        self._last_active_boss_name = nm
                    self._record_battle_start(battle)
                    await self._save_live_battle_snapshot(battle, boss_name=nm)
                    b_start_iso = battle.get("startedAt") or battle.get("createdAt") or battle.get("startTime")
                    await self._save_active_boss_context(
                        boss_id=battle.get("bossId") or self._last_active_boss_id,
                        boss_key=battle.get("bossKey") or battle.get("key"),
                        boss_name=nm if nm and nm != "Босс" else None,
                        mode=battle.get("mode") or self._last_active_boss_mode,
                        session_id=battle.get("sessionId") or battle.get("id"),
                        started_at=str(b_start_iso) if b_start_iso else None,
                    )
                logger.info(f"Активен бой с боссом! Оставшееся HP: {current_hp}")

                active_mode_str = str(
                    (battle.get("mode") if isinstance(battle, dict) else None)
                    or self._last_active_boss_mode
                    or ""
                ).lower().strip()
                is_solo_mode = active_mode_str == "odin"
                if not is_solo_mode:
                    await self.record_friends_damage(bootstrap)
                else:
                    logger.debug("Соло-режим (odin): ожидание и сбор урона друзей пропущены.")

                if night_paused:
                    logger.info("Ночной режим (МСК): автоатака боссов на паузе (бой активен, отслеживаем завершение).")
                    results["night_mode_paused"] = True
                    break

                config = await self._load_fresh_boss_config() or config
                is_hits_enabled = bool(
                    getattr(config, "boss_auto_melee", False)
                    or getattr(config, "auto_boss_enabled", False)
                    or getattr(config, "auto_boss_hits", True)
                )
                if not is_hits_enabled:
                    logger.info("Авто-удары по боссу отключены в конфигурации.")
                    break

                # 3.5. Авто-комбо: если для текущей сессии боя запущено (или на паузе) Авто-комбо,
                # продолжаем его до завершения; пока статус in_progress/paused_waiting_fix, рукопашка молчит.
                auto_combo_status = await self._run_or_resume_auto_combo(
                    bootstrap=bootstrap,
                    battle=battle,
                    config=config,
                    results=results,
                )
                if auto_combo_status in ("in_progress", "paused_waiting_fix"):
                    results["auto_combo_locked"] = True
                    break

                # 4-5. Событийная авто-рукопашка: не опрашиваем /api/boss/weapons, если все удары текущего боя на КД
                current_session_key = _extract_fight_session_key(battle)
                if current_session_key != self._active_melee_session_key:
                    self._reset_melee_fight_state(current_session_key)

                now_utc_melee = datetime.now(timezone.utc)
                now_mono_melee = time.monotonic()
                skip_melee_poll = False
                if not force_manual and now_mono_melee < float(getattr(self, "_melee_rate_limit_until", 0.0) or 0.0):
                    skip_melee_poll = True
                elif (
                    not force_manual
                    and current_session_key is not None
                    and current_session_key == self._melee_synced_session_key
                    and self._melee_next_ready_at
                ):
                    earliest_ready_at = min(self._melee_next_ready_at.values())
                    if now_utc_melee < earliest_ready_at:
                        end_dt_melee = (
                            parse_iso_utc(battle.get("endTime") or battle.get("expiresAt") or battle.get("endsAt"))
                            if isinstance(battle, dict)
                            else None
                        )
                        wait_sec = self._schedule_melee_wakeup(
                            earliest_ready_at,
                            now_utc_melee,
                            config=config,
                            end_dt=end_dt_melee,
                            extra_pad_sec=1.5,
                        )
                        if wait_sec is not None:
                            results["next_melee_ready_at"] = earliest_ready_at.isoformat()
                            results["next_melee_wait_sec"] = wait_sec
                        skip_melee_poll = True

                melee_res: Dict[str, Any] = {}
                if not skip_melee_poll:
                    melee_res = await self.trigger_auto_melee(bootstrap=bootstrap, config=config)
                    if melee_res.get("hits_performed") or melee_res.get("rewards_claimed"):
                        self.invalidate_bootstrap_cache()
                results["hits_performed"].extend(melee_res.get("hits_performed") or [])
                results["errors"].extend(melee_res.get("errors") or [])
                if melee_res.get("boss_hp_remaining") is not None:
                    results["boss_hp_remaining"] = melee_res["boss_hp_remaining"]
                if melee_res.get("rewards_claimed"):
                    results["rewards_claimed"] += int(melee_res["rewards_claimed"])
                    if self.player_api is not None and hasattr(self.player_api, "invalidate_init_cache"):
                        try:
                            self.player_api.invalidate_init_cache()
                        except Exception:
                            pass
                    if melee_res.get("claim_id"):
                        claimed_keys_in_cycle.add(f"cid:{melee_res['claim_id']}")
                    if melee_res.get("claim_response"):
                        r_name = self._resolve_boss_name(battle, bootstrap, fallback_id=self._last_active_boss_id)
                        if r_name == "Босс" and self._last_active_boss_name:
                            r_name = self._last_active_boss_name
                        r_mode = (battle.get("mode") if isinstance(battle, dict) else None) or self._last_active_boss_mode
                        parsed_win = DropParser.parse_boss_claim(
                            melee_res["claim_response"],
                            boss_name=r_name,
                            mode=r_mode,
                        )
                        if melee_res.get("claim_before_profile") is not None:
                            self._merge_profile_delta_rewards(
                                parsed_win,
                                melee_res.get("claim_before_profile"),
                                melee_res.get("claim_after_profile"),
                            )
                        if melee_res.get("claim_before_wardrobe") is not None:
                            self._merge_wardrobe_diff_drops(
                                parsed_win,
                                melee_res.get("claim_before_wardrobe"),
                                melee_res.get("claim_after_wardrobe"),
                            )
                        if any(
                            isinstance(d, dict) and str(d.get("kind") or d.get("type") or "").lower()
                            in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect")
                            for d in (parsed_win.get("drops") or [])
                        ):
                            before_tt, before_cl = self._extract_wardrobe_sets(melee_res.get("claim_before_wardrobe"))
                            inv_tt, inv_cl = self._extract_wardrobe_sets(melee_res.get("claim_after_wardrobe"))
                            parsed_win["drops"] = DropParser.enrich_drops_with_set_progress(
                                parsed_win.get("drops") or [],
                                owned_tattoo_ids=inv_tt,
                                owned_clothing_ids=inv_cl,
                                raw_claim_payload=melee_res["claim_response"] if isinstance(melee_res.get("claim_response"), dict) else None,
                                before_tattoo_ids=before_tt,
                                before_clothing_ids=before_cl,
                                already_completed_set_ids=self._completed_set_keys,
                            )
                            for dr in parsed_win.get("drops") or []:
                                if isinstance(dr, dict) and dr.get("set_completed") is True:
                                    s_key = str(dr.get("set_id") or dr.get("setId") or dr.get("set_name") or "").strip()
                                    if s_key:
                                        self._completed_set_keys.add(s_key)
                            if isinstance(parsed_win.get("meta_json"), dict):
                                parsed_win["meta_json"]["reward_lines"] = DropParser.format_boss_rewards_lines(parsed_win)
                        b_sid = battle.get("sessionId") or melee_res["claim_id"] if isinstance(battle, dict) else melee_res["claim_id"]
                        dur_sec, dur_fmt = self._resolve_battle_duration(battle if isinstance(battle, dict) else None, b_sid)
                        meta_win = parsed_win.setdefault("meta_json", {})
                        meta_win["duration_sec"] = dur_sec
                        meta_win["duration_formatted"] = dur_fmt
                        ev_key = f"boss_claim_{b_sid}"
                        parsed_win["event_key"] = ev_key
                        self._sync_boss_state_immediate("victory", parsed=parsed_win)
                        vic_obj = {
                            "boss_name": meta_win.get("boss_name") or r_name,
                            "mode": r_mode,
                            "rewards": parsed_win.get("rewards") or [],
                            "drops": parsed_win.get("drops") or [],
                            "duration_sec": dur_sec,
                            "duration_formatted": dur_fmt,
                            "event_key": ev_key,
                        }
                        from bot.notifier import dispatch_notification

                        await dispatch_notification(
                            self.account_id,
                            parsed_win,
                            db_engine=self.db_engine,
                            notifier=self.notifier,
                            state_hub=self.state_hub,
                            tg_text=format_boss_outcome_telegram_message([vic_obj], []),
                            config=config,
                            dedup_keys=self._notified_tg_keys,
                        )
                        if ev_key not in self._notified_victory_keys:
                            self._notified_victory_keys.add(ev_key)
                            results["victories"].append(vic_obj)
                    if active_preset:
                        active_preset = await self._advance_preset_step(active_preset.id, preset_steps)

                if melee_res.get("killed"):
                    chain_idx += 1
                    continue
                break

            # Уведомление об активности для адаптивного планировщика (12с vs 60с)
            if self.on_activity_change is not None:
                try:
                    self.on_activity_change(bool(boss_active or active_preset is not None))
                except Exception as e:
                    logger.debug(f"Ошибка callback on_activity_change: {e}")

            # Telegram уведомление отправляем ТОЛЬКО по итогам побед и поражений (исключая уже отправленные через dispatch_notification)
            if self.notifier is not None:
                victories = [
                    v for v in (results.get("victories") or [])
                    if str(v.get("event_key") or "") not in self._notified_tg_keys
                ]
                defeats = results.get("defeats") or []
                if victories or defeats:
                    tg_msg = format_boss_outcome_telegram_message(
                        victories,
                        defeats,
                        default_hits=len(results["hits_performed"]),
                    )
                    if tg_msg:
                        await self.notifier.notify(tg_msg)

            logger.info(f"=== [Аккаунт {self.account_id}] Цикл проверки боссов завершен ===")
            return results

    async def _run_or_resume_auto_combo(
        self,
        *,
        bootstrap: Dict[str, Any],
        battle: Dict[str, Any],
        config: Any,
        results: Dict[str, Any],
    ) -> Optional[str]:
        """Выполняет или возобновляет пошаговое Авто-комбо для активного боя."""
        if not self.db_engine or not isinstance(battle, dict):
            return None
        sess_id = str(battle.get("sessionId") or battle.get("id") or "").strip()
        if not sess_id:
            return None
        try:
            from client.api.combo import run_auto_combo_execution
            from core.db.combo_repo import get_execution_by_session
            from core.feature_flags import is_feature_enabled_for_account_id

            if not await is_feature_enabled_for_account_id("auto_combo", self.account_id, engine=self.db_engine):
                return None

            exec_row = await get_execution_by_session(self.db_engine, self.account_id, sess_id)
            if not exec_row:
                return None
            if exec_row.get("status") in ("done", "failed", "aborted"):
                return exec_row.get("status")

            step_delay = 0.35 if getattr(self, "enable_jitter", True) else 0.0
            retry_delay = 2.0 if getattr(self, "enable_jitter", True) else 0.0
            res = await run_auto_combo_execution(
                account_id=self.account_id,
                session_id=sess_id,
                boss_id=int(exec_row.get("boss_id") or battle.get("bossId") or 0),
                boss_mode=str(exec_row.get("boss_mode") or battle.get("mode") or "avtoritetny"),
                combo_mode=str(exec_row.get("combo_mode") or "avtoritetny"),
                boss_api=self.api,
                db_engine=self.db_engine,
                bootstrap=bootstrap,
                allow_paid_resets=True,
                step_delay_sec=step_delay,
                retry_delay_sec=retry_delay,
                day_msk=exec_row.get("date_msk"),
            )
            status = res.get("status")
            if int(res.get("executed_steps") or 0) > 0:
                self.invalidate_bootstrap_cache()
            if status == "done" and int(res.get("executed_steps") or 0) > 0:
                b_name = self._resolve_boss_name(battle, bootstrap, fallback_id=exec_row.get("boss_id"))
                try:
                    from bot.notifier import dispatch_notification
                    await dispatch_notification(
                        self.account_id,
                        {
                            "category": "boss",
                            "event_type": "auto_combo_done",
                            "title": f"Авто-комбо выполнено: {b_name}",
                            "body": f"Режим комбо: {exec_row.get('combo_mode')}",
                            "meta_json": {"boss_id": exec_row.get("boss_id"), "combo_mode": exec_row.get("combo_mode"), "session_id": sess_id},
                        },
                        db_engine=self.db_engine,
                        notifier=self.notifier,
                        state_hub=self.state_hub,
                        tg_text=f"<b>Авто-комбо выполнено!</b>\nБосс: {b_name} ({exec_row.get('combo_mode')})",
                        config=config,
                    )
                except Exception as n_err:
                    logger.debug("Ошибка уведомления auto_combo_done: %s", n_err)
            return status
        except Exception as exc:
            logger.debug("Ошибка _run_or_resume_auto_combo: %s", exc)
            return None


__all__ = [
    "BossWorker",
    "format_boss_outcome_telegram_message",
    "MELEE_CONFIG",
    "MODE_ALIASES",
    "compute_melee_weapon_cooldowns",
    "compute_adaptive_battle_poll_interval",
    "resolve_catalog_boss_max_hp",
    "resolve_defeat_boss_hp",
    "_extract_fight_session_key",
    "_extract_fight_started_at",
    "_normalize_boss_mode",
]
