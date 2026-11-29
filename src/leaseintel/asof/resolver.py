"""The heart of the system: deterministic as-of resolution.

No LLM, no I/O. Given the extracted facts of one lease and a date, decide which fact
was in force. Keeping this pure makes the hardest requirement testable.

Rules (also in DECISIONS.md):
  1. A fact is *known* on date D only if its document was signed on or before D.
  2. A fact is *in force* on D if effective_from <= D <= effective_to (open ends allowed).
  3. For single-valued facts the latest effective_from wins; ties go to the later-signed doc.
  4. If the top candidates tie on both and disagree on value, the answer is `conflicting`.
     One exception: when they all come from one document and the term is not a date, its clearest
     mention is used (quote names the unit or label, then earliest position) and a note says so.
     For expiration and commencement dates there is no such tie-break: the answer is
     `conflicting` with reason `multiple_values_same_document`.
  5. Multi-valued facts (options, termination rights...) return every applicable fact.
  6. Expiration and commencement dates never end by themselves, so an older one is never revived.
     Only a later one replaces them. A new expiration counts from its document's signing date.
     After the latest expiration it is still the answer, with a note that the term has passed.
  7. Facts from non-authoritative documents (cover pages) count only if no lease or amendment
     states that fact type, and never for rent. A rent of 0 (abatement) is never a rent.
  8. A delete or replace_all fact ends every fact of its type from EARLIER documents of the lease,
     from its effective date. A delete is never itself an answer. Cover pages remove nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from leaseintel.domain.models import (
    MULTI_VALUED,
    NEVER_SELF_EXPIRING,
    Fact,
    FactAction,
    FactType,
    coerce_date,
)


@dataclass
class Resolution:
    status: str  # answered | not_found | conflicting
    facts: list[Fact] = field(default_factory=list)  # chosen fact(s)
    alternatives: list[Fact] = field(default_factory=list)  # conflicting candidates
    removed_by: Fact | None = None  # not_found only because this removal ended the term
    reason: str | None = None  # MULTIPLE_VALUES_SAME_DOCUMENT, when conflicting for that
    superseded: list[Fact] = field(default_factory=list)  # in force on the date but overridden
    rent_coverage: str | None = None  # rent not_found: "gap" | "outside" (None: no rent periods)
    notes: list[str] = field(default_factory=list)


MULTIPLE_VALUES_SAME_DOCUMENT = "multiple_values_same_document"
# One document giving two of these for the same start is never settled by where a quote stands.
# Dates only: for other terms two values are often two spellings (see DECISIONS.md).
_NO_TIE_BREAK = NEVER_SELF_EXPIRING


# Words showing that a quote says what its value is. Compared with whitespace removed, because
# badly converted filings split words ("squar e feet").
_LABELS: dict[FactType, tuple[str, ...]] = {
    FactType.PREMISES_AREA_SQFT: ("squarefeet", "squarefoot", "rentable"),
    FactType.MONTHLY_BASE_RENT: ("rent",),
    FactType.SECURITY_DEPOSIT: ("deposit",),
    FactType.TENANT_SHARE_PCT: ("share", "percent", "%"),
    FactType.PARKING_SPACES: ("parking",),
    FactType.IMPROVEMENT_ALLOWANCE: ("allowance",),
    FactType.COMMENCEMENT_DATE: ("commenc",),
    FactType.EXPIRATION_DATE: ("expir",),
}


def _clarity(fact: Fact) -> tuple[bool, int]:
    """Sort key within one document: labelled quotes first, then the earliest one."""
    quote = "".join(fact.span.quote.split()).lower()
    labelled = any(word in quote for word in _LABELS.get(fact.type, ()))
    return (not labelled, fact.span.char_start)


def _starts(fact: Fact) -> date | None:
    # An extension fixes the new expiration once signed, even if the added term begins later.
    if fact.type == FactType.EXPIRATION_DATE and fact.signed_date is not None:
        return fact.signed_date
    return fact.effective_from


def _in_force(fact: Fact, as_of: date) -> bool:
    if fact.signed_date is not None and fact.signed_date > as_of:
        return False
    starts = _starts(fact)
    if starts is not None and starts > as_of:
        return False
    if fact.type in NEVER_SELF_EXPIRING:
        return True
    return not (fact.effective_to is not None and fact.effective_to < as_of)


def _rank(fact: Fact) -> tuple[date, date]:
    return (_starts(fact) or date.min, fact.signed_date or date.min)


def _document_date(fact: Fact) -> date:
    return fact.signed_date or fact.effective_from or date.min


def _apply_removals(facts: list[Fact], fact_type: FactType) -> tuple[list[Fact], list[str]]:
    """The terms still standing among facts in force, and a note for each removing document."""
    removals = [f for f in facts if f.action != FactAction.ADD and f.authoritative]
    live = [
        f
        for f in facts
        if f.action != FactAction.DELETE
        and not any(
            r.doc_id != f.doc_id and _document_date(f) < _document_date(r) for r in removals
        )
    ]
    label = fact_type.value.replace("_", " ")
    notes = [
        f"{r.doc_id} removed earlier {label} terms as of {r.effective_from or _document_date(r)}."
        for r in sorted(removals, key=_rank)
    ]
    return live, list(dict.fromkeys(notes))


def _ending_removal(candidates: list[Fact], eligible: list[Fact], as_of: date) -> Fact | None:
    """The latest removal in force, unless a term was granted again after it (and has lapsed)."""
    removals = [f for f in candidates if f.action != FactAction.ADD and f.authoritative]
    if not removals:
        return None
    latest = max(removals, key=_document_date)
    granted_again = any(
        f.action == FactAction.ADD and _document_date(latest) < _document_date(f) <= as_of
        for f in eligible
    )
    return None if granted_again else latest


def _eligible(facts: Iterable[Fact], fact_type: FactType) -> list[Fact]:
    """Facts allowed to answer at all, judged over the whole lease rather than one date."""
    pool = [f for f in facts if f.type == fact_type]
    if fact_type == FactType.MONTHLY_BASE_RENT:
        return [f for f in pool if f.authoritative and float(f.value) != 0]
    return [f for f in pool if f.authoritative] or pool


def _rent_coverage(periods: list[Fact], as_of: date) -> str | None:
    """Where a date with no rent lies among the lease's rent periods.

    "gap": among documents signed by then, one period ended before the date and another starts
    after it, so the date is inside the term with rent priced on both sides. "outside": anything
    else, before the first or after the last period known by then. None: the lease states no
    rent periods at all.
    """
    if not periods:
        return None
    known = [f for f in periods if f.signed_date is None or f.signed_date <= as_of]
    earlier = any(f.effective_to is not None and f.effective_to < as_of for f in known)
    later = any(f.effective_from is not None and f.effective_from > as_of for f in known)
    return "gap" if earlier and later else "outside"


def _same_value(a: Fact, b: Fact) -> bool:
    if isinstance(a.value, (int, float)) and isinstance(b.value, (int, float)):
        return abs(float(a.value) - float(b.value)) < 0.005
    return str(a.value).strip().lower() == str(b.value).strip().lower()


def same_start_values(facts: Iterable[Fact]) -> list[tuple[FactType, date | None, list[Fact]]]:
    """Where `facts` (of one document) give a single-valued term two different values that the
    resolver treats as starting on the same date: (term, that date, one fact per value)."""
    groups: dict[tuple[FactType, date | None, date | None], list[Fact]] = {}
    for fact in facts:
        if fact.type not in MULTI_VALUED:
            groups.setdefault((fact.type, _starts(fact), fact.signed_date), []).append(fact)
    found = []
    for (fact_type, start, _), group in groups.items():
        values: list[Fact] = []
        for fact in sorted(group, key=lambda f: f.span.char_start):
            if not any(_same_value(fact, other) for other in values):
                values.append(fact)
        if len(values) > 1:
            found.append((fact_type, start, values))
    return sorted(found, key=lambda x: (x[0].value, x[1] or date.min))


def resolve(facts: Iterable[Fact], fact_type: FactType, as_of: date) -> Resolution:
    eligible = _eligible(facts, fact_type)
    candidates = [f for f in eligible if _in_force(f, as_of)]
    if not candidates:
        is_rent = fact_type == FactType.MONTHLY_BASE_RENT
        coverage = _rent_coverage(eligible, as_of) if is_rent else None
        return Resolution(status="not_found", rent_coverage=coverage)

    if fact_type in MULTI_VALUED:
        live, notes = _apply_removals(candidates, fact_type)
        ended = [f for f in candidates if f.action != FactAction.DELETE and f not in live]
        if live:
            return Resolution(
                status="answered", facts=sorted(live, key=_rank), notes=notes, superseded=ended
            )
        removed_by = _ending_removal(candidates, eligible, as_of)
        return Resolution(status="not_found", notes=notes, removed_by=removed_by, superseded=ended)

    top_rank = max(_rank(f) for f in candidates)
    top = [f for f in candidates if _rank(f) == top_rank]
    winner = top[0]
    notes: list[str] = []

    disagree = any(not _same_value(winner, other) for other in top[1:])
    one_document = len({f.doc_id for f in top}) == 1
    if disagree and one_document and fact_type in _NO_TIE_BREAK:
        label = fact_type.value.replace("_", " ")
        return Resolution(
            status="conflicting",
            facts=[],
            alternatives=top,
            reason=MULTIPLE_VALUES_SAME_DOCUMENT,
            notes=[
                f"{MULTIPLE_VALUES_SAME_DOCUMENT}: {top[0].doc_id} states more than one {label} "
                f"that applies from {_starts(top[0])}: " + "; ".join(str(f.value) for f in top)
            ],
        )
    if disagree and one_document:
        winner = min(top, key=_clarity)
        notes.append("document states more than one value; used the clearest mention")
    elif disagree:
        return Resolution(
            status="conflicting",
            facts=[],
            alternatives=top,
            notes=[
                "Documents of equal standing give different values: "
                + "; ".join(f"{f.doc_id}={f.value}" for f in top)
            ],
        )

    if fact_type == FactType.EXPIRATION_DATE:
        expires = coerce_date(winner.value)
        if expires is not None and expires < as_of:
            notes.append(
                f"The lease term has passed: it expired on {expires.isoformat()}, "
                "the latest expiration the documents state."
            )

    if winner.effective_inferred and fact_type != FactType.EXPIRATION_DATE:
        notes.append(
            f"Effective date of this value was not stated in {winner.doc_id}; "
            "the document's own date was used."
        )
    superseded = [
        f
        for f in candidates
        if f is not winner and _rank(f) < top_rank and not _same_value(f, winner)
    ]
    if superseded:
        notes.append(
            "Supersedes earlier value(s) from "
            + ", ".join(sorted({f.doc_id for f in superseded}))
            + "."
        )
    return Resolution(status="answered", facts=[winner], notes=notes, superseded=superseded)
