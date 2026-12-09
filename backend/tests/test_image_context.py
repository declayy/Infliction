import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projects import ProjectStore


class ImageContextTests(unittest.TestCase):
    def test_context_keeps_two_latest_images_without_mutating_persisted_history(self):
        images = ["old-image", "middle-image", "latest-image"]
        messages = [{"role": "system", "content": "system"}] + [
            {"role": "user", "content": f"image {index}", "images": [image]}
            for index, image in enumerate(images)
        ]
        context = ProjectStore.fit_context(messages, num_ctx=8192)
        context_images = [message["images"][0] for message in context if message.get("images")]
        self.assertEqual(context_images, ["middle-image", "latest-image"])
        self.assertEqual([message["images"][0] for message in messages[1:]], images)
        self.assertIn("Earlier image omitted", context[1]["content"])


if __name__ == "__main__":
    unittest.main()
