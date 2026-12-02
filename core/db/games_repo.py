import re
import time
from typing import Optional
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_session
from core.models import GameGuardState, KatalaGuardState


async def upsert_monthly_tasks(
    year_month: str,
    days_list: list,
    source: str = "api",
    engine: Optional[AsyncEngine] = None,
    account_id: int = 1,
) -> int:
    """
    Атомарно сохраняет/обновляет расписание месячных делюг в monthly_tasks_schedule.
    При наступлении нового месяца очищает устаревшие месяцы (year_month != :year_month).
    Никогда не удаляет данные при пустом/невалидном списке и не затирает непустой task_title/task_description пустой строкой.
    """
    if not year_month or not isinstance(year_month, str) or not re.fullmatch(r"\d{4}-\d{2}", year_month):
        return 0
    if not isinstance(days_list, list) or not days_list:
        return 0

    valid_items = []
    for item in days_list:
        if not isinstance(item, dict) or item.get("day_num") is None:
            continue
        try:
            day_num = int(item["day_num"])
        except (TypeError, ValueError):
            continue
        if not (1 <= day_num <= 31):
            continue
        valid_items.append((day_num, item))

    if not valid_items:
        return 0

    acc_id = int(account_id or 1)
    now_ts = time.time()
    count = 0
    async with get_session(engine) as session:
        await session.execute(
            text("DELETE FROM monthly_tasks_schedule WHERE account_id = :account_id AND year_month != :year_month"),
            {"account_id": acc_id, "year_month": year_month},
        )
        for day_num, item in valid_items:
            date_iso = str(item.get("date_iso") or f"{year_month}-{day_num:02d}")
            task_key = str(item.get("task_key") or "").strip()
            task_title = str(item.get("title") or item.get("task_title") or "").strip()
            task_desc = str(item.get("task_description") or "").strip()
            target_val = int(item.get("target") or item.get("target_value") or 0)
            progress_val = int(item.get("progress") or item.get("progress_value") or 0)
            status_val = str(item.get("status") or "upcoming")

            await session.execute(
                text(
                    """
                    INSERT INTO monthly_tasks_schedule (
                        account_id, year_month, day_num, date_iso, task_key, task_title, task_description,
                        target_value, progress_value, status, source, updated_at
                    ) VALUES (
                        :account_id, :year_month, :day_num, :date_iso, :task_key, :task_title, :task_description,
                        :target_value, :progress_value, :status, :source, :updated_at
                    )
                    ON CONFLICT(account_id, year_month, day_num) DO UPDATE SET
                        date_iso = excluded.date_iso,
                        task_key = CASE WHEN excluded.task_key != '' THEN excluded.task_key ELSE monthly_tasks_schedule.task_key END,
                        task_title = CASE WHEN excluded.task_title != '' THEN excluded.task_title ELSE monthly_tasks_schedule.task_title END,
                        task_description = CASE WHEN excluded.task_description != '' THEN excluded.task_description ELSE monthly_tasks_schedule.task_description END,
                        target_value = CASE WHEN excluded.target_value > 0 THEN excluded.target_value ELSE monthly_tasks_schedule.target_value END,
                        progress_value = excluded.progress_value,
                        status = excluded.status,
                        source = CASE WHEN excluded.task_title != '' THEN excluded.source ELSE monthly_tasks_schedule.source END,
                        updated_at = excluded.updated_at
                    """
                ),
                {
                    "account_id": acc_id,
                    "year_month": year_month,
                    "day_num": day_num,
                    "date_iso": date_iso,
                    "task_key": task_key,
                    "task_title": task_title,
                    "task_description": task_desc,
                    "target_value": target_val,
                    "progress_value": progress_val,
                    "status": status_val,
                    "source": source,
                    "updated_at": now_ts,
                },
            )
            count += 1
        await session.commit()
    return count


async def get_monthly_tasks(
    year_month: str,
    engine: Optional[AsyncEngine] = None,
    account_id: int = 1,
) -> list:
    """Возвращает сохранённое расписание месячных делюг для указанного YYYY-MM и account_id."""
    acc_id = int(account_id or 1)
    async with get_session(engine) as session:
        res = await session.execute(
            text(
                "SELECT year_month, day_num, date_iso, task_key, task_title, task_description, "
                "target_value, progress_value, status, source, updated_at "
                "FROM monthly_tasks_schedule WHERE account_id = :account_id AND year_month = :ym ORDER BY day_num ASC"
            ),
            {"account_id": acc_id, "ym": year_month},
        )
        return [
            {
                "year_month": r[0],
                "day_num": int(r[1]),
                "date_iso": str(r[2]),
                "task_key": str(r[3] or ""),
                "task_title": str(r[4] or ""),
                "task_description": str(r[5] or ""),
                "target_value": int(r[6] or 0),
                "progress_value": int(r[7] or 0),
                "status": str(r[8] or "upcoming"),
                "source": str(r[9] or "api"),
                "updated_at": float(r[10] or 0.0),
            }
            for r in res.fetchall()
        ]


