from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from debug_adapter import (
    DapSession,
    DebugAdapterError,
    DebugAdapterManager,
    _read_dap_message,
    _python_interpreter,
    _python_adapter_command,
)
from agent import Agent
from tools import TOOL_REGISTRY, TOOL_SCHEMAS, Workspace, run_tool


FAKE_ADAPTER = r'''
import json, os, sys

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
    return json.loads(sys.stdin.buffer.read(int(headers["content-length"])))

def send(message):
    raw = json.dumps(message, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    sys.stdout.buffer.flush()

seq = 1
def event(name, body=None):
    global seq
    send({"seq": seq, "type": "event", "event": name, "body": body or {}})
    seq += 1

while True:
    message = read_message()
    if message is None:
        break
    capture = os.environ.get("INFLICTION_DAP_CAPTURE")
    if capture:
        with open(capture, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(message) + "\n")
    command = message.get("command")
    args = message.get("arguments") or {}
    body = {}
    response_success = True
    response_message = ""
    if command == "initialize":
        body = {
            "supportsConfigurationDoneRequest": True,
            "supportsEvaluateForHovers": not bool(os.environ.get("INFLICTION_DAP_NO_HOVER")),
            "supportsClipboardContext": not bool(os.environ.get("INFLICTION_DAP_NO_CLIPBOARD")),
            "supportsExceptionInfoRequest": True,
            "exceptionBreakpointFilters": [{"filter": "uncaught", "label": "Uncaught"}],
            "supportsFunctionBreakpoints": not bool(os.environ.get("INFLICTION_DAP_NO_FUNCTION_BREAKPOINTS")),
            "supportsConditionalBreakpoints": not bool(os.environ.get("INFLICTION_DAP_NO_CONDITIONAL_BREAKPOINTS")),
            "supportsHitConditionalBreakpoints": True,
            "supportsLogPoints": True,
        }
    elif command == "launch":
        event("initialized")
    elif command == "setBreakpoints":
        body = {"breakpoints": [{"verified": True, "line": item["line"] + 1} for item in args.get("breakpoints", [])]}
    elif command == "setFunctionBreakpoints":
        body = {"breakpoints": [
            {"verified": True, "id": index + 10, "message": item["name"]}
            for index, item in enumerate(args.get("breakpoints", []))
        ]}
    elif command == "configurationDone":
        if not os.environ.get("INFLICTION_DAP_NO_STOP"):
            event("stopped", {"reason": "breakpoint", "threadId": 1})
    elif command == "setExceptionBreakpoints":
        setattr(sys.modules[__name__], "exception_filters", args.get("filters", []))
        body = {"breakpoints": [{"verified": True, "id": 7} for _ in args.get("filters", [])]}
    elif command == "exceptionInfo":
        body = {
            "exceptionId": "ValueError",
            "description": "invalid value",
            "breakMode": "unhandled",
            "details": {
                "message": "bad input",
                "typeName": "ValueError",
                "fullTypeName": "builtins.ValueError",
                "evaluateName": "err",
                "stackTrace": "main.py:4 in parse",
            },
        }
    elif command in {"next", "stepIn", "stepOut"}:
        event("stopped", {"reason": "step", "threadId": args.get("threadId", 1)})
    elif command == "threads":
        body = {"threads": [{"id": 1, "name": "MainThread"}]}
    elif command == "stackTrace":
        all_frames = [
            {
                "id": 10, "name": "main(value=42)", "line": 3, "column": 1,
                "endLine": 4, "endColumn": 2, "presentationHint": "normal",
                "canRestart": True, "moduleId": "fixture-module",
                "source": {"name": "main.py", "path": os.path.join(os.getcwd(), "main.py"), "sourceReference": 0},
            },
            {
                "id": 11, "name": "native_entry", "line": 1, "column": 1,
            },
            {
                "id": 12, "name": "library_call", "line": 9, "column": 2,
                "presentationHint": "subtle", "moduleId": 3,
                "source": {"name": "python.exe", "path": sys.executable, "sourceReference": 17},
            },
        ]
        start = args.get("startFrame", 0)
        levels = args.get("levels", 40)
        body = {"stackFrames": all_frames[start:start + levels]}
        if not os.environ.get("INFLICTION_DAP_UNKNOWN_TOTAL"):
            body["totalFrames"] = len(all_frames)
    elif command == "scopes":
        body = {"scopes": [
            {"name": "Locals", "variablesReference": 20, "expensive": False, "namedVariables": 5, "indexedVariables": 0},
            {"name": "Uncounted", "variablesReference": 30, "expensive": False},
            {"name": "Malformed", "variablesReference": 40, "expensive": False, "namedVariables": 5, "indexedVariables": 0},
            {"name": "Discrepant", "variablesReference": 50, "expensive": False, "namedVariables": 0, "indexedVariables": 0},
        ]}
    elif command == "variables":
        all_variables = [
            {"name": "answer", "value": "42", "type": "int", "variablesReference": 0},
            {"name": "second", "value": "2", "type": "int", "variablesReference": 0},
            {"name": "third", "value": "3", "type": "int", "variablesReference": 0},
            {"name": "fourth", "value": "4", "type": "int", "variablesReference": 0},
            {"name": "fifth", "value": "5", "type": "int", "variablesReference": 0},
        ]
        if args.get("variablesReference") == 40:
            body = {"variables": {"name": "answer"}}
        else:
            start = args.get("start", 0)
            count = args.get("count", len(all_variables))
            body = {"variables": all_variables[start:start + count]}
    elif command == "evaluate":
        body = {"result": str(args.get("expression", "")), "type": "str", "variablesReference": 0}
        if args.get("expression") == "broken":
            response_success = False
            response_message = "fixture expression error"
    elif command == "continue":
        event("continued", {"threadId": 1, "allThreadsContinued": True})
        if getattr(sys.modules[__name__], "exception_filters", []):
            event("stopped", {"reason": "exception", "threadId": 1})
    elif command == "disconnect":
        event("terminated")
    response = {"seq": seq, "type": "response", "request_seq": message["seq"], "success": response_success, "command": command, "body": body}
    if not response_success:
        response["message"] = response_message or "fixture request error"
    send(response)
    seq += 1
    if command == "disconnect":
        break
'''


