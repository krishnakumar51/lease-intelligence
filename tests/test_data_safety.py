"""Group D: unique document ids, one process() at a time, backup before --force."""

import argparse
import asyncio
import json

import pytest

from leaseintel import cli
from leaseintel.config import Settings
from leaseintel.extract.extractor import FactExtractor
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.graph.neo4j_store import Neo4jGraphStore
from leaseintel.ingest.service import IngestService
from leaseintel.ingest.store import DocumentStore
from leaseintel.pipeline import MissingTextError, Pipeline, ProcessReport
from leaseintel.understand.profiler import Profiler


class SlowFetcher:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        self.calls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.calls.append(url)
        await asyncio.sleep(0.01)
        if url in self.fail:
            raise RuntimeError("download failed")
        return f"lease text of {url}".encode()


def _service(store, fetcher):
    return IngestService(fetcher, store)  # type: ignore[arg-type]


def _urls(n):
    return [f"https://www.sec.gov/Archives/edgar/data/1/{i}.txt" for i in range(n)]


async def test_concurrent_adds_get_different_ids_and_keep_every_document(tmp_path):
    store, fetcher = DocumentStore(tmp_path / "data"), SlowFetcher()
    urls = _urls(6)
    # one service per call, as the API builds them, all on the same store
    ids = await asyncio.gather(*(_service(store, fetcher).ingest_url(u) for u in urls))
    assert sorted(ids) == [f"D0{i}" for i in range(1, 7)] == store.doc_ids()
    assert {store.meta(i)["url"] for i in ids} == set(urls)
    assert all(store.meta(i)["url"] in store.text(i) for i in ids)
    assert not list(store.meta_dir.glob("*.lock"))


async def test_two_stores_on_one_directory_do_not_share_an_id(tmp_path):
    """Stands for the CLI adding while the server does: they share only the files."""
    first, second = DocumentStore(tmp_path / "data"), DocumentStore(tmp_path / "data")
    a, b = _urls(2)
    ids = await asyncio.gather(
        _service(first, SlowFetcher()).ingest_url(a),
        _service(second, SlowFetcher()).ingest_url(b),
    )
    assert len(set(ids)) == 2 and first.doc_ids() == sorted(ids)


async def test_the_same_url_added_twice_at_once_is_stored_once(tmp_path):
    store, fetcher = DocumentStore(tmp_path / "data"), SlowFetcher()
    url = _urls(1)[0]
    ids = await asyncio.gather(*(_service(store, fetcher).ingest_url(url) for _ in range(3)))
    assert set(ids) == {"D01"} and fetcher.calls == [url]


async def test_the_same_explicit_id_cannot_be_taken_twice(tmp_path):
    store, fetcher = DocumentStore(tmp_path / "data"), SlowFetcher()
    a, b = _urls(2)
    results = await asyncio.gather(
        _service(store, fetcher).ingest_url(a, "D07"),
        _service(store, fetcher).ingest_url(b, "D07"),
        return_exceptions=True,
    )
    assert results[0] == "D07" and isinstance(results[1], ValueError)
    assert store.meta("D07")["url"] == a


async def test_a_failed_download_releases_its_id(tmp_path):
    store = DocumentStore(tmp_path / "data")
    a, b = _urls(2)
    with pytest.raises(RuntimeError):
        await _service(store, SlowFetcher(fail={a})).ingest_url(a)
    assert await _service(store, SlowFetcher()).ingest_url(b) == "D01"


async def test_a_leftover_reservation_is_skipped_and_explained(tmp_path):
    store = DocumentStore(tmp_path / "data")
    (store.meta_dir / "D01.lock").touch()  # e.g. the process was killed mid-download
    assert await _service(store, SlowFetcher()).ingest_url(_urls(1)[0]) == "D02"
    with pytest.raises(ValueError, match=r"D01\.lock"):
        await _service(store, SlowFetcher()).ingest_url("https://www.sec.gov/z.txt", "D01")


# --- process() ----------------------------------------------------------------------------------


class CountingLLM:
    def __init__(self, watch=None) -> None:
        self.calls = 0
        self.watch = watch  # called at the first request, to see the disk at that moment

    async def complete_json(self, *, system, user):
        if self.calls == 0 and self.watch:
            self.watch()
        self.calls += 1
        await asyncio.sleep(0.005)
        if "doc_type" in system:
            return {"doc_type": "original_lease", "signed_date": "2000-01-01"}
        return {"facts": []}


def _pipeline(tmp_path, llm, documents=2):
    store = DocumentStore(tmp_path / "data")
    for i in range(1, documents + 1):
        store.save(f"D0{i}", f"https://www.sec.gov/{i}.txt", b"x", f"LEASE number {i}")
    return Pipeline(store, MemoryGraphStore(), Profiler(llm), FactExtractor(llm))


