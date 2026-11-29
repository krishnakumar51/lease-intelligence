from datetime import date

import pytest

from leaseintel.asof.resolver import resolve
from leaseintel.domain.models import Fact, FactAction, FactType, SourceSpan
from leaseintel.extract.extractor import build_fact
from tests.conftest import D20_TEXT, mk_fact


def test_s1_rent_in_force_mid_2009(nve_facts):
    r = resolve(nve_facts, FactType.MONTHLY_BASE_RENT, date(2009, 6, 1))
    assert r.status == "answered"
    assert r.facts[0].value == 11571.08
    assert r.facts[0].doc_id == "D20"


def test_rent_steps_roll_forward(nve_facts):
    r = resolve(nve_facts, FactType.MONTHLY_BASE_RENT, date(2010, 3, 1))
    assert r.facts[0].value == 11855.91


def test_amendment_not_yet_signed_is_ignored(nve_facts):
    # D20 is signed Dec 2007 and effective 2009, so in mid-2007 only the 1998 lease was known.
    r = resolve(nve_facts, FactType.EXPIRATION_DATE, date(2007, 6, 1))
    assert r.facts[0].value == "2003-12-31"
    assert r.facts[0].doc_id == "D18"


def test_signed_but_not_yet_effective_is_ignored(nve_facts):
    # Signed 2007-12-17, but what it says about the premises applies from 2009-01-01.
    r = resolve(nve_facts, FactType.PREMISES_AREA_SQFT, date(2008, 6, 1))
    assert r.status == "not_found"


def test_new_expiration_counts_from_signing_date(nve_facts):
    # The extension starts 2009-01-01, but the new expiration is agreed once signed.
    r = resolve(nve_facts, FactType.EXPIRATION_DATE, date(2008, 6, 1))
    assert (r.facts[0].doc_id, r.facts[0].value) == ("D20", "2015-12-31")


def test_effective_after_amendment_wins(nve_facts):
    r = resolve(nve_facts, FactType.EXPIRATION_DATE, date(2013, 6, 1))
    assert r.facts[0].value == "2015-12-31"
    assert "Supersedes" in " ".join(r.notes)


def test_missing_fact_is_not_found(nve_facts):
    assert resolve(nve_facts, FactType.SECURITY_DEPOSIT, date(2009, 6, 1)).status == "not_found"


def test_rent_outside_every_window_is_not_found(nve_facts):
    # Between the 2003 step and the 2009 step there is no rent fact in force.
    assert resolve(nve_facts, FactType.MONTHLY_BASE_RENT, date(2006, 1, 1)).status == "not_found"


def test_conflict_when_equal_standing_docs_disagree(nve_facts):
    a = mk_fact(
        "D20",
        FactType.PREMISES_AREA_SQFT,
        21362,
        text=D20_TEXT,
        quote="21,362 square feet",
        eff_from=date(2009, 1, 1),
        signed=date(2007, 12, 17),
    )
    b = mk_fact(
        "D99",
        FactType.PREMISES_AREA_SQFT,
        20000,
        text=D20_TEXT,
        quote="Carlson Real Estate",
        eff_from=date(2009, 1, 1),
        signed=date(2007, 12, 17),
    )
    r = resolve([a, b], FactType.PREMISES_AREA_SQFT, date(2010, 1, 1))
    assert r.status == "conflicting"
    assert {f.doc_id for f in r.alternatives} == {"D20", "D99"}


def test_equal_values_from_two_docs_are_not_a_conflict(nve_facts):
    a = mk_fact(
        "D20",
        FactType.PREMISES_AREA_SQFT,
        21362,
        text=D20_TEXT,
        quote="21,362 square feet",
        eff_from=date(2009, 1, 1),
        signed=date(2007, 12, 17),
    )
    b = mk_fact(
        "D99",
        FactType.PREMISES_AREA_SQFT,
        21362.0,
        text=D20_TEXT,
        quote="Carlson Real Estate",
        eff_from=date(2009, 1, 1),
        signed=date(2007, 12, 17),
    )
    assert resolve([a, b], FactType.PREMISES_AREA_SQFT, date(2010, 1, 1)).status == "answered"


