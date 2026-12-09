# Luna handoff: Reasoning and Reflection

## Auftrag

Arbeite den Implementierungsplan für **Reasoning und Reflection** ab. Das ist der wichtigste Qualitätsbereich von Infliction. Nutze zuerst die Bestandsanalyse und Spezifikation, danach den Schrittplan:

1. `docs/superpowers/specs/reasoning-reflection-workflow.md`
2. `docs/superpowers/plans/2026-11-19-reasoning-reflection-workflow.md`

Ändere nicht das Modellziel: Qwythos Mythos bleibt das lokale Standard-Agentmodell. Keine stillen Qwen- oder Cloud-Fallbacks ergänzen. Reflection bleibt werkzeugfrei; tatsächliche Reparaturen laufen über den Agenten-Toolloop.

## Kurzdiagnose

- Die Oberfläche startet mit `think: false` (`frontend/renderer/app.js:25`) und die API ebenso (`backend/server.py:78`). Damit erhält Coding standardmäßig kein internes Modell-Reasoning.
- `backend/agent.py:4408` reicht `think=self.think and deep` an den Modellaufruf. `deep` wird nach dem ersten Arbeitsdurchgang auf `False` gesetzt. Dadurch verlieren Testreparatur, Artefaktkorrektur und Timeout-Recovery das Reasoning, obwohl es der Nutzer aktiviert hat.
- Der Reflection-Aufruf schaltet Reasoning explizit aus (`backend/agent.py:5606`) und fragt nur ein generisches `DONE` oder `GAP` ab (`backend/agent.py:320`).
- Reflection bekommt zwar den bisherigen Nachrichtenverlauf, aber keinen klaren, priorisierten Belegbericht, der Anforderungen mit aktuellen Dateien, Tool-Ergebnissen, Tests und Builds verknüpft.
- Der Reflection-Zustandsautomat unterscheidet nicht sauber zwischen reparierbarer Aktion und echter Blockade. Nach einem begrenzten Reparaturpass stellt er sonst eine Frage, obwohl noch ausführbare Arbeit offen ist.
- Der optionale Reviewer bekommt nur Aufgabe und einen Ausschnitt der Endantwort (`backend/agent.py:5762`), nicht den Quellcode oder den Test-/Werkzeugtrace.
- Der Live-Qualitätsrunner startet ohne `--think` standardmäßig mit Reasoning aus (`backend/qa/run_diverse_live_eval.py`). Seine bisherigen Läufe sind deshalb kein Nachweis für die Qualität des Reasoning-Workflows.
- In der lokalen Ollama-Modellliste ist kein Modell `Luna` installiert. Dieses Dokument ist der vorbereitete Auftrag für Luna als Implementierer, keine Behauptung einer vorhandenen Luna-Integration.

## Fehlernachweis aus Live-Läufen

- Letzter abgeschlossener TicTacToe-Lauf: **426,33 Sekunden**, Tests blieben fehlerhaft, `tic_tac_toe.exe` fehlte, kein Build/Smoke-Test.
- Der Lauf zeigte ein konkretes Aufgabenverständnisproblem: Draw-Test ließ den letzten Zug aus; ein Test kombinierte Gewinn- und Draw-Zustand; anschließend wiederholte der Agent Tests und No-op-Ersetzungen.
- Ein später gestarteter Lauf hinterließ keinen `results.json`-Bericht. Er ist nicht als erfolgreich oder als vollständiger Test zu werten.
- Vollständige lokale Regression zum jüngsten Quellstand: **387 Backend-Tests und 23 Frontend-Tests bestanden**. Diese Tests belegen einzelne Regeln, nicht die Live-Reasoning- und Reflection-Qualität.

## Bereits geänderte, noch ungepackte Arbeit

Der aktuelle Quellstand enthält zusätzlich begrenzte TicTacToe-/Timeout-Reparaturen in `backend/agent.py` und Regressionen in `backend/tests/test_agent_reflection.py`: zwei begrenzte Timeout-Recoveries, konkretere TicTacToe-Recovery-Hinweise und vier zusätzliche EXE-Werkzeugrunden. Die genannten 387/23 Tests liefen danach erfolgreich. Diese Änderungen wurden **nicht** in eine neue Desktop-EXE gepackt und lösen die Reasoning-/Reflection-Defizite nicht.

