# Architecture

Why things are this way: [DECISIONS.md](DECISIONS.md). How to run it: [README.md](README.md).

**Principle: the model reads, code decides.** A language model profiles documents and proposes facts.
Dates, precedence, removals, conflicts and citation checks are plain code. A fact is stored only if its
quote is found in the filing's text. That proves the words exist, not that they were read correctly.

## Modules

```
src/leaseintel/
  domain/models.py     pure data: DocumentProfile, Fact, Lease, Answer
  asof/resolver.py     as-of resolution (no LLM, no I/O)
  agent/               LangGraph agent (graph.py), question parsing, answer wording
  ingest/              EDGAR fetcher, cleaner, document store, ingest service
  understand/          profiler (what is this document?), linker (group and order into leases)
  extract/             facts from the LLM, then verification in code
  graph/               GraphStore port, Neo4j adapter, in-memory adapter
  retrieval/bm25.py    BM25 passage search, written here
  llm/client.py        OpenAI-compatible client: deadlines, retries, rate, call cap, budget
  util/                quote location, the one reader of written dates, bounded concurrency
  pipeline.py          process, reextract, sync_graph
  ingest_job.py        the job behind POST /documents
  change_report.py     what one added document changed
  current.py, timeline.py   the lease overview and per-lease timeline
  api/app.py, eval/batch.py, cli.py     entry points
  bootstrap.py         composition root
frontend/              React + Vite UI (Ask, Leases, Ingest, Batch, About; hash routing)
```

## Ports and adapters

| Port | Implementations | Used by |
|---|---|---|
| `LLM` (`complete_json`) | `OpenAICompatClient`; fakes in tests | profiler, extractor, agent |
| `GraphStore` | `Neo4jGraphStore`, `MemoryGraphStore` | pipeline, agent, API |
| `PassageSearch` | `TextRetriever` (BM25) | agent |

Only [bootstrap.py](src/leaseintel/bootstrap.py) picks implementations. `GRAPH_BACKEND` is `neo4j` or
`memory`; **the default is `memory`**.

## Pipeline (offline)

```
ingest      manifest or URL -> EdgarFetcher (https *.sec.gov, redirects rechecked, <=5 req/s)
clean       HTML (lxml) or text -> cleaned text; table rows become lines
            -> data/raw, data/text, data/meta
profile     LLM: type, parties, signed/effective dates, original-lease date, amendment number
            code: a loan agreement is not a lease; an 8-K/10-K cover body is other_lease_doc
extract     LLM, 14,000-character windows: proposed facts with exact quotes
            code (build_fact): accept or reject
cache       data/profiles/<id>.json, data/facts/<id>.json  (an incomplete extraction is not cached)
link        lease = filer CIK + original-lease date; ordered original, amendment number, date
sync_graph  duplicates marked; facts of excluded and duplicate documents and rents of 0 not loaded;
            cover-page facts marked non-authoritative -> GraphStore.replace_all(snapshot)
```

- `process` handles only documents without cached results, **all** of them: adding one filing also
  retries any that failed before. `data/` holds 21 filings, 178 cached facts; 171 are loaded.
- A full `process` of this corpus needs at least 69 model requests; one lease document needs 2 to 19.
- `reextract` replaces the cached facts of chosen types in one document, only with verified ones.
  `process --force` redoes everything and overwrites reviewed corrections; it backs up `data/` first.
- A document id is claimed with a `.lock` file before download. One `process()` runs at a time per
  process; two separate processes are not coordinated.

### What code checks before storing a fact

- Known type and action; numbers parsed strictly, dates as ISO.
- The quote is in the stored text: every character in order, ignoring case, whitespace and table pipes;
  mis-decoded cp1252 characters are read as intended. Offsets index the unchanged text.
- A garbled number in the located text is rejected (`24,16-1`, `$53.445.40`). A value absent from its
  quote is allowed (annual rent / 12, numbers in words).
