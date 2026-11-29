import type { Status } from "./api";

const count = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** The navigation bar's badge. The time is shown in the viewer's own time zone and style. */
export function badgeText(status: Status): string {
  const when = status.last_updated ? new Date(status.last_updated) : null;
  const shown =
    when && !Number.isNaN(when.getTime())
      ? when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
      : "unknown";
  return [
    `Last updated ${shown}`,
    count(status.leases, "lease"),
    count(status.documents, "doc"),
    count(status.facts, "fact"),
  ].join(" | ");
}
