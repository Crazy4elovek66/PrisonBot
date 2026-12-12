"""
Единая классификация ожидаемых бизнес-отказов игрового API (HTTP 400 и др.).
Преобразует технические ответы игры в понятные русскоязычные информационные оповещения
без генерации ложных ERROR-логов и Telegram-алертов.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

import httpx


def format_time_left_ru(raw_val: Any) -> str:
    """Форматирует оставшееся время (секунды или миллисекунды) в компактный русский вид."""
    try:
        val = int(float(raw_val))
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    # Если сервер отдал миллисекунды (> 10 суток в секундах)
    if val > 864000:
        val = max(1, val // 1000)
    hours = val // 3600
    mins = (val % 3600) // 60
    secs = val % 60
    if hours > 0:
        return f"{hours}ч {mins}м"
    if mins > 0:
        return f"{mins}м {secs}с"
    return f"{secs}с"


def format_hms(raw_val: Any) -> str:
    """Форматирует оставшееся время в ЧЧ:ММ:СС."""
    try:
        val = int(float(raw_val))
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    if val > 864000:
        val = max(1, val // 1000)
    hh = val // 3600
    mm = (val % 3600) // 60
    ss = val % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def extract_game_error_payload(exc_or_data: Any) -> Dict[str, Any]:
    """Извлекает status_code, message, code и timeLeft из httpx.HTTPStatusError, dict или str."""
    status_code = 0
    payload: Dict[str, Any] = {}
    raw_text = ""

    if isinstance(exc_or_data, httpx.HTTPStatusError):
        resp = getattr(exc_or_data, "response", None)
        if resp is not None:
            status_code = int(getattr(resp, "status_code", 0) or 0)
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                raw_text = str(getattr(resp, "text", "") or "").strip()
        if not raw_text and not payload:
            raw_text = str(exc_or_data)
    elif isinstance(exc_or_data, dict):
        payload = exc_or_data
        status_code = int(payload.get("statusCode") or payload.get("status_code") or 0)
    else:
        raw_text = str(exc_or_data or "").strip()
        if raw_text.startswith("{") and raw_text.endswith("}"):
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                pass

    raw_message = str(
        payload.get("message")
        or payload.get("error")
        or payload.get("detail")
        or raw_text
        or ""
    ).strip()
    raw_code = str(payload.get("code") or payload.get("reason") or "").strip()
    time_left = (
        payload.get("timeLeft")
        if payload.get("timeLeft") is not None
        else payload.get("cooldownSec")
        if payload.get("cooldownSec") is not None
        else payload.get("remainingSeconds")
    )
    return {
        "status_code": status_code,
        "raw_message": raw_message,
        "raw_code": raw_code,
        "time_left": time_left,
        "payload": payload,
    }


def is_expected_game_rejection(exc: Any) -> bool:
    """Возвращает True для штатных клиентских бизнес-отказов игры (4xx, кроме 401/403 токена при необходимости)."""
    if isinstance(exc, httpx.HTTPStatusError):
        resp = getattr(exc, "response", None)
        sc = int(getattr(resp, "status_code", 0) or 0)
        return 400 <= sc < 500
    return False


def classify_game_action_feedback(
    exc_or_data: Any,
    *,
    action_hint: str = "",
) -> Dict[str, Any]:
    """
    Классифицирует штатный ответ игры в единый формат:
    {code, notice_type, already_done, message, raw_message, status_code}.
    """
    info = extract_game_error_payload(exc_or_data)
    raw_msg = info["raw_message"]
    low = raw_msg.lower().replace("ё", "е")
    hint = str(action_hint or "").lower().strip()
    tl_ru = format_time_left_ru(info["time_left"])
    tl_hms = format_hms(info["time_left"])

    def _make(
        code: str,
        message: str,
        *,
        already_done: bool = False,
        notice_type: str = "info",
    ) -> Dict[str, Any]:
        return {
            "code": code,
            "notice_type": notice_type,
            "already_done": already_done,
            "message": message,
            "raw_message": raw_msg,
            "status_code": info["status_code"],
        }

    # 1. Подогревы (отправка и сбор)
    if "подогрев" in low or "podogrev" in hint:
        if "отправ" in low or "send" in hint:
            return _make("already_done", "Подогревы уже отправлены сегодня", already_done=True)
        if "нет" in low or "пуст" in low:
            return _make("already_done", "Новых подогревов пока нет", already_done=True)
        return _make("already_done", "Все подогревы уже собраны", already_done=True)

    # 2. Борода / бритье
    if "побрит" in low or "бород" in low or "beard" in hint:
        if "не отросл" in low:
            return _make("cooldown", "Борода еще не отросла", already_done=True)
        return _make("already_done", "Персонаж уже побрит", already_done=True)

    # 3. Туалетная бумага
    if "туалет" in low or "бумаг" in low or "toilet" in hint:
        return _make("already_done", "Туалетная бумага уже собрана сегодня", already_done=True)

    # 4. Бизнесы (сбор прибыли)
    if "прибыль" in low or "бизнес" in low or "business" in hint:
        if tl_ru or "копит" in low or "рано" in low or "осталось" in low:
            msg = f"Прибыль с бизнесов еще копится (осталось {tl_ru})" if tl_ru else "Прибыль с бизнесов еще копится"
            return _make("cooldown", msg)
        return _make("already_done", "Прибыль уже собрана", already_done=True)

    # 5. Календарь / ежедневный бонус
    if "календар" in low or "ежедневн" in low or "daily_bonus" in hint:
        return _make("already_done", "Ежедневный бонус уже забран сегодня", already_done=True)

    # 6. Друзья (лимит 5000 / заявка уже отправлена)
    if "5000" in low or "максимальн" in low and "друз" in low:
        return _make("limit_reached", "У игрока уже максимальное количество друзей (5000)")
    if "заявка" in low and "уже" in low:
        return _make("already_done", "Заявка уже отправлена", already_done=True)

    # 7. Бригадный бафф / сходняк
    if "не состоите в бригаде" in low or "not in guild" in low or "no guild" in low:
        return _make("not_available", "Вы не состоите в бригаде")
    if "бафф" in low and ("уже" in low or "активен" in low):
        return _make("already_done", "Бафф уже активен", already_done=True)

    # 8. Катала / Колесо / Покер / Фартовый / Зарубы
    if "бесплатн" in low and "попыт" in low:
        return _make("already_done", "Бесплатная суточная попытка уже использована", already_done=True)
    if "переворот" in low:
        return _make("limit_reached", "Превышено количество переворотов")
    if "забер" in low and "наград" in low:
        if "босс" in low or "boss" in hint or "combo" in hint:
            return _make("pending_reward", "Сначала заберите награду за прошлого босса")
        return _make("pending_reward", "Сначала заберите награду за прошлую игру")

    # 9. Таланты
    if "талант" in low or "talent" in hint:
        return _make(
            "not_available",
            "Талант сейчас невозможно прокачать (не хватает ресурсов или достигнут предел)",
        )

    # 10. Боссы / комбо / ходки
    if "другим боссом" in low or "бой уже идет" in low:
        return _make("battle_already_active", "Бой уже идет с другим боссом")
    if "ключ" in low and ("не хват" in low or "недостаточ" in low):
        return _make("insufficient_resources", "Не хватает ключей")
    if "лимит побед" in low:
        return _make("limit_reached", "Достигнут суточный лимит побед")
    if "энерг" in low and ("не хват" in low or "недостаточ" in low):
        return _make("insufficient_resources", "Недостаточно энергии для ходки")
    if ("наград" in low and "уже забран" in low) or "already claimed" in low:
        return _make("already_done", "Награда уже забрана", already_done=True)
    if "перезаряд" in low or "кулдаун" in low or "cooldown" in low:
        msg = f"Удар на перезарядке (осталось {tl_hms})" if tl_hms else "Действие на перезарядке"
        return _make("cooldown", msg)

    # 11. Общие рутинные лимиты
    if "лимит" in low or "limit" in low:
        return _make("limit_reached", "Дневной лимит для этого действия уже выполнен", already_done=True)
    if "уже " in low:
        clean_msg = re.sub(r"\s+", " ", raw_msg).rstrip(".")
        return _make("already_done", clean_msg or "Действие уже выполнено", already_done=True)
    if "не хват" in low or "недостаточ" in low:
        return _make("insufficient_resources", raw_msg or "Недостаточно ресурсов")

    return _make(
        "business_rejected",
        raw_msg or "Действие сейчас недоступно",
    )
