# Decisions

Detail is in [ARCHITECTURE.md](ARCHITECTURE.md).

| Decision | Why (and what was rejected or traded) |
|---|---|
| The model reads, code decides | Date, precedence and citation rules stay testable. |
| No vectors or embeddings; BM25 only for "closest text" | Facts come from the graph; exact wording and numbers matter. |
| Facts cached per document; a new filing overwrites none | The graph rebuilds from them. `reextract`, `--force` and hand corrections do overwrite; undo is not automatic. |
| Cache-first ingestion | A new filing costs its own model calls, plus retries of unread ones. |
| A lease is its original plus amendments: `L-<CIK>-<original date>` | Names and addresses change. Unlinked files stay separate. |
| Exclude D10 (loan), D14 (8-K/A report), D19 (stock grant) | Profiled as not lease documents. |
| A cited quote that fails means `source_unavailable` | Rejected: dropping the citation but staying "answered". |
| Refuse a whole graph load if any lease text is missing | A partial load gave an outdated, validly cited expiry. |
| Unreadable date phrase: answer today, amber warning | My choice over refusing; today may not be meant. TODO (Krishna): Why did you prefer this to refusing? |
| Ambiguous slash date: ask | Day and month cannot be told apart. |
| Month-year or bare year: first day, flagged | Refusing blocked ordinary questions; later changes in that period are hidden. |
| Chats are not persisted | Browser session only, no backend change. |
| LLM rephrasing off by default | Its check compares words, not meaning. |
| Keep lxml | Rejected `html.parser`: it changes 16 of 21 cleaned texts, shifting citations. |
| Node 22 | Needed for the TypeScript tests; Node 20 is past end of life. |
| Public ingestion disabled (`ADMIN_TOKEN` unset) | Visitors cannot spend or change the graph. Demonstrated locally: `leaseintel add <url>` (not yet run live). |
| One Railway service, not Vercel plus a backend | One URL: no CORS or build variables. |
| Neo4j Aura Free | The brief needs Neo4j and free hosting; it can pause when idle. Tests use memory. |

## Conflicts and how I resolved them

- **Two values in one document:** compared A (every single-value term), B (expiry and commencement only), C (all but names and address). Chose B: A and C turn D02's cited answers into conflicts.
- Those include rent $31,413.30 vs $31,413.20 (15 Apr 2019 to 14 Apr 2020) and area 24,164 vs 24,161 (from garbled "24,16-1"). Non-date ties still pick the clearer quote and say so.
- **D22 rehearsal:** the silent wrong expiry now answers "conflicting" (not the right date); replaced rent is documented, not fixed.
- **San Jose area:** within D02 the clearer 24,164 quote wins; from 24 June 2021, D12 wins as the later document.

## Known limitations

- Replaced rent schedules are not modelled; $0 rows are not stored, so old rent can show.
- Conditional extensions are not modelled.
- D11 rent-free months show no amount; D02 waived months show full rent.
- D04 lender consent is unverified.
- A deletion ends every earlier term of that type.
- Question parsing is keyword rules.
- The corpus has no real conflict case.
- Extraction accuracy is unmeasured; some facts are missing; option summaries are unproven.
- Three cached values predate the number check; D21 rent is deliberately not re-extracted.
- Cached facts were hand-corrected (D03, D08, D11, D13, D20).
- Old allowances and options may look current or repeat.
- No remove command; see README.
- Only text files are checked before a load.
- `leaseintel eval` vs section 5: blank `as_of_date` is null; error lines exit 0; `/ask` rejects an empty date; fix C unapplied.
- Citation section numbers are read from layout.
- The Neo4j adapter is thinly tested.
- Python dependencies are unpinned.
- The container runs as root.
- Behind a proxy, visitors share one rate limit.
- No user login; more gaps in ARCHITECTURE.md.
- CI is fully disabled.
- Docker deployment is verified on Railway (Dockerfile builds, runs); `docker compose up` and clean-machine runs weren't done locally (Docker Desktop fails).
