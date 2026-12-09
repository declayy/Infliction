"""Slash-Befehle und Agent Skills mit progressive disclosure.

Skills werden aus `.agents/skills`, `.claude/skills`, `.infliction/skills`
und den entsprechenden Benutzerordnern entdeckt. Skill-Ressourcen werden
einzeln und begrenzt als Text gelesen; sie werden nicht durch dieses Modul
ausgefuehrt. Alle aufgeloesten Pfade bleiben im jeweiligen Skill-Ordner.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

COMMANDS_REL = Path(".infliction") / "commands"
SKILLS_REL = Path(".infliction") / "skills"
MAX_BODY_CHARS = 24_000
MAX_RESOURCE_CHARS = 32_000
MAX_DESCRIPTION_CHARS = 300
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SLASH_INVOCATION_RE = re.compile(
    r"^/([a-z0-9][a-z0-9._-]{0,63})(?:[ \t]+([\s\S]*))?$", re.IGNORECASE,
)
BUILTIN_SUPERPOWERS_DIR = Path(__file__).resolve().parent / "builtin_skills" / "superpowers" / "skills"
_SKILL_DIRECTORY_SPECS = (
    (Path(".agents") / "skills", "project:.agents/skills"),
    (Path(".claude") / "skills", "project:.claude/skills"),
    (SKILLS_REL, "project:.infliction/skills"),
    (Path(".agents") / "skills", "global:.agents/skills"),
    (Path(".claude") / "skills", "global:.claude/skills"),
    (SKILLS_REL, "global:.infliction/skills"),
)

# Eingebaute Befehle: sofort verfuegbar, auch ohne Projektdateien.
BUILTIN_COMMANDS: dict[str, tuple[str, str]] = {
    "review": (
        "Eigenen Quellcode verifiziert reviewen",
        "Fuehre einen verifizierten Self-Review auf dem eigenen Quellcode aus. "
        "Nur Befunde mit Datei:Zeile und Belegstelle uebernehmen.",
    ),
    "test": (
        "Tests im Projekt ausfuehren",
        "Fuehre den passenden Testlauf ueber run_tests aus und berichte "
        "Fehler mit Datei:Zeile.",
    ),
    "plan": (
        "Nur-Lese-Plan erstellen und zur Freigabe einreichen",
        "Analysiere die Aufgabe mit Lese-/Suchwerkzeugen, erstelle einen "
        "schrittweisen Plan und reiche ihn mit plan_tool submit ein.",
    ),
    "goal": (
        "Projektziel speichern, anzeigen oder verifizieren",
        "Verwalte ein dauerhaftes Projektziel mit task_tool. Bei einem Ziel als "
        "Argument: rufe zuerst task_tool(action='list') auf, pruefe auf ein "
        "bereits vorhandenes gleiches Ziel mit Titelpraefix '[GOAL]'. Bewahre den "
        "vollstaendigen Nutzerauftrag in source_request auf. Extrahiere jede "
        "explizite Anforderung einzeln in requirements, notiere abgeleitete "
        "Annahmen in assumptions und unbeantwortete Rueckfragen in open_questions "
        "(jeweils JSON-Listen, [] wenn leer). Vergleiche vor dem Speichern jede "
        "Teilanweisung des Originalauftrags mit diesen Listen; fuege keine "
        "Anforderungen hinzu. Formuliere acceptance_criteria als JSON-Liste von "
        "Objekten {text, verification:{tool, contains}}. Lege fuer jedes Kriterium "
        "vor Implementierungsbeginn das passende Pruefwerkzeug und einen konkreten "
        "Erfolgsmarker fest, der spaeter in dessen erfolgreicher Ausgabe vorkommen "
        "muss. Lege sonst genau einen Eintrag mit "
        "task_tool(action='add', priority='critical', title='[GOAL] ...', "
        "description=..., source_request=..., requirements=..., assumptions=..., "
        "open_questions=..., acceptance_criteria=...) an. source_request sowie beide "
        "Intake-Listen sind fuer Goals Pflicht; verwende [] wenn keine Annahmen oder "
        "Rueckfragen bestehen. Bestehende Goals ohne diese strukturierten Felder "
        "aktualisierst du mit task_tool(action='update') und denselben Intake-Feldern. "
        "Bei mehrstufigen Zielen zerlege das Ziel vor der Umsetzung atomar mit "
        "task_tool(action='decompose', task_id=..., subtasks=...). Jede Teilaufgabe "
        "braucht title, requirements und acceptance_criteria mit einem "
        "Verifikationsplan je Kriterium; depends_on verwendet "
        "1-basierte Indizes innerhalb der Liste. Fuehre die Teilaufgaben der Reihe "
        "nach aus und schliesse jede erst mit belegter Verifikation ab. Das Elternziel "
        "kann erst abgeschlossen werden, wenn alle Teilaufgaben erledigt sind. "
        "Pruefe jedes Kriterium anhand aktueller Werkzeug-/Test-/Dateiergebnisse und "
        "rufe task_tool(action='verify', task_id=..., criterion_id=..., evidence=...) auf. "
        "evidence muss ein exakter Ausschnitt aus der erfolgreichen gespeicherten "
        "Ausgabe des vorab festgelegten Werkzeugs sein und den Erfolgsmarker enthalten. "
        "Im aktuellen Lauf werden Run und Schritt eindeutig "
        "gesucht; fuer fruehere Laeufe lies run_log_tool und gib evidence_run_id sowie "
        "bei Mehrdeutigkeit evidence_step_id an. Ein bloss behaupteter oder "
        "geplanter Schritt ist kein Beleg; manuelle Zusammenfassungen genuegen nicht. "
        "task_tool(action='done') wird fuer Goals erst nach Verifikation "
        "aller Kriterien akzeptiert. "
        "Nicht beim Anlegen beenden: fuehre danach im selben Lauf die Arbeit am Ziel "
        "im verifizierten Loop wie `/loop` aus. Erstelle oder aktualisiere "
        "die projektbezogene `.infliction/tasks/<projekt_id>/ACTIVE_TASK.md` mit Ziel, "
        "pruefbaren Abnahmekriterien, geordneten Schritten, Belegen und dem naechsten "
        "offenen Schritt. Passe den Plan an, wenn Werkzeugergebnisse oder neue "
        "Erkenntnisse den bisherigen Weg widerlegen; verwende dann "
        "task_tool(action='replan', task_id=..., replace_tasks='[...IDs...]', "
        "subtasks='[...]', replan_reason='...'), um nur offene todo/blocked-Schritte "
        "zu ersetzen oder neue Schritte anzufuegen. Begonnene und erledigte Arbeit "
        "sowie Belege bleiben erhalten; abhaengige Schritte muessen gemeinsam "
        "ersetzt werden. Dokumentiere den Grund auch in ACTIVE_TASK.md. "
        "Arbeite Schritt fuer Schritt weiter, bis alle Kriterien anhand "
        "aktueller Ergebnisse verifiziert sind oder ein echtes Hindernis/Run-Budget "
        "erreicht ist. Bei einem Hindernis: Status `incomplete`, Grund und konkreten "
        "Fortsetzungsschritt in der Notiz speichern und diesen nennen; niemals als "
        "abgeschlossen darstellen. Bei erneutem identischem Ziel: vorhandene Notiz "
        "und Belege fortsetzen, nicht neu anfangen. Interne Run-IDs oder "
        "Steuerungsbegriffe nicht in die Nutzerantwort aufnehmen. "
        "Ohne Argument: liste die [GOAL]-Eintraege samt Status und naechstem offenen "
        "Schritt mit task_tool(action='list'). Bei 'complete <ID>': lies zuerst den "
        "Eintrag mit task_tool(action='get', task_id=...), pruefe jedes offene Kriterium "
        "anhand aktueller Belege, rufe dafuer je Kriterium task_tool(action='verify', "
        "task_id=..., criterion_id=..., evidence=...) auf und markiere ihn erst nach "
        "vollstaendiger Verifikation mit task_tool(action='done', task_id=..., note=...). "
        "Gib kein Ziel als erledigt "
        "aus, solange Kriterien offen oder ungetestet sind.",
    ),
    "loop": (
        "Aufgabe in einem verifizierten Arbeitsloop ausfuehren",
        "Arbeite das Argument oder ein aktives Projektziel ab. Wenn kein Ziel als "
        "Argument vorliegt, ermittle es mit task_tool(action='list') aus den offenen "
        "Eintraegen mit Praefix '[GOAL]'; bei keinem oder mehreren passenden Zielen "
        "stelle genau eine konkrete Rueckfrage. Nutze den bestehenden Agentenloop: "
        "untersuche den Ist-Stand, fuehre den naechsten konkreten "
        "Werkzeugschritt aus, pruefe dessen Ergebnis gegen die Abnahmekriterien und "
        "repariere erkennbare Fehler. Wiederhole diese Schritte, solange ein "
        "ausfuehrbarer Arbeitsschritt offen ist und das Run-Budget reicht. Beende "
        "nicht nach einer Absichtserklaerung, einem Plan oder einem blossen 'okay'. "
        "Bei echter externer Blockade stelle genau eine konkrete Rueckfrage; sonst "
        "arbeite weiter. Wenn das Run-Budget vor der Fertigstellung endet, sichere "
        "den offenen Stand mit task_tool und melde ihn klar als offen. Behaupte "
        "Abnahmekriterien nur dann als erfuellt, wenn Werkzeug- oder Testergebnisse "
        "das belegen. Bei einem [GOAL] lies die gespeicherten requirements und "
        "acceptance_criteria mit task_tool(action='get'), pruefe offene Kriterien "
        "und dokumentiere jedes einzelne erst nach aktuellem Beleg aus dem "
        "definierten Werkzeug samt Erfolgsmarker mit "
        "task_tool(action='verify', task_id=..., criterion_id=..., evidence=...). "
        "Verwende dafuer einen exakten Ausschnitt aus tool_finished.output_preview, "
        "der vom vorab definierten Tool stammt und den Erfolgsmarker enthaelt. "
        "Im aktuellen Lauf werden Run und Schritt eindeutig aufgeloest; fuer fruehere "
        "Laeufe nutze run_log_tool fuer evidence_run_id und evidence_step_id. Ein Plan "
        "oder eine Behauptung ist kein Beleg. Bei einem mehrstufigen Ziel lies die "
        "Teilaufgaben mit task_tool(action='get'); falls noch keine Zerlegung existiert, "
        "rufe decompose mit pruefbaren Paketen und einem Verifikationsplan "
        "{tool, contains} pro Kriterium auf und arbeite sie ab. Wenn neue "
        "Evidenz offene Schritte widerlegt, rufe replan mit replace_tasks, subtasks "
        "und replan_reason auf; ersetze nur todo/blocked-Schritte und erhalte "
        "gestartete sowie erledigte Arbeit samt Belegen. Passe ACTIVE_TASK.md an. "
        "Schliesse das Elternziel erst nach Abschluss aller Teilaufgaben.",
    ),
    "checkpoint": (
        "Aktive Datei sichern",
        "Lege mit checkpoint_tool snapshot einen Checkpoint der aktiven Datei an.",
    ),
    "memory": (
        "Projektgedaechtnis verwalten",
        "Lies und suche Gedächtniseinträge; mit memory_tool append, edit_entry "
        "und delete_entry kannst du einzelne Einträge ergänzen, ändern oder löschen.",
    ),
    "explain": (
        "Aenderungen verstaendlich erklaeren",
        "Erklaere den aktuellen Stand und die getroffenen Entscheidungen "
        "kurz und quellenbasiert.",
    ),
    "help": (
        "Verfuegbare Befehle und Skills anzeigen",
        "Liste alle verfuegbaren Befehle und Skills mit ihren Beschreibungen.",
    ),
    "tools": (
        "Verfuegbare Agent-Werkzeuge anzeigen",
        "Rufe tool_catalog auf, liste alle Agent-Werkzeuge mit Gruppe, "
        "Beschreibung und Read-only-/Mutating-Flags und oeffne das Werkzeug-Panel.",
    ),
    "debug": (
        "Persistentes Run-Log oeffnen",
        "Rufe ui_control mit action='open_panel' und panel='debug' auf. Das "
        "oeffnet das verschluesselte Detailprotokoll mit Gedanken, Pruefungen, "
        "Entscheidungen und Werkzeugen des aktuellen Projekts.",
    ),
}


def _safe_name(name: str) -> str:
    value = str(name or "").strip().lstrip("/").casefold()
    if not _NAME_RE.fullmatch(value):
        raise ValueError("Ungueltiger Name (nur a-z, 0-9, '.', '_', '-').")
    return value


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Minimalistisches YAML-Frontmatter (key: value), ohne externe Libs."""
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            for line in parts[1].splitlines():
                if ":" in line:
                    key, _, value = line.partition(":")
                    meta[key.strip().casefold()] = value.strip().strip("\"'")
            body = parts[2].lstrip("\r\n")
    return meta, body.strip()


