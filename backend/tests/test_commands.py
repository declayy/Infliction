"""Tests fuer Slash-Befehle und Skills mit progressive disclosure."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import commands
from tools import ToolContext, Workspace, run_tool, take_ui_action


class CommandTests(unittest.TestCase):
    def test_builtin_commands_are_listed_immediately(self):
        rows = commands.list_commands(None)
        names = {row["name"] for row in rows}
        self.assertTrue(
            {"review", "test", "plan", "goal", "loop", "checkpoint", "memory", "help", "tools"} <= names
        )
        self.assertTrue(all(row["source"] == "builtin" for row in rows))

    def test_goal_command_persists_and_reports_a_project_goal(self):
        ok, text = commands.load_command(None, "goal")

        self.assertTrue(ok)
        self.assertIn("task_tool", text)
        self.assertIn("action='add'", text)
        self.assertIn("action='list'", text)
        self.assertIn("gib kein ziel als erledigt", text.casefold())
        self.assertIn("nicht beim anlegen beenden", text.casefold())
        self.assertIn("/loop", text)
        self.assertIn(".infliction/tasks/<projekt_id>/active_task.md", text.casefold())
        self.assertIn("passe den plan an", text.casefold())
        self.assertIn("bis alle kriterien", text.casefold())
        self.assertIn("run-budget", text.casefold())

    def test_loop_command_requires_action_and_evidence_until_acceptance(self):
        ok, text = commands.load_command(None, "loop")

        self.assertTrue(ok)
        self.assertIn("Werkzeug", text)
        self.assertIn("pruefe", text)
        self.assertIn("Abnahmekriterien", text)
        self.assertIn("task_tool(action='list')", text)
        self.assertIn("[GOAL]", text)
        self.assertIn("offen", text.casefold())

    def test_goal_command_extracts_requirements_and_requires_evidence_per_criterion(self):
        ok, text = commands.load_command(None, "goal")

        self.assertTrue(ok)
        self.assertIn("requirements", text)
        self.assertIn("acceptance_criteria", text)
        self.assertIn("task_tool(action='verify'", text)
        self.assertIn("Ein bloss behaupteter oder geplanter Schritt ist kein Beleg", text)
        self.assertIn("task_tool(action='decompose'", text)
        self.assertIn("task_tool(action='replan'", text)
        self.assertIn("Begonnene und erledigte Arbeit", text)
        self.assertIn("open_questions", text)
        self.assertIn("source_request", text)
        self.assertIn("alle Teilaufgaben erledigt sind", text)

    def test_loop_slash_command_is_expanded_with_its_task(self):
        invocation = commands.resolve_slash_invocation(
            None, "/loop Behebe die fehlschlagenden API-Tests",
        )

        self.assertIsNotNone(invocation)
        self.assertEqual(invocation["name"], "loop")
        self.assertIn("Behebe die fehlschlagenden API-Tests", invocation["task"])

    def test_goal_slash_command_keeps_the_requested_goal_as_arguments(self):
        invocation = commands.resolve_slash_invocation(
            None, "/goal Erstelle eine kleine Wetter-App",
        )

        self.assertIsNotNone(invocation)
        self.assertEqual(invocation["name"], "goal")
        self.assertIn("Erstelle eine kleine Wetter-App", invocation["task"])

    def test_builtin_prompts_reference_real_tools(self):
        import re
        from tools import TOOL_SCHEMAS

        names = {
            str(schema.get("function", {}).get("name") or "")
            for schema in TOOL_SCHEMAS
        }
        pattern = re.compile(r"(?<![a-z0-9_])[a-z][a-z0-9_]*(?:_tool|_catalog|tests)(?![a-z0-9_])")
        for key, (description, prompt) in commands.BUILTIN_COMMANDS.items():
            with self.subTest(command=key):
                self.assertEqual(description, description.strip())
                self.assertTrue(prompt.strip())
                for token in set(pattern.findall(prompt)):
                    self.assertIn(token, names)

    def test_builtin_prompt_loads(self):
        ok, text = commands.load_command(None, "review")
        self.assertTrue(ok)
        self.assertIn("Self-Review", text)

    def test_exact_slash_invocation_expands_prompt_and_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / ".infliction" / "commands"
            directory.mkdir(parents=True)
            (directory / "audit.md").write_text(
                "Inspect these files: $ARGUMENTS", encoding="utf-8",
            )

            invocation = commands.resolve_slash_invocation(root, "/audit src/app.py tests")

            self.assertIsNotNone(invocation)
            self.assertEqual(invocation["name"], "audit")
            self.assertEqual(invocation["arguments"], "src/app.py tests")
            self.assertIn("Inspect these files: src/app.py tests", invocation["task"])
            self.assertIn("SLASH-BEFEHL /audit", invocation["task"])

    def test_slash_expansion_requires_exact_known_invocation(self):
        self.assertIsNone(commands.resolve_slash_invocation(None, "Please use /review"))
        self.assertIsNone(commands.resolve_slash_invocation(None, "/unknown-command"))

    def test_builtin_slash_invocation_expands_to_agent_task(self):
        invocation = commands.resolve_slash_invocation(None, "/test backend")

        self.assertIsNotNone(invocation)
        self.assertEqual(invocation["source"], "command")
        self.assertIn("run_tests", invocation["task"])
        self.assertIn("backend", invocation["task"])

    def test_slash_arguments_are_appended_when_prompt_has_no_slot(self):
        invocation = commands.resolve_slash_invocation(None, "/review backend/agent.py")

        self.assertIn("backend/agent.py", invocation["task"])

    def test_expanded_slash_prompt_is_not_cut_to_normal_task_limit(self):
        from agent import _task_system_context

        task = "SLASH-BEFEHL /audit\n" + "x" * 9000
        context = _task_system_context(task)

        self.assertGreater(len(context), 8000)
        self.assertIn("x" * 100, context[-150:])

    def test_project_command_uses_frontmatter_description(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / ".infliction" / "commands"
            directory.mkdir(parents=True)
            (directory / "cleanup.md").write_text(
                "---\ndescription: Aufraeumen und pruefen\n---\n"
                "# cleanup\nLoesche temporaere Dateien und teste danach.\n",
                encoding="utf-8",
            )
            rows = commands.list_commands(root)
            row = next(row for row in rows if row["name"] == "cleanup")
            self.assertEqual(row["description"], "Aufraeumen und pruefen")
            self.assertEqual(row["source"], "project")

            ok, text = commands.load_command(root, "cleanup")
            self.assertTrue(ok)
            self.assertIn("Loesche temporaere Dateien", text)
            self.assertNotIn("description:", text)

    def test_skill_progressive_disclosure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skill = root / ".infliction" / "skills" / "forensic"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\ndescription: Forensische Analyse\n---\n"
                "# Forensic\nNutze nur lesende Werkzeuge.\n",
                encoding="utf-8",
            )
            rows = commands.list_skills(root)
            self.assertEqual(rows[0]["description"], "Forensische Analyse")
            self.assertIn("Forensische Analyse", commands.skill_context(root))
            ok, text = commands.load_skill(root, "forensic")
            self.assertTrue(ok)
            self.assertIn("Nutze nur lesende Werkzeuge", text)

    def test_agent_skill_standard_paths_and_global_skills_are_discovered(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as home:
            root = Path(temp)
            home_path = Path(home)
            fixtures = (
                (root / ".agents" / "skills" / "standard", "Standard skill"),
                (root / ".claude" / "skills" / "claude", "Claude skill"),
                (root / ".infliction" / "skills" / "legacy", "Legacy skill"),
                (home_path / ".agents" / "skills" / "global", "Global skill"),
            )
            for directory, description in fixtures:
                directory.mkdir(parents=True)
                (directory / "SKILL.md").write_text(
                    f"---\ndescription: {description}\n---\nInstructions.\n",
                    encoding="utf-8",
                )
            with patch("commands.Path.home", return_value=home_path):
                rows = commands.list_skills(root)
                global_rows = commands.list_skills(None)
                ok, content = commands.load_skill(root, "standard")
            names = {row["name"] for row in rows}
            self.assertTrue({"standard", "claude", "legacy", "global"} <= names)
            self.assertTrue({"using-superpowers", "brainstorming", "test-driven-development"} <= names)
            self.assertTrue(any(row["name"] == "global" for row in global_rows))
            self.assertTrue(ok)
            self.assertIn("Instructions", content)

    def test_builtin_superpowers_skill_and_reference_are_accessible(self):
        rows = commands.list_skills(None)
        names = {row["name"] for row in rows if row["source"] == "builtin:superpowers"}
        self.assertTrue({
            "brainstorming", "systematic-debugging", "test-driven-development",
            "writing-plans", "executing-plans", "using-superpowers",
            "verification-before-completion", "subagent-driven-development",
        } <= names)
        ok, skill = commands.load_skill(None, "systematic-debugging")
        self.assertTrue(ok)
        self.assertIn("Root Cause", skill)
        ok, script_path = commands.resolve_skill_resource_path(
            None, "brainstorming", "scripts/helper.js",
        )
        self.assertTrue(ok)
        self.assertTrue(Path(script_path).is_file())

    def test_skill_resources_read_references_and_scripts_without_escape(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skill = root / ".agents" / "skills" / "review"
            (skill / "references").mkdir(parents=True)
            (skill / "scripts").mkdir()
            (skill / "SKILL.md").write_text("---\nname: review\ndescription: Review\n---\nRead references.", encoding="utf-8")
            (skill / "references" / "checklist.md").write_text("Review checklist", encoding="utf-8")
            (skill / "scripts" / "check.py").write_text("print('check')", encoding="utf-8")
            ok, content = commands.load_skill_resource(root, "review", "references/checklist.md")
            self.assertTrue(ok)
            self.assertEqual(content, "Review checklist")
            ok, content = commands.load_skill_resource(root, "review", "scripts/check.py")
            self.assertTrue(ok)
            self.assertIn("print", content)
            for resource in ("../outside.txt", "/outside.txt", "references/../../outside.txt"):
                with self.subTest(resource=resource):
                    ok, _ = commands.load_skill_resource(root, "review", resource)
                    self.assertFalse(ok)

    def test_skill_script_path_is_resolved_only_inside_skill(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            skill = root / ".agents" / "skills" / "review"
            (skill / "scripts").mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: review\n---\n", encoding="utf-8")
            script = skill / "scripts" / "check.py"
            script.write_text("print('ok')", encoding="utf-8")
            outside_file = Path(outside) / "outside.py"
            outside_file.write_text("print('outside')", encoding="utf-8")
            linked = skill / "scripts" / "outside.py"
            try:
                linked.symlink_to(outside_file)
            except OSError:
                linked = None

            ok, path = commands.resolve_skill_resource_path(root, "review", "scripts/check.py")
            self.assertTrue(ok)
            self.assertEqual(Path(path), script.resolve())
            if linked is not None:
                ok, _ = commands.resolve_skill_resource_path(root, "review", "scripts/outside.py")
                self.assertFalse(ok)
            ok, _ = commands.resolve_skill_resource_path(root, "review", "../outside/outside.py")
            self.assertFalse(ok)

    def test_command_tool_returns_script_path_without_running_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skill = root / ".agents" / "skills" / "review"
            (skill / "scripts").mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: review\n---\n", encoding="utf-8")
            script = skill / "scripts" / "check.py"
            script.write_text("print('not run')", encoding="utf-8")

            ok, result = run_tool(Workspace(root), "command_tool", {
                "action": "path", "name": "review", "resource": "scripts/check.py",
            })

        self.assertTrue(ok)
        self.assertEqual(result, str(script.resolve()))

    def test_skill_script_runs_through_the_existing_shell_tool(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skill = root / ".agents" / "skills" / "review"
            (skill / "scripts").mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: review\n---\n", encoding="utf-8")
            script = skill / "scripts" / "check.py"
            script.write_text("print('skill script ran')", encoding="utf-8")
            ws = Workspace(root)
            ok, path = run_tool(ws, "command_tool", {
                "action": "path", "name": "review", "resource": "scripts/check.py",
            })
            self.assertTrue(ok)

            ok, result = run_tool(ws, "shell_tool", {
                "command": f'python "{path}"',
            })

        self.assertTrue(ok, result)
        self.assertIn("skill script ran", result)

    def test_shell_script_can_use_an_installed_bash(self):
        import shutil

        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash is not installed")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skill = root / ".agents" / "skills" / "review"
            (skill / "scripts").mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: review\n---\n", encoding="utf-8")
            script = skill / "scripts" / "check.sh"
            script.write_text("printf 'skill shell script ran\\n'\n", encoding="utf-8")
            ws = Workspace(root)
            ok, path = run_tool(ws, "command_tool", {
                "action": "path", "name": "review", "resource": "scripts/check.sh",
            })
            self.assertTrue(ok)
            ok, result = run_tool(ws, "shell_tool", {"command": f'bash "{path}"'})

        self.assertTrue(ok, result)
        self.assertIn("skill shell script ran", result)

    def test_command_tool_exposes_skill_resource_action(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            skill = root / ".agents" / "skills" / "review"
            (skill / "references").mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: review\ndescription: Review\n---\nRead it.", encoding="utf-8")
            (skill / "references" / "rules.md").write_text("Rule A", encoding="utf-8")
            ok, result = run_tool(Workspace(temp), "command_tool", {
                "action": "resource", "name": "review", "resource": "references/rules.md",
            })
        self.assertTrue(ok)
        self.assertEqual(result, "Rule A")

    def test_resource_without_skill_name_explains_workspace_file_reader(self):
        with tempfile.TemporaryDirectory() as temp:
            ok, result = run_tool(Workspace(temp), "command_tool", {
                "action": "resource",
                "resource": ".infliction/tasks/chat-a/ACTIVE_TASK.md",
            })

        self.assertFalse(ok)
        self.assertIn("read_file", result)
        self.assertIn("Skillnamen", result)

    def test_project_command_junction_outside_workspace_is_not_loaded(self):
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside) / "prompts"
            external.mkdir()
            (external / "geheim.md").write_text(
                "EXTERNAL_COMMAND_PROMPT", encoding="utf-8",
            )
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                alias = root / ".infliction" / "commands"
                alias.parent.mkdir(parents=True)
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

                rows = commands.list_commands(root)
                self.assertNotIn("geheim", {row["name"] for row in rows})
                ok, text = commands.load_command(root, "geheim")
                self.assertFalse(ok)
                self.assertNotIn("EXTERNAL_COMMAND_PROMPT", text)

    def test_skill_junction_outside_workspace_is_not_loaded(self):
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside) / "external"
            external.mkdir()
            (external / "SKILL.md").write_text(
                "EXTERNAL_SKILL_PROMPT", encoding="utf-8",
            )
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                alias = root / ".infliction" / "skills" / "external"
                alias.parent.mkdir(parents=True)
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

                rows = commands.list_skills(root)
                self.assertNotIn("external", {row["name"] for row in rows})
                self.assertNotIn("EXTERNAL_SKILL_PROMPT", commands.skill_context(root))
                ok, text = commands.load_skill(root, "external")
                self.assertFalse(ok)
                self.assertNotIn("EXTERNAL_SKILL_PROMPT", text)

    def test_unsafe_names_and_traversal_are_rejected(self):
        for bad in ("../etc", "a/b", "sub\\x", "", "-lead"):
            with self.assertRaises(ValueError):
                commands._safe_name(bad)
        ok, _ = commands.load_command(None, "../../secret")
        self.assertFalse(ok)
        ok, _ = commands.load_skill(None, "../../secret")
        self.assertFalse(ok)

    def test_command_tool_list_show_run_and_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / ".infliction" / "commands"
            directory.mkdir(parents=True)
            (directory / "audit.md").write_text(
                "---\ndescription: Audit\n---\nPruefe alle Dateien.\n",
                encoding="utf-8",
            )
            ws = Workspace(temp)

            ok, listing = run_tool(ws, "command_tool", {"action": "list"})
            self.assertTrue(ok)
            self.assertIn("/audit", listing)
            clean, action = take_ui_action(listing)
            self.assertNotIn("__infliction_ui__", clean)
            self.assertEqual(action["action"], "show_commands")

            ok, text = run_tool(ws, "command_tool", {"action": "show", "name": "audit"})
            self.assertTrue(ok)
            self.assertIn("Pruefe alle Dateien", text)

            ok, text = run_tool(ws, "command_tool", {"action": "run", "name": "audit"})
            self.assertTrue(ok)
            self.assertIn("Fuehre diesen Prompt", text)

            ok, text = run_tool(ws, "command_tool", {"action": "show", "name": "../../x"})
            self.assertFalse(ok)

    def test_command_tool_explains_direct_agent_tool_routing(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)

            ok, text = run_tool(ws, "command_tool", {
                "action": "run", "name": "run_tests",
            })

        self.assertFalse(ok)
        self.assertIn("direktes Agentenwerkzeug", text)
        self.assertIn("run_tests", text)

    def test_command_tool_does_not_accept_terminal_commands_as_skills(self):
        with tempfile.TemporaryDirectory() as temp:
            ws = Workspace(temp)

            ok, text = run_tool(ws, "command_tool", {
                "action": "run", "name": "pip show discord.py",
            })

        self.assertFalse(ok)
        self.assertIn("kein Terminal", text)
        self.assertIn("run_tests", text)

    def test_command_tool_available_to_context_and_plan_roles(self):
        from plan_mode import is_plan_tool
        from subagents import role_tools

        self.assertTrue(is_plan_tool("command_tool"))
        for role in ("explore", "plan", "review"):
            self.assertIn("command_tool", role_tools(role))

    def test_agent_exposes_tool_on_command_intent(self):
        from agent import Agent

        agent = Agent.__new__(Agent)
        agent._tool_filter = None
        agent.current_task = "Nutze den /review Befehl"
        agent.ws = None
        names = [
            schema.get("function", {}).get("name")
            for schema in agent._tools_for_task("Nutze den /review Befehl")
        ]
        self.assertIn("command_tool", names)


if __name__ == "__main__":
    unittest.main()
