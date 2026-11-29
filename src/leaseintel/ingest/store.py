"""On-disk document store: raw bytes, cleaned text and provenance metadata.

data/raw/<doc_id>.<ext>   original bytes (never modified)
data/text/<doc_id>.txt    cleaned text; citations are offsets into this file
data/meta/<doc_id>.json   url, sha256, fetched_at, cleaner_version
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leaseintel.ingest.cleaner import CLEANER_VERSION

log = logging.getLogger(__name__)


def _aware(stamp: str) -> datetime:
    when = datetime.fromisoformat(stamp)
    return when if when.tzinfo else when.replace(tzinfo=UTC)


class DocumentStore:
    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir)
        self.raw_dir = self.root / "raw"
        self.text_dir = self.root / "text"
        self.meta_dir = self.root / "meta"
        for d in (self.raw_dir, self.text_dir, self.meta_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._url_locks: dict[str, asyncio.Lock] = {}

    # --- queries -----------------------------------------------------------
    def doc_ids(self) -> list[str]:
        return sorted(p.stem for p in self.meta_dir.glob("*.json"))

    def has(self, doc_id: str) -> bool:
        return (self.meta_dir / f"{doc_id}.json").exists()

    def meta(self, doc_id: str) -> dict[str, Any]:
        return json.loads((self.meta_dir / f"{doc_id}.json").read_text(encoding="utf-8"))

    def text(self, doc_id: str) -> str:
        return (self.text_dir / f"{doc_id}.txt").read_text(encoding="utf-8")

    def find_by_url(self, url: str) -> str | None:
        for doc_id in self.doc_ids():
            if self.meta(doc_id).get("url") == url:
                return doc_id
        return None

    def next_doc_id(self) -> str:
        nums = [int(d[1:]) for d in self.doc_ids() if d[:1] == "D" and d[1:].isdigit()]
        return f"D{(max(nums) + 1) if nums else 1:02d}"

    # --- state -------------------------------------------------------------
    def _state_path(self) -> Path:
        return self.root / "state.json"

    def mark_synced(self, when: datetime | None = None) -> None:
        """Record a successful graph load. A failure to write it never fails the load."""
        stamp = (when or datetime.now(UTC)).isoformat()
        temporary = self._state_path().with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps({"last_updated": stamp}), encoding="utf-8")
            temporary.replace(self._state_path())  # readers never see half a file
        except OSError as exc:
            log.warning("could not record the time of the graph load: %s", exc)

    def last_updated(self) -> datetime | None:
        """The last recorded graph load; without one, when the newest document was fetched."""
        try:
            state = json.loads(self._state_path().read_text(encoding="utf-8"))
            return _aware(state["last_updated"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        fetched = []
        for doc_id in self.doc_ids():
            try:
                fetched.append(_aware(self.meta(doc_id)["fetched_at"]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return max(fetched, default=None)

    # --- claims -------------------------------------------------------------
    def url_lock(self, url: str) -> asyncio.Lock:
        """Held while one URL is ingested, so that a second request for it waits and finds it."""
        return self._url_locks.setdefault(url, asyncio.Lock())

    def reserve_id(self, doc_id: str | None = None) -> str:
        """Claim a document id before downloading; release it once saved or failed.

        The claim is a file created exclusively, so two ingests never get the same id, whether
        they run in one process or in two (the CLI beside the server).
        """
        if doc_id is not None:
            if not self.has(doc_id) and self._claim(doc_id):
                return doc_id
            if self.has(doc_id):
                raise ValueError(f"doc_id {doc_id} already used for a different URL")
            raise ValueError(
                f"doc_id {doc_id} is reserved by another ingest; if none is running, "
                f"delete {self._claim_path(doc_id).as_posix()}"
            )
        number = int(self.next_doc_id()[1:])
        while True:
            candidate = f"D{number:02d}"
            if self._claim(candidate):
                return candidate
            number += 1

    def release_id(self, doc_id: str) -> None:
        self._claim_path(doc_id).unlink(missing_ok=True)

    def _claim_path(self, doc_id: str) -> Path:
        return self.meta_dir / f"{doc_id}.lock"

    def _claim(self, doc_id: str) -> bool:
        try:
            self._claim_path(doc_id).open("x").close()
        except FileExistsError:
            return False
        if self.has(doc_id):  # saved and released since the caller looked
            self.release_id(doc_id)
            return False
        return True

    # --- writes ------------------------------------------------------------
    def save(self, doc_id: str, url: str, raw: bytes, text: str) -> dict[str, Any]:
        ext = Path(url.split("?")[0]).suffix or ".bin"
        (self.raw_dir / f"{doc_id}{ext}").write_bytes(raw)
        (self.text_dir / f"{doc_id}.txt").write_text(text, encoding="utf-8")
        meta = {
            "doc_id": doc_id,
            "url": url,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "raw_file": f"{doc_id}{ext}",
            "fetched_at": datetime.now(UTC).isoformat(),
            "cleaner_version": CLEANER_VERSION,
            "chars": len(text),
        }
        (self.meta_dir / f"{doc_id}.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return meta
