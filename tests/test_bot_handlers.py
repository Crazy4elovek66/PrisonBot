import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import pytest_asyncio
from core.config import settings
from core.database import get_engine, init_db, get_session
from core.models import Account, PlayerSnapshot, ActionLog
from bot.filters import AdminOnlyFilter
from bot.notifier import TelegramNotifier
from bot.handlers import (
    BotContext,
    build_welcome_keyboard,
    build_welcome_text,
    cmd_start,
    router as bot_router,
    setup_bot_ui,
)


@pytest.mark.asyncio
async def test_admin_only_filter(monkeypatch):
    """AdminOnlyFilter пропускает только события от пользователя с ID == ADMIN_TG_ID."""
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 437225657)
    admin_filter = AdminOnlyFilter()

    # Событие от администратора
    event_admin = SimpleNamespace(from_user=SimpleNamespace(id=437225657))
    assert await admin_filter(event_admin) is True

    # Событие от постороннего пользователя
    event_stranger = SimpleNamespace(from_user=SimpleNamespace(id=999999999))
    assert await admin_filter(event_stranger) is False

    # Событие без from_user
    event_no_user = SimpleNamespace(from_user=None)
    assert await admin_filter(event_no_user) is False


@pytest.mark.asyncio
async def test_telegram_notifier_no_op_and_error_handling():
    """TelegramNotifier безопасно обрабатывает отсутствие бота и сетевые ошибки."""
    # 1. No-op режим (bot=None, admin_id=0)
    notifier_noop = TelegramNotifier(bot=None, admin_id=0)
    await notifier_noop.notify("Любое тестовое сообщение")  # Не должно вызывать исключений

    # 2. Ошибка при отправке
    mock_bot_err = MagicMock()
    mock_bot_err.send_message = AsyncMock(side_effect=Exception("Connection reset by peer"))
    notifier_err = TelegramNotifier(bot=mock_bot_err, admin_id=123456)
    await notifier_err.notify("Сообщение с сетевой ошибкой")  # Не должно падать

    # 3. Успешная отправка
    mock_bot_ok = MagicMock()
    mock_bot_ok.send_message = AsyncMock()
    notifier_ok = TelegramNotifier(bot=mock_bot_ok, admin_id=123456)
    await notifier_ok.notify("<b>Успех</b>")
    mock_bot_ok.send_message.assert_awaited_once_with(
        chat_id=123456,
        text="<b>Успех</b>",
        parse_mode="HTML",
    )


@pytest_asyncio.fixture
async def bot_test_setup():
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    async with get_session(engine) as session:
        acc = Account(phone="+79991112233", nickname="BossHero")
        session.add(acc)
        await session.flush()

        snapshot = PlayerSnapshot(
            account_id=acc.id,
            level=25,
            authority=88800,
            biceps=120,
            energy=65,
            max_energy=100,
            cigarettes=5500,
            sugar=420,
            rubles=777,
            paper=14,
            soap=3,
        )
        session.add(snapshot)

        action = ActionLog(
            account_id=acc.id,
            action_type="prison_work",
            endpoint="/api/player/prison/1/work",
            status_code=200,
            success=True,
            details={"worksDone": 2},
        )
        session.add(action)

    yield engine
    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_public_start_welcome_and_single_button(monkeypatch):
    """Команда /start доступна любому пользователю и отдает ровно одну кнопку 'Открыть Общак'."""
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 111111)
    monkeypatch.setattr(settings, "WEBAPP_PUBLIC_URL", "https://obwak.example.com/")

    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=999888777, username="player1", first_name="Иван <Tag>"),
        answer=AsyncMock(),
    )
    await cmd_start(msg)
    msg.answer.assert_awaited_once()
    text = msg.answer.call_args.args[0]
    kwargs = msg.answer.call_args.kwargs

    assert kwargs["parse_mode"] == "HTML"
    assert "Иван &lt;Tag&gt;" in text
    assert "Общак Бот" in text
    for forbidden in ("/status", "/logs", "/run", "/pause", "/resume", "Открыть WebApp"):
        assert forbidden not in text

    kb = kwargs["reply_markup"]
    assert kb is not None
    assert len(kb.inline_keyboard) == 1
    assert len(kb.inline_keyboard[0]) == 1
    btn = kb.inline_keyboard[0][0]
    assert btn.text == "Открыть Общак"
    assert btn.web_app.url == "https://obwak.example.com/"

    # При пустом WEBAPP_PUBLIC_URL клавиатура None (без падения)
    assert build_welcome_keyboard("") is None
    assert "Привет! Это Общак Бот" in build_welcome_text(None)


