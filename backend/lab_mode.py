"""Infliction Lab Mode - explizite, protokollierte Analyse- und Angriffs-Session.

Der Lab-Mode ist die opt-in Erweiterung der read-only REA.  Er enthaelt echte
Mechanismen fuer:

  * Lesen/Schreiben/Patch/Freeze
  * Allokieren, Schutzflags, DLL- und Shellcode-Injection
  * Debugger-Attach, echte Hardware-Breakpoints ueber Thread-Kontexte
  * Kernel-Treiber-Bruecke (WDM) und DBVM-Erkennung
  * HID-Inventar und HID-/SendInput-Emulation
  * Auto-Assembler und Disassembler
  * Lua-5.x-Bruecke mit Speicher-API
  * operative Mehrschritt-Scans und Pointerketten
  * dauerhafte Investigation-Notes auf Platte

Harte Regeln:
  * Kein automatischer Lab-Start; jede Session braucht ein explizites Token.
  * Injection, Kernel, Input und Debugger sind separate Opt-ins.
  * Jede Mutation wird protokolliert (SHA-256 vorher/nachher, SSE-Ereignis).
  * Der read-only REA-Pfad bleibt unveraendert; Lab ist keine stille Eskalation.
"""
from __future__ import annotations

import ast
import ctypes
import hashlib
import json
import math
import os
import re
import secrets
import struct
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from investigation_store import InvestigationStore, _cap_confidence
from scan_workflows import ScanError, ScanWorkflow

LAB_CAPABILITIES = frozenset({
    "read", "write", "patch", "freeze", "debug", "script", "notes",
    "inject", "kernel", "input", "asm", "lua", "scan",
})

PAGE_READWRITE = 0x04
PAGE_EXECUTE_READWRITE = 0x40
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_OPERATION = 0x0008
PROCESS_CREATE_THREAD = 0x0002
THREAD_GET_CONTEXT = 0x0008
THREAD_SET_CONTEXT = 0x0010
THREAD_SUSPEND_RESUME = 0x0002
THREAD_QUERY_INFORMATION = 0x0040

CONTEXT_AMD64 = 0x00100000
CONTEXT_DEBUG_REGISTERS = 0x00100010
CONTEXT_SIZE_X64 = 0x4D0
CONTEXT_SIZE_X86 = 0x2CC
MAX_BREAKPOINTS = 4
# Ressourcen-Obergrenzen sind nur gegen versehentliche OOM-Faelle gedacht,
# keine kuenstliche Funktionssperre. Sie liegen bewusst sehr hoch.
MAX_PATCH_BYTES = 256 * 1024 * 1024
MAX_LUA_SOURCE = 1_000_000
MAX_NOTES = 100_000
MAX_INJECT_BYTES = 64 * 1024 * 1024
MAX_SCRIPT_BYTES = 1_000_000
MAX_REMOTE_ARGS = 16
# Session-Hygiene: explizite Lab-Sessions sind kurzlebig und begrenzt. Der
# Token bleibt geheim; `session_id` ist die oeffentliche Referenz in SSE/UI.
MAX_LAB_SESSIONS = 16
LAB_SESSION_TTL_SECONDS = 30 * 60
LAB_SESSION_HEARTBEAT_SECONDS = 60
MAX_AUDIT_RECORDS = 10_000
DEFAULT_AUDIT_PATH = Path(__file__).resolve().parent / "data" / "lab" / "audit.jsonl"
# AST-Ausdruckssandbox fuer lua_eval: harte Grenzen gegen Rechen-/Speicherbomben.
MAX_AST_NODES = 256
MAX_AST_INT = 10 ** 12
MAX_AST_STR = 4096
DBG_CONTINUE = 0x00010002
DBG_EXCEPTION_NOT_HANDLED = 0x80010001
INFINITE = 0xFFFFFFFF
EXCEPTION_BREAKPOINT = 0x80000003
EXCEPTION_SINGLE_STEP = 0x80000004

LAB_INTENT = re.compile(
    r"\b(?:lab|labor|patch|freeze|einfrieren|schreiben|write|debugger|breakpoint|"
    r"hardware.?breakpoint|auto.?assembler|lua|investigation.?notes|inject|"
    r"kernel|dbvm|hid|pointer.?scan)\b",
    re.IGNORECASE,
)


class LabError(RuntimeError):
    """Kontrollierte Ablehnung einer Lab-Aktion."""


def _sha256_json(value: Any) -> str:
    """Stabiler SHA-256 ueber eine JSON-faehige Zustandsbeschreibung."""
    try:
        payload = json.dumps(_sanitize(value), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), default=str).encode("utf-8")
    except Exception:  # noqa: BLE001 - niemals die Mutation selbst scheitern lassen
        payload = repr(value).encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()


def _sanitize(value: Any, depth: int = 0) -> Any:
    """Macht Detailwerte SSE-/JSON-sicher und entfernt Token-Attribute."""
    if depth > 6:
        return "<max-depth>"
    if value is None:
        return None
    # Zahlen muessen Zahlen bleiben: `seq` ist die SSE-Cursor-Schnittstelle und
    # Hardware-Slots werden von bestehenden Tests/Clients als int verglichen.
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        text = value
        # Lab-Token sind exakt 24 Hex-Zeichen (secrets.token_hex(12)).  Nur
        # diese Form wird redigiert; SHA-256-Hashes (64 Zeichen) muessen als
        # Integritaetsbeleg im Audit erhalten bleiben.
        if re.fullmatch(r"[0-9a-fA-F]{24}", text):
            return "<redacted-token>"
        return text
    if isinstance(value, bytes):
        return value.hex(" ")
    if isinstance(value, (list, tuple, set)):
        return [_sanitize(item, depth + 1) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if name.casefold() in {"token", "lab_token", "session_token", "password"}:
                out[name] = "<redacted-token>"
            else:
                out[name] = _sanitize(item, depth + 1)
        return out
    if isinstance(value, Path):
        return str(value)
    return str(value)


# Nur diese Knoten und Operatoren sind im Ausdrucks-Sandbox erlaubt. Alles
# andere (Attribute, Subscript, Lambda, Comprehension, F-Strings, ...) wird
# abgelehnt - insbesondere der eval-Umweg ueber __class__/__subclasses__.
_SAFE_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)
_SAFE_UNARYOPS = (ast.UAdd, ast.USub, ast.Not)
_SAFE_COMPARES = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)
_SAFE_NODES = (
    ast.Expression, ast.Constant, ast.BinOp, ast.UnaryOp, ast.BoolOp,
    ast.Compare, ast.Call, ast.Name, ast.Load, ast.List, ast.Tuple,
    ast.Dict, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
    ast.UAdd, ast.USub, ast.Not, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
)


