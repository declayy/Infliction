"""Tests zur prozesslokalen Weitergabe des entsperrten Vault-Schluessels."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import crypto
from crypto import Vault


class VaultKeySharingTests(unittest.TestCase):
    def test_readonly_vault_adopts_key_after_unlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp) / ".keys"
            primary = Vault(keys)
            primary.set_password("geheimnis")

            # Frischer Prozess: noch kein entsperrter Schluessel im Registry.
            with patch.dict(crypto._UNLOCKED_KEYS, {}, clear=True):
                secondary = Vault(keys, create=False)
                self.assertTrue(secondary.locked)
                self.assertFalse(secondary.available)

                self.assertTrue(primary.unlock("geheimnis"))
                self.assertFalse(secondary.locked)
                self.assertTrue(secondary.available)
                blob = primary.encrypt_text("inhalt")
                self.assertEqual(secondary.decrypt_text(blob), "inhalt")

    def test_adoption_requires_matching_keystore_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp) / "keys"
            other_keys = Path(tmp) / "other"
            primary = Vault(keys)
            primary.set_password("geheimnis")
            self.assertTrue(primary.unlock("geheimnis"))

            # Keystore durch einen anderen mit anderem Masterkey ersetzen.
            other = Vault(other_keys)
            other.set_password("anderes-passwort")
            shutil.copy2(other.keystore, primary.keystore)

            secondary = Vault(keys, create=False)
            self.assertTrue(secondary.locked)
            self.assertFalse(secondary.available)

    def test_forgotten_key_after_password_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp) / ".keys"
            primary = Vault(keys)
            primary.set_password("geheimnis")
            with patch.dict(crypto._UNLOCKED_KEYS, {}, clear=True):
                secondary = Vault(keys, create=False)
                self.assertTrue(secondary.locked)
                primary.remove_password()
                self.assertNotIn(str(primary.keystore.resolve()), crypto._UNLOCKED_KEYS)
                # Der gecachte Vault liest den jetzt unverschluesselten
                # Keystore neu und ist ohne Passwort wieder verfuegbar.
                self.assertFalse(secondary.locked)
                self.assertTrue(secondary.available)

    def test_fresh_readonly_vault_after_password_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = Path(tmp) / ".keys"
            primary = Vault(keys)
            primary.set_password("geheimnis")
            primary.remove_password()
            self.assertTrue(Vault(keys, create=False).available)


if __name__ == "__main__":
    unittest.main()