- An expiration date must be written in its quote. A commencement date comes only from an original lease.
- A rent or allowance of 0 is rejected.
- `delete` / `replace_all` only for options, termination rights and allowances, and only with removal
  wording in the quote. A "right" whose text declares a removal is rejected.
- Renewal values and deletions are the quote itself. Other option and right values are model summaries.
- A malformed proposal is rejected alone; a non-text note is dropped and the fact kept.

## Graph schema (Neo4j)

```
(:Lease {id, filer_cik, original_lease_date, tenant_names, landlord_names, premises_text, doc_ids})
(:Document {id, doc_type, title, signed_date, effective_date, url, relevant, profile_json})
(:Party {key, name})
(:Fact {id, type, action, value_json, unit, effective_from, effective_to, effective_inferred,
        signed_date, authoritative, quote, char_start, char_end, location, note, doc_id, lease_id})
```

```mermaid
graph LR
  D["Document (18)"] -->|"PART_OF {position} (18)"| L["Lease (3)"]
  D -->|"AMENDS (13)"| D
  D -->|"TENANT_NAMED (18)"| P["Party (24)"]
  D -->|"LANDLORD_NAMED (18)"| P
  P -->|"SUCCEEDED_BY {doc_id} (11)"| P
  D -->|"STATES (171)"| F["Fact (171)"]
  F -->|"ABOUT (171)"| L
```

216 nodes and 420 relationships, computed offline from the committed `data/`. An earlier live check of
Aura recorded the same counts. Unique constraints on `Lease.id`, `Document.id`, `Fact.id`,
`Party.key`; index on `Fact(type, lease_id)`. Dates are ISO strings.

Loading deletes all `Lease`, `Document`, `Fact` and `Party` nodes and recreates them with `MERGE` in
one write transaction. A date filter in Cypher is **not** an as-of answer: it ignores supersession and
removals. The resolver reads one lease's facts and decides in Python.

## How a question is answered

```mermaid
flowchart LR
  interpret --> locate_lease --> resolve_date --> resolve_facts --> retrieve_text --> compose --> verify
  locate_lease --> finalize
  resolve_date --> finalize
```

1. **interpret**: word rules pick the fact types and any time named. *LLM only if no rule matches.*
2. **locate_lease**: two tenant companies named: refused. Otherwise leases are scored by word overlap
   (premises count double). *LLM only to break a tie*; without one, the first id, named in notes.
3. **resolve_date**: see Dates below. `finalize` is taken for no lease, two companies, an ambiguous
   date, or an "original <year> lease" that is not in the filings and no date given.
4. **resolve_facts**: the resolver, per fact type. No LLM.
5. **retrieve_text**: only if every asked term is `not_found` without a removal.
6. **compose**: deterministic sentences. *LLM rephrasing only if `LLM_POLISH=true`* and the status is
   `answered`; it is sent the draft and quotes, not the question.
7. **verify**: each cited quote is located again in the stored text. If one fails (or the text cannot be
   read), the whole answer is withheld: `not_found`, `source_unavailable`. A source's `quote` is then
   set to the stored text at the offsets found, and its `location` is built (below). The rest of the
   finished answer is cleaned for display; `sources` are not.

So a typical question uses **no model call**. The model never chooses a value or a date.

## As-of resolver rules

1. A fact is known only if its document was signed on or before the date D.
2. It is in force if `effective_from <= D <= effective_to`. A **new expiration counts from its signing
   date**, even if the added term starts later.
3. Single-valued terms: the latest start wins, then the later signing date.
4. Equal rank with different values from **different** documents: `conflicting`. Within **one**
   document: for **expiration and commencement dates** also `conflicting`, reason
   `multiple_values_same_document`, listing every value and quote; for other terms the clearest
   mention (names the unit or label, then earliest) wins, with a note.
5. Options, rights and allowances: every fact in force is returned.
6. Expiration and commencement dates never end by themselves; the latest stays the answer, with a note
   once past.
