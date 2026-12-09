"""Read-only Gegenstücke zur Offensiv-Forschung.

Dieses Modul liefert echte, lokal ausfuehrbare Faehigkeiten fuer die
Defense-/Detection-Seite:

  * `kernel_modules()`       - geladene Treiber/kernelnahe Module ueber
                               NtQuerySystemInformation (SystemModuleInformation,
                               Klasse 11). Kein Treiber wird geladen, kein Ring-0
                               Code ausgefuehrt, kein Kernel-Speicher geschrieben.
  * `hid_inventory()`        - Raw-Input-Geraete ueber GetRawInputDeviceList/
                               GetRawInputDeviceInfo (nur Enumeration, keine
                               Emulation, keine SendInput-Injektion).
  * `telemetry_checks()`     - strukturierte Detection-/Telemetrie-Kategorien aus
                               der quellengestuetzten Wissensbasis.

Alle Funktionen sind read-only und liefern JSON-faehige Strukturen.
"""
from __future__ import annotations

import ctypes
import json
from ctypes import wintypes
from typing import Any

from evidence_envelope import EvidenceEnvelope, format_envelope

SYSTEM_MODULE_INFORMATION = 11
RIDI_DEVICENAME = 0x20000007
MAX_MODULES = 4096
MAX_DEVICES = 256
MAX_NAME = 512


class SYSTEM_MODULE(ctypes.Structure):
    _fields_ = [
        ("reserved1", ctypes.c_ulong * 2),
        ("base", ctypes.c_void_p),
        ("size", ctypes.c_ulong),
        ("flags", ctypes.c_ulong),
        ("index", ctypes.c_ushort),
        ("unknown", ctypes.c_ushort),
        ("load_count", ctypes.c_ushort),
        ("module_name_offset", ctypes.c_ushort),
        ("image_name", ctypes.c_char * 256),
    ]


class RAWINPUTDEVICELIST(ctypes.Structure):
    _fields_ = [("handle", wintypes.HANDLE), ("type", wintypes.DWORD)]


DEVICE_TYPES = {0: "keyboard", 1: "mouse", 2: "other"}

TELEMETRY_CHECKS = (
    ("file-integrity", "Datei-Integritaet und Signaturpruefung",
     "windows_knowledge_search('Anti-Cheat Integritaetspruefung Datei Signatur')"),
    ("etw", "ETW/WPR als Prozess- und Treiber-Telemetrie",
     "windows_knowledge_search('ETW WPR Eventlogs Telemetrie')"),
    ("replay-analysis", "Replay-/Verhaltensanalyse nach Traechheit",
     "windows_knowledge_search('Replay-Analyse Anti-Cheat Erkennung')"),
    ("memory-scan", "Read-only Speicher-Scans als Erkennungsquelle",
     "windows_knowledge_search('Anti-Cheat SpeicherScan Erkennung')"),
    ("driver-integrity", "Treiberliste und Signaturstatus",
     "defensive_research(action='kernel_modules')"),
    ("peripheral-baseline", "HID-Inventar als Baseline",
     "defensive_research(action='hid_inventory')"),
)


class DefensiveError(RuntimeError):
    """Kontrollierte Ablehnung einer Defensive-Aktion."""


