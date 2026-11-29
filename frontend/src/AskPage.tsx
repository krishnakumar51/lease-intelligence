import { useEffect, useReducer, useRef, useState } from "react";
import { AnswerCard } from "./AnswerCard";
import { api, Source } from "./api";
import { bubbleDate, chatReducer, emptyChat, prepare, requestOf, Turn } from "./chat";
import { readDate, toDayFirst } from "./dates";

// The four rows of examples/sample_questions.csv.
export const EXAMPLES = [
  { id: "S1", day: "2009-06-01", question: "What was NVE's monthly base rent at its Eden Prairie premises?" },
  { id: "S2", day: "2013-06-01", question: "When was QuickLogic's Sunnyvale lease due to expire?" },
  { id: "S3", day: "2022-01-01", question: "What is the rentable area of QuickLogic's San Jose premises?" },
  { id: "S4", day: "", question: "What security deposit did QuickLogic pay under its original 1996 Sunnyvale lease?" },
];

/** This browser session's questions, in memory only. Held by App so that tabs keep it. */
export function useConversation() {
  const [state, dispatch] = useReducer(chatReducer, emptyChat);
  const nextId = useRef(1);

  function run(turn: Turn) {
    const [question, day] = requestOf(turn);
    api
      .ask(question, day)
      .then((answer) => dispatch({ type: "reply", id: turn.id, answer }))
      .catch((e: Error) => dispatch({ type: "fail", id: turn.id, error: e.message }));
  }

  function send(asked: Omit<Turn, "id">) {
    const turn = { ...asked, id: nextId.current++ };
    dispatch({ type: "send", turn }); // also empties both boxes
    run(turn);
  }

  function retry(turn: Turn) {
    dispatch({ type: "retry", id: turn.id });
    run(turn);
  }

  const busy = state.turns.some((t) => !t.answer && !t.error);
  return {
    ...state,
    busy,
    send,
    retry,
    clear: () => dispatch({ type: "clear" }),
    setDraft: (text: string) => dispatch({ type: "draft", text }),
    setDate: (text: string) => dispatch({ type: "date", text }),
  };
}

export type Conversation = ReturnType<typeof useConversation>;

type TurnProps = {
  turn: Turn;
  busy: boolean;
  onRetry: (t: Turn) => void;
  onOpen: (s: Source) => void;
  onPickDate: () => void;
};

export function TurnView({ turn, busy, onRetry, onOpen, onPickDate }: TurnProps) {
  return (
    <>
      <div className="asked">
        <p>{turn.question}</p>
        {turn.day && <span>{bubbleDate(turn)}</span>}
      </div>
      {turn.answer && <AnswerCard answer={turn.answer} onOpen={onOpen} onPickDate={onPickDate} />}
      {turn.error && (
        <div className="card failed" role="alert">
          <p className="error">Could not get an answer. {turn.error}</p>
          <button type="button" onClick={() => onRetry(turn)} disabled={busy}>
            Retry
          </button>
        </div>
      )}
      {!turn.answer && !turn.error && (
        <p className="card muted" role="status">
          Looking through the lease…
        </p>
      )}
    </>
  );
}

type Props = { chat: Conversation; onOpen: (s: Source) => void };

export function AskPage({ chat, onOpen }: Props) {
  const { turns, busy, draft, date } = chat;
  const [problem, setProblem] = useState<{ field: "question" | "date"; text: string } | null>(null);
  const dateBox = useRef<HTMLInputElement>(null);
  const newest = useRef<HTMLLIElement>(null);
  const last = turns[turns.length - 1] as Turn | undefined;
  const lastDone = Boolean(last?.answer || last?.error);
  const typed = readDate(date);
  // said while typing, so that what will be sent is never a surprise
  const willSend =
    typed.ok && typed.iso && typed.iso !== date.trim()
      ? typed.inferredFrom
        ? `Reads “${typed.inferredFrom}” as ${typed.iso}.`
        : `Reads as ${typed.iso}.`
      : "";

  // keep the newest question, then its answer, in view from its top
  useEffect(() => {
    newest.current?.scrollIntoView({ block: "start" });
  }, [last?.id, lastDone]);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    const ready = prepare(draft, date);
    if (!ready.ok) {
      setProblem({ field: ready.field, text: ready.message });
      if (ready.field === "date") dateBox.current?.focus();
      return;
    }
    setProblem(null);
    chat.send(ready.turn);
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Shift+Enter keeps its new line; Enter while composing a character is not a submit
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      e.currentTarget.form?.requestSubmit();
    }
  }

  function pickDate() {
    dateBox.current?.focus();
    dateBox.current?.select();
  }

  function setDate(value: string) {
    chat.setDate(value);
    setProblem(null);
  }

  return (
    <div className="ask">
      <div className="row">
        <h1>Ask about a lease</h1>
        {turns.length > 0 && (
          <button type="button" className="secondary push" onClick={chat.clear}>
            Clear
          </button>
        )}
      </div>

      {turns.length === 0 && (
        <section className="empty">
          <p className="muted">
            Ask what a lease said on any date. This conversation is not saved. Try an example:
          </p>
          <ul className="examples">
            {EXAMPLES.map((x) => (
              <li key={x.id}>
                <button
                  type="button"
                  onClick={() => chat.send({ question: x.question, day: x.day, dayReadFrom: "" })}
                >
                  <span>{x.question}</span>
                  <small>
                    {x.id} · {x.day ? `as of ${x.day}` : "no date"}
                  </small>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <ol className="conversation" aria-live="polite">
        {turns.map((turn) => (
          <li key={turn.id} ref={turn === last ? newest : undefined}>
            <TurnView
              turn={turn}
              busy={busy}
              onRetry={chat.retry}
              onOpen={onOpen}
              onPickDate={pickDate}
            />
          </li>
        ))}
      </ol>

      <form className="composer" onSubmit={submit} noValidate>
        <textarea
          aria-label="Question"
          aria-invalid={problem?.field === "question"}
          value={draft}
          onChange={(e) => {
            chat.setDraft(e.target.value);
            setProblem(null);
          }}
          onKeyDown={onKeyDown}
          placeholder="Ask a question about a lease"
          rows={2}
          maxLength={1000}
        />
        <div className="row">
          <label className="datefield">
            As of
            <input
              ref={dateBox}
              type="text"
              placeholder="e.g. 1 Sep 2009 (optional)"
              value={date}
              aria-invalid={problem?.field === "date"}
              onChange={(e) => setDate(e.target.value)}
              onBlur={() => !typed.ok && setProblem({ field: "date", text: typed.message })}
            />
          </label>
          <input
            type="date"
            className="calendar"
            aria-label="Choose from a calendar"
            value={typed.ok ? typed.iso : ""}
            onChange={(e) => setDate(e.target.value ? toDayFirst(e.target.value) : "")}
          />
          <button type="submit" className="push" disabled={busy}>
            {busy ? "Waiting…" : "Ask"}
          </button>
        </div>
        {problem ? (
          <p className="error" role="alert">{problem.text}</p>
        ) : willSend ? (
          <p className="muted" role="status">{willSend}</p>
        ) : (
          <p className="hint">Enter sends, Shift+Enter adds a line. No date means today.</p>
        )}
      </form>
    </div>
  );
}
