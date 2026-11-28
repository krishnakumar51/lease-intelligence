"""Graph storage port. Business logic depends on this Protocol, never on Neo4j directly."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from leaseintel.domain.models import DocumentProfile, Fact, FactType, Lease


@dataclass
class GraphSnapshot:
    """Everything the graph should contain. Loading is idempotent: replace, don't append."""

    leases: list[Lease] = field(default_factory=list)
    profiles: list[DocumentProfile] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    amends_edges: list[tuple[str, str]] = field(default_factory=list)


class GraphStore(Protocol):
    async def replace_all(self, snapshot: GraphSnapshot) -> None: ...
    async def list_leases(self) -> list[Lease]: ...
    async def get_lease(self, lease_id: str) -> Lease | None: ...
    async def documents(self, lease_id: str) -> list[DocumentProfile]: ...
    async def facts(self, lease_id: str, types: Sequence[FactType] | None = None) -> list[Fact]: ...
    async def ping(self) -> bool: ...
    async def close(self) -> None: ...
