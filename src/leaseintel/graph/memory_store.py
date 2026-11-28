"""In-memory GraphStore: used by tests and as a zero-infrastructure fallback."""

from __future__ import annotations

from collections.abc import Sequence

from leaseintel.domain.models import DocumentProfile, Fact, FactType, Lease
from leaseintel.graph.store import GraphSnapshot


class MemoryGraphStore:
    def __init__(self) -> None:
        self._snap = GraphSnapshot()

    async def replace_all(self, snapshot: GraphSnapshot) -> None:
        self._snap = snapshot

    async def list_leases(self) -> list[Lease]:
        return list(self._snap.leases)

    async def get_lease(self, lease_id: str) -> Lease | None:
        return next((x for x in self._snap.leases if x.id == lease_id), None)

    async def documents(self, lease_id: str) -> list[DocumentProfile]:
        lease = await self.get_lease(lease_id)
        if lease is None:
            return []
        by_id = {p.doc_id: p for p in self._snap.profiles}
        return [by_id[d] for d in lease.doc_ids if d in by_id]

    async def facts(self, lease_id: str, types: Sequence[FactType] | None = None) -> list[Fact]:
        wanted = set(types) if types else None
        return [
            f
            for f in self._snap.facts
            if f.lease_id == lease_id and (wanted is None or f.type in wanted)
        ]

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None
