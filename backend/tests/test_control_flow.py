import json
import tempfile
from pathlib import Path

from agent import Agent
from tools import READONLY_PARALLEL_TOOLS, TOOL_REGISTRY, Workspace, run_tool


def _graph(root: Path, **args):
    ok, raw = run_tool(Workspace(str(root)), "control_flow_graph", args)
    assert ok, raw
    return json.loads(raw)


def test_cfg_models_if_branches_and_function_exits():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def choose(flag):\n"
            "    if flag:\n"
            "        return 1\n"
            "    return 2\n",
            encoding="utf-8",
        )
        graph = _graph(root, path="sample.py", function="sample.choose")

    branch = next(node for node in graph["nodes"] if node["node_type"] == "if")
    outgoing = {edge["kind"]: edge for edge in graph["edges"] if edge["from"] == branch["id"]}
    assert {"true", "false"} <= outgoing.keys()
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert nodes[outgoing["true"]["to"]]["node_type"] == "return"
    assert nodes[outgoing["false"]["to"]]["node_type"] == "return"
    returns = [node for node in graph["nodes"] if node["node_type"] == "return"]
    exits = [node for node in graph["nodes"] if node["node_type"] == "normal_exit"]
    assert len(returns) == 2
    assert len(exits) == 1
    assert all(any(edge["from"] == node["id"] and edge["to"] == exits[0]["id"]
                   and edge["kind"] == "return" for edge in graph["edges"]) for node in returns)
    assert graph["analysis_mode"] == "static_no_execution"
    assert graph["scan_complete"]


def test_cfg_models_loop_back_continue_break_and_loop_else():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def scan(items):\n"
            "    for item in items:\n"
            "        print('visit')\n"
            "        if item < 0:\n"
            "            break\n"
            "        if item == 0:\n"
            "            continue\n"
            "    else:\n"
            "        print('exhausted')\n"
            "    return item\n",
            encoding="utf-8",
        )
        graph = _graph(root, path="sample.py", function="sample.scan")

    nodes = {node["id"]: node for node in graph["nodes"]}
    loop = next(node for node in graph["nodes"] if node["node_type"] == "for")
    loop_edges = [edge for edge in graph["edges"] if edge["from"] == loop["id"]]
    assert {"iterate", "exhausted"} <= {edge["kind"] for edge in loop_edges}
    continues = [node for node in graph["nodes"] if node["node_type"] == "continue"]
    breaks = [node for node in graph["nodes"] if node["node_type"] == "break"]
    assert len(continues) == len(breaks) == 1
    continue_edge = next(edge for edge in graph["edges"] if edge["from"] == continues[0]["id"])
    assert continue_edge["kind"] == "continue"
    assert continue_edge["to"] == loop["id"]
    break_edge = next(edge for edge in graph["edges"] if edge["from"] == breaks[0]["id"])
    assert break_edge["kind"] == "break"
    assert nodes[break_edge["to"]]["node_type"] == "return"
    visit = next(node for node in graph["nodes"] if node["lineno"] == 3)
    visit_edge = next(edge for edge in graph["edges"] if edge["from"] == visit["id"])
    assert visit_edge["kind"] == "normal"
    assert nodes[visit_edge["to"]]["lineno"] == 4
    exhausted_target = nodes[next(edge for edge in loop_edges if edge["kind"] == "exhausted")["to"]]
    assert exhausted_target["node_type"] == "statement"
    assert exhausted_target["lineno"] == 9


def test_cfg_keeps_nested_function_bodies_in_separate_scopes():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def outer():\n"
            "    def inner():\n"
            "        return 'inner-body'\n"
            "    return inner()\n",
            encoding="utf-8",
        )
        graph = _graph(root, path="sample.py")

    nested_return = next(node for node in graph["nodes"]
                         if node["node_type"] == "return" and node["lineno"] == 3)
    assert nested_return["scope"] == "sample.outer.inner"
    parent_scope_nodes = [node for node in graph["nodes"] if node["scope"] == "sample.outer"]
    assert not any(node["lineno"] == 3 for node in parent_scope_nodes)
    assert any(node["lineno"] == 2 and node["scope"] == "sample.outer"
               for node in parent_scope_nodes)


