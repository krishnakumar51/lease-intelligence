"""GET /status, adding a document with its change report, and POST /batch. All offline."""

import asyncio
import json
import logging
import time
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leaseintel.agent.graph import AgentDeps, LeaseAgent
from leaseintel.api import app as app_module
from leaseintel.api.app import create_app
from leaseintel.bootstrap import Container
from leaseintel.change_report import build_change_report
from leaseintel.config import Settings
from leaseintel.domain.models import DocType, DocumentProfile, FactType
from leaseintel.eval.batch import BatchFileError, parse_questions, run_batch
from leaseintel.extract.extractor import SYSTEM as EXTRACT_SYSTEM
from leaseintel.extract.extractor import FactExtractor
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.graph.store import GraphSnapshot
from leaseintel.ingest import cleaner
from leaseintel.ingest.fetcher import BlockedURL, ConfigError, FetchError
from leaseintel.ingest.service import IngestService
from leaseintel.ingest_job import explain
from leaseintel.llm.client import LLMBudgetExceeded, LLMError, LLMTimeout
from leaseintel.pipeline import LLMRequired, MissingTextError, Pipeline
from leaseintel.retrieval.bm25 import TextRetriever
from leaseintel.understand.linker import assign_leases
from leaseintel.understand.profiler import Profiler
from tests.conftest import D18_TEXT, D20_TEXT, mk_fact

TOKEN = "test-admin-token-for-ingest"
ADMIN = {"X-Admin-Token": TOKEN}
BASE = "https://www.sec.gov/Archives/edgar/data/724910/000/"
OLD_URL, NEW_URL = BASE + "lease.txt", BASE + "amendment-3.txt"
NVE = "L-724910-1998-10-01"

ORIGINAL: dict[str, Any] = {
    "title": "Lease",
    "doc_type": "original_lease",
    "tenant": "Nonvolatile Electronics, Inc.",
    "premises": "Unit 4, 11405-11411 Valley View Road, Eden Prairie, Minnesota",
    "signed_date": "1998-10-01",
    "original_lease_date": "1998-10-01",
}
AMENDMENT: dict[str, Any] = {
    "title": "Third Amendment",
    "doc_type": "amendment",
    "tenant": "NVE Corporation",
    "premises": "Bryant Lake Business Center, Eden Prairie, Minnesota",
    "signed_date": "2007-12-17",
    "effective_date": "2009-01-01",
    "original_lease_date": "1998-10-01",
    "amendment_ordinal": 3,
}
PROPOSALS = [
    {
        "type": "monthly_base_rent",
        "value": 11571.08,
        "effective_from": "2009-01-01",
        "effective_to": "2009-12-31",
        "quote": "1/1/09-12/31/09 | $6.50 | $11,571.08 | $138,853.00",
    },
    {
        "type": "expiration_date",
        "value": "2015-12-31",
        "effective_from": "2009-01-01",
        "quote": "from January 1, 2009 through December 31, 2015",
    },
    {"type": "security_deposit", "value": 5, "quote": "words that are not in the document"},
]


class FakeModel:
    def __init__(self, profile=AMENDMENT, proposals=PROPOSALS, fail_on=None):
        self.profile, self.proposals, self.fail_on = profile, proposals, fail_on
        self.calls = 0

    async def complete_json(self, *, system, user):
        self.calls += 1
        step = "extract" if system == EXTRACT_SYSTEM else "profile"
        if self.fail_on and self.fail_on[0] == step:
            raise self.fail_on[1]
        return {"facts": self.proposals} if step == "extract" else dict(self.profile)


class FakeFetcher:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    async def fetch(self, url):
        self.asked.append(url)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page


