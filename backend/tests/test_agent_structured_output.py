import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent


class StructuredOutputAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_invalid_json_once_and_emits_only_validated_result(self):
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        }
        agent = Agent(object(), None, "local-model", output_schema=schema)
        candidates = ['{"extra":1}', '{"ok":true}']
        calls = []

        async def fake_call(messages, sink, **kwargs):
            calls.append((messages, kwargs))
            sink["parts"] = [candidates.pop(0)]
            yield {"type": "content", "text": sink["parts"][0]}

        agent._call = fake_call
        messages = [{"role": "user", "content": "Give a boolean"}]
        events = [event async for event in agent._run_structured_output(messages, "Give JSON")]

        content = [event["text"] for event in events if event["type"] == "content"]
        self.assertEqual(content, ['{\n  "ok": true\n}'])
        self.assertEqual(events[-1]["type"], "final")
        self.assertEqual(events[-1]["gaps"], 0)
        self.assertEqual(len(calls), 2)
        self.assertFalse(calls[0][1]["allow_tools"])
        self.assertEqual(calls[0][1]["output_schema"], schema)
        self.assertIn("Validierungsfehler", calls[1][0][-1]["content"])

    async def test_invalid_schema_fails_without_model_call(self):
        agent = Agent(object(), None, "local-model", output_schema={
            "type": "string", "minLength": -1,
        })
        events = [event async for event in agent._run_structured_output([], "task")]
        self.assertEqual(events[-1]["type"], "final")
        self.assertEqual(events[-1]["gaps"], 1)
        self.assertIn("ungültiges JSON-Schema", events[-1]["text"])


if __name__ == "__main__":
    unittest.main()
