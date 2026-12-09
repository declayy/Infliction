from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

from project_intelligence import (
    _DEPENDENCY_MAX_FILE_BYTES,
    _DEPENDENCY_MAX_FILES,
    _DEPENDENCY_MAX_TOTAL_BYTES,
    _cargo_dependencies,
    _go_dependencies,
    _node_dependencies,
    _python_dependencies,
)


_WORKSPACE_MANIFESTS = frozenset({
    "package.json", "pnpm-workspace.yaml", "cargo.toml", "go.mod",
    "go.work", "pyproject.toml",
})
_SHARED_CONFIG_NAMES = frozenset({
    ".editorconfig", ".npmrc", "eslint.config.js", "eslint.config.mjs",
    "eslint.config.cjs", ".eslintrc", ".eslintrc.json", "prettier.config.js",
    "prettier.config.cjs", "prettier.config.mjs", "tsconfig.json", "ruff.toml",
    ".ruff.toml", "pyproject.toml", "cargo.toml", "go.work", "package.json",
    "pnpm-workspace.yaml", "makefile", "justfile",
})
_WORKSPACE_SCAN_LIMIT = 50000


def _workspace_path_match(relative: str, pattern: str) -> bool:
    value = str(pattern or "").strip().replace("\\", "/")
    if value.startswith("./"):
        value = value[2:]
    value = value.rstrip("/")
    if (not value or value.startswith("/") or re.match(r"^[A-Za-z]:", value)
            or ".." in PurePosixPath(value).parts):
        return False
    regex: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "*" and index + 1 < len(value) and value[index + 1] == "*":
            index += 2
            if index < len(value) and value[index] == "/":
                regex.append("(?:.*/)?")
                index += 1
            else:
                regex.append(".*")
            continue
        if char == "*":
            regex.append("[^/]*")
        elif char == "?":
            regex.append("[^/]")
        elif char == "[" and "]" in value[index + 1:]:
            end = value.index("]", index + 1)
            character_class = value[index + 1:end]
            if character_class.startswith("!"):
                character_class = "^" + character_class[1:]
            regex.append("[" + character_class + "]")
            index = end
        else:
            regex.append(re.escape(char))
        index += 1
    return re.fullmatch("".join(regex), relative) is not None


def _node_declared_requirements(raw: bytes) -> dict[str, str]:
    try:
        package = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError):
        return {}
    if not isinstance(package, dict):
        return {}
    requirements: dict[str, str] = {}
    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        values = package.get(section, {})
        if not isinstance(values, dict):
            continue
        for name, value in values.items():
            raw_value = value if isinstance(value, str) else ""
            if isinstance(value, dict):
                raw_value = next((value[key] for key in ("workspace", "version", "file", "path", "git", "url")
                                  if isinstance(value.get(key), str)), "")
            if isinstance(name, str) and isinstance(raw_value, str) and len(raw_value) <= 160:
                requirements.setdefault(name, raw_value.strip())
    return requirements


def _cargo_local_dependency_paths(
    raw: bytes,
    workspace_raw: bytes = b"",
) -> dict[str, tuple[str, bool]]:
    try:
        data = tomllib.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    result: dict[str, tuple[str, bool]] = {}
    workspace = data.get("workspace", {})
    workspace_dependencies = workspace.get("dependencies", {}) if isinstance(workspace, dict) else {}
    if not isinstance(workspace_dependencies, dict):
        workspace_dependencies = {}
    if workspace_raw:
        try:
            workspace_data = tomllib.loads(workspace_raw.decode("utf-8-sig"))
            workspace_config = workspace_data.get("workspace", {})
            inherited = workspace_config.get("dependencies", {}) if isinstance(workspace_config, dict) else {}
            if isinstance(inherited, dict):
                workspace_dependencies = inherited
        except (UnicodeError, ValueError, RecursionError):
            pass

    sections = [data.get(name, {}) for name in ("dependencies", "dev-dependencies", "build-dependencies")]
    targets = data.get("target", {})
    if isinstance(targets, dict):
        for target in targets.values():
            if isinstance(target, dict):
                sections.extend(target.get(name, {}) for name in (
                    "dependencies", "dev-dependencies", "build-dependencies",
                ))
    for section in sections:
        if not isinstance(section, dict):
            continue
        for alias, specification in section.items():
            if not isinstance(alias, str) or not isinstance(specification, dict):
                continue
            resolved_spec = dict(specification)
            workspace_based_path = False
            if resolved_spec.get("workspace") is True:
                base = workspace_dependencies.get(alias, {})
                if isinstance(base, dict):
                    inherited = dict(base)
                    inherited.update({key: value for key, value in resolved_spec.items() if key != "workspace"})
                    resolved_spec = inherited
                    workspace_based_path = (
                        isinstance(base.get("path"), str)
                        and not isinstance(specification.get("path"), str)
                    )
            path = resolved_spec.get("path")
            if not isinstance(path, str):
                continue
            package_name = resolved_spec.get("package", alias)
            result[alias] = (path, workspace_based_path)
            if isinstance(package_name, str):
                result[package_name] = (path, workspace_based_path)
    return result


