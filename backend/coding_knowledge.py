"""Curated, source-linked programming references for Infliction."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

UPDATED = "2026-11-26"

CATEGORY_LABELS = {
    "architecture": "Architektur, Modularisierung und Entwurf",
    "knowledge": "Recherche, Belege und dauerhaftes Wissen",
    "languages": "Sprachen, Typen und Laufzeitmodelle",
    "concurrency": "Asynchronitaet, Nebenlaeufigkeit und Zustand",
    "quality": "Tests, Debugging und Wartbarkeit",
    "security": "Sicheres Implementieren und Eingabegrenzen",
    "data": "APIs, Datenbanken und Dateiformate",
    "delivery": "Builds, Pakete, Performance und Betrieb",
    "reliability": "Zuverlaessigkeit und verteilte Systeme",
    "frontend": "Frontend- und UI-Zustandsmodelle",
    "mobile": "Mobile App-Architektur",
    "gamedev": "Spiele- und Szenenarchitektur",
    "graphics": "GPU- und Grafikprogrammierung",
    "ml": "Machine-Learning-Entwicklung",
    "paradigms": "Programmierparadigmen und funktionaler Stil",
    "operations": "Container- und Plattformbetrieb",
    "agents": "Agenten-Orchestrierung, Zustand und Tracing",
    "frameworks": "Webframeworks und Anwendungslebenszyklen",
    "web_platforms": "Webplattformen und Standards",
}

ENTRIES: list[dict[str, Any]] = [
    {
        "title": "Modulgrenzen und Verantwortlichkeiten",
        "category": "architecture",
        "topics": "architecture modules packages boundaries cohesion coupling dependencies layering separation of concerns modularity refactor",
        "content": "Teile ein System nach stabilen Verantwortlichkeiten und fachlichen Grenzen, nicht nur nach Dateityp. Ein Modul sollte eine klare Aufgabe, ein kleines oeffentliches Interface und kontrollierte Abhaengigkeiten haben. Abhaengigkeiten werden nach innen gerichtet oder ueber Interfaces injiziert; globale mutable Zustandsobjekte und direkte Konstruktion konkreter Abhaengigkeiten erschweren isolierte Tests. Zerlege erst dort, wo sich die Kopplung tatsaechlich verringert; eine grosse Anzahl leerer Wrapper ist keine Modularisierung.",
        "sources": [
            "https://docs.python.org/3/tutorial/modules.html",
            "https://learn.microsoft.com/dotnet/core/extensions/dependency-injection-guidelines",
        ],
    },
    {
        "title": "Object-Oriented Design and Composition",
        "category": "architecture",
        "topics": "object oriented oop object-oriented composition inheritance polymorphism encapsulation abstraction interfaces solid substitution dependency inversion coupling cohesion class classes",
        "content": "Objektorientiertes Design ordnet Zustand und Verhalten hinter klaren Vertraegen. Kapsle Invarianten statt Felder bloss in Klassen zu verpacken; abstrahiere nur dort, wo ein stabiler Vertrag oder austauschbares Verhalten gebraucht wird. Vererbung modelliert eine echte Spezialisierung und muss den Vertrag des Basistyps erfuellen; wenn Varianten vor allem Bausteine kombinieren, ist Komposition meist einfacher zu aendern und zu testen. Nutze Polymorphie ueber kleine Interfaces, injiziere externe Abhaengigkeiten an Systemgrenzen und halte konkrete Implementierungen austauschbar. SOLID ist eine Menge von Entwurfsheuristiken, kein Anlass fuer eine Klasse oder ein Interface pro Funktion. Pruefe Verantwortlichkeiten, Kopplung, testbare Grenzen und Verhaltenskompatibilitaet anhand des konkreten Aenderungsdrucks.",
        "sources": [
            "https://learn.microsoft.com/en-us/dotnet/csharp/fundamentals/tutorials/oop",
            "https://learn.microsoft.com/en-us/dotnet/core/extensions/dependency-injection-guidelines",
            "https://learn.microsoft.com/en-us/dotnet/standard/modern-web-apps-azure-architecture/common-web-application-architectures",
        ],
    },
    {
        "title": "Design Patterns and Their Tradeoffs",
        "category": "architecture",
        "topics": "design pattern patterns strategy observer adapter dependency inversion factory command state decorator mediator visitor composition behavioral structural creational",
        "content": "Waehle ein Entwurfsmuster nach dem wiederkehrenden Problem und seinem beobachtbaren Vertrag, nicht nach dem Musterkatalog. Strategy kapselt austauschbare Algorithmen hinter demselben Interface; Adapter uebersetzt einen inkompatiblen vorhandenen Vertrag; Observer verteilt Zustandsaenderungen an mehrere Abonnenten und braucht klare Regeln fuer Abmeldung, Reihenfolge und Fehler. Factory kapselt variantenreiche Erzeugung, Command macht eine Aktion samt Argumenten als Wert speicher- oder verzogerbar. Bevorzuge direkte Funktionen und Komposition, solange sie die Aenderung einfach halten. Muster koennen indirekte Aufrufe, Lebenszyklusprobleme und schwerere Fehlersuche einfuehren; belege den Nutzen durch konkrete Erweiterbarkeit und Tests der Vertragsanpassung.",
        "sources": [
            "https://refactoring.guru/design-patterns/catalog",
            "https://refactoring.guru/design-patterns/strategy",
            "https://refactoring.guru/design-patterns/adapter",
            "https://learn.microsoft.com/en-us/dotnet/standard/modern-web-apps-azure-architecture/common-web-application-architectures",
        ],
    },
    {
        "title": "Python Module, Pakete und Ausnahmen",
        "category": "languages",
        "topics": "python py modules packages imports exceptions errors cleanup context managers unittest typing",
        "content": "Python-Module teilen groessere Programme in wiederverwendbare Namensraeume. Vermeide Import-Nebeneffekte und zyklische Abhaengigkeiten; oeffentliche Namen gehoeren in stabile Interfaces. Fange nur erwartete Ausnahmen an der Ebene ab, die sinnvoll reagieren kann; erhalte Ursache und Kontext beim Weiterwerfen. Nutze Context Manager fuer Ressourcen mit deterministischer Freigabe. Tests sollen reproduzierbare Eingaben, Assertions und Bereinigung haben.",
        "sources": [
            "https://docs.python.org/3/tutorial/modules.html",
            "https://docs.python.org/3/tutorial/errors.html",
            "https://docs.python.org/3/library/unittest.html",
        ],
    },
    {
        "title": "JavaScript Promise-, Event-Loop- und Abbruchverhalten",
        "category": "concurrency",
        "topics": "javascript js async await promise event loop microtask concurrency abortcontroller cancellation timeout fetch floating promises",
        "content": "Promises repraesentieren spaetere Ergebnisse; gib gestartete Promises immer zurueck oder await sie, damit Fehler und Abschluss verfolgbar bleiben. Promise.all bricht bei der ersten Ablehnung ab, laesst andere Arbeiten aber weiterlaufen; allSettled sammelt alle Resultate, race entscheidet nach dem ersten Abschluss und any nach dem ersten Erfolg. Parallelisiere unabhaengige Arbeit, sequenziere abhaengige Schritte. Promise selbst ist nicht abbrechbar; viele APIs verwenden AbortController. Unbehandelte Rejections duerfen nicht still verworfen werden.",
        "sources": [
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Using_promises",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Execution_model",
        ],
    },
    {
        "title": "JavaScript Module und dynamische Abhaengigkeiten",
        "category": "languages",
        "topics": "javascript js esm modules import export module graph dynamic import bundler dependencies browser node",
        "content": "ES-Module stellen explizite Import-/Exportkanten dar; relative Imports werden vom Host relativ zur Modul-URL aufgeloest. Dynamisches import() liefert ein Promise und kann grosse oder selten genutzte Bereiche erst bei Bedarf laden. Vermeide versteckte globale Seiteneffekte und zyklische Initialisierung. Halte Bundle-Grenzen und Runtime-Aufloesung mit dem tatsaechlichen Browser-, Node- oder Bundler-Ziel konsistent.",
        "sources": [
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Modules",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Modules/Module_graph",
        ],
    },
    {
        "title": "Dependency Injection und Services in .NET",
        "category": "architecture",
        "topics": "dotnet csharp c# dependency injection di service lifetime singleton scoped transient thread safe dependency inversion options pattern",
        "content": "In .NET sollen Services klein, gut abgegrenzt und testbar sein. Erzeuge Abhaengigkeiten nicht direkt im Service, wenn der Container oder ein Interface deren Lebenszyklus und Ersatzbarkeit verwalten soll. Viele injizierte Abhaengigkeiten deuten auf zu viele Verantwortlichkeiten. Waehlte Lifetimes bewusst und achte auf Thread-Sicherheit gemeinsam genutzter Instanzen; ein Singleton darf keinen kuerzerlebigen Scoped-Service festhalten.",
        "sources": [
            "https://learn.microsoft.com/dotnet/core/extensions/dependency-injection-guidelines",
        ],
    },
    {
        "title": "Rust Ownership, Borrowing und Fehlerbehandlung",
        "category": "languages",
        "topics": "rust ownership borrowing lifetimes move borrow result option error handling memory safety concurrency",
        "content": "Rusts Ownership-Regeln ordnen Ressourcen genau einem Besitzer zu; Borrowing erlaubt begrenzte Referenzen, ohne Besitz zu kopieren. Lifetimes beschreiben, wie lange Referenzen gueltig sein muessen. Result und Option machen Fehler und fehlende Werte im Typ sichtbar. Bei Nebenlaeufigkeit sollen Ownership und Synchronisationsprimitive ausdruecken, wer Daten teilen oder mutieren darf. Verwende unsafe nur fuer klar begrenzte Invarianten, die ausserhalb des Typs abgesichert werden.",
        "sources": ["https://doc.rust-lang.org/book/"],
    },
    {
        "title": "Fehlerbehandlung, Cleanup und Recovery",
        "category": "quality",
        "topics": "error exception failure recovery cleanup finally defer dispose resource handling retries timeout backoff idempotency",
        "content": "Trenne erwartete Eingabefehler, voruebergehende Betriebsfehler und Programmierfehler. Fehler werden nur dort behandelt, wo eine konkrete Recovery moeglich ist; andernfalls mit Ursache weitergeben. Ressourcen muessen auch bei Abbruch und Ausnahme freigegeben werden. Wiederholungen brauchen endliche Versuche, Timeouts und Backoff und sind nur fuer idempotente Schritte sicher oder benoetigen einen Idempotency-Key. Nach einem teilweisen Write ist zuerst der tatsaechliche Zustand zu ermitteln, bevor eine Aktion wiederholt wird.",
        "sources": [
            "https://docs.python.org/3/tutorial/errors.html",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Using_promises",
        ],
    },
    {
        "title": "Teststrategie und reproduzierbare Regressionen",
        "category": "quality",
        "topics": "testing tests unittest unit integration end-to-end e2e regression fixtures mocks property based test pyramid deterministic",
        "content": "Teste Verhalten an klaren Grenzen: kleine Einheiten fuer Logik, Integration fuer echte Modul-/Datenbank-/Dateigrenzen und End-to-End fuer wenige kritische Nutzerablaeufe. Eine Regression sollte den Fehler mit realistischen Eingaben reproduzieren und die erwartete Zustandsaenderung pruefen, nicht nur einen Mock-Aufruf zaehlen. Fixtures muessen Zustand isolieren und aufraeumen. Tests sollen deterministisch sein; Zeit, Zufall, Netzwerk und Prozesszustand sind zu kontrollieren. Ein gruener Test belegt nur den abgedeckten Pfad.",
        "sources": [
            "https://docs.python.org/3/library/unittest.html",
            "https://owasp.org/projects/secure-coding-practices-quick-reference-guide",
        ],
    },
    {
        "title": "Sichere Eingaben und Vertrauensgrenzen",
        "category": "security",
        "topics": "secure coding input validation trust boundary untrusted data output encoding path traversal injection parser auth authorization secrets",
        "content": "Markiere Grenzen zwischen Nutzer-, Datei-, Netzwerk- und vertrauenswuerdigen Daten. Validierung prueft Typ, Laenge, Wertebereich und kanonische Form vor der Nutzung. Kontextgerechte Ausgabe-Kodierung ist getrennt von Eingabevalidierung. Autorisierung gehoert an jede geschuetzte Operation, nicht nur in die UI. Geheimnisse nicht in Logs oder Fehlertexte schreiben. Parser fuer nicht vertrauenswuerdige Daten muessen Groesse, Rekursion und Ressourcenverbrauch begrenzen.",
        "sources": [
            "https://owasp.org/projects/secure-coding-practices-quick-reference-guide",
            "https://owasp.org/projects/top-ten",
        ],
    },
    {
        "title": "HTTP APIs, Schemas und Kompatibilitaet",
        "category": "data",
        "topics": "api http rest openapi schema contract validation version compatibility backward forward idempotency status code",
        "content": "Ein API-Vertrag sollte Eingaben, Ausgaben, Fehler, Authentisierung und Seiteneffekte explizit beschreiben. Validiere Requests an der Grenze und gib stabile, maschinenlesbare Fehler zurueck. Rueckwaertskompatible Erweiterungen sind meist sicherer als Umbenennen oder Entfernen; Breaking Changes brauchen Versionierung oder Migrationszeit. Idempotente Schreiboperationen und Request-IDs helfen, Client-Retries ohne doppelte Wirkung zu behandeln.",
        "sources": ["https://spec.openapis.org/oas/latest.html"],
    },
    {
        "title": "Datenbanktransaktionen und Konsistenz",
        "category": "data",
        "topics": "database sql postgres postgresql transaction begin commit rollback isolation consistency atomicity concurrency locks migration",
        "content": "Eine Transaktion buendelt logisch zusammengehoerige Updates atomar: commit macht alle sichtbar, rollback verwirft sie. Bei konkurrierenden Schreibern muss die benoetigte Isolation festgelegt und bei Serialisierungsfehlern kontrolliert wiederholt werden. Halte Transaktionen kurz, fuehre keine langsamen Netzwerkaufrufe darin aus und sichere Schemaaenderungen mit einer Rueckroll- oder Vorwaertsstrategie. Ein erfolgreicher Einzelstatement-Test belegt keine Mehrschritt-Konsistenz.",
        "sources": [
            "https://www.postgresql.org/docs/current/tutorial-transactions.html",
            "https://www.postgresql.org/docs/current/mvcc.html",
        ],
    },
    {
        "title": "Dateiformate, Parser und Bounds Checks",
        "category": "data",
        "topics": "file format parser binary magic bytes serialization deserialization offset length bounds overflow archive zip json xml",
        "content": "Eine Endung ist kein Formatbeweis. Pruefe beim Parsen Signatur, Version, Laengen, Offsets und Zaehler vor jedem Zugriff; rechne Laengen ohne Integer-Ueberlauf und begrenze Gesamtdaten, Verschachtelung und Dekompression. Behalte Rohbytes oder Hashes fuer Reproduzierbarkeit und validiere, dass Writer-Ausgabe von einem unabhaengigen Parser wieder gelesen werden kann. Fehlerhafte und abgeschnittene Eingaben gehoeren zu den Regressionstests.",
        "sources": [
            "https://learn.microsoft.com/en-us/windows/win32/debug/pe-format",
            "https://owasp.org/projects/secure-coding-practices-quick-reference-guide",
        ],
    },
    {
        "title": "Builds, Pakete und reproduzierbare Abhaengigkeiten",
        "category": "delivery",
        "topics": "build packaging dependencies lockfile reproducible version pin pyproject wheel install release artifact supply chain",
        "content": "Deklariere Laufzeit- und Entwicklungsabhaengigkeiten getrennt und halte Loesungen reproduzierbar fest, wo die Paketplattform es unterstuetzt. Builds sollen aus sauberem Quellstand und dokumentierter Toolchain entstehen; Tests muessen den gebauten Artefaktpfad abdecken. Versionsbereiche und Plattformmarker bewusst waehlen. Vor einem Release Herkunft, Hash, Version, Zielarchitektur und eingebettete Ressourcen des Artefakts pruefen.",
        "sources": [
            "https://packaging.python.org/en/latest/",
            "https://docs.python.org/3/tutorial/modules.html",
        ],
    },
    {
        "title": "Build Graphs, Incremental Builds, and Reproducibility",
        "category": "delivery",
        "topics": "build system buildsystem dependency graph dag incremental build inputs outputs cache artifact lockfile reproducible deterministic hermetic compiler toolchain package",
        "content": "Moderne Buildsysteme modellieren Ziele und Abhaengigkeiten als gerichteten Graphen und fuehren nur erreichbare, veraltete Schritte aus. Ein inkrementelles Ziel braucht vollstaendige Inputs und Outputs; versteckte Umgebungsabhaengigkeiten, fehlende Generator-Dateien oder unvollstaendige Cache-Schluessel koennen veraltete Artefakte liefern. Sperrdateien fixieren aufgeloeste Paketversionen, garantieren allein aber keine identischen Builds: Toolchain, Plattform, Umgebungswerte, Netzwerkquellen und Zeitstempel muessen ebenfalls kontrolliert werden. Baue reproduzierbar aus bekanntem Quellstand, pruefe den finalen Artefaktpfad und vergleiche bei Cache-Problemen einen sauberen Build mit einem inkrementellen Lauf.",
        "sources": [
            "https://learn.microsoft.com/en-us/visualstudio/msbuild/incremental-builds?view=vs-2019",
            "https://learn.microsoft.com/en-us/visualstudio/msbuild/build-process-overview?view=visualstudio",
            "https://doc.rust-lang.org/stable/cargo/reference/resolver.html",
            "https://doc.rust-lang.org/cargo/reference/build-scripts.html",
        ],
    },
    {
        "title": "Performance messen statt vermuten",
        "category": "delivery",
        "topics": "performance profiling benchmark latency throughput memory optimization bottleneck instrumentation flame graph",
        "content": "Optimiere einen reproduzierbaren Messwert: Latenz, Durchsatz, Speicher oder UI-Framezeit. Profiling zeigt, wo Zeit verbraucht wird; ein Benchmark allein erklaert die Ursache nicht. Vergleiche gleiche Eingaben, Warm-up, Hardware und Build-Konfiguration; wiederhole Messungen und betrachte Verteilungen statt nur einen Lauf. Vermeide Mikrooptimierungen ohne messbaren Nutzergewinn und pruefe nach jeder Aenderung sowohl Leistung als auch Korrektheit.",
        "sources": [
            "https://docs.python.org/3/library/profile.html",
            "https://developer.mozilla.org/en-US/docs/Web/Performance",
        ],
    },
    {
        "title": "Nebenlaeufigkeit, Synchronisierung und Cancellation",
        "category": "concurrency",
        "topics": "concurrency parallelism threads locks race condition deadlock cancellation timeout async event loop shared state",
        "content": "Nebenlaeufigkeit braucht explizite Besitz- und Synchronisationsregeln fuer geteilten Zustand. Halte kritische Abschnitte klein, vermeide verschachtelte Locks mit uneinheitlicher Reihenfolge und gib lang laufenden Aufgaben Cancellation-Signale und Timeouts. Cancellation ist ein eigener Abschlusszustand: laufende Arbeit muss sie bis zu sicheren Checkpoints weiterreichen und bereits geaenderte Daten konsistent hinterlassen. UI-Threads duerfen keine blockierende IO oder ungebundene CPU-Arbeit ausfuehren.",
        "sources": [
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Execution_model",
            "https://www.postgresql.org/docs/current/mvcc.html",
        ],
    },
    {
        "title": "Python asyncio, blockierende Arbeit und Diagnose",
        "category": "concurrency",
        "topics": "python asyncio event loop blocking cpu bound io bound executor thread process subprocess debug slow callback",
        "content": "Im asyncio-Event-Loop nur kurze synchrone Arbeit ausfuehren: blockierende IO und CPU-lastige Funktionen halten sonst alle Tasks an. IO nach Moeglichkeit asynchron abwickeln; CPU-Arbeit gezielt an Thread- oder ProcessPoolExecutor auslagern. Tasks und Subprozesse bis zum Ende awaiten, Cancellation und Fehler behandeln. Debugmodus und Slow-Callback-Warnungen helfen, unbeabsichtigtes Blockieren zu finden.",
        "sources": [
            "https://docs.python.org/3/library/asyncio-dev.html",
            "https://docs.python.org/3/library/asyncio-subprocess.html",
        ],
    },
    {
        "title": "C# Task-based Asynchronous Pattern",
        "category": "concurrency",
        "topics": "c# csharp dotnet task task<T> async await tap io bound cpu bound cancellation token deadlock ui responsiveness",
        "content": "Bei I/O-gebundener Arbeit die asynchrone API awaiten, ohne zusaetzlich einen Thread zu blockieren. CPU-intensive Arbeit kann bewusst auf einen Hintergrundthread verschoben werden. CancellationToken bis zu den aufgerufenen Operationen weiterreichen, Task-Fehler beobachten und synchrone Wait/Result-Ketten vermeiden, die UI-Threads blockieren oder Deadlocks ausloesen koennen.",
        "sources": [
            "https://learn.microsoft.com/en-us/dotnet/csharp/asynchronous-programming/task-asynchronous-programming-model",
            "https://learn.microsoft.com/en-us/dotnet/standard/async-in-depth",
        ],
    },
    {
        "title": "Go Goroutines, Channels und geteilten Zustand",
        "category": "concurrency",
        "topics": "go golang goroutine channel mutex shared memory data race concurrency synchronization cancellation context",
        "content": "Goroutines koennen nebenlaeufig arbeiten; Channels geben Datenuebergabe und Synchronisation einen sichtbaren Ablauf. Ein Mutex ist bei kleinen, klar geteilten Zustandswerten oft einfacher als ein Channel. Beende Goroutines nachvollziehbar, propagierte Abbruchsignale weiter und pruefe Datenrennen mit den Go-Werkzeugen. Nebenlaeufigkeit allein macht eine Funktion weder schneller noch korrekt.",
        "sources": [
            "https://go.dev/doc/effective_go#concurrency",
            "https://go.dev/doc/articles/race_detector",
        ],
    },
    {
        "title": "Web-UI-Zugaenglichkeit und Bewegungssteuerung",
        "category": "quality",
        "topics": "web html css javascript accessibility a11y semantic keyboard focus hover color contrast animation reduced motion screen reader aria",
        "content": "Semantische HTML-Elemente, tastaturbedienbarer Fokus, ausreichender Kontrast und sichtbare Focus-Zustaende sollten Teil der Implementierung sein, nicht eine spaetere Dekoration. Interaktionen nicht nur an Hover oder Maus binden. Bewegung sparsam einsetzen, eine Abschaltmoeglichkeit anbieten und prefers-reduced-motion respektieren. CSS darf die erwartete Funktion eines semantischen Elements nicht verbergen.",
        "sources": [
            "https://developer.mozilla.org/en-US/docs/Learn_web_development/Core/Accessibility/CSS_and_JavaScript",
        ],
    },
    {
        "title": "Strukturiertes Logging und Laufzeitdiagnose",
        "category": "quality",
        "topics": "logging logs structured tracing observability diagnostics correlation event id metrics errors ILogger OpenTelemetry",
        "content": "Logs sollen Ereignisse maschinenlesbar mit stabilen Feldern wie Zeit, Level, Komponente und Korrelations-ID beschreiben. Keine Geheimnisse oder vollstaendigen Nutzdaten loggen. Trenne Logs von Metriken und verteilten Traces; waehle Granularitaet und Retention nach dem Diagnoseziel. In .NET ist ILogger ein konfigurierbarer Standard; Hochlastpfade koennen mit source-generated LoggerMessage weniger Laufzeitallokationen verursachen.",
        "sources": [
            "https://learn.microsoft.com/en-us/dotnet/core/diagnostics/logging-tracing",
            "https://learn.microsoft.com/en-us/dotnet/core/extensions/logging/high-performance-logging",
        ],
    },
    {
        "title": "Agentische Repository-Kartierung und getrennte Bearbeitungsphasen",
        "category": "architecture",
        "topics": "coding agent ai agent repository map repo map symbol graph architect editor planning edit format context budget tool workflow",
        "content": "Ein kompakter Repository-Index aus wichtigen Symbolen und Abhaengigkeiten kann dem Agenten Zusammenhaenge zeigen, ohne den ganzen Quellbaum in den Prompt zu kopieren. Relevante Teile werden nach Aufgabe und Kontextbudget ausgewaehlt; danach liest der Agent konkrete Dateien vor dem Edit. Eine getrennte Architektur- und Editierphase kann schwache Modelle stuetzen, kostet aber einen zusaetzlichen Modellaufruf. Repository-Karte, Dateilesezugriff und Tests bleiben unterschiedliche Evidenzstufen.",
        "sources": [
            "https://aider.chat/docs/repomap.html",
            "https://aider.chat/docs/usage/modes.html",
        ],
    },
    {
        "title": "TypeScript-Typen, Module und strikte Nullpruefung",
        "category": "languages",
        "topics": "typescript ts type system strict types interfaces generics narrowing modules null undefined compiler",
        "content": "TypeScript prueft JavaScript statisch, aendert aber nicht automatisch das Laufzeitverhalten. Nutze Typen fuer stabile Grenzen und untrusted Daten zusaetzlich mit Laufzeitvalidierung absichern. Strikte Compileroptionen wie strictNullChecks machen fehlende Werte sichtbar. Bevorzuge Praezision gegenueber any; fuer JavaScript-Projekte koennen schrittweise JSDoc-Typen eingefuehrt werden. Module und Compilerziel muessen zur tatsaechlichen Node- oder Browser-Runtime passen.",
        "sources": [
            "https://www.typescriptlang.org/docs/handbook/intro.html",
            "https://www.typescriptlang.org/docs/handbook/2/basic-types.html",
        ],
    },
    {
        "title": "C++ Ressourcen, Speicherlebensdauer und RAII",
        "category": "languages",
        "topics": "c++ cpp modern c++ memory safety lifetime resource ownership raii smart pointers static analysis sanitizer guidelines",
        "content": "C++ Ressourcen wie Speicher, Dateien und Locks sollen an einen klaren Besitzer gebunden und deterministisch freigegeben werden. Bevorzuge RAII-Handles, Standardcontainer und Smart Pointer mit passender Ownership-Semantik; rohe Pointer markieren in Interfaces normalerweise keinen Besitz. Vermeide manuelles new/delete und globale mutable Daten. Statische Analyse und Sanitizer ergaenzen Tests, ersetzen aber keine Invarianten oder Bounds Checks.",
        "sources": [
            "https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines",
            "https://learn.microsoft.com/en-us/cpp/code-quality/build-reliable-secure-programs?view=msvc-170",
        ],
    },
    {
        "title": "Java Threads, Synchronisierung und Executor-APIs",
        "category": "concurrency",
        "topics": "java concurrency thread threads executor executors thread pool synchronization lock deadlock livelock race condition concurrent collections atomic",
        "content": "Java-Nebenlaeufigkeit umfasst nicht nur Threads, sondern auch Sichtbarkeit, Synchronisierung und Lebensdauer. Fuer verwaltete Arbeit sind Executor- und Concurrent-Collection-APIs meist besser als unkoordinierte Thread-Erzeugung. Achte auf Interference, Memory-Consistency-Fehler, Deadlocks und Livelocks. Bevorzuge immutable Daten oder klar begrenzte Locks; ein Test ohne echte konkurrierende Interleavings beweist keine Thread-Sicherheit.",
        "sources": [
            "https://docs.oracle.com/javase/tutorial/essential/concurrency/",
            "https://docs.oracle.com/en/java/javase/25/docs/api/java.base/java/util/concurrent/package-summary.html",
        ],
    },
    {
        "title": "SQL-Abfragen mit gebundenen Parametern",
        "category": "security",
        "topics": "sql injection parameterized query prepared statement bind parameters database query security dynamic identifiers allowlist",
        "content": "SQL-Struktur und Nutzdaten getrennt halten: dynamische Werte als gebundene Parameter uebergeben, nie durch Stringverkettung in Abfragen einsetzen. Parameter koennen keine Tabellen- oder Spaltennamen ersetzen; solche Strukturteile aus einer festen, anwendungseigenen Allowlist auswaehlen. Eingabevalidierung und ORM verhindern Parameterbindung nicht und ersetzen sie nicht. Auch gespeicherte Prozeduren auf intern verkettete dynamische SQL pruefen.",
        "sources": [
            "https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html",
            "https://cheatsheetseries.owasp.org/cheatsheets/Query_Parameterization_Cheat_Sheet.html",
        ],
    },
    {
        "title": "Kotlin Coroutines und strukturierte Abbrueche",
        "category": "concurrency",
        "topics": "kotlin coroutine coroutines suspend structured concurrency cancellation timeout job supervisor scope async await flow channel",
        "content": "Kotlin-Coroutines modellieren nebenlaeufige Arbeit mit suspend-Funktionen und Coroutine-Scope. Strukturierte Nebenlaeufigkeit bindet Kindaufgaben an einen Lebenszyklus, damit Fehler und Cancellation nicht als verwaiste Arbeit zurueckbleiben. Cancellation muss an suspend-Grenzen weitergereicht werden; lange CPU-Schleifen brauchen regelmaessige cooperative Checks. Dispatcher waehlen Ausfuehrungskontext, sie ersetzen keine Blockierungsanalyse.",
        "sources": [
            "https://kotlinlang.org/docs/coroutines-basics.html",
            "https://kotlinlang.org/docs/cancellation-and-timeouts.html",
        ],
    },
    {
        "title": "Swift Concurrency mit Tasks und Actors",
        "category": "concurrency",
        "topics": "swift concurrency actor actors async await task taskgroup cancellation isolation sendable data race structured concurrency",
        "content": "Swift-Concurrency nutzt async/await und Tasks fuer asynchrone Arbeit und Actors zur Isolation gemeinsam veraenderlicher Daten. Strukturierte Task-Gruppen halten Kindaufgaben am Aufruferlebenszyklus; Cancellation ist kooperativ und muss weitergegeben sowie beachtet werden. Actor-Isolation schuetzt den eigenen Zustand, garantiert aber keine fachliche Atomizitaet ueber mehrere await-Unterbrechungen hinweg. Sendable hilft, sichere Datenuebergaben zwischen Domains auszudruecken.",
        "sources": [
            "https://docs.swift.org/swift-book/documentation/the-swift-programming-language/concurrency/",
        ],
    },
    {
        "title": "Compiler Pipelines und Intermediate Representations",
        "category": "architecture",
        "topics": "compiler llvm frontend parser lexer intermediate representation ir optimization backend codegen machine code compiler pipeline ast bytecode jit",
        "content": "Ein Compiler zerlegt Quelltext typischerweise in lexikalische Tokens, Syntaxbaum, semantische Analyse, eine oder mehrere Zwischenrepraesentationen, Optimierungen und Zielcode. Eine IR macht Analysen und Transformationen unabhaengiger von Quell- und Zielsprachen. Jede Optimierung braucht gueltige Vorbedingungen und Tests gegen Semantikveraenderungen; Debug-Informationen und Quellpositionen muessen ueber Transformationen erhalten bleiben. LLVM dokumentiert IR-Semantik und bietet Tutorials fuer Frontend und Backend.",
        "sources": [
            "https://llvm.org/docs/LangRef.html",
            "https://llvm.org/docs/tutorial/MyFirstLanguageFrontend/index.html",
        ],
    },
    {
        "title": "Shell Scripts und Prozessgrenzen",
        "category": "delivery",
        "topics": "bash shell scripting script quoting expansion glob word splitting subprocess process exit status pipeline redirection environment",
        "content": "Shells verarbeiten Quoting, Expansion, Worttrennung, Globbing und Umleitungen in einer definierten Reihenfolge. Variablenwerte muessen meist in Anfuehrungszeichen gesetzt werden, damit Leerzeichen und Wildcards keine unbeabsichtigten Argumente werden. Prozesse ueber Argumentlisten statt zusammengesetzte Befehlsstrings starten, Exit-Status jeder Pipeline pruefen und temporaere Dateien deterministisch bereinigen. Shell-spezifisches Verhalten nicht ungeprueft zwischen Bash, PowerShell und cmd uebertragen.",
        "sources": [
            "https://www.gnu.org/software/bash/manual/bash.html#Quoting",
            "https://www.gnu.org/software/bash/manual/bash.html#Pipelines",
        ],
    },
    {
        "title": "Network Protocol Boundaries: HTTP, TLS und Timeouts",
        "category": "data",
        "topics": "network networking protocol http tls https tcp connection timeout retry keepalive request response headers status rfc",
        "content": "Netzwerkcode muss Verbindungsaufbau, DNS, TLS-Handshake, Lesen, Schreiben und Gesamtdeadline getrennt begrenzen. Ein Timeout nur fuer den Verbindungsaufbau schuetzt nicht vor einem haengenden Antwortkoerper. Retries sind nur fuer geeignete/idempotente Operationen sicher und brauchen Budgets sowie Backoff. HTTP-Semantik und TLS-Protokoll sind getrennte Standards; Zertifikatspruefung nicht abschalten, um Verbindungsfehler zu kaschieren.",
        "sources": [
            "https://www.rfc-editor.org/rfc/rfc9110.html",
            "https://www.rfc-editor.org/rfc/rfc8446.html",
        ],
    },
    {
        "title": "Algorithms and Data Structures: Kosten und Invarianten",
        "category": "architecture",
        "topics": "algorithm algorithms data structure structures complexity asymptotic big o runtime memory space graph tree heap hash map sort search invariant amortized",
        "content": "Datenstrukturen tauschen Laufzeit, Speicherbedarf und Updatekosten gegeneinander. Waehle die Struktur nach Operationsmix und Datenverteilung, nicht nach asymptotischer Klasse allein. Schreibe Invarianten und Randfaelle explizit auf; amortisierte Kosten koennen einzelne teure Operationen verbergen. Benchmarks brauchen realistische Datengroessen und Verteilungen und muessen Korrektheit separat absichern.",
        "sources": [
            "https://ocw.mit.edu/courses/6-006-introduction-to-algorithms-spring-2020/",
            "https://opendatastructures.org/",
        ],
    },
    {
        "title": "C Pointer Lifetime, Bounds und Undefined Behavior",
        "category": "languages",
        "topics": "c language pointer dangling use after free freed memory lifetime malloc free realloc undefined behavior buffer bounds overflow aliasing ownership",
        "content": "In C sind Speicherbesitz und Lebensdauer Konventionen, die der Code selbst durchsetzen muss. Nach free() oder erfolgreichem realloc() duerfen alte Pointer und daraus abgeleitete Referenzen nicht mehr verwendet werden; Initialisierung und Groessengrenzen muessen vor jedem Zugriff stimmen. Groessenberechnungen fuer Allokationen auf Ueberlauf pruefen, Pointerarithmetik innerhalb desselben Objekts halten und APIs so entwerfen, dass Besitzer, Borrower und Freigabepflicht klar sind. Compilerwarnungen, AddressSanitizer, UndefinedBehaviorSanitizer und statische Analyse ergaenzen Tests, beweisen aber keine Speicherinvariante.",
        "sources": [
            "https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/memory-management-mem/mem30-c/",
            "https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/arrays-arr/arr30-c/",
        ],
    },
    {
        "title": "Property-Based and Fuzz Testing",
        "category": "quality",
        "topics": "property based testing property-based invariants generated input fuzz fuzzing fuzz test parser serialization decoder state machine shrink shrinking hypothesis libfuzzer edge cases",
        "content": "Property-based Tests formulieren allgemeine Invarianten und generieren viele Eingaben, statt nur einzelne Beispiele festzuschreiben. Gute Properties pruefen etwa Roundtrips, Erhaltung von Invarianten, Ordnungsrelationen oder Fehlerbehandlung. Shrinking reduziert einen gefundenen Gegenfall auf eine kleine reproduzierbare Eingabe, die als Regression erhalten werden sollte. Coverage-guided Fuzzing eignet sich fuer Parser, Decoder und Protokollgrenzen; begrenze Laufzeit und Ressourcen, behandle Crashes als Gegenbeispiele und trenne deterministische Regressionstests vom lang laufenden Fuzzing.",
        "sources": [
            "https://hypothesis.readthedocs.io/en/latest/tutorial/introduction.html",
            "https://llvm.org/docs/LibFuzzer.html",
        ],
    },
    {
        "title": "Cache Correctness and Invalidation",
        "category": "data",
        "topics": "cache caching invalidation invalidate ttl expiration expiry stale consistency cache-aside stampede dogpile thundering herd cache key eviction write-through",
        "content": "Ein Cache ist eine abgeleitete Kopie und braucht eine explizite Stale-Data-Strategie. Cache-aside liest bei Misses aus der Quelle und speichert mit begrenzter TTL; Schreibpfade invalidieren betroffene Keys, statt zwei Speicher blind synchron zu halten. Definiere Key-Versionierung, maximale Groesse, Verhalten bei Cache-Ausfall und akzeptable Veraltung. Gleichzeitige Misses oder ablaufende Hot Keys koennen einen Stampede ausloesen; nutze kontrolliertes Single-Flight, Jitter oder fruehe Erneuerung und miss Hit-Rate sowie Staleness. TTL allein garantiert keine sofortige Konsistenz.",
        "sources": [
            "https://redis.io/docs/latest/develop/use-cases/cache-aside/",
            "https://redis.io/docs/latest/develop/clients/client-side-caching/",
        ],
    },
    {
        "title": "SQL Query Plans and Indexes",
        "category": "data",
        "topics": "sql query performance postgres postgresql explain explain analyze execution plan query plan index indexes sequential scan index scan join cardinality rows buffers planner analyze",
        "content": "Bei langsamen SQL-Abfragen zuerst reale Laufzeit, Datenmenge und Ausfuehrungsplan messen. EXPLAIN zeigt den geplanten Plan; EXPLAIN ANALYZE fuehrt die Abfrage tatsaechlich aus. Verwende es fuer schreibende Queries nur in einer isolierten Testdatenbank oder mit bewusstem Rollback, und beachte moegliche externe Seiteneffekte. Vergleiche geschaetzte mit tatsaechlichen Zeilen, Scan- und Join-Arten, Buffer-I/O und Planungskosten. Indizes beschleunigen nur passende Zugriffsmuster und verursachen Speicher- sowie Schreibkosten; Statistiken und Datenverteilung beeinflussen den Planner.",
        "sources": [
            "https://www.postgresql.org/docs/current/using-explain.html",
            "https://www.postgresql.org/docs/current/indexes.html",
        ],
    },
    {
        "title": "Retries, Backoff and Overload",
        "category": "reliability",
        "topics": "retry retries exponential backoff jitter timeout retry budget idempotent overload cascading failure load shedding circuit breaker thundering herd transient permanent error distributed systems",
        "content": "Wiederhole nur Fehler, die voraussichtlich voruebergehend sind, und nur dann sicher, wenn die Operation idempotent ist oder einen Idempotency-Key nutzt. Begrenze Versuche und Gesamtdeadline; exponentieller Backoff mit Zufalls-Jitter verhindert synchronisierte Retry-Wellen. Ein Retry-Budget begrenzt zusaetzliche Last. Retries gehoeren normalerweise in eine Schicht, damit mehrere Ebenen die Zahl der Versuche nicht multiplizieren. Bei Ueberlast koennen schnelle Ablehnung, begrenzte Queues oder kontrollierte Degradierung stabiler sein als weitere parallele Wiederholungen.",
        "sources": [
            "https://sre.google/sre-book/addressing-cascading-failures/",
            "https://sre.google/sre-book/handling-overload/",
        ],
    },
    {
        "title": "Frontend State and Data Flow",
        "category": "frontend",
        "topics": "react frontend UI state state-management component props single-source-of-truth derived duplicate redundant state reducer context unidirectional data flow",
        "content": "Halte UI-Zustand minimal: Werte, die sich aus anderem Zustand berechnen lassen, sollten nicht als zweite Quelle gespeichert werden. Jedes gemeinsam genutzte Stück Zustand braucht einen klaren Besitzer; hebe ihn zum nächsten gemeinsamen Elternteil oder nutze einen Reducer, wenn Updates viele zusammenhängende Regeln haben. Beschreibe UI-Zustände als Reaktion auf Eingaben und Netzwerkresultate statt Elemente imperativ an verschiedenen Stellen zu verändern. Trenne Serverdaten, Formulareingaben und abgeleitete Anzeigezustände, damit Lade-, Fehler- und Erfolgszustände konsistent bleiben.",
        "sources": [
            "https://react.dev/learn/managing-state",
            "https://react.dev/learn/sharing-state-between-components",
        ],
    },
    {
        "title": "Mobile App Architecture",
        "category": "mobile",
        "topics": "mobile android application architecture UI data layer repository datasource domain use case unidirectional flow state holder testing fake integration",
        "content": "Trenne in mobilen Apps mindestens UI- und Datenebene. UI-Komponenten beobachten Zustand und melden Benutzeraktionen; Repositories bündeln Datenquellen und kapseln Synchronisierung oder Konfliktauflösung. Eine optionale Domain-Ebene lohnt sich bei wiederverwendbarer oder komplexer Geschäftslogik. Nutze injizierbare Schnittstellen, damit Unit-Tests deterministische Fakes einsetzen können; externe Geräte-, Netzwerk- und Datenbankgrenzen gehören zusätzlich in kontrollierte Integrationstests. Vermeide, dass Views direkt Datenbanken oder Netzwerkclients orchestrieren.",
        "sources": [
            "https://developer.android.com/topic/architecture",
            "https://developer.android.com/topic/architecture/data-layer",
        ],
    },
    {
        "title": "Game Scene Architecture",
        "category": "gamedev",
        "topics": "game gamedev godot unity scene node tree entity component system signal event scene organization reuse dependency injection main entry point level networking",
        "content": "Strukturiere Spielwelten entlang von Lebensdauer und Verantwortung: Einstiegspunkt, Welt, UI und unabhängige Systeme sollen klar auffindbar sein. Wiederverwendbare Szenen dürfen nicht stillschweigend feste Elternpfade oder globale Zustände voraussetzen; übergib Abhängigkeiten von außen und nutze Signale für Ereignisse. Halte dauerhafte Systeme von levelgebundenen Objekten getrennt. Bei Netzwerkspielen muss explizit sein, welche Zustände autoritativ auf dem Server liegen und welche nur lokale Darstellung sind. Prüfe Szenenwechsel, Wiederverwendung und fehlende Nodes als eigene Fehlerfälle.",
        "sources": [
            "https://docs.godotengine.org/en/stable/tutorials/best_practices/scene_organization.html",
        ],
    },
    {
        "title": "GPU Graphics Synchronization",
        "category": "graphics",
        "topics": "gpu graphics vulkan rendering synchronization memory barrier fence semaphore event command buffer queue cache dependency host device graphics programming",
        "content": "Explizite Grafik-APIs überlassen der Anwendung viele Synchronisations- und Speicherabhängigkeiten. Schreibe pro Ressource auf, welcher Queue- oder Host-Schritt schreibt und welcher Schritt danach liest; erstelle daraus die nötigen Ausführungs- und Speicherabhängigkeiten. Fences verbinden GPU-Abschluss mit Hostzugriff, Semaphores koordinieren Queue-Arbeit und Barriers definieren Sichtbarkeit beziehungsweise Reihenfolge innerhalb passender Bereiche. Synchronisationsfehler zeigen sich oft als sporadische Renderfehler oder unnötig idle GPU. Nutze Validierungslayer und kleine reproduzierbare Renderpfade, bevor du Performance optimierst.",
        "sources": [
            "https://docs.vulkan.org/guide/latest/synchronization.html",
            "https://docs.vulkan.org/spec/latest/chapters/synchronization.html",
        ],
    },
    {
        "title": "ML Profiling",
        "category": "ml",
        "topics": "machine learning ML pytorch profiler profiling torch operators kernels GPU CPU memory tensor shapes trace performance bottleneck benchmark",
        "content": "Miss Trainings- und Inferenzpfade mit repräsentativen Eingabeformen, Batchgrößen und Warm-up-Schritten. Ein Profiler kann Operatorzeiten, Tensorformen, Stacktraces und Geräteaktivität in einer Trace zusammenführen. Suche zuerst nach dem dominanten Engpass: Datenladen, Python-Overhead, CPU-Operatoren, Kernel oder Speichertransfers. Ändere jeweils eine Ursache und vergleiche Laufzeit und Speicherverbrauch bei gleicher Korrektheit. Profilerläufe haben eigenen Overhead; dokumentiere Geräte, Präzision, Frameworkversion und Messfenster, damit Ergebnisse reproduzierbar bleiben.",
        "sources": [
            "https://docs.pytorch.org/docs/stable/profiler.html",
        ],
    },
    {
        "title": "Functional Programming",
        "category": "paradigms",
        "topics": "functional programming pure function immutability immutable values higher-order functions map filter fold composition side effects state Scala expression",
        "content": "Funktionaler Stil behandelt Funktionen als Werte und bevorzugt Transformationen unveränderlicher Daten. Reine Funktionen mit expliziten Eingaben und Ausgaben lassen sich isoliert testen und parallel sicher kombinieren; Seiteneffekte werden an klaren Systemgrenzen gebündelt. map, filter und fold beschreiben Transformationen, ohne Schleifensteuerung und Mutation überall zu verteilen. Unveränderlichkeit ist kein Selbstzweck: Kopierkosten, Datenstruktur und Eigentumsmodell müssen zum Laufzeitprofil passen. In hybriden Sprachen kann funktionaler Code mit objektorientierten Modellen kombiniert werden.",
        "sources": [
            "https://docs.scala-lang.org/scala3/book/scala-features.html",
            "https://docs.scala-lang.org/scala3/book/fp-immutable-values.html",
        ],
    },
    {
        "title": "Container Operations",
        "category": "operations",
        "topics": "kubernetes container deployment workload control plane worker node pod service resource requests limits probes configuration storage orchestration operations",
        "content": "Containerbetrieb besteht aus deklarierter Sollkonfiguration und Controllern, die den tatsächlichen Zustand daran angleichen. Trenne Workload-Definition, Service/Netzwerk, Konfiguration und persistente Daten; Ressourcenanforderungen beeinflussen Platzierung, Limits begrenzen Verbrauch. Gesundheitsprüfungen müssen zwischen Prozessstart, Bereitschaft für Traffic und dauerhaftem Fehler unterscheiden. Deployments und Rollouts brauchen beobachtbare Revisionen und einen getesteten Rückweg. Debugging beginnt bei Events, Podzustand, Logs und Ressourcenverbrauch, bevor Konfiguration blind geändert wird.",
        "sources": [
            "https://kubernetes.io/docs/concepts/architecture/",
            "https://kubernetes.io/docs/concepts/workloads/management/",
        ],
    },
    {
        "title": "Agentische Tool-Loops, Checkpoints und Ablauf-Tracing",
        "category": "agents",
        "topics": "agent agents orchestration tool loop execution state checkpoint persistence resume interrupted run tracing trace handoff session pending writes tool result evidence recovery idempotency workflow",
        "content": "Ein Agentenlauf ist ein kontrollierter Loop aus Modellentscheidung, validiertem Werkzeugaufruf, Werkzeugergebnis und erneuter Modellentscheidung; ein Text, der eine Aktion nur ankündigt, ist kein ausgefuehrter Schritt. Gib jedem Lauf, Schritt und Tool-Call eine stabile ID und protokolliere Argumente, Start, Ergebnisstatus, Laufzeit sowie eine begrenzte Ergebnisvorschau. Bei Unterbrechungen speichere den letzten bestaetigten Zustand und den urspruenglichen Auftrag als Checkpoint. Beim Resume zuerst Projektzustand und bereits abgeschlossene Schritte pruefen; nicht-idempotente Aktionen nie blind wiederholen. Trenne Tool-Transporterfolg von fachlichem Erfolg im Tool-Ergebnis. Ein Run darf erst abgeschlossen werden, wenn die geforderten Ergebnisse durch konkrete Werkzeugausgaben oder Artefakte belegt sind; offene Schritte, Fehler und fehlende Evidenz bleiben als solche markiert. Sessions halten Arbeitskontext ueber mehrere Turns, Checkpoints erlauben Wiederaufnahme, und Traces machen Modell-, Tool- und Uebergabephasen nachvollziehbar. Begrenze Wiederholungen und fuehre bei wiederkehrend identischen Fehlern zu einer klaren Blockade oder konkreten Rueckfrage statt in eine Schleife.",
        "sources": [
            "https://openai.github.io/openai-agents-python/",
            "https://langchain-ai.github.io/langgraph/reference/checkpoints/",
        ],
    },
    {
        "title": "Thread-spezifisches Agentengedächtnis",
        "category": "agents",
        "topics": "agent thread threads thread_id chat session scoped memory cross-chat shared store checkpoint short-term long-term task journal project isolation resume pending writes",
        "content": "Kurzzeitiger Laufzustand gehoert zu genau einem Chat-Thread: Nachrichten, aktiver Auftrag, Plan, Tool-Ergebnisse und Resume-Checkpoint werden ueber eine stabile Thread-ID isoliert. Ein Workspace- oder Dateiname allein ist kein ausreichender Schluessel, weil mehrere Chats denselben Ordner und dieselbe Datei bearbeiten koennen. Dauerhafte, absichtlich geteilte Fakten oder Nutzerpraeferenzen gehoeren in einen getrennten Store mit eigenem Namespace und klarer Freigabe; sie duerfen nicht als fremder Laufzustand in jeden Chat injiziert werden. Beim Resume den Checkpoint desselben Threads laden, bestaetigte Tool-Schritte gegen den aktuellen Projektzustand abgleichen und nur ausstehende oder idempotente Schritte wiederholen. Ein erfolgreicher Schritt, der vor einem spaeteren Fehler geschrieben wurde, muss als bestaetigter Pending Write erhalten bleiben. Speichergrenzen und Aufbewahrungsfristen verhindern unbegrenztes Wachstum.",
        "sources": [
            "https://langchain-ai.github.io/langgraph/cloud/concepts/threads/",
            "https://langchain-ai.github.io/langgraph/reference/checkpoints/",
            "https://openai.github.io/openai-agents-python/sessions/",
        ],
    },
    {
        "title": "FastAPI Dependency Injection, Lifespan und Tests",
        "category": "frameworks",
        "topics": "fastapi python asgi dependency injection depends annotated dependency overrides lifespan startup shutdown cleanup middleware request response order async await blocking testclient testing pytest httpx openapi",
        "content": "FastAPI baut Abhängigkeiten aus `Depends` zu einem auswertbaren Graphen auf und kann sie mit `Annotated` deklarieren; so lassen sich gemeinsame Ressourcen und Request-Logik an Endpunkten wiederverwenden. Ressourcen mit `yield` brauchen ein bewusstes Cleanup. Prozessweite Ressourcen wie Pools oder Modelle gehören in den `lifespan`-Context-Manager, damit Setup vor Requests und Freigabe nach ihnen erfolgt. Middleware bildet einen Stack: spätere Registrierungen liegen außen; dokumentiere die tatsächliche Reihenfolge, wenn Header, Fehlerbehandlung oder Timing davon abhängen. In Tests deckt `TestClient` normale HTTP-Pfade ab; nutze ihn als Context Manager, wenn Lifespan-Verhalten geprüft werden muss. Ersetze externe Abhängigkeiten testweise über `app.dependency_overrides` und setze Overrides nach jedem Test zurück. `async def` macht blockierende I/O- oder CPU-Arbeit nicht automatisch nicht-blockierend.",
        "sources": [
            "https://fastapi.tiangolo.com/tutorial/dependencies/",
            "https://fastapi.tiangolo.com/advanced/events/",
            "https://fastapi.tiangolo.com/tutorial/middleware/",
            "https://fastapi.tiangolo.com/advanced/testing-dependencies/",
            "https://fastapi.tiangolo.com/advanced/testing-events/",
            "https://fastapi.tiangolo.com/tutorial/testing/",
        ],
    },
    {
        "title": "Django ORM, Migrationen und Testgrenzen",
        "category": "frameworks",
        "topics": "django python orm models queryset migrations schema makemigrations migrate transactions atomic on_commit middleware cache caching test testing testcase transactiontestcase client select_related prefetch_related database",
        "content": "Django-Modelle sind die deklarative Quelle für das Schema; `makemigrations` erzeugt versionierte Änderungen und `migrate` wendet sie an. Prüfe Migrationen samt Abhängigkeiten, historischen Modellen und Rückwärtsweg, bevor du sie als reine Codeänderung behandelst. `QuerySet`s sind lazy: messe tatsächlich ausgeführte SQL-Abfragen. `select_related` nutzt Joins für einzelne ForeignKey-/OneToOne-Beziehungen; `prefetch_related` lädt Mehrfachbeziehungen separat und verknüpft sie in Python. Bündele fachlich zusammengehörige Writes in `transaction.atomic`; externe oder Cache-Seiteneffekte, die erst nach Commit gelten sollen, gehören in `transaction.on_commit`. Django-`TestCase` kapselt Tests üblicherweise in Transaktionen, während `TransactionTestCase` echtes Commit-/Rollback-Verhalten prüft. Der Test-Client deckt URL-, View-, Middleware- und Response-Verhalten ohne echten Browser ab. Caches sind nicht automatisch pro Test isoliert: wähle einen Test-Backend oder räume testeigene Schlüssel gezielt auf.",
        "sources": [
            "https://docs.djangoproject.com/en/5.2/topics/db/models/",
            "https://docs.djangoproject.com/en/5.2/topics/migrations/",
            "https://docs.djangoproject.com/en/5.2/topics/db/transactions/",
            "https://docs.djangoproject.com/en/5.2/ref/models/querysets/",
            "https://docs.djangoproject.com/en/5.2/topics/testing/",
            "https://docs.djangoproject.com/en/5.2/topics/cache/",
        ],
    },
    {
        "title": "WebAssembly Module, Speicher und Host-Integration",
        "category": "web_platforms",
        "topics": "webassembly wasm wasi module validation compilation instantiation linking linker imports exports memory linear memory host functions javascript api web embedding abi capabilities sandbox",
        "content": "Ein WebAssembly-Modul beschreibt typisierte Funktionen, Imports, Exports und linearen Speicher; Validierung, Kompilierung, Instanziierung und Linken sind getrennte Schritte. Beim Instanziieren müssen angebotene Imports exakt zur Modul-Schnittstelle passen. Halte die Host-ABI explizit: Namen, Signaturen, Speicherlayout, Fehlerwerte und Ownership-Regeln dürfen nicht aus zufälligen Implementierungsdetails abgeleitet werden. Die Core-Spezifikation definiert Modulsemantik; JavaScript API, Browser Web API und WASI sind getrennte Einbettungs- beziehungsweise System-Schnittstellen. WASI ist also keine implizite Fähigkeit eines beliebigen Moduls. Begrenze Speicherwachstum, Laufzeit und Host-Aufrufe an der Einbettungsgrenze und teste fehlende Imports, falsche Signaturen, Trap-Verhalten sowie unterschiedliche Speicherstände. Für Kompatibilität stets die konkrete Toolchain-, ABI- und WASI-Version prüfen.",
        "sources": [
            "https://webassembly.org/specs/",
            "https://developer.mozilla.org/en-US/docs/WebAssembly/Concepts",
            "https://developer.mozilla.org/en-US/docs/WebAssembly/JavaScript_interface",
        ],
    },
    {
        "title": "CSS Layout, Cascade und Design Tokens",
        "category": "web_platforms",
        "topics": "css layout design system design tokens cascade specificity layers @layer grid flex container queries container query custom properties variables responsive components theme theming",
        "content": "CSS entscheidet konkurrierende Deklarationen zuerst nach Relevanz, Ursprung und Wichtigkeit, danach nach Cascade Layer, Spezifität, Scope-Nähe und Reihenfolge. `@layer` gibt größeren Stylesheets eine planbare Priorität; normale ungeschichtete Regeln gewinnen gegen normale geschichtete Regeln, weshalb Layer-Reihenfolge früh festgelegt werden sollte. CSS Custom Properties eignen sich für Laufzeit-Themes und Design Tokens, folgen aber Cascade und Vererbung; `@property` kann Typ, Anfangswert und Vererbung festlegen. Grid eignet sich für zweidimensionale Seiten- und Komponentenraster, Flexbox für eine Achse. Container Queries reagieren auf die verfügbare Komponentengröße statt nur auf das Viewportmaß; definiere den Container explizit und behalte einen verständlichen Media-Query- oder Grid-Fallback. Baue Tokens, Layoutregeln und Komponentenregeln als getrennte Schichten und prüfe schmale Container, lange Inhalte, Zoom und Reduced Motion.",
        "sources": [
            "https://developer.mozilla.org/en-US/docs/Web/CSS/Guides/Cascade/Introduction",
            "https://developer.mozilla.org/en-US/docs/Web/CSS/Guides/Cascading_variables/Using_custom_properties",
            "https://developer.mozilla.org/en-US/docs/Web/CSS/Guides/Containment/Container_queries",
            "https://developer.mozilla.org/en-US/docs/Learn_web_development/Core/CSS_layout/Grids",
        ],
    },
    {
        "title": "Runtime Memory Models",
        "category": "languages",
        "topics": "runtime memory model object model garbage collection gc heap allocation reclamation gil python cpython jvm java ruby reference counting cyclic collector free threaded",
        "content": "Speicherregeln sind runtime- und buildabhaengig: CPython kombiniert Referenzzaehlung mit einem Collector fuer Referenzzyklen; der GIL ist eine Eigenschaft bestimmter CPython-Builds und seit Python 3.13 gibt es auch free-threaded Builds. JVM-Implementierungen verwalten Java-Objekte im Heap und verwenden einen Garbage Collector; Heap, Stacks und nativer Speicher sind getrennte Bereiche. Ruby bietet einen Garbage Collector mit versionsabhaengigen Laufzeitdetails. Leite aus einer Sprache nie pauschal Thread-Sicherheit, Freigabezeitpunkt oder Speicherverbrauch ab. Pruefe Interpreter-/VM-Version, Build-Optionen und Laufzeitmetriken und unterscheide allokierte, erreichbare und vom Betriebssystem zurueckgegebene Speichermengen.",
        "sources": [
            "https://docs.python.org/3/c-api/memory.html",
            "https://docs.python.org/3/glossary.html#term-global-interpreter-lock",
            "https://docs.oracle.com/en/java/javase/24/core/heap-and-heap-memory.html",
            "https://docs.ruby-lang.org/en/master/GC.html",
        ],
    },
    {
        "title": "Native ABI and Linking",
        "category": "languages",
        "topics": "native abi c c++ x64 x86 calling convention register stack symbols linker linking dynamic libraries shared objects dll elf import export object files relocation symbol resolution",
        "content": "Eine ABI legt die binaere Zusammenarbeit fest: Aufrufkonvention, Register- und Stacknutzung, Datentyp-/Struct-Layout, Symbolnamen, Relocations und Laufzeitbibliotheken. Windows x64 und System V AMD64 sind unterschiedliche ABIs; vier Argumentregister oder Shadow Space duerfen nicht ohne Zielplattform auf andere Systeme uebertragen werden. Linker loesen Symbole zwischen Objektdateien und Bibliotheken auf; statische Archive, dynamische Shared Objects und DLLs unterscheiden sich bei Ladezeit, Exporten und Abhaengigkeiten. Fuer Diagnose oder Interop pruefe Architektur, Compiler, Target-Tripel, Exporttabelle, Symbolversionen und tatsaechliche Linker-/Loaderfehler, statt nur Dateiendungen oder Funktionsnamen anzunehmen.",
        "sources": [
            "https://learn.microsoft.com/en-us/cpp/build/x64-calling-convention?view=msvc-170",
            "https://learn.microsoft.com/en-us/cpp/build/x64-software-conventions",
            "https://refspecs.linuxfoundation.org/elf/x86_64-SysV-psABI.pdf",
            "https://refspecs.linuxfoundation.org/elf/gabi4+/contents.html",
        ],
    },
    {
        "title": "Git History and Integration",
        "category": "quality",
        "topics": "git history version control rebase merge conflict worktree branch commit recover reset cherry-pick integration",
        "content": "Git speichert Commits als unveraenderliche Historie; Rebase baut Commits auf einer neuen Basis erneut auf und aendert dadurch ihre IDs, waehrend Merge die Integrationshistorie als Merge-Commit erhalten kann. Bei Konflikten muessen Inhalt und beabsichtigte Aenderungen beider Seiten geprueft werden; ein erfolgreich aufgeloester Textkonflikt beweist keine semantische Korrektheit. Linked Worktrees bieten getrennte Arbeitsverzeichnisse und Indizes fuer parallele Aenderungen, teilen aber Repository-Objekte. Vor Reset, Rebase oder Cherry-pick Status, uncommitted work und Branchbeziehungen pruefen; nach Integration gezielte Tests und den resultierenden Diff kontrollieren.",
        "sources": [
            "https://git-scm.com/docs/git-rebase",
            "https://git-scm.com/docs/git-merge",
            "https://git-scm.com/docs/git-worktree",
            "https://git-scm.com/docs/git-reflog",
        ],
    },
    {
        "title": "PHP Runtime and Web Applications",
        "category": "frameworks",
        "topics": "php types type declarations exceptions composer autoload laravel request lifecycle web application framework http middleware routing controller runtime",
        "content": "PHP-Verhalten haengt von Version und SAPI ab. Typdeklarationen und Exceptions bestimmen Laufzeitfehler und Vertrag; Composer erzeugt unter anderem einen Autoloader, der vor Klassenverwendung eingebunden werden muss. Bei Laravel fuehrt der aktuelle Requestpfad vom Front Controller und Application Bootstrap ueber Kernel, Service Provider, Middleware und Router zum Controller und wieder als Response zurueck. Frameworkdetails wie Bootstrap-Dateien und Kernel-APIs aendern sich zwischen Hauptversionen; pruefe deshalb die konkrete Composer-Sperrdatei und passende offizielle Versionsdokumentation. Halte HTTP-Zustand, Konfiguration, Validierung und Fachlogik getrennt und teste sowohl Fehlerpfade als auch Middleware-Reihenfolge.",
        "sources": [
            "https://www.php.net/manual/en/language.types.declarations.php",
            "https://www.php.net/manual/en/language.exceptions.php",
            "https://getcomposer.org/doc/01-basic-usage.md#autoloading",
            "https://laravel.com/framework/docs/lifecycle",
        ],
    },
    {
        "title": "Ruby Runtime and Web Applications",
        "category": "frameworks",
        "topics": "ruby object model modules classes exceptions garbage collection gc rails request lifecycle middleware routing controller jobs lifecycle autoloading",
        "content": "Ruby-Objektmodell und Garbage-Collection muessen gegen die installierte Ruby-Version gelesen werden; Collector-Schnittstellen und Parallelitaetsverhalten sind Laufzeiteigenschaften. Rails fuehrt HTTP-Anfragen ueber Rack-/Middleware, Routing und Controlleraktionen; die Antwort laeuft danach durch die Middleware zurueck. Rails Autoloading und Reloading folgen Verzeichnis- und Namenskonventionen und unterscheiden Entwicklungs- von Produktionsverhalten. Verwende Bundler-Lockfile und Rails-Version als Quelle der Wahrheit, pruefe aktuelle Guides fuer Lifecycle-Details und teste Autoloading, Middleware-Reihenfolge, Exceptions und Job-Abbruch getrennt.",
        "sources": [
            "https://docs.ruby-lang.org/en/master/GC.html",
            "https://docs.ruby-lang.org/en/master/syntax/modules_and_classes_rdoc.html",
            "https://guides.rubyonrails.org/rails_on_rack.html",
            "https://guides.rubyonrails.org/autoloading_and_reloading_constants.html",
            "https://guides.rubyonrails.org/getting_started.html",
        ],
    },
    {
        "title": "A* Pathfinding",
        "category": "gamedev",
        "topics": "a* astar pathfinding pathfinding algorithm pfadfindung graph graphen shortest path kuerzester pfad route heuristic heuristik admissible zulaessig consistent konsistent dijkstra bfs breadth first search uniform cost grid movement cost",
        "content": "Modelliere zuerst den Suchraum als Graph mit stabilen Nachbarschafts- und Kostenregeln. Dijkstra findet kostenoptimale Wege bei nichtnegativen Kantengewichten; A* priorisiert Knoten mit f(n)=g(n)+h(n), wobei g die bisherige Pfadkosten und h die geschaetzten Restkosten beschreibt. Fuer eine Optimalitaetsgarantie darf h die tatsaechlichen Restkosten nicht ueberschaetzen; eine konsistente Heuristik erfuellt zusaetzlich die Dreiecksungleichung entlang jeder Kante. Waehle die Distanz passend zu den erlaubten Bewegungen und Kosten, pruefe veraltete Priority-Queue-Eintraege und behandle geaenderte Graphen explizit. Teste Kostenoptimalitaet gegen Dijkstra auf kleinen zufaelligen Graphen sowie Start=Ziel, unerreichbare Ziele und Nullkostenkanten.",
        "sources": [
            "https://www.redblobgames.com/pathfinding/a-star/introduction.html",
            "https://cs.stanford.edu/people/eroberts/courses/soco/projects/intelligent-search/astar.html",
        ],
    },
    {
        "title": "OAuth 2.0 and OpenID Connect",
        "category": "security",
        "topics": "oauth oauth2 oauth 2.0 openid openid connect oidc authentication authorization pkce code verifier challenge redirect uri state nonce csrf issuer iss token access token refresh token scope authorization code implicit grant identity",
        "content": "OAuth 2.0 delegiert Autorisierung; OpenID Connect baut eine Identitaetsschicht auf OAuth auf. Fuer interaktive Clients Authorization Code mit PKCE (S256) einsetzen, transaktionsgebundenen state gegen CSRF pruefen und bei OIDC nonce im ID Token validieren. Redirect-URIs exakt registrieren und vergleichen, Issuer sowie Audience von Tokens pruefen und Access-/Refresh-Tokens nicht in URLs, Logs oder ungeschuetztem persistentem Speicher ablegen. Refresh-Tokens rotieren beziehungsweise Senderbindung nach Providerfaehigkeit nutzen. Keine Bibliothek darf unvalidierte JWT-Claims als Identitaetsbeweis behandeln; Discovery-Metadaten, Signaturalgorithmus, Schluesselrotation und Fehlerzustand muessen explizit geprueft werden. Gegen konkrete Provider-Version testen, weil Konfiguration und Tokenlebensdauer deploymentspezifisch sind.",
        "sources": [
            "https://www.rfc-editor.org/rfc/rfc9700.html",
            "https://openid.net/specs/openid-connect-core-1_0.html",
            "https://www.rfc-editor.org/rfc/rfc7636.html",
        ],
    },
    {
        "title": "Cryptographic Key Lifecycle",
        "category": "security",
        "topics": "cryptography cryptographic key keys key management lifecycle key rotation rotate cryptoperiod compromise revocation generation storage backup recovery destruction encryption signing secret kms hsm",
        "content": "Behandle Schluessel als verwaltete Ressourcen mit Zweck, Algorithmus, Besitzer, Erzeugungszeit, Status und Cryptoperiod. Trenne Generierung, Verteilung, aktive Nutzung, Rotation, Sicherung/Wiederherstellung und Vernichtung; Schluessel fuer Signatur und Verschluesselung haben unterschiedliche Nutzungs- und Aufbewahrungsanforderungen. Rotation braucht Key-IDs und einen Uebergang, in dem alte Daten noch lesbar bleiben, neue Daten aber mit dem aktiven Schluessel geschrieben werden; danach kontrollierte Migration und Widerruf. Bei Verdacht auf Kompromittierung nicht nur rotieren, sondern betroffene Credentials, Daten und Vertrauensketten bewerten. Klartextschluessel gehoeren nicht in Quellcode, Logs oder Konfigurationsdateien; bevorzugt Plattform-KMS/HSM und Zugriffsaudit nutzen. Recovery und Rotation regelmaessig in isolierten Tests erproben.",
        "sources": [
            "https://csrc.nist.gov/pubs/sp/800/57/pt1/r5/final",
            "https://nvlpubs.nist.gov/nistpubs/specialpublications/nist.sp.800-57pt1r5.pdf",
        ],
    },
    {
        "title": "Plugin Architecture and Extension Points",
        "category": "architecture",
        "topics": "plugin plugins extension extensibility extension point extension points plugin architecture entry point entry points importlib metadata discovery load unload lifecycle api manifest version compatibility capability host isolation sandbox vscode extension engines activation events",
        "content": "Definiere vor der Discovery einen versionierten Plugin-Vertrag: eindeutige Kennung, API-Version, deklarierte Faehigkeiten, Aktivierungsbedingungen und klaren Lifecycle fuer Start, Fehler und Entladen. In Python koennen installierte Distributionen Entry Points deklarieren; Discovery ueber importlib.metadata und Laden ueber EntryPoint.load sind getrennte Schritte, damit ungueltige Plugins einzeln diagnostiziert werden. Manifest, Hostversion und Abhaengigkeiten pruefen, bevor Code geladen wird. Ein Plugin laeuft bei normalem In-Process-Laden mit den Rechten des Hosts; Entry Points sind daher keine Sicherheits-Sandbox. Fuer nicht vertrauenswuerdige Erweiterungen Prozessgrenzen, IPC, Ressourcenlimits und Widerruf vorsehen. Pluginfehler isolieren, Kompatibilitaetsmatrix testen und stabile Host-APIs statt interner Module anbieten.",
        "sources": [
            "https://docs.python.org/3/library/importlib.metadata.html",
            "https://code.visualstudio.com/api/references/extension-manifest",
            "https://code.visualstudio.com/api/references/extension-api",
        ],
    },
    {
        "title": "GraphQL Resolvers and Data Loading",
        "category": "data",
        "topics": "graphql graph ql schema resolver resolvers field query mutation subscription dataloader data loader n+1 n plus one batching batch cache request scoped per-request authorization pagination complexity depth",
        "content": "Das GraphQL-Schema ist der typisierte API-Vertrag; Resolver beschaffen oder berechnen Werte fuer einzelne Felder. Verschachtelte Resolver koennen das N+1-Muster verursachen, wenn je Parent ein Backendzugriff erfolgt. Request-scoped DataLoader sammeln gleichzeitige Keys fuer Batchzugriffe und memoizieren Wiederholungen innerhalb derselben Anfrage; Loader duerfen nicht unbedacht global zwischen Nutzern geteilt werden, weil Cache und Berechtigungen sonst Daten vermischen koennen. Batchfunktionen muessen Ergebnisse in Eingabereihenfolge liefern und fehlende Werte eindeutig abbilden. Autorisierung fuer jedes geschuetzte Objekt/Feld serverseitig pruefen, Mutationen auf Top-Level begrenzen und Querytiefe, Komplexitaet, Seitengroesse sowie Laufzeit budgetieren. Tests zaehlen Backendzugriffe und decken fremde Mandanten, fehlende IDs und Mutation-Cacheinvalidierung ab.",
        "sources": [
            "https://graphql.org/learn/schema/",
            "https://graphql.org/learn/queries/",
            "https://graphql.org/learn/mutations/",
            "https://github.com/graphql/dataloader",
        ],
    },
    {
        "title": "Graphics Pipelines and Shaders",
        "category": "graphics",
        "topics": "graphics gpu vulkan opengl shader shaders glsl hlsl spir-v pipeline graphics pipeline compute pipeline vertex fragment stages compilation linking pipeline cache synchronization command buffer barrier fence semaphore",
        "content": "Trenne Shaderquelltext, Shaderkompilierung und Pipelinezustand. Pruefe Shaderstufen, Ein-/Ausgabeinterfaces, Ressourcenbindungen und Zielversion gemeinsam; erfolgreiche Einzelkompilierung beweist keine gueltige verlinkte Pipeline. Vulkan macht Synchronisation und Speichersichtbarkeit weitgehend explizit: Barriers muessen passende Quell-/Zielstufen und Zugriffsmasken fuer die tatsaechlichen Ressourcenoperationen abdecken; zu breite Abhaengigkeiten koennen parallelitaet kosten. Pipeline-Caches koennen teure Erzeugung zwischen Pipelines und Programmstarts wiederverwenden, sind aber geraete-/treiberspezifische Daten und muessen robust versioniert sowie verworfen werden koennen. Bei OpenGL sind Context, gebundene Ressourcen und Synchronisationsregeln anders; API-spezifische Annahmen nicht vermischen. Nutze Shadercompiler, API-Validierung und Frame-Capture fuer reproduzierbare Fehlerdiagnose.",
        "sources": [
            "https://registry.khronos.org/vulkan/specs/latest/html/vkspec.html",
            "https://registry.khronos.org/OpenGL/index_gl.php",
        ],
    },
    {
        "title": "Android UI State and Lifecycle",
        "category": "mobile",
        "topics": "android jetpack compose compose architecture lifecycle activity viewmodel state stateflow savedstate unidirectional data flow udf state down events up recomposition configuration change repository",
        "content": "In Compose sollte UI-Zustand unidirektional fliessen: Zustand geht vom State Holder zur UI, Ereignisse gehen von der UI zurueck. Hoiste Zustand bis zum niedrigsten gemeinsamen Besitzer, der ihn fachlich benoetigt; ableitbare Werte nicht doppelt speichern. ViewModels koennen screenbezogenen Zustand ueber Konfigurationswechsel halten, ersetzen aber keine persistente Speicherung fuer Prozessneustarts. UI- und Datenebene bleiben getrennt; Repositories kapseln Datenquellen und Main-safe suspendierbare Arbeit darf den UI-Thread nicht blockieren. Lifecycle-aware Collection verhindert unnoetige Arbeit, wenn UI nicht aktiv ist. Teste Zustandsuebergaenge als Eingabe-Ereignis-Ausgabe, Rotation/Prozesswiederherstellung und Fehler-/Ladezustaende.",
        "sources": [
            "https://developer.android.com/develop/ui/compose/architecture",
            "https://developer.android.com/topic/architecture",
            "https://developer.android.com/topic/architecture/ui-layer",
        ],
    },
    {
        "title": "Web Research, Evidence, and Durable Knowledge",
        "category": "knowledge",
        "topics": "web research sources source citations citation evidence provenance retrieval retrieval augmented knowledge persistence memory durable long-term cross-thread project facts hypothesis stale deduplicate url hash checkpoint",
        "content": "Fuehre Recherche als nachvollziehbare Pipeline: Frage und Suchraum festhalten, primaere Dokumentation priorisieren, relevante Seiten tatsaechlich lesen und jede Aussage auf eine konkrete Quelle zurueckfuehren. Trenne verifizierte Fakten, Schlussfolgerungen und offene Hypothesen; speichere URL, Titel, Abrufzeit, Projekt/Thread-Scope und bei Bedarf einen Inhalts-Hash, damit spaetere Antworten Herkunft und Veraltung pruefen koennen. Kurzlebigen Arbeitszustand und Checkpoint eines einzelnen Threads von dauerhaftem projekt- oder nutzeruebergreifendem Wissen unterscheiden. Dauerwissen muss gezielt indiziert, bei spaeteren Aufgaben semantisch oder hybrid abgerufen, nach Herkunft priorisiert und bei Widerspruch oder veralteter Quelle erneut validiert werden. Dedupliziere identische Quellen, begrenze Kontextauswahl und halte Rohbeleg sowie kuratierte Zusammenfassung getrennt; Zusammenfassung ohne abrufbaren Beleg ist keine verifizierte Erinnerung.",
        "sources": [
            "https://langchain-ai.github.io/langgraph/concepts/persistence/",
            "https://langchain-ai.github.io/langgraph/concepts/memory/",
            "https://langchain-ai.github.io/langgraphjs/how-tos/cross-thread-persistence-functional/",
        ],
    },
]

SCOPE_NOTE = (
    "Kuratiertes lokales Coding-Wissen, keine vollstaendige Sprach- oder Frameworkreferenz. "
    "Versions- und API-Details anhand der verlinkten aktuellen Dokumentation pruefen."
)

_SYNONYMS = {
    "boundary": "modulgrenzen cohesion coupling",
    "agent": "agent agents orchestration workflow loop tool execution state",
    "agenten": "agent agents orchestration workflow loop tool execution state",
    "werkzeug": "tool tools function call execution",
    "werkzeugen": "tool tools function call execution",
    "abbruch": "interrupt interrupted cancellation resume checkpoint recovery",
    "fortsetzen": "resume recovery checkpoint restore persistence state",
    "wiederaufnahme": "resume recovery checkpoint restore persistence state",
    "gedaechtnis": "memory persistence state session checkpoint",
    "reflexion": "reasoning reflection agent loop decision",
    "bug": "fehler defect regression",
    "tests": "test testing regression unittest integration",
    "async": "asynchronous promise event loop concurrency cancellation",
    "asynchron": "async promise event loop concurrency cancellation",
    "paket": "package packaging dependencies build",
    "pakete": "package packaging dependencies build",
    "datenbank": "database sql transaction consistency",
    "schnittstelle": "api contract schema http compatibility",
    "fehler": "error exception failure recovery",
    "sicherheit": "security secure coding input validation trust boundary",
    "parallel": "concurrency parallelism threads synchronization",
    "datei": "file format parser binary validation",
}
_STOPWORDS = frozenset({
    "the", "and", "for", "from", "with", "this", "that", "into", "are", "was",
    "auf", "aus", "bei", "das", "der", "die", "ein", "eine", "einer", "eines",
    "im", "in", "ist", "mit", "und", "von", "werden", "wird", "wie", "zu",
})

_GENERIC_TOPIC_TERMS = frozenset({
    "api", "application", "architecture", "async", "build", "cache", "cleanup",
    "code", "container", "create", "data", "design", "dependency", "development",
    "feature", "function", "host", "implement", "injection", "integration",
    "memory", "module", "programming", "race", "refactor", "software", "system",
    "test", "testing", "web", "service",
})

_TERM_FORMS = {
    "boundaries": "boundary",
    "indexing": "index",
    "indexes": "index",
    "macros": "macro",
    "modules": "module",
    "queries": "query",
    "refactoring": "refactor",
    "tests": "test",
    "testing": "test",
    "traits": "trait",
    "transactions": "transaction",
}

_SINGLE_TOPIC_ANCHORS = frozenset({
    "a*", "graphql", "index", "oauth", "pkce", "shader", "vulkan", "webassembly",
})


def _terms(value: str) -> set[str]:
    folded = (value or "").casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return {
        _TERM_FORMS.get(term, term)
        for term in re.findall(r"[\w#+.-]{2,}", folded)
        if term not in _STOPWORDS
    }


def _expanded_terms(query: str) -> set[str]:
    terms = _terms(query)
    expanded = set(terms)
    for term in terms:
        expanded.update(_terms(_SYNONYMS.get(term, "")))
    return expanded


def coding_knowledge_summary() -> str:
    counts = Counter(entry["category"] for entry in ENTRIES)
    lines = [
        f"Coding-Wissensbasis: {len(ENTRIES)} quellenverlinkte Eintraege, Stand {UPDATED}.",
        "Kategorien:",
    ]
    lines.extend(
        f"- {key} ({counts.get(key, 0)}): {label}"
        for key, label in CATEGORY_LABELS.items()
    )
    return "\n".join(lines)


def search_coding_knowledge(query: str, limit: int = 4) -> str:
    direct_terms = _terms(str(query or ""))
    terms = _expanded_terms(str(query or ""))
    if not terms:
        return "Bitte eine Coding-, Sprach-, Architektur-, Test- oder Laufzeitfrage angeben."
    overview_terms = {"uebersicht", "index", "kategorien", "kategorie", "inventar", "wissensbasis"}
    if direct_terms & overview_terms and direct_terms <= overview_terms | {"coding", "wissen", "knowledge"}:
        return coding_knowledge_summary()
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for entry in ENTRIES:
        title = _terms(entry["title"])
        topics = _terms(entry["topics"])
        body = _terms(entry["content"])
        topic_hits = len(terms & topics)
        title_hits = len(terms & title)
        specific_topic_hits = len((direct_terms & topics) - _GENERIC_TOPIC_TERMS)
        exact_anchor_hits = (direct_terms & topics) & _SINGLE_TOPIC_ANCHORS
        expanded_specific_topic_hits = len((terms & topics) - _GENERIC_TOPIC_TERMS)
        score = 4 * topic_hits + 3 * title_hits + len(terms & body)
        # Synonyms improve ranking, but only query terms themselves establish
        # that an entry covers the requested technical domain.
        # Generic terms and synonym expansion may improve rank, but must not
        # establish framework coverage on their own. A title hit is a strong
        # anchor; otherwise require two direct domain terms, or one direct
        # domain anchor reinforced by multiple domain-specific synonyms.
        # Require direct query evidence for a local hit. Synonym expansion is
        # useful for ordering candidates, but must never turn generic words
        # such as "API", "web", or "service" into a claim of framework
        # coverage. A precise title plus one direct topic is sufficient.
        meaningful_direct_terms = direct_terms - _GENERIC_TOPIC_TERMS
        if (specific_topic_hits >= 2
                or (title_hits > 0 and specific_topic_hits >= 1
                    and len(meaningful_direct_terms) <= 2)
                or (title_hits > 0 and bool(exact_anchor_hits))
                or ("agent" in direct_terms and "agent" in topics
                    and bool(direct_terms & {"abbruch", "fortsetzt", "fortsetzen", "werkzeugen", "auftrag"}))):
            ranked.append((score, topic_hits + title_hits, entry))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]["title"]))
    if not ranked:
        return (
            "Keine passende lokale Referenz. Nutze web_search und lies offizielle "
            "Dokumentation mit web_fetch.\n\nHinweis: " + SCOPE_NOTE
        )
    try:
        count = max(1, min(int(limit), 6))
    except (TypeError, ValueError):
        count = 4
    blocks = []
    for score, _specificity, entry in ranked[:count]:
        sources = "\n".join(f"- {url}" for url in entry["sources"])
        blocks.append(
            f"## {entry['title']} (Treffer {score}; Kategorie "
            f"{CATEGORY_LABELS[entry['category']]}; geprueft {UPDATED})\n"
            f"{entry['content']}\nQuellen:\n{sources}"
        )
    return "\n\n".join(blocks) + "\n\nHinweis: " + SCOPE_NOTE
