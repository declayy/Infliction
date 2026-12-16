"""In-process request/ack bridge from agent tools to the embedded avatar viewer."""
from __future__ import annotations

import queue
import threading
import time
import uuid


class CompanionBridge:
    def __init__(self) -> None:
        self.pending: queue.Queue[dict] = queue.Queue()
        self.waiters: dict[str, tuple[threading.Event, dict]] = {}
        self.cancelled: set[str] = set()
        self.lock = threading.Lock()
        self.capabilities: dict = {"loaded": False}
        self.active_runtime: str | None = None

    def select_runtime(self, runtime: str) -> None:
        with self.lock:
            self.active_runtime = runtime

    def selected_runtime(self) -> str | None:
        with self.lock:
            return self.active_runtime

    def submit(self, command: str, arguments: dict, timeout: float = 20.0) -> dict:
        command_id = uuid.uuid4().hex
        event, result = threading.Event(), {}
        with self.lock:
            self.waiters[command_id] = (event, result)
        self.pending.put({"id": command_id, "command": command, "arguments": arguments})
        try:
            if not event.wait(timeout):
                with self.lock:
                    self.cancelled.add(command_id)
                return {"ok": False, "error": "Avatar-Viewer hat den Befehl nicht bestätigt. Ist das Companion-Panel geöffnet?"}
            return result
        finally:
            with self.lock:
                self.waiters.pop(command_id, None)

    def next_command(self, timeout: float = 1.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            command = self.pending.get(timeout=remaining)
            with self.lock:
                if command["id"] in self.cancelled:
                    self.cancelled.discard(command["id"])
                    continue
            return command

    def acknowledge(self, command_id: str, result: dict) -> bool:
        with self.lock:
            waiter = self.waiters.get(command_id)
            if not waiter:
                return False
            event, target = waiter
            target.update(result)
            event.set()
            return True


bridge = CompanionBridge()
