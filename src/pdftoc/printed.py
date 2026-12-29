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

_LEADER_RUN_PATTERN = r'(?:[\.·•…][\s\.·•…,"\'`~;:]*[\.·•…][\s\.·•…,"\'`~;:]*)'
_LEADER_SEARCH = re.compile(_LEADER_RUN_PATTERN)
_TRAILING_LEADER_NOISE = re.compile(r'(?:\s*[\.·•…,"\'`~;:]\s*)+$')
_PRINTED_LINE = re.compile(
    rf"^(?P<title>.+?)(?:\s*{_LEADER_RUN_PATTERN}\s*|\s{{2,}}|\s+)\.?(?P<page>\d{{1,4}}|[ivxlcdm]{{1,8}})(?:\s*,\s*\d{{1,4}})?\.?\s*$",
    re.IGNORECASE,
)
_OCR_PAGE_CANDIDATE = re.compile(
    rf"^(?P<title>.+?)(?:\s*{_LEADER_RUN_PATTERN}\s*|\s{{2,}}|\s+)(?P<token>[A-Za-z0-9|]{{1,4}})\.?\s*$",
)
_STANDALONE_PAGE = re.compile(r"^\.?(?P<page>\d{1,4}|[ivxlcdm]{1,8})\.?$", re.IGNORECASE)
_TOC_TITLE = re.compile(
    r"^(?:contents|table of contents|目录|目次)[.,:;]?\s*$",
    re.IGNORECASE,
)
_TOC_HEADER = re.compile(
    r"^(?:(?:[ivxlcdm]{1,8}|\d{1,4})\s+)?(?:contents|table of contents|目录|目次)[.,:;]?(?:\s+(?:[ivxlcdm]{1,8}|\d{1,4}))?[.,:;]?\s*$",
    re.IGNORECASE,
)
_TOC_COLUMN_HEADER = re.compile(
    r"^(?:(?:section|sec\.?|art\.?|article|chap\.?|chapter|no\.?|number|part|paet)\s+page|page|pages|p\.?)[.,:;]?\s*$",
    re.IGNORECASE,
)
_STRUCTURAL_ROMAN_ONLY = re.compile(
    r"^(?:part|paet|paht|chapter|qhapter|book|section|appendix|volume|vol\.?)\s+[ivxlcdm]{1,6}[.,:;]?\s*$",
    re.IGNORECASE,
)
_CHAPTER_PREFIX = re.compile(
    r"^(?:chapter|qhapter|part|paet|book|appendix|第[零〇一二三四五六七八九十百千两0-9]+[章节篇部卷])\b",
    re.IGNORECASE,
)
_NUMBERED_ENTRY_PREFIX = re.compile(
    r"^(?:\d+(?:[\.\-]\d+)*\.?\s+|[A-Z]\.\d+\s+)",
)
_SECTION_NUM_PREFIX = re.compile(
    r"^(?:(?:Chapter|Part|Appendix)\s+)?([A-Z]\.\d+(?:\.\d+)*|\d+(?:\.\d+)*\.?|[A-Z]\d+\.?)(?:\s+|$)",
    re.IGNORECASE,
)
_BACKMATTER_TITLE = re.compile(
    r"^(?:references|bibliography|index|subject\s+index|author\s+index|appendices|appendix|参考文献|索引)\b",
    re.IGNORECASE,
)

_OCR_CHAR_DIGITS: dict[str, tuple[str, ...]] = {
    "I": ("1",), "l": ("1",), "i": ("1",), "j": ("1", "2"), "X": ("1",), "|": ("1",),
    "O": ("0",), "o": ("0",), "D": ("0",), "Q": ("0",),
    "S": ("5",), "s": ("5",),
    "g": ("9", "6"), "q": ("9", "0"), "G": ("6",), "b": ("6",),
    "B": ("8",), "Z": ("2",), "z": ("2",), "T": ("7",), "A": ("4",),
}
_DIGIT_CONFUSIONS: dict[str, tuple[str, ...]] = {
    "8": ("3", "6", "5", "0"),
    "3": ("8", "5"),
    "6": ("8", "5", "0"),
    "5": ("6", "8", "3"),
    "0": ("6", "8", "9"),
    "9": ("4", "0", "8"),
    "4": ("9", "1"),
    "7": ("1", "2"),
    "1": ("7", "4"),
    "2": ("7",),
}


