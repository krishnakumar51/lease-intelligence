// How a stored quote is shown. The vectors are shared with pytest (tests/display_cases.json).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { displayText } from "../src/text.ts";

type Case = { stored: string; shown: string };
const { cases }: { cases: Case[] } = JSON.parse(
  readFileSync(new URL("../../tests/display_cases.json", import.meta.url), "utf-8"),
);

for (const [i, c] of cases.entries()) {
  test(`displayText agrees with display_clean, case ${i + 1}`, () => {
    assert.equal(displayText(c.stored), c.shown);
  });
}
