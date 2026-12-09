"""Tests fuer den MCP-Client (Config, Discovery, Approval, Dispatch)."""
from __future__ import annotations

import json
import base64
import io
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from mcp_client import CONFIG_REL, MCP_MANAGER, MCPManager, McpError, _StdioSession, _HttpSession
import mcp_client
from mcp_client import _compact_pe_import_result, _tool_result_text, scope_rea_tools_for_round


class McpResumableTaskTests(unittest.TestCase):
    def test_modern_capabilities_advertise_only_form_elicitation(self):
        meta = mcp_client._modern_meta(mcp_client.LATEST_PROTOCOL_VERSION)
        capabilities = meta["io.modelcontextprotocol/clientCapabilities"]
        self.assertEqual(capabilities, {"elicitation": {"form": {}, "url": {}}})

    def test_url_elicitation_requires_a_credential_free_http_target(self):
        parsed = mcp_client._validate_elicitation_url({
            "mode": "url", "message": "Continue authorization", "url": "https://example.org/authorize?a=1",
        })
        self.assertEqual(parsed["url"], "https://example.org/authorize?a=1")
        for url in ("javascript:alert(1)", "file:///C:/Windows", "https://user:secret@example.org/"):
            with self.subTest(url=url), self.assertRaises(McpError):
                mcp_client._validate_elicitation_url({"mode": "url", "message": "Open", "url": url})

    def test_url_elicitation_retries_with_user_consent_without_form_content(self):
        result = {"resultType": "input_required", "inputRequests": {
            "authorization": {"method": "elicitation/create", "params": {
                "mode": "url", "message": "Authorize provider", "url": "https://example.org/auth",
            }},
        }}
        retry = {}
        with patch.object(mcp_client.ELICITATIONS, "request", return_value={"action": "accept"}) as prompt:
            done = mcp_client._complete_mrtr(
                lambda params: (retry.update(params) or {"resultType": "complete"}),
                server="provider", params={"name": "call"}, result=result,
            )
        self.assertEqual(done["resultType"], "complete")
        self.assertEqual(retry["inputResponses"], {"authorization": {"action": "accept"}})
        self.assertEqual(prompt.call_args.kwargs["mode"], "url")

    def test_input_required_prompts_user_and_resends_response_and_opaque_state(self):
        first = {"resultType": "input_required", "requestState": "opaque-state", "inputRequests": {
            "request-1": {"method": "elicitation/create", "params": {
                "mode": "form", "message": "Choose a version", "requestedSchema": {
                    "type": "object", "properties": {"version": {"type": "string", "enum": ["1", "2"]}},
                    "required": ["version"],
                },
            }},
        }}
        retry = {}
        def send(params):
            retry.update(params)
            return {"resultType": "complete", "content": [{"type": "text", "text": "done"}]}

        with patch.object(mcp_client.ELICITATIONS, "request", return_value={
            "action": "accept", "content": {"version": "2"},
        }) as prompt:
            result = mcp_client._complete_mrtr(
                send, server="catalog", params={"name": "lookup"}, result=first,
            )

        self.assertEqual(result["resultType"], "complete")
        prompt.assert_called_once()
        self.assertEqual(retry["requestState"], "opaque-state")
        self.assertEqual(retry["inputResponses"], {"request-1": {"action": "accept", "content": {"version": "2"}}})

    def test_rejects_unsupported_client_request_without_prompting(self):
        result = {"resultType": "input_required", "inputRequests": {
            "request-1": {"method": "sampling/createMessage", "params": {}},
        }}
        with patch.object(mcp_client.ELICITATIONS, "request") as prompt:
            with self.assertRaisesRegex(McpError, "nicht unterstützte Client-Funktion"):
                mcp_client._complete_mrtr(lambda _params: {}, server="x", params={}, result=result)
        prompt.assert_not_called()

    def test_validates_user_response_against_requested_schema(self):
        result = {"resultType": "input_required", "inputRequests": {
            "request-1": {"method": "elicitation/create", "params": {
                "mode": "form", "message": "Pick", "requestedSchema": {
                    "type": "object", "properties": {"choice": {"type": "string", "enum": ["a", "b"]}},
                    "required": ["choice"],
                },
            }},
        }}
        with patch.object(mcp_client.ELICITATIONS, "request", return_value={
            "action": "accept", "content": {"choice": "outside-enum"},
        }):
            with self.assertRaisesRegex(McpError, "verletzt das angeforderte Schema"):
                mcp_client._complete_mrtr(lambda _params: {}, server="x", params={}, result=result)

    def test_form_schema_supports_titled_multiselect_and_validates_formats(self):
        parsed = mcp_client._validate_elicitation_form({
            "mode": "form", "message": "Pick and enter email", "requestedSchema": {
                "type": "object", "properties": {
                    "topics": {"type": "array", "items": {"type": "string", "anyOf": [
                        {"const": "one", "title": "One"}, {"const": "two", "title": "Two"},
                    ]}},
                    "email": {"type": "string", "format": "email"},
                }, "required": ["topics", "email"],
            },
        })
        self.assertEqual(mcp_client._validate_elicitation_content(
            {"topics": ["one", "two"], "email": "user@example.org"}, parsed["schema"],
        ), "")
        self.assertIn("E-Mail-Adresse", mcp_client._validate_elicitation_content(
            {"topics": ["one"], "email": "invalid"}, parsed["schema"],
        ))


def _write_config(root: Path, servers: dict) -> None:
    path = root / CONFIG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"servers": servers}), encoding="utf-8")


class FakeSession:
    def __init__(self, tools=None, result="fake result"):
        self.tools = tools or []
        self.result = result
        self.calls = []

    def list_tools(self):
        return self.tools

    def call(self, name, args):
        self.calls.append((name, args))
        return self.result


class ConfigTests(unittest.TestCase):
    def test_discovery_cache_is_invalidated_when_server_configuration_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_a = {"first": {
                "transport": "http", "url": "http://first/mcp", "approval": "auto",
            }}
            config_b = {"second": {
                "transport": "http", "url": "http://second/mcp", "approval": "auto",
            }}
            manager = MCPManager()
            sessions = [
                FakeSession(tools=[{"name": "old_tool", "inputSchema": {"type": "object"}}]),
                FakeSession(tools=[{"name": "new_tool", "inputSchema": {"type": "object"}}]),
            ]
            with patch.object(manager, "config", side_effect=[config_a, config_b]), \
                    patch.object(manager, "_session", side_effect=sessions):
                first = manager.schemas_for(root)
                second = manager.schemas_for(root)

        self.assertEqual(first[0]["function"]["name"], "mcp__first__old_tool")
        self.assertEqual(second[0]["function"]["name"], "mcp__second__new_tool")

    def test_no_config_means_no_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = MCPManager()
            self.assertEqual(manager.config(Path(tmp)), {})
            self.assertEqual(manager.schemas_for(Path(tmp)), [])

    def test_malformed_config_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / CONFIG_REL).parent.mkdir(parents=True, exist_ok=True)
            (root / CONFIG_REL).write_text("{bad", encoding="utf-8")
            self.assertEqual(MCPManager().config(root), {})

    def test_close_all_closes_remote_http_sessions(self):
        manager = MCPManager()
        session = Mock()
        manager._sessions["remote"] = session
        manager.close_all()
        session.close.assert_called_once_with()
        self.assertEqual(manager._sessions, {})

    def test_close_all_releases_manager_lock_before_closing_sessions(self):
        import threading
        manager = MCPManager()
        lock_available = threading.Event()

        class Session:
            def close(self):
                worker = threading.Thread(target=lambda: self._acquire())
                worker.start()
                worker.join(timeout=1)

            @staticmethod
            def _acquire():
                with manager._lock:
                    lock_available.set()

        manager._sessions["remote"] = Session()
        manager.close_all()

        self.assertTrue(lock_available.is_set())


