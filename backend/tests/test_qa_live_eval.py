import unittest
import sys
import tempfile
import json
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qa.run_diverse_live_eval import (
    SCENARIOS,
    run_scenario,
    _final_claims_consistent,
    _exe_verification_passed,
    _tool_events_balanced,
    _website_semantic_checks,
    _website_test_quality_checks,
    _discord_test_quality_checks,
    _discord_slash_ping_registered,
    _configure_stdout_utf8,
    _live_model_router,
    _seed_scenario_files,
)
import qa.run_diverse_live_eval as live_eval


class LiveScenarioMetricsTests(unittest.IsolatedAsyncioTestCase):
    def test_seed_scenario_files_stays_inside_the_isolated_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scenario = {"seed_files": {
                "src/module.py": "VALUE = 1\n",
                "tests/test_module.py": "assert True\n",
            }}

            seeded = _seed_scenario_files(root, scenario)

            self.assertEqual(set(seeded), {"src/module.py", "tests/test_module.py"})
            self.assertEqual((root / "src/module.py").read_text(encoding="utf-8"), "VALUE = 1\n")
            self.assertFalse((root.parent / "escape.py").exists())

    async def test_existing_bugfix_scenario_requires_source_change_and_passing_tests(self):
        scenario = next(item for item in SCENARIOS if item["id"] == "bugfix_existing")

        class FixingAgent:
            def __init__(self, _client, workspace, _model, **_kwargs):
                self.root = workspace.root

            async def run(self, _messages, _task, persist=False):
                (self.root / "discount.py").write_text(
                    "def discounted_price(price, percent):\n"
                    "    if not 0 <= percent <= 100: raise ValueError('percent')\n"
                    "    return price * (1 - percent / 100)\n",
                    encoding="utf-8",
                )
                yield {"type": "tool_start", "id": "test-1", "name": "run_tests"}
                yield {"type": "tool_result", "id": "test-1", "name": "run_tests",
                       "ok": True, "preview": "TESTS BESTANDEN"}
                yield {"type": "final", "text": "Fixed the calculation and ran tests.", "gaps": 0}

        with tempfile.TemporaryDirectory() as temp, patch(
            "qa.run_diverse_live_eval.Agent", FixingAgent,
        ):
            report = await run_scenario(scenario, Path(temp), think=None)

        self.assertTrue(report["seed_files_changed"]["discount.py"])
        self.assertTrue(report["last_test_run_passed"])
        self.assertTrue(report["quality_passed"], report)

    def test_tictactoe_live_scenario_uses_independent_gameplay_grader_without_requested_tests(self):
        scenario = next(item for item in SCENARIOS if item["id"] == "tictactoe_exe")

        self.assertNotIn("tests/test_game.py", scenario["task"])
        self.assertNotIn("tests/test_game.py", scenario["files"])
        self.assertNotIn("Schreibe Tests", scenario["task"])

    async def test_scenario_records_requested_reasoning_and_global_first_response_timings(self):
        captured = {}

        class FakeAgent:
            def __init__(self, _client, _workspace, _model, **kwargs):
                captured.update(kwargs)

            async def run(self, _messages, _task, persist=False):
                yield {"type": "model_metrics", "think_enabled": True, "elapsed_ms": 50,
                       "first_content_ms": 50, "eval_count": 12}
                yield {"type": "content", "text": "Starting response."}
                yield {"type": "tool_start", "id": "write-1", "name": "write_file"}
                yield {"type": "tool_result", "id": "write-1", "name": "write_file", "ok": True,
                       "preview": "created"}
                yield {"type": "final", "text": "Done.", "gaps": 0}

        with tempfile.TemporaryDirectory() as temp, patch(
            "qa.run_diverse_live_eval.Agent", FakeAgent,
        ):
            report = await run_scenario(SCENARIOS[0], Path(temp), think=True)
            trace = Path(report["event_trace"]).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(trace), 5)
            self.assertEqual(json.loads(trace[0])["type"], "model_metrics")
            self.assertEqual(json.loads(trace[-1])["type"], "final")

        self.assertTrue(captured["think"])
        self.assertTrue(report["think_requested"])
        self.assertTrue(report["effective_think"])
        self.assertIsNotNone(report["first_visible_answer_seconds"])
        self.assertIsNotNone(report["first_tool_action_seconds"])
        self.assertLessEqual(
            report["first_visible_answer_seconds"], report["first_tool_action_seconds"],
        )

    def test_tictactoe_exe_in_dist_satisfies_requested_executable(self):
        scenario = next(item for item in SCENARIOS if item["id"] == "tictactoe_exe")
        files = ["game.py", "dist/tic_tac_toe.exe"]

        self.assertEqual(live_eval._missing_required_files(scenario, files), [])


