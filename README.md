# Lease Intelligence

Answers "what did this lease say on date X?" over a corpus of commercial leases and their
amendments (SEC EDGAR exhibits), with citations to the exact source text.

A lease is a chain of documents. Each amendment changes only some terms and may take effect months
after signing, so the system works out the lease's **state as of a date** deterministically
(`asof/resolver.py`) and uses an LLM only to read documents and to phrase answers.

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

## Run it (local Python 3.11+)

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
| `leaseintel process [--force]` | Profile, link, extract, load graph; only new documents hit the LLM |
| `leaseintel add URL` | **Add one new filing end to end** (download, understand, extract, graph) |
| `leaseintel eval questions.csv out.jsonl` | Batch answers, one JSON object per line |
| `leaseintel sync-graph` | Reload graph from cache (no LLM) |
| `leaseintel check-graph` | Test the Neo4j connection |
| `leaseintel serve` | API (+ UI if `frontend/dist` exists) |

## API

`POST /ask` `{question, as_of_date?, question_id?}` · `GET /health` · `POST /documents {url}`
(background job, poll `GET /jobs/{id}`) · `GET /leases` · `GET /leases/{id}/timeline` ·
`GET /documents/{doc_id}/text?start=&end=` (source text for citations). OpenAPI docs at `/docs`.

## Tests

```bash
pytest          # offline; no network, LLM or Neo4j needed
ruff check src tests
```

## Docs

[ARCHITECTURE.md](ARCHITECTURE.md) · [DECISIONS.md](DECISIONS.md) · [AI_USAGE.md](AI_USAGE.md) ·
[docs/ASYNC_AND_TIMEOUTS.md](docs/ASYNC_AND_TIMEOUTS.md)
