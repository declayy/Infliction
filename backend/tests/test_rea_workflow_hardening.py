"""REA-/Chat-Workflow-Haertung: schlecht formulierte Auftraege, echte Tools.

Die Auftraege hier sind absichtlich ungeschickt, umgangssprachlich und
teilweise widerspruechlich formuliert. Genau so kommen sie im Chat an.
Geprueft wird, ob die Pipeline trotzdem die richtigen, read-only Werkzeuge
auswaehlt und externe Analyseziele sicher behandelt.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent as agent_module
import server
from agent import Agent, REA_STATIC_ANALYSIS_PROMPT, _external_analysis_roots
from analysis_policy import has_rea_intent, is_readonly_rea_task
from runtime_analysis import ProcessReader, list_rea_events, runtime_analyze
from tools import TOOL_SCHEMAS, ToolError, Workspace, run_tool


class _Vault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


# Absichtlich „wie ein Idiot" geschrieben: keine Fachbegriffe in der
# richtigen Reihenfolge, Nummern geraten, Ziele mehrfach benannt.
MESSY_ANALYSIS_TASKS = (
    "joa also ich hab da so'n prozess im kopf, glaub die nummer war 8948 "
    "oder so, check mal kurz was da fuer dlls drin haengen, kein plan wie "
    "das genau heisst",
    "mach mal eben was zu F:/RobRun/core/aimbot.py, ich will wissen was da "
    "drin steht aber veraender bloss nichts und schreib keine dateien",
    "irgendwas mit modulen, die von dem explorer ding, mir reicht wenn du "
    "mir sagst was geladen is",
    "guck dir F:/RobRun mal an und sag mir was das fuer kram is, aber "
    "schreib nichts, wirklich nicht",
    "die kiste mit dem prozess 9856, ich brauch so ne art schnelle "
    "bestandsaufnahme von speicher und so, keine aenderungen bitte",
    "ich weiss nicht wie das heisst aber die nummer 1234, einfach mal "
    "lesend angucken",
)


class MessyIntentTests(unittest.TestCase):
    def test_rea_relative_local_file_path_is_resolved_for_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "bin" / "sample.dll"
            target.parent.mkdir()
            target.write_bytes(b"MZ")

            normalized, note = agent_module._rea_normalize_local_path_arguments(
                "mcp__rea__inspect_pe_imports", {"path": "bin/sample.dll"}, root,
            )

        self.assertEqual(normalized["path"], str(target.resolve()))
        self.assertIn("absolut", note.casefold())

    def test_rea_output_directory_is_resolved_without_changing_workspace_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "analysis").mkdir()

            normalized, note = agent_module._rea_normalize_local_path_arguments(
                "mcp__rea__decompile_all",
                {"output_directory": "analysis/run-01"}, root,
            )

        self.assertEqual(normalized["output_directory"], str((root / "analysis/run-01").resolve()))
        self.assertIn("output_directory", note)

    def test_rea_path_normalizer_does_not_guess_missing_or_non_rea_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "workspace"
            root.mkdir()
            arguments = {"path": "missing.dll"}
            unchanged, note = agent_module._rea_normalize_local_path_arguments(
                "mcp__rea__inspect_pe_imports", arguments, root,
            )
            other, other_note = agent_module._rea_normalize_local_path_arguments(
                "mcp__other__inspect_pe_imports", arguments, root,
            )
            absolute = root.parent / "outside.dll"
            absolute.write_bytes(b"MZ")
            preserved, preserved_note = agent_module._rea_normalize_local_path_arguments(
                "mcp__rea__inspect_pe_imports", {"path": str(absolute)}, root,
            )

        self.assertEqual(unchanged, arguments)
        self.assertEqual(note, "")
        self.assertEqual(other, arguments)
        self.assertEqual(other_note, "")
        self.assertEqual(preserved["path"], str(absolute))
        self.assertEqual(preserved_note, "")

    def test_rea_session_recovery_requires_one_explicit_target(self):
        self.assertEqual(
            agent_module._rea_recovery_target_path("Analysiere E:/sample.dll."),
            "E:/sample.dll",
        )
        self.assertIsNone(agent_module._rea_recovery_target_path("Analysiere die DLL."))
        self.assertIsNone(agent_module._rea_recovery_target_path(
            "Analysiere E:/one.dll und E:/two.dll.",
        ))

    def test_rea_prompt_keeps_provider_document_ids_and_target_paths_distinct(self):
        self.assertIn("eine Evidence-ID (`ev_...`) ist kein Provider-Dokument", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("vom Nutzer genannten Zielpfad", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("PE-Import- und Zertifikatsparser liefern vollstaendige Evidence inline", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("traversal` und `link_status` sind ausschliesslich fuer `detail=\"links\"`", REA_STATIC_ANALYSIS_PROMPT)

    def test_rea_reports_require_target_bound_evidence_and_conflict_resolution(self):
        self.assertIn("SHA-256", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("erfolgreichen Toolergebnissen", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("frueheren Analysen anderer Dateien", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("widerspruechlichen Werkzeugausgaben", REA_STATIC_ANALYSIS_PROMPT)

    def test_rea_decompile_all_outputs_are_followed_from_workspace_manifest(self):
        self.assertIn("absolut und innerhalb des aktiven Workspace", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("decompile-index.json", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("functions/*.c", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("latest_run", REA_STATIC_ANALYSIS_PROMPT)
        self.assertIn("Statusfelder", REA_STATIC_ANALYSIS_PROMPT)

    def test_rea_open_binary_cannot_switch_away_from_explicit_user_target(self):
        task = "Analysiere E:\\test4\\wldp.dll vollständig."
        guard = getattr(agent_module, "_rea_open_binary_target_error", None)

        self.assertTrue(callable(guard), "REA target guard is not implemented")
        error = guard(
            task, {"path": "C:\\Windows\\System32\\svchost.exe"}, None,
        )

        self.assertIn("E:\\test4\\wldp.dll", error)
        self.assertIn("svchost.exe", error)

    def test_rea_open_binary_allows_the_requested_target(self):
        task = "Analysiere E:\\test4\\wldp.dll vollständig."
        guard = getattr(agent_module, "_rea_open_binary_target_error", None)

        self.assertTrue(callable(guard), "REA target guard is not implemented")
        error = guard(
            task, {"path": "e:/TEST4/WLDP.DLL"}, None,
        )

        self.assertEqual(error, "")

    def test_rea_open_binary_drops_raw_mode_when_matching_pe_evidence_exists(self):
        task = "Analysiere E:\\test4\\wldp.dll vollständig."
        messages = [{
            "role": "tool",
            "name": "mcp__rea__inspect_pe_certificates",
            "content": '[MCP:rea:inspect_pe_certificates]\n'
                '{"evidence_id":"ev_' + "a" * 64 + '","normalized_result":'
                '{"subject":{"local_path":"E:\\\\test4\\\\wldp.dll"},'
                '"format":"PE"}}',
        }]

        corrected, note = agent_module._rea_open_binary_autodetect_correction(
            task,
            {"path": "E:\\test4\\wldp.dll", "format": "raw-binary",
             "architecture": "x86_64", "entry_point": "0x1000"},
            messages, None,
        )

        self.assertEqual(corrected, {"path": "E:\\test4\\wldp.dll"})
        self.assertIn("PE", note)

    def test_rea_open_binary_detects_pe_header_before_any_parser_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "sample.dll"
            image = bytearray(0x90)
            image[:2] = b"MZ"
            image[0x3C:0x40] = (0x80).to_bytes(4, "little")
            image[0x80:0x84] = b"PE\0\0"
            target.write_bytes(image)

            corrected, note = agent_module._rea_open_binary_autodetect_correction(
                f"Analysiere {target}",
                {"path": str(target), "format": "raw-binary",
                 "architecture": "x86_64"},
                [], None,
            )

        self.assertEqual(corrected, {"path": str(target)})
        self.assertIn("PE-Header", note)

    def test_rea_open_binary_keeps_raw_mode_without_matching_pe_evidence(self):
        arguments = {"path": "Z:\\missing\\sample.dll", "format": "raw-binary",
                     "architecture": "x86_64", "entry_point": "0x1000"}
        messages = [{
            "role": "tool", "name": "mcp__rea__inspect_pe_certificates",
            "content": '[MCP:rea:inspect_pe_certificates]\n'
                '{"evidence_id":"ev_' + "a" * 64 + '","normalized_result":'
                '{"path":"C:\\\\other\\\\different.dll","format":"PE"}}',
        }]

        corrected, note = agent_module._rea_open_binary_autodetect_correction(
            "Analysiere Z:\\missing\\sample.dll", arguments, messages, None,
        )

        self.assertEqual(corrected, arguments)
        self.assertEqual(note, "")

    def test_rea_unsupported_provider_error_emits_actionable_recovery(self):
        recovery = getattr(agent_module, "_rea_provider_recovery_guidance", None)

        self.assertTrue(callable(recovery), "REA provider recovery is not implemented")
        guidance = recovery(
            "mcp__rea__search_strings",
            '{"error":{"code":"capability_unavailable",'
            '"category":"unsupported_provider",'
            '"details":{"rejections":[{"code":"target_format_unsupported",'
            '"diagnostics":{"target_format":"raw-binary"}}]}}}',
        )

        self.assertIn("wiederhole den fehlgeschlagenen aufruf nicht", guidance.casefold())
        self.assertIn("raw-binary", guidance)
        self.assertIn("open_binary", guidance)
        self.assertIn("analyze_binary", guidance)

    def test_rea_unsupported_evidence_view_emits_compatible_recovery(self):
        guidance = agent_module._rea_provider_recovery_guidance(
            "mcp__rea__inspect_analysis_view",
            '{"error":{"code":"unsupported_target","message":"Parent Evidence operation '
            '\"list_procedures\" does not support analysis views."}}',
        )

        self.assertIn("REA-EVIDENCE-VIEW-RECOVERY", guidance)
        self.assertIn("wiederhole", guidance.casefold())
        self.assertIn("parent_evidence_id", guidance)
        self.assertIn("inline", guidance.casefold())

    def test_rea_missing_open_session_requires_open_binary_recovery(self):
        recovery = getattr(agent_module, "_rea_provider_recovery_guidance", None)
        guidance = recovery(
            "mcp__rea__list_procedures",
            '{"error":{"code":"target_unavailable","message":"No app is open. '
            'Ask the user which app to investigate, then call open_binary with its local path."}}',
        )
        self.assertIn("REA-SESSION-RECOVERY", guidance)
        self.assertIn("open_binary", guidance)
        self.assertIn("exakten absoluten Pfad", guidance)

    def test_stale_rea_evidence_requires_rerunning_producer(self):
        guidance = agent_module._rea_provider_recovery_guidance(
            "mcp__rea__inspect_analysis_view",
            '{"error":{"code":"evidence_integrity_mismatch",'
            '"message":"Evidence is not available from the selected source"}}',
        )
        self.assertIn("REA-EVIDENCE-RECOVERY", guidance)
        self.assertIn("Erzeuger", guidance)

    def test_empty_evidence_bundle_filter_does_not_make_stale_id_referencable(self):
        stale = "ev_" + "a" * 64
        messages = [{
            "role": "tool",
            "name": "mcp__rea__get_evidence_bundle",
            "content": "[MCP:rea:get_evidence_bundle]\n" + json.dumps({
                "result": {"kind": "evidence-record-selection",
                           "filters": {"evidence_id": stale}, "records": []},
            }),
        }]

        ids = agent_module._rea_referenceable_evidence_ids(messages)
        error = agent_module._rea_evidence_reference_error(
            "mcp__rea__inspect_analysis_view",
            {"source": {"kind": "retained-evidence", "evidence_id": stale}},
            messages, "Analysiere E:/sample.dll",
        )

        self.assertNotIn(stale, ids)
        self.assertIn("REA-EVIDENCE-ORDER", error)

    def test_current_producer_parent_evidence_is_referencable(self):
        parent = "ev_" + "b" * 64
        messages = [{
            "role": "tool",
            "name": "mcp__rea__analyze_binary",
            "content": "[MCP:rea:analyze_binary]\n" + json.dumps({
                "evidence_id": "ev_" + "c" * 64,
                "normalized_result": {"parent_evidence_id": parent},
            }),
        }]

        self.assertIn(parent, agent_module._rea_referenceable_evidence_ids(messages))
        self.assertEqual(agent_module._rea_evidence_reference_error(
            "mcp__rea__inspect_analysis_view",
            {"source": {"kind": "retained-evidence", "evidence_id": parent}},
            messages, "Analysiere E:/sample.dll",
        ), "")

    def test_rea_evidence_parser_skips_mcp_recovery_note_before_json(self):
        evidence_id = "ev_" + "f" * 64
        payload = agent_module._rea_tool_evidence({
            "role": "tool",
            "name": "mcp__rea__analyze_binary",
            "content": (
                "[MCP:rea:analyze_binary]\n"
                "[REA-Aufruf korrigiert: Format automatisch erkannt.]\n"
                + json.dumps({"evidence_id": evidence_id, "normalized_result": {}})
            ),
        })
        self.assertIsNotNone(payload)
        self.assertEqual(payload["evidence_id"], evidence_id)

    def test_full_evidence_records_are_not_confused_with_their_filter(self):
        requested = "ev_" + "1" * 64
        returned = "ev_" + "2" * 64
        messages = [{
            "role": "tool",
            "name": "mcp__rea__get_evidence_bundle",
            "content": "[MCP:rea:get_evidence_bundle]\n" + json.dumps({
                "result": {"kind": "evidence-record-selection",
                           "filters": {"evidence_id": requested},
                           "records": [{"evidence_id": returned,
                                        "evidence_format": 2,
                                        "subject": {"name": "sample.dll"}}]},
            }),
        }]

        ids = agent_module._rea_referenceable_evidence_ids(messages)
        self.assertIn(returned, ids)
        self.assertNotIn(requested, ids)

    def test_single_active_rea_target_drops_redundant_document_selector(self):
        result = agent_module._rea_active_document_args(
            "mcp__rea__list_procedures",
            {"document": "wldp.dll", "detail": "summary"},
            {"e:/test4/wldp.dll"},
        )
        self.assertEqual(result, {"detail": "summary"})

    def test_multiple_active_rea_targets_keep_document_selector(self):
        arguments = {"document": "wldp.dll", "detail": "summary"}
        result = agent_module._rea_active_document_args(
            "mcp__rea__list_procedures", arguments,
            {"e:/test4/wldp.dll", "e:/test4/other.dll"},
        )
        self.assertEqual(result, arguments)

    def test_unknown_command_skill_names_recover_through_exact_list(self):
        guidance = agent_module._command_tool_recovery_guidance(
            "command_tool", "Unbekannter Skill: analysis-settings",
        )
        self.assertIn("Rufe direkt", guidance)
        self.assertIn("inspect_analysis_settings", guidance)
        self.assertIn("wiederhole `command_tool` nicht", guidance)

    def test_checkpoint_name_is_routed_to_checkpoint_tool(self):
        guidance = agent_module._command_tool_recovery_guidance(
            "command_tool", "Unbekannter Skill: checkpoints",
        )
        self.assertIn('checkpoint_tool(action="list")', guidance)
        self.assertIn('checkpoint_tool(action="get"', guidance)

    def test_rea_unknown_function_name_recovers_from_observed_inventory(self):
        recovery = getattr(agent_module, "_rea_provider_recovery_guidance", None)

        guidance = recovery(
            "mcp__rea__analyze_function",
            '{"error":{"code":"invalid_request","message":'
            '"Unknown Ghidra procedure name or address: CreateDirectory",'
            '"remediation":{"action":"Use list_procedures or search_procedures"}}}',
        )

        self.assertIn("list_procedures", guidance)
        self.assertIn("search_procedures", guidance)
        self.assertIn("beobachteten", guidance.casefold())
        self.assertIn("dasselbe aktive ziel", guidance.casefold())
        self.assertIn("CreateDirectory", guidance)

    def test_rea_invalid_tool_schema_emits_single_corrective_retry(self):
        recovery = getattr(agent_module, "_rea_schema_recovery_guidance", None)

        self.assertTrue(callable(recovery), "REA schema recovery is not implemented")
        guidance = recovery(
            "mcp__rea__list_procedures",
            '{"error":{"code":"invalid_request","category":"invalid_input",'
            '"message":"The arguments for MCP tool list_procedures do not match its advertised input schema.",'
            '"remediation":{"action":"Read the declared input schema or CLI usage; call tools/list."}}}',
        )

        self.assertIn("list_documents", guidance)
        self.assertIn("document", guidance)
        self.assertIn("genau einen korrigierten versuch", guidance.casefold())
        self.assertIn("wiederhole nicht dieselben argumente", guidance.casefold())

    def test_rea_recovery_ignores_non_provider_errors(self):
        recovery = getattr(agent_module, "_rea_provider_recovery_guidance", None)

        self.assertTrue(callable(recovery), "REA provider recovery is not implemented")
        self.assertEqual(recovery("mcp__rea__search_strings", "Datei fehlt"), "")
        self.assertEqual(recovery("read_file", "capability_unavailable"), "")

    def test_oversized_append_error_gets_write_file_recovery(self):
        recovery = getattr(agent_module, "_file_tool_recovery_guidance", None)

        self.assertTrue(callable(recovery), "File-tool recovery is not implemented")
        guidance = recovery(
            "append_file", "Anhaengeblock zu gross (5134 Zeichen); Maximum 4000."
        )

        self.assertIn("write_file", guidance)
        self.assertIn("12000", guidance)
        self.assertIn("4000", guidance)
        self.assertIn("wiederhole", guidance.casefold())

    def test_read_json_object_root_gets_shape_aware_recovery(self):
        recovery = getattr(agent_module, "_file_tool_recovery_guidance", None)

        guidance = recovery(
            "read_json", "JSON-Pfad '$' ist kein Array (dict).",
        )

        self.assertIn("nicht denselben read_json-Aufruf", guidance)
        self.assertIn("read_json", guidance)
        self.assertIn("ohne array_path", guidance)
        self.assertIn("value_type", guidance)
        self.assertIn("array_path", guidance)
        self.assertIn("array_path", guidance)
        self.assertIn("bestaetigt ist", guidance)
        self.assertNotIn("read_file", guidance)

    def test_read_json_ambiguous_root_gets_candidate_path_recovery(self):
        recovery = getattr(agent_module, "_file_tool_recovery_guidance", None)

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "decompile.json")
            path.write_text(json.dumps({
                "functions": [{"name": "FUN_1"}],
                "strings": ["entry"],
                "imports": ["kernel32.dll"],
            }), encoding="utf-8")
            ok, error = run_tool(Workspace(temp), "read_json", {
                "path": "decompile.json", "array_path": "$",
            })

        self.assertFalse(ok)
        guidance = recovery("read_json", error)

        self.assertIn("functions", guidance)
        self.assertIn("strings", guidance)
        self.assertIn("array_path", guidance)
        self.assertIn("nicht denselben", guidance)
        self.assertIn("aktuellen Auftrag", guidance)

    def test_recovery_deduplication_keeps_distinct_repairs_for_same_tool(self):
        marker = getattr(agent_module, "_tool_recovery_marker", None)

        self.assertTrue(callable(marker), "Tool recovery markers are not implemented")
        first = marker("read_json", "Use array_path='functions'.")
        second = marker("read_json", "Use array_path='strings'.")

        self.assertNotEqual(first, second)
        self.assertEqual(first, marker("read_json", "Use array_path='functions'."))

    def test_denied_file_write_does_not_get_retry_guidance(self):
        recovery = getattr(agent_module, "_file_tool_recovery_guidance", None)
        denied = getattr(agent_module, "_file_write_approval_denied", None)

        self.assertTrue(callable(recovery), "File-tool recovery is not implemented")
        self.assertTrue(callable(denied), "Write denial detection is not implemented")
        guidance = recovery(
            "write_file", "Dateiaenderung nicht ausgefuehrt: Freigabe abgelehnt."
        )

        self.assertIn("Freigabe", guidance)
        self.assertIn("wiederhole", guidance.casefold())
        self.assertIn("Auftrag", guidance)
        self.assertTrue(denied(
            "write_file", "Dateiaenderung nicht ausgefuehrt: Freigabe abgelehnt."
        ))
        self.assertFalse(denied("read_file", guidance))

    def test_duplicate_tool_recovery_keeps_specific_json_shape_correction(self):
        build_prompt = getattr(agent_module, "_duplicate_action_recovery_prompt", None)

        self.assertTrue(callable(build_prompt))
        guidance = (
            "Rufe read_json fuer dieselbe Datei ohne array_path auf; waehle danach "
            "einen tatsaechlich ausgegebenen Array-Schluessel."
        )
        prompt = build_prompt(
            ["read_json: JSON-Pfad '$' ist kein Array (dict)."],
            {"read_json": guidance},
        )

        self.assertIn(guidance, prompt)
        self.assertIn("Wiederhole nicht", prompt)
        self.assertNotIn("capability_unavailable", prompt)

    def test_rea_tasks_expose_file_writes_unless_explicitly_readonly(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            writable = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(
                    "Analysiere version.dll mit Ghidra und erstelle einen Bericht."
                )
            }
            readonly = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(
                    "Analysiere version.dll nur lesend und ändere keine Dateien."
                )
            }

        for name in ("write_file", "append_file", "replace_in_file"):
            self.assertIn(name, writable)
            self.assertNotIn(name, readonly)

    def test_rea_file_write_waits_for_popup_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Analysiere version.dll mit Ghidra und speichere einen Bericht."
            with patch("lab_approval.APPROVALS.request", return_value=False) as request:
                approved = agent._request_file_write_approval(
                    "write_file", {"path": "analysis.md"},
                )

        self.assertFalse(approved)
        request.assert_called_once_with(
            pid=0, process_name="Projektdatei (nur dieser Lauf)",
            capabilities=["project_file_write"], resource="analysis.md",
        )

    def test_rea_file_write_approval_covers_only_same_path_for_current_run(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Analysiere version.dll mit Ghidra und speichere einen Bericht."
            agent._active_run_id = "run-one"
            with patch("lab_approval.APPROVALS.request", return_value=True) as request:
                self.assertTrue(agent._request_file_write_approval(
                    "write_file", {"path": ".infliction/analysis/a/report.md"},
                ))
                self.assertTrue(agent._request_file_write_approval(
                    "append_file", {"path": ".infliction/analysis/a/report.md"},
                ))
                self.assertTrue(agent._request_file_write_approval(
                    "append_file", {"path": ".infliction/analysis/b/report.md"},
                ))
                agent._active_run_id = "run-two"
                self.assertTrue(agent._request_file_write_approval(
                    "append_file", {"path": ".infliction/analysis/a/report.md"},
                ))

        self.assertEqual(request.call_count, 3)
        self.assertEqual(
            [call.kwargs["resource"] for call in request.call_args_list],
            [".infliction/analysis/a/report.md",
             ".infliction/analysis/b/report.md",
             ".infliction/analysis/a/report.md"],
        )
        self.assertTrue(all(
            call.kwargs["process_name"] == "Projektdatei (nur dieser Lauf)"
            for call in request.call_args_list
        ))

    def test_messy_analysis_requests_reach_the_rea_gate(self):
        for task in MESSY_ANALYSIS_TASKS:
            with self.subTest(task=task[:70]):
                self.assertTrue(has_rea_intent(task), task)
                explicitly_readonly = any(marker in task.casefold() for marker in (
                    "verändere bloß nichts", "schreib nichts", "keine aenderungen",
                    "lesend angucken", "schreib keine dateien",
                ))
                self.assertEqual(is_readonly_rea_task(task), explicitly_readonly, task)

    def test_ordinary_write_tasks_stay_writeable(self):
        task = "bau mir bitte app.py und tests/test_app.py und fuehr die tests aus"
        self.assertFalse(has_rea_intent(task))
        self.assertFalse(is_readonly_rea_task(task))

    def test_messy_tasks_select_rea_tools_and_only_explicitly_block_mutations(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            for task in MESSY_ANALYSIS_TASKS:
                with self.subTest(task=task[:70]):
                    names = {
                        schema["function"]["name"]
                        for schema in agent._tools_for_task(task)
                    }
                    self.assertIn("runtime_analyze", names)
                    if is_readonly_rea_task(task):
                        self.assertNotIn("write_file", names)
                    self.assertNotIn("delete_path", names)

    def test_messy_function_check_tasks_select_the_checked_tools(self):
        # Aufgaben, die *unsere Funktionen* testen, aber so klingen wie ein
        # genervter Nutzer. Die Werkzeugwahl muss trotzdem zur Funktion passen.
        with tempfile.TemporaryDirectory() as temp:
            sample = Path(temp) / "inhalt.txt"
            sample.write_text("TESTINHALT\n", encoding="utf-8")
            prompts = (
                f"mach mal den check bei runtime_Analyze mit PID {os.getpid()} "
                "und guck ob module kommen",
                f"probier mal read_file auf {sample}, rein lesend",
                f"check mal ob unsere policy bei {sample} read-only gilt",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            for prompt in prompts:
                with self.subTest(prompt=prompt[:70]):
                    names = {
                        schema["function"]["name"]
                        for schema in agent._tools_for_task(prompt)
                    }
                    self.assertTrue(
                        {"runtime_analyze", "read_file"} & names,
                        f"kein Analysewerkzeug fuer: {prompt}",
                    )
                    if is_readonly_rea_task(prompt):
                        self.assertNotIn("write_file", names)


class ExternalAnalysisScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = self.root / "projekt"
        self.project.mkdir()
        self.external = self.root / "aussen"
        self.external.mkdir()
        self.sample = self.external / "datei.txt"
        self.sample.write_text("HALLO WELT\n", encoding="utf-8")
        self.ws = Workspace(str(self.project))
        self.addCleanup(self.temp.cleanup)

    def test_external_root_is_read_only(self):
        extended = self.ws.with_external_roots([str(self.external)])
        self.assertEqual(extended.external_roots(), [str(self.external)])

        ok, text = run_tool(extended, "read_file", {"path": str(self.sample)})
        self.assertTrue(ok)
        self.assertIn("HALLO WELT", text)

        ok, text = run_tool(extended, "analyze_binary", {"path": str(self.sample)})
        self.assertTrue(ok)
        self.assertIn("datei.txt", text)

        with self.assertRaises(ToolError):
            extended.write_file(str(self.external / "nie.txt"), "x")
        self.assertFalse((self.external / "nie.txt").exists())

    def test_explicit_task_path_becomes_a_run_scoped_root(self):
        task = "schau dir mal " + str(self.sample) + " an, aber nichts schreiben"
        roots = _external_analysis_roots(task, self.ws)
        self.assertIn(str(self.external), roots)
        self.assertNotIn(str(self.project), roots)

    def test_without_explicit_path_nothing_is_granted(self):
        task = "guck dir einfach die datei datei.txt an"
        self.assertEqual(_external_analysis_roots(task, self.ws), [])

    def test_write_outside_never_works_even_with_external_scope(self):
        extended = self.ws.with_external_roots([str(self.external)])
        ok, text = run_tool(
            extended, "write_file",
            {"path": str(self.external / "nie.txt"), "content": "x"},
        )
        self.assertFalse(ok)
        self.assertFalse((self.external / "nie.txt").exists())


class ReaToolAliasTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_pid_and_module_snapshot_aliases_work(self):
        current_pid = os.getpid()

        class Reader(ProcessReader):
            def list_processes(self):
                return [
                    {"pid": 900001, "name": "explorer.exe"},
                    {"pid": current_pid, "name": "pytest.exe"},
                ]

            def process_path(self, pid):
                return r"C:\\Windows\\explorer.exe" if pid == 900001 else sys.executable

            def process_start_time(self, pid):
                return f"start-{pid}"

            def list_modules(self, pid):
                return [{"name": "kernel32.dll", "base": 0x1000, "size": 0x1000}]

        variants = (
            {"action": "modules", "target": "explorer"},
            {"action": "modules", "pid": current_pid},
            {"action": "module snapshot", "process_name": "explorer.exe"},
            {"action": "module_snapshot", "target": "explorer"},
        )
        for args in variants:
            with self.subTest(args=args):
                with patch("runtime_analysis.get_reader", return_value=Reader()):
                    with patch("lab_approval.APPROVALS.request", return_value=True):
                        ok, text = run_tool(self.ws, "runtime_analyze", args)
                self.assertTrue(ok)
                self.assertIn("Module in PID", text)

    def test_unknown_argument_is_reported_instead_of_silently_dropped(self):
        ok, text = run_tool(
            self.ws, "runtime_analyze",
            {"action": "modules", "target": "explorer", "bogus": 1},
        )
        self.assertFalse(ok)
        self.assertIn("bogus", text)

    def test_workflow_emits_step_events(self):
        before = max((row["seq"] for row in list_rea_events(0)), default=0)
        runtime_analyze(action="workflow", target=os.getpid(), limit=1)
        events = {
            row["event"] for row in list_rea_events(0) if row["seq"] > before
        }
        self.assertIn("workflow_start", events)
        self.assertIn("workflow_scope", events)
        self.assertIn("workflow_boundary", events)
        self.assertIn("workflow_done", events)


class ReaApiWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        override = patch.object(server, "ws", Workspace(str(self.root)))
        override.start()
        self.addCleanup(override.stop)
        self.addCleanup(self.client.aclose)
        self.addCleanup(self.temp.cleanup)

    async def test_module_snapshot_endpoint_uses_the_user_consent_tool_path(self):
        with patch("tools.runtime_analyze_tool", return_value="Module in PID 42") as rea:
            response = await self.client.post(
                "/api/rea/run", json={"action": "modules", "target": "explorer"}
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertIn("Module in PID", body["result"])
        rea.assert_called_once()

    async def test_write_action_is_rejected(self):
        response = await self.client.post(
            "/api/rea/run", json={"action": "write", "target": "explorer"}
        )
        self.assertEqual(response.status_code, 400)

    async def test_target_is_required_for_module_snapshot(self):
        response = await self.client.post(
            "/api/rea/run", json={"action": "modules"}
        )
        self.assertEqual(response.status_code, 400)

    async def test_tool_catalog_exposes_all_tools_with_safety_flags(self):
        response = await self.client.get("/api/tools")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        names = {item["name"] for item in body["tools"]}
        self.assertIn("runtime_analyze", names)
        self.assertIn("write_file", names)
        self.assertIn("browser_control", names)
        by_name = {item["name"]: item for item in body["tools"]}
        self.assertTrue(by_name["runtime_analyze"]["read_only"])
        self.assertFalse(by_name["runtime_analyze"]["mutating"])
        self.assertTrue(by_name["write_file"]["mutating"])
        self.assertFalse(by_name["write_file"]["read_only"])
        self.assertEqual(by_name["write_file"]["contract_version"], 1)
        self.assertIn("mutating", by_name["write_file"]["capabilities"])
        self.assertIn("parallel_read", by_name["read_file"]["capabilities"])
        self.assertEqual(body["count"], len(body["tools"]))

    async def test_environment_api_lists_manages_and_inspects_workspace_venvs(self):
        response = await self.client.get("/api/environments")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("environments", response.json())

        response = await self.client.post(
            "/api/environments", json={"action": "venv_create", "path": ".venv"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["created"], ".venv")
        self.assertTrue((self.root / ".venv" / "pyvenv.cfg").is_file())

        response = await self.client.post(
            "/api/environments", json={"action": "venv_activate", "path": ".venv"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        listed = await self.client.get("/api/environments")
        self.assertEqual(listed.json()["active"], ".venv")
        self.assertTrue(listed.json()["environments"][0]["active"])

        response = await self.client.post(
            "/api/environments", json={"action": "venv_inspect", "path": ".venv"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("home =", response.json()["config"])

        response = await self.client.post(
            "/api/environments", json={"action": "venv_remove", "path": ".venv"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse((self.root / ".venv").exists())
        listed = await self.client.get("/api/environments")
        self.assertEqual(listed.json()["active"], "")

    async def test_environment_api_rejects_workspace_escape(self):
        response = await self.client.post(
            "/api/environments", json={"action": "venv_remove", "path": "../outside"},
        )
        self.assertEqual(response.status_code, 400)

    async def test_tool_catalog_includes_dynamic_workspace_mcp_registry(self):
        from tools import TOOL_REGISTRY
        from tool_registry import ToolRegistration, ToolRegistry

        schema = {
            "type": "function",
            "function": {
                "name": "mcp__docs__search",
                "description": "Search connected documentation",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        external = ToolRegistration(
            name="mcp__docs__search",
            schema=schema,
            handler=lambda _ws, **_args: (True, "ok"),
            contract_version=1,
            capabilities=frozenset({"external_mcp", "approval_required"}),
            source="mcp",
            provider_version="2.1",
            provider_name="docs-server",
            tool_manifest_sha256="a" * 64,
            trust_state="pin_match",
        )
        workspace_registry = ToolRegistry.from_registrations(
            (*TOOL_REGISTRY.all(), external),
        )
        with patch("mcp_client.MCP_MANAGER.workspace_registry",
                   return_value=workspace_registry, create=True):
            response = await self.client.get("/api/tools")

        self.assertEqual(response.status_code, 200)
        rows = {row["name"]: row for row in response.json()["tools"]}
        self.assertIn("mcp__docs__search", rows)
        self.assertEqual(rows["mcp__docs__search"]["source"], "mcp")
        self.assertEqual(rows["mcp__docs__search"]["provider_name"], "docs-server")
        self.assertEqual(rows["mcp__docs__search"]["provider_version"], "2.1")
        self.assertEqual(rows["mcp__docs__search"]["tool_manifest_sha256"], "a" * 64)
        self.assertEqual(rows["mcp__docs__search"]["trust_state"], "pin_match")
        self.assertIn("approval_required", rows["mcp__docs__search"]["capabilities"])

    async def test_chat_steering_and_cancel_endpoints(self):
        steer = await self.client.post(
            "/api/chat/steer",
            json={"project_id": "steer-test", "message": "Mach es kurz."},
        )
        self.assertEqual(steer.status_code, 200)
        self.assertEqual(steer.json()["queued"], 1)
        self.assertEqual(server._CHAT_STEER["steer-test"][0], "Mach es kurz.")
        server._CHAT_STEER.pop("steer-test", None)

        started = asyncio.Event()

        async def long_run():
            started.set()
            await asyncio.sleep(30)

        task = asyncio.create_task(long_run())
        await started.wait()
        server._CHAT_TASKS["cancel-test"] = task
        try:
            response = await self.client.post(
                "/api/chat/cancel", json={"project_id": "cancel-test"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["cancelled"])
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            server._CHAT_TASKS.pop("cancel-test", None)

    async def test_scan_values_endpoint_forwards_scan_parameters(self):
        with patch("tools.runtime_analyze_tool", return_value="scan-ok") as mocked:
            response = await self.client.post(
                "/api/rea/run",
                json={
                    "action": "scan_values", "target": 4242,
                    "value_type": "u32", "mode": "exact", "value": "6971",
                    "stride": 8, "size": 128,
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["result"], "scan-ok")
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs["value_type"], "u32")
        self.assertEqual(kwargs["value"], "6971")
        self.assertEqual(kwargs["mode"], "exact")
        self.assertEqual(kwargs["stride"], 8)
        self.assertEqual(kwargs["size"], 128)

    async def test_scan_values_rejects_unknown_value_type(self):
        response = await self.client.post(
            "/api/rea/run",
            json={"action": "scan_values", "target": 4242, "value_type": "bogus"},
        )
        self.assertEqual(response.status_code, 422)

    async def test_processes_workflow_and_capabilities_chain(self):
        for action in ("processes", "capabilities", "workflow"):
            with self.subTest(action=action):
                payload = {"action": action}
                if action == "workflow":
                    payload["target"] = os.getpid()
                with patch("tools.runtime_analyze_tool", return_value=f"{action}-ok"):
                    response = await self.client.post("/api/rea/run", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["ok"])


class ToolCatalogTests(unittest.TestCase):
    def test_tool_catalog_tool_emits_ui_action(self):
        with tempfile.TemporaryDirectory() as temp:
            ok, text = run_tool(Workspace(temp), "tool_catalog", {})
        self.assertTrue(ok)
        self.assertIn("__infliction_ui__", text)
        self.assertIn('"action": "show_tools"', text)
        self.assertIn("runtime_analyze", text)
        self.assertIn("write_file", text)

    def test_agent_offers_catalog_for_tool_questions(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task("Welche Tools hast du eigentlich alle?")
            }
        self.assertIn("tool_catalog", names)


class ToolRoundParallelismTests(unittest.IsolatedAsyncioTestCase):
    async def test_rea_dispatch_receives_resolved_absolute_workspace_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "bin" / "sample.dll"
            target.parent.mkdir()
            target.write_bytes(b"MZ")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Analysiere bin/sample.dll statisch."
            dispatched = []

            def fake_call(workspace, name, arguments, **kwargs):
                dispatched.append((name, arguments))
                return True, "Parsergebnis"

            with patch("mcp_client.MCP_MANAGER.call_registered", side_effect=fake_call):
                events = [event async for event in agent._exec_tools([], [{
                    "id": "rea-relative-path",
                    "name": "mcp__rea__inspect_pe_imports",
                    "arguments": {"path": "bin/sample.dll"},
                }])]

        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"], result)
        self.assertEqual(dispatched[0][0], "mcp__rea__inspect_pe_imports")
        self.assertEqual(dispatched[0][1]["path"], str(target.resolve()))
        self.assertIn("absoluten lokalen", result["preview"])

    async def test_independent_readonly_calls_are_parallel(self):
        active = 0
        maximum = 0
        lock = threading.Lock()

        with tempfile.TemporaryDirectory() as temp:
            a = Agent(object(), Workspace(temp), "test", reflections=False)
            a.current_task = "lies mal eben zwei ordner, veraendere nichts"

            def fake_run(ws, name, args, **kwargs):
                nonlocal active, maximum
                with lock:
                    active += 1
                    maximum = max(maximum, active)
                time.sleep(0.06)
                with lock:
                    active -= 1
                return True, "ok"

            with patch.object(agent_module, "run_tool", fake_run):
                [event async for event in a._exec_tools([], [
                    {"id": "a", "name": "list_dir", "arguments": {"path": "."}},
                    {"id": "b", "name": "list_dir", "arguments": {"path": "."}},
                ])]

        self.assertGreater(maximum, 1)

    async def test_rea_write_executor_requires_popup_decision_before_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            instance = Agent(object(), Workspace(temp), "test", reflections=False)
            instance.current_task = (
                "Analysiere version.dll mit Ghidra und speichere einen Bericht."
            )
            call = {
                "id": "write-1", "name": "write_file",
                "arguments": {"path": "analysis.md", "content": "report"},
            }
            with (
                patch("lab_approval.APPROVALS.request", side_effect=[False, True]) as approval,
                patch.object(agent_module, "run_tool", return_value=(True, "Erstellt: analysis.md")) as execute,
            ):
                denied = [event async for event in instance._exec_tools([], [dict(call)])]
                approved = [event async for event in instance._exec_tools([], [dict(call)])]

        denied_result = next(event for event in denied if event.get("type") == "tool_result")
        approved_result = next(event for event in approved if event.get("type") == "tool_result")
        self.assertFalse(denied_result["ok"])
        self.assertIn("Freigabe", denied_result["preview"])
        self.assertTrue(approved_result["ok"])
        self.assertEqual(approval.call_count, 2)
        execute.assert_called_once()


class ExplicitFilePreloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_named_file_is_read_before_model_and_grounded(self):
        class _CapturingModel:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "Ich habe die Datei gelesen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "note.txt"
            path.write_text("MARKER_ABCDE", encoding="utf-8")
            model = _CapturingModel()
            agent = Agent(model, Workspace(temp), "test", reflections=False)
            task = (
                f"mach mal eben was zu {path.as_posix()}, ich will wissen was "
                "da drin steht aber veraender bloss nichts"
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

        finals = [event for event in events if event.get("type") == "final"]
        self.assertTrue(finals)
        self.assertIn("read_file", finals[-1]["tools_used"])
        self.assertFalse(finals[-1]["mutated"])
        system_text = " ".join(
            str(message.get("content") or "")
            for message in model.calls[0].get("messages", [])
            if message.get("role") == "system"
        )
        self.assertIn("MARKER_ABCDE", system_text)


class LifecycleHookWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_fires_session_start_stop_and_notification(self):
        class _FinalModel:
            calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                yield {"kind": "content", "text": "Fertig."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".infliction" / "hooks.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(
                '{"hooks":{"SessionStart":[{"inject_context":"START_KONTEXT"}],'
                '"Stop":[{"inject_context":"STOP_KONTEXT"}],'
                '"Notification":[{"inject_context":"NOTE_KONTEXT"}]}}',
                encoding="utf-8",
            )
            agent = Agent(_FinalModel(), Workspace(temp), "test", reflections=False)
            events = [event async for event in agent.run(
                [{"role": "user", "content": "Sag einfach Fertig."}], "Sag einfach Fertig.",
                persist=False,
            )]

        notes = [str(event.get("text") or "") for event in events if event.get("type") == "note"]
        self.assertTrue(any("START_KONTEXT" in note for note in notes))
        self.assertTrue(any("STOP_KONTEXT" in note for note in notes))
        self.assertTrue(any("NOTE_KONTEXT" in note for note in notes))


class _ReadOnlyModel:
    def __init__(self):
        self.calls = 0

    async def stream_chat(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield {
                "kind": "tool", "id": "rea", "name": "runtime_analyze",
                "arguments": {"action": "modules", "target": os.getpid()},
            }
            return
        yield {"kind": "content", "text": "Fertig mit der Analyse."}
        yield {"kind": "done", "message": {}, "tool_calls": []}


class ReadOnlyRunPhaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_readonly_static_analysis_keeps_annotated_rea_tools(self):
        class _Model:
            def __init__(self):
                self.offered = []

            async def stream_chat(self, **kwargs):
                self.offered = [
                    item["function"]["name"] for item in kwargs.get("tools") or []
                ]
                yield {"kind": "content", "text": "Keine Befunde ohne Parserlauf."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "parameters": {"type": "object", "properties": {}},
        }} for name in (
            "open_binary", "inspect_pe_imports", "debugger_attach",
        )]
        model = _Model()
        task = "Read-only static analysis of sample.dll; do not modify files."
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = task
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.readonly_tool_names", create=True,
                      return_value={
                          "mcp__rea__open_binary",
                          "mcp__rea__inspect_pe_imports",
                      }),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
            ):
                async for _ in agent._call(
                    [{"role": "user", "content": task}], {},
                    think=False, temperature=0.2, allow_tools=True,
                ):
                    pass

        self.assertIn("mcp__rea__open_binary", model.offered)
        self.assertIn("mcp__rea__inspect_pe_imports", model.offered)
        self.assertNotIn("mcp__rea__debugger_attach", model.offered)
        self.assertIn("mcp__rea__inspect_pe_imports", agent._readonly_run_tools)

    async def test_readonly_decompilation_recovery_round_is_limited_to_reverse_toolkit(self):
        class _Model:
            def __init__(self):
                self.offered = []
                self.action_enum = []

            async def stream_chat(self, **kwargs):
                self.offered = [
                    item["function"]["name"] for item in kwargs.get("tools") or []
                ]
                reverse = next((item for item in kwargs.get("tools") or []
                                if item["function"]["name"] == "reverse_toolkit"), None)
                self.action_enum = reverse["function"]["parameters"]["properties"][
                    "action"
                ]["enum"] if reverse else []
                yield {"kind": "content", "text": "Pseudocode liegt vor."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        model = _Model()
        task = "Read-only static analysis of sample.dll; inspect one function."
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = task
            agent._forced_round_tool_names = {"reverse_toolkit"}
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=[]),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
            ):
                async for _ in agent._call(
                    [{"role": "user", "content": task}], {},
                    think=False, temperature=0.2, allow_tools=True,
                ):
                    pass

        self.assertEqual(model.offered, ["reverse_toolkit"])
        self.assertEqual(model.action_enum, ["ghidra_decompile", "ghidra_read"])

    async def test_forced_decompiler_recovery_rejects_other_reverse_actions(self):
        task = "Read-only static analysis of sample.dll; inspect one function."
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = task
            agent._forced_round_tool_names = {"reverse_toolkit"}
            with patch("agent.run_tool") as run_tool:
                events = [event async for event in agent._exec_tools(
                    [], [{"id": "invalid-action", "name": "reverse_toolkit",
                          "arguments": {"action": "list_names", "path": "sample.dll"}}],
                )]

        run_tool.assert_not_called()
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("ghidra_decompile", result["preview"])

    async def test_existing_ghidra_project_forces_named_function_read(self):
        class _Model:
            def __init__(self):
                self.action_enum = []
                self.required = []
                self.function_enum = []

            async def stream_chat(self, **kwargs):
                schema = next(item for item in kwargs["tools"]
                              if item["function"]["name"] == "reverse_toolkit")
                parameters = schema["function"]["parameters"]
                self.action_enum = parameters["properties"]["action"]["enum"]
                self.required = parameters["required"]
                self.function_enum = parameters["properties"]["function"].get("enum", [])
                yield {"kind": "content", "text": "Ich lese jetzt den Funktionsauszug."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        model = _Model()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read-only static analysis of sample.dll; inspect one function."
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_read"}
            agent._forced_ghidra_function = "VerQueryValueA"
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=[]),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
            ):
                async for _ in agent._call(
                    [{"role": "user", "content": "INTERNAL DECOMPILATION RECOVERY"}], {},
                    think=False, temperature=0.2, allow_tools=True,
                ):
                    pass

        self.assertEqual(model.action_enum, ["ghidra_read"])
        self.assertIn("function", model.required)
        self.assertEqual(model.function_enum, ["VerQueryValueA"])
        reverse_schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "reverse_toolkit"
        )
        self.assertIn(
            "archive_inventory",
            reverse_schema["parameters"]["properties"]["action"]["enum"],
        )

    async def test_targeted_ghidra_decompile_forces_exact_followup_read(self):
        payload = json.dumps({
            "success": True,
            "action": "ghidra_decompile",
            "project_dir": "C:/temp/ghidra-project",
            "decompile": {"functions": [{
                "name": "VerQueryValueA", "entry": "1800010d0",
                "decompiled_chars": 429,
            }]},
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Decompile VerQueryValueA and inspect its pseudocode."
            agent._pe_export_parsed_paths.add(os.path.normcase("sample.dll").casefold())
            with patch("agent.run_tool", return_value=(True, payload)):
                events = [event async for event in agent._exec_tools([], [{
                    "id": "ghidra-decompile", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll",
                        "function": "VerQueryValueA",
                    },
                }])]

        self.assertTrue(any(event.get("type") == "tool_result" for event in events))
        self.assertEqual(agent._forced_round_tool_names, {"reverse_toolkit"})
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_read"})
        self.assertEqual(agent._forced_ghidra_function, "VerQueryValueA")

    async def test_forced_ghidra_read_uses_saved_project_not_model_resource_path(self):
        payload = json.dumps({
            "success": True, "action": "ghidra_read",
            "name": "VerQueryValueA", "decompiled": "int result;", "more": False,
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read-only static analysis of sample.dll; inspect one function."
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_read"}
            agent._forced_ghidra_function = "VerQueryValueA"
            saved_project_dir = str(Path(temp) / "verified-ghidra-project")
            agent._forced_ghidra_project_dir = saved_project_dir
            artifact = Path(saved_project_dir) / "decompiled" / "decompile.json"
            artifact.parent.mkdir(parents=True)
            artifact.write_text('{"functions":[]}', encoding="utf-8")
            agent._forced_ghidra_path = "C:/fixtures/sample.dll"
            with patch("agent.run_tool", return_value=(True, payload)) as run_tool:
                events = [event async for event in agent._exec_tools([], [{
                    "id": "wrong-project-read", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile",
                        "path": "C:/Users/test/AppData/Local/Temp/app/resources",
                        "project_dir": "C:/Users/test/AppData/Local/Temp/app/resources",
                        "function": "wrong_function", "timeout": 5, "limit": 500,
                    },
                }])]

        args = run_tool.call_args.args[2]
        self.assertEqual(args["action"], "ghidra_read")
        self.assertEqual(args["project_dir"], saved_project_dir)
        self.assertNotIn("path", args)
        self.assertEqual(args["function"], "VerQueryValueA")
        self.assertNotIn("timeout", args)
        self.assertNotIn("limit", args)
        self.assertTrue(any(event.get("type") == "tool_result" and event.get("ok")
                            for event in events))

    async def test_missing_ghidra_artifact_recovers_source_from_explicit_task_path(self):
        decompile_result = json.dumps({
            "success": True, "action": "ghidra_decompile",
            "path": "", "project_dir": "C:/new-ghidra-project",
            "decompile": {"functions": [{
                "name": "VerQueryValueA", "decompiled_chars": 100,
            }]},
        })
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "sample.dll"
            source.write_bytes(b"MZ-test-fixture")
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = (
                f"Read the Ghidra pseudocode for VerQueryValueA in {source}."
            )
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_read"}
            agent._forced_ghidra_function = "VerQueryValueA"
            agent._forced_ghidra_project_dir = str(Path(temp) / "missing-project")
            with patch("agent.run_tool", return_value=(True, decompile_result)) as run_tool:
                events = [event async for event in agent._exec_tools([], [{
                    "id": "missing-ghidra-artifact", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_read",
                        "project_dir": "C:/Users/test/AppData/Local/Temp/app/resources",
                        "function": "VerQueryValueA",
                    },
                }])]

        self.assertEqual(run_tool.call_count, 1)
        args = run_tool.call_args.args[2]
        self.assertEqual(args["action"], "ghidra_decompile")
        self.assertEqual(Path(args["path"]), source)
        self.assertNotIn("project_dir", args)
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"])
        self.assertIn("automatisch korrigiert", result["preview"])

    async def test_inventory_miss_for_requested_pe_export_forces_targeted_decompile(self):
        export_evidence = json.dumps({
            "success": True, "action": "lief_pefile",
            "pefile": {"exports": [{"name": "VerQueryValueA", "ordinal": 16}]},
        })
        decompile_result = json.dumps({
            "success": True, "action": "ghidra_decompile",
            "project_dir": "C:/temp/ghidra-project",
            "decompile": {"functions": [{"name": "FUN_180001124"}]},
        })
        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": export_evidence,
        }]
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read the Ghidra pseudocode for VerQueryValueA."
            with patch("agent.run_tool", return_value=(True, decompile_result)):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "ghidra-inventory", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll",
                    },
                }])]

        self.assertTrue(any(event.get("type") == "tool_result" for event in events))
        self.assertEqual(agent._forced_round_tool_names, {"reverse_toolkit"})
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_decompile"})
        self.assertEqual(agent._forced_ghidra_function, "VerQueryValueA")

    async def test_same_batch_export_parse_precedes_targeted_ghidra_decompile(self):
        export_result = json.dumps({
            "success": True,
            "action": "lief_pefile",
            "pefile": {"exports": [{"name": "VerQueryValueA", "ordinal": 16,
                                     "address_rva": "0x10d0", "forwarder": None}]},
        })
        decompile_result = json.dumps({
            "success": True,
            "action": "ghidra_decompile",
            "project_dir": "C:/temp/ghidra-project",
            "path": "sample.dll",
            "decompile": {"functions": [{
                "name": "VerQueryValueA", "entry": "1800010d0",
                "decompiled_chars": 64,
            }]},
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = (
                "Parse the PE exports and read Ghidra pseudocode for VerQueryValueA."
            )
            with patch("agent.run_tool", side_effect=[
                (True, export_result), (True, decompile_result),
            ]) as run_tool:
                events = [event async for event in agent._exec_tools([], [
                    {"id": "exports", "name": "reverse_toolkit", "arguments": {
                        "action": "lief_pefile", "path": "sample.dll",
                    }},
                    {"id": "decompile", "name": "reverse_toolkit", "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll", "limit": 50,
                    }},
                ])]

        self.assertEqual(run_tool.call_count, 2)
        actual_decompile = run_tool.call_args_list[1].args[2]
        self.assertEqual(actual_decompile["action"], "ghidra_decompile")
        self.assertEqual(actual_decompile["function"], "VerQueryValueA")
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_read"})
        self.assertTrue(any(event.get("type") == "tool_result" for event in events))

    async def test_named_pe_export_forces_parser_before_model_ghidra_call(self):
        export_result = json.dumps({
            "success": True,
            "action": "lief_pefile",
            "path": "sample.dll",
            "pefile": {"exports": [{"name": "VerQueryValueA", "ordinal": 16,
                                     "address_rva": "0x10d0", "forwarder": None}]},
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = (
                "Decompile the PE export VerQueryValueA from sample.dll with Ghidra."
            )
            with patch("agent.run_tool", return_value=(True, export_result)) as run_tool:
                events = [event async for event in agent._exec_tools([], [{
                    "id": "premature-ghidra", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll", "limit": 10,
                    },
                }])]

        self.assertEqual(run_tool.call_count, 1)
        actual_action = run_tool.call_args.args[2]["action"]
        self.assertEqual(actual_action, "lief_pefile")
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_decompile"})
        self.assertEqual(agent._forced_ghidra_function, "VerQueryValueA")
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"])
        self.assertIn("Exportparser", result["preview"])

    async def test_forced_export_parser_keeps_exact_symbol_for_next_ghidra_call(self):
        export_result = json.dumps({
            "success": True,
            "action": "lief_pefile",
            "path": "sample.dll",
            "pefile": {"exports": [{
                "name": "VerQueryValueA", "ordinal": 16, "forwarder": None,
            }]},
        })
        decompile_result = json.dumps({
            "success": True,
            "action": "ghidra_decompile",
            "path": "sample.dll",
            "project_dir": "C:/temp/ghidra-project",
            "decompile": {"functions": [{
                "name": "VerQueryValueA", "decompiled_chars": 64,
            }]},
        })
        task = "Parse exports and decompile the PE export VerQueryValueA from sample.dll."
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = task
            with patch("agent.run_tool", side_effect=[
                (True, export_result), (True, decompile_result),
            ]) as run_tool:
                first = [event async for event in agent._exec_tools([], [{
                    "id": "premature-ghidra", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll",
                    },
                }])]
                messages = [{
                    "role": "tool", "name": "reverse_toolkit",
                    "content": export_result,
                }]
                second = [event async for event in agent._exec_tools(messages, [{
                    "id": "ghidra-without-symbol", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll",
                    },
                }])]

        self.assertTrue(any(event.get("type") == "tool_result" for event in first))
        self.assertTrue(any(event.get("type") == "tool_result" for event in second))
        self.assertEqual(run_tool.call_args_list[0].args[2]["action"], "lief_pefile")
        self.assertEqual(run_tool.call_args_list[1].args[2]["action"], "ghidra_decompile")
        self.assertEqual(run_tool.call_args_list[1].args[2]["function"], "VerQueryValueA")
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_read"})

    async def test_wrong_followup_read_is_recovered_as_exact_export_decompile(self):
        targeted_result = json.dumps({
            "success": True,
            "action": "ghidra_decompile",
            "project_dir": "C:/temp/ghidra-project",
            "decompile": {"functions": [{
                "name": "VerQueryValueA", "decompiled_chars": 64,
            }]},
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read the Ghidra pseudocode for VerQueryValueA."
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_decompile"}
            agent._forced_ghidra_function = "VerQueryValueA"
            with patch("agent.run_tool", return_value=(True, targeted_result)) as run_tool:
                events = [event async for event in agent._exec_tools([], [{
                    "id": "wrong-read-order", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_read", "path": "sample.dll",
                        "function": "VerQueryValueA",
                    },
                }])]

        actual_call = run_tool.call_args
        self.assertIsNotNone(actual_call)
        self.assertEqual(actual_call.args[1], "reverse_toolkit")
        self.assertEqual(actual_call.args[2]["action"], "ghidra_decompile")
        self.assertEqual(actual_call.args[2]["function"], "VerQueryValueA")
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_read"})
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"])
        self.assertIn("automatisch korrigiert", result["preview"])

    async def test_pending_ghidra_read_is_forced_when_model_returns_without_tool_call(self):
        class _Model:
            async def stream_chat(self, **kwargs):
                yield {"kind": "content", "text": "Der Export ist ein Thunk."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(_Model(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read the Ghidra pseudocode for VerQueryValueA."
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_read"}
            agent._forced_ghidra_function = "VerQueryValueA"
            agent._forced_ghidra_project_dir = "C:/temp/ghidra-project"
            agent._forced_ghidra_path = "C:/Windows/System32/version.dll"
            sink = {"parts": [], "calls": [], "thinking_parts": [], "err": ""}
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=[]),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
            ):
                events = [event async for event in agent._call(
                    [{"role": "user", "content": "Read the function now."}], sink,
                    think=False, temperature=0.2, allow_tools=True,
                )]

        self.assertEqual(len(sink["calls"]), 1)
        self.assertEqual(sink["calls"][0]["name"], "reverse_toolkit")
        self.assertEqual(sink["calls"][0]["arguments"], {
            "action": "ghidra_read",
            "project_dir": "C:/temp/ghidra-project",
            "path": "C:/Windows/System32/version.dll",
            "function": "VerQueryValueA",
            "char_limit": 6000,
        })
        self.assertTrue(any("automatisch" in event.get("text", "").casefold()
                            for event in events if event.get("type") == "note"))

    async def test_successful_targeted_export_decompile_forces_followup_read(self):
        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "lief_pefile",
                "path": "sample.dll",
                "pefile": {"exports": [{"name": "VerQueryValueA", "ordinal": 16}]},
            }),
        }]
        targeted_result = json.dumps({
            "success": True, "action": "ghidra_decompile",
            "project_dir": "C:/temp/ghidra-project",
            "decompile": {"functions": [{
                "name": "VerQueryValueA", "decompiled_chars": 64,
            }]},
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read the Ghidra pseudocode for VerQueryValueA."
            with patch("agent.run_tool", return_value=(True, targeted_result)):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "ghidra-export", "name": "reverse_toolkit",
                    "arguments": {
                        "action": "ghidra_decompile", "path": "sample.dll",
                        "function": "VerQueryValueA",
                    },
                }])]

        self.assertTrue(any(event.get("type") == "tool_result" for event in events))
        self.assertEqual(agent._forced_reverse_tool_actions, {"ghidra_read"})
        self.assertEqual(agent._forced_ghidra_function, "VerQueryValueA")

    async def test_completed_function_read_is_not_reopened_by_redundant_export_parse(self):
        read_result = json.dumps({
            "success": True, "action": "ghidra_read", "name": "VerQueryValueA",
            "decompiled": "BOOL VerQueryValueA(void) { return 1; }", "more": False,
        })
        export_result = json.dumps({
            "success": True, "action": "lief_pefile",
            "pefile": {"exports": [{"name": "VerQueryValueA", "ordinal": 16}]},
        })
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read the Ghidra pseudocode for VerQueryValueA."
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_read"}
            agent._forced_ghidra_function = "VerQueryValueA"
            project_dir = Path(temp) / "ghidra-project"
            artifact = project_dir / "decompiled" / "decompile.json"
            artifact.parent.mkdir(parents=True)
            artifact.write_text('{"functions":[]}', encoding="utf-8")
            agent._forced_ghidra_project_dir = str(project_dir)
            source = Path(temp) / "sample.dll"
            source.write_bytes(b"synthetic fixture")
            agent._forced_ghidra_path = str(source)
            with patch("agent.run_tool", side_effect=[
                (True, read_result), (True, export_result),
            ]) as run_tool:
                events = [event async for event in agent._exec_tools([], [
                    {"id": "read", "name": "reverse_toolkit", "arguments": {
                        "action": "ghidra_read", "function": "VerQueryValueA",
                        "project_dir": "C:/temp/project",
                    }},
                    {"id": "repeated-exports", "name": "reverse_toolkit", "arguments": {
                        "action": "lief_pefile", "path": "sample.dll",
                    }},
                ])]

        self.assertEqual(run_tool.call_count, 2)
        self.assertIn("verqueryvaluea", agent._ghidra_completed_functions)
        self.assertIsNone(agent._forced_reverse_tool_actions)
        self.assertTrue(any(event.get("type") == "tool_result" for event in events))

    async def test_forced_named_function_read_rejects_inventory_only_call(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Read-only static analysis of sample.dll; inspect one function."
            agent._forced_round_tool_names = {"reverse_toolkit"}
            agent._forced_reverse_tool_actions = {"ghidra_read"}
            project_dir = Path(temp) / "ghidra-project"
            artifact = project_dir / "decompiled" / "decompile.json"
            artifact.parent.mkdir(parents=True)
            artifact.write_text('{"functions":[]}', encoding="utf-8")
            agent._forced_ghidra_project_dir = str(project_dir)
            with patch("agent.run_tool") as run_tool:
                events = [event async for event in agent._exec_tools(
                    [], [{"id": "inventory-only", "name": "reverse_toolkit",
                          "arguments": {"action": "ghidra_read", "path": "sample.dll"}}],
                )]

        run_tool.assert_not_called()
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("exakten Namen", result["preview"])

    async def test_stale_evidence_reference_is_rejected_before_provider_call(self):
        stale = "ev_" + "d" * 64
        messages = [{
            "role": "tool",
            "name": "mcp__rea__get_evidence_bundle",
            "content": "[MCP:rea:get_evidence_bundle]\n" + json.dumps({
                "result": {"kind": "evidence-record-selection",
                           "filters": {"evidence_id": stale}, "records": []},
            }),
        }]
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Analysiere E:/sample.dll"
            agent._run_prior_message_ids = set()
            with patch("mcp_client.MCP_MANAGER.call") as call:
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "stale-evidence",
                    "name": "mcp__rea__inspect_analysis_view",
                    "arguments": {
                        "source": {"kind": "retained-evidence", "evidence_id": stale},
                        "view": {"kind": "native-inventory"},
                    },
                }])]

        call.assert_not_called()
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertFalse(result["ok"])
        self.assertIn("REA-EVIDENCE-ORDER", result["preview"])

    async def test_evidence_bundle_stale_filter_falls_back_to_current_summary(self):
        stale = "ev_" + "e" * 64
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            agent.current_task = "Analysiere E:/sample.dll"
            agent._run_prior_message_ids = set()
            schema = {"type": "function", "function": {
                "name": "mcp__rea__get_evidence_bundle",
                "parameters": {"type": "object", "properties": {}},
            }}
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={
                    "rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"},
                }),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=[schema]),
                patch("mcp_client.MCP_MANAGER.call", return_value=(
                    True, '[MCP:rea:get_evidence_bundle] {"records":[]}')) as call,
            ):
                events = [event async for event in agent._exec_tools([], [{
                    "id": "stale-bundle-filter",
                    "name": "mcp__rea__get_evidence_bundle",
                    "arguments": {
                        "detail": "records",
                        "filters": {"evidence_id": stale},
                    },
                }])]

        call.assert_called_once()
        self.assertEqual(call.call_args.args[2], {"detail": "summary"})
        result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(result["ok"])
        self.assertIn("REA-EVIDENCE-ORDER", result["preview"])

    async def test_rea_session_loss_reopens_exact_target_and_retries_once(self):
        class _SessionLossModel:
            def __init__(self):
                self.round = 0

            async def stream_chat(self, **kwargs):
                self.round += 1
                calls = (
                    ("mcp__rea__open_binary", {"path": "E:/sample.dll"}),
                    ("mcp__rea__list_procedures", {
                        "document": "sample.dll", "detail": "summary",
                    }),
                )
                if self.round <= len(calls):
                    name, arguments = calls[self.round - 1]
                    yield {"kind": "tool", "id": f"rea-session-{self.round}",
                           "name": name, "arguments": arguments}
                    return
                yield {"kind": "content", "text": "Das Inventar wurde geladen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "parameters": {"type": "object", "properties": {}},
        }} for name in ("open_binary", "list_procedures")]
        model = _SessionLossModel()
        unavailable = (
            'MCP-Aufruf fehlgeschlagen: McpError: '
            '{"error":{"code":"target_unavailable","message":"No app is open."}}'
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call", side_effect=[
                    (True, '{"opened":true}'),
                    (False, unavailable),
                    (True, '{"opened":true}'),
                    (True, '{"procedures":[{"name":"FUN_1"}]}'),
                ]) as call,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Lade E:/sample.dll und das Funktionsinventar."}],
                    "Lade E:/sample.dll und das Funktionsinventar.", persist=False,
                )]

        self.assertEqual(call.call_count, 4)
        self.assertEqual(call.call_args_list[0].args[1], "mcp__rea__open_binary")
        self.assertEqual(call.call_args_list[1].args[1], "mcp__rea__list_procedures")
        self.assertEqual(call.call_args_list[1].args[2], {"detail": "summary"})
        self.assertEqual(call.call_args_list[2].args[1], "mcp__rea__open_binary")
        self.assertEqual(call.call_args_list[2].args[2], {"path": "E:/sample.dll"})
        self.assertEqual(call.call_args_list[3].args[1], "mcp__rea__list_procedures")
        self.assertEqual(call.call_args_list[3].args[2], {"detail": "summary"})
        self.assertTrue(any(
            event.get("type") == "tool_result" and event.get("name") == "mcp__rea__list_procedures"
            and event.get("ok") for event in events
        ))

    async def test_rea_unsupported_evidence_view_call_is_not_sent_twice(self):
        evidence_id = "ev_" + "f" * 64

        class _RepeatedViewModel:
            def __init__(self):
                self.round = 0

            async def stream_chat(self, **kwargs):
                self.round += 1
                calls = (
                    ("mcp__rea__open_binary", {"path": "E:/sample.dll"}),
                    ("mcp__rea__list_procedures", {"detail": "summary"}),
                    ("mcp__rea__inspect_analysis_view", {
                        "source": {"kind": "retained-evidence", "evidence_id": evidence_id},
                        "view": {"kind": "summary"},
                    }),
                    ("mcp__rea__inspect_analysis_view", {
                        "source": {"kind": "retained-evidence", "evidence_id": evidence_id},
                        "view": {"kind": "summary"},
                    }),
                )
                if self.round <= len(calls):
                    name, arguments = calls[self.round - 1]
                    yield {"kind": "tool", "id": f"view-{self.round}",
                           "name": name, "arguments": arguments}
                    return
                yield {"kind": "content", "text": "Ich nutze die bereits vorliegenden Ergebnisdaten weiter."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        tool_names = (
            "open_binary", "list_procedures", "inspect_analysis_view", "get_evidence_bundle",
        )
        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "parameters": {"type": "object", "properties": {}},
        }} for name in tool_names]
        model = _RepeatedViewModel()
        unsupported = (
            'MCP-Aufruf fehlgeschlagen: {"error":{"code":"unsupported_target",'
            '"message":"Parent Evidence operation \\"list_procedures\\" does not support analysis views."}}'
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call_with_content", side_effect=[
                    (True, '{"opened":true}', ()),
                    (True, '[MCP:rea:list_procedures]\n' + json.dumps({
                        "evidence_id": "ev_" + "a" * 64,
                        "normalized_result": {"parent_evidence_id": evidence_id,
                                              "procedures": [{"name": "FUN_1"}]},
                    }), ()),
                    (False, unsupported, ()),
                ]) as call,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Analysiere E:/sample.dll und prüfe das Funktionsinventar."}],
                    "Analysiere E:/sample.dll und prüfe das Funktionsinventar.", persist=False,
                )]

        self.assertEqual(call.call_count, 3, [
            (event.get("type"), event.get("name"), event.get("preview"))
            for event in events
        ])
        self.assertEqual(call.call_args_list[2].args[1], "mcp__rea__inspect_analysis_view")
        rejected_results = [event for event in events if event.get("type") == "tool_result"
                            and event.get("name") == "mcp__rea__inspect_analysis_view"
                            and not event.get("ok")]
        self.assertEqual(len(rejected_results), 1)

    async def test_unoffered_rea_session_call_is_blocked_until_open_binary_succeeds(self):
        class _OutOfOrderModel:
            def __init__(self):
                self.round = 0

            async def stream_chat(self, **kwargs):
                self.round += 1
                calls = (
                    ("mcp__rea__list_procedures", {"detail": "summary"}),
                    ("mcp__rea__open_binary", {"path": "E:/sample.dll"}),
                    ("mcp__rea__list_procedures", {"detail": "summary"}),
                )
                if self.round <= len(calls):
                    name, arguments = calls[self.round - 1]
                    yield {"kind": "tool", "id": f"out-of-order-{self.round}",
                           "name": name, "arguments": arguments}
                    return
                yield {"kind": "content", "text": "Das Inventar wurde geladen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "parameters": {"type": "object", "properties": {}},
        }} for name in ("open_binary", "list_procedures")]
        model = _OutOfOrderModel()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call_with_content", side_effect=[
                    (True, '{"opened":true}', ()),
                    (True, '{"procedures":[]}', ()),
                ]) as call,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Lade das REA-Funktionsinventar."}],
                    "Lade das REA-Funktionsinventar.", persist=False,
                )]

        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args_list[0].args[1], "mcp__rea__open_binary")
        self.assertEqual(call.call_args_list[1].args[1], "mcp__rea__list_procedures")
        self.assertTrue(any(
            event.get("type") == "error" and "REA-SESSION-ORDER" in str(event.get("message") or "")
            for event in events
        ))

    async def test_rea_session_call_auto_opens_one_explicit_target(self):
        class _DirectInventoryModel:
            async def stream_chat(self, **kwargs):
                yield {
                    "kind": "tool", "id": "inventory-before-open",
                    "name": "mcp__rea__list_procedures",
                    "arguments": {"detail": "summary"},
                }
                yield {"kind": "content", "text": "Inventar geladen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "parameters": {"type": "object", "properties": {}},
        }} for name in ("open_binary", "list_procedures")]
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(_DirectInventoryModel(), Workspace(temp), "test",
                          reflections=False, think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call", side_effect=[
                    (True, '{"opened":true}'),
                    (True, '{"procedures":[{"name":"FUN_1"}]}'),
                ]) as call,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Analysiere E:/sample.dll und lade das REA-Funktionsinventar."}],
                    "Analysiere E:/sample.dll und lade das REA-Funktionsinventar.",
                    persist=False,
                )]

        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args_list[0].args[1], "mcp__rea__open_binary")
        self.assertEqual(call.call_args_list[0].args[2], {"path": "E:/sample.dll"})
        self.assertEqual(call.call_args_list[1].args[1], "mcp__rea__list_procedures")
        self.assertTrue(any(
            event.get("type") == "tool_result"
            and event.get("name") == "mcp__rea__list_procedures"
            and event.get("ok") for event in events
        ))

    async def test_rea_tools_are_exposed_by_analysis_phase(self):
        class _PhasedModel:
            def __init__(self):
                self.offered = []
                self.round = 0

            async def stream_chat(self, **kwargs):
                names = {
                    schema["function"]["name"]
                    for schema in kwargs.get("tools") or []
                }
                self.offered.append(names)
                calls = (
                    ("mcp__rea__list_documents", {}),
                    ("mcp__rea__open_binary", {"path": "sample.dll"}),
                    ("mcp__rea__list_procedures", {"detail": "summary"}),
                    ("mcp__rea__procedure_pseudo_code", {"procedure": "FUN_1"}),
                )
                if self.round < len(calls):
                    name, arguments = calls[self.round]
                    self.round += 1
                    yield {
                        "kind": "tool", "id": f"rea-{self.round}",
                        "name": name, "arguments": arguments,
                    }
                    return
                yield {"kind": "content", "text": "Die Analysebelege liegen vor."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        tool_names = (
            "list_documents", "open_binary", "binary_session", "binary_overview",
            "inspect_artifact", "inspect_managed_artifact", "list_procedures",
            "list_strings", "search_procedures", "search_strings", "procedure_info",
            "procedure_pseudo_code", "procedure_assembly", "procedure_callers",
            "procedure_callees", "procedure_references", "batch_decompile",
            "decompile_all", "analyze_function", "trace_feature", "trace_call_path",
            "get_evidence_bundle", "inspect_analysis_view",
        )
        schemas = [{"type": "function", "function": {
            "name": f"mcp__rea__{name}",
            "description": name,
            "parameters": {"type": "object", "properties": {}},
        }} for name in tool_names]
        model = _PhasedModel()
        task = "Analysiere sample.dll tiefgehend und verstehe jede Funktion."
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=schemas),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call_with_content", side_effect=[
                    (True, '{"documents":[{"name":"sample.dll"}]}', ()),
                    (True, '{"opened":true}', ()),
                    (True, '{"procedures":[{"name":"FUN_1"}]}', ()),
                    (True, '{"pseudo_code":"int FUN_1() { return 1; }"}', ()),
                ]),
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]

        self.assertEqual(len(model.offered), 5)
        first, second, third, fourth, _final = model.offered
        self.assertIn("mcp__rea__list_documents", first)
        self.assertNotIn("mcp__rea__procedure_pseudo_code", first)
        self.assertIn("mcp__rea__open_binary", second)
        self.assertNotIn("mcp__rea__list_procedures", second)
        self.assertIn("mcp__rea__list_procedures", third)
        self.assertNotIn("mcp__rea__procedure_pseudo_code", third)
        self.assertIn("mcp__rea__procedure_pseudo_code", fourth)
        self.assertIn("mcp__rea__procedure_assembly", fourth)
        self.assertTrue(any(event.get("type") == "final" for event in events))

    async def test_rea_schema_error_forces_one_corrective_model_round(self):
        class _RetryModel:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    yield {
                        "kind": "tool", "id": "open-1",
                        "name": "mcp__rea__open_binary",
                        "arguments": {"path": "E:/sample.dll"},
                    }
                    return
                if len(self.calls) == 2:
                    yield {
                        "kind": "tool", "id": "procedures-1",
                        "name": "mcp__rea__list_procedures",
                        "arguments": {"document": "Wldp.dll", "detail": "summary"},
                    }
                    return
                if len(self.calls) == 3:
                    yield {
                        "kind": "tool", "id": "procedures-2",
                        "name": "mcp__rea__list_procedures",
                        "arguments": {"detail": "summary"},
                    }
                    return
                yield {"kind": "content", "text": "Das Inventar wurde geladen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        schema = {"type": "function", "function": {
            "name": "mcp__rea__list_procedures",
            "parameters": {"type": "object", "properties": {
                "document": {"type": "string"},
                "detail": {"type": "string"},
            }},
        }}
        open_schema = {"type": "function", "function": {
            "name": "mcp__rea__open_binary",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        }}
        provider_error = (
            "MCP-Aufruf fehlgeschlagen: invalid_request: "
            '{"error":{"code":"invalid_request","category":"invalid_input",'
            '"message":"arguments do not match advertised input schema",'
            '"remediation":{"action":"inspect_input_contract"}}}'
        )
        model = _RetryModel()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=[open_schema, schema]),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.MCP_MANAGER.call_with_content", side_effect=[
                    (True, '{"opened":true}', ()),
                    (False, provider_error, ()),
                    (True, '[MCP:rea:list_procedures] {"procedures":[]}', ()),
                ]) as call,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Lade das REA-Funktionsinventar."}],
                    "Lade das REA-Funktionsinventar.", persist=False,
                )]

        self.assertEqual(call.call_count, 3)
        self.assertEqual(len(model.calls), 4)
        self.assertEqual(
            call.call_args_list[2].args[1],
            "mcp__rea__list_procedures",
        )
        self.assertEqual(call.call_args_list[2].args[2], {"detail": "summary"})
        second_messages = model.calls[2]["messages"]
        self.assertTrue(any(
            "INTERNAL REA SCHEMA RECOVERY" in str(message.get("content") or "")
            for message in second_messages
        ))
        self.assertTrue(any(event.get("type") == "final" for event in events))

    async def test_repeated_rea_schema_error_removes_tool_and_forces_alternative(self):
        class _LoopModel:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    yield {"kind": "tool", "id": "bad-1",
                           "name": "mcp__rea__inspect_analysis_view",
                           "arguments": {"view": {"facet": "unknown"}}}
                    return
                if len(self.calls) == 2:
                    yield {"kind": "tool", "id": "bad-2",
                           "name": "mcp__rea__inspect_analysis_view",
                           "arguments": {"view": {"kind": "inventory"}}}
                    return
                yield {"kind": "content", "text": "Ich verwende den verfügbaren Analysepfad."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        tool_schemas = [{"type": "function", "function": {
            "name": name,
            "parameters": {"type": "object", "properties": {"view": {"type": "object"}}},
        }} for name in (
            "mcp__rea__inspect_analysis_view", "mcp__rea__procedure_pseudo_code",
        )]
        schema_error = (
            "MCP-Aufruf fehlgeschlagen: invalid_request: "
            '{"error":{"code":"invalid_request","category":"invalid_input",'
            '"message":"The arguments do not match the advertised input schema.",'
            '"remediation":{"action":"inspect_input_contract"}}}'
        )
        model = _LoopModel()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          think=False, no_knowledge=True)
            with (
                patch("mcp_client.MCP_MANAGER.config", return_value={"rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"}}),
                patch("mcp_client.MCP_MANAGER.schemas_for_task", return_value=tool_schemas),
                patch("mcp_client.MCP_MANAGER.instructions_for", return_value={"rea": ""}),
                patch("mcp_client.MCP_MANAGER.rea_discovery_diagnostic", return_value=""),
                patch("mcp_client.scope_rea_tools_for_round", side_effect=lambda schemas, *_args: schemas),
                patch("mcp_client.MCP_MANAGER.call_with_content", side_effect=[
                    (False, schema_error, ()), (False, schema_error, ()),
                ]) as call,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Analysiere sample.dll."}],
                    "Analysiere sample.dll.", persist=False,
                )]

        self.assertGreaterEqual(
            len(model.calls), 3,
            [(event.get("type"), event.get("text")) for event in events],
        )
        offered = {
            schema["function"]["name"]
            for schema in model.calls[2].get("tools") or []
        }
        self.assertNotIn("mcp__rea__inspect_analysis_view", offered)
        self.assertEqual(call.call_count, 2)
        self.assertTrue(any(event.get("type") == "note" and "deaktiviert" in str(event.get("text") or "").casefold() for event in events))

    async def test_denied_write_approval_stops_without_retrying_or_calling_model_again(self):
        class _WriteModel:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **_kwargs):
                self.calls += 1
                yield {
                    "kind": "tool", "id": "write-1", "name": "write_file",
                    "arguments": {"path": "report.md", "content": "report"},
                }
                return

        with tempfile.TemporaryDirectory() as temp:
            model = _WriteModel()
            agent = Agent(
                model, Workspace(temp), "test", reflections=False,
                think=False, no_knowledge=True,
            )
            task = "Analyze version.dll and save report.md with the findings."
            with (
                patch("lab_approval.APPROVALS.request", return_value=False),
                patch("agent.run_tool") as execute,
            ):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]
            self.assertFalse((Path(temp) / "report.md").exists())

        finals = [event for event in events if event.get("type") == "final"]
        self.assertEqual(model.calls, 1)
        self.assertFalse(execute.called)
        self.assertTrue(finals)
        self.assertIn("Freigabe", finals[-1]["text"])

    async def test_readonly_analysis_finishes_completed_without_open_gap(self):
        task = (
            "joa also ich hab da so'n prozess im kopf, glaub die nummer war "
            f"{os.getpid()} oder so, check mal kurz was da fuer dlls drin haengen"
        )
        with tempfile.TemporaryDirectory() as temp, \
                patch("lab_approval.APPROVALS.request", return_value=True):
            agent = Agent(
                _ReadOnlyModel(), Workspace(temp), "test",
                reflections=False, think=False,
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]
        finals = [event for event in events if event.get("type") == "final"]
        self.assertTrue(finals)
        self.assertEqual(finals[-1]["run_phase"], "completed")
        self.assertIn("runtime_analyze", finals[-1]["tools_used"])
        self.assertFalse(finals[-1]["mutated"])
        self.assertFalse(any(
            "Aufgabe bleibt offen" in str(event.get("text", ""))
            for event in events
        ))

    async def test_binary_understanding_task_stays_open_without_function_evidence(self):
        class _AnalysisModel:
            async def stream_chat(self, **kwargs):
                yield {"kind": "content", "text": "Analyse abgeschlossen."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = (
            "Du musst daran arbeiten die wldp.dll 100% zu verstehen. "
            "Jede Funktion, den kompletten Codeaufbau etc."
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                _AnalysisModel(), Workspace(temp), "test",
                reflections=False, think=False,
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

        finals = [event for event in events if event.get("type") == "final"]
        self.assertTrue(finals)
        self.assertNotEqual(finals[-1]["run_phase"], "completed")
        self.assertGreater(finals[-1]["gaps"], 0)
        self.assertIn("Funktions-/Pseudocode-Auszug fehlt", finals[-1]["text"])

    async def test_unperformed_explicit_decompilation_stays_open(self):
        class _AnswerOnlyModel:
            async def stream_chat(self, **kwargs):
                yield {"kind": "content", "text": "Pseudocode ist fertig."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = (
            "Read-only: decompile sample.dll and show pseudocode for a function. "
            "Do not modify files."
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                _AnswerOnlyModel(), Workspace(temp), "test",
                reflections=False, think=False, no_knowledge=True,
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

        finals = [event for event in events if event.get("type") == "final"]
        self.assertTrue(finals)
        self.assertGreater(finals[-1]["gaps"], 0)
        self.assertNotEqual(finals[-1]["run_phase"], "completed")
        self.assertIn("Dekompilierung bleibt unbelegt", finals[-1]["text"])

    async def test_reflection_cannot_mark_an_incomplete_analysis_announcement_done(self):
        class _IncompleteThenDoneModel:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **_kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"kind": "content", "text": (
                        "[Unvollstaendige Arbeitsankuendigung - kein Ergebnis bestaetigt] "
                        "Ich brauche noch die vollständigen Importtabellen, um die Analyse "
                        "abzuschließen."
                    )}
                else:
                    yield {"kind": "content", "text": "DONE"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Read-only: analyze sample.dll and report the findings."
        with tempfile.TemporaryDirectory() as temp:
            model = _IncompleteThenDoneModel()
            agent = Agent(
                model, Workspace(temp), "test", reflections=True,
                think=False, no_knowledge=True,
            )
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]

        finals = [event for event in events if event.get("type") == "final"]
        self.assertTrue(finals)
        self.assertGreater(finals[-1]["gaps"], 0)
        self.assertNotEqual(finals[-1]["run_phase"], "completed")
        self.assertIn("Unvollstaendige Arbeitsankuendigung", finals[-1]["text"])


class ReaEventStreamHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_has_stream_id_and_resets_a_stale_cursor(self):
        from runtime_analysis import OBSERVATIONS

        response = await server.rea_events(
            request=None, since=999, last_event_id=None, stream_id="alter-stream",
        )
        self.assertEqual(response.media_type, "text/event-stream")
        iterator = response.body_iterator.__aiter__()
        try:
            chunk = await anext(iterator)
            frame = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
            self.assertIn("id: 0", frame)
            line = next(line for line in frame.splitlines() if line.startswith("data: "))
            snapshot = json.loads(line[6:])
            self.assertEqual(snapshot["event"], "snapshot")
            self.assertEqual(snapshot["stream_id"], OBSERVATIONS.stream_id)
            self.assertEqual(snapshot["since"], 0)
        finally:
            close = getattr(iterator, "aclose", None)
            if close is not None:
                await close()

    def test_emitted_events_carry_the_stream_id(self):
        from runtime_analysis import _ObservationLedger

        ledger = _ObservationLedger()
        ledger.emit("qa-stream-id", note="marker")
        rows = ledger.events(0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["stream_id"], ledger.stream_id)
        self.assertNotEqual(_ObservationLedger().stream_id, ledger.stream_id)


if __name__ == "__main__":
    unittest.main()
