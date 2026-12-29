"""Shared data models."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TocEntry:
    level: int
    title: str
    page: int
    y: float | None = None
    printed_page: int | None = None
    line_no: int | None = None


@dataclass
class OffsetRule:
    offset: int
    start: int | None = None
    end: int | None = None

    @property
    def is_global(self) -> bool:
        return self.start is None and self.end is None

    def matches(self, printed_page: int) -> bool:
        if self.is_global:
            return True
        if self.start is None or self.end is None:
            return False
        return self.start <= printed_page <= self.end


@dataclass
class TocDocument:
    entries: list[TocEntry] = field(default_factory=list)
    offset_rules: list[OffsetRule] = field(default_factory=list)
    page_numbering: str = "pdf"  # "pdf" or "printed"
    source_path: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class TextLine:
    text: str
    size: float
    flags: int
    font: str
    bbox: tuple[float, float, float, float]
    page_index: int
    origin_y: float

    @property
    def is_bold(self) -> bool:
        return bool(self.flags & 16) or "bold" in self.font.lower()

    @property
    def is_italic(self) -> bool:
        return bool(self.flags & 2) or "italic" in self.font.lower() or "oblique" in self.font.lower()

    @property
    def x0(self) -> float:
        return self.bbox[0]

    @property
    def y0(self) -> float:
        return self.bbox[1]

    @property
    def x1(self) -> float:
        return self.bbox[2]

    @property
    def y1(self) -> float:
        return self.bbox[3]


@dataclass
class ValidationIssue:
    level: str  # "error" or "warning"
    message: str
    line_no: int | None = None


@dataclass
class PdfMetrics:
    path: str
    size_bytes: int
    pages: int
    bookmarks: int
    links: int
    has_text: bool