def test_cfg_models_while_else_and_nested_loop_targets():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def process(active, items):\n"
            "    while active:\n"
            "        for item in items:\n"
            "            if item:\n"
            "                continue\n"
            "        active = update(active)\n"
            "    else:\n"
            "        return 'finished'\n"
            "    return 'stopped'\n",
            encoding="utf-8",
        )
        graph = _graph(root, path="sample.py", function="sample.process")

    nodes = {node["id"]: node for node in graph["nodes"]}
    while_node = next(node for node in graph["nodes"] if node["node_type"] == "while")
    for_node = next(node for node in graph["nodes"] if node["node_type"] == "for")
    continue_node = next(node for node in graph["nodes"] if node["node_type"] == "continue")
    continue_edge = next(edge for edge in graph["edges"] if edge["from"] == continue_node["id"])
    assert continue_edge["to"] == for_node["id"]
    while_edges = [edge for edge in graph["edges"] if edge["from"] == while_node["id"]]
    assert {"true", "false"} <= {edge["kind"] for edge in while_edges}
    else_return = nodes[next(edge for edge in while_edges if edge["kind"] == "false")["to"]]
    assert else_return["node_type"] == "return"
    assert else_return["lineno"] == 8
    inner_loop_follow = nodes[next(edge for edge in graph["edges"]
                                   if edge["from"] == for_node["id"]
                                   and edge["kind"] == "exhausted")["to"]]
    assert inner_loop_follow["lineno"] == 6


def test_cfg_reports_unsupported_exception_routing_as_incomplete():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def read():\n"
            "    try:\n"
            "        return load()\n"
            "    finally:\n"
            "        close()\n",
            encoding="utf-8",
        )
        graph = _graph(root, path="sample.py", function="sample.read")

    assert not graph["coverage_complete"]
    assert any(item["construct"] == "Try" and item["lineno"] == 2
               for item in graph["unsupported_constructs"])
    assert any(node["node_type"] == "opaque" and node["lineno"] == 2
               for node in graph["nodes"])


def test_cfg_pages_nodes_and_edges_and_rejects_stale_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "sample.py"
        source.write_text(
            "def run(flag):\n"
            "    if flag:\n"
            "        return 1\n"
            "    return 2\n",
            encoding="utf-8",
        )
        workspace = Workspace(str(root))
        ok, raw = run_tool(workspace, "control_flow_graph", {
            "path": "sample.py", "function": "sample.run", "node_limit": 2, "edge_limit": 1,
        })
        assert ok, raw
        first = json.loads(raw)
        all_nodes = list(first["nodes"])
        all_edges = list(first["edges"])
        node_offset = first["next_node_offset"]
        edge_offset = first["next_edge_offset"]
        while first["nodes_more"] or first["edges_more"]:
            ok, raw = run_tool(workspace, "control_flow_graph", {
                "path": "sample.py", "function": "sample.run",
                "node_limit": 2, "edge_limit": 1,
                "node_offset": node_offset, "edge_offset": edge_offset,
                "snapshot": first["snapshot"],
            })
            assert ok, raw
            first = json.loads(raw)
            all_nodes.extend(first["nodes"])
            all_edges.extend(first["edges"])
            node_offset = first["next_node_offset"]
            edge_offset = first["next_edge_offset"]
        assert len({node["id"] for node in all_nodes}) == len(all_nodes)
        assert len({edge["id"] for edge in all_edges}) == len(all_edges)

        source.write_text("def run(flag):\n    return 3\n", encoding="utf-8")
        ok, raw = run_tool(workspace, "control_flow_graph", {
            "path": "sample.py", "function": "sample.run", "node_offset": 2,
            "snapshot": json.loads(raw)["snapshot"],
        })

    assert not ok
    assert "snapshot_changed" in raw


def test_cfg_paginates_all_scopes_without_repeating_them():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def first():\n    return 1\n\n"
            "def second():\n    return 2\n",
            encoding="utf-8",
        )
        workspace = Workspace(str(root))
        offset = 0
        names = []
        snapshot = None
        more = True
        while more:
            ok, raw = run_tool(workspace, "control_flow_graph", {
                "path": "sample.py", "scope_offset": offset, "scope_limit": 1,
                "node_limit": 20, "edge_limit": 30, "snapshot": snapshot or "",
            })
            assert ok, raw
            page = json.loads(raw)
            names.extend(page["scopes"])
            snapshot = page["snapshot"]
            offset = page["next_scope_offset"]
            more = page["scopes_more"]
            assert page["coverage_complete"] is (not more)

    assert page["scope_total"] == 3
    assert len(names) == 3
    assert len(set(names)) == 3
    assert {"sample.first", "sample.second"} <= set(names)


