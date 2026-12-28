"""Parse printed Table of Contents pages and detect page offsets."""

from __future__ import annotations

import re
from collections import Counter

import pymupdf

from pdftoc.layout import iter_page_lines, merge_visual_lines
from pdftoc.locate import locate_heading_y
from pdftoc.models import OffsetRule, TextLine, TocEntry
from pdftoc.pagescan import extract_page_texts
from pdftoc.textutil import normalize_space, normalize_title, roman_to_int

_LEADER_RUN_PATTERN = r'(?:[\.·•…][\s\.·•…,"\'\`~;:]*[\.·•…][\s\.·•…,"\'\`~;:]*)'
_LEADER_SEARCH = re.compile(_LEADER_RUN_PATTERN)
_TRAILING_LEADER_NOISE = re.compile(r'(?:\s*[\.·•…,"\'\`~;:]\s*)+$')
_PRINTED_LINE = re.compile(
    rf"^(?P<title>.+?)(?:\s*{_LEADER_RUN_PATTERN}\s*|\s{{2,}}|\s+)(?P<page>\d{{1,4}}|[ivxlcdm]{{1,8}})\s*$",
    re.IGNORECASE,
)
_STANDALONE_PAGE = re.compile(r"^(?P<page>\d{1,4}|[ivxlcdm]{1,8})$", re.IGNORECASE)
_TOC_TITLE = re.compile(
    r"^(?:contents|table of contents|目录|目次)\s*$",
    re.IGNORECASE,
)
_TOC_HEADER = re.compile(
    r"^(?:(?:[ivxlcdm]{1,8}|\d{1,4})\s+)?(?:contents|table of contents|目录|目次)(?:\s+(?:[ivxlcdm]{1,8}|\d{1,4}))?\s*$",
    re.IGNORECASE,
)
_SECTION_NUM_PREFIX = re.compile(
    r"^(?:(?:Chapter|Part|Appendix)\s+)?([A-Z]\.\d+(?:\.\d+)*|\d+(?:\.\d+)*\.?|[A-Z]\d+\.?)(?:\s+|$)",
    re.IGNORECASE,
)
_BACKMATTER_TITLE = re.compile(
    r"^(?:references|bibliography|index|subject\s+index|author\s+index|appendices|appendix|参考文献|索引)\b",
    re.IGNORECASE,
)


def parse_page_token(token: str) -> int | None:
    if token.isdigit():
        value = int(token)
        return value if value > 0 else None
    return roman_to_int(token)


def clean_toc_title(raw: str) -> str:
    cleaned = _TRAILING_LEADER_NOISE.sub("", raw)
    return normalize_space(cleaned.strip(" .·•…,\"'~;:"))


def is_toc_header_or_footer(line: TextLine, page_height: float) -> bool:
    text = normalize_space(line.text)
    if not text:
        return True
    if _TOC_TITLE.match(text):
        return True
    in_margin = line.y0 < 58.0 or line.y1 > page_height - 42.0
    if in_margin:
        if _TOC_HEADER.match(text):
            return True
        if _STANDALONE_PAGE.match(text):
            return True
    return False


def parse_printed_toc_line(line: TextLine, page_width: float) -> tuple[str, int] | None:
    text = normalize_space(line.text)
    if _TOC_HEADER.match(text):
        return None
    match = _PRINTED_LINE.match(text)
    if not match:
        return None
    title = clean_toc_title(match.group("title"))
    page = parse_page_token(match.group("page"))
    if not title or page is None:
        return None
    if len(title) < 2:
        return None
    has_leaders = bool(_LEADER_SEARCH.search(line.text))
    near_right = line.x1 >= page_width * 0.62
    if not has_leaders and not near_right:
        return None
    return title, page


def _combine_text_lines(lines: list[TextLine], text_override: str | None = None) -> TextLine:
    first = lines[0]
    text = text_override if text_override is not None else normalize_space(" ".join(item.text for item in lines))
    best = max(lines, key=lambda item: item.size)
    flags = 0
    for item in lines:
        flags |= item.flags
    bbox = (
        min(item.x0 for item in lines),
        min(item.y0 for item in lines),
        max(item.x1 for item in lines),
        max(item.y1 for item in lines),
    )
    return TextLine(
        text=text,
        size=best.size,
        flags=flags,
        font=best.font,
        bbox=bbox,
        page_index=first.page_index,
        origin_y=min(item.origin_y for item in lines),
    )


