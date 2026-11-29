import { useRef, useState } from "react";
import { api, ChangeReport, Difference, Job, SaidValue } from "./api";
import { finished, followJob, stateText, tokenProblem } from "./ingest";

const words = (text: string) => text.replaceAll("_", " ");

const ACTION_LABEL: Record<string, string> = {
  delete: "removes earlier terms",
  replace_all: "replaces earlier terms",
};

const sleep = (ms: number) => new Promise<void>((done) => setTimeout(done, ms));

/** Held by App, so that a running job survives a change of tab. */
export function useIngest(onFinished: () => void) {
  const [url, setUrl] = useState("");
  const [token, setToken] = useState(""); // in memory only: never saved, never logged
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const run = useRef(0);

  async function follow(start: () => Promise<Job>) {
    const mine = ++run.current;
    const cancelled = () => run.current !== mine;
    setBusy(true);
    setError("");
    try {
      const first = await start();
      if (cancelled()) return;
      setJob(first);
      await followJob(first, { fetchJob: api.job, onUpdate: setJob, wait: sleep, cancelled });
      if (!cancelled()) onFinished();
    } catch (err) {
      if (!cancelled()) setError((err as Error).message);
    } finally {
      if (!cancelled()) setBusy(false);
    }
  }

  function submit() {
    const problem = !url.trim() ? "Enter the address of a filing." : tokenProblem(token.trim());
    if (problem) {
      setError(problem);
      return;
    }
    setJob(null);
    void follow(() => api.addDocument(url.trim(), token.trim()));
  }

  // after losing contact: ask about the same job again, without adding anything
  function checkAgain() {
    if (job) void follow(() => api.job(job.id));
  }

  return { url, setUrl, token, setToken, job, error, busy, submit, checkAgain };
}

export type Ingest = ReturnType<typeof useIngest>;

export function Progress({ job }: { job: Job }) {
  const reached = job.state === "done" ? 2 : job.step === "reading" ? 1 : 0;
  // a failed job does not say its step: a saved filing means the download had worked
  const stoppedAt = job.state === "failed" ? (job.doc_id ? 1 : 0) : -1;
  return (
    <>
      <p role="status">
        <strong>{stateText(job)}</strong>
        {job.doc_id ? ` · ${job.doc_id}` : ""}
      </p>
      <ol className="steps" aria-label="Progress">
        {["Download", "Read and load", "Report"].map((name, i) => {
          let state = "";
          if (stoppedAt >= 0) state = i < stoppedAt ? "done" : i === stoppedAt ? "stopped" : "";
          else if (job.state === "done") state = "done";
          else if (job.state === "running") state = i < reached ? "done" : i === reached ? "now" : "";
          return (
            <li key={name} className={state}>
              {name}
            </li>
          );
        })}
      </ol>
      {job.detail && (
        <p className={job.state === "failed" ? "error" : "muted"} role={job.state === "failed" ? "alert" : undefined}>
          {job.detail}
        </p>
      )}
    </>
  );
}

function said(values: SaidValue[], status: string): string {
  if (values.length === 0) return status === "not_found" ? "no value" : status;
  return values.map((v) => `${v.value} (${v.doc_id})`).join("; ");
}

function DifferenceItem({ d }: { d: Difference }) {
  return (
    <li>
      <strong>
        {d.kind === "conflicting" ? "Conflicting" : "Changed value"}: {words(d.type)} as of {d.as_of}
      </strong>
      <span>Without this document: {said(d.before, d.before_status)}</span>
      <span>With it: {said(d.after, d.after_status)}</span>
    </li>
  );
}

export function Conflicts({ report }: { report: ChangeReport }) {
  if (report.conflicts.length > 0) {
    return (
      <>
        <h3>Conflicts and changed values: {report.conflicts.length}</h3>
        <ul className="differences">
          {report.conflicts.map((d, i) => (
            <DifferenceItem key={i} d={d} />
          ))}
        </ul>
      </>
    );
  }
  // "none" only after a check, or when there was nothing at all to check
  const unchecked = report.checked.length === 0 && report.added.length > 0;
  return (
    <>
      <h3>Conflicts: {unchecked ? "not checked" : "none"}</h3>
      <p className="muted">
        {report.checked.length > 0
          ? `Checked: ${report.checked.map((c) => `${words(c.type)} as of ${c.as_of}`).join("; ")}.`
          : unchecked
            ? "The facts have no date to check them at."
            : "The document added no facts to check."}
      </p>
    </>
  );
}

