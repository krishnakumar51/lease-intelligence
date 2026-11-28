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
- **No date given means today's date**, stated in `notes`; the `as_of_date` field stays `null`.
- If a document gives no effective date for a value, the document's own effective/signed date is used and
  the answer's `notes` say so (`effective_inferred`).
- Exercise of options (e.g. a tenant's termination right) is **not tracked**: the documents record rights,
  not whether they were used. Termination rights are reported as rights, with deadlines in their text.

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

## Infrastructure
- **LLM**: any OpenAI-compatible endpoint, because free tiers and model names change. Extraction needs
  long inputs, so documents are windowed (14k chars, 1k overlap). Free-tier token and request limits are
  respected through a request-per-minute limiter; if a window still fails, the document is retried later.
- **Graph**: AuraDB Free by default; an in-memory adapter keeps tests and demos infrastructure-free. The
  graph is *replaced* from the cache on each load, so it can never drift from the data.
- **Deployment**: one container serving API + built UI. `data/` is committed so the deployed app does not
  need to call SEC or an LLM to start.
- **Security**: `POST /documents` only accepts `https://*.sec.gov` URLs; `doc_id` is validated; the SEC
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
- Different values of equal standing inside ONE document are not a `conflicting` answer: the quote that
  names the unit or label wins, then the earliest one, and the answer says so. This can also hide a real
  internal inconsistency, hence the note. Different documents still give `conflicting`.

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
  documents stand. A delete is never an answer; a note says which document removed terms. Cover pages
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
  simulation). So D21 rent is not re-extracted. Do not run `process --force`, which would redo it.

## Known limitations
- Extraction quality depends on the free model used; quotes are verified but *values* are only as good as
  the model's reading. Use `leaseintel eval` on the sample questions after any model change.
- Scanned documents with heavy OCR damage may lose facts (dropped when the quote cannot be matched).
- Option-year rent formulas ("fair market rent") are stored as text rights, not resolved to numbers.

### Answers that can mislead
- **Waived rent.** In D11's rent-free months (for example 2025-03-15 to 2025-04-14) the rent is
  `not_found`, with no explanation. D02's waived periods (9/15/19-10/14/19 and 9/15/20-10/14/20, if no
  default) are not modelled: the answer is the full scheduled rent. D06's reduced rate for unused
  sublease space is not modelled either.
- **D11's extension is conditional.** It applies only if the landlord does not use its right to
  terminate, tied to remedial work due by January 31, 2024. The right is stored as a
  `termination_right`, but the expiration answer (2027-04-14) does not mention the condition.
- **D02 contradicts itself:** monthly base rent is $31,413.30 in the basic provisions and $31,413.20 in
  the rent table. The answer uses .30 and notes that the document states more than one value.
- **Past allowances all appear current.** Allowances are multi-valued and rarely given an end date: NVE
  on 2026-06-01 returns five (D09, D05, D20, D01, D08), including ones tied to past work deadlines.
- **Repeated option.** D11's new five-year renewal option is returned twice, once from the main text
  and once from Exhibit A.
- **D01's option may be stale.** Its Fourth Extended Term option is still returned after D08 extends
  the term; whether D08 supersedes it has not been checked.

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

