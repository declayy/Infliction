"""Regressionsschutz fuer den geerdeten Self-Review-Modus.

Es werden keine echten Modellaufrufe benoetigt: der Agent wird als
Async-Generator mit einer deterministischen Antwort simuliert. Geprueft wird,
dass erfundene Dateien, Zeilen und Belegstellen verworfen werden.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
import self_review
from agent import Agent, _is_read_only_reflection, _requires_file_change
from self_review import (
    MAX_FINDINGS_PER_FILE,
    MAX_TASK_CHARS,
    SELF_REVIEW_TOOLS,
    _review_task,
    parse_findings,
    run_self_review,
    verify_finding,
)
from tools import Workspace


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


def _finding(**overrides):
    item = {
        "file": "sample.py",
        "line": 2,
        "claim": "echter befund",
        "fix": "konkrete aenderung",
        "category": "defense",
        "evidence": "# echte zeile",
    }
    item.update(overrides)
    return item


def _json(*findings):
    return json.dumps(list(findings), ensure_ascii=False)


class ParseFindingsTests(unittest.TestCase):
    def test_accepts_json_fence_and_normalizes_fields(self):
        text = "```json\n" + _json(_finding(category="Attack+Defense")) + "\n```"
        findings, rejected = parse_findings(text, file_name="sample.py")
        self.assertEqual(rejected, [])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["category"], "attack+defense")

    def test_rejects_wrong_file_bad_type_and_invalid_category(self):
        # Inhaltlich falsche Zeilen/Belege werden von verify_finding verworfen,
        # hier wird nur die Struktur der Antwort geprueft.
        text = _json(
            _finding(file="other.py"),
            _finding(category="marketing"),
            _finding(line="2"),
            _finding(evidence=""),
        )
        findings, rejected = parse_findings(text, file_name="sample.py")
        self.assertEqual(findings, [])
        self.assertEqual(len(rejected), 4)

    def test_rejects_non_json_and_non_list(self):
        for text in ("kein json", '{"file": "sample.py"}'):
            findings, rejected = parse_findings(text, file_name="sample.py")
            self.assertEqual(findings, [])
            self.assertTrue(rejected)

    def test_caps_findings_and_rejects_structural_edge_cases(self):
        many = [_finding(line=index + 1) for index in range(MAX_FINDINGS_PER_FILE + 5)]
        findings, rejected = parse_findings(_json(*many), file_name="sample.py")
        self.assertEqual(len(findings), MAX_FINDINGS_PER_FILE)
        self.assertTrue(any("Nur die ersten" in reason for reason in rejected))

        bad = [
            _finding(line=True),
            _finding(line=0),
            _finding(claim=""),
            _finding(fix=""),
            _finding(evidence="x" * 401),
        ]
        findings, rejected = parse_findings(_json(*bad), file_name="sample.py")
        self.assertEqual(findings, [])
        self.assertEqual(len(rejected), len(bad))


class VerifyFindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "sample.py").write_text(
            "x = 1\n# echte zeile\ndef f():\n    pass\n", encoding="utf-8"
        )
        (self.root / "sub").mkdir()
        (self.root / "sub" / "other.py").write_text("y = 2\n", encoding="utf-8")
        self.ws = Workspace(str(self.root))

    def tearDown(self):
        self.temp.cleanup()

    def test_accepts_exact_evidence_in_line_window(self):
        ok, location = verify_finding(self.ws, _finding())
        self.assertTrue(ok)
        self.assertEqual(location, "sample.py:2")

    def test_rejects_missing_line_wrong_evidence_and_unknown_file(self):
        self.assertFalse(verify_finding(self.ws, _finding(line=99))[0])
        self.assertFalse(verify_finding(self.ws, _finding(evidence="nie da"))[0])
        self.assertFalse(verify_finding(self.ws, _finding(file="missing.py"))[0])

    def test_rejects_path_outside_workspace(self):
        outside = str(self.root.parent / "geheim.py")
        ok, _ = verify_finding(self.ws, _finding(file=outside, line=1, evidence="x"))
        self.assertFalse(ok)

    def test_rejects_non_positive_lines_and_matches_normalized_whitespace(self):
        for line in (0, -3):
            ok, reason = verify_finding(self.ws, _finding(line=line))
            self.assertFalse(ok)
            self.assertIn("Zeile", reason)
        ok, location = verify_finding(self.ws, _finding(
            line=3, evidence="def f():\n    pass",
        ))
        self.assertTrue(ok)
        self.assertEqual(location, "sample.py:3")


class FakeAgent:
    """Minimaler Agent-Ersatz mit einer festen Final-Antwort."""

    answers: list[str] = []
    seen: list[dict] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        type(self).seen.append(kwargs)

    async def run(self, messages, task, persist=False):
        match = re.search(r"DATEI: (\S+)", str(task or ""))
        name = Path(match.group(1)).name if match else "a.py"
        yield {"type": "tool_result", "ok": True, "preview": name + ": Zeile 1 ..."}
        yield {"type": "final", "text": type(self).answers.pop(0)}


class SilentAgent(FakeAgent):
    """Modell, das antwortet, ohne die Datei zu lesen."""

    async def run(self, messages, task, persist=False):
        yield {"type": "final", "text": type(self).answers.pop(0)}


class EmptyFindingsOllama:
    """Echter Agentenlauf: read_file aufrufen, dann korrekt '[]' antworten."""

    def __init__(self):
        self.calls = 0

    async def stream_chat(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield {"kind": "tool", "id": "read", "name": "read_file",
                   "arguments": {"path": "a.py"}}
        else:
            yield {"kind": "content", "text": "[]"}
        yield {"kind": "done", "message": {}, "tool_calls": []}


class RunSelfReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "a.py").write_text("x = 1\n# echt A\n", encoding="utf-8")
        (self.root / "b.py").write_text("y = 2\n# echt B\n", encoding="utf-8")
        (self.root / "notanote.txt").write_text("ignore\n", encoding="utf-8")
        self.ws = Workspace(str(self.root))
        FakeAgent.answers = []
        FakeAgent.seen = []

    def tearDown(self):
        self.temp.cleanup()

    async def test_only_verified_findings_survive(self):
        FakeAgent.answers = [
            _json(
                _finding(file="a.py", evidence="# echt A"),
                _finding(file="a.py", line=99, evidence="# echt A"),
                _finding(file="a.py", evidence="# erfunden"),
            ),
            _json(_finding(file="b.py", line=2, evidence="# echt B", category="attack")),
        ]
        with patch.object(self_review, "Agent", FakeAgent):
            result = await run_self_review(
                ws=self.ws, files=["a.py", "b.py"], ollama=object(), model="test"
            )
        self.assertEqual(result["counts"], {"files": 2, "findings": 2, "rejected": 2})
        self.assertEqual(
            {(item["file"], item["category"]) for item in result["findings"]},
            {("a.py", "defense"), ("b.py", "attack")},
        )
        self.assertTrue(all(item["verified_at"] for item in result["findings"]))
        self.assertEqual(len(result["rejected"]), 2)

    async def test_agent_is_created_readonly_without_knowledge(self):
        FakeAgent.answers = [_json()]
        with patch.object(self_review, "Agent", FakeAgent):
            await run_self_review(
                ws=self.ws, files=["a.py"], ollama=object(), model="test"
            )
        kwargs = FakeAgent.seen[0]
        self.assertTrue(kwargs["no_knowledge"])
        self.assertEqual(kwargs["tool_filter"], SELF_REVIEW_TOOLS)
        self.assertFalse(kwargs["reflections"])
        self.assertFalse(kwargs["think"])

    async def test_empty_json_result_is_not_replaced_by_validation_note(self):
        # Regression: Der RunController ersetzte die gueltige kurze Antwort "[]"
        # durch seine 119-Zeichen-Notiz ("Aufgabe bleibt offen"), weil
        # _answer_has_substance short responses verwirft. Der Self-Review-Parser
        # sah dann keine JSON-Liste und meldete einen Fehlalarm.
        (self.root / "test_dummy.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    def test_ok(self): self.assertTrue(True)\n",
            encoding="utf-8",
        )
        result = await run_self_review(
            ws=self.ws, files=["a.py"], ollama=EmptyFindingsOllama(), model="test"
        )
        self.assertEqual(result["counts"], {"files": 1, "findings": 0, "rejected": 0})
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["rejected"], [])

    async def test_answer_without_file_read_is_rejected(self):
        FakeAgent.answers = [_json(_finding(file="a.py", evidence="# echt A"))]
        with patch.object(self_review, "Agent", SilentAgent):
            result = await run_self_review(
                ws=self.ws, files=["a.py"], ollama=object(), model="test"
            )
        self.assertEqual(result["findings"], [])
        self.assertEqual(len(result["rejected"]), 1)
        self.assertIn("Dateilektüre", result["rejected"][0]["reason"])

    async def test_basename_only_file_is_verified_against_reviewed_path(self):
        # Der Prompt verlangt einen Dateinamen. Bei verschachtelten Pfaden
        # ('backend/agent.py') muss 'agent.py' trotzdem gegen die gepruefte
        # Datei verifiziert werden, sonst fallen gueltige Befunde weg.
        (self.root / "backend").mkdir(exist_ok=True)
        (self.root / "backend" / "agent.py").write_text(
            "x = 1\n# echter Agenti-Code\n", encoding="utf-8"
        )
        FakeAgent.answers = [
            _json(_finding(file="agent.py", evidence="# echter Agenti-Code")),
        ]
        with patch.object(self_review, "Agent", FakeAgent):
            result = await run_self_review(
                ws=self.ws, files=["backend/agent.py"],
                ollama=object(), model="test",
            )
        self.assertEqual(result["counts"]["findings"], 1, result["rejected"])
        self.assertEqual(result["findings"][0]["file"], "backend/agent.py")

    async def test_finding_cannot_point_to_another_file_with_same_basename(self):
        (self.root / "backend").mkdir(exist_ok=True)
        (self.root / "backend" / "agent.py").write_text(
            "x = 1\n# echter Agenti-Code\n", encoding="utf-8"
        )
        (self.root / "other").mkdir(exist_ok=True)
        (self.root / "other" / "agent.py").write_text(
            "y = 2\n# echter Agenti-Code\n", encoding="utf-8"
        )
        FakeAgent.answers = [
            _json(_finding(file="other/agent.py", evidence="# echter Agenti-Code")),
        ]
        with patch.object(self_review, "Agent", FakeAgent):
            result = await run_self_review(
                ws=self.ws, files=["backend/agent.py"],
                ollama=object(), model="test",
            )
        self.assertEqual(result["counts"]["findings"], 1, result["rejected"])
        self.assertEqual(result["findings"][0]["file"], "backend/agent.py")

    async def test_file_whitelist_drops_duplicates_dirs_and_unknown_files(self):
        FakeAgent.answers = [_json()]
        with patch.object(self_review, "Agent", FakeAgent):
            result = await run_self_review(
                ws=self.ws,
                files=["a.py", "a.py", "b.py", "missing.py", "../outside.py"],
                ollama=object(),
                model="test",
            )
        self.assertEqual(result["files"], ["a.py", "b.py"])

    async def test_one_failed_file_does_not_stop_the_remaining_files(self):
        class FlakyAgent(FakeAgent):
            async def run(self, messages, task, persist=False):
                if len(type(self).seen) == 1:
                    yield {"type": "error", "message": "Modell timeout"}
                    return
                async for event in super().run(messages, task, persist=persist):
                    yield event

        FakeAgent.answers = [_json(_finding(file="b.py", evidence="# echt B"))]
        with patch.object(self_review, "Agent", FlakyAgent):
            result = await run_self_review(
                ws=self.ws, files=["a.py", "b.py"], ollama=object(), model="test",
            )
        self.assertEqual(result["files"], ["a.py", "b.py"])
        self.assertEqual(result["counts"]["files"], 2)
        self.assertEqual(result["counts"]["findings"], 1)
        self.assertTrue(any("Modell timeout" in item["reason"] for item in result["rejected"]))


class AgentModeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_review_task_is_not_a_change_request_or_chat_reflection(self):
        task = _review_task("a.py")
        self.assertFalse(_requires_file_change(task))
        self.assertFalse(_is_read_only_reflection(task))

    def test_review_task_truncates_oversized_paths_but_keeps_the_marker(self):
        # Runde 19: der Pfad steht zweimal im Prompt; das Budget war nur
        # einfach berechnet, weshalb REVIEW_PROMPT bei langen Pfaden
        # vollstaendig weggeschnitten wurde.
        for path in ("x" * 5_410, "y" * 6_000, "z" * 30_000, "q\\" * 8_000):
            with self.subTest(path_len=len(path)):
                task = _review_task(path)
                self.assertLessEqual(len(task), MAX_TASK_CHARS)
                self.assertTrue(task.startswith("SELF-REVIEW: DATEI:"))
                self.assertIn("read_file", task)
                self.assertIn(self_review.REVIEW_PROMPT, task)
                self.assertIn("evidence (exakter Text", task)

    def test_agent_stores_review_constraints(self):
        agent = Agent(
            object(), self.ws, "test", no_knowledge=True,
            tool_filter=frozenset({"read_file", "grep"}),
        )
        self.assertTrue(agent.no_knowledge)
        self.assertEqual(agent._tool_filter, frozenset({"read_file", "grep"}))

    async def test_execution_gate_blocks_disallowed_tool(self):
        agent = Agent(
            object(), self.ws, "test", no_knowledge=True,
            tool_filter=frozenset({"read_file"}),
        )
        agent.current_task = "DATEI: a.py"
        with patch("agent.run_tool", side_effect=AssertionError("Tool darf nicht laufen")):
            events = [
                event async for event in agent._exec_tools(
                    [], [{"name": "write_file", "arguments": {"path": "a.py"}}]
                )
                if event.get("type") == "tool_result"
            ]
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0]["ok"])
        self.assertIn("nicht erlaubt", events[0]["preview"])


class SelfReviewApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")
        with patch("projects._migrate_legacy"):
            self.store = server.ProjectStore(MemoryVault(), self.root / "store")
        self.project = self.store.create("Review", str(self.root))
        self.store.set_active(self.project["id"])
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="http://test",
        )
        for target, name, value in (
            (server, "projects", self.store),
            (server, "vault", MemoryVault()),
            (server, "ws", Workspace(str(self.root))),
        ):
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    async def test_endpoint_returns_counts_and_rejects_unknown_fields(self):
        payload = {"ok": True, "files": ["a.py"], "findings": [],
                   "rejected": [], "counts": {"files": 1, "findings": 0, "rejected": 0}}
        with patch("self_review.run_self_review", return_value=payload) as run:
            response = await self.client.post("/api/self-review", json={
                "project_id": self.project["id"], "files": ["a.py"],
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), payload)
        self.assertEqual(run.call_args.kwargs["files"], ["a.py"])
        self.assertFalse(run.call_args.kwargs["think"])

        bad = await self.client.post("/api/self-review", json={
            "project_id": self.project["id"], "files": ["a.py"], "bogus": 1,
        })
        self.assertEqual(bad.status_code, 422)

    async def test_endpoint_without_project_fails_cleanly(self):
        inactive = SimpleNamespace(active=None, get=lambda pid: None)
        with patch.object(server, "projects", inactive):
            response = await self.client.post("/api/self-review", json={"files": ["a.py"]})
        self.assertEqual(response.status_code, 400)

    async def test_endpoint_uses_active_project_when_id_is_omitted(self):
        payload = {"ok": True, "files": ["a.py"], "findings": [],
                   "rejected": [], "counts": {"files": 1, "findings": 0, "rejected": 0}}
        with patch("self_review.run_self_review", return_value=payload) as run:
            response = await self.client.post("/api/self-review", json={"files": ["a.py"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(run.call_args.kwargs["files"], ["a.py"])

    async def test_endpoint_validates_ranges_and_file_limit(self):
        invalid = (
            {"files": []},
            {"files": ["a.py"] * 41},
            {"files": ["a.py"], "num_ctx": 1000},
            {"files": ["a.py"], "temperature": 2.0},
        )
        for body in invalid:
            with self.subTest(body=body):
                response = await self.client.post("/api/self-review", json=body)
                self.assertEqual(response.status_code, 422)

    async def test_endpoint_locked_vault_and_missing_workspace(self):
        with patch.object(server, "vault", SimpleNamespace(locked=True)):
            locked = await self.client.post("/api/self-review", json={"files": ["a.py"]})
        self.assertEqual(locked.status_code, 423)

        broken = dict(self.project)
        broken["workspace"] = str(self.root / "nicht-vorhanden")
        with patch.object(self.store, "get", return_value=broken):
            missing = await self.client.post("/api/self-review", json={"files": ["a.py"]})
        self.assertEqual(missing.status_code, 409)


if __name__ == "__main__":
    unittest.main()