7. Cover-page facts count only if no lease or amendment states that type, never for rent. A rent of 0
   is never a rent.
8. A `delete` or `replace_all` ends **every** fact of its type from earlier documents, from its
   effective date. Cover pages remove nothing. A removed term is reported as removed, citing the clause.

A missing rent is worded by position: between two known rent periods, "the lease may waive or abate
rent"; before the first or after the last, "outside the periods the documents cover".

## Dates in questions

[util/dates.py](src/leaseintel/util/dates.py) reads written dates for questions, `as_of_date` and CSV
cells; `frontend/src/dates.ts` is its copy for the date box, tested against `tests/date_cases.json`.

- Month names (full or short) in day-month-year, month-day-year, year-month-day or year-day-month
  order; ISO; `dd-mm-yyyy` and `dd.mm.yyyy` (day first).
- Slash dates: first part over 12 is the day, second over 12 means month/day. Both 12 or under:
  ambiguous. Two-digit years and `yyyy/mm/dd` are not accepted.
- "September 2009" is 2009-09-01 and "in 2009" is 2009-01-01, marked as inferred. In a question a bare
  year needs "in", "during", "for", "as of" or "as at" before it.
- "Before the Nth Amendment": the day before signing. "At the time of": the signing day. "After": the
  later of signing and the first date the asked facts of that amendment apply.
- A date after "before", "since", "until", "by", "between", "around" and the like, or describing an
  event ("expiring on"), is not used as the as-of date. "Before/after" wording that describes a clause
  is not a time. These are word rules and can err both ways.
- A time that cannot be used, or an impossible date, in a question: answered for today with
  `date_warning`. An ambiguous slash date: asks. In `as_of_date`, CSV cells and the date box, an
  ambiguous or impossible date is an error. A given `as_of_date` always wins.
- A year or date naming a document ("the 1996 Sunnyvale lease") is not a time. For "the original
  <year> lease" with no document from that year and no date: "No document from that period is in the
  provided filings."

## Answer behaviour

- Answers open "For <tenant> at <premises>:", from document profiles as of the date. That opening
  identifies the lease and is not a cited fact.
- `assumed_today` is set when today was used because no usable date was given; `date_warning` says why
  when the question had named a time; `inferred_date_from` marks a month or year.
- `reason`: `not_found`, `removed_term`, `needs_date`, `multiple_companies`, `source_unavailable`,
  `error`, or `multiple_values_same_document` (with `conflicting`).
- Shown text maps cp1252 control characters to punctuation and drops unmappable ones. Verification
  uses the stored text. `sources[].quote` is the exception: it is returned unchanged, and the UI cleans
  it on screen (`frontend/src/text.ts`, the twin of `display_clean`, both tested against
  `tests/display_cases.json`). The source viewer's text, `closest_text`, `facts_used`, `superseded`,
  the lease pages and change reports are cleaned by the server. Clicking a citation sends its offsets,
  and the server splits the stored text there before cleaning, so the highlight does not depend on the
  quote's characters.
- The LLM rephrasing check compares numbers, dates, amounts and capitalised words, **not meaning**: a
  negation would pass.

## Smaller rules

- "Tenant" is a requested term only for who-is-the-tenant wordings; term names match singular, plural
  and a few variants; two premises or one company's two leases are treated as a tie.
- The UI empties both input boxes on send; Retry resends that turn's own text and date. Each question
  is answered on its own, and reloading clears the conversation.
- Rent is stored per month in USD (annual figures divided by 12, with a note). A change of premises
  size is a new total-area fact. A removal takes its document's date. The 1996 QuickLogic lease has no
  commencement date, because only an original lease may state one.
- Renewal values are their quotes because the model's summaries had added conditions the quotes did not
  show; the cost is longer answers.
- An expired term is stated in the main sentence. Only a value that is its own quote is shown in
  quotation marks.
