import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent, _context_lost_current_request, fit_context_with_exact_tokenizer
from tools import TOOL_SCHEMAS, Workspace


class TokenBudgetTests(unittest.IsolatedAsyncioTestCase):
    def test_detects_when_tool_schema_budget_erases_the_current_request(self):
        original = [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "Create the requested project"},
        ]
        fitted = [
            {"role": "system", "content": ""},
            {"role": "user", "content": ""},
        ]

        self.assertTrue(_context_lost_current_request(original, fitted))

    def test_image_only_turn_is_not_mistaken_for_a_lost_text_request(self):
        original = [{"role": "user", "content": "", "images": ["encoded"]}]
        fitted = [{"role": "user", "content": "", "images": ["encoded"]}]

        self.assertFalse(_context_lost_current_request(original, fitted))

    def test_detects_when_context_fitting_erases_the_latest_image(self):
        original = [{"role": "user", "content": "Describe this image.",
                     "images": ["encoded"]}]
        fitted = [{"role": "user", "content": "Describe this image."}]

        self.assertTrue(_context_lost_current_request(original, fitted))

    async def test_agent_does_not_call_model_with_erased_user_request(self):
        class Model:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "unexpected"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            model = Model()
            agent = Agent(
                model, Workspace(temp), "local", num_ctx=16384,
                reflections=False,
            )
            agent._tools_for_task = lambda **_kwargs: TOOL_SCHEMAS
            events = [event async for event in agent._call(
                [
                    {"role": "system", "content": "system prompt"},
                    {"role": "user", "content": "Create the requested project"},
                ], {}, think=False, temperature=0.2,
            )]

        self.assertEqual(model.calls, [])
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("Kontextlimit", events[-1]["message"])

    async def test_exact_tokenizer_causes_context_to_be_refit_before_model_call(self):
        seen = []
        async def count(_model, messages, _tools):
            seen.append(sum(len(m.get("content", "")) for m in messages))
            return 2500 if len(seen) == 1 else 1500

        messages = [
            {"role": "system", "content": "S" * 1500},
            {"role": "user", "content": "U" * 1500},
        ]
        fitted, tokens, error = await fit_context_with_exact_tokenizer(
            count, "llama.cpp::model", messages, [],
            num_ctx=2048, reserve_tokens=256, extra_context_chars=0,
        )
        self.assertIsNone(error)
        self.assertEqual(tokens, 1500)
        self.assertEqual(seen, [3000, sum(len(m["content"]) for m in fitted)])
        self.assertLess(seen[1], seen[0])

    async def test_exact_tokenizer_recounts_after_the_last_allowed_reduction(self):
        calls = 0

        async def count(_model, _messages, _tools):
            nonlocal calls
            calls += 1
            return 2500 if calls <= 3 else 1500

        messages = [
            {"role": "system", "content": "S" * 1500},
            {"role": "user", "content": "U" * 1500},
        ]
        fitted, tokens, error = await fit_context_with_exact_tokenizer(
            count, "llama.cpp::model", messages, [],
            num_ctx=2048, reserve_tokens=256, extra_context_chars=0,
            max_passes=3,
        )

        self.assertIsNone(error)
        self.assertEqual(tokens, 1500)
        self.assertEqual(calls, 4)
        self.assertLess(sum(len(m.get("content", "")) for m in fitted), 3000)

    async def test_tokenizer_failure_on_image_only_request_fails_without_model_call(self):
        class Model:
            def __init__(self):
                self.calls = []

            async def count_input_tokens(self, *_args):
                raise RuntimeError("local tokenizer unavailable")

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "I can see the image."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            model = Model()
            agent = Agent(
                model, Workspace(temp), "llama.cpp::vision-model",
                num_ctx=1024, reflections=False,
            )
            agent._tools_for_task = lambda **_kwargs: []
            events = [event async for event in agent._call(
                [{"role": "user", "content": "", "images": ["encoded-image"]}],
                {}, think=False, temperature=0.2, num_predict=64,
            )]

        self.assertEqual(model.calls, [])
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("Kontextlimit", events[-1]["message"])

    async def test_ollama_image_only_request_that_exceeds_estimate_is_not_sent_without_image(self):
        class Model:
            def __init__(self):
                self.calls = []

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "unexpected"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            model = Model()
            agent = Agent(
                model, Workspace(temp), "ollama::vision-model",
                num_ctx=1024, reflections=False,
            )
            agent._tools_for_task = lambda **_kwargs: []
            events = [event async for event in agent._call(
                [{"role": "user", "content": "", "images": ["encoded-image"]}],
                {}, think=False, temperature=0.2, num_predict=64,
            )]

        self.assertEqual(model.calls, [])
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("Kontextlimit", events[-1]["message"])

    async def test_oversized_image_request_fails_instead_of_sending_without_image(self):
        class Model:
            def __init__(self):
                self.calls = []

            async def count_input_tokens(self, *_args):
                raise RuntimeError("local tokenizer unavailable")

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "unexpected"}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        with tempfile.TemporaryDirectory() as temp:
            model = Model()
            agent = Agent(
                model, Workspace(temp), "llama.cpp::vision-model",
                num_ctx=1024, reflections=False,
            )
            agent._tools_for_task = lambda **_kwargs: []
            events = [event async for event in agent._call(
                [{"role": "user", "content": "Describe this image.",
                  "images": ["encoded-image"]}],
                {}, think=False, temperature=0.2, num_predict=64,
            )]

        self.assertEqual(model.calls, [])
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("Kontextlimit", events[-1]["message"])
