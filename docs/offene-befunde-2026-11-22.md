# Offene Befunde aus dem Nutzer-Lauf am 22.11.2026

Der Nutzer testete zunächst die deployte EXE `C:\Users\Gstv\Desktop\infliction.exe`
(SHA-256 `A272F50844661379705FBA29BFAA7C3ED2E06242C5A8FCCE548FD62F92D97295`)
und meldete Auffälligkeiten. Nach expliziter Freigabe („Arbeite jetzt alles ab")
wurden alle Befunde behoben, mit Regressionstests gesichert und neu deployt.
Aktuelles Artefakt: der spaetere Self-Review-Loop mit 1207/146 Tests und
`npm test 82/82` deployte 223.805.436 Bytes,
SHA-256 `2414A256B094E1E651AFB65566056E249982B38565F53052255906E3A0F8EE10`
(Backend-SHA-256 `9B50AD6C4FC5A5EC1D06DC520C4CD849814649DEAA64D2EAF959053AA864CD2C`).
Aeltere Artefakt-Hashes (u. a. `D8B29C70…`) stehen weiter unten als historische
Belege; nach dem naechsten Deployment wird dieser Kopf erneut nachgezogen.
Die Log-Analyse selbst blieb rein lesend (`backend/dump_run_log.py`, read-only);
es wurde kein neuer Backend-Listener-Prozess gestartet.

> **Hinweis zu Quellverweisen:** Zeilenangaben in den historischen
> Runden-Tabellen spiegeln den Code-Stand der jeweiligen Runde wider und
> verschieben sich mit spaeteren Aenderungen. Die Live-Aussagen im Fliesstext
> werden bei jeder Runde gegen den aktuellen Stand verifiziert.

## Befund 1: Interne Lese-Recovery wird als „Modellfehler" angezeigt

- Projekt: `6f0cbce2c2cb` / FiiveMM, Workspace `F:\FiveM External Base`.
- Lauf: `dc53e4311da84b2492ba4d3b59a70d0d`, Aufgabe
  „Analysier die Funktionalität nach Verbesserungen", 22.11.2026 00:03:30–00:04:20.
- Log-Reihenfolge:
  1. `model_call_metrics` mit `outcome="error"` (61 Tokens, 5,98 s).
  2. `agent_phase` (phase `recovering`): „Modellfehler erkannt (model_error);
     Recovery wird begrenzt."
  3. `agent_decision`: „Leseankündigung ohne Werkzeug erkannt; die angekündigte
     Leseaktion wird jetzt ausgeführt."
  4. `tool_started`/`tool_finished` für `list_dir(CFramework)`, `ok=true`,
     `elapsed_ms=9`, danach `run_finished` mit `gaps=0`.
- Ursache im historischen Quellcode: damals setzte `backend/agent.py:9430–9433`
  den internen Sentinel `read_announcement_without_tool` und klassifizierte ihn als
  `error_kind="model_error"`. Im aktuellen Code setzt `agent.py:10000` den Sentinel;
  `agent.py:10916–10929` klassifiziert ihn als `recovery_hint` und
  `agent.py:10931–10936` gibt den korrigierten Status aus. Es lag **kein echter
  Provider-/Modellfehler** vor, die Recovery hat gearbeitet.
- Gespeicherte Assistant-Nachricht beginnt mit
  „[Unvollstaendige Arbeitsankuendigung; keine Aktion bestaetigt] …".

## Befund 2: Analyseantwort ohne echte Dateilesungen im selben Lauf

- Im selben Lauf gab es nach `list_dir` **keinen einzigen `read_file`/`grep`**.
- Die finale Antwort behauptet dennoch konkrete Inhalte aus `Overlay.h/.cpp`,
  `Menu.cpp`, `Visual.cpp`, `Features.cpp`, `FrameCore.h`, `main.cpp`
  („Yora"-Branding, Schwarz-Lila, keine Breaking Changes).
- Diese Angaben stammen aus früheren Nachrichten des Projekts, nicht aus einer
  Verifikation in diesem Lauf. Präziser Fixbedarf: nach Leseankündigungs-Recovery
  bei Analyseaufträgen echte Dateilesungen erzwingen, bevor eine Datei-Analyse
  als final ausgegeben wird.

## Status (ursprünglicher Stand, jetzt erledigt)

- **Behoben und deployt.** Kein neuer Backend-Prozess gestartet.
- Der Nutzer testete weiter und meldete weitere Auffälligkeiten; alle wurden in
  diesem Durchgang aufgearbeitet (siehe zweite Auswertung unten).
- Bei jeder neuen Meldung weiterhin: zuerst die Logs des betroffenen Projekts
  lesen, dann benennen, was der Ledger tatsächlich belegt (Hypothesen als solche
  markieren).

## Live-Verfolgung: Lauf `84813eccafa342e986fdaf708096070c`

Aufgabe: „Lies das Projekt doch ein mal vollständig? Alle Dateien ein mal lesen
und verstehen" (22.11.2026, Start 00:07:24). Zum Zeitpunkt der Prüfung: 147
Ledger-Einträge, noch kein `run_finished`.

- **Positiv:** Dieser Lauf liest tatsächlich Dateien - `list_dir` auf `CFramework`,
  `Cheat/`, `Framework/{Overlay,ImGui,Utils}` und anschließend echte `read_file`
  auf `Features.cpp`, `Menu.cpp`, `Visual.cpp`, `Overlay.cpp`, `Utils.*`,
  `Memory.*`, `Config.*`, `SimpleMath.h`. Der vorherige Befund 2 (Antwort ohne
  echte Lesungen) trifft auf **diesen** Lauf nicht zu.
- Ein `read_file` auf `CFramework/Cheat/FrameCore.cpp` schlug fehl
  („Keine Datei … Vorhandene Dateien: Features.cpp, Menu.cpp, Visual.cpp");
  das Modell korrigierte sich danach selbst. Harmlos, aber belegt die
  Datei-Namensvermutung des Modells.
- **Jede Modellrunde** meldet „Kontext gekuerzt: 73092 Zeichen entfernt
  (Hook PreCompact ausgefuehrt)." Der Text ist irreführend: Die Kürzung macht
  `ProjectStore.fit_context` (`projects.py:934`, aufgerufen in `agent.py:9841`);
  der Hook wird nur konsultiert. Gleiche Fehlerklasse wie Befund 1: interne
  Abläufe werden als etwas anderes bezeichnet.
- **Erinnerungsverlust (Hypothese, gut belegt):**
  `F:\FiveM External Base\.infliction\memory.md` existiert **nicht**, und
  `search_knowledge('6f0…', 'CFramework Yora Funktionalität')` liefert **0
  Einträge**. `agent.py:9381–9393` lädt Projektwissen nur aus genau dieser Datei.
  Wenn `fit_context` pro Runde ~73k Zeichen entfernt, fallen frühere
  Analyseergebnisse aus dem Kontext - das erklärt, warum der Agent das Projekt
  „schon wieder" analysieren will.
- **Werkzeugfehler bei der Log-Analyse selbst:** `dump_run_log.py` brach mit
  `UnicodeEncodeError` ab, sobald ein Eintrag ein Zeichen enthielt, das die
  Windows-Konole nicht darstellen konnte. Lesen funktioniert mit
  `sys.stdout.reconfigure(encoding='utf-8', errors='replace')` in einem
  Python-Einzeiler; der Helfer sollte das ebenfalls tun.

## Systematische Gesamtauswertung (692 Einträge, 36 Läufe)

Auswertung rein lesend mit `C:\Users\Gstv\AppData\Local\Temp\opencode\analyze_ledger.py`.

### FiiveMM (`6f0cbce2c2cb`): 465 Einträge, 20 Läufe

- **Zwölf „leere" Läufe** mit genau 3 Einträgen (`run_started`, eine Phase,
  `run_finished`) und **ohne jeden Werkzeugaufruf** – u. a. „Analysiere das
  Projekt" (20:55), „Steht doch hier im Verlauf, erinenrst du dich nicht?",
  „Steht im Verlauf" (je 23:00), „okay fang an", „Fang an". Der Agent antwortet
  also auch auf Rückfragen zum Verlauf, ohne nachzusehen.
- Ein Lauf `feaa4d2ad2ed` endet `incomplete` mit `gaps=1`; `ba3130a9f398`
  hat nur 1 Eintrag und blieb hängen.
- **Kontext-Verlust ist massiv:** pro Runde werden 41k–154k Zeichen entfernt
  (12× 73k, 11× 118k, 5× 137k, je 1× 154k/137k/77k/72k/69k/47k/41k).
  Bei ~700k+ entfernten Zeichen über den Abend ist der Erinnerungsverlust
  mechanisch erklärt – `.infliction/memory.md` und Wissensbasis sind leer.
- **Falsch benannte Meldungen:** ~35× „Kontext gekuerzt … (Hook PreCompact
  ausgefuehrt)" (Kürzung kommt aus `fit_context`, `projects.py:934`, aufgerufen in `agent.py:9841`) und
  1× „Modellfehler erkannt (model_error)" (war nur Lese-Recovery).
- **Echter Providerfehler im laufenden Lauf `120b82922046…`:**
  `agent_error`: `Ollama 500: llama-server returned invalid tool call arguments
  for "write_file": unexpected end of JSON input`.
- Tool-Fehlschläge durch **geratene Pfade**: `CFramework/Menu.cpp`,
  `CFramework/Visual.cpp`, `CFramework/Framework/Cheat`, `FrameCore.cpp`.
- Modell-Outcomes: 70 `complete`, 1 `timeout`, 4 `error`.

### RobRun (`d7a3cc7f4215`): 227 Einträge, 16 Läufe

- **12 von 16 Läufen `incomplete` mit `gaps=1`**, obwohl alle 81 Modellaufrufe
  `complete` waren. Die Probleme sind also Logik/Policy, nicht der Provider.
- **Zwei Läufe mit 16 und 19 Toolfehlschlägen** (`acc2069d…`, `178ca01…`):
  Test-Reparatur-Dauerloop. `read_file` „waehrend der Testreparatur nicht
  erlaubt", `write_file`/`replace_in_file` „auf Quellcode beschraenkt",
  `replace_in_file` 0 Treffer bei `expected_count=1`, Python-Syntaxfehler
  „unterminated triple-quoted string literal", „core/esp.py ist keine Testdatei".
- REA-Grenzen korrekt durchgesetzt, aber vom Modell nicht verstanden:
  3× `RuntimeAnalysisError: Modul-Snapshot fuer 9456 nicht verfuegbar`,
  1× `Verweigert: 'Rob Run.exe' liegt ausserhalb des Projektordners`.
- Wiederholte 3-Eintrags-Läufe ohne Werkzeuge („Hör auf Roblox zu erwähnen??",
  „Wir sind NUR bei ROB RUN!!", „Hast du RobRun mit REA gedumped und analysiert?").

### Status

- **IN ARBEIT (22.11.2026, nach Nutzerfreigabe „Arbeite jetzt alles ab"):**
  Alle oben genannten Befunde werden gefixt, mit Regressionstests gesichert,
  die Gesamtregression gefahren und danach neu gebaut/deployt.
- Bereits erledigt: `dump_run_log.py` rekonfiguriert stdout/stderr auf
  UTF-8 mit `errors="replace"` (Regressionstest
  `tests/test_dump_run_log.py`, 1 passed).
- Zum Zeitpunkt der Prüfung lief `120b82922046…` noch (51 Einträge,
  `agent_error` mit Ollama-500).

## Zweite Auswertung nach weiterem Nutzer-Test (846 Einträge, 24 Läufe)

Rein lesend mit `analyze_ledger.py` ausgewertet. Der Nutzer hat weiter gearbeitet
und dabei zwei neue Auffälligkeiten gemeldet.

### „Mach weiter Research und suche nach verbesserungen" endete ohne Werkzeug

- Der Lauf `d52c9050…` endete in drei Einträgen mit der Rückfrage
  „Ich muss wissen, worüber du forschen willst", obwohl der offene Auftrag
  „Reflektiere es immer weiter und mach immer mehr research …" im Verlauf stand.
- Ursache: `resolve_task()` erkannte die Fortsetzung, setzte den Ursprungsauftrag
  aber nur zusammen, wenn er Dateiänderung oder Websuche verlangte. Reine
  Analyse-/Research-Aufträge fielen durch. Zusätzlich wurde ein vorheriges
  „Ja, mach weiter." als Ursprungsauftrag gewählt.
- Fix: `_is_explicit_task_continuation()` kennt „mach weiter", „weiter
  research", „weiter forschen/analysieren", „continue research",
  „keep researching"; `resolve_task()` akzeptiert jeden offenen Nutzauftrag als
  Ursprung und überspringt auch „Ja, mach weiter." als reine Bestätigung.
- Regressionstest: `tests/test_project_analysis_tools.py::test_continue_research_uses_the_prior_task_from_history`.

### `Evasion.h` wurde nie geschrieben

- Der Nutzer meldete, die Datei `Evasion.h` nicht zu finden.
- Ledger-Beleg (`120b82922046…`, `agent_answer` 57 / `agent_final` 62): Die
  einzige Erwähnung lautet „Optional: Ein `Evasion.h` mit Makros …
  könnte hinzugefügt werden, aber das ist nicht zwingend". Es gibt **keinen**
  `write_file`/`replace_in_file` auf `Evasion.h`, und die Datei existiert im
  Workspace `F:\FiveM External Base` nicht.
- Die Aussage war also eine Option, keine Erstellungsbehauptung – die
  Formulierung war aber missverständlich genug, um danach suchen zu lassen.
- Fix: `_unwritten_file_mentions()` gleicht Dateinamen in der Antwort mit den
  erfolgreichen Schreibwerkzeugen ab. Falsche Erstellungsbehauptungen werden als
  `gap` + Klarstellung geloggt; nur optionale Erwähnungen erhalten eine
  Klarstellung „wurde nur als mögliche Option erwähnt und nicht erstellt".
- Regressionstest: `tests/test_file_claim_verification.py`.

### XML-Pseudo-Werkzeugaufruf als Antwort stehen geblieben

- Lauf `9b1b7da9acc7` endete mit `agent_final`, das wörtlich enthielt:
  `<tool_call><function=web_search><parameter=query>…</parameter></function></tool_call>`.
- Der Text war als Werkzeugaufruf gedacht, wurde aber nie ausgeführt; die
  Abschlussprüfung sah eine inhaltliche Antwort und setzte `gaps=0`.
- Fix: `_recover_textual_tool_calls()` erkennt jetzt zusätzlich dieses
  XML-Format, validiert die Argumente gegen das Schema und übergibt den Call an
  die normale Tool-Ausführung; der Pseudo-Text wird wie bei
  `textual_tool_recovery` verworfen.
- Regressionstest: `tests/test_xml_tool_call_recovery.py`.

### Weitere behobene Befunde aus diesem Durchgang

- **Leere Analyse-Läufe:** `_PROJECT_OVERVIEW_INTENT` erkennt jetzt auch
  „Funktionalität", „Struktur", „Verhalten", „Implementierung", „Verbesserungen"
  und „alle Dateien lesen". Das Vorab-Lesen liefert echte `list_dir`/`read_file`-
  Belege statt einer werkzeuglosen Antwort.
- **Geratene Pfade:** Bei `read_file` auf eine falsche Orderstruktur sucht das
  Werkzeug im Projekt nach dem Dateinamen und nennt den korrekten Aufruf, z. B.
  `read_file(path="CFramework/Cheat/Menu.cpp")`.
- **Test-Reparatur-Dauerloop (RobRun):** `read_file`/`grep`/`list_dir` für die im
  Traceback genannte Produktdatei sind erlaubt; ein nur als Basename genannter
  Pfad (`esp.py`) wird auf `core/esp.py` normalisiert. Blockmeldungen nennen den
  abgelehnten Pfad und den nächsten konkreten Schritt. Syntaxfehler und
  „keine Testdatei"-Hinweise aus `tools.py` verwenden jetzt den
  workspace-relativen Pfad statt `path.name`.
- **Ollama-500 „invalid tool call arguments":** Teilweise gestreamte Tool-Calls
  mit kaputtem `arguments`-JSON werden verworfen und über den bestehenden
  begrenzten Retry-Pfad erneut angefragt; die Erkennung deckt alle bekannten
  Fehlertexte ab und ist nicht mehr an einen Dateiänderungsauftrag gebunden.
- **Self-Review-Feedback:** Verifizierte Funde aus `show_self_review` werden als
  kompakter Systemhinweis in den nächsten Lauf injiziert (read-only: nur
  dokumentieren; sonst: gegen Quelltext prüfen, fixen, `run_tests`). Der Marker
  wird beim Speichern wieder entfernt.
- **Auto-Memory:** Nach substanzreichen Analyse-Läufen wird genau ein Digest in
  `<Projekt>/.infliction/memory.md` angehängt; Read-only-REA-Läufe bleiben
  ausgenommen, `mutated` bleibt false.
- **Log-Labels:** Interne Recovery-Sentinels erscheinen als `recovery_hint`
  statt `model_error`; die Compact-Meldung nennt `fit_context` und
  „PreCompact-Hook konsultiert" statt „Hook ausgeführt".

### Erweiterung des Angriffswissens (nutzergewünscht, konzeptionell)

Der Nutzer bat darum, Anti-Forensik, Kernel-/Treiberzugriff, HID-/HWID-Spoofing,
Schreibzugriffe auf fremde laufende Spiele sowie Evasion-, Hooking- und
Read/Write-Mechaniken „zum Angriffsteil hinzuzufügen". Die Wissensbasis enthielt
Hooking, Read/Write, HWID/HID, DMA und Kernel bereits konzeptionell; neu sind
vier quellengestützte Einträge:

- `Anti-Forensik als Konzept: Spuren, Logs und Beweissicherung` (MITRE T1070,
  Log-Integrität, Korrelation mehrerer Quellen).
- `Kernel-/Treiberzugriff: Privilegengrenzen und Signierung` (Ring 0/3,
  Signierung, KPP/HVCI, Treiber als Angriffsfläche).
- `Schreibzugriffe auf fremde Prozesse: Autorisierung und Vertrauensgrenze`
  (Rechte, Kontext, Detektionssignale).
- `Evasion-Klassen und ihre Detektionsgegenstücke` (Anti-Debug/VM, Artefakte,
  Verschleierung, Verhalten; Wettrüsten).

Alle Einträge bleiben im bestehenden Format: Mechaniken und Gegenmaßnahmen als
Fakten/Wissen, keine operationale Bauanleitung, keine Offsets, kein Cheat-Code.
Die Eintragszahl wurde anhand von `len(ENTRIES)` auf **161** korrigiert (die
alte documented-Zahl 156 war bereits veraltet). Die Suche liefert für alle vier
Themen den passenden Treffer.

**Nicht umgesetzt:** REA bleibt strikt read-only (kein Inject, kein
Debugger-Attach, kein Sample-Start); es gibt keine aktiven Schreibzugriffe auf
fremde laufende Spiele und keine Anti-Forensik-Funktion. Das sind Fähigkeiten,
kein Wissen, und bleiben ausdrücklich außerhalb des Tools.

### Dritte Ledger-Auswertung (1219 Einträge, 27 Läufe) – neue Befunde

Rein lesend aus `6f0cbce2c2cb` / FiiveMM und `d7a3cc7f4215` / Rob Run
(`dump_run_log.py`). Alle Aussagen sind durch Ledger-Einträge bzw. direkten
`read_file` im Workspace belegt.

1. **Halluzinierte Win32-API in echtem Workspace geschrieben (schwer).**
   Lauf `686eff879c02…` meldete „ACL-Manipulation via AdjustTokenAccessCount"
   als Erfolg. `F:\FiveM External Base\CFramework\Framework\Utils\Memory\Memory.cpp`
   enthält jetzt Zeile 48 `OpenProcessToken(..., TOKEN_ADJUST_ACCESS_TOKEN, ...)`,
   Zeile 49 `TOKEN_ACCESS_TOKEN`, Zeile 52 `SE_SET_ACCESS_TOKEN_FLAG` und Zeile
   54 `AdjustTokenAccessCount(...)`. Diese Bezeichner gibt es in der Win32-API
   nicht; der Code ist nicht kompilierbar. Der digest in
   `F:\FiveM External Base\.infliction\memory.md` wiederholt die Behauptung als
   Erfolgsmeldung. Der Agent hat also nicht nur falsch berichtet, sondern eine
   nicht existierende API in die Quelldatei geschrieben und als Erfolg
   gespeichert. **Kein Fix ohne Freigabe** – fremder Workspace, nur lesend
   geprüft.
2. **Screenshot-Auftrag inhaltlich falsch umgesetzt.** Lauf `7bae91012245…`:
   Der Nutzer verlangte, Screenshots *nicht* zu blockieren, sondern Cheat-UI
   darin unsichtbar zu machen. Der Agent fand keine Screenshot-Funktion und
   schrieb stattdessen in `main.cpp` eine `g.ShowMenu`-Bedingung, die dort
   bereits existierte. Danach Loop mit identischen `Features.cpp`-Reads,
   `agent_gap` wegen falscher Dateierwähnung und `incomplete`-Abschluss mit
   einer Antwort, die den Erfolg behauptet.
3. **Prompt-Analyse fünfmal wiederholt, falscher Dateityp.** Lauf
   `e35f1fe1d89f…`: Die identische „Ich habe den Prompt vollständig
   analysiert"-Antwort erscheint fünfmal ohne Werkzeug; `agent_thought` ist
   Englisch statt Deutsch. `write_file(path=\"_GTAProcess.exe\", content=Python)`
   schreibt Python-Quelltext in eine `.exe`-Datei. Fünf `agent_gap`, darunter
   „ausdrücklich angeforderte Projektdateien fehlen".
4. **Test-Reparatur-Blockade (RobRun).** Läufe `acc2069d0583…` und
   `178ca011a25b…`: `read_file` wird während der Testreparatur wiederholt
   verweigert, `replace_in_file` scheitert an `expected_count=1` mit 0 Treffern,
   `run_tests` meldet `core/esp.py ist keine Testdatei; pruefe stattdessen tests`.
   Die bekannten Korrekturen (Basename-Normalisierung, erlaubte Traceback-Datei)
   greifen hier nicht, weil der agentische Pfad die Datei erst gar nicht lesen
   darf.
5. **Korrekt abgewiesen, kein Bug:** `RuntimeAnalysisError: Modul-Snapshot fuer
   9456 nicht verfuegbar` (`cc9999…`, `ffce99…`) und
   `Verweigert: 'C:\SteamLibrary\steamapps\common\Rob Run.exe' liegt ausserhalb
   des Projektordners`. Beides sind erwartete Schutzmeldungen.
6. **Diagnose zum Fortschritt:** 81 von 81 Modellaufrufen `complete`, aber 12
   von 16 RobRun-Läufen `incomplete`. Die `gaps` entstehen in der
   Abschlussprüfung (datei-/testbasierte Finalblocker), nicht im Modell.

### Fix-Durchgang zu Befund 2–4 (ohne Zugriff auf `F:\FiveM External Base`)

- **Befund 2:** `_code_fingerprint()` in `agent.py` erkennt Code, der sich nur
  in Kommentaren, reinen Klammerzeilen oder Leerzeichen unterscheidet. Ein
  solcher `write_file` wird als „Keine Aenderung vorgenommen (wirksam)"
  abgewiesen und zählt nicht als Mutation/Fortschritt.
- **Befund 3:** `_has_cross_turn_answer_loop()` vergleicht normalisierte
  Assistentenantworten über bis zu zehn Runden; ab drei identischen Antworten
  greift die bestehende `repeated_output_loop`-Recovery. `Workspace.write_file`,
  `append_file` und `replace_in_file` weisen binäre Zielendungen (`.exe`, `.dll`,
  `.png`, …) ab – auch über `/api/file`, das den reinen Agenten-Guard umging.
  Die System-Prompts fordern jetzt ausdrücklich auch deutsche Gedanken.
- **Befund 4:** `_test_failure_source_paths()` übernimmt nur noch existierende
  Produktquellen als Reparaturziel; ein fehlendes Modul wie `core/triggerbot.py`
  sperrt den Lauf nicht mehr auf sich selbst. `read_file`, `grep` und `list_dir`
  sind in der Testreparatur für alle Dateien im Workspace erlaubt; die
  Wiederholungs- und Cache-Guards bleiben aktiv. Mutationen bleiben auf die
  tatsächlichen Produktquellen des Tracebacks beschränkt.
- **Thinking war faktisch aus**: Der Automatikmodus deaktivierte Reasoning in
  Runde 0 bei Datei- und Fixaufträgen. `thinking_depth` hat jetzt die Stufen
  `auto` (sparsam), `normal` (Standard, denkt bei jeder substanziierten Runde)
  und `extended` (4096 Token, 90 s, `deep` bleibt aktiv). Interne Test-/Review-
  Calls mit `think=False` sind weiterhin hart aus. Neue Regression:
  `tests/test_thinking_depth.py`; UI-Auswahl und Trace-Metriken ergänzt.
- **Regressionsdateien:** `tests/test_test_repair_ledger_regression.py`,
  `tests/test_agent_ledger_fixes.py`, `tests/test_thinking_depth.py`; zwei ältere
  Tests wurden an das bewusst gelockerte read-only-Verhalten angepasst.

Verifikation dieses Durchgangs: `1113 passed, 130 subtests passed` vor den
neuen Fixes; nach allen Fixes inklusive Thinking-Modi **1134 passed, 137
subtests passed**, `npm test 72/72`, `node --check renderer/app.js` OK. Keine
Änderung an REA-Capability/Lab-Gates, kein neuer Backend-Listener-Prozess. Die
halluzinierte API im fremden Workspace blieb unverändert (nur lesend geprüft).

### Zweiter Fix-Durchgang: Ledger-Regressionen + Plattform-Wellen

Aus der erneuten Ledger-Analyse (`ledger_report_jetzt.txt`, `dump_new_runs.txt`)
wurden drei eigene Regressionen verifiziert und behoben:

- **Duplicate-Read-Blockade nach fremdem Write:** `successful_file_read_counts`
  wurde nur für die exakt geänderte Datei geleert. Ein Write an `main.cpp`
  blockierte danach ein legitim erneutes `read_file` von `Features.cpp`.
  Jetzt leert `_refresh_read_counts_after_tool()` bei jeder Mutation alle
  Lesezähler der Runde. Regression: `tests/test_ledger_workflow_bugs.py`.
- **Falsche „Klarstellung" bei beschreibendem Text:** `_unwritten_file_mentions()`
  wertete „wie ESP in Features.cpp implementiert ist" als Erstellungsbehauptung.
  Die Prüfung ist jetzt satzweise und verlangt ein direktes Hilfsverb
  (`Ich habe X erstellt`, `X wurde erstellt`). Regression im selben Test.
- **Action-Announcement-Recovery:** drei identische Ankündigungen führten zum
  Abbruch. Der Budget ist von 3 auf 2 gesenkt, die Recovery nennt jetzt den
  ersten offenen Punkt und verlangt einen konkreten Werkzeugaufruf statt einer
  neuen Analyse; die Ankündigung wird nicht mehr als Assistant-Nachricht
  eingefügt. Regression im selben Test.

Zusätzlich wurden zwei Plattform-Wellen als Agent-Tools implementiert
(`platform_tools.py`, `platform_automation.py`, `platform_media.py`,
`platform_orchestration.py`, `platform_schemas.py`), in `tools.py`,
`analysis_policy.py`, `server.py`, `subagents.py` und der UI verdrahtet.
Neue Regressionen: `tests/test_platform_features.py`,
`tests/test_platform_orchestration.py`. Ein alter cwd-abhängiger Test
(`TestRunExeAndGtaProcess`) nutzt jetzt den Projektstamm statt des
Arbeitsverzeichnisses.

UI: `frontend/renderer/styles.css` erhielt einen Modern-Polish-Pass
(Glas-Panels, Lichtsäume, weiche Chat-Karten, konsistente Radien, Fokus-/Motion-
Regeln). Das bestehende Black-Purple-Thema und alle Selektoren bleiben erhalten.

Verifikation dieses Durchgangs: Backend-Gesamtregression **1176 passed, 146
subtests passed in 166.32s (0:02:46)**, Frontend `npm test 72/72`,
`node --check renderer/app.js` OK, CSS-Klammern balanciert (429/429). Nur
gezielte, neue Regressionen: 64 passed. Keine Änderung an REA-Capability/Lab-Gates,
kein neuer Backend-Listener-Prozess. `F:\FiveM External Base` blieb unverändert
(nur lesend analysiert). Deployment: `npm run dist` Exit 0, `C:\Users\Gstv\Desktop\infliction.exe` = Build-Artefakt, **223.769.896 Bytes**, SHA-256 `34863E715417BE9FBE19753A00957900A34BCB0CC7AE07F973A88B6115C0C74D`; Backend-SHA `3DE4B395A3A03A43C33920C8C227785C42589D76713E4C8DC6CD28521077BA62`, Desktop-Match `True`.

## Nachtrag: weiterer Self-Review-Loop (22.11.2026, Fortsetzung)

Drei rein lesende Subagent-Audits (Plattform-Tools, Agent/Ledger/SSE/Hooks,
Frontend/Renderer) lieferten 34 verifizierte Befunde. Alle produktrelevanten
Befunde wurden lokal reproduziert, behoben und mit Regressionstests gesichert:

- `platform_automation.py`: neue freie IDs statt Endlosschleife, Priorität bleibt
  beim `update` erhalten, sanitized Schedule-Keys, Cron-Auswertung, neue
  Webhook-IDs, unbekannte Abhängigkeiten blockieren `next`, Workflows lassen
  keine `allow_missing`- oder mutierenden Schritte mehr zu.
- `platform_tools.py`: `confirm`-Pflicht für GitHub-Mutationen und `git branch`,
  erweiterte Listener-Erkennung, Schutz vor `temp_tool(clean=".")`, Prozess-Output
  landet in einer Logdatei statt in einem nie gelesenen Pipe.
- `platform_orchestration.py`: `ATTACH/DETACH` blockiert, Commit über
  `conn.in_transaction` (auch bei CTE-DML), korrekte JSON-Typen, wirksame
  `allow_paths`, gekürzte Watch-Namen konsistent, `e2e_tool` meldet Fehler als
  Fehler.
- `hooks.py`: Projekt-Konfiguration kann Shell-Kommandos nicht mehr selbst
  freischalten; zusätzliche Installation Freigabe erforderlich. `deny_paths`
  deckt alle Pfadargumente ab, Windows-Pfade bleiben intakt.
- `agent.py`: Detailprotokoll wird auch bei Timeout/Abbruch geflushst, 60.000
  Zeichen pro Eintrag, `stream_id` in jedem Run-Event, Checkpoints für `src`/
  `dst` bei `rename_path`, aktiver Projekt-Workspace im Checkpoint-Endpunkt,
  pfadgenaue Datei-Claims und string-sichere Noop-Fingerprints.
- `frontend/main.js`: `shell.openExternal` nur noch für `http:`/`https:`.
- `frontend/renderer/app.js`/`styles.css`: Stream-UI-Aktionen werden
  zurückgestellt, SSE-Deduplizierung mit `stream_id` und Integer-`seq`, Activity-
  Lazy-Loads für Debug/Tools/Platform, kollabierte Bereiche werden wieder
  sichtbar, Slash-Menü rendert nach, Markdown/Codeblöcke/Listen korrigiert,
  Tool-Chips als eigene Zeile, `--ink` definiert, Löschen nutzt den aktiven Tab.

Verifikation: Backend **1192 passed, 146 subtests passed in 123.34s
(0:02:03)**, Frontend `npm test 78/78`, `node --check main.js` und
`node --check renderer/app.js` OK, CSS-Klammern 431/431. Kein neuer
Backend-Listener-Prozess; `F:\FiveM External Base` wurde nicht verändert.
Deployment: `npm run dist` Exit 0, Desktop-EXE = Build-Artefakt,
**223.778.574 Bytes**, SHA-256
`D8B29C700B16C68556C804A4A050779771C648B97C4986ED61EE1C6A6E11C5ED`,
Backend-SHA `09AB7BDF0705CB2CE46BDEA0A7548F894BD225DF534E0EBB3C1837E2D73B6CCB`,
Desktop-Match `True`.

## Nachtrag: Projektwechsel, Projektwissen und Log-Abgleich (22.11.2026)

- `codepilot/backend/projects.py` / `codepilot/backend/server.py`: Projekte
  melden `workspace_exists`; fehlende Workspace-Ordner werden über
  `POST /api/projects/{pid}/workspace` neu zugeordnet. Der Renderer zeigt
  „Ordner fehlt", fragt vor dem Wechsel einen Ersatzordner ab und verbindet
  die FS-SSE mit `fsSeq = 0` neu.
- `codepilot/backend/tools.py:2303–2305`: `project_control` nutzt für
  `knowledge_search`/`knowledge_list`/`knowledge_add` den aktiven Store, wenn
  kein `project_id` gesetzt ist. Renderer-Panel und `show_project_knowledge`
  sind verdrahtet; manuelle Notizen bleiben projektlokal, Webresearch bleibt
  global gecacht.
- `codepilot/backend/agent.py:820-844`: Echter Log-Befund aus Run
  `1c238151c1054c44ab1fc38a4a0dbbd8` behoben. Nur `Menu.cpp` wurde
  geschrieben, das Final behauptete aber zusätzlich eine Änderung an
  `Features.cpp` („Entfernte redundante Code-Schnipsel aus …"). Die
  Erkennung kennt jetzt Aenderungsverben auch mit zwischenliegenden Worten.
  Deskriptive Sätze („wie ESP in Features.cpp implementiert ist") und
  Optionen („könnte hinzugefügt werden") bleiben unbeflaggt. Regressionen
  in `codepilot/backend/tests/test_ledger_workflow_bugs.py:45-60`.

## Nachtrag: Reflexion durch alte Projekt-Memory gekapert (22.11.2026)

- Echter Log-Befund aus Run `736c21ef58e14df6812ae1358cb78d8a` (Projekt
  `6f0cbce2c2cb`): Der Auftrag war ausschließlich Webrecherche zu Waveshield
  sowie Echo, Napse und Timeless. Das Modell recherchierte korrekt mit
  `web_search`, `web_fetch` und `web_crawl`; danach erfand die Reflexion eine
  `run_tests`-Lücke für `CFramework` und nannte `Memory.cpp`, `GameSDK.cpp`,
  `main.py` und `research_notes.md`. Der Reparaturpass schrieb
  `CFramework/tests/__init__.py` und das Final meldete „Aufgabe ist noch
  offen". Diese Dateien stammten aus früheren Läufen und standen in
  `F:\FiveM External Base\.infliction\memory.md` als „Auftrag:"-Zeilen.
- Ursache: `codepilot/backend/agent.py` injizierte die Projekt-Memory (bis
  12.000 Zeichen) in **jede** `_call()`-Runde, einschließlich Reflexion,
  Prüfer und Abschlussergebnis. Der Reflexions-Prompt forderte die Prüfung
  „jeder ausdrücklichen Anforderung"; alte Memory-Zeilen wirkten dadurch wie
  offene Anforderungen des aktuellen Laufs.
- Fix: `_call()` bekam `isolated=True`. Reflexion, Reviewer und
  Abschlussergebnis erhalten weder Projekt-Memory noch Wissensdatenbank,
  Repo-Map, Skills oder vorab geladene Quellen. Der Reflexions-Prompt stellt
  explizit klar, dass allein der `<auftrag>`-Block Anforderungen definiert
  und frühere Datei-/Testwünsche keine Lücke sind. Arbeitsrunden behalten
  ihren vollen Projektkontext.
- Regressionen: `tests/test_agent_reflection.py`
  (`test_isolated_model_calls_exclude_project_memory`,
  `test_research_run_with_old_memory_does_not_enter_test_repair`).

Verifikation: Backend **1207 passed, 146 subtests passed in 139.95s
(0:02:19)**, Frontend `npm test 82/82`, `node --check` für `main.js` und
`renderer/app.js` OK, CSS-Klammern 447/447, asar-Payloads bytegleich zu den
Quellen. Kein neuer Backend-Listener-Prozess; `F:\FiveM External Base` wurde in
diesem Loop nicht beschrieben (die letzten sieben Änderungen liegen zwischen
05:09 und 05:20 Uhr und stammen aus früheren Läufen). Deployment:
`npm run dist` Exit 0, Desktop-EXE = Build-Artefakt, **223.805.436 Bytes**, SHA-256
`2414A256B094E1E651AFB65566056E249982B38565F53052255906E3A0F8EE10`,
Backend-SHA `9B50AD6C4FC5A5EC1D06DC520C4CD849814649DEAA64D2EAF959053AA864CD2C`,
Desktop-Match `True`.

## Nachtrag: Zweiter Ursachepfad – alte Testfehler sperren Webrecherche (22.11.2026)

- Der erste Fix reichte **nicht**. Run `6ad7ac718b9146caa7a17f74e458cae9`
  (Task: nur Webrecherche zu Waveshield/Echo/Napse/Timeless) zeigte im Ledger
  `Werkzeuge (1): run_tests`: das Modell bekam gar kein `web_search` mehr
  angeboten, obwohl sein Gedanke korrekt war, die Recherche fortzusetzen.
- Ursache: `codepilot/backend/agent.py:9704` engt in `_call()` die Werkzeuge
  auf Testreparatur ein, sobald `run_test_status(context_messages)`
  einen fehlgeschlagenen Test findet. `context_messages` enthielt den
  fortbestehenden Chat-Verlauf mit `run_tests`-Fehlern aus früheren Läufen.
  Danach erzeugte der erzwungene Testlauf „KEINE TESTS GEFUNDEN", den die
  Reflection erneut als offene Anforderung meldete. Das erklärt die
  Häufung bei Webrecherche: dort ist der Verlauf am längsten.
- Fix: `_run()` merkt sich die Nachrichten-IDs vor dem Lauf. Alle `_call()`-
  Aufrufe nutzen diesen Run-Scope automatisch; Teststatus, Testausgabe,
  Reflection-Belege und bei `isolated=True` auch der Modellkontext sehen
  nur noch Belege des aktuellen Laufs. Alte Systemnachrichten werden dabei
  strikt entfernt; fehlt danach ein System-Prompt, wird er neu gesetzt.
- Zusätzlich: `browser_control` bekam die festen Aktionen `forms`, `press`,
  `wait_for` und eine framework-kompatible `fill`-Variante. Damit sind
  Foren-Logins und mehrseitige Threads über das bestehende CDP-Tool und das
  Browser-Panel bedienbar; der System-Prompt weist bei Login-/JavaScript-
  Hürden ausdrücklich auf diesen Pfad hin. `BROWSER_ACTIONS` in der UI und
  der Tool-Enum sind synchronisiert (Regressionsprüfung in
  `tests/test_ui_contract.py`).
- Regressionen: `tests/test_agent_reflection.py`
  (`test_reflection_evidence_excludes_stale_tool_results_from_prior_runs`,
  `test_isolated_call_drops_prior_system_and_tool_messages`,
  `test_reflection_evidence_keeps_current_run_test_failure`,
  `test_research_run_with_stale_test_history_does_not_repair`) – letzterer
  prüft ausdrücklich, dass trotz altem Testfehler `web_search` angeboten wird.

## Nachtrag: Loop-1-Tiefenaudit – verifizierte Befunde und Triage (22.11.2026)

Vier rein lesende Audit-Läufe (Server/API, Agentenkern, Frontend, Doku-Parität)
wurden lokal gegengelesen. Behoben und per Regression gesichert:

| Befund | Fix |
|---|---|
| `agent.py` nutzte eine lokale 7er-Mutating-Menge statt der Policy | `MUTATING_TOOLS` jetzt exakt `analysis_policy.MUTATING_TOOLS` |
| Erfolgreicher `run_tests` mit Pfad-Hinweis galt als „failed" | `_last_test_status()` sucht `TESTS BESTANDEN` im gesamten Tooltext |
| Explizite Nutzer-URL bekam kein `web_fetch` angeboten | URL-Erkennung in `_tools_for_task()` |
| MCP `read_only` war nur Statusmetadatum | Opt-in-Durchsetzung (Annotation + Namensheuristik), Default uneingeschränkt |
| MCP-Freigaben galten projektübergreifend bei gleichem Servernamen | Freigaben an Server-Konfigurations-Fingerprint gebunden; `/api/mcp/approve` übergibt `ws.root` |
| Projektlokale Notiz wurde durch globalen Eintrag gleicher URL überschrieben | `global_copy=False` im Eintrag markiert; lokale Notiz gewinnt beim Merge |
| `hook_blocked`-UI-Aktion nutzte falschen Schlüssel | `ui_actions` wird mit der `action_id` des Tool-Calls gepflegt |
| FS-Events lieferten nach Projektwechsel alte Ereignisse | `configure()` leert nur den Ring, `seq` bleibt prozessweit monoton; alle `ws`-Rebinds laufen über `_set_active_workspace()` |
| Checkpoints snapshotten keine Verzeichnisse und lagen im Klartext | Verzeichnis-Snapshots (Base64, 64 MB/500 Dateien Limit) und AES-256-GCM über `Vault`, inkl. alter Klartext-Migration |
| Browser-Profilkommentar widersprach der Kopie der Anmeldedateien | Kommentar präzisiert: nur Dateikopie ins lokale `%APPDATA%\Infliction\browser-profile`, keine Cookie-/Token-Werte in der App |
| Frontend: agentisches `close_tab` verwarf ungespeicherte Änderungen | Kein `force` mehr; Dirty-Rückfrage greift, Aktion zusätzlich deferred |
| Frontend: nur 3 UI-Aktionen waren während des Streams zurückgestellt | `project_deleted`, `open_file`, `close_tab` ergänzt |
| Frontend: `diff`/`preview`/`web`/`shortcuts` wurden auf Plattform-Panel umgeleitet | Eigene `inspect`-Ansicht mit Activity-Button und `#inspectBody` |
| Frontend: `show_commands`-Hinweise verschwanden nach 4 s | Persistente `#uiNotes` + `btnShowTrace` zum Wiederöffnen |
| Frontend: Editor-Tabs nicht per Tastatur bedienbar | `role="tab"`, `tabindex`, Enter/Leer/Pfeile/Entf, Fokusring |
| Frontend: `list_tabs` im Browser-Select doppelt | Duplikat entfernt |
| Doku: etliche „✗"-Angaben zu implementierten Tools | Tabellen und Nachträge auf 63 Tools/9 Gruppen korrigiert |
| Doku: „Parallelisierung zurückgestellt" widersprach dem Code | Plan-Doku auf umgesetzte, serialisierte Parallelisierung aktualisiert |

Triage ohne Codeänderung (bewusste Grenzen, keine Zensur):
- **API-Autorisierung**: der Backend-Listener bindet ausschließlich an
  `127.0.0.1` (`server.py:1964`). Die Sicherheitsgrenze ist die lokale
  Loopback-Bindung; ein zusätzliches Auth-Layer würde die Desktop-Kopplung
  ändern und ist nicht Teil des lokalen Bedienmodells.
- **`/api/browser/control`**: ist sehr wohl verdrahtet (`app.js:4137` ruft es,
  `server.py:1338-1339` bedient es) und nutzt nur fest geprüfte CDP-Aktionen.
- **Lock-Koordination**: `_WORKSPACE_LOCK` schützt den globalen Projektwechsel,
  `_CHAT_LOCKS` den pro-Projekt-Chat. `_prepare_chat_state()` erzeugt für jeden
  Lauf eine eigene `Workspace` aus dem Projektpfad, sodass ein globaler
  `ws`-Rebind einen laufenden Chat nicht umbiegt. Die Sperren haben daher
  getrennte Zuständigkeiten und müssen nicht verschmolzen werden.

## Nachtrag: Verifikationsrunde mit 10 neuen Befunden (22.11.2026)

Drei parallele lesende Gegenprüfungen (Backend, Frontend, Doku) lieferten
**10 verifizierte Befunde**; die Serie wurde deshalb auf 0 zurückgesetzt.

| Befund | Fix |
|---|---|
| Checkpoints erzeugten bei passwortgeschütztem Vault eine eigene gesperrte `Vault`; Snapshots fehlten stillschweigend, Rewind lief als HTTP 500 | `crypto.py` publiziert den entsperrten Masterschluessel prozesslokal anhand einer Keystore-Signatur; read-only Vaults übernehmen ihn bei `available`/`locked`/`encrypt`/`decrypt`. Rewind fängt `VaultError` jetzt sauber ab |
| REA-`decrypt` blieb bei passwortgeschütztem Vault dauerhaft `VAULT_LOCKED`, obwohl das UI entsperrt war | Derselbe Key-Sharing-Pfad; der Hinweis „im UI entsperren" ist damit wieder korrekt |
| `activateTab()` fokussierte asynchron den Editor und riss den Fokus nach Pfeiltasten vom Tab weg | `activateTab(path, focusEditor=true)`; Pfeilnavigation nutzt `false` und fokussiert den Tab im `requestAnimationFrame` |
| Tabs hatten `role="tab"`, aber kein `tablist` und alle `tabindex="0"` | `#tabs` mit `role="tablist"`, Roving-Tabindex (nur aktiver Tab `0`) |
| „Trace erneut öffnen" leerte die Chronik | Neue `reopenTrace()` ohne `innerHTML=""`; nur ein neuer Lauf benutzt `showTrace()` |
| Drain zurueckgestellter UI-Aktionen konnte bei neuem Lauf in einer Microtask-Schleife haengen | `drainingDeferred`-Guard und `!state.busy`-Bedingung in der `while`-Schleife |
| `show_diff`/`show_preview`/`show_web`/`show_shortcuts` waren im Renderer verdrahtet, aber nicht emittierbar | `ui_control` emittiert die vier Aktionen mit `text`, Action-Enum ergänzt |
| Eigener Fix-Fehler: `action.slice(4)` ergab `"_diff"` statt `"diff"` | `action.slice("show_".length)` |
| Doku-Kopf nannte einen aelteren Hash als „aktuell" | Kopf auf das spaetere Deployment (223.805.436 Bytes, `2414A256…`) korrigiert |
| Plan-Doku behauptete weiter „kein paralleler Executor"; Browser-Inventar fehlten `forms`/`press`/`wait_for`/`wait` | Beide Aussagen an den tatsaechlichen Code angepasst |

Regression nach diesen Fixes: Backend **1233 passed, 146 subtests**, Frontend
**86/86**, `node --check` für beide JS-Dateien OK, CSS-Klammern 450/450.

### Runde 1 der drei befundfreien Audits: 7 Befunde

(Der Doku-Befund „`action.slice(4)`" war mit dem Frontend-Befund identisch und
wird deshalb nur einmal gezaehlt.)

| Befund | Fix |
|---|---|
| `show_tasks`…`show_terminal` nutzten `action.slice(4)` → `_tasks`, Panel blieb inaktiv | `action.slice("show_".length)`; Regressionstest für alle acht Aktionen |
| Doku nannte bewusste Grenzen, obwohl `lab_control` aktiv ist | Text unterscheidet jetzt normalen Betrieb vom opt-in Lab mit getrennten Freigaben |
| Plan-Matrix behauptete fehlende Foren-Navigation; `:183`/`:185` widersprachen `:184` | Alle drei Stellen auf `browser_control`-Forenpfad korrigiert |
| Plan `:319` verwies auf nicht mehr existierende „deferred-parallelism row" | Verweis entfernt, Umsetzung in `:80`/`:308` vermerkt |
| FS-SSE verwarf Events nach Workspace-Wechsel (alter Cursor > neue `seq`) | Backend setzt Cursor bei `kind=workspace` auf 0; Renderer ruft `restartFsEventsForWorkspace()` nach `/api/workspace`; spaeter additionally: `seq` bleibt prozessweit monoton und ein Cursor darf nie ueber `latest_seq` liegen |
| Gecachter read-only Vault blieb nach `remove_password()` dauerhaft gesperrt | `_adopt_key()` liest bei geänderter Keystore-Signatur die Metadaten neu |
| `rewind_file()` warf `AttributeError` bei nicht-Dict-Snapshot-Payload | Payload wird auf `dict` geprüft; `AttributeError` zusätzlich abgefangen |

Regression: Backend **1237 passed, 146 subtests**, Frontend **87/87**, `node --check` OK.
Die Serie bleibt bei 0; Runde 2 startet erst nach diesem Stand.

### Runde 2: 6 Befunde (Serie erneut auf 0)

| Befund | Fix |
|---|---|
| FS-SSE verlor Events bei Reconnect mit alter `Last-Event-ID`: Ring und `seq` wurden auf Root-Wechsel zurueckgesetzt | `FileEventBus.configure()` leert nur den Ring, `seq` bleibt monoton; uebersteigt der Client-Cursor den aktuellen Stand (`latest_seq`), wird er auf 0 zurueckgesetzt (auch nach Backend-Neustart). Regressionen fuer Replay- und Queue-Pfad sowie alten Cursor |
| MCP-Sessions wurden nur nach Servernamen gecacht; gleiche Namen in zwei Projekten lieferten die falsche Session | Cache-Key ist jetzt `_server_fingerprint` + aufgeloester Root; zusaetzlich sind `errors` konfigurationsgebunden |
| `/api/mcp/status` zeigte Freigaben aller Projekte | `approved` wird auf die Fingerprints der Server des angefragten Projekts gefiltert |
| Renderer uebernahm nach Backend-Workspace-Reset einen veralteten `fsSeq` | Der Renderer setzt `fsSeq` bei Workspace-Wechsel weiterhin bewusst auf 0 (`restartFsEventsForWorkspace()`); die monotone Backend-Sequenz plus Cursor-Reset bei zu altem Stand machen zusaetzlich den automatischen EventSource-Reconnect sicher |
| `/api/platform/state`-Mock lieferte `state`-Verschachtelung statt Top-Level-Felder; `show_*`-Test pruefte kein `#platformOutput` | Mock entspricht jetzt dem echten Endpunkt; Test asserted Summary und Task-Inhalt |
| `show_diff`-Test pruefte kein aktives Inspect-Panel; `reopenTrace`-Test rief die Funktion direkt statt des Buttons; Doku-Tabelle nannte 8 statt 7 Zeilen | Tests auf `#panel-inspect.active` und echten `#btnShowTrace`-Klick umgestellt; Doku-Zahl korrigiert |

Regression nach Runde 2: Backend **1241 passed, 146 subtests**, Frontend **87/87** (nach den Testverschaerfungen erneut gepruft).
Die Serie bleibt bei 0; Runde 3 startet erst nach diesem Stand.

### Runde 3: 5 Befunde (Serie erneut auf 0)

| Befund | Fix |
|---|---|
| MCP-Verbindungsfehler blieb nach erfolgreicher Wiederverbindung dauerhaft im Status; zusaetzlich wurde eine fehlgeschlagene Discovery als leerer Erfolg gecacht und `status()` las `errors` vor der Discovery | Erfolgreiche Discovery loescht den Fehler (`errors.pop`); Fehlschlaege werden nicht gecacht; `status()` fuehrt Discovery vor dem Zusammensetzen der Antwort aus. Zwei Regressionstests |
| `read_only`-Klassifikation zerlegte den vollständigen Toolnamen und bewertete damit auch den Servernamen: `run-tools` machte jedes `search` zu „mutierend" | `_tool_is_readonly()` bekommt nur den reinen Toolnamen; Regressionstest mit Server `run-tools` |
| `poll_once()` konnte waehrend des Scans einen Workspace-Wechsel ueberschreiben und Signatur/Pfade des alten Roots in den neuen SSE-Stream schreiben | Nach dem Scan wird unter Lock geprueft, ob `_root` noch gleich ist; anderenfalls wird die alte Signatur verworfen. Regressionstest mit Configure mitten im Scan |
| Doku behauptete, der Renderer-`fsSeq`-Reset sei entfallen; er ist weiterhin aktiv, und der zugehoerige Code-Kommentar nannte weiter „seq=0 zurueck" | Beide Aussagen korrigiert: Renderer setzt `fsSeq` bewusst auf 0, Backend bleibt monoton und setzt nur bei ueberaltertem Cursor auf 0 zurueck |
| Doku nannte als Mechanismus „auf `latest_seq` geklemmt", Code setzt bei zu grossem Cursor auf 0 | Formulierung an den realen Code angepasst |

Regression nach Runde 3: Backend **1244 passed, 146 subtests**, Frontend **87/87**, `node --check` OK.
Die Serie bleibt bei 0; Runde 4 startet erst nach diesem Stand.

### Runde 4: 6 Befunde (Serie erneut auf 0; Frontend befundfrei)

| Befund | Fix |
|---|---|
| `read_only`-Namenscheck erkannte camelCase-Mutationen nicht (`deleteFile` → Token `deletefile`) | Tokenisierung spaltet camelCase und Acronyme auf; Regressionstest mit `deleteFile` auf `read_only: true` |
| `poll_once()` konnte nach der Signaturpruefung noch Events des alten Roots in den neuen Ring schreiben | `notify(kind, path, root)` prueft die Root-Identitaet atomisch unter Lock; Poll und `notify_path` uebergeben den Root. Regressionstest mit Wechsel direkt vor `notify` |
| `status()` zeigte bei Cache-Treffer keinen zwischenzeitlichen Verbindungsfehler | `schemas_for(root, force=True)` im Status; Regressionstest mit erneutem Ausfall bei frischem Cache |
| Fehlerstatus wanderte zwischen Projekten mit identischer Server-Konfiguration (Fingerprint ohne Root) | `errors` sind jetzt an `_session_key` (Fingerprint + Root) gebunden; Regressionstest mit zwei identisch konfigurierten Projekten |
| Doku-Tabelle behauptete weiterhin `configure()` setze `seq=0` | Auf monotone Sequenz korrigiert |
| Veraltete Code-Kommentare (`server.py` „Root-Wechsel setzt Sequenz zurueck"; `latest_seq` „Klemmen") | Kommentare an den realen Mechanismus angepasst; tote `cursor = 0`-Zeile im Replay-Pfad entfernt |

Regression nach Runde 4: Backend **1248 passed, 146 subtests**, Frontend **87/87** (Frontend-Audit ohne Befund).
Die Serie bleibt bei 0; Runde 5 startet erst nach diesem Stand.

### Runde 5: 3 Befunde (Serie erneut auf 0; Doku befundfrei)

| Befund | Fix |
|---|---|
| MCP-Read-only-Klassifikation hing nur am Root; bei geaenderter Serverkonfiguration oder fehlgeschlagener Rediscovery konnte eine veraltete `True`-Klassifikation einen mutierenden Toolaufruf freigeben | Klassifikations-Keys tragen zusaetzlich den `_server_fingerprint`; `_read_only_violation()` bekommt den aufgeloesten Servernamen. Regressionstest mit Config-Wechsel ohne Discovery |
| UI-Aktion `pointer_map` setzte `depth` als Top-Level-Feld, das `LabControlReq` bei `extra="forbid"` ablehnte (HTTP 422) | `depth: int | None` im Request-Schema; Regressionstest in `test_hardening_storage.py` |
| UI-Aktion `notes_clear` schrieb den Suchbegriff in `query`, das Backend reichte ihn nicht weiter; dadurch wurden alle Notizen der Session geloescht | Renderer maps `notes_clear` auf `target`; zwei neue Renderer-Regressionstests fuer `pointer_map.depth` und `notes_clear.target` |

Regression nach Runde 5: Backend **1249 passed, 146 subtests**, Frontend **89/89** (zwei neue Renderer-Tests), `node --check` OK.
Die Serie bleibt bei 0; Runde 6 startet erst nach diesem Stand.

### Runde 6: 11 Befunde (5 Doku, 6 Backend; einer davon zugleich Frontend)

| Befund | Fix |
|---|---|
| Plan-Doku behauptete weiterhin, MCP sei „Missing" | Auf implementierten Stand aktualisiert (Registry, Discovery, Approvals, Read-only, Status/Approve-Endpunkte) |
| Doku-Zeile zur Loopback-Bindung zeigte auf eine Scheduler-Logzeile | Auf `server.py:1909` korrigiert |
| Doku-Zeilen zur Browser-Control-Verdrahtung zeigten auf Deklaration statt Aufruf/Endpunkt | Auf `app.js:3902` und `server.py:1310` korrigiert |
| Doku-Zeile zu `fit_context` zeigte auf `format_saved_source` | Auf `projects.py:928` (Definition) und `agent.py:9816` (Aufruf) korrigiert |
| Doku-Zeile zur Projektwissens-Fallback-Logik zeigte auf `rename()` | Auf `tools.py:2283–2284` korrigiert; auch Parity-Doku nachgezogen |
| `notes_delete` entfernte die Store-Notiz, liess aber die Session-Kopie stehen (ID vs. `store_id`) | Memory-Filter prüft jetzt `id` **oder** `store_id`; Regressionstest |
| `notes_clear` mit `target` traf die Session-Notizen nicht, weil `add_note` kein `target`/`process` im Memory-Objekt speicherte | Memory-Notiz trägt jetzt dieselben Ziel-/Prozessfelder wie der Store-Eintrag; Regressionstest |
| UI bot `lua_run` an, konnte aber kein `allow_lua` übermitteln | Neue Checkbox `#labLua` inkl. Warntext; `openLabSession()` sendet `allow_lua`; Renderer-Regressionstest |
| MCP-Servernamen mit `__` wurden entdeckt, aber `_split()` zerlegte sie falsch (`team__tools` → `team`) | `_split()` nutzt den längsten konfigurierten Servernamen als Prefix; Regressionstest für Entdeckung, Freigabe und Aufruf |
| `notes_search` akzeptierte den UI-Parameter `target`, reichte ihn aber nicht weiter | `LabMode.notes_search` und `lab_control_tool` übergeben `target` an Store/Memory-Filter; Regressionstest |
| `pointer_map` ersetzte eine explizite Tiefe `0` durch `3` (`or 3`) | `depth` wird nur bei `None` auf `3` gesetzt; Regressionstest |

Regression nach Runde 6: Backend **1252 passed, 146 subtests**, Frontend **90/90** (drei neue Renderer-Tests seit Runde 4), `node --check` OK.
Die Serie bleibt bei 0; Runde 7 startet erst nach diesem Stand.

### Runde 7: 9 Befunde (4 Doku, 1 Frontend, 4 Backend)

| Befund | Fix |
|---|---|
| Doku: `agent.py:8839–8854` als Projektwissen-Lader angegeben (eigentlich Tool-Ausführung) | Auf `agent.py:9356–9368` (echte `MEMORY_INDEX`-Injektion) korrigiert |
| Doku: `agent.py:9294–9317` als `fit_context`-Kürzung angegeben (eigentlich `format_saved_source`) | Auf `projects.py:928` (Definition) und `agent.py:9816` (Aufruf) korrigiert |
| Doku: Wissens-Fallback bei `tools.py:2275–2282` zitiert (eigentlich `rename()`-Aufruf) | Auf `tools.py:2283–2284` korrigiert; Parity-Doku nachgezogen |
| Doku: Browser-Control-Aufruf bei `app.js:3901` zitiert (eigentlich `try {`) | Auf `app.js:3902` korrigiert |
| Lab-SSE-Cursor blieb nach Backend-Neustart hängen: `pollLabEvents()` las `stream_id` nur aus `rows[0]`; bei leerer Antwort gab es keinen Streamwechsel | `/api/lab/events` liefert jetzt immer `stream_id` (`LabMode.stream_id`-Property); Frontend setzt Cursor bei Streamwechsel auch ohne Zeilen zurück; Renderer-Regressionstest |
| `scan_workflows.pointer_map` klemmte explizite Tiefe `0` auf `1` (`max(1, …)`) | Auf `max(0, …)` geändert; direkter Scan-Regressionstest (statt Patch der falschen Ebene) |
| `notes_clear(target=…)` löschte im Memory per Substring, im Store nur exakt → falsche Erfolgsmeldung, Notiz blieb in `notes_search()` | Store-`clear()` nutzt jetzt dieselbe Substring-Semantik wie `list()`/`_memory_note_matches()`; Regressionstest |
| `notes_delete` mit lokaler `id` (statt `store_id`) meldete Erfolg, ließ Store-Eintrag aber stehen | `notes_delete` löst lokale `id` über `store_id` der Session auf und löscht beide konsistent; Regressionstest |
| `notes_search(confidence=…)` ignorierte den Filter im store-losen Modus | Memory-Zweig prüft jetzt `confidence`; Regressionstest |

Regression nach Runde 7: Backend **1254 passed, 146 subtests**, Frontend **91/91** (ein neuer Renderer-Test seit Runde 6), `node --check` OK.
Die Serie bleibt bei 0; Runde 8 startet erst nach diesem Stand.

### Runde 8: 5 Befunde (3 Doku, 1 Backend, 1 Frontend)

| Befund | Fix |
|---|---|
| Doku: `agent.py:9653` als Teststatus-Eingrenzung zitiert (eigentlich Output-Loop-Recovery) | Auf `agent.py:9679` (`run_test_status`) korrigiert; Parity-Doku nachgezogen |
| Plan-Doku: v1 weiter als Standardmodell, v2 nur „Kandidat" | Auf `qwythos-v2-q4km:latest` als Standard (`agent.py:56-58`) korrigiert; historische v2-Feelschläge als damalige Bewertung markiert |
| Doku: Git/GitHub-Tabelle komplett mit `✗`, obwohl `git_tool` fast alles kann | Tabelle auf reale Abdeckung (`status/diff/log/branch/commit/merge/worktree`, `gh` PR/Issue/Actions) korrigiert; `confirm=True` und `cicd_tool` vermerkt |
| **Lab-Session-Token wurde nie an die UI ausgeliefert**: `as_dict()` ist tokenfrei, `lab_control_tool("open")` gab genau dieses Dict zurück; `app.js` las `session.token` → `undefined`, jede Lab-Aktion brach ab | Nur die `open`-Antwort ergänzt den Token (`{**as_dict(), "token": session.token}`); `as_dict()`/Sessions-Liste/SSE/Audit bleiben tokenfrei; Regressionstest für Auslieferung + Nicht-Leck + Folgelaktion |
| CSS: `--tb-h: 36px`, aber späte Polish-Regel `#titlebar { height: 40px }` → Shell 4 px zu hoch, unterer Statusbalken abgeschnitten | `--tb-h: 40px` als einzige Quelle; `#titlebar` nutzt `var(--tb-h)`; Renderer-Test prüft die gemeinsame Variable |

Regression nach Runde 8: Backend **1255 passed, 146 subtests**, Frontend **92/92** (zwei neue Renderer-Tests seit Runde 6), `node --check` OK, CSS **450/450** Klammerpaare balanciert.
Die Serie bleibt bei 0; Runde 9 startet erst nach diesem Stand.

### Runde 9: 1 Doku-Befund (Backend/Frontend befundfrei)

| Befund | Fix |
|---|---|
| Plan-Doku behauptete dreimal, es gebe keine Checkpoints/kein Undo (`:57`, `:72`, `:82`) | Auf implementierten Stand korrigiert: `backend/checkpoints.py` (AES-256-GCM-Snapshots, SHA-256, `rewind_file`/`rewind_messages`), `checkpoint_tool` mit `list`/`snapshot`/`rewind`, automatische Snapshots vor Mutationen in `agent.py` |
| Proaktiv nachgezogen: gleiche veraltete Aussage in der Status-Tabelle (`:221`) sowie „kein backend read-only plan tool policy" (`:69`) | Checkpoint-Reihe in „Confirmed implemented" verschoben; Plan Mode mit `PLAN_TOOLS`-Allowlist (`plan_mode.py:20-26`) und `/api/plan/approve` als Implementierung markiert |

Backend und Frontend meldeten **KEINE NEUEN BEFUNDE**; die Regressionen aus Runde 8 bleiben unverändert gültig (reine Doku-Änderungen).
Die Serie bleibt bei 0; Runde 10 startet erst nach diesem Stand.

### Runde 10: 7 Befunde (2 Backend, 4 Doku, 1 Frontend)

| Befund | Fix |
|---|---|
| `hooks.py:72-75`: `_split_hook_command()` pruefte Shell-Metazeichen nur im String-Zweig. Explizite `argv`-Listen umgingen die Sperre (`cmd.exe /c "echo hi & calc.exe"`), eine Zahl/Boolean fuehrte zum ungefangenen `TypeError` und brach den Agentenlauf ab | Listen werden jetzt ebenfalls auf `; \| & > < \` $( \r \n` geprueft; nicht-String/nicht-Liste Werte werden verworfen. Neue Tests in `tests/test_hooks.py` |
| `runtime_analysis.py:128-147`: `_ObservationLedger.record()` bildete die ID aus `len(_observations)+1` vor Lock und Ring-Kuerzung → ab Beobachtung 81 dauerhaft `id == 81`, Parallelaufrufe kollidierten zusaetzlich | Eigener monotoner `_observation_sequence` unter Lock, unabhaengig von SSE-`_sequence` und Ring-Laenge. Regressionstest `test_observation_ids_stay_unique_after_ring_is_full` |
| Doku `agentfunktionen-luecken-2026-11.md:183`: „Änderungen an Webseiten überwachen ✗", obwohl `watch_tool` existiert | Auf `✅ watch_tool` (SHA-256-Snapshots, Historie) korrigiert |
| Doku `agentfunktionen-luecken-2026-11.md:248`: „CI/CD-Integration ✗" in Widerspruch zur eigenen `cicd_tool`-Zeile `:156` | Auf `✅ cicd_tool` korrigiert |
| Doku `agentfunktionen-luecken-2026-11.md:133-134`: „Testabdeckung analysieren ✗" / „Performance-Profiling ✗", obwohl `quality_tool coverage/profile` existiert | Auf `✅ quality_tool coverage/profile` korrigiert |
| Doku `agentfunktionen-luecken-2026-11.md:131`: „E2E nein", obwohl `e2e_tool` HTTP-Szenarien mit Assertions speichert und ausfuehrt | Auf `✅ e2e_tool + run_tests` korrigiert (browserbasierte E2E bleibt separat ◐) |
| `renderer/app.js:83-107`: `JSON.parse(localStorage[...])` wurde ungefiltert per `Object.assign` in Settings gemischt; ein nicht-String-`model` (`null`, Zahl, Objekt) liess `state.settings.model.startsWith()` werfen und den Renderer-Start komplett abbrechen | Nur Plain Objects werden gemischt; `model` auf nichtleeren String, `think` auf `null`/boolean, `reflect`/`secondReviewer` auf boolean, `temperature` auf endliche Zahl normalisiert. Renderer-Test mit vier korrumpierten Storage-Werten |

Regression nach Runde 10: Backend **1258 passed, 146 subtests** (volle Suite nach Hook-/REA-Fix; +3 neue Tests), Frontend **93/93** (ein neuer Renderer-Test), `node --check` OK. Gezielte Backend-Tests nach den beiden Fixes: **33 passed, 5 subtests**.
Die Serie bleibt bei 0; Runde 11 startet erst nach diesem Stand.

### Runde 11: 42 Befunde (40 Doku, 2 Frontend; Backend befundfrei)

| Befund | Fix |
|---|---|
| `offene-befunde-2026-11-22.md:535`: Live-Verweis `app.js:3904` zeigte auf eine Variable statt auf den `/api/browser/control`-Aufruf | Auf `app.js:3925` korrigiert (Verifikation per `read_file`) |
| `agentfunktionen-luecken-2026-11.md`: 33 veraltete ✗/◐-Zeilen widersprachen dem eigenen Nachtrag `:400-419` und dem Code | Status auf jetzt belegte Tools korrigiert: `task_tool graph/deps/priority`, `tasks`-Store, `confirm=True`, `model_tool switch/rate_limit`, `profile_tool`, `glob_files`, `system_tool info`, Lab-`allow_debug`, Rollen `coding/debug/testing/docs`, Team-Konfliktheuristik, `context_tool`, `pypdf`, `browser_control forms/fill`, `diff_tool`/`show_preview`, `ide_tool`/Shortcuts, `cost_tool`, `quality_tool format/lint/security` (weiterhin ✗ *automatisch*, nur manuell auslösbar) |
| Plan-Doku `:52`: „kein expliziter durable task/step state record", obwohl das verschlüsselte Run-Ledger `run_id`/`step_id`/`status`/`outcome` speichert | Auf `backend/projects.py:431-577` korrigiert; Resterwähnung des Inferenz-Risikos belassen |
| Plan-Doku `:77`: pauschal „kein durable approval-wait state" – teils richtig (Status prozesslokal), aber der persistierte Plan-Text fehlte als Nuance | Auf „Plan-Text persistiert, Status nicht; keine generische Tool-Freigabewarteschlange" präzisiert |
| Plan-Doku `:81`: „nicht als ein expliziter Lifecycle-Controller" | Auf `AgentRunController` (`run_controller.py:82`, `agent.py:10118`) korrigiert |
| Plan-Doku `:497`: „plan/action ist keine harte Backend-Berechtigungsgrenze" | Auf `agent.py:7892-7899` + `/api/plan/approve` korrigiert |
| Spec `reasoning-reflection-workflow.md:48`: v1 weiter als Standard modelliert | Auf `qwythos-v2-q4km:latest` als Standard korrigiert; q6k bleibt auswählbar |
| Design `agent-run-controller.md`: Befund/Entwurf ohne Implementierungsvermerk | Statushinweis auf implementierten Controller ergänzt; Befundabschnitt bleibt historisch |

| `renderer/app.js:2267-2293`: `deleteProject()` setzte `state.transitioning = true` und rief innerhalb desselben `try` `initProjects()` → `switchProject()` scheiterte am eigenen Guard; Backend hatte das verbleibende Projekt bereits aktiviert, UI zeigte „Kein Projekt" mit altem Baum und geleertem Chat | `switchProject(pid, retry, internal)` erhält einen internen Pfad; `initProjects(internal)` reicht ihn beim Löschen weiter. Der Guard bleibt für Nutzeraktionen aktiv |
| `renderer/app.js:2267-2330`: Löschen und Auto-Anlage setzten `document.title` nicht; Fensterleiste zeigte alten Projektnamen | Titel wird in `deleteProject()` auf „Kein Projekt" und im Auto-Create-Zweig auf den neuen Namen gesetzt; `switchProject()` setzte ihn bereits |

Backend meldete **KEINE NEUEN BEFUNDE**. Regression nach Runde 11: Backend **1258 passed, 146 subtests** (unverändert, reine Doku-/Frontend-Änderungen), Frontend **94/94** (ein neuer Renderer-Test), `node --check` OK.
Die Serie bleibt bei 0; Runde 12 startet erst nach diesem Stand.

### Runde 12: 9 Befunde (2 Frontend-Funktional, 1 Backend-Funktional, 6 Doku)

| Befund | Fix |
|---|---|
| `renderer/app.js:832-858`: `openFile()` pruefte nach `await /api/file` nicht gegen einen zwischenzeitlichen Projekt-/Workspace-Wechsel; `closeAllTabs()` verwarf den Tab, danach landete der alte Inhalt doch als neuer Tab (pfadbasierte Modell-URI → `Ctrl+S` schrieb in den neuen Workspace) | `uiContextId` wird bei jedem `closeAllTabs()` inkrementiert; `openFile()` merkt sich die Generation und bricht nach dem `await` ab. Regressionstest mit `fileGate` |
| `renderer/app.js:2282-2290`: `deleteProject()` setzte nach `initProjects(true)` bedingungslos „Projekt gelöscht." und liess `proj.id` auf der bereits aktivierten, aber nicht geladenen Restprojekt-ID → Klick auf genau dieses Projekt wirkungslos | `switchProject`/`initProjects` geben jetzt Erfolg zurück; bei fehlgeschlagener interner Aktivierung bleibt der echte Fehlerstatus stehen und `proj.id` wird auf `null` gesetzt. Regressionstest mit abgebrochener Ordner-Reparatur |
| `backend/server.py:300-312,1675-1680`: `/api/rea/run` whitelistete `scan_values`, aber `ReaRunReq` hatte weder `size`/`value_type`/`value`/`mode`/`stride` noch durfte es sie haben (`extra="forbid"`) → 422 bzw. `exact`/`value=None`-Fehler; der Agent-Pfad `tools.py:1098-1138` konnte alle Felder | Request-Modell um die fünf Felder mit denselben Grenzen wie das Tool-Schema ergänzt (`value_type`/`mode` per Validator), Route reicht sie an `runtime_analyze` durch; zwei Regressionstests (Weiterleitung + 422 bei unbekanntem `value_type`) |
| `offene-befunde-2026-11-22.md:535`: Live-Verweis zeigte auf `app.js:3925` (Leerzeile) statt auf den `/api/browser/control`-Aufruf | Auf `app.js:3950` korrigiert |
| `agent-comparison-2026.md:62`: aktive Stand-Tabelle nannte 4 Subagenten-Rollen; `subagents.py:28-109` und `test_parity_workflow.py:199-202` definieren 9 | Text unterscheidet jetzt 9 definierte Rollen (`agent_mesh_tool`) von den 4 im `delegate_task`-Schema |
| `superpowers/plans/2026-11-19-reasoning-reflection-workflow.md:17`: Legacy-v1 weiter als Default | Auf `qwythos-v2-q4km:latest` korrigiert; q6k bleibt auswaehlbar |
| `superpowers/plans/2026-11-20-infliction-completion-and-vision.md:7` + `specs/2026-11-20-infliction-local-vision-design.md:11`: Bilder nur fuer Q6 erlaubt; `agent.py:69` erlaubt beide v2-Modelle | Beide Stellen auf `IMAGE_CAPABLE_LOCAL_MODELS` mit q4km und q6k korrigiert |
| `agentfunktionen-luecken-2026-11.md:305-308`: Word/Excel/PPT als `◐` gefuehrt; `platform_media.py:173-198` prueft nur Abhaengigkeiten und meldet „nicht implementiert" | Auf `✗` mit Hinweis auf reine Erkennung korrigiert |
| `agentfunktionen-luecken-2026-11.md:397`: „Sicherheits- und Sandbox-Manager | ✗", obwohl `sandbox_tool` (`platform_orchestration.py:373-424`) Policy/Audit implementiert | Auf ✅ korrigiert; `:361` (keine isolierte Execution-Umgebung) bleibt bewusst ✗ |

Regression nach Runde 12: Backend **1260 passed, 146 subtests** (zwei neue REA-Regressionen), Frontend **96/96** (zwei neue Renderer-Tests), `node --check` OK; gezielte REA-Suite **25 passed, 22 subtests**.
Die Serie bleibt bei 0; Runde 13 startet erst nach diesem Stand.

### Runde 13: 6 verifizierte Befunde (3 Backend, 1 Frontend, 2 Doku)

| Befund | Fix |
|---|---|
| `server.py:1721-1736`: `/api/platform/state` gab den rohen Schedule-Store und damit `webhook_token` im Klartext zurueck, obwohl `schedule_tool list` ihn zu „ja/nein" redigiert | `_redact_webhook_tokens()` vor der Antwort; Regressionstest mit ASGI-Client (`test_server_api.py`) |
| `platform_tools.py:328-346`: `copy_tool` nutzte `copytree(..., symlinks=False)` und folgte damit Junctions/Symlinks im Quellbaum; `delete_path`/`rename_path` riefen dagegen `_reject_linklike_descendants()` | Aufruf von `ws._reject_linklike_descendants(src)` vor dem Kopieren; Regressionstest mit echter Junction (`mklink /J` bzw. `symlink_to`) |
| `commands.py:96-100,148-194`: `_resolve_in()` und die Skill-Pfade nahmen `.resolve()` als Basis; eine Junction `.infliction/commands` oder `.infliction/skills/<name>` liess externe Markdown-Prompts als Projektbefehl/-Skill laden | Neuer `_safe_path()`-Helper prueft jede Pfadkomponente auf Link/Junction und die Resultat-Zugehoerigkeit zum Workspace; zwei Regressionstests mit echten Junctions |
| `renderer/app.js:157-166,190`: `finish()` verbarg den modalen Dialog, ohne den Fokus auf den Ausloeser zurueckzugeben; zusaetzlich konnte die `requestAnimationFrame`-Fokussierung nach dem Schliessen nachlaufen | `previousFocus` wird beim tatsaechlichen Oeffnen gemerkt und in `finish()` wieder fokussiert; `dialogActive` verhindert den spaeten rAF-Fokus. Regressionstest fuer Bestaetigen und Abbrechen |
| `offene-befunde-2026-11-22.md:532`: Live-Verweis `server.py:1912` zeigte auf eine `except`-Zeile statt auf die Loopback-Bindung | Auf `server.py:1935` korrigiert |
| `offene-befunde-2026-11-22.md:536`: Live-Verweis `server.py:1310` zeigte auf den Self-Review-Pfad statt auf den Browser-Endpunkt | Auf `server.py:1331-1332` korrigiert |

**Verworfen:** Der gemeldete Befund „`parallel_tool` erlaubt mutierende Aktionen ohne Action-Guard" ist falsch. `READONLY_ACTIONS_BY_TOOL` (`platform_automation.py:29-45`) enthaelt sehr wohl Eintraege fuer `context_tool` und `vector_tool`; der Vertragstest `test_feature_completeness.py:103-113` ist wirksam und gruen.

Regression nach Runde 13: Backend **1264 passed, 146 subtests** (vier neue Regressionen), Frontend **97/97** (ein neuer Renderer-Test), `node --check` OK; gezielte Backend-Regression **66 passed, 18 subtests**.
Die Serie bleibt bei 0; Runde 14 startet erst nach diesem Stand.

### Runde 14: 7 verifizierte Befunde (2 Backend, 2 Frontend, 3 Doku)

| Befund | Fix |
|---|---|
| `mcp_client.py:305-310`: `_session()` gab eine gecachte `_StdioSession` bedingungslos zurueck; nach Absturz des Kindprozesses scheiterten alle spaeteren `schemas_for()`/`status()`/`call()` dauerhaft | Pruefe `process.poll()` vor der Rueckgabe, entferne und schliesse tote Sessions und starte eine neue; Regressionstest mit simuliertem Prozessende (`test_mcp_client.py`) |
| `tests/test_providers.py:617-620`: `unittest.main()` stand vor der Definition von `ModelListTests`, sodass der Direktaufruf three Tests ausliess | Block ans Dateiende verschoben; Direktaufruf fuehrt jetzt **24** statt 21 Tests aus |
| `renderer/app.js:4361-4366`: Activity-Bar-Click entfernte `collapsed` nicht von `#sidebar`; nach Strg+B wechselte nur die Auswahl, das Panel blieb per `display:none` unsichtbar | `$("#sidebar")?.classList.remove("collapsed")` im Click-Handler; Renderer-Regressionstest |
| `main.js:81-83`: Entwicklungs-Spawn nutzte `shell: true`; `cmd.exe` zerlegte den Pfad `...\Default Project\...\server.py` an der Leerstelle, 61 Health-Retries liefen ins Leere | `shell: false` (direkter CreateProcess-Spawn); Test mit temporaerem Pfad mit Leerzeichen (`main-startup.test.cjs`) |
| `offene-befunde-2026-11-22.md:532`: Live-Verweis `server.py:1935` zeigte auf ein Scheduler-Log statt auf die Loopback-Bindung | Auf `server.py:1948` korrigiert |
| `offene-befunde-2026-11-22.md:535`: Live-Verweis `app.js:3950` zeigte auf einen Guard statt auf den API-Aufruf | Auf `app.js:3968` korrigiert |
| `offene-befunde-2026-11-22.md:34-36`: Live-Verweise `agent.py:9430-9433`, `:10285-10300` beschrieben den bereits behobenen `model_error`-Fall | Auf den aktuellen Pfad `agent.py:9965`, `:10881-10904` (`recovery_hint`) korrigiert |

Regression nach Runde 14: Backend **1265 passed, 146 subtests** (eine neue MCP-Regression), Frontend **99/99** (zwei neue Tests), `node --check` OK; gezielte Backend-Regression **45 passed, 2 subtests**, Direktaufruf `test_providers.py` **24 Tests OK**.
Die Serie bleibt bei 0; Runde 15 startet erst nach diesem Stand.

### Runde 15: 7 verifizierte Befunde (0 Backend, 5 Frontend, 2 Doku)

Backend- und Doku-Rollenaudit meldeten **KEINE NEUEN BEFUNDE**; alle Befunde kamen aus dem Frontend-Audit.

| Befund | Fix |
|---|---|
| `renderer/app.js:2572-2585`: `appendReaEvent()` pruefte die Dedup vor dem Snapshot-Zweig. Der bei jedem Reconnect erneut gesendete Snapshot (`seq:0`) wurde verworfen, der Statustext blieb dauerhaft „REA-Stream getrennt" | Snapshot-Zweig vor die Dedup gezogen; `onopen` setzt „REA-Stream verbunden"; Regressionstest mit wiederholtem Snapshot |
| `renderer/app.js:2563-2571,2636`: `stream_id` wurde vom REA-Endpunkt nie geliefert, der Reset-Pfad war wirkungslos; nach Backend-Neustart reconnectete der Client mit veraltetem `since` und verlor Events | `runtime_analysis.py` erzeugt pro Prozess eine `stream_id` und sendet sie in Snapshot und Events; `server.py` setzt einen veralteten Cursor auf 0 zurueck (analog zum FS-Strom); zwei Backend-Regressionen |
| `renderer/app.js:4599-4620`: globale Shortcuts feuerten in Eingabefeldern und bei `Shift`/`Alt`, sodass Strg+B die Sidebar kollabierte und Strg+P die laufende Eingabe unterbrach | `isEditableTarget()`-Guard und Pruefung auf zusaetzliche Modifier; Regressionstest |
| `renderer/app.js:215-227`: `api()` hatte keinen Timeout und kein Abbruchsignal; eine halboffene Verbindung liess `init()` dauerhaft haengen | `AbortController` mit `API_TIMEOUT_MS=180000`, Startproben mit 8 s bzw. 15 s, verstaendliche Abbruchmeldung; Regressionstest mit abortierendem Mock |
| `renderer/app.js:1994-1997,4634-4648`: Offline-Fallback meldete trotz fehlendem Backend „Infliction bereit" und „Agent bereit", weil `checkVault()` den API-Fehler als altes Backend interpretierte und `initProjects()`-Fehler verworfen wurden | `proj.unreachable`, `backendReachable` und korrekte Status-/Agentzustaende; Regressionstest mit `file://`-Fallback |
| `offene-befunde-2026-11-22.md:534`: Live-Verweis `server.py:1948` zeigte nach dem REA-Guard nicht mehr auf die Loopback-Bindung | Auf `server.py:1955` korrigiert, nach dem stream_id-Param nochmals auf `server.py:1957` nachgezogen |
| `offene-befunde-2026-11-22.md:537`: Live-Verweis `app.js:3968` zeigte nach den neuen Hilfsfunktionen nicht mehr auf den Browser-Aufruf | Auf `app.js:4005` korrigiert, nach dem stream_id-URL-Param nochmals auf `app.js:4008` nachgezogen |

Regression nach Runde 15: Backend **1267 passed, 146 subtests** (zwei neue REA-Regressionen), Frontend **103/103** (vier neue Tests), `node --check` OK; gezielte REA-/Storage-Suite **51 passed, 22 subtests**.
Die Serie bleibt bei 0; Runde 16 startet erst nach diesem Stand.

### Runde 16: 2 verifizierte Befunde (2 Backend, 0 Frontend, 0 Doku)

Backend-Audit meldete zwei Befunde; Frontend- und Doku-Audit meldeten **KEINE NEUEN BEFUNDE**.

| Befund | Fix |
|---|---|
| `subagents.py:67-75,151-154,198-211`: Rolle `debug` war als `read_only=True` deklariert, durfte aber `process_tool(start/run/stop/kill)` und `system_tool(env_set/env_unset)` aufrufen. `read_only` war nur Prompt/Whitelist, kein technisches Gate; `mutated` blieb false, obwohl Prozesse und `.infliction/platform/env` veraendert wurden | gemeinsame Aktionspolicy in `platform_automation.py` (`READONLY_ACTIONS_BY_TOOL`, `READONLY_ACTION_DEFAULTS`, `readonly_action()`); `Agent(readonly_actions=...)` prueft jede Aktion in `execute()`; `run_subagent()` uebergibt die Karte fuer alle Read-only-Rollen; `mutated` erkennt jetzt erfolgreiche mutierende Aktionen; `system_tool` in `analysis_policy.MUTATING_TOOLS` ergaenzt; `quality_tool` behaelt seine lesenden Aktionen (`secrets`, `lint`, …), `format`/`coverage` bleiben gesperrt; vier Regressionen in `test_subagents.py` |
| `platform_automation.py:419-422`: `parallel_tool(calls='[{"tool":"system_tool","args":"info"}]')` rief `.get()` auf einem String auf; statt der vorgesehenen Readonly-Meldung kam `FEHLER: AttributeError: 'str' object has no attribute 'get'` | Typpruefung `isinstance(args, dict)` mit klarer Fehlermeldung; zusaetzlich `process_tool`-Guard und korrekte Default-Aktionen (`vector_tool` defaultet auf mutierendes `index`, bleibt daher blockiert); zwei Regressionen in `test_platform_features.py` |

Regression nach Runde 16: Backend **1273 passed, 146 subtests** (sechs neue Regressionen: vier in `test_subagents.py`, zwei in `test_platform_features.py`), gezielte Backend-Suite **94 passed, 15 subtests**; Frontend **103/103**, `node --check` OK.
Die Serie bleibt bei 0; Runde 17 startet erst nach diesem Stand.

### Runde 17: 3 verifizierte Befunde (2 Backend, 1 Frontend, 0 Doku)

Backend-Audit meldete zwei Befunde, das Frontend-Audit einen; Doku-Audit meldete **KEINE NEUEN BEFUNDE**.

| Befund | Fix |
|---|---|
| `platform_orchestration.py:445,467`: `database_tool` pruefte ATTACH/DETACH mit `re.match(r"^\s*(?:attach|detach)\b", …)`. SQLite ignoriert führende SQL-Kommentare, die Regex nicht. `-- x\nATTACH DATABASE 'C:/ausserhalb/evil.db' AS x` und `/*x*/ ATTACH …` kamen durch; ueber `migrations` liess sich danach in die externe Datei schreiben – Schreib-Sandbox-Escape. Der bestehende Test deckte nur das Kommentar-freie ATTACH ab | `_SQL_COMMENT_RE` entfernt `-- …`/`/* … */` vor der Pruefung, `_sql_has_attach()` ersetzt beide Regex-Checks (query und migrations); zusaetzlich `conn.set_authorizer(_deny_attach_authorizer)` als zweite, syntaxunabhaengige Verteidigungslinie (SQLite `SQLITE_DENY` fuer `SQLITE_ATTACH`/`SQLITE_DETACH`); sechs SubTest-Faelle (query/execute/migrate × zwei Kommentarformen) in `test_platform_features.py`. Red-Beleg: alte Regex liefert fuer beide Kommentarformen `False` |
| `checkpoints.py:109,110,233-237`: `snapshot_file()` las Dateien mit `read_text(encoding="utf-8", errors="replace")`; ungueltige Bytes wurden dauerhaft zu U+FFFD, der SHA-256 lief ueber den verfälschten Text, `rewind_file()` bestaetigte die Pruefsumme und schrieb die zerstoerten Bytes zurueck. PNG/PDF/EXE/DB waren beim Rewind irreversibel verloren; der Binärschutz von `Workspace.read_file()` wurde umgangen | `snapshot_file()` versucht jetzt den strikten UTF-8-Textpfad (unveraenderte Universal-Newline-Semantik, sonst gibt es auf Windows doppelte `\r\n`) und faellt bei `UnicodeDecodeError` auf einen Base64-Binärpfad mit SHA-256 ueber die Rohbytes zurueck; `rewind_file()` erkennt `payload["binary"]`, validiert den Roh-SHA und schreibt mit `write_bytes()`. Zwei Regressionen in `test_checkpoints.py` (Binär-Bytegenauigkeit) – inklusive der Rueckfall-Konvertierung, die zunaechst eine `\r\n`-Regression erzeugte. Red-Beleg: alter Roundtrip `old_binary_roundtrip_equal: False` |
| `app.js:4572` (mit `index.html:312`, `server.py:1327`, `browser_control.py:620-623`): Im Browser-Panel ist `wait_for` auswaehlbar, der Klick-Handler setzte `seconds` aber nur fuer `wait`. Der Wert aus `#browserValue` ging als `value` an das Backend, das ihn bei `wait_for` ignoriert und immer 5,0 s Default wartet – eine gewuenschte laengere Wartezeit war ueber die UI nicht konfigurierbar | Bedingung auf `wait` **oder** `wait_for` erweitert, zusaetzlich `value !== ""` (leeres Feld sendet kein `seconds`); ein UI-Regressionstest in `renderer.test.mjs` prueft `seconds: 12`, Selector und Aktion. Der Agentenpfad `runBrowserControl(seconds)` war nicht betroffen |

Regression nach Runde 17: Backend **1275 passed, 152 subtests** (zwei neue Tests, sechs neue Subtests), gezielte Suite **43 passed, 6 subtests**; Frontend **104/104**, `node --check` OK (ein neuer Test).
Die Serie bleibt bei 0; Runde 18 startet erst nach diesem Stand.

### Runde 18: 4 verifizierte Befunde (1 Backend, 2 Frontend, 1 Doku)

Alle drei Audit-Rollen meldeten neue Befunde; alle sind behoben.

| Befund | Fix |
|---|---|
| `agent.py:9596-9610` nahm MCP-Schemas in `call_tools` auf, `agent.py:9872-9875` baute `allowed_tool_names` aber nur aus `TOOL_SCHEMAS` (`tools.py:3280`, keine `mcp__`-Namen). `_handle_model_event` (`agent.py:10052-10056`) blockierte daher jeden MCP-Call vor dem Dispatch in `agent.py:8679-8686`; Freigaben ueber `/api/mcp/approve` griffen nie | `allowed_tool_names` wird jetzt um die `mcp__…`-Namen aus `call_tools` erweitert; `MCP_MANAGER.call()` prueft read_only und Freigabe selbst. Regressionstest in `test_hardening.py` mit echtem `_call()`-Eventstrom: Tool wird angeboten, landet in `sink["calls"]`, keine Blockade-Note. Red-Beleg: `mcp_in_TOOL_SCHEMAS: False` |
| `main.js:194-210`: `loadBackend()` pruefte `mainWindow` nur vor dem `await fetch`; der `closed`-Handler setzte es waehrend des Waits auf null, danach folgten `loadURL`/`loadFile` auf null – unbehandelter TypeError im Hauptprozess | `liveMainWindow()`-Hilfe mit erneutem Guard nach jedem `await` (Erfolgs- und Offline-Pfad); zwei Regressionstests in `main-startup.test.cjs`, die das Schliessen waehrend des Health-Checks simulieren |
| `app.js:2055-2061`: Im HTTP-200/`ok:false`-Zweig des Vault-Unlocks wurde `#unlockErr` sichtbar gemacht, aber der Text nicht zurueckgesetzt. Nach einem Verbindungsfehler blieb daher „Fehler: …“ stehen statt „Falsches Passwort.“ | Text im `ok:false`-Zweig explizit auf „Falsches Passwort.“ setzen; Regressionstest in `renderer.test.mjs` mit `vaultGate.ok=false` nach vorherigem Fehlertext |
| `README.md:71`: „kein Kernel-Treiber“ widersprach dem opt-in Lab (`lab_control` mit `allow_kernel`, `lab_mode.py:2114-2150`, `kernel_bridge.py:7-13`) | Einschraenkung auf den Standardpfad: „Kein Kernel-Treiber im Standardpfad; im Lab nur mit separatem `allow_kernel`-Opt-in“. HID-Spoofing bleibt konsistent ausgeschlossen |

Regression nach Runde 18: Backend **1276 passed, 152 subtests** (eine neue Regression), gezielte Suite `test_hardening.py` **18 passed, 3 subtests**; Frontend **107/107**, `node --check` OK (drei neue Tests).
Die durch den `agent.py`-Edit verschobenen Live-Verweise wurden nachgezogen (`offene-befunde…:36-38` → `agent.py:10000`, `10916-10929`, `10931-10936`; `designs/agent-run-controller.md:4` und `synthesis…:81` → `agent.py:10153`).
Die Serie bleibt bei 0; Runde 19 startet erst nach diesem Stand.

### Runde 19: 6 verifizierte Befunde (1 Backend, 4 Frontend, 1 Doku)

Alle drei Audit-Rollen meldeten neue Befunde; alle sind behoben.

| Befund | Fix |
|---|---|
| `self_review.py:144-149`: Der Pfad steht zweimal im Review-Task (nackt nach `prefix` und als `{path!r}` in `tail`), das Budget subtrahierte ihn aber nur einmal. Ab ~5410 Zeichen Pfadlaenge schnitt der finale Slicer die vollstaendige `REVIEW_PROMPT` (JSON-Feldspezifikation) weg; `parse_findings()` konnte dann keine gueltigen Befunde mehr lesen. Red-Beleg: `_review_task("a"*6000)` enthielt `REVIEW_PROMPT` nicht | Budget halbiert (`(MAX - len(prefix) - len(tail.format(path="")) - 16) // 2`) und Laufzeit-Guard, der bei mehr `repr()`-Escapes nur den Pfad weiter kuerzt. Die vorhandene Regression pruefte nur `read_file` und war zu schwach; jetzt SubTests fuer 5410/6000/30000 Zeichen und Escape-Pfade mit vollem Prompt und `evidence (exakter Text`. `test_self_review.py`: 25 passed, 8 subtests |
| `app.js:4695-4698` setzte „Vault gesperrt"; der Erfolgspfad von `doUnlock()` (`app.js:2043-2054`) rief `setAgentState()` nicht. Nach dem Entsperren blieb der Status dauerhaft falsch, bis zum ersten Chat-Senden | Nach `Promise.all([initProjects(), loadSettings(), loadProviders()])` Status auf „Agent bereit" bzw. „Agent nicht erreichbar" setzen; Regression mit `vaultLocked`-Harness (Mock liefert anfangs `locked: true`) |
| `app.js:1198-1209`: `showQuickOpen()` merkte sich den ausloesenden Fokus nicht; `hideQuickOpen()` sprang immer in den Editor oder liess den Fokus auf `<body>`, wenn noch keine Datei geoeffnet war | `quickOpenOpener` merkt `document.activeElement`; `hideQuickOpen()` fokussiert den noch sichtbaren Ausloeser, sonst den Editor. Regression: Fokus auf `#input` → Quick Open → Escape → zurueck auf `#input` |
| `app.js:4666-4669`: Strg+L toggelte das Chat-Panel, war weder in der Shortcut-Hilfe (`index.html:542-546`) gelistet noch gab es einen sichtbaren Rueckweg | Shortcut-Hilfe um „Strg+L Chat ein-/ausblenden" ergaenzt; dauerhaft sichtbarer Menue-Button `#chatToggle` (Titlebar) mit demselben Toggle. Regression prueft Hilfe und Button |
| `index.html:104` machte `#tree` per `tabindex="0"` fokussierbar, aber `renderTree()` (`app.js:316-389`) hatte keinen `keydown`-Handler und `styles.css` keine Fokusregel – Tastatur-Navigation und -Oeffnen waren unmöglich | Knoten mit `tabIndex=-1`; Pfeil hoch/runter, Home/End, Pfeil rechts/links (Auf-/Zuklappen, zum Elternknoten), Enter/Leertaste (Aktivieren). `treeFocusPath` stellt den Fokus nach jedem `renderTree()` wieder her (auch nach lazy `loadChildren()`); Container leitet ersten Pfeil an ersten Knoten weiter; sichtbarer `:focus-visible`-Ring. Regression mit Pfeil- und Enter-Navigation inkl. Fokus nach Re-Render |
| `offene-befunde-2026-11-22.md:537`: Live-Verweis zeigte nach dem Runde-18-Vault-Edit auf `app.js:4008` (nur `setBrowserStatus`) statt auf den `/api/browser/control`-Aufruf | Auf `app.js:4089` nachgezogen (die Runde-19-Frontend-Edits haben additional Zeilen verschoben). Historische Tabellen behalten bewusst ihre alten Zeilennummern |

Regression nach Runde 19: Backend **1276 passed, 156 subtests** (eine neue Regression mit vier SubTests; `test_self_review.py` 25 passed/8 subtests), Frontend **111/111** (vier neue Tests), `node --check` fuer `app.js` und `renderer.test.mjs` OK.
Die Serie bleibt bei 0; Runde 20 startet erst nach diesem Stand.

### Runde 20: 7 verifizierte Befunde (4 Backend, 3 Frontend)

Alle drei Audit-Rollen liefen; Doku war befundfrei, Backend und Frontend meldeten neue Befunde. Alle sind behoben.

| Befund | Fix |
|---|---|
| `projects.py:423-429`: `_truncate_run_ledger_tail()` oeffnete bei beschädigtem Ledger-Tail `r+b` und rief `truncate()`/`fsync()` — der einzige `read_only`-Guard lag in `_write()`, dieser Pfad umging ihn. `dump_run_log.py` verspricht ausdrücklich „ohne den Projektzustand zu verändern", zerstoerte aber genau den unvollständigen Letztsatz | `_truncate_run_ledger_tail()` ist jetzt Instanzmethode mit `if self.read_only: return`; vollständige Events werden weiter gelesen. Regression in `test_projects.py` mit künstlich abgebrochener Längenangabe: Byte-Identität der Datei nach `get_run_events()` |
| `run_controller.py:32-44,297-302`: `RECOVERING` erlaubte den Übergang nach `COMPLETED` nicht. Nach erfolgreicher Modell-Recovery mit finaler Antwort ohne Tool-Call rief `finish()` `transition(COMPLETED)` → `ValueError`; der ganze Lauf endete mit Fehler statt `done`/`saved` (besonders REA-Lese-Läufe mit `_skip_final_validation`) | `COMPLETED` in die erlaubten `RECOVERING`-Ziele aufgenommen; `finish()` ruft vorher `observe_model_success()`, damit der Fehlerzaehler zurückgesetzt wird. Regression: `observe_model_error(...) → finish()` endet in `COMPLETED` |
| `asm_engine.py:101-102,79,149`: `int(token, 0)` warf bei führenden Nullen (`.db 010`, `.dw 007`, `nop 010`, `.db 08`) eine unkontrollierte `ValueError` statt `AsmError`; `startswith("0x")` war case-sensitiv, obwohl `_INT` IGNORECASE nutzt (`.db 0X10` falsch abgelehnt) | `_parse_int()` akzeptiert jetzt Dezimal mit führenden Nullen und `0X`-Hex; `_data_bytes()` und der `nop`-Pfad nutzen `_parse_int()` und werfen bei Ungültigkeit kontrolliert `AsmError`. Neue `tests/test_asm_engine.py` mit vier Werte- plus Fehlerfall |
| `headless.py:55-56`: fehlender `--workspace` erzeugte eine ungefangene `tools.ToolError` (Traceback), statt der dokumentierten sauberen Meldung mit Exit-Code 2 | `HeadlessArgumentError(ValueError)` eingeführt, `_resolve_workspace()` prueft `is_dir()`, `main()` liefert dafuer 2 statt 1. Regression in `test_headless.py` |
| `app.js:116-118,3220-3221,1646`: corrupt/tamperter `temperature` aus localStorage wurde nur auf `Number.isFinite()` geprueft, nicht auf den Slider-Bereich 0..1.5. Slider clampte, Label zeigte z. B. „999.0", der Chat-Request sendete 999; `server.py:214` hatte ebenfalls keine Grenzen | `clampTemperature()` in `app.js` (0..1.5, Default 0.6) beim Start, in `loadSettings()` und im `input`-Handler; `ChatRequest.temperature` in `server.py` mit `Field(ge=0.0, le=1.5)`. Regression in `renderer.test.mjs`: Label/Slider/Request bei `temperature: 999` |
| `app.js:205-225` (`showDialog`): `aria-modal="true"`, aber kein `Tab`-Trap — Fokus wanderte mit Tab hinter das Overlay und konnte dort Aktionen auslösen | Document-Capture-`keydown`-Handler `trapTab` (greift auch bei Fokus ausserhalb des Dialogs), `removeEventListener` in `finish()`. Regression: Wrap vorne/hinten und Einstieg von aussen |
| `app.js:431-436`: Der Explorer-`contextmenu`-Handler rief `renderTree()`, ohne `treeFocusPath` zu setzen; der R19-Tastaturfix griff nur im `keydown`-Pfad, nach Rechtsklick fiel der Fokus auf `<body>` | `treeFocusPath = n.path` vor `renderTree()`. Regression: Rechtsklick auf Dateiknoten behält Fokus und Tastaturnavigation |

Regression nach Runde 20: Backend **1281 passed, 156 subtests** (vier neue Regressionen; `test_projects.py`, `test_run_controller.py`, neues `test_asm_engine.py`, `test_headless.py`), Frontend **114/114** (drei neue Tests), `node --check` fuer `app.js` und `renderer.test.mjs` OK.
Die Serie bleibt bei 0; Runde 21 startet erst nach diesem Stand.

### Runde 21: 6 verifizierte Befunde (3 Backend, 1 Frontend, 2 Doku)

Alle drei Audit-Rollen meldeten neue Befunde; alle sind behoben.

| Befund | Fix |
|---|---|
| `platform_tools.py:408-412`: `git_tool(action="notes", message=…)` schreibt `refs/notes/commits`, stand aber nicht in der `mutating`-Menge — `confirm=True` wurde nicht geprueft. Der Test deckte nur `pr_create`/`branch` ab | `mutating` um `(action == "notes" and bool(message))` erweitert; Regression im bestehenden `test_git_confirm_guards_mutating_actions` |
| `platform_tools.py:520-523`: Auf Windows wurde nur `python.exe`/`python3.exe`/`py.exe` auf den Allowlist-Basisnamen gekuerzt. `node.exe`, `npm.cmd`, `git.exe` etc. scheiterten trotz erlaubtem Programm an `program not in SHELL_ALLOW` | Generische Endungs-Normalisierung (`.exe/.cmd/.bat/.com/.ps1`) via `Path(program).stem`; `shutil.which` Fallback auf den Basisnamen; Regression mit `python.exe --version` |
| `subagents.py:285-287`: `mutated = True` wurde schon bei `tool_start` gesetzt, obwohl Gates (Planmodus, Hook, read_only) und der Aufruf danach noch blockieren/fehlschlagen koennen. Der Kommentar bei `:289` behauptete das Gegenteil. Falsche Konfliktheuristik in `platform_orchestration.py` | Vorzeitige Zuweisung entfernt; nur der erfolgreiche `tool_result`-Zweig setzt `mutated` via `_is_mutating_call()`. Zwei Regressionen: `ok=False` und angekuendigter, aber nie abgeschlossener Write |
| `app.js:4348-4358`: `ui_action project_deleted` rief `loadProjects()`, setzte danach aber bedingungslos `proj.id = null`/„Kein Projekt", obwohl das Backend beim Loeschen des aktiven Projekts das erste verbleibende_projekt aktiviert und als `active` meldet (`server.py:952-964`). Renderer/Backend liefen auseinander, Titel/Explorer/Verlauf blieben am geloeschten Projekt | Bei neu aktivierter, noch vorhandener ID `switchProject(next, true, true)` (internal); nur ohne Nachfolger „Kein Projekt" inkl. Titel, Tabs, Verlauf und Baum zuruecksetzen. Regression: Projekt loeschen per API, dann `ui_action project_deleted` → Wechsel zum verbleibenden Projekt inkl. `activate`-POST |
| `docs/designs/agent-run-controller.md:3`: Live-Verweis `backend/run_controller.py:82` zeigte auf eine leere Zeile; die Klasse steht nach dem R20-Kommentar in `:85` | Auf `backend/run_controller.py:85` korrigiert |
| `docs/superpowers/plans/2026-11-19-infliction-agent-harness-synthesis.md:81`: gleicher veralteter Verweis `run_controller.py:82` | Auf `run_controller.py:85` korrigiert |

Regression nach Runde 21: Backend **1283 passed, 156 subtests** (zwei neue Plattform-/Subagent-Regressionen), Frontend **115/115** (ein neuer Ui-Action-Test), `node --check` fuer `app.js` und `renderer.test.mjs` OK.
Historische Tabellen behalten bewusst ihre alten Zeilennummern; der Live-Verweis auf den `/api/browser/control`-Aufruf wurde nach den Runde-22-Edits von `app.js:4121` auf `app.js:4135` und nach den Runde-23-Edits (zwei ARIA-Zeilen in `renderQuickOpen`) auf `app.js:4137` nachgezogen.
Die Serie bleibt bei 0; Runde 22 startet erst nach diesem Stand.

### Runde 22: 11 verifizierte Befunde (4 Backend, 2 Frontend, 5 Doku)

Alle drei Audit-Rollen meldeten neue Befunde; alle sind behoben.

| Befund | Fix |
|---|---|
| `tools.py:572-584`: `Workspace.rename_path()` pruefte den Ziel-Suffix nicht — ein Textskript liess sich per `payload.txt` → `_GTAProcess.exe` unter einer Binärendung ablegen und damit den `BINARY_TEXT_WRITE_SUFFIXES`-Guard umgehen (auch ueber `/api/rename`) | Guard in `rename_path()`: Quelle textlich und Ziel binär → `ToolError`. Regression in `test_agent_ledger_fixes.py` fuer `.exe/.dll/.png/.zip`, Quelldatei bleibt erhalten |
| `server.py:598-621`: `/api/create` schrieb direkt `p.write_text("", encoding="utf-8")` ohne Binär-Guard und erzeugte so leere Dateien mit `.exe`/`.dll`/… | `BINARY_TEXT_WRITE_SUFFIXES` importieren, `HTTPException(400)` bei Binär-Ziel; Regression in `test_hardening.py` |
| `checkpoints.py:112,125-128,226,260`: Snapshot hashlt den per `read_text()` LF-normalisierten Text, Rewind schrieb mit `write_text()` auf Windows CRLF zurueck — der resultierende SHA wich vom Checkpoint ab | `_write_text_preserving_newlines()` (`open("w", newline="")`) fuer beide Text-Rewind-Pfade; Kommentar aktualisiert. Regression mit reinen LF-Bytes und SHA-Vergleich in `test_checkpoints.py` |
| `app.js:1009-1027` (`activateTab`): `editor.restoreViewState(tab.viewState)` wurde aufgerufen, aber nirgends `saveViewState()` — Cursor/Scroll sprangen beim Tabwechsel auf den Dateianfang | `saveActiveViewState()` sichert vor jedem Tabwechsel den ViewState des aktiven Tabs (mit `getModel()`-Guard und try/catch); Regression mit gemocktem Monaco-Editor und zwei Tabs |
| `app.js:4375-4379`: `show_browser` setzte `lastBrowserResult = args.result` bedingungslos. `ui_control(show_browser)` sendet leere Args, wodurch ein vorhandenes Browser-Ergebnis auf „Kein Ergebnis" überschrieben wurde | Nur uebernehmen, wenn `args.result !== undefined && !== null`; Panel wird weiterhin aktiviert. Regression mit anschliessendem leere-Args-Aufruf |
| `docs/superpowers/specs/reasoning-reflection-workflow.md:9`: „Reasoning is disabled by default" (app.js `think=false`, server `ChatRequest.think=False`) — heute `think: null` / `None`, `thinkDepth`/`thinking_depth` `"normal"` | Auf adaptive Default-Reasoning korrigiert, explizites `think=False` als harter Override vermerkt |
| `:10`: veraltete Form `think=self.think and deep`, Repair/Recovery schalte Denken ab — heute `_effective_reasoning()` + `_phase_reasoning_enabled(..., thinking_depth=...)` | Auf aktuelle Phasenlogik korrigiert (`agent.py:10147`, `:10684-10693`, `extended` haelt `deep`) |
| `:11`: Reflection-Call `num_predict=1000` — tatsaechlich `num_predict=200` | Korrigiert (`agent.py:12842-12844`) |
| `:12`: REFLECTION_PROMPT habe kein Evidence-Bundle und nur `DONE`/`GAP` — heute `DONE`/`ACTION:`/`BLOCKED:`, Fuenf-Punkte-Checkliste und `<belege>{evidence}</belege>` | Korrigiert (`agent.py:553-571`) |
| `:15`: Live-Eval default `--think` auf false — heute `set_defaults(think=None)` mit adaptiver Reasoning | Korrigiert (`run_diverse_live_eval.py:728-730`, `agent.py:3213-3255`) |
| Abschnittsueberschrift „Current findings" ohne Historik-Markierung, obwohl zwei Punkte (TicTacToe-Lauf, Second-Reviewer) historisch sind | In „Findings and current status" umbenannt, veraltete Punkte mit aktuellem Stand ersetzt, historischer Lauf explizit markiert |

Regression nach Runde 22: Backend **1286 passed, 160 subtests** (drei neue Regressionen in `test_agent_ledger_fixes.py`, `test_hardening.py`, `test_checkpoints.py`), Frontend **117/117** (zwei neue Tests), `node --check` fuer `app.js` und `renderer.test.mjs` OK.
Die Serie bleibt bei 0; Runde 23 startet erst nach diesem Stand.

### Runde 23: 11 verifizierte Befunde (1 Backend, 2 Frontend, 8 Doku)

Alle drei Audit-Rollen meldeten neue Befunde; alle sind behoben. Ein Doku-Befund
wurde beim Verifizieren einer gemeldeten Stelle selbst zusaetzlich gefunden.

| Befund | Fix |
|---|---|
| `defensive_research.py:79-93`: `ctypes.WinDLL("ntdll").NtQuerySystemInformation` ohne `restype` liefert den NTSTATUS `0xC0000004` als **signed** `-1073741820`. Der Vergleich `status == 0xC0000004` ist daher nie wahr, die Puffer-Vergroesserung wird nie ausgefuehrt und `kernel_modules()` scheitert auf praktisch jedem Windows-System mit >64 Modulen | `restype = wintypes.ULONG`, Status zusaetzlich mit `& 0xFFFFFFFF` maskieren, Versuche auf 16 begrenzen und bei dauerhaftem Mismatch explizit fehlschlagen. Regression in `test_defensive_research.py` mit gemocktem `WinDLL` (signed Rueckgabe → zweiter Aufruf) |
| `app.js:4470-4484` (`show_commands`): der Handler las nur `args.text`/`args.result`; `command_tool show/run/commands/skills` legt den Nutztext jedoch als dritten `ui_result`-Parameter ab, den `take_ui_action()` nicht an das `ui_action`-Event weitergab → keine Trace-/UI-Notiz | `take_ui_action()` ergaenzt `args.message` ausschliesslich fuer `show_commands` (andere Aktions-Args bleiben unvertrast); `app.js` liest `args.message` als Fallback. Zwei Regressionen in `test_agent_tools.py` und `renderer.test.mjs` |
| `index.html:654,669,672` + `app.js:1293-1301`: `#unlockOverlay` und `#quickOpen` hatten keine Dialog-Rolle, kein `aria-modal`, kein Label; `#qoList` keine Listbox-Rolle, `.qo-item` kein `role="option"`/`aria-selected` | ARIA-Dialog-Semantik mit `aria-labelledby="unlockTitle"` bzw. `aria-label="Quick Open"`; `aria-describedby`-Hinweis (neue `.sr-only`-Klasse), `role="listbox"` und `role="option"`/`aria-selected`. Regression "modal overlays expose dialog and listbox semantics" |
| `offene-befunde-2026-11-22.md:537,881`: Live-Verweis `app.js:4121` auf `/api/browser/control` zeigt nach den R22-Edits auf `const body = { action };`; Aufruf steht in `:4137`. ":881" behauptete sogar „unverändert" | Auf `app.js:4137` korrigiert, Historik-Hinweis entsprechend formuliert |
| `:534`: Live-Verweis `server.py:1957` zeigt auf `asyncio.sleep(15)`, Bindung steht in `:1964` | Auf `server.py:1964` korrigiert |
| `:538`: `server.py:1331-1332` zeigt auf Request-Felder, Endpunkt steht in `:1338-1339` | Auf `server.py:1338-1339` korrigiert |
| `:80,114`: Live-Verweis `projects.py:928` zeigt auf `@_synchronized` zu `set_active`; `fit_context` steht in `:934` | Auf `projects.py:934` korrigiert (nur Fliesstext, historische Tabellen behalten `:928`) |
| `:423` + `agent-workflow-parity-2026-11.md:117`: `tools.py:2289-2290` zeigt nach dem R22-Binary-Guard auf `project_renamed`; Fallback steht in `:2297-2298` | Auf `tools.py:2303-2305` korrigiert |
| `:428`: `agent.py:783-807` zeigt auf die Datei-Mention-Schleife; Erkennung der Aenderungsverben mit zwischenliegenden Worten steht in `:820-844` (`_is_creation_claim`) | Auf `agent.py:820-844` korrigiert |
| `agent-comparison-2026.md:50`: „kein Kernel-/DBVM-Treiberzugriff" ohne Standardpfad-Einschränkung widerspricht `allow_kernel` als Lab-Opt-in (`:47-49`) | Auf „im Standardpfad; im Lab nur mit separatem `allow_kernel`-Opt-in" korrigiert, konsistent mit `README.md:71` |
| `agent-workflow-parity-2026-11.md:26`: gleicher Widerspruch („Kein Kernel-/Treiberzugriff") in der aktuellen Grenzen-Liste | Identisch mit `README.md:71` praesiert |

Regression nach Runde 23: Backend **1288 passed, 160 subtests** (zwei neue Regressionen in `test_defensive_research.py` und `test_agent_tools.py` sowie einer Korrektur in `test_agent_tools.py`), Frontend **119/119** (zwei neue Tests: `show_commands` mit `args.message`, ARIA-Semantik), `node --check` fuer `app.js` und `renderer.test.mjs` OK.
Historische Rundentabellen behalten weiterhin bewusst ihre alten Zeilennummern.
Die Serie bleibt bei 0; Runde 24 startet erst nach diesem Stand.

### Runde 24: 3 verifizierte Befunde (0 Backend, 1 Frontend, 2 Doku)

Das Backend-Audit meldete ausdrücklich **KEINE NEUEN BEFUNDE** (geprueft u. a. `crypto.py`,
`fs_events.py`, `evidence_envelope.py`, `investigation_store.py`, `scan_workflows.py`,
`hooks.py`, `plan_mode.py`, `run_controller.py`, `headless.py`, `platform_schemas.py`,
63-Tool-Inventar). Die beiden anderen Rollen fanden drei Befunde; alle sind behoben.

| Befund | Fix |
|---|---|
| `app.js:4816-4821`: der globale `keydown`-Handler liess `Strg+S` an `isEditableTarget()` scheitern. Monacos Tastatureingabe landet in einem `<textarea>`, daher speicherte der im Shortcut-Panel (`index.html:544`) ausgewiesene Shortcut nie; stattdessen griff „Seite speichern" | `Strg+S` wird nach der Overlay-Sperre, aber **vor** der Editable-Sperre ausgewertet (`e.preventDefault(); void saveActive(); return;`). `Strg+B/L/P` bleiben in Eingabefeldern inert. Regression mit fokussiertem `<textarea>`: POST `/api/file`, Status `Gespeichert: save.py`, Sidebar bleibt unangetastet |
| `offene-befunde-2026-11-22.md:537,881,915`: Live-Verweis `app.js:4135` zeigt nach den R23-ARIA-Edits auf `renderBrowserResult("Läuft...")`; der Aufruf steht in `:4137` | Auf `app.js:4137` korrigiert, Nachtrag in `:881` um die R23-Verschiebung ergänzt |
| `:423,919` + `agent-workflow-parity-2026-11.md:117`: `tools.py:2297-2298` zeigt nach dem R23-`args.message`-Fix auf die `knowledge_actions`-Menge; die Fallback-Zuweisung steht in `:2303-2305` | Auf `tools.py:2303–2305` korrigiert |

Regression nach Runde 24: Backend **1288 passed, 160 subtests** (unveraendert, kein Backend-Code-Change in dieser Runde), Frontend **120/120** (neuer Shortcut-Test), `node --check` fuer `app.js` und `renderer.test.mjs` OK.
Die Serie bleibt bei 0; Runde 25 startet erst nach diesem Stand.
