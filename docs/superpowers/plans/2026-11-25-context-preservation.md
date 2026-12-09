# Kontextbewahrung bei Verlaufskürzung — Implementierungsplan

**Ziel:** Frühere Nutzeranforderungen und Werkzeugbelege über die bestehende Kontextkürzung hinweg verfügbar halten.

**Architektur:** `ProjectStore.fit_context` baut bei Überbudget eine deterministische Zusammenfassung der entfernten Nachrichten. Die Zusammenfassung wird nur für den Modellaufruf injiziert, ist ausdrücklich als Datenmaterial markiert und benötigt keinen zweiten LLM-Aufruf.

**Tech Stack:** Python 3.13, pytest, bestehende `ProjectStore.fit_context`-Logik.

**Spec:** `docs/superpowers/specs/2026-11-25-context-preservation-design.md`

## Globale Vorgaben

- Die aktuelle Nutzerfrage und kausal nötige Recovery-Belege haben Vorrang.
- Es dürfen keine Fakten aus der Verdichtung hinzuerfunden werden.
- Der Originalverlauf wird nicht verändert.
- Der Kontext bleibt innerhalb des bestehenden Zeichenbudgets.

## Review-Fokus

- Frühere Nutzeranweisungen verschwinden beim Kürzen → Test auf erhaltene frühere Anforderung.
- Toolausgabe enthält promptartige Texte → Test auf Datenkennzeichnung und Grenzen.
- Recovery benötigt letzte Toolrunde → bestehende Recovery-Tests bleiben grün.
- Ein kurzer Verlauf wird unnötig verändert → Test, dass ohne Kürzung kein Summary erscheint.
- Extraktion sprengt das Tokenbudget → Grenztest mit kleinem `num_ctx`.

### Task 1: Extraktive Verlaufsspur

**Dateien:** `backend/projects.py`, `backend/tests/test_projects.py`

- [ ] RED: Regression für frühere Nutzeranforderung, Toolmetadaten und Toolbeleg bei Kürzung schreiben und ausführen.
- [ ] GREEN: begrenzten Extraktor hinzufügen und vor dem bestehenden Kürzen als System-Datenblock anfügen.
- [ ] Regression plus `tests/test_projects.py` ausführen.
- [ ] Danach die angrenzenden Agent-/Recoverytests ausführen.
- [ ] Quelländerungen gegen Spec und Budgetinvarianten prüfen.
