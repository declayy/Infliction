import tempfile
import unittest
from pathlib import Path
from companion_reminders import CompanionReminders
from test_companion_memory import TestVault


class ReminderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CompanionReminders(TestVault(), Path(self.temp.name) / "reminders.enc")

    def tearDown(self):
        self.temp.cleanup()

    def test_delivery_lease_and_ack(self):
        entry = self.store.add("Pause", "2020-01-01T10:00:00+00:00")
        now = entry["due"]
        first = self.store.claim(now)[0]
        self.assertEqual(self.store.claim(now + 20), [])
        second = self.store.claim(now + 61)[0]
        self.assertFalse(self.store.acknowledge(first["id"], first["lease"], now + 61))
        self.assertTrue(self.store.acknowledge(second["id"], second["lease"], now + 61))
        self.assertEqual(self.store.list(), [])

    def test_repeating_skips_missed_intervals(self):
        entry = self.store.add("Pause", "2020-01-01T10:00:00Z", 60)
        claim = self.store.claim(entry["due"] + 200)[0]
        self.assertTrue(self.store.acknowledge(claim["id"], claim["lease"], entry["due"] + 200))
        self.assertEqual(self.store.list()[0]["due"], entry["due"] + 240)

    def test_requires_timezone_and_valid_interval(self):
        with self.assertRaises(ValueError):
            self.store.add("Pause", "2020-01-01T10:00:00")
        with self.assertRaises(ValueError):
            self.store.add("Pause", "2020-01-01T10:00:00Z", 1)


if __name__ == "__main__":
    unittest.main()
