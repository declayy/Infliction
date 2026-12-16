"""Adapter for the optional GustavosCompanion Unity runtime.

Infliction remains the conversation/workspace host. When GC is running, avatar
commands are forwarded to GC's loopback-only bridge; otherwise callers can use
Infliction's embedded VRM renderer.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any


_DEFAULT_URL = "http://127.0.0.1:8378"
_CACHE_TTL = 0.75
_STATUS_TIMEOUT = 0.35
_COMMAND_TIMEOUT = 22.0
_status_cache: tuple[float, dict[str, Any] | None] = (0.0, None)


def _base_url() -> str:
    value = os.environ.get("INFLICTION_GC_BRIDGE_URL", _DEFAULT_URL).strip().rstrip("/")
    if not value.startswith("http://127.0.0.1:") and not value.startswith("http://localhost:"):
        return _DEFAULT_URL
    return value


def _request(path: str, payload: dict[str, Any] | None, timeout: float) -> dict[str, Any] | None:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{_base_url()}{path}", data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            parsed = json.loads(response.read(256_000).decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        return None


def status(*, refresh: bool = False) -> dict[str, Any] | None:
    """Return normalized GC capabilities, or None when no GC runtime responds."""
    global _status_cache
    now = time.monotonic()
    cached_at, cached = _status_cache
    if not refresh and now - cached_at < _CACHE_TTL:
        return cached
    raw = _request("/status", None, _STATUS_TIMEOUT)
    if raw is None:
        _status_cache = (now, None)
        return None
    caps = {
        "loaded": bool(raw.get("connected")),
        "viewerReady": bool(raw.get("connected")),
        "morphs": raw.get("supportedMorphs", []) if isinstance(raw.get("supportedMorphs"), list) else [],
        "materials": raw.get("supportedMaterials", []) if isinstance(raw.get("supportedMaterials"), list) else [],
        "outfits": raw.get("supportedOutfits", []) if isinstance(raw.get("supportedOutfits"), list) else [],
        "avatars": raw.get("availableAvatars", []) if isinstance(raw.get("availableAvatars"), list) else [],
        "commands": raw.get("commands", []) if isinstance(raw.get("commands"), list) else [],
    }
    normalized = {"runtime": "gustavoscompanion", "connected": bool(raw.get("connected")), "capabilities": caps}
    _status_cache = (now, normalized)
    return normalized


def command(name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Forward one command when GC is available; None means caller should fallback."""
    current = status()
    if not current or not current["connected"]:
        return None
    if name not in set(current["capabilities"].get("commands", [])):
        return {"ok": False, "runtime": "gustavoscompanion", "error": f"GC unterstützt den Befehl {name} nicht."}
    result = _request("/command", {"command": name, "arguments": arguments}, _COMMAND_TIMEOUT)
    if result is None:
        _status_cache = (0.0, None)
        return {"ok": False, "runtime": "gustavoscompanion", "error": "GC hat nicht rechtzeitig geantwortet."}
    return {**result, "runtime": "gustavoscompanion"}
