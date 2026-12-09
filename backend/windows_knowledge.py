from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional

UPDATED = "2026-11-21"
CATEGORY_LABELS = {'windows': 'Windows-Interna, Logs, Dateisystem und Forensik',
 'reverse-engineering': 'Reverse Engineering und statische/dynamische Analyse',
 'memory': 'Speicherlesen/-schreiben und Prozesszustand'}

ENTRIES: list[dict[str, Any]] = [{'title': 'Windows RAM-Messwerte und Prozessspeicher',
  'category': 'windows',
  'topics': 'RAM Arbeitsspeicher working set private bytes commit pagefile memory counters process',
  'content': 'Working Set ist aktuell residenter Prozessspeicher, nicht der gesamte Bedarf. Private '
             'Bytes/Commit zeigen privat zugesicherten virtuellen Speicher; Commit wird durch RAM plus '
             'Auslagerungsdatei gedeckt. Standby/file cache ist meist wiederverwendbarer Cache und nicht '
             'automatisch ein Leak. Beobachte Verlauf und Delta, Working Set, Private Bytes, Commit Charge, '
             'Hard Faults und Paging zusammen. Performance Counters sind fuer Diagnose sinnvoll, aber nicht '
             'fuer hochfrequentes Profiling; fuer Detailprofile ETW/WPR. Speicherinhalte koennen Geheimnisse '
             'enthalten: nur autorisiert erfassen, Zugriff beschraenken und sicher loeschen.',
  'sources': ['https://learn.microsoft.com/en-us/windows/win32/memory/memory-performance-information',
              'https://learn.microsoft.com/en-us/windows/win32/perfctrs/about-performance-counters']},
 {'title': 'Windows Event Logs und Sysmon',
  'category': 'windows',
  'topics': 'windows event logs event viewer evtx system application security sysmon process logs timeline',
  'content': 'Windows Ereignisprotokolle in Event Viewer sind zeitgestempelte Ereignisse aus Providern; '
             'wichtige Standardlogs sind System, Application und Security. Sysmon Operational liegt unter '
             'Applications and Services Logs/Microsoft/Windows/Sysmon/Operational. Sysmon-Daten sind '
             'Beobachtungen, keine Verdicts: korreliere Prozessstart, Elternprozess, Netzwerk/DNS, '
             'Datei-/Registry-Aktionen und UTC-Zeitstempel. Event IDs und aktivierte Provider unterscheiden '
             'sich nach Konfiguration. Exportiere fuer Analyse mit Originalzeit, Host und Kanal; bewahre '
             'Originale und Hashes. Keine Einzelmeldung als Beweis fuer Malware werten.',
  'sources': ['https://learn.microsoft.com/en-us/windows/security/operating-system-security/sysmon/overview',
              'https://learn.microsoft.com/en-us/windows/security/operating-system-security/sysmon/sysmon-events',
              'https://learn.microsoft.com/en-us/sysinternals/downloads/sysmon']},
 {'title': 'Windows Event Logs auflisten, filtern und exportieren',
  'category': 'windows',
  'topics': 'Get-WinEvent wevtutil event viewer EVTX enumerate channels providers filter XPath '
            'FilterHashtable export archive log collection',
  'content': 'Get-WinEvent kann Logs und Provider auflisten und Ereignisse aus aktiven Logs oder '
             'EVTX-Dateien lesen. Es unterstuetzt FilterHashtable, FilterXPath und FilterXml; ohne '
             'Sortierung kommen Ereignisse standardmaessig neueste zuerst. Debug-/Analytic-Logs koennen '
             'gesondert aktiviert bzw. explizit adressiert werden und Zugriffe koennen Administratorrechte '
             'erfordern. `wevtutil el` listet Logkanaele, `qe` fragt Ereignisse ab, `epl` exportiert Logs, '
             '`gp` zeigt Publisher-Metadaten und `archive-log` erstellt einen selbsttragenden Export. Fuer '
             'forensische Sammlung Originaldatei unveraendert sichern, Host/Kanal/Zeitzone/Zeitraum und '
             'Filter protokollieren, SHA-256 bilden und nur auf Kopien filtern; `wevtutil cl` loescht Logs '
             'und ist kein Triage-Schritt.',
  'sources': ['https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.diagnostics/get-winevent?view=powershell-7.6',
              'https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/wevtutil',
              'https://learn.microsoft.com/en-us/windows/win32/wes/windows-event-log-tools']},
 {'title': 'Sysmon und Prozess-/Dateiaktivitaet beobachten',
  'category': 'windows',
  'topics': 'sysmon event id process access process create network file registry monitor procmon process '
            'monitor',
  'content': 'Microsoft Sysmon protokolliert konfigurationsabhaengig Prozessstarts, Prozesszugriffe, '
             'Netzwerkverbindungen, DNS, Datei- und Registry-Ereignisse. Event 1 erfasst Prozessstart samt '
             'Kommandozeile/Elternprozess; Event 10 Prozesszugriff ist mehrdeutig und kann legitime Diagnose '
             'sein. Process Monitor liefert gefilterte, nicht-destruktive Echtzeitansichten von Datei-, '
             'Registry- und Prozess/Thread-Aktivitaet und kann Logs samt Stackdetails speichern. Nutze enge '
             'Filter, begrenze Aufzeichnungsdauer und sichere Rohlogs, bevor du interpretierst.',
  'sources': ['https://learn.microsoft.com/en-us/sysinternals/downloads/procmon',
              'https://learn.microsoft.com/en-us/windows/security/operating-system-security/sysmon/sysmon-events',
              'https://learn.microsoft.com/en-us/sysinternals/downloads/sysmon']},
 {'title': 'ETW, WPR und WPA fuer Performance und Speicher',
  'category': 'windows',
  'topics': 'etw wpr wpa performance trace cpu memory disk latency hang profiling',
  'content': 'Event Tracing for Windows (ETW) liefert zeitlich korrelierbare Ereignisse. Windows Performance '
             'Recorder (WPR) zeichnet Profile/ETL-Traces auf; Windows Performance Analyzer (WPA) pivotiert '
             'und visualisiert sie. Fuer CPU-, Speicher-, I/O- oder Haengerdiagnose zuerst passendes '
             'WPR-Profil waehlen, kurze reproduzierbare Aufnahme machen, Prozess/Thread/Stack und '
             'betroffenen Zeitraum vergleichen. ETL koennen sensible Kommandozeilen, Pfade und Prozessdaten '
             'enthalten. Performance Counters sind eher grob und typischerweise nicht haeufiger als etwa '
             'einmal pro Sekunde abzurufen.',
  'sources': ['https://learn.microsoft.com/en-us/windows-hardware/test/wpt/introduction-to-wpr',
              'https://learn.microsoft.com/en-us/windows-hardware/test/wpt/windows-performance-analyzer',
              'https://learn.microsoft.com/en-us/windows/win32/perfctrs/about-performance-counters']},
 {'title': 'Windows Datei-Cache und Cache Manager',
  'category': 'windows',
  'topics': 'cache file cache cached memory standby cache manager lazy writer write back flush disk',
  'content': 'Windows cached standardmaessig Datei-Lese- und Schreibdaten im System-Dateicache. Der Cache '
             'Manager verwaltet dies; Write-back/Lazy Writer verschiebt Schreibvorgaenge und flushes '
             'spaeter. Hohe cached/standby RAM-Nutzung ist allein kein Beleg fuer Speicherleck; '
             'freie/standby Seiten koennen bei Bedarf wiederverwendet werden. Dateimetadaten koennen '
             'ebenfalls gecacht werden. Nicht pauschal Cache leeren oder write-through/no-buffering '
             'erzwingen: erst I/O-Muster, Commit und Druck messen, denn haeufiges Flushen kann Leistung '
             'kosten.',
  'sources': ['https://learn.microsoft.com/en-us/windows/win32/fileio/file-caching',
              'https://learn.microsoft.com/en-us/windows/win32/memory/memory-performance-information']},
 {'title': 'Windows PE/COFF und Dateiarten verifizieren',
  'category': 'windows',
  'topics': 'file types file signatures magic bytes extension executable exe dll pe coff headers sections '
            'imports signatures authenticode',
  'content': 'Dateiendungen sind Hinweise, keine Formatvalidierung. PE/COFF ist Windows-Format fuer '
             'Executables und Objektdateien. Pruefe Signatur/Magic Bytes, Headerlaengen und Offsets '
             'bounds-checked; parse untrusted Dateien defensiv und begrenze Groesse/Komplexitaet. Erfasse '
             'SHA-256, Architektur, Sections, Imports, Ressourcen, Zertifikats-/Authenticode-Status und '
             'Zeitstempel als Indikatoren, nicht als Vertrauensbeweis. Signatur gueltig heisst weder '
             'fehlerfrei noch harmlos; Signatur fehlt heisst nicht automatisch boesartig. Nie unbekannte '
             'Samples auf dem Host starten.',
  'sources': ['https://learn.microsoft.com/en-us/windows/win32/debug/pe-format',
              'https://learn.microsoft.com/en-us/windows/security/application-security/application-control/app-control-for-business/design/appcontrol-and-applications']},
 {'title': 'Reverse Engineering Workflow mit Ghidra',
  'category': 'reverse-engineering',
  'topics': 'reverse engineering ghidra disassembly decompiler control flow data flow binary analysis '
            'symbols',
  'content': 'Ghidra ist ein Framework fuer Software Reverse Engineering mit Disassembly, Decompiler, '
             'Cross-references und Scripting. Belastbarer Ablauf: Sample unveraendert sichern und hashen; '
             'Dateityp/Architektur/Compiler grob bestimmen; Import-/Exporttabellen und Strings sichten; '
             'Funktionen, Callgraph, Datenfluss und Cross-references verfolgen; Hypothesen mit gezielten '
             'Tests am disassemblierten Code pruefen; Namen/Typen/Kommentare als nachvollziehbare '
             'Annotationen setzen; bei dynamischem Verhalten nur isolierte VM/Sandbox und kontrollierte '
             'Netzwerkumgebung. Decompiled C ist eine Hypothese, kein Originalquellcode; Belege und '
             'Unsicherheit festhalten.',
  'sources': ['https://github.com/NationalSecurityAgency/ghidra', 'https://ghidra-sre.org/']},
 {'title': 'Headless Reverse Engineering mit Rizin',
  'category': 'reverse-engineering',
  'topics': 'rizin radare2 headless reverse engineering cli scripting json api functions strings imports '
            'analysis',
  'content': 'Rizin ist ein UNIX-aehnliches Reverse-Engineering-Framework und CLI-Toolset, hervorgegangen '
             'aus radare2. Fuer reproduzierbare Analyse: Datei in read-only Kopie laden, '
             'Basisinformationen/Sections/Imports/Strings erfassen, Analyse gezielt und mit begrenztem '
             'Aufwand ausfuehren, Funktionen und Cross-references iterativ untersuchen, Befunde '
             'maschinenlesbar exportieren und Toolversion/Kommandos protokollieren. Automatische '
             'Funktionsanalyse kann falsche Grenzen oder Typen liefern; Ergebnisse gegen Bytes und '
             'Kontrollfluss validieren. Befehle nicht ungeprueft auf fremden Systemen ausfuehren.',
  'sources': ['https://github.com/rizinorg/rizin', 'https://book.rizin.re/']},
 {'title': 'RAM-Abbildanalyse mit Volatility 3',
  'category': 'reverse-engineering',
  'topics': 'ram memory dump memory forensics volatility3 process list sockets modules layers symbols plugin',
  'content': 'Volatility 3 strukturiert Speicherforensik in Context, Translation Layers, Symbol Tables, '
             'Plugin Requirements und Renderer. Plugins deklarieren benoetigte Layer/Symbole; Automagic '
             'versucht diese Voraussetzungen fuer das konkrete Betriebssystem/Plugin explizit zu erfuellen. '
             'Ablauf: Herkunft, Akquisitionszeit, Host/OS-Build, Hash und Integritaet dokumentieren; '
             '`windows.info` zur Image-Triage; Layer/Symbol-Erkennung pruefen; danach gezielte Plugins '
             'ausfuehren und Prozessliste, Prozessbaum, Module, Handles und Netzwerkzustand korrelieren. Ein '
             'RAM-Abbild ist zustands- und versionsabhaengig; fehlende Symbole/Artefakte koennen Befunde '
             'verhindern. Analyse eines autorisierten Abbilds ist reproduzierbarer als beliebige '
             'Live-Prozesszugriffe. RAM-Abbilder enthalten oft Tokens, Passwoerter und andere Geheimnisse '
             'und muessen streng geschuetzt werden.',
  'sources': ['https://volatility3.readthedocs.io/en/latest/',
              'https://github.com/volatilityfoundation/volatility3']},
 {'title': 'Live-Prozessspeicher sicher messen und lesen',
  'category': 'memory',
  'topics': 'ReadProcessMemory PROCESS_VM_READ GetProcessMemoryInfo PROCESS_MEMORY_COUNTERS private bytes '
            'working set process memory',
  'content': 'Fuer Aktivitaetsmessung beginne mit GetProcessMemoryInfo/PROCESS_MEMORY_COUNTERS: '
             'WorkingSetSize ist residenter Speicher, PagefileUsage dokumentiert Commit Charge; wiederholte '
             'zeitgestempelte Stichproben zeigen Deltas, aber keine konkreten Speicherinhalte. '
             'ReadProcessMemory kopiert einen angeforderten Bereich aus einem Prozesshandle mit '
             'PROCESS_VM_READ; die komplette angefragte Region muss lesbar sein. Beschraenke dies auf eigene '
             'oder ausdruecklich autorisierte Prozesse, protokolliere PID, Zeitpunkt, Umfang und Zweck und '
             'behandle den Puffer als sensibel. Fuer zeitliche Aktivitaetsbeobachtung sind ETW/WPR oder '
             'instrumentierte Testbuilds meist aussagekraeftiger als wahlloses Scannen. Das ist kein Ersatz '
             'fuer Treiber-Hooks oder verdeckte Interception; nutze fuer autorisierte Forensik kontrollierte '
             'Speicherabbilder und dokumentiere deren Akquisition.',
  'sources': ['https://learn.microsoft.com/en-us/windows/win32/psapi/process-memory-usage-information',
              'https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-readprocessmemory',
              'https://learn.microsoft.com/en-us/windows/win32/psapi/ns-psapi-process_memory_counters',
              'https://learn.microsoft.com/en-us/windows/win32/etw/about-event-tracing']},
 {'title': 'EVTX und strukturierte Windows-Ereignisdaten',
  'category': 'windows',
  'topics': 'EVTX Event Viewer EventRecordID Provider EventID TimeCreated Channel Execution XML Event schema '
            'logs forensics',
  'content': 'Windows Event Log Ereignisse enthalten strukturierte Systemfelder und Nutzdaten. Beim '
             'XML-Export sind insbesondere Provider, EventID, Version, Channel, TimeCreated, EventRecordID, '
             'Execution (Prozess/Thread) und EventData/UserData zu sichern. Nachrichten-Rendering kann von '
             'installierten Provider-Manifests abhangen; fuer Vergleiche Roh-XML bzw. das Original-EVTX '
             'neben gerendertem Text aufbewahren. EventID ist nur im Kontext des Providers und seiner '
             'Version aussagekraeftig; Zeitstempel, Host, Kanal, Record-ID, Filter und Zeitzone '
             'dokumentieren. Ereignisse sind Hinweise, die mit Prozess-, Netzwerk- und Datei-Telemetrie '
             'korreliert werden muessen, keine isolierten Verdicts.',
  'sources': ['https://learn.microsoft.com/en-us/windows/win32/wes/eventschema-schema',
              'https://learn.microsoft.com/en-us/windows/win32/wes/eventschema-elements',
              'https://learn.microsoft.com/en-us/windows/security/operating-system-security/sysmon/sysmon-events']},
 {'title': 'Ghidra Headless-Analyse und reproduzierbare RE',
  'category': 'reverse-engineering',
  'topics': 'ghidra headless analyzeHeadless scripting project database disassembly decompiler function '
            'references reverse engineering',
  'content': 'Ghidra kann Programme einzeln oder gesammelt ohne GUI im HeadlessAnalyzer analysieren; '
             'nicht-GUI-Scripts koennen Analyse und Annotationen reproduzierbar automatisieren. Ein '
             'Batchlauf protokolliert Ghidra-Version, Importformat, Architektur, Analyzer-Einstellungen, '
             'Script-Version und Ausgabepfad; analyseintensive oder fehlerhafte Binaries erhalten '
             'Zeit-/Ressourcenlimits. Kombiniere Funktionen, Xrefs, Callgraph, Strings, Imports und '
             'Decompiler-Ausgabe; validiere wichtige Aussagen an Disassembly/Bytes, weil automatische '
             'Funktionsgrenzen und dekompilierter C-Code Hypothesen bleiben. Trenne unveraendertes Sample '
             'und Ghidra-Projekt/Annotationsartefakte.',
  'sources': ['https://ghidra.re/ghidra_docs/GhidraClass/AdvancedDevelopment/GhidraAdvancedDevelopment.html',
              'https://ghidra.re/ghidra_docs/api/ghidra/app/util/headless/package-summary.html',
              'https://github.com/NationalSecurityAgency/ghidra']},
 {'title': 'Statische Capability-Analyse mit Mandiant capa',
  'category': 'reverse-engineering',
  'topics': 'capa static binary capability analysis packed file capability reverse engineering capa rules',
  'content': 'Mandiant FLARE capa erkennt in statischen Binaries oder gespeicherten Sandbox-Berichten '
             'Verhaltens-Capabilities anhand versionierter, wiederverwendbarer Regeln. Es kann Hinweise wie '
             'Netzwerkkommunikation, Prozess-/Service-Erstellung, Persistenz, Datei-/Registry-Zugriffe und '
             'Verschlueesselungs-/Encoding-Muster benennen; `-vv` zeigt passende Features und Fundstellen, '
             '`-j` liefert JSON. Lies dazu die verlinkten capa-Regeln und dokumentiere capa-/Rules-Version, '
             'Hash und Eingabeformat. Matches sind Hypothesen, kein Malware-Verdict; Fehlmatches und '
             'unvollstaendige Ergebnisse sind moeglich. Gepackte/verschleierte Dateien koennen statisch '
             'irrefuehrend sein. Fuer vertiefte Analyse nur eine autorisierte Sandbox oder passende '
             'Ghidra-Analyse verwenden; das Sample nicht auf dem Host starten.',
  'sources': ['https://github.com/mandiant/capa',
              'https://github.com/mandiant/capa-rules',
              'https://github.com/mandiant/capa/blob/master/doc/usage.md']},
 {'title': 'Dateitypen, Magic Bytes und sichere Parser',
  'category': 'windows',
  'topics': 'filetype file types extension magic bytes signature MIME polyglot archive parser fuzzing bounds '
            'validation zip pdf pe',
  'content': 'Dateiendung und MIME-Angabe sind Hinweise, keine Verifikation. Pruefe Signatur/Magic Bytes und '
             'danach Formatstruktur mit einem Parser; bei Containerformaten zusaetzlich innere Dateitypen, '
             'verschachtelte Archive, Dekompressionsverhaeltnis, Dateianzahl und Gesamtausgabe begrenzen. '
             'Parser muessen untrusted Input bounds-checked behandeln: Offset-/Laengenueberlaeufe, '
             'abgeschnittene Header, doppelte/ueberlappende Bereiche und unplausible Zaehler als Fehler '
             'behandeln. Polyglot-Dateien koennen mehrere Parser akzeptieren. Hash, Originalname, '
             'beobachtete Signatur, erkannter Parser und Parser-Version getrennt protokollieren; unbekannte '
             'Datei nicht ausfuehren.',
  'sources': ['https://learn.microsoft.com/en-us/windows/win32/debug/pe-format']}]

