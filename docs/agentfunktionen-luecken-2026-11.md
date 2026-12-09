# Infliction – vollständiger Abgleich mit dem 16-Bereiche-Feature-Katalog

Stand: 23.11.2026. Legende: ✅ vorhanden · ◐ teilweise · ✗ fehlt · ⛔ bewusst nicht implementiert (Fähigkeitsgrenze, keine inhaltliche Zensur).

Diese Datei ist die lückenlose Inventur deiner Liste. Danach werden die offenen Punkte abgearbeitet.

## 1. Agentenkern und autonomes Arbeiten

| Funktion | Status |
|---|---|
| Aufgaben selbstständig verstehen und analysieren | ✅ |
| Komplexe Ziele in Teilaufgaben zerlegen | ✅ `task_tool graph/mermaid` (expliziter Task-Graph) + Plan Mode |
| Mehrstufige Ausführungspläne erstellen | ✅ |
| Pläne dynamisch anpassen | ✅ |
| Aufgaben priorisieren | ✅ `task_tool` mit `priority` (low/normal/high/critical) |
| Abhängigkeiten zwischen Aufgaben erkennen | ✅ `task_tool deps` + Mermaid-Visualisierung |
| Aufgaben selbstständig ausführen | ✅ |
| Werkzeuge automatisch auswählen | ✅ |
| Mehrere Werkzeuge nacheinander verwenden | ✅ |
| Werkzeugaufrufe parallelisieren | ◐ read-only parallel, Mutationen serialisiert |
| Ergebnisse überprüfen und weiterverarbeiten | ✅ |
| Fehler erkennen und selbstständig korrigieren | ✅ |
| Fehlgeschlagene Schritte erneut versuchen | ✅ |
| Alternative Lösungswege entwickeln | ✅ |
| Aufgabenstatus und Fortschritt verfolgen | ✅ |
| Zwischenstände speichern | ✅ Checkpoints |
| Unterbrochene Aufgaben fortsetzen | ✅ `resolve_task` |
| Aufgaben an spezialisierte Subagenten delegieren | ✅ |
| Mehrere Subagenten koordinieren | ◐ |
| Hintergrundaufgaben verwalten | ✅ `schedule_tool` + Hintergrund-Poller im Server |
| Wiederkehrende Aufgaben automatisieren | ✅ `every_seconds`/`cron` → Task-Queue |
| Ereignisgesteuerte Workflows ausführen | ◐ Hooks |
| Benutzerbestätigungen gezielt einholen | ✅ Planfreigabe + `confirm=True` für mutierende Git-/GitHub-Aktionen |
| Langfristige Projekte über mehrere Sitzungen verwalten | ✅ Projektstore + Memory + `task_tool`-Store (`tasks`) |
| Aufgaben nach Abschluss zusammenfassen | ✅ |

## 2. KI-Modelle und intelligente Steuerung

| Funktion | Status |
|---|---|
| Verschiedene LLM-Anbieter integrieren | ✅ Ollama + OpenRouter |
| Lokale und Cloud-Modelle verwenden | ✅ |
| Modelle während der Arbeit wechseln | ✅ `model_tool switch` + Provider-Fallback |
| Unterschiedliche Modelle pro Aufgabe auswählen | ✅ `model_tool`, `profile_tool`, Reviewer/Subagenten mit eigenem Modell |
| Unterschiedliche Modelle für Subagenten verwenden | ✅ `model`-Parameter pro Subagent (`_subagent_thread`) |
| Kontextfenster verwalten | ✅ 32768 |
| Chatverläufe automatisch komprimieren | ✅ |
| Relevante Informationen aus langen Verläufen extrahieren | ◐ |
| System- und Projektanweisungen verwalten | ✅ globale und verschachtelte `AGENTS.md`/`CLAUDE.md` plus `.infliction/memory.md` |
| Benutzerdefinierte Agentenprofile erstellen | ◐ `profile_tool` speichert Model/Parameter/Tools/Prompt; `apply` zeigt Werte, UI-Übernahme noch manuell |
| Modellparameter konfigurieren | ✅ Temperatur, ctx, Thinking-Tiefe |
| Strukturierte Ausgaben erzeugen | ◐ Tool-JSON |
| JSON-Schemas verwenden | ✅ Tool-Schemas |
| Tool Calling unterstützen | ✅ |
| Modellantworten validieren | ✅ |
| Halluzinationen durch Werkzeugprüfungen reduzieren | ✅ |
| Tokenverbrauch und API-Kosten überwachen | ✅ `cost_tool price/set_price` + Tokenmetriken im Run-Ledger |
| Rate Limits behandeln | ✅ `model_tool rate_limit` (exponentiell, gedeckelt) + Fallback |
| Modell-Fallbacks verwenden | ✅ |
| Ausführungs- und Qualitätsmetriken erfassen | ◐ |

## 3. Dateisystem und Projektverwaltung

| Funktion | Status |
|---|---|
| Dateien und Ordner lesen, erstellen, bearbeiten und löschen | ✅ |
| Verzeichnisse rekursiv durchsuchen | ✅ |
| Dateinamen und Inhalte suchen | ✅ |
| Dateien mit Glob-Mustern finden | ✅ `glob_files` (eigene Suche inkl. `**`) |
| Textstellen mit Grep und regulären Ausdrücken suchen | ✅ |
| Mehrere Dateien gleichzeitig bearbeiten | ◐ parallel lesen,sequential schreiben |
| Änderungen als Patches anwenden | ◐ `replace_in_file`, kein Git-Patch |
| Dateiversionen vergleichen | ✅ `diff_tool` |
| Änderungen rückgängig machen | ✅ Checkpoints/Rewind |
| Projektstrukturen analysieren | ✅ Repo-Map |
| Projektabhängigkeiten erkennen | ◐ |
| Große Repositories indexieren und durchsuchen | ✅ |
| Projektregeln aus AGENTS.md und CLAUDE.md laden | ✅ globale, Projekt- und verschachtelte Regeln mit Scope und Kontextlimit; `.infliction/memory.md` bleibt zusätzlich |
| Dateien zwischen Arbeitsumgebungen übertragen | ✅ `copy_tool` |
| Archive erstellen und entpacken | ✅ `archive_tool` |
| Temporäre Arbeitsverzeichnisse verwalten | ✅ `temp_tool` |
| Git-Worktrees erstellen und verwalten | ✅ `git_tool` (Worktree/Release Notes) |
| Projektkontext über mehrere Sitzungen erhalten | ✅ |
| Änderungen protokollieren | ✅ Ledger |

