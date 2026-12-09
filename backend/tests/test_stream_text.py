import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stream_text import StopTokenFilter


class StopTokenFilterTests(unittest.TestCase):
    def test_uses_model_stop_sequences_across_chunks_and_preserves_other_markers(self):
        stream_filter = StopTokenFilter(stop_tokens=["### User:"])
        output = stream_filter.feed("answer <|im_end|>### U")
        output += stream_filter.feed("ser:")
        output += stream_filter.finish()
        self.assertEqual(output, "answer <|im_end|>")

    def test_unconfigured_model_sequence_is_preserved_as_literal_content(self):
        stream_filter = StopTokenFilter(stop_tokens=["### User:"])
        output = stream_filter.feed("literal </s>") + stream_filter.finish()
        self.assertEqual(output, "literal </s>")


if __name__ == "__main__":
    unittest.main()
