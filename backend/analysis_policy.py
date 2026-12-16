"""Autoritative Tool-Policy fuer ausdruecklich read-only angeforderte Analysen.

Die Policy wird von Agent-Tool-Gate, REA-Manifest und SSE-Snapshot gemeinsam
verwendet. Damit kann eine spaetere Recovery-Runde die Read-only-Vorgabe
nicht durch eine eigene, abweichende Werkzeugliste umgehen.

REA-Begriffe allein aktivieren keinen Schreibschutz. Der Agent wird nur bei
ausdruecklichen Read-only-Vorgaben auf diese Werkzeugliste begrenzt.
"""
from __future__ import annotations

import re
import json
import unicodedata
from dataclasses import dataclass
from typing import Any

MUTATING_TOOLS = frozenset({
    "write_file", "create_file", "append_file", "replace_in_file", "patch_file", "create_dir",
    "delete_path", "rename_path", "build_exe", "verify_exe", "run_tests",
    "run_project_check", "inject", "patch", "debugger_attach", "execute_sample",
    "archive_tool", "copy_tool", "temp_tool", "git_tool", "shell_tool",
    "process_tool", "ssh_tool", "remote_workspace_tool", "wsl_tool", "container_tool", "system_tool", "environment_tool", "task_tool", "schedule_tool", "workflow_tool",
    "plugin_tool", "profile_tool", "cost_tool", "quality_tool",
    "data_tool", "document_tool", "media_tool",
    "agent_mesh_tool", "model_tool", "context_tool", "vector_tool",
    "sandbox_tool", "database_tool", "e2e_tool", "cicd_tool", "ide_tool",
    "watch_tool", "lab_control", "project_control", "plan_tool",
    "checkpoint_tool", "memory_tool", "decision_record_tool", "delegate_task", "browser_control",
    "knowledge_graph_tool", "companion_control",
    "error_history_tool",
    "solution_history_tool",
    "dependency_installation",
})

_ACTION_READ_ONLY = {
    "companion_control": {"status", "schema", "memory_search", "reminder_list"},
    "project_control": {"list", "knowledge_search", "knowledge_find", "recall",
                        "knowledge_list", "list_knowledge"},
    "plan_tool": {"status", "get"},
    "checkpoint_tool": {"list", "get"},
    "memory_tool": {"read", "get", "show", "search", "find", "search_history", "history",
                    "consolidation_candidates", "find_overlaps"},
    "decision_record_tool": {"list", "search", "get", "read"},
    "knowledge_graph_tool": {"list", "search", "read", "get", "traverse"},
    "vector_tool": {"query", "search", "rag", "evaluate", "collections", "list",
                     "background_status"},
    "error_history_tool": {"list", "search", "read", "get"},
    "solution_history_tool": {"list", "search", "read", "get"},
    "archive_tool": {"list", "inspect"},
    "ssh_tool": {"list"},
    "remote_workspace_tool": {"list"},
    "wsl_tool": {"list", "inspect", "path_to_linux", "path_to_windows"},
    "container_tool": {"list", "status", "images"},
    "environment_tool": {"venv_list", "list", "venv_inspect", "inspect"},
    "temp_tool": {"list", "get"},
    "git_tool": {
        "status", "diff", "log", "show", "blame", "remote",
        "release_notes", "pr_list", "pr_view", "issue_list", "actions",
        "repo_view",
    },
    "schedule_tool": {"list", "get"},
    "workflow_tool": {"list", "get", "run"},
    "plugin_tool": {"list", "get", "run"},
    "profile_tool": {"list", "get", "apply"},
    "cost_tool": {"report", "list", "summary"},
    "quality_tool": {
        "python_syntax", "syntax", "compile", "lint", "security",
        "secrets", "secret_scan",
    },
    "data_tool": {"read", "preview", "stats", "summary", "filter", "select", "chart", "svg"},
    "document_tool": {"read"},
    "media_tool": {"probe", "video_analyze", "ocr", "compare_screenshots"},
    "agent_mesh_tool": {
        "roles", "list_roles", "team_list", "teams", "history", "runs",
        "restart",
    },
    "e2e_tool": {"list", "run", "check", "request"},
    "cicd_tool": {"inspect", "list"},
    "ide_tool": {"shortcuts", "shortcut_list", "deep_link"},
    "browser_control": {
        "list_tabs", "profile", "snapshot", "forms", "read_posts",
        "get_links", "status",
    },
    "delegate_task": {"run"},
}


