import base64
import io
import sys
import unittest
from types import SimpleNamespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image
from vision import is_local_runtime, validate_image
from agent import _agent_supports_local_mcp_vision


def png_bytes(size=(4, 4)):
    image = Image.new("RGB", size, (255, 0, 0))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class VisionValidationTests(unittest.TestCase):
    def test_runtime_must_be_loopback_only(self):
        self.assertTrue(is_local_runtime("http://127.0.0.1:11434"))
        self.assertTrue(is_local_runtime("http://localhost:11434"))
        self.assertFalse(is_local_runtime("https://127.0.0.1:11434"))
        self.assertFalse(is_local_runtime("http://192.168.1.5:11434"))

    def test_accepts_png_and_returns_decodable_bounded_image(self):
        encoded = base64.b64encode(png_bytes()).decode()
        result = validate_image(encoded, "image/png")
        with Image.open(io.BytesIO(base64.b64decode(result))) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (4, 4))

    def test_rejects_mime_that_does_not_match_signature(self):
        with self.assertRaises(ValueError):
            validate_image(base64.b64encode(png_bytes()).decode(), "image/jpeg")

    def test_rejects_malformed_base64(self):
        with self.assertRaises(ValueError):
            validate_image("%%%", "image/png")

    def test_rejects_svg_and_unsupported_mime(self):
        with self.assertRaises(ValueError):
            validate_image(base64.b64encode(b"<svg/>").decode(), "image/svg+xml")

    def test_rejects_images_above_eight_mib(self):
        data = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * (8 * 1024 * 1024)).decode()
        with self.assertRaises(ValueError):
            validate_image(data, "image/png")

    def test_rejects_excessive_pixel_dimensions(self):
        image = Image.new("RGB", (5000, 4000))
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        encoded = base64.b64encode(output.getvalue()).decode()
        with self.assertRaisesRegex(ValueError, "16 Megapixel"):
            validate_image(encoded, "image/png")


if __name__ == "__main__":
    unittest.main()


class AgentVisionCapabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_vision_uses_ollama_reported_capability_for_selected_model(self):
        class Ollama:
            base_url = "http://127.0.0.1:11434"
            async def model_capabilities(self, model):
                self.model = model
                return {"vision", "completion"}
        client = Ollama()
        agent = SimpleNamespace(
            model="pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M",
            ollama=client,
        )
        self.assertTrue(await _agent_supports_local_mcp_vision(agent))
        self.assertEqual(client.model, agent.model)

    async def test_mcp_vision_rejects_models_without_reported_vision(self):
        class Ollama:
            base_url = "http://127.0.0.1:11434"
            async def model_capabilities(self, _model): return {"tools"}
        agent = SimpleNamespace(model="some-local-model", ollama=Ollama())
        self.assertFalse(await _agent_supports_local_mcp_vision(agent))
