import asyncio
import logging
import re
import threading
from collections import deque
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Deque, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from core.config import settings

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNTIME_LOG_PATH = _PROJECT_ROOT / "storage" / "logs" / "runtime.log"

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_TG_BOT_TOKEN_RE = re.compile(r"(\bbot)\d+:[A-Za-z0-9_-]{20,}", re.IGNORECASE)
_KV_QUERY_RE = re.compile(
    r"((?:hash|signature|tgWebAppData|initData|prisonbot_admin_session|token|session_string|tg_session_string|phone|secrets_encryption_key|web_cookie_secret|web_admin_token)\s*=\s*[\"']?)[^&\s;\"']+",
    re.IGNORECASE,
)
_JSON_TOKEN_RE = re.compile(
    r'(["\'](?:accessToken|refreshToken|access_token|refresh_token)["\']\s*:\s*["\'])[^"\']+(["\'])',
    re.IGNORECASE,
)
_PROXY_PASS_RE = re.compile(r"(://[^:\s/@]+:)([^@\s]+)(@)")
_PHONE_RE = re.compile(r"(?<!\d)(\+\d{9,15})(?!\d)")
_LOG_LINE_RE = re.compile(r"^\[([^\]]+)\]\s+\[([A-Z]+)\]\s+([^:]+):\s*(.*)$")


def sanitize_log_message(text: Any) -> str:
    """Маскирует токены, cookie, initData, JWT, пароли прокси, телефоны и секреты из конфигурации."""
    s = str(text or "")
    if not s:
        return ""

    for secret_val in (
        getattr(settings, "WEB_ADMIN_TOKEN", None),
        getattr(settings, "TG_BOT_TOKEN", None),
        getattr(settings, "TG_API_HASH", None),
        getattr(settings, "SECRETS_ENCRYPTION_KEY", None),
        getattr(settings, "WEB_COOKIE_SECRET", None),
    ):
        sec = str(secret_val or "").strip()
        if sec and len(sec) >= 4:
            s = s.replace(sec, "<REDACTED_SECRET>")

    s = _BEARER_RE.sub(r"\1<REDACTED>", s)
    s = _JWT_RE.sub("<REDACTED_JWT>", s)
    s = _TG_BOT_TOKEN_RE.sub(r"\1<REDACTED_TG_TOKEN>", s)
    s = _KV_QUERY_RE.sub(r"\1<REDACTED>", s)
    s = _JSON_TOKEN_RE.sub(r"\1<REDACTED>\2", s)
    s = _PROXY_PASS_RE.sub(r"\1<REDACTED>\3", s)
    s = _PHONE_RE.sub("<REDACTED_PHONE>", s)
    return s[:2000]


