"""Reaktion auf erkannten RAM-Speicherdruck.

Der WorkerMemoryMonitor meldet Levelwechsel (warning/critical). Dieses Modul
übersetzt die Meldung in begrenzte, nachvollziehbare Maßnahmen: RAM-Caches
freigeben und bei kritischem Druck nicht-kritische Hintergrundindexjobs
kooperativ abbrechen. Fremdprozesse werden nie beendet.
"""
from __future__ import annotations

from typing import Any, Callable

from worker_memory_monitor import WORKER_MEMORY_MONITOR


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def handle_memory_pressure(
    *, monitor: Any = None, vector_jobs: Any = None, tool_cache: Any = None,
    clear_runtime_embeddings: Callable[[], dict[str, Any]] | None = None,
    level: str | None = None, used_percent: float | None = None,
    available_bytes: int | None = None,
) -> dict[str, Any]:
    """Führt die konfigurierte Druckreaktion aus und protokolliert sie.

    Alle Abhängigkeiten sind injizierbar, damit die Reaktion ohne echte
    Speichernot oder echte Hintergrundjobs testbar bleibt. Ohne messbaren
    Druck wird ausdrücklich keine Maßnahme behauptet.
    """
    active_monitor = monitor or WORKER_MEMORY_MONITOR
    system = dict(active_monitor.status().get("system") or {})
    if level is not None:
        system["level"] = str(level)
    if used_percent is not None:
        system["used_percent"] = float(used_percent)
    if available_bytes is not None:
        system["available_bytes"] = int(available_bytes)

    current_level = str(system.get("level") or "unknown").casefold()
    measured_percent = float(system.get("used_percent") or 0.0)
    free_bytes = _count(system.get("available_bytes"))
    result: dict[str, Any] = {
        "handled": False,
        "level": current_level,
        "used_percent": measured_percent,
        "available_bytes": free_bytes,
        "actions": [],
        "reason": "",
    }
    if not system.get("available") or current_level not in {"warning", "critical"}:
        result["reason"] = (
            "Speicherdruck nicht messbar" if not system.get("available")
            else "kein Speicherdruck"
        )
        return result

    actions: list[dict[str, Any]] = []

    def record(action: str, detail: str = "") -> None:
        row = active_monitor.record_pressure_action(
            level=current_level, action=action, detail=detail,
        )
        actions.append(row)

    cache = tool_cache
    if cache is None:
        from tool_result_cache import TOOL_RESULT_CACHE
        cache = TOOL_RESULT_CACHE
    before = cache.stats() if hasattr(cache, "stats") else {}
    cache.clear()
    after = cache.stats() if hasattr(cache, "stats") else {}
    freed = _count(before.get("bytes")) - _count(after.get("bytes"))
    record(
        "tool_result_cache_cleared",
        f"{_count(before.get('entries'))} Einträge, {freed} Byte freigegeben",
    )

    clear_embeddings = clear_runtime_embeddings
    if clear_embeddings is None:
        from platform_orchestration import clear_runtime_embedding_cache
        clear_embeddings = clear_runtime_embedding_cache
    embedding_stats = dict(clear_embeddings() or {})
    record(
        "runtime_embedding_cache_cleared",
        f"{_count(embedding_stats.get('entries'))} Einträge, "
        f"{_count(embedding_stats.get('bytes'))} Byte freigegeben",
    )

    if current_level == "critical":
        jobs = vector_jobs
        if jobs is None:
            from platform_orchestration import _VECTOR_INDEX_JOBS
            jobs = _VECTOR_INDEX_JOBS
        outcome = dict(jobs.cancel_for_memory_pressure() or {})
        cancelled = [str(job_id) for job_id in outcome.get("cancelled") or []]
        kept = [str(job_id) for job_id in outcome.get("kept") or []]
        preview = ", ".join(cancelled[:8]) or "keine"
        record(
            "vector_index_jobs_cancelled",
            f"{len(cancelled)} nicht-kritische Jobs abgebrochen ({preview}); "
            f"{len(kept)} kritische Jobs behalten",
        )
        result["cancelled_jobs"] = cancelled
        result["kept_jobs"] = kept

    result["handled"] = bool(actions)
    result["actions"] = actions
    return result


def install_default_pressure_handler(monitor: Any = None) -> None:
    """Verdrahtet die Druckreaktion mit dem zentralen Worker-Monitor."""
    (monitor or WORKER_MEMORY_MONITOR).register_pressure_handler(
        handle_memory_pressure,
    )