def _workspace_patterns_match(relative: str, patterns: list[str], excludes: list[str]) -> bool:
    positive = [item for item in patterns if item and not item.startswith("!")]
    negative = [item[1:] for item in patterns if item.startswith("!")]
    if not any(_workspace_path_match(relative, item) for item in positive):
        return False
    return not any(
        _workspace_path_match(relative, item)
        for item in [*negative, *excludes]
    )


def _string_patterns(value: Any) -> tuple[list[str], bool]:
    if not isinstance(value, list):
        return [], False
    patterns = [item.strip().replace("\\", "/") for item in value if isinstance(item, str) and item.strip()]
    valid = len(patterns) == len(value) and len(patterns) <= 500 and all(
        0 < len(item) <= 500 and not item.startswith("/")
        and not re.match(r"^[A-Za-z]:", item)
        and ".." not in PurePosixPath(item.lstrip("!")).parts
        for item in patterns
    )
    return patterns[:500], valid


def _workspace_name_key(ecosystem: str, name: str) -> str:
    if ecosystem == "Python":
        return re.sub(r"[-_.]+", "-", name).casefold()
    if ecosystem == "Rust":
        return name.replace("_", "-")
    return name


def _uv_workspace_sources(raw: bytes) -> dict[str, bool]:
    try:
        data = tomllib.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError):
        return {}
    tool = data.get("tool", {})
    uv = tool.get("uv", {}) if isinstance(tool, dict) else {}
    sources = uv.get("sources", {}) if isinstance(uv, dict) else {}
    if not isinstance(sources, dict):
        return {}
    result: dict[str, bool] = {}
    for name, source in sources.items():
        if not isinstance(name, str):
            continue
        result[name] = (
            isinstance(source, dict)
            and source.get("workspace") is True
            and "marker" not in source
        )
    return result


def _pnpm_patterns(raw: bytes) -> tuple[list[str], bool]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        return [], False
    in_packages = False
    packages_indent = 0
    patterns: list[str] = []
    found_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if not in_packages and re.fullmatch(r"packages\s*:\s*(?:#.*)?", stripped):
            in_packages = True
            found_section = True
            packages_indent = indent
            continue
        if not in_packages:
            continue
        if indent <= packages_indent:
            break
        match = re.fullmatch(r"-\s*(.*?)\s*(?:#.*)?", stripped)
        if not match:
            return patterns, False
        value = match.group(1).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            quote = value[0]
            value = value[1:-1].replace("''", "'") if quote == "'" else value[1:-1]
        if not value:
            return patterns, False
        patterns.append(value)
    bounded, valid = _string_patterns(patterns)
    return bounded, found_section and valid


def _go_work_uses(raw: bytes) -> tuple[list[str], bool]:
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeError:
        return [], False
    values: list[str] = []
    in_use_block = False
    found = False
    for line in lines:
        code = line.partition("//")[0].strip()
        if not code:
            continue
        if in_use_block:
            if code == ")":
                in_use_block = False
                continue
            candidate = code
        elif re.fullmatch(r"use\s*\(\s*", code):
            found = True
            in_use_block = True
            continue
        else:
            match = re.fullmatch(r"use\s+(.+)", code)
            if not match:
                continue
            found = True
            candidate = match.group(1).strip()
        try:
            parsed = shlex.split(candidate, posix=True)
        except ValueError:
            return values, False
        if len(parsed) != 1:
            return values, False
        path = parsed[0].replace("\\", "/")
        if (not path or len(path) > 500 or path.startswith("/") or re.match(r"^[A-Za-z]:", path)
                or ".." in PurePosixPath(path).parts):
            return values, False
        values.append(path.removeprefix("./"))
    return values[:500], found and not in_use_block and len(values) <= 500


