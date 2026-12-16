"""Durable, encrypted desktop reminders with leased delivery."""
from datetime import datetime
import math
import time
import uuid
from companion_memory import CompanionMemory

class CompanionReminders(CompanionMemory):
    def add(self, text, due, repeat_seconds=None):
        text = str(text).strip()
        try:
            stamp = datetime.fromisoformat(str(due).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError()
            at = stamp.timestamp()
        except (ValueError, OverflowError):
            raise ValueError("Zeitpunkt als ISO-8601 mit Zeitzone angeben.")
        if not text or len(text) > 500 or not math.isfinite(at):
            raise ValueError("Ungültige Erinnerung.")
        if repeat_seconds is not None and (type(repeat_seconds) is not int or not 60 <= repeat_seconds <= 31536000):
            raise ValueError("Wiederholung muss 60 bis 31536000 Sekunden betragen.")
        with self.lock:
            entries = self._read()
            if len(entries) >= 500:
                raise ValueError("Zu viele Erinnerungen.")
            key = uuid.uuid4().hex
            entry = {"id": key, "text": text, "due": at, "repeat_seconds": repeat_seconds}
            entries[key] = entry
            self._write(entries)
            return entry

    def list(self):
        with self.lock:
            return sorted(self._read().values(), key=lambda e: e["due"])

    def delete(self, key):
        with self.lock:
            entries = self._read()
            if key not in entries:
                return False
            del entries[key]
            self._write(entries)
            return True

    def claim(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            entries = self._read()
            due = sorted((e for e in entries.values() if e["due"] <= now and e.get("lease_until", 0) <= now),
                         key=lambda e: e["due"])[:10]
            if not due:
                return []
            result = []
            for entry in due:
                entry["lease"] = uuid.uuid4().hex
                entry["lease_until"] = now + 60
                result.append({k: entry[k] for k in ("id", "text", "lease")})
            self._write(entries)
            return result

    def acknowledge(self, key, lease, now=None):
        now = time.time() if now is None else now
        with self.lock:
            entries = self._read()
            entry = entries.get(key)
            if not entry or not lease or entry.get("lease") != lease:
                return False
            interval = entry.get("repeat_seconds")
            if interval:
                entry["due"] += max(1, math.floor((now-entry["due"])/interval)+1)*interval
                entry.pop("lease", None)
                entry.pop("lease_until", None)
            else:
                del entries[key]
            self._write(entries)
            return True


_store = None

def configure(vault):
    global _store
    _store = CompanionReminders(vault, vault.dir / "data" / "companion-reminders.enc")

def store():
    if _store is None:
        raise ValueError("Erinnerungen sind nicht initialisiert.")
    return _store
