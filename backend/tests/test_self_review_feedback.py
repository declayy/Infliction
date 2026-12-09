"""Regression: verifizierte Self-Review-Funde kommen im naechsten Lauf an."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import _latest_verified_self_review  # noqa: E402


def _tool_message(findings):
    payload = {"findings": findings, "rejected": []}
    marker = json.dumps({
        "__infliction_ui__": {
            "action": "show_self_review",
            "args": {"payload": payload, "own": True},
        },
        "message": "Befunde",
    }, ensure_ascii=False)
    return {"role": "tool", "name": "self_review", "content": "Befunde\n" + marker}


class SelfReviewFeedbackTests(unittest.TestCase):
    def test_verified_finding_is_extracted_with_file_and_line(self):
        messages = [_tool_message([{
            "file": "backend/agent.py", "line": 10285,
            "category": "logik", "claim": "falsche Fehlerklassifikation",
            "fix": "Sentinels als recovery_hint behandeln", "verified": True,
        }])]
        feedback = _latest_verified_self_review(messages)
        self.assertIn("backend/agent.py:10285", feedback)
        self.assertIn("falsche Fehlerklassifikation", feedback)
        self.assertIn("Fix: Sentinels", feedback)

    def test_no_self_review_message_returns_empty(self):
        self.assertEqual(_latest_verified_self_review([
            {"role": "tool", "name": "read_file", "content": "..."},
        ]), "")

    def test_feedback_marker_is_stripped_from_storage(self):
        from agent import _strip_injected_system_context

        content = "SYSTEM\n\nSELF-REVIEW-FEEDBACK (verifiziert):\n- agent.py:1 Befund\n"
        self.assertNotIn("SELF-REVIEW-FEEDBACK", _strip_injected_system_context(content))


if __name__ == "__main__":
    unittest.main()
