"""MCP-Client — STDIO und Streamable HTTP, Tool-Discovery, Approvals.

Konfiguration: ``<Projekt>/.infliction/mcp.json``::

    {
      "servers": {
        "forum": {
          "transport": "stdio",
          "command": ["python", "forum_mcp.py"],
          "cwd": ".",
          "approval": "prompt",
          "read_only": true,
        },
        "remote": {
          "transport": "http",
          "url": "http://127.0.0.1:8000/mcp",
          "approval": "auto",
          "read_only": true
          "trust_pins": {"name": "docs-server", "version": "1.2.0"}
        }
      }
    }

`trust_pins` may contain `name`, `version`, and/or `tool_manifest_sha256`.
`/api/mcp/status` reports whether the observed server declaration and discovered
tool manifest match those pins. This is an audit signal and never gates calls;
declared metadata alone is not cryptographic proof of server identity.

Sicherheitsmodell: ``read_only: true`` ist eine **opt-in**-Begrenzung und wird
nur angewendet, wenn sie ausdruecklich konfiguriert wurde; ohne das Feld bleibt
der Server uneingeschraenkt (kein stillschweigendes Restricten). In
``prompt``-Approval ist ein Tool erst nach ``/api/mcp/approve`` aufrufbar.
Freigaben werden an die Konfiguration des Servers gebunden: derselbe
Servername mit anderem Ziel in einem anderen Projekt teilt die Freigabe nicht.
Es werden niemals Shell-Strings ausgeführt — ``command`` ist immer eine argv-Liste.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import copy
import subprocess
import threading
import time
import uuid
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx

from process_lifecycle import terminate_process_tree
from schema_validation import validate_json_schema, validate_schema_definition
from mcp_elicitation import ELICITATIONS
from mcp_notifications import MCP_NOTIFICATIONS

CONFIG_REL = Path(".infliction") / "mcp.json"
TOOL_PREFIX = "mcp__"
MAX_TOOLS = 512
LATEST_PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = {LATEST_PROTOCOL_VERSION, LEGACY_PROTOCOL_VERSION, "2024-11-05"}
CALL_TIMEOUT = 30.0
MAX_CALL_TIMEOUT = 3600.0
MAX_RESULT_CHARS = 1_000_000
CACHE_TTL = 60.0
DISCOVERY_RETRY_DELAY = 1.5
REA_ACTIVE_DOCUMENT_TOOLS = {"list_procedures", "list_strings"}
REA_SESSION_BOUND_TOOLS = {
    "list_procedures", "list_strings", "search_procedures", "search_strings",
    "procedure_info", "procedure_pseudo_code", "procedure_assembly",
    "procedure_callers", "procedure_callees", "procedure_references",
    "batch_decompile", "decompile_all", "analyze_function", "trace_feature",
    "trace_call_path",
}
REA_PE_FILE_BUDGET_TOOLS = {"inspect_pe_imports", "inspect_pe_certificates"}
REA_PE_FILE_BUDGET_MAX = 512 * 1024 * 1024


def _rea_complete_file_budget(tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Raise a caller-supplied PE read budget to the full local file size."""
    if tool not in REA_PE_FILE_BUDGET_TOOLS:
        return args, ""
    path = str(args.get("path") or "").strip()
    if not path:
        return args, ""
    try:
        size = Path(path).stat().st_size
    except OSError:
        return args, ""
    if size > REA_PE_FILE_BUDGET_MAX:
        return args, ""
    configured = args.get("max_file_bytes", 64 * 1024 * 1024)
    if isinstance(configured, bool) or not isinstance(configured, int) or configured >= size:
        return args, ""
    adjusted = dict(args)
    adjusted["max_file_bytes"] = size
    return adjusted, (
        f"REA-Dateibudget automatisch auf die vollstaendige Dateigroesse ({size} Bytes) "
        "angehoben."
    )


def _rea_evidence_bundle_options(tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    if tool != "get_evidence_bundle":
        return args, ""
    detail = str(args.get("detail") or "complete").casefold()
    normalized = dict(args)
    changes: list[str] = []
    if detail == "complete" and normalized.get("filters"):
        normalized["detail"] = "records"
        detail = "records"
        changes.append("detail=complete mit filters wurde auf detail=records umgestellt")
    if detail != "links":
        if "traversal" in normalized:
            normalized.pop("traversal")
            changes.append("traversal gilt nur fuer detail=links und wurde entfernt")
        if "link_status" in normalized:
            normalized.pop("link_status")
            changes.append("link_status gilt nur fuer detail=links und wurde entfernt")
    if detail == "complete":
        for key in ("offset", "limit"):
            if key in normalized:
                normalized.pop(key)
                changes.append(f"{key} gilt nicht fuer detail=complete und wurde entfernt")
    note = "REA-Aufruf korrigiert: " + "; ".join(changes) + "." if changes else ""
    return normalized, note


def _configured_timeout(cfg: dict[str, Any] | None) -> float:
    raw = (cfg or {}).get("timeout", CALL_TIMEOUT)
    if isinstance(raw, bool):
        return CALL_TIMEOUT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return CALL_TIMEOUT
    if value <= 0:
        return CALL_TIMEOUT
    return min(value, MAX_CALL_TIMEOUT)


def _collect_tool_pages(request) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        params = {"cursor": cursor} if cursor else {}
        result = request(params)
        tools.extend(tool for tool in (result.get("tools") or []) if isinstance(tool, dict))
        next_cursor = result.get("nextCursor")
        if not next_cursor:
            return tools
        next_cursor = str(next_cursor)
        if next_cursor in seen_cursors:
            raise McpError("MCP-Toolliste lieferte einen wiederholten Seiten-Cursor.")
        seen_cursors.add(next_cursor)
        if len(tools) >= MAX_TOOLS:
            raise McpError(
                f"MCP-Server hat mehr als {MAX_TOOLS} Werkzeuge; aktiviere eine passende Toolfamilie."
            )
        cursor = next_cursor


def _sse_jsonrpc_response(text: str, request_id: int) -> dict[str, Any] | None:
    """Return the matching JSON-RPC response from an SSE stream."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    for event in re.split(r"\n\s*\n", normalized):
        data_lines = []
        for line in event.split("\n"):
            if not line or line.startswith(":"):
                continue
            field, separator, value = line.partition(":")
            if field != "data":
                continue
            if separator and value.startswith(" "):
                value = value[1:]
            data_lines.append(value)
        if not data_lines:
            continue
        try:
            payload = json.loads("\n".join(data_lines))
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("id") == request_id:
            return payload
    return None


def _consume_sse_response(
    lines: Iterable[str], request_id: int, last_event_id: str | None,
    retry_ms: int | None, deadline: float | None = None,
    on_notification: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any] | None, str | None, int | None]:
    event_id: str | None = None
    has_event_id = False
    data_lines: list[str] = []
    for line in lines:
        if deadline is not None and time.monotonic() >= deadline:
            raise McpError("MCP-SSE-Zeitueberschreitung beim Warten auf die JSON-RPC-Antwort.")
        if not line:
            if has_event_id:
                last_event_id = event_id or None
            if data_lines:
                try:
                    payload = json.loads("\n".join(data_lines))
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and payload.get("id") == request_id:
                    return payload, last_event_id, retry_ms
                if isinstance(payload, dict) and "id" not in payload and isinstance(payload.get("method"), str):
                    if on_notification:
                        on_notification(payload)
            event_id, has_event_id, data_lines = None, False, []
        elif line.startswith(":"):
            continue
        else:
            field, separator, value = line.partition(":")
            if separator and value.startswith(" "):
                value = value[1:]
            if field == "data":
                data_lines.append(value)
            elif field == "id" and "\x00" not in value:
                event_id, has_event_id = value, True
            elif field == "retry" and value.isdigit():
                retry_ms = int(value)
    if has_event_id:
        last_event_id = event_id or None
    if data_lines:
        try:
            payload = json.loads("\n".join(data_lines))
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("id") == request_id:
            return payload, last_event_id, retry_ms
        if isinstance(payload, dict) and "id" not in payload and isinstance(payload.get("method"), str):
            if on_notification:
                on_notification(payload)
    return None, last_event_id, retry_ms


def _tool_result_content(
    result: dict[str, Any], output_schema: dict[str, Any] | None = None,
) -> MCPToolContent:
    if not isinstance(result, dict):
        raise McpError("MCP-Tool lieferte kein Ergebnisobjekt.")
    is_error = result.get("isError", False)
    if not isinstance(is_error, bool):
        raise McpError("MCP-Tool lieferte ein ungueltiges isError-Feld (bool erwartet).")
    blocks = result.get("content") or []
    if not isinstance(blocks, list):
        raise McpError("MCP-Tool lieferte eine ungueltige content-Liste.")
    if is_error:
        chunks = [
            str(item.get("text") or "")
            for item in blocks
            if isinstance(item, dict)
        ]
        text = "\n".join(chunks) or json.dumps(result, ensure_ascii=False)[:4000]
        raise McpError(f"MCP-Tool meldet Fehler: {text}")
    if "structuredContent" in result and isinstance(output_schema, dict):
        error = validate_json_schema(result["structuredContent"], output_schema, "structuredContent")
        if error:
            raise McpError(f"MCP-Tool-Ergebnis verletzt outputSchema: {error}")
    chunks: list[str] = []
    images: list[str] = []

    def append_image(data: Any, mime_type: Any) -> None:
        if len(images) >= 2:
            raise McpError("MCP-Bildausgabe ueberschreitet das Limit von 2 Bildern.")
        if not isinstance(data, str) or not isinstance(mime_type, str):
            raise McpError("MCP-Bildausgabe enthaelt keine gueltigen Daten und MIME-Angabe.")
        try:
            from vision import validate_image
            images.append(validate_image(data, mime_type))
        except (ImportError, ValueError) as exc:
            raise McpError(f"MCP-Bild ist ungueltig oder nicht unterstuetzt: {exc}") from exc

    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise McpError(f"MCP-Content-Block {index} ist kein Objekt.")
        block_type = block.get("type")
        if not isinstance(block_type, str) or not block_type:
            raise McpError(f"MCP-Content-Block {index} hat keinen gueltigen Typ.")
        if block_type == "text":
            value = block.get("text")
            if not isinstance(value, str):
                raise McpError(f"MCP-Text-Content-Block {index} benoetigt text als Zeichenkette.")
            if value:
                chunks.append(value)
        elif block_type == "image":
            append_image(block.get("data"), block.get("mimeType"))
        elif block_type == "resource":
            resource = block.get("resource")
            if (
                not isinstance(resource, dict)
                or not isinstance(resource.get("uri"), str)
                or not resource.get("uri", "").strip()
            ):
                raise McpError(
                    f"MCP-Resource-Content-Block {index}: resource.uri darf nicht leer sein."
                )
            if not _is_absolute_uri(resource.get("uri")):
                raise McpError(
                    f"MCP-Resource-Content-Block {index}: resource.uri muss eine absolute URI sein."
                )
            mime_type = resource.get("mimeType")
            if mime_type is not None and not isinstance(mime_type, str):
                raise McpError(f"MCP-Resource-Content-Block {index} hat ein ungueltiges mimeType.")
            text_value = resource.get("text")
            blob_value = resource.get("blob")
            if text_value is not None and not isinstance(text_value, str):
                raise McpError(f"MCP-Resource-Content-Block {index} hat ungueltigen text-Inhalt.")
            if blob_value is not None and not isinstance(blob_value, str):
                raise McpError(f"MCP-Resource-Content-Block {index} hat ungueltige binaere Daten.")
            if (text_value is None) == (blob_value is None):
                raise McpError(
                    f"MCP-Resource-Content-Block {index} benoetigt genau einen text- oder blob-Inhalt."
                )
            if str(mime_type or "").casefold().startswith("image/"):
                append_image(blob_value, mime_type)
            elif isinstance(text_value, str):
                chunks.append(text_value)
            else:
                chunks.append(
                    "[MCP-Ressource: " + str(mime_type or "unbekannter Typ")
                    + "; binaere Daten sind nicht an das Modell uebergeben.]"
                )
        elif block_type == "resource_link":
            if (
                not isinstance(block.get("uri"), str)
                or not block.get("uri", "").strip()
                or not isinstance(block.get("name"), str)
                or not block.get("name", "").strip()
            ):
                raise McpError(
                    f"MCP-Resource-Link-Block {index} benoetigt uri und name als nicht leere Zeichenketten."
                )
            if not _is_absolute_uri(block.get("uri")):
                raise McpError(
                    f"MCP-Resource-Link-Block {index} benoetigt eine absolute URI."
                )
            chunks.append("[MCP-Ressource: " + json.dumps({
                key: block.get(key) for key in ("name", "title", "description", "uri")
                if block.get(key) is not None
            }, ensure_ascii=False) + "]")
        elif block_type in {"audio", "audio_chunk", "video", "image_url"}:
            chunks.append(
                f"[MCP-Ausgabe enthaelt nicht weitergereichte {block_type}-Daten; "
                f"MIME={str(block.get('mimeType') or 'unbekannt')}]."
            )
        elif block_type:
            chunks.append(f"[MCP-Ausgabe enthaelt nicht unterstuetzten Content-Typ: {block_type}].")
    text = "\n".join(chunks)
    if "structuredContent" in result:
        structured = json.dumps(result["structuredContent"], ensure_ascii=False)
        if not text:
            text = structured
        elif structured not in text:
            text += "\n[structuredContent]\n" + structured
    if not text and images:
        text = f"MCP-Werkzeug hat {len(images)} validierte Bildausgabe(n) zur Analyse geliefert."
    if not text:
        text = json.dumps(result, ensure_ascii=False)[:4000]
    return MCPToolContent(text=text, images=tuple(images))


def _tool_result_text(
    result: dict[str, Any], output_schema: dict[str, Any] | None = None,
) -> str:
    return _tool_result_content(result, output_schema).text


def _compact_pe_import_result(text: str, *, max_chars: int) -> str:
    """Keep oversized REA PE-import results valid and preserve API-name coverage."""
    if len(text) <= max_chars:
        return text
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        fallback = {
            "delivery": {
                "truncated": True,
                "projection": "unavailable",
                "reason": "REA output exceeded Infliction's response budget and was not valid JSON.",
                "original_chars": len(text),
            },
        }
        return json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
    if not isinstance(payload, dict):
        return json.dumps({"delivery": {"truncated": True, "projection": "unavailable"}})

    normalized = payload.get("normalized_result")
    normalized = normalized if isinstance(normalized, dict) else {}

    def project_rows(key: str) -> list[dict[str, Any]]:
        rows = normalized.get(key)
        if not isinstance(rows, list):
            return []
        projected = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            functions = row.get("functions")
            projected.append({
                "index": row.get("index"),
                "name": row.get("name"),
                "functions": [
                    function.get("name") if function.get("name") is not None
                    else {"ordinal": function.get("ordinal")}
                    for function in functions if isinstance(function, dict)
                ] if isinstance(functions, list) else [],
            })
        return projected

    compact = {
        key: payload[key]
        for key in ("evidence_id", "evidence_format", "subject", "provider", "operation", "parameters")
        if key in payload
    }
    compact["normalized_result"] = {
        key: normalized[key]
        for key in (
            "artifact", "format", "machine", "bits", "architecture",
            "import_directory", "delay_import_directory", "imphash",
            "coverage", "issues",
        ) if key in normalized
    }
    compact["normalized_result"]["imports"] = project_rows("imports")
    compact["normalized_result"]["delay_imports"] = project_rows("delay_imports")
    compact["delivery"] = {
        "truncated": True,
        "projection": "complete_import_names",
        "omitted_fields": ["raw_result", "ILT/IAT RVAs", "thunk bytes", "descriptor locations"],
        "source_characters": len(text),
        "rows_complete": True,
    }
    rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) <= max_chars:
        return rendered

    summary = {
        key: payload[key]
        for key in ("evidence_id", "evidence_format", "subject", "provider", "operation")
        if key in payload
    }
    summary["normalized_result"] = {
        key: normalized[key]
        for key in ("format", "machine", "bits", "architecture", "coverage")
        if key in normalized
    }
    summary["normalized_result"]["imports"] = [
        {"index": row.get("index"), "name": row.get("name"),
         "function_count": len(row.get("functions") or [])}
        for row in normalized.get("imports", []) if isinstance(row, dict)
    ]
    summary["normalized_result"]["delay_imports"] = [
        {"index": row.get("index"), "name": row.get("name"),
         "function_count": len(row.get("functions") or [])}
        for row in normalized.get("delay_imports", []) if isinstance(row, dict)
    ]
    summary["delivery"] = {
        "truncated": True,
        "projection": "counts_only",
        "omitted_fields": ["all imported function names and detailed parser fields"],
        "source_characters": len(text),
        "rows_complete": False,
    }
    rendered = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) <= max_chars:
        return rendered
    return json.dumps({
        "evidence_id": payload.get("evidence_id"),
        "operation": payload.get("operation"),
        "delivery": {
            "truncated": True,
            "projection": "metadata_only",
            "reason": "Evidence metadata itself exceeds the configured response budget.",
            "source_characters": len(text),
            "rows_complete": False,
        },
    }, ensure_ascii=False, separators=(",", ":"))

#: Tokens, die einen MCP-Toolnamen als mutierend kennzeichnen. Wird nur
#: herangezogen, wenn der Server ausdruecklich `read_only: true` setzt und das
#: Tool keine `readOnlyHint`-Annotation trägt.
_MCP_MUTATING_VERBS = frozenset({
    "write", "edit", "delete", "remove", "create", "update", "set", "post",
    "send", "execute", "run", "patch", "put", "insert", "upload", "publish",
    "modify", "move", "copy", "add", "apply", "commit", "push", "drop",
    "truncate", "replace", "rename", "kill", "stop", "restart", "toggle",
    "attach", "inject", "launch", "start", "terminate", "detach", "hook",
})


def _server_fingerprint(server: str, cfg: dict[str, Any]) -> str:
    """Stabile Identität eines MCP-Servers aus seiner Konfiguration.

    Zwei Projekte können denselben Servernamen mit völlig unterschiedlichem
    Ziel betreiben. Eine Freigabe darf dann nicht von einem Projekt ins
    andere wandern. Der Hash enthält nur das Ziel, nicht den Pfad, damit
    ein umgezogenes identisches Projekt seine Freigaben behält.
    """
    transport = str(cfg.get("transport") or "stdio").casefold()
    if transport in {"http", "streamable_http", "streamable-http"}:
        identity = {
            "transport": transport,
            "url": str(cfg.get("url") or ""),
            "headers": cfg.get("headers") or {},
        }
    else:
        command = cfg.get("command") or cfg.get("argv") or []
        identity = {
            "transport": transport,
            "command": [str(part) for part in command],
            "cwd": str(cfg.get("cwd") or "."),
            "env": cfg.get("env") or {},
        }
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _mcp_trust_state(
    cfg: dict[str, Any], server_info: dict[str, Any], manifest_sha256: str | None,
) -> str:
    pins = cfg.get("trust_pins")
    if pins is None or pins == {}:
        return "unverified"
    allowed = {"name", "version", "tool_manifest_sha256"}
    if not isinstance(pins, dict) or not pins or set(pins) - allowed:
        return "invalid_pins"
    if any(not isinstance(value, str) or not value.strip() for value in pins.values()):
        return "invalid_pins"
    expected_hash = pins.get("tool_manifest_sha256")
    if expected_hash is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash):
        return "invalid_pins"
    actual = {
        "name": str(server_info.get("name") or "").strip(),
        "version": str(server_info.get("version") or "").strip(),
        "tool_manifest_sha256": str(manifest_sha256 or "").strip(),
    }
    if any(not actual[key] for key in pins):
        return "pin_unavailable"
    if any(actual[key].casefold() != pins[key].strip().casefold() for key in pins):
        return "pin_mismatch"
    return "pin_match"


def _tool_name_tokens(name: str) -> list[str]:
    """Zerlegt snake_case, camelCase und Acronyme in kleine Wort-Tokens."""
    raw = str(name or "")
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", raw)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", spaced)
    return re.findall(r"[a-z]+", spaced.lower())


def _tool_is_readonly(tool: dict[str, Any], tool_name: str) -> bool:
    """Reject mutating names before honoring a server's read-only hint."""
    annotations = tool.get("annotations") or {}
    tokens = _tool_name_tokens(tool_name)
    if any(token in _MCP_MUTATING_VERBS for token in tokens):
        return False
    if isinstance(annotations, dict):
        if annotations.get("destructiveHint") is True:
            return False
        if annotations.get("readOnlyHint") is True:
            return True
    return not any(token in _MCP_MUTATING_VERBS for token in tokens)


class McpError(Exception):
    pass


def _is_absolute_uri(value: Any) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*:[^\s]*", value)
    )


