import asyncio
from collections import OrderedDict, deque
import logging
from pathlib import Path
import re
import sys
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel

from core.asset_cache import (
    asset_cache_key_and_ext,
    content_type_for_ext,
    get_asset_cache_manager,
)
from web.auth import get_client_ip

logger = logging.getLogger(__name__)

router = APIRouter()
public_subrouter = APIRouter()

_WEB_DIR = Path(__file__).resolve().parent.parent

_ASSET_LRU_CACHE: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
_MAX_LRU_ITEMS = 500

_ASSET_CACHE_MANAGER = get_asset_cache_manager()
_DEFAULT_ASSET_CACHE_MANAGER = _ASSET_CACHE_MANAGER
ASSET_CACHE_DIR = _ASSET_CACHE_MANAGER.cache_dir

ROOMS_STATIC_DIR = _WEB_DIR / "static" / "assets" / "rooms"

STATIC_ROOM_FILES: Dict[str, Path] = {
    "27": ROOMS_STATIC_DIR / "room_27.webp",
    "28": ROOMS_STATIC_DIR / "room_28.webp",
    "29": ROOMS_STATIC_DIR / "room_29.webp",
    "30": ROOMS_STATIC_DIR / "room_30.webp",
    "31": ROOMS_STATIC_DIR / "room_31.webp",
    "32": ROOMS_STATIC_DIR / "room_32.webp",
    "33": ROOMS_STATIC_DIR / "room_33.webp",
    "34": ROOMS_STATIC_DIR / "room_34.webp",
    "35": ROOMS_STATIC_DIR / "room_35.webp",
    "36": ROOMS_STATIC_DIR / "room_36.webp",
    "37": ROOMS_STATIC_DIR / "room_37.webp",
    "54": ROOMS_STATIC_DIR / "room_54.webp",
}

_asset_client: Optional[Any] = None
_asset_cdn_sem: Optional[asyncio.Semaphore] = None


def _resolve_asset_manager() -> Any:
    if _ASSET_CACHE_MANAGER is not _DEFAULT_ASSET_CACHE_MANAGER:
        return _ASSET_CACHE_MANAGER
    return get_asset_cache_manager()


def _get_asset_cdn_sem() -> asyncio.Semaphore:
    global _asset_cdn_sem
    if _asset_cdn_sem is None:
        _asset_cdn_sem = asyncio.Semaphore(16)
    return _asset_cdn_sem


def _get_asset_client() -> Any:
    global _asset_client
    import importlib.util
    import httpx

    if _asset_client is None or _asset_client.is_closed:
        use_http2 = importlib.util.find_spec("h2") is not None
        _asset_client = httpx.AsyncClient(
            http2=use_http2,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=60, max_keepalive_connections=30, keepalive_expiry=120.0),
            timeout=httpx.Timeout(15.0, connect=4.0),
        )
    return _asset_client


_SAFE_ASSET_PATH_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")


def _validate_safe_asset_path(raw_path: str) -> str:
    clean = str(raw_path or "").lstrip("/").strip()
    if (
        not clean
        or ".." in clean
        or "\\" in clean
        or "://" in clean
        or "#" in clean
        or "?" in clean
        or "//" in clean
        or any(ord(ch) < 32 for ch in clean)
        or not _SAFE_ASSET_PATH_RE.fullmatch(clean)
    ):
        raise HTTPException(status_code=400, detail="Invalid asset path: traversal and external urls forbidden")
    return clean


async def close_asset_client() -> None:
    global _asset_client
    if _asset_client and not _asset_client.is_closed:
        try:
            await _asset_client.aclose()
        except Exception:
            pass
        _asset_client = None


def _lru_get(key: str) -> Optional[tuple[bytes, str]]:
    if key in _ASSET_LRU_CACHE:
        _ASSET_LRU_CACHE.move_to_end(key)
        return _ASSET_LRU_CACHE[key]
    return None


