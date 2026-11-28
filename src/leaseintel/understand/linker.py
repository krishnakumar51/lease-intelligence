"""Step 2b: group documents into leases and order them. Deterministic, no LLM.

A lease's identity is (filer CIK, date of the ORIGINAL lease). Amendments name the lease they
amend by that date, so the chain still forms when the original is missing from the corpus
(e.g. QuickLogic's 1996 lease). Documents with no usable link become their own lease and are
flagged, never silently merged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from leaseintel.domain.models import DocType, DocumentProfile, Lease


@dataclass
class LinkResult:
    leases: list[Lease] = field(default_factory=list)
    doc_to_lease: dict[str, str] = field(default_factory=dict)
    amends_edges: list[tuple[str, str]] = field(default_factory=list)  # (later_doc, earlier_doc)
    excluded: list[str] = field(default_factory=list)  # not relevant (e.g. a loan agreement)
    unlinked: list[str] = field(default_factory=list)


def lease_id_for(cik: str | None, original: date | None, doc_id: str) -> str:
    base = f"L-{cik or 'x'}"
    return f"{base}-{original.isoformat()}" if original else f"{base}-unlinked-{doc_id}"


def _order_key(p: DocumentProfile) -> tuple[int, int, date]:
    return (
        0 if p.doc_type == DocType.ORIGINAL_LEASE else 1,
        p.amendment_ordinal if p.amendment_ordinal is not None else 99,
        p.signed_date or p.effective_date or date.min,
    )


def _unique(values: list[str | None]) -> list[str]:
    seen: dict[str, None] = {}
    for v in values:
        if v and v.strip():
            seen.setdefault(v.strip(), None)
    return list(seen)


def assign_leases(profiles: list[DocumentProfile]) -> LinkResult:
    result = LinkResult()
    groups: dict[str, list[DocumentProfile]] = {}
    for p in profiles:
        if not p.relevant or p.doc_type == DocType.NOT_A_LEASE:
            result.excluded.append(p.doc_id)
            continue
        original = p.original_lease_date
        if original is None and p.doc_type == DocType.ORIGINAL_LEASE:
            original = p.signed_date
        if original is None:
            result.unlinked.append(p.doc_id)
        gid = lease_id_for(p.filer_cik, original, p.doc_id)
        groups.setdefault(gid, []).append(p)

    for gid, docs in sorted(groups.items()):
        docs.sort(key=_order_key)
        original = next((d.original_lease_date or d.signed_date for d in docs), None)
        result.leases.append(
            Lease(
                id=gid,
                filer_cik=docs[0].filer_cik,
                original_lease_date=original if "unlinked" not in gid else None,
                tenant_names=_unique([d.tenant for d in docs]),
                landlord_names=_unique([d.landlord for d in docs]),
                premises_text=" ; ".join(_unique([d.premises for d in docs])),
                doc_ids=[d.doc_id for d in docs],
            )
        )
        for d in docs:
            result.doc_to_lease[d.doc_id] = gid
        # Copies and cover pages belong to the lease but amend nothing and are not amended.
        chain = [d for d in docs if not d.duplicate_of and d.doc_type != DocType.OTHER_LEASE_DOC]
        for earlier, later in zip(chain, chain[1:], strict=False):
            result.amends_edges.append((later.doc_id, earlier.doc_id))
    return result
