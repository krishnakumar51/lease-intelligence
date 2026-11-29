# Decisions and assumptions

Each item: what was unclear, what I assumed, why. Anything marked **ASK** is worth confirming by email.

## As-of semantics
- **"As of D" means: documents signed on or before D, and terms whose effective date is on or before D.**
  A later-signed amendment is never used for an earlier date, even if it says it applies retroactively. **ASK**
  if the evaluators expect retroactive amendments to count.
- **Exception: a new expiration date counts from its document's signing date**, even if the added term
  starts later, because the parties have agreed the new end date once they sign. Assumption: the
  document took effect when signed. Not verified for D04, which says it is deemed terminated if the
  lender's consent is not obtained within 30 days. **ASK**
- **Expiration and commencement dates never end by themselves.** Their `effective_to` is ignored, so an
  older expiration is never revived after the latest one passes. The latest one stays the answer, with a
  note that the term has passed.
- **Cover pages are not authoritative.** An 8-K / 10-K cover body only summarises a lease document. Its
  facts count only if no lease or amendment states that fact type, never for rent, and it removes
  nothing. Copies of a document (same filer, same text) contribute no facts of their own.
- **No date given means today's date**, stated in `notes`, unless the question itself names a time: then
  see "Question understanding". The `as_of_date` field stays `null` whenever none was passed in.
- If a document gives no effective date for a value, the document's own effective/signed date is used and
  the answer's `notes` say so (`effective_inferred`).
