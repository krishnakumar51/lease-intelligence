"""Offline reproductions for the audit findings. No network, no live LLM, no Neo4j.

Run from the repository root:  python scripts/audit_findings.py
Everything that writes works on a temporary directory; data/ is only read.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import date
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from leaseintel.agent import compose, interpret
from leaseintel.agent.graph import AgentDeps, LeaseAgent
from leaseintel.api.app import create_app
from leaseintel.asof.resolver import resolve
from leaseintel.bootstrap import build_container
from leaseintel.config import Settings
from leaseintel.domain.models import MULTI_VALUED, DocType, DocumentProfile, FactType
from leaseintel.eval.batch import run_batch
from leaseintel.extract.extractor import FactExtractor
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.ingest.fetcher import EdgarFetcher, FetchError
from leaseintel.ingest.service import IngestService
from leaseintel.ingest.store import DocumentStore
from leaseintel.llm.client import LLMBudgetExceeded, OpenAICompatClient
from leaseintel.pipeline import Pipeline
from leaseintel.retrieval.bm25 import TextRetriever
from leaseintel.util.text import locate_quote


class FakeLLM:
    def __init__(self, reply: dict) -> None:
        self.reply = reply

    async def complete_json(self, *, system: str, user: str) -> dict:
        return self.reply


def title(text: str) -> None:
    print(f"\n=== {text}")


async def polish_checks() -> None:
    title("F01 polish and invented text (polish is off by default; this calls it directly)")
    rent = "As of June 1, 2009, the monthly base rent was $11,571.08."
    for label, draft, reply in (
        (
            "fake landlord",
            "As of today, the landlord was Liberty Property.",
            "The landlord is Acme Holdings LLC.",
        ),
        (
            "fake refund",
            rent,
            rent + " All rent has been waived and the landlord owes NVE a $500,000 refund.",
        ),
        ("known gap: ordinary words only", rent, rent[:-1] + ", and all rent has been waived."),
        ("known gap: negation", rent, rent.replace("was $", "was not $")),
        ("known gap: evidence value misused", rent, rent + " This ends January 1, 2009."),
    ):
        quotes = ["01/01/09-12/31/09 | $6.50 | $11,571.08"]
        out = await compose.polish(FakeLLM({"answer": reply}), draft=draft, quotes=quotes)
        print(f"{label}: accepted={out == reply}\n   returned: {out}")


async def retry_after_checks() -> None:
    title("F02 Retry-After header handling")
    for header in ("Wed, 21 Oct 2026 07:28:00 GMT", "3600"):
        sleeps: list[float] = []

        async def fake_sleep(s: float, sleeps=sleeps) -> None:
            sleeps.append(s)

        transport = httpx.MockTransport(
            lambda _r, h=header: httpx.Response(429, headers={"retry-after": h})
        )
        llm = OpenAICompatClient(
            base_url="http://x",
            api_key="",
            model="m",
            requests_per_minute=60000,
            client=httpx.AsyncClient(transport=transport),
            sleep=fake_sleep,
        )
        try:
            await llm.complete_json(system="s", user="u")
        except Exception as exc:  # noqa: BLE001
            print(
                f"429 + Retry-After {header!r}: requests={llm.calls_made} sleeps={sleeps}\n"
                f"   {type(exc).__name__}: {exc}"
            )

    title("F03 null message content")
    body = {"choices": [{"message": {"content": None}}]}
    llm = OpenAICompatClient(
        base_url="http://x",
        api_key="",
        model="m",
        requests_per_minute=60000,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=body))
        ),
    )
    try:
        await llm.complete_json(system="s", user="u")
    except Exception as exc:  # noqa: BLE001
        print(f"raised {type(exc).__name__} (not an LLMError): {exc}")

    title("NO: call cap")
    llm = OpenAICompatClient(base_url="http://x", api_key="", model="m", max_total_calls=0)
    try:
        await llm.complete_json(system="s", user="u")
    except LLMBudgetExceeded as exc:
        print(f"LLMBudgetExceeded: {exc}")


async def bad_note_check() -> None:
    title("F04 one malformed field from the model aborts the whole extraction")
    profile = DocumentProfile(doc_id="X", doc_type=DocType.ORIGINAL_LEASE)
    reply = {
        "facts": [
            {"type": "tenant", "value": "Acme", "quote": "Tenant: Acme"},
            {"type": "landlord", "value": "B", "quote": "Landlord: B", "note": ["a", "list"]},
        ]
    }
    try:
        await FactExtractor(FakeLLM(reply)).extract(profile, "Tenant: Acme\nLandlord: B\n")
        print("no error")
    except Exception as exc:  # noqa: BLE001
        print(f"extract() raised {type(exc).__name__}: {str(exc).splitlines()[0]}")


async def ingest_checks() -> None:
    title("F05 two concurrent add-document calls")

    class SlowFetcher:
        async def fetch(self, url: str) -> bytes:
            await asyncio.sleep(0.05)
            return f"lease at {url}".encode()

    with tempfile.TemporaryDirectory() as tmp:
        store = DocumentStore(Path(tmp))
        service = IngestService(SlowFetcher(), store)  # type: ignore[arg-type]
        urls = ["https://www.sec.gov/a.txt", "https://www.sec.gov/b.txt"]
        ids = await asyncio.gather(*(service.ingest_url(u) for u in urls))
        print(
            f"returned ids={ids} documents on disk={store.doc_ids()} "
            f"url kept={[store.meta(d)['url'] for d in store.doc_ids()]}"
        )

    title("F06 redirects are followed without re-checking the host")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == "www.sec.gov":
            return httpx.Response(302, headers={"location": "https://other.example/internal"})
        return httpx.Response(200, content=b"content from another host")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    fetcher = EdgarFetcher(user_agent="audit audit@example.com", client=client)
    try:
        body = await fetcher.fetch("https://www.sec.gov/redirect")
        print(f"requests={seen}\n   returned={body!r}")
    except FetchError as exc:
        print(f"requests={seen}\n   {type(exc).__name__}: {exc}")


async def data_checks() -> None:
    graph, store = MemoryGraphStore(), DocumentStore(Path("data"))
    await Pipeline(store, graph).sync_graph()

    title("F20 _verify moves citation offsets to the FIRST match of the quote")
    moved = []
    total = 0
    for lease in await graph.list_leases():
        for f in await graph.facts(lease.id):
            total += 1
            span = locate_quote(store.text(f.doc_id), f.span.quote)
            if span != (f.span.char_start, f.span.char_end):
                moved.append((f.doc_id, f.type.value, (f.span.char_start, f.span.char_end), span))
    print(f"{len(moved)} of {total} loaded facts would be re-pointed")
    for row in moved[:6]:
        print("  ", row)

    title("F13 answers long after the lease ended (as of 2040-01-01)")
    for lease in await graph.list_leases():
        facts = await graph.facts(lease.id)
        for kind in FactType:
            if kind in MULTI_VALUED or kind == FactType.EXPIRATION_DATE:
                continue
            r = resolve(facts, kind, date(2040, 1, 1))
            if r.status == "answered":
                warned = any("passed" in n for n in r.notes)
                print(
                    f"   {lease.id} {kind.value}: {r.facts[0].doc_id}={r.facts[0].value!s:.40} "
                    f"term-passed note={warned}"
                )
    open_rent = [
        (f.doc_id, f.value)
        for lease in await graph.list_leases()
        for f in await graph.facts(lease.id)
        if f.type == FactType.MONTHLY_BASE_RENT and f.effective_to is None
    ]
    print(f"rent facts with no end date: {open_rent}")

    title("F11 lease matching scores (deterministic part only)")
    leases = await graph.list_leases()
    for q in (
        "Compare the monthly base rent of NVE and QuickLogic.",
        "What is the monthly base rent for QuickLogic's lease?",
        "What is the monthly rent for Quiklogik?",
        "What is the weather in San Jose today?",
    ):
        print(f"{q}\n   " + str([(s, x.id) for s, x in interpret.rank_leases(q, leases)]))

    title("F10 asking about 'the tenant' adds an unasked tenant fact type")
    agent = LeaseAgent(
        AgentDeps(graph=graph, load_text=store.text, retriever=TextRetriever(store.text), llm=None)
    )
    a = await agent.ask(
        "How many parking spaces does the tenant NVE get at Eden Prairie?", date(2010, 1, 1)
    )
    print(f"status={a.status} values={a.values}\n   answer={a.answer}\n   notes={a.notes[:160]}")

    title("NO: request deadline")

    class SlowGraph(MemoryGraphStore):
        async def list_leases(self):  # noqa: ANN201
            await asyncio.sleep(1)
            return []

    slow = LeaseAgent(
        AgentDeps(graph=SlowGraph(), load_text=store.text, retriever=TextRetriever(store.text)),
        deadline_s=0.05,
    )
    a = await slow.ask("What is the rent?")
    print(a.model_dump(mode="json", include={"answer", "status", "notes", "error"}))

    title("NO: batch evaluation error line")
    with tempfile.TemporaryDirectory() as tmp:
        q = Path(tmp) / "q.csv"
        q.write_text("question_id,question,as_of_date\nE1,What is the rent?,\n", encoding="utf-8")
        answers = await run_batch(slow, q, Path(tmp) / "o.jsonl", per_question_timeout_s=0.01)
        print(
            json.dumps(
                answers[0].model_dump(mode="json", include={"answer", "status", "notes", "error"})
            )
        )


def api_checks() -> None:
    title("NO: HTTP validation and rejected URLs (in-process API, memory graph, no LLM)")
    settings = Settings(
        graph_backend="memory",
        llm_api_key="",
        sec_user_agent="",
        llm_base_url="https://api.invalid/v1",
        admin_token="audit-admin-token",
        ask_rate_limit_per_minute=8,
    )
    with TestClient(create_app(build_container(settings))) as client:
        for label, headers in (("no token", {}), ("wrong token", {"X-Admin-Token": "guess"})):
            r = client.post(
                "/documents", json={"url": "https://www.sec.gov/x.htm"}, headers=headers
            )
            print(r.status_code, label, r.json())
        client.headers["X-Admin-Token"] = "audit-admin-token"
        for url in (
            "http://www.sec.gov/x.htm",
            "https://evil.example/x.htm",
            "https://www.sec.gov.evil.example/x.htm",
            "https://www.sec.gov@evil.example/x.htm",
        ):
            r = client.post("/documents", json={"url": url})
            print(r.status_code, url, r.json())
        r = client.post("/documents", json={"url": "https://www.sec.gov/x.htm", "doc_id": "../x"})
        print(r.status_code, "bad doc_id", r.json())
        r = client.post("/documents", json={"url": "https://www.sec.gov/x.htm"})
        print(r.status_code, "SEC_USER_AGENT missing", r.json())
        for label, path in (
            ("unknown document", "/documents/NOPE/text"),
            ("unknown lease", "/leases/NOPE/timeline"),
            ("unknown job", "/jobs/NOPE"),
        ):
            r = client.get(path)
            print(r.status_code, label, r.json())
        for label, payload in (
            ("question of 5000 characters", {"question": "rent " * 1000}),
            ("question of 2 characters", {"question": "hi"}),
            ("bad date", {"question": "What is the rent?", "as_of_date": "June 2009"}),
        ):
            r = client.post("/ask", json=payload)
            print(r.status_code, label, r.json()["detail"][0]["msg"])
        r = client.post("/ask", json={"question": "What is the rent?", "question_id": "x" * 100000})
        print(
            r.status_code,
            "100000-character question_id accepted, echoed length",
            len(r.json().get("question_id", "")),
        )
        codes = [client.post("/ask", json={"question": "What is the rent?"}) for _ in range(9)]
        refused = [r for r in codes if r.status_code == 429]
        print(
            f"rate limit 8/min, after earlier /ask calls: {len(refused)} of 9 refused,",
            f"Retry-After={refused[0].headers['retry-after'] if refused else None}",
        )
        r = client.options(
            "/documents",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        print(
            "CORS preflight from https://evil.example:",
            r.status_code,
            "allow-origin =",
            r.headers.get("access-control-allow-origin"),
        )


async def main() -> None:
    await polish_checks()
    await retry_after_checks()
    await bad_note_check()
    await ingest_checks()
    await data_checks()


if __name__ == "__main__":
    asyncio.run(main())
    api_checks()
