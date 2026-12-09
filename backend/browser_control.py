"""Browsersteuerung ueber das Chrome DevTools Protocol (CDP).

Zweck: belastbare Foren- und Webanalyse direkt aus dem Agenten heraus. Es gibt
keine freie JavaScript-Ausfuehrung: alle Aktionen nutzen feste, gepruefte
CDP-Methoden bzw. JS-Ausdrcke. Token und Cookie-Werte werden nicht ausgelesen,
entschluesselt oder an die App/SSE uebertragen: Wenn der Browser das Original-
profil fuer Remote-Debugging sperrt, werden nur die Anmeldedateien als Dateien
in das lokale Infliction-Arbeitsprofil kopiert. Navigiert wird nur zu http(s)
und about:blank.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from process_lifecycle import terminate_process_tree
from urllib.parse import quote, quote_plus, urlparse

import httpx

try:
    DEFAULT_PORT = int(os.environ.get("INFLICTION_CDP_PORT", "9333"))
except (TypeError, ValueError):
    DEFAULT_PORT = 9333
#: Ein bereits laufender, angemeldeter Browser wird bevorzugt uebernommen.
#: Ohne env-Variable zuerst der uebliche Debug-Port 9222, dann der alte
#: Infliction-Port 9333 - so wird nicht versehentlich ein alter Headless-Tab
#: statt des echten Browserprofils uebernommen.
_env_port = 0
try:
    _env_port = int(os.environ.get("INFLICTION_CDP_PORT", "0") or 0)
except (TypeError, ValueError):
    pass
CDP_PORTS = tuple(dict.fromkeys(p for p in (
    _env_port, 9222, 9333, DEFAULT_PORT,
) if p))
MAX_TEXT = 30_000
MAX_ITEMS = 200
_LOCK = threading.RLock()
_BROWSER: BrowserControl | None = None

#: Dateien, die fuer bestehende Anmeldungen aus dem echten Profil gebraucht
#: werden. Es werden keine Cookies ausgelesen oder uebertragen - die Dateien
#: bleiben lokal und werden nur dem gestarteten Browser uebergeben.
_PROFILE_COPY_FILES = (
    "Local State",
    "Default/Preferences",
    "Default/Secure Preferences",
    "Default/Network/Cookies",
    "Default/Network/Cookies-journal",
    "Default/Login Data",
    "Default/Web Data",
    "Default/Favicons",
)


def _profile_candidates() -> list[Path]:
    """Echte Browserprofile in der bevorzugten Reihenfolge."""
    explicit = os.environ.get("INFLICTION_BROWSER_PROFILE", "").strip()
    result: list[Path] = []
    if explicit:
        result.append(Path(explicit).expanduser())
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        roots = [Path(local)] if local else []
    elif os.name == "posix" and sys.platform == "darwin":
        roots = [Path.home() / "Library" / "Application Support"]
    else:
        roots = [Path.home() / ".config"]
    for base in roots:
        result += [
            base / "Google" / "Chrome" / "User Data",
            base / "Microsoft" / "Edge" / "User Data",
        ]
    return result


def _persistent_profile() -> Path:
    configured = os.environ.get("INFLICTION_BROWSER_WORK_PROFILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path.home() / ".config"
    return base / "Infliction" / "browser-profile"


class BrowserError(Exception):
    """Steuerbarer Fehler der Browser-Brücke."""


_BLOCKED_BROWSER_HOSTS = {
    "sandh-zvg.com",
}
_BLOCKED_BROWSER_HOST_SUFFIXES = (
    ".sandh-zvg.com",
)
_TYPOSQUAT_BROWSER_HOSTS = {
    "unknowncheats.com": "unknowncheats.me",
    "www.unknowncheats.com": "www.unknowncheats.me",
}


def _safe_url(url: str) -> str:
    value = str(url or "").strip()
    if not value:
        raise BrowserError("Keine URL angegeben.")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"}:
        raise BrowserError("Nur http(s)-URLs sind erlaubt.")
    if not parsed.netloc:
        raise BrowserError("URL ohne Host.")
    host = (parsed.hostname or "").casefold().rstrip(".")
    if host in _BLOCKED_BROWSER_HOSTS or any(host.endswith(s) for s in _BLOCKED_BROWSER_HOST_SUFFIXES):
        raise BrowserError(
            f"Blockierte/unsichere Domain: {host}. Navigation abgebrochen."
        )
    if host in _TYPOSQUAT_BROWSER_HOSTS:
        target = _TYPOSQUAT_BROWSER_HOSTS[host]
        raise BrowserError(
            f"Verdächtige/ falsche Domain: {host}. Meintest du {target}? Navigation abgebrochen."
        )
    return value[:4000]


def _safe_selector(selector: str) -> str:
    value = str(selector or "").strip()
    if not value or len(value) > 300:
        raise BrowserError("CSS-Selektor fehlt oder ist zu lang.")
    return value


def _limit(value: Any, default: int, maximum: int = MAX_ITEMS) -> int:
    try:
        return max(1, min(maximum, int(value or default)))
    except (TypeError, ValueError):
        return default


class BrowserControl:
    """CDP-Verbindung zum angemeldeten Browser des Nutzers.

    Bevorzugt wird ein bereits laufender Browser mit aktivem Debug-Port. Gibt es
    keinen, wird Chrome/Edge sichtbar mit dem echten Profil gestartet. Blockiert
    die Browser-Version das Debuggen mit dem Originalprofil, wird once eine
    lokale Kopie der Anmeldedateien in einem dauerhaften Arbeitsprofil genutzt.
    """

    def __init__(self, ws_root: str | None = None) -> None:
        self.port = DEFAULT_PORT
        self.base = f"http://127.0.0.1:{self.port}"
        self.ws_root = Path(ws_root) if ws_root else None
        self.process: subprocess.Popen | None = None
        self.socket: Any = None
        self.socket_target: str | None = None
        self.active_target_id: str | None = None
        self.request_id = 0
        self.console: list[str] = []
        self.network: list[str] = []
        self.external = False
        self.mode = "isolated"
        self.profile: Path | None = None
        self.browser_info = ""

    # ---------------------------------------------------------------- http/cdp
    def _http(self, path: str, method: str = "GET", timeout: float = 4.0) -> Any:
        with httpx.Client(timeout=timeout) as client:
            return client.request(method, self.base + path)

    @staticmethod
    def _probe_port(port: int) -> str | None:
        """Liefert die CDP-Basis, 'occupied' oder None."""
        base = f"http://127.0.0.1:{port}"
        try:
            response = httpx.get(base + "/json/version", timeout=0.8)
            if response.status_code != 200:
                return "occupied"
            info = response.json()
            if str(info.get("Browser") or ""):
                return base
            return "occupied"
        except Exception:
            return None

    def _attach_existing(self) -> bool:
        for port in CDP_PORTS:
            found = self._probe_port(port)
            if found and found != "occupied":
                self.port = port
                self.base = found
                self.external = True
                self.mode = "attached"
                try:
                    info = httpx.get(found + "/json/version", timeout=1.0).json()
                    self.browser_info = str(info.get("Browser") or "")
                except Exception:
                    self.browser_info = ""
                return True
        return False

    def _find_browser(self) -> str | None:
        candidates: list[Path] = []
        for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            root = os.environ.get(key, "")
            if not root:
                continue
            base = Path(root)
            candidates += [
                base / "Google" / "Chrome" / "Application" / "chrome.exe",
                base / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
        if os.name != "nt":
            candidates += [
                Path("/usr/bin/google-chrome"), Path("/usr/bin/chromium"),
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            ]
        for path in candidates:
            if path.is_file():
                return str(path)
        return None

    @staticmethod
    def _real_profile() -> Path | None:
        for candidate in _profile_candidates():
            if candidate.is_dir() and (candidate / "Default").is_dir():
                return candidate
        return None

    @staticmethod
    def _clone_profile(source: Path, destination: Path) -> Path:
        """Nur Anmeldedateien lokal kopieren - nie auslesen oder senden."""
        destination.mkdir(parents=True, exist_ok=True)
        for relative in _PROFILE_COPY_FILES:
            origin = source / relative
            if not origin.is_file():
                continue
            target = destination / relative
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(origin, target)
            except OSError:
                continue
        return destination

    def launch(self) -> None:
        if self.external or (self.process is not None and self.process.poll() is None):
            return
        executable = self._find_browser()
        if not executable:
            raise BrowserError("Chrome oder Edge wurde nicht gefunden.")
        chosen_port = next(
            (port for port in CDP_PORTS if self._probe_port(port) is None),
            DEFAULT_PORT,
        )
        real = self._real_profile()
        attempts: list[tuple[Path, str]] = []
        if real and os.environ.get("INFLICTION_BROWSER_USE_REAL_PROFILE", "1") != "0":
            attempts.append((real, "real"))
        working = _persistent_profile()
        if real and real.resolve() != working.resolve():
            try:
                attempts.append((self._clone_profile(real, working), "copy"))
            except OSError:
                pass
        if not attempts:
            working.mkdir(parents=True, exist_ok=True)
            attempts.append((working, "isolated"))

        for profile, mode in attempts:
            self.port = chosen_port
            self.base = f"http://127.0.0.1:{self.port}"
            args = [
                executable,
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1365,900",
                "about:blank",
            ]
            try:
                self.process = subprocess.Popen(
                    args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise BrowserError(f"Browser konnte nicht gestartet werden: {exc}") from exc
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if self.process.poll() is not None or self._probe_port(self.port) == self.base:
                    break
                time.sleep(0.25)
            if self._probe_port(self.port) == self.base:
                self.profile = profile
                self.mode = mode
                self.external = False
                return
            try:
                self.process.terminate()
            except Exception:
                pass
            self.process = None
        raise BrowserError(
            "Kein CDP-Browser erreichbar. Starte deinen angemeldeten Browser mit "
            "--remote-debugging-port=9222, oder erlaube Infliction, ein lokales "
            "Profil zu verwenden."
        )

    def targets(self) -> list[dict[str, Any]]:
        if not self.external:
            self._attach_existing()
        try:
            rows = self._http("/json/list").json()
            if isinstance(rows, list) and rows:
                return rows
        except Exception:
            pass
        self.launch()
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                rows = self._http("/json/list", timeout=1.5).json()
                if isinstance(rows, list) and rows:
                    return rows
            except Exception:
                continue
        raise BrowserError("CDP-Endpunkt ist nicht erreichbar.")

    def target(self, selector: str | None = None) -> dict[str, Any]:
        rows = [row for row in self.targets() if row.get("type") == "page"]
        if not rows:
            raise BrowserError("Kein Browser-Tab vorhanden.")
        if selector:
            for row in rows:
                if selector in (row.get("id"), row.get("title"), row.get("url")):
                    self.active_target_id = str(row.get("id") or "") or None
                    return row
            raise BrowserError(f"Tab {selector[:80]!r} nicht gefunden.")
        if self.active_target_id:
            for row in rows:
                if row.get("id") == self.active_target_id:
                    return row
            self.active_target_id = None
        first = rows[0]
        self.active_target_id = str(first.get("id") or "") or None
        return first

    def connect(self, target: dict[str, Any] | None = None) -> None:
        row = target or self.target()
        url = str(row.get("webSocketDebuggerUrl") or "")
        if not url.startswith("ws://") and not url.startswith("wss://"):
            raise BrowserError("Ungueltige CDP-WebSocket-Adresse.")
        if self.socket is not None and self.socket_target != row.get("id"):
            try:
                self.socket.close()
            except Exception:
                pass
            self.socket = None
        if self.socket is None:
            from websockets.sync.client import connect as ws_connect

            self.socket = ws_connect(
                url, max_size=24_000_000, open_timeout=10, close_timeout=2,
            )
            self.socket_target = str(row.get("id") or "")
            self.send("Runtime.enable")
            self.send("Network.enable")

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.socket is None:
            self.connect()
        self.request_id += 1
        ident = self.request_id
        self.socket.send(json.dumps({
            "id": ident, "method": method, "params": params or {},
        }))
        while True:
            raw = self.socket.recv(timeout=45)
            message = json.loads(raw)
            event = str(message.get("method") or "")
            if event == "Runtime.consoleAPICalled":
                parts = []
                for arg in (message.get("params", {}).get("args") or []):
                    value = arg.get("value")
                    if value is None:
                        value = arg.get("description")
                    if value is not None:
                        parts.append(str(value)[:500])
                self.console.append(" / ".join(parts)[:1000])
                self.console = self.console[-MAX_ITEMS:]
            elif event == "Runtime.exceptionThrown":
                text = message.get("params", {}).get("exceptionDetails", {}).get("text", "")
                self.console.append("EXCEPTION: " + str(text)[:800])
                self.console = self.console[-MAX_ITEMS:]
            elif event == "Network.requestWillBeSent":
                request = message.get("params", {}).get("request") or {}
                self.network.append(
                    str(request.get("method") or "GET") + " "
                    + str(request.get("url") or "")[:600]
                )
                self.network = self.network[-MAX_ITEMS:]
            if message.get("id") != ident:
                continue
            if message.get("error"):
                raise BrowserError(str(message["error"]))
            return message.get("result") or {}

    def js(self, expression: str) -> Any:
        result = self.send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
            "userGesture": True,
        })
        details = result.get("exceptionDetails")
        if details:
            raise BrowserError(
                str((details.get("exception") or {}).get("description")
                    or details.get("text") or "JavaScript-Fehler")[:500]
            )
        return (result.get("result") or {}).get("value")

    @staticmethod
    def _native_set(css: str, text: str) -> str:
        """Fester Ausdruck fuer React/Vue-kompatible Feldaenderungen."""
        return (
            "(() => { const el = document.querySelector(" + json.dumps(css) + "); "
            "if (!el) return false; const proto = "
            "el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : "
            "el.tagName === 'SELECT' ? HTMLSelectElement.prototype : "
            "HTMLInputElement.prototype; "
            "const setter = Object.getOwnPropertyDescriptor(proto, 'value'); "
            "if (setter && setter.set) setter.set.call(el, " + json.dumps(text) + "); "
            "else el.value = " + json.dumps(text) + "; "
            "el.dispatchEvent(new Event('input',{bubbles:true})); "
            "el.dispatchEvent(new Event('change',{bubbles:true})); return true; })()"
        )

    def _page_summary(self, limit: int | None) -> str:
        cap = _limit(limit, 60, MAX_ITEMS)
        title = str(self.js("document.title") or "")
        href = str(self.js("location.href") or "")
        text = str(self.js("document.body?.innerText || ''") or "")
        links = self.js(
            "Array.from(document.querySelectorAll('a[href]'))"
            ".map(a => ({text:(a.innerText||a.title||'').trim().slice(0,140),"
            "href:a.href})).filter(x => /^https?:/i.test(x.href))"
        ) or []
        lines = [f"TITEL: {title}", f"URL: {href}", "", text[:6000], "", "LINKS:"]
        lines += [
            f"{index}: {str(item.get('text') or '')} | {str(item.get('href') or '')}"
            for index, item in enumerate(links[:cap], 1)
        ]
        return "\n".join(lines)

    def close(self) -> None:
        if self.socket is not None:
            try:
                self.socket.close()
            except Exception:
                pass
            self.socket = None
        self.socket_target = None
        # Ein bereits laufender Nutzer-Browser gehoert nicht uns und darf nie
        # beendet werden.
        if self.process is not None and not self.external:
            terminate_process_tree(self.process)
            self.process = None

    # ---------------------------------------------------------------- actions
    def act(
        self,
        action: str,
        *,
        url: str | None = None,
        selector: str | None = None,
        value: str | None = None,
        seconds: float | None = None,
        limit: int | None = None,
    ) -> str:
        action = str(action or "").strip().casefold()

        if action == "list_tabs":
            rows = self.targets()
            lines = [
                f"{row.get('id', '')} | {row.get('title', '')} | {row.get('url', '')}"
                for row in rows if row.get("type") == "page"
            ]
            return "\n".join(lines[:MAX_ITEMS]) or "Keine Tabs geoeffnet."

        if action == "new_tab":
            target = _safe_url(url or "")
            response = self._http("/json/new?" + quote(target, safe=""), "PUT")
            row = response.json()
            self.socket = None
            self.active_target_id = str(row.get("id") or "") or None
            return f"Neuer Tab: {row.get('id', '')} - {row.get('url', target)}"

        if action == "navigate":
            target = _safe_url(url or "")
            row = self.target(selector)
            self.connect(row)
            self.send("Page.navigate", {"url": target})
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                state = self.js("document.readyState")
                if state == "complete":
                    break
                time.sleep(0.25)
            return f"Navigiert: {self.js('location.href')}"

        if action == "activate_tab":
            tab_id = _safe_selector(selector or "")
            self._http("/json/activate/" + quote(tab_id, safe=""))
            self.socket = None
            self.active_target_id = tab_id
            return f"Tab aktiviert: {tab_id}"

        if action == "close_tab":
            tab_id = _safe_selector(selector or "")
            self._http("/json/close/" + quote(tab_id, safe=""))
            self.socket = None
            if self.active_target_id == tab_id:
                self.active_target_id = None
            return f"Tab geschlossen: {tab_id}"

        if action == "snapshot":
            self.connect()
            result = self.send("Accessibility.getFullAXTree")
            lines: list[str] = []
            state_names = {
                "busy", "checked", "disabled", "expanded", "focusable",
                "focused", "invalid", "pressed", "required", "selected",
            }
            for node in (result.get("nodes") or [])[:4000]:
                if node.get("ignored"):
                    continue
                role = str((node.get("role") or {}).get("value") or "").strip()
                name = str((node.get("name") or {}).get("value") or "").strip()
                if not role and not name:
                    continue
                text = f"{role}: {name}".strip(": ")
                states = []
                for prop in node.get("properties") or []:
                    if not isinstance(prop, dict):
                        continue
                    state = str(prop.get("name") or "").strip().casefold()
                    if state not in state_names:
                        continue
                    raw = prop.get("value")
                    value = raw.get("value") if isinstance(raw, dict) else None
                    if isinstance(value, bool):
                        states.append(f"{state}={str(value).lower()}")
                    elif value is not None:
                        rendered = str(value).strip().replace("\n", " ")[:64]
                        states.append(f"{state}={rendered}")
                    else:
                        states.append(state)
                if states:
                    text += " [" + ", ".join(states[:10]) + "]"
                if text and (not lines or lines[-1] != text):
                    lines.append(text[:300])
                if len(lines) >= _limit(limit, 250, 600):
                    break
            if lines:
                return "\n".join(lines)
            return str(self.js("document.body?.innerText || ''") or "")[:MAX_TEXT]

        if action == "extract_text":
            self.connect()
            text = str(self.js("document.body?.innerText || ''") or "")
            cap = _limit(limit, 20_000, MAX_TEXT)
            return text[:cap] + (f"\n...[gekuerzt bei {cap}]" if len(text) > cap else "")

        if action == "get_links":
            self.connect()
            expression = (
                "Array.from(document.querySelectorAll('a[href]'))"
                ".map(a => ({text:(a.innerText||a.title||'').trim().slice(0,180),"
                "href:a.href})).filter(x => /^https?:/i.test(x.href))"
            )
            links = self.js(expression) or []
            cap = _limit(limit, 120, MAX_ITEMS)
            lines = [f"{item.get('text', '')} | {item.get('href', '')}" for item in links[:cap]]
            return "\n".join(lines) or "Keine Links gefunden."

        if action == "get_title":
            self.connect()
            return f"{self.js('document.title')} | {self.js('location.href')}"

        if action == "click":
            self.connect()
            css = _safe_selector(selector)
            scrollable = self.js(
                "(() => { const el = document.querySelector(" + json.dumps(css) + "); "
                "if (!el) return false; const style = getComputedStyle(el); "
                "if (style.display === 'none' || style.visibility === 'hidden' || "
                "Number(style.opacity) === 0 || el.disabled || "
                "el.getAttribute('aria-disabled') === 'true') return false; "
                "el.scrollIntoView({block:'center',inline:'center',behavior:'instant'}); "
                "return true; })()"
            )
            if not scrollable:
                raise BrowserError("Klickziel ist nicht sichtbar oder nicht bedienbar.")
            point = self.js(
                "(() => { const el = document.querySelector(" + json.dumps(css) + "); "
                "if (!el) return null; const rect = el.getBoundingClientRect(); "
                "const style = getComputedStyle(el); "
                "if (!rect.width || !rect.height || style.display === 'none' || "
                "style.visibility === 'hidden' || Number(style.opacity) === 0 || "
                "el.disabled || el.getAttribute('aria-disabled') === 'true') return null; "
                "const left = Math.max(0, rect.left), top = Math.max(0, rect.top); "
                "const right = Math.min(window.innerWidth, rect.right); "
                "const bottom = Math.min(window.innerHeight, rect.bottom); "
                "if (right <= left || bottom <= top) return null; "
                "const x = (left + right) / 2, y = (top + bottom) / 2; "
                "const hit = document.elementFromPoint(x, y); "
                "if (hit && hit !== el && !el.contains(hit)) return {error:'blocked'}; "
                "return {x, y}; })()"
            )
            if isinstance(point, dict) and point.get("error") == "blocked":
                raise BrowserError("Klickziel ist an der Position verdeckt.")
            if not isinstance(point, dict) or "x" not in point or "y" not in point:
                raise BrowserError("Klickziel ist nicht sichtbar oder nicht bedienbar.")
            try:
                x, y = float(point["x"]), float(point["y"])
            except (TypeError, ValueError):
                raise BrowserError("Klickziel lieferte ungültige Mauskoordinaten.") from None
            if not math.isfinite(x) or not math.isfinite(y):
                raise BrowserError("Klickziel lieferte ungültige Mauskoordinaten.")
            self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            self.send("Input.dispatchMouseEvent", {
                "type": "mousePressed", "x": x, "y": y,
                "button": "left", "clickCount": 1,
            })
            self.send("Input.dispatchMouseEvent", {
                "type": "mouseReleased", "x": x, "y": y,
                "button": "left", "clickCount": 1,
            })
            return f"Mausklick ausgeführt: {css}"

        if action == "forms":
            self.connect()
            expression = (
                "(() => { const selectorFor = (el) => { const parts = []; "
                "for (let node = el; node && node.nodeType === 1; node = node.parentElement) { "
                "let part = node.tagName.toLowerCase(); "
                "if (node.id) { parts.unshift(part + '#' + CSS.escape(node.id)); break; } "
                "if (node.name) part += '[name=' + JSON.stringify(node.name) + ']'; "
                "const siblings = node.parentElement ? Array.from(node.parentElement.children)"
                ".filter(sibling => sibling.tagName === node.tagName) : []; "
                "if (siblings.length > 1) part += ':nth-of-type(' + "
                "(siblings.indexOf(node) + 1) + ')'; parts.unshift(part); } "
                "return parts.join(' > '); }; "
                "return Array.from(document.querySelectorAll('input,textarea,select,button'))"
                ".map(el => { const tag = el.tagName.toLowerCase(); "
                "const css = selectorFor(el); "
                "return {css, tag, type:el.type||'', name:el.name||'', "
                "placeholder:el.placeholder||'', label:(el.labels&&el.labels[0]"
                "?el.labels[0].innerText:'')||'', "
                "aria:el.getAttribute('aria-label')||'', "
                "text:(el.innerText||'').trim().slice(0,80)}); })()"
            )
            rows = self.js(expression) or []
            cap = _limit(limit, 80, MAX_ITEMS)
            lines = [
                "{css} | {tag} | typ={type} | name={name} | label={label} | "
                "aria={aria} | placeholder={placeholder} | text={text}".format(**row)
                for row in rows[:cap]
            ]
            return "\n".join(lines) or "Keine Formularelemente gefunden."

        if action == "fill":
            self.connect()
            css = _safe_selector(selector)
            text = str(value or "")[:4000]
            # React/Vue tracken den Wert ueber einen eigenen Setter; der native
            # Prototype-Setter plus input/change funktioniert in beiden.
            if not self.js(self._native_set(css, text)):
                raise BrowserError("Element fuer fill nicht gefunden.")
            return f"Gefuellt: {css}"

        if action == "type_text":
            self.connect()
            css = _safe_selector(selector)
            text = str(value or "")[:4000]
            if not text:
                raise BrowserError("Für type_text wird nichtleerer Text benötigt.")
            focused = self.js(
                "(() => { const target = document.querySelector(" + json.dumps(css) + "); "
                "const active = document.activeElement; "
                "if (!target || !active || !(target === active || target.contains(active))) return false; "
                "if (!(active.matches('input,textarea') || active.isContentEditable)) return false; "
                "if (active.disabled || active.readOnly || active.matches(':disabled') || "
                "active.getAttribute('aria-disabled') === 'true') return false; return true; })()"
            )
            if not focused:
                raise BrowserError("Das angegebene Texteingabefeld ist nicht fokussiert oder nicht editierbar.")
            self.send("Input.insertText", {"text": text})
            return f"Text eingegeben: {css} ({len(text)} Zeichen)"

        if action == "press":
            self.connect()
            key = str(value or "Enter").strip().casefold()
            keys = {
                "enter": ("Enter", 13, "Enter"),
                "return": ("Enter", 13, "Enter"),
                "tab": ("Tab", 9, "Tab"),
                "escape": ("Escape", 27, "Escape"),
                "esc": ("Escape", 27, "Escape"),
            }
            if key not in keys:
                raise BrowserError(
                    "Nur enter, tab und escape sind als press erlaubt."
                )
            code, windows_vk, text = keys[key]
            self.send("Input.dispatchKeyEvent", {
                "type": "keyDown", "key": text, "code": code,
                "windowsVirtualKeyCode": windows_vk, "nativeVirtualKeyCode": windows_vk,
            })
            self.send("Input.dispatchKeyEvent", {
                "type": "keyUp", "key": text, "code": code,
                "windowsVirtualKeyCode": windows_vk, "nativeVirtualKeyCode": windows_vk,
            })
            return f"Taste gedrueckt: {code}"

        if action == "wait_for":
            self.connect()
            css = _safe_selector(selector)
            duration = max(0.1, min(15.0, float(seconds or 5.0)))
            deadline = time.monotonic() + duration
            while time.monotonic() < deadline:
                if self.js(
                    "!!document.querySelector(" + json.dumps(css) + ")"
                ):
                    return f"Element gefunden: {css}"
                time.sleep(0.25)
            raise BrowserError(
                f"Element {css[:80]!r} wurde in {duration:.1f} s nicht gefunden."
            )

        if action == "scroll":
            self.connect()
            target = str(value or "bottom").strip().casefold()
            if target == "bottom":
                self.js("window.scrollTo(0, document.body.scrollHeight)")
            elif target == "top":
                self.js("window.scrollTo(0, 0)")
            else:
                pixels = _limit(target, 600, 20_000)
                self.js(f"window.scrollBy(0, {pixels})")
            return f"Gescrollt: {target}"

        if action in {"back", "forward"}:
            self.connect()
            history = self.send("Page.getNavigationHistory")
            entries = history.get("entries") or []
            current = int(history.get("currentIndex") or 0)
            index = current - 1 if action == "back" else current + 1
            if index < 0 or index >= len(entries):
                raise BrowserError("Kein passender Navigationseintrag.")
            self.send("Page.navigateToHistoryEntry", {"entryId": entries[index].get("id")})
            return f"Navigation: {entries[index].get('url', '')}"

        if action == "wait":
            duration = max(0.1, min(15.0, float(seconds or 1.0)))
            time.sleep(duration)
            return f"{duration:.1f} s gewartet."

        if action == "console":
            cap = _limit(limit, 50, MAX_ITEMS)
            return "\n".join(self.console[-cap:]) or "Keine Konsolenereignisse."

        if action == "network":
            cap = _limit(limit, 50, MAX_ITEMS)
            return "\n".join(self.network[-cap:]) or "Keine Netzwerkereignisse."

        if action == "screenshot":
            self.connect()
            result = self.send("Page.captureScreenshot", {"format": "png"})
            raw = result.get("data") or ""
            if not raw:
                raise BrowserError("Screenshot leer.")
            import base64
            import binascii

            try:
                data = base64.b64decode(raw, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise BrowserError("Screenshot-Daten enthalten ungültiges Base64.") from exc
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise BrowserError("Screenshot-Daten sind kein PNG.")
            folder = None
            if self.ws_root is not None:
                folder = self.ws_root / ".infliction" / "browser"
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"shot-{time.time_ns()}.png"
                path.write_bytes(data)
                return f"Screenshot gespeichert: {path} ({len(data)} Bytes)"
            return f"Screenshot aufgenommen ({len(data)} Bytes)"

        if action == "profile":
            if not self.external:
                self._attach_existing()
            lines = [f"modus={self.mode}", f"cdp={self.base}"]
            if self.external:
                lines.append(f"browser={self.browser_info or 'verbundener Browser'}")
                lines.append(
                    "hinweis=Verbunden mit dem bereits geoeffneten, angemeldeten Browser."
                )
            else:
                lines.append(f"browser={self._find_browser() or 'unbekannt'}")
                lines.append(f"profil={self.profile or _persistent_profile()}")
                if self.mode == "copy":
                    lines.append(
                        "hinweis=Lokale Kopie der Anmeldedateien des echten Profils; "
                        "keine Cookies ausgelesen. Neue Logins im Original erscheinen "
                        "erst nach dem naechsten Start."
                    )
            return "\n".join(lines)

        if action == "search":
            query = str(value or "").strip()[:1000]
            if not query:
                raise BrowserError("Suchbegriff fehlt.")
            search_field = str(selector or "").strip()
            if search_field:
                css = _safe_selector(search_field)
                self.connect()
                if not self.js(self._native_set(css, query)):
                    raise BrowserError("Suchfeld nicht gefunden.")
                enter = {
                    "type": "keyDown", "key": "Enter", "code": "Enter",
                    "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
                }
                self.send("Input.dispatchKeyEvent", enter)
                self.send("Input.dispatchKeyEvent", {**enter, "type": "keyUp"})
                time.sleep(1.2)
                return f"Forumssuche nach {query}\n" + self._page_summary(limit)
            base = _safe_url(url or "https://html.duckduckgo.com/html/")
            target = (
                base + quote_plus(query)
                if base.endswith("=")
                else base + ("&" if "?" in base else "?") + "q=" + quote_plus(query)
            )
            navigation = self.act("navigate", url=target)
            return f"Suche nach {query}\n{navigation}\n" + self._page_summary(limit)

        if action == "read_posts":
            self.connect()
            css = str(selector or "").strip() or (
                "article, .post, .postbody, .message, .msg, .comment, "
                "[class*=post], [class*=message]"
            )
            if len(css) > 500:
                raise BrowserError("CSS-Selektor zu lang.")
            expression = (
                "(() => { const nodes = Array.from(document.querySelectorAll("
                + json.dumps(css) + ")); " + r"""
  const out = []; const seen = new Set();
  for (const n of nodes) {
    const t = (n.innerText || '').trim();
    if (t.length < 20) continue;
    const key = t.slice(0, 120);
    if (seen.has(key)) continue;
    let covered = false; let p = n.parentElement;
    while (p && p !== document.body) {
      if (seen.has((p.innerText || '').trim().slice(0, 120))) { covered = true; break; }
      p = p.parentElement;
    }
    if (covered) continue;
    seen.add(key); out.push(t.slice(0, 4000));
  }
  return {title: document.title || '', url: location.href || '', posts: out};
})()
"""
            )
            data = self.js(expression) or {}
            posts = data.get("posts") or []
            cap = _limit(limit, 40, MAX_ITEMS)
            heading = [
                f"TITEL: {data.get('title') or ''}",
                f"URL: {data.get('url') or ''}",
                f"POSTS: {len(posts)}",
            ]
            if not posts:
                return "\n".join(heading)
            for index, post in enumerate(posts[:cap], 1):
                heading += ["", f"--- POST {index} ---", str(post)[:4000]]
            if len(posts) > cap:
                heading.append(f"...[gekuerzt bei {cap} Posts]")
            return "\n".join(heading)

        if action == "next_page":
            self.connect()
            data = self.js(r"""
