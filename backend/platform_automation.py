"""Automatisierung, Steuerung und Qualitaet fuer Infliction.

Ergaenzt `platform_tools.py` um persistente Aufgabenwarteschlange, Scheduler,
Workflow-Engine, Plugin-Manager, Agentenprofile, Kostenbuchhaltung,
Qualitaetspruefungen und parallele Werkzeugausfuehrung.
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from platform_tools import (
    MAX_RESULT, STATE_DIR, WORKFLOW_SAFE_TOOLS, _err, _fail, _fmt_table,
    _load, _load_persistent_mapping, _load_persistent_records, _ok, _rel,
    _run, _save, _state_path,
)

PRIORITIES = {"low": 0, "normal": 1, "high": 2, "critical": 3}
TERMINAL_STATES = {"done", "cancelled", "failed", "superseded"}
_TASK_QUEUE_LOCK = threading.RLock()


@contextmanager
def _task_queue_file_lock(ws: Any, timeout: float = 30.0):
    lock_path = _state_path(ws, "tasks", create=True).with_name("tasks.json.lock")
    with lock_path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        deadline = time.monotonic() + max(0.1, float(timeout))
        acquired = False
        while not acquired:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Task-Queue-Sperre konnte nicht bezogen werden.")
                time.sleep(0.025)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

# Aktionen, die wirklich read-only sind. Die Namen allein reichen nicht:
# z. B. system_tool(env_set) und task_tool(add) wuerden Zustand aendern.
READONLY_ACTIONS_BY_TOOL = {
    # `process_tool(start/stop)` und `system_tool(env_set/env_unset)` aendern
    # Zustand und duerfen weder parallel noch von read-only-Rollen kommen.
    "process_tool": {"list", "ps", "monitor", "output", "log"},
    "system_tool": {"info", "sysinfo", "env_list", "env", "env_get", "get"},
    "task_tool": {"list", "get", "graph", "mermaid", "completion_metrics"},
    "context_tool": {"list", "packets", "load", "get", "import",
                     "decisions", "history"},
    "vector_tool": {"query", "search", "rag", "collections", "list",
                     "background_status"},
    "sandbox_tool": {"status", "audit", "events"},
    "model_tool": {"history", "quality", "structured", "validate"},
    "watch_tool": {"list", "sites", "history", "events"},
    # `format` kann mit apply=True schreiben, `coverage` legt Artefakte an;
    # diese Aktionen bleiben fuer read-only-Rollen gesperrt.
    "quality_tool": {"python_syntax", "syntax", "compile", "secrets",
                     "secret_scan", "lint", "security"},
}

#: Aktion, die ein Werkzeug ohne explizites `action` ausfuehrt. Ohne diese
#: Normalisierung wuerde eine weggelassene (und damit read-only-)Aktion als
#: unbekannte Aktion abgelehnt.
READONLY_ACTION_DEFAULTS = {
    "process_tool": "list",
    "system_tool": "info",
    "task_tool": "list",
    "context_tool": "list",
    # `vector_tool` ohne action ist mutierend (index) und bleibt daher bewusst
    # nicht in der Readonly-Whitelist; `model_tool` defaultet auf quality.
    "vector_tool": "index",
    "sandbox_tool": "status",
    "model_tool": "quality",
    "watch_tool": "list",
    "quality_tool": "lint",
}


def readonly_action(name: str, args: Any) -> str:
    """Normalisierte Aktion eines Werkzeugaufrufs fuer Read-only-Pruefungen."""
    raw = args.get("action", "") if isinstance(args, dict) else ""
    action = str(raw or "").strip().casefold()
    return action or READONLY_ACTION_DEFAULTS.get(name, "")


def _next_id(items: dict[str, Any], prefix: str) -> str:
    """Naeste freie ID - auch nach Loeschungen, ohne Endlosschleife."""
    used = set(items)
    number = 1
    while f"{prefix}{number:04d}" in used:
        number += 1
    return f"{prefix}{number:04d}"


def _next_task_ids(
    ws: Any, tasks: dict[str, Any], count: int = 1,
) -> tuple[list[str], int]:
    state = _load_persistent_mapping(ws, "task_id_sequence", "Task-ID-Sequenz")
    used_numbers = [
        int(match.group(1)) for task_id in tasks
        if (match := re.fullmatch(r"T(\d+)", str(task_id)))
    ]
    raw_next = state.get("next", 1)
    if type(raw_next) is not int:
        raise ValueError("Task-ID-Sequenz hat einen ungueltigen 'next'-Wert.")
    stored_next = raw_next
    if stored_next < 1:
        raise ValueError("Task-ID-Sequenz hat einen ungueltigen 'next'-Wert.")
    start = max(stored_next, max(used_numbers, default=0) + 1)
    amount = max(1, int(count or 1))
    ids = [f"T{number:04d}" for number in range(start, start + amount)]
    return ids, start + amount


def _validate_task_state_payload(tasks: Any, next_id: Any) -> None:
    if not isinstance(tasks, dict) or any(
        not isinstance(task_id, str) or not isinstance(task, dict)
        for task_id, task in tasks.items()
    ):
        raise ValueError("Transaktionsjournal enthaelt eine ungueltige Aufgabenqueue.")
    if type(next_id) is not int or next_id < 1:
        raise ValueError("Transaktionsjournal enthaelt eine ungueltige Task-ID-Sequenz.")
    used_numbers = [
        int(match.group(1)) for task_id in tasks
        if (match := re.fullmatch(r"T(\d+)", task_id))
    ]
    if used_numbers and next_id <= max(used_numbers):
        raise ValueError("Transaktionsjournal wuerde eine vorhandene Task-ID erneut vergeben.")


def _task_state_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _encoded_state_hash(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, indent=2, sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _existing_state_hash(ws: Any, name: str) -> str | None:
    path = _state_path(ws, name)
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _recover_task_state(ws: Any) -> bool:
    journal_path = _state_path(ws, "task_state_transaction")
    if not journal_path.exists():
        return False
    journal = _load_persistent_mapping(
        ws, "task_state_transaction", "Task-Status-Transaktion",
    )
    if set(journal) != {"version", "payload", "sha256"} or journal.get("version") != 1:
        raise ValueError("Task-Status-Transaktion hat ein unbekanntes Format; sie wurde erhalten.")
    payload = journal.get("payload")
    if not isinstance(payload, dict) or set(payload) != {
        "tasks", "next_id", "base_sha256",
    }:
        raise ValueError("Task-Status-Transaktion hat einen ungueltigen Nutzdatenbereich; sie wurde erhalten.")
    _validate_task_state_payload(payload.get("tasks"), payload.get("next_id"))
    base_hashes = payload.get("base_sha256")
    if not isinstance(base_hashes, dict) or set(base_hashes) != {
        "tasks", "task_id_sequence",
    } or any(
        value is not None and (
            not isinstance(value, str)
            or re.fullmatch(r"[0-9a-f]{64}", value) is None
        )
        for value in base_hashes.values()
    ):
        raise ValueError("Task-Status-Transaktion hat ungueltige Ausgangshashes; sie wurde erhalten.")
    if journal.get("sha256") != _task_state_payload_hash(payload):
        raise ValueError("Task-Status-Transaktion hat eine ungueltige SHA-256-Pruefsumme; sie wurde erhalten.")
    target_hashes = {
        "tasks": _encoded_state_hash(payload["tasks"]),
        "task_id_sequence": _encoded_state_hash({"next": payload["next_id"]}),
    }
    for name in ("tasks", "task_id_sequence"):
        current_hash = _existing_state_hash(ws, name)
        if current_hash not in {base_hashes[name], target_hashes[name]}:
            raise ValueError(
                f"Task-Statusdatei '{name}.json' wurde seit der unterbrochenen "
                "Transaktion veraendert; sie und das Journal wurden erhalten."
            )
    _save(ws, "task_id_sequence", {"next": payload["next_id"]})
    _save(ws, "tasks", payload["tasks"])
    journal_path.unlink(missing_ok=True)
    return True


def recover_persistent_task_state(ws: Any) -> bool:
    with _TASK_QUEUE_LOCK, _task_queue_file_lock(ws):
        return _recover_task_state(ws)


def _save_task_state(ws: Any, tasks: dict[str, Any], next_id: int) -> None:
    _validate_task_state_payload(tasks, next_id)
    payload = {
        "tasks": tasks,
        "next_id": next_id,
        "base_sha256": {
            "tasks": _existing_state_hash(ws, "tasks"),
            "task_id_sequence": _existing_state_hash(ws, "task_id_sequence"),
        },
    }
    journal = {
        "version": 1,
        "payload": payload,
        "sha256": _task_state_payload_hash(payload),
    }
    _save(ws, "task_state_transaction", journal)
    _save(ws, "task_id_sequence", {"next": next_id})
    _save(ws, "tasks", tasks)
    _state_path(ws, "task_state_transaction").unlink(missing_ok=True)


def _schedule_key(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:80]


def _cron_field_values(field: str, low: int, high: int, *, weekday: bool = False) -> set[int] | None:
    values: set[int] = set()
    for part in field.split(","):
        match = re.fullmatch(r"(\*|\d+(?:-\d+)?)(?:/(\d+))?", part)
        if not match:
            return None
        base, raw_step = match.groups()
        step = int(raw_step) if raw_step else 1
        if step < 1:
            return None
        if base == "*":
            start, end = low, high
        elif "-" in base:
            start, end = (int(value) for value in base.split("-", 1))
            if start < low or end > high or start > end:
                return None
        else:
            start = int(base)
            if start < low or start > high:
                return None
            end = high if raw_step else start
        selected = range(start, end + 1, step)
        values.update(0 if weekday and value == 7 else value for value in selected)
    return values


def _valid_cron(expr: str) -> bool:
    fields = str(expr or "").split()
    if len(fields) != 5:
        return False
    ranges = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
    return all(
        _cron_field_values(field, low, high, weekday=index == 4) is not None
        for index, (field, (low, high)) in enumerate(zip(fields, ranges))
    )


def _cron_matches(expr: str, now: float | None = None) -> bool:
    """Minimaler 5-Feld-Cron: *, Listen, Bereiche und Schrittweiten."""
    fields = str(expr or "").split()
    if len(fields) != 5:
        return False
    stamp = time.localtime(now if now is not None else time.time())
    values = (stamp.tm_min, stamp.tm_hour, stamp.tm_mday,
              stamp.tm_mon, (stamp.tm_wday + 1) % 7)
    ranges = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
    for index, (field, value, (low, high)) in enumerate(zip(fields, values, ranges)):
        selected = _cron_field_values(field, low, high, weekday=index == 4)
        if selected is None or value not in selected:
            return False
    return True


def _json_arg(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return default
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


def _task_text_list(value: Any, label: str, limit: int = 30) -> tuple[list[str] | None, str]:
    rows = _json_arg(value, None)
    if not isinstance(rows, list) or not 1 <= len(rows) <= limit:
        return None, f"{label} muss eine JSON-Liste mit 1 bis {limit} Texten sein."
    result: list[str] = []
    for row in rows:
        if not isinstance(row, str) or not row.strip():
            return None, f"{label} darf nur nichtleere Texte enthalten."
        text = " ".join(row.split())
        if len(text) > 1000:
            return None, f"Ein Eintrag in {label} ist zu lang (max. 1000 Zeichen)."
        if text.casefold() not in {current.casefold() for current in result}:
            result.append(text)
    if not result:
        return None, f"{label} enthaelt keine eindeutigen Eintraege."
    return result, ""


def _task_criteria(value: Any, label: str, *, require_verification: bool) -> tuple[list[dict[str, Any]] | None, str]:
    rows = _json_arg(value, None)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        return None, f"{label} muss eine JSON-Liste mit 1 bis 30 Kriterien sein."
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(rows, 1):
        if isinstance(row, str):
            text, verification = " ".join(row.split()), None
        elif isinstance(row, dict):
            text = " ".join(str(row.get("text") or "").split())
            verification = row.get("verification")
        else:
            return None, f"{label} Eintrag {index} muss Text oder ein Kriterienobjekt sein."
        if not text or len(text) > 1000:
            return None, f"{label} Eintrag {index} braucht Text mit maximal 1000 Zeichen."
        if require_verification and not isinstance(verification, dict):
            return None, f"{label} Eintrag {index} benoetigt verification mit tool und contains."
        normalized: dict[str, Any] = {"text": text}
        if verification is not None:
            if not isinstance(verification, dict):
                return None, f"{label} Eintrag {index}: verification muss ein Objekt sein."
            tool = " ".join(str(verification.get("tool") or "").split())
            contains = " ".join(str(verification.get("contains") or "").split())
            if not tool or len(tool) > 120:
                return None, f"{label} Eintrag {index}: verification.tool fehlt oder ist zu lang."
            if len(contains) < 3 or len(contains) > 300:
                return None, f"{label} Eintrag {index}: verification.contains muss 3 bis 300 Zeichen haben."
            normalized["verification"] = {"tool": tool, "contains": contains}
        if text.casefold() not in seen:
            seen.add(text.casefold())
            result.append(normalized)
    return result, ""


def _task_contract(requirements: Any, criteria: Any, *, is_goal: bool):
    parsed_requirements: list[str] = []
    parsed_criteria: list[str] = []
    if requirements not in (None, "", []):
        parsed_requirements, error = _task_text_list(requirements, "requirements")
        if error:
            return None, None, error
    if criteria not in (None, "", []):
        parsed_criteria, error = _task_criteria(
            criteria, "acceptance_criteria", require_verification=is_goal,
        )
        if error:
            return None, None, error
    if is_goal and not parsed_requirements:
        return None, None, "Ein [GOAL]-Task benoetigt strukturierte requirements."
    if is_goal and not parsed_criteria:
        return None, None, "Ein [GOAL]-Task benoetigt acceptance_criteria."
    return parsed_requirements, [
        {"id": f"C{index:04d}", **criterion,
         "status": "pending", "evidence": []}
        for index, criterion in enumerate(parsed_criteria, 1)
    ], ""


def _task_intake_context(
    source_request: Any, assumptions: Any, open_questions: Any,
) -> tuple[str, list[str], list[str], str]:
    source = " ".join(str(source_request or "").split())
    if len(source) > 12000:
        return "", [], [], "source_request ist zu lang (max. 12000 Zeichen)."

    def parse_optional_list(value: Any, label: str) -> tuple[list[str], str]:
        if value in (None, "", []):
            return [], ""
        rows = _json_arg(value, None)
        if not isinstance(rows, list) or len(rows) > 30:
            return [], f"{label} muss eine JSON-Liste mit 0 bis 30 Texten sein."
        normalized: list[str] = []
        for row in rows:
            if not isinstance(row, str) or not row.strip():
                return [], f"{label} darf nur nichtleere Texte enthalten."
            text = " ".join(row.split())
            if len(text) > 1000:
                return [], f"Ein Eintrag in {label} ist zu lang (max. 1000 Zeichen)."
            if text.casefold() not in {item.casefold() for item in normalized}:
                normalized.append(text)
        return normalized, ""

    parsed_assumptions, error = parse_optional_list(assumptions, "assumptions")
    if error:
        return "", [], [], error
    parsed_questions, error = parse_optional_list(open_questions, "open_questions")
    if error:
        return "", [], [], error
    return source, parsed_assumptions, parsed_questions, ""


def _task_decomposition(
    value: Any, *, minimum: int = 2,
) -> tuple[list[dict[str, Any]] | None, str]:
    rows = _json_arg(value, None)
    if not isinstance(rows, list) or not minimum <= len(rows) <= 30:
        return None, f"subtasks muss eine JSON-Liste mit {minimum} bis 30 Teilaufgaben sein."
    normalized: list[dict[str, Any]] = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            return None, f"Teilaufgabe {index} muss ein Objekt sein."
        title = " ".join(str(row.get("title") or "").split())
        description = " ".join(str(row.get("description") or "").split())
        if not title or len(title) > 400:
            return None, f"Teilaufgabe {index} benoetigt einen Titel mit maximal 400 Zeichen."
        if len(description) > 4000:
            return None, f"Beschreibung der Teilaufgabe {index} ist zu lang."
        requirements, error = _task_text_list(row.get("requirements"), f"Teilaufgabe {index} requirements")
        if error:
            return None, error
        criteria, error = _task_criteria(
            row.get("acceptance_criteria"),
            f"Teilaufgabe {index} acceptance_criteria",
            require_verification=True,
        )
        if error:
            return None, error
        dependencies = row.get("depends_on", [])
        if isinstance(dependencies, str):
            dependencies = _json_arg(dependencies, None)
        if not isinstance(dependencies, list):
            return None, f"Teilaufgabe {index} depends_on muss eine JSON-Liste von Nummern sein."
        parsed_dependencies: list[int] = []
        for dependency in dependencies:
            if isinstance(dependency, bool) or not isinstance(dependency, int):
                return None, f"depends_on in Teilaufgabe {index} darf nur 1-basierte Nummern enthalten."
            if dependency < 1 or dependency > len(rows) or dependency == index:
                return None, f"depends_on in Teilaufgabe {index} verweist auf eine ungueltige Teilaufgabe."
            if dependency not in parsed_dependencies:
                parsed_dependencies.append(dependency)
        normalized.append({
            "title": title, "description": description,
            "requirements": requirements, "acceptance_criteria": criteria,
            "depends_on": parsed_dependencies,
        })

    indegree = [0] * len(normalized)
    outgoing: list[list[int]] = [[] for _ in normalized]
    for index, row in enumerate(normalized):
        for dependency in row["depends_on"]:
            outgoing[dependency - 1].append(index)
            indegree[index] += 1
    ready = [index for index, degree in enumerate(indegree) if degree == 0]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for dependent in outgoing[current]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.append(dependent)
    if visited != len(normalized):
        return None, "Abhaengigkeiten der Teilaufgaben enthalten einen Zyklus."
    return normalized, ""


def _new_task_children(
    tasks: dict[str, Any], parent: dict[str, Any], parent_id: str,
    parsed_subtasks: list[dict[str, Any]], child_ids: list[str],
) -> dict[str, dict[str, Any]]:
    if len(child_ids) != len(parsed_subtasks):
        raise ValueError("task id count does not match child count")
    children: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(parsed_subtasks):
        child_deps = [child_ids[number - 1] for number in row["depends_on"]]
        children[child_ids[index]] = {
            "title": row["title"], "description": row["description"],
            "priority": int(parent.get("priority", 1)),
            "priority_name": str(parent.get("priority_name", "normal")),
            "deps": child_deps, "parent_id": parent_id,
            "requirements": row["requirements"],
            "acceptance_criteria": [
                {"id": f"C{criterion_index:04d}", **criterion,
                 "status": "pending", "evidence": []}
                for criterion_index, criterion in enumerate(row["acceptance_criteria"], 1)
            ],
            "is_goal": False, "requires_evidence": True,
            "status": "todo", "note": "", "history": [
                f"created as child of {parent_id}: {row['title'][:120]}"
            ],
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    return children


def _task_readiness_blockers(
    task_id: str, item: dict[str, Any], tasks: dict[str, Any],
) -> list[str]:
    blockers: list[str] = []
    current_id = task_id
    current: Any = item
    visited: set[str] = set()
    while isinstance(current, dict):
        if current_id in visited:
            blockers.append("hierarchy-cycle")
            break
        visited.add(current_id)
        if current_id != task_id and current.get("status") in TERMINAL_STATES:
            blockers.append(f"parent:{current_id}:{current.get('status')}")
        for dependency in current.get("deps", []):
            if dependency not in tasks or tasks[dependency].get("status") != "done":
                blockers.append(str(dependency))
        parent_id = str(current.get("parent_id") or "")
        if not parent_id:
            break
        if parent_id not in tasks:
            blockers.append(f"parent:{parent_id}:missing")
            break
        current_id = parent_id
        current = tasks[parent_id]
    return list(dict.fromkeys(blockers))


def _find_run_evidence(
    context: Any, *, run_id: str = "", step_id: str = "", task_id: str = "",
    excerpt: str,
) -> tuple[dict[str, Any] | None, str]:
    store = getattr(context, "projects", None) if context else None
    project_id = str(getattr(context, "project_id", "") or "") if context else ""
    getter = getattr(store, "get_run_events", None)
    if not project_id or not callable(getter):
        return None, "Projekt-Run-Ledger ist fuer diese Kriterienpruefung nicht verfuegbar."
    selected_run = str(run_id or getattr(context, "run_id", "") or "").strip()
    expected_task = str(task_id or getattr(context, "task_id", "") or "").strip()
    if not expected_task:
        return None, "Task-ID fehlt; Belege muessen einem konkreten Ziel zugeordnet sein."
    if not selected_run:
        return None, "Run-ID fehlt; fuer alte Laeufe run_log_tool verwenden und evidence_run_id angeben."
    try:
        events = getter(project_id, selected_run)
    except Exception as exc:
        return None, f"Projekt-Run-Ledger konnte nicht gelesen werden ({type(exc).__name__})."
    matches = [
        event for event in events
        if isinstance(event, dict)
        and event.get("event") == "tool_finished"
        and str(event.get("task_id") or "") == expected_task
        and (not step_id or str(event.get("step_id") or "") == str(step_id))
        and excerpt in str(event.get("output_preview") or "")
    ]
    if not matches:
        if step_id:
            selected = next((event for event in events
                             if isinstance(event, dict)
                             and event.get("event") == "tool_finished"
                             and str(event.get("step_id") or "") == str(step_id)), None)
            if selected is not None and str(selected.get("task_id") or "") != expected_task:
                return None, "Der referenzierte Werkzeugschritt gehoert zu einem anderen Task."
            if selected is not None and selected.get("ok") is not True:
                return None, "Der referenzierte Werkzeugschritt war nicht erfolgreich."
        return None, "Der Belegauszug steht nicht in der passenden gespeicherten Ausgabe eines erfolgreichen Werkzeugschritts."
    if len(matches) > 1:
        return None, "Der Belegauszug passt zu mehreren Schritten; evidence_step_id angeben."
    event = matches[0]
    if event.get("ok") is not True or event.get("status") == "failed":
        return None, "Der referenzierte Werkzeugschritt war nicht erfolgreich."
    output = str(event.get("output_preview") or "")
    return {
        "run_id": selected_run,
        "task_id": expected_task,
        "step_id": str(event.get("step_id") or ""),
        "tool_name": str(event.get("tool_name") or "")[:120],
        "output_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
        "excerpt": excerpt,
    }, ""


def _saved_evidence_is_valid(
    context: Any, record: Any, verification: Any = None,
) -> bool:
    if not isinstance(record, dict):
        return False
    actual, error = _find_run_evidence(
        context,
        run_id=str(record.get("run_id") or ""),
        step_id=str(record.get("step_id") or ""),
        task_id=str(record.get("task_id") or ""),
        excerpt=str(record.get("excerpt") or ""),
    )
    valid = bool(
        not error and actual
        and actual.get("tool_name") == record.get("tool_name")
        and actual.get("output_sha256") == record.get("output_sha256")
    )
    if not valid or not isinstance(verification, dict):
        return valid
    expected_tool = str(verification.get("tool") or "")
    expected_output = str(verification.get("contains") or "")
    return bool(
        expected_tool and expected_tool == actual.get("tool_name")
        and expected_output and expected_output in str(record.get("excerpt") or "")
        and record.get("verification_tool") == expected_tool
        and record.get("verification_contains") == expected_output
    )


def _task_completion_error(
    item: dict[str, Any], context: Any = None,
    all_tasks: dict[str, Any] | None = None,
    task_id: str = "",
) -> str:
    if isinstance(all_tasks, dict):
        expected_children = item.get("children")
        if not isinstance(expected_children, list):
            expected_children = [
                key for key, child in all_tasks.items()
                if isinstance(child, dict) and child.get("parent_id") == task_id
            ]
        missing_children = [key for key in expected_children if key not in all_tasks]
        if missing_children:
            return "Teilaufgaben der Zerlegung fehlen: " + ", ".join(missing_children)
        open_children = []
        for key in expected_children:
            child = all_tasks[key]
            if child.get("status") == "done":
                continue
            if child.get("status") == "superseded":
                replacements = child.get("superseded_by", [])
                if isinstance(replacements, list) and replacements and all(
                    replacement in all_tasks for replacement in replacements
                ):
                    continue
            open_children.append(key)
        if open_children:
            return "Teilaufgaben muessen zuerst abgeschlossen werden: " + ", ".join(open_children)
    is_goal = (bool(item.get("is_goal")) or bool(item.get("requires_evidence"))
               or str(item.get("title", "")).casefold().startswith("[goal]"))
    criteria = item.get("acceptance_criteria", [])
    if is_goal and not criteria:
        return "[GOAL]-Task kann ohne strukturierte requirements und Abnahmekriterien nicht abgeschlossen werden."
    is_parent_goal = (bool(item.get("is_goal"))
                      or str(item.get("title", "")).casefold().startswith("[goal]"))
    if is_parent_goal and not str(item.get("source_request") or "").strip():
        return "[GOAL]-Task benoetigt den gespeicherten Originalauftrag zur Vollstaendigkeitspruefung."
    if is_parent_goal and (not isinstance(item.get("assumptions"), list)
                           or not isinstance(item.get("open_questions"), list)):
        return "[GOAL]-Task benoetigt assumptions und open_questions als Listen (bei Bedarf leer)."
    incomplete: list[str] = []
    stale: list[str] = []
    for row in criteria:
        if not isinstance(row, dict):
            incomplete.append("?")
            continue
        criterion_id = str(row.get("id") or "?")
        verification = row.get("verification")
        if is_goal and (not isinstance(verification, dict)
                        or not str(verification.get("tool") or "").strip()
                        or len(str(verification.get("contains") or "").strip()) < 3):
            incomplete.append(criterion_id)
            continue
        if row.get("status") != "verified":
            incomplete.append(criterion_id)
            continue
        proofs = row.get("evidence", [])
        if not any(_saved_evidence_is_valid(context, proof, verification) for proof in proofs):
            stale.append(criterion_id)
    if incomplete:
        return "Offene Abnahmekriterien benoetigen Verifikation und Beleg: " + ", ".join(incomplete)
    if stale:
        return "Run-Ledger-Beleg fehlt, ist ungueltig oder wurde veraendert: " + ", ".join(stale)
    return ""


def _workflow_step_allowed(tool: str, args: Any) -> bool:
    """Workflows duerfen nur wirklich read-only Schritte enthalten."""
    if tool not in WORKFLOW_SAFE_TOOLS:
        return False
    allowed = READONLY_ACTIONS_BY_TOOL.get(tool)
    if allowed is None:
        return True
    action = str((args or {}).get("action", "")).strip().casefold()
    return action in allowed


def _workflow_step_order(steps: Any) -> tuple[list[int] | None, str | None]:
    """Validate 1-based step dependencies and return a stable topological order."""
    if not isinstance(steps, list):
        return None, "Workflow steps muessen eine Liste sein."
    dependencies: list[set[int]] = []
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            return None, f"Workflow-Schritt {index} ist kein Objekt."
        raw_dependencies = step.get("depends_on", [])
        if not isinstance(raw_dependencies, list):
            return None, f"depends_on in Schritt {index} muss eine Liste von Nummern sein."
        normalized: set[int] = set()
        for dependency in raw_dependencies:
            if isinstance(dependency, bool) or not isinstance(dependency, int):
                return None, f"depends_on in Schritt {index} darf nur ganze Zahlen enthalten."
            if dependency < 1 or dependency > len(steps) or dependency == index:
                return None, f"depends_on in Schritt {index} verweist auf einen ungueltigen Schritt."
            if dependency in normalized:
                return None, f"depends_on in Schritt {index} enthaelt doppelte Verweise."
            normalized.add(dependency)
        dependencies.append(normalized)
    pending = set(range(len(steps)))
    completed: set[int] = set()
    order: list[int] = []
    while pending:
        ready = sorted(index for index in pending
                       if all(dep - 1 in completed for dep in dependencies[index]))
        if not ready:
            return None, "Workflow-Abhaengigkeiten enthalten einen Zyklus."
        current = ready[0]
        pending.remove(current)
        completed.add(current)
        order.append(current)
    return order, None


# ------------------------------------------------------------- Task-Queue

def _load_persistent_list(ws: Any, name: str, label: str) -> list[dict[str, Any]]:
    path = _state_path(ws, name)
    if not path.exists():
        return []
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"{label} ist beschaedigt und wurde nicht veraendert. "
            f"Stelle {path.name} wieder her oder repariere die Datei vor dem naechsten Schreibzugriff."
        ) from exc
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(
            f"{label} hat eine ungueltige Struktur und wurde nicht veraendert. "
            f"Stelle {path.name} wieder her oder repariere die Datei vor dem naechsten Schreibzugriff."
        )
    return value

def _task_tool_impl(
    ws: Any, *, action: str = "list", task_id: str = "", title: str = "",
    description: str = "", priority: str = "", deps: Any = "",
    status: str = "", note: str = "", limit: int = 50, offset: int = 0,
    snapshot: str = "",
    requirements: Any = "", acceptance_criteria: Any = "",
    source_request: Any = "", assumptions: Any = "", open_questions: Any = "",
    criterion_id: str = "", evidence: str = "",
    evidence_run_id: str = "", evidence_step_id: str = "",
    subtasks: Any = "", replace_tasks: Any = "", replan_reason: str = "",
    context: Any = None,
) -> tuple[bool, str]:
    """Persistente Aufgabenwarteschlange mit Prioritaet und Abhaengigkeiten."""
    action = str(action or "list").strip().casefold()
    valid_actions = {
        "add", "create", "list", "get", "graph", "mermaid", "next", "ready",
        "claim", "claim_scheduled", "peek_scheduled", "decompose", "replan", "update", "set", "edit", "verify", "done", "complete", "remove", "delete",
        "completion_metrics",
    }
    if action not in valid_actions:
        return _fail(
            f"Unbekannte Task-Aktion: {action}. Gültige Aktionen: "
            + ", ".join(sorted(valid_actions))
        )
    tasks = _load_persistent_records(ws, "tasks", "Aufgabenqueue")
    try:
        if action in {"add", "create"}:
            if not title.strip():
                return _fail("Ein Titel wird benoetigt.")
            parsed_requirements, criteria, error = _task_contract(
                requirements, acceptance_criteria,
                is_goal=title.strip().casefold().startswith("[goal]"),
            )
            if error:
                return _fail(error)
            parsed_source, parsed_assumptions, parsed_questions, error = _task_intake_context(
                source_request, assumptions, open_questions,
            )
            if error:
                return _fail(error)
            if title.strip().casefold().startswith("[goal]"):
                if not parsed_source:
                    return _fail("Ein [GOAL]-Task benoetigt source_request mit dem Originalauftrag.")
                if assumptions in (None, "") or open_questions in (None, ""):
                    return _fail(
                        "Ein [GOAL]-Task benoetigt assumptions und open_questions; "
                        "verwende JSON-Listen oder [] wenn leer."
                    )
            allocated_ids, next_task_id = _next_task_ids(ws, tasks)
            key = allocated_ids[0]
            prio_name = (priority or "normal").strip().casefold()
            tasks[key] = {
                "title": title[:400], "description": description[:4000],
                "priority": PRIORITIES.get(prio_name, 1),
                "priority_name": prio_name,
                "deps": [str(d) for d in _json_arg(deps, [])][:50],
                "requirements": parsed_requirements,
                "acceptance_criteria": criteria,
                "source_request": parsed_source,
                "assumptions": parsed_assumptions,
                "open_questions": parsed_questions,
                "is_goal": title.strip().casefold().startswith("[goal]"),
                "status": "todo", "note": "", "history": [],
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            tasks[key]["history"].append(f"created: {title[:120]}")
            _save_task_state(ws, tasks, next_task_id)
            if context is not None:
                context.task_id = key
            return _ok(f"Task {key} angelegt: {title[:200]}")
        if action in {"list", "get"}:
            snapshot_id = ""
            if not task_id:
                snapshot_id = hashlib.sha256(json.dumps(
                    tasks, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")).hexdigest()[:24]
                if snapshot:
                    if not re.fullmatch(r"[0-9a-f]{24}", str(snapshot).casefold()):
                        return _fail("Ungueltiger TASK_QUEUE_SNAPSHOT; starte task_tool(list) neu.")
                    if str(snapshot).casefold() != snapshot_id:
                        return _fail(
                            "TASK_QUEUE_CHANGED: Die Aufgabenqueue hat sich während der Pagination "
                            "geändert. Starte mit offset=0 und dem neuen snapshot neu."
                        )
            rows = []
            for key, value in sorted(tasks.items()):
                if task_id and key != task_id:
                    continue
                rows.append({
                    "id": key, "priority": str(value.get("priority_name", "normal")),
                    "status": str(value.get("status", "todo")),
                    "deps": ",".join(value.get("deps", [])),
                    "title": str(value.get("title", ""))[:48],
                })
            page_limit = max(1, min(int(limit or 50), 500))
            page_offset = max(0, min(int(offset or 0), 1_000_000_000))
            total_rows = len(rows)
            rows = rows[:page_limit] if task_id else rows[page_offset:page_offset + page_limit]
            text = _fmt_table(rows, ["id", "priority", "status", "deps", "title"])
            if not task_id:
                next_offset = page_offset + len(rows)
                text = json.dumps({
                    "total": total_rows,
                    "offset": page_offset,
                    "returned": len(rows),
                    "next_offset": next_offset if next_offset < total_rows else None,
                    "more": next_offset < total_rows,
                    "snapshot": snapshot_id,
                }, ensure_ascii=False, sort_keys=True) + "\n" + text
            if task_id and task_id in tasks:
                if context is not None:
                    context.task_id = task_id
                detail = tasks[task_id]
                child_rows = "\n".join(
                    f"- {child_id} [{child.get('status', 'todo')}]: {child.get('title', '')}"
                    for child_id, child in sorted(tasks.items())
                    if isinstance(child, dict) and child.get("parent_id") == task_id
                ) or "- keine"
                text += (f"\n\n{detail.get('description', '')}\n"
                         f"Uebergeordnete Aufgabe: {detail.get('parent_id') or 'keine'}\n"
                         f"Urspruenglicher Auftrag: {detail.get('source_request', '')}\n"
                         f"Requirements: {json.dumps(detail.get('requirements', []), ensure_ascii=False)}\n"
                         f"Annahmen: {json.dumps(detail.get('assumptions', []), ensure_ascii=False)}\n"
                         f"Offene Fragen: {json.dumps(detail.get('open_questions', []), ensure_ascii=False)}\n"
                         f"Teilaufgaben:\n{child_rows}\nAbnahmekriterien:\n"
                         + "\n".join(
                             f"- {row.get('id', '?')} [{row.get('status', 'pending')}]: "
                             f"{row.get('text', '')}; Belege: "
                             f"{'; '.join((str(proof.get('tool_name', 'Werkzeug')) + ':' + str(proof.get('excerpt', '')))
                                          if isinstance(proof, dict) else 'nicht verifizierter Altbeleg: ' + str(proof)
                                          for proof in row.get('evidence', [])) or 'keine'}"
                             + (f"; Verifikation: {row['verification'].get('tool')} enthaelt "
                                f"{row['verification'].get('contains')}"
                                if isinstance(row.get("verification"), dict) else "")
                             for row in detail.get("acceptance_criteria", [])
                             if isinstance(row, dict)
                         ) + "\n"
                         f"Notiz: {detail.get('note', '')}\n"
                         "Historie: " + " | ".join(detail.get("history", [])[-10:]))
            return _ok(text)
        if action == "completion_metrics":
            eligible = {
                key: item for key, item in tasks.items()
                if isinstance(item, dict)
                and item.get("status") != "superseded"
                and (
                    bool(item.get("is_goal"))
                    or bool(item.get("requires_evidence"))
                    or bool(item.get("acceptance_criteria"))
                    or bool(item.get("children"))
                )
            }
            verified_completed = 0
            done_unverified = 0
            not_completed = 0
            for key, item in eligible.items():
                if item.get("status") != "done":
                    not_completed += 1
                    continue
                if _task_completion_error(item, context, tasks, key):
                    done_unverified += 1
                else:
                    verified_completed += 1
            total = len(eligible)
            project_store = getattr(context, "projects", None) if context else None
            has_project_ledger = bool(
                getattr(context, "project_id", "") if context else ""
            ) and callable(getattr(project_store, "get_run_events", None))
            return _ok(json.dumps({
                "eligible_tasks": total,
                "verified_completed": verified_completed,
                "done_unverified": done_unverified,
                "not_completed": not_completed,
                "superseded_excluded": sum(
                    1 for item in tasks.values()
                    if isinstance(item, dict) and item.get("status") == "superseded"
                ),
                "completion_rate_percent": (
                    round(verified_completed * 100.0 / total, 2) if total else None
                ),
                "evidence_verification_available": bool(has_project_ledger),
                "verification_basis": (
                    "task status done plus valid stored acceptance-criteria evidence"
                ),
            }, ensure_ascii=False, sort_keys=True))
        if action in {"graph", "mermaid"}:
            lines = ["flowchart LR"]
            for key, value in sorted(tasks.items()):
                label = str(value.get("title", key))[:50].replace('"', "'")
                state = str(value.get("status", "todo"))
                mark = {"done": "-->", "in_progress": "~", "blocked": "x"}.get(state, " ")
                lines.append(f'  {key}["{mark} {key} {label}"]')
                parent_id = str(value.get("parent_id") or "")
                if parent_id in tasks:
                    lines.append(f"  {parent_id} -. contains .-> {key}")
            for key, value in sorted(tasks.items()):
                for dep in value.get("deps", []):
                    if dep in tasks:
                        lines.append(f"  {dep} --> {key}")
            if len(lines) == 1:
                lines.append("  leer[Keine Aufgaben]")
            return _ok("\n".join(lines))
        if action in {"claim_scheduled", "peek_scheduled"}:
            should_claim = action == "claim_scheduled"
            ready = []
            for key, value in tasks.items():
                if task_id and key != task_id:
                    continue
                if not isinstance(value, dict) or not value.get("schedule_occurrence"):
                    continue
                if value.get("status") not in {"todo", "blocked", "in_progress"}:
                    continue
                if _task_readiness_blockers(key, value, tasks):
                    if should_claim:
                        value["status"] = "blocked"
                    continue
                if any(isinstance(child, dict) and child.get("parent_id") == key
                       for child in tasks.values()):
                    value["status"] = "in_progress"
                    continue
                if should_claim and value.get("status") == "blocked":
                    value["status"] = "todo"
                ready.append((int(value.get("priority", 1)), key, value))
            ready.sort(key=lambda row: (-row[0], row[1]))
            if not ready:
                if should_claim:
                    _save(ws, "tasks", tasks)
                return _ok("Keine bereite Schedule-Aufgabe.")
            _, key, value = ready[0]
            if should_claim:
                value["status"] = "in_progress"
                value.setdefault("history", []).append(
                    f"claimed or resumed by scheduler: {time.strftime('%Y-%m-%d %H:%M:%S')}"
                )
                value["history"] = value["history"][-50:]
                _save(ws, "tasks", tasks)
            if should_claim and context is not None:
                context.task_id = key
            return _ok(json.dumps({
                "task_id": key,
                "title": value.get("title", ""),
                "description": value.get("description", ""),
                "requirements": value.get("requirements", []),
                "acceptance_criteria": value.get("acceptance_criteria", []),
                "source_request": value.get("source_request", ""),
                "assumptions": value.get("assumptions", []),
                "open_questions": value.get("open_questions", []),
                "schedule_occurrence": value.get("schedule_occurrence", ""),
                "schedule_min_ram_mb": int(value.get("schedule_min_ram_mb", 0) or 0),
                "schedule_min_vram_mb": int(value.get("schedule_min_vram_mb", 0) or 0),
                "schedule_max_runtime_seconds": int(
                    value.get("schedule_max_runtime_seconds", 3600) or 3600
                ),
            }, ensure_ascii=False))
        if action in {"next", "ready", "claim"}:
            ready = []
            for key, value in tasks.items():
                if value.get("status") not in {"todo", "blocked"}:
                    continue
                blockers = _task_readiness_blockers(key, value, tasks)
                if blockers:
                    value["status"] = "blocked"
                    continue
                if any(isinstance(child, dict) and child.get("parent_id") == key
                       for child in tasks.values()):
                    value["status"] = "in_progress"
                    continue
                if value.get("status") == "blocked":
                    value["status"] = "todo"
                ready.append((int(value.get("priority", 1)), key, value))
            ready.sort(key=lambda row: (-row[0], row[1]))
            if action == "claim":
                if not ready:
                    _save(ws, "tasks", tasks)
                    return _ok("Keine bereite Aufgabe in der Queue.")
                _, key, value = ready[0]
                value["status"] = "in_progress"
                value.setdefault("history", []).append(
                    f"claimed: {time.strftime('%Y-%m-%d %H:%M:%S')}"
                )
                value["history"] = value["history"][-50:]
                _save(ws, "tasks", tasks)
                if context is not None:
                    context.task_id = key
                criteria = [row for row in value.get("acceptance_criteria", []) if isinstance(row, dict)]
                criteria_text = "\n".join(
                    f"- {row.get('id', '?')} [{row.get('status', 'pending')}]: {row.get('text', '')}"
                    + (
                        f" | Verifikation: {json.dumps(row.get('verification'), ensure_ascii=False)}"
                        if isinstance(row.get("verification"), dict) else ""
                    )
                    for row in criteria
                ) or "- keine"
                return _ok(
                    f"Task {key} übernommen: {value.get('title', '')}\n"
                    f"Priorität: {value.get('priority_name', 'normal')}\n"
                    f"Beschreibung: {value.get('description', '')}\n"
                    f"Ursprünglicher Auftrag: {value.get('source_request', '') or 'nicht hinterlegt'}\n"
                    f"Requirements: {json.dumps(value.get('requirements', []), ensure_ascii=False)}\n"
                    f"Annahmen: {json.dumps(value.get('assumptions', []), ensure_ascii=False)}\n"
                    f"Offene Fragen: {json.dumps(value.get('open_questions', []), ensure_ascii=False)}\n"
                    f"Abnahmekriterien:\n{criteria_text}\n"
                    f"Abhängigkeiten: {', '.join(value.get('deps', [])) or 'keine'}"
                )
            _save(ws, "tasks", tasks)
            rows = [{"id": key, "priority": str(value.get("priority_name", "normal")),
                     "title": str(value.get("title", ""))[:60]}
                    for _, key, value in ready[:max(1, min(int(limit or 50), 200))]]
            return _ok(_fmt_table(rows, ["id", "priority", "title"]))
        if task_id not in tasks:
            return _fail(f"Unbekannte Task-ID: {task_id}")
        item = tasks[task_id]
        if context is not None:
            context.task_id = task_id
        if action == "decompose":
            if item.get("status") in TERMINAL_STATES:
                return _fail("Eine abgeschlossene oder beendete Aufgabe kann nicht zerlegt werden.")
            if any(isinstance(child, dict) and child.get("parent_id") == task_id
                   for child in tasks.values()):
                return _fail("Diese Aufgabe besitzt bereits Teilaufgaben.")
            parsed_subtasks, error = _task_decomposition(subtasks)
            if error:
                return _fail(error)
            child_ids, next_task_id = _next_task_ids(
                ws, tasks, len(parsed_subtasks),
            )
            children = _new_task_children(tasks, item, task_id, parsed_subtasks, child_ids)
            tasks.update(children)
            item["children"] = list(child_ids)
            item["status"] = "in_progress"
            item.setdefault("history", []).append(
                "decomposed into: " + ", ".join(child_ids)
            )
            item["history"] = item["history"][-50:]
            _save_task_state(ws, tasks, next_task_id)
            return _ok(
                f"Aufgabe {task_id} in {len(child_ids)} pruefbare Teilaufgaben zerlegt:\n"
                + "\n".join(
                    f"- {child_id}: {children[child_id]['title']}"
                    for child_id in child_ids
                )
            )
        if action == "replan":
            if item.get("status") in TERMINAL_STATES:
                return _fail("Eine abgeschlossene oder beendete Aufgabe kann nicht neu geplant werden.")
            reason = " ".join(str(replan_reason or "").split())
            if not reason:
                return _fail("replan_reason muss die neue Erkenntnis oder den Grund benennen.")
            replacement_ids = _json_arg(replace_tasks, [])
            if not isinstance(replacement_ids, list):
                return _fail("replace_tasks muss eine JSON-Liste direkter Teilaufgaben-IDs sein.")
            replacement_ids = list(dict.fromkeys(str(value) for value in replacement_ids))
            if any(value not in tasks or tasks[value].get("parent_id") != task_id
                   for value in replacement_ids):
                return _fail("replace_tasks darf nur direkte Teilaufgaben dieses Elternziels enthalten.")
            if any(tasks[value].get("status") not in {"todo", "blocked"}
                   for value in replacement_ids):
                return _fail("Es koennen nur Teilaufgaben im Status todo oder blocked ersetzt werden.")
            dependent_ids = sorted(
                other_id for other_id, other in tasks.items()
                if other_id not in replacement_ids and isinstance(other, dict)
                and any(dependency in replacement_ids for dependency in other.get("deps", []))
            )
            if dependent_ids:
                return _fail(
                    "Nicht ersetzte Aufgaben haengen von den zu ersetzenden Schritten ab: "
                    + ", ".join(dependent_ids)
                )
            parsed_subtasks, error = _task_decomposition(subtasks, minimum=1)
            if error:
                return _fail(error)
            child_ids, next_task_id = _next_task_ids(
                ws, tasks, len(parsed_subtasks),
            )
            children = _new_task_children(tasks, item, task_id, parsed_subtasks, child_ids)
            for old_id in replacement_ids:
                old = tasks[old_id]
                old["status"] = "superseded"
                old["superseded_by"] = list(child_ids)
                old["superseded_reason"] = reason[:1000]
                old.setdefault("history", []).append(
                    f"superseded by replan: {reason[:160]}"
                )
                old["history"] = old["history"][-50:]
            tasks.update(children)
            item["children"] = list(dict.fromkeys(
                list(item.get("children", [])) + child_ids
            ))
            item["status"] = "in_progress"
            item.setdefault("history", []).append(
                f"replanned ({', '.join(replacement_ids) or 'append'}): {reason[:300]}; added {', '.join(child_ids)}"
            )
            item["history"] = item["history"][-50:]
            _save_task_state(ws, tasks, next_task_id)
            return _ok(
                f"Aufgabe {task_id} aktualisiert; abgeschlossene Teilaufgaben bleiben erhalten. "
                f"Ersetzt: {', '.join(replacement_ids) or 'keine'}\n"
                + "\n".join(
                    f"- {child_id}: {children[child_id]['title']}"
                    for child_id in child_ids
                )
            )
        if action in {"update", "set", "edit"}:
            if title:
                item["title"] = title[:400]
                if title.strip().casefold().startswith("[goal]"):
                    item["is_goal"] = True
            if description:
                item["description"] = description[:4000]
            if priority:
                item["priority_name"] = priority.strip().casefold()
                item["priority"] = PRIORITIES.get(item["priority_name"], 1)
            if deps:
                item["deps"] = [str(d) for d in _json_arg(deps, [])][:50]
            if requirements not in (None, "", []) or acceptance_criteria not in (None, "", []):
                parsed_requirements, criteria, error = _task_contract(
                    requirements if requirements not in (None, "", [])
                    else item.get("requirements", []),
                    acceptance_criteria if acceptance_criteria not in (None, "", [])
                    else [row for row in item.get("acceptance_criteria", [])
                          if isinstance(row, dict)],
                    is_goal=(bool(item.get("is_goal"))
                             or str(title or item.get("title", "")).casefold().startswith("[goal]")),
                )
                if error:
                    return _fail(error)
                old_rows = {
                    row.get("text", "").casefold(): row
                    for row in item.get("acceptance_criteria", []) if isinstance(row, dict)
                }
                requirements_unchanged = (
                    parsed_requirements == item.get("requirements", [])
                )
                for row in criteria:
                    previous = old_rows.get(row["text"].casefold())
                    verification_unchanged = bool(
                        previous and previous.get("verification") == row.get("verification")
                    )
                    if previous and requirements_unchanged and verification_unchanged:
                        row["status"] = previous.get("status", "pending")
                        row["evidence"] = list(previous.get("evidence", []))
                item["requirements"] = parsed_requirements
                item["acceptance_criteria"] = criteria
                if any(row["status"] != "verified" for row in criteria):
                    if item.get("status") == "done":
                        item["status"] = "todo"
            if source_request not in (None, "") or assumptions not in (None, "", []) or open_questions not in (None, "", []):
                parsed_source, parsed_assumptions, parsed_questions, error = _task_intake_context(
                    source_request if source_request not in (None, "") else item.get("source_request", ""),
                    assumptions if assumptions not in (None, "", []) else item.get("assumptions", []),
                    open_questions if open_questions not in (None, "", []) else item.get("open_questions", []),
                )
                if error:
                    return _fail(error)
                item["source_request"] = parsed_source
                item["assumptions"] = parsed_assumptions
                item["open_questions"] = parsed_questions
            if status:
                requested_status = status.strip().casefold()
                if requested_status not in {"todo", "in_progress", "blocked", "done", "cancelled", "failed"}:
                    return _fail("Unbekannter Task-Status. Erlaubt: todo, in_progress, blocked, done, cancelled, failed.")
                if (requested_status == "todo"
                        and any(isinstance(child, dict) and child.get("parent_id") == task_id
                                for child in tasks.values())):
                    return _fail("Ein zerlegtes Elternziel kann nicht auf todo zurueckgesetzt werden; verwalte seine Teilaufgaben.")
                if requested_status == "done":
                    completion_error = _task_completion_error(item, context, tasks, task_id)
                    if completion_error:
                        return _fail(completion_error)
                item["status"] = requested_status
            if note:
                item["note"] = note[:2000]
            item.setdefault("history", []).append(f"update: {status or note or title or 'Felder'}")
            item["history"] = item["history"][-50:]
            _save(ws, "tasks", tasks)
            return _ok(f"Task {task_id} aktualisiert.")
        if action == "verify":
            rows = item.get("acceptance_criteria", [])
            criterion = next((row for row in rows if isinstance(row, dict)
                              and row.get("id") == str(criterion_id).strip()), None)
            if criterion is None:
                return _fail(f"Unbekanntes Abnahmekriterium: {criterion_id}")
            verification = criterion.get("verification")
            if not isinstance(verification, dict):
                return _fail(
                    f"Abnahmekriterium {criterion_id} hat keinen vorab festgelegten Verifikationsplan."
                )
            proof = " ".join(str(evidence or "").split())
            if not proof:
                return _fail("Ein nichtleerer Beleg ist erforderlich.")
            proof = proof[:600]
            evidence_record, evidence_error = _find_run_evidence(
                context, run_id=evidence_run_id, step_id=evidence_step_id,
                task_id=task_id,
                excerpt=proof,
            )
            if evidence_error:
                return _fail(evidence_error)
            if evidence_record.get("tool_name") != verification.get("tool"):
                return _fail(
                    f"Falsches Verifikationswerkzeug: erwartet {verification.get('tool')}, "
                    f"erhalten {evidence_record.get('tool_name') or 'unbekannt'}."
                )
            expected_output = str(verification.get("contains") or "")
            if not expected_output or expected_output not in proof:
                return _fail(
                    "Der Belegauszug enthaelt nicht den vorab festgelegten Erfolgsmarker: "
                    + (expected_output or "<leer>")
                )
            previous_proofs = criterion.get("evidence", [])
            legacy = [str(row)[:600] for row in previous_proofs
                      if not isinstance(row, dict)]
            if legacy:
                criterion["legacy_evidence"] = (criterion.get("legacy_evidence", []) + legacy)[-20:]
            proofs = [row for row in previous_proofs if isinstance(row, dict)]
            evidence_record["recorded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            evidence_record["verification_tool"] = str(verification.get("tool") or "")
            evidence_record["verification_contains"] = expected_output
            if not any(row.get("run_id") == evidence_record["run_id"]
                       and row.get("step_id") == evidence_record["step_id"]
                       and row.get("output_sha256") == evidence_record["output_sha256"]
                       for row in proofs):
                proofs.append(evidence_record)
            criterion["evidence"] = proofs[-20:]
            criterion["status"] = "verified"
            criterion["verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            item.setdefault("history", []).append(f"verified: {criterion_id}")
            item["history"] = item["history"][-50:]
            _save(ws, "tasks", tasks)
            return _ok(
                f"Abnahmekriterium {criterion_id} verifiziert: "
                f"Run {evidence_record['run_id']}, Schritt {evidence_record['step_id']} "
                f"({evidence_record['tool_name']})."
            )
        if action in {"done", "complete"}:
            completion_error = _task_completion_error(item, context, tasks, task_id)
            if completion_error:
                return _fail(completion_error)
            item["status"] = "done"
            item.setdefault("history", []).append(f"done: {note[:200]}")
            _save(ws, "tasks", tasks)
            return _ok(f"Task {task_id} abgeschlossen.")
        if action in {"remove", "delete"}:
            item_parent = str(item.get("parent_id") or "")
            if item_parent and item_parent in tasks:
                return _fail(
                    "Eine Teilaufgabe kann nicht einzeln aus einer aktiven Hierarchie "
                    "entfernt werden. Entferne das Elternziel oder plane die Zerlegung neu."
                )
            removed_ids = {task_id}
            pending = [task_id]
            while pending:
                current_id = pending.pop()
                current = tasks.get(current_id, {})
                child_ids = current.get("children", [])
                if not isinstance(child_ids, list):
                    child_ids = [
                        child_id for child_id, child in tasks.items()
                        if isinstance(child, dict) and child.get("parent_id") == current_id
                    ]
                for child_id in child_ids:
                    if child_id in tasks and child_id not in removed_ids:
                        removed_ids.add(child_id)
                        pending.append(child_id)
            dependent_ids = sorted(
                other_id for other_id, other in tasks.items()
                if other_id not in removed_ids and isinstance(other, dict)
                and any(dependency in removed_ids for dependency in other.get("deps", []))
            )
            if dependent_ids:
                return _fail(
                    "Aufgabe wird noch als Abhaengigkeit benoetigt von: "
                    + ", ".join(dependent_ids)
                )
            for removed_id in removed_ids:
                tasks.pop(removed_id, None)
            _save(ws, "tasks", tasks)
            return _ok(
                "Entfernt: " + ", ".join(sorted(removed_ids))
            )
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Task-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Task-Aktion: {action}")


def task_tool(
    ws: Any, *, action: str = "list", task_id: str = "", title: str = "",
    description: str = "", priority: str = "", deps: Any = "",
    status: str = "", note: str = "", limit: int = 50, offset: int = 0,
    snapshot: str = "",
    requirements: Any = "", acceptance_criteria: Any = "",
    source_request: Any = "", assumptions: Any = "", open_questions: Any = "",
    criterion_id: str = "", evidence: str = "",
    evidence_run_id: str = "", evidence_step_id: str = "",
    subtasks: Any = "", replace_tasks: Any = "", replan_reason: str = "",
    context: Any = None,
) -> tuple[bool, str]:
    with _TASK_QUEUE_LOCK, _task_queue_file_lock(ws):
        try:
            _recover_task_state(ws)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"Task-Recovery-Fehler: {type(exc).__name__}: {exc}")
        return _task_tool_impl(
            ws, action=action, task_id=task_id, title=title,
            description=description, priority=priority, deps=deps,
            status=status, note=note, limit=limit, offset=offset,
            snapshot=snapshot,
            requirements=requirements, acceptance_criteria=acceptance_criteria,
            source_request=source_request, assumptions=assumptions,
            open_questions=open_questions,
            criterion_id=criterion_id, evidence=evidence,
            evidence_run_id=evidence_run_id, evidence_step_id=evidence_step_id,
            subtasks=subtasks, replace_tasks=replace_tasks,
            replan_reason=replan_reason, context=context,
        )


# ------------------------------------------------------- Scheduler/Webhook

def _schedule_tool_impl(
    ws: Any, *, action: str = "list", name: str = "", every_seconds: int = 0,
    cron: str = "", payload: str = "", webhook_token: str = "", limit: int = 50,
    priority: str = "normal", deps: Any = "", min_ram_mb: int = 0,
    min_vram_mb: int = 0, max_runtime_seconds: int = 3600,
) -> tuple[bool, str]:
    """Zeit- und webhookgesteuerte Aufgaben (Registrierung + Faelligkeit)."""
    action = str(action or "list").strip().casefold()
    jobs = _load_persistent_records(ws, "schedule", "Zeitplan")
    now = time.time()
    try:
        if action in {"add", "create"}:
            if not name.strip():
                return _fail("Ein Name wird benoetigt.")
            interval = int(every_seconds or 0)
            if interval < 0:
                return _fail("every_seconds muss positiv sein.")
            try:
                ram_budget = int(min_ram_mb)
                vram_budget = int(min_vram_mb)
                runtime_budget = int(max_runtime_seconds)
            except (TypeError, ValueError, OverflowError):
                return _fail("Resource budget muss aus ganzen Zahlen bestehen.")
            if (ram_budget < 0 or ram_budget > 262144
                    or vram_budget < 0 or vram_budget > 262144
                    or runtime_budget < 1 or runtime_budget > 86400):
                return _fail(
                    "Resource budget ausserhalb der Grenzen: RAM/VRAM 0-262144 MiB, "
                    "Laufzeit 1-86400 Sekunden."
                )
            if not every_seconds and not cron and not webhook_token:
                return _fail("every_seconds, cron oder webhook_token wird benoetigt.")
            if cron and not _valid_cron(cron):
                return _fail("Cron-Ausdruck ist ungueltig; erwartet werden 5 Felder mit gueltigen Werten und Schrittweiten.")
            priority_name = str(priority or "normal").strip().casefold()
            if priority_name not in PRIORITIES:
                return _fail(
                    "Unbekannte Schedule-Prioritaet. Erlaubt: low, normal, high, critical."
                )
            if deps in (None, "", []):
                parsed_deps = []
            else:
                parsed_deps = _json_arg(deps, None)
                if not isinstance(parsed_deps, list) or len(parsed_deps) > 50:
                    return _fail("deps muss eine JSON-Liste mit maximal 50 Task-IDs sein.")
                parsed_deps = list(dict.fromkeys(str(value).strip() for value in parsed_deps))
                if any(not value for value in parsed_deps):
                    return _fail("deps enthaelt eine leere Task-ID.")
                existing_tasks = _load_persistent_records(ws, "tasks", "Aufgabenqueue")
                missing = [
                    value for value in parsed_deps
                    if not isinstance(existing_tasks.get(value), dict)
                ]
                if missing:
                    return _fail("Unbekannte Schedule-Abhaengigkeit(en): " + ", ".join(missing))
                terminal = [
                    value for value in parsed_deps
                    if existing_tasks[value].get("status") in {"failed", "cancelled"}
                ]
                if terminal:
                    return _fail(
                        "Schedule-Abhaengigkeit(en) sind fehlgeschlagen oder abgebrochen: "
                        + ", ".join(terminal)
                    )
            key = _schedule_key(name)
            if key in jobs:
                return _fail(f"Schedule '{key}' existiert bereits.")
            jobs[key] = {
                "name": name[:200], "every_seconds": interval,
                "cron": cron[:100], "payload": payload[:4000],
                "webhook_token": webhook_token[:200], "created": now,
                "priority": priority_name, "deps": parsed_deps,
                "min_ram_mb": ram_budget, "min_vram_mb": vram_budget,
                "max_runtime_seconds": runtime_budget,
                "next_run": now + max(1, interval or 3600),
                "fired": 0,
            }
            _save(ws, "schedule", jobs)
            return _ok(f"Schedule '{key}' angelegt.")
        if action in {"list", "get"}:
            rows = [{
                "name": key,
                "next": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(v.get("next_run", 0)))),
                "every": str(v.get("every_seconds", 0)),
                "cron": str(v.get("cron", "")),
                "webhook": "ja" if v.get("webhook_token") else "nein",
                "priority": str(v.get("priority", "normal")),
                "deps": ", ".join(str(value) for value in v.get("deps", [])),
                "RAM MiB": str(v.get("min_ram_mb", 0)),
                "VRAM MiB": str(v.get("min_vram_mb", 0)),
                "Laufzeit s": str(v.get("max_runtime_seconds", 3600)),
                "fired": str(v.get("fired", 0)),
            } for key, v in sorted(jobs.items())][:max(1, min(int(limit or 50), 300))]
            return _ok(_fmt_table(rows, [
                "name", "next", "every", "cron", "webhook", "priority", "deps",
                "RAM MiB", "VRAM MiB", "Laufzeit s", "fired",
            ]))
        if action in {"remove", "delete"}:
            key = _schedule_key(name)
            if key not in jobs:
                return _fail(f"Unbekanntes Schedule: {name}")
            jobs.pop(key)
            _save(ws, "schedule", jobs)
            return _ok(f"Schedule {key} entfernt.")
        if action in {"due", "tick", "poll"}:
            due = []
            minute = time.strftime("%Y%m%d%H%M", time.localtime(now))
            tasks = _load_persistent_records(ws, "tasks", "Aufgabenqueue")
            created_task = False
            for key, job in jobs.items():
                every = int(job.get("every_seconds", 0) or 0)
                cron_due = bool(job.get("cron")) \
                    and job.get("last_fire_minute") != minute \
                    and _cron_matches(str(job.get("cron")), now)
                previous_next_run = float(job.get("next_run", 0))
                interval_due = bool(every) and previous_next_run <= now
                if not cron_due and not interval_due:
                    continue
                payload_text = str(job.get("payload", ""))
                occurrence = (
                    f"{key}:cron:{minute}" if cron_due
                    else f"{key}:interval:{previous_next_run:.6f}"
                )
                existing = next((
                    (task_id, task) for task_id, task in tasks.items()
                    if isinstance(task, dict)
                    and task.get("schedule_occurrence") == occurrence
                ), None)
                if existing:
                    task_id, task = existing
                    recovered = True
                else:
                    task_id = _next_id(tasks, "S")
                    task = {
                        "title": f"Schedule: {job.get('name') or key}"[:400],
                        "description": payload_text[:4000],
                        "priority": PRIORITIES.get(str(job.get("priority", "normal")), 1),
                        "priority_name": str(job.get("priority", "normal")),
                        "deps": [str(value) for value in job.get("deps", [])],
                        "schedule_min_ram_mb": int(job.get("min_ram_mb", 0) or 0),
                        "schedule_min_vram_mb": int(job.get("min_vram_mb", 0) or 0),
                        "schedule_max_runtime_seconds": int(
                            job.get("max_runtime_seconds", 3600) or 3600
                        ),
                        "status": "todo", "note": "via Scheduler",
                        "history": ["created by schedule"],
                        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "schedule_occurrence": occurrence,
                        "schedule_next_run": now + every if every else None,
                    }
                    tasks[task_id] = task
                    created_task = True
                    recovered = False
                due.append({
                    "name": key, "payload": payload_text, "task_id": task_id,
                    "recovered": recovered,
                })
                if every:
                    job["next_run"] = float(task.get("schedule_next_run") or now + every)
                if cron_due:
                    job["last_fire_minute"] = minute
                job["fired"] = int(job.get("fired", 0)) + 1
            if due:
                if created_task:
                    _save(ws, "tasks", tasks)
                _save(ws, "schedule", jobs)
            return _ok(json.dumps(due, ensure_ascii=False, indent=2) if due
                       else "Keine faelligsten Aufgaben.")
        if action == "webhook":
            matches = [k for k, v in jobs.items() if v.get("webhook_token") == webhook_token]
            if not matches:
                return _fail("Kein passender Webhook-Token registriert.")
            tasks = _load_persistent_records(ws, "tasks", "Aufgabenqueue")
            key = _next_id(tasks, "W")
            tasks[key] = {
                "title": f"Webhook: {matches[0]}"[:400],
                "description": payload[:4000], "priority": 2,
                "priority_name": "high", "deps": [], "status": "todo",
                "note": "via /api/webhook", "history": ["created by webhook"],
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            _save(ws, "tasks", tasks)
            return _ok(f"Webhook-Aufgabe {key} in die Queue gestellt.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Scheduler-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Scheduler-Aktion: {action}")


def schedule_tool(
    ws: Any, *, action: str = "list", name: str = "", every_seconds: int = 0,
    cron: str = "", payload: str = "", webhook_token: str = "", limit: int = 50,
    priority: str = "normal", deps: Any = "", min_ram_mb: int = 0,
    min_vram_mb: int = 0, max_runtime_seconds: int = 3600,
) -> tuple[bool, str]:
    with _TASK_QUEUE_LOCK, _task_queue_file_lock(ws):
        try:
            _recover_task_state(ws)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"Scheduler-Recovery-Fehler: {type(exc).__name__}: {exc}")
        return _schedule_tool_impl(
            ws, action=action, name=name, every_seconds=every_seconds,
            cron=cron, payload=payload, webhook_token=webhook_token, limit=limit,
            priority=priority, deps=deps, min_ram_mb=min_ram_mb,
            min_vram_mb=min_vram_mb, max_runtime_seconds=max_runtime_seconds,
        )


# ---------------------------------------------------------- Workflow-Engine

def workflow_tool(
    ws: Any, *, action: str = "list", name: str = "", steps: Any = "",
    allow_missing: bool = False, limit: int = 50,
) -> tuple[bool, str]:
    """Deklarative Workflows mit validierten 1-basierten Schritt-Abhaengigkeiten."""
    action = str(action or "list").strip().casefold()
    flows = _load_persistent_records(ws, "workflows", "Workflow-Speicher")
    try:
        if action in {"add", "create", "save"}:
            if allow_missing:
                return _fail(
                    "allow_missing ist nicht erlaubt: Workflows duerfen nur "
                    "freigegebene read-only Schritte enthalten."
                )
            parsed = _json_arg(steps, [])
            if not isinstance(parsed, list) or not parsed:
                return _fail("steps muss eine nicht leere Liste sein.")
            if len(parsed) > 100:
                return _fail("Ein Workflow darf maximal 100 Schritte enthalten.")
            clean = []
            for step in parsed:
                if not isinstance(step, dict) or not step.get("tool"):
                    return _fail("Jeder Schritt braucht 'tool' und optional 'args'.")
                tool = str(step["tool"]).strip()
                args = step["args"] if "args" in step else {}
                if not isinstance(args, dict):
                    return _fail("args muss pro Workflow-Schritt ein Objekt sein.")
                if not _workflow_step_allowed(tool, args):
                    return _fail(f"Tool '{tool}' ist nicht in der Workflow-Whitelist "
                                 "oder die Aktion ist mutierend.")
                clean.append({"tool": tool, "args": args,
                              "depends_on": step.get("depends_on", [])})
            _, dependency_error = _workflow_step_order(clean)
            if dependency_error:
                return _fail(dependency_error)
            flows[name or f"flow-{len(flows) + 1}"] = {"steps": clean, "created": time.time()}
            _save(ws, "workflows", flows)
            return _ok(f"Workflow gespeichert mit {len(clean)} Schritten.")
        if action in {"list", "get"}:
            rows = [{"name": key, "steps": str(len(v.get("steps", [])))}
                    for key, v in sorted(flows.items())][:max(1, min(int(limit or 50), 300))]
            text = _fmt_table(rows, ["name", "steps"])
            if name and name in flows:
                text += "\n" + json.dumps(flows[name]["steps"], ensure_ascii=False, indent=2)
            return _ok(text)
        if action in {"remove", "delete"}:
            if name not in flows:
                return _fail(f"Unbekannter Workflow: {name}")
            flows.pop(name)
            _save(ws, "workflows", flows)
            return _ok(f"Workflow {name} entfernt.")
        if action == "run":
            if name not in flows:
                return _fail(f"Unbekannter Workflow: {name}")
            from tools import run_tool

            saved_steps = flows[name]["steps"]
            order, dependency_error = _workflow_step_order(saved_steps)
            if dependency_error:
                return _fail(dependency_error)
            outputs = []
            for step_index in order or []:
                index = step_index + 1
                step = saved_steps[step_index]
                tool = str(step.get("tool", ""))
                args = step.get("args", {})
                if not isinstance(args, dict):
                    return _fail(f"[{index}] {tool}: args muss ein Objekt sein.")
                if not _workflow_step_allowed(tool, args):
                    return _fail(f"[{index}] {tool}: nicht mehr in der Workflow-Whitelist.")
                ok, text = run_tool(ws, tool, args)
                outputs.append(f"[{index}] {step['tool']}: {'OK' if ok else 'FEHLER'}\n{text[:3000]}")
                if not ok:
                    return _fail("\n\n".join(outputs))
            return _ok("\n\n".join(outputs))
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Workflow-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Workflow-Aktion: {action}")


def parallel_tool(
    ws: Any, *, calls: Any = "", limit: int = 8, context: Any = None,
) -> tuple[bool, str]:
    """Fuehrt mehrere read-only Werkzeugaufrufe parallel aus."""
    parsed = _json_arg(calls, [])
    if not isinstance(parsed, list) or not parsed:
        return _fail("calls muss eine Liste von {tool, args} sein.")
    if len(parsed) > 20:
        return _fail("Maximal 20 parallele Aufrufe.")
    from tools import READONLY_PARALLEL_TOOLS, run_tool

    # Ein Tool kann mutierende Aktionen haben, obwohl seine Leseaktionen
    # parallel sicher sind. Deshalb zusaetzlich die Aktion pruefen.
    # `sandbox_tool(check)` schreibt ein Audit-Ereignis und ist hier bewusst
    # nicht enthalten: parallele Checks wuerden sich gegenseitig ueberschreiben.
    readonly_actions = READONLY_ACTIONS_BY_TOOL

    jobs = []
    for call in parsed:
        if not isinstance(call, dict):
            return _fail("Ungueltiger Aufruf in calls.")
        tool = str(call.get("tool", "")).strip()
        if tool not in READONLY_PARALLEL_TOOLS:
            return _fail(f"Tool '{tool}' ist nicht read-only und darf nicht parallel laufen.")
        args = call.get("args") or {}
        if not isinstance(args, dict):
            return _fail(f"Ungueltige args fuer '{tool}' in calls: Objekt erwartet.")
        allowed = readonly_actions.get(tool)
        if allowed is not None:
            action = readonly_action(tool, args)
            if action not in allowed:
                return _fail(
                    f"Aktion '{action or '-'}' von '{tool}' ist nicht read-only "
                    "und darf nicht parallel laufen."
                )
        jobs.append((tool, args))

    cancel_event = getattr(context, "cancel_event", None)

    def execute(indexed_job: tuple[int, tuple[str, Any]]) -> dict[str, Any]:
        index, job = indexed_job
        tool, args = job
        if cancel_event is not None and cancel_event.is_set():
            return {
                "index": index, "tool": tool, "status": "cancelled", "data": None,
                "error": {
                    "code": "CANCELLED",
                    "cause": "Wegen des Abbruchsignals nicht mehr gestartet.",
                },
            }
        try:
            ok, text = run_tool(ws, tool, args, context=context)
            if ok:
                return {
                    "index": index, "tool": tool, "status": "succeeded",
                    "data": str(text), "error": None,
                }
            return {
                "index": index, "tool": tool, "status": "failed", "data": None,
                "error": {"code": "TOOL_FAILED", "cause": str(text)},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "index": index, "tool": tool, "status": "failed", "data": None,
                "error": {
                    "code": "TOOL_EXCEPTION",
                    "cause": f"{type(exc).__name__}: {exc}",
                },
            }

    with ThreadPoolExecutor(max_workers=max(1, min(int(limit or 8), 16))) as pool:
        results = list(pool.map(execute, enumerate(jobs)))
    payload: dict[str, Any] = {
        "status": "succeeded" if all(row["status"] == "succeeded" for row in results)
        else "failed",
        "results": results,
    }

    def encoded_payload() -> str:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    output = encoded_payload()
    while len(output) > MAX_RESULT:
        candidates: list[tuple[int, dict[str, Any], str]] = []
        for row in results:
            if isinstance(row.get("data"), str) and row["data"]:
                candidates.append((len(row["data"]), row, "data"))
            error = row.get("error")
            if isinstance(error, dict) and isinstance(error.get("cause"), str) and error["cause"]:
                candidates.append((len(error["cause"]), error, "cause"))
        if not candidates:
            break
        _length, owner, key = max(candidates, key=lambda item: item[0])
        original = owner[key]
        excess = max(128, len(output) - MAX_RESULT)
        owner[key] = original[:max(0, len(original) - excess)]
        owner["truncated"] = True
        output = encoded_payload()
    return (_ok if payload["status"] == "succeeded" else _fail)(output)


# --------------------------------------------------------- Plugin-Manager

def plugin_tool(
    ws: Any, *, action: str = "list", name: str = "", manifest: Any = "",
) -> tuple[bool, str]:
    """Deklarativer Plugin-Manager (Workflows + Env + Tool-Freigaben)."""
    action = str(action or "list").strip().casefold()
    plugins = _load_persistent_records(ws, "plugins", "Plugin-Speicher")
    try:
        if action in {"install", "add", "create"}:
            data = _json_arg(manifest, {})
            if not isinstance(data, dict) or not name:
                return _fail("name und ein JSON-Manifest werden benoetigt.")
            key = re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:80]
            tools = data.get("tools") or []
            if not isinstance(tools, list) or any(str(t) not in WORKFLOW_SAFE_TOOLS for t in tools):
                return _fail("Das Manifest enthaelt unbekannte Tool-Namen.")
            plugins[key] = {
                "name": name[:200], "enabled": True,
                "description": str(data.get("description", ""))[:1000],
                "tools": [str(t) for t in tools][:100],
                "workflow": str(data.get("workflow", "")),
                "env": data.get("env") if isinstance(data.get("env"), dict) else {},
                "installed": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            _save(ws, "plugins", plugins)
            return _ok(f"Plugin '{key}' installiert.")
        if action in {"list", "get"}:
            rows = [{"name": k, "enabled": "ja" if v.get("enabled") else "nein",
                     "tools": str(len(v.get("tools", []))),
                     "description": str(v.get("description", ""))[:48]}
                    for k, v in sorted(plugins.items())]
            return _ok(_fmt_table(rows, ["name", "enabled", "tools", "description"]))
        if name not in plugins:
            return _fail(f"Unbekanntes Plugin: {name}")
        if action in {"enable", "disable"}:
            plugins[name]["enabled"] = action == "enable"
            _save(ws, "plugins", plugins)
            return _ok(f"Plugin {name}: {'aktiviert' if action == 'enable' else 'deaktiviert'}.")
        if action in {"remove", "uninstall", "delete"}:
            plugins.pop(name)
            _save(ws, "plugins", plugins)
            return _ok(f"Plugin {name} entfernt.")
        if action == "run" and plugins[name].get("enabled"):
            flow = plugins[name].get("workflow")
            if not flow:
                return _fail("Das Plugin definiert keinen Workflow.")
            return workflow_tool(ws, action="run", name=flow)
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Plugin-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Plugin-Aktion: {action}")


# ----------------------------------------------------------- Agentenprofile

def profile_tool(
    ws: Any, *, action: str = "list", name: str = "", profile: Any = "",
) -> tuple[bool, str]:
    """Wiederverwendbare Agentenprofile (Modell, Parameter, Tools, Prompt)."""
    action = str(action or "list").strip().casefold()
    profiles = _load_persistent_records(ws, "profiles", "Profil-Speicher")
    try:
        if action in {"add", "create", "save"}:
            data = _json_arg(profile, {})
            if not name or not isinstance(data, dict):
                return _fail("name und ein Profil-JSON werden benoetigt.")
            key = re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:80]
            profiles[key] = {
                "name": name[:200],
                "model": str(data.get("model", ""))[:200],
                "reviewer_model": str(data.get("reviewer_model", ""))[:200],
                "temperature": float(data.get("temperature", 0.6)),
                "num_ctx": int(data.get("num_ctx", 32768)),
                "thinking_depth": str(data.get("thinking_depth", "normal")),
                "tools": [str(t) for t in data.get("tools", [])][:100]
                if isinstance(data.get("tools"), list) else [],
                "prompt": str(data.get("prompt", ""))[:8000],
            }
            _save(ws, "profiles", profiles)
            return _ok(f"Profil '{key}' gespeichert.")
        if action in {"list", "get"}:
            rows = [{"name": k, "model": str(v.get("model", "")),
                     "thinking": str(v.get("thinking_depth", "normal")),
                     "tools": str(len(v.get("tools", [])))}
                    for k, v in sorted(profiles.items())]
            text = _fmt_table(rows, ["name", "model", "thinking", "tools"])
            if name and name in profiles:
                text += "\n" + json.dumps(profiles[name], ensure_ascii=False, indent=2)
            return _ok(text)
        if name not in profiles:
            return _fail(f"Unbekanntes Profil: {name}")
        if action in {"remove", "delete"}:
            profiles.pop(name)
            _save(ws, "profiles", profiles)
            return _ok(f"Profil {name} entfernt.")
        if action == "apply":
            return _ok(json.dumps(profiles[name], ensure_ascii=False, indent=2)
                       + "\nProfilzwerte duerfen in der UI oder beim Chat-Aufruf "
                         "uebernommen werden.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Profil-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Profil-Aktion: {action}")


# ----------------------------------------------------------- Kostenmanager

def cost_tool(
    ws: Any, *, action: str = "report", model: str = "", prompt_tokens: int = 0,
    completion_tokens: int = 0, price_in: float = -1.0, price_out: float = -1.0,
    limit: int = 30,
) -> tuple[bool, str]:
    """Token-/Kostenbuchhaltung mit konfigurierbarem Preis pro 1M Token."""
    action = str(action or "report").strip().casefold()
    try:
        if action in {"price", "set_price"}:
            prices = _load_persistent_records(ws, "pricing", "Preisdaten")
            if not model:
                return _fail("model wird benoetigt.")
            prices[model] = {
                "in": max(0.0, float(price_in)), "out": max(0.0, float(price_out)),
            }
            _save(ws, "pricing", prices)
            return _ok(f"Preis fuer {model}: {prices[model]['in']} / {prices[model]['out']} USD pro 1M.")
        if action in {"record", "add"}:
            prices = _load_persistent_records(ws, "pricing", "Preisdaten")
            ledger = _load_persistent_list(ws, "cost_ledger", "Kostenledger")
            if not model:
                return _fail("model wird benoetigt.")
            entry = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "model": model,
                "prompt_tokens": max(0, int(prompt_tokens)),
                "completion_tokens": max(0, int(completion_tokens)),
            }
            rate = prices.get(model)
            entry["cost_usd"] = round(
                (entry["prompt_tokens"] * rate["in"]
                 + entry["completion_tokens"] * rate["out"]) / 1_000_000, 6,
            ) if rate else None
            ledger.append(entry)
            _save(ws, "cost_ledger", ledger[-5000:])
            return _ok(f"Verbrauch erfasst: {entry}")
        if action in {"report", "list", "summary"}:
            ledger = _load_persistent_list(ws, "cost_ledger", "Kostenledger")
            totals: dict[str, dict[str, float]] = {}
            for row in ledger[-max(1, min(int(limit or 30), 1000)):]:
                item = totals.setdefault(str(row.get("model", "?")), {
                    "prompt": 0, "completion": 0, "cost": 0.0, "calls": 0,
                })
                item["prompt"] += int(row.get("prompt_tokens", 0))
                item["completion"] += int(row.get("completion_tokens", 0))
                item["cost"] += float(row.get("cost_usd") or 0)
                item["calls"] += 1
            rows = [{"model": key, "calls": str(int(v["calls"])),
                     "prompt": str(int(v["prompt"])), "completion": str(int(v["completion"])),
                     "usd": f"{v['cost']:.6f}"} for key, v in sorted(totals.items())]
            text = _fmt_table(rows, ["model", "calls", "prompt", "completion", "usd"])
            return _ok(text + "\nHinweis: Ohne hinterlegten Preis bleibt cost=0 und ist keine echte Rechnung.")
        if action in {"reset", "clear"}:
            _load_persistent_list(ws, "cost_ledger", "Kostenledger")
            _save(ws, "cost_ledger", [])
            return _ok("Kostenledger geleert.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Kosten-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Kosten-Aktion: {action}")


# ------------------------------------------------------ Qualitaet und Tests

def quality_tool(
    ws: Any, *, action: str = "lint", path: str = ".", apply: bool = False,
    timeout: int = 120,
) -> tuple[bool, str]:
    """Lint, Format, Security-Scan, Coverage und Profiling - ohne Fake-Ergebnisse."""
    action = str(action or "lint").strip().casefold()
    target = ws.resolve(path)
    try:
        if action in {"python_syntax", "syntax", "compile"}:
            paths = [target] if target.is_file() else list(target.rglob("*.py"))
            bad = []
            for candidate in paths[:2000]:
                try:
                    compile(candidate.read_bytes(), str(candidate), "exec")
                except (SyntaxError, ValueError) as exc:
                    bad.append(f"{_rel(ws, candidate)}: {exc}")
            return _ok(f"{len(paths)} Python-Dateien geprueft, {len(bad)} Fehler.\n"
                       + "\n".join(bad[:100]))
        if action in {"lint", "format", "security", "coverage", "profile"}:
            commands = {
                "lint": ["ruff", "check", str(target)],
                "format": ["ruff", "format", *([] if apply else ["--check"]), str(target)],
                "security": ["bandit", "-r", str(target)],
                "coverage": ["python", "-m", "pytest", "--cov", str(target), "-q"],
                "profile": ["python", "-m", "cProfile", "-s", "cumtime", str(target)],
            }
            import shutil as _shutil
            cmd = commands[action]
            if not _shutil.which(cmd[0]):
                return _ok(
                    f"'{cmd[0]}' ist nicht installiert. Qualitaetspruefung nicht ausgefuehrt "
                    f"(kein Fake-Ergebnis). Installationsbeispiel: pip install {cmd[0]}"
                )
            out = _run(cmd, cwd=ws.root, timeout=timeout)
            return _ok(f"{action}:\n{out[:MAX_RESULT]}")
        if action in {"secrets", "secret_scan"}:
            patterns = (
                (r"(?i)(api[_-]?key|secret|token|password)\s*=\s*[\"'][A-Za-z0-9_\-]{16,}[\"']",
                 "moeglicher hartcodierter Secret"),
                (r"shell\s*=\s*True", "subprocess mit shell=True"),
                (r"\beval\s*\(", "eval() verwendet"),
                (r"\bexec\s*\(", "exec() verwendet"),
            )
            hits = []
            paths = [target] if target.is_file() else list(target.rglob("*"))
            for candidate in paths[:3000]:
                if not candidate.is_file() or candidate.suffix.casefold() not in {
                        ".py", ".js", ".mjs", ".ts", ".json", ".env", ".yml", ".yaml"}:
                    continue
                try:
                    text = candidate.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for number, line in enumerate(text.splitlines(), 1):
                    for pattern, label in patterns:
                        if re.search(pattern, line):
                            hits.append(f"{_rel(ws, candidate)}:{number}: {label}")
            return _ok(f"Heuristik: {len(hits)} Treffer (Hypothesen, keine verifizierten Facts).\n"
                       + "\n".join(hits[:200]))
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Qualitaetsfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Qualitaets-Aktion: {action}")
