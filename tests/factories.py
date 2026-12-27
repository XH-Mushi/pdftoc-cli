"""Programmatic digital PDF fixtures for tests."""

from __future__ import annotations

import io
from pathlib import Path

import pikepdf
import pymupdf
from PIL import Image


def _png_bytes(width: int = 640, height: int = 480, color: tuple[int, int, int] = (30, 90, 180)) -> bytes:
    image = Image.new("RGB", (width, height), color)
    # add noise so lossless PNG stays reasonably large
    pixels = image.load()
    for y in range(0, height, 3):
        for x in range(0, width, 3):
            pixels[x, y] = ((x * 13) % 256, (y * 7) % 256, (x + y) % 256)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def build_sample_pdf(path: Path, *, with_bookmarks: bool = False, compress_save: bool = False) -> Path:
    doc = pymupdf.open()
    png = _png_bytes()

    # page 1: title
    doc.new_page(width=595, height=842)
    # page 2: printed TOC
    doc.new_page(width=595, height=842)
    # pages 3-7: body
    for _ in range(5):
        doc.new_page(width=595, height=842)

    title = doc[0]
    title.insert_text((72, 120), "Digital Systems Handbook", fontsize=22, fontname="hebo")
    title.insert_text((72, 160), "A text-first sample document", fontsize=12, fontname="helv")

    toc = doc[1]
    toc.insert_text((72, 72), "Contents", fontsize=18, fontname="hebo")
    toc_lines = [
        (110, "Chapter 1 Introduction ........................ 1"),
        (132, "    1.1 Background ............................ 2"),
        (154, "Chapter 2 Methods ............................. 3"),
        (176, "    2.1 Pipeline .............................. 4"),
        (198, "Appendix A Notes .............................. 5"),
    ]
    for y, text in toc_lines:
        toc.insert_text((72, y), text, fontsize=12, fontname="helv")

    chapters = [
        (2, 80, "Chapter 1 Introduction", 18, "hebo"),
        (3, 80, "1.1 Background", 14, "hebo"),
        (4, 80, "Chapter 2 Methods", 18, "hebo"),
        (5, 80, "2.1 Pipeline", 14, "hebo"),
        (6, 80, "Appendix A Notes", 18, "hebo"),
    ]
    for index, y, heading, size, font in chapters:
        page = doc[index]
        page.insert_text((72, y), heading, fontsize=size, fontname=font)
        page.insert_text(
            (72, 130),
            "Selectable body text for the digital text layer. " * 8,
            fontsize=11,
            fontname="helv",
        )
        page.insert_text((72, 200), "More paragraph content used by extraction tests.", fontsize=11)
        # duplicate image resource across pages
        page.insert_image(pymupdf.Rect(72, 240, 320, 420), stream=png)
        page.insert_text((72, 800), str(index - 1), fontsize=10, fontname="helv")  # printed page

    # extra Chinese heading page already used Appendix; add Chinese line on chapter 1
    doc[2].insert_text((72, 460), "本节包含可检索文本。", fontsize=11, fontname="china-s")

    # internal link from title page to chapter 1
    doc[0].insert_link(
        {
            "kind": pymupdf.LINK_GOTO,
            "from": pymupdf.Rect(72, 150, 280, 170),
            "page": 2,
            "to": pymupdf.Point(72, 80),
            "zoom": 0,
        }
    )

    if with_bookmarks:
        doc.set_toc(
            [
                [1, "Chapter 1 Introduction", 3, 70],
                [2, "1.1 Background", 4, 70],
                [1, "Chapter 2 Methods", 5, 70],
                [2, "2.1 Pipeline", 6, 70],
                [1, "Appendix A Notes", 7, 70],
            ]
        )
        doc.set_pagemode("UseOutlines")

    path.parent.mkdir(parents=True, exist_ok=True)
    if compress_save:
        doc.save(path, garbage=4, deflate=True, use_objstms=1)
    else:
        # leave streams relatively uncompressed so compression tests can shrink
        doc.save(path, deflate=False, garbage=0)
    doc.close()
    _duplicate_image_xobjects(path)
    return path


def build_chinese_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    doc.new_page()
    doc[0].insert_text((72, 80), "目录", fontsize=18, fontname="china-s")
    doc[0].insert_text((72, 120), "第一章 绪论 ........................ 1", fontsize=12, fontname="china-s")
    doc[0].insert_text((72, 144), "    1.1 研究背景 .................... 2", fontsize=12, fontname="china-s")
    doc[1].insert_text((72, 80), "第一章 绪论", fontsize=18, fontname="china-s")
    doc[1].insert_text((72, 130), "这是中文正文，用于验证文本层。", fontsize=12, fontname="china-s")
    doc[1].insert_text((72, 800), "1", fontsize=10, fontname="china-s")
    doc[2].insert_text((72, 80), "1.1 研究背景", fontsize=14, fontname="china-s")
    doc[2].insert_text((72, 130), "背景介绍段落。", fontsize=12, fontname="china-s")
    doc[2].insert_text((72, 800), "2", fontsize=10, fontname="china-s")
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


def _duplicate_image_xobjects(path: Path) -> None:
    """Force duplicated image streams so lossless dedup has work to do."""
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        canonical = None
        clones = []
        for page in pdf.pages:
            resources = page.get("/Resources")
            if resources is None or "/XObject" not in resources:
                continue
            xobjects = resources["/XObject"]
            for name, xobj in list(xobjects.items()):
                if not isinstance(xobj, pikepdf.Stream):
                    continue
                if xobj.get("/Subtype") != "/Image":
                    continue
                if canonical is None:
                    canonical = xobj
                    continue
                clone = pdf.make_stream(canonical.read_raw_bytes())
                for key, value in canonical.items():
                    if key != "/Length":
                        clone[key] = value
                xobjects[name] = clone
                clones.append(clone)
        pdf.save(path)


def write_toc(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path
