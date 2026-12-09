"""Regressions for the explicit Lab-mode hardening.

The tests stay entirely in fixtures: no real process, driver, HID device or
kernel service is touched.  They verify that the opt-in gates, audit trail,
partitioning and expression sandbox cannot be bypassed through the regular
assistant/Lab API.
"""
import hashlib
import json
import struct
import sys
import time
import types
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lab_mode
import kernel_bridge
from investigation_store import InvestigationStore
from lab_mode import LabError, LabMode
from lua_bridge import LuaBridge, LuaBridgeError
from scan_workflows import ScanWorkflow
from tools import Workspace, full_tree, lab_control_tool, tree
from windows_knowledge import ENTRIES, SCOPE_NOTE, search_windows_knowledge


class FakeApi:
    """Minimal process memory fixture in place of WinApi."""

    def __init__(self) -> None:
        self.memory = {0x5000: bytes.fromhex("90 90 90 90")}
        self.reads: list[tuple[int, int]] = []
        self.writes: list[tuple[int, bytes]] = []

    def open_process(self, pid: int, access: int) -> int:
        return 1

    def close_handle(self, handle: int) -> None:
        return None

    def read(self, handle: int, address: int, size: int) -> bytes:
        self.reads.append((address, size))
        return self.memory.get(address, b"\x00" * size)[:size]

    def write(self, handle: int, address: int, data: bytes) -> int:
        payload = bytes(data)
        self.writes.append((address, payload))
        self.memory[address] = payload
        return len(payload)

    def protect(self, handle: int, address: int, size: int, new_protect: int) -> int:
        return 0x04


def make_lab(tmp_path: Path, *, store: InvestigationStore | None = None,
             api: FakeApi | None = None) -> LabMode:
    return LabMode(api=api or FakeApi(), store=store,
                   audit_path=tmp_path / "audit.jsonl")


class FakeKernelClient:
    def __init__(self) -> None:
        self.memory = {0x8000: b"\x01\x02\x03\x04"}
        self.reads: list[tuple[int, int, int]] = []
        self.writes: list[tuple[int, bytes]] = []

    def read_memory(self, pid: int, address: int, size: int) -> bytes:
        self.reads.append((pid, address, size))
        return self.memory.get(address, b"\x00" * size)[:size]

    def write_memory(self, pid: int, address: int, data: bytes) -> int:
        self.writes.append((address, bytes(data)))
        self.memory[address] = bytes(data)
        return len(data)

    def alloc(self, pid: int, size: int, protect: int) -> int:
        return 0x9000

    def physical_read(self, address: int, size: int) -> bytes:
        return b"\xaa" * size


def fake_kernel_module(tmp_path: Path) -> tuple[types.SimpleNamespace, FakeKernelClient]:
    client = FakeKernelClient()
    trusted = tmp_path / "driver" / "InflictionKernel.sys"
    loaded: list[str] = []

    def validate_driver_path(path=None) -> Path:
        if str(path) == "evil.sys":
            raise kernel_bridge.KernelError("fremder Treiber abgelehnt")
        return trusted

    def load_driver(path) -> dict:
        loaded.append(str(path))
        return {"service": "InflictionKernel", "state": "running", "driver": str(path)}

    def unload_driver() -> dict:
        return {"service": "InflictionKernel", "removed": True, "state": "absent"}

    def dbvm_status() -> dict:
        return {
            "dbvm_detected": False,
            "kernel_driver_service": "running",
            "kernel_driver_running": True,
        }

    module = types.SimpleNamespace(
        KernelError=kernel_bridge.KernelError,
        CLIENT=client,
        validate_driver_path=validate_driver_path,
        load_driver=load_driver,
        unload_driver=unload_driver,
        dbvm_status=dbvm_status,
        loaded=loaded,
    )
    return module, client


