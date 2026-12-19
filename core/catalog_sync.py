"""
Глобальная фоновая синхронизация каталога татуировок, одежды и камер (раз на платформу).
Обновляет storage/tattoo_clothing_cache.json атомарно через временный файл + os.replace()
и сбрасывает in-memory кэши (core/catalog_cache.py, DropParser, SetCatalogIndex).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_CACHE_PATH = _PROJECT_ROOT / "storage" / "tattoo_clothing_cache.json"

TATTOO_ZONES = range(1, 43)
CLOTHING_ZONES = range(1, 9)
DEFAULT_SYNC_INTERVAL_HOURS = 6.0


def _read_json_sync(path: Path) -> Any:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic_write_json_sync(path: Path, payload: Any, *, indent: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=indent), encoding="utf-8")
    os.replace(str(tmp_path), str(path))


def _extract_items(payload: Any, *keys: str) -> List[Dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for k in keys:
            val = payload.get(k)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        for k in ("items", "data", "results"):
            val = payload.get(k)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


class CatalogSyncService:
    """Глобальный сервис синхронизации каталога косметики и камер (singleton + asyncio.Lock)."""

    def __init__(
        self,
        cache_path: Optional[Path] = None,
        sync_interval_hours: float = DEFAULT_SYNC_INTERVAL_HOURS,
    ) -> None:
        self.cache_path = Path(cache_path) if cache_path else _DEFAULT_CACHE_PATH
        self.sync_interval_hours = max(0.5, float(sync_interval_hours or DEFAULT_SYNC_INTERVAL_HOURS))
        self._lock = asyncio.Lock()
        self.last_sync_at: Optional[str] = None
        self.last_status: str = "idle"
        self.last_error: Optional[str] = None

    def is_cache_stale(self, max_age_hours: Optional[float] = None) -> bool:
        max_age = float(max_age_hours if max_age_hours is not None else self.sync_interval_hours)
        if not self.cache_path.exists():
            return True
        try:
            age_sec = time.time() - self.cache_path.stat().st_mtime
            return age_sec >= max_age * 3600.0
        except OSError:
            return True

    @staticmethod
    def invalidate_runtime_caches() -> None:
        try:
            from core.catalog_cache import clear_catalog_cache
            clear_catalog_cache()
        except Exception as exc:
            logger.debug("clear_catalog_cache error: %s", exc)
        try:
            from core.drops import DropParser
            DropParser.invalidate_cosmetic_catalog()
        except Exception as exc:
            logger.debug("DropParser.invalidate_cosmetic_catalog error: %s", exc)
        try:
            from client.api.boss import invalidate_boss_live_overlay
            invalidate_boss_live_overlay()
        except Exception as exc:
            logger.debug("invalidate_boss_live_overlay error: %s", exc)

    @staticmethod
    def _is_http_client_alive(http_client: Optional[Any]) -> bool:
        if http_client is None:
            return False
        if getattr(http_client, "is_closed", False) is True:
            return False
        inner = getattr(http_client, "_client", None)
        if inner is not None and getattr(inner, "is_closed", False) is True:
            return False
        return True

    @classmethod
    def _iter_active_http_clients(
        cls,
        lifecycle_manager: Optional[Any] = None,
        explicit_client: Optional[Any] = None,
    ) -> Tuple[List[Tuple[Optional[int], Any]], int]:
        """
        Многоуровневый поиск живых HTTP-клиентов:
        1) явно переданный http_client;
        2) runtime_registry (приоритет account_id == 1, затем остальные);
        3) lifecycle_manager (_runtimes / runtimes, включая fallback через get_lifecycle_manager).
        Возвращает (список (account_id, client), количество проверенных рантаймов).
        """
        found: List[Tuple[Optional[int], Any]] = []
        seen_ids: set[int] = set()
        seen_runtime_ids: set[int] = set()
        checked_runtimes = 0

        if cls._is_http_client_alive(explicit_client):
            seen_ids.add(id(explicit_client))
            found.append((None, explicit_client))

        def _collect_from_runtime(rt: Any, fallback_acc_id: Optional[int] = None) -> None:
            nonlocal checked_runtimes
            if rt is None or id(rt) in seen_runtime_ids:
                return
            seen_runtime_ids.add(id(rt))
            checked_runtimes += 1
            is_paused_fn = getattr(rt, "is_paused", None)
            if callable(is_paused_fn):
                try:
                    if bool(is_paused_fn()):
                        return
                except Exception:
                    pass
            elif bool(getattr(rt, "_is_paused", False)):
                return
            acc_id = getattr(rt, "account_id", fallback_acc_id)
            acc_int = int(acc_id) if acc_id is not None else None
            for attr in ("http_client", "client"):
                hc = getattr(rt, attr, None)
                if cls._is_http_client_alive(hc) and id(hc) not in seen_ids:
                    seen_ids.add(id(hc))
                    found.append((acc_int, hc))
                    break

        try:
            from core.runtime_registry import runtime_registry, get_lifecycle_manager
            all_rts = runtime_registry.all_runtimes()
            all_rts_sorted = sorted(
                all_rts,
                key=lambda r: (0 if getattr(r, "account_id", None) == 1 else 1, int(getattr(r, "account_id", 999999) or 999999)),
            )
            for rt in all_rts_sorted:
                _collect_from_runtime(rt)
            if lifecycle_manager is None:
                lifecycle_manager = get_lifecycle_manager()
        except Exception as exc:
            logger.debug("[CATALOG_SYNC] Ошибка обхода runtime_registry: %s", exc)

        if lifecycle_manager is not None:
            for map_attr in ("_runtimes", "runtimes"):
                rt_map = getattr(lifecycle_manager, map_attr, None)
                if isinstance(rt_map, dict):
                    for k in sorted(rt_map.keys(), key=lambda x: (0 if x == 1 else 1, str(x))):
                        fallback_id = int(k) if isinstance(k, int) or (isinstance(k, str) and k.isdigit()) else None
                        _collect_from_runtime(rt_map[k], fallback_acc_id=fallback_id)

        return found, checked_runtimes

    @classmethod
    def _resolve_active_http_client_with_meta(
        cls,
        lifecycle_manager: Optional[Any] = None,
        explicit_client: Optional[Any] = None,
    ) -> Tuple[Optional[int], Optional[Any], int]:
        clients, checked = cls._iter_active_http_clients(
            lifecycle_manager=lifecycle_manager,
            explicit_client=explicit_client,
        )
        if clients:
            acc_id, client = clients[0]
            logger.info("[CATALOG_SYNC] Выбран активный HTTP-клиент (account_id=%s, проверено рантаймов=%d)", acc_id, checked)
            return acc_id, client, checked
        logger.warning("[CATALOG_SYNC] Активный HTTP-клиент не найден (no_client, проверено рантаймов=%d)", checked)
        return None, None, checked

    @classmethod
    def _resolve_active_http_client(cls, lifecycle_manager: Optional[Any] = None) -> Optional[Any]:
        _, client, _ = cls._resolve_active_http_client_with_meta(lifecycle_manager=lifecycle_manager)
        return client

    async def sync_catalog(
        self,
        *,
        fetcher: Optional[Callable[[str], Awaitable[Any]]] = None,
        http_client: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        force: bool = True,
    ) -> Dict[str, Any]:
        """
        Синхронизирует татуировки (/api/tattoo/by-zone?zone=1..42),
        одежду (/api/clothing/by-zone?zone=1..8) и камеры (/api/camera/all).
        """
        if self._lock.locked():
            return {"status": "skipped", "reason": "sync_in_progress"}

        async with self._lock:
            if not force and not self.is_cache_stale():
                return {"status": "skipped", "reason": "cache_fresh"}

            try:
                from core.server_health import server_health_monitor
                if getattr(server_health_monitor, "is_maintenance", False):
                    return {"status": "skipped", "reason": "maintenance"}
            except Exception:
                pass

            if fetcher is None:
                clients_list, _checked = self._iter_active_http_clients(
                    lifecycle_manager=lifecycle_manager,
                    explicit_client=http_client,
                )
                if not clients_list:
                    self.last_status = "no_client"
                    return {"status": "no_client", "reason": "no_active_client"}

                active_idx = [0]

                async def _http_fetch(path: str) -> Any:
                    last_err: Optional[Exception] = None
                    while active_idx[0] < len(clients_list):
                        _aid, cur_client = clients_list[active_idx[0]]
                        try:
                            resp = await cur_client.get(path)
                            sc = int(getattr(resp, "status_code", 200) or 200)
                            if sc in (401, 403) and (active_idx[0] + 1) < len(clients_list):
                                active_idx[0] += 1
                                continue
                            resp.raise_for_status()
                            return resp.json()
                        except Exception as exc:
                            last_err = exc
                            resp_obj = getattr(exc, "response", None)
                            sc_exc = int(getattr(resp_obj, "status_code", 0) or 0) if resp_obj is not None else 0
                            if sc_exc in (401, 403) and (active_idx[0] + 1) < len(clients_list):
                                active_idx[0] += 1
                                continue
                            raise
                    if last_err is not None:
                        raise last_err
                    raise RuntimeError("No active HTTP client available for catalog sync")

                fetcher = _http_fetch

            existing: Dict[str, Any] = {}
            try:
                loaded = await asyncio.to_thread(_read_json_sync, self.cache_path)
                if isinstance(loaded, dict):
                    existing = loaded
            except Exception as exc:
                logger.warning("Не удалось прочитать текущий каталог %s: %s", self.cache_path, exc)

            t_by_id: Dict[int, Dict[str, Any]] = {
                int(x["id"]): x
                for x in (existing.get("tattoos") or [])
                if isinstance(x, dict) and x.get("id") is not None
            }
            c_by_id: Dict[int, Dict[str, Any]] = {
                int(x["id"]): x
                for x in (existing.get("clothing") or [])
                if isinstance(x, dict) and x.get("id") is not None
            }
            cam_by_id: Dict[int, Dict[str, Any]] = {
                int(x["id"]): x
                for x in (existing.get("cameras") or [])
                if isinstance(x, dict) and x.get("id") is not None
            }

            added_t = 0
            added_c = 0
            added_cam = 0
            errors: List[str] = []

            for zone in TATTOO_ZONES:
                try:
                    raw = await fetcher(f"/api/tattoo/by-zone?zone={zone}")
                    for item in _extract_items(raw, "tattoos"):
                        if item.get("id") is None:
                            continue
                        tid = int(item["id"])
                        if tid not in t_by_id:
                            added_t += 1
                        t_by_id[tid] = item
                except Exception as exc:
                    errors.append(f"tattoo_z{zone}: {exc}")

            for zone in CLOTHING_ZONES:
                try:
                    raw = await fetcher(f"/api/clothing/by-zone?zone={zone}")
                    for item in _extract_items(raw, "clothing"):
                        if item.get("id") is None:
                            continue
                        cid = int(item["id"])
                        if cid not in c_by_id:
                            added_c += 1
                        c_by_id[cid] = item
                except Exception as exc:
                    errors.append(f"clothing_z{zone}: {exc}")

            try:
                raw_cams = await fetcher("/api/camera/all")
                for cam in _extract_items(raw_cams, "cameras"):
                    if cam.get("id") is None:
                        continue
                    kid = int(cam["id"])
                    if kid not in cam_by_id:
                        added_cam += 1
                    cam_by_id[kid] = cam
            except Exception as exc:
                errors.append(f"cameras: {exc}")

            if not t_by_id and not c_by_id and not cam_by_id:
                self.last_status = "error"
                self.last_error = "; ".join(errors[:5]) or "empty catalog response"
                return {"status": "error", "error": self.last_error}

            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            merged_payload: Dict[str, Any] = {
                "success": True,
                "tattoos": [t_by_id[k] for k in sorted(t_by_id)],
                "clothing": [c_by_id[k] for k in sorted(c_by_id)],
                "cameras": [cam_by_id[k] for k in sorted(cam_by_id)],
                "cachedAt": now_iso,
                "fromCache": True,
            }
            if existing.get("etag"):
                merged_payload["etag"] = existing["etag"]

            await asyncio.to_thread(_atomic_write_json_sync, self.cache_path, merged_payload)

            self.invalidate_runtime_caches()
            self.last_sync_at = now_iso
            self.last_status = "ok"
            self.last_error = "; ".join(errors[:5]) if errors else None

            logger.info(
                "[CATALOG_SYNC] Синхронизация завершена: +%d наколок (всего %d), +%d одежды (всего %d), +%d камер (всего %d), ошибок=%d",
                added_t,
                len(merged_payload["tattoos"]),
                added_c,
                len(merged_payload["clothing"]),
                added_cam,
                len(merged_payload["cameras"]),
                len(errors),
            )
            return {
                "status": "ok",
                "added_tattoos": added_t,
                "added_clothing": added_c,
                "added_cameras": added_cam,
                "total_tattoos": len(merged_payload["tattoos"]),
                "total_clothing": len(merged_payload["clothing"]),
                "total_cameras": len(merged_payload["cameras"]),
                "errors": errors,
                "cachedAt": now_iso,
            }

    async def sync_bosses_and_rewards(
        self,
        http_client: Optional[Any] = None,
        lifecycle_manager: Optional[Any] = None,
        *,
        include_news: bool = True,
        bosses_catalog_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Синхронизирует боссов, режимы, награды и новости @itheprison с атомарной записью и сбросом кэшей."""
        boss_path = Path(bosses_catalog_path) if bosses_catalog_path else (_PROJECT_ROOT / "storage" / "bosses_catalog.json")
        sources: List[str] = []
        warnings: List[str] = []
        bosses_added = 0
        bosses_updated = 0
        modes_updated = 0
        news_posts_count = 0

        existing_list: List[Dict[str, Any]] = []
        try:
            loaded = await asyncio.to_thread(_read_json_sync, boss_path)
            if isinstance(loaded, list):
                existing_list = [dict(b) for b in loaded if isinstance(b, dict) and b.get("id") is not None]
        except Exception as exc:
            warnings.append(f"bosses_catalog_read: {exc}")
            logger.warning("[CATALOG_SYNC] Ошибка чтения каталога боссов: %s", exc)
            existing_list = []
        by_id: Dict[int, Dict[str, Any]] = {int(b["id"]): b for b in existing_list}
        by_name: Dict[str, int] = {
            str(b.get("name") or "").strip().lower(): int(b["id"])
            for b in existing_list
            if str(b.get("name") or "").strip()
        }

        clients_list, checked_runtimes = self._iter_active_http_clients(
            lifecycle_manager=lifecycle_manager,
            explicit_client=http_client,
        )
        client_found = len(clients_list) > 0
        account_id_used: Optional[int] = clients_list[0][0] if clients_list else None
        client: Optional[Any] = clients_list[0][1] if clients_list else None

        if not client_found:
            warnings.append(f"no_client: не найден активный HTTP-клиент (проверено рантаймов: {checked_runtimes})")
            logger.warning("[CATALOG_SYNC] Синхронизация без активного клиента (no_client, проверено рантаймов=%d)", checked_runtimes)
        else:
            try:
                from client.api.boss import BossAPI
                live_bosses: List[Dict[str, Any]] = []
                for cand_acc_id, cand_client in clients_list:
                    b_api = BossAPI(cand_client)
                    cand_bosses = await b_api.get_all_bosses()
                    # Если клиент вернул только локальный каталог (например из-за Session in progress),
                    # пробуем следующий активный клиент, если он есть
                    if cand_bosses:
                        live_bosses = cand_bosses
                        account_id_used = cand_acc_id
                        client = cand_client
                        break
                sources.append("game_api")
                for lb in live_bosses:
                    bid = lb.get("id")
                    if bid is None:
                        continue
                    bid_int = int(bid)
                    lb_name_low = str(lb.get("name") or "").strip().lower()
                    if bid_int not in by_id and lb_name_low in by_name:
                        old_id = by_name[lb_name_low]
                        if old_id in by_id and old_id != bid_int:
                            migrated = dict(by_id.pop(old_id))
                            migrated["id"] = bid_int
                            by_id[bid_int] = migrated
                            by_name[lb_name_low] = bid_int
                    if bid_int not in by_id:
                        by_id[bid_int] = dict(lb)
                        if lb_name_low:
                            by_name[lb_name_low] = bid_int
                        bosses_added += 1
                    else:
                        cur = by_id[bid_int]
                        changed = False
                        for fk in ("baseHp", "hp", "keyLabel", "requiredKeyBossId", "requiredKeyBossName", "requiredKeysCount", "categoryId", "combos"):
                            if lb.get(fk) and lb.get(fk) != cur.get(fk):
                                cur[fk] = lb[fk]
                                changed = True
                        cur_modes = dict(cur.get("modes") or {})
                        for mk, mv in (lb.get("modes") or {}).items():
                            if not isinstance(mv, dict):
                                continue
                            if mk not in cur_modes:
                                cur_modes[mk] = dict(mv)
                                modes_updated += 1
                                changed = True
                            else:
                                cm = dict(cur_modes[mk] or {})
                                if int(mv.get("hp") or 0) > 0 and int(cm.get("hp") or 0) <= 0:
                                    cm["hp"] = mv["hp"]
                                    modes_updated += 1
                                    changed = True
                                if mv.get("currencies") and not cm.get("currencies"):
                                    cm["currencies"] = mv["currencies"]
                                    changed = True
                                if mv.get("items") and not cm.get("items"):
                                    cm["items"] = mv["items"]
                                    changed = True
                                cur_modes[mk] = cm
                        cur["modes"] = cur_modes
                        if changed:
                            bosses_updated += 1
            except Exception as exc:
                warnings.append(f"game_api: {exc}")
                logger.warning("[CATALOG_SYNC] Ошибка опроса игрового API боссов: %s", exc)

        if include_news:
            try:
                news_notes = await fetch_itheprison_patchnotes()
                if news_notes:
                    sources.append("telegram_news:@itheprison")
                    news_posts_count = len(news_notes)
                    enriched = apply_patchnotes_to_bosses(by_id, news_notes)
                    if enriched > 0:
                        bosses_updated += enriched
                        modes_updated += enriched
            except Exception as exc:
                warnings.append(f"itheprison: {exc}")
                logger.warning("[CATALOG_SYNC] Не удалось загрузить новости @itheprison: %s", exc)

        if bosses_added > 0 or bosses_updated > 0 or modes_updated > 0:
            merged_out = sorted(by_id.values(), key=lambda x: (int(x.get("categoryId") or 1), int(x["sortOrder"]) if x.get("sortOrder") is not None else 999, int(x.get("id") or 0)))
            await asyncio.to_thread(_atomic_write_json_sync, boss_path, merged_out, indent=2)

        cos_res: Dict[str, Any] = {}
        if client_found:
            try:
                cos_res = await self.sync_catalog(http_client=client, lifecycle_manager=lifecycle_manager, force=True)
                if isinstance(cos_res, dict) and cos_res.get("status") in ("error", "no_client"):
                    warnings.append(f"sync_catalog: {cos_res.get('error') or cos_res.get('reason') or cos_res.get('status')}")
            except Exception as exc:
                warnings.append(f"sync_catalog: {exc}")
                logger.warning("[CATALOG_SYNC] Ошибка синхронизации косметики: %s", exc)

        self.invalidate_runtime_caches()
        if not client_found:
            status = "no_client"
        elif warnings:
            status = "partial"
        else:
            status = "ok"

        synced_at = datetime.now(timezone.utc).isoformat()
        self.last_status = status
        self.last_sync_at = synced_at
        self.last_error = "; ".join(warnings[:5]) if warnings else None

        return {
            "success": status != "no_client" and status != "error",
            "ok": status != "no_client" and status != "error",
            "status": status,
            "client_found": client_found,
            "account_id_used": account_id_used,
            "bosses_added": bosses_added,
            "bosses_updated": bosses_updated,
            "modes_updated": modes_updated,
            "news_posts_parsed": news_posts_count,
            "added_tattoos": int(cos_res.get("added_tattoos") or 0),
            "added_clothing": int(cos_res.get("added_clothing") or 0),
            "added_cameras": int(cos_res.get("added_cameras") or 0),
            "sources": sources,
            "warnings": warnings,
            "synced_at": synced_at,
        }


