"""Zweite Welle der Plattform-Erweiterungen.

Multi-Agenten-Orchestrierung, Modell-/Qualitaetssteuerung, Kontexttransfer,
lokale Vektorsuche, Sandbox-Richtlinien, SQLite, E2E, CI/CD und IDE-Adapter.
"""
from __future__ import annotations

import asyncio
import base64
import fnmatch
import heapq
import hashlib
import ipaddress
import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
import uuid
import urllib.error
import urllib.request
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from platform_tools import (
    MAX_RESULT, WORKFLOW_SAFE_TOOLS, _fail, _fmt_table, _load, _ok, _rel, _save,
)
from worker_memory_monitor import WORKER_MEMORY_MONITOR


def _json_arg(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value) if isinstance(value, str) and value.strip() else default
    except (ValueError, TypeError):
        return default


def _json_type_matches(value: Any, want: str) -> bool:
    """JSON-Schema-Typen - `number` akzeptiert auch 3, `integer` nicht 1.0."""
    if want == "string":
        return isinstance(value, str)
    if want == "boolean":
        return isinstance(value, bool)
    if want == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if want == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if want == "array":
        return isinstance(value, list)
    if want == "object":
        return isinstance(value, dict)
    if want == "null":
        return value is None
    return True


# ------------------------------------------------------- Multi-Agenten-Netz

def _subagent_thread(context: Any, role: str, task: str, model: str | None) -> dict[str, Any]:
    from subagents import run_subagent

    async def runner() -> dict[str, Any]:
        return await run_subagent(
            role=role, task=task, ollama=context.ollama,
            workspace=context._platform_ws, model=model or context.model,
            num_ctx=int(context.num_ctx or 32768),
            temperature=float(context.temperature),
            think=bool(context.think),
            reviewer_model=context.reviewer_model,
        )

    return asyncio.run(runner())


def agent_mesh_tool(
    ws: Any, *, context: Any = None, action: str = "roles", team: str = "",
    role: str = "", task: str = "", model: str = "", tasks: Any = "",
) -> tuple[bool, str]:
    """Rollen, Teams, parallele Subagenten, Konflikte und Neustarts verwalten."""
    action = str(action or "roles").strip().casefold()
    teams = _load(ws, "agent_teams", {})
    history = _load(ws, "agent_runs", [])
    try:
        if action in {"roles", "list_roles"}:
            from subagents import AGENT_ROLES
            rows = [{"role": name, "read_only": "ja" if spec["read_only"] else "nein",
                     "description": spec["description"][:70]}
                    for name, spec in sorted(AGENT_ROLES.items())]
            return _ok(_fmt_table(rows, ["role", "read_only", "description"]))
        if action in {"team_create", "create"}:
            if not team:
                return _fail("team wird benoetigt.")
            teams[team] = {"members": [m.strip() for m in role.split(",") if m.strip()][:20],
                           "created": time.strftime("%Y-%m-%d %H:%M:%S")}
            _save(ws, "agent_teams", teams)
            return _ok(f"Team '{team}' angelegt.")
        if action in {"team_list", "teams"}:
            rows = [{"team": k, "members": ",".join(v.get("members", []))}
                    for k, v in sorted(teams.items())]
            return _ok(_fmt_table(rows, ["team", "members"]))
        if action in {"run_parallel", "parallel"}:
            jobs = _json_arg(tasks, [])
            if not isinstance(jobs, list) or not jobs:
                return _fail("tasks muss eine Liste von {role, task, model?} sein.")
            if len(jobs) > 8:
                return _fail("Maximal 8 parallele Agenten.")
            if context is None or getattr(context, "ollama", None) is None:
                return _fail("Fuer parallele Subagenten fehlt der Ollama-Kontext.")
            from subagents import validate_role
            prepared = []
            for job in jobs:
                if not isinstance(job, dict) or not job.get("task"):
                    return _fail("Jeder Job braucht role und task.")
                prepared.append((validate_role(str(job.get("role", "general"))),
                                 str(job["task"])[:8000], str(job.get("model") or "")))
            context._platform_ws = ws
            with ThreadPoolExecutor(max_workers=len(prepared)) as pool:
                results = list(pool.map(
                    lambda job: _subagent_thread(context, *job), prepared))
            records = []
            for (used_role, used_task, used_model), result in zip(prepared, results):
                records.append({
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "role": used_role,
                    "model": used_model or str(getattr(context, "model", "")),
                    "task": used_task[:500], "summary": str(result.get("summary", ""))[:4000],
                    "tools_used": sorted(result.get("tools_used", [])),
                    "mutated": bool(result.get("mutated")),
                })
            # Konfliktheuristik: zwei Agents schreiben im selben Lauf dieselbe
            # Datei. Das ist ein Hinweis, kein verifizierter Konflikt.
            mentioned: dict[str, list[str]] = {}
            pattern = re.compile(r"[A-Za-z0-9_./-]+\.(?:py|js|ts|cpp|h|md|json|html)\b")
            for record in records:
                if not record["mutated"]:
                    continue
                for name in set(pattern.findall(record["summary"])):
                    mentioned.setdefault(Path(name).name.casefold(), []).append(record["role"])
            conflicts = {name: roles for name, roles in mentioned.items() if len(set(roles)) > 1}
            run_id = f"M{len(history) + 1:04d}"
            history.append({"id": run_id, "records": records,
                            "conflicts": conflicts, "team": team})
            _save(ws, "agent_runs", history[-100:])
            text = f"Parallellauf {run_id} ({len(records)} Agenten):\n\n" + "\n\n".join(
                f"[{r['role']}] {r['summary'][:1200]}" for r in records)
            if conflicts:
                text += "\n\nMOEGLICHE KONFLIKTE (Hypothese): " + json.dumps(
                    conflicts, ensure_ascii=False)
            return _ok(text)
        if action in {"history", "runs"}:
            rows = [{"id": str(r.get("id")), "team": str(r.get("team", "")),
                     "agents": str(len(r.get("records", []))),
                     "conflicts": str(len(r.get("conflicts", {})))}
                    for r in history[-max(1, min(int(50), 200)):]]
            return _ok(_fmt_table(rows, ["id", "team", "agents", "conflicts"]))
        if action == "restart":
            target = next((r for r in history if str(r.get("id")) == role), None)
            if target is None:
                return _fail(f"Kein Agentenlauf mit ID {role}.")
            return _ok("Neustart-Daten: " + json.dumps(target["records"][:2], ensure_ascii=False)
                       + "\nWiederhole mit run_parallel und exakt diesen Rollen/Auftraegen.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Agent-Mesh-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Mesh-Aktion: {action}")


# -------------------------------------------------------------- Modellsteuerung

def model_tool(
    ws: Any, *, action: str = "quality", model: str = "", schema: Any = "",
    payload: Any = "", text: str = "", retries: int = 0,
) -> tuple[bool, str]:
    """Modellwechsel-Wunsch, strukturierte Ausgaben, Rate Limits, Qualitaetsscore."""
    action = str(action or "quality").strip().casefold()
    switches = _load(ws, "model_switches", [])
    rates = _load(ws, "rate_limits", {})
    try:
        if action == "switch":
            if not model:
                return _fail("model wird benoetigt.")
            switches.append({"ts": time.time(), "model": model})
            _save(ws, "model_switches", switches[-200:])
            return _ok(
                f"Modellwechsel-Wunsch '{model}' protokolliert. Der Wechsel wird beim "
                "naechsten Chat-Aufruf bzw. ueber die UI uebernommen; ein laufender "
                "Modellaufruf wird nicht unterbrochen."
            )
        if action == "history":
            rows = [{"zeit": time.strftime("%H:%M:%S", time.localtime(float(s["ts"]))),
                     "modell": str(s.get("model", ""))} for s in switches[-30:]]
            return _ok(_fmt_table(rows, ["zeit", "modell"]))
        if action in {"structured", "validate"}:
            data = _json_arg(payload, None)
            spec = _json_arg(schema, {})
            if data is None:
                return _fail("payload muss gueltiges JSON sein.")
            if not isinstance(spec, dict) or not spec:
                return _ok("Gueltiges JSON erkannt (kein Schema angegeben):\n"
                           + json.dumps(data, ensure_ascii=False, indent=2)[:MAX_RESULT])
            errors = []
            required = spec.get("required") or []
            if isinstance(data, dict):
                for key in required:
                    if key not in data:
                        errors.append(f"fehlt: {key}")
                for key, expected in (spec.get("properties") or {}).items():
                    if key in data and isinstance(expected, dict):
                        want = expected.get("type")
                        actual = type(data[key]).__name__
                        if want and not _json_type_matches(data[key], want):
                            errors.append(f"{key}: erwartet {want}, erhalten {actual}")
            elif required:
                errors.append("payload ist kein Objekt, required kann nicht geprueft werden")
            if errors:
                return _fail("Schema verletzt: " + "; ".join(errors))
            return _ok("Schema gueltig:\n" + json.dumps(data, ensure_ascii=False, indent=2)[:MAX_RESULT])
        if action == "rate_limit":
            provider = model or "default"
            entry = rates.setdefault(provider, {"events": 0, "last": 0})
            entry["events"] = int(entry.get("events", 0)) + 1
            entry["last"] = time.time()
            _save(ws, "rate_limits", rates)
            delay = min(60.0, 2 ** min(int(retries or 0), 6))
            return _ok(f"Rate-Limit-Ereignis fuer {provider} erfasst. "
                       f"Empfohlene Wartezeit: {delay:.0f}s (exponentiell, gedeckelt).")
        if action == "quality":
            checks = {
                "datei_zeile": bool(re.search(r"\b[A-Za-z0-9_./-]+\.(?:py|js|ts|cpp|h):\d+\b", text)),
                "testnachweis": bool(re.search(r"\b(?:pytest|unittest|run_tests|bestanden|passed)\b", text, re.I)),
                "quellen": bool(re.search(r"https?://", text)),
                "begruendung": len(text) > 160,
                "keine_leeraussage": bool(re.search(r"[A-Za-zÄÖÜäöü]{4,}", text)),
            }
            score = round(100 * sum(checks.values()) / len(checks))
            rows = [{"kriterium": k, "erfuellt": "ja" if v else "nein"}
                    for k, v in checks.items()]
            return _ok(f"Qualitaetsscore: {score}/100 (heuristisch)\n"
                       + _fmt_table(rows, ["kriterium", "erfuellt"]))
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Modellfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Modell-Aktion: {action}")


# ------------------------------------------------------ Kontext und Vektoren

def context_tool(
    ws: Any, *, action: str = "list", name: str = "", content: str = "",
    limit: int = 30,
) -> tuple[bool, str]:
    """Kontextpakete zwischen Agenten uebertragen und Entscheidungen speichern."""
    action = str(action or "list").strip().casefold()
    packets = _load(ws, "context_packets", {})
    decisions = _load(ws, "decisions", [])
    try:
        if action in {"save", "put", "export"}:
            if not name or not content:
                return _fail("name und content werden benoetigt.")
            packets[name[:100]] = {"content": content[:20000], "ts": time.time()}
            _save(ws, "context_packets", packets)
            return _ok(f"Kontextpaket '{name}' gespeichert.")
        if action in {"load", "get", "import"}:
            if name not in packets:
                return _fail(f"Kein Kontextpaket: {name}")
            return _ok(packets[name]["content"])
        if action in {"list", "packets"}:
            rows = [{"name": k, "bytes": str(len(str(v.get("content", ""))))}
                    for k, v in sorted(packets.items())][:max(1, min(int(limit or 30), 200))]
            return _ok(_fmt_table(rows, ["name", "bytes"]))
        if action in {"decide", "decision"}:
            if not content:
                return _fail("Entscheidungstext wird benoetigt.")
            decisions.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "name": name[:100], "text": content[:4000]})
            _save(ws, "decisions", decisions[-1000:])
            return _ok(f"Entscheidung gespeichert: {content[:120]}")
        if action in {"decisions", "history"}:
            rows = [{"zeit": str(d.get("ts", "")), "name": str(d.get("name", "")),
                     "text": str(d.get("text", ""))[:70]}
                    for d in decisions[-max(1, min(int(limit or 30), 200)):]]
            return _ok(_fmt_table(rows, ["zeit", "name", "text"]))
        if action == "prune":
            # Entfernt nur duplizierte Zeilen in gespeicherten Paketen.
            removed = 0
            for key, packet in packets.items():
                lines = str(packet.get("content", "")).splitlines()
                seen, unique = set(), []
                for line in lines:
                    if line.strip() and line in seen:
                        removed += 1
                        continue
                    seen.add(line)
                    unique.append(line)
                packet["content"] = "\n".join(unique)
            _save(ws, "context_packets", packets)
            return _ok(f"{removed} doppelte Zeilen aus Kontextpaketen entfernt.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Kontextfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Kontext-Aktion: {action}")