- Exercise of options (e.g. a tenant's termination right) is **not tracked**: the documents record rights,
  not whether they were used. Termination rights are reported as rights, with deadlines in their text.

## Question understanding
- **Amendment phrases** (with no `as_of_date`):
  - "before" / "prior to the Nth Amendment": the day before it was signed. "At the time of": the
    signing day. So "before the Third Amendment" (NVE) is 2007-12-16, rent 10,243.35, although
    10,550.65 was still charged until the amendment's changes took effect on 2009-01-01. "At the time
    of" can be a day when terms effective later are not yet in force; a note says when they take effect.
  - "after" / "following" / "once": the later of the signing date and the earliest `effective_from`
    among that amendment's facts of the asked type ("after the Third Amendment", rent: 2009-01-01).
    With several asked types, the earliest start among them. If the amendment states none of the asked
    type, its signing date, with a note. The main sentence states the date used.
- **Written dates are read leniently, by one reader** (`util/dates.py`: questions, `as_of_date` of
  `/ask`, CSV cells for the Batch tab and `eval`; `frontend/src/dates.ts` is its twin for the date box,
  and both are tested against `tests/date_cases.json`):
  - month names, full or short ("sept" too), any case, with commas, periods and ordinals, in the
    orders day-month-year, month-day-year, year-month-day and year-day-month. The two orders with the
    year in the middle are not read: "Sep 2009 2" is more likely a month followed by a number;
  - `yyyy-mm-dd`; `dd-mm-yyyy` and `dd.mm.yyyy`, always day first;
  - slash dates: a first part over 12 means dd/mm/yyyy, a second part over 12 mm/dd/yyyy. With both
    12 or under it is **ambiguous and never guessed** (also when both parts are equal). A two-digit
    year is not completed. `yyyy/mm/dd` is not accepted;
  - "September 2009" is 2009-09-01 and "in 2009" is 2009-01-01, **marked as inferred**: the note says
    exactly what was read ("read 'in 2009' as 2009-01-01"), `inferred_date_from` is set, and the chip
    says "(read from your question)". In a question a year counts only after "in", "during", "for",
    "as of" or "as at"; alone in `as_of_date` it counts too. "2009 may ..." is not read as May.
- **This reverses an earlier rule on purpose.** Bare years and month-year phrases used to be refused,
  because any day chosen for them is a guess. Refusing was safe but made ordinary questions fail. The
  trade-off: "the rent in 2009" now gives the rent on **1 January 2009** only. A rent that changes
  during the year, or a term that starts later in it, is not shown, and someone may read the answer as
  covering the whole year. The note, the chip and the date in the answer sentence are what guard
  against that; the system does not warn that the value changed within the period.
- **In a question, a date is the time asked about** unless the words before it make it a bound or a
  rough time ("before", "since", "until", "by", "between", "around", "early", "end of" ...) or describe
  an event ("expiring on", "signed in"), or the question names another time too.
- **A time that cannot become a date no longer stops the question.** It is answered for today with
  `assumed_today` and `date_warning` ("I could not read '<phrase>' as a date, so I used today"), which
  the UI shows in the amber banner with "Pick a date". This covers "originally", "after the rent
  increase", a date after "before / since", event dates, two times at once and an amendment the lease
  does not have. It replaces "ask for a date". The trade-off: the value shown is today's, which may be
  far from what was meant; a script reading only `values` will not notice, and must check
  `date_warning`.
- **An impossible date** ("31 Feb 2009") in a question is also answered for today, with "'31 Feb 2009'
  is not a real date, so I used today". It is not asked about, because only ambiguous dates are. In
  the date box, `as_of_date` and CSV cells it is an error (422 or a row error) and nothing is answered.
- **An ambiguous slash date is the one case that asks** (`needs_date`), naming both readings.
- An `as_of_date` parameter always wins, and a note says the phrase was set aside, with what was wrong
  with it if it was ambiguous or impossible.
- **The UI empties both boxes on send**, so a date cannot silently apply to the next question. The
  question's bubble keeps its date, and Retry resends that turn's own text and date. The date box sends
  `yyyy-mm-dd`, so the server cannot know it was typed as a month: the composer and the bubble say how
  it was read, the answer card does not.
- A year or date that names a document ("the 1996 Sunnyvale lease", "dated June 17, 1996") is not a
  time. This is a wording rule: a year placed just before "lease" is always read this way.
- **"Before", "after", "prior to", "following", "since", "until", "during", "between" and "once" count as a
  time only when tied to** an amendment; a date, month or year; a named event (signing, execution,
  commencement, reduction, expansion, extension, merger, acquisition, sale, name change, move,
  relocation, renovation, downsizing, pandemic); something told in the past tense ("before the lease
  was signed", "after NVE moved in", "before it downsized"); or a numbered stretch of the term ("after
  the fifth year"). Otherwise they describe a clause ("notice due before the end of the term",
  "following a casualty", "after expiration") and the question is answered for today, or for
  `as_of_date`, from the lease's own data.
- **This is a wording rule, and it errs in both directions.** "After the rent increase" and similar
  changes of an amount are now recognised ("increase in operating expenses" is read as a clause). An
  event named by another ordinary noun can still be missed: today is then used with only the "no date
  given" note and banner. A clause question told in the past tense ("after notice was given") or about
  a listed event gets the "could not read" warning although it needed no date.
- **A removed term is said to be removed.** When nothing is in force only because a removal ended it,
  the answer is "No such term (...) applies as of D: DOC removed it on D2", status `not_found`, and
  the removing clause is cited as the source. A removal with nothing cached before it (D13) is
  reported the same way.
- **No rent amount for a date** is never reported as the documents not stating rent. What is said depends
  on where the date lies among the rent periods of documents **signed by that date**:
  - between two periods (one has ended, a later one has not begun): "No base rent amount is stated for D
    in the provided documents; the lease may waive or abate rent." The periods on both sides are what
    shows the date is inside the term; the expiration date is not consulted separately.
  - before the first or after the last such period: "No base rent is stated for D because it is outside
    the periods the documents cover."
  - the lease states no rent periods at all: only "No base rent amount is stated for D in the provided
    documents."
  Consequences: D11's third rent-free month (March 15 to April 14, 2027) is inside the term but after
  the last priced period, so it gets the "outside" sentence, with no hint of a waiver. A period
  priced only by a document signed after D does not count. Other terms outside the documents' dates
  still say "do not state".
- **Term names are matched in singular, plural and a few variants** ("security deposits", "options to
  renew", "pro-rata shares"). "Rents" counts only after a word that makes it a noun, so "who rents the
  premises?" does not ask for the rent.
- **Two companies named:** one explicit message and no values, instead of an answer about one of them.
  Detection needs each company's name spelled correctly. Two premises, or two leases of one company,
  are still handled as a tie.
- **"Tenant" is a requested term only for who-questions** (a fixed list of phrasings; the same filter
  applies to the LLM fallback). "Landlord" is not filtered.

## API access and spending
- **No `ADMIN_TOKEN`, no adding documents** through the API (403). We read "disabled if unset" this
  way, not as "skip the check if unset", so that a deployment that forgets the token is closed. Tests
  set their own token. The CLI (`add`, `ingest`) needs no token: it requires access to the machine.
- **`/ask` is limited per connection address** (30 a minute by default). `X-Forwarded-For` is ignored,
  as any client can set it; behind a proxy all clients therefore share one allowance. In memory and per
  process. Refused requests are not counted; invalid ones are.
- **Two spend guards, both unset by default.** `LLM_MAX_BUDGET_USD` limits estimated dollars;
  `LLM_MAX_TOTAL_CALLS` limits requests and stays as the backstop, which needs no prices. Unset by
  default so that CLI runs are not cut short (a full run needs at least 69 requests). Recommended on the
  public server: 50 calls, plus a budget. Both count per process and do not reset: once reached, restart
  the server to allow more.
- **The budget fails closed on configuration:** with a budget and a missing price the client is not
  built (every call would cost 0), and negative, `nan` or infinite values are rejected. A price of 0 is
  allowed, for a free tier; such a budget is never reached. No prices are built in: they change, so
  they come from the environment.
- **How an attempt is charged:** its reported tokens; each missing figure at characters / 4 (input from
  the messages, output from the reply). Failed, timed-out and cancelled-after-sending attempts count.
  The pre-attempt check covers input only, as output is unknown then. Estimates of attempts in flight
  are reserved. So the limit can be passed by the outputs and estimation errors of attempts in flight;
  it is not a guarantee about the provider's bill (docs/ASYNC_AND_TIMEOUTS.md).
- **`check-config` masks the budget and both prices** like secrets, as asked: set or unset is visible,
  and a long value shows two characters at each end. To confirm an exact value, read your environment.
- **`Retry-After`** is read as seconds or an HTTP date and, like the backoff, never exceeds 30 s. An
  unreadable header falls back to the backoff. A server asking for longer is retried early.
- **A malformed proposal from the model costs only itself.** A `note` that is not text is dropped and
  the verified fact is kept (the note is optional and the resolver does not read it). Anything else that
  raises rejects that proposal as `malformed proposal`. If `facts` is not a list, the window counts as
  failed, so the document is not cached and is retried.
- **CORS is same-origin only by default** (no wildcard); `CORS_ORIGINS` lists other origins. CORS only
  limits what browsers let other sites read; it is not authentication.
- **SEC addresses only, on every hop.** Redirects are followed by hand (at most 5) and each target is
  checked before it is requested; this also covers the CLI, which had no allowlist. A refused address
  is not retried. URLs with user info are refused.
- Not covered: `GET /jobs/{id}` and the read routes are open, there is no per-user login, and job error
  texts are still returned as they are.

## Continuous integration
- `.github/workflows/ci.yml` runs on every push and pull request: ruff, ruff format, pyright (`src` and
  `tests`), pytest, the frontend build and `npm test`, then a Docker image build and a `/health` smoke test with
  `GRAPH_BACKEND=memory` and the committed `data/`. No secrets, LLM key or database. `ruff` and
  `pyright` are pinned in the workflow; other Python dependencies are not, so a new release of one can
  fail an unchanged commit.
- **Node 22 in both CI and the Dockerfile** (they must stay the same). The build alone also suited
  Node 20 by the lockfile's `engines`; the move is for `npm test`, which needs a Node that runs
  TypeScript itself (22.18 or newer), and because Node 20 is past its end of life. The tag is the
  major version, so patch releases are not pinned.
- **The tests are outside the build:** `tsconfig.json` includes only `src`, and Vite follows imports
  from `index.html`.
- **`.dockerignore`** keeps the host's `frontend/node_modules` (built for the host's system) from
  being copied over the packages installed in the Linux stage, and keeps `.env` out of the build
  context. `data/` stays in, without this machine's `state.json` and lock files.
- `/health` answers 200 even when degraded, so the smoke test also requires `status: ok`, at least one
  lease and no configured LLM.

## Data safety
- **A document id is claimed before the download** by creating `data/meta/<id>.lock` exclusively, so
  concurrent adds (in the server, or CLI beside server) get different ids. One URL is ingested once per
  process. Two processes adding the same URL at the same instant get two ids with the same text; the
  copy is then treated as a duplicate at sync. If a process is killed mid-download, its `.lock` stays:
  that id is skipped, and an explicit `--doc-id` names the file to delete.
- **One `process()` at a time per process**, so two API adds do not pay for the same document twice.
  This does not cover two separate processes: do not run `process` while a server is adding documents.
- **`process --force` copies `data/` to `data-backups/` first** and the CLI warns that reviewed
  corrections will be overwritten. It does not ask for confirmation and restores nothing by itself.
- **No `data/overrides.json`.** It would not be small enough to be safe. Fact ids are derived from the
  quote position, date and value, so after a re-extraction an override keyed by id would silently match
  nothing; and the main thing a forced run loses is not a deletion but facts from targeted
  re-extractions and ones today's checks reject (D21's 2018 rent), which an override could only keep by
  storing whole facts: a second fact cache with its own merge rules. Most manual removals are now
  enforced by code (zero rents, commencement from amendments, removals posing as rights, zero
  allowances), and the D03 cover-page correction is re-applied by the profiler's heuristic (checked
  offline). What remains is protected by the backup and by not running `--force`.