def _lru_set(key: str, data: bytes, media_type: str) -> None:
    if key in _ASSET_LRU_CACHE:
        _ASSET_LRU_CACHE.move_to_end(key)
        _ASSET_LRU_CACHE[key] = (data, media_type)
    else:
        if len(_ASSET_LRU_CACHE) >= _MAX_LRU_ITEMS:
            _ASSET_LRU_CACHE.popitem(last=False)
        _ASSET_LRU_CACHE[key] = (data, media_type)


LOCAL_ICONS_ROOT = (_WEB_DIR / "static" / "assets" / "icons").resolve()
_ASSET_NEGATIVE_CACHE: OrderedDict[str, float] = OrderedDict()
_ASSET_NEGATIVE_TTL_SEC = 600.0
_ASSET_NEGATIVE_MAX_ITEMS = 2000
_TRANSPARENT_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15c4\x00\x00\x00\rIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _AssetProxyRateLimiter:
    """In-memory per-IP sliding-window rate limiter for the public asset proxy."""

    def __init__(self, max_requests: int = 300, window_sec: float = 60.0, max_tracked_ips: int = 5000) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_sec = max(1.0, float(window_sec))
        self.max_tracked_ips = max(10, int(max_tracked_ips))
        self._hits: Dict[str, deque] = {}

    def check_and_record(self, ip: str) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window_sec
        dq = self._hits.get(ip)
        if dq is None:
            if len(self._hits) >= self.max_tracked_ips:
                stale_ips = [k for k, q in self._hits.items() if not q or q[-1] <= cutoff]
                for k in stale_ips:
                    self._hits.pop(k, None)
                while len(self._hits) >= self.max_tracked_ips:
                    oldest_ip = next(iter(self._hits))
                    self._hits.pop(oldest_ip, None)
            dq = deque()
            self._hits[ip] = dq
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= self.max_requests:
            retry_after = max(1, int(self.window_sec - (now - dq[0])))
            return False, retry_after
        dq.append(now)
        return True, 0

    def clear_all(self) -> None:
        self._hits.clear()


asset_proxy_rate_limiter = _AssetProxyRateLimiter(max_requests=300, window_sec=60.0, max_tracked_ips=5000)


def _find_local_icon(clean_path: str) -> Optional[Path]:
    """Checks web/static/assets/icons/ for local icon overrides before hitting CDN."""
    rel = ""
    if clean_path.startswith("assets/icons/"):
        rel = clean_path[len("assets/icons/"):]
    elif clean_path.startswith("icons/"):
        rel = clean_path[len("icons/"):]
    else:
        return None
    if not rel:
        return None
    try:
        candidate = (LOCAL_ICONS_ROOT / rel).resolve()
        if candidate.is_relative_to(LOCAL_ICONS_ROOT) and candidate.is_file():
            return candidate
    except Exception:
        return None
    return None


def _negative_cache_fallback(clean_path: str) -> tuple[bytes, str, bool]:
    ext = Path(clean_path).suffix.lower() or ".png"
    if ext == ".bundle":
        raise HTTPException(status_code=404, detail="Bundle asset not found on CDN")
    if ext == ".json":
        return b"{}", "application/json", False
    if ext == ".atlas":
        return b"", "text/plain; charset=utf-8", False
    return _TRANSPARENT_PNG, "image/png", False


