"""Bounded stdio client for workspace-scoped Language Server Protocols."""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from process_lifecycle import terminate_process_tree
from tools import IGNORE_DIRS, ToolError, Workspace, _is_linklike


_MAX_HEADER_BYTES = 8_192
_MAX_MESSAGE_BYTES = 8_000_000
_MAX_DOCUMENT_BYTES = 1_000_000
_MAX_RESULT_CHARS = 7_500
_MAX_CODE_ACTIONS = 40
_MAX_NAVIGATION_TARGETS = 20
_MAX_OPEN_DOCUMENTS = 24
_MAX_SESSIONS = 8
_MAX_DIAGNOSTIC_WALK_ENTRIES = 50_000
_MAX_DIAGNOSTIC_FILES = 10_000
_MAX_DIAGNOSTICS_PER_PAGE = 120
_MAX_DIAGNOSTIC_RESULT_CHARS = 32_000
_DIAGNOSTIC_EXCLUDED_DIRS = frozenset({
    ".git", ".infliction", ".next", ".nuxt", ".venv", "bower_components",
    "build", "coverage", "dist", "env", "node_modules", "out", "pods",
    "release", "site-packages", "target", "third_party", "vendor", "venv",
    "win-unpacked",
})


def _navigation_target_summary(value: Any, workspace: Workspace) -> dict[str, Any]:
    entries = value if isinstance(value, list) else ([value] if isinstance(value, dict) else [])
    targets: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    skipped = 0
    total = 0
    for item in entries:
        if not isinstance(item, dict):
            skipped += 1
            continue
        uri = str(item.get("uri") or item.get("targetUri") or "")
        try:
            parsed = urlsplit(uri)
            if parsed.scheme.casefold() != "file" or parsed.netloc.casefold() not in {"", "localhost"}:
                skipped += 1
                continue
            target = workspace.resolve(url2pathname(parsed.path))
        except (OSError, ValueError, ToolError):
            skipped += 1
            continue
        if not target.is_file():
            skipped += 1
            continue
        location_range = (
            item.get("range") or item.get("targetSelectionRange")
            or item.get("targetRange")
        )
        start = location_range.get("start") if isinstance(location_range, dict) else None
        if not isinstance(start, dict):
            skipped += 1
            continue
        try:
            line = int(start.get("line")) + 1
            column = int(start.get("character", 0)) + 1
        except (TypeError, ValueError):
            skipped += 1
            continue
        if line <= 0 or column <= 0:
            skipped += 1
            continue
        relative = workspace.rel(target).replace("\\", "/")
        key = (relative.casefold(), line, column)
        if key in seen:
            continue
        seen.add(key)
        total += 1
        if len(targets) < _MAX_NAVIGATION_TARGETS:
            targets.append({"path": relative, "line": line, "column": column})
    return {
        "navigation_targets": targets,
        "navigation_targets_total": total,
        "navigation_targets_skipped": skipped,
        "navigation_targets_truncated": total > len(targets),
    }
_DIAGNOSTIC_SOURCE_SUFFIXES = frozenset({
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hxx", ".rs", ".go", ".java",
    ".cs", ".rb", ".php", ".kt", ".kts", ".swift", ".ps1", ".sh", ".bash",
    ".vue", ".svelte", ".scala", ".dart", ".m", ".mm",
})
_DIAGNOSTIC_SEVERITIES = {1: "error", 2: "warning", 3: "information", 4: "hint"}

_LANGUAGES: dict[str, tuple[str, tuple[tuple[str, tuple[str, ...]], ...]]] = {
    ".py": ("python", (("pyright-langserver", ("--stdio",)), ("pylsp", ()))),
    ".pyi": ("python", (("pyright-langserver", ("--stdio",)), ("pylsp", ()))),
    ".ts": ("typescript", (("typescript-language-server", ("--stdio",)),)),
    ".tsx": ("typescriptreact", (("typescript-language-server", ("--stdio",)),)),
    ".js": ("javascript", (("typescript-language-server", ("--stdio",)),)),
    ".jsx": ("javascriptreact", (("typescript-language-server", ("--stdio",)),)),
    ".go": ("go", (("gopls", ("serve",)),)),
    ".rs": ("rust", (("rust-analyzer", ()),)),
}