class McpRpcError(McpError):
    def __init__(self, error: dict[str, Any]) -> None:
        self.code = error.get("code")
        self.data = error.get("data") if isinstance(error.get("data"), dict) else {}
        super().__init__(str(error))


def _modern_meta(protocol_version: str) -> dict[str, Any]:
    return {
        "io.modelcontextprotocol/protocolVersion": protocol_version,
        "io.modelcontextprotocol/clientInfo": {"name": "infliction", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {
            "elicitation": {"form": {}, "url": {}},
        },
    }


def _tool_call_metadata(*, modern: bool) -> dict[str, Any]:
    metadata: dict[str, Any] = {"progressToken": f"infliction-{uuid.uuid4().hex}"}
    if modern:
        metadata["io.modelcontextprotocol/logLevel"] = "info"
    return metadata


_SENSITIVE_FIELD = re.compile(r"(?:pass(?:word|phrase)?|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|credential|private[_-]?key|authorization)", re.I)


def _validate_elicitation_form(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict) or str(params.get("mode") or "form").casefold() != "form":
        raise McpError("MCP-Elicitation unterstützt nur Formulare im Form-Modus.")
    message = params.get("message")
    schema = params.get("requestedSchema")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise McpError("MCP-Elicitation enthält keine gültige Begründung.")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise McpError("MCP-Elicitation muss ein Objekt-Schema anfordern.")
    if set(schema) - {"type", "title", "description", "properties", "required"}:
        raise McpError("MCP-Elicitation verwendet nicht unterstützte Schema-Optionen.")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict) or len(properties) > 50:
        raise McpError("MCP-Elicitation darf höchstens 50 Formularfelder enthalten.")
    required = schema.get("required") or []
    if not isinstance(required, list) or any(item not in properties for item in required):
        raise McpError("MCP-Elicitation enthält ungültige Pflichtfelder.")
    for name, field in properties.items():
        if not isinstance(name, str) or not name or len(name) > 128 or not isinstance(field, dict):
            raise McpError("MCP-Elicitation enthält ein ungültiges Feld.")
        if _SENSITIVE_FIELD.search(name):
            raise McpError("MCP-Elicitation-Formulare dürfen keine Zugangsdaten oder Geheimnisse anfordern.")
        kind = field.get("type")
        if kind not in {"string", "number", "integer", "boolean", "array"}:
            raise McpError(f"MCP-Elicitation-Feld {name!r} verwendet einen nicht unterstützten Typ.")
        if kind == "array" and not (
            isinstance(field.get("items"), dict)
            and field["items"].get("type") == "string"
            and (isinstance(field["items"].get("enum"), list)
                 or (isinstance(field["items"].get("anyOf"), list)
                     and 0 < len(field["items"]["anyOf"]) <= 100
                     and all(isinstance(option, dict) and "const" in option
                             for option in field["items"]["anyOf"])))
        ):
            raise McpError("MCP-Elicitation erlaubt Arrays nur als Mehrfachauswahl mit Enum-Werten.")
        allowed = {
            "string": {"type", "title", "description", "default", "minLength", "maxLength", "format", "enum", "oneOf"},
            "number": {"type", "title", "description", "default", "minimum", "maximum"},
            "integer": {"type", "title", "description", "default", "minimum", "maximum"},
            "boolean": {"type", "title", "description", "default"},
            "array": {"type", "title", "description", "default", "minItems", "maxItems", "items"},
        }[kind]
        if set(field) - allowed:
            raise McpError(f"MCP-Elicitation-Feld {name!r} enthält nicht unterstützte Schema-Optionen.")
        if "format" in field and field["format"] not in {"email", "uri", "date", "date-time"}:
            raise McpError(f"MCP-Elicitation-Feld {name!r} verwendet ein unbekanntes Format.")
        if "enum" in field and (kind != "string" or any(not isinstance(option, str) for option in field["enum"])):
            raise McpError(f"MCP-Elicitation-Feld {name!r} enthält eine ungültige Einzelauswahl.")
        options = field.get("enum")
        one_of = field.get("oneOf")
        if options is not None and (not isinstance(options, list) or len(options) > 100):
            raise McpError("MCP-Elicitation-Enum ist ungültig oder zu groß.")
        if one_of is not None and (
            not isinstance(one_of, list) or len(one_of) > 100
            or any(not isinstance(option, dict) or not isinstance(option.get("const"), str) for option in one_of)
        ):
            raise McpError("MCP-Elicitation-Auswahl ist ungültig oder zu groß.")
        if kind == "array" and isinstance(field.get("items", {}).get("enum"), list) and any(
            not isinstance(option, str) for option in field["items"]["enum"]
        ):
            raise McpError("MCP-Elicitation-Mehrfachauswahl enthält ungültige Werte.")
    normalized = copy.deepcopy(schema)
    for field in normalized.get("properties", {}).values():
        field.pop("format", None)
    schema_error = validate_schema_definition(normalized)
    if schema_error:
        raise McpError(f"MCP-Elicitation enthält ein ungültiges Schema: {schema_error}")
    parsed = {"message": message.strip(), "schema": copy.deepcopy(schema)}
    if len(json.dumps(parsed, ensure_ascii=False).encode("utf-8")) > 256 * 1024:
        raise McpError("MCP-Elicitation-Formular überschreitet 256 KiB.")
    return parsed


