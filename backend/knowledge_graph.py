"""Workspace-scoped knowledge graph with typed, sourced records."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

GRAPH_REL = Path(".infliction") / "knowledge-graph.json"
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
_TYPE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,49}$")
_MAX_ENTITIES = 5000
_MAX_RELATIONS = 15000
_MAX_SOURCES = 100
_MAX_FILE_BYTES = 64 * 1024 * 1024
_LOCK = threading.RLock()


def _path(root: Path | str) -> Path:
    base = Path(root).expanduser().resolve()
    folder = base / ".infliction"
    target = folder / "knowledge-graph.json"
    if not folder.resolve().is_relative_to(base):
        raise ValueError("Knowledge-Graph-Pfad verlässt den Workspace.")
    if target.exists() and not target.resolve().is_relative_to(base):
        raise ValueError("Knowledge-Graph-Datei verlässt den Workspace.")
    return target


def _clean_text(value: object, field: str, *, required: bool = False, limit: int = 8000) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ValueError(f"{field} darf nicht leer sein.")
    if len(text) > limit:
        raise ValueError(f"{field} überschreitet das Limit von {limit} Zeichen.")
    return text


def _identifier(value: object, field: str = "ID") -> str:
    identifier = str(value or "").strip()
    if not _ID_RE.fullmatch(identifier):
        raise ValueError(f"Ungültige {field}; erlaubt sind 1–100 Buchstaben, Ziffern, '.', '_', ':' und '-'.")
    return identifier


def _type(value: object, field: str) -> str:
    result = str(value or "").strip().casefold()
    if not _TYPE_RE.fullmatch(result):
        raise ValueError(f"Ungültiger {field}; nutze einen kurzen Typnamen aus Kleinbuchstaben, Ziffern, '_' oder '-'.")
    return result


def _sources(
    values: object, *, preserve_recorded_at: bool = False,
    preserve_state: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(values, list) or not values:
        raise ValueError("Mindestens eine Source/Quelle ist erforderlich.")
    if len(values) > _MAX_SOURCES:
        raise ValueError(f"Pro Datensatz sind höchstens {_MAX_SOURCES} Quellen erlaubt.")
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for value in values[:_MAX_SOURCES]:
        if not isinstance(value, dict):
            raise ValueError("Jede Quelle muss kind und ref enthalten.")
        kind = _clean_text(value.get("kind"), "Quellentyp", required=True, limit=40).casefold()
        ref = _clean_text(value.get("ref"), "Quellenreferenz", required=True, limit=2000)
        if "\x00" in kind or "\x00" in ref:
            raise ValueError("Quellen dürfen kein NUL-Zeichen enthalten.")
        version = _clean_text(value.get("version"), "Quellenversion", limit=500)
        locator = _clean_text(value.get("locator"), "Quellenfundstelle", limit=500)
        content_hash = _clean_text(value.get("content_sha256"), "Quellen-Hash", limit=64).casefold()
        if content_hash and not re.fullmatch(r"[0-9a-f]{64}", content_hash):
            raise ValueError("Quellen-Hash muss ein SHA-256-Hash mit 64 Hex-Zeichen sein.")
        recorded_at = value.get("recorded_at") if preserve_recorded_at else None
        if preserve_recorded_at and recorded_at is not None and (
            isinstance(recorded_at, bool) or not isinstance(recorded_at, (int, float))
            or not math.isfinite(recorded_at) or recorded_at <= 0
        ):
            raise ValueError("Quellenzeitpunkt muss ein positiver Unix-Zeitstempel sein.")
        excerpt = _clean_text(value.get("excerpt"), "Quellenauszug", limit=2000)
        key = (kind, ref, version, locator, content_hash, excerpt)
        if key in seen:
            continue
        seen.add(key)
        source = {"kind": kind, "ref": ref}
        label = _clean_text(value.get("label"), "Quellenlabel", limit=300)
        if version:
            source["version"] = version
        if locator:
            source["locator"] = locator
        if content_hash:
            source["content_sha256"] = content_hash
        source["recorded_at"] = float(recorded_at) if recorded_at is not None else time.time()
        status = str(value.get("status") or "active").strip().casefold() if preserve_state else "active"
        if status not in {"active", "invalidated"}:
            raise ValueError("Quellenstatus muss active oder invalidated sein.")
        source["status"] = status
        if status == "invalidated":
            invalidated_at = value.get("invalidated_at")
            if (isinstance(invalidated_at, bool) or not isinstance(invalidated_at, (int, float))
                    or not math.isfinite(invalidated_at) or invalidated_at <= 0):
                raise ValueError("Ungültiger Invalidierungszeitpunkt einer Quelle.")
            source["invalidated_at"] = float(invalidated_at)
            source["invalidation_reason"] = _clean_text(
                value.get("invalidation_reason"), "Invalidierungsgrund", required=True, limit=1000,
            )
        if label:
            source["label"] = label
        if excerpt:
            source["excerpt"] = excerpt
        result.append(source)
    return result


def _read_unlocked(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 1, "updated_at": 0, "entities": [], "relations": []}
    try:
        file_size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"Knowledge-Graph-JSON kann nicht gelesen werden: {exc}") from exc
    if file_size > _MAX_FILE_BYTES:
        raise ValueError(f"Knowledge-Graph-JSON überschreitet {_MAX_FILE_BYTES} Bytes.")
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Knowledge-Graph-JSON kann nicht gelesen werden: {exc}") from exc
    if not isinstance(parsed, dict) or parsed.get("schema_version") != 1:
        raise ValueError("Knowledge-Graph-JSON hat ein unbekanntes Format.")
    if not isinstance(parsed.get("entities"), list) or not isinstance(parsed.get("relations"), list):
        raise ValueError("Knowledge-Graph-JSON hat ungültige Entity- oder Relations-Listen.")
    entities = parsed["entities"]
    relations = parsed["relations"]
    if len(entities) > _MAX_ENTITIES or len(relations) > _MAX_RELATIONS:
        raise ValueError("Knowledge-Graph-JSON überschreitet die zulässige Größe.")
    entity_ids: set[str] = set()
    relation_ids: set[str] = set()
    for row in entities:
        if not isinstance(row, dict):
            raise ValueError("Knowledge-Graph-JSON enthält eine ungültige Entity.")
        identifier = _identifier(row.get("id"))
        _type(row.get("entity_type"), "Entity-Typ")
        _clean_text(row.get("name"), "Entity-Name", required=True, limit=300)
        _clean_text(row.get("description"), "Entity-Beschreibung")
        _sources(row.get("sources"), preserve_recorded_at=True, preserve_state=True)
        if identifier in entity_ids:
            raise ValueError(f"Knowledge-Graph-JSON enthält eine doppelte Entity-ID: {identifier}.")
        entity_ids.add(identifier)
    for row in relations:
        if not isinstance(row, dict):
            raise ValueError("Knowledge-Graph-JSON enthält eine ungültige Relation.")
        identifier = _identifier(row.get("id"), "Relations-ID")
        _type(row.get("relation_type"), "Relation-Typ")
        _clean_text(row.get("description"), "Relations-Beschreibung")
        _sources(row.get("sources"), preserve_recorded_at=True, preserve_state=True)
        if identifier in relation_ids:
            raise ValueError(f"Knowledge-Graph-JSON enthält eine doppelte Relations-ID: {identifier}.")
        relation_ids.add(identifier)
        if row.get("source_id") not in entity_ids or row.get("target_id") not in entity_ids:
            raise ValueError(f"Knowledge-Graph-JSON enthält eine Relation mit fehlendem Endpoint: {identifier}.")
    return parsed


def _write_unlocked(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.parent.resolve().is_relative_to(path.parents[1].resolve()):
        raise ValueError("Knowledge-Graph-Pfad verlässt den Workspace.")
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > _MAX_FILE_BYTES:
        raise ValueError(f"Knowledge-Graph-Datei überschreitet {_MAX_FILE_BYTES} Bytes.")
    fd, temporary = tempfile.mkstemp(prefix=".knowledge-graph.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(encoded.decode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def read_graph(root: Path | str) -> dict[str, Any]:
    path = _path(root)
    with _LOCK:
        return _read_unlocked(path)


def _source_identity(row: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(row.get(field, "")) for field in (
        "kind", "ref", "version", "locator", "content_sha256", "excerpt",
    ))


def _merge_sources(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = list(existing)
    indexes = {
        _source_identity(row): index
        for index, row in enumerate(merged) if isinstance(row, dict)
    }
    for source in incoming:
        key = _source_identity(source)
        if key not in indexes:
            indexes[key] = len(merged)
            merged.append(source)
        else:
            index = indexes[key]
            previous = merged[index]
            combined = dict(previous)
            for field in ("label", "excerpt"):
                if source.get(field) and len(source[field]) > len(str(combined.get(field, ""))):
                    combined[field] = source[field]
            if not combined.get("recorded_at"):
                combined["recorded_at"] = source["recorded_at"]
            combined["status"] = previous.get("status", "active")
            for field in ("invalidated_at", "invalidation_reason"):
                if previous.get(field):
                    combined[field] = previous[field]
            merged[index] = combined
    if len(merged) > _MAX_SOURCES:
        raise ValueError(f"Quellenlimit von {_MAX_SOURCES} pro Datensatz überschritten.")
    return merged


def upsert_entity(
    root: Path | str, *, entity_id: str, entity_type: str, name: str,
    description: str = "", sources: object,
) -> dict[str, Any]:
    identifier = _identifier(entity_id)
    kind = _type(entity_type, "Entity-Typ")
    label = _clean_text(name, "Entity-Name", required=True, limit=300)
    detail = _clean_text(description, "Beschreibung")
    provenance = _sources(sources)
    path = _path(root)
    with _LOCK:
        graph = _read_unlocked(path)
        rows = graph["entities"]
        existing = next((row for row in rows if isinstance(row, dict) and row.get("id") == identifier), None)
        if existing is None and len(rows) >= _MAX_ENTITIES:
            raise ValueError("Knowledge Graph hat das Entity-Limit erreicht.")
        row = {
            "id": identifier, "entity_type": kind, "name": label,
            "description": detail,
            "sources": _merge_sources(existing.get("sources", []) if existing else [], provenance),
            "updated_at": time.time(),
        }
        if existing is None:
            rows.append(row)
        else:
            rows[rows.index(existing)] = row
        graph["updated_at"] = row["updated_at"]
        _write_unlocked(path, graph)
        return dict(row)


def upsert_relation(
    root: Path | str, *, relation_id: str, source_id: str, relation_type: str,
    target_id: str, description: str = "", sources: object,
) -> dict[str, Any]:
    identifier = _identifier(relation_id, "Relations-ID")
    from_id = _identifier(source_id, "Quell-Entity-ID")
    to_id = _identifier(target_id, "Ziel-Entity-ID")
    kind = _type(relation_type, "Relation-Typ")
    detail = _clean_text(description, "Beschreibung")
    provenance = _sources(sources)
    path = _path(root)
    with _LOCK:
        graph = _read_unlocked(path)
        entity_ids = {row.get("id") for row in graph["entities"] if isinstance(row, dict)}
        if from_id not in entity_ids or to_id not in entity_ids:
            raise ValueError("Relation endpoint fehlt: Quell- und Ziel-Entity müssen zuerst angelegt werden.")
        rows = graph["relations"]
        existing = next((row for row in rows if isinstance(row, dict) and row.get("id") == identifier), None)
        if existing is None and len(rows) >= _MAX_RELATIONS:
            raise ValueError("Knowledge Graph hat das Relations-Limit erreicht.")
        row = {
            "id": identifier, "source_id": from_id, "relation_type": kind,
            "target_id": to_id, "description": detail,
            "sources": _merge_sources(existing.get("sources", []) if existing else [], provenance),
            "updated_at": time.time(),
        }
        if existing is None:
            rows.append(row)
        else:
            rows[rows.index(existing)] = row
        graph["updated_at"] = row["updated_at"]
        _write_unlocked(path, graph)
        return dict(row)


def invalidate_source(
    root: Path | str, *, source_ref: str, reason: str,
    entity_id: str = "", relation_id: str = "", source_kind: str = "",
    source_version: str = "", source_locator: str = "",
    source_content_sha256: str = "",
) -> dict[str, Any]:
    """Mark one exact piece of evidence inactive while retaining its audit trail."""
    if bool(entity_id) == bool(relation_id):
        raise ValueError("Genau eine Entity-ID oder Relations-ID muss angegeben werden.")
    reference = _clean_text(source_ref, "Quellenreferenz", required=True, limit=2000)
    explanation = _clean_text(reason, "Invalidierungsgrund", required=True, limit=1000)
    kind = _clean_text(source_kind, "Quellentyp", limit=40).casefold()
    version = _clean_text(source_version, "Quellenversion", limit=500)
    locator = _clean_text(source_locator, "Quellenfundstelle", limit=500)
    digest = _clean_text(source_content_sha256, "Quellen-Hash", limit=64).casefold()
    if digest and not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Quellen-Hash muss ein SHA-256-Hash mit 64 Hex-Zeichen sein.")
    identifier = _identifier(entity_id if entity_id else relation_id)
    path = _path(root)
    with _LOCK:
        graph = _read_unlocked(path)
        group = "entities" if entity_id else "relations"
        row = next((item for item in graph[group] if item.get("id") == identifier), None)
        if row is None:
            raise ValueError("Knowledge-Graph-Datensatz wurde nicht gefunden.")
        matches = [source for source in row.get("sources", [])
                   if source.get("ref") == reference
                   and (not kind or source.get("kind") == kind)
                   and (not version or source.get("version", "") == version)
                   and (not locator or source.get("locator", "") == locator)
                   and (not digest or source.get("content_sha256", "") == digest)]
        if not matches:
            raise ValueError("Keine passende Quelle an diesem Datensatz gefunden.")
        if len(matches) != 1:
            raise ValueError("Quellenauswahl ist mehrdeutig; gib Version, Fundstelle oder SHA-256 an.")
        source = matches[0]
        if source.get("status", "active") == "invalidated":
            return {"id": identifier, "source": dict(source), "changed": False}
        source["status"] = "invalidated"
        source["invalidated_at"] = time.time()
        source["invalidation_reason"] = explanation
        row["updated_at"] = source["invalidated_at"]
        graph["updated_at"] = source["invalidated_at"]
        _write_unlocked(path, graph)
        return {"id": identifier, "source": dict(source), "changed": True}


def search_graph(root: Path | str, query: str = "", limit: int = 100) -> dict[str, Any]:
    graph = read_graph(root)
    try:
        cap = max(1, min(int(limit), 500))
    except (TypeError, ValueError, OverflowError):
        cap = 100
    needle = str(query or "").strip().casefold()
    entities = [
        {**row, "sources": [source for source in row["sources"] if source.get("status", "active") == "active"]}
        for row in graph["entities"]
        if any(source.get("status", "active") == "active" for source in row["sources"])
    ]
    relations = [
        {**row, "sources": [source for source in row["sources"] if source.get("status", "active") == "active"]}
        for row in graph["relations"]
        if any(source.get("status", "active") == "active" for source in row["sources"])
    ]
    if needle:
        entities = [row for row in entities if needle in json.dumps(row, ensure_ascii=False, default=str).casefold()]
        relations = [row for row in relations if needle in json.dumps(row, ensure_ascii=False, default=str).casefold()]
    return {
        "schema_version": graph["schema_version"],
        "updated_at": graph.get("updated_at", 0),
        "total_entities": len(graph["entities"]),
        "total_relations": len(graph["relations"]),
        "entities": entities[:cap],
        "relations": relations[:cap],
        "truncated": len(entities) > cap or len(relations) > cap,
    }


def traverse_graph(
    root: Path | str, *, entity_id: str = "", query: str = "",
    depth: int = 2, direction: str = "both", limit: int = 100,
) -> dict[str, Any]:
    """Return a bounded BFS neighborhood with only currently supported evidence."""
    if bool(entity_id) == bool(query):
        raise ValueError("Genau eine Start-Entity-ID oder Suchanfrage ist erforderlich.")
    if type(depth) is not int or not 1 <= depth <= 5:
        raise ValueError("depth muss eine ganze Zahl zwischen 1 und 5 sein.")
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("limit muss eine ganze Zahl zwischen 1 und 500 sein.")
    selected_direction = str(direction or "both").strip().casefold()
    if selected_direction not in {"out", "in", "both"}:
        raise ValueError("direction muss out, in oder both sein.")
    needle = _clean_text(
        query, "Suchanfrage", required=bool(query), limit=500,
    ).casefold()
    requested_id = _identifier(entity_id, "Start-Entity-ID") if entity_id else ""

    graph = read_graph(root)
    entities: dict[str, dict[str, Any]] = {}
    for row in graph["entities"]:
        active_sources = [
            source for source in row["sources"]
            if source.get("status", "active") == "active"
        ]
        if active_sources:
            entities[row["id"]] = {**row, "sources": active_sources}

    relations: list[dict[str, Any]] = []
    for row in graph["relations"]:
        active_sources = [
            source for source in row["sources"]
            if source.get("status", "active") == "active"
        ]
        if active_sources and row["source_id"] in entities and row["target_id"] in entities:
            relations.append({**row, "sources": active_sources})
    relations.sort(key=lambda row: (
        row["relation_type"], row["source_id"], row["target_id"], row["id"],
    ))
    adjacency: dict[str, list[tuple[dict[str, Any], str, str]]] = {}
    for relation in relations:
        if selected_direction in {"out", "both"}:
            adjacency.setdefault(relation["source_id"], []).append(
                (relation, relation["target_id"], "outgoing"),
            )
        if selected_direction in {"in", "both"}:
            adjacency.setdefault(relation["target_id"], []).append(
                (relation, relation["source_id"], "incoming"),
            )

    seed_ids: list[str] = []
    seed_overflow = False
    if requested_id:
        if requested_id not in entities:
            raise ValueError("Start-Entity wurde nicht gefunden oder hat keine aktive Quelle.")
        seed_ids = [requested_id]
    else:
        entity_matches = [
            entity_id for entity_id, row in entities.items()
            if needle in json.dumps(row, ensure_ascii=False, default=str).casefold()
        ]
        relation_matches = [
            row for row in relations
            if needle in json.dumps(row, ensure_ascii=False, default=str).casefold()
        ]
        seed_ids = list(entity_matches)
        for relation in relation_matches:
            for endpoint in (relation["source_id"], relation["target_id"]):
                if endpoint not in seed_ids:
                    seed_ids.append(endpoint)
        seed_overflow = len(seed_ids) > limit
        seed_ids = seed_ids[:limit]

    visited: dict[str, dict[str, Any]] = {}
    queue: list[str] = []
    truncated = seed_overflow
    for seed in seed_ids:
        if seed in visited:
            continue
        if len(visited) >= limit:
            truncated = True
            break
        visited[seed] = {**entities[seed], "distance": 0, "via_relation_ids": []}
        queue.append(seed)

    found_relations: dict[str, dict[str, Any]] = {}
    cursor = 0
    while cursor < len(queue):
        current_id = queue[cursor]
        cursor += 1
        current = visited[current_id]
        distance = current["distance"]
        if distance >= depth:
            continue
        for relation, neighbor_id, step_direction in adjacency.get(current_id, []):
            if relation["id"] not in found_relations:
                if len(found_relations) >= limit:
                    truncated = True
                    continue
                found_relations[relation["id"]] = {
                    **relation,
                    "distance": distance + 1,
                    "traversal_direction": step_direction,
                }
            if neighbor_id not in visited:
                if len(visited) >= limit:
                    truncated = True
                    continue
                visited[neighbor_id] = {
                    **entities[neighbor_id],
                    "distance": distance + 1,
                    "via_relation_ids": current["via_relation_ids"] + [relation["id"]],
                }
                queue.append(neighbor_id)

    return {
        "schema_version": graph["schema_version"],
        "query": needle,
        "direction": selected_direction,
        "depth": depth,
        "seed_ids": seed_ids,
        "entities": list(visited.values()),
        "relations": list(found_relations.values()),
        "truncated": truncated,
    }
