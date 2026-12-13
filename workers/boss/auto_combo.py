import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class BossAutoComboMixin:
    """Управление пошаговым выполнением Авто-комбо в рамках активного боя."""

    def _log_auto_combo_once(self, sess_id: str, reason: str, msg: str, *args: Any) -> None:
        """Логирует событие/причину пропуска Авто-комбо один раз на (session_id, reason) без спама."""
        cache = getattr(self, "_ac_logged_sessions", None)
        if cache is None:
            cache = {}
            self._ac_logged_sessions = cache
        if cache.get(sess_id) == reason:
            return
        cache[sess_id] = reason
        if len(cache) > 64:
            cache.clear()
            cache[sess_id] = reason
        logger.info(msg, *args)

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
        sess_id = str(
            battle.get("sessionId")
            or battle.get("fightId")
            or battle.get("battleId")
            or battle.get("id")
            or ""
        ).strip()
        if not sess_id:
            return None
        bid = int(battle.get("bossId") or battle.get("boss_id") or 0)
        b_mode = str(battle.get("mode") or self._last_active_boss_mode or "avtoritetny").lower().strip()
        try:
            from client.api.combo import run_auto_combo_execution
            from core.db.combo_repo import (
                compute_combo_hash,
                current_msk_date,
                get_auto_combo_settings,
                get_daily_combos,
                get_execution_by_session,
                get_today_combo_counts,
                upsert_execution,
            )
            from core.feature_flags import is_feature_enabled_for_account_id

            if not await is_feature_enabled_for_account_id("auto_combo", self.account_id, engine=self.db_engine):
                self._log_auto_combo_once(
                    sess_id,
                    "feature_flag_off",
                    "[Аккаунт %s] [AUTO_COMBO] Пропуск (session=%s, reason=feature_flag_off)",
                    self.account_id,
                    sess_id,
                )
                return None

            exec_row = await get_execution_by_session(self.db_engine, self.account_id, sess_id)
            if not exec_row and bid > 0:
                ac_cfg = await get_auto_combo_settings(self.db_engine, self.account_id)
                if not ac_cfg.get("enabled"):
                    self._log_auto_combo_once(
                        sess_id,
                        "disabled",
                        "[Аккаунт %s] [AUTO_COMBO] Пропуск (boss_id=%s, session=%s, reason=disabled)",
                        self.account_id,
                        bid,
                        sess_id,
                    )
                    return None

                tgt = next((t for t in (ac_cfg.get("targets") or []) if int(t.get("boss_id") or 0) == bid), None)
                if not tgt:
                    self._log_auto_combo_once(
                        sess_id,
                        "no_target",
                        "[Аккаунт %s] [AUTO_COMBO] Пропуск (boss_id=%s, session=%s, reason=no_target_for_boss)",
                        self.account_id,
                        bid,
                        sess_id,
                    )
                    return None

                today_msk = current_msk_date()
                counts_map = await get_today_combo_counts(self.db_engine, self.account_id, date_msk=today_msk)
                combos_list = await get_daily_combos(self.db_engine, day_msk=today_msk)
                combos_by_key = {(int(c["boss_id"]), str(c["combo_mode"]).lower()): c for c in combos_list}
                quotas = tgt.get("quotas") or {}

                boot_cmode = str(
                    battle.get("comboMode")
                    or ((bootstrap.get("combo") or {}).get("comboMode") if isinstance(bootstrap, dict) else "")
                    or ""
                ).lower().strip()
                mode_order = [boot_cmode] if boot_cmode in ("avtoritetny", "blotnoy", "pacansky") else []
                for m_cand in ("avtoritetny", "blotnoy", "pacansky"):
                    if m_cand not in mode_order:
                        mode_order.append(m_cand)

                chosen_cmode: Optional[str] = None
                chosen_combo: Optional[Dict[str, Any]] = None
                has_quota = False
                for cm in mode_order:
                    q_val = max(0, int(quotas.get(cm) or 0))
                    done_val = max(0, int(counts_map.get((bid, cm), 0)))
                    if q_val > done_val:
                        has_quota = True
                        c_row = combos_by_key.get((bid, cm))
                        if c_row and c_row.get("is_solved") and c_row.get("broken_at_step") is None:
                            chosen_cmode = cm
                            chosen_combo = c_row
                            break

                if not has_quota:
                    self._log_auto_combo_once(
                        sess_id,
                        "quota_reached",
                        "[Аккаунт %s] [AUTO_COMBO] Пропуск (boss_id=%s, session=%s, reason=quota_reached)",
                        self.account_id,
                        bid,
                        sess_id,
                    )
                    return None
                if not chosen_cmode or not chosen_combo:
                    self._log_auto_combo_once(
                        sess_id,
                        "no_solution_today",
                        "[Аккаунт %s] [AUTO_COMBO] Пропуск (boss_id=%s, session=%s, reason=no_solution_today)",
                        self.account_id,
                        bid,
                        sess_id,
                    )
                    return None

                seq = chosen_combo.get("sequence") or []
                c_hash = chosen_combo.get("combo_hash") or compute_combo_hash(seq)
                exec_row = await upsert_execution(
                    self.db_engine,
                    account_id=self.account_id,
                    session_id=sess_id,
                    date_msk=today_msk,
                    boss_id=bid,
                    boss_mode=b_mode,
                    combo_mode=chosen_cmode,
                    combo_hash=c_hash,
                    status="in_progress",
                    current_step=0,
                    applied_steps=[],
                )

            if not exec_row:
                return None
            if exec_row.get("status") in ("done", "failed", "aborted"):
                term_reason = (
                    "already_completed_for_session"
                    if exec_row.get("status") == "done"
                    else f"broken_for_session:{exec_row.get('error_reason') or exec_row.get('status')}"
                )
                self._log_auto_combo_once(
                    sess_id,
                    term_reason,
                    "[Аккаунт %s] [AUTO_COMBO] Завершено ранее (boss_id=%s, session=%s, status=%s)",
                    self.account_id,
                    bid,
                    sess_id,
                    exec_row.get("status"),
                )
                return exec_row.get("status")

            self._log_auto_combo_once(
                sess_id,
                f"start_{exec_row.get('current_step', 0)}",
                "[Аккаунт %s] [AUTO_COMBO] Старт/возобновление серии (boss_id=%s, battle_mode=%s, combo_mode=%s, step=%s, session=%s) - замок рукопашки ВКЛ",
                self.account_id,
                int(exec_row.get("boss_id") or bid),
                str(exec_row.get("boss_mode") or b_mode),
                str(exec_row.get("combo_mode") or "avtoritetny"),
                int(exec_row.get("current_step") or 0),
                sess_id,
            )

            step_delay = 0.35 if getattr(self, "enable_jitter", True) else 0.0
            retry_delay = 2.0 if getattr(self, "enable_jitter", True) else 0.0
            res = await run_auto_combo_execution(
                account_id=self.account_id,
                session_id=sess_id,
                boss_id=int(exec_row.get("boss_id") or bid),
                boss_mode=str(exec_row.get("boss_mode") or b_mode),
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
            if status not in ("in_progress", "paused_waiting_fix"):
                logger.info(
                    "[Аккаунт %s] [AUTO_COMBO] Серия завершена (boss_id=%s, status=%s, steps=%s, reason=%s, session=%s) - замок рукопашки ВЫКЛ",
                    self.account_id,
                    int(exec_row.get("boss_id") or bid),
                    status,
                    int(res.get("executed_steps") or 0),
                    res.get("error_reason") or "ok",
                    sess_id,
                )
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
                            "meta_json": {
                                "boss_id": exec_row.get("boss_id"),
                                "combo_mode": exec_row.get("combo_mode"),
                                "session_id": sess_id,
                            },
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
            logger.warning("[Аккаунт %s] [AUTO_COMBO] Ошибка выполнения: %s", self.account_id, exc)
            return None
