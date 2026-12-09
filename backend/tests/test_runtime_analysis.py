import json
import unittest

try:
    from backend.runtime_analysis import RuntimeAnalysisError, runtime_analyze
except ModuleNotFoundError:
    from runtime_analysis import RuntimeAnalysisError, runtime_analyze


class FakeReader:
    def list_processes(self):
        return [{"pid": 42, "ppid": 1, "name": "renamed-fixture.exe", "threads": 2}]

    def process_path(self, pid):
        return r"C:\Study\agent\current-process.exe"

    def list_modules(self, pid):
        return [{"name": "fixture.exe", "base": 4096, "size": 4096, "path": "fixture.exe"}]

    def query_regions(self, pid):
        return []

    def read(self, pid, address, size):
        return b"fixture"[:size]


class TestRuntimeAnalysis(unittest.TestCase):
    def setUp(self):
        self.reader = FakeReader()

    def test_invalid_action_raises(self):
        with self.assertRaises(RuntimeAnalysisError):
            runtime_analyze("invalid", target=42, reader=self.reader)

    def test_process_listing_uses_read_only_text_contract(self):
        result = runtime_analyze("processes", reader=self.reader)
        self.assertIn("PID      42", result)
        self.assertIn("fixture.exe", result)
        self.assertIn("read-only", result)

    def test_module_listing_uses_explicit_target(self):
        result = runtime_analyze("modules", target=42, reader=self.reader)
        self.assertIn("Module in PID 42", result)
        self.assertIn("fixture.exe", result)

    def test_module_listing_resolves_process_by_image_path_after_name_change(self):
        result = runtime_analyze(
            "modules", target="c:/study/agent/current-process.exe", reader=self.reader,
        )
        self.assertIn("Module in PID 42", result)

    def test_read_requires_an_explicit_address(self):
        with self.assertRaisesRegex(RuntimeAnalysisError, "address"):
            runtime_analyze("read", target=42, reader=self.reader)

    def test_capability_manifest_reports_read_only_contract(self):
        result = runtime_analyze("capabilities")
        self.assertIn("read-only", result)
        self.assertIn("write", result)
        self.assertIn("keinen Unlock-Pfad", result)

    def test_structured_region_result_is_valid_json(self):
        result = runtime_analyze("structured", target=42, reader=self.reader)
        parsed = json.loads(result)
        self.assertEqual(parsed["action"], "regions")
        self.assertEqual(parsed["success"], True)
        self.assertEqual(parsed["rows"], [])


if __name__ == "__main__":
    unittest.main()
