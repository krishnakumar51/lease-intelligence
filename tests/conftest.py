"""Shared fixtures. The fixture corpus is SYNTHETIC text that mirrors the *figures and structure*
of the real NVE / QuickLogic filings (rent steps, effective-date lag, successor landlords)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from leaseintel.domain.models import DocType, DocumentProfile, Fact, FactType, SourceSpan
from leaseintel.ingest.store import DocumentStore
from leaseintel.pipeline import Pipeline

D18_TEXT = """LEASE
Landlord: Glenborough Properties, L.P.  Tenant: Nonvolatile Electronics, Inc.
Premises: Unit 4, 11405-11411 Valley View Road, Eden Prairie, Minnesota.

2.15 Security Deposit: See attached Addendum.

Base Rent: 2003 | $111,900.00 | $9,325.00
"""

D20_TEXT = """THIRD AMENDMENT TO LEASE
Carlson Real Estate Company ("Landlord") and NVE Corporation ("Tenant"), Eden Prairie.
Premises: approximately 21,362 square feet in the Bryant Lake Business Center.

Term extended seven years, from January 1, 2009 through December 31, 2015.
1/1/09-12/31/09 | $6.50 | $11,571.08 | $138,853.00
1/1/10-12/31/10 | $6.66 | $11,855.91 | $142,270.92
Tenant may cancel the Lease effective December 31, 2012 by written notice by April 1, 2012.
"""

QL_TEXT = """FIFTH AMENDMENT TO LEASE
NetApp, Inc. (Landlord) and QuickLogic Corporation (Tenant), 1277 Orleans Drive, Sunnyvale.
Effective July 1, 2015 the Premises are reduced from about 42,624 to about 34,203 square feet.
July-Dec 2015 | $48,910.03
"""

TEXTS = {"D18": D18_TEXT, "D20": D20_TEXT, "D21": QL_TEXT}


def mk_fact(
    doc_id: str,
    ftype: FactType,
    value,
    *,
    text: str,
    quote: str,
    eff_from=None,
    eff_to=None,
    signed=None,
    inferred=False,
    lease="L1",
) -> Fact:
    start = text.index(quote)
    return Fact(
        id=f"{doc_id}-{ftype.value}-{start}-{eff_from}",
        doc_id=doc_id,
        lease_id=lease,
        type=ftype,
        value=value,
        effective_from=eff_from,
        effective_to=eff_to,
        effective_inferred=inferred,
        signed_date=signed,
        span=SourceSpan(doc_id=doc_id, quote=quote, char_start=start, char_end=start + len(quote)),
    )


@pytest.fixture
def nve_facts() -> list[Fact]:
    d18, d20 = D18_TEXT, D20_TEXT
    return [
        mk_fact(
            "D18",
            FactType.MONTHLY_BASE_RENT,
            9325.0,
            text=d18,
            quote="2003 | $111,900.00 | $9,325.00",
            eff_from=date(2003, 1, 1),
            eff_to=date(2003, 12, 31),
            signed=date(1998, 10, 1),
        ),
        mk_fact(
            "D18",
            FactType.EXPIRATION_DATE,
            "2003-12-31",
            text=d18,
            quote="Base Rent: 2003",
            eff_from=date(1998, 10, 1),
            signed=date(1998, 10, 1),
            inferred=True,
        ),
        mk_fact(
            "D20",
            FactType.MONTHLY_BASE_RENT,
            11571.08,
            text=d20,
            quote="1/1/09-12/31/09 | $6.50 | $11,571.08 | $138,853.00",
            eff_from=date(2009, 1, 1),
            eff_to=date(2009, 12, 31),
            signed=date(2007, 12, 17),
        ),
        mk_fact(
            "D20",
            FactType.MONTHLY_BASE_RENT,
            11855.91,
            text=d20,
            quote="1/1/10-12/31/10 | $6.66 | $11,855.91 | $142,270.92",
            eff_from=date(2010, 1, 1),
            eff_to=date(2010, 12, 31),
            signed=date(2007, 12, 17),
        ),
        mk_fact(
            "D20",
            FactType.EXPIRATION_DATE,
            "2015-12-31",
            text=d20,
            quote="from January 1, 2009 through December 31, 2015",
            eff_from=date(2009, 1, 1),
            signed=date(2007, 12, 17),
        ),
        mk_fact(
            "D20",
            FactType.PREMISES_AREA_SQFT,
            21362,
            text=d20,
            quote="approximately 21,362 square feet",
            eff_from=date(2009, 1, 1),
            signed=date(2007, 12, 17),
        ),
        mk_fact(
            "D20",
            FactType.TERMINATION_RIGHT,
            "One-time right to cancel effective Dec 31, 2012; notice by April 1, 2012",
            text=d20,
            quote="Tenant may cancel the Lease effective December 31, 2012 by written notice by April 1, 2012",
            eff_from=date(2009, 1, 1),
            signed=date(2007, 12, 17),
        ),
    ]


@pytest.fixture
def profiles() -> list[DocumentProfile]:
    common: dict[str, Any] = {"filer_cik": "724910"}
    return [
        DocumentProfile(
            doc_id="D18",
            doc_type=DocType.ORIGINAL_LEASE,
            tenant="Nonvolatile Electronics, Inc.",
            landlord="Glenborough Properties, L.P.",
            premises="Unit 4, 11405-11411 Valley View Road, Eden Prairie, Minnesota",
            signed_date=date(1998, 10, 1),
            original_lease_date=date(1998, 10, 1),
            title="Lease",
            **common,
        ),
        DocumentProfile(
            doc_id="D20",
            doc_type=DocType.AMENDMENT,
            amendment_ordinal=3,
            tenant="NVE Corporation",
            landlord="Carlson Real Estate Company",
            premises="Bryant Lake Business Center, Eden Prairie, Minnesota",
            signed_date=date(2007, 12, 17),
            effective_date=date(2009, 1, 1),
            original_lease_date=date(1998, 10, 1),
            title="Third Amendment",
            **common,
        ),
        DocumentProfile(
            doc_id="D21",
            doc_type=DocType.AMENDMENT,
            amendment_ordinal=5,
            tenant="QuickLogic Corporation",
            landlord="NetApp, Inc.",
            premises="1277 Orleans Drive, Sunnyvale, California",
            signed_date=date(2015, 6, 18),
            effective_date=date(2015, 7, 1),
            original_lease_date=date(1996, 6, 17),
            title="Fifth Amendment",
            filer_cik="882508",
        ),
        DocumentProfile(
            doc_id="D10",
            doc_type=DocType.NOT_A_LEASE,
            relevant=False,
            tenant="QuickLogic Corporation",
            title="Loan and Security Agreement",
            filer_cik="882508",
        ),
    ]


@pytest.fixture
def store(tmp_path: Path) -> DocumentStore:
    s = DocumentStore(tmp_path / "data")
    for doc_id, text in TEXTS.items():
        s.save(
            doc_id, f"https://www.sec.gov/Archives/edgar/data/1/{doc_id}.txt", text.encode(), text
        )
    return s


@pytest.fixture
def pipeline_factory(store):
    def make(graph):
        return Pipeline(store, graph)

    return make
