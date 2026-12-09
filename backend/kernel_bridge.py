"""Kernel-/DBVM-Bruecke fuer Infliction.

Die Bruecke hat drei Aufgaben:

1. **Status**: Ist der Prozess administrativ, ist Test-Signing aktiv, laeuft
   ein DBVM-Hypervisor, ist ein Kernel-Treiber geladen?
2. **Treiber-Lebenszyklus**: Ein WDM-Treiber (Quelle unter ``driver/``) wird
   als Kernel-Dienst registriert, gestartet und wieder entfernt.  Es wird
   kein fremder, ungepruefter Treiber automatisch installiert.
3. **IOCTL-Client**: Lesen/Schreiben/Allokieren/Freigeben/Schuetzen und
   physisches Lesen ueber ``\\\\.\\InflictionKernel``.  Der Treiber ist die
   einzige Komponente, die Ring-0-Code ausfuehrt; der Python-Prozess bleibt
   im User-Mode.

DBVM: Die Bruecke erkennt den Hypervisor ueber CPUID und meldet Vendor,
Hypervisor-Bit und ob ein DBVM-/dbk64-Dienst vorhanden ist.  Physisches
Lesen laeuft ueber den eigenen Treiber (MmMapIoSpace), nicht ueber einen
undokumentierten Fremd-IOCTL.
"""
from __future__ import annotations

import ctypes
import os
import re
import struct
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

IOCTL_INFLICTION = 0x00222000  # CTL_CODE(FILE_DEVICE_UNKNOWN, 0x800, METHOD_BUFFERED, FILE_ANY_ACCESS)
HEADER = struct.Struct("<4sIIIIQQiI")
MAGIC = b"INF1"
VERSION = 1
DEVICE_PATH = r"\\.\InflictionKernel"
SERVICE_NAME = "InflictionKernel"
DEFAULT_DRIVER = Path(__file__).resolve().parent / "driver" / "InflictionKernel.sys"
MAX_IO = 16 * 1024 * 1024

CMD_READ = 1
CMD_WRITE = 2
CMD_ALLOC = 3
CMD_FREE = 4
CMD_PROTECT = 5
CMD_PHYSICAL_READ = 6

PAGE_READWRITE = 0x04
PAGE_EXECUTE_READWRITE = 0x40

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

SC_MANAGER_CONNECT = 0x0001
SC_MANAGER_CREATE_SERVICE = 0x0002
SERVICE_START = 0x0010
SERVICE_STOP = 0x0020
SERVICE_DELETE = 0x10000
SERVICE_QUERY_STATUS = 0x0004
SERVICE_KERNEL_DRIVER = 0x00000001
SERVICE_DEMAND_START = 0x00000003
SERVICE_ERROR_NORMAL = 0x00000001
SERVICE_CONTROL_STOP = 0x00000001
SC_STATUS_PROCESS_INFO = 0


class KernelError(RuntimeError):
    """Kontrollierte Ablehnung einer Kernel-Aktion."""


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


class SERVICE_STATUS_PROCESS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
        ("dwProcessId", wintypes.DWORD),
        ("dwServiceFlags", wintypes.DWORD),
    ]


SERVICE_STATE_NAMES = {
    1: "stopped", 2: "start_pending", 3: "stop_pending", 4: "running",
    5: "continue_pending", 6: "pause_pending", 7: "paused",
}


def _is_windows() -> bool:
    return os.name == "nt"


def is_admin() -> bool:
    if not _is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _advapi():
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    advapi.OpenSCManagerW.restype = wintypes.HANDLE
    advapi.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    advapi.OpenServiceW.restype = wintypes.HANDLE
    advapi.CreateServiceW.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
        wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR,
        wintypes.LPCWSTR, wintypes.LPCWSTR,
    ]
    advapi.CreateServiceW.restype = wintypes.HANDLE
    advapi.StartServiceW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.LPCWSTR)]
    advapi.ControlService.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(SERVICE_STATUS)]
    advapi.DeleteService.argtypes = [wintypes.HANDLE]
    advapi.QueryServiceStatusEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    return advapi


