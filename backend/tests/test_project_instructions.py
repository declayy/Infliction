from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import Agent
from project_instructions import _project_instruction_files, collect_project_instructions
from tools import Workspace


class ProjectInstructionTests(unittest.TestCase):
    def test_drive_root_never_triggers_recursive_instruction_scan(self):
        root = Path(Path.cwd().anchor)
        with patch("project_instructions.os.walk", side_effect=AssertionError("recursive scan")):
            files = _project_instruction_files(root)
        self.assertTrue(all(path.parent == root for path in files))

    def test_loads_global_root_and_nested_rules_in_precedence_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            root = base / "project"
            (home / ".codex").mkdir(parents=True)
            (home / ".claude").mkdir(parents=True)
            (root / "src" / "ui").mkdir(parents=True)
            (home / ".codex" / "AGENTS.md").write_text("global codex", encoding="utf-8")
            (home / ".claude" / "CLAUDE.md").write_text("global claude", encoding="utf-8")
            (root / "AGENTS.md").write_text("root rules", encoding="utf-8")
            (root / "src" / "AGENTS.md").write_text("source rules", encoding="utf-8")
            (root / "src" / "ui" / "CLAUDE.md").write_text("ui rules", encoding="utf-8")

            result = collect_project_instructions(root, home=home)

            positions = [result.index(value) for value in (
                "global codex", "global claude", "root rules", "source rules", "ui rules"
            )]
            self.assertEqual(positions, sorted(positions))
            self.assertIn("scope: src/ui", result)

    def test_skips_files_outside_project_and_caps_total_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "project"
            (root / "node_modules" / "dep").mkdir(parents=True)
            (root / "AGENTS.md").write_text("R" * 1000, encoding="utf-8")
            (root / "node_modules" / "dep" / "AGENTS.md").write_text("SHOULD NOT LOAD", encoding="utf-8")
            outside = base / "outside"
            outside.mkdir()
            (outside / "CLAUDE.md").write_text("OUTSIDE", encoding="utf-8")
            link = root / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                pass

            result = collect_project_instructions(root, home=base / "empty", max_chars=256)

            self.assertLessEqual(len(result), 256)
            self.assertIn("[instruction truncated", result)
            self.assertNotIn("SHOULD NOT LOAD", result)
            self.assertNotIn("OUTSIDE", result)

    def test_empty_instruction_set_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            self.assertEqual(collect_project_instructions(root, home=Path(tmp) / "home"), "")


class ProjectInstructionAgentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_instructions_reach_the_real_agent_model_call(self):
        class Model:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "Regeln geladen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "ui").mkdir(parents=True)
            (root / "AGENTS.md").write_text("Use the project formatter.", encoding="utf-8")
            (root / "src" / "ui" / "CLAUDE.md").write_text(
                "Keep UI labels in German.", encoding="utf-8"
            )
            model = Model()
            agent = Agent(model, Workspace(root), "test", reflections=False)
            task = "Summarize the project instruction files."
            async for _ in agent.run([{"role": "user", "content": task}], task, persist=False):
                pass

        messages = model.calls[0]["messages"]
        system_text = "\n".join(
            str(message.get("content") or "")
            for message in messages if message.get("role") == "system"
        )
        self.assertIn("Use the project formatter.", system_text)
        self.assertIn("Keep UI labels in German.", system_text)


if __name__ == "__main__":
    unittest.main()