class FakeReader:
    def query_regions(self, pid: int) -> list[dict]:
        return [{
            "base": 0x1000, "size": 8, "state": 0x1000,
            "protect": 0x04, "type": 0x01000000,
        }]

    def read(self, pid: int, address: int, size: int) -> bytes:
        data = struct.pack("<ii", 7, 9)
        offset = address - 0x1000
        return data[offset:offset + size].ljust(size, b"\x00")

    def list_modules(self, pid: int) -> list[dict]:
        return []


def flatten(rows: list[dict]) -> list[str]:
    out: list[str] = []
    for row in rows:
        out.append(row["path"])
        out.extend(flatten(row.get("children", [])))
    return out


def test_lua_eval_rejects_python_and_ast_escapes(tmp_path: Path) -> None:
    lab = make_lab(tmp_path)
    session = lab.open_session(4242, origin="fixture")

    escapes = [
        'python.eval("40+2")',
        'eval("40+2")',
        'exec("x=1")',
        "().__class__.__mro__",
        "read(0x5000, 4).__class__",
        "read(0x5000, 4, 5)",
        "[x for x in (1, 2)]",
        "lambda: 1",
        "10**20",
        'f"{1}"',
        '"' + "a" * 5000 + '"',
    ]
    for source in escapes:
        with pytest.raises(LabError):
            lab.lua_eval(session.token, source)

    assert lab.lua_eval(session.token, "read(0x5000, 4)")["result"] == "90909090"
    assert lab.lua_eval(session.token, "return 6 * 7")["result"] == "42"


def test_lua_bridge_disables_python_eval(tmp_path: Path) -> None:
    bridge = LuaBridge()
    with pytest.raises(LuaBridgeError):
        bridge.run('return python.eval("40+2")')
    with pytest.raises(LuaBridgeError):
        bridge.run("return python.builtins")
    assert bridge.run("return 40 + 2")["result"] == 42


def test_kernel_mutations_are_audited_and_driver_paths_are_restricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, client = fake_kernel_module(tmp_path)
    monkeypatch.setitem(sys.modules, "kernel_bridge", module)
    lab = make_lab(tmp_path)
    session = lab.open_session(4242, "target.exe", allow_kernel=True, origin="fixture")

    lab.kernel_write(session.token, 0x8000, b"\xde\xad\xbe\xef")
    record = session.mutations[-1]
    assert record["kind"] == "kernel_write"
    assert record["before_sha256"] == hashlib.sha256(b"\x01\x02\x03\x04").hexdigest()
    assert record["after_sha256"] == hashlib.sha256(b"\xde\xad\xbe\xef").hexdigest()
    assert record["session_id"] == session.session_id
    assert "at" in record

    lab.kernel_load(session.token, "trusted.sys")
    assert module.loaded == [str(tmp_path / "driver" / "InflictionKernel.sys")]
    lab.kernel_unload(session.token)

    with pytest.raises(LabError, match="abgelehnt"):
        lab.kernel_load(session.token, "evil.sys")
    assert len(module.loaded) == 1

    kinds = {row["kind"] for row in session.mutations}
    assert {"kernel_write", "kernel_load", "kernel_unload"} <= kinds
    rejected = [row for row in session.mutations if row["kind"] == "kernel_load"
                and row["result"].get("rejected")]
    assert len(rejected) == 1

    audit_text = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert session.token not in audit_text
    rows = [json.loads(line) for line in audit_text.splitlines()]
    write_row = next(row for row in rows if row.get("kind") == "kernel_write")
    assert write_row["before_sha256"] == hashlib.sha256(b"\x01\x02\x03\x04").hexdigest()
    assert write_row["after_sha256"] == hashlib.sha256(b"\xde\xad\xbe\xef").hexdigest()
    assert all(row.get("session_id") == session.session_id for row in rows)
    assert all(isinstance(row.get("seq"), int) for row in rows)
    assert len({row.get("stream_id") for row in rows}) == 1

    reloaded = LabMode(api=FakeApi(), audit_path=tmp_path / "audit.jsonl")
    assert any(row.get("kind") == "kernel_write" for row in reloaded.audit_records())


