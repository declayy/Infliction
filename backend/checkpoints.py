"""Checkpoints & Rewind — Datei- und Verlaufs-Snapshots vor Mutationen.

Parität zu Claude Code ``/rewind`` und Codex' git-basiertem Rewind. Vor jeder
Dateiänderung wird der exakte Inhalt (SHA-256) gesichert; auf Wunsch kann
zusätzlich der Chat-Verlauf festgehalten werden. ``rewind`` stellt eine Datei
oder den Verlauf auf einen frueheren Stand wieder her — nie stillschweigend,
immer mit Protokoll.

Speicherort: ``<workspace>/.infliction/checkpoints.json`` (Metadaten) und
``<workspace>/.infliction/snapshots/<id>.enc`` (AES-256-GCM verschluesselte
Inhalte; keine Klartext-Snapshots im Workspace).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

MAX_CHECKPOINTS = 120
MAX_SNAPSHOT_FILES = 500
MAX_SNAPSHOT_DIRECTORIES = 1000
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_CHECKPOINT_STORAGE_BYTES = 512 * 1024 * 1024
MISSING_STATE_SHA256 = hashlib.sha256(b"infliction-missing-state-v1").hexdigest()
META_REL = Path(".infliction") / "checkpoints.json"
SNAP_DIR = Path(".infliction") / "snapshots"
MUTATING_TOOLS = frozenset({
    "write_file", "create_file", "append_file", "replace_in_file",
    "patch_file", "create_dir", "delete_path", "rename_path",
})


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _write_text_preserving_newlines(target: Path, content: str) -> None:
    """Text mit unveraenderten LF schreiben (wie tools._atomic_write_text).

    ``Path.write_text()`` uebersetzt auf Windows ``\\n`` in ``\\r\\n``; der
    Rewind wuerde damit einen anderen SHA erzeugen als im Snapshot steht
    (Runde 22).
    """
    with target.open("w", encoding="utf-8", newline="") as handle:
        handle.write(content)


class CheckpointStore:
    def __init__(self, root: Path | str | None = None, vault: Any = None) -> None:
        self.root = Path(root).resolve() if root else Path.cwd().resolve()
        self._vault = vault
        self._lock = threading.RLock()
        self._records: list[dict[str, Any]] = []
        self._load()

    # --------------------------------------------------------------- krypto
    def _active_vault(self) -> Any:
        if self._vault is None:
            from crypto import Vault

            self._vault = Vault(create=False)
        return self._vault

    def _write_snapshot(self, name: str, payload: str) -> Path:
        vault = self._active_vault()
        if not getattr(vault, "available", False) or getattr(vault, "locked", False):
            raise RuntimeError("Vault nicht verfuegbar - Checkpoint nicht gespeichert.")
        path = self.root / SNAP_DIR / f"{name}.enc"
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temp.open("wb") as handle:
                handle.write(vault.encrypt_text(payload))
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(path)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        return path

    def _read_snapshot(self, record: dict[str, Any], key: str = "snapshot") -> str:
        relative = Path(str(record[key]))
        if (relative.is_absolute() or relative.parent != SNAP_DIR
                or relative.suffix not in {".enc", ".txt"}):
            raise ValueError("Checkpoint-Snapshotpfad ist ungültig.")
        snap = self.root / relative
        current = self.root
        for part in relative.parts:
            current = current / part
            if (current.is_symlink()
                    or getattr(current, "is_junction", lambda: False)()):
                raise ValueError("Checkpoint-Snapshotpfad führt über einen Link.")
        snap = current.resolve(strict=False)
        snap.relative_to(self.root)
        raw = snap.read_bytes()
        if snap.suffix == ".txt":
            return raw.decode("utf-8", errors="replace")
        return self._active_vault().decrypt_text(raw)

    # ------------------------------------------------------------------ storage
    def _meta_path(self) -> Path:
        return self.root / META_REL

    def _load(self) -> None:
        try:
            data = json.loads(self._meta_path().read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._records = [r for r in data if isinstance(r, dict)][-MAX_CHECKPOINTS:]
        except (OSError, ValueError):
            self._records = []

    def _save(self) -> bool:
        path = self._meta_path()
        temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temp.open("w", encoding="utf-8", newline="") as handle:
                handle.write(json.dumps(
                    self._records[-MAX_CHECKPOINTS:], ensure_ascii=False, indent=1,
                ))
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(path)
            return True
        except OSError:
            return False
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def _remove_snapshot_files(self, record: dict[str, Any]) -> None:
        try:
            workspace_root = self.root.resolve()
            snapshot_folder = self.root / SNAP_DIR
            relative_parts = SNAP_DIR.parts
            for index in range(1, len(relative_parts) + 1):
                component = self.root.joinpath(*relative_parts[:index])
                if (component.is_symlink()
                        or getattr(component, "is_junction", lambda: False)()):
                    return
            snapshot_root = snapshot_folder.resolve()
            snapshot_root.relative_to(workspace_root)
        except (OSError, ValueError):
            return
        for key in ("snapshot", "messages_snapshot"):
            relative = Path(str(record.get(key) or ""))
            if relative.is_absolute() or relative.parent != SNAP_DIR or relative.suffix != ".enc":
                continue
            try:
                raw_candidate = self.root / relative
                if (raw_candidate.is_symlink()
                        or getattr(raw_candidate, "is_junction", lambda: False)()):
                    continue
                candidate = raw_candidate.resolve(strict=False)
                if candidate.parent != snapshot_root:
                    continue
                candidate.unlink(missing_ok=True)
            except OSError:
                continue

    def _record_storage_bytes(self, record: dict[str, Any]) -> int:
        value = record.get("snapshot_bytes")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        total = 0
        for key in ("snapshot", "messages_snapshot"):
            relative = Path(str(record.get(key) or ""))
            if relative.is_absolute() or relative.parent != SNAP_DIR:
                continue
            try:
                total += (self.root / relative).stat().st_size
            except OSError:
                continue
        return total

    def fingerprint_path(self, path: str) -> str | None:
        """Fingerprint a workspace path without changing it or following links."""
        try:
            candidate = Path(path).expanduser()
            if not candidate.is_absolute():
                candidate = self.root / candidate
            lexical = Path(os.path.abspath(candidate))
            relative = lexical.relative_to(self.root)
            current = self.root
            for part in relative.parts:
                current = current / part
                if (current.is_symlink()
                        or getattr(current, "is_junction", lambda: False)()):
                    return None
            target = current.resolve(strict=False)
            target.relative_to(self.root)
            if not target.exists():
                return MISSING_STATE_SHA256
            digest = hashlib.sha256()
            if target.is_file():
                with target.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
                return digest.hexdigest()
            if not target.is_dir():
                return None
            digest.update(b"infliction-directory-state-v1\0")
            for item in sorted(target.rglob("*")):
                if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                    return None
                relative_item = item.relative_to(target).as_posix().encode("utf-8")
                if item.is_dir():
                    digest.update(b"D\0" + relative_item + b"\0")
                    continue
                if not item.is_file():
                    continue
                size = item.stat().st_size
                digest.update(b"F\0" + relative_item + b"\0" + size.to_bytes(8, "big"))
                with item.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
            return digest.hexdigest()
        except (OSError, ValueError, OverflowError):
            return None

    # ------------------------------------------------------------------ create
    def snapshot_file(
        self,
        path: str,
        *,
        tool: str = "",
        messages: list[dict[str, Any]] | None = None,
        include_messages: bool = False,
        expected_after_sha256: str | None = None,
    ) -> dict[str, Any] | None:
        """Sichert Datei oder Ordner verschluesselt vor dem Edit."""
        if not path:
            return None
        if (expected_after_sha256 is not None
                and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_after_sha256)):
            return None
        try:
            candidate = Path(path).expanduser()
            if not candidate.is_absolute():
                candidate = self.root / candidate
            lexical = Path(os.path.abspath(candidate))
            relative_target = lexical.relative_to(self.root)
            current = self.root
            for part in relative_target.parts:
                current = current / part
                if (current.is_symlink()
                        or getattr(current, "is_junction", lambda: False)()):
                    return None
            resolved = current.resolve(strict=False)
            resolved.relative_to(self.root)
            stored_path = resolved.relative_to(self.root).as_posix()
            stored_posix = PurePosixPath(stored_path)
            snapshot_posix = PurePosixPath(SNAP_DIR.as_posix())
            if (resolved == self.root or stored_posix.as_posix() == META_REL.as_posix()
                    or stored_posix.is_relative_to(snapshot_posix)):
                return None
            if not resolved.exists():
                parents_to_remove: list[str] = []
                parent = resolved.parent
                while parent != self.root and self.root in parent.parents:
                    if parent.exists():
                        break
                    parents_to_remove.append(parent.relative_to(self.root).as_posix())
                    parent = parent.parent
                kind = "missing"
                payload = json.dumps({
                    "kind": kind,
                    "parents_to_remove": parents_to_remove,
                }, ensure_ascii=False, sort_keys=True)
                digest = sha256_text(payload)
                size = 0
            elif resolved.is_file():
                stat_size = resolved.stat().st_size
                if stat_size > MAX_SNAPSHOT_BYTES:
                    return None
                kind = "file"
                raw = resolved.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                payload = json.dumps({
                    "kind": kind, "binary": True,
                    "content": base64.b64encode(raw).decode("ascii"),
                }, ensure_ascii=False)
                size = stat_size
            elif resolved.is_dir():
                kind = "dir"
                files: dict[str, str] = {}
                directories: list[str] = []
                total = 0
                for item in sorted(resolved.rglob("*")):
                    if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                        return None
                    if item.is_dir():
                        directories.append(item.relative_to(resolved).as_posix())
                        if len(directories) > MAX_SNAPSHOT_DIRECTORIES:
                            return None
                        continue
                    if not item.is_file():
                        continue
                    if len(files) >= MAX_SNAPSHOT_FILES:
                        return None
                    relative = item.relative_to(resolved).as_posix()
                    data = item.read_bytes()
                    total += len(data)
                    if total > MAX_SNAPSHOT_BYTES:
                        return None
                    files[relative] = base64.b64encode(data).decode("ascii")
                payload = json.dumps(
                    {"kind": kind, "files": files, "directories": directories},
                    ensure_ascii=False, sort_keys=True,
                )
                digest = sha256_text(payload)
                size = total
            else:
                return None
        except (OSError, ValueError):
            return None

        cp_id = uuid.uuid4().hex[:16]
        with self._lock:
            if self._records and self._records[-1].get("sha256") == digest \
                    and self._records[-1].get("path") == stored_path \
                    and self._records[-1].get("kind") == kind \
                    and self._records[-1].get("expected_after_sha256") == expected_after_sha256:
                return self._records[-1]
            try:
                snap = self._write_snapshot(cp_id, payload)
            except (OSError, RuntimeError, ValueError):
                return None
            record: dict[str, Any] = {
                "id": cp_id,
                "path": stored_path,
                "kind": kind,
                "tool": tool,
                "sha256": digest,
                "size": size,
                "created_at": time.time(),
                "snapshot": snap.relative_to(self.root).as_posix(),
                "encrypted": True,
            }
            if expected_after_sha256 is not None:
                record["expected_after_sha256"] = expected_after_sha256.casefold()
            snapshot_paths = [snap]
            if include_messages and messages is not None:
                msg_id = f"{cp_id}_messages"
                try:
                    msg_snap = self._write_snapshot(
                        msg_id,
                        json.dumps(messages, ensure_ascii=False, default=str),
                    )
                    snapshot_paths.append(msg_snap)
                    record["messages_snapshot"] = msg_snap.relative_to(
                        self.root
                    ).as_posix()
                except (OSError, RuntimeError, ValueError, TypeError):
                    pass
            record["snapshot_bytes"] = sum(
                snapshot_path.stat().st_size for snapshot_path in snapshot_paths
            )
            if record["snapshot_bytes"] > MAX_CHECKPOINT_STORAGE_BYTES:
                for snapshot_path in snapshot_paths:
                    try:
                        snapshot_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                return None
            previous_records = self._records
            all_records = [*previous_records, record]
            retained = all_records[-MAX_CHECKPOINTS:]
            while (retained
                   and sum(self._record_storage_bytes(item) for item in retained)
                   > MAX_CHECKPOINT_STORAGE_BYTES):
                if len(retained) == 1:
                    for snapshot_path in snapshot_paths:
                        try:
                            snapshot_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    return None
                retained.pop(0)
            self._records = retained
            retained_ids = {str(item.get("id") or "") for item in self._records}
            evicted_records = [
                item for item in all_records
                if str(item.get("id") or "") not in retained_ids
            ]
            if not self._save():
                self._records = previous_records
                for snapshot_path in snapshot_paths:
                    try:
                        snapshot_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                return None
            for evicted_record in evicted_records:
                self._remove_snapshot_files(evicted_record)
            return dict(record)

    def list(self, path: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = list(reversed(self._records))
            if path:
                needle = str(path).replace("\\", "/").casefold()
                rows = [r for r in rows if needle in str(r.get("path", "")).casefold()]
            return [dict(r) for r in rows[:limit]]

    def get(self, cp_id: str) -> dict[str, Any] | None:
        with self._lock:
            for record in self._records:
                if record.get("id") == cp_id:
                    return dict(record)
        return None

    def verify_checkpoint(self, cp_id: str) -> tuple[bool, str]:
        """Prueft Snapshot und echten Rewind in einem isolierten Temp-Workspace."""
        from crypto import VaultError

        record = self.get(cp_id)
        if not record:
            return False, f"Verifikation fehlgeschlagen: Checkpoint {cp_id!r} nicht gefunden."
        try:
            raw_target = Path(str(record["path"]))
            lexical = Path(os.path.abspath(
                raw_target if raw_target.is_absolute() else self.root / raw_target
            ))
            relative_target = lexical.relative_to(self.root)
            current = self.root
            for part in relative_target.parts:
                current = current / part
                if (current.is_symlink()
                        or getattr(current, "is_junction", lambda: False)()):
                    return False, "Verifikation fehlgeschlagen: Checkpoint-Ziel führt über einen Link."
            target = current.resolve(strict=False)
            target.relative_to(self.root)
            target_posix = PurePosixPath(target.relative_to(self.root).as_posix())
            if (target == self.root or target_posix.as_posix() == META_REL.as_posix()
                    or target_posix.is_relative_to(PurePosixPath(SNAP_DIR.as_posix()))):
                return False, "Verifikation fehlgeschlagen: Checkpoint-Ziel ist intern."

            self._read_snapshot(record)
            snapshot_relative = Path(str(record["snapshot"]))
            snapshot_source = self.root / snapshot_relative
            snapshot_bytes = snapshot_source.read_bytes()
            message_bytes = None
            message_relative = None
            if record.get("messages_snapshot"):
                self._read_snapshot(record, "messages_snapshot")
                message_relative = Path(str(record["messages_snapshot"]))
                message_bytes = (self.root / message_relative).read_bytes()

            with tempfile.TemporaryDirectory(prefix="infliction-checkpoint-verify-") as temp:
                temp_root = Path(temp)
                staged_snapshot = temp_root / snapshot_relative
                staged_snapshot.parent.mkdir(parents=True, exist_ok=True)
                staged_snapshot.write_bytes(snapshot_bytes)
                if message_bytes is not None and message_relative is not None:
                    staged_messages = temp_root / message_relative
                    staged_messages.parent.mkdir(parents=True, exist_ok=True)
                    staged_messages.write_bytes(message_bytes)

                isolated_record = dict(record)
                isolated_record["path"] = relative_target.as_posix()
                isolated_store = CheckpointStore(
                    temp_root, vault=self._active_vault(),
                )
                isolated_store._records = [isolated_record]
                restored, restore_text = isolated_store.rewind_file(str(cp_id))
                if not restored:
                    return False, f"Verifikation fehlgeschlagen: isolierter Rewind: {restore_text}"
                if message_bytes is not None:
                    messages_ok, messages_text = isolated_store.rewind_messages(str(cp_id))
                    if not messages_ok:
                        return False, f"Verifikation fehlgeschlagen: Verlaufssnapshot: {messages_text}"

                restored_target = temp_root / relative_target
                kind = record.get("kind")
                if kind == "missing":
                    if restored_target.exists():
                        return False, "Verifikation fehlgeschlagen: fehlender Ausgangspfad wurde wiederhergestellt."
                elif kind == "dir":
                    if not restored_target.is_dir():
                        return False, "Verifikation fehlgeschlagen: Ordner-Rewind erzeugte keinen Ordner."
                    files: dict[str, str] = {}
                    directories: list[str] = []
                    for item in sorted(restored_target.rglob("*")):
                        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                            return False, "Verifikation fehlgeschlagen: isolierter Rewind enthält einen Link."
                        if item.is_dir():
                            directories.append(item.relative_to(restored_target).as_posix())
                        elif item.is_file():
                            files[item.relative_to(restored_target).as_posix()] = base64.b64encode(
                                item.read_bytes(),
                            ).decode("ascii")
                    restored_payload = json.dumps(
                        {"kind": "dir", "files": files, "directories": directories},
                        ensure_ascii=False, sort_keys=True,
                    )
                    if sha256_text(restored_payload) != record.get("sha256"):
                        return False, "Verifikation fehlgeschlagen: wiederhergestellter Ordner-Hash stimmt nicht."
                else:
                    if not restored_target.is_file():
                        return False, "Verifikation fehlgeschlagen: Datei-Rewind erzeugte keine Datei."
                    if record.get("encrypted") and isinstance(record.get("kind"), str):
                        payload = json.loads(self._read_snapshot(record))
                        if isinstance(payload, dict) and payload.get("binary"):
                            restored_hash = hashlib.sha256(restored_target.read_bytes()).hexdigest()
                        else:
                            with restored_target.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                                restored_hash = sha256_text(handle.read())
                    else:
                        with restored_target.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                            restored_hash = sha256_text(handle.read())
                    if restored_hash != record.get("sha256"):
                        return False, "Verifikation fehlgeschlagen: wiederhergestellter Datei-Hash stimmt nicht."
        except (OSError, ValueError, KeyError, TypeError, AttributeError, VaultError) as exc:
            return False, f"Verifikation fehlgeschlagen: {type(exc).__name__}: {exc}"
        return True, (
            f"Checkpoint {cp_id}: Backup-Prüfsumme gültig; isolierter Rewind und "
            f"Readback bestanden. Originalziel unverändert. SHA-256 {str(record.get('sha256', ''))[:16]}…"
        )

    # ------------------------------------------------------------------ rewind
    def rewind_file(self, cp_id: str) -> tuple[bool, str]:
        from crypto import VaultError

        record = self.get(cp_id)
        if not record:
            return False, f"Checkpoint {cp_id!r} nicht gefunden."
        try:
            raw_target = Path(str(record["path"]))
            lexical = Path(os.path.abspath(
                raw_target if raw_target.is_absolute() else self.root / raw_target
            ))
            relative_target = lexical.relative_to(self.root)
            current = self.root
            for part in relative_target.parts:
                current = current / part
                if (current.is_symlink()
                        or getattr(current, "is_junction", lambda: False)()):
                    return False, "Rewind verweigert: Checkpoint-Pfad führt über einen Link."
            target = current.resolve(strict=False)
            target.relative_to(self.root)
            target_posix = PurePosixPath(target.relative_to(self.root).as_posix())
            if (target == self.root or target_posix.as_posix() == META_REL.as_posix()
                    or target_posix.is_relative_to(PurePosixPath(SNAP_DIR.as_posix()))):
                return False, "Rewind verweigert: Ziel ist ein interner Checkpoint-Pfad."
            payload_text = self._read_snapshot(record)
            expected_after = record.get("expected_after_sha256")
            current_fingerprint = None
            if expected_after is not None:
                current_fingerprint = self.fingerprint_path(str(record["path"]))
                if current_fingerprint is None:
                    return False, "Aktueller Zielzustand kann nicht sicher geprüft werden; Rewind abgebrochen."
                if (current_fingerprint != expected_after
                        and current_fingerprint != MISSING_STATE_SHA256):
                    return False, (
                        "Rewind abgebrochen: Das Ziel wurde seit dem Checkpoint "
                        "geändert. Lies den aktuellen Stand und sichere ihn separat."
                    )

            legacy = not record.get("encrypted") and not record.get("kind")
            if legacy:
                content = payload_text
                if sha256_text(content) != record.get("sha256"):
                    return False, "Snapshot-Pruefsumme stimmt nicht — Rewind abgebrochen."
                target.parent.mkdir(parents=True, exist_ok=True)
                _write_text_preserving_newlines(target, content)
            else:
                try:
                    payload = json.loads(payload_text)
                except (ValueError, TypeError):
                    payload = None
                # json.loads liefert auch Listen/Zahlen/Strings; ohne Dict
                # wuerde payload.get() einen ungefangenen AttributeError werfen.
                if not isinstance(payload, dict):
                    # Manipulierter oder alter Klartext: als Dateiinhalt
                    # behandeln, damit die Pruefsumme sauber meldet.
                    payload = {"kind": "file", "content": payload_text}
                kind = payload.get("kind") or record.get("kind")
                if kind == "missing":
                    if sha256_text(payload_text) != record.get("sha256"):
                        return False, "Snapshot-Pruefsumme stimmt nicht — Rewind abgebrochen."
                    parents_to_remove = payload.get("parents_to_remove", [])
                    if not isinstance(parents_to_remove, list):
                        return False, "Snapshot-Elternpfade sind unvollständig oder ungültig."
                    safe_parents: list[Path] = []
                    for relative in parents_to_remove:
                        raw = str(relative)
                        parts = PurePosixPath(raw).parts
                        if (not raw or "\\" in raw or PurePosixPath(raw).is_absolute()
                                or any(part in {"", ".", ".."} for part in parts)):
                            return False, "Snapshot-Elternpfad ist ungültig."
                        parent = self.root.joinpath(*parts).resolve(strict=False)
                        parent.relative_to(self.root)
                        if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
                            return False, "Snapshot-Elternpfad führt über einen Link."
                        safe_parents.append(parent)
                    if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
                        return False, "Rewind verweigert: Ziel ist ein Link oder eine Junction."
                    if target.is_dir():
                        if expected_after is not None and current_fingerprint == expected_after:
                            shutil.rmtree(target)
                        else:
                            try:
                                target.rmdir()
                            except OSError:
                                return False, (
                                    "Rewind teilweise: Das Zielverzeichnis ist nicht leer und "
                                    "wurde nicht entfernt."
                                )
                    else:
                        target.unlink(missing_ok=True)
                    for parent in safe_parents:
                        try:
                            parent.rmdir()
                        except OSError:
                            pass
                elif kind == "dir":
                    if sha256_text(payload_text) != record.get("sha256"):
                        return False, "Snapshot-Pruefsumme stimmt nicht — Rewind abgebrochen."
                    files = payload.get("files")
                    directories = payload.get("directories", [])
                    if (not isinstance(files, dict) or not isinstance(directories, list)
                            or len(files) > MAX_SNAPSHOT_FILES
                            or len(directories) > MAX_SNAPSHOT_DIRECTORIES):
                        return False, "Verzeichnis-Snapshot ist unvollständig oder ungültig."
                    base = target.resolve()
                    expected_files: dict[str, bytes] = {}
                    expected_dirs: set[str] = set()

                    def safe_relative(value: Any) -> tuple[str, Path]:
                        raw = str(value)
                        relative = PurePosixPath(raw)
                        if (not raw or "\\" in raw or relative.is_absolute()
                                or any(part in {"", ".", ".."} for part in relative.parts)):
                            raise ValueError("Ungültiger relativer Snapshot-Pfad.")
                        item = target.joinpath(*relative.parts)
                        item.resolve(strict=False).relative_to(base)
                        return relative.as_posix(), item

                    for relative, encoded in files.items():
                        normalized, item = safe_relative(relative)
                        expected_files[normalized] = base64.b64decode(
                            str(encoded), validate=True,
                        )
                        parent = PurePosixPath(normalized).parent
                        while str(parent) != ".":
                            expected_dirs.add(parent.as_posix())
                            parent = parent.parent
                    for relative in directories:
                        normalized, _item = safe_relative(relative)
                        expected_dirs.add(normalized)

                    target.mkdir(parents=True, exist_ok=True)
                    for current, dirnames, filenames in os.walk(
                            target, topdown=False, followlinks=False):
                        current_path = Path(current)
                        for filename in filenames:
                            item = current_path / filename
                            relative = item.relative_to(target).as_posix()
                            if item.is_symlink() or relative not in expected_files:
                                item.unlink()
                        for dirname in dirnames:
                            item = current_path / dirname
                            relative = item.relative_to(target).as_posix()
                            is_junction = getattr(item, "is_junction", lambda: False)()
                            if item.is_symlink() or is_junction:
                                if is_junction:
                                    item.rmdir()
                                else:
                                    item.unlink()
                            elif relative not in expected_dirs:
                                try:
                                    item.rmdir()
                                except OSError:
                                    pass

                    for relative in directories:
                        _normalized, item = safe_relative(relative)
                        item.mkdir(parents=True, exist_ok=True)
                    for relative, data in expected_files.items():
                        _normalized, item = safe_relative(relative)
                        item.parent.mkdir(parents=True, exist_ok=True)
                        item.write_bytes(data)
                elif payload.get("binary"):
                    raw = base64.b64decode(
                        str(payload.get("content", "")), validate=True,
                    )
                    if hashlib.sha256(raw).hexdigest() != record.get("sha256"):
                        return False, "Snapshot-Pruefsumme stimmt nicht — Rewind abgebrochen."
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                else:
                    content = str(payload.get("content", ""))
                    if sha256_text(content) != record.get("sha256"):
                        return False, "Snapshot-Pruefsumme stimmt nicht — Rewind abgebrochen."
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _write_text_preserving_newlines(target, content)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, VaultError) as exc:
            return False, f"Rewind fehlgeschlagen: {type(exc).__name__}: {exc}"
        return True, (
            f"{record['path']} auf Checkpoint {cp_id} ({record.get('created_at', 0):.0f}) "
            f"zurueckgesetzt. SHA-256 {str(record['sha256'])[:16]}…"
        )

    def rewind_messages(self, cp_id: str) -> tuple[bool, str]:
        from crypto import VaultError

        record = self.get(cp_id)
        if not record or not record.get("messages_snapshot"):
            return False, f"Für Checkpoint {cp_id!r} wurde kein Verlauf gesichert."
        try:
            return True, self._read_snapshot(record, "messages_snapshot")
        except (OSError, ValueError, KeyError, VaultError) as exc:
            return False, f"Verlauf-Rewind fehlgeschlagen: {type(exc).__name__}: {exc}"


_STORES: dict[str, CheckpointStore] = {}
_STORE_LOCK = threading.RLock()


def store_for(root: Path | str | None) -> CheckpointStore:
    key = str(Path(root).resolve()) if root else "none"
    with _STORE_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = CheckpointStore(root)
            _STORES[key] = store
        return store
