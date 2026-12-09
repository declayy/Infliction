"""Owner-approved, resource-limited Docker/Podman runs in workspace mounts."""
from __future__ import annotations

import json
import ipaddress
import math
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

MAX_OUTPUT_CHARS = 14_000
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}\Z")
MAX_COMMAND_CHARS = 2_000
_PROXY_ENV = (
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "FTP_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "no_proxy", "ftp_proxy", "all_proxy",
)


def _result_json(payload: dict[str, Any]) -> str:
    for key in ("stdout", "stderr"):
        value = payload.get(key)
        if isinstance(value, str) and len(value) > 5_000:
            payload[key] = value[:2_400] + f"\n...[{len(value)} Zeichen gekuerzt]...\n" + value[-2_400:]
            payload[f"{key}_preview_truncated"] = True
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) <= MAX_OUTPUT_CHARS:
        return encoded
    return json.dumps({
        "status": str(payload.get("status") or "error"),
        "error": "Container-Ergebnis ueberschreitet das Antwortlimit; vollstaendige Ausgabe liegt in den Artefakten.",
        "stdout_artifact": str(payload.get("stdout_artifact") or ""),
        "stderr_artifact": str(payload.get("stderr_artifact") or ""),
    }, ensure_ascii=False)


def _runtime_executable(runtime: str) -> tuple[str, str] | None:
    if runtime not in {"auto", "docker", "podman"}:
        raise ValueError("runtime muss auto, docker oder podman sein.")
    candidates = ("docker", "podman") if runtime == "auto" else (runtime,)
    for name in candidates:
        executable = shutil.which(name)
        if executable:
            return name, executable
    return None


def _capture(
    ws: Any, argv: list[str], *, timeout: int, context: Any | None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    from platform_tools import _run_shell_capture

    return _run_shell_capture(
        argv, ws=ws, cwd=Path(ws.root), timeout=timeout, input_text=None,
        cancel_event=getattr(context, "cancel_event", None), env=env,
    )


def _classify_runtime_endpoint(
    runtime: str, endpoint: str, *, podman_machine: bool = False,
) -> str:
    if (not isinstance(endpoint, str) or not endpoint or len(endpoint) > 2048
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in endpoint)):
        raise ValueError("Runtime-Endpunkt ist leer oder ungueltig.")
    try:
        parsed = urlsplit(endpoint)
    except ValueError as exc:
        raise ValueError("Runtime-Endpunkt ist ungueltig.") from exc
    scheme = parsed.scheme.casefold()
    if parsed.password is not None:
        raise ValueError("Runtime-Endpunkte mit Zugangsdaten in der URI werden abgelehnt.")
    if scheme in {"unix", "npipe"}:
        if parsed.netloc or not parsed.path.startswith("/") or parsed.query or parsed.fragment:
            raise ValueError("Lokaler Socket-Endpunkt ist ungueltig.")
        return endpoint
    if scheme in {"tcp", "http", "https"}:
        if parsed.username is not None:
            raise ValueError("Runtime-Endpunkte mit Zugangsdaten in der URI werden abgelehnt.")
        if parsed.path not in {"", "/"}:
            raise ValueError("TCP Runtime-Endpunkt darf keinen Pfad enthalten.")
        host = (parsed.hostname or "").casefold().rstrip(".")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Runtime-Endpunkt enthaelt einen ungueltigen Port.") from exc
        if not port or not 1 <= port <= 65535:
            raise ValueError("Lokaler TCP-Endpunkt benoetigt einen gueltigen Port.")
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host == "localhost"
        if not local:
            raise ValueError("Remote Runtime-Endpunkte werden nicht ausgefuehrt.")
        if parsed.query or parsed.fragment:
            raise ValueError("Runtime-Endpunkt darf keine Query oder Fragmente enthalten.")
        return endpoint
    if scheme == "ssh" and runtime == "podman":
        host = (parsed.hostname or "").casefold().rstrip(".")
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host == "localhost"
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Podman-Maschinenendpunkt enthaelt einen ungueltigen Port.") from exc
        if not local:
            raise ValueError("Remote Runtime-Endpunkte werden nicht ausgefuehrt.")
        if not podman_machine:
            raise ValueError("Podman-SSH-Ziele werden nur fuer eine bestaetigte lokale Podman-Maschine akzeptiert.")
        if not port or not parsed.path.startswith("/") or parsed.query or parsed.fragment:
            raise ValueError("Podman-Maschine muss einen lokalen SSH-Endpunkt mit Socket-Pfad verwenden.")
        if parsed.username is not None and (not parsed.username or any(ch.isspace() for ch in parsed.username)):
            raise ValueError("Podman-Maschinenbenutzer ist ungueltig.")
        return f"ssh://{host}:{port} (lokale Podman-Maschine)"
    raise ValueError("Remote oder nicht unterstuetzter Runtime-Endpunkt wird nicht ausgefuehrt.")


