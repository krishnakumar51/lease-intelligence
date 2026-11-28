"""Batch evaluation: questions CSV in, one answer per JSONL line out (same shape as /ask)."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from leaseintel.agent.graph import LeaseAgent
from leaseintel.domain.models import Answer, coerce_date
from leaseintel.util.concurrency import run_bounded


def read_questions(csv_path: Path) -> list[tuple[str, str, date | None]]:
    rows = []
    with open(csv_path, newline="", encoding="utf-8-sig") as fh:
        for i, r in enumerate(csv.DictReader(fh), start=1):
            question = (r.get("question") or "").strip()
            if not question:
                continue
            rows.append(
                (
                    (r.get("question_id") or f"Q{i}").strip(),
                    question,
                    coerce_date(r.get("as_of_date")),
                )
            )
    return rows


async def run_batch(
    agent: LeaseAgent,
    csv_path: Path,
    out_path: Path,
    *,
    concurrency: int = 3,
    per_question_timeout_s: float = 150.0,
) -> list[Answer]:
    """Answers keep input order. A failed question yields a `not_found` line with an `error`
    field, so one bad question never loses the rest of the run."""
    questions = read_questions(csv_path)
    jobs = {qid: (lambda q=q, d=d, qid=qid: agent.ask(q, d, qid)) for qid, q, d in questions}
    outcomes = await run_bounded(jobs, limit=concurrency, timeout_s=per_question_timeout_s)

    answers: list[Answer] = []
    for qid, _q, d in questions:
        outcome = outcomes[qid]
        if outcome.ok and outcome.value is not None:
            answers.append(outcome.value)
        else:
            answers.append(
                Answer(
                    question_id=qid,
                    answer="The system could not answer this question.",
                    as_of_date=d,
                    status="not_found",
                    notes="system error; see `error`",
                    error=f"{type(outcome.error).__name__}: {outcome.error}",
                )
            )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        for a in answers:
            fh.write(json.dumps(a.model_dump(mode="json"), ensure_ascii=False) + "\n")
    return answers
