"""Lossless and lossy PDF compression with navigation preservation."""

from __future__ import annotations

import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import pikepdf
import pymupdf

from pdftoc.dedup import deduplicate_resources
from pdftoc.errors import PdftocError, UsageError
from pdftoc.ghostscript import ghostscript_available, run_ghostscript
from pdftoc.parallel_images import parallel_worker_count, rewrite_images_parallel
from pdftoc.pdfio import (
    atomic_replace,
    collect_metrics,
    ensure_pagemode_use_outlines,
    extract_page_texts,
    make_temp_pdf,
    open_pdf,
    text_layers_preserved,
)
from pdftoc.restore import capture_navigation, restore_navigation

PRESETS = {
    "lossless": None,
    "balanced": {"dpi_threshold": 160, "dpi_target": 140, "quality": 75},
    "ebook": {"dpi_threshold": 130, "dpi_target": 110, "quality": 60},
    "screen": {"dpi_threshold": 100, "dpi_target": 84, "quality": 45},
}

TARGET_STEPS = [
    ("balanced", {"dpi_threshold": 160, "dpi_target": 140, "quality": 75}),
    ("ebook", {"dpi_threshold": 130, "dpi_target": 110, "quality": 60}),
    ("screen", {"dpi_threshold": 100, "dpi_target": 84, "quality": 45}),
    ("screen", {"dpi_threshold": 84, "dpi_target": 72, "quality": 35}),
    ("screen", {"dpi_threshold": 72, "dpi_target": 60, "quality": 28}),
]


@dataclass
class CompressResult:
    input_path: str
    output_path: str
    preset: str
    before_bytes: int
    after_bytes: int
    pages: int
    bookmarks_before: int
    bookmarks_after: int
    links_before: int
    links_after: int
    elapsed_sec: float
    used_ghostscript: bool
    text_preserved: bool
    dry_run: bool = False

    @property
    def reduction_pct(self) -> float:
        if self.before_bytes <= 0:
            return 0.0
        return (1.0 - (self.after_bytes / self.before_bytes)) * 100.0


def format_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{num} B"


def format_compress_result(result: CompressResult) -> str:
    lines = [
        f"file: {result.input_path} -> {result.output_path}",
        (
            f"size: {format_bytes(result.before_bytes)} -> {format_bytes(result.after_bytes)}"
            f"  ({result.reduction_pct:+.1f}% reduction)"
        ),
        f"pages: {result.pages}",
        f"bookmarks: {result.bookmarks_before} -> {result.bookmarks_after}",
        f"links: {result.links_before} -> {result.links_after}",
        f"text layer: {'preserved' if result.text_preserved else 'CHANGED'}",
        f"preset: {result.preset}",
        f"ghostscript: {'yes' if result.used_ghostscript else 'no'}",
        f"elapsed: {result.elapsed_sec:.2f}s",
    ]
    if result.dry_run:
        lines.append("dry-run: no output written")
    return "\n".join(lines)


def _mupdf_lossless_save(doc: pymupdf.Document, dest: Path) -> None:
    try:
        doc.subset_fonts()
    except Exception:
        pass
    try:
        doc.scrub(
            attached_files=False,
            clean_pages=True,
            embedded_files=False,
            hidden_text=False,
            javascript=True,
            metadata=False,
            redactions=False,
            remove_links=False,
            reset_fields=False,
            reset_responses=False,
            thumbnails=True,
            xml_metadata=True,
        )
    except Exception:
        pass
    doc.save(
        dest,
        garbage=4,
        clean=True,
        deflate=True,
        deflate_images=True,
        deflate_fonts=True,
        use_objstms=1,
        compression_effort=100,
    )


def _pikepdf_polish(src: Path, dest: Path) -> None:
    with pikepdf.open(src) as pdf:
        try:
            deduplicate_resources(pdf)
        except Exception:
            pass
        try:
            pdf.remove_unreferenced_resources()
        except Exception:
            pass
        pdf.save(
            dest,
            compress_streams=True,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            recompress_flate=True,
        )


def _rewrite_kwargs(options: dict) -> dict:
    return {
        "dpi_threshold": options["dpi_threshold"],
        "dpi_target": options["dpi_target"],
        "quality": options["quality"],
        "lossy": True,
        "lossless": True,
    }


def _rewrite_images(doc: pymupdf.Document, options: dict) -> None:
    if not any(page.get_images() for page in doc):
        return
    doc.rewrite_images(**_rewrite_kwargs(options))


def _finalize_with_restore(
    candidate: Path,
    dest: Path,
    navigation: dict,
    original_texts: list[str],
) -> bool:
    doc = open_pdf(candidate)
    try:
        restore_navigation(
            doc,
            outline=navigation["outline"],
            pagemode=navigation["pagemode"],
            links_by_page=navigation["links"],
        )
        after_texts = extract_page_texts(doc)
        preserved = text_layers_preserved(original_texts, after_texts)
        tmp = make_temp_pdf(dest)
        try:
            doc.save(tmp, garbage=3, deflate=True, deflate_fonts=True, use_objstms=1)
            atomic_replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        return preserved
    finally:
        doc.close()