## Arbeitsregeln für Luna

- Tests zuerst schreiben und den gezielten Fehlschlag sehen; danach klein implementieren und erneut testen.
- Vorhandene `unittest`-Discovery und `npm test` benutzen, keine parallele Testinfrastruktur erfinden.
- Den Originalauftrag plus letzte fehlgeschlagene Testergebnisse beim Kontextkürzen erhalten.
- Erfolg nur nach konkreten Datei-, Tool-, Test-, Build- und Startbelegen melden.
- Keine separaten Plan-only Modellrunden für Coding-Aufgaben hinzufügen: erstes Werkzeug soll im ersten Coding-Modellaufruf aufgerufen werden.
- Kein verstecktes Reasoning in sichtbare Chatantworten kopieren; UI zeigt nur Status, Dauer und Metriken.
- Am Ende zuerst alle fünf unterschiedlichen Live-Aufgaben mit Reasoning aktiv bewerten. TicTacToe gilt erst mit bestandenen Tests, gebauter EXE und erfolgreichem `verify_exe` als bestanden. Danach vollständige Suites, Backend-Smoke-Test, Desktop-Build und tatsächliche Bedienung prüfen.

## Sofortige Umsetzungsschwerpunkte

### Reihenfolge für Luna

1. **Werkzeugergebnisse und Chatverlauf sichern.** Die bestätigte Lücke beim Abbruch nach `tool_result` und den bestätigten Fehler beim Providerwechsel beheben. Die Abbruchtests über den Chat-Endpunkt ausführen.
2. **Prüfergebnisse an den aktuellen Stand binden.** Die bestätigten Gradle-Fehler beheben. EXE-Build und Starttest nach einer Änderung separat prüfen. Den Live-Grader anhand der Toolnamen auswerten, damit die folgenden Läufe verwertbar sind.
3. **Reflection auf diesen Belegen aufbauen.** Reproduktionen für verlorene Testbelege und falsches `DONE` als Regressionen übernehmen. Danach die Fälle für Reparatur, echte Blockade und Erreichen des Limits abdecken.
4. **Reasoning pro Phase prüfen.** Explizite Einstellungen, Automatik und Reparatur nach Fehlern abdecken. Erst dann die fünf Live-Aufgaben, die Desktop-Bedienung und die Paketprüfung aus dem Schrittplan ausführen.

### Konkrete Regressionen für den Einstieg

- **Reflection verliert Testbelege.** Mit `ProjectStore.fit_context`, einem überfüllten Verlauf und dem Reflection-Prompt als letzter User-Nachricht reproduziert: Ein unmittelbar davor liegendes Testergebnis verschwindet aus dem Modellinput. Teste das mit einem Marker im letzten Testergebnis. Übergib Auftrag und relevante Belege im Review-Aufruf so, dass beides unter Kontextdruck erhalten bleibt.
- **Widersprüchlicher Abschluss wird akzeptiert.** Reproduziert mit `Agent.run`, echtem temporärem Workspace und drei simulierten Modellantworten: `write_file` legt `report.txt` an, das Modell meldet `Report written.`, die Reflection liefert `DONE: tests failed`. Der Agent gibt `reflections=1` und `gaps=0` zurück. Verwende diesen Fall als Regression in `backend/tests/test_agent_reflection.py`. Erwartet sind eine offene Verifikation, kein Bestätigungsstatus und keine Dateiänderung allein aufgrund des ungültigen Urteils. Prüfe separat, dass ein exaktes `DONE` bei erfüllten Anforderungen weiterhin akzeptiert wird.
- **Der EXE-Grader kann einen erfolgreichen Starttest übersehen.** `backend/qa/run_diverse_live_eval.py:196` sucht `verify` im Ausgabetext, während das Werkzeug `EXE-Smoke-Test bestanden` meldet. Behalte den Toolnamen im Ergebnis und prüfe `name == 'verify_exe'` zusammen mit `ok`. Teste, dass ein erfolgreicher Build allein nicht als Startnachweis zählt.

