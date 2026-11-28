"""FastAPI application. Thin: validation, deadlines and HTTP mapping only; logic lives elsewhere."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from leaseintel.bootstrap import Container, build_container
from leaseintel.config import get_settings
from leaseintel.domain.models import Answer
from leaseintel.ingest.fetcher import ConfigError
from leaseintel.timeline import TimelineEntry, build_timeline

log = logging.getLogger(__name__)
_DOC_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    as_of_date: date | None = None
    question_id: str = ""


class AddDocumentRequest(BaseModel):
    url: str
    doc_id: str | None = None


class Job(BaseModel):
    id: str
    state: str  # queued | running | done | failed
    detail: str = ""
    doc_id: str | None = None


def create_app(container: Container) -> FastAPI:
    jobs: dict[str, Job] = {}
    background: set[asyncio.Task] = set()  # keep references so tasks are not garbage collected
    settings = container.settings

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # noqa: ANN202
        if settings.graph_backend == "memory":
            await container.pipeline.sync_graph()  # rebuild from the on-disk cache
        yield
        await container.aclose()

    app = FastAPI(title="Lease Intelligence", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict:
        try:
            ok = await container.graph.ping()
        except RuntimeError as exc:  # bad credentials: stay up, report degraded
            log.error("%s", exc)
            ok = False
        leases = await container.graph.list_leases() if ok else []
        return {
            "status": "ok" if ok else "degraded",
            "graph_backend": settings.graph_backend,
            "graph_reachable": ok,
            "documents": len(container.store.doc_ids()),
            "leases": len(leases),
            "llm_configured": container.llm is not None,
        }

    @app.post("/ask", response_model=Answer)
    async def ask(req: AskRequest) -> Answer:
        return await container.agent.ask(req.question, req.as_of_date, req.question_id)

    @app.get("/leases")
    async def leases() -> list[dict]:
        return [x.model_dump(mode="json") for x in await container.graph.list_leases()]

    @app.get("/leases/{lease_id}/timeline", response_model=list[TimelineEntry])
    async def timeline(lease_id: str) -> list[TimelineEntry]:
        if await container.graph.get_lease(lease_id) is None:
            raise HTTPException(404, "unknown lease")
        return await build_timeline(container.graph, lease_id)

    @app.get("/documents/{doc_id}/text")
    async def document_text(
        doc_id: str,
        start: int = Query(0, ge=0),
        end: int | None = Query(None, ge=0),
        context: int = Query(600, ge=0, le=5000),
    ) -> dict:
        """Source text for clickable citations: the cited span plus surrounding context."""
        if not _DOC_ID.match(doc_id) or not container.store.has(doc_id):
            raise HTTPException(404, "unknown document")
        text = container.store.text(doc_id)
        end = min(end if end is not None else start, len(text))
        lo, hi = max(0, start - context), min(len(text), end + context)
        return {
            "doc_id": doc_id,
            "url": container.store.meta(doc_id).get("url"),
            "start": start,
            "end": end,
            "before": text[lo:start],
            "match": text[start:end],
            "after": text[end:hi],
            "total_chars": len(text),
        }

    @app.post("/documents", status_code=202, response_model=Job)
    async def add_document(req: AddDocumentRequest) -> Job:
        host = (urlparse(req.url).hostname or "").lower()
        if urlparse(req.url).scheme != "https" or not (
            host == "sec.gov" or host.endswith(".sec.gov")
        ):
            raise HTTPException(400, "only https://*.sec.gov URLs are accepted")
        if req.doc_id and not _DOC_ID.match(req.doc_id):
            raise HTTPException(400, "invalid doc_id")
        try:
            service = container.ingest_service()
        except ConfigError as exc:
            raise HTTPException(503, str(exc)) from exc

        job = Job(id=uuid.uuid4().hex[:12], state="queued")
        jobs[job.id] = job

        async def run() -> None:
            job.state = "running"
            try:
                job.doc_id = await service.ingest_url(req.url, req.doc_id)
                report = await container.pipeline.process()
                job.state = "done"
                job.detail = f"extracted={report.extracted} incomplete={report.incomplete} failed={report.failed}"
            except Exception as exc:  # noqa: BLE001 - reported through the job, not raised
                log.exception("add_document failed")
                job.state, job.detail = "failed", f"{type(exc).__name__}: {exc}"

        task = asyncio.create_task(run())
        background.add(task)
        task.add_done_callback(background.discard)
        return job

    @app.get("/jobs/{job_id}", response_model=Job)
    async def get_job(job_id: str) -> Job:
        if job_id not in jobs:
            raise HTTPException(404, "unknown job")
        return jobs[job_id]

    # Registered last so API routes win; serves the React build as one deployable unit.
    if settings.frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="ui")
    return app


def create_default_app() -> FastAPI:
    return create_app(build_container(get_settings()))