export function ChangeReportView({ report }: { report: ChangeReport }) {
  const place = report.lease;
  return (
    <section className="card" aria-label="Change report">
      <h2>Change report: {report.doc_id}</h2>
      <dl className="facts">
        <dt>Type</dt>
        <dd>{words(report.doc_type)}</dd>
        <dt>Title</dt>
        <dd>{report.title || "Not read"}</dd>
        <dt>Signed · effective</dt>
        <dd>
          {report.signed_date ?? "?"} · {report.effective_date ?? "not stated"}
        </dd>
        <dt>Lease</dt>
        <dd>
          {place ? (
            <>
              {place.is_new ? "New lease " : "Existing lease "}
              <a href={`#/leases/${encodeURIComponent(place.lease_id)}`}>{place.lease_id}</a>
              {place.linked ? "" : " (not linked)"} · document {place.position} of {place.chain.length}
            </>
          ) : (
            "None"
          )}
        </dd>
      </dl>
      {place && (
        <ol className="chain" aria-label="Documents of the lease, in order">
          {place.chain.map((d) => (
            <li key={d.doc_id} className={d.doc_id === report.doc_id ? "this" : undefined}>
              {d.doc_id} · {words(d.doc_type)} · signed {d.signed_date ?? "?"}
              {d.doc_id === report.doc_id ? " (this document)" : ""}
            </li>
          ))}
        </ol>
      )}
      {report.warnings.map((w) => (
        <p key={w} className="warning" role="alert">
          {w}
        </p>
      ))}
      {report.notes.map((n) => (
        <p key={n} className="warning" role="note">
          {n}
        </p>
      ))}

      <h3>Facts added</h3>
      {report.added.length === 0 && <p className="muted">None.</p>}
      {report.added.map((group) => (
        <details key={group.type}>
          <summary>
            {words(group.type)}: {group.facts.length}
          </summary>
          <div className="scroll tall">
            <table>
              <thead>
                <tr><th>Value</th><th>From</th><th>To</th><th>Quote</th></tr>
              </thead>
              <tbody>
                {group.facts.map((f, i) => (
                  <tr key={i}>
                    <td className="value">
                      {String(f.value)}
                      {ACTION_LABEL[f.action] && <em> ({ACTION_LABEL[f.action]})</em>}
                    </td>
                    <td className="date">{f.effective_from ?? "—"}</td>
                    <td className="date">{f.effective_to ?? "—"}</td>
                    <td className="quote">{f.quote}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ))}

      <h3>Facts rejected{report.rejected ? `: ${report.rejected.length}` : ""}</h3>
      {report.rejected === null && (
        <p className="muted">
          Not recorded: rejected proposals are kept only while the server that read the document runs.
        </p>
      )}
      {report.rejected?.length === 0 && <p className="muted">None.</p>}
      {report.rejected && report.rejected.length > 0 && (
        <>
          <p className="muted">These are the model's proposals that were not accepted. They are not facts.</p>
          <div className="scroll tall">
            <table>
              <thead>
                <tr><th>Term</th><th>Why rejected</th><th>Proposed value</th><th>Proposed quote</th></tr>
              </thead>
              <tbody>
                {report.rejected.map((r, i) => (
                  <tr key={i}>
                    <td>{words(r.type) || "—"}</td>
                    <td className="value">{r.reason}</td>
                    <td className="value">{r.value || "—"}</td>
                    <td className="quote">{r.quote || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <Conflicts report={report} />
    </section>
  );
}

export function IngestPage({ ingest }: { ingest: Ingest }) {
  const { job, busy, error } = ingest;
  const lost = Boolean(error) && job !== null && !finished(job) && !busy;
  return (
    <>
      <h1>Add a filing</h1>
      <form
        className="card form"
        noValidate
        autoComplete="off"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy) ingest.submit();
        }}
      >
        <label>
          Filing address (https://…sec.gov/…)
          <input
            type="url"
            value={ingest.url}
            onChange={(e) => ingest.setUrl(e.target.value)}
            placeholder="https://www.sec.gov/Archives/edgar/data/…"
            spellCheck={false}
          />
        </label>
        <label>
          Admin token
          <input
            type="password"
            value={ingest.token}
            onChange={(e) => ingest.setToken(e.target.value)}
            autoComplete="off"
            spellCheck={false}
          />
        </label>
        <p className="muted">
          The token is kept in this page's memory only; reloading forgets it. If your browser offers
          to save it, decline. Reading a new filing uses the language model.
        </p>
        <button type="submit" disabled={busy}>
          {busy ? "Working…" : "Add filing"}
        </button>
      </form>

      {error && (
        <div className="card" role="alert">
          <p className="error">{error}</p>
          {lost && (
            <button type="button" onClick={ingest.checkAgain}>
              Check again
            </button>
          )}
        </div>
      )}
      {busy && !job && <p className="muted" role="status">Sending…</p>}
      {job && (
        <section className="card" aria-label="Job">
          <Progress job={job} />
        </section>
      )}
      {job?.report && <ChangeReportView report={job.report} />}
    </>
  );
}
