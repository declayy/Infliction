"""Lifecycle-Hooks — deterministische Automatisierung wie Claude Code / Codex.

Unterstuetzte Events: ``SessionStart``, ``PreToolUse``, ``PostToolUse``,
``PreCompact``, ``Stop``, ``SubagentStop``, ``Notification``.

Die Regeln kommen aus ``<Projekt>/.infliction/hooks.json`` und sind
**deklarativ** — keine Shell-Kommandos aus Repo-Konfigurationen ohne Opt-in.
Damit bleibt die Sandbox erhalten: ein bösartiges Projekt kann sich nicht
selbst freischalten. Nötig sind beide Bedingungen:

* ``allow_commands: true`` im Projekt-Hook-File, und
* ``INFLECTION_ALLOW_HOOK_COMMANDS=1`` oder ``allow_hook_commands: true`` in
  ``~/.infliction/settings.json`` (bzw. ``INFLECTION_USER_CONFIG``).

Beispiel (``.infliction/hooks.json``)::

    {
      "version": 1,
      "allow_commands": false,
      "hooks": {
        "PreToolUse": [
          {"matcher": "write_file", "deny_paths": ["secrets/"],
           "reason": " secretdir ist schreibgeschuetzt"}
        ],
        "PostToolUse": [
          {"matcher": "run_tests", "require_ok": true,
           "reason": "Tests muessen bestehen"}
        ]
      }
    }
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HOOK_EVENTS = (
    "SessionStart", "PreToolUse", "PostToolUse", "PreCompact",
    "SubagentStop", "Stop", "Notification",
)
CONFIG_REL = Path(".infliction") / "hooks.json"
USER_CONFIG_REL = Path(".infliction") / "settings.json"
MAX_RULES = 200
MAX_COMMAND_CHARS = 4000
_META_CHARS = (";", "|", "&", ">", "<", "`", "$(", "\r", "\n")


def _instance_allows_commands() -> bool:
    """Nur die lokale Installation darf Hook-Kommandos freischalten.

    Ein Projekt kann sein eigenes `hooks.json` beliebig schreiben; deshalb
    zaehlt `allow_commands` dort allein nicht. Ohne diesen zweiten Schlussel
    bleiben Hook-Kommandos wirkungslos.
    """
    env = os.environ.get("INFLECTION_ALLOW_HOOK_COMMANDS", "").strip().casefold()
    if env in {"1", "true", "yes", "on"}:
        return True
    override = os.environ.get("INFLECTION_USER_CONFIG", "").strip()
    path = Path(override).expanduser() if override else Path.home() / USER_CONFIG_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("allow_hook_commands", False))


def _split_hook_command(command: Any) -> list[str] | None:
    """Argv aus einer Hook-Regel bauen, ohne Shell-Metazeichen zuzulassen."""
    if isinstance(command, (list, tuple)):
        # Auch explizites argv muss meta-frei sein: ein angegebener
        # Interpreter (cmd.exe /c, sh -c) wuerde '&', '|' usw. selbst
        # interpretieren, obwohl subprocess.run shell=False verwendet.
        parts = [str(part) for part in command]
        if not parts or any(
            any(mark in part for mark in _META_CHARS) for part in parts
        ):
            return None
        return [part.strip("\"'") for part in parts if part.strip("\"'")]
    if not isinstance(command, str):
        # Zahlen/Booleans/Dicts sind keine gueltigen Kommandos und duerfen
        # weder iteriert noch in subprocess.run hineingereicht werden.
        return None
    text = str(command)[:MAX_COMMAND_CHARS]
    if any(mark in text for mark in _META_CHARS):
        return None
    try:
        # Unter Windows wuerde POSIX-shlex `C:\\tools\\x.exe` verstümmeln.
        parts = shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return None
    return [part.strip("\"'") for part in parts if part.strip("\"'")]


@dataclass
class HookResult:
    allowed: bool = True
    reason: str = ""
    context: str = ""
    commands: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return not self.allowed


class HookManager:
    """Laedt Hook-Regeln aus dem Projekt und wendet sie deterministisch an."""

    def __init__(self, ws_root: Path | str | None = None) -> None:
        self.ws_root = Path(ws_root) if ws_root else None
        self.rules: dict[str, list[dict[str, Any]]] = {event: [] for event in HOOK_EVENTS}
        self.allow_commands = False
        self.errors: list[str] = []
        self.reload()

    # ------------------------------------------------------------------ config
    def config_path(self) -> Path | None:
        if self.ws_root is None:
            return None
        return self.ws_root / CONFIG_REL

    def reload(self) -> None:
        self.rules = {event: [] for event in HOOK_EVENTS}
        self.allow_commands = False
        self.errors = []
        path = self.config_path()
        if path is None or not path.is_file():
            return
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError) as exc:
            self.errors.append(f"{CONFIG_REL.as_posix()}: {type(exc).__name__}: {exc}")
            return
        if not isinstance(data, dict):
            self.errors.append(f"{CONFIG_REL.as_posix()}: kein JSON-Objekt")
            return
        self.allow_commands = (
            bool(data.get("allow_commands", False)) and _instance_allows_commands()
        )
        hooks = data.get("hooks")
        if not isinstance(hooks, dict):
            return
        for event, entries in hooks.items():
            if event not in self.rules or not isinstance(entries, list):
                continue
            for entry in entries[:MAX_RULES]:
                if isinstance(entry, dict):
                    self.rules[event].append(entry)

    # ------------------------------------------------------------------ matcher
    @staticmethod
    def _matches(rule: dict[str, Any], tool: str, args: dict[str, Any]) -> bool:
        matcher = str(rule.get("matcher") or rule.get("tool") or "*").strip()
        if matcher in {"", "*", "all"}:
            matched = True
        elif matcher.startswith("regex:"):
            import re
            try:
                matched = bool(re.search(matcher[6:], tool, flags=re.IGNORECASE))
            except re.error:
                matched = False
        else:
            matched = matcher.casefold() == tool.casefold()
        if not matched:
            return False
        deny_paths = rule.get("deny_paths") or rule.get("path_deny") or []
        if isinstance(deny_paths, str):
            deny_paths = [deny_paths]
        if deny_paths:
            # Werkzeugnamen unterscheiden sich: write_file nutzt `path`,
            # rename_path `src`/`dst`, Plattform-Tools schreiben nach `output`.
            candidates = [
                str(args.get(key) or "").replace("\\", "/")
                for key in ("path", "file", "src", "dst", "source", "target", "output")
            ]
            targets = " | ".join(item for item in candidates if item).casefold()
            for raw in deny_paths:
                needle = str(raw).replace("\\", "/").strip("/").casefold()
                if needle and needle in targets:
                    return True
            return False
        return True

    def _context_injection(self, event: str, tool: str = "") -> str:
        chunks: list[str] = []
        for rule in self.rules.get(event, []):
            inject = rule.get("inject_context") or rule.get("context")
            if inject and (not tool or self._matches(rule, tool, {})):
                chunks.append(str(inject)[:4000])
        return "\n".join(chunks)

    # ------------------------------------------------------------------ events
    def session_start(self) -> HookResult:
        result = HookResult(context=self._context_injection("SessionStart"))
        self._collect_commands("SessionStart", {}, result)
        return result

    def pre_tool_use(self, tool: str, args: dict[str, Any]) -> HookResult:
        result = HookResult(context=self._context_injection("PreToolUse", tool))
        for rule in self.rules.get("PreToolUse", []):
            if not self._matches(rule, tool, args):
                continue
            reason = str(rule.get("reason") or "Hook blockt dieses Werkzeug.")[:1000]
            path_rule = bool(rule.get("deny_paths") or rule.get("path_deny"))
            if (rule.get("deny") is True or rule.get("allow") is False or path_rule):
                result.allowed = False
                result.reason = reason
            warn = rule.get("warn")
            if warn:
                result.context += ("\n" if result.context else "") + str(warn)[:2000]
        self._collect_commands("PreToolUse", {"tool": tool, **args}, result)
        return result

    def post_tool_use(
        self, tool: str, args: dict[str, Any], ok: bool, output: str,
    ) -> HookResult:
        result = HookResult(context=self._context_injection("PostToolUse", tool))
        for rule in self.rules.get("PostToolUse", []):
            if not self._matches(rule, tool, args):
                continue
            reason = str(rule.get("reason") or "Hook-Bedingung nicht erfüllt.")[:1000]
            if rule.get("require_ok") is True and not ok:
                result.allowed = False
                result.reason = reason
            patterns = rule.get("require_output") or []
            if isinstance(patterns, str):
                patterns = [patterns]
            for pattern in patterns:
                needle = str(pattern)
                if needle and needle.casefold() not in str(output).casefold():
                    result.allowed = False
                    result.reason = reason
                    break
        self._collect_commands(
            "PostToolUse", {"tool": tool, "ok": ok, "output": str(output)[:2000]}, result,
        )
        return result

    def pre_compact(self, reason: str = "") -> HookResult:
        result = HookResult(context=self._context_injection("PreCompact"))
        self._collect_commands("PreCompact", {"reason": reason[:2000]}, result)
        return result

    def stop(self, reason: str = "") -> HookResult:
        result = HookResult(context=self._context_injection("Stop"))
        self._collect_commands("Stop", {"reason": reason}, result)
        return result

    def subagent_stop(self, role: str = "", summary: str = "") -> HookResult:
        result = HookResult(context=self._context_injection("SubagentStop"))
        self._collect_commands(
            "SubagentStop", {"role": role, "summary": summary[:2000]}, result,
        )
        return result

    def notify(self, message: str) -> HookResult:
        result = HookResult(context=self._context_injection("Notification"))
        self._collect_commands("Notification", {"message": message[:2000]}, result)
        return result

    # ------------------------------------------------------------------ commands
    def _collect_commands(
        self, event: str, payload: dict[str, Any], result: HookResult,
    ) -> None:
        if not self.allow_commands:
            return
        for rule in self.rules.get(event, []):
            command = rule.get("command")
            if not command:
                continue
            argv = _split_hook_command(command)
            if not argv:
                continue
            result.commands.append(json.dumps({
                "argv": argv,
                "payload": {k: v for k, v in payload.items()
                            if k in {"tool", "ok", "role", "reason",
                                     "path", "file", "src", "dst",
                                     "source", "target"}},
            }, ensure_ascii=False))

    def run_commands(self, result: HookResult, timeout: float = 10.0) -> list[str]:
        """Fuehrt freigegebene Hook-Kommandos aus (nur mit allow_commands)."""
        outputs: list[str] = []
        if not self.allow_commands:
            return outputs
        for encoded in result.commands:
            try:
                spec = json.loads(encoded)
                argv = spec.get("argv") or []
                if not argv or not isinstance(argv, list):
                    continue
                completed = subprocess.run(
                    [str(a) for a in argv],
                    capture_output=True, text=True, timeout=timeout,
                    encoding="utf-8", errors="replace",
                    cwd=str(self.ws_root) if self.ws_root else None,
                    env={k: v for k, v in os.environ.items()
                         if k in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE"}},
                )
                outputs.append((completed.stdout or completed.stderr or "").strip()[:2000])
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                outputs.append(f"Hook-Kommando fehlgeschlagen: {type(exc).__name__}: {exc}")
        return outputs


def load_hooks(ws_root: Path | str | None) -> HookManager:
    return HookManager(ws_root)
