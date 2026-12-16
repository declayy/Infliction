import tempfile
import unittest
from pathlib import Path
from companion_memory import CompanionMemory


class TestVault:
    locked = False

    def encrypt(self, data):
        return b"test:" + bytes(b ^ 0x55 for b in data)

    def decrypt(self, data):
        if not data.startswith(b"test:"):
            raise ValueError("invalid")
        return bytes(b ^ 0x55 for b in data[5:])


class CompanionMemoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "memory.enc"
        self.vault = TestVault()
        self.memory = CompanionMemory(self.vault, self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_persistence_recall_and_delete(self):
        self.memory.save("Ich mag Jazz", "music")
        self.memory.save("Ich heiße Alex", "name", pinned=True)
        self.assertNotIn(b"Jazz", self.path.read_bytes())
        other = CompanionMemory(self.vault, self.path)
        self.assertEqual([x["key"] for x in other.search("Jazz", recall=True)], ["name", "music"])
        self.assertTrue(other.delete("music"))
        self.assertFalse(other.delete("music"))
        self.assertEqual(self.memory.search("Jazz"), [])

    def test_locked_and_invalid_writes(self):
        self.vault.locked = True
        with self.assertRaises(ValueError):
            self.memory.save("secret")
        self.vault.locked = False
        with self.assertRaises(ValueError):
            self.memory.save("secret", "../escape")
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
