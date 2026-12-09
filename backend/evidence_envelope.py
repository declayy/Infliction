"""Pflicht-Umbrella fuer REA-Befunde: Evidenz, Limits, Nicht-Beobachtung.

Narrative Antworten duerfen einen Rohwert nicht als Fakt ausgeben. Dieses
Modul liefert eine kleine, maschinenlesbare Huelle, die an REA-Ergebnisse
gehaengt werden kann. `verified` ist fuer REA dauerhaft False.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

VALID_KINDS = frozenset({"observation", "derivation", "kb", "web", "inference"})
VALID_CONFIDENCE = frozenset({"low", "medium", "high"})

DEFAULT_LIMITATIONS = (
    "Read-only: keine Speicher-, Datei- oder Zielzustandsaenderung.",
    "Ergebnisse sind Hypothesen aus dem abgefragten Scope, kein verifizierter Fakt.",
    "Adressen sind nur mit Modulbindung (Modul+0xDelta) stabil interpretierbar.",
    "Zwei Leseproben erhoehen die Konfidenz, ersetzen aber keine externe Verifikation.",
)

DEFAULT_NOT_OBSERVED = (
    "Ohne expliziten Scan gilt ein fehlender Treffer nicht als Abwesenheit.",
    "Nicht abgefragte Regionen, Module und Zeitpunkte bleiben unbewertet.",
)

CONFIDENCE_CEILING = "two-sample hypothesis"


@dataclass(frozen=True)
class Evidence:
    claim: str
    kind: str = "observation"
    confidence: str = "low"
    verified: bool = False

    def __post_init__(self) -> None:
        if self.kind not in VALID_KINDS:
            raise ValueError(f"unbekannte Evidenzart: {self.kind}")
        if self.confidence not in VALID_CONFIDENCE:
            raise ValueError(f"unbekannte Konfidenz: {self.confidence}")
        if self.verified:
            raise ValueError("REA darf keinen verifizierten Fakt erzeugen")

    def as_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim,
            "kind": self.kind,
            "confidence": self.confidence,
            "verified": False,
        }


@dataclass
class EvidenceEnvelope:
    claims: list[Evidence] = field(default_factory=list)
    limitations: list[str] = field(default_factory=lambda: list(DEFAULT_LIMITATIONS))
    not_observed: list[str] = field(default_factory=lambda: list(DEFAULT_NOT_OBSERVED))
    confidence_ceiling: str = CONFIDENCE_CEILING

    def add(self, claim: str, kind: str = "observation", confidence: str = "low") -> None:
        self.claims.append(Evidence(claim=claim, kind=kind, confidence=confidence))

    def as_dict(self) -> dict[str, Any]:
        return {
            "evidence": [claim.as_dict() for claim in self.claims],
            "limitations": list(self.limitations),
            "not_observed": list(self.not_observed),
            "confidence_ceiling": self.confidence_ceiling,
        }


def format_envelope(envelope: EvidenceEnvelope) -> str:
    lines = ["Evidenz & Grenzen (read-only):"]
    if envelope.claims:
        lines.append("  Befunde:")
        for claim in envelope.claims:
            lines.append(f"    - [{claim.kind}/{claim.confidence}] {claim.claim}")
    else:
        lines.append("  Befunde: keine abgefragten Beobachtungen")
    lines.append("  Grenzen:")
    lines.extend(f"    - {item}" for item in envelope.limitations)
    lines.append("  Nicht beobachtet:")
    lines.extend(f"    - {item}" for item in envelope.not_observed)
    lines.append(f"  Konfidenzobergrenze: {envelope.confidence_ceiling}")
    return "\n".join(lines)
