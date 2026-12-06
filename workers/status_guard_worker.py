import asyncio
import logging
import random
import re
import time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select, update

from client.api.player import MAX_STATUS_MESSAGE_LENGTH, _is_garbage_status_message
from core.config import (
    ADMIN_DEFAULT_THOUGHT,
    FULL_THOUGHT_PHRASES,
    SHORT_THOUGHT_SIGNATURES,
    STATUS_GUARD_EXEMPT_TG_IDS,
    THOUGHTS_MAX_LEN,
    THOUGHTS_SEPARATOR,
    settings,
)
from core.database import get_or_create_config, get_session, is_night_mode_active
from core.models import Account, ActionLog, BotConfig
from core.server_health import GameMaintenanceError, server_health_monitor

logger = logging.getLogger(__name__)

DEFAULT_BOT_SIGNATURE = "@obwak_bot"

_ALL_SIGNATURES_SORTED = sorted(
    set(SHORT_THOUGHT_SIGNATURES) | {DEFAULT_BOT_SIGNATURE},
    key=len,
    reverse=True,
)


def is_account_admin(acc: Optional[Any]) -> bool:
    """Определяет, относится ли аккаунт к администратору/владельцу (исключен из автозамены мыслей)."""
    if acc is None:
        return False
    role = str(getattr(acc, "role", "") or "").strip().lower()
    if role in ("superadmin", "admin"):
        return True
    admin_tg_id = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
    owner_tg_id = getattr(acc, "owner_tg_id", None)
    if owner_tg_id is not None:
        try:
            owner_int = int(owner_tg_id)
            if admin_tg_id > 0 and owner_int == admin_tg_id:
                return True
            if owner_int in STATUS_GUARD_EXEMPT_TG_IDS:
                return True
        except (TypeError, ValueError):
            pass
    return False


def get_user_thoughts_max_len(is_admin: bool, short_signature: str) -> int:
    """Возвращает максимальную длину пользовательского текста для данного аккаунта."""
    if is_admin:
        return THOUGHTS_MAX_LEN
    reserved = len(THOUGHTS_SEPARATOR) + len(short_signature or "")
    return max(0, THOUGHTS_MAX_LEN - reserved)


def strip_known_thought_suffix(text: str, short_signature: str = "") -> str:
    """Аккуратно удаляет известную подпись/разделитель/@obwak_bot из конца пользовательского текста."""
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return ""

    sigs = list(_ALL_SIGNATURES_SORTED)
    if short_signature and short_signature not in sigs:
        sigs.insert(0, short_signature)

    changed = True
    while changed and clean:
        changed = False
        low = clean.lower()
        for sig in sigs:
            sig_low = sig.lower()
            sep_sig = (THOUGHTS_SEPARATOR + sig).lower()
            if low.endswith(sep_sig):
                clean = clean[: len(clean) - len(sep_sig)].strip()
                changed = True
                break
            if low.endswith(sig_low):
                clean = clean[: len(clean) - len(sig_low)].rstrip(" |").strip()
                changed = True
                break
        if not changed and clean.endswith("|"):
            clean = clean[:-1].strip()
            changed = True

    clean = re.sub(r"\s*@obwak_bot\b", "", clean, flags=re.IGNORECASE).strip()
    clean = clean.rstrip(" |").strip()
    return clean


def merge_user_status_with_signature(
    user_text: str,
    signature: str = DEFAULT_BOT_SIGNATURE,
    max_len: int = MAX_STATUS_MESSAGE_LENGTH,
) -> str:
    """Сохраняет пользовательский текст в блоке Мысли и добавляет подпись бота без дублирования."""
    clean_user = " ".join(str(user_text or "").split()).strip()
    clean_sig = " ".join(str(signature or "").split()).strip()
    if not clean_sig:
        return clean_user[:max_len]
    if clean_sig.lower() in clean_user.lower():
        return clean_user[:max_len]
    if not clean_user:
        return clean_sig[:max_len]
    avail = max_len - len(clean_sig) - 1
    if avail <= 0:
        return clean_sig[:max_len]
    trimmed_user = clean_user[:avail].rstrip()
    return f"{trimmed_user} {clean_sig}" if trimmed_user else clean_sig[:max_len]


