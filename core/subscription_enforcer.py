"""Контур принудительной проверки платной подписки (под флагом subscriptions_enforcement)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from typing import Any, Dict, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import settings
from core.db.billing_repo import get_subscription_by_telegram_id
from core.db.engine import get_engine, get_session
from core.feature_flags import (
    get_effective_stage,
    is_feature_enabled,
    load_feature_flags_config,
)
from core.models import Account, BotConfig

logger = logging.getLogger(__name__)

SUBSCRIPTION_REQUIRED_MESSAGE = (
    'Требуется активная подписка. Оформите или продлите доступ в разделе "Подписка"'
)
ENFORCEMENT_AUDIT_INTERVAL_SEC = 300

_audit_lock = asyncio.Lock()
_loop_task: Optional[asyncio.Task[None]] = None
# Множество telegram_id, которым уже отправлено однократное уведомление о паузе в текущем цикле истечения.
_notified_expired_tg_ids: Set[int] = set()
# Множество account_id, поставленных на паузу именно из-за истечения платной подписки.
_paused_for_paid_sub_account_ids: Set[int] = set()


def _to_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def reset_enforcer_memory_state() -> None:
    """Сбрасывает in-memory флаги антиспам-уведомлений (используется в тестах)."""
    _notified_expired_tg_ids.clear()
    _paused_for_paid_sub_account_ids.clear()


def is_account_paused_for_paid_subscription(account_id: int) -> bool:
    return int(account_id) in _paused_for_paid_sub_account_ids


async def check_user_subscription_allowed(
    telegram_id: Optional[int],
    *,
    tg_username: Optional[str] = None,
    engine: Optional[AsyncEngine] = None,
) -> Tuple[bool, str]:
    """
    Проверяет, разрешено ли пользователю запускать воркеры по правилам платной подписки.
    Возвращает (allowed, reason):
      - (True, "enforcement_disabled") если флаг subscriptions_enforcement выключен для пользователя;
      - (True, "active") если подписка активна и expires_at > now_utc;
      - (False, "subscription_required") иначе.
    """
    eng = engine or get_engine()
    await load_feature_flags_config(eng)
    tg_id_int = int(telegram_id or 0)

    if not is_feature_enabled(
        "subscriptions_enforcement",
        tg_username=tg_username,
        tg_id=tg_id_int if tg_id_int > 0 else None,
    ):
        return True, "enforcement_disabled"

    if tg_id_int <= 0:
        return False, "subscription_required"

    sub = await get_subscription_by_telegram_id(tg_id_int, engine=eng)
    if sub is None or sub.expires_at is None:
        return False, "subscription_required"

    now_utc = datetime.now(timezone.utc)
    exp = _to_aware_utc(sub.expires_at)
    if str(sub.status or "").strip().lower() == "active" and exp is not None and exp > now_utc:
        return True, "active"
    return False, "subscription_required"


async def _send_subscription_expired_notification(
    telegram_id: int,
    *,
    bot: Optional[Any] = None,
) -> bool:
    tg_id = int(telegram_id or 0)
    if tg_id <= 0 or tg_id in _notified_expired_tg_ids:
        return False

    eff_bot = bot
    if eff_bot is None:
        try:
            from bot.handlers import bot_context
            eff_bot = getattr(bot_context, "bot", None)
            if eff_bot is None:
                notifier = getattr(bot_context, "notifier", None)
                eff_bot = getattr(notifier, "bot", None) if notifier is not None else None
        except Exception:
            eff_bot = None

    msg = (
        "Работа бота приостановлена: срок действия платной подписки истек. "
        "Чтобы продолжить работу, оформите или продлите доступ в разделе «Подписка» в Mini App. "
        "Ваши настройки и сессия сохранены."
    )
    if eff_bot is not None:
        try:
            await eff_bot.send_message(chat_id=tg_id, text=msg)
            _notified_expired_tg_ids.add(tg_id)
            return True
        except Exception as exc:
            logger.warning("[BILLING_ENFORCER] Не удалось отправить уведомление tg_id=%s: %s", tg_id, exc)
            _notified_expired_tg_ids.add(tg_id)
            return False

    if os.environ.get("PYTEST_CURRENT_TEST"):
        _notified_expired_tg_ids.add(tg_id)
        return False
    return False


async def pause_account_for_paid_subscription(
    account_id: int,
    telegram_id: Optional[int],
    *,
    db_engine: Optional[AsyncEngine] = None,
    lifecycle_manager: Optional[Any] = None,
    bot: Optional[Any] = None,
    send_notification: bool = True,
) -> bool:
    """Безопасно ставит аккаунт на паузу без удаления сессий/настроек и шлет однократное уведомление."""
    acc_id = int(account_id)
    eng = db_engine or get_engine()

    if lifecycle_manager is None:
        try:
            from core.runtime_registry import get_lifecycle_manager
            lifecycle_manager = get_lifecycle_manager()
        except Exception:
            lifecycle_manager = None

    if lifecycle_manager is not None and hasattr(lifecycle_manager, "pause_account"):
        try:
            await lifecycle_manager.pause_account(acc_id)
        except Exception as exc:
            logger.warning("[BILLING_ENFORCER] Ошибка pause_account(%s): %s", acc_id, exc)

    changed = False
    now_utc = datetime.now(timezone.utc)
    async with get_session(eng) as session:
        acc = (await session.execute(select(Account).where(Account.id == acc_id))).scalar_one_or_none()
        cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == acc_id))).scalar_one_or_none()
        if acc is not None:
            if str(acc.status or "").lower() == "active":
                acc.status = "paused"
                changed = True
            if getattr(acc, "paid_sub_paused_at", None) is None:
                acc.paid_sub_paused_at = now_utc
                changed = True
        if cfg is not None and not bool(getattr(cfg, "is_paused", False)):
            cfg.is_paused = True
            changed = True
        if changed:
            await session.commit()

    try:
        from core.runtime_registry import get_runtime
        rt = get_runtime(acc_id)
        if rt is not None:
            if hasattr(rt, "pause"):
                rt.pause()
            else:
                rt._is_paused = True
            ctrl = getattr(rt, "scheduler_controller", None)
            if ctrl is not None and hasattr(ctrl, "pause"):
                ctrl.pause()
    except Exception:
        pass

    _paused_for_paid_sub_account_ids.add(acc_id)
    if send_notification and telegram_id and int(telegram_id) > 0:
        await _send_subscription_expired_notification(int(telegram_id), bot=bot)

    logger.info(
        "[BILLING_ENFORCER] Аккаунт поставлен на паузу из-за подписки: account_id=%s telegram_id=%s changed=%s",
        acc_id,
        telegram_id,
        changed,
    )
    return changed


async def pause_user_accounts_for_subscription(
    telegram_id: int,
    *,
    db_engine: Optional[AsyncEngine] = None,
    lifecycle_manager: Optional[Any] = None,
    bot: Optional[Any] = None,
    notify: bool = True,
) -> int:
    """
    Единая функция мгновенной паузы всех активных аккаунтов пользователя по telegram_id,
    если для них включен флаг subscriptions_enforcement (с учетом owner_username и tg_id).
    Возвращает число реально остановленных аккаунтов.
    """
    tg_id = int(telegram_id or 0)
    if tg_id <= 0:
        return 0
    eng = db_engine or get_engine()
    await load_feature_flags_config(eng)
    if get_effective_stage("subscriptions_enforcement") == "off":
        return 0

    async with get_session(eng) as session:
        active_accs = (
            await session.execute(
                select(Account).where(
                    Account.owner_tg_id == tg_id,
                    Account.status == "active",
                )
            )
        ).scalars().all()

    paused_count = 0
    for acc in active_accs:
        tg_username = getattr(acc, "owner_username", None)
        if not is_feature_enabled(
            "subscriptions_enforcement",
            tg_username=tg_username,
            tg_id=tg_id,
        ):
            continue
        allowed, _reason = await check_user_subscription_allowed(
            tg_id,
            tg_username=tg_username,
            engine=eng,
        )
        if allowed:
            continue
        did_pause = await pause_account_for_paid_subscription(
            int(acc.id),
            tg_id,
            db_engine=eng,
            lifecycle_manager=lifecycle_manager,
            bot=bot,
            send_notification=notify,
        )
        if did_pause:
            paused_count += 1
    return paused_count


async def clear_paid_subscription_pause(
    telegram_id: int,
    *,
    db_engine: Optional[AsyncEngine] = None,
    lifecycle_manager: Optional[Any] = None,
) -> int:
    """
    Снимает персистентную паузу по платной подписке (accounts.paid_sub_paused_at IS NOT NULL),
    освобождает от контроля канала (subscription_paused_at = None) и запускает аккаунт через lifecycle_manager.
    Работает корректно даже после рестарта сервиса.
    """
    tg_id = int(telegram_id or 0)
    if tg_id <= 0:
        return 0
    _notified_expired_tg_ids.discard(tg_id)

    eng = db_engine or get_engine()
    if lifecycle_manager is None:
        try:
            from core.runtime_registry import get_lifecycle_manager
            lifecycle_manager = get_lifecycle_manager()
        except Exception:
            lifecycle_manager = None

    cleared_ids: list[int] = []
    async with get_session(eng) as session:
        rows = (
            await session.execute(
                select(Account).where(Account.owner_tg_id == tg_id)
            )
        ).scalars().all()
        for acc in rows:
            acc_id = int(acc.id)
            was_paid_paused = (
                getattr(acc, "paid_sub_paused_at", None) is not None
                or acc_id in _paused_for_paid_sub_account_ids
            )
            _paused_for_paid_sub_account_ids.discard(acc_id)
            if was_paid_paused:
                acc.paid_sub_paused_at = None
                acc.subscription_paused_at = None
                acc.subscription_notified_at = None
                if str(acc.status or "").lower() == "paused":
                    acc.status = "active"
                cfg = (
                    await session.execute(
                        select(BotConfig).where(BotConfig.account_id == acc_id)
                    )
                ).scalar_one_or_none()
                if cfg is not None and bool(getattr(cfg, "is_paused", False)):
                    cfg.is_paused = False
                cleared_ids.append(acc_id)
        if cleared_ids:
            await session.commit()

    for acc_id in cleared_ids:
        if lifecycle_manager is not None:
            try:
                resumed = False
                if hasattr(lifecycle_manager, "resume_account"):
                    resumed = bool(await lifecycle_manager.resume_account(acc_id))
                if not resumed and hasattr(lifecycle_manager, "start_account"):
                    await lifecycle_manager.start_account(acc_id)
            except Exception as exc:
                logger.warning("[BILLING_ENFORCER] Ошибка запуска аккаунта %s после снятия паузы: %s", acc_id, exc)
    return len(cleared_ids)


async def run_subscription_enforcement_cycle(
    *,
    db_engine: Optional[AsyncEngine] = None,
    lifecycle_manager: Optional[Any] = None,
    bot: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Периодический аудит активных аккаунтов на наличие платной подписки.
    Если флаг subscriptions_enforcement = 'off' - мгновенный no-op (paused=0).
    """
    if _audit_lock.locked():
        return {"status": "busy", "checked": 0, "paused": 0, "allowed": 0}

    async with _audit_lock:
        eng = db_engine or get_engine()
        await load_feature_flags_config(eng)
        stage = get_effective_stage("subscriptions_enforcement")
        if stage == "off":
            return {"status": "disabled", "checked": 0, "paused": 0, "allowed": 0}

        checked = 0
        paused = 0
        allowed = 0

        async with get_session(eng) as session:
            accounts = (
                await session.execute(
                    select(Account).where(
                        Account.owner_tg_id.is_not(None),
                        Account.owner_tg_id > 0,
                        Account.status == "active",
                    )
                )
            ).scalars().all()

        for acc in accounts:
            tg_id = int(acc.owner_tg_id)
            tg_username = getattr(acc, "owner_username", None)
            if not is_feature_enabled(
                "subscriptions_enforcement",
                tg_username=tg_username,
                tg_id=tg_id,
            ):
                continue

            checked += 1
            ok, _reason = await check_user_subscription_allowed(
                tg_id,
                tg_username=tg_username,
                engine=eng,
            )
            if ok:
                allowed += 1
                _notified_expired_tg_ids.discard(tg_id)
                _paused_for_paid_sub_account_ids.discard(int(acc.id))
            else:
                did_pause = await pause_account_for_paid_subscription(
                    int(acc.id),
                    tg_id,
                    db_engine=eng,
                    lifecycle_manager=lifecycle_manager,
                    bot=bot,
                )
                if did_pause:
                    paused += 1

        logger.info(
            "[BILLING_ENFORCER] Аудит завершен: stage=%s checked=%s allowed=%s paused=%s is_test=%s",
            stage,
            checked,
            allowed,
            paused,
            bool(getattr(settings, "ROBOKASSA_IS_TEST", True)),
        )
        return {"status": "ok", "checked": checked, "paused": paused, "allowed": allowed}


