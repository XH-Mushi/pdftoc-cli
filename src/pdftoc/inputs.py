"""Expand CLI inputs: files, directories, and glob patterns."""

from __future__ import annotations

import glob
from pathlib import Path

from pdftoc.errors import IoError, UsageError


def expand_pdf_inputs(patterns: list[str]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for raw in patterns:
        matches: list[Path]
        if any(ch in raw for ch in "*?[]"):
            matches = [Path(item) for item in glob.glob(raw, recursive=True)]
        else:
            path = Path(raw)
            if path.is_dir():
                matches = sorted(path.rglob("*.pdf"))
            else:
                matches = [path]
        if not matches:
            raise IoError(f"no PDF matched: {raw}")
        for item in matches:
            resolved = item.resolve()
            if resolved in seen:
                continue
            if item.is_dir():
                continue
            if item.suffix.lower() != ".pdf":
                continue
            if not item.is_file():
                raise IoError(f"PDF not found: {item}")
            seen.add(resolved)
            found.append(item)
    if not found:
        raise UsageError("no PDF inputs")
    return found


def companion_toc_path(pdf_path: Path, toc_dir: Path | None = None) -> Path | None:
    candidates = []
    base_dir = toc_dir if toc_dir is not None else pdf_path.parent
    stem = pdf_path.stem
    for name in (f"{stem}.toc.txt", f"{stem}.txt", f"{stem}.toc"):
        candidates.append(base_dir / name)
    for item in candidates:
        if item.is_file():
            return item
    return None