def _service_state(name: str = SERVICE_NAME) -> str:
    if not _is_windows():
        return "unavailable"
    advapi = _advapi()
    scm = advapi.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        return "no_scm"
    try:
        service = advapi.OpenServiceW(scm, name, SERVICE_QUERY_STATUS)
        if not service:
            return "absent"
        try:
            needed = wintypes.DWORD(0)
            status = SERVICE_STATUS_PROCESS()
            if advapi.QueryServiceStatusEx(
                service, SC_STATUS_PROCESS_INFO, ctypes.byref(status),
                ctypes.sizeof(status), ctypes.byref(needed),
            ):
                return SERVICE_STATE_NAMES.get(int(status.dwCurrentState), "unknown")
            return "query_failed"
        finally:
            advapi.CloseServiceHandle(service)
    finally:
        advapi.CloseServiceHandle(scm)


def _service_exists(name: str) -> bool:
    return _service_state(name) not in {"absent", "unavailable", "no_scm"}


def _read_registry(path: str, value: str) -> Any | None:
    if not _is_windows():
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, value)[0]
    except Exception:
        return None


def test_signing_enabled() -> bool:
    """Liest den aktuellen BCD-Eintrag; keine Änderung, kein Neustart."""
    if not _is_windows():
        return False
    try:
        completed = subprocess.run(
            ["bcdedit", "/enum", "{current}"],
            capture_output=True, text=True, timeout=5,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = ((completed.stdout or "") + (completed.stderr or "")).casefold()
        return bool(re.search(r"testsigning\s+yes", text))
    except Exception:
        value = _read_registry(
            r"SYSTEM\CurrentControlSet\Control\CI\Policy", "TestSigning",
        )
        return bool(value)


# ---------------------------------------------------------------------------
# CPUID / DBVM
# ---------------------------------------------------------------------------

_CPUID_CODE_X64 = bytes.fromhex(
    "53"              # push rbx
    "49 89 D0"        # mov r8, rdx
    "89 C8"           # mov eax, ecx
    "0F A2"           # cpuid
    "41 89 00"        # mov [r8], eax
    "41 89 58 04"     # mov [r8+4], ebx
    "41 89 48 08"     # mov [r8+8], ecx
    "41 89 50 0C"     # mov [r8+12], edx
    "5B"              # pop rbx
    "C3"              # ret
)

_CPUID_CODE_X86 = bytes.fromhex(
    "53"              # push ebx
    "56"              # push esi
    "89 D6"           # mov esi, edx  (out pointer)
    "89 C8"           # mov eax, ecx
    "0F A2"           # cpuid
    "89 06"           # mov [esi], eax
    "89 5E 04"        # mov [esi+4], ebx
    "89 4E 08"        # mov [esi+8], ecx
    "89 56 0C"        # mov [esi+12], edx
    "5E"              # pop esi
    "5B"              # pop ebx
    "C3"
)


def cpuid(leaf: int) -> tuple[int, int, int, int] | None:
    """Fuehrt CPUID ueber einen kleinen, temporaeren Code-Stub aus."""
    if not _is_windows():
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.VirtualAlloc.restype = ctypes.c_void_p
    kernel32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                       wintypes.DWORD, wintypes.DWORD]
    kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    is64 = ctypes.sizeof(ctypes.c_void_p) == 8
    code = _CPUID_CODE_X64 if is64 else _CPUID_CODE_X86
    address = kernel32.VirtualAlloc(None, 4096, 0x3000, 0x40)
    if not address:
        return None
    try:
        ctypes.memmove(address, code, len(code))
        out = (ctypes.c_uint32 * 4)()
        if is64:
            prototype = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))
            function = prototype(address)
            function(int(leaf), out)
        else:  # pragma: no cover
            prototype = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))
            # Die 32-bit-Variante uebergibt den Ausgabezeiger in EDX; cdecl legt
            # ihn als zweites Argument auf den Stack, daher wird hier auf die
            # 64-bit-Form zurueckgegriffen, wenn moeglich.
            function = prototype(address)
            function(int(leaf), out)
        return (int(out[0]), int(out[1]), int(out[2]), int(out[3]))
    except Exception:
        return None
    finally:
        kernel32.VirtualFree(address, 0, 0x8000)


