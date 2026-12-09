# Infliction vs. Claude Code / Codex CLI — verifizierter Abgleich (2026-11-21)

Die erste Tabelle und die priorisierte Lueckenliste dokumentieren den damaligen
Ausgangsstand, nicht den heutigen Funktionsstand. Massgeblich fuer den spaeteren
Stand ist die Verifikation im Abschnitt „Stand nach Umsetzung“.

Quellen: offizielle Docs (code.claude.com/docs, developers.openai.com/codex) sowie
Inflictions produktiver Quellcode (`backend/tools.py`, `backend/agent.py`,
`backend/server.py`, `backend/browser_control.py`).

## Faehigkeitsmatrix

| Faehigkeit | Claude Code | Codex CLI | Infliction |
| --- | --- | --- | --- |
| Agentenloop, Edit, Tests, Web | ja | ja | ja |
| Subagents / isolierte Kontexte | ja (Explore, Plan, General, Teams) | ja (Multi-Agent, Rollen, experimental) | **nein** |
| Lifecycle-Hooks | ja (20+ Events, PreToolUse deny/rewrite) | ja (12 Events) | **nein** |
| Plan Mode / Read-only-Planung | ja | ja (read-only sandbox) | nein (nur REA-Policy) |
| Checkpoints / Rewind | ja (`/rewind`) | git-basiert | **nein** |
| Auto-Memory / Projektanweisungen | CLAUDE.md + auto memory | AGENTS.md | nein (statische KB) |
| MCP-Client | ja (STDIO + HTTP) | ja (STDIO + HTTP, OAuth) | nein |
| Skills / progressive disclosure | ja | ja | teilweise (`knowledge_playbook`) |
| Second-Model Review | Subagent | `review_model` | ja (`reviewer_model`) |
| Browsersteuerung | via MCP/Plugin | via Plugin | ja (eigenes CDP-Modul, feste Aktionen) |
| REA read-only Forensik | nein | nein | ja (Alleinstellungsmerkmal) |
| Verifizierte Selbstreflektion | nein | `/review` (Diff) | ja (`self_review`) |
| UI-/Studio-Steuerung | nein | nein | ja (`ui_action`) |
| Lab-Mutationsprotokoll + Opt-ins | nein | nein | ja (Alleinstellungsmerkmal) |
| Headless-Exec | `claude -p` | `codex exec` | nein (HTTP-API) |
| Sandbox / Approvals | Permission modes + optional Bash sandbox | OS-Sandbox + approval_policy | Lab-Opt-ins (nur Zielprozesse) |

## Priorisierte Luecken

1. **Subagentsystem** — isolierte Kontexte, Rollen (Explore/Plan/General),
   Summary-Return, eigene Tool-Filter. Explizit vom User angemahnt.
2. **Hooks** — deterministische Lifecycle-Automatisierung (PreToolUse deny,
   PostToolUse Gate, SessionStart).
3. **Plan Mode** — Read-only-Planung bis Freigabe.
4. **Checkpoints / Rewind** — Datei- + Verlaufs-Snapshots.
5. **Auto-Memory** — persistente Projektanweisungen (AGENTS.md-aequivalent).
6. **MCP-Client** — STDIO/HTTP-Toolserver.
7. **Headless-Exec** — nicht-interaktiver Modus fuer CI/Skripte.

## Bewahrungspflicht

Folgende Infliction-Eigenschaften duerfen durch die Luecken-Schliessung nicht
verloren gehen:

- REA strikt read-only; Befunde sind Hypothesen; kein Schreiben/Injizieren/
  Debugger-Attach im REA-Pfad.
- Lab weiterhin explizit opt-in (`allow_write`, `allow_debug`, `allow_inject`,
  `allow_kernel`, `allow_input`, `allow_lua`); Mutationsprotokoll, SHA-256
  vorher/nachher, SSE mit integer `seq` und `stream_id`.
- Assistant-Grenzen: keine Anti-Forensik, kein Kernel-/DBVM-Treiberzugriff im
  Standardpfad (im Lab nur mit separatem `allow_kernel`-Opt-in), kein
  HID-Spoofing, keine Schreibzugriffe auf fremde laufende Spiele.
- `DEFAULT_MODEL = "qwythos-v2-mtp-q6k:latest"`; Q4 bleibt als VRAM-sparsame Variante auswaehlbar. QA `num_ctx=32768`.
- Alle Inhalte bleiben uncensored; keine Recht-/Ethik-Eintraege.

## Stand nach Umsetzung (2026-11-21, verifiziert)

Alle sieben Luecken sind geschlossen. Die obige Matrix dokumentiert den
Ausgangszustand; der aktuelle Stand ist:

