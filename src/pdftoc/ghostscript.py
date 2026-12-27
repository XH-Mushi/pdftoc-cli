"""Optional Ghostscript integration with availability checks."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

GS_PRESET = {
    "balanced": "/printer",
    "ebook": "/ebook",
    "screen": "/screen",
    "lossless": "/prepress",
}


def find_ghostscript() -> str | None:
    for name in ("gs", "gswin64c", "gswin32c"):
        path = shutil.which(name)
        if path:
            return path
    return None


def ghostscript_available() -> bool:
    return find_ghostscript() is not None


def run_ghostscript(
    src: Path,
    dest: Path,
    *,
    preset: str = "ebook",
    timeout: int = 300,
) -> None:
    binary = find_ghostscript()
    if not binary:
        raise FileNotFoundError("Ghostscript executable not found")
    setting = GS_PRESET.get(preset, "/ebook")
    cmd = [
        binary,
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.6",
        f"-dPDFSETTINGS={setting}",
        "-dDetectDuplicateImages=true",
        "-dCompressFonts=true",
        "-dSubsetFonts=true",
        "-dNOPAUSE",
        "-dBATCH",
        "-dQUIET",
        "-dSAFER",
        f"-sOutputFile={dest}",
        str(src),
    ]
    completed = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        timeout=timeout,
        text=True,
    )
    if completed.returncode != 0 or not dest.is_file() or dest.stat().st_size <= 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"Ghostscript failed ({completed.returncode}): {detail}")