def _tokens(text: str) -> Counter:
    return Counter(re.findall(r"[\wÄÖÜäöüß]{3,}", text.casefold()))


_VECTOR_INDEX_FILE_LIMIT = 3_000
_VECTOR_INDEX_ENTRY_LIMIT = 15_000
_VECTOR_INDEX_FILE_BYTES = 8_000_000
_VECTOR_INDEX_TOTAL_BYTES = 64_000_000
_VECTOR_INDEX_COLLECTION_ROWS = 20_000
_VECTOR_EVALUATION_OUTPUT_CHARS = 8_500
_VECTOR_INDEX_EXTENSIONS = frozenset({
    ".py", ".js", ".ts", ".md", ".txt", ".html", ".json",
})
_VECTOR_LANGUAGE_BY_EXT = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".md": "markdown", ".txt": "text", ".html": "html", ".json": "json",
}
_VECTOR_LANGUAGE_ALIASES = {
    "py": "python", "js": "javascript", "ts": "typescript",
    "md": "markdown", "txt": "text",
}


def _normalize_vector_filters(
    *, language: str, path_filter: str, version: str, file_type: str,
) -> tuple[str, str, str, str]:
    values = {
        "language": language, "path_filter": path_filter,
        "version": version, "file_type": file_type,
    }
    if any(not isinstance(value, str) for value in values.values()):
        raise ValueError("Metadatafilter muessen Zeichenketten sein.")
    language = language.strip().casefold()
    language = _VECTOR_LANGUAGE_ALIASES.get(language, language)
    supported_languages = set(_VECTOR_LANGUAGE_BY_EXT.values())
    if language and language not in supported_languages:
        raise ValueError(
            "language wird nicht indexiert; unterstuetzt: "
            + ", ".join(sorted(supported_languages)) + "."
        )

    path_filter = path_filter.strip().replace("\\", "/")
    if len(path_filter) > 500 or "\x00" in path_filter:
        raise ValueError("path_filter darf hoechstens 500 Zeichen enthalten.")
    if path_filter and (
        path_filter.startswith("/")
        or re.match(r"^[A-Za-z]:", path_filter)
        or any(segment == ".." for segment in path_filter.split("/"))
    ):
        raise ValueError("path_filter muss relativ zum Workspace bleiben und darf kein '..' enthalten.")
    path_filter = path_filter.removeprefix("./").rstrip("/").casefold()
    if path_filter == ".":
        path_filter = ""

    file_type = file_type.strip().casefold()
    if file_type and not file_type.startswith("."):
        file_type = "." + file_type
    if file_type and file_type not in _VECTOR_INDEX_EXTENSIONS:
        raise ValueError(
            "file_type wird nicht indexiert; unterstuetzt: "
            + ", ".join(sorted(_VECTOR_INDEX_EXTENSIONS)) + "."
        )

    version = version.strip().casefold()
    if version and not re.fullmatch(r"[0-9a-f]{8,64}", version):
        raise ValueError("version muss ein SHA-256-Praefix mit 8 bis 64 Hex-Zeichen sein.")
    return language, path_filter, version, file_type


def _vector_path_matches(path: str, pattern: str) -> bool:
    normalized = path.replace("\\", "/").casefold()
    if not pattern:
        return True
    if any(char in pattern for char in "*?["):
        return fnmatch.fnmatchcase(normalized, pattern)
    return normalized == pattern or normalized.startswith(pattern.rstrip("/") + "/")


_VECTOR_EMBEDDING_BATCH = 24
_VECTOR_EMBEDDING_MAX_DIMENSIONS = 8192
_VECTOR_EMBEDDING_COLLECTION_BYTES = 32_000_000
_VECTOR_EMBEDDING_SCHEMA = 1
_VECTOR_EMBEDDING_MODEL = "nomic-embed-text:latest"
_VECTOR_EMBEDDING_CACHE_ENTRIES = 4_096
_VECTOR_EMBEDDING_CACHE_BYTES = 12_000_000
_VECTOR_RUNTIME_EMBEDDING_CACHE_ENTRIES = 2_048
_VECTOR_RUNTIME_EMBEDDING_CACHE_BYTES = 12_000_000
_VECTOR_RUNTIME_EMBEDDING_CACHE: OrderedDict[str, tuple[int, bytes]] = OrderedDict()
_VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE = 0
_VECTOR_RUNTIME_EMBEDDING_CACHE_LOCK = threading.Lock()


def clear_runtime_embedding_cache() -> dict[str, int]:
    """Gibt den RAM-LRU der lokalen Embeddings bei Speicherdruck frei."""
    global _VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE
    with _VECTOR_RUNTIME_EMBEDDING_CACHE_LOCK:
        entries = len(_VECTOR_RUNTIME_EMBEDDING_CACHE)
        freed_bytes = int(_VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE)
        _VECTOR_RUNTIME_EMBEDDING_CACHE.clear()
        _VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE = 0
    return {"entries": entries, "bytes": freed_bytes}


