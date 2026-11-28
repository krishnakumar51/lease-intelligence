"""Answer composition: deterministic drafts, optional LLM polish with a numeric safety check."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from typing import Any

from leaseintel.domain.models import MULTI_VALUED, VALUE_KEYS, Fact, FactType, Source
from leaseintel.llm.client import LLM

log = logging.getLogger(__name__)

LABELS: dict[FactType, str] = {
    FactType.LANDLORD: "landlord",
    FactType.TENANT: "tenant",
    FactType.PREMISES_ADDRESS: "premises address",
    FactType.PREMISES_AREA_SQFT: "rentable area",
    FactType.COMMENCEMENT_DATE: "commencement date",
    FactType.EXPIRATION_DATE: "expiration date",
    FactType.MONTHLY_BASE_RENT: "monthly base rent",
    FactType.SECURITY_DEPOSIT: "security deposit",
    FactType.TENANT_SHARE_PCT: "tenant's share",
    FactType.PARKING_SPACES: "parking allocation",
    FactType.RENEWAL_OPTION: "renewal / extension option",
    FactType.TERMINATION_RIGHT: "termination right",
    FactType.EXPANSION_OPTION: "expansion option",
    FactType.IMPROVEMENT_ALLOWANCE: "improvement allowance",
}


def fmt_date(d: date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _value_text(ftype: FactType, value: Any) -> str:
    if ftype in (
        FactType.MONTHLY_BASE_RENT,
        FactType.SECURITY_DEPOSIT,
        FactType.IMPROVEMENT_ALLOWANCE,
    ):
        return f"${float(value):,.2f}"
    if ftype == FactType.PREMISES_AREA_SQFT:
        return f"about {float(value):,.0f} rentable sq ft"
    if ftype in (FactType.COMMENCEMENT_DATE, FactType.EXPIRATION_DATE):
        return fmt_date(date.fromisoformat(str(value)))
    if ftype == FactType.TENANT_SHARE_PCT:
        return f"{float(value):g}%"
    return str(value)


def draft_sentence(ftype: FactType, facts: list[Fact], as_of: date | None) -> str:
    when = f"As of {fmt_date(as_of)}, the" if as_of else "The"
    label = LABELS[ftype]
    if ftype in MULTI_VALUED:
        items = "; ".join(_value_text(ftype, f.value) for f in facts)
        return f"{when} {label}(s): {items}."
    return f"{when} {label} was {_value_text(ftype, facts[0].value)}."


def values_for(ftype: FactType, facts: list[Fact]) -> Any:
    if ftype in MULTI_VALUED:
        return [f.value for f in facts]
    return facts[0].value


def sources_for(facts: list[Fact]) -> list[Source]:
    seen: set[tuple[str, int, int]] = set()
    out: list[Source] = []
    for f in facts:
        key = (f.doc_id, f.span.char_start, f.span.char_end)
        if key not in seen:
            seen.add(key)
            out.append(
                Source(
                    doc_id=f.doc_id,
                    quote=f.span.quote,
                    location=f.span.location,
                    char_start=f.span.char_start,
                    char_end=f.span.char_end,
                )
            )
    return out


def key_for(ftype: FactType) -> str:
    return VALUE_KEYS[ftype]


# --- optional LLM polish ---------------------------------------------------

POLISH_SYSTEM = """Rewrite the DRAFT answer for a non-lawyer in at most 3 short sentences.
Use ONLY the draft and the evidence quotes. Keep every number and date exactly as in the draft.
Do not add facts. Return JSON: {"answer": "..."}"""


def preserves_values(text: str, draft: str) -> bool:
    """Every number / date that appears in the draft must appear in the polished text."""
    tokens = re.findall(r"\$?\d[\d,]*\.?\d*|[A-Z][a-z]+ \d{1,2}, \d{4}", draft)
    return all(t.rstrip(".,") in text for t in tokens)


async def polish(
    llm: LLM | None, *, question: str, draft: str, quotes: list[str], timeout_s: float = 20.0
) -> str:
    if llm is None:
        return draft
    try:
        async with asyncio.timeout(timeout_s):
            data = await llm.complete_json(
                system=POLISH_SYSTEM,
                user=f"QUESTION: {question}\nDRAFT: {draft}\nEVIDENCE:\n"
                + "\n".join(f"- {q}" for q in quotes),
            )
        text = str(data.get("answer") or "").strip()
        return text if text and preserves_values(text, draft) else draft
    except Exception as exc:  # noqa: BLE001 - polish must never break an answer
        log.info("polish skipped: %s", exc)
        return draft
