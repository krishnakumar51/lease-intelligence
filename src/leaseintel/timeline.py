"""Per-lease timeline: every document, in order, and what it changed."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel

from leaseintel.domain.models import Fact
from leaseintel.graph.store import GraphStore
from leaseintel.util.text import display_clean


class ChangedFact(BaseModel):
    type: str
    value: str | float | int
    action: str  # "delete" removes earlier terms of this type; it does not grant one
    effective_from: date | None
    effective_to: date | None
    quote: str
    char_start: int
    char_end: int


class TimelineEntry(BaseModel):
    doc_id: str
    doc_type: str
    title: str
    signed_date: date | None
    effective_date: date | None
    summary: str
    url: str
    duplicate_of: str | None  # the primary copy, when this filing repeats its text
    changes: list[ChangedFact]


def _changed(f: Fact) -> ChangedFact:
    return ChangedFact(
        type=f.type.value,
        value=f.value,
        action=f.action.value,
        effective_from=f.effective_from,
        effective_to=f.effective_to,
        quote=f.span.quote,
        char_start=f.span.char_start,
        char_end=f.span.char_end,
    )


async def build_timeline(graph: GraphStore, lease_id: str) -> list[TimelineEntry]:
    docs = await graph.documents(lease_id)
    facts = await graph.facts(lease_id)
    by_doc: dict[str, list[Fact]] = {}
    for f in facts:
        by_doc.setdefault(f.doc_id, []).append(f)
    entries = [
        TimelineEntry(
            doc_id=d.doc_id,
            doc_type=d.doc_type.value,
            title=d.title,
            signed_date=d.signed_date,
            effective_date=d.effective_date,
            summary=d.summary,
            url=d.url,
            duplicate_of=d.duplicate_of,
            changes=[
                _changed(f)
                for f in sorted(
                    by_doc.get(d.doc_id, []),
                    key=lambda x: (x.type.value, x.effective_from or date.min),
                )
            ],
        )
        for d in docs
    ]
    return [TimelineEntry.model_validate(display_clean(e.model_dump())) for e in entries]
