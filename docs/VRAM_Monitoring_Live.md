# VRAM Monitoring — Livebeleg

## Geltungsbereich

Dieser Nachweis betrifft den Masterplanpunkt **Performance > VRAM Monitoring**
(„VRAM-Belegung und Spitzenwerte pro Modelllauf messen“). Der gleich benannte
UI-Punkt („GPU-Speicherverbrauch und verfügbare Reserve live anzeigen“) bleibt
getrennt offen: die Reserve wird bereits als Konfigurationswert angezeigt, aber
die aktuelle Prozess-VRAM-Belegung erscheint dort noch nicht als Livefeld.

## Umgebung

- Server: `E:\Models\llama.cpp\b12801\llama-server.exe`
- Modell: `E:\Models\Qwythos-9B-v2\Qwythos-9B-v2-Q4_K_M.gguf`
- GPU: NVIDIA GeForce RTX 3060, 12.288 MiB (8.244 MiB frei laut `nvidia-smi`)
- Runtime-Parameter: `gpu_layers=35`, `context=2048`, danach `context=4096`,
  `threads=4`, `cache_reuse=64`, Port `19946`
- Messung: `nvidia-smi --query-compute-apps=pid,used_gpu_memory`,
  `psutil.Process(pid).memory_info().rss` und `llama_kv_cache`-Logzeilen
- Skript: `%TEMP%\opencode\verify_resource_peaks.py`

## Vorgehen

1. Runtime starten und bestätigen, dass der Startstatus noch keine
   `resource_peaks` enthält.
2. Zwei echte Chatrequests über `OpenAICompatibleClient.stream_chat` mit
   `id_slot=0` ausführen.
3. Aktuelle Belegung und Spitzenwerte aus `resource_usage()` und `status()`
   auslesen; die Spitzenwerte müssen in den Provider-Metriken auftauchen.
4. Runtime stoppen und prüfen, dass die Spitzenwerte des abgeschlossenen
   Modelllaufs erhalten bleiben.
5. Mit neuem Kontext erneut starten und prüfen, dass die alten Spitzenwerte
   nicht in den neuen Lauf übernommen werden.

## Liveausgabe

```json
{
  "after_stop": {
    "retained_peaks": {
      "kv_cache_bytes": 67108864,
      "process_memory_bytes": 5991919616,
      "process_vram_bytes": 5669617664
    },
    "running": false
  },
  "phase1": {
    "context": 2048,
    "current_kv_bytes": 67108864,
    "current_ram_bytes": 5991919616,
    "current_vram_bytes": 5669617664,
    "gpu_layers": 35,
    "model_sha256": "c0a588704f422b713eca29b2c1f192ae6f69aea3f9e7cb64f9ecdb76ff7a85f4",
    "peak_kv_bytes": 67108864,
    "peak_ram_bytes": 5991919616,
    "peak_vram_bytes": 5669617664,
    "provider_peak_kv_bytes": 67108864,
    "provider_peak_ram_bytes": 5991915520,
    "provider_peak_vram_bytes": 5669617664,
    "scope": "fc38f4be536c187d226cbe32c892877044208c8289ebc5cd8d021a88473a2c0c",
    "status_peaks": {
      "kv_cache_bytes": 67108864,
      "process_memory_bytes": 5991919616,
      "process_vram_bytes": 5669617664
    }
  },
  "phase2_after_restart": {
    "context": 4096,
    "current_kv_bytes": 134217728,
    "current_ram_bytes": 5710471168,
    "current_vram_bytes": 5736730624,
    "peak_kv_bytes": 134217728,
    "peak_ram_bytes": 5710471168,
    "peak_vram_bytes": 5736730624,
    "scope": "1ea4e0f44d096e88abc4a12b7e41566dbfa5e72db314a3abd15b0034301d929f"
  }
}
PASS
STOP {"stopped": true, "running": false, "resource_peaks": {"process_memory_bytes": 5710471168, "process_vram_bytes": 5736730624, "kv_cache_bytes": 134217728}}
```

## Auswertung

- Die echte Prozess-VRAM-Belegung wurde mit 5.669.617.664 Byte gemessen; der
  Spitzenwert liegt nicht darunter und stammt aus derselben Runtime-Instanz.
- Die KV-Belegung stieg im zweiten Lauf von 64 MiB auf 128 MiB, weil der Kontext
  von 2.048 auf 4.096 verdoppelt wurde. Die Spitzenwerte wurden mit dem Start
  zurückgesetzt und entsprachen im ersten Sample genau der neuen Belegung.
- Nach dem Stop blieben die Spitzenwerte im Status sichtbar; der neue Scope
  und das neue Sample belegen keine Übernahme in den Folgelauf.
- Die Provider-Metriken tragen `peak_process_memory_bytes`,
  `peak_process_vram_bytes` und `peak_kv_cache_bytes`. Damit erreichen die Werte
  Modelltrace, Run-Ledger und UI, sofern der echte Server dieselbe globale
  Runtime-Instanz verwendet.

## Grenze

Die Spitzenwerte sind Maximumwerte der durchgeführten Messungen, d. h. der
Provider-Messpunkte am Ende einer Modellrunde und zusätzlicher
`resource_usage()`-Aufrufe. Ein sehr kurzer Peak mitten in der Generierung, der
vor der nächsten Messung wieder verschwindet, wird nicht erfasst. Die Messung
ist außerdem best-effort: ohne `nvidia-smi` und ohne Windows-GPU-Zähler bleibt
`process_vram_bytes` undefiniert, während RAM- und KV-Werte weiterhin
erschein können.

## Regressionen

- `test_resource_usage_tracks_peak_memory_and_vram_for_the_runtime`
- `test_resource_usage_tracks_kv_cache_peak_when_allocation_shrinks`
- `test_resource_peaks_are_reset_on_start_and_retained_after_stop`
- `test_llama_cpp_stream_requests_and_emits_usage_metrics`
- `test_run_ledger_persists_finite_model_metrics_and_drops_invalid_numbers`
- Renderer-Tests für Modelltrace und laufenden/gestoppten Runtime-Status
- Vollständige Backend-Suite: 2.347 bestanden, 1 übersprungen, 704 Subtests, Exit 0
- Vollständige Frontend-Suite: 183/183 bestanden

## Build und Auslieferung

- `npm run dist` endete mit Exit 0; der eingebettete Backend-Onefile-Bestand
  bestand `--infliction-smoke-test --port 19947` mit „Infliction backend smoke
  test passed.“
- Portable-EXE `frontend/release/infliction.exe`: SHA-256
  `84D2B0831106D71F5F16DE67611632013F97786D12D7985417A4B8FEDFCC55A9`.
  PyInstaller meldete weiterhin nur optionale Import-/API-Set-Warnungen
  (`pycparser.lextab/yacctab`, `scipy.special._cdflib`, `winpty/OpenConsole.exe`).
- `C:\Users\Gstv\Desktop\infliction.exe` wurde nach dem Build ersetzt; der
  SHA-256 stimmt mit dem Portable-Artefakt überein
  (`84D2B0831106D71F5F16DE67611632013F97786D12D7985417A4B8FEDFCC55A9`).
  Während des Ersetzens lief kein Infliction-Prozess.
