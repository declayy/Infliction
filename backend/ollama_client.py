"""Streaming-Client fuer Ollama (OpenAI-kompatibel) mit Thinking-Unterstuetzung.

Trennt Reasoning-Streams (thinking) von der sichtbaren Antwort, weil
qwen3 das Reasoning als eigenes Feld liefert.
"""
from __future__ import annotations

import asyncio
import json
import hashlib
import math
import os
import re
import shlex
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from vision import is_local_runtime

DEFAULT_OLLAMA = "http://127.0.0.1:11434"
OLLAMA_KEEP_ALIVE_OPTIONS = ("5m", "10m", "30m")
DEFAULT_OLLAMA_KEEP_ALIVE = "10m"
_TEMPLATE_END_MARKERS = re.compile(
    r"<\|(?:endoftext|end_of_text|fim_suffix|im_end|eot_id|end_of_turn|eos)\|>"
    r"|</s>|<end_of_turn>"
)


def _template_supports_tools(template: str) -> bool:
    """Detect tool-list references in active Go- or Jinja-style template actions."""
    cursor = 0
    markers = ("{{", "{%", "{#")
    while True:
        starts = [template.find(marker, cursor) for marker in markers]
        starts = [start for start in starts if start >= 0]
        if not starts:
            return False
        start = min(starts)
        opener = template[start:start + 2]
        cursor = start + 2
        if opener == "{#":
            end = template.find("#}", cursor)
            if end < 0:
                return False
            cursor = end + 2
            continue
        action: list[str] = []
        quote: str | None = None
        escaped = False
        while cursor < len(template):
            char = template[cursor]
            if quote is not None:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
                cursor += 1
                continue
            if template.startswith("/*", cursor):
                end = template.find("*/", cursor + 2)
                if end < 0:
                    return False
                cursor = end + 2
                continue
            if char in {'"', "'", "`"}:
                quote = char
                cursor += 1
                continue
            closer = "}}" if opener == "{{" else "%}"
            if template.startswith(closer, cursor):
                if re.search(r"(?<![\w])(?:\.tools|tools)\b", "".join(action), re.IGNORECASE):
                    return True
                cursor += len(closer)
                break
            action.append(char)
            cursor += 1
        else:
            return False


def _ollama_chat_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    names_by_id: dict[str, str] = {}
    for message in messages:
        item = dict(message)
        if item.get("role") == "assistant" and item.get("tool_calls"):
            calls = []
            for index, call in enumerate(item.get("tool_calls") or []):
                function = call.get("function") if isinstance(call, dict) else {}
                function = function if isinstance(function, dict) else {}
                name = str(function.get("name") or "")
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except (json.JSONDecodeError, TypeError):
                        arguments = {"_invalid_arguments": arguments}
                if not isinstance(arguments, dict):
                    arguments = {"_invalid_arguments": arguments} if arguments is not None else {}
                call_id = str(call.get("id") or "") if isinstance(call, dict) else ""
                if call_id and name:
                    names_by_id[call_id] = name
                calls.append({
                    "type": "function",
                    "function": {
                        "index": index,
                        "name": name,
                        "arguments": arguments,
                    },
                })
            item["tool_calls"] = calls
        elif item.get("role") == "tool":
            call_id = str(item.pop("tool_call_id", "") or "")
            tool_name = str(
                item.pop("tool_name", "") or item.pop("name", "")
                or names_by_id.get(call_id, "")
            )
            if tool_name:
                item["tool_name"] = tool_name
        normalized.append(item)
    return normalized


class OllamaError(Exception):
    pass


