from __future__ import annotations

import ast
import difflib
import hashlib
import json
import re
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import Any

from tools import ToolError, Workspace


_LANGUAGES = {
    ".py": "python", ".pyi": "python", ".js": "javascript", ".jsx": "javascript",
    ".mjs": "javascript", ".cjs": "javascript", ".ts": "typescript", ".tsx": "tsx",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hxx": "cpp", ".cs": "csharp", ".rs": "rust", ".go": "go",
    ".java": "java", ".php": "php", ".rb": "ruby", ".swift": "swift",
    ".kt": "kotlin", ".kts": "kotlin", ".dart": "dart", ".zig": "zig",
    ".lua": "lua", ".scala": "scala",
}
_FUNCTION_NODES = {
    "function_definition", "function_declaration", "function_item",
    "function_signature_item", "method_definition", "method_declaration",
    "constructor_declaration", "local_function_statement", "singleton_method",
    "method", "arrow_function", "function_expression", "generator_function_declaration",
}
_SCOPE_NODES = {
    "class_definition", "class_declaration", "class_specifier", "struct_specifier",
    "interface_declaration", "impl_item", "trait_item", "namespace_definition",
    "enum_declaration", "module_definition", "mod_item", "module",
}
_IDENTIFIER_NODES = {
    "identifier", "field_identifier", "type_identifier", "property_identifier",
    "simple_identifier", "name", "constant",
}
_CALL_NODES = {
    "call", "call_expression", "invocation_expression", "method_invocation",
    "function_call_expression",
}
_MAX_FILE_BYTES = 16_000_000
_MAX_TOTAL_SOURCE_BYTES = 128_000_000
_MAX_FILES_SCANNED = 10_000
_MAX_BODY_CHARS = 6_000
_TOTAL_SOURCE_CHARS = 6_000
_TOTAL_TOOL_CHARS = 8_200
_MAX_AST_NODES = 100_000
_PARSE_CACHE_MAX_FILES = 128
_PARSE_CACHE_MAX_SOURCE_BYTES = 8_000_000
_PARSE_CACHE: OrderedDict[str, tuple[tuple[int, bytes, str], Any, bytes, int]] = OrderedDict()
_PARSE_CACHE_BYTES = 0
_PARSE_CACHE_LOCK = threading.RLock()
_FILE_SYMBOL_CACHE: OrderedDict[str, tuple[tuple[int, bytes, str], dict[str, Any], int]] = OrderedDict()
_FILE_SYMBOL_CACHE_BYTES = 0
_FILE_SYMBOL_CACHE_MAX_FILES = 2_000
_FILE_SYMBOL_CACHE_MAX_BYTES = 32_000_000
_FILE_SYMBOL_CACHE_LOCK = threading.RLock()
_CODE_INDEX_CACHE: OrderedDict[tuple[Any, ...], tuple[dict[str, Any], int]] = OrderedDict()
_CODE_INDEX_CACHE_BYTES = 0
_CODE_INDEX_CACHE_MAX_BYTES = 32_000_000
_CODE_INDEX_CACHE_LOCK = threading.RLock()


@lru_cache(maxsize=32)
def _parser(language: str):
    from tree_sitter_language_pack import get_parser

    return get_parser(language)


def _cached_parse(file_path: Any, language: str, source: bytes, stat: Any):
    global _PARSE_CACHE_BYTES
    key = str(file_path.resolve())
    fingerprint = (int(stat.st_size), hashlib.sha256(source).digest(), language)
    previous = None
    with _PARSE_CACHE_LOCK:
        cached = _PARSE_CACHE.get(key)
        if cached is not None and cached[0] == fingerprint:
            _PARSE_CACHE.move_to_end(key)
            return cached[1]
        if cached is not None and cached[0][2] == language:
            previous = cached

    parser = _parser(language)
    tree = None
    if previous is not None:
        previous_tree, previous_source = previous[1], previous[2]
        try:
            edited_tree = previous_tree.copy()
            prefix = 0
            shared = min(len(previous_source), len(source))
            while prefix < shared and previous_source[prefix] == source[prefix]:
                prefix += 1
            suffix = 0
            while (suffix < len(previous_source) - prefix
                   and suffix < len(source) - prefix
                   and previous_source[-suffix - 1] == source[-suffix - 1]):
                suffix += 1
            old_end = len(previous_source) - suffix
            new_end = len(source) - suffix

            def point_at(data: bytes, offset: int) -> tuple[int, int]:
                row = data.count(b"\n", 0, offset)
                line_start = data.rfind(b"\n", 0, offset) + 1
                return row, offset - line_start

            edited_tree.edit(
                start_byte=prefix, old_end_byte=old_end, new_end_byte=new_end,
                start_point=point_at(previous_source, prefix),
                old_end_point=point_at(previous_source, old_end),
                new_end_point=point_at(source, new_end),
            )
            tree = parser.parse(source, edited_tree)
        except (AttributeError, TypeError, ValueError):
            tree = None
    if tree is None:
        tree = parser.parse(source)
    if len(source) > _PARSE_CACHE_MAX_SOURCE_BYTES:
        with _PARSE_CACHE_LOCK:
            stale = _PARSE_CACHE.pop(key, None)
            if stale is not None:
                _PARSE_CACHE_BYTES -= stale[3]
        return tree

    cache_weight = len(source) * 2
    with _PARSE_CACHE_LOCK:
        previous = _PARSE_CACHE.pop(key, None)
        if previous is not None:
            _PARSE_CACHE_BYTES -= previous[3]
        _PARSE_CACHE[key] = (fingerprint, tree, source, cache_weight)
        _PARSE_CACHE_BYTES += cache_weight
        while (_PARSE_CACHE and
               (len(_PARSE_CACHE) > _PARSE_CACHE_MAX_FILES
                or _PARSE_CACHE_BYTES > _PARSE_CACHE_MAX_SOURCE_BYTES)):
            _old_key, _old_value = _PARSE_CACHE.popitem(last=False)
            _PARSE_CACHE_BYTES -= _old_value[3]
    return tree


def _get_file_symbols(file_path: Any, fingerprint: tuple[int, bytes, str]) -> dict[str, Any] | None:
    key = str(file_path.resolve()).casefold()
    with _FILE_SYMBOL_CACHE_LOCK:
        cached = _FILE_SYMBOL_CACHE.get(key)
        if cached is None or cached[0] != fingerprint:
            return None
        _FILE_SYMBOL_CACHE.move_to_end(key)
        return cached[1]


