from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import re


class RunPhase(str, Enum):
    PLANNING = "planning"
    ACTING = "acting"
    OBSERVING = "observing"
    VERIFYING = "verifying"
    RECOVERING = "recovering"
    COMPLETED = "completed"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class ActionRecord:
    action_id: int
    tool: str
    arguments: str
    ok: bool
    result_digest: str
    error_key: str | None
    changed_paths: tuple[str, ...]
    progress: bool
    recovery_path: str = ""


# RECOVERING darf auch direkt in COMPLETED gehen: Nach einer erfolgreichen
# Recovery kann die naechste Modellrunde ohne weiteren Werkzeugaufruf final
# antworten; finish() wuerde sonst mit ValueError abbrechen (Runde 20).
_ALLOWED_TRANSITIONS = {
    RunPhase.PLANNING: {RunPhase.ACTING, RunPhase.VERIFYING, RunPhase.RECOVERING,
                        RunPhase.COMPLETED, RunPhase.BLOCKED},
    RunPhase.ACTING: {RunPhase.OBSERVING, RunPhase.BLOCKED},
    RunPhase.OBSERVING: {RunPhase.PLANNING, RunPhase.ACTING, RunPhase.VERIFYING, RunPhase.RECOVERING,
                         RunPhase.COMPLETED, RunPhase.BLOCKED},
    RunPhase.VERIFYING: {RunPhase.PLANNING, RunPhase.ACTING, RunPhase.RECOVERING,
                         RunPhase.COMPLETED, RunPhase.BLOCKED},
    RunPhase.RECOVERING: {RunPhase.ACTING, RunPhase.PLANNING, RunPhase.VERIFYING,
                          RunPhase.COMPLETED, RunPhase.BLOCKED},
    RunPhase.COMPLETED: set(),
    RunPhase.BLOCKED: set(),
}


def _error_fingerprint(tool: str, output: str) -> str:
    normalized = re.sub(r"\s+", " ", output).strip().casefold()
    normalized = re.split(
        r"\b(?:aehnlicher abschnitt|similar(?:\s+source)?\s+context)\b",
        normalized,
        maxsplit=1,
    )[0].strip()
    normalized = re.sub(r"\bline \d+\b", "line #", normalized)
    normalized = re.sub(r"\b\d+(?:\.\d+)?s\b", "#s", normalized)
    if tool.casefold() == "ui_control" and normalized.startswith("unbekannte ui-aktion:"):
        normalized = "unbekannte ui-aktion: action is outside the ui_control schema"
    return f"{tool.casefold()}:{normalized}"


def _digest(text: str) -> str:
    text = re.sub(r"\bev_[A-Za-z0-9_-]+\b", "ev_<id>", text)
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _test_failure_digest(details: str) -> str:
    normalized = (details or "").casefold()
    exception_lines = re.findall(
        r"(?m)^\s*((?:assertionerror|[a-z_][\w.]+(?:error|exception)):[^\r\n]*)\s*$",
        normalized,
    )
    if exception_lines:
        normalized = "\n".join(exception_lines)
    normalized = re.sub(
        r"(?m)^\s*file\s+[\"'][^\"']+[\"']\s*,\s*line\s+\d+.*$",
        "file <path>, line #",
        normalized,
    )
    normalized = re.sub(r"\bline \d+\b", "line #", normalized)
    normalized = re.sub(r"[a-z]:\\[^\s\"']+", "<path>", normalized)
    return _digest(re.sub(r"\s+", " ", normalized).strip()[:6000])


