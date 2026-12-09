from __future__ import annotations

import ast
import bisect
import hashlib
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any

from project_intelligence import (
    _ARCHITECTURE_MAX_FILE_BYTES,
    _ARCHITECTURE_MAX_TOTAL_BYTES,
)


_SOURCE_SUFFIXES = frozenset({
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hxx", ".rs", ".go", ".java",
    ".cs", ".rb", ".php", ".kt", ".kts", ".swift", ".ps1", ".sh", ".bash",
})
_PYTHON_SUFFIXES = frozenset({".py", ".pyi"})
_JS_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
_GENERATED_OR_VENDOR_DIRS = frozenset({
    ".git", ".infliction", ".next", ".nuxt", ".venv", "bower_components",
    "build", "coverage", "dist", "env", "node_modules", "out", "pods",
    "release", "release-ui-test", "site-packages", "target", "third_party",
    "vendor", "venv", "win-unpacked",
})
_JS_CALL = re.compile(
    r"\b(?P<name>fetch|axios(?:\.(?:get|post|put|patch|delete|head|options|request))?|"
    r"EventSource|ipcRenderer\.(?:invoke|send|sendSync|on|once)|"
    r"ipcMain\.(?:handle|on)|(?:[\w$.]+\.)?webContents\.send|"
    r"koffi\.load|ffi\.Library|process\.dlopen)\s*\(",
    re.I,
)
_JS_LITERAL = re.compile(r"(['\"])(?:\\.|(?!\1)[^\\])*?\1", re.S)
_JS_TEMPLATE = re.compile(r"`((?:\\.|[^`])*)`", re.S)
_JS_ROUTE = re.compile(
    r"\b(?:app|router|server)\.(get|post|put|patch|delete|options|head|all)\s*\(\s*(['\"])(.*?)\2\s*,\s*([A-Za-z_$][\w$]*(?:\.[\w$]+)?|async\s*\()",
    re.I,
)


def _mask_js(source: str) -> str:
    result = list(source)
    index = 0
    state = "code"
    quote = ""
    while index < len(source):
        char = source[index]
        next_char = source[index + 1] if index + 1 < len(source) else ""
        if state == "code":
            if char in {"'", '"', "`"}:
                quote = char
                result[index] = " "
                state = "template" if char == "`" else "string"
            elif char == "/" and next_char == "/":
                result[index] = result[index + 1] = " "
                index += 1
                state = "line_comment"
            elif char == "/" and next_char == "*":
                result[index] = result[index + 1] = " "
                index += 1
                state = "block_comment"
        elif state in {"string", "template"}:
            if char not in "\r\n":
                result[index] = " "
            if char == "\\":
                if index + 1 < len(source):
                    if source[index + 1] not in "\r\n":
                        result[index + 1] = " "
                    index += 1
            elif char == quote:
                state = "code"
        elif state == "line_comment":
            if char in "\r\n":
                state = "code"
            else:
                result[index] = " "
        elif state == "block_comment":
            if char == "*" and next_char == "/":
                result[index] = result[index + 1] = " "
                index += 1
                state = "code"
            elif char not in "\r\n":
                result[index] = " "
        index += 1
    return "".join(result)


def _delimiter_pairs(masked: str, opening: str, closing: str) -> dict[int, int]:
    stack: list[int] = []
    pairs: dict[int, int] = {}
    for index, char in enumerate(masked):
        if char == opening:
            stack.append(index)
        elif char == closing and stack:
            pairs[stack.pop()] = index
    return pairs


def _first_argument(masked: str, source: str, open_index: int, close_index: int) -> str:
    parens = brackets = braces = 0
    for index in range(open_index + 1, close_index):
        char = masked[index]
        if char == "(":
            parens += 1
        elif char == ")":
            parens -= 1
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets -= 1
        elif char == "{":
            braces += 1
        elif char == "}":
            braces -= 1
        elif char == "," and parens == brackets == braces == 0:
            return source[open_index + 1:index].strip()
    return source[open_index + 1:close_index].strip()


