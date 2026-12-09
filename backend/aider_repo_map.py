from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from aider.repomap import RepoMap
from aider.special import is_important
from grep_ast import filename_to_lang
from pathspec import GitIgnoreSpec

from tools import ToolError, Workspace


_SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "node_modules", "vendor", "dist",
    "build", "target", "__pycache__", ".idea", ".vscode", ".aider.tags.cache.v3",
    ".aider.tags.cache.v4",
}
_SENSITIVE_NAMES = {
    ".env", ".npmrc", ".pypirc", "id_rsa", "id_ed25519", "credentials",
    "credentials.json", "secrets.json", "secrets.yaml", "secrets.yml",
}
_SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3"}
_MAX_REPO_DIRECTORIES = 2500
_MAX_REPO_FILES = 20000
_MAX_REPO_FILE_BYTES = 4_000_000
_MAX_REPO_CONTENT_BYTES = 64 * 1024 * 1024
_TAG_CONTENT_FINGERPRINT = "infliction_content_sha256"
_MAX_EXPLICIT_REPO_DEPENDENCIES = 24
_REPO_FILE_SUFFIX = (
    r"(?:dll|exe|sys|bin|so|dylib|py|pyi|js|mjs|cjs|ts|tsx|jsx|rs|go|cs|cpp|c|h|hpp|"
    r"java|kt|swift|rb|php|html|css|json|ya?ml|toml|md)"
)
_REPO_FILE_REFERENCE_RE = re.compile(
    r"(?<![\w.-])(?:[A-Za-z]:[\\/]|\\\\[^\\/\s]+[\\/]|\.\.?[\\/]|"
    r"(?:[\w.-]+[\\/]))*[\w.-]+\." + _REPO_FILE_SUFFIX + r"\b",
    re.IGNORECASE,
)
_REPO_QUOTED_FILE_REFERENCE_RE = re.compile(
    r"(?P<quote>[\"'`])(?P<path>[^\"'`\r\n]*?\." + _REPO_FILE_SUFFIX
    + r")(?P=quote)",
    re.IGNORECASE,
)
_REPO_SPACED_FILE_REFERENCE_RE = re.compile(
    r"(?<![\w.-])(?P<path>(?:[A-Za-z]:[\\/]|\\\\[^\\/\s]+[\\/]|\.\.?[\\/]|"
    r"[\w.-]+[\\/])[^\"'`<>|\r\n]*?\." + _REPO_FILE_SUFFIX
    + r")(?=$|[\s\"'`),;.!?:\]\}>])",
    re.IGNORECASE,
)


class _TokenCounter:
    def token_count(self, text: str) -> int:
        return max(1, len(text) // 4)


class _WorkspaceIO:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    def read_text(self, filename: str) -> str | None:
        try:
            path = self.workspace.resolve(filename)
            if not path.is_file() or path.stat().st_size > 4_000_000:
                return None
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError, ToolError):
            return None

    def tool_warning(self, *_args, **_kwargs) -> None:
        return None

    def tool_error(self, *_args, **_kwargs) -> None:
        return None

    def tool_output(self, *_args, **_kwargs) -> None:
        return None


def _repo_path_key(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).resolve())).replace("\\", "/").casefold()


