# RAM Monitoring — Livebeleg

## Geltungsbereich

Dieser Nachweis betrifft den Masterplanpunkt **Performance > RAM Monitoring**
(„RAM-Verbrauch und Speicherdruck pro Worker überwachen“). Erfasst werden
Prozess-RSS, maxima pro Worker und der System-Speicherdruck. Nicht Teil dieses
Punkts sind Cacheabbau und kontrollierter Abbruch laufender Jobs; diese bleiben
unter `Memory Pressure Handling` offen.

## Umgebung

- Backend-Quellstand in `C:\Users\Gstv\Documents\Default Project\codepilot\backend`
- `psutil` für `virtual_memory()` und Prozess-RSS
- Workspace mit 12 synthetischen `.md`-Dateien unter
  `%TEMP%\infliction-ram-live-*`
- Skript: `%TEMP%\opencode\verify_ram_monitoring.py`
- Druckschwellen: Warnung 80 %, kritisch 92 %
  (`INFLICTION_RAM_PRESSURE_WARNING_PERCENT`,
  `INFLICTION_RAM_PRESSURE_CRITICAL_PERCENT`)

## Vorgehen

1. Echten Hintergrund-Vektorindexjob über
   `_BackgroundVectorIndexJobs` starten und während des Laufs
   `WORKER_MEMORY_MONITOR.status()` abfragen.
2. Einen echten Python-Kindprozess mit 128 MiB Belegung starten, als
   Infliction-Prozess registrieren und `process_tool(action="monitor")` aufrufen.
3. Beide Worker beenden und den Endpoint-Handler
   `server.worker_memory_status()` aufrufen.
4. Prüfen, dass Spitzenwerte, Sample-Anzahlen und Systemdruck konsistent
   zurückgegeben werden.

## Liveausgabe

```json
{
  "api_status": {
    "active_workers": 0,
    "finished_workers": 2,
    "system": {
      "available": true,
      "available_bytes": 15657750528,
      "critical_percent": 92,
      "level": "normal",
      "lowest_available_bytes": 15657750528,
      "measured_at": 1796047744.4314547,
      "measurement_error": "",
      "peak_used_percent": 54.3,
      "total_bytes": 34282184704,
      "used_percent": 54.3,
      "warning_percent": 80
    },
    "workers": [
      {
        "kind": "process",
        "peak_rss_bytes": 149778432,
        "shared_process": false,
        "state": "finished",
        "worker_id": "process:26604"
      },
      {
        "kind": "vector-index",
        "peak_rss_bytes": 103178240,
        "shared_process": true,
        "state": "finished",
        "worker_id": "vector-index:IDX-f4f92bb5bafe"
      }
    ]
  },
  "process_worker": {
    "complete": true,
    "kind": "process",
    "peak_rss_bytes": 149778432,
    "pid": 26604,
    "rss_bytes": 149778432,
    "sample_count": 1
  },
  "vector_index_worker": {
    "job_id": "IDX-f4f92bb5bafe",
    "observed_samples_during_run": 2,
    "peak_rss_bytes": 103178240,
    "pressure_level_during_run": "normal",
    "rss_bytes": 103178240,
    "sample_count": 26,
    "shared_process": true,
    "state": "succeeded"
  }
}
PASS
ROOT C:\Users\Gstv\AppData\Local\Temp\infliction-ram-live-qmsbcpfp
```

## Auswertung

- Der Hintergrundindex lief erfolgreich durch und wurde 26-mal gemessen; die
  RSS-Spitze lag bei 103.178.240 Byte. Zwei Samples wurden während des Laufs
  direkt aus dem Status beobachtet.
- Der echte Kindprozess lieferte eine vollständige Prozessbaummessung mit
  149.778.432 Byte RSS-Spitze; der Wert stammt nicht aus einem Mock.
- Der Systemdruck wurde aus 34.282.184.704 Byte Gesamt-RAM und
  15.657.750.528 Byte freiem RAM berechnet: 54,3 % Belegung, Stufe `normal`.
- Der Handler `/api/worker-memory/status` lieferte nach Abschluss beide Worker
  als `finished` mit ihren Spitzenwerten; aktive Worker waren keine mehr
  vorhanden.
- Geplante Agentenläufe werden über denselben Monitor registriert und bei
  `final`/`error` sowie im `finally`-Block gemessen. Diese Verknüpfung ist
  per Regression belegt, aber nicht mit einem echten Modelllauf live
  nachgewiesen.

## Grenzen

- In-Process-Worker (Vektorindex, Agentenläufe) teilen sich den RSS des
  Backendprozesses. Sie werden deshalb als `shared_process: true` markiert;
  eine/threadgenaue Speicherzuordnung wird nicht behauptet.
- Die Spitzenwerte sind Maxima der Messpunkte. Sehr kurze Ausschläge zwischen
  zwei Samples können übersehen werden.
- `process_tool(action="monitor")` liefert weiterhin nur bei Passing der
  Prozessidentitäts- und Besitzerprüfung einen Wert. Ohne `psutil` bleibt die
  Messung als nicht verfügbar markiert.
- Auf den Druck reagiert dieser Punkt nur mit Anzeige und Protokollierung.
  Cacheabbau, Verschieben oder Abbrechen bereits laufender Arbeiten bleibt bei
  `Memory Pressure Handling` offen.

## Regressionen

- `test_register_sample_and_finish_track_per_worker_rss_and_peaks`
- `test_pressure_levels_use_configured_thresholds_and_keep_extremes`
- `test_external_record_updates_process_worker_without_remasuring`
- `test_missing_psutil_reports_measurement_unavailable`
- `test_registry_is_bounded_and_rejects_invalid_identifiers`
- `test_background_vector_index_exposes_worker_memory_samples`
- `test_scheduled_dispatch_exposes_agent_worker_memory_samples`
- `test_process_monitor_reports_cpu_memory_and_runtime_per_job`
- Renderer-Test „platform panel shows worker RAM peaks and memory pressure“
- Vollständige Backend-Suite: 2.354 bestanden, 1 übersprungen, 704 Subtests, Exit 0
- Vollständige Frontend-Suite: 184/184 bestanden

## Build und Auslieferung

- `npm run dist` endete mit Exit 0; der eingebettete Backend-Onefile-Bestand
  bestand `--infliction-smoke-test --port 19948` mit „Infliction backend smoke
  test passed.“
- `frontend/release/infliction.exe` und `C:\Users\Gstv\Desktop\infliction.exe`
  haben denselben SHA-256:
  `4451D09339F39378CE443777B72289F03BE5CF5A907AB7ACFA8EFCFD6AF9298D`.
  PyInstaller meldete weiterhin nur optionale Import-/API-Set-Warnungen
  (`pycparser.lextab/yacctab`, `scipy.special._cdflib`, `winpty/OpenConsole.exe`).
