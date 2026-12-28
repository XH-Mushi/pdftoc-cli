"""Command-line interface for pdftoc."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pdftoc.batch import run_jobs
from pdftoc.errors import PdftocError, UsageError
from pdftoc.exit_codes import ERROR, OK, PARTIAL, USAGE
from pdftoc.inputs import companion_toc_path, expand_pdf_inputs
from pdftoc.pdfio import default_output_path, open_pdf
from pdftoc.toc_text import parse_toc_file, resolve_document_pages
from pdftoc.validate import format_issues, validate_document
from pdftoc.workers import (
    apply_worker,
    compress_worker,
    export_worker,
    extract_worker,
    process_worker,
)


def _add_common_io(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("inputs", nargs="+", help="PDF files, directories, or glob patterns")
    parser.add_argument("-o", "--output", help="output path for a single input")
    parser.add_argument("--out-dir", help="directory for batch outputs")
    parser.add_argument("--jobs", type=int, default=1, help="parallel workers (0 = CPU count)")
    parser.add_argument("--dry-run", action="store_true", help="plan actions without writing files")
    parser.add_argument("--password", help="password for encrypted PDFs")
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress non-error output")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdftoc",
        description="Author PDF bookmarks/TOC and compress digital PDFs.",
    )
    parser.add_argument("--version", action="version", version="pdftoc 0.1.0")
    sub = parser.add_subparsers(dest="command", required=True)

    export = sub.add_parser("export", help="export existing bookmarks to TOC text")
    _add_common_io(export)
    export.add_argument("--with-y", action="store_true", help="include @y coordinates")

    extract = sub.add_parser("extract", help="auto-extract a candidate TOC")
    _add_common_io(extract)
    extract.add_argument(
        "--method",
        choices=("auto", "headings", "printed", "bookmarks"),
        default="auto",
        help="extraction strategy",
    )
    extract.add_argument(
        "--include-subheadings",
        action="store_true",
        help="also add unnumbered standalone italic/bold subheadings found in the body text",
    )

    validate = sub.add_parser("validate", help="validate a TOC text file against a PDF")
    validate.add_argument("pdf", help="input PDF")
    validate.add_argument("toc", help="TOC text file")
    validate.add_argument("--password", help="password for encrypted PDFs")
    validate.add_argument("--strict", action="store_true", help="treat warnings as errors")

    apply_cmd = sub.add_parser("apply", help="write TOC text into PDF bookmarks")
    _add_common_io(apply_cmd)
    apply_cmd.add_argument("--toc", help="TOC text file (single input) or directory of sidecars")
    apply_cmd.add_argument("--toc-dir", help="directory containing companion TOC files")
    apply_cmd.add_argument("--link-toc", action="store_true", help="overlay clickable links on printed TOC pages")
    apply_cmd.add_argument("--toc-pages", help="printed TOC pages, e.g. 2 or 2-3")
    apply_cmd.add_argument("--strict", action="store_true", help="treat warnings as errors")
    apply_cmd.add_argument("--in-place", action="store_true", help="overwrite input PDF")

    compress = sub.add_parser("compress", help="compress PDF files")
    _add_common_io(compress)
    compress.add_argument(
        "--preset",
        choices=("lossless", "balanced", "ebook", "screen"),
        default="lossless",
        help="compression preset (default: lossless)",
    )
    compress.add_argument("--target-mb", type=float, help="try to reach this output size in MB")
    compress.add_argument("--gs", choices=("auto", "on", "off"), default="auto", help="Ghostscript usage")
    compress.add_argument("--in-place", action="store_true", help="overwrite input PDF")

    process = sub.add_parser("process", help="apply TOC and compress in one command")
    _add_common_io(process)
    process.add_argument("--toc", help="TOC text file or directory")
    process.add_argument("--toc-dir", help="directory containing companion TOC files")
    process.add_argument("--method", choices=("auto", "headings", "printed", "bookmarks"), default="auto")
    process.add_argument("--reextract", action="store_true", help="rebuild TOC even if bookmarks exist")
    process.add_argument("--link-toc", action="store_true")
    process.add_argument("--toc-pages", help="printed TOC pages, e.g. 2 or 2-3")
    process.add_argument("--strict", action="store_true")
    process.add_argument("--no-toc", action="store_true", help="skip TOC writing")
    process.add_argument("--no-compress", action="store_true", help="skip compression")
    process.add_argument(
        "--preset",
        choices=("lossless", "balanced", "ebook", "screen"),
        default="lossless",
    )
    process.add_argument("--target-mb", type=float)
    process.add_argument("--gs", choices=("auto", "on", "off"), default="auto")
    process.add_argument("--in-place", action="store_true")

    batch = sub.add_parser("batch", help="alias for running a subcommand over many PDFs")
    batch.add_argument("batch_command", choices=("export", "extract", "apply", "compress", "process"))
    batch.add_argument("batch_args", nargs=argparse.REMAINDER)

    return parser


def _output_for(
    src: Path,
    *,
    output: str | None,
    out_dir: str | None,
    suffix: str,
    in_place: bool,
    count: int,
    ext: str | None = None,
) -> Path:
    if in_place:
        return src
    if output:
        if count != 1:
            raise UsageError("-o/--output requires exactly one input PDF")
        return Path(output)
    directory = Path(out_dir) if out_dir else None
    if ext:
        name = f"{src.stem}{suffix}{ext}"
        return (directory / name) if directory else src.with_name(name)
    return default_output_path(src, suffix, directory)


def _print_results(results: list[dict], quiet: bool) -> int:
    failures = 0
    first_code = OK
    for item in results:
        if item.get("ok"):
            if not quiet:
                print(item.get("message", ""))
            continue
        failures += 1
        print(item.get("message") or item.get("error"), file=sys.stderr)
        if first_code == OK:
            first_code = int(item.get("exit_code") or ERROR)
    if failures == 0:
        return OK
    if failures < len(results):
        return PARTIAL
    return first_code


def _resolve_toc_for(src: Path, toc_arg: str | None, toc_dir: str | None) -> Path:
    if toc_arg:
        toc_path = Path(toc_arg)
        if toc_path.is_dir():
            found = companion_toc_path(src, toc_path)
            if found is None:
                raise UsageError(f"no companion TOC for {src.name} in {toc_path}")
            return found
        if toc_path.is_file():
            return toc_path
        raise UsageError(f"TOC not found: {toc_arg}")
    found = companion_toc_path(src, Path(toc_dir) if toc_dir else None)
    if found is None:
        raise UsageError(f"no TOC specified and no sidecar found for {src}")
    return found


def cmd_export(args: argparse.Namespace) -> int:
    pdfs = expand_pdf_inputs(args.inputs)
    payloads = []
    for src in pdfs:
        dest = _output_for(
            src,
            output=args.output,
            out_dir=args.out_dir,
            suffix=".toc",
            in_place=False,
            count=len(pdfs),
            ext=".txt",
        )
        payloads.append(
            {
                "input": str(src),
                "output": str(dest),
                "with_y": args.with_y,
                "password": args.password,
                "dry_run": args.dry_run,
            }
        )
    return _print_results(run_jobs(export_worker, payloads, args.jobs), args.quiet)


def cmd_extract(args: argparse.Namespace) -> int:
    pdfs = expand_pdf_inputs(args.inputs)
    payloads = []
    for src in pdfs:
        dest = _output_for(
            src,
            output=args.output,
            out_dir=args.out_dir,
            suffix=".toc",
            in_place=False,
            count=len(pdfs),
            ext=".txt",
        )
        payloads.append(
            {
                "input": str(src),
                "output": str(dest),
                "method": args.method,
                "include_subheadings": args.include_subheadings,
                "password": args.password,
                "dry_run": args.dry_run,
            }
        )
    return _print_results(run_jobs(extract_worker, payloads, args.jobs), args.quiet)


def cmd_validate(args: argparse.Namespace) -> int:
    document = parse_toc_file(args.toc)
    resolved = resolve_document_pages(document)
    doc = open_pdf(args.pdf, password=args.password)
    try:
        issues = validate_document(resolved, doc, strict=args.strict)
    finally:
        doc.close()
    print(format_issues(issues))
    if any(item.level == "error" for item in issues):
        return USAGE
    return OK


def cmd_apply(args: argparse.Namespace) -> int:
    pdfs = expand_pdf_inputs(args.inputs)
    payloads = []
    for src in pdfs:
        toc_path = _resolve_toc_for(src, args.toc, args.toc_dir)
        dest = _output_for(
            src,
            output=args.output,
            out_dir=args.out_dir,
            suffix=".bookmarked",
            in_place=args.in_place,
            count=len(pdfs),
        )
        payloads.append(
            {
                "input": str(src),
                "toc": str(toc_path),
                "output": str(dest),
                "link_toc": args.link_toc,
                "toc_pages": args.toc_pages,
                "password": args.password,
                "strict": args.strict,
                "dry_run": args.dry_run,
            }
        )
    return _print_results(run_jobs(apply_worker, payloads, args.jobs), args.quiet)


def cmd_compress(args: argparse.Namespace) -> int:
    pdfs = expand_pdf_inputs(args.inputs)
    payloads = []
    for src in pdfs:
        dest = _output_for(
            src,
            output=args.output,
            out_dir=args.out_dir,
            suffix=".compressed",
            in_place=args.in_place,
            count=len(pdfs),
        )
        payloads.append(
            {
                "input": str(src),
                "output": str(dest),
                "preset": args.preset,
                "target_mb": args.target_mb,
                "gs_mode": args.gs,
                "password": args.password,
                "dry_run": args.dry_run,
            }
        )
    return _print_results(run_jobs(compress_worker, payloads, args.jobs), args.quiet)


def cmd_process(args: argparse.Namespace) -> int:
    pdfs = expand_pdf_inputs(args.inputs)
    payloads = []
    for src in pdfs:
        toc_path = None
        if not args.no_toc:
            try:
                toc_path = str(_resolve_toc_for(src, args.toc, args.toc_dir))
            except UsageError:
                toc_path = None
        dest = _output_for(
            src,
            output=args.output,
            out_dir=args.out_dir,
            suffix=".processed",
            in_place=args.in_place,
            count=len(pdfs),
        )
        payloads.append(
            {
                "input": str(src),
                "output": str(dest),
                "toc": toc_path,
                "apply_toc": not args.no_toc,
                "compress": not args.no_compress,
                "method": args.method,
                "reextract": args.reextract,
                "link_toc": args.link_toc,
                "toc_pages": args.toc_pages,
                "strict": args.strict,
                "preset": args.preset,
                "target_mb": args.target_mb,
                "gs_mode": args.gs,
                "password": args.password,
                "dry_run": args.dry_run,
            }
        )
    return _print_results(run_jobs(process_worker, payloads, args.jobs), args.quiet)


def cmd_batch(args: argparse.Namespace) -> int:
    forwarded = [args.batch_command, *args.batch_args]
    parser = build_parser()
    nested = parser.parse_args(forwarded)
    return dispatch(nested)


def dispatch(args: argparse.Namespace) -> int:
    command = args.command
    if command == "export":
        return cmd_export(args)
    if command == "extract":
        return cmd_extract(args)
    if command == "validate":
        return cmd_validate(args)
    if command == "apply":
        return cmd_apply(args)
    if command == "compress":
        return cmd_compress(args)
    if command == "process":
        return cmd_process(args)
    if command == "batch":
        return cmd_batch(args)
    raise UsageError(f"unknown command: {command}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return dispatch(args)
    except PdftocError as exc:
        print(str(exc), file=sys.stderr)
        return int(exc.exit_code)
    except BrokenPipeError:
        return OK
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return ERROR


if __name__ == "__main__":
    raise SystemExit(main())
