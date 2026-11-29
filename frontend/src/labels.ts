// The words an answer shows about its date. Pure, so that they can be tested on their own.
import type { Answer } from "./api";

type Dated = Pick<
  Answer,
  "as_of_date" | "resolved_as_of" | "assumed_today" | "date_warning" | "inferred_date_from"
>;

/** The amber banner, or "" for none: only when the server says it used today. */
export function bannerText(answer: Dated): string {
  if (!answer.assumed_today) return "";
  return answer.date_warning
    ? `${answer.date_warning} (${answer.assumed_today}).`
    : `No date given, used today (${answer.assumed_today})`;
}

export function asOfChip(answer: Dated): string {
  const day = answer.resolved_as_of ?? answer.as_of_date;
  if (!day) return "";
  return answer.inferred_date_from ? `as of ${day} (read from your question)` : `as of ${day}`;
}