- `GET /leases/{id}/current` calls the same resolver for rent, area and expiration, and flags
  `term_ended` (other terms are not ended by the resolver). The timeline carries `duplicate_of` so a
  copy is not counted as an amendment. Lease titles and party spellings are merged for display only
  (`frontend/src/leases.ts`).
- Documents are windowed at 14,000 characters with 1,000 overlap.
- `check-config` masks secrets, the budget and both prices.
- A one-off `bs4.FeatureNotFound` on the development machine was Windows Smart App Control blocking an
  `lxml` file; the cleaner now reports the real cause but cannot prevent such a block.
- The batch line format (an `/ask` reply per line) was chosen before section 5 of the brief was
  compared; it is defined only in `eval/batch.py: to_jsonl`. C1 characters, U+2028 and U+2029 are
  written as `\uXXXX` so that no reader splits a line inside a quote. `POST /batch` takes the CSV as
  the request body (no upload library); requiring `text/csv` makes browsers preflight it.
- **Section 5 comparison** (offline, memory graph, no model; four samples through `eval`, one through
  `/ask`): the required fields and `status` words match; README lists the limits (blank `as_of_date`
  is `null`, error lines exit 0, `/ask` rejects `""`, an invalid question's row does not return its
  date). That last one has a proposed fix that was not applied.

## Citation location

Extraction caches a hint such as `4., char 1792`: the nearest preceding number at the start of a line.
It can be a page number, a year or a word, so `util/text.py: citation_location` builds the returned
value when answering (cached facts are unchanged). The result is `characters START-END`, led by
`section N, ` only if all of these hold:

- N is the cached number, and also the nearest **real heading** at or before the quote's start: a line
  starting with a dotted number (`4.`, `2.9.`, `4.2.1`; parts of at most two digits), followed by a
  title that starts with a capital or a quotation mark;
- nothing between them ends the section: "IN WITNESS WHEREOF", a line starting `EXHIBIT`, `ADDENDUM`,
  `SCHEDULE`, `ATTACHMENT`, `ARTICLE`, `SECTION` or `RIDER`, or a lettered number such as `4.A`.

Of the 171 loaded facts, 97 get a section. 58 had a bare cached number; 8 had a dotted one that is not
used. Seven of those 8 were wrong (signature blocks, or a quote starting under the next heading); one
(D02 1.5) is right but its damaged title fails the check. It is still a reading of layout: a numbered
list item, or numbering that restarts in an exhibit, looks like a section. `GET /leases/{id}/current`
still returns the cached hint (the UI does not show `location`).

## Retrieval

No vector store or embeddings. Facts come from the graph by lease and type. BM25 is used only to show
`closest_text` ("not an answer") when nothing is found: passages from original leases and amendments
signed by the date used, excluding duplicates and each amendment's first passage. It is word matching
and can be off topic.

## LLM guards

| Guard | Behaviour |
|---|---|
| Per attempt | 60 s wall-clock deadline (plus httpx timeouts, connect 10 s) |
| Retries | up to 3, on timeout, transport error, 408, 409, 425, 429, 500, 502, 503, 504 |
| Wait | `Retry-After` (seconds or date) or exponential backoff; never over 30 s |
| Rate | 4 at once, 20 requests per minute (defaults) |
| Caller deadlines | profile 240 s; extraction window 120 s; question fallbacks and polish 20 s; whole question 90 s; `POST /batch` 150 s for the file |
| Call cap | `LLM_MAX_TOTAL_CALLS`, per process, retries included |
| Dollar budget | `LLM_MAX_BUDGET_USD` with both prices; checked before every attempt on estimated input (characters / 4), reserved for calls in flight; failed attempts count; missing usage is estimated |

