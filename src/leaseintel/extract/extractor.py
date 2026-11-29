"""Step 3: structured fact extraction with verified citations.

Trust model: the LLM proposes facts, code disposes. A fact is kept only if
  1. its type is known and its value parses,
  2. its quote can be located verbatim in the cleaned document text.
That gives every fact exact character offsets and makes hallucinated citations impossible.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from leaseintel.domain.models import (
    MULTI_VALUED,
    NEVER_SELF_EXPIRING,
    DocType,
    DocumentProfile,
    Fact,
    FactAction,
    FactType,
    SourceSpan,
    coerce_date,
)
from leaseintel.llm.client import LLM
from leaseintel.util.concurrency import run_bounded
from leaseintel.util.text import locate_quote, readable_quote, split_windows

log = logging.getLogger(__name__)

NUMERIC = {
    FactType.PREMISES_AREA_SQFT,
    FactType.MONTHLY_BASE_RENT,
    FactType.SECURITY_DEPOSIT,
    FactType.TENANT_SHARE_PCT,
    FactType.PARKING_SPACES,
    FactType.IMPROVEMENT_ALLOWANCE,
}
DATES = {FactType.COMMENCEMENT_DATE, FactType.EXPIRATION_DATE}

SYSTEM = """You extract lease facts from ONE document. Use ONLY the text given.
Never use outside knowledge and never guess. If a fact is not stated, do not emit it.
Return JSON: {"facts": [ ... ]}. Each fact:
  type: one of landlord, tenant, premises_address, premises_area_sqft, commencement_date,
        expiration_date, monthly_base_rent, security_deposit, tenant_share_pct, parking_spaces,
        renewal_option, termination_right, expansion_option, improvement_allowance
  value: number for monthly_base_rent (USD per MONTH), security_deposit (USD),
         premises_area_sqft, tenant_share_pct, parking_spaces, improvement_allowance (USD);
         ISO date YYYY-MM-DD for commencement_date and expiration_date;
         short text for the rest (for options and rights: one sentence summarising the right,
         including notice deadlines and fees)
  effective_from: ISO date from which this value applies, if the document states it, else null
  effective_to: ISO date until which this value applies, if stated, else null
  quote: an EXACT, contiguous excerpt (max 300 chars) copied character-for-character from the text
         that proves the fact. Do not fix typos or spacing. Do not stitch separate passages.
         Quote ONE contiguous passage, never use '...' to skip text; for long clauses quote the
         single sentence stating the term.
  note: optional short caveat
  action: only for renewal_option, termination_right, expansion_option, improvement_allowance:
          "add" (the default) states a term. "delete" means this document removes the earlier terms
          of that type and the quoted sentence gives nothing new. "replace_all" means the quoted
          text states a new term that replaces every earlier term of that type.
          For "delete" and "replace_all" the quote MUST contain the removing words (such as
          "deleted", "null and void", "hereby terminated", "replaced", "in its entirety",
          "no further force"). A removal is a change: emit it. If the removing words and the new
          term are in different sentences, emit a "delete" fact and a separate "add" fact.
          Never use them for a condition that might happen later, or for a removal of anything else.
Rules:
  * Rent schedules: emit ONE monthly_base_rent fact per rent period, each with effective_from and
    effective_to. If a table gives annual rent only, divide by 12 and say so in note.
  * Amendments: emit only what THIS document changes or restates. Silence means "unchanged".
  * An amendment that adds or reduces space states the NEW total premises_area_sqft.
  * Expiration: emit expiration_date whenever this document sets or extends the term;
    effective_from is when the extension/amendment takes effect.
  * Commencement: commencement_date is the first start of the lease term only, never the start of
    an extension or amendment term.
