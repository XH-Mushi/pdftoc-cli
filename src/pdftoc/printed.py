"""Parse printed Table of Contents pages and detect page offsets."""

from __future__ import annotations

import re
from collections import Counter

import pymupdf

from pdftoc.layout import iter_page_lines
from pdftoc.locate import locate_heading_y
from pdftoc.models import OffsetRule, TextLine, TocEntry
from pdftoc.textutil import normalize_space, normalize_title, roman_to_int, titles_match

_PRINTED_LINE = re.compile(
    r"^(?P<title>.+?)(?:\s*[\.·•…]{2,}\s*|\s{2,}|\s+)(?P<page>\d{1,4}|[ivxlcdm]{1,8})\s*$",
    re.IGNORECASE,
)
_TOC_TITLE = re.compile(
    r"^(?:contents|table of contents|目录|目次)\s*$",
    re.IGNORECASE,
)


def parse_page_token(token: str) -> int | None:
    if token.isdigit():
        value = int(token)
        return value if value > 0 else None
    return roman_to_int(token)


def parse_printed_toc_line(line: TextLine, page_width: float) -> tuple[str, int] | None:
    text = normalize_space(line.text)
    match = _PRINTED_LINE.match(text)
    if not match:
        return None
    title = normalize_space(match.group("title").strip(" .·•…"))
    page = parse_page_token(match.group("page"))
    if not title or page is None:
        return None
    if len(title) < 2:
        return None
    has_leaders = bool(re.search(r"[\.·•…]{2,}", line.text))
    near_right = line.x1 >= page_width * 0.62
    if not has_leaders and not near_right:
        return None
    return title, page


