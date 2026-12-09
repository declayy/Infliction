from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent
from language_server import (
    LanguageServerError, LanguageServerManager, LanguageServerSession,
    _navigation_target_summary,
    _read_lsp_message, language_server_tool,
)
from tools import TOOL_REGISTRY, Workspace, run_tool


FAKE_SERVER = r'''
import json, sys, time
def read_message():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        key, value = line.decode("ascii").split(":", 1)
        headers[key.strip().lower()] = value.strip()
    size = int(headers["content-length"])
    return json.loads(sys.stdin.buffer.read(size))
def send(message):
    raw = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
    sys.stdout.buffer.flush()
while True:
    message = read_message()
    if message is None:
        break
    method = message.get("method")
    if method == "initialize":
        send({"jsonrpc":"2.0", "id":message["id"], "result":{"capabilities":{"documentSymbolProvider":True,"definitionProvider":True,"implementationProvider":True,"typeDefinitionProvider":True,"callHierarchyProvider":True,"codeActionProvider":{"codeActionKinds":["refactor"],"resolveProvider":True},"renameProvider":{"prepareProvider":True}}}})
    elif method == "textDocument/didOpen":
        uri = message["params"]["textDocument"]["uri"]
        send({"jsonrpc":"2.0", "method":"textDocument/publishDiagnostics", "params":{"uri":uri,"diagnostics":[{"range":{"start":{"line":2,"character":4},"end":{"line":2,"character":8}},"message":"fixture diagnostic","severity":1,"code":"E123","source":"fixture"}]}})
    elif method == "textDocument/documentSymbol":
        send({"jsonrpc":"2.0", "id":message["id"], "result":[{"name":"fixtureFunction","kind":12}]})
    elif method == "textDocument/codeAction":
        uri = message["params"]["textDocument"]["uri"]
        send({"jsonrpc":"2.0", "id":message["id"], "result":[{"title":"Extract helper","kind":"refactor.extract","isPreferred":True,"requested_kind":message["params"]["context"].get("only"),"edit":{"changes":{uri:[{"range":{"start":{"line":0,"character":0},"end":{"line":0,"character":4}},"newText":"helper"}]}}},{"title":"Inline helper","kind":"refactor.inline","data":{"uri":uri}}]})
    elif method == "textDocument/prepareRename":
        send({"jsonrpc":"2.0", "id":message["id"], "result":{"range":{"start":{"line":0,"character":4},"end":{"line":0,"character":7}},"placeholder":"run"}})
    elif method == "textDocument/rename":
        uri = message["params"]["textDocument"]["uri"]
        new_name = message["params"]["newName"]
        send({"jsonrpc":"2.0", "id":message["id"], "result":{"changes":{uri:[{"range":{"start":{"line":0,"character":4},"end":{"line":0,"character":7}},"newText":new_name}]}}})
    elif method == "codeAction/resolve":
        action = dict(message["params"])
        uri = action["data"]["uri"]
        action["edit"] = {"changes":{uri:[{"range":{"start":{"line":0,"character":4},"end":{"line":0,"character":7}},"newText":"inline"}]}}
        send({"jsonrpc":"2.0", "id":message["id"], "result":action})
    elif method == "textDocument/definition":
        uri = message["params"]["textDocument"]["uri"]
        send({"jsonrpc":"2.0", "id":message["id"], "result":{"uri":uri,"range":{"start":{"line":1,"character":2},"end":{"line":1,"character":5}}}})
    elif method == "textDocument/implementation":
        send({"jsonrpc":"2.0", "id":message["id"], "result":[{"uri":message["params"]["textDocument"]["uri"],"range":{"start":{"line":3,"character":0},"end":{"line":3,"character":12}}}]})
    elif method == "textDocument/typeDefinition":
        send({"jsonrpc":"2.0", "id":message["id"], "result":[{"uri":message["params"]["textDocument"]["uri"],"range":{"start":{"line":0,"character":0},"end":{"line":0,"character":8}}}]})
    elif method == "textDocument/prepareCallHierarchy":
        uri = message["params"]["textDocument"]["uri"]
        send({"jsonrpc":"2.0", "id":message["id"], "result":[{"name":"run","uri":uri,"range":{"start":{"line":0,"character":0},"end":{"line":0,"character":12}},"selectionRange":{"start":{"line":0,"character":4},"end":{"line":0,"character":7}}}]})
    elif method in {"callHierarchy/incomingCalls", "callHierarchy/outgoingCalls"}:
        name = "caller" if method.endswith("incomingCalls") else "callee"
        send({"jsonrpc":"2.0", "id":message["id"], "result":[{"from":{"name":name},"fromRanges":[]}]})
    elif method == "fixture/error":
        send({"jsonrpc":"2.0", "id":message["id"], "error":{"code":-32601,"message":"missing"}})
    elif method == "fixture/slow":
        time.sleep(0.25)
        send({"jsonrpc":"2.0", "id":message["id"], "result":"late"})
    elif method == "shutdown":
        send({"jsonrpc":"2.0", "id":message["id"], "result":None})
    elif method == "exit":
        break
'''
SILENT_DIAGNOSTICS_SERVER = FAKE_SERVER.replace(
    '"method":"textDocument/publishDiagnostics"',
    '"method":"fixture/noDiagnostics"',
)


