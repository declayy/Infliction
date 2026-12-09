import json
import tempfile
from pathlib import Path

from tools import Workspace, run_tool


def _flow(root: Path, scope: str, **args):
    ok, raw = run_tool(Workspace(str(root)), "data_flow_analysis", {
        "path": "sample.py", "scope": scope, **args,
    })
    assert ok, raw
    return json.loads(raw)


def test_data_flow_tracks_parameter_copy_chain_with_source_evidence():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def build(source):\n"
            "    first = source\n"
            "    second = first\n"
            "    output = second\n"
            "    return output\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.build")

    nodes = {node["id"]: node for node in graph["nodes"]}
    assert any(node["name"] == "source" and node["definition_kind"] == "parameter"
               for node in graph["nodes"] if node["kind"] == "definition")
    for source_name, target_name in (("source", "first"), ("first", "second"),
                                     ("second", "output")):
        source = next(node for node in graph["nodes"] if node["kind"] == "definition"
                      and node["name"] == source_name)
        target = next(node for node in graph["nodes"] if node["kind"] == "definition"
                      and node["name"] == target_name)
        assert any(edge["source"] == source["id"] and edge["target"] == target["id"]
                   and edge["kind"] == "value_copy" for edge in graph["edges"])
        assert source["path"] == "sample.py"
        assert source["line"] is not None
    assert graph["coverage_complete"]
    assert set(nodes) == {node["id"] for node in graph["nodes"]}


def test_data_flow_branch_join_keeps_each_possible_reaching_definition():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def choose(flag):\n"
            "    if flag:\n"
            "        value = 'yes'\n"
            "    else:\n"
            "        value = 'no'\n"
            "    result = value\n"
            "    return result\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.choose")

    value_use = next(node for node in graph["nodes"] if node["kind"] == "use"
                      and node["name"] == "value" and node["line"] == 6)
    reaching = [edge for edge in graph["edges"] if edge["kind"] == "reaches_use"
                and edge["target"] == value_use["id"]]
    assert len(reaching) == 2
    nodes_by_id = {node["id"]: node for node in graph["nodes"]}
    assert {nodes_by_id[edge["source"]]["line"] for edge in reaching} == {3, 5}
    assert value_use["may_be_unbound"] is False


def test_data_flow_reassignment_kills_previous_definition():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def replace():\n"
            "    value = 1\n"
            "    value = 2\n"
            "    return value\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.replace")

    use = next(node for node in graph["nodes"] if node["kind"] == "use"
               and node["name"] == "value" and node["line"] == 4)
    reaching = [edge for edge in graph["edges"] if edge["kind"] == "reaches_use"
                and edge["target"] == use["id"]]
    nodes_by_id = {node["id"]: node for node in graph["nodes"]}
    assert [nodes_by_id[edge["source"]]["line"] for edge in reaching] == [3]


def test_data_flow_must_analysis_keeps_pre_loop_definition_definite():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def loop(condition):\n"
            "    value = 0\n"
            "    while condition:\n"
            "        pass\n"
            "    return value\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.loop")

    value_use = next(node for node in graph["nodes"] if node["kind"] == "use"
                     and node["name"] == "value" and node["line"] == 5)
    assert value_use["may_be_unbound"] is False


def test_data_flow_join_without_else_reports_possible_unbound_name():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def conditional(flag):\n"
            "    if flag:\n"
            "        value = 1\n"
            "    return value\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.conditional")

    use = next(node for node in graph["nodes"] if node["kind"] == "use"
               and node["name"] == "value" and node["line"] == 4)
    assert use["may_be_unbound"] is True
    assert any(edge["kind"] == "reaches_use" and edge["target"] == use["id"]
               for edge in graph["edges"])


