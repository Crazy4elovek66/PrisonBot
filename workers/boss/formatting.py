import html
from typing import Any, Dict, List, Optional, Tuple

from client.api.boss import FALLBACK_BOSSES, _load_bosses_catalog
from core.drop_parser import DropParser


def format_boss_outcome_telegram_message(
    victories: List[Dict[str, Any]],
    defeats: List[Dict[str, Any]],
    default_hits: int = 0,
) -> str:
    """Формирует HTML-безопасное сообщение Telegram об итогах побед и поражений."""
    lines: List[str] = []
    for vic in victories or []:
        m_str = DropParser.format_boss_mode(vic.get("mode"))
        raw_boss = str(vic.get("boss_name") or "Босс")
        title_str = html.escape(f"{raw_boss} ({m_str})" if m_str else raw_boss, quote=False)
        lines.append(f"👊 <b>Победа над боссом: {title_str}</b>")
        v_drops = vic.get("drops") or []
        reward_summary = DropParser.format_boss_rewards_inline(vic, include_drops=False)
        if reward_summary:
            lines.append(f"🔥 Награды: {html.escape(reward_summary, quote=False)}")
        elif not v_drops:
            lines.append("🔥 Награды: нет данных от сервера")
        cloth_drops = [
            html.escape(str(d.get("display_name") or d.get("title") or d.get("name") or ""), quote=False).replace("—", "-")
            for d in v_drops
            if str(d.get("kind") or "").lower() in ("clothing", "clothing_set", "complect")
        ]
        tattoo_drops = [
            html.escape(str(d.get("display_name") or d.get("title") or d.get("name") or ""), quote=False).replace("—", "-")
            for d in v_drops
            if str(d.get("kind") or "").lower() in ("tattoo", "tattoo_set")
        ]
        room_drops = [
            html.escape(str(d.get("title") or d.get("name") or ""), quote=False).replace("—", "-")
            for d in v_drops
            if str(d.get("kind") or "").lower() in ("room", "camera")
        ]
        gear_drops = [
            html.escape(
                DropParser.clean_stashed_gear_name(d.get("item_name") or d.get("name") or d.get("title") or "") or "Предмет",
                quote=False,
            ).replace("—", "-")
            for d in v_drops
            if str(d.get("kind") or "").lower() == "stashed_gear"
        ]
        if cloth_drops:
            lines.append(f"👕 Шмот комплекта: {', '.join(x for x in cloth_drops if x)}")
        if tattoo_drops:
            lines.append(f"🧩 Наколки: {', '.join(x for x in tattoo_drops if x)}")
        if room_drops:
            lines.append(f"🏠 Хата: {', '.join(x for x in room_drops if x)}")
        if gear_drops:
            lines.append(f"🎒 Заныканный шмот: {', '.join(x for x in gear_drops if x)}")
        dur_sec = vic.get("duration_sec")
        dur_fmt = str(vic.get("duration_formatted") or "").strip()
        if dur_fmt and dur_fmt != "00:00:00" and (dur_sec is None or int(dur_sec or 0) > 0):
            lines.append(f"⏱️ Бой продлился: {html.escape(dur_fmt, quote=False)}")

    for df in defeats or []:
        m_str = DropParser.format_boss_mode(df.get("mode"))
        raw_boss = str(df.get("boss_name") or "Босс")
        title_str = html.escape(f"{raw_boss} ({m_str})" if m_str else raw_boss, quote=False)
        lines.append(f"💀 <b>Поражение от босса: {title_str}</b>")
        reason = html.escape(str(df.get("reason") or "Время боя вышло, босс не повержен"), quote=False)
        lines.append(f"⏱ {reason}")
        d_rem = df.get("remaining_hp")
        d_max = df.get("max_hp")
        if df.get("hp_known") and d_rem and d_max and int(d_rem) > 0 and int(d_max) > 1:
            pct_str = DropParser.format_hp_percent(int(d_rem), int(d_max))
            lines.append(
                f"❤️ Осталось HP: <b>{DropParser.format_space_num(int(d_rem))} / "
                f"{DropParser.format_space_num(int(d_max))} ({html.escape(pct_str, quote=False)})</b>"
            )
        elif d_max and int(d_max) > 1:
            lines.append(f"❤️ Осталось HP: <b>нет данных</b> (из {DropParser.format_space_num(int(d_max))})")
        else:
            lines.append("❤️ Осталось HP: <b>нет данных</b>")
        if df.get("personal_damage") and int(df["personal_damage"]) > 0:
            lines.append(f"⚔️ Личный урон: <b>{DropParser.format_space_num(int(df['personal_damage']))}</b>")
        hits_cnt = df.get("melee_hits") if df.get("melee_hits") is not None else default_hits
        lines.append(f"⚔️ Нанесено рукопашных ударов: <b>{hits_cnt}</b>")

    completed_entries: List[Dict[str, Any]] = []
    seen_completed: set = set()
    for vic in victories or []:
        raw_cs = list(vic.get("completed_sets") or [])
        if not raw_cs:
            for d in vic.get("drops") or []:
                if isinstance(d, dict) and d.get("set_completed") is True:
                    raw_cs.append({
                        "set_id": d.get("set_id") or d.get("setId") or d.get("set_name") or d.get("setName"),
                        "set_name": d.get("set_name") or d.get("setName") or d.get("title") or "Комплект",
                        "owned_count": d.get("owned_count") or d.get("setOwnedCount"),
                        "total_parts": d.get("total_parts") or d.get("setTotalCount"),
                        "bonus_text": d.get("set_bonus_text") or "",
                        "kind": str(d.get("kind") or "tattoo"),
                    })
        for cs in raw_cs:
            if not isinstance(cs, dict):
                continue
            dedup = (str(cs.get("kind") or ""), str(cs.get("set_id") or cs.get("set_name") or "").lower())
            if dedup in seen_completed:
                continue
            seen_completed.add(dedup)
            completed_entries.append(cs)

    if completed_entries:
        lines.append("")
        lines.append("🏆 <b>КОМПЛЕКТ СОБРАН ДО КОНЦА!</b>")
        for cs in completed_entries:
            s_name = html.escape(str(cs.get("set_name") or "Комплект"), quote=False)
            owned_c = cs.get("owned_count")
            total_c = cs.get("total_parts")
            prog = f" ({owned_c}/{total_c})" if (owned_c is not None and total_c) else (f" ({total_c}/{total_c})" if total_c else "")
            bonus = html.escape(str(cs.get("bonus_text") or "").replace("—", "-").strip(), quote=False)
            if bonus:
                lines.append(f"✨ <b>{s_name}{prog}</b> - {bonus}")
            else:
                lines.append(f"✨ <b>{s_name}{prog}</b>")

    return "\n".join(lines)