## Facts
- Rent is stored **per month in USD**. Annual-only tables are divided by 12 and noted. **ASK** whether
  additional rent / operating-expense estimates should count as "rent" (assumed no: base rent only).
- "Rentable area": if a document says *usable* instead, the fact is stored with the document's wording in
  the quote; the answer text says "rentable" because that is the question's term. Flagged in `note` when the
  model notices the difference.
- Premises size changes (expansion/reduction) are modelled as new total area facts with an effective date.

## Understanding the corpus
- A lease's identity is **(filer CIK, original-lease date)**, not names or addresses, because tenants and
  landlords change names and some amendments omit the address.
- A document that cannot be tied to an original lease becomes its own lease and is listed as `unlinked`
  rather than being merged by guesswork.
- Documents that are not about leasing real property (e.g. a loan agreement) are excluded from the graph.

## Citations
- A quote must appear in the cleaned text with every character in order, case-insensitive. Whitespace and
  table pipes are ignored on both sides, because HTML conversion adds and drops them. Gaps being ignored,
  the number check runs separately on the stored slice, so "24 161" and "24,16-1" never become 24161.
  OCR typos are therefore quoted as printed; the LLM is not allowed to "fix" them.
- Offsets are into the cleaned text; `CLEANER_VERSION` in the metadata guards against stale offsets.
- Some cleaned texts hold C1 control characters (U+0080–U+009F) where cp1252 punctuation was
  mis-decoded. For quote matching only, each is read as its cp1252 character (one for one), so a model
  quoting “ ” still verifies. Stored text, offsets and the stored quote are unchanged.
