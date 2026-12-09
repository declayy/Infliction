"""Owner-approved SSH targets backed by the local OpenSSH installation."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

MAX_TARGETS = 200
MAX_COMMAND_CHARS = 8_000
MAX_DISCOVERY_CANDIDATES = 4
MAX_CONFIG_BYTES = 2 * 1024 * 1024
_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}\Z")
_USERNAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\Z")
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_KEY_TYPES = {
    "ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
}
_CONFIG_LOCK = threading.RLock()


def _ssh_state_dir() -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "Infliction" / "ssh"


def _state_file() -> Path:
    return _ssh_state_dir() / "targets.json"


def _parse_key_line(value: str) -> tuple[str, str, str]:
    if not isinstance(value, str) or not value.strip() or len(value) > 4_096:
        raise ValueError("Host-Key muss eine OpenSSH-Public-Key-Zeile mit maximal 4096 Zeichen sein.")
    fields = value.strip().split()
    if len(fields) not in {2, 3}:
        raise ValueError("Ungueltige Host-Key-Zeile; erwartet werden Algorithmus und Base64-Schluessel.")
    if fields[0].startswith("@"):  # Zertifikats-/known_hosts-Markierungen nicht still umdeuten.
        raise ValueError("OpenSSH-Host-Zertifikate und known_hosts-Marker werden nicht unterstuetzt.")
    if fields[0] in _KEY_TYPES:
        key_type, encoded = fields[0], fields[1]
    else:
        # ssh-keyscan gibt Hostname, Algorithmus, Key und optional einen Kommentar aus.
        if len(fields) != 3 or fields[1] not in _KEY_TYPES:
            raise ValueError("Ungueltiger oder nicht unterstuetzter Host-Key-Algorithmus.")
        key_type, encoded = fields[1], fields[2]
    try:
        blob = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("Host-Key enthaelt kein gueltiges Base64.") from exc
    key_name, offset = _read_ssh_string(blob, 0)
    if key_name.decode("ascii", "strict") != key_type:
        raise ValueError("Host-Key-Algorithmus stimmt nicht mit dem SSH-Key-Blob ueberein.")
    if key_type == "ssh-ed25519":
        raw_key, offset = _read_ssh_string(blob, offset)
        if len(raw_key) != 32 or offset != len(blob):
            raise ValueError("Ungueltiger Ed25519-Host-Key.")
    elif key_type.startswith("ecdsa-sha2-"):
        curve, offset = _read_ssh_string(blob, offset)
        point, offset = _read_ssh_string(blob, offset)
        expected = key_type.removeprefix("ecdsa-sha2-")
        point_size = {"nistp256": 65, "nistp384": 97, "nistp521": 133}[expected]
        if curve.decode("ascii", "strict") != expected or len(point) != point_size or point[0] != 4 or offset != len(blob):
            raise ValueError("Ungueltiger ECDSA-Host-Key.")
    else:
        exponent, offset = _read_ssh_string(blob, offset)
        modulus, offset = _read_ssh_string(blob, offset)
        if not (1 <= len(exponent) <= 8 and len(modulus) >= 256 and offset == len(blob)):
            raise ValueError("Ungueltiger RSA-Host-Key.")
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return key_type, encoded, fingerprint


def _read_ssh_string(blob: bytes, offset: int) -> tuple[bytes, int]:
    if offset + 4 > len(blob):
        raise ValueError("Ungueltiger SSH-Key-Blob.")
    size = int.from_bytes(blob[offset:offset + 4], "big")
    start = offset + 4
    end = start + size
    if size <= 0 or end > len(blob):
        raise ValueError("Ungueltiger SSH-Key-Blob.")
    return blob[start:end], end


def _validate_host(hostname: str) -> str:
    if not isinstance(hostname, str) or not hostname or hostname != hostname.strip() or len(hostname) > 253:
        raise ValueError("hostname muss eine gueltige IP-Adresse oder DNS-Adresse ohne Leerzeichen sein.")
    try:
        return str(ipaddress.ip_address(hostname))
    except ValueError:
        try:
            ascii_host = hostname.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("hostname ist ungueltig.") from exc
        if ascii_host.startswith("-") or any(not _HOST_LABEL.fullmatch(label) for label in ascii_host.rstrip(".").split(".")):
            raise ValueError("hostname muss eine gueltige IP-Adresse oder DNS-Adresse ohne Optionen sein.")
        return ascii_host.lower().rstrip(".")


def _validate_alias(value: str) -> str:
    alias = str(value or "")
    if not _ALIAS.fullmatch(alias) or alias.casefold() in {"none", "all"}:
        raise ValueError("alias muss 1 bis 48 Zeichen aus Buchstaben, Ziffern, Punkt, Unterstrich oder Bindestrich enthalten.")
    return alias.casefold()


def _validate_user(value: str) -> str:
    username = str(value or "")
    if not _USERNAME.fullmatch(username):
        raise ValueError("username muss 1 bis 64 gueltige SSH-Benutzerzeichen enthalten.")
    return username


def _read_targets() -> dict[str, dict[str, Any]]:
    path = _state_file()
    if not path.exists():
        return {}
    if path.is_symlink():
        raise ValueError("SSH-Zielablage ist ein Symlink und wurde nicht gelesen.")
    if path.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError("SSH-Zielablage ueberschreitet 2 MiB und wurde nicht gelesen.")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"SSH-Zielablage {path.name} ist beschaedigt und wurde nicht veraendert.") from exc
    if (not isinstance(document, dict) or type(document.get("version")) is not int
            or document.get("version") != 1
            or not isinstance(document.get("targets"), dict)):
        raise ValueError("SSH-Zielablage hat ein ungueltiges Schema und wurde nicht veraendert.")
    targets = document["targets"]
    if len(targets) > MAX_TARGETS:
        raise ValueError("SSH-Zielablage ueberschreitet das Limit von 200 Zielen.")
    clean: dict[str, dict[str, Any]] = {}
    for alias, row in targets.items():
        if not isinstance(row, dict):
            raise ValueError("SSH-Zielablage enthaelt einen ungueltigen Zieleintrag.")
        key_type, key, fingerprint = ("", "", "")
        stored_key = row.get("host_key")
        if stored_key:
            if not isinstance(stored_key, dict):
                raise ValueError("SSH-Zielablage enthaelt einen ungueltigen Host-Key.")
            key_type, key, fingerprint = _parse_key_line(
                f"{stored_key.get('type', '')} {stored_key.get('key', '')}"
            )
            if stored_key.get("fingerprint") != fingerprint:
                raise ValueError("SSH-Host-Key-Fingerprint stimmt nicht; Zielablage wurde nicht veraendert.")
        host = _validate_host(row.get("hostname"))
        user = _validate_user(row.get("username"))
        port = row.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("SSH-Zielablage enthaelt einen ungueltigen Port.")
        identity_file = row.get("identity_file", "")
        if not isinstance(identity_file, str) or len(identity_file) > 1024:
            raise ValueError("SSH-Zielablage enthaelt einen ungueltigen Schluesselpfad.")
        if _validate_alias(alias) != alias:
            raise ValueError("SSH-Zielablage enthaelt einen ungueltigen Alias.")
        clean[alias] = {
            "hostname": host, "username": user, "port": port,
            "identity_file": identity_file,
            "host_key": ({"type": key_type, "key": key, "fingerprint": fingerprint}
                         if key_type else None),
        }
    return clean


def _write_targets(targets: dict[str, dict[str, Any]]) -> None:
    directory = _ssh_state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("SSH-Zielordner ist ein Symlink und wurde nicht veraendert.")
    path = _state_file()
    if path.is_symlink():
        raise ValueError("SSH-Zielablage ist ein Symlink und wurde nicht veraendert.")
    payload = json.dumps({"version": 1, "targets": targets}, ensure_ascii=False, indent=2) + "\n"
    temp_path: Path | None = None
    try:
        fd, raw_temp = tempfile.mkstemp(prefix="targets-", suffix=".tmp", dir=directory)
        temp_path = Path(raw_temp)
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
            os.chmod(directory, 0o700)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _owner_approval(capability: str, resource: str) -> bool:
    from lab_approval import APPROVALS

    return APPROVALS.request(
        pid=os.getpid(), process_name="Infliction SSH",
        capabilities=[capability], timeout=180, resource=resource[:12_000],
    )


def _selected_target(targets: dict[str, dict[str, Any]], alias: str) -> tuple[str, dict[str, Any]]:
    normalized = _validate_alias(alias)
    target = targets.get(normalized)
    if target is None:
        raise ValueError(f"Unbekannter SSH-Alias: {normalized}. Fuege das Ziel erst mit action=add hinzu.")
    return normalized, target


def _normalize_public_key(value: str) -> tuple[str, str, str]:
    key_type, encoded, fingerprint = _parse_key_line(value)
    return key_type, encoded, fingerprint


def _known_hosts_file(targets: dict[str, dict[str, Any]]) -> Path:
    directory = _ssh_state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("SSH-Zielordner ist ein Symlink und wurde nicht veraendert.")
    lines = []
    for alias, target in sorted(targets.items(), key=lambda item: item[0].casefold()):
        key = target.get("host_key")
        if key:
            lines.append(f"infliction-{alias} {key['type']} {key['key']}\n")
    fd, raw_path = tempfile.mkstemp(prefix="known-hosts-", suffix=".tmp", dir=directory)
    path = Path(raw_path)
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as stream:
            stream.writelines(lines)
            stream.flush()
            os.fsync(stream.fileno())
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _bounded_output(payload: dict[str, Any]) -> str:
    # Existing process capture returns bounded stdout/stderr previews.
    rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) <= 24_000:
        return rendered
    return json.dumps({
        "error": "SSH-Werkzeugausgabe ueberschreitet das Limit und wurde nicht abgeschnitten ausgegeben.",
        "result_characters": len(rendered), "limit": 24_000,
    }, ensure_ascii=False)


def ssh_tool(
    ws: Any, *, action: str = "list", alias: str = "", hostname: str = "",
    username: str = "", port: int = 22, identity_file: str = "",
    host_key: str = "", command: str = "", timeout: int = 60,
    context: Any | None = None, offset: int = 0, limit: int = 50,
) -> tuple[bool, str]:
    """Manage pinned SSH targets and run owner-approved noninteractive commands."""
    action = str(action or "list").strip().casefold()
    if action not in {"list", "discover", "add", "trust", "remove", "exec"}:
        return False, f"Unbekannte SSH-Aktion: {action}"
    try:
        with _CONFIG_LOCK:
            targets = _read_targets()
            if action == "list":
                if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
                    return False, "offset muss eine ganze Zahl ab 0 sein."
                if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
                    return False, "limit muss eine ganze Zahl zwischen 1 und 100 sein."
                rows = []
                for name, row in sorted(targets.items(), key=lambda item: item[0].casefold()):
                    key = row.get("host_key")
                    rows.append({
                        "alias": name, "host": row["hostname"], "username": row["username"],
                        "port": row["port"], "trusted": bool(key),
                        "fingerprint": key["fingerprint"] if key else "",
                        "identity_file_configured": bool(row.get("identity_file")),
                    })
                page = rows[offset:offset + limit]
                next_offset = offset + len(page)
                return True, _bounded_output({
                    "targets": page, "total": len(rows), "offset": offset,
                    "returned": len(page), "more": next_offset < len(rows),
                    "next_offset": next_offset if next_offset < len(rows) else None,
                })

            if action == "discover":
                host = _validate_host(hostname)
                if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                    return False, "port muss eine ganze Zahl zwischen 1 und 65535 sein."
                resource = f"SSH-Host-Key-Kandidaten abrufen: {host}:{port}"
                if not _owner_approval("ssh_host_key_scan", resource):
                    return False, "SSH-Host-Key-Scan wurde abgelehnt oder nicht rechtzeitig bestaetigt."
                scanner = shutil.which("ssh-keyscan")
                if not scanner:
                    return False, "OpenSSH ssh-keyscan ist lokal nicht installiert oder nicht im PATH."
                from platform_tools import _run_shell_capture

                result = _run_shell_capture(
                    [scanner, "-T", "5", "-p", str(port), host],
                    ws=ws, cwd=Path(ws.root), timeout=10, input_text=None,
                    cancel_event=getattr(context, "cancel_event", None), env=None,
                )
                if result.get("status") != "completed":
                    return False, _bounded_output({
                        "status": result.get("status"), "exit_code": result.get("exit_code"),
                        "stderr": result.get("stderr", ""),
                    })
                candidates = []
                seen: set[str] = set()
                for line in str(result.get("stdout") or "").splitlines():
                    if not line or line.lstrip().startswith("#"):
                        continue
                    try:
                        key_type, encoded, fingerprint = _parse_key_line(line)
                    except (ValueError, UnicodeError):
                        continue
                    if fingerprint in seen:
                        continue
                    seen.add(fingerprint)
                    candidates.append({"type": key_type, "key": encoded, "fingerprint": fingerprint})
                    if len(candidates) >= MAX_DISCOVERY_CANDIDATES:
                        break
                if result.get("exit_code") != 0 or not candidates:
                    return False, _bounded_output({
                        "host": host, "port": port, "trusted": False,
                        "candidates": candidates,
                        "status": "no_valid_host_keys",
                        "stderr": result.get("stderr", ""),
                        "stdout_truncated": bool(result.get("stdout_truncated")),
                    })
                return True, _bounded_output({
                    "host": host, "port": port, "trusted": False,
                    "warning": "ssh-keyscan authentifiziert den Server nicht. Fingerprint ueber einen vertrauenswuerdigen, unabhaengigen Kanal vergleichen, bevor du action=trust aufrufst.",
                    "candidates": candidates,
                    "stdout_truncated": bool(result.get("stdout_truncated")),
                })

            if action == "add":
                name = _validate_alias(alias)
                host = _validate_host(hostname)
                user = _validate_user(username)
                if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                    return False, "port muss eine ganze Zahl zwischen 1 und 65535 sein."
                key_path = ""
                if identity_file:
                    candidate = Path(identity_file).expanduser()
                    if not candidate.is_absolute():
                        return False, "identity_file muss ein absoluter Pfad oder ein Pfad mit ~ sein."
                    try:
                        resolved = candidate.resolve(strict=True)
                    except OSError as exc:
                        return False, f"identity_file ist lokal nicht verfuegbar: {exc}"
                    if not resolved.is_file():
                        return False, "identity_file muss auf eine vorhandene Schluesseldatei zeigen."
                    key_path = str(resolved)
                if name in targets:
                    return False, f"Alias {name} existiert bereits. Entferne ihn zuerst oder nutze einen neuen Alias."
                if len(targets) >= MAX_TARGETS:
                    return False, f"Maximal {MAX_TARGETS} SSH-Ziele sind erlaubt."
                key_source = key_path or "OpenSSH-Agent / lokale Standard-Schluessel"
                resource = f"SSH-Ziel speichern: {name} = {user}@{host}:{port}\nSchluesselzugriff: {key_source}"
                if not _owner_approval("ssh_target_config", resource):
                    return False, "SSH-Zielkonfiguration wurde abgelehnt oder nicht rechtzeitig bestaetigt."
                targets[name] = {
                    "hostname": host, "username": user, "port": port,
                    "identity_file": key_path, "host_key": None,
                }
                _write_targets(targets)
                return True, f"SSH-Ziel {name} gespeichert. Vor einer Verbindung zuerst den Host-Key unabhaengig verifizieren und mit action=trust pinnen."

            name, target = _selected_target(targets, alias)
            if action == "trust":
                key_type, encoded, fingerprint = _normalize_public_key(host_key)
                old_key = target.get("host_key")
                if old_key and old_key.get("fingerprint") == fingerprint:
                    return True, f"Host-Key fuer {name} ist bereits mit {fingerprint} gepinnt."
                previous = old_key.get("fingerprint") if old_key else "kein bisheriger Host-Key"
                resource = f"SSH-Host-Key pruefen und pinnen: {name} ({target['hostname']}:{target['port']})\nBisher: {previous}\nNeuer Fingerprint: {fingerprint}\nAlgorithmus: {key_type}\nPublic Key: {encoded}\nNur freigeben, wenn dieser Fingerprint zuvor unabhaengig verifiziert wurde."
                if not _owner_approval("ssh_host_key_trust", resource):
                    return False, "SSH-Host-Key wurde nicht freigegeben; der gespeicherte Pin bleibt unveraendert."
                target["host_key"] = {"type": key_type, "key": encoded, "fingerprint": fingerprint}
                _write_targets(targets)
                return True, json.dumps({"alias": name, "fingerprint": fingerprint, "trusted": True}, ensure_ascii=False)

            if action == "remove":
                resource = f"SSH-Ziel entfernen: {name} = {target['username']}@{target['hostname']}:{target['port']}"
                if not _owner_approval("ssh_target_config", resource):
                    return False, "Entfernen des SSH-Ziels wurde abgelehnt oder nicht rechtzeitig bestaetigt."
                del targets[name]
                _write_targets(targets)
                return True, f"SSH-Ziel {name} entfernt."

            if not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND_CHARS or "\x00" in command or "\r" in command or "\n" in command:
                return False, f"command muss ein einzeiliger SSH-Befehl mit 1 bis {MAX_COMMAND_CHARS} Zeichen ohne NUL sein."
            if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 300:
                return False, "timeout muss eine ganze Zahl zwischen 1 und 300 Sekunden sein."
            pinned = target.get("host_key")
            if not pinned:
                return False, f"SSH-Ziel {name} hat keinen verifizierten Host-Key. Nutze erst discover, vergleiche den Fingerprint unabhaengig und rufe danach trust auf."
            ssh = shutil.which("ssh")
            if not ssh:
                return False, "OpenSSH ssh ist lokal nicht installiert oder nicht im PATH."
            destination = f"{target['username']}@{target['hostname']}"
            resource = (
                f"Remote-Befehl ausfuehren: {name} ({destination}:{target['port']})\n"
                f"Befehl:\n{command.strip()}\n"
                f"Gepinnter Host-Fingerprint: {pinned['fingerprint']}\n"
                f"Timeout: {timeout}s"
            )
            if not _owner_approval("ssh_remote_command", resource):
                return False, "SSH-Remote-Befehl wurde abgelehnt oder nicht rechtzeitig bestaetigt; es wurde keine Verbindung gestartet."
            known_hosts = _known_hosts_file(targets)
            try:
                argv = [
                    ssh, "-F", "none", "-T", "-p", str(target["port"]),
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
                    "-o", f"HostKeyAlias=infliction-{name}",
                    "-o", "ConnectTimeout=10",
                ]
                if target.get("identity_file"):
                    argv += ["-i", target["identity_file"], "-o", "IdentitiesOnly=yes"]
                argv += [destination, command.strip()]
                from platform_tools import _run_shell_capture

                result = _run_shell_capture(
                    argv, ws=ws, cwd=Path(ws.root), timeout=timeout, input_text=None,
                    cancel_event=getattr(context, "cancel_event", None), env=None,
                )
                payload = {
                    "target": name, "status": result.get("status"),
                    "exit_code": result.get("exit_code"),
                    "stdout": result.get("stdout", ""), "stderr": result.get("stderr", ""),
                    "stdout_truncated": result.get("stdout_truncated", False),
                    "stderr_truncated": result.get("stderr_truncated", False),
                    "stdout_artifact": result.get("stdout_path", ""),
                    "stderr_artifact": result.get("stderr_path", ""),
                }
                ok = result.get("status") == "completed" and result.get("exit_code") == 0
                return ok, _bounded_output(payload)
            finally:
                known_hosts.unlink(missing_ok=True)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return False, f"SSH-Fehler: {type(exc).__name__}: {exc}"
