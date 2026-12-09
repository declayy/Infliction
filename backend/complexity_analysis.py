from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import tokenize
from collections import OrderedDict
from pathlib import Path
from typing import Any


MAX_FILE_BYTES = 4_000_000
MAX_TOTAL_BYTES = 128_000_000
MAX_FUNCTIONS = 250_000
MAX_ERRORS = 100
MAX_CACHE_ENTRIES = 1024
MAX_CACHE_BYTES = 32_000_000
_ANALYSIS_CACHE: OrderedDict[str, tuple[list[dict[str, Any]], int]] = OrderedDict()
_ANALYSIS_CACHE_BYTES = 0
_ANALYSIS_CACHE_LOCK = threading.RLock()


def _complexity_rank(value: int) -> tuple[str, str]:
    if value <= 5:
        return "A", "niedrig"
    if value <= 10:
        return "B", "überschaubar"
    if value <= 20:
        return "C", "erhöht; Verzweigungen und Testpfade prüfen"
    if value <= 30:
        return "D", "hoch; Aufteilung oder zusätzliche Tests prüfen"
    if value <= 40:
        return "E", "sehr hoch; gezielte Refaktorierung und Testabdeckung prüfen"
    return "F", "extrem hoch; Kontrollfluss in kleinere Einheiten zerlegen"


def _function_metrics(item: Any, relative: str, language: str) -> dict[str, Any]:
    ccn = max(1, int(getattr(item, "cyclomatic_complexity", 1) or 1))
    rank, interpretation = _complexity_rank(ccn)
    parameter_count = getattr(item, "parameter_count", None)
    if parameter_count is None:
        parameter_count = len(getattr(item, "full_parameters", ()) or ())
    function_name = str(getattr(item, "name", "") or "<anonymous>")
    long_name = str(getattr(item, "long_name", "") or function_name)
    start_line = max(0, int(getattr(item, "start_line", 0) or 0))
    end_line = max(start_line, int(getattr(item, "end_line", start_line) or start_line))
    return {
        "id": hashlib.sha256(
            f"{relative}\0{start_line}\0{end_line}\0{long_name}".encode("utf-8")
        ).hexdigest()[:20],
        "path": relative,
        "language": language,
        "name": function_name,
        "signature": long_name,
        "start_line": start_line,
        "end_line": end_line,
        "cyclomatic_complexity": ccn,
        "complexity_rank": rank,
        "interpretation": interpretation,
        "nloc": max(0, int(getattr(item, "nloc", 0) or 0)),
        "token_count": max(0, int(getattr(item, "token_count", 0) or 0)),
        "parameter_count": max(0, int(parameter_count or 0)),
        "max_nesting_depth": max(
            0, int(getattr(item, "max_nesting_depth", 0) or 0),
        ),
    }


def _cached_file_metrics(key: str) -> list[dict[str, Any]] | None:
    with _ANALYSIS_CACHE_LOCK:
        cached = _ANALYSIS_CACHE.get(key)
        if cached is None:
            return None
        _ANALYSIS_CACHE.move_to_end(key)
        return [dict(item) for item in cached[0]]


