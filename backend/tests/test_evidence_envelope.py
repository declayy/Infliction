import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evidence_envelope import (
    CONFIDENCE_CEILING,
    DEFAULT_LIMITATIONS,
    Evidence,
    EvidenceEnvelope,
    format_envelope,
)


class EvidenceEnvelopeTests(unittest.TestCase):
    def test_every_envelope_has_limits_and_no_verified_claim(self):
        env = EvidenceEnvelope()
        env.add("33 Module sichtbar", "observation", "low")
        env.add("Modul+0x10 stabil ueber zwei Proben", "derivation", "medium")
        payload = env.as_dict()
        self.assertTrue(payload["limitations"])
        self.assertTrue(payload["not_observed"])
        self.assertEqual(payload["confidence_ceiling"], CONFIDENCE_CEILING)
        self.assertTrue(all(not row["verified"] for row in payload["evidence"]))
        for item in DEFAULT_LIMITATIONS:
            self.assertIn(item, payload["limitations"])

    def test_verified_claims_are_rejected(self):
        with self.assertRaises(ValueError):
            Evidence(claim="X", verified=True)
        with self.assertRaises(ValueError):
            Evidence(claim="X", kind="unknown")
        with self.assertRaises(ValueError):
            Evidence(claim="X", confidence="certain")

    def test_formatted_report_states_limitations_and_not_observed(self):
        env = EvidenceEnvelope()
        env.add("keine RWE-Regionen")
        text = format_envelope(env)
        self.assertIn("Read-only", text)
        self.assertIn("Nicht beobachtet", text)
        self.assertIn(CONFIDENCE_CEILING, text)


if __name__ == "__main__":
    unittest.main()
