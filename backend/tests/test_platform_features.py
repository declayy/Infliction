"""Regressionen fuer die Plattform-Erweiterungen aus dem Feature-Katalog.

Jedes neue Werkzeug wird direkt ueber `run_tool` geprueft: Rueckgabeformat,
Workspace-Grenzen, Sicherheit (Shell-Metazeichen, Zip-Slip, Secrets) und
Persistenz der Zustaende.
"""
import json
import hashlib
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import types
import unittest
import warnings
import zipfile
from unittest.mock import patch
from pathlib import Path

from tools import (
    UI_ACTIONS, UI_PANELS, TOOL_FUNCS, TOOL_SCHEMAS, ToolContext,
    Workspace, run_tool, tool_catalog_entries,
)


def _hold_platform_task_lock(root: str, acquired, release):
    from platform_automation import _task_queue_file_lock

    with _task_queue_file_lock(Workspace(root)):
        acquired.set()
        release.wait(10)


def _add_platform_task(root: str, started, completed, errors):
    from platform_automation import task_tool

    started.set()
    try:
        ok, result = task_tool(Workspace(root), action="add", title="Concurrent task")
        errors.put("" if ok else result)
    except Exception as exc:
        errors.put(f"{type(exc).__name__}: {exc}")
    finally:
        completed.set()


def _crash_task_commit_after_write(root: str, crash_after: str):
    import os
    import platform_automation

    original_save = platform_automation._save

    def save_then_crash(ws, name, value):
        original_save(ws, name, value)
        if name == crash_after:
            os._exit(73)

    platform_automation._save = save_then_crash
    platform_automation.task_tool(
        Workspace(root), action="add", title="Crash recovery task",
    )


class PlatformFeatureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.temp.name)
        (Path(self.temp.name) / "src").mkdir()
        (Path(self.temp.name) / "src" / "a.py").write_text(
            "def f():\n    return 1\n", encoding="utf-8")
        (Path(self.temp.name) / "src" / "b.txt").write_text("alpha,beta\n1,2\n3,4\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def call(self, tool_name, *, context=None, **args):
        return run_tool(self.ws, tool_name, args, context=context)

    @staticmethod
    def evidence_context(events, *, project_id="project-1", run_id="current-run",
                         task_id="T0001"):
        class EventStore:
            def get_run_events(self, requested_project, requested_run=None):
                if requested_project != project_id:
                    return []
                return [event for event in events
                        if requested_run is None or event.get("run_id") == requested_run]

        return ToolContext(
            projects=EventStore(), project_id=project_id, run_id=run_id,
            task_id=task_id,
        )

    def test_all_platform_schemas_are_registered(self):
        names = {s["function"]["name"] for s in TOOL_SCHEMAS}
        platform = {
            "glob_files", "archive_tool", "temp_tool", "diff_tool", "copy_tool",
            "git_tool", "shell_tool", "process_tool", "ssh_tool", "wsl_tool", "system_tool", "environment_tool", "task_tool",
            "schedule_tool", "workflow_tool", "parallel_tool", "plugin_tool",
            "profile_tool", "cost_tool", "quality_tool", "data_tool",
            "document_tool", "media_tool",
        }
        self.assertTrue(platform <= names)
        self.assertTrue(platform <= set(TOOL_FUNCS))
        groups = {row["name"]: row["group"] for row in tool_catalog_entries()}
        self.assertTrue(all(groups[name] != "weitere" for name in platform))

    def test_task_and_workflow_schemas_expose_supported_actions(self):
        expected = {
            "task_tool": {
                "add", "create", "list", "get", "graph", "mermaid", "next",
                "ready", "claim", "claim_scheduled", "peek_scheduled", "decompose", "replan", "update", "set", "edit",
                "verify", "done", "complete", "remove", "delete", "completion_metrics",
            },
            "workflow_tool": {
                "add", "create", "save", "list", "get", "remove", "delete", "run",
            },
        }
        schemas = {
            schema["function"]["name"]: schema["function"]["parameters"]["properties"]["action"]["enum"]
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] in expected
        }
        for name, supported in expected.items():
            self.assertTrue(supported <= set(schemas[name]),
                            f"{name} schema misses: {sorted(supported - set(schemas[name]))}")
        task_properties = next(
            schema["function"]["parameters"]["properties"]
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] == "task_tool"
        )
        self.assertIn("evidence_run_id", task_properties)
        self.assertIn("evidence_step_id", task_properties)
        self.assertIn("offset", task_properties)
        self.assertIn("snapshot", task_properties)

    def test_delete_schema_exposes_non_mutating_preview(self):
        properties = next(
            schema["function"]["parameters"]["properties"]
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] == "delete_path"
        )
        self.assertEqual(properties["preview"]["type"], "boolean")
        self.assertFalse(properties["preview"]["default"])
        self.assertEqual(properties["permanent"]["type"], "boolean")
        self.assertFalse(properties["permanent"]["default"])

    def test_archive_schema_exposes_hard_bounded_extraction_controls(self):
        schema = next(
            row["function"] for row in TOOL_SCHEMAS
            if row["function"]["name"] == "archive_tool"
        )
        properties = schema["parameters"]["properties"]
        self.assertEqual(properties["max_total_bytes"]["maximum"], 2_147_483_648)
        self.assertEqual(properties["max_member_bytes"]["maximum"], 536_870_912)
        self.assertEqual(properties["max_entries"]["maximum"], 20_000)
        self.assertEqual(properties["max_compression_ratio"]["maximum"], 1_000)
        self.assertEqual(properties["overwrite"]["default"], False)

    def test_schedule_schema_exposes_priority_and_dependencies(self):
        schema = next(
            item["function"]["parameters"]["properties"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "schedule_tool"
        )
        self.assertIn("priority", schema)
        self.assertIn("deps", schema)
        self.assertTrue({"min_ram_mb", "min_vram_mb", "max_runtime_seconds"} <= set(schema))

    def test_schedule_rejects_invalid_resource_budgets(self):
        for args in (
            {"min_ram_mb": -1}, {"min_vram_mb": -1},
            {"max_runtime_seconds": 0}, {"max_runtime_seconds": 86401},
        ):
            with self.subTest(args=args):
                ok, message = self.call(
                    "schedule_tool", action="add", name="bad-budget", every_seconds=60,
                    **args,
                )
                self.assertFalse(ok)
                self.assertIn("budget", message.casefold())

    def test_due_schedule_persists_job_resource_budget_on_task(self):
        self.call(
            "schedule_tool", action="add", name="resource-job", every_seconds=60,
            payload="Refresh report", min_ram_mb=4096, min_vram_mb=2048,
            max_runtime_seconds=900,
        )
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedules = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedules["resource-job"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedules), encoding="utf-8")

        self.call("schedule_tool", action="due")

        task_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(task_file.read_text(encoding="utf-8"))
        scheduled = next(iter(tasks.values()))
        self.assertEqual(scheduled["schedule_min_ram_mb"], 4096)
        self.assertEqual(scheduled["schedule_min_vram_mb"], 2048)
        self.assertEqual(scheduled["schedule_max_runtime_seconds"], 900)

    def test_document_tool_schema_exposes_format_pagination_controls(self):
        schema = next(
            item["function"]["parameters"]["properties"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "document_tool"
        )
        self.assertTrue({
            "page_start", "page_count", "page_offset", "content_offset",
            "sheet_start",
            "row_start", "row_count", "column_start", "column_count",
            "slide_start", "max_chars",
        } <= set(schema))

    def test_platform_schemas_expose_handler_action_aliases(self):
        expected_aliases = {
            "archive_tool": {"inspect", "pack", "unpack"},
            "temp_tool": {"get", "new", "remove", "delete"},
            "process_tool": {"ps", "run", "kill", "log", "terminal_start",
                              "terminal_list", "terminal_read", "terminal_write",
                              "terminal_resize", "terminal_close"},
            "system_tool": {"sysinfo", "env", "get", "set", "unset"},
            "schedule_tool": {"create", "get", "delete", "poll", "tick"},
            "plugin_tool": {"add", "create", "get", "uninstall", "delete"},
            "profile_tool": {"create", "get", "save", "delete"},
            "cost_tool": {"add", "price", "list", "summary", "clear"},
            "quality_tool": {"compile", "python_syntax", "secret_scan"},
            "data_tool": {"preview", "summary", "select", "svg", "markdown"},
            "document_tool": {"preview", "write", "export"},
            "media_tool": {"mermaid"},
        }
        schemas = {
            schema["function"]["name"]: set(schema["function"]["parameters"]["properties"]["action"]["enum"])
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] in expected_aliases
        }
        for name, aliases in expected_aliases.items():
            self.assertTrue(aliases <= schemas[name],
                            f"{name} schema misses: {sorted(aliases - schemas[name])}")

    def test_process_schema_describes_persistent_terminal_session_controls(self):
        schema = next(
            item["function"]["parameters"]
            for item in TOOL_SCHEMAS if item["function"]["name"] == "process_tool"
        )
        self.assertTrue({"argv", "cwd", "venv_path", "input_text", "offset", "limit", "rows", "cols", "wait_ms"}
                        <= set(schema["properties"]))
        description = next(
            item["function"]["description"]
            for item in TOOL_SCHEMAS if item["function"]["name"] == "process_tool"
        )
        self.assertIn("Shellzustand", description)
        self.assertIn("terminal_read", description)

    def test_shell_schema_documents_separate_bounded_stream_artifacts(self):
        schema = next(
            item["function"]
            for item in TOOL_SCHEMAS if item["function"]["name"] == "shell_tool"
        )
        self.assertIn("stdout und stderr werden getrennt", schema["description"])
        self.assertIn("5 MiB", schema["description"])

    @unittest.skipUnless(os.name == "nt", "ConPTY ist nur unter Windows verfuegbar")
    def test_terminal_read_caps_page_to_keep_json_result_valid(self):
        ok, result = self.call("process_tool", action="terminal_start", argv=[
            sys.executable, "-u", "-c", "import time; time.sleep(60)",
        ])
        self.assertTrue(ok, result)
        session_id = json.loads(result)["session_id"]
        try:
            ok, result = self.call(
                "process_tool", action="terminal_read", process_id=session_id,
                offset=0, limit=24000,
            )
            self.assertFalse(ok)
            self.assertIn("limit", result)
        finally:
            self.call("process_tool", action="terminal_close", process_id=session_id)

    def test_reading_platform_state_does_not_create_workspace_files(self):
        from platform_tools import _load, _save

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        self.assertEqual(_load(self.ws, "missing", {}), {})
        self.assertFalse(state_dir.exists())
        _save(self.ws, "present", {"ok": True})
        self.assertTrue((state_dir / "present.json").is_file())

    def test_platform_state_write_is_atomic_on_replace_failure(self):
        from unittest.mock import patch
        from platform_tools import _save

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        target = state_dir / "state.json"
        target.write_text("{\"old\": true}", encoding="utf-8")
        with patch.object(Path, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                _save(self.ws, "state", {"new": True})
        self.assertEqual(target.read_text(encoding="utf-8"), "{\"old\": true}")
        self.assertEqual(list(state_dir.glob(".state.json.*.tmp")), [])

    def test_glob_finds_nested_files_and_stays_in_workspace(self):
        ok, text = self.call("glob_files", pattern="**/*.py")
        self.assertTrue(ok)
        self.assertIn("src/a.py", text)
        ok, text = self.call("glob_files", pattern="*.py", path="..")
        self.assertFalse(ok)
        self.assertIn("ausserhalb", text)

    def test_glob_filters_extensions_and_excluded_paths(self):
        (Path(self.temp.name) / "src" / "skip.py").write_text("pass", encoding="utf-8")
        (Path(self.temp.name) / "src" / "keep.json").write_text("{}", encoding="utf-8")

        ok, text = self.call(
            "glob_files", pattern="**/*", extensions=[".py"], exclude=["src/skip.py"],
        )

        self.assertTrue(ok, text)
        self.assertIn("1 Treffer insgesamt", text)
        self.assertIn("src/a.py", text)
        self.assertNotIn("skip.py", text)
        self.assertNotIn("keep.json", text)

    def test_glob_paginates_complete_sorted_results(self):
        for name in ("z.py", "b.py", "a.py"):
            (Path(self.temp.name) / name).write_text("pass", encoding="utf-8")

        ok, first = self.call("glob_files", pattern="*.py", limit=2, offset=0)
        self.assertIn("snapshot=", first)
        snapshot = re.search(r"snapshot=([0-9a-f]+)", first).group(1)
        ok_second, second = self.call(
            "glob_files", pattern="*.py", limit=2, offset=2, snapshot=snapshot,
        )

        self.assertTrue(ok, first)
        self.assertTrue(ok_second, second)
        self.assertIn("3 Treffer insgesamt", first)
        self.assertIn("next_offset=2", first)
        self.assertIn("more=true", first)
        self.assertLess(first.index("a.py"), first.index("b.py"))
        self.assertIn("offset=2", second)
        self.assertIn("more=false", second)
        self.assertIn("z.py", second)

    def test_glob_caps_page_by_output_budget_without_skipping_results(self):
        for index in range(1800):
            (Path(self.temp.name) / f"f{index:04}.py").write_text("x", encoding="utf-8")

        ok, first = self.call("glob_files", pattern="*.py", limit=5000)
        match = re.search(r"returned_count=(\d+); next_offset=(\d+); more=true", first)
        self.assertTrue(ok, first)
        self.assertIsNotNone(match, first)
        self.assertLess(len(first), 20_000)
        count, next_offset = map(int, match.groups())
        self.assertLess(count, 1800)

        ok_next, second = self.call(
            "glob_files", pattern="*.py", limit=5000, offset=next_offset,
            snapshot=re.search(r"snapshot=([0-9a-f]+)", first).group(1),
        )
        self.assertTrue(ok_next, second)
        self.assertIn(f"f{count:04}.py", second)

    def test_glob_rejects_invalid_pagination_and_filter_types(self):
        ok, text = self.call("glob_files", pattern="*.py", offset=-1)
        self.assertFalse(ok)
        self.assertIn("offset", text)

        ok, text = self.call("glob_files", pattern="*.py", offset=1)
        self.assertFalse(ok)
        self.assertIn("snapshot_required", text)

        ok, text = self.call("glob_files", pattern="*.py", extensions=".py")
        self.assertFalse(ok)
        self.assertIn("extensions", text)

        ok, text = self.call("glob_files", pattern="**/" * 129 + "*.py")
        self.assertFalse(ok)
        self.assertIn("128 Pfadsegmente", text)

    def test_glob_pagination_rejects_a_changed_workspace_snapshot(self):
        for name in ("a.py", "b.py"):
            (Path(self.temp.name) / name).write_text("pass", encoding="utf-8")
        ok, first = self.call("glob_files", pattern="*.py", limit=1)
        snapshot = re.search(r"snapshot=([0-9a-f]+)", first).group(1)
        (Path(self.temp.name) / "c.py").write_text("pass", encoding="utf-8")

        ok_next, result = self.call(
            "glob_files", pattern="*.py", limit=1, offset=1, snapshot=snapshot,
        )

        self.assertTrue(ok, first)
        self.assertFalse(ok_next)
        self.assertIn("snapshot_changed", result)

    def test_glob_scan_limit_does_not_claim_a_complete_total(self):
        directory = Path(self.temp.name, "bounded")
        directory.mkdir()
        for name in ("a.py", "b.py", "c.py"):
            (directory / name).write_text("pass", encoding="utf-8")

        with patch("platform_tools._GLOB_MAX_SCAN_ENTRIES", 2):
            ok, result = self.call("glob_files", pattern="*.py", path="bounded")

        self.assertTrue(ok, result)
        self.assertIn("scan_complete=false", result)
        self.assertIn("total_observed=2", result)
        self.assertNotIn("3 Treffer insgesamt", result)

    def test_glob_schema_describes_filters_and_pagination(self):
        properties = next(
            schema["function"]["parameters"]["properties"]
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] == "glob_files"
        )
        self.assertEqual(properties["extensions"]["type"], "array")
        self.assertEqual(properties["exclude"]["type"], "array")
        self.assertEqual(properties["offset"]["minimum"], 0)
        self.assertEqual(properties["limit"]["maximum"], 5000)

    def test_grep_schema_exposes_context_and_encoding(self):
        properties = next(
            schema["function"]["parameters"]["properties"]
            for schema in TOOL_SCHEMAS
            if schema["function"]["name"] == "grep"
        )
        self.assertEqual(properties["context_lines"]["maximum"], 5)
        self.assertEqual(properties["encoding"]["default"], "auto")
        self.assertEqual(properties["max_hits"]["maximum"], 60)
        self.assertEqual(properties["mode"]["enum"], ["regex", "literal"])
        self.assertTrue(properties["case_sensitive"]["default"])

    def test_archive_create_list_extract(self):
        ok, text = self.call("archive_tool", action="create", path="src", target="bundle.zip")
        self.assertTrue(ok, text)
        ok, text = self.call("archive_tool", action="list", path="bundle.zip")
        self.assertTrue(ok)
        self.assertIn("src/a.py", text)
        out = Path(self.temp.name) / "unpacked"
        ok, text = self.call("archive_tool", action="extract", path="bundle.zip", target="unpacked")
        self.assertTrue(ok, text)
        self.assertTrue((out / "src" / "a.py").is_file())

    def test_archive_create_and_extract_tar_compression_variants(self):
        Path(self.temp.name, "source.bin").write_bytes(bytes(range(64)))
        for suffix in (".tar", ".tar.gz", ".tar.bz2", ".tar.xz"):
            with self.subTest(suffix=suffix):
                archive_name = "bundle" + suffix
                ok, text = self.call(
                    "archive_tool", action="create", path="source.bin", target=archive_name,
                )
                self.assertTrue(ok, text)
                output_name = "unpacked-" + suffix.removeprefix(".").replace(".", "-")
                ok, text = self.call(
                    "archive_tool", action="extract", path=archive_name, target=output_name,
                )
                self.assertTrue(ok, text)
                self.assertEqual(
                    (Path(self.temp.name) / output_name / "source.bin").read_bytes(),
                    bytes(range(64)),
                )

    def test_archive_rejects_path_traversal(self):
        archive = Path(self.temp.name) / "evil.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../outside.txt", "nicht im Projekt")
        ok, text = self.call("archive_tool", action="extract", path="evil.zip", target="out")
        self.assertFalse(ok)
        self.assertIn("Pfadausbruch", text)
        self.assertFalse((Path(self.temp.name).parent / "outside.txt").exists())

    def test_archive_enforces_total_uncompressed_size_before_extracting(self):
        archive = Path(self.temp.name) / "large.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("first.txt", "1234567890")
            zf.writestr("second.txt", "abcdefghij")

        ok, text = self.call(
            "archive_tool", action="extract", path="large.zip", target="limited",
            max_total_bytes=15,
        )

        self.assertFalse(ok)
        self.assertIn("Größenlimit", text)
        self.assertFalse((Path(self.temp.name) / "limited" / "first.txt").exists())

    def test_archive_extract_does_not_overwrite_existing_files_by_default(self):
        archive = Path(self.temp.name) / "replace.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("same.txt", "archive")
        output = Path(self.temp.name) / "existing"
        output.mkdir()
        target = output / "same.txt"
        target.write_text("keep", encoding="utf-8")

        ok, text = self.call("archive_tool", action="extract", path="replace.zip", target="existing")

        self.assertFalse(ok)
        self.assertIn("existiert bereits", text)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

        ok, text = self.call(
            "archive_tool", action="extract", path="replace.zip", target="existing",
            overwrite=True,
        )
        self.assertTrue(ok, text)
        self.assertEqual(target.read_text(encoding="utf-8"), "archive")

    def test_archive_enforces_entry_limit_before_extracting(self):
        archive = Path(self.temp.name) / "entries.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("one.txt", "1")
            zf.writestr("two.txt", "2")

        ok, text = self.call(
            "archive_tool", action="extract", path="entries.zip", target="limited",
            max_entries=1,
        )

        self.assertFalse(ok)
        self.assertIn("Eintragslimit", text)
        self.assertFalse((Path(self.temp.name) / "limited" / "one.txt").exists())

    def test_archive_enforces_compression_ratio_for_zip_member(self):
        archive = Path(self.temp.name) / "ratio-member.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("compressed.txt", "z" * 50_000)

        ok, text = self.call(
            "archive_tool", action="extract", path="ratio-member.zip", target="ratio-member-out",
            max_compression_ratio=2,
        )

        self.assertFalse(ok)
        self.assertIn("Kompressionsrate", text)
        self.assertFalse((Path(self.temp.name) / "ratio-member-out" / "compressed.txt").exists())

    def test_archive_creation_enforces_uncompressed_limits_before_commit(self):
        Path(self.temp.name, "large.txt").write_text("x" * 20, encoding="utf-8")

        ok, text = self.call(
            "archive_tool", action="create", path="large.txt", target="limited.zip",
            max_total_bytes=10,
        )

        self.assertFalse(ok)
        self.assertIn("Größenlimit", text)
        self.assertFalse((Path(self.temp.name) / "limited.zip").exists())

    def test_archive_creation_does_not_overwrite_existing_archive_by_default(self):
        source = Path(self.temp.name, "source.txt")
        source.write_text("new", encoding="utf-8")
        target = Path(self.temp.name, "existing.zip")
        target.write_bytes(b"keep")

        ok, text = self.call(
            "archive_tool", action="create", path="source.txt", target="existing.zip",
        )

        self.assertFalse(ok)
        self.assertIn("existiert bereits", text)
        self.assertEqual(target.read_bytes(), b"keep")

        ok, text = self.call(
            "archive_tool", action="create", path="source.txt", target="existing.zip",
            overwrite=True,
        )
        self.assertTrue(ok, text)
        with zipfile.ZipFile(target) as zf:
            self.assertEqual(zf.read("source.txt"), b"new")

    def test_archive_creation_enforces_entry_limit(self):
        source = Path(self.temp.name, "many")
        source.mkdir()
        (source / "one.txt").write_text("1", encoding="utf-8")
        (source / "two.txt").write_text("2", encoding="utf-8")

        ok, text = self.call(
            "archive_tool", action="create", path="many", target="limited.zip",
            max_entries=1,
        )

        self.assertFalse(ok)
        self.assertIn("Eintragslimit", text)
        self.assertFalse((Path(self.temp.name) / "limited.zip").exists())

    def test_archive_extract_rejects_excessive_compression_ratio(self):
        archive = Path(self.temp.name) / "ratio.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("repetitive.txt", "x" * 100_000)

        ok, text = self.call(
            "archive_tool", action="extract", path="ratio.zip", target="ratio-out",
            max_compression_ratio=2,
        )

        self.assertFalse(ok)
        self.assertIn("Kompressionsrate", text)
        self.assertFalse((Path(self.temp.name) / "ratio-out" / "repetitive.txt").exists())

    def test_archive_rejects_zip_symlink_entries(self):
        import stat

        archive = Path(self.temp.name) / "link.zip"
        info = zipfile.ZipInfo("link.txt")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr(info, "target.txt")

        ok, text = self.call("archive_tool", action="extract", path="link.zip", target="links")

        self.assertFalse(ok)
        self.assertIn("Link", text)
        self.assertFalse((Path(self.temp.name) / "links" / "link.txt").exists())

    def test_archive_create_checkpoint_rewinds_new_archive(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        root = Path(self.temp.name)
        store = CheckpointStore(root, Vault(root / ".archive-vault"))
        archive = root / "archive" / "nested" / "created.zip"
        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call(
                "archive_tool", action="create", path="src", target="archive/nested/created.zip",
            )
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-ID: ([0-9a-f]{16})", text)
            self.assertIsNotNone(match, text)
            self.assertTrue(archive.is_file())
            restored, restore_text = store.rewind_file(match.group(1))

        self.assertTrue(restored, restore_text)
        self.assertFalse(archive.exists())
        self.assertFalse(archive.parent.exists())

    def test_archive_create_checkpoint_preserves_later_changes(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        root = Path(self.temp.name)
        store = CheckpointStore(root, Vault(root / ".archive-vault"))
        archive = root / "created.zip"
        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call(
                "archive_tool", action="create", path="src", target="created.zip",
            )
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-ID: ([0-9a-f]{16})", text)
            self.assertIsNotNone(match, text)
            archive.write_bytes(b"later user change")
            restored, restore_text = store.rewind_file(match.group(1))

        self.assertFalse(restored)
        self.assertIn("geändert", restore_text)
        self.assertEqual(archive.read_bytes(), b"later user change")

    def test_archive_extract_checkpoint_restores_overwritten_file(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        root = Path(self.temp.name)
        archive = root / "input.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("same.txt", "archive version")
        output = root / "out"
        output.mkdir()
        target = output / "same.txt"
        target.write_bytes(b"original\r\n")
        store = CheckpointStore(root, Vault(root / ".archive-vault"))

        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call(
                "archive_tool", action="extract", path="input.zip", target="out",
                overwrite=True,
            )
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-IDs: ([0-9a-f, ]+)", text)
            self.assertIsNotNone(match, text)
            checkpoint_id = match.group(1).split(",", 1)[0].strip()
            restored, restore_text = store.rewind_file(checkpoint_id)

        self.assertTrue(restored, restore_text)
        self.assertEqual(target.read_bytes(), b"original\r\n")

    def test_archive_extract_checkpoint_removes_new_tree(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        root = Path(self.temp.name)
        archive = root / "input.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("nested/new.txt", "archive version")
        store = CheckpointStore(root, Vault(root / ".archive-vault"))

        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call(
                "archive_tool", action="extract", path="input.zip", target="new-output",
            )
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-IDs: ([0-9a-f, ]+)", text)
            self.assertIsNotNone(match, text)
            checkpoint_id = match.group(1).split(",", 1)[0].strip()
            restored, restore_text = store.rewind_file(checkpoint_id)

        self.assertTrue(restored, restore_text)
        self.assertFalse((root / "new-output").exists())

    def test_archive_rejects_duplicate_file_members(self):
        archive = Path(self.temp.name) / "duplicate.zip"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("same.txt", "first")
                zf.writestr("same.txt", "second")

        ok, text = self.call("archive_tool", action="extract", path="duplicate.zip", target="duplicate-out")

        self.assertFalse(ok)
        self.assertIn("kollidierend", text)
        self.assertFalse((Path(self.temp.name) / "duplicate-out" / "same.txt").exists())

    def test_archive_rejects_file_directory_path_collision(self):
        archive = Path(self.temp.name) / "collision.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("node", "file")
            zf.writestr("node/child.txt", "child")

        ok, text = self.call("archive_tool", action="extract", path="collision.zip", target="collision-out")

        self.assertFalse(ok)
        self.assertFalse((Path(self.temp.name) / "collision-out" / "node").exists())

    def test_archive_rejects_windows_alternate_data_stream_paths(self):
        archive = Path(self.temp.name) / "ads.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("file.txt:stream", "must not be written")

        ok, text = self.call("archive_tool", action="extract", path="ads.zip", target="ads")

        self.assertFalse(ok)
        self.assertIn("Pfadausbruch", text)
        self.assertFalse((Path(self.temp.name) / "ads" / "file.txt").exists())

    def test_temp_tool_creates_and_cleans(self):
        ok, text = self.call("temp_tool", action="create", name="scratch")
        self.assertTrue(ok, text)
        self.assertIn("scratch-", text)
        ok, text = self.call("temp_tool", action="list")
        self.assertTrue(ok)
        self.assertIn("scratch-", text)
        import re
        match = re.search(r"(scratch-\d+)", text)
        self.assertIsNotNone(match)
        ok, _ = self.call("temp_tool", action="clean", name=match.group(1))
        self.assertTrue(ok)

    def test_diff_and_copy(self):
        ok, text = self.call("diff_tool", path_a="src/a.py", text_b="def f():\n    return 2\n")
        self.assertTrue(ok)
        self.assertIn("-    return 1", text)
        self.assertIn("+    return 2", text)
        ok, text = self.call("copy_tool", source="src/a.py", target="copy/a.py")
        self.assertTrue(ok, text)
        self.assertEqual((Path(self.temp.name) / "copy" / "a.py").read_text(encoding="utf-8"),
                         "def f():\n    return 1\n")
        ok, _ = self.call("copy_tool", source="src/a.py", target="copy/a.py")
        self.assertFalse(ok)

    def test_copy_tool_reports_verified_file_hash_and_size(self):
        source = Path(self.temp.name) / "src" / "a.py"
        expected_hash = hashlib.sha256(source.read_bytes()).hexdigest()

        ok, text = self.call("copy_tool", source="src/a.py", target="copy/a.py")

        self.assertTrue(ok, text)
        self.assertIn(f"SHA-256 {expected_hash}", text)
        self.assertIn(f"{source.stat().st_size} Bytes", text)
        self.assertIn("Integritaet geprueft", text)

    def test_copy_tool_rejects_corrupted_copy(self):
        import platform_tools

        real_copy = shutil.copy2

        def corrupt_copy(source, destination):
            result = real_copy(source, destination)
            Path(destination).write_bytes(b"corrupted copy")
            return result

        with patch.object(platform_tools.shutil, "copy2", side_effect=corrupt_copy):
            ok, text = self.call("copy_tool", source="src/a.py", target="copy/a.py")

        self.assertFalse(ok)
        self.assertIn("Integritaetspruefung fehlgeschlagen", text)

    def test_copy_tool_verifies_directory_manifest(self):
        ok, text = self.call("copy_tool", source="src", target="copy")

        self.assertTrue(ok, text)
        self.assertIn("Integritaet geprueft", text)
        self.assertIn("2 Dateien", text)
        self.assertIn("Bytes", text)

    def test_copy_tool_checkpoint_rewinds_new_destination(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        root = Path(self.temp.name)
        store = CheckpointStore(root, Vault(root / ".copy-vault"))
        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call("copy_tool", source="src/a.py", target="copy/a.py")
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-ID: ([0-9a-f]{16})", text)
            self.assertIsNotNone(match, text)
            destination = root / "copy" / "a.py"
            self.assertTrue(destination.is_file())
            restored, restore_text = store.rewind_file(match.group(1))

        self.assertTrue(restored, restore_text)
        self.assertFalse(destination.exists())

    def test_copy_tool_checkpoint_removes_new_destination_parents(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        root = Path(self.temp.name)
        store = CheckpointStore(root, Vault(root / ".copy-vault"))
        target = root / "new-parent" / "nested" / "copied.py"
        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call(
                "copy_tool", source="src/a.py", target="new-parent/nested/copied.py",
            )
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-ID: ([0-9a-f]{16})", text)
            self.assertIsNotNone(match, text)
            restored, restore_text = store.rewind_file(match.group(1))

        self.assertTrue(restored, restore_text)
        self.assertFalse(target.exists())
        self.assertFalse(target.parents[0].exists())
        self.assertFalse(target.parents[1].exists())

    def test_copy_tool_rejects_copying_directory_into_itself(self):
        ok, text = self.call("copy_tool", source="src", target="src/copy")

        self.assertFalse(ok)
        self.assertIn("Quelle", text)
        self.assertFalse((Path(self.temp.name) / "src" / "copy").exists())

    def test_copy_tool_rejects_linklike_descendants(self):
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            (external / "secret.txt").write_text("EXTERNAL_PRIVATE_MARKER", encoding="utf-8")
            alias = Path(self.temp.name) / "src" / "linked"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias), str(external)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    alias.symlink_to(external, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")

            ok, text = self.call("copy_tool", source="src", target="copy")
            self.assertFalse(ok, text)
            self.assertIn("Link", text)
            self.assertFalse(
                (Path(self.temp.name) / "copy" / "linked" / "secret.txt").exists()
            )

    def test_delete_path_preview_reports_recursive_scope_without_deleting(self):
        folder = Path(self.temp.name) / "preview-me"
        (folder / "nested").mkdir(parents=True)
        (folder / "nested" / "a.txt").write_bytes(b"abc")
        (folder / "b.txt").write_bytes(b"12345")

        ok, text = self.call(
            "delete_path", path="preview-me", recursive=True, preview=True,
        )

        self.assertTrue(ok, text)
        self.assertIn("Vorschau", text)
        self.assertIn("4 Eintraege", text)
        self.assertIn("8 Bytes", text)
        self.assertIn("preview-me/nested/a.txt", text)
        self.assertTrue(folder.exists())
        self.assertTrue((folder / "nested" / "a.txt").exists())

    def test_delete_path_preview_requires_recursive_for_nonempty_folder(self):
        folder = Path(self.temp.name) / "keep-me"
        folder.mkdir()
        (folder / "a.txt").write_text("keep", encoding="utf-8")

        ok, text = self.call("delete_path", path="keep-me", preview=True)

        self.assertFalse(ok)
        self.assertIn("recursive=true", text)
        self.assertTrue((folder / "a.txt").exists())

    def test_delete_path_preview_bounds_listing_but_counts_full_scope(self):
        folder = Path(self.temp.name) / "many"
        folder.mkdir()
        for index in range(60):
            (folder / f"item-{index:02}.txt").write_text("x", encoding="utf-8")

        ok, text = self.call(
            "delete_path", path="many", recursive=True, preview=True,
        )

        self.assertTrue(ok, text)
        self.assertIn("61 Eintraege", text)
        self.assertIn("11 weitere Eintraege ausgelassen", text)
        self.assertTrue(folder.exists())

    def test_delete_tool_creates_checkpoint_and_restores_deleted_file(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        file_path = Path(self.temp.name) / "recover-me.txt"
        file_path.write_bytes(b"original bytes\x00")
        store = CheckpointStore(self.temp.name, Vault(Path(self.temp.name) / ".test-vault"))

        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call("delete_path", path="recover-me.txt")
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-ID: ([0-9a-f]{16})", text)
            self.assertIsNotNone(match, text)
            self.assertFalse(file_path.exists())
            restored, restore_text = self.call(
                "checkpoint_tool", action="rewind", checkpoint_id=match.group(1),
            )

        self.assertTrue(restored, restore_text)
        self.assertEqual(file_path.read_bytes(), b"original bytes\x00")

    def test_delete_tool_restores_recursive_directory_snapshot(self):
        from checkpoints import CheckpointStore
        from crypto import Vault

        folder = Path(self.temp.name) / "tree-to-recover"
        (folder / "nested").mkdir(parents=True)
        (folder / "nested" / "payload.bin").write_bytes(b"folder data\x00")
        store = CheckpointStore(self.temp.name, Vault(Path(self.temp.name) / ".test-vault"))

        with patch("checkpoints.store_for", return_value=store):
            ok, text = self.call(
                "delete_path", path="tree-to-recover", recursive=True,
            )
            self.assertTrue(ok, text)
            match = re.search(r"Checkpoint-ID: ([0-9a-f]{16})", text)
            self.assertIsNotNone(match, text)
            self.assertFalse(folder.exists())
            restored, restore_text = self.call(
                "checkpoint_tool", action="rewind", checkpoint_id=match.group(1),
            )

        self.assertTrue(restored, restore_text)
        self.assertEqual((folder / "nested" / "payload.bin").read_bytes(), b"folder data\x00")

    def test_delete_tool_keeps_target_when_recovery_snapshot_fails(self):
        class UnavailableCheckpointStore:
            def snapshot_file(self, *args, **kwargs):
                return None

        file_path = Path(self.temp.name) / "keep-on-failure.txt"
        file_path.write_text("keep", encoding="utf-8")

        with patch("checkpoints.store_for", return_value=UnavailableCheckpointStore()):
            ok, text = self.call("delete_path", path="keep-on-failure.txt")

        self.assertFalse(ok)
        self.assertIn("nicht geloescht", text)
        self.assertTrue(file_path.exists())

    def test_delete_tool_allows_explicit_permanent_delete(self):
        file_path = Path(self.temp.name) / "permanent.txt"
        file_path.write_text("remove", encoding="utf-8")

        with patch("checkpoints.store_for", side_effect=AssertionError("not used")):
            ok, text = self.call(
                "delete_path", path="permanent.txt", permanent=True,
            )

        self.assertTrue(ok, text)
        self.assertIn("endgueltig", text)
        self.assertFalse(file_path.exists())

    def test_shell_directory_alias_uses_native_workspace_listing(self):
        (Path(self.temp.name) / "visible.txt").write_text("ok", encoding="utf-8")

        ok, text = self.call("shell_tool", command="dir")

        self.assertTrue(ok, text)
        self.assertIn("visible.txt", text)

    def test_shell_allowlist_metacharacters_and_listener_guard(self):
        ok, text = self.call("shell_tool", command="python --version")
        self.assertTrue(ok, text)
        self.assertIn("Python", text)
        ok, text = self.call("shell_tool", command="echo a; echo b")
        self.assertFalse(ok)
        self.assertIn("Metazeichen", text)
        ok, text = self.call("shell_tool", command="formatc.exe")
        self.assertFalse(ok)
        self.assertIn("nicht freigegeben", text)
        # Windows-CLI heissen node.exe / npm.cmd; die Endung darf die
        # Allowlist-Pruefung nicht scheitern lassen (Runde 21).
        ok, text = self.call("shell_tool", command="python.exe --version")
        self.assertTrue(ok, text)
        self.assertIn("Python", text)
        ok, text = self.call("shell_tool", command="python -m http.server 8123")
        self.assertFalse(ok)
        self.assertIn("Listener", text)

    def test_shell_argv_preserves_arguments_and_process_exit_code(self):
        ok, text = self.call("shell_tool", argv=[
            sys.executable, "-c",
            "import sys; print(repr(sys.argv[1:])); raise SystemExit(7)",
            "space arg", "$literal; text",
        ])

        self.assertFalse(ok)
        self.assertIn("['space arg', '$literal; text']", text)
        self.assertIn("EXIT=7", text)

    def test_powershell_runs_verbatim_argv_and_reports_exit_code(self):
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            self.skipTest("PowerShell ist nicht installiert")

        ok, text = self.call("shell_tool", argv=[
            powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
            "Write-Output 'alpha;$env:PATH'; exit 7",
        ])

        self.assertFalse(ok)
        self.assertIn("alpha;$env:PATH", text)
        self.assertIn("EXIT=7", text)

    def test_cmd_runs_quoted_windows_script_and_reports_exit_code(self):
        if os.name != "nt":
            self.skipTest("CMD ist nur unter Windows verfügbar")
        cmd = shutil.which("cmd.exe") or shutil.which("cmd")
        if not cmd:
            self.skipTest("cmd.exe ist nicht verfügbar")

        ok, text = self.call("shell_tool", argv=[
            cmd, "/s", "/c", 'echo "alpha & beta"',
        ])

        self.assertTrue(ok, text)
        self.assertIn("alpha & beta", text)
        ok, text = self.call("shell_tool", argv=[cmd, "/c", "exit /b 7"])
        self.assertFalse(ok)
        self.assertIn("EXIT=7", text)

    def test_cmd_rejects_ambiguous_or_persistent_invocations(self):
        if os.name != "nt":
            self.skipTest("CMD ist nur unter Windows verfügbar")
        cmd = shutil.which("cmd.exe") or shutil.which("cmd")
        if not cmd:
            self.skipTest("cmd.exe ist nicht verfügbar")
        for argv in (
            [cmd, "/k", "echo hi"],
            [cmd, "/c", "echo", "hi"],
            [cmd, "/c", "echo hi", "/s"],
            [cmd, "/c", "echo hi"],
        ):
            with self.subTest(argv=argv):
                ok, text = self.call("shell_tool", argv=argv)
                if argv[1].casefold() == "/c" and len(argv) == 3:
                    self.assertTrue(ok, text)
                else:
                    self.assertFalse(ok)

    def test_bash_argv_preserves_script_arguments_and_exit_code(self):
        candidates = [shutil.which("bash"), shutil.which("bash.exe")]
        if os.name == "nt":
            candidates.extend(
                str(Path(root) / "Git" / "bin" / "bash.exe")
                for root in (os.environ.get("ProgramFiles", "C:\\Program Files"),
                             os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)"))
            )
        bash = next((item for item in candidates if item and Path(item).is_file()), None)
        if not bash:
            self.skipTest("Bash ist nicht installiert")

        ok, text = self.call("shell_tool", argv=[
            bash, "-c", 'printf "<%s>\\n" "$1"; exit 7',
            "infliction", "space arg;$literal",
        ])

        self.assertFalse(ok)
        self.assertIn("<space arg;$literal>", text)
        self.assertIn("EXIT=7", text)

    def test_shell_tool_cancellation_terminates_child_process_tree(self):
        cancel = threading.Event()
        timer = threading.Timer(0.25, cancel.set)
        timer.start()
        try:
            ok, text = self.call(
                "shell_tool", context=ToolContext(cancel_event=cancel),
                argv=[sys.executable, "-c", "import time; time.sleep(30)"],
                timeout=60,
            )
        finally:
            timer.cancel()

        self.assertFalse(ok)
        self.assertIn("abgebrochen", text)
        self.assertIn("Prozessbaum", text)

    def test_shell_tool_timeout_terminates_process_and_reports_limit(self):
        started = time.monotonic()
        ok, text = self.call(
            "shell_tool", argv=[sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
            timeout=1,
        )

        self.assertFalse(ok)
        self.assertIn("Zeitlimit von 1s", text)
        self.assertIn("ready", text)
        self.assertLess(time.monotonic() - started, 4)

    def test_shell_tool_uses_workspace_working_directory_and_rejects_escape(self):
        expected = Path(self.temp.name, "src").resolve()
        ok, text = self.call(
            "shell_tool", cwd="src",
            argv=[sys.executable, "-c", "import os; print(os.getcwd())"],
        )
        self.assertTrue(ok, text)
        self.assertIn(str(expected), text)

        ok, text = self.call(
            "shell_tool", cwd="..",
            argv=[sys.executable, "-c", "pass"],
        )
        self.assertFalse(ok)

    def test_shell_argv_rejects_invalid_shapes_and_conflicting_input(self):
        for args in (
            {"argv": []},
            {"argv": ["python", 3]},
            {"argv": ["python", "bad\x00arg"]},
            {"argv": ["python"], "command": "python --version"},
            {"argv": ["python"], "timeout": 301},
        ):
            with self.subTest(args=args):
                ok, _ = self.call("shell_tool", **args)
                self.assertFalse(ok)

    def test_shell_test_runner_command_points_to_dedicated_tool(self):
        ok, text = self.call("shell_tool", command="run_tests")

        self.assertFalse(ok)
        self.assertIn("run_tests-Werkzeug", text)

    def test_missing_unix_command_on_windows_suggests_native_tools(self):
        with patch("platform_tools.os.name", "nt"), patch(
            "platform_tools.shutil.which", return_value=None,
        ):
            ok, text = self.call("shell_tool", command="ls -la")

        self.assertFalse(ok)
        self.assertIn("Windows", text)
        self.assertIn("list_dir", text)

    def test_shell_tool_reports_nonzero_exit_with_output(self):
        (Path(self.temp.name) / "fails.py").write_text(
            "import sys\nprint('diagnostic')\nsys.exit(7)\n", encoding="utf-8",
        )
        ok, text = self.call("shell_tool", command="python fails.py")
        self.assertFalse(ok)
        self.assertIn("diagnostic", text)
        self.assertIn("EXIT=7", text)

    def test_shell_tool_separates_and_saves_stdout_and_stderr(self):
        ok, text = self.call("shell_tool", argv=[
            sys.executable, "-c",
            "import sys; print('out-marker'); print('err-marker', file=sys.stderr)",
        ])
        self.assertTrue(ok, text)
        self.assertIn("STDOUT:", text)
        self.assertIn("out-marker", text.split("STDERR:", 1)[0])
        self.assertIn("STDERR:", text)
        self.assertIn("err-marker", text.split("STDERR:", 1)[1])
        paths = re.findall(r"(?:stdout|stderr)_artifact=([^\r\n]+)", text)
        self.assertEqual(len(paths), 2)
        self.assertIn("out-marker", self.ws.resolve(paths[0]).read_text(encoding="utf-8"))
        self.assertIn("err-marker", self.ws.resolve(paths[1]).read_text(encoding="utf-8"))

    def test_shell_artifacts_bound_each_stream_and_report_truncation(self):
        import platform_tools

        with patch.object(platform_tools, "MAX_SHELL_ARTIFACT_BYTES", 1024):
            ok, text = self.call("shell_tool", argv=[
                sys.executable, "-c",
                "import sys; sys.stdout.write('o'*12000); sys.stderr.write('e'*12000)",
            ])
        self.assertTrue(ok, text)
        wrapped = json.loads(text)
        preview = wrapped["preview"] + "\n" + wrapped.get("tail_preview", "")
        self.assertIn("stdout=true stderr=true", preview)
        paths = re.findall(r"(?:stdout|stderr)_artifact=([^\r\n]+)", preview)
        self.assertEqual(len(paths), 2)
        self.assertEqual(self.ws.resolve(paths[0]).stat().st_size, 1024)
        self.assertEqual(self.ws.resolve(paths[1]).stat().st_size, 1024)
        self.assertIn("artifact stores first 1024 bytes", wrapped["diagnostic_preview"])

    def test_shell_stdout_artifact_is_written_while_process_runs(self):
        result = []
        worker = threading.Thread(target=lambda: result.append(self.call(
            "shell_tool", argv=[
                sys.executable, "-c",
                "import time; print('early-output', flush=True); time.sleep(0.8)",
            ],
        )))
        worker.start()
        deadline = time.monotonic() + 3
        streamed = False
        while time.monotonic() < deadline:
            artifacts = list((Path(self.temp.name) / ".infliction" / "platform"
                              / "command-runs").glob("*/stdout.log"))
            if artifacts and any("early-output" in path.read_text(encoding="utf-8")
                                 for path in artifacts):
                streamed = True
                break
            time.sleep(0.025)
        worker.join(timeout=5)
        self.assertTrue(streamed)
        self.assertFalse(worker.is_alive())
        self.assertTrue(result[0][0], result[0][1])

    def test_shell_tool_passes_stdin_to_workspace_cli(self):
        probe = Path(self.temp.name) / "stdin_probe.py"
        probe.write_text(
            "import sys\nprint(sys.stdin.read(), end='')\n", encoding="utf-8",
        )

        ok, text = self.call(
            "shell_tool", command="python stdin_probe.py", stdin_text="add\nMy Book\n",
        )

        self.assertTrue(ok, text)
        self.assertIn("add\nMy Book", text)

    def test_git_without_repo_is_a_clean_error(self):
        ok, text = self.call("git_tool", action="status")
        if shutil.which("git") is None:
            self.skipTest("git nicht installiert")
        self.assertIsInstance(ok, bool)
        self.assertTrue(text)
        ok, text = self.call("git_tool", action="commit", message="x")
        self.assertFalse(ok)
        self.assertIn("confirm", text)

    def test_process_list_and_system_env_redaction(self):
        ok, text = self.call("process_tool", action="list")
        self.assertTrue(ok, text)
        self.assertIn("Verfolgte Prozesse", text)
        ok, text = self.call("system_tool", action="info")
        self.assertTrue(ok)
        self.assertIn("Python:", text)
        ok, _ = self.call("system_tool", action="env_set", name="API_KEY", value="supersecret")
        self.assertTrue(ok)
        ok, text = self.call("system_tool", action="env_list")
        self.assertTrue(ok)
        self.assertIn("***", text)
        self.assertNotIn("supersecret", text)

    def test_project_environment_variables_reach_foreground_commands(self):
        ok, result = self.call(
            "system_tool", action="env_set", name="INFLICTION_ENV_PROBE", value="project-value",
        )
        self.assertTrue(ok, result)
        ok, result = self.call("shell_tool", argv=[
            sys.executable, "-c",
            "import os; print(os.environ.get('INFLICTION_ENV_PROBE', 'missing'))",
        ])
        self.assertTrue(ok, result)
        self.assertIn("project-value", result)

    def test_virtual_environment_create_list_use_and_remove(self):
        ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertTrue(ok, result)
        self.assertTrue((Path(self.temp.name) / ".venv" / "pyvenv.cfg").is_file())
        ok, result = self.call("environment_tool", action="venv_list")
        self.assertTrue(ok, result)
        self.assertIn(".venv", result)
        ok, result = self.call(
            "shell_tool", argv=["python", "-c", "import sys; print(sys.prefix)"],
            venv_path=".venv",
        )
        self.assertTrue(ok, result)
        self.assertIn(str((Path(self.temp.name) / ".venv").resolve()), result)
        ok, result = self.call("environment_tool", action="venv_remove", path=".venv")
        self.assertTrue(ok, result)
        self.assertFalse((Path(self.temp.name) / ".venv").exists())

    def test_background_process_uses_workspace_venv_and_working_directory(self):
        import platform_tools

        ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertTrue(ok, result)
        state_path = Path(self.temp.name) / "global" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path):
            ok, result = self.call(
                "process_tool", action="start", cwd="src", venv_path=".venv",
                argv=["python", "-c", "import os,sys; print(sys.prefix); print(os.getcwd())"],
            )
            self.assertTrue(ok, result)
            process_id = result.split()[1]
            output = ""
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                ok, output = self.call("process_tool", action="output", process_id=process_id)
                if str((Path(self.temp.name) / ".venv").resolve()) in output:
                    break
                time.sleep(0.05)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                global_record = platform_tools._load_owned_processes().get(process_id, {})
                local_record = platform_tools._load_persistent_records(
                    self.ws, "processes", "Workspace-Prozessregistrierung",
                ).get(process_id, {})
                if "exit_code" in global_record and "exit_code" in local_record:
                    break
                time.sleep(0.05)
            self.assertIn("exit_code", global_record)
            self.assertIn("exit_code", local_record)
        self.assertIn(str((Path(self.temp.name) / ".venv").resolve()), output)
        self.assertIn(str((Path(self.temp.name) / "src").resolve()), output)

    def test_background_process_output_log_is_bounded_and_keeps_draining(self):
        import json
        import platform_tools

        state_path = Path(self.temp.name) / "global" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path):
            ok, result = self.call(
                "process_tool", action="start",
                argv=[sys.executable, "-c",
                      "import sys; sys.stdout.buffer.write(b'A'*(6*1024*1024)); "
                      "sys.stdout.buffer.write(b'FINAL_MARKER')"],
            )
            self.assertTrue(ok, result)
            process_id = result.split()[1]
            output = ""
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                ok, output = self.call("process_tool", action="output", process_id=process_id)
                if "OUTPUT TRUNCATED" in output:
                    break
                time.sleep(0.05)
            records = platform_tools._load_owned_processes()
            log_path = Path(records[process_id]["log_path"])

        self.assertIn("OUTPUT TRUNCATED", output)
        self.assertLessEqual(log_path.stat().st_size, platform_tools.MAX_PROCESS_LOG_BYTES)
        psutil = __import__("psutil")
        try:
            proc = psutil.Process(int(process_id))
            proc.wait(timeout=10)
        except psutil.NoSuchProcess:
            pass

    def test_background_process_persists_exit_code_and_finish_time(self):
        import platform_tools

        state_path = Path(self.temp.name) / "global" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path):
            ok, result = self.call(
                "process_tool", action="start",
                argv=[sys.executable, "-c", "raise SystemExit(7)"],
            )
            self.assertTrue(ok, result)
            process_id = result.split()[1]
            deadline = time.monotonic() + 5
            records = {}
            while time.monotonic() < deadline:
                records = platform_tools._load_owned_processes()
                if records.get(process_id, {}).get("exit_code") == 7:
                    break
                time.sleep(0.05)
            self.assertEqual(records.get(process_id, {}).get("exit_code"), 7)
            self.assertTrue(records[process_id].get("finished_at"))
            ok, status = self.call("process_tool", action="monitor")
        self.assertTrue(ok, status)
        self.assertIn("exit_code", status.casefold())
        self.assertIn("7", status)

    def test_virtual_environment_management_rejects_escape_and_non_venv_paths(self):
        ok, result = self.call("environment_tool", action="venv_create", path="../outside")
        self.assertFalse(ok)
        ok, result = self.call("environment_tool", action="venv_remove", path="src")
        self.assertFalse(ok)
        self.assertTrue((Path(self.temp.name) / "src").is_dir())

    def test_virtual_environment_creation_rolls_back_partial_failure(self):
        with patch("platform_tools.subprocess.run", side_effect=OSError("runtime missing")):
            ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertFalse(ok)
        self.assertIn("runtime missing", result)
        self.assertFalse((Path(self.temp.name) / ".venv").exists())

    def test_virtual_environment_creation_preserves_existing_target(self):
        target = Path(self.temp.name) / ".venv"
        target.mkdir()
        marker = target / "keep.txt"
        marker.write_text("existing", encoding="utf-8")
        ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertFalse(ok)
        self.assertIn("existiert bereits", result)
        self.assertEqual(marker.read_text(encoding="utf-8"), "existing")

    def test_active_virtual_environment_is_used_by_default_and_can_be_cleared(self):
        ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertTrue(ok, result)
        ok, result = self.call("environment_tool", action="venv_activate", path=".venv")
        self.assertTrue(ok, result)

        ok, output = self.call("shell_tool", argv=[
            "python", "-c", "import sys; print(sys.prefix)",
        ])
        self.assertTrue(ok, output)
        self.assertIn(str((Path(self.temp.name) / ".venv").resolve()), output)

        ok, result = self.call("environment_tool", action="venv_list")
        self.assertTrue(ok, result)
        listing = json.loads(result)
        self.assertEqual(listing["active"], ".venv")
        self.assertTrue(next(row for row in listing["environments"] if row["path"] == ".venv")["active"])

        ok, result = self.call("environment_tool", action="venv_deactivate")
        self.assertTrue(ok, result)
        ok, output = self.call("shell_tool", argv=[
            "python", "-c", "import sys; print(sys.prefix)",
        ])
        self.assertTrue(ok, output)
        self.assertNotIn(str((Path(self.temp.name) / ".venv").resolve()), output)

    def test_active_virtual_environment_resolves_its_own_python_tools(self):
        from platform_tools import _workspace_executable

        ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertTrue(ok, result)
        expected = Path(self.temp.name) / ".venv" / "Scripts" / "pip.exe"
        self.assertEqual(_workspace_executable(self.ws, "pip", ".venv"), str(expected))

    def test_removing_active_virtual_environment_clears_selection(self):
        self.assertTrue(self.call("environment_tool", action="venv_create", path=".venv")[0])
        self.assertTrue(self.call("environment_tool", action="venv_activate", path=".venv")[0])
        ok, result = self.call("environment_tool", action="venv_remove", path=".venv")
        self.assertTrue(ok, result)
        ok, result = self.call("environment_tool", action="venv_list")
        self.assertTrue(ok, result)
        self.assertEqual(json.loads(result)["active"], "")

    @unittest.skipUnless(os.name == "nt", "ConPTY ist nur unter Windows verfuegbar")
    def test_interactive_terminal_round_trip_logs_and_closes_owned_process(self):
        from platform_tools import _TERMINAL_SESSIONS

        import json
        from platform_tools import _load_owned_processes

        ok, result = self.call("process_tool", action="terminal_start", argv=[
            sys.executable, "-u", "-c",
            "import sys; print('NAME?', flush=True); name=input(); print('GOT:'+name, flush=True)",
        ])
        self.assertTrue(ok, result)
        started = json.loads(result)
        session_id = started["session_id"]
        try:
            offset = 0
            captured = ""
            deadline = time.monotonic() + 5
            while "NAME?" not in captured and time.monotonic() < deadline:
                ok, result = self.call(
                    "process_tool", action="terminal_read", process_id=session_id,
                    offset=offset, limit=3000, wait_ms=200,
                )
                self.assertTrue(ok, result)
                prompt = json.loads(result)
                captured += prompt["output"]
                offset = prompt["next_offset"]
                if "NAME?" not in captured:
                    time.sleep(0.05)
            self.assertIn("NAME?", captured)
            ok, result = self.call(
                "process_tool", action="terminal_write", process_id=session_id,
                input_text="Ada Lovelace\r\n",
            )
            self.assertTrue(ok, result)
            response_output = ""
            deadline = time.monotonic() + 5
            while "GOT:Ada Lovelace" not in response_output and time.monotonic() < deadline:
                ok, result = self.call(
                    "process_tool", action="terminal_read", process_id=session_id,
                    offset=offset, limit=3000, wait_ms=200,
                )
                self.assertTrue(ok, result)
                response = json.loads(result)
                response_output += response["output"]
                offset = response["next_offset"]
                if "GOT:Ada Lovelace" not in response_output:
                    time.sleep(0.05)
            self.assertIn("GOT:Ada Lovelace", response_output)
            exit_deadline = time.monotonic() + 2
            while response["alive"] and time.monotonic() < exit_deadline:
                ok, result = self.call(
                    "process_tool", action="terminal_read", process_id=session_id,
                    offset=offset, limit=3000, wait_ms=100,
                )
                self.assertTrue(ok, result)
                response = json.loads(result)
                offset = response["next_offset"]
            self.assertFalse(response["alive"])
            self.assertEqual(response["exit_code"], 0)
            log_path = self.ws.resolve(started["log_path"])
            self.assertTrue(log_path.is_file())
            self.assertIn("GOT:Ada Lovelace", log_path.read_text(encoding="utf-8"))
            session = _TERMINAL_SESSIONS[session_id]
            pty_reader_thread = session["pty"]._thread
            output_reader_thread = session["reader"]
            ok, result = self.call(
                "process_tool", action="terminal_close", process_id=session_id,
            )
            self.assertTrue(ok, result)
            self.assertFalse(pty_reader_thread.is_alive())
            self.assertFalse(output_reader_thread.is_alive())
            self.assertNotIn(session_id, _load_owned_processes())
        finally:
            self.call("process_tool", action="terminal_close", process_id=session_id)

    @unittest.skipUnless(os.name == "nt", "ConPTY ist nur unter Windows verfuegbar")
    def test_interactive_terminal_uses_active_workspace_virtual_environment(self):
        ok, result = self.call("environment_tool", action="venv_create", path=".venv")
        self.assertTrue(ok, result)
        ok, result = self.call("environment_tool", action="venv_activate", path=".venv")
        self.assertTrue(ok, result)
        ok, result = self.call("process_tool", action="terminal_start", argv=[
            "python", "-u", "-c", "import sys; print(sys.prefix, flush=True)",
        ])
        self.assertTrue(ok, result)
        session_id = json.loads(result)["session_id"]
        try:
            output = ""
            offset = 0
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                ok, result = self.call(
                    "process_tool", action="terminal_read", process_id=session_id,
                    offset=offset, limit=3000, wait_ms=200,
                )
                self.assertTrue(ok, result)
                page = json.loads(result)
                output += page["output"]
                offset = page["next_offset"]
                if str((Path(self.temp.name) / ".venv").resolve()) in output:
                    break
            self.assertIn(str((Path(self.temp.name) / ".venv").resolve()), output)
        finally:
            self.call("process_tool", action="terminal_close", process_id=session_id)

    @unittest.skipUnless(os.name == "nt", "ConPTY ist nur unter Windows verfuegbar")
    def test_terminal_close_cleans_session_left_by_backend_restart(self):
        from platform_tools import _TERMINAL_LOCK, _TERMINAL_SESSIONS

        ok, result = self.call("process_tool", action="terminal_start", argv=[
            sys.executable, "-u", "-c", "import time; time.sleep(60)",
        ])
        self.assertTrue(ok, result)
        session_id = json.loads(result)["session_id"]
        with _TERMINAL_LOCK:
            session = _TERMINAL_SESSIONS.pop(session_id)
        try:
            ok, result = self.call(
                "process_tool", action="terminal_close", process_id=session_id,
            )
            self.assertTrue(ok, result)
            self.assertFalse(session["pty"].isalive())
        finally:
            session["stop_reader"].set()
            try:
                session["pty"].close(force=True)
            except Exception:
                pass
            reader = session.get("reader")
            if reader:
                reader.join(timeout=2)

    @unittest.skipUnless(os.name == "nt", "ConPTY ist nur unter Windows verfuegbar")
    def test_terminal_list_resize_and_workspace_shutdown_use_the_session_root(self):
        import json
        from platform_tools import _TERMINAL_LOCK, _TERMINAL_SESSIONS, shutdown_tracked_processes

        ok, result = self.call("process_tool", action="terminal_start", cwd="src", argv=[
            sys.executable, "-u", "-c", "import time; time.sleep(60)",
        ])
        self.assertTrue(ok, result)
        session_id = json.loads(result)["session_id"]
        try:
            ok, result = self.call(
                "process_tool", action="terminal_resize", process_id=session_id,
                rows=32, cols=110,
            )
            self.assertTrue(ok, result)
            ok, result = self.call("process_tool", action="terminal_list")
            self.assertTrue(ok, result)
            sessions = json.loads(result)["sessions"]
            session_row = next(row for row in sessions if row["session_id"] == session_id)
            self.assertEqual(session_row["cwd"], str((Path(self.temp.name) / "src")))
            with _TERMINAL_LOCK:
                session = _TERMINAL_SESSIONS[session_id]
            shutdown_tracked_processes(self.ws)
            self.assertFalse(session["pty"].isalive())
        finally:
            self.call("process_tool", action="terminal_close", process_id=session_id)

    @unittest.skipUnless(os.name == "nt", "ConPTY ist nur unter Windows verfuegbar")
    def test_interactive_cmd_keeps_environment_and_directory_between_commands(self):
        cmd = shutil.which("cmd.exe")
        if not cmd:
            self.skipTest("cmd.exe nicht gefunden")
        ok, result = self.call(
            "process_tool", action="terminal_start", cwd="src", argv=[cmd, "/Q"],
        )
        self.assertTrue(ok, result)
        session_id = json.loads(result)["session_id"]
        try:
            ok, result = self.call(
                "process_tool", action="terminal_write", process_id=session_id,
                input_text="set INF_SESSION_VALUE=kept\r\ncd\r\necho VALUE:%INF_SESSION_VALUE%\r\n",
            )
            self.assertTrue(ok, result)
            offset = 0
            output = ""
            deadline = time.monotonic() + 5
            while "VALUE:kept" not in output and time.monotonic() < deadline:
                ok, result = self.call(
                    "process_tool", action="terminal_read", process_id=session_id,
                    offset=offset, limit=3000, wait_ms=200,
                )
                self.assertTrue(ok, result)
                chunk = json.loads(result)
                output += chunk["output"]
                offset = chunk["next_offset"]
                if "VALUE:kept" not in output:
                    time.sleep(0.05)
            self.assertIn("VALUE:kept", output)
            self.assertIn(str(Path(self.temp.name) / "src"), output)
        finally:
            self.call("process_tool", action="terminal_close", process_id=session_id)

    def test_shutdown_stops_only_processes_owned_by_infliction(self):
        import sys
        from platform_tools import _save_owned_processes, shutdown_tracked_processes

        class OwnedProcess:
            def __init__(self, pid, created, cmdline):
                self.pid = pid
                self._created = created
                self._cmdline = cmdline
                self.terminated = False

            def create_time(self):
                return self._created

            def cmdline(self):
                return self._cmdline

            def children(self, recursive=False):
                return []

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

            def is_running(self):
                return False

        owned = OwnedProcess(1234, 1_800_000_000.0, ["python.exe", "worker.py"])
        unrelated = OwnedProcess(5678, 1_800_000_000.0, ["python.exe", "other.py"])
        processes = {1234: owned, 5678: unrelated}
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: processes[pid],
            wait_procs=lambda items, timeout=None: (items, []),
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=type("AccessDenied", (Exception,), {}),
            TimeoutExpired=type("TimeoutExpired", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(1_800_000_000.0))
        global_path = state_path
        with patch("platform_tools._owned_processes_path", return_value=global_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({
                "1234": {"command": "python worker.py", "started": started},
                "5678": {"command": "python worker.py", "started": started},
            })
            stopped = shutdown_tracked_processes(self.ws)

        self.assertEqual(stopped, ["1234"])
        self.assertTrue(owned.terminated)
        self.assertFalse(unrelated.terminated)
        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8")), {})

    def test_process_stop_refuses_a_reused_pid(self):
        import sys
        from platform_tools import _save_owned_processes

        class Process:
            terminated = False
            def create_time(self): return 2_000_000_000.0
            def exe(self): return "C:/tools/worker.exe"
            def terminate(self): self.terminated = True

        process = Process()
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: process,
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=type("AccessDenied", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe",
            }})

            ok, message = self.call("process_tool", action="stop", process_id="1234")

        self.assertFalse(ok)
        self.assertIn("nicht mehr derselbe Prozess", message)
        self.assertFalse(process.terminated)

    def test_process_stop_terminates_and_waits_for_the_owned_process_tree(self):
        import sys
        from platform_tools import _save_owned_processes

        class Process:
            def __init__(self, pid):
                self.pid = pid
                self.terminated = False
                self.killed = False
                self.waited = False
            def create_time(self): return 1_800_000_000.0
            def exe(self): return "C:/tools/worker.exe"
            def children(self, recursive=False): return [child]
            def terminate(self): self.terminated = True
            def kill(self): self.killed = True

        parent = Process(1234)
        child = Process(1235)
        parent.children = lambda recursive=False: [child]
        waited = []
        wait_count = 0
        def wait_procs(items, timeout=None):
            nonlocal wait_count
            waited.extend(items)
            wait_count += 1
            return ([], list(items)) if wait_count == 1 else (items, [])
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: parent,
            wait_procs=wait_procs,
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=type("AccessDenied", (Exception,), {}),
            TimeoutExpired=type("TimeoutExpired", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe",
            }})

            ok, message = self.call("process_tool", action="stop", process_id="1234")

        self.assertTrue(ok, message)
        self.assertTrue(parent.terminated)
        self.assertTrue(child.terminated)
        self.assertTrue(parent.killed)
        self.assertTrue(child.killed)
        self.assertIn(parent, waited)
        self.assertIn(child, waited)

    def test_process_stop_keeps_tracking_when_process_tree_survives_kill(self):
        import sys
        from platform_tools import _load_owned_processes, _save_owned_processes

        class Process:
            def create_time(self): return 1_800_000_000.0
            def exe(self): return "C:/tools/worker.exe"
            def children(self, recursive=False): return []
            def terminate(self): pass
            def kill(self): pass

        process = Process()
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: process,
            wait_procs=lambda items, timeout=None: ([], list(items)),
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=type("AccessDenied", (Exception,), {}),
            TimeoutExpired=type("TimeoutExpired", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe",
            }})

            ok, message = self.call("process_tool", action="stop", process_id="1234")
            remaining = _load_owned_processes()

        self.assertFalse(ok)
        self.assertIn("blieb", message)
        self.assertIn("1234", remaining)

    def test_process_stop_does_not_terminate_when_child_enumeration_is_denied(self):
        import sys
        from platform_tools import _save_owned_processes

        class AccessDenied(Exception):
            pass

        class Process:
            terminated = False
            def create_time(self): return 1_800_000_000.0
            def exe(self): return "C:/tools/worker.exe"
            def children(self, recursive=False): raise AccessDenied()
            def terminate(self): self.terminated = True

        process = Process()
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: process,
            wait_procs=lambda items, timeout=None: (items, []),
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=AccessDenied,
            TimeoutExpired=type("TimeoutExpired", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe",
            }})

            ok, message = self.call("process_tool", action="stop", process_id="1234")

        self.assertFalse(ok)
        self.assertIn("Kindprozess", message)
        self.assertFalse(process.terminated)

    def test_process_start_keeps_workspace_registry_local(self):
        import sys
        from platform_tools import _load_owned_processes, _save_owned_processes

        class StartedProcess:
            pid = 4321

        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch("platform_tools.shutil.which", return_value="C:/Python/python.exe"), \
                patch("platform_tools.subprocess.Popen", return_value=StartedProcess()):
            _save_owned_processes({"1111": {
                "command": "python old.py", "started": "2026-11-27 10:00:00",
            }})

            ok, message = self.call("process_tool", action="start", command="python -V")
            workspace_records = json.loads(
                (Path(self.temp.name) / ".infliction" / "platform" / "processes.json")
                .read_text(encoding="utf-8")
            )
            global_records = _load_owned_processes()

        self.assertTrue(ok, message)
        self.assertEqual(set(workspace_records), {"4321"})
        self.assertEqual(set(global_records), {"1111", "4321"})

    def test_shutdown_keeps_global_process_records_out_of_workspace_registry(self):
        import sys
        from platform_tools import _load_owned_processes, _save_owned_processes, shutdown_tracked_processes

        class AccessDenied(Exception):
            pass

        class Process:
            def create_time(self): raise AccessDenied()

        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: Process(),
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=AccessDenied,
        )
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe",
            }})

            stopped = shutdown_tracked_processes(self.ws)
            workspace_records = json.loads(
                (Path(self.temp.name) / ".infliction" / "platform" / "processes.json")
                .read_text(encoding="utf-8")
            )
            global_records = _load_owned_processes()

        self.assertEqual(stopped, [])
        self.assertEqual(workspace_records, {})
        self.assertIn("1234", global_records)

    def test_process_start_stops_child_if_global_registration_fails(self):
        class StartedProcess:
            pid = 4321
            terminated = False
            waited = False
            def terminate(self): self.terminated = True
            def wait(self, timeout=None): self.waited = True; return 0

        process = StartedProcess()
        with patch("platform_tools.shutil.which", return_value="C:/Python/python.exe"), \
                patch("platform_tools.subprocess.Popen", return_value=process), \
                patch("platform_tools._save_owned_processes", side_effect=OSError("disk full")):
            ok, message = self.call("process_tool", action="start", command="python -V")

        self.assertFalse(ok)
        self.assertIn("Prozessfehler", message)
        self.assertTrue(process.terminated)
        self.assertTrue(process.waited)

    def test_process_monitor_lists_descendants_and_marks_orphaned_jobs(self):
        import sys
        from platform_tools import _save_owned_processes

        class NoSuchProcess(Exception):
            pass

        class Process:
            def __init__(self, pid, created, executable, children=()):
                self.pid = pid
                self._created = created
                self._executable = executable
                self._children = list(children)
                self.terminated = False
            def create_time(self): return self._created
            def exe(self): return self._executable
            def children(self, recursive=False): return self._children
            def name(self): return Path(self._executable).name
            def terminate(self): self.terminated = True

        child = Process(1235, 1_800_000_001.0, "C:/tools/child.exe")
        root = Process(1234, 1_800_000_000.0, "C:/tools/worker.exe", [child])
        processes = {1234: root}
        def get_process(pid):
            if pid not in processes:
                raise NoSuchProcess()
            return processes[pid]
        fake_psutil = types.SimpleNamespace(
            Process=get_process,
            NoSuchProcess=NoSuchProcess,
            AccessDenied=type("AccessDenied", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe", "owner_pid": 777,
                "owner_created_at": 1_700_000_000.0,
            }})

            ok, message = self.call("process_tool", action="monitor")

        self.assertTrue(ok, message)
        self.assertIn("verwaist", message.casefold())
        self.assertIn("1235", message)
        self.assertFalse(root.terminated)

    def test_process_monitor_does_not_label_live_owner_as_orphan_on_denied_child_list(self):
        import sys
        from platform_tools import _save_owned_processes

        class AccessDenied(Exception):
            pass

        class Process:
            def __init__(self, created, executable="C:/tools/worker.exe"):
                self._created = created
                self._executable = executable
            def create_time(self): return self._created
            def exe(self): return self._executable
            def children(self, recursive=False): raise AccessDenied()

        root = Process(1_800_000_000.0)
        owner = Process(1_700_000_000.0, "C:/Infliction/backend.exe")
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: {1234: root, 777: owner}[pid],
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=AccessDenied,
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": 1_800_000_000.0,
                "executable": "C:/tools/worker.exe", "owner_pid": 777,
                "owner_created_at": 1_700_000_000.0,
            }})

            ok, message = self.call("process_tool", action="monitor")

        self.assertTrue(ok, message)
        self.assertIn("läuft", message)
        self.assertIn("nicht prüfbar", message)
        self.assertNotIn("verwaist", message.casefold())

    def test_process_monitor_reports_cpu_memory_and_runtime_per_job(self):
        import sys
        from platform_tools import _save_owned_processes

        class NoSuchProcess(Exception):
            pass

        class CpuTimes:
            user = 12.0
            system = 3.0

        class Memory:
            rss = 32 * 1024 * 1024

        class Process:
            def __init__(self, pid, created, executable, children=()):
                self.pid = pid
                self._created = created
                self._executable = executable
                self._children = list(children)
            def create_time(self): return self._created
            def exe(self): return self._executable
            def children(self, recursive=False): return self._children
            def name(self): return Path(self._executable).name
            def cpu_times(self): return CpuTimes()
            def memory_info(self): return Memory()

        now = time.time()
        child = Process(1235, now - 90, "C:/tools/child.exe")
        root = Process(1234, now - 120, "C:/tools/worker.exe", [child])
        def get_process(pid):
            if pid == 1234:
                return root
            raise NoSuchProcess()
        fake_psutil = types.SimpleNamespace(
            Process=get_process,
            NoSuchProcess=NoSuchProcess,
            AccessDenied=type("AccessDenied", (Exception,), {}),
        )
        state_path = Path(self.temp.name) / "app-data" / "owned_processes.json"
        from worker_memory_monitor import WORKER_MEMORY_MONITOR

        WORKER_MEMORY_MONITOR.reset()
        with patch("platform_tools._owned_processes_path", return_value=state_path), \
                patch.dict(sys.modules, {"psutil": fake_psutil}):
            _save_owned_processes({"1234": {
                "command": "worker.exe", "created_at": now - 120,
                "executable": "C:/tools/worker.exe", "owner_pid": 777,
                "owner_created_at": now - 3600,
            }})

            ok, message = self.call("process_tool", action="monitor")

        self.assertTrue(ok, message)
        self.assertIn("cpu", message.casefold())
        self.assertIn("ram", message.casefold())
        self.assertIn("laufzeit", message.casefold())
        self.assertIn("64.0 MiB", message)
        worker = next(
            (row for row in WORKER_MEMORY_MONITOR.status()["workers"]
             if row["worker_id"] == "process:1234"), None,
        )
        self.assertIsNotNone(worker)
        self.assertEqual(worker["peak_rss_bytes"], 64 * 1024 * 1024)
        self.assertEqual(worker["kind"], "process")

    def test_task_queue_dependencies_priority_and_completion(self):
        for title in ["Basis", "Folge", "Dringend"]:
            ok, _ = self.call("task_tool", action="add", title=title)
            self.assertTrue(ok)
        self.call("task_tool", action="add", title="Warten", deps='["T0001"]', priority="low")
        ok, text = self.call("task_tool", action="next")
        self.assertTrue(ok)
        self.assertIn("T0003", text)
        self.call("task_tool", action="done", task_id="T0001")
        ok, text = self.call("task_tool", action="next")
        self.assertIn("T0004", text)
        ok, text = self.call("task_tool", action="list", task_id="T0004")
        self.assertIn("Warten", text)
        ok, text = self.call("task_tool", action="graph")
        self.assertTrue(ok)
        self.assertIn("flowchart LR", text)
        self.assertIn("T0001 --> T0004", text)

    def test_task_completion_metrics_require_verified_acceptance_evidence(self):
        events = [{
            "event": "tool_finished", "run_id": "run-1", "step_id": "step-1",
            "task_id": "T0001", "tool_name": "write_file", "ok": True,
            "status": "completed", "output_preview": "Report saved",
        }]
        context = self.evidence_context(events, run_id="run-1", task_id="T0001")
        ok, created = self.call(
            "task_tool", action="add", title="Verified report",
            requirements='["Create report"]',
            acceptance_criteria=(
                '[{"text":"Report is saved","verification":'
                '{"tool":"write_file","contains":"Report saved"}}]'
            ), context=context,
        )
        self.assertTrue(ok, created)
        ok, verified = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence="Report saved", context=context,
        )
        self.assertTrue(ok, verified)
        self.assertTrue(self.call(
            "task_tool", action="done", task_id="T0001", context=context,
        )[0])

        context.task_id = ""
        ok, created = self.call(
            "task_tool", action="add", title="Open report",
            requirements='["Create report"]',
            acceptance_criteria=(
                '[{"text":"Report is saved","verification":'
                '{"tool":"write_file","contains":"Report saved"}}]'
            ), context=context,
        )
        self.assertTrue(ok, created)
        ok, created = self.call(
            "task_tool", action="add", title="Unverified done report",
            requirements='["Create report"]',
            acceptance_criteria=(
                '[{"text":"Report is saved","verification":'
                '{"tool":"write_file","contains":"Report saved"}}]'
            ), context=context,
        )
        self.assertTrue(ok, created)
        unverified_id = created.split()[1]
        task_state_path = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        task_state = json.loads(task_state_path.read_text(encoding="utf-8"))
        task_state[unverified_id]["status"] = "done"
        task_state_path.write_text(json.dumps(task_state), encoding="utf-8")
        self.call("task_tool", action="add", title="Untracked note")

        ok, raw = self.call("task_tool", action="completion_metrics", context=context)

        self.assertTrue(ok, raw)
        metrics = json.loads(raw)
        self.assertEqual(metrics["eligible_tasks"], 3)
        self.assertEqual(metrics["verified_completed"], 1)
        self.assertEqual(metrics["done_unverified"], 1)
        self.assertEqual(metrics["not_completed"], 1)
        self.assertEqual(metrics["completion_rate_percent"], 33.33)

    def test_task_queue_list_is_paginatable_without_skipping_or_repeating_rows(self):
        for title in ["One", "Two", "Three", "Four", "Five"]:
            ok, _ = self.call("task_tool", action="add", title=title)
            self.assertTrue(ok)

        ok, first_page = self.call("task_tool", action="list", limit=2, offset=0)
        self.assertTrue(ok, first_page)
        page_metadata = json.loads(first_page.splitlines()[0])
        self.assertRegex(page_metadata["snapshot"], r"^[0-9a-f]{24}$")
        ok, second_page = self.call(
            "task_tool", action="list", limit=2, offset=2,
            snapshot=page_metadata["snapshot"],
        )
        self.assertTrue(ok, second_page)
        ok, last_page = self.call(
            "task_tool", action="list", limit=2, offset=4,
            snapshot=page_metadata["snapshot"],
        )
        self.assertTrue(ok, last_page)

        self.assertIn('"next_offset": 2', first_page)
        self.assertIn('"more": true', first_page)
        self.assertIn("T0001", first_page)
        self.assertIn("T0002", first_page)
        self.assertNotIn("T0003", first_page)
        self.assertIn('"next_offset": 4', second_page)
        self.assertIn("T0003", second_page)
        self.assertIn("T0004", second_page)
        self.assertNotIn("T0002", second_page)
        self.assertIn('"more": false', last_page)
        self.assertIn("T0005", last_page)
        self.assertNotIn("T0004", last_page)
    def test_task_queue_pagination_rejects_a_mutated_snapshot(self):
        for title in ["One", "Two", "Three"]:
            ok, _ = self.call("task_tool", action="add", title=title)
            self.assertTrue(ok)

        ok, first_page = self.call("task_tool", action="list", limit=1, offset=0)
        self.assertTrue(ok, first_page)
        page_metadata = json.loads(first_page.splitlines()[0])
        self.assertTrue(page_metadata["more"])

        ok, _ = self.call("task_tool", action="add", title="Inserted while paging")
        self.assertTrue(ok)
        ok, stale_page = self.call(
            "task_tool", action="list", limit=1, offset=1,
            snapshot=page_metadata["snapshot"],
        )

        self.assertFalse(ok)
        self.assertIn("TASK_QUEUE_CHANGED", stale_page)
        self.assertNotIn("T0002", stale_page)

    def test_corrupt_task_queue_is_preserved_and_mutations_are_rejected(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        queue_path = state_dir / "tasks.json"
        original = b'{"T0001": {broken json'
        queue_path.write_bytes(original)

        ok, result = self.call("task_tool", action="add", title="Must not overwrite")

        self.assertFalse(ok)
        self.assertIn("beschaedigt", result.casefold())
        self.assertEqual(queue_path.read_bytes(), original)
        self.assertEqual(list(state_dir.glob(".tasks.json.*.tmp")), [])

    def test_invalid_task_id_sequence_blocks_task_creation_without_rewrite(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        queue_path = state_dir / "tasks.json"
        sequence_path = state_dir / "task_id_sequence.json"
        queue_original = b"{}"
        queue_path.write_bytes(queue_original)
        invalid_sequences = [
            b'{"next":',
            b'{"next": "invalid"}',
            b'{"next": 0}',
            b'{"next": true}',
            b'{"next": 1.5}',
            b'{"next": "2"}',
        ]
        for original in invalid_sequences:
            with self.subTest(sequence=original):
                sequence_path.write_bytes(original)

                ok, result = self.call(
                    "task_tool", action="add", title="Must preserve ID history",
                )

                self.assertFalse(ok)
                self.assertIn("sequenz", result.casefold())
                self.assertEqual(queue_path.read_bytes(), queue_original)
                self.assertEqual(sequence_path.read_bytes(), original)

    def test_task_queue_recovers_sequence_and_task_after_process_crash(self):
        for crash_after, recovery_path in (
            ("task_state_transaction", "startup"),
            ("task_id_sequence", "scheduler"),
            ("tasks", "task_tool"),
        ):
            with self.subTest(crash_after=crash_after), tempfile.TemporaryDirectory() as root:
                context = multiprocessing.get_context("spawn")
                process = context.Process(
                    target=_crash_task_commit_after_write,
                    args=(root, crash_after),
                )
                process.start()
                process.join(20)
                if process.is_alive():
                    process.terminate()
                    process.join()
                    self.fail("Task-Commit-Prozess beendete sich nach 20 Sekunden nicht.")
                self.assertEqual(process.exitcode, 73)

                workspace = Workspace(root)
                if recovery_path == "startup":
                    from platform_automation import recover_persistent_task_state
                    recovered = recover_persistent_task_state(workspace)
                    self.assertTrue(recovered)
                elif recovery_path == "scheduler":
                    ok, listing = run_tool(
                        workspace, "schedule_tool", {"action": "list"},
                    )
                    self.assertTrue(ok, listing)
                ok, listing = run_tool(
                    workspace, "task_tool", {"action": "list"},
                )
                self.assertTrue(ok, listing)
                self.assertIn("T0001", listing)
                self.assertIn("Crash recovery task", listing)
                state_dir = Path(root) / ".infliction" / "platform"
                sequence = json.loads(
                    (state_dir / "task_id_sequence.json").read_text(encoding="utf-8")
                )
                self.assertEqual(sequence["next"], 2)
                self.assertFalse((state_dir / "task_state_transaction.json").exists())

                created, result = run_tool(
                    Workspace(root), "task_tool",
                    {"action": "add", "title": "Next task"},
                )
                self.assertTrue(created, result)
                self.assertIn("T0002", result)

    def test_corrupt_task_transaction_is_preserved_and_prevents_reads(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        queue_path = state_dir / "tasks.json"
        sequence_path = state_dir / "task_id_sequence.json"
        journal_path = state_dir / "task_state_transaction.json"
        queue_original = b'{"T0007":{"title":"Existing"}}'
        sequence_original = b'{"next":8}'
        journal_original = b'{"version":1,"payload":{"tasks":{}},"sha256":"bad"}'
        queue_path.write_bytes(queue_original)
        sequence_path.write_bytes(sequence_original)
        journal_path.write_bytes(journal_original)

        ok, result = self.call("task_tool", action="list")

        self.assertFalse(ok)
        self.assertIn("Transaktion", result)
        self.assertEqual(queue_path.read_bytes(), queue_original)
        self.assertEqual(sequence_path.read_bytes(), sequence_original)
        self.assertEqual(journal_path.read_bytes(), journal_original)

    def test_task_recovery_preserves_state_changed_after_interrupted_commit(self):
        with tempfile.TemporaryDirectory() as root:
            context = multiprocessing.get_context("spawn")
            process = context.Process(
                target=_crash_task_commit_after_write,
                args=(root, "task_state_transaction"),
            )
            process.start()
            process.join(20)
            if process.is_alive():
                process.terminate()
                process.join()
                self.fail("Task-Commit-Prozess beendete sich nach 20 Sekunden nicht.")
            self.assertEqual(process.exitcode, 73)

            state_dir = Path(root) / ".infliction" / "platform"
            queue_path = state_dir / "tasks.json"
            sequence_path = state_dir / "task_id_sequence.json"
            journal_path = state_dir / "task_state_transaction.json"
            queue_original = b'{"T0009":{"title":"External update"}}'
            sequence_original = b'{"next":10}'
            queue_path.write_bytes(queue_original)
            sequence_path.write_bytes(sequence_original)
            journal_original = journal_path.read_bytes()

            ok, result = run_tool(
                Workspace(root), "task_tool", {"action": "list"},
            )

            self.assertFalse(ok)
            self.assertIn("veraendert", result.casefold())
            self.assertEqual(queue_path.read_bytes(), queue_original)
            self.assertEqual(sequence_path.read_bytes(), sequence_original)
            self.assertEqual(journal_path.read_bytes(), journal_original)

    def test_corrupt_scheduler_state_is_preserved_and_mutations_are_rejected(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        schedule_path = state_dir / "schedule.json"
        original = b'{"daily": {broken json'
        schedule_path.write_bytes(original)

        ok, result = self.call(
            "schedule_tool", action="add", name="daily", every_seconds=60,
        )

        self.assertFalse(ok)
        self.assertIn("beschaedigt", result.casefold())
        self.assertEqual(schedule_path.read_bytes(), original)
        self.assertEqual(list(state_dir.glob(".schedule.json.*.tmp")), [])

    def test_corrupt_workflow_plugin_and_profile_state_is_not_overwritten(self):
        cases = [
            ("workflows", "workflow_tool", {
                "action": "add", "name": "broken",
                "steps": '[{"tool":"glob_files","args":{"pattern":"*.py"}}]',
            }),
            ("plugins", "plugin_tool", {
                "action": "install", "name": "broken",
                "manifest": '{"tools":["glob_files"]}',
            }),
            ("profiles", "profile_tool", {
                "action": "add", "name": "broken", "profile": "{}",
            }),
        ]
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        for state_name, tool, args in cases:
            with self.subTest(state=state_name):
                path = state_dir / f"{state_name}.json"
                original = b'{"existing": {broken json'
                path.write_bytes(original)

                ok, result = self.call(tool, **args)

                self.assertFalse(ok)
                self.assertIn("beschaedigt", result.casefold())
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(list(state_dir.glob(f".{state_name}.json.*.tmp")), [])

    def test_corrupt_cost_configuration_and_ledger_are_not_overwritten(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        cases = [
            ("pricing", b'{"model": {broken json', "set_price"),
            ("cost_ledger", b'[{broken json', "record"),
        ]
        for state_name, original, action in cases:
            with self.subTest(state=state_name):
                path = state_dir / f"{state_name}.json"
                path.write_bytes(original)

                ok, result = self.call(
                    "cost_tool", action=action, model="test-model",
                    price_in=1.0, price_out=2.0,
                )

                self.assertFalse(ok)
                self.assertIn("beschaedigt", result.casefold())
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(list(state_dir.glob(f".{state_name}.json.*.tmp")), [])

    def test_process_start_rejects_corrupt_tracking_state_before_spawn(self):
        from platform_tools import process_tool

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        local_path = state_dir / "processes.json"
        global_path = Path(self.temp.name) / "owned_processes.json"
        cases = [
            (local_path, b'{"123": {broken json', global_path, b'{}'),
            (global_path, b'{"123": {broken json', local_path, b'{}'),
        ]
        for corrupt_path, original, valid_path, valid in cases:
            with self.subTest(path=corrupt_path.name):
                corrupt_path.write_bytes(original)
                valid_path.write_bytes(valid)
                with patch("platform_tools._owned_processes_path", return_value=global_path), \
                        patch("platform_tools.subprocess.Popen", side_effect=RuntimeError("spawn attempted")) as spawn:
                    ok, result = process_tool(
                        self.ws, action="start",
                        argv=[sys.executable, "-c", "print('unexpected')"],
                    )

                self.assertFalse(ok)
                self.assertIn("beschaedigt", result.casefold())
                spawn.assert_not_called()
                self.assertEqual(corrupt_path.read_bytes(), original)

    def test_shutdown_does_not_erase_both_corrupt_process_registries(self):
        from platform_tools import shutdown_tracked_processes

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        local_path = state_dir / "processes.json"
        global_path = Path(self.temp.name) / "owned_processes.json"
        local_original = b'{"local": {broken json'
        global_original = b'{"global": {broken json'
        local_path.write_bytes(local_original)
        global_path.write_bytes(global_original)

        with patch("platform_tools._owned_processes_path", return_value=global_path):
            stopped = shutdown_tracked_processes(self.ws)

        self.assertEqual(stopped, [])
        self.assertEqual(local_path.read_bytes(), local_original)
        self.assertEqual(global_path.read_bytes(), global_original)

    def test_shutdown_preserves_corrupt_global_registry_when_local_registry_is_valid(self):
        from platform_tools import shutdown_tracked_processes

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        local_path = state_dir / "processes.json"
        global_path = Path(self.temp.name) / "owned_processes.json"
        record = {"123": {"command": "python", "workspace_root": str(self.ws.root)}}
        local_path.write_text(json.dumps(record), encoding="utf-8")
        global_original = b'{"other": {broken json'
        global_path.write_bytes(global_original)

        class FakePsutil:
            class NoSuchProcess(Exception):
                pass

            @staticmethod
            def Process(_pid):
                return object()

        with patch("platform_tools._owned_processes_path", return_value=global_path), \
                patch.dict(sys.modules, {"psutil": FakePsutil}), \
                patch("platform_tools._process_record_matches", return_value=False):
            stopped = shutdown_tracked_processes(self.ws)

        self.assertEqual(stopped, [])
        self.assertEqual(global_path.read_bytes(), global_original)

    def test_shutdown_recovers_corrupt_local_registry_from_valid_global_registry(self):
        from platform_tools import shutdown_tracked_processes

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        local_path = state_dir / "processes.json"
        global_path = Path(self.temp.name) / "owned_processes.json"
        local_original = b'{"local": {broken json'
        local_path.write_bytes(local_original)
        global_path.write_text(json.dumps({"123": {
            "command": "python", "workspace_root": str(self.ws.root),
        }}), encoding="utf-8")

        class FakePsutil:
            class NoSuchProcess(Exception):
                pass

            @staticmethod
            def Process(_pid):
                return object()

        with patch("platform_tools._owned_processes_path", return_value=global_path), \
                patch.dict(sys.modules, {"psutil": FakePsutil}), \
                patch("platform_tools._process_record_matches", return_value=False):
            stopped = shutdown_tracked_processes(self.ws)

        self.assertEqual(stopped, [])
        self.assertEqual(json.loads(local_path.read_text(encoding="utf-8")), {})
        self.assertEqual(json.loads(global_path.read_text(encoding="utf-8")), {})

    def test_corrupt_environment_stores_are_not_replaced_by_settings_actions(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        cases = [
            ("env", "system_tool", {
                "action": "env_set", "name": "PROJECT_VALUE", "value": "new",
            }),
            ("environment", "environment_tool", {"action": "deactivate"}),
        ]
        for state_name, tool, args in cases:
            with self.subTest(state=state_name):
                path = state_dir / f"{state_name}.json"
                original = b'{"existing": {broken json'
                path.write_bytes(original)

                ok, result = self.call(tool, **args)

                self.assertFalse(ok)
                self.assertIn("beschaedigt", result.casefold())
                self.assertEqual(path.read_bytes(), original)

    def test_process_start_rejects_corrupt_project_environment_before_spawn(self):
        from platform_tools import process_tool

        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        (state_dir / "processes.json").write_text("{}", encoding="utf-8")
        (state_dir / "env.json").write_bytes(b'{"VALUE": {broken json')
        global_path = Path(self.temp.name) / "owned_processes.json"
        global_path.write_text("{}", encoding="utf-8")

        with patch("platform_tools._owned_processes_path", return_value=global_path), \
                patch("platform_tools.subprocess.Popen") as spawn:
            ok, result = process_tool(
                self.ws, action="start",
                argv=[sys.executable, "-c", "print('unexpected')"],
            )

        self.assertFalse(ok)
        self.assertIn("prozesskonfiguration ungueltig", result.casefold())
        spawn.assert_not_called()
        self.assertEqual((state_dir / "env.json").read_bytes(), b'{"VALUE": {broken json')

    def test_corrupt_temp_registry_is_not_overwritten_by_create(self):
        state_dir = Path(self.temp.name) / ".infliction" / "platform"
        state_dir.mkdir(parents=True)
        path = state_dir / "temp.json"
        original = b'{"existing": {broken json'
        path.write_bytes(original)

        ok, result = self.call("temp_tool", action="create", name="new-scratch")

        self.assertFalse(ok)
        self.assertIn("beschaedigt", result.casefold())
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((state_dir / "tmp").exists())
    def test_task_queue_serializes_writes_across_processes(self):
        context = multiprocessing.get_context("spawn")
        acquired = context.Event()
        release = context.Event()
        started = context.Event()
        completed = context.Event()
        errors = context.Queue()
        holder = context.Process(
            target=_hold_platform_task_lock,
            args=(self.temp.name, acquired, release),
        )
        writer = context.Process(
            target=_add_platform_task,
            args=(self.temp.name, started, completed, errors),
        )
        writer_started = False
        holder.start()
        try:
            self.assertTrue(acquired.wait(8), "lock-holder process did not acquire task lock")
            writer.start()
            writer_started = True
            self.assertTrue(started.wait(8), "writer process did not start")
            self.assertFalse(completed.wait(0.3), "task writer bypassed the cross-process lock")
            release.set()
            self.assertTrue(completed.wait(8), "writer did not finish after lock release")
            writer.join(8)
            self.assertEqual(writer.exitcode, 0)
            self.assertEqual(errors.get(timeout=2), "")
            tasks = json.loads(
                (Path(self.temp.name) / ".infliction" / "platform" / "tasks.json")
                .read_text(encoding="utf-8")
            )
            self.assertEqual(len(tasks), 1)
            self.assertIn("T0001", tasks)
        finally:
            release.set()
            holder.join(8)
            if writer_started:
                writer.join(8)
            if holder.is_alive():
                holder.terminate()
                holder.join()
            if writer.is_alive():
                writer.terminate()
                writer.join()

    def test_task_decomposition_creates_hierarchy_and_gates_parent_completion(self):
        self.call("task_tool", action="add", title="Build a small website")
        subtasks = json.dumps([
            {
                "title": "Implement page",
                "description": "Create the main page.",
                "requirements": ["Page uses the requested content"],
                "acceptance_criteria": [{"text": "Page source contains the heading",
                    "verification": {"tool": "read_file", "contains": "Heading found"}}],
                "depends_on": [],
            },
            {
                "title": "Run validation",
                "description": "Verify the page with tests.",
                "requirements": ["Validation runs against the page"],
                "acceptance_criteria": [{"text": "Validation passes",
                    "verification": {"tool": "run_tests", "contains": "passed"}}],
                "depends_on": [1],
            },
        ])
        ok, message = self.call(
            "task_tool", action="decompose", task_id="T0001", subtasks=subtasks,
        )
        self.assertTrue(ok, message)
        self.assertIn("T0002", message)
        self.assertIn("T0003", message)

        _, parent = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("Teilaufgaben", parent)
        self.assertIn("Implement page", parent)
        _, graph = self.call("task_tool", action="graph")
        self.assertIn("T0001 -. contains .-> T0002", graph)
        self.assertIn("T0002 --> T0003", graph)

        blocked, reason = self.call("task_tool", action="done", task_id="T0001")
        self.assertFalse(blocked)
        self.assertIn("Teilaufgaben", reason)
        reset, reason = self.call(
            "task_tool", action="update", task_id="T0001", status="todo",
        )
        self.assertFalse(reset)
        self.assertIn("Elternziel", reason)
        deleted, reason = self.call("task_tool", action="remove", task_id="T0002")
        self.assertFalse(deleted)
        self.assertIn("Hierarchie", reason)
        blocked, reason = self.call(
            "task_tool", action="update", task_id="T0001", status="done",
        )
        self.assertFalse(blocked)
        self.assertIn("Teilaufgaben", reason)

        for task_id, step_id, excerpt, tool_name in (
            ("T0002", "step-page", "Heading found", "read_file"),
            ("T0003", "step-check", "2 passed", "run_tests"),
        ):
            context = self.evidence_context([{
                "event": "tool_finished", "run_id": "current-run",
                "step_id": step_id, "task_id": task_id,
                "tool_name": tool_name, "ok": True,
                "output_preview": excerpt,
            }], task_id=task_id)
            verified, detail = self.call(
                "task_tool", action="verify", task_id=task_id,
                criterion_id="C0001", evidence=excerpt, context=context,
            )
            self.assertTrue(verified, detail)
            self.assertTrue(self.call(
                "task_tool", action="done", task_id=task_id, context=context,
            )[0])

        self.assertTrue(self.call("task_tool", action="done", task_id="T0001")[0])

    def test_removing_decomposed_parent_removes_its_descendant_tree(self):
        self.call("task_tool", action="add", title="Parent")
        subtasks = json.dumps([
            {"title": "Child A", "requirements": ["A"],
             "acceptance_criteria": [{"text": "A passes", "verification": {"tool": "run_tests", "contains": "passed"}}]},
            {"title": "Child B", "requirements": ["B"],
             "acceptance_criteria": [{"text": "B passes", "verification": {"tool": "run_tests", "contains": "passed"}}]},
        ])
        self.assertTrue(self.call(
            "task_tool", action="decompose", task_id="T0001", subtasks=subtasks,
        )[0])
        ok, message = self.call("task_tool", action="remove", task_id="T0001")
        self.assertTrue(ok, message)
        _, listing = self.call("task_tool", action="list")
        self.assertNotIn("T0001", listing)
        self.assertNotIn("T0002", listing)
        self.assertNotIn("T0003", listing)

    def test_deleted_task_ids_are_not_reused_across_persistent_runs(self):
        created, first = self.call("task_tool", action="add", title="Old task")
        self.assertTrue(created, first)
        self.assertIn("T0001", first)
        self.assertTrue(self.call("task_tool", action="remove", task_id="T0001")[0])

        restarted_workspace = Workspace(self.temp.name)
        created, second = run_tool(
            restarted_workspace, "task_tool", {"action": "add", "title": "New task"},
        )

        self.assertTrue(created, second)
        self.assertIn("T0002", second)
        self.assertNotIn("T0001", second)

    def test_task_replan_preserves_completed_work_and_replaces_only_open_children(self):
        self.call("task_tool", action="add", title="Parent")
        initial = json.dumps([
            {"title": "Completed analysis", "requirements": ["Inspect code"],
             "acceptance_criteria": [{"text": "Analysis report exists", "verification": {"tool": "read_file", "contains": "Analysis report exists"}}]},
            {"title": "Old implementation", "requirements": ["Implement old design"],
             "acceptance_criteria": [{"text": "Old design builds", "verification": {"tool": "run_tests", "contains": "passed"}}]},
        ])
        self.assertTrue(self.call(
            "task_tool", action="decompose", task_id="T0001", subtasks=initial,
        )[0])
        completed_context = self.evidence_context([{
            "event": "tool_finished", "run_id": "current-run", "step_id": "analysis",
            "task_id": "T0002", "tool_name": "read_file", "ok": True,
            "output_preview": "Analysis report exists",
        }], task_id="T0002")
        self.assertTrue(self.call(
            "task_tool", action="verify", task_id="T0002", criterion_id="C0001",
            evidence="Analysis report exists", context=completed_context,
        )[0])
        self.assertTrue(self.call(
            "task_tool", action="done", task_id="T0002", context=completed_context,
        )[0])

        replacement = json.dumps([
            {"title": "New implementation", "requirements": ["Use new design"],
             "acceptance_criteria": [{"text": "New design builds", "verification": {"tool": "run_tests", "contains": "passed"}}]},
            {"title": "Regression check", "requirements": ["Run regressions"],
             "acceptance_criteria": [{"text": "Regression suite passes", "verification": {"tool": "run_tests", "contains": "passed"}}], "depends_on": [1]},
        ])
        ok, message = self.call(
            "task_tool", action="replan", task_id="T0001",
            replace_tasks='["T0003"]', subtasks=replacement,
            replan_reason="Research invalidated the old implementation approach.",
        )
        self.assertTrue(ok, message)
        self.assertIn("T0004", message)
        self.assertIn("T0005", message)

        _, completed = self.call("task_tool", action="get", task_id="T0002")
        self.assertIn("| done   |", completed)
        self.assertIn("Analysis report exists", completed)
        _, superseded = self.call("task_tool", action="get", task_id="T0003")
        self.assertIn("superseded", superseded)
        _, parent = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("T0004 [todo]: New implementation", parent)
        self.assertIn("T0005 [todo]: Regression check", parent)
        self.assertIn("Research invalidated", parent)
        blocked, reason = self.call("task_tool", action="done", task_id="T0001")
        self.assertFalse(blocked)
        self.assertIn("Teilaufgaben", reason)

    def test_task_replan_rejects_started_children_without_changing_state(self):
        self.call("task_tool", action="add", title="Parent")
        initial = json.dumps([
            {"title": "Started A", "requirements": ["A"],
             "acceptance_criteria": [{"text": "A passes", "verification": {"tool": "run_tests", "contains": "passed"}}]},
            {"title": "Started B", "requirements": ["B"],
             "acceptance_criteria": [{"text": "B passes", "verification": {"tool": "run_tests", "contains": "passed"}}]},
        ])
        self.assertTrue(self.call(
            "task_tool", action="decompose", task_id="T0001", subtasks=initial,
        )[0])
        self.assertTrue(self.call("task_tool", action="claim")[0])
        replacement = json.dumps([
            {"title": "Replacement A", "requirements": ["A"],
             "acceptance_criteria": [{"text": "A passes", "verification": {"tool": "run_tests", "contains": "passed"}}]},
        ])
        ok, message = self.call(
            "task_tool", action="replan", task_id="T0001",
            replace_tasks='["T0002"]', subtasks=replacement,
            replan_reason="New evidence",
        )
        self.assertFalse(ok)
        self.assertIn("todo oder blocked", message)
        _, old = self.call("task_tool", action="get", task_id="T0002")
        self.assertIn("| in_progress |", old)

    def test_task_decomposition_rejects_cycles_atomically(self):
        self.call("task_tool", action="add", title="Cyclic parent")
        subtasks = json.dumps([
            {"title": "A", "requirements": ["A"],
             "acceptance_criteria": [{"text": "A passes", "verification": {"tool": "run_tests", "contains": "passed"}}], "depends_on": [2]},
            {"title": "B", "requirements": ["B"],
             "acceptance_criteria": [{"text": "B passes", "verification": {"tool": "run_tests", "contains": "passed"}}], "depends_on": [1]},
        ])
        ok, message = self.call(
            "task_tool", action="decompose", task_id="T0001", subtasks=subtasks,
        )
        self.assertFalse(ok)
        self.assertIn("Zyklus", message)
        _, listing = self.call("task_tool", action="list")
        self.assertNotIn("T0002", listing)

    def test_task_queue_inherits_parent_dependencies_before_claiming_children(self):
        self.call("task_tool", action="add", title="Prerequisite")
        self.call(
            "task_tool", action="add", title="Parent", deps='["T0001"]',
        )
        subtasks = json.dumps([
            {"title": "First", "requirements": ["First"],
             "acceptance_criteria": [{"text": "First passes", "verification": {"tool": "run_tests", "contains": "passed"}}]},
            {"title": "Second", "requirements": ["Second"],
             "acceptance_criteria": [{"text": "Second passes", "verification": {"tool": "run_tests", "contains": "passed"}}], "depends_on": [1]},
        ])
        self.assertTrue(self.call(
            "task_tool", action="decompose", task_id="T0002", subtasks=subtasks,
        )[0])

        ok, message = self.call("task_tool", action="next")
        self.assertTrue(ok, message)
        self.assertIn("T0001", message)
        self.assertNotIn("T0003", message)
        self.assertNotIn("T0004", message)
        self.assertTrue(self.call("task_tool", action="claim")[0])
        self.assertTrue(self.call("task_tool", action="done", task_id="T0001")[0])
        ok, message = self.call("task_tool", action="claim")
        self.assertTrue(ok, message)
        self.assertIn("Task T0003 übernommen", message)

    def test_goal_cannot_complete_until_each_acceptance_criterion_has_evidence(self):
        creation_context = self.evidence_context([])
        ok, created = self.call(
            "task_tool", action="add", title="[GOAL] Beispielprojekt",
            source_request="Build a project and verify it.",
            requirements='["Startseite zeigen", "Tests bestehen"]',
            assumptions="[]", open_questions="[]",
            acceptance_criteria=(
                '[{"text":"Startseite ist sichtbar","verification":{"tool":"browser_control","contains":"Hauptansicht sichtbar"}},'
                '{"text":"Testlauf ist erfolgreich","verification":{"tool":"run_tests","contains":"12 passed"}}]'
            ),
            context=creation_context,
        )
        self.assertTrue(ok, created)
        self.assertIn("T0001", created)
        self.assertEqual(creation_context.task_id, "T0001")

        blocked, reason = self.call("task_tool", action="done", task_id="T0001")
        self.assertFalse(blocked)
        self.assertIn("Abnahmekriterien", reason)

        context = self.evidence_context([
            {"event": "tool_finished", "run_id": "current-run", "step_id": "step-ui",
             "task_id": "T0001", "tool_name": "browser_control", "ok": True,
             "output_preview": "Hauptansicht sichtbar"},
            {"event": "tool_finished", "run_id": "current-run", "step_id": "step-test",
             "task_id": "T0001", "tool_name": "run_tests", "ok": True,
             "output_preview": "12 passed in 2.3s"},
        ])

        verified, _ = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence="Hauptansicht sichtbar", context=context,
        )
        self.assertTrue(verified)
        blocked, reason = self.call("task_tool", action="done", task_id="T0001")
        self.assertFalse(blocked)
        self.assertIn("C0002", reason)

        verified, _ = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0002",
            evidence_run_id="current-run", evidence_step_id="step-test",
            evidence="12 passed", context=context,
        )
        self.assertTrue(verified)
        completed, message = self.call(
            "task_tool", action="done", task_id="T0001", context=context,
        )
        self.assertTrue(completed, message)
        _, detail = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("Startseite zeigen", detail)
        self.assertIn("Testlauf ist erfolgreich", detail)
        self.assertIn("run_tests:12 passed", detail)

    def test_goal_requires_structured_requirements_and_acceptance_criteria(self):
        ok, message = self.call("task_tool", action="add", title="[GOAL] Ohne Kriterien")
        self.assertFalse(ok)
        self.assertIn("requirements", message)

    def test_goal_intake_persists_original_request_assumptions_and_open_questions(self):
        ok, message = self.call(
            "task_tool", action="add", title="[GOAL] Intake", 
            source_request="  Build a local dashboard.  ",
            requirements='["Build a local dashboard"]',
            assumptions='["No remote service is required"]',
            open_questions='["Which port should it use?"]',
            acceptance_criteria='[{"text":"Dashboard starts locally","verification":{"tool":"run_project_check","contains":"passed"}}]',
        )
        self.assertTrue(ok, message)
        _, detail = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("Urspruenglicher Auftrag: Build a local dashboard.", detail)
        self.assertIn('Annahmen: ["No remote service is required"]', detail)
        self.assertIn('Offene Fragen: ["Which port should it use?"]', detail)

    def test_claimed_goal_includes_original_request_context_and_verification_plan(self):
        ok, created = self.call(
            "task_tool", action="add", title="[GOAL] Claimed context",
            source_request="Build and verify a local dashboard.",
            requirements='["Build the dashboard", "Run its checks"]',
            assumptions='["It runs offline"]',
            open_questions='["Which theme should be used?"]',
            acceptance_criteria=(
                '[{"text":"Dashboard check passes","verification":'
                '{"tool":"run_project_check","contains":"PROJECT CHECK PASSED"}}]'
            ),
        )
        self.assertTrue(ok, created)

        ok, claimed = self.call("task_tool", action="claim")

        self.assertTrue(ok, claimed)
        self.assertIn("Ursprünglicher Auftrag: Build and verify a local dashboard.", claimed)
        self.assertIn('Annahmen: ["It runs offline"]', claimed)
        self.assertIn('Offene Fragen: ["Which theme should be used?"]', claimed)
        self.assertIn("run_project_check", claimed)
        self.assertIn("PROJECT CHECK PASSED", claimed)

    def test_goal_intake_rejects_invalid_assumptions_without_creating_task(self):
        ok, message = self.call(
            "task_tool", action="add", title="[GOAL] Invalid intake",
            requirements='["Do work"]',
            assumptions='["valid", 12]',
            acceptance_criteria='[{"text":"Work is done","verification":{"tool":"run_tests","contains":"passed"}}]',
        )
        self.assertFalse(ok)
        self.assertIn("assumptions", message)
        _, listing = self.call("task_tool", action="list")
        self.assertNotIn("Invalid intake", listing)

    def test_goal_intake_requires_explicit_source_and_empty_lists(self):
        ok, message = self.call(
            "task_tool", action="add", title="[GOAL] Missing intake fields",
            requirements='["Do work"]',
            acceptance_criteria='[{"text":"Work is done","verification":{"tool":"run_tests","contains":"passed"}}]',
        )
        self.assertFalse(ok)
        self.assertIn("source_request", message)
        self.assertTrue(self.call(
            "task_tool", action="add", title="[GOAL] Explicit empty intake",
            source_request="Do work.", requirements='["Do work"]',
            assumptions="[]", open_questions="[]",
            acceptance_criteria='[{"text":"Work is done","verification":{"tool":"run_tests","contains":"passed"}}]',
        )[0])

    def test_goal_criteria_accept_a_tool_bound_verification_plan(self):
        ok, message = self.call(
            "task_tool", action="add", title="[GOAL] Planned verification",
            source_request="Run the tests and report success.",
            requirements='["Run the tests"]', assumptions="[]", open_questions="[]",
            acceptance_criteria=(
                '[{"text":"Tests pass","verification":'
                '{"tool":"run_tests","contains":"passed"}}]'
            ),
        )
        self.assertTrue(ok, message)
        _, detail = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("run_tests", detail)
        self.assertIn("passed", detail)
        context = self.evidence_context([{
            "event": "tool_finished", "run_id": "current-run", "step_id": "tests",
            "task_id": "T0001", "tool_name": "run_tests", "ok": True,
            "output_preview": "12 passed",
        }])
        verified, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence="12 passed", context=context,
        )
        self.assertTrue(verified, message)
        self.assertTrue(self.call(
            "task_tool", action="done", task_id="T0001", context=context,
        )[0])

    def test_goal_verification_rejects_evidence_from_the_wrong_tool(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Bound evidence",
            source_request="Run the tests and report success.",
            requirements='["Run the tests"]', assumptions="[]", open_questions="[]",
            acceptance_criteria=(
                '[{"text":"Tests pass","verification":'
                '{"tool":"run_tests","contains":"passed"}}]'
            ),
        )
        context = self.evidence_context([{
            "event": "tool_finished", "run_id": "current-run", "step_id": "read",
            "task_id": "T0001", "tool_name": "read_file", "ok": True,
            "output_preview": "12 passed",
        }])
        ok, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence="12 passed", context=context,
        )
        self.assertFalse(ok)
        self.assertIn("run_tests", message)

    def test_goal_verification_rejects_output_without_planned_success_marker(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Marker required",
            source_request="Run the tests and report success.",
            requirements='["Run the tests"]', assumptions="[]", open_questions="[]",
            acceptance_criteria=(
                '[{"text":"Tests pass","verification":'
                '{"tool":"run_tests","contains":"passed"}}]'
            ),
        )
        context = self.evidence_context([{
            "event": "tool_finished", "run_id": "current-run", "step_id": "tests",
            "task_id": "T0001", "tool_name": "run_tests", "ok": True,
            "output_preview": "test runner completed",
        }])
        ok, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence="test runner completed", context=context,
        )
        self.assertFalse(ok)
        self.assertIn("Erfolgsmarker", message)

    def test_task_queue_rejects_empty_evidence_for_acceptance_criterion(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Mit Kriterium",
            source_request="Pruefe ein Ergebnis.", assumptions="[]", open_questions="[]",
            requirements='["Ergebnis pruefen"]',
            acceptance_criteria='[{"text":"Ergebnis ist belegt","verification":{"tool":"read_file","contains":"Ergebnis ist belegt"}}]',
        )
        ok, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence="   ",
        )
        self.assertFalse(ok)
        self.assertIn("Beleg", message)

    def test_goal_criterion_requires_a_successful_run_event_and_matching_excerpt(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Belegpruefung",
            source_request="Fuehre einen Test aus.", assumptions="[]", open_questions="[]",
            requirements='["Test ausfuehren"]',
            acceptance_criteria='[{"text":"Test ist erfolgreich","verification":{"tool":"run_tests","contains":"12 passed"}}]',
        )
        context = self.evidence_context([
            {"event": "tool_finished", "run_id": "current-run", "step_id": "failed-step",
             "task_id": "T0001", "tool_name": "run_tests", "ok": False,
             "output_preview": "1 failed"},
            {"event": "tool_finished", "run_id": "current-run", "step_id": "other-step",
             "task_id": "T0001", "tool_name": "run_tests", "ok": True,
             "output_preview": "12 passed"},
        ])

        failed, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence_run_id="current-run", evidence_step_id="failed-step",
            evidence="1 failed", context=context,
        )
        self.assertFalse(failed)
        self.assertIn("nicht erfolgreich", message)

        mismatched, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence_run_id="current-run", evidence_step_id="other-step",
            evidence="1 failed", context=context,
        )
        self.assertFalse(mismatched)
        self.assertIn("Ausgabe", message)

    def test_goal_completion_rechecks_persisted_run_evidence(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Ledger geloescht",
            source_request="Pruefe eine Datei.", assumptions="[]", open_questions="[]",
            requirements='["Datei pruefen"]',
            acceptance_criteria='[{"text":"Pruefung bestaetigt","verification":{"tool":"read_file","contains":"Datei valid"}}]',
        )
        with_events = self.evidence_context([
            {"event": "tool_finished", "run_id": "current-run", "step_id": "step-1",
             "task_id": "T0001", "tool_name": "read_file", "ok": True,
             "output_preview": "Datei valid"},
        ])
        self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence_run_id="current-run", evidence_step_id="step-1",
            evidence="Datei valid", context=with_events,
        )

        empty_ledger = self.evidence_context([])
        ok, message = self.call(
            "task_tool", action="done", task_id="T0001", context=empty_ledger,
        )

        self.assertFalse(ok)
        self.assertIn("Run-Ledger", message)

    def test_goal_cannot_reuse_evidence_tagged_for_another_task(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Ziel Zwei",
            source_request="Pruefe Ziel zwei.", assumptions="[]", open_questions="[]",
            requirements='["Ziel zwei pruefen"]',
            acceptance_criteria='[{"text":"Pruefung fuer Ziel zwei","verification":{"tool":"run_tests","contains":"12 passed"}}]',
        )
        context = self.evidence_context([
            {"event": "tool_finished", "run_id": "current-run", "step_id": "foreign-step",
             "task_id": "T0002", "tool_name": "run_tests", "ok": True,
             "output_preview": "12 passed"},
        ])

        ok, message = self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence_run_id="current-run", evidence_step_id="foreign-step",
            evidence="12 passed", context=context,
        )

        self.assertFalse(ok)
        self.assertIn("gehoert zu einem anderen Task", message)

    def test_adding_requirement_to_completed_goal_invalidates_old_evidence(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Erweitertes Ziel",
            source_request="Zeige eine Ansicht.", assumptions="[]", open_questions="[]",
            requirements='["Ansicht anzeigen"]',
            acceptance_criteria='[{"text":"Ansicht ist sichtbar","verification":{"tool":"read_file","contains":"Ansicht sichtbar"}}]',
        )
        self.call(
            "task_tool", action="verify", task_id="T0001", criterion_id="C0001",
            evidence_run_id="run-1", evidence_step_id="step-1",
            evidence="Ansicht sichtbar",
            context=self.evidence_context([{
                "event": "tool_finished", "run_id": "run-1", "step_id": "step-1",
                "task_id": "T0001", "tool_name": "read_file", "ok": True,
                "output_preview": "Ansicht sichtbar",
            }], run_id="run-1"),
        )
        context = self.evidence_context([{
            "event": "tool_finished", "run_id": "run-1", "step_id": "step-1",
            "task_id": "T0001", "tool_name": "read_file", "ok": True,
            "output_preview": "Ansicht sichtbar",
        }], run_id="run-1")
        self.assertTrue(self.call("task_tool", action="done", task_id="T0001", context=context)[0])

        ok, message = self.call(
            "task_tool", action="update", task_id="T0001",
            requirements='["Ansicht anzeigen", "Fehlerzustand behandeln"]',
        )
        self.assertTrue(ok, message)
        _, detail = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("| todo   |", detail)
        self.assertIn("C0001 [pending]", detail)
        self.assertIn("Belege: keine", detail)
        blocked, reason = self.call("task_tool", action="done", task_id="T0001")
        self.assertFalse(blocked)
        self.assertIn("C0001", reason)

    def test_legacy_goal_without_criteria_cannot_be_marked_done(self):
        self.call("task_tool", action="add", title="Altes Ziel")
        self.call("task_tool", action="update", task_id="T0001", title="[GOAL] Altes Ziel")

        ok, message = self.call("task_tool", action="done", task_id="T0001")

        self.assertFalse(ok)
        self.assertIn("requirements", message)

    def test_goal_completion_guard_cannot_be_bypassed_with_update_status(self):
        self.call(
            "task_tool", action="add", title="[GOAL] Guard",
            source_request="Erstelle eine Datei.", assumptions="[]", open_questions="[]",
            requirements='["Datei erstellen"]',
            acceptance_criteria='[{"text":"Datei existiert","verification":{"tool":"read_file","contains":"Datei existiert"}}]',
        )

        ok, message = self.call(
            "task_tool", action="update", task_id="T0001", status="done",
        )

        self.assertFalse(ok)
        self.assertIn("C0001", message)
        _, detail = self.call("task_tool", action="get", task_id="T0001")
        self.assertIn("| todo   |", detail)

    def test_renaming_goal_does_not_remove_its_completion_guard(self):
        self.call("task_tool", action="add", title="Altes Ziel")
        self.call("task_tool", action="update", task_id="T0001", title="[GOAL] Guard")
        self.call("task_tool", action="update", task_id="T0001", title="Gewoehnliche Aufgabe")

        ok, message = self.call("task_tool", action="done", task_id="T0001")

        self.assertFalse(ok)
        self.assertIn("requirements", message)

    def test_task_claim_advances_queue_and_does_not_return_in_progress_tasks(self):
        self.call("task_tool", action="add", title="First")
        self.call("task_tool", action="add", title="Second")

        first_ok, first = self.call("task_tool", action="claim")
        second_ok, second = self.call("task_tool", action="claim")
        next_ok, next_tasks = self.call("task_tool", action="next")
        _, state = self.call("task_tool", action="list", task_id="T0001")

        self.assertTrue(first_ok, first)
        self.assertTrue(second_ok, second)
        self.assertTrue(next_ok)
        self.assertIn("T0001", first)
        self.assertIn("T0002", second)
        self.assertNotIn("T0001", next_tasks)
        self.assertNotIn("T0002", next_tasks)
        self.assertIn("in_progress", state)

    def test_scheduler_can_claim_only_tasks_created_by_due_schedules(self):
        self.call("schedule_tool", action="add", name="nightly", every_seconds=60,
                  payload="Refresh the project report.")
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["nightly"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")
        self.call("task_tool", action="add", title="Unscheduled high priority",
                  priority="critical")

        ok, claimed = self.call("task_tool", action="claim_scheduled")

        self.assertTrue(ok, claimed)
        self.assertIn("S0001", claimed)
        self.assertIn("Refresh the project report.", claimed)
        task_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(task_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["status"], "in_progress")
        self.assertEqual(tasks["T0001"]["status"], "todo")

    def test_schedule_priority_controls_claim_order(self):
        ok, message = self.call("schedule_tool", action="add", name="low", every_seconds=60,
                                payload="Run low priority task.", priority="low")
        self.assertTrue(ok, message)
        ok, message = self.call("schedule_tool", action="add", name="critical", every_seconds=60,
                                payload="Run critical task.", priority="critical")
        self.assertTrue(ok, message)
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["low"]["next_run"] = 0
        schedule["critical"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")

        ok, claimed = self.call("task_tool", action="claim_scheduled")

        self.assertTrue(ok, claimed)
        self.assertIn('"title": "Schedule: critical"', claimed)
        tasks_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        critical_id = next(key for key, task in tasks.items()
                           if task.get("title") == "Schedule: critical")
        low_id = next(key for key, task in tasks.items()
                      if task.get("title") == "Schedule: low")
        self.assertEqual(tasks[critical_id]["priority_name"], "critical")
        self.assertEqual(tasks[low_id]["status"], "todo")

    def test_scheduled_task_waits_for_configured_dependency(self):
        self.call("task_tool", action="add", title="Prepare workspace")
        ok, message = self.call("schedule_tool", action="add", name="dependent", every_seconds=60,
                                payload="Build the project.", deps='["T0001"]')
        self.assertTrue(ok, message)
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["dependent"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")
        tasks_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["deps"], ["T0001"])

        ok, message = self.call("task_tool", action="claim_scheduled")
        self.assertTrue(ok, message)
        self.assertIn("Keine bereite Schedule-Aufgabe", message)
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["status"], "blocked")

        self.call("task_tool", action="done", task_id="T0001")
        ok, claimed = self.call("task_tool", action="claim_scheduled")
        self.assertTrue(ok, claimed)
        self.assertIn('"task_id": "S0001"', claimed)

    def test_schedule_rejects_invalid_priority_and_missing_dependency(self):
        ok, text = self.call("schedule_tool", action="add", name="invalid-priority",
                             every_seconds=60, priority="urgent")
        self.assertFalse(ok)
        self.assertIn("prioritaet", text.casefold())
        ok, text = self.call("schedule_tool", action="add", name="missing-dependency",
                             every_seconds=60, deps='["T9999"]')
        self.assertFalse(ok)
        self.assertIn("T9999", text)

    def test_scheduled_dispatch_runs_agent_and_persists_success(self):
        import asyncio
        import server
        from unittest.mock import AsyncMock

        self.call(
            "schedule_tool", action="add", name="nightly", every_seconds=60,
            payload="Refresh the project report.", min_ram_mb=4096,
            min_vram_mb=2048, max_runtime_seconds=900,
        )
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["nightly"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")
        seen = {}

        class FakeAgent:
            def __init__(self, **kwargs):
                seen["agent"] = kwargs

            async def run(self, messages, task, persist=False):
                seen["messages"] = messages
                seen["task"] = task
                yield {"type": "final", "text": "Report refreshed.", "gaps": 0}

        with patch.object(server, "Agent", FakeAgent), \
                patch.object(server, "vault", types.SimpleNamespace(locked=False)), \
                patch.object(server, "_scheduled_resource_capacity", return_value=(True, "ok")) as capacity, \
                patch.object(server, "_chat_num_ctx", new=AsyncMock(return_value=8192)):
            result = asyncio.run(server.dispatch_scheduled_task(self.ws, ""))

        self.assertTrue(result[0], result[1])
        self.assertIn("Refresh the project report.", seen["task"])
        self.assertEqual(seen["agent"]["run_timeout"], 900)
        capacity.assert_called_once_with(min_ram_mb=4096, min_vram_mb=2048)
        self.assertIn("Refresh the project report.", seen["messages"][-1]["content"])
        tasks_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["status"], "done")
        self.assertIn("Report refreshed.", tasks["S0001"]["note"])

    def test_scheduled_dispatch_exposes_agent_worker_memory_samples(self):
        import asyncio
        import server
        from unittest.mock import AsyncMock
        from worker_memory_monitor import WORKER_MEMORY_MONITOR

        self.call(
            "schedule_tool", action="add", name="memory-run", every_seconds=60,
            payload="Refresh the project report.",
        )
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["memory-run"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")
        WORKER_MEMORY_MONITOR.reset()
        observed = {}

        class FakeAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=False):
                observed["during"] = next(
                    (row for row in WORKER_MEMORY_MONITOR.status()["workers"]
                     if row["kind"] == "scheduled-agent"), None,
                )
                yield {"type": "final", "text": "Report refreshed.", "gaps": 0}

        with patch.object(server, "Agent", FakeAgent), \
                patch.object(server, "vault", types.SimpleNamespace(locked=False)), \
                patch.object(server, "_scheduled_resource_capacity", return_value=(True, "ok")), \
                patch.object(server, "_chat_num_ctx", new=AsyncMock(return_value=8192)):
            result = asyncio.run(server.dispatch_scheduled_task(self.ws, ""))

        self.assertTrue(result[0], result[1])
        self.assertIsNotNone(observed["during"])
        self.assertEqual(observed["during"]["state"], "active")
        self.assertGreaterEqual(observed["during"]["sample_count"], 1)
        final = next(
            row for row in WORKER_MEMORY_MONITOR.status()["workers"]
            if row["worker_id"] == "scheduled:S0001"
        )
        self.assertEqual(final["state"], "finished")
        self.assertGreaterEqual(final["sample_count"], 1)
        self.assertGreaterEqual(final["peak_rss_bytes"], 0)

    def test_scheduled_dispatch_waits_while_project_chat_is_busy(self):
        import asyncio
        import server

        self.call("schedule_tool", action="add", name="nightly", every_seconds=60,
                  payload="Refresh the project report.")
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["nightly"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")

        async def run():
            lock = server._chat_lock("scheduled-test-project")
            await lock.acquire()
            try:
                return await server.dispatch_scheduled_task(
                    self.ws, "", "scheduled-test-project",
                )
            finally:
                lock.release()

        result = asyncio.run(run())
        self.assertFalse(result[0])
        self.assertIn("busy", result[1])
        tasks_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["status"], "todo")

    def test_scheduled_dispatch_defers_without_claiming_under_ram_pressure(self):
        import asyncio
        import server
        from unittest.mock import AsyncMock

        self.call("schedule_tool", action="add", name="nightly", every_seconds=60,
                  payload="Refresh the project report.")
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["nightly"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")
        fake_psutil = types.SimpleNamespace(
            virtual_memory=lambda: types.SimpleNamespace(
                available=512 * 1024 * 1024, total=32 * 1024 * 1024 * 1024,
            ),
            cpu_percent=lambda interval: 5.0,
        )
        seen = {"runs": 0}

        class FakeAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=False):
                seen["runs"] += 1
                yield {"type": "final", "text": "Done.", "gaps": 0}

        with patch.dict("sys.modules", {"psutil": fake_psutil}), \
                patch.object(server, "Agent", FakeAgent), \
                patch.object(server, "vault", types.SimpleNamespace(locked=False)), \
                patch.object(server, "_chat_num_ctx", new=AsyncMock(return_value=8192)):
            result = asyncio.run(server.dispatch_scheduled_task(self.ws, ""))

        self.assertFalse(result[0])
        self.assertIn("Ressourcenbudget", result[1])
        self.assertEqual(seen["runs"], 0)
        tasks_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["status"], "todo")

    def test_scheduled_resource_budget_honors_configured_limits(self):
        import server

        fake_psutil = types.SimpleNamespace(
            virtual_memory=lambda: types.SimpleNamespace(
                available=1024 * 1024 * 1024, total=32 * 1024 * 1024 * 1024,
            ),
            cpu_percent=lambda interval: 50.0,
        )
        with patch.dict("sys.modules", {"psutil": fake_psutil}), \
                patch.dict("os.environ", {
                    "INFLICTION_SCHEDULE_MIN_RAM_MB": "512",
                    "INFLICTION_SCHEDULE_MAX_CPU_PERCENT": "60",
                }):
            allowed = server._scheduled_resource_capacity()
        self.assertTrue(allowed[0], allowed[1])

        with patch.dict("sys.modules", {"psutil": fake_psutil}), \
                patch.dict("os.environ", {
                    "INFLICTION_SCHEDULE_MIN_RAM_MB": "512",
                    "INFLICTION_SCHEDULE_MAX_CPU_PERCENT": "40",
                }):
            deferred = server._scheduled_resource_capacity()
        self.assertFalse(deferred[0])
        self.assertIn("CPU", deferred[1])

    def test_scheduled_resource_budget_defers_when_requested_vram_is_unavailable(self):
        import server

        fake_psutil = types.SimpleNamespace(
            virtual_memory=lambda: types.SimpleNamespace(
                available=16 * 1024 * 1024 * 1024, total=32 * 1024 * 1024 * 1024,
            ),
            cpu_percent=lambda interval: 5.0,
        )
        with patch.dict("sys.modules", {"psutil": fake_psutil}), \
                patch.object(server, "_available_nvidia_vram_mb", return_value=1024):
            allowed = server._scheduled_resource_capacity(min_vram_mb=1024)
            deferred = server._scheduled_resource_capacity(min_vram_mb=2048)

        self.assertTrue(allowed[0], allowed[1])
        self.assertIn("NVIDIA-VRAM frei 1024 MiB", allowed[1])
        self.assertFalse(deferred[0])
        self.assertIn("VRAM frei 1024 MiB < 2048 MiB", deferred[1])

    def test_scheduled_resource_budget_fails_closed_when_vram_required_but_unmeasurable(self):
        import server

        fake_psutil = types.SimpleNamespace(
            virtual_memory=lambda: types.SimpleNamespace(
                available=16 * 1024 * 1024 * 1024, total=32 * 1024 * 1024 * 1024,
            ),
            cpu_percent=lambda interval: 5.0,
        )
        with patch.dict("sys.modules", {"psutil": fake_psutil}), \
                patch.object(server, "_available_nvidia_vram_mb", return_value=None):
            deferred = server._scheduled_resource_capacity(min_vram_mb=512)

        self.assertFalse(deferred[0])
        self.assertIn("VRAM-Messung nicht verfügbar", deferred[1])

    def test_scheduled_dispatch_skips_resource_sampling_without_a_due_task(self):
        import asyncio
        import server

        with patch.object(server, "vault", types.SimpleNamespace(locked=False)), \
                patch.object(server, "_scheduled_resource_capacity",
                             side_effect=AssertionError("no job should be sampled")):
            result = asyncio.run(server.dispatch_scheduled_task(self.ws, ""))

        self.assertFalse(result[0])
        self.assertIn("Keine bereite Schedule-Aufgabe", result[1])

    def test_scheduled_dispatch_does_not_repeat_unverified_run(self):
        import asyncio
        import server
        from unittest.mock import AsyncMock

        self.call("schedule_tool", action="add", name="nightly", every_seconds=60,
                  payload="Refresh the project report.")
        schedule_file = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        schedule = json.loads(schedule_file.read_text(encoding="utf-8"))
        schedule["nightly"]["next_run"] = 0
        schedule_file.write_text(json.dumps(schedule), encoding="utf-8")
        self.call("schedule_tool", action="due")
        seen = {"runs": 0}

        class IncompleteAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=False):
                seen["runs"] += 1
                yield {"type": "final", "text": "I did not finish.", "gaps": 1}

        with patch.object(server, "Agent", IncompleteAgent), \
                patch.object(server, "vault", types.SimpleNamespace(locked=False)), \
                patch.object(server, "_scheduled_resource_capacity", return_value=(True, "ok")), \
                patch.object(server, "_chat_num_ctx", new=AsyncMock(return_value=8192)):
            first = asyncio.run(server.dispatch_scheduled_task(self.ws, ""))
            second = asyncio.run(server.dispatch_scheduled_task(self.ws, ""))

        self.assertFalse(first[0])
        self.assertFalse(second[0])
        self.assertEqual(seen["runs"], 1)
        tasks_file = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        self.assertEqual(tasks["S0001"]["status"], "failed")

    def test_concurrent_task_claims_assign_distinct_tasks(self):
        from concurrent.futures import ThreadPoolExecutor

        self.call("task_tool", action="add", title="First")
        self.call("task_tool", action="add", title="Second")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _: self.call("task_tool", action="claim"), range(2),
            ))

        self.assertTrue(all(ok for ok, _ in results), results)
        self.assertTrue(any("T0001" in text for _, text in results), results)
        self.assertTrue(any("T0002" in text for _, text in results), results)

    def test_task_queue_rejects_unknown_action_with_valid_action_names(self):
        ok, text = self.call("task_tool", action="run_tests")
        self.assertFalse(ok)
        self.assertIn("Unbekannte Task-Aktion: run_tests", text)
        self.assertIn("add", text)
        self.assertIn("next", text)
        self.assertNotIn("Unbekannte Task-ID", text)

    def test_scheduler_tick_uses_active_workspace(self):
        import platform_automation
        import server

        original = server.ws
        try:
            server.ws = self.ws
            with patch.object(
                platform_automation, "schedule_tool", return_value=(True, "ok")
            ) as mocked:
                ok, text = server.scheduler_tick()
            self.assertTrue(ok)
            self.assertEqual(text, "ok")
            mocked.assert_called_once_with(self.ws, action="due")
        finally:
            server.ws = original

    def test_schedule_due_and_webhook(self):
        ok, _ = self.call("schedule_tool", action="add", name="tick", every_seconds=1)
        self.assertTrue(ok)
        time_path = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        data = json.loads(time_path.read_text(encoding="utf-8"))
        data["tick"]["next_run"] = 0
        time_path.write_text(json.dumps(data), encoding="utf-8")
        ok, text = self.call("schedule_tool", action="due")
        self.assertTrue(ok)
        self.assertIn("tick", text)
        self.assertIn("S0001", text)
        tasks_path = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        tasks_data = json.loads(tasks_path.read_text(encoding="utf-8"))
        self.assertEqual(tasks_data["S0001"]["status"], "todo")
        self.assertIn("Schedule: tick", tasks_data["S0001"]["title"])
        ok, _ = self.call("schedule_tool", action="add", name="hook", webhook_token="abc123")
        self.assertTrue(ok)
        ok, text = self.call("schedule_tool", action="webhook", webhook_token="abc123", payload="Los")
        self.assertTrue(ok, text)
        self.assertIn("W0001", text)
        ok, text = self.call("schedule_tool", action="webhook", webhook_token="falsch")
        self.assertFalse(ok)

    def test_scheduler_keeps_job_due_when_task_queue_write_fails(self):
        import platform_automation

        ok, _ = self.call("schedule_tool", action="add", name="retry-me", every_seconds=60)
        self.assertTrue(ok)
        schedule_path = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        data = json.loads(schedule_path.read_text(encoding="utf-8"))
        data["retry-me"]["next_run"] = 0
        schedule_path.write_text(json.dumps(data), encoding="utf-8")
        original_save = platform_automation._save

        def fail_task_write(ws, name, value):
            if name == "tasks":
                raise OSError("disk full")
            return original_save(ws, name, value)

        with patch.object(platform_automation, "_save", side_effect=fail_task_write):
            ok, message = self.call("schedule_tool", action="due")

        self.assertFalse(ok)
        self.assertIn("disk full", message)
        saved = json.loads(schedule_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["retry-me"]["next_run"], 0)
        self.assertEqual(saved["retry-me"]["fired"], 0)
        tasks_path = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        self.assertFalse(tasks_path.exists())

    def test_scheduler_retry_reuses_task_after_schedule_write_fails(self):
        import platform_automation

        ok, _ = self.call("schedule_tool", action="add", name="recover-me", every_seconds=60)
        self.assertTrue(ok)
        schedule_path = Path(self.temp.name) / ".infliction" / "platform" / "schedule.json"
        data = json.loads(schedule_path.read_text(encoding="utf-8"))
        data["recover-me"]["next_run"] = 0
        schedule_path.write_text(json.dumps(data), encoding="utf-8")
        original_save = platform_automation._save
        failed = False

        def fail_first_schedule_write(ws, name, value):
            nonlocal failed
            if name == "schedule" and not failed:
                failed = True
                raise OSError("schedule write failed")
            return original_save(ws, name, value)

        with patch.object(platform_automation, "_save", side_effect=fail_first_schedule_write):
            ok, message = self.call("schedule_tool", action="due")

        self.assertFalse(ok)
        self.assertIn("schedule write failed", message)
        tasks_path = Path(self.temp.name) / ".infliction" / "platform" / "tasks.json"
        first_tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
        self.assertEqual(set(first_tasks), {"S0001"})

        ok, retry_message = self.call("schedule_tool", action="due")
        self.assertTrue(ok, retry_message)
        retried_tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
        saved_schedule = json.loads(schedule_path.read_text(encoding="utf-8"))
        self.assertEqual(set(retried_tasks), {"S0001"})
        self.assertEqual(saved_schedule["recover-me"]["fired"], 1)

    def test_workflow_engine_runs_only_whitelisted_steps(self):
        steps = [{"tool": "system_tool", "args": {"action": "info"}}]
        ok, _ = self.call("workflow_tool", action="add", name="probe", steps=json.dumps(steps))
        self.assertTrue(ok)
        ok, text = self.call("workflow_tool", action="run", name="probe")
        self.assertTrue(ok, text)
        self.assertIn("system_tool: OK", text)
        bad = [{"tool": "inject", "args": {}}]
        ok, text = self.call("workflow_tool", action="add", name="bad", steps=json.dumps(bad))
        self.assertFalse(ok)
        self.assertIn("Whitelist", text)

    def test_workflow_respects_step_dependencies_in_stable_order(self):
        steps = [
            {"tool": "list_dir", "args": {"path": "first"}},
            {"tool": "list_dir", "args": {"path": "dependent"}, "depends_on": [3]},
            {"tool": "list_dir", "args": {"path": "prerequisite"}},
        ]
        ok, message = self.call(
            "workflow_tool", action="add", name="ordered", steps=json.dumps(steps),
        )
        self.assertTrue(ok, message)
        invoked = []

        def run_nested(_ws, tool, args):
            invoked.append((tool, args["path"]))
            return True, "done"

        with patch("tools.run_tool", side_effect=run_nested):
            ok, result = self.call("workflow_tool", action="run", name="ordered")

        self.assertTrue(ok, result)
        self.assertEqual(invoked, [
            ("list_dir", "first"),
            ("list_dir", "prerequisite"),
            ("list_dir", "dependent"),
        ])

    def test_workflow_rejects_invalid_and_cyclic_step_dependencies(self):
        invalid = [{"tool": "list_dir", "args": {"path": "."}, "depends_on": [2]}]
        ok, message = self.call(
            "workflow_tool", action="add", name="invalid-dependency",
            steps=json.dumps(invalid),
        )
        self.assertFalse(ok)
        self.assertIn("depends_on", message)

        cyclic = [
            {"tool": "list_dir", "args": {"path": "a"}, "depends_on": [2]},
            {"tool": "list_dir", "args": {"path": "b"}, "depends_on": [1]},
        ]
        ok, message = self.call(
            "workflow_tool", action="add", name="cyclic", steps=json.dumps(cyclic),
        )
        self.assertFalse(ok)
        self.assertIn("Zyklus", message)

    def test_workflow_rejects_invalid_args_and_step_count_instead_of_silently_normalizing(self):
        for index, invalid_args in enumerate((None, [], "{}", 0)):
            with self.subTest(args=invalid_args):
                steps = [{"tool": "list_dir", "args": invalid_args}]
                ok, message = self.call(
                    "workflow_tool", action="add", name=f"invalid-args-{index}",
                    steps=json.dumps(steps),
                )
                self.assertFalse(ok)
                self.assertIn("args", message)

        too_many_steps = [
            {"tool": "list_dir", "args": {"path": "."}}
            for _ in range(101)
        ]
        ok, message = self.call(
            "workflow_tool", action="add", name="too-many-steps",
            steps=json.dumps(too_many_steps),
        )
        self.assertFalse(ok)
        self.assertIn("100", message)

    def test_parallel_tool_runs_readonly_calls_in_order(self):
        calls = [
            {"tool": "system_tool", "args": {"action": "info"}},
            {"tool": "glob_files", "args": {"pattern": "*.py"}},
        ]
        ok, text = self.call("parallel_tool", calls=json.dumps(calls))
        self.assertTrue(ok, text)
        self.assertLess(text.index("system_tool"), text.index("glob_files"))
        ok, text = self.call("parallel_tool", calls=json.dumps([
            {"tool": "write_file", "args": {"path": "x.txt", "content": "x"}}]))
        self.assertFalse(ok)
        self.assertIn("nicht read-only", text)
        ok, text = self.call("parallel_tool", calls=json.dumps([
            {"tool": "system_tool", "args": {"action": "env_set",
                                             "name": "X", "value": "y"}}]))
        self.assertFalse(ok)
        self.assertIn("nicht read-only", text)
        ok, text = self.call("parallel_tool", calls=json.dumps([
            {"tool": "process_tool", "args": {"action": "start",
                                              "command": "python -V"}}]))
        self.assertFalse(ok)
        self.assertIn("nicht read-only", text)

    def test_parallel_tool_fails_when_a_nested_tool_fails(self):
        calls = [{"tool": "list_dir", "args": {"path": "."}}]
        with patch("tools.run_tool", return_value=(False, "nested failure")):
            ok, text = self.call("parallel_tool", calls=json.dumps(calls))

        self.assertFalse(ok)
        self.assertIn('"status":"failed"', text)
        self.assertIn("nested failure", text)
        result = json.loads(text)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][0]["status"], "failed")
        self.assertEqual(result["results"][0]["error"]["code"], "TOOL_FAILED")

    def test_parallel_tool_skips_queued_calls_after_cancellation(self):
        import threading

        cancel = threading.Event()
        calls = [
            {"tool": "list_dir", "args": {"path": "first"}},
            {"tool": "list_dir", "args": {"path": "second"}},
        ]
        invoked = []

        def run_nested(_ws, _tool, args, *, context=None):
            invoked.append(args["path"])
            context.cancel_event.set()
            return True, "finished"

        with patch("tools.run_tool", side_effect=run_nested):
            ok, text = self.call(
                "parallel_tool", calls=json.dumps(calls), limit=1,
                context=ToolContext(cancel_event=cancel),
            )

        self.assertFalse(ok)
        self.assertEqual(invoked, ["first"])
        self.assertIn("Abbruchsignal", text)
        result = json.loads(text)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["results"][1]["status"], "cancelled")

    def test_parallel_tool_keeps_large_result_json_valid_when_bounded(self):
        from platform_tools import MAX_RESULT

        calls = [
            {"tool": "list_dir", "args": {"path": f"dir-{index}"}}
            for index in range(20)
        ]
        with patch("tools.run_tool", return_value=(True, "x" * 3000)):
            ok, text = self.call("parallel_tool", calls=json.dumps(calls))

        self.assertTrue(ok)
        self.assertLessEqual(len(text), MAX_RESULT)
        result = json.loads(text)
        if result.get("truncated") and result.get("output_artifact"):
            result = json.loads(self.ws.resolve(
                result["output_artifact"]["path"],
            ).read_text(encoding="utf-8"))
        self.assertEqual(len(result["results"]), 20)
        self.assertTrue(any(row.get("truncated") for row in result["results"]))

    def test_parallel_tool_rejects_non_object_args_with_clear_error(self):
        ok, text = self.call("parallel_tool", calls=json.dumps([
            {"tool": "system_tool", "args": "info"}]))
        self.assertFalse(ok)
        self.assertIn("Ungueltige args", text)
        self.assertNotIn("AttributeError", text)

    def test_parallel_tool_uses_real_defaults_for_action_checks(self):
        # vector_tool ohne action ist mutierend (index) und bleibt blockiert.
        ok, text = self.call("parallel_tool", calls=json.dumps([
            {"tool": "vector_tool", "args": {}}]))
        self.assertFalse(ok)
        self.assertIn("nicht read-only", text)

    def test_parallel_tool_allows_process_tree_monitor(self):
        ok, text = self.call("parallel_tool", calls=json.dumps([
            {"tool": "process_tool", "args": {"action": "monitor"}},
        ]))
        self.assertTrue(ok, text)
        self.assertIn("Prozessüberwachung", text)

    def test_vector_tool_redirects_binary_actions_to_binary_tools(self):
        ok, text = self.call(
            "vector_tool", action="reverse_toolkit", path="sample.dll",
        )
        self.assertFalse(ok)
        self.assertIn("vector_tool", text)
        self.assertIn("analyze_binary", text)
        self.assertIn("reverse_toolkit", text)

    def test_plugin_profile_and_cost_lifecycle(self):
        manifest = {"description": "Test", "tools": ["system_tool"], "workflow": ""}
        ok, _ = self.call("plugin_tool", action="install", name="demo", manifest=json.dumps(manifest))
        self.assertTrue(ok)
        ok, text = self.call("plugin_tool", action="list")
        self.assertIn("demo", text)
        ok, _ = self.call("plugin_tool", action="disable", name="demo")
        self.assertTrue(ok)
        profile = {"model": "q4km", "temperature": 0.3, "thinking_depth": "extended"}
        ok, _ = self.call("profile_tool", action="add", name="arbeit", profile=json.dumps(profile))
        self.assertTrue(ok)
        ok, text = self.call("profile_tool", action="get", name="arbeit")
        self.assertIn("q4km", text)
        ok, _ = self.call("cost_tool", action="set_price", model="q4km", price_in=1, price_out=2)
        self.assertTrue(ok)
        ok, _ = self.call("cost_tool", action="record", model="q4km",
                          prompt_tokens=1_000_000, completion_tokens=500_000)
        self.assertTrue(ok)
        ok, text = self.call("cost_tool", action="report")
        self.assertIn("2.000000", text)

    def test_quality_data_document_and_media(self):
        ok, text = self.call("quality_tool", action="syntax", path="src")
        self.assertTrue(ok, text)
        self.assertIn("0 Fehler", text)
        (Path(self.temp.name) / "src" / "bad.py").write_text("def (:\n", encoding="utf-8")
        ok, text = self.call("quality_tool", action="syntax", path="src")
        self.assertIn("1 Fehler", text)
        ok, text = self.call("data_tool", action="stats", path="src/b.txt")
        self.assertTrue(ok, text)
        self.assertIn("alpha", text)
        ok, text = self.call("data_tool", action="chart", path="src/b.txt", output="chart.svg")
        self.assertTrue(ok, text)
        self.assertIn("<svg", (Path(self.temp.name) / "chart.svg").read_text(encoding="utf-8"))
        ok, text = self.call("data_tool", action="report", path="src/b.txt", output="report.md")
        self.assertTrue(ok, text)
        ok, text = self.call("document_tool", action="create", output="note.md", content="# Hallo")
        self.assertTrue(ok, text)
        ok, text = self.call("document_tool", action="convert", path="note.md", output="note.html", fmt="html")
        self.assertTrue(ok, text)
        self.assertIn("<!doctype html>", (Path(self.temp.name) / "note.html").read_text(encoding="utf-8"))
        ok, text = self.call("media_tool", action="probe")
        self.assertTrue(ok, text)
        self.assertIn("ffmpeg=", text)
        ok, text = self.call("media_tool", action="diagram", prompt="A -> B", output="diag.svg")
        self.assertTrue(ok, text)
        ok, text = self.call("media_tool", action="image_generate", prompt="test")
        self.assertTrue(ok)  # nicht konfiguriert => klar gemeldet, kein Fake
        self.assertIn("Medien-API", text)

    def test_pdf_reader_returns_page_scoped_text_and_structured_tables(self):
        import sys
        import types

        class Page:
            def __init__(self, text, tables=()):
                self.text = text
                self.tables = tables

            def extract_text(self, **kwargs):
                return self.text

            def extract_tables(self):
                return self.tables

        class Pdf:
            pages = [
                Page("First page text"),
                Page("Second page text", [[ ["Name", "Count"], ["A", "3"] ]]),
            ]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        pdfplumber = types.SimpleNamespace(open=lambda _path: Pdf())
        sample = Path(self.temp.name) / "sample.pdf"
        sample.write_bytes(b"%PDF-1.7\nfixture")
        with patch.dict(sys.modules, {"pdfplumber": pdfplumber}):
            ok, output = self.call(
                "document_tool", action="read", path="sample.pdf",
                page_start=2, page_count=1, include_tables=True,
            )

        self.assertTrue(ok, output)
        self.assertIn("Seite 2 von 2", output)
        self.assertIn("Second page text", output)
        self.assertNotIn("First page text", output)
        self.assertIn("Name | Count", output)
        self.assertIn("A | 3", output)

    def test_pdf_reader_cursor_resumes_page_content_without_false_scan_warning(self):
        import sys
        import types

        class Page:
            def extract_text(self, **kwargs):
                return "0123456789" * 300

            def extract_tables(self):
                return []

        class Pdf:
            pages = [Page()]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        pdfplumber = types.SimpleNamespace(open=lambda _path: Pdf())
        sample = Path(self.temp.name) / "long.pdf"
        sample.write_bytes(b"%PDF-1.7\nfixture")
        with patch.dict(sys.modules, {"pdfplumber": pdfplumber}):
            ok, first = self.call(
                "document_tool", action="read", path="long.pdf", page_count=1,
                max_chars=1200,
            )
            cursor = re.search(r"page_offset=(\d+)", first)
            self.assertTrue(cursor, first)
            offset = int(cursor.group(1))
            ok_next, second = self.call(
                "document_tool", action="read", path="long.pdf", page_start=1,
                page_count=1, page_offset=offset, max_chars=1200,
            )

        self.assertTrue(ok, first)
        self.assertTrue(ok_next, second)
        self.assertIn("0123456789", first)
        self.assertIn("PDF-Ausgabe gekürzt", first)
        self.assertIn("0123456789", second)
        self.assertNotIn("möglicherweise ein Scan", second)
        self.assertLessEqual(len(first), 1200)
        self.assertLessEqual(len(second), 1200)

    def test_pdf_reader_cursor_includes_tables_without_silent_row_loss(self):
        import sys
        import types

        class Page:
            def extract_text(self, **kwargs):
                return "Page text"

            def extract_tables(self):
                return [[ ["row", "value"] ] + [[f"row-{i}", "x" * 80] for i in range(1, 50)]]

        class Pdf:
            pages = [Page()]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        pdfplumber = types.SimpleNamespace(open=lambda _path: Pdf())
        sample = Path(self.temp.name) / "table.pdf"
        sample.write_bytes(b"%PDF-1.7\nfixture")
        with patch.dict(sys.modules, {"pdfplumber": pdfplumber}):
            offset = 0
            chunks = []
            for _ in range(10):
                ok, chunk = self.call(
                    "document_tool", action="read", path="table.pdf", page_start=1,
                    page_count=1, page_offset=offset, max_chars=1200,
                )
                self.assertTrue(ok, chunk)
                self.assertLessEqual(len(chunk), 1200)
                chunks.append(chunk)
                cursor = re.search(r"page_offset=(\d+)", chunk)
                if not cursor:
                    break
                offset = int(cursor.group(1))

        combined = "\n".join(chunks)
        self.assertIn("row-1", combined)
        self.assertIn("row-49", combined)
        self.assertFalse(re.search(r"page_offset=(\d+)", chunks[-1]))

    def test_docx_reader_preserves_paragraph_and_table_order(self):
        import sys

        class Paragraph:
            text = "Overview"
            style = types.SimpleNamespace(name="Heading 1")

        class Cell:
            def __init__(self, text):
                self.text = text

        class Table:
            rows = [types.SimpleNamespace(cells=[Cell("Name"), Cell("Value")]),
                    types.SimpleNamespace(cells=[Cell("Mode"), Cell("Ready")])]

        class Document:
            def iter_inner_content(self):
                return iter([Paragraph(), Table()])

        sample = Path(self.temp.name) / "report.docx"
        sample.write_bytes(b"fixture")
        with patch.dict(sys.modules, {"docx": types.SimpleNamespace(Document=lambda _path: Document())}):
            ok, output = self.call("document_tool", action="read", path="report.docx")

        self.assertTrue(ok, output)
        self.assertLess(output.index("Overview"), output.index("Tabelle (Block 2)"))
        self.assertIn("Heading 1", output)
        self.assertIn("Mode | Ready", output)

    def test_xlsx_reader_uses_read_only_rows_and_requested_range(self):
        import sys

        class Worksheet:
            title = "Inventory"
            max_row = 4
            max_column = 2

            def iter_rows(self, **kwargs):
                self.kwargs = kwargs
                return iter([("two", 2), ("three", 3)])

        class Workbook:
            worksheets = [Worksheet()]
            closed = False

            def close(self):
                self.closed = True

        workbook = Workbook()
        def load_workbook(_path, **kwargs):
            workbook.kwargs = kwargs
            return workbook

        sample = Path(self.temp.name) / "inventory.xlsx"
        sample.write_bytes(b"fixture")
        with patch.dict(sys.modules, {"openpyxl": types.SimpleNamespace(load_workbook=load_workbook)}):
            ok, output = self.call(
                "document_tool", action="read", path="inventory.xlsx",
                sheet_start=1, row_start=2, row_count=2,
            )

        self.assertTrue(ok, output)
        self.assertTrue(workbook.kwargs["read_only"])
        self.assertEqual(workbook.kwargs["data_only"], False)
        self.assertEqual(workbook.worksheets[0].kwargs["min_row"], 2)
        self.assertEqual(workbook.worksheets[0].kwargs["max_row"], 3)
        self.assertIn("Sheet: Inventory", output)
        self.assertIn("three | 3", output)
        self.assertTrue(workbook.closed)

    def test_pptx_reader_extracts_slide_text_and_table_cells(self):
        import sys

        text_shape = types.SimpleNamespace(
            has_text_frame=True,
            text_frame=types.SimpleNamespace(text="Summary"),
            has_table=False,
        )
        table = types.SimpleNamespace(rows=[
            types.SimpleNamespace(cells=[types.SimpleNamespace(text="Key"),
                                         types.SimpleNamespace(text="Value")]),
        ])
        table_shape = types.SimpleNamespace(has_text_frame=False, has_table=True, table=table)
        presentation = types.SimpleNamespace(slides=[
            types.SimpleNamespace(shapes=[text_shape, table_shape]),
        ])
        sample = Path(self.temp.name) / "briefing.pptx"
        sample.write_bytes(b"fixture")
        with patch.dict(sys.modules, {"pptx": types.SimpleNamespace(Presentation=lambda _path: presentation)}):
            ok, output = self.call("document_tool", action="read", path="briefing.pptx")

        self.assertTrue(ok, output)
        self.assertIn("Folie 1", output)
        self.assertLess(output.index("Summary"), output.index("Tabelle 1"))
        self.assertIn("Key | Value", output)

    def test_office_reader_continues_large_content_at_exact_character_offset(self):
        import sys

        text_shape = types.SimpleNamespace(
            has_text_frame=True,
            text_frame=types.SimpleNamespace(text="A" * 1500 + "END"),
            has_table=False,
        )
        presentation = types.SimpleNamespace(slides=[
            types.SimpleNamespace(shapes=[text_shape]),
        ])
        sample = Path(self.temp.name) / "long.pptx"
        sample.write_bytes(b"fixture")
        with patch.dict(sys.modules, {"pptx": types.SimpleNamespace(Presentation=lambda _path: presentation)}):
            ok, first = self.call(
                "document_tool", action="read", path="long.pptx", max_chars=1000,
            )
            cursor = re.search(r"content_offset=(\d+)", first)
            self.assertTrue(cursor, first)
            ok_next, second = self.call(
                "document_tool", action="read", path="long.pptx",
                content_offset=int(cursor.group(1)), max_chars=1000,
            )

        self.assertTrue(ok, first)
        self.assertTrue(ok_next, second)
        self.assertIn("PPTX: long.pptx", first)
        self.assertIn("END", second)
        self.assertLessEqual(len(first), 1000)
        self.assertLessEqual(len(second), 1000)

    def test_task_ids_survive_deletions_and_updates_keep_priority(self):
        for number in range(7):
            ok, _ = self.call("task_tool", action="add", title=f"T{number}")
            self.assertTrue(ok)
        self.assertTrue(self.call("task_tool", action="remove", task_id="T0004")[0])
        self.assertTrue(self.call("task_tool", action="remove", task_id="T0005")[0])
        ok, text = self.call("task_tool", action="add", title="nach Loeschung")
        self.assertTrue(ok, text)
        critical_id = re.search(r"T\d{4}", text).group(0)
        ok, text = self.call("task_tool", action="add", title="kritisch", priority="critical")
        self.assertTrue(ok, text)
        critical_id = re.search(r"T\d{4}", text).group(0)
        self.assertTrue(self.call("task_tool", action="update", task_id=critical_id,
                                  status="done")[0])
        ok, text = self.call("task_tool", action="get", task_id=critical_id)
        self.assertTrue(ok)
        self.assertIn("critical", text)

    def test_unknown_dependency_blocks_ready_state(self):
        ok, _ = self.call("task_tool", action="add", title="wartet",
                          deps=json.dumps(["T9999"]))
        self.assertTrue(ok)
        ok, text = self.call("task_tool", action="next")
        self.assertTrue(ok)
        self.assertNotIn("wartet", text)

    def test_schedule_uses_sanitized_key_and_cron(self):
        ok, text = self.call("schedule_tool", action="add", name="Daily Build",
                             every_seconds=60, cron="* * * * *")
        self.assertTrue(ok, text)
        ok, _ = self.call("schedule_tool", action="remove", name="Daily Build")
        self.assertTrue(ok)
        ok, text = self.call("schedule_tool", action="add", name="Cron Job", cron="* * * * *")
        self.assertTrue(ok, text)
        ok, text = self.call("schedule_tool", action="due")
        self.assertTrue(ok)
        self.assertIn("Cron_Job", text)

    def test_schedule_rejects_invalid_cron_without_persisting_job(self):
        ok, text = self.call("schedule_tool", action="add", name="Bad Cron",
                             cron="61 * * * *")
        self.assertFalse(ok)
        self.assertIn("Cron", text)
        ok, text = self.call("schedule_tool", action="list")
        self.assertTrue(ok)
        self.assertNotIn("Bad_Cron", text)

    def test_schedule_rejects_nonpositive_intervals(self):
        ok, text = self.call("schedule_tool", action="add", name="Bad Interval",
                             every_seconds=-5)
        self.assertFalse(ok)
        self.assertIn("every_seconds", text)
        ok, text = self.call("schedule_tool", action="list")
        self.assertTrue(ok)
        self.assertNotIn("Bad_Interval", text)

    def test_schedule_rejects_sanitized_name_collision(self):
        ok, text = self.call("schedule_tool", action="add", name="A/B",
                             every_seconds=60)
        self.assertTrue(ok, text)
        ok, text = self.call("schedule_tool", action="add", name="A?B",
                             every_seconds=120)
        self.assertFalse(ok)
        self.assertIn("existiert", text)

    def test_workflow_rejects_allow_missing_and_mutating_steps(self):
        steps = [{"tool": "write_file", "args": {"path": "x.txt", "content": "x"}}]
        ok, text = self.call("workflow_tool", action="add", name="boese",
                             steps=json.dumps(steps), allow_missing=True)
        self.assertFalse(ok)
        self.assertIn("allow_missing", text)
        ok, text = self.call("workflow_tool", action="add", name="write",
                             steps=json.dumps(steps))
        self.assertFalse(ok)
        self.assertIn("Whitelist", text)

    def test_git_confirm_guards_mutating_actions(self):
        ok, text = self.call("git_tool", action="pr_create", message="x", confirm=False)
        self.assertFalse(ok)
        self.assertIn("confirm=True", text)
        ok, text = self.call("git_tool", action="branch", branch="x", confirm=False)
        self.assertFalse(ok)
        self.assertIn("confirm=True", text)
        # `git notes add -m` schreibt refs/notes/* und ist damit mutierend,
        # auch wenn kein Arbeitsverzeichnis beruehrt wird (Runde 21).
        ok, text = self.call("git_tool", action="notes", message="x", confirm=False)
        self.assertFalse(ok)
        self.assertIn("confirm=True", text)

    def test_listener_flag_is_detected_without_starting_a_process(self):
        for command in ("python app.py --port 8000", "python app.py -p 8000"):
            ok, text = self.call("shell_tool", command=command)
            self.assertFalse(ok)
            self.assertIn("allow_listener", text)

    def test_temp_clean_rejects_dot(self):
        self.assertTrue(self.call("temp_tool", action="create")[0])
        ok, text = self.call("temp_tool", action="clean", name=".")
        self.assertFalse(ok)
        self.assertIn("konkreter Verzeichnisname", text)

    def test_sandbox_allow_paths_and_parallel_checks(self):
        self.assertTrue(self.call("sandbox_tool", action="allow_path", target="sub")[0])
        ok, text = self.call("sandbox_tool", action="check", target="C:/andere/stelle")
        self.assertTrue(ok)
        self.assertIn("Erlaubt: False", text)
        calls = json.dumps([
            {"tool": "sandbox_tool", "args": {"action": "check", "target": "a"}},
            {"tool": "sandbox_tool", "args": {"action": "check", "target": "b"}},
        ])
        ok, text = self.call("parallel_tool", calls=calls)
        self.assertFalse(ok)
        self.assertIn("nicht read-only", text)

    def test_database_blocks_attach_and_commits_cte_writes(self):
        ok, text = self.call("database_tool", action="execute", path="db.sqlite", sql=(
            "ATTACH DATABASE 'outside.db' AS x; CREATE TABLE x.t(i);"
        ))
        self.assertFalse(ok)
        self.assertIn("ATTACH", text)
        self.assertFalse((Path(self.temp.name) / "outside.db").exists())
        self.assertTrue(self.call("database_tool", action="execute", path="db2.sqlite",
                                  sql="CREATE TABLE t(i);")[0])
        self.assertTrue(self.call("database_tool", action="query", path="db2.sqlite",
                                  sql="WITH x(v) AS (VALUES(1)) INSERT INTO t SELECT v FROM x")[0])
        ok, text = self.call("database_tool", action="query", path="db2.sqlite",
                             sql="SELECT count(*) AS n FROM t")
        self.assertTrue(ok)
        self.assertIn("1", text)

    def test_database_blocks_attach_hidden_behind_comments_and_migrations(self):
        """Runde 17: `^\\s*attach` war via SQL-Kommentaren umgehbar."""
        outside = Path(self.temp.name) / "outside_comment.db"
        for action in ("query", "execute", "migrate"):
            for prefix in ("-- x\n", "/*x*/ "):
                with self.subTest(action=action, prefix=prefix):
                    suffix = f"ATTACH DATABASE '{outside.as_posix()}' AS x"
                    if action == "migrate":
                        ok, text = self.call("database_tool", action="migrate",
                                             path="db_comment.sqlite",
                                             migrations=json.dumps([prefix + suffix]))
                    else:
                        ok, text = self.call("database_tool", action=action,
                                             path="db_comment.sqlite", sql=prefix + suffix)
                    self.assertFalse(ok, text)
                    self.assertIn("ATTACH", text)
                    self.assertFalse(outside.exists())

    def test_model_validate_accepts_json_numbers_and_watch_long_names(self):
        schema = json.dumps({"properties": {"x": {"type": "number"}}})
        ok, text = self.call("model_tool", action="validate", schema=schema,
                             payload=json.dumps({"x": 3}))
        self.assertTrue(ok, text)
        long_name = "w" * 120
        self.assertTrue(self.call("watch_tool", action="add", name=long_name,
                                  url="https://example.com")[0])
        ok, _ = self.call("watch_tool", action="remove", name=long_name)
        self.assertTrue(ok)

    def test_ui_contract_covers_new_panels_and_actions(self):
        self.assertIn("platform", UI_PANELS)
        for action in ("show_platform", "show_tasks", "platform_state", "webhook_fired"):
            self.assertIn(action, UI_ACTIONS)
        renderer = Path(__file__).resolve().parents[1].parent / "frontend" / "renderer" / "app.js"
        source = renderer.read_text(encoding="utf-8")
        for token in ("loadPlatformState", "btnPlatformReload", '"show_platform"'):
            self.assertIn(token, source)


if __name__ == "__main__":
    unittest.main()



