"""Answer composition: deterministic drafts; an optional, checked LLM rephrasing."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from leaseintel.domain.models import (
    MULTI_VALUED,
    VALUE_KEYS,
    DocType,
    DocumentProfile,
    Fact,
    FactRef,
    FactType,
    Lease,
    Source,
)
from leaseintel.llm.client import LLM
from leaseintel.util.text import readable_quote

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


PLURALS: dict[FactType, str] = {
    FactType.RENEWAL_OPTION: "renewal / extension options",
    FactType.TERMINATION_RIGHT: "termination rights",
    FactType.EXPANSION_OPTION: "expansion options",
    FactType.IMPROVEMENT_ALLOWANCE: "improvement allowances",
}
_MONEY = (FactType.MONTHLY_BASE_RENT, FactType.SECURITY_DEPOSIT, FactType.IMPROVEMENT_ALLOWANCE)
# "..., a Delaware corporation" is how a filing introduces a party, not part of its name.
_ENTITY_SUFFIX = re.compile(
    r",\s*an?\s+[A-Za-z ]*?\b(?:corporation|company|partnership)\s*$", re.IGNORECASE
)


def fmt_date(d: date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _plain_number(value: Any) -> str:
    """1,220 or 0, never 0.0; a real fraction is kept."""
    number = float(value)
    return f"{number:,.0f}" if number.is_integer() else f"{number:,}"


def _value_text(ftype: FactType, value: Any) -> str:
    if ftype in _MONEY:
        return f"${float(value):,.2f}"
    if ftype == FactType.PREMISES_AREA_SQFT:
        return f"{_plain_number(value)} sq ft"
    if ftype == FactType.PARKING_SPACES:
        return f"{_plain_number(value)} space{'' if float(value) == 1 else 's'}"
    if ftype in (FactType.COMMENCEMENT_DATE, FactType.EXPIRATION_DATE):
        return fmt_date(date.fromisoformat(str(value)))
    if ftype == FactType.TENANT_SHARE_PCT:
        return f"{float(value):g}%"
    return str(value)


def _sentence(text: str) -> str:
    """Capitalised, with one final full stop. Punctuation is added outside any quotation."""
    text = text.strip()
    if not text.rstrip("\u201d\"')").endswith((".", "!", "?")):
        text += "."
    return text[:1].upper() + text[1:]


def _term_text(fact: Fact) -> tuple[str, bool]:
    """(text, is_quote): only a value that is the cited quote is shown in quotation marks."""
    value = readable_quote(str(fact.value))
    if value == readable_quote(fact.span.quote):
        return f"\u201c{value}\u201d", True
    return value, False


def _several(ftype: FactType, facts: list[Fact], when: str) -> str:
    label = LABELS[ftype]
    if ftype in _MONEY:
        if len(facts) == 1:
            return _sentence(f"{when}the {label} was {_value_text(ftype, facts[0].value)}")
        items = [f"{_value_text(ftype, f.value)} ({f.doc_id})" for f in facts]
        listed = f"{', '.join(items[:-1])} and {items[-1]}"
        return _sentence(f"{when}there were {len(facts)} {PLURALS[ftype]}: {listed}")
    terms = [_term_text(f) for f in facts]
    if len(facts) == 1:
        text, quoted = terms[0]
        return _sentence(f"{when}the {label}{' reads' if quoted else ''}: {text}")
    numbered = " ".join(
        f"({n}) {f.doc_id}: {text if quoted else _sentence(text)}"
        for n, (f, (text, quoted)) in enumerate(zip(facts, terms, strict=True), 1)
    )
    return _sentence(f"{when}there were {len(facts)} {PLURALS[ftype]}. {numbered}")


def draft_sentence(ftype: FactType, facts: list[Fact], as_of: date | None) -> str:
    when = f"As of {fmt_date(as_of)}, " if as_of else ""
    if ftype in MULTI_VALUED:
        return _several(ftype, facts, when)
    if ftype == FactType.EXPIRATION_DATE and as_of:
        expires = date.fromisoformat(str(facts[0].value))
        if expires < as_of:  # "as of <today> the date was <past date>" hides that it is over
            return f"The lease expired on {fmt_date(expires)} (its term has ended)."
    return _sentence(f"{when}the {LABELS[ftype]} was {_value_text(ftype, facts[0].value)}")


def _headline_value(ftype: FactType, facts: list[Fact], as_of: date) -> str:
    if len(facts) > 1:
        return f"{len(facts)} {PLURALS.get(ftype, LABELS[ftype] + ' values')}"
    if ftype in MULTI_VALUED and ftype not in _MONEY:
        return f"1 {LABELS[ftype]}"  # the wording itself is in the answer and its source
    text = readable_quote(_value_text(ftype, facts[0].value))
    if ftype == FactType.MONTHLY_BASE_RENT:
        return f"{text} / month"
    if ftype == FactType.EXPIRATION_DATE and date.fromisoformat(str(facts[0].value)) < as_of:
        return f"{text} (expired)"
    return text


def headline(answered: dict[FactType, list[Fact]], as_of: date) -> str | None:
    """The value alone. With several terms, each is labelled."""
    parts = [(t, _headline_value(t, facts, as_of)) for t, facts in answered.items()]
    if len(parts) == 1:
        return parts[0][1]
    return " \u00b7 ".join(f"{LABELS[t].capitalize()}: {text}" for t, text in parts) or None


def fact_refs(facts: list[Fact]) -> list[FactRef]:
    seen: set[tuple[str, str, int, int]] = set()
    out: list[FactRef] = []
    for f in facts:
        key = (f.type.value, f.doc_id, f.span.char_start, f.span.char_end)
        if key not in seen:
            seen.add(key)
            out.append(
                FactRef(
                    type=f.type,
                    value=f.value,
                    doc_id=f.doc_id,
                    signed_date=f.signed_date,
                    effective_from=f.effective_from,
                    effective_to=f.effective_to,
                    quote=f.span.quote,
                )
            )
    return out


def _party(name: str, known: list[str]) -> str:
    """The name without its entity description, in mixed case if the lease spells it that way."""
    short = _ENTITY_SUFFIX.sub("", name).strip()
    for other in known:
        candidate = _ENTITY_SUFFIX.sub("", other).strip()
        if candidate.casefold() == short.casefold() and not candidate.isupper():
            return candidate
    return short


def lease_lead(lease: Lease, documents: list[DocumentProfile], as_of: date) -> str:
    """ "For <tenant> at <premises>: ", as the latest lease document signed by `as_of` names them.

    Before the first one, the earliest is used. This identifies the lease; it comes from the
    document profiles and is not a cited fact.
    """
    texts = [
        d
        for d in documents
        if d.doc_type in (DocType.ORIGINAL_LEASE, DocType.AMENDMENT) and not d.duplicate_of
    ] or documents
    ordered = sorted(texts, key=lambda d: (d.signed_date or date.min, d.doc_id))
    signed = [d for d in ordered if (d.signed_date or date.min) <= as_of]
    newest_first = [*reversed(signed), *ordered[len(signed) :]]
    tenant = next((d.tenant for d in newest_first if d.tenant), None)
    premises = next((d.premises for d in newest_first if d.premises), None)
    tenant = _party(tenant, lease.tenant_names) if tenant else None
    if premises:
        premises = re.sub(r"\s*\([^)]*\)", "", premises).strip(" .")  # drop suite lists
    if tenant and premises:
        return f"For {tenant} at {premises}: "
    if tenant:
        return f"For {tenant} (lease {lease.id}): "
    if premises:
        return f"For the lease at {premises}: "
    return f"For lease {lease.id}: "


def removed_sentence(ftype: FactType, removal: Fact, as_of: date) -> str:
    removed_on = removal.effective_from or removal.signed_date
    when = f" on {fmt_date(removed_on)}" if removed_on else ""
    return (
        f"No such term ({LABELS[ftype]}) applies as of {fmt_date(as_of)}: "
        f"{removal.doc_id} removed it{when}."
    )


def same_document_sentence(ftype: FactType, facts: list[Fact], as_of: date) -> str:
    """One document states several values: all are listed and none is chosen."""
    said = [_value_text(ftype, f.value) for f in facts]
    listed = f"{'; '.join(said[:-1])} and {said[-1]}"
    return (
        f"{facts[0].doc_id} states more than one {LABELS[ftype]}: {listed}. "
        f"The code cannot tell which applies on {fmt_date(as_of)}."
    )


NO_DOCUMENT_FROM_PERIOD = "No document from that period is in the provided filings."


def missing_sentence(
    ftype: FactType, as_of: date, date_from_question: bool, rent_coverage: str | None
) -> str:
    """No fact of this type applies on `as_of`.

    For rent, silence about an amount is not silence about rent. Between two rent periods
    (`rent_coverage` "gap") the lease may waive or abate it, which is not modelled; outside the
    periods ("outside") that would be speculation, so only the lack of coverage is stated.
    """
    if ftype == FactType.MONTHLY_BASE_RENT:
        if rent_coverage == "outside":
            return (
                f"No base rent is stated for {fmt_date(as_of)} because it is outside the periods "
                "the documents cover."
            )
        missing = f"No base rent amount is stated for {fmt_date(as_of)} in the provided documents"
        if rent_coverage == "gap":
            return f"{missing}; the lease may waive or abate rent."
        return f"{missing}."
    when = f" as of {fmt_date(as_of)}" if date_from_question else ""
    return f"The provided documents do not state the {LABELS[ftype]}{when}."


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
                    signed_date=f.signed_date,
                )
            )
    return out


def key_for(ftype: FactType) -> str:
    return VALUE_KEYS[ftype]


# --- optional LLM polish (off unless LLM_POLISH=true) ----------------------

POLISH_SYSTEM = """Rewrite the DRAFT answer for a non-lawyer in at most 3 short sentences.
Use ONLY the draft and the evidence quotes. Keep every number, date and name of the draft.
Do not add facts. Return JSON: {"answer": "..."}"""

_MONTH_NAMES = (
    "January February March April May June July August September October November December"
).split()
_MONTH = "(?:" + "|".join(f"{m}|{m[:3]}\\.?" for m in _MONTH_NAMES) + ")"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = re.compile(
    rf"\b(?P<m1>{_MONTH})\s+(?P<d1>{_DAY})\b(?:\s*,?\s*(?P<y1>\d{{4}}))?"
    rf"|\b(?P<d2>{_DAY})\s+(?:day\s+of\s+)?(?P<m2>{_MONTH})(?:\s*,?\s*(?P<y2>\d{{4}}))?"
    rf"|\b(?P<m3>{_MONTH})\s*,?\s*(?P<y3>\d{{4}})\b"
    r"|\b(?P<m4>\d{1,2})/(?P<d4>\d{1,2})/(?P<y4>\d{4}|\d{2})\b"
    r"|\b(?P<y5>\d{4})-(?P<m5>\d{2})-(?P<d5>\d{2})\b"
)
_NUMBER = re.compile(
    r"(?P<money>(?:\$|USD)\s*)?(?P<n>\d+(?:,\d{3})*(?:\.\d+)?)(?P<unit>\s*dollars)?"
)
_NUMBER_WORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety "
    "hundred thousand million billion half double twice triple".split()
)
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
# Capitalised only because they start a sentence. No names, and no negations.
_FUNCTION_WORDS = frozenset(
    "a an the this that these those it its as on in at of for to from by with and there here "
    "they their you your under".split()
)

_Day = tuple[int | None, int | None, int | None]  # year, month, day


@dataclass(frozen=True)
class _Claims:
    """What a piece of text asserts that can be checked word for word."""

    dates: frozenset[_Day]
    numbers: frozenset[float]
    money: frozenset[float]
    number_words: frozenset[str]
    names: frozenset[str]  # capitalised words, lower-cased
    words: frozenset[str]  # all words, lower-cased


def _date_of(match: re.Match[str]) -> _Day:
    parts = {k[0]: v for k, v in match.groupdict().items() if v is not None}
    month = parts["m"]
    if month.isdigit():
        month_no = int(month)
    else:
        month_no = next(i for i, m in enumerate(_MONTH_NAMES, 1) if m.startswith(month[:3]))
    year = int(parts["y"]) if "y" in parts else None
    if year is not None and year < 100:
        year += 2000 if year < 70 else 1900
    day = int(re.sub(r"\D", "", parts["d"])) if "d" in parts else None
    return (year, month_no, day)


def _claims(text: str) -> _Claims:
    text = readable_quote(text)
    dates = frozenset(_date_of(m) for m in _DATE.finditer(text))
    rest = _DATE.sub(" ", text)  # digits and month names of dates are judged as dates
    numbers, money = set(), set()
    for m in _NUMBER.finditer(rest):
        value = float(m["n"].replace(",", ""))
        numbers.add(value)
        if m["money"] or m["unit"]:
            money.add(value)
    words = [re.sub(r"['’]s$", "", w) for w in _WORD.findall(rest)]
    lower = frozenset(w.lower() for w in words)
    return _Claims(
        dates=dates,
        numbers=frozenset(numbers),
        money=frozenset(money),
        number_words=lower & _NUMBER_WORDS,
        names=frozenset(w.lower() for w in words if w[0].isupper()) - _FUNCTION_WORDS,
        words=lower,
    )


def _same_day(said: _Day, source: _Day) -> bool:
    """`said` may be less precise than `source` (no year, or no day), never different."""
    return all(a is None or a == b for a, b in zip(said, source, strict=True))


def is_supported(text: str, draft: str, quotes: list[str]) -> bool:
    """True if a rewrite keeps the draft's values and adds none of its own.

    Every number, date, money amount, spelled number and capitalised word in `text` must be in the
    draft or the cited quotes, and all of the draft's must still be in `text`. This compares
    words, not meaning: it cannot catch a negation or a claim made only of ordinary words.
    """
    new, base = _claims(text), _claims(draft)
    source = _claims(" ".join([draft, *quotes]))
    kept = (
        base.dates <= new.dates
        and base.numbers <= new.numbers
        and base.money <= new.money
        and base.names <= new.words
    )
    added = (
        any(not any(_same_day(d, s) for s in source.dates) for d in new.dates)
        or not new.numbers <= source.numbers
        or not new.money <= source.money
        or not new.number_words <= source.words
        or not new.names <= source.words
    )
    return kept and not added


async def polish(llm: LLM | None, *, draft: str, quotes: list[str], timeout_s: float = 20.0) -> str:
    """Rephrase the draft, or return it unchanged. The user's question is never sent."""
    if llm is None:
        return draft
    try:
        async with asyncio.timeout(timeout_s):
            data = await llm.complete_json(
                system=POLISH_SYSTEM,
                user=f"DRAFT: {draft}\nEVIDENCE:\n" + "\n".join(f"- {q}" for q in quotes),
            )
        text = str(data.get("answer") or "").strip()
        return text if text and is_supported(text, draft, quotes) else draft
    except Exception as exc:  # noqa: BLE001 - polish must never break an answer
        log.info("polish skipped: %s", exc)
        return draft