- **Shown text is cleaned.** Answers, `/leases`, the timeline and the document-text endpoint map those
  characters to cp1252 punctuation and drop the five undefined ones and U+FFFD. Answers are cleaned
  after their quotes are verified. So a shown quote can differ from the raw slice at its offsets.
- **Closest text** (`closest_text`, no longer in `notes`) is shown only when every asked term is
  `not_found` without a removal. It comes from original leases and amendments signed on or before the
  date used; undated documents, other documents, duplicates and each amendment's first passage (its
  cover page) are left out. An amendment whose first passage is long loses the terms in it too. It is
  a word-match search, so a passage that passes these rules can still be beside the point.
- **"The original <year> lease":** if no document of the matched lease was signed in that year and no
  date is given or written, the answer is "No document from that period is in the provided filings."
  and today is not assumed. With a date, the question is resolved as usual, because a later filing can
  state an old term; if nothing is found, that sentence replaces "do not state". The year also breaks
  a tie between two matching leases. If a document of that year **is** in the filings, nothing
  changes: without a date, today's values are given.

## Infrastructure
- **LLM**: any OpenAI-compatible endpoint, because free tiers and model names change. Extraction needs
  long inputs, so documents are windowed (14k chars, 1k overlap). Free-tier token and request limits are
  respected through a request-per-minute limiter; if a window still fails, the document is retried later.
- **Graph**: AuraDB Free by default; an in-memory adapter keeps tests and demos infrastructure-free. The
  graph is *replaced* from the cache on each load, so it can never drift from the data.
- **Deployment**: one container serving API + built UI. `data/` is committed so the deployed app does not
  need to call SEC or an LLM to start.
- **Security**: see "API access and spending". Downloads accept only `https://*.sec.gov`, on every
  redirect; `POST /documents` needs an admin token; `doc_id` is validated on the API; the SEC
  User-Agent comes from env and is never committed.
- **Batch eval**: a question that errors still yields a line (`status: not_found` plus an `error` field)
  so one failure never loses a run.

## Numbers and same-document disagreement
- A numeric fact is dropped (`malformed number`) when the quote's version of it is garbled (stray
  hyphens, letters or periods, e.g. `24,16-1`, `$53.445.40`), even if the model returned a clean
  value. Whitespace alone (`$31 , 413. 30`) is tolerated for the check only, when the number has a
  comma or decimal point; the stored quote is unchanged. A value absent from the quote (annual
  rent / 12, a number in words) is still allowed.
