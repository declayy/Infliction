"""Classify observed run failures and attach explicit, confidence-labeled assessments."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_LIMIT = 200


def _text(event: dict[str, Any]) -> str:
    return " ".join(str(event.get(key) or "") for key in (
        "text", "detail", "output_preview", "error", "message",
    )).strip()[:5000]


def _category(text: str, event: dict[str, Any]) -> str:
    explicit = str(event.get("error_category") or event.get("category") or "").casefold()
    if explicit in {"timeout", "tool_schema", "unavailable", "network", "permission",
                    "path", "data_format", "resource", "model", "unknown"}:
        return explicit
    value = text.casefold()
    if re.search(r"timeout|timed out|zeitlimit|zeitüberschreitung|zeitueberschreitung", value):
        return "timeout"
    if re.search(r"json|schema|invalid argument|ungültige argument|ungueltige argument|unknown tool|unbekanntes tool", value):
        return "data_format" if re.search(r"json|array|object|dict", value) else "tool_schema"
    if re.search(r"not available|unavailable|no app is open|nicht verfügbar|nicht verfuegbar", value):
        return "unavailable"
    if re.search(r"connection|network|dns|http|socket|verbindung|netzwerk", value):
        return "network"
    if re.search(r"permission|access denied|unauthorized|forbidden|zugriff verweigert|berechtigung", value):
        return "permission"
    if re.search(r"no such file|file not found|path|datei nicht gefunden|pfad", value):
        return "path"
    if re.search(r"out of memory|memory pressure|resource|insufficient|ram|vram|speicher", value):
        return "resource"
    if re.search(r"model|provider|inference|modell|anbieter", value):
        return "model"
    return "unknown"


def _decode_object(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def classify_error_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """Return a structured failure record; successful events return None."""
    name = str(event.get("event") or "").casefold()
    failed = (
        name in {"agent_error", "error"}
        or (name == "tool_finished" and (event.get("ok") is False or str(event.get("status") or "").casefold() == "failed"))
        or (name == "run_finished" and str(event.get("status") or "").casefold() == "failed")
    )
    if not failed:
        return None
    summary = _text(event) or f"{name} reported a failure"
    tool_name = str(event.get("tool_name") or "")[:120]
    category = _category(summary, event)
    signature_source = "|".join((category, tool_name.casefold(), re.sub(r"\s+", " ", summary.casefold())))
    signature = hashlib.sha256(signature_source.encode("utf-8", errors="replace")).hexdigest()[:16]
    args = event.get("arguments")
    reproduction = {
        key: str(event.get(key) or "")[:2000]
        for key in ("run_id", "task_id", "step_id", "tool_name")
        if event.get(key)
    }
    if args:
        reproduction["arguments"] = str(args)[:2000]
    return {
        "run_id": str(event.get("run_id") or ""),
        "task_id": str(event.get("task_id") or ""),
        "step_id": str(event.get("step_id") or ""),
        "created_at": event.get("created_at", 0),
        "event": name,
        "tool_name": tool_name,
        "summary": summary[:1200],
        "category": category,
        "signature": signature,
        "cause_status": str(event.get("cause_status") or "unassessed"),
        "environment": _decode_object(event.get("environment")),
        "reproduction_context": reproduction,
    }


def collect_error_history(
    events: list[dict[str, Any]], *, query: str = "", category: str = "", limit: int = 50,
) -> list[dict[str, Any]]:
    assessments: dict[tuple[str, str], dict[str, Any]] = {}
    for event in events:
        if str(event.get("event") or "").casefold() != "error_assessment":
            continue
        key = (str(event.get("run_id") or ""), str(event.get("step_id") or ""))
        if key not in assessments or float(event.get("created_at") or 0) >= float(assessments[key].get("created_at") or 0):
            assessments[key] = event

    rows = []
    failed_runs_with_specific: set[str] = set()
    for event in events:
        row = classify_error_event(event)
        if row is None:
            continue
        if row["event"] == "run_finished":
            continue
        failed_runs_with_specific.add(row["run_id"])
        assessment = assessments.get((row["run_id"], row["step_id"]))
        if assessment:
            row.update({key: assessment[key] for key in (
                "cause_status", "root_cause", "reproduction", "confidence", "assessment_source",
                "evidence",
            ) if key in assessment})
        rows.append(row)
    for event in events:
        if str(event.get("event") or "").casefold() != "run_finished" or str(event.get("status") or "").casefold() != "failed":
            continue
        if str(event.get("run_id") or "") in failed_runs_with_specific:
            continue
        row = classify_error_event(event)
        if row is not None:
            assessment = assessments.get((row["run_id"], row["step_id"]))
            if assessment:
                row.update({key: assessment[key] for key in (
                    "cause_status", "root_cause", "reproduction", "confidence", "assessment_source",
                    "evidence",
                ) if key in assessment})
            rows.append(row)

    needle = str(query or "").strip().casefold()
    wanted_category = str(category or "").strip().casefold()
    selected = [row for row in rows if
                (not wanted_category or row["category"] == wanted_category)
                and (not needle or needle in json.dumps(row, ensure_ascii=False, default=str).casefold())]
    try:
        cap = max(1, min(int(limit), _LIMIT))
    except (TypeError, ValueError, OverflowError):
        cap = 50
    selected.sort(key=lambda row: float(row.get("created_at") or 0), reverse=True)
    return selected[:cap]
