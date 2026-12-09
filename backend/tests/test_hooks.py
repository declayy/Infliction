"""Tests fuer deterministische Lifecycle-Hooks."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from hooks import HOOK_EVENTS, HookManager


def _write_config(root: Path, data: dict) -> None:
    folder = root / ".infliction"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hooks.json").write_text(json.dumps(data), encoding="utf-8")


class HookConfigTests(unittest.TestCase):
    def test_no_config_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = HookManager(Path(tmp))
            self.assertTrue(hooks.pre_tool_use("write_file", {"path": "x.py"}).allowed)
            self.assertEqual(hooks.errors, [])

    def test_all_events_recognized(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"version": 1, "hooks": {event: [] for event in HOOK_EVENTS}})
            hooks = HookManager(root)
            for event in HOOK_EVENTS:
                self.assertIn(event, hooks.rules)

    def test_malformed_config_is_nonfatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".infliction").mkdir(parents=True, exist_ok=True)
            (root / ".infliction" / "hooks.json").write_text("{not json", encoding="utf-8")
            hooks = HookManager(root)
            self.assertTrue(hooks.pre_tool_use("read_file", {}).allowed)
            self.assertTrue(hooks.errors)


class PreToolUseTests(unittest.TestCase):
    def test_deny_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PreToolUse": [
                {"matcher": "write_file", "deny": True, "reason": "Schreiben gesperrt"},
            ]}})
            hooks = HookManager(root)
            result = hooks.pre_tool_use("write_file", {"path": "a.py"})
            self.assertTrue(result.blocked)
            self.assertIn("Schreiben gesperrt", result.reason)
            self.assertTrue(hooks.pre_tool_use("read_file", {"path": "a.py"}).allowed)

    def test_deny_paths_matcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PreToolUse": [
                {"matcher": "write_file", "deny_paths": ["secrets\\"],
                 "reason": "secrets geschuetzt"},
            ]}})
            hooks = HookManager(root)
            self.assertTrue(hooks.pre_tool_use("write_file", {"path": "secrets/key.pem"}).blocked)
            self.assertTrue(hooks.pre_tool_use("write_file", {"path": "src/main.py"}).allowed)

    def test_warn_injects_context_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PreToolUse": [
                {"matcher": "web_search", "warn": "Quellen kritisch pruefen"},
            ]}})
            hooks = HookManager(root)
            result = hooks.pre_tool_use("web_search", {})
            self.assertTrue(result.allowed)
            self.assertIn("Quellen kritisch pruefen", result.context)


class PostToolUseTests(unittest.TestCase):
    def test_require_ok_blocks_failed_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PostToolUse": [
                {"matcher": "run_tests", "require_ok": True,
                 "reason": "Tests muessen bestehen"},
            ]}})
            hooks = HookManager(root)
            self.assertTrue(hooks.post_tool_use("run_tests", {}, False, "FEHLER").blocked)
            self.assertTrue(hooks.post_tool_use("run_tests", {}, True, "OK").allowed)

    def test_require_output_pattern(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PostToolUse": [
                {"matcher": "run_tests", "require_output": ["passed"]},
            ]}})
            hooks = HookManager(root)
            self.assertTrue(hooks.post_tool_use("run_tests", {}, True, "0 passed").allowed)
            self.assertTrue(hooks.post_tool_use("run_tests", {}, True, "0 failed").blocked)


class LifecycleHookTests(unittest.TestCase):
    def test_pre_compact_injects_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PreCompact": [
                {"inject_context": "Alte Tool-Ausgaben zuerst verwerfen."},
            ]}})
            hooks = HookManager(root)
            self.assertIn("PreCompact", HOOK_EVENTS)
            self.assertIn("Alte Tool-Ausgaben", hooks.pre_compact("ctx voll").context)

    def test_all_lifecycle_events_have_callable_methods(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = HookManager(Path(tmp))
            for name, call in (
                ("SessionStart", hooks.session_start),
                ("PreCompact", hooks.pre_compact),
                ("Stop", hooks.stop),
                ("SubagentStop", hooks.subagent_stop),
                ("Notification", lambda: hooks.notify("Test")),
            ):
                with self.subTest(event=name):
                    self.assertTrue(call().allowed)


class CommandSafetyTests(unittest.TestCase):
    def test_commands_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"Stop": [{"command": "calc.exe"}]}})
            hooks = HookManager(root)
            result = hooks.stop()
            self.assertEqual(result.commands, [])
            self.assertEqual(hooks.run_commands(result), [])

    def test_project_cannot_self_approve_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "allow_commands": True,
                "hooks": {"Stop": [{"command": "echo hi"}]},
            })
            with patch.dict("os.environ", {"INFLECTION_ALLOW_HOOK_COMMANDS": ""},
                            clear=False):
                hooks = HookManager(root)
            self.assertFalse(hooks.allow_commands)
            self.assertEqual(hooks.stop().commands, [])

    def test_instance_opt_in_enables_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "allow_commands": True,
                "hooks": {"Stop": [{"command": "echo ha"}]},
            })
            with patch.dict("os.environ", {"INFLECTION_ALLOW_HOOK_COMMANDS": "1"},
                            clear=False):
                hooks = HookManager(root)
            self.assertTrue(hooks.allow_commands)
            self.assertEqual(len(hooks.stop().commands), 1)

    def test_shell_metacharacters_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "allow_commands": True,
                "hooks": {"Stop": [{"command": "echo hi && calc.exe"}]},
            })
            with patch.dict("os.environ", {"INFLECTION_ALLOW_HOOK_COMMANDS": "1"},
                            clear=False):
                hooks = HookManager(root)
            result = hooks.stop()
            self.assertEqual(result.commands, [])

    def test_shell_metacharacters_rejected_in_explicit_argv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "allow_commands": True,
                "hooks": {"Stop": [
                    {"command": ["cmd.exe", "/c", "echo hi & calc.exe"]},
                ]},
            })
            with patch.dict("os.environ", {"INFLECTION_ALLOW_HOOK_COMMANDS": "1"},
                            clear=False):
                hooks = HookManager(root)
            self.assertEqual(hooks.stop().commands, [])

    def test_non_string_commands_are_ignored_without_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "allow_commands": True,
                "hooks": {"Stop": [{"command": 1}, {"command": True}]},
            })
            with patch.dict("os.environ", {"INFLECTION_ALLOW_HOOK_COMMANDS": "1"},
                            clear=False):
                hooks = HookManager(root)
            self.assertEqual(hooks.stop().commands, [])

    def test_deny_paths_covers_rename_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PreToolUse": [
                {"matcher": "rename_path", "deny_paths": ["protected/"],
                 "reason": "geschuetzt"},
            ]}})
            hooks = HookManager(root)
            result = hooks.pre_tool_use(
                "rename_path", {"src": "protected/secret.txt", "dst": "public/x.txt"},
            )
            self.assertTrue(result.blocked)

    def test_deny_paths_covers_platform_output_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"hooks": {"PreToolUse": [
                {"matcher": "data_tool", "deny_paths": ["protected/"],
                 "reason": "geschuetzt"},
            ]}})
            hooks = HookManager(root)
            blocked = hooks.pre_tool_use("data_tool", {
                "action": "filter", "path": "in.csv", "column": "c",
                "value": "x", "output": "protected/leak.csv",
            })
            self.assertTrue(blocked.blocked)
            self.assertIn("geschuetzt", blocked.reason)
            self.assertTrue(hooks.pre_tool_use("data_tool", {
                "action": "filter", "path": "in.csv", "column": "c",
                "value": "x", "output": "public/clean.csv",
            }).allowed)


if __name__ == "__main__":
    unittest.main()
