"""Neo4j (AuraDB Free) implementation of GraphStore.

Graph schema (also in ARCHITECTURE.md):

  (:Lease {id, filer_cik, original_lease_date, tenant_names, landlord_names, premises_text})
  (:Document {id, doc_type, title, signed_date, effective_date, url, relevant, profile_json})
  (:Party {key, name})
  (:Fact {id, type, value_json, unit, effective_from, effective_to, effective_inferred,
          signed_date, quote, char_start, char_end, location, note, doc_id, lease_id})

  (Document)-[:PART_OF {position}]->(Lease)
  (Document)-[:AMENDS]->(Document)             later document -> the one before it in the chain
  (Document)-[:TENANT_NAMED]->(Party)   (Document)-[:LANDLORD_NAMED]->(Party)
  (Party)-[:SUCCEEDED_BY {doc_id}]->(Party)    name changes / assignments recited in documents
  (Document)-[:STATES]->(Fact)-[:ABOUT]->(Lease)

Dates are stored as ISO-8601 strings: they sort correctly and keep the models portable.
`profile_json` / `value_json` hold exact copies for lossless round-trips; the other properties
exist so the graph is queryable in Cypher.
NOTE: this module needs a live Neo4j to run; use `leaseintel check-graph` to verify connectivity.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, LiteralString

from neo4j import AsyncGraphDatabase, AsyncSession
from neo4j.exceptions import AuthError

from leaseintel.domain.models import DocumentProfile, Fact, FactType, Lease
from leaseintel.graph.store import GraphSnapshot

CONSTRAINTS: list[LiteralString] = [
    "CREATE CONSTRAINT lease_id IF NOT EXISTS FOR (n:Lease) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT doc_id IF NOT EXISTS FOR (n:Document) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT fact_id IF NOT EXISTS FOR (n:Fact) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT party_key IF NOT EXISTS FOR (n:Party) REQUIRE n.key IS UNIQUE",
    "CREATE INDEX fact_type IF NOT EXISTS FOR (n:Fact) ON (n.type, n.lease_id)",
]

AUTH_ERROR_MESSAGE = (
    "Neo4j login failed: check NEO4J_USER (Aura uses the instance ID) and NEO4J_PASSWORD"
)


def party_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _iso(d: Any) -> str | None:
    return d.isoformat() if d else None


class Neo4jGraphStore:
    def __init__(self, *, uri: str, user: str, password: str, database: str | None = None) -> None:
        self._driver = AsyncGraphDatabase.driver(uri, auth=(user, password))
        self._db = database

    async def close(self) -> None:
        await self._driver.close()

    async def ping(self) -> bool:
        try:
            await self._driver.verify_connectivity()
            return True
        except AuthError:
            raise RuntimeError(AUTH_ERROR_MESSAGE) from None
        except Exception:  # noqa: BLE001 - unreachable is a result, bad credentials are not
            return False

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._driver.session(database=self._db) as session:
                yield session
        except AuthError:
            raise RuntimeError(AUTH_ERROR_MESSAGE) from None

    async def _read(self, query: str, **params: Any) -> list[dict[str, Any]]:
        async def work(tx):  # noqa: ANN001, ANN202
            result = await tx.run(query, **params)
            return [rec.data() async for rec in result]

        async with self._session() as session:
            return await session.execute_read(work)

    # --- writes ------------------------------------------------------------
    async def replace_all(self, snapshot: GraphSnapshot) -> None:
        leases = [
            {
                "id": x.id,
                "filer_cik": x.filer_cik,
                "original_lease_date": _iso(x.original_lease_date),
                "tenant_names": x.tenant_names,
                "landlord_names": x.landlord_names,
                "premises_text": x.premises_text,
                "doc_ids": x.doc_ids,
            }
            for x in snapshot.leases
        ]
        docs = [
            {
                "id": p.doc_id,
                "doc_type": p.doc_type.value,
                "title": p.title,
                "signed_date": _iso(p.signed_date),
                "effective_date": _iso(p.effective_date),
                "url": p.url,
                "relevant": p.relevant,
                "profile_json": p.model_dump_json(),
                "tenant": p.tenant,
                "landlord": p.landlord,
                "succession": [s.model_dump() for s in p.succession],
            }
            for p in snapshot.profiles
        ]
        facts = [
            {
                "id": f.id,
                "type": f.type.value,
                "value_json": json.dumps(f.value),
                "unit": f.unit,
                "effective_from": _iso(f.effective_from),
                "effective_to": _iso(f.effective_to),
                "effective_inferred": f.effective_inferred,
                "signed_date": _iso(f.signed_date),
                "authoritative": f.authoritative,
                "action": f.action.value,
                "quote": f.span.quote,
                "char_start": f.span.char_start,
                "char_end": f.span.char_end,
                "location": f.span.location,
                "note": f.note,
                "doc_id": f.doc_id,
                "lease_id": f.lease_id,
            }
            for f in snapshot.facts
        ]
        edges = [{"later": a, "earlier": b} for a, b in snapshot.amends_edges]
        positions = [
            {"doc": d, "lease": x.id, "pos": i}
            for x in snapshot.leases
            for i, d in enumerate(x.doc_ids)
        ]

        async def work(tx):  # noqa: ANN001, ANN202
            # Stale data from earlier loads is removed so the graph always equals the snapshot.
            await tx.run(
                "MATCH (n) WHERE n:Lease OR n:Document OR n:Fact OR n:Party DETACH DELETE n"
            )
            await tx.run(
                "UNWIND $rows AS r MERGE (l:Lease {id: r.id}) "
                "SET l.filer_cik = r.filer_cik, l.original_lease_date = r.original_lease_date, "
                "l.tenant_names = r.tenant_names, l.landlord_names = r.landlord_names, "
                "l.premises_text = r.premises_text, l.doc_ids = r.doc_ids",
                rows=leases,
            )
            await tx.run(
                "UNWIND $rows AS r MERGE (d:Document {id: r.id}) "
                "SET d.doc_type = r.doc_type, d.title = r.title, d.signed_date = r.signed_date, "
                "d.effective_date = r.effective_date, d.url = r.url, d.relevant = r.relevant, "
                "d.profile_json = r.profile_json",
                rows=docs,
            )
            await tx.run(
                "UNWIND $rows AS r MATCH (d:Document {id: r.doc}), (l:Lease {id: r.lease}) "
                "MERGE (d)-[p:PART_OF]->(l) SET p.position = r.pos",
                rows=positions,
            )
            await tx.run(
                "UNWIND $rows AS r MATCH (a:Document {id: r.later}), (b:Document {id: r.earlier}) "
                "MERGE (a)-[:AMENDS]->(b)",
                rows=edges,
            )
            party_rows = []
            for d in docs:
                for role, name in (
                    ("TENANT_NAMED", d["tenant"]),
                    ("LANDLORD_NAMED", d["landlord"]),
                ):
                    if name:
                        party_rows.append(
                            {"doc": d["id"], "role": role, "key": party_key(name), "name": name}
                        )
            for role in ("TENANT_NAMED", "LANDLORD_NAMED"):
                await tx.run(
                    f"UNWIND $rows AS r MATCH (d:Document {{id: r.doc}}) "
                    f"MERGE (p:Party {{key: r.key}}) SET p.name = r.name MERGE (d)-[:{role}]->(p)",
                    rows=[r for r in party_rows if r["role"] == role],
                )
            succ_rows = [
                {
                    "old": party_key(s["old"]),
                    "oldn": s["old"],
                    "new": party_key(s["new"]),
                    "newn": s["new"],
                    "doc": d["id"],
                }
                for d in docs
                for s in d["succession"]
            ]
            await tx.run(
                "UNWIND $rows AS r MERGE (a:Party {key: r.old}) SET a.name = coalesce(a.name, r.oldn) "
                "MERGE (b:Party {key: r.new}) SET b.name = coalesce(b.name, r.newn) "
                "MERGE (a)-[s:SUCCEEDED_BY]->(b) SET s.doc_id = r.doc",
                rows=succ_rows,
            )
            await tx.run(
                "UNWIND $rows AS r MERGE (f:Fact {id: r.id}) SET f += r "
                "WITH f, r MATCH (d:Document {id: r.doc_id}), (l:Lease {id: r.lease_id}) "
                "MERGE (d)-[:STATES]->(f) MERGE (f)-[:ABOUT]->(l)",
                rows=facts,
            )

        async with self._session() as session:
            for stmt in CONSTRAINTS:
                await session.run(stmt)
            await session.execute_write(work)

    # --- reads -------------------------------------------------------------
    @staticmethod
    def _lease(row: dict[str, Any]) -> Lease:
        from leaseintel.domain.models import coerce_date

        return Lease(
            id=row["id"],
            filer_cik=row.get("filer_cik"),
            original_lease_date=coerce_date(row.get("original_lease_date")),
            tenant_names=row.get("tenant_names") or [],
            landlord_names=row.get("landlord_names") or [],
            premises_text=row.get("premises_text") or "",
            doc_ids=row.get("doc_ids") or [],
        )

    async def list_leases(self) -> list[Lease]:
        rows = await self._read("MATCH (l:Lease) RETURN properties(l) AS p ORDER BY l.id")
        return [self._lease(r["p"]) for r in rows]

    async def get_lease(self, lease_id: str) -> Lease | None:
        rows = await self._read("MATCH (l:Lease {id: $id}) RETURN properties(l) AS p", id=lease_id)
        return self._lease(rows[0]["p"]) if rows else None

    async def documents(self, lease_id: str) -> list[DocumentProfile]:
        rows = await self._read(
            "MATCH (d:Document)-[p:PART_OF]->(:Lease {id: $id}) "
            "RETURN d.profile_json AS j ORDER BY p.position",
            id=lease_id,
        )
        return [DocumentProfile.model_validate_json(r["j"]) for r in rows]

    async def facts(self, lease_id: str, types: Sequence[FactType] | None = None) -> list[Fact]:
        rows = await self._read(
            "MATCH (f:Fact {lease_id: $id}) WHERE $types IS NULL OR f.type IN $types "
            "RETURN properties(f) AS p",
            id=lease_id,
            types=[t.value for t in types] if types else None,
        )
        out = []
        for r in rows:
            p = r["p"]
            out.append(
                Fact.model_validate(
                    {
                        "id": p["id"],
                        "doc_id": p["doc_id"],
                        "lease_id": p["lease_id"],
                        "type": p["type"],
                        "value": json.loads(p["value_json"]),
                        "unit": p.get("unit"),
                        "effective_from": p.get("effective_from"),
                        "effective_to": p.get("effective_to"),
                        "effective_inferred": p.get("effective_inferred", False),
                        "signed_date": p.get("signed_date"),
                        "authoritative": p.get("authoritative", True),
                        "action": p.get("action", "add"),
                        "note": p.get("note"),
                        "span": {
                            "doc_id": p["doc_id"],
                            "quote": p["quote"],
                            "char_start": p["char_start"],
                            "char_end": p["char_end"],
                            "location": p.get("location"),
                        },
                    }
                )
            )
        return out
