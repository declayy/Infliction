"""Operative Scan- und Pointer-Workflows fuer Infliction.

Die read-only REA bleibt unveraendert.  Dieses Modul ergaenzt echte
CE-artige Mehrschritt-Scans (first/next), AOB-Scans, Pointerketten-Aufloesung
und einen begrenzten Referenzgraphen.  Es liest ausschliesslich ueber den
uebergebenen Reader; Schreiben/Freeze passiert nur im Lab-Mode.
"""
from __future__ import annotations

import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from runtime_analysis import (
    CHUNK_SIZE,
    MAX_SCAN_BYTES,
    MAX_TYPED_CANDIDATES,
    ProcessReader,
    RuntimeAnalysisError,
    ScanBudget,
    _module_relative,
    _value_size,
    compare_typed_snapshots,
    decode_typed,
    parse_typed_value,
    readable_regions,
    scan_pattern,
)

MAX_SCAN_SESSIONS = 16
MAX_POINTER_CHAINS = 200
MAX_POINTER_DEPTH = 5


class ScanError(RuntimeError):
    """Kontrollierte Ablehnung eines Scan-Workflows."""


@dataclass
class ScanSession:
    scan_id: str
    pid: int
    kind: str
    value_type: str = "i32"
    stride: int = 4
    addresses: dict[int, bytes] = field(default_factory=dict)
    hits: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    revision: int = 0
    label: str = ""
    # Oeffentliche Lab-Session-ID; niemals der geheime Token.
    owner: str = ""

    def summary(self) -> dict[str, Any]:
        return {
            "scan_id": self.scan_id,
            "pid": self.pid,
            "kind": self.kind,
            "value_type": self.value_type,
            "stride": self.stride,
            "candidates": len(self.addresses),
            "hits": len(self.hits),
            "revision": self.revision,
            "created_at": self.created_at,
            "label": self.label,
            "owner": self.owner,
        }


def _decode(raw: bytes, value_type: str) -> int | float | None:
    try:
        return decode_typed(raw, 0, value_type)
    except RuntimeAnalysisError:
        return None


def _direction(old: int | float, new: int | float) -> str:
    if old == new:
        return "same"
    return "up" if new > old else "down"