def is_mutating_call(tool_name: str, arguments: Any) -> bool:
    """Bewertet Seiteneffekte anhand von Tool und Aktion statt nur Toolnamen."""
    if tool_name not in MUTATING_TOOLS:
        return False
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (TypeError, ValueError):
            arguments = {}
    args = arguments if isinstance(arguments, dict) else {}
    action = str(args.get("action") or "").strip().casefold()
    if tool_name == "delegate_task":
        return str(args.get("role") or "general").strip().casefold() not in {
            "explore", "plan", "review", "debug", "security",
        }
    if tool_name in _ACTION_READ_ONLY:
        if not action:
            defaults = {
                "project_control": "list", "plan_tool": "status",
                "checkpoint_tool": "list", "memory_tool": "read",
                "decision_record_tool": "list",
                "knowledge_graph_tool": "list",
                "vector_tool": "index",
                "error_history_tool": "list",
                "solution_history_tool": "list",
                "archive_tool": "list", "temp_tool": "list", "git_tool": "status",
                "ssh_tool": "list",
                "remote_workspace_tool": "list",
                "wsl_tool": "list",
                "container_tool": "list",
                "schedule_tool": "list", "workflow_tool": "list",
                "plugin_tool": "list", "profile_tool": "list", "cost_tool": "report",
                "quality_tool": "lint", "data_tool": "stats", "document_tool": "read",
                "media_tool": "probe", "agent_mesh_tool": "roles",
                "e2e_tool": "run", "cicd_tool": "template", "ide_tool": "shortcuts",
                "browser_control": "list_tabs",
            }
            action = defaults[tool_name]
        if tool_name == "git_tool":
            if action == "branch" and not args.get("branch"):
                return False
            if action == "worktree" and not args.get("target"):
                return False
            if action == "tag" and not args.get("target"):
                return False
            if action == "notes" and not args.get("message"):
                return False
            if action == "branch" and args.get("branch"):
                return True
            if action == "worktree" and args.get("target"):
                return True
            if action == "tag" and args.get("target"):
                return True
            if action == "notes" and args.get("message"):
                return True
            return action not in _ACTION_READ_ONLY[tool_name]
        if tool_name == "data_tool":
            if action in {"filter", "select", "chart", "svg"}:
                return bool(str(args.get("output") or "").strip())
            if action in {"report", "markdown"}:
                return True
        if tool_name == "quality_tool":
            if action in {"format", "coverage"}:
                return bool(args.get("apply")) if action == "format" else True
        if tool_name == "workflow_tool" and action == "run":
            return False
        if tool_name == "plugin_tool" and action == "run":
            return False
        if tool_name == "browser_control" and action in {
            "navigate", "click", "fill", "type_text", "press", "search", "next_page", "stop",
        }:
            return True
        if tool_name == "agent_mesh_tool" and action == "restart":
            return False
        if tool_name == "e2e_tool" and action in {"run", "check", "request"}:
            return False
        return action not in _ACTION_READ_ONLY[tool_name]
    from platform_automation import READONLY_ACTIONS_BY_TOOL, readonly_action

    allowed = READONLY_ACTIONS_BY_TOOL.get(tool_name)
    if allowed is not None:
        return readonly_action(tool_name, args) not in allowed
    return True

READONLY_ANALYSIS_TOOLS = frozenset({
    "read_file", "hash_file", "grep", "find_symbol", "code_index", "inspect_ast", "language_server", "project_inventory", "compiler_detection_tool", "dependency_resolution", "workspace_graph", "call_graph", "dead_code", "duplicate_code", "complexity", "control_flow_graph", "analyze_binary", "runtime_analyze",
    "reverse_toolkit", "data_flow_analysis", "cross_language_analysis",
    "windows_knowledge_search", "coding_knowledge_search",
    "knowledge_playbook", "analysis_contract",
    "defensive_research",
})

