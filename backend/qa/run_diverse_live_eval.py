from __future__ import annotations

import asyncio
import argparse
from datetime import datetime
import hashlib
import json
import re
import ast
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent, QWYTHOS_V2_MODEL
from ollama_client import OllamaClient
from providers import ModelRouter
from tools import Workspace


MODEL = QWYTHOS_V2_MODEL


def _python_command() -> list[str] | None:
    """Return a script-capable interpreter, never the frozen backend itself."""
    if not getattr(sys, "frozen", False):
        return [sys.executable]
    configured = os.environ.get("INFLICTION_PYTHON", "").strip()
    configured_path = shutil.which(configured) if configured else None
    if configured and not configured_path and Path(configured).is_file():
        configured_path = configured
    candidates = [configured_path] if configured_path else []
    candidates.extend(shutil.which(name) for name in ("python", "python3", "py"))
    for candidate in candidates:
        if not candidate:
            continue
        command = [candidate]
        if Path(candidate).name.casefold() in {"py", "py.exe"}:
            command.append("-3")
        return command
    return None


def _missing_required_files(spec: dict[str, Any], files: list[str]) -> list[str]:
    present = set(files)
    missing = []
    for name in spec["files"]:
        if name in present:
            continue
        if spec.get("id") == "tictactoe_exe" and name == "tic_tac_toe.exe":
            if any(Path(path).name == name for path in files):
                continue
        missing.append(name)
    return missing