class LanguageServerError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_lsp_message(stream: Any) -> dict[str, Any] | None:
    headers: dict[str, str] = {}
    header_size = 0
    while True:
        line = stream.readline(_MAX_HEADER_BYTES + 1)
        if not line:
            if not headers:
                return None
            raise ValueError("LSP stream ended inside a header")
        header_size += len(line)
        if header_size > _MAX_HEADER_BYTES or not line.endswith(b"\n"):
            raise ValueError("LSP header exceeds its limit or is malformed")
        if line in (b"\r\n", b"\n"):
            break
        try:
            key, value = line.decode("ascii").split(":", 1)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Malformed LSP header") from exc
        name = key.strip().casefold()
        if name in headers:
            raise ValueError("Duplicate LSP header")
        headers[name] = value.strip()
    raw_length = headers.get("content-length", "")
    try:
        length = int(raw_length)
    except (TypeError, ValueError) as exc:
        raise ValueError("LSP frame has no valid Content-Length") from exc
    if length < 0 or length > _MAX_MESSAGE_BYTES:
        raise ValueError("LSP message exceeds its size limit")
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise ValueError("LSP stream ended inside a message body")
        chunks.append(chunk)
        remaining -= len(chunk)
    try:
        message = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("LSP message body is not valid UTF-8 JSON") from exc
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError("LSP message is not a JSON-RPC 2.0 object")
    if "id" in message:
        request_id = message["id"]
        if request_id is not None and type(request_id) not in {int, str}:
            raise ValueError("LSP request id must be an integer, string, or null")
    return message


