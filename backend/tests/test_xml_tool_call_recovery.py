"""Regression: XML-Pseudo-Werkzeugaufrufe aus dem Modell wirklich ausfuehren."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import _recover_textual_tool_calls  # noqa: E402

SCHEMAS = [{
    "type": "function",
    "function": {
        "name": "web_search",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
}]


class XmlToolCallRecoveryTests(unittest.TestCase):
    def test_recovers_the_real_qwythos_xml_shape(self):
        text = (
            "Ich beginne mit einer gezielten Suche.\n\n"
            "<tool_call>\n"
            "<function=web_search>\n"
            "<parameter=query>\n"
            "anti cheat evasion memory scanning protection canary checksums\n"
            "</parameter>\n"
            "</function>\n"
            "</tool_call>\n"
        )
        calls = _recover_textual_tool_calls(text, SCHEMAS)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "web_search")
        self.assertEqual(
            calls[0]["arguments"]["query"],
            "anti cheat evasion memory scanning protection canary checksums",
        )

    def test_unknown_tool_is_not_recovered(self):
        text = "<tool_call><function=drop_database><parameter=x>1</parameter></function></tool_call>"
        self.assertEqual(_recover_textual_tool_calls(text, SCHEMAS), [])


if __name__ == "__main__":
    unittest.main()
