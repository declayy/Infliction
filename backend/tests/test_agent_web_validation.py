import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (
    Agent,
    DISCORD_PROMPT,
    _discord_repair_feedback,
    _is_website_primary_task,
    _project_check_system,
    _project_check_recovery_guidance,
    _requires_project_check,
    _requests_existing_project_repair,
    _workspace_contains_project_files,
    _unittest_discovery_error,
    _normalize_unittest_test_functions,
    _website_test_failure_repair_guidance,
    _website_validation_feedback,
)
from tools import Workspace


class WebTaskDetectionTests(unittest.TestCase):
    def test_node_event_listener_typeerror_repair_targets_the_test_fake(self):
        guidance = _project_check_recovery_guidance(
            "PROJECT CHECK FAILED: node test (Exit 1)\n"
            "TypeError: toggle?.addEventListener is not a function",
            "--- script.js ---\ndocument.getElementById('toggle').addEventListener('click', fn)",
        ).casefold()

        self.assertIn("test-fake", guidance)
        self.assertIn("addeventlistener", guidance)
        self.assertIn("callback", guidance)
        self.assertIn("produktdatei", guidance)

    def test_website_test_repair_guidance_prioritizes_product_fixes_over_weakened_tests(self):
        guidance = _website_test_failure_repair_guidance(
            "Create a responsive website with a persistent theme toggle and test it."
        ).casefold()

        self.assertIn("aktuellen produktdateien", guidance)
        self.assertIn("html-, css- und javascript-implementierung", guidance)
        self.assertIn("schwäche oder entferne tests nicht", guidance)
        self.assertIn("node:test", guidance)
        self.assertEqual(_website_test_failure_repair_guidance("Fix a Python CLI."), "")

    def test_website_landmark_repair_guidance_accepts_html_attributes(self):
        guidance = _website_test_failure_repair_guidance(
            "Create a responsive website.",
            "AssertionError: Missing landmark <header> (tag='header')",
        )

        self.assertIn("sind gültige Tags mit Attributen", guidance)
        self.assertIn("HTMLParser", guidance)
        self.assertIn("wenn er wirklich fehlt", guidance)

    def test_testfile_gate_rejects_unittest_import_only_inside_main_guard(self):
        source = (
            "class Tests(unittest.TestCase):\n"
            "    def test_value(self): self.assertEqual(1, 1)\n"
            "if __name__ == '__main__':\n"
            "    import unittest\n"
            "    unittest.main()\n"
        )
        error = _unittest_discovery_error("tests/test_bot.py", source)

        self.assertIn("importiere `unittest` am Dateianfang", error)

    def test_testfile_gate_rejects_patch_without_top_level_import(self):
        source = (
            "import unittest\n"
            "class Tests(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        with patch.dict({}, {}): pass\n"
        )
        error = _unittest_discovery_error("tests/test_bot.py", source)

        self.assertIn("verwendet `patch` ohne passenden Import", error)

    def test_testfile_gate_rejects_pytest_and_plain_test_classes(self):
        pytest_error = _unittest_discovery_error(
            "tests/test_bot.py",
            "import pytest\nclass Tests:\n    def test_ping(self): assert True\n",
        )
        plain_class_error = _unittest_discovery_error(
            "tests/test_bot.py",
            "class Tests:\n    def test_ping(self): assert True\n",
        )

        self.assertIn("run_tests fuehrt unittest discovery aus", pytest_error)
        self.assertIn("unittest.TestCase-Basisklasse", plain_class_error)

    def test_testfile_normalizer_moves_unittest_import_ahead_of_test_classes(self):
        source = (
            "class Tests(unittest.TestCase):\n"
            "    def test_value(self): self.assertEqual(1, 1)\n"
            "def test_extra():\n"
            "    assert 2 == 2\n"
            "if __name__ == '__main__':\n"
            "    import unittest\n"
            "    unittest.main()\n"
        )
        normalized = _normalize_unittest_test_functions("tests/test_bot.py", source)

        self.assertTrue(normalized.startswith("import unittest\n"), normalized)
        self.assertIsNone(_unittest_discovery_error("tests/test_bot.py", normalized))

    def test_discord_runner_repair_feedback_specifies_a_valid_sync_entrypoint(self):
        guidance = _discord_repair_feedback([
            'Discord-Bot-Einstiegspunkt fehlt: eine run()-Funktion mit client.run muss unter main.'
        ])
        self.assertIn("bot.run(token)", guidance)
        self.assertIn('__name__ == "__main__"', guidance)
        self.assertIn("synchron", guidance.casefold())
        sync_guidance = _discord_repair_feedback([
            "Discord-Slash-Command wird nicht synchronisiert."
        ])
        self.assertIn("await bot.tree.sync()", sync_guidance)

    def test_requested_files_do_not_treat_discord_py_dependency_as_a_target(self):
        paths = Agent._requested_artifact_paths(
            "Create a discord.py bot with a /ping command and README.md."
        )
        self.assertEqual(paths, ["README.md"])

    def test_runtime_database_named_in_negative_constraint_is_not_an_artifact(self):
        english_paths = Agent._requested_artifact_paths(
            "Build task_tracker.py with tasks.json as the default runtime database. "
            "Test data must not leave a tasks.json in the project directory. "
            "Create README.md."
        )
        german_paths = Agent._requested_artifact_paths(
            "Erstelle `python task_tracker.py`; ohne --db liegt tasks.json im aktuellen "
            "Arbeitsordner. Testdaten dürfen keine tasks.json im Projektordner "
            "zurücklassen. Lege README.md an."
        )

        self.assertEqual(english_paths, ["task_tracker.py", "README.md"])
        self.assertEqual(german_paths, ["task_tracker.py", "README.md"])

    def test_discord_agent_guidance_distinguishes_slash_commands_and_offline_tests(self):
        prompt = DISCORD_PROMPT.casefold()

        self.assertIn("application command", prompt)
        self.assertIn("prefix-command", prompt)
        self.assertIn("nur der synchrone", prompt)
        self.assertIn("command-decoratoren", prompt)
        self.assertIn("abhaengigkeitsmanifest", prompt)
        self.assertIn("offline-tests", prompt)
        self.assertIn("ueberspringe ihn nicht", prompt)

    def test_discord_validator_accepts_token_check_through_getter_helper(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        bot_source = (
            "import os\nimport discord\nfrom discord.ext import commands\n"
            "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
            "@bot.event\nasync def on_ready():\n    await bot.tree.sync()\n"
            "@bot.tree.command(name='ping')\n"
            "async def ping(interaction: discord.Interaction):\n"
            "    await interaction.response.send_message('Pong!')\n"
            "def get_token():\n    return os.getenv('DISCORD_BOT_TOKEN')\n"
            "def run():\n    token = get_token()\n"
            "    if not token:\n        raise RuntimeError('DISCORD_BOT_TOKEN is required')\n"
            "    bot.run(token)\n"
            "if __name__ == '__main__':\n    run()\n"
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(bot_source, encoding="utf-8")
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)

            gaps = agent._validate_discord_artifacts(task)

        self.assertFalse(any("fehlendem DISCORD_BOT_TOKEN" in gap for gap in gaps), gaps)
        self.assertFalse(any("bot.run/client.run fehlt" in gap for gap in gaps), gaps)

    def test_discord_validator_rejects_tests_that_duplicate_logic_without_behavior_coverage(self):
        task = (
            "Create a Discord bot with discord.py and a /ping slash command. "
            "Write offline unit tests and run them."
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "def get_token(): return None\n", encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            tests.joinpath("test_bot.py").write_text(
                "from unittest import TestCase\n"
                "def get_token(): return None\n"
                "class Tests(TestCase):\n"
                "    def test_token(self): self.assertIsNone(get_token())\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)

            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("Produktlogik" in gap for gap in gaps), gaps)
        self.assertTrue(any("Ping-Verhalten" in gap for gap in gaps), gaps)
        self.assertTrue(any("RuntimeError" in gap for gap in gaps), gaps)

    def test_discord_validator_accepts_offline_tests_of_real_logic_module(self):
        task = (
            "Create a Discord bot with discord.py and a /ping slash command. "
            "Write offline unit tests and run them."
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "from discord_logic import require_token, ping_response\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "@bot.event\nasync def on_ready():\n    await bot.tree.sync()\n"
                "@bot.tree.command(name='ping')\n"
                "async def ping(interaction: discord.Interaction):\n"
                "    await interaction.response.send_message(ping_response())\n"
                "def run():\n    bot.run(require_token(os.getenv('DISCORD_BOT_TOKEN')))\n"
                "if __name__ == '__main__':\n    run()\n",
                encoding="utf-8",
            )
            root.joinpath("discord_logic.py").write_text(
                "def require_token(token):\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN is required')\n"
                "    return token\n"
                "def ping_response(): return 'Pong!'\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            tests.joinpath("test_bot.py").write_text(
                "from unittest import TestCase\n"
                "from discord_logic import require_token, ping_response\n"
                "class Tests(TestCase):\n"
                "    def test_missing_token(self):\n"
                "        with self.assertRaisesRegex(RuntimeError, 'DISCORD_BOT_TOKEN'):\n"
                "            require_token('')\n"
                "    def test_ping_response(self): self.assertEqual(ping_response(), 'Pong!')\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)

            gaps = agent._validate_discord_artifacts(task)

        self.assertFalse(any("Offline-Tests" in gap for gap in gaps), gaps)
        self.assertFalse(any("Ping-Verhalten" in gap for gap in gaps), gaps)
        self.assertFalse(any("Bot bricht bei fehlendem" in gap for gap in gaps), gaps)
        self.assertFalse(any("bot.run/client.run fehlt" in gap for gap in gaps), gaps)
        self.assertFalse(any("bot.py nicht verwendet" in gap for gap in gaps), gaps)

    def test_discord_validator_rejects_slash_command_registered_inside_main_guard(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\n"
                "if __name__ == '__main__':\n"
                "    import discord\n"
                "    from discord.ext import commands\n"
                "    bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "    tree = None\n"
                "    @tree.command(name='ping')\n"
                "    async def ping(interaction): pass\n"
                "    token = os.getenv('DISCORD_BOT_TOKEN')\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN')\n"
                "    bot.run(token)\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)

            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("Modulebene" in gap for gap in gaps), gaps)
        self.assertTrue(any("None" in gap or "initialisiert" in gap for gap in gaps), gaps)

    def test_discord_validator_rejects_command_registered_inside_on_ready(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "@bot.event\nasync def on_ready():\n"
                "    @bot.tree.command(name='ping')\n"
                "    async def ping(interaction):\n"
                "        await interaction.response.send_message('Pong!')\n"
                "    await bot.tree.sync()\n"
                "def run():\n    token = os.getenv('DISCORD_BOT_TOKEN')\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN')\n"
                "    bot.run(token)\n"
                "if __name__ == '__main__': run()\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)

            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("Modulebene" in gap for gap in gaps), gaps)

    def test_discord_validator_accepts_called_factory_registration(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "from discord_logic import ping_response\n"
                "def create_bot():\n"
                "    bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "    @bot.tree.command(name='ping')\n"
                "    async def ping(interaction):\n"
                "        await interaction.response.send_message(ping_response())\n"
                "    return bot\n"
                "async def setup(bot): await bot.tree.sync()\n"
                "def run():\n    token = os.getenv('DISCORD_BOT_TOKEN')\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN')\n"
                "    bot = create_bot()\n    bot.run(token)\n"
                "if __name__ == '__main__': run()\n",
                encoding="utf-8",
            )
            root.joinpath("discord_logic.py").write_text(
                "def ping_response(): return 'Pong!'\n", encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertFalse(any("Slash-Command fehlt" in gap for gap in gaps), gaps)
        self.assertFalse(any("Decorator liegt innerhalb" in gap for gap in gaps), gaps)
        self.assertFalse(any("nicht tatsaechlich initialisiert" in gap for gap in gaps), gaps)

    def test_discord_validator_requires_slash_handler_to_use_tested_logic(self):
        task = (
            "Create a Discord bot with discord.py and a /ping slash command. "
            "Write offline unit tests and run them."
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "from discord_logic import ping_response\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "@bot.tree.command(name='ping')\n"
                "async def ping(interaction):\n"
                "    await interaction.response.send_message('Pong!')\n"
                "@bot.event\nasync def on_ready(): await bot.tree.sync()\n"
                "def run():\n    token = os.getenv('DISCORD_BOT_TOKEN')\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN')\n"
                "    bot.run(token)\n"
                "if __name__ == '__main__': run()\n",
                encoding="utf-8",
            )
            root.joinpath("discord_logic.py").write_text(
                "def ping_response(): return 'Pong!'\n", encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            tests.joinpath("test_bot.py").write_text(
                "from unittest import TestCase\nfrom discord_logic import ping_response\n"
                "class Tests(TestCase):\n"
                "    def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("Ping-Verhalten ist entkoppelt" in gap for gap in gaps), gaps)

    def test_discord_validator_reports_unknown_tree_registration_and_intents_apis(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "from discord.ext import commands\n"
                "class Bot(commands.Bot):\n"
                "    def __init__(self):\n"
                "        intents = commands.Intents.default()\n"
                "        super().__init__(command_prefix='!', intents=intents)\n"
                "    async def setup_hook(self):\n"
                "        self.tree.register(SlashCommand(name='ping'))\n"
                "        await self.tree.sync()\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("tree.register" in gap for gap in gaps), gaps)
        self.assertTrue(any("Intents" in gap for gap in gaps), gaps)

    def test_discord_validator_rejects_token_exception_during_module_import(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "TOKEN = os.getenv('DISCORD_BOT_TOKEN')\n"
                "if not TOKEN: raise RuntimeError('DISCORD_BOT_TOKEN is required')\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "@bot.tree.command(name='ping')\n"
                "async def ping(interaction): await interaction.response.send_message('Pong!')\n"
                "if __name__ == '__main__': bot.run(TOKEN)\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("Token-Pruefung auf Modulebene" in gap for gap in gaps), gaps)

    def test_discord_validator_does_not_mislabel_unrelated_module_raise_as_token_check(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "raise RuntimeError('configuration module is invalid')\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "@bot.tree.command(name='ping')\n"
                "async def ping(interaction): await interaction.response.send_message('Pong!')\n"
                "if __name__ == '__main__': bot.run(os.getenv('DISCORD_BOT_TOKEN'))\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertFalse(any("Token-Pruefung auf Modulebene" in gap for gap in gaps), gaps)

    def test_discord_validator_allows_token_error_inside_main_guard(self):
        task = "Create a Discord bot with discord.py and a /ping slash command."
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord.ext import commands\n"
                "bot = commands.Bot(command_prefix='!', intents=discord.Intents.default())\n"
                "@bot.tree.command(name='ping')\n"
                "async def ping(interaction): await interaction.response.send_message('Pong!')\n"
                "if __name__ == '__main__':\n"
                "    token = os.getenv('DISCORD_BOT_TOKEN')\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN is required')\n"
                "    bot.run(token)\n",
                encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertFalse(any("Token-Pruefung auf Modulebene" in gap for gap in gaps), gaps)

    def test_discord_validator_checks_add_command_callback_against_tested_logic(self):
        task = (
            "Create a Discord bot with discord.py and a /ping slash command. "
            "Write offline unit tests for the ping behavior."
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("bot.py").write_text(
                "import os\nimport discord\nfrom discord import app_commands\n"
                "from discord.ext import commands\nfrom discord_logic import ping_response\n"
                "class Bot(commands.Bot):\n"
                "    async def setup_hook(self):\n"
                "        self.tree.add_command(app_commands.Command(name='ping', "
                "description='Ping', callback=self.ping))\n"
                "        await self.tree.sync()\n"
                "    async def ping(self, interaction):\n"
                "        await interaction.response.send_message('Pong!')\n"
                "def run():\n    token = os.getenv('DISCORD_BOT_TOKEN')\n"
                "    if not token: raise RuntimeError('DISCORD_BOT_TOKEN')\n"
                "    Bot().run(token)\nif __name__ == '__main__': run()\n",
                encoding="utf-8",
            )
            root.joinpath("discord_logic.py").write_text(
                "def ping_response(): return 'Pong!'\n", encoding="utf-8",
            )
            root.joinpath("requirements.txt").write_text("discord.py\n", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            tests.joinpath("test_bot.py").write_text(
                "from unittest import TestCase\nfrom discord_logic import ping_response\n"
                "class Tests(TestCase):\n"
                "    def test_ping(self): self.assertEqual(ping_response(), 'Pong!')\n",
                encoding="utf-8",
            )
            agent = Agent(object(), Workspace(temp), "test", reflections=False)
            gaps = agent._validate_discord_artifacts(task)

        self.assertTrue(any("Ping-Verhalten ist entkoppelt" in gap for gap in gaps), gaps)

    def test_browser_facing_app_creation_uses_website_validation(self):
        task = (
            "Erstelle aus diesem leeren Ordner eine kleine eigenständige "
            "Aufgabenverwaltung für den Browser."
        )

        self.assertTrue(_is_website_primary_task(task))
        self.assertTrue(_is_website_primary_task(
            "Meine Browser-App funktioniert nicht. Finde den Fehler und repariere sie."
        ))
        self.assertTrue(_is_website_primary_task(
            "Meine Browser-App funktioniert noch immer nicht richtig. "
            "Bitte untersuche sie selbst, behebe den Fehler und teste sie gründlich."
        ))
        self.assertFalse(_is_website_primary_task("Research browser app accessibility"))

    def test_public_documentation_research_does_not_load_browser_ui_tool(self):
        task = "Recherchiere in der offiziellen Dokumentation die aktuelle pathlib API"
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(task)
            }

        self.assertIn("web_fetch", names)
        self.assertIn("web_search", names)
        self.assertNotIn("browser_control", names)

    def test_external_framework_api_coding_task_exposes_research_tools(self):
        tasks = (
            "Build a Discord bot with discord.py app_commands slash commands",
            "Integrate FastAPI routers and dependencies",
            "Add a React component using hooks",
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            for task in tasks:
                with self.subTest(task=task):
                    names = {
                        schema["function"]["name"]
                        for schema in agent._tools_for_task(task)
                    }
                    self.assertIn("coding_knowledge_search", names)
                    self.assertIn("web_search", names)
                    self.assertIn("web_fetch", names)

    def test_forum_research_keeps_browser_ui_tool(self):
        task = "Recherchiere den ganzen Thread im Forum samt Folgeseiten und Antworten"
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(task)
            }

        self.assertIn("browser_control", names)

    def test_browser_app_test_request_requires_node_project_check(self):
        task = (
            "Meine Browser-App funktioniert noch immer nicht richtig. "
            "Bitte untersuche sie selbst, behebe den Fehler und teste sie gründlich."
        )

        self.assertTrue(_requires_project_check(task))
        self.assertEqual(_project_check_system(task), "node")

    def test_browser_app_repair_only_gets_coding_relevant_tools(self):
        task = (
            "Die Tests für diese Browser-App schlagen fehl und die App funktioniert nicht "
            "richtig. Finde die Ursachen selbst, behebe sie und teste erneut."
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(task, include_test_runner=True)
            }

        self.assertTrue({"read_file", "write_file", "run_project_check"} <= names)
        self.assertNotIn("browser_control", names)
        self.assertNotIn("self_review", names)

    def test_existing_javascript_tests_select_node_runner_for_generic_repair_task(self):
        task = (
            "Die Anwendung funktioniert nicht richtig und ihre Tests schlagen fehl. "
            "Untersuche das Projekt, behebe den Fehler und prüfe danach, ob es funktioniert."
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.js").write_text("module.exports = 1;", encoding="utf-8")
            tests = root / "tests"
            tests.mkdir()
            (tests / "app.test.js").write_text(
                "const test = require('node:test');", encoding="utf-8",
            )
            agent = Agent(None, Workspace(temp), "test")
            names = {
                schema["function"]["name"]
                for schema in agent._tools_for_task(task)
            }

        self.assertIn("run_project_check", names)
        self.assertNotIn("run_tests", names)


class WebArtifactValidationTests(unittest.TestCase):
    def _validator(self, root: str) -> Agent:
        agent = Agent.__new__(Agent)
        agent.ws = Workspace(root)
        agent.current_task = "Create a website with a task list."
        return agent

    def test_javascript_dom_id_references_must_match_html_or_script_created_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<form id="taskForm"><input id="taskInput"></form>'
                '<div id="taskList"></div><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "document.getElementById('task-form').addEventListener('submit', fn);",
                encoding="utf-8",
            )

            gaps = self._validator(temp)._validate_website_artifacts(
                "Create a website with a task list."
            )

        self.assertTrue(any("#task-form" in gap and "HTML" in gap for gap in gaps), gaps)

    def test_script_created_dom_ids_are_not_reported_as_missing_html(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<main></main><script src="app.js"></script>', encoding="utf-8",
            )
            (root / "app.js").write_text(
                "const button = document.createElement('button');\n"
                "button.id = 'addButton';\n"
                "document.body.appendChild(button);\n"
                "document.getElementById('addButton').textContent = 'Add';",
                encoding="utf-8",
            )

            gaps = self._validator(temp)._validate_website_artifacts(
                "Create a website with a task list."
            )

        self.assertFalse(any("#addButton" in gap for gap in gaps), gaps)

    def test_unrelated_python_tests_do_not_count_as_browser_app_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<form id="task-form"><input id="task-input">'
                '<button type="submit">Add</button></form>'
                '<ul id="task-list"></ul><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "const form = document.getElementById('task-form');\n"
                "form.addEventListener('submit', event => event.preventDefault());\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_app.py").write_text(
                "import unittest\n"
                "class TestTasks(unittest.TestCase):\n"
                " def test_add(self):\n"
                "  tasks = []\n"
                "  tasks.append('task')\n"
                "  self.assertEqual(tasks, ['task'])\n",
                encoding="utf-8",
            )
            agent = self._validator(temp)
            task = "Erstelle eine Browser-App zur Aufgabenverwaltung und teste sie gründlich."
            gaps = agent._validate_website_artifacts(task)

        self.assertTrue(any("Website-Tests" in gap and "App" in gap for gap in gaps), gaps)

    def test_website_test_reading_a_product_file_counts_as_app_linked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<form id="task-form"></form><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "document.getElementById('task-form').addEventListener('submit', fn);",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_app.py").write_text(
                "import unittest\nfrom pathlib import Path\n"
                "class TestApp(unittest.TestCase):\n"
                " def test_form(self):\n"
                "  html = Path('index.html').read_text()\n"
                "  self.assertIn('task-form', html)\n",
                encoding="utf-8",
            )
            agent = self._validator(temp)
            task = "Erstelle eine Browser-App und teste sie."
            gaps = agent._validate_website_artifacts(task)

        self.assertFalse(any("Website-Tests" in gap and "App" in gap for gap in gaps), gaps)

    def test_source_string_assertions_do_not_count_as_browser_behavior_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<form id="task-form"><input id="task-input"></form>'
                '<ul id="task-list"></ul><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "const form = document.getElementById('task-form');\n"
                "const input = document.getElementById('task-input');\n"
                "const list = document.getElementById('task-list');\n"
                "form.addEventListener('submit', event => {\n"
                " event.preventDefault();\n"
                " const item = document.createElement('li');\n"
                " item.textContent = input.value;\n"
                " list.appendChild(item);\n"
                "});\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_app.py").write_text(
                "import unittest\nfrom pathlib import Path\n"
                "class TestApp(unittest.TestCase):\n"
                " def test_source(self):\n"
                "  js = Path('app.js').read_text()\n"
                "  self.assertIn('addTask(', js)\n"
                "  self.assertIn('task-form', js)\n"
                "  self.assertIn('submit', js)\n",
                encoding="utf-8",
            )
            agent = self._validator(temp)
            task = "Erstelle eine Browser-App und teste sie gründlich."
            gaps = agent._validate_website_artifacts(task)

        self.assertTrue(any("Verhaltenstest" in gap for gap in gaps), gaps)

    def test_node_test_executing_actual_app_script_counts_as_behavior_test(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<form id="task-form"><input id="task-input"></form>'
                '<ul id="task-list"></ul><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "const form = document.getElementById('task-form');\n"
                "form.addEventListener('submit', event => { event.preventDefault(); addTask(); });\n",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "app.test.js").write_text(
                "import test from 'node:test';\n"
                "import assert from 'node:assert/strict';\n"
                "import { readFileSync } from 'node:fs';\n"
                "import vm from 'node:vm';\n"
                "const source = readFileSync(new URL('../app.js', import.meta.url), 'utf8');\n"
                "test('form submit adds a task', () => {\n"
                " const form = { addEventListener(name, handler) { this.handler = handler; } };\n"
                " const input = { value: 'Task' };\n"
                " const list = { children: [], appendChild(item) { this.children.push(item); } };\n"
                " const document = { getElementById: id => ({'task-form': form, 'task-input': input, 'task-list': list}[id]), createElement: () => ({textContent: ''}) };\n"
                " vm.runInNewContext(source, { document });\n"
                " form.handler({ preventDefault() {} });\n"
                " assert.equal(list.children.length, 1);\n"
                " assert.equal(list.children[0].textContent, 'Task');\n"
                "});\n",
                encoding="utf-8",
            )
            agent = self._validator(temp)
            task = "Erstelle eine Browser-App und teste sie gründlich."
            gaps = agent._validate_website_artifacts(task)

        self.assertFalse(any("Verhaltenstest" in gap for gap in gaps), gaps)

    def test_node_test_invoking_camel_case_click_handler_counts_as_behavior_test(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<button id="theme-toggle">Theme</button><script src="script.js"></script>',
                encoding="utf-8",
            )
            (root / "script.js").write_text(
                "document.getElementById('theme-toggle').addEventListener('click', () => {"
                " document.body.classList.toggle('dark'); });",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "app.test.cjs").write_text(
                "const {test}=require('node:test');\n"
                "const assert=require('node:assert/strict');\n"
                "const fs=require('node:fs');\n"
                "const vm=require('node:vm');\n"
                "test('theme click toggles dark mode',()=>{\n"
                " const button={addEventListener(_name,handler){sandbox.clickHandler=handler;}};\n"
                " const classes=new Set();\n"
                " const sandbox={document:{body:{classList:{toggle(name){classes.add(name);},contains(name){return classes.has(name);}}},getElementById:()=>button}};\n"
                " vm.runInNewContext(fs.readFileSync('script.js','utf8'),sandbox);\n"
                " sandbox.clickHandler();\n"
                " assert.equal(sandbox.document.body.classList.contains('dark'),true);\n"
                "});\n",
                encoding="utf-8",
            )

            gaps = self._validator(root)._validate_website_artifacts(
                "Create a browser website and test it thoroughly."
            )

        self.assertFalse(any("Verhaltenstest" in gap for gap in gaps), gaps)

    def test_node_test_with_noop_listener_and_manually_set_result_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<button id="go">Go</button><iframe id="frame"></iframe>'
                '<script src="app.js"></script>', encoding="utf-8",
            )
            (root / "app.js").write_text(
                "document.getElementById('go').addEventListener('click', () => {"
                " document.getElementById('frame').src = 'done'; });",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "app.test.cjs").write_text(
                "const {test}=require('node:test');\n"
                "const assert=require('node:assert/strict');\n"
                "const fs=require('node:fs');\n"
                "const vm=require('node:vm');\n"
                "test('click updates frame',()=>{\n"
                " const elements={go:{addEventListener:()=>{}},frame:{src:''}};\n"
                " const sandbox={document:{getElementById:id=>elements[id]}};\n"
                " vm.runInNewContext(fs.readFileSync('app.js','utf8'),sandbox);\n"
                " elements.frame.src='done';\n"
                " assert.equal(elements.frame.src,'done');\n"
                "});\n",
                encoding="utf-8",
            )
            gaps = self._validator(temp)._validate_website_artifacts(
                "Create a browser app and test it thoroughly."
            )

        self.assertTrue(any("Verhaltenstest" in gap for gap in gaps), gaps)

    def test_node_test_manual_copy_of_handler_is_not_a_behavior_test(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<button id="toggle">Theme</button><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "document.getElementById('toggle').addEventListener('click', () => {"
                " document.body.textContent = 'dark'; });",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "app.test.cjs").write_text(
                "const {test}=require('node:test');\n"
                "const assert=require('node:assert/strict');\n"
                "const fs=require('node:fs');\n"
                "const vm=require('node:vm');\n"
                "test('toggle changes theme',()=>{\n"
                " const body={textContent:''};\n"
                " const button={addEventListener:()=>{}};\n"
                " const document={body,getElementById:()=>button};\n"
                " vm.runInNewContext(fs.readFileSync('app.js','utf8'),{document});\n"
                " const handler=vm.runInNewContext(\"(() => { document.body.textContent='dark'; })\",{document});\n"
                " handler();\n"
                " assert.equal(body.textContent,'dark');\n"
                "});\n",
                encoding="utf-8",
            )

            gaps = self._validator(root)._validate_website_artifacts(
                "Create a browser website and test it thoroughly."
            )

        self.assertTrue(any("Verhaltenstest" in gap for gap in gaps), gaps)

    def test_browser_product_script_rejects_embedded_test_runner_code(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<button id="go">Go</button><iframe id="frame"></iframe>'
                '<script src="app.js"></script>', encoding="utf-8",
            )
            (root / "app.js").write_text(
                "import { test } from 'node:test';\n"
                "test('loads app', () => { document.getElementById('go').click(); });\n",
                encoding="utf-8",
            )
            task = (
                "Die Anwendung funktioniert nicht richtig und ihre Tests schlagen fehl. "
                "Behebe den Fehler und teste erneut."
            )
            gaps = self._validator(temp)._validate_website_artifacts(task)

        self.assertTrue(any("Produktcode" in gap and "Testcode" in gap for gap in gaps), gaps)

    def test_browser_product_script_rejects_undefined_test_assertions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<button id="go">Go</button><script src="app.js"></script>',
                encoding="utf-8",
            )
            (root / "app.js").write_text(
                "document.getElementById('go').click();\n"
                "assert.strictEqual(document.getElementById('go').textContent, 'Go');\n",
                encoding="utf-8",
            )
            task = (
                "Die Anwendung funktioniert nicht richtig und ihre Tests schlagen fehl. "
                "Behebe den Fehler und teste erneut."
            )
            gaps = self._validator(temp)._validate_website_artifacts(task)

        self.assertTrue(any("assert" in gap and "app.js" in gap for gap in gaps), gaps)

    def test_generic_repair_of_web_workspace_rejects_manually_set_test_result(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<button id="go">Go</button><iframe id="frame"></iframe>'
                '<script src="app.js"></script>', encoding="utf-8",
            )
            (root / "app.js").write_text(
                "document.getElementById('go').addEventListener('click', () => {"
                " document.getElementById('frame').src = 'done'; });",
                encoding="utf-8",
            )
            tests = root / "tests"
            tests.mkdir()
            (tests / "app.test.js").write_text(
                "import test from 'node:test';\n"
                "import assert from 'node:assert/strict';\n"
                "test('click changes frame', () => {\n"
                " const frame = { src: '' };\n"
                " const click = () => {};\n"
                " click();\n frame.src = 'done';\n"
                " assert.equal(frame.src, 'done');\n});\n",
                encoding="utf-8",
            )
            task = (
                "Die Anwendung funktioniert nicht richtig und ihre Tests schlagen fehl. "
                "Behebe den Fehler und teste erneut."
            )
            gaps = self._validator(temp)._validate_website_artifacts(task)

        self.assertTrue(any("Verhaltenstest" in gap for gap in gaps), gaps)

    def test_browser_test_repair_feedback_targets_existing_app_files(self):
        guidance = _website_validation_feedback([
            "Website-Tests in tests/test_app.py prüfen die Browser-App nicht: "
            "sie testen nur unabhängige Daten und lesen keine vorhandene HTML-, "
            "CSS- oder JavaScript-Produktdatei. Binde den Test an den echten App-Code."
        ])

        self.assertIn("tests/test_app.py", guidance)
        self.assertIn("Path('index.html').read_text", guidance)
        self.assertIn("Path('app.js').read_text", guidance)
        self.assertIn("kopiere den produktcode nicht", guidance.casefold())
        self.assertIn("Selenium", guidance)

    def test_product_code_repair_feedback_prioritizes_app_source_over_tests(self):
        guidance = _website_validation_feedback([
            "Produktcode in app.js verwendet assert ohne Definition.",
            "Die Browser-Tests führen keinen Verhaltenstest des echten JavaScript-Produktcodes aus.",
        ])

        self.assertIn("app.js", guidance)
        self.assertIn("Produktcode", guidance)
        self.assertIn("repariere zuerst", guidance.casefold())
        self.assertIn("Tests nicht", guidance)

    def test_browser_runtime_test_feedback_requests_real_node_behavior_test(self):
        guidance = _website_validation_feedback([
            "Die Browser-Tests führen keinen Verhaltenstest des echten JavaScript-"
            "Produktcodes aus. Statische String-Assertions reichen nicht."
        ])

        self.assertIn("tests/app.test.cjs", guidance)
        self.assertIn("vm.runInNewContext", guidance)
        self.assertIn("run_project_check", guidance)
        self.assertIn("ausschließlich eingebaute", guidance)
        self.assertIn("npm install", guidance)
        self.assertIn("CommonJS require", guidance)
        self.assertIn("path.join(__dirname, '../app.js')", guidance)
        self.assertIn("nach dem Laden explizit auf", guidance)
        self.assertIn("Setze den erwarteten Ergebniszustand nie im Test selbst", guidance)

    def test_browser_runtime_repair_uses_html_script_instead_of_assuming_app_js(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "index.html").write_text(
                '<script src="script.js"></script>', encoding="utf-8",
            )
            (root / "script.js").write_text(
                "document.body.dataset.ready = 'yes';", encoding="utf-8",
            )
            guidance = _website_validation_feedback(
                ["Die Browser-Tests führen keinen Verhaltenstest des echten JavaScript-"
                 "Produktcodes aus."],
                task="Erstelle index.html, styles.css, script.js und tests/test_site.py.",
                workspace_root=root,
            )

        self.assertIn("script.js", guidance)
        self.assertNotIn("app.js", guidance)
        self.assertIn("path.join(__dirname, '../script.js')", guidance)

    def test_browser_test_request_requires_successful_node_check(self):
        task = (
            "Meine Browser-App funktioniert nicht. Bitte behebe den Fehler und teste sie."
        )
        agent = Agent.__new__(Agent)
        gap = agent._validate_requested_project_check(task, [])
        passed = agent._validate_requested_project_check(task, [{
            "role": "tool", "name": "run_project_check",
            "content": "PROJECT CHECK PASSED: node test\nTests passed",
        }])

        self.assertTrue(any("node test" in item for item in gap), gap)
        self.assertEqual(passed, [])


class EmptyWorkspaceRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_repair_request_in_empty_workspace_asks_for_project_path(self):
        task = (
            "Meine Browser-App funktioniert noch immer nicht richtig. Bitte untersuche "
            "sie selbst, behebe den Fehler und teste sie gründlich."
        )
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(None, Workspace(temp), "test", reflections=False)
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, False,
            )]

        final = next(event["text"] for event in events if event.get("type") == "final")
        self.assertIn("Projektordner", final)
        self.assertIn("?", final)
        self.assertFalse(any(event.get("type") == "tool_start" for event in events))

    def test_creation_requests_are_not_misclassified_as_repairs(self):
        self.assertFalse(_requests_existing_project_repair(
            "Erstelle eine neue Browser-App und teste sie gründlich."
        ))
        self.assertFalse(_requests_existing_project_repair(
            "Untersuche kurz die Prozesse und Systeminfos in diesem Projekt."
        ))

    def test_project_file_detection_ignores_infliction_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            metadata = Path(temp, ".infliction")
            metadata.mkdir()
            (metadata / "state.json").write_text("{}", encoding="utf-8")
            self.assertFalse(_workspace_contains_project_files(Workspace(temp)))
            Path(temp, "index.html").write_text("<main></main>", encoding="utf-8")
            self.assertTrue(_workspace_contains_project_files(Workspace(temp)))


if __name__ == "__main__":
    unittest.main()
