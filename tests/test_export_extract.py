from __future__ import annotations

from pathlib import Path

import pymupdf

from pdftoc.extract import extract_toc, export_bookmarks
from pdftoc.pdfio import open_pdf
from pdftoc.toc_text import format_toc, parse_toc_text


def test_export_existing_bookmarks(bookmarked_pdf: Path) -> None:
    doc = open_pdf(bookmarked_pdf)
    try:
        entries = export_bookmarks(doc)
    finally:
        doc.close()
    assert len(entries) == 5
    assert entries[0].title == "Chapter 1 Introduction"
    assert entries[0].page == 3
    assert entries[1].level == 2
    text = format_toc(entries, with_y=True)
    parsed = parse_toc_text(text)
    assert parsed.entries[0].y is not None


def test_extract_printed_toc_detects_offset(sample_pdf: Path) -> None:
    doc = open_pdf(sample_pdf)
    try:
        document = extract_toc(doc, method="printed")
    finally:
        doc.close()
    titles = [e.title for e in document.entries]
    assert any("Chapter 1" in title for title in titles)
    chapter = next(e for e in document.entries if "Chapter 1 Introduction" in e.title)
    # printed page 1 lives on PDF page 3
    assert chapter.page == 3
    assert [e.page for e in document.entries] == [3, 4, 5, 6, 7]
    assert all(e.y is not None and e.y < 120 for e in document.entries)
    assert document.offset_rules
    assert document.offset_rules[0].offset == 2


def test_extract_headings_english(sample_pdf: Path) -> None:
    doc = open_pdf(sample_pdf)
    try:
        document = extract_toc(doc, method="headings")
    finally:
        doc.close()
    titles = " | ".join(e.title for e in document.entries)
    assert "Chapter 1 Introduction" in titles
    assert "1.1 Background" in titles
    assert "Appendix A Notes" in titles
    chapter = next(e for e in document.entries if e.title.startswith("Chapter 1"))
    assert chapter.page == 3
    assert chapter.y is not None


def test_extract_chinese_printed_and_headings(chinese_pdf: Path) -> None:
    doc = open_pdf(chinese_pdf)
    try:
        printed = extract_toc(doc, method="printed")
        headings = extract_toc(doc, method="headings")
        auto = extract_toc(doc, method="auto")
    finally:
        doc.close()
    assert any("第一章" in e.title for e in printed.entries)
    assert printed.entries[0].page == 2
    assert printed.entries[1].page == 3
    assert any("第一章" in e.title for e in headings.entries)
    assert any("第一章" in e.title for e in auto.entries)
    assert auto.entries[0].page in {1, 2}
    # text layer remains readable
    doc = pymupdf.open(chinese_pdf)
    try:
        assert "中文正文" in doc[1].get_text()
    finally:
        doc.close()
