from __future__ import annotations

import ast
import hashlib
import json
import threading
from collections import OrderedDict, deque
from typing import Any


_MAX_FLOW_NODES = 50_000
_MAX_FLOW_EDGES = 100_000
_MAX_WORKLIST_STEPS = 1_000_000
_MAX_UNSUPPORTED_DETAILS = 2_000
_CACHE_MAX_ENTRIES = 6
_CACHE_MAX_BYTES = 32_000_000
_CACHE: OrderedDict[tuple[Any, ...], tuple[dict[str, Any], int]] = OrderedDict()
_CACHE_BYTES = 0
_CACHE_LOCK = threading.RLock()


class _AccessCollector(ast.NodeVisitor):
    def __init__(self, root: ast.AST):
        self.root = root
        self.reads: list[ast.Name] = []
        self.deletes: list[ast.Name] = []
        self.unsupported: list[tuple[ast.AST, str]] = []

    def visit(self, node: ast.AST) -> Any:
        if node is not self.root and isinstance(node, ast.stmt):
            return None
        return super().visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.reads.append(node)
        elif isinstance(node.ctx, ast.Del):
            self.deletes.append(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.unsupported.append((node, "AttributeBinding"))
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.unsupported.append((node, "SubscriptBinding"))
        self.generic_visit(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.unsupported.append((node, "NamedExpr"))
        self.visit(node.value)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.unsupported.append((node, "LambdaScope"))

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self.unsupported.append((node, "ListComp"))

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self.unsupported.append((node, "SetComp"))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self.unsupported.append((node, "DictComp"))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self.unsupported.append((node, "GeneratorExp"))

    def visit_Global(self, node: ast.Global) -> None:
        self.unsupported.append((node, "GlobalBinding"))

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.unsupported.append((node, "NonlocalBinding"))

    def visit_Call(self, node: ast.Call) -> None:
        dynamic_scope_access_names = {"eval", "globals", "locals", "vars"}
        dynamic_scope_mutation_names = {"exec", "setattr", "delattr"}
        dynamic_mapping_methods = {"clear", "pop", "popitem", "setdefault", "update",
                                   "__delitem__", "__setitem__"}
        if isinstance(node.func, ast.Name) and node.func.id in dynamic_scope_access_names:
            self.unsupported.append((node, "DynamicScopeAccess"))
        elif isinstance(node.func, ast.Name) and node.func.id in dynamic_scope_mutation_names:
            self.unsupported.append((node, "DynamicScopeMutation"))
        elif (isinstance(node.func, ast.Attribute)
              and node.func.attr in dynamic_mapping_methods
              and isinstance(node.func.value, ast.Call)
              and isinstance(node.func.value.func, ast.Name)
              and node.func.value.func.id in {"globals", "locals", "vars"}):
            self.unsupported.append((node, "DynamicScopeMutation"))
        self.generic_visit(node)


def _stable_id(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:24]


def _iter_scope_statements(statements: list[ast.stmt]):
    unsupported_types = (ast.Try, ast.With, ast.AsyncWith)
    if hasattr(ast, "TryStar"):
        unsupported_types += (ast.TryStar,)
    if hasattr(ast, "Match"):
        unsupported_types += (ast.Match,)
    for statement in statements:
        yield statement
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                + unsupported_types):
            continue
        for child in ast.iter_child_nodes(statement):
            if isinstance(child, ast.stmt):
                yield from _iter_scope_statements([child])


def _target_names(target: ast.AST) -> list[ast.Name]:
    if isinstance(target, ast.Name):
        return [target] if isinstance(target.ctx, ast.Store) else []
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for item in target.elts for name in _target_names(item)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _read_names(expression: ast.AST | None) -> list[ast.Name]:
    if expression is None:
        return []
    collector = _AccessCollector(expression)
    collector.visit(expression)
    return collector.reads


def _cache_get(key: tuple[Any, ...]) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if item is None:
            return None
        _CACHE.move_to_end(key)
        return item[0]


def _cache_put(key: tuple[Any, ...], value: dict[str, Any]) -> None:
    global _CACHE_BYTES
    size = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > _CACHE_MAX_BYTES:
        return
    with _CACHE_LOCK:
        previous = _CACHE.pop(key, None)
        if previous:
            _CACHE_BYTES -= previous[1]
        _CACHE[key] = (value, size)
        _CACHE_BYTES += size
        while len(_CACHE) > _CACHE_MAX_ENTRIES or _CACHE_BYTES > _CACHE_MAX_BYTES:
            _, (_, removed_size) = _CACHE.popitem(last=False)
            _CACHE_BYTES -= removed_size


def _analyze_scope(scope: dict[str, Any]) -> dict[str, Any]:
    from control_flow import _ScopeGraphBuilder

    builder = _ScopeGraphBuilder(scope)
    cfg = builder.build()
    cfg_nodes = cfg["nodes"]
    cfg_edges = cfg["edges"]
    location_to_node = {
        (node["lineno"], node["col_offset"]): node
        for node in cfg_nodes if not node["synthetic"]
    }
    lines = scope["source"].splitlines()
    scope_id = cfg["scope_id"]
    definition_nodes: dict[str, dict[str, Any]] = {}
    use_nodes: dict[str, dict[str, Any]] = {}
    definitions_by_node: dict[str, set[str]] = {}
    kills_by_node: dict[str, set[str]] = {}
    uses_by_node: dict[str, list[str]] = {}
    loop_definitions: dict[str, set[str]] = {}
    definition_dependencies: dict[str, tuple[set[str], str, str]] = {}
    unsupported: dict[tuple[int, int, str], dict[str, Any]] = {}
    local_names: set[str] = set()
    declared_outer: set[str] = set()
    graph_truncated = bool(cfg["truncated"])

    def source_line(node: ast.AST) -> str:
        line = int(getattr(node, "lineno", 0) or 0)
        return lines[line - 1].strip()[:300] if 0 < line <= len(lines) else ""

    def add_unsupported(node: ast.AST, construct: str) -> None:
        line = int(getattr(node, "lineno", 0) or 0)
        column = int(getattr(node, "col_offset", 0) or 0)
        unsupported[(line, column, construct)] = {
            "scope": scope["scope"],
            "path": scope["path"],
            "lineno": line or None,
            "col_offset": column,
            "construct": construct,
        }

    for item in cfg["unsupported"]:
        unsupported[(item.get("lineno") or 0, item.get("col_offset") or 0,
                     item["construct"])] = item

    statements = list(_iter_scope_statements(scope["body"]))
    for statement in statements:
        if isinstance(statement, (ast.Global, ast.Nonlocal)):
            declared_outer.update(statement.names)
            add_unsupported(statement, "GlobalBinding" if isinstance(statement, ast.Global)
                            else "NonlocalBinding")

    for parameter in scope.get("parameters", []):
        name = parameter["name"]
        if name in declared_outer:
            continue
        line = int(parameter.get("lineno", 0) or 0)
        column = int(parameter.get("col_offset", 0) or 0)
        node_id = _stable_id(scope_id, "definition", name, line, column, "parameter")
        definition_nodes[node_id] = {
            "id": node_id, "kind": "definition", "name": name,
            "definition_kind": "parameter", "path": scope["path"], "scope": scope["scope"],
            "line": line or None, "column": column, "source": source_line_from_line(lines, line),
        }
        definitions_by_node.setdefault(builder.entry, set()).add(node_id)
        local_names.add(name)

    for statement in statements:
        cfg_node = location_to_node.get((getattr(statement, "lineno", None),
                                         getattr(statement, "col_offset", None)))
        if cfg_node is None:
            add_unsupported(statement, "MissingControlFlowNode")
            graph_truncated = True
            continue
        cfg_id = cfg_node["id"]
        collector = _AccessCollector(statement)
        collector.visit(statement)
        for node, construct in collector.unsupported:
            add_unsupported(node, construct)
            if (construct == "NamedExpr" and isinstance(node, ast.NamedExpr)
                    and isinstance(node.target, ast.Name)):
                local_names.add(node.target.id)

        statement_reads = list(collector.reads)
        if isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
            statement_reads.append(statement.target)
        for read in statement_reads:
            name = read.id
            if name in declared_outer:
                continue
            line = int(getattr(read, "lineno", 0) or 0)
            column = int(getattr(read, "col_offset", 0) or 0)
            node_id = _stable_id(scope_id, "use", name, line, column)
            use_nodes[node_id] = {
                "id": node_id, "kind": "use", "name": name,
                "path": scope["path"], "scope": scope["scope"],
                "line": line or None, "column": column, "source": source_line(read),
                "may_be_unbound": False,
            }
            uses_by_node.setdefault(cfg_id, []).append(node_id)

        target_nodes: list[ast.Name] = []
        definition_kind: str | None = None
        dependency_names: set[str] = set()
        dependency_kind = "may_influence"
        dependency_node_id = cfg_id
        edge_generated = False

        if isinstance(statement, ast.Assign):
            target_nodes = [name for target in statement.targets for name in _target_names(target)]
            definition_kind = "assignment"
            dependency_names = {name.id for name in _read_names(statement.value)}
            if isinstance(statement.value, ast.Name):
                dependency_kind = "value_copy"
        elif isinstance(statement, ast.AnnAssign):
            target_nodes = _target_names(statement.target) if statement.value is not None else []
            definition_kind = "annotated_assignment"
            dependency_names = {name.id for name in _read_names(statement.value)}
            if isinstance(statement.value, ast.Name):
                dependency_kind = "value_copy"
            if statement.value is None:
                local_names.update(name.id for name in _target_names(statement.target))
        elif isinstance(statement, ast.AugAssign):
            target_nodes = _target_names(statement.target)
            definition_kind = "augmented_assignment"
            dependency_names = {name.id for name in statement_reads}
        elif isinstance(statement, (ast.For, ast.AsyncFor)):
            target_nodes = _target_names(statement.target)
            definition_kind = "loop_target"
            dependency_names = {name.id for name in _read_names(statement.iter)}
            edge_generated = True
        elif isinstance(statement, ast.Import):
            definition_kind = "import"
            target_nodes = []
            for alias in statement.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                target_nodes.append(ast.Name(id=bound, ctx=ast.Store(), lineno=statement.lineno,
                                             col_offset=statement.col_offset))
        elif isinstance(statement, ast.ImportFrom):
            definition_kind = "import"
            target_nodes = []
            for alias in statement.names:
                if alias.name == "*":
                    add_unsupported(statement, "WildcardImport")
                    continue
                bound = alias.asname or alias.name
                target_nodes.append(ast.Name(id=bound, ctx=ast.Store(), lineno=statement.lineno,
                                             col_offset=statement.col_offset))
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definition_kind = "function_definition"
            target_nodes = [ast.Name(id=statement.name, ctx=ast.Store(), lineno=statement.lineno,
                                     col_offset=statement.col_offset)]
        elif isinstance(statement, ast.ClassDef):
            definition_kind = "class_definition"
            target_nodes = [ast.Name(id=statement.name, ctx=ast.Store(), lineno=statement.lineno,
                                     col_offset=statement.col_offset)]

        if isinstance(statement, ast.Delete):
            deleted = {name.id for name in collector.deletes if name.id not in declared_outer}
            kills_by_node.setdefault(cfg_id, set()).update(deleted)
            local_names.update(deleted)

        created_definitions = []
        if definition_kind:
            for target in target_nodes:
                name = target.id
                if name in declared_outer:
                    continue
                line = int(getattr(target, "lineno", 0) or 0)
                column = int(getattr(target, "col_offset", 0) or 0)
                node_id = _stable_id(scope_id, "definition", name, line, column, definition_kind)
                definition_nodes[node_id] = {
                    "id": node_id, "kind": "definition", "name": name,
                    "definition_kind": definition_kind, "path": scope["path"],
                    "scope": scope["scope"], "line": line or None, "column": column,
                    "source": source_line(statement),
                }
                created_definitions.append(node_id)
                local_names.add(name)
                if edge_generated:
                    for edge in cfg_edges:
                        if edge["from"] == cfg_id and edge["kind"] == "iterate":
                            loop_definitions.setdefault(edge["id"], set()).add(node_id)
                    if not any(edge["from"] == cfg_id and edge["kind"] == "iterate"
                               for edge in cfg_edges):
                        add_unsupported(statement, "MissingLoopIterationEdge")
                        graph_truncated = True
                else:
                    definitions_by_node.setdefault(cfg_id, set()).add(node_id)
                    kills_by_node.setdefault(cfg_id, set()).add(name)
                if dependency_names:
                    definition_dependencies[node_id] = (
                        set(dependency_names), dependency_kind, cfg_id
                    )

        if len(definition_nodes) + len(use_nodes) > _MAX_FLOW_NODES:
            graph_truncated = True
            break

    all_definition_ids = set(definition_nodes)
    definitions_by_name: dict[str, set[str]] = {}
    for definition_id, definition in definition_nodes.items():
        definitions_by_name.setdefault(definition["name"], set()).add(definition_id)

    predecessors: dict[str, list[dict[str, Any]]] = {node["id"]: [] for node in cfg_nodes}
    successors: dict[str, list[dict[str, Any]]] = {node["id"]: [] for node in cfg_nodes}
    for edge in cfg_edges:
        predecessors.setdefault(edge["to"], []).append(edge)
        successors.setdefault(edge["from"], []).append(edge)

    reachable: set[str] = set()
    pending = [builder.entry]
    while pending:
        current = pending.pop()
        if current in reachable:
            continue
        reachable.add(current)
        pending.extend(edge["to"] for edge in successors.get(current, []))
    predecessors = {
        node_id: [edge for edge in predecessors.get(node_id, [])
                  if edge["from"] in reachable]
        for node_id in reachable
    }
    successors = {
        node_id: [edge for edge in successors.get(node_id, [])
                  if edge["to"] in reachable]
        for node_id in reachable
    }

    def transfer_edge(definitions: set[str], edge: dict[str, Any]) -> set[str]:
        generated = loop_definitions.get(edge["id"], set())
        if not generated:
            return set(definitions)
        variables = {definition_nodes[item]["name"] for item in generated}
        return {item for item in definitions if definition_nodes[item]["name"] not in variables} | generated

    def transfer_must(variables: set[str], edge: dict[str, Any]) -> set[str]:
        generated = loop_definitions.get(edge["id"], set())
        if not generated:
            return set(variables)
        names = {definition_nodes[item]["name"] for item in generated}
        return variables | names

    node_ids = [node["id"] for node in cfg_nodes]
    universe = set(local_names)
    may_in = {node_id: set() for node_id in node_ids}
    may_out = {node_id: set() for node_id in node_ids}
    must_in = {
        node_id: set(universe) if node_id in reachable and node_id != builder.entry else set()
        for node_id in node_ids
    }
    must_out = {
        node_id: set(universe) if node_id in reachable and node_id != builder.entry else set()
        for node_id in node_ids
    }
    queue = deque(sorted(reachable))
    queued = set(queue)
    steps = 0
    entry = builder.entry
    while queue:
        node_id = queue.popleft()
        queued.discard(node_id)
        steps += 1
        if steps > _MAX_WORKLIST_STEPS:
            graph_truncated = True
            break
        incoming = predecessors.get(node_id, [])
        next_may_in: set[str] = set()
        next_must_in: set[str] = set()
        if node_id == builder.entry:
            next_must_in = set()
        elif incoming:
            for edge in incoming:
                next_may_in.update(transfer_edge(may_out[edge["from"]], edge))
            must_states = [transfer_must(must_out[edge["from"]], edge) for edge in incoming]
            next_must_in = set.intersection(*must_states) if must_states else set()
        elif node_id not in reachable:
            next_must_in = set()
        next_may_out = {
            item for item in next_may_in
            if definition_nodes[item]["name"] not in kills_by_node.get(node_id, set())
        } | definitions_by_node.get(node_id, set())
        generated_names = {
            definition_nodes[item]["name"] for item in definitions_by_node.get(node_id, set())
        }
        next_must_out = (next_must_in - kills_by_node.get(node_id, set())) | generated_names
        changed = (next_may_in != may_in[node_id] or next_may_out != may_out[node_id]
                   or next_must_in != must_in[node_id] or next_must_out != must_out[node_id])
        if changed:
            may_in[node_id] = next_may_in
            may_out[node_id] = next_may_out
            must_in[node_id] = next_must_in
            must_out[node_id] = next_must_out
            for edge in successors.get(node_id, []):
                target = edge["to"]
                if target not in queued:
                    queue.append(target)
                    queued.add(target)

    flow_edges: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add_flow(source: str, target: str, kind: str, variable: str, at_node: str) -> None:
        nonlocal graph_truncated
        if source not in definition_nodes or (target not in definition_nodes and target not in use_nodes):
            return
        key = (source, target, kind)
        if key in flow_edges:
            return
        if len(flow_edges) >= _MAX_FLOW_EDGES:
            graph_truncated = True
            return
        cfg_node = next((node for node in cfg_nodes if node["id"] == at_node), None)
        flow_edges[key] = {
            "id": _stable_id(scope_id, "flow", source, target, kind),
            "source": source,
            "target": target,
            "kind": kind,
            "variable": variable,
            "line": cfg_node["lineno"] if cfg_node else None,
        }

    unresolved = []
    for cfg_node_id, use_ids in uses_by_node.items():
        reaching = may_in.get(cfg_node_id, set())
        for use_id in use_ids:
            use = use_nodes[use_id]
            name = use["name"]
            candidates = [item for item in reaching if definition_nodes[item]["name"] == name]
            use["may_be_unbound"] = name not in must_in.get(cfg_node_id, set())
            if not candidates:
                unresolved.append({
                    "use_id": use_id,
                    "name": name,
                    "path": use["path"],
                    "line": use["line"],
                    "column": use["column"],
                    "reason": ("local_without_reaching_definition" if name in local_names
                               else "external_or_unbound"),
                })
                continue
            for definition_id in candidates:
                add_flow(definition_id, use_id, "reaches_use", name, cfg_node_id)

    for definition_id, (dependency_names, relation, cfg_node_id) in definition_dependencies.items():
        reaching = may_in.get(cfg_node_id, set())
        for name in dependency_names:
            for source_id in reaching:
                if definition_nodes[source_id]["name"] == name:
                    add_flow(source_id, definition_id, relation, name, cfg_node_id)

    nodes = list(definition_nodes.values()) + list(use_nodes.values())
    nodes.sort(key=lambda item: (
        item["path"].casefold(), item["scope"], item["line"] or 0,
        item["column"] or 0, item["kind"], item["name"], item["id"],
    ))
    if len(nodes) > _MAX_FLOW_NODES:
        nodes = nodes[:_MAX_FLOW_NODES]
        graph_truncated = True
    node_ids_kept = {node["id"] for node in nodes}
    edges = [edge for edge in flow_edges.values()
             if edge["source"] in node_ids_kept and edge["target"] in node_ids_kept]
    edges.sort(key=lambda item: (item["source"], item["kind"], item["target"]))
    return {
        "scope": scope["scope"],
        "scope_kind": scope["scope_kind"],
        "path": scope["path"],
        "nodes": nodes,
        "edges": edges,
        "unsupported_constructs": sorted(unsupported.values(), key=lambda item: (
            item["path"].casefold(), item["lineno"] or 0, item["col_offset"], item["construct"],
        ))[:_MAX_UNSUPPORTED_DETAILS],
        "unsupported_constructs_total": len(unsupported),
        "unsupported_constructs_truncated": len(unsupported) > _MAX_UNSUPPORTED_DETAILS,
        "unresolved_uses": sorted(unresolved, key=lambda item: (
            item["path"].casefold(), item["line"] or 0, item["column"] or 0,
            item["name"], item["use_id"],
        )),
        "worklist_steps": steps,
        "graph_truncated": graph_truncated,
    }


def source_line_from_line(lines: list[str], line: int) -> str:
    return lines[line - 1].strip()[:300] if 0 < line <= len(lines) else ""


def data_flow_analysis(ws: Any, *, path: str = ".", scope: str = "",
                       file_limit: int = 1500, node_offset: int = 0,
                       edge_offset: int = 0, unsupported_offset: int = 0,
                       unresolved_offset: int = 0,
                       node_limit: int = 200, edge_limit: int = 400,
                       unsupported_limit: int = 100, unresolved_limit: int = 200,
                       snapshot: str = "",
                       include_tests: bool = False,
                       include_generated: bool = False) -> tuple[bool, str]:
    try:
        from control_flow import _scope_inventory, _source_snapshot
        from project_intelligence import _call_graph_scan

        file_limit = int(file_limit)
        node_offset, edge_offset = int(node_offset), int(edge_offset)
        unsupported_offset, unresolved_offset = int(unsupported_offset), int(unresolved_offset)
        node_limit, edge_limit = int(node_limit), int(edge_limit)
        unsupported_limit, unresolved_limit = int(unsupported_limit), int(unresolved_limit)
        if not 1 <= file_limit <= 5000:
            return False, "FEHLER: file_limit muss zwischen 1 und 5000 liegen."
        if min(node_offset, edge_offset, unsupported_offset, unresolved_offset) < 0:
            return False, "FEHLER: Pagination-Offsets muessen mindestens 0 sein."
        if not 1 <= node_limit <= 500 or not 1 <= edge_limit <= 500:
            return False, "FEHLER: node_limit und edge_limit muessen zwischen 1 und 500 liegen."
        if not 1 <= unsupported_limit <= _MAX_UNSUPPORTED_DETAILS:
            return False, f"FEHLER: unsupported_limit muss zwischen 1 und {_MAX_UNSUPPORTED_DETAILS} liegen."
        if not 1 <= unresolved_limit <= 500:
            return False, "FEHLER: unresolved_limit muss zwischen 1 und 500 liegen."
        if (node_offset or edge_offset or unsupported_offset or unresolved_offset) and not snapshot:
            return False, "FEHLER: snapshot ist fuer Folgeseiten erforderlich."
        if not isinstance(scope, str) or not scope.strip() or len(scope) > 500:
            return False, "FEHLER: scope muss ein qualifizierter Python-Scope-Name sein."
        scope = scope.strip()
        root = ws.resolve(path)
        if not root.exists() or not (root.is_dir() or root.is_file()):
            return False, "FEHLER: path muss ein vorhandenes Verzeichnis oder eine .py-Datei sein."
        include_tests, include_generated = bool(include_tests), bool(include_generated)
        scan = _call_graph_scan(ws, root, file_limit, include_tests, include_generated,
                                parse_sources=not bool(snapshot))
        current_snapshot = _source_snapshot(scan["snapshot"], scope)
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False, "error": "snapshot_changed",
                "message": "Der Python-Quellbestand hat sich geaendert. Starte die Datenflussanalyse neu.",
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))
        inventory_key = (str(ws.root), ws.rel(root).replace("\\", "/"), file_limit,
                         include_tests, include_generated, scan["snapshot"], scope)
        graph = _cache_get(inventory_key)
        if graph is None:
            if not scan["ast_by_module"]:
                scan = _call_graph_scan(ws, root, file_limit, include_tests, include_generated,
                                        parse_sources=True)
                checked_snapshot = _source_snapshot(scan["snapshot"], scope)
                if snapshot and checked_snapshot != snapshot:
                    return False, json.dumps({
                        "success": False, "error": "snapshot_changed",
                        "message": "Der Python-Quellbestand hat sich geaendert. Starte die Datenflussanalyse neu.",
                        "snapshot": checked_snapshot,
                    }, ensure_ascii=False, separators=(",", ":"))
                current_snapshot = checked_snapshot
            scopes = _scope_inventory(scan)
            matches = [item for item in scopes if item["scope"] == scope]
            if not matches:
                return False, json.dumps({
                    "success": False,
                    "error": "scope_not_found",
                    "scope": scope,
                    "suggestions": [item["scope"] for item in scopes
                                    if scope.casefold() in item["scope"].casefold()][:30],
                }, ensure_ascii=False, separators=(",", ":"))
            graph = _analyze_scope(matches[0])
            scan_summary = {
                key: scan[key] for key in (
                    "files_scanned", "bytes_read", "scan_errors", "walk_errors",
                    "discovery_truncated", "files_skipped_parse", "files_skipped_oversize",
                    "files_skipped_budget", "files_skipped_module_name", "excluded_directories",
                )
            }
            graph.update({
                "snapshot": current_snapshot,
                "scan": scan_summary,
                "scan_complete": not (
                    scan_summary["discovery_truncated"] or scan_summary["walk_errors"]
                    or scan_summary["scan_errors"] or scan_summary["files_skipped_parse"]
                    or scan_summary["files_skipped_oversize"]
                    or scan_summary["files_skipped_budget"]
                    or scan_summary["files_skipped_module_name"]
                ),
                "file_limit": file_limit,
                "include_tests": include_tests,
                "include_generated": include_generated,
            })
            _cache_put(inventory_key, graph)

        nodes = graph["nodes"]
        edges = graph["edges"]
        unsupported = graph["unsupported_constructs"]
        unresolved = graph["unresolved_uses"]
        if node_offset > len(nodes) or edge_offset > len(edges):
            return False, "FEHLER: Pagination-Offset liegt ausserhalb des Datenflussinventars."
        if unsupported_offset > len(unsupported):
            return False, "FEHLER: unsupported_offset liegt ausserhalb des Belegs."
        if unresolved_offset > len(unresolved):
            return False, "FEHLER: unresolved_offset liegt ausserhalb des Belegs."
        paged_nodes = nodes[node_offset:node_offset + node_limit]
        paged_edges = edges[edge_offset:edge_offset + edge_limit]
        paged_unsupported = unsupported[unsupported_offset:unsupported_offset + unsupported_limit]
        paged_unresolved = unresolved[unresolved_offset:unresolved_offset + unresolved_limit]
        scan_status = graph["scan"]
        warnings = []
        if graph["unsupported_constructs_total"]:
            warnings.append("Einige Konstrukte oder Bindungen sind fuer diese lokale Analyse nicht modelliert.")
        if graph["unresolved_uses"]:
            warnings.append("Namen ohne lokale erreichbare Definition koennen globale, Closure-, Builtin- oder ungebundene Namen sein.")
        if graph["graph_truncated"]:
            warnings.append("Eine Scope-, Knoten-, Kanten- oder Worklist-Grenze hat die Analyse abgeschnitten.")
        if not graph["scan_complete"]:
            warnings.append("Der Workspace-Scan ist durch Datei-, Parse- oder Lesefehler unvollstaendig.")
        warnings.append("Flusskanten sind statische lokale Moeglichkeiten; dynamische Aufrufe, Aliasing und Laufzeitpfade werden nicht bewiesen.")
        nodes_more = node_offset + len(paged_nodes) < len(nodes)
        edges_more = edge_offset + len(paged_edges) < len(edges)
        unsupported_more = unsupported_offset + len(paged_unsupported) < len(unsupported)
        unresolved_more = unresolved_offset + len(paged_unresolved) < len(unresolved)
        coverage_complete = (
            graph["scan_complete"] and not graph["graph_truncated"]
            and graph["unsupported_constructs_total"] == 0
            and not unresolved
            and not nodes_more and not edges_more and not unsupported_more and not unresolved_more
        )
        payload = {
            "success": True,
            "provider": "Infliction Python AST reaching-definitions",
            "analysis_mode": "intraprocedural_reaching_definitions",
            "flow_semantics": "may_reach; assignment expression dependencies are value_copy or may_influence candidates",
            "path": ws.rel(root).replace("\\", "/"),
            "scope": graph["scope"],
            "scope_kind": graph["scope_kind"],
            "snapshot": graph["snapshot"],
            "files_scanned": scan_status["files_scanned"],
            "bytes_read": scan_status["bytes_read"],
            "file_limit": graph["file_limit"],
            "include_tests": graph["include_tests"],
            "include_generated": graph["include_generated"],
            "nodes_total": len(nodes),
            "nodes": paged_nodes,
            "node_offset": node_offset,
            "node_limit": node_limit,
            "nodes_more": nodes_more,
            "next_node_offset": node_offset + len(paged_nodes),
            "edges_total": len(edges),
            "edges": paged_edges,
            "edge_offset": edge_offset,
            "edge_limit": edge_limit,
            "edges_more": edges_more,
            "next_edge_offset": edge_offset + len(paged_edges),
            "unsupported_constructs_total": graph["unsupported_constructs_total"],
            "unsupported_constructs": paged_unsupported,
            "unsupported_offset": unsupported_offset,
            "unsupported_limit": unsupported_limit,
            "unsupported_constructs_more": unsupported_more,
            "next_unsupported_offset": unsupported_offset + len(paged_unsupported),
            "unsupported_constructs_truncated": graph["unsupported_constructs_truncated"],
            "unresolved_uses_total": len(unresolved),
            "unresolved_uses": paged_unresolved,
            "unresolved_offset": unresolved_offset,
            "unresolved_limit": unresolved_limit,
            "unresolved_uses_more": unresolved_more,
            "next_unresolved_offset": unresolved_offset + len(paged_unresolved),
            "worklist_steps": graph["worklist_steps"],
            "graph_truncated": graph["graph_truncated"],
            "scan_complete": graph["scan_complete"],
            "coverage_complete": coverage_complete,
            "coverage_warnings": warnings,
            "excluded_directories": scan_status["excluded_directories"],
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, ValueError, TypeError, RecursionError, KeyError) as exc:
        return False, f"FEHLER: Datenflussanalyse fehlgeschlagen: {type(exc).__name__}: {exc}"