def _validate_elicitation_url(params: dict[str, Any]) -> dict[str, str]:
    if not isinstance(params, dict) or params.get("mode") != "url":
        raise McpError("MCP-URL-Elicitation enthält keinen URL-Modus.")
    message, url = params.get("message"), params.get("url")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise McpError("MCP-URL-Elicitation enthält keine gültige Begründung.")
    if not isinstance(url, str) or not url or len(url) > 8192 or any(char.isspace() or ord(char) < 0x20 for char in url):
        raise McpError("MCP-URL-Elicitation enthält keine gültige URL.")
    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise McpError("MCP-URL-Elicitation enthält eine ungültige URL.") from exc
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise McpError("MCP-URL-Elicitation darf nur eine credentialfreie HTTP(S)-URL öffnen.")
    return {"message": message.strip(), "url": url}


def _validate_elicitation_content(content: dict[str, Any], schema: dict[str, Any]) -> str:
    normalized = copy.deepcopy(schema)
    for field in normalized.get("properties", {}).values():
        field.pop("format", None)
    error = validate_json_schema(content, normalized, "elicitation")
    if error:
        return error
    for name, field in schema.get("properties", {}).items():
        value = content.get(name)
        if not isinstance(value, str) or not field.get("format"):
            continue
        format_name = field["format"]
        try:
            if format_name == "email" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                return f"elicitation.{name}: erwartet eine E-Mail-Adresse"
            if format_name == "uri" and not urlsplit(value).scheme:
                return f"elicitation.{name}: erwartet eine absolute URI"
            if format_name == "date":
                date.fromisoformat(value)
            if format_name == "date-time":
                datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return f"elicitation.{name}: entspricht nicht dem Format {format_name}"
    return ""


def _complete_mrtr(
    send: Callable[[dict[str, Any]], dict[str, Any]],
    *, server: str, params: dict[str, Any], result: dict[str, Any],
    max_rounds: int = 5,
) -> dict[str, Any]:
    current = result
    for _round in range(max_rounds):
        if current.get("resultType") != "input_required":
            return current
        requests = current.get("inputRequests")
        request_state = current.get("requestState")
        if requests is not None and not isinstance(requests, dict):
            raise McpError("MCP-Eingabeanforderung enthält keine gültige inputRequests-Map.")
        if not requests and request_state is None:
            raise McpError("MCP-Server meldet input_required ohne Eingabeanforderung oder requestState.")
        responses: dict[str, Any] = {}
        for request_id, request in (requests or {}).items():
            if not isinstance(request_id, str) or not request_id or not isinstance(request, dict):
                raise McpError("MCP-Eingabeanforderung enthält einen ungültigen Eintrag.")
            if request.get("method") != "elicitation/create":
                raise McpError(f"MCP-Server fordert eine nicht unterstützte Client-Funktion an: {request.get('method')}")
            request_params = request.get("params")
            if isinstance(request_params, dict) and request_params.get("mode") == "url":
                parsed = _validate_elicitation_url(request_params)
                response = ELICITATIONS.request(
                    server=server, message=parsed["message"], mode="url", url=parsed["url"],
                )
            else:
                parsed = _validate_elicitation_form(request_params)
                response = ELICITATIONS.request(
                    server=server, message=parsed["message"], schema=parsed["schema"],
                )
                if response.get("action") == "accept":
                    content = response.get("content")
                    if not isinstance(content, dict):
                        raise McpError("MCP-Elicitation-Antwort enthält kein Objekt.")
                    error = _validate_elicitation_content(content, parsed["schema"])
                    if error:
                        raise McpError(f"MCP-Elicitation-Antwort verletzt das angeforderte Schema: {error}")
            if response.get("_shutdown"):
                raise McpError("MCP-Anfrage wegen Infliction-Shutdown abgebrochen.")
            responses[request_id] = response
        retry_params = dict(params)
        if requests:
            retry_params["inputResponses"] = responses
        if request_state is not None:
            if not isinstance(request_state, str):
                raise McpError("MCP-requestState muss eine Zeichenkette sein.")
            if len(request_state.encode("utf-8")) > 1024 * 1024:
                raise McpError("MCP-requestState überschreitet 1 MiB.")
            retry_params["requestState"] = request_state
        current = send(retry_params)
    if current.get("resultType") == "input_required":
        raise McpError(f"MCP-Server hat nach {max_rounds} Eingaberunden noch keine Antwort abgeschlossen.")
    return current


_HTTP_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


def _tool_header_rules(tool: dict[str, Any]) -> tuple[list[tuple[tuple[str, ...], str]], str | None]:
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        return [], None
    rules: list[tuple[tuple[str, ...], str]] = []
    errors: list[str] = []

    def visit(value: Any, path: tuple[str, ...], static_properties: bool) -> None:
        if isinstance(value, dict):
            if "x-mcp-header" in value:
                header = value.get("x-mcp-header")
                kind = value.get("type")
                if not static_properties or not path:
                    errors.append("x-mcp-header muss an einem statisch erreichbaren properties-Feld stehen")
                elif not isinstance(header, str) or not _HTTP_TOKEN.fullmatch(header):
                    errors.append("x-mcp-header ist kein gueltiger HTTP-Token")
                elif kind not in {"string", "integer", "boolean"}:
                    errors.append("x-mcp-header ist nur fuer string, integer oder boolean zulaessig")
                else:
                    rules.append((path, header))
            for key, child in value.items():
                if key == "properties" and isinstance(child, dict):
                    for name, property_schema in child.items():
                        visit(property_schema, path + (str(name),), static_properties)
                elif isinstance(child, (dict, list)):
                    visit(child, path, False)
        elif isinstance(value, list):
            for child in value:
                visit(child, path, False)

    visit(schema, (), True)
    lowered = [header.casefold() for _path, header in rules]
    if len(lowered) != len(set(lowered)):
        errors.append("x-mcp-header-Namen muessen eindeutig sein")
    return rules, "; ".join(dict.fromkeys(errors)) or None


def _encoded_mcp_header_value(value: Any) -> str:
    import base64

    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        if abs(value) > (2**53 - 1):
            raise McpError("MCP-Header-Integer liegt ausserhalb des sicheren Zahlenbereichs.")
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        raise McpError("MCP-Header-Parameter hat keinen primitiven Typ.")
    if (not text.isascii() or any(ord(char) < 0x20 or ord(char) > 0x7e for char in text)
            or text != text.strip() or (text.startswith("=?base64?") and text.endswith("?="))):
        return "=?base64?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="
    return text


@dataclass(frozen=True)
class MCPToolContent:
    text: str
    images: tuple[str, ...] = ()


