# AI usage

**Tools:** Claude Code and Claude chat. No other AI tools.

- **Claude Code** wrote and edited code, tests and docs from my prompts.
- **Claude chat** helped me plan, write prompts, review reports and understand explanations. An earlier version of this log says it also wrote the first version.
- TODO (Krishna): Did Claude chat or Claude Code write that first version?

## My part and the AI's

I designed the approach and made the decisions. Claude Code implemented in rounds. It made the first two commits when I asked; after that I did not let it commit. I reviewed each report.

I caught or decided: the empty timeline dropdown, the narrow layout, the date box not clearing, lenient dates, answering as of today for unreadable date phrases and, after the D22 findings, the narrower expiry-and-commencement conflict rule.

I had no prior Neo4j experience. The graph schema was designed with AI help and checked against the data.

## Verification

- **Mine:** I ran the app in the browser, checked answers against the filings and checked the live Railway app on Neo4j. Docker deployment is verified there: the Dockerfile builds and runs.
- TODO (Krishna): Which answers did you check against which filings?
- **Tests** (written and run by Claude Code): 772 Python and 89 TypeScript logic tests pass offline; ruff, pyright, type check clean.
- **Quotes:** all loaded quotes exist in their filings; values are not thereby proven.
- **D22 rehearsal** (Claude Code, at my request): one filing added via API on a copy (SEC, Gemini, memory graph), then undone; it exposed wrong expiry and rent answers.
- **Earlier live checks** (Claude Code): Gemini behaviour questions (21 of 22 after fixes) and Aura integrity queries.

## Not verified

- `docker compose up`, clean-machine run: not run locally (Docker Desktop fails).
- CI is fully disabled.
- Public ingestion is disabled (`ADMIN_TOKEN` unset); ingestion is demonstrated locally with `leaseintel add <url>`, not yet run live.
- Batch command `leaseintel eval`: no live run; format unchecked against brief section 5.
- Neo4j tests or ingestion, extraction accuracy, real conflicts, empty-cache rebuild, UI tests.
- LLM budget against a real bill; live rephrasing.
- Original extraction: unwatched by Claude Code, logs not kept.

## What I learned

TODO (Krishna): What is the most important thing you learned from this project?