def test_multi_valued_returns_all_applicable(nve_facts):
    r = resolve(nve_facts, FactType.TERMINATION_RIGHT, date(2010, 1, 1))
    assert r.status == "answered" and len(r.facts) == 1


def test_inferred_effective_date_is_disclosed(nve_facts):
    area = mk_fact(
        "D20",
        FactType.PREMISES_AREA_SQFT,
        21362,
        text=D20_TEXT,
        quote="21,362 square feet",
        eff_from=date(2007, 12, 17),
        signed=date(2007, 12, 17),
        inferred=True,
    )
    r = resolve([area], FactType.PREMISES_AREA_SQFT, date(2010, 1, 1))
    assert any("not stated" in n for n in r.notes)


# --- regressions with quotes copied from the real filings (eval questions S1-S4) -----------------


def _real(doc_id, ftype, value, quote, start, eff_from, signed, eff_to=None):
    return Fact(
        id=f"{doc_id}-{ftype.value}-{start}",
        doc_id=doc_id,
        lease_id="L1",
        type=ftype,
        value=value,
        effective_from=eff_from,
        effective_to=eff_to,
        signed_date=signed,
        span=SourceSpan(doc_id=doc_id, quote=quote, char_start=start, char_end=start + len(quote)),
    )


S1_QUOTE = "01/01/09-12/31/09 | $6.50 | $11,571.08 | $138,853.00"
S3_CLEAR = (
    "Approxirna\n\ntely\n\n24,164\n\nsquar\ne\n\nfeet\n\nof\n\na\n\n35,549\n\n"
    "s\nq\nu\nr\na\n\ne\n\n-\n\nf\n\noo\n\nt\n\nbuilding\n\n."
)
S3_GARBLED = "Approx. 24,16-1\n\nRSF"


def _s3_fact(doc_id, value, quote, start):
    signed = date(2019, 2, 13)
    return _real(doc_id, FactType.PREMISES_AREA_SQFT, value, quote, start, signed, signed)


def test_real_s1_rent_row_is_parsed_and_resolved(profiles):
    fact = build_fact(
        {
            "type": "monthly_base_rent",
            "value": 11571.08,
            "quote": S1_QUOTE,
            "effective_from": "2009-01-01",
            "effective_to": "2009-12-31",
        },
        profile=profiles[1],
        text=S1_QUOTE,
    )
    assert fact is not None  # the hyphens in the date range are not part of the rent
    r = resolve([fact], FactType.MONTHLY_BASE_RENT, date(2009, 6, 1))
    assert (r.status, r.facts[0].value) == ("answered", 11571.08)


def test_real_s2_later_amendment_sets_expiration():
    kind = FactType.EXPIRATION_DATE
    old = _real(
        "D06",
        kind,
        "2009-03-31",
        "Section J is hereby amended\n\nto provide that the Lease Term shall be extended "
        "through and including March\n\n31, 2009.",
        1207,
        date(2002, 7, 31),
        date(2002, 7, 31),
    )
    new = _real(
        "D17",
        kind,
        "2015-12-31",
        "The Term of the Lease shall expire on December 31, 2015 (the “Expiration Date”).",
        2623,
        date(2013, 1, 1),
        date(2012, 7, 16),
        eff_to=date(2015, 12, 31),
    )
    r = resolve([old, new], kind, date(2013, 6, 1))
    assert (r.status, r.facts[0].doc_id, r.facts[0].value) == ("answered", "D17", "2015-12-31")


