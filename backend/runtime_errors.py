"""Structured, secret-aware runtime failure context for coding tools."""
from __future__ import annotations

import json
import platform
import re
import sys
from pathlib import Path
from typing import Any

_SCHEMA = "infliction.runtime-error.v1"
_SECRET_NAME = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret|authorization|credential|bearer|token)"
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret|authorization|credential|bearer|token)\b\s*[=:]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_SECRET_OPTION_VALUE = re.compile(
    r"(?i)(--?(?:api[-_]?key|api[-_]?token|access[-_]?token|refresh[-_]?token|"
    r"client[-_]?secret|password|passwd|secret|authorization|credential|bearer|token)"
    r"(?:=|\s+))(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_URL_CREDENTIALS = re.compile(r"(?i)(://)[^/@\s:]+:[^/@\s]+@")
_EXCEPTION_LINE = re.compile(
    r"^\s*(?:Unhandled exception\.\s*)?(?:Exception in thread \"[^\"]+\"\s+)?"
    r"(?P<type>[A-Za-z_$][\w.$]*(?:Error|Exception|Panic|Fault|SystemExit))"
    r"(?::\s*(?P<message>.*))?$"
)
_LOCATION_PATTERNS = (
    ("python", re.compile(r"File \"(?P<path>[^\"]+)\", line (?P<line>\d+)")),
    ("dotnet", re.compile(r"\bin (?P<path>(?:[A-Za-z]:)?[^()\r\n]+?):line (?P<line>\d+)\b")),
    ("node", re.compile(
        r"(?P<path>(?:[A-Za-z]:)?[^()\r\n]*?\.(?:[cm]?js|jsx|mjs|ts|tsx))"
        r":(?P<line>\d+):(?P<column>\d+)"
    )),
    ("jvm", re.compile(r"\((?P<path>[^():\r\n]+\.(?:java|kt|scala)):(?P<line>\d+)\)")),
    ("native", re.compile(
        r"(?P<path>(?:[A-Za-z]:)?[^:\r\n]+\.(?:rs|go|c|cc|cpp|h|hpp))"
        r":(?P<line>\d+):(?P<column>\d+)(?=[:\s])"
    )),
)


def _redact_text(value: str, *, limit: int = 1200) -> str:
    text = _SECRET_OPTION_VALUE.sub(r"\1<redacted>", str(value))
    text = _SECRET_ASSIGNMENT.sub(r"\1<redacted>", text)
    text = _URL_CREDENTIALS.sub(r"\1<redacted>@", text)
    return text[:limit]


def _is_secret_argument_name(value: str) -> bool:
    candidate = value.strip()
    if "=" in candidate:
        candidate = candidate.partition("=")[0]
    else:
        candidate = candidate.lstrip("-/")
    return bool(candidate and _SECRET_NAME.search(candidate))


def _safe_arguments(arguments: list[str] | tuple[str, ...]) -> list[str]:
    result: list[str] = []
    total_chars = 0
    redact_next = False
    for item in list(arguments)[:64]:
        value = _redact_text(str(item), limit=256)
        if redact_next:
            value = "<redacted>"
            redact_next = False
        elif "=" in value:
            key, _separator, _secret_value = value.partition("=")
            if _is_secret_argument_name(key):
                value = key[:120] + "=<redacted>"
        if len(result) >= 16 or total_chars + len(value) > 4096:
            result.append("<additional arguments omitted>")
            break
        result.append(value)
        total_chars += len(value)
        if _is_secret_argument_name(value) and "=" not in value:
            redact_next = True
    else:
        if redact_next:
            result.append("<redacted>")
    return result


def _safe_input(value: Any, key: str = "", depth: int = 0) -> Any:
    if depth > 4:
        return "<nested value omitted>"
    if _SECRET_NAME.search(key):
        return "<redacted>"
    if isinstance(value, dict):
        return {
            str(name)[:120]: _safe_input(child, str(name), depth + 1)
            for name, child in list(value.items())[:64]
        }
    if isinstance(value, (list, tuple)):
        return [_safe_input(child, key, depth + 1) for child in list(value)[:64]]
    if isinstance(value, str):
        return _redact_text(value, limit=1200)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_text(str(value), limit=512)


def _display_path(raw: str, workspace_root: str | Path) -> str:
    value = raw.strip().strip("\"'")
    if value.startswith("file://"):
        value = value[7:]
    try:
        candidate = Path(value).resolve(strict=False)
        root = Path(workspace_root).resolve(strict=False)
        relative = candidate.relative_to(root)
        return relative.as_posix()
    except (OSError, ValueError, RuntimeError):
        cleaned = value.replace("\\", "/")
        if re.match(r"^[A-Za-z]:/", cleaned) or cleaned.startswith("/"):
            return Path(cleaned).name or "<external>"
        return cleaned[:240]


def _exception_details(output: str) -> dict[str, str] | None:
    lines = [line.strip() for line in output.splitlines()]
    for line in reversed(lines[-400:]):
        match = _EXCEPTION_LINE.match(line)
        if match:
            return {
                "type": match.group("type")[:200],
                "message": _redact_text(match.group("message") or "", limit=1200),
            }
    for line in reversed(lines[-400:]):
        match = re.match(r"^\s*(?:panic|fatal error):\s*(.*)$", line, re.IGNORECASE)
        if match:
            return {"type": "panic", "message": _redact_text(match.group(1), limit=1200)}
    return None


def _source_locations(output: str, workspace_root: str | Path) -> list[dict[str, Any]]:
    found: list[tuple[int, dict[str, Any]]] = []
    seen: set[tuple[str, int, int | None]] = set()
    scan_text = output[-1_000_000:]
    for kind, pattern in _LOCATION_PATTERNS:
        for match in pattern.finditer(scan_text):
            path = _display_path(match.group("path"), workspace_root)
            try:
                line = int(match.group("line"))
                column = int(match.groupdict().get("column") or 0) or None
            except (TypeError, ValueError):
                continue
            key = (path, line, column)
            if key in seen:
                continue
            seen.add(key)
            row = {
                "path": path,
                "line": line,
                **({"column": column} if column is not None else {}),
                "format": kind,
            }
            found.append((match.start(), row))
    return [row for _position, row in sorted(found)[:20]]


def format_runtime_failure_context(
    *,
    system: str,
    action: str,
    workspace_root: str | Path,
    cwd: str | Path,
    executable: str,
    arguments: list[str] | tuple[str, ...],
    exit_code: int | None,
    timeout: int | float,
    elapsed_seconds: float,
    output: str,
    outcome: str = "exit",
    input_context: dict[str, Any] | None = None,
    output_truncated: bool = False,
) -> str:
    """Return bounded JSON with execution inputs and recognized source locations."""
    root = Path(workspace_root)
    cwd_display = _display_path(str(cwd), root)
    output_text = str(output or "")
    record = {
        "schema": _SCHEMA,
        "outcome": str(outcome)[:32],
        "runner": {
            "system": str(system)[:64],
            "action": str(action)[:32],
            "executable": Path(str(executable)).name[:160],
        },
        "host_environment": {
            "os": f"{platform.system()} {platform.release()}"[:160],
            "platform": sys.platform[:64],
            "infliction_python": platform.python_version(),
        },
        "working_directory": cwd_display,
        "inputs": _safe_input(input_context or {}),
        "command": {"arguments": _safe_arguments(arguments)},
        "exit_code": exit_code,
        "timeout_seconds": max(0, float(timeout)),
        "elapsed_seconds": round(max(0.0, float(elapsed_seconds)), 3),
        "output_chars": len(output_text),
        "output_truncated": bool(output_truncated),
        "exception": _exception_details(output_text),
        "locations": _source_locations(output_text, root),
    }
    def encode() -> str:
        return "RUNTIME_FAILURE_CONTEXT: " + json.dumps(
            record, ensure_ascii=False, separators=(",", ":"),
        )

    rendered = encode()
    if len(rendered) > 12_000:
        record["inputs"] = {"note": "inputs omitted: runtime context exceeded output budget"}
        record["command"]["arguments"] = record["command"]["arguments"][:16]
        record["locations"] = record["locations"][:10]
        if record["exception"]:
            record["exception"]["message"] = record["exception"]["message"][:300]
        rendered = encode()
    if len(rendered) > 12_000:
        record["command"]["arguments"] = record["command"]["arguments"][:8]
        record["locations"] = record["locations"][:5]
        record["working_directory"] = record["working_directory"][:200]
        record["runner"]["executable"] = record["runner"]["executable"][:80]
        if record["exception"]:
            record["exception"]["message"] = record["exception"]["message"][:120]
        rendered = encode()
    if len(rendered) > 12_000:
        record["command"]["arguments"] = []
        record["locations"] = []
        record["exception"] = None
        rendered = encode()
    return rendered
