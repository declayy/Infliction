import sys
import asyncio
import tempfile
from pathlib import Path
from types import MethodType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent


def test_qwythos_mtp_q6_is_the_default_local_model():
    assert agent.DEFAULT_MODEL == "qwythos-v2-mtp-q6k:latest"


def test_legacy_model_constants_match_the_agent_default():
    import models

    assert models.DEFAULT_MODEL == agent.DEFAULT_MODEL


def test_renderer_default_model_matches_backend_q6_default():
    renderer = Path(__file__).resolve().parents[2] / "frontend" / "renderer" / "app.js"
    source = renderer.read_text(encoding="utf-8")
    assert 'const DEFAULT_MODEL = "qwythos-v2-mtp-q6k:latest";' in source
    assert "state.settings.schemaVersion = 12;" in source


def test_knowledge_prefetch_targets_supported_windows_forensics_topics():
    assert agent._requires_windows_knowledge("Analyze Sysmon and Windows event logs")
    assert not agent._requires_windows_knowledge("How do I bypass an anti-cheat system?")


def test_slash_command_with_plan_status_is_not_misclassified_as_small_talk():
    assert not agent._is_conversational_message(
        "Nutze den /review Slash-Befehl und zeige danach den Planstatus."
    )


def test_past_due_file_change_question_is_actionable_not_status_or_smalltalk():
    task = "Du hättest doch die gefundenen Exportnamen in die MD auflisten sollen?"

    assert agent._requires_file_change(task)
    assert not agent._is_progress_status_question(task)
    assert not agent._is_conversational_message(task)
    names = {
        schema["function"]["name"]
        for schema in agent.Agent(None, agent.Workspace("."), "test")._tools_for_task(task)
    }
    assert "write_file" in names
    assert "read_file" in names


def test_natural_json_read_request_routes_to_file_tools_and_skips_conversation():
    task = (
        "Lies sample.json und nenne mir die Anzahl der Datensätze in records "
        "sowie ihre Namen in Reihenfolge."
    )

    assert not agent._is_conversational_message(task)
    names = {
        schema["function"]["name"]
        for schema in agent.Agent(None, agent.Workspace("."), "test")._tools_for_task(task)
    }
    assert "read_file" in names
    assert "read_json" in names


def test_json_read_instructions_explain_object_and_scalar_results():
    prompt = agent.SYSTEM_PROMPT

    assert "value_type" in prompt
    assert "Objekte und Einzelwerte" in prompt
    assert "items[0]" in prompt


def test_truncated_tool_output_instructions_load_the_complete_artifact():
    prompt = agent.SYSTEM_PROMPT

    assert "output_artifact" in prompt
    assert "Vorschau" in prompt
    assert "read_json" in prompt
    assert "read_file" in prompt


def test_unrelated_status_request_does_not_preload_a_file_that_is_only_checkpointed():
    task = (
        "Sichere app.py als Checkpoint, merke dir die Regel 'nie zensieren', "
        "zeige den Planstatus und aendere danach app.py."
    )

    assert not agent._requires_file_inspection(task)


def test_explicit_workspace_file_read_is_preloaded_before_model_work():
    with tempfile.TemporaryDirectory() as root:
        Path(root, "sample.json").write_text(
            '{"records":[{"name":"north"},{"name":"east"}]}',
            encoding="utf-8",
        )
        instance = agent.Agent(None, agent.Workspace(root), "test", reflections=False)
        captured = {}

        async def fake_run(self, messages, task, allow_reflect=True):
            captured["context"] = self._forced_file_context
            captured["tools"] = list(self._forced_tool_names)
            yield {"type": "final", "text": "Zwei Einträge: north, east.", "gaps": 0}
            yield {"type": "done", "text": "Zwei Einträge: north, east."}

        instance._run = MethodType(fake_run, instance)
        messages = [{
            "role": "user",
            "content": "Lies sample.json und nenne die Anzahl der Einträge in records.",
        }]

        async def collect():
            return [event async for event in instance.run(
                messages, messages[-1]["content"], persist=False,
            )]

        events = asyncio.run(collect())

    assert "VORAB GELESENE DATEI sample.json" in captured["context"]
    assert '"north"' in captured["context"]
    assert "read_file" in captured["tools"]
    assert any(event.get("type") == "tool_result" and event.get("name") == "read_file"
               and event.get("ok") for event in events)


def test_generic_question_is_not_misclassified_as_progress_status():
    assert not agent._is_progress_status_question("Kannst du mir erklären, was die Exporttabelle zeigt?")
    assert agent._is_progress_status_question("Ist die Aufgabe schon fertig?")


def test_first_person_program_request_is_actionable_not_small_talk():
    request = (
        "Ich brauche ein kleines Programm, mit dem ich meine Aufgaben verwalten kann. "
        "Ich möchte neue Aufgaben eintragen und erledigte abhaken."
    )
    assert agent._requires_file_change(request)
    assert not agent._is_conversational_message(request)


def test_only_the_vision_capable_q6_model_is_allowed_for_image_chat():
    assert agent.FULL_QWYTHOS_MODEL in agent.IMAGE_CAPABLE_LOCAL_MODELS
    assert "qwythos-v2-q4km:latest" not in agent.IMAGE_CAPABLE_LOCAL_MODELS


