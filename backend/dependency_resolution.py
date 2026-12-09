from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import tomllib
from pathlib import Path
from typing import Any


_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env",
    "target", "build", "dist", ".gradle", ".m2", "coverage", ".next",
    "vendor", "__pycache__",
}
_LOCK_NAMES = {
    "package-lock.json", "npm-shrinkwrap.json", "cargo.lock", "uv.lock",
}
_SBOM_NAMES = {"bom.json", "sbom.json", "bom.cdx.json"}
_UNSUPPORTED_LOCK_NAMES = {
    "pnpm-lock.yaml", "yarn.lock", "gradle.lockfile", "composer.lock",
    "gemfile.lock", "go.sum", "packages.lock.json", "poetry.lock",
    "pipfile.lock",
}
_MAX_SCAN_ENTRIES = 30_000
_MAX_LOCK_FILES = 500
_MAX_LOCK_BYTES = 32 * 1024 * 1024
_MAX_TOTAL_BYTES = 128 * 1024 * 1024
_MAX_PACKAGES = 100_000
_MAX_EDGES = 200_000
_MAX_RESULT_CHARS = 8_500
_MAX_PAGE = 50


def _package_name_from_path(path: str) -> str:
    parts = path.split("/")
    indexes = [index for index, value in enumerate(parts) if value == "node_modules"]
    if indexes:
        parts = parts[indexes[-1] + 1:]
        if parts and parts[0].startswith("@") and len(parts) > 1:
            return "/".join(parts[:2])
        return parts[0] if parts else ""
    return parts[-1] if parts else ""


def _npm_resolution_bases(package_path: str) -> list[str]:
    parts = package_path.split("/") if package_path else []
    bases = [package_path] if package_path else []
    node_modules_indexes = [index for index, value in enumerate(parts) if value == "node_modules"]
    for index in reversed(node_modules_indexes):
        candidate = "/".join(parts[:index])
        if candidate not in bases:
            bases.append(candidate)
    if not node_modules_indexes and package_path:
        current = package_path
        while current:
            current = posixpath.dirname(current)
            if current not in bases:
                bases.append(current)
    if "" not in bases:
        bases.append("")
    return bases


def _npm_target_path(package_path: str, dependency: str, package_ids: dict[str, str]) -> str | None:
    for base in _npm_resolution_bases(package_path):
        candidate = f"{base}/node_modules/{dependency}" if base else f"node_modules/{dependency}"
        if candidate in package_ids:
            return candidate
    return None