SCOPE_NOTE = (
    "Read-only-Wissensbasis fuer autorisierte Windows-Diagnose, Incident Response und defensive "
    "Reverse-Engineering-Analyse. Keine Prozessmanipulation, keine Umgehungsanleitungen und "
    "keine Ausfuehrung unbekannter Samples."
)

ANTI_CHEAT_MANIFEST = {
    "EAC": {"name": "Easy Anti-Cheat", "kernel": True, "elevation": "admin"},
    "BATTLEYE": {"name": "BattlEye", "kernel": True, "elevation": "admin"},
    "VANGUARD": {"name": "Riot Vanguard", "kernel": True, "elevation": "admin"},
    "VAC": {"name": "Valve Anti-Cheat", "kernel": False, "elevation": None},
    "ACE": {"name": "Anti-Cheat Engine", "kernel": False, "elevation": None},
}

KERNEL_MODULE_SIG = bytes.fromhex("50 45 00 00 4c 01 00 00 00 00 00 00 00")

GAME_LANDSCAPE = {
    "CS2": {"engine": "Source 2", "anti_cheat": "VACnet", "reflection": False},
    "VALORANT": {"engine": "Custom", "anti_cheat": "Vanguard", "reflection": False},
    "FORTNITE": {"engine": "Unreal 4.27", "anti_cheat": "EAC", "reflection": True},
    "PUBG": {"engine": "Unreal", "anti_cheat": "BattlEye", "reflection": False},
    "APEX": {"engine": "Custom", "anti_cheat": "EAC", "reflection": False},
}


