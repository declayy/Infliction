import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import platform_media
from PIL import Image
from platform_schemas import PLATFORM_SCHEMAS
from tools import Workspace as InflictionWorkspace, run_tool


class Workspace:
    def __init__(self, root: Path):
        self.root = root

    def resolve(self, value: str) -> Path:
        path = (self.root / value).resolve()
        if self.root.resolve() not in path.parents and path != self.root.resolve():
            raise ValueError("outside workspace")
        return path


def tsv_row(text="Guten Tag", confidence="95.5", left="10", top="20", width="60", height="15"):
    row = [5, 1, 2, 3, 4, 1, left, top, width, height, confidence, text]
    return "\t".join(map(str, row))


class PlatformOcrTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.image = self.root / "screen.png"
        Image.new("RGB", (100, 60), "white").save(self.image)
        self.ws = Workspace(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_ocr_returns_text_confidence_and_image_coordinates(self):
        tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n" + tsv_row()
        completed = SimpleNamespace(returncode=0, stdout=tsv.encode(), stderr=b"")
        with patch.object(platform_media.shutil, "which", return_value="tesseract.exe"), \
                patch.object(platform_media.subprocess, "run", return_value=completed) as run:
            ok, output = platform_media.media_tool(self.ws, action="ocr", path="screen.png", language="deu+eng")

        self.assertTrue(ok, output)
        result = json.loads(output)
        self.assertEqual(result["engine"], "tesseract")
        self.assertEqual(result["language"], "deu+eng")
        self.assertEqual(result["words"], [{
            "text": "Guten Tag", "confidence": 95.5,
            "bbox": {"left": 10, "top": 20, "width": 60, "height": 15},
            "page": 1,
        }])
        self.assertIn("tsv", run.call_args.args[0])
        self.assertFalse(run.call_args.kwargs.get("shell", True))

    def test_ocr_reports_missing_local_engine_without_network_fallback(self):
        with patch.object(platform_media.shutil, "which", return_value=None), \
                patch.object(platform_media.subprocess, "run") as run:
            ok, output = platform_media.media_tool(self.ws, action="ocr", path="screen.png")

        self.assertFalse(ok)
        self.assertIn("Tesseract", output)
        run.assert_not_called()

    def test_ocr_rejects_invalid_language_and_oversized_image_before_execution(self):
        with patch.object(platform_media.shutil, "which", return_value="tesseract.exe"), \
                patch.object(platform_media.subprocess, "run") as run:
            invalid_language = platform_media.media_tool(
                self.ws, action="ocr", path="screen.png", language="deu;--help",
            )
            self.assertFalse(invalid_language[0])
            self.assertIn("language", invalid_language[1].lower())
            run.assert_not_called()

            huge = self.root / "huge.png"
            Image.new("RGB", (5000, 4000), "white").save(huge)
            oversized = platform_media.media_tool(self.ws, action="ocr", path="huge.png")
            self.assertFalse(oversized[0])
            self.assertIn("Megapixel", oversized[1])
            run.assert_not_called()

    def test_media_tool_schema_exposes_ocr_and_language(self):
        schema = next(item for item in PLATFORM_SCHEMAS if item["function"]["name"] == "media_tool")
        properties = schema["function"]["parameters"]["properties"]
        self.assertIn("ocr", properties["action"]["enum"])
        self.assertIn("language", properties)

    def test_ocr_runs_through_the_agent_tool_dispatcher(self):
        tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n" + tsv_row(text="Infliction")
        completed = SimpleNamespace(returncode=0, stdout=tsv.encode(), stderr=b"")
        with patch.object(platform_media.shutil, "which", return_value="tesseract.exe"), \
                patch.object(platform_media.subprocess, "run", return_value=completed):
            ok, output = run_tool(
                InflictionWorkspace(str(self.root)), "media_tool",
                {"action": "ocr", "path": "screen.png", "language": "deu+eng"},
            )

        self.assertTrue(ok, output)
        self.assertEqual(json.loads(output)["words"][0]["text"], "Infliction")


if __name__ == "__main__":
    unittest.main()
