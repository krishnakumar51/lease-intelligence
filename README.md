# Lease Intelligence

Answers "what did this lease say on date X?" over a corpus of commercial leases and their
amendments (SEC EDGAR exhibits), with citations to the exact source text.

A lease is a chain of documents. Each amendment changes only some terms and may take effect months
after signing, so the system works out the lease's **state as of a date** deterministically
(`asof/resolver.py`) and uses an LLM to read documents. Answers are plain deterministic sentences;
set `LLM_POLISH=true`
to let the LLM rephrase them (checked word for word for new numbers, dates and names, not for meaning).

```
URLs -> download -> clean text -> profile (what is it?) -> link into leases -> extract facts
     -> verify quotes -> Neo4j graph -> LangGraph agent -> FastAPI -> React UI
```

## Run it (Docker)

```bash
cp .env.example .env          # fill in SEC_USER_AGENT, LLM_API_KEY, NEO4J_* (AuraDB Free)
docker compose up --build     # API + UI on http://localhost:8000
```

First load of the corpus (one-off, needs network and an LLM key):

```bash
docker compose run --rm app leaseintel ingest --manifest examples/manifest.csv
docker compose run --rm app leaseintel process
```

`data/` holds the processed cache (raw filings, cleaned text, profiles, facts). It is committed, so a
deployed app starts without calling SEC or an LLM.

### Documents added at run time need a persistent volume

A filing added through the UI or `POST /documents` is written to `data/` (raw file, text, profile,
facts). `docker-compose.yml` mounts `./data`, so it survives there. **On a host without a persistent
volume at `/app/data`, a restart or redeploy brings back only the `data/` built into the image, while
an Aura graph keeps the added document.** The two then disagree:

- the added filing's text is gone, so an answer that cites it is withheld: `not_found` with reason
  `source_unavailable`;
- its source text cannot be shown;
- every further load of the graph (`sync-graph`, `process`, adding any filing) is refused, and the
  graph left as it is, until the added filing's files are restored.

So mount a volume, or do not offer adding documents there (leave `ADMIN_TOKEN` unset). Run one server
process: jobs are kept in its memory.

### Adding filings: recommendations

- **Add filings on your own machine**, check the result, then publish the `data/` you are happy with.
  **On a public deployment leave `ADMIN_TOKEN` unset**: adding documents through the API is then
  switched off (403), and no visitor can spend model requests or change the graph that way.
- **Try a new filing on a copy first** (`DATA_DIR=<copy>`, `GRAPH_BACKEND=memory`). Read its change
  report: its warnings and changed values, and the rejected facts. Then ask about dates it should
  change and compare with the filing. A verified quote does not make an answer right: one amendment
  that replaces a rent schedule gave wrong rents for some dates (DECISIONS.md, Known limitations).
- **There is no remove command.** To take a filing out, delete its five files in `data/` (`raw/`,
  `text/`, `meta/`, `profiles/`, `facts/`) and restart. With Neo4j, loading is refused while its text
  is missing, so clear the graph first and then run `leaseintel sync-graph`.

## Run it (local Python 3.11+)