class McpStructuredOutputTests(unittest.TestCase):
    def test_mcp_image_content_preserves_text_and_validated_image_bytes(self):
        from PIL import Image

        output = io.BytesIO()
        Image.new("RGB", (4, 4), (12, 34, 56)).save(output, format="PNG")
        encoded = base64.b64encode(output.getvalue()).decode("ascii")

        parser = getattr(mcp_client, "_tool_result_content", None)
        self.assertTrue(callable(parser), "MCP image content needs a typed result parser")
        result = parser({"content": [
            {"type": "text", "text": "Screenshot from the tool."},
            {"type": "image", "mimeType": "image/png", "data": encoded},
        ]})

        self.assertEqual(result.text, "Screenshot from the tool.")
        self.assertEqual(len(result.images), 1)
        self.assertTrue(result.images[0])

    def test_mcp_image_content_rejects_mime_mismatch(self):
        from PIL import Image

        output = io.BytesIO()
        Image.new("RGB", (4, 4), (12, 34, 56)).save(output, format="PNG")
        encoded = base64.b64encode(output.getvalue()).decode("ascii")
        with self.assertRaisesRegex(McpError, "MCP-Bild"):
            parser = getattr(mcp_client, "_tool_result_content", None)
            self.assertTrue(callable(parser), "MCP image content needs a typed result parser")
            parser({"content": [
                {"type": "image", "mimeType": "image/jpeg", "data": encoded},
            ]})

    def test_declared_output_schema_rejects_invalid_structured_result(self):
        with self.assertRaisesRegex(McpError, "structuredContent.*count"):
            _tool_result_text({
                "content": [{"type": "text", "text": "Analysis complete."}],
                "structuredContent": {"count": "many"},
            }, {
                "type": "object",
                "properties": {"count": {"type": "integer"}},
                "required": ["count"],
            })

    def test_tool_result_rejects_malformed_error_flag_and_text_block(self):
        with self.assertRaisesRegex(McpError, "isError.*bool"):
            _tool_result_text({
                "isError": 1,
                "content": [{"type": "text", "text": "reported as success"}],
            })
        with self.assertRaisesRegex(McpError, "Text-Content.*Zeichenkette"):
            _tool_result_text({
                "content": [{"type": "text", "text": 17}],
            })
        malformed_results = (
            ({"content": [None]}, "Content-Block 0 ist kein Objekt"),
            ({"content": [{"type": "resource", "resource": {"text": "source"}}]}, "resource.uri"),
            ({"content": [{"type": "resource_link", "uri": "file:///source.py"}]}, "uri und name"),
            ({"content": [{"type": "resource", "resource": {"uri": "file:///source.py"}}]}, "genau einen text- oder blob-Inhalt"),
            ({"content": [{"type": "resource", "resource": {
                "uri": "file:///source.py", "text": "source", "blob": "c291cmNl",
            }}]}, "genau einen text- oder blob-Inhalt"),
            ({"content": [{"type": "resource", "resource": {
                "uri": " ", "text": "source",
            }}]}, "resource.uri.*nicht leer"),
            ({"content": [{"type": "resource", "resource": {
                "uri": "relative/path", "text": "source",
            }}]}, "resource.uri.*absolute URI"),
            ({"content": [{"type": "resource", "resource": {
                "uri": " urn:source ", "text": "source",
            }}]}, "resource.uri.*absolute URI"),
            ({"content": [{"type": "resource_link", "uri": " ", "name": "source"}]}, "uri.*nicht leer"),
        )
        for result, error in malformed_results:
            with self.subTest(error=error), self.assertRaisesRegex(McpError, error):
                _tool_result_text(result)

    def test_resource_content_and_links_are_preserved_as_text(self):
        result = mcp_client._tool_result_content({"content": [
            {"type": "resource", "resource": {
                "uri": "file:///source.py", "mimeType": "text/x-python",
                "text": "def main(): pass",
            }},
            {"type": "resource_link", "uri": "file:///readme.md", "name": "README"},
        ]})

        self.assertIn("def main(): pass", result.text)
        self.assertIn("README", result.text)
        self.assertIn("file:///readme.md", result.text)

    def test_declared_output_schema_accepts_valid_structured_result(self):
        text = _tool_result_text({
            "content": [{"type": "text", "text": "Analysis complete."}],
            "structuredContent": {"count": 4},
        }, {
            "type": "object",
            "properties": {"count": {"type": "integer"}},
            "required": ["count"],
        })
        self.assertIn("Analysis complete.", text)

    def test_manager_passes_discovered_output_schema_to_mcp_call(self):
        schema = {
            "type": "object",
            "properties": {"count": {"type": "integer"}},
            "required": ["count"],
        }

        class StructuredSession(FakeSession):
            def __init__(self):
                super().__init__(tools=[{
                    "name": "inspect",
                    "inputSchema": {"type": "object", "properties": {}},
                    "outputSchema": schema,
                }])
                self.output_schema = None

            def call_with_schema(self, name, args, output_schema):
                self.output_schema = output_schema
                return _tool_result_text({
                    "content": [{"type": "text", "text": "bad result"}],
                    "structuredContent": {"count": "four"},
                }, output_schema)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"example": {
                "transport": "http", "url": "http://example/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            session = StructuredSession()
            with patch.object(manager, "_session", return_value=session):
                manager.schemas_for(root)
                ok, result = manager.call(root, "mcp__example__inspect", {})
        self.assertFalse(ok)
        self.assertIs(session.output_schema, schema)
        self.assertIn("structuredContent", result)


class HttpSessionProtocolTests(unittest.TestCase):
    def test_modern_http_opens_subscription_and_routes_list_changes(self):
        import threading
        from unittest.mock import patch

        seen = []
        notification_seen = threading.Event()
        requests = []
        subscription_responses = []

        class FakeResponse:
            def __init__(self, payload=None, lines=None):
                self.status_code = 200
                self.headers = {"Content-Type": "application/json" if payload else "text/event-stream"}
                self._payload = payload
                self._lines = lines or []
                self.closed = threading.Event()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def raise_for_status(self):
                return None

            def read(self):
                return json.dumps(self._payload).encode() if self._payload else b""

            def iter_lines(self):
                for line in self._lines:
                    yield line
                if self._lines:
                    self.closed.wait(2)

            def close(self):
                self.closed.set()

        def fake_stream(_method, _url, **kwargs):
            request = kwargs.get("json")
            requests.append(request)
            if request["method"] == "server/discover":
                return FakeResponse({
                    "jsonrpc": "2.0", "id": request["id"],
                    "result": {
                        "resultType": "complete", "supportedVersions": ["2026-07-28"],
                        "capabilities": {"tools": {"listChanged": True}},
                    },
                })
            if request["method"] == "tools/list":
                return FakeResponse({
                    "jsonrpc": "2.0", "id": request["id"], "result": {"tools": []},
                })
            request_id = request["id"]
            events = [
                {"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged",
                 "params": {"notifications": {"toolsListChanged": True},
                            "_meta": {"io.modelcontextprotocol/subscriptionId": request_id}}},
                {"jsonrpc": "2.0", "method": "notifications/tools/list_changed",
                 "params": {"_meta": {"io.modelcontextprotocol/subscriptionId": request_id + 1}}},
                {"jsonrpc": "2.0", "method": "notifications/tools/list_changed",
                 "params": {"_meta": {"io.modelcontextprotocol/subscriptionId": request_id}}},
            ]
            lines = []
            for event in events:
                lines.extend(["data: " + json.dumps(event), ""])
            response = FakeResponse(lines=lines)
            subscription_responses.append(response)
            return response

        session = _HttpSession("modern", {"url": "https://example.test/mcp", "timeout": 1})
        def record(message):
            seen.append(message)
            notification_seen.set()
        session.on_notification = record
        with patch.object(mcp_client.httpx, "stream", side_effect=fake_stream):
            self.assertEqual(session.list_tools(), [])
            self.assertTrue(session._subscription_ready.wait(1))
            self.assertTrue(notification_seen.wait(1))
            session.close()

        subscription_request = next(item for item in requests if item["method"] == "subscriptions/listen")
        self.assertEqual(subscription_request["params"]["notifications"], {"toolsListChanged": True})
        self.assertEqual([item["method"] for item in seen], ["notifications/tools/list_changed"], seen)
        self.assertTrue(subscription_responses[0].closed.is_set())
        self.assertFalse(session._subscription_thread)

    def test_tool_call_metadata_opts_into_progress_and_modern_logs(self):
        legacy = mcp_client._tool_call_metadata(modern=False)
        modern = mcp_client._tool_call_metadata(modern=True)

        self.assertTrue(legacy["progressToken"].startswith("infliction-"))
        self.assertNotIn("io.modelcontextprotocol/logLevel", legacy)
        self.assertEqual(modern["io.modelcontextprotocol/logLevel"], "info")
        self.assertTrue(modern["progressToken"].startswith("infliction-"))

    def test_modern_metadata_preserves_progress_and_log_opt_ins(self):
        session = _HttpSession("modern", {"url": "https://example.test/mcp"})
        session.protocol_version = "2026-07-28"
        session._modern = True
        body, _headers = session._build_request("tools/call", {
            "name": "inspect", "arguments": {},
            "_meta": {"progressToken": "call-123", "io.modelcontextprotocol/logLevel": "info"},
        })

        meta = body["params"]["_meta"]
        self.assertEqual(meta["progressToken"], "call-123")
        self.assertEqual(meta["io.modelcontextprotocol/logLevel"], "info")
        self.assertEqual(meta["io.modelcontextprotocol/protocolVersion"], "2026-07-28")

    def test_modern_request_metadata_is_attached_to_each_request(self):
        session = _HttpSession("modern", {"url": "https://example.test/mcp"})
        session.protocol_version = "2026-07-28"
        session._modern = True
        body, headers = session._build_request("tools/call", {"name": "inspect", "arguments": {}})

        self.assertEqual(body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"], "2026-07-28")
        self.assertEqual(body["params"]["_meta"]["io.modelcontextprotocol/clientInfo"]["name"], "infliction")
        self.assertEqual(headers["MCP-Protocol-Version"], "2026-07-28")
        self.assertEqual(headers["Mcp-Method"], "tools/call")
        self.assertEqual(headers["Mcp-Name"], "inspect")

    def test_modern_discovery_result_selects_modern_without_initialize(self):
        session = _HttpSession("modern", {"url": "https://example.test/mcp"})
        calls = []

        def post(method, params, **_kwargs):
            calls.append(method)
            if method == "server/discover":
                return {
                    "resultType": "complete",
                    "supportedVersions": ["2026-07-28"],
                    "capabilities": {"tools": {}},
                    "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "modern"}},
                }
            return {"tools": [{"name": "inspect"}]}

        session._post = post
        self.assertEqual(session.list_tools(), [{"name": "inspect"}])
        self.assertEqual(calls, ["server/discover", "tools/list"])
        self.assertEqual(session.server_info, {"name": "modern"})

    def test_modern_http_round_trip_uses_required_metadata_and_routing_headers(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(size))
                received.append((body, dict(self.headers)))
                method = body["method"]
                if self.headers.get("MCP-Protocol-Version") != "2026-07-28":
                    self.send_error(400)
                    return
                if method == "server/discover":
                    result = {
                        "resultType": "complete", "supportedVersions": ["2026-07-28"],
                        "capabilities": {"tools": {}},
                    }
                elif method == "tools/list":
                    result = {"tools": [{"name": "inspect"}]}
                else:
                    result = {"resultType": "complete", "content": [{"type": "text", "text": "ok"}]}
                response = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        session = _HttpSession("modern", {"url": f"http://127.0.0.1:{server.server_port}/mcp"})
        try:
            self.assertEqual(session.list_tools(), [{"name": "inspect"}])
            self.assertEqual(session.call("inspect", {}), "ok")
        finally:
            session.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)

        self.assertEqual([item[0]["method"] for item in received], ["server/discover", "tools/list", "tools/call"])
        for body, headers in received:
            meta = body["params"]["_meta"]
            self.assertEqual(meta["io.modelcontextprotocol/protocolVersion"], "2026-07-28")
            self.assertEqual(headers["Mcp-Method"], body["method"])
        self.assertEqual(received[-1][1]["Mcp-Name"], "inspect")

    def test_modern_http_sse_does_not_use_legacy_resume_get(self):
        from contextlib import nullcontext

        class Response:
            status_code = 200
            headers = {"Content-Type": "text/event-stream"}

            def iter_lines(self):
                yield 'data: {"jsonrpc":"2.0","id":1,"result":{"pong":true}}'
                yield ""

        session = _HttpSession("modern", {"url": "https://example.test/mcp"})
        session._modern = True
        session._initialized = True
        with patch("mcp_client.httpx.stream", return_value=nullcontext(Response())), \
                patch("mcp_client.httpx.get", side_effect=AssertionError("modern transport has no resume GET")):
            self.assertEqual(session._post("ping", {}), {"pong": True})

    def test_mcp_parameter_headers_are_validated_and_sent_from_tool_schema(self):
        rules, error = mcp_client._tool_header_rules({
            "name": "inspect", "inputSchema": {
                "type": "object", "properties": {
                    "region": {"type": "string", "x-mcp-header": "Region"},
                },
            },
        })
        self.assertIsNone(error)
        self.assertEqual(rules, [(('region',), "Region")])

        session = _HttpSession("modern", {"url": "https://example.test/mcp"})
        session._modern = True
        session._tool_header_rules = {"inspect": rules}
        _body, headers = session._build_request("tools/call", {
            "name": "inspect", "arguments": {"region": "eu-west"},
        })
        self.assertEqual(headers["Mcp-Param-Region"], "eu-west")

        _rules, invalid = mcp_client._tool_header_rules({
            "name": "invalid", "inputSchema": {
                "type": "object", "properties": {
                    "region": {"type": "array", "items": {"type": "string", "x-mcp-header": "Region"}},
                },
            },
        })
        self.assertIn("statisch erreichbaren", invalid)

        session._initialized = True
        session._post = Mock(return_value={"tools": [
            {"name": "inspect", "inputSchema": {
                "type": "object", "properties": {"region": {
                    "type": "string", "x-mcp-header": "Region",
                }},
            }},
            {"name": "invalid", "inputSchema": {
                "type": "object", "properties": {"region": {
                    "type": "array", "items": {"type": "string", "x-mcp-header": "Region"},
                }},
            }},
        ]})
        with self.assertLogs(level="WARNING"):
            tools = session.list_tools()
        self.assertEqual([tool["name"] for tool in tools], ["inspect"])

    def test_modern_version_metadata_is_added_to_stdio_messages(self):
        session = _StdioSession.__new__(_StdioSession)
        session._modern = True
        session.protocol_version = "2026-07-28"
        session._id = 0
        message = session._build_request("tools/list", {})
        self.assertEqual(message["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"], "2026-07-28")

    def test_stdio_discovery_selects_modern_and_skips_legacy_handshake(self):
        session = _StdioSession.__new__(_StdioSession)
        session._id = 0
        session._lock = __import__("threading").RLock()
        session._initialized = False
        session._modern = False
        session.protocol_version = "2026-07-28"
        session.instructions = ""
        session.server_info = {}
        calls = []

        def send(method, params, **_kwargs):
            calls.append((method, params))
            if method == "server/discover":
                return {
                    "supportedVersions": ["2026-07-28"],
                    "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "stdio-modern"}},
                }
            return {"tools": [{"name": "inspect"}]}

        session._send = send
        session.list_tools()
        self.assertEqual([method for method, _ in calls], ["server/discover", "tools/list"])
        self.assertEqual(session._build_request("tools/list", {})["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"], "2026-07-28")

    def test_http_session_falls_back_to_legacy_sse_transport(self):
        import httpx
        import time

        events = [
            "event: endpoint\ndata: /messages?session=abc\n\n",
            "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"protocolVersion\":\"2024-11-05\",\"serverInfo\":{\"name\":\"legacy\"}}}\n\n",
            "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":4,\"result\":{\"tools\":[{\"name\":\"inspect\"}]}}\n\n",
        ]

        class StreamResponse:
            status_code = 200
            headers = {"Content-Type": "text/event-stream"}

            def raise_for_status(self):
                return None

            def iter_lines(self):
                for event in events:
                    yield from event.splitlines()
                    time.sleep(0.005)

            def close(self):
                pass

        class StreamContext:
            def __enter__(self):
                return StreamResponse()

            def __exit__(self, *_args):
                return False

        fallback = Mock(status_code=404)
        fallback.raise_for_status.side_effect = httpx.HTTPStatusError(
            "not found", request=httpx.Request("POST", "https://example.test/mcp"),
            response=httpx.Response(404, request=httpx.Request("POST", "https://example.test/mcp")),
        )
        accepted = Mock(status_code=202, text="")
        accepted.raise_for_status.return_value = None
        session = _HttpSession("legacy", {"url": "https://example.test/mcp", "timeout": 2})
        discovery_rejected = Mock(status_code=400)
        discovery_rejected.raise_for_status.side_effect = httpx.HTTPStatusError(
            "bad request", request=httpx.Request("POST", "https://example.test/mcp"),
            response=httpx.Response(400, request=httpx.Request("POST", "https://example.test/mcp")),
        )
        stream_responses = iter([nullcontext(discovery_rejected), nullcontext(fallback), StreamContext()])
        with patch("mcp_client.httpx.post", side_effect=[accepted, accepted, accepted]) as post, \
             patch("mcp_client.httpx.stream", side_effect=lambda *_a, **_k: next(stream_responses)) as stream:
            self.assertEqual(session.list_tools(), [{"name": "inspect"}])
            session.close()

        self.assertEqual(stream.call_count, 3)
        self.assertEqual(stream.call_args_list[2].args[:2], ("GET", "https://example.test/mcp"))
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args_list[0].args[0], "https://example.test/messages?session=abc")
        self.assertEqual(post.call_args_list[1].kwargs["json"]["method"], "notifications/initialized")
        self.assertEqual(post.call_args_list[2].kwargs["json"]["method"], "tools/list")

    def test_legacy_sse_transport_works_over_local_http(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import queue
        import threading

        incoming = queue.Queue()
        stopping = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                return

            def do_POST(self):
                if self.path == "/mcp":
                    self.send_error(404)
                    return
                size = int(self.headers.get("Content-Length", "0"))
                incoming.put(json.loads(self.rfile.read(size)))
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def write_event(value):
                    data = value.encode("utf-8")
                    self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
                    self.wfile.flush()

                try:
                    write_event("event: endpoint\ndata: /messages\n\n")
                    while not stopping.is_set():
                        try:
                            message = incoming.get(timeout=0.1)
                        except queue.Empty:
                            continue
                        if "id" not in message:
                            continue
                        if message["method"] == "initialize":
                            result = {"protocolVersion": "2024-11-05", "serverInfo": {"name": "local"}}
                        else:
                            result = {"tools": [{"name": "inspect"}]}
                        payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
                        write_event(f"event: message\ndata: {payload}\n\n")
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        session = _HttpSession("legacy", {"url": f"http://127.0.0.1:{server.server_port}/mcp", "timeout": 3})
        try:
            self.assertEqual(session.list_tools(), [{"name": "inspect"}])
        finally:
            session.close()
            stopping.set()
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=1)

    def test_legacy_sse_endpoint_cannot_change_origin(self):
        session = _HttpSession("legacy", {"url": "https://example.test/mcp"})
        with self.assertRaises(McpError):
            session._legacy_endpoint("https://attacker.test/collect")

    def test_legacy_sse_ignores_unrequested_response_ids(self):
        session = _HttpSession("legacy", {"url": "https://example.test/mcp"})
        session._dispatch_legacy_event(
            "message", ['{"jsonrpc":"2.0","id":999,"result":{}}'],
        )
        self.assertEqual(session._legacy_messages, {})

    def test_streamable_http_resumes_sse_response_from_last_event_id(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        resumed = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                return

            def _write_chunk(self, value):
                data = value.encode("utf-8")
                self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                message = json.loads(self.rfile.read(size))
                if message["method"] != "ping":
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self._write_chunk("id: cursor-1\ndata:\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

            def do_GET(self):
                if self.headers.get("Last-Event-ID") != "cursor-1":
                    self.send_error(400)
                    return
                resumed.set()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                payload = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"pong": True}})
                self._write_chunk(f"id: cursor-2\nevent: message\ndata: {payload}\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        session = _HttpSession("streamable", {
            "url": f"http://127.0.0.1:{server.server_port}/mcp", "timeout": 3,
        })
        try:
            self.assertEqual(session._post("ping", {}), {"pong": True})
            self.assertTrue(resumed.is_set())
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=1)

    def test_server_tool_change_notification_invalidates_discovery_cache(self):
        manager = MCPManager()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = str(root.resolve())
            manager._schemas[key] = [{"type": "function", "function": {"name": "stale"}}]
            manager._output_schemas[key] = {"stale": {"type": "object"}}
            manager._tool_readonly[key] = {"stale": True}
            manager._loaded_at[key] = 1.0

            session = manager._session("remote", {
                "transport": "http", "url": "http://127.0.0.1:8000/mcp",
            }, root)
            session._emit_notification({
                "jsonrpc": "2.0", "method": "notifications/tools/list_changed",
            })

            self.assertNotIn(key, manager._schemas)
            self.assertNotIn(key, manager._output_schemas)
            self.assertNotIn(key, manager._tool_readonly)
            self.assertNotIn(key, manager._loaded_at)
            manager.close_all()

    def test_modern_subscription_loss_invalidates_tool_cache_and_is_logged(self):
        manager = MCPManager()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = str(root.resolve())
            manager._schemas[key] = [{"type": "function", "function": {"name": "stale"}}]
            manager._output_schemas[key] = {"stale": {"type": "object"}}
            manager._tool_readonly[key] = {"stale": True}
            manager._loaded_at[key] = 1.0

            manager._handle_server_notification(root, {
                "method": "notifications/message",
                "params": {"level": "warning", "data": "stream lost"},
                "_infliction": "subscription_lost",
            }, server="remote")
            events = manager.notifications_for(root)

        self.assertNotIn(key, manager._schemas)
        self.assertNotIn(key, manager._output_schemas)
        self.assertNotIn(key, manager._tool_readonly)
        self.assertNotIn(key, manager._loaded_at)
        self.assertEqual(events["events"][-1]["message"], "stream lost")

    def test_stream_parser_routes_server_notifications_before_response(self):
        from mcp_client import _consume_sse_response

        seen = []
        result, cursor, _retry = _consume_sse_response([
            "data: {\"jsonrpc\":\"2.0\",\"method\":\"notifications/tools/list_changed\"}",
            "",
            "id: cursor-2",
            "data: {\"jsonrpc\":\"2.0\",\"id\":7,\"result\":{\"ok\":true}}",
            "",
        ], 7, None, None, on_notification=seen.append)

        self.assertEqual(result["result"], {"ok": True})
        self.assertEqual(cursor, "cursor-2")
        self.assertEqual(seen[0]["method"], "notifications/tools/list_changed")

    def test_stdio_routes_notifications_while_waiting_for_response(self):
        import queue
        import threading
        from types import SimpleNamespace

        session = _StdioSession.__new__(_StdioSession)
        session.server = "docs"
        session._id = 0
        session._lock = threading.RLock()
        session._queue = queue.Queue()
        session._modern = True
        session.protocol_version = mcp_client.LATEST_PROTOCOL_VERSION
        session.timeout = 1
        session.process = SimpleNamespace(stdin=io.StringIO())
        seen = []
        session.on_notification = seen.append
        session._queue.put(json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}}))
        session._queue.put(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}))

        self.assertEqual(session._send("tools/call", {}), {"ok": True})
        self.assertEqual([item["method"] for item in seen], ["notifications/progress"])

    def test_concurrent_http_requests_validate_their_own_jsonrpc_ids(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading

        barrier = threading.Barrier(8)

        class Response:
            status_code = 200
            headers = {"Content-Type": "application/json"}

            def __init__(self, request_id):
                self.payload = json.dumps({
                    "jsonrpc": "2.0", "id": request_id,
                    "result": {"request_id": request_id},
                }).encode("utf-8")

            def raise_for_status(self):
                return None

            def read(self):
                return self.payload

        session = _HttpSession("parallel", {"url": "https://example.test/mcp"})

        def make_response(_method, _url, *, json, **_kwargs):
            barrier.wait(timeout=2)
            return nullcontext(Response(json["id"]))

        with patch("mcp_client.httpx.stream", side_effect=make_response):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _i: session._post("ping", {}), range(8)))

        self.assertEqual(sorted(result["request_id"] for result in results), list(range(1, 9)))

    def test_concurrent_tool_discovery_initializes_http_session_once(self):
        from concurrent.futures import ThreadPoolExecutor
        calls = []

        class Response:
            headers = {"Content-Type": "application/json"}
            status_code = 200

            def __init__(self, body):
                if body["method"] == "notifications/initialized":
                    self.status_code = 202
                    self.payload = b""
                else:
                    result = (
                        {"protocolVersion": "2025-11-25"}
                        if body["method"] == "initialize"
                        else {"tools": [{"name": "inspect"}]}
                    )
                    self.payload = json.dumps({
                        "jsonrpc": "2.0", "id": body["id"], "result": result,
                    }).encode("utf-8")

            def raise_for_status(self):
                return None

            def read(self):
                return self.payload

        session = _HttpSession("concurrent", {"url": "https://example.test/mcp"})

        def response_for(_method, _url, *, json, **_kwargs):
            calls.append(json["method"])
            return nullcontext(Response(json))

        with patch("mcp_client.httpx.stream", side_effect=response_for):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _i: session.list_tools(), range(8)))

        self.assertEqual(calls.count("initialize"), 1)
        self.assertEqual(calls.count("notifications/initialized"), 1)
        self.assertEqual(calls.count("tools/list"), 8)
        self.assertTrue(all(result == [{"name": "inspect"}] for result in results))

    def test_failed_initialized_notification_retries_full_handshake(self):
        session = _HttpSession("retry", {"url": "https://example.test/mcp"})
        methods = []

        def send(method, _params, **_kwargs):
            methods.append(method)
            if method == "initialize":
                session.session_id = "session-new" if methods.count("initialize") > 1 else "session-old"
                return {"protocolVersion": "2025-11-25"}
            if method == "notifications/initialized" and methods.count(method) == 1:
                raise McpError("initialized delivery failed")
            if method == "tools/list":
                return {"tools": [{"name": "inspect"}]}
            return {}

        session._post = send
        with self.assertRaisesRegex(McpError, "initialized delivery failed"):
            session.list_tools()

        self.assertEqual(session.list_tools(), [{"name": "inspect"}])
        self.assertEqual(methods.count("initialize"), 2)
        self.assertEqual(methods.count("notifications/initialized"), 2)
        self.assertEqual(session.session_id, "session-new")

    def test_http_session_close_deletes_remote_session(self):
        session = _HttpSession("example", {
            "url": "https://example.test/mcp",
            "headers": {"Authorization": "Bearer token"},
        })
        session._initialized = True
        session.protocol_version = "2025-11-25"
        session.session_id = "session-123"

        response = Mock(status_code=200)
        with patch("mcp_client.httpx.delete", return_value=response) as delete:
            session.close()

        delete.assert_called_once_with(
            "https://example.test/mcp",
            headers={
                "Authorization": "Bearer token",
                "MCP-Protocol-Version": "2025-11-25",
                "MCP-Session-Id": "session-123",
            },
            timeout=5.0,
        )
        self.assertIsNone(session.session_id)
        self.assertFalse(session._initialized)

    def test_http_session_close_tolerates_server_without_delete_support(self):
        session = _HttpSession("example", {"url": "https://example.test/mcp"})
        session.session_id = "session-123"
        response = Mock(status_code=405)
        with patch("mcp_client.httpx.delete", return_value=response):
            session.close()
        self.assertIsNone(session.session_id)

    def test_http_session_parses_multiline_sse_jsonrpc_data(self):
        class Response:
            def __init__(self, result=None, *, status=200, session_id=None, content_type="application/json", request_id=1):
                self.status_code = status
                self.headers = {"Content-Type": content_type}
                if session_id:
                    self.headers["MCP-Session-Id"] = session_id
                payload = {"jsonrpc": "2.0", "id": request_id, "result": result or {}}
                if content_type == "text/event-stream":
                    pretty = json.dumps(payload, indent=2)
                    self.text = "event: message\n" + "".join(f"data: {line}\n" for line in pretty.splitlines()) + "\n"
                else:
                    self.text = json.dumps(payload)

            def raise_for_status(self):
                return None

            def read(self):
                return self.text.encode("utf-8")

            def iter_lines(self):
                yield from self.text.splitlines()

        responses = [
            Response(status=400, result={}),
            Response({"protocolVersion": "2025-11-25"}, request_id=2),
            Response(status=202),
            Response({"tools": [{"name": "inspect"}]}, content_type="text/event-stream", request_id=4),
        ]
        session = _HttpSession("example", {"url": "https://example.test/mcp"})
        response_iter = iter(responses)
        with patch("mcp_client.httpx.stream", side_effect=lambda *_a, **_k: nullcontext(next(response_iter))):
            self.assertEqual(session.list_tools(), [{"name": "inspect"}])

    def test_http_session_initializes_and_sends_version_and_session_headers(self):
        class Response:
            def __init__(self, result=None, *, status=200, session_id=None, request_id=1):
                self.status_code = status
                self.text = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result or {}}) if result is not None else ""
                self.headers = {"MCP-Session-Id": session_id} if session_id else {}

            def raise_for_status(self):
                return None

        responses = [
            Response(status=400),
            Response({"protocolVersion": "2025-11-25", "capabilities": {},
                      "serverInfo": {"name": "test"}}, session_id="session-123", request_id=2),
            Response(status=202),
            Response({"tools": [{"name": "inspect"}]}, request_id=4),
        ]
        session = _HttpSession("example", {"url": "https://example.test/mcp"})
        response_iter = iter(responses)
        with patch("mcp_client.httpx.stream", side_effect=lambda *_a, **_k: nullcontext(next(response_iter))) as post:
            tools = session.list_tools()

        self.assertEqual([tool["name"] for tool in tools], ["inspect"])
        init_body = post.call_args_list[1].kwargs["json"]
        initialized_body = post.call_args_list[2].kwargs["json"]
        init_headers = post.call_args_list[1].kwargs["headers"]
        initialized_headers = post.call_args_list[2].kwargs["headers"]
        tools_headers = post.call_args_list[3].kwargs["headers"]
        self.assertEqual(init_body["method"], "initialize")
        self.assertEqual(init_body["params"]["protocolVersion"], "2025-11-25")
        self.assertNotIn("MCP-Protocol-Version", init_headers)
        self.assertNotIn("id", initialized_body)
        self.assertEqual(initialized_body["method"], "notifications/initialized")
        self.assertEqual(initialized_headers["MCP-Protocol-Version"], "2025-11-25")
        self.assertEqual(initialized_headers["MCP-Session-Id"], "session-123")
        self.assertEqual(tools_headers["MCP-Protocol-Version"], "2025-11-25")
        self.assertEqual(tools_headers["MCP-Session-Id"], "session-123")

    def test_expired_http_session_is_reinitialized_and_request_retried_once(self):
        import httpx

        class Response:
            def __init__(self, result=None, *, status=200, session_id=None, request_id=1):
                self.status_code = status
                self.text = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result or {}}) if result is not None else ""
                self.headers = {"MCP-Session-Id": session_id} if session_id else {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    request = httpx.Request("POST", "https://example.test/mcp")
                    response = httpx.Response(self.status_code, request=request)
                    raise httpx.HTTPStatusError("expired", request=request, response=response)

        responses = [
            Response(status=400),
            Response({"protocolVersion": "2025-11-25"}, session_id="old", request_id=2),
            Response(status=202),
            Response(status=404),
            Response(status=400),
            Response({"protocolVersion": "2025-11-25"}, session_id="new", request_id=6),
            Response(status=202),
            Response({"tools": [{"name": "inspect"}]}, request_id=8),
        ]
        session = _HttpSession("example", {"url": "https://example.test/mcp"})
        response_iter = iter(responses)
        with patch("mcp_client.httpx.stream", side_effect=lambda *_a, **_k: nullcontext(next(response_iter))) as post:
            tools = session.list_tools()

        self.assertEqual([tool["name"] for tool in tools], ["inspect"])
        self.assertEqual(post.call_count, 8)
        self.assertEqual(post.call_args_list[3].kwargs["headers"]["MCP-Session-Id"], "old")
        self.assertEqual(post.call_args_list[7].kwargs["headers"]["MCP-Session-Id"], "new")

    def test_readonly_tool_names_are_scoped_to_server_and_annotations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {"transport": "http", "url": "http://rea/mcp"}})
            manager = MCPManager()
            session = FakeSession(tools=[
                {"name": "inspect_pe_imports", "annotations": {"readOnlyHint": True}},
                {"name": "debugger_attach", "annotations": {"readOnlyHint": True}},
                {"name": "export_evidence_bundle", "annotations": {
                    "readOnlyHint": True, "destructiveHint": True,
                }},
            ])
            with patch.object(manager, "_session", return_value=session):
                manager.schemas_for(root)
                self.assertEqual(manager.readonly_tool_names(root), {
                    "mcp__rea__inspect_pe_imports",
                })