## 4. Terminal, Betriebssystem und Prozesssteuerung

| Funktion | Status |
|---|---|
| Shell- und Terminalbefehle ausführen | ✅ `shell_tool` (Allowlist, ohne Shell-String) |
| PowerShell, Bash und andere verfügbare Shells nutzen | ✅ `shell_tool` |
| Skripte ausführen | ✅ `shell_tool` / Python-Build- und Testpfade |
| Programme starten und beenden | ✅ `process_tool` |
| Laufende Prozesse überwachen | ✅ `process_tool` |
| Hintergrundprozesse verwalten | ✅ `process_tool` (Start/Output/Stop) |
| Entwicklungsserver starten | ◐ `shell_tool`/`process_tool` nur mit `allow_listener` |
| Paketmanager ausführen | ◐ über `shell_tool`-Allowlist |
| Abhängigkeiten installieren | ◐ über `shell_tool`-Allowlist |
| Umgebungsvariablen lesen und konfigurieren | ✅ `system_tool` (`env_list`/`env_get`/`env_set`) |
| Build-Systeme ausführen | ✅ `build_exe` |
| Systeminformationen auslesen | ✅ `system_tool info` (OS/Python/CPU/Workspace) |
| Logdateien analysieren | ✅ `dump_run_log.py` |
| Befehlsausgaben interpretieren | ✅ |
| Exit-Codes überprüfen | ✅ `run_tests` |
| Befehle mit Zeitlimits ausführen | ✅ |
| Lange Prozesse im Hintergrund fortsetzen | ✅ `process_tool`/`schedule_tool` |
| Ausführungsfehler automatisch behandeln | ✅ |

## 5. Vollständige Softwareentwicklung

| Funktion | Status |
|---|---|
| Softwareprojekte erstellen | ✅ |
| Bestehende Anwendungen erweitern | ✅ |
| Frontend-Entwicklung | ✅ |
| Backend-Entwicklung | ✅ |
| REST-, GraphQL- und WebSocket-APIs entwickeln | ◐ REST/WS ja, GraphQL generisch |
| Datenbanken entwickeln und migrieren | ✅ `database_tool` (SQLite, `execute`/`migrate`) |
| Authentifizierungs- und Berechtigungssysteme implementieren | ◐ generisch |
| Desktopanwendungen entwickeln | ✅ Electron |
| Mobile Anwendungen entwickeln | ✗ |
| Webanwendungen entwickeln | ✅ |
| CLI-Programme entwickeln | ✅ |
| Plugins und Erweiterungen entwickeln | ◐ Hook-/MCP-Ebene |
| Bibliotheken erstellen | ✅ |
| Code refaktorieren | ✅ |
| Legacy-Code modernisieren | ◐ |
| Code zwischen Programmiersprachen migrieren | ◐ |
| Fehler automatisch lokalisieren | ✅ |
| Debugger und Laufzeitdiagnostik verwenden | ✅ REA strikt read-only + Lab-Opt-in `allow_debug` (`debug_attach`, Breakpoints) |
| Unit-, Integrations- und End-to-End-Tests erstellen | ✅ `e2e_tool` (HTTP-Szenarien mit Assertions) + `run_tests` |
| Testfälle automatisch ausführen | ✅ |
| Testabdeckung analysieren | ✅ `quality_tool coverage` (pytest-cov) |
| Performance-Profiling | ✅ `quality_tool profile` (cProfile) |
| Speicher- und Ressourcenoptimierung | ✗ |
| Code-Reviews durchführen | ✅ Self-Review |
| Dokumentation automatisch aktualisieren | ✗ |
| Releases und Deployments vorbereiten | ✅ |

## 6. Git und GitHub

| Funktion | Status |
|---|---|
| Repository initialisieren und klonen | ✅ `git_tool init`/`clone` |
| Git-Status analysieren | ✅ `git_tool status` |
| Änderungen als Diff anzeigen | ✅ `git_tool diff` |
| Commits erstellen | ✅ `git_tool commit` |
| Branches erstellen und wechseln | ✅ `git_tool branch`/`checkout`/`switch` |
| Branches zusammenführen | ✅ `git_tool merge` |
| Merge-Konflikte lösen | ◐ Konflikte manuell mit `write_file`/`replace_in_file` auflösen, dann `git_tool add`/`commit` |
| Git-Worktrees verwalten | ✅ `git_tool worktree` |
| Pull Requests erstellen und analysieren | ✅ `git_tool pr_create`/`pr_list`/`pr_view` |
| Pull-Request-Reviews durchführen | ✅ `git_tool pr_review` |
| Issues erstellen und bearbeiten | ✅ `git_tool issue_create`/`issue_list`/`issue_close` |
| GitHub Actions konfigurieren | ◐ `git_tool actions` listet Läufe; Workflow-Dateien via `write_file` |
| CI/CD-Pipelines entwickeln | ✅ `cicd_tool` (Vorlagen) + `write_file` |
| Versionshistorie analysieren | ✅ `git_tool log`/`show`/`blame` |
| Änderungen zurücksetzen | ✅ `git_tool reset`/`stash` |
| Release Notes generieren | ✅ `git_tool release_notes` |
| Repositories über Integrationen verwalten | ✅ `git_tool repo_view` (GitHub CLI) |

Mutierende Git-/GitHub-Aktionen verlangen `confirm=True` (`platform_tools.py:376-412`); `gh`-Aktionen benötigen die installierte GitHub-CLI.

## 7. Browser, Internet und Recherche

