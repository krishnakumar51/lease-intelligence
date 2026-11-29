"""Small text helpers shared by ingestion, extraction and verification."""

from __future__ import annotations

import hashlib
import re
from typing import Any

_WS = re.compile(r"\s+")
# Some filings carry cp1252 bytes decoded as C1 control characters (U+0093 for a left quote).
# One character maps to one character, so offsets do not move. Five bytes are undefined in cp1252.
_CP1252_UNDEFINED = (0x81, 0x8D, 0x8F, 0x90, 0x9D)
_C1_TO_CP1252 = {
    i: bytes([i]).decode("cp1252") for i in range(0x80, 0xA0) if i not in _CP1252_UNDEFINED
}
# For output: also drop what has no character, including the U+FFFD left by a failed decode.
_DISPLAY = {**_C1_TO_CP1252, **dict.fromkeys((*_CP1252_UNDEFINED, 0xFFFD))}


def normalize_ws(text: str) -> str:
    return _WS.sub(" ", text).strip()


def display_clean(value: Any) -> Any:
    """`value` as it may be shown: every string in it, at any depth, is display-safe.

    For output only. Verify quotes first: dropping a character can stop a quote from matching.
    """
    if isinstance(value, str):
        return value.translate(_DISPLAY)
    if isinstance(value, dict):
        return {key: display_clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [display_clean(item) for item in value]
    return value


def readable_quote(quote: str) -> str:
    """A stored quote for display: same words, line breaks collapsed, cp1252 punctuation restored."""
    return normalize_ws(quote.translate(_C1_TO_CP1252))


# EDGAR wrapper lines ("EX-10 4 lease-5.htm"), which differ between copies of one document.
_FILING_HEADER = re.compile(
    r"\A\s*(?:<DOCUMENT>.*?<TEXT>|EX-[\d.]+\s+\d+\s+\S+\.(?:html?|txt))", re.DOTALL
)


def body_fingerprint(text: str) -> str:
    """Identifies a document by its text, ignoring the filing header and whitespace."""
    body = normalize_ws(_FILING_HEADER.sub("", text, count=1))
    return hashlib.sha256(body.encode()).hexdigest()


def _is_layout(char: str) -> bool:
    """Whitespace, and the "|" that the cleaner puts between table cells."""
    return char.isspace() or char == "|"


def locate_quote(text: str, quote: str) -> tuple[int, int] | None:
    """Find `quote` in `text` and return (start, end) offsets into `text`, or None.

    Whitespace and table separators are ignored on both sides, because converted filings add and
    drop them anywhere; so is case. Every other character must match, in order.
    It does NOT fix OCR errors: a quote that does not appear is rejected on purpose,
    so every citation we return is verifiable text. Because gaps are ignored, a number must still
    be checked against the returned slice of `text` (see the extractor).
    C1 control characters match as the cp1252 characters they stand for; this affects
    matching only, and the returned offsets index the unchanged `text`.
    """
    text = text.translate(_C1_TO_CP1252)
    q = quote.translate(_C1_TO_CP1252).strip()
    if not q:
        return None
    idx = text.find(q)
    if idx >= 0:
        return idx, idx + len(q)
    needle = "".join(c for c in q if not _is_layout(c))
    if not needle:
        return None
    offsets = [i for i, c in enumerate(text) if not _is_layout(c)]
    compact = "".join(text[i] for i in offsets)
    match = re.search(re.escape(needle), compact, re.IGNORECASE)
    return (offsets[match.start()], offsets[match.end() - 1] + 1) if match else None


def split_windows(text: str, size: int = 14000, overlap: int = 1000) -> list[tuple[int, str]]:
    """Split long text into overlapping windows, preferring paragraph boundaries."""
    if len(text) <= size:
        return [(0, text)]
    windows: list[tuple[int, str]] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = text.rfind("\n\n", start + size // 2, end)
            if cut != -1:
                end = cut
        windows.append((start, text[start:end]))
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return windows
