from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import MSK_TZ
from core.database import get_engine, get_session
from core.models import AccountDailyStats


def compute_friends_damage_delta(
    prev_fight_key: Optional[str],
    prev_friends_damage: int,
    current_fight_key: str,
    current_friends_damage: int,
) -> int:
    """Вычисляет неотрицательную дельту урона друзей без двойного учета в рамках одного боя."""
    current = max(0, int(current_friends_damage or 0))
    if prev_fight_key and prev_fight_key == current_fight_key:
        return max(0, current - max(0, int(prev_friends_damage or 0)))
    return current


async def record_daily_friends_damage(
    account_id: int,
    fight_key: str,
    current_friends_damage: int,
    *,
    engine: Optional[AsyncEngine] = None,
    now_msk: Optional[datetime] = None,
) -> int:
    """
    Обновляет суточный счетчик урона от друзей (МСК) для account_id без двойного учета.
    При смене даты переносит last_boss_fight_key с предыдущего дня, чтобы бой через полночь
    не зачислил вчерашний урон повторно в новый день.
    """
    ref_msk = now_msk or datetime.now(MSK_TZ)
    date_str = ref_msk.strftime("%Y-%m-%d")
    curr_val = max(0, int(current_friends_damage or 0))
    fkey = str(fight_key or "").strip() or "unknown"
    eng = engine or get_engine()

    async with get_session(eng) as session:
        row = (
            await session.execute(
                select(AccountDailyStats).where(
                    AccountDailyStats.account_id == account_id,
                    AccountDailyStats.date_msk == date_str,
                )
            )
        ).scalar_one_or_none()

        if row is None:
            prev_row = (
                await session.execute(
                    select(AccountDailyStats)
                    .where(AccountDailyStats.account_id == account_id)
                    .order_by(AccountDailyStats.date_msk.desc(), AccountDailyStats.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            prev_key = prev_row.last_boss_fight_key if prev_row else None
            prev_dmg = int(prev_row.last_boss_friends_damage or 0) if prev_row else 0
            delta = compute_friends_damage_delta(prev_key, prev_dmg, fkey, curr_val)

            row = AccountDailyStats(
                account_id=account_id,
                date_msk=date_str,
                friends_damage_received=delta,
                last_boss_fight_key=fkey,
                last_boss_friends_damage=curr_val,
                updated_at=datetime.utcnow(),
            )
            session.add(row)
        else:
            delta = compute_friends_damage_delta(
                row.last_boss_fight_key,
                int(row.last_boss_friends_damage or 0),
                fkey,
                curr_val,
            )
            same_fight = (row.last_boss_fight_key == fkey)
            row.friends_damage_received = int(row.friends_damage_received or 0) + delta
            row.last_boss_fight_key = fkey
            if same_fight:
                row.last_boss_friends_damage = max(int(row.last_boss_friends_damage or 0), curr_val)
            else:
                row.last_boss_friends_damage = curr_val
            row.updated_at = datetime.utcnow()

        await session.commit()
        return int(row.friends_damage_received or 0)


async def get_daily_friends_damage(
    account_id: int,
    *,
    engine: Optional[AsyncEngine] = None,
    now_msk: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Возвращает суточный урон от друзей (МСК) для account_id."""
    ref_msk = now_msk or datetime.now(MSK_TZ)
    date_str = ref_msk.strftime("%Y-%m-%d")
    eng = engine or get_engine()
    try:
        async with get_session(eng) as session:
            row = (
                await session.execute(
                    select(AccountDailyStats).where(
                        AccountDailyStats.account_id == account_id,
                        AccountDailyStats.date_msk == date_str,
                    )
                )
            ).scalar_one_or_none()
            return {
                "daily_friends_damage": int(row.friends_damage_received or 0) if row else 0,
                "daily_friends_damage_date_msk": date_str,
            }
    except Exception:
        return {
            "daily_friends_damage": 0,
            "daily_friends_damage_date_msk": date_str,
        }