def _checked_capture_result(result: dict[str, Any], purpose: str) -> str:
    if result.get("status") != "completed" or result.get("exit_code") != 0:
        detail = str(result.get("stderr") or result.get("stdout") or "")[:800]
        raise ValueError(f"Runtime-Ziel konnte nicht sicher bestimmt werden ({purpose}): {detail}")
    output = str(result.get("stdout") or "").strip()
    if not output or len(output) > 1_000_000:
        raise ValueError(f"Runtime lieferte fuer {purpose} eine leere oder zu grosse Antwort.")
    return output


def _resolve_docker_target(
    executable: str, ws: Any, context: Any | None,
) -> dict[str, Any]:
    docker_context = os.environ.get("DOCKER_CONTEXT", "").strip()
    docker_host = os.environ.get("DOCKER_HOST", "").strip()
    if docker_context:
        context_name = docker_context
    elif docker_host:
        endpoint = docker_host
        display = _classify_runtime_endpoint("docker", endpoint)
        return {"endpoint": endpoint, "display": display, "argv_prefix": ["--host", endpoint]}
    else:
        shown = _capture(ws, [executable, "context", "show"], timeout=10, context=context)
        context_name = _checked_capture_result(shown, "Docker-Context")
    if len(context_name) > 128 or not re.fullmatch(r"[A-Za-z0-9._+-]+", context_name):
        raise ValueError("Aktiver Docker-Contextname ist ungueltig.")
    inspected = _capture(
        ws, [executable, "context", "inspect", "--format", "json", context_name],
        timeout=10, context=context,
    )
    raw = _checked_capture_result(inspected, "Docker-Context")
    try:
        contexts = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Docker-Context lieferte kein gueltiges JSON.") from exc
    if isinstance(contexts, dict):
        contexts = [contexts]
    if not isinstance(contexts, list) or len(contexts) != 1 or not isinstance(contexts[0], dict):
        raise ValueError("Docker-Context-Inspektion hat keine eindeutige Context-Antwort geliefert.")
    endpoint = contexts[0].get("Endpoints", {}).get("docker", {}).get("Host")
    display = _classify_runtime_endpoint("docker", endpoint)
    return {"endpoint": endpoint, "display": display, "argv_prefix": ["--host", endpoint], "context": context_name}