def _repo_priority_paths(
    workspace: Workspace, task: str, additional_mentioned_paths=(), chat_file_paths=(),
) -> tuple[set[str], set[str]]:
    task_text = str(task or "")
    quoted_matches = list(_REPO_QUOTED_FILE_REFERENCE_RE.finditer(task_text))
    spaced_matches = list(_REPO_SPACED_FILE_REFERENCE_RE.finditer(task_text))
    candidates = [match.group("path").rstrip(".,;:!?)]}>") for match in quoted_matches]
    candidates.extend(match.group("path").rstrip(".,;:!?)]}>") for match in spaced_matches)
    spans = [match.span("path") for match in quoted_matches]
    spans.extend(match.span("path") for match in spaced_matches)
    candidates.extend(
        match.group(0).rstrip(".,;:!?)]}>")
        for match in _REPO_FILE_REFERENCE_RE.finditer(task_text)
        if not any(start <= match.start() and match.end() <= end for start, end in spans)
    )
    candidates.extend(str(path or "") for path in additional_mentioned_paths)
    candidates.extend(str(path or "") for path in chat_file_paths)
    priority: set[str] = set()
    priority_names: set[str] = set()
    for raw_path in candidates:
        raw_path = raw_path.strip()
        if not raw_path:
            continue
        try:
            path = workspace.resolve(raw_path)
            if (path.is_file()
                    and (filename_to_lang(str(path)) or is_important(workspace.rel(path)))):
                priority.add(_repo_path_key(path))
            elif (not Path(raw_path).is_absolute()
                  and "/" not in raw_path and "\\" not in raw_path):
                priority_names.add(Path(raw_path).name.casefold())
        except (OSError, ToolError, ValueError):
            if (not Path(raw_path).is_absolute()
                    and "/" not in raw_path and "\\" not in raw_path):
                priority_names.add(Path(raw_path).name.casefold())
            continue
    return priority, priority_names


def _repo_file_inventory(
    workspace: Workspace, *, priority_paths=(), priority_names=(),
) -> tuple[list[str], list[str]]:
    root = workspace.root.resolve()
    if root.parent == root:
        return [], []
    result: list[str] = []
    incomplete_reasons: set[str] = set()
    rules_by_dir: dict[Path, list[tuple[Path, GitIgnoreSpec]]] = {}

    def add_ignore_file(directory: Path, inherited: list[tuple[Path, GitIgnoreSpec]]):
        ignore_file = directory / ".gitignore"
        try:
            lines = ignore_file.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError):
            return inherited
        return [*inherited, (directory, GitIgnoreSpec.from_lines(lines))]

    def is_ignored(path: Path, is_dir: bool, rules: list[tuple[Path, GitIgnoreSpec]]) -> bool:
        ignored = False
        for base, spec in rules:
            try:
                relative = path.relative_to(base).as_posix()
            except ValueError:
                continue
            if is_dir:
                relative += "/"
            match = spec.check_file(relative).include
            if match is not None:
                ignored = match
        return ignored

    rules_by_dir[root] = add_ignore_file(root, [])
    directory_count = 0
    file_count = 0
    stop_scan = False
    pending_priority_paths = {_repo_path_key(path) for path in priority_paths}
    priority_names = {str(name).casefold() for name in priority_names}
    selected_paths: set[str] = set()
    selected_priority_paths: set[str] = set()

    def on_walk_error(_error: OSError) -> None:
        incomplete_reasons.add("directory_read_error")

    for directory, dirnames, filenames in os.walk(
            root, followlinks=False, onerror=on_walk_error):
        directory_count += 1
        if directory_count > _MAX_REPO_DIRECTORIES:
            incomplete_reasons.add("directory_limit")
            break
        parent = Path(directory)
        inherited = rules_by_dir.get(parent, rules_by_dir[workspace.root])
        dirnames[:] = [
            name for name in dirnames
            if name.casefold() not in _SKIP_DIRS
            and not (parent / name).is_symlink()
            and not getattr(parent / name, "is_junction", lambda: False)()
            and not is_ignored(parent / name, True, inherited)
        ]
        dirnames.sort(key=str.casefold)
        for name in dirnames:
            child = parent / name
            rules_by_dir[child] = add_ignore_file(child, inherited)
        for filename in sorted(filenames, key=str.casefold):
            path = parent / filename
            name = filename.casefold()
            suffix = path.suffix.casefold()
            if (path.is_symlink() or getattr(path, "is_junction", lambda: False)()
                    or name in _SENSITIVE_NAMES or suffix in _SENSITIVE_SUFFIXES
                    or name.startswith((".env.", "secret", "credential"))
                    or is_ignored(path, False, inherited)):
                continue
            if not (filename_to_lang(str(path)) or is_important(workspace.rel(path))):
                continue
            path_key = _repo_path_key(path)
            if path_key in selected_paths:
                pending_priority_paths.discard(path_key)
                continue
            is_priority = path_key in pending_priority_paths or name in priority_names
            if is_priority:
                pending_priority_paths.discard(path_key)
            try:
                if path.stat().st_size > _MAX_REPO_FILE_BYTES:
                    incomplete_reasons.add("large_source_file")
                    continue
            except OSError:
                incomplete_reasons.add("file_stat_error")
                continue
            if file_count >= _MAX_REPO_FILES:
                incomplete_reasons.add("file_limit")
                if is_priority:
                    replace_index = next((index for index, existing in enumerate(result)
                                          if _repo_path_key(existing)
                                          not in selected_priority_paths), None)
                    if replace_index is not None:
                        old_key = _repo_path_key(result[replace_index])
                        selected_paths.discard(old_key)
                        selected_priority_paths.discard(old_key)
                        result[replace_index] = str(path)
                        selected_paths.add(path_key)
                        selected_priority_paths.add(path_key)
                    else:
                        result.append(str(path))
                        selected_paths.add(path_key)
                        selected_priority_paths.add(path_key)
                elif not pending_priority_paths:
                    dirnames[:] = []
                    stop_scan = True
                    break
                continue
            file_count += 1
            result.append(str(path))
            selected_paths.add(path_key)
            if is_priority:
                selected_priority_paths.add(path_key)
        if (file_count >= _MAX_REPO_FILES and pending_priority_paths
                and not priority_names):
            def contains_pending_priority(directory_name: str) -> bool:
                child_key = _repo_path_key(parent / directory_name).rstrip("/")
                prefix = child_key + "/"
                return any(path_key.startswith(prefix) for path_key in pending_priority_paths)
            dirnames[:] = [name for name in dirnames if contains_pending_priority(name)]
        elif (file_count >= _MAX_REPO_FILES and not pending_priority_paths
                and not priority_names and dirnames):
            incomplete_reasons.add("file_limit")
            dirnames[:] = []
            stop_scan = True
        if stop_scan:
            break
    return result, sorted(incomplete_reasons)


