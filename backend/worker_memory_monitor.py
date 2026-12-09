"""Prozess- und System-RAM ueberwacht laufender Infliction-Worker.

Die Worker laufen teils als eigene Prozesse (Toolprozesse, llama.cpp) und teils
als Threads im Backendprozess (Indexierung, Agentenlaeufe). Letztere teilen sich
den RSS des Backends; das wird im Status explizit als ``shared_process``
markiert, statt eine nicht belegbare PRO-WERT-Zuordnung zu behaupten.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any

MIB = 1024 * 1024
_MAX_WORKER_ID_CHARS = 160
_MAX_KIND_CHARS = 64
_MAX_LABEL_CHARS = 160
_MAX_RESULT_CHARS = 240
_MAX_PRESSURE_ACTIONS = 50


def _bounded_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number))


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


class WorkerMemoryMonitor:
    """Thread-safe RAM samples with per-worker peaks and system pressure."""

    def __init__(
        self, *, psutil_module: Any = None, clock: Any = None,
        max_workers: int = 200,
    ) -> None:
        self._psutil = psutil_module
        self._clock = clock or time.time
        self._max_workers = _bounded_int(max_workers, 200, 1, 2000)
        self._lock = threading.RLock()
        self._workers: dict[str, dict[str, Any]] = {}
        self._sequence = 0
        self._pressure_handlers: list[Any] = []
        self._pressure_actions: list[dict[str, Any]] = []
        self._last_pressure_level = "unknown"
        self._last_reaction_at = 0.0
        self._reaction_cooldown_seconds = _bounded_int(
            os.environ.get("INFLICTION_RAM_PRESSURE_COOLDOWN_SECONDS", "30"),
            30, 1, 600,
        )
        self._system: dict[str, Any] = {
            "available": False,
            "measured_at": None,
            "total_bytes": 0,
            "available_bytes": 0,
            "used_percent": 0.0,
            "level": "unknown",
            "peak_used_percent": 0.0,
            "lowest_available_bytes": None,
            "warning_percent": _bounded_int(
                os.environ.get("INFLICTION_RAM_PRESSURE_WARNING_PERCENT", "80"),
                80, 1, 99,
            ),
            "critical_percent": _bounded_int(
                os.environ.get("INFLICTION_RAM_PRESSURE_CRITICAL_PERCENT", "92"),
                92, 2, 100,
            ),
            "measurement_error": "noch nicht gemessen",
        }
        self._apply_thresholds()

    def _apply_thresholds(self) -> None:
        warning = _bounded_int(
            os.environ.get("INFLICTION_RAM_PRESSURE_WARNING_PERCENT", "80"),
            80, 1, 99,
        )
        critical = _bounded_int(
            os.environ.get("INFLICTION_RAM_PRESSURE_CRITICAL_PERCENT", "92"),
            92, warning + 1, 100,
        )
        self._system["warning_percent"] = warning
        self._system["critical_percent"] = critical

    def _get_psutil(self) -> Any:
        if self._psutil is not None:
            return self._psutil
        try:
            import psutil
        except ImportError:
            return None
        return psutil

    @staticmethod
    def _pressure_level(percent: float) -> str:
        warning = _bounded_int(
            os.environ.get("INFLICTION_RAM_PRESSURE_WARNING_PERCENT", "80"),
            80, 1, 99,
        )
        critical = _bounded_int(
            os.environ.get("INFLICTION_RAM_PRESSURE_CRITICAL_PERCENT", "92"),
            92, warning + 1, 100,
        )
        if percent >= critical:
            return "critical"
        if percent >= warning:
            return "warning"
        return "normal"

    def _measure_system(self, psutil: Any) -> None:
        self._apply_thresholds()
        try:
            memory = psutil.virtual_memory()
            total = int(memory.total)
            available = int(memory.available)
            percent = float(memory.percent)
        except Exception as exc:  # noqa: BLE001 - best effort telemetry
            with self._lock:
                self._system["available"] = False
                self._system["measurement_error"] = type(exc).__name__
            return
        if total <= 0 or available < 0 or not 0.0 <= percent <= 100.0:
            with self._lock:
                self._system["available"] = False
                self._system["measurement_error"] = "ungueltige RAM-Messung"
            return
        with self._lock:
            self._system.update({
                "available": True,
                "measured_at": float(self._clock()),
                "total_bytes": total,
                "available_bytes": available,
                "used_percent": percent,
                "level": self._pressure_level(percent),
                "peak_used_percent": max(
                    float(self._system.get("peak_used_percent") or 0.0), percent,
                ),
                "measurement_error": "",
            })
            lowest = self._system.get("lowest_available_bytes")
            self._system["lowest_available_bytes"] = (
                available if lowest is None else min(int(lowest), available)
            )

    def _measure_rss(self, psutil: Any, worker: dict[str, Any]) -> tuple[int | None, bool]:
        pid = worker.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            return None, False
        try:
            root = psutil.Process(pid)
        except Exception:  # noqa: BLE001 - Prozess kann zwischenzeitlich enden
            return None, False
        processes = [root]
        complete = True
        if not worker.get("shared_process"):
            try:
                processes.extend(root.children(recursive=True))
            except Exception:  # noqa: BLE001 - Teilmessung ist besser als keine
                complete = False
        total = 0
        for process in processes:
            try:
                total += int(process.memory_info().rss)
            except Exception:  # noqa: BLE001
                complete = False
        return total, complete

    def register(
        self, worker_id: str, *, kind: str, label: str = "", pid: int | None = None,
        shared_process: bool = False, project_id: str | None = None,
    ) -> dict[str, Any]:
        worker_id = _text(worker_id, _MAX_WORKER_ID_CHARS)
        kind = _text(kind, _MAX_KIND_CHARS)
        if not worker_id or not kind:
            raise ValueError("worker_id und kind duerfen nicht leer sein.")
        if pid is not None and (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0):
            raise ValueError("pid muss eine positive ganze Zahl oder None sein.")
        with self._lock:
            self._sequence += 1
            finished = [
                key for key, row in self._workers.items()
                if row["state"] == "finished"
            ]
            while len(self._workers) - len(finished) >= self._max_workers and finished:
                oldest = min(finished, key=lambda key: self._workers[key]["sequence"])
                self._workers.pop(oldest, None)
                finished.remove(oldest)
            self._workers[worker_id] = {
                "worker_id": worker_id,
                "kind": kind,
                "label": _text(label, _MAX_LABEL_CHARS) or worker_id,
                "pid": pid,
                "shared_process": bool(shared_process),
                "project_id": _text(project_id, 64) or None,
                "state": "active",
                "sequence": self._sequence,
                "created_at": float(self._clock()),
                "started_at": float(self._clock()),
                "finished_at": None,
                "last_sample_at": None,
                "rss_bytes": None,
                "peak_rss_bytes": 0,
                "sample_count": 0,
                "complete": True,
                "measurement_error": "",
                "result": "",
                "system": dict(self._system),
            }
            return self._public(self._workers[worker_id])

    @staticmethod
    def _public(worker: dict[str, Any]) -> dict[str, Any]:
        result = dict(worker)
        result.pop("sequence", None)
        result["system"] = dict(worker.get("system") or {})
        return result

    def sample(self, worker_id: str) -> dict[str, Any] | None:
        with self._lock:
            worker = self._workers.get(str(worker_id))
            if worker is None:
                return None
            snapshot = dict(worker)
        psutil = self._get_psutil()
        if psutil is not None:
            self._measure_system(psutil)
            rss_bytes, complete = self._measure_rss(psutil, snapshot)
            error = ""
        else:
            rss_bytes, complete, error = None, False, "psutil nicht verfügbar"
        with self._lock:
            current = self._workers.get(str(worker_id))
            if current is None:
                return None
            current["last_sample_at"] = float(self._clock())
            current["system"] = dict(self._system)
            current["measurement_error"] = error
            current["complete"] = complete
            if rss_bytes is not None and rss_bytes >= 0:
                current["rss_bytes"] = rss_bytes
                current["peak_rss_bytes"] = max(
                    int(current["peak_rss_bytes"]), rss_bytes,
                )
                current["sample_count"] = int(current["sample_count"]) + 1
            result = self._public(current)
        self._maybe_react_to_pressure()
        return result

    def record_external(
        self, worker_id: str, *, kind: str, label: str = "", pid: int | None = None,
        rss_bytes: int, complete: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(rss_bytes, int) or isinstance(rss_bytes, bool) or rss_bytes < 0:
            raise ValueError("rss_bytes muss eine nichtnegative ganze Zahl sein.")
        worker = self._workers.get(str(worker_id))
        if worker is None or worker.get("pid") != pid:
            self.register(worker_id, kind=kind, label=label, pid=pid)
        psutil = self._get_psutil()
        if psutil is not None:
            self._measure_system(psutil)
        with self._lock:
            current = self._workers[str(worker_id)]
            current["last_sample_at"] = float(self._clock())
            current["system"] = dict(self._system)
            current["rss_bytes"] = rss_bytes
            current["peak_rss_bytes"] = max(int(current["peak_rss_bytes"]), rss_bytes)
            current["complete"] = bool(complete)
            current["sample_count"] = int(current["sample_count"]) + 1
            result = self._public(current)
        self._maybe_react_to_pressure()
        return result

    def finish(self, worker_id: str, *, result: str = "") -> dict[str, Any] | None:
        with self._lock:
            worker = self._workers.get(str(worker_id))
            if worker is None:
                return None
            worker["state"] = "finished"
            worker["finished_at"] = float(self._clock())
            worker["result"] = _text(result, _MAX_RESULT_CHARS)
            finished = [
                key for key, row in self._workers.items()
                if row["state"] == "finished"
            ]
            while len(self._workers) > self._max_workers and finished:
                oldest = min(finished, key=lambda key: self._workers[key]["sequence"])
                self._workers.pop(oldest, None)
                finished.remove(oldest)
            return self._public(worker)

    def reset(self) -> None:
        with self._lock:
            self._workers.clear()
            self._sequence = 0

    def register_pressure_handler(self, handler: Any) -> None:
        """Registriert eine Reaktion auf RAM-Druck (idempotent pro Funktion)."""
        if not callable(handler):
            raise ValueError("pressure handler muss aufrufbar sein.")
        with self._lock:
            if not any(existing is handler for existing in self._pressure_handlers):
                self._pressure_handlers.append(handler)

    def record_pressure_action(
        self, *, level: str, action: str, detail: str = "",
    ) -> dict[str, Any]:
        """Hält eine ausgeführte Druckreaktion für Status/UI nachvollziehbar."""
        row = {
            "at": float(self._clock()),
            "level": _text(level, 32) or "unknown",
            "action": _text(action, 64) or "action",
            "detail": _text(detail, _MAX_RESULT_CHARS),
        }
        with self._lock:
            self._pressure_actions.append(row)
            while len(self._pressure_actions) > _MAX_PRESSURE_ACTIONS:
                self._pressure_actions.pop(0)
            return dict(row)

    def _maybe_react_to_pressure(self) -> None:
        """Reagiert bei Levelwechsel oder nach Ablauf der Abkühlfrist.

        Läuft bewusst außerhalb des Monitor-Locks: Handler dürfen ihrerseits
        Worker oder Caches sperren, ohne einen Lock-Zyklus zu erzeugen.
        """
        with self._lock:
            level = str(self._system.get("level") or "unknown")
            if level not in {"warning", "critical"}:
                return
            now = float(self._clock())
            if (level == self._last_pressure_level
                    and now - self._last_reaction_at < self._reaction_cooldown_seconds):
                return
            self._last_pressure_level = level
            self._last_reaction_at = now
            handlers = list(self._pressure_handlers)
            system = dict(self._system)
        try:
            used_percent = float(system.get("used_percent") or 0.0)
            available_bytes = int(system.get("available_bytes") or 0)
        except (TypeError, ValueError):
            used_percent, available_bytes = 0.0, 0
        for handler in handlers:
            try:
                handler(
                    level=level, used_percent=used_percent,
                    available_bytes=available_bytes,
                )
            except Exception as exc:  # noqa: BLE001 - Telemetrie darf nie brechen
                self.record_pressure_action(
                    level=level, action="pressure_handler_error",
                    detail=f"{type(exc).__name__}: {exc}",
                )

    def status(self) -> dict[str, Any]:
        with self._lock:
            ordered_rows = sorted(
                self._workers.values(),
                key=lambda row: int(row.get("sequence", 0)), reverse=True,
            )
            workers = [self._public(row) for row in ordered_rows]
            return {
                "system": dict(self._system),
                "workers": workers,
                "active_workers": sum(
                    1 for row in workers if row["state"] == "active"
                ),
                "finished_workers": sum(
                    1 for row in workers if row["state"] == "finished"
                ),
                "pressure_actions": [dict(row) for row in self._pressure_actions],
                "pressure_handling": {
                    "last_level": self._last_pressure_level,
                    "last_reaction_at": self._last_reaction_at,
                    "cooldown_seconds": self._reaction_cooldown_seconds,
                },
            }


WORKER_MEMORY_MONITOR = WorkerMemoryMonitor()