def detect_printed_toc_pages(doc: pymupdf.Document) -> list[int]:
    pages: list[int] = []
    scan_limit = min(doc.page_count, max(8, doc.page_count // 5 + 2))
    for index in range(scan_limit):
        page = doc[index]
        width = float(page.rect.width)
        lines = iter_page_lines(page, index)
        if not lines:
            continue
        parsed = [parse_printed_toc_line(line, width) for line in lines]
        hits = [item for item in parsed if item is not None]
        titled = any(_TOC_TITLE.match(line.text) for line in lines[:6])
        if len(hits) >= 3 or (titled and len(hits) >= 2):
            pages.append(index)
            continue
        if pages and len(hits) >= 2:
            pages.append(index)
            continue
        if pages:
            break
    return pages


def _heading_level_from_title(title: str, raw_line: TextLine | None = None) -> int:
    from pdftoc.headings import numbering_level

    numbered = numbering_level(title)
    if numbered is not None:
        return numbered
    if raw_line is not None and raw_line.x0 > 90:
        return 2
    return 1


def parse_printed_toc(doc: pymupdf.Document) -> list[TocEntry]:
    toc_pages = detect_printed_toc_pages(doc)
    entries: list[TocEntry] = []
    for index in toc_pages:
        page = doc[index]
        width = float(page.rect.width)
        for line in iter_page_lines(page, index):
            if _TOC_TITLE.match(line.text):
                continue
            parsed = parse_printed_toc_line(line, width)
            if parsed is None:
                continue
            title, printed_page = parsed
            level = _heading_level_from_title(title, line)
            if line.x0 > 100:
                level = max(level, 2)
            entries.append(
                TocEntry(
                    level=level,
                    title=title,
                    page=printed_page,
                    printed_page=printed_page,
                )
            )
    if entries and entries[0].level != 1:
        shift = entries[0].level - 1
        for entry in entries:
            entry.level = max(1, entry.level - shift)
    # fix hierarchy jumps
    prev = 0
    for entry in entries:
        if prev and entry.level > prev + 1:
            entry.level = prev + 1
        prev = entry.level
    return entries


def find_title_page(
    doc: pymupdf.Document,
    title: str,
    *,
    start_page: int = 0,
) -> int | None:
    needle = normalize_title(title)
    if not needle:
        return None
    toc_pages = set(detect_printed_toc_pages(doc))
    exact: int | None = None
    fuzzy: int | None = None
    for index in range(start_page, doc.page_count):
        if index in toc_pages:
            continue
        page = doc[index]
        page_height = float(page.rect.height)
        for line in iter_page_lines(page, index):
            if line.y0 > page_height - 40:
                continue
            if parse_printed_toc_line(line, float(page.rect.width)) is not None:
                continue
            line_norm = normalize_title(line.text)
            if line_norm == needle:
                return index + 1
            if titles_match(line.text, title) and exact is None:
                exact = index + 1
        if exact is None and page.search_for(title):
            # search_for can hit body mentions; keep as fallback only
            fuzzy = fuzzy or (index + 1)
        if exact is not None:
            return exact
    return exact or fuzzy


def detect_offsets(
    doc: pymupdf.Document,
    printed_entries: list[TocEntry],
) -> tuple[list[OffsetRule], list[tuple[TocEntry, int]]]:
    toc_pages = detect_printed_toc_pages(doc)
    start = (max(toc_pages) + 1) if toc_pages else 0
    mapped: list[tuple[TocEntry, int]] = []
    deltas: list[int] = []
    for entry in printed_entries:
        printed = entry.printed_page if entry.printed_page is not None else entry.page
        pdf_page = find_title_page(doc, entry.title, start_page=start)
        if pdf_page is None:
            continue
        mapped.append((entry, pdf_page))
        deltas.append(pdf_page - printed)

    if not deltas:
        return [], mapped

    counts = Counter(deltas)
    primary, primary_count = counts.most_common(1)[0]
    rules: list[OffsetRule] = []

    # keep a single global offset when the majority of mapped titles agree
    if primary_count >= max(1, (len(deltas) + 1) // 2):
        rules.append(OffsetRule(offset=primary))
        return rules, mapped

    # cluster by printed page ranges when multiple stable offsets exist
    if len(counts) > 1 and primary_count < len(deltas):
        ranges: list[tuple[int, int, int]] = []
        current_off = None
        range_start = None
        last_printed = None
        for entry, pdf_page in mapped:
            printed = entry.printed_page if entry.printed_page is not None else entry.page
            delta = pdf_page - printed
            if current_off is None:
                current_off = delta
                range_start = printed
                last_printed = printed
                continue
            if delta == current_off:
                last_printed = printed
                continue
            ranges.append((range_start or printed, last_printed or printed, current_off))
            current_off = delta
            range_start = printed
            last_printed = printed
        if current_off is not None and range_start is not None and last_printed is not None:
            ranges.append((range_start, last_printed, current_off))
        if len(ranges) > 1:
            for start_p, end_p, off in ranges:
                rules.append(OffsetRule(offset=off, start=start_p, end=end_p))
            return rules, mapped

    rules.append(OffsetRule(offset=primary))
    return rules, mapped


def apply_printed_mapping(
    doc: pymupdf.Document,
    printed_entries: list[TocEntry],
    mapped: list[tuple[TocEntry, int]],
    rules: list[OffsetRule],
) -> list[TocEntry]:
    mapped_pages = {id(entry): pdf_page for entry, pdf_page in mapped}
    result: list[TocEntry] = []
    for entry in printed_entries:
        printed = entry.printed_page if entry.printed_page is not None else entry.page
        pdf_page = mapped_pages.get(id(entry))
        resolved = _resolve_with_rules(printed, rules)
        # prefer the detected offset when a raw title hit disagrees with the majority
        if pdf_page is None or (rules and pdf_page != resolved):
            pdf_page = resolved
        y_value = None
        if 1 <= pdf_page <= doc.page_count:
            y_value = locate_heading_y(doc[pdf_page - 1], entry.title)
        result.append(
            TocEntry(
                level=entry.level,
                title=entry.title,
                page=pdf_page,
                y=y_value,
                printed_page=printed,
            )
        )
    return result


def _resolve_with_rules(printed: int, rules: list[OffsetRule]) -> int:
    for rule in rules:
        if not rule.is_global and rule.matches(printed):
            return printed + rule.offset
    for rule in rules:
        if rule.is_global:
            return printed + rule.offset
    return printed


def printed_toc_confidence(
    printed_entries: list[TocEntry],
    mapped: list[tuple[TocEntry, int]],
) -> float:
    if len(printed_entries) < 2:
        return 0.0
    return len(mapped) / len(printed_entries)
