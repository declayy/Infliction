"""REA - Read-only Runtime Engineering Assistant.

Zweck: konzeptionelle und forensische Analyse *laufender* Programme auf Windows.
Das Modul liest Prozess-, Modul- und Speicherinformationen ueber offizielle
Windows-APIs. Es schreibt keinen Speicher, injiziert keinen Code, attachiert
keinen Debugger und fuehrt kein Sample aus. Alle Befunde sind Hypothesen.
"""

from __future__ import annotations

import ctypes
import json
import math
import ntpath
import re
import struct
import sys
import threading
import time
import uuid
from ctypes import wintypes
from typing import Any, Callable, Iterable

from analysis_policy import READONLY_REA_POLICY
from evidence_envelope import EvidenceEnvelope, format_envelope

MAX_SCAN_BYTES = 64 * 1024 * 1024
MAX_TIME_SECONDS = 12.0
CHUNK_SIZE = 1024 * 1024
MAX_STRING_HITS = 60
MAX_MODULE_LIST = 40
MAX_OBSERVATIONS = 80
MAX_EVENTS = 200
OBSERVATION_TTL_SECONDS = 900.0
MAX_POINTER_CANDIDATES = 5000
MAX_TYPED_CANDIDATES = 5000

PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
MEM_COMMIT = 0x1000
MEM_IMAGE = 0x1000000
MEM_MAPPED = 0x40000
MEM_PRIVATE = 0x20000

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010


class RuntimeAnalysisError(RuntimeError):
    """Fehler bei der read-only Laufzeitanalyse."""


CAPABILITY_MANIFEST: dict[str, Any] = {
    "mode": "read-only",
    "version": 2,
    "policy_id": READONLY_REA_POLICY.policy_id,
    "policy": READONLY_REA_POLICY.as_dict(),
    "enabled": [
        "processes", "modules", "regions", "read", "scan", "strings", "derive",
        "workflow", "report", "capabilities", "contract", "resources", "release",
        "structured", "scan_values", "xrefs", "pointer",
        "decrypt", "vault_status",
    ],
    "disabled": [
        "write", "patch", "freeze", "inject", "remote_call", "debugger_attach",
        "hardware_breakpoint", "execute_sample", "kernel_access", "anti_forensics",
    ],
    "target_selection": "explizite PID oder eindeutiger Prozessname; mehrdeutige Treffer werden abgelehnt; fuer decrypt ein absoluter Dateipfad",
    "evidence": "alle Befunde sind Hypothesen; Rohwert < zwei Proben < Modulbindung < verifiziert",
    "resources": "in-memory Beobachtungen mit TTL; keine Dateien, keine Zielzustaende",
}


def format_analysis_contract() -> str:
    """Maschinenlesbarer Gesamtvertrag: Policy, Manifest, Evidenz, Limits."""
    from evidence_envelope import CONFIDENCE_CEILING, DEFAULT_LIMITATIONS

    return json.dumps({
        "schema": "infliction.rea.contract",
        "version": 1,
        "policy": READONLY_REA_POLICY.as_dict(),
        "capabilities": CAPABILITY_MANIFEST,
        "evidence_stages": [
            "raw", "two_sample", "module_bound", "structure_hypothesis",
        ],
        "confidence_ceiling": CONFIDENCE_CEILING,
        "limitations": list(DEFAULT_LIMITATIONS),
        "envelope_schema": {
            "success": "bool",
            "error_code": "UPPER_SNAKE",
            "action": "string",
            "total": "int",
            "offset": "int",
            "limit": "int",
            "returned": "int",
            "rows": "array",
            "address_encoding": "hex string",
            "verified": "always false",
        },
        "host_effect": "none; read-only",
    }, ensure_ascii=False, sort_keys=True)


def format_capability_manifest() -> str:
    return (
        "REA Capability-Manifest (read-only, v{version})\n"
        "AKTIV: {enabled}\n"
        "AUS: {disabled}\n"
        "Zielwahl: {target_selection}\n"
        "Evidenz: {evidence}\n"
        "Ressourcen: {resources}\n"
        "Hinweis: Es gibt keinen Unlock-Pfad und keine stillen Fallbacks.".format(
            **CAPABILITY_MANIFEST
        )
    )