def _resolve_podman_target(
    executable: str, ws: Any, context: Any | None,
) -> dict[str, Any]:
    explicit_host = os.environ.get("CONTAINER_HOST", "").strip()
    explicit_name = os.environ.get("CONTAINER_CONNECTION", "").strip()
    if explicit_host:
        display = _classify_runtime_endpoint("podman", explicit_host)
        return {"endpoint": explicit_host, "display": display, "argv_prefix": ["--url", explicit_host]}
    listing = _capture(
        ws, [executable, "system", "connection", "list", "--format", "json"],
        timeout=10, context=context,
    )
    raw = _checked_capture_result(listing, "Podman-Verbindungen")
    try:
        rows = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Podman-Verbindungen lieferten kein gueltiges JSON.") from exc
    if not isinstance(rows, list) or len(rows) > 256 or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Podman-Verbindungen haben ein ungueltiges Format.")
    if explicit_name:
        matches = [row for row in rows if row.get("Name") == explicit_name]
        if len(matches) != 1:
            raise ValueError("CONTAINER_CONNECTION verweist nicht auf genau eine bekannte Podman-Verbindung.")
        connection = matches[0]
    else:
        defaults = [row for row in rows if row.get("Default") is True]
        if len(defaults) > 1:
            raise ValueError("Podman meldet mehrere Standardverbindungen; Ziel ist nicht eindeutig.")
        if not defaults:
            if rows:
                raise ValueError("Podman hat Verbindungen konfiguriert, aber kein eindeutiges lokales Standardziel.")
            if os.name == "nt" or sys.platform == "darwin":
                raise ValueError("Podman-Ziel ist nicht feststellbar; auf diesem System muss eine lokale Podman-Maschine konfiguriert sein.")
            return {
                "endpoint": "direct local Podman engine", "display": "direkte lokale Podman-Engine",
                "argv_prefix": ["--remote=false"],
            }
        connection = defaults[0]
    if connection.get("Default") is not True and not explicit_name:
        raise ValueError("Podman-Verbindung ist nicht als Standardziel markiert.")
    endpoint = connection.get("URI")
    is_machine = connection.get("IsMachine") is True
    display = _classify_runtime_endpoint("podman", endpoint, podman_machine=is_machine)
    argv_prefix = ["--url", endpoint]
    identity = connection.get("Identity")
    if is_machine:
        if not isinstance(identity, str) or not identity.strip() or len(identity) > 1024:
            raise ValueError("Lokale Podman-Maschine hat keinen gueltigen SSH-Identity-Pfad.")
        if any(ord(ch) < 32 for ch in identity):
            raise ValueError("Podman-Maschinen-Identity-Pfad enthaelt Steuerzeichen.")
        argv_prefix.extend(("--identity", identity))
        display = f"{display}, Verbindung {connection.get('Name', 'unbekannt')}"
    return {"endpoint": endpoint, "display": display, "argv_prefix": argv_prefix,
            "connection": str(connection.get("Name") or ""),
            "identity": str(identity or "")}


def _resolve_runtime_target(
    runtime: str, executable: str, ws: Any, context: Any | None,
) -> dict[str, Any]:
    if runtime == "docker":
        return _resolve_docker_target(executable, ws, context)
    if runtime == "podman":
        return _resolve_podman_target(executable, ws, context)
    raise ValueError("Container-Runtime wird nicht unterstuetzt.")


def _runtime_environment(runtime: str) -> dict[str, str]:
    env = os.environ.copy()
    keys = (("DOCKER_HOST", "DOCKER_CONTEXT") if runtime == "docker"
            else ("CONTAINER_HOST", "CONTAINER_CONNECTION"))
    for key in keys:
        env.pop(key, None)
    return env


def _workspace_path(ws: Any, value: str, *, must_be_dir: bool = False) -> Path:
    if not isinstance(value, str) or not value.strip() or len(value) > 1024 or "\x00" in value:
        raise ValueError("Workspace-Pfad muss ein nichtleerer relativer Pfad sein.")
    raw = Path(value)
    if raw.is_absolute() or re.match(r"^[A-Za-z]:", value) or value.startswith(("\\\\", "//")):
        raise ValueError("Container-CWD und Mount-Quellen muessen relativ zum Workspace angegeben werden.")
    root = Path(ws.root).resolve(strict=True)
    resolved = Path(ws.resolve(value)).resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("Container-CWD und Mount-Quellen muessen innerhalb des Workspace liegen.") from exc
    if must_be_dir and not resolved.is_dir():
        raise ValueError("Container-CWD muss ein vorhandenes Workspace-Verzeichnis sein.")
    return resolved


def _validate_mounts(ws: Any, mounts: Any) -> list[dict[str, str]]:
    if mounts is None:
        mounts = []
    if not isinstance(mounts, list) or len(mounts) > 4:
        raise ValueError("mounts muss eine Liste mit hoechstens vier expliziten Mounts sein.")
    clean: list[dict[str, str]] = []
    destinations: set[str] = set()
    for mount in mounts:
        if not isinstance(mount, dict) or set(mount) - {"source", "target", "mode"}:
            raise ValueError("Jeder Mount braucht nur source, target und optional mode.")
        source = _workspace_path(ws, mount.get("source", ""))
        if not (source.is_file() or source.is_dir()):
            raise ValueError("Mount-Quelle muss eine vorhandene Workspace-Datei oder ein Workspace-Ordner sein.")
        source_text = str(source)
        if len(source_text) > 512:
            raise ValueError("Kanonische Mount-Quellen duerfen maximal 512 Zeichen lang sein.")
        if any(ch in source_text for ch in ",\r\n\x00"):
            raise ValueError("Mount-Quellen mit Komma oder Zeilenumbruch koennen nicht sicher abgebildet werden.")
        target_raw = mount.get("target")
        if not isinstance(target_raw, str) or len(target_raw) > 256 or "\x00" in target_raw:
            raise ValueError("Mount-Ziel muss ein absoluter Container-Pfad sein.")
        if any(ch in target_raw for ch in ",\r\n"):
            raise ValueError("Mount-Ziel darf kein Komma oder Zeilenumbruch enthalten.")
        target = PurePosixPath(target_raw)
        if not target.is_absolute() or target_raw.startswith("//") or target_raw == "/" or ".." in target_raw.split("/"):
            raise ValueError("Mount-Ziel muss ein normalisierter absoluter Container-Pfad ohne '..' sein.")
        target_text = str(target)
        if target_text in destinations:
            raise ValueError("Jedes Mount-Ziel muss eindeutig sein.")
        destinations.add(target_text)
        mode = mount.get("mode", "ro")
        if mode not in {"ro", "rw"}:
            raise ValueError("Mount-Modus muss ro oder rw sein.")
        clean.append({"source": source_text, "target": target_text, "mode": mode})
    return clean


