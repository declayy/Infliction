"""Regressionen aus der Ledger-Auswertung 1219 Eintraege / 27 Laeufe.

- identische Antwort ueber mehrere Modellrunden
- Noop-Aenderung mit Kommentar/Klammern statt echter Logik
- Python-Quelltext in einer .exe-Datei
- englische Gedanken bei deutschem Auftrag
"""
import sys
import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import agent as agent_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (  # noqa: E402
    SYSTEM_PROMPT, CHAT_SYSTEM_PROMPT, TASK_SYSTEM_PROMPT, REFLECTION_PROMPT,
    ACTIVE_TASK_PROGRESS_PROMPT, Agent,
    _code_fingerprint, _has_cross_turn_answer_loop,
    _active_task_history, _requires_project_check, _requires_web_research,
    _task_intent_text, _task_system_context, _max_tool_rounds, _should_track_task,
    _max_reflection_repairs,
    _reflection_token_budget,
    _requires_file_change,
    _active_task_journal_failure_notice,
    _is_explicit_task_continuation,
    _file_content_fingerprint,
)
from active_task import ActiveTaskJournal  # noqa: E402
from tools import ToolError, Workspace  # noqa: E402


class LedgerFixUnitTests(unittest.TestCase):
    def test_context_snapshot_hashes_prompt_tools_and_parameters_without_prompt_text(self):
        build_snapshot = getattr(agent_module, "_build_context_snapshot", None)
        self.assertTrue(callable(build_snapshot))
        messages = [
            {"role": "system", "content": "private system prompt marker"},
            {"role": "user", "content": "private user prompt marker"},
        ]
        tools = [{"function": {"name": "read_file", "parameters": {}}}]
        parameters = {"num_ctx": 8192, "num_predict": 512, "temperature": 0.2}

        snapshot, snapshot_id = build_snapshot(
            messages, tools, model_name="qwythos", model_parameters=parameters,
        )
        repeated, repeated_id = build_snapshot(
            messages, tools, model_name="qwythos", model_parameters=parameters,
        )
        changed, changed_id = build_snapshot(
            [*messages[:-1], {"role": "user", "content": "changed"}],
            tools, model_name="qwythos", model_parameters=parameters,
        )
        _, changed_tools_id = build_snapshot(
            messages, [{"function": {"name": "write_file", "parameters": {}}}],
            model_name="qwythos", model_parameters=parameters,
        )
        _, changed_parameters_id = build_snapshot(
            messages, tools, model_name="qwythos",
            model_parameters={**parameters, "num_predict": 256},
        )

        self.assertEqual(snapshot_id, repeated_id)
        self.assertEqual(snapshot, repeated)
        self.assertNotEqual(snapshot_id, changed_id)
        self.assertNotEqual(snapshot_id, changed_tools_id)
        self.assertNotEqual(snapshot_id, changed_parameters_id)
        self.assertEqual(snapshot["snapshot_sha256"], snapshot_id)
        serialized = json.dumps(snapshot, ensure_ascii=False)
        self.assertNotIn("private system prompt marker", serialized)
        self.assertNotIn("private user prompt marker", serialized)

    def test_file_content_fingerprint_detects_same_size_change_with_restored_mtime(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.py"
            source.write_text("first version", encoding="utf-8")
            original_stat = source.stat()
            original = _file_content_fingerprint(source)

            source.write_text("other version", encoding="utf-8")
            self.assertEqual(source.stat().st_size, original_stat.st_size)
            import os
            os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

            self.assertNotEqual(_file_content_fingerprint(source), original)

    def test_successful_read_cache_is_invalidated_when_source_content_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.py"
            source.write_text("first version", encoding="utf-8")
            agent = Agent(object(), Workspace(str(root)), "test", reflections=False)
            output = "--- source.py | Zeilen 1-1 von 1 ---\n     1| first version"
            agent._remember_successful_file_read("source.py", output)
            cached_fingerprint = agent._successful_file_read_fingerprints["source.py"]
            self.assertTrue(agent._successful_file_read_is_fresh(
                "source.py", cached_fingerprint,
            ))
            original_stat = source.stat()
            source.write_text("other version", encoding="utf-8")
            import os
            os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

            self.assertFalse(agent._successful_file_read_is_fresh(
                "source.py", cached_fingerprint,
            ))

    def test_successful_read_is_not_cached_if_source_changes_during_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.py"
            source.write_text("first version", encoding="utf-8")
            agent = Agent(object(), Workspace(str(root)), "test", reflections=False)
            fingerprint_before_read = _file_content_fingerprint(source)
            source.write_text("other version", encoding="utf-8")

            agent._remember_successful_file_read(
                "source.py",
                "--- source.py | Zeilen 1-1 von 1 ---\n     1| first version",
                expected_fingerprint=fingerprint_before_read,
            )

            self.assertNotIn("source.py", agent._successful_file_reads)
            self.assertNotIn("source.py", agent._successful_file_read_fingerprints)

    def test_tictactoe_runtime_cache_detects_same_size_content_with_restored_mtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "game.py"
            source.write_text("first version", encoding="utf-8")
            agent = Agent(object(), Workspace(str(root)), "test", reflections=False)
            completed = __import__("subprocess").CompletedProcess(
                args=[], returncode=0, stdout="", stderr="",
            )
            with patch("agent.subprocess.run", return_value=completed) as run:
                agent._validate_tictactoe_runtime(source)
                original_stat = source.stat()
                source.write_text("other version", encoding="utf-8")
                self.assertEqual(source.stat().st_size, original_stat.st_size)
                import os
                os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

                agent._validate_tictactoe_runtime(source)

            self.assertEqual(run.call_count, 2)

    def test_deep_reverse_engineering_reflection_has_room_for_complete_verdict(self):
        task = "Analysiere die DLL vollständig, dekompiliere Funktionen und erkläre den Pseudocode."
        self.assertGreaterEqual(_reflection_token_budget(task), 768)

    def test_simple_reflection_keeps_a_compact_output_budget(self):
        self.assertLessEqual(_reflection_token_budget("Prüfe diese kleine Änderung."), 256)

    def test_active_task_prompt_names_the_file_reader_and_limits_command_tool(self):
        self.assertIn("read_file", ACTIVE_TASK_PROGRESS_PROMPT)
        self.assertIn("command_tool", ACTIVE_TASK_PROGRESS_PROMPT)
        self.assertIn("Skillnamen", ACTIVE_TASK_PROGRESS_PROMPT)

    def test_short_continue_replies_resume_the_active_task(self):
        for text in ("weiter", "Weiter.", "continue", "resume"):
            with self.subTest(text=text):
                self.assertTrue(_is_explicit_task_continuation(text))
                self.assertTrue(_should_track_task(text))

    def test_goal_intent_uses_user_argument_not_goal_wrapper_instructions(self):
        task = (
            "SLASH-BEFEHL /goal (command)\n\nVerwalte ein dauerhaftes Ziel. "
            "Erstelle oder aktualisiere .infliction/ACTIVE_TASK.md und arbeite "
            "danach autonom weiter.\n\nNutzerargumente fuer diesen Slash-Befehl:\n"
            "E:\\test4\\wldp.dll\nAnalysiere diese Datei vollständig."
        )

        self.assertEqual(
            _task_intent_text(task),
            "E:\\test4\\wldp.dll\nAnalysiere diese Datei vollständig.",
        )
        self.assertFalse(_requires_file_change(task))

    def test_goal_with_explicit_output_keeps_file_change_intent(self):
        task = (
            "SLASH-BEFEHL /goal (command)\n\nErstelle oder aktualisiere "
            ".infliction/ACTIVE_TASK.md.\n\nNutzerargumente fuer diesen Slash-Befehl:\n"
            "Erstelle report.md mit den Ergebnissen."
        )

        self.assertTrue(_requires_file_change(task))

    def test_active_task_journal_failure_notice_is_not_goal_specific(self):
        notice = _active_task_journal_failure_notice("Analyseauftrag", OSError("disk full"))

        self.assertIn("Arbeitsauftrag", notice)
        self.assertIn("ACTIVE_TASK.md", notice)
        self.assertNotIn("autonomes Goal", notice)

    def test_active_task_tracking_covers_work_but_not_small_talk(self):
        self.assertTrue(_should_track_task("Analysiere die Projektlogs und fasse Fehler zusammen."))
        self.assertTrue(_should_track_task("Implementiere ein kleines Python-Tool."))
        self.assertFalse(_should_track_task("Danke, ich teste jetzt."))
        self.assertFalse(_should_track_task("Wie geht es dir?"))

    def test_global_chat_prompts_do_not_leak_unrelated_proper_name_examples(self):
        combined = SYSTEM_PROMPT + "\n" + CHAT_SYSTEM_PROMPT

        self.assertNotIn("Rob Run", combined)
        self.assertNotIn("Roblox", combined)
        self.assertIn("Eigennamen", combined)

    def test_goal_command_gets_an_expanded_but_bounded_autonomous_run_budget(self):
        self.assertGreaterEqual(
            _max_tool_rounds("SLASH-BEFEHL /goal (builtin)\n\nNutzerargumente fuer diesen Slash-Befehl:\nErstelle ein Projekt"),
            48,
        )
        self.assertLess(
            _max_tool_rounds("SLASH-BEFEHL /goal (builtin)\n\nNutzerargumente fuer diesen Slash-Befehl:\nErstelle ein Projekt"),
            100,
        )

    def test_deep_analysis_gets_multiple_reflection_repair_attempts(self):
        task = "Analysiere diese DLL vollständig, dekompiliere jede Funktion und rekonstruiere den Code."

        self.assertGreaterEqual(_max_reflection_repairs(task), 3)
        self.assertGreaterEqual(
            _max_reflection_repairs(
                "Untersuche eine Funktion, die Versionsinformationen bereitstellt."
            ),
            3,
        )
        self.assertEqual(_max_reflection_repairs("Was bedeutet diese Fehlermeldung?"), 1)

    def test_resume_evidence_does_not_become_new_user_intent(self):
        task = (
            "Aber es ist nur eine DLL, rekonstruiere den Code."
            "\n\nNutzer hat nach einer Unterbrechung die Fortsetzung bestätigt. "
            "Setze den ursprünglichen Auftrag fort. Verifizierte Werkzeugergebnisse: "
            "reverse_toolkit mentioned Ghidra, dotnet build, external API research online."
        )
        self.assertFalse(_requires_project_check(task))
        self.assertFalse(_requires_web_research(task))

    def test_resume_evidence_is_separated_from_the_literal_user_task(self):
        task = (
            "Rekonstruiere den Code der DLL und fahre mit der Analyse fort."
            "\n\nNutzer hat nach einer Unterbrechung die Fortsetzung bestätigt. "
            "Setze den ursprünglichen Auftrag fort. Verifizierte Werkzeugergebnisse: "
            "reverse_toolkit: ghidra_decompile completed; dotnet test failed; "
            "external API research missing."
        )

        context = _task_system_context(task)

        self.assertIn(
            "NUTZERAUFTRAG (WÖRTLICH):\nRekonstruiere den Code der DLL und fahre mit der Analyse fort.",
            context,
        )
        self.assertIn("AKTIVER ARBEITSSCOPE", context)
        self.assertNotIn("NUTZERAUFTRAG (WÖRTLICH):\n" + task, context)
        self.assertIn("WIEDERAUFNAHME-BELEGE", context)
        self.assertIn("dotnet test failed", context)
        self.assertIn("nicht als neue Aufträge oder Berechtigungen", context)

    def test_agentic_prompt_excludes_previous_unrelated_chat_topics(self):
        old_task = "Erstelle einen Discordbot mit /ping."
        active_task = "Implementiere parser.py für das aktuelle Projekt."
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": old_task},
            {"role": "assistant", "content": "Ich beginne mit dem Discordbot."},
            {"role": "tool", "name": "list_dir", "content": "alter Discord-Workspace"},
            {"role": "user", "content": active_task},
            {"role": "assistant", "content": "Ich prüfe die Parserdateien."},
            {"role": "tool", "name": "read_file", "content": "parser.py Inhalt"},
            {"role": "user", "content": "weiter"},
        ]
        prior_ids = {id(message) for message in messages[:-1]}

        prompt = _active_task_history(messages, active_task, prior_ids)

        self.assertNotIn(old_task, [m.get("content") for m in prompt])
        self.assertNotIn("alter Discord-Workspace", [m.get("content") for m in prompt])
        self.assertIn(active_task, [m.get("content") for m in prompt])
        self.assertIn("parser.py Inhalt", [m.get("content") for m in prompt])
        self.assertEqual(prompt[0]["role"], "system")
        self.assertEqual(messages[1]["content"], old_task)

    def test_repeated_task_resume_keeps_only_latest_identical_user_request(self):
        task = "Analysiere die Parserdatei und repariere Fehler im Workspace."
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Ich prüfe zuerst die Parserdatei."},
            {"role": "tool", "name": "read_file", "content": "Parserquelle"},
            {"role": "user", "content": task},
            {"role": "assistant", "content": "Ich habe den Fehler eingegrenzt."},
            {"role": "tool", "name": "grep", "content": "Fehlerstelle"},
            {"role": "user", "content": task},
        ]

        prompt = _active_task_history(
            messages, task + "\n\nNutzer hat denselben offenen Auftrag erneut gesendet.",
        )

        repeated_requests = [
            message for message in prompt
            if message.get("role") == "user" and message.get("content") == task
        ]
        self.assertEqual(len(repeated_requests), 1)
        self.assertIs(repeated_requests[0], messages[-1])
        self.assertIn("Parserquelle", [message.get("content") for message in prompt])
        self.assertIn("Fehlerstelle", [message.get("content") for message in prompt])

    def test_conversational_question_keeps_its_chat_context(self):
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Was bedeutet dieser Fehler?"},
            {"role": "assistant", "content": "Der Fehler bedeutet, dass die Datei fehlt."},
            {"role": "user", "content": "Warum fehlt sie?"},
        ]
        prior_ids = {id(message) for message in messages[:-1]}

        prompt = _active_task_history(messages, "Warum fehlt sie?", prior_ids)

        self.assertEqual(prompt, messages)

    def test_identical_answer_across_turns_is_detected(self):
        answer = (
            "Ich habe den Prompt vollständig analysiert. Die kritischen "
            "Lücken sind identifiziert und die nächsten Schritte stehen fest."
        )
        messages = [{"role": "assistant", "content": answer}] * 2
        self.assertTrue(_has_cross_turn_answer_loop(messages, answer))
        self.assertFalse(_has_cross_turn_answer_loop(messages[:1], answer))

    def test_recovery_prefix_does_not_hide_repeated_answer(self):
        answer = (
            "Ich habe den Prompt vollständig analysiert. Die kritischen "
            "Lücken sind identifiziert und die nächsten Schritte stehen fest."
        )
        prefixed = (
            "[Unvollstaendige Arbeitsankuendigung; keine Aktion bestaetigt]\n" + answer
        )
        messages = [{"role": "assistant", "content": prefixed}] * 2
        self.assertTrue(_has_cross_turn_answer_loop(messages, answer))

    def test_short_or_tool_messages_do_not_trigger_loop_detection(self):
        messages = [{"role": "assistant", "content": "OK"}] * 5
        self.assertFalse(_has_cross_turn_answer_loop(messages, "OK"))
        long_text = "Ausfuehrliche Analyse " * 8
        messages = [{
            "role": "assistant", "content": long_text,
            "tool_calls": [{"id": "a"}],
        }] * 5
        self.assertFalse(_has_cross_turn_answer_loop(messages, long_text))

    def test_code_fingerprint_ignores_comments_and_pure_braces(self):
        original = "\tif (g.ShowMenu)\n\t\tcheat->RenderMenu();\n"
        wrapped = (
            "\tif (g.ShowMenu)\n\t{\n"
            "\t\t// Screenshot: Menue bleibt verborgen\n"
            "\t\tcheat->RenderMenu();\n\t}\n"
        )
        self.assertEqual(
            _code_fingerprint(original, ".cpp"),
            _code_fingerprint(wrapped, ".cpp"),
        )

    def test_code_fingerprint_keeps_url_change_inside_string(self):
        original = 'const u = "https://a.example/x";\n'
        changed = 'const u = "https://b.example/y";\n'
        self.assertNotEqual(
            _code_fingerprint(original, ".js"),
            _code_fingerprint(changed, ".js"),
        )

    def test_code_fingerprint_keeps_real_logic_change(self):
        original = "def enable():\n    return True\n"
        changed = "def enable():\n    return False\n"
        self.assertNotEqual(
            _code_fingerprint(original, ".py"),
            _code_fingerprint(changed, ".py"),
        )

    def test_system_prompts_require_german_thinking(self):
        self.assertIn("ausschliesslich auf Deutsch", SYSTEM_PROMPT)
        self.assertIn("Denke dabei ebenfalls auf Deutsch", TASK_SYSTEM_PROMPT)

    def test_system_prompts_reject_string_prefix_as_path_containment(self):
        self.assertIn("Path.is_relative_to(root)", SYSTEM_PROMPT)
        self.assertIn("niemals String-prefix-Pruefungen", SYSTEM_PROMPT)
        self.assertIn("verwechseln benachbarte Ordner", SYSTEM_PROMPT)
        self.assertIn("belegt keine Begrenzung auf das Projekt-Root", REFLECTION_PROMPT)


class LedgerFixToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_call_persists_a_hash_only_context_snapshot(self):
        class Store:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append(event)
                return True

        class Model:
            async def stream_chat(self, **kwargs):
                yield {"kind": "content", "text": "Antwort."}

        with tempfile.TemporaryDirectory() as temp:
            store = Store()
            agent = Agent(
                Model(), Workspace(temp), "qwythos", num_ctx=8192, seed=4,
                reflections=False, project_store=store, project_id="chat-a",
                no_knowledge=True,
            )
            agent.current_task = "Erkläre die Datei config.toml."
            agent._active_run_id = "run-snapshot"
            messages = [
                {"role": "system", "content": "private prompt marker"},
                {"role": "user", "content": "Erkläre config.toml."},
            ]
            _ = [event async for event in agent._call(
                messages, {}, think=False, temperature=0.2,
                num_predict=128, allow_tools=False,
            )]

        event = next(item for item in store.events
                     if item.get("event") == "agent_model_call")
        snapshot = json.loads(event["context_snapshot"])
        self.assertEqual(event["context_snapshot_sha256"], snapshot["snapshot_sha256"])
        self.assertEqual(snapshot["model"], "qwythos")
        self.assertEqual(snapshot["parameters"]["seed"], 4)
        self.assertIn(snapshot["snapshot_sha256"][:12], event["text"])
        self.assertNotIn("private prompt marker", event["context_snapshot"])

    async def test_task_journal_failure_after_tool_result_is_reported_to_the_user(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                object(), Workspace(temp), "test", reflections=False,
                project_id="chat-a",
            )
            journal_events = []

            async def capture_run_event(event, **details):
                journal_events.append((event, details))
                return True

            agent._record_run_event = capture_run_event

            async def fake_run(*args, **kwargs):
                yield {
                    "type": "tool_start", "id": "read-1", "name": "read_file",
                    "args": json.dumps({"path": "status.txt"}),
                }
                yield {
                    "type": "tool_result", "id": "read-1", "name": "read_file",
                    "ok": True, "preview": "Statusdatei gelesen.",
                }
                yield {
                    "type": "final", "text": "Fertig.", "gaps": 0,
                    "tool_rounds": 1, "tools_used": ["read_file"], "mutated": False,
                }

            agent._run = fake_run
            with patch.object(ActiveTaskJournal, "record_tool", side_effect=OSError("disk full")):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": "Analysiere status.txt."}],
                    "Analysiere status.txt.", persist=False,
                )]

        self.assertTrue(any(event.get("type") == "tool_result" for event in events))
        notes = [event.get("text", "") for event in events if event.get("type") == "note"]
        self.assertTrue(any("Arbeitsjournal" in note and "Run-Log" in note for note in notes))
        self.assertTrue(any(
            event == "task_journal_update_failed"
            and details.get("error_code") == "ACTIVE_TASK_JOURNAL_UPDATE_FAILED"
            for event, details in journal_events
        ))

    async def test_task_journal_persists_safe_tool_pagination_state(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                object(), Workspace(temp), "test", reflections=False,
                project_id="chat-a",
            )
            artifact_relative = ".infliction/tool-output/procedures.json"
            artifact_path = Path(temp) / artifact_relative
            artifact_path.parent.mkdir(parents=True)
            artifact_path.write_text('{"procedures": []}', encoding="utf-8")
            artifact_digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()

            async def fake_run(*args, **kwargs):
                yield {
                    "type": "tool_start", "id": "rea-1", "name": "reverse_toolkit",
                    "args": json.dumps({
                        "action": "list_procedures", "path": "sample.dll",
                        "offset": 0, "limit": 20,
                    }),
                }
                yield {
                    "type": "tool_result", "id": "rea-1", "name": "reverse_toolkit",
                    "ok": True, "preview": json.dumps({
                        "success": True, "returned": 20, "total_count": 42,
                        "next_offset": 20, "more": True,
                        "truncated": True,
                        "output_artifact": {
                            "path": artifact_relative, "format": "json",
                            "sha256": artifact_digest,
                            "bytes": artifact_path.stat().st_size,
                            "characters": artifact_path.stat().st_size,
                            "redacted": False,
                        },
                        "pseudocode": "PRIVATE_DECOMPILE_OUTPUT",
                    }),
                }
                yield {
                    "type": "final", "text": "Weiter bei Eintrag 20.", "gaps": 1,
                    "tool_rounds": 1, "tools_used": ["reverse_toolkit"], "mutated": False,
                }

            agent._run = fake_run
            events = [event async for event in agent.run(
                [{"role": "user", "content": "Analysiere sample.dll und erfasse die Prozeduren."}],
                "Analysiere sample.dll und erfasse die Prozeduren.", persist=False,
            )]
            note = (
                Path(temp) / ".infliction" / "tasks" / "chat-a" / "ACTIVE_TASK.md"
            ).read_text(encoding="utf-8")
            resumed = ActiveTaskJournal(temp, scope_id="chat-a").context_for(
                "Analysiere sample.dll und erfasse die Prozeduren.",
            )

        self.assertTrue(any(event.get("type") == "tool_result" for event in events))
        self.assertIn('"action": "list_procedures"', note)
        self.assertIn('"next_offset": 20', note)
        self.assertIn('"more": true', note)
        self.assertIn(artifact_relative, note)
        self.assertIn("preview_sha256", note)
        self.assertNotIn("PRIVATE_DECOMPILE_OUTPUT", note)
        self.assertIn("procedures.json", resumed)
        self.assertIn("SHA-256 unverändert", resumed)

    async def test_run_journal_records_only_a_safe_category_for_tool_errors(self):
        class Model:
            def __init__(self):
                self.calls = 0

            async def stream_chat(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {"kind": "tool", "id": "read", "name": "read_file",
                           "arguments": {"path": "status.txt"}}
                else:
                    yield {"kind": "content", "text": "Der Leseaufruf scheiterte."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            model = Model()
            agent = Agent(model, Workspace(temp), "test", reflections=False,
                          project_id="chat-a")
            task = "Analysiere status.txt und finde den Fehler."
            with patch("agent.run_tool", return_value=(
                False, "MCP invalid_input: wrong schema; token=secret-value",
            )):
                events = [event async for event in agent.run(
                    [{"role": "user", "content": task}], task, persist=False,
                )]

            note_path = (
                Path(temp) / ".infliction" / "tasks" / "chat-a" / "ACTIVE_TASK.md"
            )
            note = note_path.read_text(encoding="utf-8")

        results = [event for event in events if event.get("type") == "tool_result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertIn("ungueltige Werkzeugparameter", note)
        self.assertNotIn("secret-value", note)
        self.assertNotIn("wrong schema", note)

    async def test_run_writes_progress_to_its_project_scoped_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                object(), Workspace(temp), "test", reflections=False,
                project_id="chat-a",
            )

            async def fake_run(*args, **kwargs):
                yield {
                    "type": "final", "text": "Analyse abgeschlossen.",
                    "gaps": 0, "tool_rounds": 0, "tools_used": [],
                    "mutated": False,
                }

            agent._run = fake_run
            events = [event async for event in agent.run(
                [{"role": "user", "content": "Analysiere das Projekt."}],
                "Analysiere das Projekt.", persist=False,
            )]

            self.assertTrue(any(event.get("type") == "final" for event in events))
            note_path = Path(temp) / ".infliction" / "tasks" / "chat-a" / "ACTIVE_TASK.md"
            self.assertTrue(note_path.is_file())
            self.assertFalse((Path(temp) / ".infliction" / "ACTIVE_TASK.md").exists())
            self.assertIn("Analyse abgeschlossen.", note_path.read_text(encoding="utf-8"))

    async def test_successful_file_tool_is_hashed_into_active_task_resume_context(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            agent = Agent(
                object(), Workspace(temp), "test", reflections=False,
                project_id="chat-a",
            )

            async def fake_run(*args, **kwargs):
                target = root / "src" / "app.py"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("VALUE = 1\\n", encoding="utf-8")
                yield {
                    "type": "tool_start", "id": "call-1", "name": "write_file",
                    "args": json.dumps({"path": str(target), "content": "VALUE = 1\\n"}),
                }
                yield {
                    "type": "tool_result", "id": "call-1", "name": "write_file",
                    "ok": True, "preview": "Erstellt: src/app.py",
                }
                yield {
                    "type": "final", "text": "Datei erstellt.", "gaps": 0,
                    "tool_rounds": 1, "tools_used": ["write_file"], "mutated": True,
                }

            agent._run = fake_run
            task = "Implementiere src/app.py und pruefe den Build."
            events = [event async for event in agent.run(
                [{"role": "user", "content": task}], task, persist=False,
            )]
            journal = (
                root / ".infliction" / "tasks" / "chat-a" / "ACTIVE_TASK.md"
            ).read_text(encoding="utf-8")
            target = root / "src" / "app.py"
            target.write_text("VALUE = 2\\n", encoding="utf-8")

            resumed_messages = []

            class CaptureModel:
                async def stream_chat(self, **kwargs):
                    resumed_messages.extend(kwargs.get("messages") or [])
                    yield {"kind": "content", "text": "Fortsetzung vorbereitet."}
                    yield {"kind": "done", "message": {}, "tool_calls": []}

            resumed_agent = Agent(
                CaptureModel(), Workspace(temp), "test", reflections=False,
                project_id="chat-a",
            )
            _ = [event async for event in resumed_agent.run(
                [{"role": "user", "content": "weiter"}], "weiter", persist=False,
            )]
            reconstructed_prompt = "\\n".join(
                str(message.get("content") or "") for message in resumed_messages
            )

        self.assertTrue(any(event.get("type") == "tool_result" for event in events))
        self.assertIn('"path": "src/app.py"', journal)
        self.assertIn("seit Speicherung geändert", reconstructed_prompt)
        self.assertIn("erneut", reconstructed_prompt)

    async def test_run_ledger_persists_recovery_choice_with_tool_step(self):
        class Store:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append(event)
                return True

        with tempfile.TemporaryDirectory() as temp:
            store = Store()
            agent = Agent(
                object(), Workspace(temp), "test", reflections=False,
                project_store=store, project_id="chat-a",
            )

            async def fake_run(*args, **kwargs):
                yield {
                    "type": "tool_start", "id": "call-1", "name": "list_dir",
                    "args": '{"path":"src"}', "recovery_path": "B",
                }
                yield {
                    "type": "tool_result", "id": "call-1", "name": "list_dir",
                    "ok": True, "preview": "src/app.py",
                }
                yield {
                    "type": "final", "text": "Pfad gefunden.", "gaps": 0,
                    "tool_rounds": 1, "tools_used": ["list_dir"], "mutated": False,
                }

            agent._run = fake_run
            _ = [event async for event in agent.run(
                [{"role": "user", "content": "Finde die Datei"}],
                "Finde die Datei", persist=False,
            )]

        started = next(event for event in store.events if event.get("event") == "tool_started")
        self.assertEqual(started["tool_name"], "list_dir")
        self.assertEqual(started["recovery_path"], "B")

    async def test_run_ledger_persists_structured_test_result_counts(self):
        class Store:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append(event)
                return True

        with tempfile.TemporaryDirectory() as temp:
            store = Store()
            agent = Agent(
                object(), Workspace(temp), "test", reflections=False,
                project_store=store, project_id="chat-a",
            )

            async def fake_run(*args, **kwargs):
                yield {
                    "type": "tool_start", "id": "test-call", "name": "run_tests",
                    "args": '{"path":"tests"}',
                }
                yield {
                    "type": "tool_result", "id": "test-call", "name": "run_tests",
                    "ok": True,
                    "preview": "TESTS BESTANDEN",
                    "_test_metrics": {
                        "test_total": 5, "test_passed": 3, "test_failed": 0,
                        "test_skipped": 2, "test_summary_format": "unittest",
                    },
                }
                yield {
                    "type": "final", "text": "Tests abgeschlossen.", "gaps": 0,
                    "tool_rounds": 1, "tools_used": ["run_tests"], "mutated": False,
                }

            agent._run = fake_run
            events = [event async for event in agent.run(
                [{"role": "user", "content": "Fuehre Tests aus"}],
                "Fuehre Tests aus", persist=False,
            )]

        finished = next(
            event for event in store.events if event.get("event") == "tool_finished"
        )
        self.assertEqual(finished.get("test_total"), 5)
        self.assertEqual(finished.get("test_passed"), 3)
        self.assertEqual(finished.get("test_failed"), 0)
        self.assertEqual(finished.get("test_skipped"), 2)
        self.assertEqual(finished.get("test_summary_format"), "unittest")
        tool_result = next(event for event in events if event.get("type") == "tool_result")
        self.assertNotIn("_test_metrics", tool_result)

    async def test_run_ledger_persists_structured_tool_error(self):
        class Store:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append(event)
                return True

        store = Store()
        agent = Agent(
            object(), Workspace("."), "test", reflections=False,
            project_store=store, project_id="chat-a",
        )

        async def fake_run(*args, **kwargs):
            yield {
                "type": "tool_start", "id": "call-error", "name": "mcp__rea__list_procedures",
                "args": "{}",
            }
            yield {
                "type": "tool_result", "id": "call-error",
                "name": "mcp__rea__list_procedures", "ok": False,
                "preview": '{"error":{"code":"target_unavailable",'
                           '"message":"No app is open","retryable":false}}',
            }
            yield {
                "type": "final", "text": "Tool nicht verfügbar.", "gaps": 1,
                "tool_rounds": 1, "tools_used": ["mcp__rea__list_procedures"],
                "mutated": False,
            }

        agent._run = fake_run
        events = [event async for event in agent.run(
            [{"role": "user", "content": "Lade das Inventar"}],
            "Lade das Inventar", persist=False,
        )]

        finished = next(
            event for event in store.events if event.get("event") == "tool_finished"
        )
        self.assertEqual(finished.get("error_code"), "TARGET_UNAVAILABLE")
        self.assertEqual(finished.get("error_cause"), "No app is open")
        self.assertIs(finished.get("error_retryable"), False)
        self.assertEqual(finished.get("error_retryability"), "not_retryable")
        tool_result = next(event for event in events if event.get("type") == "tool_result")
        self.assertEqual(tool_result["error"]["code"], "TARGET_UNAVAILABLE")

    async def test_unhandled_run_failure_is_recorded_in_run_ledger(self):
        class Store:
            def __init__(self):
                self.events = []

            def append_run_event(self, project_id, event):
                self.events.append(event)
                return True

        store = Store()
        agent = Agent(object(), None, "test", reflections=False,
                      project_store=store, project_id="test-project")

        async def fail_run(*args, **kwargs):
            if False:
                yield None
            raise RuntimeError("model stream failed")

        agent._run = fail_run
        with self.assertRaisesRegex(RuntimeError, "model stream failed"):
            async for _ in agent.run(
                [{"role": "user", "content": "hi"}], "hi", persist=False,
            ):
                pass
        finished = [event for event in store.events if event["event"] == "run_finished"]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["status"], "failed")
        self.assertIn("RuntimeError: model stream failed", finished[0]["detail"])

    def test_binary_suffix_cannot_be_written_as_text(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            for suffix in (".exe", ".dll", ".png", ".zip"):
                with self.subTest(suffix=suffix):
                    with self.assertRaises(ToolError):
                        workspace.write_file(f"_GTAProcess{suffix}", "print('hi')\n")

    def test_binary_suffix_cannot_be_reached_by_rename(self):
        """Runde 22: Der Binaer-Guard gilt auch fuer das Ziel von rename_path."""
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            workspace.write_file("payload.txt", "print('hi')\n")
            for suffix in (".exe", ".dll", ".png", ".zip"):
                with self.subTest(suffix=suffix):
                    with self.assertRaises(ToolError):
                        workspace.rename_path("payload.txt", f"_GTAProcess{suffix}")
            self.assertTrue((Path(temp) / "payload.txt").is_file())

    async def test_semantic_noop_write_is_rejected_by_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            original = "\tif (g.ShowMenu)\n\t\tcheat->RenderMenu();\n"
            wrapped = (
                "\tif (g.ShowMenu)\n\t{\n"
                "\t\t// Screenshot: Menue bleibt verborgen\n"
                "\t\tcheat->RenderMenu();\n\t}\n"
            )
            workspace.write_file("main.cpp", original)
            agent = Agent(object(), workspace, "test", reflections=False)
            messages = [{"role": "user", "content": "Fix the screenshot behaviour."}]
            with patch("agent.run_tool", return_value=(True, "Erstellt")) as run_tool:
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "write", "name": "write_file",
                    "arguments": {"path": "main.cpp", "content": wrapped},
                }])]
            self.assertFalse(events[-1].get("ok", True), events[-1])
            self.assertIn("Keine Aenderung vorgenommen (wirksam)",
                          events[-1]["preview"])
            self.assertEqual(run_tool.call_count, 0)


if __name__ == "__main__":
    unittest.main()
