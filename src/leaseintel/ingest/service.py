"""Ingestion use-cases: manifest -> store, and "add one document by URL"."""

from __future__ import annotations

import csv
import logging
import re
from pathlib import Path

from leaseintel.ingest import cleaner
from leaseintel.ingest.fetcher import EdgarFetcher
from leaseintel.ingest.store import DocumentStore
from leaseintel.util.concurrency import run_bounded

log = logging.getLogger(__name__)

_CIK = re.compile(r"/edgar/data/(\d+)/")


def cik_from_url(url: str) -> str | None:
    m = _CIK.search(url)
    return m.group(1) if m else None


class IngestService:
    def __init__(self, fetcher: EdgarFetcher, store: DocumentStore) -> None:
        self._fetcher = fetcher
        self._store = store

    async def ingest_url(self, url: str, doc_id: str | None = None) -> str:
        """Download + clean one document. Idempotent: the same URL is never fetched twice."""
        async with self._store.url_lock(url):
            existing = self._store.find_by_url(url)
            if existing:
                return existing
            doc_id = self._store.reserve_id(doc_id)
            try:
                raw = await self._fetcher.fetch(url)
                self._store.save(doc_id, url, raw, cleaner.clean(raw, url=url))
            finally:
                self._store.release_id(doc_id)
        log.info("ingested %s <- %s", doc_id, url)
        return doc_id

    async def ingest_manifest(self, csv_path: Path) -> dict[str, str | None]:
        """Ingest every row of a doc_id,url CSV. Returns {doc_id: error or None}."""
        with open(csv_path, newline="", encoding="utf-8") as fh:
            rows = [
                (r["doc_id"].strip(), r["url"].strip()) for r in csv.DictReader(fh) if r.get("url")
            ]
        jobs = {doc_id: (lambda d=doc_id, u=url: self.ingest_url(u, d)) for doc_id, url in rows}
        outcomes = await run_bounded(jobs, limit=3, timeout_s=180)
        return {
            k: (None if o.ok else f"{type(o.error).__name__}: {o.error}")
            for k, o in outcomes.items()
        }
