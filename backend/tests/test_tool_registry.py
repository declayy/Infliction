from __future__ import annotations

import sys
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tool_registry import ToolRegistration, ToolRegistry
from tools import TOOL_REGISTRY
import tools
from schema_validation import validate_schema_definition
from tool_result_cache import ToolResultCache


class ToolRegistrySchemaTests(unittest.TestCase):
    def test_tool_result_cache_uses_exact_arguments_and_registration_version(self):
        cache = ToolResultCache(max_entries=2, max_bytes=1024, ttl_seconds=60)
        cache.put("windows_knowledge_search", 1, {"query": "RAM", "limit": 2}, "first")

        self.assertEqual(
            cache.get("windows_knowledge_search", 1, {"query": "RAM", "limit": 2}),
            "first",
        )
        self.assertIsNone(
            cache.get("windows_knowledge_search", 1, {"query": "RAM", "limit": 3})
        )
        self.assertIsNone(
            cache.get("windows_knowledge_search", 2, {"query": "RAM", "limit": 2})
        )

    def test_tool_result_cache_expires_and_evicts_within_budget(self):
        now = [0.0]
        cache = ToolResultCache(
            max_entries=1, max_bytes=8, ttl_seconds=2, clock=lambda: now[0],
        )
        cache.put("a", 1, {}, "1234")
        cache.put("b", 1, {}, "5678")

        self.assertIsNone(cache.get("a", 1, {}))
        self.assertEqual(cache.get("b", 1, {}), "5678")
        now[0] = 3.0
        self.assertIsNone(cache.get("b", 1, {}))

    def test_run_tool_caches_only_successful_allowlisted_deterministic_tools(self):
        with tempfile.TemporaryDirectory() as root:
            workspace = tools.Workspace(root)
            with mock.patch.object(
                tools, "windows_knowledge_search", return_value="cached result",
            ) as handler:
                tools.clear_tool_result_cache()
                first = tools.run_tool(
                    workspace, "windows_knowledge_search", {"query": "RAM", "limit": 2},
                )
                second = tools.run_tool(
                    workspace, "windows_knowledge_search", {"query": "RAM", "limit": 2},
                )

            self.assertEqual(first, (True, "cached result"))
            self.assertEqual(second, first)
            handler.assert_called_once()

    def test_coding_knowledge_search_is_registered_as_read_only(self):
        registration = TOOL_REGISTRY.get("coding_knowledge_search")

        self.assertIsNotNone(registration)
        self.assertIn("read_only", registration.capabilities)

    def test_run_tool_does_not_cache_failed_results(self):
        with tempfile.TemporaryDirectory() as root:
            workspace = tools.Workspace(root)
            with mock.patch.object(
                tools, "windows_knowledge_search",
                side_effect=[RuntimeError("temporary failure"), "later success"],
            ) as handler:
                tools.clear_tool_result_cache()
                a = tools.run_tool(
                    workspace, "windows_knowledge_search", {"query": "cache", "limit": 1},
                )
                b = tools.run_tool(
                    workspace, "windows_knowledge_search", {"query": "cache", "limit": 1},
                )

            self.assertFalse(a[0])
            self.assertEqual(b, (True, "later success"))
            self.assertEqual(handler.call_count, 2)

    def test_builtin_tool_schemas_remain_validated_in_test_suite(self):
        from tools import TOOL_SCHEMAS

        invalid = [
            schema["function"]["name"]
            for schema in TOOL_SCHEMAS
            if validate_schema_definition(schema["function"].get("parameters"))
        ]

        self.assertEqual(invalid, [])

    def test_agent_import_defers_optional_runtime_imports(self):
        script = (
            "import sys; import agent; "
            "assert 'jsonschema' not in sys.modules; "
            "assert 'referencing' not in sys.modules; "
            "assert 'aider_repo_map' not in sys.modules; print('deferred')"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=20,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("deferred", result.stdout)

    def test_registry_reports_invalid_arguments_against_registered_schema(self):
        error = TOOL_REGISTRY.validate_arguments("read_file", {})

        self.assertIn("path", error)

    def test_constructor_rejects_invalid_parameter_schema(self):
        schema = {"type": "function", "function": {
            "name": "custom", "parameters": {"type": "not-a-json-type"},
        }}
        with self.assertRaisesRegex(ValueError, "JSON-Schema"):
            ToolRegistry([schema], {"custom": lambda **_args: None})

    def test_dynamic_registration_rejects_invalid_parameter_schema(self):
        schema = {"type": "function", "function": {
            "name": "custom", "parameters": {"type": "not-a-json-type"},
        }}
        registration = ToolRegistration(
            name="custom", schema=schema, handler=lambda **_args: None,
            contract_version=1, capabilities=frozenset(),
        )
        with self.assertRaisesRegex(ValueError, "JSON-Schema"):
            ToolRegistry.from_registrations([registration])


if __name__ == "__main__":
    unittest.main()
