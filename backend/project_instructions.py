"""Load conventional project instruction files into a bounded agent context."""
from __future__ import annotations

import os
from pathlib import Path

MAX_INSTRUCTION_FILE_CHARS = 8_000
MAX_INSTRUCTION_CONTEXT_CHARS = 24_000
MAX_INSTRUCTION_FILES = 64
SKIP_DIRECTORIES = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".next", "dist", "build",
}
PROJECT_INSTRUCTION_NAMES = (
    "AGENTS.md", "CLAUDE.md", "AGENTS.override.md", "CLAUDE.local.md",
)
TRUNCATION_MARKER = "\n[instruction truncated by Infliction]"


def _read_instruction(path: Path, limit: int) -> str:
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_file():
            return ""
        with resolved.open("r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(limit + 1)
        if len(text) > limit:
            return text[:limit].rstrip() + TRUNCATION_MARKER
        return text
    except OSError:
        return ""


def _project_instruction_files(root: Path) -> list[Path]:
    files: list[Path] = []
    root = root.resolve()
    if root.parent == root:
        return [
            root / name for name in PROJECT_INSTRUCTION_NAMES
            if (root / name).is_file()
        ]
    visited = 0
    for directory, names, filenames in os.walk(root, topdown=True, followlinks=False):
        visited += 1
        if visited > 2500:
            break
        current = Path(directory)
        names[:] = sorted(
            name for name in names
            if name.casefold() not in SKIP_DIRECTORIES
            and not (current / name).is_symlink()
        )
        names.sort(key=str.casefold)
        present = set(filenames)
        for filename in PROJECT_INSTRUCTION_NAMES:
            if filename not in present:
                continue
            path = current / filename
            try:
                resolved = path.resolve(strict=True)
                if resolved.is_file() and resolved.is_relative_to(root):
                    files.append(path)
            except (OSError, ValueError):
                continue
            if len(files) >= MAX_INSTRUCTION_FILES:
                return files
    return files


def collect_project_instructions(
    root: Path | str,
    *,
    home: Path | str | None = None,
    max_chars: int = MAX_INSTRUCTION_CONTEXT_CHARS,
) -> str:
    """Collect global, root, then nested rules in deterministic precedence order."""
    project_root = Path(root).expanduser().resolve()
    if not project_root.is_dir() or max_chars <= 0:
        return ""
    home_root = Path(home).expanduser() if home is not None else Path.home()
    candidates: list[tuple[Path, str, str]] = []
    for path, label in (
        (home_root / ".codex" / "AGENTS.md", "User AGENTS.md"),
        (home_root / ".claude" / "CLAUDE.md", "User CLAUDE.md"),
    ):
        content = _read_instruction(path, MAX_INSTRUCTION_FILE_CHARS)
        if content.strip():
            candidates.append((path, label, content))

    for path in _project_instruction_files(project_root):
        relative = path.parent.relative_to(project_root).as_posix()
        scope = "." if relative == "." else relative
        content = _read_instruction(path, MAX_INSTRUCTION_FILE_CHARS)
        if content.strip():
            candidates.append((path, f"Project instruction ({path.name}; scope: {scope})", content))

    blocks: list[str] = []
    used = 0
    for _, label, content in candidates:
        header = f"[{label}]\n"
        separator = "\n\n" if blocks else ""
        remaining = max_chars - used - len(separator) - len(header)
        if remaining <= 0:
            break
        body = content.strip()
        if len(body) > remaining:
            marker = TRUNCATION_MARKER
            if remaining <= len(marker):
                body = marker[:remaining]
            else:
                body = body[:remaining - len(marker)].rstrip() + marker
        block = separator + header + body
        blocks.append(block)
        used += len(block)
        if used >= max_chars:
            break
    return "".join(blocks)
