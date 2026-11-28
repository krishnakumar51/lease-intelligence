# Project conventions (for Claude Code and humans)

Read ARCHITECTURE.md first. Short version:

- **Layering**: `domain` (pure) <- `asof`, `understand`, `extract`, `agent` <- adapters (`graph`, `llm`,
  `ingest`, `retrieval`) <- `bootstrap` / `api` / `cli`. Domain and `asof` never import I/O libraries.
- **LLMs read, code decides.** Never put as-of logic, precedence or citation checks in a prompt.
- **A fact needs a verified quote.** Do not add a code path that stores a fact without `locate_quote`.
- **Every network call has a deadline**; use `run_bounded` for fan-out. No bare `await` on I/O.
- **Dependencies are injected** (see `bootstrap.py`); no module-level clients or globals.
- **Tests are offline.** Use `MemoryGraphStore` and fake LLMs; fixtures in `tests/conftest.py`.
- Before finishing a change: `ruff format src tests && ruff check src tests && pytest -q`.
- New behaviour that changes answers -> add a test in `tests/test_asof.py` or `tests/test_agent_api_eval.py`.
- Record assumptions in DECISIONS.md and AI assistance in AI_USAGE.md.
- Never commit `.env`; the SEC User-Agent (with an email) comes from the environment only.

## Working style (Karpathy-style rules)

- **Think before coding**: state assumptions; if something is ambiguous, ask or name the options first.
- **Simplicity first**: write the least code that solves the task; no speculative features or abstractions.
- **Surgical changes**: touch only what the task needs; match existing style; don't refactor unrelated code.
- **Goal-driven execution**: define a verifiable success check (a test, a command) and loop until it passes.
