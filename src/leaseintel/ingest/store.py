"""On-disk document store: raw bytes, cleaned text and provenance metadata.

data/raw/<doc_id>.<ext>   original bytes (never modified)
data/text/<doc_id>.txt    cleaned text; citations are offsets into this file
data/meta/<doc_id>.json   url, sha256, fetched_at, cleaner_version
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leaseintel.ingest.cleaner import CLEANER_VERSION


class DocumentStore:
    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir)
        self.raw_dir = self.root / "raw"
        self.text_dir = self.root / "text"
        self.meta_dir = self.root / "meta"
        for d in (self.raw_dir, self.text_dir, self.meta_dir):
            d.mkdir(parents=True, exist_ok=True)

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