- Everything under `data/` is read and written as UTF-8, so the cache loads on any OS.
- **Dates: no tie-break inside one document.** When one document gives two different expiration (or
  commencement) dates that the resolver treats as starting on the same day, the answer is
  `conflicting` with reason `multiple_values_same_document`: every candidate is listed with its quote
  and document, and the sentence says the code cannot tell which applies on that date. Found in a
  rehearsal with a Fourth Amendment signed 2024-01-31 that states June 14, 2024 (end of the original
  term) and June 14, 2027 (end of an extension): a new expiration counts from signing, so both
  started that day, the earlier quote won, and the answer was "expired June 14, 2024" with a verified
  citation. It is now withheld as conflicting; the code still does not work out the right date (2027,
  if the extension's condition is met).
- **Other single-valued terms keep the tie-break:** different values of equal standing inside ONE
  document are not a `conflicting` answer; the quote that names the unit or label wins, then the
  earliest one, and the answer says so. This can hide a real inconsistency, including a case like the
  one above for rent or area. Different documents still give `conflicting`.
- **Why not apply the date rule to every term (rejected).** It was measured on the 18-document corpus:
  five answers of D02 would turn into conflicts for earlier dates. Tenant (2019-02-13 to 2020-09-22),
  landlord and premises address (same dates) differ only in spelling or in how the party is
  described. The other two are D02's contradictory cached values:
  - **monthly base rent $31,413.30 vs $31,413.20, 2019-04-15 to 2020-04-14** (basic provisions
    against the rent table);
  - **rentable area 24,164 vs 24,161, 2019-02-13 to 2021-06-23.** 24,161 comes from the garbled
    "24,16-1"; today's number check would reject it, but the cached fact predates it.

  Today these answer $31,413.30 and 24,164, with a note. Applying the rule to all but the three text
  terms would still have turned the rent and area into conflicts, so it was rejected too.
- **The change report warns for every single-valued term** when the added document gives two values
  from the same date, using the date the resolver treats each as starting (for an expiration the
  signing date, not the later start the document states). For terms that keep the tie-break the
  warning says an answer may still pick one. On the present corpus only D02 is warned about.

## Answer wording
- **Each answer about a lease opens with "For <tenant> at <premises>:"**, as the latest lease document
  signed by the as-of date names them (before the first one, the earliest). So 1999 names Nonvolatile
  Electronics at Unit 4, and 2009 names NVE Corporation. These come from the document profiles: they
  identify the lease and are **not cited facts**. Entity descriptions ("a Delaware corporation") and
  suite lists in brackets are left out of this label. Values and citations are unaffected.
- Counts print without decimals, money with separators and two decimals, areas with separators and
  "sq ft". Several terms are numbered with their document ids. Only a value that is its cited quote is
  shown in quotation marks, and no punctuation is added inside them. Extraction scanning errors and
  odd spacing inside quotes are shown as stored.
- **An expired term is the main sentence:** "The lease expired on D (its term has ended)." when the
  expiration date is before the as-of date (the as-of date itself still counts as running). It does
  not repeat the as-of date, also when that date came from an amendment phrase; the notes state it.
- **`assumed_today`** holds today's date only when it was used because no date was passed and the
  question names no time; it is set exactly when the "used today's date" note is added, and the UI
  shows a banner from it. `as_of_date` still echoes only the date that was passed in. Like `reason`,
  it is an extra field in `/ask` and batch output.
- **`reason` says why an answer is `not_found`:** `not_found`, `removed_term`, `needs_date`,
  `multiple_companies` or `error` (otherwise null). The UI labels the answer from it. It is an extra
  field in `/ask` and batch output; check it against any fixed output schema.
- **The deterministic draft is the default answer.** LLM rephrasing is opt-in (`LLM_POLISH=true`).
- A rephrasing is used only if every number, date, money amount, spelled number and capitalised word in
  it appears in the draft or the cited quotes (dates compared as dates; it may drop a year or day but
  not change one), and every number, date, amount and capitalised word of the draft is still there. A
  short list of sentence-starting function words is exempt; negations are not. The user's question is
  not sent to this call.
- **This compares words, not meaning.** "the rent was not $11,571.08", a swap between names that both
  appear in the evidence, "and all rent has been waived" (no number, no capital), or a cited value
  used wrongly ("this ends January 1, 2009" where a quoted rent row starts then) would pass. That is
  why it is off by default. Rejections are silent: the draft is returned.

## Renewal option values
- A `renewal_option` value is its verified quote (line breaks collapsed, cp1252 punctuation restored),
  not the model's summary. Code cannot check that a summary is supported: cached summaries added notice
  deadlines and conditions (D01, D11), "personal to the original lessee" (D02) and "The Fifth Amendment"
  (D03). Cost: answers are longer, quote scanning errors show, and terms outside the quote (D01's notice
  deadline) are not reported. Cached values were rewritten the same way; ids and quotes are unchanged.

## Deletions and replacements
- Only for renewal options, termination rights, expansion options and improvement allowances. The model
  proposes `add` (default), `delete` or `replace_all`. Code rejects `delete`/`replace_all` unless the
  stored quote says "deleted", "replaced", "hereby terminated", "in its/their entirety", "no further
  force" or declares something "null and void" ("shall be null and void if" does not count).
  A `replace_all` that only voids is rejected, and an allowance of 0 is never stored.
- The resolver ends every fact of that type from EARLIER documents of the same lease, from the removing
  document's effective date (its signing date if it states none). Facts from the same and later
  documents stand. A delete is never returned as a value; if nothing is left, the answer says which
  document removed the term and cites it, and a note records every removal in force. Cover pages
  remove nothing. A removal takes the document's date, not a date proposed by the model.
- Limits: the whole type is ended, even if the clause removes only one of several options or rights.
  The check proves the quote contains removal wording, not that it refers to that type: a sentence such
  as "a broker may not be replaced" or a conditional "deemed terminated and of no further force" would
  pass if the model labelled it a removal. Every removal fact should be reviewed by a person.

## Removed rights
- A renewal/termination/expansion "right" is rejected if it declares a removal (deleted, rescinded, no
  further force, "hereby terminated", "is rendered null and void"). "May be terminated" and "shall be
  null and void if ..." are conditions of a live right and are kept. This is wording-based: other
  phrasings can slip through, and a condition written "is null and void if" is wrongly rejected.

## Manual data corrections
- Removed cached fact `D13-a117c1107c` (`renewal_option`) from `data/facts/D13.json`. Its quote says the
  option granted under the First Amendment "is hereby rendered null and void" and that the tenant has no
  options to extend: a removal stored as a right. It was later re-extracted as a `delete` fact (see
  "Deletions and replacements"), so the answer now says D13 removed the option.
- Removed cached fact `D11-4e3694a900` (`commencement_date` = 2024-04-15) from `data/facts/D11.json`.
  It is the "Extension Term Commencement Date" of the Third Amendment, not the start of the lease
  (D02: April 15, 2019), and it replaced that date in answers from 2024-04-15.
- Removed cached fact `D20-6a34feab38` (`commencement_date` = 2009-01-01) from `data/facts/D20.json`:
  the start of the Third Amendment's 7-year "Extended Term". NVE's lease began November 1, 1998 (D18).
- Removed cached fact `D08-5ba6c0dfe6` (`commencement_date` = 2026-04-01) from `data/facts/D08.json`:
  the start of the Sixth Amendment's extension of the term.

## Commencement date
- `commencement_date` is the first start of the lease term. Code accepts it only from a document
  profiled as the original lease, because in an amendment "commencing on X" starts an extension or
  amendment term, and the quote does not always say so. Cost: an amendment that recites the original
  start (useful when the original lease is missing) is ignored too. QuickLogic's 1996 original lease
  is not in the corpus, so that lease can have no commencement date: the answer is `not_found`, even
  if a later amendment recites it. We prefer no answer to presenting an extension start as the start.

## D21 rent is deliberately not re-extracted
- D21 (QuickLogic Fifth Amendment) prints its 2018 rent as `$53.445.40`. The cached fact (53,445.40)
  predates the number check, which would reject it today.
- `reextract` replaces all cached facts of a type with the ones that verify. If D21's other rent rows
  verified and this one did not, the 2018 fact would be dropped, and the 2018-06-01 answer would fall
  back to D07's 66,604, the rent before D21 reduced the premises (checked by removing the fact in a
  simulation). So D21 rent is not re-extracted. Avoid `process --force`, which would redo it (it backs
  `data/` up first, but restores nothing by itself).

