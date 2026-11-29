"""One document stating several values from the same date. Synthetic text, modelled on a real
Fourth Amendment (signed 2024-01-31) that was rehearsed as a new filing."""

from datetime import date

import pytest

from leaseintel.agent.graph import AgentDeps, LeaseAgent
from leaseintel.asof.resolver import MULTIPLE_VALUES_SAME_DOCUMENT, resolve, same_start_values
from leaseintel.change_report import build_change_report
from leaseintel.current import build_current_values
from leaseintel.domain.models import DocType, DocumentProfile, FactType
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.graph.store import GraphSnapshot
from leaseintel.retrieval.bm25 import TextRetriever
from leaseintel.understand.linker import assign_leases
from tests.conftest import mk_fact

SIGNED = date(2024, 1, 31)
TODAY = date(2026, 11, 29)

OLD_TEXT = """THIRD AMENDMENT TO LEASE, QuickLogic, 2220 Lundy Avenue, San Jose.
The term shall expire on April 14, 2027 (the Expiration Date).
4/15/24 to 4/14/25 | $30,205.00
4/15/25 to 4/14/26 | $31,111.15
"""
NEW_TEXT = """FOURTH AMENDMENT TO LEASE, QuickLogic, 2220 Lundy Avenue, San Jose.
The expiration date for the original term of the Lease is hereby extended to June 14, 2024.
Lessee shall pay monthly Base Rent of $35,382.24 during such period.
The term is extended, commencing on June 15, 2024 and expiring on June 14, 2027.
June 15, 2024 - May 14, 2025 | $30,205.00
May 15, 2025 - June 14, 2025 | $0.00*
June 15, 2025 - May 14, 2026 | $31,111.15
"""
FIRST = "The expiration date for the original term of the Lease is hereby extended to June 14, 2024"
SECOND = "commencing on June 15, 2024 and expiring on June 14, 2027"


def _fact(doc, ftype, value, quote, start, end=None, signed=SIGNED):
    text = NEW_TEXT if doc == "D22" else OLD_TEXT
    return mk_fact(
        doc, ftype, value, text=text, quote=quote, eff_from=start, eff_to=end, signed=signed,
        lease="L-882508-2019-02-13",
    )  # fmt: skip


def _old_facts():
    signed = date(2023, 10, 24)
    rent, expiry = FactType.MONTHLY_BASE_RENT, FactType.EXPIRATION_DATE
    return [
        _fact("D11", expiry, "2027-04-14", "expire on April 14, 2027", signed, signed=signed),
        _fact("D11", rent, 30205.0, "4/15/24 to 4/14/25 | $30,205.00", date(2024, 4, 15),
              date(2025, 4, 14), signed),
        _fact("D11", rent, 31111.15, "4/15/25 to 4/14/26 | $31,111.15", date(2025, 4, 15),
              date(2026, 4, 14), signed),
    ]  # fmt: skip


def _new_facts():
    rent, expiry = FactType.MONTHLY_BASE_RENT, FactType.EXPIRATION_DATE
    return [
        # two expiry dates; the document gives them different starts
        _fact("D22", expiry, "2024-06-14", FIRST, SIGNED),
        _fact("D22", expiry, "2027-06-14", SECOND, date(2024, 6, 15)),
        # the new rent schedule; its rent-free month has no fact, as $0 rows are not stored
        _fact("D22", rent, 35382.24, "monthly Base Rent of $35,382.24", SIGNED, date(2024, 6, 14)),
        _fact("D22", rent, 30205.0, "June 15, 2024 - May 14, 2025 | $30,205.00",
              date(2024, 6, 15), date(2025, 5, 14)),
        _fact("D22", rent, 31111.15, "June 15, 2025 - May 14, 2026 | $31,111.15",
              date(2025, 6, 15), date(2026, 5, 14)),
    ]  # fmt: skip