def _compress_once(
    src: Path,
    dest: Path,
    *,
    preset: str,
    image_options: dict | None,
    use_gs: bool,
    password: str | None,
    navigation: dict,
    original_texts: list[str],
) -> tuple[bool, bool]:
    used_gs = False
    work_pdf = make_temp_pdf(dest)
    polished = make_temp_pdf(dest)
    gs_out = make_temp_pdf(dest)
    rewritten: Path | None = None
    try:
        open_path = src
        if image_options is not None and not password:
            probe = open_pdf(src)
            try:
                workers = parallel_worker_count(probe.page_count)
                has_images = workers > 1 and any(page.get_images() for page in probe)
            finally:
                probe.close()
            if has_images:
                candidate = make_temp_pdf(dest)
                if rewrite_images_parallel(src, candidate, _rewrite_kwargs(image_options), workers=workers):
                    rewritten = candidate
                    open_path = candidate
                else:
                    candidate.unlink(missing_ok=True)
        doc = open_pdf(open_path, password=password)
        try:
            if image_options is not None and rewritten is None:
                _rewrite_images(doc, image_options)
            restore_navigation(
                doc,
                outline=navigation["outline"],
                pagemode=navigation["pagemode"],
                links_by_page=navigation["links"],
            )
            _mupdf_lossless_save(doc, work_pdf)
        finally:
            doc.close()

        _pikepdf_polish(work_pdf, polished)
        chosen = polished

        if use_gs and preset != "lossless" and ghostscript_available():
            try:
                run_ghostscript(polished, gs_out, preset=preset)
                if gs_out.stat().st_size < chosen.stat().st_size:
                    probe = open_pdf(gs_out)
                    try:
                        gs_texts = extract_page_texts(probe)
                    finally:
                        probe.close()
                    if text_layers_preserved(original_texts, gs_texts):
                        chosen = gs_out
                        used_gs = True
            except Exception:
                used_gs = False

        preserved = _finalize_with_restore(chosen, dest, navigation, original_texts)
        return used_gs, preserved
    finally:
        for path in (work_pdf, polished, gs_out, rewritten):
            if path is not None:
                path.unlink(missing_ok=True)


def _filter_contains(obj: pikepdf.Object, name: str) -> bool:
    flt = obj.get("/Filter")
    if flt is None:
        return False
    if isinstance(flt, pikepdf.Array):
        return any(str(item) == name for item in flt)
    return str(flt) == name