def _store_file_symbols(
    file_path: Any, fingerprint: tuple[int, bytes, str], value: dict[str, Any],
) -> None:
    global _FILE_SYMBOL_CACHE_BYTES
    try:
        weight = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, MemoryError):
        return
    if not weight or weight > _FILE_SYMBOL_CACHE_MAX_BYTES:
        return
    key = str(file_path.resolve()).casefold()
    with _FILE_SYMBOL_CACHE_LOCK:
        previous = _FILE_SYMBOL_CACHE.pop(key, None)
        if previous is not None:
            _FILE_SYMBOL_CACHE_BYTES -= previous[2]
        _FILE_SYMBOL_CACHE[key] = (fingerprint, value, weight)
        _FILE_SYMBOL_CACHE_BYTES += weight
        while (_FILE_SYMBOL_CACHE
               and (len(_FILE_SYMBOL_CACHE) > _FILE_SYMBOL_CACHE_MAX_FILES
                    or _FILE_SYMBOL_CACHE_BYTES > _FILE_SYMBOL_CACHE_MAX_BYTES)):
            _old_key, (_old_fingerprint, _old_value, old_weight) = _FILE_SYMBOL_CACHE.popitem(last=False)
            _FILE_SYMBOL_CACHE_BYTES -= old_weight


def _code_index_cache_key(root: Any, relative_root: str, snapshot: str) -> tuple[Any, ...]:
    return (
        str(root.resolve()).casefold(), relative_root.casefold(), snapshot,
        _MAX_FILE_BYTES, _MAX_TOTAL_SOURCE_BYTES, _MAX_FILES_SCANNED,
    )


def _get_code_index_cache(key: tuple[Any, ...]) -> dict[str, Any] | None:
    with _CODE_INDEX_CACHE_LOCK:
        cached = _CODE_INDEX_CACHE.get(key)
        if cached is None:
            return None
        _CODE_INDEX_CACHE.move_to_end(key)
        return cached[0]


def _store_code_index_cache(key: tuple[Any, ...], value: dict[str, Any]) -> None:
    global _CODE_INDEX_CACHE_BYTES
    try:
        weight = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, MemoryError):
        return
    if not weight or weight > _CODE_INDEX_CACHE_MAX_BYTES:
        return
    with _CODE_INDEX_CACHE_LOCK:
        previous = _CODE_INDEX_CACHE.pop(key, None)
        if previous is not None:
            _CODE_INDEX_CACHE_BYTES -= previous[1]
        _CODE_INDEX_CACHE[key] = (value, weight)
        _CODE_INDEX_CACHE_BYTES += weight
        while (_CODE_INDEX_CACHE
               and _CODE_INDEX_CACHE_BYTES > _CODE_INDEX_CACHE_MAX_BYTES):
            _old_key, (_old_value, old_weight) = _CODE_INDEX_CACHE.popitem(last=False)
            _CODE_INDEX_CACHE_BYTES -= old_weight


def _text(node: Any, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _name_node(node: Any) -> Any:
    named = node.child_by_field_name("name")
    if named is not None:
        return named
    if node.type in {"arrow_function", "function_expression"}:
        parent = node.parent
        if parent is not None and parent.type in {"variable_declarator", "function_declarator"}:
            named = parent.child_by_field_name("name")
            if named is not None:
                return named
    declarator = node.child_by_field_name("declarator")
    for _ in range(8):
        if declarator is None:
            break
        named = declarator.child_by_field_name("name")
        if named is not None:
            return named
        if declarator.type in {
            "identifier", "field_identifier", "operator_name", "qualified_identifier",
            "template_function", "destructor_name",
        }:
            return declarator
        declarator = declarator.child_by_field_name("declarator")
    return None


def _scope_name(node: Any, source: bytes) -> str:
    field = "type" if node.type == "impl_item" else "name"
    return _text(node.child_by_field_name(field), source).strip()


def _qualified_name(node: Any, source: bytes) -> tuple[str, str]:
    name = _text(_name_node(node), source).strip()
    if not name:
        return "", ""
    scopes = []
    parent = node.parent
    while parent is not None:
        if parent.type in _SCOPE_NODES:
            scope = _scope_name(parent, source)
            if scope:
                scopes.append(scope)
        parent = parent.parent
    scopes.reverse()
    return name, ".".join([*scopes, name])


def _matches(query: str, name: str, qualified: str, mode: str) -> bool:
    if query in {"", "*"}:
        return True
    normalized_query = query.replace("::", ".")
    needle = normalized_query.casefold()
    normalized_name = name.replace("::", ".")
    normalized_qualified = qualified.replace("::", ".")
    if mode == "contains":
        return needle in normalized_name.casefold() or needle in normalized_qualified.casefold()
    return normalized_query in {normalized_name, normalized_qualified}


def _fuzzy_symbol_score(query: str, candidate: str) -> float:
    normalize = lambda value: re.sub(r"[^\w]", "", value.casefold())
    left, right = normalize(query), normalize(candidate)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    gram_size = 3 if min(len(left), len(right)) >= 3 else 2 if min(len(left), len(right)) == 2 else 1
    left_grams = {left[index:index + gram_size] for index in range(len(left) - gram_size + 1)}
    right_grams = {right[index:index + gram_size] for index in range(len(right) - gram_size + 1)}
    overlap = len(left_grams & right_grams) / max(1, len(left_grams | right_grams))
    sequence = 0.0
    if len(left) * len(right) <= 1024:
        sequence = difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()
    return max(sequence, overlap)


def _reference_kind(node: Any) -> str:
    parent = node.parent
    while parent is not None:
        if parent.type in _CALL_NODES:
            for field in ("function", "name", "method"):
                callee = parent.child_by_field_name(field)
                if (callee is not None and callee.start_byte <= node.start_byte
                        and node.end_byte <= callee.end_byte):
                    return "call"
        parent = parent.parent
    return "identifier"


def _reference_scope(node: Any, source: bytes) -> tuple[str, str]:
    parent = node.parent
    function_name = ""
    scopes: list[str] = []
    while parent is not None:
        if parent.type in _FUNCTION_NODES and not function_name:
            function_name = _qualified_name(parent, source)[1]
        if parent.type in _SCOPE_NODES:
            scope_name = _scope_name(parent, source)
            if scope_name:
                scopes.append(scope_name)
        parent = parent.parent
    scopes.reverse()
    return function_name, ".".join(scopes)


def _definition_kind(node: Any) -> str:
    name = node.type.casefold()
    if "class" in name:
        return "class"
    if "interface" in name:
        return "interface"
    if "struct" in name:
        return "struct"
    if "enum" in name:
        return "enum"
    if "trait" in name:
        return "trait"
    if "module" in name or name in {"mod_item", "namespace_definition"}:
        return "module"
    if "function" in name or "method" in name or "constructor" in name:
        return "function"
    return "symbol"


def _python_exports(source: bytes) -> tuple[set[str] | None, str]:
    if len(source) > 1_000_000:
        return None, "unavailable"
    try:
        tree = ast.parse(source.decode("utf-8"))
    except (SyntaxError, UnicodeDecodeError, RecursionError, MemoryError):
        return None, "unavailable"
    for statement in tree.body:
        value = None
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in statement.targets
        ):
            value = statement.value
        elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.target.id == "__all__":
            value = statement.value
        if value is None:
            continue
        try:
            exported = ast.literal_eval(value)
        except (ValueError, TypeError, MemoryError, RecursionError):
            return None, "dynamic"
        if isinstance(exported, (list, tuple, set)) and all(isinstance(item, str) for item in exported):
            return set(exported), "explicit"
        return None, "dynamic"
    return None, "absent"


