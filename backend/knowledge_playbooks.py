"""Bedarfsgerecht nachgeladene Wissensmodule fuer Infliction.

Die Eintraege in `windows_knowledge.py` bleiben kurze, quellengestuetzte
Fundstellen. Dieses Modul enthaelt die vollstaendigen, read-only Playbooks.
Es werden keine Dateien geschrieben und keine Zielprozesse veraendert.
"""

from __future__ import annotations

from typing import Any

PLAYBOOKS: dict[str, dict[str, Any]] = {
    "rea-triage": {
        "title": "REA Read-only Triage",
        "aliases": ["rea", "runtime", "triage", "workflow", "analyse"],
        "content": """Ziel: aus einem laufenden, bereits identifizierten Prozess Hypothesen gewinnen, ohne ihn zu verändern.

Ablauf:
1. `runtime_analyze(action='processes')` nur zur Orientierung; der Zielprozess wird nie automatisch übernommen.
2. `modules` und `regions` erfassen. Modulbasen, Schutzflags und Regionstypen sind die Vertrauensgrenze. RWE-Regionen können JIT, aber auch injizierten Code bedeuten.
3. Nur bei bekanntem Anker `scan` mit AOB/Wildcards nutzen. Treffer sind Fundstellen, keine Fakten.
4. `read` und `derive` liefern Rohbytes und eine ctypes-Struktur-Hypothese. Magic, Feldgrenzen und Typen bleiben Vermutungen.
5. Zwei zeitlich getrennte Proben vergleichen; Konfidenz und modulrelative Bindung angeben.
6. `capabilities` und `resources` aufrufen, um Gates und Beobachtungen zu prüfen; mit `release` alte Beobachtungen verwerfen.

Grenzen: kein Write, kein Inject, kein Debugger-Attach, kein Sample-Start, kein Kernelzugriff. Bei mehrdeutigen Prozessnamen abbrechen und PID verlangen. Alle Aussagen als Hypothesen mit Quelle, Datum und Konfidenz berichten.""",
    },
    "capability-gates": {
        "title": "Capability-Gates und explizites Ziel",
        "aliases": ["capabilities", "gates", "manifest", "rechte", "sicherheit"],
        "content": """Ausgereifte Analyse-Werkzeuge deklarieren ihre Faehigkeiten, statt sie zu erraten.

Aktiv sind in Infliction nur: Prozess-/Modul-/Regionsauflistung, ReadProcessMemory, read-only Scans, Strings, Struktur-Ableitung, Workflow-Reporting, strukturierte Ergebnisse und die Beobachtungsliste.

Dauerhaft aus: Memory-Write, Patch/Freeze, Code-Injektion, Remote-Call, Hardware-Breakpoint, Debugger-Attach, Kernelzugriff, Sample-Ausfuehrung, Anti-Forensik.

Der Nutzer waehlt den Prozess explizit. Eine ungenaue Namenssuche, die mehrere PIDs trifft, ist ein Fehler, kein Grund fuer ein Still-Schweigen-Fallback. `runtime_analyze(action='capabilities')` gibt das Manifest maschinenlesbar zurueck.

Parameter wie `unlock` oder `unsafe` werden bewusst nicht angeboten: ein Read-only-Werkzeug darf keine schreibende zweite Stufe freischalten.""",
    },
    "evidence-levels": {
        "title": "Evidenzstufen statt binärer Ergebnisse",
        "aliases": ["evidence", "confidence", "konfidenz", "hypothese", "verifikation"],
        "content": """Stufen, die eine Analyse ausgeben sollte:

1. Rohwert: ein gelesenes Byte oder ein einzelner String.
2. Zwei Proben: der Wert hat sich zwischen zwei Zeitpunkten veraendert oder blieb stabil.
3. Modulbindung: die Adresse liegt innerhalb eines bekannten Moduls und wird als `Modul+0xDelta` berichtet.
4. Struktur-Hypothese: Magic, Feldgrenzen und Typen sind aus Bytes abgeleitet, aber nicht verifiziert.
5. Verifiziert: gegen Symbole, Disassembly, Quellcode oder eine zweite unabhängige Methode geprueft.

REA erreicht regelmaessig Stufe 4, nicht Stufe 5. Ein fehlender Modulbezug muss explizit `ungebunden @0x...` heissen. Widerspruechliche Quellen werden nicht gemittelt, sondern mit Datum und Konfidenz nebeneinander gestellt.""",
    },
    "typed-scan": {
        "title": "Typmatrix und Unknown-Initial-Scan",
        "aliases": ["scan", "values", "typen", "unknown", "memory scanning", "wertscan"],
        "content": """Ein read-only Wertscan arbeitet mit einer Typmatrix: i32/u32/i64/u64/f32/f64 und AOB. Breite, Alignment und Schutzflags gehoeren in jedes Ergebnis.

Der Unknown-Initial-Workflow liest zuerst eine Stichprobe ohne Zielwert, danach eine zweite Probe und berichtet nur Kandidaten, die sich nach `increased`, `decreased`, `changed` oder `unchanged` verhalten. Ein direkter `exact`-Scan parsed den erwarteten Wert vorab.

Typische Fehlerquellen: Double-Buffering, XOR-/Encoding-Schichten, ungueltige Regionen, falsche Bytebreite undAlignment. Ein Treffer ist deshalb eine Kandidate mit Konfidenz, kein bestaetigter Spielzustand. Budget, offsets, limit und abgebrochene Regionen werden immer mit ausgewiesen.""",
    },
    "pointer-two-pass": {
        "title": "Zwei-Pass-Pointerlogik und harte Fehlergrenzen",
        "aliases": ["pointer", "pointermap", "two-pass", "zeiger", "stabilitaet"],
        "content": """Aus zwei getrennten Beobachtungen werden nur Kandidaten übernommen, die in beiden Sitzungen dieselbe modulrelative Beziehung haben. Absolute Adressen allein sind zu schwach.

Bewaehrte Regeln:
- max 5000 Kandidaten pro Aufruf, danach abbrechen und das Explicit melden;
- unbekannte Operanden oder unlesbare Regionen fuehren zu einem klaren Fehler, nicht zu stillen Nullwerten;
- Modulfilter und Stabilitaetstest vor jeder Weiterverarbeitung;
- mit `runtime_analyze(action='pointer')` werden nur zwei read-only Proben verglichen, nicht in den Zielprozess geschrieben.

Der Schwerpunkt liegt auf Erklaerbarkeit: Jeder Kandidat nennt Quelladresse, Zieladresse und Modulbindung. Ein Neustart des Ziels kann die Beziehung aendern; dann ist die alte Hypothese veraltet.""",
    },
    "resource-lifecycle": {
        "title": "Ressourcenlebenszyklus read-only",
        "aliases": ["resources", "lifecycle", "cleanup", "release", "beobachtungen"],
        "content": """Auch eine strikt read-only Analyse sollte ihre Beobachtungen nachvollziehbar halten.

`resources` listet die im Infliction-Prozess gehaltenen Beobachtungen mit Zeitstempel, PID, Ablaufdatum und Kurzbeschreibung. Eintrage verfallen automatisch nach 15 Minuten; `release` loescht sie vor einem Targetwechsel oder nach Abschluss. Es werden keine Dateien geschrieben und keine Objekte im Zielprozess erzeugt.

Ziel ist Zombie-State im Agenten zu vermeiden: keine verwaisten Watches, keine veralteten Annahmen, keine stillen Weitergaben von Beobachtungen eines anderen Prozesses. Jede Ausgabe nennt PID und Konfidenz.""",
    },
    "vision-threat-model": {
        "title": "Vision-, Capture- und Input-Bedrohungsmodell",
        "aliases": ["vision", "aimbot", "capture", "hid", "input", "behaviour"],
        "content": """Vision-Systeme beruehren keinen Prozessspeicher. Die Kette besteht aus Capture, Inferenz und Ausgabe ueber Maus-/Tastaturereignisse oder externe HID-Geraete.

Defensiv sind deshalb Prozessintegritaetspruefungen wirkungslos; valide Signale sind Zielwechselverteilung, Reaktionszeiten, Winkelgeschwindigkeit, Pfadglätte, Input-Timing, Geraete-Telemetrie und Replay-Kontext. Einzelne Muster erzeugen viele Fehlalarme: schnelle menschliche Reflexe, Makros, Aufnahmetools und HID-Treiber sind legitime Ursachen.

Oeffentliche Projekte dokumentieren ausserdem, dass manche Anti-Cheats Eingabebibliotheken erkennen und dass manuelle Reports zum Ausschluss fuehren koennen. Signal, Konfidenz, Kontext und Entscheidung muessen getrennt bleiben.""",
    },
    "bridge-architecture": {
        "title": "Lokale Bridge-Architektur und Protokollhygiene",
        "aliases": ["bridge", "mcp", "opencheatengine", "sse", "events", "token"],
        "content": """Bekannte Bruecken verbinden einen AI-Client ueber stdio/MCP oder lokales HTTP mit einer Engine im selben Benutzerkontext. Die Engine meldet Zustand, der Client fragt Tools ab.

Uebertragbare Regeln:
- localhost-Bindung und Token statt offener Ports;
- explizites Target-Handshake, kein stilles Fallback auf eine andere Instanz;
- getrennte Zustandskanäle, z.B. SSE, damit Connect/Detach auch ohne Toolaufruf sichtbar werden;
- ein einzelner `print()` auf stdout kann ein JSON-RPC-Protokoll zerstören, daher Protokollausgaben strikt trennen;
- read-only als Standard, alle destruktiven Faehigkeiten nur als dokumentierte, ausgeschaltete Option.

Infliction nutzt dafuer den lokalen FastAPI-Server, das explizite REA-Manifest, die Beobachtungsliste und den Endpunkt `/api/rea/events`. Es wird keine Remote-Cheat-Engine eingebunden.""",
    },
    "agent-catalog": {
        "title": "Katalog der nachgeladenen Playbooks",
        "aliases": ["katalog", "index", "liste", "skills", "catalog"],
        "content": """Verfuegbare Module:
- `rea-triage`: gefuehrter read-only Ablauf von Orientierung bis Hypothese.
- `capability-gates`: aktivierte und dauerhaft ausgeschaltete Faehigkeiten.
- `evidence-levels`: Rohwert bis verifizierter Befund.
- `typed-scan`: Typmatrix und Unknown-Initial-Vergleich.
- `pointer-two-pass`: stabile modulrelative Kandidaten mit harter Fehlergrenze.
- `resource-lifecycle`: Beobachtungen, Ablauf, Freigabe.
- `vision-threat-model`: Capture/Inferenz/Input als Bedrohungsmodell.
- `bridge-architecture`: lokale Bruecken, Token, SSE, Protokollhygiene.
- `agent-catalog`: dieser Katalog (wird dynamisch aus `PLAYBOOKS` erzeugt).

Nur der Index steht im System-Prompt; das vollstaendige Modul wird bei Bedarf ueber `knowledge_playbook(name)` geladen.""",
    },
}


