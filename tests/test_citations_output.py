"""The answer JSON's citations (`quote`, `location`) and a batch file that is not UTF-8.

Unlike the other tests, some of these read the committed data/ folder (never writing to it), so
that every loaded fact is checked. All are offline.
"""

import json
import re
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leaseintel import cli
from leaseintel.agent import compose
from leaseintel.agent.graph import AgentDeps, LeaseAgent
from leaseintel.api.app import create_app
from leaseintel.bootstrap import Container
from leaseintel.config import Settings
from leaseintel.domain.models import Answer
from leaseintel.eval.batch import BatchFileError, answer_rows, parse_questions, run_batch, to_jsonl
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.ingest.store import DocumentStore
from leaseintel.pipeline import Pipeline
from leaseintel.retrieval.bm25 import TextRetriever
from leaseintel.util.text import citation_location, display_clean

REPO = Path(__file__).parent.parent
LOCATION = re.compile(r"^(?:section \d{1,2}(?:\.\d{1,2})*, )?characters (\d+)-(\d+)$")


class ReadOnlyStore(DocumentStore):
    def mark_synced(self, when=None):  # loading must not write data/state.json
        return None


@pytest.fixture
async def corpus():
    store = ReadOnlyStore(REPO / "data")
    graph = MemoryGraphStore()
    await Pipeline(store, graph).sync_graph()
    agent = LeaseAgent(
        AgentDeps(
            graph=graph,
            load_text=store.text,
            retriever=TextRetriever(store.text),
            today=lambda: date(2026, 11, 29),
        )
    )
    facts = [f for lease in await graph.list_leases() for f in await graph.facts(lease.id)]
    return store, graph, agent, facts


def _client(store, graph, agent):
    settings = Settings(data_dir=store.root, graph_backend="memory", ask_rate_limit_per_minute=0)
    container = Container(settings, store, graph, None, Pipeline(store, graph), agent)
    return TestClient(create_app(container))  # not entered: the graph is loaded already


class _Citing:
    """Stands in for the nodes before `verify`: an answer that cites one given fact."""

    def __init__(self, agent, fact):
        self.agent, self.fact = agent, fact

    async def ainvoke(self, state):
        draft = Answer(
            answer="cited",
            status="answered",
            sources=compose.sources_for([self.fact]),
            facts_used=compose.fact_refs([self.fact]),
        )
        return await self.agent._verify({"answer": draft, "notes": []})


async def test_every_loaded_fact_is_quoted_exactly_by_ask_and_by_the_batch_line(corpus):
    store, graph, agent, facts = corpus
    assert len(facts) == 171
    cleaned_differs = 0
    client = _client(store, graph, agent)
    for fact in facts:
        agent._graph = _Citing(agent, fact)  # verify and the final shaping stay real
        reply = client.post("/ask", json={"question": "cite this fact"}).json()
        line = to_jsonl([await agent.ask("cite this fact")])
        assert line.count("\n") == len(line.splitlines()) == 1
        text = store.text(fact.doc_id)
        for body in (reply, json.loads(line)):
            [source] = body["sources"]
            start, end = source["char_start"], source["char_end"]
            assert source["quote"] == text[start:end], fact.id
            assert (start, end) == (fact.span.char_start, fact.span.char_end)
            found = LOCATION.match(source["location"])
            assert found and (int(found[1]), int(found[2])) == (start, end), source["location"]
            assert body["facts_used"][0]["quote"] == display_clean(fact.span.quote)
        # what a click on the citation highlights: the same span, cleaned for the screen
        shown = client.get(f"/documents/{fact.doc_id}/text?start={start}&end={end}").json()
        assert shown["match"] == display_clean(source["quote"])
        cleaned_differs += display_clean(source["quote"]) != source["quote"]
    assert cleaned_differs == 10  # cp1252 punctuation stored as control characters


async def test_sample_questions_quote_the_stored_text(corpus):
    store, _, agent, _ = corpus
    rows = parse_questions((REPO / "examples/sample_questions.csv").read_text("utf-8-sig"))
    answers = await answer_rows(agent, rows)
    assert [a.status for a in answers] == ["answered", "answered", "answered", "not_found"]
    for source in (s for a in answers for s in a.sources):
        assert source.quote == store.text(source.doc_id)[source.char_start : source.char_end]
    assert [s.location for a in answers for s in a.sources] == [
        "section 4, characters 1792-1844",
        "section 2, characters 2623-2703",
        "characters 651-798",  # cached as "3, char 651": 3 is a page number
    ]


async def test_a_quote_that_is_not_in_the_stored_text_is_still_withheld(corpus):
    _, _, agent, facts = corpus
    fact = facts[0]
    wrong = fact.span.model_copy(update={"quote": fact.span.quote + " and a free parking lot"})
    agent._graph = _Citing(agent, fact.model_copy(update={"span": wrong}))
    answer = await agent.ask("cite this fact")
    assert (answer.status, answer.reason, answer.sources) == ("not_found", "source_unavailable", [])