**The budget does not guarantee a bill.** Output cost is known only afterwards and the estimate can be
low, so calls in flight can pass it. No `max_tokens` is sent. It is the app's arithmetic from your
prices, kept in memory per process (a restart resets it). Reasoning-token billing and the provider's
real charges were never compared. A budget without both prices stops the client from starting.

## Loading and safety rules

- **A graph load is all or nothing.** If any lease document's text file is missing or unreadable
  (documents of the cache **and** those already in the graph), `sync_graph` raises before writing; the
  graph is untouched. CLI commands exit 1. With the memory backend the server does not start (exit
  code 3 from Uvicorn). With Neo4j, start-up loads nothing; answers citing a missing text are withheld.
  Only text files are checked, not facts files.
- Why not load the rest: with only D20's facts skipped, NVE's 2009 expiration read "answered"
  December 31, 2008 with a verified D05 quote; the right answer is December 31, 2015.
- `data/state.json` (not committed) records the last successful load; without it, `/status` shows the
  newest download time. It is one machine's state and says nothing about loads made elsewhere.

## API and access

`POST /ask`, `POST /batch`, `GET /health`, `GET /status`, `GET /leases`, `GET /leases/{id}/timeline`,
`GET /leases/{id}/current`, `GET /documents/{id}/text`, `POST /documents`, `GET /jobs/{id}`.

- `POST /documents` needs `X-Admin-Token`; with no `ADMIN_TOKEN` it answers 403.
- `/ask` (30/min) and `/batch` (2 files/min, 50 rows, 200 KB, `text/csv` only) are limited per
  connection address; `X-Forwarded-For` is ignored, so behind a proxy all visitors share a limit.
- CORS is same-origin unless `CORS_ORIGINS` lists others. Downloads accept only `https://*.sec.gov`.
- No user login. `/health` answers 200 even when `degraded`.

**Adding a filing** returns a job and then a change report: document, lease (new or existing) and place
in the chain, facts added and rejected, and per term the resolver's result with and without the
document on the date it takes effect (later periods are checked for conflicts only; a new spelling or
one more option counts as a change). It warns when the filing gives a single-valued term two values
from the same start date as the resolver dates them. A URL already added returns its id. Failures are
reported in plain words without provider reply text. Jobs live in memory.

**Batch** (the batch command is `leaseintel eval`; also `POST /batch`): one answer per row, in order; a bad row, including a bad
date, gets its own `error` and is never treated as "no date".

## Deployment

```
browser --> Railway: one Docker service (UI at /, API on the same origin, port 8000)
                 |-- Neo4j Aura Free  (GRAPH_BACKEND=neo4j; loaded with `leaseintel sync-graph`)
                 '-- data/ inside the image (quote verification and source text)
```

- Public URL and settings: see README. `ADMIN_TOKEN` is unset there, so public ingestion is disabled.
  Ingestion is demonstrated locally with `leaseintel add <url>` (not yet run against live services; the
  rehearsal used `POST /documents`).
- Docker deployment is verified on Railway (the Dockerfile builds and runs there), per the author.
  `docker compose up` and a clean-machine run were not run locally: Docker Desktop does not work on the
  author's machine. The compose file has a Neo4j service only under the `local-neo4j` profile.
- The [Dockerfile](Dockerfile) builds the UI with Node 22 (`npm install`), then installs the Python
  package on `python:3.12-slim`. It fixes port 8000 and does not read `PORT`. It runs as root. Python
  dependencies are not pinned in the build: `pyproject.toml` is the source of truth, and
  `requirements.txt` is a reference snapshot that nothing installs from.
  [.dockerignore](.dockerignore) keeps the host's `node_modules` and `.env` out of the build.
- The server does not load Neo4j at start-up. The image needs the same `data/` as the graph.
- Without `GRAPH_BACKEND` the app silently uses the memory graph; `/health` and `/status` report
  `graph_backend`. The start-up log does not name it.
- Files added at run time need a persistent volume at `/app/data`; without one a redeploy loses them
  while Aura keeps the graph, and later loads are refused. A volume mounted there starts empty and would
  hide the bundled data.
