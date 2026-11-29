from datetime import date

import pytest

from leaseintel.domain.models import DocType, FactType
from leaseintel.extract.extractor import SYSTEM, FactExtractor, build_fact
from leaseintel.understand.linker import assign_leases
from leaseintel.understand.profiler import Profiler, heuristic_override
from leaseintel.util.text import body_fingerprint, locate_quote
from tests.conftest import D20_TEXT


def test_leases_group_by_original_date_and_exclude_non_leases(profiles):
    link = assign_leases(profiles)
    assert link.excluded == ["D10"]
    by_id = {x.id: x for x in link.leases}
    nve = by_id["L-724910-1998-10-01"]
    assert nve.doc_ids == ["D18", "D20"]  # original first, then amendments
    assert nve.tenant_names == ["Nonvolatile Electronics, Inc.", "NVE Corporation"]
    assert ("D20", "D18") in link.amends_edges
    assert "L-882508-1996-06-17" in by_id  # original missing from corpus: chain still forms


def test_document_without_link_is_flagged_not_merged(profiles):
    orphan = profiles[1].model_copy(update={"doc_id": "D77", "original_lease_date": None})
    link = assign_leases([*profiles, orphan])
    assert "D77" in link.unlinked
    assert link.doc_to_lease["D77"] != link.doc_to_lease["D20"]


def test_loan_agreement_is_never_a_lease(profiles):
    p = profiles[3].model_copy(update={"doc_type": DocType.AMENDMENT, "relevant": True})
    text = "LOAN AND SECURITY AGREEMENT between QuickLogic and Sunflower Bank"
    assert heuristic_override(text, p).doc_type == DocType.NOT_A_LEASE


def test_build_fact_verifies_quote_and_defaults_dates(profiles):
    p = profiles[1]
    good = build_fact(
        {
            "type": "monthly_base_rent",
            "value": "$11,571.08",
            "quote": "1/1/09-12/31/09 | $6.50 | $11,571.08",
            "effective_from": "2009-01-01",
            "effective_to": "2009-12-31",
        },
        profile=p,
        text=D20_TEXT,
    )
    assert good and good.value == 11571.08 and good.effective_inferred is False
    assert D20_TEXT[good.span.char_start : good.span.char_end] == good.span.quote

    inferred = build_fact(
        {
            "type": "premises_area_sqft",
            "value": "21,362",
            "quote": "approximately 21,362 square feet",
        },
        profile=p,
        text=D20_TEXT,
    )
    assert inferred and inferred.effective_from == date(2009, 1, 1) and inferred.effective_inferred


def test_build_fact_rejects_hallucinated_quote_bad_type_and_bad_value(profiles):
    p = profiles[1]
    assert (
        build_fact(
            {"type": "monthly_base_rent", "value": 5, "quote": "rent is five dollars"},
            profile=p,
            text=D20_TEXT,
        )
        is None
    )
    assert (
        build_fact({"type": "color", "value": "x", "quote": "Carlson"}, profile=p, text=D20_TEXT)
        is None
    )
    assert (
        build_fact(
            {"type": "expiration_date", "value": "someday", "quote": "Carlson"},
            profile=p,
            text=D20_TEXT,
        )
        is None
    )


class FakeLLM:
    def __init__(self, payload=None, fail=False):
        self.payload, self.fail, self.calls = payload or {}, fail, 0

    async def complete_json(self, *, system, user):
        self.calls += 1
        if self.fail:
            raise TimeoutError("boom")
        return self.payload


async def test_extractor_drops_unverifiable_facts_and_flags_failed_windows(profiles):
    llm = FakeLLM(
        {
            "facts": [
                {
                    "type": "premises_area_sqft",
                    "value": 21362,
                    "quote": "approximately 21,362 square feet",
                },
                {
                    "type": "monthly_base_rent",
                    "value": 1,
                    "quote": "this text is not in the document",
                },
            ]
        }
    )
    report = await FactExtractor(llm).extract(profiles[1], D20_TEXT)
    assert len(report.facts) == 1 and report.dropped == ["unverifiable"] and report.complete

    failing = await FactExtractor(FakeLLM(fail=True)).extract(profiles[1], D20_TEXT)
    assert not failing.complete  # never cached as if it were finished


