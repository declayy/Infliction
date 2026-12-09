"""Plan Mode — read-only Planung bis zur Freigabe (Claude Code / Codex Parität).

Der Agent darf im Planmodus nur lesen, suchen und recherchieren. Sobald er
``plan_tool(submit, ...)`` aufruft, wechselt der Zustand auf
``awaiting_approval``. Erst ein expliziter UI-/HTTP-Aufruf
(``/api/plan/approve``) setzt den Modus auf ``approved``; der Modell-Agent
kann sich nicht selbst freigeben.

Der Plan wird zusaetzlich unter ``<Projekt>/.infliction/plan.md`` gespeichert,
damit er über Neustarts und Projektwechsel erhalten bleibt.
"""
from __future__ import annotations

import threading
import time
import os
import tempfile
import json
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from crypto import LockedError, Vault, VaultError, default_key_dir

PLAN_TOOLS = frozenset({
    "list_dir", "read_file", "grep", "analyze_binary",
    "windows_knowledge_search", "knowledge_playbook", "analysis_contract",
    "defensive_research", "web_search", "web_fetch", "web_crawl",
    "self_review", "browser_control", "plan_tool", "ui_control",
    "command_tool",
})
PLAN_FILE = Path(".infliction") / "plan.md"
PLAN_STATE_DIR = default_key_dir() / "data" / "plan_states"
MAX_PLAN_CHARS = 20_000
MAX_PLAN_STEPS = 100
_PLAN_STATUSES = {"off", "planning", "awaiting_approval", "approved", "cancelled"}
_PLAN_STEP_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")


