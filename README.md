# Lease Intelligence

Answers "what did this lease say on date X?" over commercial leases and their amendments filed with the
SEC, with a quote from the filing behind each stated value. A lease is a chain of documents: each
amendment changes only some terms, often from a later date than it was signed. A language model reads
the documents and proposes facts; plain code checks each quote, decides what applied on the date and
writes the answer. A verified quote does not by itself make an answer right: see
[Known limitations](DECISIONS.md#known-limitations).

## Live deployment

**https://lease-intelligence-production-b662f352.up.railway.app**

Railway runs one Docker service built from this repository, serving the UI and the API on one URL,
with **Neo4j Aura Free** as the graph. It is **read-only**: `ADMIN_TOKEN` is unset, so public ingestion
is disabled (`POST /documents` answers 403); ingestion is demonstrated locally with
`leaseintel add <url>` ([Adding a document later](#adding-a-document-later)). Questions and batch
files work. **Aura Free can pause
when idle**; then questions fail until it is resumed. `/health` shows `graph_backend`,
`graph_reachable` and the lease count (it answers HTTP 200 even when `degraded`).

## Quick start

`data/` is committed (raw filings, cleaned text, profiles, facts: 21 documents), so no download or
model run is needed to try the app.

First create `.env`:

```bash
cp .env.example .env
```

**As shipped, `.env.example` does not start the app:** it sets `GRAPH_BACKEND=neo4j` with a blank
address and password, and the server stops with `GRAPH_BACKEND=neo4j needs NEO4J_URI and
NEO4J_PASSWORD in .env`. Choose one of the two setups below. Without `LLM_API_KEY` most questions
still work; the model fallbacks and document processing do not.

**Docker** (see Verification status: `docker compose up` was not run locally):

```bash
docker compose up --build                          # http://localhost:8000
```

**Without Docker** (Python 3.11+; Node 22.18+ for the UI):

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
(cd frontend && npm ci && npm run build)
leaseintel serve                                   # http://localhost:8000
```

`pyproject.toml` is the source of truth for dependencies; [requirements.txt](requirements.txt) is only
a reference snapshot of the runtime versions tested on Windows with Python 3.12, and no build uses it.

### Running without Neo4j

Set `GRAPH_BACKEND=memory` in `.env`; the `NEO4J_*` lines can stay blank. This is a supported
backend: the server builds the graph from `data/` at each start, so there is no `sync-graph` step.
`docker compose up` starts only the app (the compose file's Neo4j service is off by default). Checked
offline with the bundled data and no model key (not in Docker): 3 leases load, and of the 4 sample
questions 3 are answered with a source and 1 is `not_found`.

### Running with Neo4j

Keep `GRAPH_BACKEND=neo4j` and use one of these. Loading replaces every `Lease`, `Document`, `Fact`
and `Party` node, so use a database that holds nothing else under those labels.

- **Your own Neo4j, for example Aura:** fill in `NEO4J_URI` (for Aura, `neo4j+s://...`),
  `NEO4J_PASSWORD` and `NEO4J_USER`. **Do not leave `NEO4J_USER=` blank:** that sends an empty user
  name. Enter the database's user name, or delete the line to use `neo4j`. `NEO4J_DATABASE` may stay
  blank for the server's default (for Aura Free, see the table below).
- **The compose file's local Neo4j** (never run): set `NEO4J_URI=bolt://neo4j:7687`,
  `NEO4J_USER=neo4j` and a `NEO4J_PASSWORD` of your choice (Neo4j normally requires at least 8
  characters), then start with `docker compose --profile local-neo4j up --build`.

**Load the graph the first time.** The server does not load Neo4j at start-up, so until then it has
no leases:

```bash
docker compose run --rm app leaseintel sync-graph  # without Docker: leaseintel sync-graph
```

With the local container, wait until Neo4j accepts connections (the app does not wait for it).

For UI development, `cd frontend && npm run dev` serves port 5173 and forwards API calls to 8000.

## CLI commands

| Command | What it does |
|---|---|
| `leaseintel ingest --manifest FILE` or `--url URL` | Download and clean filings; a URL already stored is not fetched again |
| `leaseintel process [--force]` | Profile and extract unread documents (uses the model), then load the graph. `--force` redoes all and overwrites hand corrections (backs up `data/` first) |
| `leaseintel add URL` | Add one filing end to end: `ingest` then `process` |
| `leaseintel reextract --doc ID --types a,b` | Redo chosen fact types of one document (uses the model); does not reload the graph |
| `leaseintel sync-graph` | Load the graph from `data/` (no model). Replaces the app's graph data; refused, graph untouched, if a lease text is missing |
| `leaseintel eval questions.csv out.jsonl` | **The batch command** (there is no command named `batch`) |
| `leaseintel check-graph` | Test the graph connection |
| `leaseintel check-config` | Show loaded settings, secrets masked (it **does** print the SEC contact) |
| `leaseintel serve [--host H] [--port P]` | API and built UI; default `0.0.0.0:8000` (does not read `PORT`) |

## API

| Route | Purpose |
|---|---|
| `POST /ask` | `{question, as_of_date?, question_id?}` returns an answer |
| `POST /batch` | The CSV as the request body, `Content-Type: text/csv` |
| `POST /documents` | `{url}` adds a sec.gov filing; needs `X-Admin-Token` |
| `GET /jobs/{id}` | State and change report of an added document |
| `GET /health`, `GET /status` | Health, backend and counts |
| `GET /leases`, `/leases/{id}/timeline`, `/leases/{id}/current` | Leases, per-document facts, current rent, area and expiration |
| `GET /documents/{id}/text?start=&end=` | Source text around a citation |

Interactive docs are served at `/docs`. The UI has tabs **Ask**, **Leases**, **Ingest**, **Batch** and
**About**: answers have clickable citations, and each lease has a timeline.

## Batch: CSV in, JSONL out

```csv
question_id,question,as_of_date
S1,What was NVE's monthly base rent at its Eden Prairie premises?,2009-06-01
S4,What security deposit did QuickLogic pay under its original 1996 Sunnyvale lease?,
```

```bash
leaseintel eval questions.csv out.jsonl   # input CSV, output JSONL; no other options
```

- **Which graph:** with `GRAPH_BACKEND=memory` the command loads `data/` automatically. With `neo4j`
  it uses the graph already loaded, so run `leaseintel sync-graph` first. Other settings come from the
  environment and `.env` as usual.
- **Exit code:** **a run with error lines still exits 0**; they are also printed. A file that cannot be
  used at all (not UTF-8, a missing column, no question rows) gives a message, exit 1 and no output.
- The output file is overwritten if it exists.

All three column names are required; UTF-8 (in Excel, "CSV UTF-8"); a BOM and Windows line endings
are accepted. `as_of_date` may be empty (today). Output is one JSON
object per input row, in order, with the fields of an `/ask` reply: `question_id`, `answer`,
`as_of_date`, `resolved_as_of`, `headline`, `assumed_today`, `date_warning`, `inferred_date_from`,
`values`, `status` (`answered`, `not_found`, `conflicting`), `reason`, `sources`, `facts_used`,
`superseded`, `closest_text`, `notes`, `lease_id`, `error`. A bad row, including an ambiguous or
impossible date, gets a line with `error`. `POST /batch` is also limited to 50 rows, 200 KB, 150 s and
2 files a minute. Example input: [examples/sample_questions.csv](examples/sample_questions.csv).

### Citations

Each entry of `sources` has `doc_id`, `quote`, `location`, `char_start`, `char_end` and `signed_date`.

- `quote` is **exactly** the stored text from `char_start` to `char_end`, with no cleanup. Some filings
  hold cp1252 punctuation as control characters (10 of the 171 loaded facts); in the JSONL they appear
  as escapes such as `\u0093`. The UI repairs them on screen only. `facts_used`, `superseded`,
  `closest_text` and the answer sentence are cleaned.
- Offsets count characters in `data/text/<doc_id>.txt` **read as UTF-8 with line endings as `\n`**
  (Python's default text mode, and what `GET /documents/{id}/text` indexes). The files hold `\r\n`, so
  offsets into the raw bytes differ.
- `location` is `characters START-END`, with `section N, ` in front only when a dotted heading number
  passes the checks in [ARCHITECTURE.md](ARCHITECTURE.md#citation-location) (97 of 171 facts). The
  section is read from the layout; the offsets are the reliable part.

### Compared with section 5 of the brief

Checked offline (memory graph, no model) with the four sample questions through `eval` and one through
`/ask`: `question_id`, `answer`, `as_of_date`, `values`, `status`, `sources` (`doc_id`, `quote`,
`location`) and `notes` are present under those names, with extra fields added. Limits:

- A blank `as_of_date` is returned as `null` (the brief shows a date and does not say what blank gives).
- An error line has `status: "not_found"`, `reason: "error"` and `error`, and the run exits 0.
- `/ask` accepts `as_of_date` left out or `null`, but rejects `""` with HTTP 422. A blank CSV cell works.
- A row whose question is invalid returns `as_of_date: null` even if its date cell was valid; this was
  left unchanged.
- The brief's example shows one `values` key, `monthly_base_rent_usd`; other key names are this app's.
  No sample gives `conflicting`, and the deployed Neo4j app was not part of this check.

## Dates

Accepted in questions, `as_of_date`, CSV cells and the date box: `2009-09-01`, `01-09-2009` and
`01.09.2009` (day first), `1 Sep 2009`, `Sept. 1, 2009`, `13/06/2009` or `06/13/2009`. `September 2009`
means 2009-09-01 and `in 2009` means 2009-01-01, **the first day only**, flagged as inferred.
`03/04/2009` is ambiguous: a question asks for the date, a field or cell is an error. In a question, a
time that cannot be used ("after the rent increase") or an impossible date is **answered for today**
with `date_warning` and an amber banner. Full rules: [ARCHITECTURE.md](ARCHITECTURE.md#dates-in-questions).

## Adding a document later

Ingestion is demonstrated locally with `leaseintel add <url>` (public ingestion is disabled). This
command has not yet been run against live services; the one rehearsal used `POST /documents`. It
prints the new id and what it extracted, not the change report. A memory-backend server that is
already running shows the filing only after a restart.

On your own machine, with `SEC_USER_AGENT` (name and email) and `LLM_API_KEY` set:

1. **Try it on a copy first:** copy `data/`, set `DATA_DIR=<copy>` and `GRAPH_BACKEND=memory`, then run
   `leaseintel add <sec.gov url>` (or `serve` with an `ADMIN_TOKEN` and use the Ingest tab, which shows
   the change report).
2. Read the warnings, changed values and rejected facts, then ask about dates it should change and
   compare with the filing. In a rehearsal, one amendment gave wrong rents (a replaced schedule).
3. To publish: add it to the real `data/`, commit and redeploy, then run `leaseintel sync-graph`
   against Aura. The deployed app needs the new files as well as the graph.

**With `GRAPH_BACKEND=neo4j`, `add`, `process` and adding through a server write to that database.**

**No remove command exists.** To remove a filing, delete its five files (`raw/`, `text/`, `meta/`,
`profiles/`, `facts/` under `data/`) and restart. With Neo4j the reload is then refused until the
graph is cleared by hand; run `sync-graph` after that.

Files added on a host without a persistent volume at `/app/data` are lost at redeploy while Aura keeps
the graph. Answers citing them are then withheld and further loads refused.

## Environment variables

From the environment or `.env`; the environment wins. **Leave unused variables out:** an empty value
for a number or true/false setting stops the app. `GRAPH_BACKEND` must be exactly `neo4j` or `memory`.

| Name | Purpose | Default |
|---|---|---|
| `GRAPH_BACKEND` | `neo4j` or `memory` | `memory` |
| `NEO4J_URI`, `NEO4J_PASSWORD` | Database address and password | empty (required for `neo4j`) |
| `NEO4J_USER` | Database user (a blank line means an empty name, not the default) | `neo4j` |
| `NEO4J_DATABASE` | Database name (Aura Free: the instance ID) | server default |
| `DATA_DIR` | Document and fact cache | `data` |
| `SEC_USER_AGENT` | Name and contact email, required to download | empty |
| `SEC_MAX_RPS`, `SEC_TIMEOUT_S` | Download rate and deadline | 5, 30 |
| `LLM_BASE_URL` | OpenAI-compatible endpoint | Groq's |
| `LLM_API_KEY` | Model key | empty |
| `LLM_MODEL` | Model name | `llama-3.3-70b-versatile` |
| `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES` | Per-attempt deadline and retries | 60, 3 |
| `LLM_MAX_CONCURRENCY`, `LLM_REQUESTS_PER_MINUTE` | Provider limits | 4, 20 |
| `LLM_MAX_TOTAL_CALLS` | Cap on model requests per process (50 suggested for a public server; a full `process` needs at least 69) | none |
| `LLM_MAX_BUDGET_USD` | Estimated dollar budget per process; not a bill guarantee | none |
| `LLM_PRICE_IN_PER_MTOK`, `LLM_PRICE_OUT_PER_MTOK` | Your prices; both required with a budget | none |
| `LLM_POLISH` | Let the model rephrase answers | `false` |
| `ADMIN_TOKEN` | Enables `POST /documents`; **leave unset in public** | empty |
| `ASK_RATE_LIMIT_PER_MINUTE`, `BATCH_RATE_LIMIT_PER_MINUTE` | Per address; 0 = off | 30, 2 |
| `REQUEST_DEADLINE_S` | Deadline for one question | 90 |
| `CORS_ORIGINS` | Other allowed origins | none (same origin) |
| `FRONTEND_DIR` | Built UI to serve | `frontend/dist` |

The shipped [.env.example](.env.example) suggests a Gemini endpoint and model and lists only the common
settings. `docker-compose.yml` passes every `.env` variable to the app.

## Tests and lint

```bash
pytest                                      # offline: no network, model or Neo4j
ruff check src tests scripts
ruff format --check src tests scripts
pyright src && pyright tests
cd frontend && npm test && npm run build    # npm test: Node 22.18+
```

## Repository map

| Path | Contents |
|---|---|
| `src/leaseintel/` | Backend (see [ARCHITECTURE.md](ARCHITECTURE.md#modules)) |
| `frontend/` | React UI; `frontend/tests/` logic tests |
| `tests/` | Python tests; `date_cases.json` and `display_cases.json` are shared with the UI tests |
| `requirements.txt` | Reference snapshot of tested runtime versions; no build uses it |
| `data/` | Committed cache of the 21 filings |
| `examples/` | Ingest manifest and sample questions |
| `scripts/` | Behaviour checks, audit reproductions, graph export |
| `Dockerfile`, `docker-compose.yml` | Container and local compose setup |
| `.github/workflows/ci.yml` | CI, currently disabled |
| `CLAUDE.md` | Instructions for Claude Code sessions |

`docs/` is git-ignored and holds local notes only.

## Verification status

**Verified**
- Offline, at the time of writing: 809 Python tests and 95 TypeScript logic tests pass; ruff, ruff
  format, pyright, the TypeScript check and the UI build are clean; 91% line and branch coverage
  (`cli.py` 55%, Neo4j adapter 28%).
- The answer shape against section 5 of the brief, offline ([above](#compared-with-section-5-of-the-brief)).
  A test checks that each of the 171 loaded facts is quoted exactly, through `/ask` and the JSONL line.
- By the author: browser checks of the app, and the live Railway app running on Neo4j.
- Adding a filing was rehearsed once through `POST /documents` on a copy of `data/`, with SEC, Gemini
  and the in-memory graph (2 model requests); removing its files and restarting restored the earlier
  results. It also exposed wrong answers, recorded in the limitations.
- Earlier in development: a load into Aura with read-only integrity queries, and targeted live model
  runs (see [AI_USAGE.md](AI_USAGE.md)).

**Not verified**
- **Docker deployment is verified on Railway** (the Dockerfile builds and runs there). **`docker
  compose up` and a clean-machine run were not run locally**, because Docker Desktop does not work on
  the author's machine.
- **CI is fully disabled:** every line of the workflow file is commented out, so nothing runs on GitHub (no
  checks, UI tests or Docker job).
- Neo4j integration tests (the adapter has no test against a database), a measurement of extraction
  accuracy, and a real conflict case (the committed corpus produces none).
- The `leaseintel add` and `eval` commands against live services, adding a filing with Neo4j, and a
  full rebuild from empty caches.
- The citation changes in a browser and on the deployed app.

## Documents

[ARCHITECTURE.md](ARCHITECTURE.md) · [DECISIONS.md](DECISIONS.md) · [AI_USAGE.md](AI_USAGE.md)