class Setup:
    """One lease (D18, NVE's original) already read, and the API on top of the real pipeline."""

    def __init__(self, tmp_path, store, model, pages=None):
        self.store, self.model = store, model
        self.graph = MemoryGraphStore()
        self.fetcher = FakeFetcher(pages or {NEW_URL: D20_TEXT.encode()})
        self.pipeline = Pipeline(
            store,
            self.graph,
            Profiler(model) if model else None,
            FactExtractor(model) if model else None,
        )
        # replace what the shared fixture stored with one finished document
        for path in [*store.meta_dir.glob("*"), *store.text_dir.glob("*")]:
            path.unlink()
        store.save("D18", OLD_URL, D18_TEXT.encode(), D18_TEXT)
        original = DocumentProfile(doc_id="D18", url=OLD_URL, filer_cik="724910", **ORIGINAL)
        facts = [
            mk_fact(
                "D18",
                FactType.EXPIRATION_DATE,
                "2003-12-31",
                text=D18_TEXT,
                quote="Base Rent: 2003",
                eff_from=date(1998, 10, 1),
                signed=date(1998, 10, 1),
            )
        ]
        (store.root / "profiles" / "D18.json").write_text(original.model_dump_json(), "utf-8")
        (store.root / "facts" / "D18.json").write_text(
            json.dumps([f.model_dump(mode="json") for f in facts]), "utf-8"
        )
        settings = Settings(data_dir=store.root, graph_backend="memory", admin_token=TOKEN)
        agent = LeaseAgent(
            AgentDeps(graph=self.graph, load_text=store.text, retriever=TextRetriever(store.text))
        )
        self.container = Container(settings, store, self.graph, None, self.pipeline, agent)
        self.container.ingest_service = lambda: IngestService(self.fetcher, store)  # type: ignore[method-assign,arg-type]
        self.app = create_app(self.container)


def _finish(client, job):
    for _ in range(500):
        if job["state"] in ("done", "failed"):
            return job
        time.sleep(0.01)
        job = client.get(f"/jobs/{job['id']}").json()
    raise AssertionError(f"job did not finish: {job}")


def _add(client, url=NEW_URL):
    response = client.post("/documents", json={"url": url}, headers=ADMIN)
    assert response.status_code == 202, response.text
    return _finish(client, response.json())


# --- GET /status ----------------------------------------------------------------------------------


