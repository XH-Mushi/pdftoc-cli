"""Unit tests for multi-book OCR hardening, quality gating, segmented offsets, and /SMask parallel compression."""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pymupdf
import pytest

from pdftoc.compress import _is_jbig2_or_mrc_dominant
from pdftoc.errors import PdftocError
from pdftoc.extract import (
    detect_garbled_text_layer,
    extract_toc,
    headings_quality_score,
    printed_quality_score,
)
from pdftoc.layout import merge_visual_lines
from pdftoc.models import OffsetRule, TextLine, TocEntry
from pdftoc.parallel_images import _preflight_parallel, rewrite_images_parallel
from pdftoc.printed import (
    _build_segmented_rules,
    _decode_ocr_page_token,
    _extract_body_page_offsets,
    _repair_printed_pages,
    iter_printed_toc_items,
    parse_printed_toc_line,
)
from pdftoc.subheadings import _looks_like_title_text
from pdftoc.validate import validate_entries


def test_image_only_pdf_raises_clear_ocr_error(tmp_path: Path) -> None:
    pdf_path = tmp_path / "image_only.pdf"
    doc = pymupdf.open()
    for i in range(25):
        page = doc.new_page(width=400, height=600)
        if i == 0:
            page.insert_text((40, 100), "Digitized by Google Books Copyright Notice", fontsize=12)
    doc.save(pdf_path)
    doc.close()

    doc = pymupdf.open(pdf_path)
    try:
        with pytest.raises(PdftocError, match="no usable OCR text layer"):
            extract_toc(doc, method="auto")
    finally:
        doc.close()


def test_garbled_cjk_detection_and_quality_scores() -> None:
    garbled_pages = ["攻 人 旨 钢 本 人 四 和 波 咯 办 所 习 哩 " * 25]
    assert detect_garbled_text_layer(garbled_pages) is True
    normal_cn = ["第一章 绪论\n本文研究偏微分方程的边值问题及其正则性理论。" * 10]
    assert detect_garbled_text_layer(normal_cn) is False

    noisy_headings = [
        TocEntry(level=1, title="THE ROMAN EMPIRE", page=i + 1) for i in range(15)
    ] + [
        TocEntry(level=1, title="* footnote sentence ending in a period and very long.", page=20 + i)
        for i in range(10)
    ]
    clean_printed = [
        TocEntry(level=1, title=f"CHAPTER {i}. Topic {i}", page=i * 10, printed_page=i * 10)
        for i in range(1, 10)
    ]
    h_score = headings_quality_score(noisy_headings, page_count=100)
    p_score = printed_quality_score(clean_printed, [(clean_printed[0], 15), (clean_printed[1], 25)], [OffsetRule(5)], 100)
    assert h_score < 0.35
    assert p_score > h_score


def test_merge_visual_lines_uses_baseline_for_bloated_bboxes() -> None:
    # Simulates OCR dot-leader bbox inflated to 38pt height while origin_y is exact
    lines = [
        TextLine("1. Formulas", 10.0, 0, "F", (33.0, 182.0, 280.0, 192.0), 0, 189.3),
        TextLine("1", 10.0, 0, "F", (332.0, 184.0, 336.0, 191.0), 0, 189.6),
        TextLine("2. Greek alphabet ...........", 10.0, 0, "F", (33.0, 171.6, 318.0, 210.0), 0, 200.1),
        TextLine("3", 10.0, 0, "F", (332.0, 194.7, 336.0, 202.2), 0, 200.3),
    ]
    merged = merge_visual_lines(lines)
    assert len(merged) == 2
    assert merged[0].text == "1. Formulas 1"
    assert merged[1].text.startswith("2. Greek alphabet") and merged[1].text.endswith("3")


def test_printed_toc_filters_headers_synopses_and_separates_chapters() -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=360, height=580)
    page.insert_text((140, 60), "CONTENTS. xix", fontsize=11)
    page.insert_text((35, 90), "SECTION PAGE", fontsize=8)
    page.insert_text((140, 110), "CHAPTER II", fontsize=11)
    page.insert_text((130, 125), "FOURIER RING", fontsize=10)
    page.insert_text((35, 142), "10. Introductory . . . . . . . . . . . . . . . 20", fontsize=10)
    page.insert_text((45, 156), "Historical. Definitions. Field of application.", fontsize=9)
    page.insert_text((35, 172), "CHAPTER III. STEADY STATE . . . . . . . . . . 29.", fontsize=10)
    page.insert_text((140, 190), "PAET II", fontsize=11)

    items = iter_printed_toc_items(page, 0)
    titles = [t for t, _, _ in items]
    pages = [p for _, p, _ in items]
    doc.close()

    assert not any("CONTENTS" in t for t in titles)
    assert not any("SECTION PAGE" in t for t in titles)
    assert not any("PAET" in t for t in titles)
    assert not any("Historical" in t for t in titles)
    assert "CHAPTER II FOURIER RING" in titles
    assert "10. Introductory" in titles
    assert "CHAPTER III. STEADY STATE" in titles
    assert pages == [20, 20, 29]

    # Standalone structural Roman line is not parsed as title + Roman page
    roman_line = TextLine("PAET II", 11.0, 0, "F", (140, 190, 320, 202), 0, 200)
    assert parse_printed_toc_line(roman_line, 360.0) is None