"""


@dataclass
class ExtractionReport:
    facts: list[Fact] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)  # one reason per rejected fact
    failed_windows: int = 0
    errors: list[BaseException] = field(default_factory=list)  # why windows failed
    rejected: list[tuple[str, Any]] = field(default_factory=list)  # (reason, model proposal)

    @property
    def complete(self) -> bool:
        return self.failed_windows == 0


MALFORMED_NUMBER = "malformed number"
RENT_ABATEMENT = "rent abatement is not a rent of 0"
DATE_NOT_IN_QUOTE = "expiration date not in quote"
# In an amendment, "commencing on X" starts an extension or amendment term, not the lease.
NOT_FIRST_COMMENCEMENT = "commencement date is only taken from the original lease"
DELETED_PROVISION = "describes a deleted provision, not a right"
_RIGHTS = {FactType.RENEWAL_OPTION, FactType.TERMINATION_RIGHT, FactType.EXPANSION_OPTION}
# "deleted and replaced" restates a right, so it does not count. "terminated" and "null and void"
# count only when declared: "may be terminated" or "shall be null and void if" belong to live rights.
_DELETION = re.compile(
    r"no\s+further\s+force"
    r"|\bdelet(?:ed?|es|ion)\b(?!\s+and\s+(?:is\s+)?replaced)"
    r"|\brescinded\b"
    r"|\b(?:is|are|hereby)\s+(?:(?:rendered|deemed|declared)\s+)?null\s+and\s+void"
    r"|\bhereby\s+(?:\w+\s+and\s+)?terminated\b"
    r"|\b(?:options?|rights?)\s+(?:is|are|has\s+been|have\s+been)\s+terminated\b",
    re.IGNORECASE,
)
# A "delete" or "replace_all" is accepted only if its quote says so. This checks the wording, not
# what the wording refers to.
_REMOVAL_WORDING = re.compile(
    r"\bdeleted\b|\breplaced\b|\bhereby\s+terminated\b|\bin\s+(?:its|their)\s+entirety\b"
    r"|\bno\s+further\s+force\b"
    r"|\b(?:is|are|hereby)\s+(?:(?:rendered|deemed|declared)\s+)?null\s+and\s+void\b",
    re.IGNORECASE,
)
_VOIDING = re.compile(r"\bnull\s+and\s+void\b|\bno\s+further\s+force\b", re.IGNORECASE)
UNKNOWN_ACTION = "unknown action"
MALFORMED_PROPOSAL = "malformed proposal"
NOT_REMOVABLE = "removal is only handled for options, rights and allowances"
NO_REMOVAL_WORDING = "no deletion or replacement wording in quote"
NOTHING_NEW = "a replacement must state a new term"
ZERO_ALLOWANCE = "a removed allowance is not an allowance of 0"
_MONTHS = (
    "january february march april may june july august september october november december"
).split()
_CLEAN_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?")
_NUMBER_RUN = re.compile(r"\d(?:[\d,.\-]*\d)?")


def _to_float(token: str) -> float | None:
    return float(token.replace(",", "")) if _CLEAN_NUMBER.fullmatch(token) else None


def _parse_number(value: Any) -> float | None:
    """Strict: allows a currency prefix or percent sign, never strips characters inside."""
    if isinstance(value, (int, float)):
        return float(value)
    token = str(value).strip().removeprefix("USD").strip().removeprefix("$").removesuffix("%")
    return _to_float(token.strip())


def _is_stated_with_spaces(value: float, quote: str) -> bool:
    """True if the quote holds this exact number with only whitespace inserted by conversion,
    e.g. "$112 , 4 41 . 41". A comma or decimal point is required, so that two neighbouring
    numbers such as "24 161" are never joined.
    """
    whole, _, fraction = f"{value:.4f}".rstrip("0").partition(".")
    decimals = r"\s*\.\s*" + r"\s*".join(fraction) if fraction else r"(?:\s*\.\s*0)?"
    for integer in (f"{int(whole):,}", whole):
        pattern = r"\s*".join(map(re.escape, integer)) + decimals + r"(?:\s*0)*(?!\s*[.,]?\s*\d)"
        for match in re.finditer(pattern, quote):
            starts_inside_a_number = quote[: match.start()].rstrip()[-1:] in set("0123456789,.")
            if not starts_inside_a_number and re.search(r"[.,]", match.group()):
                return True
    return False


def date_in_quote(day: date, quote: str) -> bool:
    """True if the quote itself writes this date out. A date the model worked out does not count.

    Whitespace is ignored, because converted filings break dates across lines.
    """
    compact = "".join(quote.split()).lower()
    name = _MONTHS[day.month - 1]
    month = rf"(?:{name}|{name[:3]}\.?)"
    number = rf"0?{day.day}(?:st|nd|rd|th)?"
    short_year = f"(?:{day.year}|{day.year % 100:02d})"
    forms = (
        rf"{month}{number},?{day.year}",
        rf"(?<!\d){number}(?:dayof)?{month},?{day.year}",
        rf"(?<!\d)0?{day.month}/0?{day.day}/{short_year}",
        rf"(?<!\d){day.isoformat()}",
    )
    return any(re.search(form + r"(?!\d)", compact) for form in forms)


def _number_is_malformed(value: float, quote: str) -> bool:
    """True if the quote's version of this number is garbled, e.g. "24,16-1" for 24161.

    Stray whitespace is tolerated (see above); stray hyphens, letters or periods are not.
    A value that is simply absent (annual rent / 12, a number written in words) is allowed,
    unless the quote holds a broken comma-grouped number it may have been "repaired" from.
    """
    if _is_stated_with_spaces(value, quote):
        return False
    broken: list[str] = []
    for run in _NUMBER_RUN.findall(quote):
        numbers = [_to_float(part) for part in run.split("-")]  # "5,000-10,000" is a range
        if any(n is None for n in numbers):
            broken.append(run)
        elif any(abs(n - value) < 0.005 for n in numbers if n is not None):
            return False  # stated cleanly
    digits = str(int(value)) if value.is_integer() else f"{value:.2f}".replace(".", "")
    stray = r"(?:[\s,.\-]|(?<=\d)[A-Za-z](?=\d))*"  # includes a letter wedged between digits
    spaced = r"(?<!\d)" + stray.join(digits) + r"(?!\d)"
    if any(not _CLEAN_NUMBER.fullmatch(m) for m in re.findall(spaced, quote)):
        return True
    # a spaced dollar amount that is not this value must not pass as a "derived" one
    spaced_amount = re.search(r"\$\s*\d+\s+,(?!\s*\d{4})", quote)
    # A broken token is judged whole: "8.790" inside "8.790.00" must not count as a match.
    return spaced_amount is not None or any("," in run or run.count(".") > 1 for run in broken)


def _fact_id(doc_id: str, ftype: str, start: int, eff: date | None, value: object) -> str:
    raw = f"{doc_id}|{ftype}|{start}|{eff}|{value}"
    return f"{doc_id}-{hashlib.sha1(raw.encode()).hexdigest()[:10]}"  # noqa: S324 - not security


def build_fact(
    raw: dict[str, Any],
    *,
    profile: DocumentProfile,
    text: str,
    dropped: list[str] | None = None,
) -> Fact | None:
    """Validate one proposed fact. Returns None if it cannot be trusted.

    The reason for a rejection, where there is a specific one, is appended to `dropped`.
    """
    try:
        ftype = FactType(str(raw.get("type", "")).strip())
    except ValueError:
        return None

    def reject(reason: str) -> None:
        if dropped is not None:
            dropped.append(reason)

    try:
        action = FactAction(str(raw.get("action") or "add").strip().lower())
    except ValueError:
        return reject(UNKNOWN_ACTION)
    if action != FactAction.ADD and ftype not in MULTI_VALUED:
        return reject(NOT_REMOVABLE)

    value: str | float | int | None = raw.get("value")
    if action == FactAction.DELETE:
        value = ""  # a deletion states nothing; its value becomes the quote below
    elif value is None or str(value).strip() == "":
        return None
    elif ftype in NUMERIC:
        value = _parse_number(value)
        if value is None:
            if dropped is not None:
                dropped.append(MALFORMED_NUMBER)
            return None
        if ftype == FactType.MONTHLY_BASE_RENT and value == 0:
            if dropped is not None:
                dropped.append(RENT_ABATEMENT)
            return None
        if ftype == FactType.IMPROVEMENT_ALLOWANCE and value == 0:
            return reject(ZERO_ALLOWANCE)
    elif ftype in DATES:
        parsed = coerce_date(value)
        if parsed is None:
            return None
        value = parsed.isoformat()
    else:
        value = str(value).strip()

    if ftype == FactType.COMMENCEMENT_DATE and profile.doc_type != DocType.ORIGINAL_LEASE:
        if dropped is not None:
            dropped.append(NOT_FIRST_COMMENCEMENT)
        return None

    quote = str(raw.get("quote") or "")
    span = locate_quote(text, quote)
    if span is None:
        return None
    if isinstance(value, float) and _number_is_malformed(value, text[span[0] : span[1]]):
        if dropped is not None:
            dropped.append(MALFORMED_NUMBER)
        return None
    if ftype == FactType.EXPIRATION_DATE and not date_in_quote(
        date.fromisoformat(str(value)), text[span[0] : span[1]]
    ):
        if dropped is not None:
            dropped.append(DATE_NOT_IN_QUOTE)
        return None

    said = readable_quote(text[span[0] : span[1]])
    if action == FactAction.ADD:
        if ftype in _RIGHTS and _DELETION.search(f"{value} {said}"):
            return reject(DELETED_PROVISION)
    elif not _REMOVAL_WORDING.search(said):
        return reject(NO_REMOVAL_WORDING)
    elif action == FactAction.REPLACE_ALL and _VOIDING.search(said) and "replaced" not in said:
        return reject(NOTHING_NEW)

    # Code cannot tell whether a summary is supported, so these values are the quote itself.
    if action == FactAction.DELETE or ftype == FactType.RENEWAL_OPTION:
        value = said

    eff_from = coerce_date(raw.get("effective_from"))
    eff_to = None if ftype in NEVER_SELF_EXPIRING else coerce_date(raw.get("effective_to"))
    inferred = False
    if action != FactAction.ADD:  # a removal takes effect with its document, and does not end
        eff_from, eff_to = profile.effective_date or profile.signed_date, None
    elif eff_from is None:
        eff_from = profile.effective_date or profile.signed_date
        inferred = eff_from is not None
    id_kind = ftype.value if action == FactAction.ADD else f"{ftype.value}:{action.value}"
    return Fact(
        id=_fact_id(profile.doc_id, id_kind, span[0], eff_from, value),
        action=action,
        doc_id=profile.doc_id,
        type=ftype,
        value=value,
        unit={"monthly_base_rent": "USD/month", "premises_area_sqft": "sq ft"}.get(ftype.value),
        effective_from=eff_from,
        effective_to=eff_to,
        effective_inferred=inferred,
        signed_date=profile.signed_date,
        span=SourceSpan(
            doc_id=profile.doc_id,
            quote=text[span[0] : span[1]],
            char_start=span[0],
            char_end=span[1],
            location=_location_hint(text, span[0]),
        ),
        # an optional caveat: one that is not text is left out, and the verified fact is kept
        note=note if isinstance(note := raw.get("note"), str) else None,
    )


_SECTION = re.compile(r"(?m)^\s*((?:section|article)\s+[\w.]+|\d+(?:\.\d+)*\.?)\s")


def _location_hint(text: str, pos: int) -> str:
    """Nearest preceding section number, plus the character offset (always available)."""
    matches = list(_SECTION.finditer(text, 0, pos))
    section = matches[-1].group(1).strip() if matches else None
    return f"{section}, char {pos}" if section else f"char {pos}"


class FactExtractor:
    def __init__(self, llm: LLM, *, concurrency: int = 3, window_timeout_s: float = 120.0) -> None:
        self._llm = llm
        self._concurrency = concurrency
        self._timeout = window_timeout_s

    async def extract(
        self,
        profile: DocumentProfile,
        text: str,
        *,
        types: Collection[FactType] | None = None,
    ) -> ExtractionReport:
        """Extract every fact type, or only `types` (asked of the model and enforced here)."""
        windows = split_windows(text)
        header = (
            f"Document {profile.doc_id}: {profile.title or profile.doc_type.value}. "
            f"Signed {profile.signed_date}, effective {profile.effective_date}.\n\n"
        )
        if types:
            wanted = ", ".join(sorted(t.value for t in types))
            header += f"Emit ONLY facts of these types, and no others: {wanted}.\n\n"
        jobs = {
            i: (lambda body=body: self._llm.complete_json(system=SYSTEM, user=header + body))
            for i, (_, body) in enumerate(windows)
        }
        outcomes = await run_bounded(jobs, limit=self._concurrency, timeout_s=self._timeout)

        report = ExtractionReport()
        seen: set[tuple[Any, ...]] = set()
        for i in sorted(outcomes):
            outcome = outcomes[i]
            proposals = (
                outcome.value.get("facts") or []
                if outcome.ok and outcome.value is not None
                else None
            )
            if not isinstance(
                proposals, list
            ):  # failed, or not a list: the window is retried later
                report.failed_windows += 1
                report.errors.append(outcome.error or ValueError("`facts` is not a list"))
                log.warning(
                    "extraction window %d of %s failed: %s",
                    i,
                    profile.doc_id,
                    outcome.error or "`facts` is not a list",
                )
                continue
            for raw in proposals:
                try:
                    self._take(raw, profile, text, types, report, seen)
                except Exception:  # noqa: BLE001 - one bad proposal must not end the run
                    log.warning(
                        "a proposal from %s could not be read", profile.doc_id, exc_info=True
                    )
                    report.dropped.append(MALFORMED_PROPOSAL)
                    report.rejected.append((MALFORMED_PROPOSAL, raw))
        return report

    @staticmethod
    def _take(
        raw: Any,
        profile: DocumentProfile,
        text: str,
        types: Collection[FactType] | None,
        report: ExtractionReport,
        seen: set[tuple[Any, ...]],
    ) -> None:
        """Add one proposed fact to the report, as accepted or as rejected."""
        if types and isinstance(raw, dict) and raw.get("type") not in set(types):
            return  # not asked for
        reasons: list[str] = []
        fact = (
            build_fact(raw, profile=profile, text=text, dropped=reasons)
            if isinstance(raw, dict)
            else None
        )
        if fact is None:
            reason = reasons[0] if reasons else "unverifiable"
            report.dropped.append(reason)
            report.rejected.append((reason, raw))
            log.info("dropped a fact from %s: %s", profile.doc_id, reason)
            return
        key = (fact.type, fact.action, fact.value, fact.effective_from, fact.span.char_start)
        if key not in seen:  # overlapping windows can repeat a fact
            seen.add(key)
            report.facts.append(fact)
