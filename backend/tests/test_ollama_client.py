import sys
import unittest
import json
import hashlib
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ollama_client import OllamaClient, OllamaError


class OllamaEmbeddingTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_tool_arguments_remain_raw_for_agent_recovery(self):
        captured = {}
        class Response:
            status_code = 200

            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False

            async def aiter_lines(self):
                yield '{"message":{"tool_calls":[{"function":{"name":"read_file","arguments":"{broken"}}]},"done":true,"done_reason":"stop"}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs):
                captured["json"] = kwargs.get("json")
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("model", [])]

        self.assertEqual(events[0]["arguments"], "{broken")
        self.assertEqual(captured["json"]["keep_alive"], "10m")

    async def test_chat_retention_duration_can_be_set_per_request(self):
        captured = {}

        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"ok"},"done":true}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs):
                captured["json"] = kwargs.get("json")
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat(
                "model", [], keep_alive="5m",
            )]

        self.assertEqual(captured["json"]["keep_alive"], "5m")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_status_explains_when_local_server_connection_is_refused(self):
        class Client:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, _url):
                raise __import__("httpx").ConnectError("connection refused")

        with patch("ollama_client.httpx.AsyncClient", Client):
            result = await OllamaClient().status()

        self.assertFalse(result["available"])
        self.assertIn("Server nicht gestartet", result["error"])
        self.assertIn("127.0.0.1:11434", result["error"])

    async def test_embed_posts_batch_and_returns_vectors(self):
        captured = {}

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"embeddings": [[0.1, 0.2], [0.3, 0.4]]}

        class Client:
            def __init__(self, **kwargs):
                captured["timeout"] = kwargs["timeout"]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, json):
                captured["url"] = url
                captured["json"] = json
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            vectors = await OllamaClient().embed(["one", "two"])

        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])
        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api/embed")
        self.assertEqual(captured["json"]["model"], "nomic-embed-text:latest")
        self.assertEqual(captured["json"]["input"], ["one", "two"])
        self.assertEqual(captured["json"]["keep_alive"], "30m")


class OllamaModelDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_prompt_usage_calibrates_context_budget_per_model_and_tool_mode(self):
        client = OllamaClient()
        self.assertEqual(client.context_char_budget_factor("model"), 3.2)
        messages = [{"role": "user", "content": "x" * 900}]
        client.observe_prompt_tokens("model", messages, None, 300)
        self.assertAlmostEqual(client.context_char_budget_factor("model"), 2.7)
        self.assertEqual(client.context_char_budget_factor("other"), 3.2)

        tools = [{"type": "function", "function": {"description": "d" * 1100}}]
        client.observe_prompt_tokens("model", messages, tools, 1000)
        self.assertAlmostEqual(client.context_char_budget_factor("model", has_tools=True), 1.8495)
        self.assertEqual(client.context_char_budget_factor("model", has_tools=False), 2.7)

    def test_prompt_usage_does_not_calibrate_from_short_or_multimodal_samples(self):
        client = OllamaClient()
        client.observe_prompt_tokens("model", [{"role": "user", "content": "short"}], None, 1)
        client.observe_prompt_tokens("model", [{
            "role": "user", "content": "x" * 1000, "images": ["image"],
        }], None, 100)
        self.assertEqual(client.context_char_budget_factor("model"), 3.2)

    def test_prompt_usage_calibration_persists_without_chat_text_or_model_name(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "tokenizer-calibration.json")
            model = "private-model-alias"
            messages = [{"role": "user", "content": "private prompt " * 50}]
            client = OllamaClient(calibration_path=path)
            client.observe_prompt_tokens(model, messages, None, 300)
            expected = client.context_char_budget_factor(model)

            saved = path.read_text(encoding="utf-8")
            self.assertNotIn(model, saved)
            self.assertNotIn("private prompt", saved)
            restored = OllamaClient(calibration_path=path)

        self.assertEqual(restored.context_char_budget_factor(model), expected)
        self.assertLess(expected, 3.2)

    async def test_tokenizer_calibration_is_bound_to_the_current_model_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "tokenizer-calibration.json")
            current_digest = "1" * 64

            class Response:
                def raise_for_status(self): pass
                def json(self):
                    return {"models": [{
                        "name": "model:latest", "digest": current_digest,
                    }]}

            class Client:
                def __init__(self, **_kwargs): pass
                async def __aenter__(self): return self
                async def __aexit__(self, *args): return False
                async def get(self, _url): return Response()

            with patch("ollama_client.httpx.AsyncClient", Client):
                client = OllamaClient(calibration_path=path)
                await client.models()
                messages = [{"role": "user", "content": "x" * 900}]
                client.observe_prompt_tokens("model:latest", messages, None, 300)
                self.assertAlmostEqual(
                    client.context_char_budget_factor("model:latest"), 2.7,
                )

                current_digest = "2" * 64
                await client.models()
                self.assertEqual(client.context_char_budget_factor("model:latest"), 3.2)
                client.observe_prompt_tokens("model:latest", messages, None, 500)
                expected = client.context_char_budget_factor("model:latest")

                restored = OllamaClient(calibration_path=path)
                await restored.models()

        self.assertAlmostEqual(expected, 1.62)
        self.assertEqual(restored.context_char_budget_factor("model:latest"), expected)

    def test_corrupt_tokenizer_calibration_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "tokenizer-calibration.json")
            path.write_text("{not json", encoding="utf-8")
            client = OllamaClient(calibration_path=path)
        self.assertEqual(client.context_char_budget_factor("model"), 3.2)

    def test_legacy_name_only_tokenizer_calibration_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "tokenizer-calibration.json")
            path.write_text(json.dumps({
                "version": 1,
                "entries": [{
                    "model_sha256": hashlib.sha256(b"model").hexdigest(),
                    "has_tools": False,
                    "ratios": [1.0],
                }],
            }), encoding="utf-8")
            client = OllamaClient(calibration_path=path)

        self.assertEqual(client.context_char_budget_factor("model"), 3.2)

    def test_tokenizer_calibration_ignores_non_finite_untrusted_values(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "tokenizer-calibration.json")
            path.write_text(json.dumps({
                "version": 2,
                "entries": [{
                    "model_sha256": "0" * 64,
                    "has_tools": False,
                    "ratios": [10 ** 1000],
                }],
            }), encoding="utf-8")
            client = OllamaClient(calibration_path=path)
        self.assertEqual(client.context_char_budget_factor("model"), 3.2)

    async def test_unload_running_model_requests_zero_keep_alive(self):
        calls = []
        ps_responses = [
            {"models": [{"name": "q4:latest"}]},
            {"models": []},
        ]

        class Response:
            def raise_for_status(self): pass
            def json(self): return ps_responses.pop(0)

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, url):
                calls.append(("get", url))
                return Response()
            async def post(self, url, json):
                calls.append(("post", url, json))
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            result = await OllamaClient().unload_running_model("q4:latest")

        self.assertTrue(result)
        self.assertEqual(calls[1], ("post", "http://127.0.0.1:11434/api/generate", {
            "model": "q4:latest", "prompt": "", "stream": False, "keep_alive": 0,
        }))
        self.assertEqual([call[0] for call in calls], ["get", "post", "get"])

    async def test_unload_running_model_does_not_post_when_not_resident(self):
        calls = []

        class Response:
            def raise_for_status(self): pass
            def json(self): return {"models": [{"name": "other:latest"}]}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, _url): return Response()
            async def post(self, *args, **kwargs): calls.append((args, kwargs))

        with patch("ollama_client.httpx.AsyncClient", Client):
            result = await OllamaClient().unload_running_model("q4:latest")

        self.assertFalse(result)
        self.assertEqual(calls, [])

    async def test_unload_running_model_reports_unconfirmed_release_after_deadline(self):
        class Response:
            def raise_for_status(self): pass
            def json(self): return {"models": [{"name": "q4:latest"}]}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, _url): return Response()
            async def post(self, *_args, **_kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client), \
                patch("ollama_client.time.monotonic", side_effect=[0.0, 3.0]):
            result = await OllamaClient().unload_running_model("q4:latest")

        self.assertFalse(result)

    async def test_unload_running_model_skips_remote_endpoint(self):
        class Client:
            def __init__(self, **_kwargs):
                raise AssertionError("must not unload a remote Ollama model")

        with patch("ollama_client.httpx.AsyncClient", Client):
            self.assertFalse(await OllamaClient("https://example.invalid").unload_running_model("model"))

    async def test_running_model_memory_reports_matching_local_ps_entry(self):
        class Response:
            def raise_for_status(self): pass
            def json(self):
                return {"models": [
                    {"name": "other:latest", "size": 900, "size_vram": 700},
                    {"name": "qwythos:latest", "size": 10_000, "size_vram": 8_000,
                     "context_length": 8192},
                ]}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, url):
                self.url = url
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            usage = await OllamaClient().running_model_memory("qwythos:latest")

        self.assertEqual(usage, {
            "model_size_bytes": 10_000,
            "vram_size_bytes": 8_000,
            "context_length": 8192,
        })

    async def test_running_model_memory_skips_nonlocal_ollama_endpoints(self):
        class Client:
            def __init__(self, **_kwargs):
                raise AssertionError("remote model memory must not be queried")

        with patch("ollama_client.httpx.AsyncClient", Client):
            usage = await OllamaClient("https://example.invalid").running_model_memory("model")

        self.assertIsNone(usage)

    async def test_model_capabilities_reads_verified_show_metadata(self):
        class Response:
            def raise_for_status(self): pass
            def json(self): return {
                "capabilities": ["completion", "vision", "tools"],
                "template": "{{- if .Tools }}{{ .Tools }}{{ end }}",
            }

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, _url, json):
                self.payload = json
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            client = OllamaClient()
            capabilities = await client.model_capabilities("vision-model")
            template = await client.model_template_info("vision-model")
        self.assertEqual(capabilities, {"completion", "vision", "tools"})
        self.assertTrue(template["available"])
        self.assertTrue(template["supports_tools"])
        self.assertEqual(len(template["sha256"]), 64)

    async def test_model_template_info_uses_active_renderer_parser_metadata(self):
        class Response:
            def raise_for_status(self): pass
            def json(self): return {
                "capabilities": ["completion", "tools"],
                "template": "",
                "renderer": "qwen3",
                "parser": "qwen3",
                "template_source": "renderer_parser",
            }

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, _url, json): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            template = await OllamaClient().model_template_info("renderer-model")

        self.assertEqual(template["source"], "renderer_parser")
        self.assertEqual(template["renderer"], "qwen3")
        self.assertEqual(template["parser"], "qwen3")
        self.assertTrue(template["available"])
        self.assertTrue(template["supports_tools"])

    def test_tool_template_detection_ignores_comments_and_string_literals(self):
        from ollama_client import _template_supports_tools

        self.assertTrue(_template_supports_tools("{{ if .Tools }}{{ range .Tools }}{{ end }}"))
        self.assertTrue(_template_supports_tools("{%- if tools and tools is iterable %}{%- for tool in tools %}{% endfor %}"))
        self.assertTrue(_template_supports_tools("{{- tools | tojson -}}"))
        self.assertFalse(_template_supports_tools("Plain text mentioning .Tools only"))
        self.assertFalse(_template_supports_tools('{{ printf ".Tools" }}'))
        self.assertFalse(_template_supports_tools("{{/* .Tools is documented here */}}"))
        self.assertTrue(_template_supports_tools("{{- /* comment */ if .Tools -}}"))
        self.assertFalse(_template_supports_tools("{%- set note = 'tools are supported' -%}"))
        self.assertFalse(_template_supports_tools("{# tools are supported #}"))

    async def test_model_stop_sequences_parse_ollama_parameters_and_share_metadata_cache(self):
        calls = 0

        class Response:
            def raise_for_status(self): pass
            def json(self): return {
                "parameters": 'stop "<|im_end|>"\nstop "### User:"\nnum_ctx 8192',
                "template": "{{ .Prompt }}",
            }

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            client = OllamaClient()
            self.assertEqual(await client.model_stop_sequences("model"), [
                "<|im_end|>", "### User:",
            ])
            self.assertEqual(await client.model_context_limit("model"), None)
            self.assertEqual(await client.model_stop_sequences("model"), [
                "<|im_end|>", "### User:",
            ])
        self.assertEqual(calls, 1)

    async def test_model_stop_sequences_fall_back_to_known_end_markers_in_template(self):
        class Response:
            def raise_for_status(self): pass
            def json(self): return {
                "template": "{{ .Prompt }}<|im_end|>{{ .Response }}<|im_end|>",
            }

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, *_args, **_kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            client = OllamaClient()
            self.assertEqual(await client.model_stop_sequences("template-model"), ["<|im_end|>"])

    async def test_context_and_capabilities_share_the_same_show_metadata_cache(self):
        calls = 0

        class Response:
            def raise_for_status(self): pass
            def json(self):
                return {
                    "capabilities": ["completion", "tools"],
                    "model_info": {
                        "general.architecture": "qwen3",
                        "qwen3.context_length": 32768,
                    },
                }

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            client = OllamaClient()
            self.assertEqual(await client.model_context_limit("model"), 32768)
            self.assertEqual(await client.model_capabilities("model"), {"completion", "tools"})
            self.assertEqual(await client.model_context_limit("model"), 32768)
        self.assertEqual(calls, 1)

    async def test_model_context_limit_rejects_unreasonable_metadata(self):
        class Response:
            def raise_for_status(self): pass
            def json(self): return {
                "model_info": {
                    "general.architecture": "qwen3",
                    "qwen3.context_length": 1048577,
                },
            }

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, *_args, **_kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            self.assertIsNone(await OllamaClient().model_context_limit("bad-model"))

    async def test_model_capabilities_returns_unknown_for_missing_metadata(self):
        calls = 0

        class Response:
            def raise_for_status(self): pass
            def json(self): return {"details": {"family": "qwen"}}
        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                return Response()
        with patch("ollama_client.httpx.AsyncClient", Client):
            client = OllamaClient()
            self.assertIsNone(await client.model_capabilities("text-model"))
            self.assertIsNone(await client.model_capabilities("text-model"))
        self.assertEqual(calls, 1)

    async def test_models_normalizes_valid_records_and_skips_malformed_entries(self):
        class Response:
            def raise_for_status(self): pass
            def json(self):
                return {"models": [
                    {"name": "zeta:latest", "size": 12, "details": {"family": "qwen"}},
                    {"name": ""}, "invalid", {"name": "alpha:latest", "size": "bad", "details": []},
                ]}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, _url): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            models = await OllamaClient().models()

        self.assertEqual([model["id"] for model in models], ["alpha:latest", "zeta:latest"])
        self.assertEqual(models[0]["size"], 0)
        self.assertEqual(models[0]["details"], {})

    async def test_models_wraps_malformed_top_level_response_as_ollama_error(self):
        class Response:
            def raise_for_status(self): pass
            def json(self): return {"models": "not-a-list"}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, _url): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            with self.assertRaisesRegex(OllamaError, "Modellliste hat ein ungültiges Format"):
                await OllamaClient().models()


class OllamaChatStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_filters_model_end_markers_across_chunks(self):
        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"answer</s"},"done":false}'
                yield '{"message":{"content":">"},"done":false}'
                yield '{"message":{},"done":true,"done_reason":"stop"}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("model", [])]

        self.assertEqual("".join(event["text"] for event in events if event["kind"] == "content"), "answer")
        self.assertEqual(events[-1]["kind"], "done")

    async def test_model_specific_stop_sequence_is_used_in_ollama_stream(self):
        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"answer <|im_end|>### U"},"done":false}'
                yield '{"message":{"content":"ser:"},"done":false}'
                yield '{"message":{},"done":true,"done_reason":"stop"}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat(
                "model", [], stop_tokens=["### User:"],
            )]

        text = "".join(event["text"] for event in events if event["kind"] == "content")
        self.assertEqual(text, "answer <|im_end|>")

    async def test_stream_attaches_local_model_and_vram_sizes_to_metrics(self):
        class ChatResponse:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"ok"},"done":true,"eval_count":1,"eval_duration":1000000000}'

        class PsResponse:
            def raise_for_status(self): pass
            def json(self):
                return {"models": [{
                    "name": "local-model", "size": 10_000, "size_vram": 8_000,
                    "context_length": 8192,
                }]}

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs): return ChatResponse()
            async def get(self, _url): return PsResponse()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("local-model", [])]

        metrics = next(event for event in events if event["kind"] == "metrics")
        self.assertEqual(metrics["model_size_bytes"], 10_000)
        self.assertEqual(metrics["vram_size_bytes"], 8_000)
        self.assertEqual(metrics["context_length"], 8192)

    async def test_tool_history_uses_ollama_message_fields_and_call_indexes(self):
        captured = {}

        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"done"},"done":true}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, _method, _url, json):
                captured["payload"] = json
                return Response()

        messages = [
            {"role": "assistant", "content": "", "tool_calls": [{
                "id": "call-1", "function": {
                    "name": "read_file", "arguments": {"path": "src/app.py"},
                },
            }]},
            {"role": "tool", "tool_call_id": "call-1", "name": "read_file",
             "content": "file contents"},
        ]
        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat(
                "model", messages, top_p=0.73, top_k=31, seed=7,
            )]

        sent = captured["payload"]["messages"]
        self.assertEqual(sent[0]["tool_calls"], [{
            "type": "function",
            "function": {
                "index": 0, "name": "read_file", "arguments": {"path": "src/app.py"},
            },
        }])
        self.assertEqual(sent[1], {
            "role": "tool", "tool_name": "read_file", "content": "file contents",
        })
        self.assertEqual(captured["payload"]["options"]["top_p"], 0.73)
        self.assertEqual(captured["payload"]["options"]["top_k"], 31)
        self.assertEqual(captured["payload"]["options"]["seed"], 7)
        self.assertEqual(events[-1]["kind"], "done")

    async def test_image_bytes_are_forwarded_in_ollama_chat_payload(self):
        captured = {}

        class Response:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_lines(self):
                yield '{"message":{"content":"red"},"done":true}'

        class Client:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, _method, _url, json):
                captured["payload"] = json
                return Response()

        messages = [{"role": "user", "content": "Describe", "images": ["aW1hZ2U="]}]
        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("local", messages)]

        self.assertEqual(captured["payload"]["messages"][0]["images"], ["aW1hZ2U="])
        self.assertEqual(events[0], {"kind": "content", "text": "red"})

    async def test_completed_stream_includes_generation_metrics(self):
        class Response:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_lines(self):
                yield '{"message":{"content":"ok"},"done":true,"done_reason":"stop","total_duration":2000000000,"load_duration":300000000,"prompt_eval_count":300,"prompt_eval_cached_count":120,"prompt_eval_duration":400000000,"eval_count":40,"eval_duration":1000000000}'

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, *args, **kwargs):
                return Response()

        ollama = OllamaClient()
        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in ollama.stream_chat(
                "model", [{"role": "user", "content": "x" * 600}],
            )]

        metrics = next(event for event in events if event["kind"] == "metrics")
        self.assertEqual(metrics["eval_count"], 40)
        self.assertEqual(metrics["prompt_eval_count"], 300)
        self.assertEqual(metrics["prompt_cached_tokens"], 120)
        self.assertEqual(metrics["total_duration"], 2_000_000_000)
        self.assertEqual(metrics["tokens_per_second"], 40.0)
        self.assertEqual(metrics["prompt_tokens_per_second"], 750.0)
        self.assertEqual(metrics["generation_tokens_per_second"], 40.0)
        self.assertEqual(metrics["load_duration_ms"], 300.0)
        self.assertEqual(metrics["prompt_eval_duration_ms"], 400.0)
        self.assertEqual(metrics["eval_duration_ms"], 1000.0)
        self.assertLess(ollama.context_char_budget_factor("model"), 3.2)

    async def test_cached_prompt_metric_rejects_counts_above_total_prompt(self):
        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{},"done":true,"prompt_eval_count":100,"prompt_eval_cached_count":101}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("model", [])]

        metrics = next(event for event in events if event["kind"] == "metrics")
        self.assertNotIn("prompt_cached_tokens", metrics)

    async def test_length_error_includes_token_usage_and_keeps_partial_content(self):
        class Response:
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_lines(self):
                yield '{"message":{"content":"partial"},"done":false}'
                yield '{"message":{"tool_calls":[{"function":{"name":"read_file","arguments":{"path":"notes.txt"}}}]},"done":false}'
                yield '{"message":{},"done":true,"done_reason":"length","eval_count":3072,"prompt_eval_count":4900}'

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, *args, **kwargs):
                return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("model", [])]

        self.assertEqual(events[0], {"kind": "content", "text": "partial"})
        error = next(event for event in events if event["kind"] == "error")
        self.assertEqual(error["done_reason"], "length")
        self.assertEqual(error["eval_count"], 3072)
        self.assertEqual(error["prompt_eval_count"], 4900)

    async def test_stream_without_terminal_done_chunk_reports_truncation(self):
        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"partial"},"done":false}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("model", [])]

        self.assertEqual(events[0], {"kind": "content", "text": "partial"})
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("ohne Abschluss", events[-1]["message"])
        self.assertNotIn("tool", [event["kind"] for event in events])

    async def test_stream_with_malformed_json_is_incomplete_even_if_done_follows(self):
        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"partial"},"done":false}'
                yield '{broken-json'
                yield '{"done":true,"done_reason":"stop"}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, *args, **kwargs): return Response()

        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat("model", [])]

        self.assertEqual(events[0], {"kind": "content", "text": "partial"})
        self.assertEqual(events[-1]["kind"], "error")
        self.assertIn("unvollständig", events[-1]["message"].lower())
        self.assertNotIn("done", [event["kind"] for event in events])


    async def test_tool_calls_are_released_only_after_successful_terminal_chunk(self):
        for reason, expected in [("stop", ["tool", "done"]), ("length", ["error"])]:
            with self.subTest(reason=reason):
                class Response:
                    status_code = 200

                    async def __aenter__(self): return self
                    async def __aexit__(self, *args): return False

                    async def aiter_lines(self):
                        yield '{"message":{"tool_calls":[{"function":{"name":"read_file","arguments":{"path":"notes.txt"}}}]},"done":false}'
                        yield '{"done":true,"done_reason":"' + reason + '"}'

                class Client:
                    def __init__(self, **_kwargs): pass
                    async def __aenter__(self): return self
                    async def __aexit__(self, *args): return False
                    def stream(self, *args, **kwargs): return Response()

                with patch("ollama_client.httpx.AsyncClient", Client):
                    events = [event async for event in OllamaClient().stream_chat("model", [])]

                self.assertEqual([event["kind"] for event in events], expected)
                if reason == "stop":
                    self.assertEqual(events[0]["arguments"], {"path": "notes.txt"})


class StructuredOutputAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_ollama_receives_json_schema_format(self):
        captured = {}

        class Response:
            status_code = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def aiter_lines(self):
                yield '{"message":{"content":"{\\"ok\\":true}"},"done":true}'

        class Client:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def stream(self, _method, _url, json):
                captured["payload"] = json
                return Response()

        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}},
                  "required": ["ok"], "additionalProperties": False}
        with patch("ollama_client.httpx.AsyncClient", Client):
            events = [event async for event in OllamaClient().stream_chat(
                "model", [{"role": "user", "content": "give json"}],
                output_schema=schema,
            )]

        self.assertEqual(captured["payload"]["format"], schema)
        self.assertFalse(captured["payload"].get("tools"))
        self.assertEqual(events[-1]["kind"], "done")


if __name__ == "__main__":
    unittest.main()