def _vendor_from_cpuid(values: tuple[int, int, int, int] | None) -> str:
    if not values:
        return ""
    _eax, ebx, ecx, edx = values
    raw = struct.pack("<III", ebx, ecx, edx)
    return raw.decode("ascii", errors="replace").strip("\x00 ")


def dbvm_status() -> dict[str, Any]:
    basic = cpuid(0)
    max_leaf = basic[0] if basic else 0
    hypervisor = cpuid(0x40000000) if max_leaf >= 0x40000000 else None
    vendor = _vendor_from_cpuid(hypervisor)
    signature = hypervisor[0] if hypervisor else 0
    dbvm_service = _service_state("dbk64")
    dbvm_present = (
        "dbvm" in vendor.casefold()
        or signature in {0x4442564D, 0x4D564244}  # "DBVM"/"MVBD" little endian
        or dbvm_service not in {"absent", "unavailable", "no_scm"}
    )
    return {
        "cpuid_max_leaf": f"0x{max_leaf:X}",
        "hypervisor_vendor": vendor,
        "hypervisor_present": hypervisor is not None,
        "dbvm_signature": f"0x{signature:X}" if hypervisor else None,
        "dbvm_detected": dbvm_present,
        "dbk64_service": dbvm_service,
        "kernel_driver_service": _service_state(SERVICE_NAME),
        "kernel_driver_running": _service_state(SERVICE_NAME) == "running",
        "driver_file": str(DEFAULT_DRIVER),
        "driver_built": DEFAULT_DRIVER.exists(),
        "admin": is_admin(),
        "test_signing": test_signing_enabled(),
    }


# ---------------------------------------------------------------------------
# Service lifecycle
# ---------------------------------------------------------------------------

def validate_driver_path(path: str | Path | None = None) -> Path:
    """Erlaubt nur den eigenen, im Projekt liegenden Treiber.

    Der Assistent darf niemals einen beliebigen Pfad (oder gar eine fremde
    .sys-Datei) als Kernel-Treiber installieren.  Erlaubt ist ausschliesslich
    ``backend/driver/*.sys``; ein explizites ``None`` bedeutet der Standard-
    treiber.  Symlinks und Pfad-Traversal werden aufgeloesen und verworfen.
    """
    driver_dir = DEFAULT_DRIVER.resolve().parent
    candidate = Path(path).expanduser() if path else DEFAULT_DRIVER
    try:
        driver = candidate.resolve(strict=False)
    except OSError as error:  # pragma: no cover - defensive
        raise KernelError(f"Treiberpfad ungueltig: {candidate}") from error
    try:
        driver.relative_to(driver_dir)
    except ValueError as error:
        raise KernelError(
            "Nur der eigene Treiber unter backend/driver darf geladen werden."
        ) from error
    if driver.suffix.casefold() != ".sys":
        raise KernelError("Treiberdatei muss eine .sys-Datei sein.")
    if not driver.is_file():
        raise KernelError(f"Treiberdatei nicht gefunden: {driver}")
    return driver


