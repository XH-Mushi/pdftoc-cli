"""Tests for the optional --include-subheadings extraction."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from pdftoc.cli import main
from pdftoc.extract import extract_toc
from pdftoc.pdfio import open_pdf
from pdftoc.toc_text import parse_toc_file

BODY = "This is ordinary body text of the paragraph that follows a heading. " * 2


def _para(page: pymupdf.Page, y: float, n: int = 3) -> float:
    for _ in range(n):
        page.insert_text((72, y), BODY, fontsize=10, fontname="tiro")
        y += 13
    return y


def build_subheading_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page()  # 1: title
    doc.new_page()  # 2: printed TOC
    for _ in range(5):
        doc.new_page()  # 3..7 body (printed 1..5)
    doc.new_page()  # 8: references
    doc[0].insert_text((72, 120), "Sample Book", fontsize=22, fontname="tibo")

    toc = doc[1]
    toc.insert_text((72, 72), "Contents", fontsize=18, fontname="tibo")
    for y, text in [
        (110, "1. Introduction ........................ 1"),
        (132, "    1.1 Background ..................... 2"),
        (154, "2. Methods ............................. 3"),
        (176, "    2.1 Pipeline ....................... 4"),
        (198, "References ............................. 6"),
    ]:
        toc.insert_text((72, y), text, fontsize=12, fontname="tiro")

    # page 3 (printed 1)
    p = doc[2]
    p.insert_text((72, 80), "1. Introduction", fontsize=16, fontname="tibo")
    y = _para(p, 120)
    p.insert_text((72, y + 18), "Historical Remarks", fontsize=10, fontname="tiit")
    y = _para(p, y + 40)
    p.insert_text((72, y + 18), "Figure 1. A caption in italic type", fontsize=10, fontname="tiit")
    y = _para(p, y + 40)
    p.insert_text((72, y + 18), "a) First Lettered Item", fontsize=10, fontname="tiit")

    # page 4 (printed 2)
    p = doc[3]
    p.insert_text((72, 80), "1.1 Background", fontsize=13, fontname="tibo")
    y = _para(p, 120)
    p.insert_text((72, y + 18), "Notation and Conventions", fontsize=10, fontname="tiit")
    y = _para(p, y + 40)
    p.insert_text((110, y + 18), "x = a + b * c", fontsize=10, fontname="tiit")
    _para(p, y + 40)

    # page 5 (printed 3)
    p = doc[4]
    p.insert_text((72, 80), "2. Methods", fontsize=16, fontname="tibo")
    y = _para(p, 120)
    p.insert_text((72, y + 18), "Iterative Scheme", fontsize=10, fontname="tiit")
    _para(p, y + 40)

    # page 6 (printed 4)
    p = doc[5]
    p.insert_text((72, 80), "2.1 Pipeline", fontsize=13, fontname="tibo")
    y = _para(p, 120)
    # italic subheading placed above nothing special; then a bold numbered-looking OCR heading duplicate
    p.insert_text((72, y + 18), "Convergence Criteria", fontsize=10, fontname="tiit")
    _para(p, y + 40)

    doc[6].insert_text((72, 80), "Closing remarks of the body.", fontsize=10, fontname="tiro")

    # page 8 references: italic lines must not be picked up
    p = doc[7]
    p.insert_text((72, 80), "References", fontsize=16, fontname="tibo")
    p.insert_text((72, 120), "Some Italic Reference Title", fontsize=10, fontname="tiit")
    doc.save(path)
    doc.close()
    return path


def test_default_extract_unchanged(tmp_path: Path) -> None:
    pdf = build_subheading_pdf(tmp_path / "sub.pdf")
    doc = open_pdf(pdf)
    try:
        base = extract_toc(doc, method="auto")
        explicit = extract_toc(doc, method="auto", include_subheadings=False)
    finally:
        doc.close()
    assert [e.title for e in base.entries] == [e.title for e in explicit.entries]
    titles = [e.title for e in base.entries]
    assert "Historical Remarks" not in titles
    assert "Notation and Conventions" not in titles


def test_include_subheadings_detects_and_nests(tmp_path: Path) -> None:
    pdf = build_subheading_pdf(tmp_path / "sub.pdf")
    doc = open_pdf(pdf)
    try:
        base = extract_toc(doc, method="auto")
        doc2 = open_pdf(pdf)
        try:
            full = extract_toc(doc2, method="auto", include_subheadings=True)
        finally:
            doc2.close()
    finally:
        doc.close()
    titles = [e.title for e in full.entries]
    for wanted in (
        "Historical Remarks",
        "Notation and Conventions",
        "Iterative Scheme",
        "Convergence Criteria",
    ):
        assert wanted in titles, titles
    # printed entries are preserved in order
    base_titles = [e.title for e in base.entries]
    assert [t for t in titles if t in base_titles] == base_titles

    by_title = {e.title: e for e in full.entries}
    # nested one level below the preceding numbered heading
    assert by_title["Historical Remarks"].level == by_title["1. Introduction"].level + 1
    assert by_title["Notation and Conventions"].level == by_title["1.1 Background"].level + 1
    assert by_title["Convergence Criteria"].level == by_title["2.1 Pipeline"].level + 1
    # order follows (page, y)
    assert titles.index("1. Introduction") < titles.index("Historical Remarks") < titles.index("1.1 Background")
    assert titles.index("2.1 Pipeline") < titles.index("Convergence Criteria")
    hist = by_title["Historical Remarks"]
    assert hist.page == 3
    assert hist.y is not None


def test_include_subheadings_filters_noise(tmp_path: Path) -> None:
    pdf = build_subheading_pdf(tmp_path / "sub.pdf")
    doc = open_pdf(pdf)
    try:
        full = extract_toc(doc, method="auto", include_subheadings=True)
    finally:
        doc.close()
    titles = [e.title for e in full.entries]
    assert not any(t.startswith("Figure 1") for t in titles)
    assert not any("Lettered Item" in t for t in titles)
    assert not any("a + b" in t for t in titles)
    assert "Some Italic Reference Title" not in titles


def test_include_subheadings_cli_offset_consistency(tmp_path: Path) -> None:
    pdf = build_subheading_pdf(tmp_path / "sub.pdf")
    out_default = tmp_path / "default.toc.txt"
    out_sub = tmp_path / "sub.toc.txt"
    assert main(["extract", str(pdf), "-o", str(out_default), "--method", "auto"]) == 0
    assert main(["extract", str(pdf), "-o", str(out_sub), "--method", "auto", "--include-subheadings"]) == 0
    default_text = out_default.read_text(encoding="utf-8")
    assert "Historical Remarks" not in default_text
    text = out_sub.read_text(encoding="utf-8")
    assert "@printed-pages" in text
    assert "@offset +2" in text
    parsed = parse_toc_file(out_sub)
    entry = next(e for e in parsed.entries if e.title == "Historical Remarks")
    # PDF page 3 == printed page 1 with offset +2
    assert entry.printed_page == 1
    assert "Historical Remarks  1" in text
