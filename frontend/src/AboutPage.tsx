const LINES = [
  "Answers questions about commercial leases filed with the SEC, from each lease and its amendments.",
  "“As of” means what the lease said on one date: later-signed documents are ignored, and a later change replaces an earlier term once it applies. With no date, today is used and the answer says so.",
  "Three leases: NVE in Eden Prairie (1998), QuickLogic in Sunnyvale (1996) and QuickLogic in San Jose (2019).",
  "The shipped data holds 21 filings: 18 belong to these leases, including one repeated copy and one 8-K report. The other 3 are not lease documents.",
  "A language model reads the filings and proposes facts. A fact is kept only if its quote is found in the filing's text.",
  "Code, not the model, decides which fact was in force on a date.",
  "Every answer that states a value cites a verified quote. The opening that names the tenant and premises is not a cited fact, and a verified quote does not prove the value was read correctly.",
];

// Shortened from "Known limitations" in DECISIONS.md; keep the two in step.
const LIMITATIONS = [
  "Values are only as good as the model's reading. Some facts are known to be missing (for example the D05 and D16 areas and the D08 renewal option), and scanned pages can lose more.",
  "Rent waivers and abatements are not modelled. For San Jose, a waived month can show the full scheduled rent, or only that no amount is stated.",
  "Conditions on an extension are not modelled: the San Jose extension in D11 is conditional, and the expiration answer does not say so.",
  "An amendment that replaces a rent schedule does not stop the older rents applying, and rent-free months are not stored, so an older rent can be shown for them.",
  "There is no command to remove an added document.",
  "The original 1996 QuickLogic lease is not in the filings. With no document signed before 2002, answers for earlier dates are not found; so are its commencement date and security deposit.",
  "Old allowances can all appear current, D11's renewal option is listed twice, and D01's option may be out of date.",
  "After a lease ends, only the expiration answer says that it has ended.",
  "Questions are read by fixed word rules. A time they cannot turn into a date is answered for today with a warning, and some wordings are missed altogether, so check the “as of” date on each answer.",
  "A month or a year in a question is read as its first day, which can differ from what you meant; the answer says so.",
  "If the original lease of the year you name is on file, a question without a date still gets today's values.",
  "There is no user login.",
];

export function AboutPage() {
  return (
    <>
      <h1>About</h1>
      <section className="card prose">
        {LINES.map((line) => (
          <p key={line}>{line}</p>
        ))}
      </section>
      <section className="card prose">
        <h2>Known limitations</h2>
        <ul>
          {LIMITATIONS.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </section>
    </>
  );
}
