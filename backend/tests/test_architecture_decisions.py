from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from architecture_decisions import (
    create_decision_record, get_decision_record, list_decision_records,
)


class ArchitectureDecisionTests(unittest.TestCase):
    def create(self, root: Path, **overrides):
        values = {
            "title": "Store agent decisions",
            "context": "Decisions otherwise disappear between sessions.",
            "decision": "Keep one Markdown record per decision.",
            "alternatives": "Use chat history; use an external database.",
            "rationale": "Workspace-local files are portable and inspectable.",
            "consequences": "Records can be searched with normal file tools.",
            "status": "accepted",
        }
        values.update(overrides)
        return create_decision_record(root, **values)

    def test_created_record_contains_all_sections_and_is_searchable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok, message, record_id = self.create(root)

            self.assertTrue(ok, message)
            self.assertIsNotNone(record_id)
            content = get_decision_record(root, record_id)
            rows = list_decision_records(root, query="portable")

        self.assertIn("## Context", content)
        self.assertIn("## Decision", content)
        self.assertIn("## Alternatives", content)
        self.assertIn("## Rationale", content)
        self.assertIn("## Consequences", content)
        self.assertEqual(rows[0]["id"], record_id)
        self.assertEqual(rows[0]["status"], "accepted")

    def test_create_rejects_missing_sections_and_unknown_superseding_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing, _, missing_id = self.create(root, rationale="")
            unknown, message, unknown_id = self.create(root, supersedes="ADR-20260101-DEADBEEF")

        self.assertFalse(missing)
        self.assertIsNone(missing_id)
        self.assertFalse(unknown)
        self.assertIn("supersedes", message.casefold())
        self.assertIsNone(unknown_id)
        self.assertEqual(list_decision_records(root), [])

    def test_record_ids_are_validated_before_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(get_decision_record(Path(tmp), "../../outside"))

    def test_tool_creates_and_reads_workspace_record(self):
        from tools import Workspace, run_tool

        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            created, message = run_tool(ws, "decision_record_tool", {
                "action": "create", "title": "Persist decisions",
                "decision_context": "Architecture choices need history.",
                "decision": "Write an ADR Markdown file.",
                "alternatives": "Keep only chat history.",
                "rationale": "It can be reviewed later.",
                "consequences": "One file per decision.",
                "status": "accepted",
            })
            record_id = message.split("ADR ", 1)[1].split(" ", 1)[0]
            read, content = run_tool(ws, "decision_record_tool", {
                "action": "get", "record_id": record_id,
            })

        self.assertTrue(created)
        self.assertTrue(read)
        self.assertIn("# " + record_id, content)
        self.assertIn("## Alternatives", content)


if __name__ == "__main__":
    unittest.main()
