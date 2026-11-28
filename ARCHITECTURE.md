# Architecture

Diagrams, the resolver rules with worked examples and the known weaknesses are in
[docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md). The reasons behind the rules are in
[DECISIONS.md](DECISIONS.md).

## Principles

1. **LLMs read; code decides.** The model proposes facts, helps with odd questions and may rephrase an
   answer. Dates, precedence, removals, conflicts and citation checks are plain, tested code.
2. **Every fact is traceable.** A fact exists only if its quote is located in the stored text.
   Citations are character offsets into `data/text/<doc_id>.txt`, and each quote is located again
   before an answer leaves. This proves the quote exists, not that every value is right. The optional
   LLM rephrasing is checked only for keeping the draft's numbers and dates.
3. **Ports and adapters.** Business logic depends on small interfaces (`LLM`, `GraphStore`,
   `PassageSearch`). Any OpenAI-compatible endpoint, Neo4j and the filesystem are adapters.
4. **Incremental.** Per-document caches; linking and graph loading are re-run for everything.
5. **Fail loudly, degrade safely.** Partial extraction is never cached as complete; a failed LLM
   rephrasing falls back to a deterministic sentence.

## Modules

```
src/leaseintel/
  config.py            settings from env (.env)
  domain/models.py     pure data: DocumentProfile, Fact (with action), Lease, Answer ...
  util/                text (quote location, windows), concurrency (run_bounded, RateLimiter)
  llm/client.py        OpenAI-compatible client: deadline, retries, rate limit, call cap
  ingest/              fetcher (EDGAR-polite), cleaner (html/txt -> text), store, service
  understand/          profiler (what is this doc?), linker (group + order into leases)
  extract/extractor.py facts via LLM, then code verification
  asof/resolver.py     deterministic as-of resolution (no LLM, no I/O)
  graph/               GraphStore port, Neo4j adapter, in-memory adapter
  retrieval/bm25.py    BM25 passage search (from scratch)
  agent/               LangGraph agent (graph.py), question parsing, answer composition
  pipeline.py          process, reextract, sync_graph
  api/app.py           FastAPI;  eval/batch.py  batch;  cli.py  entry point
  bootstrap.py         composition root (the only place that picks concrete classes)
scripts/               audit reproductions, behaviour tests, graph export
frontend/              React + Vite UI (ask, citations viewer, lease timeline)
```

## Pipeline (offline)

```
manifest/URL --> EdgarFetcher (UA from env, <=5 rps, retries, deadline)
             --> cleaner  (HTML tables -> one line per row; plain text normalised)
             --> data/raw, data/text, data/meta        (url, sha256, time, cleaner version)
             --> Profiler (LLM): type, parties, signed/effective dates, original-lease date, successors
             --> heuristics: a loan is never a lease; an 8-K/10-K cover body is other_lease_doc
             --> FactExtractor (LLM, windowed): proposes facts, exact quotes and an action
             --> build_fact: code verification, else the proposal is rejected
             --> data/profiles, data/facts             (cache; incomplete extraction is not cached)
sync_graph   --> mark duplicate documents (same filer, same body)
             --> linker  (lease = filer CIK + original-lease date; ordered original, ordinal, date;
                          duplicates and cover pages get no AMENDS edge)
             --> load facts, except from excluded or duplicate documents and rents of 0;
                 facts of other_lease_doc documents are marked authoritative = false
             --> GraphStore.replace_all(snapshot)      (idempotent)
```

`leaseintel add URL` or `POST /documents` runs the same steps; only new documents cost LLM calls.
`leaseintel reextract --doc D --types a,b` redoes some fact types of one document. A type is replaced
only if verified facts of it come back, and nothing is written if a window fails. It does not touch
the graph. `process --force` redoes all LLM work and would discard reviewed corrections.

## What code verifies before a fact is stored

- Known fact type and action; the value parses (numbers strictly, dates as ISO).
- The quote is located in the document: same characters in order; whitespace, table pipes and case
  are ignored; cp1252 punctuation decoded as control characters is read as itself. Offsets index the
  unchanged stored text.
- A number must not be garbled in the located text (`24,16-1`, `$53.445.40`). A value absent from the
  quote is allowed (annual rent / 12, numbers in words).
- An expiration date must be written in its quote. A commencement date comes only from an original lease.
- A rent or an allowance of 0 is rejected.
- A right that declares a removal is rejected. `delete` and `replace_all` are allowed only for
  renewal options, termination rights, expansion options and allowances, and only if the quote has
  removal wording.
