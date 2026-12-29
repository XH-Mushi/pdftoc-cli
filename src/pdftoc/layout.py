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
    Uses baseline (origin_y) clustering when available so OCR fragments with
    inflated dot-leader bounding boxes do not chain adjacent rows together.
    """
    if len(lines) <= 1:
        return list(lines)

    use_baseline = all(line.origin_y > 0.0 for line in lines)
    if use_baseline:
        ordered = sorted(lines, key=lambda item: (item.origin_y, item.x0))
    else:
        ordered = sorted(lines, key=lambda item: (item.y0, item.x0))

    heights = sorted(max(1.0, item.y1 - item.y0) for item in ordered)
    median_h = max(6.0, min(24.0, heights[len(heights) // 2]))
    bloated_h = max(18.0, median_h * 2.1)

    rows: list[list[TextLine]] = []
    row_anchors: list[tuple[float, float, float]] = []  # (anchor_oy, anchor_y0, anchor_y1)

    for line in ordered:
        lh = max(1.0, line.y1 - line.y0)
        placed = False
        if rows:
            anchor_oy, ry0, ry1 = row_anchors[-1]
            rh = max(1.0, ry1 - ry0)
            if use_baseline:
                same_row = abs(line.origin_y - anchor_oy) <= max(y_tolerance, 4.0)
            else:
                overlap = min(ry1, line.y1) - max(ry0, line.y0)
                non_bloated = max(rh, lh) <= 2.0 * min(rh, lh) and lh <= bloated_h and rh <= bloated_h
                same_row = abs(line.y0 - ry0) <= y_tolerance or (
                    non_bloated and overlap >= 0.45 * min(rh, lh)
                )
            if same_row:
                rows[-1].append(line)
                n = len(rows[-1])
                new_oy = (anchor_oy * (n - 1) + line.origin_y) / n
                if lh <= bloated_h:
                    if rh > bloated_h:
                        row_anchors[-1] = (new_oy, line.y0, line.y1)
                    else:
                        row_anchors[-1] = (new_oy, min(ry0, line.y0), max(ry1, line.y1))
                else:
                    row_anchors[-1] = (new_oy, ry0, ry1)
                placed = True
        if not placed:
            rows.append([line])
            row_anchors.append((line.origin_y, line.y0, line.y1))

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
        normal_items = [item for item in row if (item.y1 - item.y0) <= bloated_h]
        y_items = normal_items if normal_items else row
        bbox = (
            min(item.x0 for item in row),
            min(item.y0 for item in y_items),
            max(item.x1 for item in row),
            max(item.y1 for item in y_items),
        )
        merged.append(
            TextLine(
                text=text,
                size=best.size,
                flags=flags,
                font=best.font,
                bbox=bbox,
                page_index=row[0].page_index,
                origin_y=sum(item.origin_y for item in row) / len(row),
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
