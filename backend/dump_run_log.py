"""Nur-Lese-Helper fuer das verschluesselte Detailprotokoll von Infliction.

Wird verwendet, wenn ein Nutzer ein Fehlverhalten meldet: Damit laesst sich
der echte Ablauf (Gedanken, Pruefungen, Entscheidungen, Werkzeugaufrufe)
nachvollziehen, ohne den Projektzustand zu veraendern.

Beispiele:
    python dump_run_log.py --projects
    python dump_run_log.py --project d7a3cc7f4215 --limit 200
    python dump_run_log.py --project d7a3cc7f4215 --category entscheidung
    python dump_run_log.py --project d7a3cc7f4215 --run <run_id> --full
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Diagnoseausgabe darf niemals an einem Zeichen scheitern, das die Windows-
# Konole nicht darstellen kann (sonst bricht der Log-Aufruf mitten ab).
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from crypto import LockedError, Vault  # noqa: E402
from projects import ProjectStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Infliction Run-Log (read-only)")
    parser.add_argument("--projects", action="store_true", help="Projektliste anzeigen")
    parser.add_argument("--project", help="12-stellige Projekt-ID")
    parser.add_argument("--run", help="Nur Eintraege dieser Run-ID")
    parser.add_argument("--category", help="Nur Eintraege dieser Kategorie")
    parser.add_argument("--limit", type=int, default=200, help="Letzte N Eintraege (default 200)")
    parser.add_argument("--full", action="store_true", help="Texte nicht kuerzen")
    args = parser.parse_args()

    try:
        # Kein mkdir, keine Legacy-Migration: ein Diagnoseaufruf darf den
        # Projektzustand nicht verändern.
        store = ProjectStore(Vault(), read_only=True)
    except LockedError as error:
        print(f"Vault gesperrt: {error}", file=sys.stderr)
        return 2

    if args.projects:
        rows = store.list()
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    if not args.project:
        parser.error("--project oder --projects ist erforderlich")

    events = store.get_run_events(args.project, args.run)
    if args.category:
        events = [event for event in events
                  if str(event.get("category") or "") == args.category]
    events = events[-max(1, args.limit):]
    width = None if args.full else 500
    for event in events:
        if width and isinstance(event.get("text"), str) and len(event["text"]) > width:
            event = {**event, "text": event["text"][:width] + " …"}
        print(json.dumps(event, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
