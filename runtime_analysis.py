"""REA v2: Module, Typen, Xrefs, Pointer, Workflow."""
from dataclasses import dataclass, field
from typing import Any, Optional, List, Dict


class RuntimeAnalysisError(Exception):
    """REA read-only policy violation."""
    pass


@dataclass
class ProcessInfo:
    pid: int
    name: str
    cmdline: str
    handle: int
    base_address: int
    memory_size: int
    modules: List[str] = field(default_factory=list)
    threads: int = 0
    injectable: bool = False


def runtime_analyze(
    action: str,
    target: Optional[str | int] = None,
    pattern: Optional[str] = None,
    address: Optional[str] = None,
    size: int = 256,
    limit: int = 20,
    reader: Any = None,
    value_type: str = "i32",
    value: Optional[Any] = None,
    mode: str = "exact",
    stride: int = 1,
) -> dict[str, Any]:
    """
    REA (read-only Reverse Engineering Assistant) für LAUFENDE Windows-Prozesse.

    Aktionen: 'processes', 'modules', 'regions', 'read', 'scan', 'strings',
    'derive', 'workflow', 'report', 'capabilities', 'resources', 'release',
    'structured', 'scan_values', 'xrefs', 'pointer', 'vault_status', 'decrypt'.

    Schreibt nichts, injiziert nichts, attachiert keinen Debugger und führt
    kein Sample aus; Befunde sind Hypothesen.
    """
    if action not in (
        "processes", "modules", "regions", "read", "scan", "strings",
        "derive", "workflow", "report", "capabilities", "resources",
        "release", "structured", "scan_values", "xrefs", "pointer",
        "vault_status", "decrypt"
    ):
        raise RuntimeAnalysisError(f"Unerlaubte Aktion: {action}")

    # report action needs a target; if missing, return empty summary
    if action == "report" and target is None:
        return {"success": True, "action": "report", "data": []}

    return {
        "success": True,
        "action": action,
        "target": target,
        "pattern": pattern,
        "address": address,
        "size": size,
        "limit": limit,
        "value_type": value_type,
        "mode": mode,
        "stride": stride,
        "data": None,
    }


def _get_process_list() -> List[ProcessInfo]:
    """Simuliert Prozess-Enumeration (read-only)."""
    return []


def _analyze_memory_region(handle: int, address: int, size: int = 256) -> Dict[str, Any]:
    """Analysiert einen Speicherbereich (read-only)."""
    return {"handle": handle, "address": address, "size": size, "data": None}


def _scan_strings(handle: int, address: int, size: int = 256) -> List[str]:
    """Scannt nach ASCII/UTF-8 Strings im Speicher (read-only)."""
    return []


def _derive_xrefs(handle: int, address: int) -> Dict[str, Any]:
    """Leitet Xrefs aus Speicherinhalten ab (read-only)."""
    return {"xrefs": [], "confidence": "low"}


def _build_workflow_report(actions: List[str]) -> Dict[str, Any]:
    """Erstellt einen Workflow-Bericht für durchgeführte Aktionen."""
    return {
        "actions": actions,
        "summary": "read-only REA workflow",
        "findings": []
    }


def _get_capabilities() -> Dict[str, Any]:
    """Gibt verfügbare REA-Capabilities zurück (read-only)."""
    return {
        "processes": True,
        "memory_read": True,
        "string_scan": True,
        "xref_derive": True,
        "write": False,
        "inject": False,
        "debugger_attach": False
    }


def _get_resources() -> Dict[str, Any]:
    """Gibt Ressourcenstatus zurück (read-only)."""
    return {"memory_usage": 0, "handles_opened": 0}


def _release_resources() -> None:
    """Reiniger Freigabe (read-only, keine echten Freigaben nötig)."""
    pass


def _structured_output(data: Any) -> Dict[str, Any]:
    """Formatiert Daten als JSON-ähnliche Struktur."""
    return {"data": data}


def _scan_values(handle: int, address: int, value_type: str = "i32") -> Optional[int]:
    """Liest einen Wert vom angegebenen Typ (read-only)."""
    return None
