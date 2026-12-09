"""Encrypted OpenAI-compatible API providers and model failover."""
from __future__ import annotations

import json
import asyncio
import math
import re
import threading
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote, urlparse

import httpx

from crypto import LockedError, Vault, default_key_dir
from ollama_client import OllamaClient
from vision import is_local_runtime


UNCENSORED_CHAT_ONLY_MODELS = {
    ("openrouter", "https://openrouter.ai/api/v1", "cognitivecomputations/dolphin-mistral-24b-venice-edition:free"),
}


class ProviderError(Exception):
    pass


def _capability_evidence(
    value: bool | None, *, status: str, source: str, model_verified: bool = False,
) -> dict[str, Any]:
    return {
        "value": value,
        "status": status,
        "source": source,
        "model_verified": model_verified,
    }


def _redact_api_key(provider: dict[str, Any], message: Any) -> str:
    text = str(message)
    secret = str(provider.get("api_key") or "")
    return text.replace(secret, "[redacted]") if secret else text


def _serialize_history_tool_arguments(value: Any) -> str:
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            return value
        return json.dumps({"_invalid_arguments": value}, ensure_ascii=False)
    if value is None:
        return "{}"
    return json.dumps({"_invalid_arguments": value}, ensure_ascii=False, default=str)


def _normalize_openai_chat_messages(
    messages: list[dict[str, Any]], *, allow_local_images: bool,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for message in messages:
        item = dict(message)
        images = item.get("images")
        if images:
            if not allow_local_images:
                raise ValueError("Bilddaten dürfen nur an eine freigegebene lokale Vision-Runtime gesendet werden.")
            from vision import image_mime_from_base64
            text = item.get("content")
            content = ([{"type": "text", "text": text}] if isinstance(text, str) and text else
                       list(text) if isinstance(text, list) else [])
            for image in images:
                mime_type = image_mime_from_base64(image)
                if not mime_type:
                    raise ValueError("Lokales Vision-Bild hat ein ungültiges oder nicht unterstütztes Format.")
                content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{image}"},
                })
            item["content"] = content
            item.pop("images", None)
        if item.get("role") == "assistant" and item.get("tool_calls"):
            item["tool_calls"] = [
                {
                    "id": call.get("id") or f"call_{i}",
                    "type": "function",
                    "function": {
                        "name": (call.get("function") or {}).get("name", ""),
                        "arguments": _serialize_history_tool_arguments(
                            (call.get("function") or {}).get("arguments"),
                        ),
                    },
                }
                for i, call in enumerate(item["tool_calls"])
            ]
        normalized.append(item)
    return normalized


def _synchronized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


