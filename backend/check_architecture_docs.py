from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
PROJECT = BACKEND.parent
DEFAULT_DOC = PROJECT / "docs" / "architecture.md"
FINGERPRINT_PATTERN = "<!-- architecture-source-fingerprint:{fingerprint} -->"
MARKER_RE = re.compile(r"<!-- architecture-source-fingerprint:([0-9a-f]{64}) -->")


def source_files(root: Path) -> list[Path]:
    fixed = (
        "frontend/main.js", "frontend/backend_shutdown.cjs", "frontend/preload.js",
        "backend/server.py", "backend/agent.py", "backend/active_task.py",
        "backend/plan_mode.py", "backend/checkpoints.py", "backend/tools.py",
        "backend/providers.py", "backend/ollama_client.py", "backend/models.py",
        "backend/projects.py", "backend/crypto.py", "backend/defensive_research.py",
        "backend/coding_knowledge.py", "backend/knowledge_playbooks.py",
        "backend/reverse_toolkit.py", "backend/binary_analysis.py",
        "backend/mcp_client.py", "backend/runtime_analysis.py",
    )
    files = {root / relative for relative in fixed if (root / relative).is_file()}
    platform_dir = root / "backend"
    if platform_dir.is_dir():
        files.update(platform_dir.glob("platform_*.py"))
    renderer = root / "frontend" / "renderer"
    if renderer.is_dir():
        files.update(
            path for path in renderer.rglob("*")
            if path.is_file() and path.suffix.casefold() in {".js", ".cjs", ".html", ".css"}
        )
    return sorted(files, key=lambda path: path.relative_to(root).as_posix().casefold())


def source_fingerprint(root: Path = PROJECT) -> str:
    digest = hashlib.sha256()
    files = source_files(root)
    if not files:
        raise FileNotFoundError(f"No architecture source files found under {root}")
    for path in files:
        relative = path.relative_to(root).as_posix().encode("utf-8")
        content_hash = hashlib.sha256(path.read_bytes()).digest()
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(content_hash)
    return digest.hexdigest()


def replace_fingerprint(document: str, fingerprint: str) -> str:
    marker = FINGERPRINT_PATTERN.format(fingerprint=fingerprint)
    updated, count = MARKER_RE.subn(marker, document)
    if count != 1:
        raise ValueError(f"Expected exactly one architecture fingerprint marker, found {count}")
    return updated


def has_current_fingerprint(document: str, fingerprint: str) -> bool:
    match = MARKER_RE.search(document)
    return bool(match and match.group(1) == fingerprint)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check whether architecture.md matches its source modules.")
    parser.add_argument("--document", type=Path, default=DEFAULT_DOC)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="Fail when the architecture source marker is stale.")
    group.add_argument("--update", action="store_true", help="Update the source marker after reviewing the document.")
    args = parser.parse_args()
    document_path = args.document.resolve()
    try:
        document = document_path.read_text(encoding="utf-8")
        fingerprint = source_fingerprint(PROJECT)
        if args.check:
            if not has_current_fingerprint(document, fingerprint):
                print(f"Architecture documentation is stale: {document_path}", file=sys.stderr)
                return 1
            print(f"Architecture documentation matches source modules: {document_path}")
            return 0
        updated = replace_fingerprint(document, fingerprint)
        document_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{document_path.name}.", suffix=".tmp", dir=document_path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(updated)
            os.replace(temporary_name, document_path)
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
        print(f"Architecture source marker updated: {document_path}")
        return 0
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"Architecture documentation check failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
