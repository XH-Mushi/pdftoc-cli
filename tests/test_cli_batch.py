from __future__ import annotations

from pathlib import Path

import pymupdf

from pdftoc.cli import main
from pdftoc.exit_codes import IO, OK, USAGE
from tests.factories import build_sample_pdf, write_toc


TOC = """
Chapter 1 Introduction  3
  1.1 Background  4
Chapter 2 Methods  5
  2.1 Pipeline  6
Appendix A Notes  7
"""


def test_cli_export_extract_validate_apply(bookmarked_pdf: Path, sample_pdf: Path, tmp_path: Path) -> None:
    toc_out = tmp_path / "exported.toc.txt"
    assert main(["export", str(bookmarked_pdf), "-o", str(toc_out), "--with-y"]) == OK
    assert toc_out.is_file()
    exported = toc_out.read_text(encoding="utf-8")
    assert "Chapter 1 Introduction" in exported

    extracted = tmp_path / "extracted.toc.txt"
    assert main(["extract", str(sample_pdf), "-o", str(extracted), "--method", "printed"]) == OK
    extracted_text = extracted.read_text(encoding="utf-8")
    assert "Chapter 1" in extracted_text
    assert "@offset" in extracted_text

    toc_file = write_toc(tmp_path / "manual.toc.txt", TOC)
    assert main(["validate", str(sample_pdf), str(toc_file)]) == OK

    applied = tmp_path / "applied.pdf"
    assert (
        main(
            [
                "apply",
                str(sample_pdf),
                "--toc",
                str(toc_file),
                "-o",
                str(applied),
                "--link-toc",
                "--toc-pages",
                "2",
            ]
        )
        == OK
    )
    doc = pymupdf.open(applied)
    try:
        assert len(doc.get_toc()) == 5
        assert doc[1].get_links()
    finally:
        doc.close()


def test_cli_process_and_compress(bookmarked_pdf: Path, tmp_path: Path) -> None:
    processed = tmp_path / "processed.pdf"
    assert (
        main(
            [
                "process",
                str(bookmarked_pdf),
                "-o",
                str(processed),
                "--preset",
                "lossless",
                "--gs",
                "off",
            ]
        )
        == OK
    )
    doc = pymupdf.open(processed)
    try:
        assert len(doc.get_toc()) == 5
        assert "Selectable body text" in doc[2].get_text()
    finally:
        doc.close()

    compressed = tmp_path / "c.pdf"
    assert main(["compress", str(bookmarked_pdf), "-o", str(compressed), "--gs", "off"]) == OK
    assert compressed.stat().st_size < bookmarked_pdf.stat().st_size


def test_batch_jobs_and_dry_run(tmp_path: Path) -> None:
    folder = tmp_path / "batch"
    folder.mkdir()
    pdfs = []
    for index in range(3):
        pdfs.append(build_sample_pdf(folder / f"doc{index}.pdf", with_bookmarks=True))
    out_dir = tmp_path / "out"
    code = main(
        [
            "compress",
            str(folder),
            "--out-dir",
            str(out_dir),
            "--jobs",
            "2",
            "--gs",
            "off",
        ]
    )
    assert code == OK
    outputs = list(out_dir.glob("*.pdf"))
    assert len(outputs) == 3

    dry_dir = tmp_path / "dry"
    code = main(
        [
            "batch",
            "compress",
            str(folder),
            "--out-dir",
            str(dry_dir),
            "--dry-run",
            "--gs",
            "off",
        ]
    )
    assert code == OK
    assert not dry_dir.exists() or not list(dry_dir.glob("*.pdf"))


def test_error_handling_missing_and_invalid(sample_pdf: Path, tmp_path: Path) -> None:
    assert main(["compress", str(tmp_path / "missing.pdf")]) == IO
    bad = write_toc(tmp_path / "bad.toc.txt", "Chapter 1  99\n")
    assert main(["validate", str(sample_pdf), str(bad)]) == USAGE
    assert main(["apply", str(sample_pdf), "--toc", str(bad), "-o", str(tmp_path / "x.pdf")]) == USAGE
    assert main(["validate", str(sample_pdf), str(tmp_path / "nope.txt")]) == USAGE


def test_cli_help() -> None:
    try:
        main(["--help"])
        raised = False
    except SystemExit as exc:
        raised = True
        assert exc.code == 0
    assert raised