def _root(root: Path | str | None) -> Path | None:
    return Path(root).resolve() if root else None


def _is_linklike(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())
    except OSError:
        return True


def _safe_path(base: Path, relative: Path) -> Path | None:
    """Nur Pfade innerhalb des Workspace, ohne Links nach draussen zu folgen."""
    candidate = base
    for part in relative.parts:
        candidate = candidate / part
        if _is_linklike(candidate):
            return None
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        return None
    return resolved


def _resolve_in(base: Path, name: str) -> Path | None:
    candidate = _safe_path(base, COMMANDS_REL / f"{name}.md")
    return candidate if candidate is not None and candidate.is_file() else None


def _skill_directories(root: Path | str | None) -> list[tuple[Path, Path, str]]:
    rows: list[tuple[Path, Path, str]] = []
    project = _root(root)
    if project is not None:
        rows.extend((project, relative, source) for relative, source in _SKILL_DIRECTORY_SPECS[:3])
    home = Path.home().resolve()
    rows.extend((home, relative, source) for relative, source in _SKILL_DIRECTORY_SPECS[3:])
    rows.append((BUILTIN_SUPERPOWERS_DIR, Path("."), "builtin:superpowers"))
    return rows


def _find_skill(root: Path | str | None, name: str) -> tuple[Path, Path, str] | None:
    try:
        key = _safe_name(name)
    except ValueError:
        return None
    for base, relative, source in _skill_directories(root):
        skill = _safe_path(base, relative / key)
        manifest = _safe_path(base, relative / key / "SKILL.md")
        if (skill is not None and skill.is_dir() and manifest is not None
                and manifest.is_file()):
            return skill, manifest, source
    return None


