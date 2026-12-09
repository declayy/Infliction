import asyncio
import base64
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from PIL import Image
from vision import validate_image


def encoded_png():
    output = io.BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode()


class ChatVisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_context_respects_ollama_ceiling_without_raising_requested_limit(self):
        for limit, expected in [(8192, 8192), (1048576, 32768), (None, 32768)]:
            with self.subTest(limit=limit), patch.object(
                server.ollama, "model_context_limit", new=AsyncMock(return_value=limit),
            ) as lookup:
                self.assertEqual(await server._chat_num_ctx("ollama::test", 32768), expected)
                lookup.assert_awaited_once_with("test")

    async def test_cloud_context_does_not_query_ollama_metadata(self):
        with patch.object(server.ollama, "model_context_limit", new=AsyncMock()) as lookup:
            self.assertEqual(await server._chat_num_ctx("provider::test", 32768), 32768)
            lookup.assert_not_awaited()

    async def test_image_turn_uses_local_model_and_preserves_image_on_user_message(self):
        image = encoded_png()
        captured = {}

        class Store:
            active = "vision-project"

            def get(self, _pid):
                return {"messages": [], "workspace": ""}

            def save_messages(self, _pid, _messages):
                return True

        class CaptureAgent:
            def __init__(self, *, ollama, model, **_kwargs):
                captured["ollama"] = ollama
                captured["model"] = model
                captured["keep_alive"] = _kwargs.get("keep_alive")

            async def run(self, messages, _task, persist=True):
                captured["messages"] = messages
                yield {"type": "final", "text": "red"}
                yield {"type": "messages", "messages": messages}

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "_model_supports_local_vision", new=AsyncMock(return_value=True)), \
                patch.object(server, "Agent", CaptureAgent):
            response = await server.chat(server.ChatRequest(
                message="What is shown?", keep_alive="30m",
                images=[{"mime_type": "image/png", "data": image}],
            ))
            async for _ in response.body_iterator:
                pass

        self.assertIs(captured["ollama"], server.ollama)
        self.assertEqual(captured["model"], server.DEFAULT_MODEL)
        self.assertEqual(captured["keep_alive"], "30m")
        user_message = next(m for m in captured["messages"] if m["role"] == "user")
        self.assertEqual(user_message["images"], [validate_image(image, "image/png")])

    async def test_image_turn_rejects_non_qwythos_models_before_agent_creation(self):
        image = encoded_png()
        with patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent") as agent:
            with self.assertRaises(server.HTTPException) as error:
                await server.chat(server.ChatRequest(
                    message="Describe", model="openrouter::some-model",
                    images=[{"mime_type": "image/png", "data": image}],
                ))
        self.assertEqual(error.exception.status_code, 400)
        agent.assert_not_called()

    async def test_llama_cpp_image_turn_requires_active_approved_vision_runtime(self):
        image = encoded_png()
        captured = {}

        class Store:
            active = "vision-project"

            def get(self, _pid):
                return {"messages": [], "workspace": ""}

            def save_messages(self, _pid, _messages):
                return True

        class CaptureAgent:
            def __init__(self, *, ollama, model, **_kwargs):
                captured["ollama"] = ollama
                captured["model"] = model
                captured["num_ctx"] = _kwargs["num_ctx"]

            async def run(self, messages, _task, persist=True):
                captured["messages"] = messages
                yield {"type": "final", "text": "red"}
                yield {"type": "messages", "messages": messages}

        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        runtime = {
            "running": True, "uncensored_confirmed": True,
            "model_id": "local-model", "mmproj_path": "E:/mmproj.gguf",
            "context": 8192,
            "base_url": "http://127.0.0.1:19931/v1",
        }
        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent", CaptureAgent), \
                patch.object(LLAMA_CPP_RUNTIME, "status", return_value=runtime):
            response = await server.chat(server.ChatRequest(
                message="What is shown?", model="llama.cpp::local-model",
                images=[{"mime_type": "image/png", "data": image}],
            ))
            async for _ in response.body_iterator:
                pass

        self.assertIs(captured["ollama"], server.model_router)
        self.assertEqual(captured["model"], "llama.cpp::local-model")
        self.assertEqual(captured["num_ctx"], 8192)
        user_message = next(m for m in captured["messages"] if m["role"] == "user")
        self.assertEqual(user_message["images"], [validate_image(image, "image/png")])

    async def test_existing_image_history_stays_on_local_runtime(self):
        image = encoded_png()
        captured = {}

        class Store:
            active = None

            def get(self, _pid):
                return {"messages": [{"role": "user", "content": "Earlier image", "images": [image]}]}

            def save_messages(self, _pid, _messages):
                return True

        class CaptureAgent:
            def __init__(self, *, ollama, **_kwargs):
                captured["ollama"] = ollama

            async def run(self, messages, _task, persist=True):
                captured["messages"] = messages
                yield {"type": "final", "text": "Local"}
                yield {"type": "messages", "messages": messages}

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "_model_supports_local_vision", new=AsyncMock(return_value=True)), \
                patch.object(server, "Agent", CaptureAgent):
            response = await server.chat(server.ChatRequest(
                message="What was shown?", project_id="project-test",
            ))
            async for _ in response.body_iterator:
                pass
        self.assertIs(captured["ollama"], server.ollama)
        self.assertEqual(sum(bool(message.get("images")) for message in captured["messages"]), 1)

    async def test_image_history_rejects_remote_model_before_agent_creation(self):
        image = encoded_png()

        class Store:
            active = None

            def get(self, _pid):
                return {"messages": [{"role": "user", "content": "Earlier image", "images": [image]}]}

        with patch.object(server, "projects", Store()), \
                patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent") as agent:
            with self.assertRaises(server.HTTPException) as error:
                await server.chat(server.ChatRequest(
                    message="Continue", project_id="project-test", model="openrouter::model",
                ))
        self.assertEqual(error.exception.status_code, 400)
        agent.assert_not_called()

    async def test_image_turn_rejects_invalid_payload_before_agent_creation(self):
        with patch.object(server, "vault", SimpleNamespace(locked=False)), \
                patch.object(server, "Agent") as agent:
            with self.assertRaises(server.HTTPException) as error:
                await server.chat(server.ChatRequest(
                    message="Describe", images=[{"mime_type": "image/png", "data": "%%%"}],
                ))
        self.assertEqual(error.exception.status_code, 400)
        agent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