def _safe_eval_expression(expr: str, read: Callable[..., Any]) -> Any:
    """Begrenzter AST-Ausdruck - niemals eval()/exec().

    Erlaubt sind Literale, einfache Arithmetik/Vergleiche und ausschliesslich
    der uebergebene ``read``-Helper mit zwei Argumenten. Jeder Attribut- oder
    Namenszugriff ausserhalb dieser Whitelist fuehrt zu LabError.
    """
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as error:
        raise LabError(f"Lua-Ausdruck ist kein gueltiger Ausdruck: {error}") from error
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise LabError("Lua-Ausdruck ist zu komplex.")
    for node in nodes:
        if not isinstance(node, _SAFE_NODES):
            raise LabError(
                f"Gesperrtes Ausdruckselement: {type(node).__name__}"
            )
        if isinstance(node, ast.Name) and node.id != "read":
            raise LabError(f"Gesperrtes Symbol in Lua-Sandbox: {node.id}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id != "read":
                raise LabError("Nur der read-Helper darf aufgerufen werden.")
            if node.keywords or not 1 <= len(node.args) <= 2:
                raise LabError("read erwartet ein oder zwei Argumente.")
        if isinstance(node, ast.BinOp) and not isinstance(node.op, _SAFE_BINOPS):
            raise LabError("Operator ist in der Lua-Sandbox gesperrt.")
        if isinstance(node, ast.UnaryOp) and not isinstance(node.op, _SAFE_UNARYOPS):
            raise LabError("Unary-Operator ist in der Lua-Sandbox gesperrt.")
        if isinstance(node, ast.Compare) and any(
            not isinstance(op, _SAFE_COMPARES) for op in node.ops
        ):
            raise LabError("Vergleichsoperator ist in der Lua-Sandbox gesperrt.")
        if isinstance(node, ast.Constant):
            if isinstance(node.value, int) and not isinstance(node.value, bool):
                if abs(node.value) > MAX_AST_INT:
                    raise LabError("Zahl-literal ist zu gross.")
            if isinstance(node.value, str) and len(node.value) > MAX_AST_STR:
                raise LabError("String-literal ist zu lang.")
            if node.value is None or isinstance(node.value, (bool, int, float, str, bytes)):
                continue
            raise LabError("Literal-Typ ist in der Lua-Sandbox gesperrt.")

    def evaluate(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id != "read":
                raise LabError(f"Gesperrtes Symbol: {node.id}")
            return read
        if isinstance(node, ast.Call):
            function = evaluate(node.func)
            args = [evaluate(item) for item in node.args]
            value = function(*args)
            if isinstance(value, (int, float)) and abs(value) > MAX_AST_INT:
                raise LabError("Ergebnis ist zu gross.")
            return value
        if isinstance(node, ast.BinOp):
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                return left // right
            return left % right
        if isinstance(node, ast.UnaryOp):
            operand = evaluate(node.operand)
            if isinstance(node.op, ast.Not):
                return not operand
            return -operand if isinstance(node.op, ast.USub) else +operand
        if isinstance(node, ast.BoolOp):
            values = [evaluate(item) for item in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)
        if isinstance(node, ast.Compare):
            left = evaluate(node.left)
            for operator, comparator in zip(node.ops, node.comparators):
                right = evaluate(comparator)
                if isinstance(operator, ast.Eq):
                    ok = left == right
                elif isinstance(operator, ast.NotEq):
                    ok = left != right
                elif isinstance(operator, ast.Lt):
                    ok = left < right
                elif isinstance(operator, ast.LtE):
                    ok = left <= right
                elif isinstance(operator, ast.Gt):
                    ok = left > right
                else:
                    ok = left >= right
                if not ok:
                    return False
                left = right
            return True
        if isinstance(node, (ast.List, ast.Tuple)):
            items = [evaluate(item) for item in node.elts]
            return tuple(items) if isinstance(node, ast.Tuple) else items
        if isinstance(node, ast.Dict):
            return {
                evaluate(key): evaluate(value)
                for key, value in zip(node.keys, node.values)
            }
        raise LabError(f"Gesperrtes Ausdruckselement: {type(node).__name__}")

    try:
        return evaluate(tree)
    except LabError:
        raise
    except Exception as error:  # noqa: BLE001 - Sandbox muss alles abfangen
        raise LabError(f"Lua-Ausdruck fehlgeschlagen: {error}") from error


@dataclass
class LabSession:
    token: str
    pid: int
    process_name: str
    # Oeffentliche ID fuer SSE/UI/Audit. Der Token bleibt aus allen
    # oeffentlichen Ansichten (as_dict()/Sessions-Liste/SSE/Audit) heraus;
    # nur die 'open'-Antwort in lab_control_tool gibt ihn an den aufrufenden
    # Client zurueck, damit dieser Folgelaktionen autorisieren kann.
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    closed_at: float | None = None
    allow_write: bool = False
    allow_debug: bool = False
    allow_inject: bool = False
    allow_kernel: bool = False
    allow_input: bool = False
    allow_lua: bool = False
    origin: str = "explicit"
    mutations: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    breakpoints: dict[int, dict[str, Any]] = field(default_factory=dict)
    software_breakpoints: dict[int, dict[str, Any]] = field(default_factory=dict)
    freezes: dict[int, dict[str, Any]] = field(default_factory=dict)
    injections: list[dict[str, Any]] = field(default_factory=list)
    remote_calls: list[dict[str, Any]] = field(default_factory=list)
    allocations: list[dict[str, Any]] = field(default_factory=list)
    undo: list[dict[str, Any]] = field(default_factory=list)
    debug_events: list[dict[str, Any]] = field(default_factory=list)
    debug_exceptions: list[dict[str, Any]] = field(default_factory=list)
    debug_thread: Any = None
    debug_stop: bool = False
    debug_attached: bool = False
    debug_stop_event: Any = field(default_factory=threading.Event)

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "pid": self.pid,
            "process_name": self.process_name,
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "closed_at": self.closed_at,
            "ttl_seconds": LAB_SESSION_TTL_SECONDS,
            "allow_write": self.allow_write,
            "allow_debug": self.allow_debug,
            "allow_inject": self.allow_inject,
            "allow_kernel": self.allow_kernel,
            "allow_input": self.allow_input,
            "allow_lua": self.allow_lua,
            "origin": self.origin,
            "mutations": len(self.mutations),
            "notes": len(self.notes),
            "breakpoints": sorted(self.breakpoints),
            "software_breakpoints": sorted(self.software_breakpoints),
            "freezes": sorted(self.freezes),
            "injections": len(self.injections),
            "remote_calls": len(self.remote_calls),
            "allocations": len(self.allocations),
            "undo_available": len(self.undo),
            "debug_attached": self.debug_attached,
        }


class WinApi:
    """Dünne, austauschbare Windows-API-Schicht (Tests koennen mocken)."""

    @staticmethod
    def _kernel32():
        return ctypes.WinDLL("kernel32", use_last_error=True)

    @staticmethod
    def open_process(pid: int, access: int) -> int:
        kernel = WinApi._kernel32()
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        handle = kernel.OpenProcess(access, False, pid)
        if not handle:
            raise LabError(f"OpenProcess fehlgeschlagen (PID {pid}, Err {ctypes.get_last_error()})")
        return int(handle)

    @staticmethod
    def close_handle(handle: int) -> None:
        kernel = WinApi._kernel32()
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(wintypes.HANDLE(handle))

    @staticmethod
    def read(handle: int, address: int, size: int) -> bytes:
        kernel = WinApi._kernel32()
        kernel.ReadProcessMemory.argtypes = [
            wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
            wintypes.SIZE_T, ctypes.POINTER(wintypes.SIZE_T),
        ]
        buffer = ctypes.create_string_buffer(size)
        read = wintypes.SIZE_T(0)
        if not kernel.ReadProcessMemory(
            wintypes.HANDLE(handle), wintypes.LPCVOID(address), buffer, size,
            ctypes.byref(read),
        ):
            raise LabError(f"ReadProcessMemory fehlgeschlagen bei 0x{address:X}")
        return buffer.raw[:read.value]

    @staticmethod
    def write(handle: int, address: int, data: bytes) -> int:
        kernel = WinApi._kernel32()
        kernel.WriteProcessMemory.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.LPCVOID,
            wintypes.SIZE_T, ctypes.POINTER(wintypes.SIZE_T),
        ]
        written = wintypes.SIZE_T(0)
        if not kernel.WriteProcessMemory(
            wintypes.HANDLE(handle), wintypes.LPVOID(address), data, len(data),
            ctypes.byref(written),
        ):
            raise LabError(f"WriteProcessMemory fehlgeschlagen bei 0x{address:X}")
        return written.value

    @staticmethod
    def protect(handle: int, address: int, size: int, new_protect: int) -> int:
        kernel = WinApi._kernel32()
        old = wintypes.DWORD(0)
        kernel.VirtualProtectEx.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.SIZE_T,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        if not kernel.VirtualProtectEx(
            wintypes.HANDLE(handle), wintypes.LPVOID(address), size,
            new_protect, ctypes.byref(old),
        ):
            raise LabError(f"VirtualProtectEx fehlgeschlagen bei 0x{address:X}")
        return int(old.value)

    @staticmethod
    def alloc(handle: int, size: int, protect: int, address: int = 0) -> int:
        kernel = WinApi._kernel32()
        kernel.VirtualAllocEx.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.SIZE_T,
            wintypes.DWORD, wintypes.DWORD,
        ]
        kernel.VirtualAllocEx.restype = wintypes.LPVOID
        result = kernel.VirtualAllocEx(
            wintypes.HANDLE(handle), wintypes.LPVOID(address or None), size,
            MEM_COMMIT | MEM_RESERVE, protect,
        )
        if not result:
            raise LabError(f"VirtualAllocEx fehlgeschlagen (Err {ctypes.get_last_error()})")
        return int(result)

    @staticmethod
    def free(handle: int, address: int, size: int = 0) -> bool:
        kernel = WinApi._kernel32()
        kernel.VirtualFreeEx.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.SIZE_T, wintypes.DWORD,
        ]
        if not kernel.VirtualFreeEx(wintypes.HANDLE(handle), wintypes.LPVOID(address), size, MEM_RELEASE):
            raise LabError(f"VirtualFreeEx fehlgeschlagen (Err {ctypes.get_last_error()})")
        return True

    @staticmethod
    def create_remote_thread(handle: int, address: int, parameter: int = 0,
                             wait_ms: int = 5000) -> dict[str, Any]:
        kernel = WinApi._kernel32()
        kernel.CreateRemoteThread.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.SIZE_T,
            wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel.CreateRemoteThread.restype = wintypes.HANDLE
        thread_id = wintypes.DWORD(0)
        thread = kernel.CreateRemoteThread(
            wintypes.HANDLE(handle), None, 0, wintypes.LPVOID(address),
            wintypes.LPVOID(parameter), 0, ctypes.byref(thread_id),
        )
        if not thread:
            raise LabError(f"CreateRemoteThread fehlgeschlagen (Err {ctypes.get_last_error()})")
        try:
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            wait = kernel.WaitForSingleObject(wintypes.HANDLE(thread), int(wait_ms))
            code = wintypes.DWORD(0)
            if wait == 0:
                kernel.GetExitCodeThread.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
                kernel.GetExitCodeThread(wintypes.HANDLE(thread), ctypes.byref(code))
            return {
                "thread_id": int(thread_id.value), "wait": int(wait),
                "exit_code": int(code.value), "completed": wait == 0,
            }
        finally:
            kernel.CloseHandle(wintypes.HANDLE(thread))

    @staticmethod
    def proc_address(module: str, function: str) -> int:
        kernel = WinApi._kernel32()
        kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel.GetModuleHandleW.restype = wintypes.HMODULE
        kernel.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
        kernel.GetProcAddress.restype = ctypes.c_void_p
        handle = kernel.GetModuleHandleW(module)
        if not handle:
            raise LabError(f"Modul {module} nicht gefunden.")
        address = kernel.GetProcAddress(handle, function.encode("ascii"))
        if not address:
            raise LabError(f"Export {function} in {module} nicht gefunden.")
        return int(address)

    @staticmethod
    def debug_attach(pid: int) -> None:
        kernel = WinApi._kernel32()
        kernel.DebugActiveProcess.argtypes = [wintypes.DWORD]
        if not kernel.DebugActiveProcess(pid):
            raise LabError(f"DebugActiveProcess fehlgeschlagen (PID {pid})")

    @staticmethod
    def debug_detach(pid: int) -> None:
        kernel = WinApi._kernel32()
        kernel.DebugActiveProcessStop.argtypes = [wintypes.DWORD]
        kernel.DebugActiveProcessStop(pid)

    @staticmethod
    def list_threads(pid: int) -> list[int]:
        kernel = WinApi._kernel32()

        class THREADENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
            ]

        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
        kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
        snapshot = kernel.CreateToolhelp32Snapshot(0x00000004, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise LabError("Thread-Snapshot nicht verfuegbar.")
        result: list[int] = []
        try:
            entry = THREADENTRY32()
            entry.dwSize = ctypes.sizeof(entry)
            ok = kernel.Thread32First(snapshot, ctypes.byref(entry))
            while ok:
                if int(entry.th32OwnerProcessID) == int(pid):
                    result.append(int(entry.th32ThreadID))
                ok = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            kernel.CloseHandle(snapshot)
        return result

    # ---------------------------------------------------- process inspection
    @staticmethod
    def is_wow64_process(pid: int) -> bool:
        """True, wenn der Zielprozess ein 32-bit-Prozess auf 64-bit Windows ist."""
        kernel = WinApi._kernel32()
        handle = WinApi.open_process(pid, PROCESS_QUERY_INFORMATION)
        try:
            wow64 = wintypes.BOOL(0)
            kernel.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
            if not kernel.IsWow64Process(wintypes.HANDLE(handle), ctypes.byref(wow64)):
                return False
            return bool(wow64.value)
        finally:
            WinApi.close_handle(handle)

    @staticmethod
    def process_info(pid: int) -> dict[str, Any]:
        kernel = WinApi._kernel32()
        handle = WinApi.open_process(
            pid, PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
        )
        try:
            kernel.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            path = ""
            if kernel.QueryFullProcessImageNameW(
                wintypes.HANDLE(handle), 0, buffer, ctypes.byref(size),
            ):
                path = buffer.value
            code = wintypes.DWORD(0)
            kernel.GetExitCodeProcess.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
            ]
            kernel.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))
            wow64 = WinApi.is_wow64_process(pid)
            native_bits = 32 if (ctypes.sizeof(ctypes.c_void_p) == 4 or wow64) else 64
            return {
                "pid": int(pid),
                "path": path,
                "name": Path(path).name if path else "",
                "exit_code": int(code.value),
                "wow64": wow64,
                "bitness": native_bits,
                "threads": len(WinApi.list_threads(pid)),
            }
        finally:
            WinApi.close_handle(handle)

    @staticmethod
    def list_modules(pid: int) -> list[dict[str, Any]]:
        kernel = WinApi._kernel32()

        class MODULEENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("GlblcntUsage", wintypes.DWORD),
                ("ProccntUsage", wintypes.DWORD), ("modBaseAddr", ctypes.c_void_p),
                ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                ("szModule", wintypes.WCHAR * 256), ("szExePath", wintypes.WCHAR * 260),
            ]

        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
        kernel.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
        snapshot = kernel.CreateToolhelp32Snapshot(0x00000008 | 0x00000010, pid)
        if snapshot == wintypes.HANDLE(-1).value:
            raise LabError(f"Modul-Snapshot fuer PID {pid} nicht verfuegbar.")
        rows: list[dict[str, Any]] = []
        try:
            entry = MODULEENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = kernel.Module32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                rows.append({
                    "name": entry.szModule,
                    "path": entry.szExePath,
                    "base": int(entry.modBaseAddr or 0),
                    "size": int(entry.modBaseSize),
                })
                ok = kernel.Module32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel.CloseHandle(snapshot)
        return rows

    @staticmethod
    def query_regions(pid: int) -> list[dict[str, Any]]:
        kernel = WinApi._kernel32()

        class MEMORY_BASIC_INFORMATION64(ctypes.Structure):
            _fields_ = [
                ("BaseAddress", ctypes.c_ulonglong),
                ("AllocationBase", ctypes.c_ulonglong),
                ("AllocationProtect", wintypes.DWORD),
                ("__alignment1", wintypes.DWORD),
                ("RegionSize", ctypes.c_ulonglong),
                ("State", wintypes.DWORD),
                ("Protect", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("__alignment2", wintypes.DWORD),
            ]

        class MEMORY_BASIC_INFORMATION32(ctypes.Structure):
            _fields_ = [
                ("BaseAddress", wintypes.DWORD),
                ("AllocationBase", wintypes.DWORD),
                ("AllocationProtect", wintypes.DWORD),
                ("RegionSize", wintypes.DWORD),
                ("State", wintypes.DWORD),
                ("Protect", wintypes.DWORD),
                ("Type", wintypes.DWORD),
            ]

        is64 = ctypes.sizeof(ctypes.c_void_p) == 8 and not WinApi.is_wow64_process(pid)
        info_type = MEMORY_BASIC_INFORMATION64 if is64 else MEMORY_BASIC_INFORMATION32
        kernel.VirtualQueryEx.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(info_type),
            ctypes.c_size_t,
        ]
        handle = WinApi.open_process(pid, PROCESS_QUERY_INFORMATION | PROCESS_VM_READ)
        rows: list[dict[str, Any]] = []
        try:
            address = 0
            limit = (1 << 64) if is64 else (1 << 32)
            while address < limit:
                info = info_type()
                result = kernel.VirtualQueryEx(
                    wintypes.HANDLE(handle), ctypes.c_void_p(address),
                    ctypes.byref(info), ctypes.sizeof(info),
                )
                if not result:
                    break
                base = int(info.BaseAddress)
                size = int(info.RegionSize)
                if size <= 0:
                    break
                rows.append({
                    "base": base, "size": size,
                    "allocation_base": int(info.AllocationBase),
                    "state": int(info.State), "protect": int(info.Protect),
                    "type": int(info.Type),
                    "committed": int(info.State) == MEM_COMMIT,
                    "readable": bool(int(info.Protect) & 0xEE) or int(info.Protect) in {
                        0x04, 0x02, 0x20, 0x40, 0x80,
                    },
                    "writable": bool(int(info.Protect) & 0xCC),
                    "executable": bool(int(info.Protect) & 0xF0),
                })
                address = base + size
        finally:
            WinApi.close_handle(handle)
        return rows

    @staticmethod
    def apply_hardware_breakpoint(pid: int, address: int, slot: int,
                                  length: int = 1, access: str = "execute") -> dict[str, Any]:
        kernel = WinApi._kernel32()
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        kernel.SuspendThread.argtypes = [wintypes.HANDLE]
        kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        kernel.SetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        access_bits = {"execute": 0b00, "write": 0b01, "readwrite": 0b11}.get(access.casefold())
        if access_bits is None:
            raise LabError("access muss execute, write oder readwrite sein.")
        length_bits = {1: 0b00, 2: 0b01, 4: 0b11, 8: 0b10}.get(int(length))
        if length_bits is None:
            raise LabError("Hardware-Breakpoint-Laenge muss 1, 2, 4 oder 8 sein.")
        updated: list[int] = []
        errors: list[dict[str, Any]] = []
        for thread_id in WinApi.list_threads(pid):
            thread = kernel.OpenThread(
                THREAD_GET_CONTEXT | THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME,
                False, thread_id,
            )
            if not thread:
                errors.append({"thread_id": thread_id, "error": "OpenThread"})
                continue
            try:
                if kernel.SuspendThread(thread) == 0xFFFFFFFF:
                    errors.append({"thread_id": thread_id, "error": "SuspendThread"})
                    continue
                try:
                    context, is64, flags_offset = WinApi._context_buffer(pid)
                    flags = (CONTEXT_AMD64 | CONTEXT_DEBUG_REGISTERS) if is64 else 0x10007
                    struct.pack_into("<I", context, flags_offset, flags)
                    if not kernel.GetThreadContext(thread, ctypes.byref(context)):
                        errors.append({"thread_id": thread_id, "error": "GetThreadContext"})
                        continue
                    width, fmt = (8, "<Q") if is64 else (4, "<I")
                    dr_base = 0x48 if is64 else 0x04
                    dr7_offset = 0x70 if is64 else 0x18
                    dr7 = struct.unpack_from(fmt, context, dr7_offset)[0]
                    dr7 &= ~(0x3 << (16 + slot * 4))
                    dr7 &= ~(0x3 << (18 + slot * 4))
                    dr7 &= ~(1 << (2 * slot))
                    dr7 |= (access_bits << (16 + slot * 4))
                    dr7 |= (length_bits << (18 + slot * 4))
                    dr7 |= (1 << (2 * slot))
                    dr7 |= (1 << 8) | (1 << 9)
                    struct.pack_into(fmt, context, dr_base + slot * width, int(address))
                    struct.pack_into(fmt, context, dr7_offset, dr7)
                    if not kernel.SetThreadContext(thread, ctypes.byref(context)):
                        errors.append({"thread_id": thread_id, "error": "SetThreadContext"})
                        continue
                    updated.append(thread_id)
                finally:
                    kernel.ResumeThread(thread)
            finally:
                kernel.CloseHandle(thread)
        if not updated and errors:
            raise LabError(f"Hardware-Breakpoint auf keinem Thread gesetzt: {errors[:3]}")
        return {"threads": updated, "errors": errors, "address": hex(address), "slot": slot}

    @staticmethod
    def clear_hardware_breakpoint(pid: int, slot: int) -> dict[str, Any]:
        kernel = WinApi._kernel32()
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        kernel.SuspendThread.argtypes = [wintypes.HANDLE]
        kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        kernel.SetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        updated: list[int] = []
        for thread_id in WinApi.list_threads(pid):
            thread = kernel.OpenThread(
                THREAD_GET_CONTEXT | THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME,
                False, thread_id,
            )
            if not thread:
                continue
            try:
                if kernel.SuspendThread(thread) == 0xFFFFFFFF:
                    continue
                try:
                    context, is64, flags_offset = WinApi._context_buffer(pid)
                    flags = (CONTEXT_AMD64 | CONTEXT_DEBUG_REGISTERS) if is64 else 0x10007
                    struct.pack_into("<I", context, flags_offset, flags)
                    if not kernel.GetThreadContext(thread, ctypes.byref(context)):
                        continue
                    width, fmt = (8, "<Q") if is64 else (4, "<I")
                    dr_base = 0x48 if is64 else 0x04
                    dr7_offset = 0x70 if is64 else 0x18
                    dr7 = struct.unpack_from(fmt, context, dr7_offset)[0]
                    dr7 &= ~(1 << (2 * slot))
                    dr7 &= ~(0x3 << (16 + slot * 4))
                    dr7 &= ~(0x3 << (18 + slot * 4))
                    struct.pack_into(fmt, context, dr_base + slot * width, 0)
                    struct.pack_into(fmt, context, dr7_offset, dr7)
                    if kernel.SetThreadContext(thread, ctypes.byref(context)):
                        updated.append(thread_id)
                finally:
                    kernel.ResumeThread(thread)
            finally:
                kernel.CloseHandle(thread)
        return {"threads": updated, "slot": slot}

    @staticmethod
    def _capture_context(thread_id: int, pid: int) -> tuple[bytes, bool]:
        kernel = WinApi._kernel32()
        handle = WinApi.open_thread(
            thread_id, THREAD_GET_CONTEXT | THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME,
        )
        try:
            kernel.SuspendThread.argtypes = [wintypes.HANDLE]
            kernel.SuspendThread(wintypes.HANDLE(handle))
            try:
                buffer, is64, flags_offset = WinApi._context_buffer(pid)
                flags = (CONTEXT_AMD64 | 0x10000B) if is64 else 0x10007
                struct.pack_into("<I", buffer, flags_offset, flags)
                kernel.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
                if not kernel.GetThreadContext(wintypes.HANDLE(handle), ctypes.byref(buffer)):
                    raise LabError(f"GetThreadContext fehlgeschlagen (TID {thread_id})")
                return bytes(buffer.raw), is64
            finally:
                kernel.ResumeThread.argtypes = [wintypes.HANDLE]
                kernel.ResumeThread(wintypes.HANDLE(handle))
        finally:
            WinApi.close_thread(handle)

    @staticmethod
    def _restore_context(thread_id: int, pid: int, raw: bytes, is64: bool) -> None:
        kernel = WinApi._kernel32()
        handle = WinApi.open_thread(thread_id, THREAD_GET_CONTEXT | THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME)
        try:
            kernel.SuspendThread.argtypes = [wintypes.HANDLE]
            kernel.SuspendThread(wintypes.HANDLE(handle))
            try:
                buffer = ctypes.create_string_buffer(len(raw))
                ctypes.memmove(buffer, raw, len(raw))
                flags_offset = 0x30 if is64 else 0x00
                flags = (CONTEXT_AMD64 | 0x10000B) if is64 else 0x10007
                struct.pack_into("<I", buffer, flags_offset, flags)
                kernel.SetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
                if not kernel.SetThreadContext(wintypes.HANDLE(handle), ctypes.byref(buffer)):
                    raise LabError(f"SetThreadContext fehlgeschlagen (TID {thread_id})")
            finally:
                kernel.ResumeThread.argtypes = [wintypes.HANDLE]
                kernel.ResumeThread(wintypes.HANDLE(handle))
        finally:
            WinApi.close_thread(handle)

    @staticmethod
    def execute_shellcode(pid: int, code: bytes, *, wait_ms: int = 5000,
                          parameter: int = 0, method: str = "thread") -> dict[str, Any]:
        """Fuehrt Shellcode per neuem Thread, APC oder Thread-Hijack aus."""
        method = (method or "thread").strip().casefold()
        handle = WinApi.open_process(
            pid, PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ |
            PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION,
        )
        try:
            remote = WinApi.alloc(handle, len(code), PAGE_EXECUTE_READWRITE)
            WinApi.write(handle, remote, code)
            if method in {"thread", "createremotethread", "remote"}:
                result = WinApi.create_remote_thread(handle, remote, parameter, wait_ms)
                return {"method": "createremotethread", "address": hex(remote), **result}
            if method in {"apc", "queueuserapc"}:
                threads = WinApi.list_threads(pid)
                if not threads:
                    raise LabError("Kein Thread fuer APC-Injection gefunden.")
                queued = []
                for thread_id in threads:
                    try:
                        queued.append(WinApi.queue_user_apc(thread_id, remote, parameter))
                    except LabError:
                        continue
                if not queued:
                    raise LabError("APC konnte auf keinem Thread eingereiht werden.")
                return {"method": "apc", "address": hex(remote), "threads": queued}
            if method in {"hijack", "thread_hijack"}:
                threads = WinApi.list_threads(pid)
                if not threads:
                    raise LabError("Kein Thread fuer Hijack gefunden.")
                return WinApi.hijack_thread(pid, threads[0], remote, wait_ms=wait_ms)
            raise LabError("method muss thread, apc oder hijack sein.")
        finally:
            WinApi.close_handle(handle)

    @staticmethod
    def hijack_thread(pid: int, thread_id: int, code_address: int, *,
                      wait_ms: int = 3000, flag_address: int = 0) -> dict[str, Any]:
        """Suspendiert einen Thread, setzt RIP/EIP auf den Stub und stellt ihn wieder her."""
        raw, is64 = WinApi._capture_context(thread_id, pid)
        width, fmt = (8, "<Q") if is64 else (4, "<I")
        ip_offset = 0xF8 if is64 else 0xB8
        original_ip = int(struct.unpack_from(fmt, raw, ip_offset)[0])
        handle = WinApi.open_process(pid, PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ)
        try:
            flag = int(flag_address)
            if not flag:
                flag = WinApi.alloc(handle, 8, PAGE_READWRITE)
                WinApi.write(handle, flag, b"\x00" * 8)
            try:
                WinApi.suspend_thread(thread_id)
                try:
                    WinApi.set_thread_registers(thread_id, pid, {"eip" if not is64 else "rip": int(code_address)})
                finally:
                    WinApi.resume_thread(thread_id)
                deadline = time.time() + max(0.05, wait_ms / 1000.0)
                completed = False
                while time.time() < deadline:
                    if WinApi.read(handle, flag, 1) != b"\x00":
                        completed = True
                        break
                    time.sleep(0.01)
                WinApi.suspend_thread(thread_id)
                try:
                    WinApi._restore_context(thread_id, pid, raw, is64)
                finally:
                    WinApi.resume_thread(thread_id)
                return {
                    "method": "thread_hijack", "thread_id": int(thread_id),
                    "original_ip": hex(original_ip), "flag": hex(flag),
                    "completed": completed,
                }
            finally:
                if not flag_address:
                    try:
                        WinApi.free(handle, flag)
                    except Exception:
                        pass
        finally:
            WinApi.close_handle(handle)

    @staticmethod
    def read_pointer(handle: int, address: int, width: int = 0) -> int:
        size = int(width) or (8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4)
        raw = WinApi.read(handle, int(address), size)
        return int.from_bytes(raw[:size], "little")

    @staticmethod
    def wait_debug_event(timeout_ms: int) -> dict[str, Any] | None:
        kernel = WinApi._kernel32()
        kernel.WaitForDebugEvent.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        kernel.WaitForDebugEvent.restype = wintypes.BOOL
        buffer = ctypes.create_string_buffer(0x200)
        if not kernel.WaitForDebugEvent(ctypes.byref(buffer), int(timeout_ms)):
            return None
        code = struct.unpack_from("<I", buffer, 0)[0]
        pid = struct.unpack_from("<I", buffer, 4)[0]
        tid = struct.unpack_from("<I", buffer, 8)[0]
        event: dict[str, Any] = {"code": code, "pid": pid, "thread_id": tid, "at": time.time()}
        if code == 1:  # EXCEPTION_DEBUG_EVENT
            event["exception_code"] = f"0x{struct.unpack_from('<I', buffer, 12)[0]:08X}"
            event["exception_address"] = f"0x{struct.unpack_from('<Q', buffer, 28)[0]:X}"
            event["first_chance"] = struct.unpack_from("<I", buffer, 12 + 152)[0]
        return event

    @staticmethod
    def continue_debug_event(pid: int, thread_id: int, status: int = DBG_CONTINUE) -> None:
        kernel = WinApi._kernel32()
        kernel.ContinueDebugEvent.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        kernel.ContinueDebugEvent(pid, thread_id, status)

    # ------------------------------------------------- thread control / APC
    @staticmethod
    def open_thread(thread_id: int, access: int) -> int:
        kernel = WinApi._kernel32()
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        handle = kernel.OpenThread(access, False, int(thread_id))
        if not handle:
            raise LabError(f"OpenThread fehlgeschlagen (TID {thread_id}, Err {ctypes.get_last_error()})")
        return int(handle)

    @staticmethod
    def close_thread(handle: int) -> None:
        WinApi.close_handle(handle)

    @staticmethod
    def suspend_thread(thread_id: int) -> int:
        kernel = WinApi._kernel32()
        handle = WinApi.open_thread(thread_id, THREAD_SUSPEND_RESUME)
        try:
            kernel.SuspendThread.argtypes = [wintypes.HANDLE]
            count = kernel.SuspendThread(wintypes.HANDLE(handle))
            if count == 0xFFFFFFFF:
                raise LabError(f"SuspendThread fehlgeschlagen (TID {thread_id})")
            return int(count)
        finally:
            WinApi.close_thread(handle)

    @staticmethod
    def resume_thread(thread_id: int) -> int:
        kernel = WinApi._kernel32()
        handle = WinApi.open_thread(thread_id, THREAD_SUSPEND_RESUME)
        try:
            kernel.ResumeThread.argtypes = [wintypes.HANDLE]
            count = kernel.ResumeThread(wintypes.HANDLE(handle))
            if count == 0xFFFFFFFF:
                raise LabError(f"ResumeThread fehlgeschlagen (TID {thread_id})")
            return int(count)
        finally:
            WinApi.close_thread(handle)

    @staticmethod
    def queue_user_apc(thread_id: int, address: int, parameter: int = 0) -> dict[str, Any]:
        kernel = WinApi._kernel32()
        handle = WinApi.open_thread(thread_id, THREAD_SET_CONTEXT)
        try:
            kernel.QueueUserAPC.argtypes = [
                ctypes.c_void_p, wintypes.HANDLE, ctypes.c_size_t,
            ]
            kernel.QueueUserAPC.restype = wintypes.DWORD
            queued = kernel.QueueUserAPC(
                ctypes.c_void_p(int(address)), wintypes.HANDLE(handle), int(parameter),
            )
            if not queued:
                raise LabError(f"QueueUserAPC fehlgeschlagen (TID {thread_id}, Err {ctypes.get_last_error()})")
            return {"thread_id": int(thread_id), "queued": int(queued), "address": hex(int(address))}
        finally:
            WinApi.close_thread(handle)

    @staticmethod
    def _context_buffer(pid: int) -> tuple[Any, bool, int]:
        """Liefert (Puffer, ist_64bit, ContextFlags-Offset)."""
        wow64 = WinApi.is_wow64_process(pid)
        is64 = ctypes.sizeof(ctypes.c_void_p) == 8 and not wow64
        size = CONTEXT_SIZE_X64 if is64 else CONTEXT_SIZE_X86
        return ctypes.create_string_buffer(size), is64, (0x30 if is64 else 0x00)

    @staticmethod
    def get_thread_context(thread_id: int, pid: int) -> dict[str, Any]:
        kernel = WinApi._kernel32()
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        kernel.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        kernel.SetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        handle = WinApi.open_thread(
            thread_id, THREAD_GET_CONTEXT | THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME,
        )
        try:
            kernel.SuspendThread.argtypes = [wintypes.HANDLE]
            kernel.SuspendThread(wintypes.HANDLE(handle))
            try:
                buffer, is64, flags_offset = WinApi._context_buffer(pid)
                flags = (CONTEXT_AMD64 | 0x10000B) if is64 else 0x10007
                struct.pack_into("<I", buffer, flags_offset, flags)
                getter = kernel.GetThreadContext
                if not getter(wintypes.HANDLE(handle), ctypes.byref(buffer)):
                    raise LabError(f"GetThreadContext fehlgeschlagen (TID {thread_id})")
                return WinApi._decode_context(buffer.raw, is64)
            finally:
                kernel.ResumeThread.argtypes = [wintypes.HANDLE]
                kernel.ResumeThread(wintypes.HANDLE(handle))
        finally:
            WinApi.close_thread(handle)

    @staticmethod
    def _decode_context(raw: bytes, is64: bool) -> dict[str, Any]:
        if is64:
            names = {
                "rax": 0x78, "rcx": 0x80, "rdx": 0x88, "rbx": 0x90,
                "rsp": 0x98, "rbp": 0xA0, "rsi": 0xA8, "rdi": 0xB0,
                "r8": 0xB8, "r9": 0xC0, "r10": 0xC8, "r11": 0xD0,
                "r12": 0xD8, "r13": 0xE0, "r14": 0xE8, "r15": 0xF0,
                "rip": 0xF8, "eflags": 0x44, "cs": 0x38, "ss": 0x3A,
            }
            width, fmt = 8, "<Q"
        else:
            names = {
                "edi": 0x9C, "esi": 0xA0, "ebx": 0xA4, "edx": 0xA8,
                "ecx": 0xAC, "eax": 0xB0, "ebp": 0xB4, "eip": 0xB8,
                "eflags": 0xC0, "esp": 0xC4, "cs": 0xBC, "ss": 0xC8,
            }
            width, fmt = 4, "<I"
        values: dict[str, Any] = {"bitness": 64 if is64 else 32}
        for name, offset in names.items():
            if offset + width <= len(raw):
                values[name] = int(struct.unpack_from(fmt, raw, offset)[0])
        for slot in range(4):
            values[f"dr{slot}"] = int(struct.unpack_from(fmt, raw, (0x48 if is64 else 0x04) + slot * width)[0])
        values["dr6"] = int(struct.unpack_from(fmt, raw, 0x68 if is64 else 0x14)[0])
        values["dr7"] = int(struct.unpack_from(fmt, raw, 0x70 if is64 else 0x18)[0])
        return values

    @staticmethod
    def set_thread_registers(thread_id: int, pid: int, values: dict[str, int]) -> dict[str, Any]:
        kernel = WinApi._kernel32()
        kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenThread.restype = wintypes.HANDLE
        kernel.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        kernel.SetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        handle = WinApi.open_thread(
            thread_id, THREAD_GET_CONTEXT | THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME,
        )
        try:
            kernel.SuspendThread.argtypes = [wintypes.HANDLE]
            kernel.SuspendThread(wintypes.HANDLE(handle))
            try:
                buffer, is64, flags_offset = WinApi._context_buffer(pid)
                flags = (CONTEXT_AMD64 | 0x10000B) if is64 else 0x10007
                struct.pack_into("<I", buffer, flags_offset, flags)
                if not kernel.GetThreadContext(wintypes.HANDLE(handle), ctypes.byref(buffer)):
                    raise LabError(f"GetThreadContext fehlgeschlagen (TID {thread_id})")
                offsets = {
                    "rip": 0xF8, "rsp": 0x98, "rax": 0x78, "rcx": 0x80,
                    "rdx": 0x88, "rbx": 0x90, "rbp": 0xA0, "rsi": 0xA8,
                    "rdi": 0xB0, "r8": 0xB8, "r9": 0xC0, "r10": 0xC8,
                    "r11": 0xD0, "r12": 0xD8, "r13": 0xE0, "r14": 0xE8,
                    "r15": 0xF0, "eflags": 0x44,
                } if is64 else {
                    "eip": 0xB8, "esp": 0xC4, "eax": 0xB0, "ecx": 0xAC,
                    "edx": 0xA8, "ebx": 0xA4, "ebp": 0xB4, "esi": 0xA0,
                    "edi": 0x9C, "eflags": 0xC0,
                }
                width, fmt = (8, "<Q") if is64 else (4, "<I")
                applied: dict[str, str] = {}
                for name, value in values.items():
                    key = str(name).casefold()
                    if key not in offsets:
                        continue
                    struct.pack_into(fmt, buffer, offsets[key], int(value) & ((1 << (width * 8)) - 1))
                    applied[key] = hex(int(value))
                if not kernel.SetThreadContext(wintypes.HANDLE(handle), ctypes.byref(buffer)):
                    raise LabError(f"SetThreadContext fehlgeschlagen (TID {thread_id})")
                return {"thread_id": int(thread_id), "applied": applied}
            finally:
                kernel.ResumeThread.argtypes = [wintypes.HANDLE]
                kernel.ResumeThread(wintypes.HANDLE(handle))
        finally:
            WinApi.close_thread(handle)