class ScanWorkflow:
    """Mehrschritt-Scans mit Session-Zustand (bewusst begrenzt)."""

    def __init__(self) -> None:
        self._sessions: dict[str, ScanSession] = {}

    # ------------------------------------------------------------- helpers
    def _store(self, session: ScanSession) -> ScanSession:
        self._sessions[session.scan_id] = session
        while len(self._sessions) > MAX_SCAN_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda item: item.created_at)
            self._sessions.pop(oldest.scan_id, None)
        return session

    def get(self, scan_id: str, *, owner: str = "") -> ScanSession:
        session = self._sessions.get((scan_id or "").strip())
        # Fail-closed: ohne passende Partition ist eine Scan-Session nicht
        # lesbar, auch wenn die ID bekannt ist.
        if session is None or session.owner != str(owner or ""):
            raise ScanError("Unbekannte oder abgelaufene Scan-Session.")
        return session

    def sessions(self, *, owner: str = "") -> list[dict[str, Any]]:
        return [
            session.summary() for session in
            sorted(self._sessions.values(), key=lambda item: item.created_at, reverse=True)
            if session.owner == str(owner or "")
        ]

    def drop(self, scan_id: str, *, owner: str = "") -> bool:
        session = self._sessions.get((scan_id or "").strip())
        if session is None or session.owner != str(owner or ""):
            return False
        del self._sessions[session.scan_id]
        return True

    @staticmethod
    def _modules(reader: ProcessReader, pid: int) -> list[dict[str, Any]]:
        try:
            return reader.list_modules(pid)
        except Exception:  # noqa: BLE001 - Metadaten sind optional
            return []

    def _collect_region_bytes(
        self, reader: ProcessReader, pid: int, max_bytes: int,
    ) -> dict[int, bytes]:
        """Liest alle lesbaren Regionen in Chunks; harte Byte-/Kandidatengrenze."""
        budget = ScanBudget(max_bytes=max_bytes)
        rows: dict[int, bytes] = {}
        for region in readable_regions(reader.query_regions(pid)):
            if not budget.allow(int(region["size"])):
                continue
            base = int(region["base"])
            for offset in range(0, int(region["size"]), CHUNK_SIZE):
                size = min(CHUNK_SIZE, int(region["size"]) - offset)
                try:
                    raw = reader.read(pid, base + offset, size)
                except RuntimeAnalysisError:
                    continue
                if raw:
                    rows[base + offset] = raw
        return rows

    # -------------------------------------------------------------- scans
    def first_scan(
        self, reader: ProcessReader, pid: int, *,
        value_type: str = "i32", mode: str = "exact",
        value: str | int | float | None = None,
        stride: int = 4, max_bytes: int = 8 * 1024 * 1024,
        limit: int = 100, label: str = "", owner: str = "",
    ) -> dict[str, Any]:
        if not str(owner or "").strip():
            raise ScanError("Scan-Session erfordert eine Owner-Partition.")
        key = value_type.casefold()
        wanted = mode.casefold()
        if wanted not in {"exact", "unknown", "changed", "unchanged", "increased", "decreased"}:
            raise ScanError("mode muss exact, unknown, changed, unchanged, increased oder decreased sein.")
        width = _value_size(key)
        step = max(width, int(stride))
        expected = parse_typed_value(key, value) if wanted == "exact" else None

        first: dict[int, bytes] = {}
        budget = ScanBudget(max_bytes=max_bytes)
        for region in readable_regions(reader.query_regions(pid)):
            if len(first) >= MAX_TYPED_CANDIDATES or not budget.allow(int(region["size"])):
                continue
            base = int(region["base"])
            for offset in range(0, int(region["size"]), CHUNK_SIZE):
                size = min(CHUNK_SIZE, int(region["size"]) - offset)
                try:
                    raw = reader.read(pid, base + offset, size)
                except RuntimeAnalysisError:
                    continue
                for index in range(0, len(raw) - width + 1, step):
                    address = base + offset + index
                    probe = raw[index:index + width]
                    if wanted == "exact":
                        try:
                            if decode_typed(probe, 0, key) != expected:
                                continue
                        except RuntimeAnalysisError:
                            continue
                    first[address] = probe
                    if len(first) >= MAX_TYPED_CANDIDATES:
                        break
                if len(first) >= MAX_TYPED_CANDIDATES:
                    break

        addresses = first
        if wanted not in {"exact", "unknown"}:
            time.sleep(0.05)
            second: dict[int, bytes] = {}
            for address in first:
                try:
                    second[address] = reader.read(pid, address, width)
                except RuntimeAnalysisError:
                    continue
            compared = compare_typed_snapshots(first, second, key, wanted)
            keep = {int(row["address"], 16): second[int(row["address"], 16)] for row in compared}
            addresses = keep

        modules = self._modules(reader, pid)
        hits: list[dict[str, Any]] = []
        for address, raw in sorted(addresses.items())[:max(1, min(int(limit), 500))]:
            decoded = _decode(raw, key)
            binding, is_module = _module_relative(address, modules)
            hits.append({
                "address": f"0x{address:X}",
                "value": decoded,
                "type": key,
                "width": width,
                "binding": binding,
                "module_bound": is_module,
            })
        session = ScanSession(
            scan_id=uuid.uuid4().hex[:12], pid=int(pid), kind="typed",
            value_type=key, stride=step, addresses=dict(addresses),
            hits=hits, label=label[:120], owner=str(owner),
        )
        self._store(session)
        return {
            "scan_id": session.scan_id,
            "pid": session.pid,
            "mode": wanted,
            "value_type": key,
            "candidates": len(addresses),
            "hits": hits,
            "bytes_scanned": budget.scanned,
            "truncated": len(addresses) >= MAX_TYPED_CANDIDATES,
            "limit": max(1, min(int(limit), 500)),
        }

    def next_scan(
        self, reader: ProcessReader, scan_id: str, *,
        mode: str = "changed", value: str | int | float | None = None,
        limit: int = 100, owner: str = "",
    ) -> dict[str, Any]:
        session = self.get(scan_id, owner=owner)
        if session.kind != "typed":
            raise ScanError("next_scan gilt nur fuer typisierte Scans.")
        wanted = mode.casefold()
        if wanted not in {"exact", "changed", "unchanged", "increased", "decreased", "unknown"}:
            raise ScanError("Ungueltiger next_scan-Modus.")
        key = session.value_type
        width = _value_size(key)
        expected = parse_typed_value(key, value) if wanted == "exact" else None
        modules = self._modules(reader, session.pid)

        kept: dict[int, bytes] = {}
        hits: list[dict[str, Any]] = []
        for address, previous in session.addresses.items():
            try:
                current = reader.read(session.pid, address, width)
            except RuntimeAnalysisError:
                continue
            old_value = _decode(previous, key)
            new_value = _decode(current, key)
            if old_value is None or new_value is None:
                continue
            direction = _direction(old_value, new_value)
            keep = {
                "unknown": True,
                "changed": direction != "same",
                "unchanged": direction == "same",
                "increased": direction == "up",
                "decreased": direction == "down",
                "exact": new_value == expected,
            }[wanted]
            if not keep:
                continue
            kept[address] = current
            if len(hits) < max(1, min(int(limit), 500)):
                binding, is_module = _module_relative(address, modules)
                hits.append({
                    "address": f"0x{address:X}", "before": old_value, "after": new_value,
                    "direction": direction, "type": key, "binding": binding,
                    "module_bound": is_module,
                })
        session.addresses = kept
        session.hits = hits
        session.revision += 1
        return {
            "scan_id": session.scan_id,
            "pid": session.pid,
            "mode": wanted,
            "remaining": len(kept),
            "hits": hits,
            "revision": session.revision,
        }

    def aob_scan(
        self, reader: ProcessReader, pid: int, pattern: str, *,
        limit: int = 50, max_bytes: int = MAX_SCAN_BYTES, owner: str = "",
    ) -> dict[str, Any]:
        if not str(owner or "").strip():
            raise ScanError("Scan-Session erfordert eine Owner-Partition.")
        result = scan_pattern(reader, pid, pattern, limit=limit, max_bytes=max_bytes)
        modules = self._modules(reader, pid)
        for hit in result.get("hits", []):
            binding, is_module = _module_relative(int(hit["address"], 16), modules)
            hit["binding"] = binding
            hit["module_bound"] = is_module
        session = ScanSession(
            scan_id=uuid.uuid4().hex[:12], pid=int(pid), kind="aob",
            hits=result.get("hits", []),
            addresses={int(hit["address"], 16): b"" for hit in result.get("hits", [])},
            owner=str(owner),
        )
        self._store(session)
        result["scan_id"] = session.scan_id
        return result

    # ------------------------------------------------------------ pointer
    def _references_to(
        self, reader: ProcessReader, pid: int, targets: set[int],
        *, max_bytes: int, limit: int,
    ) -> list[tuple[int, int]]:
        width = 8 if struct.calcsize("P") == 8 else 4
        budget = ScanBudget(max_bytes=max_bytes)
        rows: list[tuple[int, int]] = []
        for region in readable_regions(reader.query_regions(pid)):
            if len(rows) >= limit or not budget.allow(int(region["size"])):
                continue
            base = int(region["base"])
            for offset in range(0, int(region["size"]), CHUNK_SIZE):
                size = min(CHUNK_SIZE, int(region["size"]) - offset)
                try:
                    raw = reader.read(pid, base + offset, size)
                except RuntimeAnalysisError:
                    continue
                for index in range(0, len(raw) - width + 1, 4):
                    candidate = int.from_bytes(raw[index:index + width], "little")
                    if candidate in targets:
                        rows.append((base + offset + index, candidate))
                        if len(rows) >= limit:
                            break
                if len(rows) >= limit:
                    break
        return rows

    def pointer_map(
        self, reader: ProcessReader, pid: int, target: int, *,
        depth: int = 3, max_bytes: int = 8 * 1024 * 1024,
        limit: int = 80, owner: str = "",
    ) -> dict[str, Any]:
        """Begrenzter Referenzgraph: wer zeigt auf das Ziel, wer auf diesen Zeiger..."""
        if not str(owner or "").strip():
            raise ScanError("Scan-Session erfordert eine Owner-Partition.")
        depth = max(0, min(int(depth), MAX_POINTER_DEPTH))
        limit = max(1, min(int(limit), MAX_POINTER_CHAINS))
        modules = self._modules(reader, pid)
        frontier = {int(target)}
        edges: dict[int, int | None] = {int(target): None}
        levels: list[list[tuple[int, int]]] = []
        for _ in range(depth):
            refs = self._references_to(reader, pid, frontier, max_bytes=max_bytes, limit=limit)
            if not refs:
                break
            levels.append(refs)
            next_frontier: set[int] = set()
            for source, destination in refs:
                edges.setdefault(source, destination)
                next_frontier.add(source)
            frontier = next_frontier

        chains: list[dict[str, Any]] = []
        chain_seen: set[int] = set()
        for level_index in range(len(levels) - 1, -1, -1):
            for source, _destination in levels[level_index]:
                if source in chain_seen:
                    continue
                chain_seen.add(source)
                binding, is_module = _module_relative(source, modules)
                hops: list[str] = [f"0x{source:X}"]
                cursor = source
                seen: set[int] = set()
                while cursor in edges and edges[cursor] is not None and cursor not in seen:
                    seen.add(cursor)
                    nxt = edges[cursor]
                    hops.append(f"0x{nxt:X}")
                    cursor = int(nxt)
                chains.append({
                    "root": f"0x{source:X}",
                    "root_binding": binding,
                    "module_bound": is_module,
                    "depth": len(hops) - 1,
                    "hops": hops,
                    "target": f"0x{int(target):X}",
                })
                if len(chains) >= limit:
                    break
            if len(chains) >= limit:
                break
        session = ScanSession(
            scan_id=uuid.uuid4().hex[:12], pid=int(pid), kind="pointer",
            addresses={int(chain["root"], 16): b"" for chain in chains},
            hits=chains, label=f"pointer->0x{int(target):X}", owner=str(owner),
        )
        self._store(session)
        return {
            "scan_id": session.scan_id,
            "pid": int(pid),
            "target": f"0x{int(target):X}",
            "depth": depth,
            "levels": [len(level) for level in levels],
            "chains": chains,
            "truncated": len(chains) >= limit,
        }

    def resolve_chain(
        self, reader: ProcessReader, pid: int, base: int,
        offsets: list[int], *, module: str = "", width: int = 0,
        read_final: bool = True,
    ) -> dict[str, Any]:
        """Loest ``[[module+]base] -> +off1 -> +off2 ...`` auf."""
        modules = self._modules(reader, pid)
        start = int(base)
        resolved_base = start
        if module:
            wanted = module.casefold()
            found = next((item for item in modules
                          if str(item.get("name", "")).casefold() == wanted), None)
            if found is None:
                raise ScanError(f"Modul {module!r} ist nicht geladen.")
            resolved_base = int(found["base"]) + start
        if width not in (0, 4, 8):
            raise ScanError("width muss 0 (auto), 4 oder 8 sein.")
        pointer_width = width or (8 if struct.calcsize("P") == 8 else 4)
        cursor = resolved_base
        steps: list[dict[str, Any]] = []
        for index, offset in enumerate([int(item) for item in offsets] or [0]):
            read_at = cursor
            try:
                raw = reader.read(pid, cursor, pointer_width)
            except RuntimeAnalysisError as exc:
                raise ScanError(f"Kette bei Schritt {index} (0x{cursor:X}) nicht lesbar: {exc}") from exc
            pointer = int.from_bytes(raw, "little")
            cursor = pointer + int(offset)
            binding, is_module = _module_relative(cursor, modules)
            steps.append({
                "step": index,
                "read_at": f"0x{read_at:X}",
                "pointer": f"0x{pointer:X}",
                "offset": offset,
                "address": f"0x{cursor:X}",
                "binding": binding,
                "module_bound": is_module,
            })
        final_hex = ""
        final_value: int | float | None = None
        if read_final:
            try:
                raw_final = reader.read(pid, cursor, 8)
                final_hex = raw_final.hex(" ")
                final_value = int.from_bytes(raw_final[:4], "little")
            except RuntimeAnalysisError:
                final_hex = ""
        binding, is_module = _module_relative(cursor, modules)
        return {
            "pid": int(pid),
            "base": f"0x{resolved_base:X}",
            "module": module,
            "offsets": offsets,
            "final_address": f"0x{cursor:X}",
            "final_binding": binding,
            "module_bound": is_module,
            "final_bytes": final_hex,
            "final_i32": final_value,
            "steps": steps,
        }

    # ------------------------------------------------------------ snapshot
    def snapshot(self, scan_id: str, *, owner: str = "") -> dict[str, Any]:
        session = self.get(scan_id, owner=owner)
        return {
            "schema": "infliction.scan.session",
            "version": 1,
            "summary": session.summary(),
            "hits": session.hits[:500],
            "addresses": [f"0x{address:X}" for address in sorted(session.addresses)[:500]],
        }
