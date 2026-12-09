import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from windows_knowledge import SCOPE_NOTE, search_windows_knowledge
from tools import TOOL_SCHEMAS, Workspace, run_tool
from runtime_analysis import (
    MAX_OBSERVATIONS,
    MEM_COMMIT,
    MEM_PRIVATE,
    OBSERVATIONS,
    _ObservationLedger,
    RuntimeAnalysisError,
    compare_typed_snapshots,
    find_references,
    format_capability_manifest,
    list_rea_events,
    list_resources,
    pointer_candidates,
    release_resources,
    runtime_analyze,
    ProcessReader,
)

MAGIC = b"INFLICTION_MINIGAME_V1\x00\x00"


class StructReader(ProcessReader):
    def __init__(self):
        payload = MAGIC + struct.pack("<Iiff", 6971, 98, 21.03, -8.52)
        self.regions = [{
            "base": 0x5000, "size": 64, "state": MEM_COMMIT,
            "protect": 0x04, "type": MEM_PRIVATE,
        }]
        self.memory = {0x5000: payload + b"\x00" * (64 - len(payload))}

    def list_processes(self):
        return [{"pid": 4242, "ppid": 1, "name": "target.exe", "threads": 1}]

    def list_modules(self, pid):
        return []

    def query_regions(self, pid):
        return self.regions

    def read(self, pid, address, size):
        raw = self.memory[address]
        return raw[:size]


class ScopedKnowledgeTests(unittest.TestCase):
    def test_game_cheat_queries_do_not_return_operational_guidance(self):
        result = search_windows_knowledge(
            "Cheat-Taxonomie Aimbot Triggerbot ESP Evasion Bypassing Memory Reading Hooking",
            limit=3,
        )
        self.assertNotIn("Cheat-Taxonomie", result)
        self.assertNotIn("Evasion und Bypassing", result)
        self.assertIn(SCOPE_NOTE, result)

    def test_uncovered_anti_cheat_topics_are_not_claimed_as_local_knowledge(self):
        result = search_windows_knowledge(
            "Anti-Cheat-Architektur Erkennungstechniken Datei Integritaet Telemetrie Replay-Analyse",
            limit=3,
        )
        self.assertIn("Keine lokale Referenz", result)
        self.assertIn(SCOPE_NOTE, result)

    def test_agent_knowledge_prefetch_matches_supported_scope(self):
        from agent import _requires_windows_knowledge

        self.assertTrue(_requires_windows_knowledge("Analyze Windows event logs and Sysmon"))
        self.assertTrue(_requires_windows_knowledge("Analyze an authorized RAM image in Volatility"))
        self.assertFalse(_requires_windows_knowledge("How to evade game anti-cheat"))

    def test_uncovered_game_mechanics_require_fresh_research(self):
        result = search_windows_knowledge(
            "Vision Aimbot Capture HID Progressive Disclosure Komposite Werkzeuge Evidenzstufen",
            limit=6,
        )
        self.assertIn("Keine lokale Referenz", result)
        self.assertIn(SCOPE_NOTE, result)


