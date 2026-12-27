"""Extract text lines with layout attributes from PDF pages."""

from __future__ import annotations

import pymupdf

from pdftoc.models import TextLine
from pdftoc.textutil import normalize_space


def iter_page_lines(page: pymupdf.Page, page_index: int) -> list[TextLine]:
    data = page.get_text("dict")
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
    return lines


def iter_document_lines(doc: pymupdf.Document) -> list[TextLine]:
    lines: list[TextLine] = []
    for index, page in enumerate(doc):
        lines.extend(iter_page_lines(page, index))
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
