# Memory Pressure Handling — Livebeleg

## Geltungsbereich

Dieser Nachweis betrifft den Masterplanpunkt **Performance > Memory Pressure Handling**
(„Bei Speicherdruck Cache reduzieren, Jobs verschieben oder kontrolliert abbrechen“).
Er baut auf dem verifizierten `RAM Monitoring` auf und ergänzt die bislang nur
vor dem Scheduler-Claim vorhandene Ressourcenprüfung um eine echte Reaktion
auf laufende Arbeit.

## Implementierung

- `backend/worker_memory_monitor.py` registriert Druckreaktionen und ruft sie
  bei einem Levelwechsel (`warning`/`critical`) oder nach Ablauf der
  Abkühlfrist auf. Standard: 30 s, konfigurierbar über
  `INFLICTION_RAM_PRESSURE_COOLDOWN_SECONDS`. Die Ausführung liegt außerhalb
  des Monitor-Locks, damit Handler ihrerseits Caches und Jobmanager sperren
  können. Jede Maßnahme wird als `pressure_action` im Status gespeichert.
- `backend/memory_pressure.py` übersetzt den Druck in zwei begrenzte Maßnahmen:
  bei `warning` und `critical` wird der Tool-Result-Cache und der RAM-LRU der
  lokalen Embeddings geleert; bei `critical` zusätzlich nicht-kritische
  Hintergrundindexjobs kooperativ abgebrochen. `critical`-Jobs bleiben
  unangetastet. Fremdprozesse werden nicht beendet.
- `backend/platform_orchestration.py` liefert
  `clear_runtime_embedding_cache()` und
  `_BackgroundVectorIndexJobs.cancel_for_memory_pressure()`. Abgebrochene Jobs
  tragen `cancel_reason = "memory_pressure"`; laufende Runner bekommen nur das
  vorhandene `cancel_event` gesetzt und beenden sich an ihrer nächsten
  Prüfstelle.
- `backend/server.py` installiert den Handler beim Serverstart und bietet
  `POST /api/memory-pressure/handle` für eine manuell auslösbare,
  protokollierte Reaktion. `/api/worker-memory/status` liefert
  `pressure_actions` und `pressure_handling`.
- `frontend/renderer/app.js` zeigt im Plattformpanel die letzten Druckreaktionen
  samt Detailtext an.

## TDD-Nachweis

Zuerst rot:

- `ModuleNotFoundError: No module named 'memory_pressure'`
  (`backend/tests/test_memory_pressure.py`).
- `AttributeError: '_BackgroundVectorIndexJobs' object has no attribute
  'cancel_for_memory_pressure'`
  (`test_vector_index_memory_pressure_cancels_noncritical_jobs_and_keeps_critical`).
- Renderer: `renderer state did not settle before timeout` für
  „platform panel shows memory pressure handling actions“.

Danach gezielt grün: 5 Backend-Tests (Druckreaktion, Levelwechsel, Jobschutz),
1 Server-Endpoint-Test und der Renderer-Test.

## Livebeleg

Ausführung am 2026-11-30 mit echter `psutil`-Messung, echten Cache-Objekten
und echtem Hintergrundjob-Manager. Der kritische Zustand wurde durch
bewusst niedrige Schwellen simuliert
(`INFLICTION_RAM_PRESSURE_WARNING_PERCENT=1`,
`INFLICTION_RAM_PRESSURE_CRITICAL_PERCENT=2`); die gemessenen 47,2 % RAM-Belegung
stammen von echtem Host-Speicher, nicht aus einem Fake:

```json
{
  "system": {
    "available": true,
    "used_percent": 47.2,
    "level": "critical",
    "warning_percent": 1,
    "critical_percent": 2
  },
  "tool_cache_before": {"entries": 1, "bytes": 512},
  "tool_cache_after": {"entries": 0, "bytes": 0},
  "embedding_cache_before": {"entries": 1, "bytes": 4096},
  "embedding_cache_after": {"entries": 0, "bytes": 0},
  "cancelled_jobs": ["IDX-9e2cbac31119", "IDX-838af83b3a29"],
  "kept_jobs": ["IDX-f0f113dd2665"]
}
```

Protokollierte Aktionen:

```text
tool_result_cache_cleared: 1 Einträge, 512 Byte freigegeben
runtime_embedding_cache_cleared: 1 Einträge, 4096 Byte freigegeben
vector_index_jobs_cancelled: 2 nicht-kritische Jobs abgebrochen
  (IDX-9e2cbac31119, IDX-838af83b3a29); 1 kritische Jobs behalten
```

Job-Endzustände:

```text
IDX-9e2cbac31119 · normal   · cancelled · cancel_reason=memory_pressure
IDX-838af83b3a29 · low      · cancelled · cancel_reason=memory_pressure
IDX-f0f113dd2665 · critical · succeeded · cancel_reason=""
```

Das Skript liegt unter `C:\Users\Gstv\AppData\Local\Temp\opencode\memory_pressure_live.py`,
die vollständige Ausgabe unter
`C:\Users\Gstv\AppData\Local\Temp\opencode\memory_pressure_live.txt`.

## Vollsuiten

- Backend: **2.364 bestanden, 1 übersprungen, 704 Subtests, Exit 0**
  (`backend_full_pressure_final.txt`).
- Frontend: **186/186 bestanden, Exit 0**
  (`frontend_full_pressure.txt`).

## Grenzen

- Die kritische Lage wurde über niedrige Schwellen simuliert. Es wurde kein
  echter RAM-Engpass auf dem Host erzeugt und kein fremder Prozess beendet.
- Der kooperative Abbruch setzt nur das `cancel_event` eigener Indexjobs. Ein
  Runner ohne Prüfstelle würde erst nach seinem regulären Ende reagieren.
- `critical`-Jobs werden bewusst verschont; das entspricht der expliziten
  Priorisierung, schützt aber nicht vor selbst verursachtem Speicherbedarf
  dieses Jobs.
- Der persistente Vektor-Embedding-Cache im Projektzustand wird nicht gelöscht;
  freigegeben wird der RAM-LRU (`_VECTOR_RUNTIME_EMBEDDING_CACHE`) und der
  Tool-Result-Cache.
- Nach einer Reaktion gilt eine Abkühlfrist (Standard 30 s), damit ein
  anhaltender Druck nicht bei jedem Sample neue Caches leert.
