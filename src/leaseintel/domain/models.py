"""Domain models. Pure data: no I/O, no framework imports."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator


def coerce_date(value: Any) -> date | None:
    """Accept ISO strings / dates / None; anything unparseable becomes None."""
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


class DocType(StrEnum):
    ORIGINAL_LEASE = "original_lease"
    AMENDMENT = "amendment"
    OTHER_LEASE_DOC = "other_lease_doc"  # assignment, consent, notice, estoppel...
    NOT_A_LEASE = "not_a_lease"
    UNKNOWN = "unknown"


class FactType(StrEnum):
    LANDLORD = "landlord"
    TENANT = "tenant"
    PREMISES_ADDRESS = "premises_address"
    PREMISES_AREA_SQFT = "premises_area_sqft"
    COMMENCEMENT_DATE = "commencement_date"
    EXPIRATION_DATE = "expiration_date"
    MONTHLY_BASE_RENT = "monthly_base_rent"
    SECURITY_DEPOSIT = "security_deposit"
    TENANT_SHARE_PCT = "tenant_share_pct"
    PARKING_SPACES = "parking_spaces"
    RENEWAL_OPTION = "renewal_option"
    TERMINATION_RIGHT = "termination_right"
    EXPANSION_OPTION = "expansion_option"
    IMPROVEMENT_ALLOWANCE = "improvement_allowance"


# Fact types where several facts can hold at the same time (all applicable ones are returned).
MULTI_VALUED: frozenset[FactType] = frozenset(
    {
        FactType.RENEWAL_OPTION,
        FactType.TERMINATION_RIGHT,
        FactType.EXPANSION_OPTION,
        FactType.IMPROVEMENT_ALLOWANCE,
    }
)


class FactAction(StrEnum):
    """What a fact does to earlier facts of its type. Only MULTI_VALUED types use non-ADD."""

    ADD = "add"
    REPLACE_ALL = "replace_all"  # a new term that ends every earlier one
    DELETE = "delete"  # ends every earlier term and states none


# Dates that stay true until a later document replaces them: their own `effective_to` is ignored.
NEVER_SELF_EXPIRING: frozenset[FactType] = frozenset(
    {FactType.EXPIRATION_DATE, FactType.COMMENCEMENT_DATE}
)

# Key used in the API answer's "values" object for each fact type.
VALUE_KEYS: dict[FactType, str] = {
    FactType.LANDLORD: "landlord",
    FactType.TENANT: "tenant",
    FactType.PREMISES_ADDRESS: "premises_address",
    FactType.PREMISES_AREA_SQFT: "rentable_area_sqft",
    FactType.COMMENCEMENT_DATE: "commencement_date",
    FactType.EXPIRATION_DATE: "expiration_date",
    FactType.MONTHLY_BASE_RENT: "monthly_base_rent_usd",
    FactType.SECURITY_DEPOSIT: "security_deposit_usd",
    FactType.TENANT_SHARE_PCT: "tenant_share_pct",
    FactType.PARKING_SPACES: "parking_spaces",
    FactType.RENEWAL_OPTION: "renewal_options",
    FactType.TERMINATION_RIGHT: "termination_rights",
    FactType.EXPANSION_OPTION: "expansion_options",
    FactType.IMPROVEMENT_ALLOWANCE: "improvement_allowances",
}


class SourceSpan(BaseModel):
    """Where a fact (or answer) came from: an exact quote located in the cleaned text."""

    doc_id: str
    quote: str
    char_start: int
    char_end: int
    location: str | None = None


class Fact(BaseModel):
    id: str
    doc_id: str
    lease_id: str = ""  # assigned when documents are linked into leases
    type: FactType
    value: str | float | int
    unit: str | None = None
    # Validity window of the fact in the real world (NOT the signing date).
    effective_from: date | None = None
    effective_to: date | None = None
    effective_inferred: bool = False  # True when we defaulted to the document's own date
    signed_date: date | None = None  # when the source document was signed / dated
    authoritative: bool = True  # False for facts from cover pages and other non-lease-text docs
    action: FactAction = FactAction.ADD
    span: SourceSpan
    note: str | None = None

    @field_validator("effective_from", "effective_to", "signed_date", mode="before")
    @classmethod
    def coerce_dates(cls, v: Any) -> date | None:
        return coerce_date(v)


class SuccessionEdge(BaseModel):
    """`old` party was succeeded by `new` party (e.g. a name change or sale)."""

    old: str
    new: str


class DocumentProfile(BaseModel):
    """What a document *is* and how it relates to others."""

    doc_id: str
    url: str = ""
    filer_cik: str | None = None
    title: str = ""
    doc_type: DocType = DocType.UNKNOWN
    relevant: bool = True
    tenant: str | None = None
    landlord: str | None = None
    premises: str | None = None  # the leased premises only, not a party's HQ address
    signed_date: date | None = None
    effective_date: date | None = None
    original_lease_date: date | None = None  # date of the base lease this doc belongs to
    amendment_ordinal: int | None = None
    amends: list[str] = Field(default_factory=list)  # free-text references, kept for the timeline
    succession: list[SuccessionEdge] = Field(default_factory=list)
    summary: str = ""
    original_doc_type: DocType | None = None  # what profiling said, if doc_type was overridden
    manual_correction: str | None = None  # why a person changed the cached profile
    duplicate_of: str | None = None  # doc_id of the primary copy with identical text

    @field_validator("signed_date", "effective_date", "original_lease_date", mode="before")
    @classmethod
    def coerce_dates(cls, v: Any) -> date | None:
        return coerce_date(v)

    @property
    def sort_date(self) -> date:
        return self.effective_date or self.signed_date or date.min


class Lease(BaseModel):
    id: str
    filer_cik: str | None = None
    original_lease_date: date | None = None
    tenant_names: list[str] = Field(default_factory=list)
    landlord_names: list[str] = Field(default_factory=list)
    premises_text: str = ""
    doc_ids: list[str] = Field(default_factory=list)  # ordered oldest -> newest


class Source(BaseModel):
    doc_id: str
    quote: str
    location: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    signed_date: date | None = None  # of the quoted document


class FactRef(BaseModel):
    """A fact as listed under "how this was determined"."""

    type: FactType
    value: str | float | int
    doc_id: str
    signed_date: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    quote: str


class NotFoundReason(StrEnum):
    """Why an answer is `not_found`, so that a client need not read the sentence to tell."""

    NOT_FOUND = "not_found"  # no matching lease, or no document states the term for that date
    REMOVED_TERM = "removed_term"  # a later document removed every term asked about
    NEEDS_DATE = "needs_date"  # the question has an ambiguous date, such as 03/04/2009
    MULTIPLE_COMPANIES = "multiple_companies"
    # a quote the answer relies on could not be found in the stored text, so nothing is stated
    SOURCE_UNAVAILABLE = "source_unavailable"
    # status `conflicting`: one document gives two dates and nothing says which applies
    MULTIPLE_VALUES_SAME_DOCUMENT = "multiple_values_same_document"
    ERROR = "error"  # the answer could not be completed


class Answer(BaseModel):
    question_id: str = ""
    answer: str
    as_of_date: date | None = None
    # the date the facts were resolved for: given, read from the question, or today
    resolved_as_of: date | None = None
    headline: str | None = None  # the value alone, formatted; set only when answered
    # today's date, set only when it was used because no date was given or found in the question
    assumed_today: date | None = None
    # set when the question named a time that could not be used, so that today was used instead
    date_warning: str | None = None
    # the words of the question when the date was inferred from a month or a year ("in 2009")
    inferred_date_from: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    status: str = "not_found"  # answered | not_found | conflicting
    # set when status is not_found, and for a conflict inside one document
    reason: NotFoundReason | None = None
    sources: list[Source] = Field(default_factory=list)
    facts_used: list[FactRef] = Field(default_factory=list)
    superseded: list[FactRef] = Field(default_factory=list)  # overridden or removed on that date
    # passages shown when nothing was found; never evidence for an answer
    closest_text: list[Source] = Field(default_factory=list)
    notes: str = ""
    lease_id: str | None = None
    error: str | None = None
