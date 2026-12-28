"""Parallel image downsampling for lossy compression.

``Document.rewrite_images`` is single-threaded and dominates lossy compression
of scanned books.  For large documents the pages are split into contiguous
chunks with pikepdf (a structural copy, so image streams are untouched), each
chunk is rewritten by ``rewrite_images`` in a worker process, and the rewritten
image streams are copied back into the *original* document.  Page content,
annotations, outlines and catalog entries are therefore exactly those of the
input; only image XObjects change, as with the serial path.

If the image mapping cannot be established safely (inline images, shared
images, soft masks, differing image counts, encrypted input, worker failure),
the caller falls back to the serial ``rewrite_images``.
"""

from __future__ import annotations

import multiprocessing
import os
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pikepdf
import pymupdf
from pikepdf import parse_content_stream

PARALLEL_MIN_PAGES = 60
_MAX_WORKERS = 8


def parallel_worker_count(page_count: int) -> int:
    cpus = os.cpu_count() or 1
    if page_count < PARALLEL_MIN_PAGES or cpus < 2:
        return 1
    return max(1, min(cpus, _MAX_WORKERS, page_count // 15 or 1))


def _rewrite_chunk(args: tuple[str, int, int, str, dict]) -> str:
    src, start, end, out, options = args
    with pikepdf.open(src) as pdf:
        chunk = pikepdf.new()
        for index in range(start, end):
            chunk.pages.append(pdf.pages[index])
        chunk.save(out)
        chunk.close()
    doc = pymupdf.open(out)
    try:
        doc.rewrite_images(**options)
        doc.save(out + ".rw", garbage=1)
    finally:
        doc.close()
    return out + ".rw"


def _page_images(
    page: pikepdf.Page,
    names: list[tuple[str, ...]] | None = None,
) -> list[pikepdf.Object] | None:
    """Image XObjects of a page in painting order, or None if unsupported.

    When ``names`` is given, the resource-name path of each image (page
    resource name, plus names inside nested forms) is appended to it.
    """
    order: list[pikepdf.Object] = []
    seen: set[tuple[int, int]] = set()

    def walk(container, resources, depth: int, prefix: tuple[str, ...]) -> bool:
        xobjects = resources.get("/XObject") if resources is not None else None
        try:
            instructions = parse_content_stream(container, operators="Do BI ID EI")
        except Exception:  # noqa: BLE001
            return False
        for operands, operator in instructions:
            op = str(operator)
            if op == "BI":
                return False
            if op != "Do" or not operands:
                continue
            name = operands[0]
            if xobjects is None or name not in xobjects:
                return False
            target = xobjects[name]
            subtype = target.get("/Subtype")
            if subtype == pikepdf.Name.Image:
                if target.objgen not in seen:
                    seen.add(target.objgen)
                    order.append(target)
                    if names is not None:
                        names.append(prefix + (str(name),))
            elif subtype == pikepdf.Name.Form:
                if depth > 4:
                    return False
                if not walk(target, target.get("/Resources", resources), depth + 1, prefix + (str(name),)):
                    return False
        return True

    if not walk(page.obj, page.Resources, 0, ()):
        return None
    return order


def _resolve_name_path(page: pikepdf.Page, name_path: tuple[str, ...]):
    resources = page.Resources
    target = None
    for name in name_path:
        xobjects = resources.get("/XObject") if resources is not None else None
        if xobjects is None or pikepdf.Name(name) not in xobjects:
            return None
        target = xobjects[pikepdf.Name(name)]
        if target.get("/Subtype") == pikepdf.Name.Form:
            resources = target.get("/Resources", resources)
    if target is None or target.get("/Subtype") != pikepdf.Name.Image:
        return None
    return target


_UNSAFE_IMAGE_KEYS = ("/SMask", "/Mask", "/Alternates", "/OPI")


def _value_text(value) -> str:
    if isinstance(value, pikepdf.Object):
        return value.unparse().decode("latin1")
    return str(value)


def _transplant(original: Path, chunks: list[str], dest: Path) -> bool:
    staged: list[tuple[int, tuple[str, ...], bytes, dict[str, str]]] = []
    used: set[int] = set()
    with pikepdf.open(original) as orig:
        index = 0
        for chunk_path in chunks:
            with pikepdf.open(chunk_path) as chunk:
                for chunk_page in chunk.pages:
                    if index >= len(orig.pages):
                        return False
                    name_paths: list[tuple[str, ...]] = []
                    before = _page_images(orig.pages[index], name_paths)
                    after = _page_images(chunk_page)
                    index += 1
                    if before is None or after is None or len(before) != len(after):
                        return False
                    if len(name_paths) != len(before):
                        return False
                    for position, (old, new) in enumerate(zip(before, after)):
                        if any(key in old for key in _UNSAFE_IMAGE_KEYS):
                            return False
                        if any(key in new for key in _UNSAFE_IMAGE_KEYS):
                            return False
                        if any(
                            isinstance(value, pikepdf.Object) and value.is_indirect
                            for key, value in new.items()
                            if key != "/Length"
                        ):
                            return False
                        xref = old.objgen[0]
                        if xref in used:
                            # shared image: serial path decides once globally
                            return False
                        used.add(xref)
                        for key in list(old.keys()):
                            if key != "/Length" and key not in new.keys():
                                del old[key]
                        for key, value in new.items():
                            if key == "/Length":
                                continue
                            old[key] = (
                                pikepdf.Object.parse(value.unparse())
                                if isinstance(value, pikepdf.Object)
                                else value
                            )
                        staged.append(
                            (
                                index - 1,
                                name_paths[position],
                                new.read_raw_bytes(),
                                {
                                    str(key): _value_text(value)
                                    for key, value in old.items()
                                    if key != "/Length"
                                },
                            )
                        )
        if index != len(orig.pages):
            return False
        fd, tmp_name = tempfile.mkstemp(prefix=".pdftoc-img-", suffix=".pdf", dir=str(dest.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        orig.save(tmp)

    # Saving may renumber objects, so resolve each image again by page and
    # resource-name path instead of trusting the xref recorded before saving.
    resolved: list[tuple[int, bytes, dict[str, str]]] = []
    with pikepdf.open(tmp) as saved:
        for page_index, name_path, raw, keys in staged:
            target = _resolve_name_path(saved.pages[page_index], name_path)
            if target is None or target.objgen[0] <= 0:
                tmp.unlink(missing_ok=True)
                return False
            resolved.append((target.objgen[0], raw, keys))
    if len({xref for xref, _, _ in resolved}) != len(resolved):
        tmp.unlink(missing_ok=True)
        return False

    doc = pymupdf.open(tmp)
    try:
        for xref, raw, keys in resolved:
            # update_stream stores the bytes verbatim but drops /Filter and
            # /DecodeParms, so restore them from the rewritten image dictionary.
            doc.update_stream(xref, raw, compress=0)
            for key in ("/Filter", "/DecodeParms"):
                if key in keys:
                    doc.xref_set_key(xref, key[1:], keys[key])
        doc.save(dest, garbage=0)
    finally:
        doc.close()
        tmp.unlink(missing_ok=True)
    return True


def rewrite_images_parallel(
    src: Path,
    dest: Path,
    options: dict,
    *,
    workers: int,
) -> bool:
    """Rewrite images into ``dest`` using worker processes.

    Returns True on success. Returns False when the parallel path is not
    applicable; ``dest`` is then unspecified and the caller must run the
    serial path.
    """
    if workers <= 1 or "fork" not in multiprocessing.get_all_start_methods():
        return False
    try:
        with pikepdf.open(src) as pdf:
            if pdf.is_encrypted:
                return False
            page_count = len(pdf.pages)
    except Exception:  # noqa: BLE001
        return False
    if page_count < PARALLEL_MIN_PAGES:
        return False

    workers = min(workers, page_count)
    step = (page_count + workers - 1) // workers
    ranges = [(start, min(page_count, start + step)) for start in range(0, page_count, step)]
    try:
        with tempfile.TemporaryDirectory(prefix="pdftoc-img-", dir=str(dest.parent)) as tmpdir:
            jobs = [
                (str(src), start, end, str(Path(tmpdir) / f"chunk_{start}.pdf"), dict(options))
                for start, end in ranges
            ]
            context = multiprocessing.get_context("fork")
            with ProcessPoolExecutor(max_workers=len(jobs), mp_context=context) as pool:
                chunks = list(pool.map(_rewrite_chunk, jobs))
            return _transplant(src, chunks, dest)
    except Exception:  # noqa: BLE001
        return False