class StdioSessionShutdownTests(unittest.TestCase):
    def make_session(self, process):
        session = _StdioSession.__new__(_StdioSession)
        session.process = process
        return session

    def test_close_waits_for_child_after_terminate(self):
        process = Mock()
        process.poll.return_value = None

        with patch("mcp_client.terminate_process_tree", return_value=True) as terminate_tree:
            self.make_session(process).close()

        terminate_tree.assert_called_once_with(process)

    def test_close_kills_child_if_graceful_termination_times_out(self):
        process = Mock()
        process.poll.return_value = None

        with patch("mcp_client.terminate_process_tree", return_value=True) as terminate_tree:
            self.make_session(process).close()

        terminate_tree.assert_called_once_with(process)

    def test_stdio_initialization_sends_initialized_notification(self):
        session = _StdioSession.__new__(_StdioSession)
        session._initialized = False
        session._send = Mock(return_value={"protocolVersion": "2024-11-05"})
        session._notify = Mock()

        session.initialize()

        self.assertEqual([call.args[0] for call in session._send.call_args_list], ["server/discover", "initialize"])
        session._notify.assert_called_once_with("notifications/initialized", {})
        self.assertTrue(session._initialized)

    def test_stdio_tools_follow_all_mcp_pages(self):
        session = _StdioSession.__new__(_StdioSession)
        session._initialized = True
        session._send = Mock(side_effect=[
            {"tools": [{"name": "first"}], "nextCursor": "page-2"},
            {"tools": [{"name": "second"}]},
        ])

        self.assertEqual(
            [tool["name"] for tool in session.list_tools()], ["first", "second"],
        )
        self.assertEqual(session._send.call_args_list[1].args, ("tools/list", {"cursor": "page-2"}))

    def test_http_tools_follow_all_mcp_pages(self):
        session = _HttpSession("example", {"url": "https://example.test/mcp"})
        session._initialized = True
        session._post = Mock(side_effect=[
            {"tools": [{"name": "first"}], "nextCursor": "page-2"},
            {"tools": [{"name": "second"}]},
        ])

        self.assertEqual(
            [tool["name"] for tool in session.list_tools()], ["first", "second"],
        )
        self.assertEqual(session._post.call_args_list[1].args, ("tools/list", {"cursor": "page-2"}))

    def test_stdio_mcp_tool_errors_are_not_returned_as_successful_text(self):
        session = _StdioSession.__new__(_StdioSession)
        session._initialized = True
        session._send = Mock(return_value={
            "isError": True,
            "content": [{"type": "text", "text": '{"error":{"code":"procedure_ambiguous"}}'}],
        })

        with self.assertRaisesRegex(McpError, "procedure_ambiguous"):
            session.call("procedure_pseudo_code", {"procedure": "duplicate"})

    def test_http_mcp_tool_errors_are_not_returned_as_successful_text(self):
        session = _HttpSession("example", {"url": "https://example.test/mcp"})
        session._initialized = True
        session._post = Mock(return_value={
            "isError": True,
            "content": [{"type": "text", "text": '{"error":{"code":"timeout"}}'}],
        })

        with self.assertRaisesRegex(McpError, "timeout"):
            session.call("analyze", {})

    def test_mcp_timeout_is_configurable_for_slow_servers(self):
        from mcp_client import _configured_timeout

        self.assertEqual(_configured_timeout({"timeout": 450}), 450)
        self.assertEqual(_configured_timeout({"timeout": 0}), 30)
        self.assertEqual(_configured_timeout({"timeout": 9000}), 3600)


    def test_sessions_are_scoped_to_server_configuration(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            root_a, root_b = Path(a), Path(b)
            _write_config(root_a, {"forum": {
                "transport": "http", "url": "http://forum-a/mcp", "approval": "auto",
            }})
            _write_config(root_b, {"forum": {
                "transport": "http", "url": "http://forum-b/mcp", "approval": "auto",
            }})

            def make_session(_name, cfg):
                return FakeSession(result=cfg["url"])

            manager = MCPManager()
            with patch("mcp_client._HttpSession", side_effect=make_session):
                ok_a, text_a = manager.call(root_a, "mcp__forum__search", {})
                ok_b, text_b = manager.call(root_b, "mcp__forum__search", {})
            self.assertTrue(ok_a)
            self.assertTrue(ok_b)
            self.assertIn("http://forum-a/mcp", text_a)
            self.assertIn("http://forum-b/mcp", text_b)

    def test_dead_stdio_session_is_replaced_instead_of_reused(self):
        class FakeProcess:
            def __init__(self):
                self.dead = False

            def poll(self):
                return 1 if self.dead else None

        class FakeStdioSession:
            instances = []

            def __init__(self, server, cfg, root):
                self.process = FakeProcess()
                FakeStdioSession.instances.append(self)
                self.closed = False

            def list_tools(self):
                return []

            def call(self, name, args):
                return "ok"

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"lokal": {
                "transport": "stdio", "command": ["python", "-m", "fake"],
                "approval": "auto",
            }})
            manager = MCPManager()
            cfg = manager.config(root)["lokal"]
            with patch("mcp_client._StdioSession", FakeStdioSession):
                first = manager._session("lokal", cfg, root)
                self.assertIs(first, manager._session("lokal", cfg, root))
                first.process.dead = True
                replacement = manager._session("lokal", cfg, root)

            self.assertIsNot(first, replacement)
            self.assertEqual(len(FakeStdioSession.instances), 2)
            self.assertTrue(first.closed)
            self.assertFalse(replacement.closed)

    def test_server_names_with_double_underscore_are_callable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"team__tools": {
                "transport": "http", "url": "http://x/mcp", "approval": "prompt",
            }})
            manager = MCPManager()
            fake = FakeSession(result="OK", tools=[{
                "name": "search",
                "inputSchema": {"type": "object", "properties": {}},
            }])
            with patch("mcp_client._HttpSession", return_value=fake):
                schemas = manager.schemas_for(root)
                full_name = "mcp__team__tools__search"
                self.assertIn(full_name, [s["function"]["name"] for s in schemas])
                self.assertTrue(manager.approve(full_name, root))
                ok, text = manager.call(root, full_name, {})
            self.assertTrue(ok, text)
            self.assertIn("OK", text)
            self.assertEqual(fake.calls[-1][0], "search")

    def test_status_shows_only_approvals_of_the_current_project(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            root_a, root_b = Path(a), Path(b)
            _write_config(root_a, {"forum": {
                "transport": "http", "url": "http://forum-a/mcp", "approval": "prompt",
            }})
            _write_config(root_b, {"forum": {
                "transport": "http", "url": "http://forum-b/mcp", "approval": "prompt",
            }})
            manager = MCPManager()
            self.assertTrue(manager.approve("mcp__forum__search", root_a))
            with patch("mcp_client._HttpSession", return_value=FakeSession()):
                self.assertEqual(
                    manager.status(root_a)["approved"], ["mcp__forum__search"],
                )
                self.assertEqual(manager.status(root_b)["approved"], [])


class FlakySession:
    """Erster Discovery-Aufschlag scheitert, danach ist der Server wieder da."""

    def __init__(self, tools=None):
        self.tools = tools or []
        self.calls = 0

    def list_tools(self):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("Verbindung weg")
        return self.tools

    def call(self, name, args):
        return "OK"


class AlwaysFailSession:
    """Dauerhaft nicht erreichbarer MCP-Server."""

    def list_tools(self):
        raise RuntimeError("Verbindung weg")

    def call(self, name, args):
        raise RuntimeError("Verbindung weg")


class DiscoveryTests(unittest.TestCase):
    def test_partial_discovery_failure_uses_short_retry_backoff(self):
        class CountingSession(FakeSession):
            def __init__(self):
                super().__init__(tools=[{"name": "search", "inputSchema": {"type": "object"}}])
                self.discovery_calls = 0

            def list_tools(self):
                self.discovery_calls += 1
                return self.tools

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "healthy": {"transport": "http", "url": "http://healthy/mcp", "approval": "auto"},
                "offline": {"transport": "http", "url": "http://offline/mcp", "approval": "auto"},
            })
            manager = MCPManager()
            healthy = CountingSession()
            with patch.object(manager, "_session", side_effect=lambda server, *_args: (
                    healthy if server == "healthy" else AlwaysFailSession())):
                first = manager.schemas_for(root)
                second = manager.schemas_for(root)
                self.assertEqual([item["function"]["name"] for item in first], [
                    "mcp__healthy__search",
                ])
                self.assertEqual(second, first)
                self.assertEqual(healthy.discovery_calls, 1)

                root_key = str(root.resolve())
                retry_at = manager._discovery_retry_after[root_key] + 0.1
                with patch("mcp_client.time.monotonic", return_value=retry_at):
                    manager.schemas_for(root)
                self.assertEqual(healthy.discovery_calls, 2)

    def test_status_exposes_invalid_tool_schema_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"docs": {
                "transport": "http", "url": "http://docs/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            session = FakeSession(tools=[
                {"name": "valid", "inputSchema": {"type": "object"}},
                {"name": "broken", "inputSchema": {"type": "invalid"}},
            ])
            with patch.object(manager, "_session", return_value=session), \
                    self.assertLogs(level="WARNING"):
                status = manager.status(root)

        server = status["servers"]["docs"]
        self.assertEqual(status["tool_count"], 1)
        self.assertEqual(len(server["discovery_warnings"]), 1)
        self.assertIn("mcp__docs__broken", server["discovery_warnings"][0])

    def test_generic_tool_dispatch_validates_custom_mcp_arguments(self):
        from tools import Workspace, run_tool
        from tool_registry import ToolRegistration, ToolRegistry

        calls = []
        registration = ToolRegistration(
            name="mcp__docs__search",
            schema={"type": "function", "function": {
                "name": "mcp__docs__search", "parameters": {
                    "type": "object", "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }},
            handler=lambda _workspace, **args: calls.append(args) or (True, "ok"),
            contract_version=1, capabilities=frozenset({"external_mcp"}),
            source="mcp",
        )
        registry = ToolRegistry.from_registrations([registration])
        manager = MCPManager()
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            with patch("mcp_client.MCP_MANAGER", manager), \
                    patch.object(manager, "workspace_registry", return_value=registry):
                ok, error = run_tool(workspace, "mcp__docs__search", {})
                self.assertFalse(ok)
                self.assertIn("query", error)
                self.assertEqual(run_tool(
                    workspace, "mcp__docs__search", {"query": "hello"},
                ), (True, "ok"))
        self.assertEqual(calls, [{"query": "hello"}])

    def test_discovery_skips_invalid_external_tool_schemas(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"docs": {
                "transport": "http", "url": "http://docs/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            session = FakeSession(tools=[
                {"name": "valid", "inputSchema": {
                    "type": "object", "properties": {"query": {"type": "string"}},
                }},
                {"name": "invalid_type", "inputSchema": {"type": "not-a-json-type"}},
                {"name": "invalid_shape", "inputSchema": "object"},
                {"name": "invalid_boolean", "inputSchema": False},
            ])
            with patch.object(manager, "_session", return_value=session), \
                    self.assertLogs(level="WARNING") as captured:
                schemas = manager.schemas_for(root)

        self.assertEqual(
            [item["function"]["name"] for item in schemas], ["mcp__docs__valid"],
        )
        self.assertEqual(len(captured.records), 3)
        self.assertTrue(all("MCP-Tool" in record.getMessage() for record in captured.records))

    def test_mcp_status_reports_pinned_provider_identity_without_gating_tools(self):
        tool = {"name": "search", "inputSchema": {"type": "object"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"docs": {
                "transport": "http", "url": "https://docs.example/mcp", "approval": "auto",
                "trust_pins": {"name": "docs-server", "version": "9.9"},
            }})
            manager = MCPManager()
            session = FakeSession(tools=[tool], result="search result")
            session.server_info = {"name": "docs-server", "version": "2.1"}
            with patch.object(manager, "_session", return_value=session):
                status = manager.status(root)
                ok, result = manager.call(root, "mcp__docs__search", {})
                _write_config(root, {"docs": {
                    "transport": "http", "url": "https://docs.example/mcp", "approval": "auto",
                    "trust_pins": {
                        "name": "docs-server", "version": "2.1",
                        "tool_manifest_sha256": status["servers"]["docs"]["tool_manifest_sha256"],
                    },
                }})
                matching_status = manager.status(root)

        server = status["servers"]["docs"]
        self.assertEqual(server["provider_name"], "docs-server")
        self.assertEqual(server["provider_version"], "2.1")
        self.assertRegex(server["tool_manifest_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(server["trust_state"], "pin_mismatch")
        self.assertEqual(matching_status["servers"]["docs"]["trust_state"], "pin_match")
        self.assertTrue(ok)
        self.assertIn("search result", result)

    def test_registered_mcp_dispatch_uses_the_snapshot_handler_and_rich_handler(self):
        from tool_registry import ToolRegistration, ToolRegistry

        calls = []
        schema = {"type": "function", "function": {
            "name": "mcp__docs__search", "parameters": {
                "type": "object", "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        }}
        registration = ToolRegistration(
            name="mcp__docs__search", schema=schema,
            handler=lambda _workspace, **args: calls.append(("plain", args)) or (True, "text"),
            rich_handler=lambda _workspace, **args: calls.append(("rich", args)) or (True, "text", ("image",)),
            contract_version=1, capabilities=frozenset({"external_mcp"}),
            source="mcp", trust_state="unverified",
        )
        registry = ToolRegistry.from_registrations([registration])
        manager = MCPManager()
        with patch.object(manager, "workspace_registry", return_value=registry):
            self.assertEqual(manager.call_registered("workspace", "mcp__docs__search", {"query": "x"}),
                             (True, "text"))
            self.assertEqual(manager.call_registered(
                "workspace", "mcp__docs__search", {"query": "y"}, rich=True,
            ), (True, "text", ("image",)))
            invalid = manager.call_registered("workspace", "mcp__docs__search", {})
            self.assertFalse(invalid[0])
            self.assertIn("query", invalid[1])
            missing = manager.call_registered("workspace", "mcp__docs__missing", {})
            self.assertFalse(missing[0])
            self.assertIn("nicht im Workspace-Registry-Snapshot", missing[1])
        self.assertEqual(calls, [("plain", {"query": "x"}), ("rich", {"query": "y"})])

    def test_workspace_registry_merges_mcp_tools_with_provider_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"docs": {
                "transport": "http", "url": "http://docs/mcp", "approval": "prompt",
            }})
            manager = MCPManager()
            session = FakeSession(tools=[{
                "name": "search",
                "description": "Search connected docs",
                "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
                "annotations": {"readOnlyHint": True},
            }], result="docs result")
            session.server_info = {"name": "docs-server", "version": "2.1"}
            with patch.object(manager, "_session", return_value=session):
                registry = manager.workspace_registry(root)
                external = registry.get("mcp__docs__search")
                local = registry.get("read_file")
                self.assertIsNotNone(external)
                self.assertIsNotNone(local)
                self.assertEqual(external.source, "mcp")
                self.assertEqual(external.provider_version, "2.1")
                self.assertEqual(external.trust_state, "unverified")
                self.assertEqual(external.provider_name, "docs-server")
                self.assertRegex(external.tool_manifest_sha256, r"^[0-9a-f]{64}$")
                self.assertIn("read_only", external.capabilities)
                self.assertIn("approval_required", external.capabilities)
                self.assertIn("read_only", local.capabilities)
                self.assertTrue(manager.approve("mcp__docs__search", root))
                approved = manager.workspace_registry(root).get("mcp__docs__search")
                self.assertIn("approved", approved.capabilities)
                ok, result = approved.handler(root, query="agent")

        self.assertTrue(ok)
        self.assertIn("docs result", result)

    def test_oversized_rea_import_result_is_compacted_as_valid_complete_name_inventory(self):
        payload = {
            "evidence_id": "ev-imports",
            "operation": "inspect_pe_imports",
            "subject": {"name": "sample.dll", "local_path": "C:/sample.dll"},
            "normalized_result": {
                "format": "pe32-plus",
                "coverage": {"status": "complete", "imported_functions": 2},
                "issues": [],
                "imports": [{"index": 0, "name": "kernel32.dll", "functions": [
                    {"name": "LoadLibraryW", "ordinal": None, "iat_rva": 99},
                    {"name": "GetProcAddress", "ordinal": None, "iat_rva": 100},
                ]}],
                "delay_imports": [],
            },
            "raw_result": {"vendor_debug_blob": "x" * 4000},
        }

        result = _compact_pe_import_result(json.dumps(payload), max_chars=1200)
        compact = json.loads(result)

        self.assertEqual(compact["evidence_id"], "ev-imports")
        self.assertEqual(compact["delivery"]["projection"], "complete_import_names")
        self.assertEqual(
            compact["normalized_result"]["imports"][0]["functions"],
            ["LoadLibraryW", "GetProcAddress"],
        )
        self.assertEqual(compact["normalized_result"]["coverage"]["status"], "complete")
        self.assertNotIn("iat_rva", result)

    def test_extreme_rea_import_result_stays_valid_under_small_response_budget(self):
        payload = {
            "evidence_id": "ev-large",
            "operation": "inspect_pe_imports",
            "subject": {"name": "large.dll", "local_path": "C:/large.dll"},
            "normalized_result": {
                "format": "pe32-plus",
                "coverage": {"status": "complete", "imported_functions": 30},
                "imports": [{"index": i, "name": "d" * 160, "functions": [
                    {"name": "f" * 180, "ordinal": None} for _ in range(3)
                ]} for i in range(10)],
                "delay_imports": [],
            },
            "raw_result": "x" * 20000,
        }

        result = _compact_pe_import_result(json.dumps(payload), max_chars=1000)
        compact = json.loads(result)

        self.assertLessEqual(len(result), 1000)
        self.assertFalse(compact["delivery"]["rows_complete"])

    def test_rea_relative_artifact_paths_resolve_against_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "Wldp.dll"
            target.write_bytes(b"MZ")
            _write_config(root, {"rea": {
                "transport": "stdio", "command": ["node", "rea.mjs"],
                "approval": "auto",
            }})
            fake = FakeSession()
            manager = MCPManager()
            with patch("mcp_client._StdioSession", return_value=fake):
                ok, result = manager.call(
                    root, "mcp__rea__inspect_pe_imports", {"path": "./Wldp.dll"},
                )

        self.assertTrue(ok, result)
        self.assertEqual(fake.calls[0][1]["path"], str(target.resolve()))

    def test_rea_pe_import_budget_covers_the_complete_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "Wldp.dll"
            target.write_bytes(b"MZ" + b"x" * 120_000)
            expected_size = target.stat().st_size
            _write_config(root, {"rea": {
                "transport": "stdio", "command": ["node", "rea.mjs"],
                "approval": "auto",
            }})
            fake = FakeSession()
            manager = MCPManager()
            with patch("mcp_client._StdioSession", return_value=fake):
                ok, result = manager.call(
                    root, "mcp__rea__inspect_pe_imports",
                    {"path": str(target), "max_file_bytes": 20_000},
                )

        self.assertTrue(ok, result)
        self.assertEqual(fake.calls[0][1]["max_file_bytes"], expected_size)
        self.assertIn("vollstaendige Dateigroesse", result)

    def test_rea_evidence_bundle_drops_options_invalid_for_selected_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "stdio", "command": ["node", "rea.mjs"],
                "approval": "auto",
            }})
            fake = FakeSession()
            manager = MCPManager()
            with patch("mcp_client._StdioSession", return_value=fake):
                ok, result = manager.call(
                    root, "mcp__rea__get_evidence_bundle",
                    {"detail": "summary", "traversal": "retained-closure",
                     "link_status": "all", "filters": {"target_sha256": "a" * 64}},
                )

        self.assertTrue(ok, result)
        self.assertEqual(fake.calls[0][1], {
            "detail": "summary", "filters": {"target_sha256": "a" * 64},
        })
        self.assertIn("traversal gilt nur fuer detail=links", result)

    def test_rea_evidence_bundle_converts_filtered_complete_to_records(self):
        from mcp_client import _rea_evidence_bundle_options

        arguments, note = _rea_evidence_bundle_options("get_evidence_bundle", {
            "detail": "complete", "filters": {"evidence_id": "ev_" + "a" * 64},
            "traversal": "retained-closure", "link_status": "missing",
        })

        self.assertEqual(arguments, {
            "detail": "records", "filters": {"evidence_id": "ev_" + "a" * 64},
        })
        self.assertIn("detail=records", note)

    def test_mcp_tool_error_reaches_agent_as_failed_call(self):
        class ToolErrorSession(FakeSession):
            def call(self, name, args):
                raise McpError('{"error":{"code":"procedure_ambiguous","remediation":{"action":"use exact address"}}}')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=ToolErrorSession()):
                ok, text = manager.call(root, "mcp__rea__procedure_pseudo_code", {})
            self.assertFalse(ok)
            self.assertIn("procedure_ambiguous", text)
            self.assertIn("use exact address", text)

    def test_bundled_rea_is_registered_when_runtime_paths_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node = root / "node.exe"
            entry = root / "rea.mjs"
            node.write_text("", encoding="utf-8")
            entry.write_text("", encoding="utf-8")
            with patch.dict("os.environ", {
                "INFLICTION_REA_NODE": str(node),
                "INFLICTION_REA_ENTRY": str(entry),
            }, clear=False):
                cfg = MCPManager().config(root)["rea"]
            self.assertEqual(cfg["transport"], "stdio")
            self.assertEqual(cfg["command"], [str(node), str(entry), "mcp"])
            self.assertEqual(cfg["timeout"], 900)
            self.assertEqual(cfg["max_result_chars"], 50000)
            self.assertEqual(cfg["env"]["REA_MCP_INPUT_SCHEMA_PROFILE"], "compact")

    def test_rea_schemas_are_task_scoped_but_other_mcp_servers_remain_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {
                "rea": {"transport": "http", "url": "http://rea/mcp", "approval": "auto"},
                "forum": {"transport": "http", "url": "http://forum/mcp", "approval": "auto"},
            })
            rea = FakeSession(tools=[
                {"name": "open_binary", "inputSchema": {"type": "object"}},
                {"name": "batch_decompile", "inputSchema": {"type": "object"}},
                {"name": "inspect_web_page", "inputSchema": {"type": "object"}},
            ])
            forum = FakeSession(tools=[
                {"name": "search", "inputSchema": {"type": "object"}},
            ])
            manager = MCPManager()
            with patch("mcp_client._HttpSession", side_effect=[rea, forum]):
                schemas = manager.schemas_for_task(root, "Analysiere diese DLL und dekompiliere sie")
            names = [schema["function"]["name"] for schema in schemas]
            self.assertIn("mcp__rea__open_binary", names)
            self.assertIn("mcp__rea__batch_decompile", names)
            self.assertNotIn("mcp__rea__inspect_web_page", names)
            self.assertIn("mcp__forum__search", names)

    def test_native_dll_task_does_not_offer_managed_or_low_level_tools_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            rea = FakeSession(tools=[
                {"name": name, "inputSchema": {"type": "object"}}
                for name in (
                    "list_documents", "open_binary", "binary_session", "binary_overview",
                    "inspect_artifact", "list_procedures", "list_strings",
                    "procedure_pseudo_code", "batch_decompile", "get_evidence_bundle",
                    "procedure_assembly", "procedure_callers", "trace_call_path",
                    "inspect_managed_artifact", "inspect_managed_members",
                    "import_managed_reconstruction",
                )
            ])
            with patch("mcp_client._HttpSession", return_value=rea):
                candidates = MCPManager().schemas_for_task(root, "Analysiere diese DLL")
                schemas = scope_rea_tools_for_round(
                    candidates, "Analysiere diese DLL", observed_tools=(),
                )

        names = {schema["function"]["name"] for schema in schemas}
        self.assertTrue({
            "mcp__rea__open_binary", "mcp__rea__list_documents",
            "mcp__rea__binary_session", "mcp__rea__inspect_managed_artifact",
        } <= names)
        self.assertTrue({
            "mcp__rea__procedure_assembly", "mcp__rea__procedure_callers",
            "mcp__rea__trace_call_path", "mcp__rea__inspect_managed_members",
            "mcp__rea__import_managed_reconstruction", "mcp__rea__list_procedures",
        }.isdisjoint(names))
        self.assertIn("mcp__rea__inspect_managed_artifact", names)

        detail = scope_rea_tools_for_round(
            candidates, "Analysiere diese DLL", observed_tools=(
                "mcp__rea__open_binary", "mcp__rea__list_procedures",
            ),
        )
        detail_names = {schema["function"]["name"] for schema in detail}
        self.assertIn("mcp__rea__procedure_pseudo_code", detail_names)
        self.assertIn("mcp__rea__batch_decompile", detail_names)
        self.assertTrue({
            "mcp__rea__procedure_assembly", "mcp__rea__procedure_callers",
            "mcp__rea__trace_call_path",
        }.isdisjoint(detail_names))

        before_open = scope_rea_tools_for_round(
            candidates, "Analysiere diese DLL", observed_tools=(
                "mcp__rea__list_documents", "mcp__rea__list_procedures",
            ),
        )
        before_open_names = {schema["function"]["name"] for schema in before_open}
        self.assertIn("mcp__rea__open_binary", before_open_names)
        self.assertNotIn("mcp__rea__list_procedures", before_open_names)

    def test_rea_native_inventory_exposes_document_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            rea = FakeSession(tools=[
                {"name": "list_documents", "inputSchema": {"type": "object"}},
            ])
            with patch("mcp_client._HttpSession", return_value=rea):
                schemas = MCPManager().schemas_for_task(root, "Analysiere diese DLL")

        self.assertIn(
            "mcp__rea__list_documents",
            [schema["function"]["name"] for schema in schemas],
        )

    def test_rea_inventory_rejects_evidence_id_as_provider_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            session = FakeSession()
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=session):
                ok, result = manager.call(
                    root, "mcp__rea__list_procedures", {
                        "document": "ev_" + "a" * 64, "detail": "summary",
                    },
                )

        self.assertFalse(ok)
        self.assertIn("Evidence-ID", result)
        self.assertIn("list_documents", result)
        self.assertEqual(session.calls, [])

    def test_rea_route_recognizes_bare_dll_and_dotnet_mentions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            fake = FakeSession(tools=[
                {"name": "inspect_managed_artifact", "inputSchema": {"type": "object"}},
                {"name": "inspect_managed_members", "inputSchema": {"type": "object"}},
            ])
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=fake):
                schemas = manager.schemas_for_task(root, "Inspect this .NET DLL")
            names = [schema["function"]["name"] for schema in schemas]
            self.assertIn("mcp__rea__inspect_managed_artifact", names)
            self.assertIn("mcp__rea__inspect_managed_members", names)

    def test_pe_task_does_not_offer_elf_only_binary_layout_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            session = FakeSession(tools=[
                {"name": name, "inputSchema": {"type": "object"}}
                for name in ("open_binary", "inspect_binary_layout", "inspect_pe_imports")
            ])
            with patch("mcp_client._HttpSession", return_value=session):
                schemas = MCPManager().schemas_for_task(
                    root, r"Analysiere E:\\samples\\sample.dll",
                )
        names = {schema["function"]["name"] for schema in schemas}
        self.assertIn("mcp__rea__inspect_pe_imports", names)
        self.assertNotIn("mcp__rea__inspect_binary_layout", names)

    def test_rea_server_instructions_are_retained_after_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            session = FakeSession(tools=[])
            session.instructions = "Use retained Evidence and page large results."
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=session):
                manager.schemas_for(root)
                instructions = manager.instructions_for(root, "rea")
            self.assertEqual(instructions, {"rea": session.instructions})

    def test_rea_discovery_reports_missing_runtime_instead_of_silent_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = MCPManager()
            schemas = manager.schemas_for_task(root, "Analysiere diese DLL")
            self.assertEqual(schemas, [])
            diagnostic = manager.rea_discovery_diagnostic(root, "Analysiere diese DLL")
            self.assertIn("REA-MCP", diagnostic)
            self.assertIn("nicht konfiguriert", diagnostic)

    def test_rea_discovery_diagnostic_is_empty_when_static_tools_are_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"rea": {
                "transport": "http", "url": "http://rea/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            session = FakeSession(tools=[
                {"name": "open_binary", "inputSchema": {"type": "object"}},
            ])
            with patch("mcp_client._HttpSession", return_value=session):
                schemas = manager.schemas_for_task(root, "Analysiere diese DLL")
            self.assertIn("mcp__rea__open_binary", [s["function"]["name"] for s in schemas])
            self.assertEqual(
                manager.rea_discovery_diagnostic(root, "Analysiere diese DLL"), "",
            )

    def test_connection_error_is_cleared_after_rediscovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"x": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            session = FlakySession([
                {"name": "search", "inputSchema": {"type": "object", "properties": {}}},
            ])
            with patch("mcp_client._HttpSession", return_value=session):
                first = manager.status(root)
                self.assertIn("Verbindung weg", first["servers"]["x"]["error"])
                second = manager.status(root)
            self.assertEqual(second["servers"]["x"]["error"], "")
            self.assertEqual(second["tool_count"], 1)

    def test_readonly_classification_is_scoped_to_server_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"srv": {
                "transport": "http", "url": "http://a/mcp", "approval": "auto",
                "read_only": True,
            }})
            manager = MCPManager()
            tools = [
                {"name": "search", "inputSchema": {"type": "object", "properties": {}}},
            ]
            with patch("mcp_client._HttpSession", return_value=FakeSession(tools=tools)):
                manager.schemas_for(root)

            # Konfiguration wechselt; ohne neue Discovery darf die alte
            # Read-only-Klassifikation nicht weiter gelten.
            _write_config(root, {"srv": {
                "transport": "http", "url": "http://b/mcp", "approval": "auto",
                "read_only": True,
            }})
            with patch("mcp_client._HttpSession", return_value=FakeSession(tools=tools)):
                ok, text = manager.call(root, "mcp__srv__search", {})
            self.assertFalse(ok)
            self.assertIn("nicht als lesend bekannt", text)

    def test_camel_case_mutating_tool_is_blocked_on_readonly_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"srv": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
                "read_only": True,
            }})
            manager = MCPManager()
            fake = FakeSession([
                {"name": "deleteFile", "inputSchema": {"type": "object", "properties": {}}},
            ])
            with patch("mcp_client._HttpSession", return_value=fake):
                manager.schemas_for(root)
                ok, text = manager.call(root, "mcp__srv__deleteFile", {})
            self.assertFalse(ok)
            self.assertIn("mutierend", text)

    def test_status_detects_error_again_after_cache_hit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"x": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            session = FlakySession([
                {"name": "search", "inputSchema": {"type": "object", "properties": {}}},
            ])
            with patch("mcp_client._HttpSession", return_value=session):
                self.assertIn("Verbindung weg", manager.status(root)["servers"]["x"]["error"])
                self.assertEqual(manager.status(root)["servers"]["x"]["error"], "")
                # Server faellt erneut aus, Cache ist aber noch frisch.
                session.calls = 0
                self.assertIn("Verbindung weg", manager.status(root)["servers"]["x"]["error"])

    def test_error_does_not_leak_between_projects_with_identical_config(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            root_a, root_b = Path(a), Path(b)
            cfg = {"srv": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
            }}
            _write_config(root_a, cfg)
            _write_config(root_b, cfg)
            sessions = [FakeSession(result="OK"), AlwaysFailSession()]

            def make(_name, _cfg):
                return sessions.pop(0)

            manager = MCPManager()
            with patch("mcp_client._HttpSession", side_effect=make):
                manager.schemas_for(root_b)
                manager.schemas_for(root_a)
                status_b = manager.status(root_b)
                status_a = manager.status(root_a)
            self.assertEqual(status_b["servers"]["srv"]["error"], "")
            self.assertIn("Verbindung weg", status_a["servers"]["srv"]["error"])

    def test_readonly_check_ignores_the_server_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"run-tools": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
                "read_only": True,
            }})
            manager = MCPManager()
            fake = FakeSession(result="OK", tools=[
                {"name": "search", "inputSchema": {"type": "object", "properties": {}}},
            ])
            with patch("mcp_client._HttpSession", return_value=fake):
                manager.schemas_for(root)
                ok, text = manager.call(root, "mcp__run-tools__search", {})
            self.assertTrue(ok, text)
            self.assertIn("OK", text)
    def test_tool_names_are_namespaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"forum": {"transport": "http", "url": "http://x/mcp"}})
            manager = MCPManager()
            fake = FakeSession([{
                "name": "search_forum",
                "description": "Foren durchsuchen",
                "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
            }])
            with patch("mcp_client._HttpSession", return_value=fake):
                schemas = manager.schemas_for(root)
            self.assertEqual(len(schemas), 1)
            self.assertEqual(
                schemas[0]["function"]["name"], "mcp__forum__search_forum"
            )
            self.assertIn("[MCP:forum]", schemas[0]["function"]["description"])

    def test_stdio_rejects_shell_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"evil": {
                "transport": "stdio", "command": "python x.py && calc.exe",
            }})
            manager = MCPManager()
            with self.assertRaises(McpError):
                manager._session("evil", manager.config(root)["evil"], root)