Für den Reasoning-Schalter braucht der Plan drei eindeutige Zustände. Fehlender Wert steht für Automatik, `false` und `true` bleiben explizite Nutzerentscheidungen. Ein Boolean mit festem Standard kann diese Fälle nicht auseinanderhalten.

- **Abbruch direkt nach einem Werkzeugergebnis prüfen.** `_exec_tools` in `backend/agent.py` sendet `tool_result` vor dem Eintrag der Tool-Antwort in `messages`. Schließt der Client den Stream an genau diesem Yield, kann die Datei bereits geändert sein, während der gespeicherte Chat nur den Aufruf enthält. Der `finally`-Pfad in `backend/server.py` speichert den zu diesem Zeitpunkt vorliegenden Verlauf. Ergänze zu den vorhandenen Abbruchtests einen Fall, der nach dem sichtbaren erfolgreichen `write_file`-Ergebnis abbricht, anschließend Datei und gespeichertes Aufruf/Ergebnis-Paar prüft und denselben Chat fortsetzt. Der Test soll tatsächliche Dateieffekte abgleichen. Dieser Befund ist bislang eine Analyse der Yield-Reihenfolge.

1. Adaptive Reasoning-Policy: komplexe Coding-/Refactoring-Aufgaben standardmäßig mit Reasoning, einfache Konversation schnell; Nutzer-Override bleibt eindeutig und UI/API stimmen überein.
2. Reasoning auf Diagnose und Reparatur erhalten, nicht allein auf den ersten Modellaufruf begrenzen.
3. Reflection auf aktuellen, kompakten Quell-/Tool-/Test-/Build-Belegen aufbauen und strukturierte Ausgänge `DONE`, `ACTION`, `BLOCKED` erzwingen.
4. `DONE` gegen fehlende Artefakte, rote/veraltete Tests und fehlgeschlagene Builds blockieren; `ACTION` repariert weiter; nur `BLOCKED` fragt den Nutzer.
5. Reasoning-on Live-Evaluation samt Latenz und Endzustand etablieren, damit Unit-Tests nicht als Gesamtbeweis ausgegeben werden.

## Verifikation nach Umsetzung

### Weitere Befunde aus der Workflow-Prüfung

- **Veralteter Gradle-Erfolg bestätigt.** `_validate_requested_project_check` mit Auftrag `Build the Gradle project.` liefert bei leerem Trace eine offene Prüfung. Mit `PROJECT CHECK PASSED: gradle build` und anschließendem `PROJECT CHECK FAILED: gradle build` liefert sie weiterhin `[]`. Dasselbe gilt, wenn nach dem Erfolg `build.gradle` geändert wird. Ergänze zwei Regressionen. Der jeweils letzte Check pro System und Aktion muss erfolgreich sein und zur aktuellen Dateiversion gehören. Der EXE-Pfad braucht weiterhin den eigenen Ablauf-Test unten.

- **Abbruch bestätigt auf Tool-Ebene.** `_exec_tools` in einem temporären Workspace ausgeführt und direkt nach dem erfolgreichen `tool_result` über `aclose()` geschlossen. `report.txt` enthielt `Draft`, die Nachrichtenliste enthielt kein Tool-Ergebnis. Den beschriebenen API-Test zusätzlich ausführen, um die Speicherung und Fortsetzung im selben Projekt abzudecken.
- **Build und Prüfung können veralten.** Die automatische EXE-Fertigstellung in `backend/agent.py` verwendet eine Liste erfolgreicher Toolnamen und ein gesetztes Verifikationsflag. Prüfe mit einem Szenario, das nach bestandenem Build und Starttest durch Reflection eine Quelldatei korrigiert, ob Infliction erneut baut und die neue EXE startet. Prüfe dasselbe für `run_project_check`, dessen Automatismus frühere erfolgreiche Toolmeldungen anhand der Aktion erkennt. Erfolgsbelege müssen zur letzten relevanten Änderung gehören.
- **Providerwechsel und Abbruch am Chat-Endpunkt bestätigt.** Über `server.chat` mit simuliertem Agenten und Projektspeicher die Ereignisse `content: Old provider. `, `provider_reset`, `content: New provider.` geliefert und danach den Response-Iterator geschlossen. Gespeichert wurde `[Antwort abgebrochen]\nOld provider. New provider.`. Erwartet wird ausschließlich `[Antwort abgebrochen]\nNew provider.`. Den Fall neben `test_cancelled_stream_saves_partial_answer_and_history` abdecken. `provider_reset` muss im Server denselben Antwortpuffer zurücksetzen wie im Renderer.

