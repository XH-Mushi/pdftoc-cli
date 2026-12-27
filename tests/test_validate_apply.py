from __future__ import annotations

from pathlib import Path

import pymupdf

from pdftoc.errors import ValidationError
from pdftoc.outline import apply_toc_file
from pdftoc.pdfio import get_pagemode, open_pdf
from pdftoc.toc_text import parse_toc_text, resolve_document_pages
from pdftoc.validate import validate_document
from tests.factories import write_toc


VALID_TOC = """
Chapter 1 Introduction  3
  1.1 Background  4
Chapter 2 Methods  5
  2.1 Pipeline  6
Appendix A Notes  7
"""

OFFSET_TOC = """
@offset +2
Chapter 1 Introduction  1
  1.1 Background  2
Chapter 2 Methods  3
  2.1 Pipeline  4
Appendix A Notes  5
"""


def test_validate_page_bounds_and_hierarchy(sample_pdf: Path) -> None:
    doc = open_pdf(sample_pdf)
    try:
        bad_page = resolve_document_pages(parse_toc_text("Chapter 1  99\n"))
        issues = validate_document(bad_page, doc)
        assert any(item.level == "error" and "out of range" in item.message for item in issues)

        jump = resolve_document_pages(parse_toc_text("Chapter 1  3\n    Too deep  4\n"))
        issues = validate_document(jump, doc)
        assert any("hierarchy jump" in item.message for item in issues)

        mono = resolve_document_pages(
            parse_toc_text("Chapter 1  5\nChapter 2  3\n")
        )
        issues = validate_document(mono, doc)
        assert any(item.level == "warning" and "non-monotonic" in item.message for item in issues)
    finally:
        doc.close()


def test_apply_writes_y_and_pagemode(sample_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "applied.pdf"
    toc = resolve_document_pages(parse_toc_text(VALID_TOC))
    result = apply_toc_file(sample_pdf, toc, out)
    assert result["entries"] == 5

    doc = pymupdf.open(out)
    try:
        outline = doc.get_toc(simple=False)
        assert len(outline) == 5
        dest = outline[0][3]
        assert dest["page"] == 2
        y = float(dest["to"].y)
        # heading inserted at origin y=80; located top should be near the glyph box
        assert 50 <= y <= 85
        page = doc[2]
        hits = page.search_for("Chapter 1 Introduction")
        assert hits
        assert abs(y - (hits[0].y0 - 2.0)) < 3.0
        assert get_pagemode(doc) == "UseOutlines"
        # original internal link preserved
        assert doc[0].get_links()
        assert "Selectable body text" in doc[2].get_text()
    finally:
        doc.close()


def test_apply_offset_rules(sample_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "offset.pdf"
    toc = parse_toc_text(OFFSET_TOC)
    apply_toc_file(sample_pdf, toc, out)
    doc = pymupdf.open(out)
    try:
        simple = doc.get_toc()
        assert simple[0][2] == 3
        assert simple[-1][2] == 7
    finally:
        doc.close()


def test_apply_clickable_toc_links(sample_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "linked.pdf"
    toc = parse_toc_text(VALID_TOC)
    before = pymupdf.open(sample_pdf)
    try:
        original_text = before[1].get_text()
        original_pages = before.page_count
    finally:
        before.close()

    result = apply_toc_file(sample_pdf, toc, out, link_toc=True, toc_pages="2")
    assert result["links_added"] >= 4

    doc = pymupdf.open(out)
    try:
        assert doc.page_count == original_pages
        assert doc[1].get_text() == original_text
        links = [item for item in doc[1].get_links() if item.get("kind") == pymupdf.LINK_GOTO]
        assert len(links) >= 4
        pages = {item["page"] for item in links}
        assert 2 in pages  # 0-based chapter 1
        # jump target carries a y coordinate
        assert any(item.get("to") is not None for item in links)
    finally:
        doc.close()


def test_apply_rejects_invalid(sample_pdf: Path, tmp_path: Path) -> None:
    toc = parse_toc_text("Chapter 1  99\n")
    try:
        apply_toc_file(sample_pdf, toc, tmp_path / "bad.pdf")
        raised = False
    except ValidationError:
        raised = True
    assert raised
