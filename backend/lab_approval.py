from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from typing import Any


class LabApprovalBroker:
    def __init__(self, *, claim_lease_seconds: float = 30.0) -> None:
        self._lock = threading.Lock()
        self._queue: deque[str] = deque()
        self._pending: dict[str, dict[str, Any]] = {}
        self._claim_lease_seconds = max(0.01, float(claim_lease_seconds))

    def request(
        self, *, pid: int, process_name: str, capabilities: list[str],
        timeout: float = 180.0, resource: str = "",
    ) -> bool:
        ticket = uuid.uuid4().hex
        done = threading.Event()
        row = {
            "id": ticket,
            "pid": int(pid),
            "process_name": str(process_name or ""),
            "resource": str(resource or ""),
            "capabilities": list(dict.fromkeys(capabilities)),
            "created_at": time.time(),
            "claimed": False,
            "claimed_at": 0.0,
            "decision": None,
            "done": done,
        }
        with self._lock:
            self._pending[ticket] = row
            self._queue.append(ticket)
        done.wait(max(0.0, float(timeout)))
        with self._lock:
            current = self._pending.pop(ticket, None)
            return bool(current and current["decision"] is True)

    def claim_next(self) -> dict[str, Any] | None:
        with self._lock:
            now = time.time()
            for ticket, row in self._pending.items():
                if (row["claimed"] and row["decision"] is None
                        and now - row["claimed_at"] >= self._claim_lease_seconds):
                    row["claimed"] = False
                    row["claimed_at"] = 0.0
                    self._queue.append(ticket)
            while self._queue:
                ticket = self._queue.popleft()
                row = self._pending.get(ticket)
                if row is None or row["decision"] is not None or row["claimed"]:
                    continue
                row["claimed"] = True
                row["claimed_at"] = now
                return {key: value for key, value in row.items() if key != "done"}
        return None

    def decide(self, ticket: str, approved: bool) -> bool:
        with self._lock:
            row = self._pending.get(str(ticket))
            if row is None or row["decision"] is not None:
                return False
            row["decision"] = bool(approved)
            row["done"].set()
            return True


APPROVALS = LabApprovalBroker()
