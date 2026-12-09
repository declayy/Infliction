"""Workspace-local solution records bound to successful tests and file hashes."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

HISTORY_REL = Path(".infliction") / "solution-history.json"
_MAX_RECORDS = 500
_MAX_JSON_BYTES = 32 * 1024 * 1024
_MAX_FILE_BYTES = 20 * 1024 * 1024
_MAX_TOTAL_FILE_BYTES = 64 * 1024 * 1024
_MAX_TEXT = 8000
_ID_RE = re.compile(r"^SOL-\d{8}-[0-9A-F]{8}$")
_LOCK = threading.RLock()


def _path(root: Path | str) -> tuple[Path, Path]:
    base = Path(root).expanduser().resolve()
    target = base / HISTORY_REL
    if not target.parent.resolve().is_relative_to(base):
        raise ValueError("Solution-History-Pfad verlässt den Workspace.")
    if target.exists() and not target.resolve().is_relative_to(base):
        raise ValueError("Solution-History-Datei verlässt den Workspace.")
    return base, target


def _required(value: object, field: str, limit: int = _MAX_TEXT) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} darf nicht leer sein.")
    if len(text) > limit:
        raise ValueError(f"{field} überschreitet das Limit von {limit} Zeichen.")
    return text


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 1, "records": []}
    if path.stat().st_size > _MAX_JSON_BYTES:
        raise ValueError("Solution-History überschreitet das Dateigrößenlimit.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Solution-History ist ungültig: {exc}") from exc
    if (not isinstance(data, dict) or data.get("schema_version") != 1
            or not isinstance(data.get("records"), list)):
        raise ValueError("Solution-History hat ein unbekanntes Format.")
    if len(data["records"]) > _MAX_RECORDS:
        raise ValueError("Solution-History enthält zu viele Einträge.")
    return data


def _write(path: Path, data: dict[str, Any], root: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.parent.resolve().is_relative_to(root):
        raise ValueError("Solution-History-Pfad verlässt den Workspace.")
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > _MAX_JSON_BYTES:
        raise ValueError("Solution-History überschreitet das Dateigrößenlimit.")
    fd, temporary = tempfile.mkstemp(prefix=".solution-history.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _test_evidence(events: list[dict[str, Any]], run_id: str) -> dict[str, str]:
    completed = [event for event in events if
                 str(event.get("run_id") or "") == run_id
                 and str(event.get("event") or "").casefold() == "tool_finished"
                 and str(event.get("tool_name") or "").casefold() == "run_tests"
                 and event.get("ok") is True
                 and str(event.get("status") or "").casefold() == "completed"
                 and "tests bestanden" in str(event.get("output_preview") or "").casefold()]
    if not completed:
        raise ValueError("Es gibt keinen erfolgreichen run_tests-Aufruf mit dem Beleg 'TESTS BESTANDEN' in diesem Run.")
    result = completed[-1]
    step_id = str(result.get("step_id") or "")
    start = next((event for event in reversed(events) if
                  str(event.get("run_id") or "") == run_id
                  and str(event.get("event") or "").casefold() == "tool_started"
                  and str(event.get("tool_name") or "").casefold() == "run_tests"
                  and str(event.get("step_id") or "") == step_id), {})
    return {
        "tool": "run_tests",
        "step_id": step_id,
        "arguments": str(start.get("arguments") or "")[:2000],
        "output": str(result.get("output_preview") or "")[:1200],
        "created_at": str(result.get("created_at") or ""),
    }


def _file_hashes(root: Path, refs: object) -> dict[str, str]:
    if not isinstance(refs, list) or not refs:
        raise ValueError("Mindestens eine geänderte Datei muss für die Lösung angegeben werden.")
    if len(refs) > 100:
        raise ValueError("Pro Lösung sind höchstens 100 Datei-Referenzen erlaubt.")
    hashes: dict[str, str] = {}
    total = 0
    for raw in refs:
        rel = str(raw or "").strip()
        if not rel or Path(rel).is_absolute():
            raise ValueError("Datei-Referenzen müssen relative Workspace-Pfade sein.")
        base = root.resolve()
        target = (base / rel).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"Datei-Referenz verlässt den Workspace: {rel}")
        if not target.is_file():
            raise ValueError(f"Datei-Referenz ist keine vorhandene Datei: {rel}")
        size = target.stat().st_size
        if size > _MAX_FILE_BYTES or total + size > _MAX_TOTAL_FILE_BYTES:
            raise ValueError("Datei-Referenzen überschreiten das Größenlimit.")
        total += size
        canonical = target.relative_to(base).as_posix()
        hashes[canonical] = hashlib.sha256(target.read_bytes()).hexdigest()
    return hashes


def record_solution(
    root: Path | str, events: list[dict[str, Any]], *, run_id: str, title: str,
    summary: str, valid_for: str, file_refs: object,
) -> dict[str, Any]:
    selected_run = _required(run_id, "run_id", 100)
    evidence = _test_evidence(events, selected_run)
    heading = _required(title, "title", 300)
    detail = _required(summary, "summary")
    conditions = _required(valid_for, "valid_for", 4000)
    base, path = _path(root)
    hashes = _file_hashes(base, file_refs)
    record = {
        "id": f"SOL-{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}",
        "title": heading,
        "summary": detail,
        "valid_for": conditions,
        "run_id": selected_run,
        "task_id": next((str(event.get("task_id") or "") for event in events
                         if event.get("run_id") == selected_run and event.get("step_id") == evidence["step_id"]), ""),
        "test_evidence": evidence,
        "file_hashes": hashes,
        "recorded_at": time.time(),
    }
    with _LOCK:
        data = _read(path)
        data["records"] = [record, *data["records"]]
        data["records"] = data["records"][:_MAX_RECORDS]
        _write(path, data, base)
    return record


def _freshness(root: Path, hashes: object) -> str:
    if not isinstance(hashes, dict) or not hashes:
        return "stale"
    base = root.resolve()
    for rel, expected in hashes.items():
        target = (base / str(rel)).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return "stale"
        try:
            if hashlib.sha256(target.read_bytes()).hexdigest() != str(expected):
                return "stale"
        except OSError:
            return "stale"
    return "current"


def list_solutions(root: Path | str, *, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
    base, path = _path(root)
    try:
        cap = max(1, min(int(limit), 200))
    except (TypeError, ValueError, OverflowError):
        cap = 50
    needle = str(query or "").strip().casefold()
    with _LOCK:
        records = _read(path)["records"]
    rows = []
    for row in records:
        if not isinstance(row, dict):
            continue
        if needle and needle not in json.dumps(row, ensure_ascii=False, default=str).casefold():
            continue
        item = dict(row)
        item["freshness"] = _freshness(base, item.get("file_hashes"))
        rows.append(item)
        if len(rows) >= cap:
            break
    return rows


def get_solution(root: Path | str, record_id: str) -> dict[str, Any] | None:
    identifier = str(record_id or "").strip().upper()
    if not _ID_RE.fullmatch(identifier):
        return None
    base, path = _path(root)
    with _LOCK:
        records = _read(path)["records"]
    row = next((item for item in records if isinstance(item, dict)
                and item.get("id") == identifier), None)
    if row is None:
        return None
    result = dict(row)
    result["freshness"] = _freshness(base, result.get("file_hashes"))
    return result
