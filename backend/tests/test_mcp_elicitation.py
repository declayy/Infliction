from __future__ import annotations

import threading
import time
import unittest

from mcp_elicitation import McpElicitationBroker


class McpElicitationBrokerTests(unittest.TestCase):
    def test_user_response_unblocks_the_waiting_request(self):
        broker = McpElicitationBroker()
        result = {}
        schema = {"type": "object", "properties": {"name": {"type": "string"}}}

        worker = threading.Thread(target=lambda: result.setdefault("value", broker.request(
            server="docs", message="Need a name", schema=schema, timeout=1,
        )))
        worker.start()
        prompt = broker.claim_next()
        self.assertEqual(prompt["server"], "docs")
        self.assertEqual(prompt["schema"], schema)
        self.assertTrue(broker.decide(prompt["id"], {"action": "accept", "content": {"name": "Ada"}}))
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result["value"], {"action": "accept", "content": {"name": "Ada"}})

    def test_timed_out_request_cancels(self):
        broker = McpElicitationBroker()
        self.assertEqual(broker.request(server="docs", message="", schema={}, timeout=0), {"action": "cancel"})

    def test_decision_rejects_invalid_action_or_non_object_content(self):
        broker = McpElicitationBroker()
        results = {}
        worker = threading.Thread(target=lambda: results.setdefault("value", broker.request(
            server="docs", message="Need a name", schema={}, timeout=1,
        )))
        worker.start()
        prompt = broker.claim_next()
        self.assertFalse(broker.decide(prompt["id"], {"action": "approve"}))
        self.assertFalse(broker.decide(prompt["id"], {"action": "accept", "content": []}))
        self.assertTrue(broker.decide(prompt["id"], {"action": "decline"}))
        worker.join(timeout=1)
        self.assertEqual(results["value"], {"action": "decline"})

    def test_pending_queue_and_response_size_are_bounded(self):
        broker = McpElicitationBroker(max_pending=1)
        result = {}
        worker = threading.Thread(target=lambda: result.setdefault("value", broker.request(
            server="docs", message="Wait", schema={}, timeout=1,
        )))
        worker.start()
        prompt = broker.claim_next()
        self.assertEqual(broker.request(server="other", message="Overflow", schema={}, timeout=0), {"action": "cancel"})
        self.assertFalse(broker.decide(prompt["id"], {
            "action": "accept", "content": {"value": "x" * (256 * 1024)},
        }))
        self.assertTrue(broker.decide(prompt["id"], {"action": "cancel"}))
        worker.join(timeout=1)
        self.assertEqual(result["value"], {"action": "cancel"})

    def test_url_mode_acceptance_does_not_include_form_content(self):
        broker = McpElicitationBroker()
        result = {}
        worker = threading.Thread(target=lambda: result.setdefault("value", broker.request(
            server="docs", message="Open", mode="url", url="https://example.org/", timeout=1,
        )))
        worker.start()
        prompt = broker.claim_next()
        self.assertEqual(prompt["mode"], "url")
        self.assertEqual(prompt["url"], "https://example.org/")
        self.assertTrue(broker.decide(prompt["id"], {"action": "accept"}))
        worker.join(timeout=1)
        self.assertEqual(result["value"], {"action": "accept"})

    def test_shutdown_cancels_waiting_prompts(self):
        broker = McpElicitationBroker()
        results = {}
        workers = [threading.Thread(target=lambda index=i: results.setdefault(index, broker.request(
            server="docs", message="Wait", schema={}, timeout=5,
        ))) for i in range(2)]
        for worker in workers:
            worker.start()
        claimed = []
        deadline = time.monotonic() + 1
        while len(claimed) < 2 and time.monotonic() < deadline:
            prompt = broker.claim_next()
            if prompt:
                claimed.append(prompt)
            else:
                time.sleep(0.001)
        self.assertEqual(len(claimed), 2)
        self.assertEqual(broker.cancel_all(), 2)
        for worker in workers:
            worker.join(timeout=1)
            self.assertFalse(worker.is_alive())
        self.assertEqual(results, {
            0: {"action": "cancel", "_shutdown": True},
            1: {"action": "cancel", "_shutdown": True},
        })


if __name__ == "__main__":
    unittest.main()
