from datetime import timezone
import html
import logging
from typing import Any, Optional

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)

from bot.filters import AdminOnlyFilter
from core.config import MSK_TZ, settings
from core.runtime_registry import AccountRuntime, runtime_registry
from core.state_hub import state_hub

logger = logging.getLogger(__name__)

router = Router()
public_bot_router = Router()


class BotContext(AccountRuntime):
    """Контекст зависимостей Telegram-бота."""

    def __init__(
        self,
        db_engine: Optional[Any] = None,
        scheduler: Optional[Any] = None,
        routine_worker: Optional[Any] = None,
        boss_worker: Optional[Any] = None,
        prison_worker: Optional[Any] = None,
        social_worker: Optional[Any] = None,
        account_id: int = 1,
    ):
        super().__init__(
            account_id=account_id,
            db_engine=db_engine,
            scheduler=scheduler,
            routine_worker=routine_worker,
            boss_worker=boss_worker,
            prison_worker=prison_worker,
            social_worker=social_worker,
            state_hub=state_hub,
        )


bot_context = BotContext(account_id=1)
runtime_registry.register(1, bot_context, make_default=True)


def build_welcome_text(first_name: Optional[str] = None) -> str:
    """Формирует приветственное HTML-сообщение для /start."""
    safe_name = html.escape((first_name or "").strip())
    greeting = f"<b>{safe_name}, привет! Это Общак Бот</b>" if safe_name else "<b>Привет! Это Общак Бот</b>"
    return (
        f"{greeting}\n\n"
        "Автоматизация и удобный WebApp-клиент для Тюряги - работает 24/7, даже когда ты не в сети.\n\n"
        "<b>Что умеет бот:</b>\n"
        "- <b>Боссы</b> - очередь, пресеты, рукопашка, докуп ключей и сбор наград\n"
        "- <b>Ходки и мастера</b> - автослив энергии (день/ночь) и умные подогревы\n"
        "- <b>Делюги и события</b> - бизнесы, туалетка, календарь, Меняла и авто-взаимодействия\n"
        "- <b>Игры и Зарубы</b> - Катала, Покер, Фартовый и Колесо с защитой валют\n"
        "- <b>Кореша и Примерочная</b> - фильтры заявок, тату, шмот, хаты и лента дропов\n\n"
        "Нажми кнопку ниже, чтобы открыть приложение."
    )


def build_welcome_keyboard(webapp_url: str) -> Optional[InlineKeyboardMarkup]:
    """Формирует единственную inline-кнопку «Открыть Общак»."""
    url = (webapp_url or "").strip()
    if not url or not url.startswith("http"):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Открыть Общак", web_app=WebAppInfo(url=url))]
        ]
    )