def _parse_hp_number(raw_val: str) -> int:
    s = str(raw_val or "").strip().lower().replace(" ", "").replace(",", ".")
    mult = 1
    if s.endswith(("млрд", "b")):
        mult = 1_000_000_000
        s = re.sub(r"(млрд|b)$", "", s)
    elif s.endswith(("млн", "м", "m")):
        mult = 1_000_000
        s = re.sub(r"(млн|м|m)$", "", s)
    elif s.endswith(("тыс", "к", "k")):
        mult = 1_000
        s = re.sub(r"(тыс|к|k)$", "", s)
    try:
        return int(float(s) * mult)
    except ValueError:
        return 0


def parse_itheprison_posts_html(html_text: str) -> List[Dict[str, Any]]:
    """Извлекает структурированную информацию об обновлениях (боссы, режимы, HP, ссылки telegra.ph) из постов @itheprison."""
    if not html_text:
        return []
    blocks = re.findall(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', html_text, re.S)
    parsed: List[Dict[str, Any]] = []
    hp_re = re.compile(
        r"(Пацанск\w*|Блатн\w*|Авторитетн\w*|В одного)[^0-9]{0,20}([\d\s.,]+(?:\s*(?:млрд|млн|тыс|[кkКKмМmMbB]))?)",
        re.IGNORECASE,
    )
    link_re = re.compile(r'https?://(?:telegra\.ph|graph\.org)/[^\s"\'<>]+')
    for raw_b in blocks:
        links = list(dict.fromkeys(link_re.findall(raw_b)))
        clean = re.sub(r"<[^>]+>", " ", raw_b)
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean:
            continue
        hp_matches = [
            {"mode": m.group(1), "hp_raw": m.group(2).strip(), "hp": _parse_hp_number(m.group(2))}
            for m in hp_re.finditer(clean)
        ]
        parsed.append({
            "text": clean,
            "links": links,
            "has_boss_mention": any(w in clean.lower() for w in ("босс", "режим", "сет", "накол", "одежд", "явы", "ява", "бени", "беня", "коще")),
            "hp_mentions": hp_matches,
        })
    return parsed


def apply_patchnotes_to_bosses(by_id: Dict[int, Dict[str, Any]], notes: List[Dict[str, Any]]) -> int:
    """Обогащает существующие записи боссов по упоминаниям HP/режимов в патчноутах @itheprison."""
    if not by_id or not notes:
        return 0
    mode_map = {
        "пацан": "pacansky",
        "блатн": "blotnoy",
        "авторитет": "avtoritetny",
        "одного": "odin",
    }
    updated = 0
    for post in notes:
        text_low = str(post.get("text") or "").lower()
        hps = post.get("hp_mentions") or []
        if not hps:
            continue
        for boss in by_id.values():
            b_name = str(boss.get("name") or "").strip()
            if not b_name or len(b_name) < 3:
                continue
            stem = b_name.lower()[:-1] if len(b_name) >= 4 else b_name.lower()
            if stem not in text_low:
                continue
            modes = dict(boss.get("modes") or {})
            boss_changed = False
            for m_info in hps:
                m_raw = str(m_info.get("mode") or "").lower()
                hp_val = int(m_info.get("hp") or 0)
                if hp_val <= 0:
                    continue
                target_mode = next((mk for pref, mk in mode_map.items() if pref in m_raw), None)
                if not target_mode:
                    continue
                cur_m = dict(modes.get(target_mode) or {})
                if int(cur_m.get("hp") or 0) <= 0:
                    cur_m["hp"] = hp_val
                    cur_m.setdefault("isSolo", target_mode == "odin")
                    modes[target_mode] = cur_m
                    boss_changed = True
            if boss_changed:
                boss["modes"] = modes
                updated += 1
    return updated


async def fetch_itheprison_patchnotes(url: str = "https://t.me/s/itheprison") -> List[Dict[str, Any]]:
    """Загружает свежие посты https://t.me/s/itheprison и связанные статьи telegra.ph / graph.org."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            return []
        posts = parse_itheprison_posts_html(resp.text)
        article_links: List[str] = []
        for p in posts:
            for lnk in p.get("links") or []:
                if lnk not in article_links:
                    article_links.append(lnk)
        for lnk in article_links[:3]:
            try:
                art_resp = await client.get(lnk)
                if art_resp.status_code == 200:
                    art_text = re.sub(r"<[^>]+>", " ", art_resp.text)
                    art_text = re.sub(r"\s+", " ", art_text).strip()
                    if art_text:
                        posts.extend(
                            parse_itheprison_posts_html(
                                f'<div class="tgme_widget_message_text">{art_text[:8000]}</div>'
                            )
                        )
            except Exception as exc:
                logger.debug("[CATALOG_SYNC] Не удалось загрузить статью %s: %s", lnk, exc)
        return posts


_catalog_sync_service: Optional[CatalogSyncService] = None


def get_catalog_sync_service() -> CatalogSyncService:
    global _catalog_sync_service
    if _catalog_sync_service is None:
        _catalog_sync_service = CatalogSyncService()
    return _catalog_sync_service


def register_global_catalog_sync_job(
    scheduler: Any,
    lifecycle_manager: Optional[Any] = None,
    interval_hours: float = DEFAULT_SYNC_INTERVAL_HOURS,
) -> str:
    """Регистрирует единую глобальную задачу автосинхронизации каталога в AsyncIOScheduler."""
    job_id = "global_catalog_sync"
    if hasattr(scheduler, "get_job") and scheduler.get_job(job_id) is not None:
        return job_id
    svc = get_catalog_sync_service()

    async def _run_sync() -> None:
        try:
            await svc.sync_catalog(lifecycle_manager=lifecycle_manager, force=True)
        except Exception as exc:
            logger.warning("[CATALOG_SYNC] Ошибка фоновой синхронизации: %s", exc)

    scheduler.add_job(
        _run_sync,
        trigger="interval",
        hours=max(1.0, float(interval_hours or DEFAULT_SYNC_INTERVAL_HOURS)),
        id=job_id,
        name="Global Catalog Sync",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    return job_id