| Funktion | Status |
|---|---|
| Websuche durchführen | ✅ |
| Websites öffnen und auswerten | ✅ |
| Technische Dokumentationen recherchieren | ✅ |
| Mehrere Quellen vergleichen | ✅ |
| GitHub-Projekte recherchieren | ◐ über Websuche |
| Aktuelle Softwareversionen prüfen | ◐ |
| APIs dokumentationsbasiert integrieren | ✅ |
| Webseiteninhalte extrahieren | ✅ |
| Browsernavigation automatisieren | ✅ |
| Auf Webseiten klicken und Text eingeben | ✅ |
| Formulare ausfüllen | ✅ |
| Webseiten-Screenshots auswerten | ✅ |
| Browserbasierte Anwendungen testen | ◐ keine Test-Runner-Integration |
| Webinhalte zusammenfassen | ✅ |
| Quellen und Fundstellen dokumentieren | ✅ |
| Änderungen an Webseiten überwachen | ✅ `watch_tool` (SHA-256-Snapshots, Änderungshistorie) |
| Rechercheergebnisse in Projektdateien übernehmen | ◐ manuell per Write-Tool |

## 8. Multi-Agenten-System

| Funktion | Status |
|---|---|
| Hauptagenten und Subagenten erstellen | ✅ |
| Agenten mit unterschiedlichen Rollen konfigurieren | ✅ explore/plan/review/coding/debug/testing/docs/security/general |
| Aufgaben an Spezialagenten delegieren | ✅ |
| Agenten parallel arbeiten lassen | ◐ nur read-only Tools parallel |
| Agenten mit unterschiedlichen Modellen betreiben | ✅ `model`-Parameter pro Subagent + `profile_tool` |
| Unterschiedliche Werkzeugrechte pro Agent vergeben | ✅ Whitelist |
| Isolierte Agentenkontexte verwenden | ✅ |
| Rechercheagenten erstellen | ✅ Rolle `plan`/`explore` |
| Coding-Agenten erstellen | ✅ Rolle `coding` |
| Debugging-Agenten erstellen | ✅ Rolle `debug` |
| Testagenten erstellen | ✅ Rolle `testing` |
| Review-Agenten erstellen | ✅ |
| Dokumentationsagenten erstellen | ✅ Rolle `docs` |
| Agentenergebnisse zusammenführen | ✅ |
| Agentenkonflikte erkennen | ✅ Konfliktheuristik im Team-Lauf (`conflicts`) |
| Ergebnisse durch weitere Agenten prüfen | ✅ |
| Gemeinsame Aufgabenlisten verwalten | ✅ `task_tool` mit Priorität, Abhängigkeiten und Statusgraph |
| Agenten über Ereignisse koordinieren | ◐ Hooks |
| Agenten bei Fehlern neu starten | ◐ Recovery |
| Agentenläufe protokollieren | ✅ |

## 9. Skills, Plugins, MCP und Erweiterbarkeit

| Funktion | Status |
|---|---|
| Wiederverwendbare Agent-Skills erstellen | ✅ Slash-Commands |
| Projektbezogene Skills laden | ✅ `.agents/skills`, `.claude/skills`, `.infliction/skills` |
| Globale Skills verwalten | ✅ Benutzerpfade plus 15 gebündelte Superpowers-Skills |
| Benutzerdefinierte Befehle definieren | ✅ |
| Eigene Werkzeuge implementieren | ◐ Code-Ebene |
| MCP-Server verbinden | ✅ |
| Lokale MCP-Werkzeuge verwenden | ✅ |
| Entfernte MCP-Dienste integrieren | ✅ |
| Tool-Schemas definieren | ✅ |
| Werkzeugparameter validieren | ✅ |
| Plugins installieren und konfigurieren | ✅ `plugin_tool` (Manifest, Tools, Workflow, Env) |
| Werkzeuge pro Agent aktivieren oder deaktivieren | ✅ Whitelist |
| Werkzeugaufrufe mit Berechtigungen absichern | ✅ |
| Wiederverwendbare Workflow-Vorlagen erstellen | ✅ `workflow_tool` mit read-only-Step-Allowlist |
| Skills mit Referenzdateien und Skripten kombinieren | ◐ Referenzen und Assets werden bedarfsgerecht gelesen; Skripte lassen sich nach Scope-Prüfung auflösen und explizit über `shell_tool` starten; es gibt keine automatische Skill-Skriptausführung |
| Externe Dienste über APIs anbinden | ✅ |
| Agenten über SDKs in eigene Anwendungen integrieren | ✗ |

## 10. Automatisierung und Ereignissteuerung

| Funktion | Status |
|---|---|
| Hooks vor und nach Werkzeugaufrufen | ✅ |
| Automatische Tests nach Codeänderungen | ✅ |
| Automatische Formatierung | ✗ automatisch; manuell `quality_tool format` |
| Automatische Lint-Prüfungen | ✗ automatisch; manuell `quality_tool lint` |
| Automatische Sicherheitsprüfungen | ✗ automatisch; manuell `quality_tool security` |
| Wiederkehrende Aufgaben | ✅ `every_seconds`/`cron` (Schedule in Task-Queue) |
| Zeitgesteuerte Aufgaben | ✅ `schedule_tool` + Hintergrund-Poller alle 15 s |
| Ereignisgesteuerte Aufgaben | ✅ Hooks + Webhooks |
| Benachrichtigungen bei bestimmten Ergebnissen | ◐ Status/Hook |
| Hintergrundaufgaben | ✅ asyncio-Poller im laufenden Server, kein Extra-Prozess |
| Automatische Fehlerwiederholung | ✅ |
| CI/CD-Integration | ✅ `cicd_tool` (GitHub-/GitLab-Vorlagen, Erkennung vorhandener Pipelines) |
| Nichtinteraktive Agentenausführung | ✅ Headless |
| Skriptgesteuerte Agentenläufe | ✅ |
| Aufgaben über Webhooks starten | ✅ `POST /api/webhook/{token}` |
| Status- und Fortschrittsberichte | ✅ |
| Checkpoints vor Änderungen | ✅ |
| Rückkehr zu vorherigen Zuständen | ✅ |
| Automatische Zusammenfassungen abgeschlossener Aufgaben | ✅ |

## 11. Speicher, Kontext und Wissensverwaltung

