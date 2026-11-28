import json

import pytest

from leaseintel.domain.models import FactType
from leaseintel.extract.extractor import FactExtractor
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.pipeline import Pipeline
from leaseintel.understand.profiler import SYSTEM as PROFILE_SYSTEM
from leaseintel.understand.profiler import Profiler
from tests.conftest import mk_fact


class RoutingLLM:
    """Answers the profile prompt and the extraction prompt differently, counting calls."""

    def __init__(self):
        self.calls = 0

    async def complete_json(self, *, system, user):
        self.calls += 1
        if system == PROFILE_SYSTEM:
            if "THIRD AMENDMENT" in user:
                return {
                    "title": "Third Amendment",
                    "doc_type": "amendment",
                    "tenant": "NVE Corporation",
                    "landlord": "Carlson Real Estate Company",
                    "premises": "Bryant Lake, Eden Prairie",
                    "signed_date": "2007-12-17",
                    "effective_date": "2009-01-01",
                    "original_lease_date": "1998-10-01",
                    "amendment_ordinal": 3,
                }
            if "FIFTH AMENDMENT" in user:
                return {
                    "title": "Fifth Amendment",
                    "doc_type": "amendment",
                    "tenant": "QuickLogic Corporation",
                    "landlord": "NetApp, Inc.",
                    "premises": "1277 Orleans Drive, Sunnyvale",
                    "signed_date": "2015-06-18",
                    "original_lease_date": "1996-06-17",
                    "amendment_ordinal": 5,
                }
            return {
                "title": "Lease",
                "doc_type": "original_lease",
                "tenant": "Nonvolatile Electronics, Inc.",
                "landlord": "Glenborough Properties, L.P.",
                "premises": "Valley View Road, Eden Prairie",
                "signed_date": "1998-10-01",
                "original_lease_date": "1998-10-01",
            }
        if "THIRD AMENDMENT" in user:
            return {
                "facts": [
                    {
                        "type": "premises_area_sqft",
                        "value": 21362,
                        "quote": "approximately 21,362 square feet",
                    }
                ]
            }
        return {"facts": []}


async def test_process_is_incremental_and_loads_graph(store):
    llm = RoutingLLM()
    graph = MemoryGraphStore()
    pipeline = Pipeline(store, graph, Profiler(llm), FactExtractor(llm))

    first = await pipeline.process()
    assert sorted(first.profiled) == ["D18", "D20", "D21"] and not first.failed
    leases = await graph.list_leases()
    nve = next(x for x in leases if "1998" in x.id)
    assert nve.doc_ids == ["D18", "D20"]
    facts = await graph.facts(nve.id)
    assert [f.type.value for f in facts] == ["premises_area_sqft"]
    assert facts[0].lease_id == nve.id and facts[0].effective_inferred

    calls_after_first = llm.calls
    second = await pipeline.process()  # nothing new: no LLM calls at all
    assert second.profiled == [] and second.extracted == []
    assert llm.calls == calls_after_first

    # a fresh process rebuilds the graph from the on-disk cache without any LLM
    rebuilt = MemoryGraphStore()
    await Pipeline(store, rebuilt).sync_graph()
    assert len(await rebuilt.list_leases()) == len(leases)


async def test_sync_marks_duplicates_and_loads_only_the_primary_facts(store, profiles):
    third = profiles[1]
    copy = third.model_copy(update={"doc_id": "D22"})
    text = store.text("D20")
    store.save("D22", "https://www.sec.gov/x/D22.htm", text.encode(), "EX-10 4 a.htm " + text)
    graph = MemoryGraphStore()
    pipeline = Pipeline(store, graph)
    root = store.root
    for p in (profiles[0], third, copy):
        (root / "profiles" / f"{p.doc_id}.json").write_text(p.model_dump_json(), encoding="utf-8")
    quote = "approximately 21,362 square feet"
    for doc_id in ("D20", "D22"):
        fact = mk_fact(doc_id, FactType.PREMISES_AREA_SQFT, 21362, text=quote, quote=quote)
        (root / "facts" / f"{doc_id}.json").write_text(
            json.dumps([fact.model_dump(mode="json")]), encoding="utf-8"
        )

    link = await pipeline.sync_graph()

    lease = link.doc_to_lease["D20"]
    assert [f.doc_id for f in await graph.facts(lease)] == ["D20"]
    docs = {d.doc_id: d for d in await graph.documents(lease)}
    assert docs["D22"].duplicate_of == "D20"
    assert link.amends_edges == [("D20", "D18")]


