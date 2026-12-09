# Infliction agent run controller

> Status: `AgentRunController` ist implementiert (`backend/run_controller.py:85`,
> verwendet in `backend/agent.py:10153`). Der Abschnitt „Befund" beschreibt den
> damaligen Ausgangszustand; die Tool-Unteraktionen werden im Controller
> journalisiert.

## Ziel

Agentenläufe sollen in kleinen, nachvollziehbaren Schritten arbeiten. Jede Modellaktion wird ausgeführt, ihr Ergebnis als Beobachtung festgehalten und vor dem nächsten Schritt auf tatsächlichen Fortschritt geprüft. Identische Fehler dürfen nicht durch neue Argumentvarianten oder Token-Recoveries endlos weiterlaufen. Ein Lauf endet nur als verifiziert abgeschlossen oder mit einem konkreten, ehrlichen Blockierungsgrund.

## Befund

`Agent._run` in `backend/agent.py` enthält Modellaufruf, Toolausführung, Reflection, automatische Tests, Reparatur, Tokenfortsetzung und Abschlussprüfung in einer sehr großen Funktion. Die Schutzmechanismen sind verteilt und besitzen getrennte Zähler. In den jüngsten echten Qwythos-v2-Tic-Tac-Toe-Läufen führte das zu 533 bis 785 Sekunden Laufzeit, mehrfachen Tokenfehlern, fehlerhaften Tests und fehlender EXE. Der 657-Sekunden-Retest mit 18 Toolaufrufen blieb ebenfalls erfolglos.

Der Folgeversuch mit unabhängiger Tic-Tac-Toe-Referenzprüfung zeigte einen konkreten Zustandsfehler: Das Produktmodul bestand die Referenzprüfung, aber vom Modell erzeugte, ungültige Gewinnsequenztests scheiterten. Die Diagnose wurde erst beim finalen Abschluss sichtbar. Qwythos änderte daraufhin wiederholt das bereits valide Produktmodul statt der Tests. Eine reine Promptkorrektur reichte im nächsten Live-Lauf nicht; das Modell ignorierte sie und versuchte erneut `game.py` zu überschreiben. Der Harness muss den Reparaturbereich daher technisch einschränken.

Ein weiterer Befund aus dem Werkzeugtrace: Das Modell lieferte `write_file` und `run_tests` in einem Toolpaket. Die Werkzeugausführung in Infliction sortiert solche abhängigen Aufrufe bereits kausal: Mutationen werden ausgeführt, danach läuft `run_tests`; Build und EXE-Verifikation werden ebenfalls geordnet. Ein zusätzlicher Ablehnungs-Guard hat in Regressionstests fälschlich den Testlauf als fehlgeschlagenen Test behandelt und die Reparaturkontexte verfälscht, deshalb wurde er zurückgenommen. Offen bleibt die Grenze zwischen Modellentscheidung (`tool_batch`) und den geordneten Tool-Unteraktionen; der Controller soll deren einzelne Ergebnisse sichtbar journalisieren, ohne zurückgestellte Tests als reale Testbeobachtung zu zählen.

## Entwurf

Eine kleine `AgentRunController`-Komponente verwaltet pro Lauf einen expliziten Status und ein Journal:

- Phasen: `planning`, `acting`, `observing`, `verifying`, `recovering`, `completed`, `blocked`.
- Jede Modellrunde erhält eine eindeutige Rundennummer und einen begrenzten Call-/Tokenhaushalt.
- Abhängige Werkzeuge bleiben kausal geordnet: Mutationen vor Tests, Builds vor EXE-Verifikation. Jede Unteraktion erhält ein eigenes Ergebnis, und nur tatsächlich ausgeführte Tests zählen als Testbeobachtung.
- Jede Toolaktion wird als strukturierter Datensatz protokolliert: Toolnamen, normalisierte Argumente, Ergebnisstatus, Fehlerklasse, betroffene Pfade und Testfortschritt.
- Fortschritt kommt aus beobachtbaren Änderungen: erfolgreiche Änderung an angeforderten Pfaden, weniger fehlgeschlagene Tests, mehr bestandene Tests, bestandene Verifikation/Builds oder erfüllte Artefaktanforderungen.
- Gleiche Fehlerbeobachtung bekommt höchstens einen anderen Reparaturversuch. Bleibt der Fehler bestehen oder gibt es nach drei Testläufen dieselbe Fehlermenge ohne mehr bestandene Tests, wird der Lauf als `blocked` markiert und mit konkretem Beleg beendet.
- Abschlussprüfung bleibt maßgeblich: Tests, Builds, angeforderte Dateien und semantische Prüfer entscheiden über `completed`; ein Modelltext allein kann keinen Erfolg setzen.
- Wenn die unabhängige Produktprüfung besteht, aber statische Testsequenzanalyse ungültige modellgenerierte Tests findet, wird die Mutation technisch auf die konkrete Testdatei begrenzt. Prompttext allein ist keine Scope-Kontrolle.
- UI-Events zeigen die Phase und den letzten beobachteten Fortschritt, ohne jeden internen Reflection-Token als Nachricht auszugeben.