## Lease overview and the UI
- **`GET /leases/{id}/current`** (read only, no model) gives rent, area and expiration as of the
  server's today. It calls the same resolver as `/ask`, so the UI holds no as-of rules, and returns a
  value only with a quote that verifies. After the latest expiration it sets `term_ended`: other
  terms can still have a value (the resolver does not end them), and the UI says they are not in force.
- The timeline now returns `duplicate_of`, so that a repeated filing is not counted as an amendment.
- "Original lease missing" means that no document of the lease has the type `original_lease`.
- Lease titles, the city and the merging of party spellings are display rules in
  `frontend/src/leases.ts`; they change no data. The city is read from the first premises wording.
- The conversation is held in the page's memory only: reloading clears it. Each question is sent on
  its own, with no memory of earlier ones. The date box keeps its value between questions.

## HTML parser
- **The cleaner stays on lxml** (a declared dependency). Switching to the built-in `html.parser` was
  tried on every raw filing in `data/` (read only): lxml reproduces all 21 stored texts,
  `html.parser` only 5 (the 3 plain-text ones and 2 of 18 HTML ones). It reads numeric references
  such as `&#147;` differently and drops a repeated header line, which moves every later citation
  offset. Changing parser would need a new `CLEANER_VERSION` and re-extraction. It is not a fallback.
- **The one-off `bs4.FeatureNotFound` in the tests** was Windows Smart App Control (enforced on the
  development machine) blocking `lxml\_elementpath...pyd` for `python.exe`: Code Integrity events
  3033/3077 at 2026-11-29 12:46:37, during that run. bs4 silently omits a parser whose import fails.
  The cleaner now raises the real reason. **The block itself cannot be prevented in this code**; why
  it happened that once and not on later runs was not established.

## Status, ingest and batch
- **Documents added at run time need a persistent volume** at `data/` on a host. Without one, a
  restarted container loses the added files while Aura keeps the graph. Answers that cite a lost file
  are withheld, and every further graph load is refused until the files are restored (see
  Unverifiable sources).
- **`last_updated`** is written to `data/state.json` after the graph accepts a load; without the file,
  the newest `fetched_at`. It is runtime state of one machine, so git ignores it. The memory backend
  loads at every start, so there the time moves at each restart. A server does not see loads made by
  another machine into the same Aura database.
- **An address already added** (exact text match) returns its id. If it was fully read, nothing is
  downloaded, read or loaded; otherwise the job reads it. Rejected proposals are kept in memory only,
  so a report says "not recorded" for a document this process did not extract.
- **Conflicts in the change report:** per term the document states, the resolver runs with and without
  that document on the date it takes effect (its effective date; not before its signing, as it is
  unknown until then; later if its facts of that term start later). Listed: a conflicting result, or a
  value that differs from what there was. A first value is an addition, not listed. **Later periods
  (for example later rent steps) are checked for conflicts only.** Values are compared as written, so
  a new spelling of a name or address counts as changed, and so does one more option or allowance.
  "Existing lease" means the other cached documents already formed it.
- **One processing run reads every unread document**, so adding one filing can also read others that
  failed before, at their cost.
- **Failures are told in plain words** without the provider's reply text, since job states are open.
- **Batch format:** the assignment brief is not in the repository, so its output format is **unknown
  and unverified**. Chosen by the user: keep the `eval` shape (a `/ask` reply per line), defined in
  `eval/batch.py: to_jsonl` only.
- **A bad `as_of_date` is a row error** in the CLI too (what is readable: see Question understanding). Before, `leaseintel eval` read it as "no date"
  and answered for today, and rows sharing a `question_id` overwrote each other. All three column
  names are now required, so that a misspelt date column cannot silently mean today.
- **`POST /batch`** takes the CSV as the request body, which needs no upload library; requiring
  `text/csv` makes browsers preflight it, so other sites cannot post. It needs no token, like `/ask`,
  and has its own limit (2 files a minute): counted per question it could never fit in `/ask`'s 30,
  and counted as one question it would avoid it. So one address can ask up to 100 more questions a
  minute this way; the LLM budget and call cap still apply.

