"""Question understanding: which facts are asked for, and which lease is meant.

Deterministic first (fast, testable, free); the LLM is only a fallback for odd phrasing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from leaseintel.domain.models import FactType, Lease
from leaseintel.util.dates import AMBIGUOUS, ANY_DATE, IMPOSSIBLE, DateMention, find_dates

# Order matters only for readability; all matching types are returned.
FACT_KEYWORDS: list[tuple[FactType, re.Pattern[str]]] = [
    (
        FactType.MONTHLY_BASE_RENT,
        # "rents" only after a word that makes it a noun: "who rents the premises?" asks no rent
        re.compile(r"\b(rent|rentals?|(base|monthly|annual|the|what|past|stated)\s+rents)\b", re.I),
    ),
    (
        FactType.EXPIRATION_DATE,
        re.compile(r"\b(expir\w*|end dates?|term ends?|lease ends?|when does .* end)\b", re.I),
    ),
    (FactType.COMMENCEMENT_DATE, re.compile(r"\b(commence\w*|start dates?|begin\w*)\b", re.I)),
    (
        FactType.PREMISES_AREA_SQFT,
        re.compile(
            r"\b(square f\w+|sq\.? ?ft|rentable areas?|usable areas?|sizes?|how (big|large))\b",
            re.I,
        ),
    ),
    (FactType.SECURITY_DEPOSIT, re.compile(r"\b(security deposits?|deposits?)\b", re.I)),
    (FactType.LANDLORD, re.compile(r"\b(landlords?|lessors?)\b", re.I)),
    (FactType.TENANT, re.compile(r"\b(tenants?|lessees?)\b", re.I)),
    (
        FactType.RENEWAL_OPTION,
        re.compile(
            r"\b(renew\w*|extend|extensions? options?|(options?|rights?) to extend)\b", re.I
        ),
    ),
    (FactType.TERMINATION_RIGHT, re.compile(r"\b(terminat\w*|cancel\w*|early outs?)\b", re.I)),
    (
        FactType.EXPANSION_OPTION,
        re.compile(r"\b(expansions?|expands?|rights? of first)\b", re.I),
    ),
    (
        FactType.TENANT_SHARE_PCT,
        re.compile(
            r"\b(tenant(['’]s|s['’]|s)? shares?|pro[ -]rata( shares?)?|proportionate shares?)\b",
            re.I,
        ),
    ),
    (FactType.PARKING_SPACES, re.compile(r"\b(parking|stalls?)\b", re.I)),
    (
        FactType.IMPROVEMENT_ALLOWANCE,
        re.compile(r"\b(improvement allowances?|allowances?|tenant improvements?)\b", re.I),
    ),
    (FactType.PREMISES_ADDRESS, re.compile(r"\b(address(es)?|where (is|are)|located)\b", re.I)),
]

_STOP = frozenset(
    """the and was were what when who which does did under for from with that this have has are is
    its their lease leased leases original amended amendment monthly base rent rentable area premises
    due expire expiration option term date address square feet foot rentable usable deposit pay paid
    how much many whose where about as of in at on to a an by be it per their there any can will
    pay landlord tenant security size""".split()
)


_TENANT_WORD = re.compile(r"\b(?:tenant|lessee)s?\b", re.I)
_T = r"(?:tenant|lessee)s?\b(?!['’]|\s+(?:improvement|share|responsible))"
_ASKS_WHO_TENANT = re.compile(
    r"\bwho(?:\s+(?:is|was|are|were)|['’]s)\s+(?:the\s+|a\s+)?"
    r"(?:(?:\w+['’]s|current|original|named|new|first|landlord\s+and(?:\s+the)?)\s+){0,3}"
    + _T
    + r"|\bwho\s+(?:is|was|are|were)\s+the\s+landlord\s+and\s+(?:the\s+)?"
    + _T
    + r"|\b(?:name|identity)\s+of\s+(?:the\s+)?"
    + _T
    + r"|\b(?:tenant|lessee)['’]s\s+(?:legal\s+)?name\b"
    + r"|\b(?:what|which)\s+(?:company|entity|business|party|firm|organization)\s+"
    r"(?:is|was|are|were)\s+(?:the\s+)?"
    + _T
    + r"|\bwhich\s+(?:tenant|lessee)\s+(?:is|was|occupies|occupied|leases|leased|rents|rented)\b"
    + r"|\b(?:name|identify)\s+the\s+"
    + _T
    + r"|\bwhat\s+(?:is|was)\s+the\s+(?:tenant|lessee)\s*(?:\?|$)",
    re.IGNORECASE,
)


def drop_unasked_tenant(question: str, types: list[FactType]) -> list[FactType]:
    """ "the tenant" usually names a party of the clause asked about, not the thing asked for."""
    if _TENANT_WORD.search(question) and not _ASKS_WHO_TENANT.search(question):
        return [t for t in types if t != FactType.TENANT]
    return types


# --- time phrases ----------------------------------------------------------------------------------

_ORDINALS = {
    word: n
    for n, word in enumerate(
        "first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1
    )
}
_AMENDMENT_REF = re.compile(
    r"\b(?P<rel>before|prior\s+to|after|following|once|at\s+the\s+time\s+of)\s+"
    r"(?:the\s+signing\s+of\s+)?(?:the\s+)?"
    r"(?:(?P<ord>" + "|".join(_ORDINALS) + r"|\d{1,2}(?:st|nd|rd|th))\s+amendment"
    r"(?:\s+to\s+(?:the\s+)?lease)?"
    r"|amendment\s+(?:no\.?\s*|number\s+|#\s*)?(?P<num>\d{1,2})\b)"
    r"(?:\s+(?:was\s+)?(?:signed|executed|made)\b)?"
    r"(?P<effect>\s+(?:(?:has\s+)?(?:took|takes|taken)\s+effect"
    r"|(?:became|becomes|was|is)\s+(?:effective|in\s+effect)))?",
    re.IGNORECASE,
)
# After a reference, these ask about another moment than the one the rules above give.
_EXPIRED_TAIL = re.compile(r"(?:['’]s)?(?:\s+\w+){0,2}\s+expired\b", re.IGNORECASE)
_EFFECT_TAIL = re.compile(
    r"(?:['’]s)?(?:\s+\w+){0,2}\s+(?:took\s+effect|takes\s+effect|became\s+effective|effective)\b",
    re.IGNORECASE,
)

_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_MONTH = rf"(?-i:{_MONTHS})"
# The words that put a date in front of the reader as the time asked about. They are part of the
# phrase quoted back for an inferred date ("in 2009").
_DATE_LEAD = re.compile(
    r"\b(?:(?:in\s+effect|effective|back)\s+)?(?:as\s+of|as\s+at|on|at|for|in|during)\s+"
    r"(?:the\s+)?$",
    re.IGNORECASE,
)
# A year standing alone is a date only right after one of these.
_YEAR_LEAD = re.compile(
    r"\b(?:(?:in\s+effect|effective|back)\s+)?(?:as\s+of|as\s+at|for|in|during)\s+"
    r"(?:the\s+year\s+)?$",
    re.IGNORECASE,
)
# A date after these is not the date asked about: it bounds a period, or only roughly names one.
_NOT_THAT_DAY = re.compile(
    r"\b(?:before|after|prior\s+to|following|preceding|since|until|till|through|by|between|from|to"
    r"|around|circa|early|late|mid|end\s+of|start\s+of|beginning\s+of|middle\s+of)"
    r"(?:\s+|-)(?:the\s+)?$",
    re.IGNORECASE,
)
# ... and not when the words describe an event of the lease ("expiring on", "signed in").
_EVENT_BEFORE_DATE = re.compile(
    r"\b(?:(?:expir\w*|end\w*|commenc\w*|begin\w*|start\w*|sign\w*|execut\w*|due|made|run\w*)"
    r"\s+(?:on|at|for)"
    r"|(?:expir\w*|end(?:s|ed|ing)?|commenc\w*|beg[au]n\w*|start\w*|sign\w*|execut\w*|made)"
    r"\s+(?:in|during))\s+$",
    re.IGNORECASE,
)
_NAMED = r"(?:(?-i:[A-Z]\w+)\s+){0,2}(?:lease|amendment|agreement|addendum)\b"
_WRITTEN = rf"(?:{ANY_DATE}|\b(?:19|20)\d{{2}})"
# A date or year that names a document ("dated ...", "the 1996 Sunnyvale lease") is not a time.
_DOCUMENT_DATE = re.compile(
    rf"\bdated\s+(?:as\s+of\s+)?{_WRITTEN}"
    rf"|(?<![\d/$,.-]){_WRITTEN}\s+(?={_NAMED})"
    rf"|\b(?:lease|amendment|agreement|addendum)\s+of\s+{_WRITTEN}",
    re.IGNORECASE,
)
_BARE_YEAR = re.compile(
    r"(?<![$\d,./-])\b(?:19|20)\d{2}\b(?![,.]?\d)(?!\s*(?:square|sq\b|rsf|dollars|spaces))",
    re.IGNORECASE,
)
# "before", "after" and the like say when only if what follows is a point in time. "Before the end
# of the term" or "after an event of default" describe a clause and are answered normally.
_RELATIVE = r"(?:before|after|prior\s+to|following|preceding|since|until|during|between|once)"
_TIED_TO = (
    # an amendment
    r"(?:[\w'’-]+\s+){0,3}?amendments?\b",
    # a date, a month or a year
    rf"(?:the\s+)?(?:{ANY_DATE}|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}|(?-i:{_MONTH})\b"
    r"|(?:19|20)\d{2}\b)",
    # a named event
    r"(?:(?:the|its|their|that|this)\s+)?(?:[\w'’-]+\s+){0,2}?"
    r"(?:signing|execution|commencement|reduction|expansion(?!\s+(?:option|right|space))"
    r"|extension(?!\s+option)|merger|acquisition|sale|name\s+change|move(?:-in)?)\b",
    # something that already happened: "before the lease was signed", "after NVE moved in"
    r"(?:[\w'’-]+\s+){0,6}?(?:(?:was|were|had\s+been|got)\s+\w+(?:ed|en)\b"
    r"|(?:signed|executed|renewed|moved|merged|relocated|vacated|expired|ended|began|started"
    r"|commenced|took\s+(?:effect|over|possession))\b)",
    # a past-tense change, unless a noun follows: "before it downsized?", but not "the reduced rent"
    r"(?:[\w'’-]+\s+){0,6}?(?:changed|downsized|reduced|expanded|extended|amended|assigned|sold"
    r"|acquired|renamed|increased|decreased)\b(?=\s*(?:[?.,;!]|$)|\s+(?:to|from|in|at|into|its|their|the)\b)",
    r"(?:(?:the|a)\s+)?(?:[\w'’-]+\s+)?(?:relocation|renovation|downsizing|pandemic)\b",
    # a change of an amount: "after the rent increase"
    r"(?:(?:the|its|their|that|this|a|an)\s+)?(?:[\w'’-]+\s+){0,2}?"
    r"(?:increase|decrease|hike|escalation|step[- ]?up)s?\b(?!\s+(?:in|of)\s+(?!(?:19|20)\d))",
    # a numbered stretch of the term: "during the first year", "after the fifth year"
    r"(?:the\s+)?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last|final"
    r"|initial|\d+(?:st|nd|rd|th))\s+(?:\w+\s+)?(?:year|month)s?\b",
)
_TIME_PHRASE = re.compile(
    rf"\b{_RELATIVE}\s+(?:{'|'.join(_TIED_TO)})"
    r"|\b(?:originally|initially|previously|formerly|earlier|back\s+then|afterwards?|subsequently)\b"
    r"|\bat\s+(?:first|signing|commencement|inception)\b"
    r"|\bat\s+(?:that|the)\s+(?:time|start|beginning|outset)\b"
    # only before lease words: "ignore previous instructions" is not a time
    r"|\b(?:previous|prior|former)\s+(?:landlord|lessor|tenant|lessee|owner|rent|term|lease|"
    r"amendment|address|expiration|deposit|option|premises)\b"
    r"|\b(?:last|next|past|coming)\s+(?:year|month|quarter|week|decade)\b"
    r"|\b(?:years?|months?)\s+(?:ago|later|earlier)\b"
    r"|\b(?:first|second|third|fourth|fifth|final|last)\s+(?:year|month)\s+of\b"
    r"|\bwhen\s+(?:the|it|they)\b[^?.]{0,60}?\b(?:signed|executed|began|started|commenced|ended)\b"
    r"|\b(?:in|during|as\s+of|by|around|circa|for|back\s+in)\s+(?:19|20)\d{2}\b"
    rf"|\b(?:in|on|as\s+of|by|around|for)\s+{_MONTH}(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?(?:,?\s*\d{{4}})?"
    rf"|\b{ANY_DATE}",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TimeReference:
    """A phrase saying when. With neither `ordinal` nor `day`, it cannot be turned into a date."""

    phrase: str
    relation: str | None = None  # before | after | at, for an amendment
    ordinal: int | None = None
    day: date | None = None  # a date written out in the question
    inferred: bool = False  # the day was not written: only a month or a year was
    problem: str | None = None  # AMBIGUOUS (ask) | IMPOSSIBLE (no such day)


def _other_time(text: str) -> str | None:
    found = _TIME_PHRASE.search(text) or _BARE_YEAR.search(text)
    return found.group().strip() if found else None


def _amendment_reference(match: re.Match[str], question: str) -> TimeReference | None:
    first = match["rel"].lower().split()[0]
    relation = {"prior": "before", "at": "at", "following": "after", "once": "after"}.get(
        first, first
    )
    tail = question[match.end() :]
    if _EXPIRED_TAIL.match(tail):
        return None
    # "before it took effect" asks about the effective date, which only "after" takes into account
    if relation != "after" and (match["effect"] or _EFFECT_TAIL.match(tail)):
        return None
    word = (match["ord"] or match["num"]).lower()
    ordinal = _ORDINALS.get(word) or int(re.sub(r"\D", "", word))
    return TimeReference(match.group().strip(), relation, ordinal)


def _as_the_time_asked(
    text: str, start: int, end: int, lead: re.Pattern[str]
) -> tuple[int | None, bool]:
    """For the date at text[start:end]: where its leading words start, and whether the question
    asks about that very day (and says nothing else about time)."""
    before, after = text[:start], text[end:]
    found = lead.search(before)
    if _NOT_THAT_DAY.search(before) or _EVENT_BEFORE_DATE.search(before):
        return None, False
    head = before[: found.start()] if found else before
    alone = _other_time(head + " " + after) is None
    return (found.start() if found else None), alone


def _from_mention(rest: str, mention: DateMention) -> TimeReference | None:
    if mention.problem == IMPOSSIBLE:
        return TimeReference(mention.text, problem=IMPOSSIBLE)
    if mention.day is None:
        return None
    lead, asked = _as_the_time_asked(rest, mention.start, mention.end, _DATE_LEAD)
    if not asked:
        return None
    phrase = mention.text
    if mention.inferred and lead is not None:
        phrase = rest[lead : mention.end]
    return TimeReference(phrase, day=mention.day, inferred=mention.inferred)


def _from_year(rest: str) -> TimeReference | None:
    """A single "in 2009" and nothing else about time: the first day of that year."""
    years = list(_BARE_YEAR.finditer(rest))
    if len(years) != 1:
        return None
    year = years[0]
    lead, asked = _as_the_time_asked(rest, year.start(), year.end(), _YEAR_LEAD)
    if lead is None or not asked:
        return None
    day = date(int(year.group()), 1, 1)
    return TimeReference(rest[lead : year.end()], day=day, inferred=True)


def find_time_reference(question: str) -> TimeReference | None:
    """None if the question names no other time than the present.

    A date comes from a single reference to the Nth Amendment, or a single written date, month or
    year (see util/dates.py). Anything else, or two of them, comes back with neither a day nor an
    amendment: the caller then answers for today and says so, except for an ambiguous slash date,
    for which it asks.
    """
    amendments = list(_AMENDMENT_REF.finditer(question))
    rest = _DOCUMENT_DATE.sub(" ", _AMENDMENT_REF.sub(" ", question))
    written = find_dates(rest)
    for mention in written:
        if mention.problem == AMBIGUOUS:
            return TimeReference(mention.text, problem=AMBIGUOUS)
    if len(amendments) == 1 and not written and _other_time(rest) is None:
        reference = _amendment_reference(amendments[0], question)
        return reference or TimeReference(amendments[0].group().strip())
    if not amendments and len(written) == 1:
        read = _from_mention(rest, written[0])
        if read is not None:
            return read
        # quote the words that made it unusable together with the date: "before June 1, 2009"
        before = rest[: written[0].start]
        prefix = _NOT_THAT_DAY.search(before) or _EVENT_BEFORE_DATE.search(before)
        if prefix:
            return TimeReference(rest[prefix.start() : written[0].end].strip())
    if not amendments and not written:
        read = _from_year(rest)
        if read is not None:
            return read
    found = _other_time(rest)
    if found is None and written:
        found = written[0].text
    if found is None and amendments:
        found = amendments[0].group().strip()
    return TimeReference(found) if found else None


# "the original 1996 lease", "the original lease dated June 17, 1996"
_ORIGINAL_LEASE_YEAR = re.compile(
    rf"\boriginal\s+(?:{_MONTH}\s+(?:\d{{1,2}},?\s+)?)?(?P<a>(?:19|20)\d{{2}})\s+"
    r"(?:(?-i:[A-Z]\w+)\s+){0,2}lease\b"
    r"|\boriginal\s+lease\s+(?:of|from|dated(?:\s+as\s+of)?)\s+"
    rf"(?:{_MONTH}\s+(?:\d{{1,2}},?\s+)?|\d{{1,2}}\s+{_MONTH},?\s+)?(?P<b>(?:19|20)\d{{2}})\b",
    re.IGNORECASE,
)


def original_lease_year(question: str) -> int | None:
    """The year the question gives for "the original lease", if it gives one."""
    match = _ORIGINAL_LEASE_YEAR.search(question)
    return int(match["a"] or match["b"]) if match else None


# --- companies -------------------------------------------------------------------------------------

_NAME_NOISE = frozenset(
    "inc incorporated corporation corp company llc ltd limited partnership delaware minnesota "
    "california doing business the and".split()
)


def companies_named(question: str, leases: list[Lease]) -> list[str]:
    """One display name per tenant company (filer) whose own name the question mentions.

    Matches whole words only, so a misspelt company is not recognised.
    """
    names: dict[str, str] = {}
    words: dict[str, set[str]] = {}
    for lease in sorted(leases, key=lambda x: x.id):
        if not lease.tenant_names:
            continue
        key = lease.filer_cik or lease.id
        names.setdefault(key, min(lease.tenant_names, key=len))
        words.setdefault(key, set()).update(
            t
            for name in lease.tenant_names
            for t in re.findall(r"[a-z0-9]{3,}", name.lower())
            if t not in _NAME_NOISE
        )
    asked = set(re.findall(r"[a-z0-9]{3,}", question.lower()))
    found = []
    for key, own in words.items():
        others = set().union(*(w for k, w in words.items() if k != key))
        if asked & (own - others):
            found.append(names[key])
    return found


def detect_fact_types(question: str) -> list[FactType]:
    found: list[FactType] = []
    for ftype, pattern in FACT_KEYWORDS:
        if pattern.search(question) and ftype not in found:
            found.append(ftype)
    # "deposit" questions mention "rent"-free words rarely; keep the most specific intent.
    if FactType.SECURITY_DEPOSIT in found and FactType.MONTHLY_BASE_RENT in found:
        found.remove(FactType.MONTHLY_BASE_RENT)
    if FactType.TERMINATION_RIGHT in found and FactType.EXPIRATION_DATE in found:
        # "terminate" is not "expire"; "expire" alone means the term end date.
        if not re.search(r"\bexpir", question, re.I):
            found.remove(FactType.EXPIRATION_DATE)
    return drop_unasked_tenant(question, found)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.lower()) if t not in _STOP}


def score_lease(question: str, lease: Lease) -> int:
    """Premises words count double (they separate leases of the same tenant)."""
    q = _tokens(question)
    names = _tokens(" ".join(lease.tenant_names + lease.landlord_names))
    premises = _tokens(lease.premises_text)
    return sum(2 for t in q if t in premises) + sum(1 for t in q if t in names)


def rank_leases(question: str, leases: list[Lease]) -> list[tuple[int, Lease]]:
    scored = [(score_lease(question, x), x) for x in leases]
    return sorted(scored, key=lambda s: (-s[0], s[1].id))
