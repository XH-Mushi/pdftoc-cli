"""Application error types."""

from pdftoc.exit_codes import ERROR, IO, USAGE


class PdftocError(Exception):
    """Base error with an exit code."""

    exit_code = ERROR

    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class UsageError(PdftocError):
    exit_code = USAGE


class TocParseError(UsageError):
    """TOC text could not be parsed."""


class ValidationError(UsageError):
    """TOC failed validation."""


class IoError(PdftocError):
    exit_code = IO