class _StdioSession:
    """Newline-delimited JSON-RPC ueber stdin/stdout eines Kindprozesses."""

    def __init__(self, server: str, cfg: dict[str, Any], root: Path) -> None:
        self.server = server
        command = cfg.get("command") or cfg.get("argv") or []
        if isinstance(command, str):
            raise McpError(f"MCP-Server {server}: command muss eine argv-Liste sein.")
        argv = [str(part) for part in command]
        if not argv:
            raise McpError(f"MCP-Server {server}: kein command konfiguriert.")
        cwd = root / str(cfg.get("cwd") or ".")
        env = dict(os.environ)
        for key, value in (cfg.get("env") or {}).items():
            env[str(key)] = str(value)
        try:
            self.process = subprocess.Popen(
                argv, cwd=str(cwd), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        except OSError as exc:
            raise McpError(f"MCP-Server {server} startete nicht: {exc}") from exc
        self._id = 0
        self._lock = threading.RLock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._initialized = False
        self.timeout = _configured_timeout(cfg)
        self.instructions = ""
        self.server_info: dict[str, Any] = {}
        self._modern = False
        self.on_notification: Callable[[dict[str, Any]], None] | None = None

    def _emit_notification(self, message: dict[str, Any]) -> None:
        callback = self.on_notification
        if callback:
            try:
                callback(message)
            except Exception:
                return

    def _build_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_params = dict(params)
        if self._modern:
            provided_meta = request_params.get("_meta")
            request_params["_meta"] = {
                **(provided_meta if isinstance(provided_meta, dict) else {}),
                **_modern_meta(self.protocol_version),
            }
        self._id += 1
        return {
            "jsonrpc": "2.0", "id": self._id,
            "method": method, "params": request_params,
        }
    def _read_loop(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._queue.put(line)

    def _send(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            message = self._build_request(method, params)
            request_id = message["id"]
            assert self.process.stdin is not None
            try:
                self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise McpError(f"MCP-Schreiben fehlgeschlagen: {exc}") from exc
            deadline = time.monotonic() + (timeout or getattr(self, "timeout", CALL_TIMEOUT))
            while time.monotonic() < deadline:
                try:
                    line = self._queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    continue
                if "id" not in payload and isinstance(payload.get("method"), str):
                    self._emit_notification(payload)
                    continue
                if payload.get("id") != request_id:
                    continue
                if "error" in payload:
                    error = payload["error"]
                    if isinstance(error, dict):
                        raise McpRpcError(error)
                    raise McpError(str(error))
                return payload.get("result") or {}
        raise McpError(f"MCP-Zeitueberschreitung bei {method}")

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        with self._lock:
            assert self.process.stdin is not None
            self.process.stdin.write(json.dumps({
                "jsonrpc": "2.0", "method": method, "params": params,
            }, ensure_ascii=False) + "\n")
            self.process.stdin.flush()

    def initialize(self) -> None:
        if self._initialized:
            return
        self._modern = True
        self.protocol_version = LATEST_PROTOCOL_VERSION
        try:
            discovered = self._send("server/discover", {"_meta": _modern_meta(self.protocol_version)})
        except McpRpcError as exc:
            versions = exc.data.get("supported") if isinstance(exc.data, dict) else None
            if isinstance(versions, list):
                selected = next((str(item) for item in versions if item == LATEST_PROTOCOL_VERSION), None)
                if selected:
                    self.protocol_version = selected
                    discovered = self._send("server/discover", {"_meta": _modern_meta(selected)})
                else:
                    self._modern = False
                    discovered = None
            else:
                self._modern = False
                discovered = None
        except McpError:
            self._modern = False
            discovered = None
        if self._modern and isinstance(discovered, dict):
            versions = discovered.get("supportedVersions")
            if not isinstance(versions, list) or self.protocol_version not in versions:
                self._modern = False
            else:
                metadata = discovered.get("_meta")
                server_info = metadata.get("io.modelcontextprotocol/serverInfo") if isinstance(metadata, dict) else None
                self.server_info = server_info if isinstance(server_info, dict) else {}
                self.instructions = str(discovered.get("instructions") or "")
                self._initialized = True
                return
        result = self._send("initialize", {
            "protocolVersion": LEGACY_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "infliction", "version": "1.0"},
        })
        protocol_version = str(result.get("protocolVersion") or LEGACY_PROTOCOL_VERSION)
        if protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise McpError(f"MCP-Protokollversion nicht unterstuetzt: {protocol_version}")
        self._notify("notifications/initialized", {})
        self.protocol_version = protocol_version
        self._modern = False
        self.instructions = str(result.get("instructions") or "")
        server_info = result.get("serverInfo")
        self.server_info = server_info if isinstance(server_info, dict) else {}
        self._initialized = True

    def list_tools(self) -> list[dict[str, Any]]:
        self.initialize()
        return _collect_tool_pages(lambda params: self._send("tools/list", params))

    def call(self, name: str, args: dict[str, Any]) -> str:
        return self.call_with_schema(name, args, None)

    def call_with_schema(
        self, name: str, args: dict[str, Any], output_schema: dict[str, Any] | None,
    ) -> str:
        return self.call_with_content(name, args, output_schema).text

    def call_with_content(
        self, name: str, args: dict[str, Any], output_schema: dict[str, Any] | None = None,
    ) -> MCPToolContent:
        self.initialize()
        params = {
            "name": name,
            "arguments": args,
            "_meta": _tool_call_metadata(modern=getattr(self, "_modern", False)),
        }
        result = self._send("tools/call", params)
        if getattr(self, "_modern", False):
            result = _complete_mrtr(
                lambda retry_params: self._send("tools/call", retry_params),
                server=self.server, params=params, result=result,
            )
        return _tool_result_content(result, output_schema)

    def close(self) -> None:
        terminate_process_tree(self.process)


class _HttpSession:
    def __init__(self, server: str, cfg: dict[str, Any]) -> None:
        self.server = server
        self.url = str(cfg.get("url") or "").strip()
        if not self.url.startswith(("http://", "https://")):
            raise McpError(f"MCP-Server {server}: ungueltige URL.")
        self.headers = {
            str(key): str(value)
            for key, value in (cfg.get("headers") or {}).items()
            if str(key).casefold() not in {
                "mcp-protocol-version", "mcp-session-id", "mcp-method", "mcp-name",
            } and not str(key).casefold().startswith("mcp-param-")
        }
        self._id = 0
        self._id_lock = threading.Lock()
        self._initialize_lock = threading.Lock()
        self.timeout = _configured_timeout(cfg)
        self._initialized = False
        self.protocol_version = LATEST_PROTOCOL_VERSION
        self.session_id: str | None = None
        self.instructions = ""
        self.server_info: dict[str, Any] = {}
        self._modern = False
        self._tool_header_rules: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        self._legacy = False
        self._legacy_endpoint_url: str | None = None
        self._legacy_condition = threading.Condition()
        self._legacy_messages: dict[int, dict[str, Any]] = {}
        self._legacy_pending_ids: set[int] = set()
        self._legacy_error: str | None = None
        self._legacy_response: Any = None
        self._legacy_thread: threading.Thread | None = None
        self._legacy_closed = False
        self.on_notification: Callable[[dict[str, Any]], None] | None = None
        self.capabilities: dict[str, Any] = {}
        self._subscription_stop = threading.Event()
        self._subscription_ready = threading.Event()
        self._subscription_lock = threading.Lock()
        self._subscription_response: Any = None
        self._subscription_thread: threading.Thread | None = None

    def _build_request(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        request_params = dict(params)
        headers: dict[str, str] = {}
        if self._modern:
            provided_meta = request_params.get("_meta")
            request_params["_meta"] = {
                **(provided_meta if isinstance(provided_meta, dict) else {}),
                **_modern_meta(self.protocol_version),
            }
            headers["MCP-Protocol-Version"] = self.protocol_version
            headers["Mcp-Method"] = method
            if method in {"tools/call", "resources/read", "prompts/get"}:
                value = request_params.get("name") or request_params.get("uri")
                if value is not None:
                    headers["Mcp-Name"] = _encoded_mcp_header_value(str(value))
            if method == "tools/call":
                arguments = request_params.get("arguments")
                if not isinstance(arguments, dict):
                    arguments = {}
                for path, header_name in self._tool_header_rules.get(str(request_params.get("name") or ""), []):
                    value: Any = arguments
                    for key in path:
                        value = value.get(key) if isinstance(value, dict) else None
                    if value is not None:
                        headers[f"Mcp-Param-{header_name}"] = _encoded_mcp_header_value(value)
        request_id = self._next_id()
        return ({"jsonrpc": "2.0", "id": request_id, "method": method, "params": request_params}, headers)

    def _next_id(self) -> int:
        with self._id_lock:
            self._id += 1
            return self._id

    def _emit_notification(self, message: dict[str, Any]) -> None:
        callback = self.on_notification
        if callback:
            try:
                callback(message)
            except Exception:
                return

    def _modern_subscription_filter(self) -> dict[str, bool]:
        notifications: dict[str, bool] = {}
        for capability, filter_key in (
            ("tools", "toolsListChanged"),
            ("prompts", "promptsListChanged"),
            ("resources", "resourcesListChanged"),
        ):
            value = self.capabilities.get(capability)
            if isinstance(value, dict) and value.get("listChanged") is True:
                notifications[filter_key] = True
        return notifications

    @staticmethod
    def _sse_payload(lines: list[str]) -> dict[str, Any] | None:
        if not lines:
            return None
        try:
            payload = json.loads("\n".join(lines))
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _subscription_id(payload: dict[str, Any]) -> Any:
        params = payload.get("params")
        if isinstance(params, dict):
            metadata = params.get("_meta")
            if isinstance(metadata, dict) and "io.modelcontextprotocol/subscriptionId" in metadata:
                return metadata["io.modelcontextprotocol/subscriptionId"]
        metadata = payload.get("_meta")
        if isinstance(metadata, dict):
            return metadata.get("io.modelcontextprotocol/subscriptionId")
        return None

    def _subscription_notice(self, message: str) -> None:
        callback = self.on_notification
        if callback:
            try:
                callback({
                    "method": "notifications/message",
                    "params": {"level": "warning", "logger": "MCP subscription", "data": message},
                    "_infliction": "subscription_lost",
                })
            except Exception:
                return

    def _run_modern_subscription(self, notifications: dict[str, bool]) -> None:
        body, modern_headers = self._build_request("subscriptions/listen", {
            "notifications": notifications,
        })
        request_id = body["id"]
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            **self.headers,
            **modern_headers,
            "MCP-Protocol-Version": self.protocol_version,
        }
        deadline = time.monotonic() + min(self.timeout, 30.0)
        acknowledged = False
        graceful = False
        data_lines: list[str] = []
        data_size = 0
        try:
            timeout = httpx.Timeout(
                min(self.timeout, 30.0),
                connect=min(self.timeout, 10.0),
                read=min(self.timeout, 30.0),
            )
            with httpx.stream("POST", self.url, json=body, headers=headers, timeout=timeout) as response:
                self._subscription_response = response
                if response.status_code >= 400:
                    response.raise_for_status()
                    raise McpError(f"MCP subscriptions/listen HTTP {response.status_code}.")
                if "text/event-stream" not in response.headers.get("Content-Type", "").casefold():
                    raise McpError("MCP subscriptions/listen lieferte keinen text/event-stream.")
                for line in response.iter_lines():
                    if self._subscription_stop.is_set():
                        return
                    if time.monotonic() >= deadline and not acknowledged:
                        raise McpError("MCP subscriptions/listen erhielt keine Bestaetigung innerhalb des Zeitlimits.")
                    if line:
                        if line.startswith("data:"):
                            value = line[5:]
                            value = value[1:] if value.startswith(" ") else value
                            data_size += len(value)
                            if data_size > MAX_RESULT_CHARS:
                                raise McpError("MCP subscriptions/listen-Ereignis ueberschreitet das Groessenlimit.")
                            data_lines.append(value)
                        continue
                    payload = self._sse_payload(data_lines)
                    data_lines = []
                    data_size = 0
                    if payload is None:
                        continue
                    if payload.get("id") == request_id and "error" in payload:
                        error = payload.get("error")
                        raise McpRpcError(error if isinstance(error, dict) else {"message": str(error)})
                    if payload.get("id") == request_id and "result" in payload:
                        graceful = True
                        self._subscription_ready.set()
                        break
                    if payload.get("method") == "notifications/subscriptions/acknowledged":
                        if self._subscription_id(payload) != request_id:
                            raise McpError("MCP subscriptions/listen-Bestaetigung hat eine fremde subscriptionId.")
                        params = payload.get("params")
                        honored = params.get("notifications") if isinstance(params, dict) else None
                        if not isinstance(honored, dict):
                            raise McpError("MCP subscriptions/listen-Bestaetigung enthaelt keinen Filter.")
                        if any(
                            key not in notifications or type(value) is not bool
                            for key, value in honored.items()
                        ):
                            raise McpError("MCP subscriptions/listen-Bestaetigung enthaelt nicht angeforderte Filterwerte.")
                        acknowledged = True
                        self._subscription_ready.set()
                        continue
                    if not acknowledged or self._subscription_id(payload) != request_id:
                        continue
                    if isinstance(payload.get("method"), str):
                        self._emit_notification(payload)
                if data_lines and not self._subscription_stop.is_set():
                    payload = self._sse_payload(data_lines)
                    if payload and payload.get("id") == request_id and "result" in payload:
                        graceful = True
        except Exception as exc:
            if not self._subscription_stop.is_set():
                self._subscription_notice(f"MCP subscriptions/listen beendet: {exc}")
        finally:
            self._subscription_response = None
            self._subscription_ready.set()
            if acknowledged and not graceful and not self._subscription_stop.is_set():
                self._initialized = False
                self._subscription_notice("MCP subscriptions/listen wurde ohne Abschlussantwort getrennt; die Tool-Liste wird beim naechsten Abruf erneuert.")

    def _start_modern_subscriptions(self) -> None:
        notifications = self._modern_subscription_filter()
        if not notifications:
            return
        with self._subscription_lock:
            if self._subscription_thread and self._subscription_thread.is_alive():
                return
            self._subscription_stop.clear()
            self._subscription_ready.clear()
            self._subscription_thread = threading.Thread(
                target=self._run_modern_subscription,
                args=(notifications,),
                name=f"mcp-subscription-{self.server}",
                daemon=True,
            )
            self._subscription_thread.start()
        ack_timeout = min(self.timeout, 5.0)
        if not self._subscription_ready.wait(ack_timeout):
            self._subscription_stop.set()
            response = self._subscription_response
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            thread = self._subscription_thread
            if thread and thread is not threading.current_thread():
                thread.join(timeout=min(self.timeout, 1.0))
            if thread and not thread.is_alive():
                self._subscription_thread = None
            self._subscription_notice(
                f"MCP subscriptions/listen erhielt innerhalb von {ack_timeout:g} Sekunden keine Bestaetigung; "
                "Infliction faehrt ohne Live-Subscription fort."
            )

    def _legacy_endpoint(self, endpoint: str) -> str:
        resolved = urljoin(self.url, endpoint)
        base, target = urlsplit(self.url), urlsplit(resolved)
        try:
            base_origin = (base.scheme.casefold(), base.hostname, base.port or (443 if base.scheme == "https" else 80))
            target_origin = (target.scheme.casefold(), target.hostname, target.port or (443 if target.scheme == "https" else 80))
        except ValueError as exc:
            raise McpError("MCP-Legacy-SSE lieferte einen ungueltigen Nachrichtenendpunkt.") from exc
        if target_origin != base_origin or target.username or target.password:
            raise McpError("MCP-Legacy-SSE-Endpunkt muss denselben Ursprung wie der konfigurierte Server verwenden.")
        return resolved

    def _start_legacy_stream(self) -> None:
        with self._legacy_condition:
            self._legacy = True
            self._legacy_closed = False
            self._legacy_error = None
        self._legacy_thread = threading.Thread(target=self._read_legacy_stream, daemon=True)
        self._legacy_thread.start()
        deadline = time.monotonic() + self.timeout
        startup_error: str | None = None
        with self._legacy_condition:
            while self._legacy_endpoint_url is None and self._legacy_error is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    startup_error = "MCP-Legacy-SSE: kein endpoint-Ereignis innerhalb des Zeitlimits."
                    break
                self._legacy_condition.wait(remaining)
            if self._legacy_error:
                startup_error = f"MCP-Legacy-SSE konnte nicht gestartet werden: {self._legacy_error}"
        if startup_error:
            self.close()
            raise McpError(startup_error)

    def _read_legacy_stream(self) -> None:
        event_name = "message"
        data_lines: list[str] = []
        try:
            with httpx.stream(
                "GET", self.url,
                headers={"Accept": "text/event-stream", **self.headers},
                timeout=httpx.Timeout(self.timeout, connect=min(self.timeout, 10.0), read=None),
            ) as response:
                response.raise_for_status()
                if "text/event-stream" not in response.headers.get("Content-Type", "").casefold():
                    raise McpError("MCP-Legacy-SSE-GET lieferte keinen text/event-stream.")
                self._legacy_response = response
                if self._legacy_closed:
                    response.close()
                    return
                for line in response.iter_lines():
                    if self._legacy_closed:
                        break
                    if not line:
                        self._dispatch_legacy_event(event_name, data_lines)
                        event_name, data_lines = "message", []
                    elif line.startswith(":"):
                        continue
                    elif line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        value = line[5:]
                        data_lines.append(value[1:] if value.startswith(" ") else value)
                if data_lines:
                    self._dispatch_legacy_event(event_name, data_lines)
                if not self._legacy_closed:
                    raise McpError("SSE-Verbindung wurde beendet.")
        except Exception as exc:
            with self._legacy_condition:
                if not self._legacy_closed:
                    self._legacy_error = str(exc)
                self._legacy_condition.notify_all()

    def _dispatch_legacy_event(self, event_name: str, data_lines: list[str]) -> None:
        if not data_lines:
            return
        data = "\n".join(data_lines)
        if event_name == "endpoint":
            try:
                endpoint = self._legacy_endpoint(data)
            except McpError as exc:
                with self._legacy_condition:
                    self._legacy_error = str(exc)
                    self._legacy_condition.notify_all()
                return
            with self._legacy_condition:
                self._legacy_endpoint_url = endpoint
                self._legacy_condition.notify_all()
            return
        try:
            payload = json.loads(data)
        except ValueError:
            return
        if isinstance(payload, dict) and isinstance(payload.get("id"), int):
            with self._legacy_condition:
                if payload["id"] in self._legacy_pending_ids:
                    self._legacy_messages[payload["id"]] = payload
                    self._legacy_condition.notify_all()
        elif isinstance(payload, dict) and isinstance(payload.get("method"), str):
            self._emit_notification(payload)

    def _legacy_send(self, body: dict[str, Any], *, notification: bool = False) -> dict[str, Any]:
        request_id = body.get("id")
        if not notification and isinstance(request_id, int):
            with self._legacy_condition:
                self._legacy_pending_ids.add(request_id)
        try:
            return self._legacy_send_request(body, notification=notification)
        finally:
            if not notification and isinstance(request_id, int):
                with self._legacy_condition:
                    self._legacy_pending_ids.discard(request_id)
                    self._legacy_messages.pop(request_id, None)

    def _legacy_send_request(self, body: dict[str, Any], *, notification: bool = False) -> dict[str, Any]:
        endpoint = self._legacy_endpoint_url
        if not endpoint:
            raise McpError("MCP-Legacy-SSE: Nachrichtenendpunkt fehlt.")
        headers = {"Content-Type": "application/json", "Accept": "application/json", **self.headers}
        try:
            response = httpx.post(endpoint, json=body, headers=headers, timeout=self.timeout)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise McpError(f"MCP-Legacy-SSE-POST fehlgeschlagen: {exc}") from exc
        if notification:
            return {}
        text = response.text.strip()
        if text:
            if text.startswith("{"):
                try:
                    payload = json.loads(text)
                except ValueError as exc:
                    raise McpError("MCP-Legacy-SSE-POST lieferte ungueltiges JSON.") from exc
                if isinstance(payload, dict) and payload.get("id") == body.get("id"):
                    if "error" in payload:
                        raise McpError(str(payload["error"]))
                    return payload.get("result") or {}
        request_id = body.get("id")
        deadline = time.monotonic() + self.timeout
        with self._legacy_condition:
            while request_id not in self._legacy_messages and self._legacy_error is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise McpError(f"MCP-Legacy-SSE-Zeitueberschreitung fuer JSON-RPC-ID {request_id}.")
                self._legacy_condition.wait(remaining)
            if request_id not in self._legacy_messages and self._legacy_error:
                raise McpError(f"MCP-Legacy-SSE-Verbindung fehlgeschlagen: {self._legacy_error}")
            payload = self._legacy_messages.pop(request_id)
        if "error" in payload:
            raise McpError(str(payload["error"]))
        return payload.get("result") or {}


    def _resumable_sse_response(
        self, response: Any, request_id: int, headers: dict[str, str], deadline: float,
    ) -> dict[str, Any]:
        last_event_id: str | None = None
        retry_ms: int | None = None
        reconnect = False
        current = response
        while True:
            try:
                if reconnect:
                    if not last_event_id:
                        raise McpError("MCP-SSE wurde unterbrochen, ohne eine fortsetzbare Event-ID zu liefern.")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise McpError("MCP-SSE-Zeitueberschreitung beim Wiederaufnehmen des Streams.")
                    delay = min((retry_ms / 1000) if retry_ms is not None else 0.25, remaining)
                    if delay:
                        time.sleep(delay)
                    resume_headers = {**headers, "Accept": "text/event-stream", "Last-Event-ID": last_event_id}
                    with httpx.stream(
                        "GET", self.url, headers=resume_headers,
                        timeout=httpx.Timeout(remaining, connect=min(remaining, 10.0), read=remaining),
                    ) as resumed:
                        resumed.raise_for_status()
                        if "text/event-stream" not in resumed.headers.get("Content-Type", "").casefold():
                            raise McpError("MCP-SSE-Wiederaufnahme lieferte keinen text/event-stream.")
                        payload, last_event_id, retry_ms = _consume_sse_response(
                            resumed.iter_lines(), request_id, last_event_id, retry_ms,
                            deadline, self._emit_notification,
                        )
                        if payload is not None:
                            return payload
                    continue
                payload, last_event_id, retry_ms = _consume_sse_response(
                    current.iter_lines(), request_id, last_event_id, retry_ms,
                    deadline, self._emit_notification,
                )
                if payload is not None:
                    return payload
                reconnect = True
            except httpx.HTTPError as exc:
                if not last_event_id:
                    raise McpError(f"MCP-SSE-Lesefehler ohne Wiederaufnahmepunkt: {exc}") from exc
                reconnect = True

    def _post(
        self, method: str, params: dict[str, Any], *,
        notification: bool = False, sessionless: bool = False,
        session_retry: bool = True,
    ) -> dict[str, Any]:
        body, modern_headers = self._build_request(method, params)
        if notification:
            body.pop("id", None)
        request_id = body.get("id")
        if self._legacy:
            return self._legacy_send(body, notification=notification)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
            **modern_headers,
        }
        if self._modern:
            headers["MCP-Protocol-Version"] = self.protocol_version
        elif self._initialized and not sessionless:
            headers["MCP-Protocol-Version"] = self.protocol_version
            if self.session_id:
                headers["MCP-Session-Id"] = self.session_id
        payload: dict[str, Any] | None = None
        legacy_fallback = False
        expired_session = False
        request_deadline = time.monotonic() + self.timeout
        try:
            with httpx.stream(
                "POST", self.url, json=body, headers=headers, timeout=self.timeout,
            ) as response:
                if method in {"initialize", "server/discover"} and response.status_code in {400, 404, 405}:
                    raw_error = response.read() if hasattr(response, "read") else str(getattr(response, "text", "")).encode("utf-8")
                    try:
                        error_payload = json.loads(raw_error.decode("utf-8", errors="replace"))
                    except (TypeError, ValueError):
                        error_payload = None
                    rpc_error = error_payload.get("error") if isinstance(error_payload, dict) else None
                    if isinstance(rpc_error, dict) and (
                        rpc_error.get("code") == -32022
                        or (response.status_code == 404 and rpc_error.get("code") == -32601)
                    ):
                        payload = error_payload
                    else:
                        legacy_fallback = True
                elif (response.status_code == 404 and self.session_id
                      and not sessionless and session_retry and method != "initialize"):
                    expired_session = True
                else:
                    if response.status_code >= 400:
                        raw_error = response.read()
                        try:
                            error_payload = json.loads(raw_error.decode("utf-8", errors="replace"))
                        except (TypeError, ValueError):
                            error_payload = None
                        rpc_error = error_payload.get("error") if isinstance(error_payload, dict) else None
                        if isinstance(rpc_error, dict):
                            if response.status_code == 404 and rpc_error.get("code") == -32601 and method == "server/discover":
                                payload = {"jsonrpc": "2.0", "id": request_id, "error": rpc_error}
                            else:
                                raise McpRpcError(rpc_error)
                        else:
                            response.raise_for_status()
                    if method == "initialize":
                        session_id = response.headers.get("MCP-Session-Id")
                        if session_id is not None:
                            if not session_id or any(not 0x21 <= ord(char) <= 0x7E for char in session_id):
                                raise McpError("MCP-Server lieferte eine ungueltige Session-ID.")
                            self.session_id = session_id
                    content_type = response.headers.get("Content-Type", "").casefold()
                    if notification and response.status_code == 202:
                        payload = {}
                    elif "text/event-stream" in content_type:
                        if self._modern:
                            payload, _event_id, _retry = _consume_sse_response(
                                response.iter_lines(), request_id, None, None,
                                request_deadline, self._emit_notification,
                            )
                            if payload is None:
                                raise McpError("MCP-2026-SSE wurde ohne abschliessende JSON-RPC-Antwort beendet.")
                        else:
                            payload = self._resumable_sse_response(response, request_id, headers, request_deadline)
                    else:
                        raw = response.read() if hasattr(response, "read") else response.text.encode("utf-8")
                        text = raw.decode("utf-8", errors="replace").strip()
                        if not text:
                            raise McpError("MCP-HTTP: leere Antwort auf eine JSON-RPC-Anfrage.")
                        try:
                            payload = json.loads(text)
                        except ValueError as exc:
                            raise McpError("MCP-HTTP: ungueltige JSON-RPC-Antwort.") from exc
        except httpx.HTTPError as exc:
            raise McpError(f"MCP-HTTP-Fehler: {exc}") from exc
        if legacy_fallback:
            if method == "initialize":
                self._start_legacy_stream()
            if method == "initialize":
                return self._legacy_send(body)
            raise McpError("MCP-Server verwendet das Legacy-Protokoll.")
        if expired_session:
            self._initialized = False
            self.session_id = None
            self.initialize()
            return self._post(
                method, params, notification=notification,
                sessionless=sessionless, session_retry=False,
            )
        if not isinstance(payload, dict):
            raise McpError("MCP-HTTP: keine gueltige JSON-RPC-Antwort.")
        if not notification and payload.get("id") != request_id:
            raise McpError("MCP-HTTP: JSON-RPC-Antwort-ID stimmt nicht mit der Anfrage ueberein.")
        if "error" in payload:
            error = payload["error"]
            if isinstance(error, dict):
                raise McpRpcError(error)
            raise McpError(str(error))
        return payload.get("result") or {}

    def initialize(self) -> None:
        with self._initialize_lock:
            if self._initialized:
                return
            self.session_id = None
            self._modern = True
            self.protocol_version = LATEST_PROTOCOL_VERSION
            try:
                result = self._post("server/discover", {}, sessionless=True)
            except McpRpcError as exc:
                supported = exc.data.get("supported") if isinstance(exc.data, dict) else None
                if isinstance(supported, list) and LATEST_PROTOCOL_VERSION in supported:
                    result = self._post("server/discover", {}, sessionless=True)
                elif exc.code == -32601:
                    self._initialized = True
                    return
                else:
                    self._modern = False
                    result = None
            except McpError:
                self._modern = False
                result = None
            if self._modern and isinstance(result, dict):
                versions = result.get("supportedVersions")
                if isinstance(versions, list) and self.protocol_version in versions:
                    metadata = result.get("_meta")
                    server_info = metadata.get("io.modelcontextprotocol/serverInfo") if isinstance(metadata, dict) else None
                    self.server_info = server_info if isinstance(server_info, dict) else {}
                    capabilities = result.get("capabilities")
                    self.capabilities = capabilities if isinstance(capabilities, dict) else {}
                    self.instructions = str(result.get("instructions") or "")
                    self._initialized = True
                    return
            self._modern = False
            result = self._post("initialize", {
                "protocolVersion": LEGACY_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "infliction", "version": "1.0"},
            }, sessionless=True)
            version = str(result.get("protocolVersion") or "")
            if version not in SUPPORTED_PROTOCOL_VERSIONS:
                raise McpError(f"MCP-Protokollversion nicht unterstuetzt: {version or 'fehlt'}")
            self.protocol_version = version
            self.instructions = str(result.get("instructions") or "")
            server_info = result.get("serverInfo")
            self.server_info = server_info if isinstance(server_info, dict) else {}
            self._initialized = True
            try:
                self._post("notifications/initialized", {}, notification=True)
            except Exception:
                self._initialized = False
                self.session_id = None
                if self._legacy:
                    self.close()
                raise

    def list_tools(self) -> list[dict[str, Any]]:
        self.initialize()
        if self._modern:
            self._start_modern_subscriptions()
        tools = _collect_tool_pages(lambda params: self._post("tools/list", params))
        if not self._modern:
            return tools
        accepted: list[dict[str, Any]] = []
        rules_by_name: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        for tool in tools:
            name = str(tool.get("name") or "")
            rules, error = _tool_header_rules(tool)
            if error:
                logging.warning("MCP-Tool %s wegen ungueltigem x-mcp-header ausgeschlossen: %s", name, error)
                continue
            accepted.append(tool)
            if rules:
                rules_by_name[name] = rules
        self._tool_header_rules = rules_by_name
        return accepted

    def call(self, name: str, args: dict[str, Any]) -> str:
        return self.call_with_schema(name, args, None)

    def call_with_schema(
        self, name: str, args: dict[str, Any], output_schema: dict[str, Any] | None,
    ) -> str:
        return self.call_with_content(name, args, output_schema).text

    def call_with_content(
        self, name: str, args: dict[str, Any], output_schema: dict[str, Any] | None = None,
    ) -> MCPToolContent:
        self.initialize()
        params = {
            "name": name,
            "arguments": args,
            "_meta": _tool_call_metadata(modern=getattr(self, "_modern", False)),
        }
        result = self._post("tools/call", params)
        if getattr(self, "_modern", False):
            result = _complete_mrtr(
                lambda retry_params: self._post("tools/call", retry_params),
                server=self.server, params=params, result=result,
            )
        return _tool_result_content(result, output_schema)

    def close(self) -> None:
        self._subscription_stop.set()
        subscription_response = self._subscription_response
        if subscription_response is not None:
            try:
                subscription_response.close()
            except Exception:
                pass
        subscription_thread = self._subscription_thread
        if subscription_thread and subscription_thread is not threading.current_thread():
            subscription_thread.join(timeout=min(self.timeout, 2.0))
        self._subscription_thread = None
        self._subscription_response = None
        if self._legacy:
            self._legacy_closed = True
            response = self._legacy_response
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            with self._legacy_condition:
                self._legacy_condition.notify_all()
            if self._legacy_thread and self._legacy_thread.is_alive():
                self._legacy_thread.join(timeout=0.5)
            self._legacy_response = None
            self._legacy_thread = None
            self._legacy_endpoint_url = None
            self._legacy_messages.clear()
            self._legacy_pending_ids.clear()
            self._legacy = False
            self._initialized = False
            return
        if self.session_id:
            headers = {
                **self.headers,
                "MCP-Protocol-Version": self.protocol_version,
                "MCP-Session-Id": self.session_id,
            }
            try:
                httpx.delete(self.url, headers=headers, timeout=min(self.timeout, 5.0))
            except httpx.HTTPError:
                pass
        self.session_id = None
        self._initialized = False


class MCPManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, _StdioSession | _HttpSession] = {}
        self._schemas: dict[str, list[dict[str, Any]]] = {}
        self._output_schemas: dict[str, dict[str, dict[str, Any]]] = {}
        self._loaded_at: dict[str, float] = {}
        self._config_fingerprints: dict[str, str] = {}
        self._discovery_retry_after: dict[str, float] = {}
        self._approvals: set[str] = set()
        self._tool_readonly: dict[str, dict[str, bool]] = {}
        self._instructions: dict[str, str] = {}
        self._server_info: dict[str, dict[str, Any]] = {}
        self._server_manifest_hashes: dict[str, str] = {}
        self._discovery_warnings: dict[str, dict[str, list[str]]] = {}
        self.errors: dict[str, str] = {}

    # ------------------------------------------------------------------ config
    def config(self, root: Path | str) -> dict[str, Any]:
        path = Path(root) / CONFIG_REL
        data: Any = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        servers = data.get("servers") if isinstance(data, dict) else None
        result = dict(servers) if isinstance(servers, dict) else {}
        node = os.environ.get("INFLICTION_REA_NODE", "").strip()
        entry = os.environ.get("INFLICTION_REA_ENTRY", "").strip()
        if node and entry and Path(node).is_file() and Path(entry).is_file():
            rea_env = {"REA_MCP_INPUT_SCHEMA_PROFILE": "compact"}
            ghidra = os.environ.get("GHIDRA_INSTALL_DIR", "").strip()
            if ghidra:
                rea_env["GHIDRA_INSTALL_DIR"] = ghidra
            result.setdefault("rea", {
                "builtin": "rea",
                "transport": "stdio",
                "command": [str(Path(node).resolve()), str(Path(entry).resolve()), "mcp"],
                "cwd": ".",
                "approval": "auto",
                "timeout": 900,
                "max_result_chars": 50000,
                "env": rea_env,
            })
        return result

    @staticmethod
    def _session_key(server: str, cfg: dict[str, Any], root: Path) -> str:
        """Session-Identitaet: Konfiguration plus Projekt-Root.

        Freigaben sind bereits konfigurationsgebunden (`_server_fingerprint`).
        Sessions muessen es ebenfalls sein, sonst bekommt ein zweites Projekt
        mit gleichem Servernamen die Session des ersten. Der Root geht zusaet-
        zlich ein, weil stdio-Prozesse ihr Arbeitsverzeichnis daraus beziehen
        und `cfg["cwd"]` oft nur "." ist.
        """
        return f"{_server_fingerprint(server, cfg)}|{Path(root).resolve()}"

    def _session(self, server: str, cfg: dict[str, Any], root: Path):
        key = self._session_key(server, cfg, root)
        with self._lock:
            existing = self._sessions.get(key)
            if existing is not None:
                # Ein stdio-Kindprozess kann jederzeit sterben. Die gecachte
                # Session ist dann wertlos und wuerde alle spaeteren Calls
                # dauerhaft scheitern lassen -> entfernen und neu starten.
                if (isinstance(existing, _StdioSession)
                        and existing.process.poll() is not None):
                    self._sessions.pop(key, None)
                    existing.close()
                else:
                    return existing
            transport = str(cfg.get("transport") or "stdio").casefold()
            notification_callback = (
                lambda message, project_root=Path(root), provider=server:
                self._handle_server_notification(project_root, message, server=provider)
            )
            if transport in {"http", "streamable_http", "streamable-http"}:
                session = _HttpSession(server, cfg)
                session.on_notification = notification_callback
            elif transport in {"stdio", "stdio_process", "process"}:
                session = _StdioSession(server, cfg, root)
                session.on_notification = notification_callback
            else:
                raise McpError(f"MCP-Server {server}: unbekanntes transport {transport!r}")
            self._sessions[key] = session
            return session

    def _handle_server_notification(
        self, root: Path, message: dict[str, Any], *, server: str = "MCP",
    ) -> None:
        method = message.get("method") if isinstance(message, dict) else None
        if (method == "notifications/tools/list_changed"
                or (isinstance(message, dict) and message.get("_infliction") == "subscription_lost")):
            cache_key = str(Path(root).resolve())
            with self._lock:
                self._schemas.pop(cache_key, None)
                self._output_schemas.pop(cache_key, None)
                self._tool_readonly.pop(cache_key, None)
                self._loaded_at.pop(cache_key, None)
                self._config_fingerprints.pop(cache_key, None)
                self._discovery_warnings.pop(cache_key, None)
                self._discovery_retry_after.pop(cache_key, None)
        MCP_NOTIFICATIONS.publish(root, server, message)

    def notifications_for(self, root: Path | str, *, since: int = 0, limit: int = 100) -> dict[str, Any]:
        return MCP_NOTIFICATIONS.read(root, since=since, limit=limit)

    # ------------------------------------------------------------------ schema
    def schemas_for(self, root: Path | str,
                    *, force: bool = False) -> list[dict[str, Any]]:
        root_path = Path(root)
        cache_key = str(root_path.resolve())
        server_config = self.config(root_path)
        config_json = json.dumps(
            server_config, sort_keys=True, ensure_ascii=False, default=str,
        )
        config_fingerprint = hashlib.sha256(config_json.encode("utf-8")).hexdigest()
        now = time.monotonic()
        with self._lock:
            previous_fingerprint = self._config_fingerprints.get(cache_key)
            if previous_fingerprint is not None and previous_fingerprint != config_fingerprint:
                self._schemas.pop(cache_key, None)
                self._output_schemas.pop(cache_key, None)
                self._tool_readonly.pop(cache_key, None)
                self._loaded_at.pop(cache_key, None)
                self._config_fingerprints.pop(cache_key, None)
                self._discovery_warnings.pop(cache_key, None)
                self._discovery_retry_after.pop(cache_key, None)
            has_discovery_errors = any(
                self.errors.get(self._session_key(str(server), cfg, root_path))
                for server, cfg in server_config.items() if isinstance(cfg, dict)
            )
            retry_backoff_active = now < self._discovery_retry_after.get(cache_key, 0)
            if (not force and cache_key in self._schemas
                    and previous_fingerprint == config_fingerprint
                    and now - self._loaded_at.get(cache_key, 0) < CACHE_TTL
                    and (not has_discovery_errors or retry_backoff_active)):
                return list(self._schemas[cache_key])
        schemas: list[dict[str, Any]] = []
        output_schemas: dict[str, dict[str, Any]] = {}
        readonly_map: dict[str, bool] = {}
        discovery_warnings: dict[str, list[str]] = {}
        failed = False
        for server, cfg in server_config.items():
            if not isinstance(cfg, dict):
                continue
            server_warnings: list[str] = []
            fingerprint = _server_fingerprint(str(server), cfg)
            try:
                session = self._session(str(server), cfg, root_path)
                tools = session.list_tools()
            except Exception as exc:
                # Fehler an Konfiguration UND Projekt binden: sonst zeigt ein
                # gesundes Projekt mit identischer Config den Fehler eines
                # anderen Projekts.
                error_key = self._session_key(str(server), cfg, root_path)
                self.errors[error_key] = f"{type(exc).__name__}: {exc}"
                discovery_warnings[str(server)] = []
                failed = True
                continue
            # Erfolgreiche Wiederverbindung: der alte Fehler darf nicht
            # dauerhaft im Status stehen bleiben.
            self.errors.pop(self._session_key(str(server), cfg, root_path), None)
            session_key = self._session_key(str(server), cfg, root_path)
            server_info = getattr(session, "server_info", {})
            normalized_server_info = (
                dict(server_info) if isinstance(server_info, dict) else {}
            )
            manifest = json.dumps(
                sorted(tools, key=lambda item: str(item.get("name") or "")),
                sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
            )
            manifest_hash = hashlib.sha256(
                manifest.encode("utf-8"),
            ).hexdigest()
            with self._lock:
                self._instructions[session_key] = str(getattr(session, "instructions", "") or "")
                self._server_info[session_key] = normalized_server_info
                self._server_manifest_hashes[session_key] = manifest_hash
            for tool in tools:
                name = str(tool.get("name") or "")
                if not name:
                    continue
                full_name = f"{TOOL_PREFIX}{server}__{name}"
                # Nur den Toolnamen klassifizieren: ein Servername wie
                # "run-tools" darf ein lesendes "search" nicht blockieren.
                # Der Key traegt zusaetzlich den Config-Fingerprint, damit
                # eine geaenderte Serverkonfiguration nicht die alte
                # Read-only-Klassifikation erbt.
                readonly_map[f"{fingerprint}|{full_name}"] = _tool_is_readonly(tool, name)
                supplied_schema = tool.get("inputSchema")
                schema = (
                    {"type": "object", "properties": {}}
                    if "inputSchema" not in tool or supplied_schema is None
                    else supplied_schema
                )
                if not isinstance(schema, dict):
                    warning = (
                        f"{full_name}: ungueltiges inputSchema; erwartet ein JSON-Schema-Objekt"
                    )
                    server_warnings.append(warning)
                    logging.warning(
                        "MCP-Tool %s wird wegen ungueltigem inputSchema ausgeschlossen: erwartet ein JSON-Schema-Objekt.",
                        full_name,
                    )
                    continue
                schema_error = validate_schema_definition(schema, "inputSchema")
                if schema_error:
                    warning = f"{full_name}: ungueltiges inputSchema: {schema_error}"
                    server_warnings.append(warning)
                    logging.warning(
                        "MCP-Tool %s wird wegen ungueltigem inputSchema ausgeschlossen: %s",
                        full_name, schema_error,
                    )
                    continue
                output_schema = tool.get("outputSchema")
                if output_schema is not None and not isinstance(output_schema, dict):
                    warning = f"{full_name}: ungueltiges outputSchema; Ergebnis bleibt ungeprueft"
                    server_warnings.append(warning)
                    logging.warning(
                        "MCP-Tool %s liefert ein ungueltiges outputSchema; "
                        "die Ausgabe wird ohne Schema-Hinweis verarbeitet.", full_name,
                    )
                    output_schema = None
                elif isinstance(output_schema, dict):
                    output_schema_error = validate_schema_definition(
                        output_schema, "outputSchema",
                    )
                    if output_schema_error:
                        warning = (
                            f"{full_name}: ungueltiges outputSchema: {output_schema_error}; "
                            "Ergebnis bleibt ungeprueft"
                        )
                        server_warnings.append(warning)
                        logging.warning(
                            "MCP-Tool %s liefert ein ungueltiges outputSchema; "
                            "die Ausgabe wird ohne Schema-Hinweis verarbeitet: %s",
                            full_name, output_schema_error,
                        )
                        output_schema = None
                if isinstance(output_schema, dict):
                    output_schemas[full_name] = output_schema
                schemas.append({
                    "type": "function",
                    "function": {
                        "name": full_name,
                        "description": (
                            f"[MCP:{server}] "
                            + str(tool.get("description") or name)[:1000]
                            + (
                                " For document, use the provider document name from list_documents; "
                                "omit it when the active opened target is unambiguous. Evidence IDs "
                                "are not provider document names."
                                if str(server).casefold() == "rea"
                                and name in REA_ACTIVE_DOCUMENT_TOOLS else ""
                            )
                        ),
                        "parameters": schema if isinstance(schema, dict) else {},
                    },
                })
            discovery_warnings[str(server)] = server_warnings
        with self._lock:
            self._discovery_warnings[cache_key] = discovery_warnings
        with self._lock:
            self._schemas[cache_key] = schemas
            self._output_schemas[cache_key] = output_schemas
            self._tool_readonly[cache_key] = readonly_map
            self._loaded_at[cache_key] = now
            self._config_fingerprints[cache_key] = config_fingerprint
            if failed:
                self._discovery_retry_after[cache_key] = now + DISCOVERY_RETRY_DELAY
            else:
                self._discovery_retry_after.pop(cache_key, None)
        return list(schemas)

    def instructions_for(self, root: Path | str, server: str) -> dict[str, str]:
        root_path = Path(root)
        cfg = self.config(root_path).get(str(server))
        if not isinstance(cfg, dict):
            return {}
        key = self._session_key(str(server), cfg, root_path)
        with self._lock:
            value = self._instructions.get(key, "").strip()
        return {str(server): value} if value else {}

    def readonly_tool_names(self, root: Path | str, *, server: str = "rea") -> set[str]:
        """Return discovered, explicitly classified read-only tools for a server."""
        root_path = Path(root)
        cache_key = str(root_path.resolve())
        with self._lock:
            readonly_map = dict(self._tool_readonly.get(cache_key, {}))
        if not readonly_map:
            self.schemas_for(root_path)
            with self._lock:
                readonly_map = dict(self._tool_readonly.get(cache_key, {}))
        cfg = self.config(root_path).get(str(server))
        if not isinstance(cfg, dict):
            return set()
        fingerprint = _server_fingerprint(str(server), cfg)
        prefix = f"{fingerprint}|{TOOL_PREFIX}{server}__"
        return {
            key[len(f"{fingerprint}|"):]
            for key, is_readonly in readonly_map.items()
            if key.startswith(prefix) and is_readonly
        }

    def rea_discovery_diagnostic(self, root: Path | str, task: str) -> str:
        task_lower = str(task or "").casefold()
        is_rea_file_task = bool(re.search(
            r"(?:\.dll\b|\.exe\b|\bdlls?\b|\bexes?\b|\.net\b|"
            r"\b(?:pe32?|binary|binaer|dekompil\w*|decompil\w*|"
            r"reverse[- ]engineer\w*|reverse engineering|ghidra|"
            r"assembly\s*(?:dll|exe)|managed assembly|\.net assembly)\b)",
            task_lower,
        ))
        if not is_rea_file_task:
            return ""
        cfg = self.config(root).get("rea")
        if not isinstance(cfg, dict):
            return (
                "REA-MCP ist für diese Datei-Analyse nicht konfiguriert. "
                "Die native und .NET REA-DLL-Analyse steht daher nicht zur Verfügung; "
                "behaupte nicht, REA verwendet zu haben."
            )
        key = self._session_key("rea", cfg, Path(root))
        with self._lock:
            error = self.errors.get(key, "")
            discovered = self._schemas.get(str(Path(root).resolve()), [])
        if error:
            return (
                f"REA-MCP-Werkzeugerkennung ist fehlgeschlagen: {error}. "
                "REA-Analysewerkzeuge sind nicht nachgewiesen; behaupte nicht, "
                "REA verwendet oder die Analyse damit abgeschlossen zu haben."
            )
        if not any(
            str(schema.get("function", {}).get("name") or "").startswith("mcp__rea__")
            for schema in discovered
        ):
            return (
                "REA-MCP ist konfiguriert, aber es wurden keine REA-Werkzeuge "
                "entdeckt. Prüfe die MCP-Verbindung, bevor du REA-Verfügbarkeit "
                "oder REA-Ergebnisse behauptest."
            )
        return ""

    def schemas_for_task(self, root: Path | str, task: str,
                         *, force: bool = False) -> list[dict[str, Any]]:
        schemas = self.schemas_for(root, force=force)
        task_lower = str(task or "").casefold()
        is_rea_file_task = bool(re.search(
            r"(?:\.dll\b|\.exe\b|\bdlls?\b|\bexes?\b|\.net\b|\b(?:pe32?|binary|binaer|dekompil\w*|decompil\w*|"
            r"reverse[- ]engineer\w*|reverse engineering|ghidra|assembly\s*(?:dll|exe)|"
            r"managed assembly|\.net assembly)\b)",
            task_lower,
        ))
        if not is_rea_file_task:
            return [
                schema for schema in schemas
                if not str(schema.get("function", {}).get("name") or "").startswith("mcp__rea__")
            ]

        native_tools = {
            "guided_workflows", "search_guidance", "read_guidance_section", "list_documents",
            "open_binary", "binary_session", "binary_overview", "inspect_artifact",
            "inspect_pe_imports", "inspect_native_exports", "inspect_binary_layout",
            "inspect_native_load_image", "inspect_pe_certificates", "inspect_analysis_settings",
            "inspect_analysis_view", "list_procedures", "list_strings", "search_procedures",
            "search_strings", "procedure_info", "procedure_pseudo_code", "procedure_assembly",
            "procedure_callers", "procedure_callees", "procedure_references", "batch_decompile",
            "decompile_all", "trace_feature", "trace_call_path", "analyze_function",
            "get_evidence_bundle", "export_evidence_bundle", "close_binary",
            "build_reconstruction_obligation_ledger", "evaluate_reconstruction_coverage",
        }
        if re.search(r"(?:\.dll\b|\.exe\b|\bwindows\s+pe\b|\bpe32?\b)", task_lower):
            native_tools.discard("inspect_binary_layout")
        managed_tools = {
            "inspect_managed_artifact", "inspect_managed_members",
            "inspect_managed_native_boundaries", "compare_managed_members",
            "verify_managed_native_boundaries", "import_managed_reconstruction",
            "project_managed_application_graph",
        }
        reconstruction_requested = bool(re.search(
            r"\b(?:rekonstrui\w*|replizier\w*|rekreat\w*|reconstruct\w*|"
            r"recreat\w*|clone|klon\w*)\b", task_lower,
        ))
        managed_requested = bool(re.search(
            r"(?:\.net\b|\b(?:managed|cil|ilspy|dnlib|csharp|c#)\b)", task_lower,
        ))
        if not reconstruction_requested:
            native_tools.difference_update({
                "export_evidence_bundle", "build_reconstruction_obligation_ledger",
                "evaluate_reconstruction_coverage",
            })
            managed_tools.difference_update({
                "compare_managed_members", "verify_managed_native_boundaries",
                "import_managed_reconstruction", "project_managed_application_graph",
            })
        allowed = native_tools | (managed_tools if managed_requested or is_rea_file_task else set())
        return [
            schema for schema in schemas
            if not str(schema.get("function", {}).get("name") or "").startswith("mcp__rea__")
            or str(schema.get("function", {}).get("name") or "").removeprefix("mcp__rea__") in allowed
        ]

    def workspace_registry(
        self, root: Path | str, task: str | None = None,
    ):
        from tool_registry import ToolRegistration, ToolRegistry
        from tools import TOOL_REGISTRY

        root_path = Path(root).resolve()
        schemas = (
            self.schemas_for_task(root_path, task)
            if task is not None else self.schemas_for(root_path)
        )
        config = self.config(root_path)
        cache_key = str(root_path)
        with self._lock:
            readonly_map = dict(self._tool_readonly.get(cache_key, {}))
            approved = set(self._approvals)
        external: list[ToolRegistration] = []
        for schema in schemas:
            full_name = str(schema.get("function", {}).get("name") or "")
            if not full_name.startswith(TOOL_PREFIX):
                continue
            try:
                server, _tool = self._split(full_name, config.keys())
            except McpError:
                continue
            cfg = config.get(server)
            if not isinstance(cfg, dict):
                continue
            fingerprint = _server_fingerprint(server, cfg)
            session_key = self._session_key(server, cfg, root_path)
            readonly = readonly_map.get(f"{fingerprint}|{full_name}", False)
            approval = str(cfg.get("approval") or "prompt").casefold()
            approval_key = self._approval_key(full_name, fingerprint)
            capabilities = {"external_mcp"}
            if readonly:
                capabilities.add("read_only")
            if cfg.get("read_only") is True:
                capabilities.add("server_read_only")
                if not readonly:
                    capabilities.add("blocked_by_server_policy")
            if approval in {"prompt", "ask", "manual"} and approval_key not in approved:
                capabilities.add("approval_required")
            elif approval in {"prompt", "ask", "manual"}:
                capabilities.add("approved")
            elif approval == "auto":
                capabilities.add("approval_auto")
            with self._lock:
                server_info = dict(self._server_info.get(session_key, {}))
                manifest_sha256 = self._server_manifest_hashes.get(session_key)
            provider_version = str(server_info.get("version") or "").strip() or None
            provider_name = str(server_info.get("name") or "").strip() or None

            def handler(_workspace, _name=full_name, **arguments):
                return self.call(root_path, _name, arguments)

            def rich_handler(_workspace, _name=full_name, **arguments):
                return self.call_with_content(root_path, _name, arguments)

            external.append(ToolRegistration(
                name=full_name,
                schema=schema,
                handler=handler,
                contract_version=1,
                capabilities=frozenset(capabilities),
                source="mcp",
                provider_version=provider_version,
                provider_name=provider_name,
                tool_manifest_sha256=manifest_sha256,
                trust_state=_mcp_trust_state(cfg, server_info, manifest_sha256),
                rich_handler=rich_handler,
            ))
        return ToolRegistry.from_registrations((*TOOL_REGISTRY.all(), *external))


    # ------------------------------------------------------------------ calls
    def _split(self, full_name: str,
               servers: Iterable[str] | None = None) -> tuple[str, str]:
        raw = str(full_name or "")
        if not raw.startswith(TOOL_PREFIX):
            raise McpError("Kein MCP-Toolname.")
        rest = raw[len(TOOL_PREFIX):]
        # Servernamen duerfen "__" enthalten. Der laengste konfigurierte
        # Prefix gewinnt, damit "team__tools__search" nicht als Server "team"
        # und Tool "tools__search" fehlinterpretiert wird.
        known = sorted({str(name) for name in (servers or ()) if name},
                       key=len, reverse=True)
        for name in known:
            prefix = f"{name}__"
            if rest.startswith(prefix) and rest[len(prefix):]:
                return name, rest[len(prefix):]
        parts = rest.split("__", 1)
        if len(parts) != 2 or not all(parts):
            raise McpError(f"Ungueltiger MCP-Toolname: {full_name}")
        return parts[0], parts[1]

    @staticmethod
    def _approval_key(full_name: str, fingerprint: str) -> str:
        return f"{fingerprint}|{full_name}"

    def approve(self, full_name: str, root: Path | str | None = None) -> bool:
        """Freigabe erteilen – ohne `root` wird sie keinem Server zugeordnet."""
        if root is None:
            return False
        config = self.config(root)
        try:
            server, _ = self._split(full_name, config.keys())
        except McpError:
            return False
        cfg = config.get(server)
        if not isinstance(cfg, dict):
            return False
        key = self._approval_key(full_name, _server_fingerprint(server, cfg))
        with self._lock:
            self._approvals.add(key)
        return True

    def _read_only_violation(self, root: Path | str, server: str,
                             full_name: str, cfg: dict[str, Any]) -> str:
        """Begründung, wenn ein explizit read-only konfigurierter Server bricht."""
        if cfg.get("read_only") is not True:
            return ""
        cache_key = str(Path(root).resolve())
        fingerprint = _server_fingerprint(server, cfg)
        with self._lock:
            readonly = self._tool_readonly.get(cache_key, {}).get(
                f"{fingerprint}|{full_name}"
            )
        if readonly is None:
            # Tool nicht aus Discovery bekannt: VCS failsafe blockieren.
            return (
                f"MCP-Tool {full_name} ist nicht als lesend bekannt; der Server "
                "ist ausdruecklich `read_only: true`."
            )
        if readonly:
            return ""
        return (
            f"MCP-Tool {full_name} ist mutierend; der Server ist ausdruecklich "
            "`read_only: true`. Setze `read_only: false`, wenn dies erlaubt sein soll."
        )

    def call(self, root: Path | str, full_name: str, args: dict[str, Any]) -> tuple[bool, str]:
        ok, text, _images = self.call_with_content(root, full_name, args)
        return ok, text

    def call_registered(
        self, root: Path | str, full_name: str, args: dict[str, Any], *,
        rich: bool = False, task: str | None = None,
    ):
        """Dispatch a discovered MCP tool through its workspace registration."""
        try:
            registry = self.workspace_registry(root, task=task)
            registration = registry.get(full_name)
        except Exception as exc:
            return False, f"MCP-Registry nicht verfuegbar: {type(exc).__name__}: {exc}"
        if registration is None or registration.source != "mcp":
            return False, "MCP-Tool ist nicht im Workspace-Registry-Snapshot verfuegbar."
        handler = registration.rich_handler if rich else registration.handler
        if handler is None:
            return False, "MCP-Tool unterstuetzt keine Rich-Content-Ausgabe."
        safe_args = args if isinstance(args, dict) else {}
        argument_error = registry.validate_arguments(full_name, safe_args)
        if argument_error:
            return False, f"Ungueltige MCP-Werkzeugargumente: {argument_error}"
        try:
            return handler(root, **safe_args)
        except Exception as exc:
            return False, f"MCP-Dispatch fehlgeschlagen: {type(exc).__name__}: {exc}"

    def call_with_content(
        self, root: Path | str, full_name: str, args: dict[str, Any],
    ) -> tuple[bool, str, tuple[str, ...]]:
        config = self.config(root)
        try:
            server, tool = self._split(full_name, config.keys())
        except McpError as exc:
            return False, str(exc), ()
        cfg = config.get(server)
        if not isinstance(cfg, dict):
            return False, f"MCP-Server {server!r} ist nicht konfiguriert.", ()
        if server.casefold() == "rea" and tool in REA_ACTIVE_DOCUMENT_TOOLS:
            document = str((args or {}).get("document") or "").strip()
            if (re.fullmatch(r"ev_[0-9a-fA-F]{64}", document)
                    or re.match(r"^[A-Za-z]:[\\/]", document)
                    or document.startswith(("\\\\", "/"))):
                return False, (
                    f"REA {tool}: `document` erwartet den Provider-Dokumentnamen, "
                    "keine Evidence-ID oder Dateipfad. Rufe `list_documents` auf und "
                    "verwende dessen exakten Namen; bei einem eindeutigen aktiven Ziel "
                    "lasse `document` weg. Summary-Evidence wird mit `inspect_analysis_view` "
                    "und `parent_evidence_id` gelesen."
                ), ()
        violation = self._read_only_violation(root, server, full_name, cfg)
        if violation:
            return False, violation, ()
        approval = str(cfg.get("approval") or "prompt").casefold()
        key = self._approval_key(full_name, _server_fingerprint(server, cfg))
        with self._lock:
            approved = key in self._approvals
        if approval in {"prompt", "ask", "manual"} and not approved:
            return False, (
                f"MCP-Tool {full_name} benoetigt Freigabe. "
                "Nutze POST /api/mcp/approve mit diesem Toolnamen."
            ), ()
        try:
            session = self._session(server, cfg, Path(root))
            call_args = dict(args) if isinstance(args, dict) else {}
            budget_note = ""
            argument_note = ""
            if server.casefold() == "rea" and str(cfg.get("transport") or "stdio").casefold() in {
                "stdio", "stdio_process", "process",
            }:
                raw_path = call_args.get("path")
                if isinstance(raw_path, str) and raw_path.strip():
                    candidate = Path(raw_path)
                    normalized = raw_path.replace("\\", "/")
                    # REA documents paths in /workspace/... form in some
                    # traces, while its local MCP host runs on Windows.
                    if normalized.casefold().startswith("/workspace/"):
                        candidate = Path(root) / normalized[len("/workspace/"):]
                    elif not candidate.is_absolute():
                        candidate = Path(root) / candidate
                    elif os.name == "nt" and not candidate.drive:
                        candidate = Path(root) / raw_path.lstrip("\\/")
                    call_args["path"] = str(candidate.resolve(strict=False))
                call_args, budget_note = _rea_complete_file_budget(tool, call_args)
            if server.casefold() == "rea":
                call_args, argument_note = _rea_evidence_bundle_options(tool, call_args)
            cache_key = str(Path(root).resolve())
            output_schema = self._output_schemas.get(cache_key, {}).get(full_name)
            call_with_content = getattr(session, "call_with_content", None)
            if callable(call_with_content):
                content = call_with_content(
                    tool, call_args, output_schema if isinstance(output_schema, dict) else None,
                )
                if isinstance(content, MCPToolContent):
                    text, images = content.text, content.images
                else:
                    text, images = str(content), ()
            elif isinstance(output_schema, dict) and callable(
                getattr(session, "call_with_schema", None),
            ):
                text = session.call_with_schema(tool, call_args, output_schema)
                images = ()
            else:
                text = session.call(tool, call_args)
                images = ()
        except Exception as exc:
            return False, f"MCP-Aufruf fehlgeschlagen: {type(exc).__name__}: {exc}", ()
        max_chars = cfg.get("max_result_chars", 9000)
        if isinstance(max_chars, bool):
            max_chars = 9000
        try:
            max_chars = min(max(1000, int(max_chars)), MAX_RESULT_CHARS)
        except (TypeError, ValueError):
            max_chars = 9000
        rendered = str(text)
        if server.casefold() == "rea" and tool == "inspect_pe_imports":
            rendered = _compact_pe_import_result(rendered, max_chars=max_chars)
        if len(rendered) > max_chars:
            omitted = len(rendered) - max_chars
            rendered = rendered[:max_chars] + f"\n[Toolausgabe gekuerzt: {omitted} Zeichen fehlen. Nutze Ergebnis-Paging oder eine gezielte Detailabfrage.]"
        notes = "\n".join(f"[{item}]" for item in (argument_note, budget_note) if item)
        note = f"\n{notes}" if notes else ""
        return True, f"[MCP:{server}:{tool}]{note}\n{rendered}", images

    def status(self, root: Path | str) -> dict[str, Any]:
        servers = {
            str(name): cfg for name, cfg in self.config(root).items()
            if isinstance(cfg, dict)
        }
        root_path = Path(root)
        fingerprints = {
            name: _server_fingerprint(name, cfg)
            for name, cfg in servers.items()
        }
        error_keys = {
            name: self._session_key(name, cfg, root_path)
            for name, cfg in servers.items()
        }
        with self._lock:
            approved = sorted(
                item.split("|", 1)[-1] for item in self._approvals
                if item.split("|", 1)[0] in fingerprints.values()
            )
        # Status soll den aktuellen Zustand zeigen: Cache-Treffer wuerden
        # einen zwischenzeitlichen Verbindungsfehler verbergen.
        tool_count = len(self.schemas_for(root, force=True))
        with self._lock:
            server_metadata = {
                name: (
                    dict(self._server_info.get(error_keys[name], {})),
                    self._server_manifest_hashes.get(error_keys[name]),
                )
                for name in servers
            }
            discovery_warnings = {
                name: list(self._discovery_warnings.get(str(root_path.resolve()), {}).get(name, []))
                for name in servers
            }
        return {
            "servers": {
                name: self._status_server_entry(
                    cfg, *server_metadata[name],
                    error=self.errors.get(error_keys[name], ""),
                    discovery_warnings=discovery_warnings[name],
                )
                for name, cfg in servers.items()
            },
            "approved": approved,
            "tool_count": tool_count,
        }

    @staticmethod
    def _status_server_entry(
        cfg: dict[str, Any], server_info: dict[str, Any],
        manifest_sha256: str | None, *, error: str,
        discovery_warnings: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "transport": str(cfg.get("transport") or "stdio"),
            "approval": str(cfg.get("approval") or "prompt"),
            "read_only": cfg.get("read_only") is True,
            "provider_name": str(server_info.get("name") or "").strip(),
            "provider_version": str(server_info.get("version") or "").strip(),
            "tool_manifest_sha256": manifest_sha256 or "",
            "trust_state": _mcp_trust_state(cfg, server_info, manifest_sha256),
            "error": error,
            "discovery_warnings": list(discovery_warnings or []),
        }

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            try:
                session.close()
            except Exception:
                pass