def _embedding_cache_key(content_sha256: str, model: str, model_digest: str) -> str:
    payload = f"{_VECTOR_EMBEDDING_SCHEMA}\0{model}\0{model_digest}\0{content_sha256}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validated_embedding_cache(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict) or value.get("schema") != _VECTOR_EMBEDDING_SCHEMA:
        return {}
    entries = value.get("entries")
    if not isinstance(entries, dict):
        return {}
    valid: dict[str, dict[str, Any]] = {}
    used_bytes = 0
    for key, row in entries.items():
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
            continue
        if not isinstance(row, dict):
            continue
        content_sha = row.get("content_sha256")
        model = row.get("model")
        digest = row.get("model_digest")
        dimensions = row.get("dimensions")
        encoded = row.get("embedding_q8")
        if (not isinstance(content_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", content_sha)
                or not isinstance(model, str) or not model or len(model) > 160
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(dimensions) is not int or not 1 <= dimensions <= _VECTOR_EMBEDDING_MAX_DIMENSIONS
                or _decode_embedding_q8(encoded, dimensions) is None
                or key != _embedding_cache_key(content_sha, model, digest)):
            continue
        row_bytes = len(encoded)
        if len(valid) >= _VECTOR_EMBEDDING_CACHE_ENTRIES or used_bytes + row_bytes > _VECTOR_EMBEDDING_CACHE_BYTES:
            continue
        valid[key] = {
            "content_sha256": content_sha,
            "model": model,
            "model_digest": digest,
            "dimensions": dimensions,
            "embedding_q8": encoded,
        }
        used_bytes += row_bytes
    return valid


def _local_embedding_vectors(
    texts: list[str], model: str = _VECTOR_EMBEDDING_MODEL,
) -> tuple[str, list[list[float]]]:
    global _VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE
    base_url = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").casefold()
    try:
        local_host = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local_host = False
    if (parsed.scheme != "http" or not local_host or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Embeddingzugriff ist nur ueber den lokalen Ollama-Dienst erlaubt.")
    if not isinstance(model, str) or not model.strip() or len(model) > 160:
        raise ValueError("Ein gueltiger lokaler Embedding-Modellname wird benoetigt.")
    model = model.strip()
    with httpx.Client(timeout=httpx.Timeout(60.0, connect=5.0), trust_env=False) as client:
        tags_response = client.get(f"{base_url}/api/tags")
        tags_response.raise_for_status()
        tags_payload = tags_response.json()
        tags = tags_payload.get("models") if isinstance(tags_payload, dict) else None
        if not isinstance(tags, list):
            raise ValueError("Ollama lieferte keine gueltige lokale Modellliste.")
        model_row = next((row for row in tags if isinstance(row, dict)
                          and str(row.get("name") or row.get("model") or "") == model), None)
        digest = str(model_row.get("digest") or "") if model_row else ""
        if not model_row:
            raise ValueError(f"Lokales Embedding-Modell nicht installiert: {model}.")
        digest_match = re.fullmatch(r"(?:sha256:)?([0-9a-fA-F]{64})", digest)
        if not digest_match:
            raise ValueError("Ollama lieferte keinen gueltigen SHA-256-Modellfingerabdruck.")
        digest = digest_match.group(1).lower()
        vectors: list[list[float] | None] = [None] * len(texts)
        misses: list[tuple[int, str, str]] = []
        for index, text in enumerate(texts):
            text_sha = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
            cache_key = _embedding_cache_key(text_sha, model, digest)
            with _VECTOR_RUNTIME_EMBEDDING_CACHE_LOCK:
                cached = _VECTOR_RUNTIME_EMBEDDING_CACHE.pop(cache_key, None)
                if cached is not None:
                    _VECTOR_RUNTIME_EMBEDDING_CACHE[cache_key] = cached
            if cached is None:
                misses.append((index, text, cache_key))
                continue
            dimensions, packed = cached
            values = list(struct.unpack("<" + "d" * dimensions, packed))
            vectors[index] = values
        expected_dimensions = next(
            (len(vector) for vector in vectors if vector is not None), 0,
        )
        for offset in range(0, len(misses), _VECTOR_EMBEDDING_BATCH):
            batch_rows = misses[offset:offset + _VECTOR_EMBEDDING_BATCH]
            batch = [row[1] for row in batch_rows]
            response = client.post(
                f"{base_url}/api/embed",
                json={"model": model, "input": batch, "options": {"num_gpu": 0}},
            )
            response.raise_for_status()
            payload = response.json()
            batch_vectors = payload.get("embeddings") if isinstance(payload, dict) else None
            if not isinstance(batch_vectors, list) or len(batch_vectors) != len(batch):
                raise ValueError("Ollama lieferte eine unvollstaendige Embedding-Antwort.")
            for (index, _text, cache_key), vector in zip(batch_rows, batch_vectors):
                if not isinstance(vector, list) or not vector or len(vector) > _VECTOR_EMBEDDING_MAX_DIMENSIONS:
                    raise ValueError("Ollama lieferte einen ungueltigen Embedding-Vektor.")
                values = [float(value) for value in vector]
                if not all(math.isfinite(value) for value in values):
                    raise ValueError("Ollama lieferte nicht-endliche Embedding-Werte.")
                if expected_dimensions and len(values) != expected_dimensions:
                    raise ValueError("Ollama lieferte uneinheitliche Embedding-Dimensionen.")
                if math.sqrt(sum(value * value for value in values)) == 0:
                    raise ValueError("Ollama lieferte einen leeren Embedding-Vektor.")
                expected_dimensions = len(values)
                vectors[index] = values
                try:
                    packed = struct.pack("<" + "d" * len(values), *values)
                except (OverflowError, struct.error):
                    continue
                with _VECTOR_RUNTIME_EMBEDDING_CACHE_LOCK:
                    previous = _VECTOR_RUNTIME_EMBEDDING_CACHE.pop(cache_key, None)
                    if previous is not None:
                        _VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE -= len(previous[1])
                    _VECTOR_RUNTIME_EMBEDDING_CACHE[cache_key] = (len(values), packed)
                    _VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE += len(packed)
                    while (_VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE > _VECTOR_RUNTIME_EMBEDDING_CACHE_BYTES
                           or len(_VECTOR_RUNTIME_EMBEDDING_CACHE)
                           > _VECTOR_RUNTIME_EMBEDDING_CACHE_ENTRIES):
                        _, evicted = _VECTOR_RUNTIME_EMBEDDING_CACHE.popitem(last=False)
                        _VECTOR_RUNTIME_EMBEDDING_CACHE_SIZE -= len(evicted[1])
    if any(vector is None for vector in vectors):
        raise ValueError("Ollama lieferte nicht fuer alle Texte einen Embedding-Vektor.")
    return digest, [vector for vector in vectors if vector is not None]


def _encode_embedding_q8(values: list[float]) -> str:
    norm = math.sqrt(sum(float(value) * float(value) for value in values))
    if not values or not math.isfinite(norm) or norm <= 0:
        raise ValueError("Embedding-Vektor kann nicht normalisiert werden.")
    quantized = bytes(
        max(-127, min(127, round(float(value) / norm * 127))) & 0xFF
        for value in values
    )
    return base64.b64encode(quantized).decode("ascii")


def _decode_embedding_q8(value: Any, dimensions: Any) -> list[int] | None:
    if not isinstance(value, str) or type(dimensions) is not int or not 1 <= dimensions <= _VECTOR_EMBEDDING_MAX_DIMENSIONS:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw) != dimensions:
        return None
    return [item if item < 128 else item - 256 for item in raw]


def _embedding_cosine_q8(left: list[int], right: list[int]) -> float:
    if len(left) != len(right) or not left:
        return -1.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0 or right_norm == 0:
        return -1.0
    return dot / (left_norm * right_norm)


def _rerank_local_candidates(query: str, documents: list[str]) -> list[tuple[int, float]]:
    from llama_cpp_runtime import LLAMA_CPP_RERANK_RUNTIME

    status = LLAMA_CPP_RERANK_RUNTIME.status()
    base_url = status.get("base_url")
    if status.get("running") is not True or status.get("reranking") is not True:
        raise ValueError(
            "Lokaler Reranker ist nicht gestartet. Zuerst reranker_tool(action='start') "
            "mit llama-server und dem GGUF-Reranker aufrufen."
        )
    parsed = urlparse(str(base_url or ""))
    host = (parsed.hostname or "").casefold()
    try:
        local_host = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local_host = False
    if (parsed.scheme != "http" or not local_host or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not parsed.path.endswith("/v1")):
        raise ValueError("Der Reranker muss an einem lokalen llama.cpp /v1-Endpunkt laufen.")
    model = str(status.get("model_id") or "")
    payload = {
        "query": query[:4000], "documents": [str(document)[:5000] for document in documents],
        "top_n": len(documents), "model": model,
    }
    with httpx.Client(timeout=httpx.Timeout(90.0, connect=2.0), trust_env=False) as client:
        response = client.post(f"{str(base_url).rstrip('/')}/rerank", json=payload)
        response.raise_for_status()
        body = response.json()
    rows = body.get("results") if isinstance(body, dict) else None
    if not isinstance(rows, list) or len(rows) != len(documents):
        raise ValueError("Reranker lieferte keine vollstaendige Rangliste.")
    result: list[tuple[int, float]] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Reranker lieferte einen ungueltigen Ranglisteneintrag.")
        index = row.get("index")
        score = row.get("relevance_score", row.get("score"))
        if type(index) is not int or not 0 <= index < len(documents) or index in seen:
            raise ValueError("Reranker lieferte doppelte oder ungueltige Dokumentindizes.")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
            raise ValueError("Reranker lieferte einen ungueltigen Relevanzwert.")
        seen.add(index)
        result.append((index, float(score)))
    if seen != set(range(len(documents))):
        raise ValueError("Reranker liess Kandidaten in seiner Rangliste aus.")
    return result


def _load_reranker_status() -> dict[str, Any]:
    from llama_cpp_runtime import LLAMA_CPP_RERANK_RUNTIME

    return LLAMA_CPP_RERANK_RUNTIME.status()


def reranker_tool(
    ws: Any = None, *, action: str = "status", server_path: str = "",
    model_path: str = "", port: int = 9932, threads: int = 4,
) -> tuple[bool, str]:
    """Start, inspect, or stop the local CPU-only llama.cpp reranker."""
    from llama_cpp_runtime import LLAMA_CPP_RERANK_RUNTIME, LlamaCppRuntimeError

    action = str(action or "status").strip().casefold()
    started_pid: int | None = None
    try:
        if action == "status":
            return _ok(json.dumps(LLAMA_CPP_RERANK_RUNTIME.status(), ensure_ascii=False))
        if action == "stop":
            result = LLAMA_CPP_RERANK_RUNTIME.stop()
            return _ok("Lokaler Reranker beendet." if result.get("stopped")
                       else "Es lief kein lokaler Reranker.")
        if action != "start":
            return _fail("action muss start, status oder stop sein.")
        if not server_path or not model_path:
            return _fail("start benoetigt server_path und model_path (llama-server + GGUF-Reranker).")
        if type(threads) is not int or not 1 <= threads <= 16:
            return _fail("threads muss zwischen 1 und 16 liegen.")
        started = LLAMA_CPP_RERANK_RUNTIME.start(
            server_path, model_path, context=8192, threads=threads,
            gpu_layers=0, port=port, reranking=True,
        )
        started_pid = started.get("pid") if type(started.get("pid")) is int else None
        base_url = str(started.get("base_url") or "")
        health_url = base_url.removesuffix("/v1") + "/health"
        deadline = time.monotonic() + 120.0
        last_error = "Server wird noch geladen."
        with httpx.Client(timeout=httpx.Timeout(1.5, connect=0.5), trust_env=False) as client:
            while time.monotonic() < deadline:
                current = LLAMA_CPP_RERANK_RUNTIME.status()
                if current.get("running") is not True:
                    detail = str(current.get("failure_detail") or last_error)
                    raise LlamaCppRuntimeError(
                        f"llama-server fuer Reranking wurde beendet: {detail[-1200:]}"
                    )
                try:
                    response = client.get(health_url)
                    if response.is_success:
                        after_health = LLAMA_CPP_RERANK_RUNTIME.status()
                        if (after_health.get("running") is not True
                                or after_health.get("pid") != started_pid
                                or after_health.get("reranking") is not True):
                            raise LlamaCppRuntimeError(
                                "Reranker-Prozess wurde waehrend der Bereitschaftspruefung beendet."
                            )
                        models_response = client.get(f"{base_url}/models")
                        models_response.raise_for_status()
                        models_payload = models_response.json()
                        model_rows = models_payload.get("data") if isinstance(models_payload, dict) else None
                        expected_model = os.path.normcase(str(after_health.get("model_path") or ""))
                        reported_models = [
                            os.path.normcase(str(row.get("id") or ""))
                            for row in model_rows if isinstance(row, dict)
                        ] if isinstance(model_rows, list) else []
                        if not expected_model or expected_model not in reported_models:
                            raise LlamaCppRuntimeError(
                                "Der lokale /v1/models-Endpunkt meldet nicht das gestartete GGUF-Modell."
                            )
                        return _ok(
                            f"Lokaler Reranker bereit: {current.get('model_id')} "
                            f"unter {base_url}; CPU-only, {threads} Threads."
                        )
                    last_error = f"Health-Endpunkt antwortete mit HTTP {response.status_code}."
                except httpx.HTTPError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(0.25)
        LLAMA_CPP_RERANK_RUNTIME.stop()
        return _fail(f"Lokaler Reranker wurde nicht rechtzeitig bereit: {last_error}")
    except Exception as exc:
        if started_pid is not None:
            try:
                current = LLAMA_CPP_RERANK_RUNTIME.status()
                if current.get("pid") == started_pid:
                    LLAMA_CPP_RERANK_RUNTIME.stop()
            except Exception:
                pass
        return _fail(f"Lokaler Reranker fehlgeschlagen: {type(exc).__name__}: {exc}")


_VECTOR_INDEX_PRIORITIES = {"low": 0, "normal": 1, "high": 2, "critical": 3}
_VECTOR_INDEX_WRITE_LOCK = threading.RLock()


class _BackgroundVectorIndexJobs:
    """Single-worker, priority-ordered vector indexing with cooperative cancel."""

    def __init__(self, runner=None):
        self._runner = runner
        self._condition = threading.Condition(threading.RLock())
        self._queue: list[tuple[int, int, str, int]] = []
        self._jobs: dict[str, dict[str, Any]] = {}
        self._active_keys: dict[tuple[str, str, str, str, str], str] = {}
        self._sequence = 0
        self._worker: threading.Thread | None = None
        self._closed = False

    @staticmethod
    def _public(job: dict[str, Any]) -> dict[str, Any]:
        return {
            "job_id": job["job_id"], "state": job["state"],
            "priority": job["priority"], "path": job["path"],
            "collection": job["collection"], "mode": job["mode"],
            "created_at": job["created_at"], "started_at": job.get("started_at"),
            "finished_at": job.get("finished_at"),
            "progress": dict(job["progress"]), "result": job.get("result", ""),
            "deduplicated": bool(job.get("deduplicated", False)),
            "cancel_reason": job.get("cancel_reason", ""),
        }

    def _queue_position(self, job_id: str) -> int | None:
        active = sorted(
            (priority, sequence, queued_id)
            for priority, sequence, queued_id, token in self._queue
            if (queued_id in self._jobs
                and self._jobs[queued_id]["state"] == "queued"
                and self._jobs[queued_id]["queue_token"] == token)
        )
        for index, (_priority, _sequence, queued_id) in enumerate(active, start=1):
            if queued_id == job_id:
                return index
        return None

    def submit(self, ws: Any, options: dict[str, Any], priority: str) -> tuple[bool, str]:
        priority_name = str(priority or "normal").strip().casefold()
        if priority_name not in _VECTOR_INDEX_PRIORITIES:
            return _fail("priority muss low, normal, high oder critical sein.")
        path = str(options.get("path") or ".")
        collection = str(options.get("collection") or "default")
        mode = str(options.get("mode") or "lexical").casefold()
        try:
            root_key = os.path.normcase(str(ws.root.resolve()))
        except (OSError, AttributeError):
            return _fail("Workspace fuer Hintergrundindexierung ist nicht verfuegbar.")
        key = (
            root_key, path.replace("\\", "/").casefold(), collection.casefold(),
            mode, str(options.get("embedding_model") or "").casefold(),
        )
        with self._condition:
            if self._closed:
                if self._worker is not None and self._worker.is_alive():
                    return _fail("Hintergrundindexierung wird beim Herunterfahren beendet.")
                self._closed = False
                self._worker = None
            existing_id = self._active_keys.get(key)
            existing = self._jobs.get(existing_id or "")
            if existing is not None and existing["state"] in {"queued", "running", "cancelling"}:
                existing["deduplicated"] = True
                current_rank = _VECTOR_INDEX_PRIORITIES[existing["priority"]]
                new_rank = _VECTOR_INDEX_PRIORITIES[priority_name]
                if existing["state"] == "queued" and new_rank > current_rank:
                    existing["priority"] = priority_name
                    existing["queue_token"] += 1
                    self._sequence += 1
                    existing["sequence"] = self._sequence
                    heapq.heappush(self._queue, (
                        -new_rank, self._sequence, existing_id, existing["queue_token"],
                    ))
                    self._condition.notify()
                public = self._public(existing)
                public["queue_position"] = self._queue_position(existing_id)
                return _ok(json.dumps(public, ensure_ascii=False, separators=(",", ":")))

            job_id = "IDX-" + uuid.uuid4().hex[:12]
            job = {
                "job_id": job_id, "state": "queued", "priority": priority_name,
                "path": path[:512], "collection": collection[:128], "mode": mode,
                "options": dict(options), "workspace": ws,
                "cancel_event": threading.Event(), "key": key,
                "created_at": time.time(), "progress": {
                    "phase": "queued", "entries_visited": 0, "files_processed": 0,
                    "chunks_prepared": 0,
                },
                "result": "", "queue_token": 1, "deduplicated": False,
            }
            self._sequence += 1
            job["sequence"] = self._sequence
            self._jobs[job_id] = job
            self._active_keys[key] = job_id
            heapq.heappush(self._queue, (
                -_VECTOR_INDEX_PRIORITIES[priority_name], self._sequence,
                job_id, job["queue_token"],
            ))
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._work, name="InflictionVectorIndex", daemon=True,
                )
                self._worker.start()
            self._condition.notify()
            public = self._public(job)
            public["queue_position"] = self._queue_position(job_id)
            return _ok(json.dumps(public, ensure_ascii=False, separators=(",", ":")))

    def status(self, job_id: str = "") -> tuple[bool, str]:
        with self._condition:
            if job_id:
                job = self._jobs.get(str(job_id))
                if job is None:
                    return _fail(f"Unbekannter Indexjob: {job_id}")
                result = self._public(job)
                result["queue_position"] = self._queue_position(str(job_id))
            else:
                result = [self._public(job) for job in
                          sorted(self._jobs.values(), key=lambda row: row["created_at"])[-50:]]
            return _ok(json.dumps(result, ensure_ascii=False, separators=(",", ":")))

    def cancel(self, job_id: str) -> tuple[bool, str]:
        with self._condition:
            job = self._jobs.get(str(job_id))
            if job is None:
                return _fail(f"Unbekannter Indexjob: {job_id}")
            if job["state"] == "queued":
                job["cancel_event"].set()
                job["state"] = "cancelled"
                job["progress"]["phase"] = "cancelled"
                job["finished_at"] = time.time()
                if self._active_keys.get(job["key"]) == job["job_id"]:
                    self._active_keys.pop(job["key"], None)
            elif job["state"] == "running":
                job["cancel_event"].set()
                job["state"] = "cancelling"
                job["progress"]["phase"] = "cancelling"
            elif job["state"] == "cancelling":
                pass
            else:
                return _ok(json.dumps(self._public(job), ensure_ascii=False,
                                      separators=(",", ":")))
            self._condition.notify_all()
            return _ok(json.dumps(self._public(job), ensure_ascii=False,
                                  separators=(",", ":")))

    def cancel_for_memory_pressure(self, *, keep_critical: bool = True) -> dict[str, Any]:
        """Bricht nicht-kritische Indexarbeit kooperativ ab.

        Kein harter Prozesskill: laufende Runner erhalten nur das cancel_event
        und beenden sich an ihrer nächsten Prüfstelle. Critical-Jobs bleiben
        unangetastet, damit eine explizit priorisierte Indexierung nicht durch
        Speicherdruck-Nebenwirkungen verloren geht.
        """
        cancelled: list[str] = []
        kept: list[str] = []
        with self._condition:
            for job in self._jobs.values():
                if keep_critical and job["priority"] == "critical":
                    kept.append(job["job_id"])
                    continue
                state = job["state"]
                if state not in {"queued", "running", "cancelling"}:
                    continue
                job["cancel_event"].set()
                job["cancel_reason"] = "memory_pressure"
                if state == "queued":
                    job["state"] = "cancelled"
                    job["progress"]["phase"] = "cancelled"
                    job["finished_at"] = time.time()
                    if self._active_keys.get(job["key"]) == job["job_id"]:
                        self._active_keys.pop(job["key"], None)
                else:
                    job["state"] = "cancelling"
                    job["progress"]["phase"] = "cancelling"
                cancelled.append(job["job_id"])
            self._condition.notify_all()
        return {"cancelled": cancelled, "kept": kept}

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._condition:
            self._closed = True
            for job in self._jobs.values():
                if job["state"] == "queued":
                    job["cancel_event"].set()
                    job["state"] = "cancelled"
                    job["progress"]["phase"] = "cancelled"
                    job["finished_at"] = time.time()
                    if self._active_keys.get(job["key"]) == job["job_id"]:
                        self._active_keys.pop(job["key"], None)
                elif job["state"] == "running":
                    job["cancel_event"].set()
                    job["state"] = "cancelling"
                    job["progress"]["phase"] = "cancelling"
            worker = self._worker
            self._condition.notify_all()
        if worker is not None and worker is not threading.current_thread():
            worker.join(max(0.0, float(timeout)))

    def _work(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed and not self._queue:
                    return
                _priority, _sequence, job_id, token = heapq.heappop(self._queue)
                job = self._jobs.get(job_id)
                if (job is None or job["queue_token"] != token
                        or job["state"] != "queued"):
                    continue
                if job["cancel_event"].is_set():
                    job["state"] = "cancelled"
                    job["progress"]["phase"] = "cancelled"
                    job["finished_at"] = time.time()
                    if self._active_keys.get(job["key"]) == job_id:
                        self._active_keys.pop(job["key"], None)
                    continue
                job["state"] = "running"
                job["started_at"] = time.time()
                job["progress"]["phase"] = "scanning"
                options = dict(job["options"])
                ws = job["workspace"]
                cancel_event = job["cancel_event"]
                memory_worker_id = f"vector-index:{job_id}"
                WORKER_MEMORY_MONITOR.register(
                    memory_worker_id, kind="vector-index",
                    label=f"Index {job_id} · {options.get('collection', 'default')}",
                    pid=os.getpid(), shared_process=True,
                )
                WORKER_MEMORY_MONITOR.sample(memory_worker_id)
            try:
                if self._runner is None:
                    result = vector_tool(
                        ws, action="index", _cancel_event=cancel_event,
                        _progress_callback=lambda progress: self._update_progress(job_id, progress),
                        **options,
                    )
                else:
                    result = self._runner(
                        ws, options, cancel_event,
                        lambda progress: self._update_progress(job_id, progress),
                    )
                success, text = result
            except Exception as exc:  # noqa: BLE001
                success, text = False, f"{type(exc).__name__}: {exc}"
            with self._condition:
                current = self._jobs.get(job_id)
                if current is None:
                    continue
                if cancel_event.is_set() and not success:
                    current["state"] = "cancelled"
                    current["progress"]["phase"] = "cancelled"
                else:
                    current["state"] = "succeeded" if success else "failed"
                    current["progress"]["phase"] = current["state"]
                current["result"] = str(text)[:4000]
                current["finished_at"] = time.time()
                WORKER_MEMORY_MONITOR.finish(
                    memory_worker_id, result=current["state"],
                )
                if self._active_keys.get(current["key"]) == job_id:
                    self._active_keys.pop(current["key"], None)
                if len(self._jobs) > 200:
                    terminal = sorted(
                        (row for row in self._jobs.values()
                         if row["state"] in {"succeeded", "failed", "cancelled"}),
                        key=lambda row: row["created_at"],
                    )
                    for old in terminal[:max(0, len(self._jobs) - 150)]:
                        self._jobs.pop(old["job_id"], None)

    def _update_progress(self, job_id: str, progress: dict[str, Any]) -> None:
        with self._condition:
            job = self._jobs.get(job_id)
            if job and job["state"] in {"running", "cancelling"}:
                job["progress"].update(progress)
        WORKER_MEMORY_MONITOR.sample(f"vector-index:{job_id}")


_VECTOR_INDEX_JOBS = _BackgroundVectorIndexJobs()


def shutdown_vector_index_jobs() -> None:
    _VECTOR_INDEX_JOBS.shutdown()


def _vector_tool_impl(
    ws: Any, *, action: str = "index", path: str = ".", query: str = "",
    collection: str = "default", limit: int = 5, mode: str = "lexical",
    embedding_model: str = _VECTOR_EMBEDDING_MODEL, symbol_query: str = "",
    rerank: bool = False, rerank_candidates: int = 20,
    language: str = "", path_filter: str = "", version: str = "",
    file_type: str = "", cases: list[dict[str, Any]] | None = None,
    _result_sink: list[str] | None = None,
    _cancel_event: threading.Event | None = None,
    _progress_callback=None,
) -> tuple[bool, str]:
    """Lokaler Lexik- und Ollama-Embeddingindex fuer Projekttexte."""
    action = str(action or "index").strip().casefold()
    mode = str(mode or "lexical").strip().casefold()
    if mode not in {"lexical", "semantic", "hybrid"}:
        return _fail("mode muss lexical, semantic oder hybrid sein.")
    semantic_enabled = mode in {"semantic", "hybrid"}
    embedding_model = str(embedding_model or _VECTOR_EMBEDDING_MODEL).strip()
    symbol_query = str(symbol_query or "").strip()
    if len(symbol_query) > 256:
        return _fail("symbol_query darf hoechstens 256 Zeichen enthalten.")
    if type(rerank) is not bool:
        return _fail("rerank muss true oder false sein.")
    if type(rerank_candidates) is not int or not 1 <= rerank_candidates <= 50:
        return _fail("rerank_candidates muss zwischen 1 und 50 liegen.")
    if rerank and action not in {"query", "search", "rag", "evaluate"}:
        return _fail("rerank ist nur fuer query/search/rag/evaluate verfuegbar.")
    try:
        language_filter, path_pattern, version_prefix, file_type_filter = _normalize_vector_filters(
            language=language, path_filter=path_filter,
            version=version, file_type=file_type,
        )
    except ValueError as exc:
        return _fail(str(exc))
    has_metadata_filter = any((language_filter, path_pattern, version_prefix, file_type_filter))
    if has_metadata_filter and action not in {"query", "search", "rag", "evaluate"}:
        return _fail("Metadatafilter sind nur fuer query/search/rag/evaluate verfuegbar.")
    if cases is not None and action != "evaluate":
        return _fail("cases ist nur fuer action='evaluate' verfuegbar.")
    store = _load(ws, "vector_store", {})
    if not isinstance(store, dict):
        return _fail("Vektorspeicher hat ein ungueltiges Format.")
    bucket = store.setdefault(collection, [])
    if not isinstance(bucket, list):
        return _fail(f"Vektorsammlung '{collection}' hat ein ungueltiges Format.")
    if any(not isinstance(row, dict) for row in bucket):
        return _fail(f"Vektorsammlung '{collection}' enthaelt ungueltige Eintraege.")
    try:
        if action == "evaluate":
            if not isinstance(cases, list) or not 1 <= len(cases) <= 10:
                return _fail("evaluate benoetigt 1 bis 10 Cases mit query und relevanten Workspace-Pfaden.")
            if type(limit) is not int or not 1 <= limit <= 10:
                return _fail("evaluate nutzt limit als k und erwartet eine ganze Zahl zwischen 1 und 10.")

            def normalize_expected_path(value: Any) -> str:
                if not isinstance(value, str) or not value.strip() or len(value) > 256:
                    raise ValueError("Jeder relevante Pfad muss eine nichtleere Zeichenkette bis 256 Zeichen sein.")
                normalized = value.strip().replace("\\", "/")
                if (normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized)
                        or any(part == ".." for part in normalized.split("/"))):
                    raise ValueError("Relevante Pfade muessen relativ zum Workspace bleiben.")
                return normalized.removeprefix("./").casefold()

            evaluated: list[dict[str, Any]] = []
            metric_rows: list[dict[str, float]] = []
            for index, case in enumerate(cases, start=1):
                if not isinstance(case, dict):
                    return _fail(f"Case {index} muss ein Objekt sein.")
                case_query = case.get("query")
                expected_paths = case.get("relevant_paths")
                if (not isinstance(case_query, str) or not case_query.strip()
                        or len(case_query) > 500):
                    return _fail(f"Case {index}: query muss 1 bis 500 Zeichen enthalten.")
                if not isinstance(expected_paths, list) or not 1 <= len(expected_paths) <= 25:
                    return _fail(f"Case {index}: relevant_paths benoetigt 1 bis 25 Pfade.")
                try:
                    relevant = {normalize_expected_path(value) for value in expected_paths}
                except ValueError as exc:
                    return _fail(f"Case {index}: {exc}")
                if not relevant:
                    return _fail(f"Case {index}: mindestens ein relevanter Pfad wird benoetigt.")
                ranked_paths: list[str] = []
                ok, output = vector_tool(
                    ws, action="query", path=path, query=case_query.strip(),
                    collection=collection, limit=limit, mode=mode,
                    embedding_model=embedding_model, symbol_query=symbol_query,
                    rerank=rerank, rerank_candidates=rerank_candidates,
                    language=language_filter, path_filter=path_pattern,
                    version=version_prefix, file_type=file_type_filter,
                    _result_sink=ranked_paths,
                )
                if not ok:
                    return _fail(f"Retrieval-Evaluation Case {index} fehlgeschlagen: {output}")
                unique_ranked: list[str] = []
                seen_paths: set[str] = set()
                for ranked_path in ranked_paths:
                    normalized_path = ranked_path.replace("\\", "/").casefold()
                    if normalized_path not in seen_paths:
                        seen_paths.add(normalized_path)
                        unique_ranked.append(normalized_path)
                top_k = unique_ranked[:limit]
                relevance = [path_item in relevant for path_item in top_k]
                hits = sum(relevance)
                recall = hits / len(relevant)
                precision = hits / limit
                reciprocal_rank = next(
                    (1.0 / rank for rank, relevant_hit in enumerate(relevance, start=1)
                     if relevant_hit), 0.0,
                )
                dcg = sum(
                    1.0 / math.log2(rank + 1)
                    for rank, relevant_hit in enumerate(relevance, start=1)
                    if relevant_hit
                )
                ideal_hits = min(len(relevant), limit)
                ideal_dcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
                ndcg = dcg / ideal_dcg if ideal_dcg else 0.0
                metrics = {
                    "recall_at_k": recall, "precision_at_k": precision,
                    "mrr": reciprocal_rank, "ndcg_at_k": ndcg,
                }
                metric_rows.append(metrics)
                path_preview = unique_ranked[:3]
                evaluated.append({
                    "query": case_query.strip()[:120],
                    "relevant_path_count": len(relevant),
                    "retrieved_path_count": len(unique_ranked),
                    "retrieved_paths": [
                        value if len(value) <= 160 else value[:157] + "..."
                        for value in path_preview
                    ],
                    "retrieved_paths_truncated": len(unique_ranked) > len(path_preview)
                        or any(len(value) > 160 for value in path_preview),
                    "hits_at_k": hits,
                    **{key: round(value, 4) for key, value in metrics.items()},
                })
            metric_names = (
                "recall_at_k", "precision_at_k", "mrr", "ndcg_at_k",
            )
            output = json.dumps({
                "collection": collection, "mode": mode, "k": limit,
                "case_count": len(evaluated),
                "metrics": {
                    key: round(sum(row[key] for row in metric_rows) / len(metric_rows), 4)
                    for key in metric_names
                },
                "cases": evaluated,
            }, ensure_ascii=False, separators=(",", ":"))
            if len(output) > _VECTOR_EVALUATION_OUTPUT_CHARS:
                return _fail(
                    "Retrieval-Evaluation ueberschreitet das Ausgabebudget; reduziere Cases."
                )
            return _ok(output)
        if action in {"index", "add", "ingest"}:
            root = ws.resolve(path)
            if not root.is_file() and not root.is_dir():
                return _fail("Indexpfad ist weder Datei noch Ordner.")
            model_digest = ""
            if semantic_enabled:
                try:
                    model_digest, _ = _local_embedding_vectors([], embedding_model)
                except Exception as exc:
                    return _fail(
                        f"Lokaler Semantic-Index mit '{embedding_model}' fehlgeschlagen: "
                        f"{type(exc).__name__}: {exc}"
                    )
                embedding_cache = _validated_embedding_cache(
                    _load(ws, "embedding_cache", {})
                )
                embedding_cache_bytes = sum(
                    len(row["embedding_q8"]) for row in embedding_cache.values()
                )
            else:
                embedding_cache = {}
                embedding_cache_bytes = 0
            cache_dirty = False
            relative_root = _rel(ws, root).replace("\\", "/") or "."
            file_iter = iter([root] if root.is_file() else ws.rglob("*", base=root))
            present_paths: set[str] = set()
            unchanged_paths: set[str] = set()
            replacement: list[dict[str, Any]] = []
            existing_chunks = [
                row for row in bucket if row.get("record_type") == "chunk"
            ]
            embedding_refresh = semantic_enabled and any(
                row.get("embedding_schema") != _VECTOR_EMBEDDING_SCHEMA
                or row.get("embedding_model") != embedding_model
                or row.get("embedding_digest") != model_digest
                for row in existing_chunks
            )
            saved_file_hashes = {
                str(row.get("path")): str(row.get("source_sha256"))
                for row in bucket if row.get("record_type") == "file_state"
            } if not embedding_refresh else {}
            indexed_files = 0
            chunks_prepared = 0
            visited_entries = 0
            source_bytes = 0
            complete = True
            incomplete_reason = ""
            while True:
                if _cancel_event is not None and _cancel_event.is_set():
                    return _fail("Indexierung abgebrochen; der gespeicherte Index blieb unveraendert.")
                try:
                    item = next(file_iter)
                except StopIteration:
                    break
                visited_entries += 1
                if _progress_callback is not None:
                    _progress_callback({
                        "phase": "scanning", "entries_visited": visited_entries,
                        "files_processed": indexed_files,
                        "chunks_prepared": chunks_prepared,
                    })
                if visited_entries > _VECTOR_INDEX_ENTRY_LIMIT:
                    complete = False
                    incomplete_reason = "entry_limit"
                    break
                if not item.is_file() or item.suffix.casefold() not in _VECTOR_INDEX_EXTENSIONS:
                    continue
                if indexed_files >= _VECTOR_INDEX_FILE_LIMIT:
                    complete = False
                    incomplete_reason = "file_limit"
                    break
                try:
                    item_size = item.stat().st_size
                    if item_size > _VECTOR_INDEX_FILE_BYTES:
                        complete = False
                        incomplete_reason = "large_file"
                        continue
                    if source_bytes + item_size > _VECTOR_INDEX_TOTAL_BYTES:
                        complete = False
                        incomplete_reason = "byte_limit"
                        break
                    source = item.read_bytes()
                except OSError:
                    complete = False
                    incomplete_reason = "unreadable_file"
                    continue
                if len(source) > _VECTOR_INDEX_FILE_BYTES:
                    complete = False
                    incomplete_reason = "large_file"
                    continue
                if source_bytes + len(source) > _VECTOR_INDEX_TOTAL_BYTES:
                    complete = False
                    incomplete_reason = "byte_limit"
                    break
                source_bytes += len(source)
                indexed_files += 1
                relative = _rel(ws, item).replace("\\", "/")
                present_paths.add(relative)
                source_sha = hashlib.sha256(source).hexdigest()
                if saved_file_hashes.get(relative) == source_sha:
                    unchanged_paths.add(relative)
                    continue
                text = source.decode("utf-8", errors="replace")
                replacement.append({
                    "record_type": "file_state", "path": relative,
                    "chunk": -1, "source_sha256": source_sha,
                })
                for number, chunk in enumerate(
                        [text[i:i + 2400] for i in range(0, min(len(text), 48000), 2400)]):
                    tokens = _tokens(chunk)
                    if not tokens:
                        continue
                    replacement.append({
                        "record_type": "chunk", "path": relative, "chunk": number,
                        "preview": chunk[:500],
                        "embedding_input": chunk,
                        "tokens": dict(tokens.most_common(400)),
                        "sha": hashlib.sha256(chunk.encode("utf-8", errors="replace")).hexdigest()[:16],
                        "content_sha256": hashlib.sha256(chunk.encode("utf-8", errors="replace")).hexdigest(),
                        "source_sha256": source_sha,
                    })
                    chunks_prepared += 1
                if _progress_callback is not None:
                    _progress_callback({
                        "phase": "scanning", "entries_visited": visited_entries,
                        "files_processed": indexed_files,
                        "chunks_prepared": chunks_prepared,
                    })
            if semantic_enabled:
                if _cancel_event is not None and _cancel_event.is_set():
                    return _fail("Indexierung abgebrochen; der gespeicherte Index blieb unveraendert.")
                if _progress_callback is not None:
                    _progress_callback({"phase": "embedding", "files_processed": indexed_files})
                new_chunks = [
                    row for row in replacement if row.get("record_type") == "chunk"
                ]
                if new_chunks:
                    try:
                        cache_misses: dict[str, tuple[str, list[dict[str, Any]]]] = {}
                        cache_hits = 0
                        for row in new_chunks:
                            text = str(row.pop("embedding_input"))
                            content_sha = str(row.get("content_sha256") or "")
                            cache_key = _embedding_cache_key(
                                content_sha, embedding_model, model_digest,
                            )
                            cached = embedding_cache.get(cache_key)
                            if cached is not None:
                                embedding_cache.pop(cache_key)
                                embedding_cache[cache_key] = cached
                                cache_dirty = True
                                row.update({
                                    "embedding_schema": _VECTOR_EMBEDDING_SCHEMA,
                                    "embedding_model": embedding_model,
                                    "embedding_digest": model_digest,
                                    "embedding_dim": cached["dimensions"],
                                    "embedding_q8": cached["embedding_q8"],
                                })
                                cache_hits += 1
                                continue
                            if cache_key in cache_misses:
                                cache_misses[cache_key][1].append(row)
                                continue
                            cache_misses[cache_key] = (text, [row])
                        cache_hit_count = cache_hits
                        if cache_misses:
                            computed_digest, vectors = _local_embedding_vectors(
                                [entry[0] for entry in cache_misses.values()], embedding_model,
                            )
                            if computed_digest != model_digest:
                                return _fail(
                                    "Das lokale Embedding-Modell wurde waehrend des Indexlaufs "
                                    "geaendert; bitte den Indexlauf wiederholen."
                                )
                            if len(vectors) != len(cache_misses):
                                raise ValueError("Embedding-Anzahl stimmt nicht mit Chunk-Anzahl ueberein.")
                            for (cache_key, (text, target_rows)), vector in zip(cache_misses.items(), vectors):
                                encoded = _encode_embedding_q8(vector)
                                content_sha = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
                                cache_row = {
                                    "content_sha256": content_sha,
                                    "model": embedding_model,
                                    "model_digest": model_digest,
                                    "dimensions": len(vector),
                                    "embedding_q8": encoded,
                                }
                                prior = embedding_cache.pop(cache_key, None)
                                if prior is not None:
                                    embedding_cache_bytes -= len(prior["embedding_q8"])
                                embedding_cache[cache_key] = cache_row
                                embedding_cache_bytes += len(encoded)
                                cache_dirty = True
                                for row in target_rows:
                                    row.update({
                                        "embedding_schema": _VECTOR_EMBEDDING_SCHEMA,
                                        "embedding_model": embedding_model,
                                        "embedding_digest": model_digest,
                                        "embedding_dim": len(vector),
                                        "embedding_q8": encoded,
                                    })
                            while (len(embedding_cache) > _VECTOR_EMBEDDING_CACHE_ENTRIES
                                   or embedding_cache_bytes > _VECTOR_EMBEDDING_CACHE_BYTES):
                                evicted = embedding_cache.pop(next(iter(embedding_cache)))
                                embedding_cache_bytes -= len(evicted["embedding_q8"])
                    except Exception as exc:
                        return _fail(
                            f"Lokale Embeddings fuer '{embedding_model}' fehlgeschlagen: "
                            f"{type(exc).__name__}: {exc}"
                        )
            for row in replacement:
                row.pop("embedding_input", None)
            if _cancel_event is not None and _cancel_event.is_set():
                return _fail("Indexierung abgebrochen; der gespeicherte Index blieb unveraendert.")
            if _progress_callback is not None:
                _progress_callback({"phase": "saving", "files_processed": indexed_files})
            scope_prefix = "" if relative_root == "." else relative_root.rstrip("/") + "/"
            if root.is_file():
                in_scope = lambda row: row.get("path") == relative_root
            elif not scope_prefix:
                in_scope = lambda row: True
            else:
                in_scope = lambda row: (
                    row.get("path") == relative_root
                    or str(row.get("path", "")).startswith(scope_prefix)
                )
            refresh_path = lambda row: (
                in_scope(row)
                and (complete or row.get("path") in present_paths)
                and row.get("path") not in unchanged_paths
            )
            new_hashes = {
                (row["path"], row["chunk"]): row["sha"]
                for row in replacement if row.get("record_type") != "file_state"
            }
            removed = sum(
                1 for row in bucket
                if refresh_path(row)
                and row.get("record_type") != "file_state"
                and new_hashes.get((row.get("path"), row.get("chunk"))) != row.get("sha")
            )
            retained = [row for row in bucket if not refresh_path(row)]
            retained.extend(replacement)
            capacity_limited = len(retained) > _VECTOR_INDEX_COLLECTION_ROWS
            evicted_rows = max(0, len(retained) - _VECTOR_INDEX_COLLECTION_ROWS)
            bucket[:] = retained[-_VECTOR_INDEX_COLLECTION_ROWS:]
            embedding_bytes = sum(
                len(row.get("embedding_q8", ""))
                for row in bucket if isinstance(row.get("embedding_q8"), str)
            )
            if embedding_bytes > _VECTOR_EMBEDDING_COLLECTION_BYTES:
                return _fail(
                    "Semantic-Index wuerde das Speicherlimit der Collection "
                    f"({_VECTOR_EMBEDDING_COLLECTION_BYTES} Embedding-Bytes) ueberschreiten. "
                    "Verwende eine kleinere Collection oder ein Modell mit weniger Dimensionen."
                )
            _save(ws, "vector_store", store)
            cache_save_warning = ""
            if cache_dirty:
                try:
                    _save(ws, "embedding_cache", {
                        "schema": _VECTOR_EMBEDDING_SCHEMA,
                        "entries": embedding_cache,
                    })
                except Exception as exc:
                    cache_save_warning = (
                        " Embedding-Cache konnte nicht gespeichert werden; der Index ist aktuell, "
                        f"der naechste Lauf berechnet diese Vektoren erneut ({type(exc).__name__})."
                    )
            chunk_total = sum(row.get("record_type") != "file_state" for row in bucket)
            indexed_chunks = sum(row.get("record_type") != "file_state" for row in replacement)
            result = (
                f"{indexed_chunks} Chunks aktualisiert; {len(unchanged_paths)} Dateien unveraendert "
                f"wiederverwendet; {indexed_files} Dateien gelesen; "
                f"{removed} veraltete Chunks entfernt; Collection '{collection}' enthaelt "
                f"{chunk_total} Chunks."
            )
            if not complete:
                result += f" Abdeckung unvollstaendig ({incomplete_reason}); veraltete Eintraege wurden nicht bereinigt."
            if capacity_limited:
                result += (
                    f" Speicherlimit erreicht: {evicted_rows} Indexeintraege verworfen; "
                    "Indexabdeckung ist unvollstaendig."
                )
            if semantic_enabled:
                result += (
                    f" Lokale Embeddings: {embedding_model} "
                    f"(SHA-256 {model_digest[:12]}), int8-quantisiert."
                )
                if new_chunks:
                    result += f" Embedding-Cache: {cache_hit_count} wiederverwendet."
            result += cache_save_warning
            return _ok(result)
        if action in {"query", "search", "rag"}:
            if not query:
                return _fail("query wird benoetigt.")
            file_states = {
                str(row.get("path") or "").replace("\\", "/").casefold(): row
                for row in bucket if row.get("record_type") == "file_state"
            }

            def metadata_matches(row: dict[str, Any]) -> bool:
                relative_path = str(row.get("path") or "").replace("\\", "/")
                folded_path = relative_path.casefold()
                extension = Path(relative_path).suffix.casefold()
                if not _vector_path_matches(relative_path, path_pattern):
                    return False
                if file_type_filter and extension != file_type_filter:
                    return False
                if language_filter and _VECTOR_LANGUAGE_BY_EXT.get(extension) != language_filter:
                    return False
                file_state = file_states.get(folded_path)
                digest = str(
                    row.get("source_sha256")
                    or (file_state.get("source_sha256") if file_state else "")
                    or ""
                ).casefold()
                if version_prefix and not digest.startswith(version_prefix):
                    return False
                if (version_prefix and file_state is not None
                        and not str(file_state.get("source_sha256") or "").casefold().startswith(version_prefix)):
                    return False
                return True

            indexed_chunks = [
                row for row in bucket if row.get("record_type") != "file_state"
            ]
            eligible_chunks = [row for row in indexed_chunks if metadata_matches(row)]
            metadata_filtered_count = len(indexed_chunks) - len(eligible_chunks)
            active_filters = []
            if language_filter:
                active_filters.append(f"language={language_filter}")
            if path_pattern:
                active_filters.append(f"path={path_pattern}")
            if version_prefix:
                active_filters.append(f"version-sha256-prefix={version_prefix}")
            if file_type_filter:
                active_filters.append(f"file_type={file_type_filter}")
            q = _tokens(query)
            lexical_scored = []
            for row in eligible_chunks:
                if row.get("record_type") == "file_state":
                    continue
                tokens = row.get("tokens") or {}
                common = set(q) & set(tokens)
                if not common:
                    continue
                norm = math.sqrt(sum(v * v for v in tokens.values())) or 1
                score = sum(q[t] * tokens[t] for t in common) / norm
                lexical_scored.append((score, row))
            semantic_scored = []
            model_digest = ""
            stale_embedding_count = 0
            if semantic_enabled:
                chunk_rows = [
                    row for row in eligible_chunks if row.get("record_type") == "chunk"
                ]
                if chunk_rows:
                    try:
                        model_digest, query_vectors = _local_embedding_vectors(
                            [query], embedding_model,
                        )
                        if len(query_vectors) != 1:
                            raise ValueError("Ollama lieferte keinen Query-Embedding-Vektor.")
                        vectors = []
                        for row in chunk_rows:
                            decoded = _decode_embedding_q8(
                                row.get("embedding_q8"), row.get("embedding_dim"),
                            )
                            if (row.get("embedding_schema") != _VECTOR_EMBEDDING_SCHEMA
                                    or row.get("embedding_model") != embedding_model
                                    or row.get("embedding_digest") != model_digest
                                    or decoded is None
                                    or len(decoded) != len(query_vectors[0])):
                                stale_embedding_count += 1
                                continue
                            vectors.append((row, decoded))
                        if not vectors:
                            return _fail(
                                "Semantic-Index fehlt oder ist veraltet. Indexiere den "
                                "gewuenschten Pfad erneut mit mode='semantic' und demselben "
                                "Embedding-Modell."
                            )
                        query_q8 = _decode_embedding_q8(
                            _encode_embedding_q8(query_vectors[0]), len(query_vectors[0]),
                        )
                        if query_q8 is None:
                            raise ValueError("Query-Embedding konnte nicht quantisiert werden.")
                        semantic_scored = [
                            (_embedding_cosine_q8(query_q8, vector), row)
                            for row, vector in vectors
                        ]
                    except Exception as exc:
                        return _fail(
                            f"Lokale Semantic-Suche mit '{embedding_model}' fehlgeschlagen: "
                            f"{type(exc).__name__}: {exc}"
                        )
            symbol_matches: list[dict[str, Any]] = []
            symbol_scan_complete: bool | None = None
            if mode == "hybrid" and symbol_query:
                try:
                    from symbol_retrieval import find_symbol

                    symbol_payload = json.loads(find_symbol(
                        ws, name=symbol_query, path=path, match_mode="contains",
                        offset=0, limit=20, body_chars=128, include_types=True,
                    ))
                    if symbol_payload.get("success") is not True:
                        return _fail(
                            "Symbolische Hybrid-Suche fehlgeschlagen: "
                            + str(symbol_payload.get("error_code") or "ungueltiges Ergebnis")
                        )
                    symbol_matches = [
                        match for match in symbol_payload.get("matches", [])
                        if isinstance(match, dict)
                    ]
                    if has_metadata_filter:
                        filtered_symbols = []
                        for match in symbol_matches:
                            match_path = str(match.get("path") or "")
                            state = file_states.get(
                                match_path.replace("\\", "/").casefold(),
                            ) or {}
                            if metadata_matches({
                                "path": match_path,
                                "source_sha256": state.get("source_sha256"),
                            }):
                                filtered_symbols.append(match)
                        symbol_matches = filtered_symbols
                    symbol_scan_complete = bool(symbol_payload.get("scan_complete"))
                except Exception as exc:
                    return _fail(
                        f"Symbolische Hybrid-Suche fehlgeschlagen: "
                        f"{type(exc).__name__}: {exc}"
                    )
            if mode == "semantic":
                scored = semantic_scored
            elif mode == "hybrid":
                lexical_rank = {
                    id(row): rank for rank, (_, row) in enumerate(
                        sorted(lexical_scored, key=lambda item: (
                            -item[0], str(item[1].get("path", "")),
                            int(item[1].get("chunk", 0)),
                        )), start=1,
                    )
                }
                semantic_rank = {
                    id(row): rank for rank, (_, row) in enumerate(
                        sorted(semantic_scored, key=lambda item: (
                            -item[0], str(item[1].get("path", "")),
                            int(item[1].get("chunk", 0)),
                        )), start=1,
                    )
                }
                symbol_rank_by_path: dict[str, int] = {}
                for rank, match in enumerate(symbol_matches, start=1):
                    match_path = str(match.get("path") or "").replace("\\", "/").casefold()
                    if match_path:
                        symbol_rank_by_path.setdefault(match_path, rank)
                by_id = {id(row): row for _, row in semantic_scored}
                scored = [
                    (
                        (1.0 / (60 + semantic_rank[id(row)]))
                        + (1.0 / (60 + lexical_rank[id(row)])
                           if id(row) in lexical_rank else 0.0)
                        + (1.0 / (60 + symbol_rank_by_path[
                            str(row.get("path") or "").replace("\\", "/").casefold()
                        ]) if str(row.get("path") or "").replace("\\", "/").casefold()
                               in symbol_rank_by_path else 0.0),
                        row,
                    )
                    for row in by_id.values()
                ]
            else:
                scored = lexical_scored
            grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
            for score, row in scored:
                token_signature = tuple(sorted(
                    (str(token), int(count))
                    for token, count in (row.get("tokens") or {}).items()
                ))
                preview = str(row.get("preview", ""))
                identity = (str(row.get("sha") or ""), preview, token_signature)
                group = grouped.get(identity)
                if group is None:
                    group = {"score": score, "row": row, "locations": set()}
                    grouped[identity] = group
                elif score > group["score"]:
                    group["score"] = score
                location = f"{row.get('path', '<unbekannt>')}#{row.get('chunk', '?')}"
                group["locations"].add(location)
            ranked = sorted(
                grouped.values(),
                key=lambda group: (
                    -group["score"],
                    str(group["row"].get("preview", "")).casefold(),
                    min(group["locations"]) if group["locations"] else "",
                ),
            )
            rerank_header = ""
            if rerank and ranked:
                candidate_count = min(len(ranked), rerank_candidates)
                candidates = ranked[:candidate_count]
                try:
                    order = _rerank_local_candidates(
                        query, [str(group["row"].get("preview", "")) for group in candidates],
                    )
                except Exception as exc:
                    return _fail(f"Lokales Reranking fehlgeschlagen: {type(exc).__name__}: {exc}")
                reranked = [candidates[index] for index, _score in order]
                for rank, (group, score) in enumerate(order, start=1):
                    candidates[group]["rerank_score"] = score
                    candidates[group]["rerank_position"] = rank
                ranked = reranked + ranked[candidate_count:]
                model_name = str(_load_reranker_status().get("model_id") or "llama.cpp")
                rerank_header = (
                    f"Lokaler Cross-Encoder: {model_name}; {candidate_count} Kandidaten "
                    "neu sortiert (nur Top-Kandidaten, Score nicht als Wahrscheinlichkeit kalibriert).\n"
                )
            result_limit = max(1, min(int(limit or 5), 30))
            selected = ranked[:result_limit]
            if _result_sink is not None:
                for group in selected:
                    for location in sorted(group["locations"]):
                        candidate_path, separator, chunk_number = location.rpartition("#")
                        if separator and chunk_number.isdigit() and candidate_path:
                            _result_sink.append(candidate_path)
            rows = [{
                "score": f"{group['rerank_score']:.4f}"
                if "rerank_score" in group else f"{group['score']:.2f}",
                "stelle": f"{len(group['locations'])} Fundstellen",
                "text": str(group["row"].get("preview", ""))[:120],
            } for group in selected]
            if not rows:
                no_match = "Keine passenden Chunks gefunden."
                if active_filters:
                    no_match += " Metadatafilter: " + ", ".join(active_filters) + "."
                    if metadata_filtered_count:
                        no_match += f" {metadata_filtered_count} Chunks ausgeschlossen."
                if semantic_enabled:
                    no_match += f" Suche: {mode} mit {embedding_model}."
                return _ok(no_match)
            detail = "\n\n".join(
                f"[{group['score']:.2f}] {len(group['locations'])} Fundstellen\n"
                + "\n".join(f"- {location}" for location in sorted(group["locations"]))
                + f"\n{group['row'].get('preview', '')}"
                for group in selected)
            heading = rerank_header
            if active_filters:
                heading += "Metadatafilter: " + ", ".join(active_filters) + ".\n"
                if metadata_filtered_count:
                    heading += f"{metadata_filtered_count} Chunks durch Metadatafilter ausgeschlossen.\n"
            if semantic_enabled:
                heading += (
                    f"Suche: {mode}; lokales Modell {embedding_model} "
                    f"(SHA-256 {model_digest[:12]}).\n"
                )
                if mode == "hybrid" and symbol_query:
                    heading += (
                        f"Symbolische Suche '{symbol_query}': {len(symbol_matches)} Treffer"
                        + ("." if symbol_scan_complete else " (Abdeckung unvollstaendig).")
                        + "\n"
                    )
                if stale_embedding_count:
                    heading += (
                        f"Abdeckung unvollstaendig: {stale_embedding_count} Chunks ohne "
                        "aktuelles Embedding; indexiere deren Pfade erneut.\n"
                    )
            return _ok(heading + _fmt_table(rows, ["score", "stelle", "text"])
                       + "\n\n" + detail[:MAX_RESULT]
                       + (
                           "\n\nSymbolische Treffer:\n" + "\n".join(
                               f"- {match.get('qualified_name') or match.get('name')} "
                               f"({match.get('path')}:{match.get('start_line')})"
                               for match in symbol_matches[:max(1, min(int(limit or 5), 10))]
                           )
                           if mode == "hybrid" and symbol_query and symbol_matches else ""
                       ))
        if action in {"collections", "list"}:
            rows = [{
                "name": k,
                "chunks": str(sum(row.get("record_type") != "file_state" for row in v)),
            } for k, v in sorted(store.items())]
            return _ok(_fmt_table(rows, ["name", "chunks"]))
        if action == "clear":
            store.pop(collection, None)
            _save(ws, "vector_store", store)
            return _ok(f"Collection '{collection}' geloescht.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Vektorfehler: {type(exc).__name__}: {exc}")
    return _fail(
        f"Unbekannte Vektor-Aktion: {action}. Unterstützt werden: index, add, ingest, evaluate, "
        "query, search, rag, collections, list, clear. mode ist lexical, semantic oder "
        "hybrid; semantic/hybrid verwenden ein lokal installiertes Ollama-Embedding-Modell. "
        "hybrid kann zusaetzlich symbol_query mit Tree-sitter-Symboltreffern verbinden. "
        "vector_tool durchsucht nur lokal indexierte Text-Chunks. Für Binärdateien analyze_binary oder reverse_toolkit "
        "als eigenständige Werkzeuge aufrufen."
    )


