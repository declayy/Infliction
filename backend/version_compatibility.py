from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    from packaging.markers import default_environment
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import InvalidVersion, Version
except ImportError:
    from pip._vendor.packaging.markers import default_environment
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.utils import canonicalize_name
    from pip._vendor.packaging.version import InvalidVersion, Version


_SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "build", "dist", "__pycache__"}
_MAX_OUTPUT_LINES = 60
_PROCESS_TIMEOUT = 25
_REPORT_BUDGET = 7_800


def _fit_report(payload: dict[str, Any]) -> dict[str, Any]:
    report = deepcopy(payload)
    report["details_truncated"] = False
    python = report.get("python")
    if isinstance(python, dict):
        requirements = python.get("requirements")
        if isinstance(requirements, list):
            total = max(len(requirements), int(python.get("requirement_count") or 0))
            shown = min(len(requirements), 24)
        else:
            total = shown = 0
        if isinstance(requirements, list) and total > shown:
            priority = {"incompatible": 0, "missing": 1, "unverified": 2, "unavailable": 3}
            requirements.sort(key=lambda row: priority.get(row.get("status"), 4)
                              if isinstance(row, dict) else 4)
            python["requirements_omitted"] = total - shown
            python["requirements"] = requirements[:shown]
            report["details_truncated"] = True
        pip_check = python.get("pip_check")
        if isinstance(pip_check, dict):
            issues = pip_check.get("issues")
            if isinstance(issues, list):
                total = max(len(issues), int(pip_check.get("issue_count") or 0))
                shown = min(len(issues), 8)
                if total > shown:
                    pip_check["issues_omitted"] = total - shown
                    pip_check["issues"] = issues[:shown]
                    report["details_truncated"] = True
    projects = report.get("node_projects")
    if isinstance(projects, list) and len(projects) > 6:
        report["node_projects_omitted"] = len(projects) - 6
        report["node_projects"] = projects[:6]
        report["details_truncated"] = True
    for project in report.get("node_projects", []):
        if not isinstance(project, dict):
            continue
        for field, limit, omitted_field in (
            ("lock_root", 12, "lock_root_omitted"),
            ("installed_tree_problems", 8, "installed_tree_problems_omitted"),
            ("engine_checks", 8, "engine_checks_omitted"),
        ):
            values = project.get(field)
            if isinstance(values, list) and len(values) > limit:
                total_key = {"lock_root": "lock_root_entry_count",
                             "installed_tree_problems": "installed_tree_problem_count"}.get(field)
                total = max(len(values), int(project.get(total_key) or 0)) if total_key else len(values)
                project[omitted_field] = total - limit
                project[field] = values[:limit]
                report["details_truncated"] = True

    def clip_strings(value: Any) -> bool:
        changed = False
        if isinstance(value, dict):
            for key, child in list(value.items()):
                if isinstance(child, str) and len(child) > 1_200:
                    value[key] = child[:1_200] + "…"
                    value.setdefault("details_truncated", True)
                    changed = True
                else:
                    changed = clip_strings(child) or changed
        elif isinstance(value, list):
            for child in value:
                changed = clip_strings(child) or changed
        return changed

    report["details_truncated"] = clip_strings(report) or report["details_truncated"]
    encoded = json.dumps(report, ensure_ascii=False)
    while len(encoded) > _REPORT_BUDGET:
        candidates: list[tuple[int, list[Any], str, str]] = []
        py = report.get("python")
        if isinstance(py, dict):
            reqs = py.get("requirements")
            if isinstance(reqs, list) and reqs:
                candidates.append((len(json.dumps(reqs[-1], ensure_ascii=False)), reqs,
                                   "requirements_omitted", "python"))
            check = py.get("pip_check")
            issues = check.get("issues") if isinstance(check, dict) else None
            if isinstance(issues, list) and issues:
                candidates.append((len(json.dumps(issues[-1], ensure_ascii=False)), issues,
                                   "issues_omitted", "pip_check"))
        for project in report.get("node_projects", []):
            if not isinstance(project, dict):
                continue
            for field, omitted in (("lock_root", "lock_root_omitted"),
                                   ("installed_tree_problems", "installed_tree_problems_omitted"),
                                   ("engine_checks", "engine_checks_omitted")):
                values = project.get(field)
                if isinstance(values, list) and values:
                    candidates.append((len(json.dumps(values[-1], ensure_ascii=False)), values,
                                       omitted, "project"))
        if not candidates:
            break
        _, values, omitted_key, _ = max(candidates, key=lambda item: item[0])
        values.pop()
        if omitted_key == "requirements_omitted":
            py[omitted_key] = py.get(omitted_key, 0) + 1
        elif omitted_key == "issues_omitted":
            check[omitted_key] = check.get(omitted_key, 0) + 1
        else:
            for project in report.get("node_projects", []):
                if isinstance(project, dict) and any(project.get(field) is values for field in
                        ("lock_root", "installed_tree_problems", "engine_checks")):
                    project[omitted_key] = project.get(omitted_key, 0) + 1
                    break
        report["details_truncated"] = True
        encoded = json.dumps(report, ensure_ascii=False)
    return report