class ReaDerivationTests(unittest.TestCase):
    def setUp(self):
        self.reader = StructReader()

    def test_derive_emits_ctypes_hypothesis_from_live_bytes(self):
        out = runtime_analyze(
            "derive", 4242, address="0x5000", size=64, reader=self.reader,
        )
        self.assertIn("REA Code-Ableitung (read-only)", out)
        self.assertIn("class InferredStruct(ctypes.Structure):", out)
        self.assertIn('ctypes.c_char * 24', out)
        self.assertIn("field_24", out)
        self.assertIn("6971", out)
        self.assertIn("98", out)
        self.assertIn("21.0300", out)
        self.assertIn("-8.5200", out)
        self.assertIn("Hypothese", out)

    def test_derive_is_registered_in_tool_schema(self):
        schema = next(s for s in TOOL_SCHEMAS if s["function"]["name"] == "runtime_analyze")
        actions = schema["function"]["parameters"]["properties"]["action"]["enum"]
        self.assertIn("derive", actions)
        self.assertIn("workflow", actions)
        self.assertIn("derive", schema["function"]["description"])
        self.assertIn("workflow", schema["function"]["description"])

    def test_workflow_anchors_derive_and_labels_confidence(self):
        out = runtime_analyze(
            "workflow", 4242,
            pattern="49 4E 46 4C 49 43 54 49 4F 4E 5F 4D 49 4E 49 47 41 4D 45 5F 56 31",
            reader=self.reader,
        )
        self.assertIn("REA Read-only Workflow", out)
        self.assertIn("Schritt 1/4", out)
        self.assertIn("Anker 0x5000", out)
        self.assertIn("Konfidenz: niedrig", out)
        self.assertIn("InferredStruct", out)
        self.assertIn("kein stabiler Offset", out)
        self.assertIn("Hypothesen", out)

    def test_derive_dispatch_through_tool_layer(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as temp:
            with mock.patch("runtime_analysis.get_reader", return_value=self.reader), \
                    mock.patch("runtime_analysis.process_identity", return_value={
                        "pid": 4242, "name": "fixture.exe",
                        "path": r"C:\Study\fixture.exe", "started_at": "100",
                    }), \
                    mock.patch("lab_approval.APPROVALS.request", return_value=True):
                ok, result = run_tool(
                    Workspace(temp),
                    "runtime_analyze",
                    {"action": "derive", "target": "4242", "address": "0x5000", "size": 64},
                )
        self.assertTrue(ok)
        self.assertIn("InferredStruct", result)


class MultiRegionReader(ProcessReader):
    """Zwei Regionen plus ein Modul fuer Xref-/Pointer-Hypothesen."""

    def __init__(self):
        pointer = struct.pack("<Q", 0x70000010) + struct.pack("<Q", 0x70000020)
        self.regions = [
            {"base": 0x5000, "size": 128, "state": MEM_COMMIT,
             "protect": 0x04, "type": MEM_PRIVATE},
            {"base": 0x6000, "size": 64, "state": MEM_COMMIT,
             "protect": 0x04, "type": MEM_PRIVATE},
        ]
        self.memory = {
            0x5000: pointer + b"\x00" * (128 - len(pointer)),
            0x6000: b"\x00" * 64,
        }

    def list_processes(self):
        return [{"pid": 4242, "ppid": 1, "name": "target.exe", "threads": 1}]

    def list_modules(self, pid):
        return [{"name": "target.dll", "base": 0x70000000, "size": 0x10000}]

    def query_regions(self, pid):
        return self.regions

    def read(self, pid, address, size):
        raw = self.memory[address]
        return raw[:size]


class ReaCapabilityTests(unittest.TestCase):
    def test_capability_manifest_declares_read_only_and_no_unlock(self):
        out = runtime_analyze("capabilities")
        self.assertIn("REA Capability-Manifest (read-only, v2)", out)
        self.assertIn("scan_values", out)
        self.assertIn("write", out)
        self.assertIn("kernel_access", out)
        self.assertIn("keinen Unlock-Pfad", out)
        self.assertIn("keinen Unlock-Pfad", format_capability_manifest())

    def test_resources_and_events_use_an_in_memory_ledger(self):
        release_resources(9999)
        before = list_rea_events()
        OBSERVATIONS.record("test", 9999, "Beobachtung für den Regressionstest")
        rows = list_resources(9999)
        self.assertTrue(any(row["kind"] == "test" for row in rows))
        self.assertTrue(any(
            event["event"] == "observation" and event.get("pid") == 9999
            for event in list_rea_events(since=before[-1]["seq"] if before else 0)
        ))
        self.assertIn("Beobachtung", runtime_analyze("resources", 9999))
        self.assertEqual(release_resources(9999), 1)
        self.assertEqual(list_resources(9999), [])
        OBSERVATIONS.record("test", 9999, "Zweite Beobachtung für den Release-Pfad")
        self.assertIn("1 Beobachtungen entfernt", runtime_analyze("release", 9999))
        self.assertEqual(list_resources(9999), [])

    def test_observation_ids_stay_unique_after_ring_is_full(self):
        ledger = _ObservationLedger()
        first = ledger.record("test", 4242, "erste")
        for _ in range(MAX_OBSERVATIONS + 2):
            ledger.record("test", 4242, "weitere")
        last = ledger.record("test", 4242, "letzte")
        self.assertEqual(first["id"], 1)
        self.assertGreater(last["id"], MAX_OBSERVATIONS + 2)
        rows = ledger.list(4242)
        self.assertEqual(len(rows), MAX_OBSERVATIONS)
        ids = [row["id"] for row in rows]
        self.assertEqual(len(ids), len(set(ids)))

    def test_structured_action_returns_a_machine_readable_envelope(self):
        reader = StructReader()
        out = runtime_analyze(
            "structured", 4242,
            pattern="49 4E 46 4C 49 43 54 49 4F 4E 5F 4D 49 4E 49 47 41 4D 45 5F 56 31",
            reader=reader,
        )
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["error_code"], "OK")
        self.assertEqual(payload["action"], "scan")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["returned"], 1)
        self.assertEqual(payload["rows"][0]["address"], "0x5000")
        self.assertFalse(payload["truncated"])

    def test_typed_scans_and_two_sample_comparison_are_read_only(self):
        reader = StructReader()
        out = runtime_analyze(
            "scan_values", 4242, value_type="u32", mode="exact", value="6971", reader=reader,
        )
        self.assertIn("REA Typ-Scan PID 4242", out)
        self.assertIn("0x5018", out)
        self.assertIn("6971", out)

        before = {0x1000: struct.pack("<i", 5)}
        after = {0x1000: struct.pack("<i", 7)}
        increased = compare_typed_snapshots(before, after, "i32", "increased")
        self.assertEqual(len(increased), 1)
        self.assertEqual(increased[0]["direction"], "up")
        self.assertEqual(compare_typed_snapshots(before, after, "i32", "decreased"), [])
        self.assertEqual(len(compare_typed_snapshots(before, before, "i32", "unchanged")), 1)

    def test_xrefs_and_pointer_candidates_use_module_binding(self):
        reader = MultiRegionReader()
        xrefs = runtime_analyze("xrefs", 4242, address="0x70000010", reader=reader)
        self.assertIn("REA Referenzsuche PID 4242", xrefs)
        self.assertIn("0x5000", xrefs)
        self.assertIn("ungebunden @0x5000", xrefs)
        self.assertIn("kein Hardware-Breakpoint", xrefs)

        pointer = runtime_analyze("pointer", 4242, address="0x5000", size=64, reader=reader)
        self.assertIn("REA Pointer-Stabilitaet PID 4242", pointer)
        self.assertIn("target.dll+0x10", pointer)
        self.assertIn("target.dll+0x20", pointer)
        self.assertIn("nur zwei Leseproben", pointer)

        self.assertEqual(find_references(struct.pack("<Q", 0x70000010), 0x5000, 0x70000010, 8),
                         [0x5000])
        with self.assertRaises(RuntimeAnalysisError):
            pointer_candidates(b"\x01", b"\x01", 0x5000, reader.list_modules(4242))

    def test_runtime_schema_advertises_all_new_actions(self):
        schema = next(s for s in TOOL_SCHEMAS if s["function"]["name"] == "runtime_analyze")
        actions = schema["function"]["parameters"]["properties"]["action"]["enum"]
        for action in ("capabilities", "resources", "release", "structured",
                       "scan_values", "xrefs", "pointer"):
            self.assertIn(action, actions)
            self.assertIn(action, schema["function"]["description"])


if __name__ == "__main__":
    unittest.main()
