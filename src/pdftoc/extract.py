"""High-level TOC extraction from PDF bookmarks, headings, or printed TOC."""

from __future__ import annotations

import re
from collections import Counter
from typing import Literal

import pymupdf

from pdftoc.errors import PdftocError
from pdftoc.headings import extract_headings, numbering_level
from pdftoc.locate import fill_missing_y
from pdftoc.models import OffsetRule, TextLine, TocDocument, TocEntry
from pdftoc.pagescan import extract_page_texts
from pdftoc.pdfio import snapshot_outline
from pdftoc.printed import (
    apply_printed_mapping,
    detect_offsets,
    detect_printed_toc_pages,
    parse_printed_toc,
    printed_toc_confidence,
)
from pdftoc.textutil import normalize_title

ExtractMethod = Literal["auto", "headings", "printed", "bookmarks"]

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_SPACED_RE = re.compile(r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]")
_NOISE_SYMBOLS = set("^|~\\{}[]<>")
_FOOTNOTE_START = re.compile(r"^(?:[*†‡§¶]|\(\d+\)|\[\d+\]|p\.\s*\d)", re.IGNORECASE)


def is_garbled_cjk_title(title: str) -> bool:
    cjk_count = len(_CJK_RE.findall(title))
    if cjk_count < 3:
        return False
    spaced = len(_CJK_SPACED_RE.findall(title))
    return spaced >= 2 and (spaced / max(1, cjk_count - 1)) >= 0.45


def is_noisy_toc_entry(title: str) -> bool:
    stripped = title.strip()
    if len(stripped) <= 2:
        return True
    if is_garbled_cjk_title(stripped):
        return True
    if _FOOTNOTE_START.match(stripped):
        return True
    if any(ch in _NOISE_SYMBOLS for ch in stripped):
        return True
    letters = sum(1 for ch in stripped if ch.isalpha())
    digits = sum(1 for ch in stripped if ch.isdigit())
    if letters < 2 or digits > letters:
        return True
    # Long sentence / footnote ending in terminal punctuation
    if len(stripped) > 45 and stripped[-1] in ".;,":
        return True
    first_alpha = next((ch for ch in stripped if ch.isalpha()), "")
    if first_alpha and first_alpha.islower() and numbering_level(stripped) is None:
        return True
    return False


def entry_noise_ratio(entries: list[TocEntry]) -> float:
    if not entries:
        return 1.0
    noisy = sum(1 for entry in entries if is_noisy_toc_entry(entry.title))
    return noisy / len(entries)


def detect_garbled_text_layer(page_texts: list[str]) -> bool:
    """Detect vertical-CJK or severely broken OCR text layers."""
    sample = [t for t in page_texts if len(t.strip()) >= 40][:30]
    if not sample:
        return False
    joined = "\n".join(sample)
    cjk_chars = len(_CJK_RE.findall(joined))
    if cjk_chars >= 200:
        spaced = len(_CJK_SPACED_RE.findall(joined))
        if spaced / max(1, cjk_chars) >= 0.30:
            return True
        lines = [ln.strip() for ln in joined.splitlines() if ln.strip()]
        if len(lines) >= 40:
            short_lines = sum(1 for ln in lines if len(ln.replace(" ", "")) <= 2)
            if short_lines / len(lines) >= 0.45:
                return True
    return False


def headings_quality_score(entries: list[TocEntry], page_count: int) -> float:
    if not entries:
        return 0.0
    score = 0.70
    noise = entry_noise_ratio(entries)
    score -= noise * 0.75

    # Penalize repeated running-header titles
    counts = Counter(normalize_title(e.title) for e in entries if normalize_title(e.title))
    repeated = sum(c for c in counts.values() if c >= 3)
    rep_ratio = repeated / len(entries)
    score -= rep_ratio * 0.60

    # Density sanity
    if page_count >= 30 and len(entries) < 3:
        score -= 0.45
    elif page_count >= 20 and len(entries) > page_count * 1.2:
        score -= 0.35

    # Reward structural numbering
    numbered = sum(1 for e in entries if numbering_level(e.title) is not None)
    if numbered / len(entries) >= 0.5:
        score += 0.15
    return max(0.0, min(1.0, score))


def printed_quality_score(
    printed_entries: list[TocEntry],
    mapped: list[tuple[TocEntry, int]],
    rules: list[OffsetRule],
    page_count: int,
) -> float:
    if len(printed_entries) < 2:
        return 0.0
    conf = printed_toc_confidence(printed_entries, mapped)
    noise = entry_noise_ratio(printed_entries)
    pages = [e.printed_page if e.printed_page is not None else e.page for e in printed_entries]
    mono_steps = sum(1 for i in range(1, len(pages)) if pages[i] >= pages[i - 1])
    mono_ratio = mono_steps / max(1, len(pages) - 1)
    score = 0.55 * conf + 0.30 * mono_ratio + (0.15 if rules else 0.0) - 0.50 * noise
    if page_count >= 30 and len(printed_entries) < 3:
        score -= 0.25
    return max(0.0, min(1.0, score))


