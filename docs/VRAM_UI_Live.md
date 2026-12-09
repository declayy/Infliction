# VRAM UI Live — Reserve und GPU-Belegung

## Geltungsbereich

Dieser Nachweis betrifft den Masterplanpunkt **UI > VRAM Monitoring**
(„GPU-Speicherverbrauch und verfügbare Reserve live anzeigen“). Er ergänzt den
bereits verifizierten Performance-Punkt `VRAM Monitoring` (Spitzenwerte pro
Modelllauf) um eine Live-Anzeige im Runtime-Status.

## Implementierung

- `backend/llama_cpp_runtime.py`: `_parse_gpu_memory_csv()` und
  `_query_gpu_memory_snapshot()` lesen `nvidia-smi --query-gpu=memory.total,memory.used,memory.free`
  best-effort und cachen das Ergebnis kurz (1,5 s) für UI-Polls.
- `LlamaCppRuntime.status(include_gpu_memory=True)` liefert bei laufender Runtime
  ein `gpu_memory`-Objekt mit `total_bytes`, `used_bytes`, `free_bytes`,
  `source`, `reserve_target_bytes` und `reserve_headroom_bytes`.
- `backend/server.py`: `/api/llama-cpp/status` ruft den Status mit
  `include_gpu_memory=True` ab.
- `frontend/renderer/app.js`: `formatGpuMemoryStatus()` zeigt im
  llama.cpp-Status „GPU-Speicher belegt/frei“, Reserve-Ziel und Reserve-Puffer
  bzw. Unterschreitung. `loadLlamaCppStatus()` wird beim Settings-Panel alle
  5 Sekunden aktualisiert.

## Livebeleg

Direkte Abfrage auf dem Host am 2026-11-30:

```text
nvidia-smi --query-gpu=index,name,memory.total,memory.used,memory.free --format=csv,noheader,nounits
0, NVIDIA GeForce RTX 3060, 12288, 3798, 8316
```

Runtime-Snapshot über dieselbe Parserfunktion:

```python
{'total_bytes': 12884901888, 'used_bytes': 4300210176, 'free_bytes': 8402239488, 'source': 'nvidia-smi'}
```

Die Werte zeigen Gesamtbelegung, freien Speicher und daraus abgeleiteten
Reserve-Puffer. Der Snapshot ist best-effort; ohne `nvidia-smi` oder ohne
laufende Runtime wird kein `gpu_memory`-Feld behauptet.

## Regressionen

- `test_parse_gpu_memory_csv_reads_total_used_and_free_bytes`
- `test_parse_gpu_memory_csv_rejects_incomplete_output`
- `test_status_can_include_live_gpu_reserve`
- `test_status_omits_gpu_memory_when_query_fails`
- `backend/tests/test_server_api.py` prüft `include_gpu_memory=True` auf dem
  Status-Endpunkt.
- Renderer: „llama.cpp status shows live GPU memory and available reserve“.

## Build und Auslieferung

- `npm run dist` endete mit Exit 0; der eingebettete Backend-Onefile bestand
  `--infliction-smoke-test --port 19949` mit „Infliction backend smoke test
  passed.“
- `frontend/release/infliction.exe` und `C:\Users\Gstv\Desktop\infliction.exe`
  haben denselben SHA-256:
  `C1D9E06FBC1BC9AECA9893D3EFF1D107B1D6CBB5176A6C3E766E5B2E5E832BB8`.
  PyInstaller meldete weiterhin nur optionale Import-/API-Set-Warnungen.

## Grenzen

- Die Anzeige erscheint im llama.cpp-Runtime-Status (Einstellungen) und wird
  während geöffnetem Settings-Panel periodisch aktualisiert; es ist keine
  separate immer sichtbare VRAM-Gauge im Chat.
- Die Messung ist hostbezogen über `nvidia-smi`. Auf Systemen ohne diesen
  Zähler oder ohne laufende llama.cpp-Runtime bleibt die Anzeige aus, statt
  falsche Werte zu zeigen.
- Reserve-Puffer ist `free_bytes - reserve_target_bytes`; er bewertet nicht, ob
  andere Prozesse unmittelbar zusätzlichen Speicher allozieren.