def _symbol_visibility(node: Any, source: bytes, language: str, path: str,
                       python_exports: set[str] | None,
                       python_export_state: str = "absent") -> tuple[str, str]:
    name = _text(_name_node(node), source).strip()
    if language == "python":
        parent = node.parent
        class_name = ""
        while parent is not None and parent.type != "module":
            if parent.type in _FUNCTION_NODES:
                return "internal", "nested_python_definition"
            if parent.type == "class_definition":
                class_name = _text(_name_node(parent), source).strip()
                break
            parent = parent.parent
        if class_name:
            if python_export_state == "dynamic":
                return "unknown", "dynamic_python___all__"
            if python_export_state == "unavailable":
                return "unknown", "python_export_list_unavailable"
            class_is_public = class_name in python_exports if python_export_state == "explicit" else not class_name.startswith("_")
            if class_is_public and name and not name.startswith("_"):
                return "public", "python_member_convention"
            return "internal", "python_member_convention"
        if parent is not None and parent.type != "module":
            return "internal", "nested_python_definition"
        if python_export_state == "dynamic":
            return "unknown", "dynamic_python___all__"
        if python_export_state == "unavailable":
            return "unknown", "python_export_list_unavailable"
        if python_export_state == "explicit":
            return ("public", "python___all__") if name in python_exports else ("internal", "python___all__")
        if name.startswith("_"):
            return "internal", "python_leading_underscore"
        return "public", "python_convention"

    if language in {"javascript", "typescript", "tsx"}:
        name_node = _name_node(node)
        prefix = source[node.start_byte:name_node.start_byte].decode(
            "utf-8", errors="replace",
        ) if name_node is not None else ""
        if name.startswith("#") or re.search(r"\b(?:private|protected)\b", prefix):
            return "internal", "access_modifier"
        if node.parent is not None and node.parent.type == "export_statement":
            return "public", "explicit_export"
        parent = node.parent
        nested_function = False
        while parent is not None and parent.type != "program":
            if parent.type in _FUNCTION_NODES:
                nested_function = True
            if parent.type in {"class_declaration", "class"} and parent.parent is not None and parent.parent.type == "export_statement":
                if nested_function:
                    return "unknown", "nested_local_definition"
                return "public", "explicit_export"
            parent = parent.parent
        return "unknown", "no_explicit_export"

    if language == "go":
        if name[:1].isupper():
            return "public", "go_exported_name"
        return "internal", "go_unexported_name"

    if language == "rust":
        visibility = next((child for child in node.children
                           if child.type == "visibility_modifier"), None)
        if visibility is not None:
            modifier = _text(visibility, source).strip()
            if modifier == "pub":
                return "public", "rust_pub_modifier"
            return "internal", "rust_restricted_pub_modifier"
        return "internal", "rust_no_pub_modifier"

    if language in {"java", "csharp"}:
        name_node = _name_node(node)
        prefix = source[node.start_byte:name_node.start_byte].decode(
            "utf-8", errors="replace",
        ) if name_node is not None else ""
        if re.search(r"\b(?:public|protected)\b", prefix):
            return "public", "access_modifier"
        if re.search(r"\bprivate\b", prefix):
            return "internal", "access_modifier"
        return "unknown", "implicit_access_modifier"

    if language in {"c", "cpp"} and Path(path).suffix.casefold() in {".h", ".hpp", ".hxx"}:
        return "public_candidate", "header_declaration"
    return "unknown", "visibility_not_resolved"


