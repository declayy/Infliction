"""Regressionen fuer RAM-Verbrauch und Speicherdruck pro Worker."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from worker_memory_monitor import WorkerMemoryMonitor

MIB = 1024 * 1024


class FakeProcess:
    def __init__(self, pid, rss, children=()):
        self.pid = pid
        self._rss = rss
        self._children = list(children)

    def memory_info(self):
        return SimpleNamespace(rss=self._rss)

    def children(self, recursive=True):
        del recursive
        return self._children


class FakePsutil:
    NoSuchProcess = type("NoSuchProcess", (Exception,), {})
    AccessDenied = type("AccessDenied", (Exception,), {})

    def __init__(self, memories, processes=None):
        self._memories = list(memories)
        self._processes = dict(processes or {})

    def virtual_memory(self):
        return self._memories.pop(0) if len(self._memories) > 1 else self._memories[0]

    def Process(self, pid):
        return self._processes[int(pid)]


def memory(total_mib, available_mib, percent):
    return SimpleNamespace(
        total=total_mib * MIB,
        available=available_mib * MIB,
        percent=percent,
    )


class WorkerMemoryMonitorTests(unittest.TestCase):
    def test_register_sample_and_finish_track_per_worker_rss_and_peaks(self):
        psutil = FakePsutil(
            [memory(4096, 3000, 26.7), memory(4096, 1200, 70.7)],
            {11: FakeProcess(11, 128 * MIB), 22: FakeProcess(22, 64 * MIB)},
        )
        monitor = WorkerMemoryMonitor(psutil_module=psutil)

        monitor.register(
            "idx-1", kind="vector-index", label="Indexlauf", pid=11,
            shared_process=True,
        )
        monitor.register(
            "proc-22", kind="process", label="werkzeug.exe", pid=22,
        )
        first = monitor.sample("idx-1")
        psutil._processes[11] = FakeProcess(11, 96 * MIB)
        psutil._processes[22] = FakeProcess(22, 256 * MIB)
        second = monitor.sample("idx-1")
        process_sample = monitor.sample("proc-22")

        self.assertEqual(first["rss_bytes"], 128 * MIB)
        self.assertEqual(first["peak_rss_bytes"], 128 * MIB)
        self.assertEqual(second["rss_bytes"], 96 * MIB)
        self.assertEqual(second["peak_rss_bytes"], 128 * MIB)
        self.assertEqual(second["sample_count"], 2)
        self.assertEqual(process_sample["peak_rss_bytes"], 256 * MIB)

        monitor.finish("idx-1", result="succeeded")
        status = monitor.status()
        self.assertEqual(status["active_workers"], 1)
        self.assertEqual(status["finished_workers"], 1)
        finished = next(
            worker for worker in status["workers"]
            if worker["worker_id"] == "idx-1"
        )
        self.assertEqual(finished["state"], "finished")
        self.assertEqual(finished["result"], "succeeded")
        self.assertEqual(finished["peak_rss_bytes"], 128 * MIB)

    def test_pressure_levels_use_configured_thresholds_and_keep_extremes(self):
        psutil = FakePsutil([
            memory(4096, 4096, 0.0),
            memory(4096, 614, 85.0),
            memory(4096, 328, 92.0),
        ])
        monitor = WorkerMemoryMonitor(psutil_module=psutil)
        monitor.register("worker", kind="agent", pid=7, shared_process=True)
        psutil._processes = {7: FakeProcess(7, 32 * MIB)}
        with patch.dict(os.environ, {
            "INFLICTION_RAM_PRESSURE_WARNING_PERCENT": "80",
            "INFLICTION_RAM_PRESSURE_CRITICAL_PERCENT": "92",
        }):
            normal = monitor.sample("worker")["system"]
            warning = monitor.sample("worker")["system"]
            critical = monitor.sample("worker")["system"]

        self.assertEqual(normal["level"], "normal")
        self.assertEqual(warning["level"], "warning")
        self.assertEqual(critical["level"], "critical")
        self.assertEqual(critical["peak_used_percent"], 92.0)
        self.assertEqual(critical["lowest_available_bytes"], 328 * MIB)

    def test_external_record_updates_process_worker_without_remasuring(self):
        monitor = WorkerMemoryMonitor(
            psutil_module=FakePsutil([memory(4096, 2048, 50.0)]),
        )
        monitor.record_external(
            "proc-77", kind="process", label="helper.exe", pid=77,
            rss_bytes=321 * MIB,
        )
        worker = monitor.status()["workers"][0]
        self.assertEqual(worker["rss_bytes"], 321 * MIB)
        self.assertEqual(worker["peak_rss_bytes"], 321 * MIB)
        self.assertEqual(worker["sample_count"], 1)
        self.assertEqual(worker["pid"], 77)
        self.assertTrue(worker["complete"])

    def test_missing_psutil_reports_measurement_unavailable(self):
        monitor = WorkerMemoryMonitor(psutil_module=None)
        monitor.register("worker", kind="agent", pid=7, shared_process=True)
        with patch("builtins.__import__", side_effect=ImportError):
            sample = monitor.sample("worker")
            status = monitor.status()
        self.assertFalse(status["system"]["available"])
        self.assertIsNone(sample["rss_bytes"])
        self.assertIn("psutil", sample["measurement_error"])

    def test_registry_is_bounded_and_rejects_invalid_identifiers(self):
        monitor = WorkerMemoryMonitor(
            psutil_module=FakePsutil([memory(4096, 2048, 50.0)]),
            max_workers=2,
        )
        with self.assertRaises(ValueError):
            monitor.register("", kind="agent", pid=1)
        with self.assertRaises(ValueError):
            monitor.register("worker", kind="", pid=1)
        for index in range(4):
            worker_id = f"worker-{index}"
            monitor.register(worker_id, kind="agent", pid=index + 1)
            monitor.finish(worker_id)
        workers = monitor.status()["workers"]
        self.assertLessEqual(len(workers), 2)
        self.assertEqual(
            [worker["worker_id"] for worker in workers],
            ["worker-3", "worker-2"],
        )


if __name__ == "__main__":
    unittest.main()
