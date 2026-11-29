"""Reading dates that people write. Pure; the only date reader for questions, /ask and CSV files.

`frontend/src/dates.ts` is its twin for the date box; both are tested with tests/date_cases.json.

A date is read only when it can be read one way. Nothing is guessed:
  * slash dates: a first number over 12 is a day (dd/mm), a second over 12 is a day (mm/dd); with
    both 12 or under it is ambiguous;
  * dd-mm-yyyy and dd.mm.yyyy are day first; yyyy-mm-dd is ISO;
  * month names (full or short, any case) with day and year, in the orders day-month-year,
    month-day-year, year-month-day and year-day-month;
  * a month and a year, or a year alone, mean their first day and are marked as inferred.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

_NAMES = (
    "january february march april may june july august september october november december"
).split()
# longest first, so that "sept" is not read as "sep" followed by "t"
MONTH_NAME = (
    r"(?:january|february|march|april|june|july|august|september|october|november|december"
    r"|sept|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b\.?"
)
_DAY = r"\d{1,2}(?:\s*(?:st|nd|rd|th)\b)?"
_YEAR = r"(?:19|20)\d{2}"
_SEP = r"(?:\s*[,\-]\s*|\s+)"
_OF = r"(?:\s+day)?(?:\s+of)?"

_PATTERN = (
    # month names, in the four orders that cannot be misread
    rf"(?P<d1>{_DAY}){_OF}{_SEP}?(?P<m1>{MONTH_NAME}){_SEP}?(?P<y1>{_YEAR})"
    rf"|(?P<m2>{MONTH_NAME}){_SEP}?(?P<d2>{_DAY}){_SEP}(?P<y2>{_YEAR})"
    rf"|(?P<y3>{_YEAR}){_SEP}(?P<m3>{MONTH_NAME}){_SEP}?(?P<d3>{_DAY})"
    rf"|(?P<y4>{_YEAR}){_SEP}(?P<d4>{_DAY}){_OF}{_SEP}(?P<m4>{MONTH_NAME})"
    # numbers
    r"|(?P<iy>\d{4})-(?P<im>\d{2})-(?P<id>\d{2})"
    rf"|(?P<na>\d{{1,2}})(?P<ns>[.\-])(?P<nb>\d{{1,2}})(?P=ns)(?P<ny>{_YEAR})"
    r"|(?P<sa>\d{1,2})/(?P<sb>\d{1,2})/(?P<sy>\d{4}|\d{2})"
    # a month and a year. Not "2009 may ...": there "may" is usually the verb
    rf"|(?P<m5>{MONTH_NAME})(?:{_SEP}(?:of\s+)?)?(?P<y5>{_YEAR})"
    rf"|(?P<y6>{_YEAR}){_SEP}(?P<m6>(?!may\b){MONTH_NAME})"
)
_IN_TEXT = re.compile(rf"(?<![\w$/])(?<!\d[.\-])(?:{_PATTERN})(?![\w/])(?![.\-]\d)", re.IGNORECASE)
_WHOLE = re.compile(rf"(?:{_PATTERN})", re.IGNORECASE)
_YEAR_ONLY = re.compile(rf"(?:in\s+)?(?P<year>{_YEAR})", re.IGNORECASE)

# For other patterns that only need to know that a date is written (no group names).
ANY_DATE = (
    rf"(?:{_DAY}{_OF}{_SEP}?{MONTH_NAME}{_SEP}?{_YEAR}"
    rf"|{MONTH_NAME}{_SEP}?{_DAY}{_SEP}{_YEAR}"
    rf"|{_YEAR}{_SEP}{MONTH_NAME}{_SEP}?{_DAY}"
    rf"|{_YEAR}{_SEP}{_DAY}{_OF}{_SEP}{MONTH_NAME}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[.\-/]\d{1,2}[.\-/]\d{2,4}"
    rf"|{MONTH_NAME}(?:{_SEP}(?:of\s+)?)?{_YEAR}"
    rf"|{_YEAR}{_SEP}(?!may\b){MONTH_NAME})"
)

AMBIGUOUS = "ambiguous"
IMPOSSIBLE = "impossible"
UNREADABLE = "unreadable"


@dataclass(frozen=True)
class DateMention:
    """One written date. Exactly one of `day` and `problem` is set."""

    text: str
    start: int
    end: int
    day: date | None = None
    inferred: bool = False  # the day was not written: a month, or only a year, was
    problem: str | None = None  # AMBIGUOUS | IMPOSSIBLE | UNREADABLE (a two-digit year)


class DateError(ValueError):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def _written(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:  # e.g. 31 February, or a 13th month
        return None


def _month(name: str) -> int:
    start = name.lower()[:3]
    return next(n for n, full in enumerate(_NAMES, 1) if full.startswith(start))


def _number(text: str) -> int:
    return int(re.sub(r"\D", "", text))


def _read(match: re.Match[str]) -> DateMention:
    groups = match.groupdict()
    found = {"text": match.group(), "start": match.start(), "end": match.end()}

    def day_or_problem(year: int, month: int, day: int, inferred: bool = False) -> DateMention:
        value = _written(year, month, day)
        if value is None:
            return DateMention(**found, problem=IMPOSSIBLE)
        return DateMention(**found, day=value, inferred=inferred)

    for n in "1234":
        if groups[f"y{n}"]:
            return day_or_problem(
                int(groups[f"y{n}"]), _month(groups[f"m{n}"]), _number(groups[f"d{n}"])
            )
    if groups["iy"]:
        return day_or_problem(int(groups["iy"]), int(groups["im"]), int(groups["id"]))
    if groups["ny"]:
        return day_or_problem(int(groups["ny"]), int(groups["nb"]), int(groups["na"]))
    if groups["sy"]:
        first, second = int(groups["sa"]), int(groups["sb"])
        if first <= 12 and second <= 12:
            # (0 is no month: such a date is impossible, not ambiguous)
            if first and second:
                return DateMention(**found, problem=AMBIGUOUS)
            return DateMention(**found, problem=IMPOSSIBLE)
        if first > 12 and second > 12:
            return DateMention(**found, problem=IMPOSSIBLE)
        if len(groups["sy"]) != 4:  # the century would be a guess
            return DateMention(**found, problem=UNREADABLE)
        day, month = (first, second) if first > 12 else (second, first)
        return day_or_problem(int(groups["sy"]), month, day)
    year, name = (groups["y5"], groups["m5"]) if groups["y5"] else (groups["y6"], groups["m6"])
    return day_or_problem(int(year), _month(name), 1, inferred=True)


def find_dates(text: str) -> list[DateMention]:
    """Every date written in `text` (years standing alone are not among them)."""
    return [_read(m) for m in _IN_TEXT.finditer(text)]


def problem_message(text: str, problem: str) -> str:
    if problem == AMBIGUOUS:
        first, second, year = (int(part) for part in text.split("/"))
        month = [name.capitalize() for name in _NAMES]
        return (
            f"'{text}' is ambiguous: it could be {first} {month[second - 1]} or "
            f"{second} {month[first - 1]} {year}. Write the date as yyyy-mm-dd."
        )
    if problem == IMPOSSIBLE:
        return f"'{text}' is not a real date."
    return f"'{text}' could not be read as a date. Write it as yyyy-mm-dd, for example 2009-06-01."


def inferred_note(written: str, day: date) -> str:
    return f"read '{written}' as {day.isoformat()}"


@dataclass(frozen=True)
class FieldDate:
    """A date given on its own: the as_of_date of /ask or of a CSV row."""

    day: date
    inferred_from: str | None = None  # what was written, when the day was not part of it


def parse_date_field(text: str) -> FieldDate | None:
    """None for an empty field; DateError for anything that is not one readable date."""
    written = text.strip()
    if not written:
        return None
    year = _YEAR_ONLY.fullmatch(written)
    if year:
        return FieldDate(date(int(year["year"]), 1, 1), inferred_from=written)
    match = _WHOLE.fullmatch(written)
    if match is None:
        raise DateError(UNREADABLE, problem_message(written, UNREADABLE))
    mention = _read(match)
    if mention.day is None:
        assert mention.problem is not None
        raise DateError(mention.problem, problem_message(written, mention.problem))
    return FieldDate(mention.day, inferred_from=written if mention.inferred else None)
