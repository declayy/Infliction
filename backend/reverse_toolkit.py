"""Reverse-Engineering-Toolkit-Integrationen.

Die Funktionen kapseln externe Analysewerkzeuge. Fehlende Binaries/Module
werden als kontrollierter Status gemeldet, nicht als Crash.
"""
from __future__ import annotations

import json
import importlib.metadata
import importlib.util
import gzip
import heapq
import mmap
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import textwrap
import threading
from datetime import datetime, timezone
import uuid
import zipfile
from pathlib import Path
from typing import Any

from process_lifecycle import terminate_process_tree

MAX_OUTPUT_CHARS = 200_000
MAX_STRING_FILE_BYTES = 2 * 1024 * 1024 * 1024
MAX_EXTRACTED_STRINGS = 200
MAX_EXTRACTED_STRING_LENGTH = 500
MAX_UNIQUE_STRING_SCAN = 20_000
DEFAULT_TIMEOUT = 300
_DOTNET_LOCK = threading.RLock()
_DOTNET_RUNTIME_LOADED = False
_DOTNET_REFERENCES: set[str] = set()
_DOTNET_BRIDGE: dict[str, Any] | None = None


class ReverseToolkitError(RuntimeError):
    pass


def _confidence(level: str, reason: str) -> dict[str, str]:
    level = str(level or "low").lower()
    if level not in {"high", "medium", "low"}:
        level = "low"
    return {"level": level, "reason": reason}


def _evidence(kind: str, **data: Any) -> dict[str, Any]:
    return {"kind": kind, **data}


def _sha256_file(path: Path) -> str:
    digest = __import__("hashlib").sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ghidra_max_cpu() -> int:
    """Bound headless Ghidra CPU use; allow an explicit per-run override."""
    available = max(1, os.cpu_count() or 1)
    default = min(8, available)
    try:
        requested = int(os.environ.get("INFLICTION_GHIDRA_MAX_CPU", default))
    except (TypeError, ValueError):
        requested = default
    return max(1, min(requested, available))


def _detect_non_pe_format(path: Path, head: bytes) -> tuple[str, str, str, str]:
    """Return family, format id, evidence label, and confidence from content bytes."""
    suffix = path.suffix.casefold()
    if head.startswith(b"\xca\xfe\xba\xbe") and path.is_file():
        try:
            import lief  # type: ignore
            universal = lief.MachO.parse(str(path))
            if universal is not None and len(universal) > 0:
                return (
                    "native_executable", "mach_o_fat",
                    "LIEF-validated Mach-O universal binary", "high",
                )
        except Exception:
            pass
    signatures = (
        (b"GGUF", "model", "gguf_model", "GGUF magic", "high"),
        (b"\x7fELF", "native_executable", "elf", "ELF magic", "high"),
        (b"\x00asm\x01\x00\x00\x00", "wasm", "webassembly", "WASM v1 magic", "high"),
        (b"%PDF-", "document", "pdf", "PDF header", "high"),
        (b"\x89PNG\r\n\x1a\n", "media", "png_image", "PNG signature", "high"),
        (b"\xff\xd8\xff", "media", "jpeg_image", "JPEG marker", "high"),
        (b"GIF87a", "media", "gif_image", "GIF87a signature", "high"),
        (b"GIF89a", "media", "gif_image", "GIF89a signature", "high"),
        (b"SQLite format 3\x00", "database", "sqlite_database", "SQLite header", "high"),
        (b"\x1f\x8b\x08", "archive", "gzip_archive", "gzip header", "high"),
        (b"7z\xbc\xaf\x27\x1c", "archive", "7z_archive", "7-Zip signature", "high"),
        (b"Rar!\x1a\x07", "archive", "rar_archive", "RAR signature", "high"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "document", "ole_compound", "OLE compound signature", "high"),
        (b"\xca\xfe\xba\xbe", "managed_bytecode", "java_class", "Java class magic candidate", "medium"),
        (b"\xfe\xed\xfa\xce", "native_executable", "mach_o", "Mach-O 32-bit signature", "high"),
        (b"\xce\xfa\xed\xfe", "native_executable", "mach_o", "Mach-O 32-bit signature", "high"),
        (b"\xfe\xed\xfa\xcf", "native_executable", "mach_o", "Mach-O 64-bit signature", "high"),
        (b"\xcf\xfa\xed\xfe", "native_executable", "mach_o", "Mach-O 64-bit signature", "high"),
        (b"\xca\xfe\xba\xbf", "native_executable", "mach_o_fat", "Mach-O universal signature", "high"),
        (b"\xbe\xba\xfe\xca", "native_executable", "mach_o_fat", "Mach-O universal signature, byte-swapped", "high"),
        (b"\xbf\xba\xfe\xca", "native_executable", "mach_o_fat", "Mach-O universal 64-bit signature, byte-swapped", "high"),
        (b"PK\x03\x04", "archive", "zip_archive", "ZIP local-file header", "high"),
        (b"PK\x05\x06", "archive", "zip_archive", "ZIP empty-archive header", "high"),
        (b"PK\x07\x08", "archive", "zip_archive", "ZIP spanning signature", "high"),
        (b"RIFF", "media", "riff_container", "RIFF container header", "medium"),
    )
    for magic, family, file_type, label, confidence in signatures:
        if head.startswith(magic):
            if magic.startswith(b"PK") and path.is_file() and path.stat().st_size <= 64 * 1024 * 1024:
                try:
                    with zipfile.ZipFile(path) as archive:
                        names = {item.filename.casefold() for item in archive.infolist()[:20000]}
                    if "androidmanifest.xml" in names:
                        return "android_package", "android_apk", "ZIP with AndroidManifest.xml", "high"
                    if "meta-inf/manifest.mf" in names and any(name.endswith(".class") for name in names):
                        return "managed_bytecode", "java_archive", "ZIP with Java manifest and class entries", "high"
                    if ("[content_types].xml" in names and any(
                        name.startswith(("word/", "xl/", "ppt/")) for name in names
                    )):
                        return "document", "office_openxml", "Office Open XML package members", "high"
                except (OSError, zipfile.BadZipFile, RuntimeError):
                    pass
            return family, file_type, label, confidence
    if len(head) >= 265 and head[257:262] == b"ustar":
        return "archive", "tar_archive", "ustar marker", "high"
    if head.startswith((b"#!", b"<?xml", b"{", b"[")):
        return "text", "text_document", "text syntax prefix", "medium"
    try:
        sample = head.decode("utf-8-sig")
    except UnicodeDecodeError:
        sample = ""
    if sample and not any(ord(char) < 9 or 13 < ord(char) < 32 for char in sample):
        if suffix in {".py", ".js", ".jsx", ".ts", ".tsx", ".cs", ".java", ".c", ".h", ".cpp", ".go", ".rs"}:
            return "source_code", "source_text", "valid UTF-8 text sample", "medium"
        return "text", "text_document", "valid UTF-8 text sample", "low"
    return "unknown", "unknown_binary", "no recognized content signature", "low"


def archive_inventory(path: str, *, max_entries: int = 1000) -> str:
    p = _resolve_file(path)
    if p.stat().st_size > 512 * 1024 * 1024:
        return _err("archive_inventory", "Archive exceeds the 512 MiB metadata-scan limit.", path=str(p))
    limit = max(1, min(int(max_entries or 1000), 10000))
    entries: list[dict[str, Any]] = []
    truncated = False
    total_unpacked = 0
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as archive:
            infos = archive.infolist()
            truncated = len(infos) > limit
            for info in infos[:limit]:
                if info.is_dir():
                    continue
                total_unpacked += int(info.file_size)
                mode = (info.external_attr >> 16) & 0xFFFF
                is_symlink = stat.S_ISLNK(mode)
                sample = b""
                if not info.flag_bits & 0x1 and not is_symlink and info.file_size:
                    try:
                        with archive.open(info) as member:
                            sample = member.read(512)
                    except (OSError, RuntimeError, zipfile.BadZipFile):
                        pass
                family, file_type, signature, confidence = _detect_non_pe_format(
                    Path(info.filename), sample,
                ) if sample else ("unknown", "unknown_binary", "no sample", "low")
                entries.append({
                    "name": info.filename[:1000], "size_bytes": int(info.file_size),
                    "compressed_bytes": int(info.compress_size),
                    "encrypted": bool(info.flag_bits & 0x1), "symlink": is_symlink,
                    "unsafe_path": info.filename.startswith(("/", "\\")) or ".." in Path(info.filename).parts,
                    "family": family, "file_type": file_type,
                    "signature_evidence": signature, "confidence": confidence,
                })
        container = "zip"
    elif p.suffix.casefold() in {".gz", ".tgz"} or p.name.casefold().endswith(".tar.gz"):
        with gzip.open(p, "rb") as handle:
            sample = handle.read(512)
        family, file_type, signature, confidence = _detect_non_pe_format(Path(p.stem), sample)
        entries.append({
            "name": p.name[:-3], "size_bytes": None, "family": family,
            "file_type": file_type, "signature_evidence": signature,
            "confidence": confidence,
        })
        container = "gzip"
        total_unpacked = None
    else:
        import tarfile
        if not tarfile.is_tarfile(p):
            return _err("archive_inventory", "Datei ist kein unterstütztes ZIP/TAR/GZIP-Archiv.", path=str(p))
        with tarfile.open(p, "r:*") as archive:
            for index, member in enumerate(archive):
                if index >= limit:
                    truncated = True
                    break
                if not member.isfile():
                    continue
                total_unpacked += int(member.size)
                entries.append({
                    "name": member.name[:1000], "size_bytes": int(member.size),
                    "family": "unknown", "file_type": "not_sampled",
                    "signature_evidence": "TAR entry metadata only", "confidence": "low",
                    "unsafe_path": member.name.startswith(("/", "\\")) or ".." in Path(member.name).parts,
                })
        container = "tar"
    return _ok(
        "archive_inventory", path=str(p), container=container,
        entry_count=len(entries), declared_unpacked_bytes=total_unpacked,
        truncated=truncated, extracted=False, executed=False, entries=entries,
        limitations=[
            "Einträge wurden nicht extrahiert oder ausgeführt.",
            "Komprimierte Archive können verschachtelte Inhalte enthalten; Rekursion ist ein eigener Schritt.",
            "Inhaltsstichproben erkennen ein Format nur vorläufig; jeder Child-Parser muss es validieren.",
        ],
    )