class LanguageServerSession:
    def __init__(self, command: list[str], cwd: Path, *, timeout: float = 20.0):
        if not command or any(not isinstance(part, str) or not part for part in command):
            raise LanguageServerError("invalid_server_command", "Language-Server-Befehl ist ungueltig.")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self.process = subprocess.Popen(
                command, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, shell=False, bufsize=0,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise LanguageServerError("server_start_failed", f"Language Server konnte nicht starten: {exc}") from exc
        self.timeout = max(0.1, float(timeout))
        self._write_lock = threading.Lock()
        self.operation_lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, dict[str, Any]] = {}
        self._next_id = 1
        self._diagnostics_lock = threading.Lock()
        self._diagnostics: dict[str, list[dict[str, Any]]] = {}
        self._diagnostic_events: dict[str, threading.Event] = {}
        self._documents: OrderedDict[str, tuple[str, str, int]] = OrderedDict()
        self._closed = False
        self._read_error = ""
        self._stderr_tail: deque[str] = deque(maxlen=32)
        self.capabilities: dict[str, Any] = {}
        self._reader = threading.Thread(target=self._read_loop, name="infliction-lsp-reader", daemon=True)
        self._stderr_reader = threading.Thread(target=self._drain_stderr, name="infliction-lsp-stderr", daemon=True)
        self._reader.start()
        self._stderr_reader.start()
        try:
            result = self.request("initialize", {
                "processId": os.getpid(),
                "clientInfo": {"name": "Infliction", "version": "1"},
                "rootUri": cwd.as_uri(), "rootPath": str(cwd),
                "workspaceFolders": [{"uri": cwd.as_uri(), "name": cwd.name or str(cwd)}],
                "capabilities": {
                    "textDocument": {
                        "synchronization": {"dynamicRegistration": False, "didSave": False},
                        "definition": {"dynamicRegistration": False, "linkSupport": True},
                        "implementation": {"dynamicRegistration": False, "linkSupport": True},
                        "typeDefinition": {"dynamicRegistration": False, "linkSupport": True},
                        "references": {"dynamicRegistration": False},
                        "hover": {"dynamicRegistration": False, "contentFormat": ["markdown", "plaintext"]},
                        "documentSymbol": {"dynamicRegistration": False, "hierarchicalDocumentSymbolSupport": True},
                        "rename": {"dynamicRegistration": False, "prepareSupport": True},
                        "codeAction": {
                            "dynamicRegistration": False,
                            "codeActionLiteralSupport": {"codeActionKind": {"valueSet": [
                                "quickfix", "refactor", "refactor.extract", "refactor.inline",
                                "refactor.move", "refactor.rewrite", "source",
                            ]}},
                            "isPreferredSupport": True,
                            "disabledSupport": True,
                            "dataSupport": True,
                            "resolveSupport": {"properties": ["edit"]},
                        },
                    },
                    "workspace": {"workspaceFolders": True, "configuration": True},
                },
                "trace": "off",
            }, timeout=self.timeout)
            if not isinstance(result, dict):
                raise LanguageServerError("invalid_initialize_result", "Language Server lieferte kein InitializeResult.")
            self.capabilities = dict(result.get("capabilities") or {})
            self.notify("initialized", {})
        except Exception:
            self.close()
            raise

    def _send(self, message: dict[str, Any]) -> None:
        if self._closed or self.process.poll() is not None:
            raise LanguageServerError("server_stopped", "Language Server laeuft nicht mehr.")
        raw = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > _MAX_MESSAGE_BYTES:
            raise LanguageServerError("message_too_large", "LSP-Nachricht ueberschreitet das Groessenlimit.")
        packet = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw
        with self._write_lock:
            try:
                remaining = memoryview(packet)
                while remaining:
                    written = self.process.stdin.write(remaining)
                    if not written:
                        raise BrokenPipeError("LSP stdin accepted no bytes")
                    remaining = remaining[written:]
                self.process.stdin.flush()
            except (OSError, BrokenPipeError, AttributeError) as exc:
                raise LanguageServerError("server_stopped", f"LSP-Schreiben fehlgeschlagen: {exc}") from exc

    def request(self, method: str, params: Any, *, timeout: float | None = None) -> Any:
        with self._pending_lock:
            request_id = self._next_id
            self._next_id += 1
            pending = {"event": threading.Event(), "result": None, "error": None}
            self._pending[request_id] = pending
        try:
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        except Exception:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise
        if not pending["event"].wait(self.timeout if timeout is None else max(0.1, timeout)):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            try:
                self.notify("$/cancelRequest", {"id": request_id})
            except LanguageServerError:
                pass
            raise LanguageServerError("request_timeout", f"LSP-Anfrage {method} ueberschritt das Zeitlimit.")
        if pending["error"] is not None:
            error = pending["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise LanguageServerError("server_request_failed", f"{method}: {message or error}")
        return pending["result"]

    def notify(self, method: str, params: Any) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                message = _read_lsp_message(self.process.stdout)
                if message is None:
                    break
                if "id" in message and ("result" in message or "error" in message):
                    with self._pending_lock:
                        pending = self._pending.pop(message["id"], None)
                    if pending is not None:
                        pending["result"] = message.get("result")
                        pending["error"] = message.get("error")
                        pending["event"].set()
                    continue
                method = message.get("method")
                params = message.get("params") or {}
                if method == "textDocument/publishDiagnostics":
                    if not isinstance(params, dict):
                        continue
                    uri = str(params.get("uri") or "")
                    raw_diagnostics = params.get("diagnostics")
                    diagnostics = []
                    if isinstance(raw_diagnostics, list):
                        for item in raw_diagnostics[:500]:
                            if not isinstance(item, dict):
                                continue
                            diagnostic = {
                                key: item[key] for key in ("range", "severity", "code", "source")
                                if key in item and isinstance(item[key], (dict, int, float, str))
                            }
                            if "message" in item:
                                diagnostic["message"] = str(item["message"])[:1_200]
                            diagnostics.append(diagnostic)
                    with self._diagnostics_lock:
                        self._diagnostics[uri] = diagnostics
                        event = self._diagnostic_events.setdefault(uri, threading.Event())
                        event.set()
                elif "id" in message:
                    self._send({"jsonrpc": "2.0", "id": message["id"], "error": {
                        "code": -32601, "message": f"Unsupported client request: {method}",
                    }})
        except Exception as exc:
            self._read_error = f"{type(exc).__name__}: {str(exc)[:240]}"
        finally:
            with self._pending_lock:
                pending = list(self._pending.values())
                self._pending.clear()
            for item in pending:
                item["error"] = {"message": self._read_error or "Language Server stream closed"}
                item["event"].set()

    def _drain_stderr(self) -> None:
        try:
            while True:
                line = self.process.stderr.readline(4_097)
                if not line:
                    break
                self._stderr_tail.append(line.decode("utf-8", errors="replace")[-1_000:])
        except (OSError, ValueError, AttributeError):
            pass

    def open_document(self, uri: str, text: str, language_id: str) -> bool:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        current = self._documents.get(uri)
        if current and current[0] == digest and current[1] == language_id:
            self._documents.move_to_end(uri)
            return False
        version = current[2] + 1 if current else 1
        with self._diagnostics_lock:
            self._diagnostic_events.setdefault(uri, threading.Event()).clear()
            self._diagnostics.pop(uri, None)
        if current:
            self.notify("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": version},
                "contentChanges": [{"text": text}],
            })
        else:
            self.notify("textDocument/didOpen", {
                "textDocument": {"uri": uri, "languageId": language_id, "version": version, "text": text},
            })
        self._documents[uri] = (digest, language_id, version)
        self._documents.move_to_end(uri)
        while len(self._documents) > _MAX_OPEN_DOCUMENTS:
            old_uri, _ = self._documents.popitem(last=False)
            self.notify("textDocument/didClose", {"textDocument": {"uri": old_uri}})
            with self._diagnostics_lock:
                self._diagnostics.pop(old_uri, None)
                self._diagnostic_events.pop(old_uri, None)
        return True

    def wait_diagnostics(
        self, uri: str, *, timeout: float = 2.0,
    ) -> tuple[list[dict[str, Any]], bool]:
        with self._diagnostics_lock:
            event = self._diagnostic_events.setdefault(uri, threading.Event())
        event.wait(max(0.0, timeout))
        with self._diagnostics_lock:
            return list(self._diagnostics.get(uri, [])), event.is_set()

    def diagnostics_received(self, uri: str) -> bool:
        with self._diagnostics_lock:
            event = self._diagnostic_events.get(uri)
            return bool(event and event.is_set())

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.process.poll() is None:
            try:
                self._closed = False
                self.request("shutdown", None, timeout=min(3.0, self.timeout))
                self.notify("exit", None)
            except Exception:
                pass
            finally:
                self._closed = True
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                terminate_process_tree(self.process, timeout=1.0)
        self._closed = True
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                stream.close()
            except (OSError, AttributeError):
                pass


