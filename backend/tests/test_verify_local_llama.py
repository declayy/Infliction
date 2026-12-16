import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_local_llama as verify


class LocalModelVerificationTests(unittest.TestCase):
    def test_vision_sends_local_image_and_checks_answer(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "sample.jpg"
            image.write_bytes(b"\xff\xd8\xfftest")
            args = SimpleNamespace(image=str(image), model="model.gguf", port=19931,
                image_question="What color?", image_expect="black", response_timeout=2)
            result = {"choices": [{"message": {"content": "Black"}}]}
            with patch.object(verify.urllib.request, "urlopen",
                              return_value=io.BytesIO(json.dumps(result).encode())) as send:
                verify.verify_vision(args, time.monotonic())
            request = send.call_args.args[0]
            payload = json.loads(request.data)
            content = payload["messages"][0]["content"]
            self.assertEqual(content[0]["text"], "What color?")
            self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            self.assertEqual(request.full_url, "http://127.0.0.1:19931/v1/chat/completions")
            args.image_expect = "white"
            with patch.object(verify.urllib.request, "urlopen",
                              return_value=io.BytesIO(json.dumps(result).encode())):
                with self.assertRaises(RuntimeError):
                    verify.verify_vision(args, time.monotonic())

    def test_tool_requires_correct_arguments(self):
        args = SimpleNamespace(model="model.gguf", port=19931, response_timeout=2)
        result = {"choices": [{"message": {"tool_calls": [
            {"function": {"name": "avatar_pose", "arguments": '{"x":25}'}}
        ]}}]}
        with patch.object(verify.urllib.request, "urlopen",
                          return_value=io.BytesIO(json.dumps(result).encode())):
            verify.verify_tool(args, time.monotonic())


if __name__ == "__main__":
    unittest.main()
