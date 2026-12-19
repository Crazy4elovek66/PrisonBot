import html
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_COMBO_REWARD_LABELS: Dict[str, Tuple[str, str]] = {
    "cigarettes": ("Папиросы", "cigarettes"),
    "sugar": ("Сахар", "sugar"),
    "rubles": ("Рубли", "rubles"),
    "paper": ("Бумага", "paper"),
    "soap": ("Мыло", "soap"),
    "authority": ("Авторитет", "authority"),
    "poison": ("Яд", "poison"),
    "gunshot": ("Самопал", "gunshot"),
    "knife": ("Финка", "knife"),
}


def _format_combo_duration(seconds_val: float) -> Tuple[int, str]:
    total_s = max(1, int(round(float(seconds_val or 0.0))))
    h = total_s // 3600
    m = (total_s % 3600) // 60
    s = total_s % 60
    return total_s, f"{h:02d}:{m:02d}:{s:02d}"


def _extract_balance_snapshot(bootstrap: Optional[Dict[str, Any]], weapons_state: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    snap: Dict[str, int] = {}
    if isinstance(bootstrap, dict):
        cur = bootstrap.get("currencies")
        if isinstance(cur, dict):
            for k in ("cigarettes", "sugar", "rubles", "paper", "soap", "authority"):
                if cur.get(k) is not None:
                    try:
                        snap[k] = int(cur[k])
                    except (TypeError, ValueError):
                        pass
        ps = bootstrap.get("playerStats")
        if isinstance(ps, dict) and ps.get("authority") is not None and "authority" not in snap:
            try:
                snap["authority"] = int(ps["authority"])
            except (TypeError, ValueError):
                pass
    if isinstance(weapons_state, dict):
        inv = weapons_state.get("inventory") if isinstance(weapons_state.get("inventory"), dict) else weapons_state
        if isinstance(inv, dict):
            for w_k, src_keys in (
                ("poison", ("poison", "poisonCount")),
                ("gunshot", ("gunshot", "gunshotCount")),
                ("knife", ("knife", "knifeCount")),
            ):
                for sk in src_keys:
                    if inv.get(sk) is not None:
                        try:
                            snap[w_k] = int(inv[sk])
                            break
                        except (TypeError, ValueError):
                            pass
    return snap


def _collect_combo_rewards_and_drops(
    final_resp: Optional[Dict[str, Any]],
    after_bootstrap: Optional[Dict[str, Any]],
    before_snap: Dict[str, int],
    after_snap: Dict[str, int],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Собирает и нормализует награды/дропы за завершение комбо из ответа игры и дельты баланса."""
    from core.drop_parser import DropParser

    rewards_out: List[Dict[str, Any]] = []
    drops_out: List[Dict[str, Any]] = []
    seen_currencies: set[str] = set()

    candidate_payloads: List[Dict[str, Any]] = []
    for src in (final_resp, after_bootstrap):
        if not isinstance(src, dict):
            continue
        for sub_key in ("comboReward", "combo_reward", "reward", "combo"):
            sub = src.get(sub_key)
            if isinstance(sub, dict):
                candidate_payloads.append(sub)
        if any(k in src for k in ("rewards", "drops", "items", "rewardItems", "currencies")):
            candidate_payloads.append(src)

    for payload in candidate_payloads:
        try:
            parsed = DropParser.parse_boss_drop(payload)
            for rw in parsed.get("rewards") or []:
                if not isinstance(rw, dict):
                    continue
                amt = int(rw.get("amount") or 0)
                cur_k = str(rw.get("currency") or "").strip().lower()
                if amt > 0 and cur_k and cur_k not in seen_currencies:
                    seen_currencies.add(cur_k)
                    rewards_out.append(rw)
            for dr in parsed.get("drops") or []:
                if isinstance(dr, dict):
                    drops_out.append(dr)
        except Exception:
            pass

        # Прямой разбор словаря rewards вида {"cigarettes": 100, "poison": 1}
        raw_rw = payload.get("rewards")
        if isinstance(raw_rw, dict):
            for k, v in raw_rw.items():
                k_low = str(k).strip().lower()
                if k_low in _COMBO_REWARD_LABELS and k_low not in seen_currencies:
                    try:
                        amt = int(v or 0)
                    except (TypeError, ValueError):
                        amt = 0
                    if amt > 0:
                        lbl, cur_code = _COMBO_REWARD_LABELS[k_low]
                        seen_currencies.add(k_low)
                        rewards_out.append({"type": "currency", "currency": cur_code, "label": lbl, "amount": amt})

    # Дополняем положительными дельтами баланса до/после серии, если игра начислила скрыто
    for k_low, (lbl, cur_code) in _COMBO_REWARD_LABELS.items():
        if k_low in seen_currencies:
            continue
        if k_low in before_snap and k_low in after_snap:
            diff = int(after_snap[k_low]) - int(before_snap[k_low])
            if diff > 0:
                seen_currencies.add(k_low)
                rewards_out.append({"type": "currency", "currency": cur_code, "label": lbl, "amount": diff})

    return rewards_out, drops_out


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
            from client.api.combo import extract_active_battle_info, run_auto_combo_execution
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

            ac_cfg = await get_auto_combo_settings(self.db_engine, self.account_id)
            exec_row = await get_execution_by_session(self.db_engine, self.account_id, sess_id)
            if not exec_row and bid > 0:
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

                boot_info = extract_active_battle_info(bootstrap) if isinstance(bootstrap, dict) else {}
                boot_cmode = str(
                    boot_info.get("combo_mode")
                    or battle.get("comboMode")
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
            exec_st = exec_row.get("status")
            is_recoverable_fail = (
                exec_st == "failed"
                and str(exec_row.get("error_reason") or "") == "balance_unknown_fail_closed"
            )
            if exec_st in ("done", "aborted") or (exec_st == "failed" and not is_recoverable_fail):
                term_reason = (
                    "already_completed_for_session"
                    if exec_st == "done"
                    else f"broken_for_session:{exec_row.get('error_reason') or exec_st}"
                )
                self._log_auto_combo_once(
                    sess_id,
                    term_reason,
                    "[Аккаунт %s] [AUTO_COMBO] Завершено ранее (boss_id=%s, session=%s, status=%s)",
                    self.account_id,
                    bid,
                    sess_id,
                    exec_st,
                )
                return exec_st

            # Backoff и лимит повторных попыток допробития при отсутствии прогресса
            retry_state = getattr(self, "_ac_retry_state", None)
            if retry_state is None:
                retry_state = {}
                self._ac_retry_state = retry_state
            r_entry = retry_state.get(sess_id)
            now_mono = time.monotonic()
            if isinstance(r_entry, dict):
                if int(r_entry.get("stalled_retries") or 0) >= 3:
                    self._log_auto_combo_once(
                        sess_id,
                        "retry_limit_exhausted",
                        "[Аккаунт %s] [AUTO_COMBO] Лимит повторных попыток допробития исчерпан (boss_id=%s, session=%s, step=%s)",
                        self.account_id,
                        bid,
                        sess_id,
                        int(exec_row.get("current_step") or 0),
                    )
                    return "in_progress"
                if now_mono < float(r_entry.get("next_retry_mono") or 0.0):
                    return "in_progress"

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

            before_weapons: Optional[Dict[str, Any]] = None
            try:
                if hasattr(self.api, "get_weapons"):
                    before_weapons = await self.api.get_weapons()
            except Exception:
                before_weapons = None
            before_snap = _extract_balance_snapshot(bootstrap, before_weapons)
            started_mono = time.monotonic()

            from core.database import get_or_create_config
            cfg_row = await get_or_create_config(self.account_id, self.db_engine)
            reserve_rub = max(0, int(getattr(cfg_row, "boss_auto_buy_min_rubles", 0) or 0))
            max_rub_cfg = ac_cfg.get("max_rubles_per_combo")
            allow_paid = False if (max_rub_cfg is not None and int(max_rub_cfg) == 0) else True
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
                weapons_state=before_weapons,
                player_api=getattr(self, "player_api", None),
                allow_paid_resets=allow_paid,
                max_rubles_per_combo=int(max_rub_cfg) if max_rub_cfg is not None else None,
                reserve_rubles=reserve_rub,
                spent_rubles=0,
                step_delay_sec=step_delay,
                retry_delay_sec=retry_delay,
                day_msk=exec_row.get("date_msk"),
            )
            status = res.get("status")
            exec_steps_now = int(res.get("executed_steps") or 0)
            if exec_steps_now > 0:
                self.invalidate_bootstrap_cache()
                retry_state.pop(sess_id, None)
            elif status == "in_progress":
                prev_stalled = int((retry_state.get(sess_id) or {}).get("stalled_retries") or 0)
                backoff_sec = 30.0 if getattr(self, "enable_jitter", True) else 0.0
                retry_state[sess_id] = {
                    "stalled_retries": prev_stalled + 1,
                    "next_retry_mono": time.monotonic() + backoff_sec,
                }
            else:
                retry_state.pop(sess_id, None)
            if isinstance(before_weapons, dict):
                results["_auto_combo_weapons_state"] = before_weapons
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
                cmode_raw = str(exec_row.get("combo_mode") or "avtoritetny")
                from client.api.combo import format_combo_mode_ru
                from core.drop_parser import DropParser

                combo_mode_ru = format_combo_mode_ru(cmode_raw)
                dur_sec, dur_fmt = _format_combo_duration(time.monotonic() - started_mono)

                after_boot: Optional[Dict[str, Any]] = None
                after_weapons: Optional[Dict[str, Any]] = None
                try:
                    if hasattr(self.api, "get_bootstrap"):
                        after_boot = await self.api.get_bootstrap(force=True)
                except Exception:
                    after_boot = None
                try:
                    if hasattr(self.api, "get_weapons"):
                        after_weapons = await self.api.get_weapons()
                except Exception:
                    after_weapons = None
                if isinstance(after_weapons, dict):
                    results["_auto_combo_weapons_state"] = after_weapons
                after_snap = _extract_balance_snapshot(after_boot, after_weapons)
                parsed_rewards, parsed_drops = _collect_combo_rewards_and_drops(
                    res.get("final_response"),
                    after_boot,
                    before_snap,
                    after_snap,
                )

                exec_obj = res.get("execution") if isinstance(res.get("execution"), dict) else {}
                steps_total = int(res.get("steps_total") or len(exec_obj.get("applied_steps") or []) or int(res.get("executed_steps") or 0))
                steps_done = int(res.get("steps_done") or len(exec_obj.get("applied_steps") or []) or steps_total)

                tg_lines = [
                    f"👊 <b>Авто-комбо выполнено: {html.escape(b_name, quote=False)} ({html.escape(combo_mode_ru, quote=False)})</b>"
                ]
                reward_inline = DropParser.format_boss_rewards_inline({"rewards": parsed_rewards, "drops": []}, include_drops=False)
                if reward_inline:
                    tg_lines.append(f"🔥 Награды: {html.escape(reward_inline, quote=False)}")
                gear_inline = DropParser.format_boss_rewards_inline({"rewards": [], "drops": parsed_drops}, include_drops=True)
                if gear_inline:
                    tg_lines.append(f"🎒 Заныканный шмот: {html.escape(gear_inline, quote=False)}")
                tg_lines.append(f"⏱ Серия продлилась: {dur_fmt}")
                tg_text = "\n".join(tg_lines)

                try:
                    from bot.notifier import dispatch_notification

                    await dispatch_notification(
                        self.account_id,
                        {
                            "category": "bosses",
                            "event_type": "auto_combo_done",
                            "event_key": f"auto_combo_done_{sess_id}",
                            "title": f"Авто-комбо выполнено: {b_name} ({combo_mode_ru})",
                            "subtitle": f"Комбинация пробита ({steps_done}/{steps_total} ударов)",
                            "rewards": parsed_rewards,
                            "drops": parsed_drops,
                            "meta_json": {
                                "type": "auto_combo_done",
                                "event_type": "auto_combo_done",
                                "boss_id": exec_row.get("boss_id"),
                                "boss_name": b_name,
                                "combo_mode": cmode_raw,
                                "combo_mode_ru": combo_mode_ru,
                                "session_id": sess_id,
                                "steps_done": steps_done,
                                "steps_total": steps_total,
                                "duration_sec": dur_sec,
                                "duration_formatted": dur_fmt,
                                "rewards": parsed_rewards,
                            },
                        },
                        db_engine=self.db_engine,
                        notifier=self.notifier,
                        state_hub=self.state_hub,
                        tg_text=tg_text,
                        config=config,
                        tg_flag="boss_auto_combo",
                    )
                    if self.state_hub is not None and hasattr(self.state_hub, "emit_change"):
                        self.state_hub.emit_change(
                            self.account_id,
                            ["combo", "boss"],
                            patch={
                                "combo_updated": {
                                    "boss_id": exec_row.get("boss_id"),
                                    "combo_mode": cmode_raw,
                                    "session_id": sess_id,
                                }
                            },
                            reason="combo_done",
                        )
                except Exception as n_err:
                    logger.debug("Ошибка уведомления auto_combo_done: %s", n_err)
            return status
        except Exception as exc:
            logger.warning("[Аккаунт %s] [AUTO_COMBO] Ошибка выполнения: %s", self.account_id, exc)
            return None