def test_cfg_final_scope_page_keeps_coverage_incomplete_for_earlier_unsupported_scope():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def first():\n"
            "    try:\n"
            "        return 1\n"
            "    finally:\n"
            "        pass\n\n"
            "def second():\n"
            "    return 2\n",
            encoding="utf-8",
        )
        workspace = Workspace(str(root))
        offset = 0
        snapshot = None
        more = True
        saw_unsupported = False
        while more:
            ok, raw = run_tool(workspace, "control_flow_graph", {
                "path": "sample.py", "scope_offset": offset, "scope_limit": 1,
                "node_limit": 20, "edge_limit": 30, "snapshot": snapshot or "",
            })
            assert ok, raw
            page = json.loads(raw)
            saw_unsupported = saw_unsupported or page["unsupported_constructs_total"] > 0
            snapshot = page["snapshot"]
            offset = page["next_scope_offset"]
            more = page["scopes_more"]

        assert saw_unsupported
        assert page["coverage_complete"] is False


def test_cfg_paginates_unsupported_construct_evidence():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def inspect(left, right):\n"
            "    if left and right:\n"
            "        pass\n"
            "    try:\n"
            "        pass\n"
            "    finally:\n"
            "        pass\n",
            encoding="utf-8",
        )
        workspace = Workspace(str(root))
        ok, raw = run_tool(workspace, "control_flow_graph", {
            "path": "sample.py", "function": "sample.inspect", "unsupported_limit": 1,
        })
        assert ok, raw
        first = json.loads(raw)
        assert first["unsupported_constructs_more"]
        ok, raw = run_tool(workspace, "control_flow_graph", {
            "path": "sample.py", "function": "sample.inspect", "unsupported_limit": 1,
            "unsupported_offset": first["next_unsupported_offset"], "snapshot": first["snapshot"],
        })
        assert ok, raw
        second = json.loads(raw)

    constructs = {first["unsupported_constructs"][0]["construct"],
                  second["unsupported_constructs"][0]["construct"]}
    assert constructs == {"BoolOp", "Try"}
    assert first["unsupported_constructs_total"] == 2
    assert second["unsupported_constructs_more"] is False


def test_cfg_never_imports_or_executes_analyzed_source():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        marker = root / "executed.txt"
        (root / "sample.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed')\n"
            "def run():\n"
            "    return 1\n",
            encoding="utf-8",
        )
        graph = _graph(root, path="sample.py")

    assert graph["analysis_mode"] == "static_no_execution"
    assert not marker.exists()


def test_cfg_marks_empty_python_scope_as_not_covered():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "readme.md").write_text("no Python source here", encoding="utf-8")
        graph = _graph(root)

    assert graph["files_scanned"] == 0
    assert graph["coverage_complete"] is False
    assert any("keine auswertbaren Python-Dateien" in warning
               for warning in graph["coverage_warnings"])


def test_control_flow_snapshot_scan_matches_full_scan_without_reparsing():
    from project_intelligence import _call_graph_scan

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        workspace = Workspace(str(root))
        full = _call_graph_scan(workspace, root, 10, False, False)
        fast = _call_graph_scan(workspace, root, 10, False, False, parse_sources=False)

    assert full["snapshot"] == fast["snapshot"]
    assert full["ast_by_module"]
    assert not fast["ast_by_module"]


def test_cfg_is_registered_read_only_and_selected_for_cfg_requests():
    from analysis_policy import READONLY_ANALYSIS_TOOLS

    registry = TOOL_REGISTRY.get("control_flow_graph")
    assert registry is not None
    assert "read_only" in registry.capabilities
    assert "control_flow_graph" in READONLY_ANALYSIS_TOOLS
    assert "control_flow_graph" in READONLY_PARALLEL_TOOLS
    offered = {
        item["function"]["name"]
        for item in Agent(None, None, "test", reflections=False)._tools_for_task(
            "Erstelle einen Python Control Flow Graph mit Verzweigungen und Schleifen"
        )
    }
    assert "control_flow_graph" in offered