@pytest.fixture
async def case(tmp_path):
    profiles = [
        DocumentProfile(
            doc_id=doc, doc_type=DocType.AMENDMENT, filer_cik="882508", signed_date=signed,
            original_lease_date=date(2019, 2, 13), tenant="QuickLogic Corporation",
            premises="2220 Lundy Avenue, San Jose, California", amendment_ordinal=n,
        )
        for doc, signed, n in (("D11", date(2023, 10, 24), 3), ("D22", SIGNED, 4))
    ]  # fmt: skip
    link = assign_leases(profiles)
    graph = MemoryGraphStore()
    await graph.replace_all(
        GraphSnapshot(leases=link.leases, profiles=profiles, facts=[*_old_facts(), *_new_facts()])
    )
    texts = {"D11": OLD_TEXT, "D22": NEW_TEXT}
    agent = LeaseAgent(
        AgentDeps(
            graph=graph, load_text=texts.__getitem__,
            retriever=TextRetriever(texts.__getitem__), today=lambda: TODAY,
        )
    )  # fmt: skip
    return agent, graph, profiles[1], texts


EXPIRY_Q = "When does QuickLogic's San Jose lease expire?"
RENT_Q = "What is the monthly base rent at QuickLogic's San Jose premises?"


@pytest.mark.parametrize("day", [SIGNED, date(2024, 6, 15), TODAY, date(2030, 1, 1)])
async def test_two_expiry_dates_in_one_document_are_not_chosen_between(case, day):
    agent, *_ = case
    a = await agent.ask(EXPIRY_Q, day)
    assert (a.status, a.reason) == ("conflicting", "multiple_values_same_document")
    assert a.values == {} and a.headline is None
    assert (
        "D22 states more than one expiration date: June 14, 2024 and June 14, 2027. "
        "The code cannot tell which applies on " in a.answer
    )
    assert "expired" not in a.answer
    # every candidate is listed with its quote and document
    assert [(s.doc_id, s.quote) for s in a.sources] == [("D22", FIRST), ("D22", SECOND)]
    assert [(f.doc_id, f.value, f.quote) for f in a.facts_used] == [
        ("D22", "2024-06-14", FIRST),
        ("D22", "2027-06-14", SECOND),
    ]
    assert "multiple_values_same_document" in a.notes


async def test_before_the_document_was_signed_the_older_expiry_stands(case):
    agent, *_ = case
    a = await agent.ask(EXPIRY_Q, date(2024, 1, 30))
    assert (a.status, a.reason, a.values) == ("answered", None, {"expiration_date": "2027-04-14"})


def test_the_order_of_the_quotes_does_not_matter():
    for facts in (_new_facts(), list(reversed(_new_facts()))):
        res = resolve(facts, FactType.EXPIRATION_DATE, TODAY)
        assert (res.status, res.reason, res.facts) == (
            "conflicting",
            MULTIPLE_VALUES_SAME_DOCUMENT,
            [],
        )
        assert sorted(f.value for f in res.alternatives) == ["2024-06-14", "2027-06-14"]


@pytest.mark.parametrize("ftype", [FactType.EXPIRATION_DATE, FactType.COMMENCEMENT_DATE])
def test_the_rule_covers_expiration_and_commencement(ftype):
    facts = [
        _fact("D22", ftype, "2024-06-14", FIRST, SIGNED),
        _fact("D22", ftype, "2027-06-14", SECOND, SIGNED),
    ]
    res = resolve(facts, ftype, TODAY)
    assert (res.status, res.reason) == ("conflicting", MULTIPLE_VALUES_SAME_DOCUMENT)
    twice = [facts[0], _fact("D22", ftype, "2024-06-14", SECOND, SIGNED)]
    assert resolve(twice, ftype, TODAY).status == "answered"  # the same date said twice


def test_other_terms_keep_the_one_document_tie_break():
    """Chosen on purpose (DECISIONS.md): two values of these are often two spellings."""
    area = FactType.PREMISES_AREA_SQFT
    facts = [
        _fact("D22", area, 24164, FIRST, SIGNED),
        _fact("D22", area, 24161, SECOND, SIGNED),
    ]
    res = resolve(facts, area, TODAY)
    assert (res.status, res.reason) == ("answered", None)
    assert "document states more than one value; used the clearest mention" in res.notes


def test_two_documents_that_disagree_conflict_as_before():
    expiry = FactType.EXPIRATION_DATE
    facts = [
        _fact("D22", expiry, "2024-06-14", FIRST, SIGNED),
        _fact("D11", expiry, "2027-04-14", "expire on April 14, 2027", SIGNED),
    ]
    res = resolve(facts, expiry, TODAY)
    assert (res.status, res.reason) == ("conflicting", None)