class FragmentedBytesIO(io.BytesIO):
    def read(self, size: int = -1) -> bytes:
        return super().read(min(size, 3) if size >= 0 else 3)


def frame(message: dict) -> bytes:
    raw = json.dumps(message, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: " + str(len(raw)).encode() + b"\r\n\r\n" + raw


class DapFrameTests(unittest.TestCase):
    def test_reads_utf8_payload_by_byte_length_across_partial_reads(self):
        message = {"seq": 1, "type": "event", "event": "output", "body": {"output": "🖤"}}
        self.assertEqual(_read_dap_message(FragmentedBytesIO(frame(message))), message)

    def test_rejects_bad_headers_oversized_and_invalid_envelopes(self):
        for data in (
            b"No-Length: 1\r\n\r\n{}",
            b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
            b"Content-Length: 12000001\r\n\r\n",
            frame({"seq": 0, "type": "event", "event": "x"}),
        ):
            with self.subTest(data=data[:40]), self.assertRaises((ValueError, DebugAdapterError)):
                _read_dap_message(io.BytesIO(data))


class DebugAdapterSessionTests(unittest.TestCase):
    def test_python_store_alias_prefers_base_install_executable_outside_venv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = root / "base"
            alias = root / "WindowsApps" / "python.exe"
            base.mkdir()
            alias.parent.mkdir()
            (base / "python.exe").write_text("base", encoding="utf-8")
            alias.write_text("alias", encoding="utf-8")
            with patch("debug_adapter.sys.frozen", False, create=True), \
                 patch("debug_adapter.sys.prefix", str(base)), \
                 patch("debug_adapter.sys.base_prefix", str(base)), \
                 patch("debug_adapter.sys.executable", str(alias)):
                self.assertEqual(_python_interpreter(), str((base / "python.exe").resolve()))

    def test_python_debugpy_adapter_uses_resolved_interpreter(self):
        with patch("debug_adapter.sys.frozen", False, create=True), \
             patch("debug_adapter._python_interpreter", return_value=r"C:\Python313\python.exe"), \
             patch("debug_adapter.importlib.util.find_spec", return_value=object()):
            self.assertEqual(
                _python_adapter_command(),
                [r"C:\Python313\python.exe", "-u", "-m", "debugpy.adapter"],
            )

    def test_request_response_correlation_and_events(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            session = DapSession([sys.executable, "-u", str(adapter)], root)
            try:
                result = session.request("initialize", {"clientID": "test"}, timeout=2)
                self.assertTrue(result["supportsConfigurationDoneRequest"])
                request_id = session.send_request("launch", {"program": "fixture.py"})
                self.assertEqual(session.wait_event("initialized", timeout=2)["event"], "initialized")
                session.request("configurationDone", {}, timeout=2)
                self.assertTrue(session.wait_event("stopped", timeout=2)["body"]["threadId"] == 1)
                self.assertTrue(session.wait_response(request_id, timeout=2)["success"])
            finally:
                session.close()
            self.assertIsNotNone(session.process.poll())

    def test_manager_launches_debug_session_and_queries_stack_locals_and_evaluate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            workspace = Workspace(str(root))
            try:
                started = manager.query(
                    workspace, action="start", adapter="fixture", program="main.py",
                    breakpoints=[{"line": 1}],
                    function_breakpoints=[{"name": "main", "condition": "ready", "hitCondition": "2"}],
                )
                self.assertTrue(started["success"])
                self.assertEqual(started["state"], "stopped")
                self.assertTrue(started["function_breakpoints"]["breakpoints"][0]["verified"])
                session_id = started["session_id"]
                changed_functions = manager.query(
                    workspace, action="set_function_breakpoints", session_id=session_id,
                    function_breakpoints=[{"name": "parse_request", "hitCondition": "3"}],
                )
                self.assertEqual(changed_functions["breakpoints"][0]["message"], "parse_request")
                stepped = manager.query(workspace, action="next", session_id=session_id)
                self.assertEqual(stepped["event"]["body"]["reason"], "step")
                stack = manager.query(
                    workspace, action="stack_trace", session_id=session_id, levels=2,
                )
                self.assertEqual(stack["stack_frames"][0]["name"], "main(value=42)")
                self.assertEqual(stack["stack_frames"][0]["source"], "main.py")
                self.assertTrue(stack["stack_frames"][0]["source_in_workspace"])
                self.assertEqual(stack["stack_frames"][0]["module_id"], "fixture-module")
                self.assertEqual(stack["stack_frames"][0]["end_line"], 4)
                self.assertEqual(stack["stack_frames"][0]["presentation_hint"], "normal")
                self.assertTrue(stack["stack_frames"][0]["can_restart"])
                self.assertEqual(stack["returned_frames"], 2)
                self.assertEqual(stack["total_frames"], 3)
                self.assertTrue(stack["more"])
                self.assertEqual(stack["next_start_frame"], 2)
                page2 = manager.query(
                    workspace, action="stack_trace", session_id=session_id,
                    start_frame=stack["next_start_frame"], levels=2,
                    stop_generation=stack["stop_generation"],
                )
                self.assertEqual(page2["returned_frames"], 1)
                self.assertFalse(page2["more"])
                self.assertIsNone(page2["next_start_frame"])
                self.assertFalse(page2["stack_frames"][0]["source_in_workspace"])
                self.assertEqual(page2["stack_frames"][0]["source"], "python.exe")
                self.assertTrue(page2["stack_frames"][0]["source_available"])
                self.assertEqual(page2["stack_frames"][0]["source_reference"], 17)
                scopes = manager.query(
                    workspace, action="scopes", session_id=session_id, frame_id=10,
                    stop_generation=page2["stop_generation"],
                )
                self.assertEqual(scopes["scopes"][0]["variables_reference"], 20)
                variables = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=20, stop_generation=scopes["stop_generation"],
                )
                self.assertEqual(variables["variables"][0]["name"], "answer")
                evaluated = manager.query(
                    workspace, action="evaluate", session_id=session_id,
                    expression="answer", frame_id=10, stop_generation=page2["stop_generation"],
                )
                self.assertEqual(evaluated["result"], "answer")
                manager.query(workspace, action="next", session_id=session_id)
                stale = manager.query(
                    workspace, action="stack_trace", session_id=session_id,
                    start_frame=2, stop_generation=page2["stop_generation"],
                )
                self.assertFalse(stale["success"])
                self.assertEqual(stale["error_code"], "stale_stack_trace")
                manager.query(workspace, action="stop", session_id=session_id)
                self.assertEqual(manager.session_count, 0)
            finally:
                manager.close_all()

    def test_scopes_variables_and_evaluate_require_the_current_stop_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            try:
                started = manager.query(workspace, action="start", adapter="fixture", program="main.py")
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                stack = manager.query(workspace, action="stack_trace", session_id=session_id)
                generation = stack["stop_generation"]
                frame_id = stack["stack_frames"][0]["id"]

                missing_generation = manager.query(
                    workspace, action="scopes", session_id=session_id, frame_id=frame_id,
                )
                self.assertFalse(missing_generation["success"])
                self.assertEqual(missing_generation["error_code"], "stop_generation_required")

                scopes = manager.query(
                    workspace, action="scopes", session_id=session_id,
                    frame_id=frame_id, stop_generation=generation,
                )
                self.assertTrue(scopes["success"], scopes)
                reference = scopes["scopes"][0]["variables_reference"]

                missing_generation = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference,
                )
                self.assertFalse(missing_generation["success"])
                self.assertEqual(missing_generation["error_code"], "stop_generation_required")

                variables = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation,
                )
                self.assertTrue(variables["success"], variables)

                missing_generation = manager.query(
                    workspace, action="evaluate", session_id=session_id,
                    expression="answer", frame_id=frame_id,
                )
                self.assertFalse(missing_generation["success"])
                self.assertEqual(missing_generation["error_code"], "stop_generation_required")

                evaluated = manager.query(
                    workspace, action="evaluate", session_id=session_id,
                    expression="answer", frame_id=frame_id, stop_generation=generation,
                )
                self.assertTrue(evaluated["success"], evaluated)
                self.assertEqual(evaluated["stop_generation"], generation)

                manager.query(workspace, action="next", session_id=session_id)
                stale = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation,
                )
                self.assertFalse(stale["success"])
                self.assertEqual(stale["error_code"], "stale_debug_context")
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_watch_expressions_are_session_scoped_and_evaluated_individually_at_current_stop(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            capture = root / "dap.jsonl"
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            with patch.dict(os.environ, {"INFLICTION_DAP_CAPTURE": str(capture)}):
                try:
                    started = manager.query(workspace, action="start", adapter="fixture", program="main.py")
                    self.assertTrue(started["success"], started)
                    session_id = started["session_id"]
                    stack = manager.query(workspace, action="stack_trace", session_id=session_id)
                    generation = stack["stop_generation"]

                    configured = manager.query(
                        workspace, action="set_watches", session_id=session_id,
                        expressions=["answer", "broken", "answer"],
                    )
                    self.assertTrue(configured["success"], configured)
                    self.assertEqual(configured["expressions"], ["answer", "broken"])
                    listed = manager.query(workspace, action="watch_list", session_id=session_id)
                    self.assertEqual(listed["expressions"], ["answer", "broken"])

                    evaluated = manager.query(
                        workspace, action="watch_values", session_id=session_id,
                        frame_id=stack["stack_frames"][0]["id"], stop_generation=generation,
                    )
                    self.assertTrue(evaluated["success"], evaluated)
                    self.assertEqual(evaluated["evaluated_count"], 2)
                    self.assertEqual(evaluated["results"][0]["result"], "answer")
                    self.assertFalse(evaluated["results"][1]["success"])
                    self.assertEqual(evaluated["results"][1]["error"], "fixture expression error")
                    for context in ("hover", "clipboard", "variables"):
                        contextual = manager.query(
                            workspace, action="evaluate", session_id=session_id,
                            expression="answer", stop_generation=generation, context=context,
                        )
                        self.assertTrue(contextual["success"], contextual)

                    manager.query(workspace, action="continue", session_id=session_id)
                    running = manager.query(
                        workspace, action="watch_values", session_id=session_id,
                        stop_generation=generation,
                    )
                    self.assertFalse(running["success"])
                    self.assertEqual(running["error_code"], "debug_target_running")
                    manager.query(workspace, action="next", session_id=session_id)
                    next_stack = manager.query(workspace, action="stack_trace", session_id=session_id)
                    next_values = manager.query(
                        workspace, action="watch_values", session_id=session_id,
                        stop_generation=next_stack["stop_generation"],
                    )
                    self.assertEqual(len(next_values["results"]), 2)

                    captured = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
                    watch_calls = [
                        item for item in captured
                        if item.get("command") == "evaluate"
                        and item.get("arguments", {}).get("context") == "watch"
                    ]
                    self.assertEqual([item["arguments"]["context"] for item in watch_calls], ["watch"] * 4)
                finally:
                    if session_id:
                        manager.query(workspace, action="stop", session_id=session_id)
                    manager.close_all()

    def test_watch_inputs_are_validated_and_evaluate_context_respects_adapter_capabilities(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            with patch.dict(os.environ, {
                "INFLICTION_DAP_NO_HOVER": "1",
                "INFLICTION_DAP_NO_CLIPBOARD": "1",
            }):
                try:
                    started = manager.query(workspace, action="start", adapter="fixture", program="main.py")
                    self.assertTrue(started["success"], started)
                    session_id = started["session_id"]
                    generation = manager.query(workspace, action="stack_trace", session_id=session_id)["stop_generation"]

                    for expressions in ("answer", [""], ["x" * 4_097], ["x"] * 129):
                        invalid = manager.query(
                            workspace, action="set_watches", session_id=session_id,
                            expressions=expressions,
                        )
                        self.assertFalse(invalid["success"])
                        self.assertEqual(invalid["error_code"], "invalid_watch_expressions")

                    for context in ("hover", "clipboard"):
                        unsupported = manager.query(
                            workspace, action="evaluate", session_id=session_id,
                            expression="answer", stop_generation=generation, context=context,
                        )
                        self.assertFalse(unsupported["success"])
                        self.assertEqual(unsupported["error_code"], f"unsupported_{context}_evaluation")

                    variables = manager.query(
                        workspace, action="evaluate", session_id=session_id,
                        expression="answer", stop_generation=generation, context="variables",
                    )
                    self.assertTrue(variables["success"], variables)
                    reset = manager.query(workspace, action="set_watches", session_id=session_id, expressions=[])
                    self.assertTrue(reset["success"], reset)
                    self.assertEqual(manager.query(workspace, action="watch_list", session_id=session_id)["expressions"], [])
                finally:
                    if session_id:
                        manager.query(workspace, action="stop", session_id=session_id)
                    manager.close_all()

    def test_variables_report_known_and_unknown_pagination_without_claiming_completeness(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            try:
                started = manager.query(workspace, action="start", adapter="fixture", program="main.py")
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                stack = manager.query(workspace, action="stack_trace", session_id=session_id)
                generation = stack["stop_generation"]
                scopes = manager.query(
                    workspace, action="scopes", session_id=session_id,
                    frame_id=stack["stack_frames"][0]["id"], stop_generation=generation,
                )
                self.assertEqual(scopes["scopes"][0]["named_variables"], 5)
                reference = scopes["scopes"][0]["variables_reference"]

                page = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation,
                    filter="named", start=0, count=2,
                )
                self.assertTrue(page["success"], page)
                self.assertEqual(page["returned_variables"], 2)
                self.assertEqual(page["total_variables"], 5)
                self.assertTrue(page["more"])
                self.assertEqual(page["next_start"], 2)
                page = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation,
                    filter="named", start=page["next_start"], count=2,
                )
                self.assertEqual(page["next_start"], 4)
                last = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation,
                    filter="named", start=page["next_start"], count=2,
                )
                self.assertEqual(last["returned_variables"], 1)
                self.assertFalse(last["more"])
                self.assertTrue(last["page_complete"])

                invalid_count = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation, count=0,
                )
                self.assertFalse(invalid_count["success"])
                self.assertEqual(invalid_count["error_code"], "invalid_variable_page")
                invalid_filter = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=reference, stop_generation=generation, filter="all",
                )
                self.assertFalse(invalid_filter["success"])
                self.assertEqual(invalid_filter["error_code"], "invalid_variable_filter")

                unknown_reference = scopes["scopes"][1]["variables_reference"]
                full = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=unknown_reference, stop_generation=generation,
                    start=0, count=5,
                )
                self.assertEqual(full["returned_variables"], 5)
                self.assertIsNone(full["total_variables"])
                self.assertIsNone(full["more"])
                self.assertEqual(full["next_start"], 5)
                exhausted = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=unknown_reference, stop_generation=generation,
                    start=full["next_start"], count=5,
                )
                self.assertEqual(exhausted["returned_variables"], 0)
                self.assertFalse(exhausted["more"])
                self.assertTrue(exhausted["page_complete"])

                malformed = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=scopes["scopes"][2]["variables_reference"],
                    stop_generation=generation,
                )
                self.assertFalse(malformed["success"])
                self.assertEqual(malformed["error_code"], "invalid_variables")
                discrepant = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=scopes["scopes"][3]["variables_reference"],
                    stop_generation=generation,
                )
                self.assertFalse(discrepant["success"])
                self.assertEqual(discrepant["error_code"], "invalid_variables_page")
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_stack_trace_rejects_running_targets_and_unknown_total_is_not_claimed_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            try:
                with patch.dict(os.environ, {"INFLICTION_DAP_NO_STOP": "1"}):
                    started = manager.query(
                        workspace, action="start", adapter="fixture", program="main.py",
                        stop_on_entry=False,
                    )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                running = manager.query(workspace, action="stack_trace", session_id=session_id)
                self.assertFalse(running["success"])
                self.assertEqual(running["error_code"], "debug_target_running")
                for action, extra in (
                    ("scopes", {"frame_id": 10, "stop_generation": 1}),
                    ("variables", {"variables_reference": 20, "stop_generation": 1}),
                    ("evaluate", {"expression": "x", "stop_generation": 1}),
                ):
                    result = manager.query(workspace, action=action, session_id=session_id, **extra)
                    self.assertFalse(result["success"], result)
                    self.assertEqual(result["error_code"], "debug_target_running")
                manager.query(workspace, action="stop", session_id=session_id)
                session_id = ""
                with patch.dict(os.environ, {"INFLICTION_DAP_UNKNOWN_TOTAL": "1"}):
                    started = manager.query(
                        workspace, action="start", adapter="fixture", program="main.py",
                    )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                with patch.dict(os.environ, {"INFLICTION_DAP_UNKNOWN_TOTAL": "1"}):
                    page = manager.query(
                        workspace, action="stack_trace", session_id=session_id, levels=2,
                    )
                self.assertIsNone(page["total_frames"])
                self.assertIsNone(page["more"])
                self.assertEqual(page["next_start_frame"], 2)
                self.assertIsNone(page["page_complete"])
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_manager_configures_exception_filters_and_reads_exception_details(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("raise ValueError('bad input')\n", encoding="utf-8")
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            workspace = Workspace(str(root))
            session_id = ""
            try:
                started = manager.query(
                    workspace, action="start", adapter="fixture", program="main.py",
                    exception_filters=["uncaught"],
                )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                self.assertEqual(started["initial_stop"]["body"]["reason"], "breakpoint")
                self.assertEqual(started["exception_breakpoints"]["breakpoints"][0]["id"], 7)
                resumed = manager.query(workspace, action="continue", session_id=session_id)
                self.assertEqual(resumed["state"], "stopped")
                stopped = manager.query(
                    workspace, action="wait_for_stop", session_id=session_id, timeout_ms=1000,
                )
                self.assertEqual(stopped["event"]["body"]["reason"], "exception")
                info = manager.query(workspace, action="exception_info", session_id=session_id)
                self.assertEqual(info["exception_id"], "ValueError")
                self.assertEqual(info["message"], "bad input")
                self.assertEqual(info["type_name"], "ValueError")
                self.assertEqual(info["break_mode"], "unhandled")
                self.assertIn("main.py:4", info["stack_trace"])
                manager.query(workspace, action="stop", session_id=session_id)
                session_id = ""
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_exception_info_requires_exception_stop_and_supported_filter(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("print('fixture')\n", encoding="utf-8")
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            workspace = Workspace(str(root))
            session_id = ""
            try:
                unsupported = manager.query(
                    workspace, action="start", adapter="fixture", program="main.py",
                    exception_filters=["everything"],
                )
                self.assertFalse(unsupported["success"])
                self.assertEqual(unsupported["error_code"], "unsupported_exception_filter")
                started = manager.query(
                    workspace, action="start", adapter="fixture", program="main.py",
                )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                result = manager.query(workspace, action="exception_info", session_id=session_id)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "no_exception_stop")
                manager.query(workspace, action="continue", session_id=session_id)
                timeout_result = manager.query(
                    workspace, action="wait_for_stop", session_id=session_id, timeout_ms=50,
                )
                self.assertTrue(timeout_result["success"], timeout_result)
                self.assertTrue(timeout_result["waiting"], timeout_result)
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_function_breakpoints_follow_advertised_capabilities_and_replace_by_name(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("def main(): pass\n", encoding="utf-8")
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            capture = root / "dap.jsonl"
            try:
                with patch.dict(os.environ, {"INFLICTION_DAP_NO_FUNCTION_BREAKPOINTS": "1"}):
                    unsupported = manager.query(
                        workspace, action="start", adapter="fixture", program="main.py",
                        function_breakpoints=[{"name": "main"}],
                    )
                self.assertFalse(unsupported["success"])
                self.assertEqual(unsupported["error_code"], "unsupported_function_breakpoints")

                with patch.dict(os.environ, {"INFLICTION_DAP_NO_CONDITIONAL_BREAKPOINTS": "1"}):
                    unsupported_condition = manager.query(
                        workspace, action="start", adapter="fixture", program="main.py",
                        breakpoints=[{"line": 1, "condition": "ready"}],
                    )
                self.assertFalse(unsupported_condition["success"])
                self.assertEqual(unsupported_condition["error_code"], "unsupported_conditional_breakpoint")

                with patch.dict(os.environ, {"INFLICTION_DAP_CAPTURE": str(capture)}):
                    started = manager.query(
                        workspace, action="start", adapter="fixture", program="main.py",
                        function_breakpoints=[{"name": "main", "condition": "ready", "hitCondition": "2"}],
                    )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                changed = manager.query(
                    workspace, action="set_function_breakpoints", session_id=session_id,
                    function_breakpoints=[{"name": "parse_request", "hitCondition": "3"}],
                )
                self.assertTrue(changed["success"], changed)
                requests = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
                updates = [item["arguments"]["breakpoints"] for item in requests
                           if item.get("command") == "setFunctionBreakpoints"]
                self.assertEqual(updates[-1], [{"name": "parse_request", "hitCondition": "3"}])
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_start_breakpoints_bind_to_workspace_source_for_compiled_targets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
            (root / "main.exe").write_bytes(b"fixture")
            capture = root / "dap.jsonl"
            workspace = Workspace(str(root))
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            session_id = ""
            try:
                missing_source = manager.query(
                    workspace, action="start", adapter="fixture", program="main.exe",
                    breakpoints=[{"line": 1}],
                )
                self.assertFalse(missing_source["success"])
                self.assertEqual(missing_source["error_code"], "breakpoint_source_required")
                with patch.dict(os.environ, {"INFLICTION_DAP_CAPTURE": str(capture)}):
                    started = manager.query(
                        workspace, action="start", adapter="fixture", program="main.exe",
                        breakpoint_path="main.cpp", breakpoints=[{"line": 1}],
                    )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                self.assertEqual(started["breakpoint_source"], "main.cpp")
                self.assertEqual(started["breakpoints"]["breakpoints"][0]["line"], 2)
                missing_update_source = manager.query(
                    workspace, action="set_breakpoints", session_id=session_id,
                    breakpoints=[{"line": 1}],
                )
                self.assertFalse(missing_update_source["success"])
                self.assertEqual(missing_update_source["error_code"], "breakpoint_source_required")
                updated = manager.query(
                    workspace, action="set_breakpoints", session_id=session_id,
                    path="main.cpp", breakpoints=[{"line": 1}],
                )
                self.assertTrue(updated["success"], updated)
                self.assertEqual(updated["breakpoints"][0]["line"], 2)
                requests = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
                request = next(item for item in reversed(requests) if item.get("command") == "setBreakpoints")
                self.assertEqual(request["arguments"]["source"]["path"], str((root / "main.cpp").resolve()))
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_real_lldb_adapter_binds_compiled_line_and_function_breakpoints(self):
        compiler = shutil.which("clang++") or shutil.which("g++")
        if not compiler:
            self.skipTest("No C++ compiler is installed")
        manager = DebugAdapterManager(request_timeout=30)
        try:
            status = manager.query(Workspace(str(Path.cwd())), action="status")
            cpp = next((item for item in status.get("adapters", []) if item.get("adapter") == "cpp"), {})
            if not cpp.get("available"):
                self.skipTest("lldb-dap is not installed")
        finally:
            manager.close_all()

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "main.cpp"
            binary = root / "main.exe"
            source.write_text(
                '#include <cstdio>\nint main() {\n  int value = 42;\n'
                '  std::printf("%d\\n", value);\n  return 0;\n}\n',
                encoding="utf-8",
            )
            compiled = subprocess.run(
                [compiler, "-g", "-O0", str(source), "-o", str(binary)],
                cwd=root, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr[-2_000:])

            workspace = Workspace(str(root))
            manager = DebugAdapterManager(request_timeout=30)
            session_id = ""
            try:
                started = manager.query(
                    workspace, action="start", adapter="cpp", program="main.exe",
                    breakpoint_path="main.cpp", stop_on_entry=True,
                    breakpoints=[{"line": 3}], function_breakpoints=[{"name": "main"}],
                )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                self.assertEqual(started["breakpoint_source"], "main.cpp")
                self.assertTrue(started["breakpoints"]["breakpoints"][0]["verified"])
                self.assertTrue(started["function_breakpoints"]["breakpoints"][0]["verified"])
                self.assertEqual(started["initial_stop"]["body"]["reason"], "entry")

                resumed = manager.query(workspace, action="continue", session_id=session_id)
                self.assertTrue(resumed["success"], resumed)
                stopped = manager.query(
                    workspace, action="wait_for_stop", session_id=session_id, timeout_ms=10_000,
                )
                self.assertFalse(stopped["waiting"], stopped)
                self.assertEqual(stopped["event"]["body"]["reason"], "breakpoint")
                trace = manager.query(workspace, action="stack_trace", session_id=session_id)
                self.assertTrue(trace["success"], trace)
                self.assertEqual(trace["stack_frames"][0]["name"], "main")
                self.assertEqual(trace["stack_frames"][0]["source"], "main.cpp")
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_known_adapters_receive_their_protocol_specific_launch_types(self):
        profiles = {
            "python": ("python", "python", "stopOnEntry", "main.py"),
            "javascript": ("pwa-node", "pwa-node", "stopOnEntry", "main.js"),
            "csharp": ("coreclr", "coreclr", "stopAtEntry", "app.dll"),
            "cpp": ("lldb-dap", "lldb-dap", "stopOnEntry", "app.exe"),
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            adapter_script = root / "adapter.py"
            adapter_script.write_text(FAKE_ADAPTER, encoding="utf-8")
            workspace = Workspace(str(root))
            for name, (adapter_id, launch_type, stop_field, program_name) in profiles.items():
                with self.subTest(adapter=name):
                    program = root / program_name
                    program.write_text("pass\n", encoding="utf-8")
                    capture = root / f"{name}.jsonl"
                    manager = DebugAdapterManager({name: [sys.executable, "-u", str(adapter_script)]})
                    try:
                        with patch.dict(os.environ, {"INFLICTION_DAP_CAPTURE": str(capture)}):
                            started = manager.query(
                                workspace, action="start", adapter=name,
                                program=program_name, stop_on_entry=True,
                            )
                        self.assertTrue(started["success"], started)
                    finally:
                        manager.close_all()

                    requests = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
                    initialize = next(item["arguments"] for item in requests if item.get("command") == "initialize")
                    launch = next(item["arguments"] for item in requests if item.get("command") == "launch")
                    self.assertEqual(initialize["adapterID"], adapter_id)
                    self.assertEqual(launch["type"], launch_type)
                    self.assertTrue(launch[stop_field])
                    other_stop_field = "stopAtEntry" if stop_field == "stopOnEntry" else "stopOnEntry"
                    self.assertNotIn(other_stop_field, launch)

    def test_program_must_exist_inside_workspace_and_be_python_source(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            adapter = root / "adapter.py"
            adapter.write_text(FAKE_ADAPTER, encoding="utf-8")
            (root / "main.py").write_text("pass\n", encoding="utf-8")
            manager = DebugAdapterManager({"fixture": [sys.executable, "-u", str(adapter)]})
            workspace = Workspace(str(root))
            try:
                for program in (str(Path(outside) / "evil.py"), "missing.py", "main.dll"):
                    result = manager.query(
                        workspace, action="start", adapter="fixture", program=program,
                    )
                    self.assertFalse(result["success"])
                self.assertEqual(manager.session_count, 0)
            finally:
                manager.close_all()

    def test_real_debugpy_adapter_steps_and_evaluates_workspace_variables(self):
        if not _python_adapter_command():
            self.skipTest("debugpy DAP adapter is not installed")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text(
                "value = 40\nresult = value + 2\nprint(result)\n",
                encoding="utf-8",
            )
            workspace = Workspace(str(root))
            manager = DebugAdapterManager(request_timeout=30)
            session_id = ""
            try:
                started = manager.query(
                    workspace, action="start", program="main.py", stop_on_entry=True,
                    breakpoints=[{"line": 2}],
                )
                self.assertTrue(started["success"], started)
                self.assertEqual(started["state"], "stopped")
                session_id = started["session_id"]
                self.assertEqual(started["initial_stop"]["body"]["reason"], "entry")
                self.assertTrue(started["breakpoints"]["breakpoints"][0]["verified"])
                manager.query(workspace, action="next", session_id=session_id)
                manager.query(workspace, action="next", session_id=session_id)
                stack = manager.query(
                    workspace, action="stack_trace", session_id=session_id, levels=1,
                )
                self.assertTrue(stack["success"], stack)
                self.assertEqual(stack["returned_frames"], 1)
                if stack["next_start_frame"] is not None:
                    page = manager.query(
                        workspace, action="stack_trace", session_id=session_id,
                        start_frame=stack["next_start_frame"], levels=1,
                        stop_generation=stack["stop_generation"],
                    )
                    self.assertTrue(page["success"], page)
                frame_id = stack["stack_frames"][0]["id"]
                scopes = manager.query(
                    workspace, action="scopes", session_id=session_id,
                    frame_id=frame_id, stop_generation=stack["stop_generation"],
                )
                self.assertTrue(scopes["success"], scopes)
                local_scope = next(
                    item for item in scopes["scopes"]
                    if item["name"].casefold() == "locals" and item["variables_reference"] > 0
                )
                local_variables = manager.query(
                    workspace, action="variables", session_id=session_id,
                    variables_reference=local_scope["variables_reference"],
                    stop_generation=stack["stop_generation"], count=20,
                )
                self.assertTrue(local_variables["success"], local_variables)
                self.assertIn("value", {item["name"] for item in local_variables["variables"]})
                value = manager.query(
                    workspace, action="evaluate", session_id=session_id,
                    expression="value", frame_id=frame_id, stop_generation=stack["stop_generation"],
                )
                self.assertTrue(value["success"], value)
                self.assertEqual(value["result"], "40")
                watches = manager.query(
                    workspace, action="set_watches", session_id=session_id,
                    expressions=["value", "value + 2"],
                )
                self.assertTrue(watches["success"], watches)
                watch_values = manager.query(
                    workspace, action="watch_values", session_id=session_id,
                    frame_id=frame_id, stop_generation=stack["stop_generation"],
                )
                self.assertTrue(watch_values["success"], watch_values)
                self.assertEqual([item["result"] for item in watch_values["results"]], ["40", "42"])
                stack = manager.query(workspace, action="stack_trace", session_id=session_id)
                result = manager.query(
                    workspace, action="evaluate", session_id=session_id,
                    expression="result", frame_id=stack["stack_frames"][0]["id"],
                    stop_generation=stack["stop_generation"],
                )
                self.assertTrue(result["success"], result)
                self.assertEqual(result["result"], "42")
                watch_values = manager.query(
                    workspace, action="watch_values", session_id=session_id,
                    frame_id=stack["stack_frames"][0]["id"],
                    stop_generation=stack["stop_generation"],
                )
                self.assertEqual([item["result"] for item in watch_values["results"]], ["40", "42"])
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_real_debugpy_adapter_reports_uncaught_exception_details(self):
        if not _python_adapter_command():
            self.skipTest("debugpy DAP adapter is not installed")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text(
                "def fail():\n    raise ValueError('fixture exception')\n\nfail()\n",
                encoding="utf-8",
            )
            workspace = Workspace(str(root))
            manager = DebugAdapterManager(request_timeout=30)
            session_id = ""
            try:
                started = manager.query(
                    workspace, action="start", program="main.py", stop_on_entry=True,
                    exception_filters=["uncaught"],
                    function_breakpoints=[{"name": "fail"}],
                )
                self.assertTrue(started["success"], started)
                session_id = started["session_id"]
                self.assertEqual(started["initial_stop"]["body"]["reason"], "entry")
                self.assertTrue(started["function_breakpoints"]["breakpoints"][0]["verified"])
                resumed = manager.query(workspace, action="continue", session_id=session_id)
                self.assertTrue(resumed["success"], resumed)
                stopped = manager.query(
                    workspace, action="wait_for_stop", session_id=session_id, timeout_ms=10_000,
                )
                self.assertFalse(stopped["waiting"], stopped)
                self.assertEqual(stopped["event"]["body"]["reason"], "function breakpoint")
                manager.query(workspace, action="continue", session_id=session_id)
                stopped = manager.query(
                    workspace, action="wait_for_stop", session_id=session_id, timeout_ms=10_000,
                )
                self.assertFalse(stopped["waiting"], stopped)
                self.assertEqual(stopped["event"]["body"]["reason"], "exception")
                info = manager.query(workspace, action="exception_info", session_id=session_id)
                self.assertTrue(info["success"], info)
                self.assertTrue(info["exception_id"].startswith("ValueError"), info)
                self.assertEqual(info["message"], "fixture exception")
                self.assertEqual(info["break_mode"], "unhandled")
                self.assertIn("main.py", info["stack_trace"])
            finally:
                if session_id:
                    manager.query(workspace, action="stop", session_id=session_id)
                manager.close_all()

    def test_debug_adapter_tool_schema_is_registered_and_not_parallel_read(self):
        registration = TOOL_REGISTRY.get("debug_adapter")
        self.assertIsNotNone(registration)
        self.assertNotIn("parallel_read", registration.capabilities)
        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item.get("function", {}).get("name") == "debug_adapter")
        for marker in ("pwa-node", "coreclr", "lldb-dap", "stdio"):
            self.assertIn(marker, schema["description"])
        properties = schema["parameters"]["properties"]
        self.assertIn("breakpoint_path", properties)
        self.assertIn("Erforderlich", properties["stop_generation"]["description"])
        self.assertEqual(properties["variables_reference"]["maximum"], 2_147_483_647)
        self.assertEqual(properties["expressions"]["maxItems"], 64)
        self.assertEqual(
            properties["context"]["enum"],
            ["watch", "repl", "hover", "clipboard", "variables"],
        )
        for action in ("status", "start", "set_breakpoints", "set_function_breakpoints", "set_exception_breakpoints", "exception_info", "wait_for_stop", "continue", "next", "step_in", "step_out", "stack_trace", "scopes", "variables", "evaluate", "set_watches", "watch_list", "watch_values", "stop"):
            self.assertEqual(
                TOOL_REGISTRY.validate_arguments("debug_adapter", {"action": action}), "",
            )
        with tempfile.TemporaryDirectory() as temp:
            ok, raw = run_tool(Workspace(temp), "debug_adapter", {"action": "status"})
            self.assertTrue(ok)
            self.assertTrue(json.loads(raw)["success"])

    def test_agent_selects_dap_for_runtime_debug_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            for task in (
                "Debugge main.py mit Breakpoint und zeige den Stacktrace",
                "Start a DAP debug session and step into the function",
                "Pruefe den Runtimefehler mit dem Debugger",
            ):
                names = {schema["function"]["name"] for schema in agent._tools_for_task(task)}
                self.assertIn("debug_adapter", names, task)


if __name__ == "__main__":
    unittest.main()
