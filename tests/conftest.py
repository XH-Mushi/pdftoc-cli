from __future__ import annotations

from pathlib import Path

import pytest

from tests.factories import build_chinese_pdf, build_sample_pdf


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    return build_sample_pdf(tmp_path / "sample.pdf", with_bookmarks=False)


@pytest.fixture
def bookmarked_pdf(tmp_path: Path) -> Path:
    return build_sample_pdf(tmp_path / "bookmarked.pdf", with_bookmarks=True)


@pytest.fixture
def chinese_pdf(tmp_path: Path) -> Path:
    return build_chinese_pdf(tmp_path / "chinese.pdf")
