from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import Agent
from projects import ProjectStore
from tools import Workspace


class MemoryVault:
    locked = False

    def encrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)

    def decrypt(self, raw):
        return bytes(value ^ 0x5A for value in raw)


class SemanticKnowledgeRetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantically_recalled_source_reaches_agent_context_without_keyword_overlap(self):
        class Model:
            def __init__(self):
                self.calls = []

            async def embed(self, _texts):
                return [[1.0, 0.0]]

            async def stream_chat(self, **kwargs):
                self.calls.append(kwargs)
                yield {"kind": "content", "text": "Use git rebase to replay commits."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        task = "How do I flatten my branch after integrating upstream?"
        with tempfile.TemporaryDirectory() as temp, patch("projects._migrate_legacy"):
            store = ProjectStore(MemoryVault(), Path(temp) / "store")
            project = store.create("Recall", temp)
            store.add_knowledge(
                project["id"], title="Git rebase", url="https://git-scm.com/docs/git-rebase",
                content="Rebase reapplies local commits on a new base to keep history linear.",
                source="web_fetch", query="Git rebase linear history",
                embedding=[1.0, 0.0], embedding_model="nomic-embed-text:latest",
            )
            model = Model()
            agent = Agent(
                model, Workspace(temp), "test", project_store=store,
                project_id=project["id"], reflections=False,
            )
            agent.current_task = task
            async for _ in agent._call(
                [{"role": "user", "content": task}], {},
                think=False, temperature=0.2, allow_tools=False,
            ):
                pass

        messages = model.calls[0]["messages"]
        context = "\n".join(
            str(item.get("content") or "")
            for item in messages if item.get("role") == "system"
        )
        self.assertIn("RELEVANTES GESPEICHERTES WISSEN", context)
        self.assertIn("Git rebase", context)
        self.assertIn("https://git-scm.com/docs/git-rebase", context)


if __name__ == "__main__":
    unittest.main()
