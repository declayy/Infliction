"""Live-Datei-Ereignisse: Bus, Werkzeug-Hooks und SSE-Verdrahtung."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from fs_events import FileEventBus
from tools import Workspace


class FileEventBusTests(unittest.TestCase):
    def test_notify_returns_monotonic_integer_sequence(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as temp:
            bus.configure(Path(temp))
            first = bus.notify("created", "core/new.py")
            second = bus.notify("modified", r"core\new.py")
            self.assertEqual(first["seq"], 1)
            self.assertEqual(second["seq"], 2)
            self.assertEqual(second["path"], "core/new.py")
            self.assertEqual(
                [event["seq"] for event in bus.events_after(1)], [2],
            )

    def test_server_workspace_change_resets_file_watcher(self):
        old_ws = server.ws
        with tempfile.TemporaryDirectory() as old_root, \
                tempfile.TemporaryDirectory() as new_root:
            bus = FileEventBus()
            bus.configure(Path(old_root))
            bus.notify("modified", "alt.txt")
            try:
                with patch("fs_events.FS_EVENTS", bus):
                    server._set_active_workspace(Workspace(new_root))
                self.assertEqual(Path(server.ws.root).resolve(), Path(new_root).resolve())
                remaining = bus.events_after(0)
                self.assertEqual([e["kind"] for e in remaining], ["workspace"])
                self.assertNotIn("alt.txt", [e["path"] for e in remaining])
                self.assertEqual(bus.root, Path(new_root).resolve())
            finally:
                server.ws = old_ws

    def test_configure_new_root_clears_old_events(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as old_root, \
                tempfile.TemporaryDirectory() as new_root:
            bus.configure(Path(old_root))
            bus.notify("created", "alt.py")
            self.assertEqual(len(bus.events_after(0)), 1)

            bus.configure(Path(new_root))
            self.assertEqual(bus.events_after(0), [])
            # Die Sequenz bleibt ueber den Root-Wechsel monoton, damit eine
            # alte Last-Event-ID neue Events nicht wegfiltert.
            self.assertEqual(bus.notify("created", "neu.py")["seq"], 2)

    def test_notify_ignores_foreign_workspace(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as other:
            bus.configure(Path(temp))
            bus.notify_path("created", Path(other) / "x.txt", Path(other))
            self.assertEqual(bus.events_after(0), [])
            bus.notify_path("created", Path(temp) / "x.txt", Path(temp))
            self.assertEqual(bus.events_after(0)[0]["path"], "x.txt")

    def test_direct_workspace_write_is_not_reported_again_by_next_poll(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bus.configure(root)
            target = root / "written.txt"
            target.write_text("created by a tool", encoding="utf-8")
            bus.notify_path("created", target, root)

            bus.poll_once()

            self.assertEqual(
                [(event["kind"], event["path"]) for event in bus.events_after(0)],
                [("created", "written.txt")],
            )

            target.write_text("modified by a tool", encoding="utf-8")
            bus.notify_path("modified", target, root)
            bus.poll_once()
            self.assertEqual(
                [(event["kind"], event["path"]) for event in bus.events_after(0)],
                [("created", "written.txt"), ("modified", "written.txt")],
            )

            target.unlink()
            bus.notify_path("deleted", target, root)
            bus.poll_once()
            self.assertEqual(
                [(event["kind"], event["path"]) for event in bus.events_after(0)],
                [("created", "written.txt"), ("modified", "written.txt"),
                 ("deleted", "written.txt")],
            )

    def test_poll_discards_stale_scan_after_direct_write_notification(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bus.configure(root)
            target = root / "concurrent.txt"
            original_scan = bus._scan

            def scan_then_write(scan_root):
                snapshot = original_scan(scan_root)
                target.write_text("written during scan", encoding="utf-8")
                bus.notify_path("created", target, root)
                return snapshot

            with patch.object(bus, "_scan", side_effect=scan_then_write):
                bus.poll_once()

            with patch.object(bus, "_scan", wraps=original_scan):
                bus.poll_once()

            self.assertEqual(
                [(event["kind"], event["path"]) for event in bus.events_after(0)],
                [("created", "concurrent.txt")],
            )

    def test_poll_detects_created_modified_and_deleted(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bus.configure(root)
            target = root / "note.txt"
            target.write_text("eins", encoding="utf-8")
            bus.poll_once()
            self.assertEqual(
                [(e["kind"], e["path"]) for e in bus.events_after(0)],
                [("created", "note.txt")],
            )

            # Andere Laenge: Mtime-Aufloesung auf Windows kann sehr grob sein,
            # die Groesse ist jedoch ein verlaessliches Aenderungsmerkmal.
            target.write_text("zwei geaendert", encoding="utf-8")
            bus.poll_once()
            self.assertEqual(
                [(e["kind"], e["path"]) for e in bus.events_after(1)],
                [("modified", "note.txt")],
            )

            target.unlink()
            bus.poll_once()
            self.assertEqual(
                [(e["kind"], e["path"]) for e in bus.events_after(2)],
                [("deleted", "note.txt")],
            )

    def test_poll_discards_signature_when_root_changed_during_scan(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as old_root, \
                tempfile.TemporaryDirectory() as new_root:
            old, new = Path(old_root), Path(new_root)
            (old / "alt.txt").write_text("x", encoding="utf-8")
            (new / "neu.txt").write_text("y", encoding="utf-8")
            bus.configure(old)
            original_scan = bus._scan

            def scan(root):
                result = original_scan(root)
                if root == old:
                    # Workspace-Wechsel mitten im Scan simulieren.
                    bus.configure(new)
                return result

            with patch.object(bus, "_scan", side_effect=scan):
                bus.poll_once()

            self.assertEqual(bus.events_after(0), [])
            self.assertIn("neu.txt", bus._signature)
            self.assertNotIn("alt.txt", bus._signature)

    def test_notify_drops_old_events_after_root_changed_during_poll(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as old_root, \
                tempfile.TemporaryDirectory() as new_root:
            old, new = Path(old_root), Path(new_root)
            bus.configure(old)
            (old / "alt.txt").write_text("x", encoding="utf-8")
            original_notify = bus.notify

            def notify(kind, path, root=None):
                # Root-Wechsel nach der Signaturpruefung, vor dem notify.
                bus.configure(new)
                return original_notify(kind, path, root)

            with patch.object(bus, "notify", side_effect=notify):
                bus.poll_once()

            self.assertEqual(bus.root, new)
            self.assertEqual(bus.events_after(0), [])

    def test_poll_ignores_internal_and_temp_files(self):
        bus = FileEventBus()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bus.configure(root)
            (root / ".infliction").mkdir()
            (root / ".infliction" / "state.json").write_text("{}", encoding="utf-8")
            (root / ".note.txt.abc.tmp").write_text("x", encoding="utf-8")
            bus.poll_once()
            self.assertEqual(bus.events_after(0), [])

    def test_subscriber_receives_event_in_its_loop(self):
        async def run():
            bus = FileEventBus()
            with tempfile.TemporaryDirectory() as temp:
                bus.configure(Path(temp))
                queue = asyncio.Queue()
                bus.subscribe(asyncio.get_running_loop(), queue)
                bus.notify("created", "a.py")
                event = await asyncio.wait_for(queue.get(), timeout=1)
                self.assertEqual(event["path"], "a.py")
                bus.unsubscribe(queue)

        asyncio.run(run())


class FileToolLiveEventTests(unittest.TestCase):
    def test_workspace_writes_emit_live_events(self):
        import fs_events

        original = fs_events.FS_EVENTS
        bus = FileEventBus()
        fs_events.FS_EVENTS = bus
        try:
            with tempfile.TemporaryDirectory() as temp:
                bus.configure(Path(temp))
                workspace = Workspace(temp)
                workspace.write_file("a.txt", "eins")
                workspace.append_file("a.txt", "zwei")
                workspace.create_dir("sub")
                workspace.delete_path("a.txt")
                self.assertEqual(
                    [(e["kind"], e["path"]) for e in bus.events_after(0)],
                    [
                        ("created", "a.txt"),
                        ("modified", "a.txt"),
                        ("created", "sub"),
                        ("deleted", "a.txt"),
                    ],
                )
        finally:
            fs_events.FS_EVENTS = original


class FsStreamRouteTests(unittest.TestCase):
    def test_endpoint_is_a_no_cache_event_stream(self):
        from unittest.mock import patch
        import fs_events

        async def run():
            bus = FileEventBus()
            with tempfile.TemporaryDirectory() as temp:
                with patch.object(server, "ws", Workspace(temp)), \
                        patch.object(fs_events, "FS_EVENTS", bus):
                    response = await server.fs_events(
                        request=None, since=0, last_event_id=None,
                    )
                    self.assertEqual(response.media_type, "text/event-stream")
                    self.assertEqual(response.headers["cache-control"], "no-cache")
                    self.assertEqual(response.headers["x-accel-buffering"], "no")
            await bus.stop_poller()

        asyncio.run(run())
