from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


_MAX_OUTPUT_CHARS = 12_000
_INSTALL_TIMEOUT_SECONDS = 600
_SUPPORTED = {"npm", "pnpm", "yarn", "uv", "pip", "cargo", "nuget", "go", "swiftpm", "maven", "gradle"}
_ENV_REFERENCE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_GRADLE_INIT_PLACEHOLDER = "<infliction-generated-init-script>"
_GRADLE_INIT_SCRIPT = """gradle.beforeProject { project ->
    if (__STRICT_LOCKING__) {
        project.dependencyLocking {
            lockAllConfigurations()
            lockMode = LockMode.STRICT
        }
    }
    project.tasks.register('inflictionResolveAllConfigurations') {
        doLast {
            project.configurations.findAll { it.canBeResolved }.each { configuration ->
                configuration.resolve()
            }
        }
    }
}
"""


def _gradle_init_script(strict_locking: bool) -> str:
    return _GRADLE_INIT_SCRIPT.replace(
        "__STRICT_LOCKING__", "true" if strict_locking else "false",
    )


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} muss ein JSON-Objekt enthalten.")
    return value


def _read_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        value = tomllib.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} muss ein TOML-Objekt enthalten.")
    return value


def _validate_go_sum(path: Path) -> None:
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        fields = line.split()
        if (len(fields) != 3 or not fields[0] or not fields[1]
                or not re.fullmatch(r"h1:[A-Za-z0-9+/]+={0,2}", fields[2])):
            raise ValueError(f"go.sum hat ein ungültiges Prüfsummenformat in Zeile {line_number}.")


def _go_mod_replacements(manifest: Path, executable: str) -> list[dict[str, Any]]:
    environment = os.environ.copy()
    environment.update({"GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": ""})
    completed = subprocess.run(
        _manager_argv(executable, ["mod", "edit", "-json", str(manifest)]),
        cwd=str(manifest.parent), env=environment, shell=False,
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=20, check=False,
    )
    if completed.returncode != 0:
        detail = _bounded_output(completed.stderr or completed.stdout)
        raise ValueError("go.mod konnte nicht mit go mod edit geparst werden: " + detail[-1000:])
    data = json.loads(completed.stdout or "{}")
    if not isinstance(data, dict):
        raise ValueError("go mod edit lieferte keine gültige Replace-Tabelle.")
    replace_rows = data.get("Replace") or []
    if not isinstance(replace_rows, list):
        raise ValueError("go mod edit lieferte keine gültige Replace-Tabelle.")
    replacements: list[dict[str, Any]] = []
    for row in replace_rows:
        if not isinstance(row, dict):
            raise ValueError("go.mod enthält eine ungültige replace-Direktive.")
        old, new = row.get("Old"), row.get("New")
        if not isinstance(old, dict) or not isinstance(new, dict):
            raise ValueError("go.mod enthält eine unvollständige replace-Direktive.")
        if new.get("Version"):
            continue
        raw_path = str(new.get("Path") or "").strip()
        if not raw_path:
            raise ValueError("go.mod enthält eine lokale replace-Direktive ohne Pfad.")
        replacement_dir = Path(raw_path)
        if not replacement_dir.is_absolute():
            replacement_dir = manifest.parent / replacement_dir
        replacement_dir = replacement_dir.resolve(strict=True)
        if not replacement_dir.is_dir():
            raise ValueError(f"Lokales Go-Replace-Ziel ist kein Ordner: {replacement_dir}")
        replacement_mod = replacement_dir / "go.mod"
        if not replacement_mod.is_file():
            raise ValueError(f"Lokales Go-Replace-Ziel hat keine go.mod: {replacement_dir}")
        replacements.append({
            "old_path": str(old.get("Path") or ""),
            "old_version": str(old.get("Version") or ""),
            "directory": replacement_dir,
            "manifest": replacement_mod.resolve(strict=True),
        })
    return replacements


def _validate_swift_resolved(path: Path) -> dict[str, Any]:
    value = _read_json(path)
    version = value.get("version")
    if not isinstance(version, int) or version < 1:
        raise ValueError("Package.resolved benötigt eine positive numerische version.")
    pins = value.get("pins")
    if pins is None and isinstance(value.get("object"), dict):
        pins = value["object"].get("pins")
    if not isinstance(pins, list):
        raise ValueError("Package.resolved benötigt ein pins-Array.")
    for index, pin in enumerate(pins):
        state = pin.get("state") if isinstance(pin, dict) else None
        location = pin.get("location") if isinstance(pin, dict) else None
        identity = pin.get("identity", pin.get("package")) if isinstance(pin, dict) else None
        if (not isinstance(state, dict) or not isinstance(location, str) or not location.strip()
                or not isinstance(identity, str) or not identity.strip()
                or not any(isinstance(state.get(key), str) and state[key].strip()
                           for key in ("revision", "version", "branch"))):
            raise ValueError(f"Package.resolved enthält einen ungültigen Pin an Position {index}.")
    return value


def _rooted_path(ws: Any, raw_path: str) -> Path:
    root = Path(ws.root).resolve()
    target = Path(ws.resolve(str(raw_path or "."))).resolve(strict=True)
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Pfad liegt außerhalb des ausgewählten Workspace.") from exc
    return target


def _source_hosts(paths: list[Path]) -> list[str]:
    found: set[str] = set()
    for path in paths:
        try:
            raw = _expand_source_environment(path.read_text(encoding="utf-8-sig", errors="replace"))
        except OSError:
            continue
        for candidate in re.findall(r"https?://[^\s\"'<>]+", raw, flags=re.IGNORECASE):
            try:
                parsed = urlsplit(candidate.rstrip(",;)]}"))
                host = (parsed.hostname or "").casefold()
                if host:
                    port = f":{parsed.port}" if parsed.port else ""
                    found.add(f"{parsed.scheme.casefold()}://{host}{port}")
            except ValueError:
                continue
    return sorted(found)


def _expand_source_environment(raw: str) -> str:
    return _ENV_REFERENCE_RE.sub(
        lambda match: os.environ.get(match.group(1), match.group(0)), raw,
    )


def _environment_source_values(ecosystem: str, config_paths: list[Path] | None = None) -> list[tuple[str, str]]:
    npm_registry = ("NPM_CONFIG_REGISTRY", "npm_config_registry")
    keys = {
        "npm": npm_registry,
        "pnpm": npm_registry,
        "yarn": (*npm_registry, "YARN_NPM_REGISTRY_SERVER"),
        "uv": ("UV_INDEX_URL", "UV_DEFAULT_INDEX"),
        "pip": ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS"),
        "cargo": ("CARGO_REGISTRIES_CRATES_IO_INDEX",),
        "nuget": ("NUGET_RESTORE_SOURCES",),
        "go": (
            "GOPROXY", "GOSUMDB", "GOPRIVATE", "GONOPROXY", "GONOSUMDB",
            "GOINSECURE", "GOVCS", "GOPATH", "GOMODCACHE", "GOTOOLCHAIN",
            "GOWORK", "GOFLAGS", "GOENV",
        ),
        "swiftpm": (),
        "maven": (
            "MAVEN_OPTS", "MAVEN_ARGS", "MAVEN_CONFIG", "MAVEN_USER_HOME",
            "M2_HOME", "MAVEN_HOME", "JAVA_HOME", "JAVA_TOOL_OPTIONS",
        ),
        "gradle": (
            "GRADLE_USER_HOME", "GRADLE_OPTS", "JAVA_HOME", "JAVA_TOOL_OPTIONS",
            "GRADLE_RO_DEP_CACHE",
        ),
    }[ecosystem]
    referenced: set[str] = set()
    for path in config_paths or []:
        try:
            raw = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        referenced.update(_ENV_REFERENCE_RE.findall(raw))
    all_keys = list(dict.fromkeys([*keys, *sorted(referenced, key=str.casefold)]))
    if ecosystem in {"maven", "gradle"}:
        all_keys.extend(sorted(os.environ, key=str.casefold))
        all_keys = list(dict.fromkeys(all_keys))
    return [(key, os.environ.get(key, "").strip()) for key in all_keys]


