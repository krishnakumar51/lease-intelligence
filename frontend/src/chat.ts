// The conversation as plain data, so that what sending and retrying do can be run on its own.
import type { Answer } from "./api";
import { readDate } from "./dates.ts";

export type Turn = {
  id: number;
  question: string;
  day: string; // yyyy-mm-dd, or "" when no date was given
  dayReadFrom: string; // what was typed, when it named only a month or a year
  answer?: Answer;
  error?: string;
};

export type ChatState = { turns: Turn[]; draft: string; date: string }; // the two boxes, as typed

export const emptyChat: ChatState = { turns: [], draft: "", date: "" };

export type Prepared =
  | { ok: true; turn: Omit<Turn, "id"> }
  | { ok: false; field: "question" | "date"; message: string };

/** Check what is in the boxes. An unreadable date is never sent as "no date". */
export function prepare(question: string, typedDate: string): Prepared {
  const date = readDate(typedDate);
  if (!date.ok) return { ok: false, field: "date", message: date.message };
  const asked = question.trim();
  if (asked.length < 3) {
    return { ok: false, field: "question", message: "Type a question of at least 3 characters." };
  }
  return { ok: true, turn: { question: asked, day: date.iso, dayReadFrom: date.inferredFrom } };
}

export type ChatAction =
  | { type: "draft"; text: string }
  | { type: "date"; text: string }
  | { type: "send"; turn: Turn }
  | { type: "reply"; id: number; answer: Answer }
  | { type: "fail"; id: number; error: string }
  | { type: "retry"; id: number }
  | { type: "clear" };

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  // a reply to a cleared turn matches no id and changes nothing
  const change = (id: number, update: Partial<Turn>): ChatState => ({
    ...state,
    turns: state.turns.map((t) => (t.id === id ? { ...t, ...update } : t)),
  });
  switch (action.type) {
    case "draft":
      return { ...state, draft: action.text };
    case "date":
      return { ...state, date: action.text };
    case "send":
      // both boxes are emptied: a date left behind would silently apply to the next question
      return { turns: [...state.turns, action.turn], draft: "", date: "" };
    case "reply":
      return change(action.id, { answer: action.answer, error: undefined });
    case "fail":
      return change(action.id, { error: action.error });
    case "retry":
      return change(action.id, { error: undefined }); // the boxes are left as they are
    case "clear":
      return { ...state, turns: [] };
  }
}

/** What a turn asks, on sending and on every retry: its own text and date, not the boxes. */
export function requestOf(turn: Turn): [question: string, day: string] {
  return [turn.question, turn.day];
}

/** The date under a question in the conversation. */
export function bubbleDate(turn: Turn): string {
  if (!turn.day) return "";
  const read = turn.dayReadFrom ? ` (read from “${turn.dayReadFrom}”)` : "";
  return `as of ${turn.day}${read}`;
}