def _recovery_alternative_tools(
    tool: str, detail: str, offered: list[str] | tuple[str, ...],
) -> list[str]:
    names = list(dict.fromkeys(str(name).strip() for name in offered if str(name).strip()))
    normalized = str(detail or "").casefold()
    if "no app is open" in normalized:
        candidates = [name for name in names if name.endswith("open_binary")]
    elif any(marker in normalized for marker in (
        "file not found", "datei nicht gefunden", "no such file", "path not found",
    )):
        candidates = [name for name in names if name in {
            "list_dir", "glob_files", "search_files", "grep",
        }]
    elif "schema" in normalized or "invalid_input" in normalized or "invalid input" in normalized:
        candidates = [name for name in names if name in {
            "tool_catalog", "mcp__rea__list_tools", "mcp__rea__get_tool_schema",
        }]
    elif tool == "read_file":
        candidates = [name for name in names if name in {
            "list_dir", "glob_files", "search_files", "grep", "read_json",
        }]
    elif tool == "reverse_toolkit" or tool.startswith("mcp__rea__"):
        candidates = [name for name in names if (
            name in {"analyze_binary", "reverse_toolkit"}
            or (name.startswith("mcp__rea__") and name != tool)
        )]
    elif tool in {"web_fetch", "web_crawl"}:
        candidates = [name for name in names if name in {"web_search", "browser_control"}]
    elif tool == "run_tests":
        candidates = [name for name in names if name in {
            "read_file", "grep", "write_file", "replace_in_file", "run_project_check",
        }]
    else:
        candidates = []
    return candidates[:8]


def _tool_calls(arguments: str) -> list[tuple[str, str]]:
    try:
        payload = json.loads(arguments)
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    tools = payload.get("tools")
    args = payload.get("arguments")
    if not isinstance(tools, list):
        return []
    if not isinstance(args, list):
        args = [{} for _ in tools]
    return [
        (str(name or ""), json.dumps(arg, sort_keys=True, ensure_ascii=False, default=str))
        for name, arg in zip(tools, args)
    ]


