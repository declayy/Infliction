from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class _Entry:
    value: str
    expires_at: float
    size: int


class ToolResultCache:
    def __init__(
        self,
        *,
        max_entries: int = 128,
        max_bytes: int = 2 * 1024 * 1024,
        ttl_seconds: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1, int(max_bytes))
        self.ttl_seconds = max(0.1, float(ttl_seconds))
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._bytes = 0

    @staticmethod
    def _key(tool_name: str, version: int, arguments: dict[str, Any]) -> str:
        canonical = json.dumps(
            [str(tool_name), int(version), arguments],
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def get(
        self, tool_name: str, version: int, arguments: dict[str, Any],
    ) -> str | None:
        key = self._key(tool_name, version, arguments)
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._bytes -= entry.size
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return entry.value

    def put(
        self, tool_name: str, version: int, arguments: dict[str, Any], value: str,
    ) -> None:
        encoded = str(value).encode("utf-8")
        if len(encoded) > self.max_bytes:
            return
        key = self._key(tool_name, version, arguments)
        entry = _Entry(str(value), self._clock() + self.ttl_seconds, len(encoded))
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._bytes -= previous.size
            self._entries[key] = entry
            self._bytes += entry.size
            while self._entries and (
                len(self._entries) > self.max_entries or self._bytes > self.max_bytes
            ):
                _, removed = self._entries.popitem(last=False)
                self._bytes -= removed.size

    def stats(self) -> dict[str, int]:
        """Aktuelle Cachebelegung für Speicherdruck-Reaktionen und Tests."""
        with self._lock:
            return {
                "entries": len(self._entries),
                "bytes": self._bytes,
                "max_entries": self.max_entries,
                "max_bytes": self.max_bytes,
            }

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0


TOOL_RESULT_CACHE = ToolResultCache()


def clear_tool_result_cache() -> None:
    TOOL_RESULT_CACHE.clear()