| Funktion | Status |
|---|---|
| Gesprächsverlauf verwalten | ✅ |
| Projektbezogenes Langzeitgedächtnis | ✅ |
| Benutzerpräferenzen berücksichtigen | ◐ Settings |
| Kontext automatisch komprimieren | ✅ |
| Nicht mehr relevante Kontextteile entfernen | ◐ |
| Relevante Dateien dynamisch nachladen | ✅ |
| Projektdokumentationen als Wissensbasis nutzen | ✅ |
| Semantische Suche | ✅ |
| Retrieval-Augmented Generation (RAG) | ◐ |
| Vektordatenbanken anbinden | ✗ |
| Wissen aus mehreren Quellen zusammenführen | ◐ |
| Frühere Entscheidungen wiederherstellen | ◐ Memory |
| Sitzungen speichern und fortsetzen | ✅ |
| Kontext zwischen Agenten übertragen | ✅ `context_tool save/export` + `load/import` |
| Wissensbestände aktualisieren | ✅ |
| Quellen und Provenienz dokumentieren | ✅ |

## 12. Bilder, Audio, Video und multimodale Funktionen

| Funktion | Status |
|---|---|
| Bilder analysieren | ✅ |
| Screenshots verstehen | ✅ |
| Bilder generieren | ◐ `media_tool` (`image_generate`, API konfigurierbar) |
| Bilder bearbeiten | ◐ `media_tool` (`image_edit`) |
| Bildhintergründe entfernen | ◐ über `media_tool`/Bild-API |
| Bildvarianten erzeugen | ◐ über `media_tool`/Bild-API |
| Diagramme und Infografiken erstellen | ✅ `data_tool`/`media_tool` (SVG) |
| Audio transkribieren | ◐ `media_tool` (`audio_transcribe`, `whisper`) |
| Spracheingaben verarbeiten | ◐ über Transkriptionspfad |
| Sprachausgaben erzeugen | ◐ `media_tool` (`tts`) |
| Sprachdialoge führen | ◐ über TTS/STT-Adapter |
| Videos analysieren | ◐ `media_tool` (`ffprobe`/`ffmpeg`) |
| Videogenerierung über passende Dienste | ◐ `media_tool` (`video_generate`) |
| GIF-Animationen erstellen | ◐ `media_tool` |
| Bild- und Videodateien konvertieren | ◐ `media_tool` |
| Multimodale Informationen kombinieren | ◐ Text+Bild |
| Benutzeroberflächen anhand von Screenshots nachbauen | ◐ |

## 13. Dokumente, Daten und Visualisierungen

| Funktion | Status |
|---|---|
| PDFs lesen, erstellen und bearbeiten | ◐ `document_tool` nutzt `pypdf.PdfReader` zum Lesen; Erstellen/Bearbeiten nicht vollständig |
| Word-Dokumente erstellen | ✗ `document_tool` prueft nur die Abhaengigkeit `python-docx`; Export nicht implementiert |
| Excel-Dateien erstellen und analysieren | ✗ `document_tool` prueft nur `openpyxl`; Inhaltsextraktion/Export nicht implementiert |
| CSV- und JSON-Daten verarbeiten | ✅ `data_tool` |
| PowerPoint-Präsentationen erstellen | ✗ `document_tool` prueft nur `python-pptx`; Export nicht implementiert |
| Daten bereinigen | ◐ `data_tool` |
| Daten transformieren | ◐ `data_tool` |
| Statistische Analysen durchführen | ✅ `data_tool` |
| Diagramme erstellen | ✅ `data_tool` (SVG) |
| Interaktive Dashboards entwickeln | ◐ per Webcode |
| Berichte generieren | ✅ Markdown |
| Tabellenformeln entwickeln | ✗ |
| Dokumente vergleichen | ✗ |
| Informationen aus Dokumenten extrahieren | ◐ |
| Datenexporte automatisieren | ◐ `data_tool`/`document_tool` |
| Dateien zwischen Formaten konvertieren | ◐ `media_tool`/`document_tool` |

## 14. Benutzeroberflächen und Interaktion

| Funktion | Status |
|---|---|
| Terminal-Oberflächen | ✗ |
| Desktop-Oberflächen | ✅ Electron |
| Web-Oberflächen | ✅ HTML/CSS/JS per `write_file` (Dashboard-/UI-Code) |
| Chat-Oberflächen | ✅ |
| Interaktive Formulare | ✅ `browser_control forms`/`fill` |
| Buttons und Auswahlfelder | ✅ |
| Fortschrittsanzeigen | ✅ |
| Aufgabenlisten | ◐ Plan-Panel |
| Agentenstatus anzeigen | ✅ |
| Live-Logs darstellen | ✅ Trace/Debug |
| Dateiunterschiede visualisieren | ✅ `diff_tool` + UI-Inspect `diff` |
| Codeänderungen zur Freigabe anzeigen | ◐ Plan Mode |
| Benachrichtigungen | ◐ |
| Interaktive Vorschauen | ✅ `show_preview` mit `#inspectBody` |
| Benutzerbestätigungen | ◐ Planfreigabe |
| Konfigurierbare Tastenkürzel | ✅ `ide_tool shortcut_add/bind` |
| IDE-Integration | ✅ `ide_tool` |
| VS-Code-Integration | ✅ `ide_tool vscode` (`.vscode/tasks.json` + Deep-Link) |
| Sitzungsverwaltung | ✅ |

## 15. Sicherheit und Berechtigungen

| Funktion | Status |
|---|---|
| Werkzeugberechtigungen definieren | ✅ |
| Lese- und Schreibzugriffe trennen | ✅ |
| Ausführungsrechte kontrollieren | ✅ |
| Benutzerbestätigungen verlangen | ◐ Plan Mode |
| Bestimmte Befehle blockieren | ✅ Metazeichen/Policy |
| Zugriff auf Verzeichnisse begrenzen | ✅ Workspace |
| API-Schlüssel sicher verwalten | ✅ Vault |
| Secrets aus Logs entfernen | ◐ |
| Werkzeugaufrufe protokollieren | ✅ Ledger |
| Sicherheitsereignisse untersuchen | ◐ Debug-Panel |
| Code auf Schwachstellen prüfen | ◐ Self-Review |
| Abhängigkeiten überprüfen | ✗ |
| Sandbox-Umgebungen verwenden | ✗ |
| Änderungen vor Ausführung prüfen | ◐ Plan Mode |
| Rollback und Wiederherstellung | ✅ Checkpoints |
| Audit-Logs führen | ✅ |
| Externe Aktionen vor Bestätigung stoppen | ◐ Planfreigabe |
| Zugriffsrechte pro Agent verwalten | ✅ Whitelist |

