"""Regressions tests fuer die Storage-/API-Haertung (siehe Findings 1-12)."""
import asyncio
import base64
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import crypto
import projects as projects_module
import server
import tools
from crypto import Vault, VaultError
from projects import ProjectStore
from providers import ModelRouter
from tools import Workspace


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


def encoded_png(color=(255, 0, 0)):
    from PIL import Image

    output = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode()


class CorruptIndexTests(unittest.TestCase):
    def _store(self, root):
        return ProjectStore(MemoryVault(), Path(root))

    def test_missing_index_is_not_a_corruption_error(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = self._store(temp)

            self.assertIsNone(store.index_error)
            self.assertEqual(store.list(), [])
            self.assertFalse((Path(temp) / "index.enc").exists())

    def test_corrupt_index_is_durable_and_blocks_all_overwrites(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = self._store(root)
            project = store.create("Wichtig", temp)
            index_file = root / "index.enc"
            damaged = store.vault.encrypt(b"{kein gueltiges JSON")
            index_file.write_bytes(damaged)

            reopened = self._store(root)

            self.assertEqual(reopened.index_error, "corrupt")
            self.assertEqual(reopened.list(), [])
            with self.assertRaises(VaultError):
                reopened.create("Ersatz", temp)
            with self.assertRaises(VaultError):
                reopened.save_messages(project["id"], [{"role": "user", "content": "x"}])
            with self.assertRaises(VaultError):
                reopened.delete(project["id"])
            self.assertEqual(index_file.read_bytes(), damaged)
            self.assertFalse((root / "index.enc.bak").exists())

    def test_index_write_keeps_backup_and_fsyncs_temp_file(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = self._store(root)
            with patch("projects.os.fsync", wraps=os.fsync) as fsync:
                first = store.create("Erstes", temp)
                self.assertFalse((root / "index.enc.bak").exists())
                store.create("Zweites", temp)

            self.assertTrue(fsync.called)
            backup = root / "index.enc.bak"
            self.assertTrue(backup.is_file())
            backed_up = json.loads(store.vault.decrypt(backup.read_bytes()).decode("utf-8"))
            self.assertEqual([item["id"] for item in backed_up], [first["id"]])
            self.assertEqual(len(store.list()), 2)
            self.assertEqual(list(root.glob("*.tmp")), [])

    def test_corrupt_project_file_is_not_reported_as_not_found(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = self._store(root)
            project = store.create("Projekt", temp)
            (root / f"{project['id']}.enc").write_bytes(
                store.vault.encrypt(b"{kaputt")
            )

            with self.assertRaises(VaultError):
                store.get(project["id"])


class RunLedgerTests(unittest.TestCase):
    def _store(self, root):
        return ProjectStore(MemoryVault(), Path(root))

    def test_trailing_partial_record_is_truncated_without_losing_events(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = self._store(root)
            project = store.create("Agent", temp)
            pid = project["id"]
            for index in range(2):
                store.append_run_event(pid, {"run_id": "r1", "event": "step", "attempt": index})
            ledger = store._runs_file(pid)
            complete = ledger.read_bytes()

            # Abgebrochener Append: nur 2 der 4 Laengenbytes sind da.
            ledger.write_bytes(complete + b"\x00\x01")
            reopened = self._store(root)
            self.assertEqual(
                [event["attempt"] for event in reopened.get_run_events(pid)],
                [0, 1],
            )
            self.assertEqual(ledger.read_bytes(), complete)

            # Abgebrochener Append mit gueltiger Laenge, aber zu kurzem Blob.
            ledger.write_bytes(complete + b"\x00\x00\x00\x20" + b"partial")
            reopened = self._store(root)
            self.assertEqual(len(reopened.get_run_events(pid)), 2)
            self.assertEqual(ledger.read_bytes(), complete)

            # Danach muss das Ledger wieder benutzbar sein.
            self.assertTrue(reopened.append_run_event(pid, {
                "run_id": "r1", "event": "step", "attempt": 2,
            }))
            self.assertEqual(
                [event["attempt"] for event in reopened.get_run_events(pid)],
                [0, 1, 2],
            )

    def test_invalid_magic_and_version_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = self._store(root)
            project = store.create("Agent", temp)
            ledger = store._runs_file(pid=project["id"])

            ledger.write_bytes(b"WRONGMAGIC" + b"\0" * 20)
            with self.assertRaises(VaultError):
                self._store(root).get_run_events(project["id"])

            ledger.write_bytes(b"IFRUN9\0" + b"\0" * 20)
            with self.assertRaises(VaultError):
                self._store(root).get_run_events(project["id"])

    def test_corruption_inside_a_record_is_not_silently_dropped(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            root = Path(temp)
            store = self._store(root)
            project = store.create("Agent", temp)
            store.append_run_event(project["id"], {"run_id": "r", "event": "step"})
            ledger = store._runs_file(project["id"])
            raw = bytearray(ledger.read_bytes())
            raw[-1] ^= 0xFF
            ledger.write_bytes(bytes(raw))

            with self.assertRaises(VaultError):
                self._store(root).get_run_events(project["id"])


class ProjectIdValidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store_dir = self.root / "store"
        with patch("projects._migrate_legacy"):
            self.store = ProjectStore(MemoryVault(), self.store_dir)
        self.project = self.store.create("Original", str(self.root))
        self.pid = self.project["id"]
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        for target, name, value in (
            (server, "projects", self.store),
            (server, "vault", MemoryVault()),
            (server, "ws", Workspace(str(self.root))),
        ):
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    def test_only_canonical_ids_reach_the_filesystem(self):
        dotted = self.pid[:6] + "." + self.pid[6:]

        self.assertTrue(ProjectStore.is_valid_pid(self.pid))
        self.assertFalse(ProjectStore.is_valid_pid(dotted))
        self.assertFalse(ProjectStore.is_valid_pid("index"))
        with self.assertRaises(ValueError):
            self.store._file(dotted)
        with self.assertRaises(ValueError):
            self.store._runs_file(dotted)

    async def test_dotted_id_route_cannot_delete_the_real_project(self):
        dotted = self.pid[:6] + "." + self.pid[6:]
        target = self.store_dir / f"{self.pid}.enc"

        response = await self.client.delete(f"/api/projects/{dotted}")

        self.assertEqual(response.status_code, 400, response.text)
        self.assertTrue(target.is_file())
        self.assertIn(self.pid, [item["id"] for item in self.store.list()])

        canonical = await self.client.delete(f"/api/projects/{self.pid}")
        self.assertEqual(canonical.status_code, 200, canonical.text)
        self.assertFalse(target.is_file())

    async def test_reserved_names_are_still_protected(self):
        index = self.store_dir / "index.enc"
        self.assertTrue(index.is_file())

        response = await self.client.delete("/api/projects/index")

        self.assertEqual(response.status_code, 400)
        self.assertTrue(index.is_file())

    async def test_project_activation_holds_the_shared_workspace_lock(self):
        observed = []
        original_get = self.store.get

        def checking_get(pid):
            observed.append(server._WORKSPACE_LOCK.locked())
            return original_get(pid)

        with patch.object(self.store, "get", checking_get):
            result = await server.project_activate(self.pid)

        self.assertEqual(result["project"]["id"], self.pid)
        self.assertEqual(observed, [True])


class ChatStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_chats_serialize_read_agent_and_final_save(self):
        state = {
            "saved": [], "inputs": [], "started": [], "agent_count": 0, "saves": [],
        }
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        class Store:
            active = None

            def get(self, _pid):
                return {"workspace": "", "messages": list(state["saved"])}

            def get_run_events(self, _pid):
                return []

            def save_messages(self, _pid, messages):
                state["saved"] = [dict(item) for item in messages]
                state["saves"].append([item.get("content") for item in messages])
                return True

        class CaptureAgent:
            def __init__(self, **_kwargs):
                state["agent_count"] += 1
                self.index = state["agent_count"]

            async def run(self, messages, _task, persist=True):
                state["started"].append(self.index)
                state["inputs"].append([item.get("content") for item in messages])
                if self.index == 1:
                    first_started.set()
                    await release_first.wait()
                answer = {"role": "assistant", "content": f"Antwort {self.index}"}
                yield {"type": "final", "text": answer["content"]}
                yield {"type": "messages", "messages": [*messages, answer]}

        async def send(text):
            response = await server.chat(server.ChatRequest(
                message=text, project_id="abcdef012345",
            ))
            async for _ in response.body_iterator:
                pass

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", CaptureAgent):
            first = asyncio.create_task(send("erste Frage"))
            await asyncio.wait_for(first_started.wait(), timeout=2)
            second = asyncio.create_task(send("zweite Frage"))
            await asyncio.sleep(0.05)

            # Der zweite Agent darf erst starten, wenn der erste gespeichert hat.
            self.assertEqual(state["started"], [1])
            release_first.set()
            await asyncio.wait_for(asyncio.gather(first, second), timeout=5)

        self.assertEqual(state["started"], [1, 2])
        second_input = state["inputs"][1]
        self.assertIn("erste Frage", second_input)
        self.assertIn("Antwort 1", second_input)
        self.assertIn("zweite Frage", second_input)
        self.assertGreaterEqual(len(state["saves"]), 2)

    async def test_chat_lock_is_released_when_stream_is_closed(self):
        class Store:
            active = None

            def get(self, _pid):
                return {"workspace": "", "messages": []}

            def get_run_events(self, _pid):
                return []

            def save_messages(self, _pid, _messages):
                return True

        class PartialAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, _messages, _task, persist=True):
                yield {"type": "content", "text": "Teil"}
                await asyncio.sleep(60)

        pid = "00ff00ff00ff"
        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", PartialAgent):
            response = await server.chat(server.ChatRequest(
                message="frage", project_id=pid,
            ))
            stream = response.body_iterator
            await stream.__anext__()
            await stream.aclose()

            lock = server._chat_lock(pid)
            await asyncio.wait_for(lock.acquire(), timeout=1)
            lock.release()

    async def test_message_history_is_bounded(self):
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp))
            project = store.create("Grenzen", temp)
            messages = [
                {"role": "user", "content": f"Nachricht {index}"}
                for index in range(projects_module.MAX_STORED_MESSAGES + 50)
            ]

            self.assertTrue(store.save_messages(project["id"], messages))
            saved = store.get(project["id"])["messages"]

            self.assertLessEqual(len(saved), projects_module.MAX_STORED_MESSAGES)
            self.assertEqual(saved[-1]["content"], f"Nachricht {len(messages) - 1}")

            huge = [{"role": "user", "content": "x" * 8_000_000}]
            self.assertTrue(store.save_messages(project["id"], huge))
            trimmed = store.get(project["id"])["messages"][0]
            self.assertLessEqual(
                projects_module.ProjectStore._serialized_size([trimmed]),
                projects_module.MAX_STORED_MESSAGES_BYTES,
            )
            self.assertNotIn("images", trimmed)

    async def test_only_latest_two_history_images_are_pil_decoded(self):
        images = [encoded_png((index * 20, 0, 0)) for index in range(4)]
        validated = []

        class Store:
            active = None

            def get(self, _pid):
                return {
                    "workspace": "",
                    "messages": [
                        {"role": "user", "content": f"Bild {index}", "images": [image]}
                        for index, image in enumerate(images)
                    ],
                }

            def get_run_events(self, _pid):
                return []

            def save_messages(self, _pid, _messages):
                return True

        class CaptureAgent:
            def __init__(self, **_kwargs):
                pass

            async def run(self, messages, _task, persist=True):
                yield {"type": "final", "text": "ok"}
                yield {"type": "messages", "messages": messages}

        def fake_validate(data, _mime):
            validated.append(data)
            return data

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "_model_supports_local_vision", new=AsyncMock(return_value=True)), \
                patch.object(server, "Agent", CaptureAgent), \
                patch.object(server, "validate_image", side_effect=fake_validate):
            response = await server.chat(server.ChatRequest(
                message="weiter", project_id="abcdabcdabcd",
            ))
            async for _ in response.body_iterator:
                pass

        self.assertEqual(validated, images[-2:])


class ApiLimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        override = patch.object(server, "ws", Workspace(str(self.root)))
        override.start()
        self.addCleanup(override.stop)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    async def test_file_read_accepts_files_over_four_megabytes(self):
        payload = b"x" * (5 * 1024 * 1024 + 1)
        (self.root / "gross.txt").write_bytes(payload)

        response = await self.client.get("/api/file", params={"path": "gross.txt"})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["content"]), len(payload))

    async def test_file_read_rejects_files_over_configured_cap(self):
        (self.root / "gross.txt").write_bytes(b"x" * 17)
        with patch.object(server, "MAX_READ_BYTES", 16):
            response = await self.client.get("/api/file", params={"path": "gross.txt"})
        self.assertEqual(response.status_code, 413)

    async def test_editor_can_save_files_over_agent_tool_block_limit(self):
        content = "x" * (5 * 1024 * 1024 + 1)
        response = await self.client.post(
            "/api/file", json={"path": "large.txt", "content": content},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((self.root / "large.txt").stat().st_size, len(content))

    async def test_tree_all_calls_full_tree_with_explicit_limits(self):
        captured = {}

        def fake_full_tree(ws, max_depth=12, max_nodes=4000):
            captured.update(ws=ws, max_depth=max_depth, max_nodes=max_nodes)
            return [{"name": "deep.md"}]

        with patch.object(tools, "full_tree", fake_full_tree, create=True):
            response = await self.client.get("/api/tree/all")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(captured["max_depth"], 12)
        self.assertEqual(captured["max_nodes"], 4000)
        self.assertIn("deep.md", response.text)

    async def test_lab_control_only_forwards_known_fields(self):
        captured = []

        def fake_tool(**kwargs):
            captured.append(kwargs)
            return "ok"

        with patch("tools.lab_control_tool", side_effect=fake_tool):
            rejected = await self.client.post("/api/lab/control", json={
                "action": "sessions", "__import__": "os",
            })
            accepted = await self.client.post("/api/lab/control", json={
                "action": "sessions", "token": "abc", "since": 3,
                "depth": 5,
            })

        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0], {
            "action": "sessions", "token": "abc", "since": 3, "depth": 5,
        })