def parse_page_token(token: str) -> int | None:
    cleaned = token.strip().strip(".")
    if not cleaned:
        return None
    if cleaned.isdigit():
        value = int(cleaned)
        return value if value > 0 else None
    return roman_to_int(cleaned)


def clean_toc_title(raw: str) -> str:
    cleaned = _TRAILING_LEADER_NOISE.sub("", raw)
    cleaned = normalize_space(cleaned.strip(" .·•…,\"\'~;:"))
    # Strip stray leading column header fragments if OCR merged them
    cleaned = re.sub(r"^(?:Art\.|SECTION)\s+Page\s+", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def is_toc_header_or_footer(line: TextLine, page_height: float) -> bool:
    text = normalize_space(line.text)
    if not text:
        return True
    if _TOC_TITLE.match(text) or _TOC_HEADER.match(text) or _TOC_COLUMN_HEADER.match(text):
        return True
    in_margin = line.y0 < 58.0 or line.y1 > page_height - 42.0
    if in_margin:
        if _STANDALONE_PAGE.match(text):
            return True
    return False


def _looks_like_synopsis(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if stripped.endswith(".") and (". " in stripped[:-1] or "; " in stripped[:-1]):
        return True
    return False


def parse_printed_toc_line(line: TextLine, page_width: float) -> tuple[str, int] | None:
    text = normalize_space(line.text)
    if _TOC_HEADER.match(text) or _TOC_COLUMN_HEADER.match(text) or _STRUCTURAL_ROMAN_ONLY.match(text):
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
    if _TOC_HEADER.match(title) or _TOC_COLUMN_HEADER.match(title):
        return None
    has_leaders = bool(_LEADER_SEARCH.search(line.text))
    near_right = line.x1 >= page_width * 0.62
    if not has_leaders and not near_right:
        return None
    return title, page


def _parse_ocr_corrupted_toc_line(line: TextLine, page_width: float) -> tuple[str, str] | None:
    """Detect a TOC line whose trailing page number was OCR-corrupted to letters."""
    text = normalize_space(line.text)
    if _TOC_HEADER.match(text) or _TOC_COLUMN_HEADER.match(text) or _STRUCTURAL_ROMAN_ONLY.match(text):
        return None
    if line.x1 < page_width * 0.80:
        return None
    match = _OCR_PAGE_CANDIDATE.match(text)
    if not match:
        return None
    token = match.group("token")
    if token.isdigit():
        return None
    if not all(ch.isdigit() or ch in _OCR_CHAR_DIGITS for ch in token):
        return None
    title = clean_toc_title(match.group("title"))
    if len(title) < 4:
        return None
    # Require either a numbered section prefix or dot leaders to avoid matching normal prose
    if not (_NUMBERED_ENTRY_PREFIX.match(title) or _LEADER_SEARCH.search(line.text)):
        return None
    return title, token


def _decode_ocr_page_token(token: str, low: int, high: int) -> int | None:
    if low > high:
        return None
    # Generate all possible digit strings from _OCR_CHAR_DIGITS
    options: list[str] = [""]
    for ch in token:
        if ch.isdigit():
            choices = (ch,)
        elif ch in _OCR_CHAR_DIGITS:
            choices = _OCR_CHAR_DIGITS[ch]
        else:
            return None
        options = [prefix + c for prefix in options for c in choices]
        if len(options) > 32:
            return None
    valid = sorted({int(opt) for opt in options if opt.isdigit() and low <= int(opt) <= high and int(opt) > 0})
    if not valid:
        return None
    if len(valid) == 1:
        return valid[0]
    # For 1-char tokens, require a tight bracket so we do not guess wildly
    if len(token) == 1 and (high - low) > 6:
        return None
    mid = (low + high) / 2.0
    return min(valid, key=lambda v: abs(v - mid))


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


def _iter_printed_toc_raw(
    page: pymupdf.Page,
    page_index: int,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[tuple[str, int | str, TextLine]]:
    """Extract (title, printed_page_or_ocr_token, merged_TextLine) from one TOC page."""
    width = float(page.rect.width)
    height = float(page.rect.height)
    raw_lines = iter_page_lines(page, page_index, cache=cache)
    visual = merge_visual_lines(raw_lines)

    items: list[tuple[str, int | str, TextLine]] = []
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
                first_pending = clean_toc_title(pending[0].text)
                if _CHAPTER_PREFIX.match(first_pending) and _NUMBERED_ENTRY_PREFIX.match(title):
                    # Emit chapter heading separately on the page of its first section
                    chap_title = normalize_space(" ".join(clean_toc_title(p.text) for p in pending))
                    chap_line = _combine_text_lines(pending, text_override=chap_title)
                    pending.clear()
                    if chap_title:
                        items.append((chap_title, page_num, chap_line))
                    items.append((title, page_num, line))
                elif _CHAPTER_PREFIX.match(title) or _NUMBERED_ENTRY_PREFIX.match(title):
                    # New chapter or numbered section: do not glue prior synopsis/banner onto it
                    pending.clear()
                    items.append((title, page_num, line))
                else:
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
                    if pending and _CHAPTER_PREFIX.match(clean_toc_title(pending[0].text)) and _NUMBERED_ENTRY_PREFIX.match(title):
                        chap_title = normalize_space(" ".join(clean_toc_title(p.text) for p in pending))
                        chap_line = _combine_text_lines(pending, text_override=chap_title)
                        pending.clear()
                        if chap_title:
                            items.append((chap_title, page_num, chap_line))
                        combined = _combine_text_lines([line, nxt], text_override=title)
                        items.append((title, page_num, combined))
                    elif pending and (_CHAPTER_PREFIX.match(title) or _NUMBERED_ENTRY_PREFIX.match(title)):
                        pending.clear()
                        combined = _combine_text_lines([line, nxt], text_override=title)
                        items.append((title, page_num, combined))
                    else:
                        all_lines = [*pending, line, nxt]
                        if pending:
                            prefix_text = normalize_space(" ".join(clean_toc_title(p.text) for p in pending))
                            title = normalize_space(f"{prefix_text} {title}") if prefix_text else title
                            pending.clear()
                        combined = _combine_text_lines(all_lines, text_override=title)
                        items.append((title, page_num, combined))
                    i += 2
                    continue

        # Check OCR-corrupted trailing page token (resolved later using neighbor pages)
        corrupted = _parse_ocr_corrupted_toc_line(line, width)
        if corrupted is not None:
            title, token = corrupted
            if pending and (_CHAPTER_PREFIX.match(title) or _NUMBERED_ENTRY_PREFIX.match(title)):
                pending.clear()
            elif pending:
                prefix_text = normalize_space(" ".join(clean_toc_title(p.text) for p in pending))
                title = normalize_space(f"{prefix_text} {title}") if prefix_text else title
                line = _combine_text_lines([*pending, line], text_override=title)
                pending.clear()
            items.append((title, token, line))
            i += 1
            continue

        # Buffer potential wrapped title continuation or unnumbered chapter heading
        text = normalize_space(line.text)
        if _looks_like_synopsis(text):
            pending.clear()
        elif (
            len(text) >= 2
            and not _STANDALONE_PAGE.match(text)
            and not _LEADER_SEARCH.search(text)
            and (not pending or (line.y0 - pending[-1].y1) <= 22.0)
            and len(pending) < 3
        ):
            pending.append(line)
        else:
            pending.clear()
        i += 1

    return items


def iter_printed_toc_items(
    page: pymupdf.Page,
    page_index: int,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[tuple[str, int, TextLine]]:
    """Extract (title, printed_page, merged_TextLine) items from one TOC page."""
    raw = _iter_printed_toc_raw(page, page_index, cache=cache)
    return [(title, page_num, line) for title, page_num, line in raw if isinstance(page_num, int)]


def detect_printed_toc_pages(
    doc: pymupdf.Document,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[int]:
    scan_limit = min(doc.page_count, max(8, doc.page_count // 5 + 2))
    clusters: list[tuple[list[int], int, bool]] = []  # (pages, total_hits, has_title)
    cur_pages: list[int] = []
    cur_hits = 0
    cur_titled = False
    gap = 0

    def _flush() -> None:
        nonlocal cur_pages, cur_hits, cur_titled, gap
        if cur_pages:
            clusters.append((cur_pages, cur_hits, cur_titled))
            cur_pages = []
            cur_hits = 0
            cur_titled = False
            gap = 0

    for index in range(scan_limit):
        page = doc[index]
        raw_lines = iter_page_lines(page, index, cache=cache)
        if not raw_lines:
            if cur_pages:
                gap += 1
                if gap > 2:
                    _flush()
            continue
        visual = merge_visual_lines(raw_lines)
        hits = iter_printed_toc_items(page, index, cache=cache)
        titled = any(_TOC_HEADER.match(normalize_space(line.text)) for line in visual[:6])
        n_hits = len(hits)

        if not cur_pages:
            if n_hits >= 3 or (titled and n_hits >= 2):
                cur_pages = [index]
                cur_hits = n_hits
                cur_titled = titled
                gap = 0
            continue

        # Already inside a candidate TOC cluster
        if gap == 0 and (n_hits >= 2 or (titled and n_hits >= 1)):
            cur_pages.append(index)
            cur_hits += n_hits
            cur_titled = cur_titled or titled
            continue
        if gap > 0 and (n_hits >= 5 or (titled and n_hits >= 2)):
            cur_pages.append(index)
            cur_hits += n_hits
            cur_titled = cur_titled or titled
            gap = 0
            continue

        gap += 1
        if gap > 2:
            _flush()
            # Re-check this page as a potential start of a new cluster
            if n_hits >= 3 or (titled and n_hits >= 2):
                cur_pages = [index]
                cur_hits = n_hits
                cur_titled = titled
                gap = 0

    _flush()
    if not clusters:
        return []
    # Prefer clusters with an explicit CONTENTS header and the most TOC items
    best = max(clusters, key=lambda c: (1 if c[2] else 0, c[1], len(c[0])))
    return best[0]


def _heading_level_from_title(title: str, raw_line: TextLine | None = None) -> int:
    from pdftoc.headings import numbering_level

    if _CHAPTER_PREFIX.match(title.strip()):
        return 1
    numbered = numbering_level(title)
    if numbered is not None:
        return numbered
    if raw_line is not None and raw_line.x0 > 95:
        return 2
    return 1


def _fix_single_digit_ocr(page_num: int, low: int, high: int, max_page: int) -> int | None:
    s = str(page_num)
    candidates: list[int] = []
    for idx, ch in enumerate(s):
        for alt in _DIGIT_CONFUSIONS.get(ch, ()):
            cand_str = s[:idx] + alt + s[idx + 1 :]
            if cand_str.startswith("0"):
                continue
            cand = int(cand_str)
            if 1 <= cand <= max_page and low <= cand <= high:
                candidates.append(cand)
    if not candidates:
        return None
    mid = (low + high) / 2.0
    return min(set(candidates), key=lambda v: abs(v - mid))


def _repair_printed_pages(entries: list[TocEntry], max_page: int) -> list[TocEntry]:
    """Repair isolated OCR page-number spikes and out-of-range values conservatively."""
    if not entries:
        return entries
    pages = [e.printed_page if e.printed_page is not None else e.page for e in entries]
    n = len(pages)
    for i, p in enumerate(pages):
        prev_p = next((pages[j] for j in range(i - 1, max(-1, i - 4), -1) if 1 <= pages[j] <= max_page), None)
        next_p = next((pages[j] for j in range(i + 1, min(n, i + 4)) if 1 <= pages[j] <= max_page), None)
        is_oob = p > max_page or p < 1
        is_spike = (
            prev_p is not None
            and next_p is not None
            and prev_p <= next_p
            and (p < prev_p - 5 or p > next_p + 5)
        )
        if not is_oob and not is_spike:
            continue
        low = prev_p if prev_p is not None else 1
        high = next_p if (next_p is not None and next_p >= low) else max_page
        fixed = _fix_single_digit_ocr(p, low, high, max_page)
        if fixed is not None:
            pages[i] = fixed
            entries[i].page = fixed
            entries[i].printed_page = fixed
        elif is_oob:
            fallback = prev_p if prev_p is not None else (next_p if next_p is not None else max_page)
            pages[i] = fallback
            entries[i].page = fallback
            entries[i].printed_page = fallback
    return entries


def parse_printed_toc(
    doc: pymupdf.Document,
    *,
    toc_pages: list[int] | None = None,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[TocEntry]:
    page_cache = cache if cache is not None else {}
    pages = toc_pages if toc_pages is not None else detect_printed_toc_pages(doc, cache=page_cache)
    raw_all: list[tuple[str, int | str, TextLine]] = []
    for index in pages:
        page = doc[index]
        raw_all.extend(_iter_printed_toc_raw(page, index, cache=page_cache))

    # Resolve OCR-corrupted trailing page tokens using immediate numeric neighbors
    resolved_items: list[tuple[str, int, TextLine]] = []
    for idx, (title, page_or_tok, line) in enumerate(raw_all):
        if isinstance(page_or_tok, int):
            resolved_items.append((title, page_or_tok, line))
            continue
        prev_p = next(
            (raw_all[j][1] for j in range(idx - 1, max(-1, idx - 3), -1) if isinstance(raw_all[j][1], int)),
            None,
        )
        next_p = next(
            (raw_all[j][1] for j in range(idx + 1, min(len(raw_all), idx + 3)) if isinstance(raw_all[j][1], int)),
            None,
        )
        if isinstance(prev_p, int) and isinstance(next_p, int) and prev_p <= next_p:
            decoded = _decode_ocr_page_token(page_or_tok, prev_p, min(next_p, doc.page_count))
            if decoded is not None:
                resolved_items.append((title, decoded, line))

    has_chapters = any(_CHAPTER_PREFIX.match(title.strip()) for title, _, _ in resolved_items)
    entries: list[TocEntry] = []
    for title, printed_page, line in resolved_items:
        level = _heading_level_from_title(title, line)
        if has_chapters and not _CHAPTER_PREFIX.match(title.strip()) and _NUMBERED_ENTRY_PREFIX.match(title.strip()):
            if level == 1:
                level = 2
        entries.append(
            TocEntry(
                level=level,
                title=title,
                page=printed_page,
                printed_page=printed_page,
            )
        )

    entries = _repair_printed_pages(entries, doc.page_count)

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


def _extract_page_norm_lines(doc: pymupdf.Document, raw_texts: list[str] | None = None) -> list[list[str]]:
    """Extract and normalize plain-text lines once per page (fast: ~0.5s for 500p)."""
    texts = raw_texts if raw_texts is not None else extract_page_texts(doc)
    result: list[list[str]] = []
    for raw in texts:
        lines = [normalize_title(ln) for ln in raw.splitlines()]
        result.append([ln for ln in lines if ln])
    return result


_MARGIN_STANDALONE_NUM = re.compile(r"^(\d{1,4})$")
_MARGIN_EDGE_NUM = re.compile(r"^(?:(\d{1,4})\s+\S.*|.*\S\s+(\d{1,4}))$")


def _extract_body_page_offsets(
    raw_texts: list[str],
    *,
    start_page: int,
    toc_pages: set[int],
) -> list[tuple[int, int]]:
    """Extract locally consistent (printed_page, delta) anchors from body running headers/footers."""
    n_pages = len(raw_texts)
    max_delta = max(80, n_pages // 2)
    page_candidates: list[list[tuple[int, int]]] = [[] for _ in range(n_pages)]

    for idx in range(start_page, n_pages):
        if idx in toc_pages:
            continue
        lines = [ln.strip() for ln in raw_texts[idx].splitlines() if ln.strip()]
        if not lines:
            continue
        margin_lines = lines[:3] + (lines[-2:] if len(lines) > 3 else [])
        pdf_page = idx + 1
        seen_nums: set[int] = set()
        for ln in margin_lines:
            if len(ln) > 75:
                continue
            nums: list[int] = []
            m_solo = _MARGIN_STANDALONE_NUM.match(ln)
            if m_solo:
                nums.append(int(m_solo.group(1)))
            else:
                m_edge = _MARGIN_EDGE_NUM.match(ln)
                if m_edge:
                    if m_edge.group(1):
                        nums.append(int(m_edge.group(1)))
                    if m_edge.group(2):
                        nums.append(int(m_edge.group(2)))
            for num in nums:
                if 1 <= num <= n_pages and num not in seen_nums:
                    delta = pdf_page - num
                    if -10 <= delta <= max_delta:
                        seen_nums.add(num)
                        page_candidates[idx].append((num, delta))

    # Keep only deltas supported by at least 2 nearby pages within +-12 pages
    anchors: list[tuple[int, int]] = []
    for idx in range(start_page, n_pages):
        cands = page_candidates[idx]
        if not cands:
            continue
        lo = max(start_page, idx - 12)
        hi = min(n_pages, idx + 13)
        best_pair: tuple[int, int] | None = None
        best_support = 0
        for num, delta in cands:
            support = 0
            for j in range(lo, hi):
                if j == idx:
                    continue
                if any(d == delta for _, d in page_candidates[j]):
                    support += 1
            if support >= 2 and support > best_support:
                best_support = support
                best_pair = (num, delta)
        if best_pair is not None:
            anchors.append(best_pair)
    return anchors


def _build_segmented_rules(
    anchors: list[tuple[int, int]],
    min_printed: int,
    max_printed: int,
    title_exceptions: list[tuple[int, int]],
) -> list[OffsetRule]:
    """Build global + piecewise-constant OffsetRules from (printed_page, delta) anchors."""
    if not anchors:
        return []
    # Deduplicate by printed_page (keep most frequent or last)
    by_page: dict[int, list[int]] = {}
    for p, d in anchors:
        by_page.setdefault(p, []).append(d)
    ordered = sorted((p, Counter(ds).most_common(1)[0][0]) for p, ds in by_page.items())

    # Group into contiguous delta runs
    raw_runs: list[list[tuple[int, int]]] = []
    for p, d in ordered:
        if raw_runs and raw_runs[-1][0][1] == d:
            raw_runs[-1].append((p, d))
        else:
            raw_runs.append([(p, d)])

    # Drop tiny 1-2 page glitch runs sandwiched between consistent runs
    runs: list[list[tuple[int, int]]] = []
    for run in raw_runs:
        if len(run) >= 3 or len(raw_runs) == 1:
            if runs and runs[-1][0][1] == run[0][1]:
                runs[-1].extend(run)
            else:
                runs.append(list(run))
    if not runs:
        return []

    delta_weight: Counter[int] = Counter()
    for run in runs:
        delta_weight[run[0][1]] += len(run)
    primary = delta_weight.most_common(1)[0][0]
    rules: list[OffsetRule] = [OffsetRule(offset=primary)]

    for idx, run in enumerate(runs):
        delta = run[0][1]
        if delta == primary:
            continue
        start_p = min_printed if idx == 0 else run[0][0]
        end_p = max_printed if idx == len(runs) - 1 else run[-1][0]
        # Expand start_p backward if an exact title match confirms this delta right before run[0]
        for tp, td in title_exceptions:
            if td == delta and start_p - 5 <= tp < start_p:
                start_p = tp
        start_p = max(min_printed, start_p)
        end_p = min(max_printed, end_p)
        if start_p <= end_p:
            rules.append(OffsetRule(offset=delta, start=start_p, end=end_p))

    # Also include any exact title exception at the tail (e.g. Risken 463 -> +14 when body headers start at 464)
    for tp, td in title_exceptions:
        if td == primary:
            continue
        if any(not r.is_global and r.matches(tp) for r in rules):
            continue
        # Only add if supported by body anchors with the same delta nearby
        if any(d == td and abs(p - tp) <= 5 for p, d in ordered):
            rules.append(OffsetRule(offset=td, start=tp, end=tp))

    return rules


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

    raw_texts = extract_page_texts(doc)
    page_norm_lines = _extract_page_norm_lines(doc, raw_texts)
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

    body_anchors = _extract_body_page_offsets(raw_texts, start_page=start, toc_pages=toc_page_set)

    if not deltas and len(body_anchors) < 12:
        return [], []

    if len(body_anchors) >= 12 and printed_entries:
        all_printed = [e.printed_page if e.printed_page is not None else e.page for e in printed_entries]
        min_printed = min(all_printed)
        max_printed = max(all_printed)
        title_exceptions = [
            (
                e.printed_page if e.printed_page is not None else e.page,
                pdf_page - (e.printed_page if e.printed_page is not None else e.page),
            )
            for e, pdf_page, is_exact in raw_mapped
            if is_exact
        ]
        seg_rules = _build_segmented_rules(body_anchors, min_printed, max_printed, title_exceptions)
        if seg_rules:
            primary = seg_rules[0].offset
            verified: list[tuple[TocEntry, int, bool]] = []
            for entry, pdf_page, is_exact in raw_mapped:
                printed = entry.printed_page if entry.printed_page is not None else entry.page
                expected = _resolve_with_rules(printed, seg_rules)
                if abs(pdf_page - expected) <= 15:
                    verified.append((entry, pdf_page, is_exact))
                elif 1 <= expected <= doc.page_count:
                    retry_page, retry_exact = _find_title_page_in_texts(
                        page_norm_lines,
                        entry.title,
                        start_page=max(start, expected - 6),
                        toc_pages=toc_page_set,
                        expected_page=expected,
                    )
                    if retry_page is not None and abs(retry_page - expected) <= 6:
                        verified.append((entry, retry_page, retry_exact))
            mapped = [(e, p) for e, p, _ in verified]
            return seg_rules, mapped

    exact_deltas = [
        pdf_page - (e.printed_page if e.printed_page is not None else e.page)
        for e, pdf_page, ex in raw_mapped
        if ex
    ]
    counts = Counter(exact_deltas if len(exact_deltas) >= 2 else deltas)
    primary, _primary_count = counts.most_common(1)[0]

    verified = []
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

    mapped = [(e, p) for e, p, _ in verified]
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
        (e.printed_page if e.printed_page is not None else e.page for e in printed_entries),
        default=0,
    )
    for run_idx, run in enumerate(runs):
        delta = run[0][3]
        if delta == primary:
            continue
        has_exact = any(item[2] for item in run)
        if len(run) >= 2 or (has_exact and abs(delta - primary) <= 5):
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