def check_direct_url_commit(requirement: str, installed_commit: str | None) -> str:
    match = re.search(r"@([0-9a-f]{7,40})(?:$|[#?])", requirement, re.IGNORECASE)
    if not match or not installed_commit:
        return "unverified"
    expected = match.group(1).lower()
    actual = str(installed_commit).lower()
    return "compatible" if actual.startswith(expected) else "incompatible"


def _parse_requirement_line(line: str) -> Requirement | None:
    cleaned = line.split(" #", 1)[0].strip()
    if not cleaned or cleaned.startswith("#") or cleaned.startswith("-"):
        return None
    try:
        return Requirement(cleaned)
    except Exception:
        return None


def compare_requirements_text(
    content: str, installed: dict[str, str], *, source: str = "requirements.txt",
    installed_commits: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    versions = {canonicalize_name(name): str(version) for name, version in installed.items()}
    commits = {canonicalize_name(name): str(value) for name, value in (installed_commits or {}).items()}
    environment = default_environment()
    results: list[dict[str, Any]] = []
    for line_number, line in enumerate(str(content or "").splitlines(), 1):
        requirement = _parse_requirement_line(line)
        if requirement is None:
            continue
        if requirement.marker and not requirement.marker.evaluate(environment=environment):
            continue
        name = canonicalize_name(requirement.name)
        current = versions.get(name)
        item = {
            "name": requirement.name,
            "required": str(requirement.specifier) or requirement.url or "any installed version",
            "installed": current,
            "source_file": source,
            "line": line_number,
        }
        if not current:
            item["status"] = "missing"
        elif requirement.url:
            item["status"] = check_direct_url_commit(line, commits.get(name))
            item["source_commit"] = commits.get(name)
        elif not requirement.specifier:
            item["status"] = "present_unpinned"
        else:
            try:
                item["status"] = (
                    "compatible" if requirement.specifier.contains(Version(current), prereleases=True)
                    else "incompatible"
                )
            except InvalidVersion:
                item["status"] = "unverified"
        results.append(item)
    return results


def compare_npm_lock_root(manifest: dict, lock: dict) -> list[dict[str, str]]:
    lock_root = (lock.get("packages") or {}).get("")
    if not isinstance(lock_root, dict):
        return [{"name": "package-lock root", "status": "unverified",
                 "detail": "Lockfile format has no comparable root package entry."}]
    results = []
    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        declared = manifest.get(section) if isinstance(manifest.get(section), dict) else {}
        locked = lock_root.get(section) if isinstance(lock_root.get(section), dict) else {}
        for name in sorted(set(declared) | set(locked)):
            desired = str(declared.get(name) or "")
            recorded = str(locked.get(name) or "")
            results.append({
                "name": name,
                "section": section,
                "manifest": desired or None,
                "lockfile": recorded or None,
                "status": "compatible" if desired == recorded and desired else "incompatible",
            })
    return results


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=str(cwd), capture_output=True, text=True, timeout=_PROCESS_TIMEOUT,
        check=False, shell=False,
    )


