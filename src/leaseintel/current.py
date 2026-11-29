"""A lease's headline terms on one day, for the lease overview. Read only; no LLM.

The resolver decides, as for a question; a value is returned only with a quote that verifies.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from pydantic import BaseModel

from leaseintel.agent import compose
from leaseintel.asof.resolver import Resolution, resolve
from leaseintel.domain.models import Fact, FactType, Source, coerce_date
from leaseintel.graph.store import GraphStore
from leaseintel.util.text import display_clean, locate_quote

OVERVIEW_TYPES = (
    FactType.MONTHLY_BASE_RENT,
    FactType.PREMISES_AREA_SQFT,
    FactType.EXPIRATION_DATE,
)


class CurrentValue(BaseModel):
    type: FactType
    status: str  # answered | not_found | conflicting
    text: str | None = None  # the formatted value, only when answered
    note: str = ""  # why there is no value
    sources: list[Source] = []


class CurrentValues(BaseModel):
    lease_id: str
    as_of: date
    term_ended: bool  # the latest stated expiration is before `as_of`
    values: list[CurrentValue]


def _verified(facts: list[Fact], load_text: Callable[[str], str]) -> list[Source]:
    out: list[Source] = []
    for source in compose.sources_for(facts):
        try:
            span = locate_quote(load_text(source.doc_id), source.quote)
        except FileNotFoundError:
            span = None
        if span is not None:
            out.append(source.model_copy(update={"char_start": span[0], "char_end": span[1]}))
    return out


def _value(
    ftype: FactType, res: Resolution, as_of: date, load_text: Callable[[str], str]
) -> CurrentValue:
    if res.status == "answered":
        sources = _verified(res.facts, load_text)
        if not sources:  # no verified quote, no fact
            return CurrentValue(
                type=ftype, status="not_found", note="The citation failed verification."
            )
        text = compose.headline({ftype: res.facts}, as_of)
        return CurrentValue(type=ftype, status="answered", text=text, sources=sources)
    if res.status == "conflicting":
        return CurrentValue(
            type=ftype,
            status="conflicting",
            note="; ".join(res.notes),
            sources=_verified(res.alternatives, load_text),
        )
    note = compose.missing_sentence(ftype, as_of, False, res.rent_coverage)
    return CurrentValue(type=ftype, status="not_found", note=note)


async def build_current_values(
    graph: GraphStore, lease_id: str, as_of: date, load_text: Callable[[str], str]
) -> CurrentValues:
    facts = await graph.facts(lease_id, list(OVERVIEW_TYPES))
    resolutions = {t: resolve(facts, t, as_of) for t in OVERVIEW_TYPES}
    expiry = resolutions[FactType.EXPIRATION_DATE]
    ends = coerce_date(expiry.facts[0].value) if expiry.status == "answered" else None
    values = [_value(t, r, as_of, load_text) for t, r in resolutions.items()]
    result = CurrentValues(
        lease_id=lease_id,
        as_of=as_of,
        term_ended=ends is not None and ends < as_of,
        values=values,
    )
    return CurrentValues.model_validate(display_clean(result.model_dump()))
