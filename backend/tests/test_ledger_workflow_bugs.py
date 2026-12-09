"""Regressionen zu den aus echten Laeufen gemeldeten Workflow-Fehlern.

Die Faelle stammen aus `ledger_report_jetzt.txt` / `dump_new_runs.txt` und
wurden rein lesend analysiert. Hier werden nur die eigenen Fixes geprueft.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (  # noqa: E402
    MAX_ANNOUNCEMENT_RECOVERIES,
    _is_creation_claim,
    _refresh_read_counts_after_tool,
    _unwritten_file_mentions,
)


class LedgerWorkflowBugTests(unittest.TestCase):
    def test_unrelated_mutation_clears_stale_read_counts(self):
        counts = {"features.cpp": 3, "main.cpp": 2}
        _refresh_read_counts_after_tool(counts, "write_file")
        self.assertEqual(counts, {})

    def test_readonly_tool_keeps_read_counts(self):
        counts = {"features.cpp": 3}
        _refresh_read_counts_after_tool(counts, "read_file")
        self.assertEqual(counts, {"features.cpp": 3})

    def test_descriptive_implementiert_ist_is_not_a_creation_claim(self):
        answer = "Ich habe nur geschaut, wie ESP in Features.cpp implementiert ist."
        claimed, suggested = _unwritten_file_mentions(answer, set())
        self.assertEqual(claimed, [])
        self.assertEqual(suggested, [])

    def test_direct_creation_claim_still_detected(self):
        answer = "Ich habe Features.cpp erstellt."
        claimed, _ = _unwritten_file_mentions(answer, set())
        self.assertIn("Features.cpp", claimed)
        self.assertTrue(_is_creation_claim(answer, "Features.cpp"))
        self.assertFalse(_is_creation_claim(
            "Features.cpp, wie ESP implementiert ist", "Features.cpp"))

    def test_removal_claim_with_intervening_words_is_detected(self):
        # Echter Befund aus Run 1c238151c1054c44ab1fc38a4a0dbbd8:
        # Nur Menu.cpp wurde geschrieben, die Antwort behauptete aber
        # zusaetzlich eine Aenderung an Features.cpp.
        answer = (
            "Entfernte redundante Code-Schnipsel aus `Features.cpp` "
            "(die dort verbliebene `RenderMenu()`-Implementierung war nur ein Platzhalter)"
        )
        claimed, _ = _unwritten_file_mentions(answer, {"Menu.cpp"})
        self.assertEqual(claimed, ["Features.cpp"])

    def test_optional_addition_is_not_a_claim(self):
        answer = "Optional: Ein `Evasion.h` mit Makros koennte hinzugefuegt werden."
        claimed, suggested = _unwritten_file_mentions(answer, set())
        self.assertEqual(claimed, [])
        self.assertIn("Evasion.h", suggested)

    def test_announcement_recovery_is_bounded(self):
        # Drei identische Analyse-Ankuendigungen haben den Lauf frueher
        # blockiert; nach zwei Versuchen wird jetzt hart gestoppt.
        self.assertEqual(MAX_ANNOUNCEMENT_RECOVERIES, 2)


if __name__ == "__main__":
    unittest.main()