def _environment_source_snapshot(ecosystem: str, config_paths: list[Path] | None = None) -> str:
    encoded = json.dumps(
        _environment_source_values(ecosystem, config_paths), ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _environment_source_hosts(ecosystem: str, config_paths: list[Path] | None = None) -> set[str]:
    found: set[str] = set()
    for _, raw in _environment_source_values(ecosystem, config_paths):
        for candidate in re.findall(r"https?://[^\s,;]+", raw, flags=re.IGNORECASE):
            try:
                parsed = urlsplit(candidate.rstrip(",;)]}"))
                host = (parsed.hostname or "").casefold()
                port = f":{parsed.port}" if parsed.port else ""
            except ValueError:
                continue
            if host:
                found.add(f"{parsed.scheme.casefold()}://{host}{port}")
    return found


def _project_source_configs(ecosystem: str, directory: Path, root: Path) -> list[Path]:
    names = {
        "npm": (".npmrc",),
        "pnpm": (".npmrc", "pnpm-workspace.yaml", ".pnpmfile.cjs"),
        "yarn": (".npmrc", ".yarnrc", ".yarnrc.yml"),
        "uv": ("uv.toml",),
        "pip": ("pip.ini", "pip.conf", ".pip/pip.ini", ".config/pip/pip.conf"),
        "cargo": (".cargo/config.toml", ".cargo/config"),
        "nuget": ("NuGet.Config", "nuget.config"),
        "go": (),
        "swiftpm": (".swiftpm/configuration/registries.json",),
        "maven": (
            ".mvn/maven.config", ".mvn/jvm.config", ".mvn/extensions.xml", "settings.xml",
            ".mvn/wrapper/maven-wrapper.properties", ".mvn/wrapper/maven-wrapper.jar",
            "mvnw", "mvnw.cmd",
        ),
        "gradle": (
            "gradle.properties", "gradle/verification-metadata.xml", "gradle/libs.versions.toml",
            "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar",
            "gradlew", "gradlew.bat",
        ),
    }[ecosystem]
    results: set[Path] = set()
    current = directory.resolve()
    root = root.resolve()
    while True:
        try:
            current.relative_to(root)
        except ValueError:
            break
        for name in names:
            candidate = current / name
            if candidate.is_file():
                resolved = candidate.resolve(strict=True)
                try:
                    resolved.relative_to(root)
                except ValueError as exc:
                    raise ValueError(
                        f"Paketquellen-Konfiguration verweist außerhalb des Workspace: {candidate}"
                    ) from exc
                if resolved.stat().st_size > 1_048_576:
                    raise ValueError(
                        f"Paketquellen-Konfiguration überschreitet 1 MiB: {candidate.name}"
                    )
                results.add(resolved)
        if current == root:
            break
        current = current.parent
    return sorted(results, key=lambda item: item.as_posix().casefold())


def _ambient_source_configs(ecosystem: str) -> list[Path]:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    program_data = Path(os.environ.get("PROGRAMDATA", "C:/ProgramData"))
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    if ecosystem in {"npm", "pnpm"}:
        names = ("NPM_CONFIG_USERCONFIG", "npm_config_userconfig",
                 "NPM_CONFIG_GLOBALCONFIG", "npm_config_globalconfig")
        candidates = [home / ".npmrc"]
    elif ecosystem == "yarn":
        names = ("YARN_RC_FILENAME", "NPM_CONFIG_USERCONFIG", "npm_config_userconfig")
        candidates = [home / ".yarnrc.yml", home / ".yarnrc", home / ".npmrc"]
    elif ecosystem == "uv":
        names = ("UV_CONFIG_FILE",)
        candidates = [xdg_config / "uv" / "uv.toml", appdata / "uv" / "uv.toml"]
    elif ecosystem == "pip":
        names = ("PIP_CONFIG_FILE",)
        candidates = [
            appdata / "pip" / "pip.ini", program_data / "pip" / "pip.ini",
            home / "pip" / "pip.ini", home / ".config" / "pip" / "pip.conf",
            home / ".pip" / "pip.conf",
        ]
    elif ecosystem == "go":
        names = ("GOENV",)
        candidates = [home / ".netrc", home / ".gitconfig", appdata / "go" / "env"]
    elif ecosystem == "swiftpm":
        names = ()
        candidates = [home / ".swiftpm" / "configuration" / "registries.json"]
    elif ecosystem == "maven":
        names = ()
        maven_home = Path(os.environ.get("M2_HOME") or os.environ.get("MAVEN_HOME") or home / ".m2")
        user_maven_home = Path(os.environ["MAVEN_USER_HOME"]) if os.environ.get("MAVEN_USER_HOME") else home / ".m2"
        candidates = [user_maven_home / "settings.xml", maven_home / "conf" / "settings.xml"]
    elif ecosystem == "gradle":
        names = ()
        gradle_home = Path(os.environ.get("GRADLE_USER_HOME", home / ".gradle"))
        candidates = [gradle_home / "gradle.properties", *((gradle_home / "init.d").glob("*.gradle")),
                      *((gradle_home / "init.d").glob("*.gradle.kts"))]
    elif ecosystem == "cargo":
        names = ()
        cargo_home = Path(os.environ.get("CARGO_HOME", home / ".cargo"))
        candidates = [cargo_home / "config.toml", cargo_home / "config"]
    else:
        names = ("NUGET_CONFIG_FILE",)
        candidates = [appdata / "NuGet" / "NuGet.Config"]
        global_config_dir = os.environ.get("ProgramFiles(x86)")
        if global_config_dir:
            candidates.extend((Path(global_config_dir) / "NuGet" / "Config").glob("*.config"))

    for key in names:
        raw = os.environ.get(key, "").strip()
        if raw:
            expanded = os.path.expandvars(os.path.expanduser(raw.strip('"')))
            candidates.append(Path(expanded))

    results: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if resolved.is_file():
            if resolved.stat().st_size > 1_048_576:
                raise ValueError(f"Paketquellen-Konfiguration überschreitet 1 MiB: {resolved.name}")
            results.add(resolved)
    return sorted(results, key=lambda item: item.as_posix().casefold())


def _fingerprint(paths: list[Path], root: Path) -> str:
    rows = []
    for path in sorted(set(paths), key=lambda item: item.as_posix().casefold()):
        resolved = path.resolve(strict=True)
        try:
            relative = resolved.relative_to(root).as_posix()
        except ValueError:
            relative = "external:" + hashlib.sha256(
                str(resolved).casefold().encode("utf-8", errors="replace")
            ).hexdigest()
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        rows.append((relative, digest))
    encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _manager_executable(name: str) -> str:
    executable = shutil.which(name)
    if not executable:
        raise FileNotFoundError(f"Paketmanager '{name}' ist nicht im PATH verfügbar.")
    return str(Path(executable).resolve())


def _manager_argv(executable: str, arguments: list[str]) -> list[str]:
    if os.name == "nt" and Path(executable).suffix.casefold() in {".bat", ".cmd"}:
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", executable, *arguments]
    return [executable, *arguments]


def _project_directory(target: Path) -> tuple[Path, Path | None]:
    if target.is_file():
        return target.parent, target
    if not target.is_dir():
        raise ValueError("Der angegebene Pfad ist weder Datei noch Verzeichnis.")
    return target, None


def _xml_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1].casefold()


