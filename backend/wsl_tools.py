from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path, PureWindowsPath
from typing import Any

MAX_COMMAND_CHARS = 16_000
MAX_RESULT_CHARS = 14_000
MAX_PREVIEW_CHARS = 3_000
_WINDOWS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+)")
_SHELL_ARGS = {"bash": ["-lc"], "sh": ["-c"], "zsh": ["-lc"], "fish": ["-lc"]}


def _wsl_executable() -> str | None:
    if os.name != "nt":
        return None
    found = shutil.which("wsl.exe") or shutil.which("wsl")
    if found:
        return found
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if root:
        candidate = Path(root) / "System32" / "wsl.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _bounded_json(payload: dict[str, Any]) -> str:
    for key in ("stdout", "stderr", "output"):
        value = payload.get(key)
        if isinstance(value, str) and len(value) > MAX_PREVIEW_CHARS:
            half = MAX_PREVIEW_CHARS // 2
            payload[key] = value[:half] + f"\n...[{len(value)} Zeichen gekuerzt]...\n" + value[-half:]
            payload[f"{key}_preview_truncated"] = True
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) <= MAX_RESULT_CHARS:
        return encoded
    for key in ("stdout", "stderr", "output"):
        value = payload.get(key)
        if isinstance(value, str) and len(value) > 400:
            payload[key] = value[:180] + "\n...[Vorschau begrenzt]...\n" + value[-180:]
            payload[f"{key}_preview_truncated"] = True
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > MAX_RESULT_CHARS:
        return json.dumps({
            "status": str(payload.get("status") or "error"),
            "error": "WSL-Ergebnis ueberschreitet das Antwortlimit; vollstaendige Ausgabe liegt in den Artefakten.",
            "stdout_artifact": str(payload.get("stdout_artifact") or ""),
            "stderr_artifact": str(payload.get("stderr_artifact") or ""),
        }, ensure_ascii=False)
    return encoded


def _capture(
    ws: Any, args: list[str], *, timeout: int, context: Any | None,
    output_encoding: str | dict[str, str] = "utf-8",
) -> dict[str, Any]:
    executable = _wsl_executable()
    if not executable:
        raise FileNotFoundError("wsl.exe wurde nicht gefunden; installiere WSL und eine Distribution.")
    from platform_tools import _run_shell_capture

    return _run_shell_capture(
        [executable, *args], ws=ws, cwd=Path(ws.root), timeout=timeout,
        input_text=None, cancel_event=getattr(context, "cancel_event", None),
        env=None, output_encoding=output_encoding,
    )


