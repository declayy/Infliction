"""SSE-Regression: Cursor ueber Workspace-Wechsel und Reconnect."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fs_events
import server
from fs_events import FileEventBus
from tools import Workspace


class FsSseCursorTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_event_passes_an_older_client_cursor_from_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "a").mkdir()
            (base / "b").mkdir()
            bus = FileEventBus()
            bus.configure(base / "a")
            for index in range(5):
                bus.notify("modified", f"f{index}.py")
            bus.configure(base / "b")

            with patch.object(fs_events, "FS_EVENTS", bus), \
                    patch.object(server, "ws", Workspace(base / "b")), \
                    patch.object(bus, "ensure_poller", lambda: None):
                response = await server.fs_events(since=0, last_event_id="5")
                stream = response.body_iterator

                async def emit() -> None:
                    await asyncio.sleep(0.02)
                    bus.notify("workspace", ".")

                emitter = asyncio.create_task(emit())
                chunk = await asyncio.wait_for(stream.__anext__(), timeout=2.0)
                await emitter
                await stream.aclose()

            self.assertIn('"kind": "workspace"', chunk)
            self.assertIn('"seq": 6', chunk)

    async def test_workspace_event_replays_before_reconnect(self):
        """Der reale Fall: Event liegt schon im Ring, wenn EventSource reconnectet."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "a").mkdir()
            (base / "b").mkdir()
            bus = FileEventBus()
            bus.configure(base / "a")
            for index in range(5):
                bus.notify("modified", f"f{index}.py")
            bus.configure(base / "b")
            bus.notify("workspace", ".")

            with patch.object(fs_events, "FS_EVENTS", bus), \
                    patch.object(server, "ws", Workspace(base / "b")), \
                    patch.object(bus, "ensure_poller", lambda: None):
                response = await server.fs_events(since=0, last_event_id="5")
                stream = response.body_iterator
                chunk = await asyncio.wait_for(stream.__anext__(), timeout=2.0)
                await stream.aclose()

            self.assertIn('"kind": "workspace"', chunk)
            self.assertIn('"seq": 6', chunk)


    async def test_stale_cursor_after_backend_restart_is_clamped(self):
        """Neuer Prozess: seq beginnt bei 0, der Client meldet noch 50."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bus = FileEventBus()
            bus.configure(root)
            bus.notify("workspace", ".")

            with patch.object(fs_events, "FS_EVENTS", bus), \
                    patch.object(server, "ws", Workspace(root)), \
                    patch.object(bus, "ensure_poller", lambda: None):
                response = await server.fs_events(since=0, last_event_id="50")
                stream = response.body_iterator
                chunk = await asyncio.wait_for(stream.__anext__(), timeout=2.0)
                await stream.aclose()

            self.assertIn('"kind": "workspace"', chunk)
            self.assertIn('"seq": 1', chunk)


if __name__ == "__main__":
    unittest.main()