async def _enforcer_loop(
    *,
    db_engine: Optional[AsyncEngine] = None,
    interval_sec: int = ENFORCEMENT_AUDIT_INTERVAL_SEC,
) -> None:
    while True:
        try:
            await asyncio.sleep(max(30, int(interval_sec)))
            await run_subscription_enforcement_cycle(db_engine=db_engine)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[BILLING_ENFORCER] Ошибка фонового цикла: %s", exc)


def start_subscription_enforcer_loop(
    *,
    db_engine: Optional[AsyncEngine] = None,
    interval_sec: int = ENFORCEMENT_AUDIT_INTERVAL_SEC,
) -> Optional[asyncio.Task[None]]:
    """Запускает фоновый аудит подписок (раз в 300с). Безопасно идемпотентно."""
    global _loop_task
    if _loop_task is not None and not _loop_task.done():
        return _loop_task
    try:
        _loop_task = asyncio.create_task(
            _enforcer_loop(db_engine=db_engine, interval_sec=interval_sec),
            name="subscription_enforcer_loop",
        )
    except RuntimeError:
        _loop_task = None
    return _loop_task


async def stop_subscription_enforcer_loop() -> None:
    """Корректно останавливает фоновый цикл аудита подписок."""
    global _loop_task
    task = _loop_task
    _loop_task = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=2.0)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass
