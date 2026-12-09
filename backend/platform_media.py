"""Daten-, Dokument- und Medien-Adapter fuer Infliction.

Die Adapter melden nicht verfgbare Abhaengigkeiten ausdruecklich, statt
Ergebnisse zu erfinden. Lokal moegliche Operationen (CSV/JSON, SVG-Diagramme,
Markdown-Berichte, ffmpeg/PIL falls installiert) werden direkt ausgefuehrt.
"""
from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any

from platform_tools import MAX_RESULT, _fail, _ok, _rel, _run


def _rows_from(path: Path) -> tuple[list[str], list[list[str]]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.casefold() == ".json":
        data = json.loads(text)
        if isinstance(data, dict):
            for value in data.values():
                if isinstance(value, list):
                    data = value
                    break
        if not isinstance(data, list) or not data:
            raise ValueError("JSON enthaelt keine Liste mit Datensaetzen.")
        if isinstance(data[0], dict):
            header = list(data[0].keys())
            return header, [[str(row.get(k, "")) for k in header] for row in data[:20000]]
        return ["value"], [[str(item)] for item in data[:20000]]
    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if row]
    if not rows:
        raise ValueError("Leere CSV-Datei.")
    return rows[0], rows[1:]


def _render_document_lines(lines: Any, *, offset: int, limit: int) -> str:
    """Rendert strukturierte Dokumentzeilen mit einem reproduzierbaren Cursor."""
    cursor = max(0, int(offset or 0))
    content_limit = max(1, min(int(limit or 20_000), MAX_RESULT - 200)) - 150
    position = 0
    chunks: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        value = str(line) + "\n"
        end = position + len(value)
        if end <= cursor:
            position = end
            continue
        skip = max(0, cursor - position)
        available = content_limit - used
        if available <= 0:
            truncated = True
            break
        chunk = value[skip:skip + available]
        chunks.append(chunk)
        used += len(chunk)
        position = end
        if skip + len(chunk) < len(value):
            truncated = True
            break
    if truncated:
        next_offset = cursor + used
        chunks.append(f"\nAusgabe fortsetzen mit content_offset={next_offset}.")
    elif not chunks:
        return f"Keine weiteren Inhalte ab content_offset={cursor}."
    return "".join(chunks).rstrip()


def data_tool(
    ws: Any, *, action: str = "stats", path: str = "", output: str = "",
    column: str = "", value: str = "", title: str = "Bericht",
) -> tuple[bool, str]:
    """CSV/JSON lesen, filtern, transformieren, statistisch auswerten und visualisieren."""
    action = str(action or "stats").strip().casefold()
    try:
        if action in {"read", "preview"}:
            src = ws.resolve(path)
            header, rows = _rows_from(src)
            text = "\n".join([",".join(header), *( ",".join(r) for r in rows[:200] )])
            return _ok(f"{len(rows)} Zeilen, {len(header)} Spalten:\n{text[:MAX_RESULT]}")
        if action in {"stats", "summary"}:
            src = ws.resolve(path)
            header, rows = _rows_from(src)
            lines = [f"Zeilen: {len(rows)}", f"Spalten: {len(header)}"]
            for index, name in enumerate(header):
                numbers = []
                for row in rows:
                    if index < len(row):
                        try:
                            numbers.append(float(row[index]))
                        except ValueError:
                            pass
                if numbers:
                    lines.append(
                        f"- {name}: n={len(numbers)}, min={min(numbers):.4g}, "
                        f"max={max(numbers):.4g}, mean={statistics.fmean(numbers):.4g}, "
                        f"median={statistics.median(numbers):.4g}"
                    )
                else:
                    unique = len({row[index] for row in rows if index < len(row)})
                    lines.append(f"- {name}: kategorisch, {unique} verschiedene Werte")
            return _ok("\n".join(lines))
        if action in {"filter", "select"}:
            src = ws.resolve(path)
            header, rows = _rows_from(src)
            if column not in header:
                return _fail(f"Spalte '{column}' existiert nicht. Verfuegbar: {', '.join(header)}")
            idx = header.index(column)
            filtered = [r for r in rows if idx < len(r) and value.casefold() in r[idx].casefold()]
            if not output:
                return _ok(f"{len(filtered)} Treffer:\n" + "\n".join(",".join(r) for r in filtered[:200]))
            dst = ws.resolve(output)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.suffix.casefold() == ".json":
                dst.write_text(json.dumps([dict(zip(header, r)) for r in filtered],
                                          ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                with dst.open("w", newline="", encoding="utf-8") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(header)
                    writer.writerows(filtered)
            return _ok(f"{len(filtered)} Zeilen nach {_rel(ws, dst)} geschrieben.")
        if action in {"chart", "svg"}:
            src = ws.resolve(path)
            header, rows = _rows_from(src)
            idx = header.index(column) if column and column in header else 1 if len(header) > 1 else 0
            nums = []
            for row in rows[:200]:
                try:
                    nums.append(float(row[idx]))
                except (ValueError, IndexError):
                    pass
            if not nums:
                return _fail("Keine numerischen Werte fuer ein Diagramm gefunden.")
            low, high = min(nums), max(nums)
            span = high - low or 1.0
            width, height = 720, 260
            step = width / max(1, len(nums))
            points = " ".join(
                f"{i * step + step / 2:.1f},{height - 24 - (n - low) / span * (height - 50):.1f}"
                for i, n in enumerate(nums)
            )
            svg = (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
                f'viewBox="0 0 {width} {height}">'
                f'<rect width="100%" height="100%" fill="#140d1f"/>'
                f'<text x="16" y="24" fill="#d8b4fe" font-family="sans-serif">{html.escape(title[:80])}</text>'
                f'<polyline fill="none" stroke="#a855f7" stroke-width="2" points="{points}"/>'
                f'<text x="16" y="{height - 6}" fill="#a1a1aa" font-family="sans-serif">'
                f'min {low:.4g} / max {high:.4g} / n={len(nums)}</text></svg>'
            )
            if not output:
                return _ok(svg[:MAX_RESULT])
            dst = ws.resolve(output)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(svg, encoding="utf-8")
            return _ok(f"SVG-Diagramm geschrieben: {_rel(ws, dst)}")
        if action in {"report", "markdown"}:
            src = ws.resolve(path)
            header, rows = _rows_from(src)
            dst = ws.resolve(output or ".infliction/platform/report.md")
            dst.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"# {title[:120]}", "", f"Generiert: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                     "", f"Zeilen: {len(rows)}", "", "| " + " | ".join(header) + " |",
                     "| " + " | ".join("---" for _ in header) + " |"]
            lines += ["| " + " | ".join(c.replace("|", "\\|") for c in r[:len(header)]) + " |"
                      for r in rows[:500]]
            dst.write_text("\n".join(lines), encoding="utf-8")
            return _ok(f"Bericht geschrieben: {_rel(ws, dst)}")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Datenfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Daten-Aktion: {action}")


def document_tool(
    ws: Any, *, action: str = "read", path: str = "", output: str = "",
    content: str = "", fmt: str = "", page_start: int = 1,
    page_count: int = 10, page_offset: int = 0, include_tables: bool = True,
    max_chars: int = 20_000, content_offset: int = 0,
    sheet_start: int = 1,
    row_start: int = 1, row_count: int = 200,
    column_start: int = 1, column_count: int = 50,
    slide_start: int = 1,
) -> tuple[bool, str]:
    """PDF/Docx/Xlsx/Pptx-Adapter und Markdown/CSV/HTML-Konvertierung."""
    action = str(action or "read").strip().casefold()
    try:
        if action == "read":
            src = ws.resolve(path)
            if not src.is_file():
                return _fail(f"Keine Datei: {path}")
            suffix = src.suffix.casefold()
            if suffix == ".pdf":
                try:
                    import pdfplumber
                except ImportError:
                    return _fail(
                        "PDF-Lesen ist nicht verfügbar: pdfplumber fehlt. "
                        "Die PDF wurde nicht analysiert."
                    )
                start = max(1, int(page_start or 1))
                count = max(1, min(int(page_count or 10), 20))
                offset = max(0, int(page_offset or 0))
                output_limit = max(1000, min(int(max_chars or 20_000), MAX_RESULT - 200))
                content_limit = output_limit - 180
                with pdfplumber.open(str(src)) as pdf:
                    total_pages = len(pdf.pages)
                    if start > total_pages:
                        return _fail(
                            f"PDF hat {total_pages} Seiten; page_start={start} liegt außerhalb."
                        )
                    selected_end = min(total_pages, start + count - 1)
                    parts = [
                        f"PDF: {src.name}; Seiten {start}-{selected_end} von {total_pages}."
                    ]
                    for number in range(start, selected_end + 1):
                        page = pdf.pages[number - 1]
                        try:
                            full_text = str(page.extract_text(layout=True) or "").strip()
                        except TypeError:
                            full_text = str(page.extract_text() or "").strip()
                        section = [full_text] if full_text else []
                        tables = page.extract_tables() if include_tables else []
                        for table_index, table in enumerate(tables or [], start=1):
                            rows = [
                                [re.sub(r"\s+", " ", str(cell or "")).strip()
                                 for cell in row]
                                for row in (table or [])
                            ]
                            if not rows:
                                continue
                            width = max(map(len, rows))
                            rows = [row + [""] * (width - len(row)) for row in rows]
                            section.extend(("", f"Tabelle {table_index} auf Seite {number}:",
                                            "| " + " | ".join(cell.replace("|", "\\|") for cell in rows[0]) + " |",
                                            "| " + " | ".join("---" for _ in rows[0]) + " |"))
                            section.extend(
                                "| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |"
                                for row in rows[1:]
                            )
                        full_page_content = "\n".join(section)
                        current_offset = offset if number == start else 0
                        if current_offset > len(full_page_content):
                            return _fail(
                                f"page_offset={current_offset} liegt außerhalb der extrahierten "
                                f"Inhalte von Seite {number} ({len(full_page_content)} Zeichen)."
                            )
                        if not full_page_content and current_offset == 0:
                            full_page_content = (
                                "Kein Text oder keine Tabelle extrahiert; möglicherweise ein Scan. "
                                "OCR ist für diese Seite nicht eingebaut."
                            )
                        remainder = full_page_content[current_offset:]
                        if not remainder:
                            continue
                        header = f"\n--- Seite {number} von {total_pages} ---\n"
                        current = "\n".join(parts)
                        rendered = header + remainder
                        if len(current) + len(rendered) > content_limit:
                            cursor_suffix = (
                                f"PDF-Ausgabe gekürzt; fortsetzen mit page_start={number}, "
                                f"page_count=1, page_offset={{offset}}."
                            )
                            available = max(
                                0, content_limit - len(current) - 2 - len(header)
                                - len(cursor_suffix.format(offset=current_offset + len(remainder)))
                            )
                            chunk = remainder[:available]
                            next_offset = current_offset + len(chunk)
                            if chunk:
                                parts.append(header + chunk)
                            parts.append(cursor_suffix.format(offset=next_offset))
                            return _ok("\n".join(parts))
                        parts.append(rendered)
                    if selected_end < total_pages:
                        parts.append(
                            f"\nWeitere Seiten vorhanden; fortsetzen mit page_start={selected_end + 1}."
                        )
                    return _ok("\n".join(parts))
            if suffix in {".docx", ".xlsx", ".pptx"}:
                module = {".docx": "docx", ".xlsx": "openpyxl", ".pptx": "pptx"}[suffix]
                try:
                    library = __import__(module, fromlist=["*"])
                except ImportError:
                    package = {"docx": "python-docx", "openpyxl": "openpyxl",
                               "pptx": "python-pptx"}[module]
                    return _fail(f"{suffix}-Lesen nicht verfügbar: '{package}' fehlt.")
                limit = max(1000, min(int(max_chars or 20_000), MAX_RESULT - 200))
                if suffix == ".docx":
                    document = library.Document(str(src))

                    def docx_lines():
                        def cell_text(cell):
                            iterator = getattr(cell, "iter_inner_content", None)
                            if not callable(iterator):
                                return str(cell.text or "").replace("|", "\\|").replace("\n", " / ")
                            parts = []
                            for item in iterator():
                                if hasattr(item, "rows"):
                                    nested_rows = [
                                        " | ".join(cell_text(nested_cell) for nested_cell in nested_row.cells)
                                        for nested_row in item.rows
                                    ]
                                    parts.append("[Nested table: " + " ; ".join(nested_rows) + "]")
                                else:
                                    parts.append(str(getattr(item, "text", "") or ""))
                            return " / ".join(part for part in parts if part).replace("|", "\\|")

                        yield f"DOCX: {src.name}"
                        yield (
                            "Umfang: Text und Tabellen in Dokumentreihenfolge; "
                            "Kopf-/Fußzeilen, Kommentare und Bildinhalt werden nicht extrahiert."
                        )
                        for index, block in enumerate(document.iter_inner_content(), start=1):
                            if hasattr(block, "rows"):
                                yield f"Tabelle (Block {index}):"
                                for row in block.rows:
                                    cells = [cell_text(cell) for cell in row.cells]
                                    yield "| " + " | ".join(cells) + " |"
                            else:
                                style = str(getattr(getattr(block, "style", None), "name", "") or "")
                                text = str(getattr(block, "text", "") or "")
                                if text:
                                    yield f"{style}: {text}" if style else text
                    lines = docx_lines()
                elif suffix == ".xlsx":
                    workbook = library.load_workbook(
                        str(src), read_only=True, data_only=False,
                    )
                    first_sheet = max(1, int(sheet_start or 1))
                    first_row = max(1, int(row_start or 1))
                    selected_rows = max(1, min(int(row_count or 200), 5000))
                    first_column = max(1, int(column_start or 1))
                    selected_columns = max(1, min(int(column_count or 50), 256))

                    def xlsx_lines():
                        try:
                            yield (
                                f"XLSX: {src.name}; Formeln werden als Formeltext gelesen; "
                                "Formatierungen, Kommentare, Diagramme und Bilder werden nicht extrahiert."
                            )
                            sheets = workbook.worksheets
                            if first_sheet > len(sheets):
                                raise ValueError(
                                    f"sheet_start={first_sheet} liegt außerhalb von {len(sheets)} Arbeitsblättern."
                                )
                            last_sheet = len(sheets)
                            for sheet_index in range(first_sheet - 1, last_sheet):
                                sheet = sheets[sheet_index]
                                max_row = max(0, int(sheet.max_row or 0))
                                max_column = max(0, int(sheet.max_column or 0))
                                if max_column == 0:
                                    yield f"Sheet: {sheet.title} (leer)"
                                    continue
                                if first_row > max_row:
                                    yield f"Sheet: {sheet.title}; row_start={first_row} liegt hinter Zeile {max_row}."
                                    continue
                                if first_column > max_column:
                                    yield f"Sheet: {sheet.title}; column_start={first_column} liegt hinter Spalte {max_column}."
                                    continue
                                last_row = min(max_row, first_row + selected_rows - 1)
                                last_column = min(max_column, first_column + selected_columns - 1)
                                yield (
                                    f"Sheet: {sheet.title}; Zeilen {first_row}-{last_row} von {max_row}; "
                                    f"Spalten {first_column}-{last_column} von {max_column}."
                                )
                                if first_row > max_row:
                                    continue
                                for row_number, row in enumerate(sheet.iter_rows(
                                    min_row=first_row, max_row=last_row,
                                    min_col=first_column, max_col=last_column, values_only=True,
                                ), start=first_row):
                                    values = ["" if value is None else str(value) for value in row]
                                    yield f"{row_number}: " + " | ".join(values)
                                if last_row < max_row:
                                    yield f"Weitere Zeilen; fortsetzen mit row_start={last_row + 1}, row_count={selected_rows}."
                                if last_column < max_column:
                                    yield f"Weitere Spalten; fortsetzen mit column_start={last_column + 1}, column_count={selected_columns}."
                        finally:
                            workbook.close()
                    lines = xlsx_lines()
                else:
                    presentation = library.Presentation(str(src))
                    first_slide = max(1, int(slide_start or 1))

                    def pptx_lines():
                        yield f"PPTX: {src.name}"
                        yield (
                            "Umfang: Folientext und Tabellen; Sprecher-Notizen, Diagrammdaten "
                            "und Bildinhalt werden nicht extrahiert."
                        )
                        total_slides = len(presentation.slides)
                        if first_slide > total_slides:
                            raise ValueError(
                                f"slide_start={first_slide} liegt außerhalb von {total_slides} Folien."
                            )
                        last_slide = total_slides
                        for slide_number in range(first_slide, last_slide + 1):
                            slide = presentation.slides[slide_number - 1]
                            yield f"Folie {slide_number} von {total_slides}:"
                            table_index = 0
                            pending = list(reversed(list(slide.shapes)))
                            ordered_shapes = []
                            while pending:
                                shape = pending.pop()
                                nested_shapes = getattr(shape, "shapes", None)
                                if nested_shapes is not None and not any(
                                    getattr(shape, flag, False)
                                    for flag in ("has_text_frame", "has_table", "has_chart")
                                ):
                                    pending.extend(reversed(list(nested_shapes)))
                                else:
                                    ordered_shapes.append(shape)
                            for shape in ordered_shapes:
                                if getattr(shape, "has_text_frame", False):
                                    text = str(getattr(shape.text_frame, "text", "") or "").strip()
                                    if text:
                                        yield f"{getattr(shape, 'name', 'Text')}: {text}"
                                if getattr(shape, "has_table", False):
                                    table_index += 1
                                    table = shape.table
                                    yield f"Tabelle {table_index} auf Folie {slide_number}:"
                                    for row in table.rows:
                                        cells = [str(cell.text or "").replace("|", "\\|").replace("\n", " / ")
                                                 for cell in row.cells]
                                        yield "| " + " | ".join(cells) + " |"
                                if getattr(shape, "has_chart", False):
                                    yield f"Diagramm {getattr(shape, 'name', '')}: Datenwerte nicht extrahiert."
                                if not any(getattr(shape, flag, False) for flag in (
                                    "has_text_frame", "has_table", "has_chart",
                                )):
                                    yield (
                                        f"Grafik/Shape {getattr(shape, 'name', '')}: "
                                        "keine Textextraktion verfügbar."
                                    )
                    lines = pptx_lines()
                try:
                    rendered = _render_document_lines(
                        lines, offset=content_offset, limit=limit,
                    )
                finally:
                    close_lines = getattr(lines, "close", None)
                    if callable(close_lines):
                        close_lines()
                return _ok(rendered)
            return _ok(src.read_text(encoding="utf-8", errors="replace")[:MAX_RESULT])
        if action in {"create", "write"}:
            if not output or not content:
                return _fail("output und content werden benoetigt.")
            dst = ws.resolve(output)
            dst.parent.mkdir(parents=True, exist_ok=True)
            suffix = (fmt or dst.suffix.lstrip(".")).casefold()
            if suffix in {"md", "markdown", "txt", "csv", "json", "html"}:
                dst.write_text(content, encoding="utf-8")
            elif suffix in {"docx", "xlsx", "pptx"}:
                module = {".docx": "docx", ".xlsx": "openpyxl", ".pptx": "pptx"}[f".{suffix}"]
                try:
                    __import__(module)
                except ImportError:
                    return _ok(f"Office-Export braucht '{module}' (pip install {module}). "
                               "Als Markdown-Fallback verfuegbar.")
                return _ok(f"{suffix}-Export erkannt, aber nicht implementiert; "
                           "bitte Markdown/CSV/HTML verwenden.")
            else:
                return _fail(f"Nicht unterstuetztes Ausgabeformat: {suffix}")
            return _ok(f"Dokument geschrieben: {_rel(ws, dst)} ({dst.stat().st_size} Bytes)")
        if action in {"convert", "export"}:
            src = ws.resolve(path)
            if not src.is_file():
                return _fail(f"Keine Datei: {path}")
            dst = ws.resolve(output or f"{path}.md")
            dst.parent.mkdir(parents=True, exist_ok=True)
            text = src.read_text(encoding="utf-8", errors="replace")
            target = (fmt or dst.suffix.lstrip(".")).casefold()
            if target == "html":
                body = "<br>".join(html.escape(line) for line in text.splitlines())
                dst.write_text(f"<!doctype html><meta charset='utf-8'><body>{body}</body>", encoding="utf-8")
            elif target == "txt":
                dst.write_text(re.sub(r"[#*`>]", "", text), encoding="utf-8")
            elif target == "csv":
                lines = [line.strip().strip("|").split("|") for line in text.splitlines()
                         if line.strip().startswith("|")]
                import csv as _csv
                with dst.open("w", newline="", encoding="utf-8") as handle:
                    _csv.writer(handle).writerows(lines)
            else:
                dst.write_text(text, encoding="utf-8")
            return _ok(f"Konvertiert nach {_rel(ws, dst)}")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Dokumentfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Dokument-Aktion: {action}")


def media_tool(
    ws: Any, *, action: str = "probe", path: str = "", output: str = "",
    prompt: str = "", provider_url: str = "", seconds: int = 3,
    language: str = "deu+eng", reference_path: str = "",
    tolerance: int = 0, max_changed_ratio: float = 0.0,
    masks: list[list[int]] | str = "[]",
) -> tuple[bool, str]:
    """Bild-/Audio-/Video-Adapter; nicht konfigurierte Dienste werden gemeldet."""
    action = str(action or "probe").strip().casefold()
    try:
        if action == "probe":
            ffmpeg = shutil.which("ffmpeg")
            ffprobe = shutil.which("ffprobe")
            whisper = shutil.which("whisper")
            tesseract = shutil.which("tesseract")
            try:
                import PIL  # noqa: F401
                pil = True
            except ImportError:
                pil = False
            endpoint = provider_url or os.environ.get("INFLICTION_MEDIA_API_URL", "")
            return _ok(
                f"ffmpeg={bool(ffmpeg)}, ffprobe={bool(ffprobe)}, whisper={bool(whisper)}, "
                f"tesseract={bool(tesseract)}, "
                f"Pillow={pil}, Medien-API={'konfiguriert' if endpoint else 'nicht konfiguriert'}"
            )
        if action == "ocr":
            if not re.fullmatch(r"[A-Za-z0-9_]{1,24}(?:\+[A-Za-z0-9_]{1,24}){0,7}", str(language or "")):
                return _fail("Ungueltige OCR-language; erwartet z. B. 'deu' oder 'deu+eng'.")
            tesseract = shutil.which("tesseract")
            if not tesseract:
                return _fail("Lokale OCR ist nicht verfuegbar: Tesseract ist nicht installiert oder nicht im PATH.")
            src = ws.resolve(path)
            if not src.is_file():
                return _fail(f"Keine Bilddatei: {path}")
            if src.stat().st_size > 8 * 1024 * 1024:
                return _fail("OCR-Bild ueberschreitet das Limit von 8 MiB.")
            try:
                from PIL import Image, UnidentifiedImageError

                with Image.open(src) as image:
                    image_format = str(image.format or "").upper()
                    width, height = image.size
                    if image_format not in {"PNG", "JPEG", "WEBP", "BMP", "TIFF"}:
                        return _fail(f"Nicht unterstuetztes OCR-Bildformat: {image_format or 'unbekannt'}.")
                    if width <= 0 or height <= 0 or width * height > 16_000_000:
                        return _fail("OCR-Bild ueberschreitet die Grenze von 16 Megapixeln.")
                    image.verify()
            except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                return _fail(f"OCR-Bild ist nicht sicher lesbar: {type(exc).__name__}.")
            command = [tesseract, str(src), "-", "-l", language, "tsv"]
            try:
                completed = subprocess.run(
                    command, cwd=str(ws.root), capture_output=True, timeout=60,
                    shell=False, check=False,
                )
            except subprocess.TimeoutExpired:
                return _fail("Tesseract OCR ueberschritt das Zeitlimit von 60 Sekunden.")
            if completed.returncode != 0:
                error = (completed.stderr or b"").decode("utf-8", errors="replace")[:1200]
                return _fail(f"Tesseract OCR fehlgeschlagen (Exit {completed.returncode}): {error}")
            raw_output = completed.stdout or b""
            truncated = len(raw_output) > 2 * 1024 * 1024
            tsv = raw_output[:2 * 1024 * 1024].decode("utf-8-sig", errors="replace")
            words: list[dict[str, Any]] = []
            try:
                for row in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
                    text = str(row.get("text") or "").strip()
                    if not text:
                        continue
                    try:
                        confidence = float(row.get("conf") or -1)
                        bbox = {
                            key: int(row[key])
                            for key in ("left", "top", "width", "height")
                        }
                        page = int(row.get("page_num") or 1)
                    except (TypeError, ValueError, KeyError):
                        continue
                    words.append({
                        "text": text[:500], "confidence": confidence,
                        "bbox": bbox, "page": page,
                    })
                    if len(words) >= 5000:
                        truncated = True
                        break
            except csv.Error as exc:
                return _fail(f"Tesseract lieferte ungueltiges TSV: {exc}")
            payload = {
                "engine": "tesseract", "language": language,
                "word_count": len(words), "truncated": truncated,
                "words": words,
                "limitations": [
                    "Koordinaten beziehen sich auf das Originalbild; OCR-Konfidenz ist kein Wahrheitsbeweis.",
                    "Verfuegbare Sprachen haengen von lokal installierten Tesseract-trainierten Daten ab.",
                ],
            }
            return _ok(json.dumps(payload, ensure_ascii=False))
        if action == "compare_screenshots":
            if isinstance(tolerance, bool) or not isinstance(tolerance, int) or not 0 <= tolerance <= 255:
                return _fail("tolerance muss eine Ganzzahl zwischen 0 und 255 sein.")
            try:
                if isinstance(max_changed_ratio, bool):
                    raise ValueError
                allowed_ratio = float(max_changed_ratio)
            except (TypeError, ValueError):
                return _fail("max_changed_ratio muss zwischen 0 und 1 liegen.")
            if not 0 <= allowed_ratio <= 1:
                return _fail("max_changed_ratio muss zwischen 0 und 1 liegen.")
            if isinstance(masks, str):
                if len(masks) > 16_000:
                    return _fail("Maskenbeschreibung ist zu groß.")
                try:
                    rectangles = json.loads(masks or "[]")
                except json.JSONDecodeError as exc:
                    return _fail(f"Masken sind kein gültiges JSON: {exc.msg}.")
            elif isinstance(masks, list):
                rectangles = masks
            else:
                return _fail("Masken müssen als Rechteckliste angegeben werden.")
            if not isinstance(rectangles, list) or len(rectangles) > 100:
                return _fail("Masken müssen eine JSON-Liste mit maximal 100 Rechtecken sein.")
            try:
                from PIL import Image, ImageChops, ImageDraw, ImageStat, UnidentifiedImageError
            except ImportError:
                return _fail("Screenshotvergleich ist nicht verfügbar: Pillow fehlt.")

            def load_screenshot(raw_path: str):
                image_path = ws.resolve(raw_path)
                if not image_path.is_file():
                    raise ValueError(f"Screenshot nicht gefunden: {raw_path}")
                if image_path.stat().st_size > 32 * 1024 * 1024:
                    raise ValueError(f"Screenshot überschreitet 32 MiB: {raw_path}")
                with Image.open(image_path) as image:
                    if str(image.format or "").upper() not in {"PNG", "JPEG", "WEBP", "BMP"}:
                        raise ValueError(f"Nicht unterstütztes Screenshotformat: {image.format or 'unbekannt'}")
                    width, height = image.size
                    if width <= 0 or height <= 0 or width * height > 16_000_000:
                        raise ValueError("Screenshot überschreitet die Grenze von 16 Megapixeln.")
                    image.load()
                    return image.convert("RGB").copy()

            try:
                reference = load_screenshot(reference_path)
                current = load_screenshot(path)
            except (OSError, UnidentifiedImageError, Image.DecompressionBombError, ValueError) as exc:
                return _fail(f"Screenshotvergleich fehlgeschlagen: {exc}")
            if reference.size != current.size:
                return _fail(
                    f"Bildgrößen stimmen nicht überein: Referenz {reference.width}x{reference.height}, "
                    f"aktuell {current.width}x{current.height}."
                )
            width, height = reference.size
            for index, rect in enumerate(rectangles):
                if (not isinstance(rect, list) or len(rect) != 4
                        or any(isinstance(value, bool) or not isinstance(value, int) for value in rect)):
                    return _fail(f"Maske {index + 1} muss [x, y, breite, höhe] als Ganzzahlen enthalten.")
                x, y, mask_width, mask_height = rect
                if (x < 0 or y < 0 or mask_width <= 0 or mask_height <= 0
                        or x + mask_width > width or y + mask_height > height):
                    return _fail(f"Maske {index + 1} liegt außerhalb des Screenshots.")

            difference = ImageChops.difference(reference, current)
            maximum_channel = ImageChops.lighter(
                ImageChops.lighter(difference.getchannel("R"), difference.getchannel("G")),
                difference.getchannel("B"),
            )
            valid = Image.new("L", reference.size, 255)
            draw = ImageDraw.Draw(valid)
            for x, y, mask_width, mask_height in rectangles:
                draw.rectangle((x, y, x + mask_width - 1, y + mask_height - 1), fill=0)
            masked_pixels = valid.histogram()[0]
            compared_pixels = width * height - masked_pixels
            if compared_pixels <= 0:
                return _fail("Masken decken den gesamten Screenshot ab; kein Vergleich möglich.")
            changed = Image.eval(maximum_channel, lambda value: 255 if value > tolerance else 0)
            changed = ImageChops.multiply(changed, valid)
            changed_pixels = changed.histogram()[255]
            changed_ratio = changed_pixels / compared_pixels if compared_pixels else 0.0
            valid_difference = ImageChops.multiply(maximum_channel, valid)
            difference_histogram = valid_difference.histogram()
            maximum_delta = max((value for value, count in enumerate(difference_histogram) if count), default=0)
            means = ImageStat.Stat(difference, mask=valid).mean
            report = {
                "passed": changed_ratio <= allowed_ratio,
                "reference": reference_path,
                "current": path,
                "size": {"width": width, "height": height},
                "tolerance": tolerance,
                "max_changed_ratio": allowed_ratio,
                "changed_pixels": changed_pixels,
                "changed_ratio": round(changed_ratio, 8),
                "compared_pixels": compared_pixels,
                "masked_pixels": masked_pixels,
                "mean_channel_delta": round(sum(means) / 3, 4) if compared_pixels else 0.0,
                "maximum_channel_delta": maximum_delta,
            }
            return _ok(json.dumps(report, ensure_ascii=False))
        if action in {"image_generate", "image_edit", "video_generate", "tts"}:
            endpoint = provider_url or os.environ.get("INFLICTION_MEDIA_API_URL", "")
            if not endpoint:
                return _ok(
                    f"'{action}' braucht eine konfigurierte Medien-API "
                    "(INFLICTION_MEDIA_API_URL). Kein Bild/Video wurde erfunden."
                )
            payload = json.dumps({
                "action": action, "prompt": prompt[:4000],
                "output": output or ".infliction/platform/media-out",
            }).encode("utf-8")
            # `--` beendet die Optionen: ein provider_url, der mit `-o...`
            # beginnt, darf sonst curl dazu bringen, Dateien zu schreiben.
            command = [
                "curl", "-sS", "--max-time", "120", "-X", "POST",
                "-H", "Content-Type: application/json", "--data-binary", "@-",
                "--", endpoint,
            ]
            proc = subprocess.run(command, input=payload, capture_output=True,
                                  timeout=130, shell=False)
            out = (proc.stdout or b"").decode("utf-8", errors="replace")
            err = (proc.stderr or b"").decode("utf-8", errors="replace")
            return _ok(f"Medien-API {action}: {out[:4000]}\n{err[:1000]}".strip())
        if action in {"convert", "gif", "video_analyze", "audio_transcribe"}:
            # Transkription nutzt nur whisper; ffmpeg ist dafuer nicht noetig.
            needs_ffmpeg = action != "audio_transcribe"
            ffmpeg = shutil.which("ffmpeg") if needs_ffmpeg else None
            if needs_ffmpeg and not ffmpeg:
                return _ok(f"'{action}' braucht ffmpeg (nicht installiert). Kein Ersatz ausgefuehrt.")
            src = ws.resolve(path)
            if not src.is_file():
                return _fail(f"Keine Datei: {path}")
            dst = ws.resolve(output or f"{path}.out")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if action == "audio_transcribe":
                whisper = shutil.which("whisper")
                if not whisper:
                    return _ok("Transkription braucht 'whisper' (pip install openai-whisper).")
                out = _run([whisper, str(src), "--output_format", "txt",
                            "--output_dir", str(dst.parent)], cwd=ws.root, timeout=300)
                return _ok(out[:MAX_RESULT])
            if action == "video_analyze":
                ffprobe = shutil.which("ffprobe")
                out = _run([ffprobe or ffmpeg, "-i", str(src)], cwd=ws.root, timeout=60)
                return _ok(out[:MAX_RESULT])
            args = [ffmpeg, "-y", "-i", str(src)]
            if action == "gif":
                args += ["-t", str(max(1, min(int(seconds or 3), 30))),
                         "-vf", "fps=10,scale=480:-1", str(dst)]
            else:
                args += [str(dst)]
            out = _run(args, cwd=ws.root, timeout=300)
            return _ok(f"Medienarbeit erledigt: {_rel(ws, dst)}\n{out[:2000]}")
        if action in {"diagram", "mermaid"}:
            dst = ws.resolve(output or ".infliction/platform/diagram.svg")
            dst.parent.mkdir(parents=True, exist_ok=True)
            diagram = html.escape(prompt[:4000])
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="520" '
                'viewBox="0 0 900 520"><rect width="100%" height="100%" fill="#140d1f"/>'
                '<text x="20" y="34" fill="#d8b4fe" font-family="sans-serif" font-size="18">'
                'Diagramm-Quelle (Mermaid/Text)</text>'
                f'<foreignObject x="20" y="50" width="860" height="440">'
                f'<div xmlns="http://www.w3.org/1999/xhtml" style="color:#e4e4e7;font:14px sans-serif;'
                f'white-space:pre-wrap">{diagram}</div></foreignObject></svg>'
            )
            dst.write_text(svg, encoding="utf-8")
            return _ok(f"Diagramm-SVG geschrieben: {_rel(ws, dst)}. "
                       "Fuer echtes Mermaid-Rendering Mermaid-CLI/API verwenden.")
    except Exception as exc:  # noqa: BLE001
        return _fail(f"Medienfehler: {type(exc).__name__}: {exc}")
    return _fail(f"Unbekannte Medien-Aktion: {action}")
