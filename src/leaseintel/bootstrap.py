"""Composition root: the only place that knows which concrete classes are wired together."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from leaseintel.agent.graph import AgentDeps, LeaseAgent
from leaseintel.config import Settings
from leaseintel.extract.extractor import FactExtractor
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.graph.neo4j_store import Neo4jGraphStore
from leaseintel.graph.store import GraphStore
from leaseintel.ingest.fetcher import EdgarFetcher
from leaseintel.ingest.service import IngestService
from leaseintel.ingest.store import DocumentStore
from leaseintel.llm.client import LLM, OpenAICompatClient
from leaseintel.pipeline import Pipeline
from leaseintel.retrieval.bm25 import TextRetriever
from leaseintel.understand.profiler import Profiler

log = logging.getLogger(__name__)


@dataclass
class Container:
    settings: Settings
    store: DocumentStore
    graph: GraphStore
    llm: LLM | None
    pipeline: Pipeline
    agent: LeaseAgent
    _closers: list = field(default_factory=list)

    def ingest_service(self) -> IngestService:
        fetcher = EdgarFetcher(
            user_agent=self.settings.sec_user_agent,
            max_rps=self.settings.sec_max_rps,
            timeout_s=self.settings.sec_timeout_s,
        )
        self._closers.append(fetcher.aclose)
        return IngestService(fetcher, self.store)

    async def aclose(self) -> None:
        for closer in self._closers:
            await closer()
        await self.graph.close()


def _build_llm(s: Settings) -> OpenAICompatClient | None:
    local = "localhost" in s.llm_base_url or "127.0.0.1" in s.llm_base_url
    if not s.llm_api_key and not local:
        log.warning(
            "LLM_API_KEY not set: answers use deterministic drafts, processing is disabled."
        )
        return None
    return OpenAICompatClient(
        base_url=s.llm_base_url,
        api_key=s.llm_api_key,
        model=s.llm_model,
        timeout_s=s.llm_timeout_s,
        max_retries=s.llm_max_retries,
        max_concurrency=s.llm_max_concurrency,
        requests_per_minute=s.llm_requests_per_minute,
        max_total_calls=s.llm_max_total_calls,
        max_budget_usd=s.llm_max_budget_usd,
        price_in_per_mtok=s.llm_price_in_per_mtok,
        price_out_per_mtok=s.llm_price_out_per_mtok,
    )


def _build_graph(s: Settings) -> GraphStore:
    if s.graph_backend == "neo4j":
        if not (s.neo4j_uri and s.neo4j_password):
            raise RuntimeError("GRAPH_BACKEND=neo4j needs NEO4J_URI and NEO4J_PASSWORD in .env")
        return Neo4jGraphStore(
            uri=s.neo4j_uri, user=s.neo4j_user, password=s.neo4j_password, database=s.neo4j_database
        )
    return MemoryGraphStore()


def build_container(settings: Settings) -> Container:
    store = DocumentStore(settings.data_dir)
    graph = _build_graph(settings)
    llm = _build_llm(settings)
    pipeline = Pipeline(
        store,
        graph,
        Profiler(llm) if llm else None,
        FactExtractor(llm) if llm else None,
    )
    agent = LeaseAgent(
        AgentDeps(
            graph=graph,
            load_text=store.text,
            retriever=TextRetriever(store.text),
            llm=llm,
            polish=settings.llm_polish,
        ),
        deadline_s=settings.request_deadline_s,
    )
    container = Container(settings, store, graph, llm, pipeline, agent)
    if isinstance(llm, OpenAICompatClient):
        container._closers.append(llm.aclose)
    return container
