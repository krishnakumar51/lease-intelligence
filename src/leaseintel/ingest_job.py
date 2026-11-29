"""Adding one document through the API: download, read, load the graph, report what changed.

Failures are told in plain words. Provider reply texts are not passed on, because job states can be
read without a token; the server log has the full error.
"""

from __future__ import annotations

import logging
import re

from pydantic import BaseModel, ValidationError

from leaseintel.change_report import ChangeReport, build_change_report
from leaseintel.graph.store import GraphStore
from leaseintel.ingest.fetcher import BlockedURL, ConfigError, FetchError
from leaseintel.ingest.service import IngestService
from leaseintel.llm.client import LLMBudgetExceeded, LLMError, LLMTimeout
from leaseintel.pipeline import LLMRequired, MissingTextError, Pipeline
from leaseintel.understand.linker import assign_leases

log = logging.getLogger(__name__)


class Job(BaseModel):
    id: str
    state: str  # queued | running | done | failed
    step: str = ""  # while running: downloading | reading
    detail: str = ""  # plain words
    doc_id: str | None = None
    already_ingested: bool = False  # the URL was in the store before this request
    report: ChangeReport | None = None


def explain(exc: BaseException) -> str:
    """One failure, for the person who asked for the document."""
    text = str(exc)
    if isinstance(exc, RuntimeError) and text.startswith("lxml"):
        return (
            "The HTML reader (lxml) could not be loaded, so the filing could not be turned into "
            f"text. Restart the server and try again. Details: {text}"
        )
    if isinstance(exc, MissingTextError):
        return text
    if isinstance(exc, LLMRequired):
        return "No language model is configured on the server (LLM_API_KEY), so it cannot be read."
    if isinstance(exc, BlockedURL):
        return (
            "The download was refused: only https://*.sec.gov may be fetched, redirects included."
        )
    if isinstance(exc, FetchError):
        return f"The filing could not be downloaded from SEC. {text}"
    if isinstance(exc, ConfigError):
        return text
    if isinstance(exc, LLMBudgetExceeded):
        return (
            "The spending limit for the language model was reached, so reading stopped. It resets "
            f"when the server restarts. {text}"
        )
    if isinstance(exc, LLMTimeout | TimeoutError):
        return "The language model did not answer in time."
    if isinstance(exc, LLMError):
        status = re.search(r"HTTP (\d{3})", text)
        reply = f" (it replied HTTP {status[1]})" if status else ""
        return f"The request to the language model failed{reply}."
    if isinstance(exc, ValidationError):
        return "The model's description of the document could not be read."
    return f"Something went wrong ({type(exc).__name__}). The server log has the details."


async def report_for(
    graph: GraphStore, pipeline: Pipeline, doc_id: str, earlier_lease_ids: set[str] | None
) -> ChangeReport | None:
    profile = pipeline.profile_of(doc_id)
    if profile is None:
        return None
    return await build_change_report(
        graph,
        profile,
        earlier_lease_ids=earlier_lease_ids,
        rejected=pipeline.rejections(doc_id),
    )


async def run_job(
    job: Job, url: str, *, service: IngestService, pipeline: Pipeline, graph: GraphStore
) -> None:
    """Moves `job` to done or failed. Never raises: the job carries the outcome."""
    try:
        job.state, job.step = "running", "downloading"
        before = pipeline.load_profiles()
        doc_id = await service.ingest_url(url, job.doc_id)
        job.doc_id, job.step = doc_id, "reading"
        outcome = await pipeline.process()
        cause = outcome.causes.get(doc_id)
        if cause is not None:
            job.state, job.step = "failed", ""
            job.detail = (
                f"{explain(cause)} The filing is saved as {doc_id} but was not fully read; "
                "submit the same URL again to retry."
            )
            return
        others = [p for p in before if p.doc_id != doc_id]
        earlier = {lease.id for lease in assign_leases(others).leases}
        job.report = await report_for(graph, pipeline, doc_id, earlier)
        job.state, job.step = "done", ""
        job.detail = f"Added as {doc_id}."
    except Exception as exc:  # noqa: BLE001 - reported through the job, not raised
        log.exception("adding a document failed")
        saved = (
            f" The filing is saved as {job.doc_id}; submit the same URL again to retry."
            if job.step == "reading"
            else ""
        )
        job.state, job.step, job.detail = "failed", "", explain(exc) + saved