def test_data_flow_paginates_unresolved_uses_with_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def unresolved():\n"
            "    return first_missing + second_missing\n",
            encoding="utf-8",
        )
        first = _flow(root, "sample.unresolved", unresolved_limit=1)
        second = _flow(root, "sample.unresolved", unresolved_limit=1,
                       unresolved_offset=first["next_unresolved_offset"],
                       snapshot=first["snapshot"])

    assert first["unresolved_uses_total"] == 2
    assert len(first["unresolved_uses"]) == 1
    assert first["unresolved_uses_more"] is True
    assert second["unresolved_offset"] == 1
    assert len(second["unresolved_uses"]) == 1
    assert second["unresolved_uses_more"] is False
    assert second["unresolved_uses"][0]["use_id"] in {
        node["id"] for node in second["nodes"] + first["nodes"]
    }


def test_data_flow_coverage_waits_for_each_independent_page_cursor():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def chain(source):\n"
            "    first = source\n"
            "    second = first\n"
            "    return second\n",
            encoding="utf-8",
        )
        page = _flow(root, "sample.chain", node_limit=1, edge_limit=1,
                     unsupported_limit=1, unresolved_limit=1)
        assert page["coverage_complete"] is False
        calls = 0
        while any(page[key] for key in (
            "nodes_more", "edges_more", "unsupported_constructs_more", "unresolved_uses_more",
        )):
            page = _flow(
                root, "sample.chain", node_limit=1, edge_limit=1,
                unsupported_limit=1, unresolved_limit=1, snapshot=page["snapshot"],
                node_offset=page["next_node_offset"],
                edge_offset=page["next_edge_offset"],
                unsupported_offset=page["next_unsupported_offset"],
                unresolved_offset=page["next_unresolved_offset"],
            )
            calls += 1
            assert calls < 20

    assert page["coverage_complete"] is True


def test_data_flow_rejects_stale_unresolved_page_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "sample.py"
        source.write_text("def unresolved():\n    return missing\n", encoding="utf-8")
        first = _flow(root, "sample.unresolved")
        source.write_text("def unresolved():\n    return another_missing\n", encoding="utf-8")
        ok, raw = run_tool(Workspace(str(root)), "data_flow_analysis", {
            "path": "sample.py", "scope": "sample.unresolved",
            "snapshot": first["snapshot"], "unresolved_offset": 1,
        })

    assert not ok
    assert json.loads(raw)["error"] == "snapshot_changed"


def test_data_flow_graph_and_worklist_caps_mark_coverage_incomplete(monkeypatch):
    import data_flow

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def chain(source):\n"
            "    first = source\n"
            "    second = first\n"
            "    third = second\n"
            "    return third\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(data_flow, "_MAX_FLOW_EDGES", 1)
        edge_limited = _flow(root, "sample.chain")
        assert edge_limited["graph_truncated"] is True
        assert edge_limited["coverage_complete"] is False

        monkeypatch.setattr(data_flow, "_MAX_FLOW_EDGES", 100_000)
        monkeypatch.setattr(data_flow, "_MAX_WORKLIST_STEPS", 1)
        worklist_limited = _flow(root, "sample.chain")

    assert worklist_limited["graph_truncated"] is True
    assert worklist_limited["coverage_complete"] is False


def test_data_flow_for_target_reaches_body_use_only_through_iteration_edge():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def scan(items):\n"
            "    for item in items:\n"
            "        seen = item\n"
            "    return seen\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.scan")

    item_definition = next(node for node in graph["nodes"] if node["kind"] == "definition"
                           and node["name"] == "item")
    item_use = next(node for node in graph["nodes"] if node["kind"] == "use"
                     and node["name"] == "item")
    assert item_definition["definition_kind"] == "loop_target"
    assert any(edge["kind"] == "reaches_use" and edge["source"] == item_definition["id"]
               and edge["target"] == item_use["id"] for edge in graph["edges"])


def test_data_flow_reports_loop_target_after_loop_as_maybe_unbound():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def last(items):\n"
            "    for item in items:\n"
            "        pass\n"
            "    return item\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.last")

    use = next(node for node in graph["nodes"] if node["kind"] == "use"
               and node["name"] == "item" and node["line"] == 4)
    reaching = [edge for edge in graph["edges"] if edge["kind"] == "reaches_use"
                and edge["target"] == use["id"]]
    assert use["may_be_unbound"] is True
    assert len(reaching) == 1