def _distribution_names(text: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for raw in str(text or "").replace("\x00", "").replace("\ufeff", "").splitlines():
        name = raw.strip().lstrip("*").strip()
        folded = name.casefold()
        if not name or folded.startswith((
            "windows subsystem for linux", "the windows subsystem for linux",
            "der windows-subsystem", "wsl is not installed",
            "no installed distributions", "keine wsl-distribution",
        )):
            continue
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            names.append(name)
    return names


def _list_distributions(ws: Any, context: Any | None) -> tuple[list[str], dict[str, Any] | None, str]:
    try:
        result = _capture(
            ws, ["--list", "--quiet"], timeout=15, context=context,
            output_encoding={"stdout": "auto", "stderr": "auto"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return [], None, f"WSL ist nicht verfuegbar: {type(exc).__name__}: {exc}"
    names = _distribution_names(str(result.get("stdout") or ""))
    if result.get("status") != "completed" or result.get("exit_code") != 0:
        detail = str(result.get("stderr") or result.get("stdout") or "").strip()
        return [], result, detail or "wsl.exe --list ist fehlgeschlagen."
    if not names:
        return [], result, "Keine WSL-Distribution installiert. Installiere WSL und eine Distribution, danach erneut pruefen."
    return names, result, ""


def _select_distribution(ws: Any, context: Any | None, distro: str) -> tuple[str | None, str]:
    if not isinstance(distro, str) or not distro.strip() or len(distro) > 128 or "\x00" in distro:
        return None, "distro muss exakt den Namen einer installierten WSL-Distribution enthalten."
    names, _, error = _list_distributions(ws, context)
    if error:
        return None, error
    return next((name for name in names if name.casefold() == distro.strip().casefold()), None), ""


def _translate_path(
    ws: Any, context: Any | None, distro: str, path: str, *, direction: str,
) -> tuple[str | None, str]:
    if not isinstance(path, str) or not path.strip() or len(path) > 32_000 or "\x00" in path:
        return None, "path muss ein absoluter Pfad mit maximal 32000 Zeichen sein."
    if direction == "to_linux":
        if not _WINDOWS_PATH.match(path.strip()) and not PureWindowsPath(path.strip()).is_absolute():
            return None, "path_to_linux benoetigt einen absoluten Windows- oder UNC-Pfad."
        args = ["-a", "-u", path.strip()]
    else:
        if not path.strip().startswith("/") or path.strip().startswith("//"):
            return None, "path_to_windows benoetigt einen absoluten Linux-Pfad ab genau einem Slash."
        args = ["-a", "-w", path.strip()]
    try:
        result = _capture(
            ws, ["--distribution", distro, "--exec", "wslpath", *args],
            timeout=20, context=context,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"Pfaduebersetzung fehlgeschlagen: {type(exc).__name__}: {exc}"
    if result.get("status") != "completed" or result.get("exit_code") != 0:
        detail = str(result.get("stderr") or result.get("stdout") or "").strip()
        return None, detail or "wslpath konnte den Pfad nicht uebersetzen."
    lines = [line.strip() for line in str(result.get("stdout") or "").splitlines() if line.strip()]
    if len(lines) != 1:
        return None, "wslpath lieferte nicht genau einen uebersetzten Pfad."
    return lines[0], ""


def _request_owner_approval(resource: str) -> bool:
    from lab_approval import APPROVALS

    return APPROVALS.request(
        pid=os.getpid(), process_name="Infliction WSL",
        capabilities=["wsl_command"], timeout=180, resource=resource[:12_000],
    )


def wsl_tool(
    ws: Any, *, action: str = "list", distro: str = "", path: str = "",
    cwd: str = ".", command: str = "", shell: str = "bash",
    timeout: int = 60, context: Any | None = None,
) -> tuple[bool, str]:
    action = str(action or "list").strip().casefold()
    try:
        if not _wsl_executable():
            return False, "wsl.exe wurde nicht gefunden. Installiere WSL mit `wsl.exe --install` und danach eine Distribution. Infliction installiert nichts automatisch."
        if action == "list":
            names, result, error = _list_distributions(ws, context)
            if error:
                return False, _bounded_json({
                    "status": "unavailable", "installed": False,
                    "error": error,
                    "stdout": str((result or {}).get("stdout") or ""),
                    "stderr": str((result or {}).get("stderr") or ""),
                })
            return True, _bounded_json({
                "status": "completed", "installed": True,
                "distributions": names, "count": len(names),
            })

        if action in {"path_to_linux", "path_to_windows"}:
            direction = "to_linux" if action == "path_to_linux" else "to_windows"
            if direction == "to_linux" and (
                not isinstance(path, str) or not path.strip()
                or len(path) > 32_000
                or (not _WINDOWS_PATH.match(path.strip())
                    and not PureWindowsPath(path.strip()).is_absolute())
            ):
                return False, "path_to_linux benoetigt einen absoluten Windows- oder UNC-Pfad."
            if direction == "to_windows" and (
                not isinstance(path, str) or not path.strip().startswith("/")
                or path.strip().startswith("//") or len(path) > 32_000
            ):
                return False, "path_to_windows benoetigt einen absoluten Linux-Pfad ab genau einem Slash."
            selected, error = _select_distribution(ws, context, distro)
            if error:
                return False, error
            if not selected:
                return False, f"WSL-Distribution {distro!r} ist nicht installiert. Nutze action=list fuer die verfuegbaren Namen."
            translated, error = _translate_path(ws, context, selected, path, direction=direction)
            if error:
                return False, error
            return True, _bounded_json({
                "status": "completed", "distribution": selected,
                "source_path": path, "translated_path": translated,
                "direction": direction,
            })

        if action == "inspect":
            selected, error = _select_distribution(ws, context, distro)
            if error:
                return False, error
            if not selected:
                return False, f"WSL-Distribution {distro!r} ist nicht installiert. Nutze action=list fuer die verfuegbaren Namen."
            script = "printf '%s\\n' 'INFLECTION_WSL_INFO'; uname -smr; printf '%s\\n' '--- os-release ---'; cat /etc/os-release 2>/dev/null | head -n 40; printf '%s\\n' '--- shells ---'; for candidate in bash sh zsh fish; do command -v \"$candidate\" 2>/dev/null || true; done"
            result = _capture(
                ws, ["--distribution", selected, "--exec", "sh", "-c", script],
                timeout=20, context=context,
            )
            payload = {
                "status": result.get("status"), "exit_code": result.get("exit_code"),
                "distribution": selected, "output": str(result.get("stdout") or ""),
                "stderr": str(result.get("stderr") or ""),
            }
            return result.get("status") == "completed" and result.get("exit_code") == 0, _bounded_json(payload)

        if action == "run":
            if not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND_CHARS or "\x00" in command:
                return False, f"command muss ein Shell-Skript mit 1 bis {MAX_COMMAND_CHARS} Zeichen ohne NUL enthalten."
            if not isinstance(shell, str) or shell not in _SHELL_ARGS:
                return False, "shell muss bash, sh, zsh oder fish sein."
            if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
                return False, "timeout muss eine ganze Zahl zwischen 1 und 300 Sekunden sein."
            try:
                folder = ws.resolve(str(cwd or "."))
                workspace_root = Path(ws.root).resolve(strict=True)
                folder = Path(folder).resolve(strict=True)
                folder.relative_to(workspace_root)
            except Exception as exc:
                return False, f"cwd muss innerhalb des Workspace liegen: {type(exc).__name__}: {exc}"
            if not folder.is_dir():
                return False, f"WSL-Arbeitsordner existiert nicht oder ist kein Verzeichnis: {cwd}"
            selected, error = _select_distribution(ws, context, distro)
            if error:
                return False, error
            if not selected:
                return False, f"WSL-Distribution {distro!r} ist nicht installiert. Nutze action=list fuer die verfuegbaren Namen."
            resource = (
                f"WSL-Befehl ausfuehren\nDistribution: {selected}\nShell: {shell}\n"
                f"Windows-Arbeitsordner: {folder}\nTimeout: {timeout}s\n\nBefehl:\n{command.strip()}"
            )
            cancel_event = getattr(context, "cancel_event", None)
            if cancel_event is not None and cancel_event.is_set():
                return False, "WSL-Befehl wurde vor der Besitzerfreigabe abgebrochen."
            if not _request_owner_approval(resource):
                return False, "WSL-Befehl wurde abgelehnt oder nicht rechtzeitig bestaetigt; die Distribution wurde nicht gestartet."
            if cancel_event is not None and cancel_event.is_set():
                return False, "WSL-Befehl wurde waehrend der Besitzerfreigabe abgebrochen; er wurde nicht gestartet."
            translated, error = _translate_path(ws, context, selected, str(folder), direction="to_linux")
            if error:
                return False, f"WSL-Arbeitsordner konnte nicht uebersetzt werden: {error}"
            script = f"cd -- {shlex.quote(translated)} &&\n{command.strip()}"
            shell_args = [*_SHELL_ARGS[shell], script]
            result = _capture(
                ws, ["--distribution", selected, "--exec", shell, *shell_args],
                timeout=timeout, context=context,
            )
            payload = {
                "status": result.get("status"), "exit_code": result.get("exit_code"),
                "distribution": selected, "shell": shell, "cwd_windows": str(folder),
                "cwd_linux": translated, "stdout": str(result.get("stdout") or ""),
                "stderr": str(result.get("stderr") or ""),
                "stdout_bytes": result.get("stdout_bytes", 0),
                "stderr_bytes": result.get("stderr_bytes", 0),
                "stdout_truncated": bool(result.get("stdout_truncated")),
                "stderr_truncated": bool(result.get("stderr_truncated")),
                "stdout_artifact": str(result.get("stdout_path") or ""),
                "stderr_artifact": str(result.get("stderr_path") or ""),
                "reader_errors": result.get("reader_errors", []),
            }
            if translated.startswith("/mnt/"):
                payload["filesystem_note"] = (
                    "Der Workspace liegt auf einem Windows-Laufwerk unter /mnt. "
                    "Linux-Builds mit vielen Dateioperationen koennen dort langsamer sein; "
                    "fuer dauerhaft Linux-lastige Builds ist ein Workspace im Linux-Dateisystem effizienter."
                )
            return result.get("status") == "completed" and result.get("exit_code") == 0, _bounded_json(payload)

        return False, f"Unbekannte WSL-Aktion: {action}. Erlaubt: list, inspect, path_to_linux, path_to_windows, run."
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return False, f"WSL-Fehler: {type(exc).__name__}: {exc}"
