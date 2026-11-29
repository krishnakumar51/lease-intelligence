"""The question-answering agent, as an explicit LangGraph state machine.

  interpret -> locate_lease -> resolve_date -> resolve_facts -> retrieve_text -> compose -> verify
                    |               |
                    +---------------+--> finalize   (no lease, two companies, or a date is needed)

Every node is small and takes its dependencies from `AgentDeps`, so each can be tested alone.
The LLM only helps with ambiguity and, if enabled, phrasing; values and citations come from the graph.
"""

# Nodes run in a fixed order; keys read below are set by earlier nodes (total=False is LangGraph partial state).
# pyright: reportTypedDictNotRequiredAccess=false

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from leaseintel.agent import compose, interpret
from leaseintel.asof.resolver import Resolution, resolve
from leaseintel.domain.models import (
    Answer,
    DocType,
    DocumentProfile,
    FactType,
    Lease,
    NotFoundReason,
    Source,
)
from leaseintel.graph.store import GraphStore
from leaseintel.llm.client import LLM
from leaseintel.retrieval.bm25 import Passage
from leaseintel.util.dates import AMBIGUOUS, IMPOSSIBLE, inferred_note, problem_message
from leaseintel.util.text import citation_location, display_clean, locate_quote

log = logging.getLogger(__name__)


class PassageSearch(Protocol):
    def search(self, query: str, doc_ids: list[str], k: int = 5) -> list[Passage]: ...


@dataclass
class AgentDeps:
    graph: GraphStore
    load_text: Callable[[str], str]
    retriever: PassageSearch
    llm: LLM | None = None
    polish: bool = False  # rephrase answers with the LLM; the draft is the default
    today: Callable[[], date] = date.today


class AgentState(TypedDict, total=False):
    question_id: str
    question: str
    as_of_given: date | None
    as_of: date
    fact_types: list[FactType]
    lease: Lease | None
    time_ref: interpret.TimeReference | None
    clarification: str  # set when the question cannot be answered as asked
    reason: NotFoundReason  # why the question cannot be answered as asked
    date_from_question: bool  # the as-of date was read from the question text
    assumed_today: date | None
    date_warning: str  # why today was used although the question named another time
    inferred_date_from: str  # the words a month's or a year's first day was read from
    no_period_document: bool  # the question names an original lease year no filing is from
    closest_text: list[Source]
    resolutions: dict[FactType, Resolution]
    notes: list[str]
    answer: Answer


