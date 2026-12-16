"""Encrypted, project-independent memory for explicit companion facts."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path


def words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", text.casefold(), flags=re.UNICODE))


class CompanionMemory:
    def __init__(self, vault, path: Path):
        self.vault = vault
        self.path = Path(path)
        self.lock = threading.RLock()

    def _read(self):
        if self.vault.locked:
            raise ValueError("Vault ist gesperrt.")
        if not self.path.exists():
            return {}
        return json.loads(self.vault.decrypt(self.path.read_bytes()).decode("utf-8"))

    def _write(self, entries):
        data = self.vault.encrypt(json.dumps(entries, ensure_ascii=False).encode("utf-8"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with tmp.open("xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def save(self, text: str, key: str = "", pinned: bool = False):
        text = str(text).strip()
        key = str(key).strip() or uuid.uuid4().hex
        if not text or len(text) > 2000 or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
            raise ValueError("Text oder Schlüssel ungültig.")
        with self.lock:
            entries = self._read()
            if key not in entries and len(entries) >= 1000:
                raise ValueError("Gedächtnis ist voll.")
            entry = {"key": key, "text": text, "pinned": bool(pinned), "updated": time.time()}
            entries[key] = entry
            self._write(entries)
            return entry

    def delete(self, key: str):
        with self.lock:
            entries = self._read()
            if key not in entries:
                return False
            del entries[key]
            self._write(entries)
            return True

    def search(self, query: str = "", limit: int = 20, recall: bool = False):
        terms = words(query)
        with self.lock:
            entries = list(self._read().values())
        ranked = []
        for entry in entries:
            score = len(terms & words(entry["key"] + " " + entry["text"]))
            if recall and not score and not entry.get("pinned"):
                continue
            if query and not recall and not score:
                continue
            ranked.append((bool(entry.get("pinned")), score, entry["updated"], entry))
        ranked.sort(key=lambda row: row[:3], reverse=True)
        return [row[3] for row in ranked[:max(1, min(50, int(limit)))]]


_store = None


def configure(vault):
    global _store
    _store = CompanionMemory(vault, vault.dir / "data" / "companion-memory.enc")


def store():
    if _store is None:
        raise ValueError("Companion-Gedächtnis ist nicht initialisiert.")
    return _store
