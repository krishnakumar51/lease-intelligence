import { useEffect, useState } from "react";
import { api, Answer, Lease, Source, TextSlice, TimelineEntry } from "./api";

const STATUS_LABEL: Record<Answer["status"], string> = {
  answered: "Answered",
  not_found: "Not in the documents",
  conflicting: "Documents conflict",
};

function CitationViewer({ slice, onClose }: { slice: TextSlice; onClose: () => void }) {
  return (
    <div className="panel viewer" role="dialog" aria-label={`Source text from ${slice.doc_id}`}>
      <div className="row">
        <strong>Source: {slice.doc_id}</strong>
        {slice.url && (
          <a href={slice.url} target="_blank" rel="noreferrer">
            open original filing
          </a>
        )}
        <button onClick={onClose}>Close</button>
      </div>
      <pre>
        {slice.before}
        <mark>{slice.match}</mark>
        {slice.after}
      </pre>
    </div>
  );
}

function Citations({ sources, onOpen }: { sources: Source[]; onOpen: (s: Source) => void }) {
  if (sources.length === 0) return null;
  return (
    <ul className="citations">
      {sources.map((s, i) => (
        <li key={`${s.doc_id}-${s.char_start}-${i}`}>
          <button className="link" onClick={() => onOpen(s)}>
            {s.doc_id}
            {s.location ? ` · ${s.location}` : ""}
          </button>
          <blockquote>{s.quote}</blockquote>
        </li>
      ))}
    </ul>
  );
}

function Timeline({ leases }: { leases: Lease[] }) {
  const [leaseId, setLeaseId] = useState<string>("");
  const [entries, setEntries] = useState<TimelineEntry[]>([]);
  const [error, setError] = useState<string>("");

  useEffect(() => {
    if (!leaseId && leases.length > 0) setLeaseId(leases[0].id);
  }, [leases, leaseId]);

  useEffect(() => {
    if (!leaseId) return;
    setError("");
    api.timeline(leaseId).then(setEntries).catch((e: Error) => setError(e.message));
  }, [leaseId]);

  return (
    <section className="panel">
      <h2>Lease timeline</h2>
      <select value={leaseId} onChange={(e) => setLeaseId(e.target.value)} aria-label="Lease">
        {leases.map((l) => (
          <option key={l.id} value={l.id}>
            {l.tenant_names.join(" / ") || l.id} — {l.premises_text || "premises unknown"}
          </option>
        ))}
      </select>
      {error && <p className="error">{error}</p>}
      <ol className="timeline">
        {entries.map((e) => (
          <li key={e.doc_id}>
            <div className="row">
              <strong>{e.title || e.doc_id}</strong>
              <span className="tag">{e.doc_type.replace("_", " ")}</span>
              <span className="muted">
                signed {e.signed_date ?? "?"}
                {e.effective_date ? ` · effective ${e.effective_date}` : ""}
              </span>
            </div>
            {e.summary && <p>{e.summary}</p>}
            {e.changes.length > 0 && (
              <table>
                <thead>
                  <tr><th>Term</th><th>Value</th><th>From</th><th>To</th></tr>
                </thead>
                <tbody>
                  {e.changes.map((c, i) => (
                    <tr key={i} title={c.quote}>
                      <td>{c.type.replaceAll("_", " ")}</td>
                      <td>{String(c.value)}</td>
                      <td>{c.effective_from ?? "—"}</td>
                      <td>{c.effective_to ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

export default function App() {
  const [question, setQuestion] = useState("");
  const [asOf, setAsOf] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [slice, setSlice] = useState<TextSlice | null>(null);
  const [leases, setLeases] = useState<Lease[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api.leases().then(setLeases).catch((e: Error) => setError(e.message));
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setSlice(null);
    try {
      setAnswer(await api.ask(question, asOf));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function openSource(s: Source) {
    if (s.char_start == null || s.char_end == null) return;
    try {
      setSlice(await api.text(s.doc_id, s.char_start, s.char_end));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <main>
      <h1>Lease Intelligence</h1>
      <p className="muted">Ask what a lease said on any date. Every answer cites the source text.</p>

      <form className="panel" onSubmit={submit}>
        <label>
          Question
          <textarea
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="What was NVE's monthly base rent at its Eden Prairie premises?"
            rows={2}
            required
            minLength={3}
          />
        </label>
        <label>
          As-of date (optional)
          <input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>
          {busy ? "Working…" : "Ask"}
        </button>
      </form>

      {error && <p className="error" role="alert">{error}</p>}

      {answer && (
        <section className="panel">
          <div className="row">
            <span className={`badge ${answer.status}`}>{STATUS_LABEL[answer.status]}</span>
            {answer.as_of_date && <span className="muted">as of {answer.as_of_date}</span>}
          </div>
          <p className="answer">{answer.answer}</p>
          {Object.keys(answer.values).length > 0 && <pre className="values">{JSON.stringify(answer.values, null, 2)}</pre>}
          {answer.notes && <p className="muted">{answer.notes}</p>}
          <Citations sources={answer.sources} onOpen={openSource} />
        </section>
      )}

      {slice && <CitationViewer slice={slice} onClose={() => setSlice(null)} />}
      <Timeline leases={leases} />
    </main>
  );
}