## Unverifiable sources
- **A cited quote that cannot be verified withholds the whole answer:** `not_found` with `reason`
  `source_unavailable`, no values, headline, sources or listed facts, and a note naming the document.
  This covers a missing or unreadable text file and a quote that is not in the text, for answered,
  conflicting and removed-term answers. The sentence, headline and values are built together, so one
  failed citation withholds the others too. Resolver notes are dropped, as they can repeat values.
  Before, the citation was removed and the answer stayed `answered`. A superseded fact is not cited:
  one that fails is only left out of the list. Closest-text search skips unreadable documents.
- **A graph load is all or nothing.** If any lease document's text file is missing or unreadable,
  `sync_graph` raises before it writes: the existing graph is not touched (for Neo4j no write
  transaction is opened, so nothing is deleted; the load itself is still one transaction), and
  `last_updated` does not move. It names every such document. `sync-graph`, `process`, `add` and `eval`
  exit with code 1; an ingest job fails with the same message.
- **Why not load the rest:** the resolver cannot know that a document's terms are absent, so older
  terms would win. An earlier version of this rule skipped only the missing document's facts: on a
  copy of `data/` without D20's text, NVE's 2009 expiration then read `answered` December 31, 2008
  from D05, with a verified quote (the true answer is December 31, 2015).
- **Which documents count:** the lease documents of the cache (copies included) **and those already
  in the graph**. A host that loses an added filing loses its profile, facts and text together, so
  the cache alone would look complete and the load would delete the filing from Aura. Files that are
  not leases need no text. Consequence: there is no way to remove a document from a loaded Neo4j graph
  by deleting its files; its text must stay, or the graph must be cleared by hand first.
- **`process` checks first**, before any model request or backup. An added filing is downloaded and
  saved before that check, and is read on a later try.
- **Server start:** with the memory backend the server does not start (it logs `NOT STARTING.` and the
  documents; Uvicorn exits with code 3). We chose this over a degraded server, which would need every
  route to refuse. With Neo4j, start-up loads nothing: the server runs on the existing graph, and
  answers citing a missing text are withheld.
- **Limit:** only the text files are checked. A lost or damaged facts file of a document whose text
  is present, or text altered after extraction, does not stop a load; an altered text is caught when
  an answer cites it.

## Known limitations
- Extraction quality depends on the free model used; quotes are verified but *values* are only as good as
  the model's reading. Use `leaseintel eval` on the sample questions after any model change.
- Scanned documents with heavy OCR damage may lose facts (dropped when the quote cannot be matched).
- Option-year rent formulas ("fair market rent") are stored as text rights, not resolved to numbers.

### Answers that can mislead
- **Rent waivers and abatements are not modelled.** No fact type records that rent is waived, reduced
  or deferred. D11's rent-free months (for example 2025-03-15 to 2025-04-14) answer `not_found`: the
  sentence says no amount is stated and that the lease may waive or abate rent, but not that it does,
  nor for which dates or on what condition. D02's waived periods (9/15/19-10/14/19 and
  9/15/20-10/14/20, if no default) are worse: the answer is the full scheduled rent with no warning.
  D06's reduced rate for unused sublease space is not shown either. The full feature would need an
  abatement fact type (period, amount or fraction, conditions such as "no default", and whether other
  charges still apply), a verified quote for each, and resolver rules combining it with the schedule.
- **(b) Conditional extensions are not modelled.** An extension that applies only if a condition is
  met is stored as an ordinary expiration date. D11's applies only if the landlord does not use its
  right to terminate, tied to remedial work due by January 31, 2024. The right is stored as a
  `termination_right`, but the expiration answer (2027-04-14) does not mention the condition. The
  rehearsed Fourth Amendment moves that deadline and conditions its new extension the same way.
- **(a) A replaced rent schedule still applies, and gaps fall back to old rent.** An amendment that
  replaces a rent schedule does not stop the older rows applying, and rent-free ($0) rows are not
  stored. Seen when rehearsing the Fourth Amendment (added as D22), which replaces D11's schedule:
  rent was wrong on 183 of the 1,231 days from its signing to June 14, 2027, all answered from D11
  with a verified quote. D11's rows won where they start later than D22's (2024-04-15 to 2024-06-14
  answered $30,205.00, not $35,382.24; April 15 to May 14 of 2025 and 2026 answered the next year's
  rent), and filled D22's rent-free months of 2025 and 2026 (May 15 to June 14). **Not fixed.**
  A test records the behaviour (`test_known_limitation_a_replaced_rent_schedule_still_applies`).
- **D02 contradicts itself:** monthly base rent is $31,413.30 in the basic provisions and $31,413.20 in
  the rent table, and its cached area is both 24,164 and 24,161 (see Numbers and same-document
  disagreement). The answers use .30 and 24,164 and note that the document states more than one value.
- **Past allowances all appear current.** Allowances are multi-valued and rarely given an end date: NVE
  on 2026-06-01 returns five (D09, D05, D20, D01, D08), including ones tied to past work deadlines.
