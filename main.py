import sys
import signal
import asyncio
import logging
import argparse
from pathlib import Path
from typing import Any, Optional
from sqlalchemy import select
import uvicorn

from core.admin_logs import install_admin_log_handler
from core.config import settings
from core.database import init_db, get_session, get_engine, ensure_primary_admin_account
from core.models import Account, SessionData
from core.scheduler import create_scheduler
from core.lifecycle_manager import AccountLifecycleManager
from core.runtime_registry import runtime_registry, set_lifecycle_manager
from core.state_hub import state_hub
from core.server_health import server_health_monitor, classify_server_failure, format_outage_duration
from core.drop_parser import DropParser
from telegram.session_manager import interactive_login
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from client.api.player import PlayerAPI
from client.api.boss import BossAPI
from client.api.prison import PrisonAPI
from client.api.social import SocialAPI
from client.api.poker import PokerAPI
from client.api.fartovy import FartovyAPI
from client.api.wheel import WheelAPI
from client.api.zaruby import ZarubyAPI
from workers.routine_worker import RoutineWorker
from workers.boss_worker import BossWorker
from workers.prison_worker import PrisonWorker
from workers.social_worker import SocialWorker
from workers.friend_outreach_worker import FriendOutreachWorker
from workers.poker_worker import PokerWorker
from workers.fartovy_worker import FartovyWorker
from workers.zaruby_worker import ZarubyWorker
from workers.status_guard_worker import StatusGuardWorker
from bot.notifier import TelegramNotifier
from bot.handlers import router as bot_router, public_bot_router, bot_context, setup_bot_ui
from web.app import app as web_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
for _noisy_logger in ("httpx", "httpcore", "apscheduler.executors.default", "apscheduler.scheduler"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)
logger = logging.getLogger("PrisonBot")


async def ensure_default_account() -> Account:
    """Гарантирует существование базового аккаунта в локальной БД."""
    async with get_session() as session:
        phone = settings.TG_PHONE or "+70000000000"
        stmt = select(Account).where(Account.phone == phone)
        res = await session.execute(stmt)
        acc = res.scalar_one_or_none()
        if not acc:
            acc = Account(phone=phone, is_active=True)
            session.add(acc)
            await session.flush()
            sess = SessionData(account_id=acc.id)
            session.add(sess)
            logger.info(f"Создан новый аккаунт с ID={acc.id} для телефона {phone}.")
        return acc


