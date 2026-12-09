"""Regressionen zur zweiten Plattform-Welle (Orchestrierung bis IDE)."""
import json
import threading
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import TOOL_FUNCS, TOOL_SCHEMAS, Workspace, run_tool
from platform_tools import _load
import platform_orchestration


class PlatformOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.temp.name)
        with platform_orchestration._VECTOR_RUNTIME_EMBEDDING_CACHE_LOCK:
            platform_orchestration._VECTOR_RUNTIME_EMBEDDING_CACHE.clear()
            platform_orchestration._VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE = 0
        (Path(self.temp.name) / "docs").mkdir()
        (Path(self.temp.name) / "docs" / "a.md").write_text(
            "Infliction nutzt Vektorsuche und Kontextpakete fuer Agenten.\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def call(self, tool_name, **args):
        return run_tool(self.ws, tool_name, args)

    def test_registration_and_catalog_groups(self):
        names = {s["function"]["name"] for s in TOOL_SCHEMAS}
        expected = {
            "agent_mesh_tool", "model_tool", "context_tool", "vector_tool",
            "reranker_tool", "sandbox_tool", "database_tool", "e2e_tool", "cicd_tool", "ide_tool",
            "watch_tool",
        }
        self.assertTrue(expected <= names)
        self.assertTrue(expected <= set(TOOL_FUNCS))

    def test_vector_schema_exposes_metadata_filter_contract(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "vector_tool"
        )
        properties = schema["parameters"]["properties"]
        self.assertIn("evaluate", properties["action"]["enum"])
        self.assertIn("cases", properties)
        for field in ("language", "path_filter", "version", "file_type"):
            self.assertEqual(properties[field]["type"], "string")
        self.assertIn("SHA-256", properties["version"]["description"])

    def test_vector_background_index_can_be_started_and_observed(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "vector_tool"
        )
        actions = schema["parameters"]["properties"]["action"]["enum"]
        self.assertIn("background_index", actions)
        self.assertIn("background_status", actions)
        self.assertIn("background_cancel", actions)

        ok, output = self.call(
            "vector_tool", action="background_index", path="docs",
            collection="background", priority="normal",
        )
        self.assertTrue(ok, output)
        job_id = json.loads(output)["job_id"]
        deadline = time.monotonic() + 8
        status = {}
        while time.monotonic() < deadline:
            ok, output = self.call(
                "vector_tool", action="background_status", job_id=job_id,
            )
            self.assertTrue(ok, output)
            status = json.loads(output)
            if status["state"] in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(0.025)

        self.assertEqual(status["state"], "succeeded", status)
        self.assertIn("Chunks aktualisiert", status["result"])
        ok, output = self.call(
            "vector_tool", action="query", collection="background",
            query="Vektorsuche Kontextpakete", limit=5,
        )
        self.assertTrue(ok, output)
        self.assertIn("docs/a.md", output)

    def test_background_vector_index_exposes_worker_memory_samples(self):
        from worker_memory_monitor import WORKER_MEMORY_MONITOR

        WORKER_MEMORY_MONITOR.reset()
        observed = {}

        def runner(_ws, options, _cancel, progress):
            status = WORKER_MEMORY_MONITOR.status()
            observed["during"] = next(
                (row for row in status["workers"]
                 if row["kind"] == "vector-index"), None,
            )
            progress({"phase": "scanning", "entries_visited": 1})
            return True, "Chunks aktualisiert"

        manager = platform_orchestration._BackgroundVectorIndexJobs(runner=runner)
        ok, output = manager.submit(
            self.ws, {"path": "docs", "collection": "memory", "mode": "lexical"},
            "normal",
        )
        self.assertTrue(ok, output)
        job_id = json.loads(output)["job_id"]
        deadline = time.monotonic() + 8
        state = ""
        while time.monotonic() < deadline:
            ok, output = manager.status(job_id)
            self.assertTrue(ok, output)
            state = json.loads(output)["state"]
            if state in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(0.025)
        self.assertEqual(state, "succeeded")
        self.assertIsNotNone(observed["during"])
        self.assertEqual(observed["during"]["state"], "active")
        self.assertGreaterEqual(observed["during"]["sample_count"], 1)
        final = next(
            row for row in WORKER_MEMORY_MONITOR.status()["workers"]
            if row["worker_id"] == f"vector-index:{job_id}"
        )
        self.assertEqual(final["state"], "finished")
        self.assertGreaterEqual(final["sample_count"], 1)
        self.assertGreaterEqual(final["peak_rss_bytes"], 0)
        manager.shutdown()

    def test_background_vector_index_rejects_invalid_request_before_enqueue(self):
        ok, message = self.call(
            "vector_tool", action="background_index", path="docs",
            collection="invalid-mode", mode="unsupported",
        )
        self.assertFalse(ok)
        self.assertIn("mode muss", message)
        ok, message = self.call(
            "vector_tool", action="background_index", path="missing-folder",
            collection="invalid-path",
        )
        self.assertFalse(ok)
        self.assertIn("Indexpfad", message)

    def test_background_vector_index_queue_honors_priority_and_queued_cancel(self):
        manager_started = threading.Event()
        release_first = threading.Event()
        order = []

        def runner(_ws, options, _cancel, _progress):
            path = options["path"]
            if path == "block":
                manager_started.set()
                release_first.wait(2)
            order.append(path)
            return True, path

        manager = platform_orchestration._BackgroundVectorIndexJobs(runner=runner)
        try:
            def submit(path, priority):
                ok, output = manager.submit(self.ws, {
                    "path": path, "collection": "priority", "mode": "lexical",
                    "embedding_model": "",
                }, priority)
                self.assertTrue(ok, output)
                return json.loads(output)["job_id"]

            first = submit("block", "normal")
            self.assertTrue(manager_started.wait(1))
            low = submit("low", "low")
            high = submit("high", "critical")
            self.assertTrue(manager.cancel(low)[0])
            release_first.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                states = {
                    job_id: json.loads(manager.status(job_id)[1])["state"]
                    for job_id in (first, low, high)
                }
                if states[first] == states[high] == "succeeded":
                    break
                time.sleep(0.01)
            self.assertEqual(states[low], "cancelled")
            self.assertEqual(order, ["block", "high"])
        finally:
            release_first.set()
            manager.shutdown()

    def test_background_vector_index_can_cancel_running_work(self):
        started = threading.Event()

        def runner(_ws, _options, cancel_event, _progress):
            started.set()
            cancel_event.wait(2)
            return False, "cancelled by request"

        manager = platform_orchestration._BackgroundVectorIndexJobs(runner=runner)
        try:
            ok, output = manager.submit(self.ws, {
                "path": "running", "collection": "cancel",
                "mode": "lexical", "embedding_model": "",
            }, "normal")
            self.assertTrue(ok, output)
            job_id = json.loads(output)["job_id"]
            self.assertTrue(started.wait(1))
            ok, cancel_output = manager.cancel(job_id)
            self.assertTrue(ok, cancel_output)
            deadline = time.monotonic() + 2
            status = json.loads(manager.status(job_id)[1])
            while status["state"] not in {"cancelled", "failed", "succeeded"} and time.monotonic() < deadline:
                time.sleep(0.01)
                status = json.loads(manager.status(job_id)[1])
            self.assertEqual(status["state"], "cancelled", status)
        finally:
            manager.shutdown()

    def test_vector_index_memory_pressure_cancels_noncritical_jobs_and_keeps_critical(self):
        started = threading.Event()
        release = threading.Event()

        def runner(_ws, options, cancel_event, _progress):
            if options["path"] == "running":
                started.set()
                cancel_event.wait(2)
                return False, "abgebrochen"
            return True, options["path"]

        manager = platform_orchestration._BackgroundVectorIndexJobs(runner=runner)
        try:
            def submit(path, priority):
                ok, output = manager.submit(self.ws, {
                    "path": path, "collection": "pressure", "mode": "lexical",
                    "embedding_model": "",
                }, priority)
                self.assertTrue(ok, output)
                return json.loads(output)["job_id"]

            running_id = submit("running", "normal")
            self.assertTrue(started.wait(1))
            low_id = submit("low", "low")
            critical_id = submit("critical", "critical")

            result = manager.cancel_for_memory_pressure()

            self.assertIn(running_id, result["cancelled"])
            self.assertIn(low_id, result["cancelled"])
            self.assertEqual(result["kept"], [critical_id])
            states = {
                job_id: json.loads(manager.status(job_id)[1])
                for job_id in (running_id, low_id, critical_id)
            }
            self.assertEqual(states[running_id]["state"], "cancelling")
            self.assertEqual(states[low_id]["state"], "cancelled")
            self.assertEqual(states[critical_id]["state"], "queued")
            self.assertEqual(states[low_id]["progress"]["phase"], "cancelled")
            release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state = json.loads(manager.status(running_id)[1])["state"]
                if state in {"cancelled", "failed", "succeeded"}:
                    break
                time.sleep(0.01)
            self.assertEqual(state, "cancelled")
        finally:
            release.set()
            manager.shutdown()

    def test_background_vector_index_manager_can_restart_after_shutdown(self):
        manager = platform_orchestration._BackgroundVectorIndexJobs(
            runner=lambda _ws, options, _cancel, _progress: (True, options["path"]),
        )
        try:
            def submit(path):
                ok, output = manager.submit(self.ws, {
                    "path": path, "collection": "restart", "mode": "lexical",
                    "embedding_model": "",
                }, "normal")
                self.assertTrue(ok, output)
                return json.loads(output)["job_id"]

            first = submit("first")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if json.loads(manager.status(first)[1])["state"] == "succeeded":
                    break
                time.sleep(0.01)
            self.assertEqual(json.loads(manager.status(first)[1])["state"], "succeeded")
            manager.shutdown()

            second = submit("second")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                status = json.loads(manager.status(second)[1])
                if status["state"] in {"succeeded", "failed", "cancelled"}:
                    break
                time.sleep(0.01)
            self.assertEqual(status["state"], "succeeded", status)
        finally:
            manager.shutdown()

    def test_cancelled_background_index_keeps_the_previous_collection(self):
        collection = "cancel-preserves"
        self.assertTrue(self.call("vector_tool", action="index", path="docs",
                                  collection=collection)[0])
        before = _load(self.ws, "vector_store", {})[collection]
        (Path(self.temp.name) / "docs" / "b.md").write_text(
            "A new chunk that must not be committed after cancellation.",
            encoding="utf-8",
        )
        token_started = threading.Event()
        release_tokenizer = threading.Event()
        original_tokens = platform_orchestration._tokens

        def blocked_tokens(text):
            token_started.set()
            release_tokenizer.wait(2)
            return original_tokens(text)

        with patch.object(platform_orchestration, "_tokens", side_effect=blocked_tokens):
            ok, output = self.call(
                "vector_tool", action="background_index", path="docs",
                collection=collection,
            )
            self.assertTrue(ok, output)
            job_id = json.loads(output)["job_id"]
            self.assertTrue(token_started.wait(1))
            self.assertTrue(self.call(
                "vector_tool", action="background_cancel", job_id=job_id,
            )[0])
            release_tokenizer.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                ok, output = self.call(
                    "vector_tool", action="background_status", job_id=job_id,
                )
                self.assertTrue(ok, output)
                state = json.loads(output)["state"]
                if state in {"succeeded", "failed", "cancelled"}:
                    break
                time.sleep(0.01)

        self.assertEqual(state, "cancelled")
        self.assertEqual(_load(self.ws, "vector_store", {})[collection], before)

    def test_agent_mesh_roles_teams_and_history(self):
        ok, text = self.call("agent_mesh_tool", action="roles")
        self.assertTrue(ok, text)
        self.assertIn("explore", text)
        ok, text = self.call("agent_mesh_tool", action="team_create",
                             team="analysten", role="explore,review")
        self.assertTrue(ok, text)
        ok, text = self.call("agent_mesh_tool", action="team_list")
        self.assertTrue(ok)
        self.assertIn("analysten", text)
        ok, text = self.call("agent_mesh_tool", action="history")
        self.assertTrue(ok, text)

    def test_model_tool_validation_rate_and_quality(self):
        ok, text = self.call("model_tool", action="structured",
                             payload='{"name":"Infliction","n":3}',
                             schema=json.dumps({"required": ["name"],
                                                "properties": {"n": {"type": "integer"}}}))
        self.assertTrue(ok, text)
        ok, text = self.call("model_tool", action="structured",
                             payload='{"n":"falsch"}',
                             schema=json.dumps({"required": ["n"],
                                                "properties": {"n": {"type": "integer"}}}))
        self.assertFalse(ok)
        self.assertIn("Schema verletzt", text)
        ok, text = self.call("model_tool", action="switch", model="qwythos-v2-mtp-q6k:latest")
        self.assertTrue(ok)
        ok, text = self.call("model_tool", action="history")
        self.assertIn("q6k", text)
        ok, text = self.call("model_tool", action="rate_limit", model="ollama", retries=3)
        self.assertTrue(ok)
        self.assertIn("8s", text)
        ok, text = self.call("model_tool", action="quality",
                             text="Datei: agent.py:42. pytest bestanden. https://example.org "
                                  "Eine ausfuehrliche Begruendung mit genug Zeichen.")
        self.assertTrue(ok)
        self.assertIn("Qualitaetsscore:", text)

    def test_context_packets_decisions_and_prune(self):
        ok, _ = self.call("context_tool", action="save", name="run-1",
                          content="Zeile A\nZeile A\nZeile B")
        self.assertTrue(ok)
        ok, text = self.call("context_tool", action="load", name="run-1")
        self.assertTrue(ok)
        self.assertIn("Zeile A", text)
        ok, text = self.call("context_tool", action="list")
        self.assertIn("run-1", text)
        ok, _ = self.call("context_tool", action="decide", name="Modell",
                          content="q4km bleibt Standard")
        self.assertTrue(ok)
        ok, text = self.call("context_tool", action="decisions")
        self.assertIn("q4km", text)
        ok, text = self.call("context_tool", action="prune")
        self.assertTrue(ok)
        self.assertIn("1 doppelte Zeilen", text)

    def test_vector_index_and_query(self):
        ok, text = self.call("vector_tool", action="index", path="docs",
                             collection="projekt")
        self.assertTrue(ok, text)
        self.assertIn("Chunks", text)
        ok, text = self.call("vector_tool", action="query", query="Vektorsuche Agenten",
                             collection="projekt")
        self.assertTrue(ok, text)
        self.assertIn("docs/a.md", text)
        ok, text = self.call("vector_tool", action="collections")
        self.assertIn("projekt", text)
        ok, text = self.call("vector_tool", action="clear", collection="projekt")
        self.assertTrue(ok)

    def test_vector_metadata_filters_restrict_candidates_by_language_path_type_and_version(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.py").write_text("sharedmarker python source", encoding="utf-8")
        (docs / "b.js").write_text("sharedmarker javascript source", encoding="utf-8")
        (docs / "c.md").write_text("sharedmarker markdown source", encoding="utf-8")
        self.assertTrue(self.call(
            "vector_tool", action="index", path="docs", collection="metadata",
        )[0])
        rows = _load(self.ws, "vector_store", {})["metadata"]
        python_version = next(
            row["source_sha256"] for row in rows
            if row.get("record_type") == "file_state" and row.get("path") == "docs/a.py"
        )

        cases = [
            ({"language": "python"}, "docs/a.py#0", ("docs/b.js", "docs/c.md")),
            ({"path_filter": "docs/*.js"}, "docs/b.js#0", ("docs/a.py", "docs/c.md")),
            ({"file_type": ".md"}, "docs/c.md#0", ("docs/a.py", "docs/b.js")),
            ({"version": python_version[:12]}, "docs/a.py#0", ("docs/b.js", "docs/c.md")),
            ({"language": "py", "path_filter": "docs/a.py",
              "version": python_version}, "docs/a.py#0", ("docs/b.js", "docs/c.md")),
        ]
        for filters, expected, excluded in cases:
            with self.subTest(filters=filters):
                ok, text = self.call(
                    "vector_tool", action="query", query="sharedmarker",
                    collection="metadata", **filters,
                )
                self.assertTrue(ok, text)
                self.assertIn(expected, text)
                for path in excluded:
                    self.assertNotIn(path, text)

    def test_vector_metadata_filters_reject_unknown_or_unsafe_values(self):
        self.assertTrue(self.call(
            "vector_tool", action="index", path="docs", collection="metadata-invalid",
        )[0])
        for filters, expected in (
            ({"language": "unknown-language"}, "language"),
            ({"file_type": ".exe"}, "file_type"),
            ({"path_filter": "../outside.py"}, "path_filter"),
            ({"path_filter": "C:/outside.py"}, "path_filter"),
            ({"version": "not-a-hash"}, "version"),
        ):
            with self.subTest(filters=filters):
                ok, text = self.call(
                    "vector_tool", action="query", query="anything",
                    collection="metadata-invalid", **filters,
                )
                self.assertFalse(ok)
                self.assertIn(expected, text)

    def test_vector_metadata_filters_also_restrict_hybrid_symbol_matches(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.py").write_text(
            "def shared_handler():\n    return 'sharedmarker'\n", encoding="utf-8",
        )
        (docs / "b.js").write_text(
            "function shared_handler() { return 'sharedmarker'; }\n", encoding="utf-8",
        )

        def embed(texts, _model):
            return "d" * 64, [[1.0, 0.0] for _ in texts]

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embed):
            ok, text = self.call(
                "vector_tool", action="index", path="docs", collection="metadata-hybrid",
                mode="hybrid", embedding_model="embed:hybrid",
            )
            self.assertTrue(ok, text)
            ok, text = self.call(
                "vector_tool", action="query", query="sharedmarker",
                collection="metadata-hybrid", mode="hybrid",
                embedding_model="embed:hybrid", symbol_query="shared_handler",
                language="python",
            )

        self.assertTrue(ok, text)
        self.assertIn("docs/a.py", text)
        self.assertNotIn("docs/b.js", text)
        self.assertIn("shared_handler", text)

    def test_vector_retrieval_evaluation_reports_recall_precision_mrr_and_ndcg(self):
        docs = Path(self.temp.name, "docs")
        (docs / "database.md").write_text(
            "database connection pool health", encoding="utf-8",
        )
        (docs / "network.md").write_text(
            "network retry timeout backoff", encoding="utf-8",
        )
        (docs / "unrelated.md").write_text(
            "flower garden sunlight", encoding="utf-8",
        )
        self.assertTrue(self.call(
            "vector_tool", action="index", path="docs", collection="evaluation",
        )[0])

        ok, text = self.call(
            "vector_tool", action="evaluate", collection="evaluation", limit=2,
            cases=[
                {"query": "database connection", "relevant_paths": ["docs/database.md"]},
                {"query": "retry timeout", "relevant_paths": ["docs/network.md"]},
            ],
        )

        self.assertTrue(ok, text)
        result = json.loads(text)
        self.assertEqual(result["case_count"], 2)
        self.assertEqual(result["metrics"]["recall_at_k"], 1.0)
        self.assertEqual(result["metrics"]["precision_at_k"], 0.5)
        self.assertEqual(result["metrics"]["mrr"], 1.0, result)
        self.assertEqual(result["metrics"]["ndcg_at_k"], 1.0)

    def test_vector_retrieval_evaluation_rejects_invalid_ground_truth(self):
        self.assertTrue(self.call(
            "vector_tool", action="index", path="docs", collection="evaluation-invalid",
        )[0])
        for cases in (
            [],
            [{"query": "", "relevant_paths": ["docs/a.md"]}],
            [{"query": "valid query", "relevant_paths": []}],
            [{"query": "valid query", "relevant_paths": ["../outside.md"]}],
        ):
            with self.subTest(cases=cases):
                ok, text = self.call(
                    "vector_tool", action="evaluate", collection="evaluation-invalid",
                    cases=cases,
                )
                self.assertFalse(ok)

    def test_vector_retrieval_evaluation_measures_the_filtered_reranked_order(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("database connection old pool", encoding="utf-8")
        (docs / "b.md").write_text("database connection current pool", encoding="utf-8")
        self.assertTrue(self.call(
            "vector_tool", action="index", path="docs", collection="evaluation-rerank",
        )[0])

        def rerank_current_pool(_query, candidates):
            return sorted(
                [(index, 0.9 if "current" in text else 0.1)
                 for index, text in enumerate(candidates)],
                key=lambda row: -row[1],
            )

        with patch.object(platform_orchestration, "_rerank_local_candidates",
                          side_effect=rerank_current_pool) as reranker, \
                patch.object(platform_orchestration, "_load_reranker_status",
                             return_value={"model_id": "test-reranker"}):
            ok, text = self.call(
                "vector_tool", action="evaluate", collection="evaluation-rerank",
                limit=2, rerank=True, rerank_candidates=2,
                path_filter="docs/*.md",
                cases=[{"query": "database connection", "relevant_paths": ["docs/b.md"]}],
            )

        self.assertTrue(ok, text)
        reranker.assert_called_once()
        result = json.loads(text)
        self.assertEqual(result["metrics"]["recall_at_k"], 1.0)
        self.assertEqual(result["metrics"]["mrr"], 1.0, result)
        self.assertEqual(result["cases"][0]["retrieved_paths"][0], "docs/b.md")

    def test_vector_semantic_query_finds_related_chunks_and_persists_model_version(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("Volcanic ash rises above the crater.", encoding="utf-8")
        (docs / "b.md").write_text("Botanical gardens preserve rare flowers.", encoding="utf-8")

        def embed(texts, _model):
            vectors = []
            for text in texts:
                if "Botanical" in text or "gardens" in text:
                    vectors.append([0.0, 1.0])
                else:
                    vectors.append([1.0, 0.0])
            return "a" * 64, vectors

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embed, create=True):
            ok, text = self.call(
                "vector_tool", action="index", path="docs", collection="semantic",
                mode="semantic", embedding_model="nomic-embed-text:1.0",
            )
            self.assertTrue(ok, text)
            ok, text = self.call(
                "vector_tool", action="query", query="tectonic eruption",
                collection="semantic", mode="semantic",
                embedding_model="nomic-embed-text:1.0",
            )

        self.assertTrue(ok, text)
        self.assertIn("docs/a.md#0", text)
        self.assertLess(text.index("docs/a.md#0"), text.index("docs/b.md#0"))
        rows = _load(self.ws, "vector_store", {})["semantic"]
        embedded = [row for row in rows if row.get("record_type") == "chunk"]
        self.assertEqual(len(embedded), 2)
        self.assertTrue(all(row.get("embedding_schema") == 1 for row in embedded))
        self.assertTrue(all(row.get("embedding_model") == "nomic-embed-text:1.0"
                            for row in embedded))
        self.assertTrue(all(row.get("embedding_digest") == "a" * 64
                            for row in embedded))
        self.assertTrue(all(isinstance(row.get("embedding_q8"), str) for row in embedded))

    def test_vector_semantic_query_does_not_silently_fall_back_when_local_embeddings_fail(self):
        self.assertTrue(self.call("vector_tool", action="index", path="docs",
                                  collection="semantic-failure")[0])
        before = _load(self.ws, "vector_store", {})["semantic-failure"]

        def fail(_texts, _model):
            raise RuntimeError("embedding model unavailable")

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=fail, create=True):
            ok, text = self.call(
                "vector_tool", action="query", query="Infliction retrieval",
                collection="semantic-failure", mode="semantic",
                embedding_model="missing:1",
            )

        self.assertFalse(ok)
        self.assertIn("semantic", text.casefold())
        self.assertIn("unavailable", text.casefold())
        self.assertEqual(_load(self.ws, "vector_store", {})["semantic-failure"], before)

    def test_vector_semantic_reindex_refreshes_chunks_when_model_digest_changes(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("Stable source material for semantic indexing.", encoding="utf-8")

        def embedding(digest):
            def run(texts, _model):
                return digest, [[1.0, 0.0] for _ in texts]
            return run

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embedding("a" * 64), create=True):
            ok, text = self.call(
                "vector_tool", action="index", path="docs", collection="versioned",
                mode="semantic", embedding_model="embed:stable",
            )
        self.assertTrue(ok, text)
        self.assertIn("1 Dateien gelesen", text)

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embedding("b" * 64), create=True):
            ok, text = self.call(
                "vector_tool", action="index", path="docs", collection="versioned",
                mode="semantic", embedding_model="embed:stable",
            )

        self.assertTrue(ok, text)
        self.assertIn("0 Dateien unveraendert", text)
        rows = _load(self.ws, "vector_store", {})["versioned"]
        self.assertTrue(all(row.get("embedding_digest") == "b" * 64
                            for row in rows if row.get("record_type") == "chunk"))

    def test_vector_semantic_embedding_cache_reuses_content_across_collections(self):
        calls = []

        def embedding(texts, _model):
            calls.append(list(texts))
            return "d" * 64, [[1.0, 0.0] for _ in texts]

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embedding, create=True):
            first_ok, first_text = self.call(
                "vector_tool", action="index", path="docs", collection="cache-first",
                mode="semantic", embedding_model="embed:cache-test",
            )
            self.assertTrue(first_ok, first_text)
            calls.clear()
            second_ok, second_text = self.call(
                "vector_tool", action="index", path="docs", collection="cache-second",
                mode="semantic", embedding_model="embed:cache-test",
            )

        self.assertTrue(second_ok, second_text)
        self.assertIn("Embedding-Cache: 1 wiederverwendet", second_text)
        self.assertEqual(calls, [[]])
        cache = _load(self.ws, "embedding_cache", {})
        self.assertEqual(cache.get("schema"), 1)
        self.assertEqual(len(cache.get("entries", {})), 1)
        cached_row = next(iter(cache["entries"].values()))
        self.assertEqual(cached_row.get("model"), "embed:cache-test")
        self.assertEqual(cached_row.get("model_digest"), "d" * 64)

    def test_vector_semantic_embedding_cache_ignores_corrupt_entries(self):
        from platform_tools import _save

        _save(self.ws, "embedding_cache", {
            "schema": 1,
            "entries": {"not-a-cache-key": {"embedding_q8": "corrupt"}},
        })
        calls = []

        def embedding(texts, _model):
            calls.append(list(texts))
            return "e" * 64, [[1.0, 0.0] for _ in texts]

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embedding, create=True):
            ok, text = self.call(
                "vector_tool", action="index", path="docs", collection="cache-corrupt",
                mode="semantic", embedding_model="embed:cache-corrupt",
            )

        self.assertTrue(ok, text)
        self.assertEqual(calls[0], [])
        self.assertEqual(calls[1][0].replace("\r\n", "\n"),
                         "Infliction nutzt Vektorsuche und Kontextpakete fuer Agenten.\n")
        self.assertIn("Embedding-Cache: 0 wiederverwendet", text)

    def test_vector_semantic_cache_write_failure_does_not_hide_successful_index(self):
        original_save = platform_orchestration._save

        def save(ws, name, value):
            if name == "embedding_cache":
                raise OSError("cache volume unavailable")
            return original_save(ws, name, value)

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          return_value=("f" * 64, [[1.0, 0.0]]), create=True), \
                patch.object(platform_orchestration, "_save", side_effect=save):
            ok, text = self.call(
                "vector_tool", action="index", path="docs", collection="cache-write-failure",
                mode="semantic", embedding_model="embed:cache-write-failure",
            )

        self.assertTrue(ok, text)
        self.assertIn("der Index ist aktuell", text)
        self.assertTrue(any(
            row.get("record_type") == "chunk"
            for row in _load(self.ws, "vector_store", {}).get("cache-write-failure", [])
        ))

    def test_vector_hybrid_query_combines_lexical_and_semantic_rankings(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("amber lexical match", encoding="utf-8")
        (docs / "b.md").write_text("related concept without query terms", encoding="utf-8")
        (docs / "symbols.py").write_text(
            "def handle_amber():\n    return 'related concept'\n", encoding="utf-8",
        )

        def embed(texts, _model):
            vectors = []
            for text in texts:
                if "related concept" in text or text == "amber":
                    vectors.append([1.0, 0.0])
                else:
                    vectors.append([0.0, 1.0])
            return "c" * 64, vectors

        with patch.object(platform_orchestration, "_local_embedding_vectors",
                          side_effect=embed, create=True):
            self.assertTrue(self.call(
                "vector_tool", action="index", path="docs", collection="hybrid",
                mode="hybrid", embedding_model="embed:hybrid",
            )[0])
            ok, text = self.call(
                "vector_tool", action="query", query="amber", collection="hybrid",
                mode="hybrid", embedding_model="embed:hybrid",
                symbol_query="handle_amber",
            )

        self.assertTrue(ok, text)
        self.assertIn("Suche: hybrid", text)
        self.assertLess(text.index("docs/a.md#0"), text.index("docs/b.md#0"))
        self.assertIn("Symbolische Treffer", text)
        self.assertIn("handle_amber", text)

    def test_vector_query_reranks_shortlist_before_returning_results(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("database connection setup", encoding="utf-8")
        (docs / "b.md").write_text("database connection pool lifecycle", encoding="utf-8")
        self.assertTrue(self.call(
            "vector_tool", action="index", path="docs", collection="rerank",
        )[0])

        with patch.object(platform_orchestration, "_rerank_local_candidates",
                          return_value=[(1, 0.91), (0, 0.12)]), \
                patch.object(platform_orchestration, "_load_reranker_status",
                             return_value={"model_id": "Qwen3-Reranker-0.6B-Q8_0"}):
            ok, text = self.call(
                "vector_tool", action="query", query="database connection",
                collection="rerank", rerank=True, rerank_candidates=2,
            )

        self.assertTrue(ok, text)
        self.assertLess(text.index("pool lifecycle"), text.index("setup"))
        self.assertIn("Qwen3-Reranker-0.6B-Q8_0", text)
        self.assertIn("2 Kandidaten neu sortiert", text)

    def test_local_rerank_parser_requires_a_complete_unique_candidate_order(self):
        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"results": [
                    {"index": 0, "relevance_score": 0.8},
                    {"index": 0, "relevance_score": 0.2},
                ]}

        class Client:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def post(self, *_args, **_kwargs):
                return Response()

        with patch("llama_cpp_runtime.LLAMA_CPP_RERANK_RUNTIME.status", return_value={
            "running": True, "reranking": True,
            "base_url": "http://127.0.0.1:9932/v1", "model_id": "reranker",
        }), patch.object(platform_orchestration.httpx, "Client", Client):
            with self.assertRaisesRegex(ValueError, "doppelte"):
                platform_orchestration._rerank_local_candidates("query", ["one", "two"])

    def test_reranker_tool_starts_cpu_runtime_and_waits_for_health(self):
        from llama_cpp_runtime import LLAMA_CPP_RERANK_RUNTIME

        class Response:
            is_success = True

            def raise_for_status(self):
                return None

            def json(self):
                return {"data": [{"id": "rank.gguf"}]}

        class Client:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def get(self, _url):
                return Response()

        with patch.object(LLAMA_CPP_RERANK_RUNTIME, "start", return_value={
            "running": True, "base_url": "http://127.0.0.1:9932/v1",
            "model_id": "qwen3-reranker", "model_path": "rank.gguf",
        }) as start, patch.object(LLAMA_CPP_RERANK_RUNTIME, "status", return_value={
            "running": True, "base_url": "http://127.0.0.1:9932/v1",
            "model_id": "qwen3-reranker", "model_path": "rank.gguf", "reranking": True,
        }), patch.object(platform_orchestration.httpx, "Client", Client):
            ok, text = self.call("reranker_tool", action="start",
                                 server_path="llama-server.exe", model_path="rank.gguf")

        self.assertTrue(ok, text)
        self.assertIn("CPU-only", text)
        self.assertEqual(start.call_args.kwargs["gpu_layers"], 0)
        self.assertTrue(start.call_args.kwargs["reranking"])

    def test_reranker_tool_stops_its_process_if_readiness_client_fails(self):
        from llama_cpp_runtime import LLAMA_CPP_RERANK_RUNTIME

        class BrokenClient:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                raise RuntimeError("client setup failed")

            def __exit__(self, *_args):
                return False

        with patch.object(LLAMA_CPP_RERANK_RUNTIME, "start", return_value={
            "running": True, "pid": 4244, "base_url": "http://127.0.0.1:9932/v1",
            "model_id": "rank", "model_path": "rank.gguf",
        }), patch.object(LLAMA_CPP_RERANK_RUNTIME, "status", return_value={
            "running": True, "pid": 4244, "reranking": True,
        }), patch.object(LLAMA_CPP_RERANK_RUNTIME, "stop", return_value={
            "stopped": True, "running": False,
        }) as stop, patch.object(platform_orchestration.httpx, "Client", BrokenClient):
            ok, text = self.call("reranker_tool", action="start",
                                 server_path="llama-server.exe", model_path="rank.gguf")

        self.assertFalse(ok)
        self.assertIn("client setup failed", text)
        stop.assert_called_once_with()

    def test_local_embedding_url_rejects_non_loopback_host(self):
        with patch.dict("os.environ", {"OLLAMA_HOST": "http://192.0.2.10:11434"}):
            with self.assertRaisesRegex(ValueError, "lokalen Ollama-Dienst"):
                platform_orchestration._local_embedding_vectors([], "embed:test")

    def test_local_embedding_requests_are_versioned_and_batched(self):
        digest = "d" * 64
        batches = []
        request_options = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class Client:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def get(self, url):
                self.assert_local_url(url)
                return Response({"models": [{
                    "name": "embed:test", "digest": f"sha256:{digest}",
                }]})

            def post(self, url, json):
                self.assert_local_url(url)
                batches.append(json["input"])
                request_options.append(json["options"])
                return Response({"embeddings": [[0.5, 0.25] for _ in json["input"]]})

            @staticmethod
            def assert_local_url(url):
                if not url.startswith("http://127.0.0.1:11434/"):
                    raise AssertionError(url)

        with patch.dict("os.environ", {"OLLAMA_HOST": "http://127.0.0.1:11434"}), \
                patch.object(platform_orchestration.httpx, "Client", Client):
            actual_digest, vectors = platform_orchestration._local_embedding_vectors(
                [f"chunk {index}" for index in range(25)], "embed:test",
            )

        self.assertEqual(actual_digest, digest)
        self.assertEqual(len(vectors), 25)
        self.assertEqual([len(batch) for batch in batches], [24, 1])
        self.assertEqual(request_options, [{"num_gpu": 0}, {"num_gpu": 0}])

    def test_local_embedding_runtime_cache_uses_model_version(self):
        active_digest = ["a" * 64]
        embedded_batches = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class Client:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def get(self, _url):
                return Response({"models": [{
                    "name": "embed:runtime-cache", "digest": active_digest[0],
                }]})

            def post(self, _url, json):
                embedded_batches.append(json["input"])
                return Response({"embeddings": [[0.75, -0.25] for _ in json["input"]]})

        with patch.object(platform_orchestration.httpx, "Client", Client):
            first = platform_orchestration._local_embedding_vectors(
                ["repeat this query"], "embed:runtime-cache",
            )
            second = platform_orchestration._local_embedding_vectors(
                ["repeat this query"], "embed:runtime-cache",
            )
            active_digest[0] = "b" * 64
            changed = platform_orchestration._local_embedding_vectors(
                ["repeat this query"], "embed:runtime-cache",
            )

        self.assertEqual(first[0], "a" * 64)
        self.assertEqual(second, first)
        self.assertEqual(changed[0], "b" * 64)
        self.assertEqual(embedded_batches, [["repeat this query"], ["repeat this query"]])

    def test_vector_index_is_idempotent_updates_changed_files_and_prunes_deleted_in_scope(self):
        root = Path(self.temp.name)
        (root / "outside.md").write_text("zebra außerhalb des Zielordners", encoding="utf-8")
        docs = root / "docs"
        original = docs / "a.md"
        original.write_text("amber source marker", encoding="utf-8")
        self.assertTrue(self.call("vector_tool", action="index", path=".",
                                  collection="incremental")[0])
        before = _load(self.ws, "vector_store", {})["incremental"]
        before_count = len(before)
        self.assertGreater(before_count, 1)

        ok, text = self.call("vector_tool", action="index", path="docs",
                             collection="incremental")
        self.assertTrue(ok, text)
        after_repeat = _load(self.ws, "vector_store", {})["incremental"]
        self.assertEqual(len(after_repeat), before_count)
        with patch.object(platform_orchestration, "_tokens",
                          wraps=platform_orchestration._tokens) as tokenize:
            ok, text = self.call("vector_tool", action="index", path="docs",
                                 collection="incremental")
        self.assertTrue(ok, text)
        self.assertEqual(tokenize.call_count, 0)

        original.write_text("violet source marker", encoding="utf-8")
        (docs / "b.md").write_text("cobalt second marker", encoding="utf-8")
        ok, text = self.call("vector_tool", action="index", path="docs",
                             collection="incremental")
        self.assertTrue(ok, text)
        after_change = _load(self.ws, "vector_store", {})["incremental"]
        docs_rows = [row for row in after_change if row["path"].startswith("docs/")]
        self.assertEqual({row["path"] for row in docs_rows}, {"docs/a.md", "docs/b.md"})
        docs_chunks = [row for row in docs_rows if row.get("record_type") != "file_state"]
        self.assertTrue(any("violet" in row["preview"] for row in docs_chunks))
        self.assertFalse(any("amber" in row["preview"] for row in docs_chunks))

        (docs / "b.md").unlink()
        ok, text = self.call("vector_tool", action="index", path="docs",
                             collection="incremental")
        self.assertTrue(ok, text)
        after_delete = _load(self.ws, "vector_store", {})["incremental"]
        self.assertEqual({row["path"] for row in after_delete}, {"outside.md", "docs/a.md"})

    def test_incomplete_vector_scan_keeps_unseen_existing_chunks(self):
        docs = Path(self.temp.name, "docs")
        first = docs / "a.md"
        removed_later = docs / "b.md"
        first.write_text("alpha current source", encoding="utf-8")
        removed_later.write_text("bravo source to preserve on incomplete scan", encoding="utf-8")
        self.assertTrue(self.call("vector_tool", action="index", path="docs",
                                  collection="partial")[0])
        removed_later.unlink()
        (docs / "c.md").write_text("charlie new source", encoding="utf-8")

        with patch.object(platform_orchestration, "_VECTOR_INDEX_FILE_LIMIT", 1):
            ok, text = self.call("vector_tool", action="index", path="docs",
                                 collection="partial")
        rows = _load(self.ws, "vector_store", {})["partial"]

        self.assertTrue(ok, text)
        self.assertIn("unvollstaendig", text)
        self.assertIn("docs/b.md", {row["path"] for row in rows})

    def test_vector_query_deduplicates_equal_chunks_and_keeps_all_locations(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("amber shared exact material", encoding="utf-8")
        (docs / "b.md").write_text("amber shared exact material", encoding="utf-8")
        (docs / "c.md").write_text("amber shared different context", encoding="utf-8")
        self.assertTrue(self.call("vector_tool", action="index", path="docs",
                                  collection="dedupe")[0])

        ok, text = self.call("vector_tool", action="query", query="amber shared",
                             collection="dedupe", limit=2)

        self.assertTrue(ok, text)
        self.assertIn("docs/a.md#0", text)
        self.assertIn("docs/b.md#0", text)
        self.assertIn("docs/c.md#0", text)
        self.assertIn("2 Fundstellen", text)

    def test_vector_index_reports_collection_capacity_truncation(self):
        docs = Path(self.temp.name, "docs")
        (docs / "a.md").write_text("alpha first chunk", encoding="utf-8")
        (docs / "b.md").write_text("bravo second chunk", encoding="utf-8")

        with patch.object(platform_orchestration, "_VECTOR_INDEX_COLLECTION_ROWS", 2):
            ok, text = self.call("vector_tool", action="index", path="docs",
                                 collection="bounded")
        rows = _load(self.ws, "vector_store", {})["bounded"]

        self.assertTrue(ok, text)
        self.assertIn("Speicherlimit", text)
        self.assertLessEqual(len(rows), 2)

    def test_sandbox_policy_audit_and_external_path(self):
        ok, _ = self.call("sandbox_tool", action="deny_path", target="F:/FiveM External Base")
        self.assertTrue(ok)
        ok, text = self.call("sandbox_tool", action="check",
                             target="F:/FiveM External Base/Core")
        self.assertTrue(ok)
        self.assertIn("Erlaubt: False", text)
        ok, text = self.call("sandbox_tool", action="audit")
        self.assertIn("sandbox_check", text)
        ok, text = self.call("sandbox_tool", action="status")
        self.assertIn("confirm_external", text)

    def test_database_query_and_migration(self):
        ok, text = self.call("database_tool", action="execute", path="data/app.db",
                             sql="CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT)")
        self.assertTrue(ok, text)
        ok, text = self.call("database_tool", action="query", path="data/app.db",
                             sql="INSERT INTO note (body) VALUES ('Hallo')")
        self.assertTrue(ok)
        ok, text = self.call("database_tool", action="query", path="data/app.db",
                             sql="SELECT body FROM note")
        self.assertTrue(ok)
        self.assertIn("Hallo", text)
        ok, text = self.call("database_tool", action="schema", path="data/app.db")
        self.assertIn("CREATE TABLE note", text)
        ok, text = self.call("database_tool", action="migrate", path="data/app.db",
                             migrations=json.dumps(["ALTER TABLE note ADD COLUMN tag TEXT"]))
        self.assertTrue(ok, text)

    def test_e2e_scenario_validation_without_network(self):
        steps = [{"url": "http://127.0.0.1:1/", "contains": "x"}]
        ok, text = self.call("e2e_tool", action="add", name="smoke",
                             steps=json.dumps(steps))
        self.assertTrue(ok, text)
        ok, text = self.call("e2e_tool", action="list")
        self.assertIn("smoke", text)
        ok, text = self.call("e2e_tool", action="request", url="file:///etc/passwd")
        self.assertFalse(ok)
        self.assertIn("http(s)", text)

    def test_web_watch_registration_and_validation(self):
        ok, text = self.call("watch_tool", action="add", name="doku",
                             url="https://example.org/docs", pattern=r"Version \\d+")
        self.assertTrue(ok, text)
        ok, text = self.call("watch_tool", action="list")
        self.assertIn("doku", text)
        ok, text = self.call("watch_tool", action="history")
        self.assertTrue(ok, text)
        ok, text = self.call("watch_tool", action="add", name="falsch", url="file:///etc/passwd")
        self.assertFalse(ok)
        self.assertIn("http(s)", text)
        ok, text = self.call("watch_tool", action="remove", name="doku")
        self.assertTrue(ok)

    def test_cicd_and_ide_artifacts(self):
        ok, text = self.call("cicd_tool", action="template", target="github")
        self.assertTrue(ok, text)
        self.assertIn("pytest", (Path(self.temp.name) / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        ok, text = self.call("cicd_tool", action="inspect")
        self.assertTrue(ok)
        self.assertIn(".github/workflows", text)
        ok, text = self.call("ide_tool", action="shortcut_add", name="Tests",
                             command="run_tests", key="Ctrl+T")
        self.assertTrue(ok, text)
        ok, text = self.call("ide_tool", action="shortcuts")
        self.assertIn("Ctrl+T", text)
        ok, text = self.call("ide_tool", action="vscode", target="cursor")
        self.assertTrue(ok, text)
        self.assertIn("Infliction: Backend-Tests",
                      (Path(self.temp.name) / ".vscode" / "tasks.json").read_text(encoding="utf-8"))
        ok, text = self.call("ide_tool", action="deep_link", command="docs/a.md")
        self.assertTrue(ok)
        self.assertIn("vscode://file/", text)


if __name__ == "__main__":
    unittest.main()
