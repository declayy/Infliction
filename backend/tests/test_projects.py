import json
import hashlib
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from projects import (
    KNOWLEDGE_EMBEDDING_MODEL, ProjectStore, _knowledge_chunks,
    _knowledge_freshness,
)


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


class ProjectStoreTests(unittest.TestCase):
    def test_chat_settings_are_saved_per_project_and_survive_reopen(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp) / "store"
            store = ProjectStore(MemoryVault(), root)
            first = store.create("First", temp)
            second = store.create("Second", temp)
            settings = {
                "model": "ollama::qwythos:latest",
                "think": True,
                "thinking_depth": "extended",
                "reflections": True,
                "review_with_second_model": False,
                "offline_inference": False,
                "temperature": 0.4,
                "top_p": 0.9,
                "top_k": 40,
                "seed": None,
                "num_ctx": 32768,
                "keep_alive": "10m",
                "run_timeout": None,
                "stall_timeout": 480.0,
            }

            self.assertTrue(store.save_chat_settings(first["id"], settings))

            reopened = ProjectStore(MemoryVault(), root)
            self.assertEqual(reopened.get(first["id"])["chat_settings"], settings)
            self.assertNotIn("chat_settings", reopened.get(second["id"]))

    def test_document_freshness_uses_http_age_and_requires_validation_without_policy(self):
        base = {
            "source": "web_fetch",
            "cache_control": "max-age=60",
            "fetched_at": 1000,
            "age": 10,
        }

        self.assertEqual(_knowledge_freshness(base, now=1049), "fresh")
        self.assertEqual(_knowledge_freshness(base, now=1051), "stale")
        self.assertEqual(_knowledge_freshness({
            "source": "web_fetch", "cache_control": "no-cache, max-age=3600",
            "fetched_at": 1000,
        }, now=1001), "revalidate")
        self.assertEqual(_knowledge_freshness({
            "source": "web_fetch", "fetched_at": 1000,
        }, now=1001), "revalidate")
        self.assertEqual(_knowledge_freshness({
            **base, "age": "malformed",
        }, now=1001), "revalidate")

    def test_fit_context_respects_budget_when_system_floor_exceeds_small_context(self):
        messages = [
            {"role": "system", "content": "S" * 4000},
            {"role": "user", "content": "U" * 4000},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=1024, reserve_tokens=768)

        budget = int((1024 - 768) * 3.2)
        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context), budget,
        )
        self.assertTrue(any(message["role"] == "user" for message in context))

    def test_read_only_store_never_writes_or_creates_directories(self):
        from crypto import VaultError

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "nicht-vorhanden"
            with patch("projects._migrate_legacy") as migrate:
                store = ProjectStore(MemoryVault(), root, read_only=True)
            self.assertFalse(root.exists())
            migrate.assert_not_called()
            self.assertEqual(store.list(), [])
            with self.assertRaises(VaultError):
                store._write(root / "test.enc", {"x": 1})
            self.assertFalse(root.exists())

    def test_read_only_store_does_not_truncate_a_corrupt_run_ledger_tail(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Ledger", temp)
            pid = project["id"]
            store.append_run_event(pid, {
                "event": "status", "text": "ok", "run_id": "r1",
            })
            path = store._runs_file(pid)
            with path.open("ab") as handle:
                handle.write(b"\x00\x00\x00")  # abgebrochene Laengenangabe
            before = path.read_bytes()

            readonly = ProjectStore(MemoryVault(), Path(temp), read_only=True)
            events = readonly.get_run_events(pid)

            self.assertEqual([e.get("text") for e in events], ["ok"])
            self.assertEqual(path.read_bytes(), before)

    def test_image_messages_survive_reload_only_inside_encrypted_project_record(self):
        import base64

        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Images", temp)
            image = base64.b64encode(b"private-image-payload").decode()
            store.save_messages(project["id"], [
                {"role": "user", "content": "Describe this", "images": [image]},
            ])
            encrypted = Path(temp, f"{project['id']}.enc").read_bytes()
            reloaded = ProjectStore(MemoryVault(), Path(temp))

            self.assertNotIn(image.encode(), encrypted)
            self.assertEqual(reloaded.get_messages(project["id"])[0]["images"], [image])

    def test_researched_knowledge_is_encrypted_and_searchable_across_projects(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root)
            source_project = store.create("Research source", temp)
            target_project = store.create("Later project", temp)
            store.add_knowledge(
                source_project["id"], title="Windows cache behavior",
                url="https://learn.microsoft.com/windows/cache", content="Cache Manager lazy writer", 
                source="web_fetch", query="Windows cache manager",
            )
            encrypted = (root / "knowledge.enc").read_bytes()
            reopened = ProjectStore(MemoryVault(), root)
            results = reopened.search_knowledge(target_project["id"], "Windows cache manager")

        self.assertNotIn(b"Cache Manager lazy writer", encrypted)
        self.assertTrue(any(result["url"] == "https://learn.microsoft.com/windows/cache" for result in results))

    def test_researched_document_cache_versions_content_and_tracks_http_freshness(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            url = "https://example.org/api"
            self.assertTrue(store.add_knowledge(
                project["id"], title="API docs", url=url,
                content="API version alpha", source="web_fetch", query="API version",
                etag='"v1"', last_modified="Mon, 01 Jan 2024 00:00:00 GMT",
                cache_control="max-age=3600", fetched_at=time.time(),
            ))
            first = store.search_knowledge(project["id"], "API version")[0]
            self.assertEqual(
                first["content_sha256"],
                hashlib.sha256(b"API version alpha").hexdigest(),
            )
            self.assertEqual(first["freshness"], "fresh")
            self.assertEqual(first["etag"], '"v1"')

            self.assertTrue(store.add_knowledge(
                project["id"], title="API docs", url=url,
                content="API version beta", source="web_fetch", query="API version",
                etag='"v2"', cache_control="max-age=3600", fetched_at=time.time(),
            ))
            updated = store.search_knowledge(project["id"], "API version")[0]

        self.assertEqual(updated["content"], "API version beta")
        self.assertEqual(updated["etag"], '"v2"')
        self.assertEqual(len(updated["versions"]), 1)
        self.assertEqual(updated["versions"][0]["content"], "API version alpha")

    def test_knowledge_search_finds_and_labels_matching_historical_content(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            url = "https://example.org/history"
            store.add_knowledge(
                project["id"], title="Release notes", url=url,
                content="Legacy retrieval marker was supported", source="web_fetch",
            )
            store.add_knowledge(
                project["id"], title="Release notes", url=url,
                content="Current release removes the old marker", source="web_fetch",
            )

            results = store.search_knowledge(project["id"], "legacy retrieval marker")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["content"], "Current release removes the old marker")
        self.assertEqual(len(results[0]["matched_versions"]), 1)
        history = results[0]["matched_versions"][0]
        self.assertTrue(history["historical"])
        self.assertEqual(history["content"], "Legacy retrieval marker was supported")

    def test_knowledge_search_excludes_tampered_historical_content(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            url = "https://example.org/history-integrity"
            store.add_knowledge(
                project["id"], title="Release notes", url=url,
                content="Tampered-only historical marker", source="web_fetch",
            )
            store.add_knowledge(
                project["id"], title="Release notes", url=url,
                content="Current release information", source="web_fetch",
            )
            damaged = store.get(project["id"])
            damaged["knowledge"][0]["versions"][0]["content"] = (
                "Tampered-only historical marker"
            )
            damaged["knowledge"][0]["versions"][0]["content_sha256"] = "0" * 64
            store._write(store._file(project["id"]), damaged)

            results = store.search_knowledge(project["id"], "tampered-only historical marker")

        self.assertEqual(results, [])

    def test_knowledge_list_hides_content_with_a_failed_hash_check(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            store.add_knowledge(
                project["id"], title="Integrity", url="https://example.org/integrity",
                content="Original verified text", source="web_fetch",
            )
            store.add_knowledge(
                project["id"], title="Integrity", url="https://example.org/integrity",
                content="Current verified text", source="web_fetch",
            )
            damaged = store.get(project["id"])
            damaged["knowledge"][0]["content"] = "Tampered body"
            damaged["knowledge"][0]["versions"][0]["content"] = "Tampered history"
            store._write(store._file(project["id"]), damaged)

            rows = store.list_knowledge(project["id"])

        self.assertEqual(rows[0]["content_hash_valid"], False)
        self.assertEqual(rows[0]["content"], "")
        self.assertEqual(rows[0]["versions"][0]["content_hash_valid"], False)
        self.assertEqual(rows[0]["versions"][0]["content"], "")

    def test_knowledge_list_marks_hash_verified_content_snippets_as_truncated(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            content = "verified " * 100
            url = "https://example.org/long"
            store.add_knowledge(
                project["id"], title="Long source", url=url,
                content=content, source="web_fetch",
            )
            store.add_knowledge(
                project["id"], title="Long source", url=url,
                content=content + " latest", source="web_fetch",
            )

            row = store.list_knowledge(project["id"])[0]

        self.assertTrue(row["content_hash_valid"])
        self.assertTrue(row["content_truncated"])
        self.assertTrue(row["versions"][0]["content_hash_valid"])
        self.assertTrue(row["versions"][0]["content_truncated"])

    def test_researched_document_without_freshness_headers_requires_revalidation(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            store.add_knowledge(
                project["id"], title="API docs", url="https://example.org/api",
                content="API version alpha", source="web_fetch", query="API version",
            )

            result = store.search_knowledge(project["id"], "API version")[0]

        self.assertEqual(result["freshness"], "revalidate")

    def test_knowledge_lookup_by_url_returns_exact_current_version(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            url = "https://example.org/api"
            store.add_knowledge(
                project["id"], title="API docs", url=url, content="Cached excerpt",
                source="web_fetch", query="API behavior", etag='"v2"',
                last_modified="Tue, 27 Nov 2026 12:00:00 GMT",
            )

            entry = store.get_knowledge_by_url(project["id"], url)
            missing = store.get_knowledge_by_url(project["id"], "https://example.org/other")

        self.assertEqual(entry["content"], "Cached excerpt")
        self.assertEqual(entry["query"], "API behavior")
        self.assertEqual(entry["etag"], '"v2"')
        self.assertIsNone(missing)

    def test_knowledge_query_retains_the_full_research_query_for_cache_matching(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)
            url = "https://example.org/long-query"
            query = "API " + "behavior " * 100
            store.add_knowledge(
                project["id"], title="API docs", url=url, content="Excerpt",
                source="web_fetch", query=query,
            )

            entry = store.get_knowledge_by_url(project["id"], url)

        self.assertEqual(entry["query"], query)

    def test_no_store_research_response_is_not_persisted(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Docs", temp)

            saved = store.add_knowledge(
                project["id"], title="Private response", url="https://example.org/private",
                content="private body", source="web_fetch",
                cache_control="private, no-store",
            )

            self.assertFalse(saved)
            self.assertEqual(store.list_knowledge(project["id"]), [])

    def test_manual_knowledge_can_stay_project_local(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root / "store")
            first = store.create("First", temp)
            second = store.create("Second", temp)
            store.add_knowledge(
                first["id"], title="Nur hier",
                url=f"notiz://{first['id']}/1",
                content="BLUE_HARBOR only in first project",
                source="manuell", global_copy=False,
            )
            self.assertEqual(len(store.list_knowledge(first["id"], 10)), 1)
            self.assertEqual(store.list_knowledge(second["id"], 10), [])
            self.assertEqual(store.search_knowledge(second["id"], "BLUE_HARBOR only"), [])

    def test_manual_note_is_not_overridden_by_newer_global_entry(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root / "store")
            other = store.create("Anderes Projekt", temp)
            project = store.create("Notes", temp)
            url = "https://example.com/shared-thread"
            store.add_knowledge(
                project["id"], title="Meine Notiz", url=url,
                content="MANUELL_LOKAL bleibt maßgeblich",
                source="manuell", global_copy=False,
            )
            # Global gecachter Webinhalt mit gleicher URL und neuerem Zeitstempel.
            store.add_knowledge(
                other["id"], title="Global gecacht", url=url,
                content="FREMDER_GLOBALER_INHALT", source="web_fetch",
            )
            results = store.search_knowledge(project["id"], "maßgeblich")
        self.assertTrue(results)
        winner = next(row for row in results if row.get("url") == url)
        self.assertIn("MANUELL_LOKAL", winner["content"])
        self.assertNotIn("FREMDER_GLOBALER_INHALT", winner["content"])

    def test_project_list_marks_missing_workspace(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            folder = Path(temp) / "vorhanden"
            folder.mkdir()
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Test", str(folder))
            self.assertTrue(next(
                row["workspace_exists"] for row in store.list()
                if row["id"] == project["id"]
            ))
            folder.rmdir()
            self.assertFalse(next(
                row["workspace_exists"] for row in store.list()
                if row["id"] == project["id"]
            ))

    def test_knowledge_chunks_keep_headings_with_their_paragraphs(self):
        content = (
            "Overview\nGeneral setup details.\n\n"
            "## Resolution\nSet the BLUE_HARBOR flag for worker startup.\n\n"
            "## Verification\nRestart the worker and inspect its status."
        )

        chunks = _knowledge_chunks(content, max_chars=72, overlap=12)

        self.assertTrue(any(
            "## Resolution" in chunk and "BLUE_HARBOR" in chunk
            for chunk in chunks
        ))
        self.assertTrue(any(
            "## Verification" in chunk and "inspect its status" in chunk
            for chunk in chunks
        ))

    def test_run_ledger_persists_ordered_events_without_touching_chat_history(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Agent", temp)
            store.append_run_event(project["id"], {
                "run_id": "run-1", "event": "run_started", "task": "Build the app.",
            })
            store.append_run_event(project["id"], {
                "run_id": "run-1", "event": "tool_started", "tool_call_id": "call-1",
                "tool_name": "write_file", "task_id": "T0007",
            })

            self.assertEqual(store.get_messages(project["id"]), [])
            self.assertEqual(
                [event["event"] for event in store.get_run_events(project["id"], "run-1")],
                ["run_started", "tool_started"],
            )
            self.assertEqual(store.get_run_events(project["id"], "run-1")[1]["task_id"], "T0007")
            ledger = Path(temp, f"{project['id']}.runs.enc")
            self.assertTrue(ledger.is_file())
            self.assertNotIn(b"Build the app.", ledger.read_bytes())
            reloaded = ProjectStore(MemoryVault(), Path(temp))
            self.assertEqual(
                reloaded.get_run_events(project["id"], "run-1"),
                store.get_run_events(project["id"], "run-1"),
            )

    def test_run_ledger_persists_detail_log_fields(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Debug", temp)
            store.append_run_event(project["id"], {
                "run_id": "run-detail", "event": "agent_thought",
                "category": "gedanke", "text": "Ich pruefe die Struktur " * 20,
                "phase": "planning", "seq": 7,
                "arguments": "path='F:\\FiveM External Base'",
                "context_snapshot_sha256": "a" * 64,
                "context_snapshot": '{"schema_version":1,"prompt_sha256":"b"}',
            })
            [event] = store.get_run_events(project["id"], "run-detail")
            self.assertEqual(event["category"], "gedanke")
            self.assertTrue(event["text"].startswith("Ich pruefe die Struktur"))
            self.assertEqual(event["phase"], "planning")
            self.assertEqual(event["seq"], 7)
            self.assertIn("F:\\FiveM External Base", event["arguments"])
            self.assertEqual(event["context_snapshot_sha256"], "a" * 64)
            self.assertIn('"prompt_sha256":"b"', event["context_snapshot"])

    def test_run_ledger_persists_structured_tool_error_fields(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Structured tool error", temp)
            store.append_run_event(project["id"], {
                "run_id": "run-error-contract", "event": "tool_finished",
                "tool_name": "mcp__rea__list_procedures", "status": "failed",
                "ok": False, "error_code": "TARGET_UNAVAILABLE",
                "error_cause": "No app is open", "error_retryable": False,
                "error_retryability": "not_retryable",
                "error_diagnostics": '{"operation":"list_procedures"}',
            })

            [event] = store.get_run_events(project["id"], "run-error-contract")

        self.assertEqual(event["error_code"], "TARGET_UNAVAILABLE")
        self.assertEqual(event["error_cause"], "No app is open")
        self.assertIs(event["error_retryable"], False)
        self.assertEqual(event["error_retryability"], "not_retryable")
        self.assertIn("list_procedures", event["error_diagnostics"])

    def test_run_ledger_classifies_failed_tool_and_captures_repro_environment(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Error history", temp)
            store.append_run_event(project["id"], {
                "run_id": "run-error", "task_id": "task-3", "step_id": "step-4",
                "event": "tool_finished", "tool_name": "reverse_toolkit",
                "status": "failed", "ok": False,
                "output_preview": "Tool call timeout after 30 seconds",
                "arguments": '{"action":"analyze","path":"sample.dll"}',
            })

            [event] = store.get_run_events(project["id"], "run-error")

        self.assertEqual(event["error_category"], "timeout")
        self.assertEqual(event["cause_status"], "unassessed")
        self.assertEqual(len(event["error_signature"]), 16)
        self.assertIn('"python"', event["environment"])
        self.assertIn('"step_id": "step-4"', event["reproduction_context"])

    def test_run_ledger_keeps_recent_events_with_a_fixed_storage_bound(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Agent", temp)
            total = store.RUN_LEDGER_MAX_EVENTS + 5
            for index in range(total):
                store.append_run_event(project["id"], {
                    "run_id": "run-1", "event": "step", "attempt": index,
                })

            events = store.get_run_events(project["id"])
            self.assertEqual(len(events), store.RUN_LEDGER_MAX_EVENTS)
            self.assertEqual(events[0]["attempt"], 5)
            self.assertEqual(events[-1]["attempt"], total - 1)

    def test_run_ledger_compacts_persisted_events_and_keeps_recent_order(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root)
            project = store.create("Ledger compaction", temp)
            store.RUN_LEDGER_MAX_EVENTS = 3
            store.RUN_LEDGER_COMPACT_THRESHOLD = 5

            for index in range(7):
                store.append_run_event(project["id"], {
                    "run_id": "run-compact", "event": "step", "attempt": index,
                })

            expected = [4, 5, 6]
            self.assertEqual(
                [event["attempt"] for event in store.get_run_events(project["id"])], expected,
            )
            reloaded = ProjectStore(MemoryVault(), root)
            self.assertEqual(
                [event["attempt"] for event in reloaded.get_run_events(project["id"])], expected,
            )

    def test_run_ledger_compacts_to_a_byte_budget_and_preserves_newest_events(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root)
            project = store.create("Ledger byte budget", temp)
            store.RUN_LEDGER_MAX_EVENTS = 100
            store.RUN_LEDGER_COMPACT_THRESHOLD = 100
            store.RUN_LEDGER_MAX_BYTES = 420

            for index in range(15):
                store.append_run_event(project["id"], {
                    "run_id": "run-size", "event": "step", "attempt": index,
                })

            ledger_path = store._runs_file(project["id"])
            events = store.get_run_events(project["id"])
            reloaded = ProjectStore(MemoryVault(), root)

            self.assertLessEqual(ledger_path.stat().st_size, store.RUN_LEDGER_MAX_BYTES)
            self.assertGreater(len(events), 0)
            self.assertLess(events[0]["attempt"], events[-1]["attempt"])
            self.assertEqual(events[-1]["attempt"], 14)
            self.assertEqual(
                [event["attempt"] for event in reloaded.get_run_events(project["id"])],
                [event["attempt"] for event in events],
            )

    def test_run_ledger_compaction_replace_failure_keeps_events_and_retries(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root)
            project = store.create("Ledger replace failure", temp)
            store.RUN_LEDGER_MAX_EVENTS = 2
            store.RUN_LEDGER_COMPACT_THRESHOLD = 2
            for index in range(2):
                store.append_run_event(project["id"], {
                    "run_id": "run-replace", "event": "step", "attempt": index,
                })
            ledger_path = store._runs_file(project["id"])

            with patch.object(Path, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaisesRegex(OSError, "simulated replace failure"):
                    store.append_run_event(project["id"], {
                        "run_id": "run-replace", "event": "step", "attempt": 2,
                    })

            self.assertEqual(
                [event["attempt"] for event in ProjectStore(MemoryVault(), root).get_run_events(project["id"])],
                [0, 1, 2],
            )
            self.assertFalse(list(root.glob(ledger_path.name + ".*.tmp")))

            store.append_run_event(project["id"], {
                "run_id": "run-replace", "event": "step", "attempt": 3,
            })
            self.assertEqual(
                [event["attempt"] for event in ProjectStore(MemoryVault(), root).get_run_events(project["id"])],
                [2, 3],
            )

    def test_run_ledger_compaction_cleans_only_stale_temporary_files(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = ProjectStore(MemoryVault(), root)
            project = store.create("Ledger temp recovery", temp)
            store.RUN_LEDGER_MAX_EVENTS = 2
            store.RUN_LEDGER_COMPACT_THRESHOLD = 2
            for index in range(2):
                store.append_run_event(project["id"], {
                    "run_id": "run-temp", "event": "step", "attempt": index,
                })
            ledger_path = store._runs_file(project["id"])
            stale_temp = ledger_path.with_name(ledger_path.name + ".crashed.tmp")
            active_temp = ledger_path.with_name(ledger_path.name + ".active.tmp")
            stale_temp.write_bytes(b"partial encrypted ledger")
            active_temp.write_bytes(b"in-progress ledger")
            old_time = time.time() - store.RUN_LEDGER_TEMP_MAX_AGE_SECONDS - 5
            import os
            os.utime(stale_temp, (old_time, old_time))

            store.append_run_event(project["id"], {
                "run_id": "run-temp", "event": "step", "attempt": 2,
            })

            self.assertFalse(stale_temp.exists())
            self.assertTrue(active_temp.exists())
            self.assertEqual(
                [event["attempt"] for event in ProjectStore(MemoryVault(), root).get_run_events(project["id"])],
                [1, 2],
            )

    def test_run_ledger_persists_finite_model_metrics_and_drops_invalid_numbers(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Metrics", temp)
            store.append_run_event(project["id"], {
                "run_id": "run-metrics", "event": "model_call_metrics",
                "model_name": "local-model", "outcome": "complete",
                "elapsed_ms": 1450, "first_content_ms": 250, "load_duration_ms": 300,
                "prompt_eval_count": 800, "prompt_cached_tokens": 600, "eval_count": 30,
                "prompt_cache_scope_sha256": "a" * 64,
                "tokens_per_second": 20.0, "prompt_tokens_per_second": 2285.71,
                "generation_tokens_per_second": 20.0, "prompt_eval_duration_ms": 350,
                "eval_duration_ms": 1000,
                "model_size_bytes": 10_000,
                "vram_size_bytes": 8_000, "context_length": 8192,
                "process_memory_bytes": 3_221_225_472,
                "process_vram_bytes": 4_294_967_296,
                "peak_process_memory_bytes": 4_026_531_840,
                "peak_process_vram_bytes": 5_368_709_120,
                "kv_cache_bytes": 67_108_864,
                "kv_cache_logical_bytes": 67_108_864,
                "peak_kv_cache_bytes": 134_217_728,
                "test_total": 5, "test_passed": 3, "test_failed": 0,
                "test_skipped": 2, "test_summary_format": "unittest",
                "nan": float("nan"),
                "negative": -1, "boolean": True,
            })

            [event] = store.get_run_events(project["id"], "run-metrics")

        self.assertEqual(event["model_name"], "local-model")
        self.assertEqual(event["elapsed_ms"], 1450)
        self.assertEqual(event["load_duration_ms"], 300)
        self.assertEqual(event["prompt_cached_tokens"], 600)
        self.assertEqual(event["prompt_cache_scope_sha256"], "a" * 64)
        self.assertEqual(event["tokens_per_second"], 20.0)
        self.assertEqual(event["prompt_tokens_per_second"], 2285.71)
        self.assertEqual(event["test_total"], 5)
        self.assertEqual(event["test_passed"], 3)
        self.assertEqual(event["test_failed"], 0)
        self.assertEqual(event["test_skipped"], 2)
        self.assertEqual(event["test_summary_format"], "unittest")
        self.assertEqual(event["generation_tokens_per_second"], 20.0)
        self.assertEqual(event["prompt_eval_duration_ms"], 350)
        self.assertEqual(event["eval_duration_ms"], 1000)
        self.assertEqual(event["model_size_bytes"], 10_000)
        self.assertEqual(event["vram_size_bytes"], 8_000)
        self.assertEqual(event["context_length"], 8192)
        self.assertEqual(event["process_memory_bytes"], 3_221_225_472)
        self.assertEqual(event["process_vram_bytes"], 4_294_967_296)
        self.assertEqual(event["peak_process_memory_bytes"], 4_026_531_840)
        self.assertEqual(event["peak_process_vram_bytes"], 5_368_709_120)
        self.assertEqual(event["kv_cache_bytes"], 67_108_864)
        self.assertEqual(event["kv_cache_logical_bytes"], 67_108_864)
        self.assertEqual(event["peak_kv_cache_bytes"], 134_217_728)
        self.assertNotIn("nan", event)
        self.assertNotIn("negative", event)
        self.assertNotIn("boolean", event)

    def test_run_ledger_rejects_corruption_instead_of_silently_dropping_state(self):
        from crypto import VaultError

        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Agent", temp)
            store._runs_file(project["id"]).write_bytes(store.vault.encrypt(b"not-json"))

            with self.assertRaises(VaultError):
                store.get_run_events(project["id"])

    def test_fit_context_keeps_latest_user_and_trims_oversized_tool_result(self):
        messages = [
            {"role": "system", "content": "s" * 2000},
            {"role": "user", "content": "old request"},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "old-search", "function": {"name": "web_search", "arguments": {"query": "old"}},
            }]},
            {"role": "tool", "tool_call_id": "old-search", "name": "web_search", "content": "old result"},
            {"role": "user", "content": "Give the current Git command for rebasing onto upstream."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "fetch", "function": {"name": "web_fetch", "arguments": {"url": "https://git-scm.com"}},
            }]},
            {"role": "tool", "tool_call_id": "fetch", "name": "web_fetch", "content": "SYNOPSIS\n" + "docs " * 12000},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        roles = [message["role"] for message in context]

        self.assertIn("Give the current Git command for rebasing onto upstream.",
                      [message.get("content") for message in context])
        self.assertEqual(roles[-3:], ["user", "assistant", "tool"])
        self.assertLessEqual(sum(len(str(message.get("content") or "")) for message in context), 2048 * 3.2)
        self.assertTrue(context[-1]["content"].startswith("SYNOPSIS"))

    def test_fit_context_keeps_earlier_user_and_tool_evidence_in_bounded_summary(self):
        messages = [
            {"role": "system", "content": "BASE SYSTEM INSTRUCTIONS"},
            {"role": "user", "content": (
                "ORIGINAL REQUIREMENT MARKER: keep the file reader streaming and "
                "preserve the existing public API. " + "old requirement " * 220
            )},
            {"role": "assistant", "content": "I inspected the reader and found its API."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "read-reader", "function": {
                    "name": "read_file", "arguments": {"path": "reader.py"},
                },
            }]},
            {"role": "tool", "tool_call_id": "read-reader", "name": "read_file",
             "content": "READ EVIDENCE MARKER\n" + "source line " * 1800},
            {"role": "user", "content": "CURRENT REQUEST MARKER: continue the same task."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        system = next(message["content"] for message in context if message["role"] == "system")
        current_user = next(message["content"] for message in reversed(context)
                            if message["role"] == "user")

        self.assertIn("ORIGINAL REQUIREMENT MARKER", system)
        self.assertIn("read_file", system)
        self.assertIn("reader.py", system)
        self.assertIn("READ EVIDENCE MARKER", system)
        self.assertIn("Beobachtungen", system)
        self.assertIn("Nutzeraufträge und Korrekturen bleiben verbindliche Anweisungen", system)
        self.assertIn("Assistenten- und Werkzeugaussagen sind ungeprüfte Beobachtungen", system)
        self.assertIn("CURRENT REQUEST MARKER", current_user)
        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context),
            2048 * 3.2,
        )

    def test_fit_context_does_not_add_history_summary_without_trimming(self):
        context = ProjectStore.fit_context([
            {"role": "system", "content": "SYSTEM"},
            {"role": "user", "content": "CURRENT"},
        ], num_ctx=8192)

        self.assertNotIn("VERLAUFSZUSAMMENFASSUNG", "\n".join(
            str(message.get("content") or "") for message in context
        ))

    def test_fit_context_summary_preserves_latest_prior_user_correction(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "INITIAL REQUIREMENT: build a parser."},
            {"role": "assistant", "content": "Acknowledged."},
            {"role": "user", "content": "LATEST CORRECTION: keep it read-only and preserve line numbers."},
        ]
        for index in range(3):
            call_id = f"call-{index}"
            messages.extend([
                {"role": "assistant", "content": f"Inspecting result {index}.", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Evidence {index}: " + "x" * (5000 if index == 2 else 20)},
            ])
        messages.append({"role": "user", "content": "Now report what remains."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn("INITIAL REQUIREMENT", summary)
        self.assertIn("LATEST CORRECTION", summary)

    def test_fit_context_summary_keeps_explicit_older_correction_after_later_chatter(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Build a parser and inspect its tests."},
            {"role": "user", "content": "Korrektur: Bewahre die bestehende öffentliche API."},
            {"role": "user", "content": "Okay, mach weiter."},
        ]
        for index in range(5):
            call_id = f"later-{index}"
            messages.extend([
                {"role": "assistant", "content": f"Checking result {index}.", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Evidence {index}: " + "x" * 3000},
            ])
        messages.append({"role": "user", "content": "Weiter."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn("Korrektur: Bewahre die bestehende öffentliche API", summary)

    def test_fit_context_summary_keeps_older_reminders_as_binding_constraints(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analysiere die JSON-Datei vollständig."},
            {"role": "user", "content": "Denk dran: Alle Funktionsnamen exakt übernehmen."},
            {"role": "user", "content": "Achte darauf: JSON-Seiten mit demselben Snapshot lesen."},
            {"role": "user", "content": "Ergänzung: Vollständige Abdeckung erst bei more=false melden."},
        ]
        for index in range(6):
            call_id = f"reminder-{index}"
            messages.extend([
                {"role": "assistant", "content": f"Prüfe Befund {index}.", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Befund {index}: " + "x" * 3000},
            ])
        messages.append({"role": "user", "content": "Weiter."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn("Verbindliche Korrektur: Denk dran:", summary)
        self.assertIn("Verbindliche Korrektur: Achte darauf:", summary)

    def test_fit_context_summary_keeps_older_corrections_after_more_than_three(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Build a parser and inspect its tests."},
            {"role": "user", "content": "Korrektur: Erhalte alle Funktionsnamen exakt."},
            {"role": "user", "content": "Korrektur: Aendere keine Testprojekte."},
            {"role": "user", "content": "Korrektur: Lies JSON-Dateien paginiert."},
            {"role": "user", "content": "Korrektur: Liste jede Funktion mit Befund."},
        ]
        for index in range(8):
            call_id = f"later-correction-{index}"
            messages.extend([
                {"role": "assistant", "content": f"Checking result {index}.", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Evidence {index}: " + "x" * 3000},
            ])
        messages.append({"role": "user", "content": "Weiter mit der Auswertung."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn("Korrektur: Erhalte alle Funktionsnamen exakt", summary)

    def test_fit_context_summary_bounds_many_corrections_and_marks_omissions(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analysiere alle Funktionen vollständig."},
        ]
        for index in range(10):
            messages.append({
                "role": "user",
                "content": f"Korrektur: Constraint {index} " + "x" * 130,
            })
        for index in range(6):
            call_id = f"bounded-correction-{index}"
            messages.extend([
                {"role": "assistant", "content": f"Prüfe Seite {index}.", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Seite {index}: " + "x" * 3000},
            ])
        messages.append({"role": "user", "content": "Weiter."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn("Korrektur: Constraint 0", summary)
        self.assertIn("Korrektur: Constraint 9", summary)
        self.assertIn("Verbindliche Korrekturen ausgelassen:", summary)

    def test_fit_context_summary_retains_latest_prior_agent_claim_as_unverified(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Inspect config.toml and explain the setting."},
            {"role": "assistant", "content": "I read config.toml; the timeout is 30 seconds."},
        ]
        for index in range(4):
            call_id = f"summary-{index}"
            messages.extend([
                {"role": "assistant", "content": f"Inspecting result {index}.", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Evidence {index}: " + "x" * 3000},
            ])
        messages.append({"role": "user", "content": "Continue the same task."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn("Ungeprüfte Agentenaussage", summary)
        self.assertIn("Inspecting result 3.", summary)

    def test_fit_context_summary_preserves_file_references_from_older_turns(self):
        target = r"E:\Research\Builds\custom-analysis\sample.dll"
        tool_target = r"C:\Users\Gstv\Documents\Default Project\source files\module.json"
        user_path = r"C:\Users\Gstv\Documents\Default Project\notes\task state.md"
        relative_target = r"analysis\decompile.json"
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze this file and retain its exact location: "
             + "context " * 80 + target + " and check " + user_path
             + "; continue with " + "details " * 50 + relative_target},
            {"role": "assistant", "content": "I will inspect it."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "read-target", "function": {
                    "name": "read_file", "arguments": {
                        "paths": [tool_target, user_path],
                    },
                },
            }]},
            {"role": "tool", "tool_call_id": "read-target", "name": "read_file",
             "content": "Read complete."},
        ]
        for index in range(4):
            call_id = f"call-{index}"
            messages.extend([
                {"role": "assistant", "content": "", "tool_calls": [{
                    "id": call_id, "function": {
                        "name": "inspect", "arguments": {"offset": index},
                    },
                }]},
                {"role": "tool", "tool_call_id": call_id, "name": "inspect",
                 "content": f"Evidence {index}: " + "x" * 5000},
            ])
        messages.append({"role": "user", "content": "Continue the same analysis."})

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(message["content"] for message in context
                       if message.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in message.get("content", ""))

        self.assertIn(target, summary)
        self.assertIn(tool_target, summary)
        self.assertIn(user_path, summary)
        self.assertIn(relative_target, summary)
        self.assertEqual(summary.count(user_path), 1)

    def test_fit_context_path_anchors_prefer_recent_targets(self):
        messages = [{"role": "system", "content": "S" * 2000}]
        for index in range(9):
            messages.extend([
                {"role": "user", "content": f"Inspect C:\\work\\file{index}.py " + "detail " * 100},
                {"role": "assistant", "content": "evidence " * 300},
            ])
        messages.append({"role": "user", "content": "Continue."})
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(m["content"] for m in context if m.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in m.get("content", ""))
        anchors = summary.split("Datei-/Pfadanker:", 1)[1]
        self.assertIn(r"C:\work\file8.py", anchors)
        self.assertNotIn(r"C:\work\file0.py", anchors)

    def test_fit_context_keeps_relative_filename_with_spaces_as_full_anchor(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Inspect src/Alpha File.py " + "detail " * 100},
            {"role": "assistant", "content": "evidence " * 1000},
            {"role": "user", "content": "Continue."},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(m["content"] for m in context if m.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in m.get("content", ""))
        anchors = summary.split("Datei-/Pfadanker:", 1)[1]

        self.assertIn("src/Alpha File.py", anchors)
        self.assertNotIn("File.py", anchors.replace("src/Alpha File.py", ""))

    def test_fit_context_keeps_quoted_relative_filename_with_spaces_as_full_anchor(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": 'Inspect "src/Alpha File.py" ' + "detail " * 100},
            {"role": "assistant", "content": "evidence " * 1000},
            {"role": "user", "content": "Continue."},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(m["content"] for m in context if m.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in m.get("content", ""))
        anchors = summary.split("Datei-/Pfadanker:", 1)[1]

        self.assertIn("src/Alpha File.py", anchors)
        self.assertNotIn("File.py", anchors.replace("src/Alpha File.py", ""))

    def test_fit_context_rementioned_path_stays_in_recent_anchors(self):
        paths = [r"C:\work\first.py", *[fr"C:\work\file{i}.py" for i in range(5)],
                 r"C:\work\first.py", r"C:\work\last.py"]
        messages = [{"role": "system", "content": "S" * 2000}]
        for path in paths:
            messages.extend([
                {"role": "user", "content": "Inspect " + path + " " + "detail " * 100},
                {"role": "assistant", "content": "evidence " * 300},
            ])
        messages.append({"role": "user", "content": "Continue."})
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(m["content"] for m in context if m.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in m.get("content", ""))
        anchors = summary.split("Datei-/Pfadanker:", 1)[1]
        self.assertIn(paths[0], anchors)
        self.assertIn(paths[-1], anchors)
        self.assertEqual(anchors.count(paths[0]), 1)

    def test_fit_context_deduplicates_windows_path_separator_variants(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": r"Inspect C:\work\target.py"},
            {"role": "assistant", "content": "evidence " * 1000},
            {"role": "user", "content": "Inspect C:/work/target.py " + "detail " * 200},
            {"role": "assistant", "content": "evidence " * 1000},
            {"role": "user", "content": "Continue."},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(m["content"] for m in context if m.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in m.get("content", ""))
        anchors = summary.split("Datei-/Pfadanker:", 1)[1]
        self.assertEqual(anchors.count("target.py"), 1)

    def test_fit_context_deduplicates_mixed_separator_parent_paths(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Inspect C:/work/dir " + "detail " * 200},
            {"role": "assistant", "content": "evidence " * 1000},
            {"role": "user", "content": r"Inspect C:\work\dir\target.py" + " detail " * 200},
            {"role": "assistant", "content": "evidence " * 1000},
            {"role": "user", "content": "Continue."},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        summary = next(m["content"] for m in context if m.get("role") == "system"
                       and "VERLAUFSZUSAMMENFASSUNG" in m.get("content", ""))
        anchors = summary.split("Datei-/Pfadanker:", 1)[1]
        self.assertIn(r"C:\work\dir\target.py", anchors)
        self.assertNotIn("C:/work/dir |", anchors)

    def test_fit_context_compresses_repeated_tool_log_lines(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "startup\n" + "retry same request\n" * 1000 + "ERROR: connection failed\n"},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertIn("999 Mal wiederholt", output)
        self.assertIn("ERROR: connection failed", output)

    def test_fit_context_groups_last_repeated_log_line_without_newline(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "retry\n" * 999 + "retry"},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertIn("999 Mal wiederholt", output)

    def test_fit_context_keeps_pair_of_repeated_lines_without_extra_newline(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "repeat\n" * 1000 + "last\nlast"},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertTrue(output.endswith("last\nlast"))

    def test_fit_context_compresses_consecutive_log_messages_with_changing_timestamps(self):
        log = "\n".join(
            f"2026-11-30T12:00:{index // 100:02d}.{index % 100:03d}Z INFO worker heartbeat"
            for index in range(1000)
        )
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Summarize this worker log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log", "content": log},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")

        self.assertIn("999 Mal wiederholt", output)
        self.assertIn("12:00:00.000", output)
        self.assertIn("12:00:09.099", output)

    def test_fit_context_compresses_common_non_iso_log_timestamps(self):
        formats = {
            "slash_date": lambda index: (
                f"2026/12/04 12:{index // 60:02d}:{index % 60:02d}"
            ),
            "us_datetime": lambda index: (
                f"12/04/2026, 12:{index // 60:02d}:{index % 60:02d} PM"
            ),
            "syslog": lambda index: (
                f"Dec  4 12:{index // 60:02d}:{index % 60:02d}"
            ),
        }

        for label, format_timestamp in formats.items():
            with self.subTest(format=label):
                log = "\n".join(
                    f"{format_timestamp(index)} INFO worker heartbeat"
                    for index in range(1000)
                )
                messages = [
                    {"role": "system", "content": "S" * 2000},
                    {"role": "user", "content": "Summarize this worker log."},
                    {"role": "assistant", "content": "", "tool_calls": [{
                        "id": "log", "function": {"name": "read_file", "arguments": "{}"},
                    }]},
                    {"role": "tool", "name": "read_file", "tool_call_id": "log", "content": log},
                ]

                context = ProjectStore.fit_context(messages, num_ctx=2048)
                output = next(m["content"] for m in context if m.get("role") == "tool")

                self.assertIn("999 Mal wiederholt", output)
                self.assertIn(format_timestamp(0), output)
                self.assertIn(format_timestamp(999), output)

    def test_fit_context_retains_middle_error_from_long_tool_log(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "".join(f"line {i}\n" for i in range(1000))
             + "nearby context\nERROR: connection failed\nretry pending\n"
             + "".join(f"later {i}\n" for i in range(1000))},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertIn("ERROR: connection failed", output)
        self.assertIn("nearby context", output)
        self.assertIn("retry pending", output)

    def test_fit_context_error_excerpt_ignores_success_counters(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "".join(f"line {i}\n" for i in range(1000))
             + "ERROR: first failure\n" + "0 errors\n" * 4
             + "".join(f"later {i}\n" for i in range(1000))},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertIn("ERROR: first failure", output)

    def test_fit_context_preserves_error_amid_long_neighbour_lines(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "start\n" + "a" * 5000 + "\nERROR: missing dependency\n"
             + "b" * 5000 + "\nend\n"},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertIn("ERROR: missing dependency", output)

    def test_fit_context_retains_python_exception_in_middle(self):
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze the log."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "log", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "log",
             "content": "".join(f"line {i}\n" for i in range(1000))
             + "ValueError: invalid setting\n"
             + "".join(f"later {i}\n" for i in range(1000))},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048)
        output = next(m["content"] for m in context if m.get("role") == "tool")
        self.assertIn("ValueError: invalid setting", output)

    def test_fit_context_preserves_saved_active_task_state_during_compaction(self):
        messages = [
            {"role": "system", "content": "BASE INSTRUCTIONS " * 900},
            {"role": "system", "content": (
                "GESPEICHERTER ARBEITSSTAND\n"
                "Current goal: build the parser.\n"
                "OPEN STEP MARKER: implement streaming decoder next.\n"
                "Completed: input contract verified."
            )},
            {"role": "system", "content": "LATE RESEARCH CONTEXT " * 1400},
            {"role": "user", "content": "Original request: preserve streaming behavior."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "read", "function": {
                    "name": "read_file", "arguments": {"path": "reader.py"},
                },
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "read",
             "content": "Read evidence: existing parser API."},
            {"role": "user", "content": "Continue the same goal."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=1024)
        system = "\n".join(
            str(message.get("content") or "")
            for message in context if message.get("role") == "system"
        )

        self.assertIn("OPEN STEP MARKER", system)

    def test_fit_context_uses_active_task_sections_to_keep_open_plan_items(self):
        saved_state = (
            "GESPEICHERTER ARBEITSSTAND\n"
            "## Abnahmekriterien\n- Contract marker: complete\n"
            "## Offener Plan\n- [x] Completed step\n"
            "- [ ] OPEN PLAN ITEM MARKER: implement streaming decoder\n"
            + "- [x] old completed detail\n" * 80
            + "## Naechster offener Schritt\nOPEN NEXT STEP MARKER: add chunked read\n"
            + "## Laufprotokoll\n" + "old tool evidence " * 400
        )
        messages = [
            {"role": "system", "content": "BASE INSTRUCTIONS " * 900},
            {"role": "system", "content": saved_state},
            {"role": "system", "content": "LATE RESEARCH CONTEXT " * 1400},
            {"role": "user", "content": "Original request: preserve streaming behavior."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "read", "function": {
                    "name": "read_file", "arguments": {"path": "reader.py"},
                },
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "read",
             "content": "Read evidence: existing parser API."},
            {"role": "user", "content": "Continue the same goal."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=1024)
        system = "\n".join(
            str(message.get("content") or "")
            for message in context if message.get("role") == "system"
        )

        self.assertIn("OPEN PLAN ITEM MARKER", system)
        self.assertIn("OPEN NEXT STEP MARKER", system)

    def test_fit_context_reserves_requested_generation_budget(self):
        messages = [
            {"role": "system", "content": "s" * 4000},
            {"role": "user", "content": "u" * 22000},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=8192, reserve_tokens=3072)

        self.assertIn("user", [message["role"] for message in context])
        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context),
            (8192 - 3072) * 3.2,
        )
        self.assertTrue(context[-1]["content"].endswith("u"))

    def test_fit_context_reserves_tool_schema_characters(self):
        messages = [
            {"role": "system", "content": "s" * 1000},
            {"role": "user", "content": "old request " + "x" * 7000},
            {"role": "user", "content": "latest request"},
        ]

        context = ProjectStore.fit_context(
            messages, num_ctx=2048, reserve_tokens=512, extra_context_chars=1800,
        )

        self.assertEqual(context[-1]["content"], "latest request")
        from projects import tool_schema_context_reserve
        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context)
            + tool_schema_context_reserve(1800),
            (2048 - 512) * 2.0,
        )

    def test_fit_context_budgets_image_by_visual_tokens_not_base64_bytes(self):
        prior_request = "PRIOR_CONTEXT_MARKER " + "prior " * 400
        messages = [
            {"role": "system", "content": "System instructions"},
            {"role": "user", "content": prior_request},
            {"role": "user", "content": "What is in this picture?", "images": ["A" * 600_000]},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=8192)

        self.assertIn(prior_request, [message.get("content") for message in context])
        self.assertEqual(context[-1]["images"], ["A" * 600_000])

    def test_fit_context_reports_when_image_estimate_exceeds_small_context(self):
        context = ProjectStore.fit_context([
            {"role": "system", "content": "System"},
            {"role": "user", "content": "Describe this image.", "images": ["A" * 600_000]},
        ], num_ctx=1024, reserve_tokens=512)

        self.assertNotIn("images", context[-1])
        self.assertIn("Bild ausgelassen", context[-1]["content"])

    def test_fit_context_can_preserve_latest_image_for_exact_runtime_budgeting(self):
        context = ProjectStore.fit_context([
            {"role": "system", "content": "S" * 3000},
            {"role": "user", "content": "Describe this", "images": ["iVBORw0KGgo="]},
        ], num_ctx=1024, reserve_tokens=768, preserve_latest_image=True)

        user = next(message for message in context if message["role"] == "user")
        self.assertEqual(user["images"], ["iVBORw0KGgo="])
        self.assertNotIn("Bild ausgelassen", user["content"])

    def test_fit_context_handles_fractional_image_estimate_during_text_trimming(self):
        context = ProjectStore.fit_context([
            {"role": "user", "content": "Describe image " + "x" * 10_000,
             "images": ["A" * 600_000]},
        ], num_ctx=4096)

        self.assertEqual(context[-1]["role"], "user")
        self.assertLessEqual(
            sum(len(str(message.get("content") or ""))
                + len(message.get("images") or []) * 2048 * 3.2
                for message in context),
            4096 * 3.2,
        )

    def test_fit_context_uses_conservative_budget_for_tool_calls(self):
        messages = [
            {"role": "system", "content": "system instructions " * 70},
            {"role": "user", "content": "repair context " * 1000},
        ]

        context = ProjectStore.fit_context(
            messages, num_ctx=8192, reserve_tokens=4352, extra_context_chars=1800,
        )

        context_chars = sum(len(str(message.get("content") or "")) for message in context)
        from projects import tool_schema_context_reserve
        self.assertLessEqual(
            context_chars + tool_schema_context_reserve(1800),
            (8192 - 4352) * 2.0,
        )
        self.assertIn("system instructions " * 70,
                      [message.get("content") for message in context])
        current_user = next(message["content"] for message in reversed(context)
                            if message.get("role") == "user")
        self.assertIn("repair context", current_user)

    def test_fit_context_uses_model_calibrated_character_budget(self):
        messages = [
            {"role": "system", "content": "system instructions " * 70},
            {"role": "user", "content": "source_code_123 " * 1000},
        ]
        baseline = ProjectStore.fit_context(messages, num_ctx=8192, reserve_tokens=4352)
        calibrated = ProjectStore.fit_context(
            messages, num_ctx=8192, reserve_tokens=4352,
            char_budget_factor=1.6,
        )
        baseline_chars = sum(len(str(item.get("content") or "")) for item in baseline)
        calibrated_chars = sum(len(str(item.get("content") or "")) for item in calibrated)
        self.assertLess(calibrated_chars, baseline_chars)
        self.assertIn("source_code_123", calibrated[-1]["content"])

    def test_fit_context_merges_system_blocks_before_conversation(self):
        messages = [
            {"role": "system", "content": "base instructions " * 300},
            {"role": "user", "content": "Create the requested file."},
            {"role": "system", "content": "Preserve the project note."},
        ]

        context = ProjectStore.fit_context(
            messages, num_ctx=4096, reserve_tokens=2048, extra_context_chars=400,
        )

        self.assertEqual(context[0]["role"], "system")
        self.assertEqual(sum(message["role"] == "system" for message in context), 1)
        self.assertIn("Preserve the project note.", context[0]["content"])
        self.assertEqual(context[1]["role"], "user")

    def test_fit_context_normalizes_system_blocks_even_when_no_trimming_is_needed(self):
        messages = [
            {"role": "system", "content": "base"},
            {"role": "user", "content": "request"},
            {"role": "system", "content": "suffix"},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=8192)

        self.assertEqual([message["role"] for message in context], ["system", "user"])
        self.assertEqual(context[0]["content"], "base\n\nsuffix")

    def test_fit_context_accounts_for_separator_when_merging_system_blocks(self):
        messages = [
            {"role": "system", "content": "A" * 1600},
            {"role": "system", "content": "B" * 1676},
            {"role": "user", "content": "request"},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=1024)

        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context),
            int(1024 * 3.2),
        )

    def test_fit_context_drops_system_prompt_below_floor_to_respect_budget(self):
        from projects import tool_schema_context_reserve
        context = ProjectStore.fit_context([
            {"role": "system", "content": "S" * 700},
            {"role": "user", "content": "task"},
        ], num_ctx=512, reserve_tokens=300, extra_context_chars=300)

        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context),
            int(max(256, 512 - 300) * 2.0) - tool_schema_context_reserve(300) - 8,
        )
        self.assertIn("task", [message.get("content") for message in context])

    def test_fit_context_trims_current_user_below_soft_floor_when_required(self):
        from projects import tool_schema_context_reserve
        context = ProjectStore.fit_context([
            {"role": "system", "content": "S" * 700},
            {"role": "user", "content": "KEEP START " + "x" * 600 + " KEEP END"},
        ], num_ctx=768, reserve_tokens=518, extra_context_chars=300)

        current_user = next(message["content"] for message in reversed(context)
                            if message.get("role") == "user")
        budget = (int(max(256, 768 - 518) * 2.0)
                  - tool_schema_context_reserve(300) - 8)
        self.assertLessEqual(
            sum(len(str(message.get("content") or "")) for message in context), budget,
        )
        self.assertIn("KEEP START", current_user)
        self.assertIn("KEEP END", current_user)

    def test_fit_context_trims_oversized_system_and_keeps_current_task(self):
        messages = [
            {"role": "system", "content": "CORE " + "x" * 6000 + " CURRENT TASK: create the tests"},
            {"role": "user", "content": "continue now"},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=512)
        system_text = next(message["content"] for message in context if message["role"] == "system")

        self.assertIn("CORE", system_text)
        self.assertIn("CURRENT TASK: create the tests", system_text)
        self.assertIn("continue now", [message.get("content") for message in context])
        self.assertLessEqual(sum(len(str(message.get("content") or "")) for message in context),
                             (2048 - 512) * 3.2)

    def test_fit_context_preserves_last_tool_result_for_internal_recovery(self):
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "Create tests from game_logic.py " + "x" * 8000},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "read-1", "function": {
                    "name": "read_file", "arguments": {"path": "game_logic.py"},
                },
            }]},
            {"role": "tool", "tool_call_id": "read-1", "name": "read_file",
             "content": "class TicTacToe: make_move(index) -> tuple[bool, str]"},
            {"role": "assistant", "content": "Ich erstelle die Testdatei."},
            {"role": "user", "content": "INTERNAL TIMEOUT RECOVERY: Schreibe jetzt die Tests."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=512)

        self.assertIn(
            "class TicTacToe: make_move(index) -> tuple[bool, str]",
            [message.get("content") for message in context],
        )
        self.assertTrue(any(message.get("tool_calls") for message in context))
        self.assertTrue(context[-1]["content"].startswith("INTERNAL TIMEOUT RECOVERY:"))

    def test_fit_context_keeps_partial_answer_alongside_tool_evidence(self):
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "Baue die Datei " + "x" * 8000},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "read-1", "function": {
                    "name": "read_file", "arguments": {"path": "app.py"},
                },
            }]},
            {"role": "tool", "tool_call_id": "read-1", "name": "read_file",
             "content": "TOOL EVIDENCE MARKER"},
            {"role": "assistant", "content": "TEILANTWORT MARKER"},
            {"role": "user", "content": "INTERNAL CONTINUATION: setze fort."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=512)
        texts = [str(message.get("content") or "") for message in context]

        self.assertIn("TOOL EVIDENCE MARKER", texts)
        self.assertIn("TEILANTWORT MARKER", texts)
        self.assertTrue(any(message.get("tool_calls") for message in context))
        self.assertTrue(context[-1]["content"].startswith("INTERNAL CONTINUATION:"))

    def test_fit_context_keeps_reflection_task_and_latest_evidence_when_trimmed(self):
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": (
                "REFLECTION REVIEW\nOriginal task marker\n" + "context " * 600
                + "\nLatest failure marker"
            )},
        ]
        context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=512)
        text = context[-1]["content"]
        self.assertIn("Original task marker", text)
        self.assertIn("Latest failure marker", text)

    def test_fit_context_preserves_read_result_for_required_action_and_duplicate_recovery(self):
        for marker in ("INTERNAL REQUIRED ACTION:", "INTERNAL DUPLICATE CALL:"):
            with self.subTest(marker=marker):
                messages = [
                    {"role": "system", "content": "system"},
                    {"role": "user", "content": "old context " + "x" * 8000},
                    {"role": "assistant", "content": "", "tool_calls": [{
                        "id": "read-1", "function": {
                            "name": "read_file", "arguments": {"path": "game_logic.py"},
                        },
                    }]},
                    {"role": "tool", "tool_call_id": "read-1", "name": "read_file",
                     "content": "class TicTacToe: make_move(index) -> tuple[bool, str]"},
                    {"role": "assistant", "content": "Ich schreibe jetzt die Tests."},
                    {"role": "user", "content": marker + " setze die Arbeit fort."},
                ]

                context = ProjectStore.fit_context(messages, num_ctx=2048, reserve_tokens=512)

                self.assertTrue(any(
                    message.get("content", "").startswith("class TicTacToe:")
                    for message in context
                ))
                self.assertTrue(any(message.get("tool_calls") for message in context))
                self.assertTrue(context[-1]["content"].startswith(marker))

    def test_researched_knowledge_persists_with_source_and_is_searchable(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="Python asyncio task groups",
                url="https://docs.python.org/3/library/asyncio-task.html",
                content="Task groups provide structured concurrency for asyncio applications.",
                source="web_fetch", query="Python async task groups",
            )
            store.add_knowledge(
                project["id"], title="Python asyncio task groups",
                url="https://docs.python.org/3/library/asyncio-task.html",
                content="Task groups provide structured concurrency and cancel related tasks.",
                source="web_fetch", query="Python async task groups",
                embedding=[0.25, 0.75],
            )
            reopened = ProjectStore(MemoryVault(), Path(temp) / "store")
            results = reopened.search_knowledge(project["id"], "asyncio structured concurrency")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], "https://docs.python.org/3/library/asyncio-task.html")
        self.assertIn("cancel related tasks", results[0]["content"])
        self.assertEqual(results[0]["embedding"], [0.25, 0.75])
        self.assertEqual(results[0]["embedding_model"], KNOWLEDGE_EMBEDDING_MODEL)

    def test_researched_knowledge_matches_paraphrased_cross_language_query(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="Python asyncio task groups",
                url="https://docs.python.org/3/library/asyncio-task.html",
                content="Task groups provide structured concurrency for asyncio applications.",
                source="web_fetch", query="Python async task groups",
            )
            results = store.search_knowledge(
                project["id"], "Welche Python-Funktion hilft parallele asynchrone Aufgaben gemeinsam zu verwalten?",
            )

        self.assertEqual(len(results), 1)
        self.assertIn("asyncio-task.html", results[0]["url"])

    def test_retrieval_returns_relevant_chunks_from_long_source(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="Long forum thread", url="https://forum.example/thread",
                content=("General discussion about setup.\n\n" + "Unrelated filler. " * 150
                         + "\n\nThe exact fix is to set the BLUE_HARBOR flag to true."),
                source="web_crawl", query="BLUE_HARBOR fix",
            )

            reopened = ProjectStore(MemoryVault(), Path(temp) / "store")
            results = reopened.search_knowledge(project["id"], "BLUE_HARBOR flag", limit=2)

        self.assertEqual(len(results), 1)
        self.assertIn("BLUE_HARBOR", results[0]["content"])
        self.assertTrue(results[0]["matched_chunks"])
        self.assertIn("BLUE_HARBOR", results[0]["matched_chunks"][0]["text"])

    def test_common_words_do_not_retrieve_unrelated_project_knowledge(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="Discord bot", url="https://example.org/discord",
                content="Create a bot using Discord API with Python.", source="web_fetch",
            )

            results = store.search_knowledge(project["id"], "Help me with my PC")

        self.assertEqual(results, [])

    def test_concurrent_research_saves_do_not_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            write = store._write

            def delayed_write(path, payload):
                time.sleep(0.01)
                write(path, payload)

            with patch.object(store, "_write", side_effect=delayed_write):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    futures = [pool.submit(
                        store.add_knowledge, project["id"],
                        title=f"Research {index}", url=f"https://example.org/{index}",
                        content=f"Distinct source content {index}", source="web_fetch",
                    ) for index in range(8)]
                    self.assertTrue(all(future.result() for future in futures))

            results = store.get(project["id"])["knowledge"]

        self.assertEqual({item["url"] for item in results}, {
            f"https://example.org/{index}" for index in range(8)
        })

    def test_concurrent_chat_and_research_saves_preserve_both(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            write = store._write

            def delayed_write(path, payload):
                time.sleep(0.02)
                write(path, payload)

            with patch.object(store, "_write", side_effect=delayed_write):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    save_chat = pool.submit(
                        store.save_messages, project["id"],
                        [{"role": "user", "content": "Current request"}],
                    )
                    save_research = pool.submit(
                        store.add_knowledge, project["id"], title="Research source",
                        url="https://example.org/source", content="Saved research",
                        source="web_fetch",
                    )
                    self.assertTrue(save_chat.result())
                    self.assertTrue(save_research.result())

            saved = store.get(project["id"])

        self.assertEqual(saved["messages"][0]["content"], "Current request")
        self.assertEqual(saved["knowledge"][0]["url"], "https://example.org/source")

    def test_semantic_search_finds_paraphrase_without_shared_keywords(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="Git rebase", url="https://git-scm.com/docs/git-rebase",
                content="Rebase reapplies commits on a new base to make history linear.",
                source="web_fetch", query="Git rebase linear history", embedding=[1.0, 0.0],
            )
            store.add_knowledge(
                project["id"], title="SQL indexes", url="https://example.test/indexes",
                content="Indexes speed up lookups on database columns.",
                source="web_fetch", query="database indexes", embedding=[0.0, 1.0],
            )

            results = store.search_knowledge(
                project["id"], "How do I flatten my branch after integrating upstream?",
                query_embedding=[0.98, 0.02],
            )

        self.assertEqual([item["url"] for item in results], ["https://git-scm.com/docs/git-rebase"])
        self.assertTrue(results[0]["semantic_match"])
        self.assertGreaterEqual(results[0]["semantic_similarity"], 0.35)

    def test_semantic_search_does_not_return_distant_vectors(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="SQL indexes", url="https://example.test/indexes",
                content="Indexes speed up lookups on database columns.",
                source="web_fetch", query="database indexes", embedding=[1.0, 0.0],
            )

            results = store.search_knowledge(
                project["id"], "How do plants produce oxygen from sunlight?",
                query_embedding=[0.0, 1.0],
            )

        self.assertEqual(results, [])

    def test_search_excludes_content_when_persisted_hash_no_longer_matches(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="API docs", url="https://example.test/api",
                content="The API uses a bearer token.", source="web_fetch",
                query="API authentication", embedding=[1.0, 0.0],
            )
            saved = store.get(project["id"])
            saved["knowledge"][0]["content"] = "CORRUPTED_SECRET_CONTENT"
            store._write(store._file(project["id"]), saved)

            results = store.search_knowledge(
                project["id"], "CORRUPTED_SECRET_CONTENT",
                query_embedding=[1.0, 0.0],
            )

        self.assertEqual(results, [])

    def test_search_metadata_hit_reports_hash_mismatch_without_content(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            store.add_knowledge(
                project["id"], title="API docs", url="https://example.test/api",
                content="The API uses a bearer token.", source="web_fetch",
                query="API authentication",
            )
            saved = store.get(project["id"])
            saved["knowledge"][0]["content"] = "CORRUPTED_SECRET_CONTENT"
            store._write(store._file(project["id"]), saved)

            results = store.search_knowledge(project["id"], "API authentication")

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["content_hash_valid"])
        self.assertEqual(results[0]["content"], "")
        self.assertEqual(results[0]["matched_chunks"], [])

    def test_search_marks_legacy_content_without_stored_hash_as_unverified(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Research", "C:/project")
            saved = store.get(project["id"])
            saved["knowledge"] = [{
                "title": "API docs", "url": "https://example.test/api",
                "content": "The API uses a bearer token.", "source": "web_fetch",
                "query": "API authentication", "updated": time.time(),
            }]
            store._write(store._file(project["id"]), saved)

            results = store.search_knowledge(project["id"], "API authentication")

        self.assertEqual(len(results), 1)
        self.assertIsNone(results[0]["content_hash_valid"])
        self.assertEqual(results[0]["content"], "The API uses a bearer token.")

    def test_workspace_update_persists_in_project_and_index(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch("projects._migrate_legacy"):
                store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Test", "C:/before")

            self.assertTrue(store.update_workspace(project["id"], "E:/after"))

            self.assertEqual(store.get(project["id"])["workspace"], "E:/after")
            self.assertEqual(store.list()[0]["workspace"], "E:/after")
            self.assertFalse(store.update_workspace("missing", "E:/after"))

    def test_fit_context_keeps_earlier_turns_with_large_tool_schemas(self):
        import math
        import json
        from tools import TOOL_SCHEMAS
        from projects import tool_schema_context_reserve

        schema_chars = len(json.dumps(TOOL_SCHEMAS, ensure_ascii=False))
        self.assertGreater(schema_chars, 10000)
        reserve_tokens = 4352
        chat_budget_chars = 2048
        num_ctx = reserve_tokens + math.ceil(
            (tool_schema_context_reserve(schema_chars) + chat_budget_chars) / 2.0
        )
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "Erster Auftrag: " + "a" * 2000},
            {"role": "assistant", "content": "Zwischenstand: " + "b" * 2000},
            {"role": "tool", "content": "Beleg: " + "c" * 2000},
            {"role": "user", "content": "Berichtigung: mach stattdessen X"},
        ]

        context = ProjectStore.fit_context(
            messages, num_ctx=num_ctx, reserve_tokens=reserve_tokens,
            extra_context_chars=schema_chars,
        )
        contents = "\n".join(str(m.get("content") or "") for m in context)

        self.assertIn("Erster Auftrag", contents)
        self.assertIn("Berichtigung", contents)
        self.assertGreater(len(context), 2)
        self.assertTrue(any(
            message.get("role") == "assistant"
            and "Zwischenstand" in str(message.get("content") or "")
            for message in context
        ))

    def test_fit_context_deduplicates_exact_system_messages_without_mutating_history(self):
        messages = [
            {"role": "system", "content": "Project rules: use unittest."},
            {"role": "system", "content": "Project rules: use unittest."},
            {"role": "user", "content": "Fix the parser."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=8192)

        self.assertEqual(context[0]["content"].count("Project rules: use unittest."), 1)
        self.assertEqual(len(messages), 3)

    def test_fit_context_keeps_large_json_tool_output_valid_and_marks_omissions(self):
        original_tool_output = json.dumps({
            "success": True,
            "total_count": 2,
            "offset": 0,
            "next_offset": 1,
            "more": True,
            "items": [
                {"name": "FUN_A", "pseudocode": "a" * 6000},
                {"name": "FUN_B", "pseudocode": "b" * 6000},
            ],
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "Analyze all functions."},
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "call-1", "function": {
                    "name": "reverse_toolkit", "arguments": "{}",
                },
            }]},
            {"role": "tool", "name": "reverse_toolkit", "tool_call_id": "call-1",
             "content": original_tool_output},
            {"role": "user", "content": "Internal continue: continue from the returned cursor."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        tool_message = next(message for message in context if message.get("role") == "tool")
        compacted = json.loads(tool_message["content"])
        self.assertTrue(compacted["_context_truncated"])
        self.assertEqual(compacted["next_offset"], 1)
        self.assertTrue(compacted["more"])
        self.assertIn("_context_omitted", compacted)
        self.assertEqual(messages[3]["content"], original_tool_output)

    def test_fit_context_preserves_character_pagination_for_large_file_reads(self):
        original_tool_output = json.dumps({
            "success": True,
            "path": "large.json",
            "char_offset": 12000,
            "char_limit": 6000,
            "next_char_offset": 18000,
            "total_chars": 42000,
            "more": True,
            "content": "x" * 18000,
            **{f"unrelated_field_{index}": index for index in range(1000)},
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "read_file", "arguments": "{}"},
            }]},
            {"role": "tool", "name": "read_file", "tool_call_id": "call-1",
             "content": original_tool_output},
            {"role": "user", "content": "Internal continue: read_file from next_char_offset."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(message for message in context if message.get("role") == "tool")["content"])
        self.assertTrue(compacted["_context_truncated"])
        self.assertEqual(compacted["char_offset"], 12000)
        self.assertEqual(compacted["char_limit"], 6000)
        self.assertEqual(compacted["next_char_offset"], 18000)
        self.assertEqual(compacted["total_chars"], 42000)
        self.assertTrue(compacted["more"])

    def test_fit_context_preserves_opaque_cursor_exactly_when_compacting_tool_output(self):
        cursor = "opaque-cursor-" + "x" * 1300
        tool_output = json.dumps({
            "success": True,
            "cursor": cursor,
            "more": True,
            "items": [{"body": "y" * 9000}],
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "mcp_list", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: use the cursor."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertTrue(compacted["_context_truncated"])
        self.assertEqual(compacted["cursor"], cursor)
        self.assertTrue(compacted["more"])

    def test_fit_context_omits_oversized_cursor_instead_of_corrupting_it(self):
        cursor = "opaque-cursor-" + "x" * 3000
        tool_output = json.dumps({"cursor": cursor, "more": True, "items": ["y" * 9000]})
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "mcp_list", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: use the cursor."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertTrue(compacted["_context_truncated"])
        self.assertNotIn("cursor", compacted)
        self.assertIn("cursor exceeds context limit", " ".join(compacted["_context_omitted"]))
        self.assertTrue(compacted["more"])

    def test_fit_context_prioritizes_next_cursor_within_shared_cursor_budget(self):
        current_cursor = "current-" + "c" * 1300
        next_cursor = "next-" + "n" * 1300
        tool_output = json.dumps({
            "cursor": current_cursor,
            "next_cursor": next_cursor,
            "more": True,
            "items": ["y" * 9000],
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "mcp_list", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: use the next cursor."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertEqual(compacted["next_cursor"], next_cursor)
        self.assertNotIn("cursor", compacted)
        self.assertIn("cursor exceeds context limit", " ".join(compacted["_context_omitted"]))

    def test_fit_context_keeps_cursor_omission_visible_after_prior_omissions(self):
        cursor = "opaque-cursor-" + "x" * 3000
        tool_output = json.dumps({
            "cursor": cursor,
            "more": True,
            "items": ["y" * 9000],
            "_context_truncated": True,
            "_original_chars": 20000,
            "_context_omitted": [f"old-field-{index}" for index in range(8)],
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "mcp_list", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: use the cursor."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertNotIn("cursor", compacted)
        self.assertTrue(any(
            "cursor exceeds context limit" in omission
            for omission in compacted["_context_omitted"]
        ))

    def test_fit_context_recovers_from_malformed_existing_json_compaction_metadata(self):
        tool_output = json.dumps({
            "success": True,
            "_context_truncated": True,
            "_original_chars": "not-an-integer",
            "_context_omitted": [{"unhashable": "object"}, ["nested", "list"]],
            "payload": "z" * 9000,
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "tool", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: use the result."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertTrue(compacted["_context_truncated"])
        self.assertEqual(compacted["_original_chars"], len(tool_output))
        self.assertTrue(all(isinstance(item, str) for item in compacted["_context_omitted"]))

    def test_fit_context_preserves_existing_json_omission_markers(self):
        tool_output = json.dumps({
            "success": True,
            "next_offset": 7,
            "more": True,
            "_context_truncated": True,
            "_original_chars": 9000,
            "_context_omitted": ["items[3].code"],
            "result": "x" * 7000,
        })
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "tool", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: use next_offset."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertEqual(compacted["_original_chars"], 9000)
        self.assertIn("items[3].code", compacted["_context_omitted"])
        self.assertEqual(compacted["next_offset"], 7)
        self.assertTrue(compacted["more"])

    def test_fit_context_keeps_root_array_tool_json_valid(self):
        tool_output = json.dumps([{"entry": "z" * 5000}, {"entry": "y" * 5000}])
        messages = [
            {"role": "system", "content": "S" * 2000},
            {"role": "assistant", "tool_calls": [{
                "id": "call-1", "function": {"name": "tool", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": tool_output},
            {"role": "user", "content": "Internal continue: inspect remaining entries."},
        ]

        context = ProjectStore.fit_context(messages, num_ctx=4096, reserve_tokens=2048)

        compacted = json.loads(next(m for m in context if m.get("role") == "tool")["content"])
        self.assertTrue(compacted["_context_truncated"])
        self.assertEqual(len(compacted["data"]), 2)
        self.assertIn("_context_omitted", compacted)


if __name__ == "__main__":
    unittest.main()
