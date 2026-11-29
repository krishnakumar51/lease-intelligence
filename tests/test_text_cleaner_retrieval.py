import subprocess
import sys

import pytest

from leaseintel.ingest.cleaner import clean
from leaseintel.retrieval.bm25 import Bm25Index, chunk_text
from leaseintel.util.text import locate_quote, split_windows

HTML = b"""<html><head><title>x</title></head><body><p>THIRD AMENDMENT</p>
<table><tr><td>1/1/09-12/31/09</td><td>$6.50</td><td>$11,571.08</td></tr>
<tr><td>1/1/10-12/31/10</td><td></td><td>$11,855.91</td></tr></table>
<p>Tenant may&nbsp;cancel.</p></body></html>"""


def test_html_tables_become_one_line_per_row():
    text = clean(HTML, url="x.htm")
    assert "1/1/09-12/31/09 | $6.50 | $11,571.08" in text
    assert "1/1/10-12/31/10 | $11,855.91" in text
    assert "Tenant may cancel." in text
    assert "<" not in text


def test_plain_text_is_kept_and_normalised():
    text = clean(b"A  line\r\n\r\n\r\n\r\nB\r\n", url="x.txt")
    assert text == "A  line\n\nB\n"


def test_quote_matches_across_whitespace_and_table_pipes():
    text = clean(HTML, url="x.htm")
    assert locate_quote(text, "1/1/09-12/31/09 $6.50 $11,571.08") is not None
    assert locate_quote(text, "Tenant   may cancel") is not None


def test_quote_that_is_not_in_text_is_rejected():
    assert locate_quote("rent is $100", "rent is $200") is None
    assert locate_quote("anything", "   ") is None


def test_offsets_point_at_the_quote():
    text = "alpha beta\ngamma  delta"
    found = locate_quote(text, "beta gamma delta")
    assert found is not None
    s, e = found
    assert text[s:e] == "beta\ngamma  delta"


def test_windows_cover_whole_text_with_overlap():
    text = ("para one. " * 40 + "\n\n") * 30
    wins = split_windows(text, size=2000, overlap=200)
    assert wins[0][0] == 0
    assert wins[-1][0] + len(wins[-1][1]) == len(text)
    assert len(wins) > 1


def test_bm25_ranks_exact_terms_first():
    text = (
        "Rent is payable monthly.\n\nThe security deposit is held in escrow.\n\nParking is limited."
    )
    passages = chunk_text("D1", text, target=10)
    top = Bm25Index(passages).search("security deposit escrow", k=1)[0]
    assert "security deposit" in top.text
    assert text[top.char_start : top.char_end] == top.text


def test_quote_matches_text_with_misdecoded_cp1252_characters():
    # Real D04 clause: the stored text has control characters where the quotation marks should be.
    stored = (
        "intro. The Term of the Lease is hereby extended, pursuant to\n"
        "all of the terms and conditions of the Lease as amended, for an additional\n"
        "period of five (5) years, commencing on January 1, 2016 and ending December 31, 2020 "
        "(the \u0093\nSecond Extended Term\n\u0094). outro"
    )
    quote = stored[7 : stored.index(". outro")].replace("\u0093", "“").replace("\u0094", "”")
    span = locate_quote(stored, quote)
    assert span is not None
    assert span == (7, stored.index(". outro"))  # offsets are those of the stored text
    assert "\u0093" in stored[span[0] : span[1]]
    assert locate_quote(stored, quote.replace("2020", "2021")) is None
    assert locate_quote(stored, quote.replace("“", '"')) is None  # only cp1252, no look-alikes


def test_quote_matching_ignores_whitespace_and_maps_back_to_original_offsets():
    stored = "x (the “\nExtended Term\n”\n).\nExpires April\n\n14\n,\n2024 | end"
    for quote in ("(the “Extended Term”).", "April 14, 2024 end", "Expires April14,2024"):
        found = locate_quote(stored, quote)
        assert found is not None
        start, end = found
        assert "".join(stored[start:end].split()).replace("|", "") == "".join(quote.split())
        assert not stored[start].isspace() and not stored[end - 1].isspace()


@pytest.mark.parametrize(
    "quote",
    [
        "April 15, 2024",  # other digit
        "April 2024, 14",  # other order
        "Expires on April 14, 2024",  # extra word
        "Expires 14, 2024",  # missing word
        "Expires April 14, 2024 ... end",  # elision
    ],
)
def test_quote_matching_still_requires_the_same_words_digits_and_order(quote):
    assert locate_quote("Expires April\n14\n,\n2024 | and then the end", quote) is None


# --- the HTML parser: stored offsets depend on it, and a failed load must say why ------------------


def test_cleaner_keeps_lxmls_reading_of_numeric_references():
    # html.parser would give curly quotes here, unlike the stored text in data/
    raw = b"<html><body><p>&#147;Landlord&#148;</p></body></html>"
    assert clean(raw, url="a.htm") == "\x93Landlord\x94\n"


@pytest.mark.parametrize(
    "blocked, expected",
    [
        (True, "lxml, the HTML parser, could not be loaded: "),
        (False, "lxml failed to load earlier in this process"),
    ],
)
def test_a_failed_lxml_load_is_reported_with_its_cause(blocked, expected):
    # a new process: bs4 decides which parsers exist once, when it is first imported
    script = f"""
import sys
sys.modules["lxml.etree"] = None  # makes the import raise ImportError
import bs4
if not {blocked}:
    del sys.modules["lxml.etree"]  # it would load now, but bs4 has already left it out
from leaseintel.ingest.cleaner import clean
try:
    clean(b"<html><body>x</body></html>", url="a.htm")
except RuntimeError as exc:
    print(exc)
"""
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.startswith(expected), done.stdout + done.stderr