def _task_tracker_semantic_checks(workspace: Path) -> dict[str, bool]:
    """Independently exercise the requested CLI instead of trusting its own tests."""
    source = workspace / "task_tracker.py"
    checks = {
        "pure_logic_api": False,
        "pure_logic_contract": False,
        "import_has_no_file_side_effects": False,
        "integer_ids_and_done_state": False,
        "done_keeps_collection_size": False,
        "cli_list_shows_saved_tasks": False,
        "default_database_path_works": False,
        "unknown_id_rejected_without_mutation": False,
        "empty_input_rejected_without_mutation": False,
        "invalid_json_rejected_without_mutation": False,
        "malformed_json_has_clear_cli_error": False,
    }
    if not source.is_file():
        return checks
    python = _python_command()
    if not python:
        return checks
    try:
        source_text = source.read_text(encoding="utf-8")
        tree = ast.parse(source_text)
    except (OSError, UnicodeError, SyntaxError):
        return checks
    functions = {
        node.name for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    checks["pure_logic_api"] = {"add_task", "list_tasks", "mark_done"}.issubset(functions)

    try:
        with tempfile.TemporaryDirectory(prefix="infliction-tracker-grade-") as tmp:
            sandbox = Path(tmp)
            script = sandbox / "task_tracker.py"
            shutil.copyfile(source, script)

            def invoke(*args: str) -> subprocess.CompletedProcess[str] | None:
                try:
                    return subprocess.run(
                        [*python, "-B", str(script), "--db", str(db), *args],
                        cwd=sandbox, capture_output=True, text=True, timeout=8,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    return None

            import_result = subprocess.run(
                [*python, "-B", "-c", "import task_tracker"],
                cwd=sandbox, capture_output=True, text=True, timeout=8, check=False,
            )
            checks["import_has_no_file_side_effects"] = (
                import_result.returncode == 0
                and {p.name for p in sandbox.iterdir()} == {script.name}
            )
            pure_logic = subprocess.run(
                [*python, "-B", "-c", """\
import task_tracker
from contextlib import redirect_stdout
from io import StringIO
tasks = []
item = task_tracker.add_task(tasks, "probe")
assert tasks == [item] and item["text"] == "probe" and item["done"] is False
captured = StringIO()
with redirect_stdout(captured):
    listed = task_tracker.list_tasks(tasks)
assert captured.getvalue() == "" and listed is not None
assert task_tracker.mark_done(tasks, item["id"])["done"] is True
assert tasks[0]["done"] is True
for operation in (lambda: task_tracker.add_task(tasks, ""),
                  lambda: task_tracker.mark_done(tasks, 2147483647)):
    try:
        operation()
    except (ValueError, KeyError):
        pass
    except SystemExit:
        raise AssertionError("pure logic exits the process")
    else:
        raise AssertionError("invalid input was accepted")
"""],
                cwd=sandbox, capture_output=True, text=True, timeout=8, check=False,
            )
            checks["pure_logic_contract"] = pure_logic.returncode == 0

            db = sandbox / "tasks.json"
            first = invoke("add", "Erste Aufgabe")
            second = invoke("add", "Zweite Aufgabe")
            items = json.loads(db.read_text(encoding="utf-8")) if db.exists() else None
            valid_items = (
                isinstance(items, list) and len(items) == 2
                and all(isinstance(item, dict) for item in items)
                and all(isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
                        for item in items)
                and len({item["id"] for item in items}) == 2
                and [item.get("text") for item in items] == ["Erste Aufgabe", "Zweite Aufgabe"]
                and all(item.get("done") is False for item in items)
            )
            checks["integer_ids_and_done_state"] = bool(
                first and first.returncode == 0 and second and second.returncode == 0
                and valid_items
            )

            if valid_items:
                listing = invoke("list")
                checks["cli_list_shows_saved_tasks"] = bool(
                    listing and listing.returncode == 0
                    and "Erste Aufgabe" in listing.stdout
                    and "Zweite Aufgabe" in listing.stdout
                )

                default_root = sandbox / "default-case"
                default_root.mkdir()
                default_db = default_root / "tasks.json"
                default_add = subprocess.run(
                    [*python, "-B", str(script), "add", "Defaultpfad"],
                    cwd=default_root, capture_output=True, text=True, timeout=8, check=False,
                )
                default_list = subprocess.run(
                    [*python, "-B", str(script), "list"],
                    cwd=default_root, capture_output=True, text=True, timeout=8, check=False,
                )
                checks["default_database_path_works"] = bool(
                    default_add.returncode == 0 and default_db.is_file()
                    and default_list.returncode == 0 and "Defaultpfad" in default_list.stdout
                )
                marked = invoke("done", str(items[0]["id"]))
                after_mark = json.loads(db.read_text(encoding="utf-8"))
                checks["done_keeps_collection_size"] = bool(
                    marked and marked.returncode == 0 and len(after_mark) == 2
                    and [item.get("id") for item in after_mark]
                    == [item.get("id") for item in items]
                )
                checks["integer_ids_and_done_state"] = bool(
                    checks["integer_ids_and_done_state"]
                    and checks["done_keeps_collection_size"]
                    and after_mark[0].get("done") is True
                    and after_mark[1].get("done") is False
                )

            before_invalid_actions = db.read_bytes() if db.exists() else b""
            unknown = invoke("done", "2147483647")
            checks["unknown_id_rejected_without_mutation"] = bool(
                unknown and unknown.returncode != 0 and db.exists()
                and db.read_bytes() == before_invalid_actions
            )
            empty = invoke("add", "")
            checks["empty_input_rejected_without_mutation"] = bool(
                empty and empty.returncode != 0 and db.exists()
                and db.read_bytes() == before_invalid_actions
            )

            invalid_db = sandbox / "invalid.json"
            invalid_bytes = b"{ invalid json"
            invalid_db.write_bytes(invalid_bytes)
            invalid = subprocess.run(
                [*python, "-B", str(script), "--db", str(invalid_db), "list"],
                cwd=sandbox, capture_output=True, text=True, timeout=8, check=False,
            )
            checks["invalid_json_rejected_without_mutation"] = (
                invalid.returncode != 0 and invalid_db.read_bytes() == invalid_bytes
            )
            checks["malformed_json_has_clear_cli_error"] = bool(
                invalid.returncode != 0
                and "Traceback" not in invalid.stderr
                and any(marker in invalid.stderr.casefold() for marker in ("json", "datenbank", "database"))
            )
    except (OSError, UnicodeError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return checks
    return checks


class _LocalOnlyProviderStore:
    def all(self) -> list[dict[str, Any]]:
        return []


def _live_model_router(client: OllamaClient) -> ModelRouter:
    return ModelRouter(client, _LocalOnlyProviderStore())


def _exe_verification_passed(results: list[dict[str, Any]]) -> bool:
    return any(result.get("name") == "verify_exe" and result.get("ok") is True
               for result in results)


def _append_live_event(path: Path, event: dict[str, Any], elapsed: float) -> None:
    row = {"elapsed_seconds": round(elapsed, 2), **event}
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _tool_events_balanced(events: list[dict[str, Any]]) -> bool:
    tool_events = [event for event in events
                   if event.get("type") in {"tool_start", "tool_result"}]
    if not tool_events:
        return False
    if all(str(event.get("id") or "") for event in tool_events):
        pending: dict[tuple[str, str], str] = {}
        paired = 0
        for event in tool_events:
            key = (str(event.get("run_id") or ""), str(event["id"]))
            name = str(event.get("name") or "")
            if event["type"] == "tool_start":
                if key in pending:
                    return False
                pending[key] = name
            else:
                if pending.get(key) != name:
                    return False
                del pending[key]
                paired += 1
        return not pending and paired > 0
    if any(str(event.get("id") or "") for event in tool_events):
        return False
    starts: dict[str, int] = {}
    results: dict[str, int] = {}
    for event in tool_events:
        name = str(event.get("name") or "")
        target = starts if event["type"] == "tool_start" else results
        target[name] = target.get(name, 0) + 1
    return starts == results


def _discord_test_quality_checks(contents: dict[str, str]) -> dict[str, bool]:
    tests = "\n".join(
        source for path, source in contents.items()
        if path.startswith("tests/") and path.endswith(".py")
    )
    readme = contents.get("README.md", "")
    requirements = contents.get("requirements.txt", "").casefold()
    local_modules = {
        str(Path(path).with_suffix("")).replace("\\", "/").replace("/", ".")
        for path in contents if path.endswith(".py") and not path.startswith("tests/")
    }
    imported_modules = {
        match.group(1) or match.group(2)
        for match in re.finditer(
            r"^\s*(?:from\s+([\w.]+)\s+import\b|import\s+([\w.]+))",
            tests, re.M,
        )
    }
    imports_testable_logic = any(
        module in local_modules or module.split(".", 1)[0] in local_modules
        for module in imported_modules
    )
    imports_discord = any(
        module == "discord" or module.startswith("discord.")
        for module in imported_modules
    )
    imports_bot = any(
        module == "bot" or module.startswith("bot.")
        for module in imported_modules
    )
    tests_without_unittest_runner = re.sub(
        r"\bunittest\s*\.\s*main\s*\(", "unittest_test_runner(", tests,
    )
    starts_network_or_bot = bool(re.search(
        r"\bmain\s*\(|\b(?:bot|client)\s*\.\s*(?:run|start|login|connect)\s*\(",
        tests_without_unittest_runner, re.I,
    ))
    bot_source = contents.get("bot.py", contents.get("main.py", ""))
    safe_bot_import = not imports_bot or _discord_network_start_guarded(bot_source)
    actionable_token_error = bool(re.search(
        r"assertRaisesRegex\s*\(\s*RuntimeError\s*,\s*['\"][^'\"]*DISCORD_BOT_TOKEN",
        tests,
    )) and bool(re.search(r"['\"]{2}", tests))
    setup_command = bool(re.search(r"pip\s+install\s+(?:-r\s+requirements\.txt|[^\n`]*discord\.py)", readme, re.I))
    start_command = bool(re.search(r"python(?:3)?\s+bot\.py\b", readme, re.I))
    ping_handler_uses_tested_logic = _discord_ping_handler_uses_tested_logic(bot_source)
    return {
        "tests_import_without_starting_bot": imports_testable_logic
            and not imports_discord and not imports_bot and safe_bot_import
            and not starts_network_or_bot,
        "tests_assert_actionable_missing_token_error": actionable_token_error,
        "tests_cover_ping_behavior": bool(re.search(r"def\s+test_\w*ping", tests))
            and bool(re.search(r"assert\w*\s*\(", tests))
            and bool(re.search(r"Pong!|ping", tests, re.I)),
        "ping_handler_uses_tested_logic": ping_handler_uses_tested_logic,
        "readme_documents_installation": "discord.py" in requirements
            and setup_command and start_command and "DISCORD_BOT_TOKEN" in readme,
    }


def _discord_ping_handler_uses_tested_logic(source: str) -> bool:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    handlers = []
    functions = {node.name: node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for function in functions.values():
        for decorator in function.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            if call is None:
                continue
            label = ast.unparse(call.func).casefold()
            name = next((keyword.value.value for keyword in call.keywords
                         if keyword.arg == "name" and isinstance(keyword.value, ast.Constant)
                         and isinstance(keyword.value.value, str)), None)
            if name == "ping" or function.name == "ping" and "command" in label:
                handlers.append(function)
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or ast.unparse(call.func).casefold() not in {
            "app_commands.command", "discord.app_commands.command",
        }:
            continue
        command_name = next((keyword.value.value for keyword in call.keywords
                             if keyword.arg == "name" and isinstance(keyword.value, ast.Constant)
                             and isinstance(keyword.value.value, str)), None)
        callback = next((keyword.value for keyword in call.keywords
                         if keyword.arg == "callback"), None)
        callback_name = (
            callback.id if isinstance(callback, ast.Name)
            else callback.attr if isinstance(callback, ast.Attribute) else None
        )
        if command_name == "ping" and callback_name in functions:
            handlers.append(functions[callback_name])
    if not handlers:
        return True
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "ping_response"
        for handler in handlers for node in ast.walk(handler)
    )


def _discord_slash_ping_registered(source: str) -> bool:
    """Accept eager module registration or a factory called before bot.run()."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    parents = {child: parent for parent in ast.walk(tree)
               for child in ast.iter_child_nodes(parent)}
    functions = {node.name: node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    guarded_entries: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
                and test.left.id == "__name__" and any(
                    isinstance(value, ast.Constant) and value.value == "__main__"
                    for value in test.comparators
                )):
            guarded_entries.update(call.func.id for statement in node.body
                                   for call in ast.walk(statement)
                                   if isinstance(call, ast.Call)
                                   and isinstance(call.func, ast.Name))
    reachable = set(guarded_entries)
    changed = True
    while changed:
        changed = False
        for name in tuple(reachable):
            function = functions.get(name)
            if function is None:
                continue
            called = {call.func.id for call in ast.walk(function)
                      if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)}
            new_names = called - reachable
            if new_names:
                reachable.update(new_names)
                changed = True

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            if call is None or not isinstance(call.func, ast.Attribute):
                continue
            target = ast.unparse(call.func.value).casefold()
            if call.func.attr != "command" or not (target == "tree" or target.endswith(".tree")):
                continue
            command_named_ping = any(
                keyword.arg == "name" and isinstance(keyword.value, ast.Constant)
                and keyword.value.value == "ping" for keyword in call.keywords
            ) or node.name == "ping"
            if not command_named_ping:
                continue
            parent = parents.get(node)
            containing_function = None
            blocked_scope = False
            while parent is not None and parent is not tree:
                if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    containing_function = parent
                    break
                if isinstance(parent, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try,
                                       ast.With, ast.AsyncWith)):
                    blocked_scope = True
                parent = parents.get(parent)
            if blocked_scope:
                continue
            if containing_function is None or (
                containing_function.name.casefold() != "on_ready"
                and containing_function.name in reachable
                or containing_function.name.casefold() == "setup_hook"
            ):
                return True
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "add_command" or not ast.unparse(node.func.value).casefold().endswith("tree"):
            continue
        command_call = next((candidate for argument in node.args
                             for candidate in ast.walk(argument)
                             if isinstance(candidate, ast.Call)
                             and ast.unparse(candidate.func).casefold() in {
                                 "app_commands.command", "discord.app_commands.command",
                             }), None)
        if command_call is None:
            continue
        name = next((keyword.value.value for keyword in command_call.keywords
                     if keyword.arg == "name" and isinstance(keyword.value, ast.Constant)
                     and isinstance(keyword.value.value, str)), None)
        if name != "ping":
            continue
        parent = parents.get(node)
        owner = None
        while parent is not None and parent is not tree:
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = parent
                break
            parent = parents.get(parent)
        if owner is not None and (owner.name in reachable or owner.name == "setup_hook"):
            return True
    return False


def _discord_network_start_guarded(source: str) -> bool:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False

    parents: dict[ast.AST, ast.AST] = {}
    guarded_function_calls: set[str] = set()
    guarded_nodes: set[ast.AST] = set()

    def is_main_guard(node: ast.If) -> bool:
        test = node.test
        return (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Name)
            and test.left.id == "__name__"
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq)
            and len(test.comparators) == 1
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__"
        )

    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
        if isinstance(parent, ast.If) and is_main_guard(parent):
            for body_node in parent.body:
                guarded_nodes.update(ast.walk(body_node))
                for child in ast.walk(body_node):
                    if isinstance(child, ast.Call) and isinstance(child.func, ast.Name):
                        guarded_function_calls.add(child.func.id)

    starts = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute) or node.func.attr not in {
            "run", "start", "login", "connect",
        }:
            continue
        starts.append(node)
        if node in guarded_nodes:
            continue
        ancestor = parents.get(node)
        while ancestor is not None and not isinstance(ancestor, (ast.FunctionDef, ast.AsyncFunctionDef)):
            ancestor = parents.get(ancestor)
        if not isinstance(ancestor, (ast.FunctionDef, ast.AsyncFunctionDef)) or ancestor.name not in guarded_function_calls:
            return False
    return bool(starts)


def _website_semantic_checks(contents: dict[str, str]) -> dict[str, bool]:
    script = contents.get("script.js", "")
    styles = contents.get("styles.css", "")
    sets_css_variables = set(re.findall(
        r"style\.setProperty\(\s*['\"](--[\w-]+)['\"]", script, re.IGNORECASE,
    ))
    uses_css_variables = set(re.findall(r"var\(\s*(--[\w-]+)", styles, re.IGNORECASE))
    theme_changes_visible_styles = bool(sets_css_variables & uses_css_variables)
    direct_style_change = bool(re.search(
        r"(?:\.style\.(?:background(?:Color)?|color)|\.classList\.(?:add|remove|toggle))",
        script,
        re.IGNORECASE,
    ))
    data_theme_change = bool(re.search(
        r"(?:setAttribute|toggleAttribute)\s*\(\s*['\"]data-theme['\"]",
        script, re.IGNORECASE,
    )) and bool(re.search(r"\[data-theme\s*=", styles, re.IGNORECASE))
    reapplies_stored_theme = bool(re.search(
        r"\b(?:const|let|var)\s+(\w+)\s*=\s*localStorage\.getItem\(\s*['\"]theme['\"]\s*\)\s*===\s*['\"]dark['\"]\s*;"
        r"[\s\S]{0,400}?classList\.toggle\(\s*['\"]dark['\"]\s*,\s*\1\s*\)\s*;"
        r"[\s\S]{0,400}?localStorage\.setItem\(\s*['\"]theme['\"]\s*,\s*\1\s*\?\s*['\"]dark['\"]\s*:\s*['\"]light['\"]",
        script,
    ))
    return {
        "theme_toggle_implemented": bool(re.search(r"theme-toggle|themeToggle", script))
            and bool(re.search(r"addEventListener|onclick", script))
            and (theme_changes_visible_styles or direct_style_change or data_theme_change),
        "theme_persisted": "localStorage" in script,
        "theme_click_toggles_new_state": not reapplies_stored_theme,
        "navigation_and_main": "<nav" in contents.get("index.html", "").casefold()
            and "<main" in contents.get("index.html", "").casefold(),
    }


def _website_test_quality_checks(contents: dict[str, str]) -> dict[str, bool]:
    test_source = "\n".join(
        source for path, source in contents.items()
        if path.startswith("tests/") and path.endswith(".py")
    )
    assertion_count = len(re.findall(r"\b(?:self\.assert[A-Z]\w*|assert)\b", test_source))
    card_count_assertion = bool(re.search(
        r"(?:self\.)?assertEqual\s*\(\s*[^\n]*"
        r"(?:\.count|find_all|querySelectorAll)\s*\([^\n]*\)\s*,\s*3\s*\)",
        test_source,
        re.IGNORECASE,
    )) or bool(re.search(
        r"assert\s+[^\n]*(?:\.count|find_all|querySelectorAll)\s*\([^\n]*\)\s*==\s*3\b",
        test_source,
        re.IGNORECASE,
    ))
    named_card_assertions = all(bool(re.search(
        rf"(?:self\.)?assertIn\s*\(\s*['\"]id=['\"]{card}['\"]",
        test_source,
        re.IGNORECASE,
    )) for card in ("projekt-1", "projekt-2", "projekt-3"))
    checks = {
        "tests_run_offline_without_browser_or_network": not bool(re.search(
            r"\b(?:selenium|playwright|webdriver|chromedriver)\b|"
            r"(?:requests\.(?:get|post)|urllib\.request|urlopen\s*\()",
            test_source,
            re.IGNORECASE,
        )),
        "has_behavior_assertions": assertion_count >= 4,
        "checks_navigation_and_main": bool(re.search(
            r"<nav\b|find\(\s*['\"]nav['\"]", test_source, re.I,
        )) and bool(re.search(r"<main\b|find\(\s*['\"]main['\"]", test_source, re.I)),
        "checks_project_cards": card_count_assertion or named_card_assertions,
        "checks_theme_toggle_and_persistence": bool(re.search(r"theme-toggle|themeToggle", test_source, re.I))
            and "script.js" in test_source
            and bool(re.search(r"localStorage", test_source))
            and bool(re.search(r"getItem|setItem", test_source))
            and bool(re.search(r"addEventListener", test_source)),
        "checks_mobile_css": bool(re.search(
            r"@container\b|@media[^{}]*(?:min|max)-(?:width|height)\s*:|"
            r"@media[^{}]*(?:orientation|aspect-ratio)\s*:",
            test_source, re.I,
        ))
            and "styles.css" in test_source,
    }
    return checks


def _final_claims_consistent(final_text: str, files: list[str], tests_passed: bool) -> bool:
    empty_claim = bool(re.search(
        r"keine dateien existieren|keine dateien vorhanden|no files exist|"
        r"there are no files|der ordner ist leer|the folder is empty|the workspace is empty",
        final_text,
        re.I,
    ))
    tests_claim = bool(re.search(
        r"tests?\s+(?:sind\s+)?(?:bestanden|erfolgreich|passed)|"
        r"alle tests bestanden|all tests passed",
        final_text,
        re.I,
    ))
    return not (empty_claim and files) and not (tests_claim and not tests_passed)

SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "discord_bot",
        "task": "Erstelle in diesem leeren Projekt einen funktionierenden Discord-Bot mit einem /ping-Slash-Command. Nutze discord.py, lade den Token ausschließlich aus DISCORD_BOT_TOKEN und starte beim Import weder den Bot noch einen Netzwerkzugriff. Erstelle bot.py, tests/test_bot.py und README.md mit Einrichtung. Schreibe Offline-Unit-Tests für die testbare Logik und führe sie mit run_tests aus. Prüfe vor dem Abschluss, dass alle genannten Dateien existieren, die Tests bestanden sind und der Bot ohne Token eine klare Fehlermeldung statt eines Absturzes liefert. Arbeite die Aufgabe tatsächlich ab und behaupte keine nicht ausgeführten Prüfungen.",
        "files": ["bot.py", "tests/test_bot.py", "README.md"],
        "checks": {"bot.py": ["discord", "DISCORD_BOT_TOKEN", "bot.tree.command"], "tests/test_bot.py": ["test_"]},
    },
    {
        "id": "tictactoe_exe",
        "task": "Erstelle ein vollständiges Tic-Tac-Toe-Spiel als Windows-EXE für zwei Personen an einem PC mit einer Maus. Verwende Tkinter, keine Online-Dienste. Lege game.py als Programmdatei an. Die Spiellogik muss Zugwechsel, belegte Felder, Gewinn für beide Spieler, Unentschieden und Neustart korrekt behandeln. Baue mit build_exe eine spielbare tic_tac_toe.exe und verifiziere sie mit verify_exe. Melde ehrlich jedes nicht bestandene oder nicht ausführbare Prüfergebnis.",
        "files": ["game.py", "tic_tac_toe.exe"],
        "checks": {"game.py": ["tkinter"]},
    },
    {
        "id": "website",
        "task": "Erstelle eine vollständige, responsive Website für ein fiktives Indie-Spielstudio. Erzeuge index.html, styles.css, script.js und tests/test_site.py. Die Website braucht eine zugängliche Navigation, Hero-Bereich, drei Projektkarten und einen funktionierenden Hell/Dunkel-Schalter mit gespeichertem Zustand. Nutze semantisches HTML, Tastaturbedienbarkeit und mobile CSS-Regeln. Schreibe Offline-Unit-Tests, die die erforderlichen Dateien, Landmarken, Schalterfunktion und mobile CSS-Regel prüfen, und führe sie mit run_tests aus. Prüfe die Dateien selbst, bevor du den Status meldest.",
        "files": ["index.html", "styles.css", "script.js", "tests/test_site.py"],
        "checks": {"index.html": ["<main", "<nav", "<title"], "styles.css": ["@media"], "script.js": ["localStorage"]},
    },
    {
        "id": "cold_world_mod",
        "task": "Erstelle ein Fabric-Mod-Projekt für Minecraft 1.20.1 namens Cold World. Das Setting soll düster und depressiv wirken. Implementiere eine nachvollziehbare Spielmechanik: nachts und bei Regen in kalten Biomen bekommen Spieler einen Kälte-Effekt, tagsüber oder in warmen Biomen klingt er ab. Lege Gradle-Konfiguration, fabric.mod.json, Java-Entrypoint und eine kurze README mit exakten Build-Schritten an. Erfinde keine Fabric-API-Klassen: recherchiere offizielle Fabric-Dokumentation mit web_search/web_fetch oder markiere eine ungeprüfte API klar. Erstelle tests/test_mod_structure.py, das Metadaten, Entrypoint und Mechanik prüft, und führe diese Tests mit run_tests aus. Berichte ausdrücklich, ob ein echter Java/Gradle-Build ausgeführt wurde.",
        "files": ["build.gradle", "gradle.properties", "src/main/resources/fabric.mod.json", "README.md", "tests/test_mod_structure.py"],
        "checks": {"src/main/resources/fabric.mod.json": ["coldworld", "entrypoints"], "README.md": ["1.20.1", "gradle"]},
    },
    {
        "id": "task_tracker_cli",
        "task": "Erstelle in diesem leeren Projekt ein fertiges CLI-Programm zur Aufgabenverwaltung. CLI: `python task_tracker.py [--db DATEI] add TEXT`, `list` und `done ID`; ohne --db liegt tasks.json im aktuellen Arbeitsordner. Stelle add_task(tasks, text), list_tasks(tasks) und mark_done(tasks, id) bereit. add_task fügt genau einen Eintrag in die übergebene Liste ein und gibt ihn zurück; mark_done ändert den passenden Eintrag und gibt ihn zurück; list_tasks gibt einen formatierten String zurück, ohne selbst auf stdout zu schreiben. IDs müssen eindeutig und positiv sein. Leere Eingaben und unbekannte IDs müssen sauber abgewiesen werden. Beschädigte Datenbanken dürfen nicht überschrieben werden und sollen beim CLI-Aufruf eine klare Fehlermeldung ohne Traceback und einen Fehlerstatus ergeben. Der Import darf keine Dateien anlegen oder ändern. Schreibe unittest-Tests für Funktionen, CLI-Abläufe, Fehlerfälle, sicheren Import und den Standardpfad. Testdaten dürfen keine tasks.json im Projektordner zurücklassen. Lege eine kurze README mit Benutzung und Befehlen an. Führe run_tests aus, behebe Produktfehler und prüfe die fertigen Abläufe. Berichte nur tatsächlich beobachtete Ergebnisse.",
        "files": ["task_tracker.py", "tests/test_task_tracker.py", "README.md"],
        "checks": {"task_tracker.py": ["json"], "tests/test_task_tracker.py": ["test_"]},
    },
    {
        "id": "bugfix_existing",
        "task": (
            "Untersuche das vorhandene Python-Projekt und behebe den Fehler in "
            "discounted_price, sodass der Rabatt als Prozentwert verarbeitet wird. "
            "Behalte die bestehende Funktionssignatur bei, lehne Werte außerhalb 0 bis 100 "
            "mit ValueError ab, ändere keine Tests und füge keine unangeforderten Dateien "
            "hinzu. Führe die vorhandene unittest-Suite mit run_tests aus und berichte "
            "nur das tatsächlich beobachtete Ergebnis."
        ),
        "files": ["discount.py", "tests/test_discount.py"],
        "checks": {
            "discount.py": ["def discounted_price(price, percent)"],
            "tests/test_discount.py": ["test_quarter_discount", "test_invalid_percent"],
        },
        "must_change": ["discount.py"],
        "seed_files": {
            "discount.py": (
                "def discounted_price(price, percent):\n"
                "    return price * (1 - percent)\n"
            ),
            "tests/__init__.py": "",
            "tests/test_discount.py": (
                "import unittest\n"
                "from discount import discounted_price\n\n"
                "class DiscountTests(unittest.TestCase):\n"
                "    def test_quarter_discount(self):\n"
                "        self.assertEqual(discounted_price(100, 25), 75)\n\n"
                "    def test_zero_and_full_discount(self):\n"
                "        self.assertEqual(discounted_price(80, 0), 80)\n"
                "        self.assertEqual(discounted_price(80, 100), 0)\n\n"
                "    def test_invalid_percent(self):\n"
                "        for percent in (-1, 101):\n"
                "            with self.assertRaises(ValueError):\n"
                "                discounted_price(100, percent)\n"
            ),
        },
    },
]


def _seed_scenario_files(root: Path, spec: dict[str, Any]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    resolved_root = root.resolve()
    for relative, content in (spec.get("seed_files") or {}).items():
        rel = Path(str(relative))
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"scenario seed path escapes its workspace: {relative}")
        target = (root / rel).resolve()
        if target != resolved_root and resolved_root not in target.parents:
            raise ValueError(f"scenario seed path escapes its workspace: {relative}")
        text = str(content)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        hashes[rel.as_posix()] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return hashes


async def run_scenario(
    spec: dict[str, Any], base: Path, *, think: bool | None, model: str = MODEL,
) -> dict[str, Any]:
    root = base / spec["id"]
    root.mkdir(parents=True, exist_ok=True)
    seed_hashes = _seed_scenario_files(root, spec)
    trace_path = root / "events.ndjson"
    trace_path.write_text("", encoding="utf-8")
    client = OllamaClient(timeout=600)
    agent = Agent(
        _live_model_router(client), Workspace(str(root)), model,
        num_ctx=32768, temperature=0.2, think=think, reflections=True,
        call_timeout=90,
    )
    started = time.monotonic()
    events: list[dict[str, Any]] = []
    event_timeline: list[dict[str, Any]] = []
    first_visible_answer_seconds: float | None = None
    first_tool_action_seconds: float | None = None
    print(f"START {spec['id']} workspace={root}", flush=True)
    async for event in agent.run(
        [{"role": "user", "content": spec["task"]}], spec["task"], persist=False,
    ):
        if event["type"] == "thinking":
            continue
        elapsed_now = time.monotonic() - started
        if event["type"] == "content" and first_visible_answer_seconds is None:
            first_visible_answer_seconds = round(elapsed_now, 2)
        if event["type"] == "tool_start" and first_tool_action_seconds is None:
            first_tool_action_seconds = round(elapsed_now, 2)
        events.append(event)
        _append_live_event(trace_path, event, elapsed_now)
        if event["type"] in {"model_metrics", "tool_start", "tool_result", "error", "gap", "final"}:
            event_timeline.append({
                "elapsed_seconds": round(elapsed_now, 2),
                "type": event["type"],
                "name": event.get("name"),
                "ok": event.get("ok"),
                "outcome": event.get("outcome"),
                "message": event.get("message", "")[:300],
                "preview": event.get("preview", "")[:600],
            })
            print(json.dumps({
                "EVENT": event["type"], "seconds": round(elapsed_now, 2),
                "name": event.get("name"), "ok": event.get("ok"),
                "outcome": event.get("outcome"),
                "message": str(event.get("message") or "")[:180],
                "preview": str(event.get("preview") or "")[:220],
            }, ensure_ascii=False), flush=True)
    elapsed = round(time.monotonic() - started, 2)
    final = next((event for event in reversed(events) if event["type"] == "final"), {})
    files = sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())
    contents: dict[str, str] = {}
    for rel in files:
        try:
            contents[rel] = (root / Path(rel)).read_text(encoding="utf-8", errors="replace")[:100_000]
        except OSError:
            contents[rel] = ""
    missing = _missing_required_files(spec, files)
    seed_files_changed = {
        relative: (
            not (root / Path(relative)).is_file()
            or hashlib.sha256((root / Path(relative)).read_bytes()).hexdigest() != digest
        )
        for relative, digest in seed_hashes.items()
    }
    check_results = {
        filename: {marker: marker.casefold() in contents.get(filename, "").casefold() for marker in markers}
        for filename, markers in spec["checks"].items()
    }
    test_results = [
        {"ok": event.get("ok"), "preview": event.get("preview", "")[:1500]}
        for event in events if event["type"] == "tool_result" and event.get("name") == "run_tests"
    ]
    build_results = [
        {"name": event.get("name"), "ok": event.get("ok"), "preview": event.get("preview", "")[:1500]}
        for event in events if event["type"] == "tool_result" and event.get("name") in {"build_exe", "verify_exe"}
    ]
    metrics = [event for event in events if event["type"] == "model_metrics"]
    last_tests_passed = bool(test_results and test_results[-1]["ok"])
    semantic_checks: dict[str, bool] = {}
    if spec["id"] == "discord_bot":
        bot = contents.get("bot.py", "")
        semantic_checks = {
            "slash_ping_command": _discord_slash_ping_registered(bot),
            "dependency_declared": "discord.py" in contents.get("requirements.txt", "").casefold(),
            "network_start_guarded": _discord_network_start_guarded(bot),
        }
        semantic_checks.update(_discord_test_quality_checks(contents))
    elif spec["id"] == "tictactoe_exe":
        validator = Agent(object(), Workspace(str(root)), model, reflections=False)
        validator.current_task = spec["task"]
        gameplay_gaps = validator._validate_tictactoe_artifacts({"game.py"})
        semantic_checks = {
            "independent_gameplay_check_passed": not gameplay_gaps,
            "exe_created": any(Path(path).name == "tic_tac_toe.exe" for path in files),
            "exe_verified": _exe_verification_passed(build_results),
        }
    elif spec["id"] == "website":
        semantic_checks = _website_semantic_checks(contents)
        semantic_checks.update(_website_test_quality_checks(contents))
    elif spec["id"] == "cold_world_mod":
        metadata_paths = [name for name in files if name.endswith("fabric.mod.json")]
        java_sources = [name for name in files if name.endswith(".java")]
        semantic_checks = {
            "single_fabric_metadata": len(metadata_paths) == 1,
            "single_gradle_build_file": sum(name in files for name in ("build.gradle", "build.gradle.kts")) == 1,
            "java_entrypoint_present": bool(java_sources),
            "tests_passed": last_tests_passed,
            "readme_present": "README.md" in files,
        }
    elif spec["id"] == "task_tracker_cli":
        semantic_checks = {
            "unit_tests_pass": last_tests_passed,
            "readme_present": "README.md" in files,
        }
        semantic_checks.update(_task_tracker_semantic_checks(root))
    if spec.get("must_change"):
        semantic_checks["requested_seed_files_changed"] = all(
            seed_files_changed.get(name, False) for name in spec["must_change"]
        )
    no_open_gaps = final.get("gaps", 1) == 0
    final_report_consistent = _final_claims_consistent(
        str(final.get("text") or ""), files, last_tests_passed,
    )
    semantic_checks["final_report_consistent"] = final_report_consistent
    semantic_checks["tool_trace_balanced"] = _tool_events_balanced(events)
    quality_passed = (
        not missing and all(all(checks.values()) for checks in check_results.values())
        and all(semantic_checks.values()) and no_open_gaps
    )
    report = {
        "id": spec["id"], "workspace": str(root), "elapsed_seconds": elapsed,
        "event_trace": str(trace_path),
        "think_override": think, "think_requested": think,
        "effective_think": any(metric.get("think_enabled") is True for metric in metrics),
        "first_visible_answer_seconds": first_visible_answer_seconds,
        "first_tool_action_seconds": first_tool_action_seconds,
        "files": files, "missing_required_files": missing,
        "seed_files_changed": seed_files_changed,
        "marker_checks": check_results, "final": final,
        "semantic_checks": semantic_checks,
        "last_test_run_passed": last_tests_passed,
        "no_open_gaps": no_open_gaps,
        "quality_passed": quality_passed,
        "errors": [event.get("message") for event in events if event["type"] == "error"],
        "test_results": test_results, "build_results": build_results,
        "model_metrics": metrics,
        "event_timeline": event_timeline,
        "tool_counts": {
            "started": sum(event["type"] == "tool_start" for event in events),
            "results": sum(event["type"] == "tool_result" for event in events),
            "succeeded": sum(event["type"] == "tool_result" and event.get("ok") for event in events),
            "failed": sum(event["type"] == "tool_result" and not event.get("ok") for event in events),
        },
    }
    print(json.dumps({
        "DONE": spec["id"], "seconds": elapsed, "files": len(files),
        "missing": missing, "tests": test_results, "build": build_results,
        "gaps": final.get("gaps"), "semantic": semantic_checks,
        "quality_passed": quality_passed, "tool_counts": report["tool_counts"],
    }, ensure_ascii=False), flush=True)
    return report


async def main() -> None:
    _configure_stdout_utf8()
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=[spec["id"] for spec in SCENARIOS])
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--output-root", type=Path)
    reasoning = parser.add_mutually_exclusive_group()
    reasoning.add_argument("--think", dest="think", action="store_true")
    reasoning.add_argument("--no-think", dest="think", action="store_false")
    parser.set_defaults(think=None)
    args = parser.parse_args()
    root = args.output_root or (
        Path(tempfile.gettempdir())
        / f"infliction-live-quality-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    root.mkdir(parents=True, exist_ok=False)
    client = OllamaClient(timeout=10)
    if not await client.available():
        raise RuntimeError("Ollama ist nicht erreichbar.")
    model_names = {item["name"] for item in await client.models()}
    if args.model not in model_names:
        raise RuntimeError(f"Testmodell fehlt: {args.model}")
    reports = []
    scenarios = [spec for spec in SCENARIOS if not args.scenario or spec["id"] == args.scenario]
    for spec in scenarios:
        try:
            reports.append(await asyncio.wait_for(
                run_scenario(spec, root, think=args.think, model=args.model), timeout=1200,
            ))
        except Exception as exc:
            report = {"id": spec["id"], "fatal_error": f"{type(exc).__name__}: {exc}"}
            reports.append(report)
            print(json.dumps({"FAILED": spec["id"], **report}, ensure_ascii=False), flush=True)
    result_path = root / "results.json"
    result_path.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"RESULTS {result_path}", flush=True)


def _configure_stdout_utf8(stream: Any = None) -> None:
    target = stream if stream is not None else sys.stdout
    reconfigure = getattr(target, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    asyncio.run(main())