def render_structured_plan(summary: str, steps: Any) -> str:
    clean_summary = str(summary or "").strip()
    if not clean_summary:
        raise ValueError("Ein Plan braucht ein nichtleeres Ziel in `plan`.")
    if len(clean_summary) > 4_000:
        raise ValueError("Das Planziel darf höchstens 4000 Zeichen lang sein.")
    if not isinstance(steps, list) or not steps:
        raise ValueError("`steps` muss mindestens einen strukturierten Arbeitsschritt enthalten.")
    if len(steps) > MAX_PLAN_STEPS:
        raise ValueError(f"Ein Plan darf höchstens {MAX_PLAN_STEPS} Schritte enthalten.")

    normalized: list[dict[str, Any]] = []
    by_id: dict[str, str] = {}
    allowed = {"id", "title", "depends_on", "acceptance_criteria"}
    for index, raw in enumerate(steps, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"steps[{index - 1}] muss ein Objekt sein.")
        extra = set(raw) - allowed
        if extra:
            raise ValueError(f"steps[{index - 1}] enthält unbekannte Felder: {', '.join(sorted(extra))}.")
        step_id = raw.get("id")
        title = raw.get("title")
        if not isinstance(step_id, str) or not _PLAN_STEP_ID.fullmatch(step_id.strip()):
            raise ValueError(
                f"steps[{index - 1}].id muss mit einem Buchstaben beginnen und darf "
                "nur Buchstaben, Zahlen, '_' und '-' enthalten (max. 32 Zeichen)."
            )
        step_id = step_id.strip()
        identity = step_id.casefold()
        if identity in by_id:
            raise ValueError(f"Doppelte Schritt-ID: {step_id}.")
        by_id[identity] = step_id
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 300:
            raise ValueError(f"steps[{index - 1}].title muss 1 bis 300 Zeichen enthalten.")

        dependencies = raw.get("depends_on", [])
        if not isinstance(dependencies, list) or len(dependencies) > MAX_PLAN_STEPS:
            raise ValueError(f"steps[{index - 1}].depends_on muss eine Liste von Schritt-IDs sein.")
        clean_dependencies: list[str] = []
        for dependency in dependencies:
            if not isinstance(dependency, str) or not dependency.strip():
                raise ValueError(f"steps[{index - 1}].depends_on enthält eine ungültige ID.")
            clean_dependencies.append(dependency.strip())
        if len({item.casefold() for item in clean_dependencies}) != len(clean_dependencies):
            raise ValueError(f"steps[{index - 1}].depends_on enthält doppelte IDs.")

        criteria = raw.get("acceptance_criteria")
        if not isinstance(criteria, list) or not 1 <= len(criteria) <= 20:
            raise ValueError(
                f"steps[{index - 1}].acceptance_criteria braucht 1 bis 20 überprüfbare Kriterien."
            )
        clean_criteria: list[str] = []
        for criterion in criteria:
            if not isinstance(criterion, str) or not criterion.strip() or len(criterion.strip()) > 1_000:
                raise ValueError(
                    f"steps[{index - 1}].acceptance_criteria enthält einen leeren oder zu langen Eintrag."
                )
            clean_criteria.append(criterion.strip().replace("\r", " ").replace("\n", " "))

        normalized.append({
            "id": step_id,
            "title": title.strip().replace("\r", " ").replace("\n", " "),
            "depends_on": clean_dependencies,
            "acceptance_criteria": clean_criteria,
        })

    graph: dict[str, list[str]] = {}
    for step in normalized:
        identity = step["id"].casefold()
        dependencies = []
        for dependency in step["depends_on"]:
            dependency_id = by_id.get(dependency.casefold())
            if dependency_id is None:
                raise ValueError(f"Unbekannte Abhängigkeit `{dependency}` in Schritt `{step['id']}`.")
            dependencies.append(dependency_id)
        step["depends_on"] = dependencies
        graph[identity] = [dependency.casefold() for dependency in dependencies]

    remaining = {node: set(dependencies) for node, dependencies in graph.items()}
    ready = [node for node, dependencies in remaining.items() if not dependencies]
    visited = 0
    while ready:
        node = ready.pop()
        visited += 1
        for candidate, dependencies in remaining.items():
            if node in dependencies:
                dependencies.remove(node)
                if not dependencies:
                    ready.append(candidate)
    if visited != len(remaining):
        raise ValueError("Der Plan enthält einen Abhängigkeitszyklus.")

    lines = ["## Ziel", clean_summary, "", "## Arbeitsschritte"]
    for step in normalized:
        deps = ", ".join(step["depends_on"]) if step["depends_on"] else "keine"
        lines.extend((
            "", f"### {step['id']} — {step['title']}",
            f"Abhängig von: {deps}", "Abnahmekriterien:",
            *[f"- [ ] {criterion}" for criterion in step["acceptance_criteria"]],
        ))
    rendered = "\n".join(lines)
    if len(rendered) > MAX_PLAN_CHARS:
        raise ValueError(f"Der strukturierte Plan überschreitet {MAX_PLAN_CHARS} Zeichen.")
    return rendered


