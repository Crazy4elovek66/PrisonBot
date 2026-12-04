import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import update

from client.api.player import MAX_STATUS_MESSAGE_LENGTH
from core.database import get_or_create_config, get_session, is_night_mode_active
from core.models import ActionLog, BotConfig
from core.server_health import GameMaintenanceError, server_health_monitor

logger = logging.getLogger(__name__)

DEFAULT_BOT_SIGNATURE = "@obwak_bot"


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


class StatusGuardWorker:
    """
    Административный воркер авто-контроля «мысли» (statusMessage) персонажа.
    Периодически сверяет текущий статус в игре с целевым и восстанавливает его при изменении.
    """

    DEFAULT_FAILURE_COOLDOWN_SEC = 120.0

    def __init__(
        self,
        account_id: int,
        player_api: Any,
        db_engine: Any = None,
        state_hub: Optional[Any] = None,
        failure_cooldown_sec: float = DEFAULT_FAILURE_COOLDOWN_SEC,
    ) -> None:
        self.account_id = account_id
        self.player_api = player_api
        self.db_engine = db_engine
        self.state_hub = state_hub
        self.failure_cooldown_sec = max(120.0, float(failure_cooldown_sec))
        self._cooldown_until: float = 0.0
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

    async def sync_from_game(self) -> str:
        """Считывает текущую мысль персонажа из игры и сохраняет в БД."""
        async with self._lock:
            if server_health_monitor.is_maintenance:
                raise GameMaintenanceError("Game server is in maintenance")
            actual = await self.player_api.get_status_message(force=True)
            observed = str(actual or "")[:128]
            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(status_guard_last_observed=observed)
                )
            return str(actual or "")

    async def run_cycle(self, force: bool = False) -> Dict[str, Any]:
        """Выполняет цикл проверки и при необходимости восстановления мысли персонажа."""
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

        if not force and not getattr(cfg, "status_guard_enabled", False):
            # Проверяем режим сохранения пользовательских мыслей с подписью бота после принятия соглашения
            if self.db_engine is None:
                return {"status": "skipped", "reason": "disabled"}
            from core.models import Account
            from sqlalchemy import select
            async with get_session(self.db_engine) as session:
                terms_dt = (
                    await session.execute(select(Account.terms_accepted_at).where(Account.id == self.account_id))
                ).scalar_one_or_none()
            if terms_dt is None:
                return {"status": "skipped", "reason": "disabled"}
            try:
                actual = str(await self.player_api.get_status_message(force=True) or "")
                desired = merge_user_status_with_signature(actual, DEFAULT_BOT_SIGNATURE, MAX_STATUS_MESSAGE_LENGTH)
                if actual.strip() == desired:
                    return {"status": "ok", "enforced": False, "observed": actual, "target": desired}
                res = await self.player_api.update_status_message(desired)
                enforced_text = str((res or {}).get("statusMessage") if isinstance(res, dict) and res.get("statusMessage") is not None else desired)
                self._notify_state_hub("player_updated")
                return {"status": "ok", "enforced": True, "previous": actual, "observed": enforced_text, "target": desired}
            except GameMaintenanceError:
                self._cooldown_until = time.monotonic() + self.failure_cooldown_sec
                return {"status": "skipped", "reason": "maintenance"}
            except Exception as exc:
                self._cooldown_until = time.monotonic() + self.failure_cooldown_sec
                logger.warning("StatusGuardWorker terms signature sync error: %s", exc)
                return {"status": "error", "error": str(exc)}

        target = (getattr(cfg, "status_guard_text", "") or "").strip()
        if not target:
            return {"status": "skipped", "reason": "empty_target"}

        if len(target) > MAX_STATUS_MESSAGE_LENGTH:
            return {"status": "skipped", "reason": "too_long"}

        try:
            actual = str(await self.player_api.get_status_message(force=True) or "")
            observed_trimmed = actual.strip()

            if observed_trimmed == target:
                async with get_session(self.db_engine) as session:
                    await session.execute(
                        update(BotConfig)
                        .where(BotConfig.account_id == self.account_id)
                        .values(status_guard_last_observed=actual[:128])
                    )
                return {
                    "status": "ok",
                    "enforced": False,
                    "observed": actual,
                    "target": target,
                }

            res = await self.player_api.update_status_message(target)
            if isinstance(res, dict) and res.get("success") is False:
                raise RuntimeError(res.get("message") or "Failed to update statusMessage")

            enforced_text = str((res or {}).get("statusMessage") if isinstance(res, dict) and res.get("statusMessage") is not None else target)
            enforced_at = datetime.utcnow()

            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(
                        status_guard_last_observed=enforced_text[:128],
                        status_guard_last_enforced_at=enforced_at,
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

            self._cooldown_until = 0.0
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
            return {"status": "skipped", "reason": "maintenance"}
        except Exception as exc:
            self._cooldown_until = time.monotonic() + self.failure_cooldown_sec
            logger.warning("StatusGuardWorker failed (cooldown %.0fs): %s", self.failure_cooldown_sec, exc)
            return {"status": "error", "error": str(exc)}