def build_target_thoughts(
    *,
    is_admin: bool,
    custom_text: str,
    short_signature: str,
    full_phrase: str,
    admin_default: str = ADMIN_DEFAULT_THOUGHT,
) -> str:
    """Собирает целевую строку блока Мысли по 3-уровневой системе в пределах 55 символов."""
    clean = " ".join(str(custom_text or "").strip().split())
    if is_admin:
        return (clean or admin_default)[:THOUGHTS_MAX_LEN]
    clean_user = strip_known_thought_suffix(clean, short_signature)
    if not clean_user:
        return str(full_phrase or FULL_THOUGHT_PHRASES[0])[:THOUGHTS_MAX_LEN]
    max_user = get_user_thoughts_max_len(False, short_signature)
    clipped = clean_user[:max_user].rstrip()
    if not clipped:
        return str(full_phrase or FULL_THOUGHT_PHRASES[0])[:THOUGHTS_MAX_LEN]
    return f"{clipped}{THOUGHTS_SEPARATOR}{short_signature}"[:THOUGHTS_MAX_LEN]


def ensure_thoughts_pool_values(
    short_signature: Optional[str],
    full_phrase: Optional[str],
) -> Tuple[str, str, bool]:
    """Гарантирует выбор устойчивой случайной пары заготовок для аккаунта."""
    changed = False
    sig = str(short_signature or "").strip()
    if sig not in SHORT_THOUGHT_SIGNATURES:
        sig = random.choice(SHORT_THOUGHT_SIGNATURES)
        changed = True
    full = str(full_phrase or "").strip()
    if full not in FULL_THOUGHT_PHRASES:
        full = random.choice(FULL_THOUGHT_PHRASES)
        changed = True
    return sig, full, changed


def build_thoughts_payload(cfg: Any, *, is_admin: bool, guard_enabled: bool = True) -> Dict[str, Any]:
    """Формирует компактный JSON-объект thoughts для /api/v1/state, /api/v1/config и PATCH /api/v1/thoughts."""
    sig, full_phrase, _ = ensure_thoughts_pool_values(
        getattr(cfg, "thoughts_short_signature", None),
        getattr(cfg, "thoughts_full_phrase", None),
    )
    raw_custom = str(getattr(cfg, "thoughts_custom_text", "") or "").strip()

    if not guard_enabled:
        clean_plain = " ".join(raw_custom.split())[:THOUGHTS_MAX_LEN]
        return {
            "guard_enabled": False,
            "mode": "disabled",
            "custom_text": clean_plain,
            "signature": "",
            "separator": "",
            "full_phrase": "",
            "max_total_len": THOUGHTS_MAX_LEN,
            "max_user_len": THOUGHTS_MAX_LEN,
            "effective_preview": clean_plain,
        }

    if is_admin:
        clean_custom = raw_custom[:THOUGHTS_MAX_LEN]
        effective = build_target_thoughts(
            is_admin=True,
            custom_text=clean_custom,
            short_signature="",
            full_phrase="",
            admin_default=ADMIN_DEFAULT_THOUGHT,
        )
        return {
            "guard_enabled": True,
            "mode": "admin",
            "custom_text": clean_custom,
            "signature": "",
            "separator": "",
            "full_phrase": "",
            "max_total_len": THOUGHTS_MAX_LEN,
            "max_user_len": THOUGHTS_MAX_LEN,
            "effective_preview": effective,
        }

    max_user = get_user_thoughts_max_len(False, sig)
    clean_custom = strip_known_thought_suffix(raw_custom, sig)[:max_user].rstrip()
    effective = build_target_thoughts(
        is_admin=False,
        custom_text=clean_custom,
        short_signature=sig,
        full_phrase=full_phrase,
    )
    return {
        "guard_enabled": True,
        "mode": "custom" if clean_custom else "full",
        "custom_text": clean_custom,
        "signature": sig,
        "separator": THOUGHTS_SEPARATOR,
        "full_phrase": full_phrase,
        "max_total_len": THOUGHTS_MAX_LEN,
        "max_user_len": max_user,
        "effective_preview": effective,
    }