async def test_profiler_parses_llm_json():
    llm = FakeLLM(
        {
            "title": "Fifth Amendment",
            "doc_type": "amendment",
            "signed_date": "2015-06-18",
            "original_lease_date": "1996-06-17",
            "amendment_ordinal": 5,
            "succession": [{"old": "Network Appliance, Inc.", "new": "NetApp, Inc."}],
        }
    )
    p = await Profiler(llm).profile(
        doc_id="D21",
        url="https://www.sec.gov/Archives/edgar/data/882508/x.htm",
        cik="882508",
        text="FIFTH AMENDMENT TO LEASE",
    )
    assert p.doc_type == DocType.AMENDMENT and p.amendment_ordinal == 5
    assert p.original_lease_date == date(1996, 6, 17) and p.succession[0].new == "NetApp, Inc."


@pytest.mark.parametrize(
    ("quote", "value"),
    [
        ('$31 , 413. 30 per month ("Base Rent")', 31413.30),
        ('$112 , 4 41 . 41 ("Security Deposit").', 112441.41),
    ],
)
def test_spaces_inside_a_number_are_tolerated_for_the_check_only(profiles, quote, value):
    raw = {"type": "security_deposit", "value": value, "quote": quote}
    fact = build_fact(raw, profile=profiles[1], text=quote)
    assert fact is not None and fact.value == value
    assert fact.span.quote == quote  # the stored citation is not rewritten


