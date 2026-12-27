"""Auto-extract candidate TOC entries from heading layout and numbering."""

from __future__ import annotations

import re
from collections import Counter

import pymupdf

from pdftoc.layout import body_font_size, iter_document_lines, iter_page_lines
from pdftoc.locate import locate_heading_y
from pdftoc.models import TextLine, TocEntry
from pdftoc.printed import detect_printed_toc_pages, parse_printed_toc_line
from pdftoc.textutil import normalize_space, normalize_title

_CHAPTER_EN = re.compile(
    r"^(?:Chapter|CHAPTER|Part|PART)\s+(?:\d+|[IVXLC]+)\b"
)
_APPENDIX_EN = re.compile(r"^(?:Appendix|APPENDIX)\s+[A-Z0-9]\b")
_CHAPTER_CN = re.compile(r"^第[零〇一二三四五六七八九十百千两0-9]+[章节篇部卷回]")
_APPENDIX_CN = re.compile(r"^附录\s*[A-Z0-9甲乙丙丁戊]?")
_DOTTED_NUM = re.compile(r"^(\d+(?:\.\d+){1,5})(?:\s+|$)")
_SIMPLE_NUM = re.compile(r"^(\d+)(?:\s+|$)")
_SPECIAL_L1 = re.compile(
    r"^(?:Abstract|Preface|Foreword|Contents|Table of Contents|References|"
    r"Bibliography|Acknowledge?ments?|Index|摘要|前言|序言|目录|参考文献|致谢|索引)\b",
    re.IGNORECASE,
)
_LEADER_PAGE = re.compile(r"[\.·•…]{2,}\s*\d+\s*$")


def numbering_level(title: str) -> int | None:
    text = title.strip()
    if _CHAPTER_EN.match(text) or _APPENDIX_EN.match(text):
        return 1
    if _CHAPTER_CN.match(text) or _APPENDIX_CN.match(text):
        return 1
    if _SPECIAL_L1.match(text):
        return 1
    dotted = _DOTTED_NUM.match(text)
    if dotted:
        return dotted.group(1).count(".") + 1
    simple = _SIMPLE_NUM.match(text)
    if simple and len(text) <= 80:
        rest = text[simple.end() :].strip()
        if rest and not rest[0].isdigit():
            return 1
    return None


def _is_header_or_footer(line: TextLine, page_height: float) -> bool:
    return line.y0 < 36 or line.y1 > page_height - 36


def _repeated_margin_texts(doc: pymupdf.Document) -> set[str]:
    counter: Counter[str] = Counter()
    for index, page in enumerate(doc):
        height = float(page.rect.height)
        seen: set[str] = set()
        for line in iter_page_lines(page, index):
            if _is_header_or_footer(line, height):
                key = normalize_title(line.text)
                if key and key not in seen:
                    counter[key] += 1
                    seen.add(key)
    threshold = max(2, doc.page_count // 3)
    return {text for text, count in counter.items() if count >= threshold}


def _looks_like_toc_line(line: TextLine, page_width: float) -> bool:
    if _LEADER_PAGE.search(line.text):
        return True
    parsed = parse_printed_toc_line(line, page_width)
    return parsed is not None


def _is_heading_candidate(
    line: TextLine,
    *,
    body_size: float,
    page_width: float,
    page_height: float,
    repeated: set[str],
    on_toc_page: bool,
) -> bool:
    text = line.text.strip()
    if len(text) < 2 or len(text) > 140:
        return False
    if _is_header_or_footer(line, page_height) and normalize_title(text) in repeated:
        return False
    if on_toc_page and _looks_like_toc_line(line, page_width):
        return False
    if _LEADER_PAGE.search(text):
        return False
    numbered = numbering_level(text)
    larger = line.size >= body_size + 1.4 or line.size >= body_size * 1.18
    bold_short = line.is_bold and line.size >= body_size - 0.2 and len(text) <= 90
    if numbered is not None:
        return True
    if larger and len(text) <= 120:
        return True
    if bold_short and len(text.split()) <= 16:
        return True
    return False


def _size_levels(heading_sizes: list[float], body_size: float) -> dict[float, int]:
    unique = sorted({round(size, 1) for size in heading_sizes if size >= body_size + 0.8}, reverse=True)
    mapping: dict[float, int] = {}
    for index, size in enumerate(unique[:6], start=1):
        mapping[size] = index
    return mapping


def extract_headings(doc: pymupdf.Document) -> list[TocEntry]:
    toc_pages = set(detect_printed_toc_pages(doc))
    all_lines = iter_document_lines(doc)
    body_size = body_font_size(all_lines)
    repeated = _repeated_margin_texts(doc)

    candidates: list[tuple[TextLine, float, float]] = []
    for index, page in enumerate(doc):
        width = float(page.rect.width)
        height = float(page.rect.height)
        on_toc = index in toc_pages
        if on_toc:
            continue
        for line in iter_page_lines(page, index):
            if _is_heading_candidate(
                line,
                body_size=body_size,
                page_width=width,
                page_height=height,
                repeated=repeated,
                on_toc_page=on_toc,
            ):
                candidates.append((line, width, height))

    size_map = _size_levels([item[0].size for item in candidates], body_size)
    entries: list[TocEntry] = []
    seen: set[tuple[int, str]] = set()
    for line, _width, _height in candidates:
        title = normalize_space(line.text)
        key = (line.page_index, normalize_title(title))
        if key in seen:
            continue
        seen.add(key)
        numbered = numbering_level(title)
        size_level = size_map.get(round(line.size, 1))
        if numbered is not None:
            level = numbered
        elif size_level is not None:
            level = size_level
        elif line.is_bold:
            level = 2 if entries and entries[-1].level == 1 else 1
        else:
            continue
        if entries and level > entries[-1].level + 1:
            level = entries[-1].level + 1
        y_value = locate_heading_y(doc[line.page_index], title)
        if y_value is None:
            y_value = max(0.0, line.y0 - 2.0)
        entries.append(
            TocEntry(
                level=level,
                title=title,
                page=line.page_index + 1,
                y=y_value,
            )
        )
    if entries and entries[0].level != 1:
        shift = entries[0].level - 1
        for entry in entries:
            entry.level = max(1, entry.level - shift)
    return entries