| Faehigkeit | Umsetzung in Infliction | Test |
| --- | --- | --- |
| Subagents / isolierte Kontexte | `backend/subagents.py` mit 9 Rollen (von `agent_mesh_tool` validiert); das `delegate_task`-Schema ist derzeit auf 4 davon begrenzt, keine Rekursion, Status-API | `test_subagents.py`, `test_parity_workflow.py` |
| Lifecycle-Hooks | `backend/hooks.py`, 7 Events (inkl. `PreCompact`), echte Ausloesung von SessionStart/PreToolUse/PostToolUse/PreCompact/Stop/SubagentStop/Notification, keine Shell-Metazeichen ohne Opt-in | `test_hooks.py`, `test_rea_workflow_hardening.py` |
| Plan Mode | `backend/plan_mode.py`, read-only Gate, Freigabe nur via UI/HTTP | `test_plan_mode.py` |
| Checkpoints / Rewind | `backend/checkpoints.py`, SHA-256, Pfad-Escape abgewiesen | `test_checkpoints.py` |
| Auto-Memory | `backend/project_memory.py`, Systemkontext-Injektion | `test_project_memory.py` |
| MCP-Client | `backend/mcp_client.py`, STDIO + HTTP, Approval-Gating | `test_mcp_client.py` |
| Headless-Exec | `backend/headless.py`, `--message`, NDJSON | `test_headless.py` |
| Slash-Befehle + Skills | `backend/commands.py`, `command_tool`, progressive disclosure | `test_commands.py` |
| Browsersteuerung | `backend/browser_control.py`, CDP, feste Aktionen | `test_browser_control.py` |
| Verifizierte Selbstreflektion | `backend/self_review.py`, eigener Quellcode als Ziel | `test_self_review.py` |
| UI-/Studio-Steuerung | `ui_control`, `ui_action`, alle Panels | `test_agent_tools.py`, Renderer-Tests |
| REA read-only Forensik | strikt lesend, Befunde als Hypothesen | `test_analysis_policy.py` |
| Lab-Mutationsprotokoll | opt-in Flags, SHA-256 vorher/nachher | `test_hardening_lab.py` |
| Werkzeug-Katalog im Chat | `/api/tools`, `tool_catalog`, `show_tools`, durchsuchbares UI-Panel, eine gemeinsame Quelle in `tools.py` | `test_rea_workflow_hardening.py`, Renderer-Tests |
| Chat-Steuerung | `/api/chat/cancel`, `/api/chat/steer`, Chips statt verstecktem Tool-Trace, Partial Answers bleiben erhalten | `test_rea_workflow_hardening.py`, Renderer-Tests |
| Parallele Leseaufrufe | unabhängige read-only Tools parallel, stateful Tools serialisiert, Reihenfolge stabil | `test_rea_workflow_hardening.py` |
| UI-Vertrag & Chat-Komfort | Backend/Renderer-Whitelists identisch (inkl. HTML-Panels und Browser-Aktionen), Slash-Autocomplete, Kontextanzeige, Tool-Dauer im Transcript | `test_ui_contract.py`, Renderer-Tests |
| Live-Dateisynchronisierung | Werkzeug-Events + Poll → SSE `/api/fs/events`, Explorer und saubere Tabs aktualisieren sich automatisch, dirty Tabs bleiben geschützt | `test_fs_events.py`, Renderer-Tests |
| Geerdete Analysen | echte Top-Level-Liste im Systemkontext, Vorab-Lesen kleiner Textdateien, JSON-Werkzeugaufrufe werden ausgeführt, keine fremden Quellen | `test_project_overview_preload.py`, `test_agent_reflection.py` |
| Analyse-Werkzeugwahl | „Analysiere das Projekt", „Suche im Projekt nach …" und „analysier die funktionalität" bieten `list_dir`/`read_file`/`grep` an; Branding/Umbenennung bietet zusätzlich Schreibwerkzeuge; textuelle Windows-Pfade (auch unquotiert mit Leerzeichen) werden geparst; offene Ankündigungen lösen genau eine echte Leseaktion aus; REA bleibt unberührt | `test_project_analysis_tools.py` |
| Debugging / Nachvollziehbarkeit | Persistentes, verschlüsseltes Detailprotokoll über Gedanken, Prüfungen, Entscheidungen und Werkzeuge; Debug-Panel mit Filter/Export/JSON-Endpunkt; read-only CLI `dump_run_log.py` | `test_project_analysis_tools.py`, `test_projects.py`, `test_ui_contract.py` |

### Eskalierende Probetests (Workflow-Simulation)

1. Stufe 1–3: `backend/tests/test_workflow_simulation.py` (9 Tests) — echte
   API, echte Endpoints, `think=False`, frische Projekte.
2. Stufe 4: `backend/tests/test_parity_workflow.py` (8 Tests) — Checkpoint →
   Memory → MCP → Plan → Hooks → Subagents → Befehle → Gesamtdurchlauf.
   Dabei wurde ein echter Bug gefunden und behoben: `approved_context()` nutzte
   ohne Projekt-ID einen anderen Schluessel als `for_project()`, wodurch
   Freigaben im workspace-basierten Lauf verloren gingen.
3. Stufe 5: `backend/tests/test_agent_parity_workflow.py` — echter Agentenlauf
   ueber vier Tools in einer Kette mit SSE-/UI-Events.

### Alleinstellungsmerkmale gegenueber Claude Code / Codex CLI

- REA-Forensik strikt read-only mit Hypothesen-Envelope.
- Verifizierte Selbstreflektion auf den eigenen Quellcode (kein Websuche-Preload).
- UI-/Studio-Steuerung als Agent-Tool inklusive SSE-Marker.
- Lab-Mutationsprotokoll mit expliziten Opt-ins und SHA-256.
- Uncensored: Angriffs- *und* Verteidigungsanalyse ohne Zensur oder
  Recht-/Ethik-Eintraege.