@pytest.mark.parametrize("value", [24161, "24,16-1", "24 161"])
def test_real_s3_garbled_area_is_rejected(profiles, value):
    dropped: list[str] = []
    raw = {"type": "premises_area_sqft", "value": value, "quote": S3_GARBLED}
    assert build_fact(raw, profile=profiles[1], text=S3_GARBLED, dropped=dropped) is None
    assert dropped == ["malformed number"]


def test_real_s3_clearest_mention_wins_within_one_document():
    # Both are given to the resolver, as with facts cached before the extraction check existed.
    facts = [
        _s3_fact("D02", 24161.0, S3_GARBLED, 195064),
        _s3_fact("D02", 24164.0, S3_CLEAR, 1017),
    ]
    r = resolve(facts, FactType.PREMISES_AREA_SQFT, date(2022, 1, 1))
    assert (r.status, r.facts[0].value) == ("answered", 24164.0)
    assert "document states more than one value; used the clearest mention" in r.notes


def test_real_s3_disagreement_between_documents_is_still_a_conflict():
    facts = [
        _s3_fact("D02", 24164.0, S3_CLEAR, 1017),
        _s3_fact("D99", 24161.0, S3_GARBLED, 195064),
    ]
    r = resolve(facts, FactType.PREMISES_AREA_SQFT, date(2022, 1, 1))
    assert r.status == "conflicting"


def test_real_s4_security_deposit_is_not_found():
    rent = _real(
        "D20",
        FactType.MONTHLY_BASE_RENT,
        11571.08,
        S1_QUOTE,
        1792,
        date(2009, 1, 1),
        date(2007, 12, 17),
    )
    r = resolve([rent], FactType.SECURITY_DEPOSIT, date(2026, 11, 28))
    assert (r.status, r.facts) == ("not_found", [])


# --- expiration dates never end by themselves ---------------------------------------------------


def _expiry(doc_id, value, signed, eff_from=None, eff_to=None):
    kind = FactType.EXPIRATION_DATE
    return _real(doc_id, kind, value, f"ending {value}", 1, eff_from or signed, signed, eff_to)


def _chain():
    return [
        _expiry("D05", "2008-12-31", date(2003, 12, 1)),
        # effective_to equal to the expiration itself, as cached from the Third Amendment
        _expiry("D20", "2015-12-31", date(2007, 12, 17), date(2009, 1, 1), date(2015, 12, 31)),
    ]


def test_older_expiration_is_never_revived():
    r = resolve(_chain(), FactType.EXPIRATION_DATE, date(2019, 6, 1))
    assert (r.status, r.facts[0].value) == ("answered", "2015-12-31")
    assert any("term has passed" in n for n in r.notes)


def test_running_term_has_no_passed_note():
    r = resolve(_chain(), FactType.EXPIRATION_DATE, date(2015, 12, 31))
    assert not any("passed" in n for n in r.notes)


def test_commencement_date_does_not_end_by_itself():
    d = date(2009, 1, 1)
    fact = _real("D20", FactType.COMMENCEMENT_DATE, "2009-01-01", "commencing", 1, d, d, eff_to=d)
    assert resolve([fact], FactType.COMMENCEMENT_DATE, date(2012, 1, 1)).status == "answered"


# --- cover pages and abatements -----------------------------------------------------------------


def test_cover_page_is_ignored_when_lease_text_states_the_fact():
    cover = _expiry("D03", "2026-03-31", date(2020, 3, 2)).model_copy(
        update={"authoritative": False}
    )
    r = resolve([*_chain(), cover], FactType.EXPIRATION_DATE, date(2021, 6, 1))
    assert r.facts[0].doc_id == "D20"
    # ... and used only when nothing else states that fact type
    only = resolve([cover], FactType.EXPIRATION_DATE, date(2021, 6, 1))
    assert only.facts[0].doc_id == "D03"


def test_cover_page_never_answers_rent():
    d = date(2020, 3, 2)
    cover = _real("D03", FactType.MONTHLY_BASE_RENT, 14241.33, "rent", 1, d, d).model_copy(
        update={"authoritative": False}
    )
    assert resolve([cover], FactType.MONTHLY_BASE_RENT, date(2021, 6, 1)).status == "not_found"


