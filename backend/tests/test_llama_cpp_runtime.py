import hashlib
import json
import os
import subprocess
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llama_cpp_runtime
from llama_cpp_runtime import (
    LlamaCppRuntime, LlamaCppRuntimeError, _file_content_hashes,
    _parse_gpu_memory_csv, _parse_kv_cache_metrics, _parse_prompt_cache_metrics,
    _parse_slot_metrics, _prompt_cache_scope_fingerprint, _validate_slot_filename,
    _startup_progress_message,
)


def _gguf(chat_template=None):
    def string(value):
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw
    metadata = [
        ("general.architecture", 8, string("llama")),
        ("llama.context_length", 4, struct.pack("<I", 4096)),
    ]
    if chat_template is not None:
        metadata.append(("tokenizer.chat_template", 8, string(chat_template)))
    data = b"GGUF" + struct.pack("<IQQ", 3, 1, len(metadata))
    for key, value_type, value in metadata:
        data += string(key) + struct.pack("<I", value_type) + value
    data += string("token_embd.weight") + struct.pack("<I", 1)
    data += struct.pack("<QIQ", 32, 0, 0)
    data += bytes((-len(data)) % 32) + bytes(32)
    return data


class LlamaCppRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exe = self.root / ("llama-server.exe" if os.name == "nt" else "llama-server")
        self.model = self.root / "model.gguf"
        self.exe.write_bytes(b"server")
        self.model.write_bytes(_gguf())
        self.runtime = LlamaCppRuntime()

    def tearDown(self):
        self.runtime.stop()
        self.temp.cleanup()

    def test_projector_can_run_on_cpu(self):
        projector = self.root / "projector.gguf"
        projector.write_bytes(_gguf())
        import gguf_inspector
        original = gguf_inspector.inspect_gguf
        def inspect(path):
            if Path(path) == projector:
                return json.dumps({"success": True, "architecture": "clip"})
            return original(path)
        with patch.object(gguf_inspector, "inspect_gguf", side_effect=inspect):
            command = self.runtime.build_command(str(self.exe), str(self.model),
                context=4096, mmproj_path=str(projector), mmproj_offload=False)
            self.assertIn("--no-mmproj-offload", command)
            gpu = self.runtime.build_command(str(self.exe), str(self.model), context=4096, mmproj_path=str(projector))
            self.assertNotIn("--no-mmproj-offload", gpu)
        with self.assertRaises(LlamaCppRuntimeError):
            self.runtime.build_command(str(self.exe), str(self.model), context=4096, mmproj_offload="false")

    def test_builds_loopback_command_with_runtime_resource_parameters(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096, threads=8,
            gpu_layers=33, port=19931,
        )
        self.assertEqual(command[0], str(self.exe.resolve()))
        self.assertIn("--ctx-size", command)
        self.assertEqual(command[command.index("--ctx-size") + 1], "4096")
        self.assertEqual(command[command.index("--threads") + 1], "8")
        self.assertEqual(command[command.index("--n-gpu-layers") + 1], "33")
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")
        self.assertEqual(command[command.index("--port") + 1], "19931")
        self.assertEqual(command[command.index("--flash-attn") + 1], "auto")
        self.assertEqual(command[command.index("--log-verbosity") + 1], "4")
        self.assertEqual(command[command.index("--cache-type-k") + 1], "f16")
        self.assertEqual(command[command.index("--cache-type-v") + 1], "f16")
        self.assertIn("--cache-prompt", command)
        self.assertEqual(command[command.index("--cache-reuse") + 1], "0")
        self.assertIn("--metrics", command)

    def test_builds_reranking_command_for_local_cpu_rank_pooling(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096, threads=4,
            gpu_layers=0, port=19932, reranking=True,
        )

        self.assertIn("--embedding", command)
        self.assertIn("--reranking", command)
        self.assertEqual(command[command.index("--pooling") + 1], "rank")
        self.assertEqual(command[command.index("--n-gpu-layers") + 1], "0")
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")
        self.assertEqual(command[command.index("--port") + 1], "19932")

    def test_reranking_runtime_requires_supported_endpoint_and_tracks_cpu_mode(self):
        process = Mock(pid=4243)
        process.poll.return_value = None
        help_result = Mock(returncode=0, stdout=(
            "--metrics\n--embedding, --embeddings\n--pooling {none,mean,rank}\n--reranking\n"
        ))
        response = Mock()
        response.read.return_value = b""
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch("llama_cpp_runtime.subprocess.run", return_value=help_result), \
                patch("llama_cpp_runtime.urllib.request.urlopen", return_value=response), \
                patch("llama_cpp_runtime.subprocess.Popen", return_value=process) as popen, \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True):
            status = self.runtime.start(
                str(self.exe), str(self.model), context=4096, threads=4,
                gpu_layers=0, port=19932, reranking=True,
            )
            self.assertTrue(status["running"])
            self.assertTrue(status["reranking"])
            self.assertFalse(status["uncensored_confirmed"])
            self.assertTrue(self.runtime.stop()["stopped"])

        command = popen.call_args.args[0]
        self.assertIn("--reranking", command)
        self.assertEqual(command[command.index("--n-gpu-layers") + 1], "0")

    def test_reranking_runtime_rejects_server_build_without_ranking_support(self):
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                    returncode=0, stdout="--metrics --model --port",
                )), patch("llama_cpp_runtime.subprocess.Popen") as popen:
            with self.assertRaisesRegex(LlamaCppRuntimeError, "unterstützt nicht"):
                self.runtime.start(
                    str(self.exe), str(self.model), context=4096,
                    gpu_layers=0, port=19932, reranking=True,
                )
        popen.assert_not_called()

    def test_auto_gpu_layer_selection_is_supported_for_vram_fit(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096, gpu_layers="auto",
            gpu_fit_target_mib=1536, fit_context_min=2048,
        )
        self.assertEqual(command[command.index("--n-gpu-layers") + 1], "auto")
        self.assertEqual(command[command.index("--fit") + 1], "on")
        self.assertEqual(command[command.index("--fit-target") + 1], "1536")
        self.assertEqual(command[command.index("--fit-ctx") + 1], "2048")

    def test_flash_attention_and_quantized_kv_cache_are_passed_to_command(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096,
            flash_attention="on", cache_type_k="q8_0", cache_type_v="q8_0",
        )
        self.assertEqual(command[command.index("--flash-attn") + 1], "on")
        self.assertEqual(command[command.index("--cache-type-k") + 1], "q8_0")
        self.assertEqual(command[command.index("--cache-type-v") + 1], "q8_0")

    def test_flash_attention_and_kv_cache_types_reject_unknown_values(self):
        for options in (
            {"flash_attention": "sometimes"},
            {"cache_type_k": "q2_0"},
            {"cache_type_v": "q2_0"},
        ):
            with self.subTest(options=options), self.assertRaises(LlamaCppRuntimeError):
                self.runtime.build_command(str(self.exe), str(self.model), **options)

    def test_start_rejects_kv_type_not_listed_by_server(self):
        help_text = (
            "-ctk, --cache-type-k TYPE\n  allowed values: f16, q8_0\n"
            "-ctv, --cache-type-v TYPE\n  allowed values: f16, q8_0\n"
        )
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                returncode=0, stdout=help_text,
        )), patch("llama_cpp_runtime.subprocess.Popen") as popen:
            with self.assertRaisesRegex(LlamaCppRuntimeError, "q4_0"):
                self.runtime.start(
                    str(self.exe), str(self.model), context=4096,
                    cache_type_k="q4_0", cache_prompt=False,
                    uncensored_confirmed=True,
                )

        popen.assert_not_called()

    def test_start_rejects_quantized_cache_when_server_omits_option(self):
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                returncode=0, stdout="--model --ctx-size --port",
        )), patch("llama_cpp_runtime.subprocess.Popen") as popen:
            with self.assertRaisesRegex(LlamaCppRuntimeError, "--cache-type-k"):
                self.runtime.start(
                    str(self.exe), str(self.model), context=4096,
                    cache_type_k="q8_0", cache_prompt=False,
                    uncensored_confirmed=True,
                )

        popen.assert_not_called()

    def test_default_f16_cache_omits_unsupported_flags_and_clears_env_overrides(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                returncode=0, stdout="--model --ctx-size --port",
        )), patch("llama_cpp_runtime.subprocess.Popen", return_value=process) as popen, \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True), \
                patch.dict(os.environ, {
                    "LLAMA_ARG_FLASH_ATTN": "on",
                    "LLAMA_ARG_CACHE_TYPE_K": "q4_0",
                    "LLAMA_ARG_CACHE_TYPE_V": "q4_0",
                }):
            self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                cache_prompt=False, uncensored_confirmed=True,
            )

        command = popen.call_args.args[0]
        self.assertNotIn("--flash-attn", command)
        self.assertNotIn("--cache-type-k", command)
        self.assertNotIn("--cache-type-v", command)
        child_env = popen.call_args.kwargs["env"]
        self.assertNotIn("LLAMA_ARG_FLASH_ATTN", child_env)
        self.assertNotIn("LLAMA_ARG_CACHE_TYPE_K", child_env)
        self.assertNotIn("LLAMA_ARG_CACHE_TYPE_V", child_env)

    def test_start_rejects_explicit_flash_attention_when_server_omits_it(self):
        help_text = (
            "-ctk, --cache-type-k TYPE\n  allowed values: f16\n"
            "-ctv, --cache-type-v TYPE\n  allowed values: f16\n"
        )
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                returncode=0, stdout=help_text,
        )), patch("llama_cpp_runtime.subprocess.Popen") as popen:
            with self.assertRaisesRegex(LlamaCppRuntimeError, "--flash-attn"):
                self.runtime.start(
                    str(self.exe), str(self.model), context=4096,
                    flash_attention="on", cache_prompt=False,
                    uncensored_confirmed=True,
                )

        popen.assert_not_called()

    def test_start_rejects_flash_mode_absent_from_server_choice_list(self):
        help_text = (
            "-fa, --flash-attn [on|off]\n"
            "-ctk, --cache-type-k TYPE\n  allowed values: f16\n"
            "-ctv, --cache-type-v TYPE\n  allowed values: f16\n"
        )
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                returncode=0, stdout=help_text,
        )), patch("llama_cpp_runtime.subprocess.Popen") as popen:
            with self.assertRaisesRegex(LlamaCppRuntimeError, "auto"):
                self.runtime.start(
                    str(self.exe), str(self.model), context=4096,
                    flash_attention="auto", cache_prompt=False,
                    uncensored_confirmed=True,
                )

        popen.assert_not_called()

    def test_prompt_and_prefix_cache_options_are_passed_to_command(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096,
            cache_prompt=True, cache_reuse=128,
        )
        self.assertIn("--cache-prompt", command)
        self.assertEqual(command[command.index("--cache-reuse") + 1], "128")
        disabled = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096, cache_prompt=False,
        )
        self.assertIn("--no-cache-prompt", disabled)

    def test_prompt_cache_scope_binds_model_template_context_and_runtime_generation(self):
        other_model = self.root / "other.gguf"
        other_model.write_bytes(_gguf())
        base = {
            "server_path": str(self.exe), "model_path": str(self.model),
            "mmproj_path": None, "runtime_generation": "generation-a",
            "context": 4096, "template_sha256": "template-a",
            "cache_prompt": True, "cache_reuse": 0,
            "cache_type_k": "f16", "cache_type_v": "f16",
        }
        fingerprint = _prompt_cache_scope_fingerprint(**base)

        self.assertEqual(fingerprint, _prompt_cache_scope_fingerprint(**base))
        for key, value in (
            ("runtime_generation", "generation-b"),
            ("model_path", str(other_model)),
            ("context", 8192),
            ("template_sha256", "template-b"),
            ("cache_reuse", 128),
        ):
            with self.subTest(key=key):
                changed = {**base, key: value}
                self.assertNotEqual(
                    fingerprint, _prompt_cache_scope_fingerprint(**changed),
                )
        self.assertNotEqual(fingerprint, _prompt_cache_scope_fingerprint(
            **base, content_hashes={"model": "a" * 64},
        ))

    def test_full_file_hashes_are_cached_by_file_identity_and_rechecked_on_change(self):
        cache_path = self.root / "file-hashes.json"
        model = self.root / "content.gguf"
        model.write_bytes(b"abc")

        with patch("llama_cpp_runtime._sha256_file",
                   wraps=llama_cpp_runtime._sha256_file) as hasher:
            first = _file_content_hashes({"model": str(model)}, cache_path)
            second = _file_content_hashes({"model": str(model)}, cache_path)

        self.assertEqual(hasher.call_count, 1)
        self.assertEqual(first, {"model": hashlib.sha256(b"abc").hexdigest()})
        self.assertEqual(second, first)

        model.write_bytes(b"abd")
        third = _file_content_hashes({"model": str(model)}, cache_path)
        self.assertEqual(third, {"model": hashlib.sha256(b"abd").hexdigest()})

    def test_start_rebinds_prompt_cache_scope_when_model_content_hash_changes(self):
        slot_dir = self.root / "slot-cache"
        process_one = Mock(pid=4242)
        process_one.poll.return_value = None
        process_two = Mock(pid=4243)
        process_two.poll.return_value = None
        help_result = Mock(returncode=0, stdout=(
            "--metrics\n--slots\n--slot-save-path PATH\n"
        ))
        with patch("llama_cpp_runtime.subprocess.run", return_value=help_result), \
                patch("llama_cpp_runtime.subprocess.Popen",
                      side_effect=[process_one, process_two]), \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True):
            first = self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                uncensored_confirmed=True, slot_save_path=str(slot_dir),
            )
            first_scope = first["prompt_cache_scope_sha256"]
            first_hash = first["model_sha256"]
            self.runtime.stop()
            self.model.write_bytes(_gguf() + b"changed")
            second = self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                uncensored_confirmed=True, slot_save_path=str(slot_dir),
            )

        self.assertRegex(first_hash or "", r"^[0-9a-f]{64}$")
        self.assertNotEqual(second["model_sha256"], first_hash)
        self.assertNotEqual(second["prompt_cache_scope_sha256"], first_scope)

    def test_started_runtime_exposes_prompt_cache_scope_and_stop_discards_it(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                    returncode=0, stdout="--metrics --model --ctx-size --port",
                )), patch("llama_cpp_runtime.subprocess.Popen", return_value=process), \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True):
            started = self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                uncensored_confirmed=True,
            )
            scope = started.get("prompt_cache_scope_sha256")
            self.assertRegex(scope or "", r"^[0-9a-f]{64}$")
            self.runtime.stop()

        self.assertNotIn("prompt_cache_scope_sha256", self.runtime.status())

    def test_prefix_cache_reuse_requires_prompt_cache_and_valid_bounds(self):
        for options in (
            {"cache_prompt": False, "cache_reuse": 128},
            {"cache_reuse": -1},
            {"cache_reuse": 4097},
        ):
            with self.subTest(options=options), self.assertRaises(LlamaCppRuntimeError):
                self.runtime.build_command(str(self.exe), str(self.model), **options)

    def test_parses_cumulative_prompt_cache_metrics(self):
        metrics = """# HELP llamacpp:prompt_tokens_total Number of prompt tokens processed.
# TYPE llamacpp:prompt_tokens_total counter
llamacpp:prompt_tokens_total 1200
# HELP llamacpp:prompt_tokens_cached_total Number of prompt tokens reused from cache.
# TYPE llamacpp:prompt_tokens_cached_total counter
llamacpp:prompt_tokens_cached_total 800
"""
        self.assertEqual(_parse_prompt_cache_metrics(metrics), {
            "processed_tokens_total": 1200,
            "reused_tokens_total": 800,
            "reuse_ratio": 0.4,
        })

    def test_prompt_cache_metrics_parser_ignores_malformed_and_non_finite_values(self):
        self.assertIsNone(_parse_prompt_cache_metrics(
            "llamacpp:prompt_tokens_total NaN\n"
            "llamacpp:prompt_tokens_cached_total -1\n"
        ))

    def test_prompt_cache_metrics_preserve_large_integer_counters_exactly(self):
        self.assertEqual(_parse_prompt_cache_metrics(
            "llamacpp:prompt_tokens_total 9007199254740993\n"
            "llamacpp:prompt_tokens_cached_total 1\n"
        ), {
            "processed_tokens_total": 9007199254740993,
            "reused_tokens_total": 1,
            "reuse_ratio": 1 / 9007199254740994,
        })

    def test_builds_slots_endpoint_and_slot_save_path_flags(self):
        slot_dir = self.root / "slot-cache"
        slot_dir.mkdir()
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096,
            slot_save_path=str(slot_dir),
        )
        self.assertIn("--slots", command)
        self.assertEqual(
            command[command.index("--slot-save-path") + 1],
            str(slot_dir.resolve()),
        )

    def test_slot_filename_rejects_traversal_separators_and_non_ascii(self):
        for value in ("", "../slot.bin", "a/b.bin", "a..b.bin", "ä.bin", 17):
            with self.subTest(value=value), self.assertRaises(LlamaCppRuntimeError):
                _validate_slot_filename(value)
        self.assertEqual(_validate_slot_filename("chat-7.bin"), "chat-7.bin")

    def test_parses_live_slot_metrics_without_copying_request_params(self):
        payload = [
            {
                "id": 0, "id_task": 9, "n_ctx": 512, "n_prompt_tokens": 16,
                "n_prompt_tokens_processed": 0, "n_prompt_tokens_cache": 12,
                "is_processing": False,
                "params": {"seed": 7, "chat_format": "peg-native"},
                "next_token": [{"has_next_token": False, "n_decoded": 4}],
            },
            {"id": 1, "n_ctx": 512, "is_processing": False},
        ]
        parsed = _parse_slot_metrics(json.dumps(payload))
        self.assertEqual(parsed["slot_count"], 2)
        self.assertEqual(parsed["cached_prompt_tokens_total"], 12)
        self.assertEqual(parsed["slots"][0]["n_prompt_tokens_cache"], 12)
        self.assertEqual(parsed["slots"][0]["next_token_n_decoded"], 4)
        self.assertNotIn("params", parsed["slots"][0])
        self.assertIsNone(_parse_slot_metrics('{"slots": []}'))

    def test_slot_action_posts_validated_filename_to_local_slots_endpoint(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        slot_dir = self.root / "slot-cache"
        slot_dir.mkdir()
        self.runtime._process = process
        self.runtime._config = {
            "port": 19931, "slot_save_path": str(slot_dir),
            "slot_save_supported": True,
        }
        response = Mock()
        response.read.return_value = json.dumps({
            "id_slot": 0, "filename": "chat-7.bin", "n_saved": 16,
            "n_written": 1_835_992, "timings": {"save_ms": 3.4},
        }).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch("llama_cpp_runtime.urllib.request.urlopen", return_value=response) as urlopen:
            result = self.runtime.slot_action(0, "save", "chat-7.bin")

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://127.0.0.1:19931/slots/0?action=save",
        )
        self.assertEqual(json.loads(request.data), {"filename": "chat-7.bin"})
        self.assertEqual(result["n_saved"], 16)
        self.assertEqual(result["timings_ms"], {"save_ms": 3.4})

    def test_slot_action_requires_running_slot_save_runtime(self):
        for action, filename in (("save", "chat.bin"), ("restore", "chat.bin")):
            with self.subTest(action=action), self.assertRaisesRegex(
                LlamaCppRuntimeError, "läuft keine|nicht verfügbar",
            ):
                self.runtime.slot_action(0, action, filename)
        process = Mock(pid=4242)
        process.poll.return_value = None
        slot_dir = self.root / "slot-cache"
        slot_dir.mkdir()
        self.runtime._process = process
        self.runtime._config = {
            "port": 19931, "slot_save_path": str(slot_dir),
            "slot_save_supported": True,
        }
        with self.assertRaisesRegex(LlamaCppRuntimeError, "Slot-Dateiname"):
            self.runtime.slot_action(0, "save", "../chat.bin")

    def test_start_exposes_slot_save_configuration_when_build_supports_it(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        slot_dir = self.root / "slot-cache"
        slot_dir.mkdir()
        help_result = Mock(returncode=0, stdout=(
            "--metrics\n--slots\n--slot-save-path PATH\n"
        ))
        with patch("llama_cpp_runtime.subprocess.run", return_value=help_result), \
                patch("llama_cpp_runtime.subprocess.Popen", return_value=process) as popen, \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True):
            status = self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                uncensored_confirmed=True, slot_save_path=str(slot_dir),
            )

        command = popen.call_args.args[0]
        self.assertIn("--slots", command)
        self.assertEqual(
            command[command.index("--slot-save-path") + 1],
            str(slot_dir.resolve()),
        )
        self.assertTrue(status["slots_enabled"])
        self.assertTrue(status["slot_save_supported"])
        self.assertEqual(status["slot_save_path"], str(slot_dir.resolve()))

    def test_status_exposes_cumulative_prompt_cache_metrics_from_local_server(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "model_id": "test", "port": 19931, "metrics_enabled": True,
        }
        response = Mock()
        response.read.return_value = (
            b"llamacpp:prompt_tokens_total 1200\n"
            b"llamacpp:prompt_tokens_cached_total 800\n"
        )
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch("llama_cpp_runtime.urllib.request.urlopen", return_value=response) as request:
            result = self.runtime.status()

        self.assertEqual(result["prompt_cache_metrics"], {
            "processed_tokens_total": 1200,
            "reused_tokens_total": 800,
            "reuse_ratio": 0.4,
        })
        request.assert_called_once()

    def test_status_exposes_live_slot_cache_state_from_local_slots_endpoint(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "model_id": "test", "port": 19931,
            "metrics_enabled": False, "slots_enabled": True,
        }

        def urlopen(url, timeout=None):
            response = Mock()
            response.read.return_value = json.dumps([{
                "id": 0, "n_ctx": 512, "n_prompt_tokens": 16,
                "n_prompt_tokens_cache": 12, "is_processing": False,
            }]).encode()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            return response

        with patch("llama_cpp_runtime.urllib.request.urlopen", side_effect=urlopen) as request:
            result = self.runtime.status()

        self.assertEqual(result["slots"]["slot_count"], 1)
        self.assertEqual(result["slots"]["cached_prompt_tokens_total"], 12)
        self.assertIn("/slots", request.call_args.args[0])

    def test_status_omits_prompt_cache_metrics_when_server_does_not_expose_them(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "model_id": "test", "port": 19931, "metrics_enabled": True,
        }
        with patch("llama_cpp_runtime.urllib.request.urlopen", side_effect=OSError("not ready")):
            result = self.runtime.status()
        self.assertNotIn("prompt_cache_metrics", result)

    def test_vram_fit_settings_reject_a_minimum_context_above_requested_context(self):
        with self.assertRaisesRegex(LlamaCppRuntimeError, "Fit-Mindestkontext"):
            self.runtime.build_command(
                str(self.exe), str(self.model), context=4096,
                gpu_fit_target_mib=1024, fit_context_min=8192,
            )

    def test_zero_gpu_layers_selects_cpu_only_inference(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096, gpu_layers=0,
        )
        self.assertEqual(command[command.index("--n-gpu-layers") + 1], "0")

    def test_parse_gpu_memory_csv_reads_total_used_and_free_bytes(self):
        parsed = _parse_gpu_memory_csv(
            "0, NVIDIA GeForce RTX 4090, 24576, 10240, 14336\n"
        )
        self.assertEqual(parsed["total_bytes"], 24576 * 1024 * 1024)
        self.assertEqual(parsed["used_bytes"], 10240 * 1024 * 1024)
        self.assertEqual(parsed["free_bytes"], 14336 * 1024 * 1024)
        self.assertEqual(parsed["source"], "nvidia-smi")

    def test_parse_gpu_memory_csv_rejects_incomplete_output(self):
        self.assertIsNone(_parse_gpu_memory_csv("0, GPU, 24576, 10240\n"))
        self.assertIsNone(_parse_gpu_memory_csv("nvidia-smi: not found\n"))

    def test_status_can_include_live_gpu_reserve(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "port": 19931, "gpu_fit_target_mib": 2048,
        }
        llama_cpp_runtime._GPU_MEMORY_CACHE["at"] = 0.0
        llama_cpp_runtime._GPU_MEMORY_CACHE["value"] = None
        result = Mock(returncode=0, stdout=(
            "0, NVIDIA GeForce RTX 4090, 24576, 10240, 14336\n"
        ))
        with patch("shutil.which", return_value="nvidia-smi"), \
                patch("llama_cpp_runtime.subprocess.run", return_value=result):
            status = self.runtime.status(include_gpu_memory=True)

        gpu = status["gpu_memory"]
        self.assertEqual(gpu["total_bytes"], 24576 * 1024 * 1024)
        self.assertEqual(gpu["used_bytes"], 10240 * 1024 * 1024)
        self.assertEqual(gpu["free_bytes"], 14336 * 1024 * 1024)
        self.assertEqual(gpu["reserve_target_bytes"], 2048 * 1024 * 1024)
        self.assertEqual(gpu["reserve_headroom_bytes"], 12288 * 1024 * 1024)
        self.assertEqual(gpu["source"], "nvidia-smi")
        self.assertNotIn("gpu_memory", self.runtime.status())

    def test_status_omits_gpu_memory_when_query_fails(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"port": 19931}
        llama_cpp_runtime._GPU_MEMORY_CACHE["at"] = 0.0
        llama_cpp_runtime._GPU_MEMORY_CACHE["value"] = None
        with patch("shutil.which", return_value=None):
            status = self.runtime.status(include_gpu_memory=True)
        self.assertNotIn("gpu_memory", status)

    def test_failed_gpu_memory_query_is_cached_during_poll_interval(self):
        llama_cpp_runtime._GPU_MEMORY_CACHE.update({"at": 0.0, "value": None})
        with patch("shutil.which", return_value="nvidia-smi"), \
                patch("llama_cpp_runtime.time.monotonic", side_effect=[100.0, 100.1]), \
                patch("llama_cpp_runtime.subprocess.run",
                      side_effect=subprocess.TimeoutExpired("nvidia-smi", 1.5)) as run:
            self.assertIsNone(llama_cpp_runtime._query_gpu_memory_snapshot())
            self.assertIsNone(llama_cpp_runtime._query_gpu_memory_snapshot())

        run.assert_called_once()

    def test_resource_usage_reports_runtime_process_ram_and_vram(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"port": 19931}
        memory = Mock(rss=3_221_225_472)
        with patch("psutil.Process") as psutil_process, \
                patch("shutil.which", return_value="nvidia-smi"), \
                patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                    returncode=0, stdout="4242, 4096\n9999, 512\n",
                )):
            psutil_process.return_value.memory_info.return_value = memory
            usage = self.runtime.resource_usage("http://127.0.0.1:19931/v1")

        self.assertEqual(usage, {
            "process_memory_bytes": 3_221_225_472,
            "process_vram_bytes": 4_294_967_296,
            "peak_process_memory_bytes": 3_221_225_472,
            "peak_process_vram_bytes": 4_294_967_296,
        })

    def test_resource_usage_includes_opaque_prompt_cache_scope(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "port": 19931,
            "prompt_cache_scope_sha256": "a" * 64,
        }
        with patch("psutil.Process") as psutil_process, patch(
            "shutil.which", return_value=None,
        ):
            psutil_process.return_value.memory_info.return_value.rss = 1024
            usage = self.runtime.resource_usage("http://127.0.0.1:19931/v1")

        self.assertEqual(usage["prompt_cache_scope_sha256"], "a" * 64)

    def test_resource_usage_tracks_peak_memory_and_vram_for_the_runtime(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"port": 19931}
        process_handle = Mock()
        process_handle.memory_info.side_effect = [
            Mock(rss=1_000_000), Mock(rss=2_000_000),
        ]
        nvidia_responses = [
            Mock(returncode=0, stdout="4242, 100\n"),
            Mock(returncode=0, stdout="4242, 50\n"),
        ]
        with patch("psutil.Process", return_value=process_handle), \
                patch("shutil.which", return_value="nvidia-smi"), \
                patch("llama_cpp_runtime.subprocess.run", side_effect=nvidia_responses):
            first = self.runtime.resource_usage("http://127.0.0.1:19931/v1")
            second = self.runtime.resource_usage("http://127.0.0.1:19931/v1")

        self.assertEqual(first["process_vram_bytes"], 100 * 1024 * 1024)
        self.assertEqual(first["peak_process_vram_bytes"], 100 * 1024 * 1024)
        self.assertEqual(second["process_vram_bytes"], 50 * 1024 * 1024)
        self.assertEqual(second["peak_process_vram_bytes"], 100 * 1024 * 1024)
        self.assertEqual(second["process_memory_bytes"], 2_000_000)
        self.assertEqual(second["peak_process_memory_bytes"], 2_000_000)
        self.assertEqual(self.runtime.status()["resource_peaks"], {
            "process_memory_bytes": 2_000_000,
            "process_vram_bytes": 100 * 1024 * 1024,
        })

    def test_resource_usage_tracks_kv_cache_peak_when_allocation_shrinks(self):
        log_path = self.root / "llama.log"
        log_path.write_text(
            "llama_kv_cache: CUDA0 KV buffer size = 64.00 MiB\n"
            "llama_kv_cache: size = 64.00 MiB (2048 cells, 16 layers, 1/1 seqs), "
            "K (q8_0): 32.00 MiB, V (q8_0): 32.00 MiB\n",
            encoding="utf-8",
        )
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"port": 19931, "log_path": str(log_path)}
        with patch("psutil.Process", side_effect=ImportError), patch(
            "shutil.which", return_value=None,
        ):
            first = self.runtime.resource_usage("http://127.0.0.1:19931/v1")
            self.runtime._log_offset = len(log_path.read_bytes())
            log_path.write_text(
                log_path.read_text(encoding="utf-8")
                + "llama_kv_cache: CUDA0 KV buffer size = 34.00 MiB\n"
                + "llama_kv_cache: size = 34.00 MiB (2048 cells, 8 layers, 1/1 seqs), "
                + "K (q8_0): 17.00 MiB, V (q8_0): 17.00 MiB\n",
                encoding="utf-8",
            )
            second = self.runtime.resource_usage("http://127.0.0.1:19931/v1")

        self.assertEqual(first["kv_cache_bytes"], 64 * 1024 * 1024)
        self.assertEqual(first["peak_kv_cache_bytes"], 64 * 1024 * 1024)
        self.assertEqual(second["kv_cache_bytes"], 34 * 1024 * 1024)
        self.assertEqual(second["peak_kv_cache_bytes"], 64 * 1024 * 1024)
        self.assertEqual(self.runtime.status()["resource_peaks"]["kv_cache_bytes"], 64 * 1024 * 1024)

    def test_resource_peaks_are_reset_on_start_and_retained_after_stop(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._resource_peaks = {"process_vram_bytes": 999}
        help_result = Mock(returncode=0, stdout="--metrics\n")
        response = Mock()
        response.read.return_value = b""
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch("llama_cpp_runtime.subprocess.run", return_value=help_result), \
                patch("llama_cpp_runtime.urllib.request.urlopen", return_value=response), \
                patch("llama_cpp_runtime.subprocess.Popen", return_value=process), \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True):
            started = self.runtime.start(
                str(self.exe), str(self.model), context=4096, threads=4,
                gpu_layers=0, port=19931, uncensored_confirmed=True,
            )
            self.assertNotIn("resource_peaks", started)
            self.assertEqual(self.runtime._resource_peaks, {})
            self.runtime._resource_peaks = {"process_vram_bytes": 4096}
            stopped = self.runtime.stop()

        self.assertEqual(stopped["resource_peaks"], {"process_vram_bytes": 4096})
        self.assertEqual(self.runtime.status()["resource_peaks"], {"process_vram_bytes": 4096})

    def test_resource_usage_includes_kv_allocation_for_the_live_runtime(self):
        log_path = self.root / "llama.log"
        log_path.write_text(
            "llama_kv_cache: CUDA0 KV buffer size = 34.00 MiB\n"
            "llama_kv_cache: size = 34.00 MiB (2048 cells, 8 layers, 1/1 seqs), "
            "K (q8_0): 17.00 MiB, V (q8_0): 17.00 MiB\n",
            encoding="utf-8",
        )
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "port": 19931, "log_path": str(log_path), "model_id": "model",
        }
        with patch("psutil.Process") as psutil_process, patch("shutil.which", return_value=None):
            psutil_process.return_value.memory_info.return_value = Mock(rss=2_000_000)
            usage = self.runtime.resource_usage("http://127.0.0.1:19931/v1")

        self.assertEqual(usage, {
            "process_memory_bytes": 2_000_000,
            "kv_cache_bytes": 34 * 1024 * 1024,
            "kv_cache_logical_bytes": 34 * 1024 * 1024,
            "kv_cache_k_bytes": 17 * 1024 * 1024,
            "kv_cache_v_bytes": 17 * 1024 * 1024,
            "peak_process_memory_bytes": 2_000_000,
            "peak_kv_cache_bytes": 34 * 1024 * 1024,
        })

    def test_parses_current_llama_cpp_kv_cache_allocation_and_types(self):
        detail = """llama_kv_cache:      CUDA0 KV buffer size =   293.78 MiB
llama_kv_cache:        CPU KV buffer size =    12.25 MiB
llama_kv_cache: size = 306.03 MiB (4096 cells, 32 layers, 1/1 seqs), K (q8_0): 153.02 MiB, V (f16): 153.01 MiB
"""
        self.assertEqual(_parse_kv_cache_metrics(detail), {
            "buffers": [
                {"backend": "CUDA0", "size_bytes": 308_050_657, "size_mib": 293.78},
                {"backend": "CPU", "size_bytes": 12_845_056, "size_mib": 12.25},
            ],
            "buffer_bytes": 320_895_713,
            "reported_total_bytes": 320_895_713,
            "cache_types": {"k": "q8_0", "v": "f16"},
            "kv_bytes": {"k": 160_453_100, "v": 160_442_614},
            "cells": 4096,
            "layers": 32,
            "sequences": 1,
        })

    def test_parses_legacy_kv_self_size_without_inventing_backend_allocations(self):
        detail = "llama_new_context_with_model: KV self size  = 4096.00 MiB, K (q8_0): 2048.00 MiB, V (f16): 2048.00 MiB\n"
        self.assertEqual(_parse_kv_cache_metrics(detail), {
            "buffers": [],
            "buffer_bytes": None,
            "reported_total_bytes": 4_294_967_296,
            "cache_types": {"k": "q8_0", "v": "f16"},
            "kv_bytes": {"k": 2_147_483_648, "v": 2_147_483_648},
            "cells": None,
            "layers": None,
            "sequences": None,
        })

    def test_ignores_malformed_or_non_finite_kv_cache_measurements(self):
        detail = """llama_kv_cache: CUDA0 KV buffer size = NaN MiB
llama_kv_cache: Vulkan0 KV buffer size = 0.00 MiB
llama_kv_cache: ROCm0 KV buffer size = 12.50 MiB
llama_kv_cache: size = inf MiB, K (q8_0): 2.00 MiB, V (f16): 3.00 MiB
"""
        self.assertEqual(_parse_kv_cache_metrics(detail), {
            "buffers": [
                {"backend": "ROCm0", "size_bytes": 13_107_200, "size_mib": 12.5},
            ],
            "buffer_bytes": 13_107_200,
            "reported_total_bytes": None,
            "cache_types": {"k": "q8_0", "v": "f16"},
            "kv_bytes": {"k": 2_097_152, "v": 3_145_728},
            "cells": None,
            "layers": None,
            "sequences": None,
        })

    def test_status_exposes_kv_cache_allocation_after_runtime_emits_log_lines(self):
        log_path = self.root / "llama.log"
        log_path.write_text(
            "llama_kv_cache: CUDA0 KV buffer size = 64.00 MiB\n"
            "llama_kv_cache: size = 64.00 MiB (2048 cells, 16 layers, 1/1 seqs), "
            "K (q8_0): 32.00 MiB, V (q8_0): 32.00 MiB\n",
            encoding="utf-8",
        )
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"model_id": "test", "port": 19931, "log_path": str(log_path)}

        self.assertEqual(self.runtime.status().get("kv_cache"), {
            "buffers": [
                {"backend": "CUDA0", "size_bytes": 67_108_864, "size_mib": 64.0},
            ],
            "buffer_bytes": 67_108_864,
            "reported_total_bytes": 67_108_864,
            "cache_types": {"k": "q8_0", "v": "q8_0"},
            "kv_bytes": {"k": 33_554_432, "v": 33_554_432},
            "cells": 2048,
            "layers": 16,
            "sequences": 1,
        })

    def test_status_does_not_mix_kv_allocations_from_previous_runtime_start(self):
        log_path = self.root / "llama.log"
        previous = (
            "llama_kv_cache: CUDA0 KV buffer size = 64.00 MiB\n"
            "llama_kv_cache: size = 64.00 MiB (2048 cells, 16 layers, 1/1 seqs), "
            "K (f16): 32.00 MiB, V (f16): 32.00 MiB\n"
        )
        current = (
            "llama_kv_cache: CUDA0 KV buffer size = 34.00 MiB\n"
            "llama_kv_cache: size = 34.00 MiB (2048 cells, 8 layers, 1/1 seqs), "
            "K (q8_0): 17.00 MiB, V (q8_0): 17.00 MiB\n"
        )
        log_path.write_text(previous + current, encoding="utf-8")
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {
            "model_id": "test", "port": 19931, "log_path": str(log_path),
        }
        self.runtime._log_offset = len(previous.encode("utf-8"))

        result = self.runtime.status()["kv_cache"]
        self.assertEqual([row["size_mib"] for row in result["buffers"]], [34.0])
        self.assertEqual(result["reported_total_bytes"], 34 * 1024 * 1024)
        self.assertEqual(result["cache_types"], {"k": "q8_0", "v": "q8_0"})

    def test_resource_usage_uses_windows_gpu_counters_when_nvidia_smi_has_no_pid_memory(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"port": 19931}
        memory = Mock(rss=3_221_225_472)
        nvidia = Mock(returncode=0, stdout="4242, N/A\n")
        windows_counter = Mock(returncode=0, stdout="6442450944\n")
        with (patch("psutil.Process") as psutil_process,
                patch("shutil.which", side_effect=lambda name: {
                    "nvidia-smi": "nvidia-smi.exe", "powershell.exe": "powershell.exe",
                }.get(name)),
                patch("llama_cpp_runtime.subprocess.run", side_effect=[nvidia, windows_counter]) as run):
            psutil_process.return_value.memory_info.return_value = memory
            usage = self.runtime.resource_usage("http://127.0.0.1:19931/v1")

        self.assertEqual(usage, {
            "process_memory_bytes": 3_221_225_472,
            "process_vram_bytes": 6_442_450_944,
            "peak_process_memory_bytes": 3_221_225_472,
            "peak_process_vram_bytes": 6_442_450_944,
        })
        self.assertEqual(run.call_count, 2)

    def test_resource_usage_does_not_report_an_unrelated_server_process(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"port": 19931}
        with patch("psutil.Process") as psutil_process:
            usage = self.runtime.resource_usage("http://127.0.0.1:19932/v1")

        self.assertIsNone(usage)
        psutil_process.assert_not_called()

    def test_tool_calling_enables_llama_cpp_jinja_chat_template(self):
        command = self.runtime.build_command(
            str(self.exe), str(self.model), context=4096, tool_calling=True,
        )
        self.assertIn("--jinja", command)

    def test_rejects_bad_executable_model_and_resource_values_before_start(self):
        bad_exe = self.root / "other.exe"
        bad_exe.write_bytes(b"x")
        with self.assertRaises(LlamaCppRuntimeError):
            self.runtime.build_command(str(bad_exe), str(self.model))
        with self.assertRaises(LlamaCppRuntimeError):
            self.runtime.build_command(str(self.exe), str(self.model), threads=0)
        with self.assertRaises(LlamaCppRuntimeError):
            self.runtime.build_command(str(self.exe), str(self.exe))

    def test_start_skips_optional_metrics_flag_when_server_does_not_support_it(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        help_result = Mock(returncode=0, stdout="--model --ctx-size --port")
        with (
            patch("llama_cpp_runtime.subprocess.run", return_value=help_result),
            patch("llama_cpp_runtime.subprocess.Popen", return_value=process) as popen,
        ):
            status = self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                uncensored_confirmed=True,
            )

        self.assertNotIn("--metrics", popen.call_args.args[0])
        self.assertFalse(status["metrics_enabled"])

    def test_start_tracks_server_and_stop_terminates_its_process_tree(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        process.wait.return_value = 0
        help_result = Mock(returncode=0, stdout="--metrics enable Prometheus endpoint")
        response = Mock()
        response.read.return_value = b""
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch("llama_cpp_runtime.subprocess.run", return_value=help_result), \
                patch("llama_cpp_runtime.urllib.request.urlopen", return_value=response), \
                patch("llama_cpp_runtime.subprocess.Popen", return_value=process) as popen, \
                patch("llama_cpp_runtime.terminate_process_tree", return_value=True) as terminate:
            started = self.runtime.start(
                str(self.exe), str(self.model), context=4096, threads=6,
                uncensored_confirmed=True, tool_calling=True,
            )
            self.assertTrue(started["running"])
            self.assertEqual(started["model_path"], str(self.model.resolve()))
            self.assertTrue(self.runtime.stop()["stopped"])

        self.assertEqual(popen.call_args.args[0][0], str(self.exe.resolve()))
        self.assertIn("--jinja", popen.call_args.args[0])
        self.assertIn("--metrics", popen.call_args.args[0])
        terminate.assert_called_once_with(process)

    def test_runtime_status_reports_gguf_template_fingerprint_without_raw_template(self):
        template = "{{- if .Tools }}{{ .Tools }}{{ end }}" * 40
        self.model.write_bytes(_gguf(chat_template=template))
        process = Mock(pid=4242)
        process.poll.return_value = None
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                    returncode=0, stdout="--model --ctx-size --port",
                )), patch("llama_cpp_runtime.subprocess.Popen", return_value=process):
            status = self.runtime.start(
                str(self.exe), str(self.model), context=4096,
                uncensored_confirmed=True,
            )
        self.assertEqual(status["template_status"], "fingerprinted")
        self.assertEqual(status["template_sha256"], __import__("hashlib").sha256(
            template.encode("utf-8")
        ).hexdigest())
        self.assertNotIn(".Tools", str(status))

    def test_refuses_second_start_until_existing_runtime_is_stopped(self):
        process = Mock(pid=4242)
        process.poll.return_value = None
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                    returncode=0, stdout="--model --ctx-size --port",
                )), patch("llama_cpp_runtime.subprocess.Popen", return_value=process):
            self.runtime.start(str(self.exe), str(self.model), context=4096, uncensored_confirmed=True)
            with self.assertRaises(LlamaCppRuntimeError):
                self.runtime.start(str(self.exe), str(self.model), context=4096, uncensored_confirmed=True)

    def test_reports_immediate_process_exit_with_log_tail_and_resets_state(self):
        process = Mock(pid=4242)
        process.poll.return_value = 2
        with patch("llama_cpp_runtime.subprocess.run", return_value=Mock(
                    returncode=0, stdout="--model --ctx-size --port",
                )), patch("llama_cpp_runtime.subprocess.Popen", return_value=process), \
                patch("llama_cpp_runtime._read_log_tail", return_value="unknown argument"):
            with self.assertRaisesRegex(LlamaCppRuntimeError, "unknown argument"):
                self.runtime.start(
                    str(self.exe), str(self.model), context=4096,
                    uncensored_confirmed=True,
                )
        self.assertFalse(self.runtime.status()["running"])

    def test_status_preserves_oom_diagnostic_after_server_exits(self):
        log_path = self.root / "llama.log"
        log_path.write_text("CUDA error: out of memory while allocating KV cache", encoding="utf-8")
        process = Mock(pid=4242)
        process.poll.return_value = 1
        self.runtime._process = process
        self.runtime._config = {
            "model_id": "test-model", "log_path": str(log_path), "port": 19931,
        }

        status = self.runtime.status()

        self.assertFalse(status["running"])
        self.assertEqual(status["model_id"], "test-model")
        self.assertEqual(status["failure_kind"], "out_of_memory")
        self.assertIn("KV cache", status["failure_detail"])
        self.assertEqual(status["exit_code"], 1)

    def test_status_retains_non_memory_exit_detail_without_calling_it_oom(self):
        log_path = self.root / "llama.log"
        log_path.write_text("error: unknown argument --cache-reuse", encoding="utf-8")
        process = Mock(pid=4242)
        process.poll.return_value = 2
        self.runtime._process = process
        self.runtime._config = {"model_id": "test-model", "log_path": str(log_path)}

        status = self.runtime.status()

        self.assertEqual(status["failure_kind"], "process_exit")
        self.assertIn("unknown argument", status["failure_detail"])

    def test_startup_progress_describes_model_loading_without_exposing_paths(self):
        self.assertIn("Datenträger", _startup_progress_message(
            "load_tensors: loading model tensors, this can take a while..."
        ))
        self.assertIn("42/42", _startup_progress_message(
            "load_tensors: offloaded 42/42 layers to GPU"
        ))
        self.assertIn("Kontextspeicher", _startup_progress_message(
            "llama_context: constructing context; KV self size = 1 GiB"
        ))
        self.assertIn("API-Schnittstelle", _startup_progress_message(
            "main: server is listening on http://127.0.0.1:9931"
        ))

    def test_running_status_includes_startup_progress(self):
        log_path = self.root / "llama.log"
        log_path.write_text("load_tensors: loading model tensors...", encoding="utf-8")
        process = Mock(pid=4242)
        process.poll.return_value = None
        self.runtime._process = process
        self.runtime._config = {"model_id": "test-model", "log_path": str(log_path)}

        status = self.runtime.status()

        self.assertTrue(status["running"])
        self.assertIn("Datenträger", status["startup_progress"])


if __name__ == "__main__":
    unittest.main()