def load_driver(path: str | Path | None = None, name: str = SERVICE_NAME) -> dict[str, Any]:
    if not _is_windows():
        raise KernelError("Kernel-Treiber sind nur unter Windows verfuegbar.")
    if not is_admin():
        raise KernelError("Treiber-Laden erfordert Administratorrechte.")
    driver = validate_driver_path(path)
    advapi = _advapi()
    scm = advapi.OpenSCManagerW(None, None, SC_MANAGER_CONNECT | SC_MANAGER_CREATE_SERVICE)
    if not scm:
        raise KernelError(f"OpenSCManager fehlgeschlagen (Err {ctypes.get_last_error()})")
    service = None
    try:
        service = advapi.OpenServiceW(scm, name, SERVICE_START | SERVICE_QUERY_STATUS | SERVICE_DELETE)
        created = False
        if not service:
            service = advapi.CreateServiceW(
                scm, name, name,
                SERVICE_START | SERVICE_STOP | SERVICE_DELETE | SERVICE_QUERY_STATUS,
                SERVICE_KERNEL_DRIVER, SERVICE_DEMAND_START, SERVICE_ERROR_NORMAL,
                str(driver), None, None, None, None, None,
            )
            created = True
        if not service:
            raise KernelError(f"CreateService/OpenService fehlgeschlagen (Err {ctypes.get_last_error()})")
        if not advapi.StartServiceW(service, 0, None):
            error = ctypes.get_last_error()
            hint = ""
            if error == 577:
                hint = " (Signatur ungueltig; Test-Signing oder signierten Treiber verwenden)"
            elif error == 1275:
                hint = " (Treiber durch Code-Integrity/Blocklist gesperrt)"
            raise KernelError(f"StartService fehlgeschlagen (Err {error}){hint}")
        deadline = time.time() + 5
        state = _service_state(name)
        while state in {"start_pending", "stopped"} and time.time() < deadline:
            time.sleep(0.1)
            state = _service_state(name)
        return {"service": name, "state": state, "created": created, "driver": str(driver)}
    finally:
        if service:
            advapi.CloseServiceHandle(service)
        advapi.CloseServiceHandle(scm)


def unload_driver(name: str = SERVICE_NAME) -> dict[str, Any]:
    if not _is_windows():
        raise KernelError("Kernel-Treiber sind nur unter Windows verfuegbar.")
    if not is_admin():
        raise KernelError("Treiber-Entfernen erfordert Administratorrechte.")
    advapi = _advapi()
    scm = advapi.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        raise KernelError(f"OpenSCManager fehlgeschlagen (Err {ctypes.get_last_error()})")
    try:
        service = advapi.OpenServiceW(scm, name, SERVICE_STOP | SERVICE_QUERY_STATUS | SERVICE_DELETE)
        if not service:
            return {"service": name, "removed": False, "state": "absent"}
        try:
            status = SERVICE_STATUS()
            advapi.ControlService(service, SERVICE_CONTROL_STOP, ctypes.byref(status))
            removed = bool(advapi.DeleteService(service))
            return {"service": name, "removed": removed,
                    "state": _service_state(name)}
        finally:
            advapi.CloseServiceHandle(service)
    finally:
        advapi.CloseServiceHandle(scm)


# ---------------------------------------------------------------------------
# IOCTL client
# ---------------------------------------------------------------------------