class LspFrameTests(unittest.TestCase):
    class FragmentedStream(io.BytesIO):
        def read(self, size=-1):
            return super().read(min(size, 2) if size >= 0 else 2)

    def test_reads_utf8_payload_by_content_length(self):
        payload = json.dumps({"jsonrpc": "2.0", "method": "x", "text": "🖤"}).encode("utf-8")
        framed = b"Content-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
        self.assertEqual(_read_lsp_message(io.BytesIO(framed)), json.loads(payload))
        invalid_id = json.dumps({"jsonrpc": "2.0", "id": [], "result": None}).encode()
        framed_invalid_id = (
            b"Content-Length: " + str(len(invalid_id)).encode() + b"\r\n\r\n" + invalid_id
        )
        with self.assertRaises(ValueError):
            _read_lsp_message(io.BytesIO(framed_invalid_id))
        self.assertEqual(_read_lsp_message(self.FragmentedStream(framed)), json.loads(payload))

    def test_rejects_malformed_and_oversized_frames(self):
        with self.assertRaises(ValueError):
            _read_lsp_message(io.BytesIO(b"No-Length: 1\r\n\r\n{}"))
        with self.assertRaises(ValueError):
            _read_lsp_message(io.BytesIO(b"Content-Length: 9000000\r\n\r\n"))