def test_events_and_mutations_never_expose_the_token(tmp_path: Path) -> None:
    lab = make_lab(tmp_path)
    session = lab.open_session(4242, allow_write=True, origin="fixture")
    lab.write(session.token, 0x5000, b"\xcc\xcc\xcc\xcc")
    lab.add_note(session.token, "Beobachtung ohne Token")

    events = lab.events()
    payload = json.dumps(events, ensure_ascii=False)
    assert session.token not in payload
    assert all("token" not in row for row in events)
    assert any(row.get("session_id") == session.session_id for row in events)
    assert all(isinstance(row["seq"], int) for row in events)


def test_notes_are_partitioned_and_confidence_is_evidence_capped(
    tmp_path: Path,
) -> None:
    store = InvestigationStore(tmp_path / "notes.jsonl")
    lab = make_lab(tmp_path, store=store)
    first = lab.open_session(4242, "game.exe", origin="fixture")
    second = lab.open_session(4243, "game.exe", origin="fixture")

    first_note = lab.add_note(
        first.token, "alpha secret", confidence="high", binding="game.exe+0x10",
    )
    lab.add_note(second.token, "beta secret", confidence="low")
    uncapped = lab.add_note(first.token, "unbelegt", confidence="high")

    assert first_note["confidence"] == "medium"  # eine Bindung = eine Beobachtung
    assert uncapped["confidence"] == "low"
    assert store.list() == []  # ohne Scope fail-closed

    first_rows = lab.notes_search(first.token, query="secret")
    second_rows = lab.notes_search(second.token, query="secret")
    assert [row["text"] for row in first_rows] == ["alpha secret"]
    assert [row["text"] for row in second_rows] == ["beta secret"]

    assert not lab.notes_delete(second.token, first_note["store_id"])["deleted"]
    assert lab.notes_stats(first.token)["count"] == 2
    exported = lab.export_notes(first.token)
    assert "alpha secret" in exported and "beta secret" not in exported
    assert first.token not in exported and second.token not in exported

    assert lab.notes_clear(first.token)["removed"] >= 2
    assert [row["text"] for row in lab.notes_search(second.token, query="secret")] \
        == ["beta secret"]


def test_notes_delete_and_target_filters_keep_store_and_session_in_sync(
        tmp_path: Path) -> None:
    lab = make_lab(tmp_path, store=InvestigationStore(tmp_path / "notes.jsonl"))
    session = lab.open_session(4242, "game.exe", origin="fixture")
    alpha = lab.add_note(session.token, "alpha", target="alpha-ziel")
    lab.add_note(session.token, "beta", target="beta-ziel")
    gamma = lab.add_note(session.token, "gamma", target="gamma-ziel")

    found = lab.notes_search(session.token, target="alpha-ziel")
    assert [row["text"] for row in found] == ["alpha"]

    assert lab.notes_delete(session.token, alpha["store_id"])["deleted"]
    assert "alpha" not in [note["text"] for note in lab.notes(session.token)]
    assert "alpha" not in lab.export_notes(session.token)

    # Die lokale `id` aus notes() muss denselben Store-Eintrag treffen.
    assert lab.notes_delete(session.token, str(gamma["id"]))["deleted"]
    assert lab.notes_search(session.token, query="gamma") == []

    # target ist ein Suchbegriff: Substring in Suche und Löschung muessen
    # denselben Eintrag entfernen, sonst meldet clear() einen falschen Erfolg.
    assert lab.notes_clear(session.token, target="beta")["removed"] >= 1
    assert lab.notes(session.token) == []
    assert lab.notes_search(session.token, target="beta") == []
    assert lab.notes_search(session.token, query="beta") == []


