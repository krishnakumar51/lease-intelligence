import { useRef, useState } from "react";
import { api, BatchResult, BatchRow } from "./api";

export const MAX_BYTES = 200 * 1024; // the server's limit
export const MAX_ROWS = 50;

const STATUS_LABEL = { answered: "Answered", not_found: "Not found", conflicting: "Conflicting" };

/** Held by App, so that a result survives a change of tab. */
export function useBatch() {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<BatchResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const run = useRef(0);

  function choose(chosen: File | null) {
    run.current++; // a reply for the earlier file is dropped
    setFile(chosen);
    setResult(null);
    setBusy(false);
    setError(chosen && chosen.size > MAX_BYTES ? "The file is larger than 200 KB." : "");
  }

  async function submit() {
    if (!file) {
      setError("Choose a CSV file first.");
      return;
    }
    if (file.size > MAX_BYTES) return;
    const mine = ++run.current;
    setBusy(true);
    setError("");
    setResult(null);
    try {
      let bytes: ArrayBuffer;
      try {
        bytes = await file.arrayBuffer();
      } catch {
        throw new Error("The file could not be read. If it changed on disk, choose it again.");
      }
      const answered = await api.batch(bytes);
      if (run.current === mine) setResult(answered);
    } catch (err) {
      if (run.current === mine) setError((err as Error).message);
    } finally {
      if (run.current === mine) setBusy(false);
    }
  }

  return { file, result, error, busy, choose, submit };
}

export type Batch = ReturnType<typeof useBatch>;

function download(jsonl: string) {
  const address = URL.createObjectURL(new Blob([jsonl], { type: "application/x-ndjson" }));
  const link = document.createElement("a");
  link.href = address;
  link.download = "answers.jsonl";
  link.click();
  URL.revokeObjectURL(address);
}

function dateUsed(r: BatchRow): string {
  if (r.error) return r.as_of_text || "—";
  const { assumed_today, date_warning, resolved_as_of, as_of_date, inferred_date_from } = r.answer;
  if (date_warning) return `${assumed_today} (today). ${date_warning}.`;
  if (assumed_today) return `${assumed_today} (today; none given)`;
  const day = resolved_as_of ?? as_of_date;
  if (!day) return r.as_of_text || "—";
  if (inferred_date_from) return `${day} (read from your question)`;
  return r.as_of_text && r.as_of_text !== day ? `${day} (read from “${r.as_of_text}”)` : day;
}

export function Preview({ result }: { result: BatchResult }) {
  const failed = result.rows.filter((r) => r.error).length;
  const answered = result.rows.filter((r) => r.answer.status === "answered").length;
  return (
    <section className="card" aria-label="Results">
      <div className="row">
        <h2>Preview</h2>
        <button type="button" className="push" onClick={() => download(result.jsonl)}>
          Download JSONL
        </button>
      </div>
      <p className={failed ? "warning" : "muted"} role="status">
        {result.rows.length} rows · {answered} answered · {failed} with an error
      </p>
      <div className="scroll">
        <table>
          <thead>
            <tr><th>Row</th><th>ID</th><th>Question</th><th>As of</th><th>Result</th></tr>
          </thead>
          <tbody>
            {result.rows.map((r) => (
              <tr key={r.row} className={r.error ? "bad" : undefined}>
                <td>{r.row}</td>
                <td>{r.question_id}</td>
                <td className="value">{r.question || "—"}</td>
                <td>{dateUsed(r)}</td>
                <td className="value">
                  {r.error ? (
                    <span className="error">Error: {r.error}</span>
                  ) : (
                    <>
                      <span className={`badge ${r.answer.status}`}>{STATUS_LABEL[r.answer.status]}</span>{" "}
                      {r.answer.headline && <strong>{r.answer.headline}</strong>}
                      <div className="muted">{r.answer.answer}</div>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function BatchPage({ batch }: { batch: Batch }) {
  const { file, busy, error, result } = batch;
  return (
    <>
      <h1>Batch questions</h1>
      <form
        className="card form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy) void batch.submit();
        }}
      >
        <p className="muted">
          A UTF-8 CSV whose first line is <code>question_id,question,as_of_date</code>. A date such
          as 2009-06-01, 01-06-2009 or 1 June 2009, or empty for today. At most {MAX_ROWS} questions
          and 200 KB. Quote a cell that contains a comma.
        </p>
        <label>
          CSV file
          <input
            type="file"
            accept=".csv,text/csv"
            onChange={(e) => {
              batch.choose(e.target.files?.[0] ?? null);
              e.target.value = ""; // so that the same file can be chosen again after editing it
            }}
          />
        </label>
        {file && <p className="muted">Selected: {file.name}</p>}
        <button type="submit" disabled={busy || !file}>
          {busy ? "Answering…" : "Answer questions"}
        </button>
      </form>
      {busy && <p className="muted" role="status">This can take up to a few minutes.</p>}
      {error && (
        <p className="card error" role="alert">
          {error}
        </p>
      )}
      {result && <Preview result={result} />}
    </>
  );
}
