// Run with `npm test` (Node 22.18 or newer reads TypeScript itself). No test library.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { readDate, toDayFirst } from "../src/dates.ts";

type Case = { text: string; iso?: string; inferred?: boolean; error?: string };

// the same table the Python parser is tested with
const cases: { read: Case[]; refused: Case[] } = JSON.parse(
  readFileSync(new URL("../../tests/date_cases.json", import.meta.url), "utf-8"),
);

test("the shared table is there", () => {
  assert.ok(cases.read.length >= 40 && cases.refused.length >= 25);
});

for (const c of cases.read) {
  test(`reads ${JSON.stringify(c.text)}`, () => {
    assert.deepEqual(readDate(c.text), {
      ok: true,
      iso: c.iso,
      inferredFrom: c.inferred ? c.text.trim() : "",
    });
  });
}

for (const c of cases.refused) {
  test(`refuses ${JSON.stringify(c.text)} as ${c.error}`, () => {
    const got = readDate(c.text);
    assert.equal(got.ok, false);
    assert.equal(!got.ok && got.problem, c.error);
  });
}

test("an empty box is no date", () => {
  assert.deepEqual(readDate("   "), { ok: true, iso: "", inferredFrom: "" });
});

test("the errors say what is wrong", () => {
  const said = (text: string) => {
    const got = readDate(text);
    return got.ok ? "" : got.message;
  };
  assert.equal(said("31 Feb 2009"), "'31 Feb 2009' is not a real date.");
  assert.equal(
    said("03/04/2009"),
    "'03/04/2009' is ambiguous: it could be 3 April or 4 March 2009. Write the date as yyyy-mm-dd.",
  );
  assert.match(said("soon"), /could not be read as a date/);
});

test("a calendar date is shown day first and read back", () => {
  assert.equal(toDayFirst("2009-06-01"), "01-06-2009");
  assert.deepEqual(readDate(toDayFirst("2009-06-01")), { ok: true, iso: "2009-06-01", inferredFrom: "" });
});
