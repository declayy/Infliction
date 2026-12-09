from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any


_MAX_PROBE_OUTPUT = 32_000
_PROBE_TIMEOUT_SECONDS = 2.5

_PROBES: tuple[dict[str, Any], ...] = (
    {"family": "MSVC", "languages": ["C", "C++"], "names": ["cl"],
     "version_args": ["/Bv"], "target_args": [], "target_kind": "msvc"},
    {"family": "Clang", "languages": ["C", "C++"], "names": ["clang", "clang++"],
     "version_args": ["--version"], "target_args": ["-print-targets"], "target_kind": "clang"},
    {"family": "Clang CL", "languages": ["C", "C++"], "names": ["clang-cl"],
     "version_args": ["--version"], "target_args": ["-print-targets"], "target_kind": "clang"},
    {"family": "GNU C", "languages": ["C"], "names": ["gcc", "cc"],
     "version_args": ["--version"], "target_args": ["-dumpmachine"], "target_kind": "triple"},
    {"family": "GNU C++", "languages": ["C++"], "names": ["g++", "c++"],
     "version_args": ["--version"], "target_args": ["-dumpmachine"], "target_kind": "triple"},
    {"family": "Rust", "languages": ["Rust"], "names": ["rustc"],
     "version_args": ["--version", "--verbose"], "target_args": [], "target_kind": "rust"},
    {"family": "Go", "languages": ["Go"], "names": ["go"],
     "version_args": ["version"], "target_args": ["env", "GOOS", "GOARCH"], "target_kind": "go"},
    {"family": "Java", "languages": ["Java"], "names": ["javac"],
     "version_args": ["-version"], "target_args": [], "target_kind": "jvm"},
    {"family": ".NET SDK", "languages": ["C#", "F#", "Visual Basic"], "names": ["dotnet"],
     "version_args": ["--list-sdks"], "target_args": [], "target_kind": "managed"},
    {"family": "C# compiler", "languages": ["C#"], "names": ["csc"],
     "version_args": ["/version"], "target_args": [], "target_kind": "managed"},
    {"family": "Swift", "languages": ["Swift"], "names": ["swiftc"],
     "version_args": ["-version"], "target_args": ["-print-target-info"], "target_kind": "swift"},
    {"family": "Zig", "languages": ["Zig"], "names": ["zig"],
     "version_args": ["version"], "target_args": ["targets"], "target_kind": "zig"},
    {"family": "DMD", "languages": ["D"], "names": ["dmd"],
     "version_args": ["--version"], "target_args": [], "target_kind": "native_only"},
    {"family": "LDC", "languages": ["D"], "names": ["ldc2"],
     "version_args": ["--version"], "target_args": [], "target_kind": "native_only"},
    {"family": "CUDA", "languages": ["CUDA C++"], "names": ["nvcc"],
     "version_args": ["--version"], "target_args": [], "target_kind": "device_only"},
    {"family": "Kotlin", "languages": ["Kotlin"], "names": ["kotlinc"],
     "version_args": ["-version"], "target_args": [], "target_kind": "jvm"},
    {"family": "Scala", "languages": ["Scala"], "names": ["scalac"],
     "version_args": ["-version"], "target_args": [], "target_kind": "jvm"},
    {"family": "TypeScript", "languages": ["TypeScript"], "names": ["tsc"],
     "version_args": ["--version"], "target_args": [], "target_kind": "javascript"},
)

_ARCHITECTURES = (
    ("x86_64", "x86_64"), ("amd64", "x86_64"), ("x64", "x86_64"),
    ("x86-64", "x86_64"), ("aarch64", "aarch64"), ("arm64", "aarch64"),
    ("armv8", "aarch64"), ("i686", "x86"), ("i386", "x86"), ("386", "x86"),
    ("i486", "x86"), ("i586", "x86"), ("win32", "x86"), ("x86", "x86"),
    ("armv7", "armv7"), ("armv6", "armv6"), ("arm", "arm"),
    ("wasm64", "wasm64"), ("wasm32", "wasm32"), ("riscv64", "riscv64"),
    ("riscv32", "riscv32"), ("ppc64le", "ppc64le"), ("powerpc64le", "ppc64le"),
    ("s390x", "s390x"), ("mips64", "mips64"), ("mips", "mips"),
)


def _bounded_output(value: Any) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value or "")[:_MAX_PROBE_OUTPUT]


