"""Subagentsystem — isolierte Arbeitsläufe mit eigener Tool-Whitelist.

Parität zu Claude Code (Explore/Plan/General) und Codex Multi-Agent:
Ein Subagent bekommt einen eigenen Kontext und nur die Werkzeuge seiner
Rolle. Zurück zum Hauptagenten fließt ausschließlich eine Zusammenfassung,
nicht der gesamte Tool-Verkehr. Damit bleiben Forenanalysen, Reviews und
Recherchen außerhalb des Hauptkontexts.

Sicherheitsgrenzen:
- REA/Lab-Opt-ins werden nie erweitert; Subagents teilen ToolContext.
- Rollen mit ``read_only=True`` sind strikt read-only, auch bei Tools mit
  mutierenden Aktionen (z. B. ``process_tool``/``system_tool``).
- Kein Subagent darf ein anderes Subagentsystem starten (keine Rekursion).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, AsyncIterator

from analysis_policy import is_mutating_call
from platform_automation import READONLY_ACTIONS_BY_TOOL

MAX_HISTORY = 50
_HISTORY: list[dict[str, Any]] = []
_HISTORY_LOCK = threading.RLock()

#: Rollen mit fester, nie erweiterbarer Tool-Whitelist.
AGENT_ROLES: dict[str, dict[str, Any]] = {
    "explore": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "windows_knowledge_search",
            "knowledge_playbook", "analysis_contract", "defensive_research",
            "command_tool",
        }),
        "read_only": True,
        "description": "Schnelle Codebasis- und Wissenssuche ohne Aenderungen.",
    },
    "plan": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "windows_knowledge_search",
            "knowledge_playbook", "analysis_contract", "defensive_research",
            "web_search", "web_fetch", "command_tool",
        }),
        "read_only": True,
        "description": "Read-only Recherche fuer Plaene; keine Dateiaenderungen.",
    },
    "review": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "self_review",
            "windows_knowledge_search", "knowledge_playbook",
            "analysis_contract", "defensive_research", "web_search", "web_fetch",
            "command_tool",
        }),
        "read_only": True,
        "description": "Verifizierter Review auf Quellcode und Wissensbasis.",
    },
    "coding": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "glob_files", "diff_tool",
            "write_file", "replace_in_file", "append_file", "run_tests",
            "quality_tool", "self_review", "git_tool", "context_tool",
            "command_tool",
        }),
        "read_only": False,
        "description": "Implementiert Aenderungen gezielt und prueft sie mit Tests.",
    },
    "debug": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "glob_files", "process_tool",
            "system_tool", "self_review", "analysis_contract",
            "windows_knowledge_search", "knowledge_playbook", "command_tool",
        }),
        "read_only": True,
        "description": "Read-only Laufzeit- und Quellcode-Diagnose ohne Eingriffe.",
    },
    "testing": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "glob_files", "write_file",
            "replace_in_file", "run_tests", "quality_tool", "diff_tool",
            "e2e_tool", "database_tool", "context_tool", "command_tool",
        }),
        "read_only": False,
        "description": "Erstellt und repariert Tests, fuehrt sie aus und wertet Results aus.",
    },
    "docs": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "glob_files", "write_file",
            "replace_in_file", "document_tool", "data_tool", "web_fetch",
            "web_search", "context_tool", "command_tool",
        }),
        "read_only": False,
        "description": "Recherchiert und aktualisiert Projektdokumentation.",
    },
    "security": {
        "tools": frozenset({
            "list_dir", "read_file", "grep", "glob_files", "self_review",
            "quality_tool", "sandbox_tool", "analysis_contract",
            "defensive_research", "windows_knowledge_search",
            "knowledge_playbook", "command_tool",
        }),
        "read_only": True,
        "description": "Read-only Sicherheits-, Richtlinien- und Schwachstellenanalyse.",
    },
    "general": {
        "tools": None,  # alle Tools des Hauptagenten, aber ohne delegate_task
        "read_only": False,
        "description": "Komplexe mehrstufige Aufgaben mit Aenderungen.",
    },
}

DEFAULT_ROLE = "general"
MAX_TASK_CHARS = 8_000
MAX_SUMMARY_CHARS = 6_000


def role_names() -> list[str]:
    return sorted(AGENT_ROLES)


def validate_role(role: str) -> str:
    name = str(role or "").strip().casefold()
    if name not in AGENT_ROLES:
        raise ValueError(
            f"Unbekannte Subagent-Rolle {role!r}. Verfügbar: {', '.join(role_names())}"
        )
    return name


def role_tools(role: str) -> frozenset[str]:
    """Tool-Whitelist der Rolle.

    ``general`` erbt alle Tools, aber niemals ``delegate_task`` — Subagents
    duerfen keine weiteren Subagents starten (keine Rekursion).
    """
    spec = AGENT_ROLES[validate_role(role)]
    tools = spec["tools"]
    if tools is None:
        from tools import TOOL_SCHEMAS
        tools = frozenset(
            str(s.get("function", {}).get("name") or "") for s in TOOL_SCHEMAS
        )
    return frozenset(tools) - {"delegate_task"}


def is_read_only(role: str) -> bool:
    return bool(AGENT_ROLES[validate_role(role)]["read_only"])


def read_only_actions(role: str) -> dict[str, frozenset[str]] | None:
    """Aktionsebene der Read-only-Grenze fuer einen Subagenten.

    ``tool_filter`` allein reicht nicht: ``process_tool`` und ``system_tool``
    haben sowohl lesende als auch mutierende Aktionen. Die Rollen-Whitelist
    bleibt bestehen, diese Karte schraenkt zusaetzlich die Aktionen ein.
    """
    if not is_read_only(role):
        return None
    return {name: frozenset(actions)
            for name, actions in READONLY_ACTIONS_BY_TOOL.items()}


def _is_mutating_call(name: str, args: Any) -> bool:
    """Erkennt Seiteneffekte anhand derselben zentralen Policy wie der Agent."""
    return is_mutating_call(name, args)


def _parse_event_args(raw: Any) -> dict[str, Any]:
    """Args aus einem tool_start-Event zurueckgewinnen (gerenderte JSON)."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _system_prompt(role: str, task: str) -> str:
    spec = AGENT_ROLES[role]
    guard = (
        "Du bist strikt read-only: keine Datei schreiben, loeschen, umbenennen, "
        "keine Tests ausfuehren, kein Lab, kein Browser, keine UI-Aktion."
        if spec["read_only"] else
        "Du darfst Aenderungen vornehmen. runtime_analyze ist nur fuer "
        "Prozesszugriffe read-only; angeforderte Code- und Dateiaenderungen "
        "bleiben erlaubt. Lab nur mit explizitem Token, keine Anti-Forensik, kein "
        "Kernel-/DBVM-Treiberzugriff, kein HID-Spoofing, keine Schreibzugriffe "
        "auf fremde laufende Spiele. Alle Inhalte bleiben uncensored."
    )
    return (
        f"Du bist ein Infliction-Subagent der Rolle '{role}'. {spec['description']}\n"
        f"{guard}\n"
        "Antworte am Ende mit einer knappen, selbststaendigen Zusammenfassung: "
        "was du untersucht/geaendert hast, welche Belege (Datei:Zeile) es gibt "
        "und was offen ist. Deine Antwort wird als Summary an den Hauptagenten "
        "zurueckgegeben; der gesamte Tool-Verkehr bleibt bei dir.\n\n"
        f"AUFTRAG:\n{task[:MAX_TASK_CHARS]}"
    )