def _python_executable(root: Path) -> tuple[str, str]:
    candidates = [
        root / ".venv" / "Scripts" / "python.exe",
        root / "venv" / "Scripts" / "python.exe",
        root / "backend" / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
        root / "venv" / "bin" / "python",
        root / "backend" / ".venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate), "workspace_virtualenv"
    if not getattr(sys, "frozen", False):
        return sys.executable, "agent_runtime"
    return shutil.which("python") or shutil.which("py") or "", "host_python"


def _requirements_files(root: Path) -> list[Path]:
    results = []
    for directory, names, files in os.walk(root):
        current = Path(directory)
        try:
            depth = len(current.relative_to(root).parts)
        except ValueError:
            continue
        names[:] = [name for name in names if name.casefold() not in _SKIP_DIRS]
        if depth > 3:
            names[:] = []
            continue
        results.extend(current / name for name in files
                       if re.fullmatch(r"requirements(?:[-_.][A-Za-z0-9_.-]+)?\.txt", name, re.I))
        if len(results) >= 40:
            break
    return sorted(results, key=lambda path: str(path).casefold())


def _python_compatibility_status(requirements: list[dict[str, Any]], pip_check_status: str) -> str:
    required = [row for row in requirements
                if Path(str(row.get("source_file") or "requirements.txt")).name.casefold() == "requirements.txt"]
    optional = [row for row in requirements if row not in required]
    if any(row.get("status") in {"missing", "incompatible"} for row in required):
        return "incompatible"
    if any(row.get("status") not in {"compatible", "present_unpinned"} for row in optional):
        return "partial"
    if any(row.get("status") in {"unverified", "unavailable"} for row in required):
        return "partial"
    if pip_check_status != "compatible":
        return "partial"
    return "compatible"


def _python_direct_url_commits(executable: str, cwd: Path) -> dict[str, str]:
    script = (
        "import importlib.metadata as m,json; from packaging.utils import canonicalize_name; "
        "out={}; "
        "[(out.__setitem__(canonicalize_name(d.metadata.get('Name','')), "
        "json.loads(d.read_text('direct_url.json') or '{}').get('vcs_info',{}).get('commit_id',''))) "
        "for d in m.distributions() if d.read_text('direct_url.json')]; "
        "print(json.dumps(out))"
    )
    try:
        result = _run([executable, "-c", script], cwd)
        value = json.loads(result.stdout) if result.returncode == 0 else {}
        return value if isinstance(value, dict) else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}


def _python_report(root: Path) -> dict[str, Any]:
    executable, scope = _python_executable(root)
    if not executable:
        return {"status": "unavailable", "scope": scope, "requirements": [], "pip_check": None}
    try:
        version = _run([executable, "--version"], root)
        package_list = _run([executable, "-m", "pip", "list", "--format=json"], root)
        packages = json.loads(package_list.stdout) if package_list.returncode == 0 else []
        installed = {
            str(item.get("name") or ""): str(item.get("version") or "")
            for item in packages if isinstance(item, dict)
        } if isinstance(packages, list) else {}
        commits = _python_direct_url_commits(executable, root)
        requirements = []
        for path in _requirements_files(root):
            try:
                if path.stat().st_size > 1_000_000:
                    continue
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            requirements.extend(compare_requirements_text(
                text, installed, source=path.relative_to(root).as_posix(), installed_commits=commits,
            ))
        try:
            pip_check = _run([executable, "-m", "pip", "check"], root)
            check_lines = [line for line in (pip_check.stdout + pip_check.stderr).splitlines() if line.strip()]
            check_status = "compatible" if pip_check.returncode == 0 else "conflicts"
            check_result = {"status": check_status, "issues": check_lines[:_MAX_OUTPUT_LINES],
                            "issue_count": len(check_lines), "truncated": len(check_lines) > _MAX_OUTPUT_LINES}
        except (OSError, subprocess.TimeoutExpired) as exc:
            check_result = {"status": "unavailable", "issues": [f"{type(exc).__name__}: {exc}"]}
        status = _python_compatibility_status(requirements, check_result["status"])
        return {
            "status": status,
            "scope": scope,
            "interpreter": str(Path(executable).resolve()),
            "python_version": (version.stdout or version.stderr).strip() if version.returncode == 0 else None,
            "requirements": requirements[:300],
            "requirement_count": len(requirements),
            "pip_check": check_result,
        }
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"status": "unavailable", "scope": scope,
                "error": f"{type(exc).__name__}: {exc}", "requirements": [], "pip_check": None}


def _node_roots(root: Path) -> list[Path]:
    results = []
    for candidate in (root, root / "frontend", root / "backend"):
        if (candidate / "package.json").is_file():
            results.append(candidate)
    return list(dict.fromkeys(results))