def _repo_files(workspace: Workspace) -> list[str]:
    return _repo_file_inventory(workspace)[0]


def _content_sha256(filename: str) -> str | None:
    digest = hashlib.sha256()
    try:
        with open(filename, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _unique_symbol_dependency_text(repo_map: RepoMap, files: list[str]) -> str:
    definitions: dict[str, set[str]] = {}
    references: list[tuple[str, str, int]] = []
    for filename in files:
        try:
            relative = repo_map.get_rel_fname(filename).replace("\\", "/")
            tags = repo_map.get_tags(filename, relative) or []
        except Exception:
            continue
        for tag in tags:
            name = str(getattr(tag, "name", "") or "").strip()
            if not name:
                continue
            kind = str(getattr(tag, "kind", "") or "").casefold()
            if kind == "def":
                definitions.setdefault(name, set()).add(relative)
            elif kind == "ref":
                try:
                    line = int(getattr(tag, "line", -1)) + 1
                except (TypeError, ValueError):
                    line = 0
                references.append((relative, name, line))

    relationships: set[tuple[str, str, str, int]] = set()
    for source, name, line in references:
        defining_files = definitions.get(name, set())
        if len(defining_files) != 1:
            continue
        target = next(iter(defining_files))
        if target != source:
            relationships.add((source, target, name, line))
    if not relationships:
        return ""

    ordered = sorted(
        relationships,
        key=lambda item: (item[0].casefold(), item[1].casefold(), item[2].casefold(), item[3]),
    )
    shown = ordered[:_MAX_EXPLICIT_REPO_DEPENDENCIES]
    lines = [
        "REPO DEPENDENCIES (heuristic partial symbol matches, not a complete import/type graph):"
    ]
    for source, target, name, line in shown:
        safe_source = source.replace("\r", " ").replace("\n", " ")
        safe_target = target.replace("\r", " ").replace("\n", " ")
        safe_name = name.replace("\r", " ").replace("\n", " ")
        line_evidence = f"; line {line}" if line > 0 else ""
        lines.append(f"- {safe_source} -> {safe_target} via `{safe_name}`{line_evidence}")
    if len(ordered) > len(shown):
        lines.append(f"- [{len(ordered) - len(shown)} weitere Beziehungen ausgelassen]")
    return "\n".join(lines)


def _fit_dependency_text(text: str, max_chars: int) -> str:
    lines = str(text or "").splitlines()
    if not lines or max_chars <= 0:
        return ""
    complete = "\n".join(lines)
    if len(complete) <= max_chars:
        return complete

    header = lines[0]
    marker = "- [dependency lines omitted to fit RepoMap token budget]"
    if len(header) + 1 + len(marker) > max_chars:
        return ""

    selected = [header]
    used = len(header)
    for line in lines[1:]:
        if used + 1 + len(line) + 1 + len(marker) <= max_chars:
            selected.append(line)
            used += 1 + len(line)
    selected.append(marker)
    return "\n".join(selected)


def _contains_path_reference(text: str, candidate: str) -> bool:
    start = 0
    while True:
        index = text.find(candidate, start)
        if index < 0:
            return False
        end = index + len(candidate)
        before = text[index - 1] if index else ""
        after = text[end] if end < len(text) else ""
        left_ok = not before or not (before.isalnum() or before in "_./-")
        right_ok = not after or not (after.isalnum() or after in "_/-")
        if after == "." and end + 1 < len(text):
            right_ok = not (text[end + 1].isalnum() or text[end + 1] == "_")
        if left_ok and right_ok:
            return True
        start = index + 1


def _mentioned_workspace_paths(
    task: str, workspace: Workspace, files: list[str],
    additional_mentioned_paths=(),
) -> set[str]:
    normalized_task = str(task or "").replace("\\", "/").casefold()
    normalized_root = str(workspace.root).replace("\\", "/").rstrip("/").casefold()
    mentioned_tokens = set(re.findall(r"[a-z0-9_]+", normalized_task))
    basename_counts: dict[str, int] = {}
    for filename in files:
        basename = Path(filename).name.casefold()
        basename_counts[basename] = basename_counts.get(basename, 0) + 1
    mentioned: set[str] = set()
    for filename in files:
        path = Path(filename)
        relative = workspace.rel(path).replace("\\", "/")
        normalized_relative = relative.casefold()
        candidates = (normalized_relative, f"{normalized_root}/{normalized_relative}")
        basename = path.name.casefold()
        stem = path.stem.casefold()
        if (
            any(_contains_path_reference(normalized_task, candidate)
                for candidate in candidates)
            or (
                basename_counts.get(basename) == 1
                and _contains_path_reference(normalized_task, basename)
            )
            or (len(stem) >= 5 and stem in mentioned_tokens)
        ):
            mentioned.add(relative)
    indexed_paths = {
        workspace.rel(Path(filename)).replace("\\", "/").casefold():
        workspace.rel(Path(filename)).replace("\\", "/")
        for filename in files
    }
    for raw_path in additional_mentioned_paths:
        normalized = str(raw_path or "").replace("\\", "/").strip().casefold()
        while normalized.startswith("./"):
            normalized = normalized[2:]
        relative = indexed_paths.get(normalized)
        if relative:
            mentioned.add(relative)
    return mentioned


def _prioritize_repo_files(
    workspace: Workspace, files: list[str], mentioned_paths: set[str],
    chat_files: list[str], max_bytes: int | None = None,
) -> tuple[list[str], list[str]]:
    mentioned = {str(path).replace("\\", "/").casefold() for path in mentioned_paths}
    open_files = {str(Path(path).resolve()).casefold() for path in chat_files}
    prioritized: list[tuple[int, str, str]] = []
    for filename in files:
        relative = workspace.rel(Path(filename)).replace("\\", "/")
        resolved = str(Path(filename).resolve()).casefold()
        rank = (
            0 if relative.casefold() in mentioned else
            1 if resolved in open_files else
            2 if is_important(relative) else 3
        )
        prioritized.append((rank, relative.casefold(), filename))

    selected: list[str] = []
    incomplete_reasons: set[str] = set()
    total_bytes = 0
    budget = max(0, int(_MAX_REPO_CONTENT_BYTES if max_bytes is None else max_bytes))
    for _, _, filename in sorted(prioritized):
        try:
            size = Path(filename).stat().st_size
        except OSError:
            incomplete_reasons.add("file_stat_error")
            continue
        if size > budget - total_bytes:
            incomplete_reasons.add("source_byte_budget")
            continue
        selected.append(filename)
        total_bytes += size
    return selected, sorted(incomplete_reasons)


def build_repo_map(
    workspace: Workspace, task: str, *, map_tokens: int = 1024,
    additional_mentioned_paths=(), additional_mentioned_idents=(), chat_file_paths=(),
) -> str:
    additional_mentioned_paths = list(additional_mentioned_paths or ())
    chat_file_paths = list(chat_file_paths or ())
    priority_paths, priority_names = _repo_priority_paths(
        workspace, task, additional_mentioned_paths, chat_file_paths,
    )
    files, incomplete_reasons = _repo_file_inventory(
        workspace, priority_paths=priority_paths, priority_names=priority_names,
    )
    if not files:
        if incomplete_reasons:
            return "REPO MAP COVERAGE INCOMPLETE: " + ", ".join(incomplete_reasons)
        return ""
    mentioned_paths = _mentioned_workspace_paths(
        task, workspace, files, additional_mentioned_paths,
    )
    indexed_paths = {str(Path(filename).resolve()).casefold(): filename for filename in files}
    chat_files = []
    for raw_path in chat_file_paths:
        try:
            resolved = workspace.resolve(str(raw_path))
            indexed = indexed_paths.get(str(resolved).casefold())
        except (OSError, ToolError, ValueError):
            continue
        if indexed and indexed not in chat_files:
            chat_files.append(indexed)
    files, file_budget_reasons = _prioritize_repo_files(
        workspace, files, mentioned_paths, chat_files,
    )
    incomplete_reasons = sorted(set(incomplete_reasons) | set(file_budget_reasons))
    selected_files = set(files)
    chat_files = [filename for filename in chat_files if filename in selected_files]
    mentioned_idents = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", task))
    for index, raw_ident in enumerate(additional_mentioned_idents):
        if index >= 128:
            break
        ident = str(raw_ident or "").strip()
        if ident and len(ident) <= 128:
            mentioned_idents.add(ident)
    effective_map_tokens = max(128, min(int(map_tokens), 4096))
    repo_map = RepoMap(
        map_tokens=effective_map_tokens,
        root=str(workspace.root),
        main_model=_TokenCounter(),
        io=_WorkspaceIO(workspace),
        refresh="auto",
    )
    try:
        fingerprints = {filename: _content_sha256(filename) for filename in files}
        for filename, fingerprint in fingerprints.items():
            cached = repo_map.TAGS_CACHE.get(filename)
            if (cached is not None and (
                    not isinstance(cached, dict)
                    or fingerprint is None
                    or cached.get(_TAG_CONTENT_FINGERPRINT) != fingerprint)):
                repo_map.TAGS_CACHE.pop(filename, None)
        repo_map_text = repo_map.get_repo_map(
            chat_files=chat_files,
            other_files=files,
            mentioned_fnames=mentioned_paths,
            mentioned_idents=mentioned_idents,
        ) or ""
        dependency_text = _unique_symbol_dependency_text(repo_map, files)
        if dependency_text:
            dependency_chars = max(
                0, effective_map_tokens * 4 - len(repo_map_text) - 2,
            )
            dependency_text = _fit_dependency_text(
                dependency_text, dependency_chars,
            )
            if dependency_text:
                repo_map_text = f"{repo_map_text}\n\n{dependency_text}".strip()
        for filename, fingerprint in fingerprints.items():
            if fingerprint is None:
                continue
            cached = repo_map.TAGS_CACHE.get(filename)
            if isinstance(cached, dict):
                cached[_TAG_CONTENT_FINGERPRINT] = fingerprint
                repo_map.TAGS_CACHE[filename] = cached
        if incomplete_reasons:
            return (
                "REPO MAP COVERAGE INCOMPLETE: " + ", ".join(incomplete_reasons)
                + "\n" + repo_map_text
            )
        return repo_map_text
    finally:
        cache = getattr(repo_map, "TAGS_CACHE", None)
        close = getattr(cache, "close", None)
        if callable(close):
            close()
