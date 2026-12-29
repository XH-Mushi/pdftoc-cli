"""Optional detection of unnumbered standalone subheadings in the body text.

Many academic books set unnumbered sub-subsection titles as short standalone
lines in italic (or bold) type, separated from the preceding paragraph by extra
vertical space.  Scanned books with an OCR text layer usually keep the font
flags, so the same cues work for digital and OCR PDFs.  When a document shows no
reliable italic/bold cue, a stricter typographic fallback (short standalone
line, Title Case, clear space above and below) is used instead.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

import pymupdf

# Skip image decoding: scanned books carry full-page images and decoding them
# makes get_text("dict") ~100x slower, while the text spans are identical.
_DICT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES

from pdftoc.headings import numbering_level
from pdftoc.layout import body_font_size
from pdftoc.models import OffsetRule, TextLine, TocDocument, TocEntry
from pdftoc.printed import detect_printed_toc_pages
from pdftoc.textutil import normalize_space, normalize_title

_BACKMATTER_TITLE = re.compile(
    r"^(?:references|bibliography|subject index|author index|index|参考文献|索引)\b",
    re.IGNORECASE,
)
_CAPTION = re.compile(
    r"^(?:fig(?:ure)?s?\.?|table|tab\.|scheme|chart|plate|algorithm|listing|图|表)\s*\.?\s*\d",
    re.IGNORECASE,
)
_LABEL = re.compile(
    r"^(?:(?:theorem|lemma|corollary|proposition|definition|remark|proof|example|"
    r"exercise|problem|note|assumption|axiom|claim|form|formula|eq\.?)\b\s*(?:\(|\d)|"
    r"(?:illustrative|worked)\s+examples?\b|"
    r"(?:proof|定理|引理|推论|定义|证明|注)\b)",
    re.IGNORECASE,
)
_DISCOURSE_WORDS = {
    "this", "these", "those", "that", "then", "thus", "hence", "therefore",
    "similarly", "first", "second", "third", "fourth", "fifth", "putting",
    "substituting", "integrating", "differentiating", "whence", "where",
    "here", "now", "next", "also", "again", "but", "and", "or", "so", "for",
    "let", "take", "mark", "since", "because", "however", "moreover",
    "furthermore", "consequently", "otherwise", "namely", "finally", "lastly",
}
_DISCOURSE_STARTERS = {
    "therefore", "thus", "hence", "whence", "similarly", "putting",
    "substituting", "integrating", "differentiating", "take", "let",
    "but", "then", "since", "because", "where", "here", "now",
}
_EQNUM_ONLY = re.compile(r"^[\(\[]?\s*[A-Z]?\d+(?:\.\d+)*\s*[a-z]?\s*[\)\]]?$")
_MATH_CHARS = set("<>+\\|^_{}[]~≈≤≥∑∫√")
# Lettered paragraph items "a) ..." are enumerations, not subheadings.
_LETTERED_ITEM = re.compile(r"^\(?[a-z]\)|^[a-z][.)]\s")
# Section numbers whose digits were misread by OCR ("9.S", "At.", "AS.", "S.l").
_OCR_NUMBERED = re.compile(
    r"^(?:\d+(?:\.[0-9A-Za-z]{1,2}){1,3}|[AS][0-9lItS]{1,2}\.?|[AS]\.[0-9lIt])\s+[A-Z]"
)

_SMALL_WORDS = {
    "a", "an", "the", "of", "to", "in", "for", "and", "or", "on", "with", "by", "at",
    "from", "into", "as", "its", "via", "vs", "de", "la", "le",
}


@dataclass
class _Row:
    text: str
    spans: list[dict]
    bbox: tuple[float, float, float, float]
    page_index: int

    @property
    def x0(self) -> float:
        return self.bbox[0]

    @property
    def y0(self) -> float:
        return self.bbox[1]

    @property
    def x1(self) -> float:
        return self.bbox[2]

    @property
    def y1(self) -> float:
        return self.bbox[3]


_row_cache: dict[int, list[_Row]] = {}


def _page_rows(page: pymupdf.Page, page_index: int, cache: dict[int, list[_Row]]) -> list[_Row]:
    if page_index in cache:
        return cache[page_index]
    rows: list[_Row] = []
    for block in page.get_text("dict", flags=_DICT_FLAGS).get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans") or []
            text = normalize_space("".join(span.get("text", "") for span in spans))
            if not text:
                continue
            bbox = tuple(float(v) for v in line.get("bbox", (0, 0, 0, 0)))
            rows.append(_Row(text=text, spans=spans, bbox=bbox, page_index=page_index))  # type: ignore[arg-type]
    rows.sort(key=lambda item: (item.y0, item.x0))
    cache[page_index] = rows
    return rows


def _span_is_italic(span: dict) -> bool:
    font = str(span.get("font") or "").lower()
    return bool(int(span.get("flags") or 0) & 2) or "italic" in font or "oblique" in font


def _span_is_bold(span: dict) -> bool:
    font = str(span.get("font") or "").lower()
    return bool(int(span.get("flags") or 0) & 16) or "bold" in font or "black" in font


def _style_ratio(spans: list[dict], predicate) -> float:
    total = 0
    hit = 0
    for span in spans:
        text = str(span.get("text") or "")
        weight = sum(1 for ch in text if ch.isalnum())
        if weight == 0:
            continue
        total += weight
        if predicate(span):
            hit += weight
    return hit / total if total else 0.0


def _letters(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _title_case_ratio(text: str) -> float:
    words = re.findall(r"[A-Za-z][A-Za-z'\-]*", text)
    if not words:
        return 0.0
    ok = 0
    for index, word in enumerate(words):
        if word[0].isupper() or word.isupper() or (index > 0 and word.lower() in _SMALL_WORDS):
            ok += 1
    return ok / len(words)


def _looks_like_title_text(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 3 or len(stripped) > 120:
        return False
    if _letters(stripped) < 4:
        return False
    if _EQNUM_ONLY.match(stripped):
        return False
    if stripped[-1] in ".,;:":
        return False
    if _CAPTION.match(stripped) or _LABEL.match(stripped):
        return False
    if _LETTERED_ITEM.match(stripped):
        return False
    if stripped.count("(") != stripped.count(")"):
        return False
    if numbering_level(stripped) is not None or _OCR_NUMBERED.match(stripped):
        return False
    from pdftoc.extract import is_garbled_cjk_title

    if is_garbled_cjk_title(stripped):
        return False
    math = sum(1 for ch in stripped if ch in _MATH_CHARS)
    if math >= 2 or (math >= 1 and len(stripped) <= 20):
        return False
    digits = sum(1 for ch in stripped if ch.isdigit())
    if digits > _letters(stripped):
        return False
    words = re.findall(r"[A-Za-z]+", stripped)
    if words:
        first_word = words[0].lower()
        if len(words) == 1:
            if first_word in _DISCOURSE_WORDS or len(stripped) <= 5:
                return False
        else:
            if first_word in _DISCOURSE_STARTERS:
                return False
            short_tokens = sum(1 for w in words if len(w) <= 2)
            if short_tokens / len(words) >= 0.6 and len(words) <= 4:
                return False
    first_alpha = next((ch for ch in stripped if ch.isalpha()), "")
    if first_alpha and first_alpha.islower():
        # allow lettered items like "a) Title" only when the marker is followed by a capital
        marker = re.match(r"^(?:\(?[a-z]|[a-z][\).])\s+(\S)", stripped)
        if not (marker and marker.group(1)[:1].isupper()):
            return False
    if not first_alpha and not stripped[0].isdigit():
        return False
    return True


def _gap_above(rows: list[_Row], index: int) -> float:
    row = rows[index]
    bottoms = [
        other.y1
        for other in rows[:index]
        if other.y1 <= row.y0 + 2.0 and other.x1 > row.x0 - 5.0 and not _EQNUM_ONLY.match(other.text)
    ]
    if not bottoms:
        return 99.0
    return row.y0 - max(bottoms)


def _gap_below(rows: list[_Row], index: int) -> float:
    row = rows[index]
    tops = [other.y0 for other in rows[index + 1 :] if other.y0 >= row.y0 + 2.0]
    if not tops:
        return 99.0
    return min(tops) - row.y1


def _body_left_margin(rows_by_page: list[list[_Row]]) -> float:
    counter: Counter[int] = Counter()
    for rows in rows_by_page:
        for row in rows:
            if len(row.text) >= 40:
                counter[round(row.x0)] += 1
    if not counter:
        return 0.0
    return float(counter.most_common(1)[0][0])


def _right_text_edge(rows_by_page: list[list[_Row]]) -> float:
    edges = sorted(row.x1 for rows in rows_by_page for row in rows if len(row.text) >= 40)
    if not edges:
        return 0.0
    return edges[int(0.9 * (len(edges) - 1))]


def _scan_bounds(
    doc: pymupdf.Document,
    entries: list[TocEntry],
    toc_pages: set[int],
) -> tuple[int, int]:
    body_pages = [entry.page for entry in entries if entry.page - 1 not in toc_pages]
    start = min(body_pages) if body_pages else (max(toc_pages) + 2 if toc_pages else 1)
    end = doc.page_count
    for entry in entries:
        if entry.page > start and _BACKMATTER_TITLE.match(entry.title.strip()):
            end = min(end, entry.page - 1)
            break
    if end == doc.page_count:
        # no back-matter entry in the TOC: look for a back-matter heading near the end
        for index in range(doc.page_count - 1, max(start, doc.page_count // 2) - 1, -1):
            rows = _page_rows(doc[index], index, {})
            if any(_BACKMATTER_TITLE.fullmatch(row.text.strip()) for row in rows[:4]):
                end = index  # pages before this one (1-based index)
                break
    return max(1, start), max(start, end)


def _printed_for_pdf_page(pdf_page: int, rules: list[OffsetRule]) -> int:
    offsets = {rule.offset for rule in rules} or {0}
    for offset in sorted(offsets, reverse=True):
        printed = pdf_page - offset
        if printed < 1:
            continue
        if _resolve(printed, rules) == pdf_page:
            return printed
    return pdf_page


def _resolve(printed: int, rules: list[OffsetRule]) -> int:
    for rule in rules:
        if not rule.is_global and rule.matches(printed):
            return printed + rule.offset
    for rule in rules:
        if rule.is_global:
            return printed + rule.offset
    return printed


@dataclass
class SubheadingHit:
    page: int
    y: float
    title: str
    style: str


def find_subheadings(
    doc: pymupdf.Document,
    document: TocDocument,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> list[SubheadingHit]:
    toc_pages = set(detect_printed_toc_pages(doc, cache=cache))
    start, end = _scan_bounds(doc, document.entries, toc_pages)
    row_cache: dict[int, list[_Row]] = {}
    pages = [index for index in range(start - 1, end) if index not in toc_pages]
    rows_by_page = [_page_rows(doc[index], index, row_cache) for index in pages]
    if not rows_by_page:
        return []
    left = _body_left_margin(rows_by_page)
    right = _right_text_edge(rows_by_page)
    # Font size per visual row, weighted like layout.body_font_size, but taken
    # from the rows already parsed without decoding page images.
    sized: list[TextLine] = []
    for rows in rows_by_page:
        for row in rows:
            size = max((float(span.get("size") or 0.0) for span in row.spans), default=0.0)
            sized.append(TextLine(row.text, size, 0, "", row.bbox, row.page_index, row.y0))
    body_size = body_font_size(sized) or 10.0
    min_gap = max(4.5, 0.45 * body_size)

    styled: list[SubheadingHit] = []
    plain: list[SubheadingHit] = []
    styled_lines = 0
    body_lines = 0
    for index, rows in zip(pages, rows_by_page):
        height = float(doc[index].rect.height)
        body_lines += len(rows)
        consumed: set[int] = set()
        for i, row in enumerate(rows):
            if i in consumed:
                continue
            if row.y0 < 50 or row.y1 > height - 40:
                continue
            if not (left - 6.0 <= row.x0 <= left + 8.0):
                continue
            text = row.text
            italic = _style_ratio(row.spans, _span_is_italic)
            bold = _style_ratio(row.spans, _span_is_bold)
            is_styled = italic >= 0.75 or bold >= 0.75
            if is_styled:
                styled_lines += 1
            if not _looks_like_title_text(text):
                continue
            gap_above = _gap_above(rows, i)
            if gap_above < min_gap:
                continue
            # wrapped heading: next line continues in the same style, close below,
            # and the first line runs to the right text edge or ends with a connector
            title = text
            last = i
            if i + 1 < len(rows):
                nxt = rows[i + 1]
                same_style = (
                    (_style_ratio(nxt.spans, _span_is_italic) >= 0.75 and italic >= 0.75)
                    or (_style_ratio(nxt.spans, _span_is_bold) >= 0.75 and bold >= 0.75)
                )
                runs_long = right > 0 and row.x1 >= right - 0.12 * (right - left)
                connector = bool(re.search(r"\b(?:and|or|of|the|for|to|in|with|und|et)\s*$", text, re.IGNORECASE))
                if (
                    same_style
                    and abs(nxt.x0 - row.x0) <= 6.0
                    and -3.0 <= nxt.y0 - row.y1 <= 0.8 * body_size
                    and (runs_long or connector)
                    and _letters(nxt.text) >= 3
                    and nxt.text.strip()[-1] not in ".,;:"
                ):
                    title = normalize_space(text + " " + nxt.text)
                    last = i + 1
                    consumed.add(i + 1)
            if len(title) > 160:
                continue
            y_value = max(0.0, row.y0 - 2.0)
            hit = SubheadingHit(page=index + 1, y=y_value, title=title, style="italic" if italic >= 0.75 else "bold")
            if is_styled:
                styled.append(hit)
                continue
            # typographic fallback candidate
            width = row.x1 - row.x0
            if right > 0 and row.x1 > left + 0.72 * (right - left):
                continue
            if width <= 0:
                continue
            if _title_case_ratio(text) < 0.99 and not re.search(r"[\u4e00-\u9fff]", text):
                continue
            if len(text.split()) > 12:
                continue
            if gap_above < max(min_gap, 0.9 * body_size):
                continue
            hit.style = "plain"
            plain.append(hit)

    # Use the style cue when the document clearly uses italic/bold standalone lines.
    chosen = styled if len(styled) >= 3 else (styled + plain)
    # Suppress boilerplate labels repeated >= 4 times across the document
    counts = Counter(normalize_title(h.title) for h in chosen if normalize_title(h.title))
    return [h for h in chosen if counts[normalize_title(h.title)] < 4]


def _same_heading(a: str, b: str) -> bool:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    return len(shorter) >= 6 and longer.startswith(shorter)


def add_subheadings(
    doc: pymupdf.Document,
    document: TocDocument,
    *,
    cache: dict[int, list[TextLine]] | None = None,
) -> TocDocument:
    hits = find_subheadings(doc, document, cache=cache)
    if not hits:
        return document
    main = list(document.entries)
    printed_mode = bool(document.offset_rules) and all(entry.printed_page is not None for entry in main)

    existing_by_page: dict[int, list[TocEntry]] = {}
    for entry in main:
        existing_by_page.setdefault(entry.page, []).append(entry)

    inserts: list[tuple[tuple[int, float], TocEntry]] = []
    for hit in hits:
        duplicate = False
        for page in (hit.page - 1, hit.page, hit.page + 1):
            for entry in existing_by_page.get(page, []):
                if page == hit.page and _same_heading(entry.title, hit.title):
                    duplicate = True
                elif entry.y is not None and page == hit.page and abs(entry.y - hit.y) <= 6.0 and _same_heading(entry.title[: len(hit.title) + 4], hit.title):
                    duplicate = True
        if duplicate:
            continue
        printed = _printed_for_pdf_page(hit.page, document.offset_rules) if printed_mode else None
        inserts.append(
            (
                (hit.page, hit.y),
                TocEntry(level=1, title=hit.title, page=hit.page, y=hit.y, printed_page=printed),
            )
        )
    if not inserts:
        return document

    # merge by (page, y); main entries keep their relative order
    merged: list[tuple[TocEntry, bool]] = []
    insert_index = 0
    inserts.sort(key=lambda item: item[0])
    for entry in main:
        key = (entry.page, entry.y if entry.y is not None else -1.0)
        while insert_index < len(inserts) and inserts[insert_index][0] < key:
            merged.append((inserts[insert_index][1], True))
            insert_index += 1
        merged.append((entry, False))
    while insert_index < len(inserts):
        merged.append((inserts[insert_index][1], True))
        insert_index += 1

    result: list[TocEntry] = []
    parent_level: int | None = None
    for entry, is_sub in merged:
        if not is_sub:
            parent_level = entry.level
            result.append(entry)
            continue
        if parent_level is None:
            level = 1
        else:
            level = parent_level + 1
        if result and level > result[-1].level + 1:
            level = result[-1].level + 1
        entry.level = max(1, level)
        result.append(entry)
    if result and result[0].level != 1:
        result[0].level = 1
    document.entries = result
    return document