class SanitizingLogFilter(logging.Filter):
    """Фильтр логирования, санитизирующий сообщение до вывода в любой handler (консоль/файл/буфер)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            sanitized = sanitize_log_message(rendered)
            if sanitized != rendered:
                record.msg = sanitized
                record.args = ()
        except Exception:
            pass
        return True


_sanitizing_log_filter = SanitizingLogFilter()


def _sanitize_multiline(text: Any) -> str:
    raw = str(text or "")
    if "\n" not in raw:
        return sanitize_log_message(raw)
    lines = [sanitize_log_message(line) for line in raw.splitlines()]
    return "\n".join(lines)[:8000]


class AdminLogBufferHandler(logging.Handler):
    """Кольцевой буфер последних 1500 записей Python logging с потокобезопасным pub/sub для SSE."""

    def __init__(self, maxlen: int = 1500) -> None:
        super().__init__()
        self._maxlen = max(10, int(maxlen))
        self._buffer: Deque[Dict[str, Any]] = deque(maxlen=self._maxlen)
        self._seq: int = 0
        self._errors_total: int = 0
        self._warnings_total: int = 0
        self._lock = threading.Lock()
        self._subscribers: Set[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            raw_msg = self.format(record) if self.formatter else record.getMessage()
            lvl = str(record.levelname or "INFO").upper()
            entry = {
                "seq": 0,
                "ts": datetime.now(timezone.utc).isoformat(),
                "level": lvl,
                "logger": str(record.name or "root"),
                "message": sanitize_log_message(raw_msg),
            }
            with self._lock:
                self._seq += 1
                entry["seq"] = self._seq
                if lvl in ("ERROR", "CRITICAL"):
                    self._errors_total += 1
                elif lvl == "WARNING":
                    self._warnings_total += 1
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

    def get_error_warning_totals(self) -> Tuple[int, int]:
        with self._lock:
            return self._errors_total, self._warnings_total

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


class SanitizedRotatingFileHandler(RotatingFileHandler):
    """Ротируемый файловый логгер (10 МБ x 3) с санитизацией секретов и UTC-таймстампом."""

    def __init__(
        self,
        log_path: Optional[Path] = None,
        max_bytes: int = 10 * 1024 * 1024,
        backup_count: int = 2,
    ) -> None:
        target = Path(log_path) if log_path else DEFAULT_RUNTIME_LOG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(
            filename=str(target),
            maxBytes=max(1024, int(max_bytes)),
            backupCount=max(1, int(backup_count)),
            encoding="utf-8",
            delay=True,
        )

    def format(self, record: logging.LogRecord) -> str:
        ts_iso = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        lvl = str(record.levelname or "INFO").upper()
        logger_name = str(record.name or "root")
        msg = record.getMessage()
        if record.exc_info:
            if not record.exc_text:
                formatter = self.formatter or logging.Formatter()
                record.exc_text = formatter.formatException(record.exc_info)
        if record.exc_text:
            msg = f"{msg}\n{record.exc_text}"
        if getattr(record, "stack_info", None):
            formatter = self.formatter or logging.Formatter()
            sinfo = formatter.formatStack(record.stack_info)
            if sinfo:
                msg = f"{msg}\n{sinfo}"
        safe_msg = _sanitize_multiline(msg)
        return f"[{ts_iso}] [{lvl}] {logger_name}: {safe_msg}"


def _parse_utc_ts(ts_str: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(ts_str).strip())
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _read_last_lines_fast(file_p: Path, max_lines: int) -> List[str]:
    """Быстро читает последние max_lines строк с конца файла через seek без загрузки всего файла в память."""
    if max_lines <= 0:
        return []
    chunk_size = 65536
    try:
        with file_p.open("rb") as fh:
            fh.seek(0, 2)
            file_size = fh.tell()
            if file_size <= 0:
                return []
            pos = file_size
            chunks: List[bytes] = []
            newlines = 0
            while pos > 0 and newlines <= max_lines:
                read_sz = min(chunk_size, pos)
                pos -= read_sz
                fh.seek(pos)
                data = fh.read(read_sz)
                chunks.append(data)
                newlines += data.count(b"\n")
            raw_bytes = b"".join(reversed(chunks))
            lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
            if pos > 0 and lines:
                lines = lines[1:]
            return lines[-max_lines:]
    except OSError:
        return []


def _parse_lines_iter(lines: Iterable[str], since_dt: datetime) -> Iterator[Dict[str, Any]]:
    current: Optional[Dict[str, Any]] = None
    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        m = _LOG_LINE_RE.match(line)
        if m:
            if current is not None and current["ts_dt"] >= since_dt:
                yield current
            ts_str, lvl, lgr, msg = m.groups()
            ts_dt = _parse_utc_ts(ts_str)
            if ts_dt is None:
                current = None
                continue
            current = {
                "ts": ts_str,
                "ts_dt": ts_dt,
                "level": lvl.upper(),
                "logger": lgr.strip(),
                "message": msg,
                "raw": line,
            }
        elif current is not None:
            current["message"] = f"{current['message']}\n{line}" if current["message"] else line
            current["raw"] = f"{current['raw']}\n{line}"
    if current is not None and current["ts_dt"] >= since_dt:
        yield current


def iter_sanitized_logs_since(
    since_utc: datetime,
    log_path: Optional[Path] = None,
    max_lines: Optional[int] = None,
) -> Iterator[Dict[str, Any]]:
    """
    Потоково читает ротированные файлы runtime.log.2 -> runtime.log.1 -> runtime.log
    без загрузки всего файла в RAM, склеивает Traceback и отсекает записи старше since_utc.
    При заданном max_lines читает свежий хвост с конца самых новых файлов.
    При отсутствии файловых логов безопасно откатывается на admin_log_buffer.
    """
    since_dt = since_utc.replace(tzinfo=timezone.utc) if since_utc.tzinfo is None else since_utc.astimezone(timezone.utc)
    base_path = Path(log_path) if log_path else DEFAULT_RUNTIME_LOG_PATH
    candidates = [
        Path(f"{base_path}.2"),
        Path(f"{base_path}.1"),
        base_path,
    ]
    existing_files = [p for p in candidates if p.exists() and p.is_file()]

    yielded_any = False
    if existing_files:
        if max_lines is not None and int(max_lines) > 0:
            remaining = int(max_lines)
            chunks_by_file: List[List[str]] = []
            for file_p in reversed(existing_files):
                if remaining <= 0:
                    break
                tail = _read_last_lines_fast(file_p, remaining)
                if tail:
                    chunks_by_file.append(tail)
                    remaining -= len(tail)
            ordered_lines = [ln for chunk in reversed(chunks_by_file) for ln in chunk]
            for entry in _parse_lines_iter(ordered_lines, since_dt):
                yielded_any = True
                yield entry
        else:
            def _all_file_lines() -> Iterator[str]:
                for file_p in existing_files:
                    try:
                        with file_p.open("r", encoding="utf-8", errors="replace") as fh:
                            for raw_line in fh:
                                yield raw_line
                    except OSError:
                        continue

            for entry in _parse_lines_iter(_all_file_lines(), since_dt):
                yielded_any = True
                yield entry

    if not yielded_any:
        for item in admin_log_buffer.get_recent(level="ALL", limit=1000):
            ts_str = str(item.get("ts") or "")
            ts_dt = _parse_utc_ts(ts_str)
            if ts_dt is None or ts_dt < since_dt:
                continue
            lvl = str(item.get("level") or "INFO").upper()
            lgr = str(item.get("logger") or "root")
            msg = str(item.get("message") or "")
            yield {
                "ts": ts_str,
                "ts_dt": ts_dt,
                "level": lvl,
                "logger": lgr,
                "message": msg,
                "raw": f"[{ts_str}] [{lvl}] {lgr}: {msg}",
            }


admin_log_buffer = AdminLogBufferHandler(maxlen=1500)
_runtime_file_handler: Optional[SanitizedRotatingFileHandler] = None


def install_admin_log_handler(
    level: int = logging.INFO,
    log_path: Optional[Path] = None,
) -> AdminLogBufferHandler:
    """Идемпотентно подключает admin_log_buffer, файловый логгер и SanitizingLogFilter ко всем root-обработчикам."""
    global _runtime_file_handler
    root = logging.getLogger()
    if admin_log_buffer not in root.handlers:
        admin_log_buffer.setLevel(level)
        root.addHandler(admin_log_buffer)
    if _runtime_file_handler is None:
        _runtime_file_handler = SanitizedRotatingFileHandler(log_path=log_path)
        _runtime_file_handler.setLevel(level)
    if _runtime_file_handler not in root.handlers:
        root.addHandler(_runtime_file_handler)
    for h in root.handlers:
        if _sanitizing_log_filter not in getattr(h, "filters", ()):
            h.addFilter(_sanitizing_log_filter)
    return admin_log_buffer
