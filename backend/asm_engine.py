"""Assembler-/Disassembler-Bruecke fuer den Infliction Lab Mode.

Keystone und Capstone sind bereits Abhaengigkeiten des Backends.  Dieses
Modul kapselt beide so, dass der Lab-Mode echte x86/x64-Bytes erzeugen,
schreiben und wieder pruefen kann.  Es werden keine Prozesse beruehrt; alle
Funktionen sind reine Byte-Transformationen.

Unterstuetzte Quellsprache (Intel-Syntax):
  * normale Keystone-Instruktionen: ``mov rax, 1``, ``jmp 0x401000``
  * Labels: ``loop_start:`` und ``jmp loop_start``
  * Daten: ``.db 90 90``, ``.dw 0x1234``, ``.dd 1``, ``.dq 0x401000``
  * ``nop 8`` als Kurzform fuer acht NOP-Bytes
  * Kommentare mit ``;`` oder ``#``
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

try:  # Keystone ist optional, damit das Modul auf Importfehler sauber reagiert.
    import keystone
    from keystone import KS_ARCH_X86, KS_MODE_32, KS_MODE_64, Ks, KsError
except Exception:  # pragma: no cover - nur auf Systemen ohne Keystone
    keystone = None  # type: ignore[assignment]
    Ks = None  # type: ignore[assignment]
    KsError = Exception  # type: ignore[assignment,misc]
    KS_ARCH_X86 = KS_MODE_32 = KS_MODE_64 = 0

try:
    import capstone
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32, CS_MODE_64
except Exception:  # pragma: no cover - nur auf Systemen ohne Capstone
    capstone = None  # type: ignore[assignment]
    Cs = None  # type: ignore[assignment]
    CS_ARCH_X86 = CS_MODE_32 = CS_MODE_64 = 0


MAX_ASM_SOURCE = 16_000
MAX_ASM_BYTES = 1 * 1024 * 1024
MAX_DISASM_BYTES = 1 * 1024 * 1024


class AsmError(RuntimeError):
    """Kontrollierte Ablehnung einer Assembler-/Disassembler-Anfrage."""


@dataclass
class AssemblyResult:
    bytes: bytes
    address: int
    labels: dict[str, int]
    listing: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "address": f"0x{self.address:X}",
            "hex": self.bytes.hex(" "),
            "size": len(self.bytes),
            "labels": {name: f"0x{value:X}" for name, value in self.labels.items()},
            "listing": self.listing,
        }


def _engine(bitness: int):
    if Ks is None:
        raise AsmError("Keystone ist nicht installiert; Auto-Assembler nicht verfuegbar.")
    if bitness not in (32, 64):
        raise AsmError("bitness muss 32 oder 64 sein.")
    mode = KS_MODE_64 if bitness == 64 else KS_MODE_32
    try:
        return Ks(KS_ARCH_X86, mode)
    except Exception as exc:  # noqa: BLE001
        raise AsmError(f"Keystone konnte nicht initialisiert werden: {exc}") from exc


_LABEL = re.compile(r"^([A-Za-z_.$@][\w.$@]*)\s*:\s*(.*)$")
_DATA = re.compile(r"^\.(db|byte|dw|word|dd|dword|dq|qword)\s+(.+)$", re.IGNORECASE)
_NOP = re.compile(r"^nop\s+(0x[0-9a-f]+|\d+)$", re.IGNORECASE)
_INT = re.compile(r"^(?:0x[0-9a-f]+|\d+)$", re.IGNORECASE)


def _parse_int(token: str) -> int | None:
    token = token.strip()
    if not _INT.match(token):
        return None
    try:
        # int(token, 0) lehnt fuehrende Nullen ("010") ab; Hex auch gross-
        # geschrieben akzeptieren, weil _INT IGNORECASE verwendet (Runde 20).
        if token[:2].lower() == "0x":
            return int(token, 16)
        return int(token, 10)
    except ValueError:
        return None


def _data_bytes(kind: str, payload: str) -> bytes:
    width = {"db": 1, "byte": 1, "dw": 2, "word": 2, "dd": 4, "dword": 4,
             "dq": 8, "qword": 8}[kind.casefold()]
    out = bytearray()
    for token in re.split(r"[\s,]+", payload.strip()):
        if not token:
            continue
        token = token.strip("'\"")
        parsed = _parse_int(token)
        if parsed is not None:
            value = parsed
        elif len(token) == 1:
            value = ord(token)
        else:
            raise AsmError(f"Datenwert {token!r} ist weder Zahl noch Einzelzeichen.")
        if value < -(1 << (width * 8 - 1)) or value >= (1 << (width * 8)):
            raise AsmError(f"Datenwert {token!r} passt nicht in {width} Byte.")
        out.extend(int(value & ((1 << (width * 8)) - 1)).to_bytes(width, "little"))
    return bytes(out)


def _clean_lines(source: str) -> list[str]:
    if len(source) > MAX_ASM_SOURCE:
        raise AsmError(f"Assembler-Quelle darf maximal {MAX_ASM_SOURCE} Zeichen haben.")
    lines: list[str] = []
    for raw in source.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.split(";", 1)[0].split("#", 1)[0].rstrip()
        if line.strip():
            lines.append(line.strip())
    return lines


def _assemble_once(lines: list[str], address: int, bitness: int,
                   labels: dict[str, int]) -> tuple[bytes, dict[str, int], list[dict[str, Any]]]:
    engine = _engine(bitness)
    out = bytearray()
    resolved: dict[str, int] = {}
    listing: list[dict[str, Any]] = []
    for line in lines:
        label_match = _LABEL.match(line)
        if label_match:
            name, rest = label_match.group(1), label_match.group(2).strip()
            resolved[name] = address + len(out)
            line = rest
            if not line:
                continue
        data_match = _DATA.match(line)
        if data_match:
            chunk = _data_bytes(data_match.group(1), data_match.group(2))
            listing.append({
                "address": f"0x{address + len(out):X}", "bytes": chunk.hex(" "),
                "text": line,
            })
            out.extend(chunk)
            continue
        nop_match = _NOP.match(line)
        if nop_match:
            count = _parse_int(nop_match.group(1))
            if count is None or count < 0 or count > MAX_ASM_BYTES:
                raise AsmError("nop-Anzahl ausserhalb des erlaubten Bereichs.")
            chunk = b"\x90" * count
            listing.append({
                "address": f"0x{address + len(out):X}", "bytes": chunk.hex(" "),
                "text": f"nop {count}",
            })
            out.extend(chunk)
            continue

        # Labels in Operanden durch absolute Adressen ersetzen.  Keystone
        # kennt keine eigenen Labels; die zwei/pass-Logik berechnet sie.
        expression = line
        for name, value in {**labels, **resolved}.items():
            expression = re.sub(rf"(?<![\w.$@]){re.escape(name)}(?![\w.$@])",
                                f"0x{value:X}", expression)
        try:
            encoded, _count = engine.asm(expression, address + len(out))
        except KsError as exc:
            raise AsmError(f"Zeile {line!r}: {exc}") from exc
        chunk = bytes(encoded)
        if len(out) + len(chunk) > MAX_ASM_BYTES:
            raise AsmError(f"Assembler-Ausgabe ueberschreitet {MAX_ASM_BYTES} Bytes.")
        listing.append({
            "address": f"0x{address + len(out):X}",
            "bytes": chunk.hex(" "),
            "text": line,
        })
        out.extend(chunk)
    return bytes(out), resolved, listing


def assemble(source: str, address: int = 0, bitness: int = 64) -> AssemblyResult:
    """Assembliert Intel-Syntax zu Bytes, inklusive Labels und Daten-Direktiven."""
    address = int(address)
    if address < 0:
        raise AsmError("address muss >= 0 sein.")
    lines = _clean_lines(source)
    if not lines:
        raise AsmError("Leere Assembler-Quelle.")

    labels: dict[str, int] = {}
    last: tuple[bytes, dict[str, int], list[dict[str, Any]]] | None = None
    for _ in range(4):
        result = _assemble_once(lines, address, bitness, labels)
        labels_now = result[1]
        if labels_now == labels:
            last = result
            break
        labels = labels_now
        last = result
    assert last is not None
    if len(last[0]) == 0:
        raise AsmError("Assembler-Quelle erzeugte keine Bytes.")
    # Letzter Durchlauf mit den finalen Labels, damit Vorwaertsspruenge stimmen.
    final = _assemble_once(lines, address, bitness, labels)
    return AssemblyResult(bytes=final[0], address=address, labels=labels, listing=final[2])


def disassemble(data: bytes, address: int = 0, bitness: int = 64,
                count: int = 0) -> dict[str, Any]:
    """Capstone-Disassembly als maschinenlesbare Liste."""
    if Cs is None:
        raise AsmError("Capstone ist nicht installiert; Disassembler nicht verfuegbar.")
    payload = bytes(data)
    if not payload:
        raise AsmError("Leere Daten.")
    if len(payload) > MAX_DISASM_BYTES:
        raise AsmError(f"Disassembly ist auf {MAX_DISASM_BYTES} Bytes begrenzt.")
    if bitness not in (32, 64):
        raise AsmError("bitness muss 32 oder 64 sein.")
    md = Cs(CS_ARCH_X86, CS_MODE_64 if bitness == 64 else CS_MODE_32)
    md.detail = True
    rows: list[dict[str, Any]] = []
    for insn in md.disasm(payload, int(address)):
        rows.append({
            "address": f"0x{insn.address:X}",
            "bytes": bytes(insn.bytes).hex(" "),
            "mnemonic": insn.mnemonic,
            "op_str": insn.op_str,
            "text": f"{insn.mnemonic} {insn.op_str}".strip(),
        })
        if count and len(rows) >= count:
            break
    return {
        "address": f"0x{int(address):X}",
        "count": len(rows),
        "instructions": rows,
        "hex": payload.hex(" "),
    }


def jump_patch(source_address: int, target_address: int, instruction: str = "jmp",
               bitness: int = 64) -> dict[str, Any]:
    """Erzeugt einen moeglichst kurzen Sprung und optionales NOP-Padding.

    Der Aufrufer kann ``padding`` in der Antwort verwenden, um eine bestehende
    Instruktion gleicher Laenge zu ueberschreiben.  Es wird nichts geschrieben.
    """
    source_address = int(source_address)
    target_address = int(target_address)
    if source_address == target_address:
        raise AsmError("Sprungziel ist identisch mit der Quelladresse.")
    engine = _engine(bitness)
    candidates = [instruction]
    if instruction == "jmp":
        candidates = ["jmp"]
    try:
        short, _ = engine.asm(f"{instruction} 0x{target_address:X}", source_address)
        # Keystone waehlt selbst die kurze Form, wenn sie passt.
        chunk = bytes(short)
    except KsError as exc:
        raise AsmError(f"Sprung konnte nicht assembliert werden: {exc}") from exc
    return {
        "source": f"0x{source_address:X}",
        "target": f"0x{target_address:X}",
        "instruction": instruction,
        "hex": chunk.hex(" "),
        "size": len(chunk),
    }


def nop_padding(size: int) -> bytes:
    size = int(size)
    if size < 0 or size > MAX_ASM_BYTES:
        raise AsmError("Padding-Groesse ausserhalb des erlaubten Bereichs.")
    return b"\x90" * size


def assemble_patch(source: str, address: int, original_length: int | None = None,
                   bitness: int = 64) -> dict[str, Any]:
    """Assembliert und padded auf die Laenge der zu ersetzenden Instruktion."""
    result = assemble(source, address=address, bitness=bitness)
    payload = result.bytes
    padded = False
    if original_length is not None:
        original_length = int(original_length)
        if original_length < 1:
            raise AsmError("original_length muss >= 1 sein.")
        if len(payload) > original_length:
            raise AsmError(
                f"Assemblierter Code ({len(payload)} Bytes) ist laenger als das Original "
                f"({original_length} Bytes)."
            )
        if len(payload) < original_length:
            payload += nop_padding(original_length - len(payload))
            padded = True
    out = result.as_dict()
    out.update({"hex": payload.hex(" "), "size": len(payload), "padded": padded})
    return out
