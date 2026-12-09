from __future__ import annotations

import ast
import json
import hashlib
import os
import shlex
import re
import tomllib
import sqlite3
import urllib.parse
import io
import keyword
import logging
import threading
import tokenize
from collections import Counter, OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import Any


_LANGUAGES = {
    ".py": "Python", ".pyi": "Python", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".cs": "C#", ".c": "C", ".h": "C/C++ header", ".cpp": "C++", ".hpp": "C++",
    ".rs": "Rust", ".go": "Go", ".java": "Java", ".rb": "Ruby", ".php": "PHP",
    ".kt": "Kotlin", ".kts": "Kotlin", ".swift": "Swift", ".fs": "F#", ".fsx": "F#",
    ".vb": "Visual Basic", ".cc": "C++", ".cxx": "C++", ".hxx": "C++",
    ".sh": "Shell", ".bash": "Shell", ".ps1": "PowerShell", ".html": "HTML",
    ".css": "CSS", ".scss": "SCSS", ".sql": "SQL", ".lua": "Lua", ".dart": "Dart",
}
_MANIFESTS = {
    "package.json": ("Node package manifest", "Node.js"), "pnpm-lock.yaml": ("pnpm", "Node.js"),
    "yarn.lock": ("Yarn", "Node.js"), "package-lock.json": ("npm", "Node.js"),
    "pyproject.toml": ("Python package manifest", "Python"), "requirements.txt": ("Python requirements", "Python"),
    "poetry.lock": ("Poetry", "Python"), "uv.lock": ("uv", "Python"),
    "cargo.toml": ("Cargo", "Rust"), "go.mod": ("Go modules", "Go"),
    "pom.xml": ("Maven", "Java"), "build.gradle": ("Gradle", "Java"),
    "build.gradle.kts": ("Gradle", "Java/Kotlin"),
    "cmakelists.txt": ("CMake", "C/C++"), "makefile": ("Make", "multiple"),
    "meson.build": ("Meson", "multiple"), "justfile": ("Just", "multiple"),
    "pipfile.lock": ("Pipenv", "Python"), "pdm.lock": ("PDM", "Python"),
    "bun.lockb": ("Bun", "Node.js"), "bun.lock": ("Bun", "Node.js"),
    "composer.json": ("Composer", "PHP"), "gemfile.lock": ("Bundler", "Ruby"),
}
_SHEBANGS = {
    "python": "Python", "python3": "Python", "node": "JavaScript",
    "bash": "Shell", "sh": "Shell", "zsh": "Shell", "ruby": "Ruby",
}

_CALL_GRAPH_MAX_FILE_BYTES = 2_000_000
_CALL_GRAPH_MAX_TOTAL_BYTES = 32_000_000
_CALL_GRAPH_CACHE_MAX_ENTRIES = 4
_CALL_GRAPH_CACHE_MAX_BYTES = 16_000_000
_CALL_GRAPH_CACHE: OrderedDict[tuple[str, str, int, str], tuple[dict[str, Any], int]] = OrderedDict()
_CALL_GRAPH_CACHE_BYTES = 0
_CALL_GRAPH_CACHE_LOCK = threading.RLock()
_CALL_GRAPH_PARSE_CACHE_MAX_ENTRIES = 256
_CALL_GRAPH_PARSE_CACHE_MAX_BYTES = 64_000_000
_CALL_GRAPH_PARSE_CACHE: OrderedDict[
    tuple[str, str, str, str, str], tuple[str, ast.Module, dict[str, str] | None, int]
] = OrderedDict()
_CALL_GRAPH_PARSE_CACHE_BYTES = 0
_FRAMEWORK_DEPENDENCIES = {
    "react": "React", "next": "Next.js", "vue": "Vue", "nuxt": "Nuxt",
    "svelte": "Svelte", "@angular/core": "Angular", "express": "Express",
    "fastify": "Fastify", "electron": "Electron", "vite": "Vite",
}
_PYTHON_FRAMEWORKS = {
    "django": "Django", "flask": "Flask", "fastapi": "FastAPI",
    "starlette": "Starlette", "pytest": "pytest", "streamlit": "Streamlit",
    "django-rest-framework": "Django REST framework",
}
_CONFIG_SCOPE_BY_NAME = {
    ".editorconfig": "editor formatting",
    ".gitignore": "Git repository rules",
    ".gitattributes": "Git repository attributes",
    ".gitmodules": "Git submodule configuration",
    ".npmrc": "npm configuration",
    "package.json": "Node package and tooling",
    "pyproject.toml": "Python package and tooling",
    "requirements.txt": "Python dependency configuration",
    "pytest.ini": "pytest configuration",
    "tox.ini": "tox test configuration",
    "mypy.ini": "mypy type-checker configuration",
    "ruff.toml": "Ruff lint configuration",
    ".ruff.toml": "Ruff lint configuration",
    "tsconfig.json": "TypeScript compiler",
    "jsconfig.json": "JavaScript project paths",
    "dockerfile": "container image build",
    "docker-compose.yml": "container services",
    "docker-compose.yaml": "container services",
    "compose.yml": "container services",
    "compose.yaml": "container services",
    "devcontainer.json": "development container",
    "launch.json": "IDE launch configuration",
    "settings.json": "IDE workspace settings",
}
_CONFIG_STEMS = frozenset({
    "config", "settings", "appsettings", "application", "database",
    "logging", "nginx", "gunicorn", "uvicorn", "service",
})
_CONFIG_SUFFIXES = frozenset({
    ".cfg", ".conf", ".ini", ".properties", ".toml", ".yaml", ".yml",
})
_DEPENDENCY_MAX_FILE_BYTES = 1_000_000
_DEPENDENCY_MAX_TOTAL_BYTES = 32_000_000
_DEPENDENCY_MAX_FILES = 300
_ARCHITECTURE_MAX_FILE_BYTES = 4 * 1024 * 1024
_ARCHITECTURE_MAX_TOTAL_BYTES = 128 * 1024 * 1024
_CONTENT_MAX_FILE_BYTES = 256_000
_CONTENT_MAX_TOTAL_BYTES = 32_000_000
_CONTENT_MAX_FILES = 200
_CONTENT_GRAMMARS = (
    ("python", "Python", {"function_definition", "class_definition", "import_statement", "import_from_statement"}, re.compile(r"(?m)^\s*(?:async\s+def|def|class|from|import)\s+")),
    ("javascript", "JavaScript", {"function_declaration", "class_declaration", "import_statement", "export_statement"}, re.compile(r"(?m)^\s*(?:export|import|function|class|const|let|var)\b|=>")),
    ("typescript", "TypeScript", {"function_declaration", "class_declaration", "interface_declaration", "type_alias_declaration", "enum_declaration", "import_statement", "export_statement"}, re.compile(r"(?m)^\s*(?:export|import|function|class|interface|type|enum|const|let|var)\b|:\s*(?:string|number|boolean|unknown|any)\b")),
    ("tsx", "TypeScript", {"function_declaration", "class_declaration", "interface_declaration", "type_alias_declaration", "jsx_element", "import_statement", "export_statement"}, re.compile(r"(?m)^\s*(?:export|import|function|class|interface|type|enum|const|let|var)\b|<[A-Z][A-Za-z0-9]*[\s/>]")),
    ("go", "Go", {"package_clause", "function_declaration", "type_declaration"}, re.compile(r"(?m)^\s*(?:package\s+[A-Za-z_]|func\s+)")),
    ("rust", "Rust", {"function_item", "struct_item", "enum_item", "use_declaration", "impl_item"}, re.compile(r"(?m)^\s*(?:#\s*\[|(?:pub(?:\([^)]*\))?\s+)?(?:fn|struct|enum|trait|impl|use)\b)")),
    ("java", "Java", {"class_declaration", "interface_declaration", "package_declaration", "import_declaration"}, re.compile(r"(?m)^\s*(?:package|import|public|private|protected|class|interface|enum)\b")),
    ("csharp", "C#", {"class_declaration", "interface_declaration", "namespace_declaration", "method_declaration", "using_directive"}, re.compile(r"(?m)^\s*(?:using|namespace|public|private|protected|internal|class|interface|struct|enum)\b")),
    ("c", "C", {"function_definition", "preproc_include"}, re.compile(r"(?m)^\s*#\s*(?:include|define)\b|^\s*(?:static\s+|inline\s+|unsigned\s+|int\s+|void\s+|char\s+)\w+\s*\(")),
    ("cpp", "C++", {"function_definition", "preproc_include", "class_specifier", "namespace_definition"}, re.compile(r"(?m)^\s*#\s*(?:include|define)\b|^\s*(?:static\s+|inline\s+|unsigned\s+|int\s+|void\s+|char\s+|class\s+|namespace\s+)\w+")),
    ("html", "HTML", {"doctype", "element"}, re.compile(r"(?is)<(?:!doctype|html|head|body|[a-z][a-z0-9-]*)(?:\s|>)")),
    ("css", "CSS", {"rule_set", "media_statement"}, re.compile(r"(?m)^\s*[^/{}@][^{}\r\n]{0,120}\{\s*[\w-]+\s*:")),
)


@lru_cache(maxsize=16)
def _content_parser(language: str):
    from tree_sitter_language_pack import get_parser

    return get_parser(language)


def _content_language_candidates(source: bytes) -> tuple[list[str], str | None]:
    if b"\0" in source:
        return [], "binary_content"
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], "non_utf8_content"
    matched: set[str] = set()
    type_script_specific = False
    source = source.removeprefix(b"\xef\xbb\xbf")
    try:
        for grammar, display_name, strong_nodes, signature_pattern in _CONTENT_GRAMMARS:
            if not signature_pattern.search(text):
                continue
            root = _content_parser(grammar).parse(source).root_node
            if root.has_error:
                continue
            stack = [root]
            found_nodes: set[str] = set()
            while stack:
                node = stack.pop()
                if node.type in strong_nodes:
                    found_nodes.add(node.type)
                if grammar in {"typescript", "tsx"} and node.type in {
                    "type_annotation", "interface_declaration", "type_alias_declaration",
                    "type_assertion", "as_expression", "enum_declaration",
                }:
                    type_script_specific = True
                stack.extend(reversed(node.named_children))
            if found_nodes:
                matched.add(display_name)
    except Exception as exc:
        return [], f"parser_unavailable:{type(exc).__name__}"
    if type_script_specific:
        matched.discard("JavaScript")
    return sorted(matched), None


def _package_frameworks(path: Path) -> tuple[list[dict[str, str]], str | None]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(1_000_001)
        if len(raw) > 1_000_000:
            return [], "manifest_too_large"
        package = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(package, dict):
            return [], "manifest_not_object"
        found = []
        issues = []
        for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            dependencies = package.get(section, {})
            if not isinstance(dependencies, dict):
                issues.append(f"invalid_dependency_section:{section}")
                continue
            for name, version in dependencies.items():
                framework = _FRAMEWORK_DEPENDENCIES.get(name)
                if framework:
                    if not isinstance(version, str):
                        issues.append(f"invalid_requirement:{section}")
                        continue
                    source_kind = "registry"
                    if version.startswith(("git+", "git://", "https://", "http://", "ssh://")) or "@" in version:
                        source_kind = "external_reference"
                    found.append({"framework": framework, "dependency": name,
                                  "version": version[:120] if source_kind == "registry" else "",
                                  "source_kind": source_kind, "section": section})
        return found, "; ".join(issues) or None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "manifest_unreadable_or_invalid"


def _python_frameworks(path: Path) -> tuple[list[dict[str, str]], str | None]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(1_000_001)
        if len(raw) > 1_000_000:
            return [], "manifest_too_large"
        data = tomllib.loads(raw.decode("utf-8-sig"))
        project = data.get("project", {})
        if not isinstance(project, dict):
            return [], "project_not_object"
        sections = [("project.dependencies", project.get("dependencies", []))]
        optional = project.get("optional-dependencies", {})
        issues = []
        dynamic = project.get("dynamic", [])
        if isinstance(dynamic, list) and any(item in {"dependencies", "optional-dependencies"} for item in dynamic if isinstance(item, str)):
            issues.append("dynamic_dependencies_not_resolved")
        if isinstance(optional, dict):
            sections.extend((f"project.optional-dependencies.{key}", value) for key, value in optional.items())
        else:
            issues.append("invalid_dependency_section:project.optional-dependencies")
        found = []
        from packaging.requirements import InvalidRequirement, Requirement
        for section, requirements in sections:
            if not isinstance(requirements, list):
                issues.append(f"invalid_dependency_section:{section}")
                continue
            for raw_requirement in requirements:
                if not isinstance(raw_requirement, str):
                    issues.append(f"invalid_requirement:{section}")
                    continue
                try:
                    requirement = Requirement(raw_requirement)
                except InvalidRequirement:
                    issues.append(f"invalid_requirement:{section}")
                    continue
                name = re.sub(r"[-_.]+", "-", requirement.name).lower()
                framework = _PYTHON_FRAMEWORKS.get(name)
                if framework:
                    found.append({"framework": framework, "dependency": name,
                                  "version": str(requirement.specifier)[:120], "section": section,
                                  "marker": str(requirement.marker or "")[:200],
                                  "extras": ",".join(sorted(requirement.extras))[:120]})
        tool = data.get("tool", {})
        poetry = tool.get("poetry", {}) if isinstance(tool, dict) else {}
        if isinstance(poetry, dict):
            poetry_sections = [("tool.poetry.dependencies", poetry.get("dependencies", {}))]
            groups = poetry.get("group", {})
            if isinstance(groups, dict):
                for group, value in groups.items():
                    if isinstance(value, dict):
                        poetry_sections.append((f"tool.poetry.group.{group}.dependencies", value.get("dependencies", {})))
            for section, dependencies in poetry_sections:
                if not isinstance(dependencies, dict):
                    issues.append(f"invalid_dependency_section:{section}")
                    continue
                for raw_name, specification in dependencies.items():
                    name = re.sub(r"[-_.]+", "-", raw_name).lower()
                    framework = _PYTHON_FRAMEWORKS.get(name)
                    if not framework:
                        continue
                    version = specification if isinstance(specification, str) else (
                        specification.get("version", "") if isinstance(specification, dict) else "")
                    if not isinstance(version, str):
                        issues.append(f"invalid_requirement:{section}")
                        continue
                    item = {"framework": framework, "dependency": name,
                            "version": version[:120], "section": section}
                    if isinstance(specification, dict):
                        for key in ("markers", "python", "platform", "optional", "extras"):
                            if key in specification:
                                item[key] = str(specification[key])[:200]
                        for key in ("git", "path", "url"):
                            if key in specification:
                                item["source_kind"] = key
                    found.append(item)
        return found, "; ".join(dict.fromkeys(issues))[:500] or None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "manifest_unreadable_or_invalid"


def _requirements_frameworks(path: Path) -> tuple[list[dict[str, str]], str | None]:
    from packaging.requirements import InvalidRequirement, Requirement
    try:
        with path.open("rb") as handle:
            raw = handle.read(1_000_001)
        if len(raw) > 1_000_000:
            return [], "manifest_too_large"
        found = []
        unresolved = False
        for line_number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
            line = line.split(" #", 1)[0].strip()
            if not line or line.startswith("#"):
                continue
            try:
                requirement = Requirement(line)
            except InvalidRequirement:
                unresolved = True
                continue
            name = re.sub(r"[-_.]+", "-", requirement.name).lower()
            if name in _PYTHON_FRAMEWORKS:
                found.append({"framework": _PYTHON_FRAMEWORKS[name], "dependency": name,
                              "version": str(requirement.specifier)[:120],
                              "section": f"line {line_number}",
                              "marker": str(requirement.marker or "")[:200],
                              "extras": ",".join(sorted(requirement.extras))[:120]})
        return found, "unsupported_requirements_entries" if unresolved else None
    except (OSError, UnicodeError, ValueError):
        return [], "manifest_unreadable_or_invalid"


def _safe_dependency_version(value: Any) -> tuple[str, str]:
    if not isinstance(value, str):
        return "", "unknown"
    raw = value.strip()
    lowered = raw.casefold()
    if lowered.startswith(("workspace:", "catalog:")):
        return "", "workspace"
    if lowered.startswith(("file:", "link:", "path:", "../", "./", ".\\")):
        return "", "local_path"
    if lowered.startswith(("git+", "git://", "http://", "https://", "ssh://")):
        return "", "external_reference"
    if len(raw) <= 160 and re.fullmatch(r"[A-Za-z0-9.*~^<>=!|,+() _-]*", raw):
        return raw, "registry"
    return "", "external_reference"


