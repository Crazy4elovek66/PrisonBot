import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional
from sqlalchemy import select, delete

from telegram.session_manager import get_telegram_client, safe_disconnect_client
from core.database import get_session
from core.models import CachedRaidPost, TrackedCandidate

logger = logging.getLogger(__name__)


def clean_channel_username(channel_str: str) -> str:
    """Очищает строку канала вида 'https://t.me/pro_prison' или '@pro_prison' в чистый юзернейм."""
    if not channel_str:
        return ""
    s = channel_str.strip()
    s = re.sub(r"^https?://t\.me/", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^@", "", s)
    s = s.split("/")[0].split("?")[0].strip()
    return s


class RaidChannelScanner:
    """
    Безопасный Read-Only сканер публичных Telegram-каналов с рейдами:
    - Использует существующую сессию Telethon в строго Read-Only режиме.
    - Читает последние до 15 постов каждого канала.
    - Перехватывает telethon.errors.FloodWaitError и активирует cooldown e.seconds + 60.
    - Парсит сообщения через RaidsAPI.parse_raid_text и сохраняет в CachedRaidPost.
    - Очищает кэшированные посты старше 72 часов.
    """

    DEFAULT_RECOMMENDED_CHANNELS = [
        "pro_prison",
        "pro_prison_chat",
    ]

    async def scan_channels(
        self,
        channels: List[str],
        db_engine: Any,
        raids_api: Any,
        account_id: int = 1,
        force: bool = False,
        limit_per_channel: int = 15,
        delay_between_channels: float = 3.0,
    ) -> Dict[str, Any]:
        """
        Сканирует список публичных каналов.
        """
        rate_guard = getattr(raids_api, "rate_guard", None)
        if rate_guard:
            can_run, rem_cd = rate_guard.can_scan_tg(force=force)
            if not can_run:
                return {
                    "success": False,
                    "status": "cooldown",
                    "cooldownSeconds": rem_cd,
                    "message": f"Кулдаун проверки TG-каналов: подождите {rem_cd} сек перед повторным запуском",
                }

        cleaned_channels = []
        for ch in channels:
            c = clean_channel_username(ch)
            if c and c not in cleaned_channels:
                cleaned_channels.append(c)

        if not cleaned_channels:
            return {
                "success": True,
                "status": "no_channels",
                "message": "Список Telegram-каналов пуст. Добавьте публичные каналы в настройках.",
                "foundPosts": 0,
            }

        # Ограничиваем не более 10 каналов за проход
        cleaned_channels = cleaned_channels[:10]

        from core.config import settings
        from core.models import Account
        from core.crypto import decrypt_secret
        from telegram.session_manager import managed_telegram_client

        scanner_id = int(getattr(settings, "SERVICE_SCANNER_ACCOUNT_ID", 30) or 0)
        if scanner_id <= 0:
            logger.warning("service_scanner_account_unavailable account_id=%s", scanner_id)
            return {
                "success": False,
                "status": "tg_not_configured",
                "message": "Служебный сканер отключен (SERVICE_SCANNER_ACCOUNT_ID <= 0).",
                "foundPosts": 0,
            }

        scanner_spath = None
        scanner_sstr = None
        async with get_session(db_engine) as session:
            sc_acc = await session.get(Account, scanner_id)
            if sc_acc is None or not getattr(sc_acc, "is_active", False) or getattr(sc_acc, "status", "") != "active":
                logger.warning("service_scanner_account_unavailable account_id=%s", scanner_id)
                return {
                    "success": False,
                    "status": "tg_not_configured",
                    "message": f"Служебная Telegram-сессия #{scanner_id} недоступна.",
                    "foundPosts": 0,
                }
            scanner_spath = str(getattr(sc_acc, "session_name", "") or "").strip() or None
            raw_sc_str = str(getattr(sc_acc, "tg_session_string", "") or "").strip() or None
            scanner_sstr = decrypt_secret(raw_sc_str) if raw_sc_str else None
        if not scanner_spath and not scanner_sstr:
            logger.warning("service_scanner_account_unavailable account_id=%s", scanner_id)
            return {
                "success": False,
                "status": "tg_not_configured",
                "message": f"У служебного аккаунта #{scanner_id} отсутствует Telegram-сессия.",
                "foundPosts": 0,
            }

        found_count = 0
        now = datetime.utcnow()

        try:
            import telethon.errors
        except ImportError:
            telethon = None

        try:
            async with managed_telegram_client(
                session_path=scanner_spath,
                session_string=scanner_sstr,
                account_id=scanner_id,
            ) as client:
                if not await client.is_user_authorized():
                    return {
                        "success": False,
                        "status": "tg_not_configured",
                        "message": f"Служебная Telegram-сессия #{scanner_id} не авторизована (needs_reauth).",
                        "foundPosts": 0,
                    }
                for idx, ch_name in enumerate(cleaned_channels):
                    if idx > 0 and delay_between_channels > 0:
                        await asyncio.sleep(delay_between_channels)

                    try:
                        entity = await client.get_entity(ch_name)
                        async for msg in client.iter_messages(entity, limit=limit_per_channel):
                            text = getattr(msg, "text", "") or getattr(msg, "message", "") or ""
                            if not text or len(text.strip()) < 10:
                                continue

                            # Проверяем, похож ли текст на рейд (наличие 64-битного ID или ключевых слов рейда)
                            has_id = bool(re.search(r"\b(9\d{15}|\d{7,10})\b", text))
                            has_raid_word = any(w in text.lower() for w in ["рейд", "бригад", "босс", "дамаг", "урон", "хирург", "бурят"])

                            if not (has_id and (has_raid_word or text.count("\n") >= 2)):
                                continue

                            # Парсим через RaidsAPI.parse_raid_text
                            parsed_res = await raids_api.parse_raid_text(
                                raw_text=text,
                                player_api=getattr(raids_api, "player_api", None),
                            )
                            participants = parsed_res.get("participants", [])
                            if not participants:
                                continue

                            msg_id = getattr(msg, "id", int(datetime.utcnow().timestamp()))
                            msg_date = getattr(msg, "date", now)
                            if hasattr(msg_date, "replace"):
                                msg_date = msg_date.replace(tzinfo=None)

                            # Сохраняем в CachedRaidPost
                            async with get_session(db_engine) as session:
                                stmt = select(CachedRaidPost).where(
                                    CachedRaidPost.account_id == account_id,
                                    CachedRaidPost.channel_username == ch_name,
                                    CachedRaidPost.message_id == msg_id,
                                )
                                existing = (await session.execute(stmt)).scalar_one_or_none()

                                if not existing:
                                    post_rec = CachedRaidPost(
                                        account_id=account_id,
                                        channel_username=ch_name,
                                        message_id=msg_id,
                                        title=parsed_res.get("title") or f"Рейд из @{ch_name}",
                                        post_date=msg_date,
                                        raw_preview=text[:300],
                                        participants=participants,
                                        created_at=now,
                                    )
                                    session.add(post_rec)
                                else:
                                    existing.participants = participants
                                    existing.raw_preview = text[:300]

                                # Сохраняем участников рейда в TrackedCandidate с каноническим source='tg_raids'
                                for part in participants:
                                    if not isinstance(part, dict) or not part.get("userId"):
                                        continue
                                    uid_p = int(part["userId"])
                                    cand = (
                                        await session.execute(
                                            select(TrackedCandidate).where(
                                                TrackedCandidate.user_id == uid_p,
                                            )
                                        )
                                    ).scalar_one_or_none()
                                    p_dmg = int(part.get("claimedDamage") or 0)
                                    p_auth = int(part.get("authority") or 0)
                                    p_lvl = int(part.get("level") or 0)
                                    p_nick = part.get("nickname") or f"Игрок {uid_p}"
                                    if not cand:
                                        session.add(
                                            TrackedCandidate(
                                                user_id=uid_p,
                                                nickname=p_nick,
                                                photo_url=part.get("photoUrl"),
                                                level=p_lvl,
                                                authority=p_auth,
                                                total_damage=p_dmg,
                                                source="tg_raids",
                                                is_active_recently=True,
                                                first_seen_at=now,
                                                last_seen_at=now,
                                                last_snapshot_at=now,
                                            )
                                        )
                                    else:
                                        cand.last_seen_at = now
                                        cand.is_active_recently = True
                                        if p_dmg > int(cand.total_damage or 0):
                                            cand.total_damage = p_dmg
                                        if p_auth > int(cand.authority or 0):
                                            cand.authority = p_auth
                                        if not cand.source:
                                            cand.source = "tg_raids"
                                await session.commit()

                            found_count += 1

                    except Exception as e:
                        # Проверяем FloodWaitError
                        is_flood = False
                        flood_seconds = 60
                        if telethon and isinstance(e, telethon.errors.FloodWaitError):
                            is_flood = True
                            flood_seconds = getattr(e, "seconds", 60) + 60
                        elif "floodwait" in type(e).__name__.lower() or "flood" in str(e).lower():
                            is_flood = True
                            m = re.search(r"(\d+)", str(e))
                            if m:
                                flood_seconds = int(m.group(1)) + 60

                        if is_flood:
                            logger.warning(f"Telegram FloodWait: {flood_seconds} секунд")
                            if rate_guard:
                                rate_guard.trip_circuit_breaker(f"Telegram FloodWait ({flood_seconds}s)", flood_seconds)
                            return {
                                "success": False,
                                "status": "flood_wait",
                                "floodWaitSeconds": flood_seconds,
                                "message": f"Telegram FloodWaitError: сканер на паузе на {flood_seconds} сек.",
                                "foundPosts": found_count,
                            }

                        logger.warning(f"Не удалось прочитать канал @{ch_name}: {e}")
                        continue

                # Очистка постов старше 72 часов
                async with get_session(db_engine) as session:
                    cutoff = now - timedelta(hours=72)
                    await session.execute(
                        delete(CachedRaidPost).where(
                            CachedRaidPost.account_id == account_id,
                            CachedRaidPost.created_at < cutoff,
                        )
                    )

                if rate_guard:
                    rate_guard.record_tg_scan()

                return {
                    "success": True,
                    "status": "ok",
                    "scannedChannels": len(cleaned_channels),
                    "foundPosts": found_count,
                    "message": f"Проверено {len(cleaned_channels)} каналов, найдено постов с рейдами: {found_count}",
                }
        except Exception as e:
            logger.warning(f"Ошибка сканирования каналов рейдов Telethon: {e}")
            return {
                "success": False,
                "status": "tg_error",
                "message": f"Ошибка подключения к Telegram: {e}",
                "foundPosts": found_count,
            }
