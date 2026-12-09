from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit


_LIMIT = 100
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_MSVC = re.compile(
    r"^\s*(?P<path>.+?)\((?P<line>\d+)(?:,(?P<column>\d+))?\):\s*"
    r"(?P<severity>fatal error|error|warning|note|info)\s*"
    r"(?P<code>[A-Za-z]+\d+)?\s*:\s*(?P<message>.*)$",
    re.IGNORECASE,
)
_GCC = re.compile(
    r"^\s*(?P<path>.+?):(?P<line>\d+):(?P<column>\d+):\s*"
    r"(?P<severity>fatal error|error|warning|note|info):\s*(?P<message>.*)$",
    re.IGNORECASE,
)
_JAVA = re.compile(
    r"^\s*(?P<path>.+?\.java):(?P<line>\d+):\s*"
    r"(?P<severity>error|warning):\s*(?P<message>.*)$",
    re.IGNORECASE,
)
_GO = re.compile(
    r"^\s*(?P<path>.+?\.go):(?P<line>\d+):(?P<column>\d+):\s*(?P<message>.+)$",
    re.IGNORECASE,
)
_MAVEN = re.compile(
    r"^\s*(?:\[(?P<level>ERROR|WARNING)\]\s*)?"
    r"(?P<path>.+?):\[(?P<line>\d+)(?:,(?P<column>\d+))?\]\s*(?P<message>.*)$",
    re.IGNORECASE,
)
_KOTLIN = re.compile(
    r"^\s*(?P<level>e|w):\s*(?P<path>.+?):\s*"
    r"\((?P<line>\d+)\s*,\s*(?P<column>\d+)\):\s*(?P<message>.*)$",
    re.IGNORECASE,
)
_RUST_HEADER = re.compile(
    r"^\s*(?P<severity>error|warning)(?:\[(?P<code>[A-Z]\d+)\])?:\s*(?P<message>.*)$",
    re.IGNORECASE,
)
_RUST_LOCATION = re.compile(r"^\s*-->\s+(?P<path>.+):(?P<line>\d+):(?P<column>\d+)\s*$")


def _number(value: str | None) -> int | None:
    try:
        parsed = int(value or "")
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _normalize_path(value: str) -> str:
    path = value.strip().strip("'\"")
    try:
        uri = urlsplit(path)
    except ValueError:
        return path[:1_000]
    if uri.scheme.casefold() == "file":
        decoded = unquote(uri.path)
        if uri.netloc and uri.netloc.casefold() != "localhost":
            path = f"//{uri.netloc}{decoded}"
        else:
            path = decoded
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
    return path[:1_000]


def parse_compiler_diagnostics(output: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    total = 0
    rust_pending: tuple[str, str | None, str] | None = None

    def add(path: str, line: str | None, column: str | None, severity: str,
            code: str | None, message: str, source: str) -> None:
        nonlocal total
        path = _normalize_path(path)
        severity = severity.casefold()
        if severity == "fatal error":
            severity = "error"
        record = {
            "path": path[:1_000],
            "line": _number(line),
            "column": _number(column),
            "severity": severity,
            "code": code[:160] if code else None,
            "source": source,
            "message": message.strip()[:800],
        }
        key = tuple(record.values())
        if key in seen:
            return
        if len(seen) < 10_000:
            seen.add(key)
        total += 1
        if len(rows) < _LIMIT:
            rows.append(record)

    for raw_line in str(output or "").splitlines():
        line = _ANSI_ESCAPE.sub("", raw_line).rstrip("\r\n")
        if rust_pending:
            location = _RUST_LOCATION.match(line)
            if location:
                severity, code, message = rust_pending
                add(location.group("path"), location.group("line"), location.group("column"),
                    severity, code, message, "rustc")
                rust_pending = None
                continue
            if _RUST_HEADER.match(line):
                rust_pending = None
        rust_header = _RUST_HEADER.match(line)
        if rust_header:
            rust_pending = (
                rust_header.group("severity"), rust_header.group("code"),
                rust_header.group("message"),
            )
            continue
        match = _MSVC.match(line)
        if match:
            add(match.group("path"), match.group("line"), match.group("column"),
                match.group("severity"), match.group("code"), match.group("message"), "msvc/tsc")
            continue
        match = _MAVEN.match(line)
        if match:
            level = (match.group("level") or "ERROR").casefold()
            add(match.group("path"), match.group("line"), match.group("column"),
                "warning" if level == "warning" else "error", None,
                match.group("message"), "maven")
            continue
        match = _KOTLIN.match(line)
        if match:
            add(match.group("path"), match.group("line"), match.group("column"),
                "warning" if match.group("level").casefold() == "w" else "error",
                None, match.group("message"), "kotlin")
            continue
        match = _GCC.match(line)
        if match:
            add(match.group("path"), match.group("line"), match.group("column"),
                match.group("severity"), None, match.group("message"), "gcc/clang")
            continue
        match = _JAVA.match(line)
        if match:
            add(match.group("path"), match.group("line"), None,
                match.group("severity"), None, match.group("message"), "javac")
            continue
        match = _GO.match(line)
        if match:
            add(match.group("path"), match.group("line"), match.group("column"),
                "error", None, match.group("message"), "go")

    return {
        "diagnostics_total": total,
        "diagnostics_truncated": total > len(rows),
        "diagnostics": rows,
    }


def format_compiler_diagnostics(output: str) -> str:
    parsed = parse_compiler_diagnostics(output)
    if not parsed["diagnostics_total"]:
        return ""
    return "\n\nCOMPILER_DIAGNOSTICS_JSON\n" + json.dumps(parsed, ensure_ascii=False)