class LabMode:
    """Zentraler, thread-sicherer Lab-Manager."""

    def __init__(self, api: type[WinApi] | None = None,
                 store: InvestigationStore | None = None,
                 audit_path: str | Path | None = None) -> None:
        self._api = api or WinApi
        self._store = store
        self._lock = threading.RLock()
        self._sessions: dict[str, LabSession] = {}
        self._closed: list[LabSession] = []
        self._events: list[dict[str, Any]] = []
        self._audit: list[dict[str, Any]] = []
        self._sequence = 0
        # Ein neuer Lauf bekommt eine neue Stream-ID; Clients koennen damit
        # einen SSE-Reconnect von einem Prozess-Neustart unterscheiden.
        self._stream_id = uuid.uuid4().hex
        self._freeze_threads: dict[str, dict[int, tuple[threading.Event, threading.Thread]]] = {}
        self._scans = ScanWorkflow()
        configured = audit_path or os.environ.get("INFLICTION_LAB_AUDIT")
        self._audit_path = Path(configured).expanduser() if configured else DEFAULT_AUDIT_PATH
        self._audit_header_written = False
        self._load_audit_locked()

    # ------------------------------------------------------------ sessions
    def _audit_file_lines(self) -> list[str]:
        try:
            if self._audit_path.exists():
                return self._audit_path.read_text(
                    encoding="utf-8", errors="replace",
                ).splitlines()
        except OSError:
            pass
        return []

    def _load_audit_locked(self) -> None:
        """Stellt Mutationen und Event-Cursor nach einem Neustart wieder her."""
        for line in self._audit_file_lines()[-MAX_AUDIT_RECORDS:]:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict) or not record.get("seq"):
                continue
            clean = _sanitize(record)
            # Alte Logs koennen seq noch als String enthalten; die SSE-API
            # liefert weiterhin einen Integer-Cursor.
            clean["seq"] = int(clean.get("seq") or 0)
            self._audit.append(clean)
            if clean.get("event") == "lab_mutation" or clean.get("kind"):
                self._events.append(clean)
            self._sequence = max(self._sequence, clean["seq"])
        self._events = self._events[-500:]
        self._audit = self._audit[-MAX_AUDIT_RECORDS:]

    def _append_audit_locked(self, record: dict[str, Any]) -> None:
        safe = _sanitize(record)
        self._audit.append(safe)
        self._audit = self._audit[-MAX_AUDIT_RECORDS:]
        try:
            self._audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self._audit_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(safe, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            # Audit-Schreiben darf die Mutation selbst nicht scheitern lassen;
            # die In-Memory-Kopie bleibt erhalten.
            pass

    def _expire_locked(self) -> None:
        now = time.time()
        stale = [
            session for session in self._sessions.values()
            if now - session.last_seen > LAB_SESSION_TTL_SECONDS
        ]
        for session in stale:
            self._close_locked(session, reason="ttl_expired")

    def _stop_freeze_threads_locked(self, session: LabSession) -> None:
        entries = self._freeze_threads.pop(session.token, {})
        for _address, (event, thread) in list(entries.items()):
            event.set()
        for _address, (_event, thread) in list(entries.items()):
            if thread is not threading.current_thread():
                thread.join(timeout=1.0)

    def _close_locked(self, session: LabSession, *, reason: str = "explicit") -> bool:
        """Beendet Hintergrundthreads, behaelte aber die Mutationshistorie."""
        self._stop_freeze_threads_locked(session)
        session.debug_stop = True
        session.debug_stop_event.set()
        thread = session.debug_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if session.debug_attached:
            try:
                self._api.debug_detach(session.pid)
            except Exception:
                pass
            session.debug_attached = False
        session.closed_at = time.time()
        removed = self._sessions.pop(session.token, None) is not None
        self._closed.append(session)
        self._closed = self._closed[-MAX_LAB_SESSIONS:]
        self._emit_locked("lab_session_close", pid=session.pid,
                          session_id=session.session_id, reason=reason)
        return removed

    def open_session(
        self, pid: int, process_name: str = "", *,
        allow_write: bool = False, allow_debug: bool = False,
        allow_inject: bool = False, allow_kernel: bool = False,
        allow_input: bool = False, allow_lua: bool = False,
        origin: str = "explicit",
    ) -> LabSession:
        if not isinstance(pid, int) or pid <= 0:
            raise LabError("pid muss eine positive Zahl sein.")
        if origin not in {"fixture", "explicit"}:
            raise LabError("origin muss 'fixture' oder 'explicit' sein.")
        # Injection schreibt zwangslaeufig in den Zielprozess; die Freigabe
        # wird deshalb automatisch mit erteilt statt eine zweite Huerde zu bauen.
        if allow_inject:
            allow_write = True
        token = secrets.token_hex(12)
        session = LabSession(
            token=token, pid=pid, process_name=process_name,
            allow_write=allow_write, allow_debug=allow_debug,
            allow_inject=allow_inject, allow_kernel=allow_kernel,
            allow_input=allow_input, allow_lua=allow_lua, origin=origin,
        )
        with self._lock:
            self._expire_locked()
            if len(self._sessions) >= MAX_LAB_SESSIONS:
                oldest = min(self._sessions.values(), key=lambda item: item.last_seen)
                self._close_locked(oldest, reason="max_sessions")
            self._sessions[token] = session
            self._emit_locked(
                "lab_session_open", pid=pid, session_id=session.session_id,
                origin=origin, allow_write=allow_write, allow_debug=allow_debug,
                allow_inject=allow_inject, allow_kernel=allow_kernel,
                allow_input=allow_input, allow_lua=allow_lua,
            )
        return session

    def close_session(self, token: str) -> bool:
        with self._lock:
            session = self._require_locked(token)
            return self._close_locked(session)

    def sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            self._expire_locked()
            return [session.as_dict() for session in self._sessions.values()]

    def heartbeat(self, token: str) -> dict[str, Any]:
        """Expliziter Keep-Alive; verlaengert die TTL einer Lab-Session."""
        session = self._require_capability(token, "read")
        return {"session_id": session.session_id, "last_seen": session.last_seen}

    def _require_locked(self, token: str) -> LabSession:
        session = self._sessions.get((token or "").strip())
        if session is None:
            raise LabError("Unbekannte oder geschlossene Lab-Session.")
        if time.time() - session.last_seen > LAB_SESSION_TTL_SECONDS:
            self._close_locked(session, reason="ttl_expired")
            raise LabError("Lab-Session ist abgelaufen; bitte erneut oeffnen.")
        session.last_seen = time.time()
        return session

    def _require_capability(self, token: str, capability: str) -> LabSession:
        if capability not in LAB_CAPABILITIES:
            raise LabError(f"Unbekannte Lab-Faehigkeit: {capability}")
        with self._lock:
            session = self._require_locked(token)
            if capability in {"write", "patch", "freeze", "script", "inject"} \
                    and not session.allow_write:
                raise LabError("Schreiben ist in dieser Session nicht freigeschaltet.")
            if capability == "inject" and not session.allow_inject:
                raise LabError("Injection ist in dieser Session nicht freigeschaltet.")
            if capability == "debug" and not session.allow_debug:
                raise LabError("Debugger ist in dieser Session nicht freigeschaltet.")
            if capability == "kernel" and not session.allow_kernel:
                raise LabError("Kernel-Zugriff ist in dieser Session nicht freigeschaltet.")
            if capability == "input" and not session.allow_input:
                raise LabError("HID-/Input-Emulation ist in dieser Session nicht freigeschaltet.")
            # lua_run fuehrt echten Lua-Code aus: eigenes High-Risk-Opt-in,
            # nicht implizit ueber 'read' oder 'write' erreichbar.
            if capability == "lua" and not session.allow_lua:
                raise LabError("Lua-Ausfuehrung ist in dieser Session nicht freigeschaltet.")
            return session

    @staticmethod
    def _note_scope(session: LabSession) -> dict[str, str]:
        """Oeffentliche Partition fuer Notizen - niemals den Lab-Token.

        Die Session-ID ist die harte Grenze zwischen Lab-Sessions.  Das
        Projektfeld ergaenzt eine menschlich lesbare Gruppierung, ersetzt aber
        nie die Session-Partition.
        """
        return {
            "session_id": session.session_id,
            "owner": session.session_id,
            "project": session.process_name or f"pid-{session.pid}",
        }

    def capabilities(self, token: str, *, probe_kernel: bool = False) -> dict[str, Any]:
        session = self._require_capability(token, "read")
        from asm_engine import Cs, Ks

        # Statisch und nebenwirkungsfrei: capabilities() darf niemals CPUID,
        # Service-Queries oder bcdedit ausloesen. Ein Kernel-Probe ist nur mit
        # allow_kernel + explizitem probe_kernel erlaubt und wird auditiert.
        kernel: dict[str, Any] = {
            "status": "not_probed",
            "probe_available": bool(session.allow_kernel),
            "note": "Kernel-Status nur mit allow_kernel und probe_kernel=True.",
        }
        if probe_kernel and session.allow_kernel:
            kernel = self.kernel_status(token)
        return {
            "session": session.as_dict(),
            "features": {
                "read": True,
                "write": session.allow_write,
                "patch": session.allow_write,
                "freeze": session.allow_write,
                "debug": session.allow_debug,
                "inject": session.allow_inject and session.allow_write,
                "kernel": session.allow_kernel,
                "input": session.allow_input,
                "script": session.allow_write,
                "asm": session.allow_write,
                "lua": session.allow_lua,
                "scan": True,
                "notes": True,
            },
            "assembler": {"keystone": Ks is not None, "capstone": Cs is not None},
            "kernel": kernel,
            "limits": {
                "max_patch_bytes": MAX_PATCH_BYTES,
                "max_inject_bytes": MAX_INJECT_BYTES,
                "max_breakpoints": MAX_BREAKPOINTS,
                "max_notes": MAX_NOTES,
                "lua_source": MAX_LUA_SOURCE,
                "max_sessions": MAX_LAB_SESSIONS,
                "session_ttl_seconds": LAB_SESSION_TTL_SECONDS,
            },
            "scans": self._scans.sessions(owner=session.session_id),
            "notes": self._store.stats(**self._note_scope(session)) if self._store
            else {"memory_only": True},
        }

    # ------------------------------------------------------------- reading
    def read(self, token: str, address: int, size: int) -> bytes:
        session = self._require_capability(token, "read")
        size = max(1, min(int(size), MAX_PATCH_BYTES))
        handle = self._api.open_process(session.pid, PROCESS_VM_READ | PROCESS_QUERY_INFORMATION)
        try:
            return self._api.read(handle, address, size)
        finally:
            self._api.close_handle(handle)

    def read_typed(self, token: str, address: int, value_type: str) -> dict[str, Any]:
        from runtime_analysis import _value_size, decode_typed

        size = _value_size(value_type)
        raw = self.read(token, address, size)
        return {
            "address": hex(address), "type": value_type,
            "value": decode_typed(raw, 0, value_type), "hex": raw.hex(" "),
        }

    # ------------------------------------------------------------ mutations
    def _record_mutation(
        self, session: LabSession, kind: str, *, result: Any = None,
        before_sha256: str | None = None, after_sha256: str | None = None,
        **details: Any,
    ) -> dict[str, Any]:
        """Protokolliert eine Mutation inklusive Hash, SSE und Append-Only-Log."""
        safe_details = _sanitize(details)
        safe_result = _sanitize(result)
        if before_sha256 is None:
            before_sha256 = _sha256_json({"kind": kind, "state": "before", **safe_details})
        if after_sha256 is None:
            after_sha256 = _sha256_json({
                "kind": kind, "state": "after", "result": safe_result, **safe_details,
            })
        at = time.time()
        record = {
            "seq": len(session.mutations) + 1,
            "stream_id": self._stream_id,
            "session_id": session.session_id,
            "kind": kind,
            "pid": session.pid,
            "at": at,
            "before_sha256": before_sha256,
            "after_sha256": after_sha256,
            "result": safe_result,
            "details": safe_details,
            **safe_details,
        }
        session.mutations.append(record)
        self._emit_locked(
            "lab_mutation", pid=session.pid, session_id=session.session_id,
            kind=kind, mutation_seq=record["seq"], result=safe_result,
            before_sha256=before_sha256, after_sha256=after_sha256,
            details=safe_details,
        )
        return record

    def write(self, token: str, address: int, data: bytes) -> dict[str, Any]:
        session = self._require_capability(token, "write")
        data = bytes(data)
        if not data or len(data) > MAX_PATCH_BYTES:
            raise LabError(f"Schreibgroesse muss 1..{MAX_PATCH_BYTES} Bytes sein.")
        handle = self._api.open_process(
            session.pid,
            PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION | PROCESS_QUERY_INFORMATION,
        )
        try:
            before = self._api.read(handle, address, len(data))
            old_protect = self._api.protect(handle, address, len(data), PAGE_EXECUTE_READWRITE)
            try:
                written = self._api.write(handle, address, data)
                # Hash der tatsaechlich zurueckgelesenen Bytes, nicht des
                # beabsichtigten Puffers.
                after = self._api.read(handle, address, len(data))
            finally:
                self._api.protect(handle, address, len(data), old_protect)
        finally:
            self._api.close_handle(handle)
        with self._lock:
            return self._record_mutation(
                session, "write", address=hex(address), length=written,
                before_sha256=hashlib.sha256(before).hexdigest(),
                after_sha256=hashlib.sha256(after).hexdigest(),
                undo_available=True, result={"written": written},
            )

    def patch(self, token: str, address: int, pattern: bytes, replacement: bytes) -> dict[str, Any]:
        if len(pattern) != len(replacement):
            raise LabError("Patch erfordert gleiche Laenge von pattern und replacement.")
        self._require_capability(token, "patch")
        current = self.read(token, address, len(pattern))
        if current != pattern:
            raise LabError(
                f"Pattern passt nicht bei 0x{address:X}: "
                f"erwartet {pattern.hex(' ')}, gefunden {current.hex(' ')}"
            )
        return self.write(token, address, replacement)

    def alloc(self, token: str, size: int, protect: int = PAGE_EXECUTE_READWRITE,
              address: int = 0) -> dict[str, Any]:
        session = self._require_capability(token, "write")
        if not 1 <= int(size) <= MAX_PATCH_BYTES:
            raise LabError(f"size muss 1..{MAX_PATCH_BYTES} sein.")
        handle = self._api.open_process(
            session.pid, PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ | PROCESS_QUERY_INFORMATION,
        )
        try:
            allocated = self._api.alloc(handle, int(size), int(protect), int(address))
        finally:
            self._api.close_handle(handle)
        with self._lock:
            self._record_mutation(session, "alloc", address=hex(allocated), size=int(size),
                                  protect=hex(int(protect)))
        return {"address": hex(allocated), "size": int(size), "protect": hex(int(protect))}

    def free(self, token: str, address: int, size: int = 0) -> dict[str, Any]:
        session = self._require_capability(token, "write")
        handle = self._api.open_process(session.pid, PROCESS_VM_OPERATION | PROCESS_QUERY_INFORMATION)
        try:
            self._api.free(handle, int(address), int(size))
        finally:
            self._api.close_handle(handle)
        with self._lock:
            self._record_mutation(session, "free", address=hex(int(address)))
        return {"freed": hex(int(address))}

    def protect(self, token: str, address: int, size: int, protect: int) -> dict[str, Any]:
        session = self._require_capability(token, "write")
        handle = self._api.open_process(session.pid, PROCESS_VM_OPERATION | PROCESS_QUERY_INFORMATION)
        try:
            old = self._api.protect(handle, int(address), int(size), int(protect))
        finally:
            self._api.close_handle(handle)
        with self._lock:
            self._record_mutation(session, "protect", address=hex(int(address)),
                                  size=int(size), old=hex(old), new=hex(int(protect)))
        return {"address": hex(int(address)), "old": hex(old), "new": hex(int(protect))}

    # ------------------------------------------------------------ injection
    def inject_dll(self, token: str, dll_path: str) -> dict[str, Any]:
        session = self._require_capability(token, "inject")
        path = Path(str(dll_path)).expanduser().resolve()
        if not path.is_file():
            raise LabError(f"DLL nicht gefunden: {path}")
        if path.stat().st_size > MAX_PATCH_BYTES:
            raise LabError("DLL ist zu gross.")
        # PE-Architektur pruefen, damit kein offensichtlicher Bitness-Mismatch
        # als kryptischer Remote-Crash endet.
        try:
            import pefile

            pe = pefile.PE(str(path), fast_load=True)
            machine = int(pe.FILE_HEADER.Machine)
            target_64 = ctypes.sizeof(ctypes.c_void_p) == 8
            if (machine == 0x8664) != target_64 and machine in (0x8664, 0x14C):
                raise LabError("DLL-Architektur passt nicht zum laufenden Infliction-Prozess.")
        except LabError:
            raise
        except Exception:
            pass

        payload = str(path).encode("utf-16-le") + b"\x00\x00"
        handle = self._api.open_process(
            session.pid,
            PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ |
            PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION,
        )
        try:
            remote = self._api.alloc(handle, len(payload), PAGE_READWRITE)
            after = b""
            try:
                self._api.write(handle, remote, payload)
                # Read-back: der Hash muss die tatsaechlich im Ziel stehenden
                # Bytes repraesentieren, nicht den beabsichtigten Puffer.
                after = self._api.read(handle, remote, len(payload))
                load_library = self._api.proc_address("kernel32.dll", "LoadLibraryW")
                result = self._api.create_remote_thread(handle, load_library, remote)
            finally:
                try:
                    self._api.free(handle, remote)
                except Exception:
                    pass
        finally:
            self._api.close_handle(handle)
        record = {
            "dll": str(path), "remote_string": hex(remote),
            "module_base": hex(int(result.get("exit_code", 0))),
            "thread_id": result.get("thread_id"), "completed": result.get("completed"),
        }
        with self._lock:
            session.injections.append(record)
            self._record_mutation(
                session, "inject_dll", result=result,
                before_sha256=hashlib.sha256(payload).hexdigest(),
                after_sha256=hashlib.sha256(after).hexdigest(), **record,
            )
        return record

    def inject_shellcode(self, token: str, data: bytes, *,
                         wait_ms: int = 3000, parameter: int = 0) -> dict[str, Any]:
        session = self._require_capability(token, "inject")
        payload = bytes(data)
        if not payload or len(payload) > MAX_INJECT_BYTES:
            raise LabError(f"Shellcode muss 1..{MAX_INJECT_BYTES} Bytes haben.")
        handle = self._api.open_process(
            session.pid,
            PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ |
            PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION,
        )
        try:
            remote = self._api.alloc(handle, len(payload), PAGE_EXECUTE_READWRITE)
            self._api.write(handle, remote, payload)
            after = self._api.read(handle, remote, len(payload))
            result = self._api.create_remote_thread(
                handle, remote, int(parameter), max(0, min(int(wait_ms), 30_000)),
            )
        finally:
            self._api.close_handle(handle)
        before_digest = hashlib.sha256(payload).hexdigest()
        record = {
            "address": hex(remote), "size": len(payload),
            "sha256": before_digest,
            "thread_id": result.get("thread_id"), "completed": result.get("completed"),
            "exit_code": result.get("exit_code"),
        }
        with self._lock:
            session.injections.append(record)
            self._record_mutation(
                session, "inject_shellcode", result=result,
                before_sha256=before_digest,
                after_sha256=hashlib.sha256(after).hexdigest(), **record,
            )
        return record

    # ------------------------------------------------------------- freeze
    def freeze(self, token: str, address: int, size: int, interval_ms: int = 200) -> dict[str, Any]:
        session = self._require_capability(token, "freeze")
        if not 20 <= interval_ms <= 5000:
            raise LabError("interval_ms muss zwischen 20 und 5000 liegen.")
        value = self.read(token, address, size)
        with self._lock:
            if address in session.freezes:
                raise LabError(f"Adresse 0x{address:X} ist bereits eingefroren.")
            stop = threading.Event()

            def restore() -> None:
                while not stop.is_set():
                    with self._lock:
                        entry = session.freezes.get(address)
                        if entry is None or not entry.get("active"):
                            return
                    try:
                        self.write(token, address, value)
                    except LabError:
                        return
                    # Stop-Event statt time.sleep: close/unfreeze beendet den
                    # Thread sofort statt erst nach dem naechsten Intervall.
                    stop.wait(interval_ms / 1000.0)

            value_digest = hashlib.sha256(value).hexdigest()
            session.freezes[address] = {
                "address": hex(address), "size": size,
                "value_sha256": value_digest,
                "interval_ms": interval_ms, "active": True,
            }
            thread = threading.Thread(target=restore, daemon=True, name=f"lab-freeze-{address:X}")
            self._freeze_threads.setdefault(token, {})[address] = (stop, thread)
            thread.start()
            return self._record_mutation(
                session, "freeze", address=hex(address), size=size,
                interval_ms=interval_ms,
                before_sha256=value_digest, after_sha256=value_digest,
                result={"active": True},
            )

    def unfreeze(self, token: str, address: int) -> bool:
        session = self._require_capability(token, "freeze")
        with self._lock:
            entry = session.freezes.get(address)
            if entry is None:
                return False
            entry["active"] = False
            session.freezes.pop(address, None)
            stopped = self._freeze_threads.get(token, {}).pop(address, None)
            if stopped is not None:
                stopped[0].set()
            self._emit_locked("lab_unfreeze", pid=session.pid, session_id=session.session_id, address=hex(address))
        if stopped is not None and stopped[1] is not threading.current_thread():
            stopped[1].join(timeout=1.0)
        return True

    # ------------------------------------------------------------- debugger
    def debug_attach(self, token: str) -> dict[str, Any]:
        session = self._require_capability(token, "debug")
        before = _sha256_json({"attached": session.debug_attached})
        self._api.debug_attach(session.pid)
        with self._lock:
            session.debug_attached = True
            return self._record_mutation(
                session, "debug_attach", pid=session.pid,
                before_sha256=before,
                after_sha256=_sha256_json({"attached": True}),
                result={"attached": True},
            )

    def debug_detach(self, token: str) -> bool:
        session = self._require_capability(token, "debug")
        with self._lock:
            session.debug_stop = True
            session.debug_stop_event.set()
            self._api.debug_detach(session.pid)
            session.debug_attached = False
            session.breakpoints.clear()
            self._emit_locked("lab_debug_detach", pid=session.pid, session_id=session.session_id)
            return True

    def start_debug_loop(self, token: str, timeout_ms: int = 5000) -> dict[str, Any]:
        session = self._require_capability(token, "debug")
        if session.debug_thread and session.debug_thread.is_alive():
            raise LabError("Debug-Loop laeuft bereits.")
        if not session.debug_attached:
            self.debug_attach(token)
        # timeout_ms ist eine echte Laufzeitbegrenzung und gleichzeitig das
        # maximale Wait-Intervall pro Debug-Event.
        budget_ms = max(50, min(int(timeout_ms), 60_000))
        deadline = time.monotonic() + budget_ms / 1000.0
        session.debug_stop = False
        session.debug_stop_event.clear()

        def loop() -> None:
            while not session.debug_stop and not session.debug_stop_event.is_set():
                remaining_ms = int(max(0.0, deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    break
                try:
                    # WaitForDebugEvent darf nie mit INFINITE blockieren.
                    event = self._api.wait_debug_event(min(1000, remaining_ms))
                except Exception as error:  # noqa: BLE001
                    with self._lock:
                        session.debug_events.append({"error": str(error), "at": time.time()})
                    break
                if event is None:
                    if session.debug_stop_event.wait(min(0.1, remaining_ms / 1000.0)):
                        break
                    continue
                with self._lock:
                    session.debug_events.append(event)
                    session.debug_events = session.debug_events[-500:]
                try:
                    status = DBG_CONTINUE
                    self._api.continue_debug_event(event["pid"], event["thread_id"], status)
                except Exception:
                    break

        session.debug_thread = threading.Thread(target=loop, daemon=True,
                                                name=f"lab-debug-{session.pid}")
        session.debug_thread.start()
        with self._lock:
            self._record_mutation(
                session, "debug_loop_start", pid=session.pid,
                timeout_ms=budget_ms, result={"started": True},
            )
        return {"started": True, "pid": session.pid, "timeout_ms": budget_ms}

    def stop_debug_loop(self, token: str) -> dict[str, Any]:
        session = self._require_capability(token, "debug")
        session.debug_stop = True
        session.debug_stop_event.set()
        thread = session.debug_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            try:
                self._api.debug_detach(session.pid)
            except Exception:
                pass
            thread.join(timeout=2.0)
        session.debug_thread = None
        session.debug_attached = False
        return {"stopped": True, "events": len(session.debug_events)}

    def debug_events(self, token: str, since: int = 0) -> list[dict[str, Any]]:
        session = self._require_capability(token, "debug")
        return [dict(row) for row in session.debug_events[max(0, int(since)):]]

    def set_hardware_breakpoint(self, token: str, address: int, slot: int | None = None,
                                length: int = 1, access: str = "execute") -> dict[str, Any]:
        session = self._require_capability(token, "debug")
        with self._lock:
            if slot is None:
                used = set(session.breakpoints)
                slot = next((i for i in range(MAX_BREAKPOINTS) if i not in used), None)
                if slot is None:
                    raise LabError(f"Alle {MAX_BREAKPOINTS} Hardware-Breakpoint-Slots belegt.")
            if slot not in range(MAX_BREAKPOINTS):
                raise LabError(f"Slot muss 0..{MAX_BREAKPOINTS - 1} sein.")
            existing = session.breakpoints.get(slot)
            if existing and existing["address"] != hex(address):
                raise LabError(f"Slot {slot} ist bereits mit {existing['address']} belegt.")
            before_state = _sha256_json(existing or {"slot": slot, "active": False})
            session.breakpoints[slot] = {
                "address": hex(address), "slot": slot, "active": True,
                "length": int(length), "access": access,
            }
        applied: dict[str, Any] = {}
        apply = getattr(self._api, "apply_hardware_breakpoint", None)
        if callable(apply) and session.debug_attached:
            try:
                applied = apply(session.pid, int(address), int(slot), int(length), str(access))
            except Exception as error:  # noqa: BLE001
                applied = {"error": str(error), "threads": []}
        with self._lock:
            after_state = _sha256_json(session.breakpoints.get(slot) or {})
            record = self._record_mutation(
                session, "hardware_breakpoint", address=hex(address), slot=slot,
                length=int(length), access=access,
                threads=applied.get("threads", []) if applied else [],
                note=("DRx gesetzt" if applied and applied.get("threads")
                      else "DRx protokolliert (Debugger nicht attached oder Fixture-API)"),
                before_sha256=before_state, after_sha256=after_state,
                result={"applied": bool(applied and applied.get("threads"))},
            )
            record["applied"] = bool(applied and applied.get("threads"))
            return record

    def clear_hardware_breakpoint(self, token: str, slot: int) -> bool:
        session = self._require_capability(token, "debug")
        with self._lock:
            removed = session.breakpoints.pop(slot, None)
        clear = getattr(self._api, "clear_hardware_breakpoint", None)
        if callable(clear) and removed and session.debug_attached:
            try:
                clear(session.pid, int(slot))
            except Exception:
                pass
        with self._lock:
            self._emit_locked("lab_breakpoint_clear", pid=session.pid, session_id=session.session_id, slot=slot)
            return removed is not None

    # ------------------------------------------------------------ scripting
    def run_script(self, token: str, source: str) -> list[dict[str, Any]]:
        """Auto-Assembler-DSL mit echten Bytes, Patches, Freeze und Injection.

        Zeilen:
          patch <addr> <hex> -> <hex>
          write <addr> <hex>
          assert <addr> == <hex>
          asm <addr> <instruction...>
          jmp <addr> -> <target>
          nop <addr> <count>
          freeze <addr> <size> [interval_ms]
          unfreeze <addr>
          inject <pfad-zur-dll>
          note <text>
        """
        session = self._require_capability(token, "script")
        if len(source) > 64_000:
            raise LabError("Script darf maximal 64000 Zeichen haben.")
        results: list[dict[str, Any]] = []
        for number, raw in enumerate(source.splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            try:
                if line.startswith("patch "):
                    parts = line.split()
                    if len(parts) != 4 or parts[2] != "->":
                        raise LabError("Format: patch <addr> <hex> -> <hex>")
                    results.append(self.patch(
                        token, int(parts[1], 0),
                        bytes.fromhex(parts[3]), bytes.fromhex(parts[4]),
                    ))
                elif line.startswith("write "):
                    parts = line.split()
                    if len(parts) != 3:
                        raise LabError("Format: write <addr> <hex>")
                    results.append(self.write(token, int(parts[1], 0), bytes.fromhex(parts[2])))
                elif line.startswith("assert "):
                    match = re.fullmatch(r"assert\s+(\S+)\s*==\s*(\S+)", line)
                    if not match:
                        raise LabError("Format: assert <addr> == <hex>")
                    actual = self.read(token, int(match.group(1), 0), len(match.group(2)) // 2)
                    expected = bytes.fromhex(match.group(2))
                    if actual != expected:
                        raise LabError(f"Assertion fehlgeschlagen: {actual.hex(' ')} != {expected.hex(' ')}")
                    results.append({"line": number, "op": "assert", "ok": True})
                elif line.startswith("asm "):
                    parts = line.split(None, 2)
                    if len(parts) != 3:
                        raise LabError("Format: asm <addr> <instruction...>")
                    results.append(self.assemble_and_write(token, int(parts[1], 0), parts[2]))
                elif line.startswith("jmp "):
                    match = re.fullmatch(r"jmp\s+(\S+)\s*->\s*(\S+)", line)
                    if not match:
                        raise LabError("Format: jmp <addr> -> <target>")
                    results.append(self.jump_patch(token, int(match.group(1), 0),
                                                   int(match.group(2), 0)))
                elif line.startswith("nop "):
                    parts = line.split()
                    if len(parts) != 3:
                        raise LabError("Format: nop <addr> <count>")
                    results.append(self.nop_patch(token, int(parts[1], 0), int(parts[2], 0)))
                elif line.startswith("freeze "):
                    parts = line.split()
                    if len(parts) not in (3, 4):
                        raise LabError("Format: freeze <addr> <size> [interval_ms]")
                    results.append(self.freeze(
                        token, int(parts[1], 0), int(parts[2], 0),
                        int(parts[3], 0) if len(parts) == 4 else 200,
                    ))
                elif line.startswith("unfreeze "):
                    parts = line.split()
                    if len(parts) != 2:
                        raise LabError("Format: unfreeze <addr>")
                    results.append({"unfrozen": self.unfreeze(token, int(parts[1], 0))})
                elif line.startswith("inject "):
                    results.append(self.inject_dll(token, line[7:].strip()))
                elif line.startswith("note "):
                    self.add_note(token, line[5:])
                    results.append({"line": number, "op": "note", "ok": True})
                else:
                    raise LabError(f"Unbekannte Anweisung: {line.split()[0]}")
            except (LabError, ValueError) as error:
                raise LabError(f"Zeile {number}: {error}") from error
        return results

    def lua_eval(self, token: str, source: str) -> dict[str, Any]:
        """AST-Sandbox: Literale, Operatoren und der read-Helper - kein eval/exec.

        Vollstaendige Lua-Chunks bleiben ``lua_run`` vorbehalten und brauchen
        ein eigenes High-Risk-Opt-in.
        """
        session = self._require_capability(token, "read")
        if not isinstance(source, str):
            raise LabError("Lua-Quelle muss ein String sein.")
        if len(source) > MAX_LUA_SOURCE:
            raise LabError(f"Lua-Quelle darf maximal {MAX_LUA_SOURCE} Zeichen haben.")
        blocked = re.search(r"\b(?:io|os|debug|require|dofile|loadfile|loadstring|package|python|eval|exec)\b", source)
        if blocked:
            raise LabError(f"Gesperrtes Symbol in Lua-Sandbox: {blocked.group(0)}")
        expr = source.strip()
        if expr.startswith("return "):
            expr = expr[7:].strip()

        def expression_read(address: Any, count: Any = 1) -> str:
            parsed = int(address, 0) if isinstance(address, str) else int(address)
            return self.read(token, parsed, int(count)).hex()

        value = _safe_eval_expression(expr, expression_read)
        with self._lock:
            self._emit_locked("lab_lua_eval", pid=session.pid, session_id=session.session_id)
        return {"result": str(value), "sandbox": "expressions-only-ast"}

    def lua_run(self, token: str, source: str, timeout_ms: int = 2000) -> dict[str, Any]:
        from lua_bridge import LuaBridge, LuaBridgeError

        # "lua" verlangt allow_lua (siehe _require_capability): ein separates
        # Opt-in, weil die Lua-Bruecke echte Chunks und die lab-interne API
        # ausfuehrt. Die Python-Bruecke selbst hat python.eval deaktiviert.
        session = self._require_capability(token, "lua")
        api = self._lua_api(session)
        try:
            result = LuaBridge(api).run(source, timeout_ms=timeout_ms)
        except LuaBridgeError as error:
            raise LabError(str(error)) from error
        with self._lock:
            self._emit_locked("lab_lua_run", pid=session.pid, session_id=session.session_id)
        result["pid"] = session.pid
        return result

    def _lua_api(self, session: LabSession) -> dict[str, Callable[..., Any]]:
        token = session.token
        from runtime_analysis import _value_size, decode_typed, get_reader

        api: dict[str, Callable[..., Any]] = {
            "read": lambda addr, size=16: self.read(token, int(addr), int(size)).hex(" "),
            "read_int": lambda addr, kind="i32": self.read_typed(token, int(addr), str(kind))["value"],
            "read_hex": lambda addr, size=16: self.read(token, int(addr), int(size)).hex(" "),
            "write": lambda addr, data: self.write(token, int(addr), bytes.fromhex(str(data).replace(" ", ""))) if session.allow_write else (_ for _ in ()).throw(LabError("write nicht freigeschaltet")),
            "patch": lambda addr, pattern, replacement: self.patch(token, int(addr), bytes.fromhex(str(pattern).replace(" ", "")), bytes.fromhex(str(replacement).replace(" ", ""))) if session.allow_write else (_ for _ in ()).throw(LabError("patch nicht freigeschaltet")),
            "assemble": lambda source, addr=0: __import__("asm_engine").assemble(str(source), int(addr)).as_dict(),
            "disassemble": lambda data, addr=0: __import__("asm_engine").disassemble(bytes.fromhex(str(data).replace(" ", "")), int(addr)),
            "note": lambda text, confidence="low", binding="": self.add_note(token, str(text), confidence=str(confidence), binding=str(binding)),
            "log": lambda *args: None,
        }

        try:
            reader = get_reader()
            modules = reader.list_modules(session.pid)
        except Exception:
            reader = None
            modules = []

        def module_base(name: str) -> int:
            wanted = str(name).casefold()
            for item in modules:
                if str(item.get("name", "")).casefold() == wanted:
                    return int(item.get("base", 0))
            raise LabError(f"Modul {name!r} nicht gefunden.")

        api["module_base"] = module_base
        api["modules"] = lambda: [{"name": m.get("name"), "base": int(m.get("base", 0)),
                                   "size": int(m.get("size", 0))} for m in modules]

        def resolve_chain(addr: int, *offsets: Any) -> dict[str, Any]:
            if reader is None:
                raise LabError("Prozess-Reader nicht verfuegbar.")
            return self._scans.resolve_chain(reader, session.pid, int(addr),
                                             [int(item) for item in offsets])

        api["resolve"] = resolve_chain

        def scan_aob(pattern: str, limit: int = 20) -> list[dict[str, Any]]:
            if reader is None:
                raise LabError("Prozess-Reader nicht verfuegbar.")
            return self._scans.aob_scan(
                reader, session.pid, str(pattern), limit=int(limit),
                owner=session.session_id,
            )["hits"]

        api["scan"] = scan_aob

        if session.allow_write:
            api["freeze"] = lambda addr, size=4, interval_ms=200: self.freeze(token, int(addr), int(size), int(interval_ms))
            api["unfreeze"] = lambda addr: self.unfreeze(token, int(addr))

        return api

    # ------------------------------------------------------------- assembler
    def assemble(self, token: str, source: str, address: int = 0, bitness: int = 64) -> dict[str, Any]:
        self._require_capability(token, "asm")
        from asm_engine import AsmError, assemble

        try:
            result = assemble(source, address=int(address), bitness=int(bitness))
        except AsmError as error:
            raise LabError(str(error)) from error
        return result.as_dict()

    def disassemble(self, token: str, data: bytes, address: int = 0,
                    bitness: int = 64, count: int = 0) -> dict[str, Any]:
        self._require_capability(token, "read")
        from asm_engine import AsmError, disassemble

        try:
            return disassemble(data, address=int(address), bitness=int(bitness), count=int(count))
        except AsmError as error:
            raise LabError(str(error)) from error

    def assemble_and_write(self, token: str, address: int, source: str,
                           bitness: int = 64) -> dict[str, Any]:
        self._require_capability(token, "asm")
        from asm_engine import AsmError, assemble

        try:
            result = assemble(source, address=int(address), bitness=int(bitness))
        except AsmError as error:
            raise LabError(str(error)) from error
        record = self.write(token, int(address), result.bytes)
        out = result.as_dict()
        out.update({"write": record, "written": len(result.bytes)})
        return out

    def jump_patch(self, token: str, source_address: int, target_address: int) -> dict[str, Any]:
        self._require_capability(token, "asm")
        from asm_engine import AsmError, jump_patch

        try:
            result = jump_patch(source_address, target_address)
        except AsmError as error:
            raise LabError(str(error)) from error
        payload = bytes.fromhex(result["hex"].replace(" ", ""))
        write_record = self.write(token, int(source_address), payload)
        result["write"] = write_record
        return result

    def nop_patch(self, token: str, address: int, count: int) -> dict[str, Any]:
        self._require_capability(token, "asm")
        if not 1 <= int(count) <= MAX_PATCH_BYTES:
            raise LabError("count muss >= 1 sein.")
        payload = b"\x90" * int(count)
        return {"nop": self.write(token, int(address), payload), "count": int(count)}

    # ------------------------------------------------------------- kernel
    @staticmethod
    def _kernel_client(module: Any) -> Any:
        client = getattr(module, "CLIENT", None)
        if client is None:
            raise LabError("Kernel-Client ist nicht verfuegbar.")
        return client

    @staticmethod
    def _kernel_service_summary(module: Any) -> dict[str, Any]:
        """Begrenzter, JSON-faehiger Kernel-Status fuer Audit-Hashes."""
        try:
            status = module.dbvm_status()
        except Exception as error:  # noqa: BLE001 - Audit darf nie den Aufruf brechen
            return {"query_error": str(error)}
        return {
            "dbvm_detected": bool(status.get("dbvm_detected")),
            "kernel_driver_service": status.get("kernel_driver_service"),
            "kernel_driver_running": bool(status.get("kernel_driver_running")),
        }

    @staticmethod
    def _result_field(result: Any, key: str) -> Any:
        return result.get(key) if isinstance(result, dict) else None

    def kernel_status(self, token: str) -> dict[str, Any]:
        session = self._require_capability(token, "kernel")
        import kernel_bridge

        before = _sha256_json({
            "kind": "kernel_status", "state": "before", "pid": session.pid,
        })
        try:
            status = kernel_bridge.dbvm_status()
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_status", before_sha256=before, after_sha256=before,
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Kernel-Status nicht verfuegbar: {error}") from error
        after = _sha256_json({"kind": "kernel_status", "state": "after", "status": status})
        with self._lock:
            self._record_mutation(
                session, "kernel_status", before_sha256=before, after_sha256=after,
                result={"ok": True, "status": status},
            )
        return status

    def kernel_load(self, token: str, path: str | None = None) -> dict[str, Any]:
        session = self._require_capability(token, "kernel")
        import kernel_bridge

        requested = "default" if path is None else str(path)
        before = _sha256_json({
            "kind": "kernel_load", "state": "before", "driver": requested,
        })
        # Auch die Lab-Bruecke validiert den Pfad. Ein fremder Treiber darf
        # niemals als Dienst registriert werden, selbst wenn kernel_bridge
        # spaeter einmal eine andere Policy verwendet.
        try:
            driver = str(kernel_bridge.validate_driver_path(path))
        except Exception as error:  # noqa: BLE001 - KernelError/TypeError/etc.
            with self._lock:
                self._record_mutation(
                    session, "kernel_load", before_sha256=before, after_sha256=before,
                    requested_driver=requested,
                    result={"ok": False, "rejected": True, "error": str(error)},
                )
            raise LabError(f"Kernel-Treiber abgelehnt: {error}") from error
        try:
            loaded = kernel_bridge.load_driver(driver)
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_load", before_sha256=before, after_sha256=before,
                    requested_driver=requested, driver=driver,
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Kernel-Treiber konnte nicht geladen werden: {error}") from error
        after = _sha256_json({
            "kind": "kernel_load", "state": "after", "driver": driver, "result": loaded,
        })
        with self._lock:
            self._record_mutation(
                session, "kernel_load", before_sha256=before, after_sha256=after,
                requested_driver=requested, driver=driver,
                result={
                    "ok": True,
                    "service": self._result_field(loaded, "service"),
                    "state": self._result_field(loaded, "state"),
                    "driver": driver,
                },
            )
        return loaded

    def kernel_unload(self, token: str) -> dict[str, Any]:
        session = self._require_capability(token, "kernel")
        import kernel_bridge

        before_state = self._kernel_service_summary(kernel_bridge)
        before = _sha256_json({
            "kind": "kernel_unload", "state": "before", "status": before_state,
        })
        try:
            unloaded = kernel_bridge.unload_driver()
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_unload", before_sha256=before, after_sha256=before,
                    service=before_state.get("kernel_driver_service"),
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Kernel-Treiber konnte nicht entladen werden: {error}") from error
        after_state = self._kernel_service_summary(kernel_bridge)
        after = _sha256_json({
            "kind": "kernel_unload", "state": "after", "status": after_state,
        })
        with self._lock:
            self._record_mutation(
                session, "kernel_unload", before_sha256=before, after_sha256=after,
                service=before_state.get("kernel_driver_service"),
                result={
                    "ok": True,
                    "removed": self._result_field(unloaded, "removed"),
                    "state": self._result_field(unloaded, "state"),
                    "after": after_state,
                },
            )
        return unloaded

    def kernel_read(self, token: str, address: int, size: int) -> bytes:
        session = self._require_capability(token, "kernel")
        import kernel_bridge

        before = _sha256_json({
            "kind": "kernel_read", "state": "before", "pid": session.pid,
            "address": hex(int(address)), "size": int(size),
        })
        try:
            data = bytes(self._kernel_client(kernel_bridge).read_memory(
                session.pid, int(address), int(size),
            ))
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_read", before_sha256=before, after_sha256=before,
                    address=hex(int(address)), size=int(size),
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Kernel-Lesen fehlgeschlagen: {error}") from error
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            self._record_mutation(
                session, "kernel_read", before_sha256=before, after_sha256=digest,
                address=hex(int(address)), size=int(size),
                result={"ok": True, "length": len(data), "sha256": digest},
            )
        return data

    def kernel_write(self, token: str, address: int, data: bytes) -> dict[str, Any]:
        session = self._require_capability(token, "kernel")
        payload = bytes(data)
        if not payload or len(payload) > MAX_PATCH_BYTES:
            raise LabError(f"Kernel-Schreibgroesse muss 1..{MAX_PATCH_BYTES} Bytes sein.")
        import kernel_bridge

        client = self._kernel_client(kernel_bridge)
        address = int(address)
        before_bytes = b""
        try:
            before_bytes = bytes(client.read_memory(session.pid, address, len(payload)))
        except Exception:  # noqa: BLE001 - Readback ist best effort, kein Schreibblock
            before_bytes = b""
        before = (hashlib.sha256(before_bytes).hexdigest() if before_bytes else
                  _sha256_json({
                      "kind": "kernel_write", "state": "before",
                      "pid": session.pid, "address": hex(address),
                      "length": len(payload),
                  }))
        try:
            written = client.write_memory(session.pid, address, payload)
            # Hash der tatsaechlich zurueckgelesenen Bytes, nicht des Puffers.
            after_bytes = bytes(client.read_memory(session.pid, address, len(payload)))
            after = hashlib.sha256(after_bytes).hexdigest()
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_write", before_sha256=before, after_sha256=before,
                    address=hex(address), length=len(payload),
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Kernel-Schreiben fehlgeschlagen: {error}") from error
        with self._lock:
            self._record_mutation(
                session, "kernel_write", before_sha256=before, after_sha256=after,
                address=hex(address), length=len(payload),
                result={"ok": True, "written": written, "sha256": after},
            )
        return {"written": written, "address": hex(address)}

    def kernel_alloc(self, token: str, size: int, protect: int = PAGE_EXECUTE_READWRITE) -> dict[str, Any]:
        session = self._require_capability(token, "kernel")
        if not 1 <= int(size) <= MAX_PATCH_BYTES:
            raise LabError(f"Kernel-Allokation muss 1..{MAX_PATCH_BYTES} Bytes sein.")
        import kernel_bridge

        before = _sha256_json({
            "kind": "kernel_alloc", "state": "before", "pid": session.pid,
            "size": int(size), "protect": hex(int(protect)),
        })
        try:
            address = self._kernel_client(kernel_bridge).alloc(
                session.pid, int(size), int(protect),
            )
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_alloc", before_sha256=before, after_sha256=before,
                    size=int(size), protect=hex(int(protect)),
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Kernel-Allokation fehlgeschlagen: {error}") from error
        after = _sha256_json({
            "kind": "kernel_alloc", "state": "after", "pid": session.pid,
            "address": hex(int(address)), "size": int(size), "protect": hex(int(protect)),
        })
        with self._lock:
            self._record_mutation(
                session, "kernel_alloc", before_sha256=before, after_sha256=after,
                address=hex(int(address)), size=int(size), protect=hex(int(protect)),
                result={"ok": True, "address": hex(int(address))},
            )
        return {"address": hex(int(address)), "size": int(size)}

    def kernel_physical_read(self, token: str, address: int, size: int) -> bytes:
        session = self._require_capability(token, "kernel")
        import kernel_bridge

        before = _sha256_json({
            "kind": "kernel_physical_read", "state": "before",
            "address": hex(int(address)), "size": int(size),
        })
        try:
            data = bytes(self._kernel_client(kernel_bridge).physical_read(
                int(address), int(size),
            ))
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "kernel_physical_read", before_sha256=before,
                    after_sha256=before, address=hex(int(address)), size=int(size),
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"Physisches Lesen fehlgeschlagen: {error}") from error
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            self._record_mutation(
                session, "kernel_physical_read", before_sha256=before,
                after_sha256=digest, address=hex(int(address)), size=int(size),
                result={"ok": True, "length": len(data), "sha256": digest},
            )
        return data

    # ------------------------------------------------------------- HID
    def hid_devices(self, token: str) -> list[dict[str, Any]]:
        session = self._require_capability(token, "input")
        import hid_bridge

        before = _sha256_json({"kind": "hid_devices", "state": "before"})
        try:
            devices = hid_bridge.list_devices()
        except Exception as error:  # noqa: BLE001 - kontrollierte Ablehnung
            with self._lock:
                self._record_mutation(
                    session, "hid_devices", before_sha256=before, after_sha256=before,
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"HID-Inventar nicht verfuegbar: {error}") from error
        after = _sha256_json({"kind": "hid_devices", "state": "after", "devices": devices})
        with self._lock:
            self._record_mutation(
                session, "hid_devices", before_sha256=before, after_sha256=after,
                result={"ok": True, "count": len(devices)},
            )
        return devices

    def hid_emulate(self, token: str, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        session = self._require_capability(token, "input")
        options = dict(params or {})
        import hid_bridge

        before = _sha256_json({
            "kind": "hid_emulate", "state": "before", "action": str(action),
            "params": options,
        })
        try:
            result = hid_bridge.HidEmulator().emulate(action, options)
        except Exception as error:  # noqa: BLE001 - HidError und Treiberfehler
            with self._lock:
                self._record_mutation(
                    session, "hid_emulate", before_sha256=before, after_sha256=before,
                    action=str(action), backend=str(options.get("backend") or "sendinput"),
                    result={"ok": False, "error": str(error)},
                )
            raise LabError(f"HID-Emulation fehlgeschlagen: {error}") from error
        after = _sha256_json({
            "kind": "hid_emulate", "state": "after", "action": str(action),
            "result": result,
        })
        with self._lock:
            self._record_mutation(
                session, "hid_emulate", before_sha256=before, after_sha256=after,
                action=str(action), backend=str(options.get("backend") or "sendinput"),
                result={"ok": True, "result": result},
            )
        return result

    # ------------------------------------------------------------- scans
    def _reader(self):
        from runtime_analysis import get_reader

        return get_reader()

    def scan_first(self, token: str, *, value_type: str = "i32", mode: str = "exact",
                   value: str | int | float | None = None, stride: int = 4,
                   max_bytes: int = 8 * 1024 * 1024, limit: int = 100,
                   label: str = "") -> dict[str, Any]:
        session = self._require_capability(token, "scan")
        try:
            result = self._scans.first_scan(
                self._reader(), session.pid, value_type=value_type, mode=mode,
                value=value, stride=int(stride), max_bytes=int(max_bytes),
                limit=int(limit), label=label, owner=session.session_id,
            )
        except ScanError as error:
            raise LabError(str(error)) from error
        with self._lock:
            self._emit_locked("lab_scan_first", pid=session.pid, session_id=session.session_id,
                              scan_id=result["scan_id"], candidates=result["candidates"])
        return result

    def scan_next(self, token: str, scan_id: str, *, mode: str = "changed",
                  value: str | int | float | None = None, limit: int = 100) -> dict[str, Any]:
        session = self._require_capability(token, "scan")
        try:
            result = self._scans.next_scan(
                self._reader(), scan_id, mode=mode, value=value, limit=int(limit),
                owner=session.session_id,
            )
        except ScanError as error:
            raise LabError(str(error)) from error
        with self._lock:
            self._emit_locked("lab_scan_next", pid=session.pid, session_id=session.session_id,
                              scan_id=scan_id, remaining=result["remaining"])
        return result

    def scan_aob(self, token: str, pattern: str, *, limit: int = 50,
                 max_bytes: int = 64 * 1024 * 1024) -> dict[str, Any]:
        session = self._require_capability(token, "scan")
        try:
            result = self._scans.aob_scan(
                self._reader(), session.pid, str(pattern), limit=int(limit),
                max_bytes=int(max_bytes), owner=session.session_id,
            )
        except Exception as error:  # noqa: BLE001 - RuntimeAnalysisError/ScanError
            raise LabError(f"AOB-Scan fehlgeschlagen: {error}") from error
        with self._lock:
            self._emit_locked("lab_scan_aob", pid=session.pid, session_id=session.session_id,
                              scan_id=result["scan_id"], hits=len(result.get("hits", [])))
        return result

    def pointer_map(self, token: str, target: int, *, depth: int = 3,
                    max_bytes: int = 8 * 1024 * 1024, limit: int = 80) -> dict[str, Any]:
        session = self._require_capability(token, "scan")
        try:
            result = self._scans.pointer_map(
                self._reader(), session.pid, int(target), depth=int(depth),
                max_bytes=int(max_bytes), limit=int(limit), owner=session.session_id,
            )
        except ScanError as error:
            raise LabError(str(error)) from error
        with self._lock:
            self._emit_locked("lab_pointer_map", pid=session.pid, session_id=session.session_id,
                              target=hex(int(target)), chains=len(result.get("chains", [])))
        return result

    def resolve_chain(self, token: str, base: int, offsets: list[int], *,
                      module: str = "", width: int = 0) -> dict[str, Any]:
        session = self._require_capability(token, "scan")
        try:
            return self._scans.resolve_chain(
                self._reader(), session.pid, int(base),
                [int(item) for item in offsets], module=module, width=int(width),
            )
        except ScanError as error:
            raise LabError(str(error)) from error

    def scan_sessions(self, token: str) -> list[dict[str, Any]]:
        session = self._require_capability(token, "scan")
        return self._scans.sessions(owner=session.session_id)

    def scan_snapshot(self, token: str, scan_id: str) -> dict[str, Any]:
        session = self._require_capability(token, "scan")
        try:
            return self._scans.snapshot(scan_id, owner=session.session_id)
        except ScanError as error:
            raise LabError(str(error)) from error

    # ---------------------------------------------------------------- notes
    @staticmethod
    def _memory_note_matches(note: dict[str, Any], *, pid: int | None,
                             target: str) -> bool:
        if pid is not None and note.get("pid") not in (None, pid):
            return False
        wanted = (target or "").casefold()
        if wanted and not any(
            wanted in str(note.get(field) or "").casefold()
            for field in ("target", "process")
        ):
            return False
        return True

    def add_note(
        self, token: str, text: str, *,
        confidence: str = "low", binding: str = "",
        tags: list[str] | None = None, target: str = "",
        observations: int = 0,
    ) -> dict[str, Any]:
        if confidence not in {"low", "medium", "high"}:
            raise LabError("confidence muss low|medium|high sein.")
        session = self._require_capability(token, "notes")
        # Eine Modulbindung ist eine Beobachtung; hoehere Stufen brauchen
        # zusaetzliche, unabhaengige Belege. Die Kappe gilt auch ohne Store.
        evidence = max(0, int(observations))
        if evidence == 0 and str(binding or "").strip():
            evidence = 1
        effective_confidence, _requested = _cap_confidence(confidence, evidence)
        with self._lock:
            if len(session.notes) >= MAX_NOTES:
                raise LabError(f"Maximal {MAX_NOTES} Notizen pro Session.")
            note_target = str(target or session.process_name
                              or f"pid-{session.pid}")
            note = {
                "id": len(session.notes) + 1,
                "pid": session.pid,
                "text": text[:2000],
                "confidence": effective_confidence,
                "requested_confidence": confidence,
                "observations": evidence,
                "binding": binding[:200],
                "target": note_target,
                "process": session.process_name,
                "at": time.time(),
                "persisted": False,
            }
            if self._store is not None:
                stored = self._store.append(
                    text, pid=session.pid, process=session.process_name,
                    target=note_target,
                    binding=binding, confidence=confidence, tags=tags,
                    source="lab", session=session.session_id,
                    observations=evidence, **self._note_scope(session),
                )
                note.update({
                    "persisted": True, "store_id": stored["id"],
                    "at": stored["created_at"],
                    "confidence": stored.get("confidence", effective_confidence),
                })
            session.notes.append(note)
            self._emit_locked(
                "lab_note", pid=session.pid, session_id=session.session_id,
                note_id=note["id"], confidence=note["confidence"],
                persisted=note["persisted"],
            )
            return note

    def notes(self, token: str) -> list[dict[str, Any]]:
        session = self._require_capability(token, "notes")
        with self._lock:
            return [dict(note) for note in session.notes]

    def notes_search(self, token: str, *, query: str = "", pid: int | None = None,
                     target: str = "", confidence: str = "",
                     limit: int = 200) -> list[dict[str, Any]]:
        session = self._require_capability(token, "notes")
        if self._store is not None:
            return self._store.list(
                query=query, pid=pid if pid is not None else None,
                target=target, confidence=confidence, limit=int(limit),
                **self._note_scope(session),
            )
        needle = query.casefold()
        wanted_confidence = str(confidence or "").casefold()
        rows = [dict(note) for note in session.notes
                if self._memory_note_matches(note, pid=pid, target=target)
                and (not needle or needle in str(note.get("text", "")).casefold())
                and (not wanted_confidence
                     or str(note.get("confidence") or "").casefold() == wanted_confidence)]
        return rows[-max(1, min(int(limit), 1000)):]

    def notes_delete(self, token: str, note_id: str) -> dict[str, Any]:
        session = self._require_capability(token, "notes")
        wanted = str(note_id)
        with self._lock:
            store_ids = [
                str(note["store_id"]) for note in session.notes
                if note.get("store_id") and (
                    str(note.get("id")) == wanted
                    or str(note.get("store_id")) == wanted
                )
            ]
        removed = False
        if self._store is not None:
            # Die UI kennt sowohl die lokale `id` als auch die Store-`store_id`.
            # Beide muessen denselben persistenten Eintrag treffen.
            for candidate in dict.fromkeys(store_ids or [wanted]):
                removed = self._store.delete(
                    candidate, **self._note_scope(session),
                ) or removed
        with self._lock:
            before = len(session.notes)
            session.notes = [
                note for note in session.notes
                if str(note.get("id")) != wanted
                and str(note.get("store_id") or "") != wanted
            ]
            removed = removed or len(session.notes) != before
        return {"deleted": removed, "id": note_id}

    def notes_clear(self, token: str, *, pid: int | None = None,
                    target: str = "") -> dict[str, Any]:
        session = self._require_capability(token, "notes")
        with self._lock:
            before = len(session.notes)
            session.notes = [
                note for note in session.notes
                if not self._memory_note_matches(note, pid=pid, target=target)
            ]
            removed_memory = before - len(session.notes)
        if self._store is None:
            return {"removed": removed_memory, "memory_only": True}
        removed = self._store.clear(
            pid=pid, target=target, **self._note_scope(session),
        )
        return {"removed": max(removed, removed_memory)}

    def notes_markdown(self, token: str, **filters: Any) -> str:
        session = self._require_capability(token, "notes")
        if self._store is None:
            return "# Investigation Notes\n\nKein persistenter Speicher konfiguriert.\n"
        # Explizite Scope-Filter des Aufrufers duerfen die Session-Grenze nicht
        # aufheben; die internen Werte gewinnen immer.
        filters.update(self._note_scope(session))
        filters.setdefault("pid", session.pid)
        return self._store.export_markdown(**filters)

    def notes_stats(self, token: str) -> dict[str, Any]:
        session = self._require_capability(token, "notes")
        return self._store.stats(**self._note_scope(session)) if self._store \
            else {"memory_only": True, "count": 0}

    def export_notes(self, token: str) -> str:
        """Export als JSON; persistente Notizen kommen aus dem InvestigationStore."""
        session = self._require_capability(token, "notes")
        if self._store is not None:
            payload = json.loads(self._store.export_json(
                pid=session.pid, **self._note_scope(session),
            ))
            payload.update({
                "pid": session.pid,
                "process": session.process_name,
                "session_notes": session.notes,
            })
            return json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._lock:
            return json.dumps({
                "schema": "infliction.lab.notes",
                "version": 1,
                "pid": session.pid,
                "process": session.process_name,
                "notes": session.notes,
            }, ensure_ascii=False, sort_keys=True)

    # --------------------------------------------------------------- events
    def _emit_locked(self, event: str, **details: Any) -> None:
        """SSE-Ereignis mit globalem seq, stream_id und ohne Token."""
        safe = _sanitize(details)
        safe.pop("token", None)
        self._sequence += 1
        row = {
            "seq": self._sequence,
            "stream_id": self._stream_id,
            "event": event,
            "at": time.time(),
            **safe,
        }
        self._events.append(row)
        self._events = self._events[-500:]
        # Nur Mutationen werden dauerhaft auditiert; Session-/Scan-Events
        # bleiben fluechtig, aber ebenfalls tokenfrei.
        if event == "lab_mutation":
            self._append_audit_locked(dict(row))

    @property
    def stream_id(self) -> str:
        """Identitaet des aktuellen Event-Stroms (wechselt beim Neustart)."""
        return self._stream_id

    def events(self, since: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._events if item["seq"] > since]

    def audit_records(self, *, limit: int = 500) -> list[dict[str, Any]]:
        """Lesender Zugriff auf die append-only Mutationshistorie."""
        with self._lock:
            rows = [dict(item) for item in self._audit]
            return rows[-max(1, min(int(limit), MAX_AUDIT_RECORDS)):]


LAB = LabMode(store=InvestigationStore())
