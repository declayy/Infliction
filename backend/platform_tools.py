"""Infliction - Plattform-Erweiterungen (Feature-Katalog 2026-11).

Dieses Modul ergaenzt den bestehenden Werkzeugkatalog um die im Abgleich
`docs/agentfunktionen-luecken-2026-11.md` identifizierten Luecken:

* Dateisystem: glob, archive, temp, diff, copy
* Git/GitHub:status, diff, log, branch, commit, merge, worktree, PR/Issues
* Terminal/Prozesse: erlaubte Shell-Kommandos, Prozessverwaltung, Systeminfos
* Automatisierung: persistente Task-Queue, Scheduler/Webhooks, Workflow-Engine,
  Plugin-Manager
* Intelligenz: Agentenprofile, Kostenbuchhaltung, Qualitaetspruefungen
* Daten/Dokumente/Medien: CSV/JSON, Diagramme, Office/PDF-Adapter, Media-Adapter

Alle Pfade laufen ueber `Workspace.resolve` und bleiben damit im Projekt.
Es gibt keine aktiven Faehigkeiten gegen fremde laufende Spiele: Kernel,
Inject, Debugger-Attach, HWID/HID-Spoofing und Anti-Forensik sind weiterhin
nur Analyse-/Detektionswissen. Das ist eine Faehigkeitsgrenze, keine Zensur
der Analyse.
"""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import zipfile
from collections import deque
from pathlib import Path, PurePosixPath
from typing import Any

from worker_memory_monitor import WORKER_MEMORY_MONITOR
from runtime_errors import format_runtime_failure_context

MAX_RESULT = 24_000
STATE_DIR = ".infliction/platform"
DEFAULT_ARCHIVE_TOTAL_BYTES = 512 * 1024 * 1024
DEFAULT_ARCHIVE_MEMBER_BYTES = 128 * 1024 * 1024
HARD_ARCHIVE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
HARD_ARCHIVE_MEMBER_BYTES = 512 * 1024 * 1024
HARD_ARCHIVE_ENTRIES = 20_000
MAX_TERMINAL_BUFFER_CHARS = 1_000_000
MAX_TERMINAL_LOG_BYTES = 5 * 1024 * 1024
MAX_SHELL_ARTIFACT_BYTES = 5 * 1024 * 1024
MAX_PROCESS_LOG_BYTES = 5 * 1024 * 1024
MAX_SHELL_PREVIEW_BYTES = 7_000
_TERMINAL_LOCK = threading.RLock()
_TERMINAL_SESSIONS: dict[str, dict[str, Any]] = {}
_PROCESS_RECORD_LOCK = threading.RLock()

# Shell-Zugang ist bewusst eine Allowlist. Kein shell=True, keine
# Metazeichen, keine Listener ohne ausdrueckliche Freigabe.
SHELL_ALLOW = frozenset({
    "python", "python3", "py", "node", "npm", "npx", "pnpm", "yarn", "bash", "sh",
    "powershell", "pwsh", "cmd",
    "git", "gh", "pytest", "pip", "pip3", "dotnet", "cargo", "go",
    "make", "cmake", "msbuild", "rg", "grep", "ls", "cat", "echo",
    "ruff", "black", "bandit", "eslint", "tsc", "vite", "webpack",
    "ffmpeg", "ffprobe", "whisper", "curl", "where", "which",
})
SHELL_META = re.compile(r"[;|&<>`$(){}!]|\r|\n")
# Achtung: `--port` beginnt mit einem Nicht-Wortzeichen. Ein fuehrendes `\b`
# wuerde deshalb weder am Anfang noch nach einem Leerzeichen matchen.
LISTENER_HINTS = re.compile(
    r"(?:\b(?:uvicorn|serve|listen|http\.server|server\.py)\b"
    r"|(?:^|\s)(?:--port(?:\s|=|$)|-p\s+\d{2,5}\b))",
    re.IGNORECASE,
)

GIT_ACTIONS = frozenset({
    "status", "diff", "log", "branch", "show", "blame", "remote",
    "init", "clone", "add", "commit", "checkout", "switch", "merge",
    "reset", "stash", "worktree", "tag", "fetch", "pull", "push",
    "notes", "release_notes",
})
GH_ACTIONS = frozenset({"pr_list", "pr_view", "pr_create", "pr_review",
                        "issue_list", "issue_create", "issue_close",
                        "actions", "repo_view"})
GH_MUTATING = frozenset({"pr_create", "pr_review", "issue_create", "issue_close"})
# Nur Werkzeuge ohne Zustandsaenderung. Schreibende Werkzeuge gehoeren hier
# bewusst nicht hinein - frueher konnten gespeicherte Workflows sie ausfuehren.
WORKFLOW_SAFE_TOOLS = frozenset({
    "read_file", "list_dir", "grep", "glob_files", "diff_tool",
    "task_tool", "system_tool", "web_search", "web_fetch",
    "windows_knowledge_search", "knowledge_playbook", "analysis_contract",
})


def _err(message: str) -> str:
    return f"FEHLER: {message}"


def _ok(text: str) -> tuple[bool, str]:
    return True, text[:MAX_RESULT]


def _fail(text: str) -> tuple[bool, str]:
    return False, text[:MAX_RESULT]


def _state_path(ws: Any, name: str, *, create: bool = False) -> Path:
    base = ws.resolve(STATE_DIR)
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base / f"{name}.json"


def _owned_processes_path() -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return root / "Infliction" / "owned_processes.json"


def _load_persistent_mapping(ws: Any, name: str, label: str) -> dict[str, Any]:
    return _load_persistent_mapping_path(_state_path(ws, name), label)


def _load_record_mapping(path: Path, label: str) -> dict[str, Any]:
    value = _load_persistent_mapping_path(path, label)
    if any(not isinstance(key, str) or not isinstance(item, dict)
           for key, item in value.items()):
        raise ValueError(
            f"{label} hat eine ungueltige Struktur und wurde nicht veraendert. "
            f"Stelle {path.name} wieder her oder repariere die Datei."
        )
    return value


def _load_persistent_mapping_path(path: Path, label: str) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"{label} ist beschaedigt und wurde nicht veraendert. "
            f"Stelle {path.name} wieder her oder repariere die Datei."
        ) from exc
    if not isinstance(value, dict):
        raise ValueError(
            f"{label} hat eine ungueltige Struktur und wurde nicht veraendert. "
            f"Stelle {path.name} wieder her oder repariere die Datei."
        )
    return value


def _load_persistent_records(ws: Any, name: str, label: str) -> dict[str, Any]:
    return _load_record_mapping(_state_path(ws, name), label)


def _load_owned_processes(*, strict: bool = False) -> dict[str, Any]:
    path = _owned_processes_path()
    try:
        return _load_record_mapping(path, "Globale Prozessregistrierung")
    except ValueError:
        if strict:
            raise
        return {}