def test_data_flow_loop_target_is_maybe_unbound_after_empty_iteration():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def scan(items):\n"
            "    for item in items:\n"
            "        pass\n"
            "    return item\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.scan")

    use = next(node for node in graph["nodes"] if node["kind"] == "use"
               and node["name"] == "item" and node["line"] == 4)
    assert use["may_be_unbound"] is True
    assert any(edge["kind"] == "reaches_use" and edge["target"] == use["id"]
               for edge in graph["edges"])


def test_data_flow_delete_kills_prior_definition_and_reports_unresolved_use():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def deleted():\n"
            "    value = 1\n"
            "    del value\n"
            "    return value\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.deleted")

    deleted_use = next(node for node in graph["nodes"] if node["kind"] == "use"
                       and node["name"] == "value" and node["line"] == 4)
    assert not any(edge["kind"] == "reaches_use" and edge["target"] == deleted_use["id"]
                   for edge in graph["edges"])
    assert any(item["name"] == "value" and item["line"] == 4
               for item in graph["unresolved_uses"])


def test_data_flow_does_not_merge_nested_callable_scopes():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def outer():\n"
            "    value = 1\n"
            "    def inner():\n"
            "        return value\n"
            "    return 0\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.outer.inner")

    assert not any(node["kind"] == "definition" and node["name"] == "value"
                   for node in graph["nodes"])
    assert any(item["name"] == "value" and item["reason"] == "external_or_unbound"
               for item in graph["unresolved_uses"])
    assert graph["coverage_complete"] is False


def test_data_flow_reports_unsupported_constructs_and_never_executes_source():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        marker = root / "executed.txt"
        (root / "sample.py").write_text(
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed')\n"
            "def inspect(value):\n"
            "    value.field = 1\n"
            "    return value\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.inspect")

    assert not marker.exists()
    assert any(item["construct"] == "AttributeBinding"
               for item in graph["unsupported_constructs"])
    assert graph["coverage_complete"] is False


def test_data_flow_flags_dynamic_scope_mutation_calls():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def dynamic():\n"
            "    globals().update({'value': 1})\n"
            "    return value\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.dynamic")

    assert any(item["construct"] == "DynamicScopeMutation"
               for item in graph["unsupported_constructs"])
    assert graph["coverage_complete"] is False


def test_data_flow_does_not_treat_subscript_index_walrus_as_assignment_target():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "sample.py").write_text(
            "def indexed(container, source):\n"
            "    container[(captured := source)] = 1\n"
            "    return captured\n",
            encoding="utf-8",
        )
        graph = _flow(root, "sample.indexed")

    assert not any(node["kind"] == "definition" and node["name"] == "captured"
                   for node in graph["nodes"])
    assert any(item["name"] == "captured" and item["line"] == 3
               and item["reason"] == "local_without_reaching_definition"
               for item in graph["unresolved_uses"])
    assert graph["coverage_complete"] is False


def test_data_flow_is_registered_read_only_routed_and_documented():
    from analysis_policy import READONLY_ANALYSIS_TOOLS
    from agent import Agent, SYSTEM_PROMPT, _platform_tools_for_task
    from tools import READONLY_PARALLEL_TOOLS, TOOL_REGISTRY, tool_catalog_entries

    registry_entry = TOOL_REGISTRY.get("data_flow_analysis")
    assert registry_entry is not None
    assert "read_only" in registry_entry.capabilities
    assert "data_flow_analysis" in READONLY_ANALYSIS_TOOLS
    assert "data_flow_analysis" in READONLY_PARALLEL_TOOLS
    assert "data_flow_analysis" in _platform_tools_for_task(
        "Verfolge die Def-Use-Kette und den lokalen Variablenfluss in Python"
    )
    offered = {
        item["function"]["name"]
        for item in Agent(None, None, "test")._tools_for_task(
            "Verfolge die Def-Use-Kette und den lokalen Variablenfluss in Python"
        )
    }
    assert "data_flow_analysis" in offered
    assert "data_flow_analysis" in SYSTEM_PROMPT
    assert any(
        item["name"] == "data_flow_analysis" and item["group"] == "projekt"
        for item in tool_catalog_entries()
    )
