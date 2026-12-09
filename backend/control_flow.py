from __future__ import annotations

import ast
import hashlib
import io
import json
import threading
import tokenize
from collections import OrderedDict
from pathlib import Path
from typing import Any


_MAX_SCOPES = 100
_MAX_NODES = 20000
_MAX_EDGES = 40000
_MAX_UNSUPPORTED_DETAILS = 500
_CACHE_MAX_ENTRIES = 4
_CACHE_MAX_BYTES = 16_000_000
_CACHE: OrderedDict[tuple[Any, ...], tuple[dict[str, Any], int]] = OrderedDict()
_CACHE_BYTES = 0
_CACHE_LOCK = threading.RLock()
_SCOPE_CACHE: OrderedDict[tuple[Any, ...], tuple[dict[str, Any], int]] = OrderedDict()
_SCOPE_CACHE_BYTES = 0
_SCOPE_CACHE_MAX_ENTRIES = 4
_SCOPE_CACHE_MAX_BYTES = 8_000_000
_SCOPE_CACHE_LOCK = threading.RLock()
_UNSUPPORTED_STATEMENTS = (ast.Try, ast.With, ast.AsyncWith)
if hasattr(ast, "TryStar"):
    _UNSUPPORTED_STATEMENTS += (ast.TryStar,)
if hasattr(ast, "Match"):
    _UNSUPPORTED_STATEMENTS += (ast.Match,)
_UNSUPPORTED_EXPRESSIONS = (ast.BoolOp, ast.IfExp, ast.ListComp, ast.SetComp,
                            ast.DictComp, ast.GeneratorExp)


def _stable_id(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:24]


