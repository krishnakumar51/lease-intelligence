"""Raw bytes -> clean text.

The cleaned text is stored next to the raw file and is the single coordinate system for
citations (character offsets). Bump CLEANER_VERSION whenever output changes, because
stored offsets are only valid for the version that produced them.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, FeatureNotFound
from bs4.element import NavigableString

CLEANER_VERSION = "1"

_BLANKS = re.compile(r"\n{3,}")
_TRAILING_WS = re.compile(r"[ \t]+\n")


def _looks_like_html(url: str, text: str) -> bool:
    return url.lower().endswith((".htm", ".html")) or "<html" in text[:3000].lower()


def _cell_text(cell) -> str:  # noqa: ANN001 - bs4 type
    return re.sub(r"\s+", " ", cell.get_text(" ")).strip()


def _parse_html(html: str) -> BeautifulSoup:
    """Parse with lxml, and only lxml.

    Stored citation offsets index text that this parser produced. Python's built-in "html.parser"
    gives different text for most filings in data/, so it is not a fallback. bs4 hides a failed lxml
    import (here: Windows Smart App Control blocking one of its files) and only says the parser was
    not found, so the real reason is looked up and raised.
    """
    try:
        return BeautifulSoup(html, "lxml")
    except FeatureNotFound as missing:
        try:
            import lxml.etree  # noqa: F401 - imported only to learn why it failed
        except ImportError as why:
            raise RuntimeError(f"lxml, the HTML parser, could not be loaded: {why}") from why
        raise RuntimeError(
            "lxml failed to load earlier in this process, though it loads now; run it again"
        ) from missing


def _html_to_text(html: str) -> str:
    soup = _parse_html(html)
    for tag in soup(["script", "style", "head"]):
        tag.decompose()
    # Inner tables first so nested tables flatten cleanly. Each row becomes one line,
    # which keeps rent schedules readable ("1/1/09 - 12/31/09 | $6.50 | $11,571.08").
    for table in reversed(soup.find_all("table")):
        rows = []
        for tr in table.find_all("tr"):
            cells = [c for c in (_cell_text(td) for td in tr.find_all(["td", "th"])) if c]
            if cells:
                rows.append(" | ".join(cells))
        table.replace_with(NavigableString("\n" + "\n".join(rows) + "\n"))
    for br in soup.find_all("br"):
        br.replace_with(NavigableString("\n"))
    return soup.get_text("\n")


def clean(raw: bytes, *, url: str = "") -> str:
    text = raw.decode("utf-8", errors="replace")
    body = _html_to_text(text) if _looks_like_html(url, text) else text
    body = body.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    body = _TRAILING_WS.sub("\n", body)
    body = _BLANKS.sub("\n\n", body)
    return body.strip() + "\n"
