"""
Read-only Telethon-сканер и строгий парсер текстовых комбо из темы «Комбо» группы «КАПТЕРКА».
- Никогда не отправляет сообщения/реакции в чат.
- Читает только текстовые сообщения за текущие сутки по МСК (>= 00:00:00 МСК).
- Использует общую asyncio.Lock-защиту и safe_disconnect_client для SQLite-сессии.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from client.api.boss import _load_bosses_catalog
from core.config import settings
from core.db.combo_repo import (
    current_msk_date,
    purge_old_daily_combos,
    recompute_combo_consensus,
    record_combo_report,
)
from core.db.engine import get_session
from core.models import Account
from telegram.session_manager import get_telegram_client, resolve_session_file_path, safe_disconnect_client

logger = logging.getLogger(__name__)
MSK_TZ = timezone(timedelta(hours=3))

_COMBO_TELETHON_LOCK: Optional[asyncio.Lock] = None
_LAST_SEEN_STATE: Dict[str, Any] = {
    "day_msk": "",
    "last_msg_id": 0,
    "msg_fingerprints": {},
    "flood_wait_until": 0.0,
}
_LAST_SCAN_STATUS: Dict[str, Any] = {
    "chat_status": "idle",
    "scanned_messages": 0,
    "parsed_reports": 0,
    "updated_combos": 0,
    "last_scan_at": None,
}


def get_last_scan_status() -> Dict[str, Any]:
    """Возвращает последний диагностический статус сканирования чата комбо."""
    return dict(_LAST_SCAN_STATUS)


def _set_last_scan_status(payload: Dict[str, Any]) -> Dict[str, Any]:
    global _LAST_SCAN_STATUS
    out = dict(payload)
    out.setdefault("last_scan_at", datetime.now(timezone.utc).isoformat())
    _LAST_SCAN_STATUS = out
    return out


def _get_telethon_lock() -> asyncio.Lock:
    global _COMBO_TELETHON_LOCK
    if _COMBO_TELETHON_LOCK is None:
        _COMBO_TELETHON_LOCK = asyncio.Lock()
    return _COMBO_TELETHON_LOCK


def _norm_ru(text: str) -> str:
    return str(text or "").lower().replace("ё", "е").strip()


# Разговорные синонимы всех 11 боссов с комбо (включая точные id и имена)
_BOSS_ALIASES: List[Tuple[int, str, Tuple[str, ...]]] = [
    (5, "Шайба", ("шайба", "шайбу", "шайбе", "шайбы", "шайб")),
    (6, "Бурят", ("бурят", "бурята", "буряту", "буряте")),
    (21, "Бандяк", ("бандяк", "бандяка", "бандяку", "банд")),
    (8, "Хирург", ("хирург", "хирурга", "хирургу", "хир")),
    (25, "Пресс", ("пресс", "пресса", "прессу")),
    (10, "Циклоп", ("циклоп", "циклопа", "циклопу", "цикл")),
    (12, "Бес", ("бес", "беса", "бесу")),
    (13, "Паленый", ("паленый", "паленого", "паленому", "пален")),
    (15, "Борзов", ("борзов", "борзова", "борзову", "борз")),
    (16, "Дюбель", ("дюбель", "дюбеля", "дюбелю", "дюбел", "дюб")),
    (35, "Жульбаны", ("жульбаны", "жульбанов", "жульбан", "жульб")),
]

_MODE_ALIASES: List[Tuple[str, Tuple[str, ...]]] = [
    ("avtoritetny", ("авторитетный", "авторитетного", "авторитет", "авто", "авт")),
    ("blotnoy", ("блатной", "блатного", "блат", "бл")),
    ("pacansky", ("пацанский", "пацанского", "пацан", "пац", "обычный", "обычн")),
]

# Точный словарь синонимов ударов и оружия (длинные фразы идут первыми)
_HIT_SYNONYMS: List[Tuple[str, str]] = [
    ("пыром в солнышко", "punchChest"),
    ("коленом в ухо", "kneeEar"),
    ("удар в грудь", "punchChest"),
    ("тычок в глаза", "pokeEyes"),
    ("тычок в глаз", "pokeEyes"),
    ("удар в пах", "kickBalls"),
    ("по яйцам", "kickBalls"),
    ("шмальнуть из самопала", "gunshot"),
    ("пырнуть финкой", "knife"),
    ("подкинуть яда", "poison"),
    ("в солнышко", "punchChest"),
    ("в грудь", "punchChest"),
    ("в глаза", "pokeEyes"),
    ("в глаз", "pokeEyes"),
    ("в пах", "kickBalls"),
    ("в ухо", "kneeEar"),
    ("солнышко", "punchChest"),
    ("грудь", "punchChest"),
    ("пыром", "punchChest"),
    ("пыр", "punchChest"),
    ("яйца", "kickBalls"),
    ("яйцо", "kickBalls"),
    ("пах", "kickBalls"),
    ("вилкой", "pokeEyes"),
    ("вилка", "pokeEyes"),
    ("пальцами", "pokeEyes"),
    ("глаза", "pokeEyes"),
    ("глаз", "pokeEyes"),
    ("коленом", "kneeEar"),
    ("колено", "kneeEar"),
    ("уши", "kneeEar"),
    ("ухо", "kneeEar"),
    ("отравой", "poison"),
    ("отрава", "poison"),
    ("ядом", "poison"),
    ("ядик", "poison"),
    ("яд", "poison"),
    ("самопалом", "gunshot"),
    ("самапалом", "gunshot"),
    ("самопал", "gunshot"),
    ("самапал", "gunshot"),
    ("самоп", "gunshot"),
    ("пистолет", "gunshot"),
    ("шмальнуть", "gunshot"),
    ("выстрел", "gunshot"),
    ("ствол", "gunshot"),
    ("сам", "gunshot"),
    ("финкой", "knife"),
    ("финка", "knife"),
    ("финк", "knife"),
    ("ножом", "knife"),
    ("нож", "knife"),
    ("пером", "knife"),
    ("перо", "knife"),
]

_HIT_MAP: Dict[str, str] = {k: v for k, v in _HIT_SYNONYMS}
_EMOJI_KEYCAP_RE = re.compile(r"(\d)\ufe0f?\u20e3")
_NUMBERED_LINE_RE = re.compile(r"^\s*(\d{1,2})\s*(?:[.)\-:]|\s)\s*(.+?)\s*$")
_BULLET_LINE_RE = re.compile(r"^\s*[-*•]\s*(.+?)\s*$")


def _extract_boss_and_mode(text: str) -> Tuple[Optional[Tuple[int, str]], Optional[str]]:
    norm = _norm_ru(text)
    found_boss: Optional[Tuple[int, str]] = None
    for bid, bname, aliases in _BOSS_ALIASES:
        for al in aliases:
            if re.search(rf"(?<![а-яa-z0-9]){re.escape(al)}(?![а-яa-z0-9])", norm):
                found_boss = (bid, bname)
                break
        if found_boss:
            break

    found_mode: Optional[str] = None
    for m_key, aliases in _MODE_ALIASES:
        for al in aliases:
            if re.search(rf"(?<![а-яa-z0-9]){re.escape(al)}(?![а-яa-z0-9])", norm):
                found_mode = m_key
                break
        if found_mode:
            break

    return found_boss, found_mode


def _resolve_hit_token(raw_step: str) -> Optional[str]:
    cleaned = _norm_ru(raw_step)
    cleaned = re.sub(r"^[^\wа-яё]+|[^\wа-яё]+$", "", cleaned).strip()
    cleaned = re.sub(r"[.,;!()\[\]{}]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return None
    if cleaned in _HIT_MAP:
        return _HIT_MAP[cleaned]
    for syn, code in _HIT_SYNONYMS:
        if cleaned == syn or re.match(rf"^{re.escape(syn)}(?:\s|$)", cleaned):
            rest = cleaned[len(syn):].strip()
            if not rest:
                return code
    return None


def _parse_steps_from_lines(lines: List[str]) -> Tuple[Optional[List[str]], Optional[str], int]:
    """
    Парсит список шагов из строк сообщения со строгой проверкой нумерации и целостности.
    Возвращает (steps_or_none, reject_reason, first_list_idx).
    При встрече подписи/подвала после >= 5 валидных шагов завершает чтение списка.
    """
    steps: List[str] = []
    expected_num: Optional[int] = None
    in_list = False
    first_list_idx = len(lines)

    for idx, line in enumerate(lines):
        s = _EMOJI_KEYCAP_RE.sub(r"\1.", line.replace("\u00a0", " ").replace("\t", " ").strip())
        if not s:
            continue
        m_num = _NUMBERED_LINE_RE.match(s)
        if m_num:
            num = int(m_num.group(1))
            body = m_num.group(2)
            code = _resolve_hit_token(body)
            if expected_num is None:
                if num != 1:
                    if not code:
                        # Заголовок или дата с цифрой до начала списка (например, '2. Хирург авто' или '14.12 ...')
                        continue
                    return None, "broken_numbering", first_list_idx
                expected_num = 2
                first_list_idx = idx
            else:
                if not code:
                    if in_list and len(steps) >= 5:
                        break
                    return None, "unknown_step", first_list_idx
                # Допускаем мелкие опечатки человека (повтор номера или пропуск 1-2 чисел), если строка - валидный удар
                if num == expected_num:
                    expected_num += 1
                elif (expected_num - 1) <= num <= (expected_num + 2):
                    expected_num = num + 1
                else:
                    return None, "broken_numbering", first_list_idx
            in_list = True
            if not code:
                return None, "unknown_step", first_list_idx
            steps.append(code)
            continue

        m_bul = _BULLET_LINE_RE.match(s)
        if m_bul:
            if not in_list:
                first_list_idx = idx
            in_list = True
            code = _resolve_hit_token(m_bul.group(1))
            if not code:
                return None, "unknown_step", first_list_idx
            steps.append(code)
            continue

        code = _resolve_hit_token(s)
        if code:
            if not in_list:
                first_list_idx = idx
            in_list = True
            steps.append(code)
            continue

        # После начала списка встретилась ненумерованная строка (подвал/подпись автора):
        # если уже собрано >= 5 шагов, завершаем чтение списка и игнорируем подвал.
        if in_list:
            if len(steps) >= 5:
                break
            return None, "too_short", first_list_idx

    if len(steps) < 5:
        return None, "too_short", first_list_idx
    return steps, None, first_list_idx


def _parse_inline_steps(text: str) -> Optional[List[str]]:
    """Парсит строчный список через запятую/точку с запятой/пробел (если >= 5 шагов)."""
    # Убираем заголовок до двоеточия или перевода строки
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        candidate = ln.split(":", 1)[-1].strip() if ":" in ln else ln
        tokens = [t.strip() for t in re.split(r"[,;/]+", candidate) if t.strip()]
        if len(tokens) < 5:
            # Пробуем разбить по пробелам только если строка без русских заголовков
            words = [w.strip() for w in candidate.split() if w.strip()]
            if len(words) >= 5:
                tokens = words
        if len(tokens) >= 5:
            parsed: List[str] = []
            valid = True
            for tok in tokens:
                tok_clean = re.sub(r"^\d+[.)\-:]\s*", "", tok)
                code = _resolve_hit_token(tok_clean)
                if not code:
                    valid = False
                    break
                parsed.append(code)
            if valid and len(parsed) >= 5:
                return parsed
    return None


def _split_inline_numbered_lines(raw: str) -> List[str]:
    """Разбивает строчные списки вида 'Босс авто 1. Удар в пах 2. Тычок в глаза ... 12.' на отдельные строки."""
    expanded = re.sub(r"(?<!\d)(\d{1,2}\s*[.)\-:])", r"\n\1", raw)
    out = [ln.strip() for ln in expanded.splitlines() if ln.strip()]
    # Убираем висячий пустой номер в конце вроде '12.'
    while out and re.fullmatch(r"\d{1,2}\s*[.)\-:]?", out[-1]):
        out.pop()
    return out


def parse_combo_message_with_reason(
    text: Optional[str],
    *,
    reply_text: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Парсит текстовое сообщение с комбо и возвращает (результат_или_None, причина_отклонения_или_None).
    """
    if not text or not isinstance(text, str):
        return None, "empty"
    raw = text.replace("\u00a0", " ").replace("\t", " ").strip()
    if not raw:
        return None, "empty"

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if "?" in raw and len(lines) <= 2:
        return None, "question"

    steps, reject_reason, first_list_idx = _parse_steps_from_lines(lines)
    if not steps and len(re.findall(r"(?<!\d)\d{1,2}\s*[.)\-:]", raw)) >= 5:
        split_lines = _split_inline_numbered_lines(raw)
        if len(split_lines) >= 5:
            s_steps, s_reason, s_idx = _parse_steps_from_lines(split_lines)
            if s_steps and len(s_steps) >= 5:
                lines = split_lines
                steps, reject_reason, first_list_idx = s_steps, s_reason, s_idx
    if not steps and reject_reason not in ("broken_numbering", "unknown_step"):
        inline_steps = _parse_inline_steps(raw)
        if inline_steps:
            steps = inline_steps
            reject_reason = None
    if not steps or len(steps) < 5:
        return None, reject_reason or "too_short"

    header_text = "\n".join(lines[:first_list_idx]) if first_list_idx > 0 else raw
    boss_info, mode = _extract_boss_and_mode(header_text)
    if not boss_info or not mode:
        f_boss, f_mode = _extract_boss_and_mode(raw)
        if not boss_info:
            boss_info = f_boss
        if not mode:
            mode = f_mode
    if (not boss_info or not mode) and reply_text:
        r_boss, r_mode = _extract_boss_and_mode(reply_text)
        if not boss_info:
            boss_info = r_boss
        if not mode:
            mode = r_mode

    if not boss_info or not mode:
        return None, "no_boss_or_mode"

    boss_id, boss_name = boss_info
    catalog = _load_bosses_catalog()
    b_meta = next((b for b in catalog if int(b.get("id") or 0) == int(boss_id)), None)
    if b_meta:
        expected_len = int((((b_meta.get("combos") or {}).get(mode) or {}).get("length")) or 0)
        if expected_len > 0:
            min_len = max(5, expected_len - 2)
            max_len = expected_len + 2
            if not (min_len <= len(steps) <= max_len):
                return None, "length_mismatch"

    return {
        "boss_id": int(boss_id),
        "boss_name": boss_name,
        "combo_mode": mode,
        "sequence": steps,
    }, None