def _maven_pom_inputs(selected: Path, workspace_root: Path) -> list[Path]:
    pending = [selected.resolve(strict=True)]
    found: set[Path] = set()
    while pending:
        pom = pending.pop().resolve(strict=True)
        if pom in found:
            continue
        if len(found) >= 1_000:
            raise ValueError("Maven-Reaktor enthält mehr als 1000 POM-Dateien; Analyse eingrenzen.")
        if pom.stat().st_size > 1_048_576:
            raise ValueError(f"Maven-POM überschreitet 1 MiB: {pom.name}")
        found.add(pom)
        try:
            root = ET.fromstring(pom.read_bytes())
        except ET.ParseError as exc:
            raise ValueError(f"Maven-POM ist ungültiges XML: {pom.name}: {exc}") from exc
        for element in root.iter():
            name = _xml_name(element)
            if name == "module" and element.text and element.text.strip():
                candidate = (pom.parent / element.text.strip()).resolve()
                if candidate.suffix.casefold() != ".xml":
                    candidate /= "pom.xml"
                if candidate.is_file():
                    pending.append(candidate)
        for parent in (element for element in root if _xml_name(element) == "parent"):
            relative = next((child for child in parent if _xml_name(child) == "relativepath"), None)
            raw = (relative.text if relative is not None else "../pom.xml") or ""
            raw = raw.strip()
            if raw:
                candidate = (pom.parent / raw).resolve()
                if candidate.is_dir():
                    candidate /= "pom.xml"
                if candidate.is_file():
                    pending.append(candidate)
    return sorted(found, key=lambda item: item.as_posix().casefold())


def _walk_build_inputs(directory: Path, workspace_root: Path, ecosystems: set[str]) -> list[Path]:
    ignored = {".git", ".gradle", "build", "target", "node_modules", "vendor", "dist", "release"}
    wanted = {
        "gradle": lambda path: (
            path.name.casefold() in {"gradle.properties", "gradle.lockfile", "libs.versions.toml"}
            or path.name.casefold().endswith((".gradle", ".gradle.kts", ".lockfile"))
            or path.name.casefold() in {"gradle-wrapper.properties", "gradle-wrapper.jar", "verification-metadata.xml", "gradlew", "gradlew.bat"}
            or path.suffix.casefold() in {".kt", ".java"} and "buildsrc" in {part.casefold() for part in path.parts}
        ),
        "maven": lambda path: (
            path.name.casefold() in {"pom.xml", "maven.config", "jvm.config", "extensions.xml", "maven-wrapper.properties", "maven-wrapper.jar", "mvnw", "mvnw.cmd"}
        ),
    }
    predicates = [wanted[name] for name in ecosystems]
    collected: list[Path] = []
    total_bytes = 0
    for current, dirs, filenames in os.walk(directory, followlinks=False):
        dirs[:] = [name for name in dirs if name.casefold() not in ignored]
        base = Path(current)
        for filename in filenames:
            candidate = base / filename
            if not any(predicate(candidate) for predicate in predicates):
                continue
            resolved = candidate.resolve(strict=True)
            try:
                resolved.relative_to(workspace_root)
            except ValueError as exc:
                raise ValueError(f"Build-Eingabe liegt außerhalb des ausgewählten Workspace: {candidate}") from exc
            size = resolved.stat().st_size
            if size > 1_048_576:
                raise ValueError(f"Build-Eingabe überschreitet 1 MiB: {candidate.name}")
            total_bytes += size
            if len(collected) >= 2_000 or total_bytes > 32 * 1_048_576:
                raise ValueError("Build-Eingaben überschreiten 2000 Dateien oder 32 MiB; Projekt eingrenzen.")
            collected.append(resolved)
    return sorted(set(collected), key=lambda item: item.as_posix().casefold())


def _nearest_wrapper(directory: Path, workspace_root: Path, names: tuple[str, ...]) -> Path | None:
    current = directory.resolve()
    workspace_root = workspace_root.resolve()
    while True:
        for name in names:
            candidate = current / name
            if candidate.is_file():
                resolved = candidate.resolve(strict=True)
                try:
                    resolved.relative_to(workspace_root)
                except ValueError as exc:
                    raise ValueError(f"Paketmanager-Wrapper liegt außerhalb des Workspace: {candidate}") from exc
                return resolved
        if current == workspace_root:
            return None
        try:
            current = current.parent
            current.relative_to(workspace_root)
        except ValueError:
            return None


def _gradle_project_root(directory: Path, selected_file: Path | None, workspace_root: Path) -> Path:
    current = directory.resolve(strict=True)
    workspace_root = workspace_root.resolve(strict=True)
    fallback: Path | None = None
    while True:
        if any((current / name).is_file() for name in ("settings.gradle", "settings.gradle.kts")):
            return current
        if any((current / name).is_file() for name in ("build.gradle", "build.gradle.kts")):
            if fallback is None:
                fallback = current
        if current == workspace_root:
            break
        current = current.parent
    if fallback is not None:
        return fallback
    raise ValueError("Gradle benötigt settings.gradle(.kts) oder build.gradle(.kts) im ausgewählten Projekt.")


def _required_file(directory: Path, name: str) -> Path:
    path = directory / name
    if not path.is_file():
        raise ValueError(f"Erforderliche Projektdatei fehlt: {name}")
    resolved = path.resolve(strict=True)
    try:
        resolved.relative_to(directory.resolve())
    except ValueError as exc:
        raise ValueError(f"Projektdatei verweist außerhalb des ausgewählten Ordners: {name}") from exc
    return resolved


def _validate_requirements_lock(path: Path, directory: Path) -> None:
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        lowered = line.casefold()
        if lowered.startswith(("-r ", "--requirement ", "-c ", "--constraint ")):
            raise ValueError(
                f"Requirements-Datei-Includes sind derzeit nicht unterstützt (Zeile {line_number}); "
                "jede gelesene Eingabe muss im Freigabe-Snapshot stehen."
            )
        if lowered.startswith("--trusted-host"):
            raise ValueError(
                f"--trusted-host wird nicht unterstützt (Zeile {line_number}), "
                "weil dadurch die TLS-Quellenprüfung abgeschwächt würde."
            )
        if (" @ http://" in lowered or lowered.startswith("http://")
                or "git+http://" in lowered or "--index-url http://" in lowered
                or "--extra-index-url http://" in lowered):
            raise ValueError(
                f"Unsichere HTTP-Paketquelle in requirements-Datei (Zeile {line_number}); "
                "verwende HTTPS oder eine vertrauenswürdige lokale Quelle."
            )
        if lowered.startswith(("--index-url ", "--extra-index-url ", "--find-links ")):
            # The exact source host is shown in the one-shot approval popup.
            continue