class StatusGuardWorker:
    """
    Независимый безопасный воркер авто-контроля блока «Мысли» (statusMessage) персонажа.
    Поддерживает 3-уровневую систему (админ / пользовательская подпись / полная фраза),
    автопереход при редактировании напрямую в игре, идемпотентность, cooldown и backoff при 429.
    """

    DEFAULT_FAILURE_COOLDOWN_SEC = 120.0
    WRITE_COOLDOWN_SEC = 60.0
    FRESH_PROFILE_TTL_SEC = 45.0

    def __init__(
        self,
        account_id: int,
        player_api: Any,
        db_engine: Any = None,
        state_hub: Optional[Any] = None,
        failure_cooldown_sec: float = DEFAULT_FAILURE_COOLDOWN_SEC,
        write_cooldown_sec: float = WRITE_COOLDOWN_SEC,
    ) -> None:
        self.account_id = account_id
        self.player_api = player_api
        self.db_engine = db_engine
        self.state_hub = state_hub
        self.failure_cooldown_sec = max(60.0, float(failure_cooldown_sec))
        self.write_cooldown_sec = max(0.0, float(write_cooldown_sec))
        self._cooldown_until: float = 0.0
        self._last_write_mono: float = 0.0
        self._consecutive_errors: int = 0
        self._lock = asyncio.Lock()

    def _notify_state_hub(self, reason: str) -> None:
        hub = self.state_hub
        if hub is None:
            return
        try:
            if hasattr(hub, "notify_mutation"):
                hub.notify_mutation(self.account_id, reason, extra_domains=["player", "state"])
            elif hasattr(hub, "emit_change"):
                hub.emit_change(self.account_id, ["player", "state"], reason=reason)
        except Exception as exc:
            logger.debug("StatusGuardWorker state_hub notify failed: %s", exc)

    def _get_fresh_cached_status(self) -> Optional[str]:
        """Если свежий профиль (< 45с) уже получен другими воркерами, переиспользует его без HTTP-запроса."""
        hub = self.state_hub
        if hub is None or not hasattr(hub, "get_slice"):
            return None
        try:
            sl = hub.get_slice(self.account_id, "profile", max_age_seconds=self.FRESH_PROFILE_TTL_SEC)
            if sl is not None and isinstance(sl.data, dict) and "statusMessage" in sl.data:
                return str(sl.data.get("statusMessage") or "")
        except Exception:
            pass
        return None

    async def sync_from_game(self) -> str:
        """Считывает текущую мысль персонажа из игры и сохраняет в БД."""
        async with self._lock:
            if server_health_monitor.is_maintenance:
                raise GameMaintenanceError("Game server is in maintenance")
            actual = await self.player_api.get_status_message(force=True)
            observed = str(actual or "")[:128]
            now_chk = datetime.utcnow()
            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(
                        thoughts_last_seen_text=observed,
                        status_guard_last_observed=observed,
                        thoughts_last_checked_at=now_chk,
                    )
                )
                await session.commit()
            return str(actual or "")

    async def run_cycle(self, force: bool = False) -> Dict[str, Any]:
        """Выполняет цикл проверки и при необходимости синхронизации мыслей персонажа."""
        async with self._lock:
            return await self._run_cycle_locked(force=force)

    async def _run_cycle_locked(self, force: bool = False) -> Dict[str, Any]:
        if server_health_monitor.is_maintenance:
            return {"status": "skipped", "reason": "maintenance"}

        now_mono = time.monotonic()
        if not force and now_mono < self._cooldown_until:
            return {"status": "skipped", "reason": "cooldown"}

        cfg = await get_or_create_config(self.account_id, self.db_engine)
        if not force and getattr(cfg, "is_paused", False):
            return {"status": "skipped", "reason": "paused"}

        if not force and is_night_mode_active(cfg):
            return {"status": "skipped", "reason": "night_mode"}

        # Единый глобальный рубильник: при выключенном тумблере воркер НЕ имеет права писать в игру
        from core.status_guard_settings import get_global_status_guard_enabled
        global_enabled = (
            await get_global_status_guard_enabled(engine=self.db_engine)
            if self.db_engine is not None
            else bool(getattr(cfg, "status_guard_enabled", False))
        )
        cfg_enabled = bool(getattr(cfg, "status_guard_enabled", False))
        is_disabled = (not global_enabled) if self.db_engine is not None else (not global_enabled or not cfg_enabled)
        if is_disabled:
            # При наличии свежего среза в StateHub можно пассивно зафиксировать мысль без HTTP-запроса
            cached = self._get_fresh_cached_status()
            if cached is not None and self.db_engine is not None:
                now_chk = datetime.utcnow()
                async with get_session(self.db_engine) as session:
                    await session.execute(
                        update(BotConfig)
                        .where(BotConfig.account_id == self.account_id)
                        .values(
                            thoughts_last_seen_text=str(cached)[:128],
                            thoughts_last_checked_at=now_chk,
                        )
                    )
                    await session.commit()
            return {"status": "skipped", "reason": "disabled"}

        # Полное исключение аккаунта администратора из автоматической замены мыслей (0 записей в игру)
        acc_row = None
        if self.db_engine is not None:
            async with get_session(self.db_engine) as session:
                acc_row = (
                    await session.execute(select(Account).where(Account.id == self.account_id))
                ).scalar_one_or_none()
        if is_account_admin(acc_row):
            observed_text: Optional[str] = self._get_fresh_cached_status()
            if observed_text is None and self.player_api is not None:
                try:
                    raw_actual = await self.player_api.get_status_message(force=True)
                    if raw_actual is not None:
                        observed_text = str(raw_actual)
                except Exception as exc:
                    logger.debug("StatusGuardWorker admin read-only status fetch failed: %s", exc)
            if observed_text is not None and self.db_engine is not None:
                now_chk = datetime.utcnow()
                obs_clean = str(observed_text)[:128]
                async with get_session(self.db_engine) as session:
                    await session.execute(
                        update(BotConfig)
                        .where(BotConfig.account_id == self.account_id)
                        .values(
                            thoughts_last_seen_text=obs_clean,
                            status_guard_last_observed=obs_clean,
                            thoughts_last_checked_at=now_chk,
                        )
                    )
                    await session.commit()
            return {"status": "skipped", "reason": "admin_exempt", "observed": observed_text}

        # Явный админский override текста на этом аккаунте (status_guard_text)
        explicit_sg_text = str(getattr(cfg, "status_guard_text", "") or "").strip()
        if explicit_sg_text:
            if len(explicit_sg_text) > MAX_STATUS_MESSAGE_LENGTH:
                return {"status": "skipped", "reason": "too_long"}
            return await self._enforce_target_status(
                target=explicit_sg_text,
                last_observed=str(getattr(cfg, "status_guard_last_observed", "") or ""),
                force=force,
                allow_in_game_adopt=False,
            )

        # Штатный режим для пользователей (требует БД и принятия условий соглашения при force=False)
        if self.db_engine is None:
            return {"status": "skipped", "reason": "disabled"}

        if not force and (acc_row is None or getattr(acc_row, "terms_accepted_at", None) is None):
            return {"status": "skipped", "reason": "disabled"}

        is_admin = is_account_admin(acc_row)
        sig, full_phrase, pool_changed = ensure_thoughts_pool_values(
            getattr(cfg, "thoughts_short_signature", None),
            getattr(cfg, "thoughts_full_phrase", None),
        )
        if pool_changed:
            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(
                        thoughts_short_signature=sig,
                        thoughts_full_phrase=full_phrase,
                    )
                )
                await session.commit()

        custom_text = str(getattr(cfg, "thoughts_custom_text", "") or "").strip()
        target = build_target_thoughts(
            is_admin=is_admin,
            custom_text=custom_text,
            short_signature=sig,
            full_phrase=full_phrase,
            admin_default=ADMIN_DEFAULT_THOUGHT,
        )
        return await self._enforce_target_status(
            target=target,
            last_observed=str(getattr(cfg, "status_guard_last_observed", "") or ""),
            force=force,
            allow_in_game_adopt=True,
            is_admin=is_admin,
            short_signature=sig,
            full_phrase=full_phrase,
            prev_custom_text=custom_text,
        )

    async def _enforce_target_status(
        self,
        *,
        target: str,
        last_observed: str,
        force: bool,
        allow_in_game_adopt: bool,
        is_admin: bool = False,
        short_signature: str = "",
        full_phrase: str = "",
        prev_custom_text: str = "",
    ) -> Dict[str, Any]:
        try:
            if is_admin:
                return {"status": "skipped", "reason": "admin_exempt", "target": target}

            cached = None if force else self._get_fresh_cached_status()
            actual_raw = cached if cached is not None else await self.player_api.get_status_message(force=True)
            actual = str(actual_raw or "")
            observed_trimmed = " ".join(actual.split()).strip()

            # Автопереключение Уровень 3 <-> Уровень 2 при редактировании напрямую в игре
            if allow_in_game_adopt and not is_admin and observed_trimmed != target:
                last_trimmed = " ".join(last_observed.split()).strip()
                if observed_trimmed != last_trimmed:
                    if observed_trimmed == "" and prev_custom_text:
                        # Пользователь стер мысли в игре -> возврат на Уровень 3 (полная фраза)
                        async with get_session(self.db_engine) as session:
                            await session.execute(
                                update(BotConfig)
                                .where(BotConfig.account_id == self.account_id)
                                .values(thoughts_custom_text="")
                            )
                            await session.commit()
                        target = build_target_thoughts(
                            is_admin=False,
                            custom_text="",
                            short_signature=short_signature,
                            full_phrase=full_phrase,
                        )
                    elif observed_trimmed and observed_trimmed not in FULL_THOUGHT_PHRASES and not _is_garbage_status_message(observed_trimmed):
                        # Пользователь ввел свой текст в игре -> извлекаем чистый текст и переводим в Уровень 2
                        extracted = strip_known_thought_suffix(observed_trimmed, short_signature)
                        max_user = get_user_thoughts_max_len(False, short_signature)
                        extracted_clipped = extracted[:max_user].rstrip()
                        if extracted_clipped:
                            async with get_session(self.db_engine) as session:
                                await session.execute(
                                    update(BotConfig)
                                    .where(BotConfig.account_id == self.account_id)
                                    .values(thoughts_custom_text=extracted_clipped)
                                )
                                await session.commit()
                            target = build_target_thoughts(
                                is_admin=False,
                                custom_text=extracted_clipped,
                                short_signature=short_signature,
                                full_phrase=full_phrase,
                            )

            # Строгая идемпотентность: при совпадении статуса set_status не вызывается
            if observed_trimmed == target:
                if self.db_engine is not None:
                    now_chk = datetime.utcnow()
                    async with get_session(self.db_engine) as session:
                        await session.execute(
                            update(BotConfig)
                            .where(BotConfig.account_id == self.account_id)
                            .values(
                                status_guard_last_observed=actual[:128],
                                thoughts_last_seen_text=actual[:128],
                                thoughts_last_checked_at=now_chk,
                            )
                        )
                        await session.commit()
                self._consecutive_errors = 0
                return {
                    "status": "ok",
                    "enforced": False,
                    "observed": actual,
                    "target": target,
                }

            # Cooldown между двумя записями set_status
            now_mono = time.monotonic()
            if not force and self._last_write_mono > 0 and (now_mono - self._last_write_mono) < self.write_cooldown_sec:
                return {
                    "status": "skipped",
                    "reason": "write_cooldown",
                    "target": target,
                    "observed": actual,
                }

            if _is_garbage_status_message(target):
                logger.warning(
                    "[STATUS_GUARD_BLOCKED] account_id=%s reason=garbage_target target=%r",
                    self.account_id,
                    target,
                )
                return {
                    "status": "skipped",
                    "reason": "garbage_target",
                    "target": target,
                    "observed": actual,
                }

            res = await self.player_api.update_status_message(
                target,
                source="status_guard_worker",
                account_id=self.account_id,
            )
            if isinstance(res, dict) and res.get("success") is False:
                raise RuntimeError(res.get("message") or "Failed to update statusMessage")

            enforced_text = str(
                (res or {}).get("statusMessage")
                if isinstance(res, dict) and res.get("statusMessage") is not None
                else target
            )
            enforced_at = datetime.utcnow()

            if self.db_engine is not None:
                async with get_session(self.db_engine) as session:
                    await session.execute(
                        update(BotConfig)
                        .where(BotConfig.account_id == self.account_id)
                        .values(
                            status_guard_last_observed=enforced_text[:128],
                            status_guard_last_enforced_at=enforced_at,
                            thoughts_last_seen_text=enforced_text[:128],
                            thoughts_last_checked_at=enforced_at,
                            thoughts_last_applied_at=enforced_at,
                        )
                    )
                    session.add(
                        ActionLog(
                            account_id=self.account_id,
                            action_type="status_guard_enforce",
                            endpoint="/api/player/set-status",
                            status_code=200,
                            success=True,
                            details={
                                "previous": actual,
                                "target": target,
                                "applied": enforced_text,
                            },
                        )
                    )
                    await session.commit()

            self._last_write_mono = time.monotonic()
            self._cooldown_until = 0.0
            self._consecutive_errors = 0
            self._notify_state_hub("player_updated")
            return {
                "status": "ok",
                "enforced": True,
                "previous": actual,
                "observed": enforced_text,
                "target": target,
                "enforced_at": enforced_at.isoformat(),
            }
        except GameMaintenanceError:
            self._cooldown_until = time.monotonic() + self.failure_cooldown_sec
            return {"status": "skipped", "reason": "maintenance"}
        except Exception as exc:
            self._consecutive_errors += 1
            backoff_sec = min(900.0, self.failure_cooldown_sec * (2 ** min(self._consecutive_errors - 1, 3)))
            if "429" in str(exc):
                backoff_sec = max(backoff_sec, 180.0)
            self._cooldown_until = time.monotonic() + backoff_sec
            logger.debug("StatusGuardWorker cycle error (backoff %.0fs): %s", backoff_sec, exc)
            return {"status": "error", "error": str(exc), "backoff_sec": backoff_sec}