- **CI is fully disabled:** every line of [.github/workflows/ci.yml](.github/workflows/ci.yml) is commented
  out.

## Cached-data corrections

`process --force` would discard these, so do not run it casually. There is deliberately no
`data/overrides.json`: fact ids depend on quote position, date and value, so an override keyed by id
would silently stop matching after a re-extraction. The forced run's backup is the protection.

- D03 (8-K body) re-typed from amendment to `other_lease_doc` (the profiler's rule now does this).
- Removed facts: D13's renewal "option" (a removal stored as a right, later re-extracted as a
  `delete`); commencement dates from D11, D20 and D08 (extension starts, not the lease start).
- Renewal values were rewritten to their quotes. Selected fact types were re-extracted for some
  documents with `reextract`.
- **D21 rent is deliberately not re-extracted:** its 2018 row prints `$53.445.40`; re-extraction would
  drop it and the 2018 answer would fall back to the pre-reduction rent.

## Known gaps in detail

The short list is in DECISIONS.md.

- **Extraction.** Missing: D05 area and D16 area (not returned / misquoted), D08 renewal option, D06's
  renewal option that D13 removes. The 1996 QuickLogic lease is not in the corpus. The first run's
  rejected proposals were not kept. Number checks pass some fragments; cached D02 area 24,161, D18 rent
  8,790 and D21 rent 53,445.40 predate them. Removal and "deleted right" checks are wording-based;
  `replace_all` has not been seen from a live model. Quote matching ignores word boundaries.
- **Answers.** D02's waived months show full rent; D11's rent-free months say no amount is stated, and
  the last one says "outside the periods covered". D06's reduced sublease rate is not shown. Past
  allowances all appear current; D11's new option appears twice; D01's option may be stale. After a
  lease ends only the expiration says so. A question naming rent and security deposit is answered for
  the deposit only; "landlord" can add a term; some two-premises or misspelt-company questions are not
  recognised. Dates outside the documents still read "do not state" for terms other than rent. Option
  use (for example a termination right) is not tracked.
- **Operations.** `question_id` and the job list are unbounded; some error text reaches clients;
  `check-config` prints the SEC contact; `neo4j+ssc` does not verify the server certificate; the SEC
  fetcher ignores `Retry-After` and each API ingest creates a new one; only `/ask` and `/status` put
  their own deadline on Neo4j calls. `reextract` can drop verified facts of a type; two leases signed
  the same day by one filer would merge; a repeated quote is re-located at its first occurrence.
- **Assumptions to confirm.** A later-signed amendment is not applied to earlier dates, even if
  retroactive. A signed document is assumed to take effect (D04 depends on a lender consent that was
  not verified). "Rent" means monthly base rent only. Usable area is reported under "rentable area".
- **Also.** Option-year rent formulas ("fair market rent") are stored as text, not numbers. Heavy OCR
  damage can lose facts, and two quote-matching bugs fixed later may have lost facts in documents not
  re-extracted. With no QuickLogic document signed before 2002, earlier dates are `not_found`. If a
  document of the year in "the original <year> lease" is on file, a question without a date still gets
  today's values. Because batch files have their own limit, one address can ask up to 100 more
  questions a minute that way (the budget and call cap still apply).

## Testing

Tests are offline, with the memory graph and fake model and download objects. The shared fixtures in
`tests/conftest.py` are synthetic text modelled on figures in the real filings; some tests quote short
passages from them. `tests/test_citations_output.py` also reads the committed `data/` (without writing
to it) to check the citation of every loaded fact. Earlier live runs used Gemini (`gemini-3.5-flash-lite`): targeted re-extractions
(25 requests) and behaviour questions through `/ask` (18 requests, 17 of 22 passed; after fixes, 2
requests and 21 of 22, the failure being a rent-free month, with one expected value changed to match
the chosen date rule).
