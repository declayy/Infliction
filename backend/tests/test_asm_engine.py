"""Regressions-Tests fuer die kontrollierten Fehlerpfade des Lab-Assemblers."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from asm_engine import AsmError, assemble


class AsmEngineTests(unittest.TestCase):
    def test_leading_zero_decimals_and_uppercase_hex_are_valid(self):
        # Runde 20: int(token, 0) lehnte "010"/"08" ab und startswith("0x")
        # erkannte "0X10" nicht, obwohl das _INT-Muster IGNORECASE nutzt.
        self.assertEqual(assemble(".db 010").bytes, b"\x0a")
        self.assertEqual(assemble(".dw 007").bytes, b"\x07\x00")
        self.assertEqual(assemble(".db 08, 0X10").bytes, b"\x08\x10")
        self.assertEqual(assemble("nop 010").bytes, b"\x90" * 10)

    def test_invalid_data_token_still_raises_controlled_error(self):
        with self.assertRaises(AsmError):
            assemble(".db kein_wert")


if __name__ == "__main__":
    unittest.main()
