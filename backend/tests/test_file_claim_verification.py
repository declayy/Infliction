"""Regression: Dateibehauptungen in der Antwort gegen echte Writes pruefen."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import _unwritten_file_mentions  # noqa: E402


class FileClaimVerificationTests(unittest.TestCase):
    def test_optional_file_is_reported_as_not_created(self):
        answer = (
            "Ich habe Features.cpp angepasst. Optional: Ein `Evasion.h` mit Makros "
            "koennte hinzugefuegt werden, ist aber nicht zwingend."
        )
        claimed, suggested = _unwritten_file_mentions(
            answer, {"CFramework/Cheat/Features.cpp"},
        )
        self.assertEqual(claimed, [])
        self.assertIn("Evasion.h", suggested)

    def test_false_creation_claim_is_detected(self):
        answer = "Ich habe `Evasion.h` erstellt und damit die Evasion ergaenzt."
        claimed, suggested = _unwritten_file_mentions(answer, set())
        self.assertIn("Evasion.h", claimed)
        self.assertNotIn("Evasion.h", suggested)

    def test_successfully_written_file_is_not_flagged(self):
        answer = "Ich habe `Overlay.h` geschrieben."
        claimed, suggested = _unwritten_file_mentions(answer, {"Overlay.h"})
        self.assertEqual((claimed, suggested), ([], []))

    def test_explicit_path_must_match_written_path(self):
        answer = "Ich habe `src/foo.py` erstellt."
        claimed, _ = _unwritten_file_mentions(answer, {"other/foo.py"})
        self.assertIn("src/foo.py", claimed)

    def test_explicit_path_with_matching_write_is_not_flagged(self):
        answer = "Ich habe `src/foo.py` erstellt."
        claimed, _ = _unwritten_file_mentions(answer, {"src/foo.py"})
        self.assertEqual(claimed, [])


if __name__ == "__main__":
    unittest.main()