def _is_package_workspace(package: dict[str, Any], directory: Path) -> bool:
    workspaces = package.get("workspaces")
    return bool(workspaces) or (directory / "pnpm-workspace.yaml").is_file()


def _package_workspace(
    directory: Path, root: Path, selected_manifest: Path | None,
) -> tuple[Path, Path, dict[str, Any], list[Path]]:
    current = directory.resolve(strict=True)
    workspace_root: Path | None = None
    workspace_manifest: Path | None = None
    workspace_package: dict[str, Any] | None = None
    while True:
        candidate = current / "package.json"
        if candidate.is_file():
            data = _read_json(candidate)
            if _is_package_workspace(data, current):
                workspace_root = current
                workspace_manifest = candidate.resolve(strict=True)
                workspace_package = data
                break
        if current == root:
            break
        try:
            current = current.parent
            current.relative_to(root)
        except ValueError:
            break

    if workspace_root is not None and workspace_manifest is not None:
        directory = workspace_root
        manifest = workspace_manifest
        package = workspace_package or {}
        ignored = {".git", ".infliction", ".yarn", ".pnpm-store", "node_modules",
                   "build", "coverage", "dist", "release"}
        manifests: list[Path] = []
        for candidate in directory.rglob("package.json"):
            if any(part.casefold() in ignored for part in candidate.relative_to(directory).parts):
                continue
            resolved = candidate.resolve(strict=True)
            try:
                resolved.relative_to(directory)
            except ValueError as exc:
                raise ValueError(f"Workspace-Paketmanifest liegt außerhalb des Projekts: {candidate}") from exc
            if resolved.stat().st_size > 1_048_576:
                raise ValueError(f"Workspace-Paketmanifest überschreitet 1 MiB: {candidate}")
            manifests.append(resolved)
            if len(manifests) > 5_000:
                raise ValueError("Workspace enthält mehr als 5000 package.json-Dateien; Installationsumfang eingrenzen.")
        if manifest not in manifests:
            manifests.append(manifest)
        return directory, manifest, package, sorted(set(manifests), key=lambda item: item.as_posix().casefold())

    manifest = selected_manifest or (directory / "package.json")
    manifest = manifest.resolve(strict=True) if manifest.is_file() else _required_file(directory, "package.json")
    package = _read_json(manifest)
    return directory.resolve(strict=True), manifest, package, [manifest]