The UI needs Node 22 (22.18 or newer), as used by the Dockerfile and CI.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env                                  # fill it in
leaseintel ingest --manifest examples/manifest.csv    # download + clean (SEC, <=5 req/s)
leaseintel process                                    # understand + extract + load graph
leaseintel serve                                      # http://localhost:8000
cd frontend && npm install && npm run dev             # optional: UI dev server on :5173
```

No Neo4j yet? Set `GRAPH_BACKEND=memory`. It rebuilds from the `data/` cache on start.

## Commands

| Command | What it does |
|---|---|
| `leaseintel ingest --manifest FILE` / `--url URL` | Download + clean; idempotent |
| `leaseintel process [--force]` | Profile, link, extract, load graph; only new documents hit the LLM. `--force` redoes everything: see below |
| `leaseintel add URL` | **Add one new filing end to end** (download, understand, extract, graph) |
| `leaseintel eval questions.csv out.jsonl` | Batch answers, one JSON object per line (see Batch questions) |
| `leaseintel sync-graph` | Reload graph from cache (no LLM). All or nothing: if the text file of any lease document (cached or already in the graph) is missing or unreadable, the graph is left untouched, the documents are named and it exits 1. With `GRAPH_BACKEND=memory`, `serve` then does not start |
| `leaseintel check-graph` | Test the Neo4j connection |
| `leaseintel serve` | API (+ UI if `frontend/dist` exists) |

### `process --force` overwrites reviewed work

`--force` redoes every LLM step. It replaces all cached profiles and facts, including manual
corrections and targeted re-extractions (listed in DECISIONS.md), and costs at least 69 requests.
Before the first request it copies `data/` to `data-backups/data-<UTC time>/` (outside `data/`, ignored
by git; old copies are not deleted). If the copy fails, nothing runs. To go back, stop the server, then:

```bash
mv data data.forced                       # keep the new result to compare
cp -r data-backups/data-<UTC time> data
leaseintel sync-graph                     # the forced run also reloaded the graph
```

## API

`POST /ask` `{question, as_of_date?, question_id?}` · `GET /health` · `POST /documents {url}`
(background job, poll `GET /jobs/{id}`) · `GET /leases` · `GET /leases/{id}/timeline` ·
`GET /leases/{id}/current` (rent, area and expiration as of today) ·
`GET /documents/{doc_id}/text?start=&end=` (source text for citations) · `GET /status` (counts,
graph backend, `last_updated`) · `POST /batch` (a CSV of questions). OpenAPI docs at `/docs`.

### The web UI

Tabs: **Ask**, **Leases**, **Ingest**, **Batch**, **About**. The badge at the top left shows when the
graph was last loaded and what it holds; it is read again when an ingest ends.

- **Ingest** takes a filing's sec.gov address and the admin token (kept in the page's memory only and
  sent as `X-Admin-Token`). It shows the job's progress, then a change report: the document's type,
  its lease (new or existing) and place in the chain, the facts added and rejected, and **conflicts**:
  for each term the document states, the as-of rules run with and without it on the date it takes
  effect, and a conflict or a changed value is listed. It also **warns** when the filing gives a
  single-valued term two values from the same date. An address added before gives its existing id
  without downloading or reading it again.
- **Batch** uploads a question CSV, previews the answers and downloads them as JSONL.

`last_updated` is recorded in `data/state.json` (not committed) at each successful graph load;
without that file it is when the newest document was fetched. With `GRAPH_BACKEND=memory` the server
loads the graph at every start, so there it shows the latest start or load.

### Batch questions

`leaseintel eval` and `POST /batch` (body: the CSV itself, `Content-Type: text/csv`) read the same
file and write the same JSONL: one answer per row, in order, shaped like a `/ask` reply. The format
has **not** been checked against the assignment brief, which is not in this repository.

- The first line must name `question_id,question,as_of_date`. UTF-8. An empty `question_id` becomes
  `Q<row>`.
- `as_of_date` is empty (today) or a date in any form under "Dates" below. **Anything else, including
  an ambiguous or impossible date, is an error for that row**; it is never treated as empty. A row with
  an error still gets a line, with `error` set.
- `POST /batch` also limits a file to 50 questions and 200 KB, gives the whole file 150 s (rows not
  finished say so), and has its own rate limit. Each row may use the language model as `/ask` does.

### Dates

The same forms work in a question, in `as_of_date` of `/ask`, in a CSV cell and in the UI's date box.

| Written | Read as |
|---|---|
| `2009-09-01`, `01-09-2009`, `01.09.2009` | that day (the last two are day first) |
| `1 Sep 2009`, `Sept. 1, 2009`, `1st September 2009`, `2009 sep 1` | that day |
| `13/06/2009`, `06/13/2009` | 13 June 2009 |
| `03/04/2009` | **ambiguous**: a question asks for the date; a field or cell is an error |
| `September 2009`, `Sep 2009` | 2009-09-01, marked as inferred |
| `in 2009` (also `2009` alone in a field or cell) | 2009-01-01, marked as inferred |
| `31 Feb 2009` | not a real date: a question is answered for today with a warning; a field or cell is an error |

**A month or a year means its first day only**, not the whole period: check the date on the answer.

In a **question**, a time that cannot be used ("after the rent increase", "since 2015", "originally",
"expiring on ...") is answered for **today**: the reply has `assumed_today` and `date_warning`, and the
UI shows an amber banner. With an `as_of_date`, that date always wins. If you read replies in a
script, check `date_warning`. "Before / after the Nth Amendment" is turned into a date.

The date logic of the UI is tested with `cd frontend && npm test` (Node 22.18 or newer; CI runs it).
The tests are not part of `npm run build`.

### Access and spending limits

| Setting | Default | Effect |
|---|---|---|
| `ADMIN_TOKEN` | unset | `POST /documents` needs it in an `X-Admin-Token` header. Unset: the route answers 403. Wrong or missing: 401. |
| `ASK_RATE_LIMIT_PER_MINUTE` | 30 | `POST /ask` per client address; over it: 429 with `Retry-After`. 0 switches it off. |
| `LLM_MAX_BUDGET_USD` | unset (no budget) | Dollar budget per process. Before every attempt, retries included, the input cost is estimated (characters / 4); the call is refused if it would pass the budget. Needs both prices below, or the app does not start with an LLM key. |
| `LLM_PRICE_IN_PER_MTOK` | unset | Your model's price in US dollars per million input tokens. No price is built in: take the current one from your provider. |
| `LLM_PRICE_OUT_PER_MTOK` | unset | The same for output tokens. |
| `LLM_MAX_TOTAL_CALLS` | unset (no cap) | The backstop, which needs no prices: HTTP requests to the model per process, retries included. **Recommended on the public server: 50.** Leave it unset for CLI runs. When reached, that process makes no more LLM calls until restarted. |
| `BATCH_RATE_LIMIT_PER_MINUTE` | 2 | `POST /batch` files per client address, each up to 50 questions; over it: 429 with `Retry-After`. 0 switches it off. |
| `CORS_ORIGINS` | empty | Empty: same-origin only, no CORS headers. To serve a UI from another origin, list origins separated by commas. The Vite dev server needs none: it proxies the API. |

**The budget is not a guarantee about your bill.** Output cost is known only after a reply and the
input estimate can be low, so the total can end somewhat over the budget. It is the app's own
arithmetic from your prices and the token counts the provider reports (estimated if missing); failed
attempts are counted too. It is kept in memory, per process: a restart or a new CLI command starts
at 0. Also set a limit with your provider. Each priced attempt logs the running total.
`leaseintel check-config` shows these three settings masked. Details:
[docs/ASYNC_AND_TIMEOUTS.md](docs/ASYNC_AND_TIMEOUTS.md).

Docker: `docker-compose.yml` gives the app every variable in `.env` (`env_file`). After changing
`.env`, run `docker compose up` again so that the container is recreated.

Set the cap in the **server's** environment (for example the hosting platform's settings), not in a
`.env` that CLI runs also read: a full `process` of this corpus needs at least 69 requests. On a
server, 50 covers the few model calls that questions need and a limited number of added documents
(one document costs 1 request plus one per 14,000 characters: 2 to 19 in this corpus).

```bash
curl -X POST http://localhost:8000/documents \
  -H "X-Admin-Token: $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"url": "https://www.sec.gov/Archives/edgar/data/..."}'
```

The rate limit is in memory, per process, and uses the connection's address. Behind a reverse proxy
every client has the proxy's address and shares one allowance. It is not a login: `/ask` and the read
routes stay open. Downloads accept only `https://*.sec.gov`, checked again on every redirect.

## Tests

```bash
pytest          # offline; no network, LLM or Neo4j needed
ruff check src tests
```

## Docs

[ARCHITECTURE.md](ARCHITECTURE.md) · [DECISIONS.md](DECISIONS.md) · [AI_USAGE.md](AI_USAGE.md) ·
[docs/ASYNC_AND_TIMEOUTS.md](docs/ASYNC_AND_TIMEOUTS.md)
