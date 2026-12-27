"""Deduplicate identical PDF streams such as images and embedded fonts."""

from __future__ import annotations

import hashlib

import pikepdf


def _stream_digest(obj: pikepdf.Object) -> bytes | None:
    if not isinstance(obj, pikepdf.Stream):
        return None
    hasher = hashlib.sha256()
    try:
        hasher.update(obj.read_bytes())
    except Exception:
        try:
            hasher.update(obj.read_raw_bytes())
        except Exception:
            return None
    for key in (
        "/Subtype",
        "/Width",
        "/Height",
        "/ColorSpace",
        "/BitsPerComponent",
        "/Filter",
        "/Length1",
        "/Length2",
        "/Length3",
    ):
        if key in obj:
            hasher.update(key.encode("ascii"))
            hasher.update(str(obj.get(key)).encode("utf-8", "replace"))
    return hasher.digest()


def _replace_in_dict(container: pikepdf.Object, seen: dict[bytes, pikepdf.Object]) -> int:
    replaced = 0
    if not isinstance(container, pikepdf.Dictionary):
        return 0
    for key in list(container.keys()):
        value = container.get(key)
        digest = _stream_digest(value)
        if digest is None:
            if isinstance(value, pikepdf.Dictionary):
                replaced += _replace_in_dict(value, seen)
            continue
        existing = seen.get(digest)
        if existing is None:
            seen[digest] = value
            continue
        if existing.objgen != value.objgen:
            container[key] = existing
            replaced += 1
    return replaced


def _font_files(font: pikepdf.Object) -> list[tuple[pikepdf.Dictionary, str]]:
    found: list[tuple[pikepdf.Dictionary, str]] = []
    if not isinstance(font, pikepdf.Dictionary):
        return found
    descriptor = font.get("/FontDescriptor")
    if isinstance(descriptor, pikepdf.Dictionary):
        for key in ("/FontFile", "/FontFile2", "/FontFile3"):
            if key in descriptor:
                found.append((descriptor, key))
    descendants = font.get("/DescendantFonts")
    if isinstance(descendants, pikepdf.Array):
        for item in descendants:
            found.extend(_font_files(item))
    return found


def deduplicate_resources(pdf: pikepdf.Pdf) -> int:
    seen_xobjects: dict[bytes, pikepdf.Object] = {}
    seen_fonts: dict[bytes, pikepdf.Object] = {}
    replaced = 0
    for page in pdf.pages:
        resources = page.get("/Resources")
        if not isinstance(resources, pikepdf.Dictionary):
            continue
        xobjects = resources.get("/XObject")
        if isinstance(xobjects, pikepdf.Dictionary):
            replaced += _replace_in_dict(xobjects, seen_xobjects)
        fonts = resources.get("/Font")
        if isinstance(fonts, pikepdf.Dictionary):
            for font in fonts.values():
                for descriptor, key in _font_files(font):
                    stream = descriptor.get(key)
                    digest = _stream_digest(stream)
                    if digest is None:
                        continue
                    existing = seen_fonts.get(digest)
                    if existing is None:
                        seen_fonts[digest] = stream
                    elif existing.objgen != stream.objgen:
                        descriptor[key] = existing
                        replaced += 1
    if replaced:
        pdf.remove_unreferenced_resources()
    return replaced
