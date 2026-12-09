import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lab_mode import LabError, LabMode


class FakeApi:
    memory: dict[int, bytes] = {0x5000: bytes.fromhex("90 90 90 90")}
    reads: list[tuple[int, int]] = []
    writes: list[tuple[int, bytes]] = []
    attaches: list[int] = []
    detaches: list[int] = []

    @classmethod
    def reset(cls) -> None:
        cls.memory = {0x5000: bytes.fromhex("90 90 90 90")}
        cls.reads = []
        cls.writes = []
        cls.attaches = []
        cls.detaches = []

    @staticmethod
    def open_process(pid: int, access: int) -> int:
        return 1

    @staticmethod
    def close_handle(handle: int) -> None:
        return None

    @staticmethod
    def read(handle: int, address: int, size: int) -> bytes:
        FakeApi.reads.append((address, size))
        return FakeApi.memory.get(address, b"\x00" * size)[:size]

    @staticmethod
    def write(handle: int, address: int, data: bytes) -> int:
        FakeApi.writes.append((address, bytes(data)))
        FakeApi.memory[address] = bytes(data)
        return len(data)

    @staticmethod
    def protect(handle: int, address: int, size: int, new_protect: int) -> int:
        return 0x04

    @staticmethod
    def debug_attach(pid: int) -> None:
        FakeApi.attaches.append(pid)

    @staticmethod
    def debug_detach(pid: int) -> None:
        FakeApi.detaches.append(pid)


class LabModeTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeApi.reset()
        self.lab = LabMode(api=FakeApi)

    def test_lab_is_opt_in_and_requires_explicit_capabilities(self):
        with self.assertRaises(LabError):
            self.lab.open_session(0)
        with self.assertRaises(LabError):
            self.lab.open_session(4242, origin="stealth")

        session = self.lab.open_session(4242, "target.exe", origin="fixture")
        self.assertFalse(session.allow_write)
        self.assertFalse(session.allow_debug)
        self.assertEqual(self.lab.read(session.token, 0x5000, 4), bytes.fromhex("90909090"))

        with self.assertRaises(LabError):
            self.lab.write(session.token, 0x5000, b"\xcc")
        with self.assertRaises(LabError):
            self.lab.debug_attach(session.token)

    def test_write_patch_and_script_are_recorded(self):
        session = self.lab.open_session(4242, allow_write=True)
        record = self.lab.write(session.token, 0x5000, bytes.fromhex("cccccccc"))
        self.assertEqual(record["kind"], "write")
        self.assertTrue(record["undo_available"])
        self.assertEqual(FakeApi.memory[0x5000], bytes.fromhex("cccccccc"))

        FakeApi.memory[0x5010] = bytes.fromhex("EB 00 90 90")
        patched = self.lab.patch(
            session.token, 0x5010,
            bytes.fromhex("EB 00 90 90"), bytes.fromhex("90 90 90 90"),
        )
        self.assertEqual(patched["kind"], "write")
        self.assertEqual(FakeApi.memory[0x5010], bytes.fromhex("90909090"))

        results = self.lab.run_script(session.token, "\n".join([
            "assert 0x5010 == 90909090",
            "write 0x5020 CC",
            "note lab script note",
        ]))
        self.assertEqual(len(results), 3)
        self.assertEqual(self.lab.notes(session.token)[-1]["text"], "lab script note")

        with self.assertRaises(LabError):
            self.lab.patch(session.token, 0x5010, bytes.fromhex("FF FF"), bytes.fromhex("90 90"))

    def test_debugger_and_breakpoint_slots(self):
        session = self.lab.open_session(4242, allow_debug=True)
        self.lab.debug_attach(session.token)
        self.assertEqual(FakeApi.attaches, [4242])
        for slot in range(4):
            record = self.lab.set_hardware_breakpoint(session.token, 0x6000 + slot, slot)
            self.assertEqual(record["slot"], slot)
        with self.assertRaises(LabError):
            self.lab.set_hardware_breakpoint(session.token, 0x7000)
        self.assertTrue(self.lab.clear_hardware_breakpoint(session.token, 0))
        self.assertTrue(self.lab.debug_detach(session.token))
        self.assertEqual(FakeApi.detaches, [4242])

    def test_freeze_and_unfreeze(self):
        session = self.lab.open_session(4242, allow_write=True)
        record = self.lab.freeze(session.token, 0x5000, 4, interval_ms=20)
        self.assertEqual(record["kind"], "freeze")
        self.assertIn(0x5000, session.freezes)
        self.assertTrue(self.lab.unfreeze(session.token, 0x5000))
        self.assertNotIn(0x5000, session.freezes)
        self.assertFalse(self.lab.unfreeze(session.token, 0x5000))

    def test_lua_sandbox_blocks_unsafe_symbols(self):
        session = self.lab.open_session(4242)
        for source in ("os.execute('x')", "io.open('x')", "require('x')", "debug.getinfo(1)"):
            with self.subTest(source=source), self.assertRaises(LabError):
                self.lab.lua_eval(session.token, source)
        result = self.lab.lua_eval(session.token, "return 6 * 7")
        self.assertEqual(result["result"], "42")

    def test_notes_events_and_export(self):
        session = self.lab.open_session(4242)
        note = self.lab.add_note(
            session.token, "RWE-Region ist Hypothese",
            confidence="medium", binding="game.exe+0x1234",
        )
        self.assertEqual(note["confidence"], "medium")
        exported = self.lab.export_notes(session.token)
        self.assertIn("infliction.lab.notes", exported)
        self.assertIn("RWE-Region ist Hypothese", exported)
        events = self.lab.events()
        self.assertTrue(any(row["event"] == "lab_session_open" for row in events))
        self.assertTrue(any(row["event"] == "lab_note" for row in events))
        self.assertTrue(self.lab.close_session(session.token))
        with self.assertRaises(LabError):
            self.lab.notes(session.token)


if __name__ == "__main__":
    unittest.main()