def _split_combo_blocks(lines: List[str]) -> List[List[str]]:
    """Разбивает многокомбо-сообщение на отдельные блоки (по новому заголовку босса/режима или повторному '1.')."""
    blocks: List[List[str]] = []
    cur: List[str] = []
    cur_has_steps = False
    for ln in lines:
        s = ln.replace("\u00a0", " ").replace("\t", " ").strip()
        if not s:
            continue
        m_num = _NUMBERED_LINE_RE.match(s)
        is_step_one = bool(m_num and int(m_num.group(1)) == 1)
        is_hit = bool(m_num or _BULLET_LINE_RE.match(s) or _resolve_hit_token(s))
        b_info, m_info = _extract_boss_and_mode(s) if not is_hit else (None, None)
        if cur_has_steps and (is_step_one or b_info is not None or m_info is not None):
            blocks.append(cur)
            cur = []
            cur_has_steps = False
        cur.append(s)
        if is_hit:
            cur_has_steps = True
    if cur:
        blocks.append(cur)
    return blocks


def parse_combo_messages_with_reason(
    text: Optional[str],
    *,
    reply_text: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    Парсит текстовое сообщение (включая посты с несколькими комбо) и возвращает
    (список распознанных комбо, причина_отклонения_если_пусто).
    """
    if not text or not isinstance(text, str):
        return [], "empty"
    raw = text.replace("\u00a0", " ").replace("\t", " ").strip()
    if not raw:
        return [], "empty"

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if "?" in raw and len(lines) <= 2:
        return [], "question"

    blocks = _split_combo_blocks(lines)
    if len(blocks) <= 1:
        single, reason = parse_combo_message_with_reason(text, reply_text=reply_text)
        return ([single], None) if single else ([], reason)

    results: List[Dict[str, Any]] = []
    last_reason: Optional[str] = None
    shared_boss, shared_mode = _extract_boss_and_mode(raw)
    if (not shared_boss or not shared_mode) and reply_text:
        r_boss, r_mode = _extract_boss_and_mode(reply_text)
        shared_boss = shared_boss or r_boss
        shared_mode = shared_mode or r_mode

    for blk in blocks:
        blk_text = "\n".join(blk)
        parsed, reason = parse_combo_message_with_reason(blk_text, reply_text=reply_text)
        if parsed:
            results.append(parsed)
        else:
            last_reason = reason
            if reason == "no_boss_or_mode" and shared_boss and shared_mode:
                steps, _, _ = _parse_steps_from_lines(blk)
                if steps and len(steps) >= 5:
                    results.append({
                        "boss_id": int(shared_boss[0]),
                        "boss_name": shared_boss[1],
                        "combo_mode": shared_mode,
                        "sequence": steps,
                    })

    if not results:
        single, reason = parse_combo_message_with_reason(text, reply_text=reply_text)
        return ([single], None) if single else ([], reason or last_reason)
    return results, None


def parse_combo_message_text(
    text: Optional[str],
    *,
    reply_text: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Парсит текстовое сообщение с комбо.
    Возвращает {"boss_id", "boss_name", "combo_mode", "sequence"} или None.
    """
    parsed, _ = parse_combo_message_with_reason(text, reply_text=reply_text)
    return parsed


_PROJECT_ROOT = Path(__file__).resolve().parents[1]


async def _get_account1_session_record(engine: AsyncEngine) -> Tuple[Optional[str], Optional[str]]:
    """Читает (session_name, tg_session_string) для аккаунта #1 из БД."""
    try:
        async with get_session(engine) as session:
            acc = (await session.execute(select(Account).where(Account.id == 1))).scalar_one_or_none()
            if acc is not None:
                sname = str(getattr(acc, "session_name", "") or "").strip() or None
                sstr = str(getattr(acc, "tg_session_string", "") or "").strip() or None
                return sname, sstr
    except Exception as exc:
        logger.debug("[COMBO_CHAT] Не удалось получить данные сессии аккаунта #1: %s", exc)
    return None, None


async def _resolve_account1_session_path(
    engine: AsyncEngine,
    checked_paths: Optional[List[str]] = None,
) -> str:
    """Ищет реальный файл Telethon-сессии аккаунта #1 с учетом .session, BASE_DIR и storage/sessions/."""
    db_session_name, _ = await _get_account1_session_record(engine)
    candidates: List[str] = []
    if db_session_name:
        candidates.append(db_session_name)

    for attr_name in ("TG_SESSION_PATH", "TELEGRAM_SESSION_NAME"):
        val = str(getattr(settings, attr_name, "") or "").strip()
        if val and val not in candidates:
            candidates.append(val)

    for fallback in (
        "storage/sessions/acc_1",
        "storage/sessions/user_1",
        "storage/user_session",
        "storage/session",
    ):
        if fallback not in candidates:
            candidates.append(fallback)

    for cand in candidates:
        resolved = resolve_session_file_path(cand, base_dir=_PROJECT_ROOT, checked_paths=checked_paths)
        if resolved is not None:
            return str(resolved)

    return str(getattr(settings, "TG_SESSION_PATH", "storage/user_session") or "storage/user_session")


async def _get_candidate_session_records(engine: AsyncEngine) -> List[Tuple[int, Optional[str], Optional[str]]]:
    """Возвращает упорядоченный список (account_id, session_name, tg_session_string): сначала #1, затем superadmin и остальные активные."""
    out: List[Tuple[int, Optional[str], Optional[str]]] = []
    try:
        sname1, sstr1 = await _get_account1_session_record(engine)
        if sname1 or sstr1:
            out.append((1, sname1, sstr1))
    except Exception:
        pass
    try:
        async with get_session(engine) as session:
            rows = (
                await session.execute(
                    select(Account).order_by(Account.id.asc())
                )
            ).scalars().all()
            admins = [a for a in rows if int(a.id) != 1 and getattr(a, "role", None) == "superadmin" and getattr(a, "status", "active") == "active"]
            others = [a for a in rows if int(a.id) != 1 and getattr(a, "role", None) != "superadmin" and getattr(a, "status", "active") == "active"]
            for acc in admins + others:
                sname = str(getattr(acc, "session_name", "") or "").strip() or None
                sstr = str(getattr(acc, "tg_session_string", "") or "").strip() or None
                if sname or sstr:
                    out.append((int(acc.id), sname, sstr))
    except Exception as exc:
        logger.debug("[COMBO_CHAT] Не удалось получить список сессий из БД: %s", exc)
    return out


def _extract_msg_text(msg: Any) -> str:
    """Безопасно извлекает текст или подпись к медиа из Telethon-сообщения."""
    for attr in ("message", "raw_text", "text"):
        val = getattr(msg, attr, None)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def _msg_fingerprint(msg: Any, text: str) -> str:
    """Строит отпечаток (edit_date + хэш текста) для детекции редактирования без лишних записей в БД."""
    ed = getattr(msg, "edit_date", None)
    ed_str = ed.isoformat() if isinstance(ed, datetime) else str(ed or "")
    txt_hash = hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]
    return f"{ed_str}:{txt_hash}"


