from __future__ import annotations

from pathlib import Path

import pymupdf

from pdftoc.compress import compress_pdf
from pdftoc.pdfio import collect_metrics, get_pagemode


def _assert_navigation_preserved(src: Path, dest: Path) -> None:
    before = pymupdf.open(src)
    after = pymupdf.open(dest)
    try:
        assert after.page_count == before.page_count
        assert len(after.get_toc()) == len(before.get_toc())
        assert [item[1] for item in after.get_toc()] == [item[1] for item in before.get_toc()]
        if before.get_toc():
            assert get_pagemode(after) == "UseOutlines"
        assert len(after[0].get_links()) >= len(before[0].get_links())
        for index in range(before.page_count):
            assert " ".join(before[index].get_text().split()) == " ".join(after[index].get_text().split())
    finally:
        before.close()
        after.close()


def test_lossless_reduces_size_and_preserves(bookmarked_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "lossless.pdf"
    before = collect_metrics(bookmarked_pdf)
    result = compress_pdf(bookmarked_pdf, out, preset="lossless", gs_mode="off")
    assert out.is_file()
    assert result.after_bytes < result.before_bytes
    assert result.bookmarks_after == before.bookmarks
    assert result.links_after >= before.links
    assert result.text_preserved
    _assert_navigation_preserved(bookmarked_pdf, out)


def test_ebook_preset_reduces_and_preserves(bookmarked_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "ebook.pdf"
    result = compress_pdf(bookmarked_pdf, out, preset="ebook", gs_mode="off")
    assert result.after_bytes < result.before_bytes
    _assert_navigation_preserved(bookmarked_pdf, out)


def test_target_mb_mode(bookmarked_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "target.pdf"
    # generous target: should succeed via lossless or light presets
    result = compress_pdf(bookmarked_pdf, out, target_mb=5.0, gs_mode="off")
    assert out.is_file()
    assert result.after_bytes <= 5 * 1024 * 1024
    _assert_navigation_preserved(bookmarked_pdf, out)


def test_compress_dry_run_writes_nothing(bookmarked_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "dry.pdf"
    result = compress_pdf(bookmarked_pdf, out, dry_run=True, gs_mode="off")
    assert result.dry_run
    assert not out.exists()
