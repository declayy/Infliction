from __future__ import annotations

import threading
import time
import tempfile
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools


class CancellableSubprocessTests(unittest.TestCase):
    def test_cancel_event_terminates_running_child_process(self):
        cancel = threading.Event()
        timer = threading.Timer(0.25, cancel.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(tools.ToolProcessCancelled) as caught:
                tools._run_subprocess_cancellable(
                    [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
                    timeout=10,
                    capture_output=True,
                    text=True,
                    cancel_event=cancel,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 4)
        self.assertIn("ready", caught.exception.stdout)

    def test_pre_cancelled_process_never_starts(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(tools.ToolProcessCancelled):
            tools._run_subprocess_cancellable(
                [sys.executable, "-c", "pass"], timeout=10, cancel_event=cancel,
            )

    def test_timeout_terminates_child_and_retains_captured_output(self):
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            tools._run_subprocess_cancellable(
                [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
                timeout=0.4,
                capture_output=True,
                text=True,
            )

        self.assertLess(time.monotonic() - started, 4)
        self.assertIn("ready", caught.exception.output)

    def test_run_tests_terminates_child_after_agent_cancel(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_slow.py").write_text(
                "import time\n"
                "import unittest\n"
                "class SlowTest(unittest.TestCase):\n"
                "    def test_wait(self):\n"
                "        time.sleep(30)\n",
                encoding="utf-8",
            )
            cancel = threading.Event()
            timer = threading.Timer(0.7, cancel.set)
            timer.start()
            started = time.monotonic()
            try:
                ok, output = tools.run_tool(
                    tools.Workspace(root), "run_tests", {"path": "tests"},
                    context=tools.ToolContext(cancel_event=cancel),
                )
            finally:
                timer.cancel()

        self.assertFalse(ok)
        self.assertIn("TESTS ABGEBROCHEN", output)
        self.assertLess(time.monotonic() - started, 5)

    def test_agent_cancel_event_is_shared_with_tool_context(self):
        from agent import Agent

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), tools.Workspace(temp), "test", reflections=False)
            agent.request_cancel()

            self.assertIs(agent._tool_context.cancel_event, agent._cancel_requested)
            self.assertTrue(agent._tool_context.cancel_event.is_set())


if __name__ == "__main__":
    unittest.main()