def _npm_executable() -> list[str]:
    npm = shutil.which("npm")
    node = shutil.which("node")
    if not npm or not node:
        return []
    path = Path(npm)
    if path.suffix.casefold() in {".cmd", ".bat"}:
        cli = path.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        if cli.is_file():
            return [node, str(cli)]
        return []
    return [npm]


def _engine_check(node: str, root: Path, package: str, current: str, required: str) -> dict[str, str]:
    semver = root / "node_modules" / "semver"
    if not semver.exists():
        return {"status": "unverified", "required": required, "installed": current,
                "detail": "No local semver evaluator is available; no dependency was installed."}
    script = "const s=require('semver'); console.log(JSON.stringify(s.satisfies(process.argv[1], process.argv[2])))"
    try:
        result = _run([node, "-e", script, current, required], root)
        compatible = json.loads(result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        compatible = None
    return {"status": "compatible" if compatible is True else "incompatible" if compatible is False else "unverified",
            "required": required, "installed": current, "package": package}


def _npm_report(root: Path) -> dict[str, Any]:
    npm_cmd = _npm_executable()
    node = shutil.which("node") or ""
    if not npm_cmd or not node:
        return {"path": root.as_posix(), "status": "unavailable", "error": "Node.js/npm not found."}
    manifest_path = root / "package.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("package.json root is not an object")
        lock_path = root / "package-lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8")) if lock_path.is_file() else {}
    except (OSError, ValueError) as exc:
        return {"path": root.as_posix(), "status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}
    lock_comparison = compare_npm_lock_root(manifest, lock) if lock else []
    try:
        node_version = _run([node, "--version"], root)
        npm_version = _run(npm_cmd + ["--version"], root)
        tree = _run(npm_cmd + ["ls", "--depth=0", "--json"], root)
        tree_payload = json.loads(tree.stdout) if tree.stdout.strip().startswith("{") else {}
        problems = tree_payload.get("problems") if isinstance(tree_payload, dict) else []
        problems = problems if isinstance(problems, list) else []
        engine_results = []
        engines = manifest.get("engines") if isinstance(manifest.get("engines"), dict) else {}
        for package, version in (("node", (node_version.stdout or "").strip()),
                                 ("npm", (npm_version.stdout or "").strip())):
            required = engines.get(package)
            if required and version:
                engine_results.append(_engine_check(node, root, package, version, str(required)))
        status = "incompatible" if problems or any(item["status"] == "incompatible" for item in lock_comparison + engine_results) else (
            "partial" if any(item["status"] == "unverified" for item in lock_comparison + engine_results)
            or tree.returncode != 0 else "compatible"
        )
        return {
            "path": root.as_posix(),
            "status": status,
            "name": manifest.get("name"),
            "node_version": (node_version.stdout or "").strip(),
            "npm_version": (npm_version.stdout or "").strip(),
            "lockfile_version": lock.get("lockfileVersion"),
            "lock_root": lock_comparison[:200],
            "lock_root_entry_count": len(lock_comparison),
            "lock_mismatch_count": sum(item["status"] == "incompatible" for item in lock_comparison),
            "installed_tree_problems": problems[:_MAX_OUTPUT_LINES],
            "installed_tree_problem_count": len(problems),
            "engine_checks": engine_results,
        }
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"path": root.as_posix(), "status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}


def check_workspace_versions(ws) -> str:
    root = Path(ws.root).resolve()
    python = _python_report(root)
    npm = [_npm_report(path) for path in _node_roots(root)]
    payload = {
        "success": True,
        "workspace": str(root),
        "read_only": True,
        "python": python,
        "node_projects": npm,
        "summary": {
            "compatible": int(python.get("status") == "compatible") + sum(item.get("status") == "compatible" for item in npm),
            "incompatible": int(python.get("status") == "incompatible") + sum(item.get("status") == "incompatible" for item in npm),
            "partial_or_unavailable": int(python.get("status") in {"partial", "unavailable"}) + sum(item.get("status") in {"partial", "unavailable"} for item in npm),
        },
        "limits": [
            "The selected Python interpreter is reported explicitly; host-global pip conflicts may not belong to this project.",
            "Registry freshness and platform-specific wheel/runtime compatibility require separate checks.",
        ],
    }
    return json.dumps(_fit_report(payload), ensure_ascii=False)