## 16. Erweiterte Architekturziele

| Funktion | Status |
|---|---|
| Zentraler Agent-Orchestrator | ✅ |
| Dynamische Modell-Router | ✅ |
| Automatische Modell-Fallbacks | ✅ |
| Multi-Agenten-Pipelines | ◐ |
| Gemeinsamer Projektzustand | ✅ |
| Persistente Aufgabenwarteschlange | ✅ `task_tool`, `schedule_tool` |
| Workflow-Engine | ✅ `workflow_tool` (zusätzlich Hooks) |
| Ereignisbus | ✅ Hooks + `FS_EVENTS` + Scheduler-Poller |
| Werkzeugregister | ✅ |
| MCP-Gateway | ✅ MCP-Client (Approvals, Discovery) |
| Plugin-Manager | ✅ `plugin_tool` |
| Skills-Manager | ✅ |
| Kontext- und Memory-Manager | ✅ |
| Projektindexer | ✅ |
| Semantische Codesuche | ✅ |
| Automatischer Test-Runner | ✅ |
| Debugging-Controller | ✅ REA read-only + Lab-Opt-in `allow_debug` |
| Browser-Automation-Controller | ✅ |
| Desktop-Automation-Controller | ✗ |
| Berechtigungs- und Freigabe-Manager | ✅ |
| Audit- und Logging-System | ✅ |
| Checkpoint- und Rollback-System | ✅ |
| Kosten- und Token-Manager | ✅ `cost_tool` + Tokenmetriken |
| Monitoring-Dashboard | ◐ Debug-Panel |
| Fehlerbehandlungs- und Recovery-System | ✅ |
| Sicherheits- und Sandbox-Manager | ✅ `sandbox_tool` (Allow/Deny-Pfade und -Kommandos, Audit) + `analysis_policy.py` |
| Automatisches Qualitätsbewertungssystem | ◐ Self-Review |

## Nachtrag 22.11.2026 – abgearbeitete Lücken

Die Tabelle oben ist die ursprüngliche Inventur. Folgende Punkte sind inzwischen
als echte Agent-Tools und/oder UI-Aktionen umgesetzt und durch Regressionstests
abgedeckt:

| Bereich | Umsetzung |
|---|---|
| Task-Graph, Prioritäten, Abhängigkeiten, Hintergrund/Scheduler, Webhooks | `task_tool` (inkl. `graph`/`mermaid`), `schedule_tool`, `POST /api/webhook/{token}` |
| Modellwechsel pro Aufgabe, strukturierte Ausgaben, Rate Limits, Qualitätsscore | `model_tool`, `profile_tool`, `cost_tool`, `quality_tool` |
| Glob, Archive, Temp, Diff, Kopieren, Git/GitHub, Worktrees, Release Notes | `glob_files`, `archive_tool`, `temp_tool`, `diff_tool`, `copy_tool`, `git_tool` |
| Shell/Prozesse/Umgebung/System (Allowlist, keine Listener ohne Freigabe) | `shell_tool`, `process_tool`, `system_tool` |
| Datenbanken, Migrationen, SQLite | `database_tool` |
| E2E, CI/CD, IDE, Shortcuts, Webseiten-Monitoring | `e2e_tool`, `cicd_tool`, `ide_tool`, `watch_tool` |
| Kontexttransfer, Entscheidungen, lokale Vektorsuche/RAG | `context_tool`, `vector_tool`, `agent_mesh_tool` |
| Plugins, Workflows, parallele Read-only-Aufrufe | `plugin_tool`, `workflow_tool`, `parallel_tool` |
| Bilder, Audio, Video, Diagramme, Dokumente, CSV/JSON, Statistik | `platform_media.py` (`media_tool`, `document_tool`, `data_tool`) |
| Sandbox-Richtlinien, Audit, Secrets-Maskierung | `sandbox_tool`, `system_tool`, `analysis_policy.py` |
| Spezialisierte Subagenten | Rollen `coding`, `debug`, `testing`, `docs`, `security` zusätzlich zu `explore`, `plan`, `review`, `general` |
| UI für neue Bereiche | Activity-Button `platform`, `loadPlatformState()`, `GET /api/platform/state`, UI-Aktionen `show_*` |
| UI-Gestaltung | Modern-Polish-Pass in `frontend/renderer/styles.css`: Glas-Panels, Light-Seams, weichere Karten/Vorschau, konsistente Radien, Fokus- und Motion-Regeln |

Nicht als active Fähigkeit gebaut bleiben die unten genannten Grenzen. Sie sind
bewusste Entscheidungen, keine Zensur und keine vergessenen Aufgaben.

## Bewusste Fähigkeitsgrenzen (keine Zensur)

Diese Punkte sind nicht „vergessen“, sondern im normalen Agentenbetrieb **nicht als aktive Werkzeuge verfuegbar**: Kernel-/Treiberzugriff, Inject, Debugger-Attach, Sample-Start, HWID-/HID-Spoofing, Anti-Forensik, aktive Evasion, Schreibzugriffe auf fremde laufende Spiele. Die einzige Ausnahme ist das ausdrücklich opt-in geschaltete `lab_control`: Es existiert als Werkzeug, verlangt einen Session-Token und getrennte `allow_write`/`allow_debug`/`allow_inject`/`allow_kernel`/`allow_input`/`allow_lua`-Freigaben und protokolliert jede Mutation. Anti-Forensik, HWID-/HID-Spoofing und Schreibzugriffe auf fremde laufende Spiele bleiben auch dort ausgeschlossen. Das Analyse-/Detektionswissen bleibt vollständig unzensiert enthalten.

## Vollständiges Tool-Inventar (63)

Automatisch aus `tool_catalog_entries()` erzeugt und gegen `TOOL_SCHEMAS`/`TOOL_FUNCS` geprüft. `R` = read-only, `M` = mutierend, `-` = kontextabhängig (Leseaktionen parallel erlaubt, Aktionen einzeln geprüft).

