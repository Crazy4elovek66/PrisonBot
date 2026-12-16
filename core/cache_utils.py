"""Легкий ограниченный по размеру и времени жизни LRU+TTL кэш для контроля RSS."""

from __future__ import annotations

from collections import OrderedDict
import time
from typing import Any, Dict, Iterator, Optional, Tuple


class BoundedTTLCache:
    """
    Потокобезопасный (в рамках asyncio event loop) кэш на базе OrderedDict:
    - ограничивает число записей (maxsize) с вытеснением LRU;
    - удаляет просроченные записи по TTL при обращении и через prune();
    - поддерживает очистку по account_id и префиксу ключа.
    """

    def __init__(self, maxsize: int = 1024, ttl_sec: float = 3600.0) -> None:
        self.maxsize = max(1, int(maxsize))
        self.ttl_sec = max(0.001, float(ttl_sec))
        self._data: OrderedDict[Any, Tuple[float, Any]] = OrderedDict()
        self.hits: int = 0
        self.misses: int = 0
        self.evictions: int = 0

    def _is_expired(self, exp: float, now: float) -> bool:
        return now >= exp

    def get(self, key: Any, default: Any = None) -> Any:
        entry = self._data.get(key)
        if entry is None:
            self.misses += 1
            return default
        exp, val = entry
        now = time.monotonic()
        if self._is_expired(exp, now):
            self._data.pop(key, None)
            self.misses += 1
            return default
        self._data.move_to_end(key)
        self.hits += 1
        return val

    def set(self, key: Any, value: Any, *, ttl_sec: Optional[float] = None) -> None:
        ttl = max(0.001, float(ttl_sec if ttl_sec is not None else self.ttl_sec))
        now = time.monotonic()
        if key in self._data:
            self._data[key] = (now + ttl, value)
            self._data.move_to_end(key)
            return
        if len(self._data) >= self.maxsize:
            self.prune(now=now)
        while len(self._data) >= self.maxsize:
            self._data.popitem(last=False)
            self.evictions += 1
        self._data[key] = (now + ttl, value)

    def pop(self, key: Any, default: Any = None) -> Any:
        entry = self._data.pop(key, None)
        if entry is None:
            return default
        exp, val = entry
        if self._is_expired(exp, time.monotonic()):
            return default
        return val

    def prune(self, *, now: Optional[float] = None) -> int:
        cur = time.monotonic() if now is None else now
        expired_keys = [k for k, (exp, _) in self._data.items() if self._is_expired(exp, cur)]
        for k in expired_keys:
            self._data.pop(k, None)
        return len(expired_keys)

    def clear(self) -> None:
        self._data.clear()

    def evict_prefix(self, prefix: str) -> int:
        p = str(prefix)
        keys = [k for k in self._data if isinstance(k, str) and k.startswith(p)]
        for k in keys:
            self._data.pop(k, None)
        return len(keys)

    def clear_account(self, account_id: int) -> int:
        acc_id = int(account_id)
        suffix = f":{acc_id}"
        mid = f":{acc_id}:"
        to_del = []
        for k in self._data:
            if k == acc_id:
                to_del.append(k)
            elif isinstance(k, tuple) and len(k) > 0 and k[0] == acc_id:
                to_del.append(k)
            elif isinstance(k, str) and (k.endswith(suffix) or mid in k or k == str(acc_id)):
                to_del.append(k)
        for k in to_del:
            self._data.pop(k, None)
        return len(to_del)

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: Any) -> bool:
        entry = self._data.get(key)
        if entry is None:
            return False
        exp, _ = entry
        if self._is_expired(exp, time.monotonic()):
            self._data.pop(key, None)
            return False
        return True

    def __getitem__(self, key: Any) -> Any:
        sentinel = object()
        val = self.get(key, sentinel)
        if val is sentinel:
            raise KeyError(key)
        return val

    def __setitem__(self, key: Any, value: Any) -> None:
        self.set(key, value)

    def __delitem__(self, key: Any) -> None:
        if key not in self._data:
            raise KeyError(key)
        self._data.pop(key, None)

    def __iter__(self) -> Iterator[Any]:
        self.prune()
        return iter(list(self._data.keys()))

    def keys(self):
        self.prune()
        return list(self._data.keys())

    def items(self):
        self.prune()
        return [(k, v) for k, (_, v) in self._data.items()]

    def stats(self) -> Dict[str, Any]:
        return {
            "size": len(self._data),
            "maxsize": self.maxsize,
            "ttl_sec": self.ttl_sec,
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
        }
