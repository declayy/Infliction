import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


BACKEND = Path(__file__).resolve().parents[1]


class ApiDocsGenerationTests(unittest.TestCase):
    def test_openapi_export_is_deterministic_and_check_detects_stale_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "openapi.json"
            command = [sys.executable, str(BACKEND / "generate_api_docs.py"), "--output", str(output)]

            generated = subprocess.run(command, cwd=BACKEND, capture_output=True, text=True)
            self.assertEqual(generated.returncode, 0, generated.stderr)
            schema = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(schema["info"]["title"], "Infliction")
            self.assertTrue(schema["paths"])

            checked = subprocess.run(command + ["--check"], cwd=BACKEND, capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr)

            output.write_text("{}\n", encoding="utf-8")
            stale = subprocess.run(command + ["--check"], cwd=BACKEND, capture_output=True, text=True)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("stale", stale.stderr.lower())


if __name__ == "__main__":
    unittest.main()