def _resolve_plan(
    ws: Any, ecosystem: str, raw_path: str, allow_build_scripts: bool,
) -> dict[str, Any]:
    if not isinstance(allow_build_scripts, bool):
        raise ValueError("allow_build_scripts muss ein JSON-Boolean sein.")
    ecosystem = str(ecosystem or "").strip().casefold()
    if ecosystem not in _SUPPORTED:
        raise ValueError("Unterstützt werden npm, pnpm, yarn, uv, pip, cargo, nuget, go, swiftpm, maven und gradle.")
    if allow_build_scripts and ecosystem not in {"npm", "pnpm", "yarn", "uv", "pip"}:
        raise ValueError("allow_build_scripts gilt nur für npm, pnpm, yarn, uv oder pip.")
    root = Path(ws.root).resolve()
    target = _rooted_path(ws, raw_path)
    directory, selected_file = _project_directory(target)
    manifests: list[Path] = []
    locks: list[Path] = []
    writes: list[str] = []
    notes: list[str] = []
    source_files: list[Path] = []
    manager_executable: str | None = None
    local_replacements: list[dict[str, Any]] = []
    generated_init_script: str | None = None
    scripts_always_run = False

    if ecosystem in {"npm", "pnpm", "yarn"}:
        directory, manifest, package, package_manifests = _package_workspace(
            directory, root,
            selected_file if selected_file and selected_file.name.casefold() == "package.json" else None,
        )
        package_manager = str(package.get("packageManager") or "").strip().casefold()
        if ecosystem == "npm":
            if package_manager and not package_manager.startswith("npm@"):
                raise ValueError(f"package.json verlangt {package_manager}; npm ci wäre der falsche Paketmanager.")
            lock_name = "npm-shrinkwrap.json" if (directory / "npm-shrinkwrap.json").is_file() else "package-lock.json"
        elif ecosystem == "pnpm":
            if package_manager and not package_manager.startswith("pnpm@"):
                raise ValueError(f"package.json verlangt {package_manager}; pnpm install wäre der falsche Paketmanager.")
            lock_name = "pnpm-lock.yaml"
        else:
            if package_manager and not package_manager.startswith("yarn@"):
                raise ValueError(f"package.json verlangt {package_manager}; yarn install wäre der falsche Paketmanager.")
            lock_name = "yarn.lock"
        lock = _required_file(directory, lock_name)
        if ecosystem == "npm":
            lock_data = _read_json(lock)
            version = lock_data.get("lockfileVersion")
            if version not in {1, 2, 3}:
                raise ValueError(f"Nicht unterstützte npm-Lockfile-Version: {version!r}")
            executable = _manager_executable("npm")
            arguments = ["ci"]
            if not allow_build_scripts:
                arguments.append("--ignore-scripts")
            arguments.extend(["--no-audit", "--fund=false"])
            notes.append("npm-Lifecycle-Skripte " + ("dürfen laufen" if allow_build_scripts else "sind deaktiviert"))
            writes.extend(["node_modules/ (npm ci ersetzt den vorhandenen Ordner)", "npm-Cache"])
        elif ecosystem == "pnpm":
            lock_text = lock.read_text(encoding="utf-8-sig", errors="replace")
            if not re.search(r"(?m)^lockfileVersion:\s*['\"]?\d+(?:\.\d+)?", lock_text):
                raise ValueError("pnpm-lock.yaml hat kein unterstütztes lockfileVersion-Feld.")
            executable = _manager_executable("pnpm")
            arguments = ["install", "--frozen-lockfile"]
            if not allow_build_scripts:
                arguments.extend(["--ignore-scripts", "--ignore-pnpmfile"])
            notes.append("pnpm-Installationsskripte/Builds und pnpmfile-Hooks " + (
                "dürfen laufen" if allow_build_scripts else "sind deaktiviert"
            ))
            if package_manager:
                notes.append(f"Deklarierter Paketmanager: {package_manager}")
            writes.extend(["node_modules/ und pnpm Virtual Store", "pnpm-Store/Cache"])
        else:
            lock_text = lock.read_text(encoding="utf-8-sig", errors="replace")
            classic = lock_text.lstrip().startswith("# yarn lockfile v1")
            modern = bool(re.search(r"(?m)^__metadata:\s*$", lock_text))
            if not classic and not modern:
                raise ValueError("Yarn-Version des yarn.lock ist unbekannt; Classic-v1- oder Berry-Metadaten fehlen.")
            declared_major: int | None = None
            if package_manager:
                match = re.match(r"^yarn@(\d+)(?:\.|$)", package_manager)
                if not match:
                    raise ValueError(f"Yarn packageManager-Version ist ungültig: {package_manager}")
                declared_major = int(match.group(1))
                if (declared_major == 1) != classic:
                    raise ValueError("packageManager-Version und yarn.lock-Format widersprechen sich.")
            executable = _manager_executable("yarn")
            if classic:
                arguments = ["install", "--frozen-lockfile"]
                if not allow_build_scripts:
                    arguments.append("--ignore-scripts")
            else:
                arguments = ["install", "--immutable"]
                if not allow_build_scripts:
                    arguments.append("--mode=skip-build")
            notes.append("Yarn-Installations- und Build-Skripte " + (
                "dürfen entsprechend der Projektkonfiguration laufen" if allow_build_scripts
                else "sind für diesen Lauf deaktiviert"
            ))
            if package_manager:
                notes.append(f"Deklarierter Paketmanager: {package_manager}")
            writes.extend(["node_modules/ oder PnP-Link-Artefakte", ".yarn-Cache"])
        argv = _manager_argv(executable, arguments)
        source_files = [lock]
        manifests.extend(package_manifests)
        locks.append(lock)
    elif ecosystem == "uv":
        manifest = _required_file(directory, "pyproject.toml")
        lock = _required_file(directory, "uv.lock")
        _read_toml(manifest)
        _read_toml(lock)
        executable = _manager_executable("uv")
        arguments = ["sync", "--locked", "--inexact", "--no-install-workspace"]
        if not allow_build_scripts:
            arguments.append("--no-build")
        argv = _manager_argv(executable, arguments)
        writes.extend([".venv/", "uv-Cache"])
        notes.append("Source-Builds " + ("dürfen laufen" if allow_build_scripts else "sind deaktiviert"))
        source_files = [lock]
        manifests.append(manifest)
        locks.append(lock)
    elif ecosystem == "pip":
        manifest = next((directory / name for name in ("requirements.lock", "requirements.txt")
                         if (directory / name).is_file()), None)
        if manifest is None:
            raise ValueError("requirements.lock oder requirements.txt fehlt.")
        manifest = manifest.resolve(strict=True)
        try:
            manifest.relative_to(directory.resolve())
        except ValueError as exc:
            raise ValueError("Requirements-Datei liegt außerhalb des ausgewählten Projektordners.") from exc
        _validate_requirements_lock(manifest, directory)
        venv = directory / ".venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            raise ValueError("Für pip muss eine Projektumgebung unter .venv bereits vorhanden sein.")
        python_resolved = python.resolve(strict=True)
        try:
            venv.resolve().relative_to(root)
        except ValueError as exc:
            raise ValueError(".venv liegt außerhalb des ausgewählten Workspace.") from exc
        argv = [str(python_resolved), "-m", "pip", "install", "--require-hashes", "-r", str(manifest)]
        if not allow_build_scripts:
            argv.append("--only-binary=:all:")
        writes.extend([".venv/", "pip-Cache"])
        notes.append("pip verlangt Hashes für alle Pakete; fehlende Hashes brechen die Installation ab")
        notes.append("Source-Builds " + ("dürfen laufen" if allow_build_scripts else "sind deaktiviert"))
        source_files = [manifest]
        manifests.append(manifest)
        executable = str(python_resolved)
    elif ecosystem == "cargo":
        manifest = selected_file if selected_file and selected_file.name.casefold() == "cargo.toml" else directory / "Cargo.toml"
        manifest = manifest.resolve(strict=True) if manifest.is_file() else _required_file(directory, "Cargo.toml")
        lock = _required_file(manifest.parent, "Cargo.lock")
        _read_toml(manifest)
        _read_toml(lock)
        executable = _manager_executable("cargo")
        argv = _manager_argv(executable, ["fetch", "--locked", "--manifest-path", str(manifest)])
        writes.extend(["Cargo-Download-Cache", "Cargo-Git-Cache"])
        notes.append("cargo fetch lädt Quellen aus dem Lockfile; Build-Skripte werden nicht ausgeführt")
        source_files = [lock]
        manifests.append(manifest)
        locks.append(lock)
    elif ecosystem == "go":
        manifest = _required_file(directory, "go.mod")
        lock = _required_file(manifest.parent, "go.sum")
        if manifest.stat().st_size > 1_048_576 or lock.stat().st_size > 16_777_216:
            raise ValueError("go.mod darf höchstens 1 MiB und go.sum höchstens 16 MiB groß sein.")
        _validate_go_sum(lock)
        manager_executable = _manager_executable("go")
        local_replacements = _go_mod_replacements(manifest, manager_executable)
        argv = _manager_argv(manager_executable, ["mod", "download", "all"])
        writes.extend(["Go-Modulcache (GOMODCACHE/GOPATH)"])
        notes.extend([
            "Go lädt den vollständigen Versionsgraphen aus go.mod/go.sum und prüft Modul-Hashes.",
            "Der Download läuft aus einer temporären Kopie; go.mod/go.sum im Projekt bleiben unverändert.",
            "Laufumgebung: GOTOOLCHAIN=local, GOWORK=off, GOFLAGS leer; maßgeblich sind go.mod und go.sum des ausgewählten Moduls.",
        ])
        if local_replacements:
            notes.append("Lokale replace-Ziele werden für den isolierten Download auf ihre geprüften absoluten Pfade abgebildet.")
        gopath = os.environ.get("GOPATH", str(Path.home() / "go")).split(os.pathsep)[0]
        gomodcache = os.environ.get("GOMODCACHE", str(Path(gopath) / "pkg" / "mod"))
        notes.append(f"Go-Modulcache: {gomodcache}")
        source_files = [manifest, lock]
        manifests.extend([manifest, *(item["manifest"] for item in local_replacements)])
        locks.append(lock)
    elif ecosystem == "swiftpm":
        manifest = _required_file(directory, "Package.swift")
        lock = _required_file(manifest.parent, "Package.resolved")
        if manifest.stat().st_size > 1_048_576 or lock.stat().st_size > 16_777_216:
            raise ValueError("Package.swift darf höchstens 1 MiB und Package.resolved höchstens 16 MiB groß sein.")
        _validate_swift_resolved(lock)
        manager_executable = _manager_executable("swift")
        argv = _manager_argv(manager_executable, [
            "package", "--package-path", str(manifest.parent), "resolve", "--force-resolved-versions",
        ])
        writes.extend([".build/repositories und .build/checkouts", "SwiftPM-Paketcache"])
        notes.extend([
            "SwiftPM verwendet ausschließlich Package.resolved-Pins und bricht bei veraltetem Lockfile ab.",
            "Swift wertet Package.swift als ausführbares Manifest aus; der Freigabe-Popup autorisiert diesen Projektcode.",
        ])
        source_files = [manifest, lock]
        manifests.append(manifest)
        locks.append(lock)
    elif ecosystem == "maven":
        if selected_file and selected_file.name.casefold() == "pom.xml":
            pom = selected_file.resolve(strict=True)
        else:
            pom = _required_file(directory, "pom.xml")
        try:
            pom.relative_to(root)
        except ValueError as exc:
            raise ValueError("Maven-POM liegt außerhalb des ausgewählten Workspace.") from exc
        pom_inputs = _maven_pom_inputs(pom, root)
        wrapper = _nearest_wrapper(pom.parent, root, ("mvnw.cmd", "mvnw"))
        executable = str(wrapper) if wrapper else _manager_executable("mvn")
        argv = _manager_argv(executable, [
            "-B", "-C", "-f", str(pom),
            "org.apache.maven.plugins:maven-dependency-plugin:3.11.0:go-offline",
        ])
        writes.extend(["Maven-Lokales Repository (MAVEN_OPTS/settings.xml können den Pfad ändern)"])
        notes.extend([
            "Maven besitzt kein natives Dependency-Lockfile; das Ergebnis kann sich bei Versionsbereichen, SNAPSHOTs oder geänderten Repositories ändern.",
            "-C verlangt strenge Prüfsummen, pinnt jedoch keine Versionen und ersetzt kein Lockfile.",
            "Der fest versionierte dependency:go-offline-Aufruf lädt Projekt-, Plugin- und Report-Abhängigkeiten des ausgewählten Maven-Reaktors.",
        ])
        manifests.extend(pom_inputs)
        source_files = pom_inputs
        scripts_always_run = True
        directory = pom.parent
    elif ecosystem == "gradle":
        directory = _gradle_project_root(directory, selected_file, root)
        build_inputs = _walk_build_inputs(directory, root, {"gradle"})
        build_files = [
            path for path in build_inputs
            if path.name.casefold() in {
                "settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts",
                "gradle.properties", "libs.versions.toml", "gradle-wrapper.properties",
            } or path.name.casefold().endswith((".gradle", ".gradle.kts"))
        ]
        if not build_files:
            raise ValueError("Gradle-Projektdateien fehlen im ausgewählten Build-Root.")
        lock_candidates = [path for path in build_inputs if path.name.casefold() == "gradle.lockfile"]
        verification = directory / "gradle" / "verification-metadata.xml"
        if verification.is_file():
            try:
                parsed_verification = ET.parse(verification).getroot()
            except ET.ParseError as exc:
                raise ValueError(f"gradle/verification-metadata.xml ist ungültiges XML: {exc}") from exc
            if _xml_name(parsed_verification) != "verification-metadata":
                raise ValueError("gradle/verification-metadata.xml hat kein verification-metadata-Wurzelelement.")
            if verification.resolve(strict=True) not in build_inputs:
                build_inputs.append(verification.resolve(strict=True))
        wrapper = _nearest_wrapper(directory, root, ("gradlew.bat", "gradlew"))
        executable = str(wrapper) if wrapper else _manager_executable("gradle")
        strict_locking = bool(lock_candidates)
        generated_init_script = _gradle_init_script(strict_locking)
        arguments = ["--no-daemon", "--no-configuration-cache"]
        if verification.is_file():
            arguments.append("--dependency-verification=strict")
        arguments.extend(["--init-script", _GRADLE_INIT_PLACEHOLDER, "inflictionResolveAllConfigurations"])
        argv = _manager_argv(executable, arguments)
        writes.extend(["Gradle dependency cache", "Gradle metadata/cache"])
        if strict_locking:
            notes.append("Vorhandene gradle.lockfile-Dateien werden durch strict locking für alle auflösbaren Projektkonfigurationen erzwungen.")
        else:
            notes.append("Kein gradle.lockfile gefunden; Gradle löst Versionsbereiche ohne Versions-Pinning auf.")
        if verification.is_file():
            locks.append(verification.resolve(strict=True))
            notes.append("gradle/verification-metadata.xml wird mit Gradles strict dependency verification erzwungen.")
        else:
            notes.append("Keine gradle/verification-metadata.xml gefunden; Artefakt-Prüfsummen werden nicht projektseitig verifiziert.")
        notes.extend([
            "Das temporäre, im Freigabe-Popup vollständig angezeigte Init-Skript erzwingt Locking und löst jede als resolvable markierte Projektkonfiguration im erfassten Build auf.",
            "Build-, Settings-, Plugin- und Init-Skripte werden mit Benutzerrechten ausgeführt; Buildscript-/Plugin-Classpaths können zusätzliche Abhängigkeiten auflösen.",
        ])
        manifests.extend(build_files)
        locks.extend(lock_candidates)
        source_files = build_inputs
        scripts_always_run = True
    else:
        if selected_file and selected_file.suffix.casefold() in {".csproj", ".fsproj"}:
            project = selected_file
        else:
            candidates = sorted(
                [*directory.glob("*.csproj"), *directory.glob("*.fsproj")],
                key=lambda item: item.name.casefold(),
            )
            if len(candidates) != 1:
                raise ValueError("Für NuGet muss genau ein .csproj- oder .fsproj-Projektpfad angegeben sein.")
            project = candidates[0].resolve(strict=True)
        try:
            project.relative_to(root)
        except ValueError as exc:
            raise ValueError("NuGet-Projektdatei liegt außerhalb des ausgewählten Workspace.") from exc
        lock = _required_file(project.parent, "packages.lock.json")
        _read_json(lock)
        executable = _manager_executable("dotnet")
        argv = _manager_argv(executable, ["restore", str(project), "--locked-mode", "--nologo"])
        writes.extend(["obj/project.assets.json", "NuGet-Paketcache"])
        notes.append("NuGet.Config-Projekt-/Benutzerquellen werden verwendet")
        source_files = [lock]
        manifests.append(project)
        locks.append(lock)
        directory = project.parent

    if ecosystem == "npm":
        notes.append("npm verwendet registrierte Quellen aus npmrc und npm-Konfiguration")
    elif ecosystem == "pnpm":
        notes.append("pnpm verwendet registrierte Quellen aus npmrc, pnpm-Konfiguration und Lockfile")
    elif ecosystem == "yarn":
        notes.append("Yarn verwendet registrierte Quellen aus Yarn-/npm-Konfiguration und Lockfile")
    elif ecosystem == "uv":
        notes.append("uv verwendet die registrierten Quellen aus uv-/Projektkonfiguration")
    elif ecosystem == "pip":
        notes.append("pip verwendet die registrierten Quellen aus pip-/Projektkonfiguration")
    elif ecosystem == "cargo":
        notes.append("Cargo verwendet die im Lockfile und in der Cargo-Konfiguration referenzierten Quellen")
    elif ecosystem == "go":
        notes.append("Go verwendet GOPROXY/GOSUMDB; gehashte Quellkonfigurationen sind im Freigabe-Snapshot gebunden.")
    elif ecosystem == "swiftpm":
        notes.append("SwiftPM verwendet Package.resolved sowie Paket-URLs und registrierte Quellen aus Package.swift und registries.json")
    elif ecosystem == "maven":
        notes.append("Maven verwendet Paketquellen aus POMs, Wrapper-/Maven-Konfiguration und settings.xml")
    elif ecosystem == "gradle":
        notes.append("Gradle verwendet Paketquellen aus Settings-/Build-Skripten, Wrapper, init.d und Gradle-Konfiguration")

    project_config_paths = _project_source_configs(ecosystem, directory, root)
    ambient_config_paths = _ambient_source_configs(ecosystem)
    config_paths = sorted(set(project_config_paths + ambient_config_paths),
                          key=lambda item: item.as_posix().casefold())
    sources = sorted(set(_source_hosts([*source_files, *config_paths]))
                     | _environment_source_hosts(ecosystem, config_paths))
    if ecosystem == "maven":
        sources = sorted(set(sources) | {"https://repo.maven.apache.org"})
    if ecosystem == "go":
        proxy = os.environ.get("GOPROXY", "").strip()
        if not proxy or proxy == "https://proxy.golang.org,direct":
            sources = sorted(set(sources) | {"https://proxy.golang.org"})
        elif "direct" in {part.strip().casefold() for part in re.split(r"[,|]", proxy)}:
            sources = sorted(set(sources) | {"Direkte VCS-Quellen laut go.mod/go.sum"})
        sumdb_raw = os.environ.get("GOSUMDB", "").strip()
        sumdb = sumdb_raw.casefold()
        if sumdb != "off":
            database = (sumdb_raw.split("+", 1)[0].split()[0]
                        if sumdb_raw else "sum.golang.org")
            if "://" not in database:
                database = "https://" + database
            sources = sorted(set(sources) | {database})
    environment_source_snapshot = _environment_source_snapshot(ecosystem, config_paths)
    if not sources:
        sources = ["Paketmanager-Konfiguration (Projekt/Benutzerkonto)"]
    fingerprint_paths = manifests + locks + config_paths + source_files
    return {
        "ecosystem": ecosystem,
        "root": root,
        "directory": directory.resolve(strict=True),
        "manifest_paths": manifests,
        "lock_paths": locks,
        "argv": argv,
        "writes": writes,
        "notes": notes,
        "sources": sources,
        "source_config_paths": config_paths,
        "project_source_config_paths": project_config_paths,
        "ambient_source_config_paths": ambient_config_paths,
        "snapshot": _fingerprint(fingerprint_paths, root),
        "environment_source_snapshot": environment_source_snapshot,
        "fingerprint_paths": fingerprint_paths,
        "allow_build_scripts": bool(allow_build_scripts),
        "scripts_always_run": scripts_always_run,
        "generated_init_script": generated_init_script,
        "manager_executable": manager_executable,
        "local_replacements": local_replacements,
    }


