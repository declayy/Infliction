"""Auto-Memory — persistente Projektanweisungen analog AGENTS.md/CLAUDE.md.

Infliction liest ``<Projekt>/.infliction/memory.md`` bei jedem Lauf als
Systemkontext. Der Agent kann den Speicher ueber ``memory_tool`` ergaenzen,
aber nur innerhalb von ``.infliction/`` — nie anderswo im Projekt. Damit
bleiben Regeln ueber Sitzungen erhalten, ohne die Sandbox zu verlassen.
"""
from __future__ import annotations

import os
import re
import math
import json
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from datetime import date
from typing import Any

MEMORY_REL = Path(".infliction") / "memory.md"
RUN_HISTORY_REL = Path(".infliction") / "run-history.md"
MAX_MEMORY_CHARS = 12_000
MAX_ENTRY_CHARS = 4_000
MAX_MEMORY_SEARCH_CHARS = 12_000
MAX_MEMORY_SEARCH_ENTRY_CHARS = 4_000
MAX_MEMORY_CONSOLIDATION_ENTRIES = 250
MAX_MEMORY_CONSOLIDATION_RESULTS = 20
HEADER = "# Infliction Projektgedächtnis\n\n"
_MEMORY_WRITE_LOCK = threading.RLock()
_MEMORY_QUERY_STOPWORDS = frozenset({
    "aber", "als", "am", "an", "auch", "auf", "aus", "bei", "bin", "bis",
    "das", "dass", "dem", "den", "der", "des", "die", "dies", "doch", "du",
    "ein", "eine", "einem", "einen", "einer", "eines", "er", "es", "etwas",
    "für", "gemacht", "gesagt", "hat", "hatte", "haben", "hier", "ich", "im", "in", "ist", "kann",
    "können", "man", "mit", "nach", "noch", "oder", "sein", "sich", "sie", "sind",
    "so", "über", "um", "und", "uns", "was", "wie", "wieder", "wir", "wird",
    "wo", "zu", "the", "a", "an", "and", "are", "as", "at", "be", "by", "for",
    "done", "from", "has", "have", "how", "i", "in", "is", "it", "of", "on", "or", "said", "that",
    "the", "this", "to", "was", "we", "were", "what", "when", "where", "which",
    "who", "will", "with", "you",
})


def _read_memory_source(root: Path | str) -> str:
    try:
        return memory_path(root).read_text(encoding="utf-8")
    except OSError:
        return ""


