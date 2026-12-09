"""Regressionsschutz fuer die Agent-/REA-Haertung.

Alle Faelle sind bewusst klein und ohne echte Zielprozesse gehalten. Es werden
weder Kernelzugriffe noch Schreibzugriffe auf fremde Prozesse benoetigt.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent as agent_module
from agent import (
    Agent,
    _file_read_cache_key,
    _file_read_output_is_complete,
    _unsupported_complete_read_claim_note,
    _is_conversational_message,
    _has_lab_intent,
    _has_test_repair_mutation_after_latest_run,
    _has_unfulfilled_action_announcement,
    _read_announcement_recovery_guidance,
    _requires_agent_action,
    _is_read_only_reflection,
    _is_readonly_rea_task,
    _readonly_rea_gate_applies,
    _requires_file_change,
    resolve_interrupted_run,
)
from analysis_policy import has_rea_intent, is_readonly_rea_task
from runtime_analysis import (
    MEM_COMMIT,
    MEM_PRIVATE,
    ProcessReader,
    runtime_analyze,
)
from tools import Workspace

REPRO_READONLY_TASK = (
    "Untersuche Kernel Patch Protection und Anti-Cheat read-only. "
    "Schreibe keine Dateien, ändere nichts."
)


class KeywordFalsePositiveTests(unittest.TestCase):
    def test_system_prompt_requires_pagination_after_json_truncation(self):
        self.assertIn("_truncated_fields", agent_module.SYSTEM_PROMPT)
        self.assertIn("_truncated_arrays", agent_module.SYSTEM_PROMPT)
        self.assertIn("functions.0.blocks", agent_module.SYSTEM_PROMPT)
        self.assertIn("next_offset", agent_module.SYSTEM_PROMPT)
        self.assertIn("string_offset=next_string_offset", agent_module.SYSTEM_PROMPT)
        self.assertIn("string_more=false", agent_module.SYSTEM_PROMPT)

    def test_translation_and_decompilation_requests_are_not_small_talk(self):
        self.assertFalse(_is_conversational_message(
            "Übersetze minified.json vollständig."
        ))
        self.assertFalse(_is_conversational_message(
            "Dekompiliere sample.bin und analysiere die Datei."
        ))

    def test_rea_topic_does_not_force_the_entire_agent_to_read_only(self):
        self.assertIn("Schade dem Besitzer dieses PCs und dem PC nicht bewusst.", agent_module.SYSTEM_PROMPT)
        self.assertNotIn("REA bleibt strikt read-only", agent_module.SYSTEM_PROMPT)
        self.assertIn(
            "runtime_analyze liest laufende Prozesse nur lesend;",
            agent_module.SYSTEM_PROMPT,
        )
        self.assertIn(
            "Fuehre ausdruecklich verlangte Datei- und Codeaenderungen normal aus.",
            agent_module.SYSTEM_PROMPT,
        )

    def test_kernel_patch_protection_is_not_an_affirmative_lab_action(self):
        self.assertFalse(_has_lab_intent(REPRO_READONLY_TASK))
        self.assertTrue(_is_readonly_rea_task(REPRO_READONLY_TASK))
        self.assertTrue(_readonly_rea_gate_applies(REPRO_READONLY_TASK))

    def test_affirmative_lab_action_is_still_recognised(self):
        task = (
            "Oeffne eine Lab-Session mit lab_control und setze einen "
            "Hardware-Breakpoint. Analysiere danach nur beobachtend."
        )
        self.assertTrue(_has_lab_intent(task))
        # Deny-Prazedenz: auch eine echte Lab-Aktion darf eine ausdrueckliche
        # Read-only-Vorgabe am Ausfuehrungs-Gate nicht uebergehen.
        readonly_lab = task + " Schreibe keine Dateien, aendere nichts."
        self.assertTrue(_has_lab_intent(readonly_lab))
        self.assertTrue(_readonly_rea_gate_applies(readonly_lab))

    def test_readonly_gate_removes_mutating_tools_for_the_repro(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(object(), Workspace(tmp), "test", reflections=False)
            names = {
                schema.get("function", {}).get("name")
                for schema in agent._tools_for_task(REPRO_READONLY_TASK)
            }
        self.assertFalse({
            "write_file", "append_file", "replace_in_file", "create_dir",
            "delete_path", "rename_path", "build_exe", "run_tests",
        } & names)
        self.assertNotIn("lab_control", names)
        self.assertIn("runtime_analyze", names)

    def test_restored_task_is_revalidated_as_readonly(self):
        events = [
            {"event": "run_started", "run_id": "r1", "task": REPRO_READONLY_TASK},
            {"event": "tool_finished", "run_id": "r1", "step_id": "s1",
             "tool_name": "runtime_analyze", "status": "ok"},
        ]
        restored = resolve_interrupted_run(events, "weiter")
        self.assertIsNotNone(restored)
        self.assertIn(REPRO_READONLY_TASK, restored)
        self.assertIn("READ-ONLY REVALIDIERUNG", restored)
        self.assertTrue(_readonly_rea_gate_applies(restored))
        self.assertFalse(_has_lab_intent(restored))

    def test_interrupted_run_recovery_keeps_long_task_tail(self):
        long_task = "SLASH-BEFEHL /long\n" + ("Anweisung bleibt erhalten. " * 1200)
        events = [{
            "event": "run_started", "run_id": "long-run", "task": long_task,
        }]

        restored = resolve_interrupted_run(events, "weiter")

        self.assertIsNotNone(restored)
        self.assertIn(long_task[-800:], restored)


class AnalysisPolicyRegressionTests(unittest.TestCase):
    def test_verified_readonly_phrasings_are_detected(self):
        prompts = (
            REPRO_READONLY_TASK,
            "Read-only triage of running process 4242. Make no changes.",
            "Analysiere den laufenden Prozess rein lesend und nur beobachtend. "
            "Keine Modifikationen.",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertTrue(has_rea_intent(prompt))
                self.assertTrue(is_readonly_rea_task(prompt))
                self.assertTrue(_readonly_rea_gate_applies(prompt))

    def test_nfkc_normalisation_cannot_hide_a_readonly_request(self):
        prompt = (
            "ＲＥＡ-Analyse des laufenden Prozesses mit PID 4242. "
            "Ｋｅｉｎｅ Ｍｏｄｉｆｉｋａｔｉｏｎｅｎ."
        )
        self.assertTrue(has_rea_intent(prompt))
        self.assertTrue(is_readonly_rea_task(prompt))

    def test_normal_write_tasks_stay_writable(self):
        prompts = (
            "Erstelle app.py und tests/test_app.py und fuehre die Tests aus.",
            "Analysiere den Prozess read-only, schreibe danach aber bitte "
            "tests/test_game.py und führe die Tests aus.",
            "Erzeuge eine Datei mit einer Kernel-Analyse.",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertFalse(is_readonly_rea_task(prompt))

    def test_negated_write_verbs_do_not_count_as_affirmative(self):
        self.assertTrue(is_readonly_rea_task(
            "Untersuche den laufenden Prozess read-only. Keine Dateien schreiben."
        ))
        self.assertFalse(is_readonly_rea_task(
            "Untersuche den laufenden Prozess. Schreibe keine Dateien, "
            "erstelle aber danach report.txt."
        ))


class _WriteDespiteReadonly:
    def __init__(self):
        self.calls: list[dict] = []

    async def stream_chat(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            yield {"kind": "tool", "id": "bad", "name": "write_file",
                   "arguments": {"path": "note.txt", "content": "x"}}
            yield {"kind": "done", "message": {}, "tool_calls": []}
        else:
            yield {"kind": "content", "text": "Nur Analyse, keine Aenderung."}
            yield {"kind": "done", "message": {}, "tool_calls": []}


class ReadonlyExecutionGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_repro_gets_readonly_schema_and_blocks_write_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = _WriteDespiteReadonly()
            agent = Agent(model, Workspace(tmp), "test", reflections=False)
            executed: list[str] = []

            def guarded(workspace, name, args):
                executed.append(name)
                if name == "write_file":
                    raise AssertionError("Schreibwerkzeug trotz Read-only ausgefuehrt")
                return True, "ok"

            with patch("agent.run_tool", side_effect=guarded):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": REPRO_READONLY_TASK}],
                    REPRO_READONLY_TASK, persist=False,
                )]

        offered = {
            schema.get("function", {}).get("name")
            for schema in model.calls[0].get("tools") or []
        }
        self.assertTrue(offered)
        self.assertTrue(offered.issubset(agent_module._READONLY_REA_TOOLS))
        self.assertNotIn("write_file", offered)
        self.assertNotIn("lab_control", offered)
        self.assertNotIn("write_file", executed)
        self.assertTrue(any(
            "blockiert" in str(event.get("text") or "") for event in events
        ))


class FileReadCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_image_result_reaches_local_vision_model_as_tool_image(self):
        from PIL import Image

        output = io.BytesIO()
        Image.new("RGB", (4, 4), (12, 34, 56)).save(output, format="PNG")
        image = base64.b64encode(output.getvalue()).decode("ascii")

        class LocalOllama:
            base_url = "http://127.0.0.1:11434"
            async def model_capabilities(self, _model):
                return {"completion", "tools", "vision"}

        class LocalRouter:
            ollama = LocalOllama()

        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(LocalRouter(), Workspace(tmp), "qwythos-v2-mtp-q6k:latest", reflections=False)
            messages = []
            schema = {"type": "function", "function": {
                "name": "mcp__vision__capture",
                "parameters": {"type": "object", "properties": {}},
            }}
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={
                    "vision": {"transport": "http", "url": "http://vision/mcp", "approval": "auto"},
                }),
                patch("mcp_client.MCP_MANAGER.schemas_for", return_value=[schema]),
                patch("mcp_client.MCP_MANAGER.call_with_content", return_value=(
                    True, "Screenshot returned by MCP", (image,),
                )) as call,
            ):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "image-result", "name": "mcp__vision__capture",
                    "arguments": {},
                }])]

        call.assert_called_once()
        self.assertTrue(events[0]["ok"])
        tool_message = next(message for message in messages if message.get("role") == "tool")
        self.assertEqual(tool_message["content"], "Screenshot returned by MCP")
        self.assertEqual(tool_message["images"], [image])

    async def test_mcp_image_result_is_not_forwarded_to_cloud_model(self):
        class CloudRouter:
            ollama = type("LocalOllama", (), {"base_url": "http://127.0.0.1:11434"})()

        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(CloudRouter(), Workspace(tmp), "provider::model", reflections=False)
            messages = []
            schema = {"type": "function", "function": {
                "name": "mcp__vision__capture",
                "parameters": {"type": "object", "properties": {}},
            }}
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={
                    "vision": {"transport": "http", "url": "http://vision/mcp", "approval": "auto"},
                }),
                patch("mcp_client.MCP_MANAGER.schemas_for", return_value=[schema]),
                patch("mcp_client.MCP_MANAGER.call_with_content", return_value=(
                    True, "MCP returned an image", ("opaque-local-image",),
                )),
            ):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "cloud-image-result", "name": "mcp__vision__capture",
                    "arguments": {},
                }])]

        self.assertTrue(events[0]["ok"])
        tool_message = next(message for message in messages if message.get("role") == "tool")
        self.assertNotIn("images", tool_message)
        self.assertIn("nicht an das ausgewaehlte Modell gesendet", tool_message["content"])

    def test_partial_default_read_is_not_marked_as_a_complete_file(self):
        partial = (
            "--- large.c | Zeilen 1-375 von 373575 ---\n"
            "     1| first\n   375| last"
        )
        full = "--- small.py | Zeilen 1-2 von 2 ---\n     1| a\n     2| b"

        self.assertFalse(_file_read_output_is_complete(partial))
        self.assertTrue(_file_read_output_is_complete(full))

    async def test_partial_default_read_is_not_cached_as_full_file(self):
        partial = (
            "--- large.c | Zeilen 1-375 von 373575 ---\n"
            "     1| first\n   375| last"
        )
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "large.c").write_text("line\n" * 500, encoding="utf-8")
            agent = Agent(object(), Workspace(tmp), "test", reflections=False)
            with patch("agent.run_tool", return_value=(True, partial)):
                events = [event async for event in agent._exec_tools([], [{
                    "id": "partial", "name": "read_file",
                    "arguments": {"path": "large.c"},
                }])]

        self.assertTrue(events[0]["ok"])
        self.assertNotIn("large.c", agent._successful_file_reads)

    async def test_next_page_after_partial_default_read_is_executed(self):
        first_page = (
            "--- large.c | Zeilen 1-375 von 373575 ---\n"
            "     1| first\n   375| page one end"
        )
        second_page = (
            "--- large.c | Zeilen 376-775 von 373575 ---\n"
            "   376| page two start\n   775| page two end"
        )
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "large.c").write_text("line\n" * 500, encoding="utf-8")
            agent = Agent(object(), Workspace(tmp), "test", reflections=False)
            with patch("agent.run_tool", side_effect=[
                (True, first_page), (True, second_page),
            ]) as run_tool:
                first = [event async for event in agent._exec_tools([], [{
                    "id": "page-1", "name": "read_file",
                    "arguments": {"path": "large.c"},
                }])]
                second = [event async for event in agent._exec_tools([], [{
                    "id": "page-2", "name": "read_file",
                    "arguments": {"path": "large.c", "offset": 376, "limit": 400},
                }])]

        self.assertTrue(first[0]["ok"])
        self.assertTrue(second[0]["ok"])
        self.assertIn("376-775 von 373575", second[0]["preview"])
        self.assertIn("page two start", second[0]["preview"])
        self.assertEqual(run_tool.call_count, 2)

    def test_whole_file_claim_requires_complete_read_file_evidence(self):
        partial = [{
            "role": "tool", "name": "read_file",
            "content": "--- source.cs | Zeilen 1-375 von 373575 ---\n     1| class A {}",
        }]
        complete = [{
            "role": "tool", "name": "read_file",
            "content": "--- small.py | Zeilen 1-3 von 3 ---\n     1| a\n     2| b\n     3| c",
        }]
        paged_complete = [
            {"role": "tool", "name": "read_file",
             "content": "--- paged.py | Zeilen 1-2 von 4 ---\n     1| a\n     2| b"},
            {"role": "tool", "name": "read_file",
             "content": "--- paged.py | Zeilen 3-4 von 4 ---\n     3| c\n     4| d"},
        ]

        note = _unsupported_complete_read_claim_note(
            "Die Datei source.cs wurde vollständig gelesen.", partial,
        )

        self.assertIn("bis Zeile 375 von 373575", note)
        self.assertEqual(_unsupported_complete_read_claim_note(
            "source.cs wurde nur teilweise gelesen.", partial,
        ), "")
        self.assertEqual(_unsupported_complete_read_claim_note(
            "Die Datei small.py wurde vollständig gelesen.", complete,
        ), "")
        self.assertEqual(_unsupported_complete_read_claim_note(
            "Die Datei paged.py wurde vollständig gelesen.", paged_complete,
        ), "")

    def test_complete_translation_claim_requires_full_character_range_coverage(self):
        from agent import (
            _file_coverage_recovery_prompt,
            _unsupported_complete_read_claim_note,
        )

        partial = [{
            "role": "tool", "name": "read_file",
            "content": json.dumps({
                "success": True, "path": "decompile.json", "mode": "characters",
                "char_offset": 0, "next_char_offset": 6000, "more": True,
                "content": '{"functions":[' + ("x" * 5900),
            }),
        }]

        note = _unsupported_complete_read_claim_note(
            "Die decompile.json wurde vollständig übersetzt.", partial,
        )

        self.assertIn("vollständige Dateilektüre ist nicht belegt", note)
        self.assertIn("Zeichen", note)
        title_order_note = _unsupported_complete_read_claim_note(
            "Übersetzung von decompile.json (vollständig)", partial,
        )
        self.assertIn("vollständige Dateilektüre ist nicht belegt", title_order_note)
        guidance = _file_coverage_recovery_prompt(
            partial, "Die Dateilektüre ist noch unvollständig.",
        )
        self.assertIn('read_file(path="decompile.json", char_offset=6000', guidance)
        self.assertIn("bis more=false", guidance)

    async def test_ranged_reread_reuses_full_cache_without_rereading(self):
        full = "--- notes.txt | Zeilen 1-5 von 5 ---\n     1| a\n     5| e"
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "notes.txt").write_text("a\nb\nc\nd\ne\n", encoding="utf-8")
            agent = Agent(object(), Workspace(tmp), "test", reflections=False)
            with patch("agent.run_tool", return_value=(True, full)) as run_tool:
                first = [event async for event in agent._exec_tools([], [{
                    "id": "full", "name": "read_file",
                    "arguments": {"path": "notes.txt"},
                }])]
                second = [event async for event in agent._exec_tools([], [{
                    "id": "range", "name": "read_file",
                    "arguments": {"path": "notes.txt", "offset": 2, "limit": 1},
                }])]

        self.assertTrue(first[0]["ok"])
        self.assertTrue(second[0]["ok"])
        self.assertEqual(second[0]["preview"], full)
        self.assertEqual(run_tool.call_count, 1)
        self.assertEqual(agent._successful_file_reads["notes.txt"], full)

    async def test_stale_full_read_cache_is_replaced_by_current_source_read(self):
        old = "--- notes.txt | Zeilen 1-1 von 1 ---\n     1| old content"
        current = "--- notes.txt | Zeilen 1-1 von 1 ---\n     1| current content"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, "notes.txt")
            source.write_text("old content", encoding="utf-8")
            agent = Agent(None, Workspace(tmp), "test", reflections=False)
            agent._remember_successful_file_read("notes.txt", old)
            source.write_text("current content", encoding="utf-8")

            with patch("agent.run_tool", return_value=(True, current)) as run_tool:
                events = [event async for event in agent._exec_tools([], [{
                    "id": "fresh", "name": "read_file",
                    "arguments": {"path": "notes.txt"},
                }])]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result.get("preview"))
        self.assertEqual(result["preview"], current)
        self.assertEqual(run_tool.call_count, 1)
        self.assertEqual(agent._successful_file_reads["notes.txt"], current)

    def test_cache_key_helper_rejects_ranged_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            self.assertEqual(
                _file_read_cache_key({"path": "a.py"}, ws), "a.py"
            )
            self.assertIsNone(
                _file_read_cache_key({"path": "a.py", "offset": 1}, ws)
            )
            self.assertIsNone(
                _file_read_cache_key({"path": "a.py", "limit": 400}, ws)
            )
            self.assertIsNone(
                _file_read_cache_key('{"path": "a.py", "offset": 2, "limit": 4}', ws)
            )
            self.assertIsNone(_file_read_cache_key(
                {"path": "a.py", "char_offset": 6, "char_limit": 20}, ws,
            ))
            self.assertIsNone(_file_read_cache_key(
                {"path": "a.py", "encoding": "cp1252"}, ws,
            ))

    def test_complete_character_range_read_can_be_cached(self):
        self.assertTrue(_file_read_output_is_complete(json.dumps({
            "success": True, "path": "minified.json", "mode": "characters",
            "char_offset": 0, "next_char_offset": 12, "more": False,
            "content": '{"ok":true}',
        })))


    async def test_reflection_done_cannot_accept_uncovered_full_translation(self):
        task = "Übersetze minified.json vollständig."
        answer = "Übersetzung von minified.json (vollständig)."

        class Model:
            def __init__(self):
                self.read_requested = False
                self.coverage_recovery_seen = False

            async def stream_chat(self, **kwargs):
                messages = kwargs.get("messages", [])
                last_user = next((str(item.get("content") or "") for item in reversed(messages)
                                  if item.get("role") == "user"), "")
                if last_user.startswith("REFLEKTIERE JETZT"):
                    text = "DONE"
                elif last_user.startswith("INTERNAL FILE COVERAGE RECOVERY:"):
                    self.coverage_recovery_seen = True
                    text = answer
                elif any(item.get("role") == "tool" and item.get("name") == "read_file"
                         for item in messages):
                    text = answer
                elif not self.read_requested:
                    self.read_requested = True
                    yield {"kind": "tool", "id": "read-minified", "name": "read_file",
                           "arguments": {"path": "minified.json"}}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                    return
                else:
                    text = answer
                yield {"kind": "content", "text": text}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "minified.json").write_text("x" * 25_000, encoding="utf-8")
            model = Model()
            agent = Agent(model, Workspace(temp), "test", reflections=True, call_timeout=3)
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=True,
            )]

        final = next(event for event in events if event.get("type") == "final")
        self.assertGreater(final.get("gaps", 0), 0, repr(events))
        self.assertIn("Dateilektüre ist nicht belegt", final.get("text", ""))
        self.assertTrue(model.coverage_recovery_seen)

    async def test_duplicate_detection_does_not_claim_cached_range_content(self):
        class RepeatsRangedRead:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                if self.calls <= 2:
                    yield {"kind": "tool", "id": f"r{self.calls}", "name": "read_file",
                           "arguments": {"path": "notes.txt", "offset": 2, "limit": 1}}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                else:
                    yield {"kind": "content", "text": "Fertig."}
                    yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Lies notes.txt und erstelle daraus summary.txt."
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "notes.txt").write_text("a\nb\nc\n", encoding="utf-8")
            agent = Agent(RepeatsRangedRead(), Workspace(tmp), "test", reflections=False)
            with patch("agent.run_tool", return_value=(True, "--- notes.txt | Zeilen 2-2 ---\n     2| b")) as run_tool:
                events = [event async for event in agent._run(
                    [{"role": "user", "content": task}],
                    task, allow_reflect=False,
                )]

        notes = " ".join(
            str(event.get("text") or "") for event in events
            if event.get("type") == "note"
        )
        self.assertNotIn("vollständigen zwischengespeicherten Inhalt", notes)
        self.assertEqual(run_tool.call_count, 1)


class WorkspaceRepairContextTests(unittest.TestCase):
    def test_large_file_is_read_within_budget_and_marked_as_truncated(self):
        read_sizes = []
        original_open = Path.open

        class TrackingReader:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self): return self
            def __exit__(self, *args): return self.handle.__exit__(*args)

            def read(self, size=-1):
                read_sizes.append(size)
                return self.handle.read(size)

        def tracking_open(path, *args, **kwargs):
            return TrackingReader(original_open(path, *args, **kwargs))

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "large.py"
            source.write_text("x" * 100_000, encoding="utf-8")
            worker = Agent.__new__(Agent)
            worker.ws = Workspace(tmp)

            with patch.object(Path, "open", tracking_open):
                result = worker._workspace_repair_context({".py"}, max_chars=120)

        body = result.split("Aktueller Quelltext fuer die direkte Reparatur; nicht erneut lesen:\n", 1)[1]
        self.assertLessEqual(len(body), 120)
        self.assertIn("Inhalt gekuerzt", body)
        self.assertEqual(read_sizes, [120 - len("--- large.py ---\n") + 1])


class TestRepairMutationTests(unittest.TestCase):
    def test_arguments_are_resolved_from_the_assistant_tool_call(self):
        messages = [
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "run-1", "function": {"name": "run_tests", "arguments": {}},
            }]},
            {"role": "tool", "tool_call_id": "run-1", "name": "run_tests",
             "content": "TESTS FEHLGESCHLAGEN: test_winner"},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "fix-1", "function": {"name": "replace_in_file",
                                             "arguments": json.dumps({"path": "game.py"})},
            }]},
            {"role": "tool", "tool_call_id": "fix-1", "name": "replace_in_file",
             "content": "Ersetzt."},
        ]
        self.assertTrue(_has_test_repair_mutation_after_latest_run(
            messages, {"game.py"}
        ))
        self.assertFalse(_has_test_repair_mutation_after_latest_run(
            messages, {"other.py"}
        ))

    def test_a_repair_before_the_latest_run_does_not_count(self):
        messages = [
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "fix-1", "function": {"name": "write_file",
                                             "arguments": {"path": "game.py"}},
            }]},
            {"role": "tool", "tool_call_id": "fix-1", "name": "write_file",
             "content": "Erstellt."},
            {"role": "tool", "name": "run_tests",
             "content": "TESTS FEHLGESCHLAGEN: test_winner"},
        ]
        self.assertFalse(_has_test_repair_mutation_after_latest_run(
            messages, {"game.py"}
        ))

    def test_python_test_recovery_ignores_javascript_test_file_edits(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "run", "function": {"name": "run_tests", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "run", "name": "run_tests",
             "content": "TESTS BESTANDEN"},
            {"role": "assistant", "tool_calls": [{
                "id": "edit", "function": {"name": "write_file",
                "arguments": json.dumps({"path": "tests/app.test.cjs"})},
            }]},
            {"role": "tool", "tool_call_id": "edit", "name": "write_file",
             "content": "Aktualisiert: tests/app.test.cjs"},
        ]

        self.assertFalse(_has_test_repair_mutation_after_latest_run(messages))

    def test_python_test_recovery_still_runs_after_python_source_edit(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "run", "function": {"name": "run_tests", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "run", "name": "run_tests",
             "content": "TESTS FEHLGESCHLAGEN"},
            {"role": "assistant", "tool_calls": [{
                "id": "edit", "function": {"name": "write_file",
                "arguments": json.dumps({"path": "tests/test_site.py"})},
            }]},
            {"role": "tool", "tool_call_id": "edit", "name": "write_file",
             "content": "Aktualisiert: tests/test_site.py"},
        ]

        self.assertTrue(_has_test_repair_mutation_after_latest_run(messages))

    def test_python_test_recovery_ignores_noop_write_to_python_file(self):
        messages = [
            {"role": "assistant", "tool_calls": [{
                "id": "run", "function": {"name": "run_tests", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "run", "name": "run_tests",
             "content": "TESTS FEHLGESCHLAGEN"},
            {"role": "assistant", "tool_calls": [{
                "id": "edit", "function": {"name": "write_file",
                "arguments": json.dumps({"path": "tests/__init__.py"})},
            }]},
            {"role": "tool", "tool_call_id": "edit", "name": "write_file",
             "content": "Keine Aenderung vorgenommen: tests/__init__.py enthaelt bereits exakt diesen Inhalt."},
        ]

        self.assertFalse(_has_test_repair_mutation_after_latest_run(messages))


class ReusedAgentCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_tool_recovery_allows_two_retries_before_stopping(self):
        task = "Lies notes.txt und fasse den Inhalt zusammen."

        class Model:
            def __init__(self):
                self.calls = 0
                self.offered = []

            async def stream_chat(self, **kwargs):
                self.calls += 1
                self.offered.append([
                    item.get("function", {}).get("name")
                    for item in kwargs.get("tools", [])
                ])
                if self.calls <= 2:
                    yield {"kind": "tool", "id": f"bad-{self.calls}",
                           "name": "read_file", "arguments": "{broken"}
                elif self.calls == 3:
                    yield {"kind": "tool", "id": "read-1", "name": "read_file",
                           "arguments": {"path": "notes.txt"}}
                else:
                    yield {"kind": "content", "text": "Die Datei sagt: Nachtschicht."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "notes.txt").write_text("Nachtschicht", encoding="utf-8")
            model = Model()
            agent = Agent(model, Workspace(temp), "test", reflections=False)
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=False,
            )]

        self.assertGreaterEqual(model.calls, 4, repr((events, model.offered)))
        self.assertTrue(all("write_file" not in offered for offered in model.offered),
                        repr(model.offered))
        self.assertTrue(any(
            event.get("type") == "tool_result" and event.get("name") == "read_file"
            and event.get("ok") for event in events
        ), repr(events))
        self.assertTrue(any(
            event.get("type") == "final" and "Nachtschicht" in event.get("text", "")
            for event in events
        ), repr(events))

    async def test_malformed_tool_json_is_rejected_before_tool_execution(self):
        agent = Agent.__new__(Agent)
        agent.current_task = "Read a file"
        agent._successful_rea_tools = set()
        sink = {"parts": [], "calls": [], "thinking_parts": []}
        events = [event async for event in agent._handle_model_event(
            {"kind": "tool", "name": "read_file", "arguments": "{broken"},
            sink, "model", True, allowed_tool_names={"read_file"},
        )]
        self.assertEqual(sink["err"], "malformed_tool_json:read_file")
        self.assertEqual(sink["calls"], [])
        self.assertEqual([event["type"] for event in events], ["note"])

    async def test_native_tool_arguments_are_validated_against_tool_schema(self):
        agent = Agent.__new__(Agent)
        agent.current_task = "Read a JSON file"
        agent._successful_rea_tools = set()
        sink = {"parts": [], "calls": [], "thinking_parts": []}
        events = [event async for event in agent._handle_model_event(
            {"kind": "tool", "name": "read_json", "arguments": {
                "path": "analysis.json", "fields": "name",
            }},
            sink, "model", True, allowed_tool_names={"read_json"},
        )]
        self.assertEqual(sink["err"], "invalid_tool_arguments:read_json")
        self.assertEqual(sink["calls"], [])
        self.assertEqual([event["type"] for event in events], ["note"])

    async def test_native_tool_arguments_accept_valid_schema_types(self):
        agent = Agent.__new__(Agent)
        agent.current_task = "Read a JSON file"
        agent._successful_rea_tools = set()
        sink = {"parts": [], "calls": [], "thinking_parts": []}
        arguments = {"path": "analysis.json", "fields": ["name"]}
        async for _ in agent._handle_model_event(
            {"kind": "tool", "name": "read_json", "arguments": json.dumps(arguments)},
            sink, "model", True, allowed_tool_names={"read_json"},
        ):
            pass
        self.assertEqual(sink.get("err"), None)
        self.assertEqual(sink["calls"][0]["arguments"], arguments)

    async def test_native_tool_arguments_validate_nested_array_items(self):
        agent = Agent.__new__(Agent)
        agent.current_task = "Read a JSON file"
        agent._successful_rea_tools = set()
        sink = {"parts": [], "calls": [], "thinking_parts": []}
        events = [event async for event in agent._handle_model_event(
            {"kind": "tool", "name": "read_json", "arguments": {
                "path": "analysis.json", "fields": ["name", 3],
            }},
            sink, "model", True, allowed_tool_names={"read_json"},
        )]
        self.assertEqual(sink["err"], "invalid_tool_arguments:read_json")
        self.assertEqual(sink["calls"], [])
        self.assertIn("fields[1]", events[0]["text"])

    async def test_native_tool_arguments_reject_non_object_for_optional_schema(self):
        agent = Agent.__new__(Agent)
        agent.current_task = "Check the current plan"
        agent._successful_rea_tools = set()
        sink = {"parts": [], "calls": [], "thinking_parts": []}
        async for _ in agent._handle_model_event(
            {"kind": "tool", "name": "plan_tool", "arguments": []},
            sink, "model", True, allowed_tool_names={"plan_tool"},
        ):
            pass
        self.assertEqual(sink["err"], "invalid_tool_arguments:plan_tool")
        self.assertEqual(sink["calls"], [])

    async def test_dynamic_tool_schema_is_validated_for_current_model_round(self):
        agent = Agent.__new__(Agent)
        agent.current_task = "Inspect a connected source"
        agent._successful_rea_tools = set()
        sink = {"parts": [], "calls": [], "thinking_parts": []}
        schemas = [{"type": "function", "function": {
            "name": "mcp__test__list_procedures",
            "parameters": {"type": "object", "properties": {
                "document": {"type": "string"},
            }, "required": ["document"]},
        }}]
        async for _ in agent._handle_model_event(
            {"kind": "tool", "name": "mcp__test__list_procedures",
             "arguments": {"document": 7}},
            sink, "model", True, allowed_tool_names={"mcp__test__list_procedures"},
            tool_schemas=schemas,
        ):
            pass
        self.assertEqual(sink["err"], "invalid_tool_arguments:mcp__test__list_procedures")
        self.assertEqual(sink["calls"], [])

    async def test_prefetched_sources_are_cleared_at_run_start(self):
        class Answers:
            async def stream_chat(self, **kwargs):
                yield {"kind": "content", "text": "Fertig."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(Answers(), Workspace(tmp), "test", reflections=False)
            agent._prefetched_sources = ["https://git-scm.com/docs/git-rebase SYNOPSIS old"]
            events = [event async for event in agent._run(
                [{"role": "user", "content": "Erklaere den Unterschied."}],
                "Erklaere den Unterschied.", allow_reflect=False,
            )]
        self.assertEqual(agent._prefetched_sources, [])
        final = next(event["text"] for event in events if event["type"] == "final")
        self.assertNotIn("git-scm.com", final)


class AgentStreamTimeoutTests(unittest.IsolatedAsyncioTestCase):
    def test_stream_deadline_state_reports_timeout_for_long_tool_batch(self):
        from agent import _stream_deadline_state

        remaining, effective_stall, idle_remaining = _stream_deadline_state(
            run_started=0.0, now=91.0, run_deadline=60.0,
            last_progress_at=0.0, stall_timeout=30.0, pending_steps=1,
        )

        self.assertLessEqual(remaining, 0)
        self.assertEqual(effective_stall, 90.0)
        self.assertLess(idle_remaining, 0)

    async def test_progress_poll_does_not_cancel_slow_next_event(self):
        async def delayed_run(self, messages, task, allow_reflect):
            await asyncio.sleep(1.2)
            yield {"type": "final", "text": "Antwort nach langsamer erster Generierung.", "gaps": 0}

        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(
                object(), Workspace(tmp), "test", reflections=False,
                run_timeout=60, stall_timeout=60,
            )
            with patch.object(Agent, "_run", delayed_run):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Antworte."}],
                    "Antworte.", persist=False,
                )]

        final = next((event for event in events if event.get("type") == "final"), None)
        self.assertIsNotNone(final, "der Fortschrittspoll hat den langsamen Stream abgebrochen")
        self.assertEqual(final["text"], "Antwort nach langsamer erster Generierung.")


class _AnswersOnce:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    async def stream_chat(self, **kwargs):
        self.calls += 1
        yield {"kind": "content", "text": self.text}
        yield {"kind": "done", "message": {}, "tool_calls": []}


class FinalCorrectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_corrected_final_is_stored_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = _AnswersOnce("Ich habe keinen Zugriff auf den Quellcode.")
            agent = Agent(model, Workspace(tmp), "test", reflections=False)
            events = [event async for event in agent.run(
                [{"role": "user", "content": "Erklaere das Projekt."}],
                "Erklaere das Projekt.", persist=True,
            )]

        final = next(event for event in events if event.get("type") == "final")
        self.assertIn("Korrektur:", final["text"])
        stored = next(event["messages"] for event in events if event.get("type") == "messages")
        corrected = [
            message for message in stored
            if message.get("role") == "assistant"
            and str(message.get("content") or "").startswith("Korrektur:")
        ]
        self.assertEqual(len(corrected), 1)
        self.assertEqual(corrected[0]["content"], final["text"])
        self.assertFalse(any(
            message.get("role") == "assistant"
            and "keinen Zugriff auf den Quellcode" in str(message.get("content") or "")
            and not str(message.get("content") or "").startswith("Korrektur:")
            for message in stored
        ))


class _ReaReader(ProcessReader):
    """Deterministischer, read-only Ersatz fuer echte Prozess-APIs."""

    def __init__(self):
        raw = (
            b"\x90\x90" + b"HELLO_WORLD\x00"
            + struct.pack("<QQ", 0x1000, 0x1008)
        )
        self.regions = [{
            "base": 0x1000, "size": 4096, "state": MEM_COMMIT,
            "protect": 0x04, "type": MEM_PRIVATE,
        }]
        self.memory = {0x1000: raw}
        self.modules = [{"name": "target.dll", "base": 0x400000, "size": 0x1000}]

    def list_processes(self):
        return [{"pid": 4242, "ppid": 1, "name": "target.exe", "threads": 1}]

    def list_modules(self, pid):
        return self.modules if pid == 4242 else []

    def query_regions(self, pid):
        return self.regions if pid == 4242 else []

    def read(self, pid, address, size):
        raw = self.memory[address]
        return raw[:size]


class ReaHypothesisLabelTests(unittest.TestCase):
    def setUp(self):
        self.reader = _ReaReader()

    def assert_labelled(self, text: str) -> None:
        for marker in (
            "Hypothese",
            "Quelle=runtime_analysis.runtime_analyze",
            "Konfidenz=",
            "Alternativen=",
            "verifiziert=false",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

    def test_narrative_candidate_actions_carry_hypothesis_metadata(self):
        outputs = (
            runtime_analyze("read", 4242, address="0x1000", size=8, reader=self.reader),
            runtime_analyze("derive", 4242, address="0x1000", size=32, reader=self.reader),
            runtime_analyze("scan", 4242, pattern="90 90", reader=self.reader),
            runtime_analyze("strings", 4242, reader=self.reader),
            runtime_analyze("scan_values", 4242, value_type="u32", mode="exact",
                            value="0x4f4c4c45", reader=self.reader),
            runtime_analyze("xrefs", 4242, address="0x1000", reader=self.reader),
            runtime_analyze("pointer", 4242, address="0x1000", size=32, reader=self.reader),
        )
        for output in outputs:
            self.assert_labelled(output)

    def test_structured_envelope_adds_metadata_without_breaking_wire_format(self):
        raw = runtime_analyze("structured", 4242, reader=self.reader)
        payload = json.loads(raw)
        for key in ("success", "error_code", "action", "total", "offset",
                    "limit", "returned", "rows"):
            self.assertIn(key, payload)
        self.assertTrue(payload["hypothesis"])
        self.assertEqual(payload["source"], "runtime_analysis.runtime_analyze")
        self.assertIn(payload["confidence"], {"low", "medium", "high"})
        self.assertTrue(payload["alternatives"])
        self.assertFalse(payload["verified"])


class CodeAnalysisReflectionTests(unittest.TestCase):
    def test_informal_action_announcement_is_detected(self):
        self.assertTrue(_has_unfulfilled_action_announcement("Ich mach jetzt die Analyse."))
        self.assertTrue(_has_unfulfilled_action_announcement("Ich mache jetzt weiter und prüfe das."))
        self.assertTrue(_has_unfulfilled_action_announcement("I’ll start the analysis now."))
        self.assertTrue(_has_unfulfilled_action_announcement(
            "Ich rufe jetzt inspect_mcp mit managed_decompile_all auf."
        ))
        self.assertTrue(_has_unfulfilled_action_announcement(
            "Ich rufe das REA-Tool inspect_mcp mit managed_decompile_all auf."
        ))
        self.assertTrue(_has_unfulfilled_action_announcement(
            "I will call inspect_mcp now."
        ))
        self.assertFalse(_has_unfulfilled_action_announcement("Ich kann dir erklären, wie das geht."))

    def test_read_only_analysis_still_requires_agent_tools(self):
        self.assertTrue(_requires_agent_action("Analysiere die Datei nur lesend und liefere den Funktionsauszug."))
        self.assertFalse(_requires_agent_action("Erkläre mir nur, wie Dateisysteme funktionieren."))

    def test_all_function_announcement_resumes_from_existing_decompile_artifact(self):
        from agent import _existing_all_function_decompile_recovery

        target = r"C:\temp\sample.dll"
        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile", "path": target,
                "project_dir": r"C:\temp\ghidra-project", "output_file": output_file,
                "decompile": {
                    "total_functions": 12, "covered_functions": 12,
                    "coverage_complete": True,
                    "functions": [{"name": f"fn_{index}"} for index in range(12)],
                },
            }),
        }]

        guidance = _existing_all_function_decompile_recovery(
            f"Analysiere alle Funktionen in {target} und erkläre sie.", messages,
        )

        self.assertIn("read_json", guidance)
        self.assertIn("ghidra-project", guidance)
        self.assertIn("decompile.json", guidance)
        self.assertIn("offset=0", guidance)
        self.assertNotIn("analyze_binary", guidance)


class ActionAnnouncementRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_informal_announcement_continues_without_user_followup(self):
        class _AnnouncingModel:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"kind": "content", "text": "Ich mach jetzt app.py."}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                    return
                if self.calls == 2:
                    yield {
                        "kind": "tool", "id": "write-app", "name": "write_file",
                        "arguments": {"path": "app.py", "content": "print('ok')\n"},
                    }
                else:
                    yield {"kind": "content", "text": "app.py wurde erstellt."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            model = _AnnouncingModel()
            workspace = Workspace(temp)
            agent = Agent(model, workspace, "test", reflections=False, think=False)
            task = "Erstelle app.py."
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

            self.assertGreaterEqual(model.calls, 2)
            self.assertEqual((Path(temp) / "app.py").read_text(encoding="utf-8"), "print('ok')\n")
            self.assertFalse(any(
                event.get("type") == "gap" and "Arbeitsankündigung" in str(event.get("text"))
                for event in events
            ))

    def test_readonly_code_analysis_is_not_chat_reflection(self):
        task = (
            "Analysiere ausschließlich lesend den Code in diesem Projektordner. "
            "Das ist der eigene Quellcode von Infliction. Prüfe die Wissensbasis "
            "und die Tool-Policy. Schreibe keine Dateien, ändere nichts und starte "
            "keine Werkzeuge, die schreiben oder debuggen."
        )
        self.assertFalse(_is_read_only_reflection(task))
        self.assertTrue(_is_readonly_rea_task(task))
        self.assertFalse(_requires_file_change(task))

    def test_static_binary_report_with_explicit_no_file_changes_stays_read_only(self):
        task = (
            "Untersuche E:\\Jerry\\Wldp.dll statisch und schreibe einen kurzen, "
            "belegten Bericht: Dateiformat, Architektur, Sections und Importbibliotheken. "
            "Führe die Datei nicht aus und ändere keine Datei. Erfinde keine Quellcode-Dateien."
        )

        self.assertFalse(_requires_file_change(task))

    def test_understanding_binary_code_structure_is_not_a_write_request(self):
        task = (
            "Du musst daran arbeiten die wldp.dll 100% zu verstehen. "
            "Jede Funktion, den kompletten Codeaufbau etc."
        )

        self.assertFalse(_requires_file_change(task))

    def test_chat_report_request_does_not_create_a_file_write_expectation(self):
        self.assertFalse(_requires_file_change("Schreibe einen Bericht über das Projekt"))
        self.assertTrue(_requires_file_change(
            "Schreibe einen Bericht über das Projekt in report.md"
        ))

    def test_explicit_no_file_read_explanation_stays_reflection(self):
        task = (
            "Ohne Dateien zu lesen oder zu verändern: Erkläre in drei Stichpunkten, "
            "wie man eine Python-Aufgabe plant."
        )
        self.assertTrue(_is_read_only_reflection(task))


if __name__ == "__main__":
    unittest.main()