class _ObservationLedger:
    """Kleiner, thread-sicherer In-Memory-Ledger fuer REA-Beobachtungen."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._observations: list[dict[str, Any]] = []
        self._events: list[dict[str, Any]] = []
        self._sequence = 0
        # Ein Prozessstart beginnt eine neue Event-Sequenz. Die ID loesst beim
        # Client die Dedup-/Cursor-Zuruecksetzung aus, sonst werden niedrige
        # Seqs nach einem Neustart als alte Duplikate verworfen.
        self._stream_id = uuid.uuid4().hex
        # Eigener, monotoner Zaehler: die Ring-Kuerzung darf IDs nicht
        # wiederverwenden, und parallele record() Aufrufe muessen eindeutig
        # bleiben. _sequence gehoert den SSE-Ereignissen.
        self._observation_sequence = 0

    def record(self, kind: str, pid: int, summary: str, **details: Any) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._observation_sequence += 1
            entry = {
                "id": self._observation_sequence,
                "kind": kind,
                "pid": pid,
                "summary": summary[:300],
                "created_at": now,
                "expires_at": now + OBSERVATION_TTL_SECONDS,
                "state": "active",
                "orphan": False,
                "target_epoch": None,
                "release_receipt": None,
                **details,
            }
            self._observations.append(entry)
            self._observations = self._observations[-MAX_OBSERVATIONS:]
            self._emit_locked("observation", kind=kind, pid=pid, summary=entry["summary"])
        return dict(entry)

    def emit(self, event: str, **details: Any) -> None:
        with self._lock:
            self._emit_locked(event, **details)

    def _emit_locked(self, event: str, **details: Any) -> None:
        self._sequence += 1
        self._events.append({
            "seq": self._sequence,
            "stream_id": self._stream_id,
            "event": event,
            "at": time.time(),
            **details,
        })
        self._events = self._events[-MAX_EVENTS:]

    @property
    def stream_id(self) -> str:
        return self._stream_id

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._sequence

    def list(self, pid: int | None = None) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            self._observations = [
                item for item in self._observations if item["expires_at"] > now
            ]
            rows = []
            for item in self._observations:
                if pid is not None and item.get("pid") != pid:
                    continue
                row = dict(item)
                if row["expires_at"] <= now:
                    row["state"] = "expired"
                rows.append(row)
        return rows

    def release(self, pid: int | None = None) -> int:
        with self._lock:
            if pid is None:
                released_ids = [item["id"] for item in self._observations]
                self._observations.clear()
            else:
                released_ids = [
                    item["id"] for item in self._observations if item.get("pid") == pid
                ]
                keep = [item for item in self._observations if item.get("pid") != pid]
                self._observations = keep
            count = len(released_ids)
            self._emit_locked(
                "release", pid=pid, released=count,
                released_ids=released_ids,
                receipt=f"release-{self._sequence + 1}",
            )
        return count

    def events(self, since: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._events if item["seq"] > since]


OBSERVATIONS = _ObservationLedger()


def list_resources(pid: int | None = None) -> list[dict[str, Any]]:
    return OBSERVATIONS.list(pid)


def release_resources(pid: int | None = None) -> int:
    return OBSERVATIONS.release(pid)


def list_rea_events(since: int = 0) -> list[dict[str, Any]]:
    return OBSERVATIONS.events(since)


def format_resources(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "REA Ressourcen: keine aktiven Beobachtungen (TTL 15 Minuten)."
    lines = [f"REA Ressourcen: {len(rows)} aktive Beobachtungen (TTL 15 Minuten):"]
    for row in rows[-20:]:
        remaining = max(0.0, row["expires_at"] - time.time())
        lines.append(
            f"  #{row['id']} PID {row['pid']} {row['kind']}: {row['summary']} "
            f"(noch {remaining:.0f}s)"
        )
    if len(rows) > 20:
        lines.append(f"  ... und {len(rows) - 20} weitere")
    return "\n".join(lines)


REA_HYPOTHESIS_SOURCE = "runtime_analysis.runtime_analyze"
REA_HYPOTHESIS_ALTERNATIVES = (
    "Rohdaten-Artefakt im abgefragten Scope",
    "Treffer ausserhalb des abgefragten Scopes oder Zeitpunkts",
    "abweichende Interpretation nach Modulbindung oder weiterer Leseprobe",
)


def hypothesis_footer(
    action: str,
    *,
    confidence: str = "low",
    source: str = REA_HYPOTHESIS_SOURCE,
    alternatives: tuple[str, ...] = REA_HYPOTHESIS_ALTERNATIVES,
) -> str:
    """Explizite Hypothesen-Kennzeichnung mit Quelle, Konfidenz, Alternativen."""
    claim = (
        f"HYPOTHESE ({action}): Quelle={source}; Konfidenz={confidence}; "
        f"Alternativen={'; '.join(alternatives)}; verifiziert=false"
    )
    envelope = EvidenceEnvelope()
    envelope.add(claim, "observation", confidence)
    return "Hypothese: " + claim + "\n" + format_envelope(envelope)


def structured_envelope(
    action: str,
    rows: list[dict[str, Any]],
    *,
    total: int | None = None,
    offset: int = 0,
    limit: int = 20,
    error_code: str = "OK",
    **extra: Any,
) -> str:
    """Einheitliches, maschinenlesbares Ergebnis mit Hex-Adressen als Strings."""
    total = len(rows) if total is None else total
    return json.dumps({
        "success": error_code == "OK",
        "error_code": error_code,
        "action": action,
        "total": total,
        "offset": offset,
        "limit": limit,
        "returned": len(rows),
        "rows": rows,
        "hypothesis": True,
        "source": REA_HYPOTHESIS_SOURCE,
        "confidence": "low",
        "alternatives": list(REA_HYPOTHESIS_ALTERNATIVES),
        "verified": False,
        **extra,
    }, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------------
# Read-only Entschluesselung lokaler Infliction-Dateien
# ---------------------------------------------------------------------------

MAX_DECRYPT_INPUT = 64 * 1024 * 1024
MAX_DECRYPT_CHARS = 100_000


def _analysis_vault() -> Any:
    """Vault ohne Nebenwirkungen: kein Anlegen von Ordnern oder Keystore."""
    from crypto import Vault

    return Vault(create=False)


def _decrypt_path(path: str | None) -> Any:
    from pathlib import Path

    value = str(path or "").strip()
    if not value:
        raise RuntimeAnalysisError(
            "'path' wird benoetigt (absoluter Pfad zur verschluesselten Datei)."
        )
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        raise RuntimeAnalysisError(
            "'path' muss ein absoluter Pfad sein - REA errät keinen Workspace."
        )
    if not candidate.is_file():
        raise RuntimeAnalysisError(f"Datei nicht gefunden: {candidate}")
    if candidate.stat().st_size > MAX_DECRYPT_INPUT:
        raise RuntimeAnalysisError(
            f"Datei zu gross (> {MAX_DECRYPT_INPUT // (1024 * 1024)} MiB)."
        )
    return candidate


def vault_status_text() -> str:
    """Zeigt den Krypto-Status, niemals Schluesselmaterial oder Passwoerter."""
    vault = _analysis_vault()
    return json.dumps({
        "read_only": True,
        "available": bool(getattr(vault, "available", False)),
        "locked": bool(getattr(vault, "locked", False)),
        "has_password": bool(getattr(vault, "has_password", False)),
        "keystore_error": getattr(vault, "keystore_error", None),
        "hint": (
            "Bei gesperrtem Vault zuerst im Infliction-UI entsperren; "
            "REA fragt kein Passwort ab und speichert keines."
        ),
    }, ensure_ascii=False, sort_keys=True)


def decrypt_file_text(
    path: str | None,
    pattern: str | None = None,
    limit: int = 20,
) -> str:
    """Entschluesselt eine lokale Datei nur im Speicher und gibt Text zurueck.

    Es wird nichts auf die Platte geschrieben. Bei `pattern` werden nur
    passende Zeilen (mit Zeilennummer) geliefert. Die inhaltliche Deutung
    bleibt eine Hypothese; die Entschluesselung selbst ist deterministisch.
    """
    vault = _analysis_vault()
    if getattr(vault, "keystore_error", None) and not getattr(vault, "available", False):
        return structured_envelope(
            "decrypt", [], error_code="KEYSTORE_UNAVAILABLE",
            host_effect="none", retryable=False,
            hint=str(vault.keystore_error),
        )
    if getattr(vault, "locked", False) or not getattr(vault, "available", False):
        return structured_envelope(
            "decrypt", [], error_code="VAULT_LOCKED",
            host_effect="none", retryable=True,
            hint="Vault im UI entsperren; REA fragt kein Passwort ab.",
        )
    candidate = _decrypt_path(path)
    try:
        plaintext = vault.decrypt(candidate.read_bytes())
    except Exception as exc:
        return structured_envelope(
            "decrypt", [], error_code="DECRYPT_FAILED",
            host_effect="none", retryable=False,
            hint=f"{type(exc).__name__}: {exc}",
        )
    text = plaintext.decode("utf-8", errors="replace")
    max_lines = max(1, min(int(limit or 20), 200))

    if pattern:
        try:
            regex = re.compile(str(pattern), re.IGNORECASE)
        except re.error as exc:
            raise RuntimeAnalysisError(f"Ungueltiger Filter-Ausdruck: {exc}") from exc
        rows = []
        total = 0
        for number, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                total += 1
                if len(rows) < max_lines:
                    rows.append({
                        "line": number,
                        "text": line[:1000],
                    })
        body = json.dumps({
            "path": str(candidate),
            "chars": len(text),
            "matches": total,
            "returned": len(rows),
            "limit": max_lines,
            "rows": rows,
        }, ensure_ascii=False, indent=2, sort_keys=True)
    else:
        total = len(text)
        body = (
            f"Datei: {candidate}\n"
            f"Klartext-Zeichen: {total}\n"
            + ("Hinweis: Ausgabe gekuerzt.\n" if total > MAX_DECRYPT_CHARS else "")
            + "--- BEGINN KLARTEXT ---\n"
            + text[:MAX_DECRYPT_CHARS]
            + "\n--- ENDE KLARTEXT ---"
        )
    return body + "\n\n" + hypothesis_footer(
        "decrypt", confidence="low",
        alternatives=(
            "Entschluesselung erfolgreich, aber Inhalt falsch interpretiert",
            "Datei mit einem anderen Infliction-Keystore verschluesselt",
            "Zeilenfilter passt auf Artefakte im Klartext",
        ),
    )


# ---------------------------------------------------------------------------
# Reader abstraction (make the scanning logic testable without a live target)
# ---------------------------------------------------------------------------


class ProcessReader:
    def list_processes(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def list_modules(self, pid: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    def query_regions(self, pid: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    def read(self, pid: int, address: int, size: int) -> bytes:
        raise NotImplementedError

    def process_name(self, pid: int) -> str:
        for item in self.list_processes():
            if item.get("pid") == pid:
                return str(item.get("name", ""))
        return ""

    def process_path(self, pid: int) -> str:
        return ""

    def process_start_time(self, pid: int) -> str:
        return ""


# ---------------------------------------------------------------------------
# Windows implementation via ctypes
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class MODULEENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("th32ModuleID", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("GlblcntUsage", wintypes.DWORD),
            ("ProccntUsage", wintypes.DWORD),
            ("modBaseAddr", ctypes.c_void_p),
            ("modBaseSize", wintypes.DWORD),
            ("hModule", wintypes.HMODULE),
            ("szModule", wintypes.WCHAR * 256),
            ("szExePath", wintypes.WCHAR * 260),
        ]

    if ctypes.sizeof(ctypes.c_void_p) == 8:

        class MEMORY_BASIC_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BaseAddress", ctypes.c_void_p),
                ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", wintypes.DWORD),
                ("PartitionId", wintypes.WORD),
                ("RegionSize", ctypes.c_size_t),
                ("State", wintypes.DWORD),
                ("Protect", wintypes.DWORD),
                ("Type", wintypes.DWORD),
            ]

    else:

        class MEMORY_BASIC_INFORMATION(ctypes.Structure):  # type: ignore[no-redef]
            _fields_ = [
                ("BaseAddress", ctypes.c_void_p),
                ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", wintypes.DWORD),
                ("RegionSize", ctypes.c_size_t),
                ("State", wintypes.DWORD),
                ("Protect", wintypes.DWORD),
                ("Type", wintypes.DWORD),
            ]

    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
    _kernel32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.VirtualQueryEx.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID,
        ctypes.POINTER(MEMORY_BASIC_INFORMATION), ctypes.c_size_t,
    ]
    _kernel32.VirtualQueryEx.restype = ctypes.c_size_t
    _kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _open_read(pid: int) -> wintypes.HANDLE:
        handle = _kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not handle:
            raise RuntimeAnalysisError(
                f"Prozess {pid} konnte nicht read-only geoeffnet werden (Zugriff verweigert oder beendet)."
            )
        return handle

    class WindowsProcessReader(ProcessReader):
        def list_processes(self) -> list[dict[str, Any]]:
            snapshot = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snapshot == wintypes.HANDLE(-1).value:
                raise RuntimeAnalysisError("Prozess-Snapshot nicht verfuegbar.")
            result: list[dict[str, Any]] = []
            try:
                entry = PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(entry)
                ok = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
                while ok:
                    result.append({
                        "pid": int(entry.th32ProcessID),
                        "ppid": int(entry.th32ParentProcessID),
                        "name": entry.szExeFile,
                        "threads": int(entry.cntThreads),
                    })
                    ok = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            finally:
                _kernel32.CloseHandle(snapshot)
            return result

        def process_name(self, pid: int) -> str:
            handle = _kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
            if not handle:
                return super().process_name(pid)
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(buffer))
                if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                    return buffer.value.rsplit("\\", 1)[-1]
            finally:
                _kernel32.CloseHandle(handle)
            return super().process_name(pid)

        def process_path(self, pid: int) -> str:
            handle = _kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
            if not handle:
                return "unbekannt"
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(buffer))
                if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                    return buffer.value
            finally:
                _kernel32.CloseHandle(handle)
            return "unbekannt"

        def process_start_time(self, pid: int) -> str:
            handle = _kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
            if not handle:
                return ""
            try:
                created = wintypes.FILETIME()
                exited = wintypes.FILETIME()
                kernel = wintypes.FILETIME()
                user = wintypes.FILETIME()
                if not _kernel32.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited),
                    ctypes.byref(kernel), ctypes.byref(user),
                ):
                    return ""
                ticks = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
                return str(ticks)
            finally:
                _kernel32.CloseHandle(handle)

        def list_modules(self, pid: int) -> list[dict[str, Any]]:
            snapshot = _kernel32.CreateToolhelp32Snapshot(
                TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid,
            )
            if snapshot == wintypes.HANDLE(-1).value:
                raise RuntimeAnalysisError(f"Modul-Snapshot fuer {pid} nicht verfuegbar.")
            result: list[dict[str, Any]] = []
            try:
                entry = MODULEENTRY32W()
                entry.dwSize = ctypes.sizeof(entry)
                ok = _kernel32.Module32FirstW(snapshot, ctypes.byref(entry))
                while ok:
                    result.append({
                        "name": entry.szModule,
                        "path": entry.szExePath,
                        "base": int(entry.modBaseAddr or 0),
                        "size": int(entry.modBaseSize),
                    })
                    ok = _kernel32.Module32NextW(snapshot, ctypes.byref(entry))
            finally:
                _kernel32.CloseHandle(snapshot)
            return result

        def query_regions(self, pid: int) -> list[dict[str, Any]]:
            handle = _open_read(pid)
            result: list[dict[str, Any]] = []
            try:
                address = 0
                maximum = 1 << (ctypes.sizeof(ctypes.c_void_p) * 8)
                info = MEMORY_BASIC_INFORMATION()
                while 0 <= address < maximum:
                    returned = _kernel32.VirtualQueryEx(
                        handle, ctypes.c_void_p(address), ctypes.byref(info), ctypes.sizeof(info),
                    )
                    if not returned:
                        break
                    result.append({
                        "base": int(info.BaseAddress or 0),
                        "size": int(info.RegionSize),
                        "state": int(info.State),
                        "protect": int(info.Protect),
                        "type": int(info.Type),
                        "allocation_protect": int(info.AllocationProtect),
                    })
                    address = int(info.BaseAddress or 0) + int(info.RegionSize)
                    if int(info.RegionSize) <= 0:
                        break
            finally:
                _kernel32.CloseHandle(handle)
            return result

        def read(self, pid: int, address: int, size: int) -> bytes:
            if size <= 0 or size > 16 * 1024 * 1024:
                raise RuntimeAnalysisError("Lesegroesse muss zwischen 1 und 16 MiB liegen.")
            handle = _open_read(pid)
            try:
                buffer = ctypes.create_string_buffer(size)
                read = ctypes.c_size_t(0)
                if not _kernel32.ReadProcessMemory(
                    handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(read),
                ):
                    raise RuntimeAnalysisError(
                        f"Lesen bei 0x{address:X} fehlgeschlagen (Zugriff oder Region nicht resident)."
                    )
                return buffer.raw[:read.value]
            finally:
                _kernel32.CloseHandle(handle)


def get_reader() -> ProcessReader:
    if sys.platform != "win32":
        raise RuntimeAnalysisError(
            "Runtime-Analyse laeuft nur auf Windows (benoetigt kernel32-Prozess-APIs)."
        )
    return WindowsProcessReader()


# ---------------------------------------------------------------------------
# Pure scanning helpers (testbar ohne echten Prozess)
# ---------------------------------------------------------------------------


def protection_name(value: int) -> str:
    flags = []
    for bit, label in (
        (0x01, "NOACCESS"), (0x02, "R"), (0x04, "RW"), (0x08, "RWCOPY"),
        (0x10, "X"), (0x20, "XR"), (0x40, "XRW"), (0x80, "XRWCOPY"),
    ):
        if value & 0x0F == bit or (bit >= 0x10 and value & 0xF0 == bit):
            flags.append(label)
    if value & PAGE_GUARD:
        flags.append("GUARD")
    return "+".join(flags) or f"0x{value:X}"


def region_type_name(value: int) -> str:
    return {MEM_IMAGE: "IMAGE", MEM_MAPPED: "MAPPED", MEM_PRIVATE: "PRIVATE"}.get(value, "0x%x" % value)


def parse_pattern(pattern: str) -> tuple[bytes, bytes]:
    """Hex-Pattern mit '??'/'?' als Wildcard, z.B. '48 8B ?? 00'."""
    tokens = [t for t in re.split(r"[\s,]+", pattern.strip()) if t]
    if not tokens or len(tokens) > 256:
        raise RuntimeAnalysisError("Pattern muss 1 bis 256 Bytes enthalten.")
    data = bytearray()
    mask = bytearray()
    for token in tokens:
        if token.lower() in ("??", "?", "xx", "xx"):
            data.append(0)
            mask.append(0)
            continue
        if len(token) != 2 or not re.fullmatch(r"[0-9a-fA-F]{2}", token):
            raise RuntimeAnalysisError(f"Ungueltiges Pattern-Token: {token}")
        data.append(int(token, 16))
        mask.append(1)
    return bytes(data), bytes(mask)


def _matches(chunk: bytes, data: bytes, mask: bytes) -> bool:
    for i, (byte, use) in enumerate(zip(data, mask)):
        if use and chunk[i] != byte:
            return False
    return True


def readable_regions(regions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        region for region in regions
        if region.get("state") == MEM_COMMIT
        and not (region.get("protect", 0) & (PAGE_NOACCESS | PAGE_GUARD))
        and region.get("size", 0) > 0
    ]


class ScanBudget:
    def __init__(self, max_bytes: int = MAX_SCAN_BYTES, seconds: float = MAX_TIME_SECONDS):
        self.max_bytes = max_bytes
        self.deadline = time.monotonic() + seconds
        self.scanned = 0
        self.truncated = False
        self.stop_reason = ""

    def allow(self, size: int) -> bool:
        if self.scanned + size > self.max_bytes:
            self.truncated = True
            self.stop_reason = self.stop_reason or "max_bytes"
            return False
        if time.monotonic() > self.deadline:
            self.truncated = True
            self.stop_reason = self.stop_reason or "time_limit"
            return False
        self.scanned += size
        return True


def scan_pattern(
    reader: ProcessReader,
    pid: int,
    pattern: str,
    limit: int = 20,
    max_bytes: int = MAX_SCAN_BYTES,
) -> dict[str, Any]:
    data, mask = parse_pattern(pattern)
    budget = ScanBudget(max_bytes=max_bytes)
    hits: list[dict[str, Any]] = []
    regions = readable_regions(reader.query_regions(pid))
    for region in regions:
        if len(hits) >= limit or not budget.allow(region["size"]):
            continue
        base = int(region["base"])
        overlap = len(data) - 1
        carry = b""
        for offset in range(0, region["size"], CHUNK_SIZE):
            size = min(CHUNK_SIZE, region["size"] - offset)
            try:
                raw = reader.read(pid, base + offset, size)
            except RuntimeAnalysisError:
                continue
            window = carry + raw
            window_base = base + offset - len(carry)
            for i in range(max(0, len(window) - len(data) + 1)):
                if _matches(window[i:i + len(data)], data, mask):
                    hits.append({
                        "address": f"0x{window_base + i:X}",
                        "region_type": region_type_name(region.get("type", 0)),
                        "preview": window[i:i + 24].hex(" "),
                    })
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break
            carry = window[-(overlap):] if overlap else b""
    return {
        "pid": pid,
        "pattern": pattern,
        "hits": hits,
        "regions_scanned": len(regions),
        "bytes_scanned": budget.scanned,
        "truncated": bool(budget.truncated),
        **({"truncation_reason": budget.stop_reason} if budget.stop_reason else {}),
    }


def scan_strings(
    reader: ProcessReader,
    pid: int,
    min_length: int = 6,
    limit: int = MAX_STRING_HITS,
    max_bytes: int = MAX_SCAN_BYTES,
) -> dict[str, Any]:
    budget = ScanBudget(max_bytes=max_bytes)
    strings: list[dict[str, Any]] = []
    pattern = re.compile(rb"[\x20-\x7e]{%d,}" % max(2, min_length))
    regions = readable_regions(reader.query_regions(pid))
    for region in regions:
        if len(strings) >= limit or not budget.allow(region["size"]):
            continue
        base = int(region["base"])
        for offset in range(0, region["size"], CHUNK_SIZE):
            size = min(CHUNK_SIZE, region["size"] - offset)
            try:
                raw = reader.read(pid, base + offset, size)
            except RuntimeAnalysisError:
                continue
            for match in pattern.finditer(raw):
                text = match.group().decode("ascii", errors="replace")
                strings.append({
                    "address": f"0x{base + offset + match.start():X}",
                    "region_type": region_type_name(region.get("type", 0)),
                    "text": text[:160],
                })
                if len(strings) >= limit:
                    break
            if len(strings) >= limit:
                break
    return {
        "pid": pid,
        "min_length": min_length,
        "strings": strings,
        "bytes_scanned": budget.scanned,
        "truncated": bool(budget.truncated),
        **({"truncation_reason": budget.stop_reason} if budget.stop_reason else {}),
    }


def summarize_regions(regions: list[dict[str, Any]]) -> dict[str, Any]:
    committed = [r for r in regions if r.get("state") == MEM_COMMIT]
    by_type: dict[str, int] = {}
    for region in committed:
        key = region_type_name(region.get("type", 0))
        by_type[key] = by_type.get(key, 0) + 1
    suspicious = [
        {
            "address": f"0x{r['base']:X}",
            "size": r["size"],
            "protection": protection_name(r.get("protect", 0)),
            "type": region_type_name(r.get("type", 0)),
        }
        for r in committed
        if (r.get("protect", 0) & 0xF0) and (r.get("protect", 0) & 0xCE)
    ][:20]
    return {
        "total_regions": len(regions),
        "committed": len(committed),
        "committed_bytes": sum(int(r.get("size", 0)) for r in committed),
        "by_type": by_type,
        "executable_and_writable": suspicious,
    }


def derive_code(data: bytes, address: int | None = None) -> dict[str, Any]:
    """Heuristische, read-only Code-Hypothese aus gelesenen Bytes.

    Erkennt einen fuehrenden ASCII-Magic und zerlegt den Rest in 4-Byte-Felder.
    Typen sind Plausibilitaetsvermutungen, keine verifizierten Fakten.
    """
    if not data:
        raise RuntimeAnalysisError("Keine Bytes zum Ableiten vorhanden.")
    end = 0
    while end < len(data) and 32 <= data[end] < 127:
        end += 1
    magic = data[:end] if end >= 4 else b""
    magic_size = ((len(magic) + 3) // 4) * 4 if magic else 0
    fields: list[dict[str, Any]] = []
    offset = magic_size
    while offset + 4 <= len(data) and len(fields) < 16:
        chunk = data[offset:offset + 4]
        value = int.from_bytes(chunk, "little")
        float_value = struct.unpack("<f", chunk)[0]
        if (
            math.isfinite(float_value)
            and 1e-4 <= abs(float_value) <= 1e7
            and value not in (0, 0xFFFFFFFF)
        ):
            ctype = "ctypes.c_float"
            shown = f"{float_value:.4f}"
        elif value >= 0x80000000:
            ctype = "ctypes.c_uint32"
            shown = str(value)
        else:
            ctype = "ctypes.c_int32"
            shown = str(value)
        fields.append({
            "name": f"field_{offset}",
            "offset": offset,
            "ctype": ctype,
            "value": shown,
            "hex": f"0x{value:08X}",
        })
        offset += 4
    return {
        "magic": magic,
        "magic_size": magic_size,
        "fields": fields,
        "bytes": len(data),
        "address": address,
    }


def format_derived_code(data: dict[str, Any], pid: int, address: int) -> str:
    magic = data["magic"]
    lines = [
        f"REA Code-Ableitung (read-only) aus {data['bytes']} Bytes bei 0x{address:X} (PID {pid}):",
        "Hypothese - Typen aus Plausibilitaet geraten, nicht verifiziert.",
        "",
        "import ctypes",
        "",
        "class InferredStruct(ctypes.Structure):",
        "    _fields_ = [",
    ]
    if magic:
        lines.append(f'        ("magic", ctypes.c_char * {data["magic_size"]}),  # {magic!r}')
    for field in data["fields"]:
        lines.append(
            f'        ("{field["name"]}", {field["ctype"]}),  '
            f'# {field["hex"]} = {field["value"]}'
        )
    lines.append("    ]")
    lines.append("")
    lines.append("Beobachtete Werte:")
    for field in data["fields"]:
        lines.append(f'  +{field["offset"]:02d} {field["name"]} = {field["value"]} ({field["hex"]})')
    lines.append("")
    lines.append(
        "Hinweis: Magic und Feldgrenzen sind heuristisch. Adressen, Padding und "
        "Typen muessen gegen Symbole, Disassembly oder Quellcode verifiziert werden."
    )
    return "\n".join(lines)


def analyze_process(
    reader: ProcessReader,
    pid: int,
    include_strings: bool = True,
) -> dict[str, Any]:
    regions = reader.query_regions(pid)
    modules = reader.list_modules(pid)
    name = reader.process_name(pid)
    summary = summarize_regions(regions)
    hypotheses: list[str] = []
    if summary["executable_and_writable"]:
        hypotheses.append(
            "Es existieren ausfuehrbare UND beschreibbare Regionen - typisch fuer JIT, "
            "aber auch fuer Inline-Hooks oder injizierten Code. Kontext pruefen."
        )
    private = summary["by_type"].get("PRIVATE", 0)
    if private > 200:
        hypotheses.append(
            f"Ungewoehnlich viele PRIVATE-Regionen ({private}) - moeglich fuer Allocators, "
            "VMs oder manuell gemappte Speicherbereiche."
        )
    image_modules = [m for m in modules if str(m.get("name", "")).lower().endswith(".dll")]
    if len(image_modules) > 150:
        hypotheses.append("Sehr viele geladene DLLs; Modulliste auf unbekannte Namen hin pruefen.")
    result: dict[str, Any] = {
        "pid": pid,
        "process": name,
        "modules": modules[:MAX_MODULE_LIST],
        "module_count": len(modules),
        "region_summary": summary,
        "hypotheses": hypotheses,
        "scope": (
            "Read-only Triage. Keine Schreibzugriffe, keine Injektion, kein Debugger-Attach. "
            "Alle Aussagen sind Hypothesen und muessen gegen Disassembly, Symbole und "
            "offizielle Doku verifiziert werden."
        ),
    }
    if include_strings:
        result["strings"] = scan_strings(reader, pid, limit=30)["strings"]
    return result


def format_report(data: dict[str, Any]) -> str:
    lines = [f"REA Laufzeit-Analyse: {data.get('process', '?')} (PID {data.get('pid')})"]
    summary = data.get("region_summary", {})
    lines.append(
        "Regionen: {total} gesamt, {committed} committed, {bytes:,} Bytes; Typen: {types}".format(
            total=summary.get("total_regions", 0),
            committed=summary.get("committed", 0),
            bytes=summary.get("committed_bytes", 0),
            types=summary.get("by_type", {}),
        )
    )
    rwx = summary.get("executable_and_writable", [])
    lines.append(f"Ausfuehrbar+beschreibbar: {len(rwx)} Regionen")
    for region in rwx[:8]:
        lines.append(
            f"  {region['address']} {region['size']:,} B {region['protection']} {region['type']}"
        )
    lines.append(f"Module: {data.get('module_count', 0)} (erste {MAX_MODULE_LIST})")
    for module in data.get("modules", []):
        lines.append(
            f"  {module['name']} @0x{module.get('base', 0):X} "
            f"{module.get('size', 0):,} B  {module.get('path', '')}"
        )
    if data.get("strings"):
        lines.append("String-Stichprobe:")
        for item in data["strings"][:20]:
            lines.append(f"  {item['address']} [{item['region_type']}] {item['text']}")
    if data.get("hypotheses"):
        lines.append("Hypothesen:")
        for hypothesis in data["hypotheses"]:
            lines.append(f"  - {hypothesis}")
    lines.append(data.get("scope", ""))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool entry points
# ---------------------------------------------------------------------------


def _pid_or_name(value: str | int, reader: ProcessReader) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    processes = reader.list_processes()
    if "/" in text or "\\" in text:
        wanted = ntpath.normcase(ntpath.normpath(text))
        process_path = getattr(reader, "process_path", None)
        matches = [
            item for item in processes
            if process_path
            and ntpath.normcase(ntpath.normpath(str(process_path(int(item["pid"])) or ""))) == wanted
        ]
        identity = f"Image-Pfad '{text}'"
    else:
        matches = [
            item for item in processes
            if text.casefold() in str(item.get("name", "")).casefold()
        ]
        identity = f"Namensteil '{text}'"
    if not matches:
        raise RuntimeAnalysisError(f"Kein Prozess mit {identity} gefunden.")
    if len(matches) > 1:
        names = ", ".join(f"{m['pid']}:{m['name']}" for m in matches[:8])
        raise RuntimeAnalysisError(f"Mehrere Treffer: {names}")
    return int(matches[0]["pid"])


def process_identity(
    target: str | int, reader: ProcessReader | None = None,
) -> dict[str, Any]:
    reader = reader or get_reader()
    pid = _pid_or_name(target, reader)
    name = reader.process_name(pid)
    path = reader.process_path(pid)
    started_at = reader.process_start_time(pid)
    if not path or path == "unbekannt" or not started_at:
        raise RuntimeAnalysisError(
            f"Stabile Zielidentitaet fuer PID {pid} nicht lesbar; Freigabe wurde nicht angefragt."
        )
    return {"pid": pid, "name": name, "path": path, "started_at": started_at}


def _module_relative(address: int, modules: list[dict[str, Any]]) -> tuple[str, bool]:
    """Modulrelative Bindung statt nackter Adresse (read-only Hypothese)."""
    for module in modules:
        base = int(module.get("base", 0))
        size = int(module.get("size", 0))
        if base and size and base <= address < base + size:
            return f"{module.get('name', '?')}+0x{address - base:X}", True
    return f"ungebunden @0x{address:X}", False


VALUE_TYPES: dict[str, tuple[str, int]] = {
    "i32": ("<i", 4),
    "u32": ("<I", 4),
    "f32": ("<f", 4),
    "i64": ("<q", 8),
    "u64": ("<Q", 8),
    "f64": ("<d", 8),
}


def _value_size(value_type: str) -> int:
    key = value_type.casefold()
    if key not in VALUE_TYPES:
        raise RuntimeAnalysisError(
            "value_type muss einer von i32, u32, f32, i64, u64, f64 sein."
        )
    return VALUE_TYPES[key][1]


def parse_typed_value(value_type: str, raw: str | int | float) -> int | float:
    key = value_type.casefold()
    if key not in VALUE_TYPES:
        raise RuntimeAnalysisError(f"Unbekannter value_type: {value_type}")
    try:
        if key.startswith("f"):
            return float(str(raw))
        if key.startswith("u"):
            value = int(str(raw), 0)
            if value < 0:
                raise ValueError
            return value
        return int(str(raw), 0)
    except (TypeError, ValueError) as error:
        raise RuntimeAnalysisError(
            f"Wert {raw!r} passt nicht zu {key}."
        ) from error


def decode_typed(raw: bytes, offset: int, value_type: str) -> int | float:
    fmt, size = VALUE_TYPES[value_type.casefold()]
    if offset < 0 or offset + size > len(raw):
        raise RuntimeAnalysisError("Zu kurze Probe für decode_typed.")
    return struct.unpack_from(fmt, raw, offset)[0]


def compare_typed_snapshots(
    before: dict[int, bytes],
    after: dict[int, bytes],
    value_type: str,
    mode: str,
) -> list[dict[str, Any]]:
    """Reine, offline testbare Zwei-Proben-Bewertung (read-only)."""
    key = value_type.casefold()
    wanted = mode.casefold()
    allowed = {"exact", "increased", "decreased", "changed", "unchanged", "unknown"}
    if wanted not in allowed:
        raise RuntimeAnalysisError(
            "mode muss exact, increased, decreased, changed, unchanged oder unknown sein."
        )
    if wanted == "exact":
        raise RuntimeAnalysisError(
            "compare_typed_snapshots vergleicht zwei Snapshots; fuer exact nutze scan_typed_values mit value."
        )
    rows: list[dict[str, Any]] = []
    for address, first in sorted(before.items()):
        second = after.get(address)
        if second is None:
            continue
        try:
            old = decode_typed(first, 0, key)
            new = decode_typed(second, 0, key)
        except RuntimeAnalysisError:
            continue
        if isinstance(old, float) and isinstance(new, float):
            if math.isnan(old) or math.isnan(new):
                continue
            direction = "up" if new > old else "down" if new < old else "same"
        else:
            direction = "up" if new > old else "down" if new < old else "same"
        changed = direction != "same"
        keep = (
            wanted == "unknown"
            or (wanted == "changed" and changed)
            or (wanted == "unchanged" and not changed)
            or (wanted == "increased" and direction == "up")
            or (wanted == "decreased" and direction == "down")
        )
        if keep:
            rows.append({
                "address": f"0x{address:X}",
                "before": old,
                "after": new,
                "direction": direction,
            })
    return rows


def _collect_typed_snapshot(
    reader: ProcessReader,
    pid: int,
    value_type: str,
    max_bytes: int,
    stride: int,
) -> tuple[dict[int, bytes], ScanBudget, bool]:
    size = _value_size(value_type)
    step = max(size, int(stride))
    snapshot: dict[int, bytes] = {}
    budget = ScanBudget(max_bytes=max_bytes)
    for region in readable_regions(reader.query_regions(pid)):
        if len(snapshot) >= MAX_TYPED_CANDIDATES:
            return snapshot, budget, True, "candidate_limit"
        if not budget.allow(region["size"]):
            if budget.stop_reason:
                return snapshot, budget, True, budget.stop_reason
            continue
        base = int(region["base"])
        for offset in range(0, region["size"], CHUNK_SIZE):
            chunk_size = min(CHUNK_SIZE, region["size"] - offset)
            try:
                raw = reader.read(pid, base + offset, chunk_size)
            except RuntimeAnalysisError:
                continue
            for index in range(0, len(raw) - size + 1, step):
                snapshot[base + offset + index] = raw[index:index + size]
                if len(snapshot) >= MAX_TYPED_CANDIDATES:
                    return snapshot, budget, True, "candidate_limit"
    return snapshot, budget, bool(budget.truncated), budget.stop_reason


def scan_typed_values(
    reader: ProcessReader,
    pid: int,
    value_type: str,
    mode: str = "exact",
    value: str | int | float | None = None,
    limit: int = 20,
    max_bytes: int = 8 * 1024 * 1024,
    stride: int = 4,
) -> dict[str, Any]:
    """Read-only Wertscan mit Typmatrix und Zwei-Proben-Vergleich."""
    key = value_type.casefold()
    wanted = mode.casefold()
    size = _value_size(key)
    if wanted == "exact" and value is None:
        raise RuntimeAnalysisError("Für mode='exact' wird 'value' benötigt.")
    expected = parse_typed_value(key, value) if wanted == "exact" and value is not None else None
    first, budget, truncated, truncation_reason = _collect_typed_snapshot(
        reader, pid, key, max_bytes, stride,
    )
    rows: list[dict[str, Any]] = []
    if wanted == "exact":
        for address, raw in sorted(first.items()):
            try:
                current = decode_typed(raw, 0, key)
            except RuntimeAnalysisError:
                continue
            if current == expected:
                rows.append({
                    "address": f"0x{address:X}",
                    "value": current,
                    "type": key,
                    "width": size,
                })
                if len(rows) >= max(1, min(int(limit), 100)):
                    break
    else:
        time.sleep(0.05)
        second, second_budget, second_truncated, second_reason = _collect_typed_snapshot(
            reader, pid, key, max_bytes, stride,
        )
        compared = compare_typed_snapshots(first, second, key, wanted)
        for item in compared[:max(1, min(int(limit), 100))]:
            item.update({"type": key, "width": size})
            rows.append(item)
        truncated = truncated or second_truncated
        truncation_reason = truncation_reason or second_reason
        budget.scanned += second_budget.scanned
    result = {
        "pid": pid,
        "value_type": key,
        "mode": wanted,
        "hits": rows,
        "candidates": len(first),
        "bytes_scanned": budget.scanned,
        "truncated": bool(truncated),
    }
    if truncation_reason:
        result["truncation_reason"] = truncation_reason
    return result


def find_references(chunk: bytes, base: int, target: int, width: int) -> list[int]:
    """Reine Suche nach Little-Endian-Referenzen auf `target` in einem Chunk."""
    if width not in (4, 8):
        raise RuntimeAnalysisError("Referenzbreite muss 4 oder 8 Bytes sein.")
    needle = int(target & ((1 << (width * 8)) - 1)).to_bytes(width, "little")
    found: list[int] = []
    start = 0
    while True:
        index = chunk.find(needle, start)
        if index < 0:
            break
        found.append(base + index)
        start = index + 1
    return found


def scan_xrefs(
    reader: ProcessReader,
    pid: int,
    address: int,
    limit: int = 20,
    max_bytes: int = MAX_SCAN_BYTES,
) -> dict[str, Any]:
    """Findet statische Referenzen auf eine Adresse; kein Hardware-Breakpoint."""
    modules = reader.list_modules(pid)
    widths = (8, 4) if ctypes.sizeof(ctypes.c_void_p) == 8 else (4,)
    budget = ScanBudget(max_bytes=max_bytes)
    hits: list[dict[str, Any]] = []
    for region in readable_regions(reader.query_regions(pid)):
        if len(hits) >= limit or not budget.allow(region["size"]):
            continue
        base = int(region["base"])
        for offset in range(0, region["size"], CHUNK_SIZE):
            size = min(CHUNK_SIZE, region["size"] - offset)
            try:
                raw = reader.read(pid, base + offset, size)
            except RuntimeAnalysisError:
                continue
            for width in widths:
                for found in find_references(raw, base + offset, address, width):
                    binding, _ = _module_relative(found, modules)
                    hits.append({
                        "address": f"0x{found:X}",
                        "binding": binding,
                        "width": width,
                    })
                    if len(hits) >= limit:
                        break
                if len(hits) >= limit:
                    break
    return {"pid": pid, "target": f"0x{address:X}", "hits": hits, "bytes_scanned": budget.scanned}


def pointer_candidates(
    first: bytes,
    second: bytes,
    base: int,
    modules: list[dict[str, Any]],
    width: int = 8,
) -> list[dict[str, Any]]:
    """Reine Zwei-Proben-Pointerbewertung; wirft bei unvollständigen Proben."""
    if width not in (4, 8):
        raise RuntimeAnalysisError("Pointerbreite muss 4 oder 8 Bytes sein.")
    minimum = min(len(first), len(second))
    if minimum < width:
        raise RuntimeAnalysisError(
            "Zu kurze Pointer-Probe: unbekannte Operanden werden nicht still ersetzt."
        )
    rows: list[dict[str, Any]] = []
    for offset in range(0, minimum - width + 1, 4):
        one = int.from_bytes(first[offset:offset + width], "little")
        two = int.from_bytes(second[offset:offset + width], "little")
        if one != two or not one:
            continue
        binding, is_module = _module_relative(one, modules)
        if not is_module:
            continue
        rows.append({
            "address": f"0x{base + offset:X}",
            "target": f"0x{one:X}",
            "binding": binding,
        })
        if len(rows) >= MAX_POINTER_CANDIDATES:
            break
    return rows


def scan_pointer_stability(
    reader: ProcessReader,
    pid: int,
    address: int,
    size: int = 256,
) -> dict[str, Any]:
    """Zwei read-only Proben, keine Writes, keine Breakpoints."""
    modules = reader.list_modules(pid)
    width = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4
    length = max(width * 2, min(int(size), 64 * 1024))
    try:
        first = reader.read(pid, address, length)
        time.sleep(0.05)
        second = reader.read(pid, address, length)
    except RuntimeAnalysisError as error:
        raise RuntimeAnalysisError(
            f"Pointer-Analyse abgebrochen: unbekannte oder unlesbare Operanden ({error})."
        ) from error
    rows = pointer_candidates(first, second, address, modules, width=width)
    return {
        "pid": pid,
        "address": f"0x{address:X}",
        "width": width,
        "bytes": len(first),
        "candidates": rows,
        "truncated": len(rows) >= MAX_POINTER_CANDIDATES,
    }


def run_readonly_workflow(
    reader: ProcessReader,
    pid: int,
    pattern: str | None = None,
    limit: int = 8,
) -> str:
    """Orchestriert die read-only Triage in einem Aufruf.

    Orientierung -> Module/Regionen -> Anker-Scan -> Zwei-Proben-Ableitung ->
    Hypothesen mit Konfidenz und modulrelativer Bindung. Es wird nie geschrieben.
    """
    processes = {int(item["pid"]): item for item in reader.list_processes()}
    name = str(processes.get(pid, {}).get("name", "?"))
    modules = reader.list_modules(pid)
    regions = reader.query_regions(pid)
    summary = summarize_regions(regions)
    rwx = summary.get("executable_and_writable", [])

    lines = [
        f"REA Read-only Workflow: {name} (PID {pid})",
        "Gates: AKTIV processes/modules/regions/read/scan/strings/derive; "
        "AUS write/inject/debugger/execute/kernel. Ziel explizit, kein Fallback.",
        "Schritt 1/4 Orientierung: Modul- und Regionsbild",
        f"  Module: {len(modules)} (Beispiel: "
        + ", ".join(str(m.get("name", "?")) for m in modules[:6]) + ")",
        f"  Regionen: {summary['total_regions']} gesamt, "
        f"{summary['committed']} committed, {summary['committed_bytes']:,} Bytes",
        f"  ausfuehrbar UND beschreibbar: {len(rwx)} Regionen",
    ]
    OBSERVATIONS.emit("workflow_start", pid=pid, process=name)
    OBSERVATIONS.emit(
        "workflow_scope", pid=pid, process=name,
        modules=len(modules), regions=summary["total_regions"],
        committed=summary["committed"], rwx=len(rwx),
    )
    if len(modules) > 6:
        lines.append(f"  ... und {len(modules) - 6} weitere Module")
    if not rwx:
        lines.append("  Befund: keine klassischen RWE-Regionen sichtbar (Hypothese, kein Beweis).")

    lines.append("Schritt 2/4 Vertrauensgrenze:")
    lines.append(
        "  Alle Werte stammen aus PROCESS_VM_READ/Query APIs. Kein Write, "
        "kein Inject, kein Debugger-Attach, keine Sample-Ausfuehrung."
    )
    OBSERVATIONS.emit(
        "workflow_boundary", pid=pid,
        mode="read-only", host_effect="none",
        note="PROCESS_VM_READ/Query; kein Write/Inject/Debugger/Execute",
    )

    lines.append("Schritt 3/4 Anker und Struktur-Hypothesen:")
    if not pattern:
        lines.append("  Kein Pattern uebergeben - finde zuerst einen Anker mit 'scan' oder 'strings'.")
        OBSERVATIONS.emit(
            "workflow_anchor_missing", pid=pid,
            note="kein Pattern uebergeben; Scan/Strings zuerst ausfuehren",
        )
    else:
        scan = scan_pattern(reader, pid, pattern, limit=max(1, min(int(limit), 100)))
        lines.append(
            f"  Pattern {pattern!r}: {len(scan['hits'])} Treffer, "
            f"{scan['bytes_scanned']:,} Bytes geprueft"
        )
        OBSERVATIONS.emit(
            "workflow_scan", pid=pid, pattern=pattern[:60],
            hits=len(scan["hits"]), bytes_scanned=scan["bytes_scanned"],
        )
        if scan["truncated"]:
            lines.append("  Hinweis: Scan-Budget erreicht - nicht alle Regionen geprueft.")
        for hit in scan["hits"][:3]:
            addr = int(hit["address"], 16)
            binding, is_module = _module_relative(addr, modules)
            lines.append(f"  Anker {hit['address']} -> {binding} ({hit['region_type']})")
            OBSERVATIONS.record(
                "anchor", pid, f"Anker {hit['address']} -> {binding}",
                address=hit["address"], binding=binding,
            )
            OBSERVATIONS.emit(
                "workflow_anchor", pid=pid,
                address=hit["address"], binding=binding,
                module_bound=bool(is_module),
            )
            try:
                first = derive_code(reader.read(pid, addr, 64), address=addr)
                time.sleep(0.05)
                second = derive_code(reader.read(pid, addr, 64), address=addr)
            except RuntimeAnalysisError as error:
                lines.append(f"    Lesen nicht moeglich: {error}")
                continue
            values_first = [field["value"] for field in first["fields"]]
            values_second = [field["value"] for field in second["fields"]]
            changed = values_first != values_second
            confidence = "niedrig" if not changed else "mittel (zwei Proben)"
            OBSERVATIONS.emit(
                "workflow_derivation", pid=pid,
                address=hit["address"], confidence=confidence,
                stable=not changed, module_bound=bool(is_module),
            )
            lines.append(f"    Konfidenz: {confidence}; "
                         + ("Werte veraendert" if changed else "Werte stabil"))
            lines.append(
                "    " + format_derived_code(first, pid, addr).replace("\n", "\n    ")
            )
            if not is_module:
                lines.append(
                    "    Modulbindung fehlt: Adresse ist Hypothese, kein stabiler Offset."
                )

    lines.append("Schritt 4/4 Einordnung:")
    lines.append(
        "  Befunde sind heuristische Hypothesen. magic, Feldgrenzen, Typen und "
        "Verhalten muessen gegen Symbole, Disassembly oder Quellcode verifiziert werden."
    )
    lines.append(
        "  Konzeptionelle Mechaniken und Gegenmassnahmen: windows_knowledge_search "
        "oder knowledge_playbook nutzen."
    )
    lines.append(
        "  Manifest und Beobachtungen: runtime_analyze capabilities / resources; "
        "mit release vor Targetwechsel aufraeumen."
    )
    OBSERVATIONS.emit(
        "workflow_done", pid=pid, process=name,
        anchors=len(scan["hits"]) if pattern else 0,
        confidence_cap="two-sample hypothesis", verified=False,
        note="Befunde sind Hypothesen, kein verifizierter Fakt",
    )

    # Pflicht-Huelle: auch narrative Workflow-Antworten muessen Evidenzart,
    # Grenzen und Nicht-Beobachtung benennen. Kein Anspruch auf verified=true.
    envelope = EvidenceEnvelope()
    envelope.add(
        f"{len(modules)} Module und {summary['total_regions']} Regionen im Scope sichtbar",
        "observation", "low",
    )
    envelope.add(
        f"{len(rwx)} ausfuehrbar-und-beschreibbare Regionen im abgefragten Scope",
        "observation", "low",
    )
    for line in lines:
        if "Anker " in line and "->" in line:
            envelope.add(
                line.strip().lstrip("- "), "derivation", "medium"
            )
    lines.append(format_envelope(envelope))
    return "\n".join(lines)


def runtime_analyze(
    action: str,
    target: str | int | None = None,
    pattern: str | None = None,
    address: str | None = None,
    size: int = 256,
    limit: int = 20,
    reader: ProcessReader | None = None,
    value_type: str = "i32",
    value: str | int | float | None = None,
    mode: str = "exact",
    stride: int = 4,
    path: str | None = None,
) -> str:
    action = action.casefold().replace("-", "_")

    if action in CAPABILITY_MANIFEST["disabled"]:
        return structured_envelope(
            action, [], error_code="CAPABILITY_DISABLED",
            host_effect="not_started", retryable=False,
            hint="Diese Faehigkeit ist in Infliction dauerhaft ausgeschaltet.",
        )

    if action in ("contract", "analysis_contract", "policy"):
        return format_analysis_contract()

    if action in ("capabilities", "capability", "info", "status"):
        return format_capability_manifest()

    if action in ("vault_status", "vault", "crypto_status"):
        return vault_status_text()

    if action in ("decrypt", "decrypt_file", "decrypt_text", "entschluesseln"):
        return decrypt_file_text(
            path=path or (str(target) if target is not None else None),
            pattern=pattern,
            limit=limit,
        )

    if action in ("resources", "list_resources", "observations"):
        target_pid = None
        if target is not None:
            target_pid = _pid_or_name(target, reader or get_reader())
        return format_resources(list_resources(target_pid))

    if action in ("release", "cleanup", "reset_resources"):
        target_pid = None
        if target is not None:
            target_pid = _pid_or_name(target, reader or get_reader())
        released = release_resources(target_pid)
        return f"REA Ressourcen freigegeben: {released} Beobachtungen entfernt."

    reader = reader or get_reader()
    if action in ("processes", "list_processes", "ps"):
        processes = reader.list_processes()
        processes.sort(key=lambda item: str(item.get("name", "")).casefold())
        lines = [f"{len(processes)} Prozesse (read-only):"]
        for item in processes[:200]:
            lines.append(
                f"  PID {item['pid']:>7}  PPID {item.get('ppid', 0):>7}  "
                f"{item.get('name', '')} ({item.get('threads', 0)} Threads)"
            )
        return "\n".join(lines)

    if target is None:
        raise RuntimeAnalysisError("Für diese Aktion ist 'target' (PID oder Prozessname) erforderlich.")
    pid = _pid_or_name(target, reader)

    if action in ("modules", "list_modules"):
        modules = reader.list_modules(pid)
        lines = [f"{len(modules)} Module in PID {pid}:"]
        for module in modules[:MAX_MODULE_LIST]:
            lines.append(
                f"  {module['name']} @0x{module.get('base', 0):X} "
                f"{module.get('size', 0):,} B  {module.get('path', '')}"
            )
        return "\n".join(lines)

    if action in ("regions", "list_regions", "memory_map"):
        regions = reader.query_regions(pid)
        summary = summarize_regions(regions)
        lines = [f"Speicherregionen in PID {pid}: {summary['total_regions']} gesamt"]
        lines.append(f"Committed: {summary['committed']} Regionen, {summary['committed_bytes']:,} Bytes")
        lines.append(f"Typen: {summary['by_type']}")
        for region in regions[:120]:
            lines.append(
                f"  0x{region['base']:X} {region['size']:>12,} B "
                f"{protection_name(region.get('protect', 0)):>8} "
                f"{region_type_name(region.get('type', 0))}"
            )
        return "\n".join(lines)

    if action in ("read", "read_memory"):
        if not address:
            raise RuntimeAnalysisError("'address' wird benoetigt (z.B. '0x7ffb12340000').")
        addr = int(str(address), 0)
        raw = reader.read(pid, addr, max(1, min(int(size), 16 * 1024 * 1024)))
        preview = "".join(chr(b) if 32 <= b < 127 else "." for b in raw[:512])
        return (
            f"Read-only {len(raw)} Bytes bei 0x{addr:X} (PID {pid}):\n"
            f"HEX: {raw[:512].hex(' ')}\nASCII: {preview}\n\n"
            + hypothesis_footer("read")
        )

    if action in ("derive", "infer_code", "code"):
        if not address:
            raise RuntimeAnalysisError("'address' wird benoetigt (z.B. '0x7ffb12340000').")
        addr = int(str(address), 0)
        raw = reader.read(pid, addr, max(1, min(int(size), 16 * 1024 * 1024)))
        return (
            format_derived_code(derive_code(raw, address=addr), pid, addr)
            + "\n\n" + hypothesis_footer("derive", confidence="medium")
        )

    if action in ("scan", "scan_pattern", "aob"):
        if not pattern:
            raise RuntimeAnalysisError("'pattern' wird benoetigt (z.B. '48 8B ?? 00').")
        data = scan_pattern(reader, pid, pattern, limit=max(1, min(int(limit), 100)))
        lines = [
            f"AOB-Scan PID {pid}: {len(data['hits'])} Treffer, "
            f"{data['bytes_scanned']:,} Bytes, {data['regions_scanned']} Regionen"
        ]
        for hit in data["hits"]:
            lines.append(f"  {hit['address']} [{hit['region_type']}] {hit['preview']}")
        if data["truncated"]:
            lines.append("Hinweis: Scan-Budget erreicht - nicht alle Regionen geprueft.")
        lines.append(hypothesis_footer("scan"))
        return "\n".join(lines)

    if action in ("strings", "scan_strings"):
        data = scan_strings(reader, pid, limit=max(1, min(int(limit), MAX_STRING_HITS)))
        lines = [f"String-Scan PID {pid}: {len(data['strings'])} Treffer, {data['bytes_scanned']:,} Bytes"]
        for item in data["strings"]:
            lines.append(f"  {item['address']} [{item['region_type']}] {item['text']}")
        lines.append(hypothesis_footer("strings"))
        return "\n".join(lines)

    if action in ("scan_values", "value_scan", "values"):
        data = scan_typed_values(
            reader, pid, value_type, mode=mode, value=value,
            limit=limit, stride=stride,
        )
        OBSERVATIONS.record(
            "value_scan", pid,
            f"{value_type} {mode}: {len(data['hits'])} Treffer",
            candidates=data["candidates"],
        )
        lines = [
            f"REA Typ-Scan PID {pid}: {data['value_type']} {data['mode']}, "
            f"{len(data['hits'])} Treffer von {data['candidates']} Kandidaten, "
            f"{data['bytes_scanned']:,} Bytes",
        ]
        for hit in data["hits"]:
            lines.append(
                f"  {hit['address']} [{hit.get('direction', 'exact')}] "
                f"{hit.get('before', '')} -> {hit.get('after', hit.get('value'))} "
                f"({hit['type']}, {hit['width']} B)"
            )
        if data["truncated"]:
            lines.append("Hinweis: Kandidaten- oder Byte-Budget erreicht - Ergebnis unvollstaendig.")
        lines.append(hypothesis_footer("scan_values"))
        return "\n".join(lines)

    if action in ("xrefs", "xref", "references"):
        if not address:
            raise RuntimeAnalysisError("'address' wird benoetigt (Ziel der Referenzsuche).")
        target_address = int(str(address), 0)
        data = scan_xrefs(reader, pid, target_address, limit=limit)
        OBSERVATIONS.record(
            "xrefs", pid,
            f"{len(data['hits'])} Referenzen auf {data['target']}",
            target=data["target"],
        )
        lines = [
            f"REA Referenzsuche PID {pid} auf {data['target']}: "
            f"{len(data['hits'])} Treffer, {data['bytes_scanned']:,} Bytes"
        ]
        for hit in data["hits"]:
            lines.append(f"  {hit['address']} -> {hit['binding']} ({hit['width']} B)")
        lines.append("Hinweis: statische Referenzen, kein Hardware-Breakpoint; Hypothesen.")
        lines.append(hypothesis_footer("xrefs", confidence="medium"))
        return "\n".join(lines)

    if action in ("pointer", "pointer_stability", "pointermap"):
        if not address:
            raise RuntimeAnalysisError("'address' wird benoetigt (Start der Zwei-Proben-Analyse).")
        start = int(str(address), 0)
        data = scan_pointer_stability(reader, pid, start, size=size)
        OBSERVATIONS.record(
            "pointer", pid,
            f"{len(data['candidates'])} stabile Pointer-Kandidaten bei {data['address']}",
            address=data["address"],
        )
        lines = [
            f"REA Pointer-Stabilitaet PID {pid} bei {data['address']}: "
            f"{len(data['candidates'])} Kandidaten aus {data['bytes']} Bytes "
            f"({data['width']} B breit)"
        ]
        for hit in data["candidates"][:max(1, min(int(limit), 100))]:
            lines.append(f"  {hit['address']} -> {hit['target']} ({hit['binding']})")
        if data["truncated"]:
            lines.append("Hinweis: 5000-Kandidaten-Grenze erreicht.")
        lines.append("Kein Write, kein Breakpoint, kein Restart - nur zwei Leseproben.")
        lines.append(hypothesis_footer("pointer", confidence="medium"))
        return "\n".join(lines)

    if action in ("structured", "json", "json_scan"):
        if pattern:
            data = scan_pattern(reader, pid, pattern, limit=limit)
            rows = data["hits"]
            return structured_envelope(
                "scan", rows, total=len(rows), limit=limit,
                pid=pid, pattern=pattern, bytes_scanned=data["bytes_scanned"],
                truncated=data["truncated"],
            )
        summary = summarize_regions(reader.query_regions(pid))
        rows = summary["executable_and_writable"]
        return structured_envelope(
            "regions", rows, total=summary["total_regions"], limit=limit,
            pid=pid, committed=summary["committed"],
            committed_bytes=summary["committed_bytes"], by_type=summary["by_type"],
        )

    if action in ("workflow", "triage", "guided"):
        return run_readonly_workflow(
            reader, pid, pattern=pattern, limit=limit,
        )

    if action in ("report", "analyze", "full"):
        return format_report(analyze_process(reader, pid))

    raise RuntimeAnalysisError(
        "Unbekannte Aktion. Erlaubt: processes, modules, regions, read, scan, strings, "
        "derive, workflow, report, capabilities, resources, release, structured, "
        "scan_values, xrefs, pointer."
    )
