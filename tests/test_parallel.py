"""Parallel paths (process scans, parallel image rewrite) and serial fallbacks."""

from __future__ import annotations

import random
from pathlib import Path

import pikepdf
import pymupdf
import pytest

from pdftoc import pagescan
from pdftoc.compress import compress_pdf
from pdftoc.extract import extract_toc
from pdftoc.layout import iter_page_lines
from pdftoc.parallel_images import parallel_worker_count, rewrite_images_parallel
from pdftoc.pdfio import get_pagemode

OPTS = {"dpi_threshold": 160, "dpi_target": 140, "quality": 75, "lossy": True, "lossless": True}


def _scan_like_pdf(path: Path, pages: int = 72, *, links: bool = True) -> Path:
    """Pages with a 300-DPI gray noise image plus a text layer and links."""
    rng = random.Random(7)
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=420, height=600)
        width, height = 900, 1300
        samples = bytes(rng.randrange(256) for _ in range(width * height // 16))
        samples = (samples * 16)[: width * height]
        pix = pymupdf.Pixmap(pymupdf.csGRAY, width, height, samples, False)
        page.insert_image(pymupdf.Rect(20, 30, 400, 580), pixmap=pix)
        page.insert_text((40, 20), f"{index + 1} Chapter heading {index + 1}", fontsize=11)
        page.insert_text((40, 595), f"Section {index + 1}.1 Body text line", fontsize=9)
    if links:
        for index in range(min(5, pages)):
            doc[0].insert_link(
                {
                    "kind": pymupdf.LINK_GOTO,
                    "from": pymupdf.Rect(40, 40 + 15 * index, 200, 52 + 15 * index),
                    "page": pages - 1 - index,
                    "to": pymupdf.Point(0, 10),
                }
            )
    doc.set_toc([[1, f"Chapter {i + 1}", i + 1] for i in range(pages)])
    doc.set_pagemode("UseOutlines")
    doc.save(path)
    doc.close()
    return path


def _image_signature(path: Path) -> list[tuple]:
    signature = []
    with pikepdf.open(path) as pdf:
        for page in pdf.pages:
            for value in page.Resources.get("/XObject", {}).values():
                if value.get("/Subtype") == pikepdf.Name.Image:
                    keys = tuple(
                        sorted((str(k), str(v)) for k, v in value.items() if k not in ("/Length", "/Name"))
                    )
                    signature.append((keys, value.read_raw_bytes()))
    return signature


def _render(path: Path) -> list[bytes]:
    doc = pymupdf.open(path)
    try:
        return [page.get_pixmap(dpi=40).samples for page in doc]
    finally:
        doc.close()


def test_parallel_image_rewrite_matches_serial(tmp_path: Path) -> None:
    src = _scan_like_pdf(tmp_path / "scan.pdf")
    serial = tmp_path / "serial.pdf"
    doc = pymupdf.open(src)
    doc.rewrite_images(**OPTS)
    doc.save(serial, garbage=1)
    doc.close()

    parallel = tmp_path / "parallel.pdf"
    assert rewrite_images_parallel(src, parallel, OPTS, workers=4)

    assert _image_signature(parallel) == _image_signature(serial)
    assert _render(parallel) == _render(serial)
    a, b = pymupdf.open(src), pymupdf.open(parallel)
    try:
        assert len(b.get_toc()) == len(a.get_toc()) == 72
        assert sum(len(p.get_links()) for p in b) == sum(len(p.get_links()) for p in a) == 5
        assert [p.get_text() for p in a] == [p.get_text() for p in b]
    finally:
        a.close()
        b.close()


def test_parallel_compress_target_preserves_navigation(tmp_path: Path) -> None:
    src = _scan_like_pdf(tmp_path / "scan.pdf")
    out = tmp_path / "small.pdf"
    result = compress_pdf(src, out, target_mb=0.5)
    assert result.bookmarks_after == 72
    assert result.links_after == 5
    assert result.text_preserved
    doc = pymupdf.open(out)
    try:
        assert get_pagemode(doc) == "UseOutlines"
    finally:
        doc.close()


def test_parallel_image_rewrite_falls_back_for_shared_images(tmp_path: Path) -> None:
    src = _scan_like_pdf(tmp_path / "scan.pdf", links=False)
    shared = tmp_path / "shared.pdf"
    with pikepdf.open(src) as pdf:
        first = next(iter(pdf.pages[0].Resources.XObject.values()))
        for page in pdf.pages[1:]:
            for key in list(page.Resources.XObject.keys()):
                page.Resources.XObject[key] = first
        pdf.save(shared)
    assert not rewrite_images_parallel(shared, tmp_path / "out.pdf", OPTS, workers=4)


def test_parallel_disabled_for_small_documents_and_single_worker(tmp_path: Path) -> None:
    assert parallel_worker_count(10) == 1
    assert pagescan.scan_workers(10) == 1
    small = _scan_like_pdf(tmp_path / "small.pdf", pages=5)
    assert not rewrite_images_parallel(small, tmp_path / "out.pdf", OPTS, workers=4)
    big = _scan_like_pdf(tmp_path / "big.pdf", pages=64, links=False)
    assert not rewrite_images_parallel(big, tmp_path / "out2.pdf", OPTS, workers=1)


def test_parallel_page_scans_match_serial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _scan_like_pdf(tmp_path / "scan.pdf", pages=66, links=False)
    doc = pymupdf.open(src)
    try:
        serial_lines = [iter_page_lines(page, i) for i, page in enumerate(doc)]
        serial_texts = [page.get_text("text") for page in doc]
        cache: dict[int, list] = {}
        assert pagescan.scan_workers(doc.page_count) > 1
        assert pagescan.prefetch_page_lines(doc, cache)
        assert [cache[i] for i in range(doc.page_count)] == serial_lines
        assert pagescan.extract_page_texts(doc) == serial_texts

        parallel_toc = extract_toc(doc, "headings")
        monkeypatch.setenv("PDFTOC_NO_PARALLEL", "1")
        assert pagescan.scan_workers(doc.page_count) == 1
        assert not pagescan.prefetch_page_lines(doc, {})
        assert pagescan.extract_page_texts(doc) == serial_texts
        serial_toc = extract_toc(doc, "headings")
        assert parallel_toc.entries == serial_toc.entries
    finally:
        doc.close()
