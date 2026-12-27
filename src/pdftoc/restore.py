"""Restore bookmarks, PageMode, and internal links after rewriting a PDF."""

from __future__ import annotations

import pymupdf

from pdftoc.models import TocEntry
from pdftoc.outline import apply_outline
from pdftoc.pdfio import count_links, get_pagemode, snapshot_links, snapshot_outline


def _link_signature(link: dict) -> tuple:
    rect = link.get("from")
    key = None
    if rect is not None:
        key = (round(float(rect.x0), 1), round(float(rect.y0), 1), round(float(rect.x1), 1), round(float(rect.y1), 1))
    return (link.get("kind"), link.get("page"), key, str(link.get("uri") or ""), str(link.get("to") or ""))


def restore_links(doc: pymupdf.Document, links_by_page: list[list[dict]]) -> int:
    restored = 0
    for index, links in enumerate(links_by_page):
        if index >= doc.page_count:
            break
        page = doc[index]
        existing = {_link_signature(item) for item in page.get_links()}
        for link in links:
            signature = _link_signature(link)
            if signature in existing:
                continue
            kind = link.get("kind")
            payload = {"kind": kind, "from": link.get("from")}
            if kind == pymupdf.LINK_GOTO:
                payload["page"] = link.get("page")
                if link.get("to") is not None:
                    payload["to"] = link.get("to")
                payload["zoom"] = link.get("zoom") or 0
            elif kind == pymupdf.LINK_URI:
                payload["uri"] = link.get("uri")
            elif kind == pymupdf.LINK_NAMED:
                payload["name"] = link.get("name")
            else:
                continue
            try:
                page.insert_link(payload)
                restored += 1
            except Exception:
                continue
    return restored


def restore_navigation(
    doc: pymupdf.Document,
    *,
    outline: list[TocEntry],
    pagemode: str | None,
    links_by_page: list[list[dict]],
) -> None:
    current = snapshot_outline(doc)
    if outline and len(current) < len(outline):
        apply_outline(doc, outline)
    elif outline and not current:
        apply_outline(doc, outline)
    wanted_mode = pagemode or ("UseOutlines" if outline else None)
    if wanted_mode and get_pagemode(doc) != wanted_mode:
        doc.set_pagemode(wanted_mode)
    if count_links(doc) < sum(len(items) for items in links_by_page):
        restore_links(doc, links_by_page)


def capture_navigation(doc: pymupdf.Document) -> dict:
    return {
        "outline": snapshot_outline(doc),
        "pagemode": get_pagemode(doc),
        "links": snapshot_links(doc),
    }