async def _fetch_asset_from_cdn(clean_path: str) -> tuple[bytes, str, bool]:
    """Скачивает ассет с CDN игры с ограничением конкурентности. Возвращает (bytes, content_type, should_persist)."""
    local_icon = _find_local_icon(clean_path)
    if local_icon is not None:
        ext_local = local_icon.suffix.lower() or ".png"
        return await asyncio.to_thread(local_icon.read_bytes), content_type_for_ext(ext_local), False

    now = time.monotonic()
    neg_exp = _ASSET_NEGATIVE_CACHE.get(clean_path)
    if neg_exp is not None:
        if now < neg_exp:
            _ASSET_NEGATIVE_CACHE.move_to_end(clean_path)
            return _negative_cache_fallback(clean_path)
        _ASSET_NEGATIVE_CACHE.pop(clean_path, None)

    ext = Path(clean_path).suffix.lower() or ".png"
    import urllib.parse
    clean_path = _validate_safe_asset_path(clean_path)
    cdn_base = "https://oldprison-prod-assets-cdn-yandex.luckygem.online"
    cdn_path = clean_path
    if not (cdn_path.startswith("assets/") or cdn_path.startswith("avatars/")):
        cdn_path = f"assets/{cdn_path}"

    encoded_path = "/".join(urllib.parse.quote(seg, safe="") for seg in cdn_path.split("/") if seg)
    target_url = f"{cdn_base}/{encoded_path}"
    client = _get_asset_client()

    async with _get_asset_cdn_sem():
        resp = await client.get(target_url)
    if 300 <= resp.status_code < 400:
        raise HTTPException(status_code=502, detail="Upstream CDN redirect rejected")
    if resp.status_code != 200:
        if resp.status_code in (403, 404):
            _ASSET_NEGATIVE_CACHE[clean_path] = time.monotonic() + _ASSET_NEGATIVE_TTL_SEC
            _ASSET_NEGATIVE_CACHE.move_to_end(clean_path)
            while len(_ASSET_NEGATIVE_CACHE) > _ASSET_NEGATIVE_MAX_ITEMS:
                _ASSET_NEGATIVE_CACHE.popitem(last=False)
            return _negative_cache_fallback(clean_path)
        raise HTTPException(status_code=resp.status_code, detail="Asset not found on CDN")

    content_type = resp.headers.get("content-type")
    if not content_type or content_type == "application/octet-stream":
        content_type = content_type_for_ext(ext)
    return resp.content, content_type, True


async def _load_asset_bytes(clean_path: str) -> tuple[bytes, str]:
    """
    Загружает байты и MIME-тип ассета с многоуровневым кэшированием:
    1. Локальные статические WebP-хаты
    2. RAM LRU-кэш (_ASSET_LRU_CACHE)
    3. Дисковый кэш (AssetCacheManager)
    4. HTTP/2 keep-alive скачивание с CDN (с дедупликацией)
    """
    clean_path = clean_path.lstrip("/").strip()
    if (
        ".." in clean_path
        or "://" in clean_path
        or clean_path.startswith("http:")
        or clean_path.startswith("https:")
        or "\\" in clean_path
        or "#" in clean_path
        or "?" in clean_path
        or "//" in clean_path
        or not _SAFE_ASSET_PATH_RE.fullmatch(clean_path)
    ):
        raise HTTPException(status_code=400, detail="Invalid asset path: traversal and external urls forbidden")

    ext = Path(clean_path).suffix.lower() or ".png"

    # 1. Проверка локальных статических хат-превью (только сам 1.png / room_*.webp, но НЕ skeleton.webp/atlas/json/bundle/effect)
    if ext not in (".json", ".atlas", ".bundle"):
        for folder, static_file in STATIC_ROOM_FILES.items():
            if clean_path.endswith(f"RoomCameraUrl/{folder}/1.png") or clean_path.endswith(f"room_{folder}.webp"):
                if static_file.exists():
                    b = await asyncio.to_thread(static_file.read_bytes)
                    _lru_set(clean_path, b, "image/webp")
                    return b, "image/webp"

    # 2. RAM LRU-кэш
    cached = _lru_get(clean_path)
    if cached:
        return cached

    # 3-4. Дисковый кэш + дедуплицированный CDN fetch
    mgr = _resolve_asset_manager()
    cached_file, mem_bytes, content_type = await mgr.get_or_fetch(clean_path, _fetch_asset_from_cdn)
    if mem_bytes is None and cached_file is not None:
        mem_bytes = await asyncio.to_thread(cached_file.read_bytes)
    content_bytes = mem_bytes or b""
    _lru_set(clean_path, content_bytes, content_type)
    return content_bytes, content_type


