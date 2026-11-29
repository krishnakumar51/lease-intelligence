"""Orchestrates the offline stages: profile -> link -> extract -> load graph.

Incremental by construction: profiles and facts are cached per document under data/, so adding a
document only calls the LLM for that document. Linking and graph loading are deterministic and
cheap, so they are re-run for the whole corpus every time (that is what makes new amendments slot
into the right lease without a rebuild).
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leaseintel.domain.models import DocType, DocumentProfile, Fact, FactType
from leaseintel.extract.extractor import ExtractionReport, FactExtractor
from leaseintel.graph.store import GraphSnapshot, GraphStore
from leaseintel.ingest.service import cik_from_url
from leaseintel.ingest.store import DocumentStore
from leaseintel.understand.linker import assign_leases
from leaseintel.understand.profiler import Profiler
from leaseintel.util.concurrency import run_bounded
from leaseintel.util.text import body_fingerprint

log = logging.getLogger(__name__)


@dataclass
class ProcessReport:
    profiled: list[str] = field(default_factory=list)
    extracted: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    unlinked: list[str] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)  # extraction windows failed; will retry
    failed: dict[str, str] = field(default_factory=dict)
    dropped_facts: int = 0
    backup: str | None = None  # where data/ was copied before a forced run
    causes: dict[str, BaseException] = field(default_factory=dict)  # why failed or incomplete


class MissingTextError(RuntimeError):
    """The graph load was refused, and the graph left as it was: lease texts are missing."""

    def __init__(self, doc_ids: list[str]) -> None:
        self.doc_ids = doc_ids
        super().__init__(
            "The graph was NOT changed. The text file (data/text/<id>.txt) is missing or "
            f"unreadable for these lease documents: {', '.join(doc_ids)}. Loading without them "
            "could give out-of-date answers. Restore the files from version control or a backup, "
            "then try again."
        )


class LLMRequired(RuntimeError):
    """A step that reads documents was asked for and no language model is configured."""


class Pipeline:
    def __init__(
        self,
        store: DocumentStore,
        graph: GraphStore,
        profiler: Profiler | None = None,
        extractor: FactExtractor | None = None,
    ) -> None:
        self._store = store
        self._graph = graph
        self._profiler = profiler
        self._extractor = extractor
        self._profiles_dir = store.root / "profiles"
        self._facts_dir = store.root / "facts"
        self._profiles_dir.mkdir(parents=True, exist_ok=True)
        self._facts_dir.mkdir(parents=True, exist_ok=True)
        self._process_lock = asyncio.Lock()
        # proposals rejected by extractions of this process; the cache does not keep them
        self._rejections: dict[str, list[tuple[str, Any]]] = {}

    # --- cache -------------------------------------------------------------
    def load_profiles(self) -> list[DocumentProfile]:
        return [
            DocumentProfile.model_validate_json(p.read_text(encoding="utf-8"))
            for p in sorted(self._profiles_dir.glob("*.json"))
        ]

    def load_facts(self) -> list[Fact]:
        facts: list[Fact] = []
        for p in sorted(self._facts_dir.glob("*.json")):
            facts.extend(Fact.model_validate(x) for x in json.loads(p.read_text(encoding="utf-8")))
        return facts

    def is_processed(self, doc_id: str) -> bool:
        """Nothing is left to read: a profile and, for a lease document, its facts are cached."""
        path = self._profiles_dir / f"{doc_id}.json"
        if not path.exists():
            return False
        profile = DocumentProfile.model_validate_json(path.read_text(encoding="utf-8"))
        return not profile.relevant or (self._facts_dir / f"{doc_id}.json").exists()

    def profile_of(self, doc_id: str) -> DocumentProfile | None:
        """The cached profile, with `duplicate_of` set as it is in the graph."""
        profiles = self.load_profiles()
        self._mark_duplicates(profiles)
        return next((p for p in profiles if p.doc_id == doc_id), None)

    def rejections(self, doc_id: str) -> list[tuple[str, Any]] | None:
        """(reason, proposal) pairs, or None if this process did not extract the document."""
        return self._rejections.get(doc_id)

    def _readable(self, doc_id: str) -> bool:
        try:
            self._store.text(doc_id)
        except (OSError, UnicodeDecodeError):
            return False
        return True

    async def check_texts(self) -> None:
        """Raise MissingTextError if any lease document lacks a readable text file.

        Lease documents are those of the cache and those already in the graph: on a host that
        lost an added filing, its profile is gone with its text, and only the graph knows it.
        Reads only.
        """
        needed = set(assign_leases(self.load_profiles()).doc_to_lease)
        needed.update(d for lease in await self._graph.list_leases() for d in lease.doc_ids)
        missing = sorted(d for d in needed if not self._readable(d))
        if missing:
            raise MissingTextError(missing)

    # --- stages ------------------------------------------------------------
    def backup_data(self) -> Path:
        """Copy the whole data directory to data-backups/<name>-<UTC time>, beside it."""
        root = self._store.root.resolve()
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
        target = root.parent / "data-backups" / f"{root.name}-{stamp}Z"
        shutil.copytree(root, target, ignore=shutil.ignore_patterns("*.lock"))
        return target

    async def process(self, *, force: bool = False) -> ProcessReport:
        """Runs one at a time: a second call waits, then finds the first one's results cached."""
        if self._profiler is None or self._extractor is None:
            raise LLMRequired("An LLM is required to process documents. Set LLM_API_KEY in .env.")
        async with self._process_lock:
            return await self._process(force)

    async def _process(self, force: bool) -> ProcessReport:
        assert self._extractor is not None
        report = ProcessReport()
        await self.check_texts()  # before any model request: the load at the end would be refused
        if force:  # if the copy fails, this raises before anything is overwritten
            report.backup = str(self.backup_data())
            log.warning("forced run: data backed up to %s", report.backup)
        doc_ids = self._store.doc_ids()

        todo = [d for d in doc_ids if force or not (self._profiles_dir / f"{d}.json").exists()]
        jobs = {d: (lambda d=d: self._profile_one(d)) for d in todo}
        for doc_id, outcome in (await run_bounded(jobs, limit=3, timeout_s=240)).items():
            if outcome.ok:
                report.profiled.append(doc_id)
            else:
                report.failed[doc_id] = f"profile: {type(outcome.error).__name__}: {outcome.error}"
                if outcome.error is not None:
                    report.causes[doc_id] = outcome.error

        profiles = {p.doc_id: p for p in self.load_profiles()}
        todo_x = [
            d
            for d, p in profiles.items()
            if p.relevant and (force or not (self._facts_dir / f"{d}.json").exists())
        ]
        for doc_id in todo_x:
            result = await self._extractor.extract(profiles[doc_id], self._store.text(doc_id))
            report.dropped_facts += len(result.dropped)
            self._rejections[doc_id] = result.rejected
            if result.complete:
                (self._facts_dir / f"{doc_id}.json").write_text(
                    json.dumps(
                        [f.model_dump(mode="json") for f in result.facts],
                        indent=1,
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                report.extracted.append(doc_id)
            else:
                report.incomplete.append(doc_id)  # not cached -> retried next run
                report.causes[doc_id] = result.errors[0]

        link = await self.sync_graph()
        report.excluded, report.unlinked = link.excluded, link.unlinked
        return report

    async def reextract(self, doc_id: str, types: Collection[FactType]) -> ExtractionReport:
        """Redo only `types` for one document and merge them into its cached facts.

        A requested type is replaced only if verified facts of it came back, so an empty answer
        never erases anything. Other facts are left as they are. Nothing is written if a window
        failed. The graph is not touched: run sync_graph afterwards.
        """
        if self._extractor is None:
            raise RuntimeError("An LLM is required to re-extract. Set LLM_API_KEY in .env.")
        profile = next((p for p in self.load_profiles() if p.doc_id == doc_id), None)
        if profile is None or not profile.relevant:
            raise ValueError(f"{doc_id} has no profile of a lease document")
        path = self._facts_dir / f"{doc_id}.json"
        if not path.exists():
            raise ValueError(f"{doc_id} has no cached facts; run `process` first")
        result = await self._extractor.extract(profile, self._store.text(doc_id), types=types)
        if result.complete and result.facts:
            replaced = {f.type.value for f in result.facts}
            cached = json.loads(path.read_text(encoding="utf-8"))
            kept = [f for f in cached if f["type"] not in replaced]
            new = [f.model_dump(mode="json") for f in result.facts]
            path.write_text(json.dumps(kept + new, indent=1, ensure_ascii=False), encoding="utf-8")
        return result

    async def _profile_one(self, doc_id: str) -> None:
        assert self._profiler is not None
        meta = self._store.meta(doc_id)
        profile = await self._profiler.profile(
            doc_id=doc_id,
            url=meta["url"],
            cik=cik_from_url(meta["url"]),
            text=self._store.text(doc_id),
        )
        (self._profiles_dir / f"{doc_id}.json").write_text(
            profile.model_dump_json(indent=1), encoding="utf-8"
        )

    def _mark_duplicates(self, profiles: list[DocumentProfile]) -> None:
        """The first doc_id with a given text is the primary; later copies point to it."""
        primary: dict[tuple[str | None, str], str] = {}
        for p in sorted(profiles, key=lambda p: p.doc_id):
            if not p.relevant or not self._readable(p.doc_id):
                continue  # only `profile_of` gets here with such a document; a load is refused
            key = (p.filer_cik, body_fingerprint(self._store.text(p.doc_id)))
            first = primary.setdefault(key, p.doc_id)
            p.duplicate_of = None if first == p.doc_id else first

    async def sync_graph(self):  # noqa: ANN201
        """Load cached profiles + facts into the graph (deterministic, idempotent).

        All or nothing: with any lease text missing it raises MissingTextError before writing, as
        a load without one document's terms would present older terms as current.
        """
        await self.check_texts()
        profiles = self.load_profiles()
        self._mark_duplicates(profiles)
        link = assign_leases(profiles)
        by_id = {p.doc_id: p for p in profiles}
        facts = []
        for f in self.load_facts():
            lease_id = link.doc_to_lease.get(f.doc_id)
            if not lease_id:  # facts of excluded documents are never loaded
                continue
            profile = by_id[f.doc_id]
            abated = f.type == FactType.MONTHLY_BASE_RENT and float(f.value) == 0
            if profile.duplicate_of or abated:  # the primary copy speaks for duplicates
                continue
            authoritative = profile.doc_type != DocType.OTHER_LEASE_DOC
            facts.append(
                f.model_copy(update={"lease_id": lease_id, "authoritative": authoritative})
            )
        await self._graph.replace_all(
            GraphSnapshot(
                leases=link.leases,
                profiles=[p for p in profiles if p.doc_id in link.doc_to_lease],
                facts=facts,
                amends_edges=link.amends_edges,
            )
        )
        self._store.mark_synced()  # only after the graph accepted the load
        log.info("graph synced: %d leases, %d facts", len(link.leases), len(facts))
        return link

    def cache_dir(self) -> Path:
        return self._store.root
