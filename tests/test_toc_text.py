from __future__ import annotations

import pytest

from pdftoc.errors import TocParseError
from pdftoc.toc_text import format_toc, parse_toc_text, resolve_document_pages
from pdftoc.models import TocEntry


def test_parse_indented_and_markdown() -> None:
    text = """
# comment
Chapter 1 Introduction  3
  1.1 Background  4 @y=70.5
## 1.2 Scope  5
### Detail  6 @y=90
"""
    doc = parse_toc_text(text)
    assert [e.level for e in doc.entries] == [1, 2, 2, 3]
    assert doc.entries[1].y == 70.5
    assert doc.entries[0].page == 3
    assert doc.page_numbering == "pdf"


def test_offset_global_and_ranges() -> None:
    text = """
@offset 1-2: +2
@offset 3-5: +2
Chapter 1 Introduction  1
  1.1 Background  2
Chapter 2 Methods  3
"""
    doc = parse_toc_text(text)
    assert doc.page_numbering == "printed"
    resolved = resolve_document_pages(doc)
    assert [e.page for e in resolved.entries] == [3, 4, 5]


def test_global_offset_and_roman() -> None:
    text = """
@offset +8
Preface  ii
Chapter 1  1
"""
    resolved = resolve_document_pages(parse_toc_text(text))
    assert resolved.entries[0].page == 10
    assert resolved.entries[1].page == 9


def test_invalid_line_raises() -> None:
    with pytest.raises(TocParseError):
        parse_toc_text("No page number here\n")


def test_format_roundtrip() -> None:
    entries = [
        TocEntry(1, "Chapter 1", 3, 70.25),
        TocEntry(2, "Section", 4, 88.0),
    ]
    text = format_toc(entries, with_y=True)
    parsed = parse_toc_text(text)
    assert parsed.entries[0].title == "Chapter 1"
    assert parsed.entries[1].level == 2
    assert parsed.entries[0].y == 70.25