def _store_file_metrics(key: str, metrics: list[dict[str, Any]]) -> None:
    global _ANALYSIS_CACHE_BYTES
    size = len(json.dumps(metrics, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > MAX_CACHE_BYTES:
        return
    with _ANALYSIS_CACHE_LOCK:
        previous = _ANALYSIS_CACHE.pop(key, None)
        if previous is not None:
            _ANALYSIS_CACHE_BYTES -= previous[1]
        _ANALYSIS_CACHE[key] = ([dict(item) for item in metrics], size)
        _ANALYSIS_CACHE_BYTES += size
        while (_ANALYSIS_CACHE_BYTES > MAX_CACHE_BYTES
               or len(_ANALYSIS_CACHE) > MAX_CACHE_ENTRIES):
            _old_key, (_old_metrics, old_size) = _ANALYSIS_CACHE.popitem(last=False)
            _ANALYSIS_CACHE_BYTES -= old_size


def complexity(ws: Any, *, path: str = ".", file_limit: int = 5000,
               offset: int = 0, limit: int = 100, snapshot: str = "",
               include_tests: bool = False,
               include_generated: bool = False) -> tuple[bool, str]:
    try:
        file_limit, offset, limit = int(file_limit), int(offset), int(limit)
        if not 1 <= file_limit <= 20_000:
            return False, "FEHLER: file_limit muss zwischen 1 und 20000 liegen."
        if offset < 0 or not 1 <= limit <= 500:
            return False, "FEHLER: offset muss >= 0 und limit zwischen 1 und 500 sein."
        if offset and not snapshot:
            return False, "FEHLER: snapshot ist fuer Folgeseiten erforderlich."

        root = ws.resolve(path)
        if not root.exists() or not (root.is_dir() or root.is_file()):
            return False, "FEHLER: path muss ein vorhandenes Verzeichnis oder eine Quelldatei sein."

        import lizard
        from tools import IGNORE_DIRS, _is_linklike

        readers = lizard.languages()
        suffix_to_language = {
            str(extension).casefold(): reader.__name__.removesuffix("Reader")
            for reader in readers
            for extension in getattr(reader, "ext", ())
        }
        language_names = {
            "CLike": "C/C++",
            "ObjC": "Objective-C",
            "TTCN": "TTCN-3",
            "St": "Structured Text",
            "PLSQL": "PL/SQL",
            "GDScript": "GDScript",
            "TSX": "TSX",
            "FSharp": "F#",
            "OCaml": "OCaml",
        }
        suffix_to_language = {
            suffix: language_names.get(name, name)
            for suffix, name in suffix_to_language.items()
        }
        test_dirs = {"test", "tests", "qa"}
        generated_dirs = {
            ".git", ".nox", ".tox", "build", "dist", "target", "vendor",
            "work", "node_modules", ".venv", "venv",
        }
        ignored = {str(name).casefold() for name in IGNORE_DIRS}
        excluded_directories: set[str] = set()
        walk_errors: list[str] = []
        files: list[Path] = []
        discovery_truncated = False

        def is_supported(file_path: Path) -> bool:
            return file_path.suffix.casefold().lstrip(".") in suffix_to_language

        if root.is_file():
            if _is_linklike(root):
                return False, "FEHLER: symbolische Links werden nicht analysiert."
            if not is_supported(root):
                return False, "FEHLER: Dateiendung wird von Lizard nicht unterstuetzt."
            files = [root]
        else:
            def on_walk_error(exc: OSError) -> None:
                walk_errors.append(str(exc))

            for directory, subdirs, names in os.walk(
                root, followlinks=False, onerror=on_walk_error,
            ):
                parent = Path(directory)
                kept: list[str] = []
                for name in subdirs:
                    entry = parent / name
                    folded = name.casefold()
                    if folded in ignored or _is_linklike(entry):
                        excluded_directories.add(entry.relative_to(root).as_posix())
                        continue
                    if not include_tests and folded in test_dirs:
                        excluded_directories.add(entry.relative_to(root).as_posix())
                        continue
                    if not include_generated and (
                        folded in generated_dirs or folded.startswith(".infliction")
                    ):
                        excluded_directories.add(entry.relative_to(root).as_posix())
                        continue
                    kept.append(name)
                subdirs[:] = sorted(kept, key=str.casefold)
                for name in sorted(names, key=str.casefold):
                    entry = parent / name
                    if not is_supported(entry) or _is_linklike(entry) or not entry.is_file():
                        continue
                    if len(files) >= file_limit:
                        discovery_truncated = True
                        break
                    files.append(entry)
                if discovery_truncated:
                    break

        base = root if root.is_dir() else root.parent
        rows: list[dict[str, Any]] = []
        errors: list[str] = []
        scan_errors = 0
        files_skipped_oversize = 0
        files_skipped_budget = 0
        bytes_read = 0
        files_analyzed = 0
        functions: list[dict[str, Any]] = []
        functions_truncated = False
        functions_omitted = 0
        lizard_version = "unknown"
        try:
            from importlib.metadata import version
            lizard_version = version("lizard")
        except Exception:
            pass

        for entry in files:
            relative = entry.relative_to(base).as_posix()
            try:
                stat = entry.stat()
                if stat.st_size > MAX_FILE_BYTES:
                    files_skipped_oversize += 1
                    rows.append({"path": relative, "size": stat.st_size,
                                 "mtime_ns": stat.st_mtime_ns, "status": "oversize"})
                    continue
                if bytes_read + stat.st_size > MAX_TOTAL_BYTES:
                    files_skipped_budget += 1
                    rows.append({"path": relative, "size": stat.st_size,
                                 "mtime_ns": stat.st_mtime_ns, "status": "byte_budget"})
                    continue

                raw = entry.read_bytes()
                bytes_read += len(raw)
                content_hash = hashlib.sha256(raw).hexdigest()
                if entry.suffix.casefold() == ".py":
                    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                    source = raw.decode(encoding)
                else:
                    source = raw.decode("utf-8-sig")
                rows.append({"path": relative, "size": len(raw), "sha256": content_hash})
                suffix = entry.suffix.casefold().lstrip(".")
                language = suffix_to_language.get(suffix, suffix)
                cache_key = f"{lizard_version}\0{relative}\0{suffix}\0{content_hash}"
                file_functions = _cached_file_metrics(cache_key)
                if file_functions is None:
                    analyzed = lizard.analyze_file.analyze_source_code(relative, source)
                    file_functions = [
                        _function_metrics(item, relative, language)
                        for item in analyzed.function_list
                    ]
                    _store_file_metrics(cache_key, file_functions)
                files_analyzed += 1
                for item_index, item in enumerate(file_functions):
                    if len(functions) >= MAX_FUNCTIONS:
                        functions_truncated = True
                        functions_omitted += len(file_functions) - item_index
                        break
                    functions.append(item)
                if functions_truncated:
                    break
            except Exception as exc:
                scan_errors += 1
                if len(errors) < MAX_ERRORS:
                    errors.append(f"{relative}: {type(exc).__name__}: {exc}")
                try:
                    stat = entry.stat()
                    rows.append({"path": relative, "size": stat.st_size,
                                 "mtime_ns": stat.st_mtime_ns, "status": "analysis_error",
                                 "error": type(exc).__name__})
                except OSError:
                    rows.append({"path": relative, "status": "unreadable"})

        fingerprint = {
            "path": ws.rel(root).replace("\\", "/"),
            "provider": "Lizard",
            "provider_version": lizard_version,
            "file_limit": file_limit,
            "include_tests": bool(include_tests),
            "include_generated": bool(include_generated),
            "discovery_truncated": discovery_truncated,
            "rows": rows,
            "walk_errors": walk_errors,
        }
        current_snapshot = hashlib.sha256(json.dumps(
            fingerprint, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        if snapshot and snapshot != current_snapshot:
            return False, json.dumps({
                "success": False,
                "error": "snapshot_changed",
                "message": "Der Quellbestand hat sich geaendert. Starte die Komplexitaetsanalyse neu.",
                "snapshot": current_snapshot,
            }, ensure_ascii=False, separators=(",", ":"))

        functions.sort(key=lambda item: (
            item["path"].casefold(), item["start_line"], item["end_line"],
            item["name"].casefold(), item["id"],
        ))
        if offset > len(functions):
            return False, "FEHLER: offset liegt ausserhalb des Funktionsinventars."
        page = functions[offset:offset + limit]
        scan_complete = not (
            discovery_truncated or walk_errors or scan_errors or files_skipped_oversize
            or files_skipped_budget or functions_truncated
        )
        warnings = list(errors)
        warnings.extend(walk_errors[:MAX_ERRORS - len(warnings)])
        if discovery_truncated:
            warnings.append("file_limit erreicht; weitere Quelldateien wurden nicht analysiert.")
        if files_skipped_oversize:
            warnings.append("Dateien oberhalb des Dateigroessenlimits wurden ausgelassen.")
        if files_skipped_budget:
            warnings.append("Das Gesamtbyte-Limit wurde erreicht; weitere Quelldateien wurden ausgelassen.")
        if functions_truncated:
            warnings.append("Maximale Funktionszahl erreicht; weitere Funktionen wurden ausgelassen.")
        if excluded_directories:
            warnings.append("Ausgeschlossene Test-/Build-/Vendor-Verzeichnisse sind nicht Teil der Abdeckung.")
        warnings.append(
            "Lizard liefert statische, sprachabhaengige Naeherungen. CCN-Rang und Hinweise sind "
            "Orientierungswerte, keine Aussage ueber Fehlerfreiheit, Laufzeitkosten oder Codequalitaet."
        )
        language_counts: dict[str, int] = {}
        for item in functions:
            language_counts[item["language"]] = language_counts.get(item["language"], 0) + 1

        payload = {
            "success": True,
            "path": ws.rel(root).replace("\\", "/"),
            "provider": "Lizard",
            "provider_version": lizard_version,
            "analysis_mode": "static_no_execution",
            "coverage_scope": "Lizard-unterstuetzte Quelldateien innerhalb des ausgewaehlten Pfads und der Filter",
            "snapshot": current_snapshot,
            "files_discovered": len(files),
            "files_scanned": files_analyzed,
            "bytes_read": bytes_read,
            "languages_scanned": sorted({
                suffix_to_language.get(file_path.suffix.casefold().lstrip("."), "")
                for file_path in files
            } - {""}),
            "language_function_counts": language_counts,
            "scan_complete": scan_complete,
            "coverage_complete": scan_complete,
            "coverage_warnings": warnings,
            "scan_error_count": scan_errors + len(walk_errors),
            "scan_errors": errors,
            "scan_errors_truncated": scan_errors > len(errors),
            "files_skipped_oversize": files_skipped_oversize,
            "files_skipped_byte_budget": files_skipped_budget,
            "discovery_truncated": discovery_truncated,
            "functions_total": len(functions),
            "functions_omitted_by_cap": functions_omitted,
            "functions_truncated": functions_truncated,
            "functions_observed": len(page),
            "functions": page,
            "offset": offset,
            "limit": limit,
            "more": offset + len(page) < len(functions),
            "next_offset": offset + len(page),
            "include_tests": bool(include_tests),
            "include_generated": bool(include_generated),
            "excluded_directories": sorted(excluded_directories, key=str.casefold)[:100],
            "excluded_directories_truncated": len(excluded_directories) > 100,
            "metrics": {
                "cyclomatic_complexity": "Lizard CCN, interpreted using A-F bands: 1-5, 6-10, 11-20, 21-30, 31-40, 41+.",
                "nloc": "Lizard non-comment lines of code for the function.",
                "token_count": "Lizard lexical token count for the function.",
                "parameter_count": "Lizard function parameter count.",
                "max_nesting_depth": "Lizard maximum recognized nesting depth; parser support varies by language.",
            },
            "evidence_basis": "Function names, line ranges and metrics are returned by Lizard for the exact source snapshot. Source files are read as text but never imported, executed, or modified.",
        }
        return True, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (OSError, TypeError, ValueError, RuntimeError, RecursionError, ImportError) as exc:
        return False, f"FEHLER: Komplexitaetsanalyse fehlgeschlagen: {exc}"
