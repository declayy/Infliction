import asyncio
import json
import sys
import tempfile
import unittest
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from tools import Workspace
from projects import ProjectStore


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


class ServerStartupTests(unittest.TestCase):
    def test_smoke_test_exits_after_initialization_before_listening(self):
        with patch.object(server.sys, "argv", ["server.py", "--infliction-smoke-test"]), \
                patch.dict(os.environ, {"INFLICTION_SMOKE_TEST": "1"}), \
                patch("reverse_toolkit.bundled_runtime_check", return_value='{"success":true,"missing":[]}'), \
                patch("project_intelligence.call_graph_runtime_check", return_value=(True, "2.9.0")), \
                patch("lua_bridge.LuaBridge.run", return_value={"result": 42}) as lua_smoke, \
                patch("uvicorn.run") as run:
            with self.assertRaises(SystemExit) as result:
                server.main()

        self.assertEqual(result.exception.code, 0)
        lua_smoke.assert_called_once_with("return 40 + 2")
        run.assert_not_called()

    def test_smoke_test_fails_when_packaged_lua_runtime_is_missing(self):
        with patch.object(server.sys, "argv", ["server.py", "--infliction-smoke-test"]), \
                patch.dict(os.environ, {"INFLICTION_SMOKE_TEST": "1"}), \
                patch("reverse_toolkit.bundled_runtime_check", return_value='{"success":true,"missing":[]}'), \
                patch("project_intelligence.call_graph_runtime_check", return_value=(True, "2.9.0")), \
                patch("lua_bridge.LuaBridge.run", side_effect=RuntimeError("missing lupa")), \
                patch("uvicorn.run") as run:
            with self.assertRaises(SystemExit) as result:
                server.main()

        self.assertEqual(result.exception.code, 1)
        run.assert_not_called()

    def test_smoke_test_fails_when_packaged_call_graph_provider_is_missing(self):
        with patch.object(server.sys, "argv", ["server.py", "--infliction-smoke-test"]), \
                patch.dict(os.environ, {"INFLICTION_SMOKE_TEST": "1"}), \
                patch("reverse_toolkit.bundled_runtime_check", return_value='{"success":true,"missing":[]}'), \
                patch("project_intelligence.call_graph_runtime_check", return_value=(False, "missing Pyan3")), \
                patch("uvicorn.run") as run:
            with self.assertRaises(SystemExit) as result:
                server.main()

        self.assertEqual(result.exception.code, 1)
        run.assert_not_called()

    def test_smoke_test_fails_when_packaged_analysis_components_are_missing(self):
        with patch.object(server.sys, "argv", ["server.py", "--infliction-smoke-test"]), \
                patch.dict(os.environ, {"INFLICTION_SMOKE_TEST": "1"}), \
                patch("reverse_toolkit.bundled_runtime_check", return_value=(
                    '{"success":false,"missing":["floss","dnlib"]}'
                )), patch("uvicorn.run") as run:
            with self.assertRaises(SystemExit) as result:
                server.main()

        self.assertEqual(result.exception.code, 1)
        run.assert_not_called()

    def test_main_binds_uvicorn_to_the_port_selected_by_electron(self):
        def register_startup(_event):
            return lambda handler: handler

        with patch.object(server.sys, "argv", ["server.py"]), \
                patch.dict(os.environ, {"INFLICTION_PORT": "19432"}), \
                patch.object(server.app, "on_event", side_effect=register_startup), \
                patch("uvicorn.Server") as run:
            server.main()

        config = run.call_args.args[0]
        self.assertEqual(config.app, server.app)
        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, 19432)
        run.return_value.run.assert_called_once_with()

    def test_shutdown_closes_owned_browser_and_mcp_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            project_root = Path(temp) / "prior-project"
            project_root.mkdir()
            with patch("browser_control.reset_browser") as reset_browser, \
                    patch("debug_adapter.DEBUG_ADAPTER_MANAGER.close_all", return_value=2) as close_dap, \
                    patch("mcp_client.MCP_MANAGER.close_all") as close_mcp, \
                    patch("llama_cpp_runtime.LLAMA_CPP_RUNTIME.stop", return_value={"stopped": False}) as stop_chat, \
                    patch("llama_cpp_runtime.LLAMA_CPP_RERANK_RUNTIME.stop", return_value={"stopped": False}) as stop_reranker, \
                    patch("server.projects.list", return_value=[{"workspace": str(project_root)}]), \
                    patch("platform_tools.shutdown_tracked_processes", return_value=["123"]) as close_tracked:
                asyncio.run(server.shutdown_owned_processes())

        reset_browser.assert_called_once_with()
        close_dap.assert_called_once_with()
        close_mcp.assert_called_once_with()
        stop_chat.assert_called_once_with()
        stop_reranker.assert_called_once_with()
        checked_roots = {call.args[0].root for call in close_tracked.call_args_list}
        self.assertIn(Path(server.ws.root).resolve(), checked_roots)
        self.assertIn(project_root.resolve(), checked_roots)


class FileApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        self.workspace_patch = patch.object(server, "ws", Workspace(str(self.root)))
        self.workspace_patch.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.workspace_patch.stop()
        self.temp.cleanup()

    async def test_shutdown_endpoint_requires_instance_token_and_stops_server(self):
        fake_server = SimpleNamespace(should_exit=False)
        with patch.object(server, "INSTANCE_TOKEN", "private-instance-token"), \
                patch.object(server, "_UVICORN_SERVER", fake_server):
            rejected = await self.client.post("/api/shutdown")
            accepted = await self.client.post(
                "/api/shutdown",
                headers={"X-Infliction-Shutdown": "private-instance-token"},
            )

        self.assertEqual(rejected.status_code, 404)
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(fake_server.should_exit)

    async def test_memory_pressure_endpoint_delegates_handling_without_blocking(self):
        expected = {"handled": False, "actions": [], "reason": "kein Speicherdruck"}
        with patch.object(server, "handle_memory_pressure", return_value=expected) as handler:
            response = await self.client.post("/api/memory-pressure/handle")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        handler.assert_called_once_with()

    async def test_health_liveness_does_not_wait_for_the_local_model_service(self):
        with patch.object(
            server.ollama, "available",
            side_effect=AssertionError("liveness must not probe Ollama"),
        ):
            response = await self.client.get("/api/health")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["workspace"], str(self.root))
        self.assertNotIn("ollama", response.json())

    async def test_offline_inference_rejects_a_remote_ollama_endpoint(self):
        with patch.object(server.ollama, "base_url", "https://ollama.example"), \
                patch.object(server.provider_store, "all", side_effect=AssertionError(
                    "offline inference must not load cloud provider settings"
                )):
            response = await self.client.post("/api/chat", json={
                "message": "hello", "offline_inference": True,
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("lokalen Ollama-Endpunkt", response.json()["detail"])

    async def test_custom_local_model_must_be_installed_and_explicitly_approved(self):
        model_id = "custom/abliterated-coder:Q6_K"

        class LocalCatalog:
            def __init__(self):
                self.rows = []

            def local_models(self):
                return list(self.rows)

            def save_local_model(self, model_id, label, *, uncensored_confirmed, tool_calling=False):
                if not uncensored_confirmed:
                    raise server.ProviderError("confirmation required")
                item = {"id": model_id, "label": label, "enabled": True,
                        "uncensored": True, "tool_calling": tool_calling}
                self.rows = [row for row in self.rows if row["id"] != model_id] + [item]
                return item

            def delete_local_model(self, model_id):
                previous = len(self.rows)
                self.rows = [row for row in self.rows if row["id"] != model_id]
                return len(self.rows) != previous

        catalog = LocalCatalog()
        with patch.object(server, "provider_store", catalog), \
                patch.object(server.ollama, "models", return_value=[{"id": model_id, "name": model_id}]), \
                patch.object(server.ollama, "model_capabilities", return_value={"completion", "tools"}), \
                patch.object(server.ollama, "model_template_info", return_value={
                    "available": True, "supports_tools": True, "sha256": "a" * 64,
                }):
            rejected = await self.client.post("/api/local-models", json={
                "model_id": model_id, "label": "Custom", "uncensored_confirmed": False,
            })
            accepted = await self.client.post("/api/local-models", json={
                "model_id": model_id, "label": "Custom Q6",
                "uncensored_confirmed": True, "tool_calling": True,
            })
            absent = await self.client.post("/api/local-models", json={
                "model_id": "custom/missing:latest", "label": "Missing",
                "uncensored_confirmed": True,
            })
            listed = await self.client.get("/api/local-models")
            removed = await self.client.delete("/api/local-models", params={"model_id": model_id})

        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(absent.status_code, 400)
        self.assertEqual(listed.json()["approved"][0]["id"], model_id)
        self.assertEqual(removed.status_code, 200)

    async def test_custom_local_model_tool_calling_requires_verified_template(self):
        model_id = "custom/no-tools:latest"
        catalog = type("Catalog", (), {
            "local_models": lambda self: [],
            "save_local_model": lambda self, *args, **kwargs: self.fail("must not save"),
        })()
        with patch.object(server, "provider_store", catalog), \
                patch.object(server.ollama, "models", return_value=[{"id": model_id}]), \
                patch.object(server.ollama, "model_capabilities", return_value={"completion", "tools"}), \
                patch.object(server.ollama, "model_template_info", return_value={
                    "available": True, "supports_tools": False, "sha256": "b" * 64,
                }):
            response = await self.client.post("/api/local-models", json={
                "model_id": model_id, "label": "No tools", "uncensored_confirmed": True,
                "tool_calling": True,
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("Modelltemplate", response.json()["detail"])

    async def test_llama_cpp_runtime_requires_approval_and_exposes_start_status_stop(self):
        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        started = {"running": True, "model_id": "model-Q6", "context": 8192,
                   "gpu_layers": 99, "port": 9931, "base_url": None}
        with patch.object(LLAMA_CPP_RUNTIME, "start", return_value=started) as start, \
                patch.object(LLAMA_CPP_RUNTIME, "status", return_value=started) as status_mock, \
                patch.object(LLAMA_CPP_RUNTIME, "stop", return_value={"stopped": True, "running": False}) as stop:
            rejected = await self.client.post("/api/llama-cpp/start", json={
                "server_path": "C:/llama-server.exe", "model_path": "E:/model.gguf",
                "uncensored_confirmed": False,
            })
            accepted = await self.client.post("/api/llama-cpp/start", json={
                "server_path": "C:/llama-server.exe", "model_path": "E:/model.gguf",
                "context": 8192, "threads": 8, "gpu_layers": "auto",
                "uncensored_confirmed": True, "tool_calling": True,
                "flash_attention": "on", "cache_type_k": "q8_0", "cache_type_v": "q8_0",
                "cache_prompt": True, "cache_reuse": 128,
            })
            invalid_cache = await self.client.post("/api/llama-cpp/start", json={
                "server_path": "C:/llama-server.exe", "model_path": "E:/model.gguf",
                "uncensored_confirmed": True, "cache_type_k": "q2_0",
            })
            invalid_prefix = await self.client.post("/api/llama-cpp/start", json={
                "server_path": "C:/llama-server.exe", "model_path": "E:/model.gguf",
                "uncensored_confirmed": True, "cache_prompt": False, "cache_reuse": 128,
            })
            status = await self.client.get("/api/llama-cpp/status")
            stopped = await self.client.post("/api/llama-cpp/stop")

        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(invalid_cache.status_code, 422)
        self.assertEqual(invalid_prefix.status_code, 422)
        self.assertEqual(start.call_count, 1)
        self.assertEqual(start.call_args.kwargs["flash_attention"], "on")
        self.assertEqual(start.call_args.kwargs["cache_type_k"], "q8_0")
        self.assertEqual(start.call_args.kwargs["cache_type_v"], "q8_0")
        self.assertEqual(start.call_args.kwargs["cache_prompt"], True)
        self.assertEqual(start.call_args.kwargs["cache_reuse"], 128)
        self.assertEqual(status.json()["model_id"], "model-Q6")
        self.assertIs(status_mock.call_args.kwargs.get("include_gpu_memory"), True)
        self.assertEqual(stopped.status_code, 200)
        self.assertTrue(stop.called)

    async def test_llama_cpp_slot_save_restore_erase_and_input_validation(self):
        from llama_cpp_runtime import LLAMA_CPP_RUNTIME

        with patch.object(
            LLAMA_CPP_RUNTIME, "slot_action",
            return_value={"id_slot": 0, "n_saved": 16},
        ) as action:
            saved = await self.client.post("/api/llama-cpp/slot", json={
                "id_slot": 0, "action": "save", "filename": "chat-7.bin",
            })
            restored = await self.client.post("/api/llama-cpp/slot", json={
                "id_slot": 0, "action": "restore", "filename": "chat-7.bin",
            })
            erased = await self.client.post("/api/llama-cpp/slot", json={
                "id_slot": 1, "action": "erase",
            })
            traversal = await self.client.post("/api/llama-cpp/slot", json={
                "id_slot": 0, "action": "save", "filename": "../chat.bin",
            })
            missing_filename = await self.client.post("/api/llama-cpp/slot", json={
                "id_slot": 0, "action": "restore",
            })
            invalid_action = await self.client.post("/api/llama-cpp/slot", json={
                "id_slot": 0, "action": "delete",
            })

        self.assertEqual(saved.status_code, 200)
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(erased.status_code, 200)
        self.assertEqual(traversal.status_code, 422)
        self.assertEqual(missing_filename.status_code, 422)
        self.assertEqual(invalid_action.status_code, 422)
        self.assertEqual(action.call_count, 3)
        self.assertEqual(action.call_args_list[0].args, (0, "save", "chat-7.bin"))
        self.assertEqual(action.call_args_list[1].args, (0, "restore", "chat-7.bin"))
        self.assertEqual(action.call_args_list[2].args, (1, "erase", None))

    async def test_chat_request_rejects_out_of_range_llama_slot(self):
        response = await self.client.post("/api/chat", json={
            "message": "Test", "llama_slot": 4096,
        })
        self.assertEqual(response.status_code, 422)

    async def test_stable_llama_slot_is_bounded_and_deterministic_per_project(self):
        first = server._stable_llama_slot("project-a", 4)
        self.assertIsInstance(first, int)
        self.assertTrue(0 <= first < 4)
        self.assertEqual(first, server._stable_llama_slot("project-a", 4))
        self.assertIsNone(server._stable_llama_slot(None, 4))
        self.assertIsNone(server._stable_llama_slot("project-a", 0))

    async def test_create_write_read_rename_and_delete_file(self):
        response = await self.client.post(
            "/api/create", json={"path": "src/app.py", "type": "file"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["type"], "file")
        create_checkpoint_id = response.json()["checkpoint_id"]
        self.assertRegex(create_checkpoint_id, r"^[0-9a-f]{16}$")

        response = await self.client.post(
            "/api/file", json={"path": "src/app.py", "content": "print('ok')\n"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Checkpoint-ID:", response.json()["message"])
        response = await self.client.get("/api/file", params={"path": "src/app.py"})
        self.assertEqual(response.json()["content"], "print('ok')\n")

        response = await self.client.post(
            "/api/rename", json={"src": "src/app.py", "dst": "src/main.py"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Checkpoint-ID:", response.json()["message"])
        from checkpoints import CheckpointStore
        from crypto import Vault
        checkpoint_store = CheckpointStore(
            self.root, Vault(self.root / ".test-vault"),
        )
        with patch("checkpoints.store_for", return_value=checkpoint_store):
            response = await self.client.post("/api/delete", json={"path": "src/main.py"})
            self.assertEqual(response.status_code, 200, response.text)
            checkpoint_id = response.json()["checkpoint_id"]
            self.assertRegex(checkpoint_id, r"^[0-9a-f]{16}$")
            self.assertFalse((self.root / "src/main.py").exists())
            restored = await self.client.post(
                "/api/checkpoints",
                json={"action": "rewind", "checkpoint_id": checkpoint_id},
            )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertTrue(restored.json()["ok"])
        self.assertEqual((self.root / "src/main.py").read_text(encoding="utf-8"), "print('ok')\n")

    async def test_api_does_not_grant_cross_origin_access_to_arbitrary_websites(self):
        response = await self.client.get(
            "/api/tree", headers={"Origin": "https://attacker.example"}
        )
        preflight = await self.client.options(
            "/api/create",
            headers={
                "Origin": "https://attacker.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

        self.assertNotEqual(
            response.headers.get("access-control-allow-origin"), "*"
        )
        self.assertNotEqual(
            preflight.headers.get("access-control-allow-origin"), "*"
        )
        self.assertNotIn("POST", preflight.headers.get("access-control-allow-methods", ""))

    async def test_create_folder_and_reject_existing_paths(self):
        response = await self.client.post(
            "/api/create", json={"path": "assets/icons", "type": "dir"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue((self.root / "assets/icons").is_dir())
        self.assertRegex(response.json()["checkpoint_id"], r"^[0-9a-f]{16}$")

        response = await self.client.post(
            "/api/create", json={"path": "assets/icons", "type": "dir"}
        )
        self.assertEqual(response.status_code, 409)

    async def test_file_operations_reject_paths_outside_workspace(self):
        response = await self.client.post(
            "/api/create", json={"path": "../outside.txt", "type": "file"}
        )
        self.assertEqual(response.status_code, 400)
        response = await self.client.post(
            "/api/file", json={"path": "../outside.txt", "content": "x"}
        )
        self.assertEqual(response.status_code, 400)

    async def test_api_routes_do_not_disclose_or_modify_files_through_external_junction(self):
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            secret = external / "private-marker.txt"
            secret.write_text("EXTERNAL_PRIVATE_MARKER", encoding="utf-8")
            container = self.root / "container-with-junction"
            container.mkdir()
            alias = container / "linked-directory"
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(alias), str(external)],
                    capture_output=True, text=True, check=False,
                    encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    self.skipTest(f"Could not create test junction: {result.stderr or result.stdout}")
            else:
                try:
                    alias.symlink_to(external, target_is_directory=True)
                except OSError as error:
                    self.skipTest(f"Could not create test symlink: {error}")

            tree = await self.client.get("/api/tree", params={"depth": 3})
            grep = await self.client.get(
                "/api/grep", params={"pattern": "EXTERNAL_PRIVATE_MARKER"},
            )
            read = await self.client.get("/api/file", params={"path": "container-with-junction/linked-directory/private-marker.txt"})
            write = await self.client.post(
                "/api/file", json={"path": "container-with-junction/linked-directory/new.txt", "content": "x"},
            )
            create = await self.client.post(
                "/api/create", json={"path": "container-with-junction/linked-directory/new.txt", "type": "file"},
            )
            delete_parent = await self.client.post(
                "/api/delete", json={"path": "container-with-junction"},
            )

            self.assertNotIn("private-marker.txt", repr(tree.json()))
            self.assertIn("Keine Treffer", grep.text)
            self.assertEqual(read.status_code, 400)
            self.assertEqual(write.status_code, 400)
            self.assertEqual(create.status_code, 400)
            self.assertEqual(delete_parent.status_code, 400)
            self.assertEqual(secret.read_text(encoding="utf-8"), "EXTERNAL_PRIVATE_MARKER")
            self.assertFalse((external / "new.txt").exists())
            self.assertTrue(container.exists())

    async def test_grep_api_accepts_literal_mode_and_case_setting(self):
        (self.root / "literal.txt").write_text(
            "Code.*Name\ncode.*name\nCodeXXName\n", encoding="utf-8",
        )

        response = await self.client.get("/api/grep", params={
            "pattern": "Code.*Name", "mode": "literal", "case_sensitive": "false",
        })

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("literal.txt:1: Code.*Name", response.text)
        self.assertIn("literal.txt:2: code.*name", response.text)
        self.assertNotIn("literal.txt:3", response.text)

    async def test_grep_api_accepts_ripgrep_engine_and_project_ignore_file(self):
        (self.root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        (self.root / "visible.txt").write_text("NEEDLE visible\n", encoding="utf-8")
        (self.root / "ignored.txt").write_text("NEEDLE ignored\n", encoding="utf-8")

        response = await self.client.get("/api/grep", params={
            "pattern": "NEEDLE", "engine": "ripgrep",
        })

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("visible.txt:1: NEEDLE visible", response.text)
        self.assertNotIn("ignored.txt:1", response.text)
        self.assertIn("engine=ripgrep", response.text)

    async def test_tree_and_directory_routes_show_created_entries(self):
        (self.root / "src").mkdir()
        (self.root / "src/app.py").write_text("pass\n", encoding="utf-8")

        tree = await self.client.get("/api/tree")
        self.assertEqual(tree.status_code, 200)
        self.assertEqual(tree.json()[0]["name"], "src")

        contents = await self.client.get("/api/dir", params={"path": "src"})
        self.assertEqual(contents.status_code, 200)
        self.assertEqual(contents.json()[0]["name"], "app.py")


class ProjectApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "workspace-a").mkdir()
        (root / "workspace-b").mkdir()
        with patch("projects._migrate_legacy"):
            self.store = ProjectStore(MemoryVault(), root / "project-store")
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        for target, name, value in (
            (server, "projects", self.store),
            (server, "vault", MemoryVault()),
            (server, "ws", Workspace(str(root / "workspace-a"))),
        ):
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)
        self.root = root

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    async def test_project_routes_keep_histories_and_workspaces_isolated(self):
        first = await self.client.post("/api/projects", json={
            "name": "Projekt A", "workspace": str(self.root / "workspace-a"),
        })
        self.assertEqual(first.status_code, 200, first.text)
        first_project = first.json()["project"]
        first_id = first_project["id"]
        first_messages = [
            {"role": "user", "content": "A private task"},
            {"role": "assistant", "content": "A private answer"},
        ]
        saved = await self.client.post(
            f"/api/projects/{first_id}/messages", json=first_messages,
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        second = await self.client.post("/api/projects", json={
            "name": "Projekt B", "workspace": str(self.root / "workspace-b"),
        })
        self.assertEqual(second.status_code, 200, second.text)
        second_id = second.json()["project"]["id"]
        second_messages = [{"role": "user", "content": "B separate task"}]
        saved = await self.client.post(
            f"/api/projects/{second_id}/messages", json=second_messages,
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        activated = await self.client.post(f"/api/projects/{first_id}/activate")
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertEqual(activated.json()["messages"], first_messages)
        self.assertEqual(activated.json()["workspace"], str(self.root / "workspace-a"))

        activated = await self.client.post(f"/api/projects/{second_id}/activate")
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertEqual(activated.json()["messages"], second_messages)
        self.assertEqual(activated.json()["workspace"], str(self.root / "workspace-b"))
        self.assertEqual(self.store.active, second_id)

    async def test_run_log_endpoint_returns_persisted_detail_events(self):
        project = await self.client.post("/api/projects", json={
            "name": "Run-Log", "workspace": str(self.root / "workspace-a"),
        })
        project_id = project.json()["project"]["id"]
        self.store.append_run_event(project_id, {
            "run_id": "run-log-test", "event": "agent_model_call",
            "category": "modell", "text": "Werkzeuge (3): list_dir, read_file, grep",
            "phase": "planning", "seq": 1,
        })
        self.store.append_run_event(project_id, {
            "run_id": "run-log-test", "event": "agent_thought",
            "category": "gedanke", "text": "Ich pruefe die Struktur.", "seq": 2,
        })
        response = await self.client.get(
            f"/api/projects/{project_id}/run-log",
            params={"run_id": "run-log-test"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["count"], 2)
        self.assertEqual(
            [event["event"] for event in payload["events"]],
            ["agent_model_call", "agent_thought"],
        )
        self.assertIn("list_dir", payload["events"][0]["text"])
        self.assertEqual(payload["events"][1]["category"], "gedanke")

    async def test_run_log_endpoint_is_read_only_and_validates_input(self):
        response = await self.client.get("/api/projects/not-a-valid-id/run-log")
        self.assertEqual(response.status_code, 400)
        response = await self.client.get(
            "/api/projects/d7a3cc7f4215/run-log", params={"limit": 0},
        )
        self.assertEqual(response.status_code, 422)

    async def test_chat_strips_internal_recovery_prompts_before_model_input(self):
        project = await self.client.post("/api/projects", json={
            "name": "Recovery isolation", "workspace": str(self.root / "workspace-a"),
        })
        project_id = project.json()["project"]["id"]
        prior_messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "Create a Cold World landing page."},
            {"role": "assistant", "content": "I will create it now."},
            {"role": "user", "content": "INTERNAL ACTION RECOVERY: write the files."},
            {"role": "assistant", "content": "I am Qwythos, an AI model."},
            {"role": "user", "content": "INTERNAL REQUIRED ACTION: call write_file."},
            {"role": "assistant", "content": "How can I assist you today?"},
        ]
        await self.client.post(
            f"/api/projects/{project_id}/messages", json=prior_messages,
        )
        captured = {}

        class CaptureAgent:
            def __init__(self, **kwargs):
                pass

            async def run(self, messages, task, persist=True):
                captured["messages"] = messages
                captured["task"] = task
                yield {"type": "final", "text": "index.html, style.css und app.js", "gaps": 0}
                yield {"type": "messages", "messages": [
                    *messages,
                    {"role": "assistant", "content": "index.html, style.css und app.js"},
                ]}

        recall = "Welche drei Dateien sollte deine erste Aufgabe erstellen? Antworte nur mit den Dateinamen."
        with patch.object(server, "Agent", CaptureAgent):
            response = await self.client.post("/api/chat", json={
                "project_id": project_id, "message": recall,
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["task"], recall)
        self.assertFalse(any(
            str(message.get("content") or "").startswith("INTERNAL ")
            for message in captured["messages"]
        ))

    async def test_chat_validates_and_passes_structured_output_schema(self):
        captured = {}
        project = self.store.create("Structured output", str(self.root / "workspace-a"))
        project_id = project["id"]

        class CaptureAgent:
            def __init__(self, **kwargs):
                captured["schema"] = kwargs.get("output_schema")

            async def run(self, messages, task, persist=True):
                yield {"type": "final", "text": "{}", "gaps": 0}
                yield {"type": "messages", "messages": messages}

        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
                  "required": ["ok"]}
        with patch.object(server, "Agent", CaptureAgent):
            response = await self.client.post("/api/chat", json={
                "project_id": project_id, "message": "Return JSON", "output_schema": schema,
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["schema"], schema)

        with patch.object(server, "Agent", CaptureAgent):
            response = await self.client.post("/api/chat", json={
                "project_id": project_id, "message": "Return JSON", "output_schema": {
                    "$schema": "https://schemas.example.invalid/unknown",
                    "type": "string",
                },
            })
        self.assertEqual(response.status_code, 422)

    async def test_chat_restores_orphaned_run_from_ledger_after_process_restart(self):
        project = self.store.create("Interrupted", str(self.root / "workspace-a"))
        project_id = project["id"]
        await self.client.post(f"/api/projects/{project_id}/messages", json=[
            {"role": "system", "content": "system"},
            {"role": "user", "content": "Create the requested Discord bot."},
        ])
        self.store.append_run_event(project_id, {
            "run_id": "orphan-run", "event": "run_started",
            "task": "Create the requested Discord bot.",
        })
        self.store.append_run_event(project_id, {
            "run_id": "orphan-run", "event": "tool_started",
            "step_id": "orphan-run:tool-1", "tool_call_id": "call-1",
            "tool_name": "write_file", "status": "running",
        })
        self.store.append_run_event(project_id, {
            "run_id": "orphan-run", "event": "run_finished", "status": "paused",
        })
        captured = {}

        class CaptureAgent:
            def __init__(self, **_kwargs): pass

            async def run(self, messages, task, persist=True):
                captured["task"] = task
                yield {"type": "final", "text": "Prüfung läuft.", "gaps": 1}
                yield {"type": "messages", "messages": messages}

        with patch.object(server, "Agent", CaptureAgent):
            response = await self.client.post("/api/chat", json={
                "project_id": project_id, "message": "weiter",
            })

        self.assertEqual(response.status_code, 200)
        self.assertIn("Discord bot", captured["task"])
        self.assertIn("call-1", captured["task"])
        self.assertIn("prüfe zuerst den aktuellen projektzustand", captured["task"].casefold())


class PlatformStateRedactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        self.workspace_patch = patch.object(
            server, "ws", Workspace(str(self.temp.name)),
        )
        self.workspace_patch.start()

    async def asyncTearDown(self):
        await self.client.aclose()
        self.workspace_patch.stop()
        self.temp.cleanup()

    async def test_platform_state_redacts_webhook_tokens(self):
        from tools import run_tool

        ok, text = run_tool(server.ws, "schedule_tool", {
            "action": "add", "name": "hook", "webhook_token": "geheim123",
        })
        self.assertTrue(ok, text)
        response = await self.client.get("/api/platform/state")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertNotIn("geheim123", json.dumps(body, ensure_ascii=False))
        entry = next(iter(body["schedule"].values()))
        self.assertEqual(entry["webhook_token"], "ja")


class KnowledgeAndCapabilityApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_knowledge_endpoints_expose_index_search_and_playbooks(self):
        index = await self.client.get("/api/knowledge/playbooks")
        self.assertEqual(index.status_code, 200)
        self.assertIn("rea-triage", index.json()["playbooks"])
        self.assertIn("agent-catalog", index.json()["playbooks"])

        detail = await self.client.get(
            "/api/knowledge/playbook", params={"name": "agent-catalog"}
        )
        self.assertEqual(detail.status_code, 200)
        self.assertIn("rea-triage", detail.json()["content"])
        self.assertIn("agent-catalog", detail.json()["content"])

        search = await self.client.get(
            "/api/knowledge/search", params={"q": "Progressive Disclosure"}
        )
        self.assertEqual(search.status_code, 200)
        self.assertTrue(search.json()["result"])

        coding = await self.client.get(
            "/api/knowledge/coding-search", params={"q": "JavaScript promises"}
        )
        self.assertEqual(coding.status_code, 200)
        self.assertIn("Promise", coding.json()["result"])

    async def test_capabilities_endpoint_reports_the_authoritative_policy(self):
        async def fake_status():
            return {"available": True}

        with patch.object(server.ollama, "status", fake_status), \
                patch.object(server, "vault", SimpleNamespace(locked=False)):
            response = await self.client.get("/api/capabilities")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["policy"]["policy_id"], "rea-readonly-v2")
        self.assertTrue(payload["vision_local_only"])
        self.assertIn("write", payload["rea"]["disabled"])

    async def test_rea_event_stream_has_id_framing_and_policy_snapshot(self):
        # Starlette 1.10 + httpx ASGITransport deadlocken bei endlosen
        # StreamingResponses in `listen_for_disconnect`: `client.send`
        # wartet auf das Stream-Ende.  Der direkte Generator-Test prueft
        # exakt dasselbe Frame, ohne den Framework-Bug zu treffen.
        response = await server.rea_events(since=0, last_event_id=None)
        self.assertIn("text/event-stream", response.media_type)
        gen = response.body_iterator
        try:
            frame = await asyncio.wait_for(gen.__anext__(), timeout=5)
        finally:
            await gen.aclose()
        lines = frame.split("\n")
        self.assertTrue(any(line.startswith("id: ") for line in lines))
        data_line = next(line for line in lines if line.startswith("data: "))
        snapshot = json.loads(data_line[6:])
        self.assertEqual(snapshot["event"], "snapshot")
        self.assertEqual(snapshot["policy"]["policy_id"], "rea-readonly-v2")
        self.assertTrue(snapshot["limits"]["max_scan_bytes"] > 0)


if __name__ == "__main__":
    unittest.main()
