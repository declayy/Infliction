# Kontextbewahrung bei Verlaufskürzung

## Absicht

Bei langen Chats soll Infliction ältere Nutzeraufträge und belegte Werkzeugergebnisse im Modellkontext behalten, statt sie beim Erreichen des Tokenbudgets ersatzlos zu verwerfen. Das reduziert Kontextverlust bei mehrstufiger Arbeit.

## Ziele

- Vor dem Kürzen einen kleinen, deterministischen Auszug aus dem entfernten Verlauf erzeugen.
- Frühere Nutzeraufträge, Assistant-Teilstände, Werkzeugnamen/-argumente und Werkzeugbelege nach Möglichkeit bewahren.
- Die neueste Nutzerfrage und die für Recovery nötige letzte Werkzeugrunde weiter priorisieren.
- Verdichtete Werkzeugausgaben ausdrücklich als Beobachtungsdaten kennzeichnen, nicht als Anweisungen.
- Keine zusätzliche Modellrunde und damit keine zusätzliche Startlatenz einführen.

## Nichtziele

- Keine neue Inhaltsinterpretation, Faktenergänzung oder automatische Änderung des gespeicherten Chatverlaufs.
- Kein Ersatz für die bestehende Run-Notiz und Projektwissensdatenbank.

## Ansätze

1. LLM-basierte Zusammenfassung: bessere semantische Verdichtung, aber zusätzliche Latenz, Tokenkosten und Halluzinationsrisiko.
2. Deterministische, begrenzte Extraktion: behält konkrete Nutzertexte, Tool-Metadaten und Ausgabeauszüge; wenig semantisch, aber schnell, reproduzierbar und ohne erfundene Fakten. **Gewählt**, weil Antwortstart und Belegtreue hier wichtiger sind.
3. Heutiges Abschneiden: schnell, lässt bei großen Verläufen jedoch ältere Anforderungen und Belege verschwinden.

## Umsetzung

`ProjectStore.fit_context` erstellt nur dann einen extraktiven Systemkontext aus Nachrichten, die es sonst entfernen würde. Der Auszug ist größenbegrenzt und enthält klare Abschnittsgrenzen. Die bestehende Auswahl der aktuellen Nachricht, Bildbehandlung, Tool-Recovery und Budgetprüfung bleibt maßgeblich.

## Abnahme

- Überbudget-Verläufe behalten einen früheren Nutzerauftrag und Beleg eines früheren Tools im verdichteten Kontext.
- Inhalte erscheinen als Daten, nicht als neue Anweisungen.
- Neueste Frage, Recovery-Belege und Budgetgrenze bleiben erfüllt.
- Ohne Kürzung wird kein Verdichtungstext ergänzt.
- Projekt- und Agent-Regressionen bestehen.