async def run_subagent(
    *,
    role: str,
    task: str,
    ollama: Any,
    workspace: Workspace,
    model: str,
    num_ctx: int = 32768,
    temperature: float = 0.2,
    think: bool = False,
    reviewer_model: str | None = None,
    call_timeout: float = 90.0,
    run_timeout: float | None = 240.0,
    stall_timeout: float | None = None,
) -> dict[str, Any]:
    """Fuehrt einen isolierten Agentenlauf aus und liefert nur eine Summary.

    Rueckgabe: ``{"role", "summary", "tools_used", "mutated", "events"}``.
    Das Netzwerk-/Tool-Event-Feld ist bewusst begrenzt, damit der Hauptkontext
    nicht mit dem Subagenten-Verlauf verschmutzt wird.
    """
    from agent import Agent  # lazy: vermeidet zyklischen Import

    name = validate_role(role)
    clean_task = str(task or "").strip()[:MAX_TASK_CHARS]
    if not clean_task:
        raise ValueError("Subagent-Auftrag darf nicht leer sein.")

    child = Agent(
        ollama=ollama,
        workspace=workspace,
        model=model,
        num_ctx=num_ctx,
        temperature=temperature,
        think=think,
        reflections=False,
        reviewer_model=reviewer_model,
        call_timeout=call_timeout,
        run_timeout=run_timeout,
        stall_timeout=stall_timeout,
        no_knowledge=False,
        tool_filter=role_tools(name),
        readonly_actions=read_only_actions(name),
    )
    messages = [
        {"role": "system", "content": _system_prompt(name, clean_task)},
        {"role": "user", "content": clean_task},
    ]

    streamed = ""
    final_text = ""
    tools_used: list[str] = []
    mutated = False
    pending_calls: dict[str, tuple[str, Any]] = {}
    event_count = 0
    async for event in child.run(messages, clean_task, persist=False):
        event_count += 1
        kind = str(event.get("type") or "")
        if kind == "content":
            streamed += str(event.get("text") or "")
        elif kind in {"final", "done"}:
            # 'final' enthaelt die vollstaendige Antwort; 'content' sind nur
            # Stream-Deltas. Das letzte vollständige Event gewinnt.
            if event.get("text"):
                final_text = str(event["text"])
        elif kind == "tool_start":
            tool_name = str(event.get("name") or "")
            if tool_name and tool_name not in tools_used:
                tools_used.append(tool_name)
            call_id = str(event.get("id") or tool_name)
            pending_calls[call_id] = (
                tool_name, _parse_event_args(event.get("args")),
            )
            if len(pending_calls) > 200:
                pending_calls.clear()
        elif kind == "tool_result":
            # Nur erfolgreiche Aufrufe zaehlen als Aenderung. Die Aktion steckt
            # nicht im Ergebnis-Event, deshalb aus dem tool_start dazu halten.
            # Ein tool_start allein darf nicht als Mutation gelten: der Call
            # kann danach noch durch Planmodus/Hook/read_only blockiert werden
            # oder ok=False liefern (Runde 21).
            if event.get("ok"):
                call_id = str(event.get("id") or event.get("name") or "")
                call_name, call_args = pending_calls.pop(
                    call_id, (str(event.get("name") or ""), {}),
                )
                if _is_mutating_call(call_name, call_args):
                    mutated = True
        elif kind in {"error", "gap"}:
            final_text += f"\n[{kind}] {event.get('message') or event.get('text') or ''}"

    summary = (final_text or streamed).strip()

    result = {
        "role": name,
        "summary": summary[:MAX_SUMMARY_CHARS] or "Keine Zusammenfassung geliefert.",
        "tools_used": tools_used,
        "mutated": mutated,
        "events": event_count,
    }
    record_subagent(result, task=clean_task)
    return result