def _msg_msk_dt(msg_date: Optional[datetime]) -> Optional[datetime]:
    if msg_date is None:
        return None
    if msg_date.tzinfo is None:
        return msg_date.replace(tzinfo=timezone.utc).astimezone(MSK_TZ)
    return msg_date.astimezone(MSK_TZ)


async def _resolve_chat_entity(client: Any, chat_id: int) -> Any:
    """Надежно резолвит сущность приватного чата/супергруппы с прогревом get_dialogs() при промахе кэша."""
    try:
        return await client.get_entity(chat_id)
    except (ValueError, LookupError) as exc:
        logger.info(
            "[COMBO_CHAT] Сущность chat_id=%s отсутствует в кэше (%s), прогреваем get_dialogs(limit=300)",
            chat_id,
            exc,
        )

    dialogs = await client.get_dialogs(limit=300)
    for dlg in dialogs or []:
        dlg_id = getattr(dlg, "id", None)
        if dlg_id is not None and int(dlg_id) == int(chat_id):
            return getattr(dlg, "entity", None) or dlg

    try:
        return await client.get_entity(chat_id)
    except (ValueError, LookupError):
        return None


async def scan_combo_chat_today(
    engine: Optional[AsyncEngine],
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """
    Безопасно (read-only) сканирует тему «Комбо» в «КАПТЕРКЕ» через Telethon-сессию аккаунта #1
    за текущие сутки по МСК (>= 00:00:00 МСК) и обновляет кворум в daily_boss_combos.
    """
    if engine is None:
        return _set_last_scan_status({
            "success": False,
            "skipped": True,
            "chat_status": "error",
            "reason": "db_engine_unavailable",
            "scanned_messages": 0,
            "parsed_reports": 0,
            "updated_combos": 0,
        })
    if not getattr(settings, "COMBO_CHAT_ENABLED", True):
        return _set_last_scan_status({
            "success": True,
            "skipped": True,
            "chat_status": "disabled",
            "reason": "disabled",
            "scanned_messages": 0,
            "parsed_reports": 0,
            "updated_combos": 0,
        })

    now_msk = datetime.now(MSK_TZ)
    today_msk = now_msk.strftime("%Y-%m-%d")
    today_start_msk = now_msk.replace(hour=0, minute=0, second=0, microsecond=0)

    if _LAST_SEEN_STATE["day_msk"] != today_msk:
        _LAST_SEEN_STATE["day_msk"] = today_msk
        _LAST_SEEN_STATE["last_msg_id"] = 0
        _LAST_SEEN_STATE["msg_fingerprints"] = {}
        _LAST_SEEN_STATE["flood_wait_until"] = 0.0

    if not force and float(_LAST_SEEN_STATE.get("flood_wait_until") or 0.0) > time.monotonic():
        return _set_last_scan_status({
            "success": False,
            "skipped": True,
            "chat_status": "flood_wait",
            "reason": "flood_wait_cooldown",
            "scanned_messages": 0,
            "parsed_reports": 0,
            "updated_combos": 0,
        })

    await purge_old_daily_combos(engine, today_msk=today_msk)

    checked_paths: List[str] = []
    candidates_spec: List[Tuple[int, Optional[str], str]] = []
    db_cands = await _get_candidate_session_records(engine)
    for acc_id, sname, sstr in db_cands:
        if sstr:
            candidates_spec.append((acc_id, sstr, ""))
        elif sname:
            rf = resolve_session_file_path(sname, base_dir=_PROJECT_ROOT, checked_paths=checked_paths)
            if rf is not None:
                candidates_spec.append((acc_id, None, str(rf)))

    if not candidates_spec:
        try:
            raw_session_path = await _resolve_account1_session_path(engine, checked_paths=checked_paths)
        except TypeError:
            raw_session_path = await _resolve_account1_session_path(engine)
        resolved_file = resolve_session_file_path(raw_session_path, base_dir=_PROJECT_ROOT, checked_paths=checked_paths)
        if resolved_file is None:
            logger.warning(
                "[COMBO_CHAT] Файл сессии не найден (raw=%s). Проверенные пути: %s",
                raw_session_path,
                ", ".join(checked_paths) if checked_paths else raw_session_path,
            )
            return _set_last_scan_status({
                "success": False,
                "skipped": True,
                "chat_status": "no_session",
                "reason": "session_file_missing",
                "scanned_messages": 0,
                "parsed_reports": 0,
                "updated_combos": 0,
            })
        candidates_spec.append((1, None, str(resolved_file)))

    session_acc_id, session_string, session_path = candidates_spec[0]

    catalog = _load_bosses_catalog()
    boss_by_id = {int(b.get("id") or 0): b for b in catalog if b.get("id") is not None}

    lock = _get_telethon_lock()
    if lock.locked() and not force:
        return {
            "success": True,
            "skipped": True,
            "chat_status": "scan_in_progress",
            "reason": "scan_in_progress",
            "scanned_messages": 0,
            "parsed_reports": 0,
            "updated_combos": 0,
        }

    scanned_count = 0
    parsed_count = 0
    updated_combos = 0
    client = None

    async with lock:
        try:
            authorized_client = None
            for cand_acc_id, cand_sstr, cand_spath in candidates_spec:
                cand_cli = (
                    get_telegram_client(session_string=cand_sstr)
                    if cand_sstr
                    else get_telegram_client(cand_spath)
                )
                try:
                    is_conn = cand_cli.is_connected() if hasattr(cand_cli, "is_connected") else False
                    if not is_conn:
                        await cand_cli.connect()
                    if await cand_cli.is_user_authorized():
                        authorized_client = cand_cli
                        session_acc_id, session_string, session_path = cand_acc_id, cand_sstr, cand_spath
                        break
                    await safe_disconnect_client(cand_cli, cand_spath)
                except Exception as conn_err:
                    logger.debug("[COMBO_CHAT] Сессия account_id=%s недоступна: %s", cand_acc_id, conn_err)
                    await safe_disconnect_client(cand_cli, cand_spath)

            if authorized_client is None:
                logger.warning("[COMBO_CHAT] Нет авторизованной Telethon-сессии для сканирования комбо")
                return _set_last_scan_status({
                    "success": False,
                    "skipped": True,
                    "chat_status": "no_session",
                    "reason": "not_authorized",
                    "scanned_messages": 0,
                    "parsed_reports": 0,
                    "updated_combos": 0,
                })
            client = authorized_client

            chat_id = int(getattr(settings, "COMBO_CHAT_ID", -1002781727919))
            topic_id = int(getattr(settings, "COMBO_TOPIC_ID", 29540))
            limit = int(getattr(settings, "COMBO_SCAN_LIMIT", 120))

            entity = await _resolve_chat_entity(client, chat_id)
            if entity is None:
                logger.warning("[COMBO_CHAT] Чат chat_id=%s не найден даже после get_dialogs()", chat_id)
                return _set_last_scan_status({
                    "success": False,
                    "skipped": True,
                    "chat_status": "entity_not_found",
                    "reason": "entity_not_found",
                    "scanned_messages": 0,
                    "parsed_reports": 0,
                    "updated_combos": 0,
                })

            # Гибридное чтение: читаем все сообщения за текущие сутки МСК (в пределах limit),
            # чтобы не пропускать отредактированные посты (msg_id <= last_msg_id с новым edit_date/текстом).
            today_msgs: List[Any] = []
            async for msg in client.iter_messages(entity, reply_to=topic_id, limit=limit):
                m_dt = _msg_msk_dt(getattr(msg, "date", None))
                if m_dt is not None and m_dt < today_start_msk:
                    break
                today_msgs.append(msg)

            fp_map = _LAST_SEEN_STATE.setdefault("msg_fingerprints", {})
            raw_msgs: List[Any] = []
            for msg in today_msgs:
                mid = int(msg.id)
                m_text = _extract_msg_text(msg)
                fp = _msg_fingerprint(msg, m_text)
                if not force and _LAST_SEEN_STATE["last_msg_id"] and mid <= int(_LAST_SEEN_STATE["last_msg_id"]):
                    if fp_map.get(mid) == fp:
                        continue
                fp_map[mid] = fp
                raw_msgs.append(msg)

            scanned_count = len(raw_msgs)
            if today_msgs:
                max_id = max(int(m.id) for m in today_msgs)
                if max_id > int(_LAST_SEEN_STATE["last_msg_id"]):
                    _LAST_SEEN_STATE["last_msg_id"] = max_id

            msg_by_id = {int(m.id): m for m in today_msgs}
            # Обрабатываем от старых к новым, чтобы консенсус и latest_ts вычислялись хронологически
            for msg in reversed(raw_msgs):
                text = _extract_msg_text(msg)
                if not text:
                    continue
                reply_text = None
                rep_id = getattr(msg, "reply_to_msg_id", None)
                if rep_id and int(rep_id) != topic_id:
                    parent = msg_by_id.get(int(rep_id))
                    if parent is not None:
                        reply_text = _extract_msg_text(parent) or None
                    else:
                        try:
                            p_msg = await client.get_messages(entity, ids=int(rep_id))
                            p_dt = _msg_msk_dt(getattr(p_msg, "date", None)) if p_msg else None
                            if p_msg and p_dt is not None and p_dt >= today_start_msk:
                                reply_text = _extract_msg_text(p_msg) or None
                        except Exception:
                            reply_text = None

                parsed_items, reject_reason = parse_combo_messages_with_reason(text, reply_text=reply_text)
                if not parsed_items:
                    if any(ch.isdigit() for ch in text) or "\n" in text:
                        snippet = " ".join(text.split())[:100]
                        logger.info(
                            "[COMBO_CHAT] Сообщение msg_id=%s отклонено парсером: reason=%s snippet=%r",
                            getattr(msg, "id", None),
                            reject_reason,
                            snippet,
                        )
                    continue

                sender_id = int(getattr(msg, "sender_id", None) or 0)
                if sender_id <= 0:
                    continue
                sender_name = None
                try:
                    sender = await msg.get_sender()
                    if sender is not None:
                        sender_name = (
                            getattr(sender, "username", None)
                            or " ".join(filter(None, [getattr(sender, "first_name", None), getattr(sender, "last_name", None)]))
                            or str(sender_id)
                        )
                except Exception:
                    sender_name = str(sender_id)

                for parsed in parsed_items:
                    parsed_count += 1
                    changed = await record_combo_report(
                        engine,
                        day_msk=today_msk,
                        boss_id=parsed["boss_id"],
                        combo_mode=parsed["combo_mode"],
                        sender_id=sender_id,
                        sender_name=sender_name,
                        message_id=int(msg.id),
                        sequence=parsed["sequence"],
                        reported_at=getattr(msg, "edit_date", None) or getattr(msg, "date", None),
                    )
                    if changed:
                        b_meta = boss_by_id.get(parsed["boss_id"], {})
                        rewards = ((b_meta.get("combos") or {}).get(parsed["combo_mode"]) or {})
                        await recompute_combo_consensus(
                            engine,
                            day_msk=today_msk,
                            boss_id=parsed["boss_id"],
                            combo_mode=parsed["combo_mode"],
                            boss_name=parsed["boss_name"],
                            rewards=rewards,
                        )
                        updated_combos += 1

        except sqlite3.OperationalError as exc:
            logger.warning("[COMBO_CHAT] SQLite ошибка Telethon (%s): %s", session_path, exc)
            return _set_last_scan_status({
                "success": False,
                "skipped": True,
                "chat_status": "error",
                "reason": f"sqlite_error: {exc}",
                "session_account_id": session_acc_id,
                "scanned_messages": scanned_count,
                "parsed_reports": parsed_count,
                "updated_combos": updated_combos,
            })
        except Exception as exc:
            exc_name = type(exc).__name__
            if "FloodWait" in exc_name:
                wait_sec = min(600.0, max(5.0, float(getattr(exc, "seconds", 60) or 60)))
                _LAST_SEEN_STATE["flood_wait_until"] = time.monotonic() + wait_sec
                logger.warning("[COMBO_CHAT] Telethon FloodWait (%ss): %s", int(wait_sec), exc)
                return _set_last_scan_status({
                    "success": False,
                    "skipped": True,
                    "chat_status": "flood_wait",
                    "reason": f"flood_wait: {exc}",
                    "session_account_id": session_acc_id,
                    "scanned_messages": scanned_count,
                    "parsed_reports": parsed_count,
                    "updated_combos": updated_combos,
                })
            logger.warning("[COMBO_CHAT] Ошибка сканирования темы Комбо: %s", exc)
            return _set_last_scan_status({
                "success": False,
                "skipped": True,
                "chat_status": "error",
                "reason": str(exc),
                "session_account_id": session_acc_id,
                "scanned_messages": scanned_count,
                "parsed_reports": parsed_count,
                "updated_combos": updated_combos,
            })
        finally:
            await safe_disconnect_client(client, session_path)

    logger.info(
        "[COMBO_CHAT] Сканирование КАПТЕРКИ (acc=%s, chat_id=%s, topic_id=%s): status=ok, scanned_messages=%s, parsed_reports=%s, updated_combos=%s",
        session_acc_id,
        chat_id,
        topic_id,
        scanned_count,
        parsed_count,
        updated_combos,
    )
    return _set_last_scan_status({
        "success": True,
        "chat_status": "ok",
        "day_msk": today_msk,
        "session_account_id": session_acc_id,
        "scanned_messages": scanned_count,
        "parsed_reports": parsed_count,
        "updated_combos": updated_combos,
    })
