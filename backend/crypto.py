"""Verschluesselung der Infliction-Daten (Chatverlaeufe, Projekte).

Zweck: Der Inhalt soll von Dritten nicht lesbar analysiert werden, wenn
die Dateien irgendwohin gelangen (Backup, Cloud-Sync, Diebstahl, anderer
Benutzer auf dem Rechner).

Aufbau
------
Schluesselablage (getrennt von den Daten!):
    %APPDATA%\\Infliction\\keystore.bin      Windows
    ~/.config/infliction/keystore.bin       sonst

    Ohne Passwort  : 32-Byte-Masterschluessel direkt drin,
                     Datei aber auf das eigene Benutzerkonto begrenzt (ACL).
    Mit Passwort   : Masterschluessel mit PBKDF2-HMAC-SHA256 aus dem
                     Passwort umschluesselt (200k Runden, eigener Salt).
                     Ohne Passwort ist nichts lesbar.

Datenformat (AES-256-GCM, authentifiziert):
    MAGIC(8) | VERSION(1) | NONCE(12) | CIPHERTEXT | TAG(16)

GCM erkennt jede Manipulation - Aenderungen an der Datei fuehren zu
Fehlern statt zu still kaputten Daten.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import sys
import threading
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.backends import default_backend

MAGIC = b"INFLCTN1"
VERSION = 1
NONCE_LEN = 12
KEY_LEN = 32
SALT_LEN = 16
KDF_ITERATIONS = 200_000
# Aus einer manipulierten Keystore-Datei duerfen keine beliebig teuren
# PBKDF2-Aufrufe kommen (DoS beim Start oder beim Entsperren).
MIN_KDF_ITERATIONS = 100_000
MAX_KDF_ITERATIONS = 1_000_000

# Keystore-Flags
FLAG_PASSWORD = 0x01

# Im laufenden Prozess bereits entsperrte Masterschluessel. Das UI entsperrt
# die globale Vault-Instanz des Servers; Checkpoints und REA erzeugen jedoch
# bewusst eigene, read-only Vault-Instanzen (create=False). Ohne diese
# Weitergabe blieben beide bei passwortgeschuetztem Keystore dauernd gesperrt.
# Der Schluessel bleibt ausschliesslich im Arbeitsspeicher und wird anhand
# einer Keystore-Signatur gebunden, damit ein ausgetauschter Keystore nicht
# einen fremden Schluessel erbt.
_UNLOCKED_KEYS: dict[str, tuple[bytes, str]] = {}
_UNLOCKED_KEYS_LOCK = threading.RLock()


def _keystore_signature(keystore: Path) -> str | None:
    try:
        return hashlib.sha256(keystore.read_bytes()).hexdigest()
    except OSError:
        return None


def _publish_key(keystore: Path, key: bytes) -> None:
    signature = _keystore_signature(keystore)
    if signature is None:
        return
    with _UNLOCKED_KEYS_LOCK:
        _UNLOCKED_KEYS[str(keystore.resolve())] = (bytes(key), signature)


def _forget_key(keystore: Path) -> None:
    with _UNLOCKED_KEYS_LOCK:
        _UNLOCKED_KEYS.pop(str(keystore.resolve()), None)


class VaultError(Exception):
    pass


class LockedError(VaultError):
    """Passwort gesetzt, aber noch nicht eingegeben."""
    pass


def default_key_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Infliction"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Infliction"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "infliction"


class Vault:
    """Verschluesselt/entschluesselt Byte-Stroeme und verwahrt den Schluessel."""

    def __init__(self, key_dir: Path | None = None, *, create: bool = True):
        self.dir = Path(key_dir) if key_dir else default_key_dir()
        self.keystore = self.dir / "keystore.bin"

        self._key: bytes | None = None      # entsperrter Masterschluessel
        self._wrapped: bytes | None = None  # passwortgeschuetzte Variante
        self._salt: bytes | None = None
        self._iterations: int = KDF_ITERATIONS
        self._has_password = False
        # Fehlerzustand statt Import-Absturz: Die App muss starten und kann
        # den Defekt in der API melden, ohne einen neuen Schluessel zu
        # erzeugen (das wuerde alle verschluesselten Daten unlesbar machen).
        self.keystore_error: str | None = None

        if not create and not self.keystore.exists():
            # Rein lesender Modus fuer REA: vorhandenen Keystore nur lesen,
            # niemals Verzeichnisse oder Schluesseldateien anlegen.
            self.keystore_error = "Keystore nicht vorhanden (read-only)."
            return
        if create:
            self.dir.mkdir(parents=True, exist_ok=True)
        self._load_keystore()

    # ------------------------------------------------------- keystore
    def _load_keystore(self) -> None:
        self.keystore_error = None
        self._keystore_signature = _keystore_signature(self.keystore)
        try:
            self._read_keystore()
        except VaultError as error:
            self.keystore_error = str(error)
            self._key = None
            self._wrapped = None
            self._salt = None
            self._has_password = False

    def _adopt_key(self) -> bool:
        """Ubernimmt den im Prozess bereits entsperrten Masterschluessel.

        Nur fuer passwortgeschuetzte Keystores: ohne Passwort steht der
        Schluessel ohnehin direkt in der Datei. Die Signatur verhindert, dass
        ein ausgetauschter Keystore einen fremden Schluessel erbt. Wurde der
        Keystore ersetzt (z. B. Passwort entfernt), werden die Metadaten neu
        gelesen, damit ein gecachter read-only Vault nicht dauerhaft gesperrt
        bleibt.
        """
        if self._key is not None:
            return False
        signature = _keystore_signature(self.keystore)
        if signature is None:
            return False
        if signature != getattr(self, "_keystore_signature", None):
            self._load_keystore()
        if self._key is not None or not self._has_password:
            return False
        with _UNLOCKED_KEYS_LOCK:
            entry = _UNLOCKED_KEYS.get(str(self.keystore.resolve()))
        if entry is None or entry[1] != signature:
            return False
        self._key = entry[0]
        return True

    def _read_keystore(self) -> None:
        if not self.keystore.exists():
            self._key = os.urandom(KEY_LEN)
            self._save_keystore()
            self._restrict_permissions()
            return

        raw = self.keystore.read_bytes()
        if len(raw) < 10 or not raw.startswith(MAGIC):
            raise VaultError("Keystore beschaedigt oder unbekanntes Format.")

        version = raw[8]
        if version != VERSION:
            raise VaultError(f"Keystore-Version {version} nicht unterstuetzt.")
        flags = raw[9]
        body = raw[10:]

        if flags & FLAG_PASSWORD:
            self._has_password = True
            need = SALT_LEN + 4 + NONCE_LEN + KEY_LEN + 16
            if len(body) < need:
                raise VaultError("Keystore unvollstaendig.")
            self._salt = body[:SALT_LEN]
            stored_iterations = int.from_bytes(body[SALT_LEN:SALT_LEN + 4], "big")
            self._iterations = min(
                MAX_KDF_ITERATIONS, max(MIN_KDF_ITERATIONS, stored_iterations),
            )
            self._wrapped = body[SALT_LEN + 4:]
            self._key = None  # gesperrt
        else:
            self._has_password = False
            if len(body) < KEY_LEN:
                raise VaultError("Keystore unvollstaendig.")
            self._key = body[:KEY_LEN]

    def _save_keystore(self) -> None:
        if self._has_password and self._wrapped is not None:
            flags = FLAG_PASSWORD
            body = (
                self._salt
                + self._iterations.to_bytes(4, "big")
                + self._wrapped
            )
        else:
            if self._key is None:
                raise LockedError("Keystore kann nicht gespeichert werden - Vault ist gesperrt.")
            flags = 0
            body = self._key
        data = MAGIC + bytes([VERSION, flags]) + body
        # Eindeutiger Temp-Name: parallele Starts duerfen sich nicht
        # gegenseitig die Schluesseldatei zerschreiben. Vor dem Ersetzen
        # liegt eine Backup-Kopie vor, damit ein Abbruch reparierbar ist.
        tmp = self.keystore.with_name(
            f"{self.keystore.name}.{uuid.uuid4().hex}.tmp",
        )
        try:
            with tmp.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if self.keystore.exists():
                shutil.copy2(
                    self.keystore,
                    self.keystore.with_name(self.keystore.name + ".bak"),
                )
            tmp.replace(self.keystore)
        finally:
            tmp.unlink(missing_ok=True)
        self._restrict_permissions()
        self._keystore_signature = _keystore_signature(self.keystore)

    def _restrict_permissions(self) -> None:
        """Nur das eigene Benutzerkonto darf die Schluesseldatei lesen."""
        try:
            if sys.platform == "win32":
                import subprocess
                user = os.environ.get("USERNAME", "")
                domain = os.environ.get("USERDOMAIN", ".")
                if user:
                    subprocess.run(
                        ["icacls", str(self.keystore), "/inheritance:r",
                         "/grant:r", f"{domain}\\{user}:F"],
                        capture_output=True, timeout=15, check=False,
                    )
            else:
                os.chmod(self.keystore, 0o600)
        except Exception:
            pass  # ACL nicht moeglich - Schlüssel bleibt trotzdem getrennt

    # ---------------------------------------------------- passwort
    @property
    def has_password(self) -> bool:
        return self._has_password

    @property
    def locked(self) -> bool:
        if self._has_password and self._key is None:
            self._adopt_key()
        return self._has_password and self._key is None

    @property
    def available(self) -> bool:
        self._adopt_key()
        return self._key is not None

    def _derive(self, password: str, salt: bytes, iterations: int) -> bytes:
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=KEY_LEN,
            salt=salt,
            iterations=iterations,
            backend=default_backend(),
        )
        return kdf.derive(password.encode("utf-8"))

    def unlock(self, password: str) -> bool:
        """Passwort pruefen und entsperren. Liefert False bei falschem PW.

        Wird IMMER geprueft, auch wenn der Vault bereits offen ist - sonst
        waere ein beliebiges Passwort "richtig", sobald schon entsperrt.
        """
        if not self._has_password:
            return True
        try:
            kek = self._derive(password, self._salt, self._iterations)
            nonce = self._wrapped[:NONCE_LEN]
            ct = self._wrapped[NONCE_LEN:]
            key = AESGCM(kek).decrypt(nonce, ct, MAGIC)
            if len(key) != KEY_LEN:
                return False
            self._key = key
            _publish_key(self.keystore, key)
            return True
        except Exception:
            return False

    def set_password(self, password: str) -> None:
        """Passwort setzen/aendern - schluesselt den Masterschluessel neu."""
        if self._key is None:
            raise LockedError("Erst entsperren, dann Passwort aendern.")
        password = password or ""
        if len(password) < 4:
            raise VaultError("Passwort mindestens 4 Zeichen.")
        salt = os.urandom(SALT_LEN)
        kek = self._derive(password, salt, KDF_ITERATIONS)
        nonce = os.urandom(NONCE_LEN)
        wrapped = nonce + AESGCM(kek).encrypt(nonce, self._key, MAGIC)
        self._salt = salt
        self._iterations = KDF_ITERATIONS
        self._wrapped = wrapped
        self._has_password = True
        self._save_keystore()
        # Die Keystore-Signatur hat sich geaendert; neu publizieren.
        _publish_key(self.keystore, self._key)

    def remove_password(self) -> None:
        """Passwort entfernen - Schluessel wieder unverschluesselt ablegen."""
        if self._key is None:
            raise LockedError("Erst entsperren.")
        self._has_password = False
        self._wrapped = None
        self._salt = None
        self._save_keystore()
        _forget_key(self.keystore)

    # ------------------------------------------------- daten
    def encrypt(self, plaintext: bytes) -> bytes:
        self._adopt_key()
        if self._key is None:
            raise LockedError("Vault ist gesperrt.")
        nonce = os.urandom(NONCE_LEN)
        ct = AESGCM(self._key).encrypt(nonce, plaintext, MAGIC)
        return MAGIC + bytes([VERSION, 0]) + nonce + ct

    def decrypt(self, blob: bytes) -> bytes:
        self._adopt_key()
        if self._key is None:
            raise LockedError("Vault ist gesperrt.")
        if len(blob) < 10 + NONCE_LEN + 16 or not blob.startswith(MAGIC):
            raise VaultError("Daten beschaedigt oder nicht verschluesselt.")
        version = blob[8]
        if version != VERSION:
            raise VaultError(f"Daten-Version {version} nicht unterstuetzt.")
        nonce = blob[10:10 + NONCE_LEN]
        ct = blob[10 + NONCE_LEN:]
        try:
            return AESGCM(self._key).decrypt(nonce, ct, MAGIC)
        except Exception as e:
            raise VaultError(
                "Entschluesselung fehlgeschlagen - Passwort falsch oder "
                f"Daten manipuliert. ({type(e).__name__})"
            )

    def encrypt_text(self, text: str) -> bytes:
        return self.encrypt(text.encode("utf-8"))

    def decrypt_text(self, blob: bytes) -> str:
        return self.decrypt(blob).decode("utf-8")