def list_knowledge_playbooks() -> str:
    lines = ["Verfuegbare Infliction-Playbooks (read-only):"]
    for key, item in PLAYBOOKS.items():
        lines.append(f"- {key}: {item['title']}")
    return "\n".join(lines)


def get_knowledge_playbook(name: str | None, section: str | None = None) -> str:
    key = (name or "").strip().casefold()
    if key in ("", "index", "katalog", "liste", "catalog", "skills"):
        return list_knowledge_playbooks()
    resolved = key
    if key not in PLAYBOOKS:
        for canonical, item in PLAYBOOKS.items():
            if key in item.get("aliases", []):
                resolved = canonical
                break
    if resolved not in PLAYBOOKS:
        return (
            f"Unbekanntes Playbook {name!r}. Verfuegbar: "
            + ", ".join(PLAYBOOKS)
        )
    if resolved == "agent-catalog" and not section:
        # Dynamisch erzeugt, damit der Katalog sich nicht selbst vergisst.
        return (
            list_knowledge_playbooks()
            + "\n\nNur der Index steht im System-Prompt; das vollstaendige Modul "
              "wird bei Bedarf ueber `knowledge_playbook(name)` geladen."
        )
    item = PLAYBOOKS[resolved]
    header = f"# {item['title']} ({resolved})"
    if section:
        marker = section.strip().casefold()
        blocks = [b.strip() for b in item["content"].split("\n\n") if b.strip()]
        selected = [b for b in blocks if marker in b.casefold()]
        if selected:
            return header + "\n\n" + "\n\n".join(selected)
        return header + "\n\nKein Abschnitt mit " + repr(section) + " gefunden."
    return header + "\n\n" + item["content"]
