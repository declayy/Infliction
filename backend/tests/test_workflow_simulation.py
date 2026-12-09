"""Eskalierende Workflow-Simulation gegen die echten Infliction-Endpoints.

Die Tests folgen dem realen Ablauf der Oberflaeche: Start -> Dateiarbeit ->
Projektwechsel -> Chat/ui_action -> Browser -> Self-Review -> REA/Lab.
Externe Systeme (Ollama, CDP, Lab-Zielprozesse) werden ersetzt, damit die
Simulation deterministisch bleibt; alle Endpoints, Request-Modelle und
Antwortwege sind echt.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from tools import Workspace


class _Vault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


def _payload(lines: str) -> list[dict]:
    return [json.loads(line) for line in lines.splitlines() if line.strip()]


class WorkflowBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.original_ws = server.ws
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        # Sonst wuerde der echte, anders verschluesselte Projektindex aus
        # backend/data/projects in den Test-Store kopiert.
        migration = patch("projects._migrate_legacy")
        migration.start()
        self.addCleanup(migration.stop)
        self.store = server.ProjectStore(_Vault(), self.root / "store")
        for target, name, value in (
            (server, "vault", _Vault()),
            (server, "projects", self.store),
            (server, "ws", Workspace(str(self.root))),
        ):
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)
        self.addCleanup(setattr, server, "ws", self.original_ws)
        self.addCleanup(self.client.aclose)
        self.addCleanup(self.temp.cleanup)

    def _project(self, name: str, folder: str) -> dict:
        target = self.root / folder
        target.mkdir(parents=True, exist_ok=True)
        return self.store.create(name, str(target))


class Level1StartupWorkflowTests(WorkflowBase):
    """Stufe 1: Start, Baum, Dateiarbeit, Suche - der einfachste UI-Pfad."""

    async def test_startup_to_grep_and_knowledge_workflow(self):
        health = await self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["ok"])

        created = await self.client.post(
            "/api/create", json={"path": "src", "type": "dir"}
        )
        self.assertEqual(created.status_code, 200)
        written = await self.client.post(
            "/api/file", json={"path": "src/app.py", "content": "VALUE = 42\n"}
        )
        self.assertEqual(written.status_code, 200)
        read = await self.client.get("/api/file", params={"path": "src/app.py"})
        self.assertEqual(read.json()["content"], "VALUE = 42\n")

        tree = await self.client.get("/api/tree")
        self.assertEqual(tree.json()[0]["name"], "src")
        grep = await self.client.get("/api/grep", params={"pattern": "VALUE"})
        self.assertIn("src/app.py", grep.text)
        no_match = await self.client.get("/api/grep", params={"pattern": "NICHT_DA"})
        self.assertIn("Keine Treffer", no_match.text)

        knowledge = await self.client.get(
            "/api/knowledge/search", params={"q": "ETW"}
        )
        self.assertEqual(knowledge.status_code, 200)
        self.assertIsInstance(knowledge.json()["result"], str)
        playbooks = await self.client.get("/api/knowledge/playbooks")
        self.assertIn("playbooks", playbooks.json())

    async def test_capabilities_snapshot_stays_read_only(self):
        with patch.object(server.ollama, "status", return_value={"available": True}):
            response = await self.client.get("/api/capabilities")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["local_model"], server.DEFAULT_MODEL)
        self.assertTrue(body["rea_available"])
        policy = body["policy"]
        self.assertEqual(policy["policy_id"], "rea-readonly-v2")
        self.assertTrue(policy["requires_explicit_target"])
        self.assertIn("write_file", policy["deny"])
        self.assertNotIn("write_file", policy["allow"])


class Level2ProjectWorkflowTests(WorkflowBase):
    """Stufe 2: Projekt anlegen, wechseln, umbenennen, loeschen."""

    async def test_project_lifecycle_and_history_persistence(self):
        first = self._project("Alpha", "alpha")
        (self.root / "beta-workspace").mkdir(parents=True, exist_ok=True)
        created = await self.client.post("/api/projects", json={
            "name": "Beta", "workspace": str(self.root / "beta-workspace"),
        })
        self.assertEqual(created.status_code, 200)
        second = created.json()["project"]
        self.assertEqual(created.json()["workspace"], str(self.root / "beta-workspace"))
        self.assertEqual(server.ws.root, Path(self.root / "beta-workspace"))

        listing = await self.client.get("/api/projects")
        self.assertEqual(listing.json()["active"], second["id"])
        self.assertEqual(len(listing.json()["projects"]), 2)

        activation = await self.client.post(
            f"/api/projects/{first['id']}/activate"
        )
        self.assertEqual(activation.status_code, 200)
        self.assertEqual(server.ws.root, Path(first["workspace"]))

        saved = await self.client.post(
            f"/api/projects/{first['id']}/messages",
            json=[{"role": "user", "content": "Hallo"}],
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json().get("ok"), True)

        renamed = await self.client.post(
            f"/api/projects/{first['id']}/rename", json={"name": "Alpha Neu"}
        )
        self.assertEqual(renamed.status_code, 200)
        names = [p["name"] for p in renamed.json()["projects"]]
        self.assertIn("Alpha Neu", names)

        deleted = await self.client.delete(f"/api/projects/{first['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertNotEqual(deleted.json()["active"], first["id"])

    async def test_project_switch_keeps_each_workspace_isolated(self):
        first = self._project("One", "one")
        second = self._project("Two", "two")
        (Path(first["workspace"]) / "only-one.txt").write_text("eins", encoding="utf-8")
        (Path(second["workspace"]) / "only-two.txt").write_text("zwei", encoding="utf-8")

        await self.client.post(f"/api/projects/{first['id']}/activate")
        one = await self.client.get("/api/tree")
        self.assertIn("only-one.txt", one.text)
        self.assertNotIn("only-two.txt", one.text)

        await self.client.post(f"/api/projects/{second['id']}/activate")
        two = await self.client.get("/api/tree")
        self.assertIn("only-two.txt", two.text)
        self.assertNotIn("only-one.txt", two.text)

    async def test_missing_workspace_is_flagged_and_reassignable(self):
        project = self._project("Alt", "alt")
        Path(project["workspace"]).rmdir()
        listing = await self.client.get("/api/projects")
        row = next(item for item in listing.json()["projects"] if item["id"] == project["id"])
        self.assertFalse(row["workspace_exists"])

        blocked = await self.client.post(f"/api/projects/{project['id']}/activate")
        self.assertEqual(blocked.status_code, 409)

        replacement = self.root / "alt-neu"
        replacement.mkdir()
        assigned = await self.client.post(
            f"/api/projects/{project['id']}/workspace",
            json={"workspace": str(replacement)},
        )
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertTrue(assigned.json()["tree"] is None)
        listing = await self.client.get("/api/projects")
        row = next(item for item in listing.json()["projects"] if item["id"] == project["id"])
        self.assertTrue(row["workspace_exists"])

        activated = await self.client.post(f"/api/projects/{project['id']}/activate")
        self.assertEqual(activated.status_code, 200)
        self.assertEqual(server.ws.root, replacement.resolve())

    async def test_project_knowledge_stays_local_and_is_searchable(self):
        first = self._project("Wissen", "wissen")
        second = self._project("Anderes", "anderes")
        saved = await self.client.post(f"/api/projects/{first['id']}/knowledge", json={
            "title": "Blue Harbor",
            "content": "Der BLUE_HARBOR flag muss auf true stehen.",
            "source": "manuell",
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(len(saved.json()["entries"]), 1)
        self.assertTrue(saved.json()["entries"][0]["url"].startswith(f"notiz://{first['id']}/"))

        found = await self.client.get(
            f"/api/projects/{first['id']}/knowledge",
            params={"q": "BLUE_HARBOR flag"},
        )
        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()["entries"][0]["title"], "Blue Harbor")

        other_list = await self.client.get(f"/api/projects/{second['id']}/knowledge/list")
        self.assertEqual(other_list.json()["entries"], [])
        other_search = await self.client.get(
            f"/api/projects/{second['id']}/knowledge",
            params={"q": "BLUE_HARBOR flag"},
        )
        self.assertEqual(other_search.json()["entries"], [])


class Level3IntegrationWorkflowTests(WorkflowBase):
    """Stufe 3: Chat/ui_action, Browser, Self-Review, REA/Lab im Gesamtlauf."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.project = self._project("Integration", "integration")
        self.store.set_active(self.project["id"])

    async def test_chat_stream_delivers_ui_action_to_frontend(self):
        async def fake_run(messages, task, persist=False):
            yield {"type": "status", "phase": "working"}
            yield {"type": "ui_action", "action": "show_browser",
                   "args": {"panel": "browser"}, "tool": "ui_control",
                   "id": "call-7"}
            yield {"type": "content", "text": "Browser geoeffnet."}
            yield {"type": "messages", "messages": [
                {"role": "user", "content": task},
                {"role": "assistant", "content": "Browser geoeffnet."},
            ]}

        fake_agent = SimpleNamespace(run=fake_run)
        with patch("server.Agent", return_value=fake_agent):
            response = await self.client.post("/api/chat", json={
                "message": "Oeffne den Browser und zeige die Forenanalyse.",
                "project_id": self.project["id"], "think": False,
            })
        self.assertEqual(response.status_code, 200)
        events = _payload(response.text)
        ui_events = [e for e in events if e.get("type") == "ui_action"]
        self.assertEqual(len(ui_events), 1)
        self.assertEqual(ui_events[0]["action"], "show_browser")
        self.assertEqual(ui_events[0]["id"], "call-7")
        self.assertTrue(any(e.get("type") == "saved" and e.get("ok") for e in events))

    async def test_browser_control_uses_fixed_actions_and_reports_result(self):
        def fake_control(ws, **kwargs):
            self.assertEqual(kwargs["action"], "navigate")
            self.assertEqual(kwargs["url"], "https://forum.example/thread/42")
            return True, "Titel: Beispielthread"

        with patch("browser_control.browser_control", side_effect=fake_control):
            response = await self.client.post("/api/browser/control", json={
                "action": "navigate", "url": "https://forum.example/thread/42",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "result": "Titel: Beispielthread"})

        rejected = await self.client.post("/api/browser/control", json={
            "action": "navigate", "url": "https://forum.example", "javascript": "alert(1)",
        })
        self.assertEqual(rejected.status_code, 422)

    async def test_self_review_own_source_uses_bundled_sources(self):
        from tools import own_source_workspace

        own = Workspace(tempfile.mkdtemp(prefix="infliction-own-"))
        self.addCleanup(own.root.joinpath("agent.py").write_text, "x = 1\n", "utf-8")
        (own.root / "agent.py").write_text("x = 1\n", encoding="utf-8")
        payload = {
            "ok": True, "files": ["agent.py"], "findings": [], "rejected": [],
            "counts": {"files": 1, "findings": 0, "rejected": 0},
        }

        async def fake_review(**kwargs):
            self.assertEqual(kwargs["ws"].root, own.root)
            self.assertEqual(kwargs["files"], ["agent.py"])
            self.assertFalse(kwargs["think"])
            return payload

        with patch.object(server, "projects", self.store), \
                patch("tools.own_source_workspace", return_value=own), \
                patch("self_review.run_self_review", side_effect=fake_review):
            response = await self.client.post("/api/self-review", json={
                "project_id": self.project["id"], "files": ["agent.py"],
                "own_source": True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), payload)

    async def test_rea_and_lab_stay_read_only_without_opt_in(self):
        sessions = await self.client.get("/api/lab/sessions")
        self.assertEqual(sessions.status_code, 200)
        self.assertEqual(sessions.json(), {"sessions": []})

        from lab_mode import LAB

        with patch("lab_mode.LAB.events", return_value=[]) as events:
            stream = await self.client.get("/api/lab/events")
        self.assertEqual(stream.status_code, 200)
        self.assertEqual(stream.json(), {
            "events": [], "stream_id": LAB.stream_id,
        })
        events.assert_called_once()

        denied = await self.client.post("/api/lab/control", json={
            "action": "read", "pid": 4242, "address": "0x1000", "size": 8,
        })
        self.assertEqual(denied.status_code, 200)
        body = json.loads(denied.json()["result"])
        self.assertFalse(body["success"])
        self.assertEqual(body["error_code"].casefold(), "lab_error")
        self.assertIn("lab-session", body["error"].casefold())

        defensive = await self.client.get("/api/defensive/telemetry")
        self.assertEqual(defensive.status_code, 200)
        self.assertIsInstance(defensive.json()["result"], str)

    async def test_full_workflow_order_is_preserved(self):
        """Der komplette UI-Durchlauf in der echten Reihenfolge."""
        created = await self.client.post(
            "/api/create", json={"path": "notes/forum.txt", "type": "file"}
        )
        self.assertEqual(created.status_code, 200)
        await self.client.post("/api/file", json={
            "path": "notes/forum.txt", "content": "Analyse: ETW, Hooking.\n",
        })
        grep = await self.client.get("/api/grep", params={"pattern": "ETW"})
        self.assertIn("notes/forum.txt", grep.text)

        async def fake_run(messages, task, persist=False):
            yield {"type": "ui_action", "action": "open_panel",
                   "args": {"panel": "browser"}, "tool": "ui_control", "id": "u1"}
            yield {"type": "content", "text": "Schritt 1 erledigt."}
            yield {"type": "messages", "messages": [
                {"role": "user", "content": task},
                {"role": "assistant", "content": "Schritt 1 erledigt."},
            ]}

        with patch("server.Agent", return_value=SimpleNamespace(run=fake_run)):
            chat = await self.client.post("/api/chat", json={
                "message": "Analysiere den Thread im Browser.", "think": False,
            })
        self.assertTrue(any(e.get("type") == "ui_action"
                            for e in _payload(chat.text)))

        with patch("browser_control.browser_control", return_value=(
                True, "1 Tab: Forum")):
            browser = await self.client.post("/api/browser/control", json={
                "action": "list_tabs",
            })
        self.assertTrue(browser.json()["ok"])

        with patch("self_review.run_self_review", return_value={
                "ok": True, "files": ["notes/forum.txt"], "findings": [],
                "rejected": [], "counts": {"files": 1, "findings": 0, "rejected": 0},
        }):
            review = await self.client.post("/api/self-review", json={
                "files": ["notes/forum.txt"],
            })
        self.assertEqual(review.json()["counts"]["findings"], 0)

        with patch.object(server.ollama, "status", return_value={"available": True}):
            caps = await self.client.get("/api/capabilities")
        self.assertIn("write_file", caps.json()["policy"]["deny"])


if __name__ == "__main__":
    unittest.main()