def _proxy_asset_url(path: str) -> str:
    """
    Преобразует относительный или абсолютный путь ассета игры в проксируемый URL /api/v1/assets/proxy
    или статический WebP-путь для 10 Spine/спец-хат.
    """
    if not path:
        return ""
    if path.startswith("/static/"):
        return path
    if path.startswith("/api/v1/assets/proxy"):
        return path
    ext = Path(path).suffix.lower()
    if ext not in (".json", ".atlas", ".bundle"):
        for folder in STATIC_ROOM_FILES:
            if path.endswith(f"RoomCameraUrl/{folder}/1.png") or path.endswith(f"room_{folder}.webp"):
                return f"/static/assets/rooms/room_{folder}.webp"
    clean = path.strip()
    cdn_prefix = "https://oldprison-prod-assets-cdn-yandex.luckygem.online/"
    if clean.startswith(cdn_prefix):
        clean = clean[len(cdn_prefix):]
    elif clean.startswith("http://") or clean.startswith("https://"):
        return clean
    clean = clean.lstrip("/")
    return f"/api/v1/assets/proxy?path={clean}"


@public_subrouter.api_route("/assets/proxy", methods=["GET", "HEAD"])
async def proxy_game_asset(
    request: Request,
    path: str = Query(..., description="Относительный путь ассета игры"),
    thumb: int = Query(0, description="1 = вернуть сжатую WebP-миниатюру <=160px"),
) -> Any:
    """
    Безопасный публичный прокси для загрузки спрайтов с CDN игры с дисковым кэшированием, LRU в RAM и CORS.
    Не требует заголовков авторизации (X-Admin-Token), чтобы теги <img> и <canvas> работали без ошибок.
    Строго защищен от path traversal и SSRF (запрещены '..', протоколы 'http://', 'https://').
    """
    clean_path = path.lstrip("/").strip()
    if not (
        clean_path.startswith("assets/")
        or clean_path.startswith("avatars/")
        or clean_path.startswith("PrisonV3/")
        or clean_path.startswith("Clotch/")
        or clean_path.startswith("game-rooms/")
        or clean_path.startswith("game-icons/")
        or clean_path.startswith("static/")
    ):
        raise HTTPException(status_code=400, detail="Invalid asset path prefix")

    from fastapi.responses import FileResponse, Response

    if (
        ".." in clean_path
        or "://" in clean_path
        or clean_path.startswith("http:")
        or clean_path.startswith("https:")
        or "\\" in clean_path
        or "#" in clean_path
        or "?" in clean_path
        or "//" in clean_path
        or not _SAFE_ASSET_PATH_RE.fullmatch(clean_path)
    ):
        raise HTTPException(status_code=400, detail="Invalid asset path: traversal and external urls forbidden")

    client_ip = get_client_ip(request)
    allowed, retry_after = asset_proxy_rate_limiter.check_and_record(client_ip)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too Many Requests",
            headers={"Retry-After": str(retry_after)},
        )

    try:
        thumb_flag = int(thumb or 0)
    except (TypeError, ValueError):
        thumb_flag = 0

    path_hash, ext = asset_cache_key_and_ext(clean_path)
    base_headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "ETag": f'"{path_hash}{"_t160" if thumb_flag == 1 else ""}"',
    }

    local_icon = _find_local_icon(clean_path)

    matched_static: Optional[Path] = None
    if ext not in (".json", ".atlas", ".bundle", ".skel"):
        for folder, static_file in STATIC_ROOM_FILES.items():
            if clean_path.endswith(f"RoomCameraUrl/{folder}/1.png") or clean_path.endswith(f"room_{folder}.webp"):
                if static_file.exists():
                    matched_static = static_file
                    break

    room_fallback = _WEB_DIR / "static" / "assets" / "icons" / "room_reward.webp"
    mgr = _resolve_asset_manager()
    fetcher = _fetch_asset_from_cdn

    if thumb_flag == 1:
        if ext in (".json", ".atlas", ".bundle", ".skel"):
            if room_fallback.exists():
                return FileResponse(room_fallback, media_type="image/webp", headers={**base_headers, "X-Asset-Cache": "FALLBACK-THUMB"})
            return Response(content=b"", media_type="image/webp", headers=base_headers)
        t_file, t_bytes, t_type = await mgr.get_or_create_thumbnail(
            clean_path,
            fetcher,
            static_file=matched_static or local_icon,
            fallback_file=room_fallback,
            max_width=160,
        )
        if t_file is not None:
            return FileResponse(t_file, media_type=t_type, headers={**base_headers, "X-Asset-Cache": "HIT-THUMB"})
        return Response(content=t_bytes or b"", media_type=t_type, headers={**base_headers, "X-Asset-Cache": "MISS-THUMB"})

    if local_icon is not None:
        return FileResponse(
            local_icon,
            media_type=content_type_for_ext(local_icon.suffix.lower()),
            headers={**base_headers, "X-Asset-Cache": "HIT-LOCAL-ICON"},
        )

    if matched_static is not None:
        return FileResponse(matched_static, media_type="image/webp", headers={**base_headers, "X-Asset-Cache": "HIT-STATIC"})

    cached_file, mem_bytes, content_type = await mgr.get_or_fetch(clean_path, _fetch_asset_from_cdn)
    if cached_file is not None:
        is_behind_nginx = bool(
            request.headers.get("x-forwarded-prefix")
            or request.headers.get("x-real-ip")
            or request.headers.get("x-forwarded-for")
        )
        if mgr.nginx_accel_prefix and is_behind_nginx:
            return Response(
                content=b"",
                status_code=200,
                media_type=content_type,
                headers={
                    **base_headers,
                    "X-Accel-Redirect": f"{mgr.nginx_accel_prefix}/{cached_file.name}",
                    "X-Asset-Cache": "HIT-ACCEL",
                },
            )
        return FileResponse(
            cached_file,
            media_type=content_type,
            headers={**base_headers, "X-Asset-Cache": "HIT-DISK"},
        )

    return Response(content=mem_bytes or b"", media_type=content_type, headers={**base_headers, "X-Asset-Cache": "MISS-MEM"})


