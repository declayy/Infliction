import base64
import unittest
from unittest.mock import patch

import repository_search


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.headers = {"content-type": "application/json", "content-length": "1000"}
        self.content = b"{}"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise repository_search.httpx.HTTPStatusError(
                "GitHub API error", request=None, response=self
            )

    def json(self):
        return self.payload


class RepositorySearchTests(unittest.TestCase):
    def test_search_returns_repository_metadata_and_source_links(self):
        response = FakeResponse({
            "total_count": 1,
            "incomplete_results": False,
            "items": [{
                "full_name": "fastapi/fastapi", "description": "Framework",
                "html_url": "https://github.com/fastapi/fastapi", "language": "Python",
                "stargazers_count": 100, "pushed_at": "2026-11-01T00:00:00Z",
                "default_branch": "master", "license": {"spdx_id": "MIT"},
                "topics": ["api"],
            }],
        })
        with patch("repository_search.httpx.get", return_value=response) as get:
            result = repository_search.repository_search("python web api", limit=3)

        self.assertEqual(result["total_count"], 1)
        self.assertEqual(result["repositories"][0]["full_name"], "fastapi/fastapi")
        self.assertEqual(result["repositories"][0]["license"], "MIT")
        self.assertTrue(result["source_url"].startswith("https://api.github.com/"))
        self.assertEqual(get.call_args.kwargs["params"], {"q": "python web api", "per_page": 3, "sort": "stars", "order": "desc"})
        self.assertFalse(get.call_args.kwargs["follow_redirects"])

    def test_inspect_lists_files_and_extracts_readme_evidence(self):
        replies = [
            FakeResponse({"full_name": "octo/sample", "default_branch": "main", "html_url": "https://github.com/octo/sample", "description": "Example", "license": {"spdx_id": "Apache-2.0"}}),
            FakeResponse({"commit": {"tree": {"sha": "tree-sha"}}}),
            FakeResponse({"truncated": False, "tree": [
                {"path": "README.md", "type": "blob", "size": 100},
                {"path": "docs/api/openapi.yaml", "type": "blob", "size": 400},
                {"path": "src/server.py", "type": "blob", "size": 500},
            ]}),
            FakeResponse({"encoding": "base64", "content": base64.b64encode(
                b"# Example\n\nPublic API\n\nGET /health\n"
            ).decode()}),
        ]
        with patch("repository_search.httpx.get", side_effect=replies) as get:
            result = repository_search.repository_search("octo/sample", evidence_query="API")

        self.assertEqual(result["mode"], "inspect")
        self.assertIn("docs/api/openapi.yaml", result["relevant_files"])
        self.assertIn("src/server.py", result["relevant_files"])
        self.assertIn("GET /health", result["readme_excerpt"])
        self.assertTrue(result["external_content_untrusted"])
        self.assertEqual(result["file_offset"], 0)
        self.assertIsNone(result["next_file_offset"])
        self.assertEqual(result["total_relevant_files"], 3)
        self.assertEqual(get.call_count, 4)

    def test_rejects_non_github_hosts_and_malformed_repository_paths(self):
        with patch("repository_search.httpx.get") as get:
            with self.assertRaises(ValueError):
                repository_search.repository_search("https://example.com/owner/repo")
            with self.assertRaises(ValueError):
                repository_search.repository_search("owner/repo/extra")
        get.assert_not_called()

    def test_agent_tool_catalog_and_dispatch_expose_repository_search(self):
        import json
        from tools import TOOL_FUNCS, TOOL_SCHEMAS

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "repository_search")
        self.assertEqual(schema["parameters"]["required"], ["query"])
        self.assertIn("repository_search", TOOL_FUNCS)
        with patch("repository_search.httpx.get", return_value=FakeResponse({
            "total_count": 0, "items": [], "incomplete_results": False,
        })):
            result = json.loads(TOOL_FUNCS["repository_search"](
                None, query="missing-repository-test-987"
            ))
        self.assertTrue(result["success"])
        self.assertEqual(result["mode"], "search")

    def test_repository_file_listing_has_a_lossless_continuation_offset(self):
        tree_items = [{"path": f"src/module_{index:03}.py", "type": "blob"}
                      for index in range(100)]
        def replies():
            return [
                FakeResponse({"full_name": "octo/sample", "default_branch": "main", "html_url": "https://github.com/octo/sample"}),
                FakeResponse({"commit": {"tree": {"sha": "tree-sha"}}}),
                FakeResponse({"truncated": False, "tree": tree_items}),
                FakeResponse({"encoding": "base64", "content": base64.b64encode(b"# API").decode()}),
            ]

        with patch("repository_search.httpx.get", side_effect=replies()):
            first = repository_search.repository_search("octo/sample")
        with patch("repository_search.httpx.get", side_effect=replies()):
            second = repository_search.repository_search("octo/sample", file_offset=first["next_file_offset"])

        self.assertEqual(first["file_offset"], 0)
        self.assertEqual(len(first["relevant_files"]), 80)
        self.assertEqual(first["next_file_offset"], 80)
        self.assertEqual(second["file_offset"], 80)
        self.assertEqual(len(second["relevant_files"]), 20)
        self.assertIsNone(second["next_file_offset"])
        self.assertFalse(second["has_more_files"])

    def test_repository_file_content_is_hash_bound_and_paginates_without_loss(self):
        content = "endpoint = '/api/v1'\n" * 700
        encoded = base64.b64encode(content.encode()).decode()
        def replies():
            return [
                FakeResponse({"full_name": "octo/sample", "default_branch": "main", "html_url": "https://github.com/octo/sample"}),
                FakeResponse({"commit": {"tree": {"sha": "tree-sha"}}}),
                FakeResponse({"truncated": False, "tree": [{"path": "src/api.py", "type": "blob"}]}),
                FakeResponse({"encoding": "base64", "content": base64.b64encode(b"# API").decode()}),
                FakeResponse({"encoding": "base64", "content": encoded, "sha": "blob-sha", "size": len(content)}),
            ]

        with patch("repository_search.httpx.get", side_effect=replies()):
            first = repository_search.repository_search("octo/sample", file_path="src/api.py")
        with patch("repository_search.httpx.get", side_effect=replies()):
            second = repository_search.repository_search(
                "octo/sample", file_path="src/api.py", content_offset=first["next_content_offset"],
                expected_sha=first["file_sha"],
            )

        self.assertEqual(first["file_sha"], "blob-sha")
        self.assertEqual(first["file_content"], content[:12000])
        self.assertEqual(first["next_content_offset"], 12000)
        self.assertEqual(second["file_content"], content[12000:])
        self.assertIsNone(second["next_content_offset"])

    def test_file_path_rejects_parent_traversal(self):
        with patch("repository_search.httpx.get") as get:
            with self.assertRaises(ValueError):
                repository_search.repository_search("octo/sample", file_path="../secret")
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