def _js_calls(source: str, extra_names: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    masked = _mask_js(source)
    paren_pairs = _delimiter_pairs(masked, "(", ")")
    line_starts = [0]
    line_starts.extend(index + 1 for index, char in enumerate(source) if char == "\n")
    calls: list[dict[str, Any]] = []
    pattern = _JS_CALL
    if extra_names:
        names = "|".join(re.escape(name) for name in sorted(set(extra_names), key=len, reverse=True))
        pattern = re.compile(_JS_CALL.pattern.replace(r"EventSource|", f"EventSource|{names}|") , re.I)
    for match in pattern.finditer(masked):
        open_index = match.end() - 1
        close_index = paren_pairs.get(open_index)
        if close_index is None:
            continue
        calls.append({
            "name": match.group("name"),
            "line": bisect.bisect_right(line_starts, match.start()),
            "first_argument": _first_argument(masked, source, open_index, close_index),
            "arguments": source[open_index + 1:close_index],
            "start": match.start(), "end": close_index + 1,
        })
    return calls


def _js_string_values(expression: str) -> list[str]:
    values: list[str] = []
    for match in _JS_LITERAL.finditer(expression):
        try:
            value = ast.literal_eval(match.group(0))
        except (SyntaxError, ValueError):
            continue
        if isinstance(value, str):
            values.append(value)
    return values


def _request_path(expression: str) -> tuple[str | None, str | None]:
    candidates: list[str] = []
    for value in _js_string_values(expression):
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme.casefold() in {"http", "https"} and parsed.netloc:
            candidates.append(parsed.path or "/")
        elif value.startswith("/"):
            candidates.append(parsed.path or "/")
    for match in _JS_TEMPLATE.finditer(expression):
        template = match.group(1)
        if not template.startswith(("/", "http://", "https://")):
            continue
        value = re.sub(r"\$\{[^}]*\}", "__INF_DYNAMIC__", template)
        parsed = urllib.parse.urlsplit(value)
        candidates.append(parsed.path or "/")
    candidates = list(dict.fromkeys(candidates))
    if len(candidates) == 1:
        return candidates[0], None
    if len(candidates) > 1:
        return None, "ambiguous_literal_url"
    return None, "dynamic_target"


def _route_matches(client_path: str, route_path: str) -> bool:
    client = (urllib.parse.urlsplit(client_path).path or "/").rstrip("/") or "/"
    route = (urllib.parse.urlsplit(route_path).path or "/").rstrip("/") or "/"
    client_parts, route_parts = client.strip("/").split("/"), route.strip("/").split("/")
    if client == "/":
        client_parts = []
    if route == "/":
        route_parts = []
    if len(client_parts) != len(route_parts):
        return False
    dynamic = re.compile(r"(?:\{[^/{}]+\}|:[A-Za-z_$][\w$]*|<[^/<>]+>|\*|__INF_DYNAMIC__)")
    return all(a == b or dynamic.search(a) or dynamic.search(b)
               for a, b in zip(client_parts, route_parts))


def _js_http_wrappers(source: str) -> dict[str, tuple[str, tuple[int, int]]]:
    masked = _mask_js(source)
    brace_pairs = _delimiter_pairs(masked, "{", "}")
    candidates: list[tuple[str, str, int, int]] = []
    patterns = (
        re.compile(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{"),
        re.compile(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>\s*\{"),
    )
    for declaration in patterns:
        for match in declaration.finditer(masked):
            open_brace = match.end() - 1
            close_brace = brace_pairs.get(open_brace)
            if close_brace is None or not re.search(r"\b(?:fetch|axios)\s*\(", masked[open_brace:close_brace], re.I):
                continue
            parameters = []
            for part in match.group(2).split(","):
                parameter = part.strip().split("=", 1)[0].strip().lstrip("...")
                parameter = parameter.split(":", 1)[0].strip().rstrip("?")
                parameters.append(parameter)
            if parameters and re.fullmatch(r"[A-Za-z_$][\w$]*", parameters[0]):
                candidates.append((match.group(1), parameters[0], match.start(), close_brace + 1))
    single_param_arrow = re.compile(
        r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>\s*\{"
    )
    for match in single_param_arrow.finditer(masked):
        open_brace = match.end() - 1
        close_brace = brace_pairs.get(open_brace)
        if close_brace is not None and re.search(r"\b(?:fetch|axios)\s*\(", masked[open_brace:close_brace], re.I):
            candidates.append((match.group(1), match.group(2), match.start(), close_brace + 1))
    return {name: (parameter, (start, end))
            for name, parameter, start, end in candidates}


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _python_routes(tree: ast.AST, source: str) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                function = call.func if call else decorator
                if not isinstance(function, ast.Attribute):
                    continue
                action = function.attr.casefold()
                if action not in {"get", "post", "put", "patch", "delete", "options", "head", "api_route", "route"}:
                    continue
                route = call.args[0].value if call and call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str) else None
                if route is None and call:
                    route = next((kw.value.value for kw in call.keywords
                                  if kw.arg in {"path", "rule"} and isinstance(kw.value, ast.Constant)
                                  and isinstance(kw.value.value, str)), None)
                if route is None:
                    continue
                methods = [action.upper()] if action not in {"api_route", "route"} else []
                if call and action in {"api_route", "route"}:
                    method_kw = next((kw.value for kw in call.keywords if kw.arg == "methods"), None)
                    if isinstance(method_kw, (ast.List, ast.Tuple)):
                        methods = [str(item.value).upper() for item in method_kw.elts
                                   if isinstance(item, ast.Constant) and isinstance(item.value, str)]
                if not methods:
                    methods = ["GET (default/unknown)"]
                params = [arg.arg for arg in node.args.args]
                for method in methods:
                    routes.append({"method": method, "path": route, "handler": node.name,
                                   "parameters": json.dumps(params), "source": source,
                                   "line": int(node.lineno),
                                   "framework": "Python route decorator; framework inferred from decorator shape",
                                   "basis": "Python AST decorator"})
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"path", "re_path"}:
            if len(node.args) < 2 or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                continue
            routes.append({"method": "ANY", "path": node.args[0].value, "handler": ast.unparse(node.args[1])[:160],
                           "parameters": "[]", "source": source, "line": int(node.lineno),
                           "framework": "Django URL pattern", "basis": "Python AST path/re_path call"})
    return routes


def _javascript_routes(text: str, source: str) -> list[dict[str, Any]]:
    routes = []
    masked = _mask_js(text)
    call_prefix = re.compile(r"\b(?:app|router|server)\.(?:get|post|put|patch|delete|options|head|all)\s*\(", re.I)
    for match in _JS_ROUTE.finditer(text):
        if not call_prefix.match(masked, match.start()):
            continue
        handler = match.group(4).strip()
        if handler.lower().startswith("async"):
            handler = "<inline handler>"
        routes.append({"method": match.group(1).upper(), "path": match.group(3),
                       "handler": handler, "parameters": "[]", "source": source,
                       "line": text.count("\n", 0, match.start()) + 1,
                       "framework": "Express-style route candidate", "basis": "static source pattern"})
    return routes


def cross_language_analysis(ws: Any, *, path: str = ".", offset: int = 0,
                            limit: int = 100, snapshot: str = "") -> tuple[bool, str]:
    """Index evidence-backed HTTP, Electron IPC, FFI, and gRPC boundary candidates."""
    try:
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 200:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 200 sein."
        if offset and not snapshot:
            return False, "FEHLER: Fortsetzungen benötigen den cross_language_snapshot."
        root = ws.resolve(path)
        if not root.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        from tools import IGNORE_DIRS, _is_linklike

        files: list[Path] = []
        scan_complete = True
        excluded_directories: list[str] = []
        excluded_directories_observed = 0
        ignored_dir_names = {item.casefold() for item in IGNORE_DIRS | _GENERATED_OR_VENDOR_DIRS}
        for directory, subdirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            retained_dirs = []
            for name in subdirs:
                candidate = parent / name
                if name.casefold() in ignored_dir_names:
                    excluded_directories_observed += 1
                    if len(excluded_directories) < 20:
                        excluded_directories.append(ws.rel(candidate).replace("\\", "/"))
                elif not _is_linklike(candidate):
                    retained_dirs.append(name)
            subdirs[:] = sorted(retained_dirs, key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if entry.suffix.casefold() not in _SOURCE_SUFFIXES or _is_linklike(entry) or not entry.is_file():
                    continue
                if len(files) >= 10000:
                    scan_complete = False
                    break
                files.append(entry)
            if len(files) >= 10000:
                break

        boundaries: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        digest = hashlib.sha256()
        digest.update(str(ws.root.resolve()).casefold().encode("utf-8", errors="replace"))
        digest.update(b"\0")
        digest.update(ws.rel(root).casefold().encode("utf-8", errors="replace"))
        digest.update(b"\0cross-language-v1\0")
        routes: list[dict[str, Any]] = []
        total_bytes = 0
        files_scanned = 0
        errors_observed = 0
        dynamic_http_calls = 0
        unresolved_ipc_channels = 0
        ffi_candidates = 0
        grpc_candidates = 0
        unanalyzed_language_files = 0
        unanalyzed_language_samples: list[str] = []
        js_calls_by_file: dict[str, list[dict[str, Any]]] = {}
        pending_ipc: list[dict[str, Any]] = []
        pending_http: list[dict[str, Any]] = []

        for entry in files:
            relative = ws.rel(entry).replace("\\", "/")
            suffix = entry.suffix.casefold()
            language = ("python" if suffix in _PYTHON_SUFFIXES else
                        "javascript/typescript" if suffix in _JS_SUFFIXES else "unsupported")
            try:
                size = entry.stat().st_size
                digest.update(relative.casefold().encode("utf-8", errors="replace"))
                digest.update(b"\0")
                if size > _ARCHITECTURE_MAX_FILE_BYTES or total_bytes + size > _ARCHITECTURE_MAX_TOTAL_BYTES:
                    scan_complete = False
                    errors_observed += 1
                    digest.update(f"skipped:{size}:{entry.stat().st_mtime_ns}".encode("ascii"))
                    digest.update(b"\0")
                    if len(errors) < 50:
                        errors.append({"path": relative, "error": "file_or_total_byte_limit"})
                    continue
                raw = entry.read_bytes()
                total_bytes += len(raw)
                digest.update(len(raw).to_bytes(8, "big"))
                digest.update(raw)
                digest.update(b"\0")
                text = raw.decode("utf-8-sig")
                files_scanned += 1

                if language == "python":
                    try:
                        tree = ast.parse(text, filename=relative)
                    except SyntaxError as exc:
                        scan_complete = False
                        errors_observed += 1
                        if len(errors) < 50:
                            errors.append({"path": relative, "error": f"syntax_error_line_{exc.lineno or 0}"})
                        continue
                    routes.extend(_python_routes(tree, relative))
                    for node in ast.walk(tree):
                        if not isinstance(node, ast.Call):
                            continue
                        called = _dotted_name(node.func)
                        tail = called.rsplit(".", 1)[-1].casefold()
                        prefix = called.rsplit(".", 1)[0].casefold() if "." in called else ""
                        if (tail in {"get", "post", "put", "patch", "delete", "head", "options", "request"}
                                and prefix in {"requests", "httpx", "aiohttp", "session", "client"}
                                and node.args):
                            method = None
                            url = None
                            value = node.args[0]
                            url = value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else None
                            if tail == "request" and len(node.args) > 1:
                                method_node, value = node.args[0], node.args[1]
                                method = method_node.value.upper() if isinstance(method_node, ast.Constant) and isinstance(method_node.value, str) else None
                                url = value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else None
                            else:
                                method = tail.upper()
                            if url:
                                parsed = urllib.parse.urlsplit(url)
                                client_path = parsed.path or "/"
                                pending_http.append({"source": relative, "line": int(node.lineno),
                                                     "language": language, "api": called,
                                                     "method": method, "path": client_path})
                            else:
                                dynamic_http_calls += 1
                                boundaries.append({
                                    "transport": "http", "status": "dynamic_target",
                                    "caller": {"language": language, "file": relative,
                                               "line": int(node.lineno), "api": called,
                                               "method": method if "method" in locals() else None,
                                               "path": None},
                                    "provider": None,
                                    "evidence_basis": "Python AST call; request URL is not a string literal",
                                })
                        elif ((len(called.split(".")) >= 3
                               and called.split(".")[0].casefold() == "ctypes"
                               and called.split(".")[1].casefold() in {"windll", "cdll", "oledll"})
                              or (len(called.split(".")) >= 3
                                  and called.split(".")[0].casefold() in {"windll", "cdll", "oledll"})):
                            parts = called.split(".")
                            library_index = 2 if parts[0].casefold() == "ctypes" else 1
                            library = node.args[0].value if tail == "loadlibrary" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str) else parts[library_index]
                            target = library if "." in library else f"{library}.dll"
                            ffi_candidates += 1
                            boundaries.append({
                                "transport": "ffi", "status": "external_target_candidate",
                                "caller": {"language": language, "file": relative,
                                           "line": int(node.lineno), "api": called},
                                "target": target,
                                "evidence_basis": "Python AST ctypes native-library symbol call; DLL candidate name only, not loaded-module or symbol-resolution proof",
                            })
                        elif tail in {"cdll", "windll", "oledll", "pydll", "dlopen", "loadlibrary"}:
                            ffi_candidates += 1
                            target = None
                            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                                target = node.args[0].value
                            boundaries.append({
                                "transport": "ffi",
                                "status": "external_target_candidate" if target else "dynamic_library_target",
                                "caller": {"language": language, "file": relative,
                                           "line": int(node.lineno), "api": called},
                                "target": target,
                                "evidence_basis": "Python AST native-library loading call; target is not proof of loaded module or resolved symbols",
                            })
                        elif tail in {"insecure_channel", "secure_channel"} and prefix == "grpc":
                            grpc_candidates += 1
                            target = None
                            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                                target = node.args[0].value
                            boundaries.append({
                                "transport": "grpc",
                                "status": "external_target_candidate" if target else "dynamic_service_target",
                                "caller": {"language": language, "file": relative,
                                           "line": int(node.lineno), "api": called},
                                "target": target,
                                "evidence_basis": "Python AST gRPC channel construction; no service/stub binding is inferred",
                            })
                    continue

                if language == "unsupported":
                    ffi_matches: list[tuple[str, str, int]] = []
                    if suffix == ".cs":
                        masked = _mask_js(text)
                        for match in re.finditer(r"\b(?:DllImport|LibraryImport)\s*\(\s*['\"]([^'\"]+)", text):
                            if re.match(r"\b(?:DllImport|LibraryImport)\s*\(", masked[match.start():], re.I):
                                ffi_matches.append(("DllImport", match.group(1), text.count("\n", 0, match.start()) + 1))
                    elif suffix == ".rs":
                        masked = _mask_js(text)
                        for match in re.finditer(r"#\s*\[\s*link\s*\(\s*name\s*=\s*['\"]([^'\"]+)", text):
                            if re.match(r"#\s*\[\s*link\s*\(", masked[match.start():], re.I):
                                ffi_matches.append(("#[link]", match.group(1), text.count("\n", 0, match.start()) + 1))
                    if ffi_matches:
                        for api_name, target, line in ffi_matches:
                            ffi_candidates += 1
                            boundaries.append({
                                "transport": "ffi", "status": "external_target_candidate",
                                "caller": {"language": suffix.lstrip("."), "file": relative,
                                           "line": line, "api": api_name},
                                "target": target,
                                "evidence_basis": "static native-library declaration; no load or symbol resolution is proven",
                            })
                    else:
                        unanalyzed_language_files += 1
                        if len(unanalyzed_language_samples) < 50:
                            unanalyzed_language_samples.append(relative)
                    continue

                wrappers = _js_http_wrappers(text)
                js_calls = _js_calls(text, tuple(wrappers))
                js_calls_by_file[relative] = js_calls
                routes.extend(_javascript_routes(text, relative))
                for call in js_calls:
                    name = call["name"]
                    folded = name.casefold()
                    wrapper = wrappers.get(name)
                    if wrapper:
                        if call["start"] == wrapper[1][0] or wrapper[1][0] < call["start"] < wrapper[1][1]:
                            continue
                        client_path, path_issue = _request_path(call["first_argument"])
                        method_match = re.search(r"\bmethod\s*:\s*(['\"])([A-Za-z]+)\1", call["arguments"], re.I)
                        method = method_match.group(2).upper() if method_match else "GET"
                        if client_path is None:
                            dynamic_http_calls += 1
                            boundaries.append({
                                "transport": "http", "status": path_issue or "dynamic_target",
                                "caller": {"language": language, "file": relative,
                                           "line": call["line"], "api": name,
                                           "method": method, "path": None},
                                "provider": None,
                                "evidence_basis": "static wrapper call; request path argument is dynamic or ambiguous",
                            })
                        else:
                            pending_http.append({"source": relative, "line": call["line"],
                                                 "language": language, "api": name,
                                                 "method": method, "path": client_path})
                        continue
                    if any(start < call["start"] < end for _param, (start, end) in wrappers.values()):
                        continue
                    if folded in {"fetch", "eventsource"} or folded.startswith("axios"):
                        client_path, path_issue = _request_path(call["first_argument"])
                        method = "GET" if folded in {"fetch", "eventsource", "axios", "axios.get"} else None
                        axios_method = re.fullmatch(r"axios\.(get|post|put|patch|delete|head|options)", folded)
                        if axios_method:
                            method = axios_method.group(1).upper()
                        if folded == "fetch":
                            method_match = re.search(r"\bmethod\s*:\s*(['\"])([A-Za-z]+)\1", call["arguments"], re.I)
                            if method_match:
                                method = method_match.group(2).upper()
                        if client_path is None:
                            dynamic_http_calls += 1
                            boundaries.append({
                                "transport": "http", "status": path_issue or "dynamic_target",
                                "caller": {"language": language, "file": relative,
                                           "line": call["line"], "api": name,
                                           "method": method, "path": None},
                                "provider": None,
                                "evidence_basis": "static JavaScript/TypeScript call candidate; request URL is dynamic or ambiguous",
                            })
                        else:
                            pending_http.append({"source": relative, "line": call["line"],
                                                 "language": language, "api": name,
                                                 "method": method, "path": client_path})
                    elif folded.startswith("ipcrenderer."):
                        channel_values = _js_string_values(call["first_argument"])
                        channel = channel_values[0] if len(channel_values) == 1 else None
                        if folded in {"ipcrenderer.invoke", "ipcrenderer.send", "ipcrenderer.sendsync",
                                      "ipcrenderer.on", "ipcrenderer.once"}:
                            if not channel:
                                unresolved_ipc_channels += 1
                            pending_ipc.append({
                                "channel": channel, "line": call["line"], "file": relative,
                                "api": name,
                                "kind": "request" if folded in {"ipcrenderer.invoke", "ipcrenderer.send",
                                                                  "ipcrenderer.sendsync"} else "listener",
                            })
                    elif folded in {"koffi.load", "ffi.library", "process.dlopen"}:
                        values = _js_string_values(call["first_argument"])
                        target = values[0] if len(values) == 1 else None
                        ffi_candidates += 1
                        boundaries.append({
                            "transport": "ffi",
                            "status": "external_target_candidate" if target else "dynamic_library_target",
                            "caller": {"language": language, "file": relative,
                                       "line": call["line"], "api": name},
                            "target": target,
                            "evidence_basis": "static JavaScript/TypeScript native-library loading candidate; target is not proof of load or resolved symbols",
                        })
                    elif folded.startswith("ipcmain.") or folded.endswith("webcontents.send"):
                        continue

            except (OSError, UnicodeError, ValueError, RecursionError) as exc:
                scan_complete = False
                errors_observed += 1
                if len(errors) < 50:
                    errors.append({"path": relative, "error": type(exc).__name__})

        for request in pending_http:
            _append_http_boundary(boundaries, routes, request["source"], request["line"],
                                  request["language"], request["api"],
                                  request["method"], request["path"])

        ipc_handlers: list[dict[str, Any]] = []
        ipc_senders: list[dict[str, Any]] = []
        for source_file, calls in js_calls_by_file.items():
            for call in calls:
                folded = call["name"].casefold()
                if folded in {"ipcmain.handle", "ipcmain.on"}:
                    values = _js_string_values(call["first_argument"])
                    if len(values) == 1:
                        ipc_handlers.append({
                            "language": "javascript/typescript", "role": "main",
                            "file": source_file, "line": call["line"],
                            "api": call["name"], "channel": values[0],
                        })
                elif folded.endswith("webcontents.send"):
                    values = _js_string_values(call["first_argument"])
                    if len(values) == 1:
                        ipc_senders.append({
                            "language": "javascript/typescript", "role": "main_sender",
                            "file": source_file, "line": call["line"],
                            "api": call["name"], "channel": values[0],
                        })

        observed_request_channels: set[str] = set()
        observed_listener_channels: set[str] = set()
        for call in pending_ipc:
            channel = call["channel"]
            if call["kind"] == "request":
                observed_request_channels.add(channel or "")
                candidates = [item for item in ipc_handlers if item["channel"] == channel] if channel else []
                status = ("matched" if len(candidates) == 1 else
                          "ambiguous_channel" if len(candidates) > 1 else
                          "unmatched_handler" if channel else "dynamic_channel")
                provider = candidates[0] if len(candidates) == 1 else None
                evidence = "literal ipcRenderer request channel matched against static ipcMain handler declarations"
                caller_role = "renderer_or_preload"
            else:
                observed_listener_channels.add(channel or "")
                candidates = [item for item in ipc_senders if item["channel"] == channel] if channel else []
                status = ("matched" if len(candidates) == 1 else
                          "ambiguous_channel" if len(candidates) > 1 else
                          "unmatched_sender" if channel else "dynamic_channel")
                provider = candidates[0] if len(candidates) == 1 else None
                evidence = "literal ipcRenderer listener channel matched against static webContents.send declarations"
                caller_role = "renderer_listener"
            boundaries.append({
                "transport": "electron_ipc", "status": status, "channel": channel,
                "caller": {"language": "javascript/typescript", "role": caller_role,
                           "file": call["file"], "line": call["line"], "api": call["api"]},
                "provider": provider, "evidence_basis": evidence,
            })

        for declaration in ipc_handlers:
            if declaration["channel"] not in observed_request_channels:
                boundaries.append({
                    "transport": "electron_ipc", "status": "unmatched_renderer_call",
                    "channel": declaration["channel"], "caller": None, "provider": declaration,
                    "evidence_basis": "static ipcMain handler channel has no observed literal ipcRenderer request",
                })
        for declaration in ipc_senders:
            if declaration["channel"] not in observed_listener_channels:
                boundaries.append({
                    "transport": "electron_ipc", "status": "unmatched_listener",
                    "channel": declaration["channel"], "caller": None, "provider": declaration,
                    "evidence_basis": "static webContents.send channel has no observed literal ipcRenderer listener",
                })

        boundaries.sort(key=lambda item: (
            {"http": 0, "electron_ipc": 1, "ffi": 2, "grpc": 3}.get(item.get("transport", ""), 9),
            (item.get("caller") or item.get("provider") or {}).get("file", "").casefold(),
            (item.get("caller") or item.get("provider") or {}).get("line", 0),
            item.get("channel", ""),
            item.get("status", ""),
        ))
        digest.update(f"{files_scanned}:{total_bytes}:{int(scan_complete)}".encode("ascii"))
        current_snapshot = digest.hexdigest()[:32]
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False, "error_code": "snapshot_changed",
                "message": "Quelltexte oder Routen haben sich seit der vorherigen Seite geändert. Starte mit offset=0 und ohne snapshot.",
                "expected_snapshot": snapshot, "current_snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))
        if offset > len(boundaries):
            return False, "FEHLER: offset liegt hinter der beobachteten Grenzstellenzahl."
        page = boundaries[offset:offset + limit]
        transport_counts: dict[str, int] = {}
        status_counts: dict[str, int] = {}
        for boundary in boundaries:
            transport = str(boundary.get("transport", "unknown"))
            status = str(boundary.get("status", "unknown"))
            transport_counts[transport] = transport_counts.get(transport, 0) + 1
            status_counts[status] = status_counts.get(status, 0) + 1
        matched_examples = [boundary for boundary in boundaries
                            if boundary.get("status") in {"matched", "matched_candidate"}][:3]
        payload = {
            "success": True, "path": ws.rel(root), "boundaries": page,
            "total_count_observed": len(boundaries), "returned": len(page),
            "transport_counts": transport_counts, "status_counts": status_counts,
            "matched_boundary_candidate_count": status_counts.get("matched", 0) + status_counts.get("matched_candidate", 0),
            "matched_examples": matched_examples,
            "offset": offset, "limit": limit, "next_offset": offset + len(page),
            "more": offset + len(page) < len(boundaries),
            "cross_language_snapshot": current_snapshot,
            "candidate_files": len(files), "files_scanned": files_scanned,
            "bytes_read": total_bytes,
            "excluded_directories": excluded_directories,
            "excluded_directories_observed": excluded_directories_observed,
            "excluded_directories_truncated": excluded_directories_observed > len(excluded_directories),
            "scan_complete": bool(scan_complete),
            "static_boundary_scan_complete": bool(scan_complete),
            "coverage_complete": False,
            "dynamic_http_calls_observed": dynamic_http_calls,
            "unresolved_ipc_channels_observed": unresolved_ipc_channels,
            "ffi_candidates_observed": ffi_candidates,
            "grpc_candidates_observed": grpc_candidates,
            "unanalyzed_language_files": unanalyzed_language_files,
            "unanalyzed_language_samples": unanalyzed_language_samples,
            "errors": errors[:50], "errors_truncated": errors_observed > len(errors),
            "errors_observed": errors_observed,
            "coverage": "Static Python route declarations are paired with literal Python/JS/TS HTTP requests; same-file HTTP wrappers are followed only when a call supplies a literal/template path directly. Literal Electron IPC request/event channels are paired across main and renderer sides. Python/JS native-loader calls and C# DllImport/LibraryImport and Rust #[link] declarations are target candidates only; Python gRPC channels are listed without resolving services. Dynamic URL/channel construction, multi-hop wrapper data flow, route mounts/prefixes, generated/runtime registration, unparsed language providers (listed separately), FFI symbol resolution, protocol schemas, and runtime reachability are not established. This index does not execute source code.",
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and page:
            page.pop()
            payload["returned"] = len(page)
            payload["next_offset"] = offset + len(page)
            payload["more"] = payload["next_offset"] < len(boundaries)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if not page and offset < len(boundaries):
            return False, "FEHLER: Ein Grenzstellenbeleg passt nicht ins Ausgabebudget; path enger eingrenzen."
        return True, encoded
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        return False, f"FEHLER: Grenzstellenanalyse fehlgeschlagen: {exc}"


def _append_http_boundary(boundaries: list[dict[str, Any]], routes: list[dict[str, Any]],
                          source: str, line: int, language: str, api: str,
                          method: str | None, path: str) -> None:
    client_lang = language.casefold()
    def method_matches(route_method: str) -> bool:
        normalized = route_method.casefold()
        if method is None:
            return True
        if normalized == "any":
            return True
        if normalized == "get (default/unknown)":
            return method.casefold() == "get"
        return normalized == method.casefold()

    candidates = [route for route in routes
                  if ("python" if Path(route["source"]).suffix.casefold() in {".py", ".pyi"}
                      else "javascript/typescript") != client_lang
                  and _route_matches(path, str(route.get("path", "")))
                  and method_matches(str(route.get("method", "")))]
    candidates.sort(key=lambda route: (route["source"].casefold(), route["line"], route["method"]))
    dynamic_path = "__INF_DYNAMIC__" in path
    status = ("matched_candidate" if dynamic_path and len(candidates) == 1 else
              "matched" if len(candidates) == 1 else
              "ambiguous_provider" if candidates else "unmatched_provider")
    provider = None
    if len(candidates) == 1:
        route = candidates[0]
        provider = {
            "language": "python" if Path(route["source"]).suffix.casefold() in {".py", ".pyi"} else "javascript/typescript",
            "file": route["source"], "line": route["line"], "framework": route["framework"],
            "handler": route["handler"], "method": route["method"], "path": route["path"],
        }
    boundaries.append({
        "transport": "http", "status": status,
        "caller": {"language": language, "file": source, "line": line,
                   "api": api, "method": method, "path": path,
                   "path_is_dynamic": dynamic_path},
        "provider": provider,
        "provider_candidates": [
            {"file": route["source"], "line": route["line"], "method": route["method"],
             "path": route["path"], "handler": route["handler"]}
            for route in candidates[:10]
        ] if len(candidates) > 1 else [],
        "evidence_basis": "literal client request path and static route declaration; matching is a source-level candidate, not runtime reachability",
    })