def test_zero_rent_is_never_an_answer():
    d = date(2023, 10, 24)
    abated = _real("D11", FactType.MONTHLY_BASE_RENT, 0.0, "$ | 0.00*", 1, d, d)
    assert resolve([abated], FactType.MONTHLY_BASE_RENT, date(2024, 1, 1)).status == "not_found"


# --- deletions and replacements (real wording) ---------------------------------------------------

D11_DELETED = (
    "Section 59 of the Lease and the AIRCR Option to Extend - Standard Lease Addendum attached to "
    "the Lease Form are hereby deleted in their entirety."
)
D11_NEW = (
    "Lessee shall have one (1) option to extend the term of the Lease for an additional five (5) "
    "years on the terms and conditions set forth in Exhibit A attached hereto."
)
D02_OPTION = "Lessee shall be granted one (1) option to extend the lease for three (3) years"
D12_DELETED = "Paragraph 56 of the Lease is hereby deleted in its entirety."
D13_VOID = (
    "The parties acknowledge that the option to extend the Lease Term granted to Tenant under "
    "Section 1 of the First Amendment to Lease is hereby rendered null and void."
)
D02_DAY, D11_DAY, D12_DAY = date(2019, 2, 13), date(2023, 10, 24), date(2021, 6, 24)


def _right(doc_id, quote, signed, action="add", kind=FactType.RENEWAL_OPTION, value=None):
    fact = _real(doc_id, kind, quote if value is None else value, quote, 1, signed, signed)
    return fact.model_copy(update={"action": FactAction(action), "id": f"{doc_id}-{action}"})


def _values(facts, as_of, kind=FactType.RENEWAL_OPTION):
    r = resolve(facts, kind, as_of)
    return r, [f.value for f in r.facts]


def test_d11_delete_ends_old_options_and_keeps_its_own_new_one():
    facts = [
        _right("D02", D02_OPTION, D02_DAY),
        _right("D11", D11_DELETED, D11_DAY, "delete"),
        _right("D11", D11_NEW, D11_DAY),
    ]
    assert _values(facts, date(2023, 10, 23))[1] == [D02_OPTION]  # not yet removed
    r, values = _values(facts, date(2025, 4, 1))
    assert (r.status, values) == ("answered", [D11_NEW])
    assert any("D11 removed earlier" in n for n in r.notes)


def test_replace_all_keeps_only_the_new_facts_and_later_ones():
    facts = [
        _right("D02", D02_OPTION, D02_DAY),
        _right("D11", D11_NEW, D11_DAY, "replace_all"),
        _right("D30", "a later extra option", date(2024, 1, 1)),
    ]
    assert _values(facts, date(2025, 4, 1))[1] == [D11_NEW, "a later extra option"]


def test_d12_deleted_allowance_is_not_an_allowance():
    kind = FactType.IMPROVEMENT_ALLOWANCE
    facts = [
        _right("D02", "Tenant Improvement Allowance $24,164.00", D02_DAY, kind=kind, value=24164.0),
        _right("D12", D12_DELETED, D12_DAY, "delete", kind=kind),
    ]
    assert _values(facts, date(2021, 6, 23), kind)[1] == [24164.0]
    r, values = _values(facts, date(2025, 4, 1), kind)
    assert (r.status, values) == ("not_found", [])
    assert any("D12 removed earlier" in n for n in r.notes)


def test_d13_removed_option_ends_the_first_amendment_option():
    d06 = _right("D06", "the option to extend", date(2002, 7, 31))
    facts = [d06, _right("D13", D13_VOID, date(2008, 9, 25), "delete")]
    assert _values(facts, date(2007, 1, 1))[1] == ["the option to extend"]
    r, values = _values(facts, date(2010, 6, 1))
    assert (r.status, values) == ("not_found", [])