def _validate_run_args(
    ws: Any, *, image: Any, command: Any, mounts: Any, container_cwd: Any,
    memory_mb: Any, cpus: Any, timeout: Any, network: Any,
    read_only: Any, runtime: str,
) -> tuple[str, list[str], list[dict[str, str]], str, int, float, int, str, bool]:
    if not isinstance(image, str) or not _IMAGE.fullmatch(image):
        raise ValueError("image muss ein gueltiger lokaler Image-Name, Tag oder Digest sein.")
    if not isinstance(command, list) or not command or len(command) > 128:
        raise ValueError("command muss eine nichtleere argv-Liste mit maximal 128 Argumenten sein.")
    clean_command: list[str] = []
    total = 0
    for item in command:
        if not isinstance(item, str) or len(item) > 1_000 or "\x00" in item:
            raise ValueError("Jedes Container-Argument muss Text ohne NUL mit maximal 1000 Zeichen sein.")
        total += len(item)
        clean_command.append(item)
    if not clean_command[0].strip():
        raise ValueError("command braucht ein nichtleeres Programm an Position 0.")
    if total > MAX_COMMAND_CHARS:
        raise ValueError(f"Container-Argumentliste ueberschreitet {MAX_COMMAND_CHARS} Zeichen.")
    if type(memory_mb) is not int or not 256 <= memory_mb <= 32_768:
        raise ValueError("memory_mb muss eine Ganzzahl zwischen 256 und 32768 sein.")
    if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) or not math.isfinite(float(cpus)) or not 0.25 <= float(cpus) <= 16:
        raise ValueError("cpus muss zwischen 0.25 und 16 liegen.")
    if type(timeout) is not int or not 1 <= timeout <= 900:
        raise ValueError("timeout muss zwischen 1 und 900 Sekunden liegen.")
    if network not in {"none", "bridge"}:
        raise ValueError("network muss none oder bridge sein; host/custom network werden nicht unterstuetzt.")
    if type(read_only) is not bool:
        raise ValueError("read_only muss ein Boolean sein.")
    if not isinstance(container_cwd, str) or len(container_cwd) > 512 or "\x00" in container_cwd:
        raise ValueError("container_cwd muss ein absoluter Container-Pfad sein.")
    if container_cwd:
        if any(ch in container_cwd for ch in ",\r\n"):
            raise ValueError("container_cwd darf kein Komma oder Zeilenumbruch enthalten.")
        parsed_cwd = PurePosixPath(container_cwd)
        if (not parsed_cwd.is_absolute() or container_cwd.startswith("//")
                or ".." in container_cwd.split("/") or str(parsed_cwd) != container_cwd):
            raise ValueError("container_cwd muss ein normalisierter absoluter Container-Pfad ohne '..' sein.")
    clean_mounts = _validate_mounts(ws, mounts)
    if container_cwd and not any(
        container_cwd == mount["target"] or container_cwd.startswith(mount["target"].rstrip("/") + "/")
        for mount in clean_mounts
    ):
        raise ValueError("container_cwd muss innerhalb eines expliziten Mount-Ziels liegen.")
    return image, clean_command, clean_mounts, container_cwd, memory_mb, float(cpus), timeout, network, read_only


