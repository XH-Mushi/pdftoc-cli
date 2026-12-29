"""Parallel image downsampling for lossy compression.

Document.rewrite_images is single-threaded and dominates lossy compression
of scanned books. For large documents the pages are split into contiguous
chunks with pikepdf (a structural copy, so image streams are untouched), each
chunk is rewritten by rewrite_images in a worker process, and the rewritten
image streams (and unshared /SMask streams) are copied back into the original
document. Page content, annotations, outlines and catalog entries are therefore
exactly those of the input; only image XObjects change, as with the serial path.

A fast preflight verifies compatibility before spawning workers. If the image
mapping cannot be established safely (inline images, shared images, /Mask,
differing image counts, encrypted input, worker failure), the caller falls back
to the serial rewrite_images.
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
_UNSAFE_IMAGE_KEYS = ("/Mask", "/Alternates", "/OPI")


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
    """Image XObjects of a page in painting order, or None if unsupported."""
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


def _value_text(value) -> str:
    if isinstance(value, pikepdf.Object):
        return value.unparse().decode("latin1")
    return str(value)


def _is_valid_smask(obj: pikepdf.Object) -> bool:
    if not isinstance(obj, pikepdf.Object) or not obj.is_indirect:
        return False
    if obj.get("/Subtype") != pikepdf.Name.Image:
        return False
    if any(key in obj for key in _UNSAFE_IMAGE_KEYS) or "/SMask" in obj:
        return False
    return True


def _has_unsafe_indirects(obj: pikepdf.Object, *, allow_smask: bool = False) -> bool:
    for key, value in obj.items():
        if key == "/Length":
            continue
        if allow_smask and key == "/SMask":
            continue
        if isinstance(value, pikepdf.Object) and value.is_indirect:
            return True
    return False


def _copy_image_dict(old: pikepdf.Object, new: pikepdf.Object, *, preserve_smask: bool = False) -> dict[str, str]:
    skip = {"/Length"}
    if preserve_smask:
        skip.add("/SMask")
    for key in list(old.keys()):
        if key not in skip and key not in new.keys():
            del old[key]
    for key, value in new.items():
        if key in skip:
            continue
        old[key] = (
            pikepdf.Object.parse(value.unparse())
            if isinstance(value, pikepdf.Object)
            else value
        )
    return {
        str(key): _value_text(value)
        for key, value in old.items()
        if key != "/Length"
    }


def _preflight_parallel(src: Path) -> int:
    """Return page_count if src is safe for parallel image rewriting, else 0."""
    try:
        with pikepdf.open(src) as pdf:
            if pdf.is_encrypted:
                return 0
            page_count = len(pdf.pages)
            if page_count < PARALLEL_MIN_PAGES:
                return 0
            used: set[int] = set()
            for page in pdf.pages:
                imgs = _page_images(page)
                if imgs is None:
                    return 0
                for img in imgs:
                    if any(key in img for key in _UNSAFE_IMAGE_KEYS):
                        return 0
                    xref = img.objgen[0]
                    if xref in used:
                        return 0
                    used.add(xref)
                    if "/SMask" in img:
                        sm = img["/SMask"]
                        if not _is_valid_smask(sm):
                            return 0
                        sm_xref = sm.objgen[0]
                        if sm_xref in used:
                            return 0
                        used.add(sm_xref)
            return page_count
    except Exception:  # noqa: BLE001
        return 0


def _transplant(original: Path, chunks: list[str], dest: Path) -> bool:
    # (page_index, name_path, is_smask, raw_bytes, keys)
    staged: list[tuple[int, tuple[str, ...], bool, bytes, dict[str, str]]] = []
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
                        has_old_sm = "/SMask" in old
                        has_new_sm = "/SMask" in new
                        if has_old_sm != has_new_sm:
                            return False
                        if _has_unsafe_indirects(new, allow_smask=has_new_sm):
                            return False
                        xref = old.objgen[0]
                        if xref in used:
                            return False
                        used.add(xref)

                        if has_old_sm:
                            old_sm = old["/SMask"]
                            new_sm = new["/SMask"]
                            if not (_is_valid_smask(old_sm) and _is_valid_smask(new_sm)):
                                return False
                            if _has_unsafe_indirects(new_sm, allow_smask=False):
                                return False
                            sm_xref = old_sm.objgen[0]
                            if sm_xref in used:
                                return False
                            used.add(sm_xref)
                            sm_keys = _copy_image_dict(old_sm, new_sm, preserve_smask=False)
                            staged.append(
                                (index - 1, name_paths[position], True, new_sm.read_raw_bytes(), sm_keys)
                            )

                        keys = _copy_image_dict(old, new, preserve_smask=has_old_sm)
                        staged.append(
                            (index - 1, name_paths[position], False, new.read_raw_bytes(), keys)
                        )
        if index != len(orig.pages):
            return False
        fd, tmp_name = tempfile.mkstemp(prefix=".pdftoc-img-", suffix=".pdf", dir=str(dest.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        orig.save(tmp)

    resolved: list[tuple[int, bytes, dict[str, str]]] = []
    with pikepdf.open(tmp) as saved:
        for page_index, name_path, is_smask, raw, keys in staged:
            target = _resolve_name_path(saved.pages[page_index], name_path)
            if target is None:
                tmp.unlink(missing_ok=True)
                return False
            if is_smask:
                if "/SMask" not in target:
                    tmp.unlink(missing_ok=True)
                    return False
                target = target["/SMask"]
            if target.objgen[0] <= 0:
                tmp.unlink(missing_ok=True)
                return False
            resolved.append((target.objgen[0], raw, keys))
    if len({xref for xref, _, _ in resolved}) != len(resolved):
        tmp.unlink(missing_ok=True)
        return False

    doc = pymupdf.open(tmp)
    try:
        for xref, raw, keys in resolved:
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
    """Rewrite images into dest using worker processes.

    Returns True on success. Returns False when the parallel path is not
    applicable; dest is then unspecified and the caller must run the
    serial path.
    """
    if workers <= 1 or "fork" not in multiprocessing.get_all_start_methods():
        return False
    page_count = _preflight_parallel(src)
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