@pytest.mark.parametrize(
    "case", json.loads((Path(__file__).parent / "display_cases.json").read_text("utf-8"))["cases"]
)
def test_display_cleanup_vectors_shared_with_the_ui(case):
    assert display_clean(case["stored"]) == case["shown"]


def test_jsonl_escapes_line_separating_characters_without_changing_them():
    quote = "a\x85b\u2028c\u2029d\x93e"
    line = to_jsonl([Answer(answer=quote)])
    assert line.splitlines() == [line[:-1]]
    assert json.loads(line)["answer"] == quote


# --- location -------------------------------------------------------------------------------------


def _location(text, hint, quote="THE QUOTE"):
    start = text.index(quote)
    return citation_location(text, hint, start, start + len(quote)), start, start + len(quote)


@pytest.mark.parametrize(
    "text, hint, section",
    [
        ("4. Rent. THE QUOTE", "4., char 9", "4"),
        ("4. | Rent. THE QUOTE", "4., char 9", "4"),
        ("2.9. MONTHLY RENT: THE QUOTE", "2.9., char 9", "2.9"),
        ("1.3 Term: THE QUOTE", "1.3, char 9", "1.3"),
        ("4.2.1 Rent. THE QUOTE", "4.2.1, char 9", "4.2.1"),
        ("4.2.1. Rent. THE QUOTE", "4.2.1., char 9", "4.2.1"),
        ("17.\nCounterparts\n. THE QUOTE", "17., char 9", "17"),
        # lettered paragraphs under a heading stay in it
        ("4. Rent.\n(a) First.\n(b) THE QUOTE", "4., char 9", "4"),
        ("4. Rent.\nA. Commencing in May, THE QUOTE", "4., char 9", "4"),
        # a heading with a letter, which the cached number does not name, starts something else
        ("4.1 Rent.\n4.2(a) Taxes. THE QUOTE", "4.1, char 9", None),
        ("4. Rent.\n4.A Taxes. THE QUOTE", "4., char 9", None),
        ("4.1 Rent.\n4.2a Taxes. THE QUOTE", "4.1, char 9", None),
        # not headings: a bare number, a year, a house number, an amount, prose
        ("EX-10\n\n3\n\nex.htm THE QUOTE", "3, char 9", None),
        ("ending April 14,\n2019. The THE QUOTE", "2019., char 9", None),
        ("11409. Valley View THE QUOTE", "11409., char 9", None),
        ("6.50 | $11,571.08 THE QUOTE", "6.50, char 9", None),
        ("by this\n\narticle\n\nor THE QUOTE", "article\n\nor, char 9", None),
        # the section has ended
        ("70. Counterparts.\nIN WITNESS WHEREOF, signed. THE QUOTE", "70., char 9", None),
        ("6. Option.\nEXHIBIT A\nTHE QUOTE", "6., char 9", None),
        # a later real heading than the cached number
        ("2.2. RENT: $1\n2.3. DATE: THE QUOTE", "2.2., char 9", None),
        # nothing cached, or only an offset
        ("4. Rent. THE QUOTE", None, None),
        ("4. Rent. THE QUOTE", "char 9", None),
        ("THE QUOTE", "4., char 0", None),
    ],
)
def test_citation_location(text, hint, section):
    got, start, end = _location(text, hint)
    offsets = f"characters {start}-{end}"
    assert got == (f"section {section}, {offsets}" if section else offsets)


def test_a_quote_that_begins_with_the_next_heading_is_not_given_the_previous_one():
    text = "2.16. STATE: Minnesota.\n\n2.18. TENANT'S SHARE: 14%."
    got, start, end = _location(text, "2.16., char 25", quote="2.18. TENANT'S SHARE: 14%.")
    assert got == f"characters {start}-{end}"


# --- a batch file that is not UTF-8 ---------------------------------------------------------------

CP1252_CSV = "question_id,question,as_of_date\nS1,What was NVE\u2019s rent?,\n".encode("cp1252")


@pytest.mark.parametrize("payload", [CP1252_CSV, "question_id".encode("utf-16")], ids=str)
async def test_run_batch_refuses_a_file_that_is_not_utf8(tmp_path, payload):
    (tmp_path / "q.csv").write_bytes(payload)
    with pytest.raises(BatchFileError, match="not UTF-8"):
        await run_batch(None, tmp_path / "q.csv", tmp_path / "out.jsonl")  # type: ignore[arg-type]
    assert not (tmp_path / "out.jsonl").exists()


def test_eval_exits_1_with_a_message_for_a_file_that_is_not_utf8(
    monkeypatch, capsys, tmp_path, store
):
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(data_dir=store.root, graph_backend="memory")
    )
    (tmp_path / "q.csv").write_bytes(CP1252_CSV)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["eval", "q.csv", "out.jsonl"])
    assert stopped.value.code == 1
    assert "q.csv: the file is not UTF-8 text; save it as CSV UTF-8" in capsys.readouterr().out
    assert not (tmp_path / "out.jsonl").exists()
