"""Write bookmarks, PageMode, and optional clickable TOC links."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from pdftoc.errors import PdftocError
from pdftoc.layout import iter_page_lines
from pdftoc.locate import fill_missing_y
from pdftoc.models import TocDocument, TocEntry
from pdftoc.pdfio import atomic_replace, make_temp_pdf, open_pdf
from pdftoc.printed import detect_printed_toc_pages, parse_printed_toc_line
from pdftoc.textutil import titles_match
from pdftoc.toc_text import resolve_document_pages
from pdftoc.validate import raise_if_invalid, validate_document


def entries_to_mupdf_toc(entries: list[TocEntry]) -> list[list]:
    toc: list[list] = []
    for entry in entries:
        if entry.y is None:
            toc.append([entry.level, entry.title, entry.page])
        else:
            toc.append([entry.level, entry.title, entry.page, float(entry.y)])
    return toc


def apply_outline(doc: pymupdf.Document, entries: list[TocEntry]) -> None:
    fill_missing_y(doc, entries)
    inserted = doc.set_toc(entries_to_mupdf_toc(entries), collapse=1)
    if inserted <= 0:
        raise PdftocError("failed to write bookmarks into PDF")
    doc.set_pagemode("UseOutlines")


def _match_entry(title: str, entries: list[TocEntry]) -> TocEntry | None:
    for entry in entries:
        if titles_match(entry.title, title):
            return entry
    return None


def overlay_toc_links(
    doc: pymupdf.Document,
    entries: list[TocEntry],
    toc_pages: list[int] | None = None,
) -> int:
    pages = toc_pages if toc_pages is not None else detect_printed_toc_pages(doc)
    added = 0
    for index in pages:
        if index < 0 or index >= doc.page_count:
            continue
        page = doc[index]
        width = float(page.rect.width)
        for line in iter_page_lines(page, index):
            parsed = parse_printed_toc_line(line, width)
            title = parsed[0] if parsed else line.text
            entry = _match_entry(title, entries)
            if entry is None:
                continue
            dest_page = entry.page - 1
            y_value = entry.y if entry.y is not None else 0.0
            rect = pymupdf.Rect(line.x0, line.y0, max(line.x1, width * 0.9), line.y1)
            link = {
                "kind": pymupdf.LINK_GOTO,
                "from": rect,
                "page": dest_page,
                "to": pymupdf.Point(0, float(y_value)),
                "zoom": 0,
            }
            page.insert_link(link)
            added += 1
    return added


def parse_page_ranges(spec: str, page_count: int) -> list[int]:
    pages: set[int] = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            left, right = token.split("-", 1)
            start = int(left)
            end = int(right)
            if start > end:
                start, end = end, start
            for page in range(start, end + 1):
                pages.add(page - 1)
        else:
            pages.add(int(token) - 1)
    invalid = [p + 1 for p in pages if p < 0 or p >= page_count]
    if invalid:
        raise PdftocError(f"TOC page out of range: {invalid}")
    return sorted(pages)


def apply_toc_file(
    pdf_path: str | Path,
    toc_document: TocDocument,
    output_path: str | Path,
    *,
    link_toc: bool = False,
    toc_pages: str | None = None,
    password: str | None = None,
    strict: bool = False,
    dry_run: bool = False,
) -> dict:
    resolved = resolve_document_pages(toc_document)
    doc = open_pdf(pdf_path, password=password)
    try:
        issues = validate_document(resolved, doc, strict=strict)
        raise_if_invalid(issues)
        fill_missing_y(doc, resolved.entries)
        page_indexes = None
        if toc_pages:
            page_indexes = parse_page_ranges(toc_pages, doc.page_count)
        result = {
            "entries": len(resolved.entries),
            "warnings": [item.message for item in issues if item.level == "warning"],
            "links_added": 0,
            "output": str(output_path),
            "dry_run": dry_run,
        }
        if dry_run:
            if link_toc:
                result["links_added"] = -1
            return result
        apply_outline(doc, resolved.entries)
        if link_toc:
            result["links_added"] = overlay_toc_links(doc, resolved.entries, page_indexes)
        dest = Path(output_path)
        tmp = make_temp_pdf(dest)
        try:
            doc.save(
                tmp,
                garbage=3,
                deflate=True,
                deflate_fonts=True,
                use_objstms=1,
            )
            atomic_replace(tmp, dest)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return result
    finally:
        doc.close()
