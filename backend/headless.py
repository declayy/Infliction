"""Headless-Exec — nicht-interaktiver Agentenlauf fuer CI und Skripte.

Parität zu ``claude -p`` und ``codex exec``.Events werden als NDJSON auf
stdout (oder in ``--output``) geschrieben; der Exit-Code ist 0 bei einem
abgeschlossenen Lauf ohne Gap, 1 bei Fehler/Gap, 2 bei Argumentfehler.

Beispiel::

    python -m headless --message "Pruefe backend/tools.py" --project <id> \\
        --model qwythos-v2-q4km:latest --no-think
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))


class HeadlessArgumentError(ValueError):
    """Ungueltiger CLI-Argumentwert (Exit-Code 2 gemaess Modul-Dokumentation)."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="infliction-headless",
        description="Infliction Agent nicht-interaktiv ausfuehren (NDJSON-Events).",
    )
    parser.add_argument("--message", required=True, help="Auftrag an den Agenten.")
    project = parser.add_mutually_exclusive_group()
    project.add_argument("--project", help="Projekt-ID aus dem Infliction-Projektstore.")
    project.add_argument("--workspace", help="Projektordner direkt (ohne Projektstore).")
    from agent import DEFAULT_MODEL
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--num-ctx", type=int, default=32768)
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--output", help="NDJSON-Datei; sonst stdout.")
    think = parser.add_mutually_exclusive_group()
    think.add_argument("--think", action="store_true", default=False)
    think.add_argument("--no-think", action="store_true", default=False)
    parser.add_argument("--no-reflections", action="store_true")
    parser.add_argument("--plan-mode", action="store_true",
                        help="Nur Lese-/Planungswerkzeuge erlauben.")
    return parser


def _resolve_workspace(args: argparse.Namespace) -> tuple[Any, str | None, Any]:
    """Liefert (Workspace, project_id, project_store)."""
    from crypto import Vault
    from projects import ProjectStore
    from tools import Workspace

    if args.workspace:
        folder = Path(args.workspace).expanduser().resolve()
        if not folder.is_dir():
            # Sonst wirft Workspace() eine ToolError, die main() nicht
            # abfängt und die als Traceback statt Exit-Code 2 erscheint.
            raise HeadlessArgumentError(f"Workspace-Ordner fehlt: {folder!s}")
        return Workspace(str(folder)), None, None

    vault = Vault()
    store = ProjectStore(vault)
    pid = str(args.project or store.active or "")
    if not pid:
        raise ValueError("Kein Projekt angegeben und kein aktives Projekt vorhanden.")
    project = store.get(pid)
    if not project:
        raise ValueError(f"Projekt {pid!r} nicht gefunden.")
    folder = str(project.get("workspace") or "").strip()
    if not folder or not Path(folder).is_dir():
        raise ValueError(f"Projektordner fehlt: {folder!r}")
    return Workspace(folder), pid, store


async def run(args: argparse.Namespace, sink: TextIO) -> int:
    from agent import Agent
    from ollama_client import OllamaClient
    from plan_mode import PLAN_REGISTRY

    workspace, pid, store = _resolve_workspace(args)
    client = OllamaClient(timeout=max(120.0, float(args.timeout)))
    plan_state = None
    if args.plan_mode:
        plan_state = PLAN_REGISTRY.activate(pid or "headless", workspace.root, args.message)

    agent = Agent(
        ollama=client,
        workspace=workspace,
        model=args.model,
        num_ctx=int(args.num_ctx),
        temperature=float(args.temperature),
        think=True if args.think else (False if args.no_think else None),
        reflections=not args.no_reflections,
        project_store=store,
        project_id=pid,
        run_timeout=float(args.timeout),
        plan_state=plan_state,
    )
    messages = [{"role": "user", "content": args.message}]
    gap_count = 0
    error_count = 0
    completed = False
    final_text = ""
    async for event in agent.run(messages, args.message, persist=False):
        sink.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        sink.flush()
        if event.get("type") == "gap":
            gap_count += int(event.get("gaps", 1) or 1)
        elif event.get("type") == "final":
            gap_count += int(event.get("gaps", 0) or 0)
            final_text = str(event.get("text") or "")
        elif event.get("type") == "error":
            error_count += 1
        if event.get("type") == "done":
            completed = True
            final_text = str(event.get("text") or final_text)
    has_final_answer = bool(final_text.strip()) and final_text.strip().casefold() != "(leere antwort)"
    return 0 if completed and gap_count == 0 and error_count == 0 and has_final_answer else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not str(args.message or "").strip():
        print("--message darf nicht leer sein.", file=sys.stderr)
        return 2
    sink: TextIO = sys.stdout
    handle = None
    try:
        if args.output:
            handle = Path(args.output).expanduser().open("w", encoding="utf-8")
            sink = handle
        return asyncio.run(run(args, sink))
    except HeadlessArgumentError as exc:
        print(f"Headless-Fehler: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"Headless-Fehler: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if handle is not None:
            handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
