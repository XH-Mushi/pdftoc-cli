"""Text normalization helpers."""

from __future__ import annotations

import re
import unicodedata

_WS_RE = re.compile(r"\s+")
_LEADER_RE = re.compile(r"[\.·•…]{2,}")
_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def normalize_space(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def strip_leaders(text: str) -> str:
    return normalize_space(_LEADER_RE.sub(" ", text))


def normalize_title(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text)
    folded = strip_leaders(folded)
    folded = folded.casefold()
    return _PUNCT_RE.sub("", folded)


def titles_match(left: str, right: str) -> bool:
    a = normalize_title(left)
    b = normalize_title(right)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    # reject trivial containment such as footer "1" inside "11background"
    if len(shorter) < 4:
        return False
    return shorter in longer


def roman_to_int(token: str) -> int | None:
    values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    text = token.casefold()
    if not text or any(ch not in values for ch in text):
        return None
    total = 0
    prev = 0
    for ch in reversed(text):
        value = values[ch]
        if value < prev:
            total -= value
        else:
            total += value
            prev = value
    if total <= 0:
        return None
    return total