def _npm_graph(relative_path: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    version = payload.get("lockfileVersion")
    if version == 1:
        return _npm_v1_graph(relative_path, payload)
    if version not in {2, 3}:
        return [], [], [f"Unsupported npm lockfileVersion: {version!r}; expected 2 or 3."], {
            "ecosystem": "npm", "source_file": relative_path, "format": f"package-lock-v{version}",
            "status": "unsupported", "package_count": 0, "edge_count": 0,
            "unresolved_edge_count": 0,
        }
    raw_packages = payload.get("packages")
    if not isinstance(raw_packages, dict):
        return [], [], ["npm lockfile has no packages object."], {
            "ecosystem": "npm", "source_file": relative_path, "format": f"package-lock-v{version}",
            "status": "invalid", "package_count": 0, "edge_count": 0,
            "unresolved_edge_count": 0,
        }

    prefix = f"{relative_path}#"
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    issues: list[str] = []
    package_ids: dict[str, str] = {}
    package_entries: dict[str, dict[str, Any]] = {}
    nodes_by_id: dict[str, dict[str, Any]] = {}
    root = raw_packages.get("") if isinstance(raw_packages.get(""), dict) else {}
    root_name = str(root.get("name") or payload.get("name") or "project")
    root_id = prefix + "$root"
    nodes.append({
        "id": root_id, "name": root_name, "version": str(root.get("version") or payload.get("version") or "") or None,
        "ecosystem": "npm", "source_file": relative_path, "package_path": "", "kind": "project",
    })

    for raw_path, entry in raw_packages.items():
        package_path = str(raw_path).replace("\\", "/").strip("/")
        if not isinstance(entry, dict):
            if package_path:
                issues.append(f"Ignored malformed npm package entry: {package_path[:300]}")
            continue
        package_entries[package_path] = entry
        if not package_path:
            package_ids[package_path] = root_id
            continue
        if entry.get("link") is True:
            continue
        name = str(entry.get("name") or _package_name_from_path(package_path)).strip()
        version_value = entry.get("version")
        if not name or version_value is None:
            issues.append(f"npm package has no name or resolved version: {package_path[:300]}")
            continue
        node_id = prefix + package_path
        package_ids[package_path] = node_id
        node = {
            "id": node_id, "name": name[:300], "version": str(version_value)[:200],
            "ecosystem": "npm", "source_file": relative_path,
            "package_path": package_path[:1_000], "kind": "package",
        }
        nodes.append(node)
        nodes_by_id[node_id] = node

    for package_path, entry in package_entries.items():
        if not package_path or entry.get("link") is not True:
            continue
        resolved = str(entry.get("resolved") or "").replace("\\", "/")
        resolved = posixpath.normpath(resolved)
        if resolved not in {".", ".."} and not resolved.startswith("../") and not resolved.startswith("/"):
            if resolved in package_ids:
                package_ids[package_path] = package_ids[resolved]

    sections = (
        ("dependencies", "dependency"),
        ("devDependencies", "development"),
        ("optionalDependencies", "optional"),
        ("peerDependencies", "peer"),
    )
    for package_path, entry in package_entries.items():
        source_id = package_ids.get(package_path)
        if not source_id:
            continue
        source_node = nodes_by_id.get(source_id)
        source_name = str((source_node or {}).get("name") or root_name)
        for field, relationship in sections:
            dependencies = entry.get(field)
            if not isinstance(dependencies, dict):
                continue
            peer_metadata = entry.get("peerDependenciesMeta")
            for name, requested in dependencies.items():
                name = str(name)
                target_path = _npm_target_path(package_path, name, package_ids)
                target_id = package_ids.get(target_path or "")
                optional = relationship == "optional" or (
                    relationship == "peer" and isinstance(peer_metadata, dict)
                    and isinstance(peer_metadata.get(name), dict)
                    and peer_metadata[name].get("optional") is True
                )
                edges.append({
                    "from": source_id, "from_name": source_name[:300], "to": target_id,
                    "name": name[:300], "requested": str(requested)[:300],
                    "relationship": relationship, "direct": package_path == "",
                    "optional": bool(optional),
                })
                if target_id is None:
                    issues.append(f"Unresolved npm dependency: {source_name} -> {name}")

    unresolved = sum(edge["to"] is None for edge in edges)
    status = "partial" if issues or unresolved else "resolved"
    source = {
        "ecosystem": "npm", "source_file": relative_path, "format": f"package-lock-v{version}",
        "status": status, "package_count": len(nodes), "edge_count": len(edges),
        "unresolved_edge_count": unresolved,
    }
    return nodes, edges, issues, source


def _npm_v1_graph(relative_path: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    root_dependencies = payload.get("dependencies")
    source = {
        "ecosystem": "npm", "source_file": relative_path, "format": "package-lock-v1",
        "status": "invalid", "package_count": 0, "edge_count": 0,
        "unresolved_edge_count": 0,
    }
    if not isinstance(root_dependencies, dict):
        return [], [], ["npm v1 lockfile has no top-level dependencies object."], source

    prefix = f"{relative_path}#"
    root_name = str(payload.get("name") or "project")
    root_id = prefix + "$root"
    packages = [{
        "id": root_id, "name": root_name[:300],
        "version": str(payload.get("version") or "")[:200] or None,
        "ecosystem": "npm", "source_file": relative_path,
        "package_path": "", "kind": "project",
    }]
    edges: list[dict[str, Any]] = []
    issues: list[str] = []
    package_entries: dict[str, dict[str, Any]] = {}
    stack: list[tuple[str, dict[str, Any]]] = [("", root_dependencies)]
    while stack:
        parent_path, children = stack.pop()
        for raw_name, entry in children.items():
            name = str(raw_name)
            if not isinstance(entry, dict):
                issues.append(f"Ignored malformed npm v1 package entry: {name[:300]}.")
                continue
            package_path = f"{parent_path}/node_modules/{name}" if parent_path else f"node_modules/{name}"
            if package_path in package_entries:
                issues.append(f"Duplicate npm v1 install path: {package_path[:500]}.")
                continue
            package_entries[package_path] = entry
            nested = entry.get("dependencies")
            if isinstance(nested, dict) and nested:
                stack.append((package_path, nested))

    package_ids: dict[str, str] = {}
    nodes_by_id: dict[str, dict[str, Any]] = {}
    for package_path, entry in package_entries.items():
        name = str(entry.get("name") or _package_name_from_path(package_path)).strip()
        version = entry.get("version")
        if not name or version is None:
            issues.append(f"npm v1 package has no name or resolved version: {package_path[:500]}.")
            continue
        node_id = prefix + package_path
        node = {
            "id": node_id, "name": name[:300], "version": str(version)[:200],
            "ecosystem": "npm", "source_file": relative_path,
            "package_path": package_path[:1_000], "kind": "package",
        }
        packages.append(node)
        package_ids[package_path] = node_id
        nodes_by_id[node_id] = node

    def append_edge(source_id: str, source_name: str, package_path: str, dependency_name: str,
                    requested: Any, direct: bool, relationship: str, optional: bool) -> None:
        target_path = _npm_target_path(package_path, dependency_name, package_ids)
        target_id = package_ids.get(target_path or "")
        edges.append({
            "from": source_id, "from_name": source_name[:300], "to": target_id,
            "name": dependency_name[:300], "requested": str(requested)[:300],
            "relationship": relationship, "direct": direct, "optional": optional,
        })
        if target_id is None:
            issues.append(f"Unresolved npm v1 dependency: {source_name} -> {dependency_name}.")

    for name, entry in root_dependencies.items():
        if not isinstance(entry, dict):
            continue
        relationship = "optional" if entry.get("optional") else "development" if entry.get("dev") else "dependency"
        append_edge(root_id, root_name, "", str(name), entry.get("version") or "", True,
                    relationship, bool(entry.get("optional")))

    for package_path, entry in package_entries.items():
        source_id = package_ids.get(package_path)
        if source_id is None:
            continue
        source_node = nodes_by_id[source_id]
        requirements = entry.get("requires", {})
        if not isinstance(requirements, dict):
            issues.append(f"npm v1 requirements are malformed for {source_node['name']}.")
            continue
        for dependency_name, requested in requirements.items():
            append_edge(source_id, source_node["name"], package_path, str(dependency_name),
                        requested, False, "dependency", False)

    unresolved = sum(edge["to"] is None for edge in edges)
    source.update({
        "status": "partial" if issues or unresolved else "resolved",
        "package_count": len(packages), "edge_count": len(edges),
        "unresolved_edge_count": unresolved,
    })
    return packages, edges, issues, source


def _stable_source(source: Any) -> str:
    if isinstance(source, dict):
        return json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(source or "")


def _uv_graph(relative_path: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    schema_version = payload.get("version")
    source = {
        "ecosystem": "python-uv", "source_file": relative_path,
        "format": f"uv-lock-v{schema_version}", "status": "unsupported",
        "package_count": 0, "edge_count": 0, "unresolved_edge_count": 0,
    }
    if schema_version != 1:
        return [], [], [f"Unsupported uv.lock schema version: {schema_version!r}; expected 1."], source
    rows = payload.get("package")
    if not isinstance(rows, list):
        source["status"] = "invalid"
        return [], [], ["uv.lock has no package array."], source

    prefix = f"{relative_path}#uv:"
    packages: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    issues: list[str] = []
    records: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    roots: set[int] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            issues.append(f"Ignored malformed uv package row at index {index}.")
            continue
        name = str(row.get("name") or "").strip()
        version = str(row.get("version") or "").strip()
        if not name or not version:
            issues.append(f"uv package at index {index} has no name or resolved version.")
            continue
        lock_source = row.get("source") if isinstance(row.get("source"), dict) else {}
        node_id = f"{prefix}{index}:{name.casefold()}@{version}"
        editable_path = lock_source.get("editable") or lock_source.get("virtual")
        is_root = isinstance(editable_path, str) and editable_path.replace("\\", "/").rstrip("/") in {".", ""}
        node = {
            "id": node_id, "name": name[:300], "version": version[:200],
            "ecosystem": "python-uv", "source_file": relative_path,
            "package_path": _stable_source(lock_source)[:1_000],
            "kind": "project" if is_root else "package",
        }
        packages.append(node)
        records.append((index, row, node))
        by_name.setdefault(name.casefold(), []).append(node)
        if is_root:
            roots.add(index)

    if not roots and records:
        issues.append("uv.lock has no editable or virtual workspace-root package; direct edges cannot be identified.")
    nodes_by_id = {node["id"]: node for node in packages}
    for index, row, source_node in records:
        dependencies = row.get("dependencies", [])
        if not isinstance(dependencies, list):
            issues.append(f"uv dependencies are malformed for {source_node['name']}.")
            continue
        for dependency in dependencies:
            if not isinstance(dependency, dict) or not str(dependency.get("name") or "").strip():
                issues.append(f"Ignored malformed uv dependency for {source_node['name']}.")
                continue
            name = str(dependency["name"]).strip()
            candidates = list(by_name.get(name.casefold(), []))
            requested_version = str(dependency.get("version") or "").strip()
            if requested_version:
                candidates = [node for node in candidates if node["version"] == requested_version]
            requested_source = dependency.get("source")
            if requested_source:
                source_value = _stable_source(requested_source)
                candidates = [node for node in candidates if node.get("package_path") == source_value]
            target_node = candidates[0] if len(candidates) == 1 else None
            marker = dependency.get("marker")
            optional = bool(dependency.get("optional")) or bool(dependency.get("extra"))
            edges.append({
                "from": source_node["id"], "from_name": source_node["name"],
                "to": target_node["id"] if target_node else None, "name": name[:300],
                "requested": requested_version or None, "relationship": "dependency",
                "direct": index in roots, "optional": optional,
                "marker": str(marker)[:500] if marker else None,
            })
            if target_node is None:
                reason = "ambiguous" if candidates else "unresolved"
                issues.append(f"{reason.capitalize()} uv dependency: {source_node['name']} -> {name}.")

    unresolved = sum(edge["to"] is None for edge in edges)
    source.update({
        "status": "partial" if issues or unresolved else "resolved",
        "package_count": len(packages), "edge_count": len(edges),
        "unresolved_edge_count": unresolved,
    })
    return packages, edges, issues, source


def _cargo_dependency(value: Any) -> tuple[str, str | None, str | None] | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    source = None
    if raw.endswith(")") and " (" in raw:
        raw, _, source_part = raw.rpartition(" (")
        source = source_part[:-1]
    parts = raw.split()
    if not parts or len(parts) > 2:
        return None
    name = parts[0]
    if not re.fullmatch(r"[A-Za-z0-9_.+-]+", name):
        return None
    version = parts[1] if len(parts) == 2 else None
    return name, version, source


def _cargo_graph(relative_path: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    schema_version = payload.get("version", 1)
    source = {
        "ecosystem": "rust-cargo", "source_file": relative_path,
        "format": f"Cargo.lock-v{schema_version}", "status": "unsupported",
        "package_count": 0, "edge_count": 0, "unresolved_edge_count": 0,
    }
    if schema_version not in {1, 2, 3, 4}:
        return [], [], [f"Unsupported Cargo.lock schema version: {schema_version!r}."], source
    rows = payload.get("package")
    if not isinstance(rows, list):
        source["status"] = "invalid"
        return [], [], ["Cargo.lock has no package array."], source

    prefix = f"{relative_path}#cargo:"
    packages: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    issues: list[str] = []
    records: list[tuple[dict[str, Any], dict[str, Any]]] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            issues.append(f"Ignored malformed Cargo package row at index {index}.")
            continue
        name = str(row.get("name") or "").strip()
        version = str(row.get("version") or "").strip()
        if not name or not version:
            issues.append(f"Cargo package at index {index} has no name or resolved version.")
            continue
        package_source = str(row.get("source") or "")
        node_id = f"{prefix}{index}:{name.casefold()}@{version}"
        node = {
            "id": node_id, "name": name[:300], "version": version[:200],
            "ecosystem": "rust-cargo", "source_file": relative_path,
            "package_path": package_source[:1_000] or None,
            "kind": "package" if package_source else "project",
        }
        packages.append(node)
        records.append((row, node))
        by_name.setdefault(name.casefold(), []).append(node)

    roots = {node["id"] for row, node in records if not row.get("source")}
    if not roots and records:
        issues.append("Cargo.lock contains no source-less workspace package; direct dependency boundaries are unknown.")
    for row, source_node in records:
        dependencies = row.get("dependencies", [])
        if not isinstance(dependencies, list):
            issues.append(f"Cargo dependencies are malformed for {source_node['name']}.")
            continue
        for raw_dependency in dependencies:
            parsed = _cargo_dependency(raw_dependency)
            if parsed is None:
                issues.append(f"Ignored malformed Cargo dependency for {source_node['name']}.")
                continue
            name, requested_version, requested_source = parsed
            candidates = list(by_name.get(name.casefold(), []))
            if requested_version:
                candidates = [node for node in candidates if node["version"] == requested_version]
            if requested_source:
                candidates = [node for node in candidates if node.get("package_path") == requested_source]
            target_node = candidates[0] if len(candidates) == 1 else None
            edges.append({
                "from": source_node["id"], "from_name": source_node["name"],
                "to": target_node["id"] if target_node else None, "name": name[:300],
                "requested": requested_version, "relationship": "dependency",
                "direct": source_node["id"] in roots, "optional": False,
            })
            if target_node is None:
                reason = "ambiguous" if candidates else "unresolved"
                issues.append(f"{reason.capitalize()} Cargo dependency: {source_node['name']} -> {name}.")

    unresolved = sum(edge["to"] is None for edge in edges)
    source.update({
        "status": "partial" if issues or unresolved else "resolved",
        "package_count": len(packages), "edge_count": len(edges),
        "unresolved_edge_count": unresolved,
    })
    return packages, edges, issues, source


def _nuget_package_key(value: str) -> tuple[str, str | None]:
    name, separator, version = value.rpartition("/")
    return (name, version if separator else None)


def _nuget_exact_version(requirement: str) -> str | None:
    value = requirement.strip()
    if value.startswith("[") and value.endswith("]") and "," not in value:
        value = value[1:-1].strip()
    if not value or any(token in value for token in (",", "*", ">", "<")):
        return None
    return value


def _nuget_graph(relative_path: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    source = {
        "ecosystem": "nuget", "source_file": relative_path,
        "format": f"NuGet-project-assets-v{payload.get('version', 'unknown')}",
        "status": "invalid", "package_count": 0, "edge_count": 0,
        "unresolved_edge_count": 0,
    }
    targets = payload.get("targets")
    if not isinstance(targets, dict) or not targets:
        return [], [], ["NuGet assets file has no target-framework graph."], source

    project = payload.get("project") if isinstance(payload.get("project"), dict) else {}
    restore = project.get("restore") if isinstance(project.get("restore"), dict) else {}
    project_name = str(restore.get("projectName") or "project")
    project_version = str(restore.get("projectVersion") or "")
    prefix = f"{relative_path}#nuget:"
    packages: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    issues: list[str] = []
    libraries = payload.get("libraries") if isinstance(payload.get("libraries"), dict) else {}
    project_frameworks = project.get("frameworks") if isinstance(project.get("frameworks"), dict) else {}

    for target_framework, target_rows in targets.items():
        if not isinstance(target_rows, dict):
            issues.append(f"Ignored malformed NuGet target graph: {str(target_framework)[:200]}.")
            continue
        target_framework = str(target_framework)
        framework_key = target_framework.split("/", 1)[0]
        framework_info = next((value for key, value in project_frameworks.items()
                               if str(key).casefold() == framework_key.casefold()
                               and isinstance(value, dict)), None)
        declared_dependencies = framework_info.get("dependencies", {}) if isinstance(framework_info, dict) else {}
        if not isinstance(declared_dependencies, dict):
            declared_dependencies = {}
            issues.append(f"NuGet root dependencies are malformed for {target_framework}.")
        root_id = f"{prefix}{target_framework}#$root"
        root_node = {
            "id": root_id, "name": project_name[:300],
            "version": project_version[:200] or None, "ecosystem": "nuget",
            "source_file": relative_path, "package_path": None, "kind": "project",
            "target_framework": target_framework[:200],
        }
        packages.append(root_node)
        node_by_key: dict[str, dict[str, Any]] = {}
        row_by_key: dict[str, dict[str, Any]] = {}
        root_keys: set[str] = set()
        for package_key, row in target_rows.items():
            if not isinstance(row, dict):
                issues.append(f"Ignored malformed NuGet library row: {str(package_key)[:300]}.")
                continue
            package_key = str(package_key)
            name, version = _nuget_package_key(package_key)
            library = libraries.get(package_key) if isinstance(libraries.get(package_key), dict) else {}
            package_type = str(row.get("type") or library.get("type") or "package").casefold()
            is_root = package_type == "project" and name.casefold() == project_name.casefold()
            if is_root and (not project_version or version == project_version):
                node = root_node
                root_keys.add(package_key)
            else:
                node_id = f"{prefix}{target_framework}#{package_key}"
                node = {
                    "id": node_id, "name": name[:300], "version": (version or "")[:200] or None,
                    "ecosystem": "nuget", "source_file": relative_path,
                    "package_path": str(library.get("path") or "")[:1_000] or None,
                    "kind": "project" if package_type == "project" else "package",
                    "target_framework": target_framework[:200],
                }
                packages.append(node)
            node_by_key[package_key] = node
            row_by_key[package_key] = row

        for package_key, row in row_by_key.items():
            source_node = node_by_key[package_key]
            is_root = package_key in root_keys
            dependencies = row.get("dependencies", {})
            if not isinstance(dependencies, dict):
                issues.append(f"NuGet dependencies are malformed for {source_node['name']} ({target_framework}).")
                continue
            for name, requested in dependencies.items():
                declared = declared_dependencies.get(name) if is_root else None
                if isinstance(declared, dict):
                    requested = declared.get("version") or requested
                elif isinstance(declared, str):
                    requested = declared
                name = str(name)
                candidates = [
                    node for key, node in node_by_key.items()
                    if _nuget_package_key(key)[0].casefold() == name.casefold()
                ]
                if len(candidates) > 1:
                    exact_version = _nuget_exact_version(str(requested))
                    exact = [node for node in candidates if node.get("version") == exact_version] if exact_version else []
                    if len(exact) == 1:
                        candidates = exact
                target_node = candidates[0] if len(candidates) == 1 else None
                edges.append({
                    "from": source_node["id"], "from_name": source_node["name"],
                    "to": target_node["id"] if target_node else None, "name": name[:300],
                    "requested": str(requested)[:300], "relationship": "dependency",
                    "direct": is_root, "optional": False,
                    "target_framework": target_framework[:200],
                })
                if target_node is None:
                    reason = "ambiguous" if candidates else "unresolved"
                    issues.append(f"{reason.capitalize()} NuGet dependency: {source_node['name']} -> {name} ({target_framework}).")

        if not root_keys:
            if framework_info is None:
                issues.append(f"NuGet root dependency metadata is unavailable for {target_framework}.")
                continue
            for name, requirement in declared_dependencies.items():
                candidates = [
                    node for key, node in node_by_key.items()
                    if _nuget_package_key(key)[0].casefold() == str(name).casefold()
                ]
                if len(candidates) > 1:
                    exact_version = _nuget_exact_version(str(requirement))
                    exact = [node for node in candidates if node.get("version") == exact_version] if exact_version else []
                    if len(exact) == 1:
                        candidates = exact
                target_node = candidates[0] if len(candidates) == 1 else None
                edges.append({
                    "from": root_id, "from_name": project_name[:300],
                    "to": target_node["id"] if target_node else None, "name": str(name)[:300],
                    "requested": str(requirement)[:300], "relationship": "dependency",
                    "direct": True, "optional": False,
                    "target_framework": target_framework[:200],
                })
                if target_node is None:
                    issues.append(f"Unresolved NuGet root dependency: {name} ({target_framework}).")

    unresolved = sum(edge["to"] is None for edge in edges)
    source.update({
        "status": "partial" if issues or unresolved else "resolved",
        "package_count": len(packages), "edge_count": len(edges),
        "unresolved_edge_count": unresolved,
    })
    return packages, edges, issues, source


def _cyclonedx_graph(relative_path: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    issues: list[str] = []
    prefix = f"{relative_path}#"
    components = payload.get("components")
    if not isinstance(components, list):
        components = []
        issues.append("CycloneDX SBOM has no components array.")
    component_ids: dict[str, str] = {}
    component_names: dict[str, str] = {}
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    root_component = metadata.get("component") if isinstance(metadata.get("component"), dict) else None
    root_ref = str(root_component.get("bom-ref") or "$root") if root_component else "$root"
    root_name = str((root_component or {}).get("name") or "project")
    root_id = prefix + root_ref
    component_ref_set = {
        str(component.get("bom-ref")) for component in components
        if isinstance(component, dict) and component.get("bom-ref")
    }
    root_is_component = root_component is not None and root_ref in component_ref_set
    if not root_is_component:
        nodes.append({
            "id": root_id, "name": root_name[:300],
            "version": str((root_component or {}).get("version") or "")[:200] or None,
            "ecosystem": "cyclonedx", "source_file": relative_path,
            "package_path": None, "kind": "project",
        })
    component_rows: list[tuple[str, dict[str, Any]]] = []
    for index, component in enumerate(components):
        if not isinstance(component, dict):
            issues.append(f"Ignored malformed CycloneDX component at index {index}.")
            continue
        ref = str(component.get("bom-ref") or f"component-{index}")
        name = str(component.get("name") or ref)
        node_id = prefix + ref
        component_ids[ref] = node_id
        component_names[ref] = name
        nodes.append({
            "id": node_id, "name": name[:300],
            "version": str(component.get("version") or "")[:200] or None,
            "ecosystem": "cyclonedx", "source_file": relative_path,
            "package_path": str(component.get("purl") or "")[:1_000] or None,
            "kind": str(component.get("type") or "library")[:80],
        })
        component_rows.append((ref, component))

    if root_is_component:
        root_id = component_ids[root_ref]

    dependencies = payload.get("dependencies")
    if not isinstance(dependencies, list):
        dependencies = []
        issues.append("CycloneDX SBOM has no dependency relationships array.")
    name_by_id = {node["id"]: node["name"] for node in nodes}
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            issues.append("Ignored malformed CycloneDX dependency row.")
            continue
        ref = str(dependency.get("ref") or "")
        source_id = root_id if ref == root_ref else component_ids.get(ref)
        if source_id is None:
            issues.append(f"CycloneDX dependency source is missing: {ref[:300]}")
            continue
        targets = dependency.get("dependsOn")
        if not isinstance(targets, list):
            issues.append(f"CycloneDX dependency targets are malformed: {ref[:300]}")
            continue
        for target in targets:
            target_ref = str(target)
            target_id = component_ids.get(target_ref)
            edges.append({
                "from": source_id, "from_name": name_by_id.get(source_id, root_name)[:300],
                "to": target_id, "name": component_names.get(target_ref, target_ref)[:300],
                "requested": None, "relationship": "dependency", "direct": ref == root_ref,
                "optional": False,
            })
            if target_id is None:
                issues.append(f"CycloneDX dependency target is missing: {target_ref[:300]}")

    unresolved = sum(edge["to"] is None for edge in edges)
    status = "partial" if issues or unresolved else "resolved"
    source = {
        "ecosystem": "cyclonedx", "source_file": relative_path,
        "format": f"CycloneDX-{payload.get('specVersion') or 'unknown'}",
        "status": status, "package_count": len(nodes), "edge_count": len(edges),
        "unresolved_edge_count": unresolved,
    }
    return nodes, edges, issues, source


def _scan_sources(root: Path, selected_file: Path | None) -> tuple[list[Path], list[str], bool]:
    if selected_file is not None:
        if selected_file.name.casefold() in _UNSUPPORTED_LOCK_NAMES:
            return [], [candidate_relative(root, selected_file)], False
        return [selected_file], [], False
    found: list[Path] = []
    unsupported: list[str] = []
    incomplete = False
    entries_seen = 0
    for directory, names, filenames in os.walk(root, followlinks=False):
        current = Path(directory)
        names[:] = sorted(name for name in names if name.casefold() not in _SKIP_DIRS
                          and not (current / name).is_symlink())
        entries_seen += len(names) + len(filenames)
        if entries_seen > _MAX_SCAN_ENTRIES:
            incomplete = True
            break
        for filename in filenames:
            lowered = filename.casefold()
            if (lowered in _LOCK_NAMES or lowered in _SBOM_NAMES or lowered.endswith(".cdx.json")
                    or lowered == "project.assets.json"):
                candidate = current / filename
                if not candidate.is_symlink():
                    found.append(candidate)
            elif lowered in _UNSUPPORTED_LOCK_NAMES:
                candidate = current / filename
                if not candidate.is_symlink():
                    unsupported.append(candidate_relative(root, candidate))
            if len(found) >= _MAX_LOCK_FILES:
                incomplete = True
                break
        if incomplete:
            break
    return sorted(found), sorted(set(unsupported)), incomplete


def candidate_relative(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _parse_source(relative_path: str, content: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    filename = Path(relative_path).name.casefold()
    if filename in {"uv.lock", "cargo.lock"}:
        ecosystem = "uv" if filename == "uv.lock" else "cargo"
        try:
            payload = tomllib.loads(content.decode("utf-8-sig"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            issue = f"{relative_path}: {type(exc).__name__}: {exc}"
            return [], [], [issue], {
                "ecosystem": "python-uv" if ecosystem == "uv" else "rust-cargo",
                "source_file": relative_path, "format": f"{ecosystem}-lock-unknown",
                "status": "invalid", "package_count": 0, "edge_count": 0,
                "unresolved_edge_count": 0,
            }
        if not isinstance(payload, dict):
            issue = f"{relative_path}: lock root is not a table."
            return [], [], [issue], {
                "ecosystem": "python-uv" if ecosystem == "uv" else "rust-cargo",
                "source_file": relative_path, "format": f"{ecosystem}-lock-unknown",
                "status": "invalid", "package_count": 0, "edge_count": 0,
                "unresolved_edge_count": 0,
            }
        return _uv_graph(relative_path, payload) if ecosystem == "uv" else _cargo_graph(relative_path, payload)
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        issue = f"{relative_path}: {type(exc).__name__}: {exc}"
        return [], [], [issue], {
            "ecosystem": "unknown", "source_file": relative_path, "format": "unknown",
            "status": "invalid", "package_count": 0, "edge_count": 0,
            "unresolved_edge_count": 0,
        }
    if not isinstance(payload, dict):
        issue = f"{relative_path}: lock or SBOM root is not an object."
        return [], [], [issue], {
            "ecosystem": "unknown", "source_file": relative_path, "format": "unknown",
            "status": "invalid", "package_count": 0, "edge_count": 0,
            "unresolved_edge_count": 0,
        }
    if filename == "project.assets.json":
        return _nuget_graph(relative_path, payload)
    if filename in {"package-lock.json", "npm-shrinkwrap.json"}:
        return _npm_graph(relative_path, payload)
    if str(payload.get("bomFormat") or "").casefold() == "cyclonedx":
        return _cyclonedx_graph(relative_path, payload)
    issue = f"{relative_path}: JSON file is not a supported lockfile or CycloneDX SBOM."
    return [], [], [issue], {
        "ecosystem": "unknown", "source_file": relative_path, "format": "unknown",
        "status": "unsupported", "package_count": 0, "edge_count": 0,
        "unresolved_edge_count": 0,
    }


def _result_json(result: dict[str, Any]) -> str:
    result["workspace"] = str(result.get("workspace") or "")[:300]
    original_sources = result.get("sources") if isinstance(result.get("sources"), list) else []
    sources = []
    for source in original_sources[:8]:
        if not isinstance(source, dict):
            continue
        sources.append({
            "ecosystem": str(source.get("ecosystem") or "")[:80],
            "source_file": str(source.get("source_file") or "")[:240],
            "format": str(source.get("format") or "")[:100],
            "status": str(source.get("status") or "")[:30],
            "package_count": int(source.get("package_count") or 0),
            "edge_count": int(source.get("edge_count") or 0),
            "unresolved_edge_count": int(source.get("unresolved_edge_count") or 0),
        })
    result["sources"] = sources
    result["sources_truncated"] = int(result.get("source_offset") or 0) + len(sources) < int(
        result.get("sources_total") or len(original_sources)
    )
    result["next_source_offset"] = (
        int(result.get("source_offset") or 0) + len(sources) if result["sources_truncated"] else None
    )

    original_unsupported = result.get("unsupported_sources") if isinstance(result.get("unsupported_sources"), list) else []
    unsupported = []
    for item in original_unsupported[:8]:
        if isinstance(item, dict):
            unsupported.append({
                "source_file": str(item.get("source_file") or "")[:300],
                "status": str(item.get("status") or "unsupported")[:30],
            })
    result["unsupported_sources"] = unsupported
    result["unsupported_sources_truncated"] = int(result.get("unsupported_source_offset") or 0) + len(
        unsupported
    ) < int(result.get("unsupported_sources_total") or len(original_unsupported))
    result["next_unsupported_source_offset"] = (
        int(result.get("unsupported_source_offset") or 0) + len(unsupported)
        if result["unsupported_sources_truncated"] else None
    )

    original_issues = result.get("issues") if isinstance(result.get("issues"), list) else []
    result["issues"] = [str(issue)[:240] for issue in original_issues[:8]]
    issue_page_more = int(result.get("issue_offset") or 0) + len(result["issues"]) < int(
        result.get("issues_total") or len(original_issues)
    )
    result["issues_content_truncated"] = any(len(str(issue)) > 240 for issue in original_issues[:8])
    result["issues_truncated"] = issue_page_more or result["issues_content_truncated"]
    result["next_issue_offset"] = (
        int(result.get("issue_offset") or 0) + len(result["issues"]) if issue_page_more else None
    )

    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    while len(encoded) > _MAX_RESULT_CHARS and (result["packages"] or result["edges"]):
        if len(result["packages"]) >= len(result["edges"]) and result["packages"]:
            result["packages"].pop()
            result["next_package_offset"] = result["package_offset"] + len(result["packages"])
            result["packages_truncated"] = result["next_package_offset"] < result["packages_total"]
        elif result["edges"]:
            result["edges"].pop()
            result["next_edge_offset"] = result["edge_offset"] + len(result["edges"])
            result["edges_truncated"] = result["next_edge_offset"] < result["edges_total"]
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > _MAX_RESULT_CHARS:
        encoded = json.dumps({
            "success": bool(result.get("success")),
            "error": "dependency_graph_metadata_exceeds_output_limit",
            "resolution_status": result.get("resolution_status"),
            "snapshot": result.get("snapshot"),
            "packages_total": result.get("packages_total", 0),
            "edges_total": result.get("edges_total", 0),
            "issues_total": result.get("issues_total", 0),
            "scan_incomplete": result.get("scan_incomplete", True),
        }, ensure_ascii=False, separators=(",", ":"))
    return encoded


def dependency_resolution_tool(
    ws: Any,
    path: str = ".",
    package_offset: int = 0,
    edge_offset: int = 0,
    issue_offset: int = 0,
    source_offset: int = 0,
    unsupported_source_offset: int = 0,
    limit: int = 15,
    snapshot: str = "",
) -> str:
    if any(isinstance(value, bool) or not isinstance(value, int)
           for value in (
               package_offset, edge_offset, issue_offset, source_offset,
               unsupported_source_offset, limit,
           )):
        return json.dumps({"success": False, "error": "paging_arguments_must_be_integers"})
    if any(offset < 0 for offset in (
        package_offset, edge_offset, issue_offset, source_offset, unsupported_source_offset,
    )) or not 1 <= limit <= _MAX_PAGE:
        return json.dumps({"success": False, "error": "invalid_paging_arguments",
                           "limit_minimum": 1, "limit_maximum": _MAX_PAGE})
    try:
        selected = ws.resolve(path)
    except Exception as exc:
        return json.dumps({"success": False, "error": f"invalid_path: {exc}"}, ensure_ascii=False)
    selected_file = selected if selected.is_file() else None
    root = selected.parent if selected_file else selected
    if not root.is_dir():
        return json.dumps({"success": False, "error": "project_directory_not_found"})

    try:
        root = root.resolve(strict=True)
        if selected_file is not None:
            selected_file = selected_file.resolve(strict=True)
            selected_file.relative_to(Path(ws.root).resolve(strict=True))
    except (OSError, ValueError):
        return json.dumps({"success": False, "error": "selected_path_outside_workspace_or_missing"})

    files, unsupported, scan_incomplete = _scan_sources(root, selected_file)
    contents: list[tuple[Path, str, bytes]] = []
    total_bytes = 0
    issues: list[str] = []
    for file_path in files:
        relative = candidate_relative(root, file_path)
        try:
            size = file_path.stat().st_size
            if size > _MAX_LOCK_BYTES:
                issues.append(f"{relative}: source exceeds {_MAX_LOCK_BYTES} bytes.")
                scan_incomplete = True
                continue
            if total_bytes + size > _MAX_TOTAL_BYTES:
                issues.append("Total lockfile input limit reached.")
                scan_incomplete = True
                break
            content = file_path.read_bytes()
        except OSError as exc:
            issues.append(f"{relative}: {type(exc).__name__}: {exc}")
            scan_incomplete = True
            continue
        total_bytes += len(content)
        contents.append((file_path, relative, content))

    unsupported_snapshots: list[tuple[str, bytes]] = []
    for relative in unsupported:
        file_path = root.joinpath(*relative.split("/"))
        try:
            resolved_path = file_path.resolve(strict=True)
            resolved_path.relative_to(root)
            stat = resolved_path.stat()
            if stat.st_size > _MAX_LOCK_BYTES or total_bytes + stat.st_size > _MAX_TOTAL_BYTES:
                issues.append(f"{relative}: unsupported lock evidence exceeds the snapshot read limit.")
                scan_incomplete = True
                marker = f"oversized:{stat.st_size}:{stat.st_mtime_ns}".encode("ascii", "replace")
                unsupported_snapshots.append((relative, hashlib.sha256(marker).digest()))
                continue
            content = resolved_path.read_bytes()
            total_bytes += len(content)
            unsupported_snapshots.append((relative, hashlib.sha256(content).digest()))
        except (OSError, ValueError) as exc:
            issues.append(f"{relative}: unsupported lock evidence could not be snapshotted ({type(exc).__name__}).")
            scan_incomplete = True
            unsupported_snapshots.append((relative, hashlib.sha256(b"unavailable").digest()))

    digest = hashlib.sha256()
    for _, relative, content in sorted(contents, key=lambda row: row[1].casefold()):
        digest.update(relative.encode("utf-8", "replace"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(content).digest())
    for relative, content_hash in sorted(unsupported_snapshots, key=lambda row: row[0].casefold()):
        digest.update(relative.encode("utf-8", "replace"))
        digest.update(b"\0unsupported\0")
        digest.update(content_hash)
    current_snapshot = digest.hexdigest()
    if snapshot and snapshot != current_snapshot:
        return json.dumps({"success": False, "error": "snapshot_changed",
                           "expected_snapshot": snapshot, "current_snapshot": current_snapshot},
                          ensure_ascii=False)

    packages: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for _, relative, content in contents:
        parsed_packages, parsed_edges, source_issues, source = _parse_source(relative, content)
        packages.extend(parsed_packages)
        edges.extend(parsed_edges)
        issues.extend(
            issue if str(issue).startswith(f"{relative}:") else f"{relative}: {issue}"
            for issue in source_issues
        )
        sources.append(source)
        if len(packages) > _MAX_PACKAGES or len(edges) > _MAX_EDGES:
            issues.append("Resolved graph size limit reached; graph is incomplete.")
            scan_incomplete = True
            packages = packages[:_MAX_PACKAGES]
            edges = edges[:_MAX_EDGES]
            break

    unsupported_sources = [{"source_file": item, "status": "unsupported"} for item in unsupported]
    has_resolved_data = bool(packages or edges)
    if not has_resolved_data:
        resolution_status = "partial" if issues or unsupported or scan_incomplete else "unresolved"
    else:
        resolution_status = "resolved" if not issues and not unsupported and not scan_incomplete \
            and all(source.get("status") == "resolved" for source in sources) else "partial"
    package_page = packages[package_offset:package_offset + limit]
    edge_page = edges[edge_offset:edge_offset + limit]
    source_page = sources[source_offset:source_offset + limit]
    unsupported_page = unsupported_sources[
        unsupported_source_offset:unsupported_source_offset + limit
    ]
    issue_page = issues[issue_offset:issue_offset + limit]
    result = {
        "success": True,
        "workspace": str(root),
        "resolution_status": resolution_status,
        "resolution_basis": "existing_lockfile_or_sbom",
        "fresh_resolution_performed": False,
        "version_constraints_validated": False,
        "snapshot": current_snapshot,
        "sources_total": len(sources),
        "source_offset": source_offset,
        "sources": source_page,
        "sources_truncated": source_offset + len(source_page) < len(sources),
        "next_source_offset": source_offset + len(source_page) if source_offset + len(source_page) < len(sources) else None,
        "unsupported_sources_total": len(unsupported_sources),
        "unsupported_source_offset": unsupported_source_offset,
        "unsupported_sources": unsupported_page,
        "unsupported_sources_truncated": unsupported_source_offset + len(unsupported_page) < len(unsupported_sources),
        "next_unsupported_source_offset": unsupported_source_offset + len(unsupported_page) if unsupported_source_offset + len(unsupported_page) < len(unsupported_sources) else None,
        "packages_total": len(packages),
        "edges_total": len(edges),
        "direct_dependency_count": sum(bool(edge.get("direct")) and edge.get("to") is not None for edge in edges),
        "transitive_dependency_count": sum(not edge.get("direct") and edge.get("to") is not None for edge in edges),
        "unresolved_edge_count": sum(edge.get("to") is None for edge in edges),
        "package_offset": package_offset,
        "edge_offset": edge_offset,
        "packages": package_page,
        "edges": edge_page,
        "packages_truncated": package_offset + len(package_page) < len(packages),
        "edges_truncated": edge_offset + len(edge_page) < len(edges),
        "next_package_offset": package_offset + len(package_page) if package_offset + len(package_page) < len(packages) else None,
        "next_edge_offset": edge_offset + len(edge_page) if edge_offset + len(edge_page) < len(edges) else None,
        "issue_offset": issue_offset,
        "issues": issue_page,
        "issues_total": len(issues),
        "scan_incomplete": scan_incomplete,
        "network_used": False,
        "project_files_modified": False,
    }
    return _result_json(result)