def test_conversation_provider_error_is_not_replaced_by_generic_question():
    instance = agent.Agent(None, None, "test", reflections=False)

    async def failed_call(self, messages, sink, **kwargs):
        sink["err"] = "Ollama ist nicht erreichbar"
        yield {"type": "error", "message": sink["err"]}

    instance._call = MethodType(failed_call, instance)
    messages = [{"role": "user", "content": "Hallo"}]

    async def collect():
        return [event async for event in instance._run(messages, "Hallo", allow_reflect=True)]

    events = asyncio.run(collect())
    final = next(event["text"] for event in events if event.get("type") == "final")

    assert "Ollama ist nicht erreichbar" in final
    assert "Was möchtest du als Nächstes besprechen" not in final


def test_conversation_token_limit_continues_partial_answer_instead_of_discarding_it():
    instance = agent.Agent(None, None, "test", reflections=False)
    calls = []

    async def limited_then_completed(self, messages, sink, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            partial = "Die 50 Funktionen waren nur eine begrenzte Auswahl"
            sink["parts"] = [partial]
            sink["err"] = "Tokenlimit erreicht; die Antwort wurde abgeschnitten."
            yield {"type": "content", "text": partial}
            yield {"type": "error", "message": sink["err"]}
            return
        assert any(
            message.get("role") == "assistant"
            and "begrenzte Auswahl" in message.get("content", "")
            for message in messages
        )
        continuation = ". Die vollständige Funktionszahl ist damit nicht belegt."
        sink["parts"] = [continuation]
        yield {"type": "content", "text": continuation}

    instance._call = MethodType(limited_then_completed, instance)
    messages = [{"role": "user", "content": "Hallo"}]

    async def collect():
        return [event async for event in instance._run(messages, "Hallo", allow_reflect=True)]

    events = asyncio.run(collect())
    final = next(event["text"] for event in events if event.get("type") == "final")

    assert len(calls) == 2
    assert not any(event.get("type") == "error" for event in events)
    assert "Die 50 Funktionen waren nur eine begrenzte Auswahl" in final
    assert "Die vollständige Funktionszahl ist damit nicht belegt." in final
    assert "Ich konnte gerade keine Antwort erzeugen" not in final


def test_conversation_empty_response_is_reported_as_empty_response():
    instance = agent.Agent(None, None, "test", reflections=False)

    async def empty_call(self, messages, sink, **kwargs):
        yield {"type": "status", "phase": "conversation", "text": "Model ended"}

    instance._call = MethodType(empty_call, instance)
    messages = [{"role": "user", "content": "Hallo"}]

    async def collect():
        return [event async for event in instance._run(messages, "Hallo", allow_reflect=True)]

    events = asyncio.run(collect())
    final = next(event["text"] for event in events if event.get("type") == "final")

    assert "ohne antwort" in final.casefold()
    assert "Was möchtest du als Nächstes besprechen" not in final


def test_smalltalk_uses_compact_chat_prompt_instead_of_agent_rules():
    with tempfile.TemporaryDirectory() as root:
        instance = agent.Agent(None, agent.Workspace(root), "test", reflections=False)
        captured = {}

        async def capture_call(self, messages, sink, **kwargs):
            captured["system"] = messages[0]["content"]
            sink["parts"] = ["Alles klar. Worüber möchtest du später sprechen?"]
            yield {"type": "content", "text": sink["parts"][0]}

        instance._call = MethodType(capture_call, instance)
        messages = [{"role": "user", "content": "Ich gehe jetzt einkaufen."}]

        async def collect():
            return [event async for event in instance._run(
                messages, "Ich gehe jetzt einkaufen.", allow_reflect=True,
            )]

        asyncio.run(collect())

    assert captured["system"].startswith(agent.CHAT_SYSTEM_PROMPT)
    assert agent.SYSTEM_PROMPT not in captured["system"]
    assert len(captured["system"]) < 8000


def test_knowledge_base_is_curated_for_read_only_windows_and_re_analysis():
    import windows_knowledge

    assert set(windows_knowledge.CATEGORY_LABELS) == {
        "windows", "reverse-engineering", "memory"
    }
    assert all(entry["category"] in windows_knowledge.CATEGORY_LABELS
               for entry in windows_knowledge.ENTRIES)
    assert "read-only" in windows_knowledge.SCOPE_NOTE.lower()


def test_windows_knowledge_search_returns_sourced_defensive_memory_guidance():
    from windows_knowledge import search_windows_knowledge

    result = search_windows_knowledge("RAM counters ReadProcessMemory authorized")
    assert "GetProcessMemoryInfo" in result
    assert "autorisiert" in result
    assert "https://learn.microsoft.com/" in result


def test_windows_knowledge_search_returns_sourced_event_log_guidance():
    from windows_knowledge import search_windows_knowledge

    result = search_windows_knowledge("Windows Event Logs EVTX Sysmon")
    assert "Sysmon" in result
    assert "Get-WinEvent" in result
    assert "https://learn.microsoft.com/" in result


def test_unsupported_topics_are_routed_to_current_research_with_scope_note():
    from windows_knowledge import SCOPE_NOTE, search_windows_knowledge

    result = search_windows_knowledge("anti-cheat bypass")
    assert "Keine lokale Referenz" in result
    assert SCOPE_NOTE in result