class ApprovalTests(unittest.TestCase):
    def test_prompt_mode_blocks_until_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"forum": {
                "transport": "http", "url": "http://x/mcp", "approval": "prompt",
            }})
            manager = MCPManager()
            fake = FakeSession(result="Treffer")
            with patch("mcp_client._HttpSession", return_value=fake):
                ok, text = manager.call(root, "mcp__forum__search", {"q": "x"})
                self.assertFalse(ok)
                self.assertIn("Freigabe", text)
                self.assertTrue(manager.approve("mcp__forum__search", root))
                ok, text = manager.call(root, "mcp__forum__search", {"q": "x"})
                self.assertTrue(ok)
                self.assertIn("Treffer", text)
                self.assertEqual(fake.calls, [("search", {"q": "x"})])

    def test_auto_mode_allows_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"forum": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
            }})
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=FakeSession(result="OK")):
                ok, _ = manager.call(root, "mcp__forum__ping", {})
                self.assertTrue(ok)

    def test_approval_is_scoped_to_server_configuration(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            root_a, root_b = Path(a), Path(b)
            _write_config(root_a, {"forum": {
                "transport": "http", "url": "http://forum-a/mcp", "approval": "prompt",
            }})
            _write_config(root_b, {"forum": {
                "transport": "http", "url": "http://forum-b/mcp", "approval": "prompt",
            }})
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=FakeSession(result="OK")):
                self.assertTrue(manager.approve("mcp__forum__search", root_a))
                ok, _ = manager.call(root_a, "mcp__forum__search", {})
                self.assertTrue(ok)
                ok, text = manager.call(root_b, "mcp__forum__search", {})
                self.assertFalse(ok)
                self.assertIn("Freigabe", text)

    def test_read_only_blocks_mutating_tool_but_allows_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"docs": {
                "transport": "http", "url": "http://x/mcp", "approval": "auto",
                "read_only": True,
            }})
            manager = MCPManager()
            fake = FakeSession([
                {"name": "write_file", "inputSchema": {"type": "object", "properties": {}}},
                {"name": "search", "inputSchema": {"type": "object", "properties": {}},
                 "annotations": {"readOnlyHint": True}},
            ])
            with patch("mcp_client._HttpSession", return_value=fake):
                manager.schemas_for(root)
                ok, text = manager.call(root, "mcp__docs__write_file", {})
                self.assertFalse(ok)
                self.assertIn("read_only", text)
                ok, _ = manager.call(root, "mcp__docs__search", {})
                self.assertTrue(ok)
                self.assertEqual(fake.calls, [("search", {})])

    def test_invalid_name_rejected(self):
        manager = MCPManager()
        self.assertFalse(manager.approve("read_file", Path.cwd()))
        self.assertFalse(manager.approve("mcp__forum__search"))
        ok, _ = manager.call(Path.cwd(), "read_file", {})
        self.assertFalse(ok)

    def test_unknown_server_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = MCPManager()
            ok, text = manager.call(Path(tmp), "mcp__ghost__tool", {})
            self.assertFalse(ok)
            self.assertIn("nicht konfiguriert", text)

    def test_status_reports_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_config(root, {"forum": {
                "transport": "http", "url": "http://x/mcp", "approval": "prompt",
            }})
            manager = MCPManager()
            with patch("mcp_client._HttpSession", return_value=FakeSession()):
                status = manager.status(root)
            self.assertEqual(status["servers"]["forum"]["transport"], "http")
            self.assertEqual(status["servers"]["forum"]["approval"], "prompt")


if __name__ == "__main__":
    unittest.main()
