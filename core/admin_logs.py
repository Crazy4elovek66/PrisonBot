import asyncio
import logging
import re
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from core.config import settings

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_KV_QUERY_RE = re.compile(
    r"((?:hash|signature|tgWebAppData|initData|prisonbot_admin_session|token)\s*=\s*)[^&\s;\"']+",
    re.IGNORECASE,
)
_JSON_TOKEN_RE = re.compile(
    r'(["\'](?:accessToken|refreshToken|access_token|refresh_token)["\']\s*:\s*["\'])[^"\']+(["\'])',
    re.IGNORECASE,
)


def sanitize_log_message(text: Any) -> str:
    """Маскирует токены, cookie, initData, JWT и секреты из конфигурации."""
    s = str(text or "")
    if not s:
        return ""

    for secret_val in (
        getattr(settings, "WEB_ADMIN_TOKEN", None),
        getattr(settings, "TG_BOT_TOKEN", None),
        getattr(settings, "TG_API_HASH", None),
    ):
        sec = str(secret_val or "").strip()
        if sec and len(sec) >= 4:
            s = s.replace(sec, "<REDACTED_SECRET>")

    s = _BEARER_RE.sub(r"\1<REDACTED>", s)
    s = _JWT_RE.sub("<REDACTED_JWT>", s)
    s = _KV_QUERY_RE.sub(r"\1<REDACTED>", s)
    s = _JSON_TOKEN_RE.sub(r"\1<REDACTED>\2", s)
    return s[:2000]


class AdminLogBufferHandler(logging.Handler):
    """Кольцевой буфер последних 1500 записей Python logging с потокобезопасным pub/sub для SSE."""

    def __init__(self, maxlen: int = 1500) -> None:
        super().__init__()
        self._maxlen = max(10, int(maxlen))
        self._buffer: Deque[Dict[str, Any]] = deque(maxlen=self._maxlen)
        self._seq: int = 0
        self._lock = threading.Lock()
        self._subscribers: Set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            raw_msg = self.format(record) if self.formatter else record.getMessage()
            entry = {
                "seq": 0,
                "ts": datetime.now(timezone.utc).isoformat(),
                "level": str(record.levelname or "INFO").upper(),
                "logger": str(record.name or "root"),
                "message": sanitize_log_message(raw_msg),
            }
            with self._lock:
                self._seq += 1
                entry["seq"] = self._seq
                self._buffer.append(entry)
                subs = list(self._subscribers)

            for loop, q in subs:
                if loop.is_closed():
                    continue
                try:
                    loop.call_soon_threadsafe(self._push_to_queue, q, entry)
                except Exception:
                    pass
        except Exception:
            pass

    @staticmethod
    def _push_to_queue(q: asyncio.Queue, entry: Dict[str, Any]) -> None:
        try:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(entry)
        except Exception:
            pass

    def get_recent(self, level: str = "ALL", q: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        lvl = str(level or "ALL").strip().upper()
        needle = str(q or "").strip().lower()
        lim = max(1, min(1000, int(limit or 200)))

        with self._lock:
            snapshot = list(self._buffer)

        filtered: List[Dict[str, Any]] = []
        for item in snapshot:
            if lvl != "ALL" and item.get("level") != lvl:
                continue
            if needle:
                hay = f"{item.get('logger', '')} {item.get('message', '')}".lower()
                if needle not in hay:
                    continue
            filtered.append(item)

        if len(filtered) > lim:
            return filtered[-lim:]
        return filtered

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add((loop, q))
        return q

    def unsubscribe(self, loop: asyncio.AbstractEventLoop, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard((loop, q))

    def active_subscribers_count(self) -> int:
        with self._lock:
            return len(self._subscribers)


admin_log_buffer = AdminLogBufferHandler(maxlen=1500)


def install_admin_log_handler(level: int = logging.INFO) -> AdminLogBufferHandler:
    """Идемпотентно подключает admin_log_buffer к root-логгеру."""
    root = logging.getLogger()
    if admin_log_buffer not in root.handlers:
        admin_log_buffer.setLevel(level)
        root.addHandler(admin_log_buffer)
    return admin_log_buffer
