import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from leaseintel.agent.graph import AgentDeps, LeaseAgent
from leaseintel.api.app import create_app
from leaseintel.bootstrap import Container
from leaseintel.config import Settings
from leaseintel.domain.models import FactType
from leaseintel.eval.batch import run_batch
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.graph.store import GraphSnapshot
from leaseintel.retrieval.bm25 import TextRetriever
from leaseintel.understand.linker import assign_leases
from tests.conftest import QL_TEXT, mk_fact


@pytest.fixture
async def agent_and_graph(store, profiles, nve_facts):
    link = assign_leases(profiles)
    facts = [f.model_copy(update={"lease_id": link.doc_to_lease[f.doc_id]}) for f in nve_facts]
    facts.append(
        mk_fact(
            "D21",
            FactType.PREMISES_AREA_SQFT,
            34203,
            text=QL_TEXT,
            quote="about 34,203 square feet",
            eff_from=date(2015, 7, 1),
            signed=date(2015, 6, 18),
            lease=link.doc_to_lease["D21"],
        )
    )
    facts.append(
        mk_fact(
            "D21",
            FactType.PREMISES_AREA_SQFT,
            42624,
            text=QL_TEXT,
            quote="about 42,624",
            eff_from=date(1996, 6, 17),
            eff_to=date(2015, 6, 30),
            signed=date(1996, 6, 17),
            lease=link.doc_to_lease["D21"],
        )
    )
    graph = MemoryGraphStore()
    await graph.replace_all(
        GraphSnapshot(
            leases=link.leases,
            profiles=[p for p in profiles if p.doc_id in link.doc_to_lease],
            facts=facts,
            amends_edges=link.amends_edges,
        )
    )
    agent = LeaseAgent(
        AgentDeps(graph=graph, load_text=store.text, retriever=TextRetriever(store.text), llm=None),
        deadline_s=10,
    )
    return agent, graph


async def test_s1_style_question_is_answered_with_verified_citation(agent_and_graph, store):
    agent, _ = agent_and_graph
    a = await agent.ask(
        "What was NVE's monthly base rent at its Eden Prairie premises?", date(2009, 6, 1), "S1"
    )
    assert a.status == "answered"
    assert a.values == {"monthly_base_rent_usd": 11571.08}
    assert a.sources and a.sources[0].doc_id == "D20"
    s = a.sources[0]
    assert store.text(s.doc_id)[s.char_start : s.char_end] == s.quote  # citation is real text
    assert "$11,571.08" in a.answer and a.as_of_date == date(2009, 6, 1)


async def test_expiration_respects_effective_dates(agent_and_graph):
    agent, _ = agent_and_graph
    early = await agent.ask("When does NVE's Eden Prairie lease expire?", date(2007, 6, 1))
    late = await agent.ask("When does NVE's Eden Prairie lease expire?", date(2013, 6, 1))
    assert early.values["expiration_date"] == "2003-12-31"
    assert late.values["expiration_date"] == "2015-12-31"


async def test_two_leases_of_same_filer_are_told_apart_by_premises(agent_and_graph):
    agent, _ = agent_and_graph
    a = await agent.ask(
        "What is the rentable area of QuickLogic's Sunnyvale premises?", date(2016, 1, 1)
    )
    assert a.values["rentable_area_sqft"] == 34203
    before = await agent.ask(
        "What is the rentable area of QuickLogic's Sunnyvale premises?", date(2015, 1, 1)
    )
    assert before.values["rentable_area_sqft"] == 42624


async def test_missing_fact_is_not_found_and_points_at_nearest_text(agent_and_graph):
    agent, _ = agent_and_graph
    a = await agent.ask(
        "What security deposit did NVE pay for its Eden Prairie lease?", date(2009, 6, 1), "S4"
    )
    assert a.status == "not_found" and a.sources == []
    assert "do not state" in a.answer
    assert "Security Deposit" in a.notes  # closest passage surfaced, flagged as not an answer


async def test_unknown_tenant_is_not_found(agent_and_graph):
    agent, _ = agent_and_graph
    a = await agent.ask("What is the rent for Acme Widgets in Boise?", date(2020, 1, 1))
    assert a.status == "not_found" and a.lease_id is None


async def test_no_date_uses_today_and_says_so(agent_and_graph):
    agent, _ = agent_and_graph
    a = await agent.ask("When does NVE's Eden Prairie lease expire?")
    assert a.as_of_date is None and "No as-of date given" in a.notes


class StubPipeline:
    """The API only needs sync_graph at startup; keep the preloaded in-memory graph intact."""

    async def sync_graph(self):
        return None


def _client(agent, graph, store, tmp_path):
    settings = Settings(data_dir=tmp_path, graph_backend="memory")
    container = Container(
        settings=settings, store=store, graph=graph, llm=None, pipeline=StubPipeline(), agent=agent
    )  # type: ignore[arg-type]
    return create_app(container)


async def test_api_endpoints(agent_and_graph, store, tmp_path):
    agent, graph = agent_and_graph
    app = _client(agent, graph, store, tmp_path)
    with TestClient(app) as c:
        assert c.get("/health").json()["status"] == "ok"
        r = c.post(
            "/ask",
            json={
                "question": "What was NVE's monthly base rent at Eden Prairie?",
                "as_of_date": "2009-06-01",
                "question_id": "S1",
            },
        )
        assert r.status_code == 200 and r.json()["values"]["monthly_base_rent_usd"] == 11571.08
        lease_id = r.json()["lease_id"]
        tl = c.get(f"/leases/{lease_id}/timeline").json()
        assert [e["doc_id"] for e in tl] == ["D18", "D20"]
        assert any(ch["type"] == "expiration_date" for ch in tl[1]["changes"])
        span = r.json()["sources"][0]
        t = c.get(f"/documents/D20/text?start={span['char_start']}&end={span['char_end']}").json()
        assert t["match"] == span["quote"]
        assert c.get("/documents/..%2Fetc/text").status_code == 404
        assert (
            c.post("/documents", json={"url": "https://evil.example.com/x.htm"}).status_code == 400
        )
        assert c.post("/ask", json={"question": "x"}).status_code == 422


async def test_batch_eval_writes_one_json_line_per_question(agent_and_graph, tmp_path):
    agent, _ = agent_and_graph
    q = tmp_path / "q.csv"
    q.write_text(
        "question_id,question,as_of_date\n"
        "S1,What was NVE's monthly base rent at its Eden Prairie premises?,2009-06-01\n"
        "S4,What security deposit did NVE pay for Eden Prairie?,\n"
    )
    out = tmp_path / "out" / "a.jsonl"
    answers = await run_batch(agent, q, out)
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert [x["question_id"] for x in lines] == ["S1", "S4"]
    assert lines[0]["status"] == "answered" and lines[1]["status"] == "not_found"
    for required in ("question_id", "answer", "as_of_date", "values", "status", "sources", "notes"):
        assert required in lines[0]
    assert len(answers) == 2
