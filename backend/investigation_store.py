"""Dauerhafte Investigation-Notes fuer Infliction.

Die Notizen liegen als append-only JSONL unter ``backend/data/lab/notes.jsonl``
(Pfad ueber ``INFLICTION_LAB_NOTES`` uebersteuerbar).  Jede Zeile ist ein
vollstaendiges Objekt; beschaedigte Zeilen werden beim Laden gezaehlt und
uebersprungen, statt den gesamten Bestand zu verlieren.  Loeschvorgaenge
schreiben die Datei atomar neu.

Bindungen werden bewusst modulrelativ gespeichert (``game.exe+0x1A2B``), nicht
als nackte Adresse.  Eine Note ist eine Beobachtung mit Konfidenz, kein
``verified``-Fakt.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

MAX_TEXT = 8000
MAX_NOTES = 50_000
# `high` ohne mindestens zwei unabhaengige Beobachtungen ist eine Behauptung,
# kein Befund. Die Einstufung wird beim Schreiben nachgezogen, nicht beim Lesen.
MIN_OBSERVATIONS_FOR_HIGH = 2
MIN_OBSERVATIONS_FOR_MEDIUM = 1
DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "lab" / "notes.jsonl"


def _cap_confidence(confidence: str, observations: int) -> tuple[str, str]:
    """Begrenzt Konfidenz auf das, was die verlinkten Beobachtungen hergeben."""
    requested = confidence if confidence in {"low", "medium", "high"} else "low"
    count = max(0, int(observations))
    if requested == "high" and count < MIN_OBSERVATIONS_FOR_HIGH:
        return ("medium" if count >= MIN_OBSERVATIONS_FOR_MEDIUM else "low"), requested
    if requested == "medium" and count < MIN_OBSERVATIONS_FOR_MEDIUM:
        return "low", requested
    return requested, requested


def default_notes_path() -> Path:
    override = os.environ.get("INFLICTION_LAB_NOTES")
    return Path(override).expanduser() if override else DEFAULT_PATH


def _module_binding(value: str) -> dict[str, Any] | None:
    match = re.fullmatch(r"\s*([^+@\s]+)\s*\+\s*(0x[0-9a-fA-F]+|\d+)\s*", value or "")
    if not match:
        return None
    try:
        offset = int(match.group(2), 0)
    except ValueError:
        return None
    return {"module": match.group(1), "offset": offset}


class InvestigationStore:
    """Thread-sicherer, append-only Notes-Speicher."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else default_notes_path()
        self._lock = threading.RLock()
        self._cache: list[dict[str, Any]] | None = None
        self._corrupt = 0

    # ------------------------------------------------------------ internals
    def _ensure_parent(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load_locked(self, refresh: bool = False) -> list[dict[str, Any]]:
        if self._cache is not None and not refresh:
            return self._cache
        rows: list[dict[str, Any]] = []
        corrupt = 0
        if self.path.exists():
            try:
                text = self.path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    corrupt += 1
                    continue
                if isinstance(row, dict) and row.get("id") and row.get("text"):
                    rows.append(row)
                else:
                    corrupt += 1
        self._cache = rows
        self._corrupt = corrupt
        return rows

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        """Entfernt den geheimen Session-Token aus alten Datensaetzen."""
        copy = dict(row)
        copy.pop("session", None)  # historisch: enthielt den Lab-Token
        return copy

    @staticmethod
    def _partition(
        row: dict[str, Any], *, session_id: str = "", project: str = "",
        owner: str = "", include_unscoped: bool = False,
    ) -> bool:
        """Filtert strikt auf die Partition des authentifizierten Aufrufers.

        Ohne expliziten Scope werden keine Zeilen geliefert (Fail-Closed).
        Alte Zeilen ohne ``session_id`` gehoeren zu niemandem und werden
        grundsaetzlich ausgeblendet.
        """
        wanted_session = str(session_id or "").strip()
        wanted_owner = str(owner or "").strip()
        wanted_project = str(project or "").strip()
        if not (wanted_session or wanted_owner or wanted_project):
            return bool(include_unscoped)
        if not (str(row.get("session_id") or "").strip()
                or str(row.get("owner") or "").strip()):
            return False
        if wanted_session and str(row.get("session_id") or "") != wanted_session:
            return False
        if wanted_owner and str(row.get("owner") or "") != wanted_owner:
            return False
        if wanted_project and str(row.get("project") or "") != wanted_project:
            return False
        return True

    def _rewrite_locked(self, rows: Iterable[dict[str, Any]]) -> None:
        self._ensure_parent()
        payload = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
        )
        fd, temp_name = tempfile.mkstemp(prefix="notes-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.path)
        finally:
            if os.path.exists(temp_name):
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
        self._cache = list(rows)

    # ------------------------------------------------------------- writing
    def append(
        self, text: str, *, pid: int | None = None, process: str = "",
        target: str = "", binding: str = "", confidence: str = "low",
        tags: list[str] | None = None, source: str = "lab",
        session: str = "", extra: dict[str, Any] | None = None,
        session_id: str = "", project: str = "", owner: str = "",
        observations: int = 0,
    ) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise ValueError("Notiztext ist leer.")
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT]
        if confidence not in {"low", "medium", "high"}:
            raise ValueError("confidence muss low|medium|high sein.")
        effective_confidence, requested_confidence = _cap_confidence(confidence, observations)
        note = {
            "id": uuid.uuid4().hex[:16],
            "created_at": time.time(),
            "pid": int(pid) if pid is not None else None,
            "process": process[:260],
            "target": target[:260],
            "text": text,
            "confidence": effective_confidence,
            "requested_confidence": requested_confidence,
            "observations": max(0, int(observations)),
            "binding": binding[:260],
            "binding_parsed": _module_binding(binding),
            "tags": [str(tag)[:48] for tag in (tags or [])][:16],
            "source": source[:40],
            # Nur die oeffentliche Session-ID wird persistiert. `session` war
            # frueher der Token und wird bewusst nicht mehr geschrieben.
            "session_id": str(session_id or owner)[:40],
            "owner": str(owner or session_id)[:40],
            "project": project[:80],
        }
        if extra:
            note.update({str(key): value for key, value in extra.items() if str(key) not in note})
        with self._lock:
            rows = self._load_locked(refresh=True)
            if len(rows) >= MAX_NOTES:
                raise ValueError(f"Maximal {MAX_NOTES} Notizen im Speicher.")
            self._ensure_parent()
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(note, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            rows.append(note)
            self._cache = rows
            return self._public(note)

    # ------------------------------------------------------------- reading
    def list(
        self, *, pid: int | None = None, target: str = "", query: str = "",
        confidence: str = "", limit: int = 200, offset: int = 0,
        session_id: str = "", project: str = "", owner: str = "",
        include_unscoped: bool = False,
    ) -> list[dict[str, Any]]:
        needle = (query or "").casefold()
        wanted_target = (target or "").casefold()
        with self._lock:
            rows = self._load_locked(refresh=True)
            selected: list[dict[str, Any]] = []
            for row in rows:
                if not self._partition(
                    row, session_id=session_id, project=project, owner=owner,
                    include_unscoped=include_unscoped,
                ):
                    continue
                if pid is not None and row.get("pid") not in (None, pid):
                    continue
                if wanted_target and wanted_target not in (row.get("target") or "").casefold() \
                        and wanted_target not in (row.get("process") or "").casefold():
                    continue
                if confidence and row.get("confidence") != confidence:
                    continue
                if needle:
                    haystack = " ".join(str(row.get(key) or "") for key in
                                        ("text", "binding", "target", "process", "tags")).casefold()
                    if needle not in haystack:
                        continue
                selected.append(self._public(row))
        selected.sort(key=lambda row: row.get("created_at", 0), reverse=True)
        start = max(0, int(offset))
        return selected[start:start + max(1, min(int(limit), 1000))]

    def get(self, note_id: str, *, session_id: str = "", project: str = "",
            owner: str = "") -> dict[str, Any] | None:
        with self._lock:
            for row in self._load_locked(refresh=True):
                if row.get("id") == note_id and self._partition(
                    row, session_id=session_id, project=project, owner=owner,
                ):
                    return self._public(row)
        return None

    def stats(self, *, session_id: str = "", project: str = "",
              owner: str = "") -> dict[str, Any]:
        with self._lock:
            rows = [row for row in self._load_locked(refresh=True)
                    if self._partition(row, session_id=session_id,
                                       project=project, owner=owner)]
            targets = sorted({str(row.get("target") or row.get("process") or "?")
                              for row in rows})
            return {
                "path": str(self.path),
                "count": len(rows),
                "corrupt_lines_skipped": self._corrupt,
                "targets": targets[:80],
            }

    # ------------------------------------------------------------- deleting
    def delete(self, note_id: str, *, session_id: str = "", project: str = "",
               owner: str = "") -> bool:
        with self._lock:
            rows = self._load_locked(refresh=True)
            kept = [
                row for row in rows
                if not (row.get("id") == note_id and self._partition(
                    row, session_id=session_id, project=project, owner=owner,
                ))
            ]
            if len(kept) == len(rows):
                return False
            self._rewrite_locked(kept)
            return True

    def clear(self, *, pid: int | None = None, target: str = "",
              session_id: str = "", project: str = "", owner: str = "") -> int:
        wanted = (target or "").casefold()
        if not (session_id or project or owner):
            # Kein Scope = kein Recht, fremde Notizen zu loeschen.
            raise ValueError("clear erfordert eine Partition (session_id/project/owner).")
        with self._lock:
            rows = self._load_locked(refresh=True)
            kept: list[dict[str, Any]] = []
            removed = 0
            for row in rows:
                match_pid = pid is None or row.get("pid") == pid
                # Gleich wie list()/Memory-Filter:.target ist ein Suchbegriff,
                # kein exakter Vergleich. Sonst entfernt clear() weniger als
                # die vorherige Suche angezeigt hat.
                match_target = (
                    not wanted
                    or wanted in (row.get("target") or "").casefold()
                    or wanted in (row.get("process") or "").casefold()
                )
                if match_pid and match_target and self._partition(
                    row, session_id=session_id, project=project, owner=owner,
                ):
                    removed += 1
                else:
                    kept.append(row)
            if removed:
                self._rewrite_locked(kept)
            return removed

    # ------------------------------------------------------------- export
    def export_json(self, **filters: Any) -> str:
        rows = self.list(limit=1000, **filters)
        return json.dumps({
            "schema": "infliction.investigation.notes",
            "version": 2,
            "exported_at": time.time(),
            "count": len(rows),
            "notes": rows,
        }, ensure_ascii=False, indent=2, sort_keys=True)

    def export_markdown(self, **filters: Any) -> str:
        rows = self.list(limit=1000, **filters)
        lines = ["# Investigation Notes", "", f"Export: {len(rows)} Notizen", ""]
        for row in rows:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row.get("created_at", 0)))
            lines.append(f"## {row.get('target') or row.get('process') or 'target'} · {stamp}")
            lines.append("")
            lines.append(f"- Konfidenz: **{row.get('confidence', 'low')}**")
            if row.get("binding"):
                lines.append(f"- Bindung: `{row['binding']}`")
            if row.get("pid") is not None:
                lines.append(f"- PID: {row['pid']}")
            if row.get("tags"):
                lines.append("- Tags: " + ", ".join(row["tags"]))
            lines.append("")
            lines.append(str(row.get("text", "")))
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"