class LanguageServerManager:
    def __init__(self, server_candidates: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] | None = None):
        self.server_candidates = server_candidates if server_candidates is not None else {
            spec[0]: spec[1] for spec in _LANGUAGES.values()
        }
        self._sessions: OrderedDict[tuple[str, str], LanguageServerSession] = OrderedDict()
        self._lock = threading.RLock()

    def _resolve(self, language: str) -> list[str]:
        candidates = self.server_candidates.get(language, ())
        for executable, args in candidates:
            resolved = shutil.which(executable)
            if resolved and Path(resolved).suffix.casefold() not in {".cmd", ".bat"}:
                return [resolved, *args]
        raise LanguageServerError(
            "server_not_found",
            f"Kein Language Server fuer {language} gefunden. Unterstuetzte Programme: "
            + (", ".join(executable for executable, _args in candidates)
               or "keine konfiguriert")
            + ". Installiere eines davon und fuege es zu PATH hinzu.",
        )

    def status(self, workspace: Workspace) -> dict[str, Any]:
        servers = {}
        for extension, (language, candidates) in _LANGUAGES.items():
            servers.setdefault(language, {
                "extensions": [], "available": False, "command": None,
                "supported_executables": [],
            })
            servers[language]["extensions"].append(extension)
            for executable, _args in candidates:
                if executable not in servers[language]["supported_executables"]:
                    servers[language]["supported_executables"].append(executable)
            for executable, _args in candidates:
                resolved = shutil.which(executable)
                if resolved and Path(resolved).suffix.casefold() not in {".cmd", ".bat"}:
                    servers[language]["available"] = True
                    servers[language]["command"] = resolved
                    break
        with self._lock:
            active = [
                {"language": language, "workspace": root, "running": session.process.poll() is None}
                for (root, language), session in self._sessions.items()
            ]
        return {"success": True, "workspace": str(Path(workspace.root).resolve()), "servers": servers, "active_sessions": active}

    def workspace_diagnostics(
        self, workspace: Workspace, *, path: str = ".", offset: int = 0,
        limit: int = 10, snapshot: str = "", diagnostics_wait_ms: int = 1_000,
    ) -> dict[str, Any]:
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise LanguageServerError("invalid_offset", "offset muss eine nichtnegative Ganzzahl sein.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise LanguageServerError("invalid_limit", "limit muss zwischen 1 und 20 liegen.")
        if isinstance(diagnostics_wait_ms, bool) or not isinstance(diagnostics_wait_ms, int) or not 0 <= diagnostics_wait_ms <= 5_000:
            raise LanguageServerError("invalid_wait", "diagnostics_wait_ms muss zwischen 0 und 5000 liegen.")
        try:
            root = workspace.resolve(path)
        except (ToolError, ValueError) as exc:
            raise LanguageServerError("invalid_path", str(exc)[:240]) from exc
        if not root.is_dir():
            raise LanguageServerError("not_a_directory", "Der Pfad ist kein Workspace-Ordner.")

        ignored_names = {name.casefold() for name in IGNORE_DIRS | _DIAGNOSTIC_EXCLUDED_DIRS}
        entries: list[tuple[str, str, Path, int, int]] = []
        scan_errors: list[dict[str, str]] = []
        scan_error_count = 0
        excluded_samples: list[str] = []
        excluded_count = 0
        unsupported_file_count = 0
        unsupported_file_samples: list[str] = []
        visited_entries = 0
        inventory_truncated = False

        def on_walk_error(exc: OSError) -> None:
            nonlocal scan_error_count
            scan_error_count += 1
            if len(scan_errors) < 20:
                scan_errors.append({"path": str(getattr(exc, "filename", "") or root), "message": str(exc)[:300]})

        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False, onerror=on_walk_error):
            current = Path(dirpath)
            retained = []
            for name in sorted(dirnames, key=str.casefold):
                child = current / name
                if name.casefold() in ignored_names or _is_linklike(child):
                    excluded_count += 1
                    if len(excluded_samples) < 20:
                        excluded_samples.append(workspace.rel(child)[:300])
                    continue
                retained.append(name)
            dirnames[:] = retained
            for name in sorted(filenames, key=str.casefold):
                visited_entries += 1
                if visited_entries > _MAX_DIAGNOSTIC_WALK_ENTRIES:
                    inventory_truncated = True
                    break
                target = current / name
                spec = _LANGUAGES.get(target.suffix.casefold())
                if _is_linklike(target):
                    continue
                if spec is None:
                    if target.suffix.casefold() in _DIAGNOSTIC_SOURCE_SUFFIXES:
                        unsupported_file_count += 1
                        if len(unsupported_file_samples) < 20:
                            unsupported_file_samples.append(workspace.rel(target).replace("\\", "/")[:300])
                    continue
                try:
                    stat = target.stat()
                    rel_path = workspace.rel(target).replace("\\", "/")
                except OSError as exc:
                    scan_error_count += 1
                    if len(scan_errors) < 20:
                        scan_errors.append({"path": workspace.rel(target)[:300], "message": str(exc)[:300]})
                    continue
                entries.append((rel_path, spec[0], target, stat.st_size, stat.st_mtime_ns))
                if len(entries) >= _MAX_DIAGNOSTIC_FILES:
                    inventory_truncated = True
                    break
            if inventory_truncated:
                break

        entries.sort(key=lambda item: (item[0].casefold(), item[0]))
        digest = hashlib.sha256()
        for rel_path, language, _target, size, modified_ns in entries:
            digest.update(f"{rel_path}\0{language}\0{size}\0{modified_ns}\n".encode("utf-8"))
        current_snapshot = digest.hexdigest()
        if snapshot and snapshot != current_snapshot:
            raise LanguageServerError("stale_snapshot", "Der Workspace-Dateiindex hat sich seit der letzten Seite geaendert; starte mit offset=0 neu.")
        if offset and not snapshot:
            raise LanguageServerError("missing_snapshot", "Folgeseiten brauchen den snapshot der ersten Seite.")

        page = entries[offset:offset + limit]
        file_rows: list[dict[str, Any]] = []
        diagnostics: list[dict[str, Any]] = []
        total_diagnostics = 0
        unstructured_diagnostics = 0
        pending_files = 0
        failed_files = 0
        oversized_files = 0
        diagnostics_truncated = False
        for rel_path, language, target, size, modified_ns in page:
            row: dict[str, Any] = {
                "path": rel_path, "language": language,
                "diagnostics_received": False, "diagnostic_count": 0,
            }
            if size > _MAX_DOCUMENT_BYTES:
                row.update({"error_code": "document_too_large", "error": f"Datei ueberschreitet {_MAX_DOCUMENT_BYTES} Bytes."})
                file_rows.append(row)
                oversized_files += 1
                failed_files += 1
                continue
            try:
                before = target.stat()
            except OSError as exc:
                row.update({"error_code": "file_stat_failed", "error": str(exc)[:300]})
                file_rows.append(row)
                failed_files += 1
                continue
            if before.st_size != size or before.st_mtime_ns != modified_ns:
                row.update({"error_code": "file_changed", "error": "Datei hat sich seit dem Dateiindex geaendert; starte mit offset=0 neu."})
                file_rows.append(row)
                failed_files += 1
                continue
            try:
                result = self.query(
                    workspace, action="diagnostics", path=rel_path,
                    diagnostics_wait_ms=diagnostics_wait_ms,
                )
            except LanguageServerError as exc:
                row.update({"error_code": exc.code, "error": exc.message})
                file_rows.append(row)
                failed_files += 1
                continue
            try:
                after = target.stat()
            except OSError as exc:
                row.update({"error_code": "file_stat_failed", "error": str(exc)[:300]})
                file_rows.append(row)
                failed_files += 1
                continue
            if after.st_size != size or after.st_mtime_ns != modified_ns:
                row.update({"error_code": "file_changed", "error": "Datei hat sich waehrend der Diagnose geaendert; starte mit offset=0 neu."})
                file_rows.append(row)
                failed_files += 1
                continue
            raw_diagnostics = result.get("result") if isinstance(result, dict) else None
            raw_diagnostics = raw_diagnostics if isinstance(raw_diagnostics, list) else []
            received = bool(result.get("diagnostics_received"))
            row["diagnostics_received"] = received
            row["diagnostic_count"] = len(raw_diagnostics)
            if not received:
                row["diagnostics_pending"] = True
                pending_files += 1
            total_diagnostics += len(raw_diagnostics)
            for item in raw_diagnostics:
                if len(diagnostics) >= _MAX_DIAGNOSTICS_PER_PAGE:
                    diagnostics_truncated = total_diagnostics > len(diagnostics)
                    break
                if not isinstance(item, dict):
                    continue
                severity_code = item.get("severity")
                severity = _DIAGNOSTIC_SEVERITIES.get(severity_code, "unknown") if type(severity_code) is int else "unknown"
                raw_range = item.get("range") if isinstance(item.get("range"), dict) else {}
                start = raw_range.get("start") if isinstance(raw_range.get("start"), dict) else {}
                end = raw_range.get("end") if isinstance(raw_range.get("end"), dict) else {}
                line = start.get("line") if type(start.get("line")) is int and start["line"] >= 0 else None
                column = start.get("character") if type(start.get("character")) is int and start["character"] >= 0 else None
                end_line = end.get("line") if type(end.get("line")) is int and end["line"] >= 0 else None
                end_column = end.get("character") if type(end.get("character")) is int and end["character"] >= 0 else None
                normalized = {
                    "path": rel_path,
                    "line": line + 1 if line is not None else None,
                    "column": column + 1 if column is not None else None,
                    "end_line": end_line + 1 if end_line is not None else None,
                    "end_column": end_column + 1 if end_column is not None else None,
                    "severity": severity, "severity_code": severity_code if type(severity_code) is int else None,
                    "code": str(item.get("code"))[:160] if item.get("code") is not None else None,
                    "source": str(item.get("source"))[:160] if item.get("source") is not None else None,
                    "message": str(item.get("message") or "")[:800],
                }
                diagnostics.append(normalized)
                if normalized["line"] is None or severity == "unknown" or not normalized["message"]:
                    unstructured_diagnostics += 1
            file_rows.append(row)

        more = offset + len(page) < len(entries)
        next_offset = offset + len(page) if more else None
        page_diagnostics_complete = (
            not pending_files and not failed_files and not diagnostics_truncated
            and not unstructured_diagnostics
            and len(page) == min(limit, max(0, len(entries) - offset))
        )
        result = {
            "success": True, "action": "workspace_diagnostics",
            "workspace": workspace.rel(root).replace("\\", "/"),
            "snapshot": current_snapshot, "offset": offset, "limit": limit,
            "files_total": len(entries), "files_total_known": not inventory_truncated,
            "files_processed": len(page),
            "files_checked": sum(1 for row in file_rows if row.get("diagnostics_received")),
            "more": more, "next_offset": next_offset,
            "scan_complete": not inventory_truncated and scan_error_count == 0,
            "scan_capped": inventory_truncated,
            "page_diagnostics_complete": page_diagnostics_complete,
            "coverage_complete": offset == 0 and not more and page_diagnostics_complete and not inventory_truncated and not scan_error_count and not unsupported_file_count,
            "diagnostics_count": total_diagnostics,
            "unstructured_diagnostics_count": unstructured_diagnostics,
            "diagnostics_truncated": diagnostics_truncated,
            "diagnostics": diagnostics,
            "files": file_rows,
            "pending_files": pending_files, "failed_files": failed_files,
            "oversized_files": oversized_files,
            "unsupported_file_count": unsupported_file_count,
            "unsupported_file_samples": unsupported_file_samples,
            "scan_errors": scan_errors,
            "scan_error_count": scan_error_count,
            "excluded_directory_count": excluded_count,
            "excluded_directory_samples": excluded_samples,
        }
        while diagnostics and len(json.dumps(result, ensure_ascii=False)) > _MAX_DIAGNOSTIC_RESULT_CHARS:
            diagnostics.pop()
            result["diagnostics_truncated"] = True
            result["page_diagnostics_complete"] = False
            result["coverage_complete"] = False
        return result

    def query(
        self, workspace: Workspace, *, action: str, path: str = "", line: int = 0,
        character: int = 0, include_declaration: bool = True,
        diagnostics_wait_ms: int = 1_000, direction: str = "incoming",
        offset: int = 0, limit: int = 10, snapshot: str = "", kind: str = "",
        new_name: str = "",
    ) -> dict[str, Any]:
        action = str(action or "").casefold()
        if action == "status":
            return self.status(workspace)
        if action not in {
            "diagnostics", "symbols", "definition", "implementation", "type_definition",
            "references", "hover", "call_hierarchy", "workspace_diagnostics", "code_actions", "rename",
        }:
            raise LanguageServerError("invalid_action", "Unbekannte LSP-Aktion.")
        if action == "rename":
            if not isinstance(new_name, str) or not new_name.strip():
                raise LanguageServerError("invalid_name", "Für rename ist ein nichtleerer new_name erforderlich.")
            new_name = new_name.strip()
            if len(new_name) > 128 or any(ord(char) < 32 for char in new_name):
                raise LanguageServerError("invalid_name", "new_name muss höchstens 128 Zeichen lang und ohne Steuerzeichen sein.")
        direction = str(direction or "").casefold()
        code_actions_total: int | None = None
        code_actions_truncated = False
        if action == "call_hierarchy" and direction not in {"incoming", "outgoing"}:
            raise LanguageServerError("invalid_direction", "Call-Hierarchy-Richtung muss incoming oder outgoing sein.")
        if (isinstance(line, bool) or not isinstance(line, int) or line < 0
                or isinstance(character, bool) or not isinstance(character, int) or character < 0):
            raise LanguageServerError("invalid_position", "Zeile und Zeichenposition muessen nichtnegative Ganzzahlen sein.")
        if isinstance(diagnostics_wait_ms, bool) or not isinstance(diagnostics_wait_ms, int) or not 0 <= diagnostics_wait_ms <= 5_000:
            raise LanguageServerError("invalid_wait", "diagnostics_wait_ms muss zwischen 0 und 5000 liegen.")
        if action == "workspace_diagnostics":
            return self.workspace_diagnostics(
                workspace, path=path or ".", offset=offset, limit=limit,
                snapshot=snapshot, diagnostics_wait_ms=diagnostics_wait_ms,
            )
        try:
            target = workspace.resolve(path)
        except (ToolError, ValueError) as exc:
            raise LanguageServerError("invalid_path", str(exc)[:240]) from exc
        if not target.is_file():
            raise LanguageServerError("not_a_file", "Der Pfad ist keine Workspace-Datei.")
        spec = _LANGUAGES.get(target.suffix.casefold())
        if spec is None:
            raise LanguageServerError("unsupported_language", f"Kein eingebautes LSP-Profil fuer {target.suffix or 'diese Dateiart'}.")
        language_id, candidates = spec
        try:
            if target.stat().st_size > _MAX_DOCUMENT_BYTES:
                raise LanguageServerError("document_too_large", f"LSP-Dateien sind auf {_MAX_DOCUMENT_BYTES} Bytes begrenzt.")
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise LanguageServerError("unsupported_encoding", "LSP-Datei muss UTF-8-kodiert sein.") from exc
        except OSError as exc:
            raise LanguageServerError("read_failed", f"Datei konnte nicht gelesen werden: {exc}") from exc
        uri = target.as_uri()
        root = str(Path(workspace.root).resolve())
        key = (root.casefold(), language_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is not None and (session.process.poll() is not None or session._read_error):
                self._sessions.pop(key, None)
                with session.operation_lock:
                    session.close()
                session = None
            if session is None:
                command = self._resolve(language_id)
                while len(self._sessions) >= _MAX_SESSIONS:
                    _old_key, old_session = self._sessions.popitem(last=False)
                    with old_session.operation_lock:
                        old_session.close()
                session = LanguageServerSession(command, Path(root))
                self._sessions[key] = session
            self._sessions.move_to_end(key)
        with session.operation_lock:
            changed = session.open_document(uri, text, language_id)
            if action == "diagnostics":
                value, diagnostics_received = session.wait_diagnostics(
                    uri,
                    timeout=(diagnostics_wait_ms / 1000
                             if changed or not session.diagnostics_received(uri) else 0),
                )
            else:
                position = {"line": line, "character": character}
                params: dict[str, Any] = {"textDocument": {"uri": uri}}
                method = {
                    "symbols": "textDocument/documentSymbol",
                    "definition": "textDocument/definition",
                    "implementation": "textDocument/implementation",
                    "type_definition": "textDocument/typeDefinition",
                    "references": "textDocument/references",
                    "hover": "textDocument/hover",
                    "call_hierarchy": "textDocument/prepareCallHierarchy",
                    "code_actions": "textDocument/codeAction",
                    "rename": "textDocument/rename",
                }[action]
                if action == "code_actions":
                    params["range"] = {"start": position, "end": position}
                    params["context"] = {"diagnostics": []}
                    requested_kind = str(kind or "").strip()
                    if len(requested_kind) > 120:
                        raise LanguageServerError("invalid_kind", "LSP-Code-Action-Kind ist auf 120 Zeichen begrenzt.")
                    if requested_kind:
                        params["context"]["only"] = [requested_kind]
                elif action != "symbols":
                    params["position"] = position
                if action == "rename":
                    params["newName"] = new_name
                if action == "references":
                    params["context"] = {"includeDeclaration": bool(include_declaration)}
                if not session.capabilities.get({
                    "symbols": "documentSymbolProvider", "definition": "definitionProvider",
                    "implementation": "implementationProvider",
                    "type_definition": "typeDefinitionProvider",
                    "references": "referencesProvider", "hover": "hoverProvider",
                    "call_hierarchy": "callHierarchyProvider",
                    "code_actions": "codeActionProvider",
                    "rename": "renameProvider",
                }[action]):
                    raise LanguageServerError("feature_not_supported", f"Der Language Server bietet {action} nicht an.")
                if action == "rename":
                    provider = session.capabilities.get("renameProvider")
                    if isinstance(provider, dict) and provider.get("prepareProvider"):
                        prepared = session.request("textDocument/prepareRename", {
                            "textDocument": {"uri": uri}, "position": position,
                        })
                        if prepared is None:
                            raise LanguageServerError("rename_not_available", "An der Cursorposition gibt es kein eindeutig umbenennbares Symbol.")
                    value = session.request(method, params)
                else:
                    value = session.request(method, params)
                if action == "code_actions":
                    actions = value if isinstance(value, list) else []
                    code_actions_total = len(actions)
                    code_actions_truncated = len(actions) > _MAX_CODE_ACTIONS
                    provider = session.capabilities.get("codeActionProvider")
                    can_resolve = isinstance(provider, dict) and bool(provider.get("resolveProvider"))
                    actions = actions[:_MAX_CODE_ACTIONS]
                    if can_resolve:
                        resolved_actions = []
                        for item in actions:
                            if isinstance(item, dict) and "edit" not in item and "data" in item:
                                try:
                                    resolved = session.request("codeAction/resolve", item)
                                    if isinstance(resolved, dict):
                                        item = resolved
                                except LanguageServerError as exc:
                                    item = dict(item)
                                    item["resolve_error"] = exc.message[:240]
                            resolved_actions.append(item)
                        actions = resolved_actions
                    value = actions
                if action == "call_hierarchy":
                    prepared = value if isinstance(value, list) else []
                    prepared_items = prepared[:8]
                    call_method = (
                        "callHierarchy/incomingCalls" if direction == "incoming"
                        else "callHierarchy/outgoingCalls"
                    )
                    call_groups = []
                    for item in prepared_items:
                        calls = session.request(call_method, {"item": item})
                        call_rows = calls if isinstance(calls, list) else []
                        call_groups.append({"item": item, "calls": call_rows[:20],
                                            "truncated": len(call_rows) > 20})
                    value = {
                        "direction": direction, "items": prepared_items,
                        "calls": call_groups, "truncated": len(prepared) > len(prepared_items),
                    }
        result = {
            "success": True, "action": action, "language": language_id,
            "path": workspace.rel(target).replace("\\", "/"), "server": session.process.args[0],
            "result": value,
        }
        if action in {"definition", "implementation", "type_definition", "references"}:
            result.update(_navigation_target_summary(value, workspace))
        if action == "code_actions":
            result["actions_total"] = code_actions_total or 0
            result["actions_truncated"] = code_actions_truncated
        if action == "diagnostics":
            result["diagnostics_received"] = diagnostics_received
            if not diagnostics_received:
                result["diagnostics_pending"] = True
        if len(json.dumps(result, ensure_ascii=False)) > _MAX_RESULT_CHARS:
            if isinstance(value, list):
                while value and len(json.dumps(result, ensure_ascii=False)) > _MAX_RESULT_CHARS - 256:
                    value.pop()
                result["result_truncated"] = True
                result["items_returned"] = len(value)
            if len(json.dumps(result, ensure_ascii=False)) > _MAX_RESULT_CHARS:
                result["result"] = None
                result["success"] = False
                result["error_code"] = "result_too_large"
                result["message"] = "LSP-Ergebnis ueberschreitet das Ausgabebudget; Ergebnis gezielter abfragen."
        return result

    def close_all(self) -> int:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        if sessions:
            from concurrent.futures import ThreadPoolExecutor

            def close_session(session: LanguageServerSession) -> None:
                with session.operation_lock:
                    session.close()

            with ThreadPoolExecutor(max_workers=min(len(sessions), _MAX_SESSIONS)) as pool:
                list(pool.map(close_session, sessions))
        return len(sessions)


LANGUAGE_SERVER_MANAGER = LanguageServerManager()


def language_server_tool(
    workspace: Workspace, *, action: str, path: str = "", line: int = 0,
    character: int = 0, include_declaration: bool = True,
    diagnostics_wait_ms: int = 1_000, direction: str = "incoming",
    offset: int = 0, limit: int = 10, snapshot: str = "", kind: str = "",
    new_name: str = "",
) -> str:
    try:
        result = LANGUAGE_SERVER_MANAGER.query(
            workspace, action=action, path=path, line=line, character=character,
            include_declaration=include_declaration,
            diagnostics_wait_ms=diagnostics_wait_ms, direction=direction,
            offset=offset, limit=limit, snapshot=snapshot,
            kind=kind,
            new_name=new_name,
        )
    except LanguageServerError as exc:
        result = {"success": False, "error_code": exc.code, "error": exc.message}
    return json.dumps(result, ensure_ascii=False)