@pytest.mark.parametrize(
    ("quote", "value"),
    [
        ("Approx. 24,16-1 RSF", 24161),
        ("1/1/2018 - 12/31/2018 | $53.445.40", 53445.40),
        ("Approx. 24,1a61 RSF", 24161),
        ("Approx. 24a161 RSF", 24161),
        ("Suite 24 161", 24161),  # no separator: could be two numbers
        ("$112 , 4 41 . 41", 12441.41),  # the tail of a longer spaced number
    ],
)
def test_garbled_numbers_are_dropped_with_a_reason(profiles, quote, value):
    dropped: list[str] = []
    raw = {"type": "security_deposit", "value": value, "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote, dropped=dropped) is None
    assert dropped == ["malformed number"]


@pytest.mark.parametrize(
    ("quote", "value"),
    [
        ("$ 8.790.00 beginning 1/1/01  ending 12/31/01", 8790.0),  # real D18 quote
        ("$ 8.790.00 beginning 1/1/01  ending 12/31/01", 8.79),
        ("$ 8.790.00", 790.0),
    ],
)
def test_number_token_is_checked_whole(profiles, quote, value):
    dropped: list[str] = []
    raw = {"type": "monthly_base_rent", "value": value, "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote, dropped=dropped) is None
    assert dropped == ["malformed number"]


def test_free_rent_is_never_stored_as_zero(profiles):
    quote = "March 15, 2025 – April 14, 2025 | $ | 0.00*"
    dropped: list[str] = []
    raw = {"type": "monthly_base_rent", "value": 0, "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote, dropped=dropped) is None
    assert dropped == ["rent abatement is not a rent of 0"]


@pytest.mark.parametrize(
    "quote",
    [
        "ending December 31, 2015",
        "through and including March\n\n31, 2009.",
        "and ending\nApril\n\n14\n,\n2024",
        "expires 12/31/15",
        "the 31st day of December, 2015",
    ],
)
def test_expiration_date_written_in_the_quote_is_accepted(profiles, quote):
    value = {"2009": "2009-03-31", "2024": "2024-04-14"}
    iso = next((v for k, v in value.items() if k in quote), "2015-12-31")
    raw = {"type": "expiration_date", "value": iso, "quote": quote, "effective_to": iso}
    fact = build_fact(raw, profile=profiles[1], text=quote)
    assert fact is not None and fact.effective_to is None  # never ends by itself


@pytest.mark.parametrize(
    ("quote", "value"),
    [
        ("extends the lease for an additional term of 63 months", "2026-03-31"),
        ("ending December 31, 2015", "2015-12-30"),
        ("ending December 31, 2015", "2015-12-03"),
    ],
)
def test_expiration_date_not_in_the_quote_is_dropped(profiles, quote, value):
    dropped: list[str] = []
    raw = {"type": "expiration_date", "value": value, "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote, dropped=dropped) is None
    assert dropped == ["expiration date not in quote"]


def test_cover_page_body_is_not_authoritative(profiles):
    cover = heuristic_override("8-K/A CURRENT REPORT ON FORM 8-K", profiles[1].model_copy())
    assert cover.doc_type == DocType.OTHER_LEASE_DOC
    assert cover.original_doc_type == DocType.AMENDMENT
    exhibit = heuristic_override("EX-10 THIRD AMENDMENT TO LEASE", profiles[1].model_copy())
    assert exhibit.doc_type == DocType.AMENDMENT


def test_duplicates_and_cover_pages_get_no_amends_links(profiles):
    base, third = profiles[0], profiles[1]
    copy = third.model_copy(update={"doc_id": "D22", "duplicate_of": "D20"})
    cover = third.model_copy(update={"doc_id": "D23", "doc_type": DocType.OTHER_LEASE_DOC})
    link = assign_leases([base, third, copy, cover])
    assert link.amends_edges == [("D20", "D18")]
    assert {link.doc_to_lease[d] for d in ("D22", "D23")} == {link.doc_to_lease["D18"]}


def test_body_fingerprint_ignores_the_filing_header():
    one = "EX-10\n\n2\n\nlease-a5.htm\n\nFIFTH AMENDMENT TO LEASE  body"
    two = "EX-10\n\n4\n\nlease-5.htm\n\nFIFTH AMENDMENT TO LEASE body"
    assert body_fingerprint(one) == body_fingerprint(two)
    assert body_fingerprint(one) != body_fingerprint(two + " changed")


@pytest.mark.parametrize(
    ("stored", "model_quote"),
    [
        ("Approx. 24 161 RSF", "Approx. 24 161 RSF"),
        ("Approx. 24 161 RSF", "Approx. 24161 RSF"),  # the model closed the gap
        ("Approx. 24,16-1\n\nRSF", "Approx. 24,16-1 RSF"),
        ("Approx. 24,16-1\n\nRSF", "Approx.24,16-1RSF"),
    ],
)
def test_loose_quote_matching_does_not_loosen_the_number_check(profiles, stored, model_quote):
    assert locate_quote(stored, model_quote) is not None  # the citation itself is found
    dropped: list[str] = []
    raw = {"type": "premises_area_sqft", "value": 24161, "quote": model_quote}
    assert build_fact(raw, profile=profiles[1], text=stored, dropped=dropped) is None
    assert dropped == ["malformed number"]


@pytest.mark.parametrize(
    "quote",
    [
        # real D13 sentence
        "The option to extend the Lease Term granted to Tenant under Section 1 of the First "
        "Amendment to Lease is hereby rendered null and void.",
        "The renewal option in Section 5 is hereby terminated.",
        "Tenant's termination right is deleted and is of no further force.",
        "All expansion rights are hereby rescinded.",
        "Said options are terminated.",
    ],
)
def test_removed_right_is_not_a_right(profiles, quote):
    dropped: list[str] = []
    raw = {"type": "renewal_option", "value": "Option to extend.", "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote, dropped=dropped) is None
    assert dropped == ["describes a deleted provision, not a right"]


@pytest.mark.parametrize(
    "quote",
    [
        "Tenant may elect that this Lease be terminated upon 90 days notice.",
        "Tenant has the option to extend, provided this Lease has not been terminated.",
        "If Tenant is in default, this option shall be null and void.",
        "If Tenant exercises this right and the Lease is terminated, Tenant pays a fee.",
    ],
)
def test_condition_of_a_live_right_is_kept(profiles, quote):
    raw = {"type": "termination_right", "value": "A right.", "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote) is not None


async def test_prompt_forbids_stitched_quotes():
    assert "never use '...'" in SYSTEM and "ONE contiguous passage" in SYSTEM


@pytest.mark.parametrize(
    ("quote", "value"),
    [
        # real D11, D08 and D20 quotes: each is the start of an extension term
        (
            'commencing on April 15, 2024 (the "Extension Term Commencement Date")',
            "2024-04-15",
        ),
        ("commencing on April 1, 2026, and ending May 31, 2031", "2026-04-01"),
        (
            'commencing January 1, 2009, and ending December 31, 2015 (the "Extended Term").',
            "2009-01-01",
        ),
    ],
)
def test_amendment_term_start_is_not_a_commencement_date(profiles, quote, value):
    dropped: list[str] = []
    raw = {"type": "commencement_date", "value": value, "quote": quote}
    assert build_fact(raw, profile=profiles[1], text=quote, dropped=dropped) is None
    assert dropped == ["commencement date is only taken from the original lease"]


def test_original_lease_commencement_date_is_kept(profiles):
    quote = "2.3. COMMENCEMENT DATE: November 1,1998."  # real D18 quote
    raw = {"type": "commencement_date", "value": "1998-11-01", "quote": quote}
    assert build_fact(raw, profile=profiles[0], text=quote) is not None


def test_prompt_limits_commencement_date_to_the_first_start():
    assert "never the start of an extension or amendment term" in " ".join(SYSTEM.split())


D11_DELETED = (
    "Section 59 of the Lease and the AIRCR Option to Extend \x96 Standard Lease Addendum attached "
    "to the Lease\nForm are hereby deleted in their entirety."
)
D12_DELETED = "Paragraph 56 of the Lease is hereby deleted in its entirety."
D13_VOID = (
    "the option to extend the Lease Term granted\nto Tenant under Section 1 of the First "
    "Amendment to Lease is hereby\nrendered null and void."
)


@pytest.mark.parametrize(
    ("kind", "quote"),
    [
        ("renewal_option", D11_DELETED),
        ("improvement_allowance", D12_DELETED),
        ("renewal_option", D13_VOID),
        ("expansion_option", "Section 9 is of no further force or effect."),
        ("termination_right", "The right in Section 6 is hereby terminated."),
    ],
)
def test_verified_delete_is_kept_and_its_value_is_the_quote(profiles, kind, quote):
    raw = {"type": kind, "action": "delete", "quote": quote, "effective_from": "2030-01-01"}
    fact = build_fact(raw, profile=profiles[1], text=quote)
    assert fact is not None and fact.action == "delete" and fact.effective_to is None
    assert fact.value == " ".join(quote.replace("\x96", "–").split())
    # a removal takes effect with its document, whatever date the model proposes
    assert fact.effective_from == (profiles[1].effective_date or profiles[1].signed_date)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (
            {"action": "delete", "quote": "Tenant may cancel the Lease."},
            "no deletion or replacement wording in quote",
        ),
        (
            {"action": "replace_all", "value": "x", "quote": "Tenant may cancel the Lease."},
            "no deletion or replacement wording in quote",
        ),
        (
            {
                "action": "delete",
                "quote": "If Tenant defaults, this option shall be null and void.",
            },
            "no deletion or replacement wording in quote",
        ),
        (
            {"action": "replace_all", "value": "x", "quote": D13_VOID},
            "a replacement must state a new term",
        ),
        ({"action": "remove", "quote": D13_VOID}, "unknown action"),
    ],
)
def test_unsupported_removal_is_rejected(profiles, raw, reason):
    dropped: list[str] = []
    raw = {"type": "renewal_option", **raw}
    assert build_fact(raw, profile=profiles[1], text=raw["quote"], dropped=dropped) is None
    assert dropped == [reason]


def test_only_options_rights_and_allowances_can_be_removed(profiles):
    dropped: list[str] = []
    raw = {"type": "security_deposit", "value": 5, "action": "delete", "quote": D12_DELETED}
    assert build_fact(raw, profile=profiles[1], text=D12_DELETED, dropped=dropped) is None
    assert dropped == ["removal is only handled for options, rights and allowances"]


def test_removed_allowance_is_never_an_allowance_of_zero(profiles):
    dropped: list[str] = []
    raw = {"type": "improvement_allowance", "value": 0, "quote": D12_DELETED}
    assert build_fact(raw, profile=profiles[1], text=D12_DELETED, dropped=dropped) is None
    assert dropped == ["a removed allowance is not an allowance of 0"]


def test_renewal_value_states_only_what_the_quote_says(profiles):
    quote = "Tenant shall have the option to extend this Lease for\nfive (5) Lease Years."
    raw = {
        "type": "renewal_option",
        "value": "Option to extend 5 years, notice by June 30, 2025, tenant not in default.",
        "quote": quote,
    }
    fact = build_fact(raw, profile=profiles[1], text=quote)
    assert fact is not None and fact.value == " ".join(quote.split())
    assert "June 30" not in str(fact.value) and fact.span.quote == quote


def test_prompt_describes_actions():
    assert all(word in SYSTEM for word in ('"add"', '"delete"', '"replace_all"'))


# --- F04: one malformed proposal must not abort the extraction run --------------------------------


class _Proposals:
    def __init__(self, facts):
        self._facts = facts

    async def complete_json(self, *, system, user):
        return {"facts": self._facts}


RIGHT = {
    "type": "termination_right",
    "value": "Tenant may cancel effective December 31, 2012",
    "quote": "Tenant may cancel the Lease effective December 31, 2012",
}


@pytest.mark.parametrize("note", [{"why": "x"}, ["a", "b"], 7, True])
async def test_a_note_that_is_not_text_is_left_out_and_the_fact_kept(profiles, note):
    proposals = [{**RIGHT, "note": note}]
    report = await FactExtractor(_Proposals(proposals)).extract(profiles[1], D20_TEXT)
    assert report.complete and [(f.type.value, f.note) for f in report.facts] == [
        ("termination_right", None)
    ]


async def test_a_text_note_is_kept(profiles):
    proposals = [{**RIGHT, "note": "one time only"}]
    report = await FactExtractor(_Proposals(proposals)).extract(profiles[1], D20_TEXT)
    assert report.facts[0].note == "one time only"


async def test_a_proposal_that_raises_is_rejected_and_the_rest_are_kept(profiles):
    unhashable = {"type": ["termination_right"], "quote": "x"}  # raises in the type filter
    proposals = [unhashable, "not an object", RIGHT]
    report = await FactExtractor(_Proposals(proposals)).extract(
        profiles[1], D20_TEXT, types={FactType.TERMINATION_RIGHT}
    )
    assert report.complete and [f.type for f in report.facts] == [FactType.TERMINATION_RIGHT]
    assert report.rejected == [
        ("malformed proposal", unhashable),
        ("unverifiable", "not an object"),
    ]


@pytest.mark.parametrize("facts", [7, "facts", {"type": "tenant"}])
async def test_facts_that_are_not_a_list_leave_the_window_to_be_retried(profiles, facts):
    report = await FactExtractor(_Proposals(facts)).extract(profiles[1], D20_TEXT)
    assert report.failed_windows == 1 and not report.complete and report.facts == []
