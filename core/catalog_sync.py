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
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_CACHE_PATH = _PROJECT_ROOT / "storage" / "tattoo_clothing_cache.json"

TATTOO_ZONES = range(1, 43)
CLOTHING_ZONES = range(1, 13)
DEFAULT_SYNC_INTERVAL_HOURS = 6.0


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
    def _resolve_active_http_client(lifecycle_manager: Optional[Any] = None) -> Optional[Any]:
        if lifecycle_manager is not None:
            runtimes = getattr(lifecycle_manager, "runtimes", None) or {}
            for rt in runtimes.values():
                http_client = getattr(rt, "http_client", None)
                if http_client is not None:
                    return http_client
        try:
            from core.lifecycle_manager import get_lifecycle_manager
            lm = get_lifecycle_manager()
            if lm is not None:
                for rt in (getattr(lm, "runtimes", None) or {}).values():
                    http_client = getattr(rt, "http_client", None)
                    if http_client is not None:
                        return http_client
        except Exception:
            pass
        return None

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
        одежду (/api/clothing/by-zone?zone=1..12) и камеры (/api/camera/all).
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
                active_client = http_client or self._resolve_active_http_client(lifecycle_manager)
                if active_client is None:
                    self.last_status = "no_client"
                    return {"status": "skipped", "reason": "no_active_client"}

                async def _http_fetch(path: str) -> Any:
                    resp = await active_client.get(path)
                    resp.raise_for_status()
                    return resp.json()

                fetcher = _http_fetch

            existing: Dict[str, Any] = {}
            if self.cache_path.exists():
                try:
                    loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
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

            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(merged_payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, self.cache_path)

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
        if boss_path.exists():
            try:
                loaded = json.loads(boss_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    existing_list = [dict(b) for b in loaded if isinstance(b, dict) and b.get("id") is not None]
            except Exception as exc:
                warnings.append(f"bosses_catalog_read: {exc}")
                logger.warning("[CATALOG_SYNC] Ошибка чтения каталога боссов: %s", exc)
                existing_list = []
        by_id: Dict[int, Dict[str, Any]] = {int(b["id"]): b for b in existing_list}

        client = http_client or self._resolve_active_http_client(lifecycle_manager=lifecycle_manager)
        if client is None:
            warnings.append("no_active_client: отсутствует активный аккаунт для опроса game_api")
        else:
            try:
                from client.api.boss import BossAPI
                b_api = BossAPI(client)
                live_bosses = await b_api.get_all_bosses()
                sources.append("game_api")
                for lb in live_bosses:
                    bid = lb.get("id")
                    if bid is None:
                        continue
                    bid_int = int(bid)
                    if bid_int not in by_id:
                        by_id[bid_int] = dict(lb)
                        bosses_added += 1
                    else:
                        cur = by_id[bid_int]
                        changed = False
                        for fk in ("baseHp", "hp", "keyLabel", "requiredKeyBossId", "requiredKeyBossName", "requiredKeysCount"):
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
            except Exception as exc:
                warnings.append(f"itheprison: {exc}")
                logger.warning("[CATALOG_SYNC] Не удалось загрузить новости @itheprison: %s", exc)

        if bosses_added > 0 or bosses_updated > 0 or modes_updated > 0:
            merged_out = sorted(by_id.values(), key=lambda x: (int(x.get("categoryId") or 1), int(x.get("sortOrder") or 999), int(x.get("id") or 0)))
            boss_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_b = boss_path.with_suffix(".json.tmp")
            tmp_b.write_text(json.dumps(merged_out, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp_b), str(boss_path))

        cos_res: Dict[str, Any] = {}
        try:
            cos_res = await self.sync_catalog(http_client=client, lifecycle_manager=lifecycle_manager, force=True)
            if isinstance(cos_res, dict) and cos_res.get("status") == "error":
                warnings.append(f"sync_catalog: {cos_res.get('error') or 'error'}")
        except Exception as exc:
            warnings.append(f"sync_catalog: {exc}")
            logger.warning("[CATALOG_SYNC] Ошибка синхронизации косметики: %s", exc)

        self.invalidate_runtime_caches()
        return {
            "success": True,
            "bosses_added": bosses_added,
            "bosses_updated": bosses_updated,
            "modes_updated": modes_updated,
            "news_posts_parsed": news_posts_count,
            "added_tattoos": int(cos_res.get("added_tattoos") or 0),
            "added_clothing": int(cos_res.get("added_clothing") or 0),
            "added_cameras": int(cos_res.get("added_cameras") or 0),
            "sources": sources,
            "warnings": warnings,
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }


def parse_itheprison_posts_html(html_text: str) -> List[Dict[str, Any]]:
    """Извлекает структурированную информацию об обновлениях (боссы, режимы, HP, сеты) из постов @itheprison."""
    if not html_text:
        return []
    blocks = re.findall(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', html_text, re.S)
    parsed: List[Dict[str, Any]] = []
    hp_re = re.compile(r"(Пацанск\w*|Блатн\w*|Авторитетн\w*|В одного)[^0-9]{0,20}([\d\s.,]+[кkКKмМmM]?)", re.IGNORECASE)
    for raw_b in blocks:
        clean = re.sub(r"<[^>]+>", " ", raw_b)
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean:
            continue
        hp_matches = [{"mode": m.group(1), "hp_raw": m.group(2).strip()} for m in hp_re.finditer(clean)]
        parsed.append({
            "text": clean,
            "has_boss_mention": any(w in clean.lower() for w in ("босс", "режим", "сет", "накол", "одежд", "явы", "бени", "коще")),
            "hp_mentions": hp_matches,
        })
    return parsed


async def fetch_itheprison_patchnotes(url: str = "https://t.me/s/itheprison") -> List[Dict[str, Any]]:
    """Загружает свежие посты из публичного веб-просмотра https://t.me/s/itheprison."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            return []
        return parse_itheprison_posts_html(resp.text)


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