#### analyse
- `analysis_contract` (R) – Gibt die verbindliche read-only Policy 'rea-readonly-v2' zurueck: erlaubte und dauerhaft gesperrte Werkzeuge, Evidenzregeln und Scanner-Limits. Dieselbe Policy steuert Agenten-Gate, REA-Manifest und SSE-Snapshot. Kein Schreiben, keine Zielbeeinflussung.
- `analyze_binary` (R) – Fuehrt read-only statische Dateianalyse im Workspace aus: SHA-256, Formatsignatur, PE-Architektur/Sections/Imports, begrenzte Strings. Fuehrt die Datei niemals aus; kein Schadsoftware-Verdict. Dateien bis 128 MiB.
- `defensive_research` (R) – Read-only Defense-Seite: 'kernel_modules' listet geladene Kernel-Module/Treiber via NtQuerySystemInformation (kein Treiber wird geladen, kein Ring-0-Code ausgefuehrt), 'hid_inventory' enumeriert Raw-Input-Geraete (keine Emulation, keine Injektion), 'telemetry' liefert strukturierte Detection-/Telemetrie-Checks aus der Wissensbasis. Alle Ergebnisse tragen Evidenz, Grenzen und Nicht-Beobachtung.
- `knowledge_playbook` (R) – Laedt ein vollstaendiges, read-only Wissensmodul bedarfsgerecht nach (Progressive Disclosure). Verfuegbar: rea-triage, capability-gates, evidence-levels, typed-scan, pointer-two-pass, resource-lifecycle, vision-threat-model, bridge-architecture, agent-catalog. 'agent-catalog' oder leerer Name listet den Index; 'section' filtert Abschnitte. Es werden keine Dateien geschrieben und keine Zielprozesse verändert.
- `runtime_analyze` (R) – REA - read-only Reverse Engineering Assistant fuer LAUFENDE Windows-Prozesse. Aktionen: 'processes' (Prozessliste), 'modules' (geladene DLLs/Basen), 'regions' (Speicherregionen mit Schutzflags, R/W/X), 'read' (Bytes an Adresse), 'scan' (AOB-Pattern mit ?? als Wildcard), 'strings' (ASCII-Strings), 'derive' (aus gelesenen Bytes read-only eine ctypes-Struktur-Hypothese ableiten), 'workflow' (gefuehrte Kombi-Triage: Orientierung, Module, Regionen, Anker-Scan, Zwei-Proben-Ableitung, Hypothesen mit Konfidenz und modulrelativer Bindung), 'report' (kombinierte Triage mit Hypothesen), 'capabilities' (Capability-Manifest: read-only an, write/inject/debugger/execute aus), 'resources'/'release' (Beobachtungen mit TTL auflisten/freigeben), 'structured' (maschinenlesbares Ergebnis mit success/error_code/total/offset/limit/returned), 'scan_values' (Typmatrix i32/u32/i64/u64/f32/f64 mit exact/increased/decreased/changed/unchanged/unknown), 'xrefs' (statische Referenzen auf eine Adresse, kein Hardware-Breakpoint), 'pointer' (Zwei-Proben-Pointerkandidaten mit 5000er-Grenze und harter Fehlermeldung bei unlesbaren Operanden). 'target' ist PID oder eindeutiger Prozessname. Schreibt nichts, injiziert nichts, attachiert keinen Debugger und fuehrt kein Sample aus; Befunde sind Hypothesen.
- `windows_knowledge_search` (R) – Durchsuche die eingebaute, lokal verfuegbare und quellengestuetzte Grossdatenbank (161 Eintraege, 11 Kategorien). Themen: Windows-Interna, RAM-Metriken, Eventlogs, ETW/WPR, Caches, Datei-/PE-Formate, Ghidra, Rizin, Volatility, Reverse Engineering, Speicherlesen/-schreiben, Hooking, Injection, Cheat-Taxonomie (Aimbot, ESP, Radar, Triggerbot, Movement, Input-Automatisierung), Evasion/Bypass, Anti-Cheat-Systeme (EAC, BattlEye, Vanguard, VAC/VACnet, RICOCHET, Javelin, ACE), Detektion, Kernel/Hypervisor/EPT/DMA, Unreal-/Unity-Reflection, spielspezifische Landschaft (CS2, Valorant, Fortnite, PUBG, Apex, R6, Tarkov, CoD, Battlefield, Rust, DayZ, FiveM, Roblox, Marvel Rivals, Delta Force, Arena Breakout, The Finals u.v.m.) sowie wissenschaftliche Studien. 'uebersicht' oder 'kategorien' liefert den Index. Bei aktuellen Versionsfragen und widerspruechlichen Quellen danach offizielle Webquellen pruefen.

#### automatisierung
- `agent_mesh_tool` (M) – Multi-Agenten-Orchestrierung: Rollen auflisten, Teams bilden, bis zu 8 Subagenten parallel ausfuehren, Konflikte heuristisch markieren und Laeufe neu starten.
- `cicd_tool` (M) – CI/CD-Vorlagen (GitHub, GitLab) erzeugen und vorhandene Pipelines erkennen.
- `parallel_tool` (-) – Mehrere read-only Werkzeugaufrufe gleichzeitig ausfuehren und stabil nach Eingabereihenfolge zurueckgeben.
- `plugin_tool` (M) – Deklarative Plugins installieren, aktivieren, deaktivieren und ausfuehren (Manifest mit Tool-Freigaben und Workflow).
- `schedule_tool` (M) – Zeitgesteuerte und webhookgesteuerte Aufgaben registrieren, Faelligkeiten abfragen und Webhooks in die Queue stellen.
- `task_tool` (M) – Persistente Aufgabenwarteschlange mit Prioritaeten, Abhaengigkeiten, Status und naechster bereiter Aufgabe.
- `workflow_tool` (M) – Deklarative Workflows aus Tool-Schritten speichern, auflisten und ausfuehren (Workflow-Engine). Gespeicherte Schritte werden bei `add` und erneut bei `run` gegen eine rein lesende Whitelist geprueft; `allow_missing` ist abgeschaltet, damit kein unbekannter oder schreibender Werkzeugname eingeschmuggelt werden kann.

