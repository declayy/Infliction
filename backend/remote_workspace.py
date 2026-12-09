"""Owner-approved, explicit-file synchronization for pinned SSH workspaces."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from typing import Any

import ssh_tools

MAX_WORKSPACES = 128
MAX_SYNC_FILES = 20
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_SYNC_BYTES = 100 * 1024 * 1024
MAX_SYNC_SECONDS = 600
MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_CHARS = 20_000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_GLOB = re.compile(r"[*?\[\]]")
_SFTP_LONG_SIZE = re.compile(r"^\s*[-bcdlps][rwxStTs-]{9}\s+\d+\s+\S+\s+\S+\s+(\d+)\s+", re.MULTILINE)


def _state_file() -> Path:
    return ssh_tools._ssh_state_dir() / "remote_workspaces.json"


def _workspace_identity(ws: Any) -> tuple[str, str]:
    root = Path(ws.root).expanduser().resolve(strict=True)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("Der ausgewaehlte Workspace muss ein echtes lokales Verzeichnis sein.")
    canonical = os.path.normcase(str(root))
    key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return key, str(root)


def _validate_remote_root(raw: str) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        raise ValueError("remote_root muss ein absoluter POSIX-Pfad mit maximal 4096 Zeichen sein.")
    if _CONTROL.search(raw) or "\\" in raw or _GLOB.search(raw):
        raise ValueError("remote_root enthaelt Steuer-, Backslash- oder Glob-Zeichen.")
    if not raw.startswith("/") or raw.startswith("//"):
        raise ValueError("remote_root muss genau einen fuehrenden Slash haben.")
    if raw != "/" and raw.endswith("/"):
        raise ValueError("remote_root darf keinen abschliessenden Slash haben.")
    parts = raw.split("/")[1:]
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("remote_root darf keine leeren, '.' oder '..' Pfadsegmente enthalten.")
    return raw


def _relative_file(raw: str) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        raise ValueError("Jeder path muss ein relativer Workspace-Dateipfad bis 4096 Zeichen sein.")
    if _CONTROL.search(raw) or "\\" in raw or _GLOB.search(raw):
        raise ValueError(f"Workspace-path enthaelt Steuer-, Backslash- oder Glob-Zeichen: {raw!r}")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"Workspace-path muss relativ sein: {raw}")
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Workspace-path darf keine leeren, '.' oder '..' Segmente enthalten: {raw}")
    return raw


def _sftp_quote(path: str) -> str:
    if _CONTROL.search(path):
        raise ValueError("SFTP-Pfade duerfen keine Steuerzeichen enthalten.")
    if _GLOB.search(path):
        raise ValueError("SFTP-Pfade mit Glob-Zeichen werden nicht unterstuetzt.")
    escaped = path.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _read_mappings() -> dict[str, dict[str, str]]:
    path = _state_file()
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > MAX_STATE_BYTES:
        raise ValueError("Ablage der Remote-Workspaces ist ungueltig oder zu gross; sie wurde nicht gelesen.")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Ablage der Remote-Workspaces ist beschaedigt und wurde nicht veraendert.") from exc
    rows = document.get("workspaces") if isinstance(document, dict) else None
    if not isinstance(document, dict) or type(document.get("version")) is not int or document.get("version") != 1:
        raise ValueError("Ablage der Remote-Workspaces hat ein ungueltiges Schema.")
    if not isinstance(rows, dict) or len(rows) > MAX_WORKSPACES:
        raise ValueError("Ablage der Remote-Workspaces hat ein ungueltiges Schema.")
    result: dict[str, dict[str, str]] = {}
    for key, row in rows.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key)
                or not isinstance(row, dict)):
            raise ValueError("Ablage der Remote-Workspaces enthaelt einen ungueltigen Eintrag.")
        root = str(Path(row.get("workspace_root", "")).expanduser().resolve(strict=False))
        alias = ssh_tools._validate_alias(row.get("target_alias", ""))
        hostname = ssh_tools._validate_host(row.get("hostname", ""))
        username = ssh_tools._validate_user(row.get("username", ""))
        port = row.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("Remote-Workspace enthaelt einen ungueltigen SSH-Port.")
        remote_root = _validate_remote_root(row.get("remote_root", ""))
        fingerprint = row.get("host_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint.startswith("SHA256:"):
            raise ValueError("Remote-Workspace enthaelt keinen gueltigen SSH-Host-Fingerprint.")
        result[key] = {
            "workspace_root": root, "target_alias": alias,
            "remote_root": remote_root, "host_fingerprint": fingerprint,
            "hostname": hostname, "username": username, "port": port,
        }
    return result


def _write_mappings(rows: dict[str, dict[str, str]]) -> None:
    path = _state_file()
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("Remote-Workspace-Ablage ist ein Symlink und wurde nicht veraendert.")
    payload = json.dumps({"version": 1, "workspaces": rows}, ensure_ascii=False, indent=2) + "\n"
    temp: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix="remote-workspaces-", suffix=".tmp", dir=directory)
        temp = Path(name)
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
            os.chmod(directory, 0o700)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _target_for_mapping(mapping: dict[str, str]) -> tuple[str, dict[str, Any], dict[str, dict[str, Any]]]:
    targets = ssh_tools._read_targets()
    alias, target = ssh_tools._selected_target(targets, mapping["target_alias"])
    host_key = target.get("host_key")
    if not host_key:
        raise ValueError(f"SSH-Ziel {alias} hat keinen verifizierten Host-Key.")
    endpoint = (target["hostname"], target["username"], target["port"], host_key["fingerprint"])
    pinned_endpoint = (mapping["hostname"], mapping["username"], mapping["port"], mapping["host_fingerprint"])
    if endpoint != pinned_endpoint:
        raise ValueError("SSH-Ziel oder Host-Key hat sich geaendert. Pruefe und mappe den Remote-Workspace neu.")
    return alias, target, targets


def _sftp_args(executable: str, alias: str, target: dict[str, Any], known_hosts: Path) -> list[str]:
    argv = [
        executable, "-F", "none", "-q", "-b", "-", "-P", str(target["port"]),
        "-o", "BatchMode=yes",
        "-o", "PreferredAuthentications=publickey",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no",
        "-o", "CheckHostIP=no",
        "-o", "VerifyHostKeyDNS=no",
        "-o", "ForwardAgent=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "PermitLocalCommand=no",
        "-o", "ProxyCommand=none",
        "-o", "ProxyJump=none",
        "-o", "GlobalKnownHostsFile=none",
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", f"HostKeyAlias=infliction-{alias}",
        "-o", "ConnectTimeout=10",
    ]
    if target.get("identity_file"):
        argv += ["-i", target["identity_file"], "-o", "IdentitiesOnly=yes"]
    argv.append(f"{target['username']}@{target['hostname']}")
    return argv


def _classify_sftp_error(result: dict[str, Any]) -> dict[str, Any]:
    details = "\n".join(str(result.get(key) or "") for key in ("stderr", "stdout"))[:4000]
    lowered = details.casefold()
    status = str(result.get("status") or "")
    if status == "timeout":
        code, retryable, remediation = "sftp_timeout", True, "SFTP-Verbindung oder Timeout pruefen und danach erneut versuchen."
    elif status == "cancelled":
        code, retryable, remediation = "transfer_cancelled", False, "Die Synchronisierung wurde abgebrochen; pruefe den gemeldeten Teilfortschritt vor einem erneuten Lauf."
    elif "host key verification failed" in lowered or "remote host identification has changed" in lowered:
        code, retryable, remediation = "host_key_rejected", False, "Host-Key unabhaengig verifizieren und im SSH-Ziel neu pinnen."
    elif "timed out" in lowered or "timeout" in lowered:
        code, retryable, remediation = "connection_timeout", True, "Netzwerk und SSH-Port pruefen und danach erneut versuchen."
    elif "could not resolve hostname" in lowered or "name or service not known" in lowered or "name resolution" in lowered:
        code, retryable, remediation = "dns_resolution_failed", True, "DNS-Namen oder Netzwerkverbindung pruefen."
    elif "connection refused" in lowered:
        code, retryable, remediation = "connection_refused", True, "SSH-Dienst und Port auf dem Ziel pruefen."
    elif ("permission denied (publickey" in lowered
          or "no supported authentication methods" in lowered
          or "authentication failed" in lowered):
        code, retryable, remediation = "authentication_failed", False, "Lokalen OpenSSH-Agent oder den freigegebenen Schluesselzugriff pruefen."
    elif "subsystem request failed" in lowered or "sftp subsystem" in lowered:
        code, retryable, remediation = "sftp_subsystem_unavailable", False, "SFTP-Subsystem auf dem Server aktivieren oder dessen Pfad konfigurieren."
    elif "no such file" in lowered or "not found" in lowered:
        code, retryable, remediation = "remote_path_missing", False, "Remote-Workspace-Pfad und Schreib-/Leserechte pruefen."
    elif "permission denied" in lowered or "failure" in lowered:
        code, retryable, remediation = "remote_operation_failed", False, "Remote-Pfad und Dateiberechtigungen pruefen."
    else:
        code, retryable, remediation = "sftp_failed", False, "SSH-Ziel, SFTP-Subsystem und Remote-Pfad pruefen."
    return {
        "code": code, "retryable": retryable, "remediation": remediation,
        "status": result.get("status"), "exit_code": result.get("exit_code"),
        "details": details,
    }


def _render(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return json.dumps({"error": {"code": "output_too_large", "retryable": False,
                                 "details": "Remote-Ausgabe ueberschreitet das Limit und wurde nicht abgeschnitten ausgegeben."}}, ensure_ascii=False)


def _run_sftp(ws: Any, alias: str, target: dict[str, Any], targets: dict[str, dict[str, Any]],
              batch: str, timeout: int, context: Any | None) -> dict[str, Any]:
    executable = shutil.which("sftp")
    if not executable:
        return {"status": "unavailable", "exit_code": None, "stdout": "", "stderr": "OpenSSH sftp ist lokal nicht installiert oder nicht im PATH."}
    known_hosts = ssh_tools._known_hosts_file(targets)
    try:
        from platform_tools import _run_shell_capture

        return _run_shell_capture(
            _sftp_args(executable, alias, target, known_hosts),
            ws=ws, cwd=Path(ws.root), timeout=timeout, input_text=batch,
            cancel_event=getattr(context, "cancel_event", None), env=None,
        )
    finally:
        known_hosts.unlink(missing_ok=True)


def _workspace_mapping(ws: Any, key: str, root: str) -> tuple[dict[str, str] | None, dict[str, dict[str, str]]]:
    rows = _read_mappings()
    mapping = rows.get(key)
    if mapping and os.path.normcase(mapping["workspace_root"]) != os.path.normcase(root):
        raise ValueError("Remote-Workspace-Hash stimmt nicht mit dem aktuellen lokalen Workspace ueberein.")
    return mapping, rows


def _selected_files(ws: Any, files: Any, direction: str) -> list[dict[str, Any]]:
    if not isinstance(files, list) or not files or len(files) > MAX_SYNC_FILES:
        raise ValueError(f"files muss eine Liste mit 1 bis {MAX_SYNC_FILES} expliziten Dateien sein.")
    names = [_relative_file(item) for item in files]
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("files enthaelt doppelte Pfade.")
    result: list[dict[str, Any]] = []
    total = 0
    for rel in names:
        try:
            candidate = ws.resolve(rel)
        except Exception as exc:
            raise ValueError(f"Workspace-path ist nicht zulaessig: {rel}: {exc}") from exc
        if direction == "push":
            if candidate.is_symlink() or not candidate.is_file():
                raise ValueError(f"Workspace-path muss auf eine regulaere Datei ohne Symlink zeigen: {rel}")
            size = candidate.stat().st_size
            if size > MAX_FILE_BYTES:
                raise ValueError(f"Datei {rel} ueberschreitet {MAX_FILE_BYTES} Bytes.")
            total += size
            result.append({"path": rel, "local": candidate, "size": size})
        else:
            if not candidate.parent.is_dir() or candidate.parent.is_symlink():
                raise ValueError(f"Lokaler Zielordner muss bereits existieren und darf kein Symlink sein: {rel}")
            exists = candidate.exists()
            if candidate.is_symlink() or (exists and not candidate.is_file()):
                raise ValueError(f"Lokales Sync-Ziel ist kein regulaerer Dateipfad: {rel}")
            size = candidate.stat().st_size if exists else 0
            result.append({
                "path": rel, "local": candidate, "exists": exists,
                "before_sha256": ws._sha256_file(candidate) if exists else None,
            })
        if total > MAX_SYNC_BYTES:
            raise ValueError(f"Ausgewaehlte Push-Dateien ueberschreiten insgesamt {MAX_SYNC_BYTES} Bytes.")
    return result


def _sftp_relative(value: str) -> str:
    return f"./{value}" if value.split("/", 1)[0].startswith("-") else value


def _parse_remote_size(output: str) -> int | None:
    match = _SFTP_LONG_SIZE.search(str(output or ""))
    return int(match.group(1)) if match else None


def _atomic_local_replace(ws: Any, rel: str, target: Path, data: bytes,
                          expected_before: str | None, *, allow_overwrite: bool) -> dict[str, Any]:
    try:
        resolved_now = ws.resolve(rel)
    except Exception as exc:
        raise ValueError(f"Lokaler Zielpfad {rel} ist nicht mehr sicher: {exc}") from exc
    if os.path.normcase(str(resolved_now)) != os.path.normcase(str(target)):
        raise ValueError(f"Lokaler Zielpfad {rel} hat sich waehrend der Synchronisierung geaendert.")
    if not target.parent.is_dir() or target.parent.is_symlink():
        raise ValueError(f"Lokaler Zielordner fuer {rel} ist nicht mehr sicher verfuegbar.")
    current = None
    if target.exists():
        if target.is_symlink() or not target.is_file():
            raise ValueError(f"Lokales Sync-Ziel ist kein regulaerer Dateipfad: {rel}")
        current = ws._sha256_file(target)
    if current != expected_before:
        raise ValueError(f"Lokale Datei {rel} hat sich seit der Freigabe geaendert; sie wurde nicht ersetzt.")
    if current is not None and not allow_overwrite:
        raise ValueError(f"Lokale Datei {rel} existiert; fuer Ersatz muss allow_overwrite=true freigegeben werden.")
    digest = hashlib.sha256(data).hexdigest()
    try:
        checkpoint = ws._checkpoint_before_mutation(
            target, "remote_workspace_pull", expected_after_sha256=digest,
        )
    except Exception as exc:
        raise ValueError(f"Checkpoint vor lokalem Remote-Pull fehlgeschlagen: {exc}") from exc
    temp_path: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".remote.tmp", dir=target.parent)
        temp_path = Path(name)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if target.exists():
            if target.is_symlink() or ws._sha256_file(target) != expected_before:
                raise ValueError(f"Lokale Datei {rel} wurde waehrend der Synchronisierung geaendert; sie wurde nicht ersetzt.")
        elif expected_before is not None:
            raise ValueError(f"Lokale Datei {rel} ist waehrend der Synchronisierung verschwunden.")
        os.replace(temp_path, target)
        return {"path": rel, "size": len(data), "sha256": digest,
                "checkpoint_id": checkpoint.get("id", "")}
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def remote_workspace_tool(
    ws: Any, *, action: str = "list", alias: str = "", remote_root: str = "",
    direction: str = "", files: list[str] | None = None,
    allow_overwrite: bool = False, timeout: int = 120,
    context: Any | None = None,
) -> tuple[bool, str]:
    """Map an SSH target and sync only the explicitly approved regular files."""
    action = str(action or "list").strip().casefold()
    if action not in {"list", "map", "unmap", "inspect", "sync"}:
        return False, f"Unbekannte Remote-Workspace-Aktion: {action}"
    try:
        if not isinstance(allow_overwrite, bool):
            raise ValueError("allow_overwrite muss true oder false sein.")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
            raise ValueError("timeout muss eine ganze Zahl zwischen 1 und 300 Sekunden sein.")
        key, root = _workspace_identity(ws)
        with ssh_tools._CONFIG_LOCK:
            mapping, rows = _workspace_mapping(ws, key, root)
            if action == "list":
                if mapping:
                    return True, _render({"mapped": True, **mapping})
                return True, _render({"mapped": False, "workspace_root": root})

            if action == "map":
                normalized_alias = ssh_tools._validate_alias(alias)
                targets = ssh_tools._read_targets()
                _, target = ssh_tools._selected_target(targets, normalized_alias)
                if not target.get("host_key"):
                    raise ValueError(f"SSH-Ziel {normalized_alias} hat keinen verifizierten Host-Key.")
                normalized_root = _validate_remote_root(remote_root)
                if mapping:
                    raise ValueError("Dieser Workspace hat bereits ein Remote-Mapping. Entferne es vor einer neuen Zuordnung.")
                if len(rows) >= MAX_WORKSPACES:
                    raise ValueError(f"Maximal {MAX_WORKSPACES} Remote-Workspace-Mappings sind erlaubt.")
                row = {
                    "workspace_root": root, "target_alias": normalized_alias,
                    "remote_root": normalized_root,
                    "hostname": target["hostname"], "username": target["username"],
                    "port": target["port"],
                    "host_fingerprint": target["host_key"]["fingerprint"],
                }
                resource = (
                    f"Remote-Workspace zuordnen\nLokaler Workspace: {root}\n"
                    f"SSH-Ziel: {normalized_alias} = {target['username']}@{target['hostname']}:{target['port']}\n"
                    f"Gepinnter Host-Fingerprint: {row['host_fingerprint']}\nRemote-Root: {normalized_root}"
                )
                if not ssh_tools._owner_approval("ssh_remote_workspace_config", resource):
                    return False, "Remote-Workspace-Zuordnung wurde abgelehnt; es wurde nichts gespeichert."
                rows[key] = row
                _write_mappings(rows)
                return True, _render({"mapped": True, **row})

            if action == "unmap":
                if not mapping:
                    raise ValueError("Fuer diesen lokalen Workspace ist kein Remote-Mapping gespeichert.")
                resource = f"Remote-Workspace entfernen\nLokaler Workspace: {root}\nSSH-Ziel: {mapping['target_alias']}\nRemote-Root: {mapping['remote_root']}"
                if not ssh_tools._owner_approval("ssh_remote_workspace_config", resource):
                    return False, "Remote-Workspace-Zuordnung wurde abgelehnt; sie bleibt unveraendert."
                del rows[key]
                _write_mappings(rows)
                return True, _render({"mapped": False, "workspace_root": root})

            if not mapping:
                raise ValueError("Kein Remote-Workspace fuer den aktuell ausgewaehlten lokalen Workspace zugeordnet.")
            normalized_alias, target, targets = _target_for_mapping(mapping)
            pinned = target["host_key"]["fingerprint"]
            sftp = shutil.which("sftp")
            if not sftp:
                raise ValueError("OpenSSH sftp ist lokal nicht installiert oder nicht im PATH.")

            if action == "inspect":
                resource = (
                    f"Remote-Workspace lesend pruefen\nZiel: {normalized_alias} = {target['username']}@{target['hostname']}:{target['port']}\n"
                    f"Host-Fingerprint: {pinned}\nRemote-Root: {mapping['remote_root']}\n"
                    "SFTP-Aktionen: in den Root wechseln, pwd und nicht-rekursive Dateiliste anzeigen"
                )
                if not ssh_tools._owner_approval("ssh_remote_workspace_read", resource):
                    return False, "Remote-Workspace-Pruefung wurde abgelehnt; keine Verbindung wurde gestartet."
                fresh = ssh_tools._read_targets()
                _, current = ssh_tools._selected_target(fresh, normalized_alias)
                if current != target:
                    raise ValueError("SSH-Ziel hat sich nach der Freigabe geaendert; bitte erneut pruefen.")
                result = _run_sftp(
                    ws, normalized_alias, target, fresh,
                    f"cd {_sftp_quote(mapping['remote_root'])}\npwd\nls -la\n",
                    timeout, context,
                )
                if result.get("status") != "completed" or result.get("exit_code") != 0:
                    return False, _render({"error": _classify_sftp_error(result)})
                return True, _render({"target": normalized_alias, "remote_root": mapping["remote_root"],
                                      "status": "connected", "listing": result.get("stdout", "")})

            direction = str(direction or "").strip().casefold()
            if direction not in {"push", "pull"}:
                raise ValueError("direction muss push oder pull sein.")
            selected = _selected_files(ws, files, direction)
            if direction == "push" and not allow_overwrite:
                raise ValueError("Push verlangt allow_overwrite=true, weil der Remote-Rename-Mechanismus vorhandene Zieldateien ersetzen kann.")
            if direction == "pull":
                existing = [item["path"] for item in selected if item["exists"]]
                if existing and not allow_overwrite:
                    raise ValueError("Lokale Zieldateien existieren: " + ", ".join(existing) + ". Freigabe mit allow_overwrite=true ist erforderlich.")

            stack = ExitStack()
            try:
                stage_dir = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="infliction-remote-workspace-")))
                total = 0
                for index, item in enumerate(selected):
                    if direction == "push":
                        stage = stage_dir / f"upload-{index:02d}.bin"
                        shutil.copyfile(item["local"], stage)
                        item["stage"] = stage
                        item["sha256"] = hashlib.sha256(stage.read_bytes()).hexdigest()
                        item["size"] = stage.stat().st_size
                        total += item["size"]
                    else:
                        item["stage"] = stage_dir / f"download-{index:02d}.bin"
                if total > MAX_SYNC_BYTES:
                    raise ValueError(f"Ausgewaehlte Push-Dateien ueberschreiten insgesamt {MAX_SYNC_BYTES} Bytes.")
                lines = [
                    f"Remote-Workspace-Synchronisierung ({direction})",
                    f"Ziel: {normalized_alias} = {target['username']}@{target['hostname']}:{target['port']}",
                    f"Host-Fingerprint: {pinned}", f"Remote-Root: {mapping['remote_root']}",
                    f"SSH-Schluesselquelle: {target.get('identity_file') or 'lokaler OpenSSH-Agent/Standardschluessel'}",
                    f"Allow overwrite: {str(allow_overwrite).lower()}",
                ]
                for item in selected:
                    destination = f"{mapping['remote_root'].rstrip('/')}/{item['path']}"
                    if direction == "push":
                        token = uuid.uuid4().hex[:16]
                        parent, _, name = item["path"].rpartition("/")
                        temp_rel = f"{parent + '/' if parent else ''}.{name}.infliction-{token}.part"
                        item["remote_temp"] = temp_rel
                        lines.append(f"PUT {item['path']} ({item['size']} Bytes, SHA-256 {item['sha256']}) -> {destination} via temporary {temp_rel}")
                    else:
                        lines.append(f"GET {destination} -> local {item['path']}; exists={item['exists']}; current_sha256={item['before_sha256'] or 'absent'}")
                lines.append("Es werden nur die angegebenen Einzeldateien ueber SFTP uebertragen; keine rekursive Synchronisierung und keine anderen Remote-Loeschungen. Push kann die angegebenen Remote-Ziele ersetzen; Pull schreibt lokale Dateien mit Checkpoint.")
                if not ssh_tools._owner_approval("ssh_remote_workspace_sync", "\n".join(lines)):
                    return False, "Remote-Workspace-Synchronisierung wurde abgelehnt; es wurde keine Uebertragung gestartet."

                current_mappings = _read_mappings()
                if current_mappings.get(key) != mapping:
                    raise ValueError("Remote-Workspace-Mapping hat sich nach der Freigabe geaendert; bitte erneut pruefen.")
                fresh = ssh_tools._read_targets()
                _, current = ssh_tools._selected_target(fresh, normalized_alias)
                if current != target:
                    raise ValueError("SSH-Ziel hat sich nach der Freigabe geaendert; bitte erneut pruefen.")

                sync_deadline = time.monotonic() + MAX_SYNC_SECONDS

                def sync_sftp(batch: str) -> dict[str, Any]:
                    remaining = int(sync_deadline - time.monotonic())
                    if remaining <= 0:
                        return {"status": "timeout", "exit_code": None,
                                "stdout": "", "stderr": "Remote-Synchronisierung hat das Gesamtzeitlimit von 600 Sekunden erreicht."}
                    return _run_sftp(
                        ws, normalized_alias, target, fresh, batch,
                        min(timeout, remaining), context,
                    )

                if direction == "pull":
                    for item in selected:
                        relarg = _sftp_relative(item["path"])
                        batch = f"cd {_sftp_quote(mapping['remote_root'])}\nls -ln {_sftp_quote(relarg)}\n"
                        result = sync_sftp(batch)
                        if result.get("status") != "completed" or result.get("exit_code") != 0:
                            return False, _render({"direction": direction, "error": _classify_sftp_error(result), "files_written": []})
                        remote_size = _parse_remote_size(str(result.get("stdout") or ""))
                        if remote_size is None:
                            return False, _render({"direction": direction, "error": {
                                "code": "remote_size_unavailable", "retryable": False,
                                "remediation": "OpenSSH-SFTP lieferte keine auswertbare Einzeldateigroesse; es wurde nichts heruntergeladen.",
                                "details": str(result.get("stdout") or "")[:4000],
                            }, "files_written": []})
                        if remote_size > MAX_FILE_BYTES:
                            return False, _render({"direction": direction, "error": {
                                "code": "remote_file_too_large", "retryable": False,
                                "remediation": f"Datei ueberschreitet das Limit von {MAX_FILE_BYTES} Bytes.",
                                "size": remote_size,
                            }, "files_written": []})
                        item["remote_size"] = remote_size
                    if sum(item["remote_size"] for item in selected) > MAX_SYNC_BYTES:
                        return False, _render({"direction": direction, "error": {
                            "code": "remote_batch_too_large", "retryable": False,
                            "remediation": f"Ausgewaehlte Dateien ueberschreiten insgesamt {MAX_SYNC_BYTES} Bytes.",
                        }, "files_written": []})
                    for item in selected:
                        batch = (
                            f"cd {_sftp_quote(mapping['remote_root'])}\n"
                            f"get {_sftp_quote(_sftp_relative(item['path']))} {_sftp_quote(str(item['stage']))}\n"
                        )
                        result = sync_sftp(batch)
                        if result.get("status") != "completed" or result.get("exit_code") != 0:
                            return False, _render({"direction": direction, "error": _classify_sftp_error(result), "files_written": []})
                        if not item["stage"].is_file() or item["stage"].stat().st_size != item["remote_size"]:
                            return False, _render({"direction": direction, "error": {
                                "code": "transfer_size_mismatch", "retryable": False,
                                "remediation": "Heruntergeladene Groesse stimmt nicht mit der SFTP-Vorpruefung ueberein; lokale Dateien blieben unveraendert.",
                                "path": item["path"],
                            }, "files_written": []})
                    written = []
                    for item in selected:
                        data = item["stage"].read_bytes()
                        try:
                            written.append(_atomic_local_replace(
                                ws, item["path"], item["local"], data,
                                item["before_sha256"], allow_overwrite=allow_overwrite,
                            ))
                        except (OSError, ValueError, TypeError) as exc:
                            return False, _render({"direction": direction, "target": normalized_alias,
                                                   "files_written": written,
                                                   "partial_local_commit_possible": bool(written),
                                                   "error": {"code": "local_commit_failed", "retryable": False,
                                                             "path": item["path"], "details": str(exc)}})
                    return True, _render({"direction": direction, "target": normalized_alias,
                                          "remote_root": mapping["remote_root"], "files": written})

                transferred: list[dict[str, Any]] = []
                for item in selected:
                    relarg = _sftp_relative(item["path"])
                    temp_rel = _sftp_relative(item["remote_temp"])
                    upload = (
                        f"cd {_sftp_quote(mapping['remote_root'])}\n"
                        f"put -f {_sftp_quote(str(item['stage']))} {_sftp_quote(temp_rel)}\n"
                    )
                    result = sync_sftp(upload)
                    if result.get("status") != "completed" or result.get("exit_code") != 0:
                        return False, _render({"direction": direction, "target": normalized_alias,
                                               "files_transferred": transferred,
                                               "partial_sync_possible": True,
                                               "error": _classify_sftp_error(result)})
                    rename = (
                        f"cd {_sftp_quote(mapping['remote_root'])}\n"
                        f"rename {_sftp_quote(temp_rel)} {_sftp_quote(relarg)}\n"
                    )
                    result = sync_sftp(rename)
                    if result.get("status") != "completed" or result.get("exit_code") != 0:
                        cleanup = f"cd {_sftp_quote(mapping['remote_root'])}\n-rm {_sftp_quote(temp_rel)}\n"
                        cleanup_result = sync_sftp(cleanup)
                        cleanup_ok = cleanup_result.get("status") == "completed" and cleanup_result.get("exit_code") == 0
                        return False, _render({"direction": direction, "target": normalized_alias,
                                               "files_transferred": transferred,
                                               "error": _classify_sftp_error(result),
                                               "partial_sync_possible": True,
                                               "temporary_upload_cleanup_confirmed": cleanup_ok})
                    transferred.append({"path": item["path"], "size": item["size"], "sha256": item["sha256"]})
                return True, _render({"direction": direction, "target": normalized_alias,
                                      "remote_root": mapping["remote_root"], "files": transferred})
            finally:
                stack.close()
    except (OSError, ValueError, TypeError) as exc:
        return False, f"Remote-Workspace-Fehler: {type(exc).__name__}: {exc}"
