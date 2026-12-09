import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from binary_analysis import analyze_binary_file
from tools import TOOL_SCHEMAS, Workspace, run_tool


class BinaryAnalysisTests(unittest.TestCase):
    def test_static_export_analysis_with_evidence_request_is_not_a_file_write(self):
        from agent import _requires_file_change

        task = (
            "Analysiere die signierte Windows-Systemdatei C:\\Windows\\System32\\version.dll "
            "ausschließlich statisch. Ermittle den PE-Export VerQueryValueA anhand der "
            "Parserdaten, dekompiliere genau diese Funktion mit Ghidra und lies danach ihren "
            "konkreten Pseudocode. Belege Aussagen zu Export-Weiterleitungen und Rekursion "
            "aus den Toolausgaben. Antworte knapp mit Toolnamen, Pseudocode und offenen Unsicherheiten."
        )

        self.assertFalse(_requires_file_change(task))

    def test_pe_export_forwarder_claim_must_match_parsed_forwarder_field(self):
        from agent import _pe_export_claim_gaps

        evidence = {
            "success": True,
            "action": "lief_pefile",
            "pefile": {"exports": [
                {"name": "VerQueryValueA", "forwarder": None},
                {"name": "VerQueryValueW", "forwarder": None},
                {"name": "VerLanguageNameA", "forwarder": "KERNEL32.VerLanguageNameA"},
            ]},
        }
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps(evidence),
        }]

        contradicted = _pe_export_claim_gaps(
            "VerQueryValueA ist ein Forwarder zu KERNEL32.", messages,
        )
        supported = _pe_export_claim_gaps(
            "VerLanguageNameA wird an KERNEL32 weitergeleitet.", messages,
        )
        module_only_target = _pe_export_claim_gaps(
            "VerLanguageNameA ist ein Forwarder zu KERNEL32.", messages,
        )
        wrong_module = _pe_export_claim_gaps(
            "VerLanguageNameA ist ein Forwarder zu USER32.", messages,
        )
        supported_negative = _pe_export_claim_gaps(
            "VerQueryValueA ist kein Forwarder.", messages,
        )
        parser_null = _pe_export_claim_gaps(
            "VerQueryValueW (Ordinal 17) auch mit forwarder: null.",
            messages,
        )
        parser_null_equals = _pe_export_claim_gaps(
            "VerQueryValueW (Ordinal 17, forwarder=null). Keine Forwarder.",
            messages,
        )

        self.assertEqual(len(contradicted), 1)
        self.assertIn("forwarder: null", contradicted[0])
        self.assertEqual(supported, [])
        self.assertEqual(module_only_target, [])
        self.assertEqual(len(wrong_module), 1)
        self.assertEqual(supported_negative, [])
        self.assertEqual(parser_null, [])
        self.assertEqual(parser_null_equals, [])

    def test_ghidra_thunk_pseudocode_cannot_be_claimed_as_real_recursion(self):
        from agent import _ghidra_thunk_claim_gaps, _sanitize_ghidra_thunk_recursion_claims

        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_read", "name": "VerQueryValueA",
                "is_thunk": True, "thunk_target": "VerQueryValueA",
                "decompiled": "return VerQueryValueA();",
            }),
        }]
        unsupported = _ghidra_thunk_claim_gaps(
            "VerQueryValueA enthält echte Rekursion, typisch für die Version-API.", messages,
        )
        qualified = _ghidra_thunk_claim_gaps(
            "Ghidra markiert VerQueryValueA als Thunk; die scheinbare Rekursion belegt keine Funktionalität.",
            messages,
        )
        sanitized = _sanitize_ghidra_thunk_recursion_claims(
            "VerQueryValueA zeigt eine triviale Rekursion.\n\n"
            "```c\nreturn VerQueryValueA();\n```", messages,
        )

        self.assertEqual(len(unsupported), 1)
        self.assertIn("Ghidra-Thunk", unsupported[0])
        self.assertEqual(qualified, [])
        self.assertNotIn("triviale Rekursion", sanitized)
        self.assertIn("nicht als echte Rekursion belegt", sanitized)
        self.assertEqual(_ghidra_thunk_claim_gaps(sanitized, messages), [])

    def test_requested_export_name_is_resolved_from_tool_evidence_not_guessing(self):
        from agent import _requested_pe_export_name

        evidence = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "lief_pefile",
                "pefile": {"exports": [
                    {"name": "VerQueryValueA", "ordinal": 16},
                    {"name": "VerQueryValueW", "ordinal": 17},
                ]},
            }),
        }]

        self.assertEqual(
            _requested_pe_export_name("Read VerQueryValueA pseudocode", evidence),
            "VerQueryValueA",
        )
        self.assertIsNone(_requested_pe_export_name("Read unknown_function", evidence))

    def test_missing_evidence_request_is_treated_as_unfinished_work(self):
        from agent import _has_unfulfilled_read_announcement

        answer = (
            "[Unvollständige Arbeitsankündigung - kein Ergebnis bestätigt] "
            "Die Binärausgabe wurde unterbrochen. Ich brauche die vollständigen "
            "Importtabellen und Sections, um zu prüfen, ob die Datei die API aufruft."
        )

        self.assertTrue(_has_unfulfilled_read_announcement(answer))

    def test_final_that_admits_missing_function_details_stays_pending(self):
        from agent import _assistant_indicates_pending

        answer = (
            "Die Analyse deckt nur die Prozedur-Liste ab; "
            "dekompilierten Quellcode und Funktionsdetails fehlen. "
            "Keine Artefakte wurden erstellt."
        )

        self.assertTrue(_assistant_indicates_pending(answer))

    def test_bare_continue_resumes_task_after_incomplete_analysis_answer(self):
        from agent import resolve_task

        task = "Analysiere jede Funktion der Datei und erkläre, was sie tut."
        answer = (
            "Die Analyse deckt nur die Prozedur-Liste ab; "
            "dekompilierten Quellcode und Funktionsdetails fehlen."
        )
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": answer},
            {"role": "user", "content": "weiter"},
        ]

        resolved = resolve_task(messages, "weiter")

        self.assertIn(task, resolved)
        self.assertIn("Fortsetzung", resolved)

    def test_goal_slash_command_keeps_autonomous_budget_when_resumed(self):
        from agent import _max_tool_rounds, is_autonomous_goal, resolve_task

        goal_command = "/goal Analysiere jede Funktion der Datei und erkläre sie vollständig."
        messages = [
            {"role": "user", "content": goal_command},
            {"role": "assistant", "content": (
                "Die Analyse deckt nur die Prozedur-Liste ab; "
                "Funktionsdetails fehlen."
            )},
            {"role": "user", "content": "weiter"},
        ]

        resumed = resolve_task(messages, "weiter")

        self.assertTrue(is_autonomous_goal(resumed))
        self.assertGreaterEqual(_max_tool_rounds(resumed), 48)

    def test_every_function_analysis_requires_function_level_evidence(self):
        from agent import _requested_decompilation_gaps

        task = "Analysiere jede Funktion der Datei und erkläre, was sie tut."
        inventory_only = [{
            "role": "tool", "name": "mcp__rea__list_procedures",
            "content": json.dumps({"normalized_result": {"items": [{"name": "f"}]}}),
        }]

        inventory_gaps = _requested_decompilation_gaps(task, inventory_only)
        self.assertEqual(len(inventory_gaps), 3)
        self.assertTrue(any("Funktionsinventar fehlt" in gap for gap in inventory_gaps))

    def test_200_of_2556_is_a_deterministic_open_coverage_gap(self):
        from agent import _requested_decompilation_gaps

        task = "Analysiere alle Funktionen dieser Datei vollständig."
        payload = {
            "success": True, "action": "ghidra_decompile",
            "decompile": {
                "total_functions": 2556, "covered_functions": 200,
                "next_offset": 200, "has_more": True,
                "coverage_complete": False,
                "functions": [{"name": f"FUN_{index:04X}"} for index in range(200)],
            },
        }

        gaps = _requested_decompilation_gaps(task, [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps(payload),
        }])

        self.assertTrue(any("200 von 2556" in gap for gap in gaps), gaps)

    def test_every_function_analysis_requires_coverage_for_each_inventoried_function(self):
        from agent import _requested_decompilation_gaps

        task = "Analysiere jede einzelne Funktion der Datei und erkläre, was sie tut."
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "decompile": {
                    "coverage_complete": True, "total_functions": 3,
                    "functions": [{"name": name} for name in ("alpha", "beta", "gamma")],
                },
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_read", "name": "alpha",
                "decompiled": "int alpha(void) { return 1; }", "more": False,
            }),
        }]

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertTrue(any("beta" in gap and "gamma" in gap for gap in gaps), gaps)

    def test_every_function_analysis_accepts_full_inventory_coverage(self):
        from agent import _requested_decompilation_gaps

        task = "Analysiere jede einzelne Funktion der Datei und erkläre, was sie tut."
        names = ("alpha", "beta", "gamma")
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "decompile": {
                    "coverage_complete": True, "total_functions": len(names),
                    "functions": [{"name": name} for name in names],
                },
            }),
        }]
        messages.extend({
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_read", "name": name,
                "decompiled": f"int {name}(void) {{ return 1; }}", "more": False,
            }),
        } for name in names)

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertFalse(any("Funktionsabdeckung" in gap for gap in gaps), gaps)

    def test_managed_every_function_requires_each_token_output_to_be_read(self):
        from agent import _requested_decompilation_gaps

        task = "Analysiere alle Funktionen der DLL und erkläre jede einzelne."
        methods = ["0x06000001", "0x06000002"]
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "dnlib_asmresolver",
                "methods_total": 2,
                "methods": [{"metadata_token": token} for token in methods],
            }),
        }]
        for index, token in enumerate(methods, start=1):
            member_file = rf"C:\analysis\member-{index}.cs"
            messages.append({
                "role": "tool", "name": "reverse_toolkit",
                "content": json.dumps({
                    "success": True, "action": "ilspycmd", "member_token": token,
                    "member_file": member_file, "decompilation_status": "completed",
                }),
            })
            if index == 1:
                call_id = f"read-{index}"
                messages.extend([
                    {"role": "assistant", "tool_calls": [{
                        "id": call_id,
                        "function": {"name": "read_file", "arguments": json.dumps({"path": member_file})},
                    }]},
                    {"role": "tool", "name": "read_file", "tool_call_id": call_id,
                     "content": f"--- {member_file} | Zeilen 1-2 von 2 ---\nclass C {{ }}"},
                ])

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertTrue(any("Funktionsabdeckung offen" in gap and "0x06000002" in gap
                            for gap in gaps), gaps)

    def test_all_managed_methods_are_recognized_as_exhaustive_analysis(self):
        from agent import _asks_all_functions, _max_reflection_repairs, _requested_decompilation_gaps

        task = "Analysiere alle Methoden dieser DLL und erkläre jede einzelne."

        self.assertTrue(_asks_all_functions(task))
        self.assertGreaterEqual(_max_reflection_repairs(task), 4096)
        self.assertTrue(any("Dekompilierung" in gap
                            for gap in _requested_decompilation_gaps(task, [])))

    def test_analyze_binarycode_defaults_to_exhaustive_function_review(self):
        from agent import (
            _asks_all_functions, _max_reflection_repairs,
            _requested_decompilation_gaps,
        )

        task = r"Analysiere den binarycode von C:\sample\sample.dll"

        self.assertTrue(_asks_all_functions(task))
        self.assertGreaterEqual(_max_reflection_repairs(task), 4096)
        gaps = _requested_decompilation_gaps(task, [{
            "role": "tool", "name": "analyze_binary",
            "content": "Datei: sample.dll\nFormat-Signatur: Windows PE/COFF candidate\n",
        }])
        self.assertTrue(any("Funktionsinventar fehlt" in gap for gap in gaps), gaps)

    def test_ilspy_output_for_another_managed_method_does_not_satisfy_targeted_request(self):
        from agent import _requested_decompilation_gaps

        target = r"C:\sample\managed.dll"
        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "dnlib_asmresolver", "path": target,
                "methods_total": 2,
                "methods": [
                    {"name": "Important", "signature": "C::Important()", "metadata_token": "0x06000001"},
                    {"name": "Other", "signature": "C::Other()", "metadata_token": "0x06000002"},
                ],
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ilspycmd", "path": target,
                "member_token": "0x06000002", "member_file": r"C:\analysis\Other.cs",
                "decompilation_status": "completed", "source": "class C { void Other() {} }",
            }),
        }]

        gaps = _requested_decompilation_gaps(
            f"Dekompiliere die Methode Important aus {target} und zeige ihren Code.", messages,
        )

        self.assertTrue(any("Funktions-/Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_every_function_recovery_selects_next_unread_function(self):
        from agent import _decompilation_recovery_prompt

        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "project_dir": r"C:\temp\ghidra-project",
                "decompile": {
                    "coverage_complete": True, "total_functions": 3,
                    "functions": [{"name": name} for name in ("alpha", "beta", "gamma")],
                },
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_read", "name": "alpha",
                "decompiled": "int alpha(void) { return 1; }", "more": False,
            }),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere jede Funktion in version.dll", messages,
            ["Funktionsabdeckung offen: 1 von 3. Noch auswerten: beta, gamma."],
        )

        self.assertIn('function="beta"', prompt)

    def test_all_function_requests_get_enough_autonomous_rounds(self):
        from agent import _max_reflection_repairs, _max_tool_rounds

        task = "Analysiere alle Funktionen der Datei und erkläre sie vollständig."

        self.assertGreaterEqual(_max_tool_rounds(task), 128)
        self.assertGreaterEqual(_max_reflection_repairs(task), 128)
        goal_task = (
            "SLASH-BEFEHL /goal (builtin)\n\n"
            "Nutzerargumente fuer diesen Slash-Befehl:\n" + task
        )
        self.assertGreaterEqual(_max_tool_rounds(goal_task), 4096)

    def test_all_function_review_uses_output_bounded_batches_after_full_sweep(self):
        from agent import _decompilation_recovery_prompt

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "project_dir": r"C:\temp\ghidra-project",
                "output_file": output_file,
                "decompile": {
                    "total_functions": 2556, "covered_functions": 2556,
                    "coverage_complete": True, "has_more": False,
                    "functions": [{"name": "FUN_1"}],
                },
            }),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen der version.dll", messages,
            ["Funktionsabdeckung offen"],
        )

        self.assertIn("read_json", prompt)
        self.assertIn("offset=0", prompt)
        self.assertIn("limit=100", prompt)
        self.assertIn("string_limit=6000", prompt)
        self.assertIn("FUNCTION_ANALYSIS.md", prompt)
        self.assertIn("ACTIVE_TASK.md", prompt)

    def test_all_function_review_uses_next_json_cursor_instead_of_restarting(self):
        from agent import _decompilation_recovery_prompt, _function_analysis_workspace_path

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        decompile = {
            "success": True, "action": "ghidra_decompile",
            "path": r"C:\Windows\System32\version.dll",
            "project_dir": r"C:\temp\ghidra-project", "output_file": output_file,
            "decompile": {"total_functions": 5, "covered_functions": 5,
                          "coverage_complete": True, "functions": []},
        }
        report_path = _function_analysis_workspace_path(decompile)
        messages = [{"role": "tool", "name": "reverse_toolkit",
                     "content": json.dumps(decompile)}, {
            "role": "assistant", "tool_calls": [{
                "id": "json-page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 4, "fields": ["name", "decompiled"], "string_limit": 1400,
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "json-page",
            "content": json.dumps({"success": True, "path": output_file,
                                   "array_path": "functions", "total_count": 5,
                                   "offset": 0, "returned_count": 4,
                                   "next_offset": 4, "more": True,
                                   "items": [{"name": f"f{n}", "decompiled": "int f(){return 1;}"}
                                             for n in range(4)]}),
        }]
        review_content = "\n\n".join(
            f"### Function: f{index}\nAddress: 0x{index * 16:x}\nStatus: analyzed\n"
            "Purpose: Returns one.\nInputs/outputs: no inputs; returns 1.\n"
            "Side effects: none observed.\nUncertainty: low.\n"
            f"Evidence: decompile.json functions[{index}]."
            for index in range(4)
        )
        messages.extend([{
            "role": "assistant", "tool_calls": [{
                "id": "journal", "function": {"name": "append_file", "arguments": json.dumps({
                    "path": report_path, "content": review_content,
                })},
            }],
        }, {
            "role": "tool", "name": "append_file", "tool_call_id": "journal",
            "content": "Angehaengt: FUNCTION_ANALYSIS.md (+900 Zeichen)",
        }])

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen der version.dll", messages,
            ["Funktionsabdeckung offen: 4 von 5; noch 1 Funktion"],
        )

        self.assertIn("offset=4", prompt)
        self.assertNotIn("offset=0", prompt)

    def test_all_function_review_recovers_when_json_page_contains_metadata_only(self):
        from agent import _decompilation_recovery_prompt

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "project_dir": r"C:\temp\ghidra-project", "output_file": output_file,
                "decompile": {"total_functions": 3, "covered_functions": 3,
                              "coverage_complete": True,
                              "functions": [{"name": name} for name in ("alpha", "beta", "gamma")]},
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "metadata-page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0, "limit": 2,
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "metadata-page",
            "content": json.dumps({
                "success": True, "path": output_file, "array_path": "functions",
                "total_count": 3, "offset": 0, "returned_count": 2,
                "next_offset": 2, "more": True,
                "items": [{"name": "alpha", "entry": "0x1000", "sig": "void alpha()"},
                          {"name": "beta", "entry": "0x1010", "sig": "void beta()"}],
            }),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen der version.dll und erkläre sie.", messages,
            ["Semantische Funktionsauswertung offen: 3 von 3."],
        )

        self.assertIn("nur Metadaten", prompt)
        self.assertIn("offset=0", prompt)
        self.assertIn("fields=[`name`,`entry`,`sig`,`decompile_status`,`decompiled`]", prompt)
        self.assertIn("nicht mit offset=offset+angefragtes_limit fortsetzen", prompt)

    def test_all_function_review_requires_semantic_journal_before_advancing_page(self):
        from agent import _decompilation_recovery_prompt

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "project_dir": r"C:\temp\ghidra-project", "output_file": output_file,
                "decompile": {"total_functions": 2, "covered_functions": 2,
                              "coverage_complete": True, "has_more": False,
                              "functions": [{"name": "alpha"}, {"name": "beta"}]},
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 2, "fields": ["name", "entry", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "page",
            "content": json.dumps({
                "success": True, "path": output_file, "array_path": "functions",
                "total_count": 2, "offset": 0, "next_offset": 2, "more": False,
                "items": [
                    {"name": "alpha", "entry": "0x1000", "decompile_status": "decompiled",
                     "decompiled": "int alpha(){return 1;}"},
                    {"name": "beta", "entry": "0x1010", "decompile_status": "decompiled",
                     "decompiled": "int beta(){return 2;}"},
                ],
            }),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen der version.dll",
            messages,
            ["Semantische Funktionsauswertung offen: 0 von 2; alpha, beta."],
        )

        self.assertIn("append_file", prompt)
        self.assertIn("FUNCTION_ANALYSIS.md", prompt)
        self.assertIn("Function: alpha", prompt)
        self.assertIn("Function: beta", prompt)
        self.assertIn("Evidence:", prompt)

    def test_saved_function_journal_does_not_replace_compacted_code_read_evidence(self):
        from agent import (
            _function_analysis_workspace_path,
            _requested_decompilation_gaps,
        )

        with tempfile.TemporaryDirectory() as temp:
            target = r"C:\Windows\System32\version.dll"
            digest = "a" * 64
            output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
            decompile = {
                "success": True, "action": "ghidra_decompile", "path": target,
                "target_sha256": digest, "project_dir": r"C:\temp\ghidra-project",
                "output_file": output_file,
                "decompile": {
                    "total_functions": 2, "covered_functions": 2,
                    "coverage_complete": True,
                    "functions": [{"name": "alpha"}, {"name": "beta"}],
                },
            }
            report_path = Path(temp) / _function_analysis_workspace_path(decompile)
            report_path.parent.mkdir(parents=True)
            report_path.write_text("\n\n".join(
                f"### Function: {name}\nAddress: 0x{index * 16:x}\nStatus: analyzed\n"
                f"Purpose: {name} validates a value.\nInputs/outputs: accepts one value; returns a status.\n"
                "Side effects: none observed.\nUncertainty: low.\n"
                f"Evidence: decompile.json functions[{index}]."
                for index, name in enumerate(("alpha", "beta"))
            ), encoding="utf-8")
            messages = [{"role": "tool", "name": "reverse_toolkit",
                         "content": json.dumps(decompile)}]

            gaps = _requested_decompilation_gaps(
                "Analysiere alle Funktionen der version.dll und erkläre sie.",
                messages, workspace_root=temp,
            )

        self.assertTrue(any("Funktionsabdeckung offen" in gap for gap in gaps), gaps)
        self.assertTrue(any("Funktions-/Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_decompilation_recovery_resumes_after_saved_function_journal_prefix(self):
        from agent import (
            _decompilation_recovery_prompt,
            _function_analysis_workspace_path,
        )

        with tempfile.TemporaryDirectory() as temp:
            decompile = {
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "target_sha256": "b" * 64,
                "project_dir": r"C:\temp\ghidra-project",
                "output_file": r"C:\temp\ghidra-project\decompiled\decompile.json",
                "decompile": {
                    "total_functions": 3, "covered_functions": 3,
                    "coverage_complete": True,
                    "functions": [{"name": "alpha"}, {"name": "beta"},
                                  {"name": "gamma"}],
                },
            }
            report_path = Path(temp) / _function_analysis_workspace_path(decompile)
            report_path.parent.mkdir(parents=True)
            report_path.write_text("\n\n".join(
                f"### Function: {name}\nAddress: 0x{index * 16:x}\nStatus: analyzed\n"
                f"Purpose: {name} validates a value.\nInputs/outputs: accepts one value; returns a status.\n"
                "Side effects: none observed.\nUncertainty: low.\n"
                f"Evidence: decompile.json functions[{index}]."
                for index, name in enumerate(("alpha", "beta"))
            ), encoding="utf-8")
            prompt = _decompilation_recovery_prompt(
                "Analysiere alle Funktionen der version.dll und erkläre sie.",
                [{"role": "tool", "name": "reverse_toolkit",
                  "content": json.dumps(decompile)},
                 {"role": "tool", "name": "reverse_toolkit",
                  "content": json.dumps({
                      "success": True, "action": "ghidra_read", "name": "alpha",
                      "target_sha256": "d" * 64, "decompiled": "return unrelated;",
                      "more": False,
                  })}],
                ["Funktionsabdeckung offen"], workspace_root=temp,
            )

        self.assertIn("offset=2", prompt)
        self.assertNotIn("offset=0", prompt)

    def test_unresolved_saved_functions_do_not_restart_ghidra_read_loop(self):
        from agent import (
            _decompilation_recovery_prompt,
            _function_analysis_workspace_path,
        )

        with tempfile.TemporaryDirectory() as temp:
            decompile = {
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "target_sha256": "c" * 64,
                "project_dir": r"C:\temp\ghidra-project",
                "output_file": r"C:\temp\ghidra-project\decompiled\decompile.json",
                "decompile": {
                    "total_functions": 2, "covered_functions": 2,
                    "coverage_complete": True,
                    "functions": [{"name": "alpha"}, {"name": "beta"}],
                },
            }
            report_path = Path(temp) / _function_analysis_workspace_path(decompile)
            report_path.parent.mkdir(parents=True)
            report_path.write_text(
                "### Function: alpha\nAddress: 0x1000\nStatus: unresolved\n"
                "Purpose: Decompiled body was read but its role remains unclear.\n"
                "Inputs/outputs: one pointer parameter; return value is unclear.\n"
                "Side effects: none observed.\nUncertainty: high.\n"
                "Evidence: Ghidra functions[0], ghidra_read alpha.\n\n"
                "### Function: beta\nAddress: 0x1010\nStatus: analyzed\n"
                "Purpose: Returns a fixed status.\nInputs/outputs: no inputs; returns a status.\n"
                "Side effects: none observed.\nUncertainty: low.\n"
                "Evidence: Ghidra functions[1], ghidra_read beta.", encoding="utf-8",
            )
            prompt = _decompilation_recovery_prompt(
                "Analysiere alle Funktionen der version.dll und erkläre sie.",
                [{"role": "tool", "name": "reverse_toolkit",
                  "content": json.dumps(decompile)}],
                ["Semantisch ungelöste Funktionen: 1; alpha."],
                workspace_root=temp,
            )
            read_call = {
                "id": "read-alpha",
                "function": {"name": "read_json", "arguments": json.dumps({
                    "path": decompile["output_file"], "array_path": "functions",
                    "offset": 0, "limit": 1, "fields": ["name", "decompiled"],
                })},
            }
            next_prompt = _decompilation_recovery_prompt(
                "Analysiere alle Funktionen der version.dll und erkläre sie.",
                [{"role": "tool", "name": "reverse_toolkit",
                  "content": json.dumps(decompile)},
                 {"role": "assistant", "tool_calls": [read_call]},
                 {"role": "tool", "name": "read_json", "tool_call_id": "read-alpha",
                  "content": json.dumps({"items": [{
                      "name": "alpha", "decompiled": "return status;",
                  }], "next_offset": 1})}],
                ["Semantisch ungelöste Funktionen: 1; alpha."],
                workspace_root=temp,
            )
            unrelated_alternative = {
                "id": "rizin-beta",
                "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "rizin_decompile", "path": decompile["path"],
                    "function": "beta",
                })},
            }
            after_unrelated = _decompilation_recovery_prompt(
                "Analysiere alle Funktionen der version.dll und erkläre sie.",
                [{"role": "tool", "name": "reverse_toolkit",
                  "content": json.dumps(decompile)},
                 {"role": "assistant", "tool_calls": [read_call]},
                 {"role": "tool", "name": "read_json", "tool_call_id": "read-alpha",
                  "content": json.dumps({"items": [{
                      "name": "alpha", "decompiled": "return status;",
                  }], "next_offset": 1})},
                 {"role": "assistant", "tool_calls": [unrelated_alternative]},
                 {"role": "tool", "name": "reverse_toolkit", "tool_call_id": "rizin-beta",
                  "content": json.dumps({"success": True, "action": "rizin_decompile",
                                         "function": "beta", "decompiled": "return 0;"})}],
                ["Semantisch ungelöste Funktionen: 1; alpha."],
                workspace_root=temp,
            )
            matching_alternative = {
                "id": "rizin-alpha",
                "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "rizin_decompile", "path": decompile["path"],
                    "function": "alpha",
                })},
            }
            after_matching = _decompilation_recovery_prompt(
                "Analysiere alle Funktionen der version.dll und erkläre sie.",
                [{"role": "tool", "name": "reverse_toolkit",
                  "content": json.dumps(decompile)},
                 {"role": "assistant", "tool_calls": [read_call]},
                 {"role": "tool", "name": "read_json", "tool_call_id": "read-alpha",
                  "content": json.dumps({"items": [{
                      "name": "alpha", "decompiled": "return status;",
                  }], "next_offset": 1})},
                 {"role": "assistant", "tool_calls": [matching_alternative]},
                 {"role": "tool", "name": "reverse_toolkit", "tool_call_id": "rizin-alpha",
                  "content": json.dumps({"success": True, "action": "rizin_decompile",
                                         "function": "alpha", "decompiled": "return status;"})}],
                ["Semantisch ungelöste Funktionen: 1; alpha."],
                workspace_root=temp,
            )

        self.assertIn("alpha", prompt)
        self.assertIn("read_json", prompt)
        self.assertIn("offset=0", prompt)
        self.assertNotIn("action=`ghidra_read`", prompt)
        self.assertIn("rizin_decompile", next_prompt)
        self.assertIn("function=\"alpha\"", next_prompt)
        self.assertIn("rizin_decompile", after_unrelated)
        self.assertIn("function=\"alpha\"", after_unrelated)
        self.assertIn("UNRESOLVED FUNCTION SYNTHESIS", after_matching)
        self.assertNotIn("action=`rizin_decompile`", after_matching)

    def test_completed_long_function_read_does_not_repeat_the_same_truncation_repair(self):
        from agent import _decompilation_recovery_prompt

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "project_dir": r"C:\temp\ghidra-project", "output_file": output_file,
                "decompile": {"total_functions": 1, "covered_functions": 1,
                              "coverage_complete": True, "has_more": False,
                              "functions": [{"name": "large"}]},
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 1, "fields": ["name", "entry", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "page",
            "content": json.dumps({
                "success": True, "path": output_file, "array_path": "functions",
                "total_count": 1, "offset": 0, "next_offset": 1, "more": False,
                "items": [{"name": "large", "entry": "0x1000",
                           "decompile_status": "decompiled", "decompiled": "partial",
                           "_truncated_fields": {"decompiled": 25000}}],
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({"success": True, "action": "ghidra_read",
                                   "name": "large", "decompiled": "complete pseudocode",
                                   "more": False, "total_chars": 25000,
                                   "next_char_offset": 25000}),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen der version.dll",
            messages,
            ["Semantische Funktionsauswertung offen: 0 von 1; large."],
        )

        self.assertNotIn("INTERNAL GHIDRA LONG FUNCTION", prompt)
        self.assertIn("INTERNAL GHIDRA SEMANTIC REVIEW", prompt)

    def test_json_string_pages_complete_long_function_without_switching_to_ghidra_read(self):
        from agent import _decompilation_recovery_prompt

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"C:\Windows\System32\version.dll",
                "project_dir": r"C:\temp\ghidra-project", "output_file": output_file,
                "decompile": {"total_functions": 1, "covered_functions": 1,
                              "coverage_complete": True, "has_more": False,
                              "functions": [{"name": "large"}]},
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "inventory-page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 1, "fields": ["name", "entry", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "inventory-page",
            "content": json.dumps({
                "success": True, "path": output_file, "array_path": "functions",
                "total_count": 1, "offset": 0, "next_offset": 1, "more": False,
                "items": [{"name": "large", "entry": "0x1000",
                           "decompile_status": "decompiled", "decompiled": "abcde",
                           "_truncated_fields": {"decompiled": 10}}],
            }),
        }]
        for page_index, (start, code, more, next_start) in enumerate((
            (0, "abcde", True, 5), (5, "fghij", False, None),
        )):
            call_id = f"string-page-{page_index}"
            messages.extend(({
                "role": "assistant", "tool_calls": [{
                    "id": call_id, "function": {"name": "read_json", "arguments": json.dumps({
                        "path": output_file, "array_path": "functions.0.decompiled",
                        "string_offset": start, "string_limit": 5,
                    })},
                }],
            }, {
                "role": "tool", "name": "read_json", "tool_call_id": call_id,
                "content": json.dumps({
                    "success": True, "path": output_file,
                    "array_path": "functions.0.decompiled",
                    "json_path": "functions.0.decompiled", "value_type": "string",
                    "total_count": 1, "offset": 0, "returned_count": 1,
                    "next_offset": 1, "more": False, "items": [code],
                    "string_total_chars": 10, "string_offset": start,
                    "next_string_offset": next_start, "string_more": more,
                }),
            }))

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen der version.dll", messages,
            ["Semantische Funktionsauswertung offen: 0 von 1; large."],
        )

        self.assertIn("INTERNAL GHIDRA SEMANTIC REVIEW", prompt)
        self.assertNotIn("INTERNAL JSON FUNCTION STRING CONTINUATION", prompt)
        self.assertNotIn("INTERNAL GHIDRA LONG FUNCTION", prompt)

    def test_partial_json_string_pages_resume_at_first_uncovered_character(self):
        from agent import _json_string_page_coverage

        output_file = r"C:\temp\decompile.json"
        args = {"path": output_file, "array_path": "functions.2.decompiled", "string_offset": 0}
        messages = [{
            "role": "tool", "name": "read_json", "tool_call_id": "p0",
            "content": json.dumps({
                "success": True, "json_path": args["array_path"],
                "value_type": "string", "items": ["abc"],
                "string_total_chars": 9, "string_offset": 0,
                "next_string_offset": 3, "string_more": True,
            }),
        }]

        coverage = _json_string_page_coverage(
            messages, {"p0": ("read_json", args)}, output_file,
            "functions.2.decompiled", expected_chars=9,
        )

        self.assertFalse(coverage["complete"])
        self.assertEqual(coverage["covered_chars"], 3)
        self.assertEqual(coverage["total_chars"], 9)

    def test_failed_targeted_ghidra_retry_routes_to_a_different_engine(self):
        from agent import _decompilation_recovery_prompt

        target = r"C:\Windows\System32\version.dll"
        project_dir = r"C:\temp\ghidra-project"
        output_file = project_dir + r"\decompiled\decompile.json"
        failed = {
            "success": True, "action": "ghidra_decompile", "path": target,
            "project_dir": project_dir, "output_file": output_file,
            "decompile": {"total_functions": 1, "covered_functions": 1,
                          "coverage_complete": False, "has_more": False,
                          "failed_functions": ["FUN_bad"],
                          "functions": [{"name": "FUN_bad", "decompile_status": "failed"}]},
        }
        messages = [{
            "role": "assistant", "tool_calls": [{
                "id": "sweep", "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "ghidra_decompile", "path": target, "limit": 5000,
                })},
            }],
        }, {
            "role": "tool", "name": "reverse_toolkit", "tool_call_id": "sweep",
            "content": json.dumps(failed),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "retry", "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "ghidra_decompile", "path": target, "function": "FUN_bad",
                    "project_dir": project_dir, "limit": 1,
                })},
            }],
        }, {
            "role": "tool", "name": "reverse_toolkit", "tool_call_id": "retry",
            "content": json.dumps(failed),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere jede Funktion der version.dll", messages,
            ["Funktionsabdeckung offen: 0 von 1; FUN_bad."],
        )

        self.assertNotIn("INTERNAL Ghidra FUNCTION RETRY", prompt)
        self.assertIn("rizin_decompile", prompt)

    def test_failed_alternative_engine_is_not_repeated(self):
        from agent import _decompilation_recovery_prompt

        target = r"C:\Windows\System32\version.dll"
        project_dir = r"C:\temp\ghidra-project"
        failed = {
            "success": True, "action": "ghidra_decompile", "path": target,
            "project_dir": project_dir, "output_file": project_dir + r"\decompiled\decompile.json",
            "decompile": {"total_functions": 1, "covered_functions": 1,
                          "coverage_complete": False, "has_more": False,
                          "failed_functions": ["FUN_bad"],
                          "functions": [{"name": "FUN_bad", "decompile_status": "failed"}]},
        }
        messages = [{
            "role": "assistant", "tool_calls": [{
                "id": "sweep", "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "ghidra_decompile", "path": target,
                })},
            }],
        }, {
            "role": "tool", "name": "reverse_toolkit", "tool_call_id": "sweep",
            "content": json.dumps(failed),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "retry", "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "ghidra_decompile", "path": target, "function": "FUN_bad",
                })},
            }],
        }, {
            "role": "tool", "name": "reverse_toolkit", "tool_call_id": "retry",
            "content": json.dumps(failed),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "rizin", "function": {"name": "reverse_toolkit", "arguments": json.dumps({
                    "action": "rizin_decompile", "path": target, "function": "FUN_bad",
                })},
            }],
        }, {
            "role": "tool", "name": "reverse_toolkit", "tool_call_id": "rizin",
            "content": json.dumps({
                "success": False, "action": "rizin_decompile",
                "error": "Rizin ist nicht installiert.",
            }),
        }]

        prompt = _decompilation_recovery_prompt(
            "Analysiere jede Funktion der version.dll", messages,
            ["Funktionsabdeckung offen: 0 von 1; FUN_bad."],
        )

        self.assertIn("radare2_decompile", prompt)
        self.assertNotIn("rizin_decompile", prompt)

    def test_all_function_analysis_exposes_json_and_journal_tools(self):
        from agent import Agent

        tools = {
            item["function"]["name"]
            for item in Agent(None, Workspace("."), "test")._tools_for_task(
                "Analysiere alle Funktionen in C:/temp/sample.dll",
            )
        }

        self.assertTrue({"read_json", "read_file", "append_file", "write_file"}.issubset(tools))

    def test_read_json_pseudocode_pages_count_per_function_and_keep_remaining_gap(self):
        from agent import _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        task = "Analysiere alle Funktionen der version.dll."
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile", "output_file": output_file,
                "decompile": {
                    "total_functions": 3, "covered_functions": 3,
                    "coverage_complete": True, "has_more": False,
                    "functions": [{"name": "alpha"}, {"name": "beta"}, {"name": "gamma"}],
                },
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "page-0", "function": {
                    "name": "read_json", "arguments": json.dumps({
                        "path": output_file, "array_path": "functions", "offset": 0,
                        "limit": 2, "fields": ["name", "entry", "decompile_status", "decompiled"],
                        "string_limit": 1400,
                    }),
                },
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "page-0",
            "content": json.dumps({
                "success": True, "path": output_file, "array_path": "functions",
                "total_count": 3, "offset": 0, "returned_count": 2,
                "next_offset": 2, "more": True,
                "items": [
                    {"name": "alpha", "entry": "0x1000", "decompile_status": "decompiled", "decompiled": "int alpha() { return 1; }"},
                    {"name": "beta", "entry": "0x1010", "decompile_status": "decompiled", "decompiled": "int beta() { return 2; }"},
                ],
            }),
        }]

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertTrue(any("Funktionsabdeckung offen: 2 von 3" in gap and "gamma" in gap
                            for gap in gaps), gaps)

    def test_full_pseudocode_reads_do_not_count_as_semantic_function_reviews(self):
        from agent import _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile", "output_file": output_file,
                "decompile": {
                    "total_functions": 2, "covered_functions": 2,
                    "coverage_complete": True, "has_more": False,
                    "functions": [{"name": "alpha"}, {"name": "beta"}],
                },
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 2, "fields": ["name", "entry", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "page",
            "content": json.dumps({
                "success": True, "path": output_file, "array_path": "functions",
                "total_count": 2, "offset": 0, "next_offset": 2, "more": False,
                "items": [
                    {"name": "alpha", "entry": "0x1000", "decompile_status": "decompiled",
                     "decompiled": "int alpha(){return 1;}"},
                    {"name": "beta", "entry": "0x1010", "decompile_status": "decompiled",
                     "decompiled": "int beta(){return 2;}"},
                ],
            }),
        }]

        gaps = _requested_decompilation_gaps(
            "Analysiere jede Funktion und erkläre sie.", messages,
        )

        self.assertFalse(any("Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)
        self.assertTrue(any("Semantische Funktionsauswertung offen" in gap for gap in gaps), gaps)

    def test_function_analysis_report_requires_each_function_and_all_evidence_fields(self):
        from agent import _function_analysis_workspace_path, _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        functions = [
            {"name": "alpha", "entry": "0x1000", "decompile_status": "decompiled",
             "decompiled": "int alpha(){return 1;}"},
            {"name": "beta", "entry": "0x1010", "decompile_status": "external",
             "decompiled": ""},
        ]
        decompile_payload = {"success": True, "action": "ghidra_decompile",
                             "path": r"C:\Windows\System32\version.dll",
                             "project_dir": r"C:\temp\ghidra-project",
                             "output_file": output_file,
                             "decompile": {"total_functions": 2, "covered_functions": 2,
                                           "coverage_complete": True,
                                           "functions": [{"name": "alpha"}, {"name": "beta"}]}}
        report_path = _function_analysis_workspace_path(decompile_payload)
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps(decompile_payload),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "page", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 2, "fields": ["name", "entry", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "page",
            "content": json.dumps({"success": True, "path": output_file,
                                   "array_path": "functions", "total_count": 2,
                                   "offset": 0, "next_offset": 2, "more": False,
                                   "items": functions}),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "journal", "function": {"name": "append_file", "arguments": json.dumps({
                    "path": report_path,
                    "content": "### Function: alpha\nAddress: 0x1000\nStatus: analyzed\nPurpose: Returns one.\nInputs/outputs: no inputs; returns 1.\nSide effects: none observed.\nUncertainty: low.\nEvidence: read_json functions[0].\n",
                })},
            }],
        }, {
            "role": "tool", "name": "append_file", "tool_call_id": "journal",
            "content": "Angehaengt: FUNCTION_ANALYSIS.md (+150 Zeichen)",
        }]

        gaps = _requested_decompilation_gaps(
            "Analysiere jede Funktion und erkläre sie.", messages,
        )

        semantic_gap = next((gap for gap in gaps
                             if "Semantische Funktionsauswertung offen" in gap), "")
        self.assertIn("beta", semantic_gap)
        self.assertNotIn("alpha", semantic_gap)
        self.assertFalse(any("Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_function_review_for_one_binary_does_not_cover_same_named_function_in_another(self):
        from agent import _function_analysis_workspace_path, _requested_decompilation_gaps

        first = {
            "success": True, "action": "ghidra_decompile",
            "path": r"C:\sample\first.dll", "target_sha256": "a" * 64,
            "project_dir": r"C:\temp\first", "output_file": r"C:\temp\first\decompile.json",
            "decompile": {"total_functions": 1, "covered_functions": 1,
                          "coverage_complete": True, "functions": [{"name": "shared"}]},
        }
        second = {
            "success": True, "action": "ghidra_decompile",
            "path": r"C:\sample\second.dll", "target_sha256": "b" * 64,
            "project_dir": r"C:\temp\second", "output_file": r"C:\temp\second\decompile.json",
            "decompile": {"total_functions": 1, "covered_functions": 1,
                          "coverage_complete": True, "functions": [{"name": "shared"}]},
        }
        report = (
            "### Function: shared\nAddress: 0x1000\nStatus: analyzed\n"
            "Purpose: Returns one.\nInputs/outputs: returns one.\n"
            "Side effects: none observed.\nUncertainty: low.\nEvidence: decompile.json functions[0].\n"
        )
        report_path = _function_analysis_workspace_path(second)
        with tempfile.TemporaryDirectory() as workspace:
            Path(workspace, report_path).parent.mkdir(parents=True)
            Path(workspace, report_path).write_text(report, encoding="utf-8")
            messages = [{
                "role": "tool", "name": "reverse_toolkit", "content": json.dumps(first),
            }, {
                "role": "tool", "name": "reverse_toolkit", "content": json.dumps(second),
            }]

            gaps = _requested_decompilation_gaps(
                "Analysiere jede Funktion und erkläre sie.", messages,
                workspace_root=workspace,
            )

        semantic_gap = next((gap for gap in gaps
                             if "Semantische Funktionsauswertung offen" in gap), "")
        self.assertTrue(semantic_gap, gaps)
        self.assertIn("shared", semantic_gap)
        self.assertIn("2", semantic_gap)

    def test_reading_a_different_function_does_not_satisfy_a_targeted_code_request(self):
        from agent import _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile", "path": r"C:\sample\test.dll",
                "target_sha256": "c" * 64, "output_file": output_file,
                "decompile": {"total_functions": 2, "covered_functions": 2,
                              "coverage_complete": True,
                              "functions": [{"name": "alpha"}, {"name": "beta"}]},
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "read-beta", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 1,
                    "limit": 1, "fields": ["name", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "read-beta",
            "content": json.dumps({"success": True, "path": output_file,
                                   "array_path": "functions", "total_count": 2,
                                   "offset": 1, "next_offset": 2, "more": False,
                                   "items": [{"name": "beta", "decompile_status": "decompiled",
                                              "decompiled": "int beta(void) { return 2; }"}]}),
        }]

        gaps = _requested_decompilation_gaps(
            "Dekompliere Funktion alpha und gib ihren Pseudocode aus.", messages,
        )

        self.assertTrue(any("Funktions-/Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_reading_same_named_function_from_wrong_binary_does_not_satisfy_request(self):
        from agent import _requested_decompilation_gaps

        first_path = r"C:\sample\first.dll"
        first_output = r"C:\temp\first\decompile.json"
        second_output = r"C:\temp\second\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile", "path": first_path,
                "target_sha256": "a" * 64, "output_file": first_output,
                "decompile": {"total_functions": 1, "covered_functions": 1,
                              "coverage_complete": True, "functions": [{"name": "shared"}]},
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile", "path": r"C:\sample\second.dll",
                "target_sha256": "b" * 64, "output_file": second_output,
                "decompile": {"total_functions": 1, "covered_functions": 1,
                              "coverage_complete": True, "functions": [{"name": "shared"}]},
            }),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "read-second", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": second_output, "array_path": "functions", "offset": 0,
                    "limit": 1, "fields": ["name", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "read-second",
            "content": json.dumps({"success": True, "path": second_output,
                                   "array_path": "functions", "total_count": 1,
                                   "offset": 1, "next_offset": 1, "more": False,
                                   "items": [{"name": "shared", "decompile_status": "decompiled",
                                              "decompiled": "int shared(void) { return 2; }"}]}),
        }]

        gaps = _requested_decompilation_gaps(
            f"Dekompliere Funktion shared aus {first_path} und gib ihren Pseudocode aus.",
            messages,
        )

        self.assertTrue(any("Funktions-/Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_journal_claims_do_not_substitute_for_reading_every_function_body(self):
        from agent import _function_analysis_workspace_path, _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        payload = {
            "success": True, "action": "ghidra_decompile", "path": r"C:\sample\test.dll",
            "target_sha256": "d" * 64, "output_file": output_file,
            "decompile": {"total_functions": 2, "covered_functions": 2,
                          "coverage_complete": True,
                          "functions": [{"name": "alpha"}, {"name": "beta"}]},
        }
        report_path = _function_analysis_workspace_path(payload)
        report = "\n".join(
            f"### Function: {name}\nAddress: {address}\nStatus: analyzed\n"
            f"Purpose: Returns {name}.\nInputs/outputs: no inputs; returns a value.\n"
            "Side effects: none observed.\nUncertainty: low.\n"
            f"Evidence: decompile.json functions[{index}]."
            for index, (name, address) in enumerate((("alpha", "0x1000"), ("beta", "0x1010")))
        )
        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps(payload),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "read-alpha", "function": {"name": "read_json", "arguments": json.dumps({
                    "path": output_file, "array_path": "functions", "offset": 0,
                    "limit": 1, "fields": ["name", "decompile_status", "decompiled"],
                })},
            }],
        }, {
            "role": "tool", "name": "read_json", "tool_call_id": "read-alpha",
            "content": json.dumps({"success": True, "path": output_file,
                                   "array_path": "functions", "total_count": 2,
                                   "offset": 0, "next_offset": 1, "more": True,
                                   "items": [{"name": "alpha", "decompile_status": "decompiled",
                                              "decompiled": "int alpha(void) { return 1; }"}]}),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "journal", "function": {"name": "write_file", "arguments": json.dumps({
                    "path": report_path, "content": report,
                })},
            }],
        }, {
            "role": "tool", "name": "write_file", "tool_call_id": "journal",
            "content": "Erstellt: FUNCTION_ANALYSIS.md (800 Bytes, 16 Zeilen)",
        }]

        gaps = _requested_decompilation_gaps(
            "Analysiere jede Funktion und erkläre sie.", messages,
        )

        coverage_gap = next((gap for gap in gaps if "Funktionsabdeckung offen" in gap), "")
        semantic_gap = next((gap for gap in gaps if "Semantische Funktionsauswertung offen" in gap), "")
        self.assertIn("1 von 2", coverage_gap)
        self.assertIn("beta", coverage_gap)
        self.assertIn("1 von 2", semantic_gap)
        self.assertIn("beta", semantic_gap)

    def test_active_task_progress_note_does_not_substitute_function_analysis_report(self):
        from agent import _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({"success": True, "action": "ghidra_decompile",
                                    "project_dir": r"C:\temp\ghidra-project",
                                    "output_file": output_file,
                                    "decompile": {"total_functions": 1, "covered_functions": 1,
                                                  "coverage_complete": True,
                                                  "functions": [{"name": "alpha"}]}}),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "journal", "function": {"name": "append_file", "arguments": json.dumps({
                    "path": ".infliction/tasks/test/ACTIVE_TASK.md",
                    "content": "### Function: alpha\nAddress: 0x1000\nStatus: analyzed\n"
                               "Purpose: Returns one.\nInputs/outputs: returns 1.\n"
                               "Side effects: none observed.\nUncertainty: low.\n"
                               "Evidence: Ghidra alpha.\n",
                })},
            }],
        }, {
            "role": "tool", "name": "append_file", "tool_call_id": "journal",
            "content": "Angehaengt: .infliction/tasks/test/ACTIVE_TASK.md (+150 Zeichen)",
        }]

        gaps = _requested_decompilation_gaps(
            "Analysiere jede Funktion und erkläre sie.", messages,
        )

        semantic_gap = next((gap for gap in gaps
                             if "Semantische Funktionsauswertung offen" in gap), "")
        self.assertIn("alpha", semantic_gap)

    def test_complete_function_report_without_code_reads_stays_open(self):
        from agent import _function_analysis_workspace_path, _requested_decompilation_gaps

        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        decompile_payload = {"success": True, "action": "ghidra_decompile",
                             "path": r"C:\Windows\System32\version.dll",
                             "project_dir": r"C:\temp\ghidra-project",
                             "output_file": output_file,
                             "decompile": {"total_functions": 2, "covered_functions": 2,
                                           "coverage_complete": True,
                                           "functions": [{"name": "alpha"}, {"name": "beta"}]}}
        report_path = _function_analysis_workspace_path(decompile_payload)
        report = "\n\n".join(
            f"### Function: {name}\nAddress: 0x{index * 16:x}\nStatus: analyzed\n"
            f"Purpose: Returns {index}.\nInputs/outputs: returns {index}.\n"
            "Side effects: none observed.\nUncertainty: low.\n"
            f"Evidence: decompile.json functions[{index}]."
            for index, name in enumerate(("alpha", "beta"), start=1)
        )
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps(decompile_payload),
        }, {
            "role": "assistant", "tool_calls": [{
                "id": "write-report", "function": {"name": "write_file", "arguments": json.dumps({
                    "path": report_path, "content": "# Function analysis\n\n" + report,
                })},
            }],
        }, {
            "role": "tool", "name": "write_file", "tool_call_id": "write-report",
            "content": "Erstellt: FUNCTION_ANALYSIS.md (800 -> 900 Bytes, 20 Zeilen)",
        }]

        gaps = _requested_decompilation_gaps(
            "Analysiere jede Funktion und erkläre sie.", messages,
        )

        self.assertTrue(any("Semantische Funktionsauswertung offen" in gap for gap in gaps), gaps)
        self.assertTrue(any("Funktionsabdeckung offen" in gap for gap in gaps), gaps)
        self.assertTrue(any("Funktions-/Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_thunk_label_does_not_substitute_for_reading_and_reviewing_its_code(self):
        from agent import _function_analysis_workspace_path, _requested_decompilation_gaps

        target = r"C:\Windows\System32\version.dll"
        output_file = r"C:\temp\ghidra-project\decompiled\decompile.json"
        decompile = {
            "success": True, "action": "ghidra_decompile", "path": target,
            "output_file": output_file,
            "decompile": {
                "total_functions": 1, "covered_functions": 1,
                "coverage_complete": True,
                "functions": [{"name": "alpha", "entry": "0x1000",
                               "decompile_status": "thunk"}],
            },
        }
        report_path = _function_analysis_workspace_path(decompile)
        journal = (
            "### Function: alpha\nAddress: 0x1000\nStatus: thunk\n"
            "Purpose: Transfers control to another routine.\n"
            "Inputs/outputs: Preserves arguments and return value.\n"
            "Side effects: Transfers control.\nUncertainty: Target not verified.\n"
            "Evidence: decompile.json functions[0].\n"
        )
        messages = [{"role": "tool", "name": "reverse_toolkit",
                     "content": json.dumps(decompile)}, {
            "role": "assistant", "tool_calls": [{
                "id": "journal", "function": {"name": "append_file", "arguments": json.dumps({
                    "path": report_path, "content": journal,
                })},
            }],
        }, {"role": "tool", "name": "append_file", "tool_call_id": "journal",
            "content": "Angehaengt: FUNCTION_ANALYSIS.md"}]

        gaps = _requested_decompilation_gaps(
            "Analysiere jede Funktion und erkläre sie.", messages,
        )

        self.assertTrue(any("Funktionsabdeckung offen" in gap for gap in gaps), gaps)
        self.assertTrue(any("Semantische Funktionsauswertung offen" in gap for gap in gaps), gaps)

    def test_function_review_rejects_analyzed_entries_with_no_interpretable_purpose(self):
        from agent import _function_review_records

        record = """### Function: alpha
Address: 0x1000
Status: analyzed
Purpose: unknown
Inputs/outputs: unknown
Side effects: unknown
Uncertainty: unknown
Evidence: none
"""

        self.assertEqual(_function_review_records(record), {})

    def test_function_review_rejects_unfilled_guidance_placeholders(self):
        from agent import _function_review_records

        record = """### Function: alpha
Address: <exact address from inventory>
Status: analyzed
Purpose: <purpose supported by pseudocode>
Inputs/outputs: <parameters and return value>
Side effects: <observed calls or state changes>
Uncertainty: <remaining ambiguity>
Evidence: <decompile.json functions[index]>
"""

        self.assertEqual(_function_review_records(record), {})

    def test_function_analysis_journal_path_is_writable_and_scoped_to_workspace(self):
        from agent import _function_analysis_workspace_path
        from tools import Workspace

        payload = {
            "path": r"C:\Windows\System32\version.dll",
            "target_sha256": "a" * 64,
            "project_dir": r"C:\Users\test\AppData\Local\Temp\ghidra-project",
        }
        report_path = _function_analysis_workspace_path(payload)
        self.assertEqual(
            report_path,
            ".infliction/analysis/aaaaaaaaaaaaaaaa/FUNCTION_ANALYSIS.md",
        )
        self.assertNotIn("ghidra-project", report_path)

        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            workspace.write_file(report_path, "# Function analysis\n")
            self.assertTrue((Path(temp) / report_path).is_file())

    def test_read_json_rejects_content_over_limit_even_if_stat_is_stale(self):
        from unittest.mock import patch
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data.json"
            path.write_text('["' + 'x' * 128 + '"]', encoding="utf-8")
            with patch("tools.MAX_READ_JSON_BYTES", 32):
                with self.assertRaisesRegex(ToolError, "zu gross"):
                    Workspace(temp).read_json("data.json")

    def test_read_json_paginates_large_function_arrays_with_total_count(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            functions = [
                {"name": f"FUN_{index:04d}", "entry": hex(index),
                 "decompiled": "x" * 5000}
                for index in range(270)
            ]
            (Path(temp) / "decompile.json").write_text(
                json.dumps({"functions": functions}), encoding="utf-8",
            )
            ok, raw = run_tool(
                Workspace(temp), "read_json", {
                    "path": "decompile.json", "array_path": "functions",
                    "offset": 0, "limit": 2,
                    "fields": ["name", "entry", "decompiled"],
                },
            )

        self.assertTrue(ok, raw)
        result = json.loads(raw)
        self.assertEqual(result["total_count"], 270)
        self.assertEqual(result["returned_count"], 2)
        self.assertEqual(result["next_offset"], 2)
        self.assertTrue(result["more"])
        self.assertEqual(result["items"][1]["name"], "FUN_0001")
        self.assertEqual(result["items"][0]["_truncated_fields"]["decompiled"], 5000)

    def test_read_json_stops_when_string_page_cannot_fit_output_budget(self):
        from tools import ToolError

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "data.json").write_text(
                json.dumps({"large": "x" * 500}), encoding="utf-8",
            )
            with patch("tools.MAX_TOOL_RESULT", 100):
                with self.assertRaisesRegex(ToolError, "Ausgabelimit"):
                    Workspace(temp).read_json("data.json", array_path="large")

    def test_read_json_explicit_function_array_includes_code_without_field_projection(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "decompile.json").write_text(json.dumps({
                "functions": [
                    {"name": "alpha", "entry": "0x1000", "decompiled": "return 1;"},
                    {"name": "beta", "entry": "0x1010", "decompiled": "return 2;"},
                ],
            }), encoding="utf-8")
            ok, raw = run_tool(Workspace(temp), "read_json", {
                "path": "decompile.json", "array_path": "functions", "limit": 2,
            })

        self.assertTrue(ok, raw)
        result = json.loads(raw)
        self.assertEqual(result["items"][0]["decompiled"], "return 1;")
        self.assertEqual(result["items"][1]["decompiled"], "return 2;")

    def test_read_json_accepts_root_marker_and_root_prefixed_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "data.json"
            path.write_text(json.dumps({"functions": [{"name": "a"}, {"name": "b"}]}), encoding="utf-8")
            workspace = Workspace(temp)
            root = json.loads(workspace.read_json("data.json", array_path="$"))
            nested = json.loads(workspace.read_json("data.json", array_path="$.functions"))
            self.assertEqual(root["total_count"], 2)
            self.assertEqual(nested["items"][1]["name"], "b")

    def test_read_json_root_marker_keeps_root_array_projection(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "data.json").write_text(
                json.dumps([{"name": "alpha", "code": "source"}]), encoding="utf-8",
            )
            workspace = Workspace(temp)
            implicit = json.loads(workspace.read_json("data.json"))
            explicit = json.loads(workspace.read_json("data.json", array_path="$"))
            self.assertEqual(implicit["items"], explicit["items"])

    def test_read_json_accepts_json_pointer_for_special_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "data.json").write_text(
                json.dumps({"release.items": {"a/b~c": [{"name": "alpha"}]}}),
                encoding="utf-8",
            )
            result = json.loads(Workspace(temp).read_json(
                "data.json", array_path="/release.items/a~1b~0c",
            ))
        self.assertEqual(result["items"][0]["name"], "alpha")
        self.assertEqual(result["total_count"], 1)

    def test_read_json_autoselects_root_key_containing_dot(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "data.json").write_text(
                json.dumps({"release.items": [{"name": "alpha"}]}), encoding="utf-8",
            )
            workspace = Workspace(temp)
            result = json.loads(workspace.read_json("data.json"))
            repeated = json.loads(workspace.read_json("data.json", array_path=result["array_path"]))
        self.assertEqual(result["items"][0]["name"], "alpha")
        self.assertEqual(result["total_count"], 1)
        self.assertEqual(repeated["items"], result["items"])

    def test_read_json_selects_a_named_array_from_object_root(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "data.json").write_text(json.dumps({
                "metadata": {"total": 3},
                "functions": [
                    {"name": "alpha", "code": "return 1;"},
                    {"name": "beta", "code": "return 2;"},
                    {"name": "gamma", "code": "return 3;"},
                ],
            }), encoding="utf-8")
            ok, raw = run_tool(Workspace(temp), "read_json", {
                "path": "data.json", "limit": 2, "fields": ["functions"],
            })
            auto_ok, auto_raw = run_tool(Workspace(temp), "read_json", {
                "path": "data.json", "limit": 2,
            })

        self.assertTrue(ok, raw)
        result = json.loads(raw)
        self.assertEqual(result["array_path"], "functions")
        self.assertEqual(result["total_count"], 3)
        self.assertEqual(result["returned_count"], 2)
        self.assertTrue(result["more"])
        self.assertEqual(result["items"][1], {"name": "beta", "code": "return 2;"})
        self.assertTrue(auto_ok, auto_raw)
        auto_result = json.loads(auto_raw)
        self.assertEqual(auto_result["array_path"], "functions")
        self.assertEqual(auto_result["total_count"], 3)

    def test_read_json_marks_truncated_nested_arrays(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "nested.json").write_text(json.dumps({
                "functions": [{
                    "name": "large",
                    "blocks": [{"address": hex(index)} for index in range(73)],
                }],
            }), encoding="utf-8")
            ok, raw = run_tool(Workspace(temp), "read_json", {
                "path": "nested.json", "array_path": "functions", "limit": 1,
                "fields": ["name", "blocks"],
            })

        self.assertTrue(ok, raw)
        item = json.loads(raw)["items"][0]
        self.assertEqual(len(item["blocks"]), 50)
        self.assertEqual(item["_truncated_arrays"]["functions.0.blocks"], 73)

    def test_read_json_keeps_exact_paths_for_repeated_nested_arrays(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "nested.json").write_text(json.dumps({
                "functions": [{
                    "name": "large",
                    "blocks": [
                        {"instructions": list(range(61))},
                        {"instructions": list(range(72))},
                    ],
                }],
            }), encoding="utf-8")
            ok, raw = run_tool(Workspace(temp), "read_json", {
                "path": "nested.json", "array_path": "functions", "limit": 1,
                "fields": ["name", "blocks"],
            })

        self.assertTrue(ok, raw)
        item = json.loads(raw)["items"][0]
        self.assertEqual(item["_truncated_arrays"], {
            "functions.0.blocks.0.instructions": 61,
            "functions.0.blocks.1.instructions": 72,
        })

    def test_read_json_can_page_nested_arrays_by_index_path(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "nested.json").write_text(json.dumps({
                "functions": [{
                    "name": "large",
                    "blocks": [{"address": hex(index)} for index in range(73)],
                }],
            }), encoding="utf-8")
            ok, raw = run_tool(Workspace(temp), "read_json", {
                "path": "nested.json", "array_path": "functions.0.blocks",
                "offset": 50, "limit": 40,
            })

        self.assertTrue(ok, raw)
        page = json.loads(raw)
        self.assertEqual(page["total_count"], 73)
        self.assertEqual(page["returned_count"], 23)
        self.assertEqual(page["items"][0]["address"], hex(50))
        self.assertFalse(page["more"])

    def test_read_json_reports_ambiguous_object_arrays(self):
        from tools import run_tool

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "data.json").write_text(json.dumps({
                "left": [1], "right": [2],
            }), encoding="utf-8")
            ok, result = run_tool(Workspace(temp), "read_json", {
                "path": "data.json",
            })

        self.assertFalse(ok)
        self.assertIn("mehreren Arrays", result)
        self.assertIn("left", result)
        self.assertIn("right", result)

    def test_read_json_returns_object_roots_and_nested_objects(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "report.json").write_text(json.dumps({
                "status": "ready",
                "summary": {"functions": 2556, "analyzed": 200},
            }), encoding="utf-8")
            workspace = Workspace(temp)

            root = json.loads(workspace.read_json("report.json", array_path="$"))
            nested = json.loads(workspace.read_json(
                "report.json", array_path="summary",
            ))

        self.assertEqual(root["value_type"], "object")
        self.assertEqual(root["total_count"], 1)
        self.assertEqual(root["items"], [{
            "status": "ready", "summary": {"functions": 2556, "analyzed": 200},
        }])
        self.assertEqual(nested["value_type"], "object")
        self.assertEqual(nested["json_path"], "summary")
        self.assertEqual(nested["items"], [{"functions": 2556, "analyzed": 200}])

    def test_read_json_pages_are_bound_to_the_first_page_file_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "functions.json")
            path.write_text(json.dumps({"functions": [{"name": "one"}, {"name": "two"}]}), encoding="utf-8")
            workspace = Workspace(temp)
            ok, raw = run_tool(workspace, "read_json", {
                "path": "functions.json", "array_path": "functions", "limit": 1,
            })
            self.assertTrue(ok, raw)
            first = json.loads(raw)
            self.assertRegex(first["snapshot_sha256"], r"^[0-9a-f]{64}$")
            read_json_schema = next(
                schema["function"] for schema in TOOL_SCHEMAS
                if schema["function"]["name"] == "read_json"
            )
            self.assertIn("expected_sha256", read_json_schema["parameters"]["properties"])

            ok, raw = run_tool(workspace, "read_json", {
                "path": "functions.json", "array_path": "functions",
                "offset": first["next_offset"], "limit": 1,
                "expected_sha256": first["snapshot_sha256"],
            })
            self.assertTrue(ok, raw)
            second = json.loads(raw)
            self.assertEqual(second["items"], [{"name": "two"}])
            original_stat = path.stat()
            path.write_text(json.dumps({"functions": [{"name": "six"}, {"name": "two"}]}), encoding="utf-8")
            self.assertEqual(path.stat().st_size, original_stat.st_size)
            os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

            ok, error = run_tool(workspace, "read_json", {
                "path": "functions.json", "array_path": "functions",
                "offset": first["next_offset"], "limit": 1,
                "expected_sha256": first["snapshot_sha256"],
            })
            self.assertFalse(ok)
            self.assertIn("Snapshot der JSON-Datei hat sich geändert", error)

    def test_read_json_rejects_invalid_expected_snapshot_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "report.json").write_text("[]", encoding="utf-8")
            for value in ("bad", 123):
                with self.subTest(value=value):
                    ok, error = run_tool(Workspace(temp), "read_json", {
                        "path": "report.json", "expected_sha256": value,
                    })
                    self.assertFalse(ok)
                    self.assertIn("64 Hex-Zeichen", error)


    def test_read_json_returns_scalar_path_as_single_value(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "report.json").write_text(
                json.dumps({"status": "ready"}), encoding="utf-8",
            )
            result = json.loads(Workspace(temp).read_json(
                "report.json", array_path="status",
            ))

        self.assertEqual(result["value_type"], "string")
        self.assertEqual(result["items"], ["ready"])
        self.assertFalse(result["more"])

    def test_read_json_paginates_long_nested_function_source_without_loss(self):
        from tools import run_tool

        source = "ä" + ("x" * 15_000) + "終"
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "decompile.json").write_text(json.dumps({
                "functions": [{"name": "alpha", "decompiled": source}],
            }), encoding="utf-8")
            workspace = Workspace(temp)
            pages = []
            string_offset = 0
            snapshot_sha256 = None
            while True:
                arguments = {
                    "path": "decompile.json",
                    "array_path": "functions.0.decompiled",
                    "string_offset": string_offset,
                    "string_limit": 5_000,
                }
                if snapshot_sha256 is not None:
                    arguments["expected_sha256"] = snapshot_sha256
                ok, raw = run_tool(workspace, "read_json", arguments)
                self.assertTrue(ok, raw)
                page = json.loads(raw)
                snapshot_sha256 = page["snapshot_sha256"]
                pages.append(page["items"][0])
                self.assertEqual(page["string_offset"], string_offset)
                if not page["string_more"]:
                    self.assertIsNone(page["next_string_offset"])
                    self.assertEqual(page["string_total_chars"], len(source))
                    break
                string_offset = page["next_string_offset"]

        self.assertGreater(len(pages), 1)
        self.assertEqual("".join(pages), source)

    def test_read_json_string_pagination_respects_json_output_budget(self):
        from tools import MAX_TOOL_RESULT, run_tool

        source = "\u0001" * 5_000
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "decompile.json").write_text(json.dumps({
                "function": {"decompiled": source},
            }), encoding="utf-8")
            ok, raw = run_tool(Workspace(temp), "read_json", {
                "path": "decompile.json", "array_path": "function.decompiled",
                "string_limit": 5_000,
            })

        self.assertTrue(ok, raw)
        page = json.loads(raw)
        self.assertLessEqual(len(raw), MAX_TOOL_RESULT - 128)
        self.assertTrue(page["string_more"])
        self.assertGreater(page["next_string_offset"], 0)

    def test_requested_strings_need_actual_tool_output_not_an_announcement(self):
        from agent import _requested_string_analysis_gaps

        task = "Extrahiere Strings aus sample.dll und filtere nach protection."
        announcement = [{"role": "assistant", "content": "Ich extrahiere jetzt Strings."}]
        result = {
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "strings", "total": 1,
                "strings": [{"value": "protection enabled"}],
            }),
        }

        self.assertTrue(_requested_string_analysis_gaps(task, announcement))
        self.assertEqual(_requested_string_analysis_gaps(task, [result]), [])

    def test_requested_strings_accepts_rea_inventory_evidence(self):
        from agent import _requested_string_analysis_gaps

        task = "Extrahiere Strings aus sample.dll und filtere nach protection."
        result = {
            "role": "tool", "name": "mcp__rea__list_strings",
            "content": "[MCP:rea:list_strings]\n" + json.dumps({
                "evidence_id": "ev_" + "a" * 64,
                "operation": "list_strings",
                "normalized_result": {"strings": [{"address": "0x10", "value": "protection"}]},
            }),
        }

        self.assertEqual(_requested_string_analysis_gaps(task, [result]), [])

    def test_okay_starting_acknowledgement_resumes_pending_analysis(self):
        from agent import resolve_task

        task = "die wldp.dll soll so weit wie es geht analysiert, verstanden und rekonstruiert werden"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": (
                "Ich habe die statische Analyse gestartet. Jetzt muss ich die eigentliche "
                "Rekonstruktion vorantreiben: die ersten 50 dekomplilierten Funktionen lesen."
            )},
            {"role": "user", "content": "okay fang an"},
        ]

        resolved = resolve_task(messages, "okay fang an")

        self.assertIn(task, resolved)
        self.assertIn("Nutzer hat die Fortsetzung bestaetigt", resolved)

    def test_short_understanding_clarification_does_not_replace_binary_task(self):
        from agent import resolve_task

        task = "die wldp.dll soll so weit wie es geht analysiert, verstanden und rekonstruiert werden"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Die statische Analyse ist gestartet."},
            {"role": "user", "content": "Alle"},
            {"role": "assistant", "content": "Welche Bereiche möchtest du untersuchen?"},
            {"role": "user", "content": "Versuch es erst bis ins letzte Detail zu verstehen"},
            {"role": "assistant", "content": "Ich lese FUN_1800020a0 und FUN_180002ab0. Soll ich anfangen?"},
            {"role": "user", "content": "okay mach das"},
        ]

        resolved = resolve_task(messages, "okay mach das")

        self.assertIn(task, resolved)
        self.assertIn("bis ins letzte Detail zu verstehen", resolved)
        self.assertIn("okay mach das", resolved)

    def test_understanding_clarification_itself_keeps_the_original_task(self):
        from agent import resolve_task

        task = "die wldp.dll soll so weit wie es geht analysiert, verstanden und rekonstruiert werden"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Welche Bereiche möchtest du untersuchen?"},
            {"role": "user", "content": "Alle"},
            {"role": "assistant", "content": "Welche Bereiche möchtest du untersuchen?"},
            {"role": "user", "content": "Versuch es erst bis ins letzte Detail zu verstehen"},
        ]

        resolved = resolve_task(messages, messages[-1]["content"])

        self.assertIn(task, resolved)
        self.assertIn("Alle", resolved)
        self.assertIn("bis ins letzte Detail zu verstehen", resolved)

    def test_resumed_binary_task_routes_to_binary_tools_not_only_vector_tool(self):
        from agent import Agent, _platform_tools_for_task, resolve_task

        task = "die wldp.dll soll so weit wie es geht analysiert, verstanden und rekonstruiert werden"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Die statische Analyse ist gestartet."},
            {"role": "user", "content": "Alle"},
            {"role": "assistant", "content": "Welche Bereiche möchtest du untersuchen?"},
            {"role": "user", "content": "Versuch es erst bis ins letzte Detail zu verstehen"},
            {"role": "assistant", "content": "Soll ich die genannten Funktionen lesen?"},
            {"role": "user", "content": "okay mach das"},
        ]
        resolved = resolve_task(messages, messages[-1]["content"])
        agent = Agent(None, Workspace("."), "test", reflections=False)
        names = {
            schema["function"]["name"]
            for schema in agent._tools_for_task(resolved)
        }

        self.assertIn("analyze_binary", names)
        self.assertIn("reverse_toolkit", names)
        self.assertNotIn("vector_tool", names)
        self.assertIn("vector_tool", _platform_tools_for_task("Use RAG to search the knowledge base."))

    def test_function_count_followup_preserves_binary_task_and_tool_routing(self):
        from agent import Agent, resolve_task

        task = "die wldp.dll soll so weit wie es geht analysiert und verstanden werden"
        followup = "es hat 270 funktionen. Du sollst jede einzelne analysieren"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": (
                "Ich beginne damit, die Dekompilationsdatenbank zu lesen, um "
                "Funktionssignaturen und Offsets zu erhalten."
            )},
            {"role": "user", "content": followup},
        ]

        resolved = resolve_task(messages, followup)
        names = {
            item["function"]["name"]
            for item in Agent(None, Workspace("."), "test")._tools_for_task(resolved)
        }

        self.assertIn(task, resolved)
        self.assertIn(followup, resolved)
        self.assertIn("reverse_toolkit", names)
        self.assertIn("analyze_binary", names)

    def test_acknowledgement_keeps_intermediate_function_scope_clarification(self):
        from agent import resolve_task

        task = "die wldp.dll soll so weit wie es geht analysiert und verstanden werden"
        scope = "es hat 270 funktionen. Du sollst jede einzelne analysieren"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Ich starte die Analyse."},
            {"role": "user", "content": scope},
            {"role": "assistant", "content": "Ich beginne damit, die Funktionssignaturen auszulesen."},
            {"role": "user", "content": "mach das"},
        ]

        resolved = resolve_task(messages, "mach das")

        self.assertIn(task, resolved)
        self.assertIn(scope, resolved)

    def test_function_inventory_request_is_not_misclassified_as_a_file_mutation(self):
        from agent import Agent, _requires_file_change

        task = (
            "Du sollst eine Liste machen aus allen Funktionen in decompile.json "
            "und diese dann erklären und analysieren"
        )
        agent = Agent(None, Workspace("."), "test", reflections=False)
        names = {
            schema["function"]["name"] for schema in agent._tools_for_task(task)
        }

        self.assertFalse(_requires_file_change(task))
        self.assertIn("read_file", names)
        self.assertIn("reverse_toolkit", names)
        self.assertNotIn("write_file", names)

    def test_terminal_gap_message_keeps_all_functions_followup_on_original_task(self):
        from agent import Agent, _assistant_indicates_pending, resolve_task

        task = "Analysiere die DLL und verstehe alle Funktionen anhand der vorhandenen Daten."
        correction = "SIE ENTHÄLT 270 FUNKTIONEN UND NICHT 4"
        gap_message = (
            "Die angeforderte Dekompilierung ist nicht verifiziert. "
            "Der angeforderte Funktions-/Pseudocode-Auszug fehlt."
        )
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Ich beginne mit der Analyse."},
            {"role": "user", "content": correction},
            {"role": "assistant", "content": gap_message},
            {"role": "user", "content": "ALLE"},
        ]

        resolved = resolve_task(messages, "ALLE")
        names = {
            schema["function"]["name"]
            for schema in Agent(None, Workspace("."), "test")._tools_for_task(resolved)
        }

        self.assertTrue(_assistant_indicates_pending(gap_message))
        self.assertIn(task, resolved)
        self.assertIn(correction, resolved)
        self.assertIn("ALLE", resolved)
        self.assertIn("reverse_toolkit", names)
        self.assertIn("analyze_binary", names)

    def test_new_task_after_question_is_not_bound_to_older_task(self):
        from agent import resolve_task

        messages = [
            {"role": "user", "content": "Analysiere die Datei sample.dll."},
            {"role": "assistant", "content": "Soll ich die Importe zuerst prüfen?"},
            {"role": "user", "content": "Erstelle eine kleine Wetter-App."},
        ]

        resolved = resolve_task(messages, messages[-1]["content"])

        self.assertEqual(resolved, messages[-1]["content"])

    def test_repeated_acknowledgement_keeps_original_task_after_action_announcement(self):
        from agent import Agent, _is_conversational_message, resolve_task

        task = "Analysiere das Projekt und dokumentiere die gefundenen Exportnamen in report.md."
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Ich prüfe die Exporttabelle."},
            {"role": "user", "content": "okay mach das"},
            {"role": "assistant", "content": "Ich werde jetzt die relevanten Exporte lesen und report.md ergänzen."},
            {"role": "user", "content": "mach das"},
        ]

        resolved = resolve_task(messages, "mach das")

        self.assertIn(task, resolved)
        self.assertIn("Fortsetzung bestaetigt", resolved)
        self.assertFalse(_is_conversational_message(resolved))
        tool_names = {
            item["function"]["name"]
            for item in Agent(None, Workspace("."), "test")._tools_for_task(resolved)
        }
        self.assertIn("write_file", tool_names)

    def test_explicit_decompile_request_requires_tool_evidence(self):
        from agent import _requested_decompilation_gaps

        task = "Decompile die DLL und zeige Pseudocode für eine Funktion."
        gaps = _requested_decompilation_gaps(
            task,
            [{"role": "tool", "name": "analyze_binary", "content": "PE x64"}],
        )

        self.assertEqual(len(gaps), 2, gaps)

    def test_specific_function_analysis_requires_a_decompiled_excerpt(self):
        from agent import _requested_decompilation_gaps

        task = (
            "Untersuche eine Funktion, die Versionsinformationen bereitstellt, "
            "und erkläre die belegte Logik."
        )
        messages = [{
            "role": "tool", "name": "mcp__rea__inspect_native_exports",
            "content": "Exports: GetFileVersionInfoW",
        }]

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertEqual(len(gaps), 2, gaps)

    def test_reconstruct_request_requires_decompilation_evidence(self):
        from agent import _requested_decompilation_gaps

        task = "die wldp.dll soll so weit wie es geht analysiert, verstanden und rekonstruiert werden"
        messages = [{
            "role": "tool", "name": "analyze_binary",
            "content": "PE x64; Imports: kernel32.dll",
        }]

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertEqual(len(gaps), 2, gaps)

    def test_reconstruction_checklist_requires_tool_evidence(self):
        from agent import _requested_decompilation_gaps

        task = (
            "## Nächste Schritte\n"
            "1. Export-Tabelle prüfen.\n"
            "2. Einzelne Funktionen gezielt mit ghidra_read durchgehen.\n"
            "3. Strings extrahieren.\n"
            "4. Rekonstruktion: Auf Basis der dekomplilierten Logik ein Äquivalent schreiben."
        )
        messages = [{
            "role": "tool", "name": "analyze_binary",
            "content": "PE x64; Imports: kernel32.dll",
        }]

        gaps = _requested_decompilation_gaps(task, messages)

        self.assertEqual(len(gaps), 2, gaps)

    def test_decompilation_evidence_from_an_older_run_does_not_satisfy_current_task(self):
        from agent import _requested_decompilation_gaps

        task = "die wldp.dll soll rekonstruiert werden"
        old_result = {
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
            }),
        }
        current_analysis = {
            "role": "tool", "name": "analyze_binary", "content": "PE x64",
        }

        gaps = _requested_decompilation_gaps(
            task, [old_result, current_analysis], prior_message_ids={id(old_result)},
        )

        self.assertEqual(len(gaps), 2, gaps)

    def test_explicit_decompile_request_accepts_successful_function_excerpt(self):
        from agent import _requested_decompilation_gaps

        task = "Decompile die DLL und zeige Pseudocode für eine Funktion."
        messages = [{
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "project_dir": "tmp", "decompile": {"matched": 1},
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit",
            "content": json.dumps({
                "success": True, "action": "ghidra_read",
                "name": "sample", "decompiled": "int sample(void) { return 1; }",
            }),
        }]

        self.assertEqual(_requested_decompilation_gaps(task, messages), [])

    def test_explicit_decompile_request_accepts_rea_pseudocode_evidence(self):
        from agent import _requested_decompilation_gaps

        task = "Decompile die DLL und zeige Pseudocode für eine Funktion."
        result = {
            "role": "tool", "name": "mcp__rea__procedure_pseudo_code",
            "content": "[MCP:rea:procedure_pseudo_code]\n" + json.dumps({
                "evidence_id": "ev_" + "b" * 64,
                "operation": "procedure_pseudo_code",
                "normalized_result": {"dossier": {"pseudocode": "int f(void) { return 1; }"}},
            }),
        }

        self.assertEqual(_requested_decompilation_gaps(task, [result]), [])

    def test_rea_code_for_wrong_open_target_and_procedure_does_not_satisfy_request(self):
        from agent import _requested_decompilation_gaps

        target = r"C:\sample\wanted.dll"
        other_target = r"C:\sample\other.dll"
        messages = [{
            "role": "assistant", "tool_calls": [{
                "id": "open-other", "function": {"name": "mcp__rea__open_binary",
                                                    "arguments": json.dumps({"path": other_target})},
            }, {
                "id": "read-other", "function": {"name": "mcp__rea__procedure_pseudo_code",
                                                    "arguments": json.dumps({"procedure": "other_function"})},
            }],
        }, {
            "role": "tool", "name": "mcp__rea__open_binary", "tool_call_id": "open-other",
            "content": '{"opened":true}',
        }, {
            "role": "tool", "name": "mcp__rea__procedure_pseudo_code", "tool_call_id": "read-other",
            "content": "[MCP:rea:procedure_pseudo_code]\n" + json.dumps({
                "evidence_id": "ev_" + "e" * 64,
                "operation": "procedure_pseudo_code",
                "normalized_result": {"dossier": {"pseudocode": "int other_function(void) { return 1; }"}},
            }),
        }]

        gaps = _requested_decompilation_gaps(
            f"Lies den Pseudocode von wanted_function aus {target}.", messages,
        )

        self.assertTrue(any("Funktions-/Pseudocode-Auszug fehlt" in gap for gap in gaps), gaps)

    def test_execution_prompt_makes_latest_explicit_request_authoritative(self):
        from agent import EXECUTION_PROMPT

        self.assertIn("neueste konkrete Nutzeranweisung", EXECUTION_PROMPT)
        self.assertIn("frühere, abweichende Aufgaben", EXECUTION_PROMPT)

    def test_prompt_routes_file_analysis_to_static_tools_before_runtime_analysis(self):
        from agent import SYSTEM_PROMPT

        self.assertIn("frage nicht nach PID", SYSTEM_PROMPT)
        self.assertIn("statische Dateianalyse", SYSTEM_PROMPT)
        self.assertIn("Behaupte niemals, eine DLL sei geladen", SYSTEM_PROMPT)

    def test_pe_analysis_reports_hash_architecture_and_bounded_strings(self):
        output = analyze_binary_file(Path(__import__("os").environ["WINDIR"]) / "System32" / "whoami.exe")
        self.assertIn("Format-Signatur: Windows PE/COFF candidate", output)
        self.assertIn("SHA-256:", output)
        self.assertIn("PE-Architektur:", output)
        self.assertIn("kein Schadsoftware-Verdict", output)

    def test_pe_analysis_reports_section_flags_and_defensive_indicators(self):
        output = analyze_binary_file(
            Path(__import__("os").environ["WINDIR"]) / "System32" / "whoami.exe"
        )
        self.assertIn("flags=", output)
        self.assertIn("Auffaellige Indikatoren", output)
        self.assertIn("defensiv, keine Bewertung", output)

    def test_pe_analysis_reports_the_clr_directory_for_managed_code_detection(self):
        output = analyze_binary_file(
            Path(__import__("os").environ["WINDIR"]) / "System32" / "whoami.exe"
        )
        self.assertIn("CLR/.NET-Verzeichnis vorhanden:", output)
        self.assertIn("CLR/.NET-Verzeichnis vorhanden: nein", output)

    def test_pe_summary_discloses_section_and_import_coverage_cursors(self):
        import builtins
        from types import SimpleNamespace

        sections = [SimpleNamespace(
            Name=f".s{index}".encode().ljust(8, b"\x00"),
            VirtualAddress=0x1000 * (index + 1),
            Misc_VirtualSize=100, SizeOfRawData=80,
            PointerToRawData=0x200 * (index + 1),
            Characteristics=0x60000020,
            get_entropy=lambda: 1.0,
        ) for index in range(25)]
        imports = [SimpleNamespace(
            dll=f"library{index}.dll".encode(),
            imports=[SimpleNamespace(name=f"Function{n}".encode()) for n in range(15)],
        ) for index in range(42)]
        fake_pe = SimpleNamespace(
            FILE_HEADER=SimpleNamespace(Machine=0x8664, TimeDateStamp=1),
            OPTIONAL_HEADER=SimpleNamespace(
                AddressOfEntryPoint=0x1000, ImageBase=0x180000000, Subsystem=2,
                DATA_DIRECTORY=[SimpleNamespace(VirtualAddress=0, Size=0) for _ in range(15)],
            ),
            sections=sections, DIRECTORY_ENTRY_IMPORT=imports,
        )
        real_import = builtins.__import__

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "pefile":
                return SimpleNamespace(PE=lambda *_args, **_kwargs: fake_pe)
            return real_import(name, globals, locals, fromlist, level)

        with tempfile.TemporaryDirectory() as temp:
            sample = Path(temp) / "large-sections.exe"
            sample.write_bytes(b"MZ" + b"\x00" * 126)
            with patch("builtins.__import__", side_effect=fake_import):
                output = analyze_binary_file(sample)

        self.assertIn("PE-Sections: 25 gesamt; angezeigt: 24", output)
        self.assertIn("section_offset=24", output)
        self.assertIn("Importbibliotheken: 42 gesamt; angezeigt: 40", output)
        self.assertIn("import_offset=40", output)

    def test_generic_signature_identifies_zip_without_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "sample.bin")
            path.write_bytes(b"PK\x03\x04some bytes")
            output = analyze_binary_file(path)
        self.assertIn("Format-Signatur: ZIP container", output)
        self.assertIn("Datei wurde nicht ausgefuehrt", output)

    def test_workspace_tool_is_registered_and_keeps_analysis_inside_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sample.bin").write_bytes(b"PK\x03\x04archive")
            workspace = Workspace(root)
            ok, result = run_tool(workspace, "analyze_binary", {"path": "sample.bin"})
            outside, message = run_tool(workspace, "analyze_binary", {"path": "../outside.bin"})
        names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
        self.assertIn("analyze_binary", names)
        self.assertTrue(ok)
        self.assertIn("ZIP container", result)
        self.assertFalse(outside)
        self.assertIn("ausserhalb", message)

    def test_empty_and_oversized_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "empty.bin")
            path.write_bytes(b"")
            with self.assertRaises(ValueError):
                analyze_binary_file(path)


class BinaryAnalysisAgentWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_binary_analysis_plan_without_tool_call_is_forced_into_recovery(self):
        from agent import Agent

        task = "Das ist doch keine normale system.dll? Darin ist etwas versteckt"
        answer = (
            "Ich habe hier im Workspace eine Datei `system.dll` gefunden. "
            "Ich muss die Datei selbst ansehen.\n\n"
            "Erste Schritte:\n"
            "1. Prüfen, ob die Datei im aktuellen Projektordner liegt und wie groß sie ist.\n"
            "2. Einen statischen Analyse-Scan laufen lassen (`analyze_binary`), um Format, "
            "Sections, Imports und Strings zu bekommen. Das gibt mir einen ersten Eindruck, "
            "ohne die Datei auszuführen.\n"
            "3. Wenn das Ergebnis verdächtig oder unklar ist, mit dem Reverse-Engineering-"
            "Toolkit weiterarbeiten.\n\nListe zuerst die Dateien im Projektordner."
        )

        class AnnouncingModel:
            async def stream_chat(self, **_kwargs):
                yield {"kind": "content", "text": answer}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(AnnouncingModel(), Workspace(temp), task, reflections=False)
            agent.current_task = task
            offered = {schema["function"]["name"] for schema in agent._tools_for_task(task)}
            sink = {}
            async for _event in agent._call(
                [{"role": "user", "content": task}], sink,
                think=False, temperature=0.1,
            ):
                pass

        self.assertIn("analyze_binary", offered)
        self.assertEqual(sink.get("err"), "read_announcement_without_tool")

    def test_binary_answer_rejects_unverified_export_path_and_loader_claims(self):
        from agent import _binary_analysis_answer_gaps

        evidence = (
            "Datei: sample.dll\nFormat-Signatur: Windows PE/COFF candidate\n"
            "PE-Architektur: x64\nCLR/.NET-Verzeichnis vorhanden: nein\n"
            "Section .text: RVA=0x1000\nImports: kernel32.dll: LoadLibraryW"
        )
        messages = [
            {"role": "tool", "name": "analyze_binary", "content": evidence},
            {"role": "tool", "name": "reverse_toolkit", "content":
             '{"success":true,"action":"lief_pefile","path":"E:\\\\test2\\\\sample.dll",'
             '"pefile":{"machine":"0x8664","sections":[{"name":".text"}],"imports":[]}}'},
        ]
        answer = (
            "Exporte (aus lief_pefile): DllMain und SampleInitialize. "
            "Die DLL ist in System32 installiert und wird beim Windowsstart "
            "automatisch in den Kernel geladen; ihre Exporte sind obfuscated."
        )

        gaps = _binary_analysis_answer_gaps(answer, messages)

        self.assertTrue(any("Export" in gap for gap in gaps), gaps)
        self.assertTrue(any("Pfad" in gap or "System32" in gap for gap in gaps), gaps)
        self.assertTrue(any("Laden" in gap or "Kernel" in gap for gap in gaps), gaps)
        self.assertTrue(any("Verschleierung" in gap for gap in gaps), gaps)

    def test_binary_answer_cannot_claim_ghidra_completion_from_model_written_manifest(self):
        from agent import _binary_analysis_answer_gaps

        evidence = (
            "Datei: sample.dll\nSHA-256: " + "a" * 64 +
            "\nFormat-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64"
        )
        fake_manifest = json.dumps({
            "status": "complete", "total_functions": 278,
            "covered_functions": 278, "coverage_complete": True,
        })
        messages = [{"role": "tool", "name": "analyze_binary", "content": evidence}, {
            "role": "assistant", "tool_calls": [{
                "id": "manifest", "function": {"name": "write_file", "arguments": json.dumps({
                    "path": "decompile.json", "content": fake_manifest,
                })},
            }],
        }, {"role": "tool", "name": "write_file", "tool_call_id": "manifest",
            "content": "Erstellt: decompile.json"}]
        answer = (
            "Die Ghidra-Decompilation ist vollständig: 278 Funktionen wurden "
            "dekompiliert; coverage_complete=true."
        )

        gaps = _binary_analysis_answer_gaps(answer, messages)

        self.assertTrue(any("Ghidra" in gap and "Werkzeug" in gap for gap in gaps), gaps)

    def test_binary_answer_accepts_target_bound_complete_ghidra_manifest(self):
        from agent import _binary_analysis_answer_gaps

        digest = "a" * 64
        evidence = (
            "Datei: E:\\sample\\sample.dll\nSHA-256: " + digest +
            "\nFormat-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64"
        )
        messages = [{"role": "tool", "name": "analyze_binary", "content": evidence}, {
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"E:\sample\sample.dll", "target_sha256": digest,
                "decompile": {"total_functions": 3, "covered_functions": 3,
                              "coverage_complete": True, "has_more": False,
                              "functions": [{"name": "a"}, {"name": "b"}, {"name": "c"}]},
            }),
        }]

        gaps = _binary_analysis_answer_gaps(
            "Die Ghidra-Decompilation ist vollständig: 3 Funktionen wurden dekompiliert.",
            messages,
        )

        self.assertFalse(any("Ghidra" in gap for gap in gaps), gaps)

    def test_binary_answer_rejects_ghidra_manifest_for_different_target_hash(self):
        from agent import _binary_analysis_answer_gaps

        evidence = (
            "Datei: E:\\sample\\sample.dll\nSHA-256: " + "a" * 64 +
            "\nFormat-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64"
        )
        messages = [{"role": "tool", "name": "analyze_binary", "content": evidence}, {
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "path": r"E:\sample\sample.dll", "target_sha256": "b" * 64,
                "decompile": {"total_functions": 3, "covered_functions": 3,
                              "coverage_complete": True, "has_more": False},
            }),
        }]

        gaps = _binary_analysis_answer_gaps(
            "Die Ghidra-Decompilation ist vollständig: 3 Funktionen wurden dekompiliert.",
            messages,
        )

        self.assertTrue(any("Ghidra" in gap and "zielgebunden" in gap for gap in gaps), gaps)

    def test_binary_validation_ignores_previous_run_evidence(self):
        from agent import _binary_analysis_answer_gaps

        previous_run = {
            "role": "tool",
            "name": "analyze_binary",
            "content": (
                "Datei: version.dll\nFormat-Signatur: Windows PE/COFF candidate\n"
                "PE-Architektur: x64\nImports: kernel32.dll: ReadFile"
            ),
        }
        current_run = {
            "role": "tool", "name": "mcp__rea__open_binary",
            "content": '{"result":{"path":"E:\\\\test4\\\\Wldp.dll",'
                       '"sha256":"abc123","format":"pe","architecture":"x86_64"}}',
        }

        gaps = _binary_analysis_answer_gaps(
            "Die DLL hat keine Importe.", [previous_run, current_run],
            prior_message_ids={id(previous_run)},
        )

        self.assertEqual(gaps, [])

    def test_empty_string_scan_does_not_support_absolute_clean_content_verdict(self):
        from agent import _binary_analysis_answer_gaps

        evidence = (
            "Datei: sample.dll\nFormat-Signatur: Windows PE/COFF candidate\n"
            "PE-Architektur: x64\nSection .text: RVA=0x1000"
        )
        messages = [
            {"role": "tool", "name": "analyze_binary", "content": evidence},
            {"role": "tool", "name": "reverse_toolkit", "content":
             '{"success":true,"action":"strings","path":"E:\\\\test2\\\\sample.dll",'
             '"pattern":"Cheat|Menu","total":0,"strings":[]}'},
        ]

        gaps = _binary_analysis_answer_gaps("Die DLL enthält keinen Cheat.", messages)

        self.assertTrue(any("Inhaltsurteil" in gap for gap in gaps), gaps)

    def test_decompilation_recovery_preserves_explicit_windows_path_and_schema_key(self):
        from agent import _decompilation_recovery_prompt

        task = r"Decompile C:\Windows\System32\version.dll and show one function's pseudocode."
        prompt = _decompilation_recovery_prompt(
            task, [], ["missing decompilation"],
        )

        self.assertIn(r"C:\Windows\System32\version.dll", prompt)
        self.assertIn("`path`", prompt)
        self.assertNotIn("file_path=", prompt)

    def test_decompilation_recovery_reuses_existing_ghidra_project_and_function_cursor(self):
        from agent import _decompilation_recovery_prompt

        messages = [
            {"role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "project_dir": r"C:\temp\ghidra-project",
                "decompile": {"functions": [{"name": "VerQueryValueA"}]},
            })},
            {"role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_read", "name": "VerQueryValueA",
                "decompiled": "void VerQueryValueA(void) { /* partial */ }",
                "char_offset": 0, "next_char_offset": 41,
                "total_chars": 413, "more": True,
            })},
        ]

        prompt = _decompilation_recovery_prompt(
            "Inspect a function in C:/sample.dll", messages,
            ["Function pseudocode is incomplete"],
        )

        self.assertIn("ghidra-project", prompt)
        self.assertIn("VerQueryValueA", prompt)
        self.assertIn("char_offset=41", prompt)
        self.assertIn("DO NOT run ghidra_decompile again", prompt)

    def test_decompilation_recovery_continues_unprocessed_function_pages_first(self):
        from agent import _decompilation_recovery_prompt, _ghidra_recovery_actions

        payload = {
            "success": True, "action": "ghidra_decompile",
            "path": r"C:\Windows\System32\version.dll",
            "project_dir": r"C:\temp\ghidra-project",
            "decompile": {
                "total_functions": 80, "offset": 0, "limit": 50,
                "next_offset": 50, "has_more": True,
                "functions": [{"name": "VerQueryValueA"}],
            },
        }
        messages = [{"role": "tool", "name": "reverse_toolkit",
                     "content": json.dumps(payload)}]

        self.assertEqual(_ghidra_recovery_actions(messages), {"ghidra_decompile"})
        prompt = _decompilation_recovery_prompt(
            "Analyze every function in C:/Windows/System32/version.dll", messages,
            ["function inventory page is incomplete"],
        )

        self.assertIn("offset=50", prompt)
        self.assertIn("limit=50", prompt)
        self.assertIn("ghidra-project", prompt)
        self.assertIn(json.dumps(r"C:\Windows\System32\version.dll"), prompt)
        self.assertIn("inventar", prompt.casefold())

    def test_decompilation_recovery_continues_from_function_200_of_2556(self):
        from agent import _decompilation_recovery_prompt

        payload = {
            "success": True, "action": "ghidra_decompile",
            "path": r"C:\Windows\System32\version.dll",
            "project_dir": r"C:\temp\ghidra-project",
            "decompile": {
                "total_functions": 2556, "covered_functions": 200,
                "offset": 0, "limit": 200, "next_offset": 200,
                "has_more": True, "coverage_complete": False,
                "functions": [{"name": f"FUN_{index:04X}"} for index in range(200)],
            },
        }
        messages = [{"role": "tool", "name": "reverse_toolkit",
                     "content": json.dumps(payload)}]

        prompt = _decompilation_recovery_prompt(
            "Analysiere alle Funktionen in version.dll", messages,
            ["Ghidra hat 200 von 2556 Funktionen verarbeitet."],
        )

        self.assertIn("offset=200", prompt)
        self.assertIn("limit=200", prompt)
        self.assertIn("timeout=3600", prompt)

    def test_decompilation_recovery_retries_reported_function_failures(self):
        from agent import _decompilation_recovery_prompt, _ghidra_recovery_actions

        messages = [{"role": "tool", "name": "reverse_toolkit", "content": json.dumps({
            "success": True,
            "action": "ghidra_decompile",
            "path": r"C:\Windows\System32\version.dll",
            "project_dir": r"C:\temp\ghidra-project",
            "decompile": {
                "has_more": False, "coverage_complete": False,
                "failed_count": 1, "empty_count": 0,
                "failed_functions": ["FUN_180001124"],
                "functions": [{"name": "FUN_180001124", "decompile_status": "failed"}],
            },
        })}]

        self.assertEqual(_ghidra_recovery_actions(messages), {"ghidra_decompile"})
        prompt = _decompilation_recovery_prompt(
            "Analyze all functions in version.dll", messages,
            ["One function has no pseudocode"],
        )
        self.assertIn('function="FUN_180001124"', prompt)
        self.assertIn("limit=1", prompt)
        self.assertIn("ghidra-project", prompt)

    def test_ghidra_recovery_uses_latest_page_cursor(self):
        from agent import _ghidra_recovery_actions

        first_page = {
            "success": True, "action": "ghidra_decompile",
            "project_dir": r"C:\temp\ghidra-project",
            "decompile": {"has_more": True, "next_offset": 50,
                          "functions": [{"name": "FUN_1"}]},
        }
        last_page = {
            "success": True, "action": "ghidra_decompile",
            "project_dir": r"C:\temp\ghidra-project",
            "decompile": {"has_more": False, "coverage_complete": True,
                          "functions": [{"name": "FUN_51"}]},
        }
        messages = [{"role": "tool", "name": "reverse_toolkit", "content": json.dumps(item)}
                    for item in (first_page, last_page)]

        self.assertEqual(_ghidra_recovery_actions(messages), {"ghidra_read"})

    def test_empty_filtered_decompile_recovers_with_unfiltered_function_inventory(self):
        from agent import _decompilation_recovery_prompt, _ghidra_recovery_actions

        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "project_dir": r"C:\temp\ghidra-project",
                "decompile": {"count": 0, "functions": []},
            }),
        }]

        self.assertEqual(_ghidra_recovery_actions(messages),
                         {"ghidra_decompile", "ghidra_read"})
        prompt = _decompilation_recovery_prompt(
            "Inspect VerQueryValueA in sample.dll", messages,
            ["The named function was not produced"],
        )
        self.assertIn("ungefiltertes inventar", prompt.casefold())
        self.assertIn("function`-argument", prompt.casefold())
        self.assertIn("ghidra_decompile", prompt)

    def test_partial_ghidra_function_chunk_remains_an_open_decompilation_gap(self):
        from agent import _requested_decompilation_gaps

        messages = [{
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "project_dir": r"C:\temp\ghidra-project",
            }),
        }, {
            "role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_read", "name": "VerQueryValueA",
                "decompiled": "void VerQueryValueA(void) {",
                "char_offset": 0, "next_char_offset": 28,
                "total_chars": 413, "more": True,
            }),
        }]

        gaps = _requested_decompilation_gaps(
            "Analyze and explain one function from sample.dll", messages,
        )

        self.assertTrue(any("char_offset=28" in gap for gap in gaps), gaps)

    def test_recovery_targets_named_pe_export_missing_from_broad_ghidra_inventory(self):
        from agent import _decompilation_recovery_prompt, _ghidra_recovery_actions

        messages = [
            {"role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "lief_pefile",
                "pefile": {"exports": [{"name": "VerQueryValueA", "ordinal": 16}]},
            })},
            {"role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "ghidra_decompile",
                "project_dir": r"C:\temp\ghidra-project",
                "decompile": {"functions": [{"name": "FUN_180001124"}]},
            })},
        ]
        task = "Read the Ghidra pseudocode for VerQueryValueA."

        self.assertEqual(
            _ghidra_recovery_actions(messages, requested_function="VerQueryValueA"),
            {"ghidra_decompile"},
        )
        prompt = _decompilation_recovery_prompt(
            task, messages, ["requested export function pseudocode is missing"],
        )
        self.assertIn("TARGETED EXPORT DECOMPILE", prompt)
        self.assertIn('function="VerQueryValueA"', prompt)

    def test_binary_answer_claims_are_compared_with_parser_evidence(self):
        from agent import _binary_analysis_answer_gaps, _binary_analysis_evidence_summary

        evidence = (
            "Format-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64\n"
            "SHA-256: abc123\nCLR/.NET-Verzeichnis vorhanden: nein (COM Descriptor Directory)\n"
            "Section .text: RVA=0x1000\nSection .pdata: RVA=0x2000\n"
            "Section .rsrc: RVA=0x3000\nImports: kernel32.dll: ReadFile | user32.dll: MessageBoxW"
        )
        answer = (
            "Sections: .text, .rsrc\nImports: Keine expliziten Importe. "
            "Das ist eine native DLL."
        )
        messages = [{"role": "tool", "name": "analyze_binary", "content": evidence}]

        gaps = _binary_analysis_answer_gaps(answer, messages)
        self.assertEqual(len(gaps), 2)
        corrected = _binary_analysis_evidence_summary(evidence, gaps)
        self.assertIn(".text, .pdata, .rsrc", corrected)
        self.assertIn("kernel32.dll, user32.dll", corrected)
        self.assertIn("CLR/.NET-Verzeichnis: nein", corrected)

    def test_managed_claim_is_rejected_when_clr_directory_is_absent(self):
        from agent import _binary_analysis_answer_gaps

        evidence = (
            "Format-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64\n"
            "SHA-256: abc123\nCLR/.NET-Verzeichnis vorhanden: nein (COM Descriptor Directory)\n"
            "Imports: kernel32.dll: ReadFile | user32.dll: MessageBoxW"
        )
        messages = [{"role": "tool", "name": "analyze_binary", "content": evidence}]

        gaps = _binary_analysis_answer_gaps(
            "Das ist eine .NET-Assembly, weil System.Runtime und System.IO importiert werden.",
            messages,
        )

        self.assertTrue(any("Managed/.NET" in gap for gap in gaps), gaps)

        negative = _binary_analysis_answer_gaps("Das ist keine .NET-Assembly.", messages)
        self.assertFalse(any("Managed/.NET" in gap for gap in negative), negative)

        positive = evidence.replace(
            "CLR/.NET-Verzeichnis vorhanden: nein (COM Descriptor Directory)",
            "CLR/.NET-Verzeichnis vorhanden: ja",
        )
        supported = _binary_analysis_answer_gaps(
            "Das ist eine .NET-Assembly.",
            [{"role": "tool", "name": "analyze_binary", "content": positive}],
        )
        self.assertFalse(any("Managed/.NET" in gap for gap in supported), supported)

    def test_mcp_rea_export_and_path_evidence_satisfy_binary_claims(self):
        from agent import _binary_analysis_answer_gaps

        exports = {
            "subject": {
                "name": "version.dll",
                "local_path": r"C:\Windows\System32\version.dll",
            },
            "operation": "inspect_native_exports",
            "normalized_result": {
                "artifact": {"path": r"C:\Windows\System32\version.dll"},
                "export_directory": {"ordinal_base": 1},
                "exports": [{"name": "GetFileVersionInfoW", "ordinal": 9}],
            },
            "locations": [{"kind": "artifact-path", "path": r"C:\Windows\System32\version.dll"}],
        }
        messages = [
            {"role": "tool", "name": "analyze_binary", "content": (
                "Format-Signatur: Windows PE/COFF candidate\n"
                "CLR/.NET-Verzeichnis vorhanden: nein\n"
                "SHA-256: abcdef"
            )},
            {"role": "tool", "name": "mcp__rea__inspect_native_exports",
             "content": "[MCP:rea:inspect_native_exports]\n" + json.dumps(exports)},
        ]

        gaps = _binary_analysis_answer_gaps(
            "Exports: GetFileVersionInfoW. Diese Datei liegt in System32.",
            messages,
        )

        self.assertEqual(gaps, [])

    def test_lief_pefile_nested_exports_satisfy_binary_export_claim(self):
        from agent import _binary_analysis_answer_gaps

        messages = [
            {"role": "tool", "name": "analyze_binary", "content": (
                "Format-Signatur: Windows PE/COFF candidate\n"
                "CLR/.NET-Verzeichnis vorhanden: nein\nSHA-256: abcdef"
            )},
            {"role": "tool", "name": "reverse_toolkit", "content": json.dumps({
                "success": True, "action": "lief_pefile",
                "pefile": {"exports": [
                    {"name": "VerQueryValueA", "ordinal": 16, "forwarder": None},
                ]},
            })},
        ]

        gaps = _binary_analysis_answer_gaps(
            "Die Exporttabelle enthält VerQueryValueA (Ordinal 16).", messages,
        )

        self.assertFalse(any("Exportnamen" in gap for gap in gaps), gaps)

    def test_auth_patch_claim_is_not_inferred_from_script_output_or_pe_parse(self):
        from agent import _binary_analysis_answer_gaps, _binary_analysis_evidence_summary

        evidence = (
            "Format-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64\n"
            "SHA-256: abc123\nCLR/.NET-Verzeichnis vorhanden: nein\n"
            "Section .text: RVA=0x1000\nDatei wurde nicht ausgefuehrt."
        )
        messages = [
            {"role": "tool", "name": "shell_tool",
             "content": "Auth deaktiviert bei Offset 0x1234"},
            {"role": "tool", "name": "analyze_binary", "content": evidence},
        ]
        answer = (
            "Die DLL wurde erfolgreich gepatcht. Auth ist deaktiviert und sie kann "
            "ohne Login verwendet werden."
        )

        gaps = _binary_analysis_answer_gaps(answer, messages)
        corrected = _binary_analysis_evidence_summary(evidence, gaps)

        self.assertTrue(any("Authentifizierung" in gap for gap in gaps), gaps)
        self.assertIn("nicht belegt", corrected)
        self.assertIn("Funktionstest", corrected)
        self.assertNotIn("Parserdaten widersprachen", corrected)

    def test_binary_evidence_correction_preserves_verified_artifacts(self):
        from agent import _binary_analysis_evidence_summary

        evidence = (
            "Format-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64\n"
            "SHA-256: abc123\nSection .text: RVA=0x1000"
        )
        corrected = _binary_analysis_evidence_summary(
            evidence, ["Exportnamen sind nicht belegt."],
            verified_artifacts=["analysis.md"],
        )

        self.assertIn("analysis.md", corrected)
        self.assertIn("Erstellt und erneut gelesen", corrected)

    def test_binary_patch_claim_requires_distinct_before_and_after_hashes(self):
        from agent import _binary_analysis_answer_gaps

        messages = [{
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: sample.dll\nSHA-256: 0123456789abcdef\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }]

        gaps = _binary_analysis_answer_gaps(
            "Die DLL wurde erfolgreich gepatcht.", messages,
        )

        self.assertTrue(any("Vorher-/Nachher-Hash" in gap for gap in gaps), gaps)

    def test_binary_change_claim_accepts_distinct_before_and_after_hashes(self):
        from agent import _binary_analysis_answer_gaps

        messages = [{
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: Wldp.dll\nSHA-256: 0123456789abcdef\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }, {
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: Wldp_modified.dll\nSHA-256: fedcba9876543210\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }]

        gaps = _binary_analysis_answer_gaps(
            "Die DLL-Datei wurde geändert.", messages,
        )

        self.assertFalse(any("Vorher-/Nachher-Hash" in gap for gap in gaps), gaps)

    def test_patch_effect_claim_needs_more_than_different_binary_hashes(self):
        from agent import _binary_analysis_answer_gaps, _binary_analysis_evidence_summary

        messages = [{
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: Wldp.dll\nSHA-256: 0123456789abcdef\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }, {
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: Wldp_modified.dll\nSHA-256: fedcba9876543210\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }]

        gaps = _binary_analysis_answer_gaps(
            "Die DLL wurde erfolgreich gepatcht und funktioniert.", messages,
        )

        self.assertTrue(any("Patchwirkung" in gap for gap in gaps), gaps)
        corrected = _binary_analysis_evidence_summary(messages[-1]["content"], gaps)
        self.assertIn("belegen nur unterschiedliche Bytes", corrected)

    def test_different_hashes_for_unrelated_binaries_do_not_verify_patch(self):
        from agent import _binary_analysis_answer_gaps

        messages = [{
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: first.dll\nSHA-256: 0123456789abcdef\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }, {
            "role": "tool", "name": "analyze_binary",
            "content": (
                "Datei: second.dll\nSHA-256: fedcba9876543210\n"
                "Format-Signatur: Windows PE/COFF candidate"
            ),
        }]

        gaps = _binary_analysis_answer_gaps(
            "Die DLL wurde erfolgreich gepatcht.", messages,
        )

        self.assertTrue(any("Vorher-/Nachher-Hash" in gap for gap in gaps), gaps)

    def test_binary_prompt_requires_evidence_for_system_dll_installation_claims(self):
        from agent import SYSTEM_PROMPT

        self.assertIn("Dateinamen allein", SYSTEM_PROMPT)
        self.assertIn("Authentifizierungswirkung", SYSTEM_PROMPT)
        self.assertIn("keine .NET-Imports", SYSTEM_PROMPT)

    async def test_duplicate_successful_analysis_forces_a_tool_free_answer(self):
        from agent import Agent, SYSTEM_PROMPT

        task = (
            "Read-only static analysis of Wldp.dll: determine native versus .NET. "
            "Do not change files."
        )

        class RepeatingModel:
            def __init__(self):
                self.calls = 0
                self.tool_counts = []

            async def stream_chat(self, **kwargs):
                self.calls += 1
                tools = kwargs.get("tools") or []
                self.tool_counts.append(len(tools))
                if tools:
                    yield {
                        "kind": "tool", "id": f"analysis-{self.calls}",
                        "name": "analyze_binary", "arguments": {"path": "Wldp.dll"},
                    }
                else:
                    yield {"kind": "content", "text": (
                        "The parser reports x64 PE and CLR/.NET directory absent; "
                        "therefore this is a native DLL."
                    )}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        model = RepeatingModel()
        evidence = (
            "Format-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64\n"
            "CLR/.NET-Verzeichnis vorhanden: nein (COM Descriptor Directory)\n"
            "Section .text: RVA=0x1000"
        )
        with tempfile.TemporaryDirectory() as temp, patch(
            "agent.run_tool", return_value=(True, evidence),
        ):
            agent = Agent(
                model, Workspace(temp), "test", call_timeout=3,
                tool_filter=frozenset({"analyze_binary"}), no_knowledge=True,
            )
            events = [event async for event in agent._run(
                [{"role": "system", "content": SYSTEM_PROMPT},
                 {"role": "user", "content": task}],
                task, allow_reflect=False,
            )]

        final = next((event for event in events if event.get("type") == "final"), None)
        self.assertIsNotNone(final, events)
        self.assertIn("native DLL", final["text"])
        self.assertEqual(model.calls, 3)
        self.assertEqual(model.tool_counts[-1], 0)
        self.assertEqual(
            sum(event.get("type") == "tool_start" for event in events), 1,
        )

    async def test_live_answer_with_false_pe_sections_and_imports_is_corrected(self):
        from agent import Agent, SYSTEM_PROMPT

        task = "Read-only static PE analysis of sample.dll; report its sections and imports."
        evidence = (
            "Format-Signatur: Windows PE/COFF candidate\nPE-Architektur: x64\n"
            "SHA-256: abc123\nCLR/.NET-Verzeichnis vorhanden: nein (COM Descriptor Directory)\n"
            "Section .text: RVA=0x1000\nSection .pdata: RVA=0x2000\n"
            "Section .rsrc: RVA=0x3000\nImports: kernel32.dll: ReadFile | user32.dll: MessageBoxW\n"
            "Datei wurde nicht ausgefuehrt."
        )

        class Model:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                if kwargs.get("tools"):
                    yield {"kind": "tool", "id": "analyze", "name": "analyze_binary",
                           "arguments": {"path": "sample.dll"}}
                else:
                    yield {"kind": "content", "text": (
                        "Sections: .text, .rsrc\nImports: Keine expliziten Importe. "
                        "Das ist eine native DLL."
                    )}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp, patch(
            "agent.run_tool", return_value=(True, evidence),
        ):
            agent = Agent(
                Model(), Workspace(temp), "test", call_timeout=3,
                tool_filter=frozenset({"analyze_binary"}), no_knowledge=True,
            )
            events = [event async for event in agent._run(
                [{"role": "system", "content": SYSTEM_PROMPT},
                 {"role": "user", "content": task}],
                task, allow_reflect=False,
            )]

        final = next(event for event in events if event.get("type") == "final")
        self.assertIn(".text, .pdata, .rsrc", final["text"])
        self.assertIn("kernel32.dll, user32.dll", final["text"])
        self.assertIn("Parserdaten widersprachen", final["text"])


if __name__ == "__main__":
    unittest.main()