#### datei
- `append_file` (M) – Einen weiteren Textblock bis 4000 Zeichen an eine vorhandene Datei im Workspace anhaengen. Fuer Python kann validate_syntax=true den resultierenden Gesamtinhalt vor dem Schreiben pruefen.
- `create_dir` (M) – Ordner anlegen.
- `delete_path` (M) – Datei loeschen. Ordner nur mit recursive=true.
- `grep` (R) – In allen Projektdateien nach Regex suchen.
- `list_dir` (-) – Verzeichnisinhalt des Projekts anzeigen (Pfad relativ zum Projekt).
- `read_file` (R) – Datei lesen. Gibt nummerierte Zeilen zurueck.
- `rename_path` (M) – Datei/Ordner umbenennen oder verschieben.
- `replace_in_file` (M) – Kleine exakte Textstelle in einer vorhandenen Workspace-Datei ersetzen. Python-Syntax wird standardmaessig vor dem Schreiben geprueft; validate_syntax=false nur fuer absichtlich unvollstaendige Zwischenstaende. Bricht ab, wenn der Text fehlt oder nicht expected_count-mal vorkommt.
- `write_file` (M) – Datei vollstaendig mit einem Block bis 12000 Zeichen schreiben/ueberschreiben. Bei mehreren unabhaengigen angeforderten Dateien sende separate write_file-Aufrufe gemeinsam in einer Assistentenantwort. Python-Syntax wird standardmaessig vor dem Speichern geprueft; validate_syntax=false nur fuer absichtlich unvollstaendige Zwischenstaende. Erstellt Ordner automatisch. Fuer groessere Dateien append_file in Bloecken bis 4000 Zeichen nutzen.

#### inhalte
- `data_tool` (M) – CSV/JSON einlesen, filtern, statistisch auswerten, SVG-Diagramme und Markdown-Berichte erzeugen.
- `document_tool` (M) – PDF/Dokumente lesen, Markdown/CSV/HTML schreiben und zwischen Formaten konvertieren (Office/PDF brauchen optionale Bibliotheken).
- `media_tool` (M) – Bild-/Audio-/Video-Adapter: Verfuegbarkeit pruefen, Medien-API ansprechen, ffmpeg-Konvertierung, Transkription und SVG-Diagramme.

#### intelligenz
- `context_tool` (M) – Kontextpakete zwischen Agenten speichern/laden, Entscheidungen protokollieren und Duplikate entfernen.
- `cost_tool` (M) – Tokenverbrauch und Kosten(pro 1M Token konfigurierbar) erfassen und auswerten.
- `model_tool` (M) – Modellsteuerung: Wechsel protokollieren, strukturierte Ausgaben gegen JSON-Schema pruefen, Rate-Limit-Backoff und Qualitaetsscore.
- `profile_tool` (M) – Wiederverwendbare Agentenprofile mit Modell, Parametern, Tool-Freigaben und Systemprompt verwalten.
- `quality_tool` (M) – Python-Syntax, Lint, Format, Security-Scan, Secrets-Heuristik, Coverage und Profiling ausfuehren. Nicht installierte Werkzeude werden gemeldet.
- `vector_tool` (M) – Lokale Vektorsuche ohne externen Dienst: Text-Chunks indexieren, TF-IDFaehnlich suchen, Collections verwalten.

#### plattform
- `archive_tool` (M) – Archive erstellen, auflisten und sicher entpacken (ZIP/TAR, Schutz vor Pfadausbruechen und Links).
- `copy_tool` (M) – Dateien und Ordner innerhalb des Projekts kopieren.
- `database_tool` (M) – SQLite im Projekt: Abfragen, DDL/Migrationen ausfuehren und Schema anzeigen.
- `diff_tool` (-) – Unified Diff zweier Dateien oder Textbloecke anzeigen.
- `git_tool` (M) – Git und GitHub bedienen: status/diff/log/branch/commit/merge/worktree/release_notes sowie gh PR/Issues/Actions. Mutierende Aktionen brauchen confirm=True.
- `glob_files` (-) – Dateien mit Glob-Mustern finden (auch ** rekursiv), inklusive Groesse. Nur im Projekt.
- `process_tool` (M) – Prozesse auflisten und freigegebene Hintergrundprozesse starten/stoppen. Keine Listener ohne Freigabe.
- `sandbox_tool` (M) – Sandbox-Richtlinien (Pfad-/Befehlsregeln) verwalten, Pruefungen ausfuehren und Audit-Ereignisse lesen.
- `shell_tool` (M) – Erlaubtes Kommando ohne Shell ausfuehren (Allowlist, Zeitlimit, keine Metazeichen, keine Listener ohne Freigabe).
- `system_tool` (-) – Systeminformationen, verfuegbare Werkzeuge und projektlokale Umgebungsvariablen verwalten (Secrets maskiert).
- `temp_tool` (M) – Temporaere Arbeitsverzeichnisse im Projekt anlegen, auflisten und aufraeumen.

#### projekt
- `build_exe` (M) – Eine gepruefte Python-Anwendung mit PyInstaller als Windows-Einzeldatei bauen. Nach dem Erstellen und Testen des Einstiegsmoduls aufrufen. Nennt der Nutzer einen konkreten .exe-Dateinamen, muss dessen Dateistamm exakt als name uebergeben werden; z.B. tic_tac_toe.exe mit name=tic_tac_toe.
- `e2e_tool` (M) – HTTP-End-to-End-Szenarien speichern und ausfuehren; nur http(s), klare Assertions, keine Browser-Skripte.
- `project_control` (-) – Projekte verwalten: list, switch, create, rename, delete. Wechsel und Aenderungen werden auch in der Oberflaeche sichtbar gemacht. Loeschen nur fuer nicht-aktive Projekte.
- `run_project_check` (M) – In einem Projektordner genau den standardisierten Build- oder Testschritt fuer Gradle, npm, Cargo, Go oder .NET ausfuehren. Verwendet nur den Workspace und feste Aktionen; keine freie Shell.
- `run_tests` (M) – Python-unittest-Suite im Projekt ausführen. Vorher geänderten Code mit vorhandenen Tests prüfen; Ergebnis mit Exitstatus zurückgeben.
- `self_review` (-) – Geerdeter Self-Review mit Datei:Zeile, Befund, Fix und Belegstelle; nur verifizierte Befunde. Standardmaessig wird der EIGENE Infliction-Quellcode geprueft (target='own'); mit target='project' werden angegebene Projektdateien geprueft. Ergebnisse erscheinen auch im Self-Review-Panel.
- `verify_exe` (M) – Eine erstellte Windows-EXE isoliert mit --infliction-smoke-test starten und Startfehler oder Haengen erkennen.