#: NFKC + casefold: Vollwidth-Zeichen und composed/decomposed Umlaute duerfen
#: die Policy nicht umgehen. Die Muster arbeiten ausschliesslich auf diesem
#: normalisierten Text.
REA_INTENT_PATTERN = re.compile(r"\b(?:" + "|".join((
    "runtime_analyze", "reverse_toolkit", "detect it easy", "detect-it-easy", "diec",
    "lief", "pefile", "ilspycmd", "dnlib", "asmresolver", "de4dot", "de4dotex",
    "ghidra", "analyzeheadless", "angr", r"\bz3\b", "floss", r"\bcapa\b",
    "roslyn", "tree-sitter", "tree_sitter",
    "windows_knowledge", "knowledge_playbook", "playbook",
    "rea", "read.?only", "readonly", "triage",
    r"running\s+(?:process(?:es)?|thread|module)",
    r"laufende(?:r|n|s)?\s+prozess(?:e|en|es)?",
    "prozessanalyse", "rein lesend", r"ausschließlich\s+lesend",
    r"ausschliesslich\s+lesend", r"nur\s+lesend", "lesend",
    "nur beobachtend", "beobachtend",
    "angriffsanalyse", "angriffsflaeche", "verteidigungsanalyse",
    "verteidigung", "gegenmassnahme", "spielzustand", "capability",
    "aimbot", "triggerbot", "esp cheat", "anti-cheat", "anticheat",
    "anti cheat", "memory reading", "memory writing", "speicherlesen",
    "speicherschreiben", "hooking", "injektion", "kernel",

    # Natuerliche Zielformulierungen, die frueher die REA-Werkzeuge
    # ausgeblendet haben („Untersuche PID 8948", „Modul Snapshot ...").
    # Bewusst eng gehalten: eine process-aehnliche Bezeichnung allein
    # genuegt nicht, es braucht Analyse-/Auflistungskontext.
    r"pid\s*[:=#]?\s*\d+",
    r"prozess\s*[:=#]?\s*\d+",
    r"nummer\s+war\s+\d+",
    r"modul\w*[\s_-]?(?:snapshot|liste|auflistung|analyse)",
    r"module\w*[\s_-]?(?:snapshot|list|listing|analysis)",
    r"dll[\s_-]?(?:snapshot|liste|auflistung|analyse|list)",
    r"\bdlls?\b",
    r"geladene\s+module",
    r"geladen\s+is",
    r"loaded\s+modules",
    r"(?:speicher|memory)[\s_-]?(?:analyse|snapshot|scan)",
    r"(?:untersuch|analysier|analys|inspizier|pruef|prüf|scan|check|guck)\w*"
    r"\s+.{0,40}?\b(?:prozess|pid|modul|dll|speicher|ram)\b",
    r"(?:zeig|liste|aufliste|auflisten)\w*\s+.{0,30}?\b(?:module|dlls|prozesse)\b",
    r"(?:was|was fuer|was für)\s+.{0,40}?\b(?:drin|drinsteht|kram|datei|modul|dll)\b",
)) + r")\b")

EXPLICIT_READONLY_PATTERN = re.compile(
    r"\b(?:read[\s-]?only|readonly|nur\s+lesend|rein\s+lesend|lesend|"
    r"ausschließlich\s+lesend|ausschliesslich\s+lesend|"
    r"nur\s+beobachtend|beobachte\s+nur|observe\s+only|"
    r"keine\s+(?:dateien|änderungen|aenderungen|modifikationen)\s+"
    r"(?:schreiben|vornehmen|machen|ändern|aendern)|"
    r"(?:schreibe|schreib|ändere|aendere|verändere|veraendere)\s+"
    r"(?:bitte\s+)?(?:bloss\s+|bloß\s+)?nichts|"
    r"(?:ändere|aendere|verändere|veraendere|schreibe|schreib)\s+"
    r"(?:oder\s+\w+\s+)?(?:bitte\s+)?keine\s+(?:projekt[-\s]?)?dateien|"
    r"nichts\s+(?:ändern|aendern|verändern|veraendern)|"
    r"ohne\s+(?:etwas\s+)?zu\s+"
    r"(?:ändern|aendern|verändern|veraendern|schreiben))\b",
    re.IGNORECASE,
)