class CryptoKeystoreTests(unittest.TestCase):
    def test_import_does_not_crash_on_malformed_keystore(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "keystore.bin").write_bytes(b"kein gueltiger keystore")

            vault = Vault(key_dir=root)

            self.assertTrue(vault.keystore_error)
            self.assertFalse(vault.available)

    def test_iteration_count_from_keystore_is_clamped(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            body = (
                os.urandom(crypto.SALT_LEN)
                + (999_999_999).to_bytes(4, "big")
                + b"x" * (crypto.NONCE_LEN + crypto.KEY_LEN + 16)
            )
            raw = crypto.MAGIC + bytes([crypto.VERSION, crypto.FLAG_PASSWORD]) + body
            (root / "keystore.bin").write_bytes(raw)

            vault = Vault(key_dir=root)

            self.assertIsNone(vault.keystore_error)
            self.assertLessEqual(vault._iterations, crypto.MAX_KDF_ITERATIONS)
            self.assertGreaterEqual(vault._iterations, crypto.MIN_KDF_ITERATIONS)

    def test_keystore_save_uses_backup_and_fsync(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault = Vault(key_dir=root)
            # Der erste Start erzeugt die Keystore-Datei. Das Backup muss beim
            # spaeteren Setzen des Passworts aus dieser bestehenden Datei
            # entstehen - ein allererster Schreibvorgang hat nichts zu sichern.
            self.assertTrue((root / "keystore.bin").is_file())
            with patch("crypto.os.fsync", wraps=os.fsync) as fsync:
                vault.set_password("geheimnis")

            self.assertTrue(fsync.called)
            self.assertTrue((root / "keystore.bin").is_file())
            self.assertTrue((root / "keystore.bin.bak").is_file())
            self.assertEqual(list(root.glob("*.tmp")), [])


class ProviderSuffixTests(unittest.IsolatedAsyncioTestCase):
    async def test_client_suffix_cannot_bypass_the_configured_model_check(self):
        venice = "cognitivecomputations/dolphin-mistral-24b-venice-edition:free"
        calls = []

        class Ollama:
            async def models(self):
                return []

        class Store:
            def all(self):
                return [{
                    "id": "openrouter", "name": "OpenRouter", "enabled": True,
                    "uncensored": True, "base_url": "https://openrouter.ai/api/v1",
                    "model": venice,
                }]

        class FakeApi:
            def __init__(self, _provider):
                pass

            async def stream_chat(self, model, **_kwargs):
                calls.append(model)
                yield {"kind": "content", "text": "sollte nicht laufen"}

        with patch("providers.OpenAICompatibleClient", FakeApi):
            router = ModelRouter(Ollama(), Store())
            wrong_suffix = [
                event async for event in router.stream_chat(
                    "openrouter::anderes-modell", messages=[], tools=[{"type": "function"}],
                )
            ]
            correct_suffix = [
                event async for event in router.stream_chat(
                    f"openrouter::{venice}", messages=[], tools=[{"type": "function"}],
                )
            ]

        self.assertEqual(calls, [])
        self.assertEqual(wrong_suffix[0]["kind"], "error")
        self.assertIn("konfigurierten Provider-Modell", wrong_suffix[0]["message"])
        self.assertEqual(correct_suffix[0]["kind"], "error")
        self.assertIn("Chat-only", correct_suffix[0]["message"])


class EventStreamHeaderTests(unittest.IsolatedAsyncioTestCase):
    async def _first_frame(self, last_event_id):
        response = await server.rea_events(since=0, last_event_id=last_event_id)
        stream = response.body_iterator
        try:
            return await asyncio.wait_for(stream.__anext__(), timeout=5)
        finally:
            await stream.aclose()

    async def test_oversized_last_event_id_is_ignored(self):
        frame = await self._first_frame("9" * 5000)
        self.assertTrue(frame.startswith("id: 0\n"), frame[:80])

    async def test_small_last_event_id_is_still_honoured(self):
        frame = await self._first_frame("42")
        self.assertTrue(frame.startswith("id: 42\n"), frame[:80])


if __name__ == "__main__":
    unittest.main()