def vector_tool(
    ws: Any, *, action: str = "index", path: str = ".", query: str = "",
    collection: str = "default", limit: int = 5, mode: str = "lexical",
    embedding_model: str = _VECTOR_EMBEDDING_MODEL, symbol_query: str = "",
    rerank: bool = False, rerank_candidates: int = 20,
    language: str = "", path_filter: str = "", version: str = "",
    file_type: str = "", cases: list[dict[str, Any]] | None = None,
    _result_sink: list[str] | None = None,
    _cancel_event: threading.Event | None = None,
    _progress_callback=None,
    priority: str = "normal", job_id: str = "",
) -> tuple[bool, str]:
    action = str(action or "index").strip().casefold()
    if action == "background_index":
        mode = str(mode or "lexical").strip().casefold()
        if mode not in {"lexical", "semantic", "hybrid"}:
            return _fail("mode muss lexical, semantic oder hybrid sein.")
        embedding_model = str(embedding_model or _VECTOR_EMBEDDING_MODEL).strip()
        try:
            resolved_path = ws.resolve(path)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"Indexpfad ungueltig: {type(exc).__name__}: {exc}")
        if not resolved_path.is_file() and not resolved_path.is_dir():
            return _fail("Indexpfad ist weder Datei noch Ordner.")
        return _VECTOR_INDEX_JOBS.submit(ws, {
            "path": _rel(ws, resolved_path).replace("\\", "/") or ".",
            "collection": collection, "mode": mode,
            "embedding_model": embedding_model,
        }, priority)
    if action == "background_status":
        return _VECTOR_INDEX_JOBS.status(job_id)
    if action == "background_cancel":
        if not str(job_id or "").strip():
            return _fail("background_cancel benoetigt job_id.")
        return _VECTOR_INDEX_JOBS.cancel(job_id)
    args = {
        "action": action, "path": path, "query": query, "collection": collection,
        "limit": limit, "mode": mode, "embedding_model": embedding_model,
        "symbol_query": symbol_query, "rerank": rerank,
        "rerank_candidates": rerank_candidates, "language": language,
        "path_filter": path_filter, "version": version, "file_type": file_type,
        "cases": cases, "_result_sink": _result_sink,
        "_cancel_event": _cancel_event, "_progress_callback": _progress_callback,
    }
    if action in {"index", "add", "ingest", "clear"}:
        with _VECTOR_INDEX_WRITE_LOCK:
            return _vector_tool_impl(ws, **args)
    return _vector_tool_impl(ws, **args)