class WebsiteSemanticChecksTests(unittest.TestCase):
    def test_discord_slash_grader_requires_module_level_ping_registration(self):
        valid = """
from discord.ext import commands
bot = commands.Bot(command_prefix='!')
tree = bot.tree
@tree.command(name='ping')
async def ping(interaction):
    await interaction.response.send_message('Pong!')
"""
        nested = """
async def on_ready():
    @bot.tree.command(name='ping')
    async def ping(interaction):
        await interaction.response.send_message('Pong!')
"""
        self.assertTrue(_discord_slash_ping_registered(valid))
        self.assertFalse(_discord_slash_ping_registered(nested))

    def test_discord_slash_grader_accepts_factory_called_before_network_start(self):
        source = """
from discord.ext import commands
def create_bot():
    bot = commands.Bot(command_prefix='!')
    @bot.tree.command(name='ping')
    async def ping(interaction):
        await interaction.response.send_message('Pong!')
    return bot
def run():
    bot = create_bot()
    bot.run('token')
if __name__ == '__main__':
    run()
"""
        self.assertTrue(_discord_slash_ping_registered(source))

    def test_discord_slash_grader_accepts_add_command_during_setup_hook(self):
        source = """
from discord import app_commands
class Bot:
    async def setup_hook(self):
        self.tree.add_command(app_commands.Command(name='ping', description='Ping', callback=self.ping))
        await self.tree.sync()
"""
        self.assertTrue(_discord_slash_ping_registered(source))

    def test_discord_slash_grader_rejects_unknown_tree_register_api(self):
        source = """
async def setup_hook(self):
    self.tree.register(SlashCommand(name='ping'))
"""
        self.assertFalse(_discord_slash_ping_registered(source))

    def test_discord_quality_grader_rejects_ping_handler_disconnected_from_tested_logic(self):
        disconnected = """
@bot.tree.command(name='ping')
async def ping(interaction):
    await interaction.response.send_message('Pong!')
"""
        connected = """
@bot.tree.command(name='ping')
async def ping(interaction):
    await interaction.response.send_message(ping_response())
"""
        self.assertFalse(live_eval._discord_ping_handler_uses_tested_logic(disconnected))
        self.assertTrue(live_eval._discord_ping_handler_uses_tested_logic(connected))

    def test_frozen_agent_uses_external_python_for_script_execution(self):
        with patch.object(live_eval.sys, "frozen", True, create=True), \
                patch.object(live_eval.shutil, "which", side_effect=lambda name: {
                    "python": r"C:\Python\python.exe",
                    "python3": None,
                    "py": None,
                }.get(name)):
            self.assertEqual(live_eval._python_command(), [r"C:\Python\python.exe"])

    def test_frozen_agent_supports_the_windows_py_launcher(self):
        with patch.object(live_eval.sys, "frozen", True, create=True), \
                patch.object(live_eval.shutil, "which", side_effect=lambda name: {
                    "python": None,
                    "python3": None,
                    "py": r"C:\Windows\py.exe",
                }.get(name)):
            self.assertEqual(live_eval._python_command(), [r"C:\Windows\py.exe", "-3"])

    def test_task_tracker_grader_accepts_pure_formatted_list_return(self):
        source = '''
def add_task(tasks, text):
    if not text:
        raise ValueError("empty text")
    item = {"id": len(tasks) + 1, "text": text, "done": False}
    tasks.append(item)
    return item

def list_tasks(tasks):
    return "\\n".join(item["text"] for item in tasks)

def mark_done(tasks, task_id):
    for item in tasks:
        if item["id"] == task_id:
            item["done"] = True
            return item
    raise ValueError("unknown ID")

def main(argv=None):
    return 0
'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(source, encoding="utf-8")
            checks = live_eval._task_tracker_semantic_checks(root)

        self.assertTrue(checks["pure_logic_api"])
        self.assertTrue(checks["pure_logic_contract"], checks)

    def test_task_tracker_independent_grader_accepts_real_cli_behavior(self):
        source = '''