MODE_ALIASES = {
    "пацанский": "pacansky",
    "блатной": "blotnoy",
    "авторитетный": "avtoritetny",
    "воровской": "vorovskoy",
    "в одного": "odin",
    "бригадный": "brigade",
}


def _normalize_boss_mode(mode: Optional[str]) -> Optional[str]:
    if not mode:
        return None
    m = str(mode).strip().lower()
    return MODE_ALIASES.get(m, m)


def resolve_catalog_boss_max_hp(
    boss_id: Optional[int] = None,
    boss_name: Optional[str] = None,
    mode: Optional[str] = None,
    catalog: Optional[List[Dict[str, Any]]] = None,
) -> Optional[int]:
    """Возвращает эталонное max_hp босса для указанного режима из bosses_catalog.json."""
    items = catalog if catalog is not None else FALLBACK_BOSSES
    if not items:
        return None
    norm_mode = _normalize_boss_mode(mode) or "pacansky"
    norm_name = str(boss_name or "").strip().lower()
    target = None
    for b in items:
        if not isinstance(b, dict):
            continue
        if boss_id is not None and b.get("id") is not None and int(b.get("id")) == int(boss_id):
            target = b
            break
        if norm_name and str(b.get("name") or b.get("title") or "").strip().lower() == norm_name:
            target = b
            break
    if not target:
        return None
    modes = target.get("modes") if isinstance(target.get("modes"), dict) else {}
    m_obj = modes.get(norm_mode) if isinstance(modes.get(norm_mode), dict) else None
    if m_obj and m_obj.get("hp") and int(m_obj["hp"]) > 1:
        return int(m_obj["hp"])
    base_hp = target.get("baseHp") or target.get("hp")
    if base_hp and int(base_hp) > 1:
        return int(base_hp)
    return None