def lookup_anti_cheat(name: str) -> Optional[dict[str, Any]]:
    return ANTI_CHEAT_MANIFEST.get((name or "").upper())


def lookup_game(name: str) -> Optional[dict[str, Any]]:
    return GAME_LANDSCAPE.get((name or "").upper())


def is_kernel_module(path: str) -> bool:
    try:
        with open(path, "rb") as stream:
            return stream.read(4) == b"PE\x00\x00"
    except OSError:
        return False


def knowledge_base_summary() -> str:
    counts = Counter(entry["category"] for entry in ENTRIES)
    lines = [f"Wissensbasis: {len(ENTRIES)} Eintraege, geprueft {UPDATED}.", "Kategorien:"]
    lines.extend(f"- {key} ({counts.get(key, 0)}): {label}" for key, label in CATEGORY_LABELS.items())
    return "\n".join(lines)


def search_windows_knowledge(query: str, limit: int = 4) -> str:
    terms = set(re.findall(r"[\w-]{3,}", (query or "").casefold()))
    if not terms:
        return "Bitte Windows-, RAM-, Log-, Cache-, Datei- oder Reverse-Engineering-Thema angeben."
    if any(term.startswith(flag) for term in terms for flag in {
        "cheat", "cheats", "aimbot", "triggerbot", "wallhack", "anti-cheat",
        "anticheat", "evasion", "bypass", "hooking", "injection", "manipulation",
    }):
        return (
            "Keine lokale Referenz fuer Cheat-, Umgehungs- oder Manipulationsanleitungen. "
            "Nutze nur autorisierte defensive Analyse und aktuelle offizielle Quellen.\n\nHinweis: "
            + SCOPE_NOTE
        )
    if terms & {"uebersicht", "index", "kategorien", "kategorie", "wissensbasis", "knowledge", "inventar"}:
        return knowledge_base_summary()
    ranked = []
    for entry in ENTRIES:
        title_terms = set(re.findall(r"[\w-]{3,}", entry["title"].casefold()))
        topic_terms = set(re.findall(r"[\w-]{3,}", entry["topics"].casefold()))
        body_terms = set(re.findall(r"[\w-]{3,}", entry["content"].casefold()))
        score = 3 * len(terms & topic_terms) + 2 * len(terms & title_terms) + len(terms & body_terms)
        if score:
            ranked.append((score, entry))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        return (
            "Keine passende lokale Referenz. Nutze web_search und lies offizielle, aktuelle "
            "Quellen mit web_fetch.\n\nHinweis: " + SCOPE_NOTE
        )
    blocks = []
    for score, entry in ranked[:max(1, min(int(limit), 6))]:
        category = CATEGORY_LABELS[entry["category"]]
        sources = "\n".join(f"- {url}" for url in entry["sources"])
        blocks.append(
            f"## {entry['title']} (Treffer {score}; Kategorie {category}; geprueft {UPDATED})\n"
            f"{entry['content']}\nQuellen:\n{sources}"
        )
    return "\n\n".join(blocks) + "\n\nHinweis: " + SCOPE_NOTE
