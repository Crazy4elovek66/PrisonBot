from typing import Any, Dict, List, Optional

from core.drops.constants import CURRENCY_LABELS, MODE_TITLES, clean_stashed_gear_name


class DropFormatterMixin:
    """Форматирование наград боссов, валют, режимов и чисел."""

    @staticmethod
    def _resolve_boss_name(payload: Dict[str, Any], boss_name: Optional[str] = None) -> str:
        if boss_name and str(boss_name).strip() and str(boss_name).strip().lower() != "босс":
            return str(boss_name).strip()
        boss_obj = payload.get("boss") if isinstance(payload.get("boss"), dict) else {}
        for cand in (
            payload.get("bossName"),
            payload.get("title"),
            boss_obj.get("name"),
            boss_obj.get("title"),
        ):
            if cand and str(cand).strip() and str(cand).strip().lower() != "босс":
                return str(cand).strip()
        bid = payload.get("bossId") or boss_obj.get("id")
        if bid is not None:
            try:
                from client.api.boss import _load_bosses_catalog, FALLBACK_BOSSES
                for item in (_load_bosses_catalog() or FALLBACK_BOSSES):
                    if str(item.get("id")) == str(bid):
                        nm = item.get("name") or item.get("title")
                        if nm:
                            return str(nm)
            except Exception:
                pass
            return f"Босс #{bid}"
        return "Босс"


    @staticmethod
    def _normalize_currency(key: str) -> Optional[str]:
        k = key.lower().strip()
        if k.startswith("reward"):
            k = k[6:].strip()
        if k in ("authority", "auth"):
            return "authority"
        if k in ("respect",):
            return "respect"
        if k in ("cigarettes", "cigs"):
            return "cigarettes"
        if k in ("sugar",):
            return "sugar"
        if k in ("rubles", "rub", "coins"):
            return "rubles"
        if k in ("paper", "toiletpaper", "toilet_paper"):
            return "paper"
        if k in ("authority", "auth", "avtoritet"):
            return "authority"
        if k in ("soap",):
            return "soap"
        if k in ("keys", "key"):
            return "keys"
        if k in ("energy",):
            return "energy"
        if k in ("biceps", "bic"):
            return "biceps"
        if k in ("intellect", "intel"):
            return "intellect"
        if k in ("rating",):
            return "rating"
        if k in ("talents", "talentpoints", "talent_points", "freepoints"):
            return "talents"
        if k in ("poison", "yad"):
            return "poison"
        if k in ("knife", "finka"):
            return "knife"
        if k in ("gunshot", "samopal", "pistol"):
            return "gunshot"
        if k in ("experience", "exp"):
            return "experience"
        if k in ("signet", "signets"):
            return "signets"
        if k in ("chips",):
            return "chips"
        if k in ("votes", "vote"):
            return "votes"
        if k in ("stew", "tushenka"):
            return "stew"
        if k in ("sprats", "sprat", "shproty"):
            return "sprats"
        if k in ("condensed_milk", "milk", "sgushenka"):
            return "condensed_milk"
        if k in ("hides", "hide", "nyachki"):
            return "hides"
        if k in ("armband_5", "armband"):
            return "armband_5"
        return None


    @staticmethod
    def format_boss_mode(mode: Optional[Any] = None, is_solo: bool = False) -> str:
        if is_solo:
            return "В одного"
        if mode is None:
            return ""
        raw = str(mode).strip()
        if not raw:
            return ""
        return MODE_TITLES.get(raw.lower(), raw)


    @staticmethod
    def format_boss_rewards_lines(parsed: Dict[str, Any]) -> List[str]:
        cur_emoji = {
            "cigarettes": "🚬",
            "authority": "🤘",
            "rubles": "💵",
            "sugar": "🍬",
            "paper": "🧻",
            "soap": "🧼",
            "keys": "🔑",
            "respect": "⭐",
            "energy": "⚡",
            "talents": "🧠",
            "poison": "☠️",
            "knife": "🔪",
            "gunshot": "🔫",
            "sprats": "🐟",
            "stew": "🥫",
            "condensed_milk": "🥛",
        }
        lines: List[str] = []
        for rw in parsed.get("rewards") or []:
            em = cur_emoji.get(rw.get("currency"), "🎁")
            lines.append(f"{em} {rw.get('label')}: +{rw.get('amount')}")
        for dr in parsed.get("drops") or []:
            kind = str(dr.get("kind") or dr.get("type") or "").lower()
            em = (
                "📦" if kind == "stash"
                else ("🎒" if kind == "stashed_gear"
                else ("🏠" if kind == "room"
                else ("👕" if kind == "clothing"
                else ("🧩" if kind in ("tattoo", "complect") else "🎁"))))
            )
            if kind == "stashed_gear":
                clean_nm = clean_stashed_gear_name(dr.get("item_name") or dr.get("name") or dr.get("title") or "") or "Предмет"
                lines.append(f"{em} Заныканный шмот: {clean_nm}")
            elif kind in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect"):
                disp = dr.get("display_name") or dr.get("title") or dr.get("name") or "Предмет"
                lines.append(f"{em} {str(disp).replace('—', '-')}")
            else:
                title = dr.get("title") or dr.get("name") or "Предмет"
                sub = dr.get("subtitle") or dr.get("set_name")
                if sub and sub.lower() not in title.lower():
                    lines.append(f"{em} {title} ({sub})")
                else:
                    lines.append(f"{em} {title}")
        return lines


    @staticmethod
    def format_boss_rewards_inline(parsed: Dict[str, Any], *, include_drops: bool = True) -> str:
        """Форматирует награды (и опционально выпавшие предметы) в одну строку для Telegram."""
        parts: List[str] = []
        for rw in parsed.get("rewards") or []:
            lbl = rw.get("label") or rw.get("name") or rw.get("currency") or "Ресурс"
            amt = rw.get("amount") or 0
            parts.append(f"{lbl} +{amt}")
        if not include_drops:
            return ", ".join(parts)
        for dr in parsed.get("drops") or []:
            kind = str(dr.get("kind") or dr.get("type") or "").lower()
            if kind == "stashed_gear":
                clean_nm = clean_stashed_gear_name(dr.get("item_name") or dr.get("name") or dr.get("title") or "") or "Предмет"
                parts.append(f"Заныканный шмот: {clean_nm}")
            elif kind in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect"):
                disp = dr.get("display_name") or dr.get("title") or dr.get("name") or "Предмет"
                parts.append(str(disp).replace("—", "-"))
            else:
                title = dr.get("title") or dr.get("name") or "Предмет"
                sub = dr.get("subtitle")
                if sub and sub.lower() not in title.lower():
                    parts.append(f"{title} ({sub})")
                else:
                    parts.append(str(title))
        return ", ".join(parts)


    @classmethod
    def format_space_num(cls, value: int) -> str:
        """Форматирует целое число с пробелами-разделителями разрядов."""
        return f"{int(value):,}".replace(",", " ")


    @classmethod
    def format_hp_percent(cls, remaining_hp: int, max_hp: int) -> str:
        """Форматирует процент оставшегося HP, не схлопывая малые остатки > 0 в 0%."""
        pct = round((remaining_hp / max_hp) * 100.0, 1)
        if pct < 0.1:
            return "<0.1%"
        if pct.is_integer():
            return f"{int(pct)}%"
        return f"{pct:.1f}%"