def _read_manifest_info(relative: str, raw: bytes) -> tuple[dict[str, Any] | None, str | None]:
    name = PurePosixPath(relative).name.casefold()
    try:
        if name == "package.json":
            data = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                return None, "manifest_not_object"
            package_name = data.get("name") if isinstance(data.get("name"), str) else ""
            workspaces = data.get("workspaces", [])
            if isinstance(workspaces, dict):
                workspaces = workspaces.get("packages", [])
            patterns, valid = _string_patterns(workspaces) if workspaces else ([], True)
            if not valid:
                return {"ecosystem": "Node.js", "name": package_name, "data": data}, "invalid_node_workspace_patterns"
            return {"ecosystem": "Node.js", "name": package_name, "data": data,
                    "patterns": patterns, "has_package": bool(data)}, None
        if name == "cargo.toml":
            data = tomllib.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                return None, "manifest_not_object"
            package = data.get("package", {})
            workspace = data.get("workspace", {})
            package_name = package.get("name", "") if isinstance(package, dict) else ""
            if not isinstance(package_name, str):
                package_name = ""
            member_patterns, valid_members = _string_patterns(workspace.get("members", [])) if isinstance(workspace, dict) and workspace.get("members") else ([], True)
            excludes, valid_excludes = _string_patterns(workspace.get("exclude", [])) if isinstance(workspace, dict) and workspace.get("exclude") else ([], True)
            if not valid_members or not valid_excludes:
                return {"ecosystem": "Rust", "name": package_name, "data": data}, "invalid_cargo_workspace_patterns"
            return {"ecosystem": "Rust", "name": package_name, "data": data,
                    "patterns": member_patterns, "excludes": excludes,
                    "has_workspace": isinstance(workspace, dict) and "workspace" in data,
                    "has_package": isinstance(package, dict) and "package" in data}, None
        if name == "pyproject.toml":
            data = tomllib.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                return None, "manifest_not_object"
            project = data.get("project", {})
            poetry = data.get("tool", {}).get("poetry", {}) if isinstance(data.get("tool"), dict) else {}
            package_name = project.get("name", "") if isinstance(project, dict) else ""
            if not isinstance(package_name, str) and isinstance(poetry, dict):
                package_name = poetry.get("name", "")
            if not isinstance(package_name, str):
                package_name = ""
            uv = data.get("tool", {}).get("uv", {}) if isinstance(data.get("tool"), dict) else {}
            workspace = uv.get("workspace", {}) if isinstance(uv, dict) else {}
            if not isinstance(workspace, dict):
                workspace = {}
            members, valid_members = _string_patterns(workspace.get("members", [])) if workspace.get("members") else ([], True)
            excludes, valid_excludes = _string_patterns(workspace.get("exclude", [])) if workspace.get("exclude") else ([], True)
            if not valid_members or not valid_excludes:
                return {"ecosystem": "Python", "name": package_name, "data": data}, "invalid_uv_workspace_patterns"
            return {"ecosystem": "Python", "name": package_name, "data": data,
                    "patterns": members, "excludes": excludes,
                    "has_package": "project" in data or bool(poetry.get("name"))}, None
        if name == "go.mod":
            text = raw.decode("utf-8-sig")
            match = re.search(r"(?m)^\s*module\s+(?:\"([^\"]+)\"|`([^`]+)`|([^\s]+))", text)
            module = next((value for value in match.groups() if value), "") if match else ""
            return {"ecosystem": "Go", "name": module, "data": text}, None
        return None, None
    except (UnicodeError, ValueError, RecursionError):
        return None, "manifest_unreadable_or_invalid"