def _bounded_memory_text(text: str) -> str:
    if len(text) <= MAX_MEMORY_CHARS:
        return text
    blocks = re.split(r"(?m)(?=^- \d{4}-\d{2}-\d{2}:)", text)
    dated = len(blocks) > 1
    if not dated:
        marker = "\n\n[Ältere Gedächtnisinhalte gekürzt]\n\n"
        tail_budget = MAX_MEMORY_CHARS - len(marker) - MAX_MEMORY_CHARS // 3
        return text[:MAX_MEMORY_CHARS // 3] + marker + text[-tail_budget:]

    prefix = blocks[0]
    remaining = MAX_MEMORY_CHARS - len(prefix) - 48
    kept: list[str] = []
    for block in reversed(blocks[1:]):
        if len(block) <= remaining:
            kept.insert(0, block)
            remaining -= len(block)
            continue
        if not kept and remaining > 100:
            marker = "\n...[Eintrag gekürzt]...\n"
            available = max(0, remaining - len(marker))
            head = max(40, available // 2)
            tail = max(0, available - head)
            kept.insert(0, block[:head] + marker + (block[-tail:] if tail else ""))
        break
    omitted = "\n[Ältere Gedächtniseinträge ausgelassen]\n"
    result = prefix + omitted + "".join(kept)
    return result[-MAX_MEMORY_CHARS:] if len(result) > MAX_MEMORY_CHARS else result


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _dated_entry_bodies(text: str) -> list[str]:
    return [
        re.sub(r"^- \d{4}-\d{2}-\d{2}:\s*", "", block.strip(), count=1)
        for block in re.split(r"(?m)(?=^- \d{4}-\d{2}-\d{2}:)", str(text or ""))
        if re.match(r"^- \d{4}-\d{2}-\d{2}:", block.strip())
    ]


def _memory_entry_identity(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join(normalized.split())


def _memory_entry_records(text: str) -> list[tuple[int, int, str, str]]:
    markers = list(re.finditer(r"(?m)^- (\d{4}-\d{2}-\d{2}):\s*", text))
    records = []
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        body = text[marker.end():end].strip()
        records.append((marker.start(), end, marker.group(1), body))
    return records


_MEMORY_META_RE = re.compile(r"\n<!-- infliction-memory-meta:(\{[^\n]*\}) -->\s*$")


def _memory_body_metadata(body: str) -> tuple[str, dict[str, str]]:
    raw = str(body or "").strip()
    match = _MEMORY_META_RE.search(raw)
    if not match:
        return raw, {}
    try:
        value = json.loads(match.group(1))
    except (TypeError, ValueError):
        return raw, {}
    if not isinstance(value, dict) or any(
        key not in {"source", "version", "locator", "valid_until"}
        or not isinstance(item, str) or len(item) > 500
        for key, item in value.items()
    ):
        return raw, {}
    if value.get("valid_until"):
        try:
            date.fromisoformat(value["valid_until"])
        except ValueError:
            return raw, {}
    return raw[:match.start()].strip(), value


def _metadata_is_expired(metadata: dict[str, str]) -> bool:
    value = metadata.get("valid_until", "")
    if not value:
        return False
    try:
        return date.fromisoformat(value) < date.today()
    except (TypeError, ValueError):
        return False


def _metadata_display(metadata: dict[str, str], *, expired: bool = False) -> str:
    labels = []
    for key, label in (("source", "Quelle"), ("version", "Version"), ("locator", "Fundstelle"), ("valid_until", "gültig bis")):
        if metadata.get(key):
            labels.append(f"{label}: {metadata[key]}")
    if not labels:
        return ""
    if expired:
        labels.insert(0, "ABGELAUFEN")
    return "[Angegebene Quelle; " + "; ".join(labels) + "]"


def _metadata_suffix(metadata: dict[str, str]) -> str:
    if not metadata:
        return ""
    payload = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"\n<!-- infliction-memory-meta:{payload} -->"


def _matching_memory_entries(records: list[tuple[int, int, str, str]], target: str):
    target = str(target or "").strip()
    return [
        record for record in records
        if target in {
            record[3], f"{record[2]}: {record[3]}", f"- {record[2]}: {record[3]}",
            _memory_body_metadata(record[3])[0],
            f"{record[2]}: {_memory_body_metadata(record[3])[0]}",
            f"- {record[2]}: {_memory_body_metadata(record[3])[0]}",
        }
    ]


def edit_memory_entry(
    root: Path | str, current_entry: str, replacement: str,
) -> tuple[bool, str]:
    """Edit one exact dated entry; preserve its date and reject ambiguous matches."""
    current = str(current_entry or "").strip()
    updated = str(replacement or "").strip()[:MAX_ENTRY_CHARS]
    if not current or not updated:
        return False, "Alter und neuer Gedächtniseintrag müssen angegeben werden."
    if re.search(r"(?m)^- \d{4}-\d{2}-\d{2}:", updated):
        return False, "Ein Eintrag darf keine eigene datierte Eintragszeile enthalten."
    path = memory_path(root)
    try:
        with _MEMORY_WRITE_LOCK:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            records = _memory_entry_records(text)
            matches = _matching_memory_entries(records, current)
            if len(matches) != 1:
                if len(matches) > 1:
                    return False, "Eintrag ist mehrdeutig; gib die Datumszeile mit an."
                return False, "Kein exakt passender datierter Gedächtniseintrag gefunden."
            selected = matches[0]
            _, metadata = _memory_body_metadata(selected[3])
            if any(
                record != selected
                and _memory_body_metadata(record[3]) == (updated, metadata)
                for record in records
            ):
                return False, "Der neue Eintrag existiert bereits."
            start, end, date, _ = selected
            newline = "\n" if text[start:end].endswith("\n") else ""
            changed = text[:start] + f"- {date}: {updated}{_metadata_suffix(metadata)}{newline}" + text[end:]
            _atomic_write_text(path, changed)
    except OSError as exc:
        return False, f"Gedächtniseintrag konnte nicht geändert werden: {type(exc).__name__}: {exc}"
    return True, "Gedächtniseintrag geändert."


def delete_memory_entry(root: Path | str, entry: str) -> tuple[bool, str]:
    """Delete one exact dated entry; never guess when duplicate bodies exist."""
    target = str(entry or "").strip()
    if not target:
        return False, "Der vollständige Eintragstext ist erforderlich."
    path = memory_path(root)
    try:
        with _MEMORY_WRITE_LOCK:
            if not path.is_file():
                return False, "Kein exakt passender datierter Gedächtniseintrag gefunden."
            text = path.read_text(encoding="utf-8")
            records = _memory_entry_records(text)
            matches = _matching_memory_entries(records, target)
            if len(matches) != 1:
                if len(matches) > 1:
                    return False, "Eintrag ist mehrdeutig; gib die Datumszeile mit an."
                return False, "Kein exakt passender datierter Gedächtniseintrag gefunden."
            start, end, _, _ = matches[0]
            _atomic_write_text(path, text[:start] + text[end:])
    except OSError as exc:
        return False, f"Gedächtniseintrag konnte nicht gelöscht werden: {type(exc).__name__}: {exc}"
    return True, "Gedächtniseintrag gelöscht."


def memory_path(root: Path | str) -> Path:
    return Path(root) / MEMORY_REL


def load_memory(root: Path | str) -> str:
    return _bounded_memory_text(_read_memory_source(root))


def read_memory_page(
    root: Path | str, *, offset: int = 0, limit: int = 3500,
) -> dict[str, Any]:
    """Read a bounded raw-memory page with an explicit continuation cursor."""
    try:
        start = max(0, int(offset))
    except (TypeError, ValueError, OverflowError):
        start = 0
    try:
        page_size = max(1, min(int(limit), 3500))
    except (TypeError, ValueError, OverflowError):
        page_size = 3500
    text = _read_memory_source(root)
    content = text[start:start + page_size]
    end = start + len(content)
    return {
        "text": content,
        "offset": start,
        "total_chars": len(text),
        "next_offset": end if end < len(text) else None,
        "more": end < len(text),
    }


def memory_context(root: Path | str) -> str:
    """Bounded Kontext fuer den System-Prompt; leere Datei -> leerer String."""
    text = load_memory(root).strip()
    return text if text else ""


def _memory_instructions_only(text: str) -> str:
    blocks = re.split(r"(?m)(?=^- \d{4}-\d{2}-\d{2}:)", str(text or ""))
    kept = []
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        dated = re.match(r"^- (\d{4}-\d{2}-\d{2}):\s*(.*)$", block, re.DOTALL)
        if dated:
            body, metadata = _memory_body_metadata(dated.group(2))
            if _metadata_is_expired(metadata):
                continue
            if re.match(r"Auftrag:", body, re.IGNORECASE):
                continue
            source_note = _metadata_display(metadata)
            block = f"- {dated.group(1)}: {body}" + (f"\n  {source_note}" if source_note else "")
        kept.append(block)
    return _bounded_memory_text("\n\n".join(kept))


def memory_prompt_context(root: Path | str) -> str:
    """Nutzerregeln fuer den Agenten ohne automatisch gespeicherte Laufaufgaben."""
    return _memory_instructions_only(_read_memory_source(root))


def append_memory(
    root: Path | str, entry: str, *, source: str = "", version: str = "",
    locator: str = "", valid_until: str = "",
) -> tuple[bool, str]:
    clean = str(entry or "").strip()
    if not clean:
        return False, "Gedächtniseintrag darf nicht leer sein."
    clean = clean[:MAX_ENTRY_CHARS]
    metadata = {}
    for key, value in (("source", source), ("version", version), ("locator", locator)):
        value = str(value or "").strip()
        if value:
            metadata[key] = value[:500]
    valid_until = str(valid_until or "").strip()
    if valid_until:
        try:
            if date.fromisoformat(valid_until).isoformat() != valid_until:
                raise ValueError
        except (TypeError, ValueError):
            return False, "valid_until muss ein gültiges Datum im Format YYYY-MM-DD sein."
        metadata["valid_until"] = valid_until
    path = memory_path(root)
    try:
        with _MEMORY_WRITE_LOCK:
            existing = path.read_text(encoding="utf-8") if path.is_file() else ""
            if not existing.strip():
                existing = HEADER
            identity = _memory_entry_identity(clean)
            identities = set()
            for body in _dated_entry_bodies(existing):
                old_text, old_metadata = _memory_body_metadata(body)
                identities.add((
                    _memory_entry_identity(old_text),
                    json.dumps(old_metadata, ensure_ascii=False, sort_keys=True),
                ))
            if (identity, json.dumps(metadata, ensure_ascii=False, sort_keys=True)) in identities:
                return True, "Eintrag existiert bereits; nichts geaendert."
            line = f"\n- {time.strftime('%Y-%m-%d')}: {clean}{_metadata_suffix(metadata)}\n"
            _atomic_write_text(path, existing.rstrip() + line)
    except OSError as exc:
        return False, f"Memory-Schreiben fehlgeschlagen: {type(exc).__name__}: {exc}"
    return True, f"Gedächtniseintrag gespeichert ({len(clean)} Zeichen)."


def append_run_note(root: Path | str, entry: str) -> tuple[bool, str]:
    clean = str(entry or "").strip()[:MAX_ENTRY_CHARS]
    if not clean:
        return False, "Laufnotiz darf nicht leer sein."
    path = Path(root) / RUN_HISTORY_REL
    try:
        with _MEMORY_WRITE_LOCK:
            existing = path.read_text(encoding="utf-8") if path.is_file() else "# Infliction Laufhistorie\n\n"
            if clean in _dated_entry_bodies(existing):
                return True, "Laufnotiz existiert bereits; nichts geaendert."
            _atomic_write_text(
                path, existing.rstrip() + f"\n\n- {time.strftime('%Y-%m-%d')}: {clean}\n",
            )
    except OSError as exc:
        return False, f"Laufnotiz-Schreiben fehlgeschlagen: {type(exc).__name__}: {exc}"
    return True, f"Laufnotiz gespeichert ({len(clean)} Zeichen)."


def search_run_history(
    root: Path | str, query: str = "", limit: int = 10,
) -> list[str]:
    """Search prior run summaries; results are explicitly unverified notes."""
    try:
        text = (Path(root) / RUN_HISTORY_REL).read_text(encoding="utf-8")
    except OSError:
        return []
    blocks = re.split(r"(?m)(?=^- \d{4}-\d{2}-\d{2}:)", text)
    needle = str(query or "").strip().casefold()
    matches = [
        block.strip() for block in blocks
        if re.match(r"^- \d{4}-\d{2}-\d{2}:", block.strip())
        and (not needle or needle in block.casefold())
    ]
    cap = max(1, min(int(limit or 10), 50))
    return [
        "[UNGEPRÜFTE LAUFNOTIZ — vor Nutzung aktuellen Projektzustand prüfen]\n"
        + block[:MAX_ENTRY_CHARS]
        for block in reversed(matches[-cap:])
    ]


def replace_memory(root: Path | str, text: str) -> tuple[bool, str]:
    clean = str(text or "").strip()
    if not clean:
        return False, "Memory-Inhalt darf nicht leer sein."
    path = memory_path(root)
    try:
        with _MEMORY_WRITE_LOCK:
            _atomic_write_text(path, clean[:MAX_MEMORY_CHARS] + "\n")
    except OSError as exc:
        return False, f"Memory-Schreiben fehlgeschlagen: {type(exc).__name__}: {exc}"
    return True, "Projektgedächtnis ersetzt."


def _memory_search_excerpt(display: str, terms: list[str]) -> str:
    """Bound a search hit while retaining a useful window around matched terms."""
    if len(display) <= MAX_MEMORY_SEARCH_ENTRY_CHARS:
        return display

    folded = display.casefold()
    positions = [folded.find(term) for term in dict.fromkeys(terms) if term and folded.find(term) >= 0]
    if not positions:
        return display[:MAX_MEMORY_SEARCH_ENTRY_CHARS - 16] + "\n[… gekürzt …]"

    # Keep the dated heading with the first useful match where possible.
    date_match = re.match(r"^- \d{4}-\d{2}-\d{2}:\s*", display)
    head_end = date_match.end() if date_match else 0
    first = min(positions)
    last = max(positions)
    if last - first < MAX_MEMORY_SEARCH_ENTRY_CHARS - 160:
        start = max(0, min(first - 900, len(display) - MAX_MEMORY_SEARCH_ENTRY_CHARS + 32))
        if head_end and first - start > MAX_MEMORY_SEARCH_ENTRY_CHARS - head_end - 64:
            start = max(head_end, first - (MAX_MEMORY_SEARCH_ENTRY_CHARS - head_end - 64))
        end = min(len(display), start + MAX_MEMORY_SEARCH_ENTRY_CHARS - 32)
        if last >= end:
            start = max(0, last - (MAX_MEMORY_SEARCH_ENTRY_CHARS - head_end - 64) + 1)
            end = min(len(display), start + MAX_MEMORY_SEARCH_ENTRY_CHARS - 32)
        excerpt = display[start:end]
        if head_end and start > head_end:
            excerpt = display[:head_end] + "[… gekürzt …]\n" + excerpt
        elif start:
            excerpt = "[… gekürzt …]\n" + excerpt
        if end < len(display):
            excerpt += "\n[… gekürzt …]"
        return excerpt[:MAX_MEMORY_SEARCH_ENTRY_CHARS]

    # Terms far apart: return separate windows, prioritizing the date and matches.
    windows: list[str] = []
    budget = MAX_MEMORY_SEARCH_ENTRY_CHARS - 48
    per_window = max(240, budget // min(len(positions), 3))
    for position in positions[:3]:
        start = max(head_end if not windows else 0, position - per_window // 3)
        end = min(len(display), start + per_window)
        if position >= end:
            start = max(0, position - per_window + 1)
            end = min(len(display), start + per_window)
        part = display[start:end]
        if start:
            part = "[… gekürzt …]" + part
        if end < len(display):
            part += "[… gekürzt …]"
        windows.append(part)
    return "\n".join(windows)[:MAX_MEMORY_SEARCH_ENTRY_CHARS]


def _bounded_memory_search_results(displays: list[str], terms: list[str]) -> list[str]:
    results: list[str] = []
    total_chars = 0
    for display in displays:
        excerpt = _memory_search_excerpt(display, terms)
        separator_size = 1 if results else 0
        remaining = MAX_MEMORY_SEARCH_CHARS - total_chars - separator_size
        if remaining <= 0:
            break
        if len(excerpt) > remaining:
            if results:
                break
            excerpt = excerpt[:remaining]
        results.append(excerpt)
        total_chars += len(excerpt) + separator_size
    return results


def memory_consolidation_candidates(
    root: Path | str, *, limit: int = MAX_MEMORY_CONSOLIDATION_RESULTS,
) -> dict[str, Any]:
    """Return conservative lexical overlap candidates without changing memory."""
    text = _read_memory_source(root)
    records = _memory_entry_records(text)
    total_entries = len(records)
    selected = records[-MAX_MEMORY_CONSOLIDATION_ENTRIES:]
    token_sets: list[set[str]] = []
    for _, _, _, body in selected:
        tokens = {
            token for token in re.findall(r"[\w-]{3,}", body.casefold(), flags=re.UNICODE)
            if token not in _MEMORY_QUERY_STOPWORDS
        }
        token_sets.append(tokens)

    polarity = {"nicht", "kein", "keine", "keinen", "ohne", "not", "no", "never", "false", "disabled"}
    numbers = re.compile(r"\b\d+(?:[.,]\d+)?\b")
    candidates = []
    for left_index, left_tokens in enumerate(token_sets):
        if len(left_tokens) < 4:
            continue
        for right_index in range(left_index + 1, len(token_sets)):
            right_tokens = token_sets[right_index]
            if len(right_tokens) < 4:
                continue
            shared = left_tokens & right_tokens
            if len(shared) < 3:
                continue
            similarity = len(shared) / len(left_tokens | right_tokens)
            containment = len(shared) / min(len(left_tokens), len(right_tokens))
            if max(similarity, containment * 0.9) < 0.65:
                continue

            left_record = selected[left_index]
            right_record = selected[right_index]
            left_body, right_body = left_record[3], right_record[3]
            conflicts = []
            left_numbers = set(numbers.findall(left_body))
            right_numbers = set(numbers.findall(right_body))
            if left_numbers and right_numbers and left_numbers != right_numbers:
                conflicts.append("unterschiedliche Zahlen")
            left_polarity = left_tokens & polarity
            right_polarity = right_tokens & polarity
            if bool(left_polarity) != bool(right_polarity):
                conflicts.append("unterschiedliche Verneinung")
            candidates.append({
                "similarity": round(max(similarity, containment * 0.9), 3),
                "possible_conflict": bool(conflicts),
                "conflicts": conflicts,
                "left": {"date": left_record[2], "text": left_body},
                "right": {"date": right_record[2], "text": right_body},
            })
    candidates.sort(key=lambda item: item["similarity"], reverse=True)
    try:
        result_limit = max(0, min(int(limit), MAX_MEMORY_CONSOLIDATION_RESULTS))
    except (TypeError, ValueError, OverflowError):
        result_limit = MAX_MEMORY_CONSOLIDATION_RESULTS
    return {
        "candidates": candidates[:result_limit],
        "total_entries": total_entries,
        "scanned_entries": len(selected),
        "scan_complete": len(selected) == total_entries,
    }


def search_memory(root: Path | str, query: str, *, include_expired: bool = False) -> list[str]:
    text = _read_memory_source(root)
    dated_records = _memory_entry_records(text)
    if dated_records:
        documents = []
        for _, _, date, raw_body in dated_records:
            body, metadata = _memory_body_metadata(raw_body)
            expired = _metadata_is_expired(metadata)
            if expired and not include_expired:
                continue
            source_note = _metadata_display(metadata, expired=expired)
            searchable = body + (f"\n{source_note}" if source_note else "")
            documents.append((f"- {date}: {searchable}", searchable))
    else:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        documents = [(line, line) for line in lines]

    if not documents:
        return []
    terms = re.findall(r"\w+", str(query or "").casefold(), flags=re.UNICODE)
    if not terms:
        return _bounded_memory_search_results(
            [display for display, _ in reversed(documents[-20:])], terms,
        )
    search_terms = [term for term in terms if term not in _MEMORY_QUERY_STOPWORDS]
    if not search_terms:
        search_terms = terms

    tokenized = [re.findall(r"\w+", body.casefold(), flags=re.UNICODE) for _, body in documents]
    unique_terms = list(dict.fromkeys(search_terms))
    document_frequency = {
        term: sum(1 for tokens in tokenized if term in set(tokens))
        for term in unique_terms
    }
    average_length = max(1.0, sum(len(tokens) for tokens in tokenized) / len(tokenized))
    ranked: list[tuple[float, str, int, str]] = []
    for index, ((display, _), tokens) in enumerate(zip(documents, tokenized)):
        frequencies: dict[str, int] = {}
        for token in tokens:
            if token in document_frequency:
                frequencies[token] = frequencies.get(token, 0) + 1
        if not frequencies:
            continue
        score = 0.0
        for term, frequency in frequencies.items():
            df = document_frequency[term]
            inverse_frequency = math.log(1.0 + (len(documents) - df + 0.5) / (df + 0.5))
            length_norm = 1.2 * (0.25 + 0.75 * len(tokens) / average_length)
            score += inverse_frequency * (frequency * 2.2) / (frequency + length_norm)
        if len(frequencies) == len(unique_terms):
            score += 1.0
        if len(unique_terms) <= len(tokens) and any(
            tokens[offset:offset + len(unique_terms)] == unique_terms
            for offset in range(len(tokens) - len(unique_terms) + 1)
        ):
            score += 2.0
        date_match = re.match(r"^- (\d{4}-\d{2}-\d{2}):", display)
        date_key = date_match.group(1) if date_match else ""
        ranked.append((score, date_key, index, display))
    ranked.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    return _bounded_memory_search_results([row[3] for row in ranked[:20]], unique_terms)


class MemoryIndex:
    """Kleiner thread-sicherer Cache fuer SVG-/Projektanweisungen."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[tuple[int, int, int], str]] = {}

    def get(self, root: Path | str) -> str:
        path = memory_path(root)
        key = str(Path(root).resolve())
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._cache.pop(key, None)
            return ""
        signature = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[0] == signature:
                return cached[1]
            text = _read_memory_source(root)
            self._cache[key] = (signature, text)
            return _bounded_memory_text(text)

    def get_for_prompt(self, root: Path | str) -> str:
        self.get(root)
        key = str(Path(root).resolve())
        with self._lock:
            cached = self._cache.get(key)
            if cached:
                return _memory_instructions_only(cached[1])
        return memory_prompt_context(root)


MEMORY_INDEX = MemoryIndex()