class LanguageServerSessionTests(unittest.TestCase):
    def test_initializes_syncs_document_receives_diagnostics_and_requests_symbols(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            session = LanguageServerSession([sys.executable, "-u", str(script)], root)
            try:
                self.assertTrue(session.capabilities["documentSymbolProvider"])
                uri = (root / "example.py").as_uri()
                session.open_document(uri, "def run(): pass\n", "python")
                diagnostics, diagnostics_received = session.wait_diagnostics(uri, timeout=1)
                symbols = session.request("textDocument/documentSymbol", {
                    "textDocument": {"uri": uri},
                }, timeout=2)
                self.assertEqual(diagnostics[0]["message"], "fixture diagnostic")
                self.assertTrue(diagnostics_received)
                self.assertEqual(symbols[0]["name"], "fixtureFunction")
                with self.assertRaises(LanguageServerError) as failed:
                    session.request("fixture/error", {}, timeout=1)
                self.assertEqual(failed.exception.code, "server_request_failed")
                with self.assertRaises(LanguageServerError) as timed_out:
                    session.request("fixture/slow", {}, timeout=0.1)
                self.assertEqual(timed_out.exception.code, "request_timeout")
            finally:
                session.close()
            self.assertIsNotNone(session.process.poll())

    def test_manager_uses_available_lsp_for_diagnostics_and_symbols(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            source = root / "example.py"
            source.write_text("def run(): pass\n", encoding="utf-8")
            manager = LanguageServerManager({
                "python": ((sys.executable, ("-u", str(script))),),
            })
            workspace = Workspace(str(root))
            try:
                diagnostics = manager.query(
                    workspace, action="diagnostics", path="example.py", diagnostics_wait_ms=1000,
                )
                symbols = manager.query(workspace, action="symbols", path="example.py")
                self.assertEqual(diagnostics["result"][0]["message"], "fixture diagnostic")
                self.assertTrue(diagnostics["diagnostics_received"])
                self.assertEqual(symbols["result"][0]["name"], "fixtureFunction")
            finally:
                self.assertEqual(manager.close_all(), 1)

    def test_definition_results_include_workspace_relative_editor_coordinates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            source = root / "folder with spaces" / "example.py"
            source.parent.mkdir()
            source.write_text("def run(): pass\n", encoding="utf-8")
            manager = LanguageServerManager({
                "python": ((sys.executable, ("-u", str(script))),),
            })
            try:
                result = manager.query(
                    Workspace(str(root)), action="definition",
                    path="folder with spaces/example.py", line=0, character=0,
                )
                self.assertEqual(result["navigation_targets"], [{
                    "path": "folder with spaces/example.py",
                    "line": 2,
                    "column": 3,
                }])
            finally:
                manager.close_all()

    def test_navigation_target_summary_supports_location_links_and_skips_external_files(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            target = root / "src" / "target.py"
            target.parent.mkdir()
            target.write_text("def target(): pass\n", encoding="utf-8")
            external = Path(outside) / "external.py"
            external.write_text("def external(): pass\n", encoding="utf-8")
            result = _navigation_target_summary([
                {
                    "targetUri": target.as_uri(),
                    "targetSelectionRange": {
                        "start": {"line": 4, "character": 6},
                    },
                },
                {
                    "uri": external.as_uri(),
                    "range": {"start": {"line": 0, "character": 0}},
                },
            ], Workspace(str(root)))
        self.assertEqual(result["navigation_targets"], [{
            "path": "src/target.py", "line": 5, "column": 7,
        }])
        self.assertEqual(result["navigation_targets_skipped"], 1)

    def test_manager_returns_semantic_refactoring_actions_with_edits_for_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            (root / "example.py").write_text("def run(): pass\n", encoding="utf-8")
            manager = LanguageServerManager({
                "python": ((sys.executable, ("-u", str(script))),),
            })
            try:
                result = manager.query(
                    Workspace(str(root)), action="code_actions", path="example.py",
                    line=0, character=4, kind="refactor",
                )
                self.assertEqual(result["result"][0]["title"], "Extract helper")
                self.assertEqual(result["result"][0]["kind"], "refactor.extract")
                self.assertEqual(result["result"][0]["requested_kind"], ["refactor"])
                self.assertIn("edit", result["result"][0])
                self.assertEqual(result["result"][1]["title"], "Inline helper")
                self.assertIn("edit", result["result"][1])
            finally:
                manager.close_all()

    def test_manager_previews_provider_resolved_symbol_rename_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            source = root / "example.py"
            source.write_text("def run(): pass\n", encoding="utf-8")
            manager = LanguageServerManager({
                "python": ((sys.executable, ("-u", str(script))),),
            })
            try:
                result = manager.query(
                    Workspace(str(root)), action="rename", path="example.py",
                    line=0, character=5, new_name="execute",
                )
                edit = result["result"]["changes"][source.as_uri()][0]
                self.assertEqual(edit["newText"], "execute")
                self.assertEqual(source.read_text(encoding="utf-8"), "def run(): pass\n")
            finally:
                manager.close_all()

    def test_workspace_diagnostics_aggregates_structured_diagnostics_and_skips_vendor_trees(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_root = Path(temp)
            root = temp_root / "workspace"
            root.mkdir()
            script = temp_root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "first.py").write_text("pass\n", encoding="utf-8")
            (root / "src" / "second.py").write_text("pass\n", encoding="utf-8")
            (root / "src" / "native.cs").write_text("class Native {}\n", encoding="utf-8")
            (root / "node_modules" / "dependency").mkdir(parents=True)
            (root / "node_modules" / "dependency" / "ignored.py").write_text("pass\n", encoding="utf-8")
            manager = LanguageServerManager({
                "python": ((sys.executable, ("-u", str(script))),),
            })
            try:
                result = manager.query(
                    Workspace(str(root)), action="workspace_diagnostics", path=".",
                    offset=0, limit=1, diagnostics_wait_ms=1000,
                )
                self.assertEqual(result["files_total"], 2)
                self.assertEqual(result["files_checked"], 1)
                self.assertTrue(result["more"])
                self.assertEqual(result["next_offset"], 1)
                self.assertEqual(result["diagnostics"][0]["path"], "src/first.py")
                self.assertEqual(result["diagnostics"][0]["line"], 3)
                self.assertEqual(result["diagnostics"][0]["column"], 5)
                self.assertEqual(result["diagnostics"][0]["severity"], "error")
                self.assertEqual(result["diagnostics"][0]["message"], "fixture diagnostic")
                self.assertEqual(result["diagnostics"][0]["code"], "E123")
                self.assertEqual(result["unsupported_file_count"], 1)
                self.assertFalse(result["coverage_complete"])
                follow_up = manager.query(
                    Workspace(str(root)), action="workspace_diagnostics", path=".",
                    offset=result["next_offset"], limit=1, snapshot=result["snapshot"],
                    diagnostics_wait_ms=1000,
                )
                self.assertFalse(follow_up["more"])
                self.assertTrue(follow_up["page_diagnostics_complete"])
                (root / "src" / "second.py").write_text("pass\n# changed\n", encoding="utf-8")
                with self.assertRaises(LanguageServerError) as stale:
                    manager.query(
                        Workspace(str(root)), action="workspace_diagnostics", path=".",
                        offset=1, limit=1, snapshot=result["snapshot"],
                    )
                self.assertEqual(stale.exception.code, "stale_snapshot")
                self.assertEqual(result["excluded_directory_count"], 1)
            finally:
                manager.close_all()

    def test_workspace_diagnostics_rejects_bad_paging_and_outside_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "workspace"
            root.mkdir()
            manager = LanguageServerManager({})
            workspace = Workspace(str(root))
            for kwargs, expected in (
                ({"offset": -1}, "invalid_offset"),
                ({"limit": 0}, "invalid_limit"),
            ):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(LanguageServerError) as raised:
                        manager.query(workspace, action="workspace_diagnostics", **kwargs)
                    self.assertEqual(raised.exception.code, expected)
            with self.assertRaises(LanguageServerError) as missing_snapshot:
                manager.query(workspace, action="workspace_diagnostics", offset=1)
            self.assertEqual(missing_snapshot.exception.code, "missing_snapshot")
            with self.assertRaises(LanguageServerError) as outside:
                manager.query(workspace, action="workspace_diagnostics", path="..")
            self.assertEqual(outside.exception.code, "invalid_path")

    def test_manager_resolves_implementations(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            (root / "example.py").write_text("class Runner: pass\n", encoding="utf-8")
            manager = LanguageServerManager({"python": ((sys.executable, ("-u", str(script))),)})
            try:
                result = manager.query(Workspace(str(root)), action="implementation", path="example.py")
                self.assertEqual(result["result"][0]["range"]["start"]["line"], 3)
            finally:
                manager.close_all()

    def test_manager_resolves_type_definitions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            (root / "example.py").write_text("value = object()\n", encoding="utf-8")
            manager = LanguageServerManager({"python": ((sys.executable, ("-u", str(script))),)})
            try:
                result = manager.query(Workspace(str(root)), action="type_definition", path="example.py")
                self.assertEqual(result["result"][0]["range"]["start"]["line"], 0)
            finally:
                manager.close_all()

    def test_manager_builds_call_hierarchy_in_both_directions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "fixture_server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            (root / "example.py").write_text("def run(): pass\n", encoding="utf-8")
            manager = LanguageServerManager({"python": ((sys.executable, ("-u", str(script))),)})
            try:
                incoming = manager.query(
                    Workspace(str(root)), action="call_hierarchy", path="example.py", direction="incoming",
                )
                outgoing = manager.query(
                    Workspace(str(root)), action="call_hierarchy", path="example.py", direction="outgoing",
                )
                self.assertEqual(incoming["result"]["items"][0]["name"], "run")
                self.assertEqual(incoming["result"]["calls"][0]["calls"][0]["from"]["name"], "caller")
                self.assertEqual(outgoing["result"]["calls"][0]["calls"][0]["from"]["name"], "callee")
            finally:
                manager.close_all()

    def test_manager_rejects_paths_outside_workspace_and_unsupported_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "workspace"
            root.mkdir()
            (root / "example.bin").write_bytes(b"data")
            manager = LanguageServerManager({})
            workspace = Workspace(str(root))
            with self.assertRaises(LanguageServerError) as outside:
                manager.query(workspace, action="symbols", path="..\\outside.py")
            with self.assertRaises(LanguageServerError) as unsupported:
                manager.query(workspace, action="symbols", path="example.bin")
            self.assertEqual(outside.exception.code, "invalid_path")
            self.assertEqual(unsupported.exception.code, "unsupported_language")

    def test_missing_server_is_actionable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "example.py"
            source.write_text("pass\n", encoding="utf-8")
            manager = LanguageServerManager({"python": (("infliction-missing-lsp", ()),)})
            result = json.loads(language_server_tool(
                Workspace(str(root)), action="symbols", path="example.py",
            ))
            self.assertEqual(result["error_code"], "server_not_found")
            self.assertIn("Installiere", result["error"])

    def test_positions_and_diagnostic_wait_are_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "example.py").write_text("pass\n", encoding="utf-8")
            manager = LanguageServerManager({})
            workspace = Workspace(str(root))
            for kwargs, expected in (
                ({"line": True}, "invalid_position"),
                ({"character": -1}, "invalid_position"),
                ({"diagnostics_wait_ms": 5001}, "invalid_wait"),
            ):
                with self.subTest(kwargs=kwargs), self.assertRaises(LanguageServerError) as raised:
                    manager.query(workspace, action="hover", path="example.py", **kwargs)
                self.assertEqual(raised.exception.code, expected)

    def test_missing_diagnostic_notification_is_not_reported_as_clean(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "silent_server.py"
            script.write_text(SILENT_DIAGNOSTICS_SERVER, encoding="utf-8")
            source = root / "example.py"
            source.write_text("pass\n", encoding="utf-8")
            manager = LanguageServerManager({
                "python": ((sys.executable, ("-u", str(script))),),
            })
            try:
                result = manager.query(
                    Workspace(str(root)), action="diagnostics", path="example.py",
                    diagnostics_wait_ms=0,
                )
                self.assertEqual(result["result"], [])
                self.assertFalse(result["diagnostics_received"])
                self.assertTrue(result["diagnostics_pending"])
            finally:
                manager.close_all()

    def test_tool_schema_and_readonly_registry_are_wired(self):
        registration = TOOL_REGISTRY.get("language_server")
        self.assertIsNotNone(registration)
        self.assertIn("read_only", registration.capabilities)
        self.assertNotIn("parallel_read", registration.capabilities)
        self.assertEqual(TOOL_REGISTRY.validate_arguments("language_server", {"action": "symbols"}), "")
        for action in ("implementation", "type_definition", "call_hierarchy", "code_actions", "rename"):
            self.assertEqual(
                TOOL_REGISTRY.validate_arguments("language_server", {"action": action}), "",
            )
        self.assertEqual(
            TOOL_REGISTRY.validate_arguments(
                "language_server", {"action": "workspace_diagnostics", "offset": 0, "limit": 20},
            ),
            "",
        )
        self.assertIn("not one of", TOOL_REGISTRY.validate_arguments("language_server", {"action": "not-real"}))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result_ok, output = run_tool(Workspace(str(root)), "language_server", {"action": "status"})
            self.assertTrue(result_ok)
            self.assertTrue(json.loads(output)["success"])

    def test_agent_selects_lsp_for_navigation_and_diagnostics_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            for task in (
                "Zeig LSP-Diagnosen für main.py",
                "Analysiere Compilerfehler im Workspace",
                "Finde die Definition dieses Symbols",
                "Suche alle References zu dieser Funktion",
                "Finde die Implementierungen dieser Schnittstelle",
                "Zeige die Call Hierarchy für diese Funktion",
                "Zeige verfügbare Refactorings für diese Funktion",
                "Benenne das Symbol semantisch um",
            ):
                names = {
                    schema["function"]["name"]
                    for schema in agent._tools_for_task(task)
                }
                self.assertIn("language_server", names, task)

    def test_agent_offers_editor_control_for_explicit_definition_navigation(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(
                    "Springe im Editor zur Definition von run in app.py"
                )
            }
        self.assertIn("language_server", names)
        self.assertIn("ui_control", names)

    def test_agent_offers_edit_and_test_tools_for_semantic_refactoring_tasks(self):
        with tempfile.TemporaryDirectory() as temp:
            from agent import _requires_file_change, _requires_test_run

            task = "Refaktoriere diese Funktion semantisch und verifiziere sie mit Tests"
            self.assertTrue(_requires_test_run(task))
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(
                    task,
                    include_test_runner=(_requires_test_run(task) and _requires_file_change(task)),
                )
            }
        self.assertIn("language_server", names)
        self.assertIn("write_file", names)
        self.assertIn("run_tests", names)

    def test_agent_offers_edit_and_test_tools_for_symbol_rename_tasks(self):
        with tempfile.TemporaryDirectory() as temp:
            from agent import _requires_file_change, _requires_test_run

            task = "Benenne das Symbol semantisch um und verifiziere die Änderung mit Tests"
            self.assertTrue(_requires_file_change(task))
            self.assertTrue(_requires_test_run(task))
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(
                    task,
                    include_test_runner=(_requires_test_run(task) and _requires_file_change(task)),
                )
            }
        self.assertIn("language_server", names)
        self.assertIn("write_file", names)
        self.assertIn("run_tests", names)


if __name__ == "__main__":
    unittest.main()