- **Repeated option.** D11's new five-year renewal option is returned twice, once from the main text
  and once from Exhibit A.
- **D01's option may be stale.** Its Fourth Extended Term option is still returned after D08 extends
  the term; whether D08 supersedes it has not been checked.

### Adding and removing filings
- **(c) There is no command to remove a document.** Removing one means deleting that document's five
  files under `data/` (`raw/`, `text/`, `meta/`, `profiles/` and `facts/`, each named by its id) and
  restarting. With the memory graph the restart rebuilds it without the document. **With Neo4j the
  load is rejected while the text is missing**, because the graph still holds the document, so the
  graph has to be cleared first (by hand; there is no command for that either) and then loaded again
  with `sync-graph`. Until then, answers that cite the document are withheld.
- **(d) Live ingestion was rehearsed once, with SEC, Gemini and the in-memory graph, not Neo4j.** On a
  copy of `data/`: one new filing took 2 model requests and 8.3 s; deleting its five files and
  restarting gave back the earlier counts and the two baseline answers unchanged. That the Neo4j
  load is rejected in that state was shown with an in-memory stand-in for a graph that persists.

### Missing facts
- **The original 1996 QuickLogic lease is not in the corpus.** Answers before 2002 are `not_found`, as
  are the commencement date and the security deposit. D06 recites an earlier expiration of
  November 30, 2003, which is not cached.
- **D13 removes an option granted by the First Amendment (D06), but no D06 renewal fact is cached**, so
  a date before the removal (2007-01-01) answers `not_found`.
- **D05 area:** its text states about 21,362 square feet of usable area; the model returned nothing.
- **D16 area:** rejected, because the model's quote said "premise" where the document says "premises".
- **D08 renewal option:** rejected. One quote used "..."; another dropped the word "not" from "shall
  not be less than".
- The original extraction did not save rejected proposals. The two quote-matching bugs fixed later
  (cp1252 control characters, spacing) may have lost facts in documents that were not re-extracted.

### Verification gaps
- **Number check.** A fragment of a spaced number passes (31 from `$31 , 413. 30`), as does a quote
  cut off inside a number (1 from `$100`). A value absent from its quote is allowed (annual rent / 12,
  numbers in words). Three cached values predate the check and would be rejected today: D02 area 24,161
  (`24,16-1`; answers use 24,164), D18 rent 8,790 (`$ 8.790.00`) and D21 rent 53,445.40.
- **Removed-right wording.** The filter for removals posing as rights, and the check on `delete` /
  `replace_all`, recognise only the phrases listed above. Other wording can slip through or be rejected.
- **Deletions remove all earlier terms of that type** in the lease, even when the clause removes one.
- **D04's lender consent is unverified**, which affects its expiration, rent and the deletion of the
  Third Amendment's termination right.
- **`replace_all` has not been seen from a live model.** It is covered only by tests with made-up output.
- **Summaries.** Except renewal options and deletions, option and right values are model summaries:
  the quote is verified, but not every detail of the summary.
- **Quote matching ignores gaps**, so it does not enforce word boundaries.
- The timeline screen does not label `delete` entries; their text shows the removal.

### Open after fix groups A-F
Details and line numbers are in section 11 of docs/AUDIT_REPORT.md.
- **LLM client and extraction:** F02 (`Retry-After`), F03 (reply without text) and F04 (one malformed
  field ending a run) were fixed after these rounds, with offline tests; the audit report still lists
  them as open. The EDGAR fetcher still ignores `Retry-After`.
- **Resolver and answers:** after a lease ends only the expiration answer says so (F13); terms other
  than rent still say "do not state" for dates outside the documents (F14, rest); the repeated D11
  option and scanning errors inside quotes show in answers (F30, rest).
- **Questions:** a time named by an ordinary noun can be missed, and some clause questions in the
  past tense get a date warning (F29, rest); plurals such as "improvement allowances" or "security deposits"
  are now recognised (F31 fixed), but matching is a fixed word list; a question naming both rent and
  a security deposit is answered for the deposit only (F32);
  "landlord" still adds a requested term (F10, rest); a misspelt second company, two premises, or one
  company's two leases without a model are not recognised as ambiguous (F11, rest).
- **User interface:** the redesigned screens have not been checked in a browser by the assistant,
  and there is no UI test suite. The About tab repeats a shortened copy of these limitations
  (`frontend/src/AboutPage.tsx`), which must be updated with them.
- **Security and operations:** no user login; `question_id` and the job list are unbounded (F18); error
  text reaches clients (F19); `check-config` prints the SEC contact (F21); the configured `neo4j+ssc`
  does not verify the certificate (F22); no Python lock file or non-root user in the image (F24; a
  `.dockerignore` was added later); a new SEC
  fetcher per API ingest, so its rate limit is not global (F12, F25); no deadline on Neo4j calls
  outside `/ask` (F15).
- **Data:** `reextract` can drop verified facts of a type (F16); two leases signed the same day by one
  filer would merge (F17); `_verify` re-locates a quote by its first match (F20).
- **Tests:** the Neo4j adapter and most CLI commands have no offline test (F26, rest).

