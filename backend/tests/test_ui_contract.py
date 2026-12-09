"""Vertrag zwischen Backend-Whitelists und Renderer-Whitelists.

Das Backend erzeugt `ui_action`-Events, der Renderer setzt sie um. Wenn eine
Seite auseinanderlaeuft, verpufft die Aktion still - genau das soll dieser
Test verhindern. Er liest die Whitelists direkt aus dem ausgelieferten JS,
damit auch ein Build mit veralteter Kopie auffaellt.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import UI_ACTIONS, UI_PANELS, run_tool, take_ui_action, ui_result, Workspace  # noqa: E402

RENDERER = Path(__file__).resolve().parents[2] / "frontend" / "renderer" / "app.js"


def _js_set(source: str, name: str) -> set[str]:
    match = re.search(
        r"const\s+" + re.escape(name) + r"\s*=\s*new\s+Set\(\[(.*?)\]\);",
        source,
        re.DOTALL,
    )
    if not match:
        raise AssertionError(f"{name} fehlt im Renderer")
    return set(re.findall(r"[\"']([^\"']+)[\"']", match.group(1)))


class UiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = RENDERER.read_text(encoding="utf-8")

    def test_tool_registry_has_one_schema_handler_and_capability_record_per_tool(self):
        from tools import TOOL_REGISTRY, TOOL_SCHEMAS, TOOL_FUNCS
        from tool_registry import ToolRegistry

        schema_names = [schema["function"]["name"] for schema in TOOL_SCHEMAS]
        registrations = TOOL_REGISTRY.all()
        self.assertEqual(len(schema_names), len(set(schema_names)))
        self.assertEqual(set(TOOL_REGISTRY.names()), set(schema_names))
        self.assertEqual(set(TOOL_REGISTRY.names()), set(TOOL_FUNCS))
        self.assertEqual(len(registrations), len(schema_names))
        self.assertTrue(all(row.contract_version == 1 for row in registrations))
        self.assertIn("mutating", TOOL_REGISTRY.get("write_file").capabilities)
        self.assertIn("read_only", TOOL_REGISTRY.get("read_file").capabilities)
        self.assertIn("parallel_read", TOOL_REGISTRY.get("read_file").capabilities)
        read_file_schema = next(
            item for item in TOOL_SCHEMAS
            if item["function"]["name"] == "read_file"
        )
        with self.assertRaisesRegex(ValueError, "ohne Handler: read_file"):
            ToolRegistry([read_file_schema], {}, contract_version=1)
        with self.assertRaisesRegex(ValueError, "Doppeltes Tool-Schema"):
            ToolRegistry([read_file_schema, read_file_schema],
                         {"read_file": lambda **_: None})

    def test_renderer_and_backend_allow_same_panels(self):
        self.assertEqual(_js_set(self.source, "UI_PANELS"), set(UI_PANELS))

    def test_renderer_and_backend_allow_same_actions(self):
        self.assertEqual(_js_set(self.source, "UI_ACTIONS"), set(UI_ACTIONS))

    def test_html_panels_have_a_renderer_slot(self):
        html = RENDERER.with_name("index.html").read_text(encoding="utf-8")
        buttons = set(re.findall(r'data-panel="([a-z_-]+)"', html))
        sections = set(re.findall(r'id="panel-([a-z_-]+)"', html))
        self.assertTrue(buttons)
        self.assertEqual(buttons, sections, "Panel-Button ohne Panel-Sektion")
        self.assertEqual(buttons - set(UI_PANELS), set(), "Panel-Button ohne Whitelist")

    def test_browser_actions_match_the_agent_tool(self):
        from tools import TOOL_SCHEMAS

        schema = next(
            schema for schema in TOOL_SCHEMAS
            if schema.get("function", {}).get("name") == "browser_control"
        )
        backend = set(
            schema["function"]["parameters"]["properties"]["action"]["enum"]
        )
        rendered = set(re.findall(
            r'<option value="([a-z_]+)">',
            RENDERER.with_name("index.html").read_text(encoding="utf-8"),
        ))
        self.assertEqual(_js_set(self.source, "BROWSER_ACTIONS"), backend)
        self.assertEqual(rendered & backend, backend, "Browser-Aktion fehlt im Panel")

    def test_every_allowed_action_has_a_renderer_case(self):
        cases = set(re.findall(r'case\s+"([a-z_]+)"\s*:', self.source))
        missing = set(UI_ACTIONS) - cases
        self.assertEqual(missing, set(), "UI-Aktionen ohne Renderer-Handler")

    def test_tools_panel_and_agents_action_roundtrip(self):
        self.assertEqual(
            take_ui_action(ui_result("open_panel", {"panel": "tools"}))[1]["args"]["panel"],
            "tools",
        )
        self.assertEqual(
            take_ui_action(ui_result("agents", {"source": "test"}))[1]["action"],
            "agents",
        )

    def test_every_ui_event_producing_tool_reaches_the_renderer(self):
        from tools import CONTEXT_TOOLS

        # Jedes Werkzeug, das `ui_result` erzeugt, muss in CONTEXT_TOOLS
        # stehen, sonst bleibt der Marker im Modelltext und das UI-Event
        # wird nie emitiert.
        source = (RENDERER.parents[2] / "backend" / "tools.py").read_text(
            encoding="utf-8", errors="replace"
        )
        producing = set()
        for block in source.split("\ndef ")[1:]:
            function = block.split("(", 1)[0].strip()
            if ("ui_result(" in block and function != "ui_result"
                    and not function.startswith("_") and function != "run_tool"):
                producing.add(function)
        self.assertTrue(producing)
        allowed = set(CONTEXT_TOOLS) | {name + "_tool" for name in CONTEXT_TOOLS}
        self.assertEqual(producing - allowed, set(), "ui_result ohne Event-Weiterleitung")

    def test_tool_catalog_ui_json_survives_result_limit(self):
        from tools import UI_ACTION_KEY, Workspace, run_tool

        with tempfile.TemporaryDirectory() as temp:
            ok, text = run_tool(Workspace(temp), "tool_catalog", {})
        self.assertTrue(ok)
        self.assertNotIn("abgeschnitten", text)
        payload = json.loads(text)
        self.assertEqual(payload[UI_ACTION_KEY]["action"], "show_tools")
        self.assertGreater(payload[UI_ACTION_KEY]["args"]["count"], 0)

    def test_tool_catalog_exposes_registry_contract_and_capabilities(self):
        from tools import tool_catalog_entries

        entries = {item["name"]: item for item in tool_catalog_entries()}
        self.assertEqual(entries["write_file"]["contract_version"], 1)
        self.assertIn("mutating", entries["write_file"]["capabilities"])
        self.assertIn("parallel_read", entries["read_file"]["capabilities"])

    def test_large_ui_action_args_stay_valid_json(self):
        from tools import MAX_TOOL_RESULT, UI_ACTION_KEY, take_ui_action, ui_result

        text = ui_result("show_agents", {"rows": ["x" * 40_000] * 4}, "gross")
        self.assertLessEqual(len(text), MAX_TOOL_RESULT)
        payload = json.loads(text)
        action = payload[UI_ACTION_KEY]
        self.assertEqual(action["action"], "show_agents")
        self.assertEqual(len(action["args"]["rows"]), 4)
        self.assertLess(len(action["args"]["rows"][0]), 40_000)
        cleaned, extracted = take_ui_action(text)
        self.assertEqual(extracted["action"], "show_agents")
        self.assertNotIn(UI_ACTION_KEY, cleaned)

    def test_catalog_groups_match_real_tools_in_both_directions(self):
        from tools import TOOL_SCHEMAS, _TOOL_CATALOG_GROUPS, tool_catalog_entries

        entries = tool_catalog_entries()
        self.assertTrue(entries)
        self.assertEqual([row["name"] for row in entries if row["group"] == "weitere"], [])
        # Ein toter Gruppenname (z. B. ein umbenanntes Tool) darf nicht im
        # Katalog stehen: er verspricht dem Modell ein nicht existierendes Tool.
        real = {
            str(schema.get("function", {}).get("name") or "")
            for schema in TOOL_SCHEMAS
        }
        grouped = {name for _, names in _TOOL_CATALOG_GROUPS for name in names}
        self.assertEqual(grouped - real, set(), "Kataloggruppe ohne Tool")

    def test_backend_sse_types_have_a_renderer_case(self):
        root = RENDERER.parents[2]
        emitted: set[str] = set()
        for name in ("agent.py", "runtime_analysis.py", "server.py", "tools.py"):
            source = (root / "backend" / name).read_text(encoding="utf-8", errors="replace")
            emitted |= set(re.findall(
                r"[\"']type[\"']\s*:\s*[\"']([a-z_]+)[\"']", source
            ))
        # JSON-Schema-Typnamen und der bewusst gefilterte Verlauf sind keine UI-Events.
        emitted -= {
            "array", "boolean", "dir", "file", "function", "integer",
            "messages", "number", "object", "string",
        }
        cases = set(re.findall(r'case\s+"([a-z_]+)"\s*:', self.source))
        self.assertEqual(emitted - cases, set(), "SSE-Event ohne Renderer-Handler")

    def test_ui_control_accepts_tools_panel(self):
        with tempfile.TemporaryDirectory() as temp:
            ok, result = run_tool(
                Workspace(temp), "ui_control", {"action": "open_panel", "panel": "tools"}
            )
        self.assertTrue(ok, result)
        self.assertEqual(take_ui_action(result)[1]["args"]["panel"], "tools")


if __name__ == "__main__":
    unittest.main()
