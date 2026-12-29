"""Picklable batch workers."""

from __future__ import annotations

import time
from pathlib import Path

from pdftoc.compress import compress_pdf, format_compress_result
from pdftoc.exit_codes import ERROR, OK
from pdftoc.extract import extract_toc
from pdftoc.outline import apply_toc_file
from pdftoc.pdfio import collect_metrics, default_output_path, open_pdf, snapshot_outline
from pdftoc.toc_text import format_toc, parse_toc_file


def _fail(payload: dict, exc: Exception) -> dict:
    code = getattr(exc, "exit_code", ERROR)
    return {
        "ok": False,
        "input": payload.get("input"),
        "error": str(exc),
        "exit_code": code,
        "message": f"ERROR {payload.get('input')}: {exc}",
    }


def export_worker(payload: dict) -> dict:
    try:
        src = Path(payload["input"])
        dest = Path(payload["output"])
        doc = open_pdf(src, password=payload.get("password"))
        try:
            entries = snapshot_outline(doc)
        finally:
            doc.close()
        text = format_toc(
            entries,
            with_y=payload.get("with_y", False),
            header_lines=[f"exported from {src.name}"],
        )
        if not payload.get("dry_run"):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        return {
            "ok": True,
            "input": str(src),
            "output": str(dest),
            "exit_code": OK,
            "message": f"exported {len(entries)} bookmarks -> {dest}",
        }
    except Exception as exc:  # noqa: BLE001
        return _fail(payload, exc)


def extract_worker(payload: dict) -> dict:
    try:
        src = Path(payload["input"])
        dest = Path(payload["output"])
        doc = open_pdf(src, password=payload.get("password"))
        try:
            document = extract_toc(
                doc,
                method=payload.get("method", "auto"),
                include_subheadings=payload.get("include_subheadings", False),
            )
        finally:
            doc.close()
        header = [
            f"extracted from {src.name}",
            f"method={payload.get('method', 'auto')}",
        ]
        use_printed = bool(document.offset_rules) and all(
            entry.printed_page is not None for entry in document.entries
        )
        if document.offset_rules:
            offsets = ", ".join(
                (
                    f"{rule.offset:+d}"
                    if rule.is_global
                    else f"{rule.start}-{rule.end}:{rule.offset:+d}"
                )
                for rule in document.offset_rules
            )
            header.append(f"detected offset {offsets}")
        for w in document.warnings:
            header.append(f"WARNING: {w}")
        text = format_toc(
            document.entries,
            with_y=True,
            header_lines=header,
            offset_rules=document.offset_rules if use_printed else None,
            printed_pages=use_printed,
        )
        if not payload.get("dry_run"):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        return {
            "ok": True,
            "input": str(src),
            "output": str(dest),
            "exit_code": OK,
            "message": (
                f"extracted {len(document.entries)} entries -> {dest}"
                + (f" | warnings: {'; '.join(document.warnings)}" if document.warnings else "")
            ),
        }
    except Exception as exc:  # noqa: BLE001
        return _fail(payload, exc)


def apply_worker(payload: dict) -> dict:
    try:
        src = Path(payload["input"])
        toc_path = Path(payload["toc"])
        dest = Path(payload["output"])
        document = parse_toc_file(toc_path)
        result = apply_toc_file(
            src,
            document,
            dest,
            link_toc=payload.get("link_toc", False),
            toc_pages=payload.get("toc_pages"),
            password=payload.get("password"),
            strict=payload.get("strict", False),
            dry_run=payload.get("dry_run", False),
        )
        warn = ""
        if result["warnings"]:
            warn = " | warnings: " + "; ".join(result["warnings"])
        action = "would write" if payload.get("dry_run") else "wrote"
        return {
            "ok": True,
            "input": str(src),
            "output": str(dest),
            "exit_code": OK,
            "message": (
                f"{action} {result['entries']} bookmarks -> {dest}"
                f" links_added={result['links_added']}{warn}"
            ),
        }
    except Exception as exc:  # noqa: BLE001
        return _fail(payload, exc)


def compress_worker(payload: dict) -> dict:
    try:
        src = Path(payload["input"])
        dest = Path(payload["output"])
        result = compress_pdf(
            src,
            dest,
            preset=payload.get("preset", "lossless"),
            target_mb=payload.get("target_mb"),
            gs_mode=payload.get("gs_mode", "auto"),
            password=payload.get("password"),
            dry_run=payload.get("dry_run", False),
        )
        return {
            "ok": True,
            "input": str(src),
            "output": str(dest),
            "exit_code": OK,
            "message": format_compress_result(result),
        }
    except Exception as exc:  # noqa: BLE001
        return _fail(payload, exc)


def process_worker(payload: dict) -> dict:
    try:
        src = Path(payload["input"])
        dest = Path(payload["output"])
        toc_path = payload.get("toc")
        work_pdf = src
        messages: list[str] = []
        tmp_toc_pdf = None
        started = time.perf_counter()
        original = collect_metrics(src, password=payload.get("password"))
        if payload.get("apply_toc", True):
            if toc_path:
                document = parse_toc_file(toc_path)
            else:
                doc = open_pdf(src, password=payload.get("password"))
                try:
                    existing = snapshot_outline(doc)
                    if existing and not payload.get("reextract", False):
                        document = None
                    else:
                        document = extract_toc(doc, method=payload.get("method", "auto"))
                finally:
                    doc.close()
            if document is not None:
                for w in document.warnings:
                    messages.append(f"WARNING: {w}")
                tmp_toc_pdf = dest.with_name(f".{dest.stem}.tocwork.pdf")
                apply_result = apply_toc_file(
                    src,
                    document,
                    tmp_toc_pdf if not payload.get("dry_run") else dest,
                    link_toc=payload.get("link_toc", False),
                    toc_pages=payload.get("toc_pages"),
                    password=payload.get("password"),
                    strict=payload.get("strict", False),
                    dry_run=payload.get("dry_run", False),
                )
                messages.append(
                    f"toc entries={apply_result['entries']} links_added={apply_result['links_added']}"
                )
                if not payload.get("dry_run"):
                    work_pdf = tmp_toc_pdf
        if payload.get("compress", True):
            compress_out = dest if not payload.get("dry_run") else dest
            result = compress_pdf(
                work_pdf if not payload.get("dry_run") else src,
                compress_out,
                preset=payload.get("preset", "lossless"),
                target_mb=payload.get("target_mb"),
                gs_mode=payload.get("gs_mode", "auto"),
                password=payload.get("password") if work_pdf == src else None,
                dry_run=payload.get("dry_run", False),
            )
            result.input_path = str(src)
            result.before_bytes = original.size_bytes
            result.bookmarks_before = original.bookmarks
            result.links_before = original.links
            result.elapsed_sec = time.perf_counter() - started
            messages.append(format_compress_result(result))
        elif not payload.get("dry_run"):
            Path(work_pdf).replace(dest)
        if tmp_toc_pdf is not None:
            tmp_toc_pdf.unlink(missing_ok=True)
        return {
            "ok": True,
            "input": str(src),
            "output": str(dest),
            "exit_code": OK,
            "message": "\n".join(messages) if messages else f"processed {src}",
        }
    except Exception as exc:  # noqa: BLE001
        tmp = Path(payload["output"]).with_name(f".{Path(payload['output']).stem}.tocwork.pdf")
        tmp.unlink(missing_ok=True)
        return _fail(payload, exc)


def default_sidecar(src: Path, suffix: str, out_dir: Path | None) -> Path:
    return default_output_path(src, suffix, out_dir)
