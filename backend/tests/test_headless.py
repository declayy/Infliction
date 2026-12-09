"""Tests fuer den Headless-Modus (CLI, Workspace-Aufloesung)."""
from __future__ import annotations

import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from headless import build_parser, main


class HeadlessTests(unittest.TestCase):
    def test_parser_defaults(self):
        args = build_parser().parse_args(["--message", "test", "--workspace", "."])
        self.assertEqual(args.message, "test")
        from agent import DEFAULT_MODEL
        self.assertEqual(args.model, DEFAULT_MODEL)
        self.assertEqual(args.num_ctx, 32768)
        self.assertFalse(args.think)
        self.assertFalse(args.plan_mode)

    def test_parser_plan_and_nothink(self):
        args = build_parser().parse_args([
            "--message", "test", "--workspace", ".", "--plan-mode", "--no-think",
        ])
        self.assertTrue(args.plan_mode)
        self.assertTrue(args.no_think)

    def test_workspace_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            from headless import _resolve_workspace
            ws, pid, store = _resolve_workspace(type(
                "Args", (), {"workspace": tmp, "project": None}
            )())
            self.assertEqual(Path(ws.root).resolve(), Path(tmp).resolve())
            self.assertIsNone(pid)
            self.assertIsNone(store)

    def test_missing_workspace_returns_argument_error_instead_of_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nicht-vorhanden"
            self.assertEqual(
                main(["--message", "test", "--workspace", str(missing)]), 2
            )

    def test_empty_message_returns_error_code(self):
        self.assertEqual(main(["--message", "   ", "--workspace", "."]), 2)

    def test_headless_run_reports_errors_and_empty_completion_as_failure(self):
        from headless import run
        import asyncio

        class ErrorAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, *args, **kwargs):
                yield {"type": "error", "message": "Tool call was truncated."}
                yield {"type": "final", "text": "(leere Antwort)", "gaps": 1}
                yield {"type": "done", "text": "(leere Antwort)"}

        with tempfile.TemporaryDirectory() as tmp, patch("agent.Agent", ErrorAgent):
            args = build_parser().parse_args([
                "--message", "Analyze sample.dll", "--workspace", tmp,
            ])
            self.assertEqual(asyncio.run(run(args, StringIO())), 1)

    def test_headless_run_returns_failure_when_final_event_reports_gaps(self):
        from headless import run
        import asyncio

        class GappedAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, *args, **kwargs):
                yield {"type": "final", "text": "Partial analysis", "gaps": 2}
                yield {"type": "done", "text": "Partial analysis"}

        with tempfile.TemporaryDirectory() as tmp, patch("agent.Agent", GappedAgent):
            args = build_parser().parse_args([
                "--message", "Analyze sample.dll", "--workspace", tmp,
            ])
            self.assertEqual(asyncio.run(run(args, StringIO())), 1)


if __name__ == "__main__":
    unittest.main()
