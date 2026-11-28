"""Step 2a: work out what each document *is* (type, parties, dates, which lease it belongs to)."""

from __future__ import annotations

import re
from typing import Any

from leaseintel.domain.models import DocType, DocumentProfile, SuccessionEdge
from leaseintel.llm.client import LLM

SYSTEM = """You analyse US commercial real-estate documents filed with the SEC.
Use ONLY the text provided. Never use outside knowledge. If something is not stated, use null.
Return one JSON object with exactly these keys:
  title: string, the document's own title
  doc_type: one of "original_lease","amendment","other_lease_doc","not_a_lease"
    (other_lease_doc = assignment, consent, notice, estoppel, side letter about a lease;
     not_a_lease = loan, credit, employment, or anything not about leasing real property)
  tenant: string or null, tenant as named in this document
  landlord: string or null, landlord as named in this document
  premises: string or null, the LEASED premises (street address, building / project and city).
    Never use a party's own mailing or headquarters address.
  signed_date: ISO date (YYYY-MM-DD) or null; "dated for reference purposes only as of X" means X
  effective_date: ISO date or null; the date the changes in THIS document take effect if it
    differs from the signing date (e.g. "effective January 1, 2009")
  original_lease_date: ISO date or null; the date of the ORIGINAL lease this document belongs to.
    For an original lease this is its own date. For an amendment it is the date of the lease it amends.
  amendment_ordinal: integer or null (Third Amendment -> 3)
  amends: array of strings, each a reference to an earlier document it amends or restates
  succession: array of {"old": string, "new": string} for party name changes or successors recited
  summary: one plain sentence on what the document does
"""


def _head_and_tail(text: str, head: int = 9000, tail: int = 2500) -> str:
    if len(text) <= head + tail:
        return text
    return text[:head] + "\n\n[... middle omitted ...]\n\n" + text[-tail:]


_NOT_LEASE = re.compile(
    r"loan and security agreement|credit agreement|promissory note|employment agreement|"
    r"indenture|purchase agreement",
    re.IGNORECASE,
)


_COVER_PAGE = re.compile(
    r"\bcurrent\s+report\b|\b(?:annual|quarterly)\s+report\s+pursuant\b", re.IGNORECASE
)


def heuristic_override(text: str, profile: DocumentProfile) -> DocumentProfile:
    """Cheap safety net: a loan agreement is never a lease, whatever the model says."""
    head = text[:2500]
    if _NOT_LEASE.search(head[:800]) and "lease" not in head[:800].lower():
        profile.doc_type = DocType.NOT_A_LEASE
    # An 8-K / 10-K cover body only summarises a lease document, so it is not authoritative.
    lease_text = (DocType.ORIGINAL_LEASE, DocType.AMENDMENT)
    if profile.doc_type in lease_text and _COVER_PAGE.search(head[:1000]):
        profile.original_doc_type = profile.doc_type
        profile.doc_type = DocType.OTHER_LEASE_DOC
    profile.relevant = profile.doc_type != DocType.NOT_A_LEASE
    return profile


def _profile_from_json(
    data: dict[str, Any], *, doc_id: str, url: str, cik: str | None
) -> DocumentProfile:
    raw_type = str(data.get("doc_type") or "unknown").lower()
    try:
        doc_type = DocType(raw_type)
    except ValueError:
        doc_type = DocType.UNKNOWN
    succession = [
        SuccessionEdge(old=str(s["old"]), new=str(s["new"]))
        for s in (data.get("succession") or [])
        if isinstance(s, dict) and s.get("old") and s.get("new")
    ]
    ordinal = data.get("amendment_ordinal")
    return DocumentProfile(
        doc_id=doc_id,
        url=url,
        filer_cik=cik,
        title=str(data.get("title") or ""),
        doc_type=doc_type,
        tenant=data.get("tenant"),
        landlord=data.get("landlord"),
        premises=data.get("premises"),
        signed_date=data.get("signed_date"),
        effective_date=data.get("effective_date"),
        original_lease_date=data.get("original_lease_date"),
        amendment_ordinal=ordinal if isinstance(ordinal, int) else None,
        amends=[str(a) for a in (data.get("amends") or [])],
        succession=succession,
        summary=str(data.get("summary") or ""),
    )


class Profiler:
    def __init__(self, llm: LLM) -> None:
        self._llm = llm

    async def profile(
        self, *, doc_id: str, url: str, cik: str | None, text: str
    ) -> DocumentProfile:
        data = await self._llm.complete_json(system=SYSTEM, user=_head_and_tail(text))
        profile = _profile_from_json(data, doc_id=doc_id, url=url, cik=cik)
        return heuristic_override(text, profile)
