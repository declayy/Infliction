# Prompt-Cache-Live-Matrix (30.11.2026)

## Ziel und Umgebung

Die Matrix belegt nicht nur, dass llama.cpp einen Promptcache besitzt, sondern dass Infliction ihn **beobachtet, begrenzt und nachvollziehbar an einen Runtime-Scope bindet**.

- Runtime: `E:\Models\llama.cpp\b12801\llama-server.exe` (`--help` geprüft: `--cache-prompt`, `--cache-reuse`, `--metrics`, `--slots`, `--slot-save-path`, `id_slot`)
- Kleines Modell: `E:\Models\Qwen3-Reranker-0.6B\qwen3-reranker-0.6b-q8_0.gguf`
- Zweites Modell mit anderem Chat-Template: `E:\Models\Qwythos-9B-v2\Qwythos-9B-v2-Q4_K_M.gguf`
- Startparameter je Phase: `--ctx-size` wie unten, `--n-gpu-layers 0`, `--threads 4`, `--cache-reuse 64`, `--metrics`, `--slots`, `--slot-save-path <Phasenverzeichnis>`
- Trefferzähler: `usage.prompt_tokens_details.cached_tokens` aus `/v1/chat/completions`; deckungsgleich mit `timings.cache_n`. Kumulativ additionally `llamacpp:prompt_tokens_cached_total` aus `/metrics`.
- Skript: `C:\Users\Gstv\AppData\Local\Temp\opencode\verify_prompt_cache_matrix.py` (Ende mit `PASS`, danach `STOP {"stopped": true, "running": false}`)

## Messergebnisse

| Phase / Eingriff | Beobachtung | Interpretation |
| --- | --- | --- |
| Identischer Prompt, `id_slot=0`, Kontext 1024, Qwen3 | erster Aufruf `cached_tokens=0`, zweiter `cached_tokens=12` | Der gemeinsame Präfix desselben Slots wird tatsächlich wiederverwendet. |
| Geänderter Prompt auf demselben Slot | `cached_tokens=8` bei `prompt_tokens=17` | Nur der unveränderte Präfix wird übernommen; der geänderte Suffix wird neu berechnet. Keine fälschliche Volltreffer-Meldung. |
| Identischer Prompt auf `id_slot=1` | `cached_tokens=0` | Cache ist an den Slot gebunden; ein anderer Slot startet kalt. Die projektbezogene Slotwahl in `/api/chat` verhindert unbeabsichtigte Cross-Chat-Treffer. |
| `POST /slots/0?action=save` | `n_saved=16` | Der KV-Zustand wird vollständig persistiert. |
| `POST /slots/0?action=erase` | `n_erased=16`; danach identischer Prompt `cached_tokens=0` | Der alte Cache ist wirklich verworfen, nicht nur ausgeblendet. |
| `POST /slots/0?action=restore` | `n_restored=16`; danach identischer Prompt `cached_tokens=12` | Die persistierte Präfix-KV wird wieder wirksam. |
| Neustart mit Kontext 2048, gleiches Modell | erster Aufruf `cached_tokens=0`, zweiter `12`; Scope `e65c96ea…` statt `30da4982…` | Kontextwechsel erzeugt neue Scope-ID und kalten Cache; `model_sha256` bleibt identisch. |
| Neustart mit Qwythos Q4, Kontext 1024 | erster Aufruf `cached_tokens=0`, zweiter `41`; Scope `5390ddcb…`, `model_sha256` und `template_sha256` anders als bei Qwen3 | Modell-/Templatewechsel erzeugt neue Scope-ID und kalten Cache. |

## Scope- und Hashbelege

- Qwen3, Kontext 1024: `scope=30da4982ff624a0338ff7d1bfafbfd25ed3ee0ec53f0dc54fac003da62fed6bf`, `model_sha256=22c9979ce4fbcdc5acdc310c6641c32797eff1aa980b8f7a2db8a8ea23429a48`, `template_sha256=87a2728cb8dc9fe424d624542f6060ec05a1d285ebbec578bb078900e33396b5`.
- Qwen3, Kontext 2048: `scope=e65c96ea7bb19978cf74711572e388a50186e13ef70ba36b41a8fed332e8b253`, gleicher Modell- und Template-Hash.
- Qwythos Q4: `scope=5390ddcb0f9c6a1efe196fc4157efac2f96cd90424714ba99c8daeb70cdbd4db`, `model_sha256=c0a588704f422b713eca29b2c1f192ae6f69aea3f9e7cb64f9ecdb76ff7a85f4`, `template_sha256=2dda373b9705a692af9a9b65cd402d597ff87b9e917d0e737510bc5f75d74529`.
- In allen drei Phasen stimmte der im Runtime-Status gemeldete `model_sha256` mit dem unabhängig berechneten SHA-256 der Datei überein (`model_hash_matches_file=true`).
- Die vollständigen SHA-256-Werte von Server, Modell und optionalem Projektor gehen in den Scope-Fingerprint ein. Der Hash wird bei unveränderter Dateiidentität (Pfad, Größe, mtime, ctime) aus einem validierten Cache übernommen; jede Identitätsänderung erzwingt vor dem Serverstart einen neuen vollständigen Dateihash. Das verhindert eine mehrstündige Neuberechnung großer GGUFs bei jedem Start, ohne den Scope nur an Metadaten zu binden.

## Abgrenzung

- Die Zähler sind echte llama.cpp-Werte, keine Infliction-Schätzung. `cache_n`/`cached_tokens` gelten pro Antwort; `/metrics` ist kumulativ und darf nicht einem einzelnen Chat zugeordnet werden.
- Die Matrix wurde lokal und autorisiert mit CPU-Inferenz durchgeführt. Kein Remote-Provider, kein Anti-Cheat-, Tarn- oder Prozessmanipulationspfad ist beteiligt.
- Ein vollständiger Desktop-Chat-E2E-Lauf mit dieser Matrix bleibt separat offen. Der aus dem finalen Stand gebaute Portable-Build startete isoliert im Hintergrund und wurde kontrolliert beendet; SHA-256 `36CD1AEBA7D265645A0D2A87851F773E88AD19BA93C62D37D6F12FF79C67F4D5` stimmt zwischen `frontend\release\infliction.exe` und `C:\Users\Gstv\Desktop\infliction.exe` überein.
- Ein bewusst mtime/ctime-erhaltender Inhaltsaustausch einer Datei würde vom Identitäts-Cache erst beim nächsten Identitätswechsel erkannt. Für den hier geprüften lokalen Runtime-Scope ist das eine dokumentierte Latenz-/Integritätsabwägung, kein Authentifizierungs- oder Sicherheitsmechanismus.