def list_commands(root: Path | str | None = None) -> list[dict[str, str]]:
    """Nur Namen und Beschreibungen — progressive disclosure Stufe 1."""
    rows = [
        {"name": name, "description": desc[:MAX_DESCRIPTION_CHARS], "source": "builtin"}
        for name, (desc, _) in BUILTIN_COMMANDS.items()
    ]
    base = _root(root)
    if base is not None:
        directory = _safe_path(base, COMMANDS_REL)
        if directory is not None and directory.is_dir():
            for path in sorted(directory.glob("*.md")):
                if _is_linklike(path) or not path.is_file():
                    continue
                try:
                    name = _safe_name(path.stem)
                except ValueError:
                    continue
                meta, body = _parse_frontmatter(path.read_text(encoding="utf-8")[:8000])
                desc = meta.get("description") or next(
                    (line.strip("# ").strip() for line in body.splitlines() if line.strip()),
                    "Projektbefehl",
                )
                rows.append({
                    "name": name,
                    "description": str(desc)[:MAX_DESCRIPTION_CHARS],
                    "source": "project",
                })
    return rows


def load_command(root: Path | str | None, name: str) -> tuple[bool, str]:
    """Vollstaendigen Prompt eines Befehls laden — Stufe 2."""
    try:
        key = _safe_name(name)
    except ValueError as exc:
        return False, str(exc)
    base = _root(root)
    path = _resolve_in(base, key) if base else None
    if path is not None:
        _, body = _parse_frontmatter(path.read_text(encoding="utf-8")[:MAX_BODY_CHARS * 2])
        return True, body[:MAX_BODY_CHARS]
    entry = BUILTIN_COMMANDS.get(key)
    if entry:
        return True, entry[1]
    return False, f"Unbekannter Befehl: {key}"