#: Saetze, die ausdruecklich *keine* Aenderung verlangen. Sie werden vor der
#: Affirmativ-Pruefung entfernt, damit "keine Dateien schreiben" nicht als
#: Schreibaufforderung fehlinterpretiert wird.
NO_FILES_PATTERN = re.compile(
    r"\bveraender\s+bloss\s+nichts\b|"
    r"\bveraendere\s+bloss\s+nichts\b|"
    r"\b(?:schreibe|schreib|schreiben|erstelle|erzeuge|erzeug|lege|ändere|aendere|"
    r"aendern|ändern|verändere|veraendere|modify|create|write)"
    r"\s+(?:bitte\s+)?(?:noch\s+)?keine\s+(?:dateien|files|tests?|aenderungen|modifikationen)\b|"
    r"\b(?:ändere|aendere|verändere|veraendere|schreibe|schreib)\s+"
    r"(?:oder\s+\w+\s+)?(?:bitte\s+)?keine\s+(?:projekt[-\s]?)?dateien\b|"
    r"\bkeine\s+(?:dateien|files|aenderungen|änderungen|modifikationen)\s+"
    r"(?:schreiben|write|erstellen|create|erzeugen|vornehmen|machen|aendern|ändern|modifizieren)\b|"
    r"\bkeine\s+(?:dateien|files|aenderungen|änderungen|modifikationen|tests?)\b|"
    r"\b(?:aendere|ändere|veraendere|verändere|modify|change)\s+(?:bitte\s+)?nichts\b|"
    r"\bnichts\s+(?:aendern|ändern|veraendern|verändern|modifizieren)\b|"
    r"\b(?:keine|keinerlei)\s+(?:aenderung|änderung|modifikation|schreibzugriff)\b|"
    r"\b(?:make|mach|mache)\s+(?:no|keine)\s+(?:changes?|modifications?|aenderungen|änderungen)\b|"
    r"\bdo\s+not\s+(?:write|create|modify|change)\b|"
    r"\bdon't\s+(?:write|create|modify|change)\b|"
    r"\bkeine\s+(?:werkzeuge|tools)\s*,?\s*die\s+"
    r"(?:schreiben|schreib|modify|modifizieren|debuggen|debug|aendern|ändern)\b|"
    r"\bohne\s+.{0,60}?\s+zu\s+"
    r"(?:schreiben|ändern|aendern|modifizieren|debuggen)\b|"
    r"\bobserve\s+only\b|\bread\s+only\s+observation\b"
)

#: „Mache eine Analyse" ist keine Dateiänderung. Solche Analyse-Verben
#: werden vor der Affirmativ-Prüfung entfernt, damit ein rein lesender
#: Analyseauftrag nicht fälschlich als Schreibauftrag gilt.
ANALYSIS_NOUN_PATTERN = re.compile(
    r"\b(?:mache|mach|make|fuehre|führe|durchfuehre|durchführ|führe)\s+"
    r"(?:eine|einen|ein|die|das|der|den)?\s*"
    r"(?:analyse|speicheranalyse|memoryanalyse|modulanalyse|prozessanalyse|"
    r"untersuchung|triage|snapshot|scan|prüfung|pruefung|"
    r"recherche|überprüfung|ueberpruefung)\b",
    re.IGNORECASE,
)