@dataclass
class AgentRunController:
    max_recoveries: int = 1
    max_model_recoveries: int = 2
    max_stagnation_recoveries: int = 1
    phase: RunPhase = RunPhase.PLANNING
    actions: list[ActionRecord] = field(default_factory=list)
    _pending: tuple[int, str, str, str] | None = None
    _last_error_key: str | None = None
    _same_error_count: int = 0
    _recoveries_for_error: int = 0
    _same_errors_by_tool: dict[str, int] = field(default_factory=dict)
    _recoveries_by_tool_error: dict[str, int] = field(default_factory=dict)
    _last_test_signature: tuple[tuple[str, ...], tuple[str, ...], str] | None = None
    _same_test_runs: int = 0
    _last_test_product_revision: int | None = None
    _last_model_error_key: str | None = None
    _same_model_error_count: int = 0
    _stagnation_pattern: tuple[tuple[str, str, str], tuple[str, str, str]] | None = None
    _stagnation_recoveries: int = 0
    _same_action_signature: tuple[str, str, str] | None = None
    _same_action_count: int = 0
    _same_action_recoveries: int = 0
    _multi_stagnation_pattern: tuple[tuple[str, str, str], ...] | None = None
    _multi_stagnation_recoveries: int = 0
    _multi_stagnation_action_count: int = 0
    _stuck_nudge: tuple[str, str] | None = None
    _stuck_nudge_taken: bool = False
    _last_recovery_path: str = ""
    _last_offered_tools: tuple[str, ...] = ()

    @property
    def last_recovery_path(self) -> str:
        return self._last_recovery_path

    def transition(self, target: RunPhase) -> None:
        if target not in _ALLOWED_TRANSITIONS[self.phase]:
            raise ValueError(f"invalid run phase transition: {self.phase.value} -> {target.value}")
        self.phase = target

    def take_stuck_nudge(
        self, *, available_tools: list[str] | tuple[str, ...] | None = None,
        recovery_guidance: dict[str, str] | None = None,
    ) -> str | None:
        """Einmaliger, konkreter Hinweis bei einem wiederholten Aktionsfehler.

        Orientiert an OpenHands' StuckDetector: erst eine korrigierende
        Anweisung mit dem echten Werkzeugnamen und der neuesten Fehlermeldung,
        danach hardness Stopp durch die Recovery-Grenze des Controllers.
        """
        if self._stuck_nudge_taken or self._stuck_nudge is None:
            return None
        self._stuck_nudge_taken = True
        tool, detail = self._stuck_nudge
        excerpt = " ".join(str(detail).split())[:500]
        offered = list(dict.fromkeys(
            str(name).strip() for name in (available_tools or ()) if str(name).strip()
        ))
        self._last_offered_tools = tuple(offered)
        offered_text = ", ".join(offered[:40]) if offered else "KEINE"
        normalized = excerpt.casefold()
        targeted_guidance = ""
        if isinstance(recovery_guidance, dict):
            targeted_guidance = str(
                recovery_guidance.get(tool.casefold()) or ""
            ).strip()
        if targeted_guidance:
            return (
                f"Konkreter Fehler: {tool} meldete {excerpt}. "
                f"Verfuegbare Werkzeuge dieser Runde: {offered_text}. "
                "Spezifische Korrektur für diesen Fehler: "
                + targeted_guidance[:4200]
                + " Setze genau diese naechste pruefbare Aktion um und verwende "
                "nicht erneut dieselben fehlerhaften Argumente. Wenn die Korrektur "
                "erneut scheitert, nutze den neuen Toolbefund fuer den naechsten "
                "offenen Arbeitsschritt, statt den Gesamtauftrag abzubrechen."
            )
        if tool == "read_json" and any(marker in normalized for marker in (
            "ist kein array (dict)", "is not an array (dict)",
            "json root is an object with multiple arrays",
            "json-wurzel ist ein objekt mit mehreren arrays",
        )):
            return (
                f"Konkreter Fehler: {tool} meldete {excerpt}. "
                f"Verfuegbare Werkzeuge dieser Runde: {offered_text}. "
                "Gezielte Korrektur: Rufe read_json fuer dieselbe Datei genau einmal "
                "ohne array_path auf. Pruefe die ausgegebene Objektstruktur und waehle "
                "nur einen darin belegten Array-Schluessel, der zum aktuellen Auftrag "
                "passt; paginiere erst nach bestaetigtem value_type='array'. "
                "Wiederhole nicht array_path='$', erfinde keinen Schluessel und frage "
                "nicht nach der Datei, deren Pfad bereits im fehlgeschlagenen Aufruf "
                "steht. Setze danach die offene Analyse mit den gelesenen Daten fort."
            )
        recovery_hint = "Pruefe die exakten Argumente gegen das angebotene Schema."
        if "no app is open" in normalized and any(
                name.endswith("open_binary") for name in offered):
            opener = next(name for name in offered if name.endswith("open_binary"))
            recovery_hint = (
                f"REA hat keine aktive Datei-Session: oeffne das Ziel zuerst mit {opener}, "
                "warte das erfolgreiche Ergebnis ab und wiederhole danach den Session-Aufruf."
            )
        elif ("file not found" in normalized or "datei nicht gefunden" in normalized) and any(
                name in offered for name in ("list_dir", "search_files", "glob_files")
        ):
            recovery_tool = next(
                name for name in offered
                if name in {"list_dir", "search_files", "glob_files"}
            )
            recovery_hint = (
                f"Klaere den tatsaechlichen Pfad mit {recovery_tool}; rate keinen Pfad."
            )
        suggested_tools = _recovery_alternative_tools(tool, excerpt, offered)
        alternative = (
            "Nutze nur einen dazu passenden alternativen Weg aus den tatsaechlich "
            "angebotenen Werkzeugen: " + ", ".join(suggested_tools) + "."
            if suggested_tools else
            "Nutze als zweiten Weg die vorhandenen Belege und bearbeite einen "
            "unabhaengigen offenen Schritt; frage nur nach einer konkret fehlenden "
            "Information, wenn sie fuer den Fortgang zwingend ist."
        )
        return (
            f"Konkreter Fehler: {tool} meldete {excerpt}. "
            f"Verfuegbare Werkzeuge dieser Runde: {offered_text}. "
            "Option A — Gezielte Fehlerkorrektur: " + recovery_hint + " "
            "Pruefe Schema und Argumente vor dem Aufruf. Option B — Alternativweg: "
            + alternative + " Vergleiche erwarteten Fortschritt, Aufwand und "
            "Voraussetzungen; waehle den besseren Weg und fuehre nur diesen aus. "
            "Der Harness protokolliert die ausgefuehrte Wahl als Option A, Option B "
            "oder unabhaengigen Schritt. "
            "Wiederhole nicht denselben Werkzeugaufruf."
        )

    def _classify_recovery_action(self, arguments: str) -> str:
        if self.phase != RunPhase.RECOVERING or self._stuck_nudge is None:
            return ""
        failed_tool, detail = self._stuck_nudge
        current = _tool_calls(arguments)
        previous = _tool_calls(self.actions[-1].arguments) if self.actions else []
        current_failed = [args for name, args in current if name == failed_tool]
        previous_failed = [args for name, args in previous if name == failed_tool]
        if current_failed:
            return "A" if any(args not in previous_failed for args in current_failed) else "repeat"
        alternatives = set(_recovery_alternative_tools(
            failed_tool, detail, self._last_offered_tools,
        ))
        current_names = {name for name, _ in current}
        if current_names and current_names <= alternatives:
            return "B"
        if current_names & alternatives:
            return "mixed"
        return "independent"

    def begin_action(self, tool: str, arguments: dict) -> int:
        if self.phase not in {
            RunPhase.PLANNING, RunPhase.OBSERVING, RunPhase.VERIFYING, RunPhase.RECOVERING,
        }:
            raise ValueError(f"cannot begin an action while {self.phase.value}")
        if self._pending is not None:
            raise ValueError("previous action has no observation")
        action_id = len(self.actions) + 1
        serialized = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
        recovery_path = self._classify_recovery_action(serialized)
        self.transition(RunPhase.ACTING)
        self._last_recovery_path = recovery_path
        self._pending = (action_id, tool, serialized, recovery_path)
        return action_id

    def observe_action(
        self, action_id: int, tool: str, *, ok: bool, output: str,
        changed_paths: list[str] | tuple[str, ...] = (),
        errors: list[tuple[str, str]] | tuple[tuple[str, str], ...] = (),
    ) -> str:
        if self.phase != RunPhase.ACTING or self._pending is None:
            raise ValueError("there is no action awaiting observation")
        expected_id, expected_tool, arguments, recovery_path = self._pending
        if (action_id, tool) != (expected_id, expected_tool):
            raise ValueError("action observation does not match pending action")
        self.transition(RunPhase.OBSERVING)
        error_key = None if ok else _error_fingerprint(tool, output)
        paths = tuple(sorted(set(changed_paths)))
        progress = bool(ok and paths)
        record = ActionRecord(
            action_id, tool, arguments, ok, _digest(output), error_key, paths, progress,
            recovery_path,
        )
        self.actions.append(record)
        self._pending = None
        if ok:
            self._stuck_nudge = None
            self._stuck_nudge_taken = False
            if progress:
                self._same_action_signature = None
                self._same_action_count = 0
                self._same_action_recoveries = 0
            else:
                signature = (tool.casefold(), arguments, _digest(output))
                if signature == self._same_action_signature:
                    self._same_action_count += 1
                else:
                    self._same_action_signature = signature
                    self._same_action_count = 1
                    self._same_action_recoveries = 0
                if self._same_action_count >= 3:
                    if self._same_action_recoveries < self.max_stagnation_recoveries:
                        self._same_action_recoveries += 1
                        self._stuck_nudge = (
                            tool,
                            "derselbe erfolgreiche Aufruf lieferte dreimal "
                            "dasselbe Ergebnis ohne Aenderung. Nutze die bereits "
                            "vorhandene Evidence und wechsle zum naechsten offenen Schritt.",
                        )
                        self.transition(RunPhase.RECOVERING)
                        return "recover"
                    self.transition(RunPhase.BLOCKED)
                    return "blocked"
            cycle = self._repeated_multi_action_cycle()
            if cycle is None:
                self._multi_stagnation_pattern = None
                self._multi_stagnation_recoveries = 0
            else:
                if cycle != self._multi_stagnation_pattern:
                    self._multi_stagnation_pattern = cycle
                    self._multi_stagnation_recoveries = 0
                if self._multi_stagnation_recoveries < self.max_stagnation_recoveries:
                    self._multi_stagnation_recoveries += 1
                    self._multi_stagnation_action_count = len(self.actions)
                    self._stuck_nudge = (
                        "Werkzeugfolge",
                        "dieselbe mehrstufige Folge wiederholt sich ohne Fortschritt. "
                        "Nutze die bereits vorhandene Evidence und arbeite den naechsten "
                        "noch offenen Analyseschritt ab.",
                    )
                    self.transition(RunPhase.RECOVERING)
                    return "recover"
                if len(self.actions) - self._multi_stagnation_action_count >= len(cycle):
                    self.transition(RunPhase.BLOCKED)
                    return "blocked"
            pattern = self._alternating_stagnation_pattern()
            if pattern is None:
                self._stagnation_pattern = None
                self._stagnation_recoveries = 0
            else:
                if pattern != self._stagnation_pattern:
                    self._stagnation_pattern = pattern
                    self._stagnation_recoveries = 0
                if self._stagnation_recoveries < self.max_stagnation_recoveries:
                    self._stagnation_recoveries += 1
                    self._stuck_nudge = (
                        "Aktionsfolge",
                        "erfolgreiche Schritte ohne Fortschritt: "
                        + ", ".join(sorted({signature[0] for signature in pattern})),
                    )
                    self.transition(RunPhase.RECOVERING)
                    return "recover"
                self.transition(RunPhase.BLOCKED)
                return "blocked"
            if progress:
                self._last_error_key = None
                self._same_error_count = 0
                self._recoveries_for_error = 0
                self._same_errors_by_tool.clear()
                self._recoveries_by_tool_error.clear()
            return "progress" if progress else "observed"
        if errors:
            repeated: list[tuple[str, str]] = []
            repeated_details: list[tuple[str, str]] = []
            batch_errors: set[str] = set()
            for failed_tool, detail in errors:
                key = _error_fingerprint(failed_tool, detail)
                if key in batch_errors:
                    continue
                batch_errors.add(key)
                self._same_errors_by_tool[key] = self._same_errors_by_tool.get(key, 0) + 1
                if self._same_errors_by_tool[key] > 1:
                    repeated.append((key, f"{failed_tool}: {detail}"))
                    repeated_details.append((failed_tool, detail))
            if not repeated:
                return "observed"
            recovery_available = False
            for key, detail in repeated:
                recovery_limit = self.max_recoveries
                lowered = detail.casefold()
                if ("replace_in_file" in lowered
                        and ("0-mal vor" in lowered or "0 times" in lowered)):
                    recovery_limit += 1
                used = self._recoveries_by_tool_error.get(key, 0)
                if used < recovery_limit:
                    self._recoveries_by_tool_error[key] = used + 1
                    recovery_available = True
            if recovery_available:
                if repeated_details:
                    self._stuck_nudge = repeated_details[-1]
                self.transition(RunPhase.RECOVERING)
                return "recover"
            self.transition(RunPhase.BLOCKED)
            return "blocked"
        if error_key != self._last_error_key:
            self._last_error_key = error_key
            self._same_error_count = 1
            self._recoveries_for_error = 0
            return "observed"
        self._same_error_count += 1
        recovery_limit = self.max_recoveries
        lowered_output = output.casefold()
        if (tool.casefold() == "tool_batch" and "replace_in_file" in lowered_output
                and ("0-mal vor" in lowered_output or "0 times" in lowered_output)):
            recovery_limit += 1
        if self._recoveries_for_error < recovery_limit:
            self._recoveries_for_error += 1
            self._stuck_nudge = (tool, output)
            self.transition(RunPhase.RECOVERING)
            return "recover"
        self.transition(RunPhase.BLOCKED)
        return "blocked"

    def _alternating_stagnation_pattern(
        self,
    ) -> tuple[tuple[str, str, str], tuple[str, str, str]] | None:
        recent = self.actions[-6:]
        if len(recent) != 6 or any(action.progress or not action.ok for action in recent):
            return None
        signatures = [
            (action.tool, action.arguments, action.result_digest)
            for action in recent
        ]
        if (signatures[0] != signatures[1]
                and signatures[0] == signatures[2] == signatures[4]
                and signatures[1] == signatures[3] == signatures[5]):
            return tuple(sorted((signatures[0], signatures[1])))
        return None

    def _repeated_multi_action_cycle(self) -> tuple[tuple[str, str, str], ...] | None:
        recent = self.actions
        for period in range(3, 6):
            if len(recent) < period * 2:
                continue
            window = recent[-period * 2:]
            signatures = [
                (action.tool, action.arguments, action.result_digest)
                for action in window
            ]
            if (all(action.ok and not action.progress for action in window)
                    and signatures[:period] == signatures[period:]):
                cycle = tuple(signatures[:period])
                return min(cycle[index:] + cycle[:index] for index in range(period))
        return None

    def observe_tests(
        self, failed: set[str], passed: set[str], failure_details: str = "",
        product_revision: int | None = None,
    ) -> str:
        if self.phase in {RunPhase.COMPLETED, RunPhase.BLOCKED}:
            raise ValueError(f"cannot verify tests while {self.phase.value}")
        if self.phase != RunPhase.VERIFYING:
            self.transition(RunPhase.VERIFYING)
        signature = (
            tuple(sorted(failed)), tuple(sorted(passed)),
            _test_failure_digest(failure_details) if failed else "",
        )
        same_test_outcome = bool(
            self._last_test_signature
            and signature[:2] == self._last_test_signature[:2]
        )
        if (failed and same_test_outcome and product_revision is not None
                and self._last_test_product_revision == product_revision):
            signature = self._last_test_signature
        if not failed:
            self._last_test_signature = signature
            self._same_test_runs = 0
            self._last_test_product_revision = product_revision
            return "passed"
        if signature == self._last_test_signature:
            self._same_test_runs += 1
        else:
            self._last_test_signature = signature
            self._same_test_runs = 1
        self._last_test_product_revision = product_revision
        if self._same_test_runs >= 3:
            self.transition(RunPhase.BLOCKED)
            return "blocked"
        self.transition(RunPhase.RECOVERING)
        return "stagnant" if self._same_test_runs == 2 else "progress"

    def observe_model_error(self, kind: str, detail: str) -> str:
        key = kind.casefold().strip()
        if key != self._last_model_error_key:
            self._last_model_error_key = key
            self._same_model_error_count = 1
        else:
            self._same_model_error_count += 1
        if self._same_model_error_count > self.max_model_recoveries:
            if self.phase != RunPhase.BLOCKED:
                self.transition(RunPhase.BLOCKED)
            return "blocked"
        if self.phase != RunPhase.RECOVERING:
            self.transition(RunPhase.RECOVERING)
        return "recover"

    def observe_model_success(self) -> None:
        self._last_model_error_key = None
        self._same_model_error_count = 0

    def finish(self, *, tests_passed: bool, build_passed: bool | None, gaps: list[str]) -> bool:
        self.observe_model_success()
        if tests_passed and build_passed is not False and not gaps:
            self.transition(RunPhase.COMPLETED)
            return True
        self.transition(RunPhase.BLOCKED)
        return False