def find_symbol(
    workspace: Workspace,
    name: str,
    path: str = ".",
    match_mode: str = "exact",
    offset: int = 0,
    limit: int = 5,
    body_chars: int = 1600,
    body_offset: int = 0,
    include_references: bool = False,
    reference_offset: int = 0,
    reference_limit: int = 5,
    include_types: bool = False,
) -> str:
    """Find source function/method definitions and return bounded evidence."""
    query = str(name or "").strip()
    mode = str(match_mode or "exact").strip().casefold()
    try:
        offset = max(0, int(offset))
        limit = min(20, max(1, int(limit)))
        body_chars = min(_MAX_BODY_CHARS, max(128, int(body_chars)))
        body_offset = max(0, int(body_offset))
        reference_offset = max(0, int(reference_offset))
        reference_limit = min(10, max(1, int(reference_limit)))
        include_types = bool(include_types)
    except (TypeError, ValueError):
        return json.dumps({"success": False, "error_code": "invalid_limit"})
    if mode not in {"exact", "contains"}:
        return json.dumps({"success": False, "error_code": "invalid_match_mode"})
    if include_references and (mode != "exact" or not query or query == "*"):
        return json.dumps({"success": False, "error_code": "references_require_exact_name"})
    reference_query = query.rsplit(".", 1)[-1]

    try:
        target = workspace.resolve(path)
    except (ToolError, ValueError) as exc:
        return json.dumps({"success": False, "error_code": "invalid_path", "error": str(exc)[:300]})
    if not target.exists():
        return json.dumps({"success": False, "error_code": "missing_path", "path": str(path)})
    scan_truncated = False
    if target.is_file():
        candidates = [target]
    elif target.is_dir():
        candidates = []
        visited_entries = 0
        for item in workspace.rglob("*", base=target):
            visited_entries += 1
            if visited_entries > _MAX_FILES_SCANNED * 5:
                scan_truncated = True
                break
            if item.is_file() and item.suffix.casefold() in _LANGUAGES:
                candidates.append(item)
                if len(candidates) > _MAX_FILES_SCANNED:
                    scan_truncated = True
                    candidates.pop()
                    break
    else:
        return json.dumps({"success": False, "error_code": "not_a_file_or_directory"})

    supported = (
        candidates if not target.is_file() or target.suffix.casefold() in _LANGUAGES
        else []
    )
    if target.is_file() and not supported:
        return json.dumps({
            "success": False, "error_code": "unsupported_extension",
            "path": workspace.rel(target),
        }, ensure_ascii=False)
    if not supported:
        return json.dumps({
            "success": False, "error_code": "no_supported_source_files",
            "path": workspace.rel(target),
            "supported_extensions": sorted(_LANGUAGES),
        }, ensure_ascii=False)

    matches: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []
    match_count = 0
    reference_count = 0
    files_scanned = 0
    skipped_large = 0
    skipped_large_files: list[dict[str, Any]] = []
    skipped_byte_budget = 0
    unreadable_files = 0
    parse_errors: list[dict[str, str]] = []
    parser_unavailable: list[str] = []
    parse_error_count = 0
    parser_unavailable_count = 0
    source_budget = _TOTAL_SOURCE_CHARS // 2 if include_references else _TOTAL_SOURCE_CHARS
    metadata_budget = _TOTAL_TOOL_CHARS
    source_bytes_scanned = 0

    for file_path in supported:
        if files_scanned >= _MAX_FILES_SCANNED:
            scan_truncated = True
            break
        try:
            file_stat = file_path.stat()
            file_size = file_stat.st_size
            if file_size > _MAX_FILE_BYTES:
                skipped_large += 1
                if len(skipped_large_files) < 8:
                    skipped_large_files.append({
                        "path": workspace.rel(file_path),
                        "size_bytes": file_size,
                        "max_bytes": _MAX_FILE_BYTES,
                    })
                continue
            if source_bytes_scanned + file_size > _MAX_TOTAL_SOURCE_BYTES:
                skipped_byte_budget += 1
                continue
            total_remaining = _MAX_TOTAL_SOURCE_BYTES - source_bytes_scanned
            read_limit = min(_MAX_FILE_BYTES, total_remaining)
            with file_path.open("rb") as handle:
                source = handle.read(read_limit + 1)
        except OSError:
            unreadable_files += 1
            continue
        if len(source) > _MAX_FILE_BYTES:
            skipped_large += 1
            if len(skipped_large_files) < 8:
                try:
                    current_size = file_path.stat().st_size
                except OSError:
                    current_size = 0
                skipped_large_files.append({
                    "path": workspace.rel(file_path),
                    "size_bytes": max(file_size, current_size, len(source)),
                    "max_bytes": _MAX_FILE_BYTES,
                })
            continue
        if source_bytes_scanned + len(source) > _MAX_TOTAL_SOURCE_BYTES:
            skipped_byte_budget += 1
            continue
        source_bytes_scanned += len(source)
        files_scanned += 1
        language = _LANGUAGES[file_path.suffix.casefold()]
        try:
            tree = _cached_parse(file_path, language, source, file_stat)
        except Exception as exc:
            parser_unavailable_count += 1
            if len(parser_unavailable) < 8:
                parser_unavailable.append(f"{language}: {type(exc).__name__}")
            continue
        if tree.root_node.has_error:
            parse_error_count += 1
            if len(parse_errors) < 8:
                parse_errors.append({"path": workspace.rel(file_path), "language": language})
        stack = [tree.root_node]
        definition_name_spans: set[tuple[int, int]] = set()
        source_lines = (
            source.decode("utf-8", errors="replace").splitlines()
            if include_references or include_types else []
        )
        while stack:
            node = stack.pop()
            stack.extend(reversed(node.children))
            if node.type == "variable_declarator":
                value = node.child_by_field_name("value")
                declared_name = node.child_by_field_name("name")
                if value is not None and value.type in _FUNCTION_NODES and declared_name is not None:
                    definition_name_spans.add((declared_name.start_byte, declared_name.end_byte))
            if node.type in _FUNCTION_NODES:
                name_node = _name_node(node)
                if name_node is not None:
                    definition_name_spans.add((name_node.start_byte, name_node.end_byte))
                simple_name, qualified_name = _qualified_name(node, source)
                if _matches(query, simple_name, qualified_name, mode):
                    match_count += 1
                    if match_count > offset and len(matches) < limit:
                        body = node.child_by_field_name("body")
                        signature_end = body.start_byte if body is not None else node.end_byte
                        signature = source[node.start_byte:signature_end].decode(
                            "utf-8", errors="replace",
                        ).strip()
                        if len(signature) > 500:
                            signature = signature[:497] + "..."
                        full_source = _text(node, source)
                        function_char_offset = len(
                            source[:node.start_byte].decode("utf-8", errors="replace")
                        )
                        source_room = min(body_chars, max(0, source_budget))
                        excerpt = full_source[body_offset:body_offset + source_room]
                        truncated = body_offset + len(excerpt) < len(full_source)
                        excerpt_content_chars = len(excerpt)
                        if truncated and source_room >= 16:
                            marker = "\n... source truncated ..."
                            excerpt_content_chars = max(0, source_room - len(marker))
                            excerpt = full_source[body_offset:body_offset + excerpt_content_chars] + marker
                        source_budget -= len(excerpt)
                        matches.append({
                            "name": simple_name,
                            "qualified_name": qualified_name,
                            "path": workspace.rel(file_path),
                            "language": language,
                            "start_line": int(node.start_point.row) + 1,
                            "end_line": int(node.end_point.row) + 1,
                            "signature": signature,
                            "source": excerpt,
                            "source_truncated": truncated,
                            "kind": _definition_kind(node),
                            "function_char_offset": function_char_offset,
                            "function_char_length": len(full_source),
                            "body_offset": body_offset,
                            "next_body_offset": (
                                body_offset + excerpt_content_chars if truncated else None
                            ),
                            "next_char_offset": (
                                function_char_offset + body_offset + excerpt_content_chars
                                if truncated else None
                            ),
                        })
                        metadata_budget -= (
                            len(signature) + len(qualified_name)
                            + len(workspace.rel(file_path)) + 220
                        )
            elif node.type in _SCOPE_NODES:
                name_node = node.child_by_field_name("name")
                if name_node is None and node.type == "impl_item":
                    name_node = node.child_by_field_name("type")
                simple_name = _text(name_node, source).strip()
                if simple_name:
                    definition_name_spans.add((name_node.start_byte, name_node.end_byte))
                    qualified_name = _qualified_name(node, source)[1] or simple_name
                    if include_types and _matches(query, simple_name, qualified_name, mode):
                        match_count += 1
                        if match_count > offset and len(matches) < limit:
                            row = int(node.start_point.row)
                            signature = source_lines[row].strip()[:300] if row < len(source_lines) else simple_name
                            matches.append({
                                "name": simple_name,
                                "qualified_name": qualified_name,
                                "path": workspace.rel(file_path),
                                "language": language,
                                "start_line": row + 1,
                                "end_line": int(node.end_point.row) + 1,
                                "signature": signature,
                                "kind": _definition_kind(node),
                                "source": "",
                                "source_truncated": False,
                                "function_char_offset": 0,
                                "function_char_length": 0,
                                "next_char_offset": None,
                            })
                            metadata_budget -= len(signature) + len(qualified_name) + len(workspace.rel(file_path)) + 180
            if (include_references and node.type in _IDENTIFIER_NODES
                    and _text(node, source) == reference_query
                    and (node.start_byte, node.end_byte) not in definition_name_spans):
                reference_count += 1
                if (reference_count > reference_offset
                        and len(references) < reference_limit):
                    row = int(node.start_point.row)
                    line = source_lines[row] if row < len(source_lines) else ""
                    function_scope, lexical_scope = _reference_scope(node, source)
                    references.append({
                        "path": workspace.rel(file_path),
                        "line": row + 1,
                        "kind": _reference_kind(node),
                        "enclosing_function": function_scope or None,
                        "lexical_scope": lexical_scope or None,
                        "text": line[:180],
                        "resolution": "lexical; not type- or overload-resolved",
                    })
                    metadata_budget -= len(line[:180]) + len(workspace.rel(file_path)) + 180
            if metadata_budget <= 0:
                scan_truncated = True
                break
        if scan_truncated:
            break

    coverage_complete = not (
        scan_truncated or skipped_large or skipped_byte_budget or unreadable_files
        or parser_unavailable_count or parse_error_count
    )
    # `more` advertises a page that is known to contain additional matches.
    # Incomplete coverage is reported separately; setting `more` for an
    # incomplete scan can make callers repeat the same offset forever.
    more = match_count > offset + len(matches)
    result = {
        "success": True,
        "query": query,
        "match_mode": mode,
        "matches": matches,
        "matches_total": match_count if coverage_complete else None,
        "offset": offset,
        "next_offset": offset + len(matches),
        "more": more,
        "scan_complete": coverage_complete,
        "files_scanned": files_scanned,
        "supported_files": len(supported),
        "files_skipped_large": skipped_large,
        "skipped_large_files": skipped_large_files,
        "skipped_large_files_omitted": max(0, skipped_large - len(skipped_large_files)),
        "files_skipped_byte_budget": skipped_byte_budget,
        "unreadable_files": unreadable_files,
        "source_bytes_scanned": source_bytes_scanned,
        "parse_error_files": parse_error_count,
        "unavailable_parser_files": parser_unavailable_count,
        "parser_unavailable": parser_unavailable,
        "parse_errors": parse_errors,
    }
    if include_references:
        result.update({
            "references": references,
            "references_total": reference_count if coverage_complete else None,
            "reference_offset": reference_offset,
            "next_reference_offset": reference_offset + len(references),
            "references_more": reference_count > reference_offset + len(references),
            "references_complete": coverage_complete,
        })
    encoded = json.dumps(result, ensure_ascii=False)
    if len(encoded) > _TOTAL_TOOL_CHARS:
        result["result_truncated"] = True
        if include_references:
            while len(result["references"]) > 1 and len(encoded) > _TOTAL_TOOL_CHARS:
                result["references"].pop()
                result["next_reference_offset"] = reference_offset + len(result["references"])
                result["references_more"] = (
                    reference_count > result["next_reference_offset"]
                )
                encoded = json.dumps(result, ensure_ascii=False)
        for source_limit in (512, 256, 128):
            if len(encoded) <= _TOTAL_TOOL_CHARS:
                break
            for match in result["matches"]:
                source_text = str(match.get("source") or "")
                if len(source_text) <= source_limit:
                    continue
                marker = "\n... source truncated ..."
                content_limit = max(0, source_limit - len(marker))
                match["source"] = source_text[:content_limit] + marker
                match["source_truncated"] = True
                match["next_char_offset"] = (
                    int(match.get("function_char_offset") or 0) + content_limit
                )
            encoded = json.dumps(result, ensure_ascii=False)
        while len(result["matches"]) > 1 and len(encoded) > _TOTAL_TOOL_CHARS:
            result["matches"].pop()
            result["next_offset"] = offset + len(result["matches"])
            result["more"] = match_count > result["next_offset"]
            encoded = json.dumps(result, ensure_ascii=False)
        if len(encoded) > _TOTAL_TOOL_CHARS:
            return json.dumps({
                "success": False,
                "error_code": "result_exceeds_output_budget",
                "max_chars": _TOTAL_TOOL_CHARS,
                "recommendation": "Reduce body_chars or reference_limit, or narrow the search path.",
            }, ensure_ascii=False)
    return encoded