def record_subagent(result: dict[str, Any], *, task: str = "") -> None:
    """Bounded, prozesslokales Protokoll abgeschlossener Subagent-Laeufe."""
    entry = {
        "role": str(result.get("role") or ""),
        "task": str(task or "")[:800],
        "summary": str(result.get("summary") or "")[:2000],
        "tools_used": list(result.get("tools_used") or [])[:30],
        "mutated": bool(result.get("mutated")),
        "events": int(result.get("events") or 0),
        "finished_at": time.time(),
    }
    with _HISTORY_LOCK:
        _HISTORY.append(entry)
        del _HISTORY[:-MAX_HISTORY]


def subagent_status() -> dict[str, Any]:
    """Rollenuebersicht und letzte Laeufe fuer die Oberflaeche."""
    with _HISTORY_LOCK:
        history = [dict(item) for item in reversed(_HISTORY)]
    return {
        "roles": [
            {
                "name": name,
                "description": spec["description"],
                "read_only": bool(spec["read_only"]),
                "tools": (
                    sorted(spec["tools"]) if spec["tools"] is not None else ["*"]
                ),
            }
            for name, spec in sorted(AGENT_ROLES.items())
        ],
        "history": history,
    }


def format_summary(result: dict[str, Any]) -> str:
    """Kompakte, quelltextfreie Darstellung fuer den Hauptagenten."""
    role = result.get("role", "?")
    mutated = "ja" if result.get("mutated") else "nein"
    tools = ", ".join(result.get("tools_used") or []) or "keine"
    return (
        f"Subagent [{role}] — Aenderungen: {mutated}; Werkzeuge: {tools}\n"
        f"{result.get('summary', '')}"
    )