def _scope_inventory(scan: dict[str, Any]) -> list[dict[str, Any]]:
    scopes: list[dict[str, Any]] = []

    def parameter_records(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[dict[str, Any]]:
        records = []
        for kind, args in (("positional_only", node.args.posonlyargs),
                           ("positional_or_keyword", node.args.args),
                           ("keyword_only", node.args.kwonlyargs)):
            records.extend({
                "name": arg.arg,
                "lineno": int(getattr(arg, "lineno", 0) or 0),
                "col_offset": int(getattr(arg, "col_offset", 0) or 0),
                "parameter_kind": kind,
            } for arg in args)
        if node.args.vararg:
            arg = node.args.vararg
            records.append({"name": arg.arg, "lineno": int(getattr(arg, "lineno", 0) or 0),
                            "col_offset": int(getattr(arg, "col_offset", 0) or 0),
                            "parameter_kind": "var_positional"})
        if node.args.kwarg:
            arg = node.args.kwarg
            records.append({"name": arg.arg, "lineno": int(getattr(arg, "lineno", 0) or 0),
                            "col_offset": int(getattr(arg, "col_offset", 0) or 0),
                            "parameter_kind": "var_keyword"})
        return records

    def collect_nested(node: ast.AST, parent: str, relative: str, source: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{parent}.{child.name}"
                scopes.append({
                    "scope": name,
                    "scope_kind": "async_function" if isinstance(child, ast.AsyncFunctionDef) else "function",
                    "path": relative,
                    "definition_line": int(getattr(child, "lineno", 0) or 0),
                    "body": child.body,
                    "source": source,
                    "parameters": parameter_records(child),
                })
                collect_nested(child, name, relative, source)
            elif isinstance(child, ast.ClassDef):
                class_name = f"{parent}.{child.name}"
                scopes.append({
                    "scope": f"{class_name}::<class-body>",
                    "scope_kind": "class_body",
                    "path": relative,
                    "definition_line": int(getattr(child, "lineno", 0) or 0),
                    "body": child.body,
                    "source": source,
                    "parameters": [],
                })
                collect_nested(child, class_name, relative, source)
            else:
                collect_nested(child, parent, relative, source)

    for source, module in scan["sources"]:
        relative = scan["module_to_path"][module]
        tree = scan["ast_by_module"][module]
        scopes.append({
            "scope": f"{module}::<module>",
            "scope_kind": "module",
            "path": relative,
            "definition_line": 1,
            "body": tree.body,
            "source": source,
            "parameters": [],
        })
        collect_nested(tree, module, relative, source)
    scopes.sort(key=lambda item: (item["path"].casefold(), item["definition_line"], item["scope"]))
    return scopes


def _scope_metadata(scopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    metadata = []
    for scope in scopes:
        graph = _ScopeGraphBuilder(scope).build()
        item = {key: scope[key] for key in ("scope", "scope_kind", "path", "definition_line")}
        item["_coverage"] = {
            "nodes": len(graph["nodes"]),
            "edges": len(graph["edges"]),
            "unsupported": graph["unsupported_total"],
            "truncated": graph["truncated"],
        }
        metadata.append(item)
    return metadata


def _scope_coverage_summary(scopes: list[dict[str, Any]], scope_limit: int) -> dict[str, Any]:
    unsupported_total = sum(scope["_coverage"]["unsupported"] for scope in scopes)
    truncated = any(scope["_coverage"]["truncated"] for scope in scopes)
    for offset in range(0, len(scopes), scope_limit):
        page = scopes[offset:offset + scope_limit]
        if (len(page) > _MAX_SCOPES
                or sum(scope["_coverage"]["nodes"] for scope in page) >= _MAX_NODES
                or sum(scope["_coverage"]["edges"] for scope in page) >= _MAX_EDGES):
            truncated = True
            break
    return {"unsupported_total": unsupported_total, "truncated": truncated}


def _scan_summary(scan: dict[str, Any]) -> dict[str, Any]:
    return {
        key: scan[key] for key in (
            "files_scanned", "bytes_read", "scan_errors", "walk_errors",
            "discovery_truncated", "files_skipped_parse", "files_skipped_oversize",
            "files_skipped_budget", "files_skipped_module_name", "excluded_directories",
        )
    }


def _scope_cache_get(key: tuple[Any, ...]) -> dict[str, Any] | None:
    with _SCOPE_CACHE_LOCK:
        item = _SCOPE_CACHE.get(key)
        if item is None:
            return None
        _SCOPE_CACHE.move_to_end(key)
        return item[0]


def _scope_cache_put(key: tuple[Any, ...], scopes: list[dict[str, Any]],
                     scan_summary: dict[str, Any]) -> None:
    global _SCOPE_CACHE_BYTES
    value = {"scopes": scopes, "scan": scan_summary}
    size = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > _SCOPE_CACHE_MAX_BYTES:
        return
    with _SCOPE_CACHE_LOCK:
        previous = _SCOPE_CACHE.pop(key, None)
        if previous:
            _SCOPE_CACHE_BYTES -= previous[1]
        _SCOPE_CACHE[key] = (value, size)
        _SCOPE_CACHE_BYTES += size
        while (len(_SCOPE_CACHE) > _SCOPE_CACHE_MAX_ENTRIES
               or _SCOPE_CACHE_BYTES > _SCOPE_CACHE_MAX_BYTES):
            _, (_, removed_size) = _SCOPE_CACHE.popitem(last=False)
            _SCOPE_CACHE_BYTES -= removed_size


def _restore_scope_page(ws: Any, root: Path, scan: dict[str, Any],
                        metadata: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    if not metadata:
        return [], None
    file_records = {item["path"]: item for item in scan["files"]}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in metadata:
        grouped.setdefault(item["path"], []).append(item)
    scopes: list[dict[str, Any]] = []
    workspace_root = ws.rel(root).replace("\\", "/")
    for relative, wanted in grouped.items():
        file_record = file_records.get(relative)
        if not file_record:
            return [], "snapshot_changed"
        if root.is_file():
            target = root
        else:
            target_path = f"{workspace_root}/{relative}" if workspace_root not in {"", "."} else relative
            target = ws.resolve(target_path)
        try:
            raw = target.read_bytes()
            if hashlib.sha256(raw).hexdigest() != file_record["sha256"]:
                return [], "snapshot_changed"
            encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            source = raw.decode(encoding)
            tree = ast.parse(source, filename=relative)
        except (OSError, UnicodeError, LookupError, SyntaxError, ValueError, RecursionError):
            return [], "snapshot_changed"
        module = file_record["module"]
        file_scopes = _scope_inventory({
            "sources": [(source, module)],
            "module_to_path": {module: relative},
            "ast_by_module": {module: tree},
        })
        by_identity = {
            (scope["scope"], scope["path"], scope["definition_line"], scope["scope_kind"]): scope
            for scope in file_scopes
        }
        for item in wanted:
            identity = (item["scope"], item["path"], item["definition_line"], item["scope_kind"])
            scope = by_identity.get(identity)
            if scope is None:
                return [], "snapshot_changed"
            scopes.append(scope)
    return scopes, None


class _ScopeGraphBuilder:
    def __init__(self, scope: dict[str, Any]):
        self.scope = scope
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.serial = 0
        self.truncated = False
        self.unsupported: dict[tuple[str, int, int, str], dict[str, Any]] = {}
        self.lines = scope["source"].splitlines()
        self.scope_id = _stable_id(scope["path"], scope["scope"], scope["definition_line"])
        self.normal_exit = self._add_synthetic("normal_exit")
        self.exceptional_exit = self._add_synthetic("exceptional_exit")
        self.entry = self._add_synthetic("entry")

    def _add_synthetic(self, node_type: str) -> str:
        node_id = _stable_id(self.scope_id, node_type)
        self.nodes[node_id] = {
            "id": node_id,
            "scope_id": self.scope_id,
            "scope": self.scope["scope"],
            "scope_kind": self.scope["scope_kind"],
            "path": self.scope["path"],
            "lineno": None,
            "col_offset": None,
            "node_type": node_type,
            "label": node_type.replace("_", " "),
            "synthetic": True,
        }
        return node_id

    def _label(self, statement: ast.stmt, prefix: str = "") -> str:
        line = int(getattr(statement, "lineno", 0) or 0)
        text = self.lines[line - 1].strip() if 0 < line <= len(self.lines) else type(statement).__name__
        if prefix:
            text = f"{prefix}: {text}"
        return text[:200]

    def _add_node(self, statement: ast.stmt, node_type: str, prefix: str = "") -> str | None:
        if len(self.nodes) >= _MAX_NODES:
            self.truncated = True
            return None
        self.serial += 1
        line = int(getattr(statement, "lineno", 0) or 0)
        column = int(getattr(statement, "col_offset", 0) or 0)
        node_id = _stable_id(self.scope_id, node_type, line, column, self.serial)
        self.nodes[node_id] = {
            "id": node_id,
            "scope_id": self.scope_id,
            "scope": self.scope["scope"],
            "scope_kind": self.scope["scope_kind"],
            "path": self.scope["path"],
            "lineno": line or None,
            "col_offset": column,
            "node_type": node_type,
            "label": self._label(statement, prefix),
            "synthetic": False,
        }
        return node_id

    def _add_edge(self, source: str | None, target: str | None, kind: str) -> None:
        if source is None or target is None:
            self.truncated = True
            return
        key = (source, target, kind)
        if key in self.edges:
            return
        if len(self.edges) >= _MAX_EDGES:
            self.truncated = True
            return
        self.edges[key] = {
            "id": _stable_id(self.scope_id, source, target, kind),
            "scope_id": self.scope_id,
            "from": source,
            "to": target,
            "kind": kind,
        }

    def _mark_unsupported(self, node: ast.AST, construct: str | None = None) -> None:
        line = int(getattr(node, "lineno", 0) or 0)
        column = int(getattr(node, "col_offset", 0) or 0)
        name = construct or type(node).__name__
        key = (self.scope_id, line, column, name)
        self.unsupported.setdefault(key, {
            "scope": self.scope["scope"],
            "path": self.scope["path"],
            "lineno": line or None,
            "col_offset": column,
            "construct": name,
        })

    def _record_expression_gaps(self, statement: ast.stmt) -> None:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        stack = [statement]
        while stack:
            node = stack.pop()
            if node is not statement and isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                continue
            if isinstance(node, _UNSUPPORTED_EXPRESSIONS):
                self._mark_unsupported(node)
            stack.extend(ast.iter_child_nodes(node))

    def _sequence(self, statements: list[ast.stmt], follow: str, loop: dict[str, str] | None,
                  fallthrough: str = "normal") -> str:
        current = follow
        is_last_statement = True
        for statement in reversed(statements):
            edge_kind = fallthrough if is_last_statement else "normal"
            current = self._statement(statement, current, loop, edge_kind)
            is_last_statement = False
        return current

    def _statement(self, statement: ast.stmt, follow: str,
                   loop: dict[str, str] | None, fallthrough: str) -> str:
        self._record_expression_gaps(statement)
        if isinstance(statement, _UNSUPPORTED_STATEMENTS):
            self._mark_unsupported(statement)
            node = self._add_node(statement, "opaque")
            self._add_edge(node, follow, fallthrough)
            return node or follow
        if isinstance(statement, ast.If):
            node = self._add_node(statement, "if")
            yes = self._sequence(statement.body, follow, loop, fallthrough)
            no = self._sequence(statement.orelse, follow, loop, fallthrough) if statement.orelse else follow
            self._add_edge(node, yes, "true")
            self._add_edge(node, no, "false")
            return node or follow
        if isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
            node_type = "while" if isinstance(statement, ast.While) else "for"
            node = self._add_node(statement, node_type)
            if node is None:
                return follow
            inner_loop = {"break": follow, "continue": node}
            exhausted = self._sequence(statement.orelse, follow, loop) if statement.orelse else follow
            body = self._sequence(statement.body, node, inner_loop, "loop_back")
            self._add_edge(node, body, "true" if node_type == "while" else "iterate")
            self._add_edge(node, exhausted, "false" if node_type == "while" else "exhausted")
            return node
        if isinstance(statement, ast.Break):
            node = self._add_node(statement, "break")
            target = loop.get("break") if loop else self.exceptional_exit
            self._add_edge(node, target, "break" if loop else "invalid_break")
            return node or follow
        if isinstance(statement, ast.Continue):
            node = self._add_node(statement, "continue")
            target = loop.get("continue") if loop else self.exceptional_exit
            self._add_edge(node, target, "continue" if loop else "invalid_continue")
            return node or follow
        if isinstance(statement, ast.Return):
            node = self._add_node(statement, "return")
            self._add_edge(node, self.normal_exit, "return")
            return node or follow
        if isinstance(statement, ast.Raise):
            node = self._add_node(statement, "raise")
            self._add_edge(node, self.exceptional_exit, "raise")
            return node or follow
        if isinstance(statement, ast.Assert):
            node = self._add_node(statement, "assert")
            self._add_edge(node, follow, "assert_true")
            self._add_edge(node, self.exceptional_exit, "assert_false")
            return node or follow
        node = self._add_node(statement, "statement")
        self._add_edge(node, follow, fallthrough)
        return node or follow

    def build(self) -> dict[str, Any]:
        try:
            first = self._sequence(self.scope["body"], self.normal_exit, None)
            self._add_edge(self.entry, first, "entry")
        except RecursionError:
            self.truncated = True
        nodes = sorted(self.nodes.values(), key=lambda item: (
            item["path"].casefold(), item["scope"], item["lineno"] or 0,
            item["col_offset"] or 0, item["node_type"], item["id"],
        ))
        edges = sorted(self.edges.values(), key=lambda item: (
            item["scope_id"], item["from"], item["kind"], item["to"],
        ))
        unsupported = sorted(self.unsupported.values(), key=lambda item: (
            item["path"].casefold(), item["lineno"] or 0, item["col_offset"], item["construct"],
        ))
        return {
            "nodes": nodes,
            "edges": edges,
            "scope_id": self.scope_id,
            "scope": self.scope["scope"],
            "scope_kind": self.scope["scope_kind"],
            "path": self.scope["path"],
            "unsupported": unsupported,
            "unsupported_total": len(unsupported),
            "truncated": self.truncated,
        }


def _build_graph(scopes: list[dict[str, Any]]) -> dict[str, Any]:
    all_nodes: list[dict[str, Any]] = []
    all_edges: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    unsupported_total = 0
    truncated = len(scopes) > _MAX_SCOPES
    selected = scopes[:_MAX_SCOPES]
    analyzed = 0
    for scope in selected:
        result = _ScopeGraphBuilder(scope).build()
        analyzed += 1
        all_nodes.extend(result["nodes"])
        all_edges.extend(result["edges"])
        unsupported_total += result["unsupported_total"]
        if len(unsupported) < _MAX_UNSUPPORTED_DETAILS:
            unsupported.extend(result["unsupported"][:_MAX_UNSUPPORTED_DETAILS - len(unsupported)])
        truncated = truncated or result["truncated"]
        if len(all_nodes) >= _MAX_NODES or len(all_edges) >= _MAX_EDGES:
            truncated = True
            break
    all_nodes = all_nodes[:_MAX_NODES]
    all_edges = all_edges[:_MAX_EDGES]
    return {
        "nodes": all_nodes,
        "edges": all_edges,
        "scope_total": len(scopes),
        "scopes_analyzed": analyzed,
        "unsupported_constructs": unsupported,
        "unsupported_constructs_total": unsupported_total,
        "unsupported_constructs_truncated": unsupported_total > len(unsupported),
        "graph_truncated": truncated,
    }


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


def _source_snapshot(scan_snapshot: str, function: str | None) -> str:
    raw = json.dumps({"source": scan_snapshot, "function": function or ""},
                     sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def control_flow_graph(ws: Any, *, path: str = ".", file_limit: int = 1500,
                       node_offset: int = 0, edge_offset: int = 0,
                       node_limit: int = 200, edge_limit: int = 400,
                       scope_offset: int = 0, scope_limit: int = 20,
                       unsupported_offset: int = 0, unsupported_limit: int = 100,
                       snapshot: str = "", function: str | None = None,
                       include_tests: bool = False,
                       include_generated: bool = False) -> tuple[bool, str]:
    try:
        from project_intelligence import _call_graph_scan

        file_limit, node_offset, edge_offset = int(file_limit), int(node_offset), int(edge_offset)
        node_limit, edge_limit = int(node_limit), int(edge_limit)
        scope_offset, scope_limit = int(scope_offset), int(scope_limit)
        unsupported_offset, unsupported_limit = int(unsupported_offset), int(unsupported_limit)
        if not 1 <= file_limit <= 5000:
            return False, "FEHLER: file_limit muss zwischen 1 und 5000 liegen."
        if min(node_offset, edge_offset, scope_offset, unsupported_offset) < 0:
            return False, "FEHLER: Pagination-Offsets muessen mindestens 0 sein."
        if not 1 <= node_limit <= 500 or not 1 <= edge_limit <= 500:
            return False, "FEHLER: node_limit und edge_limit muessen zwischen 1 und 500 liegen."
        if not 1 <= scope_limit <= _MAX_SCOPES:
            return False, f"FEHLER: scope_limit muss zwischen 1 und {_MAX_SCOPES} liegen."
        if not 1 <= unsupported_limit <= _MAX_UNSUPPORTED_DETAILS:
            return False, f"FEHLER: unsupported_limit muss zwischen 1 und {_MAX_UNSUPPORTED_DETAILS} liegen."
        if (node_offset or edge_offset or scope_offset or unsupported_offset) and not snapshot:
            return False, "FEHLER: snapshot ist fuer Folgeseiten erforderlich."
        if function is not None:
            if not isinstance(function, str) or not function.strip() or len(function) > 500:
                return False, "FEHLER: function muss ein nichtleerer Funktionsname mit maximal 500 Zeichen sein."
            function = function.strip()

        root = ws.resolve(path)
        if not root.exists() or not (root.is_dir() or root.is_file()):
            return False, "FEHLER: path muss ein vorhandenes Verzeichnis oder eine .py-Datei sein."
        include_tests = bool(include_tests)
        include_generated = bool(include_generated)
        scan = _call_graph_scan(ws, root, file_limit, include_tests, include_generated,
                                parse_sources=not bool(snapshot))
        current_snapshot = _source_snapshot(scan["snapshot"], function)
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False,
                "error": "snapshot_changed",
                "message": "Der Python-Quellbestand oder Funktionsfilter hat sich geaendert. Starte die CFG-Abfrage neu.",
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))

        inventory_key = (str(ws.root), ws.rel(root).replace("\\", "/"), file_limit,
                         include_tests, include_generated, scan["snapshot"])
        cache_key = (*inventory_key, function or "", scope_offset, scope_limit)
        graph = _cache_get(cache_key)
        if graph is None:
            scope_data = _scope_cache_get(inventory_key)
            all_scope_objects: list[dict[str, Any]] | None = None
            if scope_data is None:
                if not scan["ast_by_module"]:
                    scan = _call_graph_scan(ws, root, file_limit, include_tests, include_generated,
                                            parse_sources=True)
                    checked_snapshot = _source_snapshot(scan["snapshot"], function)
                    if snapshot and snapshot != checked_snapshot:
                        return False, json.dumps({
                            "success": False,
                            "error": "snapshot_changed",
                            "message": "Der Python-Quellbestand hat sich geaendert. Starte die CFG-Abfrage neu.",
                            "snapshot": checked_snapshot,
                        }, ensure_ascii=False, separators=(",", ":"))
                    current_snapshot = checked_snapshot
                all_scope_objects = _scope_inventory(scan)
                scope_metadata = _scope_metadata(all_scope_objects)
                scan_status = _scan_summary(scan)
                _scope_cache_put(inventory_key, scope_metadata, scan_status)
            else:
                scope_metadata = scope_data["scopes"]
                scan_status = scope_data["scan"]
            if function:
                exact = [scope for scope in scope_metadata if scope["scope"] == function]
                by_name = [scope for scope in scope_metadata
                           if scope["scope"].rsplit(".", 1)[-1] == function]
                matches = exact or by_name
                if not matches:
                    return False, json.dumps({
                        "success": False,
                        "error": "function_not_found",
                        "function": function,
                        "suggestions": [scope["scope"] for scope in scope_metadata
                                        if function.casefold() in scope["scope"].casefold()][:20],
                    }, ensure_ascii=False, separators=(",", ":"))
                if len(matches) > 1:
                    return False, json.dumps({
                        "success": False,
                        "error": "function_ambiguous",
                        "function": function,
                        "matches": [scope["scope"] for scope in matches[:50]],
                        "matches_truncated": len(matches) > 50,
                    }, ensure_ascii=False, separators=(",", ":"))
                scope_metadata = matches
            coverage_summary = _scope_coverage_summary(scope_metadata, scope_limit)
            if scope_offset > len(scope_metadata):
                return False, "FEHLER: scope_offset liegt ausserhalb des CFG-Scopeinventars."
            scope_page = scope_metadata[scope_offset:scope_offset + scope_limit]
            if all_scope_objects is not None:
                object_by_identity = {
                    (item["scope"], item["path"], item["definition_line"], item["scope_kind"]): item
                    for item in all_scope_objects
                }
                scopes = [object_by_identity[(item["scope"], item["path"],
                                               item["definition_line"], item["scope_kind"])]
                          for item in scope_page]
            else:
                scopes, restore_error = _restore_scope_page(ws, root, scan, scope_page)
                if restore_error:
                    return False, json.dumps({
                        "success": False,
                        "error": restore_error,
                        "message": "Quelltext aenderte sich beim Laden der angeforderten CFG-Scopes.",
                        "snapshot": current_snapshot,
                    }, ensure_ascii=False, separators=(",", ":"))
            graph = _build_graph(scopes)
            graph["scope_total"] = len(scope_metadata)
            graph["scope_offset"] = scope_offset
            graph["scope_limit"] = scope_limit
            graph["scopes"] = [scope["scope"] for scope in scope_page]
            graph["scopes_more"] = scope_offset + len(scope_page) < len(scope_metadata)
            graph["next_scope_offset"] = scope_offset + len(scope_page)
            graph["scan"] = scan_status
            graph["coverage_summary"] = coverage_summary
            graph["scan_complete"] = not (
                scan_status["discovery_truncated"] or scan_status["walk_errors"]
                or scan_status["scan_errors"] or scan_status["files_skipped_oversize"]
                or scan_status["files_skipped_budget"] or scan_status["files_skipped_module_name"]
            )
            _cache_put(cache_key, graph)

        nodes = graph["nodes"]
        edges = graph["edges"]
        unsupported = graph["unsupported_constructs"]
        if node_offset > len(nodes) or edge_offset > len(edges):
            return False, "FEHLER: Pagination-Offset liegt ausserhalb des CFG-Inventars."
        if unsupported_offset > len(unsupported):
            return False, "FEHLER: unsupported_offset liegt ausserhalb des gespeicherten CFG-Belegs."
        paged_nodes = nodes[node_offset:node_offset + node_limit]
        paged_edges = edges[edge_offset:edge_offset + edge_limit]
        paged_unsupported = unsupported[unsupported_offset:unsupported_offset + unsupported_limit]
        scan = graph["scan"]
        warnings = list(scan["scan_errors"])
        warnings.extend(scan["walk_errors"])
        if not scan["files_scanned"] and not scan["scan_errors"]:
            warnings.append("Im gewaehlten Pfad wurden keine auswertbaren Python-Dateien gefunden.")
        if scan["discovery_truncated"]:
            warnings.append("file_limit erreicht; nicht alle Python-Dateien wurden erfasst.")
        if scan["files_skipped_oversize"]:
            warnings.append("Dateien oberhalb des Dateigroessenlimits wurden ausgelassen.")
        if scan["files_skipped_budget"]:
            warnings.append("Das Gesamtbyte-Limit wurde erreicht; weitere Dateien wurden ausgelassen.")
        if graph["unsupported_constructs_total"]:
            warnings.append("Einige Python-Konstrukte sind als opaque dargestellt; ihre Kontrollflusskanten fehlen.")
        if graph["graph_truncated"]:
            warnings.append("CFG-Grenze fuer Scopes, Knoten oder Kanten erreicht; Inventar ist abgeschnitten.")
        warnings.append("Implizite Ausnahmen und Ausnahme-/finally-Routen sind nicht vollstaendig modelliert.")
        payload = {
            "success": True,
            "path": ws.rel(root).replace("\\", "/"),
            "provider": "Python AST structured-flow builder",
            "analysis_mode": "static_no_execution",
            "flow_semantics": "intraprocedural_structured_approximation",
            "exception_semantics": "explicit_raise_only; implicit exceptions and try/finally routing are not modeled",
            "snapshot": current_snapshot,
            "files_scanned": scan["files_scanned"],
            "bytes_read": scan["bytes_read"],
            "file_limit": file_limit,
            "function_filter": function,
            "include_tests": include_tests,
            "include_generated": include_generated,
            "scope_total": graph["scope_total"],
            "scopes_analyzed": graph["scopes_analyzed"],
            "scopes": graph["scopes"],
            "scope_offset": graph["scope_offset"],
            "scope_limit": graph["scope_limit"],
            "scopes_more": graph["scopes_more"],
            "next_scope_offset": graph["next_scope_offset"],
            "nodes_total": len(nodes),
            "nodes": paged_nodes,
            "node_offset": node_offset,
            "node_limit": node_limit,
            "nodes_more": node_offset + len(paged_nodes) < len(nodes),
            "next_node_offset": node_offset + len(paged_nodes),
            "edges_total": len(edges),
            "edges": paged_edges,
            "edge_offset": edge_offset,
            "edge_limit": edge_limit,
            "edges_more": edge_offset + len(paged_edges) < len(edges),
            "next_edge_offset": edge_offset + len(paged_edges),
            "unsupported_constructs_total": graph["unsupported_constructs_total"],
            "unsupported_constructs": paged_unsupported,
            "unsupported_constructs_offset": unsupported_offset,
            "unsupported_constructs_limit": unsupported_limit,
            "unsupported_constructs_more": unsupported_offset + len(paged_unsupported) < len(unsupported),
            "next_unsupported_offset": unsupported_offset + len(paged_unsupported),
            "unsupported_constructs_truncated": graph["unsupported_constructs_truncated"],
            "graph_truncated": graph["graph_truncated"],
            "files_skipped_parse": scan["files_skipped_parse"],
            "files_skipped_oversize": scan["files_skipped_oversize"],
            "files_skipped_budget": scan["files_skipped_budget"],
            "files_skipped_module_name": scan["files_skipped_module_name"],
            "scan_complete": graph["scan_complete"],
            "coverage_unsupported_constructs_total": graph["coverage_summary"]["unsupported_total"],
            "coverage_graph_truncated": graph["coverage_summary"]["truncated"],
            "coverage_complete": graph["scan_complete"] and scan["files_scanned"] > 0
                                and not graph["scopes_more"]
                                and not graph["coverage_summary"]["unsupported_total"]
                                and not graph["coverage_summary"]["truncated"]
                                and not graph["graph_truncated"],
            "scope_discovery_complete": graph["scan_complete"],
            "coverage_warnings": warnings,
            "excluded_directories": scan["excluded_directories"],
            "evidence_basis": "Python source was decoded and parsed with ast; graph edges were built from syntax without importing or executing code.",
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        return False, f"FEHLER: Control-Flow-Graph fehlgeschlagen: {type(exc).__name__}: {exc}"
