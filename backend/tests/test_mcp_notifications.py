from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mcp_notifications import McpNotificationBus


class McpNotificationBusTests(unittest.TestCase):
    def test_events_are_workspace_scoped_and_drop_protocol_tokens(self):
        bus = McpNotificationBus()
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            event = bus.publish(first, "docs", {
                "jsonrpc": "2.0", "method": "notifications/progress",
                "params": {"progressToken": "secret-correlation", "progress": 2, "total": 5,
                           "message": "Reading reference"},
            })
            own = bus.read(first, since=0)
            other = bus.read(second, since=0)

        self.assertEqual(event["message"], "Reading reference")
        self.assertEqual(event["progress"], 2)
        self.assertEqual(event["total"], 5)
        self.assertNotIn("secret-correlation", repr(own))
        self.assertEqual(len(own["events"]), 1)
        self.assertEqual(other["events"], [])

    def test_logging_notification_is_stringified_and_bounded(self):
        bus = McpNotificationBus()
        with tempfile.TemporaryDirectory() as workspace:
            event = bus.publish(workspace, "builder", {
                "method": "notifications/message",
                "params": {"level": "warning", "logger": "build", "data": {"state": "retry"}},
            })

        self.assertEqual(event["level"], "warning")
        self.assertIn('"state":"retry"', event["message"])
        self.assertLessEqual(len(event["message"]), 2000)

    def test_non_finite_and_unrepresentable_progress_values_are_omitted(self):
        bus = McpNotificationBus()
        with tempfile.TemporaryDirectory() as workspace:
            event = bus.publish(workspace, "builder", {
                "method": "notifications/progress",
                "params": {"progress": 10 ** 10000, "total": float("inf")},
            })

        self.assertIsNone(event["progress"])
        self.assertIsNone(event["total"])

    def test_unknown_notifications_are_ignored_and_history_is_bounded(self):
        bus = McpNotificationBus(max_events=2)
        with tempfile.TemporaryDirectory() as workspace:
            self.assertIsNone(bus.publish(workspace, "docs", {"method": "notifications/unknown"}))
            for index in range(3):
                bus.publish(workspace, "docs", {
                    "method": "notifications/tools/list_changed", "params": {"index": index},
                })
            result = bus.read(workspace, since=0)

        self.assertEqual([item["seq"] for item in result["events"]], [2, 3])
        self.assertTrue(result["gap"])

    def test_eviction_by_other_workspace_still_reports_lost_history(self):
        bus = McpNotificationBus(max_events=2)
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            first_event = bus.publish(first, "docs", {
                "method": "notifications/message", "params": {"data": "first"},
            })
            bus.publish(second, "other", {
                "method": "notifications/message", "params": {"data": "other-1"},
            })
            bus.publish(second, "other", {
                "method": "notifications/message", "params": {"data": "other-2"},
            })
            result = bus.read(first, since=0)

        self.assertEqual(first_event["seq"], 1)
        self.assertEqual(result["events"], [])
        self.assertEqual(result["latest_seq"], 1)
        self.assertTrue(result["gap"])


if __name__ == "__main__":
    unittest.main()