async def get_katala_guard_state(account_id: int = 1, engine: Optional[AsyncEngine] = None) -> dict:
    """Читает персистентное состояние суточного лимита МСК и Circuit Breaker Каталы."""
    async with get_session(engine) as session:
        res = await session.execute(
            select(KatalaGuardState).where(KatalaGuardState.account_id == account_id)
        )
        row = res.scalar_one_or_none()
        if not row:
            return {
                "account_id": account_id,
                "last_free_day_msk": None,
                "last_free_play_at": None,
                "rubles_guard_tripped": False,
                "guard_reason": None,
            }
        return {
            "account_id": row.account_id,
            "last_free_day_msk": row.last_free_day_msk,
            "last_free_play_at": row.last_free_play_at,
            "rubles_guard_tripped": bool(row.rubles_guard_tripped),
            "guard_reason": row.guard_reason,
        }


async def mark_katala_free_played_today(
    account_id: int,
    day_msk: str,
    last_play_at: Optional[str] = None,
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Персистентно фиксирует сыгранную сегодня (МСК) бесплатную партию Каталы."""
    async with get_session(engine) as session:
        res = await session.execute(
            select(KatalaGuardState).where(KatalaGuardState.account_id == account_id)
        )
        row = res.scalar_one_or_none()
        if not row:
            row = KatalaGuardState(
                account_id=account_id,
                last_free_day_msk=day_msk,
                last_free_play_at=last_play_at,
                rubles_guard_tripped=False,
            )
            session.add(row)
        else:
            row.last_free_day_msk = day_msk
            if last_play_at:
                row.last_free_play_at = last_play_at
        await session.commit()


async def trip_katala_rubles_guard(
    account_id: int,
    reason: str,
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Активирует персистентный Circuit Breaker при неожиданном списании рублей в Катале."""
    async with get_session(engine) as session:
        res = await session.execute(
            select(KatalaGuardState).where(KatalaGuardState.account_id == account_id)
        )
        row = res.scalar_one_or_none()
        if not row:
            row = KatalaGuardState(
                account_id=account_id,
                rubles_guard_tripped=True,
                guard_reason=reason,
            )
            session.add(row)
        else:
            row.rubles_guard_tripped = True
            row.guard_reason = reason
        await session.commit()


async def reset_katala_rubles_guard(
    account_id: int = 1,
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Сбрасывает Circuit Breaker Каталы по явному запросу пользователя."""
    async with get_session(engine) as session:
        res = await session.execute(
            select(KatalaGuardState).where(KatalaGuardState.account_id == account_id)
        )
        row = res.scalar_one_or_none()
        if row:
            row.rubles_guard_tripped = False
            row.guard_reason = None
            await session.commit()


async def get_game_guard_state(account_id: int, game_key: str, engine: Optional[AsyncEngine] = None) -> dict:
    async with get_session(engine) as session:
        res = await session.execute(
            select(GameGuardState).where(
                GameGuardState.account_id == account_id,
                GameGuardState.game_key == game_key,
            )
        )
        row = res.scalar_one_or_none()
        if not row:
            return {"account_id": account_id, "game_key": game_key, "guard_tripped": False, "guard_reason": None}
        return {
            "account_id": row.account_id,
            "game_key": row.game_key,
            "guard_tripped": bool(row.guard_tripped),
            "guard_reason": row.guard_reason,
        }


async def trip_game_guard(account_id: int, game_key: str, reason: str, engine: Optional[AsyncEngine] = None) -> None:
    async with get_session(engine) as session:
        res = await session.execute(
            select(GameGuardState).where(
                GameGuardState.account_id == account_id,
                GameGuardState.game_key == game_key,
            )
        )
        row = res.scalar_one_or_none()
        if not row:
            session.add(GameGuardState(account_id=account_id, game_key=game_key, guard_tripped=True, guard_reason=reason))
        else:
            row.guard_tripped = True
            row.guard_reason = reason
        await session.commit()


async def reset_game_guard(account_id: int, game_key: str, engine: Optional[AsyncEngine] = None) -> None:
    async with get_session(engine) as session:
        res = await session.execute(
            select(GameGuardState).where(
                GameGuardState.account_id == account_id,
                GameGuardState.game_key == game_key,
            )
        )
        row = res.scalar_one_or_none()
        if row:
            row.guard_tripped = False
            row.guard_reason = None
            await session.commit()
