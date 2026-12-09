from __future__ import annotations

import json
import math
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any


_SUPPORTED = {
    "notifications/progress", "notifications/message",
    "notifications/tools/list_changed", "notifications/resources/list_changed",
    "notifications/resources/updated", "notifications/prompts/list_changed",
    "notifications/cancelled",
}
_LEVELS = {"debug", "info", "notice", "warning", "error", "critical", "alert", "emergency"}


class McpNotificationBus:
    def __init__(self, *, max_events: int = 512) -> None:
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max(1, int(max_events)))
        self._sequences: dict[str, int] = {}
        self._oldest_sequences: dict[str, int] = {}
        self.stream_id = uuid.uuid4().hex

    @staticmethod
    def _workspace_key(root: str | Path) -> str:
        return str(Path(root).expanduser().resolve())

    def publish(self, root: str | Path, server: str, notification: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(notification, dict):
            return None
        method = notification.get("method")
        params = notification.get("params")
        if method not in _SUPPORTED or not isinstance(params, dict):
            return None
        workspace = self._workspace_key(root)
        message = ""
        level = "info"
        progress = total = None
        if method == "notifications/progress":
            progress = self._finite_number(params.get("progress"))
            total = self._finite_number(params.get("total"))
            message = params.get("message") if isinstance(params.get("message"), str) else ""
            if not message:
                message = "Fortschritt" + (f" · {progress:g}/{total:g}" if progress is not None and total is not None else "")
        elif method == "notifications/message":
            candidate = params.get("data")
            if isinstance(candidate, str):
                message = candidate
            else:
                try:
                    message = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"), default=str)
                except (TypeError, ValueError):
                    message = str(candidate)
            level_candidate = str(params.get("level") or "info").casefold()
            level = level_candidate if level_candidate in _LEVELS else "info"
            logger = params.get("logger")
            if isinstance(logger, str) and logger:
                message = f"{logger[:128]}: {message}"
        elif method == "notifications/cancelled":
            message = "MCP-Operation wurde vom Server abgebrochen."
        elif method == "notifications/resources/updated":
            uri = params.get("uri")
            message = f"MCP-Ressource aktualisiert: {str(uri)[:500]}" if isinstance(uri, str) else "MCP-Ressource aktualisiert."
        else:
            feature = method.split("/")[1].split("_")[0]
            message = f"MCP-Änderung: {feature}"
        event: dict[str, Any]
        with self._lock:
            sequence = self._sequences.get(workspace, 0) + 1
            self._sequences[workspace] = sequence
            event = {
                "seq": sequence,
                "stream_id": self.stream_id,
                "time": time.time(),
                "server": str(server or "MCP")[:256],
                "method": method,
                "level": level,
                "message": str(message)[:2000],
                "progress": progress,
                "total": total,
                "_workspace": workspace,
            }
            self._events.append(event)
            retained_oldest: dict[str, int] = {}
            for retained in self._events:
                retained_workspace = retained["_workspace"]
                retained_seq = retained["seq"]
                retained_oldest.setdefault(retained_workspace, retained_seq)
            self._oldest_sequences = retained_oldest
        return {key: value for key, value in event.items() if key != "_workspace"}

    @staticmethod
    def _finite_number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None

    def read(self, root: str | Path, *, since: int = 0, limit: int = 100) -> dict[str, Any]:
        workspace = self._workspace_key(root)
        cursor = max(0, int(since))
        cap = min(500, max(1, int(limit)))
        with self._lock:
            matching = [event for event in self._events if event["_workspace"] == workspace]
            available = [event for event in matching if event["seq"] > cursor]
            selected = available[:cap]
            latest = self._sequences.get(workspace, 0)
            oldest = self._oldest_sequences.get(workspace)
            gap = bool(latest > cursor and (oldest is None or cursor + 1 < oldest))
            return {
                "events": [{key: value for key, value in event.items() if key != "_workspace"} for event in selected],
                "latest_seq": latest,
                "stream_id": self.stream_id,
                "gap": gap,
            }


MCP_NOTIFICATIONS = McpNotificationBus()
