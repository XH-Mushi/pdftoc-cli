"""Parse and serialize the human-friendly TOC text format."""

from __future__ import annotations

import re
from pathlib import Path

from pdftoc.errors import TocParseError
from pdftoc.models import OffsetRule, TocDocument, TocEntry
from pdftoc.textutil import roman_to_int

_DIRECTIVE_RE = re.compile(r"^@(?P<name>[A-Za-z][\w-]*)(?:\s+(?P<args>.*))?$")
_OFFSET_GLOBAL_RE = re.compile(r"^(?P<off>[+-]?\d+)$")
_OFFSET_RANGE_RE = re.compile(
    r"^(?P<start>\d+)\s*-\s*(?P<end>\d+)\s*:\s*(?P<off>[+-]?\d+)$"
)
_Y_RE = re.compile(r"\s+@y\s*=\s*(?P<y>-?\d+(?:\.\d+)?)\s*$", re.IGNORECASE)
_PAGE_RE = re.compile(
    r"^(?P<title>.*\S)\s+(?P<page>\d+|[ivxlcdm]+)\s*$",
    re.IGNORECASE,
)
_MD_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<body>.*)$")
_COMMENT_SPLIT_RE = re.compile(r"\s+#\s+")


def parse_page_token(token: str) -> int:
    if token.isdigit():
        value = int(token)
        if value <= 0:
            raise TocParseError(f"invalid page number: {token}")
        return value
    roman = roman_to_int(token)
    if roman is None:
        raise TocParseError(f"invalid page number: {token}")
    return roman


def _indent_level(indent: str) -> int:
    if not indent:
        return 1
    expanded = indent.replace("\t", "  ")
    if len(expanded) % 2 != 0:
        # tolerate odd trailing space by rounding up to next level boundary
        expanded += " "
    return len(expanded) // 2 + 1


def _parse_offset_args(args: str, line_no: int) -> OffsetRule:
    text = args.strip()
    range_match = _OFFSET_RANGE_RE.match(text)
    if range_match:
        start = int(range_match.group("start"))
        end = int(range_match.group("end"))
        if start > end:
            raise TocParseError(f"line {line_no}: offset range start > end")
        return OffsetRule(offset=int(range_match.group("off")), start=start, end=end)
    global_match = _OFFSET_GLOBAL_RE.match(text)
    if global_match:
        return OffsetRule(offset=int(global_match.group("off")))
    raise TocParseError(
        f"line {line_no}: invalid @offset syntax, expected '+N' or 'A-B: +N'"
    )


def _strip_y(text: str) -> tuple[str, float | None]:
    y_match = _Y_RE.search(text)
    if not y_match:
        return text, None
    return text[: y_match.start()].rstrip(), float(y_match.group("y"))


def _looks_like_entry(body: str) -> bool:
    text, _y = _strip_y(body.strip())
    return _PAGE_RE.match(text) is not None


def _parse_entry_body(body: str, line_no: int) -> tuple[str, int, float | None]:
    text, y_value = _strip_y(body.strip())
    page_match = _PAGE_RE.match(text)
    if not page_match:
        raise TocParseError(
            f"line {line_no}: expected '<title> <page>' optionally followed by @y=<pt>"
        )
    title = page_match.group("title").strip()
    if not title:
        raise TocParseError(f"line {line_no}: empty title")
    page = parse_page_token(page_match.group("page"))
    return title, page, y_value


