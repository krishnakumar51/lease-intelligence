import assert from "node:assert/strict";
import { test } from "node:test";
import { bubbleDate, chatReducer, emptyChat, prepare, requestOf } from "../src/chat.ts";
import type { ChatState, Turn } from "../src/chat.ts";
import { asOfChip, bannerText } from "../src/labels.ts";

const typed = (draft: string, date: string): ChatState => ({ ...emptyChat, draft, date });

function send(state: ChatState, id = 1): { state: ChatState; turn: Turn } {
  const ready = prepare(state.draft, state.date);
  assert.ok(ready.ok);
  const turn = { id, ...ready.turn };
  return { state: chatReducer(state, { type: "send", turn }), turn };
}

test("sending empties both boxes and the bubble keeps the question's date", () => {
  const { state } = send(typed("  What was the rent?  ", "1 June 2009"));
  assert.deepEqual([state.draft, state.date], ["", ""]);
  assert.equal(state.turns[0].question, "What was the rent?");
  assert.equal(bubbleDate(state.turns[0]), "as of 2009-06-01");
});

test("a month typed in the box is sent as a day, and the bubble says what was typed", () => {
  const { turn } = send(typed("What was the rent?", "June 2009"));
  assert.deepEqual(requestOf(turn), ["What was the rent?", "2009-06-01"]);
  assert.equal(bubbleDate(turn), "as of 2009-06-01 (read from “June 2009”)");
});

test("the next question does not inherit the last date", () => {
  const first = send(typed("First question?", "2009-06-01"));
  const next = send(chatReducer(first.state, { type: "draft", text: "Second question?" }), 2);
  assert.deepEqual(requestOf(next.turn), ["Second question?", ""]);
  assert.equal(bubbleDate(next.turn), "");
});

test("a bad date or a short question is not sent, and nothing is cleared", () => {
  for (const [draft, date, field] of [
    ["What was the rent?", "31 Feb 2009", "date"],
    ["What was the rent?", "03/04/2009", "date"],
    ["What was the rent?", "soon", "date"],
    ["Hm", "2009-06-01", "question"],
  ]) {
    const ready = prepare(draft, date);
    assert.equal(ready.ok, false);
    assert.equal(!ready.ok && ready.field, field);
  }
});

test("retry asks the failed question with its own text and date, not what is in the boxes", () => {
  const sent = send(typed("What was the rent?", "2009-06-01"));
  let state = chatReducer(sent.state, { type: "fail", id: 1, error: "boom" });
  // the user has started on something else
  state = chatReducer(state, { type: "draft", text: "Another question" });
  state = chatReducer(state, { type: "date", text: "2020-01-01" });
  const retried = chatReducer(state, { type: "retry", id: 1 });
  assert.equal(retried.turns[0].error, undefined);
  assert.deepEqual(requestOf(retried.turns[0]), ["What was the rent?", "2009-06-01"]);
  assert.deepEqual([retried.draft, retried.date], ["Another question", "2020-01-01"]);
});

test("retry of a question without a date still sends none", () => {
  const sent = send(typed("What was the rent?", ""));
  const state = chatReducer(sent.state, { type: "date", text: "2020-01-01" });
  assert.deepEqual(requestOf(state.turns[0]), ["What was the rent?", ""]);
});

test("a late reply to a cleared turn is dropped", () => {
  const sent = send(typed("What was the rent?", ""));
  const cleared = chatReducer(sent.state, { type: "clear" });
  assert.deepEqual(chatReducer(cleared, { type: "fail", id: 1, error: "late" }).turns, []);
});

const dated = {
  as_of_date: null,
  resolved_as_of: "2026-11-29",
  assumed_today: "2026-11-29",
  date_warning: null,
  inferred_date_from: null,
};

test("an unreadable phrase shows its own banner", () => {
  const warning = "I could not read 'after the rent increase' as a date, so I used today";
  assert.equal(bannerText({ ...dated, date_warning: warning }), `${warning} (2026-11-29).`);
});

test("with no date at all the banner says that instead", () => {
  assert.equal(bannerText(dated), "No date given, used today (2026-11-29)");
  assert.equal(bannerText({ ...dated, assumed_today: null }), "");
});

test("the chip marks a date inferred from the question", () => {
  const inferred = { ...dated, assumed_today: null, resolved_as_of: "2009-01-01", inferred_date_from: "in 2009" };
  assert.equal(asOfChip(inferred), "as of 2009-01-01 (read from your question)");
  assert.equal(bannerText(inferred), "");
  assert.equal(asOfChip({ ...inferred, inferred_date_from: null }), "as of 2009-01-01");
  assert.equal(asOfChip({ ...dated, resolved_as_of: null }), "");
});
