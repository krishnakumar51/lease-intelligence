// What the date box accepts. The twin of src/leaseintel/util/dates.py (parse_date_field):
// both are tested with tests/date_cases.json, so change them together.

const MONTHS = [
  "january", "february", "march", "april", "may", "june",
  "july", "august", "september", "october", "november", "december",
];
// longest first, so that "sept" is not read as "sep" followed by "t"
const MONTH =
  "(?:january|february|march|april|june|july|august|september|october|november|december" +
  "|sept|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\\b\\.?";
const DAY = "\\d{1,2}(?:\\s*(?:st|nd|rd|th)\\b)?";
const YEAR = "(?:19|20)\\d{2}";
const SEP = "(?:\\s*[,\\-]\\s*|\\s+)";
const OF = "(?:\\s+day)?(?:\\s+of)?";

const WHOLE = new RegExp(
  "^(?:" +
    // month names, in the four orders that cannot be misread
    `(?<d1>${DAY})${OF}${SEP}?(?<m1>${MONTH})${SEP}?(?<y1>${YEAR})` +
    `|(?<m2>${MONTH})${SEP}?(?<d2>${DAY})${SEP}(?<y2>${YEAR})` +
    `|(?<y3>${YEAR})${SEP}(?<m3>${MONTH})${SEP}?(?<d3>${DAY})` +
    `|(?<y4>${YEAR})${SEP}(?<d4>${DAY})${OF}${SEP}(?<m4>${MONTH})` +
    // numbers
    "|(?<iy>\\d{4})-(?<im>\\d{2})-(?<id>\\d{2})" +
    `|(?<na>\\d{1,2})(?<ns>[.\\-])(?<nb>\\d{1,2})\\k<ns>(?<ny>${YEAR})` +
    "|(?<sa>\\d{1,2})/(?<sb>\\d{1,2})/(?<sy>\\d{4}|\\d{2})" +
    // a month and a year
    `|(?<m5>${MONTH})(?:${SEP}(?:of\\s+)?)?(?<y5>${YEAR})` +
    `|(?<y6>${YEAR})${SEP}(?<m6>(?!may\\b)${MONTH})` +
    ")$",
  "i",
);
const YEAR_ONLY = new RegExp(`^(?:in\\s+)?(?<year>${YEAR})$`, "i");

export type DateProblem = "ambiguous" | "impossible" | "unreadable";

export type ReadDate =
  // iso is "" for an empty box; inferredFrom is what was typed when it named only a month or year
  | { ok: true; iso: string; inferredFrom: string }
  | { ok: false; problem: DateProblem; message: string };

const capital = (name: string) => name[0].toUpperCase() + name.slice(1);

function message(text: string, problem: DateProblem): string {
  if (problem === "ambiguous") {
    const [first, second, year] = text.split("/").map(Number);
    return (
      `'${text}' is ambiguous: it could be ${first} ${capital(MONTHS[second - 1])} or ` +
      `${second} ${capital(MONTHS[first - 1])} ${year}. Write the date as yyyy-mm-dd.`
    );
  }
  if (problem === "impossible") return `'${text}' is not a real date.`;
  return `'${text}' could not be read as a date. Write it as yyyy-mm-dd, for example 2009-06-01.`;
}

const refuse = (text: string, problem: DateProblem): ReadDate => ({
  ok: false,
  problem,
  message: message(text, problem),
});

/** yyyy-mm-dd, or "" if there is no such day. Date would roll 31 February over into March. */
function isoDay(year: number, month: number, day: number): string {
  const date = new Date(Date.UTC(year, month - 1, day));
  const real =
    year >= 1000 &&
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day;
  return real ? date.toISOString().slice(0, 10) : "";
}

const month = (name: string) => MONTHS.findIndex((m) => m.startsWith(name.toLowerCase().slice(0, 3))) + 1;
const digits = (text: string) => Number(text.replace(/\D/g, ""));

export function readDate(typed: string): ReadDate {
  const text = typed.trim();
  if (!text) return { ok: true, iso: "", inferredFrom: "" };
  const yearOnly = YEAR_ONLY.exec(text);
  if (yearOnly) return { ok: true, iso: `${yearOnly.groups!.year}-01-01`, inferredFrom: text };
  const found = WHOLE.exec(text);
  if (!found) return refuse(text, "unreadable");
  const g = found.groups as Record<string, string | undefined>;

  const dayOf = (year: number, m: number, d: number, inferred = false): ReadDate => {
    const iso = isoDay(year, m, d);
    return iso ? { ok: true, iso, inferredFrom: inferred ? text : "" } : refuse(text, "impossible");
  };

  for (const n of ["1", "2", "3", "4"]) {
    if (g[`y${n}`]) return dayOf(Number(g[`y${n}`]), month(g[`m${n}`]!), digits(g[`d${n}`]!));
  }
  if (g.iy) return dayOf(Number(g.iy), Number(g.im), Number(g.id));
  if (g.ny) return dayOf(Number(g.ny), Number(g.nb), Number(g.na)); // day first
  if (g.sy) {
    const first = Number(g.sa);
    const second = Number(g.sb);
    if (first <= 12 && second <= 12) {
      return refuse(text, first && second ? "ambiguous" : "impossible");
    }
    if (first > 12 && second > 12) return refuse(text, "impossible");
    if (g.sy.length !== 4) return refuse(text, "unreadable"); // the century would be a guess
    const [day, m] = first > 12 ? [first, second] : [second, first];
    return dayOf(Number(g.sy), m, day);
  }
  return dayOf(Number(g.y5 ?? g.y6), month((g.m5 ?? g.m6)!), 1, true);
}

/** yyyy-mm-dd as the box shows a date picked from the calendar. */
export function toDayFirst(iso: string): string {
  return iso.split("-").reverse().join("-");
}
