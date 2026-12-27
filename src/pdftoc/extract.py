"""High-level TOC extraction from PDF bookmarks, headings, or printed TOC."""

from __future__ import annotations

from typing import Literal

import pymupdf

from pdftoc.errors import PdftocError
from pdftoc.headings import extract_headings
from pdftoc.locate import fill_missing_y
from pdftoc.models import OffsetRule, TocDocument, TocEntry
from pdftoc.pdfio import snapshot_outline
from pdftoc.printed import (
    apply_printed_mapping,
    detect_offsets,
    parse_printed_toc,
    printed_toc_confidence,
)

ExtractMethod = Literal["auto", "headings", "printed", "bookmarks"]


def export_bookmarks(doc: pymupdf.Document, *, fill_y: bool = False) -> list[TocEntry]:
    entries = snapshot_outline(doc)
    if fill_y:
        fill_missing_y(doc, entries)
    return entries


def extract_toc(
    doc: pymupdf.Document,
    method: ExtractMethod = "auto",
) -> TocDocument:
    if method == "bookmarks":
        entries = export_bookmarks(doc, fill_y=True)
        if not entries:
            raise PdftocError("PDF has no bookmarks to export")
        return TocDocument(entries=entries, page_numbering="pdf")

    printed_entries = parse_printed_toc(doc)
    rules: list[OffsetRule] = []
    mapped: list[tuple[TocEntry, int]] = []
    if printed_entries:
        rules, mapped = detect_offsets(doc, printed_entries)
    confidence = printed_toc_confidence(printed_entries, mapped)

    if method == "printed":
        if not printed_entries:
            raise PdftocError("no printed table of contents detected")
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf")

    heading_entries = extract_headings(doc) if method in {"auto", "headings"} else []

    if method == "headings":
        if not heading_entries:
            raise PdftocError("no heading candidates detected")
        return TocDocument(entries=heading_entries, page_numbering="pdf")

    # auto
    if confidence >= 0.5 and printed_entries:
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf")
    if heading_entries:
        return TocDocument(entries=heading_entries, page_numbering="pdf")
    if printed_entries:
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf")
    raise PdftocError("unable to extract a candidate TOC from headings or printed pages")
