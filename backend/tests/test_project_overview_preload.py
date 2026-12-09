"""Generische Projekt-Analysen bekommen echten Dateiinhalt statt Fantasie."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent, _explicit_analysis_files, _overview_analysis_files
from tools import Workspace


class OverviewPreloadTests(unittest.TestCase):
    def test_binary_analysis_targets_are_not_preloaded_as_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dll = root / "Wldp.dll"
            dll.write_bytes(b"MZ\x00\x01")
            source = root / "notes.py"
            source.write_text("def f(): pass", encoding="utf-8")
            task = f"Analyze {dll} and compare with {source}"

            found = _explicit_analysis_files(task, Workspace(temp))

        self.assertEqual([path.name for path in found], ["notes.py"])

    def test_selects_only_small_top_level_text_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "research_notes.md").write_text("eins", encoding="utf-8")
            (root / "reverse_engineering_notes.md").write_text("zwei", encoding="utf-8")
            (root / "big.md").write_text("x" * 20_001, encoding="utf-8")
            (root / "core").mkdir()
            (root / "core" / "inner.md").write_text("drei", encoding="utf-8")
            found = _overview_analysis_files(
                "Analysiere das Projekt und sag mir kurz, was drin steht.",
                Workspace(temp),
            )
            self.assertEqual(
                [path.name for path in found],
                ["research_notes.md", "reverse_engineering_notes.md"],
            )

    def test_unrelated_tasks_do_not_preload_files(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "notes.md").write_text("eins", encoding="utf-8")
            self.assertEqual(
                _overview_analysis_files("Hallo, wie geht es dir?", Workspace(temp)),
                [],
            )

    def test_forced_context_contains_the_real_file_content(self):
        class CaptureModel:
            def __init__(self): self.messages = None

            async def stream_chat(self, **kwargs):
                self.messages = kwargs["messages"]
                yield {"kind": "content", "text": "Hier ist die Analyse."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Analysiere das Projekt und sag mir kurz, was drin steht."
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "notes.md").write_text(
                "ECHTER INHALT: nur hier vorhanden.", encoding="utf-8",
            )
            model = CaptureModel()
            agent = Agent(model, Workspace(temp), "test", reflections=False)

            async def consume():
                return [event async for event in agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]

            asyncio.run(consume())
        system = next(message["content"] for message in model.messages
                      if message["role"] == "system")
        self.assertIn("VORAB GELESENE DATEI", system)
        self.assertIn("notes.md", system)
        self.assertIn("ECHTER INHALT: nur hier vorhanden.", system)