def list_skills(root: Path | str | None = None) -> list[dict[str, str]]:
    """Skills mit Name und Beschreibung, ohne den Body zu laden."""
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for base, relative, source in _skill_directories(root):
        directory = _safe_path(base, relative)
        if directory is None or not directory.is_dir():
            continue
        for skill in sorted(directory.iterdir()):
            if not skill.is_dir() or _is_linklike(skill):
                continue
            try:
                name = _safe_name(skill.name)
            except ValueError:
                continue
            if name in seen:
                continue
            path = _safe_path(base, relative / skill.name / "SKILL.md")
            if path is None or not path.is_file():
                continue
            try:
                meta, body = _parse_frontmatter(path.read_text(encoding="utf-8")[:8000])
            except (OSError, UnicodeError):
                continue
            desc = meta.get("description") or next(
                (line.strip("# ").strip() for line in body.splitlines() if line.strip()),
                "Projekt-Skill",
            )
            rows.append({
                "name": name,
                "description": str(desc)[:MAX_DESCRIPTION_CHARS],
                "source": source,
            })
            seen.add(name)
    return rows


def load_skill(root: Path | str | None, name: str) -> tuple[bool, str]:
    try:
        key = _safe_name(name)
    except ValueError as exc:
        return False, str(exc)
    found = _find_skill(root, key)
    if found is None:
        return False, f"Unbekannter Skill: {key}"
    _, path, _ = found
    try:
        _, body = _parse_frontmatter(path.read_text(encoding="utf-8")[:MAX_BODY_CHARS * 2])
    except (OSError, UnicodeError) as exc:
        return False, f"Skill kann nicht gelesen werden: {exc}"
    return True, body[:MAX_BODY_CHARS]


