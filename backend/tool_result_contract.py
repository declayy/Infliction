"""Normalize heterogeneous tool outputs without discarding source evidence."""
from __future__ import annotations

import json
import re
from typing import Any

_MAX_CAUSE_CHARS = 1200
_MAX_DIAGNOSTICS_CHARS = 2000
_DIAGNOSTIC_KEYS = (
    "details", "remediation", "recovery", "issues", "operation",
    "request_id", "trace_id", "hint",
)


def _find_error_object(output: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    attempts = 0
    for offset, char in enumerate(output[:100_000]):
        if char != "{":
            continue
        attempts += 1
        if attempts > 128:
            break
        try:
            value, _ = decoder.raw_decode(output[offset:offset + 64_000])
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(value, dict) and (
            value.get("success") is False
            or value.get("error_code")
            or isinstance(value.get("error"), (str, dict))
        ):
            return value
    return None


def _retryability(output: str) -> tuple[str, bool | None]:
    text = output.casefold()
    if any(term in text for term in (
        "permission denied", "approval denied", "forbidden", "invalid argument",
        "invalid input", "unknown tool", "unsupported action", "does not match its advertised",
    )):
        return "TOOL_REJECTED", False
    if any(term in text for term in (
        "did not time out", "didn't time out", "not timed out", "not a timeout",
        "no timeout occurred",
    )):
        return "TOOL_FAILED", None
    if any(term in text for term in (
        "timed out", "timeout", "temporarily unavailable", "temporary failure",
        "connection reset", "connection refused", "rate limit", "too many requests",
        "server busy", "try again later",
    )):
        return "TOOL_TIMEOUT" if "timeout" in text or "timed out" in text else "TRANSIENT_FAILURE", True
    return "TOOL_FAILED", None


def _bounded_diagnostics(value: dict[str, Any]) -> dict[str, Any]:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded) <= _MAX_DIAGNOSTICS_CHARS:
        return value
    return {
        "summary": encoded[:_MAX_DIAGNOSTICS_CHARS - 24],
        "truncated": True,
    }


def normalize_tool_result(tool_name: str, ok: bool, output: Any) -> dict[str, Any]:
    """Return {status, data, error}; unknown retryability stays explicitly unknown."""
    text = output if isinstance(output, str) else str(output)
    if ok:
        return {"status": "succeeded", "data": text, "error": None}

    payload = _find_error_object(text)
    error_payload = payload.get("error") if isinstance(payload, dict) else None
    nested = error_payload if isinstance(error_payload, dict) else {}
    explicit_code = (
        nested.get("code") or nested.get("error_code")
        or (payload or {}).get("error_code")
    ) if isinstance(payload, dict) else None
    inferred_code, inferred_retryable = _retryability(text)
    code = str(explicit_code or inferred_code).strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,79}", code):
        code = "TOOL_FAILED"
    code = re.sub(r"[^A-Za-z0-9]+", "_", code).strip("_").upper()

    cause = (
        nested.get("message") or nested.get("error")
        or (payload or {}).get("message") or (payload or {}).get("error_message")
        or (error_payload if isinstance(error_payload, str) else None)
    ) if isinstance(payload, dict) else None
    cause_text = str(cause if cause is not None else text).strip()[:_MAX_CAUSE_CHARS]

    retryable = nested.get("retryable")
    if not isinstance(retryable, bool) and isinstance(payload, dict):
        retryable = payload.get("retryable")
    if not isinstance(retryable, bool):
        retryable = inferred_retryable

    diagnostics: dict[str, Any] = {"tool": str(tool_name or "")[:120]}
    if isinstance(payload, dict):
        for key in _DIAGNOSTIC_KEYS:
            if key in nested:
                diagnostics[key] = nested[key]
            elif key in payload:
                diagnostics[key] = payload[key]
    return {
        "status": "failed",
        "data": None,
        "error": {
            "code": code,
            "cause": cause_text,
            "retryable": retryable,
            "retryability": (
                "retryable" if retryable is True
                else "not_retryable" if retryable is False else "unknown"
            ),
            "diagnostics": _bounded_diagnostics(diagnostics),
        },
    }