def iter_printed_toc_items(
    page: pymupdf.Page,
    page_index: int,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[tuple[str, int, TextLine]]:
    """Extract (title, printed_page, merged_TextLine) items from one TOC page.

    Handles:
    - horizontally split fragments on the same visual line (e.g. section number,
      title, and right-aligned page number in separate OCR blocks)
    - OCR noise inside dot leaders (spaced dots, stray quotes/commas)
    - title line followed by a standalone page number on the next line
    - multi-line wrapped TOC titles
    """
    width = float(page.rect.width)
    height = float(page.rect.height)
    raw_lines = iter_page_lines(page, page_index, cache=cache)
    visual = merge_visual_lines(raw_lines)

    items: list[tuple[str, int, TextLine]] = []
    pending: list[TextLine] = []
    i = 0
    while i < len(visual):
        line = visual[i]
        if is_toc_header_or_footer(line, height):
            pending.clear()
            i += 1
            continue

        parsed = parse_printed_toc_line(line, width)
        if parsed is not None:
            title, page_num = parsed
            if pending:
                prefix_text = normalize_space(" ".join(clean_toc_title(p.text) for p in pending))
                full_title = normalize_space(f"{prefix_text} {title}") if prefix_text else title
                combined = _combine_text_lines([*pending, line], text_override=full_title)
                pending.clear()
                items.append((full_title, page_num, combined))
            else:
                items.append((title, page_num, line))
            i += 1
            continue

        # Check title line + standalone page number on the very next visual line
        if i + 1 < len(visual):
            nxt = visual[i + 1]
            nxt_text = normalize_space(nxt.text)
            if (
                not is_toc_header_or_footer(nxt, height)
                and _STANDALONE_PAGE.match(nxt_text)
                and (nxt.y0 - line.y1) <= 18.0
                and (_LEADER_SEARCH.search(line.text) or nxt.x0 >= width * 0.62)
            ):
                page_num = parse_page_token(nxt_text)
                title = clean_toc_title(line.text)
                if page_num is not None and len(title) >= 2:
                    all_lines = [*pending, line, nxt]
                    if pending:
                        prefix_text = normalize_space(" ".join(clean_toc_title(p.text) for p in pending))
                        title = normalize_space(f"{prefix_text} {title}") if prefix_text else title
                        pending.clear()
                    combined = _combine_text_lines(all_lines, text_override=title)
                    items.append((title, page_num, combined))
                    i += 2
                    continue

        # Buffer potential wrapped title continuation line (no leaders, no standalone page)
        text = normalize_space(line.text)
        if (
            len(text) >= 2
            and not _STANDALONE_PAGE.match(text)
            and not _LEADER_SEARCH.search(text)
            and (not pending or (line.y0 - pending[-1].y1) <= 18.0)
            and len(pending) < 3
        ):
            pending.append(line)
        else:
            pending.clear()
        i += 1

    return items


def detect_printed_toc_pages(
    doc: pymupdf.Document,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[int]:
    pages: list[int] = []
    scan_limit = min(doc.page_count, max(8, doc.page_count // 5 + 2))
    for index in range(scan_limit):
        page = doc[index]
        raw_lines = iter_page_lines(page, index, cache=cache)
        if not raw_lines:
            continue
        visual = merge_visual_lines(raw_lines)
        hits = iter_printed_toc_items(page, index, cache=cache)
        titled = any(_TOC_HEADER.match(normalize_space(line.text)) for line in visual[:6])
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
    if raw_line is not None and raw_line.x0 > 95:
        return 2
    return 1


def parse_printed_toc(
    doc: pymupdf.Document,
    *,
    toc_pages: list[int] | None = None,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[TocEntry]:
    page_cache = cache if cache is not None else {}
    pages = toc_pages if toc_pages is not None else detect_printed_toc_pages(doc, cache=page_cache)
    entries: list[TocEntry] = []
    for index in pages:
        page = doc[index]
        for title, printed_page, line in iter_printed_toc_items(page, index, cache=page_cache):
            level = _heading_level_from_title(title, line)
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


def _extract_page_norm_lines(doc: pymupdf.Document) -> list[list[str]]:
    """Extract and normalize plain-text lines once per page (fast: ~0.5s for 500p)."""
    result: list[list[str]] = []
    for raw in extract_page_texts(doc):
        lines = [normalize_title(ln) for ln in raw.splitlines()]
        result.append([ln for ln in lines if ln])
    return result


def _strip_section_prefix(title: str) -> tuple[str | None, str]:
    match = _SECTION_NUM_PREFIX.match(title.strip())
    if not match:
        return None, title.strip()
    num = match.group(1).rstrip(".").casefold()
    rest = title.strip()[match.end() :].strip()
    return num, rest


def _find_title_page_in_texts(
    page_norm_lines: list[list[str]],
    title: str,
    *,
    start_page: int = 0,
    toc_pages: set[int] | None = None,
    expected_page: int | None = None,
) -> tuple[int | None, bool]:
    """Search pre-extracted normalized page lines for a heading title.

    Returns (1-based pdf_page or None, is_exact_line_match).
    """
    needle = normalize_title(title)
    if not needle:
        return None, False
    skip = toc_pages or set()
    num_prefix, text_rest = _strip_section_prefix(title)
    rest_norm = normalize_title(text_rest) if text_rest else ""

    n_pages = len(page_norm_lines)
    if expected_page is not None and start_page < n_pages:
        window_start = max(start_page, expected_page - 1 - 6)
        window_end = min(n_pages, expected_page - 1 + 7)
        order = list(range(window_start, window_end))
        order.extend(idx for idx in range(start_page, n_pages) if idx < window_start or idx >= window_end)
    else:
        order = list(range(start_page, n_pages))

    fuzzy_hit: int | None = None
    for index in order:
        if index in skip:
            continue
        lines = page_norm_lines[index]
        scan_lines = lines[:-1] if len(lines) > 2 else lines
        for line_idx, line_norm in enumerate(scan_lines):
            if line_norm == needle:
                return index + 1, True
            if line_idx + 1 < len(scan_lines):
                joined = line_norm + scan_lines[line_idx + 1]
                if joined == needle:
                    return index + 1, True
                if len(needle) >= 10 and needle in joined and len(joined) <= len(needle) + 12:
                    if fuzzy_hit is None:
                        fuzzy_hit = index + 1
            if fuzzy_hit is None and len(needle) >= 6:
                if abs(len(line_norm) - len(needle)) <= max(10, len(needle) // 3):
                    if needle in line_norm or (len(line_norm) >= 8 and line_norm in needle):
                        fuzzy_hit = index + 1
                    elif num_prefix and rest_norm and len(rest_norm) >= 6:
                        num_norm = normalize_title(num_prefix)
                        if line_norm.startswith(num_norm) and rest_norm[: min(12, len(rest_norm))] in line_norm:
                            fuzzy_hit = index + 1
    return fuzzy_hit, False


def find_title_page(
    doc: pymupdf.Document,
    title: str,
    *,
    start_page: int = 0,
    toc_pages: set[int] | None = None,
    page_norm_lines: list[list[str]] | None = None,
) -> int | None:
    skip = toc_pages if toc_pages is not None else set(detect_printed_toc_pages(doc))
    norm_lines = page_norm_lines if page_norm_lines is not None else _extract_page_norm_lines(doc)
    page, _exact = _find_title_page_in_texts(
        norm_lines,
        title,
        start_page=start_page,
        toc_pages=skip,
    )
    return page


def _select_sample_entries(printed_entries: list[TocEntry], max_samples: int = 36) -> list[TocEntry]:
    if len(printed_entries) <= max_samples:
        return list(printed_entries)
    selected: list[TocEntry] = []
    seen_ids: set[int] = set()

    def _add(entry: TocEntry) -> None:
        eid = id(entry)
        if eid not in seen_ids:
            seen_ids.add(eid)
            selected.append(entry)

    for entry in printed_entries:
        if entry.level == 1 or _BACKMATTER_TITLE.match(entry.title):
            _add(entry)
    remaining = max(0, max_samples - len(selected))
    if remaining > 0:
        step = max(1, len(printed_entries) // remaining)
        for idx in range(0, len(printed_entries), step):
            _add(printed_entries[idx])
            if len(selected) >= max_samples:
                break
    for entry in printed_entries[-3:]:
        _add(entry)
    order = {id(e): i for i, e in enumerate(printed_entries)}
    selected.sort(key=lambda e: order[id(e)])
    return selected


def detect_offsets(
    doc: pymupdf.Document,
    printed_entries: list[TocEntry],
    *,
    toc_pages: list[int] | None = None,
    cache: dict[int, list[TextLine]] | None = None,
) -> tuple[list[OffsetRule], list[tuple[TocEntry, int]]]:
    pages = toc_pages if toc_pages is not None else detect_printed_toc_pages(doc, cache=cache)
    toc_page_set = set(pages)
    start = (max(pages) + 1) if pages else 0

    page_norm_lines = _extract_page_norm_lines(doc)
    samples = _select_sample_entries(printed_entries)

    raw_mapped: list[tuple[TocEntry, int, bool]] = []
    deltas: list[int] = []

    for entry in samples:
        printed = entry.printed_page if entry.printed_page is not None else entry.page
        pdf_page, is_exact = _find_title_page_in_texts(
            page_norm_lines,
            entry.title,
            start_page=start,
            toc_pages=toc_page_set,
        )
        if pdf_page is None:
            continue
        delta = pdf_page - printed
        raw_mapped.append((entry, pdf_page, is_exact))
        deltas.append(delta)

    if not deltas:
        return [], []

    exact_deltas = [
        pdf_page - (e.printed_page if e.printed_page is not None else e.page)
        for e, pdf_page, ex in raw_mapped
        if ex
    ]
    counts = Counter(exact_deltas if len(exact_deltas) >= 2 else deltas)
    primary, _primary_count = counts.most_common(1)[0]

    verified: list[tuple[TocEntry, int, bool]] = []
    for entry, pdf_page, is_exact in raw_mapped:
        printed = entry.printed_page if entry.printed_page is not None else entry.page
        delta = pdf_page - printed
        if abs(delta - primary) > 15:
            expected = printed + primary
            if 1 <= expected <= doc.page_count:
                retry_page, retry_exact = _find_title_page_in_texts(
                    page_norm_lines,
                    entry.title,
                    start_page=max(start, expected - 6),
                    toc_pages=toc_page_set,
                    expected_page=expected,
                )
                if retry_page is not None and abs((retry_page - printed) - primary) <= 10:
                    pdf_page, is_exact = retry_page, retry_exact
                    delta = pdf_page - printed
        if abs(delta - primary) <= 15:
            verified.append((entry, pdf_page, is_exact))

    if not verified:
        verified = raw_mapped

    mapped: list[tuple[TocEntry, int]] = [(e, p) for e, p, _ in verified]
    rules: list[OffsetRule] = [OffsetRule(offset=primary)]

    runs: list[list[tuple[TocEntry, int, bool, int]]] = []
    for entry, pdf_page, is_exact in verified:
        printed = entry.printed_page if entry.printed_page is not None else entry.page
        delta = pdf_page - printed
        if runs and runs[-1][0][3] == delta:
            runs[-1].append((entry, pdf_page, is_exact, delta))
        else:
            runs.append([(entry, pdf_page, is_exact, delta)])

    max_printed = max(
        (e.printed_page if e.printed_page is not None else e.page) for e in printed_entries
    )
    for run_idx, run in enumerate(runs):
        delta = run[0][3]
        if delta == primary:
            continue
        is_supported = len(run) >= 2
        is_backmatter_exact = (
            len(run) == 1
            and run_idx == len(runs) - 1
            and run[0][2]
            and abs(delta - primary) <= 3
            and (run[0][0].level == 1 or bool(_BACKMATTER_TITLE.match(run[0][0].title)))
        )
        if is_supported or is_backmatter_exact:
            start_p = run[0][0].printed_page if run[0][0].printed_page is not None else run[0][0].page
            end_p = (
                max_printed
                if run_idx == len(runs) - 1
                else (run[-1][0].printed_page if run[-1][0].printed_page is not None else run[-1][0].page)
            )
            if start_p <= end_p:
                rules.append(OffsetRule(offset=delta, start=start_p, end=end_p))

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
    sample_size = min(len(printed_entries), 36)
    return min(1.0, len(mapped) / max(1, sample_size))
