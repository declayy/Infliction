"""Regression fuer Thinking-Modi: Normal ist Standard, Extended denkt laenger.

Der alte Automatikmodus deaktivierte Reasoning in Runde 0 bei Datei- und
Fixauftraegen. Interne Test-/Review-Calls mit think=False muessen weiterhin
hart abgeschaltet bleiben.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import (  # noqa: E402
    MAX_EXTENDED_REASONING_TOKENS,
    MAX_REASONING_TOKENS,
    Agent,
    _model_call_timeout,
    _model_output_budget,
    _normalize_thinking_depth,
    _phase_reasoning_enabled,
)
from tools import Workspace  # noqa: E402


class ThinkingDepthTests(unittest.IsolatedAsyncioTestCase):
    def _reason_kwargs(self, **overrides):
        values = {
            "tool_rounds": 0,
            "recovery_phase": False,
            "failed_check": False,
            "tests_failed": False,
            "timeout_recovery": False,
        }
        values.update(overrides)
        return values

    def test_default_depth_is_normal_and_unknown_values_fall_back(self):
        self.assertEqual(_normalize_thinking_depth(None), "normal")
        self.assertEqual(_normalize_thinking_depth(""), "normal")
        self.assertEqual(_normalize_thinking_depth("unbekannt"), "normal")
        self.assertEqual(_normalize_thinking_depth("sparsam"), "auto")
        self.assertEqual(_normalize_thinking_depth("EXTENDED"), "extended")

    def test_normal_and_extended_think_on_first_file_change_round(self):
        task = "Fixe den Bug in core/agent.py und fuehre die Tests aus."
        self.assertTrue(_phase_reasoning_enabled(
            task, None, thinking_depth="normal", **self._reason_kwargs()))
        self.assertTrue(_phase_reasoning_enabled(
            task, None, thinking_depth="extended", **self._reason_kwargs()))

    def test_old_auto_behaviour_is_still_available(self):
        task = "Fixe den Bug in core/agent.py und fuehre die Tests aus."
        self.assertFalse(_phase_reasoning_enabled(
            task, None, thinking_depth="auto", **self._reason_kwargs()))

    def test_explicit_think_false_beats_every_depth(self):
        task = "Analysiere den Berry-Patch und erkläre die Ursache."
        for depth in ("auto", "normal", "extended"):
            with self.subTest(depth=depth):
                self.assertFalse(_phase_reasoning_enabled(
                    task, False, thinking_depth=depth, **self._reason_kwargs()))

    def test_timeout_recovery_stays_fast(self):
        task = "Analysiere den Fehler."
        self.assertFalse(_phase_reasoning_enabled(
            task, None, thinking_depth="extended",
            **self._reason_kwargs(timeout_recovery=True)))
        self.assertFalse(_phase_reasoning_enabled(
            task, True, thinking_depth="normal",
            **self._reason_kwargs(timeout_recovery=True)))

    def test_extended_has_larger_reasoning_budget(self):
        task = "Analysiere den Fehler und vergleiche die beiden Pfade."
        normal = _model_output_budget(
            task, deep=True, phase_reasoning=True, thinking_depth="normal")
        extended = _model_output_budget(
            task, deep=True, phase_reasoning=True, thinking_depth="extended")
        self.assertEqual(normal, MAX_REASONING_TOKENS)
        self.assertEqual(extended, MAX_EXTENDED_REASONING_TOKENS)
        self.assertGreater(extended, normal)

    def test_normal_and_extended_reasoning_get_the_configured_call_timeout(self):
        normal = _model_call_timeout(
            90.0, phase_reasoning=True, tool_rounds=0, thinking_depth="normal")
        extended = _model_call_timeout(
            90.0, phase_reasoning=True, tool_rounds=0, thinking_depth="extended")
        self.assertEqual(normal, 90.0)
        self.assertEqual(extended, 90.0)

    def test_agent_stores_normalized_depth(self):
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(object(), Workspace(temp), "test",
                          thinking_depth="EXTENDED", reflections=False)
            self.assertEqual(agent.thinking_depth, "extended")

    async def test_thinking_metrics_are_logged_for_trace(self):
        class FakeOllama:
            async def stream_chat(self, **kwargs):
                yield {"kind": "thinking", "text": "Erst die Struktur pruefen."}
                yield {"kind": "content", "text": "Fertig."}

        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(FakeOllama(), Workspace(temp), "test",
                          thinking_depth="extended", reflections=False)
            events = [
                event
                async for event in agent._call(
                    [{"role": "user", "content": "Analysiere den Fehler."}],
                    {}, think=True, temperature=0.2,
                )
            ]
        metrics = next(event for event in events
                       if event.get("type") == "model_metrics")
        self.assertEqual(metrics["thinking_depth"], "extended")
        self.assertTrue(metrics["think_enabled"])
        self.assertGreater(metrics["thinking_chars"], 0)
        self.assertIsNotNone(metrics["first_thinking_ms"])

    async def test_small_context_caps_output_tokens_for_conversational_calls(self):
        class CapturingOllama:
            options = None

            async def stream_chat(self, **kwargs):
                self.options = kwargs
                yield {"kind": "content", "text": "Antwort."}

        with tempfile.TemporaryDirectory() as temp:
            client = CapturingOllama()
            agent = Agent(client, Workspace(temp), "test", num_ctx=4096,
                          reflections=False)
            async for _event in agent._call(
                [{"role": "user", "content": "Erkläre kurz den Unterschied."}],
                {}, think=False, temperature=0.2, num_predict=4096,
                allow_tools=False,
            ):
                pass

        self.assertEqual(client.options["num_predict"], 1792)


if __name__ == "__main__":
    unittest.main()