def sqlite_inspect(path: str) -> str:
    p = _resolve_file(path)
    try:
        connection = sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=5)
        try:
            connection.execute("PRAGMA query_only=ON")
            integrity = connection.execute("PRAGMA quick_check(1)").fetchone()
            rows = connection.execute(
                "SELECT type, name, sql FROM sqlite_master "
                "WHERE type IN ('table','view','trigger','index') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY type, name LIMIT 5000"
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return _err("sqlite_inspect", f"SQLite konnte die Datenbank read-only nicht öffnen: {exc}", path=str(p))
    return _ok(
        "sqlite_inspect", path=str(p), read_only=True,
        integrity_check=str(integrity[0]) if integrity else "no_result",
        object_count=len(rows), truncated=len(rows) >= 5000,
        tables=[{"type": row[0], "name": row[1], "sql": str(row[2] or "")[:5000]} for row in rows],
        evidence=[_evidence("sqlite_schema", parser="sqlite3", objects=len(rows))],
    )


def tika_extract(path: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    tika = _which("tika", "tika.exe")
    jar = _tika_app_jar()
    if tika:
        cmd = [tika, "--text", str(p)]
    elif jar:
        java = _which("java", "java.exe")
        if not java:
            return _err("tika_extract", "Tika-JAR gefunden, Java-Runtime fehlt.", path=str(p), jar=jar)
        cmd = [java, "-jar", jar, "--text", str(p)]
    else:
        return _err("tika_extract", "Apache Tika CLI/JAR nicht gefunden.", path=str(p),
                    install_hint="TIKA_APP_JAR auf tika-app.jar setzen oder Tika CLI in PATH installieren.")
    result = _run(cmd, timeout=timeout)
    text = str(result.get("output") or "")
    return _ok(
        "tika_extract", success=bool(result.get("ok")), path=str(p),
        tool=cmd[0], result=result, text=text,
        extracted_chars=len(text), truncated="...[gekuerzt " in text,
        classification="observed",
        confidence=_confidence("medium" if result.get("ok") else "low",
                               "Textausgabe stammt von Apache Tika; eingebettete oder gescannte Inhalte koennen unvollstaendig sein."),
        caveats=["Text-/Metadatenextraktion ist keine Code-Dekompilierung."],
    )


def wasm_inspect(path: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    with p.open("rb") as handle:
        magic = handle.read(8)
    if magic != b"\x00asm\x01\x00\x00\x00":
        return _err("wasm_inspect", "Datei hat keine bestätigte WebAssembly-v1-Signatur.", path=str(p))
    exe = _which("wasm-objdump", "wasm-objdump.exe")
    if not exe:
        return _err("wasm_inspect", "WABT wasm-objdump wurde nicht gefunden.", path=str(p),
                    install_hint="WABT installieren und wasm-objdump in PATH aufnehmen.")
    result = _run([exe, "-x", "-d", str(p)], timeout=timeout)
    return _ok(
        "wasm_inspect", success=bool(result.get("ok")), path=str(p), tool=exe,
        output=str(result.get("output") or ""), result=result,
        classification="observed",
        confidence=_confidence("high" if result.get("ok") else "low",
                               "Struktur und Disassembly stammen direkt aus WABT; Semantik muss separat geprüft werden."),
        evidence=[_evidence("wasm_disassembly", tool=exe, command=result.get("cmd"))],
        caveats=["Disassembly ist keine Wiederherstellung des ursprünglichen Quelltexts."],
    )


def _non_pe_workflow(path: Path, head: bytes) -> str:
    family, file_type, signature, confidence = _detect_non_pe_format(path, head)
    status_payload: dict[str, Any] = {}
    try:
        status_payload = json.loads(status())
    except (TypeError, ValueError):
        pass
    tools = status_payload.get("tools") or {}

    def available(group: str, *keys: str) -> bool:
        if group in {"archive_inventory", "sqlite_inspect", "strings", "gguf_inspect"}:
            return True
        if group == "tika_extract":
            group = "tika"
        if group == "wasm_inspect":
            group = "wasm_tools"
        entry = tools.get(group, {})
        if not isinstance(entry, dict):
            return False
        for key in keys:
            value = entry.get(key)
            if isinstance(value, dict):
                if value.get("available") or value.get("path"):
                    return True
            elif value:
                return True
        return False

    routes: dict[str, list[tuple[str, str, tuple[str, ...], str]]] = {
        "model": [
            ("gguf_inspect", "Validate GGUF architecture, metadata, quantization and tensor descriptors without loading weights.", (), ""),
        ],
        "native_executable": [
            ("lief_pefile", "Parse PE, ELF and Mach-O headers, sections and symbol metadata with LIEF where supported.", ("lief", "pefile"), ""),
            ("ghidra_decompile", "Inventory and decompile native functions.", ("analyzeHeadless",), ""),
            ("floss_capa", "Collect static strings and capability-rule leads.", ("floss", "capa"), ""),
        ],
        "wasm": [
            ("wasm_inspect", "List WebAssembly sections, imports and exports with WABT.", ("wasm_objdump", "wasm_tools"), ""),
        ],
        "archive": [
            ("archive_inventory", "List ZIP/TAR/GZIP entries without extraction and classify bounded child samples.", (), ""),
            ("archive_tools", "Handle unsupported archive formats such as RAR or 7z under explicit resource limits.", ("7z", "7zz", "unblob", "binwalk"), ""),
        ],
        "managed_bytecode": [
            ("jadx", "Inspect Java class bytecode and control flow.", ("jadx",), ""),
        ],
        "android_package": [
            ("jadx", "Decode APK resources and inspect Java/Kotlin bytecode.", ("jadx",), ""),
        ],
        "document": [
            ("tika_extract", "Extract document text and metadata; this is not code decompilation.", ("tika", "tika_app_jar", "java"), ""),
            ("oletools", "Inspect OLE/Office macros if present.", ("olevba",), "if_ole_container"),
        ],
        "media": [
            ("tika_extract", "Extract media type and available metadata.", ("tika", "tika_app_jar", "java"), ""),
        ],
        "database": [
            ("sqlite_inspect", "Inspect SQLite schema and integrity read-only; do not scan table contents.", (), ""),
        ],
        "source_code": [
            ("roslyn_treesitter", "Parse syntax and report structural diagnostics.", ("tree_sitter", "tree_sitter_language_pack", "dotnet"), ""),
        ],
        "text": [],
        "unknown": [],
    }
    recommended = []
    for tool, purpose, keys, condition in routes.get(family, []):
        item = {"tool": tool, "available": available(tool, *keys), "purpose": purpose}
        if condition:
            item["condition"] = condition
        recommended.append(item)
    fallback = [
        {"tool": "strings", "available": True, "purpose": "Extract readable byte sequences as leads; absence is not proof."},
    ]
    expected_extensions = {
        "gguf_model": {".gguf"},
        "elf": {".elf", ".so"}, "mach_o": {".dylib", ".bundle"},
        "mach_o_fat": {".dylib", ".bundle"}, "webassembly": {".wasm"},
        "pdf": {".pdf"}, "png_image": {".png"}, "jpeg_image": {".jpg", ".jpeg"},
        "gif_image": {".gif"}, "sqlite_database": {".sqlite", ".sqlite3", ".db"},
        "zip_archive": {".zip", ".apk", ".jar", ".docx", ".xlsx", ".pptx"},
        "7z_archive": {".7z"}, "rar_archive": {".rar"},
        "gzip_archive": {".gz", ".tgz"}, "tar_archive": {".tar", ".tar.gz", ".tgz"},
    }
    valid_extensions = expected_extensions.get(file_type)
    mismatch = bool(valid_extensions and path.suffix.casefold() not in valid_extensions)
    limitations = [
        "Formatidentifikation ist ein Intake-Hinweis; der passende Parser muss das Format zusätzlich akzeptieren.",
        "Ein erkannter Container gilt erst nach begrenzter Extraktion und Klassifizierung seiner Einträge als abgedeckt.",
        "Dekompilierung oder Metadatenextraktion beweisen weder vollständiges Verständnis noch Originalquellcode.",
    ]
    if family == "unknown":
        limitations.append("Unbekanntes Format: Strings sind nur ein Fallback und kein Beleg für Inhalt oder Verhalten.")
    return _ok(
        "select_workflow", path=str(path), size_bytes=path.stat().st_size,
        sha256=_sha256_file(path),
        file_type=file_type, family=family, signature_evidence=signature,
        extension=path.suffix.casefold(), extension_mismatch=mismatch,
        baseline_steps=[], recommended_steps=recommended, fallback_steps=fallback,
        unavailable_tools=[item["tool"] for item in recommended if not item["available"]],
        limitations=limitations,
        evidence=[_evidence("content_signature", signature=signature, bytes_sampled=len(head))],
        confidence=_confidence(confidence, "Content-Signatur/UTF-8-Stichprobe; Bestätigung durch Familienparser steht aus."),
    )


def _ok(action: str, *, success: bool = True, **data: Any) -> str:
    payload = {"success": bool(success), "action": action, **data}
    payload.setdefault("classification", "derived")
    payload.setdefault("confidence", _confidence("medium", "Toolausgabe erfolgreich; semantische Deutung kann unvollständig sein."))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _err(action: str, message: str, **data: Any) -> str:
    payload = {
        "success": False,
        "action": action,
        "error": message,
        **data,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _resolve_file(path: str | Path | None) -> Path:
    raw = str(path or "").strip()
    if not raw:
        raise ReverseToolkitError("path ist erforderlich.")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    else:
        p = p.resolve()
    if not p.exists():
        raise ReverseToolkitError(f"Datei nicht gefunden: {p}")
    if not p.is_file():
        raise ReverseToolkitError(f"Kein Datei-Pfad: {p}")
    if p.stat().st_size <= 0:
        raise ReverseToolkitError("Datei ist leer.")
    return p


def _run(cmd: list[str], *, timeout: int = DEFAULT_TIMEOUT, cwd: str | None = None) -> dict[str, Any]:
    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            shell=False,
        )
        stdout, stderr = proc.communicate(timeout=max(1, int(timeout or DEFAULT_TIMEOUT)))
    except FileNotFoundError as e:
        return {"ok": False, "error": f"Nicht gefunden: {e}", "cmd": cmd}
    except subprocess.TimeoutExpired as exc:
        partial_stdout = exc.stdout or ""
        partial_stderr = exc.stderr or ""
        killed = terminate_process_tree(proc) if proc is not None else True
        try:
            stdout, stderr = proc.communicate(timeout=5) if proc is not None else ("", "")
        except (OSError, subprocess.TimeoutExpired):
            stdout, stderr = "", ""
        out = "".join((
            partial_stdout.decode("utf-8", errors="replace") if isinstance(partial_stdout, bytes) else str(partial_stdout),
            stdout or "",
            partial_stderr.decode("utf-8", errors="replace") if isinstance(partial_stderr, bytes) else str(partial_stderr),
            stderr or "",
        ))
        if len(out) > MAX_OUTPUT_CHARS:
            out = out[:MAX_OUTPUT_CHARS] + f"\n...[gekuerzt {len(out) - MAX_OUTPUT_CHARS} Zeichen]"
        return {
            "ok": False, "timed_out": True, "terminated": bool(killed),
            "error": f"Timeout nach {timeout}s", "output": out.strip(), "cmd": cmd,
        }
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "cmd": cmd}
    out = (stdout or "") + (("\n" + stderr) if stderr else "")
    if len(out) > MAX_OUTPUT_CHARS:
        out = out[:MAX_OUTPUT_CHARS] + f"\n...[gekuerzt {len(out) - MAX_OUTPUT_CHARS} Zeichen]"
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "output": out.strip(),
        "cmd": cmd,
    }


def _which(*names: str) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _analysis_tool_dirs() -> list[Path]:
    candidates = []
    configured = os.environ.get("INFLICTION_TOOLS_DIR", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        candidates.append(Path(frozen_root) / "vendor" / "re_tools")
    candidates.append(Path(__file__).resolve().parent / "vendor" / "re_tools")
    result = []
    seen = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return result


def _analysis_tool(*names: str) -> str | None:
    for folder in _analysis_tool_dirs():
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return str(candidate)
            for nested in folder.glob(f"*/{name}"):
                if nested.is_file():
                    return str(nested)
    return _which(*names)


def _tika_app_jar() -> str | None:
    configured = os.environ.get("TIKA_APP_JAR", "").strip()
    if configured and Path(configured).is_file():
        return str(Path(configured).resolve())
    for root in _analysis_tool_dirs():
        for pattern in ("tika-app*.jar", "tika/tika-app*.jar"):
            match = next((path for path in root.glob(pattern) if path.is_file()), None)
            if match is not None:
                return str(match.resolve())
    return None


def _py_module(name: str) -> dict[str, Any]:
    try:
        if importlib.util.find_spec(name) is None:
            return {
                "available": False, "module": name,
                "error": f"ModuleNotFoundError: No module named '{name}'",
            }
        distribution = {
            "z3": "z3-solver",
            "tree_sitter": "tree-sitter",
            "tree_sitter_language_pack": "tree-sitter-language-pack",
        }.get(name, name)
        try:
            version = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            version = None
        return {"available": True, "module": name, "version": version}
    except Exception as e:
        return {"available": False, "module": name, "error": f"{type(e).__name__}: {e}"}


def _dotnet_vendor_dir() -> Path:
    candidates = []
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        candidates.append(Path(frozen_root) / "vendor" / "dotnet")
    candidates.append(Path(__file__).resolve().parent / "vendor" / "dotnet")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def _dotnet_library_status(filename: str, version: str) -> dict[str, Any]:
    path = _dotnet_vendor_dir() / filename
    return {
        "available": path.is_file(),
        "version": version if path.is_file() else None,
        "path": str(path) if path.is_file() else None,
        "error": None if path.is_file() else f"Gebundelte .NET-Bibliothek fehlt: {filename}",
    }


def bundled_runtime_check() -> str:
    """Verifies the local analysis dependencies required by the packaged backend."""
    required_modules = (
        "angr", "pyvex", "lief", "pefile", "pythonnet", "clr_loader",
        "unicorn", "z3", "capstone", "keystone",
    )
    modules = {name: _py_module(name) for name in required_modules}
    binaries = {
        "floss": _analysis_tool("floss", "floss.exe"),
        "capa": _analysis_tool("capa", "capa.exe"),
        "ilspycmd": _analysis_tool("ilspycmd.exe", "ilspycmd"),
    }
    dotnet = {
        "dnlib": _dotnet_library_status("dnlib.dll", "4.5.0"),
        "asmresolver": _dotnet_library_status("AsmResolver.DotNet.dll", "6.1.0"),
    }
    missing = [
        name for name, result in modules.items()
        if not result.get("available")
    ]
    missing.extend(name for name, path in binaries.items() if not path)
    missing.extend(name for name, result in dotnet.items() if not result.get("available"))
    return _ok(
        "bundled_runtime_check", success=not missing,
        checks={"python_modules": modules, "binaries": binaries, "dotnet": dotnet},
        missing=missing,
        confidence=_confidence(
            "high" if not missing else "low",
            "Lokale Laufzeitinventur; externe Provider und Analyseergebnisse werden nicht getestet.",
        ),
    )


def _load_dotnet_bridge() -> dict[str, Any]:
    global _DOTNET_RUNTIME_LOADED, _DOTNET_BRIDGE
    with _DOTNET_LOCK:
        if _DOTNET_BRIDGE is not None:
            return _DOTNET_BRIDGE
        vendor = _dotnet_vendor_dir()
        references = {
            "dnlib.dll": "dnlib",
            "AsmResolver.dll": "asmresolver_core",
            "AsmResolver.PE.File.dll": "asmresolver_pe_file",
            "AsmResolver.PE.dll": "asmresolver_pe",
            "AsmResolver.DotNet.dll": "asmresolver_dotnet",
        }
        missing = [name for name in references if not (vendor / name).is_file()]
        if missing:
            raise FileNotFoundError(
                "Gebundelte .NET-Analysebibliotheken fehlen: " + ", ".join(missing)
            )
        from pythonnet import load

        if not _DOTNET_RUNTIME_LOADED:
            load("coreclr")
            _DOTNET_RUNTIME_LOADED = True
        import clr

        for filename, key in references.items():
            if key not in _DOTNET_REFERENCES:
                clr.AddReference(str(vendor / filename))
                _DOTNET_REFERENCES.add(key)
        from dnlib.DotNet import ModuleDefMD
        from AsmResolver.DotNet import ModuleDefinition

        _DOTNET_BRIDGE = {
            "ModuleDefMD": ModuleDefMD,
            "ModuleDefinition": ModuleDefinition,
        }
        return _DOTNET_BRIDGE


def _managed_types(roots: Any, limit: int = 100_000) -> tuple[int, list[str], bool]:
    sample: list[str] = []
    count = 0
    truncated = False
    stack = list(roots)
    while stack:
        item = stack.pop()
        count += 1
        if len(sample) < 80:
            sample.append(str(getattr(item, "FullName", getattr(item, "full_name", item))))
        nested = getattr(item, "NestedTypes", None)
        if nested is not None:
            stack.extend(list(nested))
        if count >= limit:
            truncated = bool(stack)
            break
    return count, sample, truncated


def _managed_method_record(type_def: Any, method: Any) -> dict[str, Any]:
    token = getattr(method, "MDToken", None)
    raw_token = getattr(token, "Raw", None) if token is not None else None
    try:
        token_text = f"0x{int(raw_token):08X}" if raw_token is not None else None
    except (TypeError, ValueError, OverflowError):
        token_text = None
    body = getattr(method, "Body", None)
    instructions = getattr(body, "Instructions", None) if body is not None else None
    instruction_count = None
    if instructions is not None:
        try:
            instruction_count = int(instructions.Count)
        except (TypeError, ValueError, AttributeError):
            try:
                instruction_count = len(instructions)
            except (TypeError, ValueError):
                instruction_count = None
    try:
        rva = int(getattr(method, "RVA", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        rva = 0
    return {
        "type": str(getattr(type_def, "FullName", "") or ""),
        "name": str(getattr(method, "Name", "") or ""),
        "signature": str(getattr(method, "FullName", "") or ""),
        "metadata_token": token_text,
        "rva": rva,
        "has_body": bool(getattr(method, "HasBody", body is not None)),
        "instruction_count": instruction_count,
    }


def status() -> str:
    checks = {
        "archive_tools": {
            "7z": _which("7z", "7z.exe"), "7zz": _which("7zz", "7zz.exe"),
            "unblob": _which("unblob", "unblob.exe"),
            "binwalk": _which("binwalk", "binwalk.exe"),
        },
        "jadx": {"jadx": _which("jadx", "jadx.bat", "jadx.exe")},
        "wasm_tools": {
            "wasm_objdump": _which("wasm-objdump", "wasm-objdump.exe"),
            "wasm_tools": _which("wasm-tools", "wasm-tools.exe"),
        },
        "tika": {"tika": _which("tika", "tika.exe"),
                 "tika_app_jar": _tika_app_jar(),
                 "java": _which("java", "java.exe")},
        "oletools": {"olevba": _which("olevba", "olevba.exe")},
        "sqlite": {"sqlite3": _which("sqlite3", "sqlite3.exe"), "python_sqlite": _py_module("sqlite3")},
        "detect_it_easy": {
            "diec": _which("diec", "diec.exe"),
            "die": _which("die", "die.exe"),
            "DetectItEasy": _which("DetectItEasy", "DetectItEasy.exe"),
        },
        "lief_pefile": {"lief": _py_module("lief"), "pefile": _py_module("pefile")},
        "binary_analysis_modules": {
            name: _py_module(name) for name in (
                "angr", "pyvex", "unicorn", "z3", "capstone", "keystone",
                "pythonnet", "clr_loader",
            )
        },
        "ilspycmd": {"ilspycmd": _analysis_tool("ilspycmd.exe", "ilspycmd"), "dotnet": _which("dotnet", "dotnet.exe")},
        "dnlib_asmresolver": {
            "pythonnet": _py_module("pythonnet"),
            "dotnet": _which("dotnet", "dotnet.exe"),
            "dnlib": _dotnet_library_status("dnlib.dll", "4.5.0"),
            "asmresolver": _dotnet_library_status("AsmResolver.DotNet.dll", "6.1.0"),
        },
        "de4dotex": {"de4dot": _which("de4dot", "de4dot.exe"), "de4dotex": _which("de4dotex", "de4dotex.exe", "de4dot-x64.exe")},
        "ghidra_headless": {
            "analyzeHeadless": _find_ghidra_headless(),
            "GHIDRA_INSTALL_DIR": os.environ.get("GHIDRA_INSTALL_DIR"),
        },
        "ghidra_decompile": {
            "analyzeHeadless": _find_ghidra_headless(),
            "GHIDRA_INSTALL_DIR": os.environ.get("GHIDRA_INSTALL_DIR"),
        },
        "angr_z3": {"angr": _py_module("angr"), "z3": _py_module("z3")},
        "floss_capa": {
            "floss": _analysis_tool("floss", "floss.exe"),
            "capa": _analysis_tool("capa", "capa.exe"),
        },
        "rizin": {"rizin": _which("rizin", "rizin.exe", "rz-bin", "rz-bin.exe")},
        "radare2": {"radare2": _which("radare2", "radare2.exe"), "r2": _which("r2", "r2.exe")},
        "retdec": {"retdec-decompiler": _which("retdec-decompiler", "retdec-decompiler.exe", "retdec-decompiler.py")},
        "ida": {"ida": _which("ida64", "ida64.exe", "idat64", "idat64.exe", "ida", "ida.exe")},
        "roslyn_treesitter": {"tree_sitter": _py_module("tree_sitter"), "tree_sitter_language_pack": _py_module("tree_sitter_language_pack"), "dotnet": _which("dotnet", "dotnet.exe")},
    }
    return _ok("status", tools=checks, notes=["Fehlende externe Tools werden pro Aktion gemeldet."])


def select_workflow(path: str) -> str:
    try:
        p = _resolve_file(path)
    except ReverseToolkitError as exc:
        return _err("select_workflow", str(exc), path=str(path or ""))

    with p.open("rb") as handle:
        head = handle.read(512)
    if not head.startswith(b"MZ"):
        return _non_pe_workflow(p, head)

    pe_parser = "pefile"
    try:
        import pefile  # type: ignore
        pe = pefile.PE(str(p), fast_load=True)
        machine = int(pe.FILE_HEADER.Machine)
        directories = pe.OPTIONAL_HEADER.DATA_DIRECTORY
        clr = directories[14] if len(directories) > 14 else None
        clr_rva = int(getattr(clr, "VirtualAddress", 0) or 0)
        clr_size = int(getattr(clr, "Size", 0) or 0)
        pe.close()
    except Exception as pefile_exc:
        try:
            import lief  # type: ignore
            binary = lief.PE.parse(str(p))
            if binary is None:
                raise ValueError("LIEF konnte kein PE-Image parsen.")
            machine = int(binary.header.machine)
            clr = binary.data_directory(lief.PE.DataDirectory.TYPES.CLR_RUNTIME_HEADER)
            clr_rva = int(getattr(clr, "rva", 0) or 0)
            clr_size = int(getattr(clr, "size", 0) or 0)
            pe_parser = "lief"
        except Exception as lief_exc:
            fallback_tools = {}
            try:
                fallback_tools = (json.loads(status()).get("tools") or {})
            except (TypeError, ValueError):
                pass
            ghidra = (fallback_tools.get("ghidra_decompile") or {}).get("analyzeHeadless")
            ghidra_available = bool(ghidra)
            return _ok(
                "select_workflow", path=str(p), size_bytes=p.stat().st_size,
                sha256=_sha256_file(p),
                file_type="pe_candidate_unparsed", family="native_executable",
                extension=p.suffix.casefold(), extension_mismatch=False,
                parser_errors={
                    "pefile": f"{type(pefile_exc).__name__}: {pefile_exc}",
                    "lief": f"{type(lief_exc).__name__}: {lief_exc}",
                }, baseline_steps=[], recommended_steps=[],
                fallback_steps=[
                    {"tool": "ghidra_decompile", "available": ghidra_available,
                     "purpose": "Ghidra-Import trotz unbestätigtem PE-Header versuchen; Importfehler getrennt dokumentieren."},
                    {"tool": "strings", "available": True,
                     "purpose": "Lesbare Inhalte als Hinweise extrahieren; Strings belegen keine Funktion."},
                ], unavailable_tools=[] if ghidra_available else ["ghidra_decompile"],
                limitations=[
                    "MZ-Signatur erkannt, aber weder pefile noch LIEF bestätigen eine gültige PE-Struktur.",
                    "Folgeanalysen können scheitern; Format und Architektur bleiben unbestätigt.",
                ], evidence=[_evidence("dos_magic_candidate", signature="MZ")],
                confidence=_confidence("low", "Nur MZ-Signatur; PE-Header konnte von zwei Parsern nicht validiert werden."),
            )

    architecture = {
        0x014C: "x86", 0x8664: "x64", 0x01C0: "ARM",
        0xAA64: "ARM64", 0x0200: "IA64",
    }.get(machine, f"unknown:0x{machine:04x}")
    file_type = "managed_pe" if clr_rva and clr_size else "native_pe"
    status_payload: dict[str, Any] = {}
    try:
        status_payload = json.loads(status())
    except (TypeError, ValueError):
        status_payload = {}
    tool_status = status_payload.get("tools") or {}
    status_keys = {
        "detect_it_easy": ("diec", "die", "DetectItEasy"),
        "lief_pefile": ("lief", "pefile"),
        "ilspycmd": ("ilspycmd",),
        "dnlib_asmresolver": ("dnlib", "asmresolver"),
        "de4dotex": ("de4dotex", "de4dot"),
        "de4dotex_detect": ("de4dotex", "de4dot"),
        "ghidra_decompile": ("analyzeHeadless",),
        "floss_capa": ("floss", "capa"),
    }

    def available(tool: str) -> bool:
        entry = tool_status.get(tool)
        if tool == "de4dotex_detect" and not isinstance(entry, dict):
            entry = tool_status.get("de4dotex")
        if not isinstance(entry, dict):
            return False
        for key in status_keys.get(tool, ()):
            value = entry.get(key)
            if isinstance(value, dict):
                if bool(value.get("available")):
                    return True
                if value.get("path"):
                    return True
            elif value:
                return True
        return False

    def step(tool: str, purpose: str, *, condition: str = "") -> dict[str, Any]:
        item = {"tool": tool, "available": available(tool), "purpose": purpose}
        if condition:
            item["condition"] = condition
        return item

    if file_type == "managed_pe":
        recommended = [
            step("dnlib_asmresolver", "Typen, Member und Assembly-Metadaten prüfen."),
            step("de4dotex_detect", "Unterstützten .NET-Obfuscator erkennen, ohne die Assembly zu deobfuskieren."),
            step(
                "de4dotex", "Nur bei erkanntem, unterstütztem Obfuscator in isolierter Analyseumgebung.",
                condition="supported_obfuscator_confirmed",
            ),
            step("ilspycmd", "Verwaltete Assembly in C#-Ansichten bzw. ein Projekt dekompilieren."),
        ]
        limitations = [
            "CLR-Verzeichnis erkannt; das beweist nicht, dass alle Module rein verwaltet sind.",
            "Decompilierter C#-Code ist eine Rekonstruktion und kein garantiert originaler Quelltext.",
            "Nicht unterstützte oder aktualisierte Obfuscatoren können de4dotEx scheitern lassen.",
        ]
    else:
        recommended = [
            step("ghidra_decompile", "Native Funktionen inventarisieren und Pseudocode erzeugen."),
            step("floss_capa", "Statische Strings und Verhaltensmerkmale für defensive Triage sammeln."),
        ]
        limitations = [
            "Kein gültiger CLR-Runtime-Header erkannt; ILSpy/dotPeek/dnSpy/de4dot sind dafür nicht die passenden Decompiler.",
            "Native Pseudocode-Ausgaben sind keine vollständige Wiederherstellung des Originalquelltexts.",
        ]

    baseline = [
        step("detect_it_easy", "Dateityp und bekannte Packer-/Compiler-Merkmale bestimmen."),
        step("lief_pefile", "PE-Header, Sections, Imports und Signaturverzeichnis prüfen."),
    ]
    return _ok(
        "select_workflow", path=str(p), size_bytes=p.stat().st_size,
        sha256=_sha256_file(p),
        file_type=file_type,
        family="managed_executable" if file_type == "managed_pe" else "native_executable",
        architecture=architecture,
        clr_directory={"present": bool(clr_rva and clr_size), "rva": hex(clr_rva), "size": clr_size},
        baseline_steps=baseline, recommended_steps=recommended,
        unavailable_tools=list(dict.fromkeys(
            item["tool"] for item in baseline + recommended if not item["available"]
        )), limitations=limitations,
        extension=p.suffix.casefold(),
        extension_mismatch=bool(p.suffix.casefold() not in {".exe", ".dll", ".sys"}),
        evidence=[_evidence(
            "pe_header", parser=pe_parser, machine=hex(machine),
            clr_rva=hex(clr_rva), clr_size=clr_size,
        )],
        confidence=_confidence("high", "Dateityp aus PE/COFF Machine und COM Descriptor Directory 14 geparst."),
    )


def detect_it_easy(path: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("diec", "diec.exe", "die", "die.exe", "DetectItEasy", "DetectItEasy.exe")
    if not exe:
        return _err("detect_it_easy", "Detect It Easy CLI nicht gefunden (diec/die).", path=str(p), install_hint="DIE CLI installieren und diec in PATH legen.")
    # diec supports -j for JSON in many builds; fall back to plain output.
    res = _run([exe, "-j", str(p)], timeout=timeout)
    if not res.get("ok"):
        res = _run([exe, str(p)], timeout=timeout)
    parsed = None
    try:
        parsed = json.loads(res.get("output") or "")
    except Exception:
        parsed = None
    return _ok(
        "detect_it_easy", success=bool(res.get("ok")),
        path=str(p), tool=exe, result=res, parsed=parsed,
        classification="observed",
        confidence=_confidence("high" if res.get("ok") else "low", "Direkte Toolausgabe von Detect It Easy." if res.get("ok") else "Toolaufruf fehlgeschlagen oder unvollständig."),
        evidence=[_evidence("tool_output", tool=exe, command=res.get("cmd"))],
    )


def lief_pefile(
    path: str,
    export_offset: int = 0,
    export_limit: int = 50,
    section_offset: int = 0,
    section_limit: int = 40,
    import_offset: int = 0,
    import_limit: int = 60,
    import_symbol_offset: int = 0,
    import_symbol_limit: int = 50,
    symbol_offset: int = 0,
    symbol_limit: int = 100,
    slice_index: int = 0,
) -> str:
    p = _resolve_file(path)
    export_offset = max(0, int(export_offset or 0))
    export_limit = max(1, min(int(export_limit or 50), 100))
    section_offset = max(0, int(section_offset or 0))
    section_limit = max(1, min(int(section_limit or 40), 100))
    import_offset = max(0, int(import_offset or 0))
    import_limit = max(1, min(int(import_limit or 60), 100))
    import_symbol_offset = max(0, int(import_symbol_offset or 0))
    import_symbol_limit = max(1, min(int(import_symbol_limit or 50), 100))
    symbol_offset = max(0, int(symbol_offset or 0))
    symbol_limit = max(1, min(int(symbol_limit or 100), 500))
    slice_index = max(0, int(slice_index or 0))
    data: dict[str, Any] = {"path": str(p), "size": p.stat().st_size}
    errors: dict[str, str] = {}
    try:
        with p.open("rb") as source:
            file_magic = source.read(4)
    except OSError:
        file_magic = b""
    fat_mach_o_magics = {
        b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
        b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
    }

    try:
        import pefile  # type: ignore
        pe = pefile.PE(str(p), fast_load=False)
        sec = pe.OPTIONAL_HEADER.DATA_DIRECTORY[4]
        export_directory = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
        export_symbols = list(getattr(export_directory, "symbols", []) or [])
        def export_text(value: Any) -> str | None:
            if value is None:
                return None
            return (value.decode(errors="replace") if isinstance(value, bytes)
                    else str(value))
        all_sections = list(pe.sections)
        all_imports = list(getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) or [])
        all_import_symbols = []
        for entry in all_imports:
            dll_name = entry.dll.decode(errors="replace") if isinstance(entry.dll, bytes) else str(entry.dll)
            for imported in entry.imports or []:
                imported_name = getattr(imported, "name", None)
                if isinstance(imported_name, bytes):
                    imported_name = imported_name.decode(errors="replace")
                all_import_symbols.append({
                    "dll": dll_name,
                    "name": imported_name,
                    "ordinal": getattr(imported, "ordinal", None),
                    "address": hex(int(imported.address)) if getattr(imported, "address", None) is not None else None,
                    "by_ordinal": bool(getattr(imported, "ordinal", None) and not imported_name),
                })
        section_page = all_sections[section_offset:section_offset + section_limit]
        import_page = all_imports[import_offset:import_offset + import_limit]
        import_symbol_page = all_import_symbols[
            import_symbol_offset:import_symbol_offset + import_symbol_limit
        ]
        data["pefile"] = {
            "machine": hex(pe.FILE_HEADER.Machine),
            "timestamp": int(pe.FILE_HEADER.TimeDateStamp),
            "entrypoint": hex(pe.OPTIONAL_HEADER.AddressOfEntryPoint),
            "image_base": hex(pe.OPTIONAL_HEADER.ImageBase),
            "subsystem": int(pe.OPTIONAL_HEADER.Subsystem),
            "signed_directory_present": bool(sec.VirtualAddress and sec.Size),
            "section_count": len(all_sections),
            "section_offset": section_offset,
            "sections_next_offset": min(section_offset + len(section_page), len(all_sections)),
            "sections_more": section_offset + len(section_page) < len(all_sections),
            "sections": [
                {
                    "name": s.Name.rstrip(b"\x00").decode(errors="replace"),
                    "virtual_size": int(s.Misc_VirtualSize),
                    "raw_size": int(s.SizeOfRawData),
                    "virtual_address": hex(int(s.VirtualAddress)),
                    "entropy": float(s.get_entropy()),
                }
                for s in section_page
            ],
            "import_library_count": len(all_imports),
            "import_offset": import_offset,
            "imports_next_offset": min(import_offset + len(import_page), len(all_imports)),
            "imports_more": import_offset + len(import_page) < len(all_imports),
            "imports": [
                {
                    "dll": e.dll.decode(errors="replace") if isinstance(e.dll, bytes) else str(e.dll),
                    "count": len(e.imports or []),
                }
                for e in import_page
            ],
            "import_symbol_count": len(all_import_symbols),
            "import_symbol_offset": import_symbol_offset,
            "import_symbols_next_offset": min(
                import_symbol_offset + len(import_symbol_page), len(all_import_symbols),
            ),
            "import_symbols_more": import_symbol_offset + len(import_symbol_page) < len(all_import_symbols),
            "import_symbols": import_symbol_page,
            "export_count": len(export_symbols),
            "export_offset": export_offset,
            "exports": [
                {
                    "name": export_text(symbol.name),
                    "ordinal": int(symbol.ordinal),
                    "address_rva": hex(int(symbol.address)),
                    "forwarder": export_text(getattr(symbol, "forwarder", None)),
                }
                for symbol in export_symbols[export_offset:export_offset + export_limit]
            ],
            "exports_next_offset": min(export_offset + export_limit, len(export_symbols)),
            "exports_more": export_offset + export_limit < len(export_symbols),
        }
        pe.close()
    except Exception as e:
        try:
            with p.open("rb") as source:
                pe_candidate = source.read(2) == b"MZ"
        except OSError:
            pe_candidate = True
        if pe_candidate:
            errors["pefile"] = f"{type(e).__name__}: {e}"

    try:
        import lief  # type: ignore
        parsed_fat = None
        if file_magic in fat_mach_o_magics:
            parsed_fat = lief.MachO.parse(str(p))
            all_slices = list(parsed_fat) if parsed_fat is not None else []
            if not all_slices:
                errors["lief"] = "LIEF konnte keine Mach-O-Slices aus dem Universal-Binary lesen."
                binary = None
            elif slice_index >= len(all_slices):
                return _err(
                    "lief_pefile",
                    f"slice_index {slice_index} liegt außerhalb der {len(all_slices)} Mach-O-Slices.",
                    path=str(p), slice_count=len(all_slices),
                )
            else:
                binary = all_slices[slice_index]
        else:
            all_slices = []
            binary = lief.parse(str(p))
        if binary is None:
            errors.setdefault("lief", "lief.parse lieferte None")
        else:
            lief_data: dict[str, Any] = {"format": str(binary.format).split(".")[-1]}

            def enum_label(value: Any) -> str:
                return str(getattr(value, "name", None) or value).rsplit(".", 1)[-1]

            if hasattr(binary, "header"):
                h = binary.header
                header_fields = (
                    "machine", "machine_type", "cpu_type", "signature", "numberof_sections",
                    "time_date_stamps", "file_type",
                )
                lief_data["header"] = {
                    key: str(getattr(h, key))
                    for key in header_fields if hasattr(h, key)
                }
                machine = getattr(
                    h, "machine_type", getattr(h, "cpu_type", getattr(h, "machine", None)),
                )
                if machine is not None:
                    lief_data["architecture"] = enum_label(machine)
                file_type = getattr(h, "file_type", None)
                if file_type is not None:
                    lief_data["file_type"] = enum_label(file_type)
            if all_slices:
                slice_summaries = []
                for index, slice_binary in enumerate(all_slices):
                    header = getattr(slice_binary, "header", None)
                    cpu = getattr(header, "cpu_type", None) if header is not None else None
                    kind = getattr(header, "file_type", None) if header is not None else None
                    has_entrypoint = bool(getattr(slice_binary, "has_entrypoint", False))
                    slice_summary: dict[str, Any] = {
                        "slice_index": index,
                        "architecture": enum_label(cpu) if cpu is not None else None,
                        "file_type": enum_label(kind) if kind is not None else None,
                        "section_count": len(list(getattr(slice_binary, "sections", []) or [])),
                        "symbol_count": len(list(getattr(slice_binary, "symbols", []) or [])),
                        "imported_function_count": len(list(getattr(slice_binary, "imported_functions", []) or [])),
                        "exported_function_count": len(list(getattr(slice_binary, "exported_functions", []) or [])),
                        "has_entrypoint": has_entrypoint,
                    }
                    if has_entrypoint:
                        entry_value = getattr(slice_binary, "entrypoint", None)
                        if isinstance(entry_value, int):
                            slice_summary["entrypoint"] = hex(entry_value)
                    slice_summaries.append(slice_summary)
                lief_data.update(
                    fat_binary=True, slice_count=len(all_slices),
                    slice_index=slice_index, slices=slice_summaries,
                )
            else:
                lief_data.update(fat_binary=False, slice_count=1, slice_index=0)
            has_entrypoint = bool(getattr(binary, "has_entrypoint", True))
            if has_entrypoint:
                entrypoint = getattr(binary, "entrypoint", None)
                if isinstance(entrypoint, int):
                    lief_data["entrypoint"] = hex(entrypoint)
            if hasattr(binary, "optional_header"):
                oh = binary.optional_header
                for k in ("addressof_entrypoint", "imagebase", "subsystem"):
                    if hasattr(oh, k):
                        lief_data.setdefault("optional_header", {})[k] = str(getattr(oh, k))
            if hasattr(binary, "sections"):
                all_lief_sections = list(binary.sections)

                def section_record(section: Any) -> dict[str, Any]:
                    flags = getattr(section, "flags", ())
                    if isinstance(flags, (str, bytes)):
                        parsed_flags = [str(flags)]
                    else:
                        try:
                            parsed_flags = sorted(str(flag) for flag in flags)
                        except TypeError:
                            parsed_flags = [str(flags)]
                    return {
                        "name": str(getattr(section, "name", "")),
                        "size": int(getattr(section, "size", 0)),
                        "entropy": float(getattr(section, "entropy", 0.0)),
                        "virtual_address": hex(int(getattr(section, "virtual_address", 0))),
                        "offset": int(getattr(section, "offset", 0)),
                        "flags": parsed_flags,
                    }

                lief_data["sections"] = [
                    section_record(s)
                    for s in all_lief_sections[section_offset:section_offset + section_limit]
                ]
                lief_data["section_count"] = len(all_lief_sections)
                lief_data["section_offset"] = section_offset
                lief_data["sections_next_offset"] = min(section_offset + len(lief_data["sections"]), len(all_lief_sections))
                lief_data["sections_more"] = section_offset + len(lief_data["sections"]) < len(all_lief_sections)
            if hasattr(binary, "imports"):
                all_lief_imports = list(binary.imports)
                lief_data["imports"] = [
                    str(getattr(i, "name", i))
                    for i in all_lief_imports[import_offset:import_offset + import_limit]
                ]
                lief_data["import_count"] = len(all_lief_imports)
                lief_data["import_offset"] = import_offset
                lief_data["imports_next_offset"] = min(import_offset + len(lief_data["imports"]), len(all_lief_imports))
                lief_data["imports_more"] = import_offset + len(lief_data["imports"]) < len(all_lief_imports)
            libraries = getattr(binary, "libraries", None)
            if libraries is not None:
                lief_data["libraries"] = sorted({str(item) for item in libraries})
            for field, offset, limit, collection_name, cursor_name in (
                ("imported_functions", import_symbol_offset, import_symbol_limit,
                 "imported_functions", "imported_functions_next_offset"),
                ("exported_functions", export_offset, export_limit,
                 "exported_functions", "exported_functions_next_offset"),
            ):
                raw_functions = getattr(binary, field, None)
                if raw_functions is None:
                    continue
                all_functions = list(raw_functions)
                page = all_functions[offset:offset + limit]

                def function_record(item: Any) -> dict[str, Any]:
                    name = getattr(item, "name", item)
                    address = getattr(item, "address", getattr(item, "value", None))
                    size = getattr(item, "size", None)
                    result = {"name": str(name)}
                    if isinstance(address, int):
                        result["address"] = hex(address)
                    if isinstance(size, int):
                        result["size"] = size
                    return result

                lief_data[f"{field[:-1]}_count"] = len(all_functions)
                lief_data[f"{field[:-1]}_offset"] = offset
                lief_data[collection_name] = [function_record(item) for item in page]
                lief_data[cursor_name] = min(offset + len(page), len(all_functions))
                lief_data[f"{field}_more"] = offset + len(page) < len(all_functions)
            if hasattr(binary, "symbols"):
                all_symbols = list(binary.symbols)
                symbol_page = all_symbols[symbol_offset:symbol_offset + symbol_limit]

                def symbol_record(item: Any) -> dict[str, Any]:
                    record: dict[str, Any] = {"name": str(getattr(item, "name", ""))}
                    value = getattr(item, "value", None)
                    size = getattr(item, "size", None)
                    if isinstance(value, int):
                        record["value"] = hex(value)
                    if isinstance(size, int):
                        record["size"] = size
                    for attribute in ("type", "binding", "visibility"):
                        value = getattr(item, attribute, None)
                        if value is not None:
                            record[attribute] = str(value)
                    for attribute in ("imported", "exported", "is_function"):
                        value = getattr(item, attribute, None)
                        if isinstance(value, bool):
                            record[attribute] = value
                    return record

                lief_data.update(
                    symbol_count=len(all_symbols), symbol_offset=symbol_offset,
                    symbols=[symbol_record(item) for item in symbol_page],
                    symbols_next_offset=min(symbol_offset + len(symbol_page), len(all_symbols)),
                    symbols_more=symbol_offset + len(symbol_page) < len(all_symbols),
                )
            data["lief"] = lief_data
    except Exception as e:
        errors["lief"] = f"{type(e).__name__}: {e}"

    if not data.get("pefile") and not data.get("lief"):
        return _err("lief_pefile", "Weder pefile noch LIEF konnten die Datei analysieren.", path=str(p), errors=errors)
    confidence = "high" if data.get("pefile") or data.get("lief") else "low"
    return _ok(
        "lief_pefile", errors=errors or None, **data,
        classification="observed",
        confidence=_confidence(confidence, "Native Datei-Strukturdaten aus pefile/LIEF geparst."),
        evidence=[_evidence("static_parse", parsers=[k for k in ("pefile", "lief") if k in data])],
    )


def ilspycmd(
    path: str, output_dir: str | None = None, timeout: int = DEFAULT_TIMEOUT,
    offset: int = 0, limit: int = 200, member: str | None = None,
) -> str:
    p = _resolve_file(path)
    exe = _analysis_tool("ilspycmd.exe", "ilspycmd")
    if not exe:
        return _err("ilspycmd", "ilspycmd nicht gefunden.", path=str(p), install_hint="dotnet tool install -g ilspycmd")
    import tempfile
    out = Path(output_dir).expanduser().resolve() if output_dir else Path(tempfile.mkdtemp(prefix="infliction-ilspy-"))
    out.mkdir(parents=True, exist_ok=True)
    if member is not None:
        token = str(member).strip()
        if not re.fullmatch(r"0[xX][0-9a-fA-F]{1,8}", token):
            return _err(
                "ilspycmd",
                "member muss ein dnlib-Metadaten-Token (metadata token) wie 0x06000001 sein.",
                path=str(p), member=token,
            )
        token_dir = out / "members" / token[2:].upper()
        token_dir.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix="run-", dir=str(token_dir)))
        cmd = [exe, "-m", token, "-o", str(stage_dir), str(p)]
        res = _run(cmd, timeout=timeout)
        generated = sorted(candidate for candidate in stage_dir.rglob("*") if candidate.is_file())
        member_files: list[str] = []
        if res.get("ok"):
            for index, generated_file in enumerate(generated):
                suffix = generated_file.suffix or ".cs"
                filename = f"member-0x{token[2:].upper()}{suffix}"
                if index:
                    filename = f"member-0x{token[2:].upper()}-{index}{suffix}"
                destination = token_dir / filename
                os.replace(generated_file, destination)
                member_files.append(str(destination))
        shutil.rmtree(stage_dir, ignore_errors=True)
        member_file = member_files[0] if member_files else None
        member_size = Path(member_file).stat().st_size if member_file else 0
        return _ok(
            "ilspycmd", success=bool(res.get("ok") and member_file), path=str(p),
            tool=exe, output_dir=str(out), member_token=token,
            member_file=member_file, member_files=member_files,
            member_size_bytes=member_size,
            member_sha256=_sha256_file(Path(member_file)) if member_file else None,
            decompilation_status="completed" if member_file and res.get("ok") else "failed",
            result=res,
            evidence=[_evidence(
                "managed_member_decompile", metadata_token=token,
                output_file=member_file, source_sha256=_sha256_file(p),
            )] if member_file else [],
        )
    cmd = [exe, "-p", "-o", str(out), str(p)]
    res = _run(cmd, timeout=timeout)
    inventory: list[dict[str, Any]] = []
    if out.exists():
        for f in sorted(out.rglob("*")):
            if (f.is_file() and f.name != "ilspy-index.json"
                    and "members" not in f.relative_to(out).parts):
                try:
                    inventory.append({
                        "path": f.relative_to(out).as_posix(),
                        "size_bytes": f.stat().st_size,
                    })
                except OSError:
                    continue
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 1000))
    page = inventory[offset:offset + limit]
    next_offset = offset + len(page)
    index = {
        "schema": "infliction.ilspy-index.v1",
        "input": str(p),
        "input_sha256": _sha256_file(p),
        "output_dir": str(out),
        "files_total": len(inventory),
        "files": inventory,
    }
    index_path = out / "ilspy-index.json"
    try:
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        return _err(
            "ilspycmd", "ILSpy-Ergebnisindex konnte nicht geschrieben werden.",
            path=str(p), output_dir=str(out), error=f"{type(exc).__name__}: {exc}",
            result=res,
        )
    return _ok(
        "ilspycmd", success=bool(res.get("ok")), path=str(p), tool=exe,
        output_dir=str(out), files=page, files_total=len(inventory),
        files_offset=offset, files_next_offset=next_offset,
        files_more=next_offset < len(inventory), files_manifest=str(index_path),
        decompilation_status="completed" if res.get("ok") else "partial_or_failed",
        result=res,
    )


