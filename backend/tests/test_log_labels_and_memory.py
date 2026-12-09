"""Regressionen fuer korrekte Log-Beschriftung und Projektgedaechtnis."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import _auto_memory_digest, _PROJECT_OVERVIEW_INTENT  # noqa: E402
from project_memory import append_memory, memory_path  # noqa: E402


class LogLabelAndMemoryTests(unittest.TestCase):
    def test_analysis_intent_includes_real_user_phrasings(self):
        for task in (
            "Jetzt analysier die funktionalität",
            "Analysier die Funktionalität nach Verbesserungen",
            "Analysiere die Struktur des Projekts",
            "Lies das Projekt doch ein mal vollständig? Alle Dateien ein mal lesen",
        ):
            with self.subTest(task=task):
                self.assertTrue(_PROJECT_OVERVIEW_INTENT.search(task), task)

    def test_auto_memory_digest_is_bounded_and_stable(self):
        digest = _auto_memory_digest("Analysiere das Projekt", "X" * 9000)
        self.assertIn("Auftrag: Analysiere das Projekt", digest)
        self.assertIn("Ergebnis:", digest)
        self.assertLessEqual(len(digest), 1900)

    def test_analysis_digest_is_persisted_to_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            digest = _auto_memory_digest(
                "Analysiere das Projekt", "Das Projekt enthaelt CFramework und Cheat.",
            )
            ok, reason = append_memory(temp, digest)
            self.assertTrue(ok, reason)
            path = memory_path(temp)
            self.assertTrue(path.is_file())
            self.assertIn("CFramework", path.read_text(encoding="utf-8"))

    def test_internal_recovery_hint_text_is_not_called_a_model_error(self):
        """Die Ledger-Botschaft darf interne Erkennung nicht als Providerfehler labeln."""
        source = Path(__file__).resolve().parents[1].joinpath("agent.py").read_text(
            encoding="utf-8",
        )
        self.assertIn("Interne Recovery-Erkennung:", source)
        self.assertIn("recovery_hint", source)
        self.assertIn("durch fit_context (PreCompact-Hook konsultiert)", source)


if __name__ == "__main__":
    unittest.main()
