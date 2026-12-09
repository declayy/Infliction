import sys
import json
import tempfile
import unittest
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from httpx import AsyncByteStream, AsyncClient as RealAsyncClient, MockTransport, ReadError, Response

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import providers


class MemoryVault:
    locked = False

    def encrypt(self, raw: bytes) -> bytes:
        return b"sealed:" + bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw: bytes) -> bytes:
        if not raw.startswith(b"sealed:"):
            raise ValueError("not encrypted")
        return bytes(value ^ 0x5A for value in raw[7:])


class ProviderStoreTests(unittest.TestCase):
    def test_only_exact_venice_free_endpoint_is_marked_uncensored(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                exact = store.save({
                    "id": "openrouter", "name": "OpenRouter",
                    "base_url": "https://openrouter.ai/api/v1/",
                    "model": "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
                    "api_key": "secret-token",
                })
                self.assertTrue(exact["uncensored"])

                wrong_url = store.save({
                    "id": "openrouter", "name": "OpenRouter",
                    "base_url": "https://example.com/v1",
                    "model": "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
                    "api_key": "secret-token",
                })
                self.assertFalse(wrong_url["uncensored"])

    def test_provider_keys_are_encrypted_and_hidden_from_list(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                store.save({
                    "id": "openrouter", "name": "OpenRouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "model": "openrouter/free", "api_key": "secret-token",
                })

                self.assertTrue(store.path.read_bytes().startswith(b"sealed:"))
                self.assertNotIn(b"secret-token", store.path.read_bytes())
                self.assertNotIn("api_key", store.list()[0])
                self.assertEqual(store.all()[0]["api_key"], "secret-token")

    def test_provider_context_window_is_validated_and_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                saved = store.save({
                    "id": "api", "name": "API", "base_url": "https://example.com/v1",
                    "model": "model", "api_key": "secret", "context_window": 8192,
                })
                self.assertEqual(saved["context_window"], 8192)
                self.assertEqual(store.list()[0]["context_window"], 8192)
                self.assertEqual(store.all()[0]["context_window"], 8192)
                for invalid in (True, 255, 1048577, "8192"):
                    with self.subTest(invalid=invalid), self.assertRaises(providers.ProviderError):
                        store.save({
                            "id": "api", "name": "API", "base_url": "https://example.com/v1",
                            "model": "model", "api_key": "secret", "context_window": invalid,
                        })

    def test_provider_store_rejects_decrypted_json_with_wrong_top_level_shape(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                store.path.write_bytes(MemoryVault().encrypt(json.dumps({"provider": "broken"}).encode()))
                with self.assertRaisesRegex(providers.ProviderError, "ungueltiges Format"):
                    store.all()

    def test_concurrent_provider_saves_preserve_all_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                original_read = store._read
                start = threading.Barrier(8)

                def delayed_read():
                    time.sleep(0.02)
                    return original_read()

                def save_provider(index):
                    start.wait(timeout=2)
                    return store.save({
                        "id": f"provider-{index}", "name": f"Provider {index}",
                        "base_url": "https://example.com/v1", "model": "free/model",
                        "api_key": f"secret-{index}",
                    })

                with patch.object(store, "_read", side_effect=delayed_read):
                    with ThreadPoolExecutor(max_workers=8) as pool:
                        list(pool.map(save_provider, range(8)))

                self.assertEqual(
                    {item["id"] for item in store.all()},
                    {f"provider-{index}" for index in range(8)},
                )
    def test_provider_rejects_non_local_plain_http(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                with self.assertRaises(providers.ProviderError):
                    store.save({
                        "id": "unsafe", "name": "Unsafe",
                        "base_url": "http://example.com/v1", "model": "model",
                        "api_key": "secret-token",
                    })

    def test_local_model_requires_explicit_uncensored_confirmation_and_is_encrypted(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(providers, "default_key_dir", return_value=Path(temp)):
                store = providers.ProviderStore(MemoryVault())
                with self.assertRaises(providers.ProviderError):
                    store.save_local_model(
                        "custom/model:Q6_K", "Custom", uncensored_confirmed=False,
                    )
                saved = store.save_local_model(
                    "custom/model:Q6_K", "Custom Q6", uncensored_confirmed=True,
                    tool_calling=True,
                )

                self.assertEqual(saved["id"], "custom/model:Q6_K")
                self.assertTrue(saved["uncensored"])
                self.assertTrue(saved["tool_calling"])
                self.assertTrue(store.local_models_path.read_bytes().startswith(b"sealed:"))
                self.assertNotIn(b"custom/model", store.local_models_path.read_bytes())


class FakeOllama:
    async def models(self):
        return []

    async def stream_chat(self, **kwargs):
        yield {"kind": "error", "message": "Ollama offline"}


class FakeStore:
    def all(self):
        return [
            {"id": "first", "name": "First", "enabled": True, "model": "one", "uncensored": True},
            {"id": "second", "name": "Second", "enabled": True, "model": "two", "uncensored": True},
        ]


class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_keep_alive_is_not_forwarded_to_remote_model_apis(self):
        captured = []

        class FakeApi:
            def __init__(self, _provider):
                pass

            async def stream_chat(self, _model, **kwargs):
                captured.append(kwargs)
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = [event async for event in providers.ModelRouter(
                FakeOllama(), FakeStore(),
            ).stream_chat(
                "first::one", messages=[], tools=[], keep_alive="30m",
            )]

        self.assertEqual(events[-1]["kind"], "done")
        self.assertEqual(len(captured), 1)
        self.assertNotIn("keep_alive", captured[0])

    async def test_openrouter_context_limit_is_discovered_and_cached_from_model_metadata(self):
        captured = []

        async def handler(request):
            captured.append(request)
            return Response(200, json={"data": {
                "id": "author/model:free", "context_length": 32768,
            }})

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        router = providers.ModelRouter(object(), object())
        provider = {
            "id": "openrouter", "base_url": "https://openrouter.ai/api/v1",
            "model": "author/model:free", "api_key": "metadata-key",
            "context_window": None,
        }
        with patch.object(providers.httpx, "AsyncClient", client_factory):
            first = await router._provider_context_limit(provider)
            second = await router._provider_context_limit(provider)

        self.assertEqual(first, (32768, "discovered"))
        self.assertEqual(second, first)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].url.path, "/api/v1/model/author/model:free")
        self.assertEqual(captured[0].headers["authorization"], "Bearer metadata-key")

    async def test_configured_remote_context_limit_overrides_discovery_without_network(self):
        router = providers.ModelRouter(object(), object())
        with patch.object(providers.httpx, "AsyncClient") as client:
            result = await router._provider_context_limit({
                "id": "openrouter", "base_url": "https://openrouter.ai/api/v1",
                "model": "author/model:free", "api_key": "secret",
                "context_window": 8192,
            })

        self.assertEqual(result, (8192, "configured"))
        client.assert_not_called()

    async def test_offline_router_skips_remote_context_discovery(self):
        router = providers.ModelRouter(object(), object(), offline_only=True)
        with patch.object(providers.httpx, "AsyncClient") as client:
            result = await router._provider_context_limit({
                "id": "openrouter", "base_url": "https://openrouter.ai/api/v1",
                "model": "author/model:free", "api_key": "secret",
            })

        self.assertEqual(result, (None, "unknown"))
        client.assert_not_called()

    async def test_context_discovery_is_limited_to_openrouter_and_valid_metadata(self):
        router = providers.ModelRouter(object(), object())
        with patch.object(providers.httpx, "AsyncClient") as client:
            other = await router._provider_context_limit({
                "id": "custom", "base_url": "https://api.example/v1",
                "model": "author/model", "api_key": "secret",
            })
            invalid = await router._provider_context_limit({
                "id": "openrouter", "base_url": "https://openrouter.ai/api/v1",
                "model": "invalid-model-id", "api_key": "secret",
            })
            alternate_port = await router._provider_context_limit({
                "id": "openrouter", "base_url": "https://openrouter.ai:444/api/v1",
                "model": "author/model", "api_key": "secret",
            })
            alternate_path = await router._provider_context_limit({
                "id": "openrouter", "base_url": "https://openrouter.ai/proxy/api/v1",
                "model": "author/model", "api_key": "secret",
            })

        self.assertEqual(other, (None, "unknown"))
        self.assertEqual(invalid, (None, "unknown"))
        self.assertEqual(alternate_port, (None, "unknown"))
        self.assertEqual(alternate_path, (None, "unknown"))
        client.assert_not_called()

    async def test_remote_provider_context_limit_refits_prompt_and_caps_output(self):
        sent = {}

        class Ollama:
            async def models(self): return []

        class Store:
            def all(self):
                return [{
                    "id": "api", "name": "API", "base_url": "https://api.test/v1",
                    "model": "remote-model", "api_key": "secret", "enabled": True,
                    "uncensored": True, "context_window": 4096,
                }]
            def local_models(self): return []

        class ApiClient:
            def __init__(self, _provider): pass
            async def stream_chat(self, model, **kwargs):
                sent.update(model=model, **kwargs)
                yield {"kind": "done", "message": {}, "tool_calls": []}

        messages = [
            {"role": "system", "content": "Follow the system rules."},
            {"role": "user", "content": "old context " * 3000},
            {"role": "assistant", "content": "old answer " * 3000},
            {"role": "user", "content": "Keep this current question."},
        ]
        with patch("providers.OpenAICompatibleClient", ApiClient):
            events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
                "api::remote-model", messages=messages, num_ctx=32768,
                num_predict=8192, tools=[],
            )]

        self.assertEqual(sent["num_ctx"], 4096)
        self.assertLessEqual(sent["num_predict"], 4096 // 3)
        self.assertLess(
            sum(len(str(message.get("content") or "")) for message in sent["messages"]),
            sum(len(str(message.get("content") or "")) for message in messages),
        )
        self.assertEqual(sent["messages"][-1]["content"], "Keep this current question.")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_discovered_openrouter_context_limit_refits_remote_prompt(self):
        sent = {}

        async def handler(request):
            return Response(200, json={"data": {
                "id": "cognitivecomputations/dolphin-mistral-24b-venice-edition:free",
                "context_length": 4096,
            }})

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        model = "cognitivecomputations/dolphin-mistral-24b-venice-edition:free"

        class Ollama:
            async def models(self): return []

        class Store:
            def all(self):
                return [{
                    "id": "openrouter", "name": "OpenRouter",
                    "base_url": "https://openrouter.ai/api/v1", "model": model,
                    "api_key": "metadata-key", "enabled": True,
                    "uncensored": True, "context_window": None,
                }]
            def local_models(self): return []

        class ApiClient:
            def __init__(self, _provider): pass
            async def stream_chat(self, _model, **kwargs):
                sent.update(kwargs)
                yield {"kind": "done", "message": {}, "tool_calls": []}

        router = providers.ModelRouter(Ollama(), Store())
        with patch.object(providers.httpx, "AsyncClient", client_factory), \
                patch.object(providers, "OpenAICompatibleClient", ApiClient):
            events = [event async for event in router.stream_chat(
                f"openrouter::{model}", messages=[{"role": "user", "content": "hello"}],
                num_ctx=32768, num_predict=4096,
            )]

        self.assertEqual([event["kind"] for event in events], ["done"])
        self.assertEqual(sent["num_ctx"], 4096)
        self.assertEqual(sent["num_predict"], 4096 // 3)

    async def test_ollama_router_passes_cached_model_stop_sequences_to_stream(self):
        from agent import QWYTHOS_Q4_MODEL
        sent = {}

        class Ollama:
            async def model_context_limit(self, model):
                return 8192

            def cached_model_stop_sequences(self, model):
                self.cached_model = model
                return ["<|im_end|>", "### User:"]

            async def stream_chat(self, model, **kwargs):
                sent.update(model=model, **kwargs)
                yield {"kind": "done", "message": {}, "tool_calls": []}

        ollama = Ollama()
        events = [event async for event in providers.ModelRouter(
            ollama, FakeStore(),
        ).stream_chat(
            QWYTHOS_Q4_MODEL, messages=[{"role": "user", "content": "hello"}],
            num_ctx=8192,
        )]

        self.assertEqual(ollama.cached_model, QWYTHOS_Q4_MODEL)
        self.assertEqual(sent["stop_tokens"], ["<|im_end|>", "### User:"])
        self.assertEqual(events[-1]["kind"], "done")

    async def test_selected_local_model_is_fitted_to_its_actual_context_limit(self):
        from agent import QWYTHOS_Q4_MODEL
        sent = {}

        class Ollama:
            async def model_context_limit(self, model):
                return 8192 if model == QWYTHOS_Q4_MODEL else None

            async def stream_chat(self, model, **kwargs):
                sent.update(model=model, **kwargs)
                yield {"kind": "content", "text": "answer"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "old " * 6000},
            {"role": "assistant", "content": "old answer " * 6000},
            {"role": "user", "content": "Current question stays."},
        ]
        events = [event async for event in providers.ModelRouter(
            Ollama(), FakeStore(),
        ).stream_chat(
            QWYTHOS_Q4_MODEL, messages=messages, num_ctx=32768,
            num_predict=1024, tools=[],
        )]

        self.assertEqual(sent["num_ctx"], 8192)
        self.assertLess(
            sum(len(str(message.get("content") or "")) for message in sent["messages"]),
            sum(len(str(message.get("content") or "")) for message in messages),
        )
        self.assertEqual(sent["messages"][-1]["content"], "Current question stays.")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_local_q4_fails_over_to_installed_default_after_other_candidates(self):
        from agent import DEFAULT_MODEL, QWYTHOS_Q4_MODEL
        calls = []
        api_calls = []
        sequence = []

        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL}]

            async def unload_running_model(self, model):
                sequence.append(("unload", model))
                return True

            async def model_context_limit(self, model):
                return 8192 if model == DEFAULT_MODEL else None

            async def stream_chat(self, model, **kwargs):
                calls.append(("ollama", model, kwargs["num_ctx"]))
                sequence.append(("chat", model))
                if model == QWYTHOS_Q4_MODEL:
                    yield {"kind": "content", "text": "partial q4"}
                    yield {"kind": "error", "message": "Tokenlimit erreicht"}
                    return
                yield {"kind": "content", "text": "default model finished"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        class FakeApi:
            def __init__(self, provider): self.provider = provider
            async def stream_chat(self, model, **kwargs):
                api_calls.append(self.provider["id"])
                yield {"kind": "error", "message": "API 503: unavailable"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = [event async for event in providers.ModelRouter(
                Ollama(), FakeStore(),
            ).stream_chat(
                QWYTHOS_Q4_MODEL, messages=[], num_ctx=32768, num_predict=1024,
                tools=[],
            )]

        self.assertEqual(calls, [
            ("ollama", QWYTHOS_Q4_MODEL, 32768),
            ("ollama", DEFAULT_MODEL, 8192),
        ])
        self.assertEqual(api_calls, [])
        self.assertEqual(sequence, [
            ("chat", QWYTHOS_Q4_MODEL),
            ("unload", QWYTHOS_Q4_MODEL),
            ("chat", DEFAULT_MODEL),
        ])
        kinds = [event["kind"] for event in events]
        self.assertEqual(kinds, ["content", "reset", "retry", "content", "done"])
        visible = ""
        for event in events:
            if event["kind"] == "reset":
                visible = ""
            elif event["kind"] == "content":
                visible += event.get("text", "")
        self.assertEqual(visible, "default model finished")

    async def test_local_fallback_refits_history_to_fallback_context_limit(self):
        from agent import DEFAULT_MODEL
        sent = {}

        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL}]

            async def model_context_limit(self, model):
                return 8192 if model == DEFAULT_MODEL else None

            async def stream_chat(self, model, **kwargs):
                sent.update(model=model, **kwargs)
                yield {"kind": "content", "text": "local result"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        class FakeApi:
            def __init__(self, provider): self.provider = provider
            async def stream_chat(self, model, **kwargs):
                status = 429 if self.provider["id"] == "first" else 503
                yield {"kind": "error", "message": f"API {status}: unavailable"}

        messages = [
            {"role": "system", "content": "system rules"},
            {"role": "user", "content": "old context " * 6000},
            {"role": "assistant", "content": "old answer " * 6000},
            {"role": "user", "content": "Keep this current request."},
        ]
        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = [event async for event in providers.ModelRouter(
                Ollama(), FakeStore(),
            ).stream_chat(
                "first::one", messages=messages, num_ctx=32768,
                num_predict=1024, tools=[],
            )]

        self.assertEqual(sent["num_ctx"], 8192)
        self.assertLess(
            sum(len(str(message.get("content") or "")) for message in sent["messages"]),
            sum(len(str(message.get("content") or "")) for message in messages),
        )
        self.assertEqual(sent["messages"][-1]["content"], "Keep this current request.")
        self.assertIn("local result", [event.get("text") for event in events])

    async def test_ollama_advertised_missing_tools_overrides_builtin_allowlist(self):
        from agent import DEFAULT_MODEL
        class Ollama:
            async def model_capabilities(self, _model): return {"completion", "vision"}
            async def stream_chat(self, **_kwargs):
                raise AssertionError("tool call must be rejected before inference")
                yield
        events = [event async for event in providers.ModelRouter(
            Ollama(), FakeStore(),
        ).stream_chat(DEFAULT_MODEL, messages=[], tools=[{"type": "function"}])]
        self.assertEqual(events[0]["kind"], "error")
        self.assertIn("nicht fuer Werkzeugaufrufe freigegeben", events[0]["message"])

    async def test_offline_chat_does_not_load_cloud_provider_configuration(self):
        from agent import DEFAULT_MODEL

        class LocalOnlyStore:
            def all(self):
                raise AssertionError("Cloud provider configuration accessed")

        router = providers.ModelRouter(FakeOllama(), LocalOnlyStore())
        events = [event async for event in router.stream_chat(
            DEFAULT_MODEL, messages=[], offline_only=True,
        )]
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("Ollama offline", events[-1]["message"])

    async def _collect(self, router):
        return [event async for event in router.stream_chat(
            "first::one", messages=[], tools=[],
        )]

    async def _assert_falls_back_after(self, error):
        calls = []

        class Ollama:
            async def models(self):
                return []

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append((self.provider["id"], model))
                if self.provider["id"] == "first":
                    yield {"kind": "error", "message": error}
                    return
                yield {"kind": "content", "text": "second provider answer"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = await self._collect(providers.ModelRouter(Ollama(), FakeStore()))

        self.assertEqual(calls, [("first", "one"), ("second", "two")])
        self.assertIn("second provider answer", [event.get("text") for event in events])

    async def test_selected_api_starts_without_waiting_for_local_model_discovery(self):
        calls = []
        model_discovery_calls = []

        class Ollama:
            async def models(self):
                model_discovery_calls.append(True)
                return []

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append((self.provider["id"], model))
                yield {"kind": "content", "text": "first token"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = await self._collect(providers.ModelRouter(Ollama(), FakeStore()))

        self.assertEqual(calls, [("first", "one")])
        self.assertEqual(model_discovery_calls, [])
        self.assertEqual(events[0], {"kind": "content", "text": "first token"})

    async def test_context_length_error_falls_back_to_next_enabled_api(self):
        await self._assert_falls_back_after(
            "API 400: maximum context length exceeded; reduce prompt tokens",
        )

    async def test_provider_server_error_falls_back_to_next_enabled_api(self):
        await self._assert_falls_back_after("API 503: upstream overloaded")

    async def test_non_retryable_authentication_error_does_not_call_other_providers(self):
        calls = []

        class Ollama:
            async def models(self):
                return []

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append(self.provider["id"])
                yield {"kind": "error", "message": "API 401: invalid API key"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = await self._collect(providers.ModelRouter(Ollama(), FakeStore()))

        self.assertEqual(calls, ["first"])
        self.assertEqual([event["kind"] for event in events], ["error"])
        self.assertIn("401", events[0]["message"])

    async def test_exhausted_provider_chain_reports_last_failure(self):
        calls = []

        class Ollama:
            async def models(self):
                return []

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append(self.provider["id"])
                code = 429 if self.provider["id"] == "first" else 503
                yield {"kind": "error", "message": f"API {code}: unavailable"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = await self._collect(providers.ModelRouter(Ollama(), FakeStore()))

        self.assertEqual(calls, ["first", "second"])
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("503", events[-1]["message"])

    async def test_unavailable_local_model_discovery_preserves_last_api_error(self):
        calls = []

        class Ollama:
            async def models(self):
                calls.append("local-discovery")
                raise RuntimeError("Ollama offline")

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append(self.provider["id"])
                code = 429 if self.provider["id"] == "first" else 503
                yield {"kind": "error", "message": f"API {code}: unavailable"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = await self._collect(providers.ModelRouter(Ollama(), FakeStore()))

        self.assertEqual(calls, ["first", "second", "local-discovery"])
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("503", events[-1]["message"])
        retries = [event for event in events if event["kind"] == "retry"]
        self.assertEqual(len(retries), 1)
        self.assertIn("Second", retries[0]["message"])

    async def test_selected_api_falls_back_to_next_enabled_api_before_local(self):
        calls = []

        class Ollama:
            async def models(self):
                return []

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append((self.provider["id"], model))
                if self.provider["id"] == "first":
                    yield {"kind": "error", "message": "Tokenlimit erreicht"}
                    return
                yield {"kind": "content", "text": "second provider answer"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            router = providers.ModelRouter(Ollama(), FakeStore())
            events = await self._collect(router)

        self.assertEqual(calls, [("first", "one"), ("second", "two")])
        self.assertIn("second provider answer", [event.get("text") for event in events])
        self.assertTrue(any(event["kind"] == "retry" for event in events))

    async def test_default_local_model_falls_back_to_enabled_api_after_retryable_error(self):
        for message in ("Tokenlimit erreicht", "Ollama-Stream endete ohne Abschluss-Chunk; die Antwort ist unvollständig."):
            with self.subTest(message=message):
                await self._assert_local_error_falls_back_to_api(message)

    async def _assert_local_error_falls_back_to_api(self, message):
        calls = []

        class Ollama:
            async def stream_chat(self, model, **kwargs):
                calls.append(("ollama", model))
                yield {"kind": "content", "text": "partial"}
                yield {"kind": "error", "message": message}

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append((self.provider["id"], model))
                yield {"kind": "content", "text": "API fallback answer"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            router = providers.ModelRouter(Ollama(), FakeStore())
            events = [event async for event in router.stream_chat(
                "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M",
                messages=[], tools=[{"type": "function"}],
            )]

        self.assertEqual(calls, [
            ("ollama", "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M"),
            ("first", "one"),
        ])
        self.assertIn("API fallback answer", [event.get("text") for event in events])
        self.assertEqual([event["kind"] for event in events], ["content", "reset", "retry", "content", "done"])

    async def test_default_local_model_falls_back_when_local_model_is_missing(self):
        calls = []

        class Ollama:
            async def stream_chat(self, model, **kwargs):
                calls.append(("ollama", model))
                yield {"kind": "error", "message": "Ollama: model not found"}

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append((self.provider["id"], model))
                yield {"kind": "content", "text": "API fallback answer"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = [event async for event in providers.ModelRouter(
                Ollama(), FakeStore(),
            ).stream_chat(
                "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M",
                messages=[], tools=[],
            )]

        self.assertEqual(calls[1], ("first", "one"))
        self.assertIn("API fallback answer", [event.get("text") for event in events])

    async def test_chat_only_uncensored_api_is_skipped_for_tool_fallback(self):
        calls = []
        venice_model = "cognitivecomputations/dolphin-mistral-24b-venice-edition:free"

        class Ollama:
            async def stream_chat(self, model, **kwargs):
                yield {"kind": "error", "message": "Ollama: model not found"}

        class Store:
            def all(self):
                return [{
                    "id": "openrouter", "name": "OpenRouter", "enabled": True,
                    "model": venice_model, "uncensored": True, "base_url": "https://openrouter.ai/api/v1",
                }]

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                calls.append(model)
                yield {"kind": "content", "text": "should not run"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = [event async for event in providers.ModelRouter(
                Ollama(), Store(),
            ).stream_chat(
                "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M",
                messages=[], tools=[{"type": "function"}],
            )]

        self.assertEqual(calls, [])
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("model not found", events[-1]["message"])

    async def test_selected_chat_only_api_is_rejected_for_tool_requests(self):
        calls = []
        venice_model = "cognitivecomputations/dolphin-mistral-24b-venice-edition:free"

        class Ollama:
            async def models(self):
                return []

        class Store:
            def all(self):
                return [{
                    "id": "openrouter", "name": "OpenRouter", "enabled": True,
                    "model": venice_model, "uncensored": True,
                    "base_url": "https://openrouter.ai/api/v1",
                }]

        class FakeApi:
            def __init__(self, provider):
                pass

            async def stream_chat(self, model, **kwargs):
                calls.append(model)
                yield {"kind": "content", "text": "should not run"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            events = [event async for event in providers.ModelRouter(
                Ollama(), Store(),
            ).stream_chat(
                f"openrouter::{venice_model}", messages=[], tools=[{"type": "function"}],
            )]

        self.assertEqual(calls, [])
        self.assertEqual(events[0]["kind"], "error")
        self.assertIn("Chat-only", events[0]["message"])
    async def test_local_fallback_uses_only_curated_tool_capable_model(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL, "name": "Qwythos v2 MTP Q6"}]

            async def stream_chat(self, model, **kwargs):
                yield {"kind": "content", "text": "local answer"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                yield {"kind": "error", "message": "API 429: rate limit"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            router = providers.ModelRouter(Ollama(), FakeStore())
            events = await self._collect(router)

        self.assertTrue(any(e["kind"] == "retry" for e in events))
        self.assertTrue(any(e.get("text") == "local answer" for e in events))
        self.assertTrue(any(DEFAULT_MODEL in e.get("message", "") for e in events if e["kind"] == "retry"))

    async def test_incomplete_cloud_stream_retries_with_ollama_context_ceiling(self):
        from agent import DEFAULT_MODEL
        sent_contexts = []

        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL}]

            async def model_context_limit(self, model):
                return 8192 if model == DEFAULT_MODEL else None

            async def stream_chat(self, model, **kwargs):
                sent_contexts.append(kwargs["num_ctx"])
                yield {"kind": "content", "text": "complete"}
                yield {"kind": "done"}

        async def handler(_request):
            return Response(200, content=b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        class Store:
            def all(self):
                return [dict(FakeStore().all()[0], base_url="https://example.test/v1")]

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
                "first::one", messages=[], num_ctx=32768,
            )]
        self.assertEqual(sent_contexts, [8192])
        self.assertEqual([event["kind"] for event in events], ["content", "reset", "retry", "content", "done"])

    async def test_output_token_limit_resets_before_local_fallback(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL, "name": "Qwythos v2 MTP Q6"}]

            async def stream_chat(self, model, **kwargs):
                yield {"kind": "content", "text": "complete"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        class FakeApi:
            def __init__(self, provider):
                self.provider = provider

            async def stream_chat(self, model, **kwargs):
                yield {"kind": "content", "text": "partial"}
                yield {"kind": "error", "message": "Tokenlimit erreicht"}

        with patch.object(providers, "OpenAICompatibleClient", FakeApi):
            router = providers.ModelRouter(Ollama(), FakeStore())
            events = await self._collect(router)

        kinds = [e["kind"] for e in events]
        self.assertLess(kinds.index("reset"), kinds.index("retry"))
        visible = ""
        for event in events:
            if event["kind"] == "reset":
                visible = ""
            elif event["kind"] == "content":
                visible += event.get("text", "")
        self.assertEqual(visible, "complete")


class OpenAICompatibleStreamTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _sse(event):
        return ("data: " + json.dumps(event) + "\n\n").encode()

    async def test_openai_stream_filters_model_end_markers_across_chunks(self):
        chunks = [
            {"choices": [{"delta": {"content": "answer<|im_"}}]},
            {"choices": [{"delta": {"content": "end|>"}}]},
        ]

        async def handler(_request):
            return Response(200, content=b"".join(self._sse(chunk) for chunk in chunks) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual("".join(event["text"] for event in events if event["kind"] == "content"), "answer")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_openai_stream_preserves_end_marker_mentioned_inside_answer(self):
        chunk = {"choices": [{"delta": {"content": "Literal token: <|im_end|> example"}}]}

        async def handler(_request):
            return Response(200, content=self._sse(chunk) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual("".join(event["text"] for event in events if event["kind"] == "content"), chunk["choices"][0]["delta"]["content"])

    async def test_openai_stream_preserves_embedded_end_marker_with_long_trailing_text(self):
        text = "Literal token: <|im_end|> " + "explanation " * 8
        chunk = {"choices": [{"delta": {"content": text}}]}

        async def handler(_request):
            return Response(200, content=self._sse(chunk) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual("".join(event["text"] for event in events if event["kind"] == "content"), text)

    async def test_openai_stream_filters_end_marker_followed_by_long_whitespace(self):
        text = "answer<|im_end|>" + " " * 40
        chunk = {"choices": [{"delta": {"content": text}}]}

        async def handler(_request):
            return Response(200, content=self._sse(chunk) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual("".join(event["text"] for event in events if event["kind"] == "content"), "answer" + " " * 40)

    async def test_openai_malformed_sse_json_is_incomplete_even_with_done_marker(self):
        async def handler(_request):
            return Response(
                200,
                content=b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
                b"data: {broken-json}\n\n"
                b"data: [DONE]\n\n",
            )

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual(events[0], {"kind": "content", "text": "partial"})
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("unvollständig", events[-1]["message"].lower())
        self.assertNotIn("done", [event["kind"] for event in events])

    async def test_openai_non_object_sse_chunk_is_reported_as_incomplete(self):
        async def handler(_request):
            return Response(200, content=b"data: [1,2,3]\n\ndata: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("JSON-Objekt", events[-1]["message"])
        self.assertNotIn("done", [event["kind"] for event in events])

    async def test_openai_sse_chunk_rejects_non_array_choices(self):
        async def handler(_request):
            body = self._sse({"choices": {"delta": {"content": "bad"}}}) + b"data: [DONE]\n\n"
            return Response(200, content=body)

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("choices", events[-1]["message"])
        self.assertNotIn("done", [event["kind"] for event in events])

    async def test_openai_sse_chunk_rejects_non_object_delta(self):
        async def handler(_request):
            body = self._sse({"choices": [{"delta": 0}]}) + b"data: [DONE]\n\n"
            return Response(200, content=body)

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("delta", events[-1]["message"])

    async def test_openai_malformed_tool_arguments_remain_raw_for_agent_recovery(self):
        chunk = {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_bad", "type": "function",
            "function": {"name": "read_file", "arguments": "{broken"},
        }]}}]}

        async def handler(_request):
            return Response(200, content=self._sse(chunk) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[], tools=[{"type": "function"}])]

        self.assertEqual(events[0]["arguments"], "{broken")

    async def test_openai_models_rejects_non_array_data(self):
        async def handler(_request):
            return Response(200, json={"data": {"id": "not-an-array"}})

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            with self.assertRaises(providers.ProviderError):
                await providers.OpenAICompatibleClient({
                    "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
                }).models()

    async def test_openai_stream_reassembles_tool_calls_and_normalizes_payload(self):
        captured = {}
        chunks = [
            {"choices": [{"delta": {"content": "Reading file."}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_read", "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"src/'},
            }]}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "function": {"arguments": 'main.py"}'},
            }]}}]},
        ]

        async def handler(request):
            captured["request"] = request
            return Response(200, content=b"".join(self._sse(chunk) for chunk in chunks) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        provider = {"id": "test", "name": "Test", "base_url": "https://provider.test/v1", "api_key": "secret"}
        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient(provider).stream_chat(
                "model-a", messages=[{"role": "assistant", "content": "", "tool_calls": [{
                    "id": "old_call", "function": {"name": "read_file", "arguments": {"path": "old.py"}},
                }, {
                    "id": "raw_call", "function": {
                        "name": "read_file", "arguments": '{"path":"valid.py"}',
                    },
                }, {
                    "id": "broken_call", "function": {
                        "name": "read_file", "arguments": "{broken",
                    },
                }]}], tools=[{"type": "function"}], num_predict=321,
                top_p=0.73, top_k=31, seed=7,
            )]

        request = captured["request"]
        payload = json.loads(request.content)
        self.assertEqual(request.headers["authorization"], "Bearer secret")
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["max_tokens"], 321)
        self.assertEqual(payload["top_p"], 0.73)
        self.assertEqual(payload["seed"], 7)
        self.assertNotIn("top_k", payload)
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertEqual(payload["messages"][0]["tool_calls"][0]["function"]["arguments"], '{"path": "old.py"}')
        self.assertEqual(payload["messages"][0]["tool_calls"][1]["function"]["arguments"], '{"path":"valid.py"}')
        self.assertEqual(payload["messages"][0]["tool_calls"][2]["function"]["arguments"], '{"_invalid_arguments": "{broken"}')
        self.assertEqual([event["kind"] for event in events], ["content", "tool", "done"])
        self.assertEqual(events[1]["arguments"], {"path": "src/main.py"})

    async def test_llama_cpp_converts_local_image_payload_to_openai_multimodal_content(self):
        captured = {}

        async def handler(request):
            captured["payload"] = json.loads(request.content)
            return Response(200, content=b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "llama.cpp", "name": "llama.cpp", "kind": "llama.cpp",
                "base_url": "http://127.0.0.1:19931/v1", "api_key": "",
            }).stream_chat("local-model", messages=[{
                "role": "user", "content": "Describe this", "images": ["iVBORw0KGgo="],
            }], top_k=31, seed=7)]

        content = captured["payload"]["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "Describe this"})
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,iVBORw0KGgo=")
        self.assertEqual(captured["payload"]["top_k"], 31)
        self.assertEqual(captured["payload"]["seed"], 7)
        self.assertEqual(events[-1]["kind"], "done")

    async def test_llama_cpp_converts_mcp_tool_image_result_to_multimodal_content(self):
        captured = {}

        async def handler(request):
            captured["payload"] = json.loads(request.content)
            return Response(200, content=b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "llama.cpp", "name": "llama.cpp", "kind": "llama.cpp",
                "base_url": "http://127.0.0.1:19931/v1", "api_key": "",
            }).stream_chat("local-model", messages=[{
                "role": "tool", "tool_call_id": "capture-1", "name": "capture",
                "content": "Captured screenshot", "images": ["iVBORw0KGgo="],
            }])]

        content = captured["payload"]["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "Captured screenshot"})
        self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,iVBORw0KGgo=")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_llama_cpp_stream_requests_and_emits_usage_metrics(self):
        captured = {}
        chunks = [
            {"choices": [{"delta": {"content": "answer"}}]},
            {"choices": [], "usage": {
                "prompt_tokens": 120, "completion_tokens": 9, "total_tokens": 129,
            }, "timings": {
                "prompt_ms": 400.0, "predicted_ms": 300.0,
                "predicted_per_second": 30.0, "cache_n": 88,
            }},
        ]

        async def handler(request):
            captured["payload"] = json.loads(request.content)
            return Response(200, content=b"".join(self._sse(chunk) for chunk in chunks) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory), \
                patch("llama_cpp_runtime.LLAMA_CPP_RUNTIME.resource_usage", create=True,
                      return_value={
                          "process_memory_bytes": 3_221_225_472,
                          "process_vram_bytes": 4_294_967_296,
                          "peak_process_memory_bytes": 4_026_531_840,
                          "peak_process_vram_bytes": 5_368_709_120,
                          "kv_cache_bytes": 35_651_584,
                          "kv_cache_logical_bytes": 35_651_584,
                          "peak_kv_cache_bytes": 67_108_864,
                          "prompt_cache_scope_sha256": "a" * 64,
                      }) as resource_usage:
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "llama.cpp", "name": "llama.cpp", "kind": "llama.cpp",
                "base_url": "http://127.0.0.1:19931/v1", "api_key": "",
            }).stream_chat("local-model", messages=[], id_slot=3)]

        self.assertEqual(captured["payload"]["stream_options"], {"include_usage": True})
        self.assertEqual(captured["payload"]["id_slot"], 3)
        metrics = [event for event in events if event["kind"] == "metrics"]
        self.assertEqual(metrics, [{
            "kind": "metrics", "prompt_eval_count": 120, "eval_count": 9,
            "prompt_cached_tokens": 88,
            "prompt_tokens_per_second": 300.0,
            "tokens_per_second": 30.0, "generation_tokens_per_second": 30.0,
            "prompt_eval_duration_ms": 400.0,
            "eval_duration_ms": 300.0,
            "process_memory_bytes": 3_221_225_472,
            "process_vram_bytes": 4_294_967_296,
            "peak_process_memory_bytes": 4_026_531_840,
            "peak_process_vram_bytes": 5_368_709_120,
            "kv_cache_bytes": 35_651_584,
            "kv_cache_logical_bytes": 35_651_584,
            "peak_kv_cache_bytes": 67_108_864,
            "prompt_cache_scope_sha256": "a" * 64,
        }])
        resource_usage.assert_called_once_with("http://127.0.0.1:19931/v1")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_openai_stream_captures_usage_if_provider_includes_it(self):
        chunks = [{"choices": [], "usage": {
            "prompt_tokens": 55, "completion_tokens": 7,
        }}]

        async def handler(_request):
            return Response(200, content=self._sse(chunks[0]) + b"data: [DONE]\n\n")

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            }).stream_chat("model", messages=[])]

        self.assertIn({
            "kind": "metrics", "prompt_eval_count": 55, "eval_count": 7,
        }, events)

    async def test_openai_length_finish_reason_preserves_partial_text_and_reports_limit(self):
        chunks = [
            {"choices": [{"delta": {"content": "partial output"}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
        ]

        async def handler(_request):
            body = b"".join(self._sse(chunk) for chunk in chunks) + b"data: [DONE]\n\n"
            return Response(200, content=body)

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        provider = {"id": "test", "name": "Test", "base_url": "https://provider.test/v1", "api_key": "secret"}
        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient(provider).stream_chat(
                "model-a", messages=[],
            )]

        self.assertEqual(events[0], {"kind": "content", "text": "partial output"})
        self.assertEqual(events[1]["kind"], "error")
        self.assertIn("Tokenlimit", events[1]["message"])

    async def test_openai_stream_without_done_marker_is_incomplete_and_discards_tool_calls(self):
        chunks = [
            {"choices": [{"delta": {"content": "partial response"}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_partial", "type": "function",
                "function": {"name": "write_file", "arguments": '{"path":"x.py"}'},
            }]}}]},
        ]

        async def handler(_request):
            return Response(200, content=b"".join(self._sse(chunk) for chunk in chunks))

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        provider = {"id": "test", "name": "Test", "base_url": "https://provider.test/v1", "api_key": "secret"}
        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient(provider).stream_chat(
                "model-a", messages=[], tools=[{"type": "function"}],
            )]

        self.assertEqual(events[0], {"kind": "content", "text": "partial response"})
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("unvollständig", events[-1]["message"].lower())
        self.assertNotIn("tool", [event["kind"] for event in events])
        self.assertNotIn("done", [event["kind"] for event in events])

    async def test_provider_error_bodies_never_echo_the_api_key(self):
        secret = "secret-provider-key-123"
        provider = {
            "id": "test", "name": "Test", "base_url": "https://provider.test/v1",
            "api_key": secret,
        }

        responses = [
            Response(401, content=f"invalid credential: {secret}".encode()),
            Response(200, content=self._sse({
                "error": {"message": f"stream credential rejected: {secret}"},
            })),
        ]
        for response in responses:
            async def handler(_request):
                return response

            def client_factory(**kwargs):
                return RealAsyncClient(transport=MockTransport(handler), **kwargs)

            with self.subTest(status=response.status_code), \
                    patch.object(providers.httpx, "AsyncClient", client_factory):
                events = [event async for event in providers.OpenAICompatibleClient(provider).stream_chat(
                    "model-a", messages=[],
                )]

            self.assertEqual(events[0]["kind"], "error")
            self.assertNotIn(secret, events[0]["message"])

    async def test_midstream_disconnect_discards_incomplete_tool_and_falls_back(self):
        class BrokenStream(AsyncByteStream):
            async def __aiter__(self):
                yield OpenAICompatibleStreamTests._sse({"choices": [{"delta": {"content": "partial"}}]})
                yield OpenAICompatibleStreamTests._sse({"choices": [{"delta": {"tool_calls": [{
                    "index": 0, "id": "call_once", "type": "function",
                    "function": {"name": "write_file", "arguments": '{"path":"test.py"'},
                }]}}]})
                raise ReadError("socket reset")

            async def aclose(self):
                return None

        async def handler(request):
            if request.url.host == "first.test":
                return Response(200, stream=BrokenStream())
            body = self._sse({"choices": [{"delta": {"content": "fallback answer"}}]}) + b"data: [DONE]\n\n"
            return Response(200, content=body)

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        class Store:
            def all(self):
                return [
                    {"id": "first", "name": "First", "enabled": True, "model": "one",
                     "base_url": "https://first.test/v1", "api_key": "one-key", "uncensored": True},
                    {"id": "second", "name": "Second", "enabled": True, "model": "two",
                     "base_url": "https://second.test/v1", "api_key": "two-key", "uncensored": True},
                ]

        class Ollama:
            async def models(self):
                return []

        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
                "first::one", messages=[], tools=[{"type": "function"}],
            )]

        kinds = [event["kind"] for event in events]
        self.assertIn("reset", kinds)
        self.assertIn("retry", kinds)
        self.assertEqual(kinds.count("tool"), 0)
        self.assertEqual([event["text"] for event in events if event["kind"] == "content"], [
            "partial", "fallback answer",
        ])


class ModelListTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_local_model_with_active_renderer_parser_can_use_tools(self):
        from ollama_client import OllamaClient

        model_id = "custom/renderer-model:latest"

        class Response:
            def raise_for_status(self): pass
            def json(self): return {
                "capabilities": ["completion", "tools"],
                "template": "",
                "renderer": "qwen3",
                "parser": "qwen3",
                "template_source": "renderer_parser",
            }

        class HttpClient:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, _url, json): return Response()

        class Ollama(OllamaClient):
            async def models(self):
                return [{"id": model_id, "name": "Renderer model"}]
            async def stream_chat(self, **_kwargs):
                yield {"kind": "tool", "name": "read_file", "arguments": {"path": "a.txt"}}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        class Store:
            def all(self): return []
            def local_models(self):
                return [{"id": model_id, "label": "Renderer model", "enabled": True,
                         "uncensored": True, "tool_calling": True}]

        with patch("ollama_client.httpx.AsyncClient", HttpClient):
            router = providers.ModelRouter(Ollama(), Store())
            models = await router.models()
            selected = next(row for row in models if row["id"] == model_id)
            self.assertTrue(selected["tool_calling"])
            self.assertEqual(selected["template_status"], "tool_aware")
            events = [event async for event in router.stream_chat(
                model_id, messages=[], tools=[{"type": "function"}],
            )]

        self.assertEqual([event["kind"] for event in events], ["tool", "done"])

    async def test_local_model_list_exposes_reported_context_limit(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self): return [{"id": DEFAULT_MODEL, "name": "Qwythos"}]
            async def model_context_limit(self, _model): return 1048576
            async def model_capabilities(self, _model): return {"completion", "tools"}
            async def model_template_info(self, _model):
                return {"available": True, "supports_tools": True, "sha256": "a" * 64}

        class Store:
            def all(self): return []
            def local_models(self): return []

        model = (await providers.ModelRouter(Ollama(), Store()).models())[0]
        self.assertEqual(model["context_window"], 1048576)
        self.assertEqual(model["context_limit_source"], "reported")

    async def test_context_budget_calibration_is_used_only_for_ollama_models(self):
        class Ollama:
            def context_char_budget_factor(self, model, *, has_tools=False):
                return 1.4 if model == "local-model" and has_tools else 2.6

        router = providers.ModelRouter(Ollama(), FakeStore())
        self.assertEqual(
            router.context_char_budget_factor("local-model", has_tools=True), 1.4,
        )
        self.assertEqual(router.context_char_budget_factor("ollama::local-model"), 2.6)
        self.assertIsNone(router.context_char_budget_factor("provider::remote-model"))
        self.assertIsNone(router.context_char_budget_factor("llama.cpp::local-model"))

    async def test_llama_cpp_input_tokens_uses_template_aware_local_endpoint(self):
        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        captured = {}
        class Response:
            def raise_for_status(self): pass
            def json(self): return {"object": "response.input_tokens", "input_tokens": 57}
        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, url, json):
                captured.update(url=url, json=json)
                return Response()
        runtime = {"running": True, "uncensored_confirmed": True,
                   "model_id": "local-model", "base_url": "http://127.0.0.1:9931/v1"}
        with patch.object(LLAMA_CPP_RUNTIME, "status", return_value=runtime), \
                patch("providers.httpx.AsyncClient", Client):
            count = await providers.ModelRouter(FakeOllama(), FakeStore()).count_input_tokens(
                "llama.cpp::local-model", [{"role": "user", "content": "hello"}],
                [{"type": "function", "function": {"name": "noop"}}],
            )
        self.assertEqual(count, 57)
        self.assertEqual(captured["url"], "http://127.0.0.1:9931/v1/chat/completions/input_tokens")
        self.assertIn("tools", captured["json"])

    async def test_llama_cpp_input_tokens_counts_local_images_in_chat_payload_shape(self):
        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        captured = {}

        class Response:
            def raise_for_status(self): pass
            def json(self): return {"input_tokens": 91}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, url, json):
                captured.update(url=url, json=json)
                return Response()

        runtime = {"running": True, "uncensored_confirmed": True,
                   "model_id": "vision-model", "base_url": "http://127.0.0.1:9931/v1",
                   "mmproj_path": "E:/Models/mmproj.gguf"}
        image = "iVBORw0KGgo="
        with patch.object(LLAMA_CPP_RUNTIME, "status", return_value=runtime), \
                patch("providers.httpx.AsyncClient", Client):
            count = await providers.ModelRouter(FakeOllama(), FakeStore()).count_input_tokens(
                "llama.cpp::vision-model", [{
                    "role": "user", "content": "Describe it", "images": [image],
                }],
            )

        self.assertEqual(count, 91)
        self.assertEqual(captured["json"]["messages"], [{
            "role": "user", "content": [{
                "type": "text", "text": "Describe it",
            }, {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{image}"},
            }],
        }])

    async def test_local_model_list_exposes_reported_capabilities(self):
        from agent import DEFAULT_MODEL
        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL, "name": "Qwythos"}]
            async def model_capabilities(self, _model): return {"completion", "vision"}
        class Store:
            def all(self): return []
            def local_models(self): return []
        model = (await providers.ModelRouter(Ollama(), Store()).models())[0]
        self.assertEqual(model["capabilities"], ["completion", "vision"])
        self.assertTrue(model["vision"])
        self.assertFalse(model["tool_calling"])
        self.assertEqual(model["capability_status"], "reported")
        matrix = model["capability_matrix"]
        self.assertEqual(matrix["vision"]["value"], True)
        self.assertEqual(matrix["vision"]["status"], "reported")
        self.assertEqual(matrix["tools"]["value"], False)
        self.assertEqual(matrix["streaming"]["value"], True)
        self.assertEqual(matrix["streaming"]["status"], "configured")
        self.assertEqual(matrix["structured_output"]["value"], True)
        self.assertFalse(matrix["structured_output"]["model_verified"])

    async def test_local_model_with_tools_capability_but_incompatible_template_is_not_advertised(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self):
                return [{"id": DEFAULT_MODEL, "name": "Qwythos"}]
            async def model_capabilities(self, _model): return {"completion", "tools"}
            async def model_template_info(self, _model):
                return {"available": True, "supports_tools": False, "sha256": "a" * 64}

        class Store:
            def all(self): return []
            def local_models(self): return []

        model = (await providers.ModelRouter(Ollama(), Store()).models())[0]
        self.assertFalse(model["tool_calling"])
        self.assertEqual(model["capability_matrix"]["tools"]["value"], False)
        self.assertEqual(model["capability_matrix"]["tools"]["status"], "incompatible_template")

    async def test_local_model_with_qwen_jinja_tools_template_is_advertised_and_routable(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self): return [{"id": DEFAULT_MODEL, "name": "Qwythos"}]
            async def model_capabilities(self, _model): return {"completion", "tools"}
            async def model_template_info(self, _model):
                return {"available": True, "supports_tools": True, "sha256": "c" * 64}
            async def stream_chat(self, **_kwargs):
                yield {"kind": "tool", "text": "tool call"}
                yield {"kind": "done", "message": {}, "tool_calls": [{"name": "read_file"}]}

        class Store:
            def all(self): return []
            def local_models(self): return []

        router = providers.ModelRouter(Ollama(), Store())
        model = (await router.models())[0]
        self.assertTrue(model["tool_calling"])
        self.assertEqual(model["capability_matrix"]["tools"]["status"], "verified_template")
        events = [event async for event in router.stream_chat(
            DEFAULT_MODEL, messages=[], tools=[{"type": "function"}],
        )]
        self.assertEqual([event["kind"] for event in events], ["tool", "done"])

    async def test_local_model_with_incompatible_template_is_rejected_before_tool_request(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self): return [{"id": DEFAULT_MODEL, "name": "Qwythos"}]
            async def model_capabilities(self, _model): return {"completion", "tools"}
            async def model_template_info(self, _model):
                return {"available": True, "supports_tools": False, "sha256": "b" * 64}
            async def stream_chat(self, **_kwargs):
                raise AssertionError("template-incompatible model must not receive tools")
                yield

        class Store:
            def all(self): return []
            def local_models(self): return []

        events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
            DEFAULT_MODEL, messages=[], tools=[{"type": "function"}],
        )]
        self.assertEqual(events[0]["kind"], "error")
        self.assertIn("Promptvorlage", events[0]["message"])

    async def test_llama_cpp_runtime_model_is_listed_only_after_explicit_approval(self):
        class Ollama:
            async def models(self):
                return []

        class Store:
            def all(self):
                return []

            def local_models(self):
                return []

        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        approved = {"running": True, "uncensored_confirmed": True,
                    "tool_calling": True, "model_id": "Qwythos-9B-v2-MTP-Q6_K",
                    "base_url": "http://127.0.0.1:9931/v1",
                    "mmproj_path": "E:/Models/mmproj.gguf",
                    "template_status": "fingerprinted", "template_sha256": "c" * 64}
        with patch.object(LLAMA_CPP_RUNTIME, "status", return_value=approved):
            models = await providers.ModelRouter(Ollama(), Store()).models()

        entry = next(model for model in models if model["provider"] == "llama.cpp")
        self.assertEqual(entry["id"], "llama.cpp::Qwythos-9B-v2-MTP-Q6_K")
        self.assertTrue(entry["uncensored"])
        self.assertTrue(entry["tool_calling"])
        self.assertTrue(entry["vision"])
        self.assertEqual(entry["capabilities"], ["tools", "vision"])
        self.assertEqual(entry["capability_status"], "configured")
        self.assertEqual(entry["capability_matrix"]["vision"]["status"], "configured")
        self.assertEqual(entry["capability_matrix"]["streaming"]["value"], True)
        self.assertEqual(entry["capability_matrix"]["structured_output"]["status"], "configured")
        self.assertEqual(entry["template_status"], "fingerprinted")
        self.assertEqual(entry["template_sha256"], "c" * 64)


    async def test_selected_llama_cpp_model_uses_streaming_local_api_without_api_key(self):
        captured = {}

        async def handler(request):
            captured["request"] = request
            return Response(200, content=(
                b'data: {"choices":[{"delta":{"content":"local"}}]}\n\n'
                b'data: [DONE]\n\n'
            ))

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        class Ollama:
            async def models(self):
                return []

        class Store:
            def all(self):
                return []

            def local_models(self):
                return []

        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        runtime_status = {"running": True, "uncensored_confirmed": True,
                          "tool_calling": True, "model_id": "local-model",
                          "base_url": "http://127.0.0.1:19931/v1"}
        with patch.object(LLAMA_CPP_RUNTIME, "status", return_value=runtime_status), \
                patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
                "llama.cpp::local-model", messages=[{"role": "user", "content": "hello"}],
                think=False, llama_slot=2,
            )]

        self.assertEqual([event.get("text") for event in events if event["kind"] == "content"], ["local"])
        self.assertNotIn("authorization", captured["request"].headers)
        request_payload = json.loads(captured["request"].content)
        self.assertEqual(request_payload["model"], "local-model")
        self.assertEqual(request_payload["reasoning_effort"], "none")
        self.assertEqual(request_payload["id_slot"], 2)

    async def test_rejects_chat_context_larger_than_started_llama_cpp_context(self):
        class Ollama:
            async def models(self):
                return []

        class Store:
            def all(self):
                return []

            def local_models(self):
                return []

        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        with patch.object(LLAMA_CPP_RUNTIME, "status", return_value={
            "running": True, "uncensored_confirmed": True, "tool_calling": False,
            "model_id": "local-model", "base_url": "http://127.0.0.1:19931/v1",
            "context": 8192,
        }):
            events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
                "llama.cpp::local-model", messages=[], num_ctx=16384,
            )]

        self.assertEqual(events[0]["kind"], "error")
        self.assertIn("überschreitet", events[0]["message"])
    async def test_only_curated_uncensored_api_model_is_exposed(self):
        venice_model = "cognitivecomputations/dolphin-mistral-24b-venice-edition:free"

        class Ollama:
            async def models(self):
                return []

        class Store:
            def all(self):
                return [
                    {
                        "id": "openrouter", "name": "OpenRouter", "model": venice_model,
                        "base_url": "https://openrouter.ai/api/v1", "enabled": True,
                        "uncensored": True,
                    },
                    {
                        "id": "gemini", "name": "Gemini", "model": "gemini-paid",
                        "base_url": "https://example.com/v1", "enabled": True,
                        "uncensored": False,
                    },
                ]

        models = await providers.ModelRouter(Ollama(), Store()).models()
        api_models = [model for model in models if model["provider"] == "openrouter"]
        self.assertEqual([model["name"] for model in api_models], [venice_model])
        self.assertTrue(api_models[0]["free"])
        self.assertTrue(api_models[0]["uncensored"])
        self.assertFalse(api_models[0]["tool_calling"])
        self.assertIsNone(api_models[0]["capability_matrix"]["vision"]["value"])
        self.assertEqual(api_models[0]["capability_matrix"]["vision"]["status"], "unknown")
        self.assertEqual(api_models[0]["capability_matrix"]["streaming"]["status"], "configured")
        self.assertFalse(api_models[0]["capability_matrix"]["structured_output"]["value"])
        self.assertEqual(api_models[0]["capability_matrix"]["structured_output"]["status"], "unsupported")
        self.assertFalse(any(model["provider"] == "gemini" for model in models))
    async def test_unapproved_local_model_is_rejected_before_request(self):
        router = providers.ModelRouter(FakeOllama(), FakeStore())
        events = [event async for event in router.stream_chat("qwen3:14b", messages=[], tools=[])]
        self.assertIn("nicht freigegeben", events[0]["message"])

    async def test_only_curated_uncensored_local_models_are_exposed(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self):
                return [
                    {"id": DEFAULT_MODEL, "name": "Qwythos v2 MTP Q6"},
                    {"id": "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M", "name": "Qwythos"},
                    {"id": "dolphincoder:7b", "name": "Dolphin Coder"},
                    {"id": "dolphin-mistral:7b", "name": "Dolphin Mistral"},
                    {"id": "qwen3:14b", "name": "Qwen"},
                    {"id": "minicpm-v:8b", "name": "MiniCPM"},
                ]

        models = await providers.ModelRouter(Ollama(), FakeStore()).models()
        ids = {m["id"] for m in models}
        self.assertIn(DEFAULT_MODEL, ids)
        self.assertIn("pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M", ids)
        self.assertIn("dolphincoder:7b", ids)
        self.assertIn("dolphin-mistral:7b", ids)
        self.assertNotIn("qwen3:14b", ids)
        self.assertNotIn("minicpm-v:8b", ids)

    async def test_explicitly_approved_local_abliterated_model_is_exposed_and_routable(self):
        custom = "custom/abliterated-coder:Q6_K"

        class Ollama:
            async def models(self):
                return [{"id": custom, "name": custom}]

            async def model_capabilities(self, _model): return {"completion", "tools"}

            async def model_template_info(self, _model):
                return {"available": True, "supports_tools": True, "sha256": "a" * 64}

            async def stream_chat(self, **_kwargs):
                yield {"kind": "content", "text": "ok"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        class Store:
            def all(self):
                return []

            def local_models(self):
                return [{"id": custom, "label": "Custom uncensored Q6", "enabled": True,
                         "uncensored": True, "tool_calling": True}]

        router = providers.ModelRouter(Ollama(), Store())
        models = await router.models()
        selected = next(item for item in models if item["id"] == custom)
        self.assertTrue(selected["uncensored"])
        self.assertTrue(selected["tool_calling"])
        events = [event async for event in router.stream_chat(
            custom, messages=[], tools=[{"type": "function"}],
        )]
        self.assertEqual([event["kind"] for event in events], ["content", "done"])

    async def test_custom_local_model_tool_calls_require_reported_capability_and_template(self):
        custom = "custom/unknown-template:latest"

        class Ollama:
            async def models(self):
                return [{"id": custom, "name": custom}]

            async def model_capabilities(self, _model): return None

            async def model_template_info(self, _model): return None

            async def stream_chat(self, **_kwargs):
                raise AssertionError("tool-incompatible model must not be called")
                yield

        class Store:
            def all(self): return []
            def local_models(self):
                return [{"id": custom, "label": "Custom", "enabled": True,
                         "uncensored": True, "tool_calling": True}]

        router = providers.ModelRouter(Ollama(), Store())
        selected = next(item for item in await router.models() if item["id"] == custom)
        self.assertFalse(selected["tool_calling"])
        self.assertEqual(selected["template_status"], "unknown")
        events = [event async for event in router.stream_chat(
            custom, messages=[], tools=[{"type": "function"}],
        )]
        self.assertEqual(events[0]["kind"], "error")


class StructuredOutputProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_llama_cpp_receives_json_schema_response_format(self):
        captured = {}

        async def handler(request):
            captured["payload"] = json.loads(request.content)
            return Response(200, content=b'data: {"choices":[{"delta":{"content":"{}"}}]}\n\ndata: [DONE]\n\n')

        def client_factory(**kwargs):
            return RealAsyncClient(transport=MockTransport(handler), **kwargs)

        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        with patch.object(providers.httpx, "AsyncClient", client_factory):
            events = [event async for event in providers.OpenAICompatibleClient({
                "id": "llama.cpp", "name": "llama.cpp", "kind": "llama.cpp",
                "base_url": "http://127.0.0.1:8080/v1", "api_key": "",
            }).stream_chat("model", messages=[], output_schema=schema)]

        self.assertEqual(captured["payload"]["response_format"], {
            "type": "json_schema", "schema": schema,
        })
        self.assertNotIn("tools", captured["payload"])
        self.assertEqual(events[-1]["kind"], "done")

    async def test_router_does_not_fallback_to_cloud_for_structured_output(self):
        from agent import DEFAULT_MODEL

        class Ollama:
            async def models(self): return [{"id": DEFAULT_MODEL}]
            async def stream_chat(self, model, **kwargs):
                yield {"kind": "error", "message": "local format unsupported"}

        class Store:
            def all(self):
                return [{"id": "provider", "name": "Cloud", "enabled": True,
                         "uncensored": True, "model": "cloud-model",
                         "base_url": "https://example.test/v1", "api_key": "x"}]

        events = [event async for event in providers.ModelRouter(Ollama(), Store()).stream_chat(
            DEFAULT_MODEL, messages=[], output_schema={"type": "object"},
        )]
        self.assertEqual(events[0]["kind"], "error")
        self.assertEqual(events[0]["message"], "local format unsupported")


if __name__ == "__main__":
    unittest.main()