def dnlib_asmresolver(
    path: str, output_dir: str | None = None, offset: int = 0, limit: int = 200,
) -> str:
    try:
        p = _resolve_file(path)
    except ReverseToolkitError as exc:
        return _err("dnlib_asmresolver", str(exc), path=str(path or ""))

    result: dict[str, Any] = {"path": str(p)}
    errors: dict[str, str] = {}
    try:
        bridge = _load_dotnet_bridge()
    except Exception as exc:
        return _err(
            "dnlib_asmresolver",
            "Lokale .NET-Analyse konnte nicht initialisiert werden.",
            path=str(p), error=f"{type(exc).__name__}: {exc}",
            status=json.loads(status()).get("tools", {}).get("dnlib_asmresolver", {}),
            install_hint=".NET 8 Runtime und requirements-reverse-analysis.txt installieren.",
        )

    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 1000))
    import tempfile
    out = Path(output_dir).expanduser().resolve() if output_dir else Path(tempfile.mkdtemp(prefix="infliction-dnlib-"))
    out.mkdir(parents=True, exist_ok=True)
    method_manifest = out / "managed-methods.json"
    method_page: list[dict[str, Any]] = []
    method_total = 0
    methods_with_body = 0
    module_name = ""
    module_kind = ""
    type_count = 0
    type_sample: list[str] = []
    types_truncated = False
    try:
        module = bridge["ModuleDefMD"].Load(str(p))
        try:
            module_name = str(module.Name)
            module_kind = str(module.Kind)
            type_count, type_sample, types_truncated = _managed_types(module.Types)
            method_error: str | None = None
            try:
                managed_types = module.GetTypes()
            except Exception:
                managed_types = module.Types
            with method_manifest.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write('{"schema":"infliction.managed-methods.v1","input":')
                json.dump(str(p), handle, ensure_ascii=False)
                handle.write(',"input_sha256":')
                json.dump(_sha256_file(p), handle)
                handle.write(',"methods":[')
                try:
                    for type_def in managed_types:
                        for method in type_def.Methods:
                            record = _managed_method_record(type_def, method)
                            if record["has_body"]:
                                methods_with_body += 1
                            if offset <= method_total < offset + limit:
                                method_page.append(record)
                            if method_total:
                                handle.write(',')
                            json.dump(record, handle, ensure_ascii=False, separators=(",", ":"))
                            method_total += 1
                except Exception as exc:
                    method_error = f"{type(exc).__name__}: {exc}"
                handle.write('],"methods_total":')
                handle.write(str(method_total))
                handle.write(',"methods_with_body":')
                handle.write(str(methods_with_body))
                handle.write(',"methods_without_body":')
                handle.write(str(method_total - methods_with_body))
                handle.write(',"complete":')
                handle.write("false" if method_error else "true")
                if method_error:
                    handle.write(',"error":')
                    json.dump(method_error, handle, ensure_ascii=False)
                handle.write("}")
            result["dnlib"] = {
                "module": module_name,
                "kind": module_kind,
                "types_count": type_count,
                "types_sample": type_sample,
                "types_truncated": types_truncated,
                "resources_count": len(list(module.Resources)),
                "methods_total": method_total,
                "methods_with_body": methods_with_body,
                "methods_without_body": method_total - methods_with_body,
                "methods_complete": not method_error,
            }
            if method_error:
                errors["dnlib_methods"] = method_error
        finally:
            dispose = getattr(module, "Dispose", None)
            if callable(dispose):
                dispose()
    except Exception as exc:
        errors["dnlib"] = f"{type(exc).__name__}: {exc}"

    try:
        module = bridge["ModuleDefinition"].FromFile(str(p))
        try:
            roots = module.TopLevelTypes
            type_count, type_sample, truncated = _managed_types(roots)
            result["asmresolver"] = {
                "name": str(module.Name),
                "types_count": type_count,
                "types_sample": type_sample,
                "types_truncated": truncated,
            }
        finally:
            dispose = getattr(module, "Dispose", None)
            if callable(dispose):
                dispose()
    except Exception as exc:
        errors["asmresolver"] = f"{type(exc).__name__}: {exc}"

    parsed = [name for name in ("dnlib", "asmresolver") if name in result]
    if not parsed:
        return _err(
            "dnlib_asmresolver", "dnlib und AsmResolver konnten die Datei nicht laden.",
            path=str(p), errors=errors,
            hint="Diese Aktion analysiert verwaltete .NET-Assemblies; native PE-Dateien brauchen einen nativen Decompiler.",
        )
    return _ok(
        "dnlib_asmresolver", success=not errors, path=str(p),
        parsers=parsed, partial=bool(errors), errors=errors or None,
        output_dir=str(out), methods_manifest=str(method_manifest),
        methods=method_page, methods_total=method_total,
        methods_offset=offset, methods_next_offset=offset + len(method_page),
        methods_more=offset + len(method_page) < method_total,
        classification="observed",
        confidence=_confidence("high", "Parser meldeten Modulmetadaten und Typen direkt aus der Assembly."),
        evidence=[_evidence("managed_assembly_parse", parser=name, path=str(p)) for name in parsed],
        **{key: value for key, value in result.items() if key != "path"},
    )


