# INFLICTION

Ein Code-Editor im VSCode-Look mit einem AI-Agenten, der **reasoning**, **reflection**
und **Webresearch** betreibt – und deine Dateien wirklich anfasst.

```
codepilot/
├── START.bat                  ← Doppelklick zum Starten
├── backend/
│   ├── server.py              FastAPI: Datei-API + Chat-Streaming
│   ├── agent.py               Reasoning- / Tool- / Reflection-Loop
│   ├── tools.py               Dateien, grep, web_search, REA-, Lab- und Defense-Tools
│   ├── runtime_analysis.py    REA v2: Module, Typen, Xrefs, Pointer, Workflow
│   ├── analysis_policy.py     Autoritative Read-only-Policy (rea-readonly-v2)
│   ├── evidence_envelope.py   Pflicht-Evidenz-, Limit- und Nicht-Beobachtungs-Hülle
│   ├── windows_knowledge.py   Quellengestützte Windows-/Forensik-/RE-Wissenssuche
│   ├── coding_knowledge.py    Quellengestützte Coding-Referenzen mit Agent-Preload
│   ├── builtin_skills/        Superpowers-Workflows, zusätzlich zu AGENTS-/Claude-Skills
│   ├── knowledge_playbooks.py Neun progressive Playbooks
│   ├── lab_mode.py            Opt-in Lab-Session (Write/Patch/Freeze/Debugger/Script/Lua/Notes)
│   ├── defensive_research.py  Read-only Defense-Gegenstücke
│   └── ollama_client.py       Ollama-Streaming (thinking getrennt)
└── frontend/
    ├── main.js                Electron Hauptprozess
    ├── preload.js
    └── renderer/
        ├── index.html         Layout
        ├── styles.css         Düster-schwarz-lila Theme
        └── app.js             Editor, Explorer, Chat-Stream
```

## Starten

```bat
Doppelklick auf START.bat
```

Oder manuell:

```bat
cd codepilot\frontend
npm install          -- einmalig
npm start
```

Das Backend startet automatisch mit und das Fenster öffnet sich.
Standard-Port: `127.0.0.1:8377`.

## Voraussetzungen

- **Python 3.10+** mit `pip install fastapi "uvicorn[standard]" httpx ddgs beautifulsoup4`
- **Node.js 18+** (für Electron/Monaco)
- **Ollama** mit einem Modell, z. B.:
  ```bash
  ollama pull qwythos-v2-mtp-q6k:latest
  ```

## Was der Agent kann

| Fähigkeit | Umsetzung |
|---|---|
| **Standardmodell** | Qwythos 9B v2 MTP Q6; Q4 bleibt als optionale, VRAM-sparsame Variante verfügbar |
| **Reasoning** | Qwythos Mythos Thinking-Stream, getrennt von der sichtbaren Antwort |
| **Reflection** | Nach jedem Durchlauf Selbstkritik, Lücken werden geschlossen |
| **Endkontrolle** | Zweiter, unabhängiger Blick mit `BROKEN`/`VERIFIED`-Urteil |
| **Webresearch** | `web_search` (DuckDuckGo mit Fallback-Kette) + `web_fetch` (HTML→Text) |
| **Dateiarbeit** | `read_file`, `write_file`, `grep`, `create`, `rename`, `delete` – gesandboxt auf den Projektordner |
| **API-Provider** | OpenAI-kompatible API über OpenRouter mit kuratiertem Venice-Uncensored-Free-Modell für Chat; Schlüssel werden im Vault verschlüsselt gespeichert |
| **Fallback** | Bei API-Limits oder Ausfällen versucht Infliction nur kompatible Provider; das chat-only Venice-Modell wird nicht für Werkzeugaufgaben verwendet |
| **Kostenlose Modelle** | Für OpenRouter ist ausschließlich das kuratierte Venice-Uncensored-Free-Chatmodell in der Modellauswahl freigegeben |
| **Skills und Wissensbasis** | 15 Superpowers-Workflows plus Projekt-/globale `.agents/skills`, `.claude/skills` und `.infliction/skills`; SKILL.md, Referenzen und Assets werden bedarfsgerecht geladen, Skriptpfade lassen sich prüfen und bei Bedarf über `shell_tool` ausführen. 25 quellverlinkte Coding-Referenzen plus 15 Windows-/Speicher-/RE-Einträge und 9 Playbooks; Coding-Wissen wird bei Coding-Aufträgen vorab geladen; Webquellen werden verschlüsselt gespeichert und mit lokalen `nomic-embed-text`-Vektoren semantisch projektübergreifend wiedergefunden |
| **Projektanweisungen** | Globale `~/.codex/AGENTS.md`-/`~/.claude/CLAUDE.md`-Regeln sowie projektweite und verschachtelte `AGENTS.md`-/`CLAUDE.md`-Dateien mit Scope und Kontextlimit; zusätzlich `.infliction/memory.md` |
| **REA (read-only)** | Autoritative Policy `rea-readonly-v2`, Evidenz-Hülle, Typ-Scan, Xrefs, Zwei-Proben-Pointer-Ableitung, Workflow, modulrelative Bindung; kein Schreiben, keine Injektion, kein Debugger-Attach im Standard |
| **Defense-Seite** | Read-only Kernel-Modul-Inspektion, HID-Inventarisierung und Telemetrie-Checks via `defensive_research` und `/api/defensive/*` |
| **Lab (opt-in)** | Explizite Session mit Token, `allow_write`/`allow_debug`, Write/Patch/Freeze, Debugger-Attach, 4 Hardware-Breakpoints, Script-DSL, Lua-Ausdrucks-Sandbox, Investigation-Notes; alle Mutationen protokolliert mit SHA-256-Vorher/Nachher und SSE. Kein Bypass, keine Evasion, kein HID-Spoofing. Kein Kernel-Treiber im Standardpfad; im Lab nur mit separatem `allow_kernel`-Opt-in |