def _run_command(argv: list[str], timeout: float = _PROBE_TIMEOUT_SECONDS) -> str:
    try:
        completed = subprocess.run(
            argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="mbcs" if os.name == "nt" else "utf-8",
            errors="replace", timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        return _bounded_output(completed.stdout) + _bounded_output(completed.stderr)
    except subprocess.TimeoutExpired as exc:
        return _bounded_output(exc.stdout) + _bounded_output(exc.stderr) + "\n[probe timed out]"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return f"[probe failed: {type(exc).__name__}]"


def _resolved(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except (OSError, RuntimeError):
        return os.path.abspath(path)


def _first_version_line(output: str, family: str) -> str:
    lines = [re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip()
             for line in output.splitlines()]
    lines = [line for line in lines if line and not line.startswith("[")]
    if family == ".NET SDK":
        sdk_line = next((line for line in lines if re.match(r"\d+\.\d+\.\d+\s+\[", line)), None)
        if sdk_line:
            return sdk_line[:240]
    if family == "MSVC":
        version_match = re.search(r"(?i)\bVersion\s+(\d+(?:\.\d+)+)", output)
        if version_match:
            return f"MSVC compiler version {version_match.group(1)}"
    return (lines[0] if lines else "")[:240]


def _architecture_from_target(target: str) -> str | None:
    value = target.strip().casefold()
    if "/" in value:
        value = value.rsplit("/", 1)[-1]
    for raw, normalized in _ARCHITECTURES:
        if value == raw or value.startswith(raw + "-") or value.startswith(raw + "_"):
            return normalized
    return None


def _clang_architectures(output: str) -> list[str]:
    result: set[str] = set()
    for line in output.splitlines():
        match = re.match(r"^\s{1,}([A-Za-z0-9_+-]+)\s+-\s+", line)
        if match:
            arch = _architecture_from_target(match.group(1))
            if arch:
                result.add(arch)
    return sorted(result)


def _parse_target(kind: str, output: str, version_output: str) -> tuple[str | None, list[str], str]:
    target: str | None = None
    architectures: set[str] = set()
    scope = "not_reported"
    if kind == "triple":
        candidate = output.strip().splitlines()[0].strip() if output.strip() else ""
        if re.fullmatch(r"[A-Za-z0-9_.+/-]{2,160}", candidate):
            target = candidate
            arch = _architecture_from_target(candidate)
            if arch:
                architectures.add(arch)
                scope = "default_target_only"
    elif kind == "clang":
        match = re.search(r"(?im)^\s*Target:\s*([^\s]+)", version_output)
        if match:
            target = match.group(1)
        architectures.update(_clang_architectures(output))
        scope = "compiler_backends" if architectures else "not_reported"
        if target and not architectures:
            arch = _architecture_from_target(target)
            if arch:
                architectures.add(arch)
                scope = "default_target_only"
    elif kind == "rust":
        match = re.search(r"(?im)^host:\s*(\S+)", version_output)
        if match:
            target = match.group(1)
            arch = _architecture_from_target(target)
            if arch:
                architectures.add(arch)
                scope = "default_target_only"
    elif kind == "go":
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if len(lines) >= 2:
            target = f"{lines[0]}/{lines[1]}"
            arch = _architecture_from_target(lines[1])
            if arch:
                architectures.add(arch)
                scope = "configured_default_target_only"
    elif kind == "swift":
        try:
            value = json.loads(output)
            target_info = value.get("target") if isinstance(value, dict) else None
            if isinstance(target_info, dict):
                target = str(target_info.get("triple") or "") or None
                arch = _architecture_from_target(target or "")
                if arch:
                    architectures.add(arch)
                    scope = "default_target_only"
        except (ValueError, TypeError):
            pass
    elif kind == "zig":
        try:
            value = json.loads(output)
            if isinstance(value, dict):
                native = value.get("native")
                all_targets = value.get("all")
                if isinstance(native, dict) and native.get("arch"):
                    target = str(native["arch"])
                    scope = "compiler_supported_architectures"
                raw_arches = all_targets.get("arch") if isinstance(all_targets, dict) else []
                if isinstance(raw_arches, list):
                    architectures.update(
                        arch for raw in raw_arches
                        if (arch := _architecture_from_target(str(raw)))
                    )
        except (ValueError, TypeError):
            pass
        if target and not architectures:
            arch = _architecture_from_target(target)
            if arch:
                architectures.add(arch)
    elif kind == "msvc":
        match = re.search(r"(?i)for\s+(x86|x64|arm64|arm)", version_output)
        if match:
            target = match.group(1).casefold()
            arch = _architecture_from_target(target)
            if arch:
                architectures.add(arch)
                scope = "active_developer_environment"
    return target, sorted(architectures), scope


def _probe_one(probe: dict[str, Any], executable: str, aliases: list[str]) -> dict[str, Any]:
    version_output = _run_command([executable, *probe["version_args"]])
    target_output = (
        _run_command([executable, *probe["target_args"]])
        if probe["target_args"] else ""
    )
    target, architectures, scope = _parse_target(
        str(probe["target_kind"]), target_output, version_output,
    )
    extra_targets: list[str] = []
    if probe["family"] == "Rust":
        rustup = shutil.which("rustup")
        if rustup:
            extra_targets = [
                line.strip() for line in _run_command(
                    [rustup, "target", "list", "--installed"],
                ).splitlines() if line.strip()
            ][:300]
            for value in extra_targets:
                arch = _architecture_from_target(value)
                if arch:
                    architectures.append(arch)
            if extra_targets:
                architectures = sorted(set(architectures))
                scope = "installed_rust_targets"
    elif probe["family"] == "Go":
        extra_targets = [
            line.strip() for line in _run_command(
                [executable, "tool", "dist", "list"],
            ).splitlines() if re.fullmatch(r"[A-Za-z0-9_]+/[A-Za-z0-9_]+", line.strip())
        ][:300]
        for value in extra_targets:
            arch = _architecture_from_target(value)
            if arch:
                architectures.append(arch)
        if extra_targets:
            architectures = sorted(set(architectures))
            scope = "go_supported_targets"
    version = _first_version_line(version_output, str(probe["family"]))
    family = str(probe["family"])
    if family in {"GNU C", "GNU C++"} and re.search(r"(?i)\bclang version\b", version_output):
        family = "Clang-compatible GCC driver"
    result = {
        "family": family,
        "languages": list(probe["languages"]),
        "executable": _resolved(executable),
        "aliases": sorted(set(aliases)),
        "version": version or None,
        "default_target": target,
        "target_architectures": architectures,
        "target_architecture_scope": scope,
        "probe_status": "verified" if version else "executable_found_version_unverified",
    }
    if extra_targets:
        result["target_variants"] = extra_targets
    if probe["target_kind"] in {"jvm", "managed", "javascript", "device_only", "native_only"}:
        result["target_note"] = {
            "jvm": "JVM-Ausgabe ist CPU-neutral; eine Ziel-CPU wird von diesem Compiler nicht ausgewiesen.",
            "managed": "Verwalteter IL-Code ist CPU-neutral; Runtime- und Publish-RID bestimmen native Zielpakete.",
            "javascript": "JavaScript-Ausgabe ist CPU-neutral; die Zielarchitektur bestimmt die JavaScript-Runtime.",
            "device_only": "Dieser Compiler meldet GPU-Zielarchitekturen getrennt; die CPU-Zielarchitektur ist hier nicht ausgewiesen.",
            "native_only": "Die Compilerinstallation wurde erkannt; eine Zielarchitektur wurde von diesem Probe nicht zuverlässig ermittelt.",
        }[probe["target_kind"]]
    return result


def _discover_visual_studio_toolsets() -> list[dict[str, Any]]:
    program_files_x86 = os.environ.get("ProgramFiles(x86)")
    if not program_files_x86:
        return []
    vswhere = Path(program_files_x86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.is_file():
        return []
    output = _run_command([
        str(vswhere), "-all", "-products", "*", "-property", "installationPath",
    ], timeout=5.0)
    results: list[dict[str, Any]] = []
    target_dirs = {"x86", "x64", "arm", "arm64"}
    for raw_install in output.splitlines():
        raw_install = raw_install.strip().strip('"')
        if not raw_install:
            continue
        install = Path(raw_install)
        msvc_root = install / "VC" / "Tools" / "MSVC"
        try:
            toolsets = sorted(
                (item for item in msvc_root.iterdir() if item.is_dir()),
                key=lambda item: item.name, reverse=True,
            )
        except OSError:
            continue
        for toolset in toolsets[:12]:
            variants: list[dict[str, str]] = []
            bin_root = toolset / "bin"
            try:
                host_dirs = [item for item in bin_root.glob("Host*") if item.is_dir()]
            except OSError:
                continue
            for host_dir in host_dirs:
                for target in sorted(target_dirs):
                    candidate = host_dir / target / "cl.exe"
                    if candidate.is_file():
                        variants.append({
                            "executable": str(candidate.resolve()),
                            "host_architecture": host_dir.name.removeprefix("Host").casefold(),
                            "target_architecture": _architecture_from_target(target) or target,
                        })
            if not variants:
                continue
            version_output = _run_command([variants[0]["executable"], "/Bv"])
            targets = sorted({item["target_architecture"] for item in variants})
            results.append({
                "family": "MSVC",
                "languages": ["C", "C++"],
                "executable": variants[0]["executable"],
                "aliases": ["cl.exe"],
                "version": _first_version_line(version_output, "MSVC") or toolset.name,
                "default_target": None,
                "target_architectures": targets,
                "target_architecture_scope": "installed_toolset_variants",
                "probe_status": "verified" if version_output else "installation_files_found_version_unverified",
                "compiler_available": True,
                "discovered_via": "Visual Studio Installer",
                "toolset_version": toolset.name,
                "executable_variants": variants,
            })
    return results


def detect_compilers(*, platform_name: str | None = None) -> dict[str, Any]:
    system = platform_name or platform.system()
    candidates: list[tuple[dict[str, Any], str, list[str]]] = []
    for probe in _PROBES:
        by_path: dict[str, tuple[str, list[str]]] = {}
        names = list(probe["names"])
        if probe["family"] in {"GNU C", "GNU C++", "Clang"}:
            preferred = names[0]
            fallback = names[1]
            names = [preferred] if shutil.which(preferred) else [fallback]
        for name in names:
            found = shutil.which(name)
            if not found:
                continue
            key = os.path.normcase(_resolved(found))
            if key not in by_path:
                by_path[key] = (found, [])
            by_path[key][1].append(name)
        candidates.extend((probe, executable, aliases)
                          for executable, aliases in by_path.values())

    compilers: list[dict[str, Any]] = []
    toolchain_hosts: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(_probe_one, probe, executable, aliases): (probe, executable)
            for probe, executable, aliases in candidates
        }
        for future in as_completed(futures):
            probe, executable = futures[future]
            try:
                row = future.result()
                if probe["family"] == ".NET SDK" and not row["version"]:
                    row["family"] = ".NET CLI Host"
                    row["probe_status"] = "host_found_sdk_not_reported"
                    row["compiler_available"] = False
                    row["target_note"] = ".NET CLI vorhanden, aber --list-sdks lieferte kein installiertes SDK; kein C#/F#-Compiler belegt."
                    toolchain_hosts.append(row)
                else:
                    row["compiler_available"] = True
                    compilers.append(row)
            except Exception as exc:
                row = {
                    "family": probe["family"],
                    "languages": list(probe["languages"]),
                    "executable": _resolved(executable),
                    "aliases": [],
                    "version": None,
                    "default_target": None,
                    "target_architectures": [],
                    "target_architecture_scope": "not_reported",
                    "probe_status": f"probe_failed:{type(exc).__name__}",
                    "compiler_available": probe["family"] != ".NET SDK",
                }
                (toolchain_hosts if probe["family"] == ".NET SDK" else compilers).append(row)

    if system.casefold() == "windows":
        compilers.extend(_discover_visual_studio_toolsets())
    compilers.sort(key=lambda item: (
        str(item["family"]).casefold(), str(item["executable"]).casefold(),
    ))
    return {
        "schema_version": 1,
        "host": {"operating_system": system, "architecture": platform.machine() or "unknown"},
        "discovery_scope": ["PATH"] + (["Visual Studio Installer toolsets"] if system.casefold() == "windows" else []),
        "detected_count": len(compilers),
        "compilers": compilers,
        "toolchain_hosts": toolchain_hosts,
        "limitations": [
            "Installationen ausserhalb von PATH und erkannten Visual-Studio-Toolsets werden nicht rekursiv durchsucht.",
            "Eine erkannte Compilerdatei beweist nicht, dass ihr SDK oder alle Zielkomponenten vollständig installiert sind.",
        ],
    }


def compiler_detection_tool(ws: Any = None) -> tuple[bool, str]:
    return True, json.dumps(detect_compilers(), ensure_ascii=False, indent=2)
