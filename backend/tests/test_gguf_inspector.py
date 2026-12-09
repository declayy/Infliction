import json
import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gguf_inspector


def _gguf_string(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return struct.pack("<Q", len(encoded)) + encoded


def _sample_gguf(*, version=3, architecture="llama", tensor_type=2, truncate=False, chat_template=None):
    metadata = [
        ("general.architecture", 8, _gguf_string(architecture)),
        ("general.name", 8, _gguf_string("Test Model")),
        ("general.file_type", 4, struct.pack("<I", 2)),
        ("llama.block_count", 4, struct.pack("<I", 2)),
        ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 2) + _gguf_string("a") + _gguf_string("b")),
    ]
    if chat_template is not None:
        metadata.append(("tokenizer.chat_template", 8, _gguf_string(chat_template)))
    header = b"GGUF" + struct.pack("<IQQ", version, 1, len(metadata))
    for key, value_type, value in metadata:
        header += _gguf_string(key) + struct.pack("<I", value_type) + value
    header += _gguf_string("token_embd.weight") + struct.pack("<I", 2)
    header += struct.pack("<QQ", 32, 32) + struct.pack("<IQ", tensor_type, 0)
    header += bytes((-len(header)) % 32) + bytes(64)
    return header[:-64] if truncate else header


class GgufInspectorTests(unittest.TestCase):
    def _inspect(self, data):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sample.gguf"
            path.write_bytes(data)
            return json.loads(gguf_inspector.inspect_gguf(str(path)))

    def test_valid_gguf_reports_architecture_quantization_and_metadata(self):
        result = self._inspect(_sample_gguf())
        self.assertTrue(result["success"])
        self.assertEqual(result["architecture"], "llama")
        self.assertEqual(result["quantization"]["tensor_types"]["Q4_0"], 1)
        self.assertEqual(result["metadata"]["llama.block_count"], 2)
        self.assertEqual(result["metadata_summaries"]["tokenizer.ggml.tokens"]["count"], 2)
        self.assertTrue(result["structural_validation"]["passed"])

    def test_rejects_invalid_version_and_missing_architecture(self):
        self.assertFalse(self._inspect(_sample_gguf(version=99))["success"])
        self.assertFalse(self._inspect(_sample_gguf(architecture=""))["success"])

    def test_rejects_truncated_tensor_data(self):
        result = self._inspect(_sample_gguf(truncate=True))
        self.assertFalse(result["success"])
        self.assertIn("truncated", result["error"].lower())

    def test_large_template_metadata_is_summarized_without_copying_content(self):
        template = "secret-template-instruction" * 500
        result = self._inspect(_sample_gguf(chat_template=template))
        summary = result["metadata"]["tokenizer.chat_template"]
        self.assertTrue(summary["omitted"])
        self.assertEqual(summary["length_bytes"], len(template.encode("utf-8")))
        self.assertEqual(summary["sha256"], hashlib.sha256(template.encode("utf-8")).hexdigest())
        self.assertNotIn(template, json.dumps(result))


if __name__ == "__main__":
    unittest.main()
