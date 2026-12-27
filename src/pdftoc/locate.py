"""Locate heading vertical positions on a PDF page."""

from __future__ import annotations

import pymupdf

from pdftoc.layout import iter_page_lines
from pdftoc.textutil import normalize_title, titles_match


def locate_heading_y(page: pymupdf.Page, title: str) -> float | None:
    needle = title.strip()
    if not needle:
        return None

    rects = page.search_for(needle)
    if rects:
        top = min(rect.y0 for rect in rects)
        return max(0.0, float(top) - 2.0)

    # search_for can fail on wrapped or punctuated titles; fall back to line scan
    page_index = page.number
    candidates = iter_page_lines(page, page_index)
    exact: list[float] = []
    fuzzy: list[float] = []
    needle_norm = normalize_title(needle)
    for line in candidates:
        if titles_match(line.text, needle):
            if normalize_title(line.text) == needle_norm:
                exact.append(line.y0)
            else:
                fuzzy.append(line.y0)
    chosen = exact or fuzzy
    if not chosen:
        # last resort: first token / numbering prefix
        prefix = needle.split()[0] if needle.split() else needle
        if prefix and prefix != needle:
            rects = page.search_for(prefix)
            if rects:
                return max(0.0, float(min(rect.y0 for rect in rects)) - 2.0)
        return None
    return max(0.0, float(min(chosen)) - 2.0)


def fill_missing_y(doc: pymupdf.Document, entries: list) -> None:
    for entry in entries:
        if entry.y is not None:
            continue
        if entry.page < 1 or entry.page > doc.page_count:
            continue
        y_value = locate_heading_y(doc[entry.page - 1], entry.title)
        if y_value is not None:
            entry.y = y_value
