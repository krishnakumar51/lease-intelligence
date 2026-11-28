"""Question understanding: which facts are asked for, and which lease is meant.

Deterministic first (fast, testable, free); the LLM is only a fallback for odd phrasing.
"""

from __future__ import annotations

import re

from leaseintel.domain.models import FactType, Lease

# Order matters only for readability; all matching types are returned.
FACT_KEYWORDS: list[tuple[FactType, re.Pattern[str]]] = [
    (FactType.MONTHLY_BASE_RENT, re.compile(r"\b(rent|base rent|monthly rent|rental)\b", re.I)),
    (
        FactType.EXPIRATION_DATE,
        re.compile(r"\b(expir\w*|end date|term end|lease end|when does .* end)\b", re.I),
    ),
    (FactType.COMMENCEMENT_DATE, re.compile(r"\b(commence\w*|start date|begin\w*)\b", re.I)),
    (
        FactType.PREMISES_AREA_SQFT,
        re.compile(
            r"\b(square f\w+|sq\.? ?ft|rentable area|usable area|size|how (big|large))\b", re.I
        ),
    ),
    (FactType.SECURITY_DEPOSIT, re.compile(r"\b(security deposit|deposit)\b", re.I)),
    (FactType.LANDLORD, re.compile(r"\b(landlord|lessor)\b", re.I)),
    (FactType.TENANT, re.compile(r"\b(tenant|lessee)\b", re.I)),
    (
        FactType.RENEWAL_OPTION,
        re.compile(r"\b(renew\w*|extend|extension option|option to extend)\b", re.I),
    ),
    (FactType.TERMINATION_RIGHT, re.compile(r"\b(terminat\w*|cancel\w*|early out)\b", re.I)),
    (FactType.EXPANSION_OPTION, re.compile(r"\b(expansion|expand|right of first)\b", re.I)),
    (
        FactType.TENANT_SHARE_PCT,
        re.compile(r"\b(tenant'?s? share|pro rata|proportionate share)\b", re.I),
    ),
    (FactType.PARKING_SPACES, re.compile(r"\b(parking|stalls)\b", re.I)),
    (
        FactType.IMPROVEMENT_ALLOWANCE,
        re.compile(r"\b(improvement allowance|allowance|tenant improvement)\b", re.I),
    ),
    (FactType.PREMISES_ADDRESS, re.compile(r"\b(address|where is|located)\b", re.I)),
]

_STOP = frozenset(
    """the and was were what when who which does did under for from with that this have has are is
    its their lease leased leases original amended amendment monthly base rent rentable area premises
    due expire expiration option term date address square feet foot rentable usable deposit pay paid
    how much many whose where about as of in at on to a an by be it per their there any can will
    pay landlord tenant security size""".split()
)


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
    return found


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