def _display_workspace_path(path: Path, root: Path) -> str:
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return str(resolved)


def _approval_resource(plan: dict[str, Any]) -> str:
    def display_path(path: Path) -> str:
        return _display_workspace_path(path, plan["root"])

    command = json.dumps(plan["argv"], ensure_ascii=False)
    manifests = ", ".join(display_path(path) for path in plan["manifest_paths"])
    locks = ", ".join(display_path(path) for path in plan["lock_paths"]) or "kein Lockfile"
    source_configs = ", ".join(
        display_path(path) for path in plan["project_source_config_paths"]
    ) or "keine Projektquellen-Konfiguration gefunden"
    ambient_configs = ", ".join(
        display_path(path) for path in plan["ambient_source_config_paths"]
    ) or "keine benutzer-/systemweite Konfiguration gefunden"
    lines = [
        f"Projekt: {plan['directory']}",
        f"Paketmanager: {plan['ecosystem']}",
    ]
    if plan.get("scripts_always_run"):
        lines.extend([
            "Ausführung: Build-/Settings-/Plugin-Code wird als Teil der Abhängigkeitsauflösung immer mit den Rechten des aktuellen Benutzers ausgeführt.",
            "Mögliche Nebenwirkungen: Netzwerkzugriff und Änderungen an beliebigen vom aktuellen Benutzer beschreibbaren Pfaden; die angezeigten Schreibziele sind nur normale Paketmanager-Ziele.",
        ])
    if plan["allow_build_scripts"]:
        lines.extend([
            "Ausführung: Paketinstallationsskripte/Build-Backends können beliebigen Code "
            "mit den Rechten des aktuellen Benutzers ausführen.",
            "Mögliche Nebenwirkungen: Netzwerkzugriff und Änderungen an beliebigen vom "
            "aktuellen Benutzer beschreibbaren Pfaden; die angezeigten Schreibziele sind "
            "nur die normalen Paketmanager-Ziele.",
        ])
        if plan["ecosystem"] == "pnpm":
            lines.append("pnpmfile-Hooks können beliebigen Code mit Benutzerrechten ausführen.")
    lines.extend([
        f"Manifest: {manifests}",
        f"Lockfile: {locks}",
        f"Projektquellen-Konfiguration: {source_configs}",
        f"Benutzer-/Systemquellen-Konfiguration: {ambient_configs}",
        f"Quellen: {', '.join(plan['sources'])}",
        f"Befehl (argv, keine Shell): {command}",
        f"Geänderte Ziele: {', '.join(plan['writes'])}",
        *plan["notes"],
        f"Manifest-/Lock-/Quellen-Snapshot: {plan['snapshot']}",
        f"Paketquellen-Umgebungsfingerprint: {plan['environment_source_snapshot']}",
    ])
    if plan.get("generated_init_script"):
        lines.extend([
            "Temporäres Gradle-Init-Skript (wird exakt so ausgeführt):",
            plan["generated_init_script"].rstrip(),
        ])
    resource = "\n".join(lines)
    if len(resource) > 6_000:
        raise ValueError(
            "Freigabeplan überschreitet 6000 Zeichen und kann nicht vollständig angezeigt werden."
        )
    return resource


