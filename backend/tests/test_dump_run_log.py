"""Regression: Diagnose-Helfer darf an Windows-Konolenzaeichen nicht scheitern."""
import importlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dump_run_log  # noqa: E402


class _RecordingStream(io.StringIO):
    def __init__(self):
        super().__init__()
        self.reconfigure_calls = []

    def reconfigure(self, **kwargs):
        self.reconfigure_calls.append(kwargs)


class DumpRunLogEncodingTest(unittest.TestCase):
    def test_stdout_and_stderr_are_reconfigured_to_utf8(self):
        original_out, original_err = sys.stdout, sys.stderr
        out, err = _RecordingStream(), _RecordingStream()
        sys.stdout, sys.stderr = out, err
        try:
            importlib.reload(dump_run_log)
        finally:
            sys.stdout, sys.stderr = original_out, original_err
        expected = {"encoding": "utf-8", "errors": "replace"}
        self.assertIn(expected, out.reconfigure_calls)
        self.assertIn(expected, err.reconfigure_calls)


if __name__ == "__main__":
    unittest.main()