def test_open_returns_token_without_leaking_it_in_public_views(tmp_path: Path) -> None:
    lab = make_lab(tmp_path)
    with patch("lab_mode.LAB", lab):
        opened = json.loads(lab_control_tool(
            "open", pid=4242, process_name="game.exe", origin="fixture",
        ))
    token = opened.get("token")
    assert isinstance(token, str) and len(token) >= 24
    assert opened["pid"] == 4242
    assert opened["session_id"]

    # as_dict()/Sessions-Liste/SSE/Audit bleiben tokenfrei.
    assert "token" not in lab.sessions()[0]
    with patch("lab_mode.LAB", lab):
        listed = json.loads(lab_control_tool("sessions"))
    assert all("token" not in row for row in listed)
    assert all("token" not in row for row in lab.events())

    # Genau dieser Token autorisiert Folgelaktionen ueber das Tool.
    with patch("lab_mode.LAB", lab):
        created = json.loads(lab_control_tool(
            "note", token=token, text="via ui token",
        ))
        notes = json.loads(lab_control_tool("notes", token=token))
    assert created["text"] == "via ui token"
    assert [row["text"] for row in notes] == ["via ui token"]


def test_pointer_map_keeps_explicit_zero_depth(tmp_path: Path) -> None:
    captured: dict[str, int] = {}

    def fake_pointer_map(token, target, *, depth, max_bytes, limit):
        captured["depth"] = depth
        return {"depth": depth}

    with patch.object(lab_mode.LAB, "pointer_map", fake_pointer_map):
        payload = json.loads(lab_control_tool(
            "pointer_map", token="dummy", address="0x1000", depth=0,
        ))
    assert payload["depth"] == 0
    assert captured["depth"] == 0


def test_scan_pointer_map_allows_zero_depth() -> None:
    workflow = ScanWorkflow()
    workflow._modules = lambda reader, pid: []
    calls: list[int] = []

    def fake_references(reader, pid, frontier, *, max_bytes, limit):
        calls.append(len(frontier))
        return []

    workflow._references_to = fake_references
    result = workflow.pointer_map(object(), 4242, 0x1000, depth=0,
                                  owner="test-owner")
    assert calls == []
    assert result["depth"] == 0
    assert result["levels"] == []
    assert result["chains"] == []


def test_notes_search_memory_mode_honors_confidence(tmp_path: Path) -> None:
    lab = make_lab(tmp_path, store=None)
    session = lab.open_session(4242, "game.exe", origin="fixture")
    lab.add_note(session.token, "niedrig", confidence="low")
    lab.add_note(session.token, "mittel", confidence="medium",
                 binding="game.exe+0x10")

    rows = lab.notes_search(session.token, confidence="medium")
    assert [row["text"] for row in rows] == ["mittel"]
    assert lab.notes_search(session.token, confidence="high") == []


def test_scan_sessions_are_partitioned_by_public_session_id(tmp_path: Path) -> None:
    lab = make_lab(tmp_path)
    first = lab.open_session(4242, origin="fixture")
    second = lab.open_session(4243, origin="fixture")
    lab._reader = lambda: FakeReader()

    scan = lab.scan_first(first.token, mode="exact", value=7, stride=4,
                          max_bytes=1024, limit=10)
    scan_id = scan["scan_id"]

    assert [row["scan_id"] for row in lab.scan_sessions(first.token)] == [scan_id]
    assert lab.scan_sessions(second.token) == []
    with pytest.raises(LabError):
        lab.scan_snapshot(second.token, scan_id)
    with pytest.raises(LabError):
        lab.scan_next(second.token, scan_id)

    snapshot = lab.scan_snapshot(first.token, scan_id)
    assert snapshot["summary"]["owner"] == first.session_id


