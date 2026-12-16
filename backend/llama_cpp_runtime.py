from __future__ import annotations

import csv
import io
import json
import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from process_lifecycle import terminate_process_tree

FLASH_ATTENTION_MODES = frozenset({"auto", "on", "off"})
KV_CACHE_TYPES = frozenset({
    "f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1",
    "iq4_nl", "q5_0", "q5_1",
})
SLOT_ACTIONS = frozenset({"save", "restore", "erase"})
_RESOURCE_PEAK_KEYS = ("process_memory_bytes", "process_vram_bytes", "kv_cache_bytes")
_SLOT_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_GPU_MEMORY_CACHE_TTL_SECONDS = 1.5
_GPU_MEMORY_CACHE: dict[str, Any] = {"at": 0.0, "value": None}


class LlamaCppRuntimeError(RuntimeError):
    pass


def _parse_gpu_memory_csv(text: str) -> dict[str, Any] | None:
    """Summiere ``nvidia-smi``-Angaben zu Gesamt-, Belegungs- und Freispeicher."""
    total_mib = 0
    used_mib = 0
    free_mib = 0
    rows = 0
    try:
        reader = csv.reader(io.StringIO(str(text or "")))
        for fields in reader:
            values: list[int] = []
            for field in fields[-3:]:
                value = float(str(field).strip().replace('"', ""))
                if not value >= 0 or not math.isfinite(value):
                    raise ValueError("negative oder unendlicher Speicherwert")
                values.append(int(value))
            if len(values) != 3:
                continue
            total_mib += values[0]
            used_mib += values[1]
            free_mib += values[2]
            rows += 1
    except (TypeError, ValueError, OverflowError):
        return None
    if rows == 0 or total_mib <= 0 or used_mib < 0 or free_mib < 0:
        return None
    mib = 1024 * 1024
    return {
        "total_bytes": total_mib * mib,
        "used_bytes": used_mib * mib,
        "free_bytes": free_mib * mib,
        "source": "nvidia-smi",
    }