class KernelClient:
    def __init__(self, device_path: str = DEVICE_PATH) -> None:
        self.device_path = device_path
        self._handle: Any = None
        self._kernel32 = None

    def _open(self):
        if self._handle not in (None, INVALID_HANDLE_VALUE):
            return self._handle
        if not _is_windows():
            raise KernelError("Kernel-IOCTL ist nur unter Windows verfuegbar.")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.DeviceIoControl.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32 = kernel32
        handle = kernel32.CreateFileW(
            self.device_path, GENERIC_READ | GENERIC_WRITE, 0, None,
            OPEN_EXISTING, 0, None,
        )
        if handle == INVALID_HANDLE_VALUE:
            raise KernelError(
                f"Treiber-Geraet {self.device_path} nicht erreichbar "
                f"(Err {ctypes.get_last_error()}). Zuerst 'kernel_load' ausfuehren."
            )
        self._handle = handle
        return handle

    def close(self) -> None:
        if self._handle not in (None, INVALID_HANDLE_VALUE) and self._kernel32:
            self._kernel32.CloseHandle(self._handle)
        self._handle = None

    def _call(self, command: int, *, pid: int = 0, address: int = 0,
              value: int = 0, payload: bytes = b"", output_size: int = 0) -> tuple[int, bytes]:
        if len(payload) > MAX_IO or output_size > MAX_IO:
            raise KernelError(f"IO-Groesse ueberschreitet {MAX_IO} Bytes.")
        header = HEADER.pack(MAGIC, VERSION, command, int(pid), len(payload),
                             int(address), int(value), 0, 0)
        request = header + payload
        out_buffer = ctypes.create_string_buffer(max(output_size + HEADER.size, HEADER.size))
        returned = wintypes.DWORD(0)
        handle = self._open()
        ok = self._kernel32.DeviceIoControl(
            handle, IOCTL_INFLICTION,
            request, len(request),
            out_buffer, len(out_buffer),
            ctypes.byref(returned), None,
        )
        if not ok:
            raise KernelError(f"DeviceIoControl fehlgeschlagen (Err {ctypes.get_last_error()}).")
        raw = out_buffer.raw[:returned.value]
        if len(raw) < HEADER.size:
            raise KernelError("Treiber antwortete mit unvollstaendigem Header.")
        magic, version, _cmd, _pid, size, _address, _value, status, _res = HEADER.unpack_from(raw)
        if magic != MAGIC:
            raise KernelError("Treiber-Antwort hat falsche Magic.")
        if version != VERSION:
            raise KernelError(f"Treiber-Protokoll {version} wird nicht unterstuetzt.")
        if status != 0:
            raise KernelError(f"Treiber-Status 0x{status & 0xFFFFFFFF:X}.")
        return status, raw[HEADER.size:HEADER.size + size]

    def read_memory(self, pid: int, address: int, size: int) -> bytes:
        if not 1 <= int(size) <= MAX_IO:
            raise KernelError(f"size muss 1..{MAX_IO} sein.")
        _status, data = self._call(CMD_READ, pid=pid, address=address, output_size=size)
        return data

    def write_memory(self, pid: int, address: int, data: bytes) -> int:
        if not data or len(data) > MAX_IO:
            raise KernelError(f"Schreibgroesse muss 1..{MAX_IO} Bytes sein.")
        _status, _data = self._call(CMD_WRITE, pid=pid, address=address, payload=bytes(data))
        return len(data)

    def alloc(self, pid: int, size: int, protect: int = PAGE_EXECUTE_READWRITE,
              address: int = 0) -> int:
        if not 1 <= int(size) <= MAX_IO:
            raise KernelError(f"size muss 1..{MAX_IO} sein.")
        _status, data = self._call(
            CMD_ALLOC, pid=pid, address=address, value=(int(protect) & 0xFFFFFFFF) | (int(size) << 32),
        )
        if len(data) < 8:
            raise KernelError("Treiber lieferte keine Allokationsadresse.")
        return int.from_bytes(data[:8], "little")

    def free(self, pid: int, address: int, size: int = 0) -> bool:
        self._call(CMD_FREE, pid=pid, address=address, value=int(size))
        return True

    def protect(self, pid: int, address: int, size: int, protect: int) -> bool:
        self._call(CMD_PROTECT, pid=pid, address=address,
                   value=(int(protect) & 0xFFFFFFFF) | (int(size) << 32))
        return True

    def physical_read(self, address: int, size: int) -> bytes:
        if not 1 <= int(size) <= MAX_IO:
            raise KernelError(f"size muss 1..{MAX_IO} sein.")
        _status, data = self._call(CMD_PHYSICAL_READ, address=address, output_size=size)
        return data


CLIENT = KernelClient()
