import json
import tempfile
from pathlib import Path

from tools import Workspace, run_tool


def test_cross_language_analysis_links_http_routes_and_electron_ipc():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "service.py").write_text(
            "@app.post('/api/echo')\n"
            "def echo(payload): return payload\n",
            encoding="utf-8",
        )
        (root / "renderer.js").write_text(
            "fetch(API + '/api/echo', { method: 'POST' });\n",
            encoding="utf-8",
        )
        (root / "main.js").write_text(
            "ipcMain.handle('dialog:open', async () => true);\n",
            encoding="utf-8",
        )
        (root / "preload.js").write_text(
            "ipcRenderer.invoke('dialog:open');\n",
            encoding="utf-8",
        )

        ok, raw = run_tool(Workspace(temp), "cross_language_analysis", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["scan_complete"]
    assert result["transport_counts"]["http"] == 1
    assert result["status_counts"]["matched"] >= 2
    assert result["matched_boundary_candidate_count"] >= 2
    edges = result["boundaries"]
    http = next(edge for edge in edges if edge["transport"] == "http")
    assert http["status"] == "matched"
    assert http["caller"]["path"] == "/api/echo"
    assert http["caller"]["method"] == "POST"
    assert http["provider"]["handler"] == "echo"
    ipc = next(edge for edge in edges if edge["transport"] == "electron_ipc")
    assert ipc["status"] == "matched"
    assert ipc["channel"] == "dialog:open"
    assert ipc["caller"]["role"] == "renderer_or_preload"
    assert ipc["provider"]["role"] == "main"


def test_cross_language_analysis_traces_literal_http_wrapper_arguments_and_dynamic_path_segments():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "service.py").write_text(
            "@app.post('/api/projects/{project_id}/messages')\n"
            "def create_message(project_id): return project_id\n",
            encoding="utf-8",
        )
        (root / "renderer.js").write_text(
            "async function api(path, opts = {}) { return fetch(API + path, opts); }\n"
            "await api(`/api/projects/${projectId}/messages`, { method: 'POST' });\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "cross_language_analysis", {})

    assert ok, raw
    result = json.loads(raw)
    edge = next(item for item in result["boundaries"] if item["transport"] == "http")
    assert edge["status"] == "matched_candidate"
    assert edge["caller"]["path_is_dynamic"]
    assert edge["provider"]["handler"] == "create_message"


def test_cross_language_analysis_lists_native_boundaries_and_unanalyzed_languages():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "native.py").write_text(
            "import ctypes\nlib = ctypes.CDLL('plugins/native.dll')\n"
            "handle = ctypes.windll.kernel32.GetCurrentProcess()\n",
            encoding="utf-8",
        )
        (root / "native.cs").write_text(
            "// [DllImport(\"fake.dll\")]\n"
            "[DllImport(\"bridge.dll\")] static extern int CallNative();\n",
            encoding="utf-8",
        )
        (root / "service.go").write_text("package service\n", encoding="utf-8")
        (root / "grpc_client.py").write_text(
            "import grpc\nchannel = grpc.insecure_channel('127.0.0.1:50051')\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "cross_language_analysis", {})

    assert ok, raw
    result = json.loads(raw)
    ffi = [edge for edge in result["boundaries"] if edge["transport"] == "ffi"]
    assert {edge["target"] for edge in ffi} == {"plugins/native.dll", "bridge.dll", "kernel32.dll"}
    assert result["unanalyzed_language_files"] == 1
    assert result["unanalyzed_language_samples"] == ["service.go"]
    grpc = next(edge for edge in result["boundaries"] if edge["transport"] == "grpc")
    assert grpc["target"] == "127.0.0.1:50051"
    assert grpc["status"] == "external_target_candidate"


def test_cross_language_analysis_reports_dynamic_calls_and_ffi_without_overclaiming():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "client.js").write_text("fetch(buildEndpoint());\n", encoding="utf-8")
        (root / "native.py").write_text(
            "import ctypes\nlib = ctypes.CDLL('plugins/native.dll')\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "cross_language_analysis", {})

    assert ok, raw
    result = json.loads(raw)
    dynamic = next(edge for edge in result["boundaries"] if edge["transport"] == "http")
    assert dynamic["status"] == "dynamic_target"
    ffi = next(edge for edge in result["boundaries"] if edge["transport"] == "ffi")
    assert ffi["status"] == "external_target_candidate"
    assert ffi["target"] == "plugins/native.dll"
    assert result["coverage_complete"] is False


def test_cross_language_analysis_paginates_and_rejects_stale_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        client = root / "client.js"
        client.write_text(
            "// fetch('/comment-only')\n"
            "const ignored = \"fetch('/inside-string')\";\n"
            "fetch('/one');\nfetch('/two');\n",
            encoding="utf-8",
        )
        workspace = Workspace(temp)
        ok, raw = run_tool(workspace, "cross_language_analysis", {"limit": 1})
        assert ok, raw
        first = json.loads(raw)
        assert first["more"]
        ok, raw = run_tool(workspace, "cross_language_analysis", {
            "offset": first["next_offset"], "limit": 1,
            "snapshot": first["cross_language_snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)
        assert second["cross_language_snapshot"] == first["cross_language_snapshot"]
        assert second["boundaries"][0]["caller"]["path"] == "/two"

        client.write_text("fetch('/changed');\n", encoding="utf-8")
        ok, error = run_tool(workspace, "cross_language_analysis", {
            "offset": first["next_offset"], "snapshot": first["cross_language_snapshot"],
        })
        assert not ok
        assert "snapshot_changed" in error


def test_cross_language_analysis_excludes_vendor_and_runtime_trees():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "service.py").write_text(
            "@app.get('/real')\ndef real(): return 1\n", encoding="utf-8",
        )
        (root / "client.js").write_text("fetch('/real');\n", encoding="utf-8")
        for folder in ("node_modules/pkg", ".infliction/generated", "dist/assets"):
            nested = root / folder
            nested.mkdir(parents=True)
            (nested / "fake.js").write_text("fetch('/fake');\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(temp), "cross_language_analysis", {})

    assert ok, raw
    result = json.loads(raw)
    assert result["scan_complete"]
    assert result["candidate_files"] == 2
    assert result["total_count_observed"] == 1
    assert next(iter(result["boundaries"]))["status"] == "matched"
    assert {"node_modules", ".infliction", "dist"} <= {
        Path(path).name for path in result["excluded_directories"]
    }


def test_cross_language_analysis_respects_default_http_route_method():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "service.py").write_text(
            "@app.route('/read-only-by-default')\n"
            "def default_route(): return 'ok'\n",
            encoding="utf-8",
        )
        (root / "client.js").write_text(
            "fetch('/read-only-by-default');\n"
            "fetch('/read-only-by-default', {method: 'POST'});\n",
            encoding="utf-8",
        )
        ok, raw = run_tool(Workspace(temp), "cross_language_analysis", {})

    assert ok, raw
    result = json.loads(raw)
    calls = [edge for edge in result["boundaries"] if edge["transport"] == "http"]
    assert len(calls) == 2
    assert next(edge for edge in calls if edge["caller"]["method"] == "GET")["status"] == "matched"
    assert next(edge for edge in calls if edge["caller"]["method"] == "POST")["status"] == "unmatched_provider"