async def run_bot(once_mode: bool = False) -> None:
    """Основной жизненный цикл фонового сервиса."""
    install_admin_log_handler()
    from core.crypto import validate_secrets_config
    validate_secrets_config()

    logger.info("Инициализация базы данных...")
    Path("storage").mkdir(parents=True, exist_ok=True)
    await init_db()
    try:
        from core.proxy_pool import proxy_pool_manager
        await proxy_pool_manager.load_from_db(get_engine())
    except Exception as pp_err:
        logger.warning(f"ProxyPool init skipped: {pp_err}")

    account = await ensure_default_account()
    await ensure_primary_admin_account()
    auth_provider = AuthProvider(account_id=account.id)
    http_client = GameHttpClient(auth_provider=auth_provider, health_monitor=server_health_monitor)
    player_api = PlayerAPI(http_client=http_client)
    boss_api = BossAPI(http_client=http_client)
    prison_api = PrisonAPI(http_client=http_client)
    social_api = SocialAPI(http_client=http_client)
    poker_api = PokerAPI(http_client=http_client)
    fartovy_api = FartovyAPI(http_client=http_client)
    wheel_api = WheelAPI(http_client=http_client)
    zaruby_api = ZarubyAPI(http_client=http_client)

    # Инициализация Telegram-бота и нотификатора
    bot = None
    dp = None
    if settings.TG_BOT_TOKEN and settings.TG_BOT_TOKEN.strip():
        try:
            from aiogram import Bot, Dispatcher
            bot = Bot(token=settings.TG_BOT_TOKEN)
            dp = Dispatcher()
            dp.include_router(bot_router)
            dp.include_router(public_bot_router)
            logger.info("Telegram-бот управления успешно настроен.")
        except Exception as e:
            logger.warning(f"Не удалось инициализировать aiogram Bot: {e}")
            bot = None
            dp = None
    else:
        logger.info("TG_BOT_TOKEN не задан. Бот управления отключен (режим no-op).")

    notifier = TelegramNotifier(bot=bot, admin_id=settings.ADMIN_TG_ID)

    db_engine = get_engine()
    routine_worker = RoutineWorker(
        account_id=account.id,
        player_api=player_api,
        notifier=notifier,
        db_engine=db_engine,
        social_api=social_api,
        state_hub=state_hub,
    )
    boss_worker = BossWorker(
        account_id=account.id,
        boss_api=boss_api,
        notifier=notifier,
        db_engine=db_engine,
        prison_api=prison_api,
        player_api=player_api,
        state_hub=state_hub,
    )
    prison_worker = PrisonWorker(
        account_id=account.id,
        prison_api=prison_api,
        player_api=player_api,
        notifier=notifier,
        db_engine=db_engine,
        state_hub=state_hub,
    )
    social_worker = SocialWorker(
        account_id=account.id,
        social_api=social_api,
        notifier=notifier,
        db_engine=db_engine,
        state_hub=state_hub,
    )
    from client.api.raids import RaidsAPI
    friend_outreach_worker = FriendOutreachWorker(
        account_id=account.id,
        social_api=social_api,
        player_api=player_api,
        raids_api=RaidsAPI(),
        db_engine=get_engine(),
        state_hub=state_hub,
    )
    routine_worker.prison_worker = prison_worker
    poker_worker = PokerWorker(
        account_id=account.id,
        poker_api=poker_api,
        player_api=player_api,
        db_engine=get_engine(),
        notifier=notifier,
        state_hub=state_hub,
    )
    fartovy_worker = FartovyWorker(
        account_id=account.id,
        fartovy_api=fartovy_api,
        player_api=player_api,
        db_engine=get_engine(),
        notifier=notifier,
        state_hub=state_hub,
    )
    zaruby_worker = ZarubyWorker(
        account_id=account.id,
        zaruby_api=zaruby_api,
        player_api=player_api,
        fartovy_worker=fartovy_worker,
        db_engine=get_engine(),
        notifier=notifier,
        state_hub=state_hub,
    )
    status_guard_worker = StatusGuardWorker(
        account_id=account.id,
        player_api=player_api,
        db_engine=get_engine(),
        state_hub=state_hub,
    )

    if once_mode:
        logger.info("Запуск в режиме одиночного прогона (--once)...")
        await routine_worker.run_cycle()
        await boss_worker.run_cycle()
        await prison_worker.run_cycle()
        await social_worker.run_cycle()
        await friend_outreach_worker.run_cycle()
        await status_guard_worker.run_cycle()
        await http_client.aclose()
        await auth_provider.aclose()
        if bot:
            await bot.session.close()
        logger.info("Одиночный прогон завершен.")
        return

    from core.scheduler import create_configured_scheduler
    from core.module_registry import module_registry

    scheduler = create_configured_scheduler()
    lifecycle_manager = AccountLifecycleManager(
        scheduler=scheduler,
        db_engine=db_engine,
        tg_bot=bot,
        state_hub=state_hub,
        registry=runtime_registry,
    )
    set_lifecycle_manager(lifecycle_manager)
    await lifecycle_manager.start_all_active_accounts()

    primary_rt = runtime_registry.get(account.id, fallback_default=False)
    if primary_rt is None:
        primary_rt = await lifecycle_manager.start_account(account.id, stagger_index=0)

    setattr(scheduler, "controller", primary_rt.scheduler_controller)
    auth_provider = primary_rt.auth_provider
    http_client = primary_rt.http_client
    player_api = primary_rt.player_api
    boss_api = primary_rt.boss_api
    prison_api = primary_rt.prison_api
    social_api = primary_rt.social_api
    routine_worker = primary_rt.routine_worker
    boss_worker = primary_rt.boss_worker
    prison_worker = primary_rt.prison_worker
    social_worker = primary_rt.social_worker
    friend_outreach_worker = primary_rt.friend_outreach_worker
    poker_api = primary_rt.poker_api
    fartovy_api = primary_rt.fartovy_api
    wheel_api = primary_rt.wheel_api
    zaruby_api = primary_rt.zaruby_api
    poker_worker = primary_rt.poker_worker
    fartovy_worker = primary_rt.fartovy_worker
    zaruby_worker = primary_rt.zaruby_worker
    status_guard_worker = primary_rt.status_guard_worker

    # Обновление глобального контекста для Telegram-бота и WebApp
    bot_context.account_id = account.id
    bot_context.db_engine = db_engine
    bot_context.auth_provider = auth_provider
    bot_context.http_client = http_client
    bot_context.notifier = primary_rt.notifier
    bot_context.scheduler = scheduler
    bot_context.scheduler_controller = primary_rt.scheduler_controller
    bot_context.state_hub = state_hub
    bot_context.player_api = player_api
    bot_context.boss_api = boss_api
    bot_context.prison_api = prison_api
    bot_context.social_api = social_api
    bot_context.routine_worker = routine_worker
    bot_context.boss_worker = boss_worker
    bot_context.prison_worker = prison_worker
    bot_context.social_worker = social_worker
    bot_context.friend_outreach_worker = friend_outreach_worker
    bot_context.poker_api = poker_api
    bot_context.fartovy_api = fartovy_api
    bot_context.wheel_api = wheel_api
    bot_context.zaruby_api = zaruby_api
    bot_context.poker_worker = poker_worker
    bot_context.fartovy_worker = fartovy_worker
    bot_context.zaruby_worker = zaruby_worker
    bot_context.status_guard_worker = status_guard_worker
    bot_context.module_registry = module_registry
    bot_context.server_health = server_health_monitor
    runtime_registry.register(account.id, bot_context, make_default=True)

    async def _probe_game_server():
        active_client = http_client
        for cand_rt in [runtime_registry.get(account.id, fallback_default=False)] + runtime_registry.all_runtimes():
            cand_hc = getattr(cand_rt, "http_client", None) if cand_rt is not None else None
            if cand_hc is not None and not getattr(cand_hc, "is_closed", False):
                active_client = cand_hc
                break
        try:
            resp = await active_client.post(
                "/api/player/init",
                bypass_maintenance_gate=True,
                bypass_health_reporting=True,
                max_retries=0,
                timeout=5.5,
            )
            if resp.status_code == 401:
                return False, 401, "HTTP 401"
            ctype = resp.headers.get("content-type", "")
            txt = resp.text[:1000] if resp.status_code != 200 or "html" in ctype.lower() else ""
            is_out, _, rsn = classify_server_failure(status_code=resp.status_code, content_type=ctype, body_text=txt)
            if is_out:
                return False, resp.status_code, rsn
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if isinstance(data, dict) and (data.get("userId") or data.get("id") or data.get("player")):
                        return True, 200, "ok"
                except Exception:
                    return False, 200, "Некорректный JSON от сервера"
            return False, resp.status_code, f"HTTP {resp.status_code}"
        except Exception as exc:
            _, _, rsn = classify_server_failure(exc=exc)
            return False, None, rsn or str(exc)

    async def _on_maintenance_start(snap):
        from bot.notifier import dispatch_notification
        reason = snap.get("reason") or "Сервер не отвечает"
        tg_msg = (
            f"🔧 <b>В игре технические работы</b>\n"
            f"Игровой сервер не отвечает (причина: {reason}).\n"
            f"Все воркеры поставлены на паузу без сброса таймеров. Дежурный мониторинг проверяет доступность каждые 10 сек."
        )
        await dispatch_notification(
            account.id,
            {
                "category": "other",
                "event_type": "maintenance_start",
                "title": "🔧 В игре технические работы",
                "body": f"Игровой сервер не отвечает ({reason}). Воркеры поставлены на паузу.",
                "meta_json": snap,
            },
            db_engine=bot_context.db_engine,
            notifier=notifier,
            state_hub=state_hub,
            tg_text=tg_msg,
            force_tg=True,
        )
        state_hub.emit_change(account.id, ["state"], patch={"maintenance": snap}, reason="maintenance_start")

    async def _on_maintenance_end(snap):
        from bot.notifier import dispatch_notification
        dur_str = format_outage_duration(snap.get("last_outage_duration_sec"))
        tg_msg = (
            f"✅ <b>Игровой сервер снова онлайн!</b>\n"
            f"Технические работы длились: <b>{dur_str}</b>.\n"
            f"Все задачи и воркеры автоматически возобновлены."
        )
        await dispatch_notification(
            account.id,
            {
                "category": "other",
                "event_type": "maintenance_end",
                "title": "✅ Игровой сервер снова онлайн",
                "body": f"Технические работы длились {dur_str}. Воркеры автоматически возобновлены.",
                "meta_json": snap,
            },
            db_engine=bot_context.db_engine,
            notifier=notifier,
            state_hub=state_hub,
            tg_text=tg_msg,
            force_tg=True,
        )
        state_hub.emit_change(account.id, ["state"], patch={"maintenance": snap}, reason="maintenance_end")
        if bot_context.scheduler_controller is not None:
            asyncio.create_task(bot_context.scheduler_controller.refresh_tier1())

    server_health_monitor.probe_fn = _probe_game_server
    server_health_monitor.refresh_token_fn = lambda: auth_provider.refresh_or_relogin(force=True)
    server_health_monitor.on_maintenance_start = _on_maintenance_start
    server_health_monitor.on_maintenance_end = _on_maintenance_end

    # Запуск WebApp Dashboard (FastAPI / uvicorn) немедленно, не блокируя порт стартовыми циклами воркеров
    web_config = uvicorn.Config(
        app=web_app,
        host=settings.WEB_HOST,
        port=settings.WEB_PORT,
        log_level="warning",
        loop="asyncio",
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=int(getattr(settings, "GRACEFUL_SHUTDOWN_TIMEOUT_SEC", 25) or 25),
    )
    web_server = uvicorn.Server(web_config)
    web_server_task = asyncio.create_task(web_server.serve())
    logger.info(f"Web Dashboard запущен на http://{settings.WEB_HOST}:{settings.WEB_PORT}")

    scheduler.start()
    logger.info(
        f"Воркеры успешно запущены (Рутина: {settings.ROUTINE_INTERVAL_MINUTES} мин, "
        f"Боссы: {settings.BOSS_INTERVAL_MINUTES} мин, Тюрьмы: {settings.PRISON_INTERVAL_MINUTES} мин, "
        f"Социалка: {settings.SOCIAL_INTERVAL_MINUTES} мин)."
    )

    async def _run_startup_workers() -> None:
        await asyncio.sleep(0.5)
        logger.info("Выполнение стартовых циклов рутины, боссов, тюрем и социалки в фоне...")
        for name, coro in (
            ("routine_worker", routine_worker.run_cycle()),
            ("boss_worker", boss_worker.run_cycle()),
            ("prison_worker", prison_worker.run_cycle()),
            ("social_worker", social_worker.run_cycle()),
        ):
            if server_health_monitor.is_maintenance:
                logger.info("Стартовый прогон воркеров остановлен: активен режим техработ.")
                break
            try:
                await coro
            except Exception as w_err:
                logger.warning(f"Ошибка стартового цикла {name}: {w_err}")
        if bot_context.scheduler_controller is not None:
            try:
                await bot_context.scheduler_controller.warmup_all()
            except Exception as wu_err:
                logger.warning(f"Ошибка прогрева LiveStateHub: {wu_err}")

    startup_workers_task = asyncio.create_task(_run_startup_workers())

    polling_task = None
    if bot and dp:
        await setup_bot_ui(bot, getattr(settings, "WEBAPP_PUBLIC_URL", ""))
        polling_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
        logger.info("Telegram polling запущен.")

    stop_event = asyncio.Event()

    def handle_stop():
        logger.info("Получен сигнал завершения работы...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_stop)
        except (NotImplementedError, AttributeError):
            pass

    try:
        while not stop_event.is_set():
            await asyncio.sleep(1)
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        await perform_graceful_shutdown(
            state_hub=state_hub,
            scheduler=scheduler,
            web_server=web_server,
            web_server_task=web_server_task,
            startup_workers_task=startup_workers_task,
            polling_task=polling_task,
            lifecycle_manager=lifecycle_manager,
            server_health_monitor=server_health_monitor,
            bot_context=bot_context,
            bot=bot,
            db_engine=get_engine(),
            timeout_sec=float(getattr(settings, "GRACEFUL_SHUTDOWN_TIMEOUT_SEC", 25) or 25),
        )


async def perform_graceful_shutdown(
    *,
    state_hub: Any,
    scheduler: Any,
    web_server: Any = None,
    web_server_task: Optional[asyncio.Task] = None,
    startup_workers_task: Optional[asyncio.Task] = None,
    polling_task: Optional[asyncio.Task] = None,
    lifecycle_manager: Any = None,
    server_health_monitor: Any = None,
    bot_context: Any = None,
    bot: Any = None,
    db_engine: Any = None,
    active_tasks: Optional[list] = None,
    timeout_sec: float = 25.0,
) -> None:
    """Упорядоченный graceful shutdown: пауза новых триггеров -> дренаж активных задач -> scheduler.shutdown -> закрытие HTTP/DB."""
    logger.info("Остановка планировщика, веб-сервера и закрытие соединений (таймаут=%.1fс)...", timeout_sec)

    # 1. Остановка приема новых запросов/событий и пауза планировщика
    if state_hub is not None and hasattr(state_hub, "begin_shutdown"):
        state_hub.begin_shutdown()
    if web_server is not None:
        web_server.should_exit = True
    if scheduler is not None and hasattr(scheduler, "pause"):
        try:
            scheduler.pause()
        except Exception:
            pass

    if startup_workers_task and not startup_workers_task.done():
        startup_workers_task.cancel()
        try:
            await startup_workers_task
        except (asyncio.CancelledError, Exception):
            pass
    if polling_task and not polling_task.done():
        polling_task.cancel()
        try:
            await polling_task
        except (asyncio.CancelledError, Exception):
            pass

    # 2. Дренаж уже выполняющихся корутин и веб-запросов до истечения timeout_sec
    drain_tasks = [t for t in (active_tasks or []) if t is not None and not t.done()]
    if web_server_task is not None and not web_server_task.done():
        drain_tasks.append(web_server_task)
    if drain_tasks:
        try:
            await asyncio.wait_for(asyncio.gather(*drain_tasks, return_exceptions=True), timeout=max(1.0, float(timeout_sec)))
        except asyncio.TimeoutError:
            for t in drain_tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*drain_tasks, return_exceptions=True)

    # 3. Остановка контроллера, монитора здоровья, аккаунтов и планировщика после дренажа
    ctrl = getattr(scheduler, "controller", None) if scheduler is not None else None
    if ctrl is not None and hasattr(ctrl, "shutdown"):
        try:
            ctrl.shutdown()
        except Exception:
            pass
    if server_health_monitor is not None and hasattr(server_health_monitor, "stop_watchdog"):
        await server_health_monitor.stop_watchdog()
    if lifecycle_manager is not None and hasattr(lifecycle_manager, "stop_all_accounts"):
        await lifecycle_manager.stop_all_accounts()
        set_lifecycle_manager(None)
    if scheduler is not None and hasattr(scheduler, "shutdown"):
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            pass

    # 4. Закрытие ProxyPool, HTTP-клиентов, бота и пула БД в самом конце
    try:
        from core.proxy_pool import proxy_pool_manager
        await proxy_pool_manager.shutdown(db_engine=db_engine)
    except Exception:
        pass
    if bot_context is not None and hasattr(bot_context, "aclose"):
        await bot_context.aclose()
    if bot is not None and getattr(bot, "session", None) is not None:
        await bot.session.close()
    if db_engine is not None and hasattr(db_engine, "dispose"):
        try:
            await db_engine.dispose()
        except Exception:
            pass
    logger.info("PrisonBot штатно остановлен.")


def main():
    parser = argparse.ArgumentParser(description="Автономный клиент игры Old Prison (Тюряга V3)")
    parser.add_argument(
        "--init-session",
        action="store_true",
        help="Интерактивный вход в Telegram MTProto для генерации .session файла",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Выполнить один цикл рутины, боссов, тюрем и социалки и завершить работу",
    )

    args = parser.parse_args()

    if args.init_session:
        logger.info("Запуск интерактивной авторизации в Telegram...")
        asyncio.run(interactive_login())
    else:
        try:
            asyncio.run(run_bot(once_mode=args.once))
        except KeyboardInterrupt:
            logger.info("Выход по прерыванию пользователя.")


if __name__ == "__main__":
    main()
