// Quotes arrive exactly as the filing's text is stored. Some filings hold cp1252 punctuation as
// control characters (U+0093 for a left quote); this repairs it for the screen only. The twin of
// display_clean in src/leaseintel/util/text.py, tested against tests/display_cases.json.

// cp1252 for U+0080..U+009F; "" where it has no character
const CP1252 = [
  "\u20ac", "", "\u201a", "\u0192", "\u201e", "\u2026", "\u2020", "\u2021",
  "\u02c6", "\u2030", "\u0160", "\u2039", "\u0152", "", "\u017d", "",
  "", "\u2018", "\u2019", "\u201c", "\u201d", "\u2022", "\u2013", "\u2014",
  "\u02dc", "\u2122", "\u0161", "\u203a", "\u0153", "", "\u017e", "\u0178",
];

export function displayText(stored: string): string {
  // U+FFFD, left by a failed decode, is dropped too
  return stored.replace(/[\u0080-\u009f\ufffd]/g, (c) => CP1252[c.charCodeAt(0) - 0x80] ?? "");
}