def test_status_counts_the_graph_and_says_when_it_was_loaded(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    before = datetime.now(UTC)
    with TestClient(setup.app) as c:  # start-up loads the memory graph
        body = c.get("/status").json()
    loaded = datetime.fromisoformat(body.pop("last_updated"))
    assert body == {"leases": 1, "documents": 1, "facts": 1, "graph_backend": "memory"}
    assert before <= loaded <= datetime.now(UTC)
    state = json.loads((store.root / "state.json").read_text("utf-8"))
    assert datetime.fromisoformat(state["last_updated"]) == loaded
    assert not (store.root / "state.tmp").exists()


@pytest.mark.parametrize("content", [None, "not json", "{}", '{"last_updated": 5}'])
def test_without_a_recorded_load_the_newest_fetch_is_used(store, content):
    stamps = ["2026-01-02T03:04:05+00:00", "2026-03-04T05:06:07+00:00"]
    for doc_id, stamp in zip(store.doc_ids(), stamps * 5, strict=False):
        meta = {**store.meta(doc_id), "fetched_at": stamp}
        (store.meta_dir / f"{doc_id}.json").write_text(json.dumps(meta), "utf-8")
    if content is not None:
        (store.root / "state.json").write_text(content, "utf-8")
    assert store.last_updated() == datetime.fromisoformat(stamps[1])


def test_with_nothing_stored_there_is_no_time(tmp_path):
    from leaseintel.ingest.store import DocumentStore

    assert DocumentStore(tmp_path / "empty").last_updated() is None


async def test_a_failed_graph_load_does_not_move_the_time(store):
    class Refusing(MemoryGraphStore):
        async def replace_all(self, snapshot):
            raise OSError("graph down")

    store.mark_synced(datetime(2020, 1, 1, tzinfo=UTC))
    with pytest.raises(OSError):
        await Pipeline(store, Refusing()).sync_graph()
    assert store.last_updated() == datetime(2020, 1, 1, tzinfo=UTC)


def test_status_is_503_when_the_graph_cannot_be_read(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())

    async def broken():
        raise OSError("graph down at secret-host")

    with TestClient(setup.app) as c:
        setup.graph.list_leases = broken  # type: ignore[method-assign]
        r = c.get("/status")
    assert r.status_code == 503 and r.json() == {"detail": "the graph cannot be read"}


# --- adding a document ----------------------------------------------------------------------------


def test_adding_an_amendment_reports_what_changed(tmp_path, store, caplog):
    setup = Setup(tmp_path, store, FakeModel())
    caplog.set_level(logging.DEBUG)
    with TestClient(setup.app) as c:
        job = _add(c)
        status = c.get("/status").json()
        text_of_job = c.get(f"/jobs/{job['id']}").text
    assert (job["state"], job["doc_id"], job["already_ingested"]) == ("done", "D19", False)
    report = job["report"]
    assert (report["doc_id"], report["doc_type"]) == ("D19", "amendment")
    lease = report["lease"]
    assert (lease["lease_id"], lease["is_new"], lease["linked"], lease["position"]) == (
        NVE,
        False,
        True,
        2,
    )
    assert [d["doc_id"] for d in lease["chain"]] == ["D18", "D19"]
    added = {a["type"]: [f["value"] for f in a["facts"]] for a in report["added"]}
    assert added == {"expiration_date": ["2015-12-31"], "monthly_base_rent": [11571.08]}
    assert [(r["type"], r["value"]) for r in report["rejected"]] == [("security_deposit", "5")]
    assert "quote was not found" in report["rejected"][0]["reason"]
    assert report["checked"] == [
        {"type": "expiration_date", "as_of": "2009-01-01"},
        {"type": "monthly_base_rent", "as_of": "2009-01-01"},
    ]
    # a new rent is an addition; the new expiration changes what the lease said before
    (changed,) = report["conflicts"]
    assert (changed["type"], changed["kind"]) == ("expiration_date", "changed")
    assert changed["before"] == [{"value": "2003-12-31", "doc_id": "D18"}]
    assert changed["after"] == [{"value": "2015-12-31", "doc_id": "D19"}]
    assert (status["documents"], status["facts"]) == (2, 3)
    # the admin token is neither logged nor echoed
    assert TOKEN not in caplog.text and TOKEN not in text_of_job


def test_a_url_already_added_returns_its_id_without_downloading_or_reading(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    with TestClient(setup.app) as c:
        _add(c)
        calls, asked = setup.model.calls, list(setup.fetcher.asked)

        def no_fetcher():
            raise ConfigError("SEC_USER_AGENT is not set")

        setup.container.ingest_service = no_fetcher  # type: ignore[method-assign]
        for url, doc_id in ((NEW_URL, "D19"), (OLD_URL, "D18")):
            r = c.post("/documents", json={"url": url}, headers=ADMIN)
            job = r.json()
            assert r.status_code == 202 and job["state"] == "done"
            assert (job["doc_id"], job["already_ingested"]) == (doc_id, True)
            assert f"already added as {doc_id}" in job["detail"]
            assert job["report"]["lease"]["is_new"] is False
            assert c.get(f"/jobs/{job['id']}").json() == job
        assert (setup.model.calls, setup.fetcher.asked) == (calls, asked)
        # what this process rejected is remembered; for an older document nothing is claimed
        assert job["report"]["rejected"] is None


def test_a_document_of_an_unknown_lease_starts_a_new_one(tmp_path, store):
    other = {**ORIGINAL, "title": "Other lease", "signed_date": "2019-02-13"}
    other["original_lease_date"] = "2019-02-13"
    setup = Setup(tmp_path, store, FakeModel(profile=other, proposals=[]))
    with TestClient(setup.app) as c:
        report = _add(c)["report"]
    assert report["lease"]["is_new"] is True and report["lease"]["position"] == 1
    assert report["added"] == [] and report["conflicts"] == [] and report["checked"] == []


def test_a_filing_that_is_not_a_lease_says_so(tmp_path, store):
    loan = {"title": "Loan", "doc_type": "not_a_lease"}
    setup = Setup(tmp_path, store, FakeModel(profile=loan))
    with TestClient(setup.app) as c:
        report = _add(c)["report"]
    assert report["lease"] is None and report["added"] == []
    assert "Not a lease document" in report["notes"][0]


@pytest.mark.parametrize(
    "model, words",
    [
        (None, "No language model is configured"),
        (FakeModel(fail_on=("profile", LLMError("HTTP 401: key sk-secret"))), "HTTP 401"),
        (FakeModel(fail_on=("extract", LLMTimeout("slow"))), "did not answer in time"),
        (FakeModel(fail_on=("extract", LLMBudgetExceeded("over"))), "spending limit"),
    ],
)
def test_a_reading_failure_is_told_in_plain_words(tmp_path, store, model, words):
    setup = Setup(tmp_path, store, model)
    with TestClient(setup.app) as c:
        job = _add(c)
    assert (job["state"], job["doc_id"], job["report"]) == ("failed", "D19", None)
    assert words in job["detail"] and "saved as D19" in job["detail"]
    assert "sk-secret" not in job["detail"] and "Traceback" not in job["detail"]


def test_submitting_a_failed_url_again_reads_it(tmp_path, store):
    model = FakeModel(fail_on=("extract", LLMTimeout("slow")))
    setup = Setup(tmp_path, store, model)
    with TestClient(setup.app) as c:
        assert _add(c)["state"] == "failed"
        model.fail_on = None
        again = _add(c)
    assert (again["state"], again["doc_id"], again["already_ingested"]) == ("done", "D19", True)
    assert setup.fetcher.asked == [NEW_URL]  # not downloaded twice


def test_the_lxml_failure_is_explained_and_nothing_is_saved(tmp_path, store, monkeypatch):
    def blocked(raw, *, url=""):
        raise RuntimeError("lxml, the HTML parser, could not be loaded: DLL load failed")

    monkeypatch.setattr(cleaner, "clean", blocked)
    setup = Setup(tmp_path, store, FakeModel())
    with TestClient(setup.app) as c:
        job = _add(c)
    assert job["state"] == "failed" and job["doc_id"] is None
    assert "HTML reader (lxml) could not be loaded" in job["detail"]
    assert "Restart the server" in job["detail"] and "DLL load failed" in job["detail"]
    assert store.doc_ids() == ["D18"] and not list(store.meta_dir.glob("*.lock"))


@pytest.mark.parametrize(
    "error, words",
    [
        (FetchError("https://www.sec.gov/x: HTTP 404"), "could not be downloaded from SEC"),
        (BlockedURL("refused: elsewhere"), "only https://*.sec.gov"),
        (KeyError("internal /srv/path"), "Something went wrong (KeyError)"),
    ],
)
def test_a_download_failure_is_told_in_plain_words(tmp_path, store, error, words):
    setup = Setup(tmp_path, store, FakeModel(), pages={NEW_URL: error})
    with TestClient(setup.app) as c:
        job = _add(c)
    assert job["state"] == "failed" and words in job["detail"]
    assert "/srv/path" not in job["detail"] and store.doc_ids() == ["D18"]


def test_a_missing_llm_has_its_own_error_type():
    assert "LLM_API_KEY" in explain(LLMRequired("x"))


# --- the conflicts in a change report -------------------------------------------------------------


async def _report(facts, new_doc="D30", **profile):
    """A graph of D18's lease with `facts`, and the report for `new_doc`."""
    fields = {"signed_date": date(2007, 1, 1), **profile}
    docs = [
        DocumentProfile(doc_id="D18", doc_type=DocType.ORIGINAL_LEASE, filer_cik="724910",
                        original_lease_date=date(1998, 10, 1), signed_date=date(1998, 10, 1)),
        DocumentProfile(doc_id=new_doc, doc_type=DocType.AMENDMENT, filer_cik="724910",
                        original_lease_date=date(1998, 10, 1), **fields),
    ]  # fmt: skip
    link = assign_leases(docs)
    graph = MemoryGraphStore()
    stamped = [f.model_copy(update={"lease_id": NVE}) for f in facts]
    await graph.replace_all(GraphSnapshot(leases=link.leases, profiles=docs, facts=stamped))
    return await build_change_report(graph, docs[1], earlier_lease_ids={NVE}, rejected=[])


def _deposit(doc_id, value, eff, signed: date | None = date(2007, 1, 1)):
    text = f"deposit {value}"
    return mk_fact(
        doc_id,
        FactType.SECURITY_DEPOSIT,
        value,
        text=text,
        quote=text,
        eff_from=eff,
        signed=signed,
    )


async def test_equal_documents_that_disagree_are_reported_as_conflicting():
    day = date(2007, 1, 1)
    report = await _report([_deposit("D18", 100.0, day), _deposit("D30", 200.0, day)])
    (found,) = report.conflicts
    assert (found.kind, found.after_status, found.as_of) == ("conflicting", "conflicting", day)
    assert {(v.doc_id, v.value) for v in found.after} == {("D18", 100.0), ("D30", 200.0)}


async def test_a_conflict_that_starts_later_is_found_too():
    later = date(2010, 1, 1)
    report = await _report(
        [
            _deposit("D30", 100.0, date(2008, 1, 1)),
            _deposit("D30", 200.0, later),
            _deposit("D18", 300.0, later, signed=date(2007, 1, 1)),
        ]
    )
    assert [(c.kind, c.as_of) for c in report.conflicts] == [("conflicting", later)]


@pytest.mark.parametrize("old, new, found", [(100.0, 100.0, 0), (100.0, 200.0, 1)])
async def test_only_a_different_value_is_a_change(old, new, found):
    report = await _report(
        [
            _deposit("D18", old, date(1998, 10, 1), signed=date(1998, 10, 1)),
            _deposit("D30", new, date(2007, 1, 1)),
        ]
    )
    assert len(report.conflicts) == found and len(report.checked) == 1


async def test_a_retroactive_document_is_checked_from_its_signing():
    report = await _report(
        [_deposit("D30", 5.0, date(2006, 1, 1))], effective_date=date(2006, 1, 1)
    )
    assert [c.as_of for c in report.checked] == [date(2007, 1, 1)]


async def test_an_undated_document_is_reported_as_not_checked():
    report = await _report([_deposit("D30", 5.0, None, signed=None)], signed_date=None)
    assert report.checked == [] and report.conflicts == []
    assert "Not checked for conflicts" in " ".join(report.notes)


# --- POST /batch ----------------------------------------------------------------------------------

HEADER = "question_id,question,as_of_date\n"
ASK = "What was NVE's monthly base rent?"
CSV = {"Content-Type": "text/csv"}


def _batch(client, body, headers=CSV):
    return client.post("/batch", content=body, headers=headers)


@pytest.fixture
def api(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    setup.container.settings.batch_rate_limit_per_minute = 0
    with TestClient(create_app(setup.container)) as client:
        yield client


@pytest.mark.parametrize(
    "bad, words",
    [
        ("03/04/2009", "ambiguous"),
        ("2009-02-30", "not a real date"),
        ("31 Feb 2009", "not a real date"),
        ("2009/06/01", "could not be read"),
        ("2009-06-01x", "could not be read"),
        ("2009-6-1", "could not be read"),
        ("today", "could not be read"),
    ],
)
def test_a_bad_date_is_an_error_for_its_row_and_never_means_today(api, bad, words):
    body = _batch(api, f"{HEADER}A,When does NVE's lease expire?,{bad}\n").json()
    (row,) = body["rows"]
    assert row["as_of_text"] == bad and row["error"].startswith("as_of_date: ")
    assert words in row["error"]
    answer = row["answer"]
    assert (answer["status"], answer["reason"], answer["values"]) == ("not_found", "error", {})
    assert answer["assumed_today"] is None and answer["resolved_as_of"] is None


@pytest.mark.parametrize(
    "written, day, inferred",
    [
        ("01-06-2009", "2009-06-01", False),
        ("1 June 2009", "2009-06-01", False),
        ('"June 1, 2009"', "2009-06-01", False),
        ("13/06/2009", "2009-06-13", False),
        ("Jun 2009", "2009-06-01", True),
        ("2009", "2009-01-01", True),
    ],
)
def test_a_csv_date_cell_is_read_leniently(api, written, day, inferred):
    (row,) = _batch(api, f"{HEADER}A,When does NVE's lease expire?,{written}\n").json()["rows"]
    assert row["error"] is None and row["answer"]["as_of_date"] == day
    assert ("In as_of_date, read '" in row["answer"]["notes"]) is inferred


def test_a_question_in_a_file_uses_the_same_rules(api):
    text = (
        f"{HEADER}"
        "A,What was the Eden Prairie lease expiration date in 2002?,\n"
        "B,When does the Eden Prairie lease expire after the rent increase?,\n"
        "C,When does the Eden Prairie lease expire on 03/04/2009?,\n"
    )
    first, second, third = (r["answer"] for r in _batch(api, text).json()["rows"])
    assert (first["resolved_as_of"], first["inferred_date_from"]) == ("2002-01-01", "in 2002")
    assert "after the rent increase" in second["date_warning"]
    assert second["assumed_today"] == date.today().isoformat()
    assert third["reason"] == "needs_date"


def test_every_row_gives_one_line_in_order_even_with_equal_ids(api):
    text = (
        f"{HEADER}"
        "A,When does NVE's lease expire?,2000-01-01\n"
        "A,When does NVE's lease expire?,2002-01-01\n"
        "\n"
        ",,\n"
        "B,hi,\n"
        ",When does NVE's lease expire?,\n"
        "C,When does NVE's lease expire?,2000-01-01,extra\n"
        "D,,2000-01-01\n"
    )
    body = _batch(api, text.encode()).json()
    rows = body["rows"]
    assert [r["question_id"] for r in rows] == ["A", "A", "B", "Q6", "C", "D"]
    assert [bool(r["error"]) for r in rows] == [False, False, True, False, True, True]
    assert [r["answer"]["as_of_date"] for r in rows[:2]] == ["2000-01-01", "2002-01-01"]
    assert rows[3]["answer"]["assumed_today"] == date.today().isoformat()
    assert "more fields than columns" in rows[4]["error"]
    lines = [json.loads(line) for line in body["jsonl"].splitlines()]
    assert lines == [r["answer"] for r in rows] and body["jsonl"].endswith("\n")


async def test_the_download_is_what_the_eval_command_writes(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    setup.container.settings.batch_rate_limit_per_minute = 0
    text = f"{HEADER}S1,When does NVE's lease expire?,2000-01-01\nS2,{ASK},bad\n"
    with TestClient(setup.app) as c:
        downloaded = _batch(c, ("﻿" + text).encode()).json()["jsonl"]
    source, out = tmp_path / "q.csv", tmp_path / "out.jsonl"
    source.write_text(text, "utf-8")
    await run_batch(setup.container.agent, source, out)
    assert out.read_text("utf-8") == downloaded


@pytest.mark.parametrize(
    "body, status, words",
    [
        (b"", 400, "empty"),
        (HEADER.encode(), 400, "no question rows"),
        (b"question_id,question,as_of\n1,What is the rent?,2009-01-01\n", 400, "as_of_date"),
        (b"id,text\n1,x\n", 400, "missing: question_id, question, as_of_date"),
        ("question_id,question,as_of_date\n1,Caf\xe9 rent?,\n".encode("latin-1"), 400, "UTF-8"),
        ((HEADER + f"1,{ASK},\n" * 51).encode(), 422, "51 question rows; the limit is 50"),
        (HEADER.encode() + b"x" * (200 * 1024), 413, "larger than 200 KB"),
    ],
)  # fmt: skip
def test_a_file_that_cannot_be_used_is_refused_with_a_reason(api, body, status, words):
    r = _batch(api, body)
    assert r.status_code == status and words in r.json()["detail"]


def test_fifty_rows_are_accepted(api):
    r = _batch(api, (HEADER + f"1,{ASK},2000-01-01\n" * 50).encode())
    assert r.status_code == 200 and len(r.json()["rows"]) == 50


@pytest.mark.parametrize("content_type", ["text/plain", "multipart/form-data", ""])
def test_only_text_csv_is_taken(api, content_type):
    r = _batch(api, f"{HEADER}1,{ASK},\n".encode(), {"Content-Type": content_type})
    assert r.status_code == 415


def test_batch_has_its_own_rate_limit(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    body = f"{HEADER}1,{ASK},2000-01-01\n".encode()
    with TestClient(setup.app) as c:
        assert [_batch(c, body).status_code for _ in range(3)] == [200, 200, 429]
        limited = _batch(c, body)
        assert "question files" in limited.json()["detail"]
        assert 1 <= int(limited.headers["retry-after"]) <= 60
        assert c.post("/ask", json={"question": ASK}).status_code == 200


def test_rows_that_do_not_finish_in_time_say_so(api, monkeypatch):
    async def slow(self, question, as_of=None, question_id="", **_):
        await asyncio.sleep(30)

    monkeypatch.setattr(LeaseAgent, "ask", slow)
    monkeypatch.setattr(app_module, "BATCH_DEADLINE_S", 0.05)
    started = time.monotonic()
    body = _batch(api, (HEADER + f"1,{ASK},\n" * 5).encode()).json()
    assert time.monotonic() - started < 5
    assert [r["error"].split(":")[0] for r in body["rows"]] == ["TimeoutError"] * 5


def test_the_parser_names_what_is_wrong_with_the_file():
    with pytest.raises(BatchFileError, match="missing: as_of_date"):
        parse_questions("question_id,question\n1,What is the rent?\n")


# --- D20's text goes missing: the older expiry must never become the answer -----------------------

EXPIRY_Q = "When does NVE's Eden Prairie lease expire?"
D05_TEXT = "SECOND AMENDMENT TO LEASE. The new Expiration Date is December 31, 2008."


def _with_amendments(setup):
    """The shape of the real lease: D18 (2003), D05 (2008) and D20 (2015) state the expiry."""
    store = setup.store
    for doc_id, text, profile, value, quote, signed in (
        (
            "D05",
            D05_TEXT,
            {**AMENDMENT, "signed_date": "2003-12-01", "effective_date": None,
             "amendment_ordinal": 2},
            "2008-12-31",
            "new Expiration Date is December 31, 2008",
            date(2003, 12, 1),
        ),
        (
            "D20",
            D20_TEXT,
            AMENDMENT,
            "2015-12-31",
            "from January 1, 2009 through December 31, 2015",
            date(2007, 12, 17),
        ),
    ):  # fmt: skip
        url = BASE + f"{doc_id}.txt"
        store.save(doc_id, url, text.encode(), text)
        cached = DocumentProfile(doc_id=doc_id, url=url, filer_cik="724910", **profile)
        (store.root / "profiles" / f"{doc_id}.json").write_text(cached.model_dump_json(), "utf-8")
        fact = mk_fact(
            doc_id, FactType.EXPIRATION_DATE, value, text=text, quote=quote,
            eff_from=signed, signed=signed,
        )  # fmt: skip
        (store.root / "facts" / f"{doc_id}.json").write_text(
            json.dumps([fact.model_dump(mode="json")]), "utf-8"
        )


def _ask_expiry(client):
    return client.post("/ask", json={"question": EXPIRY_Q, "as_of_date": "2009-06-01"}).json()


async def test_after_a_refused_reload_the_older_expiry_is_not_the_answer(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    _with_amendments(setup)
    with TestClient(setup.app) as c:
        first = _ask_expiry(c)
        assert first["values"] == {"expiration_date": "2015-12-31"}
        graph_before = setup.graph._snap
        (store.text_dir / "D20.txt").unlink()

        withheld = _ask_expiry(c)
        assert withheld["reason"] == "source_unavailable" and withheld["values"] == {}

        with pytest.raises(MissingTextError, match="D20"):
            await setup.pipeline.sync_graph()
        after = _ask_expiry(c)
        assert setup.graph._snap is graph_before
        assert after == withheld  # still withheld
        said = json.dumps(after)
        assert "2008" not in said and "D05" not in said and "2003-12-31" not in said

        store.save("D20", BASE + "D20.txt", D20_TEXT.encode(), D20_TEXT)  # the file is back
        await setup.pipeline.sync_graph()
        assert _ask_expiry(c) == first


def test_the_server_does_not_start_with_a_missing_text(tmp_path, store, caplog):
    setup = Setup(tmp_path, store, FakeModel())
    _with_amendments(setup)
    (store.text_dir / "D20.txt").unlink()
    with pytest.raises(MissingTextError, match="D20"):
        with TestClient(setup.app) as c:
            c.get("/health")
    assert "NOT STARTING. The graph was NOT changed" in caplog.text
    assert setup.graph._snap.facts == [] and setup.graph._snap.leases == []


def test_a_neo4j_server_starts_keeps_its_graph_and_withholds(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    _with_amendments(setup)
    asyncio.run(setup.pipeline.sync_graph())  # the graph as an earlier machine left it
    (store.text_dir / "D20.txt").unlink()
    setup.container.settings.graph_backend = "neo4j"  # start-up does not load the graph
    with TestClient(create_app(setup.container)) as c:
        assert _ask_expiry(c)["reason"] == "source_unavailable"


def test_adding_a_filing_while_a_text_is_missing_changes_nothing(tmp_path, store):
    setup = Setup(tmp_path, store, FakeModel())
    with TestClient(setup.app) as c:
        graph_before = setup.graph._snap
        (store.text_dir / "D18.txt").unlink()
        job = _add(c)
    assert job["state"] == "failed" and "The graph was NOT changed" in job["detail"]
    assert "D18" in job["detail"] and "saved as" in job["detail"]
    assert setup.graph._snap is graph_before and setup.model.calls == 0