## Tastenkürzel

| Taste | Funktion |
|---|---|
| `Strg` + `S` | Datei speichern |
| `Strg` + `P` | Datei suchen (Quick Open) |
| `Strg` + `B` | Sidebar ein/aus |
| `Strg` + `L` | Chat ein/aus |
| `Strg` + `Enter` | Nachricht senden |
| `Esc` | Overlay schließen |

## Einstellungen

Über das Zahnrad in der Activity-Bar:

- **Modell** – Qwythos 9B v2 MTP Q6 als Standard; Q4 kann bei knapper VRAM-Ausstattung manuell gewählt werden. Bildchat ist nur für das lokal als visionfähig erkannte Q6-Modell freigegeben.
- **API-Provider** – OpenRouter Venice Uncensored; unbekannte Modell-IDs werden nicht als uncensored vorgeprüft
- **Fallback** – aktivierte API-Provider werden der Reihe nach und danach ein verfügbares Ollama-Modell verwendet
- **Reasoning** – thinking automatisch/an/aus
- **Thinking-Tiefe** – `sparsam`, `normal` (Standard, denkt bei Aufgaben mit) oder `extended` (größeres Denkbudget und längere Zeit)
- **Reflection & Endkontrolle** – Selbstprüfung an/aus
- **Temperature** – 0 (deterministisch) bis 1.5 (kreativ)
- **Context** – 8k / 16k / 32k

Geplante Agentläufe starten nur bei mindestens 2048 MiB freiem RAM und höchstens 92 % CPU-Auslastung. Die Schwellen lassen sich über `INFLICTION_SCHEDULE_MIN_RAM_MB` und `INFLICTION_SCHEDULE_MAX_CPU_PERCENT` anpassen. Bei höherer Last bleibt der Schedule-Task in der Queue.

## Eigenen Ordner öffnen

Das Backend arbeitet im Env-Variablen `INFLICTION_WORKSPACE`:

```bat
set INFLICTION_WORKSPACE=C:\mein\projekt
cd codepilot\frontend
npm start
```

## API

| Methode | Pfad | Zweck |
|---|---|---|
| GET | `/api/health` | Status |
| GET | `/api/tree` | Projektbaum |
| GET | `/api/file?path=` | Datei lesen |
| POST | `/api/file` | Datei schreiben |
| POST | `/api/create` | Datei/Ordner anlegen |
| POST | `/api/delete` | Löschen |
| POST | `/api/rename` | Umbenennen |
| GET | `/api/grep?pattern=&glob=` | Lokale Suche |
| GET | `/api/models` | Ollama-Modelle |
| GET/POST | `/api/providers` | API-Provider anzeigen und verschlüsselt speichern |
| POST/DELETE | `/api/providers/{id}` | API-Provider verwalten |
| GET | `/api/providers/{id}/models` | Modelle eines gespeicherten Providers abrufen |
| POST | `/api/chat` | Agent (NDJSON-Stream) |
| POST | `/api/search?q=` | Websuche |

### Chat-Stream (NDJSON)

```bash
curl -N -X POST http://127.0.0.1:8377/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"Was steht in der README?","think":true,"thinking_depth":"normal","reflections":true}'
```

Event-Typen: `status`, `thinking`, `content`, `tool_start`, `tool_result`,
`reflection`, `gap`, `review`, `provider_fallback`, `provider_reset`, `note`,
`final`, `done`, `error`.

## Design

**Infliction** – schwarz, lila, Verzweiflung.

- Grundfläche: `#05030a` → `#140d22`
- Akzent: `#7b3ff2` / `#a06bff` / `#c4a2ff`
- Text aschig: `#9a8fb8` / `#d8d0ee`
- Fehler wie verrottet: `#8b1e3f`
- SVG-Rauschen über allem, Vignette an den Rändern, pulsierendes Kreuz als Logo

## Sicherheit

Alle Datei-Operationen laufen durch `Workspace.resolve()` und werden auf den
Projektordner begrenzt – Pfade außerhalb werden abgelehnt. Der Server bindet
ausschließlich an `127.0.0.1`. API-Schlüssel liegen verschlüsselt im Infliction-
Vault; die Schlüssel werden nie an den Renderer zurückgegeben. Free-Tier-Quoten,
Modelle und Verfügbarkeit legt der jeweilige Anbieter fest und sie können sich
ändern.
