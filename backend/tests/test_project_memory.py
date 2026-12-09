"""Tests fuer projektbezogenes Auto-Memory."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from project_memory import (
    MEMORY_REL, append_memory, load_memory, memory_context,
    memory_prompt_context, append_run_note, replace_memory, search_memory,
    search_run_history, memory_consolidation_candidates, MemoryIndex,
    edit_memory_entry, delete_memory_entry,
    MAX_MEMORY_CHARS, HEADER,
)
from tools import Workspace, memory_tool, run_tool, take_ui_action


class MemoryTests(unittest.TestCase):
    def test_prompt_context_excludes_old_auto_tasks_but_keeps_user_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Projektregel: benutze unittest")
            append_memory(root, "Auftrag: Erstelle einen Discordbot\nErgebnis: bot.py erstellt")
            prompt_context = memory_prompt_context(root)
            self.assertIn("benutze unittest", prompt_context)
            self.assertNotIn("Discordbot", prompt_context)

    def test_run_notes_are_separate_from_user_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok, _ = append_run_note(root, "Auftrag: Analysiere Modul X\nErgebnis: Befund Y")
            self.assertTrue(ok)
            self.assertNotIn("Modul X", memory_prompt_context(root))
            self.assertIn("Modul X", (root / ".infliction" / "run-history.md").read_text())

    def test_run_history_search_returns_matching_unverified_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_run_note(root, "Auftrag: Analysiere Modul X\nErgebnis: Befund Y")
            append_run_note(root, "Auftrag: Erstelle Webseite\nErgebnis: app.js erstellt")

            rows = search_run_history(root, "modul x")

            self.assertEqual(len(rows), 1)
            self.assertIn("UNGEPRÜFTE LAUFNOTIZ", rows[0])
            self.assertIn("Befund Y", rows[0])
            self.assertEqual(search_run_history(root, "nicht vorhanden"), [])

    def test_empty_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load_memory(Path(tmp)), "")
            self.assertEqual(memory_context(Path(tmp)), "")

    def test_append_is_persistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok, _ = append_memory(root, "Nutze unittest statt pytest")
            self.assertTrue(ok)
            self.assertIn("Nutze unittest", load_memory(root))
            self.assertIn("Nutze unittest", memory_context(root))
            self.assertTrue((root / MEMORY_REL).is_file())

    def test_append_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Regel X")
            append_memory(root, "Regel X")
            self.assertEqual(load_memory(root).count("Regel X"), 1)

    def test_append_deduplicates_equivalent_whitespace_without_rewriting_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Use unittest\nfor the backend")

            ok, result = append_memory(root, "Use   unittest for the backend")

            self.assertTrue(ok, result)
            self.assertIn("existiert bereits", result)
            self.assertEqual(load_memory(root).count("Use unittest"), 1)

    def test_append_deduplication_uses_exact_entry_not_substring(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Regel X mit Details")

            ok, _ = append_memory(root, "Regel X")

            self.assertTrue(ok)
            self.assertEqual(load_memory(root).count("Regel X"), 2)

    def test_memory_entry_provenance_is_searchable_and_expired_facts_are_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            yesterday = (date.today() - timedelta(days=1)).isoformat()

            ok, message = append_memory(
                root,
                "SDK endpoint uses protocol v2",
                source="https://docs.example.test/sdk",
                version="2026-04",
                locator="Authentication / endpoint",
                valid_until=yesterday,
            )

            self.assertTrue(ok, message)
            self.assertIn("https://docs.example.test/sdk", load_memory(root))
            self.assertNotIn("SDK endpoint", memory_prompt_context(root))
            self.assertEqual(search_memory(root, "SDK endpoint"), [])
            expired = search_memory(root, "SDK endpoint", include_expired=True)
            self.assertEqual(len(expired), 1)
            self.assertIn("ABGELAUFEN", expired[0])
            self.assertIn("2026-04", expired[0])

    def test_memory_entry_freshness_metadata_is_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok, message = append_memory(
                Path(tmp), "fact", source="manual", valid_until="next week",
            )

            self.assertFalse(ok)
            self.assertIn("YYYY-MM-DD", message)
            self.assertEqual(load_memory(Path(tmp)), "")

    def test_memory_entry_edit_preserves_provenance_and_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            future = (date.today() + timedelta(days=10)).isoformat()
            append_memory(
                root, "Old SDK endpoint", source="manual", version="v3",
                locator="§ 4", valid_until=future,
            )

            ok, message = edit_memory_entry(
                root, "Old SDK endpoint", "Updated SDK endpoint",
            )

            self.assertTrue(ok, message)
            prompt = memory_prompt_context(root)
            self.assertIn("Updated SDK endpoint", prompt)
            self.assertIn("Quelle: manual", prompt)
            self.assertIn("Version: v3", prompt)
            self.assertIn("Fundstelle: § 4", prompt)

    def test_deleting_memory_entry_removes_its_provenance_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Fact to forget", source="source.md", version="v1")

            ok, message = delete_memory_entry(root, "Fact to forget")

            self.assertTrue(ok, message)
            self.assertNotIn("Fact to forget", load_memory(root))
            self.assertNotIn("infliction-memory-meta", load_memory(root))

    def test_memory_index_filters_expired_facts_before_prompt_budgeting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            yesterday = (date.today() - timedelta(days=1)).isoformat()
            expired = "EXPIRED_SOURCE_FACT " + ("obsolete details " * 500)
            (root / MEMORY_REL).parent.mkdir(parents=True, exist_ok=True)
            text = HEADER + "\n- 2026-01-01: ACTIVE_OLDER_FACT\n"
            for _ in range(4):
                text += (
                    f"\n- {yesterday}: {expired}"
                    f"\n<!-- infliction-memory-meta:{{\"valid_until\":\"{yesterday}\"}} -->\n"
                )
            (root / MEMORY_REL).write_text(text, encoding="utf-8")

            prompt = MemoryIndex().get_for_prompt(root)

            self.assertIn("ACTIVE_OLDER_FACT", prompt)
            self.assertNotIn("EXPIRED_SOURCE_FACT", prompt)

    def test_replace_and_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok, _ = replace_memory(root, "# Regeln\n- alpha gruen\n- beta rot")
            self.assertTrue(ok)
            self.assertEqual(search_memory(root, "beta"), ["- beta rot"])
            self.assertEqual(search_memory(root, "gamma"), [])

    def test_large_memory_keeps_latest_entries_within_prompt_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entries = [
                f"- 2026-11-{day:02d}: Eintrag {day} " + ("x" * 3500)
                for day in range(1, 5)
            ]
            entries[-1] += " LATEST_MEMORY_MARKER"
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(HEADER + "\n".join(entries), encoding="utf-8")

            loaded = load_memory(root)

            self.assertLessEqual(len(loaded), MAX_MEMORY_CHARS)
            self.assertIn("LATEST_MEMORY_MARKER", loaded)
            self.assertNotIn("Eintrag 1", loaded)

    def test_prompt_context_filters_old_task_notes_before_applying_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_tasks = [
                f"- 2026-11-{day:02d}: Auftrag: " + (f"Alter Task {day} " * 300)
                for day in range(1, 5)
            ]
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER + "\n".join(old_tasks)
                + "\n- 2026-11-27: Regel: LATEST_RULE_MARKER",
                encoding="utf-8",
            )

            context = memory_prompt_context(root)

            self.assertIn("LATEST_RULE_MARKER", context)
            self.assertNotIn("Alter Task", context)

    def test_memory_search_scans_entries_beyond_prompt_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entries = [
                f"- 2026-11-{day:02d}: Eintrag {day} " + ("x" * 3500)
                for day in range(1, 5)
            ]
            entries[-1] += " SEARCHABLE_LATEST_MARKER"
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(HEADER + "\n".join(entries), encoding="utf-8")

            results = search_memory(root, "SEARCHABLE_LATEST_MARKER")

            self.assertEqual(len(results), 1)
            self.assertIn("SEARCHABLE_LATEST_MARKER", results[0])

    def test_memory_search_returns_newest_matches_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entries = [f"- 2026-11-{day:02d}: shared marker {day}" for day in range(1, 26)]
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(HEADER + "\n".join(entries), encoding="utf-8")

            results = search_memory(root, "shared marker")

            self.assertEqual(len(results), 20)
            self.assertIn("shared marker 25", results[0])
            self.assertIn("shared marker 6", results[-1])

    def test_memory_search_ranks_all_query_terms_above_partial_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER
                + "- 2026-11-25: alpha beta matching entry\n"
                + "- 2026-11-26: alpha only newer entry\n"
                + "- 2026-11-27: beta only newest entry\n",
                encoding="utf-8",
            )

            results = search_memory(root, "alpha beta")

            self.assertEqual(len(results), 3)
            self.assertIn("alpha beta matching", results[0])
            self.assertIn("beta only", results[1])
            self.assertIn("alpha only", results[2])

    def test_memory_search_downweights_german_question_stopwords(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER
                + "- 2026-11-27: Was hatte ich gesagt, gesagt, gesagt und dabei gemacht?\n"
                + "- 2026-11-26: Ollama changed the model context limit.\n",
                encoding="utf-8",
            )

            results = search_memory(root, "Was hatte ich über Ollama gesagt")

            self.assertIn("Ollama changed", results[0])

    def test_memory_consolidation_preview_finds_overlap_without_mutating_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Projekt nutzt Python 3.13 und pytest für Backend-Tests")
            append_memory(root, "Backend-Tests laufen mit pytest und Python 3.13")
            before = load_memory(root)

            preview = memory_consolidation_candidates(root)

            self.assertEqual(len(preview["candidates"]), 1)
            self.assertGreaterEqual(preview["candidates"][0]["similarity"], 0.65)
            self.assertTrue(preview["scan_complete"])
            self.assertEqual(load_memory(root), before)

    def test_memory_consolidation_preview_flags_conflicting_numeric_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Der lokale Kontext ist auf 8192 Tokens eingestellt")
            append_memory(root, "Der lokale Kontext ist auf 16384 Tokens eingestellt")

            preview = memory_consolidation_candidates(root)

        self.assertEqual(len(preview["candidates"]), 1)
        self.assertTrue(preview["candidates"][0]["possible_conflict"])
        self.assertIn("unterschiedliche Zahlen", preview["candidates"][0]["conflicts"])

    def test_memory_consolidation_preview_flags_opposite_negation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            append_memory(root, "Admin darf Netzwerkzugriff aktivieren")
            append_memory(root, "Admin darf Netzwerkzugriff nicht aktivieren")

            preview = memory_consolidation_candidates(root)

        self.assertEqual(len(preview["candidates"]), 1)
        self.assertTrue(preview["candidates"][0]["possible_conflict"])
        self.assertIn(
            "unterschiedliche Verneinung", preview["candidates"][0]["conflicts"],
        )

    def test_memory_consolidation_preview_marks_old_entries_outside_scan_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            entries = [
                f"- 2026-11-28: fact record alpha{index} beta{index} gamma{index}"
                for index in range(251)
            ]
            path.write_text(HEADER + "\n".join(entries), encoding="utf-8")

            preview = memory_consolidation_candidates(root)

        self.assertEqual(preview["total_entries"], 251)
        self.assertEqual(preview["scanned_entries"], 250)
        self.assertFalse(preview["scan_complete"])

    def test_memory_search_returns_complete_multiline_dated_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER
                + "- 2026-11-27: Task: Cache recovery\n  Result: Retried with a new prefix.\n",
                encoding="utf-8",
            )

            results = search_memory(root, "prefix recovery")

            self.assertEqual(len(results), 1)
            self.assertIn("Task: Cache recovery", results[0])
            self.assertIn("Result: Retried with a new prefix", results[0])

    def test_memory_search_bounds_large_entries_and_keeps_the_matching_excerpt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER + "- 2026-11-27: " + ("irrelevant " * 700) + "NEEDLE_AT_TAIL\n",
                encoding="utf-8",
            )

            results = search_memory(root, "NEEDLE_AT_TAIL")

            self.assertEqual(len(results), 1)
            self.assertLessEqual(len(results[0]), 4000)
            self.assertIn("NEEDLE_AT_TAIL", results[0])

    def test_memory_search_caps_combined_result_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER + "\n".join(
                    f"- 2026-11-{day:02d}: match " + (f"entry{day} " * 500)
                    for day in range(1, 11)
                ),
                encoding="utf-8",
            )

            results = search_memory(root, "match")

            self.assertLessEqual(sum(map(len, results)), 12000)

    def test_memory_search_bounds_recent_entries_without_a_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(
                HEADER + "\n".join(
                    f"- 2026-11-{day:02d}: " + (f"entry{day} " * 500)
                    for day in range(1, 11)
                ),
                encoding="utf-8",
            )

            results = search_memory(root, "")

            self.assertLessEqual(sum(map(len, results)), 12000)
            self.assertIn("2026-11-10", results[0])

    def test_memory_index_invalidates_when_size_changes_at_same_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text("old", encoding="utf-8")
            stamp = path.stat().st_mtime_ns
            index = MemoryIndex()
            self.assertEqual(index.get(root), "old")

            path.write_text("new value", encoding="utf-8")
            path.touch()
            import os
            os.utime(path, ns=(stamp, stamp))

            self.assertEqual(index.get(root), "new value")

    def test_memory_index_prompt_refreshes_before_filtering_task_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(HEADER + "- 2026-11-26: Regel: OLD_RULE\n", encoding="utf-8")
            index = MemoryIndex()
            self.assertIn("OLD_RULE", index.get_for_prompt(root))

            append_memory(root, "Regel: NEW_RULE")

            self.assertIn("NEW_RULE", index.get_for_prompt(root))

    def test_memory_index_drops_cached_memory_after_file_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / MEMORY_REL
            path.parent.mkdir(parents=True)
            path.write_text(HEADER + "Regel: CACHE_MARKER", encoding="utf-8")
            index = MemoryIndex()
            self.assertIn("CACHE_MARKER", index.get_for_prompt(root))

            path.unlink()

            self.assertEqual(index.get_for_prompt(root), "")

    def test_empty_inputs_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(append_memory(root, "  ")[0])
            self.assertFalse(replace_memory(root, "")[0])

    def test_tool_emits_ui_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            ok, text = run_tool(ws, "memory_tool", {"action": "append", "entry": "Merke X"})
            self.assertTrue(ok)
            clean, action = take_ui_action(text)
            self.assertEqual(action["action"], "memory_updated")
            self.assertNotIn("__infliction_ui__", clean)

    def test_tool_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            append_memory(Path(tmp), "Merke Y")
            ok, text = memory_tool(ws, action="read")
            self.assertTrue(ok)
            self.assertIn("Merke Y", text)

    def test_memory_tool_appends_provenance_and_searches_expired_on_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            yesterday = (date.today() - timedelta(days=1)).isoformat()

            ok, message = run_tool(ws, "memory_tool", {
                "action": "append", "entry": "Old endpoint fact",
                "source": "docs/manual.md", "version": "v2",
                "locator": "section 8", "valid_until": yesterday,
            })
            self.assertTrue(ok, message)
            normal_ok, normal = run_tool(ws, "memory_tool", {
                "action": "search", "query": "Old endpoint fact",
            })
            expired_ok, expired = run_tool(ws, "memory_tool", {
                "action": "search", "query": "Old endpoint fact",
                "include_expired": True,
            })

            self.assertTrue(normal_ok)
            self.assertIn("Keine Treffer", normal)
            self.assertTrue(expired_ok)
            self.assertIn("ABGELAUFEN", expired)
            self.assertIn("docs/manual.md", expired)
            invalid_ok, invalid_message = run_tool(ws, "memory_tool", {
                "action": "search", "query": "Old endpoint fact",
                "include_expired": "false",
            })
            self.assertFalse(invalid_ok)
            self.assertIn("JSON-Boolean", invalid_message)

    def test_tool_consolidation_candidates_are_read_only_and_report_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            append_memory(root, "Der lokale Kontext ist auf 8192 Tokens eingestellt")
            append_memory(root, "Der lokale Kontext ist auf 16384 Tokens eingestellt")
            before = load_memory(root)

            ok, text = run_tool(
                ws, "memory_tool", {"action": "consolidation_candidates"},
            )

            self.assertTrue(ok, text)
            self.assertIn("MOEGLICHER KONFLIKT", text)
            self.assertIn("unterschiedliche Zahlen", text)
            self.assertIn("nicht geaendert", text)
            self.assertEqual(load_memory(root), before)
            ok_invalid_limit, invalid_limit_text = memory_tool(
                ws, action="consolidation_candidates", limit="ungueltig",
            )
            self.assertTrue(ok_invalid_limit, invalid_limit_text)
            self.assertIn("MOEGLICHER KONFLIKT", invalid_limit_text)

    def test_tool_read_pages_large_memory_and_keeps_page_in_model_and_ui_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            source = "MEMORY-ENTRY-" + ("abc123\n" * 2200)
            (root / MEMORY_REL).parent.mkdir(parents=True, exist_ok=True)
            (root / MEMORY_REL).write_text(source, encoding="utf-8")

            ok, result = memory_tool(ws, action="read", offset=7000, limit=3500)
            clean, action = take_ui_action(result)
            ok_final, final_result = memory_tool(
                ws, action="read", offset=10500, limit=3500,
            )
            final_clean, final_action = take_ui_action(final_result)
            ok_last, last_result = memory_tool(
                ws, action="read", offset=14000, limit=3500,
            )
            last_clean, last_action = take_ui_action(last_result)

        self.assertTrue(ok)
        self.assertEqual(action["action"], "show_memory")
        self.assertEqual(action["args"]["text"], source[7000:10500])
        self.assertIn(source[7000:10500], clean)
        self.assertEqual(action["args"]["offset"], 7000)
        self.assertEqual(action["args"]["next_offset"], 10500)
        self.assertTrue(action["args"]["more"])
        self.assertTrue(ok_final)
        self.assertEqual(final_action["args"]["text"], source[10500:14000])
        self.assertIn(source[10500:14000], final_clean)
        self.assertEqual(final_action["args"]["next_offset"], 14000)
        self.assertTrue(final_action["args"]["more"])
        self.assertTrue(ok_last)
        self.assertEqual(last_action["args"]["text"], source[14000:])
        self.assertIn(source[14000:], last_clean)
        self.assertIsNone(last_action["args"]["next_offset"])
        self.assertFalse(last_action["args"]["more"])

    def test_tool_can_edit_and_delete_one_exact_memory_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            (root / MEMORY_REL).parent.mkdir(parents=True, exist_ok=True)
            (root / MEMORY_REL).write_text(
                HEADER + "- 2026-11-27: Keep this rule\n- 2026-11-27: Remove this rule\n",
                encoding="utf-8",
            )

            edited, edit_result = memory_tool(
                ws, action="edit_entry", entry="Keep this rule", replace="Updated rule",
            )
            deleted, delete_result = memory_tool(
                ws, action="delete_entry", entry="Remove this rule",
            )
            text = load_memory(root)

        self.assertTrue(edited)
        self.assertIn("Updated rule", text)
        self.assertNotIn("Keep this rule", text)
        self.assertTrue(deleted)
        self.assertNotIn("Remove this rule", text)
        self.assertIn("- 2026-11-27: Updated rule", text)
        self.assertEqual(take_ui_action(edit_result)[1]["action"], "memory_updated")
        self.assertEqual(take_ui_action(delete_result)[1]["action"], "memory_updated")

    def test_tool_refuses_ambiguous_memory_entry_edit_without_changing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            (root / MEMORY_REL).parent.mkdir(parents=True, exist_ok=True)
            original = HEADER + "- 2026-11-26: Duplicate\n- 2026-11-27: Duplicate\n"
            (root / MEMORY_REL).write_text(original, encoding="utf-8")

            ok, message = memory_tool(
                ws, action="edit_entry", entry="Duplicate", replace="Changed",
            )

            self.assertFalse(ok)
            self.assertIn("mehrdeutig", message.casefold())
            self.assertEqual(load_memory(root), original)

    def test_tool_can_disambiguate_memory_entry_by_its_dated_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            (root / MEMORY_REL).parent.mkdir(parents=True, exist_ok=True)
            (root / MEMORY_REL).write_text(
                HEADER + "- 2026-11-26: Duplicate\n- 2026-11-27: Duplicate\n",
                encoding="utf-8",
            )

            ok, _ = memory_tool(
                ws, action="edit_entry", entry="- 2026-11-26: Duplicate",
                replace="Specific updated entry",
            )
            text = load_memory(root)

        self.assertTrue(ok)
        self.assertIn("- 2026-11-26: Specific updated entry", text)
        self.assertIn("- 2026-11-27: Duplicate", text)

    def test_tool_can_search_run_history_without_loading_it_as_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            append_run_note(root, "Auftrag: Analyse Alpha\nErgebnis: MarkerBeta")

            ok, text = memory_tool(ws, action="search_history", query="MarkerBeta")

            self.assertTrue(ok)
            self.assertIn("UNGEPRÜFTE LAUFNOTIZ", text)
            self.assertIn("MarkerBeta", text)
            self.assertNotIn("MarkerBeta", memory_context(root))


if __name__ == "__main__":
    unittest.main()
