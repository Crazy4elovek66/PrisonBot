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
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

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
                http_client = self._resolve_active_http_client(lifecycle_manager)
                if http_client is None:
                    self.last_status = "no_client"
                    return {"status": "skipped", "reason": "no_active_client"}

                async def _http_fetch(path: str) -> Any:
                    resp = await http_client.get(path)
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
