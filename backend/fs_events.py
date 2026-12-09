"""Live-Beobachtung des aktiven Workspace (rein lesend).

Der Bus ist die gemeinsame Quelle fuer ``/api/fs/events``. Eigene
Schreibzugriffe der Werkzeuge werden direkt gemeldet; ein zusaetzlicher
Abgleich erkennt auch externe Aenderungen (anderer Editor, Build, ...).
Es werden keine Dateien geschrieben und keine Prozesse gestartet.
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

MAX_EVENTS = 512
MAX_SUBSCRIBER_QUEUE = 128
MAX_SCAN_ENTRIES = 10_000

EXCLUDED_DIRS = frozenset({
    ".git", ".infliction", ".aider.tags.cache.v4", "node_modules",
    "__pycache__", ".infliction-build", "dist", "build", ".venv", "venv",
})


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except (ValueError, OSError):
        return str(path).replace("\\", "/")


class FileEventBus:
    """Thread-sicherer, begrenzter Ereignis-Ring fuer Dateiaenderungen."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self._seq = 0
        self._root: Path | None = None
        self._signature: dict[str, tuple[int, int]] = {}
        self._signature_generation = 0
        self._subscribers: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._poll_task: asyncio.Task | None = None

    # ------------------------------------------------------------ setup
    def configure(self, root: Path) -> None:
        """Aktiven Workspace setzen und die aktuelle Basis aufnehmen."""
        resolved = Path(root).resolve()
        with self._lock:
            if self._root == resolved:
                return
            self._root = resolved
            self._signature = self._scan(resolved)
            self._signature_generation += 1
            # Ein Projektwechsel darf keine Ereignisse des alten Roots unter
            # der neuen SSE-Verbindung ausliefern. Der Ring wird geleert, die
            # Sequenz bleibt aber prozessweit monoton: EventSource schickt bei
            # einem Reconnect die alte Last-Event-ID mit, und ein zurueck-
            # gesetztes seq wuerde sonst alle neuen Events unter diesem Cursor
            # verwerfen.
            self._events.clear()

    @property
    def root(self) -> Path | None:
        with self._lock:
            return self._root

    @property
    def latest_seq(self) -> int:
        """Aktueller Sequenzstand (zum Erkennen veralteter Client-Cursor)."""
        with self._lock:
            return self._seq

    # ------------------------------------------------------- subscribers
    def subscribe(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers[queue] = loop

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.pop(queue, None)

    @staticmethod
    def _enqueue(queue: asyncio.Queue, event: dict[str, Any]) -> None:
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            queue.put_nowait(event)

    # ----------------------------------------------------------- events
    def notify(self, kind: str, path: str,
               root: Path | None = None) -> dict[str, Any] | None:
        """Ereignis mit monotonem Integer-`seq` veroeffentlichen.

        Mit `root` wird die Root-Identitaet atomisch geprueft: ein Poll, der
        noch aus einem alten Workspace stammt, darf nach einem Wechsel keine
        Ereignisse mehr in den neuen Ring schreiben.
        """
        with self._lock:
            if self._root is None or not path:
                return None
            if root is not None and self._root != root:
                return None
            normalized = str(path).replace("\\", "/").lstrip("/")
            self._seq += 1
            event = {
                "seq": self._seq,
                "kind": kind,
                "path": normalized,
                "time": round(time.time(), 3),
            }
            self._events.append(event)
            subscribers = tuple(self._subscribers.items())
        for queue, loop in subscribers:
            try:
                loop.call_soon_threadsafe(self._enqueue, queue, event)
            except RuntimeError:
                # Event-Loop bereits geschlossen.
                pass
        return event

    def notify_path(self, kind: str, path: Path, root: Path | None = None) -> None:
        """Meldung aus einem Werkzeug; nur fuer den aktiven Workspace."""
        with self._lock:
            active = self._root
        if active is None:
            return
        base = Path(root).resolve() if root is not None else active
        if base != active:
            return
        full = Path(path).resolve()
        try:
            relative = full.relative_to(base).as_posix()
        except (ValueError, OSError):
            return
        signature = None
        if kind in {"created", "modified"}:
            try:
                if full.is_file():
                    stat = full.stat()
                    signature = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                pass
        if kind in {"created", "modified", "deleted"}:
            with self._lock:
                if self._root != base:
                    return
                if kind == "deleted":
                    self._signature.pop(relative, None)
                    self._signature_generation += 1
                elif signature is not None:
                    self._signature[relative] = signature
                    self._signature_generation += 1
        self.notify(kind, relative, base)

    def events_after(self, seq: int) -> list[dict[str, Any]]:
        with self._lock:
            return [event for event in self._events if event["seq"] > seq]

    # ------------------------------------------------------------ polling
    @staticmethod
    def _scan(root: Path) -> dict[str, tuple[int, int]]:
        result: dict[str, tuple[int, int]] = {}
        try:
            for dirpath, dirnames, filenames in os.walk(
                root, topdown=True, followlinks=False,
            ):
                dirnames[:] = [
                    name for name in dirnames
                    if name not in EXCLUDED_DIRS and not name.startswith(".")
                ]
                for name in filenames:
                    if name.startswith(".") or name.endswith(".tmp"):
                        continue
                    full = Path(dirpath) / name
                    try:
                        stat = full.stat()
                    except (OSError, ValueError):
                        continue
                    result[_relative(full, root)] = (stat.st_mtime_ns, stat.st_size)
                    if len(result) >= MAX_SCAN_ENTRIES:
                        return result
        except (OSError, ValueError):
            pass
        return result

    def poll_once(self) -> None:
        with self._lock:
            root = self._root
            generation = self._signature_generation
        if root is None:
            return
        current = self._scan(root)
        with self._lock:
            if self._root != root:
                # Der Root wurde waehrend des Scans gewechselt. Die alte
                # Signatur darf nicht unter dem neuen Root landen, sonst
                # erscheinen Pfade des alten Projekts im neuen SSE-Strom.
                return
            if self._signature_generation != generation:
                # Ein direkt gemeldeter Schreibvorgang hat die Signatur
                # waehrend des Scans aktualisiert. Den aelteren Snapshot
                # verwerfen, damit er kein Duplikat oder Rueckwaertsereignis
                # fuer denselben Pfad erzeugt.
                return
            previous = self._signature
            self._signature = current
            self._signature_generation += 1
        created = sorted(current.keys() - previous.keys())
        deleted = sorted(previous.keys() - current.keys())
        modified = sorted(
            path for path in current.keys() & previous.keys()
            if current[path] != previous[path]
        )
        for kind, paths in (
            ("created", created), ("modified", modified), ("deleted", deleted),
        ):
            for path in paths:
                self.notify(kind, path, root)

    async def poll_forever(self, interval: float = 0.7) -> None:
        while True:
            await asyncio.to_thread(self.poll_once)
            await asyncio.sleep(interval)

    def ensure_poller(self) -> None:
        """Genau eine Hintergrund-Poll-Schleife pro Event-Loop starten."""
        with self._lock:
            if self._poll_task is not None and not self._poll_task.done():
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._poll_task = loop.create_task(self.poll_forever())

    async def stop_poller(self) -> None:
        with self._lock:
            task = self._poll_task
            self._poll_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


FS_EVENTS = FileEventBus()