class FixedLLM:
    def __init__(self, facts, fail=False):
        self.facts, self.fail, self.users = facts, fail, []

    async def complete_json(self, *, system, user):
        self.users.append(user)
        if self.fail:
            raise TimeoutError("boom")
        return {"facts": self.facts}


def _cached(store, profiles):
    """D20 with one cached rent and one cached area fact."""
    (store.root / "profiles").mkdir(exist_ok=True)
    (store.root / "facts").mkdir(exist_ok=True)
    (store.root / "profiles" / "D20.json").write_text(
        profiles[1].model_dump_json(), encoding="utf-8"
    )
    text = store.text("D20")
    old = [
        mk_fact("D20", kind, value, text=text, quote="approximately 21,362 square feet")
        for kind, value in (
            (FactType.PREMISES_AREA_SQFT, 21362),
            (FactType.MONTHLY_BASE_RENT, 1.5),
        )
    ]
    path = store.root / "facts" / "D20.json"
    path.write_text(json.dumps([f.model_dump(mode="json") for f in old]), encoding="utf-8")
    return path, [f.model_dump(mode="json") for f in old]


async def test_reextract_replaces_only_requested_types_and_is_idempotent(store, profiles):
    path, old = _cached(store, profiles)
    llm = FixedLLM(
        [
            {
                "type": "expiration_date",
                "value": "2015-12-31",
                "quote": "through December 31, 2015",
            },
            {"type": "monthly_base_rent", "value": 9, "quote": "not asked for"},
        ]
    )
    pipeline = Pipeline(store, MemoryGraphStore(), extractor=FactExtractor(llm))
    kinds = [FactType.EXPIRATION_DATE, FactType.RENEWAL_OPTION]

    report = await pipeline.reextract("D20", kinds)
    first = path.read_bytes()
    await pipeline.reextract("D20", kinds)

    assert path.read_bytes() == first
    saved = json.loads(first)
    assert saved[:2] == old  # untouched facts, including types not requested
    assert [f["type"] for f in saved[2:]] == ["expiration_date"]
    assert [f.type for f in report.facts] == [FactType.EXPIRATION_DATE]
    assert "Emit ONLY facts of these types" in llm.users[0]


@pytest.mark.parametrize("llm", [FixedLLM([]), FixedLLM([], fail=True)])
async def test_reextract_never_erases_on_empty_or_failed_answer(store, profiles, llm):
    path, _ = _cached(store, profiles)
    before = path.read_bytes()
    pipeline = Pipeline(store, MemoryGraphStore(), extractor=FactExtractor(llm))
    await pipeline.reextract("D20", [FactType.PREMISES_AREA_SQFT])
    assert path.read_bytes() == before


async def test_reextract_does_not_merge_a_deleted_right(store, profiles):
    path, _ = _cached(store, profiles)
    before = path.read_bytes()
    llm = FixedLLM(
        [
            {
                "type": "termination_right",
                "value": "The earlier termination right is deleted.",
                "quote": "Tenant may cancel the Lease effective December 31, 2012",
            }
        ]
    )
    pipeline = Pipeline(store, MemoryGraphStore(), extractor=FactExtractor(llm))
    report = await pipeline.reextract("D20", [FactType.TERMINATION_RIGHT])
    assert report.dropped == ["describes a deleted provision, not a right"]
    assert path.read_bytes() == before
