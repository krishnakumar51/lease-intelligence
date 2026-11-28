# Architecture

## Principles

1. **LLMs read; code decides.** The model proposes facts and phrasing. Dates, precedence, conflicts and
   citation checks are plain, tested code.
2. **Every claim is traceable.** A fact exists only if its quote is found verbatim in the stored text.
   Citations are character offsets into `data/text/<doc_id>.txt`, re-verified before an answer leaves.
3. **Ports and adapters.** Business logic depends on small interfaces (`LLM`, `GraphStore`,
   `PassageSearch`); Neo4j, Groq/Gemini/Ollama and the filesystem are swappable adapters.
4. **Incremental.** Per-document caches; linking and graph loading are cheap and re-run for everything.
5. **Fail loudly, degrade safely.** Partial extraction is never cached as complete; LLM polish
   failing falls back to a deterministic sentence.

## Modules

```
src/leaseintel/
  config.py            settings from env (.env)
  domain/models.py     pure data: DocumentProfile, Fact, Lease, Answer ...
  util/                text (quote location, windows), concurrency (run_bounded, RateLimiter)
  llm/client.py        OpenAI-compatible client: deadline, retries, rate limit, call cap
  ingest/              fetcher (EDGAR-polite), cleaner (html/txt -> text), store, service
  understand/          profiler (what is this doc?), linker (group + order into leases)
  extract/extractor.py facts via LLM, then code-verified quotes
  asof/resolver.py     deterministic as-of resolution (no LLM, no I/O)
  graph/               GraphStore port, Neo4j adapter, in-memory adapter
  retrieval/bm25.py    BM25 passage search (from scratch)
  agent/               LangGraph agent: interpret, compose
  pipeline.py          process = profile -> extract -> link -> load graph (cached)
  api/app.py           FastAPI;  eval/batch.py  batch CLI;  cli.py  entry point
  bootstrap.py         composition root (the only place that picks concrete classes)
frontend/              React + Vite UI (ask, citations viewer, lease timeline)
```

## Pipeline (offline)

```
manifest/URL --> EdgarFetcher (UA from env, <=5 rps, retries, deadline)
             --> cleaner  (HTML tables -> one line per row; plain text normalised)
             --> data/raw, data/text, data/meta        (provenance: url, sha256, time, cleaner version)
             --> Profiler (LLM): type, parties, signed/effective dates, original-lease date, successors
             --> heuristic override (a loan agreement is never a lease)
             --> linker  (lease = filer CIK + original-lease date; ordered original, then ordinal, then date)
             --> FactExtractor (LLM, windowed): proposes facts + exact quotes
             --> build_fact: type known? value parses? quote found verbatim?  else dropped
             --> data/profiles, data/facts             (cache; incomplete extraction is not cached)
             --> GraphStore.replace_all(snapshot)      (idempotent)
```

Adding a document (`leaseintel add URL` or `POST /documents`) runs the same steps; only the new
document costs LLM calls, and relinking places it into the right chain automatically.

## Graph schema (Neo4j)

```
(:Lease {id, filer_cik, original_lease_date, tenant_names, landlord_names, premises_text, doc_ids})
(:Document {id, doc_type, title, signed_date, effective_date, url, relevant, profile_json})
(:Party {key, name})
(:Fact {id, type, value_json, unit, effective_from, effective_to, effective_inferred,
        signed_date, quote, char_start, char_end, location, note, doc_id, lease_id})

(Document)-[:PART_OF {position}]->(Lease)
(Document)-[:AMENDS]->(Document)            later document -> previous one in the chain
(Document)-[:TENANT_NAMED|LANDLORD_NAMED]->(Party)
(Party)-[:SUCCEEDED_BY {doc_id}]->(Party)   name changes / assignments recited in documents
(Document)-[:STATES]->(Fact)-[:ABOUT]->(Lease)
```

Constraints: unique `Lease.id`, `Document.id`, `Fact.id`, `Party.key`; index on `Fact(type, lease_id)`.
Dates are ISO strings. A fact has a **validity window** (`effective_from`/`effective_to`) separate
from its document's **signing date**; that separation is what makes as-of answers correct.

Example Cypher: every rent fact for a lease in force on a date:

```cypher
MATCH (f:Fact {lease_id: $lease, type: 'monthly_base_rent'})
WHERE f.signed_date <= $d AND (f.effective_from IS NULL OR f.effective_from <= $d)
  AND (f.effective_to IS NULL OR f.effective_to >= $d)
RETURN f.value_json, f.quote, f.doc_id
```

## How an as-of question is answered

1. **interpret**: keyword rules map the question to fact types (`monthly_base_rent`, `expiration_date`...);
   the LLM is only a fallback. No date given means today's date, stated in `notes`.
2. **locate_lease**: score each lease by overlap between question words and its tenant / landlord /
   premises text (premises words count double, which separates two leases of one tenant). Ties go to the
   LLM; no match returns `not_found`.
3. **resolve_facts**: load that lease's facts from the graph and run `asof.resolve` per fact type:
   a fact is *known* if its document was signed on or before the date, *in force* if
   `effective_from <= date <= effective_to`; the latest `effective_from` wins, ties go to the later-signed
   document; equal-standing disagreement gives `conflicting`; nothing in force gives `not_found`.
4. **retrieve_text**: only when nothing was found, BM25 surfaces the closest passages in `notes`
   (clearly labelled as not an answer), so a user sees e.g. "Security Deposit: See attached Addendum".
5. **compose**: deterministic sentence + `values`; optional LLM rewrite, accepted only if every number and
   date of the draft survives. Sources come from the chosen facts' spans.
6. **verify**: each quote is re-located in the stored text; failures are dropped and reported.

## Failure modes and how they are handled

| Risk | Handling |
|---|---|
| LLM invents a quote | `locate_quote` rejects it; fact dropped (`ExtractionReport.dropped`) |
| LLM call hangs / rate-limited | hard deadline per call, bounded retries with backoff, semaphore + RPM limiter |
| One extraction window fails | document not cached as complete; retried on next `process` |
| Wrong lease picked | score tie surfaces in `notes`; LLM tiebreak only on ties |
| Amendment effective later than signed | separate `effective_from` / `signed_date`; tested |
| Non-lease in corpus (e.g. a loan agreement) | `not_a_lease` -> excluded from graph; heuristic override |
| Missing original lease | chain keyed by original-lease *date* named in amendments |
| OCR errors | quotes must match verbatim; extraction numbers come from text, never corrected silently |