def load_skill_resource(
    root: Path | str | None, name: str, resource: str,
) -> tuple[bool, str]:
    ok, resolved = resolve_skill_resource_path(root, name, resource)
    if not ok:
        return False, resolved
    path = Path(resolved)
    try:
        if path.stat().st_size > MAX_RESOURCE_CHARS * 4:
            return False, f"Skill-Ressource ueberschreitet {MAX_RESOURCE_CHARS} Zeichen."
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return False, f"Skill-Ressource kann nicht gelesen werden: {exc}"
    return True, content[:MAX_RESOURCE_CHARS]


def resolve_skill_resource_path(
    root: Path | str | None, name: str, resource: str,
) -> tuple[bool, str]:
    """Return an existing resource path after validating it stays in its skill."""
    found = _find_skill(root, name)
    if found is None:
        return False, f"Unbekannter Skill: {str(name or '')[:80]}"
    skill, _, _ = found
    raw = str(resource or "").strip().replace("\\", "/")
    relative = PurePosixPath(raw)
    if (not raw or relative.is_absolute() or any(part in {".", ".."} for part in relative.parts)
            or (relative.parts and ":" in relative.parts[0])):
        return False, "Ungueltiger Skill-Ressourcenpfad."
    path = _safe_path(skill, Path(*relative.parts))
    if path is None or not path.is_file():
        return False, "Skill-Ressource nicht gefunden oder nicht innerhalb des Skill-Ordners."
    return True, str(path)


def skill_context(root: Path | str | None) -> str:
    """Kurze Skill-Liste als Systemkontext (progressive disclosure Stufe 1)."""
    rows = list_skills(root)
    if not rows:
        return ""
    lines = [
        "Verfuegbare Agent-Skills (project/global, mit command_tool(action='show') laden).",
        "Bei passenden Skill-Beschreibungen den Inhalt laden; relative Referenzdateien "
        "anschliessend mit command_tool(action='resource', name=..., resource=...) lesen. "
        "Bei einem benoetigten Skript dessen Pfad mit action='path' ermitteln; erst nach "
        "dem Lesen und Pruefen ausdruecklich ueber shell_tool starten.",
    ]
    lines.extend(
        f"- {r['name']}: {r['description']} [{r['source']}]"
        for r in rows[:40]
    )
    return "\n".join(lines)


def resolve(root: Path | str | None, name: str) -> tuple[bool, str, str]:
    """Befehl oder Skill finden. Rueckgabe: ok, Prompt, Quelle."""
    key = str(name or "").strip().lstrip("/")
    ok, text = load_command(root, key)
    if ok:
        return True, text, "command"
    ok, text = load_skill(root, key)
    if ok:
        return True, text, "skill"
    return False, f"Unbekannter Befehl oder Skill: {str(name or '')[:120]}", ""


def resolve_slash_invocation(root: Path | str | None, text: str) -> dict[str, str] | None:
    """Expand an exact slash command before the model sees the user turn."""
    match = _SLASH_INVOCATION_RE.fullmatch(str(text or "").strip())
    if not match:
        return None
    name = match.group(1).casefold()
    arguments = str(match.group(2) or "").strip()
    ok, prompt, source = resolve(root, name)
    if not ok:
        return None
    has_argument_slot = "$ARGUMENTS" in prompt or "${ARGS}" in prompt
    prompt = prompt.replace("${ARGS}", arguments).replace("$ARGUMENTS", arguments)
    if arguments and not has_argument_slot:
        prompt += "\n\nNutzerargumente fuer diesen Slash-Befehl:\n" + arguments
    task = f"SLASH-BEFEHL /{name} ({source})\n\n{prompt}"
    return {
        "name": name,
        "arguments": arguments,
        "source": source,
        "prompt": prompt,
        "task": task,
    }


def as_dict(root: Path | str | None) -> dict[str, Any]:
    return {"commands": list_commands(root), "skills": list_skills(root)}