async def test_concurrent_process_runs_do_not_repeat_llm_work(tmp_path):
    llm = CountingLLM()
    pipeline = _pipeline(tmp_path, llm)
    first, second = await asyncio.gather(pipeline.process(), pipeline.process())
    assert llm.calls == 4  # two documents, one profile and one extraction each
    assert sorted(first.extracted + second.extracted) == ["D01", "D02"]


def _backups(tmp_path):
    return sorted((tmp_path / "data-backups").glob("data-*"))


async def test_force_backs_up_data_before_the_first_llm_request(tmp_path):
    corrected = '[{"reviewed": "by hand"}]'
    seen = {}

    def look():
        backups = _backups(tmp_path)
        seen["facts"] = (backups[0] / "facts" / "D01.json").read_text(encoding="utf-8")

    llm = CountingLLM(watch=look)
    pipeline = _pipeline(tmp_path, llm)
    (tmp_path / "data" / "facts" / "D01.json").write_text(corrected, encoding="utf-8")

    report = await pipeline.process(force=True)

    assert seen["facts"] == corrected  # the copy existed before any request
    assert (tmp_path / "data" / "facts" / "D01.json").read_text(encoding="utf-8") == "[]"
    backup = _backups(tmp_path)[0]
    assert report.backup == str(backup)
    assert (backup / "facts" / "D01.json").read_text(encoding="utf-8") == corrected
    assert (backup / "raw" / "D01.txt").read_bytes() == b"x"


async def test_each_forced_run_keeps_its_own_backup(tmp_path):
    pipeline = _pipeline(tmp_path, CountingLLM())
    await pipeline.process(force=True)
    await pipeline.process(force=True)
    assert len(_backups(tmp_path)) == 2


async def test_no_backup_without_force_or_without_an_llm(tmp_path):
    pipeline = _pipeline(tmp_path, CountingLLM())
    assert (await pipeline.process()).backup is None
    store = DocumentStore(tmp_path / "data")
    with pytest.raises(RuntimeError):
        await Pipeline(store, MemoryGraphStore()).process(force=True)
    assert not (tmp_path / "data-backups").exists()


async def test_force_stops_if_the_backup_fails(tmp_path, monkeypatch):
    llm = CountingLLM()
    pipeline = _pipeline(tmp_path, llm)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("leaseintel.pipeline.shutil.copytree", broken)
    with pytest.raises(OSError):
        await pipeline.process(force=True)
    assert llm.calls == 0 and not list((tmp_path / "data" / "profiles").glob("*.json"))


@pytest.mark.parametrize("force", [True, False])
def test_cli_warns_before_a_forced_run(monkeypatch, capsys, force):
    printed_before_run = []

    class Stub:
        async def process(self, *, force):
            printed_before_run.append(capsys.readouterr().out)
            return ProcessReport(backup="data-backups/data-x" if force else None)

    class Container:
        pipeline = Stub()

        async def aclose(self):
            return None

    monkeypatch.setattr(cli, "get_settings", lambda: None)
    monkeypatch.setattr(cli, "build_container", lambda _settings: Container())
    assert asyncio.run(cli._process(argparse.Namespace(force=force))) == 0
    after = capsys.readouterr().out
    assert ("reviewed corrections will be overwritten" in printed_before_run[0]) is force
    assert ("data-backups/data-x" in after) is force


# --- any lease text missing: the whole load is refused and the graph left as it was ----------------


def _cache(store, profiles, facts):
    """Write profiles and facts into the store's cache, as `process` leaves them."""
    for p in profiles:
        (store.root / "profiles").mkdir(parents=True, exist_ok=True)
        (store.root / "profiles" / f"{p.doc_id}.json").write_text(p.model_dump_json(), "utf-8")
    for doc_id in {f.doc_id for f in facts}:
        (store.root / "facts").mkdir(parents=True, exist_ok=True)
        mine = [f.model_dump(mode="json") for f in facts if f.doc_id == doc_id]
        (store.root / "facts" / f"{doc_id}.json").write_text(json.dumps(mine), "utf-8")


class WatchedGraph(MemoryGraphStore):
    """Counts the writes: a refused load must not make any."""

    writes = 0

    async def replace_all(self, snapshot):
        self.writes += 1
        await super().replace_all(snapshot)


async def _loaded(store, profiles, facts):
    graph = WatchedGraph()
    pipeline = Pipeline(store, graph)
    _cache(store, profiles, facts)
    await pipeline.sync_graph()
    return pipeline, graph


def _lose_text(store, doc_id):
    (store.text_dir / f"{doc_id}.txt").unlink()


def _garble_text(store, doc_id):
    (store.text_dir / f"{doc_id}.txt").write_bytes(b"\xff\xfe broken")


