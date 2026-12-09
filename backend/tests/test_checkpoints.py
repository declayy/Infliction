"""Tests fuer Checkpoints und Rewind."""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import checkpoints
import crypto
from checkpoints import CheckpointStore, sha256_text
from crypto import Vault
from tools import TOOL_SCHEMAS, Workspace, checkpoint_tool, take_ui_action


class CheckpointTests(unittest.TestCase):
    def test_checkpoint_tool_schema_exposes_backup_verification(self):
        schema = next(
            item["function"] for item in TOOL_SCHEMAS
            if item.get("function", {}).get("name") == "checkpoint_tool"
        )

        self.assertIn("verify", schema["parameters"]["properties"]["action"]["enum"])

    def test_workspace_write_creates_rewindable_checkpoint_before_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original = True\n", encoding="utf-8")
            original_bytes = target.read_bytes()
            store = CheckpointStore(root, Vault(root / ".keys"))
            ws = Workspace(root)

            with patch.object(checkpoints, "store_for", return_value=store):
                result = ws.write_file("main.py", "changed = True\n")

            records = store.list("main.py")
            self.assertEqual(len(records), 1)
            self.assertIn(records[0]["id"], result)
            ok, text = store.rewind_file(records[0]["id"])
            self.assertTrue(ok, text)
            self.assertEqual(target.read_text(encoding="utf-8"), "original = True\n")

    def test_workspace_create_file_checkpoint_rewind_removes_created_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = CheckpointStore(root, Vault(root / ".keys"))
            ws = Workspace(root)

            with patch.object(checkpoints, "store_for", return_value=store):
                result = ws.create_file("nested/new.txt", "created\n")

            records = store.list("nested/new.txt")
            self.assertEqual(len(records), 1)
            self.assertIn(records[0]["id"], result)
            ok, text = store.rewind_file(records[0]["id"])
            self.assertTrue(ok, text)
            self.assertFalse((root / "nested" / "new.txt").exists())
            self.assertFalse((root / "nested").exists())

    def test_create_checkpoint_will_not_delete_file_changed_after_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "new.txt"
            store = CheckpointStore(root, Vault(root / ".keys"))
            ws = Workspace(root)

            with patch.object(checkpoints, "store_for", return_value=store):
                ws.create_file("new.txt", "agent output\n")
            record = store.list("new.txt")[0]
            target.write_text("user changes\n", encoding="utf-8")

            ok, text = store.rewind_file(record["id"])

            self.assertFalse(ok)
            self.assertIn("geändert", text)
            self.assertEqual(target.read_text(encoding="utf-8"), "user changes\n")

    def test_directory_rename_checkpoints_restore_source_and_remove_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "folder"
            (folder / "nested").mkdir(parents=True)
            (folder / "nested" / "file.txt").write_bytes(b"payload\r\n")
            store = CheckpointStore(root, Vault(root / ".keys"))
            ws = Workspace(root)

            with patch.object(checkpoints, "store_for", return_value=store):
                result = ws.rename_path("folder", "moved")

            self.assertIn("Checkpoint-ID:", result)
            destination_checkpoint = store.list("moved")[0]
            source_checkpoint = store.list("folder")[0]
            ok, text = store.rewind_file(destination_checkpoint["id"])
            self.assertTrue(ok, text)
            ok, text = store.rewind_file(source_checkpoint["id"])
            self.assertTrue(ok, text)
            self.assertFalse((root / "moved").exists())
            self.assertEqual((folder / "nested" / "file.txt").read_bytes(), b"payload\r\n")

    def test_workspace_write_aborts_when_checkpoint_cannot_be_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original = True\n", encoding="utf-8")
            ws = Workspace(root)
            unavailable = type("UnavailableStore", (), {
                "snapshot_file": lambda self, path, **kwargs: None,
            })()

            with patch.object(checkpoints, "store_for", return_value=unavailable):
                with self.assertRaisesRegex(Exception, "Checkpoint"):
                    ws.write_file("main.py", "changed = True\n")

            self.assertEqual(target.read_text(encoding="utf-8"), "original = True\n")

    def test_workspace_write_rewind_preserves_later_external_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original = True\n", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))
            ws = Workspace(root)

            with patch.object(checkpoints, "store_for", return_value=store):
                ws.write_file("main.py", "agent = True\n")
            record = store.list("main.py")[0]
            target.write_text("external = True\n", encoding="utf-8")

            ok, text = store.rewind_file(record["id"])

            self.assertFalse(ok)
            self.assertIn("geändert", text)
            self.assertEqual(target.read_text(encoding="utf-8"), "external = True\n")

    def test_rewind_restores_text_file_with_original_crlf_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "lines.txt"
            original = b"first\r\nsecond\r\n"
            target.write_bytes(original)
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("lines.txt")
            self.assertIsNotNone(record)
            target.write_bytes(b"changed\n")

            ok, text = store.rewind_file(record["id"])

            self.assertTrue(ok, text)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(record["sha256"], hashlib.sha256(original).hexdigest())

    def test_snapshot_and_rewind_restores_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original = True\n", encoding="utf-8")
            original_bytes = target.read_bytes()
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)
            record = store.snapshot_file("main.py", tool="write_file")
            self.assertIsNotNone(record)
            self.assertEqual(
                record["sha256"],
                hashlib.sha256(original_bytes).hexdigest(),
            )
            self.assertTrue(record["encrypted"])
            self.assertTrue((root / record["snapshot"]).read_bytes().startswith(b"INFLCTN1"))

            target.write_text("changed = True\n", encoding="utf-8")
            ok, text = store.rewind_file(record["id"])
            self.assertTrue(ok)
            self.assertEqual(target.read_text(encoding="utf-8"), "original = True\n")
            self.assertIn(record["id"], text)

    def test_backup_verification_restores_in_isolated_workspace_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_bytes(b"original\r\n")
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("main.py", tool="write_file")
            self.assertIsNotNone(record)
            target.write_bytes(b"current user data\n")

            ok, text = store.verify_checkpoint(record["id"])

            self.assertTrue(ok, text)
            self.assertIn("isolierter Rewind", text)
            self.assertEqual(target.read_bytes(), b"current user data\n")

    def test_backup_verification_detects_corrupt_encrypted_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original\n", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("main.py", tool="write_file")
            self.assertIsNotNone(record)
            (root / record["snapshot"]).write_bytes(b"corrupt snapshot")

            ok, text = store.verify_checkpoint(record["id"])

            self.assertFalse(ok)
            self.assertIn("Verifikation", text)

    def test_backup_verification_reconstructs_directory_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "src"
            (folder / "nested").mkdir(parents=True)
            (folder / "nested" / "item.bin").write_bytes(b"original\x00data")
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("src", tool="copy_tool")
            self.assertIsNotNone(record)
            (folder / "nested" / "item.bin").write_bytes(b"current data")
            (folder / "new.txt").write_text("leave untouched", encoding="utf-8")

            ok, text = store.verify_checkpoint(record["id"])

            self.assertTrue(ok, text)
            self.assertEqual((folder / "nested" / "item.bin").read_bytes(), b"current data")
            self.assertEqual((folder / "new.txt").read_text(encoding="utf-8"), "leave untouched")

    def test_backup_verification_accepts_missing_path_checkpoint_without_writing_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("new/nested/item.txt", tool="create_file")
            self.assertIsNotNone(record)
            target = root / "new" / "nested" / "item.txt"
            target.parent.mkdir(parents=True)
            target.write_text("current", encoding="utf-8")

            ok, text = store.verify_checkpoint(record["id"])

            self.assertTrue(ok, text)
            self.assertEqual(target.read_text(encoding="utf-8"), "current")

    def test_checkpoint_tool_verify_action_uses_isolated_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("before\n", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("main.py", tool="write_file")
            target.write_text("after\n", encoding="utf-8")

            with patch("checkpoints.store_for", return_value=store):
                ok, text = checkpoint_tool(
                    Workspace(root), context=None, action="verify",
                    checkpoint_id=record["id"],
                )

            self.assertTrue(ok, text)
            self.assertIn("isolierter Rewind", text)
            self.assertEqual(target.read_text(encoding="utf-8"), "after\n")

    def test_snapshot_is_not_reported_successful_when_index_commit_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original = True\n", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))

            with patch.object(Path, "replace", side_effect=OSError("disk full")):
                record = store.snapshot_file("main.py", tool="write_file")

            self.assertIsNone(record)
            self.assertEqual(store.list(), [])
            self.assertEqual(list((root / checkpoints.SNAP_DIR).glob("*.enc")), [])

    def test_snapshot_write_failure_leaves_no_partial_orphan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("original", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))
            original_replace = Path.replace

            def fail_snapshot_replace(source, destination):
                if Path(destination).suffix == ".enc":
                    raise OSError("disk full")
                return original_replace(source, destination)

            with patch.object(Path, "replace", fail_snapshot_replace):
                record = store.snapshot_file("main.py")

            self.assertIsNone(record)
            self.assertEqual(store.list(), [])
            snapshot_dir = root / checkpoints.SNAP_DIR
            self.assertEqual(list(snapshot_dir.glob("*.enc")), [])
            self.assertEqual(list(snapshot_dir.glob("*.tmp")), [])

    def test_large_single_file_is_refused_before_checkpoint_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "large.bin").write_bytes(b"12345")
            store = CheckpointStore(root, Vault(root / ".keys"))

            with patch.object(checkpoints, "MAX_SNAPSHOT_BYTES", 4):
                record = store.snapshot_file("large.bin")

            self.assertIsNone(record)
            self.assertEqual(store.list(), [])
            self.assertFalse((root / checkpoints.SNAP_DIR).exists())

    def test_checkpoint_storage_budget_evicts_oldest_committed_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("a" * 256, encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))
            first = store.snapshot_file("main.py")
            self.assertIsNotNone(first)
            target.write_text("b" * 256, encoding="utf-8")

            with patch.object(
                    checkpoints, "MAX_CHECKPOINT_STORAGE_BYTES",
                    first["snapshot_bytes"] * 2 - 1):
                second = store.snapshot_file("main.py")

            self.assertIsNotNone(second)
            self.assertEqual([row["id"] for row in store.list()], [second["id"]])
            self.assertFalse((root / first["snapshot"]).exists())
            self.assertTrue((root / second["snapshot"]).is_file())

    def test_checkpoint_retention_removes_evicted_snapshot_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            target.write_text("version 0", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))

            with patch.object(checkpoints, "MAX_CHECKPOINTS", 2):
                for version in range(3):
                    target.write_text(f"version {version}", encoding="utf-8")
                    record = store.snapshot_file("main.py", tool="write_file")
                    self.assertIsNotNone(record)

            self.assertEqual(len(store.list()), 2)
            self.assertEqual(len(list((root / checkpoints.SNAP_DIR).glob("*.enc"))), 2)

    def test_failed_retention_commit_keeps_evicted_checkpoint_and_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            store = CheckpointStore(root, Vault(root / ".keys"))

            with patch.object(checkpoints, "MAX_CHECKPOINTS", 1):
                target.write_text("first", encoding="utf-8")
                first = store.snapshot_file("main.py", tool="write_file")
                target.write_text("second", encoding="utf-8")
                with patch.object(Path, "replace", side_effect=OSError("disk full")):
                    failed = store.snapshot_file("main.py", tool="write_file")

            self.assertIsNone(failed)
            self.assertEqual([row["id"] for row in store.list()], [first["id"]])
            self.assertTrue((root / first["snapshot"]).is_file())
            self.assertEqual(len(list((root / checkpoints.SNAP_DIR).glob("*.enc"))), 1)

    def test_rewind_keeps_lf_line_endings_on_windows(self):
        """Runde 22: Path.write_text() macht aus LF auf Windows CRLF."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "main.py"
            # Wie tools._atomic_write_text(newline=""): LF bleiben LF.
            with target.open("w", encoding="utf-8", newline="") as handle:
                handle.write("a\nb\n")
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)
            record = store.snapshot_file("main.py", tool="write_file")
            self.assertIsNotNone(record)

            target.write_text("changed\n", encoding="utf-8", newline="")
            ok, text = store.rewind_file(record["id"])
            self.assertTrue(ok, text)
            self.assertEqual(target.read_bytes(), b"a\nb\n")
            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), record["sha256"])

    def test_snapshot_and_rewind_preserves_binary_bytes(self):
        """Runde 17: Binärdateien müssen bytegenau gesichert werden.

        `errors="replace"` erzeugte U+FFFD, ein SHA über den verfälschten Text
        und beim Rewind irreversiblen Datenverlust.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "img.bin"
            original = b"\x89PNG\r\n\x1a\n\x00\xff\xfe\x80binary\x00"
            target.write_bytes(original)
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)
            record = store.snapshot_file("img.bin", tool="write_file")
            self.assertIsNotNone(record)
            self.assertEqual(record["sha256"], hashlib.sha256(original).hexdigest())
            target.write_bytes(b"changed")
            ok, text = store.rewind_file(record["id"])
            self.assertTrue(ok, text)
            self.assertEqual(target.read_bytes(), original)

    def test_snapshot_and_rewind_restores_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ordner"
            (folder / "sub").mkdir(parents=True)
            (folder / "a.txt").write_text("alpha", encoding="utf-8")
            (folder / "sub" / "b.bin").write_bytes(b"\x00\x01\x02")
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)

            record = store.snapshot_file("ordner", tool="delete_path")
            self.assertIsNotNone(record)
            self.assertEqual(record["kind"], "dir")
            shutil.rmtree(folder)
            ok, _ = store.rewind_file(record["id"])
            self.assertTrue(ok)
            self.assertEqual((folder / "a.txt").read_text(encoding="utf-8"), "alpha")
            self.assertEqual((folder / "sub" / "b.bin").read_bytes(), b"\x00\x01\x02")

    def test_directory_rewind_removes_files_created_after_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ordner"
            folder.mkdir()
            (folder / "original.txt").write_text("original", encoding="utf-8")
            (folder / "empty-dir").mkdir()
            store = CheckpointStore(root, Vault(root / ".keys"))
            record = store.snapshot_file("ordner", tool="write_file")
            (folder / "new.txt").write_text("new", encoding="utf-8")

            ok, text = store.rewind_file(record["id"])

            self.assertTrue(ok, text)
            self.assertTrue((folder / "original.txt").is_file())
            self.assertFalse((folder / "new.txt").exists())
            self.assertTrue((folder / "empty-dir").is_dir())

    def test_directory_snapshot_refuses_silent_file_count_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ordner"
            folder.mkdir()
            for name in ("a.txt", "b.txt", "c.txt"):
                (folder / name).write_text(name, encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))

            with patch.object(checkpoints, "MAX_SNAPSHOT_FILES", 2, create=True):
                record = store.snapshot_file("ordner", tool="delete_path")

            self.assertIsNone(record)
            self.assertEqual(store.list(), [])
            self.assertEqual(list((root / checkpoints.SNAP_DIR).glob("*.enc")), [])

    def test_directory_snapshot_refuses_symlinks_instead_of_following_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ordner"
            folder.mkdir()
            (folder / "linked.txt").write_text("external target", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))

            original_is_symlink = Path.is_symlink
            with patch.object(Path, "is_symlink", autospec=True) as is_symlink:
                is_symlink.side_effect = lambda path: (
                    path.name == "linked.txt" or original_is_symlink(path)
                )
                record = store.snapshot_file("ordner", tool="delete_path")

            self.assertIsNone(record)
            self.assertEqual(store.list(), [])
            self.assertEqual(list((root / checkpoints.SNAP_DIR).glob("*.enc")), [])

    def test_deduplicates_identical_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("x=1\n", encoding="utf-8")
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)
            first = store.snapshot_file("a.py")
            second = store.snapshot_file("a.py")
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(len(store.list()), 1)

    def test_rewind_unknown_id_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp), Vault(Path(tmp) / ".keys"))
            ok, text = store.rewind_file("unknown")
            self.assertFalse(ok)
            self.assertIn("nicht gefunden", text)

    def test_tampered_snapshot_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.py"
            target.write_text("safe\n", encoding="utf-8")
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)
            record = store.snapshot_file("a.py")
            snap = root / record["snapshot"]
            snap.write_bytes(vault.encrypt_text("evil\n"))
            ok, text = store.rewind_file(record["id"])
            self.assertFalse(ok)
            self.assertIn("Pruefsumme", text)

    def test_path_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = Path(tmp).parent / "outside_checkpoint_test.py"
            outside.write_text("secret\n", encoding="utf-8")
            try:
                store = CheckpointStore(root, Vault(root / ".keys"))
                self.assertIsNone(store.snapshot_file("../outside_checkpoint_test.py"))
            finally:
                outside.unlink(missing_ok=True)

    def test_internal_checkpoint_state_cannot_be_snapshotted_or_rewound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / checkpoints.META_REL
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("[]", encoding="utf-8")
            store = CheckpointStore(root, Vault(root / ".keys"))

            self.assertIsNone(store.snapshot_file(checkpoints.META_REL.as_posix()))
            self.assertIsNone(store.snapshot_file("."))
            record = {
                "id": "internal", "path": checkpoints.META_REL.as_posix(),
                "kind": "file", "sha256": sha256_text("[]"),
                "snapshot": ".infliction/snapshots/internal.enc", "encrypted": True,
            }
            store._records.append(record)
            ok, text = store.rewind_file("internal")
            self.assertFalse(ok)
            self.assertIn("interner Checkpoint-Pfad", text)

    def test_snapshot_reader_rejects_paths_outside_snapshot_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = CheckpointStore(root, Vault(root / ".keys"))

            with self.assertRaisesRegex(ValueError, "Snapshotpfad"):
                store._read_snapshot({"snapshot": "README.md"})

    def test_store_without_injected_vault_shares_unlocked_ui_key(self):
        """Der Produktionspfad nutzt store_for() ohne Vault-Parameter."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keys = root / ".keys"
            server_vault = Vault(keys)
            server_vault.set_password("geheimnis")
            target = root / "a.py"
            target.write_text("alt = 1\n", encoding="utf-8")

            with patch("crypto.default_key_dir", return_value=keys):
                self.assertTrue(server_vault.unlock("geheimnis"))
                store = CheckpointStore(root)
                record = store.snapshot_file("a.py", tool="write_file")
                self.assertIsNotNone(record)
                target.write_text("neu = 2\n", encoding="utf-8")
                ok, text = store.rewind_file(record["id"])
                self.assertTrue(ok, text)
                self.assertEqual(target.read_text(encoding="utf-8"), "alt = 1\n")

    def test_cached_vault_recovers_after_password_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keys = root / ".keys"
            server_vault = Vault(keys)
            server_vault.set_password("geheimnis")
            target = root / "a.py"
            target.write_text("alt = 1\n", encoding="utf-8")

            with patch("crypto.default_key_dir", return_value=keys), \
                    patch.dict(crypto._UNLOCKED_KEYS, {}, clear=True):
                store = CheckpointStore(root)
                self.assertIsNone(store.snapshot_file("a.py", tool="write_file"))
                server_vault.unlock("geheimnis")
                server_vault.remove_password()
                record = store.snapshot_file("a.py", tool="write_file")
                self.assertIsNotNone(record)
                target.write_text("neu = 2\n", encoding="utf-8")
                ok, text = store.rewind_file(record["id"])
                self.assertTrue(ok, text)
                self.assertEqual(target.read_text(encoding="utf-8"), "alt = 1\n")

    def test_non_dict_snapshot_payload_is_rejected_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = Vault(root / ".keys")
            store = CheckpointStore(root, vault)
            snapshot = root / ".infliction" / "snapshots" / "list.enc"
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            snapshot.write_bytes(vault.encrypt_text("[]"))
            record = {
                "id": "list", "path": "a.py", "kind": "file",
                "sha256": sha256_text("etwas anderes"),
                "snapshot": ".infliction/snapshots/list.enc", "encrypted": True,
            }
            store._records.append(record)
            ok, text = store.rewind_file("list")
            self.assertFalse(ok)
            self.assertIn("Pruefsumme", text)

    def test_locked_rewind_returns_message_instead_of_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = Vault(root / ".keys")
            vault.set_password("geheimnis")
            record = {
                "id": "cp1", "path": "a.py", "kind": "file",
                "sha256": sha256_text("x"), "snapshot": ".infliction/snapshots/cp1.enc",
                "encrypted": True,
            }
            snap = root / record["snapshot"]
            snap.parent.mkdir(parents=True, exist_ok=True)
            snap.write_bytes(b"INFLCTN1")
            with patch.dict(crypto._UNLOCKED_KEYS, {}, clear=True):
                store = CheckpointStore(root, Vault(root / ".keys", create=False))
                store._records.append(record)
                ok, text = store.rewind_file("cp1")
            self.assertFalse(ok)
            self.assertIn("Vault ist gesperrt", text)

    def test_tool_lists_and_emits_ui_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("x=1\n", encoding="utf-8")
            ws = Workspace(root)
            store = CheckpointStore(root, Vault(root / ".keys"))
            ctx = type("Ctx", (), {})()
            with patch.object(checkpoints, "store_for", return_value=store):
                ok, text = checkpoint_tool(ws, context=ctx, action="snapshot", path="a.py")
                self.assertTrue(ok)
                clean, action = take_ui_action(text)
                self.assertEqual(action["action"], "checkpoint_created")
                self.assertNotIn("__infliction_ui__", clean)
                ok, text = checkpoint_tool(ws, context=ctx, action="list")
                self.assertTrue(ok)
                clean, action = take_ui_action(text)
                self.assertEqual(action["action"], "show_checkpoints")
                self.assertEqual(len(action["args"]["checkpoints"]), 1)


if __name__ == "__main__":
    unittest.main()