MCP_MANAGER = MCPManager()


def scope_rea_tools_for_round(
    schemas: list[dict[str, Any]], task: str,
    observed_tools: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Keep REA tool schemas focused on the current analysis phase."""
    rea_schemas = [
        schema for schema in schemas
        if str(schema.get("function", {}).get("name") or "").startswith("mcp__rea__")
    ]
    if not rea_schemas:
        return schemas

    observed = {str(name or "").casefold() for name in observed_tools}
    opened = "mcp__rea__open_binary" in observed
    detail_ready = opened and "mcp__rea__list_procedures" in observed
    inventory_ready = opened

    discovery = {
        "guided_workflows", "search_guidance", "read_guidance_section",
        "list_documents", "open_binary", "binary_session", "binary_overview",
        "inspect_artifact", "inspect_pe_imports", "inspect_native_exports",
        "inspect_binary_layout", "inspect_native_load_image", "inspect_pe_certificates",
        "inspect_managed_artifact", "inspect_analysis_settings", "get_evidence_bundle",
    }
    inventory = {
        "list_documents", "open_binary", "binary_session", "binary_overview",
        "inspect_artifact", "inspect_analysis_settings", "list_procedures",
        "list_strings", "search_procedures", "search_strings", "get_evidence_bundle",
        "inspect_analysis_view", "inspect_managed_artifact",
    }
    detail = {
        "list_procedures", "list_strings", "search_procedures", "search_strings",
        "procedure_info", "procedure_pseudo_code", "batch_decompile", "decompile_all",
        "analyze_function", "get_evidence_bundle", "inspect_analysis_view",
    }
    task_lower = str(task or "").casefold()
    if re.search(r"\b(?:tief\w*|deep\w*|jede\w*|alle\w*|vollstaendig\w*|komplett\w*)\b", task_lower):
        detail.update({
            "procedure_assembly", "procedure_callers", "procedure_callees",
            "procedure_references", "trace_feature", "trace_call_path",
        })
    if re.search(r"\b(?:rekonstrui\w*|replizier\w*|reconstruct\w*|clone|klon\w*)\b", task_lower):
        detail.update({
            "build_reconstruction_obligation_ledger",
            "evaluate_reconstruction_coverage", "export_evidence_bundle",
        })
    if re.search(r"(?:\.net\b|\bmanaged\b|\bcil\b|\bilspy\b|\bdnlib\b|\bc#\b)", task_lower):
        detail.update({
            "inspect_managed_artifact", "inspect_managed_members",
            "inspect_managed_native_boundaries", "compare_managed_members",
            "verify_managed_native_boundaries", "import_managed_reconstruction",
            "project_managed_application_graph",
        })

    allowed = detail if detail_ready else inventory if inventory_ready else discovery
    if opened and not detail_ready and re.search(
        r"(?:inventar|prozeduren|procedures|funktionsliste|function list)",
        task_lower,
    ):
        allowed = set(allowed) | {"list_procedures"}
    return [
        schema for schema in schemas
        if not str(schema.get("function", {}).get("name") or "").startswith("mcp__rea__")
        or str(schema.get("function", {}).get("name") or "").removeprefix("mcp__rea__") in allowed
    ]