AFFIRMATIVE_WRITE_PATTERN = re.compile(
    r"\b(?:schreibe|schreib|schreiben|erstelle|erzeuge|erzeug|lege|ändere|aendere|"
    r"aendern|ändern|veraendere|verändere|modifiziere|modify|create|"
    r"write|append|replace|implement|refactor|refaktor|make|mach|mache|"
    r"change|loesche|lösche|delete|remove)\b"
    r"(?!\s+(?:bitte\s+)?(?:noch\s+)?(?:keine|nichts|no)\b)"
    r"(?!\s+mal\s+was\s+zu\b)"
)
AFFIRMATIVE_WRITE_PATTERN_STRICT = re.compile(
    r"\b(?:schreibe|schreib|schreiben|erstelle|erzeuge|erzeug|lege|ändere|aendere|"
    r"aendern|ändern|veraendere|verändere|modifiziere|modify|create|"
    r"write|append|replace|implement|refactor|refaktor|"
    r"change|loesche|lösche|delete|remove)\b"
    r"(?!\s+(?:bitte\s+)?(?:noch\s+)?(?:keine|nichts|no)\b)"
)

EVIDENCE_RULES = (
    "roher Wert ist eine Beobachtung, kein Fakt",
    "zwei Leseproben erhoehen die Konfidenz, verifizieren nichts",
    "Modul+0xDelta bindet eine Hypothese an ein Modul, nicht an eine feste Adresse",
    "fehlende Befunde sind nur im abgefragten Scope eine Nicht-Beobachtung",
    "REA erzeugt niemals verified=true",
)

LIMITS = {
    "max_scan_bytes": 64 * 1024 * 1024,
    "max_time_seconds": 12.0,
    "max_pointer_candidates": 5000,
    "max_typed_candidates": 5000,
    "observation_ttl_seconds": 900.0,
}


@dataclass(frozen=True)
class ToolPolicy:
    policy_id: str
    allow: frozenset[str]
    deny: frozenset[str]
    requires_explicit_target: bool
    evidence_rules: tuple[str, ...]
    limits: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "policy_id": self.policy_id,
            "allow": sorted(self.allow),
            "deny": sorted(self.deny),
            "requires_explicit_target": self.requires_explicit_target,
            "evidence_rules": list(self.evidence_rules),
            "limits": dict(self.limits),
        }

    def allows(self, tool_name: str) -> bool:
        return tool_name in self.allow and tool_name not in self.deny


READONLY_REA_POLICY = ToolPolicy(
    policy_id="rea-readonly-v2",
    allow=READONLY_ANALYSIS_TOOLS,
    deny=MUTATING_TOOLS,
    requires_explicit_target=True,
    evidence_rules=EVIDENCE_RULES,
    limits=LIMITS,
)


def _normalized_task(task: str) -> str:
    return unicodedata.normalize("NFKC", str(task or "")).casefold()


def has_rea_intent(task: str) -> bool:
    return bool(REA_INTENT_PATTERN.search(_normalized_task(task)))


def is_readonly_rea_task(task: str) -> bool:
    """Erkennt Analyseauftraege, die ohne Dateiaenderungen bleiben sollen.

    REA-Absicht allein reicht nicht; der Nutzer muss ausdruecklich read-only
    oder keine Aenderungen verlangen.
    """
    text = _normalized_task(task)
    if not REA_INTENT_PATTERN.search(text):
        return False
    if not (EXPLICIT_READONLY_PATTERN.search(text) or NO_FILES_PATTERN.search(text)):
        return False
    # Verneinungsklauseln zuerst entfernen: "keine Dateien schreiben" ist
    # keine Schreibaufforderung, "schreibe danach aber test.py" schon.
    remainder = NO_FILES_PATTERN.sub(" ", text)
    remainder = ANALYSIS_NOUN_PATTERN.sub(" ", remainder)
    # „mach mal ..." ist im Umgangssprachlichen haeufig nur ein Auftragswort
    # („mach mal kurz was zu der Datei"), kein Schreibauftrag. Nur die
    # eindeutigen Schreib-/Aenderungsverben zaehlen.
    return not AFFIRMATIVE_WRITE_PATTERN_STRICT.search(remainder)


def policy_for_task(task: str) -> ToolPolicy | None:
    """Liefert die verbindliche Policy oder None fuer normale Workspace-Auftraege."""
    return READONLY_REA_POLICY if is_readonly_rea_task(task) else None
