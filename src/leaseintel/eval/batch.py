"""Batch evaluation: questions CSV in, one answer per JSONL line out (same shape as /ask).

Used by `leaseintel eval` and `POST /batch`, so that both read and write the same way. Every row
gives one line, in order. A row that cannot be used gets a line with an `error`: nothing is
dropped, and a date that cannot be read is never treated as "no date".
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from leaseintel.agent.graph import LeaseAgent
from leaseintel.domain.models import Answer, NotFoundReason
from leaseintel.util.concurrency import run_bounded
from leaseintel.util.dates import DateError, parse_date_field

COLUMNS = ("question_id", "question", "as_of_date")
QUESTION_CHARS = (3, 1000)  # the limits of POST /ask


class BatchFileError(ValueError):
    """The file as a whole cannot be read as a question list."""


@dataclass(frozen=True)
class QuestionRow:
    row: int  # 1 for the first row under the header
    question_id: str
    question: str
    as_of_text: str  # as written
    as_of: date | None = None
    error: str | None = None
    inferred_from: str | None = None  # the cell named only a month or a year


def parse_questions(text: str) -> list[QuestionRow]:
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        records = list(reader)
    except csv.Error as exc:
        raise BatchFileError(f"not a readable CSV file: {exc}") from exc
    if not records:
        raise BatchFileError("the file is empty")
    header = [name.strip().lower() for name in records[0]]
    # all three are required: with a misspelt date column every row would be answered for today
    missing = [name for name in COLUMNS if name not in header]
    if missing:
        raise BatchFileError(
            f"the first line must name the columns {','.join(COLUMNS)}; missing: "
            f"{', '.join(missing)}"
        )
    rows: list[QuestionRow] = []
    for number, record in enumerate(records[1:], start=1):
        if not any(cell.strip() for cell in record):
            continue  # a blank line says nothing
        cells = {name: cell.strip() for name, cell in zip(header, record, strict=False)}
        question_id = cells.get("question_id") or f"Q{number}"
        question = cells.get("question", "")
        written = cells.get("as_of_date", "")
        as_of, error, inferred_from = None, None, None
        if len(record) > len(header):
            error = "more fields than columns; put a field that contains a comma in double quotes"
        elif not QUESTION_CHARS[0] <= len(question) <= QUESTION_CHARS[1]:
            error = f"the question must have {QUESTION_CHARS[0]} to {QUESTION_CHARS[1]} characters"
        else:
            try:
                read = parse_date_field(written)
            except DateError as exc:
                error = f"as_of_date: {exc}"
            else:
                if read is not None:
                    as_of, inferred_from = read.day, read.inferred_from
        rows.append(
            QuestionRow(number, question_id, question, written, as_of, error, inferred_from)
        )
    if not rows:
        raise BatchFileError("the file has no question rows")
    return rows


def _unanswered(row: QuestionRow, error: str, note: str) -> Answer:
    return Answer(
        question_id=row.question_id,
        answer="The system could not answer this question.",
        as_of_date=row.as_of,
        status="not_found",
        reason=NotFoundReason.ERROR,
        notes=note,
        error=error,
    )


async def answer_rows(
    agent: LeaseAgent,
    rows: Sequence[QuestionRow],
    *,
    concurrency: int = 3,
    per_question_timeout_s: float = 150.0,
    deadline_s: float | None = None,
) -> list[Answer]:
    """One answer per row, in order. A failed question yields a `not_found` line with an `error`
    field, so one bad question never loses the rest of the run. After `deadline_s` for the whole
    batch, unfinished rows are reported as timed out."""
    end = None if deadline_s is None else asyncio.get_running_loop().time() + deadline_s

    async def ask(row: QuestionRow) -> Answer:
        async with asyncio.timeout_at(end):
            return await agent.ask(
                row.question, row.as_of, row.question_id, as_of_inferred_from=row.inferred_from
            )

    # keyed by position: two rows may share a question_id
    jobs = {i: (lambda row=row: ask(row)) for i, row in enumerate(rows) if row.error is None}
    outcomes = await run_bounded(jobs, limit=concurrency, timeout_s=per_question_timeout_s)

    answers: list[Answer] = []
    for i, row in enumerate(rows):
        if row.error is not None:
            answers.append(_unanswered(row, row.error, "invalid row; see `error`"))
            continue
        outcome = outcomes[i]
        if outcome.ok and outcome.value is not None:
            answers.append(outcome.value)
        else:
            error = f"{type(outcome.error).__name__}: {outcome.error}"
            answers.append(_unanswered(row, error, "system error; see `error`"))
    return answers


# JSON allows these unescaped, but quotes are stored text and some readers split lines at U+0085
# or U+2028. Written as \uXXXX they decode to the same characters.
_ESCAPED = re.compile("[\x7f-\x9f\u2028\u2029]")


def to_jsonl(answers: Sequence[Answer]) -> str:
    """The output format, defined here only: one answer as JSON on each line."""
    lines = (json.dumps(a.model_dump(mode="json"), ensure_ascii=False) for a in answers)
    return "".join(_ESCAPED.sub(lambda m: f"\\u{ord(m[0]):04x}", line) + "\n" for line in lines)


async def run_batch(
    agent: LeaseAgent,
    csv_path: Path,
    out_path: Path,
    *,
    concurrency: int = 3,
    per_question_timeout_s: float = 150.0,
) -> list[Answer]:
    try:
        text = csv_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BatchFileError("the file is not UTF-8 text; save it as CSV UTF-8") from exc
    rows = parse_questions(text)
    answers = await answer_rows(
        agent, rows, concurrency=concurrency, per_question_timeout_s=per_question_timeout_s
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(to_jsonl(answers), encoding="utf-8", newline="\n")
    return answers