def _bounded_output(value: Any) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = str(value or "")
    if len(text) > _MAX_OUTPUT_CHARS:
        text = text[:_MAX_OUTPUT_CHARS] + "\n[… Ausgabe gekürzt]"
    return text


def dependency_installation_tool(
    ws: Any, *, context: Any | None = None, ecosystem: str, path: str = ".",
    allow_build_scripts: bool = False,
) -> tuple[bool, str]:
    """Install the locked project dependency graph after one explicit user approval."""
    try:
        plan = _resolve_plan(ws, ecosystem, path, allow_build_scripts)
    except (OSError, ValueError, TypeError, json.JSONDecodeError, tomllib.TOMLDecodeError,
            subprocess.TimeoutExpired) as exc:
        return False, f"Dependency-Installation nicht gestartet: {type(exc).__name__}: {exc}"

    from lab_approval import APPROVALS

    try:
        approval_resource = _approval_resource(plan)
    except ValueError as exc:
        return False, f"Dependency-Installation nicht gestartet: {exc}"

    try:
        approved = APPROVALS.request(
            pid=0,
            process_name=f"{plan['ecosystem']} Dependency-Installation",
            capabilities=["dependency_install"],
            resource=approval_resource,
        )
    except Exception as exc:
        return False, f"Dependency-Installation nicht gestartet: Freigabe-Popup fehlgeschlagen: {type(exc).__name__}: {exc}"
    if not approved:
        return False, "Dependency-Installation nicht ausgeführt: Freigabe abgelehnt oder abgelaufen."

    try:
        current = _resolve_plan(ws, ecosystem, path, allow_build_scripts)
    except (OSError, ValueError, TypeError, json.JSONDecodeError, tomllib.TOMLDecodeError,
            subprocess.TimeoutExpired) as exc:
        return False, f"Dependency-Installation abgebrochen: Projektzustand nach der Freigabe ist ungültig: {type(exc).__name__}: {exc}"
    if (current["snapshot"] != plan["snapshot"] or current["argv"] != plan["argv"]
            or current["sources"] != plan["sources"]
            or current["environment_source_snapshot"] != plan["environment_source_snapshot"]):
        return False, "Dependency-Installation abgebrochen: Manifest, Lockfile, Projektquellen-Konfiguration, Paketquellen oder Ausführungsplan hat sich seit der Freigabe geändert. Bitte erneut prüfen und freigeben."

    environment = os.environ.copy()
    environment["CI"] = "1"
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    environment["UV_NO_PROGRESS"] = "1"
    environment["DOTNET_NOLOGO"] = "1"
    if plan["ecosystem"] == "go":
        environment.update({"GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": ""})
    from tools import ToolProcessCancelled, _run_subprocess_cancellable

    staged = None
    generated_init_file: Path | None = None
    execution_argv = list(plan["argv"])
    try:
        execution_directory = plan["directory"]
        staged_go_mod_hash: str | None = None
        staged_go_sum_hash: str | None = None
        if plan.get("generated_init_script"):
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", prefix="infliction-gradle-",
                suffix=".init.gradle", delete=False,
            ) as init_file:
                init_file.write(plan["generated_init_script"])
                generated_init_file = Path(init_file.name)
            execution_argv = [
                str(generated_init_file) if value == _GRADLE_INIT_PLACEHOLDER else value
                for value in execution_argv
            ]
        if plan["ecosystem"] == "go":
            staged = tempfile.TemporaryDirectory(prefix="infliction-go-module-")
            execution_directory = Path(staged.name)
            shutil.copyfile(plan["manifest_paths"][0], execution_directory / "go.mod")
            shutil.copyfile(plan["lock_paths"][0], execution_directory / "go.sum")
            if plan["local_replacements"]:
                replacement_args = ["mod", "edit"]
                for replacement in plan["local_replacements"]:
                    old = replacement["old_path"]
                    if replacement["old_version"]:
                        old += "@" + replacement["old_version"]
                    replacement_args.append(
                        "-replace=" + old + "=" + str(replacement["directory"])
                    )
                edit_result = _run_subprocess_cancellable(
                    _manager_argv(plan["manager_executable"], replacement_args),
                    cwd=str(execution_directory), env=environment, shell=False,
                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=60, check=False,
                    cancel_event=getattr(context, "cancel_event", None),
                )
                if edit_result.returncode != 0:
                    return False, json.dumps({
                        "status": "failed", "step": "stage_local_replacements",
                        "exit_code": int(edit_result.returncode),
                        "output": "\n".join(part for part in (
                            _bounded_output(edit_result.stdout), _bounded_output(edit_result.stderr),
                        ) if part),
                    }, ensure_ascii=False)
            staged_go_mod_hash = hashlib.sha256((execution_directory / "go.mod").read_bytes()).hexdigest()
            staged_go_sum_hash = hashlib.sha256((execution_directory / "go.sum").read_bytes()).hexdigest()
        completed = _run_subprocess_cancellable(
            execution_argv, cwd=str(execution_directory), env=environment,
            shell=False, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=_INSTALL_TIMEOUT_SECONDS, check=False,
            cancel_event=getattr(context, "cancel_event", None),
        )
        if plan["ecosystem"] == "go":
            current_stage_mod = hashlib.sha256((execution_directory / "go.mod").read_bytes()).hexdigest()
            current_stage_sum = hashlib.sha256((execution_directory / "go.sum").read_bytes()).hexdigest()
            if current_stage_mod != staged_go_mod_hash:
                return False, "Go-Download abgebrochen: go.mod müsste geändert werden; die Projektdatei blieb unverändert."
            if current_stage_sum != staged_go_sum_hash:
                return False, "Go-Download abgebrochen: go.sum enthält nicht alle benötigten Prüfsummen; die Projektdatei blieb unverändert."
    except ToolProcessCancelled as exc:
        output = "\n".join(part for part in (
            _bounded_output(exc.stdout), _bounded_output(exc.stderr),
        ) if part)
        return False, json.dumps({
            "status": "cancelled", "command": execution_argv, "output": output,
        }, ensure_ascii=False)
    except subprocess.TimeoutExpired as exc:
        output = "\n".join(part for part in (
            _bounded_output(exc.stdout), _bounded_output(exc.stderr),
        ) if part)
        return False, json.dumps({
            "status": "timeout", "timeout_seconds": _INSTALL_TIMEOUT_SECONDS,
            "command": execution_argv, "output": output,
        }, ensure_ascii=False)
    except OSError as exc:
        return False, f"Paketmanager konnte nicht gestartet werden: {type(exc).__name__}: {exc}"
    finally:
        if staged is not None:
            staged.cleanup()
        if generated_init_file is not None:
            generated_init_file.unlink(missing_ok=True)

    try:
        post_snapshot = _fingerprint(plan["fingerprint_paths"], plan["root"])
    except (OSError, ValueError) as exc:
        return False, f"Installation lief, aber Manifest-/Lock-/Quellen-Readback fehlgeschlagen: {type(exc).__name__}: {exc}"
    if post_snapshot != plan["snapshot"]:
        return False, "Installation lief, hat aber ein Manifest, Lockfile oder eine Projektquellen-Konfiguration verändert. Das unerwartete Ergebnis wurde gemeldet; der Ausgangszustand muss geprüft werden."

    output = "\n".join(part for part in (
        _bounded_output(completed.stdout), _bounded_output(completed.stderr),
    ) if part)
    result = {
        "status": ("fetched" if plan["ecosystem"] in {"cargo", "go"}
                   else "resolved" if plan["ecosystem"] == "swiftpm"
                   else "resolved_verified" if plan["ecosystem"] == "gradle"
                   and any(path.name.casefold() == "gradle.lockfile" for path in plan["lock_paths"])
                   and any(path.name.casefold() == "verification-metadata.xml" for path in plan["lock_paths"])
                   else "resolved_locked" if plan["ecosystem"] == "gradle"
                   and any(path.name.casefold() == "gradle.lockfile" for path in plan["lock_paths"])
                   else "resolved_unlocked" if plan["ecosystem"] == "gradle"
                   else "resolved_unlocked" if plan["ecosystem"] == "maven"
                   else "installed")
        if completed.returncode == 0 else "failed",
        "ecosystem": plan["ecosystem"],
        "exit_code": int(completed.returncode),
        "manifest": [_display_workspace_path(path, plan["root"]) for path in plan["manifest_paths"]],
        "lockfiles": [_display_workspace_path(path, plan["root"]) for path in plan["lock_paths"]],
        "sources": plan["sources"],
        "source_config_files": [
            path.relative_to(plan["root"]).as_posix()
            for path in plan["project_source_config_paths"]
        ],
        "ambient_source_config_files": [
            str(path) for path in plan["ambient_source_config_paths"]
        ],
        "command": execution_argv,
        "scripts_or_builds_allowed": bool(plan["allow_build_scripts"] or plan.get("scripts_always_run")),
        "script_execution_scope": (
            "Beliebiger Code mit Benutzerrechten; Netzwerkzugriff und Änderungen an "
            "beliebigen benutzerbeschreibbaren Pfaden sind möglich."
            if plan["allow_build_scripts"] else
            "Maven-POMs, Maven-Extensions und Maven-Plugins werden mit Benutzerrechten ausgewertet; Netzwerkzugriff und Änderungen an benutzerbeschreibbaren Pfaden sind möglich."
            if plan["ecosystem"] == "maven" else
            "Gradle-Settings-, Build-, Plugin- und Init-Skripte werden mit Benutzerrechten ausgewertet; Netzwerkzugriff und Änderungen an benutzerbeschreibbaren Pfaden sind möglich."
            if plan["ecosystem"] == "gradle" else
            "Package.swift wurde als ausführbares Manifest mit Benutzerrechten ausgewertet."
            if plan["ecosystem"] == "swiftpm" else "deaktiviert"
        ),
        "manifest_lock_source_snapshot_unchanged": True,
        "output": output,
    }
    return completed.returncode == 0, json.dumps(result, ensure_ascii=False)
