from __future__ import annotations

import sys
import os
import json
import hashlib
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from active_task import ActiveTaskJournal, _compact_task_context


class ActiveTaskJournalTests(unittest.TestCase):
    def test_context_compaction_without_run_log_preserves_latest_continuation(self):
        content = (
            "# Aktiver Arbeitsauftrag\n\n"
            + "Auftrag " * 120
            + "\n## Abnahmekriterien\n\n"
            + "Kriterium " * 100
            + "\n## Offener Plan\n\n- [ ] Offener Schritt " + "p" * 500
            + "\n## Naechster offener Schritt\n\nNaechster Schritt " + "n" * 500
            + "\n## Fortsetzungen\n\n" + "Alte Fortsetzung " * 40
            + "\nNEUE_FORTSETZUNG_MUSS_ERHALTEN_BLEIBEN"
        )

        compacted = _compact_task_context(content, 1000)

        self.assertLessEqual(len(compacted), 1000)
        self.assertIn("NEUE_FORTSETZUNG_MUSS_ERHALTEN_BLEIBEN", compacted)

    def test_context_compaction_keeps_each_priority_section_within_small_budget(self):
        content = (
            "# Auftrag\n" + "A" * 500
            + "\n## Abnahmekriterien\nCRITERION_MARKER " + "B" * 500
            + "\n## Offener Plan\n- [ ] PLAN_MARKER " + "C" * 900
            + "\n## Naechster offener Schritt\nNEXT_MARKER " + "D" * 500
            + "\n## Fortsetzungen\n" + "E" * 500 + " CONTINUATION_MARKER"
        )

        compacted = _compact_task_context(content, 1000)

        self.assertLessEqual(len(compacted), 1000)
        for marker in (
            "CRITERION_MARKER", "PLAN_MARKER", "NEXT_MARKER",
            "## Fortsetzungen", "CONTINUATION_MARKER",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, compacted)

    def test_context_compaction_preserves_completed_and_open_plan_items(self):
        content = (
            "# Aktiver Arbeitsauftrag\n"
            + "Auftrag " * 100
            + "\n## Abnahmekriterien\n"
            + "Kriterium " * 80
            + "\n## Offener Plan\n"
            "- [x] ABGESCHLOSSEN\n"
            "- [~] IN_ARBEIT_MARKER\n"
            "- [ ] ALS_NAECHSTES_MARKER\n"
            + "Zusatz " * 300
            + "\n## Laufprotokoll\n"
            + "Werkzeugbeleg " * 300
        )

        compacted = _compact_task_context(content, 1000)

        self.assertLessEqual(len(compacted), 1000)
        self.assertIn("ABGESCHLOSSEN", compacted)
        self.assertIn("IN_ARBEIT_MARKER", compacted)
        self.assertIn("ALS_NAECHSTES_MARKER", compacted)

    def test_project_scopes_isolate_active_task_context_in_shared_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            project_a = ActiveTaskJournal(temp, scope_id="project-a")
            project_b = ActiveTaskJournal(temp, scope_id="project-b")
            task = "Analysiere E:/sample/core.dll und notiere den Befund."

            project_a.start(task, "run-a")
            with project_a.path.open("a", encoding="utf-8") as handle:
                handle.write("\nBeleg aus Projekt A: nur fuer Chat A.\n")
            project_b.start(task, "run-b")

            self.assertNotEqual(project_a.path, project_b.path)
            self.assertIn("Beleg aus Projekt A", project_a.context_for(task))
            self.assertNotIn("Beleg aus Projekt A", project_b.context_for(task))

    def test_goal_note_is_created_and_same_goal_resumes_without_resetting_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = (
                "SLASH-BEFEHL /goal (builtin)\n\n"
                "Nutzerargumente fuer diesen Slash-Befehl:\nBuild a sample app"
            )

            journal.start(task, "run-1")
            path = Path(temp) / ".infliction" / "ACTIVE_TASK.md"
            original = path.read_text(encoding="utf-8")
            self.assertIn("Build a sample app", original)
            self.assertIn("## Offener Plan", original)

            path.write_text(original.replace("- [ ]", "- [x]", 1), encoding="utf-8")
            journal.start(task, "run-2")

            resumed = path.read_text(encoding="utf-8")
            self.assertIn("- [x]", resumed)
            self.assertIn("run-2", resumed)

    def test_goal_journal_records_tool_observations_and_incomplete_finish(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "SLASH-BEFEHL /goal (builtin)\n\nNutzerargumente fuer diesen Slash-Befehl:\nBuild app"
            journal.start(task, "run-1")
            journal.record_tool("read_file", True)
            journal.finish("run-1", "incomplete", 2, "Pruefung fehlt")

            note = (Path(temp) / ".infliction" / "ACTIVE_TASK.md").read_text(encoding="utf-8")
            self.assertIn("read_file", note)
            self.assertIn("incomplete", note)
            self.assertIn("Pruefung fehlt", note)

    def test_tool_journal_keeps_safe_arguments_and_result_metadata_not_raw_output(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere src/app.py und protokolliere den Befund."
            journal.start(task, "run-1")
            output = json.dumps({
                "success": True, "path": "src/app.py", "next_offset": 20,
                "returned": 20, "more": True,
                "status": "token=PRIVATE_STATUS_MARKER",
                "content": "PRIVATE_SOURCE_MARKER",
            })

            journal.record_tool(
                "reverse_toolkit", True, output,
                arguments={
                    "action": "list_procedures", "path": "src/app.py",
                    "offset": 0, "limit": 20, "content": "PRIVATE_ARGUMENT_MARKER",
                },
            )

            note = journal.path.read_text(encoding="utf-8")

        self.assertIn("list_procedures", note)
        self.assertIn("next_offset", note)
        self.assertIn("20", note)
        self.assertIn("preview_sha256", note)
        self.assertNotIn("PRIVATE_SOURCE_MARKER", note)
        self.assertNotIn("PRIVATE_ARGUMENT_MARKER", note)
        self.assertNotIn("PRIVATE_STATUS_MARKER", note)

    def test_tool_journal_retains_oversized_output_artifact_pointer(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            journal.start("Analysiere ein großes Werkzeugergebnis.", "run-1")
            output = json.dumps({
                "success": True,
                "truncated": True,
                "output_artifact": {
                    "path": ".infliction/tool-output/abc123.json",
                    "format": "json",
                    "sha256": "a" * 64,
                    "bytes": 12345,
                    "characters": 12000,
                    "redacted": True,
                },
            })

            journal.record_tool("reverse_toolkit", True, output)

            note = journal.path.read_text(encoding="utf-8")

        self.assertIn(".infliction/tool-output/abc123.json", note)
        self.assertIn("\"sha256\": \"" + "a" * 64, note)
        self.assertIn("\"format\": \"json\"", note)
        self.assertIn("\"bytes\": 12345", note)
        self.assertIn("\"redacted\": true", note)

    def test_oversized_tool_artifact_is_indexed_for_task_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere ein großes Werkzeugergebnis."
            journal.start(task, "run-1")
            relative = ".infliction/tool-output/result.json"
            artifact_path = Path(temp) / relative
            artifact_path.parent.mkdir(parents=True)
            artifact_path.write_text('{"complete": true}', encoding="utf-8")
            digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
            output = json.dumps({
                "success": True,
                "truncated": True,
                "output_artifact": {
                    "path": relative,
                    "format": "json",
                    "sha256": digest,
                    "bytes": artifact_path.stat().st_size,
                    "characters": 18,
                    "redacted": False,
                },
            })

            self.assertTrue(journal.record_tool_output_artifact(output, run_id="run-1"))
            context = ActiveTaskJournal(temp).context_for(task, max_chars=1000)

        self.assertIn(relative, context)
        self.assertIn("SHA-256 unverändert", context)

    def test_recent_artifacts_survive_small_resume_context_before_old_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Prüfe viele gespeicherte Analyseartefakte."
            journal.start(task, "run-1")
            for index in range(15):
                relative = f".infliction/tool-output/result-{index:02d}.json"
                artifact = Path(temp) / relative
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_text(json.dumps({"index": index}), encoding="utf-8")
                self.assertTrue(journal.record_artifact("tool_output", relative))

            context = ActiveTaskJournal(temp).context_for(task, max_chars=1000)

        self.assertIn("result-14.json", context)

    def test_finish_updates_active_status_instead_of_leaving_it_open(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere die Projektlogs und behebe den Fehler."
            journal.start(task, "run-1")

            journal.finish("run-1", "paused", 1, "Fortsetzung erforderlich")

            note = journal.path.read_text(encoding="utf-8")
            self.assertIn("**Status:** paused", note)
            self.assertNotIn("**Status:** offen", note)
            self.assertIn("Fortsetzung erforderlich", note)

    def test_finish_redacts_credentials_from_saved_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere die lokale Konfiguration und dokumentiere den Befund."
            journal.start(task, "run-1")

            journal.finish(
                "run-1", "completed", 0,
                "API_KEY=topsecret Authorization: Bearer bearer-secret "
                "https://example.test/?token=url-secret "
                '{"api_key":"json-secret","authorization":"Bearer json-bearer-secret"}',
            )

            note = journal.path.read_text(encoding="utf-8")

        for secret in (
            "topsecret", "bearer-secret", "url-secret", "json-secret",
            "json-bearer-secret",
        ):
            self.assertNotIn(secret, note)
        self.assertIn("API_KEY=[redacted]", note)

    def test_resuming_finished_goal_marks_it_in_progress_and_keeps_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere die Projektlogs und behebe den Fehler."
            journal.start(task, "run-1")
            with journal.path.open("a", encoding="utf-8") as handle:
                handle.write("\nBeleg: Regressionstest bestanden.\n")
            journal.finish("run-1", "completed", 0)

            journal.start(task, "run-2")

            note = journal.path.read_text(encoding="utf-8")
            self.assertIn("**Status:** in_progress", note)
            self.assertIn("Beleg: Regressionstest bestanden.", note)

    def test_failed_tool_journal_keeps_a_safe_recovery_category(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere die Projektlogs und behebe den Fehler."
            journal.start(task, "run-1")
            journal.record_tool(
                "reverse_toolkit", False,
                "MCP invalid_input: wrong schema; token=secret-value",
            )

            note = journal.path.read_text(encoding="utf-8")

            self.assertIn("reverse_toolkit", note)
            self.assertIn("ungueltige Werkzeugparameter", note)
            self.assertNotIn("secret-value", note)
            self.assertNotIn("wrong schema", note)

    def test_task_queue_claim_and_completion_survive_active_task_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Implementiere und verifiziere ein lokales Dashboard."
            journal.start(task, "run-1")
            journal.record_tool(
                "task_tool", True, "Task T0042 übernommen: [GOAL] Dashboard",
                arguments={"action": "claim"},
            )

            claimed = journal.context_for(task)
            self.assertIn("T0042", claimed)
            self.assertIn("in_progress", claimed)

            journal.record_tool(
                "task_tool", True, "Task T0042 abgeschlossen",
                arguments={"action": "done", "task_id": "T0042"},
            )
            resumed = ActiveTaskJournal(temp)
            resumed.start(task, "run-2")

            context = resumed.context_for(task)
            self.assertIn("T0042", context)
            self.assertIn("completed", context)
            self.assertNotIn("[GOAL] Dashboard", context)
    def test_resume_hydrates_linked_task_from_current_queue_state(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Implementiere und verifiziere ein lokales Dashboard."
            journal.start(task, "run-1")
            journal.record_tool(
                "task_tool", True, "Task T0007 übernommen: [GOAL] Dashboard",
                arguments={"action": "claim"},
            )

            context = journal.context_for(task, queue_tasks={
                "T0007": {
                    "title": "[GOAL] Dashboard", "status": "in_progress",
                    "source_request": "Build a local dashboard and run checks.",
                    "requirements": ["Implement dashboard", "Run checks"],
                    "acceptance_criteria": [{
                        "id": "C0001", "text": "Dashboard check passes",
                        "status": "pending", "verification": {
                            "tool": "run_project_check", "contains": "CHECK PASSED",
                        },
                    }],
                },
            })

            self.assertIn('"status": "in_progress"', context)
            self.assertIn("Build a local dashboard and run checks.", context)
            self.assertIn("Dashboard check passes", context)
            self.assertIn("run_project_check", context)
    def test_queue_resume_keeps_goal_and_active_tasks_ahead_of_recent_completed_tasks(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Fuehre das Dashboard-Goal bis zu den Kriterien fort."
            journal.start(task, "run-1")
            tasks = {}
            for number in range(1, 13):
                task_id = f"T{number:04d}"
                journal.record_tool(
                    "task_tool", True, f"Task {task_id} übernommen",
                    arguments={"action": "claim", "task_id": task_id},
                )
                if number > 1:
                    journal.record_tool(
                        "task_tool", True, f"Task {task_id} abgeschlossen",
                        arguments={"action": "done", "task_id": task_id},
                    )
                tasks[task_id] = {
                    "title": "[GOAL] Dashboard" if number == 1 else f"Schritt {number}",
                    "is_goal": number == 1,
                    "status": "in_progress" if number == 1 else "completed",
                }

            context = journal.context_for(task, queue_tasks=tasks)

            self.assertIn("Task T0001", context)
            self.assertIn("[GOAL] Dashboard", context)
            self.assertIn("T0001", context)
            self.assertIn("Queue-Seiten", context)
            self.assertIn("next_offset", context)
    def test_queue_resume_recovers_old_parent_goal_from_recent_children(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Setze das Dashboard-Goal weiter fort."
            journal.start(task, "run-1")
            tasks = {
                "T0001": {
                    "title": "[GOAL] Dashboard", "is_goal": True,
                    "status": "in_progress",
                },
            }
            for number in range(1, 42):
                task_id = f"T{number:04d}"
                journal.record_tool(
                    "task_tool", True, f"Task {task_id} übernommen",
                    arguments={"action": "claim", "task_id": task_id},
                )
                if number > 1:
                    tasks[task_id] = {
                        "title": f"Schritt {number}", "parent_id": "T0001",
                        "status": "completed",
                    }
                    journal.record_tool(
                        "task_tool", True, f"Task {task_id} abgeschlossen",
                        arguments={"action": "done", "task_id": task_id},
                    )

            context = journal.context_for(task, queue_tasks=tasks)

            self.assertIn("T0001", context)
            self.assertIn("[GOAL] Dashboard", context)
    def test_queue_resume_ignores_malformed_journal_timestamps(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Wartung im Projekt fortsetzen."
            journal.start(task, "run-1")
            with journal.path.open("a", encoding="utf-8") as handle:
                handle.write(
                    "\n## Aufgabenqueue\n\n- TASK_QUEUE "
                    + json.dumps({"task_id": "T0009", "recorded_at": {"bad": True}})
                    + "\n"
                )

            context = journal.context_for(task, queue_tasks={
                "T0009": {"status": "in_progress", "title": "Wartung"},
            })

            self.assertIn("T0009", context)
            self.assertIn("Wartung", context)
    def test_scheduled_task_claim_is_persisted_from_structured_result(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Pruefe die geplante Wartungsaufgabe."
            journal.start(task, "run-1")
            journal.record_tool(
                "task_tool", True,
                '{"task_id":"T0017","title":"Scheduled work"}',
                arguments={"action": "claim_scheduled"},
            )

            context = journal.context_for(task)

            self.assertIn("T0017", context)
            self.assertIn("in_progress", context)
    def test_saved_plan_and_evidence_are_available_for_the_same_task_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere die Projektlogs und behebe den Fehler."
            journal.start(task, "run-1")
            path = Path(temp) / ".infliction" / "ACTIVE_TASK.md"
            with path.open("a", encoding="utf-8") as handle:
                handle.write("\nBeleg: backend/tests/test_example.py passed.\n")

            context = journal.context_for(task)

            self.assertIn("Beleg: backend/tests/test_example.py passed.", context)
            self.assertIn("## Offener Plan", context)
            self.assertEqual(journal.context_for("Anderes Ziel"), "")

    def test_workspace_artifacts_are_hashed_and_freshness_is_rebuilt_on_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Implementiere src/app.py und pruefe den Build."
            journal.start(task, "run-1")
            artifact = Path(temp) / "src" / "app.py"
            artifact.parent.mkdir()
            artifact.write_text("VALUE = 1\n", encoding="utf-8")

            self.assertTrue(journal.record_artifact(
                "write_file", str(artifact.resolve()), run_id="run-1",
            ))
            self.assertFalse(journal.record_artifact(
                "write_file", str(Path(temp).parent / "outside.py"), run_id="run-1",
            ))
            resumed = ActiveTaskJournal(temp)
            resumed.start("weiter", "run-2")
            context = resumed.context_for("weiter")

            self.assertIn("src/app.py", context)
            self.assertIn("SHA-256 unverändert", context)
            artifact.write_text("VALUE = 2\n", encoding="utf-8")
            self.assertIn("seit Speicherung geändert", resumed.context_for("weiter"))

    def test_active_task_updates_are_serialized_across_processes(self):
        with tempfile.TemporaryDirectory() as temp:
            backend = str(Path(__file__).resolve().parents[1])
            script = (
                "import os,sys; sys.path.insert(0, os.environ['INF_TEST_BACKEND']); "
                "from active_task import ActiveTaskJournal; "
                "j=ActiveTaskJournal(os.environ['INF_TEST_ROOT']); "
                "j.start('Analyze workspace and keep a durable plan.', os.environ['INF_TEST_WORKER']); "
                "[j.record_tool(os.environ['INF_TEST_WORKER']+'-'+str(i), True) for i in range(12)]"
            )
            processes = [subprocess.Popen(
                [sys.executable, "-c", script],
                env={**os.environ, "INF_TEST_BACKEND": backend,
                     "INF_TEST_ROOT": temp, "INF_TEST_WORKER": f"worker-{index}"},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) for index in range(3)]
            results = [process.communicate(timeout=20) + (process.returncode,) for process in processes]

            self.assertTrue(all(code == 0 for _, _, code in results), results)
            content = (Path(temp) / ".infliction" / "ACTIVE_TASK.md").read_text(encoding="utf-8")
            for worker in range(3):
                for action in range(12):
                    self.assertIn(f"worker-{worker}-{action}", content)

    def test_compacted_context_preserves_plan_and_next_step_after_long_goal(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere das Projekt eingehend. " + ("Kontext " * 1200)
            journal.start(task, "run-1")
            content = journal.path.read_text(encoding="utf-8")
            content = content.replace(
                "Leite sie aus dem Nutzerauftrag ab; keine Anforderungen erfinden.",
                "Kriterium: alle Module belegt pruefen.",
            ).replace(
                "- [ ] Schritte umsetzen und ihre Ergebnisse pruefen",
                "- [ ] Offenen Fehler in Modul X reproduzieren",
            ).replace(
                "Noch festzulegen nach der Bestandspruefung.",
                "Modul X reproduzieren und Fix pruefen.",
            )
            with journal.path.open("w", encoding="utf-8") as handle:
                handle.write(content + "\n" + ("Alter Werkzeuglogeintrag.\n" * 1000))

            context = journal.context_for(task, max_chars=4000)

            self.assertLessEqual(len(context), 4000)
            self.assertIn("Kriterium: alle Module belegt pruefen.", context)
            self.assertIn("Offenen Fehler in Modul X reproduzieren", context)
            self.assertIn("Modul X reproduzieren und Fix pruefen.", context)

            compact_context = journal.context_for(task, max_chars=1000)

            self.assertLessEqual(len(compact_context), 1000)
            self.assertIn("Kriterium: alle Module belegt pruefen.", compact_context)
            self.assertIn("Offenen Fehler in Modul X reproduzieren", compact_context)
            self.assertIn("Modul X reproduzieren und Fix pruefen.", compact_context)

    def test_switching_tasks_archives_by_original_hash_and_restores_saved_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task_a = "Analysiere Modul Alpha und dokumentiere die Ergebnisse."
            task_b = "Behebe den Fehler in Modul Beta."
            journal.start(task_a, "run-a1")
            task_a_hash = journal.goal_hash
            path = Path(temp) / ".infliction" / "ACTIVE_TASK.md"
            with path.open("a", encoding="utf-8") as handle:
                handle.write("\nBeleg Alpha: Analyse abgeschlossen.\n")

            journal.start(task_b, "run-b1")

            archive_a = path.with_name(f"ACTIVE_TASK_ARCHIVE_{task_a_hash}.md")
            self.assertTrue(archive_a.is_file())
            self.assertIn("Beleg Alpha", archive_a.read_text(encoding="utf-8"))

            journal.start(task_a, "run-a2")

            restored = path.read_text(encoding="utf-8")
            self.assertIn("Beleg Alpha: Analyse abgeschlossen.", restored)
            self.assertIn("run-a2", restored)

    def test_follow_up_about_same_binary_resumes_goal_and_keeps_external_path(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            original = (
                "SLASH-BEFEHL /goal (builtin)\n\n"
                "Nutzerargumente fuer diesen Slash-Befehl:\n"
                "Analysiere E:/test4/wldp.dll systematisch."
            )
            follow_up = "Du sollst auch jede Funktion von wldp.dll analysieren."

            journal.start(original, "run-1")
            original_hash = journal.goal_hash
            path = Path(temp) / ".infliction" / "ACTIVE_TASK.md"
            with path.open("a", encoding="utf-8") as handle:
                handle.write("\nBeleg: REA hat E:/test4/wldp.dll geoeffnet.\n")

            journal.start(follow_up, "run-2")
            context = journal.context_for(follow_up)

            self.assertEqual(journal.goal_hash, original_hash)
            self.assertIn("E:/test4/wldp.dll", context)
            self.assertIn("Beleg: REA hat E:/test4/wldp.dll geoeffnet.", context)
            self.assertIn(follow_up, context)

    def test_different_explicit_paths_with_same_filename_do_not_share_task_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task_a = "Analysiere E:/alpha/core.dll vollstaendig."
            task_b = "Debugge D:/beta/core.dll separat."
            journal.start(task_a, "run-a")
            original_hash = journal.goal_hash
            with journal.path.open("a", encoding="utf-8") as handle:
                handle.write("\nNur fuer alpha: vertraulicher Befund.\n")

            journal.start(task_b, "run-b")

            self.assertNotEqual(journal.goal_hash, original_hash)
            self.assertNotIn("Nur fuer alpha", journal.context_for(task_b))
            self.assertNotIn("Nur fuer alpha", journal.path.read_text(encoding="utf-8"))

    def test_same_filename_follow_up_without_path_still_resumes_task(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            task = "Analysiere E:/test4/wldp.dll systematisch."
            journal.start(task, "run-1")
            original_hash = journal.goal_hash

            journal.start("Erkläre auch jede Funktion aus wldp.dll.", "run-2")

            self.assertEqual(journal.goal_hash, original_hash)
            self.assertIn("E:/test4/wldp.dll", journal.path.read_text(encoding="utf-8"))

    def test_paths_with_spaces_do_not_resume_a_different_file_with_same_suffix(self):
        cases = (
            (
                "Analysiere src/Alpha File.py systematisch.",
                "Erkläre auch src/Beta File.py.",
            ),
            (
                "Analysiere E:/Test Data/core.dll systematisch.",
                "Erkläre auch E:/Test Data/other.dll.",
            ),
        )
        for original, follow_up in cases:
            with self.subTest(original=original), tempfile.TemporaryDirectory() as temp:
                journal = ActiveTaskJournal(temp)
                journal.start(original, "run-1")
                original_hash = journal.goal_hash

                journal.start(follow_up, "run-2")

                self.assertNotEqual(journal.goal_hash, original_hash)
                self.assertIn(follow_up, journal.path.read_text(encoding="utf-8"))
                self.assertNotIn(original, journal.path.read_text(encoding="utf-8"))

    def test_same_path_with_spaces_still_resumes_follow_up(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            journal.start("Analysiere src/Alpha File.py systematisch.", "run-1")
            original_hash = journal.goal_hash

            journal.start("Erkläre auch src/Alpha File.py.", "run-2")

            self.assertEqual(journal.goal_hash, original_hash)

    def test_follow_up_prefers_most_recent_matching_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            journal.start("Pruefe ein anderes Modul.", "run-current")
            older = journal.path.with_name("ACTIVE_TASK_ARCHIVE_0000000000000001.md")
            newer = journal.path.with_name("ACTIVE_TASK_ARCHIVE_0000000000000002.md")
            older.write_text(
                "# Auftrag\nAnalysiere E:/alpha/core.dll.\nARCHIVE_ALPHA\n",
                encoding="utf-8",
            )
            newer.write_text(
                "# Auftrag\nAnalysiere D:/beta/core.dll.\nARCHIVE_BETA\n",
                encoding="utf-8",
            )
            now = time.time()
            os.utime(older, (now - 100, now - 100))
            os.utime(newer, (now - 1, now - 1))

            journal.start("Erklaere auch core.dll.", "run-follow-up")

            restored = journal.path.read_text(encoding="utf-8")
            self.assertIn("ARCHIVE_BETA", restored)
            self.assertNotIn("ARCHIVE_ALPHA", restored)

    def test_unrelated_task_with_same_filename_does_not_resume_previous_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = ActiveTaskJournal(temp)
            journal.start("Debugge E:/alpha/app.py und finde den Absturz.", "run-a")
            original_hash = journal.goal_hash
            with journal.path.open("a", encoding="utf-8") as handle:
                handle.write("\nNur fuer Alpha: alter Fehlerbeleg.\n")

            journal.start(
                "Erstelle eine README fuer app.py im Projekt Beta und beschreibe die Installation.",
                "run-b",
            )

            self.assertNotEqual(journal.goal_hash, original_hash)
            self.assertNotIn("Nur fuer Alpha", journal.path.read_text(encoding="utf-8"))

    def test_rea_session_state_survives_follow_up_and_is_bound_to_file_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            sample = Path(temp) / "sample.dll"
            sample.write_bytes(b"fixture-v1")
            journal = ActiveTaskJournal(temp, scope_id="project-a")
            task = "Analysiere sample.dll vollstaendig und fahre fort."
            journal.start(task, "run-1")
            journal.save_rea_session(task, str(sample), {
                "mcp__rea__open_binary", "mcp__rea__list_procedures",
            })

            journal.start("weiter", "run-2")
            restored = journal.load_rea_session("weiter")

            self.assertEqual(restored["path"], str(sample.resolve()))
            self.assertEqual(set(restored["successful_tools"]), {
                "mcp__rea__open_binary", "mcp__rea__list_procedures",
            })
            sample.write_bytes(b"fixture-v2")
            self.assertIsNone(journal.load_rea_session("weiter"))

    def test_rea_session_state_is_not_restored_for_an_unrelated_task(self):
        with tempfile.TemporaryDirectory() as temp:
            sample = Path(temp) / "sample.dll"
            sample.write_bytes(b"fixture")
            journal = ActiveTaskJournal(temp)
            task = "Analysiere sample.dll und dekompiliere die Funktionen."
            journal.start(task, "run-1")
            journal.save_rea_session(task, str(sample), {"mcp__rea__open_binary"})

            self.assertIsNone(journal.load_rea_session("Erstelle eine Website"))


if __name__ == "__main__":
    unittest.main()