## Optionen und Entscheidung

1. OpenHands als Framework integrieren: würde viele Lifecycle-Funktionen liefern, aber eine tiefgreifende Umstellung der Provider-, Workspace- und UI-Anbindung verlangen.
2. Einen schlanken Controller um Inflictions vorhandene Provider/Tools legen: übernimmt das bewährte Action/Observation-/Stuck-Detection-Prinzip und bewahrt die bestehende Anwendung. **Ausgewählt**, weil die konkreten Fehler in der verteilten Orchestrierung liegen und nicht in fehlenden UI-Funktionen.
3. Weitere Spezialprompts/Guards ergänzen: schnell, aber würde die bereits schwer überschaubare Verteilung vergrößern und behebt den Zustandsverlust nicht.

## Akzeptanz

- Tests für alle erlaubten Phasenübergänge und unzulässige Übergänge.
- Tests für Fortschritt, gleiche Aktions-/Fehlerzyklen, wechselnde Argumente bei gleichem Fehler, wiederholte identische Testfehler und echte Verbesserung.
- Jeder Toolstart hat genau ein Ergebnis; nach Fehlern wird zuerst die Beobachtung verarbeitet.
- Ein Toolpaket mit Mutation und abhängiger Verifikation darf keinen veralteten Zustand prüfen; die Scheduler-Reihenfolge muss durch Integrationstests belegt sein.
- Bei erkannter Testdatei-Ursache und bestandener Produktreferenzprüfung darf Recovery keine Produktdatei ändern; Regression prüft den Scope im Toolausführer.
- Nutzerabbruch/Tokenlimit bewahrt die Run-Historie und setzt in derselben Aufgabe fort.
- Erfolgreiche Antwort nur nach unabhängiger Verifikation; blockierte Runs benennen die konkrete Aktion, den Fehler und noch offene Anforderungen.
- Dieselben fünf Live-Workflows erneut testen; jeder hat messbare Laufzeit, erste sichtbare Ausgabe, erste Toolaktion, Test-/Buildstatus und offene Anforderungen.

## Grenzen

Der Controller kann Modellkompetenz nicht herbeizaubern. Er soll aber Fehler schneller sichtbar machen, unproduktive Läufe begrenzen, Kontext gezielt zurückgeben und falsche Erfolgsmeldungen verhindern.

## Umsetzungsplan

1. Pure Python-Zustandsmaschine mit Phase, Aktionsjournal, Übergangsvalidierung und gemeinsamem Retrybudget erstellen; zuerst mit Unit-Tests absichern.
2. `Agent._run` so anbinden, dass Modellrunde, Toolaufruf, Beobachtung, Verifikation und Recovery die Zustandsmaschine durchlaufen.
3. Verteilte Test-/Tool-Loop-Zähler schrittweise durch Controllerentscheidungen ersetzen; bestehende task-spezifische Validatoren bleiben Fachprüfer und liefern strukturierte Befunde.
4. UI-Statusereignisse mit Phase, Fortschrittsbeleg und Recovery-Grund verbinden; Reflection bleibt intern aggregiert.
5. Gesamte Backend-Suite, dann die fünf unterschiedlichen Live-Aufträge einschließlich kaltem Start und Fehlerfällen durchführen. Standardmodell erst anhand dieser Ergebnisse festlegen.
