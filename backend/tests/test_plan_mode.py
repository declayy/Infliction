"""Tests fuer Plan Mode (read-only Planung, Freigabe nur durch Benutzer)."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from crypto import LockedError, Vault
import plan_mode
from plan_mode import PLAN_REGISTRY, PLAN_TOOLS, PlanRegistry, is_plan_tool


def make_registry(root: Path) -> PlanRegistry:
    app_data = root / "app-private"
    return PlanRegistry(vault=Vault(app_data / "keys"), state_dir=app_data / "plans")


class PlanToolTests(unittest.TestCase):
    def test_plan_mode_rejects_browser_actions_that_can_submit_or_mutate(self):
        guard = getattr(plan_mode, "plan_mode_action_error", None)
        self.assertTrue(callable(guard), "plan-mode action guard is missing")
        for action in ("click", "fill", "type_text", "press"):
            with self.subTest(action=action):
                error = guard(
                    "browser_control", {"action": action},
                )
                self.assertIn("Planmodus", error)
                self.assertIn(action, error)

    def test_plan_mode_allows_browser_research_actions(self):
        guard = getattr(plan_mode, "plan_mode_action_error", None)
        self.assertTrue(callable(guard), "plan-mode action guard is missing")
        for action in ("list_tabs", "snapshot", "extract_text", "get_links", "search", "read_posts"):
            with self.subTest(action=action):
                self.assertEqual(
                    guard("browser_control", {"action": action}),
                    "",
                )

    def test_write_tools_not_allowed_in_plan(self):
        for name in ("write_file", "append_file", "replace_in_file", "delete_path",
                     "run_tests", "build_exe", "lab_control", "delegate_task"):
            self.assertFalse(is_plan_tool(name), name)

    def test_read_tools_allowed_in_plan(self):
        for name in ("read_file", "grep", "list_dir", "web_search", "self_review",
                     "plan_tool", "browser_control"):
            self.assertIn(name, PLAN_TOOLS)


class PlanStateTests(unittest.TestCase):
    def test_structured_plan_renders_dependencies_and_acceptance_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            state = registry.submit(
                "p", "Build and verify the feature", Path(tmp), steps=[
                    {
                        "id": "inspect", "title": "Inspect existing code",
                        "depends_on": [],
                        "acceptance_criteria": ["Relevant files are listed with paths."],
                    },
                    {
                        "id": "implement", "title": "Implement the feature",
                        "depends_on": ["INSPECT"],
                        "acceptance_criteria": ["The feature is covered by a passing test."],
                    },
                ],
            )

        self.assertIn("### inspect — Inspect existing code", state["plan"])
        self.assertIn("Abhängig von: keine", state["plan"])
        self.assertIn("### implement — Implement the feature", state["plan"])
        self.assertIn("Abhängig von: inspect", state["plan"])
        self.assertIn("The feature is covered by a passing test.", state["plan"])

    def test_structured_plan_rejects_missing_criteria_and_dependency_cycles(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            with self.assertRaisesRegex(ValueError, "acceptance_criteria"):
                registry.submit("p", "Build it", Path(tmp), steps=[{
                    "id": "one", "title": "Build", "depends_on": [],
                }])
            with self.assertRaisesRegex(ValueError, "zyklus"):
                registry.submit("p", "Build it", Path(tmp), steps=[
                    {
                        "id": "one", "title": "First", "depends_on": ["two"],
                        "acceptance_criteria": ["First is verified."],
                    },
                    {
                        "id": "two", "title": "Second", "depends_on": ["one"],
                        "acceptance_criteria": ["Second is verified."],
                    },
                ])

    def test_legacy_plan_without_state_file_requires_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / ".infliction" / "plan.md"
            path.parent.mkdir(parents=True)
            path.write_text("Legacy plan", encoding="utf-8")

            state = make_registry(Path(tmp)).status("p", root)

            self.assertEqual(state["status"], "awaiting_approval")
            self.assertTrue(state["active"])
            self.assertIn("Legacy plan", state["plan"])

    def test_workspace_status_forgery_cannot_grant_approval(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            forged = root / ".infliction" / "plan-state.json"
            forged.parent.mkdir(parents=True)
            forged.write_text(json.dumps({
                "project_id": "p", "status": "approved", "active": False,
                "task": "forged", "plan": "forged approval",
            }), encoding="utf-8")
            (forged.parent / "plan.md").write_text("Review only", encoding="utf-8")

            state = make_registry(root).status("p", root)

            self.assertEqual(state["status"], "awaiting_approval")
            self.assertTrue(state["active"])
            self.assertEqual(make_registry(root).approved_context("p", root), "")

    def test_encrypted_approval_cannot_be_replayed_for_another_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source_root = base / "source"
            target_root = base / "target"
            source_root.mkdir()
            target_root.mkdir()
            registry = make_registry(base)
            source = registry.for_project("source-project", source_root)
            registry.submit("source-project", "Approved plan", source_root)
            registry.approve("source-project", source_root)
            target = registry.for_project("target-project", target_root)
            target._state_path().parent.mkdir(parents=True, exist_ok=True)
            target._state_path().write_bytes(source._state_path().read_bytes())

            restarted = make_registry(base)
            restored = restarted.status("target-project", target_root)

            self.assertNotEqual(restored["status"], "approved")
            self.assertEqual(restarted.approved_context("target-project", target_root), "")

    def test_same_project_id_is_isolated_across_workspace_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root_a = base / "workspace-a"
            root_b = base / "workspace-b"
            root_a.mkdir()
            root_b.mkdir()
            registry = make_registry(base)

            registry.activate("shared-id", root_a, "Task for workspace A")
            registry.submit("shared-id", "Plan for workspace A", root_a)
            registry.approve("shared-id", root_a)

            other_state = registry.status("shared-id", root_b)

            self.assertEqual(other_state["status"], "off")
            self.assertEqual(other_state["task"], "")
            self.assertEqual(registry.approved_context("shared-id", root_b), "")
            context_a = registry.approved_context("shared-id", root_a)
            self.assertIn("Task for workspace A", context_a)
            self.assertIn("Plan for workspace A", context_a)
            with self.assertRaisesRegex(ValueError, "Workspace-Wurzel erforderlich"):
                registry.status("shared-id")

    def test_locked_vault_does_not_leave_unpersisted_approval_in_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key_dir = root / "app-private" / "keys"
            unlocked = Vault(key_dir)
            unlocked.set_password("test-passphrase")
            locked = Vault(key_dir, create=False)
            registry = PlanRegistry(vault=locked, state_dir=root / "app-private" / "plans")
            state = registry.for_project("p", root)

            from unittest.mock import patch
            with patch.object(locked, "encrypt", side_effect=LockedError("locked")):
                with self.assertRaises(LockedError):
                    registry.approve("p", root)

            self.assertEqual(state.status, "off")
            self.assertFalse(state.active)

    def test_pending_and_approved_plan_survive_registry_restart_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = make_registry(root)
            first.activate("p", root, "Baue einen Buchmanager mit JSON-Speicherung")
            first.submit("p", "1. Modell entwerfen\n2. CRUD bauen\n3. Tests ausfuehren")

            restarted = make_registry(root)
            pending = restarted.status("p", root)
            self.assertEqual(pending["status"], "awaiting_approval")
            self.assertTrue(pending["active"])
            self.assertEqual(pending["task"], "Baue einen Buchmanager mit JSON-Speicherung")
            self.assertIn("3. Tests ausfuehren", pending["plan"])

            restarted.approve("p", root)
            after_approval_restart = make_registry(root)
            self.assertEqual(after_approval_restart.status("p", root)["status"], "approved")
            context = after_approval_restart.approved_context("p", root)
            self.assertIn("Buchmanager mit JSON-Speicherung", context)
            self.assertIn("1. Modell entwerfen", context)
            self.assertEqual(make_registry(Path(tmp)).approved_context("p", root), "")

    def test_cancelled_plan_does_not_reappear_after_registry_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = make_registry(Path(tmp))
            registry.activate("p", root, "Aufgabe")
            registry.submit("p", "Plan")
            registry.cancel("p")

            restarted = make_registry(root)
            state = restarted.status("p", root)
            self.assertEqual(state["status"], "cancelled")
            self.assertFalse(state["active"])
            self.assertEqual(restarted.approved_context("p", root), "")

    def test_failed_consumption_keeps_approved_plan_available(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = make_registry(Path(tmp))
            state = registry.for_project("p", root)
            registry.submit("p", "A verified plan")
            registry.approve("p")

            with patch.object(state, "_persist", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    registry.approved_context("p", root)

            self.assertEqual(state.status, "approved")
            self.assertIn("A verified plan", registry.approved_context("p", root))

    def test_approved_plan_is_consumed_by_only_one_concurrent_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            root = Path(tmp)
            registry.submit("p", "Approved plan", root)
            registry.approve("p", root)
            start = threading.Barrier(12)
            results = []

            def consume():
                start.wait()
                results.append(registry.approved_context("p", root))

            threads = [threading.Thread(target=consume) for _ in range(12)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(sum(bool(result) for result in results), 1)

    def test_submission_from_inactive_state_keeps_write_gate_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            state = registry.for_project("p", Path(tmp))

            registry.submit("p", "1. Prüfen\n2. Umsetzen")

            self.assertTrue(state.active)
            self.assertEqual(state.status, "awaiting_approval")

    def test_write_tool_is_blocked_after_submission_until_approval(self):
        import asyncio
        from agent import Agent
        from tools import Workspace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("before\n", encoding="utf-8")
            registry = make_registry(Path(tmp))
            state = registry.for_project("p", root)
            registry.submit("p", "Review app.py")
            agent = Agent(None, Workspace(root), "test", reflections=False, plan_state=state)

            async def run():
                return [event async for event in agent._exec_tools(
                    [{"role": "user", "content": "Implement the approved plan"}],
                    [{"id": "write", "name": "write_file",
                      "arguments": {"path": "app.py", "content": "after\n"}}],
                )]

            events = asyncio.run(run())

            result = next(event for event in events if event.get("type") == "tool_result")
            self.assertFalse(result["ok"])
            self.assertIn("Planmodus aktiv", result["preview"])
            self.assertEqual(target.read_text(encoding="utf-8"), "before\n")

    def test_browser_form_action_is_blocked_in_plan_mode(self):
        import asyncio
        from unittest.mock import patch
        from agent import Agent
        from tools import Workspace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = make_registry(root)
            state = registry.for_project("p", root)
            registry.activate("p", root, "Review a website")
            agent = Agent(None, Workspace(root), "test", reflections=False, plan_state=state)

            async def run():
                return [event async for event in agent._exec_tools(
                    [{"role": "user", "content": "Plan review"}],
                    [{"id": "browser-click", "name": "browser_control",
                      "arguments": {"action": "click", "selector": "button.delete"}}],
                )]

            with patch("tools.browser_control_tool", return_value=(True, "Clicked")) as browser_call:
                events = asyncio.run(run())

            result = next(event for event in events if event.get("type") == "tool_result")
            self.assertFalse(result["ok"])
            self.assertIn("Planmodus", result["preview"])
            browser_call.assert_not_called()

    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            state = registry.for_project("p1", Path(tmp))
            registry.activate("p1", Path(tmp), "Baue Feature X")
            self.assertTrue(state.active)
            self.assertEqual(state.status, "planning")
            self.assertEqual(state.task, "Baue Feature X")

            registry.submit("p1", "1. Datei lesen\n2. Aendern")
            self.assertEqual(state.status, "awaiting_approval")
            self.assertTrue(state.active)
            plan_text = (Path(tmp) / ".infliction" / "plan.md").read_text(encoding="utf-8")
            self.assertIn("2. Aendern", plan_text)

            registry.approve("p1")
            self.assertFalse(state.active)
            self.assertEqual(state.status, "approved")
            self.assertIn("freigegeben", registry.approved_context("p1"))
            self.assertEqual(registry.approved_context("p1"), "")

    def test_cancel_clears_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            registry.activate("p", Path(tmp), "task")
            registry.cancel("p")
            self.assertEqual(registry.status("p")["status"], "cancelled")
            self.assertFalse(registry.status("p")["active"])

    def test_plan_persists_in_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            registry.activate("p", Path(tmp), "task")
            registry.submit("p", "Schritt A\nSchritt B")
            path = Path(tmp) / ".infliction" / "plan.md"
            self.assertIn("Schritt B", path.read_text(encoding="utf-8"))

    def test_failed_plan_persistence_does_not_claim_submission(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            state = registry.for_project("p", Path(tmp))
            registry.activate("p", Path(tmp), "task")
            with patch.object(state, "_save_file", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    registry.submit("p", "Plan")
            self.assertEqual(state.status, "planning")
            self.assertEqual(state.plan, "")
            self.assertFalse((Path(tmp) / ".infliction" / "plan.md").exists())

    def test_atomic_plan_write_preserves_old_file_on_replace_error(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            state = registry.for_project("p", Path(tmp))
            path = Path(tmp) / ".infliction" / "plan.md"
            path.parent.mkdir(parents=True)
            path.write_text("Old plan", encoding="utf-8")
            registry.activate("p", Path(tmp), "task")
            with patch("plan_mode.os.replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    registry.submit("p", "New plan")
            self.assertEqual(path.read_text(encoding="utf-8"), "Old plan")
            self.assertEqual(state.status, "planning")
            self.assertEqual(list(path.parent.glob(".plan-*.tmp")), [])

    def test_registry_isolates_projects(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = make_registry(Path(tmp))
            registry.activate("a", Path(tmp), "A")
            registry.activate("b", Path(tmp), "B")
            self.assertEqual(registry.status("a")["task"], "A")
            self.assertEqual(registry.status("b")["task"], "B")


class PlanToolIntegrationTests(unittest.TestCase):
    def test_plan_tool_submit_rejects_unstructured_plan(self):
        from unittest.mock import patch
        from tools import Workspace, plan_tool
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            key = "test-plan-unstructured"
            registry = make_registry(Path(tmp))
            with patch("plan_mode.PLAN_REGISTRY", registry):
                registry.activate(key, Path(tmp), "task")
                ctx = type("Ctx", (), {"project_id": key})()
                ok, result = plan_tool(
                    ws, context=ctx, action="submit", plan="Mein Plan",
                )
                self.assertFalse(ok)
                self.assertIn("steps", result)
                self.assertEqual(registry.status(key, Path(tmp))["status"], "planning")

    def test_plan_tool_submit_emits_show_plan(self):
        from unittest.mock import patch
        from tools import Workspace, plan_tool, take_ui_action
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            key = "test-plan-submit"
            registry = make_registry(Path(tmp))
            with patch("plan_mode.PLAN_REGISTRY", registry):
                registry.activate(key, Path(tmp), "task")
                ctx = type("Ctx", (), {"project_id": key})()
                ok, text = plan_tool(
                    ws, context=ctx, action="submit", plan="Mein Plan", steps=[
                        {
                            "id": "inspect", "title": "Projekt prüfen",
                            "depends_on": [],
                            "acceptance_criteria": ["Die relevanten Projektdateien sind erfasst."],
                        },
                        {
                            "id": "verify", "title": "Ergebnis prüfen",
                            "depends_on": ["inspect"],
                            "acceptance_criteria": ["Der gewünschte Zustand ist getestet."],
                        },
                    ],
                )
            self.assertTrue(ok)
            clean, action = take_ui_action(text)
            self.assertEqual(action["action"], "show_plan")
            self.assertIn("Mein Plan", action["args"]["plan"])
            self.assertIn("Abhängig von: inspect", action["args"]["plan"])
            self.assertNotIn("__infliction_ui__", clean)


if __name__ == "__main__":
    unittest.main()

