"""FastAPI application. Thin: validation, deadlines and HTTP mapping only; logic lives elsewhere."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from leaseintel.bootstrap import Container, build_container
from leaseintel.config import get_settings
from leaseintel.current import CurrentValues, build_current_values
from leaseintel.domain.models import Answer
from leaseintel.eval.batch import BatchFileError, answer_rows, parse_questions, to_jsonl
from leaseintel.ingest.fetcher import ConfigError, is_sec_url
from leaseintel.ingest_job import Job, report_for, run_job
from leaseintel.pipeline import MissingTextError
from leaseintel.timeline import TimelineEntry, build_timeline
from leaseintel.util.concurrency import SlidingWindowLimiter
from leaseintel.util.dates import FieldDate, parse_date_field
from leaseintel.util.text import display_clean

log = logging.getLogger(__name__)
_DOC_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
BATCH_MAX_BYTES = 200 * 1024
BATCH_MAX_ROWS = 50
BATCH_DEADLINE_S = 150.0  # for the whole file; the UI waits a little longer
STATUS_DEADLINE_S = 20.0


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    as_of_date: str | None = None  # any form util/dates.py reads; yyyy-mm-dd is simplest
    question_id: str = ""

    @field_validator("as_of_date")
    @classmethod
    def _readable(cls, value: str | None) -> str | None:
        # blank is refused rather than taken to mean today
        if value is not None and parse_date_field(value) is None:
            raise ValueError("as_of_date is empty; leave it out to ask about today")
        return value

    def as_of(self) -> FieldDate | None:
        return None if self.as_of_date is None else parse_date_field(self.as_of_date)


class AddDocumentRequest(BaseModel):
    url: str
    doc_id: str | None = None


class Status(BaseModel):
    leases: int
    documents: int  # in the graph: those that belong to a lease
    facts: int
    graph_backend: str
    last_updated: datetime | None


class BatchRow(BaseModel):
    row: int
    question_id: str
    question: str
    as_of_text: str  # the cell as written
    error: str | None
    answer: Answer


class BatchResult(BaseModel):
    rows: list[BatchRow]
    jsonl: str  # one line per row, as `leaseintel eval` writes it


def create_app(container: Container) -> FastAPI:
    jobs: dict[str, Job] = {}
    background: set[asyncio.Task] = set()  # keep references so tasks are not garbage collected
    settings = container.settings
    ask_limiter = SlidingWindowLimiter(settings.ask_rate_limit_per_minute)

    batch_limiter = SlidingWindowLimiter(settings.batch_rate_limit_per_minute)

    def limit(limiter: SlidingWindowLimiter, request: Request, what: str) -> None:
        # The connection's address, not X-Forwarded-For, which any client can set.
        address = request.client.host if request.client else "unknown"
        wait = limiter.retry_after(address)
        if wait is not None:
            seconds = max(1, math.ceil(wait))
            raise HTTPException(
                429,
                f"too many {what} from this address; try again later (in {seconds} s)",
                headers={"Retry-After": str(seconds)},
            )

    def limit_ask(request: Request) -> None:
        limit(ask_limiter, request, "questions")

    def limit_batch(request: Request) -> None:
        limit(batch_limiter, request, "question files")

    def require_admin(x_admin_token: str | None = Header(None)) -> None:
        if not settings.admin_token:
            raise HTTPException(403, "adding documents is disabled: ADMIN_TOKEN is not set")
        given = (x_admin_token or "").encode()
        if not secrets.compare_digest(given, settings.admin_token.encode()):
            raise HTTPException(401, "missing or wrong X-Admin-Token header")

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # noqa: ANN202
        if settings.graph_backend == "memory":
            try:
                await container.pipeline.sync_graph()  # rebuild from the on-disk cache
            except MissingTextError as exc:
                # an empty or partial graph would give wrong answers, so do not serve at all
                log.critical("NOT STARTING. %s", exc)
                await container.aclose()
                raise
        yield
        await container.aclose()

    app = FastAPI(title="Lease Intelligence", version="0.1.0", lifespan=lifespan)
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins:  # without the middleware, browsers allow only the API's own origin
        app.add_middleware(
            CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"]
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

    @app.post("/ask", response_model=Answer, dependencies=[Depends(limit_ask)])
    async def ask(req: AskRequest) -> Answer:
        read = req.as_of()
        return await container.agent.ask(
            req.question,
            read.day if read else None,
            req.question_id,
            as_of_inferred_from=read.inferred_from if read else None,
        )

    @app.get("/status", response_model=Status)
    async def status() -> Status:
        """What the graph holds now and when it was last loaded. Read only."""
        try:
            async with asyncio.timeout(STATUS_DEADLINE_S):
                found = await container.graph.list_leases()
                facts = [len(await container.graph.facts(x.id)) for x in found]
        except Exception as exc:  # noqa: BLE001 - any graph failure means "not available"
            log.warning("status: the graph cannot be read: %s", exc)
            raise HTTPException(503, "the graph cannot be read") from exc
        return Status(
            leases=len(found),
            documents=sum(len(x.doc_ids) for x in found),
            facts=sum(facts),
            graph_backend=settings.graph_backend,
            last_updated=container.store.last_updated(),
        )

    async def read_limited(request: Request) -> bytes:
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > BATCH_MAX_BYTES:  # stop reading; do not hold an unbounded upload
                raise HTTPException(413, f"the file is larger than {BATCH_MAX_BYTES // 1024} KB")
        return bytes(body)

    @app.post("/batch", response_model=BatchResult, dependencies=[Depends(limit_batch)])
    async def batch(request: Request) -> BatchResult:
        """The request body is the CSV itself (question_id,question,as_of_date)."""
        # text/csv makes a browser ask first (CORS preflight), so other sites cannot post files
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "text/csv":
            raise HTTPException(415, "send the file with Content-Type: text/csv")
        try:
            rows = parse_questions((await read_limited(request)).decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise HTTPException(400, "the file is not UTF-8 text; save it as CSV UTF-8") from exc
        except BatchFileError as exc:
            raise HTTPException(400, str(exc)) from exc
        if len(rows) > BATCH_MAX_ROWS:
            raise HTTPException(
                422, f"the file has {len(rows)} question rows; the limit is {BATCH_MAX_ROWS}"
            )
        answers = await answer_rows(container.agent, rows, deadline_s=BATCH_DEADLINE_S)
        return BatchResult(
            rows=[
                BatchRow(
                    row=r.row,
                    question_id=r.question_id,
                    question=r.question,
                    as_of_text=r.as_of_text,
                    error=a.error,
                    answer=a,
                )
                for r, a in zip(rows, answers, strict=True)
            ],
            jsonl=to_jsonl(answers),
        )

    @app.get("/leases")
    async def leases() -> list[dict]:
        found = await container.graph.list_leases()
        return [display_clean(x.model_dump(mode="json")) for x in found]

    @app.get("/leases/{lease_id}/timeline", response_model=list[TimelineEntry])
    async def timeline(lease_id: str) -> list[TimelineEntry]:
        if await container.graph.get_lease(lease_id) is None:
            raise HTTPException(404, "unknown lease")
        return await build_timeline(container.graph, lease_id)

    @app.get("/leases/{lease_id}/current", response_model=CurrentValues)
    async def current_values(lease_id: str) -> CurrentValues:
        """Rent, area and expiration as of today, for the lease overview."""
        if await container.graph.get_lease(lease_id) is None:
            raise HTTPException(404, "unknown lease")
        return await build_current_values(
            container.graph, lease_id, date.today(), container.store.text
        )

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
            # offsets index the stored text; only what is shown is cleaned
            "before": display_clean(text[lo:start]),
            "match": display_clean(text[start:end]),
            "after": display_clean(text[end:hi]),
            "total_chars": len(text),
        }

    @app.post(
        "/documents", status_code=202, response_model=Job, dependencies=[Depends(require_admin)]
    )
    async def add_document(req: AddDocumentRequest) -> Job:
        if not is_sec_url(req.url):
            raise HTTPException(400, "only https://*.sec.gov URLs are accepted")
        if req.doc_id and not _DOC_ID.match(req.doc_id):
            raise HTTPException(400, "invalid doc_id")
        job = Job(id=uuid.uuid4().hex[:12], state="queued", doc_id=req.doc_id)
        existing = container.store.find_by_url(req.url)
        if existing is not None:
            job.doc_id, job.already_ingested = existing, True
            if container.pipeline.is_processed(existing):  # nothing to download or read
                job.report = await report_for(container.graph, container.pipeline, existing, None)
                job.state = "done"
                job.detail = (
                    f"This URL was already added as {existing}. "
                    "Nothing was downloaded or read again."
                )
                jobs[job.id] = job
                return job
        try:
            service = container.ingest_service()
        except ConfigError as exc:
            raise HTTPException(503, str(exc)) from exc
        jobs[job.id] = job

        task = asyncio.create_task(
            run_job(
                job,
                req.url,
                service=service,
                pipeline=container.pipeline,
                graph=container.graph,
            )
        )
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
