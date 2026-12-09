"""Geerdeter Self-Review: ein Agentenlauf pro Datei, verifizierte Befunde.

Der normale Chat ist fuer breite Auftraege gut, aber nicht belastbar genug,
um eigenen Code zu bewerten: das Modell nennt Dateien, die es nicht gelesen
hat, oder behauptet Aenderungen, die im Quelltext nicht stehen. Dieser Modus
beschraenkt den Agenten auf `read_file`/`grep`, deaktiviert Wissens-Preload,
verlangt JSON mit `file`/`line`/`evidence` und verwirft jeden Befund, dessen
Belegstelle nicht in der Datei steht.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from agent import Agent
from tools import ToolError, Workspace

SELF_REVIEW_TOOLS = frozenset({"read_file", "grep"})
MAX_FILES = 40
MAX_FINDINGS_PER_FILE = 20
MAX_TASK_CHARS = 12_000

CATEGORY_VALUES = frozenset({"attack", "defense", "attack+defense"})

REVIEW_PROMPT = (
    "Du pruefst genau EINE Quelldatei eines Desktop-Programms. Antworte NUR mit einem "
    "JSON-Array, ohne Markdown, ohne Erklaerung, ohne Quellenliste. Jeder Eintrag hat "
    "genau diese Felder: file (Dateiname), line (Positive Ganzzahl), claim (kurze "
    "Beschreibung des echten Problems), fix (konkrete Aenderung), category "
    "('attack', 'defense' oder 'attack+defense'), evidence (exakter Text der "
    "belegten Zeile oder der Zeilen um die Fundstelle). Nenne nur Befunde, die in "
    "der gelesenen Datei tatsaechlich stehen. Leere Journal-, Doku- oder "
    "Wissensbasis-Themen sind hier unerwuenscht. Keine Datei schreiben, keine "
    "Tools ausser read_file/grep verwenden, keine Websuche, keine Wissensdatenbank. "
    "BEKANNTE KORREKTE KONVENTIONEN - DARFEN NIEMALS ALS BEFUND GEMELDET WERDEN: "
    "PyInstaller --add-data nutzt os.pathsep als SRC/DEST-Trenner (';' auf Windows, "
    "':' auf Unix); eine Hilfsfunktion genau damit ist korrekt. Ein Laufwerksbuchstabe "
    "wie 'C:\\' ist kein Trennzeichen. Wenn du dir bei einer plattformspezifischen "
    "Konvention nicht sicher bist, melde gar nichts statt zu raten."
)


def _strip_fences(text: str) -> str:
    value = str(text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    return value.strip()


def parse_findings(text: str, *, file_name: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parst die JSON-Antwort eines Datei-Laufs und laesst nur valide Eintraege zu."""
    value = _strip_fences(text)
    start = value.find("[")
    end = value.rfind("]")
    if start < 0 or end <= start:
        return [], ["Keine JSON-Liste in der Antwort gefunden."]
    try:
        raw = json.loads(value[start:end + 1])
    except (TypeError, ValueError) as error:
        return [], [f"Ungueltiges JSON: {error}"]
    if not isinstance(raw, list):
        return [], ["Antwort ist keine Liste."]

    findings: list[dict[str, Any]] = []
    rejected: list[str] = []
    for item in raw[:MAX_FINDINGS_PER_FILE]:
        if not isinstance(item, dict):
            rejected.append("Eintrag ist kein Objekt.")
            continue
        name = str(item.get("file") or "").replace("\\", "/").strip()
        line = item.get("line")
        claim = str(item.get("claim") or "").strip()
        fix = str(item.get("fix") or "").strip()
        category = str(item.get("category") or "").strip().casefold()
        evidence = str(item.get("evidence") or "").strip()
        if Path(name).name != Path(file_name).name:
            rejected.append(f"Falscher Dateiname: {name or '<leer>'}")
            continue
        if isinstance(line, bool) or not isinstance(line, int) or line < 1:
            rejected.append(f"Ungueltige Zeilennummer: {line!r}")
            continue
        if not claim or not fix:
            rejected.append("Claim oder Fix fehlt.")
            continue
        if category not in CATEGORY_VALUES:
            rejected.append(f"Ungueltige Kategorie: {category or '<leer>'}")
            continue
        if not evidence or len(evidence) > 400:
            rejected.append("Beleg fehlt oder ist zu lang.")
            continue
        findings.append({
            "file": name,
            "line": line,
            "claim": claim,
            "fix": fix,
            "category": category,
            "evidence": evidence,
        })
    if len(raw) > MAX_FINDINGS_PER_FILE:
        rejected.append(f"Nur die ersten {MAX_FINDINGS_PER_FILE} Befunde geprueft.")
    return findings, rejected