def test_capabilities_does_not_probe_kernel_without_explicit_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab = make_lab(tmp_path)
    plain = lab.open_session(4242, origin="fixture")

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("capabilities() darf nicht aktiv kernel-proben")

    monkeypatch.setattr(lab, "kernel_status", forbidden)
    capabilities = lab.capabilities(plain.token)
    assert capabilities["kernel"]["status"] == "not_probed"
    lab.capabilities(plain.token, probe_kernel=True)

    allowed = lab.open_session(4243, allow_kernel=True, origin="fixture")
    calls: list[str] = []

    def probe(token: str) -> dict:
        calls.append(token)
        return {"dbvm_detected": True}

    monkeypatch.setattr(lab, "kernel_status", probe)
    assert calls == []
    assert lab.capabilities(allowed.token)["kernel"]["status"] == "not_probed"
    assert lab.capabilities(allowed.token, probe_kernel=True)["kernel"] == {
        "dbvm_detected": True,
    }
    assert calls == [allowed.token]


def test_session_ttl_and_max_count_are_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lab_mode, "LAB_SESSION_TTL_SECONDS", 0.01)
    lab = make_lab(tmp_path)
    stale = lab.open_session(4242, origin="fixture")
    time.sleep(0.02)
    assert lab.sessions() == []
    with pytest.raises(LabError):
        lab.read(stale.token, 0x5000, 4)

    monkeypatch.setattr(lab_mode, "LAB_SESSION_TTL_SECONDS", 3600)
    monkeypatch.setattr(lab_mode, "MAX_LAB_SESSIONS", 2)
    capped = make_lab(tmp_path)
    oldest = capped.open_session(4242, origin="fixture")
    capped.open_session(4243, origin="fixture")
    capped.open_session(4244, origin="fixture")
    assert len(capped.sessions()) == 2
    with pytest.raises(LabError):
        capped.read(oldest.token, 0x5000, 4)


def test_full_tree_reports_deep_and_many_files_without_clamping(tmp_path: Path) -> None:
    deep = tmp_path / "deep" / "a" / "b" / "c" / "d" / "e" / "f" / "g.txt"
    deep.parent.mkdir(parents=True)
    deep.write_text("tief", encoding="utf-8")

    many = tmp_path / "many"
    many.mkdir()
    for index in range(310):
        (many / f"file-{index:03}.txt").write_text(str(index), encoding="utf-8")

    ws = Workspace(str(tmp_path))
    deep_paths = flatten(full_tree(ws, max_depth=12, max_nodes=4000))
    assert "deep/a/b/c/d/e/f/g.txt" in deep_paths
    assert sum(path.startswith("many/") for path in deep_paths) == 310

    shallow_paths = flatten(tree(ws, max_depth=12, max_nodes=4000))
    assert "deep/a/b/c/d/e/f/g.txt" not in shallow_paths


def test_foreign_driver_paths_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver_dir = tmp_path / "driver"
    driver_dir.mkdir()
    trusted = driver_dir / "InflictionKernel.sys"
    trusted.write_bytes(b"MZ")
    monkeypatch.setattr(kernel_bridge, "DEFAULT_DRIVER", trusted)

    assert kernel_bridge.validate_driver_path() == trusted
    outside = tmp_path / "evil.sys"
    outside.write_bytes(b"MZ")
    with pytest.raises(kernel_bridge.KernelError):
        kernel_bridge.validate_driver_path(str(outside))
    with pytest.raises(kernel_bridge.KernelError):
        kernel_bridge.validate_driver_path(str(driver_dir / ".." / "evil.sys"))
    wrong_suffix = driver_dir / "not-a-driver.dll"
    wrong_suffix.write_bytes(b"MZ")
    with pytest.raises(kernel_bridge.KernelError):
        kernel_bridge.validate_driver_path(str(wrong_suffix))


def test_hwid_evasion_details_are_outside_the_local_knowledge_scope() -> None:
    result = search_windows_knowledge("HWID spoofing ban bypass")
    assert "Keine lokale Referenz" in result
    assert SCOPE_NOTE in result
    assert not any("HWID" in entry.get("title", "") for entry in ENTRIES)