@router.get("/cache/stats")
async def get_asset_cache_stats() -> Dict[str, Any]:
    """Read-only статистика дискового кэша ассетов (кэшируется на 60с)."""
    return await _resolve_asset_manager().get_stats()


_ASSET_FILENAME_RE = re.compile(r"^([a-f0-9]{64})\.(png|webp|jpg|jpeg|gif|json|atlas|bundle|skel)$")


async def serve_direct_cached_asset(
    filename: str,
    path: Optional[str] = None,
    url: Optional[str] = None,
    request: Optional[Request] = None,
) -> Any:
    """
    Прямой обработчик /assets_cache/{filename}?path=... (локальный запуск и fallback @prison_asset_miss от Nginx).
    """
    from fastapi.responses import FileResponse, Response

    if request is not None:
        client_ip = get_client_ip(request)
        allowed, retry_after = asset_proxy_rate_limiter.check_and_record(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too Many Requests",
                headers={"Retry-After": str(retry_after)},
            )

    m = _ASSET_FILENAME_RE.match(filename)
    if not m:
        raise HTTPException(status_code=400, detail="Invalid asset cache filename")

    raw_path = (path or url or "").lstrip("/").strip()
    if raw_path:
        if ".." in raw_path or "://" in raw_path or raw_path.startswith("http:") or raw_path.startswith("https:"):
            raise HTTPException(status_code=400, detail="Invalid asset path")
        if not (
            raw_path.startswith("assets/")
            or raw_path.startswith("avatars/")
            or raw_path.startswith("PrisonV3/")
            or raw_path.startswith("Clotch/")
            or raw_path.startswith("game-rooms/")
            or raw_path.startswith("game-icons/")
            or raw_path.startswith("static/")
        ):
            raise HTTPException(status_code=400, detail="Invalid asset path prefix")
        expected_hash, expected_ext = asset_cache_key_and_ext(raw_path)
        if f"{expected_hash}{expected_ext}" != filename:
            raise HTTPException(status_code=400, detail="Filename hash mismatch")

    ext = f".{m.group(2)}"
    c_type = content_type_for_ext(ext)
    base_headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "ETag": f'"{m.group(1)}"',
    }

    mgr = _resolve_asset_manager()
    if raw_path and ext not in (".json", ".atlas", ".bundle", ".skel"):
        for folder, static_file in STATIC_ROOM_FILES.items():
            if raw_path.endswith(f"RoomCameraUrl/{folder}/1.png") or raw_path.endswith(f"room_{folder}.webp"):
                if static_file.exists():
                    return FileResponse(static_file, media_type="image/webp", headers={**base_headers, "X-Asset-Cache": "HIT-STATIC"})

    direct_file = mgr.cache_dir / filename
    if direct_file.exists() and direct_file.stat().st_size > 0:
        return FileResponse(direct_file, media_type=c_type, headers={**base_headers, "X-Asset-Cache": "HIT-DISK"})

    if not raw_path:
        raise HTTPException(status_code=404, detail="Cached asset not found and no source path provided")

    cached_file, mem_bytes, fetched_type = await mgr.get_or_fetch(raw_path, _fetch_asset_from_cdn)
    if cached_file is not None:
        return FileResponse(
            cached_file,
            media_type=fetched_type,
            headers={**base_headers, "X-Asset-Cache": "MISS-STORED"},
        )
    return Response(content=mem_bytes or b"", media_type=fetched_type, headers={**base_headers, "X-Asset-Cache": "MISS-MEM"})


