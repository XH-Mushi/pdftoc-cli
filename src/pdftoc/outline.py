"""Write bookmarks, PageMode, and optional clickable TOC links."""

from __future__ import annotations

import functools
import re
from difflib import SequenceMatcher
from pathlib import Path

import pymupdf

from pdftoc.errors import PdftocError
from pdftoc.layout import iter_page_lines, merge_visual_lines
from pdftoc.locate import fill_missing_y
from pdftoc.models import TextLine, TocDocument, TocEntry
from pdftoc.pdfio import (
    atomic_replace,
    ensure_pagemode_use_outlines,
    make_temp_pdf,
    open_pdf,
)
from pdftoc.printed import (
    detect_printed_toc_pages,
    is_toc_header_or_footer,
    iter_printed_toc_items,
)
from pdftoc.textutil import normalize_title as _normalize_title


# Matching normalizes the same TOC titles thousands of times; memoize.
normalize_title = functools.lru_cache(maxsize=None)(_normalize_title)
from pdftoc.toc_text import resolve_document_pages
from pdftoc.validate import raise_if_invalid, validate_document

_ENTRY_NUM_RE = re.compile(
    r"^(?:(?:Chapter|Part|Appendix)\s+)?([A-Z]\.\d+(?:\.\d+)*|\d+(?:\.\d+)*\.?|[A-Z]\d+\.?|[A-Z]\.)(?:\s+|$)",
    re.IGNORECASE,
)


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


@functools.lru_cache(maxsize=None)
def _split_number_prefix(title: str) -> tuple[str | None, str]:
    text = title.strip()
    match = _ENTRY_NUM_RE.match(text)
    if not match:
        return None, text
    num = match.group(1).rstrip(".").casefold()
    rest = text[match.end() :].strip()
    return num, rest


_MIN_SIMILARITY = 0.52


def _similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    if len(shorter) >= 12 and longer.startswith(shorter):
        return 0.96
    matcher = SequenceMatcher(None, left, right)
    # Every caller rejects similarities below 0.52. Both quick ratios are upper
    # bounds of ratio(), so a bound below 0.52 means the pair is rejected anyway;
    # returning 0.0 keeps the decision identical while skipping the O(n^2) match.
    if matcher.real_quick_ratio() < _MIN_SIMILARITY or matcher.quick_ratio() < _MIN_SIMILARITY:
        return 0.0
    return matcher.ratio()


def _match_entry_index(
    title: str,
    entries: list[TocEntry],
    *,
    printed_page: int | None = None,
    last_idx: int = -1,
    inferred_offset: int | None = None,
) -> int | None:
    full_a = normalize_title(title)
    if len(full_a) < 2:
        return None
    item_num, item_rest = _split_number_prefix(title)
    rest_a = normalize_title(item_rest)

    best_idx: int | None = None
    best_score = -1e9

    for idx, entry in enumerate(entries):
        full_b = normalize_title(entry.title)
        if not full_b:
            continue
        entry_num, entry_rest = _split_number_prefix(entry.title)
        rest_b = normalize_title(entry_rest)

        # Strict section number prefix check: never match 11. to 1.1 or 6.5 to 3.2
        if item_num is not None and entry_num is not None:
            if item_num != entry_num:
                continue
            sim = 1.0 if full_a == full_b else _similarity(rest_a, rest_b)
            if sim < 0.52:
                continue
        elif item_num is not None and entry_num is None:
            # Allow only when text matches very strongly (e.g. numbered line vs unnumbered heading)
            sim = _similarity(rest_a, full_b)
            if sim < 0.85:
                continue
        elif item_num is None and entry_num is not None:
            # Allow e.g. "Supplement to the Second Edition" -> "S. Supplement to the Second Edition"
            sim = _similarity(full_a, rest_b)
            if sim < 0.85:
                continue
        else:
            sim = 1.0 if full_a == full_b else _similarity(full_a, full_b)
            if sim < 0.78:
                continue

        score = sim * 100.0
        if full_a == full_b:
            score += 25.0
        if item_num is not None and item_num == entry_num:
            score += 20.0

        # Monotonicity preference
        if last_idx >= 0:
            if idx > last_idx:
                score += 8.0
                if idx <= last_idx + 15:
                    score += 4.0
            elif idx == last_idx:
                score -= 10.0
            else:
                score -= 18.0

        # Page offset consistency when printed_page is known
        if printed_page is not None and inferred_offset is not None:
            delta_diff = abs((entry.page - printed_page) - inferred_offset)
            if delta_diff <= 2:
                score += 12.0
            elif delta_diff > 15:
                score -= 22.0

        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx


def _match_entry(title: str, entries: list[TocEntry]) -> TocEntry | None:
    idx = _match_entry_index(title, entries)
    return entries[idx] if idx is not None else None


def overlay_toc_links(
    doc: pymupdf.Document,
    entries: list[TocEntry],
    toc_pages: list[int] | None = None,
) -> int:
    page_cache: dict[int, list[TextLine]] = {}
    pages = toc_pages if toc_pages is not None else detect_printed_toc_pages(doc, cache=page_cache)
    added = 0
    last_idx = -1
    inferred_offset: int | None = None
    offset_votes: list[int] = []

    for index in pages:
        if index < 0 or index >= doc.page_count:
            continue
        page = doc[index]
        width = float(page.rect.width)
        height = float(page.rect.height)

        toc_items = iter_printed_toc_items(page, index, cache=page_cache)
        candidates: list[tuple[str, int | None, TextLine]]
        if toc_items:
            candidates = [(title, printed_page, line) for title, printed_page, line in toc_items]
        else:
            # Fallback for custom TOC pages without leaders/page numbers
            visual = merge_visual_lines(iter_page_lines(page, index, cache=page_cache))
            candidates = [
                (line.text, None, line)
                for line in visual
                if not is_toc_header_or_footer(line, height)
            ]

        for title, printed_page, line in candidates:
            if is_toc_header_or_footer(line, height):
                continue
            matched_idx = _match_entry_index(
                title,
                entries,
                printed_page=printed_page,
                last_idx=last_idx,
                inferred_offset=inferred_offset,
            )
            if matched_idx is None:
                continue
            entry = entries[matched_idx]
            if matched_idx > last_idx:
                last_idx = matched_idx
            if printed_page is not None:
                offset_votes.append(entry.page - printed_page)
                if len(offset_votes) >= 2:
                    # Use median of recent votes as robust inferred offset
                    ordered = sorted(offset_votes)
                    inferred_offset = ordered[len(ordered) // 2]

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
        ensure_pagemode_use_outlines(dest, password=password, force=True)
        return result
    finally:
        doc.close()