def resolve_defeat_boss_hp(
    *,
    server_payload: Optional[Dict[str, Any]] = None,
    battle: Optional[Dict[str, Any]] = None,
    snapshot: Optional[Dict[str, Any]] = None,
    boss_id: Optional[int] = None,
    boss_name: Optional[str] = None,
    mode: Optional[str] = None,
    catalog: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Приоритетный каскад определения (remaining_hp, max_hp, hp_percent, hp_known) при поражении от босса:
    1. Валидные ненулевые поля результата боя с сервера.
    2. Каталожное max_hp + total_damage от сервера.
    3. Последний живой снимок активного боя (память / SQLite).
    """
    def _pick_pos(sources: List[Optional[Dict[str, Any]]], keys: Tuple[str, ...], min_val: int = 1) -> Optional[int]:
        for src in sources:
            if not isinstance(src, dict):
                continue
            for k in keys:
                val = src.get(k)
                if val is not None:
                    try:
                        iv = int(val)
                        if iv >= min_val:
                            return iv
                    except (TypeError, ValueError):
                        continue
        return None

    sources = [server_payload, battle]
    server_rem = _pick_pos(sources, ("remainingHp", "remaining_hp", "currentHp", "current_hp", "hp", "health", "bossHp", "boss_hp"), min_val=1)
    server_max = _pick_pos(sources, ("maxHp", "max_hp", "maxHealth", "max_health"), min_val=2)
    total_damage = _pick_pos(sources, ("totalDamage", "total_damage", "raidDamage", "damage"), min_val=0)
    personal_damage = _pick_pos(sources, ("personalDamage", "personal_damage", "myDamage", "my_damage"), min_val=1)

    norm_mode = _normalize_boss_mode(mode)
    catalog_max = resolve_catalog_boss_max_hp(boss_id=boss_id, boss_name=boss_name, mode=mode, catalog=catalog)
    resolved_max = server_max or catalog_max

    rem_hp: Optional[int] = None
    max_hp: Optional[int] = resolved_max

    # 1. Прямые валидные данные сервера
    if server_rem is not None and resolved_max is not None and server_rem <= resolved_max:
        rem_hp = server_rem
    # 2. Расчет через каталог/max_hp + total_damage
    elif total_damage is not None and resolved_max is not None and 0 <= total_damage < resolved_max:
        calc_rem = resolved_max - total_damage
        if calc_rem > 0:
            rem_hp = calc_rem
    # 3. Последний живой снимок активного боя
    elif isinstance(snapshot, dict):
        snap_bid = snapshot.get("boss_id")
        snap_bname = str(snapshot.get("boss_name") or "").strip().lower()
        snap_mode = _normalize_boss_mode(snapshot.get("mode"))
        id_match = (boss_id is not None and snap_bid is not None and int(boss_id) == int(snap_bid))
        name_match = (bool(boss_name) and bool(snap_bname) and str(boss_name).strip().lower() == snap_bname)
        mode_match = (not norm_mode or not snap_mode or norm_mode == snap_mode)
        if (id_match or name_match or (boss_id is None and not boss_name)) and mode_match:
            snap_rem = int(snapshot.get("current_hp") or 0)
            snap_max = int(snapshot.get("max_hp") or 0)
            if snap_max <= 1 and resolved_max and resolved_max > 1:
                snap_max = resolved_max
            if snap_rem > 0 and snap_max > 1:
                if total_damage is not None and 0 <= total_damage < snap_max:
                    snap_rem = min(snap_rem, max(1, snap_max - total_damage))
                rem_hp = snap_rem
                max_hp = snap_max
                if personal_damage is None and snapshot.get("personal_damage"):
                    personal_damage = int(snapshot["personal_damage"])

    # Защитный инвариант: remaining_hp при поражении строго > 0, max_hp строго > 1
    if rem_hp is not None and rem_hp > 0 and max_hp is not None and max_hp > 1:
        hp_percent = round((rem_hp / max_hp) * 100.0, 1)
        return {
            "remaining_hp": int(rem_hp),
            "max_hp": int(max_hp),
            "hp_percent": hp_percent,
            "hp_known": True,
            "personal_damage": personal_damage,
        }

    return {
        "remaining_hp": None,
        "max_hp": int(max_hp) if (max_hp is not None and max_hp > 1) else None,
        "hp_percent": None,
        "hp_known": False,
        "personal_damage": personal_damage,
    }

