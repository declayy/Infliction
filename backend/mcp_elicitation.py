from __future__ import annotations

import copy
import json
import threading
import time
import uuid
from collections import deque
from typing import Any


class McpElicitationBroker:
    def __init__(self, *, claim_lease_seconds: float = 30.0, max_pending: int = 64) -> None:
        self._lock = threading.Lock()
        self._queue: deque[str] = deque()
        self._pending: dict[str, dict[str, Any]] = {}
        self._claim_lease_seconds = max(0.01, float(claim_lease_seconds))
        self._max_pending = max(1, int(max_pending))

    def request(
        self, *, server: str, message: str, schema: dict[str, Any] | None = None,
        mode: str = "form", url: str = "", timeout: float = 300.0,
    ) -> dict[str, Any]:
        ticket = uuid.uuid4().hex
        done = threading.Event()
        row = {
            "id": ticket,
            "server": str(server or "Unbekannter MCP-Server")[:256],
            "message": str(message or "")[:4000],
            "schema": copy.deepcopy(schema or {}),
            "mode": mode,
            "url": url,
            "created_at": time.time(),
            "claimed": False,
            "claimed_at": 0.0,
            "response": None,
            "done": done,
        }
        with self._lock:
            if len(self._pending) >= self._max_pending:
                return {"action": "cancel"}
            self._pending[ticket] = row
            self._queue.append(ticket)
        done.wait(max(0.0, float(timeout)))
        with self._lock:
            current = self._pending.pop(ticket, None)
            response = current.get("response") if current else None
        return response if isinstance(response, dict) else {"action": "cancel"}

    def claim_next(self) -> dict[str, Any] | None:
        with self._lock:
            now = time.time()
            for ticket, row in self._pending.items():
                if (row["claimed"] and row["response"] is None
                        and now - row["claimed_at"] >= self._claim_lease_seconds):
                    row["claimed"] = False
                    row["claimed_at"] = 0.0
                    self._queue.append(ticket)
            while self._queue:
                ticket = self._queue.popleft()
                row = self._pending.get(ticket)
                if row is None or row["response"] is not None or row["claimed"]:
                    continue
                row["claimed"] = True
                row["claimed_at"] = now
                return {key: copy.deepcopy(row[key]) for key in ("id", "server", "message", "schema", "mode", "url", "created_at")}
        return None

    def decide(self, ticket: str, response: dict[str, Any]) -> bool:
        if not isinstance(response, dict) or response.get("action") not in {"accept", "decline", "cancel"}:
            return False
        with self._lock:
            row = self._pending.get(str(ticket))
            if row is None or row["response"] is not None:
                return False
            clean = {"action": response["action"]}
            if response["action"] == "accept" and row["mode"] == "form":
                if not isinstance(response.get("content"), dict):
                    return False
                try:
                    if len(json.dumps(response["content"], ensure_ascii=False).encode("utf-8")) > 256 * 1024:
                        return False
                except (TypeError, ValueError):
                    return False
                clean["content"] = copy.deepcopy(response["content"])
            row["response"] = clean
            row["done"].set()
            return True

    def cancel_all(self) -> int:
        with self._lock:
            cancelled = 0
            for row in self._pending.values():
                if row["response"] is None:
                    row["response"] = {"action": "cancel", "_shutdown": True}
                    row["done"].set()
                    cancelled += 1
            self._queue.clear()
            return cancelled


ELICITATIONS = McpElicitationBroker()