def _request_owner_approval(resource: str) -> bool:
    from lab_approval import APPROVALS

    return APPROVALS.request(
        pid=os.getpid(), process_name="Infliction Container",
        capabilities=["container_run"], timeout=180, resource=resource[:12_000],
    )


def _run_argv(
    runtime: str, executable: str, name: str, image: str, command: list[str],
    mounts: list[dict[str, str]], memory_mb: int, cpus: float,
    network: str, read_only: bool, container_cwd: str,
    target_args: list[str] | None = None,
) -> list[str]:
    argv = [
        executable, *(target_args or []), "run", "--name", name, "--pull=never",
        f"--memory={memory_mb}m", f"--memory-swap={memory_mb + 1}m",
        f"--cpus={cpus:g}", "--pids-limit=256",
        f"--network={network}", "--cap-drop=ALL", "--security-opt=no-new-privileges",
    ]
    for variable in _PROXY_ENV:
        argv.extend(("--env", f"{variable}="))
    if runtime == "podman":
        argv.append("--http-proxy=false")
    if read_only:
        argv.append("--read-only")
        argv.extend(("--tmpfs", "/tmp:rw,nosuid,nodev,size=256m"))
    if container_cwd:
        argv.extend(("--workdir", container_cwd))
    for mount in mounts:
        spec = f"type=bind,src={mount['source']},dst={mount['target']}"
        if mount["mode"] == "ro":
            spec += ",readonly" if runtime == "docker" else ",ro=true"
        argv.extend(("--mount", spec))
    argv.extend((image, *command))
    return argv


def _container_tool_result(payload: dict[str, Any], *, success: bool) -> tuple[bool, str]:
    return success, _result_json(payload)


