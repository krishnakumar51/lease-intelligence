# AI usage

**Tools:** Claude Code and Claude chat. No other AI tools.

- **Claude Code** wrote and edited code, tests and docs from my prompts.
- **Claude chat** helped me plan, write prompts, review reports and understand explanations. An earlier version of this log says it also wrote the first version.

## My part and the AI's

I designed the approach and made the decisions. Claude Code implemented in rounds. It made the first two commits when I asked; after that I did not let it commit. I reviewed each report.

I caught or decided: the empty timeline dropdown, the narrow layout, the date box not clearing, lenient dates, answering as of today for unreadable date phrases and, after the D22 findings, the narrower expiry-and-commencement conflict rule.

I worked with claude code for Neoj graph building.

## Verification

- I ran the app in the browser, checked answers against the filings and checked the live Railway app on Neo4j. Docker deployment is verified there: the Dockerfile builds and runs and I checked all the questions and answwers running rounds.
- **Tests** : 809 Python and 95 TypeScript logic tests pass offline; ruff, pyright, type check clean.
- **Section 5 check**: four samples via `leaseintel eval`, one via `/ask`. Blank `as_of_date` returns null, error lines exit 0, `/ask` rejects an empty date; one minor fix (C) unapplied.
- **Quotes:** all loaded quotes exist in their filings; values are not thereby proven.
- **D22 rehearsal** : one filing added via API on a copy (SEC, Gemini, memory graph), then undone; it exposed wrong expiry and rent answers.

## Not verified

- `docker compose up`, clean-machine run: not run locally (Docker Desktop failing to start).