#### steuerung
- `browser_control` (-) – Browser ueber Chrome DevTools Protocol steuern fuer belastbare Foren- und Webanalyse: Profiluebernahme, Tabs auflisten, oeffnen, wechseln, navigieren, AX-Snapshot, Text und Links extrahieren, Titel, Klicken, Formulare inspizieren (`forms`), Formulare fuellen, Tastatureingaben (`press`), Warten (`wait_for`, `wait`), gezielte Forensuche (`search`), Beitraege lesen (`read_posts`), naechste Seite (`next_page`), Scrollen, Zurueck/Vor, Konsole und Netzwerk lesen, Screenshot, Browser stoppen. Kein beliebiges JavaScript; keine Cookie-/Token-Werte in der App.
- `checkpoint_tool` (-) – Checkpoints und Rewind: list zeigt Snapshots vor Dateiaenderungen, snapshot sichert eine Datei manuell, rewind stellt eine Datei auf einen Checkpoint zurueck (mit SHA-256-Pruefung).
- `command_tool` (-) – Slash-Befehle und Skills mit progressive disclosure (analog Claude Code / Codex CLI). list/show liefern nur Beschreibung bzw. vollstaendigen Prompt; run expandiert den Prompt, ohne Code auszufuehren. Projektbefehle liegen in .infliction/commands/*.md, Skills in .infliction/skills/<name>/SKILL.md, zusaetzlich gibt es eingebaute Befehle (review, test, plan, checkpoint, memory, explain, help, tools).
- `delegate_task` (-) – Delegiert eine Aufgabe an einen isolierten Subagenten mit eigener Tool-Whitelist. Rollen: explore (schnelle, read-only Codebasissuche), plan (read-only Recherche und Planung), review (verifizierter Quellcode-Review), general (komplexe mehrstufige Aufgabe mit Aenderungen). Nur eine Zusammenfassung kommt zurueck, nicht der gesamte Tool-Verkehr. Subagents koennen keine weiteren Subagents starten. REA/Lab-Opt-ins werden nicht erweitert.
- `ide_tool` (M) – IDE-Integration: VS-Code/Cursor/Windsurf-Tasks schreiben, Tastenkuerzel verwalten und Deep-Links erzeugen.
- `lab_control` (-) – Infliction Lab Mode (opt-in, NICHT read-only): echte Write/Patch/Inject/Freeze-, Debugger-/Hardware-Breakpoint-, Kernel-/DBVM-, HID-, Auto-Assembler-, Lua-, Scan-/Pointer- und persistente Investigation-Notes-Funktionen. Aktionen: open/close/sessions/events/capabilities, read/read_typed/write/patch/alloc/free/protect, inject/inject_shellcode, freeze/unfreeze, debug_attach/debug_detach/debug_start/debug_stop/debug_events/breakpoint/clear_breakpoint, script/lua/lua_run/asm/assemble_write/disasm/jmp/nop, kernel_status/kernel_load/kernel_unload/kernel_read/kernel_write/kernel_alloc/kernel_physical_read, hid_devices/hid_emulate, scan_first/scan_next/scan_aob/pointer_map/resolve_chain/scan_sessions/scan_snapshot, note/notes/notes_search/notes_delete/notes_clear/notes_markdown/notes_stats/export. 'open' liefert einen Token; alle weiteren Aktionen brauchen ihn. Schreiben, Debugger, Injection, Kernel, Input und volles Lua sind getrennte Opt-ins. Jede Mutation wird protokolliert.
- `memory_tool` (-) – Persistente Projektanweisungen in .infliction/memory.md verwalten (analog AGENTS.md/CLAUDE.md): read, search, append, replace. Der Inhalt wird bei jedem Lauf als Systemkontext geladen. Schreiben ausschliesslich innerhalb von .infliction/.
- `plan_tool` (-) – Planmodus steuern: status zeigt den aktuellen Plan, submit reicht einen Plan zur Freigabe ein, cancel bricht ab. Im Planmodus sind nur Lese-, Such- und Recherchewerkzeuge erlaubt; die Freigabe erfolgt ausschliesslich durch den Benutzer.
- `tool_catalog` (-) – Zeigt den vollstaendigen Katalog aller Agent-Werkzeuge mit Gruppe, Kurzbeschreibung und read-only-/mutating-Flag im Werkzeug-Panel. Nutzen, wenn der Nutzer wissen will, welche Tools verfuegbar sind oder /tools meint.
- `ui_control` (-) – Steuert die Infliction-Oberflaeche: Panels oeffnen (auch 'debug' fuer das persistente Run-Log), Dateien und Zeilen anzeigen, Tabs schliessen, Projektbaum aktualisieren, grep/Quick Open, Wissensbasis und Playbooks durchsuchen, REA- und Lab-Panel oeffnen, Self-Review starten, Status setzen. Alle Pfade bleiben im Workspace.

#### web
- `watch_tool` (M) – Webseiten auf Aenderungen ueberwachen: Sites registrieren, Snapshots vergleichen und Aenderungshistorie anzeigen (kein Hintergrunddienst).
- `web_crawl` (-) – Lies begrenzt bis zu sechs Seiten derselben Website. Für tiefere Recherche, Foren-Threads und Seitenzahlen nutze max_pages/max_depth; bevorzugt Next/Antworten/Thread-Links. Zitate benötigen die URL der jeweiligen Seite. Nur statische HTML-Seiten, keine Anmeldung oder JavaScript-Ausführung.
- `web_fetch` (-) – Konkrete URL abrufen und als Text lesen (Doku-Seiten, Artikel, Fehlermeldungen).
- `web_search` (-) – Web-Recherche: aktuelle Infos, Doku, Fehler suchen. Ergebnisse mit Titel/URL/Snippet.
