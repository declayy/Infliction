import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

import platform_media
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


class ScreenshotComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = Workspace(self.root)
        self.reference = self.root / "reference.png"
        self.current = self.root / "current.png"
        Image.new("RGB", (8, 6), "black").save(self.reference)
        Image.new("RGB", (8, 6), "black").save(self.current)

    def tearDown(self):
        self.temp.cleanup()

    def compare(self, **kwargs):
        args = {"action": "compare_screenshots", "path": "current.png",
                "reference_path": "reference.png"}
        args.update(kwargs)
        return platform_media.media_tool(self.workspace, **args)

    def test_identical_screenshots_pass_with_structured_metrics(self):
        ok, output = self.compare()

        self.assertTrue(ok, output)
        report = json.loads(output)
        self.assertTrue(report["passed"])
        self.assertEqual(report["changed_pixels"], 0)
        self.assertEqual(report["changed_ratio"], 0.0)
        self.assertEqual(report["masked_pixels"], 0)

    def test_tolerance_and_mask_ignore_expected_dynamic_regions(self):
        image = Image.open(self.current)
        image.putpixel((0, 0), (12, 12, 12))
        image.putpixel((7, 5), (255, 255, 255))
        image.save(self.current)

        ok, output = self.compare(
            tolerance=16, masks=[[7, 5, 1, 1]], max_changed_ratio=0,
        )

        self.assertTrue(ok, output)
        report = json.loads(output)
        self.assertTrue(report["passed"])
        self.assertEqual(report["changed_pixels"], 0)
        self.assertEqual(report["masked_pixels"], 1)

    def test_changed_pixel_ratio_controls_pass_fail(self):
        image = Image.open(self.current)
        image.putpixel((2, 3), (255, 0, 0))
        image.save(self.current)

        ok, output = self.compare(max_changed_ratio=0.01)

        self.assertTrue(ok, output)
        report = json.loads(output)
        self.assertFalse(report["passed"])
        self.assertEqual(report["changed_pixels"], 1)
        self.assertGreater(report["changed_ratio"], report["max_changed_ratio"])

    def test_invalid_mask_or_size_mismatch_is_reported(self):
        bad_mask = self.compare(masks=[[7, 5, 2, 2]])
        self.assertFalse(bad_mask[0])
        self.assertIn("Maske", bad_mask[1])

        Image.new("RGB", (9, 6), "black").save(self.current)
        mismatch = self.compare()
        self.assertFalse(mismatch[0])
        self.assertIn("8x6", mismatch[1])
        self.assertIn("9x6", mismatch[1])

        Image.new("RGB", (8, 6), "white").save(self.current)
        fully_masked = self.compare(masks=[[0, 0, 8, 6]])
        self.assertFalse(fully_masked[0])
        self.assertIn("gesamten Screenshot", fully_masked[1])

    def test_action_schema_and_dispatch_are_exposed(self):
        schema = next(
            item for item in PLATFORM_SCHEMAS
            if item["function"]["name"] == "media_tool"
        )["function"]["parameters"]["properties"]
        self.assertIn("compare_screenshots", schema["action"]["enum"])
        self.assertIn("reference_path", schema)
        self.assertIn("tolerance", schema)
        self.assertIn("masks", schema)
        self.assertEqual(schema["masks"]["type"], "array")

        ok, output = run_tool(
            InflictionWorkspace(str(self.root)), "media_tool",
            {"action": "compare_screenshots", "path": "current.png",
             "reference_path": "reference.png"},
        )
        self.assertTrue(ok, output)
        self.assertTrue(json.loads(output)["passed"])


if __name__ == "__main__":
    unittest.main()
