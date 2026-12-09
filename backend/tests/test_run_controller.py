import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_controller import AgentRunController, RunPhase


class AgentRunControllerTests(unittest.TestCase):
    def test_action_must_be_observed_before_next_action(self):
        run = AgentRunController(max_recoveries=1)

        action_id = run.begin_action("write_file", {"path": "app.py", "content": "x"})
        with self.assertRaises(ValueError):
            run.begin_action("run_tests", {"path": "."})

        run.observe_action(action_id, "write_file", ok=True, output="created", changed_paths=["app.py"])
        self.assertEqual(run.phase, RunPhase.OBSERVING)
        self.assertTrue(run.actions[-1].progress)

    def test_finish_after_successful_model_recovery_completes(self):
        run = AgentRunController(max_recoveries=2)
        self.assertEqual(run.observe_model_error("timeout", "Zeitlimit"), "recover")
        self.assertEqual(run.phase, RunPhase.RECOVERING)

        self.assertTrue(run.finish(tests_passed=True, build_passed=None, gaps=[]))
        self.assertEqual(run.phase, RunPhase.COMPLETED)

    def test_repeated_tool_error_grants_one_recovery_then_blocks(self):
        run = AgentRunController(max_recoveries=1)
        for expected in ("observed", "recover", "blocked"):
            action_id = run.begin_action("run_tests", {"path": "tests"})
            decision = run.observe_action(
                action_id, "run_tests", ok=False,
                output="TESTS FEHLGESCHLAGEN: test_game.test_move",
            )
            self.assertEqual(decision, expected)

    def test_unknown_ui_action_variants_share_one_recovery_budget(self):
        run = AgentRunController(max_recoveries=1)
        for action, expected in zip(
            ("run_tests", "run_script", "run_shell"),
            ("observed", "recover", "blocked"),
        ):
            action_id = run.begin_action("ui_control", {"action": action})
            decision = run.observe_action(
                action_id, "ui_control", ok=False,
                output=(f"Unbekannte UI-Aktion: {action}. ui_control steuert nur "
                        "die Oberflaeche; Programme/Skripte laufen ueber shell_tool."),
            )
            self.assertEqual(decision, expected)

    def test_repeated_error_in_tool_batch_is_not_hidden_by_other_changing_errors(self):
        run = AgentRunController(max_recoveries=1)
        batches = (
            [("read_file", "permission denied"), ("run_tests", "AssertionError: A")],
            [("read_file", "permission denied"), ("run_tests", "AssertionError: B")],
            [("read_file", "permission denied"), ("run_tests", "AssertionError: C")],
        )

        for errors, expected in zip(batches, ("observed", "recover", "blocked")):
            action_id = run.begin_action("tool_batch", {"tools": [name for name, _ in errors]})
            decision = run.observe_action(
                action_id, "tool_batch", ok=False, output="multiple tool failures",
                errors=errors,
            )
            self.assertEqual(decision, expected)

    def test_read_only_success_does_not_clear_repeated_tool_error(self):
        run = AgentRunController(max_recoveries=1)
        error = [("read_file", "Datei nicht gefunden: src/missing.py")]

        action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
        self.assertEqual(run.observe_action(
            action_id, "tool_batch", ok=False, output="read failed", errors=error,
        ), "observed")

        action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
        self.assertEqual(run.observe_action(
            action_id, "tool_batch", ok=True, output="another file was read",
        ), "observed")

        action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
        self.assertEqual(run.observe_action(
            action_id, "tool_batch", ok=False, output="read failed again", errors=error,
        ), "recover")

    def test_stuck_nudge_names_tool_and_latest_error_once(self):
        run = AgentRunController(max_recoveries=1)
        detail = "FEHLER: Ersetzung abgelehnt: alter Text kommt 0-mal vor."
        errors = [("replace_in_file", detail)]
        self.assertIsNone(run.take_stuck_nudge())

        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {"tools": ["replace_in_file"]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="tool failed", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge()
        self.assertIsNotNone(nudge)
        self.assertIn("replace_in_file", nudge)
        self.assertIn("0-mal vor", nudge)
        self.assertIsNone(run.take_stuck_nudge(), "Nudge darf nur einmal injiziert werden.")

        # Replace-0-mal-Fehler haben bewusst eine zweite Recovery-Chance;
        # der konkrete Nudge bleibt aber einmalig.
        for expected in ("recover", "blocked"):
            action_id = run.begin_action("tool_batch", {"tools": ["replace_in_file"]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="tool failed", errors=errors,
            ), expected)
        self.assertIsNone(run.take_stuck_nudge())

    def test_stuck_nudge_compares_distinct_recovery_paths_before_retrying(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_file", "Datei nicht gefunden: src/missing.py")]
        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="read failed", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge()
        self.assertIn("Option A", nudge)
        self.assertIn("Option B", nudge)
        for factor in ("erwarteten Fortschritt", "Aufwand", "Voraussetzungen"):
            self.assertIn(factor, nudge)
        self.assertIn("fuehre nur diesen aus", nudge)

    def test_stuck_nudge_lists_concrete_alternatives_from_offered_tools(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_file", "Datei nicht gefunden: src/missing.py")]
        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="read failed", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge(available_tools=[
            "read_file", "list_dir", "search_files",
        ])
        self.assertIn("Option A", nudge)
        self.assertIn("Option B", nudge)
        self.assertIn("list_dir", nudge)
        self.assertIn("search_files", nudge)
        self.assertIn("Gezielte Fehlerkorrektur", nudge)

    def test_stuck_nudge_filters_alternatives_for_the_observed_failure(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_file", "Datei nicht gefunden: src/missing.py")]
        failed_args = {"tools": ["read_file"], "arguments": [{"path": "src/missing.py"}]}
        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", failed_args)
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="not found", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge(available_tools=[
            "read_file", "list_dir", "glob_files", "browser_control", "write_file",
        ])

        self.assertIn("list_dir", nudge)
        self.assertIn("glob_files", nudge)
        alternative_section = nudge.split("Option B", 1)[1].split("Vergleiche", 1)[0]
        self.assertNotIn("browser_control", alternative_section)
        self.assertNotIn("write_file", alternative_section)

    def test_recovery_action_records_choice_from_actual_tool_and_arguments(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_file", "Datei nicht gefunden: src/missing.py")]
        failed_args = {"tools": ["read_file"], "arguments": [{"path": "src/missing.py"}]}
        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", failed_args)
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="not found", errors=errors,
            ), expected)
        run.take_stuck_nudge(available_tools=["read_file", "list_dir", "glob_files"])

        action_id = run.begin_action("tool_batch", {
            "tools": ["read_file"], "arguments": [{"path": "src/app.py"}],
        })
        run.observe_action(action_id, "tool_batch", ok=True, output="read", changed_paths=["src/app.py"])
        self.assertEqual(run.actions[-1].recovery_path, "A")

        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", failed_args)
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="not found", errors=errors,
            ), expected)
        run.take_stuck_nudge(available_tools=["read_file", "list_dir", "glob_files"])
        action_id = run.begin_action("tool_batch", {
            "tools": ["glob_files"], "arguments": [{"pattern": "src/**/*.py"}],
        })
        run.observe_action(action_id, "tool_batch", ok=True, output="found", changed_paths=["src/app.py"])
        self.assertEqual(run.actions[-1].recovery_path, "B")

    def test_stuck_nudge_only_recommends_tools_offered_in_current_round(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("mcp__rea__list_procedures", "No app is open")]
        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {"tools": [errors[0][0]]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="tool failed", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge(available_tools=[
            "mcp__rea__open_binary", "mcp__rea__list_procedures",
        ])
        self.assertIn("mcp__rea__open_binary", nudge)
        self.assertNotIn("read_file", nudge)

    def test_stuck_nudge_does_not_invent_fallback_when_no_tools_are_offered(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_file", "file not found")]
        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {"tools": [errors[0][0]]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="tool failed", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge(available_tools=[])
        self.assertIn("KEINE", nudge)
        self.assertNotIn("read_file bzw.", nudge)

    def test_read_json_shape_failure_gets_the_corrected_same_tool_action(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_json", "JSON-Pfad '$' ist kein Array (dict).")]

        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {
                "tools": ["read_json"],
                "arguments": [{"path": "decompile.json", "array_path": "$"}],
            })
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False,
                output="read_json failed", errors=errors,
            ), expected)

        nudge = run.take_stuck_nudge(available_tools=["read_json", "read_file"])

        self.assertIn("read_json", nudge)
        self.assertIn("ohne array_path", nudge)
        self.assertIn("dieselbe Datei", nudge)
        self.assertNotIn("Option B", nudge)

        run.begin_action("tool_batch", {
            "tools": ["read_json"],
            "arguments": [{"path": "decompile.json"}],
        })
        self.assertEqual(run.last_recovery_path, "A")

    def test_targeted_tool_recovery_replaces_generic_stuck_nudge(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("mcp__rea__list_procedures", "No app is open")]

        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {
                "tools": ["mcp__rea__list_procedures"],
            })
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False,
                output="REA call failed", errors=errors,
            ), expected)

        guidance = (
            "REA-SESSION-RECOVERY: Rufe zuerst open_binary mit dem konkreten absoluten "
            "Dateipfad auf und setze danach dasselbe Analyseziel fort."
        )
        nudge = run.take_stuck_nudge(
            available_tools=["mcp__rea__open_binary", "mcp__rea__list_procedures"],
            recovery_guidance={"mcp__rea__list_procedures": guidance},
        )

        self.assertIn(guidance, nudge)
        self.assertIn("mcp__rea__open_binary", nudge)
        self.assertNotIn("Option A", nudge)
        self.assertNotIn("Option B", nudge)

    def test_successful_action_arms_a_new_stuck_nudge(self):
        run = AgentRunController(max_recoveries=1)
        errors = [("read_file", "permission denied")]

        for _ in range(2):
            action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
            run.observe_action(action_id, "tool_batch", ok=False, output="failed", errors=errors)
        self.assertIsNotNone(run.take_stuck_nudge())

        action_id = run.begin_action("read_file", {"path": "app.py"})
        self.assertEqual(run.observe_action(
            action_id, "read_file", ok=True, output="datei gelesen", changed_paths=["app.py"],
        ), "progress")

        for expected in ("observed", "recover"):
            action_id = run.begin_action("tool_batch", {"tools": ["read_file"]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output="failed", errors=errors,
            ), expected)
        self.assertIsNotNone(run.take_stuck_nudge())

    def test_alternating_successful_actions_get_one_recovery_then_block(self):
        run = AgentRunController(max_recoveries=1)
        sequence = (
            ("read_file", {"path": "a.py"}, "same A result"),
            ("grep", {"pattern": "needle"}, "same B result"),
        ) * 3
        decisions = []

        for tool, arguments, output in sequence:
            action_id = run.begin_action("tool_batch", {"tool": tool, **arguments})
            decisions.append(run.observe_action(
                action_id, "tool_batch", ok=True,
                output=f"{tool}:{output}",
            ))

        self.assertEqual(decisions[:5], ["observed"] * 5)
        self.assertEqual(decisions[5], "recover")
        action_id = run.begin_action("tool_batch", {
            "tool": "read_file", "path": "a.py",
        })
        self.assertEqual(run.observe_action(
            action_id, "tool_batch", ok=True, output="read_file:same A result",
        ), "blocked")

    def test_alternating_actions_with_changed_observations_are_not_stuck(self):
        run = AgentRunController(max_recoveries=1)
        sequence = (
            ("read_file", "a.py"), ("grep", "needle"),
            ("read_file", "a.py"), ("grep", "needle"),
            ("read_file", "a.py"), ("grep", "needle"),
        )

        for index, (tool, target) in enumerate(sequence):
            action_id = run.begin_action("tool_batch", {"tool": tool, "target": target})
            decision = run.observe_action(
                action_id, "tool_batch", ok=True,
                output=f"{tool}:result {index}",
            )

        self.assertEqual(decision, "observed")

    def test_repeated_successful_action_ignores_changing_rea_evidence_ids(self):
        run = AgentRunController(max_stagnation_recoveries=1)
        decisions = []
        for evidence_id in ("ev_123", "ev_456", "ev_789"):
            action_id = run.begin_action("tool_batch", {
                "tools": ["mcp__rea__open_binary"],
                "arguments": [{"path": "E:/sample.dll"}],
            })
            decisions.append(run.observe_action(
                action_id, "tool_batch", ok=True,
                output=(f'{{"evidence_id":"{evidence_id}",'
                        '"sha256":"abc","status":"opened"}'),
            ))

        self.assertEqual(decisions, ["observed", "observed", "recover"])
        action_id = run.begin_action("tool_batch", {
            "tools": ["mcp__rea__open_binary"],
            "arguments": [{"path": "E:/sample.dll"}],
        })
        self.assertEqual(run.observe_action(
            action_id, "tool_batch", ok=True,
            output='{"evidence_id":"ev_000","sha256":"abc","status":"opened"}',
        ), "blocked")

    def test_repeated_action_with_new_semantic_result_is_progress_for_detector(self):
        run = AgentRunController(max_stagnation_recoveries=1)
        for value in ("first", "second", "third"):
            action_id = run.begin_action("tool_batch", {
                "tools": ["mcp__rea__read_function"],
                "arguments": [{"function": "FUN_1"}],
            })
            decision = run.observe_action(
                action_id, "tool_batch", ok=True,
                output=f'{{"evidence_id":"ev_{value}","pseudocode":"{value}"}}',
            )
        self.assertEqual(decision, "observed")

    def test_repeated_five_step_rea_cycle_with_new_evidence_ids_is_stopped(self):
        run = AgentRunController(max_stagnation_recoveries=1)
        cycle = (
            ("mcp__rea__open_binary", {"path": "E:/sample.dll"}, "opened"),
            ("mcp__rea__inspect_pe_imports", {}, "imports"),
            ("mcp__rea__inspect_pe_certificates", {}, "certificates"),
            ("mcp__rea__inspect_native_exports", {}, "exports"),
            ("mcp__rea__list_documents", {}, "documents"),
        )
        decisions = []
        for round_index in range(2):
            for name, arguments, result in cycle:
                action_id = run.begin_action("tool_batch", {
                    "tools": [name], "arguments": [arguments],
                })
                decisions.append(run.observe_action(
                    action_id, "tool_batch", ok=True,
                    output=(f'{{"evidence_id":"ev_{round_index}_{result}",'
                            f'"result":"{result}"}}'),
                ))
        self.assertEqual(decisions[-1], "recover")

        for name, arguments, result in cycle:
            action_id = run.begin_action("tool_batch", {
                "tools": [name], "arguments": [arguments],
            })
            decision = run.observe_action(
                action_id, "tool_batch", ok=True,
                output=f'{{"evidence_id":"ev_2_{result}","result":"{result}"}}',
            )
        self.assertEqual(decision, "blocked")

    def test_repeated_edit_error_ignores_changing_nearest_source_excerpt(self):
        run = AgentRunController(max_recoveries=1)
        outputs = (
            'replace_in_file: FEHLER: Ersetzung abgelehnt: alter Text kommt 0-mal vor. '
            'Aehnlicher Abschnitt, tatsaechlicher Dateiinhalt: 33: def list_tasks(tasks):',
            'replace_in_file: FEHLER: Ersetzung abgelehnt: alter Text kommt 0-mal vor. '
            'Aehnlicher Abschnitt, tatsaechlicher Dateiinhalt: 34:     return tasks',
            'replace_in_file: FEHLER: Ersetzung abgelehnt: alter Text kommt 0-mal vor. '
            'Aehnlicher Abschnitt, tatsaechlicher Dateiinhalt: 33: def list_tasks(tasks):',
            'replace_in_file: FEHLER: Ersetzung abgelehnt: alter Text kommt 0-mal vor. '
            'Aehnlicher Abschnitt, tatsaechlicher Dateiinhalt: 32: def list_tasks(tasks):',
        )

        for output, expected in zip(
            outputs, ("observed", "recover", "recover", "blocked"),
        ):
            action_id = run.begin_action("tool_batch", {"tools": ["replace_in_file"]})
            self.assertEqual(run.observe_action(
                action_id, "tool_batch", ok=False, output=output,
            ), expected)

    def test_test_progress_tracks_failed_and_passed_test_sets(self):
        run = AgentRunController()

        self.assertEqual(run.observe_tests({"test_a", "test_b"}, {"test_c"}), "progress")
        self.assertEqual(run.observe_tests({"test_a"}, {"test_b", "test_c"}), "progress")
        self.assertEqual(run.observe_tests({"test_a"}, {"test_b", "test_c"}), "stagnant")
        self.assertEqual(run.observe_tests({"test_a"}, {"test_b", "test_c"}), "blocked")

    def test_changed_failure_cause_counts_as_test_progress(self):
        run = AgentRunController()
        failed = {"test_list_tasks"}

        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: expected list, got str",
        ), "progress")
        self.assertEqual(run.observe_tests(
            failed, set(), "KeyError: 'text'",
        ), "progress")
        self.assertEqual(run.observe_tests(
            failed, set(), (
                'Traceback (most recent call last):\n'
                '  File "C:\\Temp\\run-1\\task_tracker.py", line 39, in list_tasks\n'
                "KeyError: 'text'"
            ),
        ), "stagnant")
        self.assertEqual(run.observe_tests(
            failed, set(), (
                'Traceback (most recent call last):\n'
                '  File "D:\\Temp\\run-2\\task_tracker.py", line 52, in list_tasks\n'
                "KeyError: 'text'"
            ),
        ), "blocked")

    def test_changed_assertion_context_does_not_hide_same_test_and_assertion(self):
        run = AgentRunController()
        failed = {"test_search"}

        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: 'Python Guide' != 'Python Guide'\nline 18",
        ), "progress")
        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: 'Python Guide' != 'Python Guide'\nline 31",
        ), "stagnant")
        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: 'Python Guide' != 'Python Guide'\nline 44",
        ), "blocked")

    def test_test_only_edits_do_not_reset_failure_stagnation(self):
        run = AgentRunController()
        failed = {"test_search"}

        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: expected result A", product_revision=0,
        ), "progress")
        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: expected result B", product_revision=0,
        ), "stagnant")
        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: expected result C", product_revision=0,
        ), "blocked")

    def test_product_revision_allows_changed_failure_to_count_as_progress(self):
        run = AgentRunController()
        failed = {"test_search"}

        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: expected A", product_revision=1,
        ), "progress")
        self.assertEqual(run.observe_tests(
            failed, set(), "AssertionError: expected B", product_revision=2,
        ), "progress")

    def test_repeated_model_error_uses_shared_recovery_budget(self):
        run = AgentRunController(max_model_recoveries=1)

        self.assertEqual(run.observe_model_error("token_limit", "cut off"), "recover")
        self.assertEqual(run.observe_model_error("token_limit", "cut off again"), "blocked")

        fresh_run = AgentRunController(max_model_recoveries=1)
        self.assertEqual(fresh_run.observe_model_error("token_limit", "cut off"), "recover")
        fresh_run.observe_model_success()
        self.assertEqual(fresh_run.observe_model_error("token_limit", "cut off again"), "recover")

    def test_completion_requires_passed_verification_and_no_gaps(self):
        run = AgentRunController()

        self.assertFalse(run.finish(tests_passed=False, build_passed=True, gaps=[]))
        self.assertEqual(run.phase, RunPhase.BLOCKED)

        fresh_run = AgentRunController()
        self.assertTrue(fresh_run.finish(tests_passed=True, build_passed=True, gaps=[]))
        self.assertEqual(fresh_run.phase, RunPhase.COMPLETED)

    def test_agent_can_continue_work_after_successful_test_verification(self):
        run = AgentRunController()
        test_action = run.begin_action("tool_batch", {"tools": ["run_tests"]})
        run.observe_action(test_action, "tool_batch", ok=True, output="tests passed")
        self.assertEqual(run.observe_tests(set(), {"test_example"}), "passed")
        self.assertEqual(run.phase, RunPhase.VERIFYING)

        action_id = run.begin_action("tool_batch", {"tools": ["write_file"]})

        self.assertEqual(action_id, 2)
        self.assertEqual(run.phase, RunPhase.ACTING)

    def test_invalid_phase_transition_is_rejected(self):
        run = AgentRunController()

        with self.assertRaises(ValueError):
            run.transition(RunPhase.OBSERVING)


if __name__ == "__main__":
    unittest.main()