import atexit as _atexit
_atexit.register(shutdown_vector_index_jobs)


# ------------------------------------------------------------ Sandbox/Audit

def sandbox_tool(
    ws: Any, *, action: str = "status", target: str = "", command: str = "",
    note: str = "", limit: int = 50,
) -> tuple[bool, str]:
    """Sandbox-Richtlinien pruefen und Audit-Ereignisse festhalten."""
    action = str(action or "status").strip().casefold()
    policy = _load(ws, "sandbox", {"allow_paths": [], "deny_paths": [],
                                   "deny_commands": [], "confirm_external": True})
    audit = _load(ws, "audit", [])
    try:
        if action == "status":
            return _ok(json.dumps(policy, ensure_ascii=False, indent=2)
                       + f"\nAudit-Ereignisse: {len(audit)}")
        if action in {"allow_path", "deny_path", "deny_command"}:
            key = {"allow_path": "allow_paths", "deny_path": "deny_paths",
                   "deny_command": "deny_commands"}[action]
            values = policy.setdefault(key, [])
            value = target or command
            if value and value not in values:
                values.append(value[:300])
            _save(ws, "sandbox", policy)
            return _ok(f"{key}: {value} hinterlegt.")
        if action == "check":
            hits = [d for d in policy.get("deny_paths", []) if target and d in target]
            cmd_hits = [d for d in policy.get("deny_commands", [])
                        if command and d.casefold() in command.casefold()]
            allow_paths = [d for d in policy.get("allow_paths", []) if d]
            # Eine Allowlist ist nur wirksam, wenn ein Ziel ueberhaupt
            # ueberprueft wird. Ohne target bleibt sie wirkungslos.
            if allow_paths and target and not any(p in target for p in allow_paths):
                hits = hits + [f"nicht in allow_paths: {p}" for p in allow_paths]
            allowed = not hits and not cmd_hits
            audit.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "kind": "sandbox_check", "target": target[:300],
                          "command": command[:300], "allowed": allowed})
            _save(ws, "audit", audit[-5000:])
            return _ok(f"Erlaubt: {allowed}" + ("" if allowed else
                       f"\nGrund: {hits + cmd_hits}"))
        if action in {"audit", "events"}:
            rows = [{"zeit": str(e.get("ts", "")), "art": str(e.get("kind", "")),
                     "ziel": str(e.get("target", e.get("command", "")))[:60],
                     "ok": str(e.get("allowed", "-"))}
                    for e in audit[-max(1, min(int(limit or 50), 300)):]]
            return _ok(_fmt_table(rows, ["zeit", "art", "ziel", "ok"]))
        if action == "record":
            audit.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "kind": "note", "note": note[:1000]})
            _save(ws, "audit", audit[-5000:])
            return _ok("Audit-Eintrag hinzugefuegt.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Sandbox-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Sandbox-Aktion: {action}")