def verify_finding(ws: Workspace, finding: dict[str, Any]) -> tuple[bool, str]:
    """Prueft, ob Datei, Zeile und Belegstelle wirklich existieren."""
    try:
        target = ws.resolve(str(finding.get("file") or ""))
        target.relative_to(ws.root)
    except (OSError, ValueError, ToolError):
        return False, "Datei liegt ausserhalb des Workspace oder ist ungueltig."
    if not target.is_file():
        return False, "Datei existiert nicht."
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        return False, f"Datei nicht lesbar: {error}"
    line = int(finding.get("line") or 0)
    if line < 1 or line > len(lines):
        return False, f"Zeile {line} existiert nicht (Datei hat {len(lines)} Zeilen)."
    start = max(0, line - 4)
    end = min(len(lines), line + 3)
    window = "\n".join(lines[start:end])
    evidence = re.sub(r"\s+", " ", str(finding.get("evidence") or "")).strip()
    haystack = re.sub(r"\s+", " ", window).strip()
    if evidence not in haystack:
        return False, "Belegstelle steht nicht in der geprueften Zeile."
    return True, f"{target.relative_to(ws.root).as_posix()}:{line}"


def _review_task(path: str) -> str:
    # Das Modell antwortet sonst gerne sofort "[]", ohne die Datei zu lesen.
    # Der Werkzeugaufruf wird deshalb ausdruecklich als erster Schritt verlangt.
    # Bei sehr langen Pfaden darf NICHT der Prompt abgeschnitten werden: sonst
    # verliert der Agent genau die Lese- und JSON-Anweisung. Stattdessen wird
    # der Pfad gekuerzt und die Anweisung bleibt vollstaendig erhalten.
    prefix = "SELF-REVIEW: DATEI: "
    tail = (
        "\n\nSchritt 1: Rufe read_file mit path={path!r} auf und lies die Datei. "
        "Schritt 2: Antworte mit dem JSON-Array.\n\n" + REVIEW_PROMPT
    )
    tail_with_empty_path = len(tail.format(path=""))
    # 16 Zeichen Puffer fuer escapes in path!r (z. B. Quotes, Backslashes).
    # Der Pfad steht zweimal im Task: nackt nach prefix und als {path!r} in
    # tail. Das Budget muss daher halbiert werden, sonst kuerzt der finale
    # Slicer nicht den Pfad, sondern die JSON-Anweisung (Runde 19).
    budget = (MAX_TASK_CHARS - len(prefix) - tail_with_empty_path - 16) // 2
    safe_path = str(path)[:max(1, budget)]
    task = prefix + safe_path + tail.format(path=safe_path)
    # repr() kann mehr Escapes erzeugen als der Puffer annimmt; in diesem
    # Fall nur den Pfad weiter kuerzen, niemals den Prompt.
    while len(task) > MAX_TASK_CHARS and len(safe_path) > 1:
        safe_path = safe_path[:-1]
        task = prefix + safe_path + tail.format(path=safe_path)
    return task


