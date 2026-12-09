import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import defensive_research as dr
from defensive_research import DefensiveError, DefensiveResearch


class FakeApi:
    @staticmethod
    def kernel_modules():
        return [{
            "index": 1, "name": "ntoskrnl.exe", "base": "0xfffff800",
            "size": 9_000_000, "load_count": 0,
        }]

    @staticmethod
    def hid_devices():
        return [{"handle": "0x1", "type": "mouse", "name": "HID\\Mouse"}]


class DefensiveResearchTests(unittest.TestCase):
    def setUp(self):
        self.research = DefensiveResearch(api=FakeApi)

    def test_kernel_modules_are_read_only_and_carry_limits(self):
        text = self.research.run("kernel_modules")
        self.assertIn("read-only, kein Treiber geladen", text)
        self.assertIn("ntoskrnl.exe", text)
        self.assertIn("Evidenz & Grenzen (read-only)", text)
        self.assertIn("Nicht beobachtet", text)

    def test_hid_inventory_explicitly_denies_emulation(self):
        text = self.research.run("hid_inventory")
        self.assertIn("HID-Inventar (read-only)", text)
        self.assertIn("keine Emulation", text)
        self.assertIn("keine SendInput-Injektion", text)

    def test_telemetry_covers_both_sides_without_evasion(self):
        text = self.research.run("telemetry")
        for key in ("file-integrity", "etw", "replay-analysis", "driver-integrity", "peripheral-baseline"):
            self.assertIn(key, text)
        self.assertIn("two-sample hypothesis", text)

    def test_ntstatus_mismatch_retries_with_unsigned_restype(self):
        """Runde 23: signed ctypes-Restype machte 0xC0000004 negativ."""
        class FakeNtdllCall:
            def __init__(self):
                self.restype = None
                self.calls = 0

            def __call__(self, *args):
                self.calls += 1
                if self.calls == 1:
                    # Ohne restype defaultet ctypes auf c_int (signed).
                    return (0xC0000004 if self.restype is not None
                            else -1073741820)
                raise RuntimeError("zweiter Aufruf erreicht")

        fake = FakeNtdllCall()
        fake_dll = type("FakeDll", (), {})()
        fake_dll.NtQuerySystemInformation = fake
        with patch.object(dr.ctypes, "WinDLL", return_value=fake_dll):
            with self.assertRaisesRegex(RuntimeError, "zweiter Aufruf erreicht"):
                dr.WinApi.kernel_modules()
        self.assertIs(fake.restype, dr.wintypes.ULONG)

    def test_unknown_action_fails_loudly(self):
        with self.assertRaises(DefensiveError):
            self.research.run("disable_etw")


if __name__ == "__main__":
    unittest.main()