# -------------------------------------------------------------- Datenbanken

_SQL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_ATTACH_RE = re.compile(r"\b(?:attach|detach)\b", re.IGNORECASE)


def _sql_has_attach(sql: Any) -> bool:
    """ATTACH/DETACH erkennen - auch hinter SQL-Kommentaren.

    SQLite ignoriert fuehrende `-- ...`/`/* ... */`-Kommentare beim Parsen,
    ein `^\\s*`-Regex erkennt sie aber nicht. Kommentare zuerst entfernen.
    """
    return bool(_ATTACH_RE.search(_SQL_COMMENT_RE.sub(" ", str(sql or ""))))


def _deny_attach_authorizer(action: int, arg1: Any, arg2: Any,
                            dbname: Any, source: Any) -> int:
    """Letzte Verteidigungslinie: SQLite selbst verweigert ATTACH/DETACH.

    Die textuelle Pruefung ist fuer verstaendliche Fehlermeldungen da; der
    Authorizer greift auch bei unerwarteter SQL-Syntax oder Kodierung.
    """
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def database_tool(
    ws: Any, *, action: str = "query", path: str = "", sql: str = "",
    migrations: Any = "",
) -> tuple[bool, str]:
    """SQLite-Abfragen, Schema-Aenderungen und Migrationen im Projekt."""
    action = str(action or "query").strip().casefold()
    if not path:
        return _fail("path wird benoetigt (SQLite-Datei im Projekt).")
    try:
        target = ws.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target))
        conn.set_authorizer(_deny_attach_authorizer)
        try:
            if action == "query":
                if not sql.strip():
                    return _fail("sql wird benoetigt.")
                if _sql_has_attach(sql):
                    return _fail("ATTACH/DETACH ist nicht erlaubt: SQLite koennte "
                                 "sonst Dateien ausserhalb des Projekts schreiben.")
                cursor = conn.execute(sql[:20000])
                rows = cursor.fetchmany(300)
                cols = [d[0] for d in cursor.description] if cursor.description else []
                text = _fmt_table([dict(zip(cols, row)) for row in rows], cols) if cols \
                    else f"{cursor.rowcount} Zeilen betroffen."
                # Auch ueber `query` koennen INSERT/UPDATE/DDL kommen - auch
                # hinter einer WITH-Klausel. `in_transaction` ist die
                # zuverlaessige Quelle, nicht der Anfangsbuchstabe des SQL.
                if conn.in_transaction:
                    conn.commit()
                return _ok(text)
            if action in {"execute", "migrate"}:
                statements = _json_arg(migrations, [sql]) if action == "migrate" else [sql]
                if isinstance(statements, str):
                    statements = [statements]
                done = 0
                for statement in statements[:200]:
                    if not statement.strip():
                        continue
                    if _sql_has_attach(statement):
                        return _fail("ATTACH/DETACH ist nicht erlaubt: SQLite koennte "
                                     "sonst Dateien ausserhalb des Projekts schreiben.")
                    conn.execute(statement[:20000])
                    done += 1
                if conn.in_transaction:
                    conn.commit()
                return _ok(f"{done} SQL-Anweisungen ausgefuehrt.")
            if action == "schema":
                rows = conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type IN ('table','index') "
                    "ORDER BY name").fetchall()
                return _ok("\n\n".join(f"{name}:\n{ddl}" for name, ddl in rows[:200]))
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Datenbankfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Datenbank-Aktion: {action}")