@dataclass
class PlanState:
    project_id: str
    root: Path
    active: bool = False
    status: str = "off"  # off | planning | awaiting_approval | approved | cancelled
    task: str = ""
    plan: str = ""
    updated_at: float = field(default_factory=time.time)
    vault: Vault | None = field(default=None, repr=False, compare=False)
    state_dir: Path = field(default=PLAN_STATE_DIR, repr=False, compare=False)

    def _state_path(self) -> Path:
        identity = f"{self.project_id}\0{self.root.resolve()}".encode("utf-8", errors="replace")
        return self.state_dir / (hashlib.sha256(identity).hexdigest() + ".enc")

    def restore(self) -> None:
        try:
            if self.vault is None:
                self._restore_legacy_plan()
                return
            raw = self._state_path().read_bytes()
            data = json.loads(self.vault.decrypt(raw).decode("utf-8"))
        except (OSError, ValueError, TypeError, LockedError, VaultError, UnicodeError):
            self._restore_legacy_plan()
            return
        if (
            not isinstance(data, dict)
            or data.get("status") not in _PLAN_STATUSES
            or str(data.get("project_id") or "") != self.project_id
            or str(data.get("root") or "") != str(self.root.resolve())
        ):
            self._restore_legacy_plan()
            return
        self.status = str(data["status"])
        self.active = bool(data.get("active")) and self.status in {
            "planning", "awaiting_approval",
        }
        self.task = str(data.get("task") or "")[:4000]
        self.plan = str(data.get("plan") or "")[:MAX_PLAN_CHARS]
        try:
            self.updated_at = float(data.get("updated_at") or time.time())
        except (TypeError, ValueError):
            self.updated_at = time.time()

    def _restore_legacy_plan(self) -> None:
        plan = self._load_file()
        if not plan.strip():
            return
        self.status = "awaiting_approval"
        self.active = True
        self.plan = plan
        try:
            self.updated_at = (self.root / PLAN_FILE).stat().st_mtime
        except OSError:
            self.updated_at = time.time()

    def _persist(self) -> None:
        if self.vault is None:
            raise OSError("Verschluesselter Planstatus-Speicher ist nicht verfuegbar.")
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        data = {
            "project_id": self.project_id,
            "root": str(self.root.resolve()),
            "status": self.status,
            "active": self.active,
            "task": self.task[:4000],
            "plan": self.plan[:MAX_PLAN_CHARS],
            "updated_at": self.updated_at,
        }
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", delete=False,
                dir=path.parent, prefix=".plan-state-", suffix=".tmp",
            ) as stream:
                temp_path = Path(stream.name)
                stream.write(self.vault.encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8")))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
        except Exception:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def activate(self, task: str = "") -> None:
        old_state = (self.active, self.status, self.task, self.plan, self.updated_at)
        clean_task = str(task or "")[:4000]
        if not clean_task or clean_task != self.task:
            self.plan = ""
        self.active = True
        self.status = "planning"
        self.task = clean_task
        self.updated_at = time.time()
        try:
            self._persist()
        except (OSError, VaultError):
            self.active, self.status, self.task, self.plan, self.updated_at = old_state
            raise

    def submit(self, plan: str) -> None:
        clean_plan = str(plan or "")[:MAX_PLAN_CHARS]
        self._save_file(clean_plan)
        old_state = (self.active, self.status, self.plan, self.updated_at)
        self.plan = clean_plan
        self.active = True
        self.status = "awaiting_approval"
        self.updated_at = time.time()
        try:
            self._persist()
        except (OSError, VaultError):
            self.active, self.status, self.plan, self.updated_at = old_state
            raise

    def approve(self) -> None:
        old_state = (self.active, self.status, self.updated_at)
        self.status = "approved"
        self.active = False
        self.updated_at = time.time()
        try:
            self._persist()
        except (OSError, VaultError):
            self.active, self.status, self.updated_at = old_state
            raise

    def cancel(self) -> None:
        old_state = (self.active, self.status, self.updated_at)
        self.status = "cancelled"
        self.active = False
        self.updated_at = time.time()
        try:
            self._persist()
        except (OSError, VaultError):
            self.active, self.status, self.updated_at = old_state
            raise

    def clear(self) -> None:
        old_state = (self.status, self.active, self.plan, self.task, self.updated_at)
        self.status = "off"
        self.active = False
        self.plan = ""
        self.task = ""
        self.updated_at = time.time()
        try:
            self._persist()
        except (OSError, VaultError):
            self.status, self.active, self.plan, self.task, self.updated_at = old_state
            raise

    def _path(self) -> Path:
        return self.root / PLAN_FILE

    def _load_file(self) -> str:
        try:
            return self._path().read_text(encoding="utf-8")[:MAX_PLAN_CHARS]
        except OSError:
            return ""

    def _save_file(self, plan: str) -> None:
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", delete=False,
                dir=path.parent, prefix=".plan-", suffix=".tmp",
            ) as stream:
                temp_path = Path(stream.name)
                stream.write(plan)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
        except OSError:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def as_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "active": self.active,
            "status": self.status,
            "task": self.task,
            "plan": self.plan,
            "updated_at": self.updated_at,
            "plan_path": PLAN_FILE.as_posix(),
        }