def de4dotex(path: str, output: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("de4dotex", "de4dotex.exe", "de4dot-x64.exe", "de4dot", "de4dot.exe")
    if not exe:
        return _err("de4dotex", "de4dotEx/de4dot nicht gefunden.", path=str(p))
    cmd = [exe, str(p)]
    if output:
        out = Path(output).expanduser().resolve()
        cmd += ["-o", str(out)]
        res = _run(cmd, timeout=timeout)
        return _ok(
            "de4dotex", success=bool(res.get("ok")), path=str(p),
            tool=exe, output=str(out), result=res,
        )
    res = _run(cmd, timeout=timeout)
    if not res.get("ok"):
        res = _run([exe, "-d", str(p)], timeout=timeout)
    return _ok("de4dotex", success=bool(res.get("ok")), path=str(p), tool=exe, result=res)


def de4dotex_detect(path: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("de4dotex", "de4dotex.exe", "de4dot-x64.exe", "de4dot", "de4dot.exe")
    if not exe:
        return _err("de4dotex_detect", "de4dotEx/de4dot nicht gefunden.", path=str(p))
    result = _run([exe, "-d", str(p)], timeout=timeout)
    return _ok(
        "de4dotex_detect", success=bool(result.get("ok")), path=str(p),
        tool=exe, detection_only=True, result=result,
        evidence=[_evidence("deobfuscator_detection", tool=exe, command=result.get("cmd"))],
    )


def ghidra_headless(path: str, script: str | None = None, project_dir: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    headless = _which("analyzeHeadless", "analyzeHeadless.bat")
    ghidra_dir = os.environ.get("GHIDRA_INSTALL_DIR")
    if not headless and ghidra_dir:
        candidate = Path(ghidra_dir) / "support" / ("analyzeHeadless.bat" if os.name == "nt" else "analyzeHeadless")
        if candidate.exists():
            headless = str(candidate)
    if not headless:
        return _err("ghidra_headless", "analyzeHeadless nicht gefunden.", path=str(p), install_hint="Ghidra installieren und analyzeHeadless/ GHIDRA_INSTALL_DIR setzen.")
    import tempfile
    proj = Path(project_dir).expanduser().resolve() if project_dir else Path(tempfile.mkdtemp(prefix="infliction-ghidra-"))
    proj.mkdir(parents=True, exist_ok=True)
    cmd = [headless, str(proj), "InflictionAnalysis", "-import", str(p), "-overwrite"]
    if script:
        sp = Path(script).expanduser().resolve()
        if sp.is_file():
            cmd += ["-scriptPath", str(sp.parent), "-postScript", sp.name]
    res = _run(cmd, timeout=timeout)
    return _ok(
        "ghidra_headless", success=bool(res.get("ok")), path=str(p),
        tool=headless, project_dir=str(proj), result=res,
    )


def angr_z3(path: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    errors: dict[str, str] = {}
    result: dict[str, Any] = {"path": str(p)}
    try:
        import angr  # type: ignore
        proj = angr.Project(str(p), auto_load_libs=False)
        result["angr"] = {
            "arch": str(proj.arch),
            "entry": hex(int(proj.entry)),
            "filename": str(proj.filename),
            "loader_main_object": str(getattr(proj.loader, "main_object", "")),
        }
        try:
            cfg = proj.analyses.CFGFast()
            result["angr"]["cfg_nodes"] = len(list(cfg.graph.nodes()))
        except Exception as e:
            result["angr"]["cfg_error"] = f"{type(e).__name__}: {e}"
    except Exception as e:
        errors["angr"] = f"{type(e).__name__}: {e}"
    try:
        import z3  # type: ignore
        x = z3.BitVec("x", 32)
        s = z3.Solver()
        s.add(x > 0, x < 10)
        sat = str(s.check())
        model = str(s.model()) if sat == "sat" else None
        result["z3"] = {"available": True, "smoke_check": sat, "model": model, "version": getattr(z3, "get_version_string", lambda: None)()}
    except Exception as e:
        errors["z3"] = f"{type(e).__name__}: {e}"
    if "angr" not in result and "z3" not in result:
        return _err("angr_z3", "angr/z3 nicht verfügbar.", path=str(p), errors=errors)
    return _ok(
        "angr_z3", success="cfg_nodes" in result.get("angr", {}),
        errors=errors or None, **result,
        classification="derived",
        confidence=_confidence("medium" if result.get("angr") else "low", "angr/z3 liefern abgeleitete Analyse/Constraints; Ergebnisse sind kontextabhängig."),
        evidence=[_evidence("symbolic_or_cfg", angr=bool(result.get("angr")), z3=bool(result.get("z3")))],
    )


def floss_capa(path: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    result: dict[str, Any] = {"path": str(p)}
    errors: dict[str, str] = {}
    floss = _analysis_tool("floss", "floss.exe")
    if floss:
        result["floss"] = _run([floss, "-j", str(p)], timeout=timeout)
        if not result["floss"].get("ok"):
            result["floss_text"] = _run([floss, str(p)], timeout=min(timeout, 120))
    else:
        errors["floss"] = "floss nicht gefunden"
    capa = _analysis_tool("capa", "capa.exe")
    if capa:
        result["capa"] = _run([capa, "-j", str(p)], timeout=timeout)
        if not result["capa"].get("ok"):
            result["capa_text"] = _run([capa, str(p)], timeout=min(timeout, 120))
    else:
        errors["capa"] = "capa nicht gefunden"
    if "floss" not in result and "capa" not in result:
        return _err("floss_capa", "FLOSS/capa nicht gefunden.", path=str(p), errors=errors)
    runs = [result[key] for key in ("floss", "capa") if key in result]
    return _ok(
        "floss_capa", success=any(bool(run.get("ok")) for run in runs),
        errors=errors or None, **result,
    )


def extract_strings(
    path: str, pattern: str = "", limit: int = 100, offset: int = 0,
) -> str:
    p = _resolve_file(path)
    size = p.stat().st_size
    if size > MAX_STRING_FILE_BYTES:
        return _err(
            "strings", f"Datei überschreitet das String-Scan-Limit von "
            f"{MAX_STRING_FILE_BYTES // (1024 * 1024)} MiB.",
            path=str(p), size=size,
        )
    needle = str(pattern or "").casefold().strip()
    start = max(0, int(offset or 0))
    count = max(1, min(int(limit or 100), MAX_EXTRACTED_STRINGS))
    if start >= MAX_UNIQUE_STRING_SCAN:
        return _err(
            "strings", "Offset liegt außerhalb des begrenzten Scanfensters.",
            path=str(p), offset=start, max_offset=MAX_UNIQUE_STRING_SCAN - 1,
        )
    values: list[dict[str, str]] = []
    seen: set[str] = set()
    total = 0
    truncated = False
    end = start + count
    with p.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        ascii_matches = (
            (match.start(), "ASCII", match.end())
            for match in re.finditer(rb"[\x20-\x7e]{4,}", data)
        )
        utf16_matches = (
            (match.start(), "UTF-16LE", match.end())
            for match in re.finditer(rb"(?:[\x20-\x7e]\x00){4,}", data)
        )
        merged = heapq.merge(
            ascii_matches, utf16_matches,
            key=lambda item: (item[0], item[1]),
        )
        try:
            for match_start, encoding, match_end in merged:
                byte_limit = (
                    MAX_EXTRACTED_STRING_LENGTH * 2
                    if encoding == "UTF-16LE" else MAX_EXTRACTED_STRING_LENGTH
                )
                raw = data[match_start:min(match_end, match_start + byte_limit)]
                value = (
                    raw.decode("utf-16le", errors="replace")
                    if encoding == "UTF-16LE" else raw.decode("ascii", errors="replace")
                )
                value = " ".join(value.split())[:MAX_EXTRACTED_STRING_LENGTH]
                if not value or (needle and needle not in value.casefold()) or value in seen:
                    continue
                if total >= MAX_UNIQUE_STRING_SCAN:
                    truncated = True
                    break
                seen.add(value)
                if start <= total < end:
                    values.append({"value": value, "encoding": encoding})
                total += 1
        finally:
            merged.close()
            ascii_matches.close()
            utf16_matches.close()
    items = values
    next_offset = start + len(items)
    more = next_offset < total or (truncated and next_offset < MAX_UNIQUE_STRING_SCAN)
    return _ok(
        "strings", path=str(p), pattern=pattern, total=total, offset=start,
        limit=count, strings=items, next_offset=next_offset, more=more,
        truncated=truncated, max_unique_scan=MAX_UNIQUE_STRING_SCAN,
        classification="observed",
        confidence=_confidence("high", "Druckbare ASCII- und UTF-16LE-Sequenzen direkt aus dem gemappten Dateiinhalt gelesen."),
        evidence=[_evidence("static_string_scan", bytes_scanned=size, matches=total, truncated=truncated)],
    )


def _find_ghidra_install() -> Path | None:
    ghidra_dir = os.environ.get("GHIDRA_INSTALL_DIR")
    if ghidra_dir:
        p = Path(ghidra_dir).expanduser()
        if p.exists():
            return p
    headless = _which("analyzeHeadless", "analyzeHeadless.bat")
    if headless:
        p = Path(headless).resolve()
        # .../support/analyzeHeadless.bat -> install dir
        if p.parent.name.lower() == "support":
            return p.parent.parent
    for root in _ghidra_search_roots():
        try:
            candidates = [root] if root.name.casefold().startswith("ghidra") else []
            candidates.extend(path for path in root.iterdir() if path.is_dir() and path.name.casefold().startswith("ghidra"))
        except OSError:
            continue
        for candidate in candidates:
            for launcher in ("analyzeHeadless.bat", "analyzeHeadless"):
                if (candidate / "support" / launcher).is_file():
                    return candidate
    return None


def _ghidra_search_roots() -> list[Path]:
    home = Path.home()
    roots = [home, home / "Downloads"]
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(key)
        if value:
            roots.append(Path(value))
    if os.name == "nt":
        roots.extend(Path(f"{letter}:\\") for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    else:
        roots.append(Path.cwd())
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            key = str(root.resolve()).casefold()
        except OSError:
            continue
        if key not in seen and root.is_dir():
            seen.add(key)
            unique.append(root)
    return unique


def _find_ghidra_headless() -> str | None:
    headless = _which("analyzeHeadless", "analyzeHeadless.bat")
    install = _find_ghidra_install()
    if not headless and install:
        candidate = install / "support" / ("analyzeHeadless.bat" if os.name == "nt" else "analyzeHeadless")
        if candidate.exists():
            headless = str(candidate)
    return headless


def _find_ghidra_pyghidra() -> str | None:
    install = _find_ghidra_install()
    if not install:
        return None
    candidate = install / "support" / ("pyghidraRun.bat" if os.name == "nt" else "pyghidraRun")
    return str(candidate) if candidate.exists() else None


def _pe_export_rva(path: str, function: str | None) -> int | None:
    target = str(function or "").strip().casefold()
    if not target:
        return None
    try:
        import pefile  # type: ignore
        pe = pefile.PE(str(path), fast_load=False)
    except Exception:
        return None
    try:
        export_directory = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
        for symbol in getattr(export_directory, "symbols", []) or []:
            name = symbol.name
            if isinstance(name, bytes):
                name = name.decode(errors="replace")
            if str(name or "").casefold() == target and not getattr(symbol, "forwarder", None):
                return int(symbol.address)
    except Exception:
        return None
    finally:
        try:
            pe.close()
        except Exception:
            pass
    return None


def ghidra_decompile(path: str, function: str | None = None, project_dir: str | None = None, timeout: int = 1800, limit: int = 5000, offset: int = 0) -> str:
    """Exportiert C-ähnlichen Decompiler-Output via Ghidra headless + postScript."""
    p = _resolve_file(path)
    headless = _find_ghidra_headless()
    if not headless:
        return _err("ghidra_decompile", "analyzeHeadless nicht gefunden.", path=str(p), install_hint="Ghidra installieren und analyzeHeadless/ GHIDRA_INSTALL_DIR setzen.")
    import tempfile
    target_sha256 = _sha256_file(p)
    if project_dir:
        requested_proj = Path(project_dir).expanduser().resolve()
        proj = requested_proj
        while any(part.startswith(".") for part in proj.parts[1:]):
            proj = proj.parent
        if proj != requested_proj:
            proj = proj / "InflictionAnalysis" / "Ghidra" / f"{requested_proj.name}-{target_sha256[:16]}"
    else:
        proj = Path(tempfile.mkdtemp(prefix="infliction-ghidra-dec-"))
    proj.mkdir(parents=True, exist_ok=True)
    out_dir = proj / "decompiled"
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = proj / "InflictionDecompile.java"
    func = (function or "").replace("\\", "\\\\").replace('"', '\\"')
    target_rva = _pe_export_rva(str(p), function)
    target_rva_literal = f"{target_rva}L" if target_rva is not None else "-1L"
    limit = max(1, min(int(limit or 200), 5000))
    offset = max(0, int(offset or 0))
    page_journal = out_dir / f"page-{target_sha256[:16]}-{offset}.jsonl"
    out_js = str(page_journal).replace("\\", "\\\\")
    project_name = f"InflictionDecompile_{target_sha256[:16]}"
    script_path.write_text(r'''// @category Infliction
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.decompiler.parallel.ChunkingParallelDecompiler;
import ghidra.app.decompiler.parallel.DecompileConfigurer;
import ghidra.app.decompiler.parallel.DecompilerCallback;
import ghidra.app.decompiler.parallel.ParallelDecompiler;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.address.Address;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.model.symbol.SourceType;
import ghidra.util.task.TaskMonitor;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.nio.charset.StandardCharsets;

public class InflictionDecompile extends GhidraScript {
    private static String esc(String s) {
        if (s == null) return "";
        StringBuilder sb = new StringBuilder(s.length()+16);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '\\': sb.append("\\\\"); break;
                case '"': sb.append("\\\""); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 32) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.toString();
    }

    private String jsonRecord(Function fn, String status, String error, String decomp) {
        Function thunkTarget = fn.isThunk() ? fn.getThunkedFunction(true) : null;
        String thunkTargetName = thunkTarget == null ? "" : thunkTarget.getName();
        return "{\"name\":\"" + esc(fn.getName())
            + "\",\"entry\":\"" + esc(fn.getEntryPoint().toString())
            + "\",\"sig\":\"" + esc(fn.getSignature(true).getPrototypeString())
            + "\",\"is_thunk\":" + Boolean.toString(fn.isThunk())
            + ",\"thunk_target\":\"" + esc(thunkTargetName)
            + "\",\"decompile_status\":\"" + status
            + "\",\"decompile_error\":\"" + esc(error)
            + "\",\"decompiled\":\"" + esc(decomp) + "\"}";
    }

    private boolean flushBatch(ChunkingParallelDecompiler<String> parallel,
            List<Function> batch, Map<String, Integer> batchIndexes,
            TreeMap<Integer, String> directRecords, OutputStreamWriter fw,
            int batchStart, int batchEnd) throws Exception {
        TreeMap<Integer, String> ordered = new TreeMap<Integer, String>();
        ordered.putAll(directRecords);
        if (!batch.isEmpty()) {
            List<String> results = parallel.decompileFunctions(batch);
            for (String result : results) {
                if (result == null) continue;
                int separator = result.indexOf('\t');
                if (separator <= 0) continue;
                try {
                    ordered.put(Integer.parseInt(result.substring(0, separator)),
                        result.substring(separator + 1));
                } catch (NumberFormatException ignored) {
                }
            }
        }
        for (int index = batchStart; index <= batchEnd; index++) {
            String line = ordered.get(index);
            if (line == null) return false;
            fw.write(line);
            fw.write("\n");
            fw.flush();
        }
        batch.clear();
        batchIndexes.clear();
        directRecords.clear();
        return true;
    }

    private String decompileSerialRecord(Function fn, DecompInterface decompiler) {
        String body = "";
        String status = "failed";
        String error = "";
        try {
            DecompileResults results = decompiler.decompileFunction(fn, 60, monitor);
            if (results != null && results.decompileCompleted()
                    && results.getDecompiledFunction() != null) {
                body = results.getDecompiledFunction().getC();
                if (body.length() > 0) status = "decompiled";
                else {
                    status = "empty";
                    error = "Ghidra completed without pseudocode.";
                }
            } else {
                error = results == null ? "No decompile result." : results.getErrorMessage();
            }
        } catch (Exception ex) {
            error = ex.getClass().getSimpleName() + ": " + ex.getMessage();
        }
        return jsonRecord(fn, status, error, body);
    }

    @Override
    public void run() throws Exception {
        String outPath = "__OUT__";
        String targetName = "__FUNC__";
        String target = targetName.toLowerCase();
        long targetRva = __TARGET_RVA__;
        int limit = __LIMIT__;
        int offset = __OFFSET__;
        if (targetName.length() > 0 && targetRva >= 0) {
            Address address = currentProgram.getImageBase().add(targetRva);
            MemoryBlock block = currentProgram.getMemory().getBlock(address);
            if (currentProgram.getMemory().contains(address) && block != null && block.isExecute()) {
                Function targetFunction = currentProgram.getFunctionManager().getFunctionAt(address);
                if (targetFunction == null) targetFunction = currentProgram.getFunctionManager().getFunctionContaining(address);
                try {
                    if (targetFunction != null) {
                        targetFunction.setName(targetName, SourceType.USER_DEFINED);
                    } else {
                    disassemble(address);
                    createFunction(address, targetName);
                    }
                } catch (Exception ignored) {
                }
            }
        }
        if (targetName.length() > 0) {
            List<Symbol> targetSymbols = currentProgram.getSymbolTable().getGlobalSymbols(targetName);
            for (Symbol symbol : targetSymbols) {
                Address address = symbol.getAddress();
                if (!currentProgram.getMemory().contains(address)) continue;
                MemoryBlock block = currentProgram.getMemory().getBlock(address);
                if (block == null || !block.isExecute()) continue;
                Function targetFunction = currentProgram.getFunctionManager().getFunctionAt(address);
                if (targetFunction == null) targetFunction = currentProgram.getFunctionManager().getFunctionContaining(address);
                try {
                    if (targetFunction != null) {
                        targetFunction.setName(symbol.getName(), SourceType.USER_DEFINED);
                    } else {
                        disassemble(address);
                        createFunction(address, symbol.getName());
                    }
                } catch (Exception ignored) {
                }
            }
        }
        int totalFunctions = 0;
        int decompilableFunctions = 0;
        long estimatedBodyBytes = 0L;
        FunctionIterator countIt = currentProgram.getFunctionManager().getFunctions(true);
        while (countIt.hasNext()) {
            Function fn = countIt.next();
            String name = fn.getName();
            if (target.length() > 0 && !name.toLowerCase().contains(target)) continue;
            totalFunctions++;
            if (!fn.isExternal()) {
                decompilableFunctions++;
                estimatedBodyBytes += fn.getBody().getNumAddresses();
            }
        }
        final boolean useParallel = decompilableFunctions >= 8 && estimatedBodyBytes >= 100000L;
        final Map<String, Integer> batchIndexes = new ConcurrentHashMap<String, Integer>();
        DecompilerCallback<String> callback = null;
        ChunkingParallelDecompiler<String> parallel = null;
        DecompInterface serialDecompiler = null;
        if (useParallel) {
            callback = new DecompilerCallback<String>(currentProgram, new DecompileConfigurer() {
            @Override
            public void configure(DecompInterface decompiler) {
                decompiler.toggleSyntaxTree(false);
                decompiler.openProgram(currentProgram);
            }
        }) {
            @Override
            public String process(DecompileResults results, TaskMonitor taskMonitor) {
                Function fn = results.getFunction();
                String entry = fn.getEntryPoint().toString();
                Integer index = batchIndexes.get(entry);
                if (index == null) return null;
                String body = "";
                String status = "failed";
                String error = "";
                if (results != null && results.decompileCompleted()
                        && results.getDecompiledFunction() != null) {
                    body = results.getDecompiledFunction().getC();
                    if (body.length() > 0) status = "decompiled";
                    else {
                        status = "empty";
                        error = "Ghidra completed without pseudocode.";
                    }
                } else {
                    error = results == null ? "No decompile result." : results.getErrorMessage();
                }
                return index + "\t" + jsonRecord(fn, status, error, body);
            }
            };
            callback.setTimeout(60);
            parallel = ParallelDecompiler.createChunkingParallelDecompiler(callback, monitor);
        } else {
            serialDecompiler = new DecompInterface();
            serialDecompiler.toggleSyntaxTree(false);
            serialDecompiler.openProgram(currentProgram);
        }
        FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
        File f = new File(outPath);
        File parent = f.getParentFile();
        if (parent != null) parent.mkdirs();
        try (OutputStreamWriter fw = new OutputStreamWriter(new FileOutputStream(f, false), StandardCharsets.UTF_8)) {
            fw.write("{\"kind\":\"meta\",\"total_functions\":" + totalFunctions
                + ",\"offset\":" + offset + ",\"limit\":" + limit
                + ",\"decompilation_mode\":\"" + (useParallel ? "parallel" : "serial")
                + "\",\"estimated_body_bytes\":" + estimatedBodyBytes
                + ",\"decompilable_functions\":" + decompilableFunctions + "}\n");
            fw.flush();
            int count = 0;
            int matched = 0;
            int batchStart = -1;
            int batchEnd = -1;
            int batchCount = 0;
            boolean batchComplete = true;
            List<Function> batch = new ArrayList<Function>();
            TreeMap<Integer, String> directRecords = new TreeMap<Integer, String>();
            while (it.hasNext()) {
                Function fn = it.next();
                String name = fn.getName();
                if (target.length() > 0 && !name.toLowerCase().contains(target)) continue;
                if (matched < offset) { matched++; continue; }
                if (count >= limit) break;
                int currentIndex = matched;
                matched++;
                count++;
                if (batchCount == 0) batchStart = currentIndex;
                batchEnd = currentIndex;
                batchCount++;
                if (fn.isExternal()) {
                    directRecords.put(currentIndex, jsonRecord(fn, "external",
                        "External function; implementation is outside the target binary.", ""));
                } else if (useParallel) {
                    batch.add(fn);
                    batchIndexes.put(fn.getEntryPoint().toString(), currentIndex);
                } else {
                    directRecords.put(currentIndex,
                        decompileSerialRecord(fn, serialDecompiler));
                }
                if (batchCount >= 64) {
                    batchComplete = flushBatch(parallel, batch, batchIndexes,
                        directRecords, fw, batchStart, batchEnd);
                    if (!batchComplete) break;
                    batchStart = -1;
                    batchEnd = -1;
                    batchCount = 0;
                }
            }
            if (batchComplete && batchCount > 0) {
                batchComplete = flushBatch(parallel, batch, batchIndexes,
                    directRecords, fw, batchStart, batchEnd);
            }
            if (!batchComplete) {
                System.err.println("Decompile batch incomplete; checkpoint ends at "
                    + (offset + count - batchCount) + ".");
            }
        } finally {
            if (parallel != null) parallel.dispose();
            if (callback != null) callback.dispose();
            if (serialDecompiler != null) serialDecompiler.dispose();
        }
    }
}
'''.replace("__OUT__", out_js).replace("__FUNC__", func).replace("__TARGET_RVA__", target_rva_literal).replace("__LIMIT__", str(limit)).replace("__OFFSET__", str(offset)), encoding="utf-8")
    cmd = [headless, str(proj), project_name, "-max-cpu", str(_ghidra_max_cpu())]
    project_file = proj / f"{project_name}.gpr"
    if project_file.is_file():
        cmd += ["-process", p.name, "-noanalysis"]
    else:
        cmd += ["-import", str(p)]
    cmd += ["-scriptPath", str(proj), "-postScript", script_path.name]
    page_journal.touch(exist_ok=True)
    res = _run(cmd, timeout=timeout)
    out_file = out_dir / "decompile.json"
    journal_meta: dict[str, Any] = {}
    page_functions: list[dict[str, Any]] = []
    journal_errors: list[str] = []
    if page_journal.exists():
        try:
            for line_number, line in enumerate(page_journal.read_text(
                    encoding="utf-8", errors="replace").splitlines(), start=1):
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    journal_errors.append(f"unvollstaendiger Journal-Datensatz in Zeile {line_number}")
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("kind") == "meta":
                    journal_meta = record
                elif record.get("name"):
                    page_functions.append(record)
        except OSError as exc:
            journal_errors.append(f"Journal nicht lesbar: {type(exc).__name__}: {exc}")

    previous: dict[str, Any] = {}
    if out_file.is_file():
        try:
            candidate = json.loads(out_file.read_text(encoding="utf-8"))
            if isinstance(candidate, dict) and candidate.get("target_sha256") == target_sha256:
                previous = candidate
        except (OSError, UnicodeError, json.JSONDecodeError):
            previous = {}
    merged: dict[str, dict[str, Any]] = {}
    for item in previous.get("functions", []) if isinstance(previous.get("functions"), list) else []:
        if isinstance(item, dict):
            key = str(item.get("entry") or item.get("name") or "").casefold()
            if key:
                merged[key] = item
    for item in page_functions:
        key = str(item.get("entry") or item.get("name") or "").casefold()
        if key:
            merged[key] = item

    targeted = bool(str(function or "").strip())
    journal_total = journal_meta.get("total_functions")
    previous_total = previous.get("total_functions")
    previous_scope = str(previous.get("inventory_scope") or "").casefold()
    previous_covered = previous.get("covered_functions")
    if not isinstance(previous_covered, int):
        previous_rows = previous.get("functions")
        previous_covered = len(previous_rows) if isinstance(previous_rows, list) else 0
    legacy_coverage_mismatch = (
        not previous_scope and isinstance(previous_total, int)
        and previous_covered > previous_total
    )
    if targeted:
        has_full_inventory = previous_scope == "all" or legacy_coverage_mismatch or (
            previous.get("coverage_complete") is True
            and isinstance(previous_total, int)
        )
        if has_full_inventory:
            known_totals = [value for value in (previous_total, journal_total) if isinstance(value, int)]
            if legacy_coverage_mismatch:
                known_totals.append(previous_covered)
            total_functions = max(known_totals, default=None)
        else:
            total_functions = journal_total
        inventory_scope = "all" if has_full_inventory else "targeted"
    else:
        total_functions = journal_total if isinstance(journal_total, int) else previous_total
        inventory_scope = "all" if isinstance(total_functions, int) else "unknown"
    functions = list(merged.values())
    fn_count = len(page_functions)
    success_count = sum(1 for item in functions if item.get("decompile_status") == "decompiled")
    external_count = sum(1 for item in functions if item.get("decompile_status") == "external")
    failed_count = sum(1 for item in functions if item.get("decompile_status") == "failed")
    empty_count = sum(1 for item in functions if item.get("decompile_status") == "empty")
    failed_function_names = [
        str(item.get("name") or "") for item in functions
        if item.get("decompile_status") in {"failed", "empty"} and item.get("name")
    ][:100]
    next_offset = offset + fn_count
    has_more = (
        not targeted and isinstance(total_functions, int)
        and next_offset < total_functions
    )
    coverage_complete = bool(
        inventory_scope == "all"
        and isinstance(total_functions, int)
        and len(functions) >= total_functions
        and success_count + external_count == total_functions
    )
    pages = [item for item in previous.get("pages", []) if isinstance(item, dict)]
    page_record = {
        "offset": offset,
        "limit": limit,
        "decompilation_mode": journal_meta.get("decompilation_mode"),
        "estimated_body_bytes": journal_meta.get("estimated_body_bytes"),
        "decompilable_functions": journal_meta.get("decompilable_functions"),
        "targeted": targeted,
        "returned_count": fn_count,
        "next_offset": next_offset,
        "has_more": has_more,
        "process_complete": bool(res.get("ok")),
    }
    pages = [item for item in pages if not (
        item.get("offset") == offset
        and bool(item.get("targeted")) == targeted
    )] + [page_record]
    canonical = {
        "target_path": str(p),
        "target_sha256": target_sha256,
        "total_functions": total_functions,
        "inventory_scope": inventory_scope,
        "functions": functions,
        "pages": sorted(pages, key=lambda item: int(item.get("offset") or 0)),
        "covered_functions": len(functions),
        "success_count": success_count,
        "external_count": external_count,
        "failed_count": failed_count,
        "empty_count": empty_count,
        "failed_functions": failed_function_names,
        "coverage_complete": coverage_complete,
    }
    tmp_out = out_file.with_suffix(".json.tmp")
    try:
        tmp_out.write_text(json.dumps(canonical, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_out, out_file)
    except OSError as exc:
        journal_errors.append(f"Coverage-Datei konnte nicht aktualisiert werden: {type(exc).__name__}: {exc}")

    manifest = [{
        "name": item.get("name", ""),
        "entry": item.get("entry", ""),
        "sig": item.get("sig", ""),
        "is_thunk": bool(item.get("is_thunk", False)),
        "thunk_target": item.get("thunk_target", ""),
        "decompiled_chars": len(item.get("decompiled") or ""),
        "decompile_status": item.get("decompile_status") or (
            "decompiled" if item.get("decompiled") else "unknown"
        ),
        "decompile_error": item.get("decompile_error", ""),
    } for item in page_functions if isinstance(item, dict)]
    metadata = {
        "count": fn_count,
        "total_functions": total_functions,
        "inventory_scope": inventory_scope,
        "targeted": targeted,
        "offset": offset,
        "limit": limit,
        "next_offset": next_offset,
        "has_more": has_more,
        "attempted_count": fn_count,
        "success_count": sum(1 for item in page_functions if item.get("decompile_status") == "decompiled"),
        "external_count": sum(1 for item in page_functions if item.get("decompile_status") == "external"),
        "failed_count": sum(1 for item in page_functions if item.get("decompile_status") == "failed"),
        "empty_count": sum(1 for item in page_functions if item.get("decompile_status") == "empty"),
        "covered_functions": len(functions),
        "failed_functions": failed_function_names,
        "coverage_complete": coverage_complete,
        "decompilation_mode": journal_meta.get("decompilation_mode"),
        "estimated_body_bytes": journal_meta.get("estimated_body_bytes"),
        "decompilable_functions": journal_meta.get("decompilable_functions"),
    }
    return _ok(
        "ghidra_decompile",
        success=bool(res.get("ok")) or bool(page_functions),
        path=str(p), target_sha256=target_sha256, tool=headless,
        project_dir=str(proj), output_file=str(out_file),
        page_journal=str(page_journal), process_complete=bool(res.get("ok")),
        partial_data_saved=bool(page_functions) and not bool(res.get("ok")),
        result=res, journal_errors=journal_errors or None,
        decompile={**metadata, "functions": manifest},
        coverage_complete=coverage_complete,
        coverage_status="complete" if coverage_complete else "partial",
        classification="reconstructed",
        confidence=_confidence("medium" if fn_count else "low", "Ghidra-Decompile ist rekonstruierter Pseudocode, kein Originalquelltext."),
        evidence=[_evidence("decompiler_output", tool="ghidra", functions=fn_count, output_file=str(out_file))],
        caveats=[
            "Pseudocode kann durch Optimierung, Inlining und fehlende Symbole vom Original abweichen.",
            "Namen/Typen/Structs sind ohne Symbole oft heuristisch.",
        ],
    )


def ghidra_read(project_dir: str, function: str | None = None, offset: int = 0, limit: int = 40, char_offset: int = 0, char_limit: int = 6000) -> str:
    project = Path(str(project_dir or "")).expanduser().resolve()
    artifact = project / "decompiled" / "decompile.json"
    if not artifact.is_file():
        return _err("ghidra_read", "Ghidra-Decompilergebnis nicht gefunden.", project_dir=str(project))
    try:
        if artifact.stat().st_size > 256_000_000:
            return _err("ghidra_read", "Decompilergebnis ueberschreitet 256 MB.", output_file=str(artifact))
        payload = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return _err("ghidra_read", f"Decompilergebnis kann nicht gelesen werden: {type(exc).__name__}: {exc}", output_file=str(artifact))
    functions = payload.get("functions") if isinstance(payload, dict) else None
    if not isinstance(functions, list):
        return _err("ghidra_read", "Decompilergebnis enthaelt kein Funktionsinventar.", output_file=str(artifact))
    try:
        inventory_total = max(0, int(payload.get("total_functions") or len(functions)))
    except (TypeError, ValueError):
        inventory_total = len(functions)
    coverage_complete = payload.get("coverage_complete") is True

    if function:
        needle = function.casefold()
        matches = [item for item in functions if isinstance(item, dict) and needle in str(item.get("name", "")).casefold()]
        exact = [item for item in matches if str(item.get("name", "")).casefold() == needle]
        if exact:
            matches = exact
        if not matches:
            return _err("ghidra_read", f"Keine Funktion passt zu '{function}'.", output_file=str(artifact))
        if len(matches) > 1:
            return _ok("ghidra_read", project_dir=str(project), output_file=str(artifact),
                       matches=[{"name": item.get("name"), "entry": item.get("entry")} for item in matches[:20]],
                       error="Funktionsname ist mehrdeutig; exakten Namen oder Adresse angeben.")
        item = matches[0]
        code = str(item.get("decompiled") or "")
        start = max(0, int(char_offset or 0))
        requested = max(1, min(int(char_limit or 6000), 6000))
        excerpt = code[start:start + requested]
        result = {
            "success": True,
            "action": "ghidra_read",
            "classification": "reconstructed",
            "confidence": _confidence("medium", "Ghidra-Pseudocode aus dem gespeicherten Decompilergebnis; kein Originalquelltext."),
            "output_file": str(artifact),
            "target_sha256": payload.get("target_sha256"),
            "inventory_total": inventory_total,
            "loaded_functions": len(functions),
            "uncovered_functions": max(0, inventory_total - len(functions)),
            "coverage_complete": coverage_complete,
            "name": item.get("name"),
            "entry": item.get("entry"),
            "sig": item.get("sig"),
            "is_thunk": bool(item.get("is_thunk", False)),
            "thunk_target": item.get("thunk_target", ""),
            "decompile_status": item.get("decompile_status") or (
                "decompiled" if code else "unknown"
            ),
            "decompile_error": item.get("decompile_error", ""),
            "char_offset": start,
            "total_chars": len(code),
            "next_char_offset": start + len(excerpt),
            "more": start + len(excerpt) < len(code),
            "decompiled": excerpt,
        }
        encoded = json.dumps(result, ensure_ascii=False)
        while len(encoded) > 8000 and len(excerpt) > 256:
            excerpt = excerpt[:len(excerpt) // 2]
            result["decompiled"] = excerpt
            result["next_char_offset"] = start + len(excerpt)
            result["more"] = start + len(excerpt) < len(code)
            encoded = json.dumps(result, ensure_ascii=False)
        return encoded

    start = max(0, int(offset or 0))
    page_size = max(1, min(int(limit or 40), 50))
    page = [{
        "name": item.get("name", ""),
        "entry": item.get("entry", ""),
        "sig": item.get("sig", ""),
        "is_thunk": bool(item.get("is_thunk", False)),
        "thunk_target": item.get("thunk_target", ""),
        "decompiled_chars": len(item.get("decompiled") or ""),
        "decompile_status": item.get("decompile_status") or (
            "decompiled" if item.get("decompiled") else "unknown"
        ),
        "decompile_error": item.get("decompile_error", ""),
    } for item in functions[start:start + page_size] if isinstance(item, dict)]
    result = {
        "success": True,
        "action": "ghidra_read",
        "output_file": str(artifact),
        "offset": start,
        "total_functions": inventory_total,
        "inventory_total": inventory_total,
        "loaded_functions": len(functions),
        "uncovered_functions": max(0, inventory_total - len(functions)),
        "coverage_complete": coverage_complete,
        "inventory_more": len(functions) < inventory_total,
        "next_offset": start + len(page),
        "more": start + len(page) < len(functions),
        "functions": page,
    }
    encoded = json.dumps(result, ensure_ascii=False)
    while len(encoded) > 8000 and len(page) > 1:
        page.pop()
        result["next_offset"] = start + len(page)
        result["more"] = start + len(page) < len(functions)
        result["functions"] = page
        encoded = json.dumps(result, ensure_ascii=False)
    return encoded


def _decompiler_function_reference(function: str) -> str:
    target = str(function or "").strip()
    address = re.fullmatch(r"(?:FUN_|fcn\.|sub_)(?:0x)?([0-9a-f]{6,16})", target, re.IGNORECASE)
    if address:
        return f"0x{address.group(1)}"
    if re.fullmatch(r"0x[0-9a-f]{6,16}", target, re.IGNORECASE):
        return target.lower()
    if re.fullmatch(r"[A-Za-z_$?][A-Za-z0-9_.$?@]*", target):
        return target
    raise ReverseToolkitError(
        "Funktionsreferenz muss ein Symbolname oder eine Codeadresse sein."
    )


def _decompiler_output_succeeded(result: dict[str, Any]) -> bool:
    output = str(result.get("output") or "").strip()
    if not result.get("ok") or not output or "{" not in output or "}" not in output:
        return False
    return not re.search(
        r"(?im)^\s*(?:error\b|failed\b|cannot find\b|no function\b|"
        r"decompiler (?:is )?not available\b)",
        output,
    )


def rizin_decompile(path: str, function: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("rizin", "rizin.exe")
    if not exe:
        return _err("rizin_decompile", "rizin nicht gefunden.", path=str(p))
    target = _decompiler_function_reference(function) if function else "main"
    cmd = [exe, "-A", "-q", "-c", f"aaa; pdg @ {target}", str(p)]
    res = _run(cmd, timeout=timeout)
    if not _decompiler_output_succeeded(res):
        if function:
            return _ok(
                "rizin_decompile", success=False, path=str(p), tool=exe,
                function=target, result=res,
                error="Die angeforderte Funktion lieferte keinen Rizin-Pseudocode; "
                      "es wurde kein Ersatzfunktionskoerper ausgegeben.",
            )
        cmd = [exe, "-A", "-q", "-c", "aaa; afl~[0:20]; pdg @ entry0", str(p)]
        res = _run(cmd, timeout=timeout)
    return _ok(
        "rizin_decompile", success=_decompiler_output_succeeded(res),
        path=str(p), tool=exe, function=target, result=res,
    )


def radare2_decompile(path: str, function: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("radare2", "radare2.exe", "r2", "r2.exe")
    if not exe:
        return _err("radare2_decompile", "radare2/r2 nicht gefunden.", path=str(p))
    target = _decompiler_function_reference(function) if function else "entry0"
    cmd = [exe, "-A", "-q", "-c", f"aaa; pdg @ {target}", str(p)]
    res = _run(cmd, timeout=timeout)
    if not _decompiler_output_succeeded(res):
        if function:
            return _ok(
                "radare2_decompile", success=False, path=str(p), tool=exe,
                function=target, result=res,
                error="Die angeforderte Funktion lieferte keinen radare2-Pseudocode; "
                      "es wurde kein Ersatzfunktionskoerper ausgegeben.",
            )
        cmd = [exe, "-A", "-q", "-c", "aaa; afl~[0:20]; pdg @ entry0", str(p)]
        res = _run(cmd, timeout=timeout)
    return _ok(
        "radare2_decompile", success=_decompiler_output_succeeded(res),
        path=str(p), tool=exe, function=target, result=res,
    )


def retdec_decompile(path: str, output: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("retdec-decompiler", "retdec-decompiler.exe", "retdec-decompiler.py")
    if not exe:
        return _err("retdec_decompile", "retdec-decompiler nicht gefunden.", path=str(p))
    if output:
        candidate = Path(output).expanduser().resolve()
    else:
        workspace = Path(os.environ.get("INFLICTION_WORKSPACE") or Path.cwd()).expanduser().resolve()
        candidate = (
            workspace / ".infliction" / "reverse-analysis" / "retdec"
            / f"{p.stem}-{_sha256_file(p)[:16]}-{uuid.uuid4().hex[:8]}.c"
        )
    candidate.parent.mkdir(parents=True, exist_ok=True)
    cmd = [exe, str(p), "-o", str(candidate)]
    res = _run(cmd, timeout=timeout)
    decompiled = ""
    if candidate.exists():
        try:
            source_text = candidate.read_text(encoding="utf-8", errors="replace")
            decompiled = source_text[:MAX_OUTPUT_CHARS]
        except Exception:
            source_text = ""
    else:
        source_text = ""
    artifact_ok = candidate.is_file() and bool(source_text.strip())
    return _ok(
        "retdec_decompile", success=bool(res.get("ok")) and artifact_ok, path=str(p),
        target_sha256=_sha256_file(p), tool=exe, output=str(candidate), result=res,
        decompiled=decompiled, decompiled_chars=len(source_text),
        decompiled_truncated=len(source_text) > MAX_OUTPUT_CHARS,
        error=(None if bool(res.get("ok")) and artifact_ok else
               "RetDec lieferte keinen lesbaren, nichtleeren Pseudocode-Ausgabebericht."),
    )


def ida_decompile(path: str, function: str | None = None, script: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    exe = _which("idat64", "idat64.exe", "ida64", "ida64.exe", "idat", "idat.exe", "ida", "ida.exe")
    if not exe:
        return _err("ida_decompile", "IDA/idat nicht gefunden.", path=str(p))
    import tempfile
    out_dir = Path(tempfile.mkdtemp(prefix="infliction-ida-"))
    out_file = out_dir / "decompile.c"
    if script:
        sp = Path(script).expanduser().resolve()
        cmd = [exe, "-A", f"-S{sp}", str(p)]
    else:
        # Best-effort: IDAPython script generated on-the-fly
        sp = out_dir / "infliction_ida_decompile.py"
        func = json.dumps(str(function or ""), ensure_ascii=False)
        sp.write_text(textwrap.dedent(f'''
            import idaapi, idautils, idc
            idaapi.auto_wait()
            out = r"{str(out_file).replace('\\\\','\\\\\\\\')}"
            target = {func}
            with open(out, "w", encoding="utf-8") as f:
                for ea in idautils.Functions():
                    name = idc.get_func_name(ea)
                    if target and target.lower() != name.lower():
                        continue
                    try:
                        c = idaapi.decompile(ea)
                        f.write(str(c) + "\\n\\n")
                    except Exception as e:
                        f.write(f"// {{name}} decompile failed: {{e}}\\n")
            idc.qexit(0)
        '''), encoding="utf-8")
        cmd = [exe, "-A", f"-S{sp}", str(p)]
    res = _run(cmd, timeout=timeout)
    decompiled = out_file.read_text(encoding="utf-8", errors="replace")[:MAX_OUTPUT_CHARS] if out_file.exists() else None
    return _ok(
        "ida_decompile", success=bool(res.get("ok")) and decompiled is not None,
        path=str(p), tool=exe, output_file=str(out_file), result=res,
        decompiled=decompiled,
    )


def roslyn_treesitter(path: str, source: str | None = None, language: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    p = _resolve_file(path)
    result: dict[str, Any] = {"path": str(p)}
    errors: dict[str, str] = {}

    # Tree-sitter parse
    try:
        from tree_sitter_language_pack import get_parser  # type: ignore
        ext = p.suffix.lower().lstrip(".")
        lang = (language or {
            "py": "python", "js": "javascript", "ts": "typescript", "tsx": "tsx", "jsx": "javascript",
            "cs": "csharp", "c": "c", "cpp": "cpp", "h": "c", "hpp": "cpp", "rs": "rust", "go": "go",
            "java": "java", "json": "json", "html": "html", "css": "css",
        }.get(ext, ext or "python")).strip()
        parser = get_parser(lang)
        code = p.read_bytes()[:2_000_000]
        tree = parser.parse(code)
        root = tree.root_node
        def walk(node, depth=0, out=None):
            out = out if out is not None else []
            if depth <= 2:
                out.append({"type": node.type, "start": list(node.start_point), "end": list(node.end_point), "named": node.is_named})
            if depth < 2:
                for child in node.children[:20]:
                    walk(child, depth + 1, out)
            return out
        result["tree_sitter"] = {
            "language": lang,
            "root_type": root.type,
            "has_error": root.has_error,
            "node_preview": walk(root),
        }
    except Exception as e:
        errors["tree_sitter"] = f"{type(e).__name__}: {e}"

    # Roslyn optional: dotnet-script if present.
    dotnet = _which("dotnet", "dotnet.exe")
    if dotnet and p.suffix.lower() == ".cs":
        dotnet_script = _which("dotnet-script", "dotnet-script.exe")
        if dotnet_script:
            script_code = "var code=System.IO.File.ReadAllText(Args[0]); var tree=Microsoft.CodeAnalysis.CSharp.CSharpSyntaxTree.ParseText(code); Console.WriteLine(string.Join(\"|\", tree.GetDiagnostics().Select(d=>d.ToString())));"
            res = _run([dotnet_script, "eval", script_code, "--", str(p)], timeout=timeout)
            result["roslyn"] = res
        else:
            result["roslyn"] = {"available": False, "note": "dotnet vorhanden, aber keine Roslyn-CLI (dotnet-script) gefunden; tree-sitter wurde verwendet."}
    else:
        result["roslyn"] = {"available": bool(dotnet), "note": "Roslyn-Analyse optional; tree-sitter-Parse liefert strukturierte Syntaxdaten."}

    if "tree_sitter" not in result and not result.get("roslyn", {}).get("ok"):
        return _err("roslyn_treesitter", "Roslyn/Tree-sitter Analyse nicht verfügbar.", errors=errors, **result)
    return _ok("roslyn_treesitter", errors=errors or None, **result)


def _report_evidence_index(
    results: dict[str, Any], target_sha256: str, limit: int = 1000,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    total = 0
    locator_keys = (
        "function", "function_name", "symbol", "method", "rva", "va",
        "address", "offset", "file_offset", "page", "line", "section",
        "entry", "row", "column", "block",
    )

    def escape_pointer(value: Any) -> str:
        return str(value).replace("~", "~0").replace("/", "~1")

    def visit(tool: str, value: Any, pointer: str, result_sha256: str) -> None:
        nonlocal total
        if isinstance(value, dict):
            for key, child in value.items():
                child_pointer = pointer + "/" + escape_pointer(key)
                if key == "evidence" and isinstance(child, list):
                    for index, evidence in enumerate(child):
                        if not isinstance(evidence, dict):
                            continue
                        total += 1
                        if len(items) >= limit:
                            continue
                        locator = {
                            name: evidence[name]
                            for name in locator_keys
                            if name in evidence and isinstance(evidence[name], (str, int, float))
                        }
                        items.append({
                            "tool": tool,
                            "json_pointer": f"{child_pointer}/{index}",
                            "target_sha256": result_sha256 or target_sha256 or None,
                            "kind": str(evidence.get("kind") or evidence.get("type") or "evidence"),
                            "parser": str(evidence.get("parser") or "") or None,
                            "locator": locator,
                        })
                else:
                    visit(tool, child, child_pointer, result_sha256)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(tool, child, f"{pointer}/{index}", result_sha256)

    for tool, result in results.items():
        if not isinstance(result, dict):
            continue
        result_sha256 = str(result.get("target_sha256") or "")
        visit(tool, result, "/results/" + escape_pointer(tool), result_sha256)
    return {
        "total": total,
        "included": len(items),
        "omitted": max(0, total - len(items)),
        "complete": total <= limit,
        "items": items,
    }


def analysis_report(
    path: str, actions: list[str] | None = None, timeout: int = DEFAULT_TIMEOUT,
    output: str | None = None,
) -> str:
    """Aggregiert mehrere Toolkit-Analysen in einen studie-tauglichen Report."""
    p = _resolve_file(path)
    allowed = {"detect_it_easy", "lief_pefile", "lief_binary", "strings", "ilspycmd", "dnlib_asmresolver", "de4dotex_detect", "de4dotex", "ghidra_decompile", "rizin_decompile", "radare2_decompile", "retdec_decompile", "ida_decompile", "angr_z3", "floss_capa", "roslyn_treesitter", "archive_inventory", "sqlite_inspect", "tika_extract", "wasm_inspect", "gguf_inspect"}
    generated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    routing = json.loads(select_workflow(str(p)))
    sha256_before = str(routing.get("sha256") or routing.get("target_sha256") or "")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", sha256_before):
        try:
            sha256_before = _sha256_file(p)
        except OSError:
            sha256_before = ""
    if actions is None:
        primary = [
            item.get("tool")
            for item in (routing.get("baseline_steps", [])
                         + routing.get("recommended_steps", []))
            if isinstance(item, dict) and item.get("available")
        ]
        candidates = primary or [
            item.get("tool") for item in routing.get("fallback_steps", [])
            if isinstance(item, dict) and item.get("available")
        ]
        selected = list(dict.fromkeys(
            name for name in candidates if name in allowed
        ))
        if not selected:
            selected = ["strings"]
    else:
        selected = actions
    results: dict[str, Any] = {}
    for action in selected:
        a = str(action or "").strip().lower().replace("-", "_")
        if a not in allowed:
            results[a] = {"success": False, "error": f"Aktion nicht im Report erlaubt: {action}"}
            continue
        try:
            raw = run_reverse_toolkit(a, path=str(p), timeout=timeout)
            results[a] = json.loads(raw)
        except Exception as e:
            results[a] = {"success": False, "error": f"{type(e).__name__}: {e}"}
    ok_count = sum(1 for v in results.values() if isinstance(v, dict) and v.get("success"))
    failed_actions = [name for name, value in results.items()
                      if not isinstance(value, dict) or not value.get("success")]
    partial_actions = []
    source_mismatch_actions = []
    for name, value in results.items():
        if not isinstance(value, dict) or not value.get("success"):
            continue
        result_sha256 = str(value.get("target_sha256") or "").casefold()
        if result_sha256 and result_sha256 != sha256_before.casefold():
            source_mismatch_actions.append(name)
        detail = value.get("decompile") if isinstance(value.get("decompile"), dict) else {}
        coverage = value.get("coverage") if isinstance(value.get("coverage"), dict) else {}
        if (
            value.get("coverage_complete") is False
            or detail.get("coverage_complete") is False
            or coverage.get("complete") is False
            or value.get("has_more") is True
            or detail.get("has_more") is True
            or coverage.get("has_more") is True
            or int(value.get("failed_count") or detail.get("failed_count") or 0) > 0
            or int(value.get("empty_count") or detail.get("empty_count") or 0) > 0
        ):
            partial_actions.append(name)
    capability_gaps = list(dict.fromkeys(routing.get("unavailable_tools") or []))
    try:
        sha256_after = _sha256_file(p)
    except OSError:
        sha256_after = ""
    target_unchanged = bool(sha256_after) and sha256_after.casefold() == sha256_before.casefold()
    caveats = [
        "Report fasst Toolausgaben zusammen; Decompile/semantische Rekonstruktion ist nicht gleich Originalquellcode.",
        "Fehlende externe Tools erscheinen als kontrollierte Einzelfehler, nicht als Gesamtcrash.",
    ]
    if not target_unchanged:
        caveats.append("Target changed during report or could not be re-read; aggregated results may refer to different file contents.")
    if source_mismatch_actions:
        caveats.append("One or more tool results report a different target SHA-256 than the report input.")
    complete = (
        bool(results) and not failed_actions and not capability_gaps
        and not partial_actions and target_unchanged and not source_mismatch_actions
    )
    evidence_index = _report_evidence_index(results, sha256_before)
    report_payload = {
        "generated_at_utc": generated_at,
        "path": str(p),
        "target_integrity": {
            "sha256_before": sha256_before,
            "sha256_after": sha256_after or None,
            "unchanged": target_unchanged,
        },
        "target_file_type": routing.get("file_type"),
        "selected": list(selected),
        "results": results,
        "evidence_index": evidence_index,
        "routing": routing,
        "complete": complete,
        "coverage_status": "complete_for_available_route" if complete else "partial",
        "capability_gaps": capability_gaps,
        "failed_actions": failed_actions,
        "partial_actions": partial_actions,
        "source_mismatch_actions": source_mismatch_actions,
        "summary": {"total": len(results), "successful": ok_count, "failed": len(results) - ok_count},
        "classification": "derived",
        "confidence": _confidence("medium" if ok_count else "low", "Aggregierter Report; Einzelbefunde haben eigene Konfidenz/Evidenz."),
        "caveats": caveats,
    }
    if output:
        output_path = Path(output).expanduser()
        if not output_path.is_absolute():
            output_path = p.parent / output_path
        try:
            output_path = output_path.resolve()
            if output_path == p.resolve():
                raise ValueError("Report-Ausgabe darf die analysierte Quelldatei nicht überschreiben.")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            markdown = [
                "# Static Analysis Report", "",
                f"- Generated (UTC): {generated_at}",
                f"- Target: {p}",
                f"- SHA-256 before: {sha256_before or 'unavailable'}",
                f"- SHA-256 after: {sha256_after or 'unavailable'}",
                f"- Target unchanged: {target_unchanged}",
                f"- Format: {routing.get('file_type') or 'unknown'}",
                f"- Coverage: {report_payload['coverage_status']}",
                f"- Tools: {ok_count}/{len(results)} successful", "",
                "## Evidence index", "",
            ]
            if evidence_index["items"]:
                for item in evidence_index["items"]:
                    locator = json.dumps(item["locator"], ensure_ascii=False, sort_keys=True)
                    markdown.append(
                        f"- `{item['tool']}` `{item['kind']}` {locator}; "
                        f"source `{item['json_pointer']}`; SHA-256 `{item['target_sha256'] or 'unavailable'}`"
                    )
            else:
                markdown.append("- No structured evidence records were emitted by the selected tools.")
            if evidence_index["omitted"]:
                markdown.append(
                    f"- Index truncated: {evidence_index['omitted']} evidence record(s) omitted."
                )
            markdown.extend(("", "## Tool evidence", ""))
            for name, value in results.items():
                encoded = json.dumps(value, ensure_ascii=False, indent=2)
                longest_ticks = max(
                    (len(match.group(0)) for match in re.finditer(r"`+", encoded)),
                    default=0,
                )
                fence = chr(96) * max(3, longest_ticks + 1)
                state = "success" if isinstance(value, dict) and value.get("success") else "failed/partial"
                markdown.extend((
                    f"### {name} — {state}", "", f"{fence}json",
                    encoded, fence, "",
                ))
            markdown.extend(("## Caveats", "", *[f"- {item}" for item in caveats], ""))
            temporary = output_path.with_name(f".{output_path.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text("\n".join(markdown), encoding="utf-8")
                temporary.replace(output_path)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            report_payload["report_file"] = str(output_path)
        except Exception as exc:
            return _err(
                "report",
                f"Analysebericht konnte nicht geschrieben werden: {type(exc).__name__}: {exc}",
                report=report_payload,
            )
    return _ok("report", **report_payload)


def run_reverse_toolkit(action: str, path: str | None = None, **kwargs: Any) -> str:
    a = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "tika_extract": "tika_extract", "tika": "tika_extract",
        "wasm_inspect": "wasm_inspect", "wasm": "wasm_inspect", "wasm_tools": "wasm_inspect",
        "archive_inventory": "archive_inventory", "archive": "archive_inventory",
        "gguf_inspect": "gguf_inspect", "gguf": "gguf_inspect",
        "sqlite_inspect": "sqlite_inspect", "sqlite": "sqlite_inspect",
        "detect_it_easy": "detect_it_easy", "die": "detect_it_easy", "diec": "detect_it_easy",
        "lief_pefile": "lief_pefile", "lief_binary": "lief_pefile",
        "lief": "lief_pefile", "pefile": "lief_pefile",
        "ilspycmd": "ilspycmd", "ilspy": "ilspycmd",
        "dnlib_asmresolver": "dnlib_asmresolver", "dnlib": "dnlib_asmresolver", "asmresolver": "dnlib_asmresolver",
        "de4dotex": "de4dotex", "de4dot": "de4dotex",
        "de4dotex_detect": "de4dotex_detect", "de4dot_detect": "de4dotex_detect",
        "ghidra_headless": "ghidra_headless", "ghidra": "ghidra_headless",
        "ghidra_decompile": "ghidra_decompile", "decompile_ghidra": "ghidra_decompile",
        "rizin_decompile": "rizin_decompile", "rizin": "rizin_decompile", "rz": "rizin_decompile",
        "radare2_decompile": "radare2_decompile", "radare2": "radare2_decompile", "r2": "radare2_decompile",
        "retdec_decompile": "retdec_decompile", "retdec": "retdec_decompile",
        "ida_decompile": "ida_decompile", "ida": "ida_decompile", "idat": "ida_decompile",
        "angr_z3": "angr_z3", "angr": "angr_z3", "z3": "angr_z3",
        "floss_capa": "floss_capa", "floss": "floss_capa", "capa": "floss_capa",
        "strings": "strings", "extract_strings": "strings", "string_scan": "strings",
        "roslyn_treesitter": "roslyn_treesitter", "roslyn": "roslyn_treesitter", "tree_sitter": "roslyn_treesitter", "treesitter": "roslyn_treesitter",
        "status": "status", "capabilities": "status",
        "select_workflow": "select_workflow", "workflow": "select_workflow",
        "report": "report", "analysis_report": "report",
        "ghidra_read": "ghidra_read",
    }
    a = aliases.get(a, a)
    try:
        if a == "status":
            return status()
        if a == "archive_inventory":
            return archive_inventory(path or "", max_entries=int(kwargs.get("max_entries") or 1000))
        if a == "gguf_inspect":
            from gguf_inspector import inspect_gguf
            return inspect_gguf(path or "")
        if a == "sqlite_inspect":
            return sqlite_inspect(path or "")
        if a == "tika_extract":
            return tika_extract(path or "", timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "wasm_inspect":
            return wasm_inspect(path or "", timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "select_workflow":
            return select_workflow(path or "")
        if a == "report":
            actions = kwargs.get("actions")
            if isinstance(actions, str):
                actions = [x.strip() for x in actions.split(",") if x.strip()]
            return analysis_report(
                path or "", actions=actions,
                timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT),
                output=kwargs.get("output"),
            )
        if a == "detect_it_easy":
            return detect_it_easy(path or "", timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "lief_pefile":
            return lief_pefile(
                path or "", export_offset=int(kwargs.get("export_offset") or 0),
                export_limit=int(kwargs.get("export_limit") or 50),
                section_offset=int(kwargs.get("section_offset") or 0),
                section_limit=int(kwargs.get("section_limit") or 40),
                import_offset=int(kwargs.get("import_offset") or 0),
                import_limit=int(kwargs.get("import_limit") or 60),
                import_symbol_offset=int(kwargs.get("import_symbol_offset") or 0),
                import_symbol_limit=int(kwargs.get("import_symbol_limit") or 50),
                symbol_offset=int(kwargs.get("symbol_offset") or 0),
                symbol_limit=int(kwargs.get("symbol_limit") or 100),
                slice_index=int(kwargs.get("slice_index") or 0),
            )
        if a == "ilspycmd":
            return ilspycmd(
                path or "", output_dir=kwargs.get("output_dir"),
                timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT),
                offset=int(kwargs.get("offset") or 0),
                limit=int(kwargs.get("limit") or 200),
                member=kwargs.get("member"),
            )
        if a == "dnlib_asmresolver":
            return dnlib_asmresolver(
                path or "", output_dir=kwargs.get("output_dir"),
                offset=int(kwargs.get("offset") or 0),
                limit=int(kwargs.get("limit") or 200),
            )
        if a == "de4dotex":
            return de4dotex(path or "", output=kwargs.get("output"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "de4dotex_detect":
            return de4dotex_detect(path or "", timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "ghidra_headless":
            return ghidra_headless(path or "", script=kwargs.get("script"), project_dir=kwargs.get("project_dir"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "ghidra_decompile":
            return ghidra_decompile(path or "", function=kwargs.get("function"), project_dir=kwargs.get("project_dir"), timeout=int(kwargs.get("timeout") or 1800), limit=int(kwargs.get("limit") or 5000), offset=int(kwargs.get("offset") or 0))
        if a == "ghidra_read":
            return ghidra_read(kwargs.get("project_dir") or "", function=kwargs.get("function"), offset=int(kwargs.get("offset") or 0), limit=int(kwargs.get("limit") or 40), char_offset=int(kwargs.get("char_offset") or 0), char_limit=int(kwargs.get("char_limit") or 6000))
        if a == "rizin_decompile":
            return rizin_decompile(path or "", function=kwargs.get("function"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "radare2_decompile":
            return radare2_decompile(path or "", function=kwargs.get("function"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "retdec_decompile":
            return retdec_decompile(path or "", output=kwargs.get("output"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "ida_decompile":
            return ida_decompile(path or "", function=kwargs.get("function"), script=kwargs.get("script"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "angr_z3":
            return angr_z3(path or "", timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "floss_capa":
            return floss_capa(path or "", timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
        if a == "strings":
            return extract_strings(
                path or "", pattern=str(kwargs.get("pattern") or ""),
                limit=int(kwargs.get("limit") or 100),
                offset=int(kwargs.get("offset") or 0),
            )
        if a == "roslyn_treesitter":
            return roslyn_treesitter(path or "", source=kwargs.get("source"), language=kwargs.get("language"), timeout=int(kwargs.get("timeout") or DEFAULT_TIMEOUT))
    except ReverseToolkitError as e:
        return _err(a, str(e), path=path)
    except Exception as e:
        return _err(a, f"{type(e).__name__}: {e}", path=path)
    return _err(a, f"Unbekannte Aktion: {action}", supported=sorted(set(aliases.values())))