def _save_owned_processes(records: dict[str, Any]) -> None:
    path = _owned_processes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", delete=False,
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(json.dumps(records, ensure_ascii=False, indent=2, sort_keys=True))
            stream.flush()
            os.fsync(stream.fileno())
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _capture_background_output(stream: Any, path: Path) -> None:
    marker = b"\n[OUTPUT TRUNCATED: log limit reached; process output is still drained]\n"
    content_limit = MAX_PROCESS_LOG_BYTES - len(marker)
    written = 0
    truncated = False
    try:
        with path.open("wb") as handle:
            while True:
                chunk = stream.read(64 * 1024)
                if not chunk:
                    break
                if not truncated:
                    remaining = max(0, content_limit - written)
                    handle.write(chunk[:remaining])
                    written += min(len(chunk), remaining)
                    if len(chunk) > remaining:
                        handle.write(marker)
                        truncated = True
                    handle.flush()
    except OSError:
        while stream.read(64 * 1024):
            pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _watch_background_process(proc: Any, process_id: str, workspace_root: str) -> None:
    try:
        exit_code = proc.wait()
    except Exception:
        return
    finished_epoch = time.time()
    try:
        from tools import Workspace

        workspace = Workspace(workspace_root)
        with _PROCESS_RECORD_LOCK:
            global_records = _load_owned_processes()
            record = global_records.get(process_id)
            if record and str(record.get("workspace_root", "")).casefold() == workspace_root.casefold():
                record["exit_code"] = int(exit_code)
                record["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(finished_epoch))
                record["finished_at_epoch"] = finished_epoch
                _save_owned_processes(global_records)
            local_records = _load(workspace, "processes", {})
            local_record = local_records.get(process_id)
            if local_record:
                local_record["exit_code"] = int(exit_code)
                local_record["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(finished_epoch))
                local_record["finished_at_epoch"] = finished_epoch
                _save(workspace, "processes", local_records)
    except Exception:
        return


def _load(ws: Any, name: str, default: Any) -> Any:
    path = _state_path(ws, name)
    if not path.is_file():
        return default
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def _validated_venv(ws: Any, venv_path: str) -> tuple[Path, Path]:
    path = ws.resolve(venv_path)
    if path == ws.root or not path.is_dir() or path.is_symlink():
        raise ValueError("Der angegebene Pfad ist kein vorhandenes virtuelles Environment.")
    config = path / "pyvenv.cfg"
    if not config.is_file() or config.is_symlink():
        raise ValueError("pyvenv.cfg fehlt; der Ordner wird nicht als virtuelles Environment erkannt.")
    scripts = path / ("Scripts" if os.name == "nt" else "bin")
    interpreter = scripts / ("python.exe" if os.name == "nt" else "python")
    if not interpreter.is_file():
        raise ValueError(f"Environment-Interpreter fehlt: {_rel(ws, interpreter)}")
    return path, scripts


def _effective_venv_path(ws: Any, venv_path: str = "") -> str:
    selected = str(venv_path or "").strip()
    if not selected:
        environment = _load_persistent_mapping(ws, "environment", "Venv-Konfiguration")
        selected = str(environment.get("active_venv") or "")
    if selected:
        _validated_venv(ws, selected)
    return selected


def _workspace_environment(ws: Any, venv_path: str = "") -> dict[str, str]:
    """Return the inherited process environment with valid project overrides."""
    environment = dict(os.environ)
    project_values = _load_persistent_mapping(ws, "env", "Projekt-Umgebungsvariablen")
    for raw_key, raw_value in project_values.items():
        key = str(raw_key)
        value = str(raw_value)
        if (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,255}", key)
                and "\x00" not in value and len(value) <= 32767):
            environment[key] = value
    venv_path = _effective_venv_path(ws, venv_path)
    if venv_path:
        path, scripts = _validated_venv(ws, venv_path)
        environment["VIRTUAL_ENV"] = str(path)
        environment.pop("PYTHONHOME", None)
        environment["PATH"] = str(scripts) + os.pathsep + environment.get("PATH", "")
    return environment


def _workspace_executable(
    ws: Any, program: str, venv_path: str = "",
) -> str | None:
    venv_path = _effective_venv_path(ws, venv_path)
    if venv_path:
        path, scripts = _validated_venv(ws, venv_path)
        if program in {"python", "python3", "py"}:
            interpreter = scripts / ("python.exe" if os.name == "nt" else "python")
            if interpreter.is_file():
                return str(interpreter)
        candidates = [scripts / program]
        if os.name == "nt" and not Path(program).suffix:
            candidates.extend(scripts / f"{program}{suffix}" for suffix in (".exe", ".cmd", ".bat"))
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        environment = _workspace_environment(ws, venv_path)
        return shutil.which(program, path=environment.get("PATH"))
    return shutil.which(program)


def _save(ws: Any, name: str, value: Any) -> None:
    path = _state_path(ws, name, create=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", delete=False,
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
            stream.flush()
            os.fsync(stream.fileno())
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _process_record_matches(proc: Any, record: dict[str, Any]) -> bool | None:
    expected_created = record.get("created_at")
    if expected_created is None:
        started = str(record.get("started") or "")
        try:
            expected_created = time.mktime(time.strptime(started, "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            return False
    try:
        if abs(proc.create_time() - float(expected_created)) > 3.0:
            return False
        expected_exe = str(record.get("executable") or "")
        if expected_exe:
            actual_exe = str(proc.exe() or "")
            return os.path.normcase(os.path.abspath(actual_exe)) == os.path.normcase(
                os.path.abspath(expected_exe)
            )
        command = shlex.split(str(record.get("command") or ""), posix=False)
        actual = proc.cmdline()
        if not command or not actual:
            return False
        expected_name = Path(command[0].strip('"')).stem.casefold()
        actual_name = Path(actual[0]).stem.casefold()
        expected_args = [part.strip('"').casefold() for part in command[1:]]
        actual_args = [str(part).strip('"').casefold() for part in actual[1:]]
        return expected_name == actual_name and expected_args == actual_args
    except (PermissionError, OSError):
        return None
    except (ValueError, TypeError, AttributeError):
        return False
    except Exception as exc:
        if type(exc).__name__ == "AccessDenied":
            return None
        if type(exc).__name__ == "NoSuchProcess":
            return False
        raise


def _terminate_process_tree(proc: Any, psutil: Any) -> list[Any]:
    try:
        tree = proc.children(recursive=True)
    except psutil.NoSuchProcess:
        tree = []
    except psutil.AccessDenied:
        raise
    targets = [*reversed(tree), proc]
    for target in targets:
        try:
            target.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _, alive = psutil.wait_procs(targets, timeout=2)
    for survivor in alive:
        try:
            survivor.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if alive:
        _, alive = psutil.wait_procs(alive, timeout=2)
    return alive


def _stop_untracked_process(proc: Any) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass


def _process_owner_matches(record: dict[str, Any], psutil: Any) -> bool | None:
    try:
        owner_pid = int(record["owner_pid"])
        expected_created = float(record["owner_created_at"])
    except (KeyError, TypeError, ValueError):
        return None
    try:
        owner = psutil.Process(owner_pid)
        return abs(owner.create_time() - expected_created) <= 3.0
    except psutil.NoSuchProcess:
        return False
    except (psutil.AccessDenied, PermissionError, OSError):
        return None


def shutdown_tracked_processes(ws: Any) -> list[str]:
    """Stop background processes launched by process_tool, including prior runs."""
    try:
        local_records = _load_persistent_records(ws, "processes", "Workspace-Prozessregistrierung")
        local_valid = True
    except ValueError:
        local_records = {}
        local_valid = False
    try:
        global_records = _load_owned_processes(strict=True)
        global_valid = True
    except ValueError:
        global_records = {}
        global_valid = False
    records = {**local_records, **global_records}
    with _TERMINAL_LOCK:
        terminal_ids = [
            session_id for session_id, session in _TERMINAL_SESSIONS.items()
            if str(session.get("workspace_root") or "").casefold() == str(ws.root).casefold()
        ]
    for session_id in terminal_ids:
        _close_terminal_session(session_id, force=True)
    if not records:
        return []
    try:
        import psutil
    except ImportError:
        return []

    stopped: list[str] = []
    remaining: dict[str, Any] = {}
    for process_id, record in records.items():
        try:
            proc = psutil.Process(int(process_id))
            ownership = _process_record_matches(proc, record)
            if ownership is False:
                continue
            if ownership is None:
                remaining[str(process_id)] = record
                continue
            try:
                alive = _terminate_process_tree(proc, psutil)
            except psutil.AccessDenied:
                remaining[str(process_id)] = record
                continue
            if alive:
                remaining[str(process_id)] = record
            else:
                stopped.append(str(process_id))
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, OSError, ValueError, TypeError):
            remaining[str(process_id)] = record

    if local_valid:
        local_remaining = {
            process_id: remaining[process_id]
            for process_id in local_records
            if process_id in remaining
        }
    elif global_valid:
        workspace_root = str(ws.root).casefold()
        local_remaining = {
            process_id: record for process_id, record in remaining.items()
            if str(record.get("workspace_root") or "").casefold() == workspace_root
        }
    else:
        local_remaining = {}
    if local_valid or global_valid:
        _save(ws, "processes", local_remaining)
    if global_valid:
        _save_owned_processes(remaining)
    return stopped


def _rel(ws: Any, path: Path) -> str:
    try:
        return path.relative_to(ws.root).as_posix()
    except (ValueError, AttributeError):
        return str(path)


def _fmt_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return "(keine Eintraege)"
    widths = {c: min(48, max(len(c), *(len(str(r.get(c, ""))) for r in rows)))
              for c in columns}
    head = " | ".join(c.ljust(widths[c]) for c in columns)
    sep = "-+-".join("-" * widths[c] for c in columns)
    body = [" | ".join(str(r.get(c, "")).ljust(widths[c])[:widths[c]]
                       for c in columns) for r in rows]
    return "\n".join([head, sep, *body])


# --------------------------------------------------------------- Dateisystem

_GLOB_MAX_SCAN_ENTRIES = 50_000


def _glob_path_matches(relative: str, pattern: str) -> bool:
    """Match slash-separated glob patterns, with ** spanning path segments."""
    path_parts = relative.split("/") if relative else []
    pattern_parts = pattern.replace("\\", "/").split("/")
    active = {0}

    def close_double_star(states: set[int]) -> set[int]:
        closed = set(states)
        for index in range(len(pattern_parts)):
            if index in closed and pattern_parts[index] == "**":
                closed.add(index + 1)
        return closed

    active = close_double_star(active)
    for part in path_parts:
        next_active: set[int] = set()
        for index in active:
            if index >= len(pattern_parts):
                continue
            token = pattern_parts[index]
            if token == "**":
                next_active.add(index)
            elif fnmatch.fnmatchcase(part, token):
                next_active.add(index + 1)
        active = close_double_star(next_active)
        if not active:
            return False
    return len(pattern_parts) in close_double_star(active)

def glob_files(
    ws: Any, *, pattern: str = "*", path: str = ".", limit: int = 500,
    offset: int = 0, extensions: list[str] | None = None,
    exclude: list[str] | None = None, snapshot: str = "",
) -> tuple[bool, str]:
    """Paginated Glob-Suche mit Dateityp- und Pfadausschluessen."""
    pattern = str(pattern or "*").strip()
    if not pattern:
        return _fail("Glob-Muster darf nicht leer sein.")
    if len(pattern) > 1000 or len(pattern.replace("\\", "/").split("/")) > 128:
        return _fail("Glob-Muster darf hoechstens 1000 Zeichen und 128 Pfadsegmente enthalten.")
    try:
        base = ws.resolve(path)
        if not base.is_dir():
            return _fail(f"Kein Ordner: {path}")
        if isinstance(limit, bool) or not str(limit).isdigit():
            return _fail("limit muss eine Ganzzahl zwischen 1 und 5000 sein.")
        limit = int(limit)
        if not 1 <= limit <= 5000:
            return _fail("limit muss eine Ganzzahl zwischen 1 und 5000 sein.")
        if isinstance(offset, bool) or not str(offset).isdigit():
            return _fail("offset muss eine nichtnegative Ganzzahl sein.")
        offset = int(offset)
        if offset > 100_000_000:
            return _fail("offset darf 100000000 nicht ueberschreiten.")
        if offset and not snapshot:
            return _fail("snapshot_required: Fuer Folgeseiten den Snapshot der ersten Seite mitsenden.")
        if snapshot and not re.fullmatch(r"[0-9a-f]{64}", str(snapshot)):
            return _fail("snapshot muss ein SHA-256-Hash sein.")

        def validate_patterns(values: list[str] | None, label: str) -> list[str]:
            if values is None:
                return []
            if not isinstance(values, list) or len(values) > 100:
                raise ValueError(f"{label} muss eine Liste mit hoechstens 100 Eintraegen sein.")
            result = []
            for raw in values:
                if not isinstance(raw, str) or not raw.strip() or len(raw) > 1000:
                    raise ValueError(f"{label} enthaelt ein ungueltiges Muster.")
                value = raw.strip().replace("\\", "/")
                if value.startswith("/") or any(part == ".." for part in value.split("/")):
                    raise ValueError(f"{label} darf keine absoluten Pfade oder '..' enthalten.")
                result.append(value.casefold())
            return result

        extension_values = validate_patterns(extensions, "extensions")
        if any("/" in ext or "*" in ext or "?" in ext for ext in extension_values):
            return _fail("extensions erwartet Dateiendungen wie '.py' oder 'json'.")
        extension_values = [ext if ext.startswith(".") else f".{ext}" for ext in extension_values]
        exclude_patterns = validate_patterns(exclude, "exclude")
        rows: list[dict[str, Any]] = []
        state_records: list[str] = []
        scanned = 0
        scan_complete = True
        try:
            from tools import IGNORE_DIRS, _is_linklike

            pending_dirs = [base]
            while pending_dirs and scan_complete:
                current_dir = pending_dirs.pop()
                child_dirs: list[Path] = []
                try:
                    entries = os.scandir(current_dir)
                except OSError:
                    state_records.append(f"error:{current_dir.relative_to(base).as_posix()}")
                    scan_complete = False
                    break
                with entries:
                    for entry in entries:
                        scanned += 1
                        if scanned > _GLOB_MAX_SCAN_ENTRIES:
                            scan_complete = False
                            break
                        candidate = Path(entry.path)
                        relative = candidate.relative_to(base).as_posix()
                        if _is_linklike(candidate):
                            continue
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                            stat_result = entry.stat(follow_symlinks=False)
                        except OSError:
                            state_records.append(f"error:{relative}")
                            scan_complete = False
                            break
                        if is_dir:
                            if entry.name not in IGNORE_DIRS:
                                child_dirs.append(candidate)
                            continue
                        if not stat.S_ISREG(stat_result.st_mode):
                            continue
                        folded = relative.casefold()
                        if not _glob_path_matches(relative, pattern):
                            continue
                        if extension_values and candidate.suffix.casefold() not in extension_values:
                            continue
                        if any(fnmatch.fnmatchcase(folded, excluded) for excluded in exclude_patterns):
                            continue
                        state_records.append(
                            f"{relative}\0{stat_result.st_size}\0{stat_result.st_mtime_ns}"
                        )
                        rows.append({"path": _rel(ws, candidate), "bytes": stat_result.st_size})
                pending_dirs.extend(reversed(child_dirs))
        except ImportError as exc:  # pragma: no cover - normal runtime imports tools
            return _fail(f"Workspace-Dateisystemregeln nicht verfuegbar: {exc}")
        rows.sort(key=lambda row: (row["path"].casefold(), row["path"]))
        state = hashlib.sha256()
        state.update(str(base).casefold().encode("utf-8", "replace"))
        state.update(pattern.encode("utf-8", "replace"))
        state.update(repr((extension_values, exclude_patterns)).encode("utf-8", "replace"))
        for record in sorted(state_records, key=lambda value: (value.casefold(), value)):
            state.update(record.encode("utf-8", "replace"))
            state.update(b"\n")
        current_snapshot = state.hexdigest() if scan_complete else ""
        if snapshot and (not scan_complete or current_snapshot != snapshot):
            return _fail("snapshot_changed: Workspace-Dateien oder Scan-Abdeckung haben sich seit der ersten Seite geaendert.")
        total = len(rows)
        candidates = rows[offset:offset + limit]
        # Keep a page bounded by the tool-result budget even when a caller
        # requests the schema maximum. Binary-search the largest renderable
        # prefix so next_offset always points at the first undisplayed row.
        lo, hi = 0, len(candidates)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(_fmt_table(candidates[:mid], ["path", "bytes"])) <= 18_000:
                lo = mid
            else:
                hi = mid - 1
        page = candidates[:lo]
        returned = len(page)
        more = offset + returned < total or not scan_complete
        next_offset = offset + returned if more else "null"
        text = _fmt_table(page, ["path", "bytes"])
        if not scan_complete:
            return _ok(
                f"Scanlimit erreicht ({_GLOB_MAX_SCAN_ENTRIES} Eintraege); "
                f"scan_complete=false; total_observed={total}; snapshot=null; "
                f"offset={offset}; returned_count={returned}; next_offset=null; more=unknown:\n{text}"
            )
        return _ok(
            f"{total} Treffer insgesamt fuer '{pattern}' in '{path}'; snapshot={current_snapshot}; "
            f"offset={offset}; returned_count={returned}; next_offset={next_offset}; "
            f"more={str(more).lower()}:\n{text}"
        )
    except Exception as exc:  # noqa: BLE001 - Tool-Grenze
        return _fail(f"Glob fehlgeschlagen: {type(exc).__name__}: {exc}")


def archive_tool(
    ws: Any, *, action: str = "list", path: str = "", target: str = "",
    max_total_bytes: int = DEFAULT_ARCHIVE_TOTAL_BYTES,
    max_member_bytes: int = DEFAULT_ARCHIVE_MEMBER_BYTES,
    max_entries: int = 10_000, max_compression_ratio: int = 200,
    overwrite: bool = False,
) -> tuple[bool, str]:
    """Create/list/extract ZIP and TAR with bounded, staged extraction."""
    action = str(action or "list").strip().casefold()

    def bounded_int(value: Any, default: int, hard_max: int, label: str) -> int:
        if value is None:
            return default
        if isinstance(value, bool):
            raise ValueError(f"{label} muss eine Ganzzahl sein.")
        parsed = int(value)
        if parsed < 1 or parsed > hard_max:
            raise ValueError(f"{label} muss zwischen 1 und {hard_max} liegen.")
        return parsed

    def safe_member_path(root: Path, raw_name: str) -> tuple[Path, str, bool]:
        normalized = str(raw_name or "").replace("\\", "/")
        relative = PurePosixPath(normalized)
        parts = relative.parts
        reserved_windows_stems = {
            "con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
            *(f"lpt{i}" for i in range(1, 10)),
        }
        if (not normalized or relative.is_absolute() or not parts
                or any(part in {"", ".", ".."} for part in parts)
                or any(":" in part or part.endswith((".", " "))
                       or part.rstrip(" .").split(".", 1)[0].casefold() in reserved_windows_stems
                       for part in parts)
                or "\x00" in normalized):
            raise ValueError(f"Pfadausbruch oder ungültiger Archivpfad: {raw_name}")
        is_dir = normalized.endswith("/") or normalized.endswith("\\")
        destination = root.joinpath(*parts)
        current = root
        for part in parts:
            current = current / part
            if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                raise ValueError(f"Link im Extraktionsziel verweigert: {current}")
        resolved = destination.resolve(strict=False)
        resolved.relative_to(root.resolve())
        return destination, PurePosixPath(*parts).as_posix(), is_dir

    try:
        max_total_bytes = bounded_int(
            max_total_bytes, DEFAULT_ARCHIVE_TOTAL_BYTES, HARD_ARCHIVE_TOTAL_BYTES,
            "max_total_bytes",
        )
        max_member_bytes = bounded_int(
            max_member_bytes, DEFAULT_ARCHIVE_MEMBER_BYTES, HARD_ARCHIVE_MEMBER_BYTES,
            "max_member_bytes",
        )
        max_entries = bounded_int(max_entries, 10_000, HARD_ARCHIVE_ENTRIES, "max_entries")
        max_compression_ratio = bounded_int(
            max_compression_ratio, 200, 1_000, "max_compression_ratio",
        )
        max_member_bytes = min(max_member_bytes, max_total_bytes)
        if not isinstance(overwrite, bool):
            return _fail("overwrite muss ein boolescher Wert sein.")

        if action in {"list", "inspect"}:
            src = ws.resolve(path)
            if not src.is_file():
                return _fail(f"Keine Archivdatei: {path}")
            names: list[str] = []
            count = 0
            if zipfile.is_zipfile(src):
                with zipfile.ZipFile(src) as zf:
                    infos = zf.infolist()
                    if len(infos) > max_entries:
                        return _fail(f"Archiv-Eintragslimit überschritten ({len(infos)} > {max_entries}).")
                    count = len(infos)
                    names = [info.filename for info in infos[:500]]
            elif tarfile.is_tarfile(src):
                with tarfile.open(src) as tf:
                    for index, member in enumerate(tf, 1):
                        if index > max_entries:
                            return _fail(f"Archiv-Eintragslimit überschritten (>{max_entries}).")
                        count = index
                        if index <= 500:
                            names.append(member.name)
            else:
                return _fail("Unbekanntes Archivformat (ZIP oder TAR erwartet).")
            return _ok(f"{_rel(ws, src)}: {count} Eintraege\n"
                       + "\n".join(names[:500]))
        if action in {"create", "pack"}:
            src = ws.resolve(path)
            if not src.exists():
                return _fail(f"Quelle existiert nicht: {path}")
            dst = ws.resolve(target or f"{path}.zip")
            if src == dst or src in dst.parents:
                return _fail("Das Archivziel darf nicht innerhalb der Archivquelle liegen.")
            if dst.exists() and not overwrite:
                return _fail(f"Zielarchiv existiert bereits: {_rel(ws, dst)}")
            if src.is_dir():
                ws._reject_linklike_descendants(src)
                files = [item for item in ws.rglob("*", src) if item.is_file()]
            elif src.is_file():
                files = [src]
            else:
                return _fail(f"Archivquelle ist keine reguläre Datei oder Ordner: {path}")
            if len(files) > max_entries:
                return _fail(f"Archiv-Eintragslimit überschritten ({len(files)} > {max_entries}).")
            total_size = 0
            expected_sizes: dict[str, int] = {}
            for item in files:
                relative = _rel(ws, item)
                size = item.stat().st_size
                if size > max_member_bytes:
                    return _fail(
                        f"Archiv-Größenlimit je Datei überschritten: {relative} ({size} > {max_member_bytes} Bytes)."
                    )
                total_size += size
                if total_size > max_total_bytes:
                    return _fail(
                        f"Archiv-Größenlimit gesamt überschritten ({total_size} > {max_total_bytes} Bytes)."
                    )
                expected_sizes[relative] = size

            staging_dir = dst.parent
            while not staging_dir.exists():
                parent = staging_dir.parent
                if parent == staging_dir:
                    return _fail("Kein vorhandener Staging-Ordner für das Archivziel gefunden.")
                staging_dir = parent
            if not staging_dir.is_dir():
                return _fail(f"Archivziel-Elternpfad ist kein Ordner: {_rel(ws, staging_dir)}")
            suffix = dst.suffix.casefold()
            is_tar = suffix in {".tar", ".gz", ".tgz", ".bz2", ".xz", ".txz"}
            temp_suffix = {
                ".gz": ".tar.gz", ".tgz": ".tar.gz",
                ".bz2": ".tar.bz2", ".xz": ".tar.xz", ".txz": ".tar.xz",
            }.get(suffix, dst.suffix)
            temp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    prefix=f".{dst.name}.", suffix=temp_suffix, dir=staging_dir, delete=False,
                ) as temp_file:
                    temp_path = Path(temp_file.name)
                if is_tar:
                    mode = {
                        ".gz": "w:gz", ".tgz": "w:gz", ".bz2": "w:bz2",
                        ".xz": "w:xz", ".txz": "w:xz",
                    }.get(suffix, "w")
                    with tarfile.open(temp_path, mode) as tf:
                        for item in files:
                            tf.add(item, arcname=_rel(ws, item), recursive=False)
                else:
                    with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        for item in files:
                            zf.write(item, _rel(ws, item))

                actual_sizes: dict[str, int] = {}
                if is_tar:
                    with tarfile.open(temp_path) as tf:
                        members = [member for member in tf if member.isfile()]
                        if len(members) > max_entries:
                            raise ValueError(f"Archiv-Eintragslimit überschritten ({len(members)} > {max_entries}).")
                        actual_sizes = {member.name: member.size for member in members}
                else:
                    with zipfile.ZipFile(temp_path) as zf:
                        infos = zf.infolist()
                        if len(infos) > max_entries:
                            raise ValueError(f"Archiv-Eintragslimit überschritten ({len(infos)} > {max_entries}).")
                        actual_sizes = {info.filename: info.file_size for info in infos if not info.is_dir()}
                actual_total = sum(actual_sizes.values())
                if len(actual_sizes) > max_entries or any(size > max_member_bytes for size in actual_sizes.values()):
                    raise ValueError("Die Quellen haben während der Archivierung die Größen-/Eintragsgrenzen überschritten.")
                if actual_total > max_total_bytes:
                    raise ValueError(
                        f"Archiv-Größenlimit gesamt überschritten ({actual_total} > {max_total_bytes} Bytes)."
                    )
                if actual_sizes != expected_sizes:
                    raise ValueError("Archivquellen haben sich während der Erstellung geändert; Ziel wurde nicht ersetzt.")
                from checkpoints import store_for

                checkpoint_store = store_for(ws.root)
                expected_after = checkpoint_store.fingerprint_path(_rel(ws, temp_path))
                if expected_after is None:
                    raise ValueError("Archivzustand kann nicht sicher geprüft werden; Ziel wurde nicht verändert.")
                checkpoint = checkpoint_store.snapshot_file(
                    _rel(ws, dst), tool="archive_tool",
                    expected_after_sha256=expected_after,
                )
                if not isinstance(checkpoint, dict) or not checkpoint.get("id"):
                    raise ValueError("Wiederherstellungs-Checkpoint fehlgeschlagen; Ziel wurde nicht verändert.")
                dst.parent.mkdir(parents=True, exist_ok=True)
                if overwrite:
                    temp_path.replace(dst)
                else:
                    os.link(temp_path, dst)
                    temp_path.unlink()
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
            return _ok(
                f"Archiv erstellt: {_rel(ws, dst)} ({dst.stat().st_size} Bytes, "
                f"{len(expected_sizes)} Dateien, {total_size} unkomprimierte Bytes)\n"
                f"Checkpoint-ID: {checkpoint['id']}"
            )
        if action in {"extract", "unpack"}:
            src = ws.resolve(path)
            if not src.is_file():
                return _fail(f"Keine Archivdatei: {path}")
            dst = ws.resolve(target or ".")
            root = dst.resolve()
            entries: list[tuple[str, Any, Path, str, int]] = []
            seen_files: set[str] = set()
            seen_dirs: set[str] = set()
            total_size = 0

            def record_entry(kind: str, entry: Any, raw_name: str, size: int) -> None:
                nonlocal total_size
                destination, relative, name_is_dir = safe_member_path(root, raw_name)
                is_dir = kind == "dir" or name_is_dir
                key = relative.casefold()
                if is_dir:
                    if key in seen_files:
                        raise ValueError(f"Archivpfad kollidiert mit Datei: {raw_name}")
                    seen_dirs.add(key)
                    entries.append(("dir", entry, destination, relative, 0))
                    return
                if key in seen_files or key in seen_dirs:
                    raise ValueError(f"Doppelter oder kollidierender Archivpfad: {raw_name}")
                if size < 0 or size > max_member_bytes:
                    raise ValueError(
                        f"Archiv-Größenlimit je Datei überschritten: {raw_name} ({size} > {max_member_bytes} Bytes)."
                    )
                total_size += size
                if total_size > max_total_bytes:
                    raise ValueError(
                        f"Archiv-Größenlimit gesamt überschritten ({total_size} > {max_total_bytes} Bytes)."
                    )
                seen_files.add(key)
                entries.append((kind, entry, destination, relative, size))

            if zipfile.is_zipfile(src):
                with zipfile.ZipFile(src) as zf:
                    infos = zf.infolist()
                    if len(infos) > max_entries:
                        return _fail(f"Archiv-Eintragslimit überschritten ({len(infos)} > {max_entries}).")
                    for info in infos:
                        mode = (info.external_attr >> 16) & 0xFFFF
                        if stat.S_ISLNK(mode):
                            return _fail(f"Link im Archiv verweigert: {info.filename}")
                        ratio = info.file_size / max(1, info.compress_size)
                        if ratio > max_compression_ratio:
                            return _fail(
                                f"Kompressionsrate überschreitet das Limit: {info.filename} "
                                f"({ratio:.1f} > {max_compression_ratio})."
                            )
                        record_entry("dir" if info.is_dir() else "zip", info,
                                     info.filename, info.file_size)
            elif tarfile.is_tarfile(src):
                with tarfile.open(src) as tf:
                    members = []
                    for index, member in enumerate(tf, 1):
                        if index > max_entries:
                            return _fail(f"Archiv-Eintragslimit überschritten (>{max_entries}).")
                        members.append(member)
                    for member in members:
                        if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                            return _fail(f"Link im Archiv verweigert: {member.name}")
                        record_entry("dir" if member.isdir() else "tar", member,
                                     member.name, member.size)
                ratio = total_size / max(1, src.stat().st_size)
                if ratio > max_compression_ratio:
                    return _fail(
                        f"Kompressionsrate überschreitet das Limit: Archiv gesamt "
                        f"({ratio:.1f} > {max_compression_ratio})."
                    )
            else:
                return _fail("Unbekanntes Archivformat.")

            # Preflight target conflicts and links before extracting any data.
            for kind, _entry, out, _relative, _size in entries:
                current = root
                for part in out.relative_to(root).parts:
                    current = current / part
                    if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                        return _fail(f"Link im Extraktionsziel verweigert: {_rel(ws, current)}")
                if out.exists() and kind != "dir" and out.is_dir():
                    return _fail(f"Zielpfad ist ein Ordner: {_rel(ws, out)}")
                if out.exists() and kind == "dir" and not out.is_dir():
                    return _fail(f"Zielpfad ist keine Ordnerdatei: {_rel(ws, out)}")
                if out.exists() and kind != "dir" and not overwrite:
                    return _fail(f"Zieldatei existiert bereits: {_rel(ws, out)}")

            committed: list[tuple[Path, Path | None]] = []
            with tempfile.TemporaryDirectory(prefix=".infliction-archive-", dir=ws.root) as temp_root:
                stage_root = Path(temp_root)
                staged: list[tuple[str, Path, Path]] = []
                for kind, _entry, _out, relative, _size in entries:
                    if kind == "dir":
                        stage_root.joinpath(*PurePosixPath(relative).parts).mkdir(
                            parents=True, exist_ok=True,
                        )
                if zipfile.is_zipfile(src):
                    with zipfile.ZipFile(src) as zf:
                        for kind, entry, out, relative, expected_size in entries:
                            if kind == "dir":
                                continue
                            stage_path = stage_root.joinpath(*PurePosixPath(relative).parts)
                            stage_path.parent.mkdir(parents=True, exist_ok=True)
                            written = 0
                            with zf.open(entry) as input_file, stage_path.open("wb") as output_file:
                                while True:
                                    block = input_file.read(1024 * 1024)
                                    if not block:
                                        break
                                    written += len(block)
                                    if written > max_member_bytes or written > expected_size:
                                        raise ValueError(f"Tatsächliche Dateigröße überschreitet Archivmetadaten: {relative}")
                                    output_file.write(block)
                            if written != expected_size:
                                raise ValueError(f"Archivdateigröße stimmt nicht mit Metadaten überein: {relative}")
                            staged.append((relative, stage_path, out))
                else:
                    with tarfile.open(src) as tf:
                        for kind, entry, out, relative, expected_size in entries:
                            if kind == "dir":
                                continue
                            input_file = tf.extractfile(entry)
                            if input_file is None:
                                raise ValueError(f"Archivdatei kann nicht gelesen werden: {relative}")
                            stage_path = stage_root.joinpath(*PurePosixPath(relative).parts)
                            stage_path.parent.mkdir(parents=True, exist_ok=True)
                            written = 0
                            with input_file, stage_path.open("wb") as output_file:
                                while True:
                                    block = input_file.read(1024 * 1024)
                                    if not block:
                                        break
                                    written += len(block)
                                    if written > max_member_bytes or written > expected_size:
                                        raise ValueError(f"Tatsächliche Dateigröße überschreitet Archivmetadaten: {relative}")
                                    output_file.write(block)
                            if written != expected_size:
                                raise ValueError(f"Archivdateigröße stimmt nicht mit Metadaten überein: {relative}")
                            staged.append((relative, stage_path, out))

                planned_dirs = {root}
                for _kind, _entry, out, _relative, _size in entries:
                    candidate = out if _kind == "dir" else out.parent
                    while candidate == root or root in candidate.parents:
                        planned_dirs.add(candidate)
                        if candidate == root:
                            break
                        candidate = candidate.parent
                missing_dirs = sorted(
                    (directory for directory in planned_dirs if not directory.exists()),
                    key=lambda item: (len(item.parts), str(item).casefold()),
                )
                missing_roots: list[Path] = []
                for directory in missing_dirs:
                    if not any(parent == directory or parent in directory.parents
                               for parent in missing_roots):
                        missing_roots.append(directory)

                from checkpoints import store_for

                checkpoint_store = store_for(ws.root)
                checkpoint_ids: list[str] = []
                checkpoint_specs: list[tuple[Path, Path]] = []
                for directory in missing_roots:
                    relative_dir = directory.relative_to(root)
                    staged_dir = stage_root.joinpath(*relative_dir.parts)
                    checkpoint_specs.append((directory, staged_dir))
                for _relative, stage_path, out in staged:
                    if any(parent == out or parent in out.parents for parent in missing_roots):
                        continue
                    checkpoint_specs.append((out, stage_path))
                for output_path, staged_path in checkpoint_specs:
                    expected_after = checkpoint_store.fingerprint_path(_rel(ws, staged_path))
                    if expected_after is None:
                        return _fail(
                            f"Zielzustand kann nicht sicher geprüft werden: {_rel(ws, output_path)}"
                        )
                    checkpoint = checkpoint_store.snapshot_file(
                        _rel(ws, output_path), tool="archive_tool_extract",
                        expected_after_sha256=expected_after,
                    )
                    if not isinstance(checkpoint, dict) or not checkpoint.get("id"):
                        return _fail(
                            f"Wiederherstellungs-Checkpoint fehlgeschlagen: "
                            f"{_rel(ws, output_path)}; nichts wurde entpackt."
                        )
                    checkpoint_ids.append(str(checkpoint["id"]))

                try:
                    dst.mkdir(parents=True, exist_ok=True)
                    for _kind, _entry, directory, _relative, _size in entries:
                        if _kind == "dir":
                            directory.mkdir(parents=True, exist_ok=True)
                    for relative, stage_path, out in staged:
                        out.parent.mkdir(parents=True, exist_ok=True)
                        if out.exists():
                            backup = stage_root / ("backup-" + hashlib.sha256(relative.encode("utf-8")).hexdigest())
                            shutil.copy2(out, backup)
                            stage_path.replace(out)
                            committed.append((out, backup))
                        else:
                            os.link(stage_path, out)
                            committed.append((out, None))
                except Exception:
                    for out, backup in reversed(committed):
                        try:
                            if backup is not None and backup.exists():
                                backup.replace(out)
                            else:
                                out.unlink(missing_ok=True)
                        except OSError:
                            pass
                    for directory in reversed(missing_dirs):
                        try:
                            directory.rmdir()
                        except OSError:
                            pass
                    raise
            file_count = len(staged)
            checkpoint_note = ""
            if checkpoint_ids:
                visible_ids = ", ".join(checkpoint_ids[:20])
                more = f" (+{len(checkpoint_ids) - 20} weitere)" if len(checkpoint_ids) > 20 else ""
                checkpoint_note = f"\nCheckpoint-IDs: {visible_ids}{more}"
            return _ok(
                f"{file_count} Dateien ({total_size} Bytes) nach {_rel(ws, dst)} entpackt."
                f"{checkpoint_note}"
            )
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Archivfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Archiv-Aktion: {action}")


def temp_tool(
    ws: Any, *, action: str = "list", name: str = "", limit: int = 30,
) -> tuple[bool, str]:
    """Temporaere Arbeitsverzeichnisse im Projekt verwalten."""
    action = str(action or "list").strip().casefold()
    root = ws.resolve(STATE_DIR)
    tmp = ws.resolve(f"{STATE_DIR}/tmp")
    records = _load_persistent_records(ws, "temp", "Temp-Verzeichnisregister")
    try:
        if action in {"list", "get"}:
            rows = [
                {"name": key, "path": str(value.get("path", "")),
                 "created": str(value.get("created", ""))}
                for key, value in sorted(records.items())
            ][:max(1, min(int(limit or 30), 200))]
            return _ok(_fmt_table(rows, ["name", "path", "created"]))
        if action in {"create", "new"}:
            safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name or "")[:48] or "tmp"
            folder = tmp / f"{safe}-{int(time.time() * 1000)}"
            folder.mkdir(parents=True, exist_ok=False)
            records[folder.name] = {
                "path": _rel(ws, folder), "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            _save(ws, "temp", records)
            return _ok(f"Temporaeres Verzeichnis: {_rel(ws, folder)}")
        if action in {"clean", "remove", "delete"}:
            key = Path(name).name
            # Path(".").name ist leer - dann würde tmp / "" der gesamte
            # Temp-Bereich und `rmtree` ihn komplett loeschen.
            if not key or key in {".", ".."} or name.strip() in {".", ".."}:
                return _fail("Fuer clean wird ein konkreter Verzeichnisname benoetigt.")
            folder = tmp / key
            folder.resolve().relative_to(tmp.resolve())
            if folder.is_dir():
                shutil.rmtree(folder)
            records.pop(key, None)
            records.pop(name, None)
            _save(ws, "temp", records)
            return _ok(f"Temporaeres Verzeichnis entfernt: {key}")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Temp-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Temp-Aktion: {action}")


def diff_tool(
    ws: Any, *, path_a: str = "", path_b: str = "", text_a: str = "",
    text_b: str = "", context: int = 3,
) -> tuple[bool, str]:
    """Zeigt einen Unified Diff zweier Dateien oder Textbloecke."""
    try:
        if path_a:
            a = ws.resolve(path_a)
            if not a.is_file():
                return _fail(f"Keine Datei: {path_a}")
            label_a = _rel(ws, a)
            text_a = a.read_text(encoding="utf-8", errors="replace")
        else:
            label_a = "text_a"
        if path_b:
            b = ws.resolve(path_b)
            if not b.is_file():
                return _fail(f"Keine Datei: {path_b}")
            label_b = _rel(ws, b)
            text_b = b.read_text(encoding="utf-8", errors="replace")
        else:
            label_b = "text_b"
        lines = list(difflib.unified_diff(
            text_a.splitlines(keepends=True), text_b.splitlines(keepends=True),
            fromfile=label_a, tofile=label_b, n=max(0, min(int(context or 3), 20)),
        ))
        if not lines:
            return _ok("Keine Unterschiede.")
        return _ok("".join(lines[:4000]))
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Diff fehlgeschlagen: {type(exc).__name__}: {exc}")


def copy_tool(
    ws: Any, *, source: str = "", target: str = "", overwrite: bool = False,
) -> tuple[bool, str]:
    """Kopiert Dateien/Ordner ausschliesslich innerhalb des Projekts."""
    if not source or not target:
        return _fail("source und target werden benoetigt.")
    if not isinstance(overwrite, bool):
        return _fail("overwrite muss ein boolescher Wert sein.")
    checkpoint_id = ""
    stage: Path | None = None
    backup: Path | None = None
    dst: Path | None = None
    try:
        src = ws.resolve(source)
        dst = ws.resolve(target)
        if not src.exists():
            return _fail(f"Quelle existiert nicht: {source}")
        if src == dst or src in dst.parents or dst in src.parents:
            return _fail("Quelle und Ziel dürfen nicht identisch oder ineinander verschachtelt sein.")
        if dst.exists() and not overwrite:
            return _fail(f"Ziel existiert bereits: {target} (overwrite=True um zu ersetzen)")
        source_before = _copy_integrity(src)
        if src.is_dir():
            ws._reject_linklike_descendants(src)
        staging_dir = dst.parent
        while not staging_dir.exists():
            parent = staging_dir.parent
            if parent == staging_dir:
                return _fail("Kein vorhandener Staging-Ordner für das Kopierziel gefunden.")
            staging_dir = parent
        if not staging_dir.is_dir():
            return _fail(f"Kopierziel-Elternpfad ist kein Ordner: {_rel(ws, staging_dir)}")
        stage = staging_dir / f".{dst.name}.copy-{uuid.uuid4().hex}"
        if src.is_dir():
            shutil.copytree(src, stage, symlinks=False)
        else:
            shutil.copy2(src, stage)
        source_after = _copy_integrity(src)
        copied = _copy_integrity(stage)
        if source_before != source_after:
            return _fail("Integritaetspruefung fehlgeschlagen: Quelle wurde waehrend des Kopierens veraendert.")
        if source_before != copied:
            return _fail("Integritaetspruefung fehlgeschlagen: Zielinhalt stimmt nicht mit dem Quellstand ueberein.")
        from checkpoints import store_for

        store = store_for(ws.root)
        expected_after = store.fingerprint_path(_rel(ws, stage))
        if expected_after is None:
            return _fail("Zielzustand kann nicht sicher geprüft werden; Ziel wurde nicht verändert.")
        checkpoint = store.snapshot_file(
            _rel(ws, dst), tool="copy_tool",
            expected_after_sha256=expected_after,
        )
        if not isinstance(checkpoint, dict) or not checkpoint.get("id"):
            return _fail("Wiederherstellungs-Checkpoint fehlgeschlagen; Ziel wurde nicht verändert.")
        checkpoint_id = str(checkpoint["id"])
        dst.parent.mkdir(parents=True, exist_ok=True)
        backup = dst.parent / f".{dst.name}.backup-{uuid.uuid4().hex}"
        if dst.exists():
            dst.replace(backup)
        try:
            stage.replace(dst)
        except Exception:
            if backup.exists() and not dst.exists():
                backup.replace(dst)
            raise
        cleanup_note = ""
        if backup.exists():
            try:
                if backup.is_dir():
                    shutil.rmtree(backup)
                else:
                    backup.unlink()
            except OSError as exc:
                cleanup_note = f" Alte Kopie bleibt unter {_rel(ws, backup)}: {exc}."
        detail = f"SHA-256 {copied['sha256']}"
        if copied["kind"] == "file":
            detail += f"; {copied['bytes']} Bytes"
        else:
            detail += f"; {copied['files']} Dateien; {copied['bytes']} Bytes"
        return _ok(
            f"Kopiert und Integritaet geprueft: {_rel(ws, src)} -> {_rel(ws, dst)} ({detail})"
            f"{cleanup_note}\nCheckpoint-ID: {checkpoint_id}"
        )
    except Exception as exc:  # noqa: BLE001
        if backup is not None and backup.exists() and dst is not None and not dst.exists():
            try:
                backup.replace(dst)
            except OSError:
                pass
        checkpoint_note = f" Checkpoint-ID: {checkpoint_id}." if checkpoint_id else ""
        return _fail(f"Kopieren fehlgeschlagen: {type(exc).__name__}: {exc}.{checkpoint_note}")
    finally:
        if stage is not None:
            try:
                if stage.is_dir():
                    shutil.rmtree(stage)
                else:
                    stage.unlink(missing_ok=True)
            except OSError:
                pass


def _copy_integrity(path: Path) -> dict[str, Any]:
    """Erstellt einen stabilen SHA-256-Fingerabdruck fuer eine Datei oder einen Baum."""
    if path.is_symlink():
        raise ValueError("Symlink-Quellen und -Ziele koennen nicht verifiziert werden.")
    if path.is_file():
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(block)
                digest.update(block)
        return {"kind": "file", "sha256": digest.hexdigest(), "bytes": size}
    if not path.is_dir():
        raise ValueError("Nur regulaere Dateien und Verzeichnisse koennen verifiziert werden.")

    entries: list[dict[str, Any]] = []
    file_count = 0
    total_bytes = 0
    children = sorted(
        path.rglob("*"),
        key=lambda child: (child.relative_to(path).as_posix().casefold(), child.relative_to(path).as_posix()),
    )
    for child in children:
        relative = child.relative_to(path).as_posix()
        if child.is_symlink():
            raise ValueError(f"Link innerhalb des Verzeichnisbaums: {relative}")
        if child.is_dir():
            entries.append({"path": relative, "kind": "directory"})
            continue
        if not child.is_file():
            raise ValueError(f"Nicht regulaere Datei im Verzeichnisbaum: {relative}")
        digest = hashlib.sha256()
        size = 0
        with child.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                size += len(block)
                digest.update(block)
        entries.append({
            "path": relative, "kind": "file", "bytes": size,
            "sha256": digest.hexdigest(),
        })
        file_count += 1
        total_bytes += size
    manifest = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "kind": "directory", "sha256": hashlib.sha256(manifest).hexdigest(),
        "files": file_count, "bytes": total_bytes,
    }


# ------------------------------------------------------------------ Git

def _run(
    argv: list[str], *, cwd: Path, timeout: int = 60,
    input_text: str | None = None,
) -> str:
    proc = subprocess.run(
        argv, cwd=str(cwd), capture_output=True, text=True,
        timeout=max(1, min(int(timeout or 60), 300)), errors="replace",
        input=input_text, shell=False, check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return out.strip() or f"(keine Ausgabe, exit={proc.returncode})\nEXIT={proc.returncode}"


def _run_shell_command(
    argv: list[str], *, ws: Any, cwd: Path, timeout: int = 60,
    input_text: str | None = None, cancel_event: Any | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    return _run_shell_capture(
        argv, ws=ws, cwd=cwd, timeout=timeout, input_text=input_text,
        cancel_event=cancel_event, env=env,
    )


def _run_cmd_script(
    executable: str, script: str, *, ws: Any, cwd: Path, timeout: int,
    input_text: str | None = None, cancel_event: Any | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run one explicit CMD script; pass the raw Windows command line to cmd.exe."""
    if os.name != "nt":
        raise OSError("cmd.exe ist nur unter Windows verfügbar.")
    # cmd.exe has its own /c parser; list2cmdline quoting is for native argv and
    # corrupts CMD metacharacters. /d disables AutoRun, /v:off disables delayed
    # expansion, and /s makes the outer /c quotes predictable.
    command_line = f'"{executable}" /d /v:off /s /c "{script}"'
    return _run_shell_capture(
        command_line, ws=ws, cwd=cwd, timeout=timeout, input_text=input_text,
        cancel_event=cancel_event, env=env,
    )


def _run_shell_capture(
    command: list[str] | str, *, ws: Any, cwd: Path, timeout: int,
    input_text: str | None, cancel_event: Any | None, env: dict[str, str] | None,
    output_encoding: str | dict[str, str] = "utf-8",
) -> dict[str, Any]:
    artifact_dir = ws.resolve(f"{STATE_DIR}/command-runs/{uuid.uuid4().hex}")
    artifact_dir.mkdir(parents=True, exist_ok=False)
    paths = {
        "stdout": artifact_dir / "stdout.log",
        "stderr": artifact_dir / "stderr.log",
    }
    metrics: dict[str, dict[str, Any]] = {
        name: {"total": 0, "stored": 0, "small": bytearray(), "head": bytearray(),
               "tail": bytearray(), "error": ""}
        for name in paths
    }
    process = subprocess.Popen(
        command, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, shell=False, env=env, bufsize=0,
    )

    def drain(name: str, source: Any) -> None:
        state = metrics[name]
        artifact = None
        try:
            artifact = paths[name].open("wb")
        except OSError as exc:
            state["error"] = f"artifact open failed: {type(exc).__name__}: {exc}"
        try:
            while True:
                chunk = source.read(65536)
                if not chunk:
                    break
                state["total"] += len(chunk)
                small = state["small"]
                if len(small) <= MAX_SHELL_PREVIEW_BYTES:
                    small.extend(chunk[:MAX_SHELL_PREVIEW_BYTES + 1 - len(small)])
                head = state["head"]
                if len(head) < 2000:
                    head.extend(chunk[:2000 - len(head)])
                tail = state["tail"]
                tail.extend(chunk)
                if len(tail) > 5000:
                    del tail[:-5000]
                remaining = MAX_SHELL_ARTIFACT_BYTES - int(state["stored"])
                if artifact is not None and remaining > 0:
                    saved = chunk[:remaining]
                    try:
                        artifact.write(saved)
                        artifact.flush()
                        state["stored"] += len(saved)
                    except OSError as exc:
                        state["error"] = f"artifact write failed: {type(exc).__name__}: {exc}"
                        artifact.close()
                        artifact = None
        except Exception as exc:  # noqa: BLE001
            state["error"] = state["error"] or f"stream read failed: {type(exc).__name__}: {exc}"
        finally:
            if artifact is not None:
                artifact.close()

    readers = [
        threading.Thread(target=drain, args=("stdout", process.stdout), daemon=True),
        threading.Thread(target=drain, args=("stderr", process.stderr), daemon=True),
    ]
    for reader in readers:
        reader.start()
    input_writer: threading.Thread | None = None
    if process.stdin is not None:
        if input_text is None:
            process.stdin.close()
        else:
            def feed_stdin() -> None:
                try:
                    process.stdin.write(input_text.encode("utf-8"))
                    process.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
                finally:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass

            input_writer = threading.Thread(target=feed_stdin, daemon=True)
            input_writer.start()

    timeout_value = max(1, min(int(timeout or 60), 300))
    deadline = time.monotonic() + timeout_value
    status = "completed"
    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            status = "cancelled"
            break
        if time.monotonic() >= deadline:
            status = "timeout"
            break
        time.sleep(0.025)
    if status != "completed" and process.poll() is None:
        try:
            from tools import _terminate_process_tree
            _terminate_process_tree(process)
        except Exception:
            process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)
    for reader in readers:
        reader.join(timeout=5)
    if input_writer is not None:
        input_writer.join(timeout=1)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()

    def preview(name: str) -> str:
        state = metrics[name]
        total = int(state["total"])
        small = bytes(state["small"])
        if total <= MAX_SHELL_PREVIEW_BYTES:
            selected = small[:total]
        else:
            head = bytes(state["head"])
            tail = bytes(state["tail"])
            selected = head + (
                f"\n...[{total} output bytes; artifact stores first {state['stored']} bytes]...\n"
            ).encode() + tail
        encoding = output_encoding.get(name, "utf-8") if isinstance(output_encoding, dict) else output_encoding
        if encoding == "auto":
            if selected.startswith(b"\xff\xfe"):
                decoded = selected.decode("utf-16le", "replace")
            elif selected.startswith(b"\xfe\xff"):
                decoded = selected.decode("utf-16be", "replace")
            elif len(selected) >= 8 and selected[:128].count(b"\x00") >= max(2, len(selected[:128]) // 5):
                decoded = selected.decode("utf-16le", "replace")
            else:
                try:
                    decoded = selected.decode("utf-8", "strict")
                except UnicodeDecodeError:
                    decoded = selected.decode("cp1252", "replace")
        else:
            try:
                decoded = selected.decode(encoding, "replace")
            except LookupError:
                decoded = selected.decode("utf-8", "replace")
        return decoded.replace("\r\n", "\n").strip()

    return {
        "status": status, "exit_code": process.returncode,
        "stdout": preview("stdout"), "stderr": preview("stderr"),
        "stdout_path": str(paths["stdout"]), "stderr_path": str(paths["stderr"]),
        "stdout_truncated": metrics["stdout"]["total"] > metrics["stdout"]["stored"],
        "stderr_truncated": metrics["stderr"]["total"] > metrics["stderr"]["stored"],
        "stdout_bytes": metrics["stdout"]["total"],
        "stderr_bytes": metrics["stderr"]["total"],
        "reader_errors": [state["error"] for state in metrics.values() if state["error"]],
    }


def _terminal_read_loop(session_id: str, session: dict[str, Any]) -> None:
    process = session["pty"]
    log_path = Path(session["log_path"])
    while not session["stop_reader"].is_set():
        try:
            chunk = process.read(4096)
        except EOFError:
            break
        except Exception as exc:  # noqa: BLE001
            session["reader_error"] = f"{type(exc).__name__}: {exc}"
            break
        if not chunk:
            if not process.isalive():
                break
            continue
        text = str(chunk)
        data = text.encode("utf-8", "replace")
        with _TERMINAL_LOCK:
            if _TERMINAL_SESSIONS.get(session_id) is not session:
                break
            session["output"].append(text)
            session["buffer_chars"] += len(text)
            while session["buffer_chars"] > MAX_TERMINAL_BUFFER_CHARS and session["output"]:
                removed = session["output"].popleft()
                session["buffer_chars"] -= len(removed)
                session["output_base"] += len(removed)
                session["buffer_truncated"] = True
            try:
                written = int(session["log_bytes"])
                if written + len(data) > MAX_TERMINAL_LOG_BYTES:
                    marker = b"[older terminal output truncated]\n"
                    log_path.write_bytes(marker)
                    session["log_bytes"] = len(marker)
                    session["log_truncated"] = True
                remaining = max(0, MAX_TERMINAL_LOG_BYTES - int(session["log_bytes"]))
                payload = data[-remaining:] if remaining else b""
                if payload:
                    with log_path.open("ab") as log:
                        log.write(payload)
                    session["log_bytes"] += len(payload)
            except OSError as exc:
                session["reader_error"] = f"log write failed: {type(exc).__name__}: {exc}"
            session["changed"].set()
    try:
        session["exit_code"] = process.exitstatus
    except Exception:
        session["exit_code"] = None
    session["alive"] = False
    session["changed"].set()


def _terminal_session_record(
    process: Any, command: str, executable: str, workspace_root: Path,
    folder: Path, log_path: Path,
) -> dict[str, Any]:
    owner_pid = os.getpid()
    owner_created_at = None
    process_created_at = time.time()
    actual_executable = str(Path(executable).resolve())
    try:
        psutil = __import__("psutil")
        owner_created_at = psutil.Process(owner_pid).create_time()
        child = psutil.Process(int(process.pid))
        process_created_at = child.create_time()
        actual_executable = str(Path(child.exe()).resolve())
    except Exception:
        pass
    return {
        "command": command[:500], "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(process_created_at)),
        "created_at": process_created_at, "executable": actual_executable,
        "log": log_path.name, "log_path": str(log_path.resolve()),
        "workspace_root": str(workspace_root), "cwd": str(folder), "owner_pid": owner_pid,
        "owner_created_at": owner_created_at, "kind": "pty",
    }


def _close_terminal_session(session_id: str, *, force: bool = True) -> bool:
    with _TERMINAL_LOCK:
        session = _TERMINAL_SESSIONS.pop(str(session_id), None)
    if session is None:
        return True
    session["stop_reader"].set()
    try:
        session["pty"].close(force=force)
    except Exception as exc:  # noqa: BLE001
        session["reader_error"] = f"close failed: {type(exc).__name__}: {exc}"
    reader = session.get("reader")
    if reader is not None and reader is not threading.current_thread():
        reader.join(timeout=2)
    try:
        return not bool(session["pty"].isalive())
    except Exception:
        return True


def _terminal_result(session_id: str, session: dict[str, Any], offset: int, limit: int) -> dict[str, Any]:
    with _TERMINAL_LOCK:
        base = int(session["output_base"])
        end = base + int(session["buffer_chars"])
        requested = max(0, int(offset))
        actual = max(base, min(requested, end))
        all_text = "".join(session["output"])
        start_index = actual - base
        output = all_text[start_index:start_index + limit]
        next_offset = actual + len(output)
        session["changed"].clear()
        alive = bool(session["alive"] and session["pty"].isalive())
        if not alive:
            session["alive"] = False
            try:
                session["exit_code"] = session["pty"].exitstatus
            except Exception:
                pass
        return {
            "session_id": str(session_id), "alive": alive,
            "exit_code": session.get("exit_code"), "offset": actual,
            "next_offset": next_offset, "more": next_offset < end,
            "dropped_before_offset": max(0, base - requested),
            "output": output,
            "output_truncated": bool(session.get("log_truncated") or session.get("buffer_truncated")),
            "log_path": str(session["log_path"]),
            "reader_error": str(session.get("reader_error") or ""),
        }


def git_tool(
    ws: Any, *, action: str = "status", path: str = ".", message: str = "",
    branch: str = "", target: str = "", files: str = "", limit: int = 100,
    confirm: bool = False, extra: str = "",
) -> tuple[bool, str]:
    """Git/GitHub-Befehle - mutierende Aktionen brauchen confirm=True."""
    action = str(action or "status").strip().casefold().replace("-", "_")
    if action not in GIT_ACTIONS and action not in GH_ACTIONS:
        return _fail(f"Unbekannte Git-Aktion: {action}")
    try:
        cwd = ws.resolve(path)
        if not cwd.is_dir():
            return _fail(f"Kein Ordner: {path}")
        if action in GH_MUTATING and not confirm:
            return _fail(
                f"GitHub-Aktion '{action}' ist mutierend. Wiederhole mit "
                "confirm=True, nachdem die Aenderung geprueft wurde."
            )
        if action in GH_ACTIONS:
            gh = shutil.which("gh")
            if not gh:
                return _fail("GitHub CLI 'gh' ist nicht installiert.")
            mapping = {
                "pr_list": ["pr", "list"], "pr_view": ["pr", "view"],
                "pr_create": ["pr", "create"], "pr_review": ["pr", "review"],
                "issue_list": ["issue", "list"], "issue_create": ["issue", "create"],
                "issue_close": ["issue", "close"], "actions": ["run", "list"],
                "repo_view": ["repo", "view"],
            }
            if action in {"pr_create", "issue_create"} and not message:
                return _fail("Fuer pr_create/issue_create wird 'message' benoetigt.")
            argv = [gh, *mapping[action]]
            if message:
                argv += ["--title", message[:200]] if action == "pr_create" else ["--body", message[:4000]]
            if target:
                argv += ["--web"] if target == "web" else [target]
            if extra:
                argv += _extra_args(extra)
            return _ok(_run(argv, cwd=cwd))
        # `git branch <name>` legt eine Branch an, `git branch -D <name>`
        # loescht sie. Nur `git branch -a` ist rein lesend.
        mutating = action in {
            "init", "clone", "add", "commit", "checkout", "switch", "merge",
            "reset", "stash", "worktree", "tag", "fetch", "pull", "push",
        } or (action == "branch" and bool(branch)) \
            or (action == "notes" and bool(message))
        if mutating and not confirm:
            return _fail(
                f"Git-Aktion '{action}' ist mutierend. Wiederhole mit confirm=True, "
                "nachdem die Aenderung geprueft wurde."
            )
        argv = ["git"]
        if action == "status":
            argv += ["status", "--short", "--branch"]
        elif action == "diff":
            argv += ["diff", "--no-color", "--stat" if target == "stat" else "--"]
            if files:
                argv += files.split()
        elif action == "log":
            argv += ["log", "--oneline", "--decorate", "-n", str(max(1, min(int(limit or 100), 500)))]
        elif action == "branch":
            argv += ["branch", "-a"] if not branch else (["branch", "-D", branch] if target == "delete" else ["branch", branch])
        elif action == "show":
            argv += ["show", "--stat", "--no-color", target or "HEAD"]
        elif action == "blame":
            argv += ["blame", "--", target] if target else ["blame", "HEAD"]
        elif action == "remote":
            argv += ["remote", "-v"]
        elif action == "init":
            argv += ["init"]
        elif action == "clone":
            if not target:
                return _fail("Fuer clone wird 'target' (URL) benoetigt.")
            argv += ["clone", target, str(cwd)]
            cwd = cwd.parent
        elif action == "add":
            argv += ["add", "--", *(files.split() if files else ["."])]
        elif action == "commit":
            if not message:
                return _fail("Fuer commit wird 'message' benoetigt.")
            argv += ["commit", "-m", message[:4000]]
        elif action in {"checkout", "switch"}:
            if not branch:
                return _fail(f"Fuer {action} wird 'branch' benoetigt.")
            argv += [action, branch]
        elif action == "merge":
            if not branch:
                return _fail("Fuer merge wird 'branch' benoetigt.")
            argv += ["merge", branch, "--no-edit"]
        elif action == "reset":
            argv += ["reset", "--hard" if target == "hard" else "--mixed", "HEAD"]
        elif action == "stash":
            argv += ["stash", "push" if not target else target, "-m", message[:200] or "infliction"]
        elif action == "worktree":
            argv += ["worktree", "list"] if not target else ["worktree", "add", target, branch or "HEAD"]
        elif action == "tag":
            argv += ["tag", "-l"] if not target else ["tag", target]
        elif action in {"fetch", "pull", "push"}:
            argv += [action]
            if target:
                argv.append(target)
            if branch:
                argv.append(branch)
        elif action == "notes":
            argv += ["notes", "show"] if not message else ["notes", "add", "-m", message[:2000], target or "HEAD"]
        elif action == "release_notes":
            argv += ["log", "--oneline", "--no-merges", "-n", str(max(1, min(int(limit or 100), 500)))]
        if extra:
            argv += _extra_args(extra)
        result = _run(argv, cwd=cwd)
        if action == "release_notes":
            result = "Release-Noten (Rohhistorie, vor der Veroeffentlichung pruefen):\n" + result
        return _ok(result)
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Git-Fehler: {type(exc).__name__}: {exc}")


def _extra_args(extra: str) -> list[str]:
    if SHELL_META.search(extra):
        raise ValueError("Zusaetzliche Argumente enthalten Shell-Metazeichen.")
    try:
        parts = shlex.split(extra, posix=True)
    except ValueError as exc:
        raise ValueError(f"Ungueltige Argumente: {exc}") from exc
    if any(p.startswith("-") is False and len(p) > 400 for p in parts):
        raise ValueError("Argument zu lang.")
    return [p for p in parts if not SHELL_META.search(p)][:40]


# ------------------------------------------------------ Shell und Prozesse

def shell_tool(
    ws: Any, *, command: str = "", cwd: str = ".", timeout: int = 30,
    allow_listener: bool = False, stdin_text: str | None = None,
    argv: list[str] | None = None, context: Any | None = None,
    venv_path: str = "",
) -> tuple[bool, str]:
    """Fuehrt ein allowlistiertes Programm mit argv ohne implizite Shell aus."""
    command = str(command or "").strip()
    if stdin_text is not None and (not isinstance(stdin_text, str) or len(stdin_text) > 1_000_000):
        return _fail("stdin_text muss Text mit maximal 1000000 Zeichen sein.")
    if argv is not None and command:
        return _fail("Nutze entweder command oder argv, nicht beides.")
    if argv is None and not command:
        return _fail("Leeres Kommando.")
    if argv is not None:
        if (not isinstance(argv, list) or not argv or len(argv) > 128
                or any(not isinstance(item, str) for item in argv)):
            return _fail("argv muss eine Liste aus 1 bis 128 Textargumenten sein.")
        if any("\x00" in item or len(item) > 8192 for item in argv):
            return _fail("argv enthaelt ein NUL-Zeichen oder ein Argument ueber 8192 Zeichen.")
        if sum(len(item) for item in argv) > 32768:
            return _fail("argv ueberschreitet 32768 Zeichen.")
        parts = list(argv)
        display_command = subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)
    else:
        display_command = command
        if not command:
            return _fail("Leeres Kommando.")
        if SHELL_META.search(command):
            return _fail("Shell-Metazeichen sind nicht erlaubt; nutze argv fuer Argumente mit Sonderzeichen.")
        try:
            parts = shlex.split(command, posix=(os.name != "nt"))
            if os.name == "nt":
                parts = [p.strip('"').strip("'") for p in parts]
        except ValueError as exc:
            return _fail(f"Kommando konnte nicht zerlegt werden: {exc}")
    if not parts:
        return _fail("Leeres Kommando.")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
        return _fail("timeout muss eine ganze Zahl zwischen 1 und 300 Sekunden sein.")
    if LISTENER_HINTS.search(display_command) and not allow_listener:
        return _fail(
            "Listener-/Serverstart erkannt. Fuer einen Entwicklungsserver ist "
            "allow_listener=True und eine ausdrueckliche Freigabe noetig."
        )
    program = Path(parts[0]).name.casefold()
    # Windows fuehrt allowlistierte Programme mit Endung aus (node.exe,
    # npm.cmd, git.exe). Die Endung gehoert nicht zum Allowlist-Namen; nur
    # der Basisname wird geprueft (Runde 21).
    if Path(program).suffix in {".exe", ".cmd", ".bat", ".com", ".ps1"}:
        program = Path(program).stem
    if program in {"dir", "list_dir"}:
        if len(parts) > 2:
            return _fail(
                "`dir` unterstützt über shell_tool nur einen optionalen Pfad. "
                "Für Tiefen- oder Hidden-Optionen rufe das list_dir-Werkzeug direkt auf."
            )
        try:
            from tools import run_tool
            list_path = parts[1] if len(parts) == 2 else cwd
            ok, output = run_tool(ws, "list_dir", {"path": list_path})
            return (bool(ok), f"$ {command}\n{output}")
        except Exception as exc:  # noqa: BLE001
            return _fail(f"Verzeichnisliste fehlgeschlagen: {type(exc).__name__}: {exc}")
    cmd_script: str | None = None
    if program == "cmd":
        if os.name != "nt":
            return _fail("cmd.exe ist nur unter Windows verfügbar.")
        if argv is None:
            return _fail("Für CMD nutze argv=[\"cmd.exe\", \"/c\", \"<Befehl>\"], damit CMD-Quoting eindeutig bleibt.")
        raw_args = parts[1:]
        if not raw_args or raw_args[-1].casefold() == "/k":
            return _fail("CMD benötigt /c und unterstützt keine dauerhaft offene /k-Sitzung.")
        try:
            command_index = next(i for i, item in enumerate(raw_args) if item.casefold() == "/c")
        except StopIteration:
            return _fail("CMD benötigt /c; interaktive /k-Aufrufe sind nicht unterstützt.")
        if command_index != len(raw_args) - 2:
            return _fail("CMD argv muss vor /c nur /s enthalten und danach genau ein Befehlsargument.")
        flags = [item.casefold() for item in raw_args[:command_index]]
        if any(item not in {"/s", "/d", "/v:off"} for item in flags):
            return _fail("CMD akzeptiert vor /c nur /d, /s und /v:off.")
        cmd_script = raw_args[-1]
    if program not in SHELL_ALLOW:
        if program == "run_tests":
            return _fail(
                "run_tests ist ein eigenes Infliction-Werkzeug und kein Shell-Befehl. "
                "Rufe das run_tests-Werkzeug mit dem Projekt-Testpfad auf."
            )
        return _fail(
            f"Kommando '{parts[0]}' ist nicht freigegeben. Erlaubt: "
            + ", ".join(sorted(SHELL_ALLOW))
        )
    try:
        folder = ws.resolve(cwd)
        if not folder.is_dir():
            return _fail(f"Kein Arbeitsordner: {cwd}")
        environment = _workspace_environment(ws, venv_path)
        resolved = _workspace_executable(ws, parts[0], venv_path)
        if not resolved:
            resolved = shutil.which(parts[0]) or shutil.which(program)
        if resolved is None:
            if os.name == "nt" and program in {"ls", "cat", "pwd", "find", "grep"}:
                native = {
                    "ls": "list_dir oder glob_files",
                    "cat": "read_file",
                    "pwd": "den Projektpfad aus dem Toolkontext verwenden",
                    "find": "glob_files",
                    "grep": "grep",
                }[program]
                return _fail(
                    f"'{parts[0]}' ist in dieser Windows-Umgebung nicht installiert. "
                    f"Nutze stattdessen das Infliction-Werkzeug {native}; "
                    "versuche nicht denselben Unix-Befehl erneut."
                )
            return _fail(
                f"Programm '{parts[0]}' wurde auf diesem System nicht gefunden. "
                "Pruefe die verfuegbare Runtime oder nutze das passende Infliction-Werkzeug."
            )
        started = time.time()
        cancel_event = getattr(context, "cancel_event", None) or threading.Event()
        if cmd_script is not None:
            capture = _run_cmd_script(
                resolved, cmd_script, ws=ws, cwd=folder, timeout=timeout,
                input_text=stdin_text,
                cancel_event=cancel_event,
                env=environment,
            )
        else:
            capture = _run_shell_command(
                [resolved, *parts[1:]], ws=ws, cwd=folder, timeout=timeout,
                input_text=stdin_text,
                cancel_event=cancel_event,
                env=environment,
            )
        exit_code = capture["exit_code"]
        stdout = capture["stdout"] or "(keine Ausgabe)"
        stderr = capture["stderr"] or "(keine Ausgabe)"
        status = str(capture["status"])
        status_text = {
            "timeout": f"\nZeitlimit von {timeout}s ueberschritten; STATUS=TIMEOUT",
            "cancelled": "\nBefehl abgebrochen; Prozessbaum wurde beendet; STATUS=CANCELLED",
        }.get(status, "")
        truncation = (
            f"\nOUTPUT_TRUNCATED stdout={str(capture['stdout_truncated']).lower()} "
            f"stderr={str(capture['stderr_truncated']).lower()}"
        )
        artifacts = (
            f"\nstdout_artifact={_rel(ws, Path(capture['stdout_path']))}"
            f"\nstderr_artifact={_rel(ws, Path(capture['stderr_path']))}"
        )
        byte_counts = (
            f"\nOUTPUT_BYTES stdout={capture['stdout_bytes']} stderr={capture['stderr_bytes']}"
        )
        reader_errors = (
            "\nOUTPUT_READER_ERRORS=" + "; ".join(capture["reader_errors"])
            if capture["reader_errors"] else ""
        )
        result = (
            f"$ {display_command}{status_text}\nSTDOUT:\n{stdout}\n"
            f"STDERR:\n{stderr}{truncation}{byte_counts}{artifacts}"
            f"{reader_errors}\nEXIT={exit_code}\nDAUER={time.time() - started:.1f}s"
        )
        succeeded = status == "completed" and exit_code == 0 and not capture["reader_errors"]
        if not succeeded:
            raw_output = "\n".join(
                part for part in (capture.get("stdout") or "", capture.get("stderr") or "")
                if part and part != "(keine Ausgabe)"
            )
            outcome = status if status in {"timeout", "cancelled"} else (
                "exit" if exit_code not in {None, 0} else "capture_failed"
            )
            context_report = format_runtime_failure_context(
                system=program, action="shell", workspace_root=ws.root, cwd=folder,
                executable=resolved, arguments=parts[1:], exit_code=exit_code,
                timeout=timeout, elapsed_seconds=time.time() - started,
                output=raw_output, outcome=outcome,
                input_context={
                    "cwd": _rel(ws, folder), "stdin_characters": len(stdin_text or ""),
                },
                output_truncated=bool(
                    capture.get("stdout_truncated") or capture.get("stderr_truncated")
                ),
            )
            available = max(0, MAX_RESULT - len(context_report) - 2)
            if len(result) > available:
                result = "[Ausgabevorschau gekuerzt; vollstaendige stdout/stderr liegen in den Artefakten.]\n" + result[-available:]
            result = result[-available:] + "\n" + context_report
        return _ok(result) if succeeded else _fail(result)
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        output = (stdout + stderr).strip()
        return _fail(
            f"Zeitlimit von {timeout}s ueberschritten: {display_command}"
            + (f"\n{output[-4000:]}" if output else "")
        )
    except Exception as exc:  # noqa: BLE001
        try:
            from tools import ToolProcessCancelled
        except ImportError:
            ToolProcessCancelled = ()  # type: ignore[assignment,misc]
        if isinstance(exc, ToolProcessCancelled):
            output = ((getattr(exc, "stdout", "") or "")
                      + (getattr(exc, "stderr", "") or "")).strip()
            return _fail(
                f"Befehl abgebrochen; Prozessbaum wurde beendet: {display_command}"
                + (f"\n{output[-4000:]}" if output else "")
            )
        return _fail(f"Shellfehler: {type(exc).__name__}: {exc}")


def process_tool(
    ws: Any, *, action: str = "list", command: str = "", process_id: str = "",
    allow_listener: bool = False, argv: list[str] | None = None, cwd: str = ".",
    input_text: str = "", offset: int = 0, limit: int = 12000,
    rows: int = 24, cols: int = 80, wait_ms: int = 0,
    venv_path: str = "",
) -> tuple[bool, str]:
    """Prozesse auflisten und freigegebene Hintergrundprozesse verwalten."""
    action = str(action or "list").strip().casefold()
    try:
        local_records = _load_persistent_records(ws, "processes", "Workspace-Prozessregistrierung")
        global_records = _load_owned_processes(strict=True)
    except ValueError as exc:
        return _fail(str(exc))
    records = {**local_records, **global_records}
    try:
        if action in {"terminal_start", "pty_start", "interactive_start"}:
            if os.name != "nt":
                return _fail("ConPTY-Sitzungen sind in dieser Windows-Version nur unter Windows verfügbar.")
            if argv is not None and command:
                return _fail("Nutze entweder command oder argv, nicht beides.")
            if argv is None:
                if not command:
                    return _fail("Für terminal_start wird command oder argv benötigt.")
                if SHELL_META.search(command):
                    return _fail("Shell-Metazeichen brauchen die explizite argv-Form.")
                parts = shlex.split(command, posix=False)
                parts = [part.strip('"').strip("'") for part in parts]
            else:
                if (not isinstance(argv, list) or not argv or len(argv) > 128
                        or any(not isinstance(item, str) for item in argv)):
                    return _fail("argv muss 1 bis 128 Textargumente enthalten.")
                if any("\x00" in item or len(item) > 8192 for item in argv):
                    return _fail("argv enthält ein NUL-Zeichen oder ein Argument über 8192 Zeichen.")
                if sum(len(item) for item in argv) > 32768:
                    return _fail("argv überschreitet 32768 Zeichen.")
                parts = list(argv)
            if not parts or not parts[0].strip():
                return _fail("Leeres Terminalkommando.")
            program = Path(parts[0]).name.casefold()
            if Path(program).suffix in {".exe", ".cmd", ".bat", ".com", ".ps1"}:
                program = Path(program).stem
            if program not in SHELL_ALLOW:
                return _fail(
                    f"Programm '{parts[0]}' ist nicht freigegeben. Erlaubt: "
                    + ", ".join(sorted(SHELL_ALLOW))
                )
            display_command = subprocess.list2cmdline(parts)
            if LISTENER_HINTS.search(display_command) and not allow_listener:
                return _fail("Listener-Start braucht allow_listener=True und Freigabe.")
            if (isinstance(rows, bool) or not isinstance(rows, int) or not 5 <= rows <= 120
                    or isinstance(cols, bool) or not isinstance(cols, int) or not 20 <= cols <= 300):
                return _fail("Terminalgröße: rows 5–120, cols 20–300.")
            try:
                folder = ws.resolve(cwd)
            except Exception as exc:
                return _fail(f"Terminal-Arbeitsordner ungueltig: {exc}")
            if not folder.is_dir():
                return _fail(f"Kein Arbeitsordner: {cwd}")
            try:
                from winpty import Backend, PtyProcess
            except ImportError:
                return _fail(
                    "Interaktives Terminal benötigt pywinpty; installiere "
                    "requirements-terminal.txt."
                )
            try:
                env = _workspace_environment(ws, venv_path)
                executable = _workspace_executable(ws, parts[0], venv_path)
            except (OSError, ValueError) as exc:
                return _fail(f"Virtuelles Environment ungueltig: {exc}")
            executable = executable or shutil.which(parts[0]) or parts[0]
            try:
                terminal = PtyProcess.spawn(
                    [executable, *parts[1:]], cwd=str(folder), env=env,
                    dimensions=(rows, cols), backend=Backend.ConPTY,
                )
            except Exception as exc:  # noqa: BLE001
                return _fail(f"ConPTY konnte nicht gestartet werden: {type(exc).__name__}: {exc}")
            session_id = str(int(terminal.pid))
            log_dir = _state_path(ws, "processes", create=True).parent
            log_path = log_dir / f"terminal-{session_id}.log"
            log_path.write_bytes(b"")
            session: dict[str, Any] = {
                "pty": terminal, "output": deque(), "buffer_chars": 0,
                "output_base": 0, "log_bytes": 0, "log_truncated": False,
                "buffer_truncated": False,
                "log_path": str(log_path), "alive": True, "exit_code": None,
                "reader_error": "", "changed": threading.Event(),
                "stop_reader": threading.Event(), "workspace_root": str(ws.root),
            }
            record = _terminal_session_record(
                terminal, display_command, executable, ws.root, folder, log_path,
            )
            with _TERMINAL_LOCK:
                _TERMINAL_SESSIONS[session_id] = session
            reader = threading.Thread(
                target=_terminal_read_loop, args=(session_id, session),
                name=f"Infliction-PTY-{session_id}", daemon=True,
            )
            session["reader"] = reader
            reader.start()
            records[session_id] = record
            try:
                _save_owned_processes(records)
                local_records[session_id] = record
                _save(ws, "processes", local_records)
            except Exception:
                _close_terminal_session(session_id, force=True)
                raise
            return _ok(json.dumps({
                "session_id": session_id, "status": "running",
                "cwd": _rel(ws, folder), "rows": rows, "cols": cols,
                "log_path": _rel(ws, log_path),
            }, ensure_ascii=False))
        if action in {"terminal_list", "pty_list"}:
            sessions = []
            for key, record in sorted(records.items()):
                if (record.get("kind") != "pty"
                        or str(record.get("workspace_root") or "").casefold()
                        != str(ws.root).casefold()):
                    continue
                with _TERMINAL_LOCK:
                    session = _TERMINAL_SESSIONS.get(key)
                sessions.append({
                    "session_id": key,
                    "status": "running" if session and session.get("alive") else "ended",
                    "command": str(record.get("command") or ""),
                    "cwd": str(record.get("cwd") or record.get("workspace_root") or ""),
                    "log_path": str(record.get("log_path") or ""),
                })
            return _ok(json.dumps({"sessions": sessions}, ensure_ascii=False))
        if action in {"terminal_read", "pty_read"}:
            with _TERMINAL_LOCK:
                session = _TERMINAL_SESSIONS.get(str(process_id))
            if session is None:
                return _fail(f"Keine aktive Terminal-Sitzung: {process_id}")
            if (isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
                    or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 3000
                    or isinstance(wait_ms, bool) or not isinstance(wait_ms, int) or not 0 <= wait_ms <= 2000):
                return _fail("terminal_read benötigt offset ≥ 0, limit 1–3000 und wait_ms 0–2000.")
            if wait_ms:
                session["changed"].wait(wait_ms / 1000)
            return _ok(json.dumps(
                _terminal_result(process_id, session, offset, limit), ensure_ascii=False,
            ))
        if action in {"terminal_write", "pty_write"}:
            with _TERMINAL_LOCK:
                session = _TERMINAL_SESSIONS.get(str(process_id))
            if session is None:
                return _fail(f"Keine aktive Terminal-Sitzung: {process_id}")
            if not isinstance(input_text, str) or not input_text or len(input_text) > 8000:
                return _fail("input_text muss 1–8000 Zeichen enthalten.")
            if not session["pty"].isalive():
                return _fail("Terminalprozess ist bereits beendet.")
            written = session["pty"].write(input_text)
            return _ok(json.dumps({
                "session_id": str(process_id), "written": int(written),
            }, ensure_ascii=False))
        if action in {"terminal_resize", "pty_resize"}:
            with _TERMINAL_LOCK:
                session = _TERMINAL_SESSIONS.get(str(process_id))
            if session is None:
                return _fail(f"Keine aktive Terminal-Sitzung: {process_id}")
            if (isinstance(rows, bool) or not isinstance(rows, int) or not 5 <= rows <= 120
                    or isinstance(cols, bool) or not isinstance(cols, int) or not 20 <= cols <= 300):
                return _fail("Terminalgröße: rows 5–120, cols 20–300.")
            session["pty"].setwinsize(rows, cols)
            return _ok(json.dumps({"session_id": str(process_id), "rows": rows, "cols": cols}))
        if action in {"terminal_close", "pty_close"}:
            if not process_id or process_id not in records or records[process_id].get("kind") != "pty":
                return _fail(f"Unbekannte Terminal-Sitzung: {process_id}")
            with _TERMINAL_LOCK:
                in_memory_session = process_id in _TERMINAL_SESSIONS
            if not in_memory_session:
                return process_tool(ws, action="stop", process_id=process_id)
            stopped = _close_terminal_session(process_id, force=True)
            global_records = _load_owned_processes()
            global_records.pop(process_id, None)
            local_records.pop(process_id, None)
            _save_owned_processes(global_records)
            _save(ws, "processes", local_records)
            if not stopped:
                return _fail(f"Terminalprozess {process_id} blieb nach dem Schließen aktiv.")
            return _ok(f"Terminal-Sitzung {process_id} geschlossen.")
        if action in {"list", "ps"}:
            if os.name == "nt":
                out = _run(["tasklist", "/FO", "CSV", "/NH"], cwd=ws.root, timeout=20)
            else:
                out = _run(["ps", "-eo", "pid,comm,etime"], cwd=ws.root, timeout=20)
            tracked = _fmt_table(
                [{"id": key, "command": str(v.get("command", "")),
                  "started": str(v.get("started", ""))}
                 for key, v in sorted(records.items())],
                ["id", "command", "started"],
            )
            return _ok(f"Verfolgte Prozesse:\n{tracked}\n\nSystemprozesse:\n{out[:12000]}")
        if action == "monitor":
            try:
                psutil = __import__("psutil")
            except ImportError:
                return _fail("Prozessüberwachung benötigt psutil.")
            monitored: list[dict[str, str]] = []
            for tracked_id, record in sorted(records.items()):
                exit_text = str(record["exit_code"]) if "exit_code" in record else "nicht erfasst"
                try:
                    proc = psutil.Process(int(tracked_id))
                except psutil.NoSuchProcess:
                    monitored.append({
                        "id": tracked_id, "status": "beendet",
                        "kindprozesse": "—", "kommando": str(record.get("command", "")),
                        "exit_code": exit_text,
                    })
                    continue
                except (ValueError, TypeError):
                    monitored.append({
                        "id": tracked_id, "status": "PID ungültig",
                        "kindprozesse": "—", "kommando": str(record.get("command", "")),
                        "exit_code": exit_text,
                    })
                    continue
                ownership = _process_record_matches(proc, record)
                if ownership is False:
                    status = "PID wiederverwendet; nicht Infliction"
                    descendants = "nicht geprüft"
                    children = []
                elif ownership is None:
                    status = "Identität nicht verifizierbar"
                    descendants = "nicht geprüft"
                    children = []
                else:
                    owner_matches = _process_owner_matches(record, psutil)
                    status = "verwaist" if owner_matches is False else (
                        "läuft" if owner_matches is True else "läuft; Besitzer unbekannt"
                    )
                    try:
                        children = proc.children(recursive=True)
                        descendants = ", ".join(
                            f"{child.pid}:{child.name()}" for child in children
                        ) or "keine"
                    except psutil.NoSuchProcess:
                        children = []
                        descendants = "bereits beendet"
                    except (psutil.AccessDenied, PermissionError, OSError):
                        children = None
                        descendants = "nicht prüfbar"
                measured = [proc, *(children or [])]
                cpu_seconds = 0.0
                memory_bytes = 0
                cpu_complete = children is not None
                memory_complete = children is not None
                for measured_proc in measured:
                    try:
                        times = measured_proc.cpu_times()
                        cpu_seconds += float(times.user) + float(times.system)
                    except (psutil.AccessDenied, psutil.NoSuchProcess, PermissionError, OSError, AttributeError):
                        cpu_complete = False
                    try:
                        memory_bytes += int(measured_proc.memory_info().rss)
                    except (psutil.AccessDenied, psutil.NoSuchProcess, PermissionError, OSError, AttributeError):
                        memory_complete = False
                try:
                    elapsed = max(0.0, time.time() - float(proc.create_time()))
                    average_cpu = cpu_seconds / elapsed * 100 if elapsed > 0 else 0.0
                    runtime = f"{int(elapsed // 3600)}h {int(elapsed % 3600 // 60)}m"
                    cpu_text = f"{average_cpu:.1f}% Ø" + ("" if cpu_complete else " (teilweise)")
                    memory_text = f"{memory_bytes / (1024 * 1024):.1f} MiB" + (
                        "" if memory_complete else " (teilweise)"
                    )
                except (psutil.AccessDenied, psutil.NoSuchProcess, PermissionError, OSError, ValueError):
                    runtime, cpu_text, memory_text = "nicht prüfbar", "nicht prüfbar", "nicht prüfbar"
                monitored.append({
                    "id": tracked_id, "status": status, "kindprozesse": descendants,
                    "kommando": str(record.get("command", "")), "cpu": cpu_text,
                    "ram": memory_text, "laufzeit": runtime,
                    "exit_code": exit_text if "exit_code" in record else "läuft",
                })
                WORKER_MEMORY_MONITOR.record_external(
                    f"process:{tracked_id}", kind="process",
                    label=str(record.get("command", "")),
                    pid=int(tracked_id), rss_bytes=memory_bytes,
                    complete=memory_complete,
                )
            return _ok("Prozessüberwachung:\n" + _fmt_table(
                monitored, ["id", "status", "kindprozesse", "cpu", "ram", "laufzeit",
                            "exit_code", "kommando"],
            ))
        if action in {"start", "run"}:
            if argv is not None and command:
                return _fail("Nutze entweder command oder argv, nicht beides.")
            if argv is None:
                if not command:
                    return _fail("Fuer start wird ein Kommando benoetigt.")
                if SHELL_META.search(command):
                    return _fail("Shell-Metazeichen sind nicht erlaubt; nutze argv fuer getrennte Argumente.")
                parts = shlex.split(command, posix=(os.name != "nt"))
                if os.name == "nt":
                    parts = [p.strip('"').strip("'") for p in parts]
            else:
                if (not isinstance(argv, list) or not argv or len(argv) > 128
                        or any(not isinstance(item, str) or "\x00" in item or len(item) > 8192
                               for item in argv)
                        or sum(len(item) for item in argv if isinstance(item, str)) > 32768):
                    return _fail("argv muss 1–128 Argumente mit maximal 32768 Zeichen enthalten.")
                parts = list(argv)
            if not parts or not parts[0].strip():
                return _fail("Leeres Prozesskommando.")
            display_command = subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)
            if LISTENER_HINTS.search(display_command) and not allow_listener:
                return _fail("Listener-Start braucht allow_listener=True und Freigabe.")
            program = Path(parts[0]).name.casefold()
            if Path(program).suffix in {".exe", ".cmd", ".bat", ".com", ".ps1"}:
                program = Path(program).stem
            if program not in SHELL_ALLOW:
                return _fail(f"Kommando '{parts[0]}' ist nicht freigegeben.")
            try:
                folder = ws.resolve(cwd)
                if not folder.is_dir():
                    return _fail(f"Kein Arbeitsordner: {cwd}")
                environment = _workspace_environment(ws, venv_path)
                executable = _workspace_executable(ws, parts[0], venv_path)
            except (OSError, ValueError) as exc:
                return _fail(f"Prozesskonfiguration ungueltig: {exc}")
            executable = executable or shutil.which(parts[0]) or parts[0]
            # PIPE ohne Leser verliert die Ausgabe und blockiert den Prozess,
            # sobald der Puffer voll ist. Direkt in eine Logdatei schreiben.
            log_dir = _state_path(ws, "processes").parent
            log_dir.mkdir(parents=True, exist_ok=True)
            log_name = f"process-{int(time.time() * 1000)}.log"
            log_file = log_dir / log_name
            proc = subprocess.Popen(
                [executable, *parts[1:]],
                cwd=str(folder), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, bufsize=0, env=environment,
            )
            process_stdout = getattr(proc, "stdout", None)
            if process_stdout is None:
                log_file.touch()
            else:
                reader = threading.Thread(
                    target=_capture_background_output, args=(process_stdout, log_file),
                    name=f"Infliction-ProcessLog-{proc.pid}", daemon=True,
                )
                reader.start()
            key = str(proc.pid)
            owner_pid = os.getpid()
            owner_created_at = None
            try:
                owner_created_at = __import__("psutil").Process(owner_pid).create_time()
            except Exception:
                pass
            records[key] = {
                "command": display_command[:500], "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                "created_at": time.time(), "executable": str(Path(executable).resolve()),
                "log": log_name, "log_path": str(log_file.resolve()),
                "workspace_root": str(ws.root), "cwd": str(folder), "owner_pid": owner_pid,
                "owner_created_at": owner_created_at,
            }
            try:
                with _PROCESS_RECORD_LOCK:
                    latest_global_records = _load_owned_processes()
                    latest_global_records[key] = records[key]
                    _save_owned_processes(latest_global_records)
                local_records[key] = records[key]
                _save(ws, "processes", local_records)
                watcher = threading.Thread(
                    target=_watch_background_process, args=(proc, key, str(ws.root)),
                    name=f"Infliction-ProcessWait-{key}", daemon=True,
                )
                watcher.start()
            except Exception:
                _stop_untracked_process(proc)
                try:
                    registered = _load_owned_processes()
                    registered.pop(key, None)
                    _save_owned_processes(registered)
                except Exception:
                    pass
                raise
            return _ok(f"Prozess {key} gestartet.")
        if action in {"stop", "kill"}:
            if not process_id or process_id not in records:
                return _fail(f"Unbekannter verfolgter Prozess: {process_id}")
            try:
                psutil = __import__("psutil")
                proc = psutil.Process(int(process_id))
            except ImportError:
                return _fail("Prozessverwaltung benötigt psutil; der Prozess wurde nicht beendet.")
            except (ValueError, psutil.NoSuchProcess):
                proc = None
            record = records[process_id]
            if record.get("kind") == "pty":
                with _TERMINAL_LOCK:
                    in_memory_session = process_id in _TERMINAL_SESSIONS
                if in_memory_session:
                    stopped = _close_terminal_session(process_id, force=True)
                    if not stopped:
                        return _fail(f"Terminalprozess {process_id} blieb nach Terminate/Kill aktiv.")
                    global_records = _load_owned_processes()
                    global_records.pop(process_id, None)
                    local_records.pop(process_id, None)
                    _save_owned_processes(global_records)
                    _save(ws, "processes", local_records)
                    return _ok(f"Terminal-Sitzung {process_id} geschlossen.")
                # Nach einem Backend-Neustart gibt es kein PtyProcess-Objekt mehr.
                # Prozessidentitaet wird unten geprueft, danach der verwaiste PTY-Prozess beendet.
            ownership = _process_record_matches(proc, record) if proc is not None else False
            if ownership is None:
                return _fail(
                    f"Prozess {process_id} konnte aus Berechtigungsgruenden nicht als "
                    "Infliction-Prozess verifiziert werden; er bleibt unverändert registriert."
                )
            if ownership is False:
                global_records = _load_owned_processes()
                global_records.pop(process_id, None)
                local_records.pop(process_id, None)
                _save_owned_processes(global_records)
                _save(ws, "processes", local_records)
                return _fail(
                    f"Prozess {process_id} ist nicht mehr derselbe Prozess, den Infliction "
                    "gestartet hat; "
                    "er wurde nicht beendet und der veraltete Eintrag wurde entfernt."
                )
            try:
                alive = _terminate_process_tree(proc, psutil)
            except psutil.AccessDenied:
                return _fail(
                    f"Kindprozesse von {process_id} konnten aus Berechtigungsgruenden "
                    "nicht geprüft werden; der Prozessbaum bleibt unverändert registriert."
                )
            if alive:
                return _fail(
                    f"Prozess {process_id} oder ein Kindprozess blieb nach Terminate und Kill aktiv."
                )
            global_records = _load_owned_processes()
            global_records.pop(process_id, None)
            local_records.pop(process_id, None)
            _save_owned_processes(global_records)
            _save(ws, "processes", local_records)
            return _ok(f"Prozess {process_id} beendet.")
        if action in {"output", "log"}:
            if not process_id or process_id not in records:
                return _fail(f"Unbekannter verfolgter Prozess: {process_id}")
            record = records[process_id]
            if record.get("log_path"):
                path = Path(str(record["log_path"]))
            else:
                state_path = _state_path(ws, "processes")
                fallback = f"process-{re.sub(r'[^0-9]', '', process_id)}.log"
                path = state_path.parent / str(record.get("log") or fallback)
            if not path.is_file():
                return _ok("Kein zwischengespeicherter Output vorhanden.")
            output_text = path.read_text(encoding="utf-8", errors="replace")
            try:
                exit_code = int(record.get("exit_code"))
            except (TypeError, ValueError):
                exit_code = None
            if exit_code not in {None, 0}:
                workspace_root = str(record.get("workspace_root") or ws.root)
                process_cwd = str(record.get("cwd") or workspace_root)
                executable = str(record.get("executable") or "")
                if not executable:
                    executable = str(record.get("command") or "process").split(" ", 1)[0]
                try:
                    elapsed = max(0.0, float(record.get("finished_at_epoch", time.time()))
                                  - float(record.get("created_at", time.time())))
                except (TypeError, ValueError):
                    elapsed = 0.0
                context_report = format_runtime_failure_context(
                    system=Path(executable).stem.casefold() or "process",
                    action="background_process", workspace_root=workspace_root,
                    cwd=process_cwd, executable=executable,
                    arguments=[str(record.get("command") or "")], exit_code=exit_code,
                    timeout=0, elapsed_seconds=elapsed, output=output_text,
                    input_context={"process_id": str(process_id), "cwd": process_cwd},
                    output_truncated=(
                        "OUTPUT TRUNCATED" in output_text or len(output_text) > MAX_RESULT
                    ),
                )
                available = max(0, MAX_RESULT - len(context_report) - 2)
                preview = output_text[-available:] if available else ""
                if len(output_text) > available:
                    preview = "[Prozesslog-Vorschau gekuerzt.]\n" + preview
                    preview = preview[-available:] if available else ""
                return _ok(preview + "\n" + context_report)
            return _ok(output_text[-MAX_RESULT:])
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Prozessfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Prozess-Aktion: {action}")


def system_tool(
    ws: Any, *, action: str = "info", name: str = "", value: str = "",
) -> tuple[bool, str]:
    """Systeminformationen und projektlokale Umgebungsvariablen."""
    action = str(action or "info").strip().casefold()
    env: dict[str, Any] = {}
    try:
        if action in {"info", "sysinfo"}:
            total, used, free = 0, 0, 0
            try:
                usage = shutil.disk_usage(ws.root)
                total, used, free = usage.total, usage.used, usage.free
            except OSError:
                pass
            available = {cmd: bool(shutil.which(cmd)) for cmd in sorted(SHELL_ALLOW)}
            found = ", ".join(k for k, v in available.items() if v)
            return _ok(
                f"System: {platform.system()} {platform.release()} ({platform.machine()})\n"
                f"Python: {platform.python_version()}\n"
                f"CPU: {os.cpu_count() or '?'}\n"
                f"Workspace: {ws.root}\n"
                f"Disk: {total // 1_000_000} MB gesamt, {used // 1_000_000} MB belegt, "
                f"{free // 1_000_000} MB frei\n"
                f"Verfuegbare Werkzeuge: {found}"
            )
        if action in {"env_list", "env"}:
            env = _load_persistent_mapping(ws, "env", "Projekt-Umgebungsvariablen")
            rows = [{"name": k, "value": ("***" if _secret_key(k) else str(v)[:120])}
                    for k, v in sorted(env.items())]
            return _ok(_fmt_table(rows, ["name", "value"]))
        if action in {"env_get", "get"}:
            env = _load_persistent_mapping(ws, "env", "Projekt-Umgebungsvariablen")
            if not name:
                return _fail("name wird benoetigt.")
            found = env.get(name, os.environ.get(name))
            if found is None:
                return _fail(f"Variable '{name}' ist nicht gesetzt.")
            masked = "***" if _secret_key(name) else str(found)[:500]
            return _ok(f"{name}={masked}")
        if action in {"env_set", "set"}:
            env = _load_persistent_mapping(ws, "env", "Projekt-Umgebungsvariablen")
            if (not isinstance(name, str)
                    or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,255}", name)):
                return _fail("name muss ein gueltiger Variablenname mit maximal 256 Zeichen sein.")
            if not isinstance(value, str) or "\x00" in value or len(value) > 32767:
                return _fail("value muss Text ohne NUL-Zeichen sein und darf 32767 Zeichen nicht ueberschreiten.")
            env[name] = value
            _save(ws, "env", env)
            return _ok(f"{name} gesetzt (projektlokal, {'maskiert' if _secret_key(name) else 'sichtbar'}).")
        if action in {"env_unset", "unset"}:
            env = _load_persistent_mapping(ws, "env", "Projekt-Umgebungsvariablen")
            if not isinstance(name, str) or not name:
                return _fail("name wird benoetigt.")
            env.pop(name, None)
            _save(ws, "env", env)
            return _ok(f"{name} entfernt.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Systemfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte System-Aktion: {action}")


def _secret_key(name: str) -> bool:
    return bool(re.search(r"key|token|secret|pass|password|credential", name, re.IGNORECASE))


def environment_tool(
    ws: Any, *, action: str = "venv_list", path: str = ".venv",
    timeout: int = 180,
) -> tuple[bool, str]:
    """Create, inspect, list and remove workspace-local Python environments."""
    action = str(action or "venv_list").strip().casefold()
    try:
        if action in {"venv_list", "list"}:
            environments: list[dict[str, Any]] = []
            environment_state = _load_persistent_mapping(ws, "environment", "Venv-Konfiguration")
            active = str(environment_state.get("active_venv") or "")
            visited = 0
            complete = True
            started = time.monotonic()
            ignored = {".git", ".infliction", "node_modules", "__pycache__", "build", "dist"}
            from tools import _is_linklike

            for root, directories, files in os.walk(ws.root, followlinks=False):
                visited += 1
                current = Path(root)
                depth = len(current.relative_to(ws.root).parts)
                if depth >= 12 and directories:
                    complete = False
                directories[:] = [
                    name for name in directories
                    if name.casefold() not in ignored
                    and not _is_linklike(current / name)
                ] if depth < 12 else []
                if "pyvenv.cfg" in files:
                    try:
                        venv, scripts = _validated_venv(ws, _rel(ws, current))
                    except (OSError, ValueError):
                        directories[:] = []
                    else:
                        interpreter = scripts / ("python.exe" if os.name == "nt" else "python")
                        environments.append({
                            "path": _rel(ws, venv), "interpreter": _rel(ws, interpreter),
                            "config": _rel(ws, venv / "pyvenv.cfg"),
                            "active": _rel(ws, venv).casefold() == active.casefold(),
                        })
                        directories[:] = []
                if visited >= 20_000 or time.monotonic() - started > 5 or len(environments) >= 200:
                    complete = False
                    break
            return _ok(json.dumps({
                "environments": environments, "count": len(environments),
                "scan_complete": complete, "directories_scanned": visited,
                "active": active,
            }, ensure_ascii=False))
        if action in {"venv_inspect", "inspect"}:
            venv, scripts = _validated_venv(ws, path)
            config = (venv / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")[:4000]
            return _ok(json.dumps({
                "path": _rel(ws, venv),
                "interpreter": _rel(ws, scripts / ("python.exe" if os.name == "nt" else "python")),
                "config": config,
            }, ensure_ascii=False))
        if action in {"venv_create", "create"}:
            if (isinstance(timeout, bool) or not isinstance(timeout, int)
                    or not 1 <= timeout <= 300):
                return _fail("timeout muss zwischen 1 und 300 Sekunden liegen.")
            target = ws.resolve(path)
            if target == ws.root:
                return _fail("Ein virtuelles Environment kann nicht im Workspace-Root angelegt werden.")
            if target.exists():
                return _fail(f"Ziel existiert bereits: {_rel(ws, target)}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.mkdir()
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "venv", str(target)],
                    cwd=str(ws.root), capture_output=True, text=True,
                    timeout=timeout, errors="replace", shell=False, check=False,
                    env=_workspace_environment(ws),
                )
            except Exception:
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                raise
            if result.returncode != 0:
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                return _fail(
                    f"Venv-Erstellung fehlgeschlagen (EXIT={result.returncode}).\n"
                    f"STDOUT:\n{(result.stdout or '')[-3000:]}\nSTDERR:\n{(result.stderr or '')[-3000:]}"
                )
            return _ok(json.dumps({
                "created": _rel(ws, target),
                "interpreter": _rel(ws, target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
            }, ensure_ascii=False))
        if action in {"venv_activate", "activate", "venv_select", "select"}:
            environment_state = _load_persistent_mapping(ws, "environment", "Venv-Konfiguration")
            target, _ = _validated_venv(ws, path)
            selected = _rel(ws, target)
            environment_state["active_venv"] = selected
            _save(ws, "environment", environment_state)
            return _ok(json.dumps({"active": selected}, ensure_ascii=False))
        if action in {"venv_deactivate", "deactivate"}:
            environment_state = _load_persistent_mapping(ws, "environment", "Venv-Konfiguration")
            environment_state.pop("active_venv", None)
            _save(ws, "environment", environment_state)
            return _ok(json.dumps({"active": ""}, ensure_ascii=False))
        if action in {"venv_remove", "remove"}:
            target, _ = _validated_venv(ws, path)
            if target == ws.root or target.is_symlink():
                return _fail("Workspace-Root oder verlinkte Pfade koennen nicht entfernt werden.")
            environment_state = _load_persistent_mapping(ws, "environment", "Venv-Konfiguration")
            active = str(environment_state.get("active_venv") or "")
            if active.casefold() == _rel(ws, target).casefold():
                environment_state.pop("active_venv", None)
                _save(ws, "environment", environment_state)
            shutil.rmtree(target)
            return _ok(f"Virtuelles Environment entfernt: {_rel(ws, target)}")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Environment-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Environment-Aktion: {action}")