async def test_the_lease_overview_shows_no_expiry_for_it(case):
    _, graph, _, texts = case
    found = await build_current_values(graph, "L-882508-2019-02-13", TODAY, texts.__getitem__)
    expiry = found.values[-1]
    assert (expiry.status, expiry.text, found.term_ended) == ("conflicting", None, False)
    assert len(expiry.sources) == 2


# --- the change report of an added document -------------------------------------------------------


async def test_the_change_report_warns_about_both_expiry_dates(case):
    _, graph, profile, _ = case
    report = await build_change_report(graph, profile, earlier_lease_ids=None, rejected=[])
    (warning,) = report.warnings  # the rent rows start on different dates: no warning for rent
    assert warning.startswith("WARNING: D22 gives more than one expiration date ")
    # dated as the app dates them (the signing date), not by the stated start of June 15, 2024
    assert "starting 2024-01-31, as the app dates them: 2024-06-14; 2027-06-14." in warning
    assert "2024-06-15" not in warning and "answered as conflicting" in warning
    # the existing check looks at the signing date and at each later stated start
    found = [d for d in report.conflicts if d.type == "expiration_date"]
    assert [(d.kind, d.as_of) for d in found] == [
        ("conflicting", SIGNED),
        ("conflicting", date(2024, 6, 15)),
    ]


@pytest.mark.parametrize(
    "ftype, values",
    [
        (FactType.MONTHLY_BASE_RENT, (31413.3, 31413.2)),
        (FactType.PREMISES_AREA_SQFT, (24164, 24161)),
        (FactType.TENANT, ("QuickLogic Corporation", "QUICKLOGIC CORPORATION, a corporation")),
        (FactType.SECURITY_DEPOSIT, (1.0, 2.0)),
    ],
)
async def test_every_single_valued_term_is_warned_about(case, ftype, values):
    _, graph, profile, _ = case
    graph._snap.facts = [
        _fact("D22", ftype, values[0], FIRST, SIGNED),
        _fact("D22", ftype, values[1], SECOND, SIGNED),
    ]
    report = await build_change_report(graph, profile, earlier_lease_ids=None, rejected=[])
    (warning,) = report.warnings
    assert ftype.value.replace("_", " ") in warning and "2024-01-31" in warning
    assert str(values[1]) in warning and "may still be answered with ONE of them" in warning


def test_no_warning_for_lists_repeats_or_different_starts():
    rights = FactType.TERMINATION_RIGHT
    rent = FactType.MONTHLY_BASE_RENT
    facts = [
        _fact("D22", rights, "one right", FIRST, SIGNED),
        _fact("D22", rights, "another right", SECOND, SIGNED),
        _fact("D22", rent, 10.0, FIRST, SIGNED),
        _fact("D22", rent, 10.0, SECOND, SIGNED),
        _fact("D22", rent, 11.0, "June 15, 2025", date(2025, 6, 15)),
    ]
    assert same_start_values(facts) == []


# --- KNOWN LIMITATION: a replaced rent schedule ---------------------------------------------------


@pytest.mark.parametrize(
    "day, the_document_says, answered, cited",
    [
        (date(2024, 5, 1), "35,382.24", 30205.0, "D11"),  # old row starts later than the new one
        (date(2025, 5, 1), "30,205.00", 31111.15, "D11"),
        (date(2025, 6, 1), "rent-free", 31111.15, "D11"),  # no $0 row: the old one shows through
    ],
)
async def test_known_limitation_a_replaced_rent_schedule_still_applies(
    case, day, the_document_says, answered, cited
):
    """KNOWN LIMITATION, NOT CORRECT BEHAVIOUR. DECISIONS.md, "Answers that can mislead".

    D22 replaces D11's rent schedule, but nothing ends D11's rows, and a rent of 0 is not stored.
    So older rows win where they start later, and fill rent-free gaps. This test records what the
    code does today; a fix should change these expected values to what the document says.
    """
    agent, *_ = case
    a = await agent.ask(RENT_Q, day)
    assert a.status == "answered", the_document_says
    assert a.values == {"monthly_base_rent_usd": answered}
    assert [s.doc_id for s in a.sources] == [cited]


async def test_where_the_new_rows_start_later_they_are_used(case):
    agent, *_ = case
    a = await agent.ask(RENT_Q, date(2025, 8, 1))
    assert a.values == {"monthly_base_rent_usd": 31111.15}
    assert [s.doc_id for s in a.sources] == ["D22"]