- Renewal values and deletions are the quote itself. Other text values are the model's summary and are
  not proven by the quote.

## Graph schema (Neo4j)

```
(:Lease {id, filer_cik, original_lease_date, tenant_names, landlord_names, premises_text, doc_ids})
(:Document {id, doc_type, title, signed_date, effective_date, url, relevant, profile_json})
(:Party {key, name})
(:Fact {id, type, action, value_json, unit, effective_from, effective_to, effective_inferred,
        signed_date, authoritative, quote, char_start, char_end, location, note, doc_id, lease_id})

(Document)-[:PART_OF {position}]->(Lease)
(Document)-[:AMENDS]->(Document)            later document -> previous one in the chain
(Document)-[:TENANT_NAMED|LANDLORD_NAMED]->(Party)
(Party)-[:SUCCEEDED_BY {doc_id}]->(Party)   name changes / assignments recited in documents
(Document)-[:STATES]->(Fact)-[:ABOUT]->(Lease)
```

`action` is `add`, `delete` or `replace_all`. `duplicate_of` and manual-correction notes are inside
`profile_json`. Constraints: unique `Lease.id`, `Document.id`, `Fact.id`, `Party.key`; index on
`Fact(type, lease_id)`. Dates are ISO strings.

A date filter in Cypher is **not** the as-of answer: it ignores supersession, removals and the
expiration rules. The resolver loads one lease's facts and decides in Python. Ready-made inspection
queries are in the audit report, and `scripts/export_graph_mermaid.py` draws the live graph
([docs/graph.mmd](docs/graph.mmd)).

## How an as-of question is answered

LangGraph: `interpret -> locate_lease -> resolve_facts -> retrieve_text -> compose -> verify`, or
`locate_lease -> finalize` when no lease matches. One deadline covers the whole question.

1. **interpret**: keyword rules map the question to fact types; an LLM is used only if none match.
   No date means today's date, stated in `notes`. Relative dates in the question ("before the
   amendment") are not understood.
2. **locate_lease**: score leases by word overlap with premises (weight 2) and party names (weight 1).
   A score of 0 is `not_found`. Ties go to the LLM, otherwise the first id; the note names the tie.
3. **resolve_facts**: run `asof.resolve` for each type:
   - only authoritative facts, where any lease or amendment states that type (rent: always, never 0);
   - a fact is known once its document is signed, and in force from `effective_from` to
     `effective_to`; a **new expiration counts from its signing date**;
   - **expiration and commencement dates never end by themselves**; after the latest expiration it is
     still the answer, with a note that the term has passed;
   - single-valued types: the latest start wins, then the later signing date. Equal rank with different
     values is `conflicting`, except within one document, where the clearest mention wins with a note;
   - options, rights and allowances: every fact in force is returned. A `delete` or `replace_all`
     ends all facts of its type from **earlier** documents from its effective date; a delete is never
     itself an answer, and cover pages remove nothing.
4. **retrieve_text**: only if every requested type is `not_found`, BM25 adds the closest passages to
   `notes`, labelled as not an answer.
5. **compose**: deterministic sentence and `values`; for `answered`, an optional LLM rewrite, accepted
   if every number and date of the draft survives (it does not reject added claims).
6. **verify**: each source quote is located again in the stored text; failures are dropped and reported.

## Failure modes and how they are handled

| Risk | Handling | Remaining gap |
|---|---|---|
| LLM invents a quote | quote not located: fact rejected | a real quote can still be misread |
| LLM garbles a number or date | number and date-in-quote checks | fragments and cut-off quotes can pass |
| LLM call hangs or is rate-limited | deadline per call, bounded retries, semaphore and per-minute limiter | date-format `Retry-After` is not retried |
| One extraction window fails | document not cached; retried by the next `process` | a malformed field can abort the whole run |
| Wrong lease picked | ties are named in `notes` | two-company questions answer about one |
| Amendment effective later than signed | separate `effective_from` and `signed_date` | |
| Removed or replaced terms | `delete` / `replace_all` facts | ends the whole type; wording-based checks |
| Duplicate filing, cover page | not loaded / non-authoritative | |
| Non-lease in the corpus | excluded from the graph; heuristic override | |
| Missing original lease | chain keyed by the original-lease date amendments cite | its terms are simply unknown |
| OCR damage | quotes must match; nothing is silently corrected | facts can be lost |
| Network calls | LLM and SEC calls have deadlines | Neo4j calls outside `/ask` have none of their own |

The ranked list with file and line references is in section 11 of the audit report.