def test_ocr_page_token_and_outlier_repair() -> None:
    assert _decode_ocr_page_token("X69", 165, 175) == 169
    assert _decode_ocr_page_token("Ig", 14, 20) in (16, 19)

    entries = [
        TocEntry(level=1, title="A", page=370, printed_page=370),
        TocEntry(level=1, title="B", page=872, printed_page=872),  # 372 misread as 872
        TocEntry(level=1, title="C", page=375, printed_page=375),
        TocEntry(level=1, title="D", page=890, printed_page=890),  # out of range
    ]
    repaired = _repair_printed_pages(entries, max_page=488)
    assert repaired[1].printed_page == 372
    assert repaired[3].printed_page <= 488


def test_body_header_segmented_offset_rules() -> None:
    raw_texts = [""] * 120
    # PDF pages 13..52 -> printed 1..40 (offset +12)
    for p in range(1, 41):
        raw_texts[p + 12 - 1] = f"CHAPTER HEADER {p}\nBody text line."
    # PDF pages 55..114 -> printed 41..100 (offset +14)
    for p in range(41, 101):
        raw_texts[p + 14 - 1] = f"{p}\nCHAPTER HEADER\nBody text line."

    anchors = _extract_body_page_offsets(raw_texts, start_page=10, toc_pages={8, 9})
    rules = _build_segmented_rules(anchors, min_printed=1, max_printed=100, title_exceptions=[])
    assert rules[0].is_global and rules[0].offset == 14
    assert any(not r.is_global and r.offset == 12 and r.start == 1 and r.end == 40 for r in rules)


def test_validate_catches_noisy_and_repeated_tocs() -> None:
    repeated = [TocEntry(level=1, title="RUNNING HEADER", page=i + 1) for i in range(10)]
    issues = validate_entries(repeated, page_count=50, strict=True)
    assert any("repeated-title" in i.message and i.level == "error" for i in issues)

    garbled = [TocEntry(level=1, title="攻 人 旨 钢 本 人 四 和", page=i + 1) for i in range(10)]
    issues2 = validate_entries(garbled, page_count=50, strict=True)
    assert any("noisy/garbled" in i.message and i.level == "error" for i in issues2)


def test_subheadings_filters_discourse_and_keeps_valid_titles() -> None:
    for bad in (
        "Therefore",
        "Thus",
        "Similarly",
        "Therefore by Green's Theorem",
        "Substituting",
        "Take OC = a",
        "Illustrative Example",
        "Form (117)",
        "Ji^ Jo",
        "Mark",
    ):
        assert _looks_like_title_text(bad) is False, f"should reject {bad!r}"

    for good in (
        "Eigenvalues for F = 0",
        "Boundary Condition at E = Emin",
        "Generalizations",
        "Normalization",
        "Matrix Continued Fractions",
    ):
        assert _looks_like_title_text(good) is True, f"should keep {good!r}"


def test_parallel_images_supports_smask_and_mrc_detection(tmp_path: Path) -> None:
    src = tmp_path / "smask_book.pdf"
    dst = tmp_path / "smask_out.pdf"
    doc = pymupdf.open()
    for i in range(64):
        page = doc.new_page(width=300, height=400)
        # Unique RGBA samples per page so neither the image nor its /SMask is shared
        w, h = 160, 200
        row = bytes(((i * 3 + x) % 256, (i * 5 + x) % 256, (i * 7 + x) % 256, (100 + i + (x % 50)) % 256)[k] for x in range(w) for k in range(4))
        pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, row * h, True)
        page.insert_image(pymupdf.Rect(20, 20, 280, 380), pixmap=pix)
        page.insert_text((30, 15), f"Page {i + 1}", fontsize=10)
    doc.save(src)
    doc.close()

    assert _preflight_parallel(src) == 64
    opts = {"dpi_threshold": 130, "dpi_target": 110, "quality": 60, "lossy": True, "lossless": True}
    assert rewrite_images_parallel(src, dst, opts, workers=2) is True
    assert dst.is_file() and dst.stat().st_size > 0
    # Flate RGB + Flate SMask is not JBIG2/JPX MRC
    assert _is_jbig2_or_mrc_dominant(src) is False