(() => {
  const links = Array.from(document.querySelectorAll('a[href]'));
  const m = location.href.match(/[?&](?:page|p|seite|start)=(\d+)/i);
  const current = m ? parseInt(m[1], 10) : 1;
  let best = null; let bestScore = -1;
  for (const a of links) {
    if (!/^https?:/i.test(a.href)) continue;
    const text = (a.innerText || a.title || a.getAttribute('aria-label') || '').trim();
    let score = -1;
    if (a.rel && /(^|\s)next(\s|$)/i.test(a.rel)) score = 100;
    else if (/^(weiter|next|nächste|nächste seite|naechste|›|»|>)$/i.test(text)) score = 90;
    else {
      const n = text.match(/^\d+$/);
      if (n) { const num = parseInt(n[0], 10);
        if (num === current + 1) score = 80;
        else if (num > current) score = 40 + Math.min(20, num - current); }
      const hm = a.href.match(/[?&](?:page|p|seite|start)=(\d+)/i);
      if (hm) { const num = parseInt(hm[1], 10);
        if (num === current + 1) score = Math.max(score, 70);
        else if (num > current) score = Math.max(score, 30); }
    }
    if (score > bestScore) {
      bestScore = score;
      best = {href: a.href, text: text.slice(0, 80), score: score};
    }
  }
  return {current: current, best: best};
})()
""") or {}
            best = data.get("best")
            if not best:
                raise BrowserError("Kein Link zur naechsten Seite gefunden.")
            href = str(best.get("href") or "")
            if str(value or "").strip().casefold() == "url":
                return f"NAECHSTE_SEITE: {href} | TEXT: {best.get('text') or ''}"
            clicked = self.js(
                "(() => { const a = Array.from(document.querySelectorAll('a[href]'))"
                ".find(x => x.href === " + json.dumps(href) + "); "
                "if (!a) return false; a.click(); return true; })()"
            )
            if not clicked:
                raise BrowserError("Link zur naechsten Seite nicht anklickbar.")
            time.sleep(1.2)
            return (
                f"NAECHSTE_SEITE: {href}\n"
                f"TITEL: {self.js('document.title')}\n"
                f"URL: {self.js('location.href')}"
            )

        if action == "stop":
            self.close()
            return "Browser-Session beendet."

        raise BrowserError(f"Unbekannte Browser-Aktion: {action}")


def browser_control(
    ws: Any,
    *,
    action: str,
    url: str | None = None,
    selector: str | None = None,
    value: str | None = None,
    seconds: float | None = None,
    limit: int | None = None,
) -> tuple[bool, str]:
    """Oeffentlicher Einstieg fuer den Agenten und den HTTP-Endpoint."""
    global _BROWSER
    with _LOCK:
        try:
            root = str(getattr(ws, "root", "") or "")
            if action == "stop" and _BROWSER is not None:
                text = _BROWSER.act("stop")
                _BROWSER = None
                return True, text
            if _BROWSER is None:
                _BROWSER = BrowserControl(root)
            return True, _BROWSER.act(
                action, url=url, selector=selector, value=value,
                seconds=seconds, limit=limit,
            )
        except BrowserError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"Browserfehler: {type(exc).__name__}: {exc}"


def reset_browser() -> None:
    """Nur fuer Tests: Session kontrolliert schliessen."""
    global _BROWSER
    with _LOCK:
        if _BROWSER is not None:
            _BROWSER.close()
            _BROWSER = None
