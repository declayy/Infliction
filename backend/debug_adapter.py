"""Bounded Debug Adapter Protocol client for workspace debugging."""
from __future__ import annotations

import atexit
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from process_lifecycle import terminate_process_tree
from tools import ToolError, Workspace


_MAX_HEADER_BYTES = 8_192
_MAX_MESSAGE_BYTES = 8_000_000
_MAX_EVENTS = 256
_MAX_SESSIONS = 8
_MAX_IDLE_SECONDS = 1_800
_MAX_ARGUMENTS = 128
_MAX_ARGUMENT_CHARS = 4_096
_MAX_BREAKPOINTS = 200
_MAX_VARIABLES = 200
_MAX_VARIABLE_REFERENCES = 20_000
_MAX_WATCH_EXPRESSIONS = 64
_ADAPTER_PROTOCOLS = {
    "python": {
        "adapter_id": "python", "launch_type": "python",
        "entry_argument": "stopOnEntry", "python": True,
        "console": "internalConsole", "just_my_code": False,
    },
    "javascript": {
        "adapter_id": "pwa-node", "launch_type": "pwa-node",
        "entry_argument": "stopOnEntry",
    },
    "csharp": {
        "adapter_id": "coreclr", "launch_type": "coreclr",
        "entry_argument": "stopAtEntry", "environment": {},
        "just_my_code": False,
    },
    "cpp": {
        "adapter_id": "lldb-dap", "launch_type": "lldb-dap",
        "entry_argument": "stopOnEntry",
    },
}


