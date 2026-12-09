"""Stufe 4: Eskalierende Workflow-Simulation der Paritätswerkzeuge.

Reihenfolge: Checkpoint -> Memory -> MCP -> Plan -> Hooks -> Subagents ->
Gesamtdurchlauf. Alle Endpoints sind echt; nur externe Systeme (MCP-Server,
Modell) werden ersetzt.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mcp_client
import mcp_elicitation
import plan_mode
import server
from crypto import Vault
from agent import Agent, _task_system_context
from hooks import load_hooks
from project_memory import memory_context
from subagents import (
    AGENT_ROLES, record_subagent, role_tools, subagent_status,
)
from test_workflow_simulation import WorkflowBase
from tools import take_ui_action


def make_plan_registry():
    private = Path(tempfile.mkdtemp(prefix="infliction-plan-test-"))
    return plan_mode.PlanRegistry(
        vault=Vault(private / "keys"), state_dir=private / "plans",
    )


class FakeMcpSession:
    def __init__(self):
        self.calls = []

    def list_tools(self):
        return [{
            "name": "search_forum",
            "description": "Forenbeiträge suchen",
            "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
        }]

    def call(self, name, args):
        self.calls.append((name, args))
        return f"Treffer für {args.get('q', '')}"


class Level4ParityWorkflowTests(WorkflowBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        (self.root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    async def test_exact_slash_command_is_expanded_before_model_round(self):
        (self.root / ".infliction" / "commands").mkdir(parents=True)
        (self.root / ".infliction" / "commands" / "test-short.md").write_text(
            "Run the project's tests by calling run_tests.", encoding="utf-8",
        )

        workspace, messages, task, _ = await server._prepare_chat_state(
            server.ChatRequest(message="/test-short backend"), "", [],
        )
        agent = Agent(None, workspace, "test", reflections=False)
        tool_names = {
            schema.get("function", {}).get("name")
            for schema in agent._tools_for_task(task)
        }

        self.assertIn("run_tests", task)
        self.assertIn("backend", task)
        self.assertEqual(messages[-1]["content"], "/test-short backend")
        self.assertIn("run_tests", _task_system_context(task))
        self.assertIn("run_tests", tool_names)

    # ------------------------------------------------------------------ 4.1
    async def test_checkpoint_snapshot_rewind_roundtrip(self):
        written = await self.client.post("/api/file", json={
            "path": "app.py", "content": "VALUE = 2\n",
        })
        self.assertEqual(written.status_code, 200)

        snap = await self.client.post("/api/checkpoints", json={
            "action": "snapshot", "path": "app.py",
        })
        self.assertTrue(snap.json()["ok"])
        cp_id = snap.json()["checkpoint"]["id"]

        await self.client.post("/api/file", json={
            "path": "app.py", "content": "VALUE = 3\n",
        })
        changed = await self.client.get("/api/file", params={"path": "app.py"})
        self.assertEqual(changed.json()["content"], "VALUE = 3\n")

        rewind = await self.client.post("/api/checkpoints", json={
            "action": "rewind", "checkpoint_id": cp_id,
        })
        self.assertTrue(rewind.json()["ok"])
        restored = await self.client.get("/api/file", params={"path": "app.py"})
        self.assertEqual(restored.json()["content"], "VALUE = 2\n")

        listing = await self.client.post("/api/checkpoints", json={
            "action": "list", "path": "app.py",
        })
        rows = listing.json()["checkpoints"]
        restored_checkpoint = next(row for row in rows if row["id"] == cp_id)
        self.assertEqual(len(restored_checkpoint["sha256"]), 64)

    async def test_checkpoint_verify_endpoint_runs_isolated_restore_without_changing_workspace(self):
        snap = await self.client.post("/api/checkpoints", json={
            "action": "snapshot", "path": "app.py",
        })
        self.assertTrue(snap.json()["ok"])
        cp_id = snap.json()["checkpoint"]["id"]
        await self.client.post("/api/file", json={
            "path": "app.py", "content": "VALUE = 9\n",
        })

        verified = await self.client.post("/api/checkpoints", json={
            "action": "verify", "checkpoint_id": cp_id,
        })

        self.assertTrue(verified.json()["ok"], verified.json())
        self.assertIn("isolierter Rewind", verified.json()["result"])
        current = await self.client.get("/api/file", params={"path": "app.py"})
        self.assertEqual(current.json()["content"], "VALUE = 9\n")

    # ------------------------------------------------------------------ 4.2
    async def test_memory_append_read_replace_workflow(self):
        added = await self.client.post("/api/memory", json={
            "action": "append", "entry": "Immer unittest verwenden",
        })
        self.assertTrue(added.json()["ok"])
        first = await self.client.post("/api/memory", json={"action": "read"})
        first_clean, first_action = take_ui_action(first.json()["result"])
        self.assertIn("Immer unittest verwenden", first_clean)
        self.assertEqual(first_action["action"], "show_memory")

        replaced = await self.client.post("/api/memory", json={
            "action": "replace", "replace": "# Regeln\n- Keine Zensur",
        })
        self.assertTrue(replaced.json()["ok"])
        second = await self.client.post("/api/memory", json={"action": "read"})
        self.assertIn("Keine Zensur", second.json()["result"])
        self.assertNotIn("Immer unittest verwenden", second.json()["result"])
        self.assertIn("Keine Zensur", memory_context(self.root))

        clean, action = take_ui_action(second.json()["result"])
        self.assertNotIn("__infliction_ui__", clean)
        self.assertEqual(action["action"], "show_memory")

    # ------------------------------------------------------------------ 4.3
    async def test_mcp_elicitation_http_endpoints_bridge_waiting_provider_call(self):
        broker = mcp_elicitation.McpElicitationBroker()
        result = {}
        worker = threading.Thread(target=lambda: result.setdefault("response", broker.request(
            server="docs", message="Choose a section", mode="form",
            schema={"type": "object", "properties": {"section": {"type": "string"}}}, timeout=2,
        )))
        with patch.object(mcp_elicitation, "ELICITATIONS", broker):
            worker.start()
            pending = None
            for _ in range(100):
                response = await self.client.get("/api/mcp/elicitation/next")
                pending = response.json().get("request")
                if pending:
                    break
                await asyncio.sleep(0.005)
            self.assertIsNotNone(pending)
            decision = await self.client.post("/api/mcp/elicitation/decision", json={
                "id": pending["id"], "response": {"action": "accept", "content": {"section": "api"}},
            })
            self.assertEqual(decision.status_code, 200)
            await asyncio.to_thread(worker.join, 1)
        self.assertEqual(result["response"], {"action": "accept", "content": {"section": "api"}})

    async def test_mcp_events_endpoint_returns_only_current_workspace_events(self):
        bus = mcp_client.MCP_NOTIFICATIONS
        event = bus.publish(self.root, "docs", {
            "method": "notifications/message",
            "params": {"level": "info", "data": "provider ready"},
        })
        response = await self.client.get("/api/mcp/events", params={"since": 0})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["events"][-1]["seq"], event["seq"])
        self.assertEqual(payload["events"][-1]["message"], "provider ready")
        self.assertEqual(payload["latest_seq"], event["seq"])

    async def test_mcp_discovery_gate_approval_and_schema(self):
        config = self.root / ".infliction" / "mcp.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"servers": {
            "forum": {"transport": "http", "url": "http://127.0.0.1:9/mcp",
                      "approval": "prompt", "read_only": True},
        }}), encoding="utf-8")

        manager = mcp_client.MCPManager()
        fake = FakeMcpSession()
        with patch.object(mcp_client, "MCP_MANAGER", manager), \
                patch("mcp_client._HttpSession", return_value=fake):
            status = await self.client.get("/api/mcp/status")
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()["tool_count"], 1)
            self.assertEqual(status.json()["approved"], [])

            blocked = manager.call(
                self.root, "mcp__forum__search_forum", {"q": "ETW"},
            )
            self.assertFalse(blocked[0])
            self.assertIn("Freigabe", blocked[1])

            approved = await self.client.post("/api/mcp/approve", json={
                "tool": "mcp__forum__search_forum",
            })
            self.assertTrue(approved.json()["ok"])
            ok, result = manager.call(
                self.root, "mcp__forum__search_forum", {"q": "ETW"},
            )
            self.assertTrue(ok)
            self.assertIn("ETW", result)
            self.assertEqual(fake.calls, [("search_forum", {"q": "ETW"})])

            schemas = manager.schemas_for(self.root)
            self.assertEqual(schemas[0]["function"]["name"], "mcp__forum__search_forum")
            self.assertIn("[MCP:forum]", schemas[0]["function"]["description"])

    # ------------------------------------------------------------------ 4.4
    async def test_plan_mode_gate_approval_and_consumption(self):
        registry = make_plan_registry()
        self.assertFalse(plan_mode.is_plan_tool("write_file"))
        self.assertTrue(plan_mode.is_plan_tool("plan_tool"))
        with patch.object(plan_mode, "PLAN_REGISTRY", registry):
            activate = await self.client.post("/api/plan/activate", json={
                "task": "Datei umschreiben",
            })
            self.assertEqual(activate.json()["status"], "planning")

            rejected = await self.client.post("/api/plan/submit", json={
                "plan": "1. Lesen\n2. Aendern",
            })
            self.assertEqual(rejected.status_code, 422)

            submit = await self.client.post("/api/plan/submit", json={
                "plan": "1. Lesen\n2. Aendern",
                "steps": [
                    {
                        "id": "inspect", "title": "Datei lesen",
                        "depends_on": [],
                        "acceptance_criteria": ["Die Zieldatei wurde gelesen."],
                    },
                    {
                        "id": "change", "title": "Änderung umsetzen",
                        "depends_on": ["inspect"],
                        "acceptance_criteria": ["Die Änderung ist durch Tests belegt."],
                    },
                ],
            })
            self.assertEqual(submit.json()["status"], "awaiting_approval")
            self.assertIn("Abhängig von: inspect", submit.json()["plan"])
            self.assertEqual(registry.approved_context("", self.root), "")

            approve = await self.client.post("/api/plan/approve", json={})
            self.assertEqual(approve.json()["status"], "approved")
            context = registry.approved_context("", self.root)
            self.assertIn("1. Lesen", context)
            self.assertEqual(registry.status("", self.root)["status"], "off")
            self.assertEqual(registry.approved_context("", self.root), "")

            cancel = await self.client.post("/api/plan/cancel", json={})
            self.assertEqual(cancel.json()["status"], "cancelled")

    # ------------------------------------------------------------------ 4.5
    async def test_hooks_block_mutation_and_inject_context(self):
        config = self.root / ".infliction" / "hooks.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({
            "hooks": {
                "SessionStart": [{"inject_context": "Projektregel: nur lesen"}],
                "PreToolUse": [{
                    "matcher": "write_file",
                    "deny": True,
                    "reason": "Planmodus aktiv",
                }],
            },
        }), encoding="utf-8")

        hooks = load_hooks(self.root)
        self.assertIn("Projektregel: nur lesen", hooks.session_start().context)
        blocked = hooks.pre_tool_use("write_file", {"path": "app.py"})
        self.assertFalse(blocked.allowed)
        self.assertIn("Planmodus", blocked.reason)
        allowed = hooks.pre_tool_use("read_file", {"path": "app.py"})
        self.assertTrue(allowed.allowed)

    # ------------------------------------------------------------------ 4.6
    async def test_subagents_status_is_read_only_and_bounded(self):
        self.assertEqual(set(AGENT_ROLES), {
            "explore", "plan", "review", "coding", "debug",
            "testing", "docs", "security", "general",
        })
        self.assertTrue(AGENT_ROLES["explore"]["read_only"])
        self.assertNotIn("delegate_task", role_tools("general"))

        record_subagent({
            "role": "review", "summary": "Keine Befunde", "tools_used": ["read_file"],
            "mutated": False, "events": 4,
        }, task="Pruefe app.py")

        response = await self.client.get("/api/agents/status")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body["roles"]), 9)
        self.assertEqual(body["history"][0]["role"], "review")
        self.assertEqual(subagent_status()["history"][0]["summary"], "Keine Befunde")

    # ------------------------------------------------------------------ 4.6b
    async def test_slash_commands_and_skills_endpoint(self):
        directory = self.root / ".infliction" / "commands"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "audit.md").write_text(
            "---\ndescription: Audit\n---\nPruefe alle Dateien.\n",
            encoding="utf-8",
        )
        skill = self.root / ".infliction" / "skills" / "forensic"
        skill.mkdir(parents=True, exist_ok=True)
        (skill / "SKILL.md").write_text(
            "---\ndescription: Forensik\n---\nNur lesend arbeiten.\n",
            encoding="utf-8",
        )

        listed = await self.client.post("/api/commands", json={"action": "list"})
        self.assertTrue(listed.json()["ok"])
        names = {row["name"] for row in listed.json()["commands"]}
        self.assertIn("audit", names)
        self.assertIn("review", names)
        self.assertIn("forensic", {row["name"] for row in listed.json()["skills"]})

        shown = await self.client.post("/api/commands", json={
            "action": "show", "name": "audit",
        })
        self.assertEqual(shown.json()["source"], "command")
        self.assertIn("Pruefe alle Dateien", shown.json()["prompt"])

        skill_shown = await self.client.post("/api/commands", json={
            "action": "show", "name": "forensic",
        })
        self.assertEqual(skill_shown.json()["source"], "skill")
        self.assertIn("Nur lesend", skill_shown.json()["prompt"])

        missing = await self.client.post("/api/commands", json={
            "action": "show", "name": "../../secret",
        })
        self.assertEqual(missing.status_code, 404)

    # ------------------------------------------------------------------ 4.7
    async def test_full_parity_workflow_preserves_order(self):
        """ Ein durchgehender UI-Durchlauf ueber alle neuen Faehigkeiten. """
        call_order: list[str] = []

        snap = await self.client.post("/api/checkpoints", json={
            "action": "snapshot", "path": "app.py",
        })
        self.assertTrue(snap.json()["ok"])
        call_order.append("checkpoint")

        await self.client.post("/api/memory", json={
            "action": "append", "entry": "Parität ist aktiv",
        })
        call_order.append("memory")

        config = self.root / ".infliction" / "mcp.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"servers": {
            "forum": {"transport": "http", "url": "http://127.0.0.1:9/mcp",
                      "approval": "auto"},
        }}), encoding="utf-8")
        manager = mcp_client.MCPManager()
        with patch.object(mcp_client, "MCP_MANAGER", manager), \
                patch("mcp_client._HttpSession", return_value=FakeMcpSession()):
            await self.client.get("/api/mcp/status")
            ok, result = manager.call(self.root, "mcp__forum__search_forum", {"q": "x"})
            self.assertTrue(ok)
            self.assertIn("x", result)
        call_order.append("mcp")

        with patch.object(plan_mode, "PLAN_REGISTRY", make_plan_registry()):
            await self.client.post("/api/plan/activate", json={"task": "Review"})
            await self.client.post("/api/plan/submit", json={
                "plan": "Nur lesen",
                "steps": [{
                    "id": "inspect", "title": "Lesen",
                    "depends_on": [],
                    "acceptance_criteria": ["Die angeforderte Datei wurde gelesen."],
                }],
            })
            await self.client.post("/api/plan/approve", json={})
        call_order.append("plan")

        record_subagent({
            "role": "explore", "summary": "Fertig", "tools_used": ["read_file"],
            "mutated": False, "events": 2,
        }, task="Suche")
        agents = await self.client.get("/api/agents/status")
        self.assertTrue(agents.json()["history"])
        call_order.append("agents")

        self.assertEqual(call_order, [
            "checkpoint", "memory", "mcp", "plan", "agents",
        ])


if __name__ == "__main__":
    unittest.main()
