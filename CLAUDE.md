# Instructions for Claude Code (and humans)

Read [ARCHITECTURE.md](ARCHITECTURE.md) first.

## Hard rules

- **Never commit.** No `git add`, `commit`, `push`, `stash`, `reset`, `checkout`, `rm` or history
  rewrite. Reading (`status`, `diff`, `log`) is fine. List the changed files instead.
- **Never print secrets**: `.env` values, keys, passwords, tokens, database addresses, the SEC contact.
  `check-config` prints the SEC contact: never paste its output.
- **No live calls** (model, SEC, Aura, the public deployment) unless the user asks for them.
  `/health` and `/status` on a Neo4j-backed server connect to the database too.
- **Do not touch `data/` or `.env`.** To experiment, copy `data/` elsewhere and set `DATA_DIR`; override
  settings with environment variables. Loading a graph writes `data/state.json`.
- **Never run `process --force`** unless asked: it overwrites hand corrections (ARCHITECTURE.md).
- **Update the docs when behaviour changes.** `DECISIONS.md` stays under about 700 words and
  `AI_USAGE.md` under 400; detail goes in `ARCHITECTURE.md`. `AI_USAGE.md` states facts only; leave
  `TODO (Krishna):` lines for the author. Keep the About tab's limitations in step with `DECISIONS.md`.

## Layout

```
src/leaseintel/   domain, asof, util (pure); understand, extract, agent; graph, llm, ingest, retrieval
                  (adapters); pipeline, bootstrap, api, cli, eval
frontend/src/     React UI; frontend/tests/ logic tests (node:test)
tests/            offline pytest; date_cases.json is shared with the UI tests
data/             committed cache (21 filings)     docs/ is git-ignored (local notes)
```

## Commands

```bash
pytest -q                                        # offline
ruff format src tests && ruff check src tests scripts
python -m pyright --pythonpath <venv python> src     # and again for tests
cd frontend && npm test && npm run build         # npm test needs Node 22.18+
leaseintel serve | sync-graph | eval in.csv out.jsonl | check-graph | add URL
```

The batch command is `leaseintel eval`. `pyproject.toml` is the source of truth for dependencies;
`requirements.txt` is a reference snapshot: do not wire it into the Dockerfile or compose.

On the author's Windows machine, Smart App Control has blocked `.exe` shims and native modules
(`pyright.exe`, an `lxml` file, a Rollup binary): use `python -m ...`, and retry rather than change
security settings. Docker Desktop does not work there, so `docker compose up` and a clean-machine run
were not run locally. Docker deployment is verified on Railway (the Dockerfile builds and runs there),
per the author.

## Conventions

- **Ports and adapters**: `LLM`, `GraphStore`, `PassageSearch`. **Wiring only in `bootstrap.py`**;
  dependencies are injected; no module-level clients. `domain` and `asof` import no I/O libraries.
- **The model reads, code decides.** No as-of logic, precedence or citation check in a prompt.
- **A fact needs a verified quote**: no path may store one without `locate_quote`.
- Network calls need a deadline; use `run_bounded` for fan-out. (Known gap: some Neo4j reads have none.)
- Tests are offline: `MemoryGraphStore` and fake models. A change in answers needs a test.
- `util/dates.py` and `frontend/src/dates.ts` must change together (`tests/date_cases.json`).
- `sources[].quote` is the stored text at `char_start:char_end`: never clean it on the server. The UI
  cleans it on screen; `display_clean` and `frontend/src/text.ts` change together
  (`tests/display_cases.json`).
- Never fall back from lxml to `html.parser`: citation offsets depend on lxml's output.

## Sharp edges

- **`GRAPH_BACKEND` defaults to `memory`**, silently, even if `NEO4J_*` are set. Check `graph_backend`
  in `/health` or `/status`. Values must be exactly `neo4j` or `memory`.
- The author's local `.env` selects **Neo4j Aura** and used **`neo4j+ssc://`** (no certificate check);
  the deployment is meant to use **`neo4j+s://`**.
- **Aura is loaded only by `sync-graph`** (also run inside `process` and `add`); the server does not
  load it at start-up. A load replaces the app's graph data.
- **Adding a filing through a Neo4j-backed server (or `add`/`process`) writes to Aura.**
- A load is refused if any lease text (cached or already in the graph) is missing.
- No remove command. The public deployment must keep `ADMIN_TOKEN` unset: public ingestion is disabled,
  and ingestion is demonstrated locally with `leaseintel add <url>` (on a data copy with the memory
  backend; not yet run against live services).
- Empty environment values for numeric or true/false settings stop the app.
- **CI is fully disabled** (the whole workflow file is commented out). The Dockerfile fixes port 8000.

## Working style

- **Think before coding**: state assumptions; if something is ambiguous, ask or name the options first.
- **Simplicity first**: the least code that solves the task; no speculative features or abstractions.
- **Surgical changes**: touch only what the task needs; match existing style.
- **Goal-driven**: define a verifiable success check and loop until it passes. If a requested change
  would alter existing answers, stop and report.