def format_public_start_reply(
    account: Any,
    *,
    slots: dict,
    waitlist_position: Optional[int] = None,
    registration_closed: bool = False,
    first_name: Optional[str] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    """Формирует текст ответа и клавиатуру для публичного входа /start."""
    if registration_closed or account is None:
        return (
            "Регистрация новых пользователей временно закрыта. Попробуйте позже.",
            None,
        )

    acc_status = str(getattr(account, "status", "") or "").lower()
    if acc_status == "suspended":
        return (
            "Доступ к вашему аккаунту ограничен. Обратитесь к администратору.",
            None,
        )

    if acc_status == "waitlisted":
        active_slots = int((slots or {}).get("active_user_slots", 0))
        max_slots = int((slots or {}).get("max_active_slots", 0))
        pos = int(waitlist_position or 1)
        return (
            f"Все стартовые слоты сейчас заняты ({active_slots}/{max_slots}). "
            f"Вы добавлены в лист ожидания на позицию #{pos} - бот автоматически напишет вам, "
            "как только освободится место или мы расширим сервер!",
            None,
        )

    pub_url = str(getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
    kb = build_welcome_keyboard(pub_url)
    return build_welcome_text(first_name=first_name), kb


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    """Публичный приветственный экран /start для любого пользователя Telegram."""
    user = getattr(message, "from_user", None)
    first_name = getattr(user, "first_name", None) if user is not None else None
    eng = getattr(bot_context, "db_engine", None)

    if eng is not None and user is not None and getattr(user, "id", None):
        from bot.notifier import clear_blocked_chat
        from core.database import get_account_by_tg_id, register_or_get_telegram_user
        from core.demo_access import get_active_demo_grant

        clear_blocked_chat(int(user.id))

        existing_acc = await get_account_by_tg_id(int(user.id), engine=eng)
        if existing_acc is None:
            demo_grant = await get_active_demo_grant(int(user.id), engine=eng)
            if demo_grant is not None:
                pub_url = str(getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
                guest_text = (
                    f"{build_welcome_text(first_name=first_name)}\n\n"
                    "<i>Вы входите в гостевом демо-режиме (только просмотр, без привязки номера).</i>"
                )
                await message.answer(
                    guest_text,
                    parse_mode="HTML",
                    reply_markup=build_welcome_keyboard(pub_url),
                )
                return

        res = await register_or_get_telegram_user(
            tg_id=int(user.id),
            username=getattr(user, "username", None),
            nickname=getattr(user, "full_name", None) or first_name,
            engine=eng,
        )
        if res.get("created"):
            from core.admin_observer import notify_new_bot_user
            notify_new_bot_user(
                tg_id=int(user.id),
                username=getattr(user, "username", None),
                full_name=getattr(user, "full_name", None) or first_name,
                is_first_visit=True,
            )
        text, kb = format_public_start_reply(
            res.get("account"),
            slots=res.get("slots") or {},
            waitlist_position=res.get("waitlist_position"),
            registration_closed=bool(res.get("registration_closed")),
            first_name=first_name,
        )
        await message.answer(text, parse_mode="HTML", reply_markup=kb)
        return

    pub_url = str(getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
    await message.answer(
        build_welcome_text(first_name=first_name),
        parse_mode="HTML",
        reply_markup=build_welcome_keyboard(pub_url),
    )


cmd_public_start = cmd_start


def _format_demo_expiry_msk(expires_at: Optional[Any]) -> str:
    if expires_at is None:
        return "бессрочно"
    dt = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK_TZ).strftime("%d.%m.%Y %H:%M МСК")


@router.message(Command("demo_add"), AdminOnlyFilter())
async def cmd_demo_add(message: Message) -> None:
    """Админ-команда: /demo_add <tg_id> [hours] [note...]"""
    from core.demo_access import grant_demo_access, resolve_effective_donor_id

    raw_text = str(getattr(message, "text", "") or "").strip()
    parts = raw_text.split()
    if len(parts) < 2:
        await message.answer(
            "Использование: <code>/demo_add &lt;tg_id&gt; [hours] [note...]</code>\n"
            "Пример: <code>/demo_add 123456789 24 Партнер по звездам</code>",
            parse_mode="HTML",
        )
        return

    try:
        target_tg_id = int(parts[1])
    except ValueError:
        await message.answer("Некорректный tg_id. Укажите числовой Telegram ID.")
        return

    ttl_hours: Optional[int] = None
    note_parts = parts[2:]
    if note_parts:
        try:
            parsed_hours = int(note_parts[0])
            if parsed_hours >= 0:
                ttl_hours = parsed_hours
                note_parts = note_parts[1:]
        except ValueError:
            pass

    note_str = " ".join(note_parts).strip() or None
    admin_user = getattr(message, "from_user", None)
    created_by = int(admin_user.id) if admin_user and getattr(admin_user, "id", None) else None
    eng = getattr(bot_context, "db_engine", None)

    grant = await grant_demo_access(
        telegram_id=target_tg_id,
        ttl_hours=ttl_hours,
        note=note_str,
        created_by=created_by,
        engine=eng,
    )
    donor_id = resolve_effective_donor_id(grant)
    exp_str = _format_demo_expiry_msk(grant.expires_at)
    note_line = f"\nЗаметка: {html.escape(grant.note)}" if grant.note else ""
    await message.answer(
        f"Демо-доступ выдан:\n"
        f"- Telegram ID: <code>{grant.telegram_id}</code>\n"
        f"- Донор: <code>#{donor_id}</code>\n"
        f"- Действует до: <b>{exp_str}</b>{note_line}",
        parse_mode="HTML",
    )


@router.message(Command("demo_del", "demo_revoke"), AdminOnlyFilter())
async def cmd_demo_del(message: Message) -> None:
    """Админ-команда: /demo_del <tg_id> или /demo_revoke <tg_id>"""
    from core.demo_access import revoke_demo_access

    raw_text = str(getattr(message, "text", "") or "").strip()
    parts = raw_text.split()
    if len(parts) < 2:
        await message.answer("Использование: <code>/demo_del &lt;tg_id&gt;</code>", parse_mode="HTML")
        return

    try:
        target_tg_id = int(parts[1])
    except ValueError:
        await message.answer("Некорректный tg_id. Укажите числовой Telegram ID.")
        return

    eng = getattr(bot_context, "db_engine", None)
    revoked = await revoke_demo_access(target_tg_id, engine=eng)
    if revoked:
        await message.answer(f"Демо-доступ для <code>{target_tg_id}</code> отозван.", parse_mode="HTML")
    else:
        await message.answer(f"Активный демо-доступ для <code>{target_tg_id}</code> не найден.", parse_mode="HTML")


@router.message(Command("demo_list"), AdminOnlyFilter())
async def cmd_demo_list(message: Message) -> None:
    """Админ-команда: список активных демо-доступов."""
    from core.demo_access import list_active_demo_grants, resolve_effective_donor_id

    eng = getattr(bot_context, "db_engine", None)
    grants = await list_active_demo_grants(engine=eng)
    if not grants:
        await message.answer("Активных демо-доступов сейчас нет.")
        return

    lines = [f"<b>Активные демо-доступы ({len(grants)}):</b>"]
    for g in grants:
        donor_id = resolve_effective_donor_id(g)
        exp_str = _format_demo_expiry_msk(g.expires_at)
        note_sfx = f" - {html.escape(g.note)}" if g.note else ""
        lines.append(f"- <code>{g.telegram_id}</code> (донор #{donor_id}, до {exp_str}){note_sfx}")
    await message.answer("\n".join(lines), parse_mode="HTML")


@public_bot_router.message(F.contact)
async def handle_onboarding_contact(message: Message) -> None:
    """Безопасно принимает контакт из Telegram.WebApp.requestContact() для проходящих онбординг."""
    user = getattr(message, "from_user", None)
    contact = getattr(message, "contact", None)
    if user is None or contact is None or not getattr(user, "id", None):
        return

    from_uid = int(user.id)
    contact_uid = getattr(contact, "user_id", None)
    if contact_uid is None or int(contact_uid) != from_uid:
        await message.answer("Можно использовать только собственный контакт Telegram.")
        return

    phone_raw = getattr(contact, "phone_number", None)
    if not phone_raw:
        return

    eng = getattr(bot_context, "db_engine", None)
    if eng is not None:
        from core.database import get_account_by_tg_id
        acc = await get_account_by_tg_id(from_uid, engine=eng)
        if acc is None or acc.status in ("waitlisted", "suspended"):
            return

    from core.onboarding import OnboardingError, mask_phone_number, telegram_onboarding_manager
    try:
        clean_phone = telegram_onboarding_manager.store_received_contact(from_uid, str(phone_raw))
        logger.info("Получен контакт для онбординга tg_id=%s (%s)", from_uid, mask_phone_number(clean_phone))
        await message.answer("Номер получен, вернитесь в окно подключения для ввода кода.")
    except OnboardingError:
        await message.answer("Не удалось распознать номер телефона. Введите его вручную в окне подключения.")


@public_bot_router.callback_query(F.data == "channel_sub_check")
async def handle_channel_sub_check_callback(callback: CallbackQuery) -> None:
    """Мгновенно проверяет подписку на канал по нажатию inline-кнопки в Telegram-чате."""
    from core.channel_subscription import channel_subscription_service

    user = getattr(callback, "from_user", None)
    if user is None or not getattr(user, "id", None):
        await callback.answer("Не удалось определить пользователя.", show_alert=True)
        return

    eng = getattr(bot_context, "db_engine", None)
    res = await channel_subscription_service.verify_user_now(
        int(user.id),
        db_engine=eng,
        bot=getattr(callback, "bot", None) or getattr(bot_context, "bot", None),
    )
    ch_name = res.get("channel_username") or "@obwak_channel"
    if res.get("subscribed"):
        await callback.answer("Подписка подтверждена! Бот запущен.", show_alert=False)
        msg = getattr(callback, "message", None)
        if msg is not None:
            try:
                await msg.edit_text(
                    f"Подписка на {ch_name} подтверждена! Бот снова запущен в работу.",
                    reply_markup=None,
                )
            except Exception:
                pass
    else:
        await callback.answer(
            f"Подписка на {ch_name} пока не найдена. Подпишитесь и нажмите снова.",
            show_alert=True,
        )


async def setup_bot_ui(bot: Any, webapp_url: Optional[str] = None) -> None:
    """Настраивает список команд (/start) и кнопку меню «Открыть Общак» в Telegram."""
    if bot is None:
        return
    try:
        await bot.set_my_commands([BotCommand(command="start", description="Запустить Общак Бот")])
    except Exception as e:
        logger.warning("Не удалось обновить команды бота (set_my_commands): %s", e)

    url = str(webapp_url if webapp_url is not None else getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
    if url.startswith("http"):
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Открыть Общак", web_app=WebAppInfo(url=url))
            )
        except Exception as e:
            logger.warning("Не удалось настроить кнопку меню бота (set_chat_menu_button): %s", e)