import argparse
import json
from pathlib import Path

def add_task(tasks, text):
    text = text.strip()
    if not text:
        raise ValueError("Task text cannot be empty")
    item = {"id": max((t["id"] for t in tasks), default=0) + 1,
            "text": text, "done": False}
    tasks.append(item)
    return item

def list_tasks(tasks):
    return tasks

def mark_done(tasks, task_id):
    for task in tasks:
        if task["id"] == task_id:
            task["done"] = True
            return task
    raise ValueError("Unknown task ID")

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="tasks.json")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("text")
    commands.add_parser("list")
    done = commands.add_parser("done")
    done.add_argument("id", type=int)
    args = parser.parse_args(argv)
    path = Path(args.db)
    try:
        tasks = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    except json.JSONDecodeError as exc:
        parser.error(f"invalid task database: {exc}")
    if not isinstance(tasks, list):
        parser.error("task database must contain a list")
    if args.command == "add":
        add_task(tasks, args.text)
    elif args.command == "done":
        mark_done(tasks, args.id)
    path.write_text(json.dumps(tasks), encoding="utf-8")
    if args.command == "list":
        print("\\n".join(f"{t['id']}: {t['text']}" for t in tasks))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(source, encoding="utf-8")
            grader = getattr(live_eval, "_task_tracker_semantic_checks", None)
            if not callable(grader):
                self.fail("independent CLI grader is missing")
            checks = grader(root)
        self.assertTrue(all(checks.values()), checks)

    def test_task_tracker_independent_grader_rejects_implementation_test_mismatch(self):
        source = '''
import argparse
import json
from pathlib import Path

def add_task(tasks, text):
    tasks.append({"text": text, "done": False})
    return tasks[-1]
def list_tasks(tasks): return tasks
def mark_done(tasks, task_id): return None
def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add"); add.add_argument("text")
    commands.add_parser("list")
    done = commands.add_parser("done"); done.add_argument("id", type=int)
    args = parser.parse_args(argv)
    path = Path(args.db)
    data = json.loads(path.read_text()) if path.exists() else []
    if args.command == "add": add_task(data, args.text)
    if args.command == "done": mark_done(data, args.id)
    path.write_text(json.dumps(data))
    return 0
if __name__ == "__main__": main()
'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(source, encoding="utf-8")
            grader = getattr(live_eval, "_task_tracker_semantic_checks", None)
            if not callable(grader):
                self.fail("independent CLI grader is missing")
            checks = grader(root)
        self.assertFalse(checks["integer_ids_and_done_state"])
        self.assertFalse(checks["pure_logic_contract"])
        self.assertFalse(checks["unknown_id_rejected_without_mutation"])
        self.assertFalse(checks["empty_input_rejected_without_mutation"])

    def test_task_tracker_independent_grader_detects_done_command_duplicate_append(self):
        source = '''
import argparse, json
from pathlib import Path
def add_task(tasks, text):
    item={"id":len(tasks)+1,"text":text,"done":False}; tasks.append(item); return item
def list_tasks(tasks): return tasks
def mark_done(tasks, task_id):
    for item in tasks:
        if item["id"] == task_id: item["done"]=True; return item
    raise ValueError("unknown ID")
def main(argv=None):
    parser=argparse.ArgumentParser(); parser.add_argument("--db",required=True)
    commands=parser.add_subparsers(dest="command",required=True)
    add=commands.add_parser("add"); add.add_argument("text")
    commands.add_parser("list")
    done=commands.add_parser("done"); done.add_argument("id",type=int)
    args=parser.parse_args(argv); path=Path(args.db)
    tasks=json.loads(path.read_text()) if path.exists() else []
    if args.command == "add": add_task(tasks,args.text)
    elif args.command == "done":
        result=mark_done(tasks,args.id); tasks.append(result)
    path.write_text(json.dumps(tasks))
    if args.command == "list": print(json.dumps(tasks))