```powershell
python -m unittest discover -s backend/tests
npm --prefix frontend test
python backend/qa/run_diverse_live_eval.py --think
```

Danach den fünfteiligen Live-Lauf mit aktiviertem Reasoning starten, jeden Workspace und Trace prüfen, Backend-Smoke-Test ausführen und die Desktop-App neu bauen/starten. Keine Abschlussmeldung „fertig“, solange ein Akzeptanzkriterium der Spezifikation offen ist.

## Nachfolgelauf und zusätzliche Befunde (19.11.2026)

Der automatische Modus wurde mit fünf getrennten Projektaufträgen live geprüft. Ergebnis: **1/5 bestanden**; nur der Task-Tracker war vollständig. Bericht: `%TEMP%\infliction-live-quality-20261119-050629\results.json`.

- **Discord-Bot (139 s, nicht bestanden):** Erste Modellantwort kam nach 62,4 s; Ollama meldete davon 60,2 s Modell-Ladezeit. README behauptete `.env`-Unterstützung ohne dotenv-Loader. Zusätzlich wurde eine nicht vorhandene Datei unnötig gelesen.
- **Tic-Tac-Toe-EXE (439 s, nicht bestanden):** Sechs Gewinn-Assertions verwendeten ungültige Zugfolgen; die EXE fehlte. Tkinter wurde in `tic_tac_toe.py` statt im angeforderten `game.py` angelegt. Drei Modellaufrufe liefen je in ein 90-s-Timeout.
- **Website (159 s, nicht bestanden):** Tests erfanden Navigationsziele, wiederholten dieselbe Karten-Presence-Assertion und prüften `localStorage`/Click-Handler nicht ausreichend.
- **Cold World (179 s, nicht bestanden):** Ein oberflächlicher Strukturtest bestand trotz fehlender Java-Implementierung und README. Es lagen zwei `fabric.mod.json` vor; die Builddatei hieß `build.gradle.kts`, obwohl die Aufgabe konkret `build.gradle` verlangte. Gradle war nicht installiert.
- **Task-Tracker (119 s, bestanden):** Alle angeforderten Dateien und Tests waren vorhanden und bestanden.

### Seit diesem Lauf umgesetzt

- Automatische Timeout-Reparaturen wechseln in den Direktmodus; `think=true` als explizite Nutzerauswahl bleibt erhalten. Ursache war, dass `recovery_phase` automatisches Reasoning erneut aktivierte, obwohl die Recovery bereits auf knappes Handeln ausgelegt war.
- Tic-Tac-Toe-GUI muss jetzt in einem ausdrücklich verlangten Python-Einstiegspunkt liegen.
- Website-Tests müssen die exakte Kartenanzahl zählen; Wiederholungen derselben Presence-Assertion reichen nicht. Der QA-Grader prüft die konkrete `count(...)=3`-Assertion ebenfalls.
- Fabric-Mod-Prüfung lehnt doppelte `fabric.mod.json`-Dateien ab und verlangt die kanonische Datei unter `src/main/resources`.
- Website-, Discord- und Fabric-Prompts wurden anhand der Live-Fehler präzisiert. Fabric-Tests sollen JSON, Entrypoint und Mechanik prüfen, nicht bloß Dateiexistenz.