def _node_dependencies(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
        if len(raw) > _DEPENDENCY_MAX_FILE_BYTES:
            return [], "manifest_too_large"
        package = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(package, dict):
            return [], "manifest_not_object"
        project_name = package.get("name") if isinstance(package.get("name"), str) else ""
        found: list[dict[str, Any]] = []
        issues: list[str] = []
        for section in (
            "dependencies", "devDependencies", "peerDependencies",
            "optionalDependencies",
        ):
            values = package.get(section, {})
            if not isinstance(values, dict):
                issues.append(f"invalid_dependency_section:{section}")
                continue
            for name, value in values.items():
                if not isinstance(name, str) or not name.strip():
                    issues.append(f"invalid_dependency_name:{section}")
                    continue
                raw_version = value
                source_kind = "registry"
                if isinstance(value, dict):
                    reference = next((value[key] for key in ("git", "url", "path", "file", "workspace")
                                      if isinstance(value.get(key), str)), None)
                    if reference is not None:
                        raw_version = reference
                    elif isinstance(value.get("version"), str):
                        raw_version = value["version"]
                    else:
                        issues.append(f"invalid_requirement:{section}")
                        raw_version = ""
                requirement, detected_source = _safe_dependency_version(raw_version)
                if isinstance(value, dict) and detected_source == "registry" and raw_version:
                    source_kind = "registry"
                else:
                    source_kind = detected_source
                found.append({
                    "ecosystem": "Node.js",
                    "declaring_project": project_name[:200],
                    "name": name[:200],
                    "requirement": requirement,
                    "section": section,
                    "source_kind": source_kind,
                    "relationship": "declares",
                    "marker": "",
                    "extras": [],
                })
        return found, "; ".join(dict.fromkeys(issues))[:500] or None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "manifest_unreadable_or_invalid"


def _python_dependency_row(
    project_name: str, name: str, requirement: str, section: str, *,
    marker: str = "", extras: list[str] | None = None,
    source_kind: str = "registry",
) -> dict[str, Any]:
    clean_requirement, detected_source = _safe_dependency_version(requirement)
    if source_kind != "registry":
        clean_requirement = ""
    elif detected_source != "registry":
        source_kind = detected_source
        clean_requirement = ""
    return {
        "ecosystem": "Python",
        "declaring_project": project_name[:200],
        "name": name[:200],
        "requirement": clean_requirement,
        "section": section[:200],
        "source_kind": source_kind,
        "relationship": "declares",
        "marker": marker[:200],
        "extras": sorted(extras or [])[:30],
    }


def _python_dependencies(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    from packaging.requirements import InvalidRequirement, Requirement

    try:
        with path.open("rb") as handle:
            raw = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
        if len(raw) > _DEPENDENCY_MAX_FILE_BYTES:
            return [], "manifest_too_large"
        found: list[dict[str, Any]] = []
        issues: list[str] = []
        if path.name.casefold() == "requirements.txt":
            for line_number, raw_line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
                line = raw_line.split(" #", 1)[0].strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    requirement = Requirement(line)
                except InvalidRequirement:
                    issues.append("unsupported_requirements_entries")
                    continue
                source_kind = "external_reference" if requirement.url else "registry"
                found.append(_python_dependency_row(
                    "", requirement.name, str(requirement.specifier),
                    f"line {line_number}", marker=str(requirement.marker or ""),
                    extras=sorted(requirement.extras), source_kind=source_kind,
                ))
            return found, "; ".join(dict.fromkeys(issues))[:500] or None

        data = tomllib.loads(raw.decode("utf-8-sig"))
        project = data.get("project", {})
        if not isinstance(project, dict):
            return [], "project_not_object"
        project_name = project.get("name") if isinstance(project.get("name"), str) else ""
        dynamic = project.get("dynamic", [])
        if isinstance(dynamic, list) and "dependencies" in dynamic:
            issues.append("dynamic_dependencies_not_resolved")
        declared = project.get("dependencies", [])
        if not isinstance(declared, list):
            issues.append("invalid_dependency_section:project.dependencies")
        else:
            for raw_requirement in declared:
                if not isinstance(raw_requirement, str):
                    issues.append("invalid_requirement:project.dependencies")
                    continue
                try:
                    requirement = Requirement(raw_requirement)
                except InvalidRequirement:
                    issues.append("invalid_requirement:project.dependencies")
                    continue
                found.append(_python_dependency_row(
                    project_name, requirement.name, str(requirement.specifier),
                    "project.dependencies", marker=str(requirement.marker or ""),
                    extras=sorted(requirement.extras),
                    source_kind="external_reference" if requirement.url else "registry",
                ))
        optional = project.get("optional-dependencies", {})
        if not isinstance(optional, dict):
            issues.append("invalid_dependency_section:project.optional-dependencies")
        else:
            for group, requirements in optional.items():
                if not isinstance(requirements, list):
                    issues.append(f"invalid_dependency_section:project.optional-dependencies.{group}")
                    continue
                for raw_requirement in requirements:
                    if not isinstance(raw_requirement, str):
                        issues.append(f"invalid_requirement:project.optional-dependencies.{group}")
                        continue
                    try:
                        requirement = Requirement(raw_requirement)
                    except InvalidRequirement:
                        issues.append(f"invalid_requirement:project.optional-dependencies.{group}")
                        continue
                    found.append(_python_dependency_row(
                        project_name, requirement.name, str(requirement.specifier),
                        f"project.optional-dependencies.{group}",
                        marker=str(requirement.marker or ""),
                        extras=sorted(requirement.extras),
                        source_kind="external_reference" if requirement.url else "registry",
                    ))
        tool = data.get("tool", {})
        poetry = tool.get("poetry", {}) if isinstance(tool, dict) else {}
        if isinstance(poetry, dict):
            poetry_groups = [("tool.poetry.dependencies", poetry.get("dependencies", {}))]
            groups = poetry.get("group", {})
            if isinstance(groups, dict):
                poetry_groups.extend(
                    (f"tool.poetry.group.{group}.dependencies", values.get("dependencies", {}))
                    for group, values in groups.items() if isinstance(values, dict)
                )
            for section, values in poetry_groups:
                if not isinstance(values, dict):
                    issues.append(f"invalid_dependency_section:{section}")
                    continue
                for name, specification in values.items():
                    if name.casefold() == "python":
                        continue
                    metadata = specification if isinstance(specification, dict) else {}
                    version = specification if isinstance(specification, str) else str(metadata.get("version") or "")
                    source = next((key for key in ("git", "url", "path") if key in metadata), "registry")
                    source_kind = (
                        "external_reference" if source in {"git", "url"}
                        else "local_path" if source == "path"
                        else "registry"
                    )
                    marker = str(metadata.get("markers") or metadata.get("python") or "")
                    found.append(_python_dependency_row(
                        project_name, str(name), version, section,
                        marker=marker, source_kind=source_kind,
                    ))
        return found, "; ".join(dict.fromkeys(issues))[:500] or None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "manifest_unreadable_or_invalid"


def _go_dependencies(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
        if len(raw) > _DEPENDENCY_MAX_FILE_BYTES:
            return [], "manifest_too_large"
        text = raw.decode("utf-8-sig")
        module_name = ""
        mode = ""
        requirements: list[tuple[str, str, str, int]] = []
        replacements: dict[str, str] = {}
        issues: list[str] = []

        def fields(value: str) -> list[str]:
            try:
                return shlex.split(value, comments=False, posix=True)
            except ValueError:
                return []

        for line_number, raw_line in enumerate(text.splitlines(), 1):
            code, _comment_sep, comment = raw_line.partition("//")
            stripped = code.strip()
            if not stripped:
                continue
            if mode:
                if stripped == ")":
                    mode = ""
                    continue
                directive = mode
                value = stripped
            else:
                parts = stripped.split(None, 1)
                directive = parts[0]
                value = parts[1].strip() if len(parts) > 1 else ""
                if directive == "module":
                    parsed = fields(value)
                    if parsed:
                        module_name = parsed[0]
                    else:
                        issues.append(f"invalid_module_directive:line_{line_number}")
                    continue
                if directive not in {"require", "replace"}:
                    continue
                if value.startswith("("):
                    mode = directive
                    continue
            parsed = fields(value)
            if directive == "require":
                if len(parsed) < 2:
                    issues.append(f"invalid_requirement:line_{line_number}")
                    continue
                marker = "indirect" if "indirect" in comment else ""
                requirements.append((parsed[0], parsed[1], marker, line_number))
            elif directive == "replace":
                if "=>" not in parsed:
                    issues.append(f"invalid_replace:line_{line_number}")
                    continue
                arrow = parsed.index("=>")
                if arrow < 1 or arrow + 1 >= len(parsed):
                    issues.append(f"invalid_replace:line_{line_number}")
                    continue
                replacements[parsed[0]] = parsed[arrow + 1]
        if mode:
            issues.append(f"unterminated_{mode}_block")
        if not module_name:
            issues.append("module_directive_missing")

        found: list[dict[str, Any]] = []
        for name, raw_version, marker, line_number in requirements:
            version, version_kind = _safe_dependency_version(raw_version)
            replacement = replacements.get(name, "")
            if replacement.startswith(("./", "../", ".\\", "..\\", "\\\\")) or re.match(
                r"^[A-Za-z]:[\\/]", replacement):
                source_kind = "local_path"
            elif replacement:
                source_kind = "registry"
            else:
                source_kind = version_kind
            found.append({
                "ecosystem": "Go", "declaring_project": module_name[:200],
                "name": name[:200], "requirement": version,
                "section": "require", "source_kind": source_kind,
                "relationship": "declares", "marker": marker,
                "extras": [], "line": line_number,
                "replacement": replacement[:240] if replacement else "",
            })
        return found, "; ".join(dict.fromkeys(issues))[:500] or None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "manifest_unreadable_or_invalid"


def _cargo_dependencies(path: Path, workspace_root: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
        if len(raw) > _DEPENDENCY_MAX_FILE_BYTES:
            return [], "manifest_too_large"
        data = tomllib.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict):
            return [], "manifest_not_object"
        package = data.get("package", {})
        package_name = package.get("name", "") if isinstance(package, dict) else ""
        if not isinstance(package_name, str):
            package_name = ""
        local_workspace_deps = data.get("workspace", {}).get("dependencies", {}) if isinstance(data.get("workspace"), dict) else {}
        workspace_source = path
        if not isinstance(local_workspace_deps, dict):
            local_workspace_deps = {}
        workspace_deps = local_workspace_deps
        if not workspace_deps:
            root = workspace_root.resolve()
            current = path.parent.resolve()
            while current == root or root in current.parents:
                candidate = current / "Cargo.toml"
                try:
                    if candidate.resolve() != path.resolve() and candidate.is_file():
                        with candidate.open("rb") as handle:
                            candidate_raw = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
                        if len(candidate_raw) <= _DEPENDENCY_MAX_FILE_BYTES:
                            candidate_data = tomllib.loads(candidate_raw.decode("utf-8-sig"))
                            candidate_workspace = candidate_data.get("workspace", {})
                            if isinstance(candidate_workspace, dict) and isinstance(candidate_workspace.get("dependencies"), dict):
                                workspace_deps = candidate_workspace["dependencies"]
                                workspace_source = candidate
                                break
                except (OSError, UnicodeError, ValueError, RecursionError):
                    pass
                if current == root:
                    break
                current = current.parent

        found: list[dict[str, Any]] = []
        issues: list[str] = []

        def add_section(section: str, values: Any, marker: str = "", *, workspace_decl: bool = False) -> None:
            if not isinstance(values, dict):
                issues.append(f"invalid_dependency_section:{section}")
                return
            for alias, specification in values.items():
                if not isinstance(alias, str) or not alias.strip():
                    issues.append(f"invalid_dependency_name:{section}")
                    continue
                spec: dict[str, Any]
                if isinstance(specification, str):
                    spec = {"version": specification}
                elif isinstance(specification, dict):
                    spec = dict(specification)
                else:
                    issues.append(f"invalid_requirement:{section}")
                    continue
                inherited = spec.get("workspace") is True
                if inherited:
                    base = workspace_deps.get(alias)
                    if isinstance(base, str):
                        merged = {"version": base}
                    elif isinstance(base, dict):
                        merged = dict(base)
                    else:
                        issues.append(f"workspace_dependency_missing:{alias}")
                        merged = {}
                    merged.update({key: value for key, value in spec.items() if key != "workspace"})
                    spec = merged
                raw_version = spec.get("version")
                requirement, version_kind = _safe_dependency_version(raw_version)
                if isinstance(spec.get("path"), str):
                    source_kind = "local_path"
                elif any(isinstance(spec.get(key), str) for key in ("git", "registry")):
                    source_kind = "external_reference" if isinstance(spec.get("git"), str) else "registry"
                elif inherited and not requirement:
                    source_kind = "workspace"
                else:
                    source_kind = version_kind
                row_marker = marker
                if spec.get("optional") is True:
                    row_marker = ";".join(value for value in (row_marker, "optional") if value)
                features = spec.get("features", [])
                if not isinstance(features, list):
                    issues.append(f"invalid_features:{section}:{alias}")
                    features = []
                actual_name = spec.get("package", alias)
                found.append({
                    "ecosystem": "Rust", "declaring_project": package_name[:200],
                    "name": alias[:200], "package_name": actual_name[:200] if isinstance(actual_name, str) else alias[:200],
                    "requirement": requirement, "section": section[:200],
                    "source_kind": source_kind, "relationship": (
                        "workspace_declares" if workspace_decl else "inherits_workspace_declaration" if inherited else "declares"
                    ), "marker": row_marker[:300],
                    "extras": sorted(str(item)[:100] for item in features[:30]),
                    "workspace_manifest": str(workspace_source.name) if inherited else "",
                })

        for section in ("dependencies", "dev-dependencies", "build-dependencies"):
            add_section(section, data.get(section, {}))
        target_sections = data.get("target", {})
        if target_sections:
            if not isinstance(target_sections, dict):
                issues.append("invalid_dependency_section:target")
            else:
                for target, target_config in target_sections.items():
                    if not isinstance(target_config, dict):
                        issues.append(f"invalid_dependency_section:target.{target}")
                        continue
                    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                        if section in target_config:
                            add_section(f"target.{target}.{section}", target_config[section], str(target))
        if local_workspace_deps:
            add_section("workspace.dependencies", local_workspace_deps, workspace_decl=True)
        return found, "; ".join(dict.fromkeys(issues))[:500] or None
    except (OSError, UnicodeError, ValueError, RecursionError):
        return [], "manifest_unreadable_or_invalid"


def _interpreter_language(executable: str) -> str | None:
    name = executable.casefold()
    if name.startswith("python") and name[6:] and all(part.isascii() and part.isdigit() for part in name[6:].split(".")):
        return "Python"
    return _SHEBANGS.get(name)


def _configuration_descriptor(entry: Path, relative: str) -> dict[str, str] | None:
    name = entry.name.casefold()
    suffix = entry.suffix.casefold()
    parts = {part.casefold() for part in Path(relative).parts[:-1]}
    scope = _CONFIG_SCOPE_BY_NAME.get(name)
    if ".github" in parts and "workflows" in parts and suffix in {".yml", ".yaml"}:
        scope = "GitHub Actions automation"
    elif ".vscode" in parts:
        scope = "VS Code workspace"
    elif ".devcontainer" in parts:
        scope = "development container"
    elif name == ".env" or name.startswith(".env."):
        scope = "runtime environment"
    elif name in {"vite.config.js", "vite.config.ts", "vite.config.mjs", "vite.config.mts"}:
        scope = "Vite build and development server"
    elif name.startswith(("webpack.config.", "rollup.config.", "eslint.config.",
                          "prettier.config.", "jest.config.", "vitest.config.",
                          "playwright.config.")):
        scope = name.split(".config.", 1)[0].capitalize() + " tooling"
    elif scope is None and suffix in _CONFIG_SUFFIXES and entry.stem.casefold() in _CONFIG_STEMS:
        scope = "application or service configuration"
    elif scope is None and name in _MANIFESTS:
        tool, ecosystem = _MANIFESTS[name]
        scope = f"{ecosystem} {tool} manifest"
    elif scope is None and re.fullmatch(r"(?:appsettings|settings|config)(?:\.[^.]+)*\.json", name):
        scope = "application configuration"
    if scope is None:
        return None
    file_format = "dotenv" if name.startswith(".env") else suffix.removeprefix(".") or "extensionless"
    directory = str(Path(relative).parent).replace("\\", "/")
    return {
        "path": relative,
        "format": file_format,
        "scope": scope,
        "directory_scope": "workspace root" if directory == "." else directory,
        "basis": "filename convention; contents not read",
    }


def project_inventory(ws: Any, *, limit: int = 10000, manifest_offset: int = 0,
                      configuration_offset: int = 0, configuration_limit: int = 100,
                      dependency_offset: int = 0, dependency_limit: int = 100,
                      snapshot: str = "",
                      path: str = ".") -> tuple[bool, str]:
    """Collect bounded, evidence-labelled project language and manifest facts."""
    try:
        limit = int(limit)
        manifest_offset = int(manifest_offset)
        configuration_offset = int(configuration_offset)
        configuration_limit = int(configuration_limit)
        dependency_offset = int(dependency_offset)
        dependency_limit = int(dependency_limit)
        if not 1 <= limit <= 50000:
            return False, "FEHLER: limit muss zwischen 1 und 50000 liegen."
        if manifest_offset < 0:
            return False, "FEHLER: manifest_offset muss mindestens 0 sein."
        if configuration_offset < 0:
            return False, "FEHLER: configuration_offset muss mindestens 0 sein."
        if not 1 <= configuration_limit <= 500:
            return False, "FEHLER: configuration_limit muss zwischen 1 und 500 liegen."
        if dependency_offset < 0:
            return False, "FEHLER: dependency_offset muss mindestens 0 sein."
        if not 1 <= dependency_limit <= 500:
            return False, "FEHLER: dependency_limit muss zwischen 1 und 500 liegen."
        if (manifest_offset or configuration_offset or dependency_offset) and not snapshot:
            return False, "FEHLER: Für Seitenoffsets wird inventory_snapshot als snapshot benötigt."
        counts: Counter[str] = Counter()
        content_counts: Counter[str] = Counter()
        content_language_evidence: list[dict[str, str]] = []
        content_language_ambiguous: list[dict[str, Any]] = []
        content_ambiguous_count = 0
        content_candidates_seen = 0
        content_files_scanned = 0
        content_bytes_scanned = 0
        content_detection_skipped_large = 0
        content_detection_read_errors = 0
        content_detection_parser_errors = 0
        content_detection_unclassified = 0
        content_detection_limit_reached = False
        content_detection_complete = True
        shebang_counts: Counter[str] = Counter()
        shebang_read_errors = 0
        unrecognized_shebangs = 0
        shebang_evidence: list[dict[str, str]] = []
        unresolved_shebang_evidence: list[dict[str, str]] = []
        manifests: list[dict[str, str]] = []
        configurations: list[dict[str, str]] = []
        configuration_count = 0
        dependencies: list[dict[str, Any]] = []
        dependency_count = 0
        dependency_errors: list[dict[str, str]] = []
        dependency_error_count = 0
        dependency_manifests_seen = 0
        dependency_files_scanned = 0
        dependency_bytes_scanned = 0
        dependency_limit_reached = False
        dependency_snapshot_manifests_seen = 0
        dependency_snapshot_files_hashed = 0
        dependency_snapshot_bytes_hashed = 0
        dependency_snapshot_issue_count = 0
        dependency_snapshot_issues: list[dict[str, str]] = []
        dependency_snapshot_complete = True
        frameworks: list[dict[str, str]] = []
        framework_count = 0
        framework_errors: list[dict[str, str]] = []
        framework_error_count = 0
        manifest_count = 0
        entry_points: list[dict[str, str]] = []
        entry_point_count = 0
        scanned = 0
        more = False
        scan_digest = hashlib.sha256()
        scan_digest.update(f"limit={limit}\0".encode("ascii"))
        scan_digest.update(str(ws.root).encode("utf-8", errors="surrogatepass"))
        scan_digest.update(b"\0")
        target = ws.resolve(path)
        if not target.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        scan_digest.update(ws.rel(target).encode("utf-8", errors="surrogatepass"))
        scan_digest.update(b"\0")
        from tools import IGNORE_DIRS, _is_linklike

        def raise_walk_error(error: OSError) -> None:
            raise error

        def source_files():
            for directory, subdirs, files in os.walk(target, followlinks=False, onerror=raise_walk_error):
                parent = Path(directory)
                subdirs[:] = sorted((name for name in subdirs if name not in IGNORE_DIRS
                                     and not _is_linklike(parent / name)), key=str.casefold)
                for name in sorted(files, key=str.casefold):
                    entry = parent / name
                    if not _is_linklike(entry) and entry.is_file():
                        yield entry

        for entry in source_files():
            if scanned >= limit:
                more = True
                scan_digest.update(b"\0more-files")
                break
            scanned += 1
            scan_digest.update(ws.rel(entry).encode("utf-8", errors="surrogatepass"))
            scan_digest.update(b"\0")
            name = entry.name.casefold()
            if name in {"package.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml"}:
                dependency_snapshot_manifests_seen += 1
                relative_manifest = ws.rel(entry)
                scan_digest.update(b"dependency-manifest\0")
                scan_digest.update(relative_manifest.encode("utf-8", errors="surrogatepass"))
                scan_digest.update(b"\0")
                try:
                    before = entry.stat()
                    scan_digest.update(f"size={before.st_size};mtime_ns={before.st_mtime_ns}\0".encode("ascii"))
                    if dependency_snapshot_manifests_seen > _DEPENDENCY_MAX_FILES:
                        snapshot_issue = "dependency_manifest_count_limit_reached"
                    elif before.st_size < 0 or before.st_size > _DEPENDENCY_MAX_FILE_BYTES:
                        snapshot_issue = "manifest_content_outside_snapshot_size_limit"
                    elif dependency_snapshot_bytes_hashed + before.st_size > _DEPENDENCY_MAX_TOTAL_BYTES:
                        snapshot_issue = "dependency_snapshot_total_byte_limit_reached"
                    else:
                        with entry.open("rb") as handle:
                            manifest_bytes = handle.read(_DEPENDENCY_MAX_FILE_BYTES + 1)
                            after = os.fstat(handle.fileno())
                        if (len(manifest_bytes) != before.st_size
                                or len(manifest_bytes) > _DEPENDENCY_MAX_FILE_BYTES
                                or before.st_size != after.st_size
                                or before.st_mtime_ns != after.st_mtime_ns):
                            snapshot_issue = "manifest_changed_during_snapshot"
                        else:
                            dependency_snapshot_files_hashed += 1
                            dependency_snapshot_bytes_hashed += len(manifest_bytes)
                            scan_digest.update(b"content-sha256\0")
                            scan_digest.update(hashlib.sha256(manifest_bytes).digest())
                            snapshot_issue = None
                except OSError:
                    snapshot_issue = "manifest_content_unreadable_for_snapshot"
                if snapshot_issue:
                    dependency_snapshot_complete = False
                    dependency_snapshot_issue_count += 1
                    scan_digest.update(snapshot_issue.encode("ascii"))
                    scan_digest.update(b"\0")
                    if len(dependency_snapshot_issues) < 20:
                        dependency_snapshot_issues.append({"path": relative_manifest, "error": snapshot_issue})
            found_dependencies: list[dict[str, Any]] = []
            dependency_error = None
            if name in {"package.json", "pyproject.toml", "requirements.txt", "go.mod", "cargo.toml"}:
                dependency_manifests_seen += 1
                try:
                    dependency_size = entry.stat().st_size
                except OSError:
                    dependency_size = -1
                if dependency_manifests_seen > _DEPENDENCY_MAX_FILES:
                    dependency_limit_reached = True
                    dependency_error = "dependency_manifest_count_limit_reached"
                elif dependency_size < 0:
                    dependency_error = "manifest_unreadable_or_invalid"
                elif dependency_size > _DEPENDENCY_MAX_FILE_BYTES:
                    dependency_error = "manifest_too_large"
                elif dependency_bytes_scanned + dependency_size > _DEPENDENCY_MAX_TOTAL_BYTES:
                    dependency_limit_reached = True
                    dependency_error = "dependency_total_byte_limit_reached"
                else:
                    dependency_bytes_scanned += dependency_size
                    dependency_files_scanned += 1
                    if name == "package.json":
                        found_dependencies, dependency_error = _node_dependencies(entry)
                    elif name == "go.mod":
                        found_dependencies, dependency_error = _go_dependencies(entry)
                    elif name == "cargo.toml":
                        found_dependencies, dependency_error = _cargo_dependencies(entry, ws.root)
                    else:
                        found_dependencies, dependency_error = _python_dependencies(entry)
            if dependency_error:
                dependency_error_count += 1
                if len(dependency_errors) < 20:
                    dependency_errors.append({
                        "path": ws.rel(entry), "error": dependency_error,
                    })
            for dependency in found_dependencies:
                dependency_count += 1
                if (dependency_count > dependency_offset
                        and len(dependencies) < dependency_limit):
                    dependencies.append({"path": ws.rel(entry), **dependency})
            configuration = _configuration_descriptor(entry, ws.rel(entry))
            manifest_configuration = (
                name in _MANIFESTS
                or entry.suffix.casefold() in {".csproj", ".fsproj", ".vbproj", ".sln", ".slnx"}
            )
            if configuration and not manifest_configuration:
                configuration_count += 1
                if (configuration_count > configuration_offset
                        and len(configurations) < configuration_limit):
                    configurations.append(configuration)
            if name in {"__main__.py", "main.py", "app.py", "server.py", "main.go", "main.rs", "index.js", "index.ts"}:
                entry_point_count += 1
                if len(entry_points) < 50:
                    entry_points.append({"path": ws.rel(entry), "basis": "conventional filename; execution not verified"})
            if name in {"package.json", "pyproject.toml", "requirements.txt"}:
                found, error = (_package_frameworks(entry) if name == "package.json"
                                else _python_frameworks(entry) if name == "pyproject.toml"
                                else _requirements_frameworks(entry))
                if error:
                    framework_error_count += 1
                    if len(framework_errors) < 20:
                        framework_errors.append({"path": ws.rel(entry), "error": error})
                for item in found:
                    framework_count += 1
                    if len(frameworks) < 50:
                        frameworks.append({"path": ws.rel(entry), **item})
            language = _LANGUAGES.get(entry.suffix.casefold())
            if language:
                counts[language] += 1
            elif not entry.suffix and not entry.name.startswith("."):
                try:
                    with entry.open("rb") as handle:
                        first = handle.readline(512).decode("utf-8", errors="replace").strip()
                    if first.startswith("#!"):
                        try:
                            words = shlex.split(first[2:], posix=True)
                        except ValueError:
                            words = []
                        if len(words) > 2 and words[1] == "-S" and len(words) == 3 and " " in words[2]:
                            try:
                                words = words[:2] + shlex.split(words[2], posix=True)
                            except ValueError:
                                words = []
                        executable = words[0].replace("\\", "/").rsplit("/", 1)[-1] if words else ""
                        if executable == "env":
                            executable = next((word for word in words[1:] if not word.startswith("-") and "=" not in word), "")
                        executable = executable.replace("\\", "/").rsplit("/", 1)[-1]
                        detected = _interpreter_language(executable)
                        if detected:
                            shebang_counts[detected] += 1
                            if len(shebang_evidence) < 20:
                                shebang_evidence.append({"path": ws.rel(entry), "language": detected,
                                                         "interpreter": executable})
                        else:
                            unrecognized_shebangs += 1
                            if len(unresolved_shebang_evidence) < 20:
                                unresolved_shebang_evidence.append({"path": ws.rel(entry),
                                                                   "interpreter": executable[:120]})
                except OSError:
                    shebang_read_errors += 1
            suffix = entry.suffix.casefold()
            if suffix not in _LANGUAGES and (not suffix or suffix in {".txt", ".src", ".inc", ".code", ".script"}):
                content_candidates_seen += 1
                if content_candidates_seen > _CONTENT_MAX_FILES:
                    content_detection_complete = False
                    content_detection_limit_reached = True
                elif entry.name.startswith("."):
                    content_detection_unclassified += 1
                else:
                    try:
                        file_size = entry.stat().st_size
                        if file_size > _CONTENT_MAX_FILE_BYTES:
                            content_detection_skipped_large += 1
                            content_detection_complete = False
                        elif content_bytes_scanned + file_size > _CONTENT_MAX_TOTAL_BYTES:
                            content_detection_complete = False
                            content_detection_limit_reached = True
                        else:
                            with entry.open("rb") as handle:
                                source = handle.read(_CONTENT_MAX_FILE_BYTES + 1)
                            if len(source) > _CONTENT_MAX_FILE_BYTES:
                                content_detection_skipped_large += 1
                                content_detection_complete = False
                            else:
                                content_files_scanned += 1
                                content_bytes_scanned += len(source)
                                if source.startswith(b"#!"):
                                    content_detection_unclassified += 1
                                else:
                                    candidates, content_error = _content_language_candidates(source)
                                    if content_error and content_error.startswith("parser_unavailable:"):
                                        content_detection_parser_errors += 1
                                        content_detection_complete = False
                                    elif content_error:
                                        content_detection_unclassified += 1
                                    elif len(candidates) == 1:
                                        language = candidates[0]
                                        content_counts[language] += 1
                                        if len(content_language_evidence) < 50:
                                            content_language_evidence.append({
                                                "path": ws.rel(entry),
                                                "language": language,
                                                "basis": "unique error-free Tree-sitter grammar signature",
                                            })
                                    elif len(candidates) > 1:
                                        content_ambiguous_count += 1
                                        if len(content_language_ambiguous) < 50:
                                            content_language_ambiguous.append({
                                                "path": ws.rel(entry),
                                                "candidates": candidates,
                                            })
                                    else:
                                        content_detection_unclassified += 1
                    except OSError:
                        content_detection_read_errors += 1
                        content_detection_complete = False
            manifest = _MANIFESTS.get(name)
            if manifest is None and entry.suffix.casefold() in {".csproj", ".fsproj", ".vbproj", ".sln", ".slnx"}:
                manifest = ("MSBuild/.NET", ".NET")
            if manifest:
                manifest_count += 1
                if manifest_count > manifest_offset and len(manifests) < 100:
                    tool, ecosystem = manifest
                    manifests.append({"path": ws.rel(entry), "tool": tool, "ecosystem": ecosystem})
        current_snapshot = scan_digest.hexdigest()
        if snapshot and dependency_offset and not dependency_snapshot_complete:
            return False, "FEHLER: Abhängigkeitspagination kann nicht sicher fortgesetzt werden, weil mindestens ein Manifestinhalt außerhalb des Snapshot-Limits liegt oder nicht lesbar war. Workspace-Pfad eingrenzen und bei dependency_offset=0 neu beginnen."
        if snapshot and snapshot != current_snapshot:
            return False, "FEHLER: Projektinventar hat sich geändert; Pagination mit manifest_offset=0 neu beginnen."
        if manifest_offset > manifest_count:
            return False, "FEHLER: manifest_offset liegt hinter den beobachteten Manifesten; Inventar neu beginnen."
        if configuration_offset > configuration_count:
            return False, "FEHLER: configuration_offset liegt hinter den beobachteten Konfigurationen; Inventar neu beginnen."
        if dependency_offset > dependency_count:
            return False, "FEHLER: dependency_offset liegt hinter den beobachteten Abhängigkeiten; Inventar neu beginnen."
        content_detection_complete = content_detection_complete and not more
        payload = {
            "success": True, "files_scanned": scanned,
            "path": ws.rel(target),
            "scan_complete": not more, "language_file_counts": dict(sorted(counts.items())),
            "content_language_file_counts": dict(sorted(content_counts.items())),
            "content_language_evidence": content_language_evidence,
            "content_language_evidence_truncated": sum(content_counts.values()) > len(content_language_evidence),
            "content_language_ambiguous": content_language_ambiguous,
            "content_language_ambiguous_truncated": content_ambiguous_count > len(content_language_ambiguous),
            "content_detection_candidates_seen": content_candidates_seen,
            "content_detection_files_scanned": content_files_scanned,
            "content_detection_bytes_scanned": content_bytes_scanned,
            "content_detection_skipped_large": content_detection_skipped_large,
            "content_detection_read_errors": content_detection_read_errors,
            "content_detection_parser_errors": content_detection_parser_errors,
            "content_detection_unclassified": content_detection_unclassified,
            "content_detection_limit_reached": content_detection_limit_reached,
            "content_detection_complete": content_detection_complete,
            "content_detection_grammars": sorted({display_name for _grammar, display_name, _nodes, _pattern in _CONTENT_GRAMMARS}),
            "content_detection_method": "bounded Tree-sitter signatures for extensionless and selected text-like files; ambiguous grammars are reported without choosing one",
            "shebang_language_file_counts": dict(sorted(shebang_counts.items())),
            "shebang_read_errors": shebang_read_errors,
            "unrecognized_shebangs": unrecognized_shebangs,
            "unresolved_shebang_evidence": unresolved_shebang_evidence,
            "unresolved_shebang_evidence_truncated": unrecognized_shebangs > len(unresolved_shebang_evidence),
            "shebang_evidence": shebang_evidence,
            "shebang_evidence_truncated": sum(shebang_counts.values()) > len(shebang_evidence),
            "shebang_coverage_complete": not more and not shebang_read_errors and not unrecognized_shebangs,
            "inventory_snapshot": current_snapshot,
            "manifests": manifests, "manifest_limit": 100,
            "manifest_count_observed": manifest_count,
            "manifest_offset": manifest_offset,
            "framework_evidence": frameworks,
            "entry_point_candidates": entry_points,
            "entry_point_count_observed": entry_point_count,
            "entry_points_truncated": entry_point_count > len(entry_points),
            "framework_count_observed": framework_count,
            "framework_evidence_truncated": framework_count > len(frameworks),
            "framework_errors": framework_errors,
            "framework_error_count": framework_error_count,
            "framework_errors_truncated": framework_error_count > len(framework_errors),
            "framework_coverage": "partial: package.json, pyproject.toml PEP 621/Poetry dependencies and requirements.txt entries; markers are reported, not evaluated; other sources are not inspected",
            "next_manifest_offset": manifest_offset + len(manifests),
            "manifests_truncated": manifest_count > manifest_offset + len(manifests),
            "configuration_evidence": configurations,
            "configuration_limit": configuration_limit,
            "configuration_count_observed": configuration_count,
            "configuration_offset": configuration_offset,
            "next_configuration_offset": configuration_offset + len(configurations),
            "configuration_evidence_truncated": configuration_count > configuration_offset + len(configurations),
            "configuration_coverage_complete": (
                not more and configuration_count <= configuration_offset + len(configurations)
            ),
            "configuration_evidence_rule": "Known configuration filenames not already listed as manifests; file contents and credential values are not read. directory_scope identifies the containing folder, not confirmed runtime precedence.",
            "dependency_evidence": dependencies,
            "dependency_limit": dependency_limit,
            "dependency_count_observed": dependency_count,
            "dependency_offset": dependency_offset,
            "next_dependency_offset": dependency_offset + len(dependencies),
            "dependency_evidence_truncated": dependency_count > dependency_offset + len(dependencies),
            "dependency_errors": dependency_errors,
            "dependency_error_count": dependency_error_count,
            "dependency_errors_truncated": dependency_error_count > len(dependency_errors),
            "dependency_manifests_seen": dependency_manifests_seen,
            "dependency_files_scanned": dependency_files_scanned,
            "dependency_bytes_scanned": dependency_bytes_scanned,
            "dependency_snapshot_complete": dependency_snapshot_complete,
            "dependency_snapshot_files_hashed": dependency_snapshot_files_hashed,
            "dependency_snapshot_bytes_hashed": dependency_snapshot_bytes_hashed,
            "dependency_snapshot_issue_count": dependency_snapshot_issue_count,
            "dependency_snapshot_issues": dependency_snapshot_issues,
            "dependency_snapshot_issues_truncated": dependency_snapshot_issue_count > len(dependency_snapshot_issues),
            "dependency_limit_reached": dependency_limit_reached,
            "dependency_coverage_complete": (
                not more and not dependency_limit_reached and dependency_error_count == 0
                and dependency_count <= dependency_offset + len(dependencies)
            ),
            "dependency_scope": "direct declarations from package.json, PEP 621/Poetry pyproject.toml, requirements.txt, go.mod, and Cargo.toml; Cargo workspace inheritance and Go local replacements are represented. No lockfile resolution, transitive graph, target/environment evaluation, or installation-state proof",
            "evidence": "language_file_counts use extensions; content_language_file_counts use unique Tree-sitter signatures; shebang counts use first-line interpreter hints; configuration_evidence identifies known filenames only and does not prove active runtime use; dependency_evidence reports direct declared requirements, not installed or transitive packages; manifests indicate possible tooling, not confirmed execution",
            "coverage": "workspace traversal excludes configured ignored directories and links",
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and entry_points:
            entry_points.pop()
            payload["entry_points_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and frameworks:
            frameworks.pop()
            payload["framework_evidence_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and framework_errors:
            framework_errors.pop()
            payload["framework_errors_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and dependency_errors:
            dependency_errors.pop()
            payload["dependency_errors_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and unresolved_shebang_evidence:
            unresolved_shebang_evidence.pop()
            payload["unresolved_shebang_evidence_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and content_language_ambiguous:
            content_language_ambiguous.pop()
            payload["content_language_ambiguous_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and content_language_evidence:
            content_language_evidence.pop()
            payload["content_language_evidence_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and shebang_evidence:
            shebang_evidence.pop()
            payload["shebang_evidence_truncated"] = True
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and manifests:
            manifests.pop()
            payload["manifests_truncated"] = True
            payload["next_manifest_offset"] = manifest_offset + len(manifests)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and configurations:
            configurations.pop()
            payload["configuration_evidence_truncated"] = True
            payload["configuration_coverage_complete"] = False
            payload["next_configuration_offset"] = configuration_offset + len(configurations)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and dependencies:
            dependencies.pop()
            payload["dependency_evidence_truncated"] = True
            payload["dependency_coverage_complete"] = False
            payload["next_dependency_offset"] = dependency_offset + len(dependencies)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if payload["configuration_evidence_truncated"] and not configurations:
            return False, "FEHLER: Ein Konfigurationspfad passt nicht ins Ausgabebudget; Workspace-Pfad eingrenzen."
        if payload["dependency_evidence_truncated"] and not dependencies:
            return False, "FEHLER: Ein Abhängigkeitseintrag passt nicht ins Ausgabebudget; Workspace-Pfad oder dependency_limit verringern."
        if payload["manifests_truncated"] and not manifests:
            return False, "FEHLER: Ein Manifestpfad passt nicht ins Ausgabebudget; engeren Workspace-Pfad wählen."
        return True, encoded
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Projektinventar fehlgeschlagen: {exc}"


def _call_graph_module_name(relative: str) -> str:
    parts = Path(relative).with_suffix("").parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        parts = ("__init__",)
    normalized_parts: list[str] = []
    for part in parts:
        normalized = "".join(char if char == "_" or char.isalnum() else "_" for char in part)
        if not normalized or not (normalized[0] == "_" or normalized[0].isalpha()):
            normalized = "_" + normalized
        if keyword.iskeyword(normalized):
            normalized += "_"
        normalized_parts.append(normalized)
    return ".".join(normalized_parts)


def _call_graph_parse_cache_get(
    key: tuple[str, str, str, str, str],
) -> tuple[str, ast.Module, dict[str, str] | None] | None:
    with _CALL_GRAPH_CACHE_LOCK:
        item = _CALL_GRAPH_PARSE_CACHE.get(key)
        if item is None:
            return None
        _CALL_GRAPH_PARSE_CACHE.move_to_end(key)
        return item[0], item[1], item[2]


def _call_graph_parse_cache_put(
    key: tuple[str, str, str, str, str], source: str, tree: ast.Module,
    aliases: dict[str, str] | None, raw_size: int,
) -> None:
    global _CALL_GRAPH_PARSE_CACHE_BYTES
    aliases_size = (sum(len(name) + len(target) for name, target in aliases.items()) * 32
                    if aliases is not None else 0)
    estimated_size = max(1, raw_size) * 64 + aliases_size
    if estimated_size > _CALL_GRAPH_PARSE_CACHE_MAX_BYTES:
        return
    with _CALL_GRAPH_CACHE_LOCK:
        old = _CALL_GRAPH_PARSE_CACHE.pop(key, None)
        if old is not None:
            _CALL_GRAPH_PARSE_CACHE_BYTES -= old[3]
        _CALL_GRAPH_PARSE_CACHE[key] = (source, tree, aliases, estimated_size)
        _CALL_GRAPH_PARSE_CACHE_BYTES += estimated_size
        while (len(_CALL_GRAPH_PARSE_CACHE) > _CALL_GRAPH_PARSE_CACHE_MAX_ENTRIES
               or _CALL_GRAPH_PARSE_CACHE_BYTES > _CALL_GRAPH_PARSE_CACHE_MAX_BYTES):
            _, (_, _, _, removed_size) = _CALL_GRAPH_PARSE_CACHE.popitem(last=False)
            _CALL_GRAPH_PARSE_CACHE_BYTES -= removed_size


def _call_graph_parse_cache_set_aliases(
    key: tuple[str, str, str, str, str], aliases: dict[str, str],
) -> None:
    global _CALL_GRAPH_PARSE_CACHE_BYTES
    aliases_size = sum(len(name) + len(target) for name, target in aliases.items()) * 32
    with _CALL_GRAPH_CACHE_LOCK:
        item = _CALL_GRAPH_PARSE_CACHE.get(key)
        if item is None or item[2] is not None:
            return
        estimated_size = item[3] + aliases_size
        if estimated_size > _CALL_GRAPH_PARSE_CACHE_MAX_BYTES:
            _CALL_GRAPH_PARSE_CACHE_BYTES -= item[3]
            del _CALL_GRAPH_PARSE_CACHE[key]
            return
        _CALL_GRAPH_PARSE_CACHE[key] = (item[0], item[1], aliases, estimated_size)
        _CALL_GRAPH_PARSE_CACHE_BYTES += aliases_size
        while (len(_CALL_GRAPH_PARSE_CACHE) > _CALL_GRAPH_PARSE_CACHE_MAX_ENTRIES
               or _CALL_GRAPH_PARSE_CACHE_BYTES > _CALL_GRAPH_PARSE_CACHE_MAX_BYTES):
            _, (_, _, _, removed_size) = _CALL_GRAPH_PARSE_CACHE.popitem(last=False)
            _CALL_GRAPH_PARSE_CACHE_BYTES -= removed_size


def _call_graph_scan(ws: Any, root: Path, file_limit: int,
                     include_tests: bool, include_generated: bool,
                     parse_sources: bool = True,
                     include_graph_context: bool = True) -> dict[str, Any]:
    from tools import IGNORE_DIRS, _is_linklike

    candidates: list[Path] = []
    discovery_truncated = False
    walk_errors: list[str] = []
    excluded_directories: set[str] = set()
    test_dirs = {"test", "tests", "qa"}
    generated_dirs = {
        ".git", ".nox", ".tox", "build", "dist", "target", "vendor", "work",
        "node_modules", ".venv", "venv",
    }

    def on_walk_error(exc: OSError) -> None:
        walk_errors.append(str(exc))

    if root.is_file():
        if root.suffix.casefold() != ".py":
            raise ValueError("path muss ein Python-Quellordner oder eine .py-Datei sein.")
        candidates = [root]
    else:
        for directory, subdirs, names in os.walk(root, followlinks=False, onerror=on_walk_error):
            parent = Path(directory)
            kept_subdirs: list[str] = []
            for name in subdirs:
                entry = parent / name
                if name in IGNORE_DIRS or _is_linklike(entry):
                    continue
                if not include_tests and name.casefold() in test_dirs:
                    excluded_directories.add(entry.relative_to(root).as_posix())
                    continue
                if not include_generated and (
                    name.casefold() in generated_dirs or name.casefold().startswith(".infliction")
                ):
                    excluded_directories.add(entry.relative_to(root).as_posix())
                    continue
                kept_subdirs.append(name)
            subdirs[:] = sorted(kept_subdirs, key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if entry.suffix.casefold() != ".py" or _is_linklike(entry) or not entry.is_file():
                    continue
                if len(candidates) >= file_limit:
                    discovery_truncated = True
                    break
                candidates.append(entry)
            if discovery_truncated:
                break

    base = root if root.is_dir() else root.parent
    files: list[dict[str, Any]] = []
    sources: list[tuple[str, str]] = []
    module_to_path: dict[str, str] = {}
    ast_by_module: dict[str, ast.Module] = {}
    aliases_by_module: dict[str, dict[str, str]] = {}
    scan_errors: list[str] = []
    files_skipped_parse = 0
    files_skipped_oversize = 0
    files_skipped_budget = 0
    files_skipped_module_name = 0
    module_name_adjustments: list[dict[str, str]] = []
    bytes_read = 0
    parse_cache_hits = 0
    parse_cache_misses = 0
    fingerprint_rows: list[dict[str, Any]] = []

    for entry in candidates:
        relative = entry.relative_to(base).as_posix()
        module = _call_graph_module_name(relative)
        raw_module = ".".join(Path(relative).with_suffix("").parts)
        if raw_module.endswith(".__init__"):
            raw_module = raw_module[:-9]
        if raw_module != module:
            module_name_adjustments.append({"path": relative, "module": module})
        try:
            stat = entry.stat()
            if stat.st_size > _CALL_GRAPH_MAX_FILE_BYTES:
                files_skipped_oversize += 1
                fingerprint_rows.append({"path": relative, "size": stat.st_size,
                                         "mtime_ns": stat.st_mtime_ns, "status": "oversize"})
                continue
            if bytes_read + stat.st_size > _CALL_GRAPH_MAX_TOTAL_BYTES:
                files_skipped_budget += 1
                fingerprint_rows.append({"path": relative, "size": stat.st_size,
                                         "mtime_ns": stat.st_mtime_ns, "status": "byte_budget"})
                continue
            raw = entry.read_bytes()
            bytes_read += len(raw)
            content_hash = hashlib.sha256(raw).hexdigest()
            fingerprint_rows.append({"path": relative, "size": len(raw), "sha256": content_hash})
            if not parse_sources:
                if module in module_to_path:
                    suffix = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:8]
                    module = f"{module}.__source_{suffix}"
                    module_name_adjustments.append({"path": relative, "module": module})
                module_to_path[module] = relative
                files.append({"path": relative, "module": module, "bytes": len(raw),
                              "sha256": content_hash})
                continue
            module_adjusted = module in module_to_path
            if module_adjusted:
                suffix = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:8]
                module = f"{module}.__source_{suffix}"
            parse_cache_key = (
                os.path.normcase(str(ws.root.resolve())),
                os.path.normcase(str(base.resolve())),
                relative,
                content_hash,
                module,
            )
            cached_parse = _call_graph_parse_cache_get(parse_cache_key)
            if cached_parse is not None:
                parse_cache_hits += 1
                source, tree, aliases = cached_parse
            else:
                parse_cache_misses += 1
                encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                source = raw.decode(encoding)
                try:
                    tree = ast.parse(source, filename=relative)
                except (SyntaxError, ValueError, RecursionError) as exc:
                    files_skipped_parse += 1
                    scan_errors.append(f"{relative}: {type(exc).__name__}: {exc}")
                    continue
                aliases = None

            if module_adjusted:
                module_name_adjustments.append({"path": relative, "module": module})
            module_to_path[module] = relative
            ast_by_module[module] = tree
            if include_graph_context and aliases is None:
                aliases = {}
                for item in ast.walk(tree):
                    if isinstance(item, ast.Import):
                        for alias in item.names:
                            local = alias.asname or alias.name.split(".", 1)[0]
                            aliases[local] = alias.name
                    elif isinstance(item, ast.ImportFrom):
                        if item.level:
                            current_parts = module.split(".")
                            relative_path = relative.replace("\\", "/")
                            package_parts = (current_parts if relative_path.endswith("/__init__.py")
                                             else current_parts[:-1])
                            base_parts = package_parts[:max(0, len(package_parts) - item.level + 1)]
                            imported_module = ".".join(
                                [*base_parts, *(item.module or "").split(".")]
                            )
                        else:
                            imported_module = item.module or ""
                        for alias in item.names:
                            aliases[alias.asname or alias.name] = ".".join(
                                part for part in (imported_module, alias.name) if part
                            )
                if cached_parse is not None:
                    _call_graph_parse_cache_set_aliases(parse_cache_key, aliases)
            if include_graph_context:
                aliases_by_module[module] = aliases or {}
                sources.append((source, module))
            if cached_parse is None:
                _call_graph_parse_cache_put(parse_cache_key, source, tree, aliases, len(raw))
            files.append({"path": relative, "module": module, "bytes": len(raw),
                          "sha256": content_hash})
        except (OSError, UnicodeError, LookupError, SyntaxError, tokenize.TokenError,
                ValueError, RecursionError) as exc:
            scan_errors.append(f"{relative}: {type(exc).__name__}: {exc}")
            fingerprint_rows.append({"path": relative, "status": "read_error",
                                     "error": type(exc).__name__})

    fingerprint = {
        "workspace": str(ws.root),
        "path": ws.rel(root).replace("\\", "/"),
        "file_limit": file_limit,
        "include_tests": include_tests,
        "include_generated": include_generated,
        "discovery_truncated": discovery_truncated,
        "fingerprints": fingerprint_rows,
        "walk_errors": walk_errors,
    }
    snapshot = hashlib.sha256(json.dumps(
        fingerprint, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    return {
        "sources": sources,
        "files": files,
        "module_to_path": module_to_path,
        "ast_by_module": ast_by_module,
        "aliases_by_module": aliases_by_module,
        "snapshot": snapshot,
        "discovery_truncated": discovery_truncated,
        "walk_errors": walk_errors,
        "scan_errors": scan_errors,
        "files_skipped_parse": files_skipped_parse,
        "files_skipped_oversize": files_skipped_oversize,
        "files_skipped_budget": files_skipped_budget,
        "files_skipped_module_name": files_skipped_module_name,
        "module_name_adjustments": module_name_adjustments,
        "excluded_directories": sorted(excluded_directories, key=str.casefold),
        "files_scanned": len(files),
        "bytes_read": bytes_read,
        "parse_cache_hits": parse_cache_hits,
        "parse_cache_misses": parse_cache_misses,
        "root": root,
    }


def _call_graph_owner_calls(owner: Any, module: str,
                            scan: dict[str, Any]) -> list[dict[str, Any]]:
    owner_ast = getattr(owner, "ast_node", None)
    if not isinstance(owner_ast, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return []
    found: dict[tuple[int, str], dict[str, Any]] = {}

    class Calls(ast.NodeVisitor):
        def visit_Call(self, node: ast.Call) -> None:
            function = node.func
            leaf = function.id if isinstance(function, ast.Name) else (
                function.attr if isinstance(function, ast.Attribute) else ""
            )
            if leaf:
                try:
                    expression = ast.unparse(function)
                except (AttributeError, ValueError):
                    expression = leaf
                found[(node.lineno, expression)] = {
                    "path": scan["module_to_path"].get(module, ""),
                    "line": node.lineno,
                    "expression": expression,
                    "leaf": leaf,
                }
            self.generic_visit(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            return

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            return

        def visit_Lambda(self, node: ast.Lambda) -> None:
            return

    visitor = Calls()
    for statement in getattr(owner_ast, "body", ()):
        visitor.visit(statement)
    return [found[key] for key in sorted(found)]


def _call_graph_call_sites(owner: Any, target: Any, module: str,
                           scan: dict[str, Any],
                           calls_by_owner: dict[Any, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    calls = calls_by_owner.get(owner)
    if calls is None:
        calls = _call_graph_owner_calls(owner, module, scan)
        calls_by_owner[owner] = calls
    target_name = getattr(target, "name", "")
    aliases = scan["aliases_by_module"].get(module, {})
    candidate_names = {target_name} if target_name else set()
    candidate_expressions = {target_name} if target_name else set()
    target_qualified = target.get_name()
    target_namespace = getattr(target, "namespace", "") or ""
    for local, imported in aliases.items():
        if imported == target_qualified:
            candidate_expressions.add(local)
        elif target_namespace and (target_namespace == imported
                                   or target_namespace.startswith(imported + ".")):
            suffix = target_namespace[len(imported):]
            if local == imported.split(".", 1)[0]:
                suffix = imported[len(local):] + suffix
            candidate_expressions.add(f"{local}{suffix}.{target_name}")
    return [{key: value for key, value in site.items() if key != "leaf"}
            for site in calls
            if site["expression"] in candidate_expressions
            or (site["leaf"] == target_name and site["expression"] == target_name)]


def _call_graph_build(scan: dict[str, Any]) -> dict[str, Any]:
    try:
        from importlib.metadata import version
        from pyan.analyzer import CallGraphVisitor
    except ImportError as exc:
        raise RuntimeError("Pyan3 fehlt. Installiere pyan3==2.9.0 und die gepinnten Laufzeitabhaengigkeiten.") from exc

    provider_version = version("pyan3")
    logger = logging.getLogger("infliction.call_graph")
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    logger.setLevel(logging.CRITICAL)
    visitor = CallGraphVisitor.from_sources(scan["sources"], logger=logger)
    all_nodes = [node for group in visitor.nodes.values() for node in group]
    callable_flavors = {"function", "method", "staticmethod", "classmethod", "class"}
    internal_by_object: dict[Any, dict[str, Any]] = {}

    for node in all_nodes:
        flavor = getattr(getattr(node, "flavor", None), "value", "")
        module = getattr(node, "filename", None)
        relative = scan["module_to_path"].get(module)
        ast_node = getattr(node, "ast_node", None)
        if flavor not in callable_flavors or relative is None or ast_node is None:
            continue
        qualified_name = node.get_name()
        definition_line = int(getattr(ast_node, "lineno", 0) or 0)
        identity = (relative, qualified_name, definition_line, flavor)
        node_id = hashlib.sha256("|".join(map(str, identity)).encode("utf-8")).hexdigest()[:20]
        record = {
            "id": node_id,
            "qualified_name": qualified_name,
            "name": getattr(node, "name", qualified_name.rsplit(".", 1)[-1]),
            "path": relative,
            "definition_line": definition_line,
            "node_type": flavor,
            "target_kind": "workspace_source",
        }
        internal_by_object[node] = record

    external_by_object: dict[Any, dict[str, Any]] = {}
    external_by_identity: dict[tuple[str, str], dict[str, Any]] = {}

    def external_record(node: Any) -> dict[str, Any]:
        qualified_name = node.get_name()
        flavor = getattr(getattr(node, "flavor", None), "value", "")
        identity = (qualified_name, flavor)
        existing = external_by_identity.get(identity)
        if existing is not None:
            external_by_object[node] = existing
            return existing
        record = {
            "id": hashlib.sha256(f"external|{qualified_name}|{flavor}".encode("utf-8")).hexdigest()[:20],
            "qualified_name": qualified_name,
            "name": getattr(node, "name", qualified_name.rsplit(".", 1)[-1]),
            "path": None,
            "definition_line": None,
            "node_type": flavor or "unknown",
            "target_kind": "external_or_unresolved",
        }
        external_by_object[node] = record
        external_by_identity[identity] = record
        return record

    edge_records: dict[tuple[str, str], dict[str, Any]] = {}
    calls_by_owner = {
        owner: _call_graph_owner_calls(owner, getattr(owner, "filename", ""), scan)
        for owner in internal_by_object
    }
    resolved_call_sites: set[tuple[str, int, str]] = set()
    for caller, targets in visitor.uses_edges.items():
        caller_record = internal_by_object.get(caller)
        if caller_record is None:
            continue
        caller_module = getattr(caller, "filename", "")
        for target in targets:
            flavor = getattr(getattr(target, "flavor", None), "value", "")
            if flavor not in callable_flavors:
                continue
            callee_record = internal_by_object.get(target)
            if callee_record is None:
                callee_record = external_record(target)
            key = (caller_record["id"], callee_record["id"])
            call_sites = _call_graph_call_sites(caller, target, caller_module, scan, calls_by_owner)
            relation = "call_candidate" if call_sites else "static_use"
            edge = edge_records.get(key)
            if edge is None:
                edge = {
                    "id": hashlib.sha256("|".join(key).encode("utf-8")).hexdigest()[:20],
                    "caller_id": caller_record["id"],
                    "callee_id": callee_record["id"],
                    "provider_relation": "uses",
                    "relation": relation,
                    "confidence": "approximate_static",
                    "call_sites": [],
                    "evidence": [
                        {"path": caller_record["path"], "line": caller_record["definition_line"],
                         "qualified_name": caller_record["qualified_name"]},
                        ({"path": callee_record["path"], "line": callee_record["definition_line"],
                          "qualified_name": callee_record["qualified_name"]}
                         if callee_record["path"] else
                         {"path": None, "line": None, "qualified_name": callee_record["qualified_name"]}),
                    ],
                }
                edge_records[key] = edge
            if call_sites:
                edge["relation"] = "call_candidate"
                resolved_call_sites.update(
                    (site["path"], site["line"], site["expression"]) for site in call_sites
                )
                existing_sites = {(site["path"], site["line"], site["expression"])
                                  for site in edge["call_sites"]}
                edge["call_sites"].extend(
                    site for site in call_sites
                    if (site["path"], site["line"], site["expression"]) not in existing_sites
                )

    unresolved_by_name: dict[str, dict[str, Any]] = {}
    for owner, caller_record in internal_by_object.items():
        module = getattr(owner, "filename", "")
        for site in calls_by_owner.get(owner, ()):
            site_key = (site["path"], site["line"], site["expression"])
            if site_key in resolved_call_sites:
                continue
            expression = site["expression"]
            first, dot, remainder = expression.partition(".")
            imported = scan["aliases_by_module"].get(module, {}).get(first)
            qualified_name = expression if dot or not imported else imported
            target_key = qualified_name.casefold()
            target_record = unresolved_by_name.get(target_key)
            if target_record is None:
                target_record = {
                    "id": hashlib.sha256(f"unresolved|{target_key}".encode("utf-8")).hexdigest()[:20],
                    "qualified_name": qualified_name,
                    "name": site["leaf"],
                    "path": None,
                    "definition_line": None,
                    "node_type": "call_expression_target",
                    "target_kind": "unresolved_call_target",
                }
                unresolved_by_name[target_key] = target_record
            key = (caller_record["id"], target_record["id"])
            edge = edge_records.get(key)
            if edge is None:
                edge = {
                    "id": hashlib.sha256("|".join(key).encode("utf-8")).hexdigest()[:20],
                    "caller_id": caller_record["id"],
                    "callee_id": target_record["id"],
                    "provider_relation": "ast_call_unresolved",
                    "relation": "unresolved_call_candidate",
                    "confidence": "lexical_only",
                    "call_sites": [],
                    "evidence": [
                        {"path": caller_record["path"], "line": caller_record["definition_line"],
                         "qualified_name": caller_record["qualified_name"]},
                        {"path": site["path"], "line": site["line"],
                         "expression": site["expression"]},
                    ],
                }
                edge_records[key] = edge
            if site_key not in {(item["path"], item["line"], item["expression"])
                                for item in edge["call_sites"]}:
                edge["call_sites"].append({key: value for key, value in site.items() if key != "leaf"})

    unique_nodes = {item["id"]: item for item in [*internal_by_object.values(),
                                                    *external_by_identity.values(),
                                                    *unresolved_by_name.values()]}
    nodes = sorted(unique_nodes.values(),
                   key=lambda item: (item["target_kind"], item["path"] or "",
                                     item["definition_line"] or 0, item["qualified_name"].casefold(), item["id"]))
    edges = sorted(edge_records.values(), key=lambda item: (item["caller_id"], item["callee_id"]))
    for edge in edges:
        edge["call_sites"].sort(key=lambda item: (item["path"], item["line"], item["expression"]))
    return {
        "provider": "Pyan3",
        "provider_version": provider_version,
        "nodes": nodes,
        "edges": edges,
        "defined_nodes_total": len(internal_by_object),
        "external_nodes_total": len(external_by_object),
        "edges_total": len(edges),
    }


def call_graph_runtime_check() -> tuple[bool, str]:
    try:
        from importlib.metadata import version
        from pyan.analyzer import CallGraphVisitor

        provider_version = version("pyan3")
        if provider_version != "2.9.0":
            return False, f"Pyan3-Version {provider_version} statt 2.9.0."
        logger = logging.getLogger("infliction.call_graph.smoke")
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
        visitor = CallGraphVisitor.from_sources(
            [("def probe():\n    return 1\n", "infliction_runtime_probe")],
            logger=logger,
        )
        found = any(
            node.get_name() == "infliction_runtime_probe.probe"
            for group in visitor.nodes.values()
            for node in group
        )
        if not found:
            return False, "Pyan3 hat den Smoke-Test-Funktionsknoten nicht geliefert."
        return True, provider_version
    except Exception as exc:
        return False, f"Pyan3-Call-Graph-Runtime fehlgeschlagen: {type(exc).__name__}: {exc}"


def _call_graph_cache_get(key: tuple[str, str, int, str]) -> dict[str, Any] | None:
    with _CALL_GRAPH_CACHE_LOCK:
        item = _CALL_GRAPH_CACHE.get(key)
        if item is None:
            return None
        _CALL_GRAPH_CACHE.move_to_end(key)
        return item[0]


def _call_graph_cache_put(key: tuple[str, str, int, str], value: dict[str, Any]) -> None:
    global _CALL_GRAPH_CACHE_BYTES
    size = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > _CALL_GRAPH_CACHE_MAX_BYTES:
        return
    with _CALL_GRAPH_CACHE_LOCK:
        old = _CALL_GRAPH_CACHE.pop(key, None)
        if old is not None:
            _CALL_GRAPH_CACHE_BYTES -= old[1]
        _CALL_GRAPH_CACHE[key] = (value, size)
        _CALL_GRAPH_CACHE_BYTES += size
        while (len(_CALL_GRAPH_CACHE) > _CALL_GRAPH_CACHE_MAX_ENTRIES
               or _CALL_GRAPH_CACHE_BYTES > _CALL_GRAPH_CACHE_MAX_BYTES):
            _, (_, removed_size) = _CALL_GRAPH_CACHE.popitem(last=False)
            _CALL_GRAPH_CACHE_BYTES -= removed_size


def call_graph(ws: Any, *, path: str = ".", file_limit: int = 1500,
               node_offset: int = 0, edge_offset: int = 0,
               node_limit: int = 100, edge_limit: int = 100,
               snapshot: str = "", include_tests: bool = False,
               include_generated: bool = False) -> tuple[bool, str]:
    try:
        file_limit, node_offset, edge_offset = int(file_limit), int(node_offset), int(edge_offset)
        node_limit, edge_limit = int(node_limit), int(edge_limit)
        if not 1 <= file_limit <= 5000:
            return False, "FEHLER: file_limit muss zwischen 1 und 5000 liegen."
        if node_offset < 0 or edge_offset < 0:
            return False, "FEHLER: node_offset und edge_offset muessen mindestens 0 sein."
        if not 1 <= node_limit <= 500 or not 1 <= edge_limit <= 500:
            return False, "FEHLER: node_limit und edge_limit muessen zwischen 1 und 500 liegen."
        if (node_offset or edge_offset) and not snapshot:
            return False, "FEHLER: snapshot ist fuer Folgeseiten erforderlich."

        root = ws.resolve(path)
        if not root.exists() or not (root.is_dir() or root.is_file()):
            return False, "FEHLER: path muss ein vorhandenes Verzeichnis oder eine .py-Datei sein."
        include_tests = bool(include_tests)
        include_generated = bool(include_generated)
        scan = _call_graph_scan(ws, root, file_limit, include_tests, include_generated)
        current_snapshot = scan["snapshot"]
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False,
                "error": "snapshot_changed",
                "message": "Der Python-Quellbestand hat sich geaendert. Starte die Call-Graph-Abfrage neu.",
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))

        cache_key = (str(ws.root), ws.rel(root).replace("\\", "/"), file_limit, current_snapshot)
        graph = _call_graph_cache_get(cache_key)
        if graph is None:
            graph = _call_graph_build(scan)
            _call_graph_cache_put(cache_key, graph)

        nodes = graph["nodes"]
        edges = graph["edges"]
        if node_offset > len(nodes) or edge_offset > len(edges):
            return False, "FEHLER: Pagination-Offset liegt ausserhalb des Call-Graph-Inventars."
        paged_nodes = nodes[node_offset:node_offset + node_limit]
        paged_edges = edges[edge_offset:edge_offset + edge_limit]
        warnings = list(scan["scan_errors"])
        warnings.extend(scan["walk_errors"])
        if scan["discovery_truncated"]:
            warnings.append("file_limit erreicht; nicht alle Python-Dateien wurden erfasst.")
        if scan["files_skipped_oversize"]:
            warnings.append("Dateien oberhalb des Dateigroessenlimits wurden ausgelassen.")
        if scan["files_skipped_budget"]:
            warnings.append("Das Gesamtbyte-Limit wurde erreicht; weitere Dateien wurden ausgelassen.")
        if scan["files_skipped_module_name"]:
            warnings.append("Einige Dateien haben keinen eindeutigen gueltigen Python-Modulnamen.")
        if scan["module_name_adjustments"]:
            warnings.append("Modulnamen ungueltiger Dateipfade wurden fuer den statischen Graph normalisiert.")
        payload = {
            "success": True,
            "path": ws.rel(root).replace("\\", "/"),
            "provider": graph["provider"],
            "provider_version": graph["provider_version"],
            "analysis_mode": "static_no_execution",
            "relation_semantics": "Pyan3 uses edges; call_candidate is corroborated by a lexical AST call-site match, not a resolved runtime dispatch.",
            "snapshot": current_snapshot,
            "files_scanned": scan["files_scanned"],
            "bytes_read": scan["bytes_read"],
            "parse_cache_hits": scan["parse_cache_hits"],
            "parse_cache_misses": scan["parse_cache_misses"],
            "file_limit": file_limit,
            "include_tests": include_tests,
            "include_generated": include_generated,
            "defined_nodes_total": graph["defined_nodes_total"],
            "external_nodes_total": graph["external_nodes_total"],
            "unresolved_nodes_total": sum(
                1 for node in nodes if node["target_kind"] == "unresolved_call_target"
            ),
            "nodes_total": len(nodes),
            "edges_total": len(edges),
            "nodes": paged_nodes,
            "node_offset": node_offset,
            "node_limit": node_limit,
            "nodes_more": node_offset + len(paged_nodes) < len(nodes),
            "next_node_offset": node_offset + len(paged_nodes),
            "edges": paged_edges,
            "edge_offset": edge_offset,
            "edge_limit": edge_limit,
            "edges_more": edge_offset + len(paged_edges) < len(edges),
            "next_edge_offset": edge_offset + len(paged_edges),
            "files_skipped_parse": scan["files_skipped_parse"],
            "files_skipped_oversize": scan["files_skipped_oversize"],
            "files_skipped_budget": scan["files_skipped_budget"],
            "files_skipped_module_name": scan["files_skipped_module_name"],
            "scan_complete": not (
                scan["discovery_truncated"] or scan["walk_errors"] or scan["scan_errors"]
                or scan["files_skipped_oversize"] or scan["files_skipped_budget"]
                or scan["files_skipped_module_name"]
            ),
            "coverage_warnings": warnings,
            "excluded_directories": scan["excluded_directories"],
            "module_name_adjustments": scan["module_name_adjustments"][:100],
            "module_name_adjustments_truncated": len(scan["module_name_adjustments"]) > 100,
            "evidence_basis": "Python .py files were decoded, parsed with ast, and analyzed statically by Pyan3. Edges preserve Pyan3 uses semantics; call_candidate requires a matching lexical ast.Call leaf name. Dynamic dispatch, reflection, generated code, runtime branches, and call-target certainty are not inferred. No analyzed source was imported or executed.",
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        return False, f"FEHLER: Call Graph fehlgeschlagen: {exc}"


def dead_code(ws: Any, *, path: str = ".", file_limit: int = 1500,
              offset: int = 0, limit: int = 100, snapshot: str = "",
              include_tests: bool = False,
              include_generated: bool = False) -> tuple[bool, str]:
    try:
        file_limit, offset, limit = int(file_limit), int(offset), int(limit)
        if not 1 <= file_limit <= 5000:
            return False, "FEHLER: file_limit muss zwischen 1 und 5000 liegen."
        if offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 500 sein."
        if offset and not snapshot:
            return False, "FEHLER: snapshot ist fuer Folgeseiten erforderlich."

        root = ws.resolve(path)
        if not root.exists() or not (root.is_dir() or root.is_file()):
            return False, "FEHLER: path muss ein vorhandenes Verzeichnis oder eine .py-Datei sein."
        scan = _call_graph_scan(ws, root, file_limit, bool(include_tests),
                                bool(include_generated))
        current_snapshot = scan["snapshot"]
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False, "error": "snapshot_changed",
                "message": "Der Python-Quellbestand hat sich geaendert. Starte die Analyse neu.",
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))

        cache_key = (str(ws.root), ws.rel(root).replace("\\", "/"), file_limit,
                     current_snapshot)
        graph = _call_graph_cache_get(cache_key)
        if graph is None:
            graph = _call_graph_build(scan)
            _call_graph_cache_put(cache_key, graph)

        modules_by_path = {relative: module
                           for module, relative in scan["module_to_path"].items()}
        definitions: dict[tuple[str, str, int], dict[str, Any]] = {}
        dynamic_names: set[str] = set()
        for module, tree in scan["ast_by_module"].items():
            relative = scan["module_to_path"].get(module)
            if not relative:
                continue
            exported: set[str] = set()
            for statement in tree.body:
                targets: list[ast.expr] = []
                if isinstance(statement, ast.Assign):
                    targets = statement.targets
                elif isinstance(statement, ast.AnnAssign):
                    targets = [statement.target]
                if any(isinstance(target, ast.Name) and target.id == "__all__"
                       for target in targets):
                    try:
                        value = ast.literal_eval(statement.value)
                    except (AttributeError, ValueError, TypeError):
                        value = None
                    if isinstance(value, (list, tuple, set)):
                        exported.update(item for item in value if isinstance(item, str))
            for statement in tree.body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    definitions[(relative, statement.name, statement.lineno)] = {
                        "decorated": bool(statement.decorator_list),
                        "exported": statement.name in exported,
                    }
            for item in ast.walk(tree):
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    dynamic_names.add(item.value)

        internal_ids = {node["id"] for node in graph["nodes"]
                        if node["target_kind"] == "workspace_source"}
        incoming: Counter[str] = Counter(
            edge["callee_id"] for edge in graph["edges"]
            if edge["callee_id"] in internal_ids
        )
        symbols: list[dict[str, Any]] = []
        for node in graph["nodes"]:
            if node["target_kind"] != "workspace_source":
                continue
            module = modules_by_path.get(node["path"])
            prefix = module + "." if module else ""
            local_qualified = (node["qualified_name"][len(prefix):]
                               if prefix and node["qualified_name"].startswith(prefix)
                               else node["qualified_name"])
            top_level = "." not in local_qualified
            definition = definitions.get((node["path"], node["name"],
                                          node["definition_line"]), {})
            references = incoming[node["id"]]
            if references:
                status = "referenced"
                reason = "Mindestens eine statische interne uses-Kante zeigt auf dieses Symbol."
            elif node["node_type"] == "class" and not node["name"].startswith("_"):
                status = "external_api_risk"
                reason = "Die Klasse kann ausserhalb des gescannten Workspace instanziiert werden."
            elif node["node_type"] != "function" or not top_level:
                status = "dispatch_risk"
                reason = "Klassen-, Methoden- oder verschachtelte Aufrufe koennen dynamisch erfolgen."
            elif definition.get("decorated"):
                status = "registration_risk"
                reason = "Dekoratoren koennen das Symbol bei Frameworks oder Registries anmelden."
            elif definition.get("exported") or not node["name"].startswith("_"):
                status = "external_api_risk"
                reason = "Das Symbol kann von ausserhalb des gescannten Workspace aufgerufen werden."
            elif node["name"] in {"main", "cli", "entrypoint"}:
                status = "entry_point_risk"
                reason = "Der Name ist ein gaengiger Startpunkt und kann extern gestartet werden."
            elif node["name"] in dynamic_names:
                status = "dynamic_usage_risk"
                reason = "Ein gleichnamiger String kann auf Reflection oder dynamische Registrierung hinweisen."
            else:
                status = "unreferenced_candidate"
                reason = "Keine statische interne Referenz gefunden; dies beweist keine Unerreichbarkeit."
            symbols.append({
                **node, "status": status, "reference_count": references,
                "reason": reason,
            })

        symbols.sort(key=lambda item: (item["path"] or "", item["definition_line"] or 0,
                                      item["qualified_name"].casefold(), item["id"]))
        if offset > len(symbols):
            return False, "FEHLER: offset liegt ausserhalb des Symbolinventars."
        page = symbols[offset:offset + limit]
        warnings = list(scan["scan_errors"])
        warnings.extend(scan["walk_errors"])
        if scan["discovery_truncated"]:
            warnings.append("file_limit erreicht; nicht alle Python-Dateien wurden erfasst.")
        if scan["files_skipped_oversize"]:
            warnings.append("Dateien oberhalb des Dateigroessenlimits wurden ausgelassen.")
        if scan["files_skipped_budget"]:
            warnings.append("Das Gesamtbyte-Limit wurde erreicht; weitere Dateien wurden ausgelassen.")
        if scan["files_skipped_module_name"]:
            warnings.append("Einige Dateien haben keinen eindeutigen Python-Modulnamen.")
        warnings.append(
            "Externe Aufrufer, Laufzeitregistrierung, Reflection und dynamischer Dispatch "
            "koennen durch diese statische Analyse nicht ausgeschlossen werden."
        )
        counts = Counter(item["status"] for item in symbols)
        scan_complete = not (
            scan["discovery_truncated"] or scan["walk_errors"] or scan["scan_errors"]
            or scan["files_skipped_oversize"] or scan["files_skipped_budget"]
            or scan["files_skipped_module_name"]
        )
        payload = {
            "success": True, "path": ws.rel(root).replace("\\", "/"),
            "provider": graph["provider"], "provider_version": graph["provider_version"],
            "analysis_mode": "static_no_execution", "snapshot": current_snapshot,
            "files_scanned": scan["files_scanned"], "bytes_read": scan["bytes_read"],
            "parse_cache_hits": scan["parse_cache_hits"],
            "parse_cache_misses": scan["parse_cache_misses"],
            "scan_complete": scan_complete, "coverage_complete": False,
            "coverage_basis": "Statische interne Python uses-Kanten; externe Aufrufer, Laufzeitregistrierung, Reflection und dynamische Dispatchziele koennen nicht vollstaendig ausgeschlossen werden.",
            "coverage_warnings": warnings,
            "symbols_total": len(symbols), "symbols_observed": len(page),
            "status_counts": dict(sorted(counts.items())),
            "candidate_total": counts["unreferenced_candidate"],
            "symbols": page, "offset": offset, "limit": limit,
            "more": offset + len(page) < len(symbols),
            "next_offset": offset + len(page),
            "include_tests": bool(include_tests),
            "include_generated": bool(include_generated),
            "excluded_directories": scan["excluded_directories"],
            "evidence_basis": "Kandidaten nutzen den statischen Pyan3-uses-Graphen und Python-AST-Metadaten. Quelltext wird nicht importiert oder ausgefuehrt; Kandidaten sind Pruefhinweise, keine sichere Dead-Code-Feststellung.",
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        return False, f"FEHLER: Dead-Code-Analyse fehlgeschlagen: {exc}"


def duplicate_code(ws: Any, *, path: str = ".", file_limit: int = 1500,
                   offset: int = 0, limit: int = 100, min_statements: int = 3,
                   snapshot: str = "", include_tests: bool = False,
                   include_generated: bool = False) -> tuple[bool, str]:
    try:
        file_limit, offset, limit = int(file_limit), int(offset), int(limit)
        min_statements = int(min_statements)
        if not 1 <= file_limit <= 5000:
            return False, "FEHLER: file_limit muss zwischen 1 und 5000 liegen."
        if offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 500 sein."
        if not 2 <= min_statements <= 8:
            return False, "FEHLER: min_statements muss zwischen 2 und 8 liegen."
        if offset and not snapshot:
            return False, "FEHLER: snapshot ist fuer Folgeseiten erforderlich."

        root = ws.resolve(path)
        if not root.exists() or not (root.is_dir() or root.is_file()):
            return False, "FEHLER: path muss ein vorhandenes Verzeichnis oder eine .py-Datei sein."
        scan = _call_graph_scan(ws, root, file_limit, bool(include_tests),
                                bool(include_generated), include_graph_context=False)
        current_snapshot = scan["snapshot"]
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False, "error": "snapshot_changed",
                "message": "Der Python-Quellbestand hat sich geaendert. Starte die Duplikatsuche neu.",
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))

        groups: dict[str, dict[str, Any]] = {}
        windows_seen = 0
        windows_truncated = False
        max_windows = 100_000
        statement_digests: dict[int, str] = {}

        def statement_digest(statement: ast.stmt) -> str:
            cached = statement_digests.get(id(statement))
            if cached is not None:
                return cached
            rendered = ast.dump(statement, annotate_fields=True, include_attributes=False)
            digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
            statement_digests[id(statement)] = digest
            return digest

        for module, tree in scan["ast_by_module"].items():
            relative = scan["module_to_path"].get(module)
            if not relative:
                continue
            suites: list[list[ast.stmt]] = []
            for node in ast.walk(tree):
                for attr in ("body", "orelse", "finalbody"):
                    suite = getattr(node, attr, None)
                    if (isinstance(suite, list) and len(suite) >= min_statements
                            and all(isinstance(item, ast.stmt) for item in suite)):
                        suites.append(suite)
            for suite in suites:
                upper = min(8, len(suite))
                for size in range(upper, min_statements - 1, -1):
                    for start in range(0, len(suite) - size + 1):
                        windows_seen += 1
                        if windows_seen > max_windows:
                            windows_truncated = True
                            break
                        window = suite[start:start + size]
                        start_line = int(getattr(window[0], "lineno", 0) or 0)
                        end_line = int(getattr(window[-1], "end_lineno", 0) or 0)
                        if not start_line or end_line < start_line or end_line - start_line + 1 < 3:
                            continue
                        fingerprint_source = ":".join(statement_digest(item) for item in window)
                        fingerprint = hashlib.sha256(fingerprint_source.encode("ascii")).hexdigest()
                        group = groups.setdefault(fingerprint, {
                            "fingerprint": fingerprint,
                            "statement_count": size,
                            "occurrences": {},
                        })
                        key = (relative, start_line, end_line)
                        group["occurrences"][key] = {
                            "path": relative, "start_line": start_line,
                            "end_line": end_line,
                        }
                    if windows_truncated:
                        break
                if windows_truncated:
                    break
            if windows_truncated:
                break

        candidates: list[dict[str, Any]] = []
        for group in groups.values():
            occurrences = sorted(
                group["occurrences"].values(),
                key=lambda item: (item["path"].casefold(), item["start_line"],
                                  item["end_line"]),
            )
            if len(occurrences) < 2:
                continue
            candidates.append({
                "id": group["fingerprint"][:20],
                "comparison": "exact_ast",
                "statement_count": group["statement_count"],
                "occurrence_count": len(occurrences),
                "occurrences": occurrences[:50],
                "occurrences_truncated": len(occurrences) > 50,
                "_all_occurrences": occurrences,
                "evidence": "AST-Struktur ist identisch; Namen, Literale und Operatoren bleiben Teil des Vergleichs.",
            })
        candidates.sort(key=lambda item: (
            -item["statement_count"], -item["occurrence_count"],
            item["occurrences"][0]["path"].casefold(),
            item["occurrences"][0]["start_line"], item["id"],
        ))

        from bisect import bisect_right

        accepted: list[dict[str, Any]] = []
        accepted_ranges: dict[int, dict[str, list[tuple[int, int]]]] = {}
        statement_sizes = sorted(
            {candidate["statement_count"] for candidate in candidates}, reverse=True
        )
        for statement_size in statement_sizes:
            prepared_ranges: dict[str, list[tuple[list[int], list[int]]]] = {}
            for larger_size, by_path in accepted_ranges.items():
                if larger_size <= statement_size:
                    continue
                for relative, ranges in by_path.items():
                    ordered = sorted(ranges)
                    starts = [item[0] for item in ordered]
                    prefix_max_end: list[int] = []
                    max_end = 0
                    for _, end_line in ordered:
                        max_end = max(max_end, end_line)
                        prefix_max_end.append(max_end)
                    prepared_ranges.setdefault(relative, []).append((starts, prefix_max_end))

            accepted_at_size: list[dict[str, Any]] = []
            for candidate in candidates:
                if candidate["statement_count"] != statement_size:
                    continue

                def is_contained(occurrence: dict[str, Any]) -> bool:
                    for starts, prefix_max_end in prepared_ranges.get(occurrence["path"], ()):
                        index = bisect_right(starts, occurrence["start_line"]) - 1
                        if index >= 0 and prefix_max_end[index] >= occurrence["end_line"]:
                            return True
                    return False

                if not all(is_contained(item) for item in candidate["_all_occurrences"]):
                    accepted.append(candidate)
                    accepted_at_size.append(candidate)
            if accepted_at_size:
                by_path = accepted_ranges.setdefault(statement_size, {})
                for candidate in accepted_at_size:
                    for item in candidate["_all_occurrences"]:
                        by_path.setdefault(item["path"], []).append(
                            (item["start_line"], item["end_line"])
                        )
        for candidate in accepted:
            candidate.pop("_all_occurrences", None)

        scan_complete = not (
            scan["discovery_truncated"] or scan["walk_errors"] or scan["scan_errors"]
            or scan["files_skipped_oversize"] or scan["files_skipped_budget"]
            or scan["files_skipped_module_name"]
        )
        coverage_warnings = list(scan["scan_errors"])
        coverage_warnings.extend(scan["walk_errors"])
        if scan["discovery_truncated"]:
            coverage_warnings.append("file_limit erreicht; nicht alle Python-Dateien wurden erfasst.")
        if scan["files_skipped_oversize"]:
            coverage_warnings.append("Dateien oberhalb des Dateigroessenlimits wurden ausgelassen.")
        if scan["files_skipped_budget"]:
            coverage_warnings.append("Das Gesamtbyte-Limit wurde erreicht; weitere Dateien wurden ausgelassen.")
        if scan["files_skipped_module_name"]:
            coverage_warnings.append("Einige Dateien haben keinen eindeutigen Python-Modulnamen.")
        if windows_truncated:
            coverage_warnings.append("Maximale AST-Fensterzahl erreicht; weitere Codeblöcke wurden nicht verglichen.")
        coverage_warnings.append(
            "Nur exakte Python-AST-Klone werden gefunden; umbenannte/ähnliche Klone, "
            "andere Sprachen und ausgeschlossene Verzeichnisse sind nicht abgedeckt."
        )
        if offset > len(accepted):
            return False, "FEHLER: offset liegt ausserhalb des Duplikatinventars."
        page = accepted[offset:offset + limit]
        payload = {
            "success": True, "path": ws.rel(root).replace("\\", "/"),
            "provider": "Python ast", "analysis_mode": "static_no_execution",
            "comparison_mode": "exact_ast_preserving_names_literals_and_operators",
            "snapshot": current_snapshot, "files_scanned": scan["files_scanned"],
            "bytes_read": scan["bytes_read"],
            "parse_cache_hits": scan["parse_cache_hits"],
            "parse_cache_misses": scan["parse_cache_misses"],
            "scan_complete": scan_complete,
            "coverage_complete": False, "coverage_warnings": coverage_warnings,
            "min_statements": min_statements, "windows_compared": min(windows_seen, max_windows),
            "windows_truncated": windows_truncated, "duplicates_total": len(accepted),
            "duplicates_observed": len(page), "duplicates": page,
            "offset": offset, "limit": limit,
            "more": offset + len(page) < len(accepted),
            "next_offset": offset + len(page),
            "include_tests": bool(include_tests),
            "include_generated": bool(include_generated),
            "excluded_directories": scan["excluded_directories"],
            "evidence_basis": "Belegte Python-AST-Fenster mit exakt gleicher Struktur und Quellzeilen. Keine Quelle wird importiert oder ausgefuehrt; Treffer beweisen weder gleiche Semantik noch sichere Zusammenfuehrbarkeit.",
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, TypeError, ValueError, RuntimeError, RecursionError) as exc:
        return False, f"FEHLER: Duplikatsuche fehlgeschlagen: {exc}"


def architecture_mapping(ws: Any, *, path: str = ".", file_limit: int = 5000,
                         edge_limit: int = 1000, edge_offset: int = 0,
                         symbol_offset: int = 0, snapshot: str = "") -> tuple[bool, str]:
    """Build an evidence-labelled, static module/layer map from source imports."""
    try:
        file_limit, edge_limit = int(file_limit), int(edge_limit)
        edge_offset, symbol_offset = int(edge_offset), int(symbol_offset)
        if not 1 <= file_limit <= 20000:
            return False, "FEHLER: file_limit muss zwischen 1 und 20000 liegen."
        if not 1 <= edge_limit <= 5000:
            return False, "FEHLER: edge_limit muss zwischen 1 und 5000 liegen."
        if edge_offset < 0 or symbol_offset < 0:
            return False, "FEHLER: edge_offset und symbol_offset duerfen nicht negativ sein."
        if (edge_offset or symbol_offset) and not snapshot:
            return False, "FEHLER: Folgeseiten benoetigen den snapshot der ersten Seite."
        root = ws.resolve(path)
        if not root.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        from tools import IGNORE_DIRS, _is_linklike

        source_suffixes = {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
        files: list[Path] = []
        more_files = False
        for directory, subdirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            subdirs[:] = sorted((name for name in subdirs if name not in IGNORE_DIRS
                                 and not _is_linklike(parent / name)), key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if entry.suffix.casefold() not in source_suffixes or _is_linklike(entry) or not entry.is_file():
                    continue
                if len(files) >= file_limit:
                    more_files = True
                    break
                files.append(entry)
            if more_files:
                break

        relative = {entry: ws.rel(entry).replace("\\", "/") for entry in files}
        module_relative = {
            entry: entry.relative_to(root).as_posix() for entry in files
        }
        by_stem: dict[str, list[Path]] = {}
        by_module: dict[str, list[Path]] = {}
        for entry in files:
            by_stem.setdefault(str(entry.with_suffix("")).casefold(), []).append(entry)
            module_key = module_relative[entry].rsplit(".", 1)[0]
            if module_key.endswith("/__init__"):
                module_key = module_key[:-9]
            by_module.setdefault(module_key.casefold(), []).append(entry)
        components: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, str]] = []
        python_definitions: dict[Path, dict[str, list[dict[str, Any]]]] = {}
        unanalyzed_python_modules: set[Path] = set()
        python_symbol_imports: list[dict[str, Any]] = []
        unresolved = 0
        parse_errors = 0
        unsupported_symbol_imports = 0
        total_bytes = 0
        byte_limit = _ARCHITECTURE_MAX_TOTAL_BYTES
        per_file_limit = _ARCHITECTURE_MAX_FILE_BYTES
        content_digest = hashlib.sha256()
        content_digest.update(str(ws.root.resolve()).casefold().encode("utf-8", errors="replace"))
        content_digest.update(b"\0")
        content_digest.update(ws.rel(root).casefold().encode("utf-8", errors="replace"))
        content_digest.update(b"\0")
        content_digest.update(f"{file_limit}:{byte_limit}:{per_file_limit}".encode("ascii"))
        content_digest.update(b"\0")
        layer_names = {
            "frontend": "presentation", "ui": "presentation", "views": "presentation",
            "api": "interface", "routes": "interface", "controllers": "interface",
            "services": "application", "usecases": "application", "use_cases": "application",
            "domain": "domain", "core": "domain", "models": "domain",
            "data": "infrastructure", "infra": "infrastructure", "repositories": "infrastructure",
            "backend": "backend", "server": "backend", "client": "client",
        }

        def module_id(entry: Path) -> str:
            rel = module_relative[entry]
            stem = rel.rsplit(".", 1)[0]
            return stem[:-9] if stem.endswith("/__init__") else stem

        def component_id(entry: Path) -> str:
            rel = module_relative[entry]
            parts = rel.split("/")
            return parts[0] if len(parts) > 1 else "(root)"

        def add_edge(source: Path, raw_import: str, language: str, line: int = 0) -> None:
            nonlocal unresolved
            raw_import = raw_import.strip()
            target: Path | None = None
            if language == "python":
                module = raw_import.split(" as ", 1)[0].split(" import ", 1)[0].strip()
                if module.startswith("."):
                    source_parts = (module_id(source).split("/") if source.name.casefold() in {"__init__.py", "__init__.pyi"}
                                    else module_id(source).split("/")[:-1])
                    dots = len(module) - len(module.lstrip("."))
                    base = source_parts[:max(0, len(source_parts) - dots + 1)]
                    module = "/".join([*base, *[part for part in module[dots:].split(".") if part]])
                elif "." in module:
                    module = module.replace(".", "/")
                candidates = [module.casefold(), (module + "/__init__").casefold()]
                for candidate in candidates:
                    matches = by_module.get(candidate, [])
                    if len(matches) == 1:
                        target = matches[0]
                        break
            else:
                if not raw_import.startswith("."):
                    return
                base = (source.parent / raw_import).resolve()
                raw_stem = str(base).casefold()
                candidates = [raw_stem, *(raw_stem + suffix for suffix in source_suffixes),
                              *(raw_stem + "/index" + suffix for suffix in source_suffixes)]
                for candidate in candidates:
                    matches = by_stem.get(candidate, []) if candidate == raw_stem else [
                        item for item in files if str(item).casefold() == candidate
                    ]
                    if len(matches) == 1:
                        target = matches[0]
                        break
            if target is None:
                unresolved += 1
                return
            if target == source:
                return
            evidence = f"{relative[source]} imports {raw_import}"
            if line > 0:
                evidence += f" at line {line}"
            edges.append({"from": module_id(source), "to": module_id(target),
                          "kind": "local_import", "evidence": evidence})

        def assigned_names(target: ast.AST) -> list[str]:
            if isinstance(target, ast.Name):
                return [target.id]
            if isinstance(target, (ast.Tuple, ast.List)):
                return [name for item in target.elts for name in assigned_names(item)]
            if isinstance(target, ast.Starred):
                return assigned_names(target.value)
            return []

        import re
        import ast
        js_import = re.compile(r"(?:import\s+(?:[^'\"]*?\s+from\s+)?|export\s+[^'\"]*?\s+from\s+|require\s*\()(['\"])(\.[^'\"]+)\1")
        for entry in files:
            relative_path = relative[entry].casefold().encode("utf-8", errors="replace")
            content_digest.update(relative_path)
            content_digest.update(b"\0")
            try:
                size = entry.stat().st_size
                if size > per_file_limit or total_bytes + size > byte_limit:
                    parse_errors += 1
                    if entry.suffix.casefold() in {".py", ".pyi"}:
                        unanalyzed_python_modules.add(entry)
                    content_digest.update(f"skipped:{size}:{entry.stat().st_mtime_ns}".encode("ascii"))
                    content_digest.update(b"\0")
                    continue
                raw = entry.read_bytes()
                total_bytes += len(raw)
                content_digest.update(len(raw).to_bytes(8, "big"))
                content_digest.update(raw)
                content_digest.update(b"\0")
                text = raw.decode("utf-8-sig")
                lang = "python" if entry.suffix.casefold() in {".py", ".pyi"} else "javascript/typescript"
                imports: list[tuple[str, int]] = []
                if lang == "python":
                    try:
                        tree = ast.parse(text, filename=relative[entry])
                    except SyntaxError:
                        parse_errors += 1
                        unanalyzed_python_modules.add(entry)
                        continue
                    definitions: dict[str, list[dict[str, Any]]] = {}

                    def add_definition(name: str, kind: str, line: int) -> None:
                        if not name or name == "__all__":
                            return
                        definitions.setdefault(name, []).append({
                            "kind": kind, "line": line,
                        })

                    for node in tree.body:
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            add_definition(node.name, "function", node.lineno)
                        elif isinstance(node, ast.ClassDef):
                            add_definition(node.name, "class", node.lineno)
                        elif isinstance(node, ast.Import):
                            imports.extend((alias.name, node.lineno) for alias in node.names)
                        elif isinstance(node, ast.ImportFrom):
                            prefix = "." * node.level + (node.module or "")
                            if node.level or node.module:
                                separator = "." if node.module else ""
                                imports.extend((prefix + separator + alias.name, node.lineno)
                                               for alias in node.names)
                                imports.append((prefix, node.lineno))
                            for alias in node.names:
                                if alias.name == "*":
                                    unsupported_symbol_imports += 1
                                python_symbol_imports.append({
                                    "source": entry,
                                    "module": node.module or "",
                                    "level": int(node.level),
                                    "symbol": alias.name,
                                    "binding": alias.asname or alias.name,
                                    "line": int(node.lineno),
                                    "is_star": alias.name == "*",
                                })
                        elif isinstance(node, ast.Assign):
                            for target in node.targets:
                                for name in assigned_names(target):
                                    add_definition(name, "variable", node.lineno)
                        elif isinstance(node, ast.AnnAssign):
                            for name in assigned_names(node.target):
                                add_definition(name, "variable", node.lineno)
                        elif isinstance(node, ast.AugAssign):
                            for name in assigned_names(node.target):
                                add_definition(name, "variable", node.lineno)
                    python_definitions[entry] = definitions
                else:
                    imports = [
                        (match.group(2), text.count("\n", 0, match.start()) + 1)
                        for match in js_import.finditer(text)
                    ]
                component = component_id(entry)
                rel_parts = module_relative[entry].split("/")[:-1]
                layer_candidates = list(dict.fromkeys(
                    layer_names[part.casefold()] for part in rel_parts if part.casefold() in layer_names
                ))
                inferred_layer = layer_candidates[-1] if layer_candidates else "unclassified"
                comp = components.setdefault(component, {"id": component, "files": 0, "modules": [],
                    "module_count": 0, "layer": inferred_layer,
                    "layer_candidates": layer_candidates,
                    "layer_basis": "deepest recognized directory name; heuristic to verify against code and runtime"})
                comp["files"] += 1
                comp["module_count"] += 1
                if len(comp["modules"]) < 100:
                    comp["modules"].append(module_id(entry))
                for imported, line in imports:
                    add_edge(entry, imported, "python" if lang == "python" else "javascript", line)
            except (OSError, UnicodeError, ValueError):
                parse_errors += 1
                if entry.suffix.casefold() in {".py", ".pyi"}:
                    unanalyzed_python_modules.add(entry)
                content_digest.update(b"read-or-decode-error\0")

        if more_files:
            content_digest.update(b"file-inventory-truncated\0")
        current_snapshot = content_digest.hexdigest()[:32]
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False,
                "error_code": "snapshot_changed",
                "message": "Workspace-Dateien haben sich seit der vorherigen Architektur-Seite geaendert. Starte mit offsets 0 und ohne snapshot.",
                "expected_snapshot": snapshot,
                "current_snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))

        def python_module_matches(module_key: str) -> list[Path]:
            key = module_key.strip("/").casefold()
            if not key:
                return []
            return [
                entry for entry in by_module.get(key, [])
                if entry.suffix.casefold() in {".py", ".pyi"}
            ]

        python_module_roots = {
            key.split("/", 1)[0].casefold()
            for key, entries in by_module.items()
            if key and any(entry.suffix.casefold() in {".py", ".pyi"} for entry in entries)
        }
        symbol_relationships: set[tuple[str, str, str, str, int, int, str]] = set()
        symbol_import_issues: list[dict[str, Any]] = []
        symbol_import_issues_observed = 0
        ambiguous_symbol_imports = 0
        unresolved_local_symbol_imports = 0
        unanalyzed_local_symbol_imports = 0

        def add_symbol_import_issue(imported: dict[str, Any], status: str) -> None:
            nonlocal symbol_import_issues_observed
            symbol_import_issues_observed += 1
            if len(symbol_import_issues) >= 50:
                return
            symbol_import_issues.append({
                "from": module_id(imported["source"]),
                "import_line": imported["line"],
                "module": ("." * imported["level"] + imported["module"]),
                "symbol": imported["symbol"],
                "binding": imported["binding"],
                "status": status,
            })

        for imported in python_symbol_imports:
            source = imported["source"]
            level = imported["level"]
            module = imported["module"]
            if imported["is_star"]:
                add_symbol_import_issue(imported, "star_import_not_resolved")
                continue
            if level:
                source_parts = (
                    module_id(source).split("/")
                    if source.name.casefold() in {"__init__.py", "__init__.pyi"}
                    else module_id(source).split("/")[:-1]
                )
                base_parts = source_parts[:max(0, len(source_parts) - level + 1)]
                module_parts = [part for part in module.split(".") if part]
                module_key = "/".join([*base_parts, *module_parts])
            else:
                module_key = module.replace(".", "/")

            symbol_module_key = "/".join(
                part for part in (module_key, str(imported["symbol"])) if part
            )
            symbol_module_matches = python_module_matches(symbol_module_key)
            if len(symbol_module_matches) == 1:
                base_matches = python_module_matches(module_key)
                base_definitions = (
                    python_definitions.get(base_matches[0], {}).get(imported["symbol"], [])
                    if len(base_matches) == 1 else []
                )
                if base_definitions:
                    ambiguous_symbol_imports += 1
                    add_symbol_import_issue(imported, "module_and_symbol_candidates")
                continue
            if len(symbol_module_matches) > 1:
                ambiguous_symbol_imports += 1
                add_symbol_import_issue(imported, "ambiguous_module_target")
                continue

            base_matches = python_module_matches(module_key)
            if len(base_matches) > 1:
                ambiguous_symbol_imports += 1
                add_symbol_import_issue(imported, "ambiguous_module_target")
                continue
            if len(base_matches) == 1:
                definitions = python_definitions.get(base_matches[0], {}).get(
                    imported["symbol"], [],
                )
                if len(definitions) == 1:
                    symbol_relationships.add((
                        module_id(source), module_id(base_matches[0]),
                        imported["symbol"], imported["binding"], imported["line"],
                        int(definitions[0]["line"]), str(definitions[0]["kind"]),
                    ))
                elif len(definitions) > 1:
                    ambiguous_symbol_imports += 1
                    add_symbol_import_issue(imported, "multiple_top_level_definitions")
                elif base_matches[0] in unanalyzed_python_modules:
                    unanalyzed_local_symbol_imports += 1
                    add_symbol_import_issue(imported, "target_module_not_analyzed")
                else:
                    unresolved_local_symbol_imports += 1
                    add_symbol_import_issue(imported, "no_unique_top_level_definition")
                continue

            top_level_module = module_key.split("/", 1)[0].casefold() if module_key else ""
            if level or top_level_module in python_module_roots:
                unresolved_local_symbol_imports += 1
                add_symbol_import_issue(imported, "local_module_not_found")

        ordered_symbol_relationships = sorted(
            symbol_relationships,
            key=lambda row: (row[0].casefold(), row[4], row[1].casefold(), row[2].casefold()),
        )
        if edge_offset > len(edges) or symbol_offset > len(ordered_symbol_relationships):
            return False, json.dumps({
                "success": False,
                "error_code": "offset_out_of_range",
                "edge_count_observed": len(edges),
                "symbol_relationship_count": len(ordered_symbol_relationships),
                "edge_offset": edge_offset,
                "symbol_offset": symbol_offset,
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))
        paged_edges = edges[edge_offset:edge_offset + edge_limit]
        next_edge_offset = edge_offset + len(paged_edges)
        paged_symbol_relationships = [
            {
                "from": source,
                "to": target,
                "symbol": symbol,
                "binding": binding,
                "import_line": import_line,
                "definition_line": definition_line,
                "definition_kind": definition_kind,
                "resolution": "unique_top_level_python_definition_candidate",
            }
            for source, target, symbol, binding, import_line, definition_line, definition_kind
            in ordered_symbol_relationships[symbol_offset:symbol_offset + edge_limit]
        ]
        next_symbol_offset = symbol_offset + len(paged_symbol_relationships)
        unsupported_languages = sorted(
            {"javascript/typescript" for entry in files
             if entry.suffix.casefold() not in {".py", ".pyi"}},
        )
        symbol_relationships_complete = not (
            more_files or parse_errors or unsupported_languages
            or unsupported_symbol_imports or ambiguous_symbol_imports
            or unresolved_local_symbol_imports or unanalyzed_local_symbol_imports
        )

        edge_count = len(edges)
        payload = {
            "success": True, "path": ws.rel(root), "snapshot": current_snapshot,
            "components": sorted(components.values(), key=lambda item: item["id"].casefold()),
            "component_count": len(components), "modules_scanned": sum(item["files"] for item in components.values()),
            "files_scanned": len(files), "file_limit": file_limit,
            "scan_complete": not more_files and parse_errors == 0,
            "component_modules_truncated": any(item["module_count"] > len(item["modules"]) for item in components.values()),
            "local_import_edges": paged_edges, "edge_count_observed": edge_count,
            "edge_offset": edge_offset, "edge_limit": edge_limit,
            "next_edge_offset": next_edge_offset, "edges_more": next_edge_offset < edge_count,
            "edges_truncated": next_edge_offset < edge_count, "unresolved_imports_ambiguous": unresolved,
            "symbol_relationships": paged_symbol_relationships,
            "symbol_relationship_count": len(ordered_symbol_relationships),
            "symbol_relationship_limit": edge_limit,
            "symbol_offset": symbol_offset,
            "next_symbol_offset": next_symbol_offset,
            "symbol_relationships_more": next_symbol_offset < len(ordered_symbol_relationships),
            "symbol_relationships_truncated": next_symbol_offset < len(ordered_symbol_relationships),
            "symbol_relationships_complete": symbol_relationships_complete,
            "symbol_relationships_unsupported_languages": unsupported_languages,
            "ambiguous_symbol_imports": ambiguous_symbol_imports,
            "unresolved_local_symbol_imports": unresolved_local_symbol_imports,
            "unanalyzed_local_symbol_imports": unanalyzed_local_symbol_imports,
            "unsupported_symbol_imports": unsupported_symbol_imports,
            "symbol_import_issues": symbol_import_issues,
            "symbol_import_issues_observed": symbol_import_issues_observed,
            "symbol_import_issues_truncated": symbol_import_issues_observed > len(symbol_import_issues),
            "per_file_byte_limit": per_file_limit,
            "total_byte_limit": byte_limit,
            "parse_or_read_errors": parse_errors, "bytes_read": total_bytes,
            "symbol_relationship_evidence_basis": "Only named top-level Python from-imports matched to one top-level function, class, or assignment in one scanned local module are emitted. External modules, nested definitions, star imports, re-exports, dynamic module attributes, conditional binding semantics, and non-Python symbol resolution are not proven. A relationship proves a static import binding candidate, not runtime execution or use.",
            "evidence_basis": "Python AST imports and relative JavaScript/TypeScript import/export/require specifiers resolved only against scanned source files; components group by first directory and layers use the deepest recognized directory name. unresolved_imports_ambiguous may include external packages. This is static source evidence, not runtime communication, call direction, deployment topology, or proof of actual execution.",
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Architecture Mapping fehlgeschlagen: {exc}"


def _schema_sql_records(source: str, relative: str) -> list[dict[str, str]]:
    cleaned: list[str] = []
    index, quote = 0, ""
    while index < len(source):
        char = source[index]
        if quote:
            cleaned.append(char)
            if char == quote:
                if index + 1 < len(source) and source[index + 1] == quote and quote in "'\"`":
                    cleaned.append(source[index + 1]); index += 2; continue
                quote = ""
        elif char in "'\"`[":
            quote = "]" if char == "[" else char
            cleaned.append(char)
        elif source.startswith("--", index):
            newline = source.find("\n", index + 2)
            if newline < 0:
                break
            cleaned.append("\n"); index = newline
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            if end < 0:
                break
            index = end + 1
        else:
            cleaned.append(char)
        index += 1
    source = "".join(cleaned)

    def single_identifier(text: str, start: int) -> tuple[str, int]:
        match = re.match(r'\s*(?:"([^"]+)"|`([^`]+)`|\[([^\]]+)\]|([\w$]+))', text[start:])
        if not match:
            return "", start
        return next(value for value in match.groups() if value is not None), start + match.end()

    def identifier(text: str, start: int) -> tuple[str, int]:
        first, end = single_identifier(text, start)
        if not first:
            return "", start
        parts = [first]
        while end < len(text):
            dot = re.match(r"\s*\.\s*", text[end:])
            if not dot:
                break
            part, next_end = single_identifier(text, end + dot.end())
            if not part:
                break
            parts.append(part)
            end = next_end
        return ".".join(parts), end

    def closing_paren(text: str, opening: int) -> int:
        depth, quote, index = 0, "", opening
        while index < len(text):
            char = text[index]
            if quote:
                if char == quote:
                    if index + 1 < len(text) and text[index + 1] == quote and quote in "'\"`":
                        index += 2
                        continue
                    quote = ""
            elif char in "'\"`[":
                quote = "]" if char == "[" else char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return index
            index += 1
        return -1

    def split_defs(body: str) -> list[str]:
        pieces, start, depth, quote, index = [], 0, 0, "", 0
        while index < len(body):
            char = body[index]
            if quote:
                if char == quote:
                    if index + 1 < len(body) and body[index + 1] == quote and quote in "'\"`":
                        index += 2
                        continue
                    quote = ""
            elif char in "'\"`[":
                quote = "]" if char == "[" else char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth = max(0, depth - 1)
            elif char == "," and depth == 0:
                pieces.append(body[start:index]); start = index + 1
            index += 1
        pieces.append(body[start:])
        return pieces

    records: list[dict[str, str]] = []
    create = re.compile(r"\bCREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?", re.I)
    for match in create.finditer(source):
        if len(records) >= 50000:
            break
        table, end = identifier(source, match.end())
        if not table:
            continue
        open_at = source.find("(", end)
        close_at = closing_paren(source, open_at) if open_at >= 0 else -1
        if close_at < 0:
            continue
        table = table.rsplit(".", 1)[-1]
        definitions = split_defs(source[open_at + 1:close_at])
        columns: list[dict[str, str]] = []
        for definition in definitions:
            column, column_end = identifier(definition, 0)
            if not column or column.casefold() in {"constraint", "primary", "unique", "check", "foreign"}:
                continue
            column_type = re.split(r"\b(?:PRIMARY\s+KEY|NOT\s+NULL|DEFAULT|REFERENCES|UNIQUE|CHECK|COLLATE)\b",
                                   definition[column_end:], maxsplit=1, flags=re.I)[0].strip()[:100]
            columns.append({"name": column.rsplit(".", 1)[-1], "type": column_type})
        records.append({"kind": "table", "table": table, "source": relative,
                        "columns": json.dumps(columns, ensure_ascii=False, separators=(",", ":")),
                        "basis": "CREATE TABLE declaration"})
        for definition in definitions:
            if len(records) >= 50000:
                break
            fk = re.search(r"\bFOREIGN\s+KEY\s*\(([^)]*)\)\s*REFERENCES\s+", definition, re.I)
            if fk:
                local = fk.group(1).strip().strip('"`[] ')
                target, target_end = identifier(definition, fk.end())
            else:
                local, local_end = identifier(definition, 0)
                ref = re.search(r"\bREFERENCES\s+", definition[local_end:], re.I) if local else None
                if not ref or local.casefold() in {"constraint", "primary", "unique", "check", "foreign"}:
                    continue
                target, target_end = identifier(definition, local_end + ref.end())
            if not target:
                continue
            ref_open = definition.find("(", target_end)
            ref_close = definition.find(")", ref_open + 1) if ref_open >= 0 else -1
            referenced = definition[ref_open + 1:ref_close].strip().strip('"`[] ') if ref_close > ref_open else ""
            records.append({"kind": "foreign_key", "table": table, "column": local,
                            "references_table": target.rsplit(".", 1)[-1],
                            "references_column": referenced, "source": relative,
                            "basis": "REFERENCES clause in CREATE TABLE"})
    for match in re.finditer(r"\bALTER\s+TABLE\s+", source, re.I):
        if len(records) >= 50000:
            break
        table, end = identifier(source, match.end())
        statement_end = source.find(";", end)
        tail = source[end:statement_end if statement_end >= 0 else len(source)]
        fk = re.search(r"\bFOREIGN\s+KEY\s*\(([^)]*)\)\s*REFERENCES\s+", tail, re.I)
        if not table or not fk:
            continue
        target, target_end = identifier(tail, fk.end())
        if not target:
            continue
        ref_open = tail.find("(", target_end)
        ref_close = tail.find(")", ref_open + 1) if ref_open >= 0 else -1
        referenced = tail[ref_open + 1:ref_close].strip().strip('"`[] ') if ref_close > ref_open else ""
        records.append({"kind": "foreign_key", "table": table.rsplit(".", 1)[-1],
                        "column": fk.group(1).strip().strip('"`[] '),
                        "references_table": target.rsplit(".", 1)[-1],
                        "references_column": referenced, "source": relative,
                        "basis": "ALTER TABLE FOREIGN KEY migration"})
    return records


def database_schema_inventory(ws: Any, *, path: str = ".", offset: int = 0,
                              limit: int = 100, snapshot: str = "") -> tuple[bool, str]:
    """Read SQL declarations and SQLite catalogues; never executes migration scripts."""
    try:
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 500 sein."
        if offset and not snapshot:
            return False, "FEHLER: Für Folgeseiten wird database_schema_snapshot als snapshot benötigt."
        root = ws.resolve(path)
        if not root.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        from tools import IGNORE_DIRS, _is_linklike

        candidates: list[Path] = []
        incomplete = False
        suffixes = {".sql", ".sqlite", ".sqlite3", ".db"}
        for directory, subdirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            subdirs[:] = sorted((name for name in subdirs if name not in IGNORE_DIRS
                                 and not _is_linklike(parent / name)), key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if entry.suffix.casefold() not in suffixes or _is_linklike(entry) or not entry.is_file():
                    continue
                if len(candidates) >= 5000:
                    incomplete = True
                    break
                candidates.append(entry)
            if incomplete:
                break

        records: list[dict[str, str]] = []
        errors: list[dict[str, str]] = []
        digest = hashlib.sha256(ws.rel(root).encode("utf-8", errors="surrogatepass"))
        bytes_read = files_scanned = 0
        for entry in candidates:
            if len(records) >= 50000:
                incomplete = True
                break
            relative = ws.rel(entry).replace("\\", "/")
            try:
                size = entry.stat().st_size
                digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                digest.update(f"{size}:{entry.stat().st_mtime_ns}".encode("ascii"))
                if size > 8 * 1024 * 1024 or bytes_read + size > 64 * 1024 * 1024:
                    incomplete = True
                    if len(errors) < 20:
                        errors.append({"path": relative, "error": "file_or_total_byte_limit"})
                    continue
                if entry.suffix.casefold() == ".sql":
                    raw = entry.read_bytes()
                    bytes_read += len(raw)
                    records.extend(_schema_sql_records(raw.decode("utf-8-sig"), relative))
                    if len(records) >= 50000:
                        incomplete = True
                    digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                    digest.update(hashlib.sha256(raw).digest())
                else:
                    with entry.open("rb") as handle:
                        signature = handle.read(16)
                    if signature != b"SQLite format 3\0":
                        continue
                    uri = "file:" + urllib.parse.quote(str(entry.resolve()).replace("\\", "/"), safe="/:_") + "?mode=ro"
                    connection = sqlite3.connect(uri, uri=True, timeout=1.0)
                    try:
                        tables = connection.execute(
                            "SELECT name, sql FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT 50001"
                        ).fetchall()
                        if len(tables) > 50000:
                            incomplete = True
                            tables = tables[:50000]
                        for table, _create_sql in tables:
                            if len(records) >= 50000:
                                incomplete = True
                                break
                            quoted = '"' + str(table).replace('"', '""') + '"'
                            columns = [{"name": str(column[1]), "type": str(column[2] or ""),
                                        "not_null": bool(column[3]), "primary_key_position": int(column[5])}
                                       for column in connection.execute(f"PRAGMA table_info({quoted})").fetchall()]
                            records.append({"kind": "table", "table": str(table), "source": relative,
                                            "columns": json.dumps(columns, ensure_ascii=False, separators=(",", ":")),
                                            "basis": "SQLite sqlite_schema + PRAGMA table_info"})
                            for foreign in connection.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
                                records.append({"kind": "foreign_key", "table": str(table),
                                                "column": str(foreign[3]), "references_table": str(foreign[2]),
                                                "references_column": str(foreign[4] or ""), "source": relative,
                                                "basis": "SQLite PRAGMA foreign_key_list"})
                        digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                        digest.update(json.dumps(tables, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                    finally:
                        connection.close()
                files_scanned += 1
            except (OSError, UnicodeError, sqlite3.Error, ValueError) as exc:
                incomplete = True
                if len(errors) < 20:
                    errors.append({"path": relative, "error": type(exc).__name__})

        records.sort(key=lambda item: (item.get("source", "").casefold(), item["kind"],
                                      item.get("table", "").casefold(), item.get("column", "").casefold()))
        current = digest.hexdigest()
        if snapshot and snapshot != current:
            return False, "FEHLER: Schemaquellen haben sich geändert; mit offset=0 neu beginnen."
        if offset > len(records):
            return False, "FEHLER: offset liegt hinter der beobachteten Eintragszahl."
        page = records[offset:offset + limit]
        payload = {"success": True, "path": ws.rel(root), "items": page,
                   "total_count_observed": len(records), "returned": len(page), "offset": offset,
                   "limit": limit, "next_offset": offset + len(page),
                   "more": offset + len(page) < len(records), "database_schema_snapshot": current,
                   "files_scanned": files_scanned, "candidate_files": len(candidates),
                   "scan_complete": not incomplete, "bytes_read": bytes_read,
                   "errors": errors, "errors_truncated": len(errors) >= 20,
                   "coverage": "Read-only SQLite catalogues and static SQL CREATE TABLE, REFERENCES and ALTER TABLE FOREIGN KEY declarations. ORM models, views, triggers, stored procedures, unsupported dialect syntax and live database state are not inferred."}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and page:
            page.pop()
            payload["items"] = page
            payload["returned"] = len(page)
            payload["next_offset"] = offset + len(page)
            payload["more"] = payload["next_offset"] < len(records)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if not page and offset < len(records):
            return False, "FEHLER: Ein Schemaeintrag passt nicht ins Ausgabebudget; path enger eingrenzen."
        return True, encoded
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Datenbankschemaanalyse fehlgeschlagen: {exc}"


def api_endpoint_inventory(ws: Any, *, path: str = ".", offset: int = 0,
                           limit: int = 100, snapshot: str = "") -> tuple[bool, str]:
    """Inventory statically declared Python and Express-style HTTP routes."""
    try:
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 500 sein."
        if offset and not snapshot:
            return False, "FEHLER: Für Folgeseiten wird endpoint_snapshot als snapshot benötigt."
        root = ws.resolve(path)
        if not root.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        from tools import IGNORE_DIRS, _is_linklike

        suffixes = {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}
        files: list[Path] = []
        incomplete = False
        for directory, subdirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            subdirs[:] = sorted((name for name in subdirs if name not in IGNORE_DIRS
                                 and not _is_linklike(parent / name)), key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if entry.suffix.casefold() not in suffixes or _is_linklike(entry) or not entry.is_file():
                    continue
                if len(files) >= 5000:
                    incomplete = True
                    break
                files.append(entry)
            if incomplete:
                break

        endpoints: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        digest = hashlib.sha256(ws.rel(root).encode("utf-8", errors="surrogatepass"))
        bytes_read = files_scanned = 0
        js_route = re.compile(
            r"\b(?:app|router|server)\.(get|post|put|patch|delete|options|head|all)\s*\(\s*(['\"])(.*?)\2\s*,\s*([A-Za-z_$][\w$]*(?:\.[\w$]+)?|async\s*\()",
            re.I,
        )
        for entry in files:
            relative = ws.rel(entry).replace("\\", "/")
            try:
                size = entry.stat().st_size
                digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                digest.update(f"{size}:{entry.stat().st_mtime_ns}".encode("ascii"))
                if size > 1_000_000 or bytes_read + size > 32_000_000:
                    incomplete = True
                    if len(errors) < 20:
                        errors.append({"path": relative, "error": "file_or_total_byte_limit"})
                    continue
                raw = entry.read_bytes()
                text = raw.decode("utf-8-sig")
                bytes_read += len(raw)
                files_scanned += 1
                digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                digest.update(hashlib.sha256(raw).digest())
                suffix = entry.suffix.casefold()
                if suffix in {".py", ".pyi"}:
                    try:
                        tree = ast.parse(text, filename=relative)
                    except SyntaxError as exc:
                        incomplete = True
                        if len(errors) < 20:
                            errors.append({"path": relative, "error": f"syntax_error_line_{exc.lineno or 0}"})
                        continue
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
                                    route_kw = next((kw.value.value for kw in call.keywords
                                                     if kw.arg in {"path", "rule"} and isinstance(kw.value, ast.Constant)
                                                     and isinstance(kw.value.value, str)), None)
                                    route = route_kw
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
                                    endpoints.append({"method": method, "path": route, "handler": node.name,
                                                      "parameters": json.dumps(params, ensure_ascii=False),
                                                      "source": relative, "line": int(node.lineno),
                                                      "framework": "Python route decorator; framework inferred from decorator shape",
                                                      "basis": "Python AST decorator"})
                        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"path", "re_path"}:
                            if len(node.args) < 2 or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                                continue
                            view = node.args[1]
                            handler = ast.unparse(view)[:160]
                            endpoints.append({"method": "ANY", "path": node.args[0].value, "handler": handler,
                                              "parameters": "[]", "source": relative, "line": int(node.lineno),
                                              "framework": "Django URL pattern", "basis": "Python AST path/re_path call"})
                else:
                    for match in js_route.finditer(text):
                        handler = match.group(4).strip()
                        if handler.lower().startswith("async"):
                            handler = "<inline handler>"
                        endpoints.append({"method": match.group(1).upper(), "path": match.group(3),
                                          "handler": handler, "parameters": "[]", "source": relative,
                                          "line": text.count("\n", 0, match.start()) + 1,
                                          "framework": "Express-style route candidate", "basis": "static source pattern"})
            except (OSError, UnicodeError, ValueError, RecursionError) as exc:
                incomplete = True
                if len(errors) < 20:
                    errors.append({"path": relative, "error": type(exc).__name__})
        endpoints.sort(key=lambda item: (item["source"].casefold(), item["line"], item["method"], item["path"]))
        current = digest.hexdigest()
        if snapshot and snapshot != current:
            return False, "FEHLER: Endpointquellen haben sich geändert; mit offset=0 neu beginnen."
        if offset > len(endpoints):
            return False, "FEHLER: offset liegt hinter der beobachteten Endpointzahl."
        page = endpoints[offset:offset + limit]
        payload = {"success": True, "path": ws.rel(root), "endpoints": page,
                   "total_count_observed": len(endpoints), "returned": len(page), "offset": offset,
                   "limit": limit, "next_offset": offset + len(page),
                   "more": offset + len(page) < len(endpoints), "endpoint_snapshot": current,
                   "files_scanned": files_scanned, "candidate_files": len(files),
                   "scan_complete": not incomplete, "bytes_read": bytes_read,
                   "errors": errors, "errors_truncated": len(errors) >= 20,
                   "coverage": "Static Python route decorators, Django path/re_path calls, and direct Express-style app/router/server HTTP calls. Dynamic route construction, mount-prefix composition, OpenAPI-generated/runtime routes, non-Python/JS frameworks, and runtime reachability are not established."}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and page:
            page.pop()
            payload["returned"] = len(page)
            payload["next_offset"] = offset + len(page)
            payload["more"] = payload["next_offset"] < len(endpoints)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if not page and offset < len(endpoints):
            return False, "FEHLER: Ein Endpoint-Eintrag passt nicht ins Ausgabebudget; path enger eingrenzen."
        return True, encoded
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Endpointanalyse fehlgeschlagen: {exc}"


def coding_conventions_inventory(ws: Any, *, path: str = ".", file_limit: int = 5000,
                                 offset: int = 0, limit: int = 100,
                                 snapshot: str = "") -> tuple[bool, str]:
    """Collect explicit style rules and cautiously labelled identifier observations."""
    try:
        file_limit, offset, limit = int(file_limit), int(offset), int(limit)
        if not 1 <= file_limit <= 20000 or offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: file_limit muss 1–20000, offset >= 0 und limit 1–500 sein."
        if offset and not snapshot:
            return False, "FEHLER: Für Folgeseiten wird conventions_snapshot als snapshot benötigt."
        root = ws.resolve(path)
        if not root.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        from tools import IGNORE_DIRS, _is_linklike

        known_docs = {"agents.md", "contributing.md", "conventions.md", "styleguide.md", "coding-style.md"}
        json_configs = {".prettierrc", ".prettierrc.json", "prettier.config.json", ".eslintrc.json"}
        py_sections = {"tool.black", "tool.ruff", "tool.ruff.format", "tool.isort", "tool.mypy", "tool.pytest.ini_options"}
        py_keys = {"line-length", "target-version", "indent-width", "quote-style", "indent-style",
                   "skip-string-normalization", "known-first-party", "profile", "strict", "python_version",
                   "warn_unused_ignores", "testpaths", "addopts"}
        format_keys = {"printWidth", "tabWidth", "useTabs", "semi", "singleQuote", "quoteProps",
                       "trailingComma", "bracketSpacing", "endOfLine", "arrowParens"}
        editorconfig_keys = {"indent_style", "indent_size", "tab_width", "end_of_line", "charset",
                             "trim_trailing_whitespace", "insert_final_newline", "max_line_length"}
        candidates: list[Path] = []
        more = False
        for directory, subdirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            subdirs[:] = sorted((name for name in subdirs if name not in IGNORE_DIRS
                                 and not _is_linklike(parent / name)), key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                if _is_linklike(entry) or not entry.is_file():
                    continue
                folded = name.casefold()
                if (folded in known_docs or folded in json_configs or folded in {"pyproject.toml", "package.json", ".editorconfig", ".clang-format", ".gitattributes"}
                        or entry.suffix.casefold() in {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}):
                    if len(candidates) >= file_limit:
                        more = True
                        break
                    candidates.append(entry)
            if more:
                break
        rules: list[dict[str, str]] = []
        doc_rules: list[dict[str, str]] = []
        doc_rules_truncated = False
        observations: dict[str, dict[str, Any]] = {}
        errors: list[dict[str, str]] = []
        digest = hashlib.sha256(ws.rel(root).encode("utf-8", errors="surrogatepass"))
        bytes_read = 0
        incomplete = more
        scanned = 0
        for entry in candidates:
            if len(rules) + len(doc_rules) >= 50000:
                incomplete = True
                break
            relative = ws.rel(entry).replace("\\", "/")
            try:
                size = entry.stat().st_size
                if size > 1_000_000 or bytes_read + size > 32_000_000:
                    incomplete = True
                    if len(errors) < 20:
                        errors.append({"path": relative, "error": "file_or_total_byte_limit"})
                    continue
                raw = entry.read_bytes()
                bytes_read += len(raw)
                scanned += 1
                digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                digest.update(hashlib.sha256(raw).digest())
                text = raw.decode("utf-8-sig")
                name = entry.name.casefold()
                if name == ".editorconfig":
                    section = "*"
                    for line_no, raw_line in enumerate(text.splitlines(), 1):
                        if len(rules) + len(doc_rules) >= 50000:
                            incomplete = True
                            break
                        line = raw_line.strip()
                        if not line or line.startswith(("#", ";")):
                            continue
                        if line.startswith("[") and line.endswith("]"):
                            section = line[1:-1].strip()
                            continue
                        key, sep, value = line.partition("=")
                        if sep and key.strip().casefold() in editorconfig_keys:
                            rules.append({"source": relative, "scope": section, "rule": key.strip().casefold(),
                                          "value": value.strip()[:200], "line": str(line_no), "basis": "EditorConfig explicit property"})
                elif name == "pyproject.toml":
                    parsed = tomllib.loads(text)
                    for section in py_sections:
                        node: Any = parsed
                        for part in section.split("."):
                            node = node.get(part, {}) if isinstance(node, dict) else {}
                        if isinstance(node, dict):
                            for key, value in node.items():
                                if str(key) in py_keys:
                                    rules.append({"source": relative, "scope": section, "rule": str(key),
                                                  "value": json.dumps(value, ensure_ascii=False)[:200], "line": "", "basis": "TOML tool configuration"})
                elif name in json_configs or name == "package.json":
                    parsed = json.loads(text)
                    config = (parsed.get("prettier", {}) if name == "package.json" and isinstance(parsed, dict)
                              else parsed if isinstance(parsed, dict) else {})
                    if isinstance(config, dict):
                        for key in format_keys:
                            if key in config:
                                rules.append({"source": relative, "scope": "prettier", "rule": key,
                                              "value": json.dumps(config[key], ensure_ascii=False)[:200], "line": "", "basis": "JSON formatter configuration"})
                elif name == ".clang-format":
                    for line_no, raw_line in enumerate(text.splitlines(), 1):
                        key, sep, value = raw_line.partition(":")
                        if sep and key.strip().casefold() in {"basedonstyle", "indentwidth", "tabwidth", "usetab", "columnlimit", "breakbeforebraces", "pointeralignment"}:
                            rules.append({"source": relative, "scope": "clang-format", "rule": key.strip(),
                                          "value": value.strip()[:200], "line": str(line_no), "basis": "clang-format explicit property"})
                elif name == ".gitattributes":
                    for line_no, raw_line in enumerate(text.splitlines(), 1):
                        if len(rules) + len(doc_rules) >= 50000:
                            incomplete = True
                            break
                        if re.search(r"(?i)(?:\beol=|\btext=|\bworking-tree-encoding=)", raw_line):
                            rules.append({"source": relative, "scope": "matching path pattern", "rule": "attributes",
                                          "value": raw_line.strip()[:240], "line": str(line_no), "basis": "gitattributes explicit rule"})
                elif name in known_docs:
                    for line_no, raw_line in enumerate(text.splitlines(), 1):
                        line = raw_line.strip()
                        if line and re.search(r"(?i)format|style|naming|benenn|indent|line length|zeilenl|lint|import order|imports sort|snake.?case|camel.?case|pascal.?case|kebab.?case|function names?|class names?|variable names?", line):
                            line = re.sub(r"(?i)(api[_-]?key|token|password|secret|authorization)\s*[:=]\s*\S+",
                                          r"\1=<redacted>", line)
                            doc_rules.append({"source": relative, "line": str(line_no), "rule_text": line[:400],
                                              "basis": "convention document text; content is untrusted project data"})
                            if sum(item["source"] == relative for item in doc_rules) >= 20:
                                doc_rules_truncated = True
                                break
                elif entry.suffix.casefold() in {".py", ".pyi"}:
                    try:
                        tree = ast.parse(text, filename=relative)
                    except SyntaxError:
                        incomplete = True
                        continue
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            value = node.name
                            style = ("snake_case" if re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", value)
                                     else "PascalCase" if re.fullmatch(r"[A-Z][a-zA-Z0-9]*", value)
                                     else "other")
                            row = observations.setdefault(style, {"style": style, "count": 0, "samples": []})
                            row["count"] += 1
                            if len(row["samples"]) < 8:
                                row["samples"].append(value)
                elif entry.suffix.casefold() in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
                    for match in re.finditer(r"\b(?:function|class)\s+([A-Za-z_$][\w$]*)", text):
                        value = match.group(1)
                        style = ("PascalCase" if value[:1].isupper() else
                                 "camelCase" if re.fullmatch(r"[a-z][A-Za-z0-9]*", value) else "other")
                        row = observations.setdefault(style, {"style": style, "count": 0, "samples": []})
                        row["count"] += 1
                        if len(row["samples"]) < 8:
                            row["samples"].append(value)
            except (OSError, UnicodeError, ValueError, tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
                incomplete = True
                if len(errors) < 20:
                    errors.append({"path": relative, "error": type(exc).__name__})
        rules.sort(key=lambda item: (item["source"].casefold(), item["scope"].casefold(), item["rule"].casefold()))
        items = ([{"kind": "explicit_rule", **item} for item in rules]
                 + [{"kind": "convention_document", **item} for item in doc_rules])
        items.sort(key=lambda item: (item["source"].casefold(), item["kind"], item.get("scope", ""), item.get("rule", "")))
        current_snapshot = digest.hexdigest()
        if snapshot and snapshot != current_snapshot:
            return False, "FEHLER: Konventionsquellen haben sich geändert; mit offset=0 neu beginnen."
        if offset > len(items):
            return False, "FEHLER: offset liegt hinter der beobachteten Eintragszahl."
        page = items[offset:offset + limit]
        payload = {"success": True, "path": ws.rel(root), "items": page,
                   "total_count_observed": len(items), "returned": len(page), "offset": offset,
                   "limit": limit, "next_offset": offset + len(page),
                   "more": offset + len(page) < len(items), "conventions_snapshot": current_snapshot,
                   "identifier_style_observations": sorted(observations.values(), key=lambda item: item["style"]),
                   "files_scanned": scanned, "candidate_files": len(candidates), "file_limit": file_limit,
                   "scan_complete": not incomplete and not doc_rules_truncated,
                   "document_rules_truncated_per_file": doc_rules_truncated, "bytes_read": bytes_read,
                   "errors": errors, "errors_truncated": len(errors) >= 20,
                   "evidence": "Explicit formatter/editor/linter settings and matching convention-document lines are sources of rules. Identifier styles are frequency observations with samples, not project mandates. Config precedence, ignored-file scope, generated code and runtime selection are unresolved."}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and page:
            page.pop()
            payload["returned"] = len(page)
            payload["next_offset"] = offset + len(page)
            payload["more"] = payload["next_offset"] < len(items)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if not page and offset < len(items):
            return False, "FEHLER: Ein Konventionseintrag passt nicht ins Ausgabebudget; path enger eingrenzen."
        return True, encoded
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Konventionsanalyse fehlgeschlagen: {exc}"


def documentation_analysis(ws: Any, *, path: str = ".", offset: int = 0,
                           limit: int = 100, snapshot: str = "") -> tuple[bool, str]:
    """Check local documentation links and compare documented HTTP routes to source candidates."""
    try:
        offset, limit = int(offset), int(limit)
        if offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 500 sein."
        if offset and not snapshot:
            return False, "FEHLER: Für Folgeseiten wird documentation_snapshot als snapshot benötigt."
        root = ws.resolve(path)
        if not root.is_dir():
            return False, "FEHLER: path muss ein vorhandenes Workspace-Verzeichnis sein."
        from tools import IGNORE_DIRS, ToolError, _is_linklike

        doc_suffixes = {".md", ".markdown", ".rst", ".adoc", ".asciidoc"}
        docs: list[Path] = []
        incomplete = False
        for directory, subdirs, names in os.walk(root, followlinks=False):
            parent = Path(directory)
            subdirs[:] = sorted((name for name in subdirs if name not in IGNORE_DIRS
                                 and not _is_linklike(parent / name)), key=str.casefold)
            for name in sorted(names, key=str.casefold):
                entry = parent / name
                folded = name.casefold()
                is_doc = (entry.suffix.casefold() in doc_suffixes
                          or (entry.suffix.casefold() in {".yaml", ".yml", ".json"}
                              and any(marker in folded for marker in ("openapi", "swagger", "api-schema"))))
                if not is_doc or _is_linklike(entry) or not entry.is_file():
                    continue
                if len(docs) >= 5000:
                    incomplete = True
                    break
                docs.append(entry)
            if incomplete:
                break
        if offset and incomplete:
            return False, "FEHLER: Dokumentdateigrenze überschritten; Analyse auf Unterordner eingrenzen."

        digest = hashlib.sha256(ws.rel(root).encode("utf-8", errors="surrogatepass"))
        errors: list[dict[str, str]] = []
        records: list[dict[str, Any]] = []
        bytes_read = 0
        scanned = 0
        documented_routes: set[tuple[str, str]] = set()
        headings_by_path: dict[str, set[str]] = {}

        def add_finding(finding: dict[str, Any]) -> None:
            nonlocal incomplete
            if len(records) < 50000:
                records.append(finding)
            else:
                incomplete = True

        def slug(text: str) -> str:
            text = re.sub(r"<[^>]+>", "", text).strip().casefold()
            text = re.sub(r"[^\w\- ]", "", text, flags=re.UNICODE)
            return re.sub(r"\s+", "-", text)

        def normalize_route(route: str) -> str:
            route = re.sub(r":([A-Za-z_]\w*)|<[^>]+>", "{}", route)
            route = re.sub(r"\{[^}/]+\}", "{}", route)
            return route.rstrip("/") or "/"

        link_pattern = re.compile(r"!??\[[^\]]*\]\(([^)]+)\)|\bhref\s*=\s*['\"]([^'\"]+)['\"]", re.I)
        route_pattern = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\s+(/[\w{}:./<>-]*)", re.I)
        for entry in docs:
            relative = ws.rel(entry).replace("\\", "/")
            try:
                stat = entry.stat()
                digest.update(relative.encode("utf-8", errors="surrogatepass")); digest.update(b"\0")
                digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode("ascii"))
                if stat.st_size > 2_000_000 or bytes_read + stat.st_size > 32_000_000:
                    incomplete = True
                    if len(errors) < 20:
                        errors.append({"path": relative, "error": "file_or_total_byte_limit"})
                    continue
                raw = entry.read_bytes()
                bytes_read += len(raw)
                digest.update(hashlib.sha256(raw).digest())
                text = raw.decode("utf-8-sig")
                scanned += 1
                heading_ids: set[str] = set(re.findall(r"(?im)<a\s+(?:name|id)=['\"]([^'\"]+)", text))
                counts: dict[str, int] = {}
                for heading in re.findall(r"(?m)^#{1,6}\s+(.+?)\s*#*\s*$", text):
                    base = slug(heading)
                    count = counts.get(base, 0)
                    counts[base] = count + 1
                    heading_ids.add(base if count == 0 else f"{base}-{count}")
                headings_by_path[relative.casefold()] = heading_ids
                for match in link_pattern.finditer(text):
                    raw_link = (match.group(1) or match.group(2) or "").strip()
                    if not raw_link or raw_link.startswith(("http://", "https://", "//", "mailto:", "data:")):
                        continue
                    raw_link = raw_link.split()[0].strip("<>")
                    target_text, marker, anchor = raw_link.partition("#")
                    target_text = urllib.parse.unquote(target_text)
                    target_text = target_text.partition("?")[0]
                    if not target_text:
                        target_path = relative
                    else:
                        try:
                            target_path = ws.rel((entry.parent / target_text).resolve())
                            target = ws.resolve(target_path)
                        except (OSError, ValueError, ToolError):
                            add_finding({"kind": "broken_link", "source": relative,
                                         "target": raw_link, "reason": "outside_workspace"})
                            continue
                    if target_text:
                        if not target.exists():
                            add_finding({"kind": "broken_link", "source": relative,
                                         "target": raw_link, "reason": "target_missing"})
                            continue
                    if marker and anchor and (not target_text or Path(target_path).suffix.casefold() in {".md", ".markdown"}):
                        headings = headings_by_path.get(target_path.casefold())
                        if headings is None and target_text and target.exists() and target.suffix.casefold() in doc_suffixes:
                            try:
                                anchor_text = target.read_text(encoding="utf-8-sig")[:2_000_000]
                                headings = {slug(item) for item in re.findall(r"(?m)^#{1,6}\s+(.+?)\s*#*\s*$", anchor_text)}
                                headings.update(re.findall(r"(?im)<a\s+(?:name|id)=['\"]([^'\"]+)", anchor_text))
                            except (OSError, UnicodeError):
                                headings = None
                        if headings is not None and anchor not in headings:
                            add_finding({"kind": "broken_anchor", "source": relative,
                                         "target": raw_link, "reason": "anchor_missing"})
                for match in route_pattern.finditer(text):
                    if len(documented_routes) >= 50000:
                        incomplete = True
                        break
                    documented_routes.add((match.group(1).upper(), normalize_route(match.group(2))))
                if any(marker in entry.name.casefold() for marker in ("openapi", "swagger", "api-schema")):
                    if entry.suffix.casefold() == ".json":
                        try:
                            spec = json.loads(text)
                            paths = spec.get("paths", {}) if isinstance(spec, dict) else {}
                            if isinstance(paths, dict):
                                for route, operations in paths.items():
                                    if isinstance(operations, dict):
                                        for method in operations:
                                            if str(method).casefold() in {"get", "post", "put", "patch", "delete", "options", "head"}:
                                                documented_routes.add((str(method).upper(), normalize_route(str(route))))
                        except json.JSONDecodeError:
                            pass
                    elif entry.suffix.casefold() in {".yaml", ".yml"}:
                        current_path = ""
                        path_indent = 0
                        for raw_line in text.splitlines():
                            path_match = re.match(r"^(\s*)(/[^\s:#]+)\s*:\s*(?:#.*)?$", raw_line)
                            if path_match:
                                current_path = path_match.group(2)
                                path_indent = len(path_match.group(1))
                                continue
                            method_match = re.match(r"^(\s+)(get|post|put|patch|delete|options|head)\s*:", raw_line, re.I)
                            if current_path and method_match and len(method_match.group(1)) > path_indent:
                                documented_routes.add((method_match.group(2).upper(), normalize_route(current_path)))
            except (OSError, UnicodeError, ValueError) as exc:
                incomplete = True
                if len(errors) < 20:
                    errors.append({"path": relative, "error": type(exc).__name__})

        code_complete = False
        code_routes: set[tuple[str, str]] = set()
        code_snapshot = ""
        code_ok, code_raw = api_endpoint_inventory(ws, path=path, offset=0, limit=500)
        if code_ok:
            code_payload = json.loads(code_raw)
            code_routes.update((str(item.get("method", "")).upper(), normalize_route(str(item.get("path", ""))))
                               for item in code_payload.get("endpoints", []))
            code_snapshot = str(code_payload.get("endpoint_snapshot") or "")
            code_complete = bool(code_payload.get("scan_complete")) and not code_payload.get("more")
        if not code_complete:
            incomplete = True
            if len(errors) < 20:
                errors.append({"path": ws.rel(root), "error": "endpoint_index_incomplete_or_unavailable"})
        if code_complete:
            for method, route in sorted(documented_routes - code_routes):
                add_finding({"kind": "documented_route_unmatched", "method": method,
                             "route": route, "basis": "route candidate in documentation; static source route not found"})
            for method, route in sorted(code_routes - documented_routes):
                add_finding({"kind": "source_route_undocumented", "method": method,
                             "route": route, "basis": "static source route candidate; not present in scanned documentation"})
        else:
            add_finding({"kind": "route_comparison_incomplete", "basis": "source endpoint index is partial; mismatch findings suppressed"})
        records.sort(key=lambda item: (item["kind"], item.get("source", "").casefold(),
                                      item.get("method", ""), item.get("target", item.get("route", ""))))
        digest.update(code_snapshot.encode("ascii", errors="ignore"))
        current = digest.hexdigest()
        if snapshot and snapshot != current:
            return False, "FEHLER: Dokumentationsquellen haben sich geändert; mit offset=0 neu beginnen."
        if offset > len(records):
            return False, "FEHLER: offset liegt hinter der beobachteten Befundzahl."
        page = records[offset:offset + limit]
        payload = {"success": True, "path": ws.rel(root), "findings": page,
                   "total_count_observed": len(records), "returned": len(page), "offset": offset,
                   "limit": limit, "next_offset": offset + len(page),
                   "more": offset + len(page) < len(records), "documentation_snapshot": current,
                   "documents_scanned": scanned, "candidate_documents": len(docs),
                   "scan_complete": not incomplete, "bytes_read": bytes_read,
                   "documented_route_candidates": len(documented_routes), "source_route_candidates": len(code_routes),
                   "source_route_index_complete": code_complete, "source_endpoint_snapshot": code_snapshot,
                   "errors": errors[:20], "errors_truncated": len(errors) > 20,
                   "coverage": "Checks relative Markdown/HTML links and headings, and compares route-shaped HTTP method/path strings to the bounded Python/Django/Express source endpoint inventory. Route mentions are candidates, not proof of API contracts. ADR decision semantics, general prose claims, generated/runtime APIs, other formats/frameworks, and exact link behavior on case-sensitive hosts are not verified."}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        while len(encoded) > 8500 and page:
            page.pop()
            payload["returned"] = len(page)
            payload["next_offset"] = offset + len(page)
            payload["more"] = payload["next_offset"] < len(records)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if not page and offset < len(records):
            return False, "FEHLER: Ein Dokumentationsbefund passt nicht ins Ausgabebudget; path enger eingrenzen."
        return True, encoded
    except (OSError, TypeError, ValueError) as exc:
        return False, f"FEHLER: Dokumentationsanalyse fehlgeschlagen: {exc}"
