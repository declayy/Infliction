"""Workspace-local Markdown architecture decision records."""
from __future__ import annotations

import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

DECISIONS_REL = Path(".infliction") / "decisions"
_ID_PATTERN = re.compile(r"^ADR-\d{8}-[0-9A-F]{8}$")
_ALLOWED_STATUSES = {"proposed", "accepted", "rejected", "deprecated", "superseded"}
_LOCK = threading.RLock()
_MAX_FIELD_CHARS = 12_000


def _directory(root: Path | str) -> Path:
    return Path(root) / DECISIONS_REL


def _record_path(root: Path | str, record_id: str) -> Path | None:
    identifier = str(record_id or "").strip().upper()
    if not _ID_PATTERN.fullmatch(identifier):
        return None
    return _directory(root) / f"{identifier}.md"


def _text(value: object, *, multiline: bool = True) -> str:
    result = str(value or "").strip()
    if not multiline:
        result = " ".join(result.split())
    return result[:_MAX_FIELD_CHARS]


def _write_new(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def create_decision_record(
    root: Path | str, *, title: str, context: str, decision: str,
    alternatives: str, rationale: str, consequences: str,
    status: str = "proposed", supersedes: str = "",
) -> tuple[bool, str, str | None]:
    fields = {
        "title": _text(title, multiline=False),
        "context": _text(context),
        "decision": _text(decision),
        "alternatives": _text(alternatives),
        "rationale": _text(rationale),
        "consequences": _text(consequences),
    }
    missing = [name for name, value in fields.items() if not value]
    if missing:
        return False, "ADR benötigt alle Abschnitte: " + ", ".join(missing) + ".", None
    state = str(status or "proposed").strip().casefold()
    if state not in _ALLOWED_STATUSES:
        return False, "Ungültiger ADR-Status. Erlaubt: " + ", ".join(sorted(_ALLOWED_STATUSES)), None
    predecessor = str(supersedes or "").strip().upper()
    if predecessor and get_decision_record(root, predecessor) is None:
        return False, f"supersedes verweist auf keinen vorhandenen ADR: {predecessor}.", None

    day = time.strftime("%Y%m%d")
    record_id = f"ADR-{day}-{uuid.uuid4().hex[:8].upper()}"
    created = time.strftime("%Y-%m-%d")
    content = (
        f"# {record_id}: {fields['title']}\n\n"
        f"Status: {state}\nDate: {created}\n"
        f"Supersedes: {predecessor or 'None'}\n\n"
        f"## Context\n\n{fields['context']}\n\n"
        f"## Decision\n\n{fields['decision']}\n\n"
        f"## Alternatives\n\n{fields['alternatives']}\n\n"
        f"## Rationale\n\n{fields['rationale']}\n\n"
        f"## Consequences\n\n{fields['consequences']}\n"
    )
    path = _record_path(root, record_id)
    assert path is not None
    try:
        with _LOCK:
            if path.exists():
                return False, "ADR-ID collision; please retry.", None
            _write_new(path, content)
    except OSError as exc:
        return False, f"ADR konnte nicht gespeichert werden: {type(exc).__name__}: {exc}", None
    return True, f"ADR {record_id} erstellt.", record_id


def get_decision_record(root: Path | str, record_id: str) -> str | None:
    path = _record_path(root, record_id)
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else None
    except OSError:
        return None


def list_decision_records(
    root: Path | str, *, query: str = "", limit: int = 30,
) -> list[dict[str, str]]:
    folder = _directory(root)
    if not folder.is_dir():
        return []
    try:
        cap = max(1, min(int(limit), 100))
    except (TypeError, ValueError, OverflowError):
        cap = 30
    needle = str(query or "").strip().casefold()
    rows = []
    try:
        paths = sorted(folder.glob("ADR-*.md"), key=lambda path: path.name, reverse=True)
        for path in paths:
            if not _ID_PATTERN.fullmatch(path.stem):
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue
            heading = re.search(r"^# (ADR-\d{8}-[0-9A-F]{8}): (.+)$", content, re.M)
            status = re.search(r"^Status: ([a-z]+)$", content, re.M)
            date = re.search(r"^Date: (\d{4}-\d{2}-\d{2})$", content, re.M)
            if not heading:
                continue
            if needle and needle not in content.casefold():
                continue
            rows.append({
                "id": heading.group(1),
                "title": heading.group(2),
                "status": status.group(1) if status else "unknown",
                "date": date.group(1) if date else "",
            })
            if len(rows) >= cap:
                break
    except OSError:
        return []
    return rows
