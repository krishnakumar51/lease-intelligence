# AI usage log

> Honest log, as requested. **Edit this file with your own account of what you did** before
> submitting. It starts with what I (the author's AI assistant) did, so you only need to add
> your own prompts, decisions, changes and what you verified.

## Tools
- Claude (chat) for design discussion, writing the first version of this repository, and tests.
- Claude Code / other tools: <fill in what you actually used>

## What the assistant generated
- Initial architecture (ports/adapters; deterministic as-of resolver separate from LLM reading).
- First versions of every module under `src/leaseintel/`, the tests, the React UI, Docker files and docs.
- The shared fixtures in `tests/conftest.py` are **synthetic text modelled on figures seen in the real
  filings** (NVE Third Amendment rent table, QuickLogic Fifth Amendment premises reduction). Tests
  added later also quote short passages copied from the filings.

## Later changes made with Claude Code
- Strict numeric validation and same-document disagreement handling (fix for eval question S3), with
  regression tests using quotes from the filings. Verified offline; documents were not re-extracted.
- `reextract` command (selected fact types, one document) and quote matching across mis-decoded
  cp1252 characters. Tests are offline; the targeted re-extractions use a live model.
- Quote matching that ignores whitespace, a one-passage quoting rule in the extractor prompt, a wider
  removed-right filter, and manual removals of cached facts (see DECISIONS.md).
- Commencement dates limited to original leases, renewal values taken from their quotes, and
  delete/replace_all handling for rights and allowances. Tests are offline.
- An audit of the backend, pipeline, LLM use and graph ([docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md)),
  with scripts in `scripts/` and an updated `ARCHITECTURE.md`. No application code was changed in it.

## What was verified by running
- `pytest` (offline, 134 tests): resolver, cleaner, quote location, BM25, concurrency/timeouts, LLM
  client retries, linker, extractor validation, pipeline incrementality, agent, API, batch eval.
- `ruff check`, `pyright src`, UI `npm run build`.
- **Real LLM provider** (Gemini's OpenAI-compatible endpoint, `gemini-3.5-flash-lite`): targeted
  re-extractions of selected fact types (25 requests), and the audit's behaviour questions through
  `POST /ask` (18 requests, 17 of 22 cases passed; one HTTP 429 was retried successfully).
- **Live Neo4j AuraDB:** `sync-graph`, `check-graph`, read-only integrity queries, the four sample
  questions and as-of probes (same results as the in-memory graph), and `/ask` reading from it.
- The corpus: `data/` holds 21 filings with sec.gov URLs (fetch times dated 2026-11-28, hashes match
  the raw files) and the LLM-produced profiles and facts. The assistant did not watch that first
  download and extraction run, and its logs and rejected proposals were not kept.

## What was NOT verified (do this before submitting)
- A repeat of the full download and `process` run from empty caches, including whether it fits the
  provider's free-tier limits.
- Extraction accuracy over the whole corpus: verified quotes do not prove every value, and several
  documents have known missing facts (DECISIONS.md, Known limitations).
- A live run of `leaseintel eval`, and `leaseintel add` / `POST /documents` with a new filing.
- Groq or OpenRouter, the two providers in `.env.example`.
- `docker compose up` on a clean machine and the public deployment.

## My own changes and decisions
<fill in: what you changed, what you rejected, what you learned>
