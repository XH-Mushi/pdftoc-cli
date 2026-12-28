"""Parallel read-only page scans for large documents.

PyMuPDF text extraction holds the GIL, so threads do not help (measured slower
than serial).  Worker *processes* do: each opens the PDF itself and scans a
contiguous page range.  Process start-up costs a few hundred milliseconds, so
parallel scans are only used for documents with at least ``PARALLEL_MIN_PAGES``
pages, and any failure silently falls back to the serial path.
"""

from __future__ import annotations

import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor

import pymupdf

from pdftoc.models import TextLine

PARALLEL_MIN_PAGES = 60
_MAX_WORKERS = 8


def scan_workers(page_count: int) -> int:
    cpus = os.cpu_count() or 1
    if page_count < PARALLEL_MIN_PAGES or cpus < 2:
        return 1
    if os.environ.get("PDFTOC_NO_PARALLEL"):
        return 1
    if "fork" not in multiprocessing.get_all_start_methods():
        return 1
    return max(1, min(cpus, _MAX_WORKERS))


def _document_path(doc: pymupdf.Document) -> str | None:
    name = getattr(doc, "name", "") or ""
    if not name or not os.path.isfile(name):
        return None
    if doc.is_encrypted:
        return None
    return name


def _ranges(page_count: int, workers: int) -> list[tuple[int, int]]:
    step = (page_count + workers - 1) // workers
    return [(start, min(page_count, start + step)) for start in range(0, page_count, step)]


def _scan_lines(args: tuple[str, int, int]) -> list[tuple[int, list[TextLine]]]:
    from pdftoc.layout import iter_page_lines

    path, start, end = args
    doc = pymupdf.open(path)
    try:
        return [(index, iter_page_lines(doc[index], index)) for index in range(start, end)]
    finally:
        doc.close()


def _scan_text(args: tuple[str, int, int]) -> list[str]:
    path, start, end = args
    doc = pymupdf.open(path)
    try:
        return [doc[index].get_text("text") for index in range(start, end)]
    finally:
        doc.close()


def _run(worker, path: str, page_count: int, workers: int):
    context = multiprocessing.get_context("fork")
    jobs = [(path, start, end) for start, end in _ranges(page_count, workers)]
    with ProcessPoolExecutor(max_workers=len(jobs), mp_context=context) as pool:
        parts = list(pool.map(worker, jobs))
    merged = []
    for part in parts:
        merged.extend(part)
    return merged


def prefetch_page_lines(
    doc: pymupdf.Document,
    cache: dict[int, list[TextLine]],
) -> bool:
    """Fill ``cache`` with layout lines of every page, in parallel when worthwhile."""
    page_count = doc.page_count
    workers = scan_workers(page_count)
    path = _document_path(doc) if workers > 1 else None
    if path is None or len(cache) >= page_count:
        return False
    try:
        scanned = _run(_scan_lines, path, page_count, workers)
    except Exception:  # noqa: BLE001
        return False
    if len(scanned) != page_count:
        return False
    for index, lines in scanned:
        cache.setdefault(index, lines)
    return True


def extract_page_texts(doc: pymupdf.Document) -> list[str]:
    """Plain text of every page (parallel for large documents)."""
    page_count = doc.page_count
    workers = scan_workers(page_count)
    path = _document_path(doc) if workers > 1 else None
    if path is not None:
        try:
            texts = _run(_scan_text, path, page_count, workers)
            if len(texts) == page_count:
                return texts
        except Exception:  # noqa: BLE001
            pass
    return [page.get_text("text") for page in doc]
