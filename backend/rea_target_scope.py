from __future__ import annotations

import threading
import time
from typing import Any


class REATargetGrants:
    def __init__(self, ttl_seconds: float = 1800.0) -> None:
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._grants: dict[tuple[int, str, str], float] = {}

    @staticmethod
    def _key(identity: dict[str, Any]) -> tuple[int, str, str]:
        return (
            int(identity["pid"]),
            str(identity["path"] or "").replace("/", "\\").casefold(),
            str(identity["started_at"]),
        )

    def approve(self, identity: dict[str, Any]) -> None:
        key = self._key(identity)
        with self._lock:
            self._grants[key] = time.monotonic() + self._ttl_seconds

    def is_approved(self, identity: dict[str, Any]) -> bool:
        key = self._key(identity)
        now = time.monotonic()
        with self._lock:
            self._grants = {item: expiry for item, expiry in self._grants.items() if expiry > now}
            return self._grants.get(key, 0.0) > now

