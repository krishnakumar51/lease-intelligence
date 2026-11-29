"""What adding one document changed. Read only; the resolver decides, as it does for a question."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from pydantic import BaseModel

from leaseintel.asof.resolver import (
    MULTIPLE_VALUES_SAME_DOCUMENT,
    Resolution,
    resolve,
    same_start_values,
)
from leaseintel.domain.models import (
    NEVER_SELF_EXPIRING,
    DocumentProfile,
    Fact,
    FactType,
    Lease,
)
from leaseintel.graph.store import GraphStore
from leaseintel.util.text import display_clean

_SHOWN_CHARS = 300

# the extractor gives this reason when it has no more specific one
_PLAIN_REASONS = {
    "unverifiable": "its quote was not found in the document, or its type or value could not be read"
}


class AddedFact(BaseModel):
    value: str | float | int
    action: str
    effective_from: date | None
    effective_to: date | None
    quote: str


class AddedType(BaseModel):
    type: str
    facts: list[AddedFact]


class RejectedFact(BaseModel):
    """A proposal of the model that was NOT accepted. Nothing in it is a fact."""

    type: str
    value: str
    quote: str
    reason: str


class ChainDocument(BaseModel):
    doc_id: str
    doc_type: str
    signed_date: date | None


class LeasePlace(BaseModel):
    lease_id: str
    is_new: bool
    linked: bool  # False: no original lease date, so it could not be joined to a lease
    position: int  # 1-based place of the document in `chain`
    chain: list[ChainDocument]


class SaidValue(BaseModel):
    value: str | float | int
    doc_id: str


class CheckedType(BaseModel):
    type: str
    as_of: date


class Difference(BaseModel):
    type: str
    as_of: date
    kind: str  # conflicting | changed
    before_status: str  # without the new document
    before: list[SaidValue]
    after_status: str  # with it
    after: list[SaidValue]


class ChangeReport(BaseModel):
    doc_id: str
    doc_type: str
    title: str
    signed_date: date | None
    effective_date: date | None
    lease: LeasePlace | None
    notes: list[str]
    # one document giving a single-valued term two values from the same date
    warnings: list[str] = []
    added: list[AddedType]
    rejected: list[RejectedFact] | None  # None: not recorded for this document
    checked: list[CheckedType]
    conflicts: list[Difference]  # empty after a check means "none"


def _rejected(proposals: Sequence[tuple[str, Any]]) -> list[RejectedFact]:
    def shown(raw: Any, key: str) -> str:
        value = raw.get(key) if isinstance(raw, dict) else None
        return "" if value is None else str(value)[:_SHOWN_CHARS]

    return [
        RejectedFact(
            type=shown(raw, "type"),
            value=shown(raw, "value"),
            quote=shown(raw, "quote"),
            reason=_PLAIN_REASONS.get(reason, reason),
        )
        for reason, raw in proposals
    ]


def _said(res: Resolution) -> list[SaidValue]:
    facts = res.alternatives if res.status == "conflicting" else res.facts
    return [SaidValue(value=f.value, doc_id=f.doc_id) for f in facts]


def _values(res: Resolution) -> set[str]:
    return {str(f.value) for f in res.facts}


def _compare(
    facts: list[Fact], doc_id: str, ftype: FactType, day: date, *, conflicts_only: bool
) -> Difference | None:
    before = resolve([f for f in facts if f.doc_id != doc_id], ftype, day)
    after = resolve(facts, ftype, day)
    if after.status == "conflicting":
        kind = "conflicting"
    elif (
        not conflicts_only
        and before.status != "not_found"  # a first value is an addition, not a change
        and (before.status != after.status or _values(before) != _values(after))
    ):
        kind = "changed"
    else:
        return None
    return Difference(
        type=ftype.value,
        as_of=day,
        kind=kind,
        before_status=before.status,
        before=_said(before),
        after_status=after.status,
        after=_said(after),
    )


def _check_day(profile: DocumentProfile, starts: list[date]) -> date | None:
    """The document's effective date; later if its facts of the type only apply later.

    Never before its signing date, because the resolver does not know a document before then.
    """
    signed = profile.signed_date
    base = profile.effective_date or signed or (starts[0] if starts else None)
    if base is None:
        return None
    day = max(base, signed) if signed else base
    return starts[0] if starts and starts[0] > day else day


async def _check(
    graph: GraphStore, lease_id: str, profile: DocumentProfile, mine: list[Fact]
) -> tuple[list[CheckedType], list[Difference], list[str]]:
    checked: list[CheckedType] = []
    found: list[Difference] = []
    undated: list[str] = []
    for ftype in sorted({f.type for f in mine}):
        starts = sorted({f.effective_from for f in mine if f.type == ftype and f.effective_from})
        day = _check_day(profile, starts)
        if day is None:
            undated.append(ftype.value)
            continue
        checked.append(CheckedType(type=ftype.value, as_of=day))
        facts = await graph.facts(lease_id, [ftype])
        first = _compare(facts, profile.doc_id, ftype, day, conflicts_only=False)
        later = [
            _compare(facts, profile.doc_id, ftype, start, conflicts_only=True)
            for start in starts
            if start > day
        ]
        found.extend(d for d in (first, *later) if d is not None)
    notes = []
    if undated:
        notes.append(f"Not checked for conflicts, for want of a date: {', '.join(undated)}.")
    return checked, found, notes


def _warnings(doc_id: str, mine: list[Fact]) -> list[str]:
    """The date is the one the resolver treats each value as starting on. For an expiration
    that is the signing date, whatever later start the document states."""
    out = []
    for ftype, start, facts in same_start_values(mine):
        label = ftype.value.replace("_", " ")
        values = "; ".join(str(f.value)[:_SHOWN_CHARS] for f in facts)
        when = f"starting {start.isoformat()}" if start else "with no start date"
        effect = (
            f"While these are the latest, questions are answered as conflicting "
            f"({MULTIPLE_VALUES_SAME_DOCUMENT})."
            if ftype in NEVER_SELF_EXPIRING
            else "A question may still be answered with ONE of them, chosen by its quote: check it."
        )
        out.append(
            f"WARNING: {doc_id} gives more than one {label} {when}, as the app dates them: "
            f"{values}. {effect}"
        )
    return out


async def _lease_of(graph: GraphStore, doc_id: str) -> Lease | None:
    return next((x for x in await graph.list_leases() if doc_id in x.doc_ids), None)


async def build_change_report(
    graph: GraphStore,
    profile: DocumentProfile,
    *,
    earlier_lease_ids: set[str] | None,
    rejected: Sequence[tuple[str, Any]] | None,
) -> ChangeReport:
    """`earlier_lease_ids` are the leases the other documents formed before this one was added;
    None when that is not known, and then the lease counts as new only if it holds nothing else."""
    doc_id = profile.doc_id
    lease = await _lease_of(graph, doc_id)
    notes: list[str] = []
    place = None
    added: list[AddedType] = []
    warnings: list[str] = []
    checked: list[CheckedType] = []
    conflicts: list[Difference] = []

    if lease is None:
        notes.append(
            "Not a lease document, so it belongs to no lease and no facts were taken from it."
            if not profile.relevant
            else "The document is not in the graph. Run `leaseintel sync-graph` and look again."
        )
    else:
        documents = {d.doc_id: d for d in await graph.documents(lease.id)}
        chain = [
            ChainDocument(
                doc_id=d, doc_type=documents[d].doc_type.value, signed_date=documents[d].signed_date
            )
            for d in lease.doc_ids
            if d in documents
        ]
        linked = "-unlinked-" not in lease.id
        is_new = (
            lease.id not in earlier_lease_ids
            if earlier_lease_ids is not None
            else len(lease.doc_ids) == 1
        )
        place = LeasePlace(
            lease_id=lease.id,
            is_new=is_new,
            linked=linked,
            position=lease.doc_ids.index(doc_id) + 1,
            chain=chain,
        )
        if not linked:
            notes.append(
                "No original lease date was read, so it stands alone and is joined to no lease."
            )
        stored = documents.get(doc_id)
        if stored is not None and stored.duplicate_of:
            notes.append(
                f"Its text repeats {stored.duplicate_of}, so {stored.duplicate_of} speaks for it "
                "and no facts of this copy are loaded."
            )
        mine = [f for f in await graph.facts(lease.id) if f.doc_id == doc_id]
        warnings = _warnings(doc_id, mine)
        for ftype in sorted({f.type for f in mine}):
            added.append(
                AddedType(
                    type=ftype.value,
                    facts=[
                        AddedFact(
                            value=f.value,
                            action=f.action.value,
                            effective_from=f.effective_from,
                            effective_to=f.effective_to,
                            quote=f.span.quote,
                        )
                        for f in sorted(mine, key=lambda f: f.effective_from or date.min)
                        if f.type == ftype
                    ],
                )
            )
        checked, conflicts, more = await _check(graph, lease.id, profile, mine)
        notes.extend(more)

    report = ChangeReport(
        doc_id=doc_id,
        doc_type=profile.doc_type.value,
        title=profile.title,
        signed_date=profile.signed_date,
        effective_date=profile.effective_date,
        lease=place,
        notes=notes,
        warnings=warnings,
        added=added,
        rejected=None if rejected is None else _rejected(rejected),
        checked=checked,
        conflicts=conflicts,
    )
    return ChangeReport.model_validate(display_clean(report.model_dump()))
