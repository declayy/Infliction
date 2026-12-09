import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class CodingKnowledgeTests(unittest.TestCase):
    def test_model_timeout_recovery_resumes_read_only_analysis_tasks(self):
        from agent import _recovery_has_actionable_task

        recovery = {
            "mutation_recovery": True,
            "can_recover_timeout": True,
            "can_recover_read_announcement": False,
            "can_recover_announcement": False,
        }
        self.assertTrue(_recovery_has_actionable_task(
            "Analysiere den Fehler und lies die Logs", **recovery))
        self.assertTrue(_recovery_has_actionable_task(
            "Inspect the project and find the bug", **recovery))
        self.assertFalse(_recovery_has_actionable_task(
            "Wie war dein Wochenende?", **recovery))

    def test_non_timeout_recovery_does_not_turn_read_only_tasks_into_mutations(self):
        from agent import _recovery_has_actionable_task

        self.assertFalse(_recovery_has_actionable_task(
            "Analysiere die Logs",
            mutation_recovery=True,
            can_recover_timeout=False,
            can_recover_read_announcement=False,
            can_recover_announcement=False,
        ))

    def test_malformed_tool_recovery_can_retry_a_read_only_analysis_action(self):
        from agent import _recovery_has_actionable_task

        self.assertTrue(_recovery_has_actionable_task(
            "Lies notes.txt und fasse den Inhalt zusammen",
            mutation_recovery=True,
            can_recover_timeout=False,
            can_recover_read_announcement=False,
            can_recover_announcement=False,
            can_recover_malformed_tool=True,
        ))

    def test_explicit_app_test_request_is_detected_but_negated_test_is_not(self):
        from agent import _requires_test_run

        self.assertTrue(_requires_test_run("Starte und teste die App"))
        self.assertTrue(_requires_test_run("Start the app and test it"))
        self.assertTrue(_requires_test_run("Erstelle die App und prüfe, ob sie funktioniert"))
        self.assertTrue(_requires_test_run("Build this tool and verify that it works"))
        self.assertTrue(_requires_test_run(
            "Refaktoriere diese Funktion semantisch und verifiziere sie mit Tests"
        ))
        self.assertFalse(_requires_test_run("Bitte keine Tests ausführen"))

    def test_requested_runtime_verification_exposes_test_runner_before_tests_exist(self):
        import tempfile
        from agent import Agent
        from tools import Workspace

        task = "Erstelle eine App und prüfe, ob sie funktioniert"
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(task, include_test_runner=True)
            }

        self.assertIn("run_tests", names)

    def test_run_log_analysis_exposes_project_log_reader_without_mutation_tools(self):
        from agent import Agent

        agent = Agent.__new__(Agent)
        agent.current_task = "Prüfe die letzten Agent-Logs auf Timeoutfehler"
        agent._tool_filter = None
        agent.ws = None
        names = {
            schema["function"]["name"]
            for schema in agent._tools_for_task(agent.current_task)
        }

        self.assertIn("run_log_tool", names)
        self.assertNotIn("write_file", names)

    def test_failed_duplicate_action_recovery_includes_the_actual_tool_error(self):
        from agent import _duplicate_action_recovery_prompt

        prompt = _duplicate_action_recovery_prompt([
            "append_file: Keine vorhandene Datei zum Erweitern: readings.json. "
            "Nutze write_file, um eine neue Datei anzulegen."
        ])

        self.assertIn("append_file", prompt)
        self.assertIn("readings.json", prompt)
        self.assertIn("write_file", prompt)
        self.assertIn("Wiederhole nicht", prompt)

    def test_common_implicit_edit_requests_load_coding_references(self):
        from agent import _requires_coding_knowledge

        for task in (
            "Fix the parser",
            "Add an endpoint to this service",
            "Review this diff",
        ):
            with self.subTest(task=task):
                self.assertTrue(_requires_coding_knowledge(task))
        self.assertFalse(_requires_coding_knowledge("Fix my schedule for tomorrow"))

    def test_specialized_software_tasks_load_coding_references(self):
        from agent import Agent, _requires_coding_knowledge

        for task in (
            "How do I implement OAuth 2.0 login with PKCE?",
            "Build a GraphQL API with DataLoader",
            "Implement A* pathfinding",
            "Set up Vulkan shader pipelines",
            "How do I rotate cryptographic keys?",
            "Create a Python plugin system using entry points",
            "Design a Jetpack Compose screen",
        ):
            with self.subTest(task=task):
                self.assertTrue(_requires_coding_knowledge(task))
                agent = Agent.__new__(Agent)
                agent.current_task = task
                agent._tool_filter = None
                agent.ws = None
                names = {
                    schema["function"]["name"]
                    for schema in agent._tools_for_task(task)
                }
                self.assertIn("coding_knowledge_search", names)
        for task in (
            "Create a small game",
            "Build a Discord bot",
            "Make a Minecraft mod",
        ):
            with self.subTest(task=task):
                self.assertTrue(_requires_coding_knowledge(task))

    def test_coding_tasks_are_detected_without_marking_smalltalk(self):
        from agent import Agent, _requires_coding_knowledge

        self.assertTrue(_requires_coding_knowledge("Refactor the async Python API and add tests"))
        self.assertTrue(_requires_coding_knowledge("Erstelle ein Minecraft-Mod mit Java"))
        self.assertTrue(_requires_coding_knowledge("Fix this C++ parser"))
        self.assertFalse(_requires_coding_knowledge("Wie war dein Wochenende?"))
        agent = Agent.__new__(Agent)
        agent.current_task = "Implement a Python parser"
        agent._tool_filter = None
        agent.ws = None
        names = {schema["function"]["name"] for schema in agent._tools_for_task(agent.current_task)}
        self.assertIn("coding_knowledge_search", names)
        self.assertIn("command_tool", names)
        names = {
            schema["function"]["name"]
            for schema in agent._tools_for_task("Use the /review command on this change")
        }
        self.assertIn("command_tool", names)

    def test_workspace_skill_enables_progressive_skill_tool(self):
        import tempfile
        from pathlib import Path
        from agent import Agent
        from tools import Workspace

        with tempfile.TemporaryDirectory() as temp:
            skill = Path(temp) / ".agents" / "skills" / "python-review"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# Python review", encoding="utf-8")
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task("Fix this Python service")
            }

        self.assertIn("command_tool", names)

    def test_coding_knowledge_context_is_prefetched_and_marked_for_replacement(self):
        from agent import _coding_knowledge_context

        with patch("agent.run_tool", return_value=(True, "## Async Python\nQuelle: https://docs.python.org")) as run:
            result = _coding_knowledge_context("Refactor this Python async service", None)
        run.assert_called_once()
        self.assertIn("LOKALE CODING-WISSENSBASIS", result)
        self.assertIn("https://docs.python.org", result)

    def test_coding_prefetch_is_removed_before_the_next_run(self):
        from agent import _strip_injected_system_context

        result = _strip_injected_system_context(
            "Basisprompt\nLOKALE CODING-WISSENSBASIS (vorab abgerufen; quellenbelegte Referenzen):\nAltwissen"
        )
        self.assertNotIn("Altwissen", result)
        self.assertEqual(result.strip(), "Basisprompt")
    def test_index_lists_programming_domains(self):
        from coding_knowledge import coding_knowledge_summary

        summary = coding_knowledge_summary()
        self.assertIn("tests", summary.casefold())
        self.assertIn("security", summary.casefold())
        self.assertIn("concurrency", summary.casefold())

    def test_agent_memory_reference_distinguishes_thread_state_from_shared_store(self):
        from coding_knowledge import search_coding_knowledge

        result = search_coding_knowledge(
            "agent thread-scoped memory cross-chat checkpoint shared store"
        )
        self.assertIn("Thread-spezifisches Agentengedächtnis", result)
        self.assertIn("thread", result.casefold())
        self.assertIn("https://langchain-ai.github.io/langgraph/", result)

    def test_async_query_returns_relevant_sourced_guidance(self):
        from coding_knowledge import search_coding_knowledge

        result = search_coding_knowledge("JavaScript async promises cancellation event loop")
        self.assertIn("Promise", result)
        self.assertIn("AbortController", result)
        self.assertIn("https://developer.mozilla.org/", result)

    def test_language_and_ui_topics_have_direct_references(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("Python asyncio blocks the event loop with CPU work", "Python asyncio"),
            ("C# Task async await cancellation token", "C# Task-based Asynchronous Pattern"),
            ("Go goroutine channels and race detector", "Go Goroutines"),
            ("HTML CSS accessibility keyboard focus reduced motion", "Web-UI-Zugaenglichkeit"),
            ("agent repository map architect editor", "Agentische Repository-Kartierung"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                self.assertIn(expected, search_coding_knowledge(query))

    def test_common_language_and_database_topics_have_primary_sources(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("TypeScript strict types interfaces modules", "TypeScript"),
            ("modern C++ memory safety RAII static analysis", "C++"),
            ("Java concurrency threads executors deadlock", "Java"),
            ("SQL injection parameterized queries", "SQL"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn(expected, result)
                self.assertIn("Quellen:\n- https://", result)

    def test_additional_language_and_systems_topics_have_primary_sources(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("Kotlin coroutine cancellation structured concurrency", "Kotlin Coroutines"),
            ("Swift concurrency actors async await", "Swift Concurrency"),
            ("LLVM compiler intermediate representation optimization pipeline", "Compiler Pipelines"),
            ("Bash shell script quoting subprocess process boundaries", "Shell Scripts"),
            ("HTTP TLS network protocol connection timeouts", "Network Protocol Boundaries"),
            ("algorithm data structures complexity big O", "Algorithms and Data Structures"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn(expected, result)
                self.assertIn("Quellen:\n- https://", result)

    def test_runtime_abi_version_control_and_dynamic_web_language_coverage(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("Python object model GIL JVM heap garbage collection Ruby GC", "Runtime Memory Models"),
            ("C ABI x64 calling convention symbols linker dynamic libraries", "Native ABI and Linking"),
            ("Git rebase merge conflict worktree recover history", "Git History and Integration"),
            ("PHP types exceptions Composer Laravel request lifecycle", "PHP Runtime and Web Applications"),
            ("Ruby object model modules exceptions Rails jobs lifecycle", "Ruby Runtime and Web Applications"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query, limit=1)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn("Quellen:\n- https://", result)

    def test_foundational_code_mechanics_find_domain_specific_guidance(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("C dangling pointers free use after free undefined behavior", "C Pointer Lifetime"),
            ("property based testing invariants fuzz input parsers", "Property-Based and Fuzz Testing"),
            ("cache invalidation TTL cache stampede stale data", "Cache Correctness and Invalidation"),
            ("PostgreSQL EXPLAIN ANALYZE indexes query plan", "SQL Query Plans and Indexes"),
            ("retry backoff jitter overload cascading failures", "Retries, Backoff and Overload"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn("Quellen:\n- https://", result)

    def test_agent_workflow_query_finds_execution_state_and_resume_guidance(self):
        from coding_knowledge import search_coding_knowledge

        result = search_coding_knowledge(
            "agent tool loop checkpoint persistent state resume tracing interrupted execution"
        )

        self.assertTrue(result.startswith("## Agentische Tool-Loops"), result.splitlines()[0])
        self.assertIn("Werkzeugergebnis", result)
        self.assertIn("resume", result.casefold())
        self.assertIn("https://openai.github.io/openai-agents-python/", result)
        self.assertIn("langchain-ai.github.io/langgraph", result)

    def test_german_agent_resume_query_finds_same_reference(self):
        from coding_knowledge import search_coding_knowledge

        result = search_coding_knowledge(
            "Wie führt der Agent einen Auftrag mit Werkzeugen aus und setzt nach Abbruch fort?"
        )

        self.assertTrue(result.startswith("## Agentische Tool-Loops"), result.splitlines()[0])

    def test_frontend_mobile_game_graphics_ml_and_operations_domains_are_retrievable(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("React frontend UI state duplicate derived state component sharing", "Frontend State"),
            ("Android mobile app architecture data repository UI layer", "Mobile App Architecture"),
            ("Godot game engine scene tree signals dependency injection", "Game Scene Architecture"),
            ("Vulkan GPU graphics synchronization fences semaphores memory barriers", "GPU Graphics Synchronization"),
            ("PyTorch machine learning profiler training inference performance", "ML Profiling"),
            ("Scala functional programming immutable values higher order functions", "Functional Programming"),
            ("Kubernetes container deployment resources control plane workloads", "Container Operations"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn("Quellen:\n- https://", result)

    def test_framework_and_web_platform_gaps_return_specific_official_guidance(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("FastAPI dependency injection lifespan middleware async testing", "FastAPI"),
            ("Django ORM migrations transaction middleware cache testing", "Django"),
            ("WebAssembly WASI memory model linking host functions imports exports", "WebAssembly"),
            ("CSS container queries grid layout cascade tokens design systems", "CSS Layout, Cascade und Design Tokens"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn("Quellen:\n- https://", result)

    def test_missing_cross_domain_topics_return_specific_sourced_guidance(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("A* pathfinding heuristic graph shortest path admissible", "A* Pathfinding"),
            ("OAuth2 OpenID Connect PKCE authorization redirect token scope", "OAuth 2.0 and OpenID Connect"),
            ("cryptography key rotation lifecycle key management cryptoperiod", "Cryptographic Key Lifecycle"),
            ("plugin architecture extension points importlib.metadata entry points", "Plugin Architecture and Extension Points"),
            ("GraphQL schema resolver DataLoader N+1 batching", "GraphQL Resolvers and Data Loading"),
            ("Vulkan OpenGL shader graphics pipeline synchronization", "Graphics Pipelines and Shaders"),
            ("Android Jetpack Compose architecture state lifecycle", "Android UI State and Lifecycle"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query, limit=1)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])
                self.assertIn("Quellen:\n- https://", result)

    def test_cross_domain_knowledge_retrieval_handles_german_queries(self):
        from coding_knowledge import search_coding_knowledge

        cases = (
            ("A Stern Pfadfindung Heuristik kuerzester Weg", "A* Pathfinding"),
            ("Anmeldung OAuth OpenID Weiterleitung Token PKCE", "OAuth 2.0 and OpenID Connect"),
            ("Schluesselverwaltung Rotation Cryptoperiod Verschluesselung", "Cryptographic Key Lifecycle"),
            ("Plugin Erweiterung Entry Points Laden Manifest", "Plugin Architecture and Extension Points"),
            ("GraphQL Resolver Datenlader N plus eins Batch", "GraphQL Resolvers and Data Loading"),
            ("Vulkan Shader Pipeline Synchronisation Grafik", "Graphics Pipelines and Shaders"),
            ("Android Jetpack Compose UI Zustand Lebenszyklus", "Android UI State and Lifecycle"),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                result = search_coding_knowledge(query, limit=1)
                self.assertTrue(result.startswith(f"## {expected}"), result.splitlines()[0])

    def test_project_research_is_recalled_on_a_later_coding_turn(self):
        import asyncio
        import tempfile
        from agent import Agent
        from tools import Workspace

        saved = [{
            "title": "React state guidance",
            "url": "https://react.dev/learn/managing-state",
            "query": "React state and derived values",
            "content": "Avoid storing redundant state; derive values when rendering.",
        }]

        class Store:
            def __init__(self):
                self.queries = []

            def search_knowledge(self, project_id, query, limit):
                self.queries.append((project_id, query, limit))
                return saved

        class Model:
            def __init__(self):
                self.system = ""

            async def stream_chat(self, **kwargs):
                self.system = "\n".join(
                    str(message.get("content") or "")
                    for message in kwargs.get("messages", [])
                    if message.get("role") == "system"
                )
                yield {"kind": "content", "text": "Use derived state for the display value."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        store = Store()
        model = Model()
        task = "Explain this React component's state design"
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(
                model, Workspace(temp), task, project_store=store,
                project_id="project-1", no_knowledge=False,
            )

            async def execute():
                return [event async for event in agent._run(
                    [{"role": "system", "content": "Base"},
                     {"role": "user", "content": task}],
                    task, allow_reflect=False,
                )]

            events = asyncio.run(execute())

        self.assertTrue(store.queries)
        self.assertIn("React state guidance", model.system)
        self.assertIn("https://react.dev/learn/managing-state", model.system)
        self.assertTrue(any(event.get("type") == "final" for event in events))

    def test_unknown_topic_does_not_claim_local_coverage(self):
        from coding_knowledge import search_coding_knowledge

        result = search_coding_knowledge("quantum entanglement quasifictional photonic")
        self.assertIn("Keine passende lokale Referenz", result)
        self.assertIn("web_search", result)

    def test_unrelated_generic_matches_do_not_hide_missing_framework_coverage(self):
        from coding_knowledge import search_coding_knowledge

        for query in (
            "discord.py app_commands Client tree slash command",
            "PyTorch DataLoader custom training loop",
            "mycustomframework quux API integration",
            "mydjangoish web api async service",
            "wasm quux generic service",
            "mycustomcss zorlax widget",
        ):
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertIn("Keine passende lokale Referenz", result)
                self.assertIn("web_search", result)

    def test_related_local_references_still_rank_for_specific_queries(self):
        from coding_knowledge import search_coding_knowledge

        self.assertTrue(search_coding_knowledge(
            "Python asyncio event loop blocking CPU work",
        ).startswith("## Python asyncio"))
        self.assertTrue(search_coding_knowledge(
            "HTTP API schemas compatibility contract",
        ).startswith("## HTTP APIs"))

    def test_search_does_not_overstate_coverage_from_generic_overlap(self):
        from coding_knowledge import search_coding_knowledge

        architecture = search_coding_knowledge(
            "code architecture module boundaries refactoring tests", limit=4,
        )
        self.assertTrue(architecture.startswith("## Modulgrenzen und Verantwortlichkeiten"))
        self.assertNotIn("## Mobile App Architecture", architecture)

        rust = search_coding_knowledge("Rust macros async traits", limit=4)
        self.assertIn("Keine passende lokale Referenz", rust)

        database = search_coding_knowledge("database indexing transaction isolation", limit=4)
        self.assertIn("SQL Query Plans and Indexes", database)

    def test_synonym_expansion_does_not_claim_unrelated_framework_coverage(self):
        from coding_knowledge import search_coding_knowledge

        for query in (
            "mydjangoish zorlax service",
            "wasm quux generic service",
            "mycustomcss zorlax widget",
        ):
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertIn("Keine passende lokale Referenz", result)
                self.assertIn("web_search", result)

    def test_core_engineering_topics_have_specific_source_linked_references(self):
        from coding_knowledge import search_coding_knowledge

        expected = {
            "object oriented composition inheritance polymorphism SOLID interfaces":
                "Object-Oriented Design and Composition",
            "design patterns strategy observer adapter dependency inversion":
                "Design Patterns and Their Tradeoffs",
            "build system dependency graph incremental build reproducible packages":
                "Build Graphs, Incremental Builds, and Reproducibility",
            "web research sources citations knowledge persistence retrieval":
                "Web Research, Evidence, and Durable Knowledge",
        }
        for query, title in expected.items():
            with self.subTest(query=query):
                result = search_coding_knowledge(query)
                self.assertTrue(result.startswith(f"## {title}"), result[:500])
                self.assertIn("https://", result)

    def test_query_and_result_limit_are_bounded(self):
        from coding_knowledge import search_coding_knowledge

        self.assertIn("Coding-", search_coding_knowledge("  "))
        result = search_coding_knowledge("Python modules testing exceptions packages", limit=100)
        self.assertLessEqual(result.count("## "), 6)


if __name__ == "__main__":
    unittest.main()