class BatchAssetRequest(BaseModel):
    paths: List[str]


_ALLOWED_ASSET_PREFIXES = (
    "assets/",
    "avatars/",
    "PrisonV3/",
    "Clotch/",
    "game-rooms/",
    "game-icons/",
    "static/",
)


def _validate_asset_path_or_400(raw_path: str) -> str:
    clean = str(raw_path or "").lstrip("/").strip()
    if (
        not clean
        or ".." in clean
        or "://" in clean
        or clean.startswith("http:")
        or clean.startswith("https:")
        or not clean.startswith(_ALLOWED_ASSET_PREFIXES)
    ):
        raise HTTPException(status_code=400, detail="Invalid asset path")
    return clean


@router.post("/assets/batch")
async def batch_game_assets(req: BatchAssetRequest = Body(...)) -> Dict[str, Any]:
    """
    Пакетная загрузка спрайтов за один HTTP-запрос.
    Принимает список относительных путей (до 50 за раз) и возвращает base64 Data URLs.
    """
    import base64

    clean_paths = [_validate_asset_path_or_400(p) for p in req.paths[:50]]
    sem = asyncio.Semaphore(20)

    async def fetch_one(p: str) -> tuple[str, Optional[str]]:
        async with sem:
            try:
                data, c_type = await _load_asset_bytes(p)
                if data:
                    b64 = base64.b64encode(data).decode("ascii")
                    return p, f"data:{c_type};base64,{b64}"
            except Exception as e:
                logger.debug("Batch load failed for %s: %s", p, e)
            return p, None

    results = await asyncio.gather(*(fetch_one(p) for p in clean_paths))
    items = {p: durl for p, durl in results if durl}
    return {"success": True, "items": items}