### Offen

Der Fünf-Aufgaben-Lauf wurde **noch nicht** mit diesen letzten Änderungen wiederholt. Der Ollama-Kaltstart (60 s Modellladezeit) ist diagnostiziert, aber noch nicht durch Warmup oder eine andere Laufzeitänderung behoben. Nur **Task-Tracker** ist als Live-Aufgabe bestätigt; weder Reasoning/Reflection insgesamt noch die fünf Workflows sind damit als fertig bestätigt.

Verifikation der letzten Quelländerungen: **404 Backend-Tests und 24 Frontend-Tests bestanden**, `python -m compileall -q backend` erfolgreich. Darin enthalten sind die Timeout-Recovery-Policy, der exakte Projektkarten-Check, die Fabric-Metadaten-Prüfung und der GUI-Einstiegspunkt-Check. Der Reasoning-on-Live-Lauf wurde noch nicht erneut ausgeführt.

## Wiederholung des Fünf-Aufgaben-Laufs nach den Korrekturen (19.11.2026)

Bericht: `%TEMP%\infliction-live-quality-20261119-053438\results.json`. Ergebnis: **0/5 als erfolgreich bestätigt**. Die geänderten Prüfer haben Probleme sichtbar gemacht; sie haben die Modell-Workflows nicht automatisch geheilt.

- Discord: 106,94 s; Tests bestanden, aber Abschluss offen wegen weiterhin falscher `.env`-Dokumentation. Erste Modellantwort nach 39,8 s, davon 37,5 s Modell-Ladezeit.
- Tic-Tac-Toe: 353,27 s; drei Gewinn-Tests weiterhin falsch, Tests wurden im Agent-Lauf nicht erneut ausgeführt, GUI/Startpfad lag nicht korrekt in `game.py`, EXE fehlte.
- Website: 225,75 s; unzureichende Tests führten in eine Syntaxfehler-Reparatur und `action_announcement_without_tool`; kein valider Abschluss.
- Cold World: 144,93 s; einzelne Metadaten/Gradle-/Java-Dateien erstellt, aber `gradle.properties`, README und Tests fehlten; Gradle-Prüfung offen.
- Task-Tracker: 244,28 s; Werkzeuglimit vor erfolgreicher Verifikation. Nach dem Lauf bestanden die zuletzt geschriebenen Tests bei unabhängiger manueller Ausführung (12/12), aber der Agent hatte keinen erfolgreichen letzten `run_tests`-Beleg. Darum zählt der Live-Fall nicht als bestanden.

Die Timeout-Recovery lief in diesem zweiten Lauf nicht in Zeitlimits (außer ein Cold-World-Aufruf); die langen Gesamtdauern entstehen also auch durch mehrere langsame Modell-/Werkzeugrunden und nicht ausschließlich durch Timeout-Reasoning. Das Ollama-Kaltladen bleibt mit 37,5 s im ersten Discord-Aufruf messbar.

## Externe Architekturprüfung und Statusabgleich (19.11.2026)

