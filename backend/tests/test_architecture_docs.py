import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import check_architecture_docs


class ArchitectureDocsFreshnessTests(unittest.TestCase):
    def test_fingerprint_tracks_documented_sources_but_ignores_unrelated_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "backend").mkdir()
            (root / "frontend").mkdir()
            source = root / "backend" / "agent.py"
            source.write_text("agent-v1", encoding="utf-8")
            (root / "backend" / "server.py").write_text("server-v1", encoding="utf-8")
            (root / "frontend" / "main.js").write_text("main-v1", encoding="utf-8")
            fingerprint = check_architecture_docs.source_fingerprint(root)

            (root / "unrelated.txt").write_text("noise", encoding="utf-8")
            self.assertEqual(check_architecture_docs.source_fingerprint(root), fingerprint)

            source.write_text("agent-v2", encoding="utf-8")
            self.assertNotEqual(check_architecture_docs.source_fingerprint(root), fingerprint)

    def test_architecture_marker_detects_stale_source_fingerprint(self):
        marker = check_architecture_docs.FINGERPRINT_PATTERN
        original = f"# Architecture\n\n{marker.format(fingerprint='a' * 64)}\n"
        updated = check_architecture_docs.replace_fingerprint(original, "b" * 64)

        self.assertNotEqual(updated, original)
        self.assertTrue(check_architecture_docs.has_current_fingerprint(updated, "b" * 64))
        self.assertFalse(check_architecture_docs.has_current_fingerprint(updated, "c" * 64))


if __name__ == "__main__":
    unittest.main()