class WinApi:
    """Austauschbare API-Schicht; Tests koennen Mock-APIs einsetzen."""

    @staticmethod
    def kernel_modules() -> list[dict[str, Any]]:
        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        # Ohne explizites restype liefert ctypes einen *signed* int: der
        # NTSTATUS 0xC0000004 wird zu einer negativen Zahl und der Vergleich
        # unten trifft nie zu (Runde 23).
        ntdll.NtQuerySystemInformation.restype = wintypes.ULONG
        size = wintypes.ULONG(ctypes.sizeof(SYSTEM_MODULE) * 64)
        # ntdll vergroessert `size` bei STATUS_INFO_LENGTH_MISMATCH; eine
        # Obergrenze verhindert eine Endlosschleife bei widerspenstiger API.
        for _attempt in range(16):
            buffer = ctypes.create_string_buffer(size.value)
            status = ntdll.NtQuerySystemInformation(
                SYSTEM_MODULE_INFORMATION, buffer, size, ctypes.byref(size),
            ) & 0xFFFFFFFF
            # 0xC0000004 == STATUS_INFO_LENGTH_MISMATCH
            if status == 0xC0000004:
                continue
            if status != 0:
                raise DefensiveError(
                    f"NtQuerySystemInformation fehlgeschlagen (NTSTATUS 0x{status & 0xFFFFFFFF:08X})"
                )
            break
        else:
            raise DefensiveError(
                "NtQuerySystemInformation lieferte nach 16 Versuchen weiterhin "
                "STATUS_INFO_LENGTH_MISMATCH."
            )
        count = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ulong))[0]
        if count > MAX_MODULES:
            raise DefensiveError(f"Zu viele Kernel-Module ({count} > {MAX_MODULES}).")
        entries = ctypes.cast(
            ctypes.byref(buffer, ctypes.sizeof(ctypes.c_ulong)),
            ctypes.POINTER(SYSTEM_MODULE),
        )
        rows: list[dict[str, Any]] = []
        for index in range(count):
            item = entries[index]
            name_bytes = bytes(item.image_name).split(b"\x00", 1)[0]
            offset = item.module_name_offset
            name = name_bytes[offset:].decode("utf-8", "replace") if offset < len(name_bytes) \
                else name_bytes.decode("utf-8", "replace")
            rows.append({
                "index": item.index,
                "name": name or "<unbekannt>",
                "base": hex(item.base or 0),
                "size": item.size,
                "load_count": item.load_count,
            })
        return rows

    @staticmethod
    def hid_devices() -> list[dict[str, Any]]:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        count = wintypes.UINT(0)
        if not user32.GetRawInputDeviceList(None, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST)):
            raise DefensiveError("GetRawInputDeviceList (Zaehlen) fehlgeschlagen.")
        if count.value > MAX_DEVICES:
            raise DefensiveError(f"Zu viele HID-Geraete ({count.value} > {MAX_DEVICES}).")
        if count.value == 0:
            return []
        devices = (RAWINPUTDEVICELIST * count.value)()
        written = user32.GetRawInputDeviceList(
            devices, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST)
        )
        if written == (wintypes.UINT(-1)).value:
            raise DefensiveError("GetRawInputDeviceList (Auflisten) fehlgeschlagen.")
        rows: list[dict[str, Any]] = []
        for device in devices:
            size = wintypes.UINT(0)
            user32.GetRawInputDeviceInfoW(device.handle, RIDI_DEVICENAME, None, ctypes.byref(size))
            name = ""
            if size.value:
                name_buffer = ctypes.create_unicode_buffer(size.value)
                user32.GetRawInputDeviceInfoW(
                    device.handle, RIDI_DEVICENAME, name_buffer, ctypes.byref(size)
                )
                name = name_buffer.value
            rows.append({
                "handle": hex(int(device.handle or 0)),
                "type": DEVICE_TYPES.get(int(device.type), "other"),
                "name": name[:MAX_NAME],
            })
        return rows


class DefensiveResearch:
    def __init__(self, api: type[WinApi] | None = None) -> None:
        self._api = api or WinApi

    def kernel_modules(self) -> str:
        rows = self._api.kernel_modules()
        envelope = EvidenceEnvelope()
        envelope.add(f"{len(rows)} geladene Kernel-Module sichtbar", "observation", "low")
        envelope.limitations.append(
            "NtQuerySystemInformation liefert eine Momentaufnahme; Treiber koennen zwischen Aufrufen wechseln."
        )
        return (
            f"Kernel-Module (read-only, kein Treiber geladen): {len(rows)}\n"
            + "\n".join(
                f"  {row['name']} @0x{row['base'].removeprefix('0x')} "
                f"{row['size']:,} B LoadCount={row['load_count']}"
                for row in rows[:200]
            )
            + "\n" + format_envelope(envelope)
        )

    def hid_inventory(self) -> str:
        rows = self._api.hid_devices()
        envelope = EvidenceEnvelope()
        envelope.add(f"{len(rows)} Raw-Input-Geraete enumeriert", "observation", "low")
        envelope.limitations.append(
            "Nur Enumeration: keine Emulation, keine SendInput-Injektion, keine Treiberinstallation."
        )
        return (
            f"HID-Inventar (read-only): {len(rows)} Geraete\n"
            + "\n".join(f"  {row['type']}: {row['name']}" for row in rows)
            + "\n" + format_envelope(envelope)
        )

    def telemetry(self) -> str:
        envelope = EvidenceEnvelope()
        lines = ["Detection-/Telemetrie-Checks (read-only, aus der Wissensbasis):"]
        for key, title, followup in TELEMETRY_CHECKS:
            lines.append(f"  - {key}: {title} -> {followup}")
            envelope.add(title, "kb", "low")
        lines.append(format_envelope(envelope))
        return "\n".join(lines)

    def run(self, action: str) -> str:
        action = (action or "").strip().casefold().replace("-", "_")
        if action in ("kernel_modules", "kernel", "drivers"):
            return self.kernel_modules()
        if action in ("hid_inventory", "hid", "devices"):
            return self.hid_inventory()
        if action in ("telemetry", "detection", "defense"):
            return self.telemetry()
        raise DefensiveError(
            "Unbekannte Defensive-Aktion. Erlaubt: kernel_modules, hid_inventory, telemetry."
        )


DEFENSIVE = DefensiveResearch()
