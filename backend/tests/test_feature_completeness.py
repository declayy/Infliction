"""Vollständigkeits-Verträge zwischen Schema, Implementierung und UI.

Diese Tests erkennen „Geisterfunktionen": Schema-Aktionen ohne Implementierung,
UI-Aktionen ohne Handler, Panels ohne Ziel und Frontend-Aufrufe ohne Route.
"""
from __future__ import annotations

import inspect
import json
import re
import tempfile
import unittest
from pathlib import Path

import analysis_policy
import tools

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend" / "renderer"


class FeatureCompletenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = {
            path: path.read_text(encoding="utf-8", errors="replace")
            for path in BACKEND.glob("*.py")
        }
        cls.all_source = "\n".join(cls.sources.values())
        cls.app = (FRONTEND / "app.js").read_text(encoding="utf-8")
        cls.html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        cls.server = (BACKEND / "server.py").read_text(encoding="utf-8")

    def test_tool_registry_is_bijective_and_grouped(self):
        names = [s["function"]["name"] for s in tools.TOOL_SCHEMAS]
        self.assertEqual(len(names), len(set(names)), "doppelte Tool-Namen")
        self.assertEqual(set(names), set(tools.TOOL_FUNCS), "Schema/Funktion weicht ab")
        for name in names:
            self.assertTrue(
                any(name in group for _, group in tools._TOOL_CATALOG_GROUPS),
                f"Tool ohne Kataloggruppe: {name}",
            )

    def test_every_schema_action_exists_in_implementation_source(self):
        missing = []
        checked = 0
        for schema in tools.TOOL_SCHEMAS:
            fn = schema["function"]
            name = fn["name"]
            enum = (fn.get("parameters", {}).get("properties", {})
                    .get("action", {}).get("enum", []))
            if not enum:
                continue
            candidates = []
            for path, source in self.sources.items():
                patterns = (
                    rf"def\s+{re.escape(name)}\s*\(",
                    rf"def\s+{re.escape(name)}_tool\s*\(",
                    rf'"{re.escape(name)}"\s*:',
                    rf"'{re.escape(name)}'\s*:",
                )
                if any(re.search(p, source) for p in patterns):
                    candidates.append(source)
            local = "\n".join(candidates) or self.all_source
            for action in enum:
                checked += 1
                if action not in local:
                    missing.append(f"{name}.{action}")
        self.assertGreater(checked, 200)
        self.assertEqual(missing, [], "Aktionen ohne Implementierung")

    def test_schema_parameters_match_python_signatures(self):
        """Jede Schema-Eigenschaft muss von der Funktion annehmbar sein."""
        problems = []
        for schema in tools.TOOL_SCHEMAS:
            spec = schema["function"]
            name = spec["name"]
            func = tools.TOOL_FUNCS[name]
            try:
                sig = inspect.signature(func)
            except (TypeError, ValueError) as exc:
                problems.append(f"{name}: Signatur nicht lesbar ({exc})")
                continue
            params = sig.parameters
            kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD
                         for p in params.values())
            props = set(spec.get("parameters", {}).get("properties", {}))
            for prop in sorted(props):
                if prop not in params and not kwargs:
                    problems.append(f"{name}.{prop}: nicht im Funktionskopf")
            # ws/context werden von run_tool injiziert und sind keine
            # Modellargumente.
            injected = {"ws", "context"}
            for pname, param in params.items():
                if param.kind in (inspect.Parameter.VAR_POSITIONAL,
                                  inspect.Parameter.VAR_KEYWORD):
                    continue
                if (param.default is inspect.Parameter.empty
                        and pname not in props and pname not in injected):
                    problems.append(f"{name}: Pflichtargument {pname} ohne Schema")
        self.assertEqual(problems, [], "Schema/Signatur weicht ab")

    def test_mutating_parallel_tools_have_action_guards(self):
        import sys
        if getattr(sys, "frozen", False):
            self.skipTest("Quelltext-Inspektion ist im eingefrorenen Paket nicht verfügbar")
        from platform_automation import READONLY_ACTIONS_BY_TOOL, parallel_tool

        allowed = tools.READONLY_PARALLEL_TOOLS & analysis_policy.MUTATING_TOOLS
        text = inspect.getsource(parallel_tool)
        self.assertTrue(text, "parallel_tool nicht lesbar")
        self.assertIn("READONLY_ACTIONS_BY_TOOL", text)
        self.assertEqual(
            sorted(allowed - set(READONLY_ACTIONS_BY_TOOL)), [],
            "mutierende Aktion ohne Guard",
        )

    def test_ui_actions_have_renderer_cases(self):
        start = self.app.find("async function handleUiAction(ev)")
        end = self.app.find("// ============================================================ INIT")
        self.assertGreater(start, 0)
        self.assertGreater(end, start)
        handler = self.app[start:end]
        missing = sorted(
            action for action in tools.UI_ACTIONS
            if f'"{action}"' not in handler and f"'{action}'" not in handler
        )
        self.assertEqual(missing, [], "UI-Aktionen ohne Handler")

    def test_frontend_ui_action_set_matches_backend(self):
        match = re.search(r"const UI_ACTIONS = new Set\(\[(.*?)\]\)", self.app, re.S)
        self.assertIsNotNone(match, "Renderer-UI-Aktionen nicht lesbar")
        frontend = set(re.findall(r'"([a-z_]+)"', match.group(1)))
        self.assertEqual(sorted(tools.UI_ACTIONS - frontend), [], "UI-Aktion fehlt im Renderer")

    def test_ui_panels_have_section_or_alias(self):
        sections = set(re.findall(r'id="panel-([a-z]+)"', self.html))
        match = re.search(r"PLATFORM_ALIASES = new Set\(\[(.*?)\]\)", self.app, re.S)
        aliases = set(re.findall(r'"([a-z]+)"', match.group(1))) if match else set()
        inspect_match = re.search(r"INSPECT_VIEWS = new Set\(\[(.*?)\]\)", self.app, re.S)
        aliases |= set(re.findall(r'"([a-z]+)"', inspect_match.group(1))) if inspect_match else set()
        # chat und projects werden von activatePanel() speziell behandelt.
        special = {"chat", "projects"}
        unmapped = sorted(tools.UI_PANELS - sections - aliases - special)
        self.assertEqual(unmapped, [], "Panel ohne Section/Alias")

    def test_readonly_tool_paths_run_without_exceptions(self):
        """Kleiner Laufzeit-Smoke über die wichtigsten Lese-Aktionen."""
        from tools import Workspace, run_tool

        with tempfile.TemporaryDirectory(prefix="infliction_contract_") as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
            ws = Workspace(tmp)
            calls = (
                ("analysis_contract", {}),
                ("tool_catalog", {}),
                ("list_dir", {}),
                ("read_file", {"path": "a.txt"}),
                ("grep", {"pattern": "alpha"}),
                ("system_tool", {"action": "info"}),
                ("task_tool", {"action": "list"}),
                ("context_tool", {"action": "list"}),
                ("parallel_tool", {"calls": json.dumps([
                    {"tool": "read_file", "args": {"path": "a.txt"}},
                    {"tool": "list_dir", "args": {}},
                ])}),
            )
            for name, args in calls:
                with self.subTest(tool=name):
                    ok, text = run_tool(ws, name, args)
                    self.assertTrue(ok, f"{name}: {text}")
                    self.assertTrue(str(text).strip(), f"{name}: leere Antwort")

    def test_frontend_api_calls_have_server_routes(self):
        calls = {path for _, path in re.findall(r'api\((["\'`])([^"\'`]+)\1', self.app)
                 if path.startswith("/api/")}
        routes = re.findall(
            r'@app\.(?:get|post|put|delete|patch)\(\s*["\']([^"\']+)["\']', self.server)
        missing = []
        for path in calls:
            normalized = path.split("?", 1)[0]
            normalized = re.sub(r"\$\{[^}]+\}", "[^/]+", normalized)
            normalized = re.sub(r"\{[^}]+\}", "[^/]+", normalized)
            if not any(re.fullmatch(normalized, route) for route in routes):
                missing.append(path)
        self.assertEqual(missing, [], "Frontend-Route ohne Server-Endpunkt")


if __name__ == "__main__":
    unittest.main()