# ------------------------------------------------------------------ E2E/CI

def e2e_tool(
    ws: Any, *, action: str = "run", name: str = "", steps: Any = "",
    url: str = "", expected: str = "", timeout: int = 10,
) -> tuple[bool, str]:
    """HTTP-basierte End-to-End-Szenarien mit klaren Assertions."""
    action = str(action or "run").strip().casefold()
    scenarios = _load(ws, "e2e_scenarios", {})
    try:
        if action in {"add", "save"}:
            parsed = _json_arg(steps, [])
            if not name or not isinstance(parsed, list) or not parsed:
                return _fail("name und steps-Liste werden benoetigt.")
            scenarios[name] = parsed[:100]
            _save(ws, "e2e_scenarios", scenarios)
            return _ok(f"E2E-Szenario '{name}' gespeichert.")
        if action == "list":
            rows = [{"name": k, "steps": str(len(v))} for k, v in sorted(scenarios.items())]
            return _ok(_fmt_table(rows, ["name", "steps"]))
        if action in {"run", "check"}:
            parsed = scenarios.get(name) or _json_arg(steps, [])
            if not isinstance(parsed, list) or not parsed:
                return _fail("Kein Szenario gefunden.")
            results = []
            for index, step in enumerate(parsed, 1):
                if not isinstance(step, dict) or not step.get("url"):
                    return _fail(f"Schritt {index} hat keine url.")
                target = str(step["url"])
                if not (target.startswith("http://") or target.startswith("https://")):
                    return _fail(f"Schritt {index}: nur http(s) erlaubt.")
                want = str(step.get("contains", expected or ""))
                try:
                    with urllib.request.urlopen(target, timeout=max(1, min(int(timeout or 10), 60))) as response:
                        body = response.read(200000).decode("utf-8", errors="replace")
                        status = response.status
                    passed = (not want or want in body) and status < 400
                    results.append(f"[{index}] {'PASS' if passed else 'FAIL'} {target} "
                                   f"status={status}" + (f" fehlt '{want}'" if want and not passed else ""))
                    if not passed:
                        return _fail("\n".join(results))
                except (urllib.error.URLError, OSError) as exc:
                    return _fail("\n".join(results + [f"[{index}] FEHLER {target}: {exc}"]))
            return _ok("\n".join(results))
        if action == "request":
            if not url.startswith(("http://", "https://")):
                return _fail("Nur http(s)-URLs erlaubt.")
            with urllib.request.urlopen(url, timeout=max(1, min(int(timeout or 10), 60))) as response:
                body = response.read(200000).decode("utf-8", errors="replace")
                status = response.status
            if expected and expected not in body:
                return _fail(f"status={status}\nFEHLER: erwarteter Text "
                             f"'{expected}' fehlt\n" + body[:MAX_RESULT])
            return _ok((f"status={status}\n" + body)[:MAX_RESULT])
    except Exception as exc:  # noqa: BLE001
        return _fail(f"E2E-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte E2E-Aktion: {action}")