async def _run_one_file(
    *,
    ws: Workspace,
    path: str,
    ollama: Any,
    model: str,
    think: bool,
    num_ctx: int,
    temperature: float,
) -> dict[str, Any]:
    task = _review_task(path)
    agent = Agent(
        ollama=ollama,
        workspace=ws,
        model=model,
        num_ctx=num_ctx,
        temperature=temperature,
        think=think,
        reflections=False,
        call_timeout=90.0,
        no_knowledge=True,
        tool_filter=SELF_REVIEW_TOOLS,
    )
    # Self-Review ist eine reine Leseanalyse: keine Tests, kein Build, keine
    # Artefaktpruefung. Die zentrale Abschlusspruefung wuerde sonst eine
    # "Aufgabe bleibt offen"-Notiz an die JSON-Antwort haengen.
    agent._skip_final_validation = True
    final = ""
    file_read = False
    try:
        async for event in agent.run(
            [{"role": "user", "content": task}], task, persist=False,
        ):
            if event.get("type") == "final":
                final = str(event.get("text") or "")
            elif event.get("type") == "tool_result" and event.get("ok"):
                if Path(path).name in str(event.get("preview") or ""):
                    file_read = True
            elif event.get("type") == "error":
                return {
                    "file": path,
                    "findings": [],
                    "rejected": [str(event.get("message") or "Modellfehler")],
                }
    except Exception as error:  # ein Dateilauf darf die Reihe nicht abbrechen
        return {
            "file": path,
            "findings": [],
            "rejected": [f"Lauf fehlgeschlagen: {type(error).__name__}: {error}"],
        }

    if not file_read:
        return {
            "file": path,
            "findings": [],
            "rejected": ["Keine erfolgreiche Dateilektüre im Review-Lauf."],
        }

    findings, rejected = parse_findings(final, file_name=path)
    accepted: list[dict[str, Any]] = []
    for finding in findings:
        # Der Prompt verlangt einen DATEINAMEN, das Modell liefert also z. B.
        # 'agent.py' statt 'backend/agent.py'. parse_findings prueft nur den
        # Basename - hier wird der Pfad auf die tatsaechlich gelesene Datei
        # festgelegt. Das verhindert zugleich, dass ein Befund mit gleichem
        # Basename gegen eine andere Datei verifiziert und ihr zugeschrieben
        # wird.
        finding["file"] = path
        ok, reason = verify_finding(ws, finding)
        if ok:
            accepted.append({**finding, "verified_at": reason})
        else:
            rejected.append(f"{finding['file']}:{finding['line']}: {reason}")
    return {"file": path, "findings": accepted, "rejected": rejected}


async def run_self_review(
    *,
    ws: Workspace,
    files: list[str],
    ollama: Any,
    model: str,
    think: bool = False,
    num_ctx: int = 32768,
    temperature: float = 0.2,
    own_source: bool = False,
) -> dict[str, Any]:
    """Fuehrt einen verifizierten Self-Review pro Datei aus."""
    unique: list[str] = []
    for raw in files[:MAX_FILES]:
        path = str(raw or "").replace("\\", "/").strip().lstrip("./")
        if not path or path in unique:
            continue
        try:
            resolved = ws.resolve(path)
            resolved.relative_to(ws.root)
        except (OSError, ValueError, ToolError):
            continue
        if resolved.is_file():
            unique.append(path)

    runs: list[dict[str, Any]] = []
    for path in unique:
        runs.append(await _run_one_file(
            ws=ws, path=path, ollama=ollama, model=model,
            think=think, num_ctx=num_ctx, temperature=temperature,
        ))

    findings = [item for run in runs for item in run["findings"]]
    rejected = [
        {"file": run["file"], "reason": reason}
        for run in runs for reason in run["rejected"]
    ]
    return {
        "ok": True,
        "own_source": bool(own_source),
        "files": unique,
        "findings": findings,
        "rejected": rejected,
        "counts": {
            "files": len(unique),
            "findings": len(findings),
            "rejected": len(rejected),
        },
    }