class OllamaClient:
    def __init__(
        self, base_url: str = DEFAULT_OLLAMA, timeout: float = 600.0, *,
        calibration_path: str | Path | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._model_metadata_cache: dict[
            str, tuple[
                float, int | None, set[str] | None, str | None,
                list[str] | None, dict[str, str] | None,
            ]
        ] = {}
        self._calibration_path = Path(calibration_path) if calibration_path else None
        self._calibration_lock = threading.RLock()
        self._model_digests: dict[str, str] = {}
        self._prompt_token_samples = self._load_prompt_token_samples()

    @staticmethod
    def _prompt_char_count(
        messages: list[dict[str, Any]], tools: list[dict] | None,
    ) -> int | None:
        total = 0
        for message in messages:
            if not isinstance(message, dict) or message.get("images"):
                return None
            content = message.get("content") or ""
            if not isinstance(content, str):
                return None
            total += len(content)
            try:
                for call in message.get("tool_calls") or []:
                    total += len(json.dumps(call, ensure_ascii=False))
            except (TypeError, ValueError):
                return None
        if tools:
            try:
                total += len(json.dumps(tools, ensure_ascii=False))
            except (TypeError, ValueError):
                return None
        return total

    def observe_prompt_tokens(
        self, model: str, messages: list[dict[str, Any]],
        tools: list[dict] | None, prompt_eval_count: int,
    ) -> None:
        """Calibrate a conservative per-model text budget from completed Ollama usage."""
        if type(prompt_eval_count) is not int or prompt_eval_count < 32:
            return
        char_count = self._prompt_char_count(messages, tools)
        if char_count is None or char_count < 200:
            return
        ratio = char_count / prompt_eval_count
        if not 0.5 <= ratio <= 20:
            return
        with self._calibration_lock:
            key = (self._calibration_model_key(str(model)), bool(tools))
            samples = self._prompt_token_samples.setdefault(key, [])
            samples.append(ratio)
            del samples[:-8]
            while len(self._prompt_token_samples) > 256:
                del self._prompt_token_samples[next(iter(self._prompt_token_samples))]
            self._save_prompt_token_samples()

    def context_char_budget_factor(self, model: str, *, has_tools: bool = False) -> float:
        from projects import CHAR_BUDGET_FACTOR, TOOL_CONTEXT_CHAR_BUDGET_FACTOR

        baseline = TOOL_CONTEXT_CHAR_BUDGET_FACTOR if has_tools else CHAR_BUDGET_FACTOR
        with self._calibration_lock:
            samples = list(self._prompt_token_samples.get(
                (self._calibration_model_key(str(model)), bool(has_tools)), (),
            ))
        if not samples:
            return baseline
        return max(0.5, min(baseline, min(samples) * 0.9))

    def _calibration_model_key(self, model: str) -> str:
        normalized = str(model).strip()
        digest = self._model_digests.get(normalized)
        identity = f"{normalized}\0{digest}" if digest else normalized
        return hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()

    def _load_prompt_token_samples(self) -> dict[tuple[str, bool], list[float]]:
        path = self._calibration_path
        if path is None:
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        if not isinstance(payload, dict) or payload.get("version") != 2:
            return {}
        entries = payload.get("entries")
        if not isinstance(entries, list):
            return {}
        samples: dict[tuple[str, bool], list[float]] = {}
        for entry in entries[:256]:
            if not isinstance(entry, dict):
                continue
            model_key = entry.get("model_sha256")
            has_tools = entry.get("has_tools")
            raw_samples = entry.get("ratios")
            if (not isinstance(model_key, str) or re.fullmatch(r"[0-9a-f]{64}", model_key) is None
                    or not isinstance(has_tools, bool) or not isinstance(raw_samples, list)):
                continue
            ratios: list[float] = []
            for value in raw_samples[-8:]:
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                try:
                    ratio = float(value)
                except (OverflowError, TypeError, ValueError):
                    continue
                if math.isfinite(ratio) and 0.5 <= ratio <= 20:
                    ratios.append(ratio)
            if ratios:
                samples[(model_key, has_tools)] = ratios
        return samples

    def _save_prompt_token_samples(self) -> None:
        path = self._calibration_path
        if path is None:
            return
        payload = {
            "version": 2,
            "entries": [
                {
                    "model_sha256": model,
                    "has_tools": has_tools,
                    "ratios": ratios[-8:],
                }
                for (model, has_tools), ratios in self._prompt_token_samples.items()
            ],
        }
        temp_path: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=path.parent,
                prefix=path.name + ".", suffix=".tmp", delete=False,
            ) as handle:
                temp_path = handle.name
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        except OSError:
            return
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def _client(self, *, timeout: float | httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, trust_env=not is_local_runtime(self.base_url))

    async def _model_metadata(
        self, model: str, *, required: str,
    ) -> tuple[
        int | None, set[str] | None, str | None,
        list[str] | None, dict[str, str] | None,
    ]:
        cached = self._model_metadata_cache.get(model)
        if cached:
            age = time.monotonic() - cached[0]
            context_ttl = 30 if cached[1] is not None else 10
            capabilities_ttl = 30 if cached[2] is not None else 10
            template_ttl = 30 if cached[3] is not None else 10
            stop_ttl = 30 if cached[4] is not None else 10
            ttl = {
                "context": context_ttl,
                "capabilities": capabilities_ttl,
                "template": template_ttl,
                "stops": stop_ttl,
            }[required]
            if age < ttl:
                return (
                    cached[1], set(cached[2]) if cached[2] is not None else None,
                    cached[3], list(cached[4]) if cached[4] is not None else None,
                    dict(cached[5]) if cached[5] is not None else None,
                )
        try:
            async with self._client(timeout=2.0) as client:
                response = await client.post(f"{self.base_url}/api/show", json={"model": model})
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError):
            result = (None, None, None, None, None)
            self._model_metadata_cache[model] = (time.monotonic(), *result)
            return result
        info = payload.get("model_info") if isinstance(payload, dict) else None
        limit = None
        if isinstance(info, dict):
            architecture = info.get("general.architecture")
            if isinstance(architecture, str) and architecture:
                candidate = info.get(f"{architecture}.context_length")
                if type(candidate) is int and 256 <= candidate <= 1048576:
                    limit = candidate
        raw_capabilities = payload.get("capabilities") if isinstance(payload, dict) else None
        capabilities = (
            {item.strip().lower() for item in raw_capabilities if item.strip()}
            if isinstance(raw_capabilities, list)
            and all(isinstance(item, str) for item in raw_capabilities)
            else None
        )
        raw_template = payload.get("template") if isinstance(payload, dict) else None
        template = raw_template if isinstance(raw_template, str) and raw_template.strip() else None
        template_metadata = None
        if isinstance(payload, dict):
            template_metadata = {
                key: value.strip()[:128]
                for key in ("renderer", "parser", "template_source")
                if isinstance((value := payload.get(key)), str) and value.strip()
            } or None
        parameters = payload.get("parameters") if isinstance(payload, dict) else None
        stop_sequences = self._parse_model_stop_sequences(parameters)
        if isinstance(raw_template, str) and raw_template:
            for marker in _TEMPLATE_END_MARKERS.findall(raw_template):
                if marker not in (stop_sequences or []):
                    stop_sequences = [*(stop_sequences or []), marker]
                if len(stop_sequences) >= 32:
                    break
        result = (limit, capabilities, template, stop_sequences, template_metadata)
        self._model_metadata_cache[model] = (time.monotonic(), *result)
        return (
            limit, set(capabilities) if capabilities is not None else None,
            template, list(stop_sequences) if stop_sequences is not None else None,
            dict(template_metadata) if template_metadata is not None else None,
        )

    @staticmethod
    def _parse_model_stop_sequences(parameters: Any) -> list[str] | None:
        if not isinstance(parameters, str):
            return None
        sequences: list[str] = []
        for line in parameters.splitlines():
            try:
                parts = shlex.split(line, posix=True)
            except ValueError:
                continue
            if (len(parts) != 2 or parts[0].casefold() != "stop"
                    or not parts[1] or len(parts[1]) > 4096):
                continue
            if parts[1] not in sequences:
                sequences.append(parts[1])
            if len(sequences) >= 32:
                break
        return sequences or None

    async def model_context_limit(self, model: str) -> int | None:
        limit, _, _, _, _ = await self._model_metadata(model, required="context")
        return limit

    async def model_capabilities(self, model: str) -> set[str] | None:
        """Return Ollama's advertised capabilities, or None when unavailable."""
        _, capabilities, _, _, _ = await self._model_metadata(model, required="capabilities")
        return capabilities

    async def model_template_info(self, model: str) -> dict[str, Any] | None:
        """Report whether Ollama's active chat renderer can serialize tool calls."""
        _, capabilities, template, _, metadata = await self._model_metadata(
            model, required="template",
        )
        source = (metadata or {}).get("template_source")
        active_sources = {
            "renderer_parser", "renderer", "parser", "harmony",
            "go_template", "gguf_chat_template",
        }
        source_known = source in {*active_sources, "none"}
        if template is None and not (source_known and source != "none"):
            return None
        if source == "none":
            supports_tools = False
        elif source in {"renderer_parser", "renderer", "parser", "harmony"}:
            supports_tools = capabilities is not None and "tools" in capabilities
        elif template is not None:
            supports_tools = _template_supports_tools(template)
        else:
            supports_tools = capabilities is not None and "tools" in capabilities
        fingerprint_payload = template or json.dumps(
            {"metadata": metadata, "capabilities": sorted(capabilities or set())},
            sort_keys=True, ensure_ascii=False,
        )
        return {
            "available": True,
            "supports_tools": supports_tools,
            "sha256": hashlib.sha256(fingerprint_payload.encode("utf-8")).hexdigest(),
            "source": source,
            "renderer": (metadata or {}).get("renderer"),
            "parser": (metadata or {}).get("parser"),
        }

    async def model_stop_sequences(self, model: str) -> list[str] | None:
        """Return the stop sequences configured for an installed Ollama model."""
        _, _, _, stop_sequences, _ = await self._model_metadata(model, required="stops")
        return stop_sequences

    def cached_model_stop_sequences(self, model: str) -> list[str] | None:
        cached = self._model_metadata_cache.get(str(model))
        if not cached:
            return None
        age = time.monotonic() - cached[0]
        ttl = 30 if cached[4] is not None else 10
        if age >= ttl:
            return None
        return list(cached[4]) if cached[4] is not None else None

    async def running_model_memory(self, model: str) -> dict[str, int] | None:
        if not is_local_runtime(self.base_url):
            return None
        try:
            async with self._client(timeout=0.25) as client:
                response = await client.get(f"{self.base_url}/api/ps")
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return None
        records = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(records, list):
            return None
        target = str(model or "").strip().casefold()
        for record in records:
            if not isinstance(record, dict):
                continue
            names = {
                str(record.get(key) or "").strip().casefold()
                for key in ("name", "model")
            }
            if target not in names:
                continue
            usage: dict[str, int] = {}
            for source, destination in (
                ("size", "model_size_bytes"),
                ("size_vram", "vram_size_bytes"),
                ("context_length", "context_length"),
            ):
                value = record.get(source)
                if type(value) is int and value >= 0:
                    usage[destination] = value
            return usage or None
        return None

    async def unload_running_model(self, model: str) -> bool:
        """Unload a resident local model and confirm it left the runtime."""
        if not is_local_runtime(self.base_url):
            return False
        target = str(model or "").strip().casefold()
        if not target:
            return False
        try:
            async with self._client(timeout=1.0) as client:
                response = await client.get(f"{self.base_url}/api/ps")
                response.raise_for_status()
                payload = response.json()
                records = payload.get("models") if isinstance(payload, dict) else None
                if not isinstance(records, list):
                    return False
                running = any(
                    isinstance(record, dict)
                    and target in {
                        str(record.get(key) or "").strip().casefold()
                        for key in ("name", "model")
                    }
                    for record in records
                )
                if not running:
                    return False
                response = await client.post(
                    f"{self.base_url}/api/generate",
                    json={"model": model, "prompt": "", "stream": False, "keep_alive": 0},
                )
                response.raise_for_status()
                deadline = time.monotonic() + 2.0
                while True:
                    response = await client.get(f"{self.base_url}/api/ps")
                    response.raise_for_status()
                    payload = response.json()
                    records = payload.get("models") if isinstance(payload, dict) else None
                    if not isinstance(records, list):
                        return False
                    still_running = any(
                        isinstance(record, dict)
                        and target in {
                            str(record.get(key) or "").strip().casefold()
                            for key in ("name", "model")
                        }
                        for record in records
                    )
                    if not still_running:
                        return True
                    if time.monotonic() >= deadline:
                        return False
                    await asyncio.sleep(0.1)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return False

    # ---------------------------------------------------------- discovery
    async def available(self) -> bool:
        return bool((await self.status())["available"])

    async def status(self) -> dict[str, Any]:
        try:
            async with self._client(timeout=3.0) as c:
                r = await c.get(f"{self.base_url}/api/tags")
                r.raise_for_status()
                return {"available": True, "error": ""}
        except httpx.ConnectError:
            return {
                "available": False,
                "error": f"Server nicht gestartet oder nicht erreichbar unter {self.base_url}.",
            }
        except httpx.TimeoutException:
            return {
                "available": False,
                "error": f"Zeitüberschreitung beim Verbinden mit {self.base_url}.",
            }
        except httpx.HTTPStatusError as exc:
            return {
                "available": False,
                "error": f"Server antwortet mit HTTP {exc.response.status_code}.",
            }
        except Exception as exc:
            return {
                "available": False,
                "error": f"Verbindungsprüfung fehlgeschlagen: {type(exc).__name__}.",
            }

    async def models(self) -> list[dict[str, Any]]:
        try:
            async with self._client(timeout=5.0) as c:
                r = await c.get(f"{self.base_url}/api/tags")
                r.raise_for_status()
        except Exception as e:
            raise OllamaError(f"Ollama-Modellliste nicht abrufbar: {type(e).__name__}: {e}") from e
        try:
            payload = r.json()
        except (ValueError, json.JSONDecodeError) as e:
            raise OllamaError("Ollama lieferte keine gültige JSON-Modellliste.") from e
        if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
            raise OllamaError("Ollama-Modellliste hat ein ungültiges Format.")
        out = []
        model_digests: dict[str, str] = {}
        for m in payload.get("models", []):
            if not isinstance(m, dict):
                continue
            name = m.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            size = m.get("size", 0)
            if not isinstance(size, int) or size < 0:
                size = 0
            details = m.get("details", {})
            if not isinstance(details, dict):
                details = {}
            modified = m.get("modified_at", "")
            if not isinstance(modified, str):
                modified = ""
            digest = m.get("digest")
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                model_digests[name.strip()] = digest.lower()
            out.append({
                "id": name.strip(),
                "name": name.strip(),
                "size": size,
                "modified": modified,
                "details": details,
            })
        with self._calibration_lock:
            self._model_digests = model_digests
        out.sort(key=lambda x: x["name"] or "")
        return out

    async def embed(
        self,
        texts: list[str],
        model: str = "nomic-embed-text:latest",
        keep_alive: str = "30m",
    ) -> list[list[float]]:
        """Create local semantic vectors; callers can fall back if embeddings are unavailable."""
        if not texts:
            return []
        try:
            async with self._client(
                timeout=httpx.Timeout(min(self.timeout, 30.0), connect=10.0)
            ) as client:
                response = await client.post(
                    f"{self.base_url}/api/embed",
                    json={"model": model, "input": texts, "keep_alive": keep_alive},
                )
                response.raise_for_status()
            vectors = response.json().get("embeddings")
            if not isinstance(vectors, list) or len(vectors) != len(texts):
                raise OllamaError("Ollama lieferte keine vollstaendige Embedding-Antwort.")
            return [[float(value) for value in vector] for vector in vectors]
        except OllamaError:
            raise
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as e:
            raise OllamaError(f"Ollama Embedding nicht verfuegbar: {type(e).__name__}: {e}") from e

    # ------------------------------------------------------------ chat
    async def stream_chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict] | None = None,
        num_ctx: int = 32768,
        temperature: float = 0.6,
        top_p: float | None = None,
        top_k: int | None = None,
        seed: int | None = None,
        think: bool | None = None,
        num_predict: int | None = None,
        output_schema: dict[str, Any] | None = None,
        stop_tokens: list[str] | None = None,
        keep_alive: str = DEFAULT_OLLAMA_KEEP_ALIVE,
        llama_slot: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Streamt Ollama-Chunks.

        Yieldet Events:
          {"kind": "thinking", "text": str}
          {"kind": "content",  "text": str}
          {"kind": "tool",     "id": str, "name": str, "arguments": dict}
          {"kind": "done",     "message": dict, "tool_calls": list}
          {"kind": "error",    "message": str}

        Thinking-Deltas werden gebuendelt (ca. alle 400 Zeichen oder 0.35 s),
        damit nicht pro Token ein Event ueber das Netz geht - das war der
        Hauptgrund fuer die hunderte Events pro Durchlauf.
        """
        del llama_slot  # Ollama kennt keine llama.cpp-Slotbindung.
        options: dict[str, Any] = {"num_ctx": num_ctx, "temperature": temperature}
        if top_p is not None:
            options["top_p"] = max(0.0, min(1.0, float(top_p)))
        if top_k is not None:
            options["top_k"] = max(1, min(1000, int(top_k)))
        if seed is not None:
            options["seed"] = max(0, min(2147483647, int(seed)))
        if num_predict:
            options["num_predict"] = num_predict

        payload: dict[str, Any] = {
            "model": model,
            "messages": _ollama_chat_messages(messages),
            "stream": True,
            "keep_alive": keep_alive,
            "options": options,
        }
        if tools:
            if output_schema is not None:
                yield {"kind": "error", "message": "Strukturierte Ausgaben können nicht mit Werkzeugaufrufen kombiniert werden."}
                return
            payload["tools"] = tools
        if output_schema is not None:
            payload["format"] = output_schema
        if think is not None:
            payload["think"] = think

        # --- Puffer fuer denk-Teilstroeme ---
        think_buf: list[str] = []
        think_n = 0
        t_flush = time.monotonic()

        def _drain() -> str:
            nonlocal think_n, t_flush
            if not think_buf:
                return ""
            s = "".join(think_buf)
            think_buf.clear()
            think_n = 0
            t_flush = time.monotonic()
            return s

        def _flushable() -> bool:
            # Grobe Chunks: der Denkstrom fliesst trotzdem live mit, aber es
            # gehen nicht hunderte Mini-Events pro Durchlauf ueber das Netz.
            return think_n >= 800 or (time.monotonic() - t_flush) >= 1.0

        pending_calls: list[dict[str, Any]] = []
        from stream_text import StopTokenFilter
        stop_filter = StopTokenFilter(stop_tokens=stop_tokens)
        if keep_alive not in OLLAMA_KEEP_ALIVE_OPTIONS:
            yield {"kind": "error", "message": "Ollama-Modellhaltezeit muss 5m, 10m oder 30m sein."}
            return
        try:
            async with self._client(timeout=httpx.Timeout(self.timeout, connect=10.0)) as client:
                async with client.stream(
                    "POST", f"{self.base_url}/api/chat", json=payload
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", "replace")
                        yield {"kind": "error", "message": f"Ollama {resp.status_code}: {body[:400]}"}
                        return
                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            yield {
                                "kind": "error",
                                "message": "Ollama-Stream endete unvollständig: Eine NDJSON-Zeile enthält ungültiges JSON.",
                            }
                            return
                        if "error" in obj:
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            yield {"kind": "error", "message": str(obj["error"])}
                            return
                        msg = obj.get("message") or {}

                        # Denken ZUERST ablegen - die Reihenfolge muss
                        # stimmen, sonst erscheint Denken nach der Antwort.
                        if msg.get("thinking"):
                            think_buf.append(msg["thinking"])
                            think_n += len(msg["thinking"])
                            if _flushable():
                                yield {"kind": "thinking", "text": _drain()}
                        if msg.get("content"):
                            pending = _drain()
                            if pending:
                                yield {"kind": "thinking", "text": pending}
                            text = stop_filter.feed(msg["content"])
                            if text:
                                yield {"kind": "content", "text": text}
                        if msg.get("tool_calls"):
                            pending = _drain()
                            if pending:
                                yield {"kind": "thinking", "text": pending}
                            for tc in msg["tool_calls"]:
                                fn = tc.get("function") or {}
                                args = fn.get("arguments") or {}
                                if isinstance(args, str):
                                    try:
                                        args = json.loads(args)
                                    except Exception:
                                        pass
                                pending_calls.append({
                                    "kind": "tool",
                                    "id": tc.get("id") or "",
                                    "name": fn.get("name") or "",
                                    "arguments": args,
                                })
                        if obj.get("done"):
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            pending = _drain()
                            if pending:
                                yield {"kind": "thinking", "text": pending}
                            duration_fields = (
                                "total_duration", "load_duration", "prompt_eval_count",
                                "prompt_eval_duration", "eval_count", "eval_duration",
                            )
                            metrics = {key: obj[key] for key in duration_fields if obj.get(key) is not None}
                            prompt_eval_count = obj.get("prompt_eval_count")
                            if type(prompt_eval_count) is int:
                                self.observe_prompt_tokens(
                                    model, messages, tools, prompt_eval_count,
                                )
                            cached_prompt_tokens = obj.get("prompt_eval_cached_count")
                            if (type(cached_prompt_tokens) is int and cached_prompt_tokens >= 0
                                    and (type(prompt_eval_count) is not int
                                         or prompt_eval_count < 0
                                         or cached_prompt_tokens <= prompt_eval_count)):
                                metrics["prompt_cached_tokens"] = cached_prompt_tokens
                            memory = await self.running_model_memory(model)
                            if memory:
                                metrics.update(memory)
                            for source, target in (
                                ("load_duration", "load_duration_ms"),
                                ("prompt_eval_duration", "prompt_eval_duration_ms"),
                                ("eval_duration", "eval_duration_ms"),
                            ):
                                duration = metrics.get(source)
                                if (isinstance(duration, (int, float))
                                        and not isinstance(duration, bool)
                                        and math.isfinite(duration) and duration >= 0):
                                    metrics[target] = round(duration / 1_000_000, 2)

                            prompt_duration = metrics.get("prompt_eval_duration")
                            if (type(prompt_eval_count) is int and prompt_eval_count >= 0
                                    and isinstance(prompt_duration, (int, float))
                                    and not isinstance(prompt_duration, bool)
                                    and math.isfinite(prompt_duration) and prompt_duration > 0):
                                metrics["prompt_tokens_per_second"] = round(
                                    prompt_eval_count * 1_000_000_000 / prompt_duration, 2
                                )

                            eval_count = metrics.get("eval_count")
                            eval_duration = metrics.get("eval_duration")
                            if (type(eval_count) is int and eval_count >= 0
                                    and isinstance(eval_duration, (int, float))
                                    and not isinstance(eval_duration, bool)
                                    and math.isfinite(eval_duration) and eval_duration > 0):
                                generation_rate = round(
                                    eval_count * 1_000_000_000 / eval_duration, 2
                                )
                                metrics["tokens_per_second"] = generation_rate
                                metrics["generation_tokens_per_second"] = generation_rate
                            if metrics:
                                yield {"kind": "metrics", "context_budget": num_ctx, **metrics}
                            if str(obj.get("done_reason") or "").lower() == "length":
                                yield {
                                    "kind": "error",
                                    "message": "Tokenlimit erreicht; die Antwort wurde abgeschnitten.",
                                    "done_reason": obj.get("done_reason"),
                                    "eval_count": obj.get("eval_count"),
                                    "prompt_eval_count": obj.get("prompt_eval_count"),
                                }
                                return
                            for call in pending_calls:
                                yield call
                            yield {"kind": "done", "message": msg, "tool_calls": msg.get("tool_calls") or []}
                            return
            pending = _drain()
            if pending:
                yield {"kind": "thinking", "text": pending}
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            yield {"kind": "error", "message": "Ollama-Stream endete ohne Abschluss-Chunk; die Antwort ist unvollständig."}
        except httpx.TimeoutException:
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            yield {"kind": "error", "message": "Ollama Timeout (Modell antwortet nicht)."}
        except httpx.HTTPError as e:
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            yield {"kind": "error", "message": f"Ollama Verbindung: {type(e).__name__}: {e}"}
        except Exception as e:  # pragma: no cover
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            yield {"kind": "error", "message": f"Unerwarteter Fehler: {type(e).__name__}: {e}"}