class DebugAdapterError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_dap_message(stream: Any) -> dict[str, Any] | None:
    headers: dict[str, str] = {}
    header_size = 0
    while True:
        line = stream.readline(_MAX_HEADER_BYTES + 1)
        if not line:
            if not headers:
                return None
            raise ValueError("DAP stream ended inside a header")
        header_size += len(line)
        if header_size > _MAX_HEADER_BYTES or not line.endswith(b"\n"):
            raise ValueError("DAP header exceeds its limit or is malformed")
        if line in (b"\r\n", b"\n"):
            break
        try:
            key, value = line.decode("ascii").split(":", 1)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Malformed DAP header") from exc
        name = key.strip().casefold()
        if not name or name in headers:
            raise ValueError("Malformed or duplicate DAP header")
        headers[name] = value.strip()
    try:
        length = int(headers.get("content-length", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("DAP frame has no valid Content-Length") from exc
    if length < 0 or length > _MAX_MESSAGE_BYTES:
        raise ValueError("DAP message exceeds its size limit")
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise ValueError("DAP stream ended inside a message body")
        chunks.append(chunk)
        remaining -= len(chunk)
    try:
        message = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("DAP message body is not valid UTF-8 JSON") from exc
    if not isinstance(message, dict):
        raise ValueError("DAP message must be a JSON object")
    sequence = message.get("seq")
    if type(sequence) is not int or sequence <= 0:
        raise ValueError("DAP message seq must be a positive integer")
    kind = message.get("type")
    if kind == "request" and not isinstance(message.get("command"), str):
        raise ValueError("DAP request is missing its command")
    if kind == "response":
        if type(message.get("request_seq")) is not int or type(message.get("success")) is not bool:
            raise ValueError("DAP response has an invalid request_seq or success field")
    if kind == "event" and not isinstance(message.get("event"), str):
        raise ValueError("DAP event is missing its event name")
    if kind not in {"request", "response", "event"}:
        raise ValueError("DAP message type is invalid")
    return message


class _PendingRequest:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.response: dict[str, Any] | None = None
        self.error = ""


class DapSession:
    def __init__(self, command: list[str], cwd: Path, *, timeout: float = 20.0):
        if not command or any(not isinstance(part, str) or not part for part in command):
            raise DebugAdapterError("invalid_adapter_command", "DAP-Adapter-Befehl ist ungueltig.")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self.process = subprocess.Popen(
                command,
                cwd=str(cwd),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                bufsize=0,
                creationflags=flags,
            )
        except OSError as exc:
            raise DebugAdapterError(
                "adapter_start_failed", f"DAP-Adapter konnte nicht starten: {exc}"
            ) from exc
        self.timeout = max(0.1, float(timeout))
        self.operation_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._condition = threading.Condition()
        self._pending: dict[int, _PendingRequest] = {}
        self._events: deque[dict[str, Any]] = deque(maxlen=_MAX_EVENTS)
        self._next_sequence = 1
        self._closed = False
        self._read_error = ""
        self._stderr_tail: deque[str] = deque(maxlen=24)
        self.last_stopped_thread_id: int | None = None
        self.last_stopped_reason = ""
        self.stop_generation = 0
        self.variable_counts: dict[int, tuple[int | None, int | None, int]] = {}
        self.last_state = "starting"
        self.capabilities: dict[str, Any] = {}
        self._reader = threading.Thread(target=self._read_loop, name="infliction-dap-reader", daemon=True)
        self._stderr_reader = threading.Thread(target=self._drain_stderr, name="infliction-dap-stderr", daemon=True)
        self._reader.start()
        self._stderr_reader.start()

    def _send(self, message: dict[str, Any]) -> None:
        if self._closed or self.process.poll() is not None:
            raise DebugAdapterError("adapter_stopped", "DAP-Adapter laeuft nicht mehr.")
        raw = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > _MAX_MESSAGE_BYTES:
            raise DebugAdapterError("message_too_large", "DAP-Nachricht ueberschreitet das Groessenlimit.")
        packet = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw
        with self._write_lock:
            try:
                remaining = memoryview(packet)
                while remaining:
                    written = self.process.stdin.write(remaining)
                    if not written:
                        raise BrokenPipeError("DAP stdin accepted no bytes")
                    remaining = remaining[written:]
                self.process.stdin.flush()
            except (OSError, BrokenPipeError, AttributeError) as exc:
                raise DebugAdapterError("adapter_stopped", f"DAP-Schreiben fehlgeschlagen: {exc}") from exc

    def send_request(self, command: str, arguments: dict[str, Any] | None = None) -> int:
        if not command or len(command) > 160:
            raise DebugAdapterError("invalid_request", "DAP-Requestname ist ungueltig.")
        with self._condition:
            request_id = self._next_sequence
            self._next_sequence += 1
            pending = _PendingRequest()
            self._pending[request_id] = pending
        try:
            self._send({
                "seq": request_id,
                "type": "request",
                "command": command,
                "arguments": arguments or {},
            })
        except Exception:
            with self._condition:
                self._pending.pop(request_id, None)
            raise
        return request_id

    def notify(self, event: str, body: dict[str, Any] | None = None) -> None:
        with self._condition:
            sequence = self._next_sequence
            self._next_sequence += 1
        self._send({"seq": sequence, "type": "event", "event": event, "body": body or {}})

    def wait_response(self, request_id: int, *, timeout: float | None = None) -> dict[str, Any]:
        with self._condition:
            pending = self._pending.get(request_id)
        if pending is None:
            raise DebugAdapterError("unknown_request", f"Unbekannte DAP-Anfrage {request_id}.")
        wait_for = self.timeout if timeout is None else max(0.05, float(timeout))
        if not pending.event.wait(wait_for):
            with self._condition:
                self._pending.pop(request_id, None)
            raise DebugAdapterError("request_timeout", f"DAP-Request '{request_id}' lief ins Zeitlimit.")
        with self._condition:
            self._pending.pop(request_id, None)
        if pending.error:
            raise DebugAdapterError("adapter_stopped", pending.error)
        if pending.response is None:
            raise DebugAdapterError("invalid_response", "DAP-Adapter lieferte keine Antwort.")
        return pending.response

    def request(self, command: str, arguments: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        request_id = self.send_request(command, arguments)
        response = self.wait_response(request_id, timeout=timeout)
        if not response.get("success"):
            message = str(response.get("message") or f"DAP-Request '{command}' ist fehlgeschlagen.")
            raise DebugAdapterError("adapter_request_failed", message[:1_000])
        body = response.get("body")
        return dict(body) if isinstance(body, dict) else {}

    def wait_event(self, name: str, *, timeout: float | None = None) -> dict[str, Any]:
        deadline = time.monotonic() + (self.timeout if timeout is None else max(0.05, float(timeout)))
        with self._condition:
            while True:
                for index, message in enumerate(self._events):
                    if message.get("event") == name:
                        del self._events[index]
                        return message
                if self._read_error:
                    raise DebugAdapterError("adapter_stopped", self._read_error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DebugAdapterError("event_timeout", f"DAP-Event '{name}' kam nicht rechtzeitig.")
                self._condition.wait(remaining)

    def wait_for_stop_event(self, *, timeout: float) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0.05, float(timeout))
        terminal_events = {"stopped", "terminated", "exited"}
        with self._condition:
            while True:
                for index, message in enumerate(self._events):
                    if message.get("event") in terminal_events:
                        del self._events[index]
                        return message
                if self.last_state in {"stopped", "terminated"}:
                    return None
                if self._read_error:
                    raise DebugAdapterError("adapter_stopped", self._read_error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

    def recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._condition:
            return [dict(event) for event in list(self._events)[-max(0, min(100, limit)):]]

    def discard_events(self, *names: str) -> None:
        excluded = set(names)
        with self._condition:
            self._events = deque(
                (event for event in self._events if event.get("event") not in excluded),
                maxlen=_MAX_EVENTS,
            )

    def _read_loop(self) -> None:
        error = ""
        try:
            while not self._closed:
                message = _read_dap_message(self.process.stdout)
                if message is None:
                    break
                with self._condition:
                    if message.get("type") == "response":
                        pending = self._pending.get(message.get("request_seq"))
                        if pending is not None:
                            pending.response = message
                            pending.event.set()
                    elif message.get("type") == "event":
                        event_name = message.get("event")
                        body = message.get("body") if isinstance(message.get("body"), dict) else {}
                        if event_name == "stopped":
                            thread_id = body.get("threadId")
                            if type(thread_id) is int and thread_id > 0:
                                self.last_stopped_thread_id = thread_id
                            self.last_stopped_reason = str(body.get("reason") or "")[:120]
                            self.stop_generation += 1
                            self.variable_counts.clear()
                            self.last_state = "stopped"
                        elif event_name == "continued":
                            self.variable_counts.clear()
                            self.last_stopped_reason = ""
                            self.last_state = "running"
                        elif event_name in {"terminated", "exited"}:
                            self.last_stopped_reason = ""
                            self.last_state = "terminated"
                        self._events.append(message)
                    self._condition.notify_all()
        except (OSError, ValueError, DebugAdapterError) as exc:
            error = str(exc)
        finally:
            if not self._closed:
                code = self.process.poll()
                stderr = "\n".join(self._stderr_tail)
                detail = f"DAP-Adapter wurde beendet (Exit {code})."
                if error:
                    detail = f"DAP-Adapter-Protokollfehler: {error}"
                if stderr:
                    detail += " " + stderr[-1_500:]
                with self._condition:
                    self._read_error = detail
                    for pending in self._pending.values():
                        pending.error = detail
                        pending.event.set()
                    self._condition.notify_all()

    def _drain_stderr(self) -> None:
        try:
            while True:
                line = self.process.stderr.readline()
                if not line:
                    return
                self._stderr_tail.append(line.decode("utf-8", errors="replace").rstrip()[:500])
        except (OSError, ValueError):
            return

    def close(self) -> bool:
        if self._closed:
            return True
        self._closed = True
        with self._condition:
            for pending in self._pending.values():
                pending.error = "DAP-Sitzung wurde beendet."
                pending.event.set()
            self._condition.notify_all()
        try:
            result = terminate_process_tree(self.process, timeout=1.5)
        finally:
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass
            self._reader.join(timeout=1.0)
            self._stderr_reader.join(timeout=1.0)
        return result


def _python_adapter_command() -> list[str] | None:
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve().with_name("Infliction-DAP-Python.exe")
        return [str(executable)] if executable.is_file() else None
    interpreter = _python_interpreter()
    if interpreter and importlib.util.find_spec("debugpy") is not None:
        return [interpreter, "-u", "-m", "debugpy.adapter"]
    candidate = shutil.which("debugpy-adapter")
    return [candidate] if candidate else None


def _python_interpreter() -> str | None:
    if not getattr(sys, "frozen", False):
        prefix = Path(getattr(sys, "prefix", ""))
        base_prefix = Path(getattr(sys, "base_prefix", ""))
        if prefix == base_prefix:
            store_install = base_prefix / "python.exe"
            if store_install.is_file():
                return str(store_install.resolve())
        return str(Path(sys.executable).resolve())
    configured = os.environ.get("INFLICTION_DEBUG_PYTHON", "").strip()
    candidates = [configured, shutil.which("python"), shutil.which("python3")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    launcher = shutil.which("py")
    if launcher:
        try:
            result = subprocess.run(
                [launcher, "-3", "-c", "import sys; print(sys.executable)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=4, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            path = result.stdout.strip()
            if result.returncode == 0 and path and Path(path).is_file():
                return str(Path(path).resolve())
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _default_adapters() -> dict[str, list[str] | None]:
    adapters: dict[str, list[str] | None] = {"python": _python_adapter_command()}
    netcoredbg = shutil.which("netcoredbg")
    lldb_dap = shutil.which("lldb-dap") or shutil.which("lldb-vscode")
    js_adapter = shutil.which("js-debug-adapter")
    adapters["csharp"] = [netcoredbg, "--interpreter=vscode"] if netcoredbg else None
    adapters["cpp"] = [lldb_dap] if lldb_dap else None
    adapters["javascript"] = [js_adapter] if js_adapter else None
    return adapters


class _ManagedSession:
    def __init__(self, session: DapSession, workspace: Path, adapter: str, program: Path):
        self.session = session
        self.workspace = workspace
        self.adapter = adapter
        self.program = program
        self.created_at = time.monotonic()
        self.last_used = self.created_at
        self.watch_expressions: list[str] = []


class DebugAdapterManager:
    def __init__(
        self,
        adapter_commands: dict[str, list[str] | None] | None = None,
        *,
        max_sessions: int = _MAX_SESSIONS,
        idle_seconds: int = _MAX_IDLE_SECONDS,
        request_timeout: float = 20.0,
    ):
        self._adapters = _default_adapters() if adapter_commands is None else dict(adapter_commands)
        self.max_sessions = max(1, min(32, int(max_sessions)))
        self.idle_seconds = max(60, min(86_400, int(idle_seconds)))
        self.request_timeout = max(2.0, min(300.0, float(request_timeout)))
        self._sessions: dict[str, _ManagedSession] = {}
        self._lock = threading.RLock()

    @property
    def session_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def _reap_idle(self) -> None:
        cutoff = time.monotonic() - self.idle_seconds
        with self._lock:
            expired = [key for key, item in self._sessions.items() if item.last_used < cutoff]
            items = [self._sessions.pop(key) for key in expired]
        for item in items:
            item.session.close()

    def _adapter_status(self) -> list[dict[str, Any]]:
        available: list[dict[str, Any]] = []
        for name in ("python", "javascript", "csharp", "cpp"):
            command = self._adapters.get(name)
            protocol = _ADAPTER_PROTOCOLS[name]
            available.append({
                "adapter": name,
                "available": bool(command),
                "command": Path(command[0]).name if command else None,
                "adapter_id": protocol["adapter_id"],
                "launch_type": protocol["launch_type"],
                "transport": "stdio",
            })
            if name == "python":
                available[-1]["runtime_available"] = bool(_python_interpreter())
        for name, command in sorted(self._adapters.items()):
            if name in {"python", "javascript", "csharp", "cpp"}:
                continue
            available.append({"adapter": name, "available": bool(command), "command": Path(command[0]).name if command else None})
        return available

    def query(self, workspace: Workspace, *, action: str, **kwargs: Any) -> dict[str, Any]:
        self._reap_idle()
        try:
            if action == "status":
                with self._lock:
                    sessions = [
                        {
                            "session_id": key,
                            "adapter": item.adapter,
                            "program": workspace.rel(item.program) if item.workspace == workspace.root else "other workspace",
                            "state": item.session.last_state,
                            "idle_seconds": max(0, int(time.monotonic() - item.last_used)),
                        }
                        for key, item in self._sessions.items()
                    ]
                return {"success": True, "adapters": self._adapter_status(), "sessions": sessions}
            if action == "start":
                return self._start(workspace, **kwargs)
            session_id = str(kwargs.get("session_id") or "")
            managed = self._get_session(session_id, workspace)
            managed.last_used = time.monotonic()
            with managed.session.operation_lock:
                return self._session_action(managed, action, **kwargs)
        except DebugAdapterError as exc:
            return {"success": False, "error_code": exc.code, "error": exc.message}
        except ToolError as exc:
            return {"success": False, "error_code": "workspace_path_error", "error": str(exc)}
        except (OSError, ValueError, TypeError) as exc:
            return {"success": False, "error_code": "invalid_debug_request", "error": str(exc)[:1_000]}

    def _start(self, workspace: Workspace, **kwargs: Any) -> dict[str, Any]:
        adapter = str(kwargs.get("adapter") or "python").strip().casefold()
        command = self._adapters.get(adapter)
        if not command:
            return {
                "success": False,
                "error_code": "adapter_unavailable",
                "error": f"Kein DAP-Adapter fuer '{adapter}' verfuegbar.",
                "available_adapters": self._adapter_status(),
            }
        program = workspace.resolve(str(kwargs.get("program") or ""))
        if not program.is_file():
            return {"success": False, "error_code": "program_not_found", "error": "Debug-Datei wurde im Workspace nicht gefunden."}
        if adapter == "python" and program.suffix.casefold() not in {".py", ".pyw"}:
            return {"success": False, "error_code": "unsupported_source", "error": "Der Python-Adapter kann nur .py- oder .pyw-Dateien starten."}
        program = program.resolve()
        cwd_raw = kwargs.get("cwd")
        cwd = workspace.resolve(str(cwd_raw)) if cwd_raw else program.parent
        if not cwd.is_dir():
            return {"success": False, "error_code": "invalid_cwd", "error": "Das Debug-Arbeitsverzeichnis existiert nicht."}
        args = kwargs.get("args") or []
        if not isinstance(args, list) or len(args) > _MAX_ARGUMENTS or any(
            not isinstance(value, str) or len(value) > _MAX_ARGUMENT_CHARS for value in args
        ):
            return {"success": False, "error_code": "invalid_arguments", "error": "Debug-Argumente sind ungueltig oder ueberschreiten das Limit."}
        if sum(len(value) for value in args) > 32_000:
            return {"success": False, "error_code": "invalid_arguments", "error": "Debug-Argumente ueberschreiten das Gesamtlimit."}
        breakpoints = self._validate_breakpoints(kwargs.get("breakpoints") or [])
        function_breakpoints = self._validate_function_breakpoints(kwargs.get("function_breakpoints") or [])
        exception_filters = self._validate_exception_filters(kwargs.get("exception_filters") or [])
        breakpoint_source = (
            self._resolve_breakpoint_source(workspace.root, kwargs.get("breakpoint_path"), program)
            if breakpoints else None
        )
        protocol = _ADAPTER_PROTOCOLS.get(adapter, {
            "adapter_id": adapter, "launch_type": adapter,
            "entry_argument": "stopOnEntry",
        })
        python_interpreter = _python_interpreter() if adapter == "python" else None
        if adapter == "python" and not python_interpreter:
            return {"success": False, "error_code": "python_runtime_unavailable", "error": "Kein lokaler Python-3.10+-Interpreter fuer das Debug-Ziel gefunden."}
        with self._lock:
            if len(self._sessions) >= self.max_sessions:
                return {"success": False, "error_code": "session_limit", "error": "Maximale Anzahl paralleler Debug-Sitzungen erreicht."}
        session = DapSession(list(command), cwd, timeout=self.request_timeout)
        try:
            capabilities = session.request("initialize", {
                "clientID": "Infliction",
                "clientName": "Infliction",
                "adapterID": protocol["adapter_id"],
                "locale": "de-DE",
                "linesStartAt1": True,
                "columnsStartAt1": True,
                "pathFormat": "path",
                "supportsRunInTerminalRequest": False,
                "supportsVariableType": True,
                "supportsVariablePaging": True,
                "supportsProgressReporting": True,
            }, timeout=self.request_timeout)
            session.capabilities = capabilities
            if function_breakpoints and not capabilities.get("supportsFunctionBreakpoints", False):
                raise DebugAdapterError(
                    "unsupported_function_breakpoints",
                    "Der DAP-Adapter unterstuetzt keine Funktions-Breakpoints.",
                )
            self._ensure_breakpoint_capabilities(capabilities, breakpoints, function_breakpoints)
            advertised_filters = self._advertised_exception_filters(capabilities)
            unsupported_filters = sorted(set(exception_filters) - advertised_filters)
            if unsupported_filters:
                raise DebugAdapterError(
                    "unsupported_exception_filter",
                    "Der Adapter bietet diese Exception-Filter nicht an: " + ", ".join(unsupported_filters),
                )
            launch_arguments = {
                "name": f"Infliction: {program.name}",
                "type": protocol["launch_type"],
                "request": "launch",
                "program": str(program),
                "cwd": str(cwd),
                "args": args,
                protocol["entry_argument"]: bool(kwargs.get("stop_on_entry", True)),
                **({"python": python_interpreter, "pythonArgs": []} if python_interpreter else {}),
                **({"console": protocol["console"]} if protocol.get("console") else {}),
                **({"justMyCode": protocol["just_my_code"]}
                   if "just_my_code" in protocol else {}),
                **({"env": protocol["environment"]} if "environment" in protocol else {}),
            }
            launch_id = session.send_request("launch", launch_arguments)
            session.wait_event("initialized", timeout=self.request_timeout)
            breakpoint_result = None
            if breakpoints:
                breakpoint_result = session.request("setBreakpoints", {
                    "source": {"name": breakpoint_source.name, "path": str(breakpoint_source)},
                    "breakpoints": breakpoints,
                    "sourceModified": False,
                }, timeout=self.request_timeout)
            function_breakpoint_result = None
            if function_breakpoints:
                function_breakpoint_result = session.request("setFunctionBreakpoints", {
                    "breakpoints": function_breakpoints,
                }, timeout=self.request_timeout)
            exception_breakpoint_result = None
            if exception_filters:
                exception_breakpoint_result = session.request("setExceptionBreakpoints", {
                    "filters": exception_filters,
                }, timeout=self.request_timeout)
            if capabilities.get("supportsConfigurationDoneRequest", True):
                session.request("configurationDone", {}, timeout=self.request_timeout)
            launch_response = session.wait_response(launch_id, timeout=self.request_timeout)
            if not launch_response.get("success"):
                raise DebugAdapterError(
                    "launch_failed", str(launch_response.get("message") or "Debug-Start fehlgeschlagen.")[:1_000]
                )
            initial_stop = None
            if session.last_state == "starting":
                session.last_state = "running"
            if bool(kwargs.get("stop_on_entry", True)):
                try:
                    initial_stop = session.wait_event("stopped", timeout=min(10.0, self.request_timeout))
                    session.last_state = "stopped"
                except DebugAdapterError as exc:
                    if exc.code != "event_timeout":
                        raise
            with self._lock:
                if len(self._sessions) >= self.max_sessions:
                    raise DebugAdapterError("session_limit", "Maximale Anzahl paralleler Debug-Sitzungen erreicht.")
                session_id = secrets.token_urlsafe(18)
                self._sessions[session_id] = _ManagedSession(session, workspace.root, adapter, program)
            return {
                "success": True,
                "session_id": session_id,
                "adapter": adapter,
                "program": workspace.rel(program),
                "breakpoint_source": workspace.rel(breakpoint_source) if breakpoint_source else None,
                "state": session.last_state,
                "capabilities": capabilities,
                "breakpoints": breakpoint_result,
                "function_breakpoints": function_breakpoint_result,
                "exception_breakpoints": exception_breakpoint_result,
                "initial_stop": self._event_summary(initial_stop) if initial_stop else None,
                "events": self._summarize_events(session.recent_events()),
            }
        except Exception:
            session.close()
            raise

    @staticmethod
    def _validate_breakpoints(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list) or len(value) > _MAX_BREAKPOINTS:
            raise DebugAdapterError("invalid_breakpoints", f"Breakpoints muessen eine Liste mit maximal {_MAX_BREAKPOINTS} Eintraegen sein.")
        result: list[dict[str, Any]] = []
        for item in value:
            if type(item) is int:
                line = item
                item = {"line": line}
            if not isinstance(item, dict) or type(item.get("line")) is not int or item["line"] < 1:
                raise DebugAdapterError("invalid_breakpoints", "Jeder Breakpoint benoetigt eine positive 1-basierte Zeile.")
            entry: dict[str, Any] = {"line": item["line"]}
            for key in ("condition", "hitCondition", "logMessage"):
                content = item.get(key)
                if content is not None:
                    if not isinstance(content, str) or len(content) > 500:
                        raise DebugAdapterError("invalid_breakpoints", f"Breakpoint-Feld {key} ist ungueltig.")
                    entry[key] = content
            result.append(entry)
        return result

    @staticmethod
    def _advertised_exception_filters(capabilities: dict[str, Any]) -> set[str]:
        filters = capabilities.get("exceptionBreakpointFilters")
        if not isinstance(filters, list):
            return set()
        return {
            item["filter"]
            for item in filters
            if isinstance(item, dict) and isinstance(item.get("filter"), str)
        }

    @staticmethod
    def _validate_exception_filters(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > 64:
            raise DebugAdapterError("invalid_exception_filters", "Exception-Filter muessen eine Liste mit maximal 64 Eintraegen sein.")
        filters: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip() or len(item) > 256:
                raise DebugAdapterError("invalid_exception_filters", "Jeder Exception-Filter muss eine nichtleere Zeichenkette bis 256 Zeichen sein.")
            if item not in filters:
                filters.append(item)
        return filters

    @staticmethod
    def _validate_function_breakpoints(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list) or len(value) > _MAX_BREAKPOINTS:
            raise DebugAdapterError("invalid_function_breakpoints", f"Funktions-Breakpoints muessen eine Liste mit maximal {_MAX_BREAKPOINTS} Eintraegen sein.")
        result: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                raise DebugAdapterError("invalid_function_breakpoints", "Jeder Funktions-Breakpoint muss ein Objekt sein.")
            name = item.get("name")
            if not isinstance(name, str) or not name.strip() or len(name) > 500:
                raise DebugAdapterError("invalid_function_breakpoints", "Jeder Funktions-Breakpoint benoetigt einen Namen bis 500 Zeichen.")
            entry: dict[str, Any] = {"name": name.strip()}
            for key in ("condition", "hitCondition"):
                content = item.get(key)
                if content is not None:
                    if not isinstance(content, str) or len(content) > 500:
                        raise DebugAdapterError("invalid_function_breakpoints", f"Breakpoint-Feld {key} ist ungueltig.")
                    entry[key] = content
            result.append(entry)
        return result

    @staticmethod
    def _ensure_breakpoint_capabilities(
        capabilities: dict[str, Any],
        line_breakpoints: list[dict[str, Any]],
        function_breakpoints: list[dict[str, Any]],
    ) -> None:
        all_breakpoints = [*line_breakpoints, *function_breakpoints]
        if any("condition" in item for item in all_breakpoints) and not capabilities.get("supportsConditionalBreakpoints", False):
            raise DebugAdapterError("unsupported_conditional_breakpoint", "Der DAP-Adapter unterstuetzt keine bedingten Breakpoints.")
        if any("hitCondition" in item for item in all_breakpoints) and not capabilities.get("supportsHitConditionalBreakpoints", False):
            raise DebugAdapterError("unsupported_hit_condition", "Der DAP-Adapter unterstuetzt keine hitCondition-Breakpoints.")
        if any("logMessage" in item for item in line_breakpoints) and not capabilities.get("supportsLogPoints", False):
            raise DebugAdapterError("unsupported_logpoint", "Der DAP-Adapter unterstuetzt keine Logpoints.")

    def _get_session(self, session_id: str, workspace: Workspace) -> _ManagedSession:
        with self._lock:
            managed = self._sessions.get(session_id)
        if managed is None:
            raise DebugAdapterError("session_not_found", "Debug-Sitzung wurde nicht gefunden oder ist abgelaufen.")
        if managed.workspace != workspace.root:
            raise DebugAdapterError("workspace_mismatch", "Debug-Sitzung gehoert zu einem anderen Workspace.")
        return managed

    def _session_action(self, managed: _ManagedSession, action: str, **kwargs: Any) -> dict[str, Any]:
        session = managed.session
        if action == "set_watches":
            managed.watch_expressions = self._validate_watch_expressions(kwargs.get("expressions"))
            return {
                "success": True,
                "expression_count": len(managed.watch_expressions),
                "expressions": list(managed.watch_expressions),
            }
        if action == "watch_list":
            return {
                "success": True,
                "expression_count": len(managed.watch_expressions),
                "expressions": list(managed.watch_expressions),
            }
        if action == "watch_values":
            generation = self._require_stopped_generation(session, kwargs.get("stop_generation"))
            frame_id = kwargs.get("frame_id")
            if frame_id is not None and (type(frame_id) is not int or frame_id <= 0):
                raise DebugAdapterError("invalid_frame", "frame_id muss eine positive Ganzzahl sein.")
            results: list[dict[str, Any]] = []
            for expression in managed.watch_expressions:
                try:
                    result = self._evaluate_expression(
                        session, expression, frame_id=frame_id, context="watch", generation=generation,
                    )
                    results.append({"success": True, "expression": expression, **result})
                except DebugAdapterError as exc:
                    results.append({
                        "success": False, "expression": expression,
                        "error_code": exc.code, "error": exc.message,
                    })
            return {
                "success": True,
                "stop_generation": generation,
                "evaluated_count": len(results),
                "results": results,
            }
        if action == "set_breakpoints":
            source = self._resolve_breakpoint_source(
                managed.workspace, kwargs.get("path"), managed.program,
            )
            breakpoints = self._validate_breakpoints(kwargs.get("breakpoints") or [])
            self._ensure_breakpoint_capabilities(session.capabilities, breakpoints, [])
            body = session.request("setBreakpoints", {
                "source": {"name": source.name, "path": str(source)},
                "breakpoints": breakpoints,
                "sourceModified": False,
            }, timeout=self.request_timeout)
            return {"success": True, "breakpoints": body.get("breakpoints", [])}
        if action == "set_function_breakpoints":
            if not session.capabilities.get("supportsFunctionBreakpoints", False):
                raise DebugAdapterError("unsupported_function_breakpoints", "Der DAP-Adapter unterstuetzt keine Funktions-Breakpoints.")
            breakpoints = self._validate_function_breakpoints(kwargs.get("function_breakpoints") or [])
            self._ensure_breakpoint_capabilities(session.capabilities, [], breakpoints)
            body = session.request("setFunctionBreakpoints", {
                "breakpoints": breakpoints,
            }, timeout=self.request_timeout)
            return {"success": True, "breakpoints": body.get("breakpoints", [])}
        if action == "set_exception_breakpoints":
            filters = self._validate_exception_filters(kwargs.get("filters") or [])
            unsupported = sorted(set(filters) - self._advertised_exception_filters(session.capabilities))
            if unsupported:
                raise DebugAdapterError(
                    "unsupported_exception_filter",
                    "Der Adapter bietet diese Exception-Filter nicht an: " + ", ".join(unsupported),
                )
            body = session.request("setExceptionBreakpoints", {"filters": filters}, timeout=self.request_timeout)
            return {"success": True, "breakpoints": body.get("breakpoints", [])}
        if action == "wait_for_stop":
            timeout_ms = kwargs.get("timeout_ms", 10_000)
            if type(timeout_ms) is not int or not 1 <= timeout_ms <= 30_000:
                raise DebugAdapterError("invalid_wait_timeout", "timeout_ms muss zwischen 1 und 30000 liegen.")
            event = session.wait_for_stop_event(timeout=timeout_ms / 1000)
            if event is not None:
                return {"success": True, "state": session.last_state, "event": self._event_summary(event), "waiting": False}
            return {
                "success": True,
                "state": session.last_state,
                "reason": session.last_stopped_reason or None,
                "waiting": session.last_state not in {"stopped", "terminated"},
            }
        if action == "exception_info":
            if session.last_state != "stopped" or session.last_stopped_reason != "exception":
                raise DebugAdapterError("no_exception_stop", "Die Debug-Sitzung steht nicht an einer Exception.")
            if not session.capabilities.get("supportsExceptionInfoRequest", False):
                raise DebugAdapterError("exception_info_unsupported", "Der DAP-Adapter unterstuetzt exceptionInfo nicht.")
            thread_id = kwargs.get("thread_id") or session.last_stopped_thread_id
            if type(thread_id) is not int or thread_id <= 0:
                raise DebugAdapterError("thread_not_found", "Der Exception-Stopp hat keine gueltige Thread-ID.")
            body = session.request("exceptionInfo", {"threadId": thread_id}, timeout=self.request_timeout)
            details = body.get("details") if isinstance(body.get("details"), dict) else {}
            return {
                "success": True,
                "thread_id": thread_id,
                "exception_id": str(body.get("exceptionId") or "")[:500],
                "description": str(body.get("description") or "")[:4_000],
                "break_mode": str(body.get("breakMode") or "")[:120],
                "message": str(details.get("message") or "")[:4_000],
                "type_name": str(details.get("typeName") or "")[:500],
                "full_type_name": str(details.get("fullTypeName") or "")[:1_000],
                "evaluate_name": str(details.get("evaluateName") or "")[:1_000],
                "stack_trace": str(details.get("stackTrace") or "")[:8_000],
            }
        if action == "threads":
            body = session.request("threads", {}, timeout=self.request_timeout)
            return {"success": True, "threads": body.get("threads", [])[:200]}
        if action in {"continue", "next", "step_in", "step_out"}:
            thread_id = kwargs.get("thread_id") or session.last_stopped_thread_id
            if type(thread_id) is not int or thread_id <= 0:
                threads = session.request("threads", {}, timeout=self.request_timeout).get("threads", [])
                thread_id = next((item.get("id") for item in threads if type(item.get("id")) is int), None)
            if type(thread_id) is not int or thread_id <= 0:
                raise DebugAdapterError("thread_not_found", "Kein aktiver Debug-Thread gefunden.")
            command = {
                "continue": "continue", "next": "next", "step_in": "stepIn", "step_out": "stepOut",
            }[action]
            session.discard_events("stopped", "continued")
            previous_state = session.last_state
            previous_reason = session.last_stopped_reason
            session.last_state = "running"
            session.last_stopped_reason = ""
            try:
                body = session.request(command, {"threadId": thread_id}, timeout=self.request_timeout)
            except Exception:
                if session.last_state == "running" and previous_state == "stopped":
                    session.last_state = previous_state
                    session.last_stopped_reason = previous_reason
                raise
            if action == "continue":
                return {"success": True, "state": session.last_state, "all_threads_continued": body.get("allThreadsContinued")}
            try:
                event = session.wait_event("stopped", timeout=min(10.0, self.request_timeout))
                return {"success": True, "state": "stopped", "event": self._event_summary(event)}
            except DebugAdapterError as exc:
                if exc.code != "event_timeout":
                    raise
                return {"success": True, "state": session.last_state, "waiting": True}
        if action == "stack_trace":
            if session.last_state != "stopped":
                raise DebugAdapterError("debug_target_running", "Stacktrace ist nur verfuegbar, wenn das Debugziel angehalten ist.")
            requested_generation = kwargs.get("stop_generation")
            if requested_generation is not None:
                if type(requested_generation) is not int or requested_generation < 1:
                    raise DebugAdapterError("invalid_stop_generation", "stop_generation muss eine positive Ganzzahl sein.")
                if requested_generation != session.stop_generation:
                    raise DebugAdapterError("stale_stack_trace", "Der Debug-Stopp hat sich geaendert; beginne die Stack-Abfrage bei start_frame=0 neu.")
            thread_id = kwargs.get("thread_id") or session.last_stopped_thread_id or 1
            start = kwargs.get("start_frame", 0)
            levels = kwargs.get("levels", 40)
            if type(start) is not int or start < 0:
                raise DebugAdapterError("invalid_stack_page", "start_frame muss eine nichtnegative Ganzzahl sein.")
            if type(levels) is not int or not 1 <= levels <= 200:
                raise DebugAdapterError("invalid_stack_page", "levels muss zwischen 1 und 200 liegen.")
            body = session.request("stackTrace", {
                "threadId": thread_id, "startFrame": start, "levels": levels,
            }, timeout=self.request_timeout)
            raw_frames = body.get("stackFrames", [])
            if not isinstance(raw_frames, list):
                raise DebugAdapterError("invalid_stack_trace", "DAP-Adapter lieferte keine Stackframe-Liste.")
            frames = [frame for frame in raw_frames[:levels] if isinstance(frame, dict)]
            total_raw = body.get("totalFrames")
            total_frames = total_raw if type(total_raw) is int and total_raw >= 0 else None
            next_frame = start + len(frames)
            if total_frames is None:
                more = None
                next_start_frame = next_frame if len(frames) == levels else None
                page_complete = None
            else:
                more = next_frame < total_frames
                next_start_frame = next_frame if more else None
                page_complete = not more
            return {
                "success": True,
                "thread_id": thread_id,
                "start_frame": start,
                "returned_frames": len(frames),
                "total_frames": total_frames,
                "more": more,
                "next_start_frame": next_start_frame,
                "page_complete": page_complete,
                "stop_generation": session.stop_generation,
                "stack_frames": [self._frame_summary(frame, managed.workspace) for frame in frames],
            }
        if action == "scopes":
            generation = self._require_stopped_generation(session, kwargs.get("stop_generation"))
            frame_id = kwargs.get("frame_id")
            if type(frame_id) is not int or frame_id <= 0:
                raise DebugAdapterError("invalid_frame", "scopes benoetigt eine positive frame_id.")
            body = session.request("scopes", {"frameId": frame_id}, timeout=self.request_timeout)
            raw_scopes = body.get("scopes")
            if not isinstance(raw_scopes, list) or any(not isinstance(item, dict) for item in raw_scopes):
                raise DebugAdapterError("invalid_scopes", "DAP-Adapter lieferte keine gueltige Scope-Liste.")
            scopes = raw_scopes[:100]
            for scope in scopes:
                reference = scope.get("variablesReference", 0)
                if type(reference) is not int or not 0 <= reference <= 2_147_483_647:
                    raise DebugAdapterError("invalid_scopes", "DAP-Adapter lieferte eine ungueltige Scope-Referenz.")
                self._remember_variable_counts(
                    session, reference, scope.get("namedVariables"),
                    scope.get("indexedVariables"), generation,
                )
            return {
                "success": True,
                "stop_generation": generation,
                "returned_scopes": len(scopes),
                "total_scopes": len(raw_scopes),
                "scopes_truncated": len(raw_scopes) > len(scopes),
                "scopes": [self._scope_summary(item) for item in scopes],
            }
        if action == "variables":
            generation = self._require_stopped_generation(session, kwargs.get("stop_generation"))
            reference = kwargs.get("variables_reference")
            if type(reference) is not int or not 0 <= reference <= 2_147_483_647:
                raise DebugAdapterError("invalid_variables_reference", "variables benoetigt eine gueltige variables_reference.")
            start = kwargs.get("start", 0)
            count = kwargs.get("count", 100)
            if type(start) is not int or start < 0 or type(count) is not int or not 1 <= count <= _MAX_VARIABLES:
                raise DebugAdapterError("invalid_variable_page", f"start muss >= 0 und count zwischen 1 und {_MAX_VARIABLES} sein.")
            filter_value = kwargs.get("filter")
            if filter_value not in (None, "named", "indexed"):
                raise DebugAdapterError("invalid_variable_filter", "variables filter muss named, indexed oder nicht gesetzt sein.")
            if reference == 0:
                return {
                    "success": True, "stop_generation": generation,
                    "start": start, "returned_variables": 0, "total_variables": 0,
                    "more": False, "next_start": None, "page_complete": True,
                    "variables": [],
                }
            body = session.request("variables", {
                "variablesReference": reference,
                "filter": filter_value,
                "start": start,
                "count": count,
            }, timeout=self.request_timeout)
            raw_variables = body.get("variables")
            if not isinstance(raw_variables, list) or any(not isinstance(item, dict) for item in raw_variables):
                raise DebugAdapterError("invalid_variables", "DAP-Adapter lieferte keine gueltige Variablenliste.")
            if len(raw_variables) > count:
                raise DebugAdapterError("invalid_variables_page", "DAP-Adapter lieferte mehr Variablen als angefordert.")
            for variable in raw_variables:
                child_reference = variable.get("variablesReference", 0)
                if type(child_reference) is not int or not 0 <= child_reference <= 2_147_483_647:
                    raise DebugAdapterError("invalid_variables", "DAP-Adapter lieferte eine ungueltige Variablenreferenz.")
                self._remember_variable_counts(
                    session, child_reference, variable.get("namedVariables"),
                    variable.get("indexedVariables"), generation,
                )
            known_total = self._variable_total(session.variable_counts.get(reference), filter_value, generation)
            next_offset = start + len(raw_variables)
            if known_total is not None:
                if next_offset > known_total:
                    raise DebugAdapterError("invalid_variables_page", "DAP-Adapter lieferte mehr Variablen als die bekannte Gesamtzahl.")
                if not raw_variables and start < known_total:
                    raise DebugAdapterError("invalid_variables_page", "DAP-Adapter lieferte eine leere Seite vor dem bekannten Ende.")
                more = next_offset < known_total
                next_start = next_offset if more else None
                page_complete = not more
            elif len(raw_variables) == count:
                more = None
                next_start = next_offset
                page_complete = None
            else:
                more = False
                next_start = None
                page_complete = True
            return {
                "success": True,
                "stop_generation": generation,
                "start": start,
                "returned_variables": len(raw_variables),
                "total_variables": known_total,
                "more": more,
                "next_start": next_start,
                "page_complete": page_complete,
                "variables": [self._variable_summary(item) for item in raw_variables],
            }
        if action == "evaluate":
            generation = self._require_stopped_generation(session, kwargs.get("stop_generation"))
            expression = str(kwargs.get("expression") or "")
            frame_id = kwargs.get("frame_id")
            context = str(kwargs.get("context") or "watch")
            return self._evaluate_expression(
                session, expression, frame_id=frame_id, context=context, generation=generation,
            )
        if action == "stop":
            try:
                session.request("disconnect", {"terminateDebuggee": True, "restart": False}, timeout=min(5.0, self.request_timeout))
            except DebugAdapterError:
                pass
            session.close()
            with self._lock:
                self._sessions.pop(str(kwargs.get("session_id") or ""), None)
            return {"success": True, "state": "terminated"}
        raise DebugAdapterError("invalid_action", f"Unbekannte DAP-Aktion: {action}")

    @staticmethod
    def _validate_watch_expressions(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > _MAX_WATCH_EXPRESSIONS:
            raise DebugAdapterError(
                "invalid_watch_expressions",
                f"expressions muss eine Liste mit maximal {_MAX_WATCH_EXPRESSIONS} Ausdruecken sein.",
            )
        expressions: list[str] = []
        seen: set[str] = set()
        total_chars = 0
        for item in value:
            if not isinstance(item, str) or not item.strip() or len(item) > _MAX_ARGUMENT_CHARS:
                raise DebugAdapterError(
                    "invalid_watch_expressions",
                    f"Jeder Watch-Ausdruck muss nichtleer sein und maximal {_MAX_ARGUMENT_CHARS} Zeichen enthalten.",
                )
            expression = item.strip()
            total_chars += len(expression)
            if total_chars > 32_000:
                raise DebugAdapterError("invalid_watch_expressions", "Watch-Ausdruecke ueberschreiten zusammen 32000 Zeichen.")
            if expression not in seen:
                expressions.append(expression)
                seen.add(expression)
        return expressions

    def _evaluate_expression(
        self,
        session: DapSession,
        expression: str,
        *,
        frame_id: Any,
        context: str,
        generation: int,
    ) -> dict[str, Any]:
        if not isinstance(expression, str) or not expression.strip() or len(expression) > _MAX_ARGUMENT_CHARS:
            raise DebugAdapterError("invalid_expression", f"evaluate benoetigt einen Ausdruck mit maximal {_MAX_ARGUMENT_CHARS} Zeichen.")
        if frame_id is not None and (type(frame_id) is not int or frame_id <= 0):
            raise DebugAdapterError("invalid_frame", "frame_id muss eine positive Ganzzahl sein.")
        supported_contexts = {"watch", "repl", "hover", "clipboard", "variables"}
        if context not in supported_contexts:
            raise DebugAdapterError("invalid_evaluate_context", "evaluate context muss watch, repl, hover, clipboard oder variables sein.")
        if context == "hover" and not session.capabilities.get("supportsEvaluateForHovers", False):
            raise DebugAdapterError("unsupported_hover_evaluation", "Der DAP-Adapter annonciert keine Evaluate-Unterstuetzung fuer Hovers.")
        if context == "clipboard" and not session.capabilities.get("supportsClipboardContext", False):
            raise DebugAdapterError("unsupported_clipboard_evaluation", "Der DAP-Adapter annonciert keine Clipboard-Evaluate-Unterstuetzung.")
        body = session.request("evaluate", {
            "expression": expression,
            "frameId": frame_id,
            "context": context,
        }, timeout=self.request_timeout)
        reference = body.get("variablesReference", 0)
        if type(reference) is not int or not 0 <= reference <= 2_147_483_647:
            raise DebugAdapterError("invalid_evaluate_result", "DAP-Adapter lieferte eine ungueltige Variablenreferenz.")
        named_variables = self._count_or_none(body.get("namedVariables"))
        indexed_variables = self._count_or_none(body.get("indexedVariables"))
        self._remember_variable_counts(session, reference, named_variables, indexed_variables, generation)
        return {
            "success": True,
            "result": str(body.get("result") or "")[:8_000],
            "type": body.get("type"),
            "variables_reference": reference,
            "named_variables": named_variables,
            "indexed_variables": indexed_variables,
            "stop_generation": generation,
        }

    @staticmethod
    def _require_stopped_generation(session: DapSession, value: Any) -> int:
        if session.last_state != "stopped":
            code = "debug_target_terminated" if session.last_state == "terminated" else "debug_target_running"
            raise DebugAdapterError(code, "Scopes, Variablen und Ausdruecke sind nur an einem aktuellen Debug-Stopp verfuegbar.")
        if value is None:
            raise DebugAdapterError(
                "stop_generation_required",
                "Uebergib stop_generation aus dem aktuellen stack_trace, damit keine veralteten Debug-Referenzen gelesen werden.",
            )
        if type(value) is not int or value < 1:
            raise DebugAdapterError("invalid_stop_generation", "stop_generation muss eine positive Ganzzahl sein.")
        if value != session.stop_generation:
            raise DebugAdapterError("stale_debug_context", "Der Debug-Stopp hat sich geaendert; lade Stacktrace und Referenzen neu.")
        return value

    @staticmethod
    def _count_or_none(value: Any) -> int | None:
        return value if type(value) is int and value >= 0 else None

    @classmethod
    def _remember_variable_counts(
        cls, session: DapSession, reference: int, named: Any, indexed: Any, generation: int,
    ) -> None:
        if reference <= 0:
            return
        if reference not in session.variable_counts and len(session.variable_counts) >= _MAX_VARIABLE_REFERENCES:
            session.variable_counts.pop(next(iter(session.variable_counts)))
        session.variable_counts[reference] = (
            cls._count_or_none(named), cls._count_or_none(indexed), generation,
        )

    @staticmethod
    def _variable_total(
        counts: tuple[int | None, int | None, int] | None,
        filter_value: str | None,
        generation: int,
    ) -> int | None:
        if counts is None or counts[2] != generation:
            return None
        named, indexed, _ = counts
        if filter_value == "named":
            return named
        if filter_value == "indexed":
            return indexed
        if named is not None and indexed is not None:
            return named + indexed
        return None

    @staticmethod
    def _resolve_in_workspace(workspace: Path, raw: str) -> Path:
        ws = Workspace(str(workspace))
        path = ws.resolve(raw)
        if not path.is_file():
            raise DebugAdapterError("source_not_found", "Quell-Datei wurde im Workspace nicht gefunden.")
        return path.resolve()

    @classmethod
    def _resolve_breakpoint_source(cls, workspace: Path, raw: Any, program: Path) -> Path:
        if raw is not None:
            if not isinstance(raw, str) or not raw.strip():
                raise DebugAdapterError("invalid_breakpoint_source", "breakpoint_path muss ein Workspace-relativer Quelldateipfad sein.")
            return cls._resolve_in_workspace(workspace, raw.strip())
        if program.suffix.casefold() in {
            ".py", ".pyw", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
            ".cs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx",
        }:
            return program
        raise DebugAdapterError(
            "breakpoint_source_required",
            "Kompilierte Debugziele benoetigen fuer Zeilen-Breakpoints `breakpoint_path` (beim Start) bzw. `path` (in der Sitzung).",
        )

    @staticmethod
    def _frame_summary(frame: Any, workspace: Path) -> dict[str, Any]:
        item = frame if isinstance(frame, dict) else {}
        source = item.get("source") if isinstance(item.get("source"), dict) else {}
        path = str(source.get("path") or "")
        relative = ""
        if path:
            try:
                resolved = Path(path).resolve()
                relative = resolved.relative_to(workspace).as_posix()
            except (OSError, ValueError):
                relative = ""
        result = {
            "id": item.get("id"),
            "name": str(item.get("name") or "")[:300],
            "line": item.get("line"),
            "column": item.get("column"),
            "end_line": item.get("endLine"),
            "end_column": item.get("endColumn"),
            "source": relative or (Path(path).name if path else str(source.get("name") or "")),
            "source_in_workspace": bool(relative),
            "source_reference": source.get("sourceReference", 0),
            "source_available": type(source.get("sourceReference", 0)) is int and source.get("sourceReference", 0) > 0,
            "presentation_hint": str(item.get("presentationHint") or "")[:80],
            "can_restart": bool(item.get("canRestart")),
        }
        module_id = item.get("moduleId")
        if isinstance(module_id, str):
            result["module_id"] = module_id[:500]
        elif type(module_id) is int:
            result["module_id"] = module_id
        if isinstance(item.get("instructionPointerReference"), str):
            result["instruction_pointer_reference"] = item["instructionPointerReference"][:256]
        return result

    @staticmethod
    def _scope_summary(scope: Any) -> dict[str, Any]:
        item = scope if isinstance(scope, dict) else {}
        return {
            "name": str(item.get("name") or "")[:300],
            "variables_reference": item.get("variablesReference", 0),
            "expensive": bool(item.get("expensive")),
            "named_variables": DebugAdapterManager._count_or_none(item.get("namedVariables")),
            "indexed_variables": DebugAdapterManager._count_or_none(item.get("indexedVariables")),
        }

    @staticmethod
    def _variable_summary(variable: Any) -> dict[str, Any]:
        item = variable if isinstance(variable, dict) else {}
        return {
            "name": str(item.get("name") or "")[:300],
            "value": str(item.get("value") or "")[:2_000],
            "type": str(item.get("type") or "")[:300],
            "variables_reference": item.get("variablesReference", 0),
            "evaluate_name": str(item.get("evaluateName") or "")[:500],
            "named_variables": DebugAdapterManager._count_or_none(item.get("namedVariables")),
            "indexed_variables": DebugAdapterManager._count_or_none(item.get("indexedVariables")),
        }

    @staticmethod
    def _event_summary(event: dict[str, Any]) -> dict[str, Any]:
        body = event.get("body") if isinstance(event.get("body"), dict) else {}
        allowed = {"reason", "threadId", "allThreadsStopped", "description", "text", "exitCode", "category", "output"}
        return {"event": event.get("event"), "body": {
            key: value[:2_000] if isinstance(value, str) else value
            for key, value in body.items() if key in allowed
        }}

    @classmethod
    def _summarize_events(cls, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [cls._event_summary(event) for event in events]

    def close_all(self) -> int:
        with self._lock:
            items = list(self._sessions.values())
            self._sessions.clear()
        for item in items:
            item.session.close()
        return len(items)


DEBUG_ADAPTER_MANAGER = DebugAdapterManager()
atexit.register(DEBUG_ADAPTER_MANAGER.close_all)


def debug_adapter_tool(workspace: Workspace, **kwargs: Any) -> str:
    action = str(kwargs.pop("action", "status"))
    return json.dumps(DEBUG_ADAPTER_MANAGER.query(workspace, action=action, **kwargs), ensure_ascii=False)
