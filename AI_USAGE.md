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
- Test fixtures are **synthetic text modelled on figures seen in the real filings** (NVE Third
  Amendment rent table, QuickLogic Fifth Amendment premises reduction), not copies of the filings.

## Later changes made with Claude Code
- Strict numeric validation and same-document disagreement handling (fix for eval question S3), with
  regression tests using quotes from the filings. Verified offline; documents were not re-extracted.
- `reextract` command (selected fact types, one document) and quote matching across mis-decoded
  cp1252 characters. Tests are offline; the targeted re-extractions use a live model.
- Quote matching that ignores whitespace, a one-passage quoting rule in the extractor prompt, a wider
  removed-right filter, and manual removals of cached facts (see DECISIONS.md).
- Commencement dates limited to original leases, renewal values taken from their quotes, and
  delete/replace_all handling for rights and allowances. Tests are offline.

## What was verified by running
- `pytest` (offline): resolver, cleaner, quote location, BM25, concurrency/timeouts, LLM client
  retries, linker, extractor validation, pipeline incrementality, agent, API, batch eval.
- `ruff check`, UI `npm run build`.

## What was NOT verified (do this before submitting)
- Download from SEC and extraction against the real 21 documents (the authoring sandbox could not reach
  sec.gov).
- Any run against a live Neo4j / AuraDB instance.
- Any run against a real LLM provider (prompts are untested with live models).
- `docker compose up` on a clean machine and the public deployment.

## My own changes and decisions
<fill in: what you changed, what you rejected, what you learned>