def export_bookmarks(doc: pymupdf.Document, *, fill_y: bool = False) -> list[TocEntry]:
    entries = snapshot_outline(doc)
    if fill_y:
        fill_missing_y(doc, entries)
    return entries


def extract_toc(
    doc: pymupdf.Document,
    method: ExtractMethod = "auto",
    *,
    include_subheadings: bool = False,
) -> TocDocument:
    page_cache: dict[int, list[TextLine]] = {}
    document = _extract_base(doc, method, page_cache)
    if include_subheadings:
        from pdftoc.subheadings import add_subheadings

        document = add_subheadings(doc, document, cache=page_cache)
    return document


def _extract_base(
    doc: pymupdf.Document,
    method: ExtractMethod = "auto",
    page_cache: dict[int, list[TextLine]] | None = None,
) -> TocDocument:
    if method == "bookmarks":
        entries = export_bookmarks(doc, fill_y=True)
        if not entries:
            raise PdftocError("PDF has no bookmarks to export")
        return TocDocument(entries=entries, page_numbering="pdf")

    if page_cache is None:
        page_cache = {}

    warnings: list[str] = []
    page_texts = extract_page_texts(doc)
    text_pages = sum(1 for t in page_texts if len(t.strip()) >= 20)
    if doc.page_count >= 10 and (
        (text_pages / doc.page_count) < 0.05
        or (doc.page_count >= 20 and text_pages <= 2)
    ):
        raise PdftocError(
            f"no usable OCR text layer detected (only {text_pages}/{doc.page_count} pages contain text); "
            "run OCR on this PDF before extracting a TOC"
        )
    if detect_garbled_text_layer(page_texts):
        warnings.append(
            "garbled or unsupported vertical-layout OCR text layer detected; "
            "extracted TOC is likely unreliable (consider re-running OCR)"
        )

    if method == "headings":
        heading_entries = extract_headings(doc, cache=page_cache)
        if not heading_entries:
            raise PdftocError("no heading candidates detected")
        h_score = headings_quality_score(heading_entries, doc.page_count)
        if h_score < 0.35:
            warnings.append(
                f"low heading-extraction quality (score={h_score:.2f}); verify output or re-OCR the PDF"
            )
        return TocDocument(entries=heading_entries, page_numbering="pdf", warnings=warnings)

    toc_pages = detect_printed_toc_pages(doc, cache=page_cache)
    printed_entries = parse_printed_toc(doc, toc_pages=toc_pages, cache=page_cache) if toc_pages else []
    rules: list[OffsetRule] = []
    mapped: list[tuple[TocEntry, int]] = []
    if printed_entries:
        rules, mapped = detect_offsets(doc, printed_entries, toc_pages=toc_pages, cache=page_cache)
    confidence = printed_toc_confidence(printed_entries, mapped)

    if method == "printed":
        if not printed_entries:
            raise PdftocError("no printed table of contents detected")
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf", warnings=warnings)

    # auto: prefer printed TOC when confident without scanning all pages for headings
    if confidence >= 0.5 and printed_entries:
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf", warnings=warnings)

    heading_entries = extract_headings(doc, cache=page_cache)
    p_score = printed_quality_score(printed_entries, mapped, rules, doc.page_count) if printed_entries else 0.0
    h_score = headings_quality_score(heading_entries, doc.page_count) if heading_entries else 0.0

    if printed_entries and (p_score >= h_score or not heading_entries) and p_score >= 0.25:
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        if p_score < 0.45:
            warnings.append(
                f"low printed-TOC confidence (score={p_score:.2f}); verify page offsets and titles"
            )
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf", warnings=warnings)

    if heading_entries:
        if h_score < 0.35:
            warnings.append(
                f"low TOC extraction quality (headings score={h_score:.2f}); "
                "verify output or re-OCR the PDF"
            )
        return TocDocument(entries=heading_entries, page_numbering="pdf", warnings=warnings)

    if printed_entries:
        resolved = apply_printed_mapping(doc, printed_entries, mapped, rules)
        warnings.append(f"low printed-TOC confidence (score={p_score:.2f}); verify output")
        return TocDocument(entries=resolved, offset_rules=rules, page_numbering="pdf", warnings=warnings)

    raise PdftocError("unable to extract a candidate TOC from headings or printed pages")
