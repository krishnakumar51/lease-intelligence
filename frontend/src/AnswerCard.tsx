import { Answer, FactRef, NotFoundReason, Source } from "./api";
import { asOfChip, bannerText } from "./labels";
import { displayText } from "./text";

const STATUS_LABEL: Record<Answer["status"], string> = {
  answered: "Answered",
  not_found: "Not found",
  conflicting: "Conflicting",
};

// "not_found" covers different things; the answer says which.
const NOT_FOUND_REASON: Record<NotFoundReason, string> = {
  not_found: "No matching lease, or no document states the term for that date.",
  removed_term: "A later document removed the term.",
  needs_date: "A date in the question can be read in two ways.",
  multiple_companies: "The question names more than one company.",
  source_unavailable: "A source quote could not be verified, so the answer was withheld.",
  multiple_values_same_document:
    "One document states more than one value, and the code cannot tell which applies on this date.",
  error: "The answer could not be completed.",
};

function reasonText(answer: Answer): string {
  if (answer.status === "answered") return "These facts were in force on the date, by the as-of rules.";
  if (answer.status === "conflicting") {
    return answer.reason
      ? NOT_FOUND_REASON[answer.reason]
      : "Documents of equal standing give different values.";
  }
  return NOT_FOUND_REASON[answer.reason ?? "not_found"];
}

// Shown only when the server says it assumed today: not for a picked date or one in the question.
export function TodayBanner({ text, onPick }: { text: string; onPick: () => void }) {
  if (!text) return null;
  return (
    <div className="banner row" role="status">
      <span>{text}</span>
      <button type="button" className="secondary" onClick={onPick}>
        Pick a date
      </button>
    </div>
  );
}

export function SourceCard({ source, onOpen }: { source: Source; onOpen: (s: Source) => void }) {
  return (
    <figure className="source">
      <blockquote>{displayText(source.quote)}</blockquote>
      <figcaption className="row">
        <strong>{source.doc_id}</strong>
        <span className="muted">
          {source.signed_date ? `signed ${source.signed_date}` : "signing date not stated"}
        </span>
        <button type="button" className="link" onClick={() => onOpen(source)}>
          show in document
        </button>
      </figcaption>
    </figure>
  );
}

function FactTable({ facts }: { facts: FactRef[] }) {
  if (facts.length === 0) return <p className="muted">None.</p>;
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr><th>Term</th><th>Value</th><th>Document</th><th>Signed</th><th>From</th><th>To</th></tr>
        </thead>
        <tbody>
          {facts.map((f, i) => (
            <tr key={i} title={f.quote}>
              <td>{f.type.replaceAll("_", " ")}</td>
              <td className="value">{String(f.value)}</td>
              <td>{f.doc_id}</td>
              <td className="date">{f.signed_date ?? "—"}</td>
              <td className="date">{f.effective_from ?? "—"}</td>
              <td className="date">{f.effective_to ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

type CardProps = { answer: Answer; onOpen: (s: Source) => void; onPickDate: () => void };

export function AnswerCard({ answer, onOpen, onPickDate }: CardProps) {
  const asOf = asOfChip(answer);
  return (
    <article className="card" aria-label="Answer">
      <TodayBanner text={bannerText(answer)} onPick={onPickDate} />
      <div className="row">
        <span className={`badge ${answer.status}`}>{STATUS_LABEL[answer.status]}</span>
        {asOf && <span className="chip">{asOf}</span>}
      </div>
      {answer.headline && <p className="headline">{answer.headline}</p>}
      <p>{answer.answer}</p>
      {answer.sources.map((s, i) => (
        <SourceCard key={`${s.doc_id}-${s.char_start}-${i}`} source={s} onOpen={onOpen} />
      ))}
      {answer.closest_text.length > 0 && (
        <>
          <h3>Closest text (not an answer)</h3>
          {answer.closest_text.map((s) => (
            <SourceCard key={`${s.doc_id}-${s.char_start}`} source={s} onOpen={onOpen} />
          ))}
        </>
      )}
      <details>
        <summary>How this was determined</summary>
        <p>
          <strong>Reason:</strong> {reasonText(answer)}
        </p>
        {answer.notes && <p className="muted">{answer.notes}</p>}
        <h4>Facts used</h4>
        <FactTable facts={answer.facts_used} />
        <h4>Superseded facts</h4>
        <FactTable facts={answer.superseded} />
      </details>
    </article>
  );
}