def container_tool(
    ws: Any, *, action: str = "list", runtime: str = "auto", image: str = "",
    command: list[str] | None = None, mounts: list[dict[str, Any]] | None = None,
    container_cwd: str = "", memory_mb: int = 2048, cpus: float = 2,
    timeout: int = 300, network: str = "none", read_only: bool = True,
    context: Any | None = None,
) -> tuple[bool, str]:
    action = str(action or "list").strip().casefold()
    try:
        if action == "list":
            found = []
            for name in ("docker", "podman"):
                executable = shutil.which(name)
                if executable:
                    found.append({"runtime": name, "executable": executable})
            return _container_tool_result({
                "status": "available" if found else "unavailable",
                "runtimes": found,
                "message": "Keine Docker-/Podman-CLI gefunden; Infliction installiert keinen Runtime-Dienst automatisch." if not found else "CLI gefunden; action=status prueft den Daemon.",
            }, success=bool(found))
        if action not in {"status", "images", "run"}:
            raise ValueError("action muss list, status, images oder run sein.")
        selected = _runtime_executable(runtime)
        if selected is None:
            return _container_tool_result({
                "status": "unavailable", "error": "Docker- oder Podman-CLI wurde nicht gefunden; Runtime muss separat installiert und gestartet werden.",
            }, success=False)
        runtime_name, executable = selected
        if action == "status":
            fmt = "{{.Server.Version}}" if runtime_name == "docker" else "{{.Host.Version}}"
            argv = [executable, "version", "--format", fmt] if runtime_name == "docker" else [executable, "info", "--format", fmt]
            result = _capture(ws, argv, timeout=15, context=context)
            ok = result.get("status") == "completed" and result.get("exit_code") == 0
            return _container_tool_result({
                "status": "available" if ok else "unavailable", "runtime": runtime_name,
                "version": str(result.get("stdout") or "").strip(),
                "stderr": str(result.get("stderr") or ""), "exit_code": result.get("exit_code"),
            }, success=ok)
        if action == "images":
            argv = ([executable, "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"]
                    if runtime_name == "docker" else
                    [executable, "images", "--format", "{{.Repository}}:{{.Tag}}"])
            result = _capture(ws, argv, timeout=30, context=context)
            lines = [line.strip() for line in str(result.get("stdout") or "").splitlines() if line.strip()]
            ok = result.get("status") == "completed" and result.get("exit_code") == 0
            return _container_tool_result({
                "status": "completed" if ok else "error", "runtime": runtime_name,
                "images": lines[:500], "count": len(lines),
                "stderr": str(result.get("stderr") or ""), "exit_code": result.get("exit_code"),
            }, success=ok)

        image, clean_command, clean_mounts, container_workdir, memory, cpu_count, duration, network_mode, ro = _validate_run_args(
            ws, image=image, command=command, mounts=mounts, container_cwd=container_cwd,
            memory_mb=memory_mb, cpus=cpus, timeout=timeout, network=network,
            read_only=read_only, runtime=runtime_name,
        )
        runtime_target = _resolve_runtime_target(runtime_name, executable, ws, context)
        target_args = list(runtime_target.get("argv_prefix") or [])
        target_env = _runtime_environment(runtime_name)
        name = f"infliction-{uuid.uuid4().hex[:16]}"
        argv = _run_argv(runtime_name, executable, name, image, clean_command,
                         clean_mounts, memory, cpu_count, network_mode, ro,
                         container_workdir, target_args)
        approval = {
            "runtime": runtime_name, "runtime_endpoint": runtime_target.get("display"),
            "runtime_connection": runtime_target.get("connection") or None,
            "runtime_identity_file": runtime_target.get("identity") or None,
            "image": image, "command_argv": clean_command,
            "container_cwd": container_workdir, "mounts": clean_mounts, "memory_mb": memory,
            "memory_swap_total_mb": memory + 1,
            "cpus": cpu_count, "pids_limit": 256, "network": network_mode,
            "read_only_rootfs": ro,
            "tmpfs": ["/tmp:rw,nosuid,nodev,size=256m"] if ro else [],
            "cap_drop": ["ALL"], "no_new_privileges": True,
            "proxy_env": "standard proxy variables are explicitly empty",
            "proxy_auto_pass": False,
            "pull": "never", "timeout_seconds": duration,
        }
        approval_text = json.dumps(approval, ensure_ascii=False, indent=2)
        if len(approval_text) > 11_000:
            raise ValueError("Container-Konfiguration ist zu gross fuer eine vollstaendige Besitzer-Freigabe.")
        if not _request_owner_approval(approval_text):
            return _container_tool_result({"status": "denied", "error": "Container-Ausfuehrung wurde nicht freigegeben."}, success=False)

        run_result: dict[str, Any] | None = None
        run_error = ""
        cleanup_warning = ""
        try:
            run_result = _capture(ws, argv, timeout=duration, context=context, env=target_env)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            run_error = f"Container konnte nicht gestartet werden: {type(exc).__name__}: {exc}"
        finally:
            try:
                cleanup = _capture(
                    ws, [executable, *target_args, "rm", "--force", name],
                    timeout=15, context=None, env=target_env,
                )
                cleanup_error = str(cleanup.get("stderr") or "")
                benign_missing = bool(re.search(r"no such container|no container with name|container.*not found", cleanup_error, re.IGNORECASE))
                if cleanup.get("status") != "completed" or (cleanup.get("exit_code") != 0 and not benign_missing):
                    cleanup_warning = (cleanup_error or "Container-Cleanup lieferte einen Fehler.")[:1000]
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                cleanup_warning = f"Container-Cleanup nicht bestaetigt: {type(exc).__name__}: {exc}"

        if run_result is None:
            payload = {"status": "error", "runtime": runtime_name, "image": image, "error": run_error}
            if cleanup_warning:
                payload["cleanup_warning"] = cleanup_warning
            return _container_tool_result(payload, success=False)
        status = str(run_result.get("status") or "error")
        exit_code = run_result.get("exit_code")
        success = status == "completed" and exit_code == 0
        payload = {
            "status": "completed" if success else status,
            "runtime": runtime_name, "image": image, "exit_code": exit_code,
            "isolation_note": "Container-Isolation haengt von Runtime und Kernel ab und ist nicht als VM zu behandeln.",
            "stdout": str(run_result.get("stdout") or ""),
            "stderr": str(run_result.get("stderr") or ""),
            "stdout_artifact": str(run_result.get("stdout_path") or ""),
            "stderr_artifact": str(run_result.get("stderr_path") or ""),
            "stdout_truncated": bool(run_result.get("stdout_truncated")),
            "stderr_truncated": bool(run_result.get("stderr_truncated")),
        }
        if cleanup_warning:
            payload["cleanup_warning"] = cleanup_warning
            success = False
        return _container_tool_result(payload, success=success)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        return _container_tool_result({
            "status": "error", "error": f"{type(exc).__name__}: {exc}",
        }, success=False)