def _is_jbig2_or_mrc_dominant(src: Path, password: str | None = None) -> bool:
    """Detect JBIG2 or JPX+SMask (MRC) scanned PDFs where Ghostscript bloats size."""
    try:
        open_kwargs = {"password": password} if password else {}
        with pikepdf.open(src, **open_kwargs) as pdf:
            n = len(pdf.pages)
            if n == 0:
                return False
            step = max(1, n // 40)
            total_bytes = 0
            compact_bytes = 0
            seen: set[int] = set()
            for idx in range(0, n, step):
                resources = pdf.pages[idx].Resources
                xobjs = resources.get("/XObject") if resources is not None else None
                if not xobjs:
                    continue
                for val in xobjs.values():
                    if not isinstance(val, pikepdf.Object) or val.get("/Subtype") != pikepdf.Name.Image:
                        continue
                    xref = val.objgen[0]
                    if xref in seen:
                        continue
                    seen.add(xref)
                    try:
                        raw_len = len(val.read_raw_bytes())
                    except Exception:  # noqa: BLE001
                        continue
                    is_jbig2 = _filter_contains(val, "/JBIG2Decode")
                    is_jpx = _filter_contains(val, "/JPXDecode")
                    sm = val.get("/SMask")
                    sm_len = 0
                    sm_is_jbig2 = False
                    if isinstance(sm, pikepdf.Object) and sm.get("/Subtype") == pikepdf.Name.Image:
                        try:
                            sm_len = len(sm.read_raw_bytes())
                        except Exception:  # noqa: BLE001
                            sm_len = 0
                        sm_is_jbig2 = _filter_contains(sm, "/JBIG2Decode")
                    total_bytes += raw_len + sm_len
                    if is_jbig2 or (is_jpx and (sm_is_jbig2 or sm_len > 0)):
                        compact_bytes += raw_len + sm_len
            return total_bytes > 0 and (compact_bytes / total_bytes) >= 0.70
    except Exception:  # noqa: BLE001
        return False


def compress_pdf(
    input_path: str | Path,
    output_path: str | Path,
    *,
    preset: str = "lossless",
    target_mb: float | None = None,
    gs_mode: str = "auto",
    password: str | None = None,
    dry_run: bool = False,
) -> CompressResult:
    if preset not in PRESETS:
        raise UsageError(f"unknown preset: {preset}")
    if gs_mode not in {"auto", "on", "off"}:
        raise UsageError("--gs must be auto, on, or off")
    if gs_mode == "on" and not ghostscript_available():
        raise PdftocError("Ghostscript requested but not found on PATH")

    src = Path(input_path)
    dest = Path(output_path)
    started = time.perf_counter()
    before = collect_metrics(src, password=password)
    doc = open_pdf(src, password=password)
    try:
        navigation = capture_navigation(doc)
        original_texts = extract_page_texts(doc)
    finally:
        doc.close()

    use_gs = gs_mode == "on" or (
        gs_mode == "auto"
        and preset != "lossless"
        and not _is_jbig2_or_mrc_dominant(src, password)
    )

    if dry_run:
        return CompressResult(
            input_path=str(src),
            output_path=str(dest),
            preset=preset if target_mb is None else f"target-{target_mb}mb",
            before_bytes=before.size_bytes,
            after_bytes=before.size_bytes,
            pages=before.pages,
            bookmarks_before=before.bookmarks,
            bookmarks_after=before.bookmarks,
            links_before=before.links,
            links_after=before.links,
            elapsed_sec=time.perf_counter() - started,
            used_ghostscript=False,
            text_preserved=True,
            dry_run=True,
        )

    dest.parent.mkdir(parents=True, exist_ok=True)
    used_gs_any = False
    preserved = True
    chosen_preset = preset

    if target_mb is None:
        used_gs_any, preserved = _compress_once(
            src,
            dest,
            preset=preset,
            image_options=PRESETS[preset],
            use_gs=use_gs,
            password=password,
            navigation=navigation,
            original_texts=original_texts,
        )
    else:
        target_bytes = int(target_mb * 1024 * 1024)
        # always produce a lossless candidate first
        tmp_best = make_temp_pdf(dest)
        try:
            used, preserved = _compress_once(
                src,
                tmp_best,
                preset="lossless",
                image_options=None,
                use_gs=False,
                password=password,
                navigation=navigation,
                original_texts=original_texts,
            )
            best_path = tmp_best
            best_size = tmp_best.stat().st_size
            chosen_preset = "lossless"
            if best_size > target_bytes:
                for step_name, options in TARGET_STEPS:
                    trial = make_temp_pdf(dest)
                    try:
                        used_gs, preserved_step = _compress_once(
                            src,
                            trial,
                            preset=step_name,
                            image_options=options,
                            use_gs=use_gs,
                            password=password,
                            navigation=navigation,
                            original_texts=original_texts,
                        )
                        size = trial.stat().st_size
                        if size < best_size:
                            best_path.unlink(missing_ok=True)
                            best_path = trial
                            best_size = size
                            chosen_preset = step_name
                            used_gs_any = used_gs
                            preserved = preserved_step
                            trial = None  # ownership transferred
                        if best_size <= target_bytes:
                            break
                    finally:
                        if trial is not None:
                            trial.unlink(missing_ok=True)
            atomic_replace(best_path, dest)
        finally:
            tmp_best.unlink(missing_ok=True)

    after = collect_metrics(dest, password=password)
    if after.size_bytes >= before.size_bytes and dest.resolve() != src.resolve():
        shutil.copy2(src, dest)
        after = collect_metrics(dest, password=password)
        chosen_preset = f"{chosen_preset}/kept-original"
        preserved = True
    if after.bookmarks < before.bookmarks or after.links < before.links:
        # last-chance restore
        rewritten = open_pdf(dest)
        try:
            restore_navigation(
                rewritten,
                outline=navigation["outline"],
                pagemode=navigation["pagemode"],
                links_by_page=navigation["links"],
            )
            tmp = make_temp_pdf(dest)
            rewritten.save(tmp, garbage=3, deflate=True, use_objstms=1)
            atomic_replace(tmp, dest)
        finally:
            rewritten.close()
        after = collect_metrics(dest)

    if not preserved:
        raise PdftocError("compression altered the selectable text layer; output discarded")

    if after.bookmarks < before.bookmarks:
        raise PdftocError("compression lost bookmarks")
    if after.links < before.links:
        raise PdftocError("compression lost internal links")

    if after.bookmarks > 0 and ensure_pagemode_use_outlines(dest, password=password):
        after = collect_metrics(dest, password=password)

    return CompressResult(
        input_path=str(src),
        output_path=str(dest),
        preset=chosen_preset if target_mb is None else f"target-{target_mb}mb/{chosen_preset}",
        before_bytes=before.size_bytes,
        after_bytes=after.size_bytes,
        pages=after.pages,
        bookmarks_before=before.bookmarks,
        bookmarks_after=after.bookmarks,
        links_before=before.links,
        links_after=after.links,
        elapsed_sec=time.perf_counter() - started,
        used_ghostscript=used_gs_any,
        text_preserved=preserved,
    )
