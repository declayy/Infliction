import unittest
from unittest.mock import patch

import package_registry


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.headers = {"content-type": "application/json", "content-length": "500"}
        self.content = b"{}"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise package_registry.httpx.HTTPStatusError(
                "registry error", request=None, response=self
            )

    def json(self):
        return self.payload


class PackageRegistryTests(unittest.TestCase):
    def test_queries_only_official_read_endpoints_and_normalizes_metadata(self):
        replies = [
            FakeResponse({"info": {"name": "demo", "version": "2.0", "summary": "A demo", "license": "MIT", "project_urls": {"Source": "https://example.test/repo"}}, "releases": {"1": [], "2.0": []}}),
            FakeResponse({"name": "demo", "dist-tags": {"latest": "2.0"}, "versions": {"1": {}, "2.0": {"description": "A demo", "license": "MIT", "repository": {"url": "https://example.test/repo"}}}}),
            FakeResponse({"crate": {"id": "demo", "max_version": "2.0", "description": "A demo", "repository": "https://example.test/repo"}, "versions": [{"num": "2.0"}, {"num": "1"}]}),
            FakeResponse({"items": [{"count": 2, "items": [
                {"catalogEntry": {"id": "demo", "version": "2.0", "description": "A demo", "licenseExpression": "MIT", "projectUrl": "https://example.test/repo"}},
                {"catalogEntry": {"id": "demo", "version": "3.0-beta", "listed": True}},
            ]}]}),
        ]
        with patch("package_registry.httpx.get", side_effect=replies) as get:
            results = [
                package_registry.lookup_package("pypi", "demo"),
                package_registry.lookup_package("npm", "demo"),
                package_registry.lookup_package("crates", "demo"),
                package_registry.lookup_package("nuget", "demo"),
            ]

        self.assertEqual([result["latest"] for result in results], ["2.0"] * 4)
        self.assertEqual(results[3]["latest_prerelease"], "3.0-beta")
        self.assertTrue(all(result["registry_url"].startswith("https://") for result in results))
        self.assertTrue(all(result["source"] for result in results))
        self.assertEqual(get.call_count, 4)
        self.assertTrue(all(call.kwargs["follow_redirects"] is False for call in get.call_args_list))

    def test_rejects_unknown_registry_and_invalid_names_without_network(self):
        with patch("package_registry.httpx.get") as get:
            with self.assertRaises(ValueError):
                package_registry.lookup_package("custom", "demo")
            with self.assertRaises(ValueError):
                package_registry.lookup_package("npm", "../secret")
        get.assert_not_called()

    def test_agent_tool_schema_and_dispatch_expose_read_only_lookup(self):
        from tools import TOOL_FUNCS, TOOL_SCHEMAS

        schema = next(item["function"] for item in TOOL_SCHEMAS
                      if item["function"]["name"] == "package_registry")
        self.assertEqual(schema["parameters"]["required"], ["ecosystem", "package"])
        self.assertIn("package_registry", TOOL_FUNCS)
        with patch("package_registry.httpx.get", return_value=FakeResponse({
            "info": {"name": "demo", "version": "1.0"}, "releases": {"1.0": []}, "urls": []
        })):
            result = TOOL_FUNCS["package_registry"](None, ecosystem="pypi", package="demo")
        self.assertIn('"latest": "1.0"', result)


if __name__ == "__main__":
    unittest.main()
