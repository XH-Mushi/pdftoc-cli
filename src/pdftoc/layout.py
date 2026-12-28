"""Extract text lines with layout attributes from PDF pages."""

from __future__ import annotations

import pymupdf

from pdftoc.models import TextLine
from pdftoc.textutil import normalize_space

# Skip image decoding: scanned books carry full-page images and decoding them
# makes get_text("dict") ~100x slower, while the text blocks are identical.
_DICT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES


def iter_page_lines(
    page: pymupdf.Page,
    page_index: int,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[TextLine]:
    if cache is not None and page_index in cache:
        return cache[page_index]
    data = page.get_text("dict", flags=_DICT_FLAGS)
    lines: list[TextLine] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans") or []
            if not spans:
                continue
            text = normalize_space("".join(span.get("text", "") for span in spans))
            if not text:
                continue
            size = max(float(span.get("size") or 0.0) for span in spans)
            flags = 0
            font = str(spans[0].get("font") or "")
            origin_y = float(spans[0].get("origin", (0.0, 0.0))[1])
            for span in spans:
                flags |= int(span.get("flags") or 0)
                if float(span.get("size") or 0.0) >= size:
                    font = str(span.get("font") or font)
            bbox = tuple(float(v) for v in line.get("bbox", (0, 0, 0, 0)))
            lines.append(
                TextLine(
                    text=text,
                    size=size,
                    flags=flags,
                    font=font,
                    bbox=bbox,  # type: ignore[arg-type]
                    page_index=page_index,
                    origin_y=origin_y,
                )
            )
    lines.sort(key=lambda item: (item.y0, item.x0))
    if cache is not None:
        cache[page_index] = lines
    return lines


def merge_visual_lines(lines: list[TextLine], *, y_tolerance: float = 3.5) -> list[TextLine]:
    """Merge horizontally separated fragments that lie on the same visual line.

    OCR and multi-block PDFs frequently emit section numbers, titles, and
    right-aligned page numbers as separate text blocks sharing the same y band.
    """
    if len(lines) <= 1:
        return list(lines)

    ordered = sorted(lines, key=lambda item: (item.y0, item.x0))
    rows: list[list[TextLine]] = []
    row_bounds: list[tuple[float, float]] = []

    for line in ordered:
        lh = max(1.0, line.y1 - line.y0)
        placed = False
        if rows:
            ry0, ry1 = row_bounds[-1]
            rh = max(1.0, ry1 - ry0)
            overlap = min(ry1, line.y1) - max(ry0, line.y0)
            if abs(line.y0 - ry0) <= y_tolerance or overlap >= 0.45 * min(rh, lh):
                rows[-1].append(line)
                row_bounds[-1] = (min(ry0, line.y0), max(ry1, line.y1))
                placed = True
        if not placed:
            rows.append([line])
            row_bounds.append((line.y0, line.y1))

    merged: list[TextLine] = []
    for row in rows:
        if len(row) == 1:
            merged.append(row[0])
            continue
        row.sort(key=lambda item: item.x0)
        text = normalize_space(" ".join(item.text for item in row))
        if not text:
            continue
        best = max(row, key=lambda item: item.size)
        flags = 0
        for item in row:
            flags |= item.flags
        bbox = (
            min(item.x0 for item in row),
            min(item.y0 for item in row),
            max(item.x1 for item in row),
            max(item.y1 for item in row),
        )
        merged.append(
            TextLine(
                text=text,
                size=best.size,
                flags=flags,
                font=best.font,
                bbox=bbox,
                page_index=row[0].page_index,
                origin_y=min(item.origin_y for item in row),
            )
        )
    return merged


def iter_document_lines(
    doc: pymupdf.Document,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[TextLine]:
    lines: list[TextLine] = []
    for index, page in enumerate(doc):
        lines.extend(iter_page_lines(page, index, cache=cache))
    return lines


def body_font_size(lines: list[TextLine]) -> float:
    if not lines:
        return 11.0
    weighted: list[float] = []
    for line in lines:
        weight = max(1, len(line.text))
        weighted.extend([line.size] * weight)
    weighted.sort()
    return weighted[len(weighted) // 2]