class PlanRegistry:
    """Projektbezogener, thread-sicherer Planmodus-Speicher."""

    def __init__(self, vault: Vault | None = None, state_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._states: dict[str, PlanState] = {}
        self._vault = vault
        self._state_dir = Path(state_dir) if state_dir is not None else PLAN_STATE_DIR

    def _identity(
        self, project_id: str, root: Path | str | None,
    ) -> tuple[str, str, Path]:
        state_project_id = str(project_id or "")
        if root is None and state_project_id:
            with self._lock:
                matches = [
                    (key, state) for key, state in self._states.items()
                    if state.project_id == state_project_id
                ]
            if len(matches) == 1:
                key, state = matches[0]
                return key, state_project_id, state.root.resolve()
            if len(matches) > 1:
                raise ValueError(
                    "Workspace-Wurzel erforderlich: project_id ist mehreren Workspaces zugeordnet."
                )
        resolved_root = Path(root).resolve() if root is not None else Path.cwd().resolve()
        state_project_id = state_project_id or f"ws:{resolved_root}"
        return f"{state_project_id}\0{resolved_root}", state_project_id, resolved_root

    def for_project(self, project_id: str, root: Path | str | None) -> PlanState:
        key, state_project_id, resolved_root = self._identity(project_id, root)
        with self._lock:
            state = self._states.get(key)
            if state is None:
                state = PlanState(
                    project_id=state_project_id,
                    root=resolved_root,
                    vault=self._vault,
                    state_dir=self._state_dir,
                )
                state.restore()
                self._states[key] = state
            return state

    def status(self, project_id: str, root: Path | str | None = None) -> dict[str, Any]:
        return self.for_project(project_id, root).as_dict()

    def activate(self, project_id: str, root: Path | str | None, task: str = "") -> dict[str, Any]:
        state = self.for_project(project_id, root)
        with self._lock:
            state.activate(task)
            return state.as_dict()

    def submit(
        self, project_id: str, plan: str, root: Path | str | None = None,
        *, steps: Any | None = None,
    ) -> dict[str, Any]:
        state = self.for_project(project_id, root)
        with self._lock:
            state.submit(
                render_structured_plan(plan, steps) if steps is not None else plan,
            )
            return state.as_dict()

    def approve(self, project_id: str, root: Path | str | None = None) -> dict[str, Any]:
        state = self.for_project(project_id, root)
        with self._lock:
            state.approve()
            return state.as_dict()

    def cancel(self, project_id: str, root: Path | str | None = None) -> dict[str, Any]:
        state = self.for_project(project_id, root)
        with self._lock:
            state.cancel()
            return state.as_dict()

    def approved_context(self, project_id: str, root: Path | str | None = None) -> str:
        """Plan als Kontext für den ausführenden Lauf; danach verbraucht."""
        key, _, _ = self._identity(project_id, root)
        with self._lock:
            state = self._states.get(key)
            if state is None or state.status != "approved":
                return ""
            plan = state.plan
            task = state.task
            state.clear()
        task_context = f"Urspruenglicher Auftrag: {task}\n" if task else ""
        return (
            "Der folgende Plan wurde vom Benutzer freigegeben. Fuehre ihn Schritt "
            "fuer Schritt aus:\n" + task_context + plan[:MAX_PLAN_CHARS]
        )


PLAN_REGISTRY = PlanRegistry(vault=Vault(create=False))


def is_plan_tool(name: str) -> bool:
    return str(name or "") in PLAN_TOOLS


def plan_mode_action_error(name: str, arguments: Any) -> str:
    tool = str(name or "").strip().casefold()
    args = arguments if isinstance(arguments, dict) else {}
    action = str(args.get("action") or "").strip().casefold()
    if tool == "browser_control" and action in {"click", "fill", "type_text", "press"}:
        return (
            f"Planmodus aktiv: browser_control(action='{action}') kann eine Webseite "
            "verändern oder ein Formular absenden. Verwende für die Recherche "
            "snapshot/extract_text/get_links/forms/read_posts/search oder reiche erst "
            "einen Plan ein und hole die Benutzerfreigabe ein."
        )
    return ""
