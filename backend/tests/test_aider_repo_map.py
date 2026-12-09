import sys
import tempfile
import unittest
import os
import json
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aider_repo_map import _repo_file_inventory, _repo_files, build_repo_map
from active_task import ActiveTaskJournal
from agent import Agent, _is_conversational_message, _requires_repository_map
from tools import Workspace


class AiderRepoMapTests(unittest.TestCase):
    def test_repository_map_is_requested_for_project_analysis_not_general_chat(self):
        self.assertTrue(_requires_repository_map("Analyze the project."))
        self.assertFalse(_is_conversational_message("Analyze the project."))
        self.assertFalse(_requires_repository_map("What does the word project mean?"))

    def test_repo_file_inventory_is_deterministic(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for filename in ("zeta.py", "alpha.py"):
                (root / filename).write_text("def run(): pass\n", encoding="utf-8")

            with patch("aider_repo_map.os.walk", return_value=iter([
                (str(root), [], ["zeta.py", "alpha.py"]),
            ])):
                files = _repo_files(Workspace(temp))

        self.assertEqual([Path(path).name for path in files], ["alpha.py", "zeta.py"])

    def test_irrelevant_files_do_not_consume_repo_source_file_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "z.py").write_text("def run(): pass\n", encoding="utf-8")
            (root / "aaa.txt").write_text("notes\n", encoding="utf-8")

            with (
                patch("aider_repo_map.os.walk", return_value=iter([
                    (str(root), [], ["aaa.txt", "z.py"]),
                ])),
                patch("aider_repo_map._MAX_REPO_FILES", 1),
            ):
                files, incomplete = _repo_file_inventory(Workspace(temp))

        self.assertEqual([Path(path).name for path in files], ["z.py"])
        self.assertEqual(incomplete, [])

    def test_repo_map_marks_a_truncated_file_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("def first(): pass\n", encoding="utf-8")
            (root / "b.py").write_text("def second(): pass\n", encoding="utf-8")
            with patch("aider_repo_map._MAX_REPO_FILES", 1):
                result = build_repo_map(Workspace(temp), "Analyze the project.")

        self.assertIn("REPO MAP COVERAGE INCOMPLETE", result)
        self.assertIn("file_limit", result)

    def test_repo_map_marks_oversized_source_files_as_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "large.py").write_text("def build(): pass\n", encoding="utf-8")
            with patch("aider_repo_map._MAX_REPO_FILE_BYTES", 1):
                result = build_repo_map(Workspace(temp), "Analyze build.")

        self.assertIn("REPO MAP COVERAGE INCOMPLETE", result)
        self.assertIn("large_source_file", result)

    def test_repo_map_byte_budget_prioritizes_explicit_files_and_reports_gaps(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("a" * 7, encoding="utf-8")
            (root / "z.py").write_text("z" * 7, encoding="utf-8")
            from aider.repomap import RepoMap
            with (
                patch("aider_repo_map._MAX_REPO_CONTENT_BYTES", 8, create=True),
                patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
            ):
                result = build_repo_map(Workspace(temp), "Inspect z.py.")

        indexed_files = get_repo_map.call_args.kwargs["other_files"]
        self.assertEqual([Path(path).name for path in indexed_files], ["z.py"])
        self.assertIn("REPO MAP COVERAGE INCOMPLETE", result)
        self.assertIn("source_byte_budget", result)

    def test_explicit_file_survives_inventory_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "z.py").write_text("def requested(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with (
                patch("aider_repo_map._MAX_REPO_FILES", 1),
                patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
            ):
                result = build_repo_map(Workspace(temp), "Inspect z.py.")

        indexed_files = get_repo_map.call_args.kwargs["other_files"]
        self.assertEqual([Path(path).relative_to(root).as_posix() for path in indexed_files], ["src/z.py"])
        self.assertIn("REPO MAP COVERAGE INCOMPLETE", result)
        self.assertIn("file_limit", result)

    def test_open_and_additional_files_survive_inventory_cap(self):
        for priority in (
            {"additional_mentioned_paths": ["z.py"]},
            {"chat_file_paths": ["z.py"]},
        ):
            with self.subTest(priority=priority), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
                (root / "z.py").write_text("def requested(): pass\n", encoding="utf-8")
                from aider.repomap import RepoMap
                with (
                    patch("aider_repo_map._MAX_REPO_FILES", 1),
                    patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                    patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
                ):
                    build_repo_map(Workspace(temp), "Analyze the project.", **priority)

                indexed_files = get_repo_map.call_args.kwargs["other_files"]
                self.assertEqual([Path(path).name for path in indexed_files], ["z.py"])

    def test_quoted_path_with_spaces_survives_inventory_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "Alpha File.py").write_text(
                "def requested(): pass\n", encoding="utf-8",
            )
            from aider.repomap import RepoMap
            with (
                patch("aider_repo_map._MAX_REPO_FILES", 1),
                patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
            ):
                build_repo_map(Workspace(temp), 'Inspect "src/Alpha File.py".')

        indexed_files = get_repo_map.call_args.kwargs["other_files"]
        self.assertEqual(
            [Path(path).relative_to(root).as_posix() for path in indexed_files],
            ["src/Alpha File.py"],
        )

    def test_quoted_bare_filename_with_spaces_survives_inventory_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
            (root / "Alpha File.py").write_text(
                "def requested(): pass\n", encoding="utf-8",
            )
            from aider.repomap import RepoMap
            with (
                patch("aider_repo_map._MAX_REPO_FILES", 1),
                patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
            ):
                build_repo_map(Workspace(temp), 'Inspect "Alpha File.py".')

        indexed_files = get_repo_map.call_args.kwargs["other_files"]
        self.assertEqual([Path(path).relative_to(root).as_posix() for path in indexed_files], ["Alpha File.py"])

    def test_unquoted_relative_path_with_spaces_survives_inventory_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "Alpha File.py").write_text(
                "def requested(): pass\n", encoding="utf-8",
            )
            from aider.repomap import RepoMap
            with (
                patch("aider_repo_map._MAX_REPO_FILES", 1),
                patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
            ):
                build_repo_map(Workspace(temp), "Inspect src/Alpha File.py.")

        indexed_files = get_repo_map.call_args.kwargs["other_files"]
        self.assertEqual(
            [Path(path).relative_to(root).as_posix() for path in indexed_files],
            ["src/Alpha File.py"],
        )

    def test_unquoted_relative_path_with_spaces_accepts_closing_punctuation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "Alpha File.py").write_text(
                "def requested(): pass\n", encoding="utf-8",
            )
            from aider.repomap import RepoMap
            for ending in (":", "]", "}", ">"):
                with (
                    self.subTest(ending=ending),
                    patch("aider_repo_map._MAX_REPO_FILES", 1),
                    patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map,
                    patch("aider_repo_map._unique_symbol_dependency_text", return_value=""),
                ):
                    build_repo_map(Workspace(temp), f"Inspect src/Alpha File.py{ending}")
                    indexed_files = get_repo_map.call_args.kwargs["other_files"]
                    self.assertEqual(
                        [Path(path).relative_to(root).as_posix() for path in indexed_files],
                        ["src/Alpha File.py"],
                    )

    def test_drive_root_skips_unbounded_recursive_repo_index(self):
        root = Path(Path.cwd().anchor)
        with patch("aider_repo_map.os.walk", side_effect=AssertionError("recursive scan")):
            result = build_repo_map(Workspace(root), "Analyze the project and fix a file.")
        self.assertEqual(result, "")

    def test_upstream_repo_map_exposes_related_python_definitions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "bot.py").write_text(
                "from discord_logic import ping_response\n"
                "class DiscordBot:\n    def ping(self): return ping_response()\n",
                encoding="utf-8",
            )
            (root / "discord_logic.py").write_text(
                "def ping_response(): return 'Pong!'\n", encoding="utf-8",
            )

            result = build_repo_map(Workspace(temp), "Update the DiscordBot ping command.")

        self.assertIn("bot.py", result)
        self.assertIn("DiscordBot", result)
        self.assertIn("discord_logic.py", result)
        self.assertIn("ping_response", result)

    def test_repo_map_exposes_unique_cross_file_symbol_dependency_with_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "bot.py").write_text(
                "from discord_logic import ping_response\n"
                "class DiscordBot:\n    def ping(self): return ping_response()\n",
                encoding="utf-8",
            )
            (root / "discord_logic.py").write_text(
                "def ping_response(): return 'Pong!'\n", encoding="utf-8",
            )

            result = build_repo_map(Workspace(temp), "Trace the ping command.")

        self.assertIn("REPO DEPENDENCIES", result)
        self.assertIn("bot.py -> discord_logic.py", result)
        self.assertIn("ping_response", result)
        self.assertIn("line 3", result)

    def test_repo_map_omits_ambiguous_cross_file_symbol_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "caller.py").write_text("from x import shared\nshared()\n", encoding="utf-8")
            (root / "first.py").write_text("def shared(): return 1\n", encoding="utf-8")
            (root / "second.py").write_text("def shared(): return 2\n", encoding="utf-8")

            result = build_repo_map(Workspace(temp), "Analyze the callers.")

        self.assertNotIn("caller.py -> first.py", result)
        self.assertNotIn("caller.py -> second.py", result)

    def test_repo_map_dependency_notes_fit_inside_token_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text("def main(): pass\n", encoding="utf-8")
            dependency_header = (
                "REPO DEPENDENCIES (heuristic partial symbol matches, not a complete import/type graph):"
            )
            dependency_text = dependency_header + "\n" + "\n".join(
                f"- source_{index:02} -> target_{index:02} via `symbol_{index:02}`; line 10"
                for index in range(20)
            )
            from aider.repomap import RepoMap
            with (
                patch.object(RepoMap, "get_repo_map", return_value="M" * 256),
                patch(
                    "aider_repo_map._unique_symbol_dependency_text",
                    return_value=dependency_text,
                ),
            ):
                result = build_repo_map(Workspace(temp), "Analyze main.", map_tokens=128)

        self.assertLessEqual(len(result), 128 * 4)
        self.assertIn("REPO DEPENDENCIES", result)
        self.assertIn("source_00", result)
        self.assertIn("dependency lines omitted", result)

    def test_repo_map_matches_explicit_file_paths_with_spaces(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "src" / "My Module.py"
            source.parent.mkdir()
            source.write_text("def run_task(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(Workspace(temp), f"Analyze `{source.resolve()}`.")

        mentioned_files = get_repo_map.call_args.kwargs["mentioned_fnames"]
        self.assertIn("src/My Module.py", mentioned_files)

    def test_repo_map_matches_case_insensitive_file_stems_like_aider(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "src" / "MyModule.py"
            source.parent.mkdir()
            source.write_text("def run_task(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(Workspace(temp), "Inspect mymodule behavior.")

        mentioned_files = get_repo_map.call_args.kwargs["mentioned_fnames"]
        self.assertIn("src/MyModule.py", mentioned_files)

    def test_repo_map_matches_unique_explicit_basenames(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "src" / "mymodule.py"
            source.parent.mkdir()
            source.write_text("def run_task(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(Workspace(temp), "Inspect `mymodule.py`.")

        mentioned_files = get_repo_map.call_args.kwargs["mentioned_fnames"]
        self.assertIn("src/mymodule.py", mentioned_files)

    def test_repo_map_accepts_only_indexed_search_hit_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "src" / "target.py"
            target.parent.mkdir()
            target.write_text("def selected_entry(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(
                    Workspace(temp), "Analyze the project.",
                    additional_mentioned_paths=("src/target.py", "../outside.py"),
                )

        mentioned_files = get_repo_map.call_args.kwargs["mentioned_fnames"]
        self.assertIn("src/target.py", mentioned_files)
        self.assertNotIn("../outside.py", mentioned_files)

    def test_repo_map_prioritizes_only_indexed_chat_file_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "src" / "target.py"
            target.parent.mkdir()
            target.write_text("def selected_entry(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(
                    Workspace(temp), "Analyze the project.",
                    chat_file_paths=("src/target.py", "../outside.py"),
                )

        chat_files = get_repo_map.call_args.kwargs["chat_files"]
        self.assertEqual(len(chat_files), 1)
        self.assertEqual(Path(chat_files[0]).resolve(), target.resolve())

    def test_repo_map_weights_explicitly_observed_symbols(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "module.py").write_text(
                "def resolve_target(): return 42\n", encoding="utf-8",
            )
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(
                    Workspace(temp), "Inspect the project.",
                    additional_mentioned_idents=("resolve_target",),
                )

        self.assertIn(
            "resolve_target", get_repo_map.call_args.kwargs["mentioned_idents"],
        )

    def test_repo_map_does_not_match_same_path_suffix_outside_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "src" / "My Module.py"
            source.parent.mkdir()
            source.write_text("def run_task(): pass\n", encoding="utf-8")
            from aider.repomap import RepoMap
            with patch.object(RepoMap, "get_repo_map", return_value="map") as get_repo_map:
                build_repo_map(Workspace(temp), "Analyze other/src/My Module.py.")

        self.assertNotIn(
            "src/My Module.py", get_repo_map.call_args.kwargs["mentioned_fnames"],
        )

    def test_repo_map_refreshes_tags_when_content_changes_with_same_mtime_and_size(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "module.py"
            source.write_text("class AlphaWidget:\n    pass\n", encoding="utf-8")
            original_stat = source.stat()
            from aider.repomap import RepoMap
            original_get_tags = RepoMap.get_tags
            observed_tags = []

            def capture_tags(repo_map, filename, relative_filename):
                tags = original_get_tags(repo_map, filename, relative_filename)
                observed_tags.append([tag.name for tag in tags])
                return tags

            with patch.object(RepoMap, "get_tags", capture_tags):
                build_repo_map(Workspace(temp), "Analyze the module.")
                source.write_text("class OmegaWidget:\n    pass\n", encoding="utf-8")
                self.assertEqual(source.stat().st_size, original_stat.st_size)
                os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
                build_repo_map(Workspace(temp), "Analyze the module.")

        self.assertIn("AlphaWidget", observed_tags[0])
        self.assertIn("OmegaWidget", observed_tags[-1])
        self.assertNotIn("AlphaWidget", observed_tags[-1])

    def test_upstream_repo_map_never_reads_secrets_or_vendor_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text("def main(): return 1\n", encoding="utf-8")
            (root / ".env").write_text("API_KEY=do-not-send-this\n", encoding="utf-8")
            vendor = root / "node_modules" / "package"
            vendor.mkdir(parents=True)
            (vendor / "secret.py").write_text("def vendor_secret(): pass\n", encoding="utf-8")

            result = build_repo_map(Workspace(temp), "Improve main.py.")

        self.assertNotIn("do-not-send-this", result)
        self.assertNotIn("vendor_secret", result)

    def test_upstream_repo_map_respects_nested_gitignore_rules(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".gitignore").write_text(
                "generated/\nprivate.py\n", encoding="utf-8",
            )
            (root / "app.py").write_text("def app(): return 1\n", encoding="utf-8")
            generated = root / "generated"
            generated.mkdir()
            (generated / "private_module.py").write_text(
                "def leaked_generated_symbol(): pass\n", encoding="utf-8",
            )
            (root / "private.py").write_text(
                "def leaked_private_symbol(): pass\n", encoding="utf-8",
            )
            nested = root / "src"
            nested.mkdir()
            (nested / ".gitignore").write_text(
                "internal/\n*.py\n!keep.py\n", encoding="utf-8",
            )
            internal = nested / "internal"
            internal.mkdir()
            (internal / "ignored.py").write_text(
                "def leaked_nested_symbol(): pass\n", encoding="utf-8",
            )
            (nested / "keep.py").write_text(
                "def visible_nested_symbol(): pass\n", encoding="utf-8",
            )

            result = build_repo_map(Workspace(temp), "Improve the app.")

        self.assertIn("app.py", result)
        self.assertIn("visible_nested_symbol", result)
        self.assertNotIn("leaked_generated_symbol", result)
        self.assertNotIn("leaked_private_symbol", result)
        self.assertNotIn("leaked_nested_symbol", result)


class AiderRepoMapAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_file_write_personalizes_next_repo_map(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Add a focused utility and verify it."
            agent._repo_map = "old map"
            observed = {}

            def rebuild(
                workspace, task, *, additional_mentioned_paths=(),
                additional_mentioned_idents=(), chat_file_paths=(),
            ):
                observed["paths"] = set(additional_mentioned_paths)
                return "updated map"

            with patch("agent.build_repo_map", side_effect=rebuild):
                events = [event async for event in agent._exec_tools([], [{
                    "id": "write-helper", "name": "write_file",
                    "arguments": {
                        "path": "src/helper.py",
                        "content": "def focused_helper(): return 42\n",
                    },
                }])]

        self.assertTrue(next(event for event in events if event.get("type") == "tool_result")["ok"])
        self.assertEqual(observed["paths"], {"src/helper.py"})
        self.assertEqual(agent._repo_map, "updated map")

    async def test_successful_file_read_does_not_rebuild_unchanged_repo_map(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "src" / "target.py"
            target.parent.mkdir()
            target.write_text(
                "def selected_entry(): return 'MATCH_ME'\n", encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Analyze the project and explain the selected entry."
            agent._repo_map = "old map"
            messages = []
            with patch("agent.build_repo_map", return_value="updated map") as rebuild:
                read_events = [event async for event in agent._exec_tools(messages, [{
                    "id": "read-target", "name": "read_file",
                    "arguments": {"path": "src/target.py"},
                }])]
                rebuild.assert_not_called()
                search_events = [event async for event in agent._exec_tools(messages, [{
                    "id": "search-target", "name": "grep",
                    "arguments": {"pattern": "MATCH_ME"},
                }])]

        self.assertTrue(next(event for event in read_events if event.get("type") == "tool_result")["ok"])
        self.assertTrue(next(event for event in search_events if event.get("type") == "tool_result")["ok"])
        rebuild.assert_called_once()
        self.assertEqual(
            rebuild.call_args.kwargs["chat_file_paths"], ("src/target.py",),
        )
        self.assertIn("src/target.py", agent._successful_file_reads)
        self.assertEqual(agent._repo_map, "updated map")

    async def test_grep_hits_personalize_repo_map_for_the_next_model_round(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "src" / "target.py"
            target.parent.mkdir()
            target.write_text(
                "def selected_entry(): return 'MATCH_ME:2: still source'\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Analyze the project and find the matching code."
            agent._repo_map = "old map"
            agent._repo_map_search_paths = []
            observed = {}

            def rebuild(
                workspace, task, *, additional_mentioned_paths=(),
                additional_mentioned_idents=(), chat_file_paths=(),
            ):
                observed["task"] = task
                observed["paths"] = set(additional_mentioned_paths)
                observed["idents"] = set(additional_mentioned_idents)
                return "updated map"

            messages = []
            with patch("agent.build_repo_map", side_effect=rebuild):
                events = [event async for event in agent._exec_tools(messages, [{
                    "id": "search-match", "name": "grep",
                    "arguments": {"pattern": "MATCH_ME|OTHER_TERM"},
                }])]

        self.assertTrue(next(event for event in events if event.get("type") == "tool_result")["ok"])
        self.assertEqual(observed["paths"], {"src/target.py"})
        self.assertIn("MATCH_ME", observed["idents"])
        self.assertNotIn("OTHER_TERM", observed["idents"])
        self.assertEqual(observed["task"], agent.current_task)
        self.assertEqual(agent._repo_map, "updated map")

    async def test_grep_without_indexed_hits_does_not_rebuild_repo_map(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "module.py").write_text(
                "def existing_handler(): pass\n", encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Search the project for a possible handler."
            agent._repo_map = "old map"
            with patch("agent.build_repo_map", return_value="unexpected map") as rebuild:
                events = [event async for event in agent._exec_tools([], [{
                    "id": "search-missing", "name": "grep",
                    "arguments": {"pattern": "missing_handler"},
                }])]

        self.assertTrue(next(event for event in events if event.get("type") == "tool_result")["ok"])
        rebuild.assert_not_called()
        self.assertEqual(agent._repo_map_search_idents, [])
        self.assertEqual(agent._repo_map, "old map")

    async def test_agent_run_keeps_project_task_file_and_symbol_context_distinct(self):
        class Model:
            async def stream_chat(self, **kwargs):
                self.messages = kwargs["messages"]
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "Update app.py and preserve the existing App behavior."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "app.py"
            source.write_text(
                "class App:\n    def launch(self):\n        return 'ready'\n",
                encoding="utf-8",
            )
            memory_dir = root / ".infliction"
            memory_dir.mkdir()
            (memory_dir / "memory.md").write_text(
                "Project convention: retain the public App API.\n", encoding="utf-8",
            )
            journal = ActiveTaskJournal(root, scope_id="project-a")
            journal.start(task, "prior-run")
            with journal.path.open("a", encoding="utf-8") as handle:
                handle.write("\nEvidence: prior run confirmed launch returns ready.\n")
            journal.record_tool(
                "task_tool", True, "Task T0042 übernommen: [GOAL] Dashboard",
                arguments={"action": "claim"},
            )
            platform_state = root / ".infliction" / "platform"
            platform_state.mkdir(parents=True)
            (platform_state / "tasks.json").write_text(json.dumps({
                "T0042": {
                    "title": "[GOAL] Dashboard", "status": "in_progress",
                    "source_request": "Build a dashboard and verify its checks.",
                    "requirements": ["Implement dashboard"],
                    "acceptance_criteria": [{
                        "id": "C0001", "text": "Dashboard check passes",
                        "status": "pending", "verification": {
                            "tool": "run_project_check", "contains": "CHECK PASSED",
                        },
                    }],
                },
            }), encoding="utf-8")
            self.assertIn("Evidence: prior run confirmed", journal.context_for(task))

            model = Model()
            agent = Agent(
                model, Workspace(temp), "test", reflections=False,
                project_id="project-a",
            )
            agent._project_instruction_context = (
                "PROJECT_LAYER: retain established naming conventions."
            )
            agent._forced_file_context = (
                "\n\nVORAB GELESENE DATEI app.py (read-only, Originalinhalt):\n"
                "FILE_LAYER: class App"
            )
            call_input = {}
            actual_call = agent._call

            async def observe_call(messages, sink, **kwargs):
                call_input["messages"] = [dict(message) for message in messages]
                async for event in actual_call(messages, sink, **kwargs):
                    yield event

            agent._call = observe_call
            messages = [
                {"role": "system", "content": "system"},
                {"role": "user", "content": task},
            ]

            journal_context = []
            original_context_for = ActiveTaskJournal.context_for

            def observe_context(instance, requested, *args, **kwargs):
                value = original_context_for(instance, requested, *args, **kwargs)
                journal_context.append((requested, value))
                return value + "\nSAVED_JOURNAL_SENTINEL"

            with patch("agent.ActiveTaskJournal.context_for", new=observe_context):
                async for _ in agent._run(messages, task, allow_reflect=False):
                    pass

        self.assertTrue(journal_context)
        self.assertIn("Evidence: prior run confirmed", journal_context[0][1])
        self.assertIn("Live-Status Aufgabenqueue", journal_context[0][1])
        self.assertIn("Build a dashboard and verify its checks.", journal_context[0][1])
        self.assertIn("run_project_check", journal_context[0][1])

        system = "\n".join(
            str(message.get("content") or "")
            for message in model.messages if message.get("role") == "system"
        )
        for marker in (
            "AKTIVER PROJEKTORDNER", "NUTZERAUFTRAG (WÖRTLICH)",
            "GESPEICHERTER ARBEITSSTAND", "Evidence: prior run confirmed",
            "FILE_LAYER: class App", "AIDER REPOSITORY MAP", "class App",
            "PROJECT_LAYER: retain established naming conventions",
            "Project convention: retain the public App API",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, system)
        incoming = "\n".join(
            str(message.get("content") or "")
            for message in call_input["messages"]
            if message.get("role") == "system"
        )
        self.assertIn("GESPEICHERTER ARBEITSSTAND", incoming)
        self.assertIn("SAVED_JOURNAL_SENTINEL", incoming)

    async def test_successful_source_write_refreshes_repo_map_before_next_round(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.py").write_text("class App: pass\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            agent.current_task = "Add the revised launcher implementation."
            agent._repo_map = build_repo_map(agent.ws, agent.current_task)
            self.assertNotIn("launch", agent._repo_map)

            messages = []
            events = [event async for event in agent._exec_tools(messages, [{
                "id": "write-launcher", "name": "write_file",
                "arguments": {"path": "app.py", "content": "def launch(): return App()\n"},
            }])]

            self.assertTrue(next(event for event in events if event.get("type") == "tool_result")["ok"])
            self.assertIn("launch", agent._repo_map)

    async def test_coding_calls_receive_upstream_repo_map(self):
        class Model:
            async def stream_chat(self, **kwargs):
                self.messages = kwargs["messages"]
                yield {"kind": "done", "message": {}, "tool_calls": []}

        model = Model()
        agent = Agent(model, None, "test", reflections=False)
        agent.current_task = "Update app.py."
        agent._repo_map = "app.py:\nclass App"

        async for _ in agent._call(
            [{"role": "system", "content": "system"},
             {"role": "user", "content": "Update app.py."}],
            {}, think=False, temperature=0.1, allow_tools=True,
        ):
            pass

        system = "\n".join(
            str(message.get("content") or "")
            for message in model.messages if message.get("role") == "system"
        )
        self.assertIn("AIDER REPOSITORY MAP", system)
        self.assertIn("class App", system)
        self.assertIn("Read current source before editing", system)

    async def test_file_change_run_builds_real_upstream_repo_map_before_model_call(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text("class App:\n    pass\n", encoding="utf-8")
            Path(temp, "main.py").write_text(
                "from app import App\n\ndef launch(): return App()\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            observed = {}

            async def capture_call(messages, sink, **_kwargs):
                observed["map"] = agent._repo_map
                sink.update(parts=["I have not changed files."], calls=[])
                yield {"type": "content", "text": "I have not changed files."}

            agent._call = capture_call
            async for _ in agent._run(
                [{"role": "user", "content": "Update the App launcher in main.py."}],
                "Update the App launcher in main.py.", allow_reflect=False,
            ):
                pass

        self.assertIn("app.py", observed["map"])
        self.assertIn("class App", observed["map"])

    async def test_read_only_project_analysis_builds_repo_map_before_model_call(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text(
                "class App:\n    def launch(self): return 'ready'\n", encoding="utf-8",
            )
            Path(temp, "main.py").write_text(
                "from app import App\n\ndef run(): return App().launch()\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            observed = {}

            async def capture_call(messages, sink, **_kwargs):
                observed["map"] = agent._repo_map
                observed["kwargs"] = _kwargs
                sink.update(parts=["The project starts in main.py."], calls=[])
                yield {"type": "content", "text": "The project starts in main.py."}

            agent._call = capture_call
            task = "Analyze the project."
            async for _ in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=False,
            ):
                pass

        self.assertIn("app.py", observed["map"])
        self.assertIn("main.py", observed["map"])
        self.assertIn("launch", observed["map"])
        self.assertTrue(observed["kwargs"]["allow_tools"])


if __name__ == "__main__":
    unittest.main()
