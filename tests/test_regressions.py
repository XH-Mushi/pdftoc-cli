"""Regression tests for real-book OCR TOC, link matching, PageMode, headings, and validate."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pikepdf
import pymupdf

from pdftoc.compress import compress_pdf
from pdftoc.extract import extract_toc
from pdftoc.models import TocEntry
from pdftoc.outline import apply_toc_file
from pdftoc.pdfio import ensure_pagemode_use_outlines, open_pdf
from pdftoc.printed import detect_printed_toc_pages
from pdftoc.toc_text import parse_toc_text
from pdftoc.validate import validate_entries


def _build_ocr_style_book(path: Path) -> Path:
    doc = pymupdf.open()
    # 20 pages:
    # p1: cover/copyright
    # p2-p3: printed TOC (split blocks, OCR dot noise, next-line page num, wrapped title)
    # p4..p18: body (printed page 1 -> PDF page 4 => offset +3)
    # p19: References (printed 16 -> PDF 19 => offset +3)
    # p20: Subject Index (printed 18 -> PDF 20 => offset +2, simulating back-matter shift)
    for _ in range(20):
        doc.new_page(width=482, height=686)

    # Front matter with copyright/ISBN boilerplate
    p0 = doc[0]
    p0.insert_text((70, 120), "Stochastic Dynamics", fontsize=18, fontname="hebo")
    p0.insert_text((70, 200), "ISBN 3-540-50498-2 Springer-Verlag Berlin", fontsize=10)
    p0.insert_text((70, 220), "Copyright 1989 All rights reserved", fontsize=10)

    # TOC page 1 (PDF page 2)
    toc1 = doc[1]
    toc1.insert_text((70, 44), "X", fontsize=8.5)
    toc1.insert_text((102, 44), "Contents", fontsize=8.5)
    # Horizontally split title + page number on same y
    toc1.insert_text((70, 100), "1. Introduction . . . . . . . . . . . . . . . . . . . . . . .", fontsize=10.5)
    toc1.insert_text((410, 100), "1", fontsize=10.5)
    toc1.insert_text((84, 114), "1.1 Brownian Motion . . . . . . . . . . . . . . . . . . .", fontsize=10.5)
    toc1.insert_text((410, 114), "1", fontsize=10.5)
    # OCR leader noise with quotes & commas
    toc1.insert_text((70, 130), '2. Probability Theory ....... " .. , . .. . . . . .', fontsize=10.5)
    toc1.insert_text((410, 130), "3", fontsize=10.5)
    # Next-line standalone page number
    toc1.insert_text((84, 146), "3.2 Ornstein-Uhlenbeck Process .......................", fontsize=10.5)
    toc1.insert_text((410, 158), "5", fontsize=10.5)

    # TOC page 2 (PDF page 3)
    toc2 = doc[2]
    toc2.insert_text((348, 44), "Contents", fontsize=8.5)
    toc2.insert_text((405, 44), "XI", fontsize=8.5)
    # Same name as 3.2, different section number 6.5
    toc2.insert_text((84, 100), "6.5 Ornstein-Uhlenbeck Process ....................... 8", fontsize=10.5)
    # Prefix trap: 11. Brownian Motion in Periodic Potentials vs 1.1 Brownian Motion
    toc2.insert_text((70, 116), "11. Brownian Motion in Periodic Potentials ........... 11", fontsize=10.5)
    # Wrapped 2-line title
    toc2.insert_text((84, 132), "S.4 Connection to Supersymmetry and Exact Solutions of", fontsize=10.5)
    toc2.insert_text((110, 145), "the Fokker-Planck Equation .......................... 14", fontsize=10.5)
    toc2.insert_text((70, 165), "References ........................................... 16", fontsize=10.5)
    toc2.insert_text((70, 180), "Subject Index ........................................ 18", fontsize=10.5)

    # Body pages (offset +3 for printed 1..16, offset +2 for printed 18 -> PDF 20)
    headings = [
        (3, 80, "1. Introduction", 14),
        (3, 180, "1.1 Brownian Motion", 12),
        (5, 80, "2. Probability Theory", 14),
        (7, 80, "3.2 Ornstein-Uhlenbeck Process", 12),
        (10, 80, "6.5 Ornstein-Uhlenbeck Process", 12),
        (13, 80, "11. Brownian Motion in Periodic Potentials", 14),
        (16, 80, "S.4 Connection to Supersymmetry and Exact Solutions of the Fokker-Planck Equation", 12),
        (18, 80, "References", 14),
        (19, 80, "Subject Index", 14),
    ]
    for p_idx, y, text, sz in headings:
        doc[p_idx].insert_text((70, y), text, fontsize=sz, fontname="hebo")
        doc[p_idx].insert_text((70, y + 30), "Body paragraph content for testing. " * 4, fontsize=10)

    # Add numbered reference noise after References on page 19 (idx 18)
    doc[18].insert_text((70, 140), "1.1 A. Einstein, Ann. Phys. 17, 549 (1905)", fontsize=10)
    doc[18].insert_text((70, 160), "2.3 M. Smoluchowski, Ann. Phys. 21, 756 (1906)", fontsize=10)

    doc.save(path)
    doc.close()
    return path


def test_printed_toc_multiline_ocr_and_segmented_offset(tmp_path: Path) -> None:
    pdf_path = _build_ocr_style_book(tmp_path / "ocr_book.pdf")
    doc = open_pdf(pdf_path)
    try:
        toc_pages = detect_printed_toc_pages(doc)
        assert toc_pages == [1, 2]
        extracted = extract_toc(doc, method="auto")
    finally:
        doc.close()

    by_title = {e.title: e for e in extracted.entries}
    assert len(extracted.entries) == 9
    assert by_title["1. Introduction"].page == 4
    assert by_title["1.1 Brownian Motion"].page == 4
    assert by_title["2. Probability Theory"].page == 6
    assert by_title["3.2 Ornstein-Uhlenbeck Process"].page == 8
    assert by_title["6.5 Ornstein-Uhlenbeck Process"].page == 11
    assert by_title["11. Brownian Motion in Periodic Potentials"].page == 14
    assert any("S.4 Connection to Supersymmetry" in t and "Fokker-Planck Equation" in t for t in by_title)
    assert by_title["References"].page == 19
    assert by_title["Subject Index"].page == 20
    # Primary offset +3 and back-matter shift +2
    assert extracted.offset_rules[0].offset == 3
    assert any(r.offset == 2 and not r.is_global for r in extracted.offset_rules)


def test_link_toc_strict_prefix_and_no_header_links(tmp_path: Path) -> None:
    pdf_path = _build_ocr_style_book(tmp_path / "ocr_book.pdf")
    toc_text = "\n".join(
        [
            "1. Introduction  4",
            "  1.1 Brownian Motion  4",
            "2. Probability Theory  6",
            "  3.2 Ornstein-Uhlenbeck Process  8",
            "  6.5 Ornstein-Uhlenbeck Process  11",
            "11. Brownian Motion in Periodic Potentials  14",
            "  S.4 Connection to Supersymmetry and Exact Solutions of the Fokker-Planck Equation  17",
            "References  19",
            "Subject Index  20",
        ]
    )
    out = tmp_path / "linked.pdf"
    result = apply_toc_file(pdf_path, parse_toc_text(toc_text), out, link_toc=True)
    assert result["links_added"] == 9

    doc = pymupdf.open(out)
    try:
        p1_links = [l for l in doc[1].get_links() if l.get("kind") == pymupdf.LINK_GOTO]
        p2_links = [l for l in doc[2].get_links() if l.get("kind") == pymupdf.LINK_GOTO]
        assert len(p1_links) == 4
        assert len(p2_links) == 5
        # No link on header y < 55
        assert all(l["from"].y0 >= 55 for l in p1_links + p2_links)
        # Verify 6.5 jumps to PDF page 11 (0-based 10), NOT page 8 (3.2)
        # Verify 11. jumps to PDF page 14 (0-based 13), NOT page 4 (1.1)
        p2_dests = [l["page"] + 1 for l in sorted(p2_links, key=lambda item: item["from"].y0)]
        assert p2_dests == [11, 14, 17, 19, 20]
    finally:
        doc.close()


def test_pagemode_use_outlines_preserved_via_pikepdf(bookmarked_pdf: Path, tmp_path: Path) -> None:
    corrupted = tmp_path / "corrupted.pdf"
    with pikepdf.open(bookmarked_pdf) as pdf:
        pdf.Root.PageMode = pikepdf.Name.UseAttachments
        pdf.save(corrupted)

    with pikepdf.open(corrupted) as pdf:
        assert str(pdf.Root.get("/PageMode")) == "/UseAttachments"

    changed = ensure_pagemode_use_outlines(corrupted)
    assert changed is True
    with pikepdf.open(corrupted) as pdf:
        assert str(pdf.Root.get("/PageMode")) == "/UseOutlines"

    # Also verify compress_pdf fixes /UseAttachments on a bookmarked PDF
    corrupted2 = tmp_path / "corrupted2.pdf"
    with pikepdf.open(corrupted) as pdf:
        pdf.Root.PageMode = pikepdf.Name.UseAttachments
        pdf.save(corrupted2)
    comp_out = tmp_path / "compressed.pdf"
    compress_pdf(corrupted2, comp_out, preset="lossless", gs_mode="off")
    with pikepdf.open(comp_out) as pdf:
        assert str(pdf.Root.get("/PageMode")) == "/UseOutlines"


def test_headings_suppresses_backmatter_citations_and_boilerplate(tmp_path: Path) -> None:
    pdf_path = _build_ocr_style_book(tmp_path / "ocr_book.pdf")
    doc = open_pdf(pdf_path)
    try:
        h_doc = extract_toc(doc, method="headings")
    finally:
        doc.close()

    titles = [e.title for e in h_doc.entries]
    assert not any("ISBN" in t or "Copyright" in t for t in titles)
    assert not any("Einstein" in t or "Smoluchowski" in t for t in titles)
    assert titles.count("References") == 1
    assert "Subject Index" in titles


def test_validate_practical_warnings() -> None:
    entries = [
        TocEntry(level=1, title="Chapter 1", page=2, line_no=1),
        TocEntry(level=2, title="Section A", page=3, line_no=2),
        TocEntry(level=2, title="Section A", page=3, line_no=3),
    ]
    issues = validate_entries(entries, page_count=100)
    assert any(i.level == "warning" and "duplicate title" in i.message for i in issues)

    sparse = [TocEntry(level=1, title="Only One", page=1, line_no=1)]
    sparse_issues = validate_entries(sparse, page_count=100)
    assert any(i.level == "warning" and "unusually few" in i.message for i in sparse_issues)

    dense = [TocEntry(level=1, title=f"Item {i}", page=(i % 15) + 1, line_no=i + 1) for i in range(40)]
    dense_issues = validate_entries(dense, page_count=15)
    assert any(i.level == "warning" and "unusually high" in i.message for i in dense_issues)


def test_pyproject_pep639_metadata() -> None:
    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["license"] == "MIT"
    classifiers = data["project"].get("classifiers", [])
    assert not any(c.startswith("License ::") for c in classifiers)
    deps = data["project"]["dependencies"]
    assert any(d.startswith("pikepdf") for d in deps)