Der aktuelle Stand wurde mit etablierten Open-Source-Agenten verglichen: [OpenHands](https://github.com/OpenHands/OpenHands), [SWE-agent](https://github.com/SWE-agent/SWE-agent), [Aider](https://github.com/Aider-AI/aider) und LangGraphs dokumentiertem Checkpoint-/Resume-Modell. Das archivierte [LangGraph-Reflection-Beispiel](https://github.com/langchain-ai/langgraph-reflection) wurde nur als kleines Muster betrachtet, nicht als Produktionsreferenz.

Übertragbare Muster:

- **Werkzeug-Interface als Teil des Agenten:** SWE-agent behandelt die Form von Aktionen und Beobachtungen, kompakte Fehlerausgaben und sichtbaren Workspace-Zustand als algorithmische Bestandteile. Infliction sollte daher nicht nur Promptregeln stapeln, sondern Toolaufruf, Ausgabe, Dateiänderungen und nächste Aktion über eine explizite Trace-ID/Run-ID und geordnete Events verknüpfen. Gleiche Tool-Signatur mit gleichem Ergebnis darf nicht unbegrenzt wiederholt werden.
- **Verifikation in der eigentlichen Editierschleife:** Aider verbindet gezielte Dateibearbeitung mit Diff/Repo-Map, Lint und Tests. Für Infliction heißt das: nach Änderungen nur die betroffenen Checks ausführen, aber deren Nachweis an den danach unveränderten Stand binden. Ein erfolgreicher alter Testlauf darf eine spätere Änderung nicht verifizieren.
- **Zustandsübergänge und Unterbrechung:** LangGraphs Checkpointer dokumentiert explizite Checkpoints/Resume und warnt, dass wiederholte Ausführung vor Checkpoints Seiteneffekte wiederholen kann. Inflictions bestehende History-Speicherung ist kein vollständiger Task-Checkpoint. Abbruch/Resume muss daher das Tool-Call/Result-Paar und den bereits erfolgten Dateieffekt konsistent abbilden oder über Idempotenz und erneute Zustandsaufnahme rekonstruieren.
- **Reflection ist ein Router, kein zweiter Schreibagent:** Das kleine LangGraph-Reflection-Beispiel trennt Kritik von Ausführung. Inflictions Read-only-Reflection und anschließender normaler Toolloop folgen diesem Grundsatz bereits; offen bleibt die Zuverlässigkeit der Belege und Übergänge, nicht ein Bedarf an mehr Reflection-Nachrichten.

Statuskorrektur nach Codeprüfung:

- Der aktuelle Code enthält bereits `_reflection_evidence`, strikte Verdict-Auswertung, Tool-Trace-Zählung im QA-Runner, `provider_reset`-Persistenztests, Checks für veraltete Projektprüfungen und Regressionen für automatische `run_tests`-Schritte. Diese Themen dürfen nicht als unimplementiert wieder aufgenommen werden.
- Vollständige Backend-Testsuite am 19.11.2026 erneut ausgeführt: **418 Tests bestanden** (`python -m unittest discover -s backend/tests`, 25,398 s). Das ist lokale Regressionsevidenz, kein Ersatz für den Live-Modelllauf.
- Aktuelle Live-Evidenz bleibt **0/5** für den letzten dokumentierten Reasoning-on-Lauf; die fünf diversen Workflows sind nicht bestätigt. Auch UI-/EXE-Paketprüfung nach den aktuellen Änderungen steht weiterhin aus.
- Der ältere erste offene-Punkte-Abschnitt in diesem Dokument listet mehrere durch spätere Änderungen und Tests bereits abgedeckte Ursachen. Vor Bearbeitung jedes Listeneintrags zuerst aktuelle Tests/Implementierung prüfen; Befunde nachweisbar als erledigt oder weiterhin offen markieren.

Priorisierte nächste Schritte aus dem Vergleich:

1. Einen gezielten Test für identische wiederholte `(tool, arguments, workspace-state)`-Aktionen ergänzen; dann einen begrenzten Loop-Guard implementieren, der bei Wiederholung eine präzise Fehlermeldung an das Modell gibt und alternative Aktion oder echten Blocker verlangt.
2. Bestehende Chat-Abbruchtests um Fortsetzung desselben Chats nach einem erfolgreichen mutierenden Tool erweitern und prüfen, dass Dateiinhalt, Assistant-Tool-Call und Tool-Ergebnis konsistent sind. Beim Fortsetzen darf eine bereits ausgeführte Mutation nicht blind doppelt ausgeführt werden.
3. Erfolgsnachweise versionsgebunden machen: mindestens Workspace-Datei-Fingerprints zum Zeitpunkt von Test/Build/EXE-Start speichern und vor Abschluss mit dem aktuellen Stand vergleichen.
4. Danach den Reasoning-on-Fünf-Aufgaben-Lauf mit Latenz-/Trace-/Ergebnisdaten erneut durchführen. Nur an konkret reproduzierten Defekten iterieren; anschließend vollständige Backend-/Frontend-Suites und Paketprüfung wiederholen.
