"""Validate TOC entries against a PDF."""

from __future__ import annotations

import pymupdf

from pdftoc.errors import ValidationError
from pdftoc.models import TocDocument, TocEntry, ValidationIssue


def validate_entries(
    entries: list[TocEntry],
    page_count: int,
    *,
    strict: bool = False,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if not entries:
        issues.append(ValidationIssue("error", "TOC is empty"))
        return issues

    if entries[0].level != 1:
        issues.append(
            ValidationIssue(
                "error",
                f"first TOC entry must be level 1, got {entries[0].level}",
                entries[0].line_no,
            )
        )

    prev_level = 0
    prev_page: int | None = None
    for entry in entries:
        where = f"line {entry.line_no}: " if entry.line_no else ""
        if not entry.title.strip():
            issues.append(ValidationIssue("error", f"{where}empty title", entry.line_no))
        if entry.level < 1:
            issues.append(
                ValidationIssue("error", f"{where}level must be >= 1", entry.line_no)
            )
        if prev_level and entry.level > prev_level + 1:
            issues.append(
                ValidationIssue(
                    "error",
                    f"{where}hierarchy jump from level {prev_level} to {entry.level}",
                    entry.line_no,
                )
            )
        if entry.page < 1 or entry.page > page_count:
            issues.append(
                ValidationIssue(
                    "error",
                    f"{where}page {entry.page} out of range 1..{page_count}",
                    entry.line_no,
                )
            )
        if prev_page is not None and entry.page < prev_page:
            issues.append(
                ValidationIssue(
                    "warning",
                    f"{where}non-monotonic page {entry.page} after {prev_page} ({entry.title})",
                    entry.line_no,
                )
            )
        if entry.y is not None and entry.y < 0:
            issues.append(
                ValidationIssue("error", f"{where}negative @y coordinate", entry.line_no)
            )
        prev_level = entry.level
        prev_page = entry.page

    if strict:
        for issue in issues:
            if issue.level == "warning":
                issue.level = "error"
    return issues


def validate_document(
    document: TocDocument,
    pdf: pymupdf.Document,
    *,
    strict: bool = False,
) -> list[ValidationIssue]:
    return validate_entries(document.entries, pdf.page_count, strict=strict)


def raise_if_invalid(issues: list[ValidationIssue]) -> None:
    errors = [issue for issue in issues if issue.level == "error"]
    if not errors:
        return
    message = "TOC validation failed:\n" + "\n".join(f"  - {item.message}" for item in errors)
    raise ValidationError(message)


def format_issues(issues: list[ValidationIssue]) -> str:
    if not issues:
        return "TOC validation passed"
    lines = []
    for issue in issues:
        prefix = "ERROR" if issue.level == "error" else "WARNING"
        lines.append(f"{prefix}: {issue.message}")
    return "\n".join(lines)
