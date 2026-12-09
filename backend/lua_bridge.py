"""Echte Lua-Bruecke fuer den Infliction Lab Mode.

Die Bruecke startet fuer jeden Aufruf eine frische Lua-5.4-Runtime (ueber
``lupa``), entfernt alle unsicheren Standardbibliotheken und stellt nur die
explizit uebergebenen Speicher-/Assembler-Funktionen bereit.  Ein Debug-Hook
begrenzt die Ausfuehrung, damit ein versehentliches ``while true do end`` den
Backend-Thread nicht dauerhaft blockiert.

Das ist bewusst keine "Lua-aehnliche" Ausdruckssandbox: Funktionen, Schleifen,
Tabellen und lokale Variablen funktionieren.  Die Bruecke ist trotzdem kein
Sicherheits-Sandbox gegen den lokalen Bediener; sie verhindert nur den Zugriff
auf Dateisystem, Prozess-Start und das Debug-Interface von Lua.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

try:
    from lupa import LuaError, LuaRuntime
except Exception:  # pragma: no cover - nur ohne lupa
    LuaError = Exception  # type: ignore[assignment,misc]
    LuaRuntime = None  # type: ignore[assignment]


MAX_LUA_SOURCE = 64_000
MAX_LUA_LOGS = 500
MAX_SLEEP_MS = 1000
MAX_LUA_MEMORY = 64 * 1024 * 1024
BLOCKED_GLOBALS = (
    "os", "io", "package", "require", "dofile", "loadfile", "load",
    "loadstring", "debug", "collectgarbage", "newproxy",
    # Lupa registriert standardmaessig ein `python`-Global mit eval/builtins.
    # Wir setzen es zusaetzlich auf None, damit ein Lua-Chunk python.eval()
    # nicht erreichen kann, selbst wenn eine Lupa-Version die Option igriert.
    "python", "eval", "exec",
)
# Lua darf auf Python-Objekte (die explizit uebergebenen API-Callables) nur
# ganz normale Attribute lesen. Alles, was auf __globals__, __code__ oder
# aehnliche Python-Interna zugreifen koennte, wird blockiert.
BLOCKED_PY_ATTRIBUTES = (
    "__class__", "__base__", "__subclasses__", "__globals__", "__code__",
    "__closure__", "__builtins__", "__dict__", "__getattribute__",
    "__mro__", "__self__", "__func__", "__call__", "func_globals",
    "func_code", "im_func", "im_class",
)


class LuaBridgeError(RuntimeError):
    """Kontrollierte Ablehnung eines Lua-Aufrufs."""


def _deny_unsafe_python_attributes(obj: Any, name: Any, is_setting: bool) -> Any:
    """Lupa-Attributfilter: verhindert Python-Objekt-Traversal aus Lua.

    Der Filter wird vor jedem Attributzugriff auf Python-Werte aufgerufen.
    Dunder- und Introspectionsattribute werden abgelehnt; normale
    Funktionsaufrufe ueber die zugelassene API bleiben moeglich.
    """
    text = str(name)
    if text.startswith("__") or text in BLOCKED_PY_ATTRIBUTES:
        raise AttributeError(f"Attribut {text!r} ist in der Lua-Bruecke gesperrt.")
    return name


def _to_python(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "<max-depth>"
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value.hex(" ") if isinstance(value, bytes) else value
    if isinstance(value, (list, tuple)):
        return [_to_python(item, depth + 1) for item in value]
    # Lupa-Tabellen verhalten sich wie Mapping-Objekte.
    try:
        keys = list(value.keys())
    except Exception:
        return str(value)
    if not keys:
        return {}
    if all(isinstance(key, int) for key in keys):
        return [_to_python(value[key], depth + 1) for key in sorted(keys)]
    return {str(key): _to_python(value[key], depth + 1) for key in keys}


class LuaBridge:
    """Fuehrt ein Lua-Chunk mit einer explizit uebergebenen API aus."""

    def __init__(self, api: dict[str, Callable[..., Any]] | None = None) -> None:
        self._api = dict(api or {})

    def run(self, source: str, *, timeout_ms: int = 2000,
            api: dict[str, Callable[..., Any]] | None = None) -> dict[str, Any]:
        if LuaRuntime is None:
            raise LuaBridgeError("lupa ist nicht installiert; Lua-Bruecke nicht verfuegbar.")
        if not isinstance(source, str) or not source.strip():
            raise LuaBridgeError("Lua-Quelle ist leer.")
        if len(source) > MAX_LUA_SOURCE:
            raise LuaBridgeError(f"Lua-Quelle darf maximal {MAX_LUA_SOURCE} Zeichen haben.")
        timeout_ms = max(50, min(int(timeout_ms), 10_000))
        merged = {**self._api, **(api or {})}
        logs: list[str] = []

        def log(*values: Any) -> None:
            if len(logs) >= MAX_LUA_LOGS:
                return
            logs.append(" ".join(str(_to_python(value)) for value in values)[:4000])

        # register_eval=False entfernt `python.eval`; register_builtins=False
        # entfernt `python.builtins`. Der Attributfilter verhindert zusaetzlich
        # den Zugriff auf Python-Interna ueber die uebergebenen Callables.
        try:
            runtime = LuaRuntime(
                unpack_returned_tuples=True,
                register_eval=False,
                register_builtins=False,
                attribute_filter=_deny_unsafe_python_attributes,
                max_memory=MAX_LUA_MEMORY,
            )
        except TypeError:  # pragma: no cover - sehr alte Lupa-Versionen
            runtime = LuaRuntime(
                unpack_returned_tuples=True,
                register_eval=False,
                attribute_filter=_deny_unsafe_python_attributes,
            )
        globals_ = runtime.globals()

        # Der Hook wird installiert, bevor `debug` entfernt wird.  Die Closure
        # lebt in der Lua-Registry weiter und ist fuer den Chunk nicht erreichbar.
        steps = max(100, min(20_000, timeout_ms))
        runtime.execute(
            "local _budget = 0\n"
            f"local _max = {steps}\n"
            "debug.sethook(function()\n"
            "  _budget = _budget + 1\n"
            "  if _budget > _max then error('lua instruction budget exceeded', 0) end\n"
            "end, '', 1000)\n"
        )
        for name in BLOCKED_GLOBALS:
            globals_[name] = None

        globals_["print"] = log
        globals_["log"] = log
        globals_["now"] = lambda: time.time()
        globals_["sleep"] = lambda ms=0: time.sleep(max(0, min(int(ms), MAX_SLEEP_MS)) / 1000.0)
        globals_["json_encode"] = lambda value: json.dumps(_to_python(value), ensure_ascii=False)
        for name, function in merged.items():
            globals_[name] = function

        started = time.perf_counter()
        try:
            result = runtime.execute(source)
        except LuaError as exc:
            raise LuaBridgeError(f"Lua-Fehler: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - Python-Callbacks melden Fehler als LuaError
            raise LuaBridgeError(f"Lua-Ausfuehrung fehlgeschlagen: {exc}") from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return {
            "result": _to_python(result),
            "logs": logs,
            "sandbox": "lua-5.4-bridge",
            "elapsed_ms": elapsed_ms,
            "budget_steps": steps,
        }