def parse_toc_text(text: str, source_path: str | None = None) -> TocDocument:
    doc = TocDocument(source_path=source_path)
    saw_offset = False
    explicit_numbering: str | None = None

    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue

        line = raw.rstrip()
        if not line.lstrip().startswith("#"):
            line = _COMMENT_SPLIT_RE.split(line, maxsplit=1)[0].rstrip()
            if not line.strip():
                continue

        content = line.strip()
        directive = _DIRECTIVE_RE.match(content)
        if directive:
            name = directive.group("name").lower()
            args = (directive.group("args") or "").strip()
            if name == "offset":
                doc.offset_rules.append(_parse_offset_args(args, line_no))
                saw_offset = True
                continue
            if name in {"printed-pages", "printed"}:
                explicit_numbering = "printed"
                continue
            if name in {"pdf-pages", "pdf"}:
                explicit_numbering = "pdf"
                continue
            raise TocParseError(f"line {line_no}: unknown directive @{name}")

        indent = line[: len(line) - len(line.lstrip(" \t"))]
        rest = line.lstrip(" \t")
        md = _MD_RE.match(rest)
        if md:
            body = md.group("body")
            # '# comment' has no trailing page number; treat as a comment
            if not _looks_like_entry(body):
                continue
            level = len(md.group("hashes"))
        else:
            if rest.startswith("#"):
                continue
            level = _indent_level(indent)
            body = rest

        title, page, y_value = _parse_entry_body(body, line_no)
        doc.entries.append(
            TocEntry(
                level=level,
                title=title,
                page=page,
                y=y_value,
                printed_page=page,
                line_no=line_no,
            )
        )

    if explicit_numbering:
        doc.page_numbering = explicit_numbering
    elif saw_offset:
        doc.page_numbering = "printed"
    else:
        doc.page_numbering = "pdf"
    return doc


def parse_toc_file(path: str | Path) -> TocDocument:
    file_path = Path(path)
    if not file_path.is_file():
        raise TocParseError(f"TOC file not found: {file_path}")
    text = file_path.read_text(encoding="utf-8")
    return parse_toc_text(text, source_path=str(file_path))


def resolve_page_number(printed_or_pdf: int, document: TocDocument) -> int:
    if document.page_numbering == "pdf":
        return printed_or_pdf
    range_rules = [rule for rule in document.offset_rules if not rule.is_global]
    for rule in range_rules:
        if rule.matches(printed_or_pdf):
            return printed_or_pdf + rule.offset
    global_rules = [rule for rule in document.offset_rules if rule.is_global]
    if global_rules:
        return printed_or_pdf + global_rules[-1].offset
    if range_rules:
        raise TocParseError(
            f"printed page {printed_or_pdf} matches no @offset range"
        )
    return printed_or_pdf


def resolve_document_pages(document: TocDocument) -> TocDocument:
    resolved = TocDocument(
        offset_rules=list(document.offset_rules),
        page_numbering="pdf",
        source_path=document.source_path,
    )
    for entry in document.entries:
        pdf_page = resolve_page_number(entry.page, document)
        resolved.entries.append(
            TocEntry(
                level=entry.level,
                title=entry.title,
                page=pdf_page,
                y=entry.y,
                printed_page=entry.printed_page if document.page_numbering == "printed" else entry.page,
                line_no=entry.line_no,
            )
        )
    return resolved


def format_toc(
    entries: list[TocEntry],
    *,
    with_y: bool = False,
    header_lines: list[str] | None = None,
    offset_rules: list[OffsetRule] | None = None,
    printed_pages: bool = False,
) -> str:
    lines: list[str] = []
    if header_lines:
        for item in header_lines:
            lines.append(item if item.startswith("#") else f"# {item}")
    if printed_pages:
        lines.append("@printed-pages")
    if offset_rules:
        for rule in offset_rules:
            if rule.is_global:
                sign = f"{rule.offset:+d}"
                lines.append(f"@offset {sign}")
            else:
                sign = f"{rule.offset:+d}"
                lines.append(f"@offset {rule.start}-{rule.end}: {sign}")
    if lines:
        lines.append("")
    for entry in entries:
        pad = "  " * (entry.level - 1)
        page = entry.printed_page if printed_pages and entry.printed_page is not None else entry.page
        y_part = ""
        if with_y and entry.y is not None:
            y_part = f" @y={entry.y:.2f}"
        lines.append(f"{pad}{entry.title}  {page}{y_part}")
    return "\n".join(lines) + ("\n" if lines else "")