def test_legacy_commands_and_callbacks_removed():
    """Устаревшие команды (/status, /logs, /run, /pause, /resume) и callback-кнопки удалены с роутера."""
    assert len(bot_router.callback_query.handlers) == 0
    assert len(bot_router.message.handlers) == 4
    names = {h.callback.__name__ for h in bot_router.message.handlers}
    assert names == {"cmd_start", "cmd_demo_add", "cmd_demo_del", "cmd_demo_list"}


@pytest.mark.asyncio
async def test_setup_bot_ui_commands_and_menu_button():
    """setup_bot_ui выставляет в меню команд только /start и кнопку MenuButtonWebApp 'Открыть Общак'."""
    mock_bot = MagicMock()
    mock_bot.set_my_commands = AsyncMock()
    mock_bot.set_chat_menu_button = AsyncMock()

    await setup_bot_ui(mock_bot, "https://obwak.example.com/")
    mock_bot.set_my_commands.assert_awaited_once()
    cmds = mock_bot.set_my_commands.call_args.args[0]
    assert [c.command for c in cmds] == ["start"]

    mock_bot.set_chat_menu_button.assert_awaited_once()
    menu_btn = mock_bot.set_chat_menu_button.call_args.kwargs["menu_button"]
    assert menu_btn.text == "Открыть Общак"
    assert menu_btn.web_app.url == "https://obwak.example.com/"


@pytest.mark.asyncio
async def test_telegram_notifier_html_fallback_and_retry():
    """TelegramNotifier переключается на plain-text при TelegramBadRequest и повторяет при TimeoutError."""
    from unittest.mock import AsyncMock, patch
    from bot.notifier import TelegramNotifier

    class TelegramBadRequest(Exception):
        pass

    # 1. HTML BadRequest -> plain-text fallback
    bot_bad = MagicMock()
    bot_bad.send_message = AsyncMock(
        side_effect=[TelegramBadRequest("can't parse entities"), None]
    )
    notifier_bad = TelegramNotifier(bot=bot_bad, admin_id=123456)
    ok_bad = await notifier_bad.notify("<b>Победа</b> над боссом <Пресс>")
    assert ok_bad is True
    assert bot_bad.send_message.await_count == 2
    assert bot_bad.send_message.await_args_list[0].kwargs["parse_mode"] == "HTML"
    second_kwargs = bot_bad.send_message.await_args_list[1].kwargs
    assert "parse_mode" not in second_kwargs
    assert second_kwargs["text"] == "Победа над боссом <Пресс>"

    # 2. TimeoutError -> retry -> success
    bot_retry = MagicMock()
    bot_retry.send_message = AsyncMock(side_effect=[TimeoutError("timed out"), None])
    notifier_retry = TelegramNotifier(bot=bot_retry, admin_id=123456)
    with patch("bot.notifier.asyncio.sleep", new=AsyncMock()):
        ok_retry = await notifier_retry.notify("<b>Тест</b>")
    assert ok_retry is True
    assert bot_retry.send_message.await_count == 2