def _query_gpu_memory_snapshot() -> dict[str, Any] | None:
    """Best-effort GPU-Gesamtbelegung, kurz gecacht fuer UI-Polls."""
    now = time.monotonic()
    cached = _GPU_MEMORY_CACHE.get("value")
    cached_at = float(_GPU_MEMORY_CACHE.get("at") or 0.0)
    if cached_at > 0 and now - cached_at < _GPU_MEMORY_CACHE_TTL_SECONDS:
        return dict(cached) if isinstance(cached, dict) else None
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        _GPU_MEMORY_CACHE.update({"at": now, "value": None})
        return None
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        result = subprocess.run(
            [nvidia_smi, "--query-gpu=memory.total,memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=1.5,
            creationflags=creationflags, check=False,
        )
        parsed = _parse_gpu_memory_csv(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        parsed = None
    _GPU_MEMORY_CACHE.update({"at": now, "value": parsed})
    return dict(parsed) if parsed else None


def _read_log_tail(path: Path, limit: int = 4000, start_offset: int = 0) -> str:
    try:
        with path.open("rb") as handle:
            size = path.stat().st_size
            offset = min(max(0, int(start_offset)), size)
            handle.seek(max(offset, size - limit))
            return handle.read(min(limit, size - handle.tell())).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _classify_runtime_failure(detail: str) -> str:
    lowered = detail.casefold()
    memory_markers = (
        "out of memory", "out of device memory", "not enough memory",
        "failed to allocate", "allocation failed", "allocation failure",
        "cudamalloc failed", "vk_error_out_of_device_memory",
    )
    return "out_of_memory" if any(marker in lowered for marker in memory_markers) else "process_exit"


def _startup_progress_message(detail: str) -> str:
    """Turn llama.cpp's changing startup log into a short, path-free UI status."""
    lowered = str(detail or "").casefold()
    if not lowered:
        return "llama.cpp startet und bereitet das Modell vor …"
    if any(marker in lowered for marker in (
        "server is listening", "listening on", "server listening",
    )):
        return "Modell geladen. API-Schnittstelle wird bereitgestellt …"
    if any(marker in lowered for marker in (
        "llama_context", "kv self size", "kv cache size", "graph splits",
        "compute buffer",
    )):
        return "Gewichte geladen. Kontextspeicher und Rechenpuffer werden eingerichtet …"
    match = re.search(r"offloaded\s+(\d+)\s*/\s*(\d+)\s+layers", lowered)
    if match:
        done, total = match.groups()
        if done == total:
            return f"Gewichte geladen ({done}/{total} GPU-Layer). Initialisierung läuft …"
        return f"Verteile Modellgewichte auf GPU und Arbeitsspeicher ({done}/{total} Layer) …"
    if "offloading" in lowered and "layer" in lowered:
        return "Verteile Modellgewichte auf GPU und Arbeitsspeicher …"
    if any(marker in lowered for marker in (
        "loading model tensors", "lazy read enabled", "enabling prefetch",
    )):
        return "Lade Modellgewichte vom Datenträger. Bei großen Modellen kann das einige Minuten dauern …"
    return "llama.cpp initialisiert das Modell. Der Prozess läuft noch …"


def _default_slot_save_path() -> Path:
    """Stabiler, app-eigener Ort für persistente llama.cpp-Slot-Caches."""
    from crypto import default_key_dir

    return default_key_dir() / "data" / "llama_cpp_slot_cache"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_content_hashes(
    paths: dict[str, str | None], cache_path: Path,
) -> dict[str, str | None]:
    """Bind full content hashes without rehashing unchanged large GGUFs.

    Every scope uses complete SHA-256 values. The on-disk cache is keyed by
    path, size, mtime and ctime, so an unchanged multi-gigabyte model does not
    add a full read to every server start. Any identity change forces a new
    full-file hash before the runtime starts.
    """
    stored: dict[str, Any] = {}
    try:
        loaded = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            stored = loaded
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        stored = {}
    result: dict[str, str | None] = {}
    changed = False
    for label, raw_path in paths.items():
        if not raw_path:
            result[label] = None
            continue
        try:
            resolved = Path(raw_path).expanduser().resolve(strict=True)
            stat = resolved.stat()
        except OSError as exc:
            raise LlamaCppRuntimeError(
                f"Datei für den Cache-Scope wurde nicht gefunden: {exc}"
            ) from exc
        identity = {
            "path": str(resolved), "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns,
        }
        record = stored.get(identity["path"])
        valid = (
            isinstance(record, dict)
            and all(record.get(key) == value for key, value in identity.items())
            and isinstance(record.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is not None
        )
        if valid:
            result[label] = record["sha256"]
            continue
        try:
            content_hash = _sha256_file(resolved)
        except OSError as exc:
            raise LlamaCppRuntimeError(
                f"Inhalts-Hash konnte nicht berechnet werden: {exc}"
            ) from exc
        result[label] = content_hash
        stored[identity["path"]] = {**identity, "sha256": content_hash}
        changed = True
    if changed:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = cache_path.with_name(cache_path.name + ".tmp")
            temp_path.write_text(
                json.dumps(stored, sort_keys=True, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(temp_path, cache_path)
        except OSError:
            # The hashes are still part of this runtime scope; only the
            # cross-restart shortcut is unavailable.
            pass
    return result


def _validate_slot_filename(filename: Any) -> str:
    if (not isinstance(filename, str) or ".." in filename
            or _SLOT_FILENAME_RE.fullmatch(filename) is None):
        raise LlamaCppRuntimeError(
            "Slot-Dateiname muss 1 bis 120 ASCII-Zeichen aus "
            "Buchstaben, Ziffern, Punkt, Unterstrich oder Bindestrich enthalten "
            "und darf keine Verzeichnisanteile oder '..' enthalten."
        )
    return filename


def _parse_slot_metrics(detail: str) -> dict[str, Any] | None:
    """Read bounded per-slot KV state from llama.cpp's /slots endpoint."""
    try:
        payload = json.loads(str(detail or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, list):
        return None
    slots: list[dict[str, Any]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        identifier = entry.get("id")
        if type(identifier) is not int or not 0 <= identifier <= 4095:
            continue
        row: dict[str, Any] = {"id": identifier}
        for key in (
            "id_task", "n_ctx", "n_prompt_tokens",
            "n_prompt_tokens_processed", "n_prompt_tokens_cache",
        ):
            value = entry.get(key)
            if type(value) is int and value >= 0:
                row[key] = value
        processing = entry.get("is_processing")
        if type(processing) is bool:
            row["is_processing"] = processing
        next_token = entry.get("next_token")
        if (isinstance(next_token, list) and next_token
                and isinstance(next_token[0], dict)):
            decoded = next_token[0].get("n_decoded")
            if type(decoded) is int and decoded >= 0:
                row["next_token_n_decoded"] = decoded
        slots.append(row)
    if not slots:
        return None
    slots.sort(key=lambda row: row["id"])
    return {
        "slots": slots,
        "slot_count": len(slots),
        "cached_prompt_tokens_total": sum(
            row.get("n_prompt_tokens_cache", 0) for row in slots
        ),
    }


def _parse_kv_cache_metrics(detail: str) -> dict[str, Any]:
    """Extract KV allocation measurements emitted by llama.cpp, when present."""
    number = r"[0-9]+(?:\.[0-9]+)?"
    buffers = []
    for match in re.finditer(
        rf"(?P<backend>[A-Za-z0-9_-]+)\s+KV buffer size\s*=\s*(?P<size>{number})\s*MiB",
        detail,
        flags=re.IGNORECASE,
    ):
        try:
            size_mib = float(match.group("size"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(size_mib) or size_mib <= 0:
            continue
        size_bytes = round(size_mib * 1024 * 1024)
        buffers.append({
            "backend": match.group("backend"),
            "size_bytes": size_bytes,
            "size_mib": size_mib,
        })

    total_pattern = re.compile(
        rf"(?:KV self size|\bsize)\s*=\s*(?P<total>[^\s,]+)\s*MiB"
        rf"(?:\s*\(\s*(?P<cells>\d+)\s+cells,\s*(?P<layers>\d+)\s+layers,"
        rf"\s*(?P<sequences>\d+)/(?:\d+)\s+seqs\s*\))?"
        rf"\s*,\s*K\s*\((?P<k_type>[^)]+)\)\s*:\s*(?P<k_size>{number})\s*MiB"
        rf"\s*,\s*V\s*\((?P<v_type>[^)]+)\)\s*:\s*(?P<v_size>{number})\s*MiB",
        flags=re.IGNORECASE,
    )
    total = None
    for match in total_pattern.finditer(detail):
        try:
            total_mib = float(match.group("total"))
            k_mib = float(match.group("k_size"))
            v_mib = float(match.group("v_size"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(value) and value >= 0 for value in (k_mib, v_mib)):
            continue
        total = {
            "reported_total_bytes": round(total_mib * 1024 * 1024)
            if math.isfinite(total_mib) and total_mib >= 0 else None,
            "cache_types": {
                "k": match.group("k_type").strip(),
                "v": match.group("v_type").strip(),
            },
            "kv_bytes": {
                "k": round(k_mib * 1024 * 1024),
                "v": round(v_mib * 1024 * 1024),
            },
            "cells": int(match.group("cells")) if match.group("cells") else None,
            "layers": int(match.group("layers")) if match.group("layers") else None,
            "sequences": int(match.group("sequences")) if match.group("sequences") else None,
        }

    result: dict[str, Any] = {
        "buffers": buffers,
        "buffer_bytes": sum(item["size_bytes"] for item in buffers) if buffers else None,
        "reported_total_bytes": None,
        "cache_types": None,
        "kv_bytes": None,
        "cells": None,
        "layers": None,
        "sequences": None,
    }
    if total is not None:
        result.update(total)
    return result


def _parse_prompt_cache_metrics(detail: str) -> dict[str, Any] | None:
    """Read cumulative prompt-cache counters from llama.cpp's Prometheus endpoint."""
    values: dict[str, int] = {}
    names = {
        "llamacpp:prompt_tokens_total": "processed_tokens_total",
        "llamacpp:prompt_tokens_cached_total": "reused_tokens_total",
    }
    for line in str(detail or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for metric, key in names.items():
            match = re.match(
                rf"^{re.escape(metric)}(?:\{{[^}}\r\n]*\}})?\s+([^\s]+)(?:\s|$)",
                line,
            )
            if not match:
                continue
            try:
                value = Decimal(match.group(1))
            except (InvalidOperation, TypeError, ValueError, OverflowError):
                continue
            if not value.is_finite() or value < 0 or value != value.to_integral_value():
                continue
            values[key] = values.get(key, 0) + int(value)
            break
    if not values:
        return None
    processed = values.get("processed_tokens_total")
    reused = values.get("reused_tokens_total")
    result: dict[str, Any] = {
        "processed_tokens_total": processed,
        "reused_tokens_total": reused,
        "reuse_ratio": None,
    }
    if processed is not None and reused is not None and processed + reused > 0:
        result["reuse_ratio"] = float(Decimal(reused) / Decimal(processed + reused))
    return result


def _prompt_cache_scope_fingerprint(
    *, server_path: str, model_path: str, mmproj_path: str | None,
    runtime_generation: str, context: int, template_sha256: str | None,
    cache_prompt: bool, cache_reuse: int,
    cache_type_k: str, cache_type_v: str,
    content_hashes: dict[str, str | None] | None = None,
) -> str:
    def file_identity(path: str | None) -> dict[str, Any] | None:
        if not path:
            return None
        resolved = Path(path).resolve()
        stat = resolved.stat()
        return {
            "path": str(resolved),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }

    payload = {
        "server": file_identity(server_path),
        "model": file_identity(model_path),
        "mmproj": file_identity(mmproj_path),
        "runtime_generation": str(runtime_generation),
        "context": int(context),
        "template_sha256": str(template_sha256 or ""),
        "cache_prompt": bool(cache_prompt),
        "cache_reuse": int(cache_reuse),
        "cache_type_k": str(cache_type_k),
        "cache_type_v": str(cache_type_v),
        "content_hashes": {
            label: value for label, value in (content_hashes or {}).items()
            if label in {"server", "model", "mmproj"}
        },
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class LlamaCppRuntime:
    def __init__(self):
        self._lock = threading.RLock()
        self._process: Any | None = None
        self._log_handle: Any | None = None
        self._config: dict[str, Any] = {}
        self._last_failure: dict[str, Any] | None = None
        self._log_offset = 0
        self._resource_peaks: dict[str, int] = {}

    @staticmethod
    def _file(path: str, label: str) -> Path:
        candidate = Path(str(path or "")).expanduser()
        try:
            candidate = candidate.resolve(strict=True)
        except OSError as exc:
            raise LlamaCppRuntimeError(f"{label} wurde nicht gefunden.") from exc
        if not candidate.is_file():
            raise LlamaCppRuntimeError(f"{label} ist keine Datei.")
        return candidate

    @staticmethod
    def _server_help_text(server_path: str) -> str:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [server_path, "--help"], capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=5.0, creationflags=creationflags, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return f"{result.stdout or ''}\n{result.stderr or ''}"

    @staticmethod
    def _help_option_block(help_text: str, option: str) -> str | None:
        option_pattern = re.compile(
            rf"(?<![A-Za-z0-9_-]){re.escape(option)}(?=[\s,=]|$)", re.IGNORECASE,
        )
        lines = str(help_text or "").splitlines()
        for index, line in enumerate(lines):
            if not option_pattern.search(line):
                continue
            block = [line]
            for continuation in lines[index + 1:index + 5]:
                if re.match(r"^\s*-\S", continuation):
                    break
                block.append(continuation)
            return "\n".join(block)
        return None

    @staticmethod
    def _without_option_value(arguments: list[str], option: str) -> list[str]:
        result: list[str] = []
        index = 0
        while index < len(arguments):
            if arguments[index] == option:
                index += 2
                continue
            result.append(arguments[index])
            index += 1
        return result

    @classmethod
    def _prepare_flash_attention_option(
        cls, command: list[str], help_text: str, mode: str,
    ) -> tuple[list[str], set[str]]:
        block = cls._help_option_block(help_text, "--flash-attn")
        if block is None:
            if mode != "auto":
                raise LlamaCppRuntimeError(
                    "Die installierte llama-server-Version bestätigt `--flash-attn` "
                    f"nicht; Modus `{mode}` kann nicht gestartet werden. "
                    "Aktualisiere llama.cpp oder wähle auto."
                )
            return (
                cls._without_option_value(command, "--flash-attn"),
                {"LLAMA_ARG_FLASH_ATTN"},
            )
        choice_match = re.search(
            r"--flash-attn\s+(?:\[([^\]]+)\]|<([^>]+)>)", block,
            re.IGNORECASE,
        )
        if choice_match:
            choice_text = choice_match.group(1) or choice_match.group(2) or ""
            allowed = {
                value.casefold()
                for value in re.findall(r"[a-z]+", choice_text)
            }
            if mode.casefold() not in allowed:
                raise LlamaCppRuntimeError(
                    f"Die installierte llama-server-Version unterstützt den "
                    f"Flash-Attention-Modus `{mode}` nicht. Unterstützt: "
                    f"{', '.join(sorted(allowed))}."
                )
        return list(command), set()

    @classmethod
    def _prepare_cache_type_options(
        cls, command: list[str], help_text: str, *,
        cache_type_k: str, cache_type_v: str,
    ) -> tuple[list[str], set[str]]:
        prepared = list(command)
        unset_environment: set[str] = set()
        for option, selected, variable in (
            ("--cache-type-k", cache_type_k, "LLAMA_ARG_CACHE_TYPE_K"),
            ("--cache-type-v", cache_type_v, "LLAMA_ARG_CACHE_TYPE_V"),
        ):
            block = cls._help_option_block(help_text, option)
            if selected == "f16":
                if block is None:
                    prepared = cls._without_option_value(prepared, option)
                    unset_environment.add(variable)
                continue
            if block is None:
                raise LlamaCppRuntimeError(
                    f"Die installierte llama-server-Version bestätigt `{option}` nicht; "
                    f"KV-Typ `{selected}` kann nicht sicher gestartet werden. "
                    "Aktualisiere llama.cpp oder wähle f16."
                )
            allowed_match = re.search(
                r"allowed values?:\s*([^\r\n(]+)", block, re.IGNORECASE,
            )
            if allowed_match:
                allowed = {
                    value.casefold()
                    for value in re.findall(r"[a-z][a-z0-9_]*", allowed_match.group(1))
                }
                if selected.casefold() not in allowed:
                    raise LlamaCppRuntimeError(
                        f"Die installierte llama-server-Version unterstützt `{selected}` "
                        f"für `{option}` nicht. Unterstützt: {', '.join(sorted(allowed))}."
                    )
        return prepared, unset_environment

    @classmethod
    def _supports_metrics_endpoint(cls, server_path: str) -> bool:
        return re.search(
            r"(?m)^\s*--metrics(?:\s|,|$)", cls._server_help_text(server_path),
        ) is not None

    @classmethod
    def _supports_reranking_endpoint(cls, server_path: str) -> bool:
        help_text = cls._server_help_text(server_path)
        return (
            re.search(r"(?m)^\s*--(?:rerank|reranking)(?:\s|,|$)", help_text) is not None
            and re.search(r"(?m)^\s*--pooling(?:\s|,|$)", help_text) is not None
            and re.search(r"(?m)^\s*--embedding(?:s)?(?:\s|,|$)", help_text) is not None
        )

    @classmethod
    def _supports_slots_endpoint(cls, server_path: str) -> bool:
        return re.search(
            r"(?m)^\s*--slots(?:\s|,|$)", cls._server_help_text(server_path),
        ) is not None

    @classmethod
    def _supports_slot_save(cls, server_path: str) -> bool:
        return re.search(
            r"(?m)^\s*--slot-save-path(?:\s|,|$)",
            cls._server_help_text(server_path),
        ) is not None

    @classmethod
    def build_command(
        cls, server_path: str, model_path: str, *, mmproj_path: str | None = None, mmproj_offload: bool = True,
        context: int = 8192, threads: int | None = None,
        gpu_layers: int | Literal["auto", "all"] = "auto",
        gpu_fit_target_mib: int = 1024, fit_context_min: int | None = None,
        port: int = 9931, tool_calling: bool = False,
        flash_attention: str = "auto", cache_type_k: str = "f16",
        cache_type_v: str = "f16", cache_prompt: bool = True,
        cache_reuse: int = 0, reranking: bool = False,
        slots_enabled: bool = True, slot_save_path: str | None = None,
        spec_type: str = "none", spec_draft_n_max: int = 3,
    ) -> list[str]:
        command, _ = cls._build_command_with_model_info(
            server_path, model_path, mmproj_path=mmproj_path, mmproj_offload=mmproj_offload,
            context=context, threads=threads, gpu_layers=gpu_layers,
            gpu_fit_target_mib=gpu_fit_target_mib,
            fit_context_min=fit_context_min, port=port,
            tool_calling=tool_calling, flash_attention=flash_attention,
            cache_type_k=cache_type_k, cache_type_v=cache_type_v,
            cache_prompt=cache_prompt, cache_reuse=cache_reuse,
            reranking=reranking, slots_enabled=slots_enabled,
            slot_save_path=slot_save_path,
            spec_type=spec_type, spec_draft_n_max=spec_draft_n_max,
        )
        return command

    @classmethod
    def _build_command_with_model_info(
        cls, server_path: str, model_path: str, *, mmproj_path: str | None = None, mmproj_offload: bool = True,
        context: int = 8192, threads: int | None = None,
        gpu_layers: int | Literal["auto", "all"] = "auto",
        gpu_fit_target_mib: int = 1024, fit_context_min: int | None = None,
        port: int = 9931, tool_calling: bool = False,
        flash_attention: str = "auto", cache_type_k: str = "f16",
        cache_type_v: str = "f16", cache_prompt: bool = True,
        cache_reuse: int = 0, reranking: bool = False,
        slots_enabled: bool = True, slot_save_path: str | None = None,
        spec_type: str = "none", spec_draft_n_max: int = 3,
    ) -> tuple[list[str], dict[str, Any]]:
        server = cls._file(server_path, "llama-server")
        model = cls._file(model_path, "GGUF-Modell")
        if server.name.casefold() not in {"llama-server", "llama-server.exe"}:
            raise LlamaCppRuntimeError("Die ausführbare Datei muss llama-server heißen.")
        if not 256 <= int(context) <= 1_048_576:
            raise LlamaCppRuntimeError("Kontextgröße muss zwischen 256 und 1.048.576 liegen.")
        if threads is not None and not 1 <= int(threads) <= 256:
            raise LlamaCppRuntimeError("Threads muss zwischen 1 und 256 liegen.")
        if (type(gpu_fit_target_mib) is not int
                or not 256 <= gpu_fit_target_mib <= 32768):
            raise LlamaCppRuntimeError("VRAM-Reserve muss zwischen 256 und 32768 MiB liegen.")
        if fit_context_min is None:
            fit_context_min = min(4096, int(context))
        if (type(fit_context_min) is not int or fit_context_min < 256
                or fit_context_min > int(context)):
            raise LlamaCppRuntimeError("Fit-Mindestkontext muss zwischen 256 und der angeforderten Kontextgröße liegen.")
        if gpu_layers not in {"auto", "all"}:
            try:
                gpu_layers = int(gpu_layers)
            except (TypeError, ValueError) as exc:
                raise LlamaCppRuntimeError("GPU-Layer muss 'auto', 'all' oder eine Zahl von 0 bis 1024 sein.") from exc
            if not 0 <= gpu_layers <= 1024:
                raise LlamaCppRuntimeError("GPU-Layer muss zwischen 0 und 1024 liegen.")
        if not 1024 <= int(port) <= 65535:
            raise LlamaCppRuntimeError("Port muss zwischen 1024 und 65535 liegen.")
        if type(reranking) is not bool:
            raise LlamaCppRuntimeError("reranking muss ein boolescher Wert sein.")
        if flash_attention not in FLASH_ATTENTION_MODES:
            raise LlamaCppRuntimeError("Flash Attention muss auto, on oder off sein.")
        if cache_type_k not in KV_CACHE_TYPES or cache_type_v not in KV_CACHE_TYPES:
            raise LlamaCppRuntimeError("Ungültiger KV-Cache-Typ für K oder V.")
        if type(cache_prompt) is not bool:
            raise LlamaCppRuntimeError("Prompt-Caching muss ein boolescher Wert sein.")
        if type(cache_reuse) is not int or not 0 <= cache_reuse <= 4096:
            raise LlamaCppRuntimeError("Prefix-Cache-Wiederverwendung muss zwischen 0 und 4096 Tokens liegen.")
        if cache_reuse > 0 and not cache_prompt:
            raise LlamaCppRuntimeError("Prefix-Cache-Wiederverwendung setzt Prompt-Caching voraus.")
        if type(slots_enabled) is not bool:
            raise LlamaCppRuntimeError("Slot-Monitoring muss ein boolescher Wert sein.")
        if spec_type not in {"none", "draft-mtp"}:
            raise LlamaCppRuntimeError("Spekulativer Decoding-Typ muss none oder draft-mtp sein.")
        if type(spec_draft_n_max) is not int or not 1 <= spec_draft_n_max <= 16:
            raise LlamaCppRuntimeError("Die maximale Zahl spekulativer Tokens muss zwischen 1 und 16 liegen.")
        resolved_slot_save_path = None
        if slot_save_path is not None:
            candidate = Path(slot_save_path).expanduser()
            if not candidate.is_dir():
                raise LlamaCppRuntimeError("Slot-Save-Pfad ist kein vorhandenes Verzeichnis.")
            resolved_slot_save_path = candidate.resolve()

        from gguf_inspector import inspect_gguf

        inspected = json.loads(inspect_gguf(str(model)))
        if not inspected.get("success"):
            raise LlamaCppRuntimeError(f"GGUF-Prüfung fehlgeschlagen: {inspected.get('error', 'unbekannter Fehler')}")
        raw_template = (inspected.get("metadata") or {}).get("tokenizer.chat_template")
        template_info: dict[str, Any] = {"template_status": "unknown", "template_sha256": None}
        if isinstance(raw_template, str) and raw_template:
            template_info = {
                "template_status": "fingerprinted",
                "template_sha256": hashlib.sha256(raw_template.encode("utf-8")).hexdigest(),
            }
        elif (isinstance(raw_template, dict) and raw_template.get("omitted") is True
              and isinstance(raw_template.get("sha256"), str)):
            template_info = {
                "template_status": "fingerprinted",
                "template_sha256": raw_template["sha256"],
            }
        max_context = None
        architecture = inspected.get("architecture")
        for key, value in (inspected.get("metadata") or {}).items():
            if key == f"{architecture}.context_length" and isinstance(value, int):
                max_context = value
                break
        if max_context and int(context) > max_context:
            raise LlamaCppRuntimeError(f"Kontextgröße überschreitet die Modellgrenze von {max_context} Tokens.")

        command = [
            str(server), "--model", str(model), "--ctx-size", str(int(context)),
            "--n-gpu-layers", str(gpu_layers), "--fit", "on",
            "--fit-target", str(gpu_fit_target_mib), "--fit-ctx", str(fit_context_min),
            "--log-verbosity", "4",
            "--flash-attn", flash_attention,
            "--cache-type-k", cache_type_k, "--cache-type-v", cache_type_v,
            "--cache-prompt" if cache_prompt else "--no-cache-prompt",
            "--cache-reuse", str(cache_reuse),
            "--metrics",
            "--host", "127.0.0.1",
            "--port", str(int(port)),
        ]
        if slots_enabled:
            command.append("--slots")
        if resolved_slot_save_path is not None:
            command.extend(("--slot-save-path", str(resolved_slot_save_path)))
        if threads is not None:
            command.extend(("--threads", str(int(threads))))
        if type(mmproj_offload) is not bool:
            raise LlamaCppRuntimeError("mmproj_offload muss ein boolescher Wert sein.")
        if mmproj_path:
            mmproj = cls._file(mmproj_path, "Vision-Projektor")
            projector = json.loads(inspect_gguf(str(mmproj)))
            if not projector.get("success") or projector.get("architecture") != "clip":
                raise LlamaCppRuntimeError("Vision-Projektor ist kein gültiger CLIP-GGUF.")
            command.extend(("--mmproj", str(mmproj)))
            if not mmproj_offload:
                command.append("--no-mmproj-offload")
        if tool_calling:
            command.append("--jinja")
        if spec_type == "draft-mtp":
            command.extend(("--spec-type", spec_type, "--spec-draft-n-max", str(spec_draft_n_max)))
        if reranking:
            command.extend(("--embedding", "--pooling", "rank", "--reranking"))
        return command, template_info

    def start(
        self, server_path: str, model_path: str, *, mmproj_path: str | None = None, mmproj_offload: bool = True,
        context: int = 8192, threads: int | None = None,
        gpu_layers: int | Literal["auto", "all"] = "auto",
        gpu_fit_target_mib: int = 1024, fit_context_min: int | None = None,
        port: int = 9931, uncensored_confirmed: bool = False,
        tool_calling: bool = False, flash_attention: str = "auto",
        cache_type_k: str = "f16", cache_type_v: str = "f16",
        cache_prompt: bool = True, cache_reuse: int = 0,
        reranking: bool = False, slots_enabled: bool = True,
        slot_save_path: str | None = None,
        spec_type: str = "none", spec_draft_n_max: int = 3,
    ) -> dict[str, Any]:
        if not reranking and uncensored_confirmed is not True:
            raise LlamaCppRuntimeError("Bestätige ausdrücklich, dass du dieses lokale Modell freigibst.")
        resolved_slot_save_path = None
        if cache_prompt:
            candidate = (
                Path(slot_save_path).expanduser()
                if slot_save_path is not None else _default_slot_save_path()
            )
            try:
                candidate.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise LlamaCppRuntimeError(
                    f"Slot-Save-Verzeichnis konnte nicht angelegt werden: {exc}"
                ) from exc
            if not candidate.is_dir():
                raise LlamaCppRuntimeError("Slot-Save-Pfad ist kein Verzeichnis.")
            resolved_slot_save_path = candidate.resolve()
        command, template_info = self._build_command_with_model_info(
            server_path, model_path, mmproj_path=mmproj_path, mmproj_offload=mmproj_offload, context=context,
            threads=threads, gpu_layers=gpu_layers,
            gpu_fit_target_mib=gpu_fit_target_mib,
            fit_context_min=fit_context_min, port=port,
            tool_calling=tool_calling, flash_attention=flash_attention,
            cache_type_k=cache_type_k, cache_type_v=cache_type_v,
            cache_prompt=cache_prompt, cache_reuse=cache_reuse,
            reranking=reranking, slots_enabled=slots_enabled,
            slot_save_path=str(resolved_slot_save_path) if resolved_slot_save_path else None,
            spec_type=spec_type, spec_draft_n_max=spec_draft_n_max,
        )
        help_text = self._server_help_text(command[0])
        if mmproj_path and not mmproj_offload and "--no-mmproj-offload" not in help_text:
            raise LlamaCppRuntimeError("Diese llama-server-Version unterstützt keine CPU-Ausführung des Vision-Projektors.")
        if spec_type == "draft-mtp" and not re.search(
            r"(?m)^\s*--spec-type(?:\s|,|$)", help_text,
        ):
            raise LlamaCppRuntimeError("Diese llama-server-Version unterstützt kein draft-mtp.")
        command, clear_flash_environment = self._prepare_flash_attention_option(
            command, help_text, flash_attention,
        )
        command, clear_cache_environment = self._prepare_cache_type_options(
            command, help_text, cache_type_k=cache_type_k,
            cache_type_v=cache_type_v,
        )
        if reranking and not (
            re.search(r"(?m)^\s*--(?:rerank|reranking)(?:\s|,|$)", help_text) is not None
            and re.search(r"(?m)^\s*--pooling(?:\s|,|$)", help_text) is not None
            and re.search(r"(?m)^\s*--embedding(?:s)?(?:\s|,|$)", help_text) is not None
        ):
            raise LlamaCppRuntimeError(
                "Diese llama-server-Version unterstützt nicht gleichzeitig "
                "--reranking, --pooling und --embedding."
            )
        metrics_enabled = re.search(
            r"(?m)^\s*--metrics(?:\s|,|$)", help_text,
        ) is not None
        slots_supported = slots_enabled and re.search(
            r"(?m)^\s*--slots(?:\s|,|$)", help_text,
        ) is not None
        slot_save_supported = resolved_slot_save_path is not None and re.search(
            r"(?m)^\s*--slot-save-path(?:\s|,|$)", help_text,
        ) is not None
        if not metrics_enabled:
            command = [argument for argument in command if argument != "--metrics"]
        if not slots_supported:
            command = [argument for argument in command if argument != "--slots"]
        if not slot_save_supported:
            stripped: list[str] = []
            index = 0
            while index < len(command):
                if command[index] == "--slot-save-path":
                    index += 2
                    continue
                stripped.append(command[index])
                index += 1
            command = stripped
        prompt_cache_scope_sha256 = None
        content_hashes: dict[str, str | None] = {}
        if cache_prompt:
            content_hashes = _file_content_hashes(
                {
                    "server": str(command[0]), "model": str(model_path),
                    "mmproj": str(mmproj_path) if mmproj_path else None,
                },
                resolved_slot_save_path / "file_hashes.json",
            )
            prompt_cache_scope_sha256 = _prompt_cache_scope_fingerprint(
                server_path=str(command[0]), model_path=str(model_path),
                mmproj_path=str(mmproj_path) if mmproj_path else None,
                runtime_generation=uuid.uuid4().hex, context=int(context),
                template_sha256=template_info.get("template_sha256"),
                cache_prompt=cache_prompt, cache_reuse=cache_reuse,
                cache_type_k=cache_type_k, cache_type_v=cache_type_v,
                content_hashes=content_hashes,
            )
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                raise LlamaCppRuntimeError("Eine llama.cpp-Instanz läuft bereits.")
            self._resource_peaks = {}
            self._close_log()
            self._last_failure = None
            log_path = Path(tempfile.gettempdir()) / "infliction-llama-server.log"
            try:
                log_offset = log_path.stat().st_size
            except OSError:
                log_offset = 0
            self._log_offset = log_offset
            self._log_handle = log_path.open("ab")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            child_environment = None
            clear_environment = clear_flash_environment | clear_cache_environment
            if clear_environment:
                child_environment = os.environ.copy()
                for variable in clear_environment:
                    child_environment.pop(variable, None)
            try:
                self._process = subprocess.Popen(
                    command, cwd=Path(command[0]).parent, stdin=subprocess.DEVNULL,
                    stdout=self._log_handle, stderr=subprocess.STDOUT,
                    creationflags=creationflags, start_new_session=os.name != "nt",
                    **({"env": child_environment} if child_environment is not None else {}),
                )
            except OSError as exc:
                self._close_log()
                raise LlamaCppRuntimeError(f"llama-server konnte nicht gestartet werden: {exc}") from exc
            return_code = self._process.poll()
            if return_code is not None:
                self._log_handle.flush()
                detail = _read_log_tail(log_path, start_offset=log_offset)
                self._process = None
                self._config = {}
                self._last_failure = None
                self._close_log()
                suffix = f" Ausgabe: {detail}" if detail else ""
                raise LlamaCppRuntimeError(
                    f"llama-server wurde direkt mit Exit-Code {return_code} beendet.{suffix}"
                )
            self._config = {
                "model_id": Path(model_path).stem,
                "model_path": str(Path(model_path).resolve()),
                "mmproj_path": str(Path(mmproj_path).resolve()) if mmproj_path else None,
                "mmproj_offload": mmproj_offload,
                "context": int(context), "threads": int(threads) if threads is not None else None,
                "gpu_layers": gpu_layers, "gpu_fit_target_mib": gpu_fit_target_mib,
                "fit_context_min": fit_context_min, "port": int(port),
                "flash_attention": flash_attention,
                "cache_type_k": cache_type_k, "cache_type_v": cache_type_v,
                "cache_prompt": cache_prompt, "cache_reuse": cache_reuse,
                "metrics_enabled": metrics_enabled,
                "slots_enabled": bool(slots_supported),
                "slot_save_path": (
                    str(resolved_slot_save_path) if resolved_slot_save_path else None
                ),
                "slot_save_supported": bool(slot_save_supported),
                "server_sha256": content_hashes.get("server"),
                "model_sha256": content_hashes.get("model"),
                "mmproj_sha256": content_hashes.get("mmproj"),
                "uncensored_confirmed": bool(not reranking and uncensored_confirmed is True),
                "tool_calling": bool(tool_calling),
                "reranking": bool(reranking),
                **template_info,
                "log_path": str(log_path),
            }
            if prompt_cache_scope_sha256:
                self._config["prompt_cache_scope_sha256"] = prompt_cache_scope_sha256
            return self.status()

    def _close_log(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None

    def status(self, *, include_gpu_memory: bool = False) -> dict[str, Any]:
        with self._lock:
            preliminary = self._process
            should_query_gpu = include_gpu_memory and preliminary is not None \
                and preliminary.poll() is None
        gpu_snapshot = _query_gpu_memory_snapshot() if should_query_gpu else None
        with self._lock:
            process = self._process
            running = process is not None and process.poll() is None
            resource_peaks = dict(self._resource_peaks)
            if process is not None and not running and self._last_failure is None:
                log_value = self._config.get("log_path")
                detail = _read_log_tail(
                    Path(log_value), start_offset=self._log_offset
                ) if isinstance(log_value, str) and log_value else ""
                exit_code = process.poll()
                failure_kind = _classify_runtime_failure(detail)
                if failure_kind == "out_of_memory":
                    message = "llama-server wurde wegen eines Speicher- oder VRAM-Fehlers beendet."
                else:
                    message = f"llama-server wurde mit Exit-Code {exit_code} beendet."
                self._last_failure = {
                    "exit_code": exit_code,
                    "failure_kind": failure_kind,
                    "failure_message": message,
                    "failure_detail": detail[-2000:],
                }
            visible_config = self._config if running else {
                key: self._config[key] for key in ("model_id", "log_path") if key in self._config
            }
            log_value = self._config.get("log_path")
            startup_progress = (
                _startup_progress_message(_read_log_tail(
                    Path(log_value), limit=65536,
                    start_offset=self._log_offset,
                ))
                if running and isinstance(log_value, str) and log_value else None
            )
            kv_cache = _parse_kv_cache_metrics(
                _read_log_tail(
                    Path(log_value), limit=65536,
                    start_offset=self._log_offset,
                )
            ) if isinstance(log_value, str) and log_value else None
            prompt_cache_metrics = None
            port = self._config.get("port")
            if running and self._config.get("metrics_enabled") is True and type(port) is int:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/metrics", timeout=0.35,
                    ) as response:
                        payload = response.read(256 * 1024).decode("utf-8", "replace")
                    prompt_cache_metrics = _parse_prompt_cache_metrics(payload)
                except (OSError, urllib.error.URLError, TimeoutError, ValueError):
                    pass
            slot_state = None
            if running and self._config.get("slots_enabled") is True and type(port) is int:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/slots", timeout=0.35,
                    ) as response:
                        payload = response.read(256 * 1024).decode("utf-8", "replace")
                    slot_state = _parse_slot_metrics(payload)
                except (OSError, urllib.error.URLError, TimeoutError, ValueError):
                    pass
            result = {
                "running": running,
                "pid": getattr(process, "pid", None) if running else None,
                **({"startup_progress": startup_progress}
                   if startup_progress else {}),
                "base_url": f"http://127.0.0.1:{self._config.get('port', 9931)}/v1" if running else None,
                "reranking": bool(self._config.get("reranking")) if running else False,
                **visible_config,
                **({"kv_cache": kv_cache} if kv_cache and (
                    kv_cache["buffers"] or kv_cache["reported_total_bytes"] is not None
                ) else {}),
                **({"prompt_cache_metrics": prompt_cache_metrics}
                   if prompt_cache_metrics is not None else {}),
                **({"slots": slot_state} if slot_state is not None else {}),
                **({"resource_peaks": resource_peaks} if resource_peaks else {}),
                **(self._last_failure or {}),
            }
            if running and gpu_snapshot:
                gpu_memory = dict(gpu_snapshot)
                reserve_mib = self._config.get("gpu_fit_target_mib")
                if type(reserve_mib) is int and reserve_mib >= 0:
                    reserve_bytes = reserve_mib * 1024 * 1024
                    gpu_memory["reserve_target_bytes"] = reserve_bytes
                    gpu_memory["reserve_headroom_bytes"] = (
                        gpu_snapshot["free_bytes"] - reserve_bytes
                    )
                result["gpu_memory"] = gpu_memory
            return result

    def slot_action(
        self, id_slot: int, action: str, filename: str | None = None,
    ) -> dict[str, Any]:
        """Save, restore or erase a persistent KV cache slot on the local server."""
        if type(id_slot) is not int or not 0 <= id_slot <= 4095:
            raise LlamaCppRuntimeError("Slot-ID muss zwischen 0 und 4095 liegen.")
        if action not in SLOT_ACTIONS:
            raise LlamaCppRuntimeError("Ungültige Slot-Aktion.")
        safe_filename = (
            _validate_slot_filename(filename)
            if action in {"save", "restore"} else None
        )
        if action == "erase" and filename is not None:
            raise LlamaCppRuntimeError("Erase erwartet keinen Dateinamen.")
        with self._lock:
            process = self._process
            running = process is not None and process.poll() is None
            config = dict(self._config) if running else {}
        if not running:
            raise LlamaCppRuntimeError("Für Slot-Aktionen läuft keine llama.cpp-Instanz.")
        if config.get("slot_save_supported") is not True:
            raise LlamaCppRuntimeError(
                "Dieser llama-server stellt keine persistente Slot-Sicherung bereit."
            )
        port = config.get("port")
        if type(port) is not int:
            raise LlamaCppRuntimeError("Kein lokaler llama.cpp-Port verfügbar.")
        body = {"filename": safe_filename} if safe_filename is not None else {}
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/slots/{id_slot}?action={action}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5.0) as response:
                detail = response.read(65536).decode("utf-8", "replace")
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise LlamaCppRuntimeError(
                f"Slot-Aktion {action} ist fehlgeschlagen: {exc}"
            ) from exc
        try:
            payload = json.loads(detail)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise LlamaCppRuntimeError(
                "llama-server hat eine ungültige Slot-Antwort geliefert."
            ) from exc
        if not isinstance(payload, dict) or payload.get("id_slot") != id_slot:
            raise LlamaCppRuntimeError(
                "Die Slot-Antwort passt nicht zur angeforderten Slot-ID."
            )
        result: dict[str, Any] = {"id_slot": id_slot, "action": action}
        for key in ("filename", "n_saved", "n_written", "n_restored", "n_read", "n_erased"):
            value = payload.get(key)
            if type(value) in (int, str):
                result[key] = value
        timings = payload.get("timings")
        if isinstance(timings, dict):
            measured = {}
            for key, value in timings.items():
                if isinstance(key, str):
                    try:
                        measured[key] = float(value)
                    except (TypeError, ValueError, OverflowError):
                        continue
            if measured:
                result["timings_ms"] = measured
        return result

    def resource_usage(self, base_url: str | None = None) -> dict[str, Any] | None:
        """Return best-effort memory measurements for this runtime's server process."""
        runtime = self.status()
        pid = runtime.get("pid")
        port = runtime.get("port")
        if (runtime.get("running") is not True or type(pid) is not int
                or type(port) is not int):
            return None
        runtime_url = f"http://127.0.0.1:{port}/v1"
        if base_url is not None and str(base_url).rstrip("/") != runtime_url:
            return None

        usage: dict[str, Any] = {}
        scope_fingerprint = runtime.get("prompt_cache_scope_sha256")
        if isinstance(scope_fingerprint, str) and re.fullmatch(
            r"[0-9a-f]{64}", scope_fingerprint,
        ):
            usage["prompt_cache_scope_sha256"] = scope_fingerprint
        kv_cache = runtime.get("kv_cache")
        if isinstance(kv_cache, dict):
            for source, target in (
                ("buffer_bytes", "kv_cache_bytes"),
                ("reported_total_bytes", "kv_cache_logical_bytes"),
            ):
                value = kv_cache.get(source)
                if type(value) is int and value >= 0:
                    usage[target] = value
            logical_parts = kv_cache.get("kv_bytes")
            if isinstance(logical_parts, dict):
                for part in ("k", "v"):
                    value = logical_parts.get(part)
                    if type(value) is int and value >= 0:
                        usage[f"kv_cache_{part}_bytes"] = value
        try:
            import psutil

            rss = psutil.Process(pid).memory_info().rss
            if type(rss) is int and rss >= 0:
                usage["process_memory_bytes"] = rss
        except Exception:
            pass

        nvidia_smi = shutil.which("nvidia-smi")
        if nvidia_smi:
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                result = subprocess.run(
                    [nvidia_smi, "--query-compute-apps=pid,used_gpu_memory",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=1.0,
                    creationflags=creationflags, check=False,
                )
                if result.returncode == 0:
                    gpu_mib = 0
                    for line in result.stdout.splitlines():
                        fields = [field.strip() for field in line.split(",", 1)]
                        if len(fields) != 2:
                            continue
                        try:
                            process_id = int(fields[0])
                            memory_mib = int(float(fields[1]))
                        except (ValueError, OverflowError):
                            continue
                        if process_id == pid and memory_mib >= 0:
                            gpu_mib += memory_mib
                    if gpu_mib:
                        usage["process_vram_bytes"] = gpu_mib * 1024 * 1024
            except (OSError, subprocess.SubprocessError):
                pass
        if "process_vram_bytes" not in usage and os.name == "nt":
            powershell = shutil.which("powershell.exe") or shutil.which("powershell")
            if powershell:
                try:
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    script = (
                        "$ErrorActionPreference='SilentlyContinue'; "
                        "$rows=@((Get-Counter -Counter '\\GPU Process Memory(*)\\Dedicated Usage' "
                        "-MaxSamples 1).CounterSamples | "
                        f"Where-Object {{ $_.InstanceName -like 'pid_{pid}_*' }} | "
                        "ForEach-Object { [double]$_.CookedValue }); "
                        "if ($rows.Count -gt 0) { "
                        "[Console]::Out.WriteLine([long](($rows | Measure-Object -Sum).Sum)) }"
                    )
                    result = subprocess.run(
                        [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                        capture_output=True, text=True, timeout=3.0,
                        creationflags=creationflags, check=False,
                    )
                    if result.returncode == 0:
                        gpu_bytes = int(float(result.stdout.strip().splitlines()[-1]))
                        if gpu_bytes > 0:
                            usage["process_vram_bytes"] = gpu_bytes
                except (OSError, subprocess.SubprocessError, ValueError, IndexError,
                        OverflowError):
                    pass
        with self._lock:
            for key in _RESOURCE_PEAK_KEYS:
                value = usage.get(key)
                if type(value) is int and value >= 0:
                    self._resource_peaks[key] = max(
                        self._resource_peaks.get(key, 0), value,
                    )
            for key, value in self._resource_peaks.items():
                usage[f"peak_{key}"] = value
            return usage or None

    def stop(self) -> dict[str, Any]:
        with self._lock:
            process = self._process
            if process is None:
                self._close_log()
                return {
                    "stopped": False, "running": False,
                    "resource_peaks": dict(self._resource_peaks),
                }
            stopped = terminate_process_tree(process)
            self._process = None
            self._config = {}
            self._last_failure = None
            self._close_log()
            return {
                "stopped": stopped, "running": False,
                "resource_peaks": dict(self._resource_peaks),
            }


LLAMA_CPP_RUNTIME = LlamaCppRuntime()
LLAMA_CPP_RERANK_RUNTIME = LlamaCppRuntime()