class LeaseAgent:
    def __init__(self, deps: AgentDeps, *, deadline_s: float = 90.0) -> None:
        self._d = deps
        self._deadline_s = deadline_s
        self._graph = self._build()

    # ------------------------------------------------------------------ API
    async def ask(
        self,
        question: str,
        as_of: date | None = None,
        question_id: str = "",
        *,
        as_of_inferred_from: str | None = None,
    ) -> Answer:
        """`as_of_inferred_from`: what the caller wrote, if `as_of` is the first day of a month or
        year it named."""
        notes = []
        if as_of is not None and as_of_inferred_from:
            notes.append(f"In as_of_date, {inferred_note(as_of_inferred_from, as_of)}.")
        state: AgentState = {
            "question_id": question_id,
            "question": question,
            "as_of_given": as_of,
            "notes": notes,
        }
        try:
            async with asyncio.timeout(self._deadline_s):
                result = await self._graph.ainvoke(state)
            # cleaned last: quotes are verified against the unchanged text first. `sources` are
            # left as they are: each quote is exactly the stored text at its offsets.
            answer = result["answer"]
            shown = display_clean(answer.model_dump(exclude={"sources"}))
            return Answer.model_validate({**shown, "sources": answer.sources})
        except TimeoutError:
            return Answer(
                question_id=question_id,
                answer="The system did not finish in time. Please try again.",
                as_of_date=as_of,
                status="not_found",
                reason=NotFoundReason.ERROR,
                notes=f"timeout after {self._deadline_s}s",
                error="timeout",
            )

    # ---------------------------------------------------------------- build
    def _build(self):  # noqa: ANN202
        g = StateGraph(AgentState)
        g.add_node("interpret", self._interpret)
        g.add_node("locate_lease", self._locate_lease)
        g.add_node("resolve_date", self._resolve_date)
        g.add_node("resolve_facts", self._resolve_facts)
        g.add_node("retrieve_text", self._retrieve_text)
        g.add_node("compose", self._compose)
        g.add_node("verify", self._verify)
        g.add_node("finalize", self._finalize)
        g.add_edge(START, "interpret")
        g.add_edge("interpret", "locate_lease")
        g.add_conditional_edges(
            "locate_lease",
            lambda s: "resolve_date" if s.get("lease") else "finalize",
            {"resolve_date": "resolve_date", "finalize": "finalize"},
        )
        g.add_conditional_edges(
            "resolve_date",
            lambda s: "finalize" if s.get("clarification") else "resolve_facts",
            {"resolve_facts": "resolve_facts", "finalize": "finalize"},
        )
        g.add_edge("resolve_facts", "retrieve_text")
        g.add_edge("retrieve_text", "compose")
        g.add_edge("compose", "verify")
        g.add_edge("verify", END)
        g.add_edge("finalize", END)
        return g.compile()

    # ---------------------------------------------------------------- nodes
    async def _interpret(self, state: AgentState) -> AgentState:
        notes = list(state.get("notes", []))
        question = state["question"]
        time_ref = interpret.find_time_reference(question)
        as_of = state.get("as_of_given")
        assumed_today = None
        if as_of is None:
            as_of = self._d.today()
            if time_ref is None:
                assumed_today = as_of
                notes.append(f"No as-of date given; used today's date ({as_of.isoformat()}).")
        types = interpret.detect_fact_types(question)
        if not types and self._d.llm is not None:
            types = await self._llm_fact_types(question)
            types = interpret.drop_unasked_tenant(question, types)
        if not types:
            notes.append("Could not tell which lease term the question asks about.")
        return {
            "as_of": as_of,
            "assumed_today": assumed_today,
            "fact_types": types,
            "notes": notes,
            "time_ref": time_ref,
        }

    async def _llm_fact_types(self, question: str) -> list[FactType]:
        system = (
            "Map the question to lease fact types. Allowed: "
            + ", ".join(t.value for t in FactType)
            + '. Return JSON {"fact_types": [...]} using only allowed values.'
        )
        try:
            async with asyncio.timeout(20):
                data = await self._d.llm.complete_json(system=system, user=question)  # type: ignore[union-attr]
            out = []
            for v in data.get("fact_types") or []:
                try:
                    out.append(FactType(v))
                except ValueError:
                    continue
            return out
        except Exception as exc:  # noqa: BLE001
            log.info("llm fact-type fallback failed: %s", exc)
            return []

    async def _locate_lease(self, state: AgentState) -> AgentState:
        notes = list(state.get("notes", []))
        leases = await self._d.graph.list_leases()
        companies = interpret.companies_named(state["question"], leases)
        if len(companies) > 1:
            message = (
                f"This question names more than one company ({'; '.join(companies)}). "
                "I answer about one lease at a time, so please ask about each company separately."
            )
            return {
                "lease": None,
                "clarification": message,
                "reason": NotFoundReason.MULTIPLE_COMPANIES,
                "notes": [*notes, message],
            }
        ranked = interpret.rank_leases(state["question"], leases)
        if not ranked or ranked[0][0] == 0:
            notes.append(
                "No lease in the corpus matches the tenant or premises named in the question."
            )
            return {"lease": None, "notes": notes}
        best_score = ranked[0][0]
        tied = [lease for score, lease in ranked if score == best_score]
        year = interpret.original_lease_year(state["question"])
        if year is not None:
            of_that_year = [
                x for x in tied if x.original_lease_date and x.original_lease_date.year == year
            ]
            tied = of_that_year or tied
        lease = tied[0]
        if len(tied) > 1:
            lease = await self._disambiguate(state["question"], tied) or tied[0]
            notes.append(
                "Question matched several leases ("
                + ", ".join(x.id for x in tied)
                + f"); used {lease.id}."
            )
        return {"lease": lease, "notes": notes}

    async def _disambiguate(self, question: str, candidates: list[Lease]) -> Lease | None:
        if self._d.llm is None:
            return None
        listing = "\n".join(
            f"- {x.id}: tenants={x.tenant_names}; premises={x.premises_text}" for x in candidates
        )
        try:
            async with asyncio.timeout(20):
                data = await self._d.llm.complete_json(
                    system='Pick the lease the question is about. Return JSON {"lease_id": "..."}.',
                    user=f"QUESTION: {question}\nLEASES:\n{listing}",
                )
            return next((x for x in candidates if x.id == data.get("lease_id")), None)
        except Exception as exc:  # noqa: BLE001
            log.info("lease disambiguation failed: %s", exc)
            return None

    async def _resolve_date(self, state: AgentState) -> AgentState:
        """Check that a named original lease is in the filings, then settle the as-of date."""
        year = interpret.original_lease_year(state["question"])
        if year is None or not state.get("fact_types"):
            return await self._date_from_reference(state)
        lease = state["lease"]
        assert lease is not None
        signed = sorted(
            (d.signed_date, d.doc_id)
            for d in await self._d.graph.documents(lease.id)
            if d.signed_date is not None
        )
        if any(day.year == year for day, _ in signed):
            return await self._date_from_reference(state)
        why = (
            f"The question refers to an original {year} lease. No document of lease {lease.id} "
            f"in the provided filings was signed in {year}"
        )
        if signed:
            why += f"; the earliest is {signed[0][1]}, signed {signed[0][0].isoformat()}"
        why += "."
        ref = state.get("time_ref")
        if state.get("as_of_given") is None and (ref is None or ref.day is None):
            # Today's values would answer a different question, so today is not assumed.
            kept = [n for n in state.get("notes", []) if not n.startswith("No as-of date given")]
            return {
                "clarification": compose.NO_DOCUMENT_FROM_PERIOD,
                "reason": NotFoundReason.NOT_FOUND,
                "assumed_today": None,
                "notes": [*kept, why],
            }
        # With a date of its own the question is resolved normally: a later filing may state it.
        update = await self._date_from_reference(state)
        notes = update.get("notes", state.get("notes", []))
        return {**update, "no_period_document": True, "notes": [*notes, why]}

    async def _date_from_reference(self, state: AgentState) -> AgentState:
        """Turn the time named in the question into a date. If that cannot be done, answer for
        today and say so; only an ambiguous slash date is asked about. Never guess a date."""
        ref = state.get("time_ref")
        if ref is None or not state.get("fact_types"):
            return {}
        notes = list(state.get("notes", []))
        given = state.get("as_of_given")
        if given is not None:
            problem = f" {problem_message(ref.phrase, ref.problem)}" if ref.problem else ""
            notes.append(
                f"The question also says '{ref.phrase}'; the as_of date given "
                f"({given.isoformat()}) was used.{problem}"
            )
            return {"notes": notes}
        if ref.problem == AMBIGUOUS:
            message = f"Please give the date. {problem_message(ref.phrase, AMBIGUOUS)}"
            return {
                "clarification": message,
                "reason": NotFoundReason.NEEDS_DATE,
                "notes": [*notes, message],
            }
        if ref.day is not None:
            if ref.inferred:
                notes.append(f"From the question, {inferred_note(ref.phrase, ref.day)}.")
                update: AgentState = {"inferred_date_from": ref.phrase}
            else:
                notes.append(
                    f"Used the date written in the question ('{ref.phrase}') as the as_of date: "
                    f"{ref.day.isoformat()}."
                )
                update = {}
            return {**update, "as_of": ref.day, "date_from_question": True, "notes": notes}
        if ref.problem == IMPOSSIBLE:
            return self._today_instead(state, f"'{ref.phrase}' is not a real date, so I used today")
        unread = f"I could not read '{ref.phrase}' as a date, so I used today"
        if ref.ordinal is None:
            return self._today_instead(state, unread)
        lease = state["lease"]
        assert lease is not None
        matches = [
            d
            for d in await self._d.graph.documents(lease.id)
            if d.amendment_ordinal == ref.ordinal
            and d.doc_type == DocType.AMENDMENT
            and not d.duplicate_of
            and d.signed_date is not None
        ]
        if len({d.signed_date for d in matches}) != 1:
            why = f"Lease {lease.id} has no single amendment number {ref.ordinal} with a signing date."
            return self._today_instead(state, unread, why)
        if ref.relation == "after":
            day, why_day = await self._day_after(lease, matches[0], state["fact_types"])
        else:
            day, why_day = self._day_at(matches[0], ref.relation == "before")
        notes.extend([f"'{ref.phrase}' was read as {day.isoformat()}: {why_day[0]}", *why_day[1:]])
        return {"as_of": day, "date_from_question": True, "notes": notes}

    @staticmethod
    def _today_instead(state: AgentState, warning: str, *more: str) -> AgentState:
        today = state["as_of"]  # set by `interpret`, as no date was given
        notes = [*state.get("notes", []), f"{warning} ({today.isoformat()}).", *more]
        return {"assumed_today": today, "date_warning": warning, "notes": notes}

    @staticmethod
    def _day_at(doc: DocumentProfile, before: bool) -> tuple[date, list[str]]:
        """ "Before" is the day before signing; "at the time of" is the signing day."""
        signed = doc.signed_date
        assert signed is not None
        day = signed - timedelta(days=1) if before else signed
        which = "the day before" if before else "the day"
        why = [
            f"{which} {doc.doc_id} (amendment {doc.amendment_ordinal}) was signed "
            f"({signed.isoformat()})."
        ]
        if not before and doc.effective_date is not None and doc.effective_date > day:
            why.append(
                f"{doc.doc_id} takes effect {doc.effective_date.isoformat()}, so terms it changes "
                "can still show earlier values on that date (a new expiration date counts from signing)."
            )
        return day, why

    async def _day_after(
        self, lease: Lease, doc: DocumentProfile, types: list[FactType]
    ) -> tuple[date, list[str]]:
        """The later of the signing date and the first date the amendment's asked facts apply."""
        signed = doc.signed_date
        assert signed is not None
        starts = [
            f.effective_from
            for f in await self._d.graph.facts(lease.id, types)
            if f.doc_id == doc.doc_id and f.effective_from is not None
        ]
        asked = " / ".join(compose.LABELS[t] for t in types)
        name = f"{doc.doc_id} (amendment {doc.amendment_ordinal})"
        if starts:
            first = min(starts)
            return max(signed, first), [
                f"the later of the signing of {name} ({signed.isoformat()}) and the first date "
                f"its {asked} applies ({first.isoformat()})."
            ]
        why = [f"{doc.doc_id} states no {asked}, so the signing date of {name} was used."]
        if doc.effective_date is not None and doc.effective_date > signed:
            why.append(f"{doc.doc_id} takes effect {doc.effective_date.isoformat()}.")
        return signed, why

    async def _resolve_facts(self, state: AgentState) -> AgentState:
        lease = state["lease"]
        assert lease is not None
        types = state.get("fact_types", [])
        facts = await self._d.graph.facts(lease.id, types or None)
        return {"resolutions": {t: resolve(facts, t, state["as_of"]) for t in types}}

    async def _retrieve_text(self, state: AgentState) -> AgentState:
        """Supporting passages, only when the graph has no answer (so users see what IS there)."""
        resolutions = state.get("resolutions", {})
        lease = state["lease"]
        assert lease is not None
        missing = [
            t for t, r in resolutions.items() if r.status == "not_found" and r.removed_by is None
        ]  # a removal already explains itself
        if not missing or len(missing) != len(resolutions) or state.get("no_period_document"):
            return {}
        return {"closest_text": await self._closest_text(state["question"], lease, state["as_of"])}

    async def _closest_text(self, question: str, lease: Lease, as_of: date) -> list[Source]:
        """Up to two passages of lease text signed by `as_of`, never an amendment's cover page.

        A document without a signing date cannot be shown to be old enough, so it is left out.
        """
        usable = {
            d.doc_id: (d.doc_type, d.signed_date)
            for d in await self._d.graph.documents(lease.id)
            if d.doc_type in (DocType.ORIGINAL_LEASE, DocType.AMENDMENT)
            and not d.duplicate_of
            and d.signed_date is not None
            and d.signed_date <= as_of
            and self._text(d.doc_id) is not None  # the search reads every text it is given
        }
        amendments = sum(kind == DocType.AMENDMENT for kind, _ in usable.values())
        # ask for enough that two remain after each amendment's cover page is dropped
        hits = self._d.retriever.search(question, list(usable), k=2 + amendments)
        found: list[Source] = []
        for h in hits:
            kind, signed = usable[h.doc_id]
            first_passage = not self._d.load_text(h.doc_id)[: h.char_start].strip()
            if kind == DocType.AMENDMENT and first_passage:
                continue
            found.append(
                Source(
                    doc_id=h.doc_id,
                    quote=display_clean(" ".join(h.text.split()))[:180],
                    char_start=h.char_start,
                    char_end=h.char_end,
                    signed_date=signed,
                )
            )
        return found[:2]

    async def _compose(self, state: AgentState) -> AgentState:
        lease = state["lease"]
        assert lease is not None
        as_of_given = state.get("as_of_given")
        notes = list(state.get("notes", []))
        resolutions = state.get("resolutions", {})
        sentences: list[str] = []
        values: dict = {}
        facts_used = []
        superseded = []
        answered = {}
        statuses = []
        for ftype, res in resolutions.items():
            statuses.append(res.status)
            notes.extend(res.notes)
            superseded.extend(res.superseded)
            if res.status == "answered":
                sentences.append(compose.draft_sentence(ftype, res.facts, state["as_of"]))
                values[compose.key_for(ftype)] = compose.values_for(ftype, res.facts)
                answered[ftype] = res.facts
                facts_used.extend(res.facts)
            elif res.reason is not None:  # several values inside one document
                sentences.append(
                    compose.same_document_sentence(ftype, res.alternatives, state["as_of"])
                )
                facts_used.extend(res.alternatives)  # each is cited, with its quote
            elif res.status == "conflicting":
                alt = "; ".join(f"{f.doc_id}: {f.value}" for f in res.alternatives)
                sentences.append(f"The documents conflict on the {compose.LABELS[ftype]} ({alt}).")
                facts_used.extend(res.alternatives)
            elif res.removed_by is not None:
                sentences.append(compose.removed_sentence(ftype, res.removed_by, state["as_of"]))
                facts_used.append(res.removed_by)  # cite the clause that removed it
            elif state.get("no_period_document"):
                sentences.append(compose.NO_DOCUMENT_FROM_PERIOD)
            else:
                from_question = bool(state.get("date_from_question"))
                sentences.append(
                    compose.missing_sentence(
                        ftype, state["as_of"], from_question, res.rent_coverage
                    )
                )

        if not statuses:
            status = "not_found"
            sentences = ["The question does not map to a lease term the system can look up."]
        elif all(s == "answered" for s in statuses):
            status = "answered"
        elif any(s == "conflicting" for s in statuses):
            status = "conflicting"
        elif any(s == "answered" for s in statuses):
            status = "answered"
            if any(r.status == "not_found" and r.removed_by is None for r in resolutions.values()):
                notes.append("Some requested terms were not found in the documents.")
        else:
            status = "not_found"

        draft = " ".join(dict.fromkeys(sentences))
        if resolutions:
            documents = await self._d.graph.documents(lease.id)
            draft = compose.lease_lead(lease, documents, state["as_of"]) + draft
        reason = None
        if status == "not_found":
            removed = bool(resolutions) and all(r.removed_by for r in resolutions.values())
            reason = NotFoundReason.REMOVED_TERM if removed else NotFoundReason.NOT_FOUND
        if status == "conflicting" and any(r.reason for r in resolutions.values()):
            reason = NotFoundReason.MULTIPLE_VALUES_SAME_DOCUMENT
        sources = compose.sources_for(facts_used)
        text = draft
        if status == "answered" and self._d.polish:
            text = await compose.polish(
                self._d.llm,
                draft=draft,
                quotes=[s.quote for s in sources],
            )
        answer = Answer(
            question_id=state.get("question_id", ""),
            answer=text,
            as_of_date=as_of_given,
            assumed_today=state.get("assumed_today"),
            date_warning=state.get("date_warning"),
            inferred_date_from=state.get("inferred_date_from"),
            values=values,
            status=status,
            reason=reason,
            sources=sources,
            resolved_as_of=state["as_of"] if resolutions else None,
            headline=compose.headline(answered, state["as_of"]) if status == "answered" else None,
            facts_used=compose.fact_refs(facts_used),
            superseded=compose.fact_refs(superseded),
            closest_text=state.get("closest_text", []),
            notes=" ".join(dict.fromkeys(notes)),
            lease_id=lease.id,
        )
        return {"answer": answer}

    async def _verify(self, state: AgentState) -> AgentState:
        """Last line of defence: every quote we return must exist in the stored document text.

        The sentence, the headline and the values are built from the cited facts together, so if
        any cited quote cannot be verified the whole answer is withheld.
        """
        answer = state["answer"]
        verified: list[Source] = []
        failed: list[str] = []  # documents whose cited quote could not be verified
        for s in answer.sources:
            text = self._text(s.doc_id)
            span = None if text is None else locate_quote(text, s.quote)
            if text is None or span is None:
                failed.append(s.doc_id)
                continue
            start, end = span
            cited = {
                "quote": text[start:end],  # the stored text itself, not the cached copy of it
                "char_start": start,
                "char_end": end,
                "location": citation_location(text, s.location, start, end),
            }
            verified.append(s.model_copy(update=cited))
        # the listed facts are shown too, so each also needs its quote in the stored text
        facts_used, superseded = (
            [r for r in refs if self._locate(r.doc_id, r.quote) is not None]
            for refs in (answer.facts_used, answer.superseded)
        )
        failed.extend(
            r.doc_id for r in answer.facts_used if self._locate(r.doc_id, r.quote) is None
        )
        if failed or (answer.status != "not_found" and not verified):
            return {"answer": self._withheld(answer, sorted(set(failed)), state)}
        update = {"sources": verified, "facts_used": facts_used, "superseded": superseded}
        return {"answer": answer.model_copy(update=update)}

    @staticmethod
    def _withheld(answer: Answer, failed: list[str], state: AgentState) -> Answer:
        """The same question answered with nothing that depends on the unverified source."""
        named = ", ".join(failed) or "none was found"
        why = (
            f"Source unavailable: the quote from {named} could not be verified against the stored "
            "document text (the text file is missing or unreadable, or does not hold the quote). "
            "The answer was withheld."
        )
        # notes written before the facts were resolved: later ones can repeat the withheld values
        notes = [*state.get("notes", []), why]
        return Answer(
            question_id=answer.question_id,
            answer=(
                "The source text for this answer is unavailable, so no value is given "
                f"(document: {named})."
            ),
            as_of_date=answer.as_of_date,
            resolved_as_of=answer.resolved_as_of,
            assumed_today=answer.assumed_today,
            date_warning=answer.date_warning,
            inferred_date_from=answer.inferred_date_from,
            status="not_found",
            reason=NotFoundReason.SOURCE_UNAVAILABLE,
            notes=" ".join(dict.fromkeys(notes)),
            lease_id=answer.lease_id,
        )

    def _text(self, doc_id: str) -> str | None:
        try:
            return self._d.load_text(doc_id)
        except (OSError, UnicodeDecodeError) as exc:
            log.error("the stored text of %s cannot be read: %s", doc_id, exc)
            return None

    def _locate(self, doc_id: str, quote: str) -> tuple[int, int] | None:
        text = self._text(doc_id)
        return None if text is None else locate_quote(text, quote)

    async def _finalize(self, state: AgentState) -> AgentState:
        """Stop without facts: no matching lease, or the question needs to be asked differently."""
        lease = state.get("lease")
        return {
            "answer": Answer(
                question_id=state.get("question_id", ""),
                answer=state.get("clarification")
                or "The provided documents do not contain a lease matching this question.",
                as_of_date=state.get("as_of_given"),
                assumed_today=state.get("assumed_today"),
                status="not_found",
                reason=state.get("reason", NotFoundReason.NOT_FOUND),
                notes=" ".join(dict.fromkeys(state.get("notes", []))),
                lease_id=lease.id if lease else None,
            )
        }