def test_removal_touches_only_its_own_type():
    facts = [
        _right("D02", D02_OPTION, D02_DAY),
        _right("D12", D12_DELETED, D12_DAY, "delete", kind=FactType.IMPROVEMENT_ALLOWANCE),
    ]
    assert _values(facts, date(2025, 4, 1))[1] == [D02_OPTION]


def test_cover_page_cannot_remove_a_right():
    removal = _right("D03", D11_DELETED, D11_DAY, "delete").model_copy(
        update={"authoritative": False}
    )
    facts = [_right("D02", D02_OPTION, D02_DAY), removal]
    assert _values(facts, date(2025, 4, 1))[1] == [D02_OPTION]


def test_d04_deletes_the_third_amendments_termination_right():
    kind = FactType.TERMINATION_RIGHT
    d04 = (
        "As of the date of this Fourth Amendment to Lease, Paragraph 6 of the Third Amendment to "
        "Lease is hereby deleted in its entirety and is of no further force or effect."
    )
    facts = [
        _right("D20", "Tenant has a one-time option to cancel", date(2007, 12, 17), kind=kind),
        _right("D04", d04, date(2011, 8, 2), "delete", kind=kind),
    ]
    assert _values(facts, date(2011, 8, 1), kind)[1] == ["Tenant has a one-time option to cancel"]
    r, values = _values(facts, date(2011, 8, 2), kind)
    assert (r.status, values) == ("not_found", [])
    assert r.notes == ["D04 removed earlier termination right terms as of 2011-08-02."]


# --- why no rent applies: a gap between rent periods, or outside them all --------------------------


def _step(doc_id, amount, start, end, signed):
    kind = FactType.MONTHLY_BASE_RENT
    return _real(doc_id, kind, amount, f"rent {amount}", 1, start, signed, end)


def _schedule():
    """Two priced periods with April 2025 unpriced between them, then a later amendment's period."""
    first = date(2024, 1, 1)
    return [
        _step("D11", 100.0, date(2024, 4, 15), date(2025, 3, 14), first),
        _step("D11", 110.0, date(2025, 4, 15), date(2026, 3, 14), first),
        _step("D30", 150.0, date(2027, 1, 1), date(2027, 12, 31), date(2026, 6, 1)),
    ]


@pytest.mark.parametrize(
    ("as_of", "coverage"),
    [
        (date(2025, 3, 15), "gap"),  # first and last day of the unpriced month
        (date(2025, 4, 14), "gap"),
        (date(2024, 2, 1), "outside"),  # signed, but before the first period
        (date(2023, 1, 1), "outside"),  # before anything was signed
        (date(2030, 1, 1), "outside"),  # after the last period
        (date(2026, 4, 1), "outside"),  # the later period is not signed yet: nothing around it
        (date(2026, 7, 1), "gap"),  # ... and once it is signed, the date lies between two
    ],
)
def test_missing_rent_is_a_gap_only_with_rent_periods_on_both_sides(as_of, coverage):
    r = resolve(_schedule(), FactType.MONTHLY_BASE_RENT, as_of)
    assert (r.status, r.rent_coverage) == ("not_found", coverage)


def test_rent_coverage_is_only_reported_for_missing_rent():
    assert resolve(_schedule(), FactType.MONTHLY_BASE_RENT, date(2024, 5, 1)).rent_coverage is None
    assert resolve([], FactType.MONTHLY_BASE_RENT, date(2024, 5, 1)).rent_coverage is None
    assert resolve(_schedule(), FactType.SECURITY_DEPOSIT, date(2025, 3, 20)).rent_coverage is None
    # a cover page or an abated "0" is not a rent period
    cover = _schedule()[0].model_copy(update={"authoritative": False})
    assert resolve([cover], FactType.MONTHLY_BASE_RENT, date(2030, 1, 1)).rent_coverage is None