class ProviderStore:
    """Provider settings are encrypted with the same key as chat history."""

    def __init__(self, vault: Vault):
        self.vault = vault
        self._lock = threading.RLock()
        self.path = default_key_dir() / "data" / "providers.enc"
        self.local_models_path = default_key_dir() / "data" / "local_models.enc"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> list[dict[str, Any]]:
        if self.vault.locked:
            raise LockedError("Vault gesperrt.")
        if not self.path.exists():
            return []
        try:
            rows = json.loads(self.vault.decrypt(self.path.read_bytes()).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ProviderError(f"Provider-Einstellungen sind beschädigt: {e}") from e
        required = ("id", "name", "base_url", "model", "api_key")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict)
            or any(not isinstance(row.get(key), str) for key in required)
            for row in rows
        ):
            raise ProviderError("Provider-Einstellungen haben ein ungueltiges Format.")
        return rows

    def _write(self, items: list[dict[str, Any]]) -> None:
        raw = json.dumps(items, ensure_ascii=False).encode("utf-8")
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_bytes(self.vault.encrypt(raw))
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def _read_local_models(self) -> list[dict[str, Any]]:
        if self.vault.locked:
            raise LockedError("Vault gesperrt.")
        if not self.local_models_path.exists():
            return []
        try:
            rows = json.loads(self.vault.decrypt(
                self.local_models_path.read_bytes()
            ).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise ProviderError(f"Lokale Modellfreigaben sind beschaedigt: {e}") from e
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ProviderError("Lokale Modellfreigaben haben ein ungueltiges Format.")
        return rows

    def _write_local_models(self, items: list[dict[str, Any]]) -> None:
        raw = json.dumps(items, ensure_ascii=False).encode("utf-8")
        tmp = self.local_models_path.with_name(
            f"{self.local_models_path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            tmp.write_bytes(self.vault.encrypt(raw))
            tmp.replace(self.local_models_path)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _validate_url(raw: str) -> str:
        url = raw.strip().rstrip("/")
        parsed = urlparse(url)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ProviderError("Provider-URL muss HTTPS verwenden (HTTP ist nur lokal erlaubt).")
        if not parsed.netloc:
            raise ProviderError("Ungültige Provider-URL.")
        return url

    @_synchronized
    def list(self) -> list[dict[str, Any]]:
        return [
            {k: p.get(k) for k in (
                "id", "name", "base_url", "model", "enabled", "has_key",
                "uncensored", "context_window",
            )}
            for p in self._read()
        ]

    @_synchronized
    def all(self) -> list[dict[str, Any]]:
        return self._read()

    @_synchronized
    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        items = self._read()
        pid = str(data.get("id") or "").strip().lower()
        name = str(data.get("name") or "").strip()
        model = str(data.get("model") or "").strip()
        if not pid or len(pid) > 40 or not all(c.isalnum() or c in "-_" for c in pid):
            raise ProviderError("ID muss aus Buchstaben, Zahlen, Bindestrich oder Unterstrich bestehen.")
        if not name or len(name) > 80:
            raise ProviderError("Provider-Name fehlt oder ist zu lang.")
        if not model or len(model) > 240:
            raise ProviderError("Bitte eine Modell-ID eintragen.")
        existing = next((p for p in items if p["id"] == pid), None)
        key = str(data.get("api_key") or "").strip() or (existing or {}).get("api_key", "")
        if not key:
            raise ProviderError("Bitte einen API-Schlüssel eintragen.")
        context_window = data.get("context_window")
        if context_window in (None, ""):
            context_window = None
        elif (type(context_window) is not int
              or not 256 <= context_window <= 1048576):
            raise ProviderError("Kontextfenster muss eine ganze Tokenzahl zwischen 256 und 1048576 sein.")
        base_url = self._validate_url(str(data.get("base_url") or ""))
        item = {
            "id": pid,
            "name": name,
            "base_url": base_url,
            "model": model,
            "api_key": key,
            "enabled": bool(data.get("enabled", True)),
            "context_window": context_window,
            "has_key": True,
            "uncensored": (pid, base_url, model) in UNCENSORED_CHAT_ONLY_MODELS,
        }
        if existing:
            items[items.index(existing)] = item
        else:
            items.append(item)
        self._write(items)
        return {k: item[k] for k in (
            "id", "name", "base_url", "model", "enabled", "has_key",
            "uncensored", "context_window",
        )}

    @_synchronized
    def set_enabled(self, pid: str, enabled: bool) -> bool:
        items = self._read()
        item = next((p for p in items if p["id"] == pid), None)
        if not item:
            return False
        item["enabled"] = bool(enabled)
        self._write(items)
        return True

    @_synchronized
    def delete(self, pid: str) -> bool:
        items = self._read()
        remaining = [p for p in items if p["id"] != pid]
        if len(remaining) == len(items):
            return False
        self._write(remaining)
        return True

    @_synchronized
    def local_models(self) -> list[dict[str, Any]]:
        return self._read_local_models()

    @_synchronized
    def save_local_model(
        self, model_id: str, label: str, *, uncensored_confirmed: bool,
        tool_calling: bool = False,
    ) -> dict[str, Any]:
        model_id = str(model_id or "").strip()
        label = str(label or "").strip()
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._/-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?",
            model_id,
        ) or len(model_id) > 240:
            raise ProviderError("Ungueltige lokale Modell-ID.")
        if not label or len(label) > 100:
            raise ProviderError("Modellname fehlt oder ist laenger als 100 Zeichen.")
        if uncensored_confirmed is not True:
            raise ProviderError(
                "Das Modell muss vor Aufnahme in den uncensored-Katalog ausdruecklich bestaetigt werden."
            )
        rows = self._read_local_models()
        item = {
            "id": model_id, "label": label, "enabled": True,
            "uncensored": True, "tool_calling": bool(tool_calling),
            "approval": "user-confirmed",
        }
        existing = next((row for row in rows if row.get("id") == model_id), None)
        if existing:
            rows[rows.index(existing)] = item
        else:
            rows.append(item)
        self._write_local_models(rows)
        return dict(item)

    @_synchronized
    def delete_local_model(self, model_id: str) -> bool:
        rows = self._read_local_models()
        remaining = [row for row in rows if row.get("id") != model_id]
        if len(remaining) == len(rows):
            return False
        self._write_local_models(remaining)
        return True


class OpenAICompatibleClient:
    def __init__(self, provider: dict[str, Any]):
        self.provider = provider

    async def models(self) -> list[dict[str, Any]]:
        try:
            headers = {}
            if self.provider.get("api_key"):
                headers["Authorization"] = f"Bearer {self.provider['api_key']}"
            async with httpx.AsyncClient(
                timeout=15.0, trust_env=not is_local_runtime(self.provider["base_url"]),
            ) as client:
                response = await client.get(
                    f"{self.provider['base_url']}/models",
                    headers=headers,
                )
                response.raise_for_status()
            payload = response.json()
            models = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(models, list) or any(
                not isinstance(model, dict)
                or not isinstance(model.get("id"), str)
                or not model["id"].strip()
                for model in models
            ):
                raise ProviderError("Die Modellliste hat ein ungueltiges API-Format.")
            return models
        except Exception as e:
            detail = _redact_api_key(self.provider, e)
            raise ProviderError(
                f"{self.provider['name']}: Modellliste nicht abrufbar ({detail})"
            ) from e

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
        id_slot: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        del num_ctx
        try:
            normalized_messages = _normalize_openai_chat_messages(
                messages, allow_local_images=self.provider.get("kind") == "llama.cpp",
            )
        except (TypeError, ValueError) as exc:
            yield {"kind": "error", "message": str(exc)}
            return
        payload: dict[str, Any] = {
            "model": model,
            "messages": normalized_messages,
            "stream": True,
            "temperature": temperature,
        }
        if self.provider.get("kind") == "llama.cpp":
            payload["stream_options"] = {"include_usage": True}
        if id_slot is not None:
            if (type(id_slot) is not int or not 0 <= id_slot <= 4095
                    or self.provider.get("kind") != "llama.cpp"):
                yield {"kind": "error", "message": "Slotbindung ist nur für llama.cpp verfügbar."}
                return
            payload["id_slot"] = id_slot
        if top_p is not None:
            payload["top_p"] = max(0.0, min(1.0, float(top_p)))
        if seed is not None:
            payload["seed"] = max(0, min(2147483647, int(seed)))
        if top_k is not None and self.provider.get("kind") == "llama.cpp":
            payload["top_k"] = max(1, min(1000, int(top_k)))
        if think is False and self.provider.get("kind") == "llama.cpp":
            payload["reasoning_effort"] = "none"
        if tools:
            if output_schema is not None:
                yield {"kind": "error", "message": "Strukturierte Ausgaben können nicht mit Werkzeugaufrufen kombiniert werden."}
                return
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if output_schema is not None:
            if self.provider.get("kind") != "llama.cpp":
                yield {"kind": "error", "message": "Strukturierte Ausgabe wird für diesen Provider nicht bestätigt unterstützt."}
                return
            payload["response_format"] = {
                "type": "json_schema", "schema": output_schema,
            }
        if num_predict:
            payload["max_tokens"] = num_predict

        headers = {"Content-Type": "application/json"}
        if self.provider.get("api_key"):
            headers["Authorization"] = f"Bearer {self.provider['api_key']}"

        tool_parts: dict[int, dict[str, Any]] = {}
        from stream_text import StopTokenFilter
        stop_filter = StopTokenFilter()
        token_limited = False
        received_done = False
        usage_metrics: dict[str, int | float] = {}
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(180.0, connect=15.0),
                trust_env=not is_local_runtime(self.provider["base_url"]),
            ) as client:
                async with client.stream(
                    "POST",
                    f"{self.provider['base_url']}/chat/completions",
                    headers=headers,
                    json=payload,
                ) as response:
                    if response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", "replace")[:1200]
                        safe_body = _redact_api_key(self.provider, body)
                        yield {"kind": "error", "message": f"API {response.status_code}: {safe_body}"}
                        return
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            received_done = True
                            break
                        try:
                            chunk = json.loads(raw)
                        except json.JSONDecodeError:
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            yield {
                                "kind": "error",
                                "message": "Der API-Stream endete unvollständig: Ein SSE-Datenchunk enthält ungültiges JSON.",
                            }
                            return
                        if not isinstance(chunk, dict):
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            yield {
                                "kind": "error",
                                "message": "Der API-Stream endete unvollständig: Ein SSE-Datenchunk ist kein JSON-Objekt.",
                            }
                            return
                        if chunk.get("error"):
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            err = chunk["error"]
                            if isinstance(err, dict):
                                err = err.get("message") or json.dumps(err, ensure_ascii=False)
                            safe_error = _redact_api_key(self.provider, err)
                            yield {"kind": "error", "message": f"API-Streamfehler: {safe_error}"}
                            return
                        choices = chunk.get("choices", [])
                        if (not isinstance(choices, list)
                                or any(not isinstance(choice, dict) for choice in choices)):
                            tail = stop_filter.finish()
                            if tail:
                                yield {"kind": "content", "text": tail}
                            yield {
                                "kind": "error",
                                "message": "Der API-Stream endete unvollständig: 'choices' hat ein ungültiges Format.",
                            }
                            return
                        usage = chunk.get("usage")
                        if isinstance(usage, dict):
                            for source, target in (
                                ("prompt_tokens", "prompt_eval_count"),
                                ("completion_tokens", "eval_count"),
                            ):
                                value = usage.get(source)
                                if (isinstance(value, (int, float))
                                        and not isinstance(value, bool)
                                        and math.isfinite(value) and value >= 0):
                                    usage_metrics[target] = value
                            prompt_details = usage.get("prompt_tokens_details")
                            if isinstance(prompt_details, dict):
                                cached_tokens = prompt_details.get("cached_tokens")
                                if (isinstance(cached_tokens, (int, float))
                                        and not isinstance(cached_tokens, bool)
                                        and math.isfinite(cached_tokens) and cached_tokens >= 0):
                                    usage_metrics["prompt_cached_tokens"] = cached_tokens
                        timings = chunk.get("timings")
                        if isinstance(timings, dict):
                            for source, target in (
                                ("prompt_ms", "prompt_eval_duration_ms"),
                                ("predicted_ms", "eval_duration_ms"),
                                ("predicted_per_second", "tokens_per_second"),
                                ("cache_n", "prompt_cached_tokens"),
                            ):
                                value = timings.get(source)
                                if (isinstance(value, (int, float))
                                        and not isinstance(value, bool)
                                        and math.isfinite(value) and value >= 0):
                                    usage_metrics[target] = value
                        for choice in choices:
                            delta = choice.get("delta")
                            if delta is None:
                                delta = {}
                            if not isinstance(delta, dict):
                                tail = stop_filter.finish()
                                if tail:
                                    yield {"kind": "content", "text": tail}
                                yield {
                                    "kind": "error",
                                    "message": "Der API-Stream endete unvollständig: 'delta' hat ein ungültiges Format.",
                                }
                                return
                            reasoning = delta.get("reasoning_content") or delta.get("thinking")
                            if reasoning:
                                yield {"kind": "thinking", "text": reasoning}
                            if delta.get("content"):
                                text = stop_filter.feed(delta["content"])
                                if text:
                                    yield {"kind": "content", "text": text}
                            tool_deltas = delta.get("tool_calls")
                            if tool_deltas is None:
                                tool_deltas = []
                            if (not isinstance(tool_deltas, list)
                                    or any(not isinstance(part, dict) for part in tool_deltas)):
                                tail = stop_filter.finish()
                                if tail:
                                    yield {"kind": "content", "text": tail}
                                yield {
                                    "kind": "error",
                                    "message": "Der API-Stream endete unvollständig: 'tool_calls' hat ein ungültiges Format.",
                                }
                                return
                            for part in tool_deltas:
                                idx = int(part.get("index", 0))
                                dest = tool_parts.setdefault(idx, {
                                    "id": "", "name": "", "arguments": ""
                                })
                                if part.get("id"):
                                    dest["id"] = part["id"]
                                fn = part.get("function") or {}
                                dest["name"] += fn.get("name") or ""
                                dest["arguments"] += fn.get("arguments") or ""
                            if choice.get("finish_reason") == "length":
                                token_limited = True
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            prompt_tokens = usage_metrics.get("prompt_eval_count")
            prompt_duration_ms = usage_metrics.get("prompt_eval_duration_ms")
            if (isinstance(prompt_tokens, (int, float))
                    and isinstance(prompt_duration_ms, (int, float))
                    and not isinstance(prompt_tokens, bool)
                    and not isinstance(prompt_duration_ms, bool)
                    and math.isfinite(prompt_tokens)
                    and math.isfinite(prompt_duration_ms)
                    and prompt_tokens >= 0 and prompt_duration_ms > 0):
                usage_metrics["prompt_tokens_per_second"] = round(
                    prompt_tokens * 1000.0 / prompt_duration_ms, 2,
                )
            generation_rate = usage_metrics.get("tokens_per_second")
            if (isinstance(generation_rate, (int, float))
                    and not isinstance(generation_rate, bool)
                    and math.isfinite(generation_rate) and generation_rate >= 0):
                usage_metrics["generation_tokens_per_second"] = generation_rate
            if self.provider.get("kind") == "llama.cpp":
                try:
                    from llama_cpp_runtime import LLAMA_CPP_RUNTIME

                    runtime_usage = await asyncio.to_thread(
                        LLAMA_CPP_RUNTIME.resource_usage,
                        self.provider.get("base_url"),
                    )
                    if isinstance(runtime_usage, dict):
                        usage_metrics.update(runtime_usage)
                except Exception:
                    pass
            if usage_metrics:
                yield {"kind": "metrics", **usage_metrics}
            if token_limited:
                yield {"kind": "error", "message": "Tokenlimit erreicht; die Antwort wurde abgeschnitten."}
                return
            if not received_done:
                yield {"kind": "error", "message": "Der API-Stream endete unvollständig (SSE-Abschlussmarker [DONE] fehlt)."}
                return
            for idx in sorted(tool_parts):
                part = tool_parts[idx]
                try:
                    args = json.loads(part["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = part["arguments"]
                yield {"kind": "tool", "id": part["id"], "name": part["name"], "arguments": args}
            yield {"kind": "done", "message": {}, "tool_calls": list(tool_parts.values())}
        except httpx.TimeoutException:
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            yield {"kind": "error", "message": "API-Timeout (Modell antwortet nicht)."}
        except httpx.HTTPError as e:
            tail = stop_filter.finish()
            if tail:
                yield {"kind": "content", "text": tail}
            detail = _redact_api_key(self.provider, e)
            yield {"kind": "error", "message": f"API-Verbindung: {type(e).__name__}: {detail}"}


class ModelRouter:
    """Route requests to the selected provider, then configured fallbacks."""

    def __init__(self, ollama: OllamaClient, store: ProviderStore, *, offline_only: bool = False):
        self.ollama = ollama
        self.store = store
        self.offline_only = offline_only
        self._provider_context_cache: dict[tuple[str, str, str], tuple[float, int | None]] = {}

    async def _provider_context_limit(
        self, provider: dict[str, Any],
    ) -> tuple[int | None, str]:
        configured = provider.get("context_window")
        if type(configured) is int and 256 <= configured <= 1048576:
            return configured, "configured"
        if self.offline_only:
            return None, "unknown"

        base_url = str(provider.get("base_url") or "").rstrip("/")
        model = str(provider.get("model") or "")
        api_key = str(provider.get("api_key") or "")
        parsed = urlparse(base_url)
        try:
            port = parsed.port
        except ValueError:
            return None, "unknown"
        if (provider.get("id") != "openrouter"
                or parsed.scheme != "https"
                or parsed.hostname not in {"openrouter.ai", "eu.openrouter.ai"}
                or port not in (None, 443)
                or parsed.username is not None or parsed.password is not None
                or parsed.path.rstrip("/") != "/api/v1"
                or parsed.query or parsed.fragment
                or not api_key or "/" not in model):
            return None, "unknown"

        cache_key = (base_url, model, "context")
        now = time.monotonic()
        cached = self._provider_context_cache.get(cache_key)
        if cached and cached[0] > now:
            return cached[1], "discovered" if cached[1] is not None else "unknown"

        author, slug = model.split("/", 1)
        if not author or not slug:
            return None, "unknown"
        url = f"{base_url}/model/{quote(author, safe='')}/{quote(slug, safe=':')}"
        value: int | None = None
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(3.0, connect=1.5), trust_env=True,
            ) as client:
                response = await client.get(
                    url, headers={"Authorization": f"Bearer {api_key}"},
                )
                response.raise_for_status()
                payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            limit = data.get("context_length") if isinstance(data, dict) else None
            if (isinstance(data, dict) and data.get("id") == model
                    and type(limit) is int and 256 <= limit <= 1048576):
                value = limit
        except (httpx.HTTPError, ValueError):
            value = None

        ttl = 900 if value is not None else 60
        if len(self._provider_context_cache) >= 64:
            oldest = next(iter(self._provider_context_cache))
            self._provider_context_cache.pop(oldest, None)
        self._provider_context_cache[cache_key] = (now + ttl, value)
        return value, "discovered" if value is not None else "unknown"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Use local embeddings for project recall, regardless of chat provider."""
        return await self.ollama.embed(texts)

    async def count_input_tokens(
        self, model: str, messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> int | None:
        """Count the actual chat template only when the backend exposes it."""
        if not model.startswith("llama.cpp::"):
            return None
        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        runtime = LLAMA_CPP_RUNTIME.status()
        if (not runtime.get("running")
                or runtime.get("uncensored_confirmed") is not True
                or model != f"llama.cpp::{runtime.get('model_id')}"
                or not is_local_runtime(runtime.get("base_url", ""))):
            return None
        has_images = any(message.get("images") for message in messages)
        if has_images and not runtime.get("mmproj_path"):
            return None
        try:
            normalized_messages = _normalize_openai_chat_messages(
                messages, allow_local_images=True,
            )
        except (TypeError, ValueError):
            return None
        base_url = str(runtime["base_url"]).rstrip("/")
        payload: dict[str, Any] = {"model": runtime["model_id"], "messages": normalized_messages}
        if tools:
            payload["tools"] = tools
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=2.0), trust_env=False,
            ) as client:
                response = await client.post(
                    f"{base_url}/chat/completions/input_tokens", json=payload,
                )
                response.raise_for_status()
                result = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        count = result.get("input_tokens") if isinstance(result, dict) else None
        return count if type(count) is int and count >= 0 else None

    def context_char_budget_factor(self, model: str, *, has_tools: bool = False) -> float | None:
        """Return a model-specific conservative budget when local usage taught one."""
        model = str(model or "")
        if model.startswith("llama.cpp::"):
            return None
        if model.startswith("ollama::"):
            model = model.split("::", 1)[1]
        elif "::" in model:
            return None
        calibrator = getattr(self.ollama, "context_char_budget_factor", None)
        if calibrator is None:
            return None
        try:
            return float(calibrator(model, has_tools=has_tools))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _split(model: str) -> tuple[str, str] | None:
        if "::" not in model:
            return None
        return tuple(model.split("::", 1))

    async def default_reviewer(self, primary: str) -> str | None:
        from agent import UNCENSORED_LOCAL_MODELS

        try:
            installed = {m.get("id") for m in await self.ollama.models()}
        except Exception:
            return None
        for candidate in (
            "dolphincoder:7b", "dolphin-mistral:7b",
        ):
            if candidate in installed and candidate in UNCENSORED_LOCAL_MODELS and candidate != primary:
                return candidate
        return None

    async def models(self) -> list[dict[str, Any]]:
        from agent import TOOL_CAPABLE_LOCAL_MODELS, UNCENSORED_LOCAL_MODELS

        custom = {
            row.get("id"): row for row in getattr(self.store, "local_models", lambda: [])()
            if row.get("enabled") and row.get("uncensored") is True
        }
        try:
            local = [m for m in await self.ollama.models()
                     if m.get("id") in UNCENSORED_LOCAL_MODELS or m.get("id") in custom]
        except Exception:
            local = []
        names = {
            "qwythos-v2-q4km:latest": "Qwythos Mythos v2 · Q4_K_M · Agent (sparsam)",
            "qwythos-v2-mtp-q6k:latest": "Qwythos Mythos v2 · MTP Q6 · Agent (voll)",
            "pdurlej/qwythos-9b-claude-mythos-5-1m:Q4_K_M": "Qwythos Mythos · Agent",
            "dolphincoder:7b": "Dolphin Coder · Reviewer",
            "dolphin-mistral:7b": "Dolphin Mistral · Chat",
        }
        out = []
        capability_lookup = getattr(self.ollama, "model_capabilities", None)
        template_lookup = getattr(self.ollama, "model_template_info", None)
        metadata_rows = await asyncio.gather(*(
            asyncio.gather(
                capability_lookup(model["id"]) if capability_lookup else asyncio.sleep(0, result=None),
                template_lookup(model["id"]) if template_lookup else asyncio.sleep(0, result=None),
                return_exceptions=True,
            ) for model in local
        ), return_exceptions=True) if local else []
        context_lookup = getattr(self.ollama, "model_context_limit", None)
        context_rows = await asyncio.gather(*(
            context_lookup(model["id"]) if context_lookup else asyncio.sleep(0, result=None)
            for model in local
        ), return_exceptions=True) if local else []
        for model, metadata, context_limit in zip(local, metadata_rows, context_rows):
            model_id = model["id"]
            profile = custom.get(model_id)
            reported, template = metadata if isinstance(metadata, (tuple, list)) and len(metadata) == 2 else (None, None)
            capabilities = reported if isinstance(reported, set) else None
            template_info = template if isinstance(template, dict) else None
            context_window = (
                context_limit if type(context_limit) is int
                and 256 <= context_limit <= 1048576 else None
            )
            template_status = (
                "unknown" if template_info is None
                else "missing" if not template_info.get("available")
                else "tool_aware" if template_info.get("supports_tools")
                else "no_tool_marker"
            )
            verified_tool_support = bool(
                capabilities is not None and "tools" in capabilities
                and template_info is not None
                and template_info.get("available") is True
                and template_info.get("supports_tools") is True
            )
            template_incompatible = bool(
                capabilities is not None and "tools" in capabilities
                and template_info is not None
                and template_info.get("available") is True
                and template_info.get("supports_tools") is not True
            )
            tool_calling = (
                bool(profile.get("tool_calling")) and verified_tool_support
                if profile is not None
                else (False if template_incompatible else "tools" in capabilities)
                if capabilities is not None
                else model_id in TOOL_CAPABLE_LOCAL_MODELS
            )
            out.append({
                **model,
                "provider": "ollama",
                "label": (profile.get("label") if profile else None)
                         or names.get(model_id, f"Ollama · {model['name']}"),
                "uncensored": True,
                "tool_calling": tool_calling,
                "capabilities": sorted(capabilities) if capabilities is not None else None,
                "capability_status": "reported" if capabilities is not None else "unknown",
                "context_window": context_window,
                "context_limit_source": "reported" if context_window is not None else "unknown",
                "capability_matrix": {
                    "vision": _capability_evidence(
                        "vision" in capabilities if capabilities is not None else None,
                        status="reported" if capabilities is not None else "unknown",
                        source="ollama_api_show",
                        model_verified=capabilities is not None,
                    ),
                    "tools": _capability_evidence(
                        bool(tool_calling) if isinstance(tool_calling, bool) else None,
                        status=("incompatible_template" if template_incompatible else
                                "verified_template" if verified_tool_support else
                                "reported" if capabilities is not None else
                                "configured" if isinstance(tool_calling, bool) else "unknown"),
                        source=("ollama_api_show+model_template" if template_incompatible or verified_tool_support else
                                "ollama_api_show" if capabilities is not None else
                                "local_model_catalog"),
                        model_verified=verified_tool_support,
                    ),
                    "streaming": _capability_evidence(
                        True, status="configured", source="ollama_api_chat",
                    ),
                    "structured_output": _capability_evidence(
                        True, status="configured", source="ollama_api_chat_format",
                    ),
                },
                "template_status": template_status,
                "template_sha256": template_info.get("sha256") if template_info else None,
                "vision": "vision" in capabilities if capabilities is not None else None,
                "custom": bool(profile),
            })
        remote_providers = [
            provider for provider in self.store.all()
            if provider.get("enabled") and provider.get("uncensored") is True
        ]
        provider_contexts = await asyncio.gather(*(
            self._provider_context_limit(provider) for provider in remote_providers
        )) if remote_providers else []
        for provider, (context_window, context_source) in zip(remote_providers, provider_contexts):
            out.append({
                    "id": f"{provider['id']}::{provider['model']}",
                    "name": provider["model"],
                    "provider": provider["id"],
                    "label": f"{provider['name']} · {provider['model']}",
                    "context_window": context_window,
                    "context_limit_source": context_source,
                    "free": provider["model"].endswith(":free"),
                    "uncensored": (provider["id"], provider.get("base_url", ""), provider["model"]) in UNCENSORED_CHAT_ONLY_MODELS,
                    "tool_calling": (provider["id"], provider.get("base_url", ""), provider["model"]) not in UNCENSORED_CHAT_ONLY_MODELS,
                    "capability_status": "configured",
                    "capability_matrix": {
                        "vision": _capability_evidence(
                            None, status="unknown", source="openai_compatible_model_catalog",
                        ),
                        "tools": _capability_evidence(
                            (provider["id"], provider.get("base_url", ""), provider["model"])
                            not in UNCENSORED_CHAT_ONLY_MODELS,
                            status="configured", source="provider_capability_policy",
                        ),
                        "streaming": _capability_evidence(
                            True, status="configured", source="openai_compatible_stream_endpoint",
                        ),
                        "structured_output": _capability_evidence(
                            False, status="unsupported",
                            source="openai_compatible_client_not_supported",
                        ),
                    },
            })
        from llama_cpp_runtime import LLAMA_CPP_RUNTIME
        runtime = LLAMA_CPP_RUNTIME.status()
        if runtime.get("running") and runtime.get("uncensored_confirmed") is True:
            model_id = str(runtime.get("model_id") or "").strip()
            if model_id:
                out.append({
                    "id": f"llama.cpp::{model_id}", "name": model_id,
                    "provider": "llama.cpp", "label": f"llama.cpp · {model_id}",
                    "context_window": (
                        runtime.get("context")
                        if type(runtime.get("context")) is int
                        and 256 <= runtime["context"] <= 1048576 else None
                    ),
                    "context_limit_source": (
                        "runtime" if type(runtime.get("context")) is int
                        and 256 <= runtime["context"] <= 1048576 else "unknown"
                    ),
                    "uncensored": True,
                    "tool_calling": bool(runtime.get("tool_calling")),
                    "vision": bool(runtime.get("mmproj_path")),
                    "capabilities": sorted(
                        capability for capability, enabled in (
                            ("tools", bool(runtime.get("tool_calling"))),
                            ("vision", bool(runtime.get("mmproj_path"))),
                        ) if enabled
                    ),
                    "capability_status": "configured",
                    "capability_matrix": {
                        "vision": _capability_evidence(
                            bool(runtime.get("mmproj_path")), status="configured",
                            source="llama_cpp_mmproj", model_verified=False,
                        ),
                        "tools": _capability_evidence(
                            bool(runtime.get("tool_calling")), status="configured",
                            source="llama_cpp_runtime_settings", model_verified=False,
                        ),
                        "streaming": _capability_evidence(
                            True, status="configured", source="llama_cpp_openai_compatible_api",
                        ),
                        "structured_output": _capability_evidence(
                            True, status="configured", source="llama_cpp_response_format_api",
                        ),
                    },
                    "template_status": runtime.get("template_status", "unknown"),
                    "template_sha256": runtime.get("template_sha256"),
                    "custom": True, "local": True,
                })
        return out

    async def stream_chat(
        self, model: str, *, offline_only: bool = False, **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        from agent import (
            DEFAULT_MODEL, MAX_REASONING_TOKENS, TOOL_CAPABLE_LOCAL_MODELS,
            UNCENSORED_LOCAL_MODELS,
        )

        offline_only = self.offline_only or offline_only
        structured_output = kwargs.get("output_schema") is not None

        custom_local = {
            row.get("id"): row for row in getattr(self.store, "local_models", lambda: [])()
            if row.get("enabled") and row.get("uncensored") is True
        }
        selected = self._split(model)
        selected_provider = selected[0] if selected and selected[0] != "ollama" else None
        if structured_output and selected_provider not in (None, "llama.cpp"):
            yield {"kind": "error", "message": "Strukturierte Ausgabe ist nur für die lokalen Ollama- und llama.cpp-Runtimes freigegeben."}
            return
        if offline_only and selected_provider not in (None, "llama.cpp"):
            yield {"kind": "error", "message": "Im Offline-Modus ist ein lokales Modell erforderlich."}
            return
        configs = [] if offline_only or structured_output or selected_provider == "llama.cpp" else [
            p for p in self.store.all() if p.get("enabled") and p.get("uncensored") is True
        ]
        candidates: list[tuple[dict[str, Any], str]] = []
        local_fallback_pending = False

        if selected_provider == "llama.cpp":
            from llama_cpp_runtime import LLAMA_CPP_RUNTIME
            runtime = LLAMA_CPP_RUNTIME.status()
            if (not runtime.get("running") or runtime.get("uncensored_confirmed") is not True
                    or selected[1] != runtime.get("model_id")):
                yield {"kind": "error", "message": "Die konfigurierte llama.cpp-Instanz läuft nicht oder das Modell stimmt nicht mehr überein."}
                return
            requested_context = kwargs.get("num_ctx")
            if requested_context and int(requested_context) > int(runtime.get("context") or 0):
                yield {"kind": "error", "message": (
                    f"Der Chat-Kontext ({requested_context}) überschreitet den gestarteten "
                    f"llama.cpp-Kontext ({runtime.get('context')}). Passe die Runtime-Einstellung an."
                )}
                return
            if kwargs.get("tools") and not runtime.get("tool_calling"):
                yield {"kind": "error", "message": "Werkzeugaufrufe sind für diese lokale llama.cpp-Instanz nicht freigegeben."}
                return
            candidates.append(({
                "id": "llama.cpp", "name": "llama.cpp", "kind": "llama.cpp",
                "base_url": runtime["base_url"], "api_key": "",
            }, selected[1]))
        elif not selected_provider:
            local_model = selected[1] if selected else model
            profile = custom_local.get(local_model)
            if local_model not in UNCENSORED_LOCAL_MODELS and profile is None:
                yield {"kind": "error", "message": "Dieses Modell ist in der uncensored Lokalauswahl nicht freigegeben."}
                return
            tool_capable = None
            template_incompatible = False
            if kwargs.get("tools"):
                capability_lookup = getattr(self.ollama, "model_capabilities", None)
                template_lookup = getattr(self.ollama, "model_template_info", None)
                if profile is not None:
                    capabilities, template = await asyncio.gather(
                        capability_lookup(local_model) if capability_lookup else asyncio.sleep(0, result=None),
                        template_lookup(local_model) if template_lookup else asyncio.sleep(0, result=None),
                        return_exceptions=True,
                    )
                    tool_capable = bool(
                        profile.get("tool_calling")
                        and isinstance(capabilities, set) and "tools" in capabilities
                        and isinstance(template, dict) and template.get("available") is True
                        and template.get("supports_tools") is True
                    )
                else:
                    capabilities, template = await asyncio.gather(
                        capability_lookup(local_model) if capability_lookup else asyncio.sleep(0, result=None),
                        template_lookup(local_model) if template_lookup else asyncio.sleep(0, result=None),
                        return_exceptions=True,
                    )
                    capabilities = capabilities if isinstance(capabilities, set) else None
                    template = template if isinstance(template, dict) else None
                    if capabilities is not None:
                        tool_capable = "tools" in capabilities
                    if (tool_capable is True and template is not None
                            and template.get("available") is True
                            and template.get("supports_tools") is not True):
                        tool_capable = False
                        template_incompatible = True
                    elif (tool_capable is True and template is not None
                            and template.get("available") is True):
                        tool_capable = template.get("supports_tools") is True
                if tool_capable is None:
                    tool_capable = local_model in TOOL_CAPABLE_LOCAL_MODELS
            if kwargs.get("tools") and not tool_capable:
                if template_incompatible:
                    message = "Die installierte Ollama-Promptvorlage bindet keine Werkzeuge ein (.Tools); dieses Modell kann daher im Agentenmodus keine Werkzeugaufrufe ausführen."
                else:
                    message = "Dieses uncensored lokale Modell ist nicht fuer Werkzeugaufrufe freigegeben."
                yield {"kind": "error", "message": message}
                return
            candidates.append(({"id": "ollama", "name": "Ollama", "kind": "ollama"}, local_model))
            local_fallback_pending = local_model != DEFAULT_MODEL and not structured_output
            candidates.extend(
                (provider, provider["model"])
                for provider in configs
                if provider.get("model")
                and not (kwargs.get("tools") and (provider["id"], provider.get("base_url", ""), provider["model"]) in UNCENSORED_CHAT_ONLY_MODELS)
            )
        else:
            provider = next((p for p in configs if p["id"] == selected_provider), None)
            if not provider:
                yield {"kind": "error", "message": "Der ausgewählte Provider ist nicht eingerichtet, deaktiviert oder nicht für den uncensored-Flow freigegeben."}
                return
            configured_model = provider["model"]
            requested_model = selected[1]
            # Der Client darf nicht ueber <pid>::<beliebiges Modell> ein
            # anderes Modell an den Provider schicken, waehrend die
            # Tool-Faehigkeiten am konfigurierten Modell geprueft werden.
            if requested_model != configured_model:
                yield {"kind": "error", "message": (
                    "Die angeforderte Modellkennung entspricht nicht dem "
                    "konfigurierten Provider-Modell."
                )}
                return
            if kwargs.get("tools") and (
                provider["id"], provider.get("base_url", ""), configured_model
            ) in UNCENSORED_CHAT_ONLY_MODELS:
                yield {"kind": "error", "message": "Dieses uncensored Modell ist Chat-only und kann keine Werkzeugaufrufe ausführen."}
                return
            candidates.append((provider, configured_model))
            for fallback in configs:
                if (
                    fallback["id"] != provider["id"]
                    and fallback.get("model")
                    and not (kwargs.get("tools") and (fallback["id"], fallback.get("base_url", ""), fallback["model"]) in UNCENSORED_CHAT_ONLY_MODELS)
                ):
                    candidates.append((fallback, fallback["model"]))
            local_fallback_pending = True

        for index, (provider, candidate_model) in enumerate(candidates):
            client = self.ollama if provider.get("kind") == "ollama" else OpenAICompatibleClient(provider)
            content_started = False
            error = ""
            candidate_options = kwargs.copy()
            llama_slot = candidate_options.pop("llama_slot", None)
            if provider.get("kind") == "llama.cpp" and llama_slot is not None:
                candidate_options["id_slot"] = llama_slot
            if provider.get("kind") == "ollama":
                context_lookup = getattr(client, "model_context_limit", None)
                if context_lookup and candidate_options.get("num_ctx"):
                    limit = await context_lookup(candidate_model)
                    if limit is not None:
                        requested_context = int(candidate_options["num_ctx"])
                        candidate_options["num_ctx"] = min(requested_context, limit)
                        if limit < requested_context:
                            from projects import ProjectStore

                            messages = candidate_options.get("messages")
                            if isinstance(messages, list):
                                reserved = int(candidate_options.get("num_predict")
                                               or MAX_REASONING_TOKENS) + 256
                                tool_chars = len(json.dumps(
                                    candidate_options.get("tools") or [],
                                    ensure_ascii=False,
                                ))
                                candidate_options["messages"] = ProjectStore.fit_context(
                                    messages, num_ctx=limit,
                                    reserve_tokens=reserved,
                                    extra_context_chars=tool_chars,
                                )
                stop_lookup = getattr(client, "cached_model_stop_sequences", None)
                if callable(stop_lookup):
                    stop_tokens = stop_lookup(candidate_model)
                    if stop_tokens:
                        candidate_options["stop_tokens"] = stop_tokens
                stream = client.stream_chat(model=candidate_model, **candidate_options)
            else:
                candidate_options.pop("keep_alive", None)
                context_limit, _context_source = await self._provider_context_limit(provider)
                requested_context = candidate_options.get("num_ctx")
                if (type(context_limit) is int and context_limit >= 256
                        and requested_context and context_limit < int(requested_context)):
                    candidate_options["num_ctx"] = context_limit
                    requested_output = int(candidate_options.get("num_predict")
                                           or MAX_REASONING_TOKENS)
                    output_cap = max(64, min(requested_output, context_limit // 3))
                    candidate_options["num_predict"] = output_cap
                    messages = candidate_options.get("messages")
                    if isinstance(messages, list):
                        from projects import ProjectStore

                        reserved = output_cap + min(256, max(32, context_limit // 16))
                        tool_chars = len(json.dumps(
                            candidate_options.get("tools") or [], ensure_ascii=False,
                        ))
                        candidate_options["messages"] = ProjectStore.fit_context(
                            messages, num_ctx=context_limit,
                            reserve_tokens=reserved,
                            extra_context_chars=tool_chars,
                        )
                stream = client.stream_chat(candidate_model, **candidate_options)
            async for ev in stream:
                if ev["kind"] == "error":
                    error = ev["message"]
                    break
                if ev["kind"] in {"content", "tool", "thinking"}:
                    content_started = True
                yield ev
            if not error:
                return

            retryable = any(
                marker in error.lower()
                for marker in (
                    "tokenlimit", "token limit", "429", "rate limit", "timeout",
                    "context length", "context_length", "max context", "too many tokens",
                    "request too large", "quota", "credit", "temporarily",
                    "unavailable", "verbindung", "stream endete unvollständig",
                    "stream endete ohne abschluss-chunk",
                )
            )
            if provider.get("kind") == "ollama":
                retryable = retryable or any(
                    marker in error.lower()
                    for marker in (
                        "nicht erreichbar", "not found", "model not found",
                        "connection", "verbindung", "failed to connect",
                    )
                )
            status = re.search(r"\bapi\s+(\d{3})\b", error.lower())
            if status:
                code = int(status.group(1))
                retryable = retryable or code in {402, 408, 409, 425, 429} or 500 <= code < 600
            if (retryable and local_fallback_pending and index == 0
                    and provider.get("kind") == "ollama"
                    and candidate_model != DEFAULT_MODEL):
                local_fallback_pending = False
                try:
                    installed = {m.get("id") for m in await self.ollama.models()}
                except Exception:
                    installed = set()
                if DEFAULT_MODEL in installed and DEFAULT_MODEL in TOOL_CAPABLE_LOCAL_MODELS:
                    unload = getattr(self.ollama, "unload_running_model", None)
                    if unload is not None:
                        try:
                            await unload(candidate_model)
                        except Exception:
                            pass
                    candidates.insert(index + 1, (
                        {"id": "ollama", "name": DEFAULT_MODEL, "kind": "ollama"},
                        DEFAULT_MODEL,
                    ))
            if (retryable and local_fallback_pending
                    and index + 1 >= len(candidates)):
                local_fallback_pending = False
                try:
                    installed = {m.get("id") for m in await self.ollama.models()}
                except Exception:
                    installed = set()
                if DEFAULT_MODEL in installed and DEFAULT_MODEL in TOOL_CAPABLE_LOCAL_MODELS:
                    candidates.append((
                        {"id": "ollama", "name": DEFAULT_MODEL, "kind": "ollama"},
                        DEFAULT_MODEL,
                    ))
            if index + 1 >= len(candidates) or not retryable:
                yield {"kind": "error", "message": error}
                return
            if content_started:
                yield {"kind": "reset"}
            yield {
                "kind": "retry",
                "message": f"{provider['name']} nicht verfügbar ({error}). Wechsle zu {candidates[index + 1][0]['name']}.",
            }