def code_index(
    workspace: Workspace, path: str = ".", offset: int = 0, limit: int = 100,
    snapshot: str = "", detail: str = "full", fuzzy_query: str = "",
    fuzzy_min_score: float = 0.45,
) -> str:
    """Return a stable, paginated Tree-sitter inventory of source definitions."""
    try:
        offset = int(offset)
        limit = int(limit)
    except (TypeError, ValueError):
        return json.dumps({"success": False, "error_code": "invalid_pagination"})
    if offset < 0 or not 1 <= limit <= 200:
        return json.dumps({"success": False, "error_code": "invalid_pagination"})
    detail = str(detail or "full").strip().casefold()
    if detail not in {"full", "compact"}:
        return json.dumps({"success": False, "error_code": "invalid_detail_mode"})
    fuzzy_query = str(fuzzy_query or "").strip()
    try:
        if isinstance(fuzzy_min_score, bool):
            raise ValueError
        fuzzy_min_score = float(fuzzy_min_score)
    except (TypeError, ValueError):
        return json.dumps({"success": False, "error_code": "invalid_fuzzy_threshold"})
    if not 0.0 < fuzzy_min_score <= 1.0 or len(fuzzy_query) > 256:
        return json.dumps({"success": False, "error_code": "invalid_fuzzy_query"})
    if offset and not snapshot:
        return json.dumps({
            "success": False, "error_code": "snapshot_required",
            "message": "Folgeseiten benoetigen den snapshot der ersten Seite.",
        }, ensure_ascii=False)
    try:
        target = workspace.resolve(path)
    except (ToolError, ValueError) as exc:
        return json.dumps({"success": False, "error_code": "invalid_path", "error": str(exc)[:300]})
    if not target.is_dir():
        return json.dumps({"success": False, "error_code": "not_a_directory"})

    digest = hashlib.sha256()
    digest.update(str(workspace.root.resolve()).casefold().encode("utf-8", errors="replace"))
    digest.update(b"\0")
    if fuzzy_query:
        digest.update(b"fuzzy-query\0")
        digest.update(fuzzy_query.casefold().encode("utf-8", errors="replace"))
        digest.update(b"\0")
        digest.update(fuzzy_min_score.hex().encode("ascii"))
        digest.update(b"\0")
    try:
        relative_root = workspace.rel(target)
        digest.update(relative_root.casefold().encode("utf-8", errors="replace"))
        digest.update(b"\0")
    except (OSError, ToolError, ValueError):
        return json.dumps({"success": False, "error_code": "invalid_path"})
    cache_key = _code_index_cache_key(workspace.root, relative_root, snapshot) if snapshot else None
    cached_index = _get_code_index_cache(cache_key) if offset and cache_key else None

    symbols: list[dict[str, Any]] = []
    incomplete_reasons: list[str] = []
    file_issues: list[dict[str, str]] = []
    file_issue_count = 0
    parse_errors: list[dict[str, str]] = []
    parser_unavailable: list[dict[str, str]] = []
    files_scanned = 0
    supported_files = 0
    source_bytes_scanned = 0
    visited_entries = 0
    files_reused = 0
    files_reindexed = 0

    def note_file_issue(file_path: Any, reason: str) -> None:
        nonlocal file_issue_count
        file_issue_count += 1
        if len(file_issues) < 20:
            try:
                relative = workspace.rel(file_path).replace("\\", "/")
            except (OSError, ToolError, ValueError):
                relative = "<unavailable>"
            file_issues.append({"path": relative, "reason": reason})

    try:
        candidates = workspace.rglob("*", base=target)
        for file_path in candidates:
            visited_entries += 1
            if visited_entries > _MAX_FILES_SCANNED * 5:
                incomplete_reasons.append("entry_limit")
                break
            if not file_path.is_file() or file_path.suffix.casefold() not in _LANGUAGES:
                continue
            supported_files += 1
            if files_scanned >= _MAX_FILES_SCANNED:
                incomplete_reasons.append("file_limit")
                note_file_issue(file_path, "file_limit")
                break
            try:
                file_stat = file_path.stat()
                if file_stat.st_size > _MAX_FILE_BYTES:
                    incomplete_reasons.append("large_file")
                    note_file_issue(file_path, "large_file")
                    digest.update(workspace.rel(file_path).casefold().encode("utf-8", errors="replace"))
                    digest.update(b"\0large\0")
                    continue
                if source_bytes_scanned + file_stat.st_size > _MAX_TOTAL_SOURCE_BYTES:
                    incomplete_reasons.append("byte_limit")
                    note_file_issue(file_path, "byte_limit")
                    break
                with file_path.open("rb") as handle:
                    source = handle.read(_MAX_FILE_BYTES + 1)
            except OSError:
                incomplete_reasons.append("unreadable_file")
                note_file_issue(file_path, "unreadable_file")
                digest.update(workspace.rel(file_path).casefold().encode("utf-8", errors="replace"))
                digest.update(b"\0unreadable\0")
                continue
            if len(source) > _MAX_FILE_BYTES:
                incomplete_reasons.append("large_file")
                note_file_issue(file_path, "large_file")
                continue
            source_bytes_scanned += len(source)
            files_scanned += 1
            relative = workspace.rel(file_path).replace("\\", "/")
            language = _LANGUAGES[file_path.suffix.casefold()]
            content_fingerprint = hashlib.sha256(source).digest()
            digest.update(relative.casefold().encode("utf-8", errors="replace"))
            digest.update(b"\0")
            digest.update(content_fingerprint)
            if cached_index is not None:
                continue
            fingerprint = (len(source), content_fingerprint, language)
            file_cache = _get_file_symbols(file_path, fingerprint)
            if file_cache is not None:
                files_reused += 1
                symbols.extend(file_cache["symbols"])
                if file_cache.get("parse_error"):
                    incomplete_reasons.append("parse_error")
                    if len(parse_errors) < 20:
                        parse_errors.append({"path": relative, "language": language})
                parser_error = file_cache.get("parser_error")
                if parser_error:
                    incomplete_reasons.append("parser_unavailable")
                    if len(parser_unavailable) < 20:
                        parser_unavailable.append({"path": relative, "error": parser_error})
                if len(symbols) >= 100_000:
                    incomplete_reasons.append("symbol_limit")
                    break
                continue
            files_reindexed += 1
            file_symbol_start = len(symbols)
            try:
                tree = _cached_parse(file_path, language, source, file_stat)
            except Exception as exc:
                parser_error = f"{type(exc).__name__}: {str(exc)[:120]}"
                incomplete_reasons.append("parser_unavailable")
                if len(parser_unavailable) < 20:
                    parser_unavailable.append({
                        "path": relative,
                        "error": parser_error,
                    })
                _store_file_symbols(file_path, fingerprint, {
                    "symbols": [], "parse_error": False, "parser_error": parser_error,
                })
                continue
            parse_error = bool(tree.root_node.has_error)
            if parse_error:
                incomplete_reasons.append("parse_error")
                if len(parse_errors) < 20:
                    parse_errors.append({"path": relative, "language": language})
            if language == "python":
                python_exports, python_export_state = _python_exports(source)
            else:
                python_exports, python_export_state = None, "absent"
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                stack.extend(reversed(node.children))
                is_function = node.type in _FUNCTION_NODES
                is_scope = node.type in _SCOPE_NODES and node.type != "impl_item"
                if not (is_function or is_scope):
                    continue
                name_node = _name_node(node)
                if name_node is None and is_scope and node.type == "impl_item":
                    name_node = node.child_by_field_name("type")
                name = _text(name_node, source).strip()
                if not name:
                    continue
                qualified_name = _qualified_name(node, source)[1]
                if not qualified_name:
                    qualified_name = name
                body = (node.child_by_field_name("body")
                        or node.child_by_field_name("declaration_list"))
                signature_end = body.start_byte if body is not None else node.end_byte
                signature = source[node.start_byte:signature_end].decode(
                    "utf-8", errors="replace",
                ).strip()
                signature = signature[:500]
                visibility, visibility_basis = _symbol_visibility(
                    node, source, language, relative, python_exports,
                    python_export_state,
                )
                symbols.append({
                    "name": name[:256],
                    "qualified_name": qualified_name[:512],
                    "kind": _definition_kind(node),
                    "language": language,
                    "path": relative[:1024],
                    "module_path": relative[:1024],
                    "visibility": visibility,
                    "visibility_basis": visibility_basis,
                    "start_line": int(node.start_point.row) + 1,
                    "end_line": int(node.end_point.row) + 1,
                    "signature": signature,
                    "start_byte": int(node.start_byte),
                    "end_byte": int(node.end_byte),
                })
                if len(symbols) >= 100_000:
                    incomplete_reasons.append("symbol_limit")
                    break
            if "symbol_limit" in incomplete_reasons:
                break
            _store_file_symbols(file_path, fingerprint, {
                "symbols": symbols[file_symbol_start:],
                "parse_error": parse_error,
                "parser_error": "",
            })
    except (OSError, ToolError, ValueError) as exc:
        return json.dumps({
            "success": False, "error_code": "scan_failed",
            "error": f"{type(exc).__name__}: {str(exc)[:240]}",
        }, ensure_ascii=False)

    inventory_snapshot = digest.hexdigest()[:24]
    if snapshot and snapshot != inventory_snapshot:
        return json.dumps({
            "success": False, "error_code": "snapshot_changed",
            "message": "Workspace-Dateien haben sich seit der vorherigen Indexseite geaendert. Starte ab offset=0.",
            "expected_snapshot": snapshot,
            "current_snapshot": inventory_snapshot,
        }, ensure_ascii=False)
    cache_status = "hit" if cached_index is not None else "built"
    if cached_index is not None:
        symbols = cached_index["symbols"]
        incomplete_reasons = list(cached_index["incomplete_reasons"])
        file_issues = list(cached_index["file_issues"])
        file_issue_count = cached_index["file_issue_count"]
        parse_errors = list(cached_index["parse_errors"])
        parser_unavailable = list(cached_index["parser_unavailable"])
        files_scanned = cached_index["files_scanned"]
        supported_files = cached_index["supported_files"]
        source_bytes_scanned = cached_index["source_bytes_scanned"]
        visited_entries = cached_index["visited_entries"]
        files_reused = cached_index["files_reused"]
        files_reindexed = cached_index["files_reindexed"]
    else:
        symbols.sort(key=lambda row: (
            str(row["path"]).casefold(), int(row["start_byte"]),
            str(row["qualified_name"]).casefold(), str(row["kind"]),
        ))
        cache_key = _code_index_cache_key(workspace.root, relative_root, inventory_snapshot)
        _store_code_index_cache(cache_key, {
            "symbols": symbols,
            "incomplete_reasons": tuple(incomplete_reasons),
            "file_issues": tuple(file_issues),
            "file_issue_count": file_issue_count,
            "parse_errors": tuple(parse_errors),
            "parser_unavailable": tuple(parser_unavailable),
            "files_scanned": files_scanned,
            "supported_files": supported_files,
            "source_bytes_scanned": source_bytes_scanned,
            "visited_entries": visited_entries,
            "files_reused": files_reused,
            "files_reindexed": files_reindexed,
        })
    if fuzzy_query:
        ranked = []
        for symbol in symbols:
            score = max(
                _fuzzy_symbol_score(fuzzy_query, str(symbol.get("name") or "")),
                _fuzzy_symbol_score(fuzzy_query, str(symbol.get("qualified_name") or "")),
            )
            if score >= fuzzy_min_score:
                ranked.append((score, symbol))
        ranked.sort(key=lambda item: (
            -item[0], str(item[1].get("path", "")).casefold(),
            int(item[1].get("start_byte", 0)),
            str(item[1].get("qualified_name", "")).casefold(),
        ))
        symbols = [dict(symbol, similarity=round(score, 4)) for score, symbol in ranked]
    if offset > len(symbols):
        return json.dumps({
            "success": False,
            "error_code": (
                "offset_out_of_range" if not incomplete_reasons
                else "offset_exceeds_observed_inventory"
            ),
            "symbols_observed": len(symbols),
            "scan_complete": not incomplete_reasons,
            "snapshot": inventory_snapshot,
        }, ensure_ascii=False)

    end = min(offset + limit, len(symbols))
    page = symbols[offset:end]
    compact_columns: tuple[str, ...] = ()
    if detail == "compact":
        compact_columns = (
            "qualified_name", "kind", "path", "visibility",
            "visibility_basis", "start_line",
        )
        if fuzzy_query:
            compact_columns += ("similarity",)
        page = [[row.get(key) for key in compact_columns] for row in page]
    result: dict[str, Any] = {
        "success": True,
        "path": relative_root or ".",
        "snapshot": inventory_snapshot,
        "detail_mode": detail,
        "index_cache": cache_status,
        "symbols": page,
        "symbols_total": len(symbols) if not incomplete_reasons else None,
        "symbols_observed": len(symbols),
        "offset": offset,
        "returned": len(page),
        "next_offset": end,
        "more": end < len(symbols),
        "files_scanned": files_scanned,
        "supported_files_seen": supported_files,
        "source_bytes_scanned": source_bytes_scanned,
        "files_reused": files_reused,
        "files_reindexed": files_reindexed,
        "supported_extensions": sorted(_LANGUAGES),
        "module_mapping_scope": (
            "Each source file is treated as a module boundary. Visibility is inferred from syntax or language conventions; "
            "import edges, package resolution, dynamic exports, and runtime accessibility are not resolved."
        ),
        "scan_complete": not incomplete_reasons,
        "incomplete_reasons": list(dict.fromkeys(incomplete_reasons)),
        "file_issues": file_issues,
        "file_issues_omitted": max(0, file_issue_count - len(file_issues)),
        "parse_errors": parse_errors,
        "parse_errors_omitted": max(0, incomplete_reasons.count("parse_error") - len(parse_errors)),
        "parser_unavailable": parser_unavailable,
        "parser_unavailable_omitted": max(0, incomplete_reasons.count("parser_unavailable") - len(parser_unavailable)),
    }
    if fuzzy_query:
        result["fuzzy_query"] = fuzzy_query
        result["fuzzy_min_score"] = fuzzy_min_score
    if compact_columns:
        result["columns"] = list(compact_columns)
    encoded = json.dumps(result, ensure_ascii=False)
    while page and len(encoded) > _TOTAL_TOOL_CHARS:
        page.pop()
        end -= 1
        result["symbols"] = page
        result["returned"] = len(page)
        result["next_offset"] = end
        result["more"] = end < len(symbols)
        result["result_truncated"] = True
        encoded = json.dumps(result, ensure_ascii=False)
    if len(encoded) > _TOTAL_TOOL_CHARS:
        return json.dumps({"success": False, "error_code": "result_exceeds_output_budget"})
    if not page and offset < len(symbols):
        return json.dumps({
            "success": False,
            "error_code": "result_exceeds_output_budget",
            "message": "Selbst ein einzelner Indexeintrag passt nicht in das Ausgabebudget.",
        }, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False)


