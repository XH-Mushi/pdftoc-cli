"""PDF open/save helpers and metrics."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pikepdf
import pymupdf

from pdftoc.errors import IoError, PdftocError
from pdftoc.models import PdfMetrics, TocEntry


def open_pdf(path: str | Path, password: str | None = None) -> pymupdf.Document:
    file_path = Path(path)
    if not file_path.is_file():
        raise IoError(f"PDF not found: {file_path}")
    try:
        doc = pymupdf.open(file_path)
    except Exception as exc:  # noqa: BLE001
        raise PdftocError(f"failed to open PDF {file_path}: {exc}") from exc
    if doc.is_encrypted:
        if not password or not doc.authenticate(password):
            doc.close()
            raise PdftocError(f"PDF is encrypted and password was not accepted: {file_path}")
    if doc.page_count <= 0:
        doc.close()
        raise PdftocError(f"PDF has no pages: {file_path}")
    return doc


def count_links(doc: pymupdf.Document) -> int:
    total = 0
    for page in doc:
        total += len(page.get_links())
    return total


def page_has_text(doc: pymupdf.Document) -> bool:
    for page in doc:
        if page.get_text("text").strip():
            return True
    return False


def collect_metrics(path: str | Path, password: str | None = None) -> PdfMetrics:
    file_path = Path(path)
    doc = open_pdf(file_path, password=password)
    try:
        return PdfMetrics(
            path=str(file_path),
            size_bytes=file_path.stat().st_size,
            pages=doc.page_count,
            bookmarks=len(doc.get_toc()),
            links=count_links(doc),
            has_text=page_has_text(doc),
        )
    finally:
        doc.close()


def extract_page_texts(doc: pymupdf.Document) -> list[str]:
    return [page.get_text("text") for page in doc]


def normalize_text_layer(text: str) -> str:
    return " ".join(text.split())


def text_layers_preserved(before: list[str], after: list[str]) -> bool:
    if len(before) != len(after):
        return False
    for left, right in zip(before, after):
        if normalize_text_layer(left) != normalize_text_layer(right):
            return False
    return True


def get_pagemode(doc: pymupdf.Document) -> str | None:
    kind, value = doc.xref_get_key(doc.pdf_catalog(), "PageMode")
    if kind == "null":
        return None
    return value.lstrip("/")


def ensure_pagemode_use_outlines(
    path: str | Path,
    *,
    password: str | None = None,
    force: bool = False,
) -> bool:
    """Guarantee Catalog /PageMode is /UseOutlines when the PDF carries bookmarks.

    Some PyMuPDF versions rewrite /PageMode (for example to /UseAttachments)
    during garbage-collected saves. Using pikepdf preserves /UseOutlines reliably.
    """
    file_path = Path(path)
    with pikepdf.open(file_path, password=password or "") as pdf:
        has_outlines = "/Outlines" in pdf.Root
        if not force and not has_outlines:
            return False
        current = str(pdf.Root.get("/PageMode", ""))
        if current == "/UseOutlines":
            return False
        pdf.Root.PageMode = pikepdf.Name.UseOutlines
        tmp = make_temp_pdf(file_path)
        try:
            pdf.save(
                tmp,
                object_stream_mode=pikepdf.ObjectStreamMode.preserve,
                recompress_flate=False,
            )
            atomic_replace(tmp, file_path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
    return True


def snapshot_outline(doc: pymupdf.Document) -> list[TocEntry]:
    entries: list[TocEntry] = []
    for item in doc.get_toc(simple=False):
        level, title, page = item[0], item[1], item[2]
        dest = item[3] if len(item) > 3 else None
        y = None
        if isinstance(dest, dict) and dest.get("to") is not None:
            y = float(dest["to"].y)
        entries.append(TocEntry(level=int(level), title=str(title), page=int(page), y=y))
    return entries


def snapshot_links(doc: pymupdf.Document) -> list[list[dict]]:
    return [page.get_links() for page in doc]


def atomic_replace(src_tmp: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src_tmp, dest)


def make_temp_pdf(near: Path) -> Path:
    near.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{near.stem}.", suffix=".pdf", dir=str(near.parent))
    os.close(fd)
    return Path(name)


def default_output_path(src: Path, suffix: str, out_dir: Path | None = None) -> Path:
    name = f"{src.stem}{suffix}{src.suffix}"
    if out_dir is not None:
        return out_dir / name
    return src.with_name(name)
