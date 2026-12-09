from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any

MAX_BINARY_SIZE = 128 * 1024 * 1024
MAX_STRING_SCAN = 16 * 1024 * 1024
MAX_STRINGS = 40


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def _file_kind(data: bytes) -> str:
    if data.startswith(b"MZ"):
        return "Windows PE/COFF candidate"
    if data.startswith(b"\x7fELF"):
        return "ELF"
    if data.startswith((b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")):
        return "Mach-O/Fat Mach-O"
    if data.startswith(b"PK\x03\x04"):
        return "ZIP container"
    if data.startswith(b"%PDF-"):
        return "PDF"
    if data.startswith(b"SQLite format 3\x00"):
        return "SQLite database"
    if data.startswith(b"\x1f\x8b"):
        return "GZIP"
    return "Unknown binary/data"


def _strings(data: bytes) -> list[str]:
    sample = data[:MAX_STRING_SCAN]
    found = re.findall(rb"[ -~]{5,}", sample)
    found += [match.decode("utf-16le", errors="ignore") for match in
              re.findall(rb"(?:[\x20-\x7e]\x00){5,}", sample)]
    clean = []
    seen = set()
    for value in found:
        text = value.decode("ascii", errors="replace") if isinstance(value, bytes) else value
        text = " ".join(text.split())[:180]
        if text and text not in seen:
            seen.add(text)
            clean.append(text)
            if len(clean) >= MAX_STRINGS:
                break
    return clean


def analyze_binary_file(path: str | Path) -> str:
    source = Path(path)
    if not source.is_file():
        raise ValueError("Datei nicht gefunden.")
    size = source.stat().st_size
    if size <= 0 or size > MAX_BINARY_SIZE:
        raise ValueError("Nur Dateien von 1 Byte bis 128 MiB werden analysiert.")
    with source.open("rb") as handle:
        data = handle.read(MAX_BINARY_SIZE + 1)
    if len(data) != size:
        raise ValueError("Datei hat sich waehrend der Analyse geaendert.")
    digest = hashlib.sha256(data).hexdigest()
    lines = [
        f"Datei: {source.name}", f"Groesse: {size} Bytes", f"SHA-256: {digest}",
        f"Format-Signatur: {_file_kind(data)}",
    ]
    if data.startswith(b"MZ"):
        try:
            import pefile
            pe = pefile.PE(data=data, fast_load=False)
            machine = pe.FILE_HEADER.Machine
            machines = {0x14c: "x86", 0x8664: "x64", 0x1c0: "ARM", 0xaa64: "ARM64"}
            optional = pe.OPTIONAL_HEADER
            lines.extend([
                f"PE-Architektur: {machines.get(machine, hex(machine))}",
                f"PE-Timestamp: {pe.FILE_HEADER.TimeDateStamp}",
                f"EntryPoint RVA: 0x{optional.AddressOfEntryPoint:x}",
                f"ImageBase: 0x{optional.ImageBase:x}",
                f"Subsystem: {optional.Subsystem}",
            ])
            security = pe.OPTIONAL_HEADER.DATA_DIRECTORY[4]
            lines.append(f"Zertifikatstabelle vorhanden: {'ja' if security.VirtualAddress and security.Size else 'nein'} (keine Signaturvalidierung)")
            clr = pe.OPTIONAL_HEADER.DATA_DIRECTORY[14]
            lines.append(
                "CLR/.NET-Verzeichnis vorhanden: "
                + ("ja" if clr.VirtualAddress and clr.Size else "nein")
                + " (COM Descriptor Directory; kein Laufzeit-/Signaturbeweis)"
            )
            sections = list(pe.sections)
            section_page = sections[:24]
            lines.append(
                f"PE-Sections: {len(sections)} gesamt; angezeigt: {len(section_page)}."
            )
            if len(section_page) < len(sections):
                lines.append(
                    "Weitere Sections mit reverse_toolkit(action='lief_pefile', "
                    "section_offset=24) abrufen; sections_next_offset verwenden, "
                    "bis sections_more=false."
                )
            entry_rva = optional.AddressOfEntryPoint
            entry_in_section = any(
                section.VirtualAddress <= entry_rva
                < section.VirtualAddress + max(
                    section.Misc_VirtualSize, section.SizeOfRawData,
                )
                for section in sections
            )
            raw_ends = [
                section.PointerToRawData + section.SizeOfRawData
                for section in sections if section.SizeOfRawData
            ]
            max_raw_end = max(raw_ends, default=0)
            indicators: list[str] = []
            for section in section_page:
                name = _text(section.Name).strip("\x00").strip()
                characteristics = section.Characteristics
                readable = bool(characteristics & 0x40000000)
                writable = bool(characteristics & 0x80000000)
                executable = bool(characteristics & 0x20000000)
                flags = (
                    ("R" if readable else "-")
                    + ("W" if writable else "-")
                    + ("X" if executable else "-")
                )
                entropy = section.get_entropy()
                lines.append(
                    f"Section {name or '?'}: RVA=0x{section.VirtualAddress:x}, "
                    f"virtual={section.Misc_VirtualSize}, raw={section.SizeOfRawData}, "
                    f"entropy={entropy:.2f}, flags={flags}"
                )
                if writable and executable:
                    indicators.append(
                        f"Section {name or '?'} ist schreibbar und ausfuehrbar (W+X)."
                    )
                if entropy >= 7.2 and section.SizeOfRawData > 0:
                    indicators.append(
                        f"Section {name or '?'} hat sehr hohe Entropie "
                        f"({entropy:.2f}) - moeglicherweise gepackt/verschluesselt."
                    )
            if not entry_in_section:
                indicators.append("EntryPoint liegt in keiner gelisteten Section.")
            if max_raw_end and size > max_raw_end:
                indicators.append(
                    f"Overlay/Anhang nach den Sections: {size - max_raw_end} Bytes."
                )
            lines.append("Auffaellige Indikatoren (defensiv, keine Bewertung):")
            if indicators:
                lines.extend(f"- {item}" for item in indicators)
            else:
                lines.append("- keine erkannt")
            all_import_entries = list(getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) or [])
            import_page = all_import_entries[:40]
            lines.append(
                f"Importbibliotheken: {len(all_import_entries)} gesamt; "
                f"angezeigt: {len(import_page)}; maximal 12 Funktionsnamen je Bibliothek."
            )
            if len(import_page) < len(all_import_entries):
                lines.append(
                    "Weitere Importbibliotheken mit reverse_toolkit(action='lief_pefile', "
                    "import_offset=40) abrufen; imports_next_offset verwenden, "
                    "bis imports_more=false."
                )
            imports = []
            for entry in import_page:
                functions = [_text(item.name) for item in entry.imports[:12]]
                imports.append(f"{_text(entry.dll)}: " + ", ".join(functions))
            if imports:
                lines.append("Imports: " + " | ".join(imports))
        except Exception as error:
            lines.append(f"PE-Parsing fehlgeschlagen: {type(error).__name__}: {error}")
    strings = _strings(data)
    if strings:
        lines.append("Begrenzte Strings-Stichprobe:")
        lines.extend(f"- {value}" for value in strings)
    lines.append("Statische Triage, kein Schadsoftware-Verdict. Datei wurde nicht ausgefuehrt; Strings/Sections/Imports sind Indikatoren und koennen irrefuehren.")
    report = "\n".join(lines)
    if len(report) > 8500:
        marker = "\n...[Bericht gekürzt; vollständige Sections/Imports mit reverse_toolkit paginieren.]"
        cut_at = 8500 - len(marker)
        newline = report.rfind("\n", 0, cut_at)
        report = report[:newline if newline >= 0 else cut_at] + marker
    return report


def analyze_binary(ws, path: str) -> str:
    # Lese-Analyse darf auch freigegebene externe Ordner umfassen; die
    # Sandbox-Pruefung (inkl. Symlink-Schutz) steckt in resolve().
    target = ws.resolve(path, allow_external=True)
    if not target.is_file():
        raise ValueError(f"Keine Datei: {target}")
    return analyze_binary_file(target)