def cicd_tool(
    ws: Any, *, action: str = "template", target: str = "github",
    output: str = "", path: str = "",
) -> tuple[bool, str]:
    """CI/CD-Vorlagen erzeugen und vorhandene Pipelines einschaetzen."""
    action = str(action or "template").strip().casefold()
    templates = {
        "github": (".github/workflows/ci.yml", """name: CI
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: '3.13'}
      - run: python -m pip install -r requirements.txt
      - run: python -m pytest -q
      - uses: actions/setup-node@v4
        with: {node-version: '20'}
      - run: npm test
"""),
        "gitlab": (".gitlab-ci.yml", """stages: [test]
test:
  stage: test
  image: python:3.13
  script:
    - python -m pip install -r requirements.txt
    - python -m pytest -q
"""),
    }
    try:
        if action == "template":
            key = target.casefold()
            if key not in templates:
                return _fail(f"Unbekanntes Ziel: {target}. Verfuegbar: {', '.join(templates)}")
            rel, content = templates[key]
            dst = ws.resolve(output or rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
            return _ok(f"CI-Vorlage geschrieben: {_rel(ws, dst)}")
        if action in {"inspect", "list"}:
            root = ws.resolve(path)
            found = []
            for rel in (".github/workflows", ".gitlab-ci.yml", "azure-pipelines.yml",
                        "Jenkinsfile", "package.json", "pyproject.toml"):
                candidate = root / rel
                if candidate.exists():
                    found.append(rel)
            return _ok("Erkannte CI/CD-Dateien: " + (", ".join(found) or "keine"))
    except Exception as exc:  # noqa: BLE001
        return _fail(f"CI/CD-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte CI/CD-Aktion: {action}")


def ide_tool(
    ws: Any, *, action: str = "shortcuts", target: str = "vscode",
    output: str = "", name: str = "", command: str = "", key: str = "",
) -> tuple[bool, str]:
    """IDE-Integration: VS-Code-Tasks, Tastenkuerzel und Ansichts-Vorschau."""
    action = str(action or "shortcuts").strip().casefold()
    shortcuts = _load(ws, "shortcuts", [])
    try:
        if action in {"shortcut_add", "bind"}:
            if not name or not key:
                return _fail("name und key werden benoetigt.")
            shortcuts.append({"name": name[:80], "command": command[:160], "key": key[:80]})
            _save(ws, "shortcuts", shortcuts[-200:])
            return _ok(f"Tastenkuerzel '{name}' = {key} gespeichert.")
        if action in {"shortcuts", "shortcut_list"}:
            rows = [{"name": str(s.get("name", "")), "key": str(s.get("key", "")),
                     "command": str(s.get("command", ""))[:50]} for s in shortcuts]
            return _ok(_fmt_table(rows, ["name", "key", "command"]))
        if action == "vscode":
            if target.casefold() not in {"vscode", "cursor", "windsurf"}:
                return _fail("Unbekanntes IDE-Ziel.")
            tasks = {
                "version": "2.0.0",
                "tasks": [{
                    "label": "Infliction: Backend-Tests",
                    "type": "shell", "command": "python -m pytest -q",
                    "group": "test", "problemMatcher": [],
                }, {
                    "label": "Infliction: Frontend-Tests",
                    "type": "shell", "command": "npm test",
                    "group": "test", "problemMatcher": [],
                }],
            }
            dst = ws.resolve(output or ".vscode/tasks.json")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(tasks, indent=2, ensure_ascii=False), encoding="utf-8")
            return _ok(f"IDE-Tasks geschrieben: {_rel(ws, dst)}")
        if action == "deep_link":
            if not command:
                return _fail("command wird benoetigt (z. B. Dateipfad).")
            location = ws.resolve(command)
            return _ok("vscode://file/" + str(location).replace("\\", "/"))
    except Exception as exc:  # noqa: BLE001
        return _fail(f"IDE-Fehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte IDE-Aktion: {action}")


# ------------------------------------------------------- Webseiten-Monitoring

def watch_tool(
    ws: Any, *, action: str = "list", name: str = "", url: str = "",
    pattern: str = "", limit: int = 30,
) -> tuple[bool, str]:
    """Webseiten auf Aenderungen ueberwachen (Snapshots, kein Hintergrunddienst)."""
    action = str(action or "list").strip().casefold()
    watches = _load(ws, "web_watches", {})
    history = _load(ws, "web_watch_history", [])
    try:
        if action in {"add", "watch"}:
            if not name or not url.startswith(("http://", "https://")):
                return _fail("name und eine http(s)-URL werden benoetigt.")
            watches[name[:100]] = {"url": url[:2000], "pattern": pattern[:500],
                                   "sha": "", "preview": "", "ts": 0}
            _save(ws, "web_watches", watches)
            return _ok(f"Webüberwachung '{name}' registriert: {url}")
        if action in {"list", "sites"}:
            rows = [{"name": k, "url": str(v.get("url", ""))[:70],
                     "letzte_pruefung": time.strftime(
                         "%Y-%m-%d %H:%M:%S", time.localtime(float(v.get("ts") or 0)))
                     if v.get("ts") else "-"}
                    for k, v in sorted(watches.items())][:max(1, min(int(limit or 30), 200))]
            return _ok(_fmt_table(rows, ["name", "url", "letzte_pruefung"]))
        if action in {"check", "poll"}:
            # `add` speichert den Namen gekuerzt - Suche muss denselben Key
            # verwenden, sonst ist ein langer Name nicht mehr auffindbar.
            targets = [name[:100]] if name else list(watches)
            if not targets:
                return _fail("Keine Webüberwachungen registriert.")
            rows = []
            for key in targets:
                entry = watches.get(key)
                if entry is None:
                    return _fail(f"Unbekannte Webüberwachung: {key}")
                target = str(entry.get("url", ""))
                if not target.startswith(("http://", "https://")):
                    return _fail(f"{key}: nur http(s)-URLs erlaubt.")
                with urllib.request.urlopen(target, timeout=10) as response:
                    body = response.read(1_000_000).decode("utf-8", errors="replace")
                needle = str(entry.get("pattern") or "")
                if needle:
                    matches = re.findall(needle, body, re.IGNORECASE)
                    content = "\n".join(str(m) for m in matches[:200])
                else:
                    content = body
                digest = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
                changed = bool(entry.get("sha")) and digest != entry["sha"]
                entry["sha"] = digest
                entry["preview"] = content[:500]
                entry["ts"] = time.time()
                history.append({"ts": entry["ts"], "name": key, "sha": digest,
                                "changed": changed})
                rows.append({"name": key, "aenderung": "ja" if changed else "nein",
                             "bytes": str(len(content)),
                             "vorschau": content[:60].replace("\n", " ")})
            _save(ws, "web_watches", watches)
            _save(ws, "web_watch_history", history[-2000:])
            return _ok(_fmt_table(rows, ["name", "aenderung", "bytes", "vorschau"]))
        if action in {"history", "events"}:
            rows = [{"zeit": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(h.get("ts", 0)))),
                     "name": str(h.get("name", "")),
                     "aenderung": "ja" if h.get("changed") else "nein"}
                    for h in history[-max(1, min(int(limit or 30), 200)):]]
            return _ok(_fmt_table(rows, ["zeit", "name", "aenderung"]))
        if action == "remove":
            key = name[:100]
            if key not in watches:
                return _fail(f"Keine Webüberwachung: {name}")
            watches.pop(key)
            _save(ws, "web_watches", watches)
            return _ok(f"Webüberwachung '{key}' entfernt.")
    except (urllib.error.URLError, OSError) as exc:
        return _fail(f"Webüberwachung nicht erreichbar: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Webüberwachungsfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Webüberwachungs-Aktion: {action}")