if __name__ == "__main__": main()
'''
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "task_tracker.py").write_text(source, encoding="utf-8")
            checks = live_eval._task_tracker_semantic_checks(root)
        self.assertTrue(checks["cli_list_shows_saved_tasks"])
        self.assertFalse(checks["integer_ids_and_done_state"])
        self.assertFalse(checks["done_keeps_collection_size"])

    def test_discord_grader_accepts_safe_import_but_rejects_quality_gaps(self):
        checks = _discord_test_quality_checks({
            "bot.py": "import discord\nfrom discord.ext import commands\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "if __name__ == '__main__': bot.run(require_token(os.getenv('DISCORD_BOT_TOKEN')))\n",
            "discord_logic.py": "def require_token(token): return token\ndef ping_response(): return 'Pong!'",
            "tests/test_bot.py": "import unittest\nfrom discord_logic import ping_response, require_token\n"
                "class Tests(unittest.TestCase):\n"
                " def test_token(self):\n  with self.assertRaises(RuntimeError): require_token('')\n"
                " def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n",
            "README.md": "# Bot\nSet DISCORD_BOT_TOKEN and run python bot.py.",
        })

        self.assertTrue(checks["tests_import_without_starting_bot"])
        self.assertFalse(checks["tests_assert_actionable_missing_token_error"])
        self.assertFalse(checks["readme_documents_installation"])

    def test_discord_grader_accepts_safe_offline_tests_and_setup_coverage(self):
        checks = _discord_test_quality_checks({
            "bot.py": "if __name__ == '__main__': bot.run(token)",
            "discord_logic.py": "def require_token(token): return token\ndef ping_response(): return 'Pong!'",
            "tests/test_bot.py": "import unittest\nfrom discord_logic import ping_response, require_token\n"
                "class Tests(unittest.TestCase):\n"
                " def test_missing_token_is_actionable(self):\n"
                "  with self.assertRaisesRegex(RuntimeError, 'DISCORD_BOT_TOKEN'):\n"
                "   require_token('')\n"
                " def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n"
                "if __name__ == '__main__': unittest.main()\n",
            "requirements.txt": "discord.py\n",
            "README.md": "Install with `pip install discord.py`. Set `DISCORD_BOT_TOKEN`, then `python bot.py`.",
        })

        self.assertTrue(all(checks.values()))

    def test_discord_grader_accepts_testable_logic_with_an_arbitrary_module_name(self):
        checks = _discord_test_quality_checks({
            "bot.py": "if __name__ == '__main__': bot.run(token)",
            "commands_core.py": "def validate_token(token): pass\ndef ping_reply(): return 'Pong!'",
            "tests/test_commands.py": "import unittest\nfrom commands_core import validate_token, ping_reply\n"
                "class TestCommands(unittest.TestCase):\n"
                " def test_missing_token(self):\n"
                "  with self.assertRaisesRegex(RuntimeError, 'DISCORD_BOT_TOKEN'):\n"
                "   validate_token('')\n"
                " def test_ping_reply(self): self.assertEqual(ping_reply(), 'Pong!')\n",
            "requirements.txt": "discord.py\n",
            "README.md": "Install with `pip install -r requirements.txt`. Set `DISCORD_BOT_TOKEN`; run `python bot.py`.",
        })

        self.assertTrue(all(checks.values()), checks)

    def test_discord_network_guard_accepts_environment_token_variable(self):
        bot = """
import os
import discord
from discord.ext import commands
bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())
if __name__ == '__main__':
    bot.run(os.getenv('DISCORD_BOT_TOKEN'))
"""
        self.assertTrue(live_eval._discord_network_start_guarded(bot))

    def test_discord_network_guard_rejects_startup_in_main_guard_else_branch(self):
        bot = """
if __name__ == '__main__':
    print('imported')
else:
    bot.run(os.getenv('DISCORD_BOT_TOKEN'))
"""
        self.assertFalse(live_eval._discord_network_start_guarded(bot))

    def test_discord_grader_rejects_tests_that_import_bot_or_discord(self):
        checks = _discord_test_quality_checks({
            "tests/test_bot.py": "import unittest\nimport bot\nimport discord\n"
                "from discord_logic import ping_response, require_token\n"
                "class Tests(unittest.TestCase):\n"
                " def test_missing_token(self):\n"
                "  with self.assertRaisesRegex(RuntimeError, 'DISCORD_BOT_TOKEN'):\n"
                "   require_token('')\n"
                " def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n",
            "requirements.txt": "discord.py\n",
            "README.md": "Install with `pip install -r requirements.txt`. Set `DISCORD_BOT_TOKEN`, then `python bot.py`.",
        })

        self.assertFalse(checks["tests_import_without_starting_bot"])

    def test_discord_grader_rejects_importing_bot_with_optional_discord_dependency(self):
        checks = _discord_test_quality_checks({
            "bot.py": "import discord\nif __name__ == '__main__': bot.run(token)",
            "discord_logic.py": "def ping_response(): return 'Pong!'",
            "tests/test_bot.py": "import unittest\nimport bot\n"
                "from discord_logic import ping_response\n"
                "class Tests(unittest.TestCase):\n"
                " def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n",
            "requirements.txt": "discord.py\n",
            "README.md": "Install with `pip install -r requirements.txt`. Set DISCORD_BOT_TOKEN; run `python bot.py`.",
        })

        self.assertFalse(checks["tests_import_without_starting_bot"])

    def test_live_runner_uses_product_model_router_without_user_api_credentials(self):
        from ollama_client import OllamaClient

        client = OllamaClient()
        router = _live_model_router(client)
        self.assertIs(router.ollama, client)
        self.assertEqual(router.store.all(), [])

    def test_live_runner_configures_windows_stdout_for_unicode(self):
        class Stream:
            def __init__(self):
                self.options = None

            def reconfigure(self, **options):
                self.options = options

        stream = Stream()
        _configure_stdout_utf8(stream)
        self.assertEqual(stream.options, {"encoding": "utf-8", "errors": "replace"})

    def test_tool_trace_rejects_announced_actions_without_results(self):
        self.assertTrue(_tool_events_balanced([
            {"type": "tool_start", "id": "write-1", "name": "write_file"},
            {"type": "tool_result", "id": "write-1", "name": "write_file", "ok": True},
        ]))
        self.assertFalse(_tool_events_balanced([
            {"type": "tool_start", "name": "write_file"},
        ]))

    def test_tool_trace_rejects_results_without_visible_start(self):
        self.assertFalse(_tool_events_balanced([
            {"type": "tool_result", "name": "run_tests", "ok": True},
        ]))

    def test_tool_trace_correlates_same_name_calls_by_id(self):
        self.assertFalse(_tool_events_balanced([
            {"type": "tool_start", "id": "call-1", "name": "write_file"},
            {"type": "tool_start", "id": "call-2", "name": "write_file"},
            {"type": "tool_result", "id": "call-2", "name": "write_file", "ok": True},
            {"type": "tool_result", "id": "call-3", "name": "write_file", "ok": True},
        ]))

    def test_tool_trace_rejects_duplicate_call_ids(self):
        self.assertFalse(_tool_events_balanced([
            {"type": "tool_start", "id": "call-1", "name": "read_file"},
            {"type": "tool_start", "id": "call-1", "name": "read_file"},
            {"type": "tool_result", "id": "call-1", "name": "read_file", "ok": True},
        ]))

    def test_tool_trace_allows_provider_ids_to_be_reused_after_a_completed_step(self):
        self.assertTrue(_tool_events_balanced([
            {"type": "tool_start", "run_id": "run-1", "id": "call_0", "name": "read_file"},
            {"type": "tool_result", "run_id": "run-1", "id": "call_0", "name": "read_file", "ok": True},
            {"type": "tool_start", "run_id": "run-1", "id": "call_0", "name": "read_file"},
            {"type": "tool_result", "run_id": "run-1", "id": "call_0", "name": "read_file", "ok": True},
        ]))

    def test_tool_trace_rejects_result_with_same_id_but_wrong_tool(self):
        self.assertFalse(_tool_events_balanced([
            {"type": "tool_start", "run_id": "run-1", "id": "call-1", "name": "write_file"},
            {"type": "tool_result", "run_id": "run-1", "id": "call-1", "name": "delete_path", "ok": True},
        ]))

    def test_exe_grader_uses_successful_verify_tool_name(self):
        self.assertTrue(_exe_verification_passed([
            {"name": "verify_exe", "ok": True, "preview": "EXE-Smoke-Test bestanden"},
        ]))

    def test_exe_build_alone_does_not_count_as_start_verification(self):
        self.assertFalse(_exe_verification_passed([
            {"name": "build_exe", "ok": True, "preview": "EXE erstellt: tic_tac_toe.exe"},
        ]))

    def test_failed_exe_start_verification_is_rejected(self):
        self.assertFalse(_exe_verification_passed([
            {"name": "verify_exe", "ok": False, "preview": "Start fehlgeschlagen"},
        ]))

    def test_theme_toggle_using_css_custom_properties_is_detected(self):
        checks = _website_semantic_checks({
            "index.html": "<nav></nav><main></main>",
            "script.js": "const themeToggle = document.getElementById('theme-toggle');"
                "themeToggle.addEventListener('click', () => {"
                "document.documentElement.style.setProperty('--bg-color', '#111');"
                "localStorage.setItem('theme', 'dark'); });",
            "styles.css": "body { background-color: var(--bg-color); }",
        })

        self.assertTrue(checks["theme_toggle_implemented"])
        self.assertTrue(checks["theme_persisted"])
        self.assertTrue(checks["navigation_and_main"])

    def test_theme_toggle_that_only_changes_storage_is_rejected(self):
        checks = _website_semantic_checks({
            "index.html": "<nav></nav><main></main>",
            "script.js": "themeToggle.addEventListener('click', () => "
                "localStorage.setItem('theme', 'dark'));",
            "styles.css": "body { background: white; }",
        })

        self.assertFalse(checks["theme_toggle_implemented"])

    def test_theme_toggle_that_reapplies_stored_value_is_rejected(self):
        checks = _website_semantic_checks({
            "index.html": '<nav></nav><main><button id="theme-toggle"></button></main>',
            "script.js": "document.getElementById('theme-toggle').addEventListener('click', () => {"
                "const isDark = localStorage.getItem('theme') === 'dark';"
                "document.body.classList.toggle('dark', isDark);"
                "localStorage.setItem('theme', isDark ? 'dark' : 'light'); });",
            "styles.css": "body { color: black; } body.dark { color: white; }",
        })

        self.assertFalse(checks["theme_click_toggles_new_state"])

    def test_theme_toggle_using_class_changes_is_detected(self):
        checks = _website_semantic_checks({
            "index.html": "<nav></nav><main></main>",
            "script.js": "themeToggle.addEventListener('click', () => "
                "document.body.classList.toggle('dark'));",
            "styles.css": "body.dark { background: #111; }",
        })

        self.assertTrue(checks["theme_toggle_implemented"])

    def test_theme_toggle_using_data_theme_attribute_is_detected(self):
        checks = _website_semantic_checks({
            "index.html": '<nav></nav><main></main><button id="theme-toggle"></button>',
            "script.js": "document.getElementById('theme-toggle').addEventListener('click', "
                "() => document.documentElement.setAttribute('data-theme', 'dark')); "
                "localStorage.setItem('theme', 'dark');",
            "styles.css": "[data-theme='dark'] body { background: #111; }",
        })

        self.assertTrue(checks["theme_toggle_implemented"])
        self.assertTrue(checks["theme_persisted"])

    def test_website_test_quality_rejects_only_file_existence_assertions(self):
        checks = _website_test_quality_checks({
            "tests/test_site.py": "import unittest\n"
                "class TestSite(unittest.TestCase):\n"
                " def test_files(self):\n"
                "  self.assertTrue(Path('index.html').exists())\n"
                "  self.assertTrue(Path('styles.css').exists())\n"
                "  self.assertTrue(Path('script.js').exists())\n",
        })

        self.assertFalse(all(checks.values()))

    def test_website_mobile_quality_does_not_count_dark_mode_media_as_responsive(self):
        checks = _website_test_quality_checks({
            "tests/test_site.py": "import unittest\n"
                "class TestSite(unittest.TestCase):\n"
                " def test_site(self):\n"
                "  self.assertIn('@media (prefers-color-scheme: dark)', self.css)\n"
                "  self.assertIn('<main', self.html)\n"
                "  self.assertIn('<nav', self.html)\n"
                "  self.assertIn('localStorage.setItem', self.js)\n"
                "  self.assertEqual(self.html.count('project-card'), 3)\n"
                "  self.assertIn('styles.css', files)\n",
        })

        self.assertFalse(checks["checks_mobile_css"])

    def test_website_test_quality_accepts_assertions_for_requested_features(self):
        checks = _website_test_quality_checks({
            "tests/test_site.py": "class TestSite:\n"
                " self.assertIn('<nav', html)\n self.assertIn('<main', html)\n"
                " self.assertEqual(html.count('project-card'), 3)\n"
                " self.assertIn('theme-toggle', html)\n"
                " self.assertIn('localStorage.getItem', Path('script.js').read_text())\n"
                " self.assertIn('localStorage.setItem', Path('script.js').read_text())\n"
                " self.assertIn('addEventListener', js)\n"
                " self.assertIn('@media (max-width: 600px)', Path('styles.css').read_text())\n",
        })

        self.assertTrue(all(checks.values()))

    def test_website_test_quality_rejects_repeated_card_presence_as_exact_count(self):
        checks = _website_test_quality_checks({
            "tests/test_site.py": "self.assertIn('project-card', html)\n"
                "self.assertIn('project-card', html)\n"
                "self.assertIn('project-card', html)\n"
                "# count() == 3 should not turn presence checks into an exact count test\n"
                "self.assertIn('theme-toggle', html)\n"
                "self.assertIn('localStorage.getItem', js)\n"
                "self.assertIn('localStorage.setItem', js)\n"
                "self.assertIn('addEventListener', js)\n"
                "self.assertIn('<nav', html)\nself.assertIn('<main', html)\n"
                "self.assertIn('@media (max-width: 600px)', css)\n",
        })

        self.assertFalse(checks["checks_project_cards"])

    def test_website_test_quality_accepts_assertions_for_each_named_project_card(self):
        checks = _website_test_quality_checks({
            "tests/test_site.py": "self.assertIn('id=\"projekt-1\"', html)\n"
                "self.assertIn('id=\"projekt-2\"', html)\n"
                "self.assertIn('id=\"projekt-3\"', html)\n"
                "self.assertIn('<nav', html)\nself.assertIn('<main', html)\n"
                "self.assertIn('theme-toggle', html)\n"
                "self.assertIn('localStorage.getItem', Path('script.js').read_text())\n"
                "self.assertIn('localStorage.setItem', Path('script.js').read_text())\n"
                "self.assertIn('addEventListener', js)\n"
                "self.assertIn('@media (max-width: 600px)', Path('styles.css').read_text())\n",
        })

        self.assertTrue(checks["checks_project_cards"])

    def test_website_test_quality_rejects_browser_and_network_dependencies(self):
        checks = _website_test_quality_checks({
            "tests/test_site.py": "from selenium import webdriver\n"
                "driver=webdriver.Chrome()\n"
                "driver.get('http://localhost:8000')\n",
        })

        self.assertFalse(checks["tests_run_offline_without_browser_or_network"])

    def test_final_grader_rejects_claims_contradicted_by_workspace_or_test_trace(self):
        self.assertFalse(_final_claims_consistent(
            "Keine Dateien existieren; alle Tests bestanden.",
            ["index.html", "tests/test_site.py"], False,
        ))
        self.assertFalse(_final_claims_consistent(
            "Alle Tests bestanden.", ["app.py"], False,
        ))
        self.assertTrue(_final_claims_consistent(
            "Tests bestanden.", ["app.py", "tests/test_app.py"], True,
        ))


if __name__ == "__main__":
    unittest.main()