def test_format_boss_outcome_telegram_message_escapes_html():
    from workers.boss_worker import format_boss_outcome_telegram_message

    msg = format_boss_outcome_telegram_message(
        victories=[
            {
                "boss_name": "Пресс <Elite>",
                "mode": "pacansky",
                "rewards": [{"currency": "sugar", "label": "Сахар", "amount": 3000}],
                "drops": [
                    {"kind": "clothing", "title": 'Комплект "Вышибала": Рука / Кисть'},
                    {"kind": "stashed_gear", "title": "Заныканный шмот: Паяльник & Ключ"},
                ],
                "duration_formatted": "00:22:33",
            }
        ],
        defeats=[],
    )
    assert "<b>Победа над боссом: Пресс &lt;Elite&gt; (Пацанский)</b>" in msg
    assert "👕 Шмот комплекта: Комплект \"Вышибала\": Рука / Кисть" in msg
    assert "🎒 Заныканный шмот: Паяльник &amp; Ключ" in msg
    assert "Заныканный шмот: Заныканный шмот" not in msg
    assert "⏱️ Бой продлился: 00:22:33" in msg
    assert "—" not in msg


@pytest.mark.asyncio
async def test_dispatch_notification_simultaneous_db_sse_tg_and_error_isolation(tmp_path):
    """
    Проверяет единый диспетчер dispatch_notification:
    1) Одновременно сохраняет в SQLite, пушит SSE в LiveStateHub и шлет в Telegram.
    2) При выключенном флаге tg_notifications_enabled сохраняет в БД и SSE, но не шлет в Telegram.
    3) При ошибке Telegram API БД и SSE всё равно доставляются без падения.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from sqlalchemy import select
    from bot.notifier import dispatch_notification
    from core.database import get_engine, get_session, init_db
    from core.models import Notification

    db_path = tmp_path / "dispatch_notif.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    hub = MagicMock()
    hub.notify_mutation = MagicMock()
    notifier = SimpleNamespace(notify=AsyncMock(return_value=True))

    parsed = {
        "category": "bosses",
        "title": "Победа над боссом: Бурят",
        "subtitle": "Пацанский",
        "rewards": [{"currency": "authority", "label": "Авторитет", "amount": 200}],
        "drops": [{"kind": "tattoo", "title": 'Комплект "Восток" 2/34'}],
        "meta_json": {"type": "boss_victory"},
        "event_key": "disp_ev_1",
    }

    res1 = await dispatch_notification(
        1,
        parsed,
        db_engine=engine,
        notifier=notifier,
        state_hub=hub,
        tg_text="<b>Победа</b>\nВосток 2/34",
        config=SimpleNamespace(tg_notifications_enabled=True),
        dedup_keys=set(),
    )
    assert res1["saved"] is not None
    assert res1["sse_pushed"] is True
    assert res1["tg_sent"] is True
    hub.notify_mutation.assert_called_once()
    notifier.notify.assert_awaited_once()

    # Выключенный TG-флаг
    notifier.notify.reset_mock()
    hub.notify_mutation.reset_mock()
    parsed2 = {
        **parsed,
        "title": "Победа над боссом: Кирпич",
        "meta_json": {"type": "boss_victory", "boss_id": 2},
        "event_key": "disp_ev_2",
    }
    res2 = await dispatch_notification(
        1,
        parsed2,
        db_engine=engine,
        notifier=notifier,
        state_hub=hub,
        tg_text="<b>Победа 2</b>",
        config=SimpleNamespace(tg_notifications_enabled=False),
    )
    assert res2["saved"] is not None
    assert res2["sse_pushed"] is True
    assert res2["tg_sent"] is False
    notifier.notify.assert_not_awaited()

    # Ошибка Telegram API -> не роняет диспетчер, БД и SSE доставлены
    failing_notifier = SimpleNamespace(notify=AsyncMock(side_effect=RuntimeError("TG timeout")))
    parsed3 = {
        **parsed,
        "title": "Победа над боссом: Сизый",
        "meta_json": {"type": "boss_victory", "boss_id": 3},
        "event_key": "disp_ev_3",
    }
    res3 = await dispatch_notification(
        1,
        parsed3,
        db_engine=engine,
        notifier=failing_notifier,
        state_hub=hub,
        tg_text="<b>Победа 3</b>",
        config=SimpleNamespace(tg_notifications_enabled=True),
    )
    assert res3["saved"] is not None
    assert res3["sse_pushed"] is True
    assert res3["tg_sent"] is False

    async with get_session(engine) as session:
        rows = (await session.execute(select(Notification))).scalars().all()
        assert len(rows) == 3

    await dispose_test_pg_engine(engine)
