"""The question-answering agent, as an explicit LangGraph state machine.

  interpret -> locate_lease -> resolve_facts -> retrieve_text -> compose -> verify
                    |                                                       ^
                    +------------- (no lease found) ---------------> finalize

Every node is small and takes its dependencies from `AgentDeps`, so each can be tested alone.
The LLM only helps with phrasing and ambiguity; values and citations come from the graph.
"""

# Nodes run in a fixed order; keys read below are set by earlier nodes (total=False is LangGraph partial state).
# pyright: reportTypedDictNotRequiredAccess=false

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from leaseintel.agent import compose, interpret
from leaseintel.asof.resolver import Resolution, resolve
from leaseintel.domain.models import Answer, FactType, Lease, Source
from leaseintel.graph.store import GraphStore
from leaseintel.llm.client import LLM
from leaseintel.retrieval.bm25 import Passage
from leaseintel.util.text import locate_quote

log = logging.getLogger(__name__)


class PassageSearch(Protocol):
    def search(self, query: str, doc_ids: list[str], k: int = 5) -> list[Passage]: ...


@dataclass
class AgentDeps:
    graph: GraphStore
    load_text: Callable[[str], str]
    retriever: PassageSearch
    llm: LLM | None = None
    today: Callable[[], date] = date.today


class AgentState(TypedDict, total=False):
    question_id: str
    question: str
    as_of_given: date | None
    as_of: date
    fact_types: list[FactType]
    lease: Lease | None
    resolutions: dict[FactType, Resolution]
    notes: list[str]
    answer: Answer


class LeaseAgent:
    def __init__(self, deps: AgentDeps, *, deadline_s: float = 90.0) -> None:
        self._d = deps
        self._deadline_s = deadline_s
        self._graph = self._build()

    # ------------------------------------------------------------------ API
    async def ask(self, question: str, as_of: date | None = None, question_id: str = "") -> Answer:
        state: AgentState = {
            "question_id": question_id,
            "question": question,
            "as_of_given": as_of,
            "notes": [],
        }
        try:
            async with asyncio.timeout(self._deadline_s):
                result = await self._graph.ainvoke(state)
            return result["answer"]
        except TimeoutError:
            return Answer(
                question_id=question_id,
                answer="The system did not finish in time. Please try again.",
                as_of_date=as_of,
                status="not_found",
                notes=f"timeout after {self._deadline_s}s",
                error="timeout",
            )

    # ---------------------------------------------------------------- build
    def _build(self):  # noqa: ANN202
        g = StateGraph(AgentState)
        g.add_node("interpret", self._interpret)
        g.add_node("locate_lease", self._locate_lease)
        g.add_node("resolve_facts", self._resolve_facts)
        g.add_node("retrieve_text", self._retrieve_text)
        g.add_node("compose", self._compose)
        g.add_node("verify", self._verify)
        g.add_node("finalize", self._finalize_without_lease)
        g.add_edge(START, "interpret")
        g.add_edge("interpret", "locate_lease")
        g.add_conditional_edges(
            "locate_lease",
            lambda s: "resolve_facts" if s.get("lease") else "finalize",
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
        as_of = state.get("as_of_given")
        if as_of is None:
            as_of = self._d.today()
            notes.append(f"No as-of date given; used today's date ({as_of.isoformat()}).")
        types = interpret.detect_fact_types(state["question"])
        if not types and self._d.llm is not None:
            types = await self._llm_fact_types(state["question"])
        if not types:
            notes.append("Could not tell which lease term the question asks about.")
        return {"as_of": as_of, "fact_types": types, "notes": notes}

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
        ranked = interpret.rank_leases(state["question"], leases)
        if not ranked or ranked[0][0] == 0:
            notes.append(
                "No lease in the corpus matches the tenant or premises named in the question."
            )
            return {"lease": None, "notes": notes}
        best_score = ranked[0][0]
        tied = [lease for score, lease in ranked if score == best_score]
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
        missing = [t for t, r in resolutions.items() if r.status == "not_found"]
        notes = list(state.get("notes", []))
        if missing and len(missing) == len(resolutions):
            hits = self._d.retriever.search(state["question"], lease.doc_ids, k=2)
            for h in hits:
                snippet = " ".join(h.text.split())[:180]
                notes.append(
                    f'Closest text (not an answer): {h.doc_id} chars {h.char_start}-{h.char_end}: "{snippet}"'
                )
        return {"notes": notes}

    async def _compose(self, state: AgentState) -> AgentState:
        lease = state["lease"]
        assert lease is not None
        as_of_given = state.get("as_of_given")
        notes = list(state.get("notes", []))
        resolutions = state.get("resolutions", {})
        sentences: list[str] = []
        values: dict = {}
        facts_used = []
        statuses = []
        for ftype, res in resolutions.items():
            statuses.append(res.status)
            notes.extend(res.notes)
            if res.status == "answered":
                sentences.append(compose.draft_sentence(ftype, res.facts, state["as_of"]))
                values[compose.key_for(ftype)] = compose.values_for(ftype, res.facts)
                facts_used.extend(res.facts)
            elif res.status == "conflicting":
                alt = "; ".join(f"{f.doc_id}: {f.value}" for f in res.alternatives)
                sentences.append(f"The documents conflict on the {compose.LABELS[ftype]} ({alt}).")
                facts_used.extend(res.alternatives)
            else:
                sentences.append(
                    f"The provided documents do not state the {compose.LABELS[ftype]}."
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
            notes.append("Some requested terms were not found in the documents.")
        else:
            status = "not_found"

        draft = " ".join(sentences)
        sources = compose.sources_for(facts_used)
        text = draft
        if status == "answered":
            text = await compose.polish(
                self._d.llm,
                question=state["question"],
                draft=draft,
                quotes=[s.quote for s in sources],
            )
        answer = Answer(
            question_id=state.get("question_id", ""),
            answer=text,
            as_of_date=as_of_given,
            values=values,
            status=status,
            sources=sources,
            notes=" ".join(dict.fromkeys(notes)),
            lease_id=lease.id,
        )
        return {"answer": answer}

    async def _verify(self, state: AgentState) -> AgentState:
        """Last line of defence: every quote we return must exist in the stored document text."""
        answer = state["answer"]
        verified: list[Source] = []
        dropped = 0
        for s in answer.sources:
            try:
                span = locate_quote(self._d.load_text(s.doc_id), s.quote)
            except FileNotFoundError:
                span = None
            if span is None:
                dropped += 1
                continue
            verified.append(s.model_copy(update={"char_start": span[0], "char_end": span[1]}))
        if dropped:
            answer = answer.model_copy(
                update={
                    "notes": (
                        answer.notes
                        + f" {dropped} citation(s) failed verification and were removed."
                    ).strip()
                }
            )
        return {"answer": answer.model_copy(update={"sources": verified})}

    async def _finalize_without_lease(self, state: AgentState) -> AgentState:
        return {
            "answer": Answer(
                question_id=state.get("question_id", ""),
                answer="The provided documents do not contain a lease matching this question.",
                as_of_date=state.get("as_of_given"),
                status="not_found",
                notes=" ".join(dict.fromkeys(state.get("notes", []))),
            )
        }
