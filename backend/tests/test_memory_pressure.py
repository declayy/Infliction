"""Regressionen zur Reaktion auf erkannten RAM-Speicherdruck."""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worker_memory_monitor import WorkerMemoryMonitor  # noqa: E402
import memory_pressure  # noqa: E402 - fehlt in der Rotphase bewusst


class FakeMemory(types.SimpleNamespace):
    def __init__(self, percent: float) -> None:
        super().__init__()
        self.percent = percent
        self.total = 16 * 1024 ** 3
        self.available = int(self.total * (100.0 - percent) / 100.0)

    def virtual_memory(self):
        return types.SimpleNamespace(
            total=self.total, available=self.available, percent=self.percent,
        )


class FakeToolCache:
    def __init__(self) -> None:
        self.entries = 4
        self.bytes = 2048
        self.cleared = 0

    def stats(self) -> dict[str, int]:
        return {"entries": self.entries, "bytes": self.bytes}

    def clear(self) -> None:
        self.cleared += 1
        self.entries = 0
        self.bytes = 0


class FakeVectorJobs:
    def __init__(self, cancelled: list[str] | None = None) -> None:
        self.calls = 0
        self.cancelled = cancelled or []

    def cancel_for_memory_pressure(self) -> dict[str, list[str]]:
        self.calls += 1
        return {"cancelled": self.cancelled, "kept": []}


class MemoryPressureTests(unittest.TestCase):
    def _monitor(self, percent: float) -> WorkerMemoryMonitor:
        monitor = WorkerMemoryMonitor(psutil_module=FakeMemory(percent))
        monitor.register("probe", kind="test")
        monitor.sample("probe")
        return monitor

    def test_critical_pressure_clears_caches_and_cancels_noncritical_index_jobs(self):
        monitor = self._monitor(93.0)
        cache = FakeToolCache()
        jobs = FakeVectorJobs(["IDX-low", "IDX-normal"])
        cleared = {"calls": 0}

        def clear_embeddings() -> dict[str, int]:
            cleared["calls"] += 1
            return {"entries": 3, "bytes": 4096}

        result = memory_pressure.handle_memory_pressure(
            monitor=monitor, vector_jobs=jobs, tool_cache=cache,
            clear_runtime_embeddings=clear_embeddings,
        )

        self.assertEqual(result["level"], "critical")
        self.assertTrue(result["handled"])
        self.assertEqual(cache.cleared, 1)
        self.assertEqual(cleared["calls"], 1)
        self.assertEqual(jobs.calls, 1)
        actions = [row["action"] for row in result["actions"]]
        self.assertIn("tool_result_cache_cleared", actions)
        self.assertIn("runtime_embedding_cache_cleared", actions)
        self.assertIn("vector_index_jobs_cancelled", actions)
        recorded = [row["action"] for row in monitor.status()["pressure_actions"]]
        self.assertEqual(recorded, actions)

    def test_warning_pressure_clears_caches_but_does_not_cancel_jobs(self):
        monitor = self._monitor(85.0)
        cache = FakeToolCache()
        jobs = FakeVectorJobs(["IDX-should-not-be-cancelled"])

        result = memory_pressure.handle_memory_pressure(
            monitor=monitor, vector_jobs=jobs, tool_cache=cache,
            clear_runtime_embeddings=lambda: {"entries": 1, "bytes": 64},
        )

        self.assertEqual(result["level"], "warning")
        self.assertEqual(cache.cleared, 1)
        self.assertEqual(jobs.calls, 0)
        actions = [row["action"] for row in result["actions"]]
        self.assertNotIn("vector_index_jobs_cancelled", actions)

    def test_monitor_invokes_registered_handler_on_level_change_only(self):
        memory = FakeMemory(85.0)
        monitor = WorkerMemoryMonitor(psutil_module=memory)
        seen: list[dict[str, object]] = []
        monitor.register_pressure_handler(lambda **kwargs: seen.append(kwargs))
        monitor.register("first", kind="test")
        monitor.register("second", kind="test")
        monitor.register("third", kind="test")

        monitor.sample("first")
        monitor.sample("second")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["level"], "warning")
        self.assertAlmostEqual(float(seen[0]["used_percent"]), 85.0)

        memory.percent = 93.0
        monitor.sample("third")
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[-1]["level"], "critical")

    def test_unmeasurable_pressure_does_not_claim_any_action(self):
        monitor = WorkerMemoryMonitor(psutil_module=None)
        cache = FakeToolCache()
        jobs = FakeVectorJobs()

        result = memory_pressure.handle_memory_pressure(
            monitor=monitor, vector_jobs=jobs, tool_cache=cache,
            clear_runtime_embeddings=lambda: {"entries": 0, "bytes": 0},
        )

        self.assertFalse(result["handled"])
        self.assertEqual(result["actions"], [])
        self.assertEqual(cache.cleared, 0)
        self.assertEqual(jobs.calls, 0)
        self.assertEqual(monitor.status()["pressure_actions"], [])


if __name__ == "__main__":
    unittest.main()
