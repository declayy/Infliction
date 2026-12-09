# Infliction — abschliessende Verifikation (2026-11-21)

## Reihenfolge (wie gefordert)

1. **Eigener Self-Review-Loop** — `work/own_source_review_loop.py` gegen den
   eigenen Quellcode, Abbruch nach zwei aufeinanderfolgenden Läufen mit 0
   neuen verifizierten Befunden. Ergebnis: `work/own_source_loop_result.md`.
   Die bewerteten `build_exe.py`-Befunde sind Fehlalarme (PyInstaller nutzt
   `os.pathsep`; Lizenzkopien sind mit `is_file()` abgesichert).
2. **Eskalierende Probetests** — echte API, echte Endpoints, frische Projekte,
   `think=False`:
   - Stufe 1–3: `tests/test_workflow_simulation.py` (9 Tests)
   - Stufe 4: `tests/test_parity_workflow.py` (8 Tests)
   - Stufe 5: `tests/test_agent_parity_workflow.py` (2 Tests, echter Agentenlauf)
3. **Abschluss-Build** — `npm run dist` (Variante B/optimiert), EXE auf dem
   Desktop, SHA-256, Live-Smoke-Test mit `think=False`.

## Regression (final)

- Backend: `python -m pytest tests -q --tb=line` → **1027 passed, 90 subtests
  passed** (6 harmlose Windows-cp1252-Warnungen aus Junction-Tests).
- Frontend: `npm test` → **65/65 passed**.
- Fokussierte Probetests (Workflow, Parität, Agent-Parität, Commands,
  Self-Review): **50 passed, 4 subtests passed**.
- Syntax: `py_compile` aller geänderten Backend-Dateien, `node --check
  renderer/app.js`, PowerShell-Parser für `work/smoke_test.ps1`.

## Parität und darüber hinaus

Geschlossene Gap-Liste: Subagents, Hooks, Plan Mode, Checkpoints/Rewind,
Auto-Memory, MCP-Client, Headless-Exec. Zusätzlich: Slash-Befehle und Skills
mit progressive disclosure (`command_tool`, `backend/commands.py`).

Infliction-Eigenheiten, die Claude Code / Codex CLI nicht haben: REA strikt
read-only als Hypothesen-Envelope, verifizierte Selbstreflektion auf eigenen
Quellcode, UI-/Studio-Steuerung als Agent-Tool, Lab-Mutationsprotokoll mit
Opt-ins und SHA-256. Alle Inhalte bleiben uncensored.

## Waehrend der Probetests gefundene echte Bugs

- `plan_mode.approved_context()` nutzte ohne Projekt-ID einen anderen
  Schluessel als `for_project()` — Freigaben gingen im workspace-basierten
  Lauf verloren. Behebt; `server.py` übergibt jetzt `chat_ws.root`.
- Backend-Whitelist `UI_PANELS` enthielt `plan` nicht — `ui_control
  open_panel plan` wurde abgewiesen. Behebt.
- Live-Smoke-Test mit echtem Modell: eine ausdrueckliche Werkzeuganfrage wurde
  von `_is_conversational_message` als Smalltalk klassifiziert und mit
  `allow_tools=False` beantwortet; das Modell behauptete daraufhin einen Tool-
  aufruf in Prosa, ohne ihn auszufuehren. Behebt durch zusaetzliche
  Werkzeug-/Befehls-Action-Cues. Danach echter `command_tool`-Aufruf mit
  korrekten Ergebnissen (`/review`, `/test`, `/plan`) im Headless-Lauf.
- Erweiterter Self-Review-Loop (14 eigene Module): alle Antworten wurden mit
  „Keine JSON-Liste" verworfen. Ursache: der zentrale RunController ersetzte
  die gueltige, aber kurze Antwort `[]` durch seine 119-Zeichen-Notiz „Aufgabe
  bleibt offen", weil `_answer_has_substance` alles unter 40 Zeichen als
  leer ansieht. Self-Review ist eine reine Leseanalyse ohne Tests/Build;
  `Agent._skip_final_validation` schaltet die Abschlusspruefung dafuer ab.
  Regressionstest in `tests/test_self_review.py` (faellt ohne den Fix).

## Build-Artefakte

- Finaler Build: `npm run dist` (Variante B/optimiert), Backend 102,3 MB,
  Frontend-Portable 223.518.967 Bytes.
- Deployment: `C:\Users\Gstv\Desktop\infliction.exe`
- SHA-256 (Quelle und Ziel identisch):
  `C38BBB4CA1DFD5F404E067080CD6E4EED0D35A4088659E9051A2CE0AB7070962`
- Smoke-Test (`work/smoke_test.ps1`, `think=False`): `SMOKE_OK`
  - erfolgreicher Health-Check, Capabilities
    (`rea=True, vault=True, ollama=True, modell=qwythos-v2-mtp-q6k:latest`),
    7 Slash-Befehle, echter Headless-Modelllauf mit vollständiger
    Befehlsausgabe, Exit-Code 0.

## Self-Review-Loop (erweitert)

`work/own_source_review_loop.py` gegen 14 eigene Module, jetzt mit `--resume`.
Reguläres Ende nach 6 Runden mit **LOOP_ENDE: zwei Laeufe ohne neue
verifizierte Befunde** (Runden 5 und 6 sauber). Details:
`work/own_source_loop_result.md`.

## Rebuild nach dem Klassifier-Fix

Der erste Rebuild scheiterte an einer Dateisperre: PyInstaller-Onefile hinterlässt
einen Child-Prozess (`Infliction-Backend`), der das alte EXE hält. Der Smoke-Test
beendet jetzt alle passenden `Infliction-Backend`-Prozesse, nicht nur die
Bootloader-PID; außerdem wurden zwei verwaiste Prozesse manuell gestoppt.