@pytest.mark.parametrize("damage", [_lose_text, _garble_text], ids=["missing", "unreadable"])
async def test_one_missing_text_refuses_the_whole_load(store, profiles, nve_facts, damage):
    pipeline, graph = await _loaded(store, profiles[:3], nve_facts)
    before, stamp = graph._snap, store.last_updated()
    damage(store, "D20")
    with pytest.raises(MissingTextError) as refused:
        await pipeline.sync_graph()
    assert refused.value.doc_ids == ["D20"] and "NOT changed" in str(refused.value)
    assert graph.writes == 1 and graph._snap is before  # untouched, other leases too
    assert {
        f.doc_id for lease in await graph.list_leases() for f in await graph.facts(lease.id)
    } == {
        "D18",
        "D20",
    }
    assert store.last_updated() == stamp


async def test_every_missing_document_is_named(store, profiles, nve_facts):
    pipeline, _ = await _loaded(store, profiles[:3], nve_facts)
    for doc_id in ("D21", "D18"):
        _lose_text(store, doc_id)
    with pytest.raises(MissingTextError) as refused:
        await pipeline.sync_graph()
    assert refused.value.doc_ids == ["D18", "D21"]


async def test_a_load_into_an_empty_graph_is_refused_too(store, profiles, nve_facts):
    graph = WatchedGraph()
    _cache(store, profiles[:3], nve_facts)
    _lose_text(store, "D20")
    with pytest.raises(MissingTextError):
        await Pipeline(store, graph).sync_graph()
    assert graph.writes == 0 and await graph.list_leases() == []


async def test_a_copy_does_not_excuse_a_missing_text(store, profiles, nve_facts):
    d20 = next(p for p in profiles if p.doc_id == "D20")
    text = store.text("D20")
    store.save("D30", "https://www.sec.gov/d30.txt", text.encode(), text)
    pipeline, _ = await _loaded(
        store, [profiles[0], d20, d20.model_copy(update={"doc_id": "D30"})], nve_facts
    )
    _lose_text(store, "D20")
    with pytest.raises(MissingTextError, match="D20"):
        await pipeline.sync_graph()


async def test_a_document_only_the_graph_still_knows_blocks_the_load(store, profiles, nve_facts):
    # a host that lost an added filing: profile, facts and text went together
    pipeline, graph = await _loaded(store, profiles[:3], nve_facts)
    for part in ("profiles/D20.json", "facts/D20.json", "text/D20.txt", "meta/D20.json"):
        (store.root / part).unlink()
    with pytest.raises(MissingTextError) as refused:
        await pipeline.sync_graph()
    assert refused.value.doc_ids == ["D20"] and graph.writes == 1


async def test_a_file_that_is_not_a_lease_needs_no_text(store, profiles, nve_facts):
    pipeline, graph = await _loaded(store, profiles, nve_facts)  # D10 is not a lease document
    if store.has("D10"):
        (store.text_dir / "D10.txt").unlink(missing_ok=True)
    await pipeline.sync_graph()
    assert graph.writes == 2


async def test_neo4j_gets_no_write_session_for_a_refused_load(store, profiles, nve_facts):
    class Neo4jSpy(Neo4jGraphStore):
        wrote = False

        def __init__(self):  # no driver, no connection
            pass

        async def list_leases(self):
            return []

        async def replace_all(self, snapshot):
            self.wrote = True

    graph = Neo4jSpy()
    _cache(store, profiles[:3], nve_facts)
    _lose_text(store, "D20")
    with pytest.raises(MissingTextError):
        await Pipeline(store, graph).sync_graph()
    assert graph.wrote is False


@pytest.mark.parametrize("force", [False, True])
async def test_process_stops_before_any_model_request_or_backup(store, profiles, nve_facts, force):
    class NeverAsked:
        async def complete_json(self, *, system, user):
            raise AssertionError("no model request may be made")

    _cache(store, profiles[:2], [f for f in nve_facts if f.doc_id == "D18"])
    _lose_text(store, "D20")  # D20 still waits for extraction
    llm = NeverAsked()
    graph = WatchedGraph()
    pipeline = Pipeline(store, graph, Profiler(llm), FactExtractor(llm))
    with pytest.raises(MissingTextError, match="D20"):
        await pipeline.process(force=force)
    assert graph.writes == 0 and not (store.root / "facts" / "D20.json").exists()
    assert not (store.root.parent / "data-backups").exists()


@pytest.mark.parametrize(
    "argv", [["sync-graph"], ["process"], ["eval", "q.csv", "out.jsonl"]], ids=lambda a: a[0]
)
def test_cli_exits_1_and_names_the_documents(monkeypatch, capsys, tmp_path, argv):
    class Refusing:
        async def sync_graph(self):
            raise MissingTextError(["D18", "D20"])

        async def process(self, force=False):
            raise MissingTextError(["D18", "D20"])

    class Container:
        pipeline = Refusing()
        agent = None

        async def aclose(self):
            return None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "build_container", lambda settings: Container())
    monkeypatch.setattr(cli, "get_settings", lambda: Settings(graph_backend="memory"))
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    out = capsys.readouterr().out
    assert stopped.value.code == 1
    assert "The graph was NOT changed" in out and "D18, D20" in out
    assert not (tmp_path / "out.jsonl").exists()
