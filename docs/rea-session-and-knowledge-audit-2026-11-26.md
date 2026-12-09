# REA- und Knowledge-Audit – 2026-11-26

## Befund aus dem letzten verschlüsselten Run

- Das Modell kündigte `open_binary` an, rief aber tatsächlich `list_procedures` und `analyze_function` auf. Die REA-Session war damit nicht geöffnet.
- Der alte Handler erkannte die fehlende Session nur teilweise; der externe MCP-Fehler wurde als wiederholter Toolfehler gewertet und beendete den Run.
- Weitere Logfehler: erfundene `command_tool`-Skills (`checkpoints`, `analysis-settings`), Wiederverwendung einer Evidence-ID mit null erhaltenen Datensätzen und ein Funktionsaufruf ohne zuvor beobachteten REA-Prozedurnamen.
- Die Wissenssuche hatte keine belastbaren Treffer für OOP/Komposition, Entwurfsmuster, inkrementelle Buildgraphen oder quellenbelegte dauerhafte Recherche.

## Aenderungen

- REA-Sessionwerkzeuge werden vor `open_binary` auf Eventebene abgefangen und lösen den begrenzten Reihenfolge-Recovery-Pfad aus.
- Bei `target_unavailable` wird der bekannte REA-Sessionzustand verworfen. Liegt ein zuvor erfolgreich geoeffnetes absolutes Ziel vor, wird exakt dieses einmal erneut geoeffnet und der fehlgeschlagene Aufruf genau einmal wiederholt.
- Die Coding-Wissensbasis erhielt vier quellenverlinkte Referenzen: objektorientierter Entwurf, Designmuster, Buildgraphen/Reproduzierbarkeit und Webrecherche/dauerhaftes Wissen.

## Verifikation

- REA-/MCP-/Coding-Knowledge-Tests: 135 Tests und 98 Subtests bestanden.
- Gesamte Backend-Suite: 1200 bestanden, 1 uebersprungen, 277 Subtests bestanden.
- Offen: Live-REA-Lauf mit angeschlossenem Provider; die automatisierten Tests verifizieren die Zustands- und Recoverylogik, nicht den externen REA-Dienst.

## Nachpruefung des Chatverlaufs

- Im selben Lauf wurde ein Bundle fuer eine alte ID abgefragt; die Antwort meldete `matching_records=0`. Unmittelbar danach wurde genau diese ID an `inspect_analysis_view` gegeben. Infliction verwirft jetzt IDs, die im aktuellen Lauf weder von einem erfolgreichen REA-Ergebnis noch explizit vom Nutzer geliefert wurden. Ein veralteter Bundle-Filter faellt auf eine aktuelle ungefilterte Uebersicht zurueck.
- Die Logs zeigen zudem `document: "wldp.dll"` an `list_procedures`, obwohl nur ein Binärziel gemeint war. Bei genau einem im aktuellen Lauf geoeffneten Ziel wird dieses redundante Feld entfernt; bei mehreren Zielen bleibt es bestehen.
- REA kann vor JSON-Koerpern Korrekturhinweise liefern. Der Evidence-Parser liest jetzt den JSON-Koerper auch nach solchen Praefixen und erkennt vollstaendige `evidence-record-selection`-Datensaetze, ohne deren Filter-ID mit einem Beleg zu verwechseln.
- Ungueltige Skillnamen werden konkreter auf die echten Werkzeuge gelenkt: `checkpoints` zu `checkpoint_tool`, `analysis-settings` zu `mcp__rea__inspect_analysis_settings`.
- Verifikation nach diesen Ergaenzungen: gesamte Backend-Suite **1209 bestanden, 1 uebersprungen, 277 Subtests bestanden**.
- Electron-Renderer-Suite: **161 bestanden**. Backend-Smoke-Test des gepackten Programms erfolgreich; Desktop-Build-SHA-256: `6004DEBCB16CC63AAE032DA6A1B8163B3B5FB06B3622B1629E8D8F878620B6E0`.
- Weiter offen: Live-REA-Lauf mit angeschlossenem Provider und externe Modellqualitaet; die Tests belegen die Controller- und Argumentregeln, nicht die tatsaechliche Provideranalyse.

## Nachtrag: fehlende REA-Session im aktiven Lauf

- Der Lauf `9de7ef91569d4caa8c38fb1ee2377d13` enthielt keinen erfolgreichen `open_binary`-Aufruf. `list_procedures` und `analyze_function` liefen trotzdem bis zum MCP-Server durch und erhielten `target_unavailable`; danach wurde `list_procedures` unveraendert wiederholt.
- Der Recovery-Pfad konnte nur einen bereits gespeicherten `open_binary`-Aufruf wiederholen. Ohne solchen Zustand wurde kein `open_binary` ausgefuehrt, obwohl `E:/test4/Wldp.dll` explizit im Nutzerauftrag stand.
- `Agent` oeffnet jetzt vor dem ersten Session-Aufruf exakt einen eindeutig im aktuellen Auftrag genannten absoluten Binärpfad, wartet auf Erfolg und wiederholt dann den angeforderten REA-Sessionaufruf. Bei keinem oder mehreren Pfaden erfolgt kein automatischer Zielentscheid.
- Verifikation: REA-Workflow-, MCP-Client- und Binäranalyse-Suiten: **158 bestanden, 22 Subtests bestanden**. Gesamte Backend-Suite nach Änderung: **1210 bestanden, 1 uebersprungen, 277 Subtests bestanden**.
- Gepackte portable Version neu gebaut; Backend-Smoke-Test bestanden. SHA-256 `1DE3EEE28147F047891E4EAA4940B73DD3D39F702DB42CB0915E43AE579C6B67`.
- Nicht verifiziert: angeschlossener Live-REA-Provider. Der automatische Regressionstest simuliert `open_binary` und Inventarantworten; er belegt nicht, dass die externe REA-App gerade erreichbar ist.