def inspect_ast(
    workspace: Workspace, path: str, offset: int = 0, limit: int = 100,
    snapshot: str = "",
) -> str:
    """Return a bounded, paginated Tree-sitter AST for one workspace file."""
    try:
        if (isinstance(offset, bool) or isinstance(limit, bool)
                or not isinstance(offset, int) or not isinstance(limit, int)
                or offset < 0 or not 1 <= limit <= 200):
            return json.dumps({"success": False, "error_code": "invalid_pagination"})
        if offset and not snapshot:
            return json.dumps({
                "success": False, "error_code": "snapshot_required",
                "message": "Folgeseiten benoetigen den Snapshot der ersten Seite.",
            }, ensure_ascii=False)
        target = workspace.resolve(path)
    except (ToolError, ValueError, TypeError) as exc:
        return json.dumps({
            "success": False, "error_code": "invalid_path", "error": str(exc)[:240],
        }, ensure_ascii=False)
    if not target.is_file():
        return json.dumps({"success": False, "error_code": "not_a_file"})
    language = _LANGUAGES.get(target.suffix.casefold())
    if not language:
        return json.dumps({"success": False, "error_code": "unsupported_extension"})
    try:
        size = target.stat().st_size
        if size > _MAX_FILE_BYTES:
            return json.dumps({
                "success": False, "error_code": "file_too_large",
                "size_bytes": size, "max_bytes": _MAX_FILE_BYTES,
            })
        source = target.read_bytes()
    except OSError as exc:
        return json.dumps({"success": False, "error_code": "read_failed", "error": str(exc)[:240]})
    if len(source) > _MAX_FILE_BYTES:
        return json.dumps({
            "success": False, "error_code": "file_too_large",
            "size_bytes": len(source), "max_bytes": _MAX_FILE_BYTES,
        })
    source_hash = hashlib.sha256(source).hexdigest()
    relative = workspace.rel(target).replace("\\", "/")
    snapshot_digest = hashlib.sha256(
        (str(workspace.root.resolve()).casefold() + "\0" + relative.casefold()
         + "\0" + language + "\0" + source_hash).encode("utf-8", errors="replace")
    ).hexdigest()
    if snapshot and snapshot != snapshot_digest:
        return json.dumps({
            "success": False, "error_code": "snapshot_changed",
            "expected_snapshot": snapshot, "current_snapshot": snapshot_digest,
        }, ensure_ascii=False)
    try:
        tree = _cached_parse(target, language, source, target.stat())
    except Exception as exc:
        return json.dumps({
            "success": False, "error_code": "parser_unavailable",
            "language": language, "error": f"{type(exc).__name__}: {str(exc)[:200]}",
        }, ensure_ascii=False)

    nodes: list[dict[str, Any]] = []
    parse_errors: list[dict[str, Any]] = []
    stack = [(tree.root_node, None, 0)]
    capped = False
    while stack:
        node, parent_index, depth = stack.pop()
        if len(nodes) >= _MAX_AST_NODES:
            capped = True
            break
        index = len(nodes)
        nodes.append({
            "index": index, "parent_index": parent_index, "depth": depth,
            "type": str(node.type), "named": bool(node.is_named),
            "missing": bool(node.is_missing), "has_error": bool(node.has_error),
            "start_byte": int(node.start_byte), "end_byte": int(node.end_byte),
            "start_line": int(node.start_point.row) + 1,
            "start_column": int(node.start_point.column),
            "end_line": int(node.end_point.row) + 1,
            "end_column": int(node.end_point.column),
        })
        if (node.type == "ERROR" or node.is_missing) and len(parse_errors) < 30:
            parse_errors.append({
                "index": index, "type": str(node.type), "missing": bool(node.is_missing),
                "start_byte": int(node.start_byte), "end_byte": int(node.end_byte),
                "start_line": int(node.start_point.row) + 1,
                "start_column": int(node.start_point.column),
            })
        stack.extend((child, index, depth + 1) for child in reversed(node.children))

    if offset > len(nodes):
        return json.dumps({
            "success": False,
            "error_code": "offset_out_of_range" if not capped else "offset_exceeds_observed_nodes",
            "nodes_observed": len(nodes), "scan_complete": not capped,
            "snapshot": snapshot_digest,
        }, ensure_ascii=False)
    end = min(offset + limit, len(nodes))
    page = nodes[offset:end]
    result: dict[str, Any] = {
        "success": True, "path": workspace.rel(target).replace("\\", "/"),
        "language": language, "snapshot": snapshot_digest,
        "nodes": page, "nodes_total": len(nodes) if not capped else None,
        "nodes_observed": len(nodes), "offset": offset,
        "returned": len(page), "next_offset": end,
        "more": end < len(nodes), "scan_complete": not capped,
        "incomplete_reasons": ["node_limit"] if capped else [],
        "column_encoding": "utf8_bytes", "parse_errors": parse_errors,
        "parse_errors_omitted": (
            max(0, sum(1 for n in nodes if n["type"] == "ERROR" or n["missing"]) - len(parse_errors))
            if not capped else None
        ),
    }
    encoded = json.dumps(result, ensure_ascii=False)
    while page and len(encoded) > _TOTAL_TOOL_CHARS:
        page.pop()
        end -= 1
        result["returned"] = len(page)
        result["next_offset"] = end
        result["more"] = end < len(nodes)
        result["result_truncated"] = True
        encoded = json.dumps(result, ensure_ascii=False)
    if not page and offset < len(nodes):
        return json.dumps({"success": False, "error_code": "result_exceeds_output_budget"})
    return encoded