def workspace_graph(
    ws: Any,
    *,
    path: str = ".",
    limit: int = _WORKSPACE_SCAN_LIMIT,
    member_offset: int = 0,
    dependency_offset: int = 0,
    member_limit: int = 100,
    dependency_limit: int = 100,
    workspace_root_offset: int = 0,
    workspace_root_limit: int = 50,
    build_order_offset: int = 0,
    build_order_limit: int = 100,
    cycle_offset: int = 0,
    cycle_limit: int = 50,
    snapshot: str = "",
) -> tuple[bool, str]:
    """List explicit package-workspace membership and statically confirmed local edges."""
    try:
        limit = int(limit)
        member_offset = int(member_offset)
        dependency_offset = int(dependency_offset)
        member_limit = int(member_limit)
        dependency_limit = int(dependency_limit)
        workspace_root_offset = int(workspace_root_offset)
        workspace_root_limit = int(workspace_root_limit)
        build_order_offset = int(build_order_offset)
        build_order_limit = int(build_order_limit)
        cycle_offset = int(cycle_offset)
        cycle_limit = int(cycle_limit)
        if not 1 <= limit <= _WORKSPACE_SCAN_LIMIT:
            return False, "FEHLER: limit muss zwischen 1 und 50000 liegen."
        if min(member_offset, dependency_offset, workspace_root_offset, build_order_offset, cycle_offset) < 0:
            return False, "FEHLER: Paginierungsoffsets muessen mindestens 0 sein."
        if not 1 <= member_limit <= 100 or not 1 <= dependency_limit <= 100:
            return False, "FEHLER: member_limit und dependency_limit muessen zwischen 1 und 100 liegen."
        if (not 1 <= workspace_root_limit <= 100 or not 1 <= build_order_limit <= 100
                or not 1 <= cycle_limit <= 100):
            return False, "FEHLER: Workspace-, Buildreihenfolge- und Zyklus-Limits muessen zwischen 1 und 100 liegen."
        if (member_offset or dependency_offset) and not snapshot:
            return False, "FEHLER: Folgeseiten benoetigen workspace_snapshot als snapshot."
        target = ws.resolve(path)
        if not target.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."

        from tools import IGNORE_DIRS, _is_linklike

        digest = hashlib.sha256()
        digest.update(str(ws.root).encode("utf-8", errors="surrogatepass"))
        digest.update(b"\0")
        relative_target = ws.rel(target)
        digest.update(relative_target.encode("utf-8", errors="surrogatepass"))
        digest.update(f"\0limit={limit}\0".encode("ascii"))
        files_scanned = 0
        more = False
        manifest_count = 0
        manifest_bytes = 0
        manifest_records: dict[str, dict[str, Any]] = {}
        relative_files: set[str] = set()
        errors: list[dict[str, str]] = []
        error_count = 0
        scan_complete = True
        snapshot_complete = True

        def add_error(relative: str, code: str) -> None:
            nonlocal error_count
            error_count += 1
            if len(errors) < 50:
                errors.append({"path": relative[:500], "error": code})

        def raise_walk_error(error: OSError) -> None:
            raise error

        for directory, subdirs, names in os.walk(target, followlinks=False, onerror=raise_walk_error):
            parent = Path(directory)
            subdirs[:] = sorted(
                (name for name in subdirs if name not in IGNORE_DIRS and not _is_linklike(parent / name)),
                key=str.casefold,
            )
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if _is_linklike(entry) or not entry.is_file():
                    continue
                if files_scanned >= limit:
                    more = True
                    scan_complete = False
                    digest.update(b"\0more-files")
                    break
                files_scanned += 1
                relative = ws.rel(entry).replace("\\", "/")
                relative_files.add(relative)
                digest.update(relative.encode("utf-8", errors="surrogatepass"))
                digest.update(b"\0")
                if entry.name.casefold() not in _WORKSPACE_MANIFESTS:
                    continue
                manifest_count += 1
                try:
                    before = entry.stat()
                    digest.update(f"manifest-size={before.st_size};mtime={before.st_mtime_ns}\0".encode("ascii"))
                    if manifest_count > _DEPENDENCY_MAX_FILES:
                        raise ValueError("workspace_manifest_count_limit_reached")
                    if before.st_size < 0 or before.st_size > _DEPENDENCY_MAX_FILE_BYTES:
                        raise ValueError("manifest_too_large_for_workspace_graph")
                    if manifest_bytes + before.st_size > _DEPENDENCY_MAX_TOTAL_BYTES:
                        raise ValueError("workspace_manifest_byte_limit_reached")
                    with entry.open("rb") as handle:
                        raw = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
                        after = os.fstat(handle.fileno())
                    if (len(raw) != before.st_size or len(raw) > _DEPENDENCY_MAX_FILE_BYTES
                            or before.st_size != after.st_size
                            or before.st_mtime_ns != after.st_mtime_ns):
                        raise ValueError("manifest_changed_during_workspace_scan")
                    manifest_bytes += len(raw)
                    digest.update(b"manifest-sha256\0")
                    digest.update(hashlib.sha256(raw).digest())
                    manifest_records[relative] = {"path": entry, "raw": raw, "name": entry.name.casefold()}
                except (OSError, ValueError) as exc:
                    snapshot_complete = False
                    scan_complete = False
                    code = str(exc) if isinstance(exc, ValueError) else "manifest_unreadable_for_workspace_snapshot"
                    digest.update(code.encode("ascii", errors="ignore"))
                    digest.update(b"\0")
                    add_error(relative, code)
            if more:
                break

        current_snapshot = digest.hexdigest()
        if snapshot and snapshot != current_snapshot:
            return False, "FEHLER: Workspace oder Manifestinhalt hat sich geaendert; Pagination mit member_offset=0 und dependency_offset=0 neu beginnen."
        if (member_offset or dependency_offset) and (not scan_complete or not snapshot_complete):
            return False, "FEHLER: Workspace-Pagination ist wegen unvollstaendigem Datei-/Manifestscan nicht sicher; Workspace-Unterordner eingrenzen und bei Offset 0 neu beginnen."

        project_records: list[dict[str, Any]] = []
        workspace_specs: dict[tuple[str, str], dict[str, Any]] = {}
        for relative, record in manifest_records.items():
            parsed, parse_error = _read_manifest_info(relative, record["raw"])
            name = record["name"]
            folder = PurePosixPath(relative).parent.as_posix()
            folder = "." if folder == "." else folder
            if name == "pnpm-workspace.yaml":
                patterns, valid = _pnpm_patterns(record["raw"])
                if not valid:
                    add_error(relative, "pnpm_workspace_patterns_unparsed")
                    scan_complete = False
                else:
                    key = ("Node.js", folder)
                    spec = workspace_specs.setdefault(key, {
                        "ecosystem": "Node.js", "path": folder, "config_paths": [],
                        "patterns": [], "excludes": [], "explicit_paths": [],
                    })
                    spec["config_paths"].append(relative)
                    spec["patterns"].extend(patterns)
            elif name == "go.work":
                paths, valid = _go_work_uses(record["raw"])
                if not valid:
                    add_error(relative, "go_workspace_use_entries_unparsed")
                    scan_complete = False
                else:
                    key = ("Go", folder)
                    spec = workspace_specs.setdefault(key, {
                        "ecosystem": "Go", "path": folder, "config_paths": [],
                        "patterns": [], "excludes": [], "explicit_paths": [],
                    })
                    spec["config_paths"].append(relative)
                    spec["explicit_paths"].extend(paths)
            if parse_error:
                add_error(relative, parse_error)
                scan_complete = False
            if parsed:
                ecosystem = parsed["ecosystem"]
                if parsed.get("name") or parsed.get("has_package"):
                    project_records.append({
                        "ecosystem": ecosystem,
                        "name": parsed["name"][:240],
                        "path": folder,
                        "manifest": relative,
                    })
                if name == "package.json" and parsed.get("patterns"):
                    key = (ecosystem, folder)
                    spec = workspace_specs.setdefault(key, {
                        "ecosystem": ecosystem, "path": folder, "config_paths": [],
                        "patterns": [], "excludes": [], "explicit_paths": [],
                    })
                    spec["config_paths"].append(relative)
                    spec["patterns"].extend(parsed["patterns"])
                elif name == "cargo.toml" and parsed.get("has_workspace"):
                    key = (ecosystem, folder)
                    spec = workspace_specs.setdefault(key, {
                        "ecosystem": ecosystem, "path": folder, "config_paths": [],
                        "patterns": [], "excludes": [], "explicit_paths": [],
                    })
                    spec["config_paths"].append(relative)
                    spec["patterns"].extend(parsed["patterns"])
                    spec["excludes"].extend(parsed.get("excludes", []))
                elif name == "pyproject.toml" and parsed.get("patterns"):
                    key = (ecosystem, folder)
                    spec = workspace_specs.setdefault(key, {
                        "ecosystem": ecosystem, "path": folder, "config_paths": [],
                        "patterns": [], "excludes": [], "explicit_paths": [],
                    })
                    spec["config_paths"].append(relative)
                    spec["patterns"].extend(parsed["patterns"])
                    spec["excludes"].extend(parsed.get("excludes", []))
        go_work_specs = [spec for (ecosystem, _), spec in workspace_specs.items() if ecosystem == "Go"]
        for spec in go_work_specs:
            use_dirs: set[str] = set()
            for use in spec["explicit_paths"]:
                combined = PurePosixPath(spec["path"]) / PurePosixPath(use) if spec["path"] != "." else PurePosixPath(use)
                member_path = combined.as_posix()
                use_dirs.add(member_path)
                go_manifest = PurePosixPath(member_path, "go.mod").as_posix()
                if not any(project["manifest"] == go_manifest for project in project_records):
                    config_path = spec["config_paths"][0] if spec["config_paths"] else "go.work"
                    add_error(config_path, "go_workspace_member_module_not_found")
                    scan_complete = False
            spec["member_dirs"] = use_dirs

        for (ecosystem, root_path), spec in workspace_specs.items():
            if ecosystem != "Python":
                continue
            root_manifest = PurePosixPath(root_path, "pyproject.toml").as_posix()
            if root_manifest not in manifest_records or any(
                project["manifest"] == root_manifest for project in project_records
            ):
                continue
            project_records.append({
                "ecosystem": ecosystem, "name": "", "path": root_path,
                "manifest": root_manifest,
            })

        memberships: list[dict[str, Any]] = []
        root_members: dict[tuple[str, str], list[dict[str, Any]]] = {}
        projects_by_manifest = {project["manifest"]: project for project in project_records}
        for key, spec in sorted(workspace_specs.items()):
            matched: list[dict[str, Any]] = []
            for project in project_records:
                if project["ecosystem"] != spec["ecosystem"]:
                    continue
                project_path = project["path"]
                if spec["ecosystem"] == "Go":
                    is_member = project_path in spec.get("member_dirs", set())
                else:
                    root_path = spec["path"]
                    if root_path == ".":
                        relative_member = project_path
                    elif project_path == root_path:
                        relative_member = "."
                    elif project_path.startswith(root_path + "/"):
                        relative_member = project_path[len(root_path) + 1:]
                    else:
                        continue
                    is_member = _workspace_patterns_match(
                        relative_member, spec["patterns"], spec["excludes"],
                    )
                    if project_path == root_path and spec["ecosystem"] in {"Python", "Rust"}:
                        is_member = True
                    if project_path == root_path and spec["ecosystem"] == "Node.js":
                        is_member = False
                if is_member:
                    matched.append(project)
            if spec["ecosystem"] == "Rust":
                workspace_root_path = target.joinpath(*PurePosixPath(spec["path"]).parts).resolve()
                cargo_root_record = manifest_records.get(
                    PurePosixPath(spec["path"], "Cargo.toml").as_posix(), {}
                )
                cargo_root_raw = cargo_root_record.get("raw", b"")
                matched_by_manifest = {item["manifest"]: item for item in matched}
                changed = True
                while changed:
                    changed = False
                    for member in list(matched_by_manifest.values()):
                        member_record = manifest_records.get(member["manifest"])
                        if not member_record:
                            continue
                        local_paths = _cargo_local_dependency_paths(
                            member_record["raw"], cargo_root_raw,
                        )
                        for local_path, workspace_based_path in set(local_paths.values()):
                            base_path = (
                                workspace_root_path if workspace_based_path
                                else member_record["path"].parent
                            )
                            resolved_path = (base_path / local_path).resolve()
                            if not resolved_path.is_relative_to(workspace_root_path):
                                continue
                            relative_member = resolved_path.relative_to(workspace_root_path).as_posix() or "."
                            if any(_workspace_path_match(relative_member, pattern)
                                   for pattern in spec["excludes"]):
                                continue
                            manifest_path = PurePosixPath(relative_member, "Cargo.toml").as_posix()
                            dependency_project = projects_by_manifest.get(manifest_path)
                            if dependency_project and manifest_path not in matched_by_manifest:
                                matched_by_manifest[manifest_path] = dependency_project
                                changed = True
                matched = list(matched_by_manifest.values())
            matched = sorted({item["manifest"]: item for item in matched}.values(), key=lambda item: (
                item["ecosystem"].casefold(), item["path"].casefold(), item["manifest"].casefold(),
            ))
            if not matched:
                for config_path in spec["config_paths"]:
                    add_error(config_path, "workspace_has_no_observed_members")
                scan_complete = False
            for member in matched:
                if not member["name"] and not (
                    spec["ecosystem"] == "Python" and member["path"] == spec["path"]
                ):
                    add_error(member["manifest"], "workspace_member_name_missing")
                    scan_complete = False
            root_members[key] = matched
            for project in matched:
                memberships.append({
                    "path": project["path"], "ecosystem": spec["ecosystem"],
                    "name": project["name"], "manifest": project["manifest"],
                    "workspace_root": spec["path"],
                })

        members_by_scope: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
        for key, matched in root_members.items():
            ecosystem, _root_path = key
            by_name: dict[str, list[dict[str, Any]]] = {}
            for member in matched:
                normalized = _workspace_name_key(ecosystem, member["name"])
                by_name.setdefault(normalized, []).append(member)
            members_by_scope[key] = by_name

        edges: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        dependency_resolution_candidate_count = 0
        for key, matched in root_members.items():
            by_name = members_by_scope[key]
            for member in matched:
                record = manifest_records.get(member["manifest"])
                if not record:
                    continue
                declared_requirements = (
                    _node_declared_requirements(record["raw"])
                    if member["ecosystem"] == "Node.js" else {}
                )
                cargo_workspace_record = manifest_records.get(
                    PurePosixPath(key[1], "Cargo.toml").as_posix(), {}
                )
                cargo_local_paths = (
                    _cargo_local_dependency_paths(
                        record["raw"],
                        cargo_workspace_record.get("raw", b""),
                    )
                    if member["ecosystem"] == "Rust" else {}
                )
                uv_member_sources = (
                    _uv_workspace_sources(record["raw"])
                    if member["ecosystem"] == "Python" else {}
                )
                uv_root_record = manifest_records.get(
                    PurePosixPath(key[1], "pyproject.toml").as_posix(), {}
                )
                uv_root_sources = (
                    _uv_workspace_sources(uv_root_record.get("raw", b""))
                    if member["ecosystem"] == "Python" else {}
                )
                if member["ecosystem"] == "Node.js":
                    found, parse_error = _node_dependencies(record["path"])
                elif member["ecosystem"] == "Rust":
                    found, parse_error = _cargo_dependencies(record["path"], target)
                elif member["ecosystem"] == "Go":
                    found, parse_error = _go_dependencies(record["path"])
                else:
                    found, parse_error = _python_dependencies(record["path"])
                if parse_error:
                    add_error(member["manifest"], parse_error)
                    scan_complete = False
                for dependency in found:
                    dependency_name = str(
                        dependency.get("package_name") if member["ecosystem"] == "Rust"
                        else dependency.get("name", "")
                    )
                    normalized = _workspace_name_key(member["ecosystem"], dependency_name)
                    targets = by_name.get(normalized, [])
                    if len(targets) > 1:
                        add_error(member["manifest"], "ambiguous_workspace_dependency_target")
                        scan_complete = False
                        continue
                    if not targets:
                        continue
                    destination = targets[0]
                    confirmed = member["ecosystem"] == "Go"
                    resolution_basis = "go.work use-Pfad und go.mod-Modulname stimmen ueberein" if confirmed else ""
                    if member["ecosystem"] == "Node.js" and dependency.get("source_kind") == "workspace":
                        confirmed = True
                        resolution_basis = "workspace:-Abhaengigkeitsprotokoll und expliziter Workspace-Mitgliedsname"
                    elif member["ecosystem"] == "Python":
                        source_key = next((name for name in uv_member_sources
                                           if _workspace_name_key("Python", name) == normalized), None)
                        if source_key is not None:
                            workspace_source = uv_member_sources[source_key]
                        else:
                            source_key = next((name for name in uv_root_sources
                                               if _workspace_name_key("Python", name) == normalized), None)
                            workspace_source = uv_root_sources.get(source_key, False) if source_key else False
                        if workspace_source:
                            confirmed = True
                            resolution_basis = "uv-workspace-Mitglied und uneingeschraenkte tool.uv.sources.workspace=true-Deklaration"
                    elif member["ecosystem"] == "Rust":
                        local_path_entry = (
                            cargo_local_paths.get(str(dependency.get("name", "")))
                            or cargo_local_paths.get(dependency_name)
                        )
                        destination_record = manifest_records.get(destination["manifest"])
                        if local_path_entry and destination_record:
                            local_path, workspace_based_path = local_path_entry
                            base_path = (
                                cargo_workspace_record.get("path", record["path"]).parent
                                if workspace_based_path else record["path"].parent
                            )
                            resolved_path = (base_path / local_path).resolve()
                            expected_path = destination_record["path"].parent.resolve()
                            if resolved_path == expected_path and resolved_path.is_relative_to(target.resolve()):
                                confirmed = True
                                resolution_basis = "Cargo-Pfadabhaengigkeit zeigt auf das explizite Workspace-Mitglied"
                    if not confirmed:
                        resolution_basis = "Deklarierter Abhaengigkeitsname passt zu einem Workspace-Mitglied; lokale Paketaufloesung ist nicht belegt"
                    edge_key = (
                        member["ecosystem"], key[1], member["path"],
                        destination["path"], normalized,
                    )
                    edge = {
                        "from": member["path"], "to": destination["path"],
                        "ecosystem": member["ecosystem"], "name": dependency_name,
                        "workspace_root": key[1],
                        "requirement": dependency.get("requirement", "")
                        or declared_requirements.get(str(dependency.get("name", "")), ""),
                        "source_kind": dependency.get("source_kind", "unknown"),
                        "manifest": member["manifest"],
                        "resolution": "confirmed" if confirmed else "candidate",
                        "basis": resolution_basis,
                    }
                    previous = edges.get(edge_key)
                    if previous is None or (
                        edge["resolution"] == "confirmed"
                        and previous["resolution"] != "confirmed"
                    ):
                        edges[edge_key] = edge
        sorted_edges = sorted(edges.values(), key=lambda row: (
            row["ecosystem"].casefold(), row["workspace_root"].casefold(),
            row["from"].casefold(), row["to"].casefold(), str(row["name"]).casefold(),
        ))
        dependency_resolution_candidate_count = sum(
            edge["resolution"] == "candidate" for edge in sorted_edges
        )

        unique_members = {
            (item["ecosystem"], item["workspace_root"], item["path"]): item
            for item in memberships
        }
        sorted_members = sorted(unique_members.values(), key=lambda row: (
            row["ecosystem"].casefold(), row["workspace_root"].casefold(), row["path"].casefold(),
        ))
        member_ids = {
            (row["ecosystem"], row["workspace_root"], row["path"]): row
            for row in sorted_members
        }
        adjacency: dict[tuple[str, str, str], set[tuple[str, str, str]]] = {
            node_id: set() for node_id in member_ids
        }
        indegree = {node_id: 0 for node_id in member_ids}
        for edge in sorted_edges:
            if edge["resolution"] != "confirmed":
                continue
            edge_from = (edge["ecosystem"], edge["workspace_root"], edge["from"])
            edge_to = (edge["ecosystem"], edge["workspace_root"], edge["to"])
            if edge_from in indegree and edge_to in indegree and edge_from not in adjacency[edge_to]:
                adjacency[edge_to].add(edge_from)
                indegree[edge_from] += 1
        node_key = lambda node_id: tuple(part.casefold() for part in node_id)
        ready = sorted((node_id for node_id, degree in indegree.items() if degree == 0), key=node_key)
        build_order_ids: list[tuple[str, str, str]] = []
        while ready:
            current = ready.pop(0)
            build_order_ids.append(current)
            for following in sorted(adjacency[current], key=node_key):
                indegree[following] -= 1
                if indegree[following] == 0:
                    ready.append(following)
                    ready.sort(key=node_key)
        cycle_candidate_ids = sorted(
            (node_id for node_id, degree in indegree.items() if degree > 0), key=node_key,
        )
        build_order = [node_id[2] for node_id in build_order_ids]
        cycle_candidates = [node_id[2] for node_id in cycle_candidate_ids]

        root_summaries: list[dict[str, Any]] = []
        for key, spec in sorted(workspace_specs.items()):
            config_paths = sorted(set(spec["config_paths"]), key=str.casefold)
            root_folder = spec["path"]
            common_configs = sorted(
                path for path in relative_files
                if PurePosixPath(path).parent.as_posix() == root_folder
                and PurePosixPath(path).name.casefold() in _SHARED_CONFIG_NAMES
            )
            root_summaries.append({
                "ecosystem": spec["ecosystem"], "path": root_folder,
                "configuration_manifests": config_paths[:10],
                "configuration_manifest_count": len(config_paths),
                "configuration_manifests_truncated": len(config_paths) > 10,
                "member_count": len(root_members.get(key, [])),
                "shared_configuration_candidates": [
                    {"path": candidate, "basis": "Datei im Workspace-Verzeichnis; Vorrang und tatsächliche Anwendung nicht geprüft"}
                    for candidate in common_configs[:20]
                ],
                "shared_configuration_candidate_count": len(common_configs),
                "shared_configuration_candidates_truncated": len(common_configs) > 20,
                "patterns": sorted(set(spec["patterns"]))[:30],
                "pattern_count": len(set(spec["patterns"])),
                "patterns_truncated": len(set(spec["patterns"])) > 30,
                "explicit_use_paths": sorted(set(spec.get("explicit_paths", [])))[:30],
                "explicit_use_path_count": len(set(spec.get("explicit_paths", []))),
                "explicit_use_paths_truncated": len(set(spec.get("explicit_paths", []))) > 30,
            })

        coverage_complete = scan_complete and snapshot_complete and error_count == 0
        if member_offset > len(sorted_members) or dependency_offset > len(sorted_edges):
            return False, "FEHLER: Workspace-Offset liegt hinter den beobachteten Eintraegen; Graph neu beginnen."
        if (workspace_root_offset > len(root_summaries)
                or build_order_offset > len(build_order)
                or cycle_offset > len(cycle_candidates)):
            return False, "FEHLER: Workspace-, Buildreihenfolge- oder Zyklus-Offset liegt hinter den beobachteten Eintraegen; Snapshot neu beginnen."
        if snapshot and not current_snapshot:
            return False, "FEHLER: Workspace-Snapshot konnte nicht gebildet werden."

        member_page = sorted_members[member_offset:member_offset + member_limit]
        dependency_page = sorted_edges[dependency_offset:dependency_offset + dependency_limit]
        workspace_root_total = len(root_summaries)
        workspace_root_page = root_summaries[workspace_root_offset:workspace_root_offset + workspace_root_limit]
        build_order_total = len(build_order)
        build_order_page = build_order[build_order_offset:build_order_offset + build_order_limit]
        cycle_total = len(cycle_candidates)
        cycle_page = cycle_candidates[cycle_offset:cycle_offset + cycle_limit]
        next_member_offset = member_offset + len(member_page)
        next_dependency_offset = dependency_offset + len(dependency_page)
        next_workspace_root_offset = workspace_root_offset + len(workspace_root_page)
        next_build_order_offset = build_order_offset + len(build_order_page)
        next_cycle_offset = cycle_offset + len(cycle_page)
        build_order_node_page = [
            {"ecosystem": ecosystem, "workspace_root": root, "path": path}
            for ecosystem, root, path in build_order_ids[build_order_offset:next_build_order_offset]
        ]
        cycle_node_page = [
            {"ecosystem": ecosystem, "workspace_root": root, "path": path}
            for ecosystem, root, path in cycle_candidate_ids[cycle_offset:next_cycle_offset]
        ]
        payload = {
            "success": True,
            "path": relative_target,
            "files_scanned": files_scanned,
            "scan_complete": scan_complete and not more,
            "workspace_snapshot": current_snapshot,
            "workspace_coverage_complete": coverage_complete,
            "workspace_root_count": len(root_summaries),
            "workspace_root_offset": workspace_root_offset,
            "next_workspace_root_offset": next_workspace_root_offset,
            "workspace_roots": workspace_root_page,
            "workspace_roots_truncated": next_workspace_root_offset < workspace_root_total,
            "members": member_page,
            "member_count_observed": len(sorted_members),
            "member_offset": member_offset,
            "next_member_offset": next_member_offset,
            "members_truncated": len(sorted_members) > next_member_offset,
            "dependencies": dependency_page,
            "dependency_count_observed": len(sorted_edges),
            "dependency_resolution_candidate_count": dependency_resolution_candidate_count,
            "dependency_resolution_complete": dependency_resolution_candidate_count == 0,
            "dependency_offset": dependency_offset,
            "next_dependency_offset": next_dependency_offset,
            "dependencies_truncated": len(sorted_edges) > next_dependency_offset,
            "build_order": build_order_page,
            "build_order_nodes": build_order_node_page,
            "build_order_count": build_order_total,
            "build_order_offset": build_order_offset,
            "next_build_order_offset": next_build_order_offset,
            "build_order_truncated": next_build_order_offset < build_order_total,
            "build_order_basis": "Topologische Reihenfolge bestaetigter direkter Workspace-Kanten; Kandidatenkanten, Buildskripte und tatsaechliche Buildbarkeit werden nicht verifiziert.",
            "build_order_complete": coverage_complete and dependency_resolution_candidate_count == 0 and not cycle_candidates,
            "cycle_member_candidate_count": cycle_total,
            "cycle_offset": cycle_offset,
            "next_cycle_offset": next_cycle_offset,
            "cycle_member_candidates": cycle_page,
            "cycle_member_candidate_nodes": cycle_node_page,
            "cycle_member_candidates_truncated": next_cycle_offset < cycle_total,
            "cycle_analysis_basis": "Kahn-Restknoten; enthaelt sichere Zykluskandidaten und kann davon blockierte Abhaengigkeiten einschliessen.",
            "errors": errors,
            "error_count": error_count,
            "errors_truncated": error_count > len(errors),
            "manifest_count": manifest_count,
            "manifest_bytes": manifest_bytes,
            "manifest_snapshot_complete": snapshot_complete,
            "coverage": "Nur explizite Node-/pnpm-, Cargo-, Go- und uv-Workspaces sowie passende direkte Abhaengigkeitsnamen; keine Paketmanagerausfuehrung, Lockfile-Aufloesung, transitive Kanten oder Buildausfuehrung.",
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and dependency_page:
            dependency_page.pop()
            payload["dependencies_truncated"] = dependency_offset + len(dependency_page) < len(sorted_edges)
            payload["next_dependency_offset"] = dependency_offset + len(dependency_page)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and member_page:
            member_page.pop()
            payload["members_truncated"] = member_offset + len(member_page) < len(sorted_members)
            payload["next_member_offset"] = member_offset + len(member_page)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and workspace_root_page:
            workspace_root_page.pop()
            payload["workspace_roots"] = workspace_root_page
            payload["next_workspace_root_offset"] = workspace_root_offset + len(workspace_root_page)
            payload["workspace_roots_truncated"] = payload["next_workspace_root_offset"] < workspace_root_total
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and payload["build_order"]:
            payload["build_order"].pop()
            payload["build_order_nodes"].pop()
            payload["next_build_order_offset"] = build_order_offset + len(payload["build_order"])
            payload["build_order_truncated"] = payload["next_build_order_offset"] < build_order_total
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and cycle_page:
            cycle_page.pop()
            payload["cycle_member_candidates"] = cycle_page
            payload["cycle_member_candidate_nodes"].pop()
            payload["next_cycle_offset"] = cycle_offset + len(cycle_page)
            payload["cycle_member_candidates_truncated"] = payload["next_cycle_offset"] < cycle_total
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and payload["errors"]:
            payload["errors"].pop()
            payload["errors_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 8500:
            return False, "FEHLER: Workspace-Ausgabe passt nicht ins Budget; path enger eingrenzen."
        return True, encoded
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Workspace-Graph fehlgeschlagen: {exc}"
