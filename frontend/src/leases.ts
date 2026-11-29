// Display rules for the Leases tab. Pure functions; no as-of logic (the server decides values).
import type { Lease, TimelineEntry } from "./api";

export function premisesVariants(lease: Lease): string[] {
  return lease.premises_text.split(" ; ").filter(Boolean);
}

export function shortTenant(lease: Lease): string {
  const [shortest] = [...lease.tenant_names].sort((a, b) => a.length - b.length);
  return shortest ?? lease.id;
}

/** The city in "street, city, state[, zip]" as the first filing writes it; "" if unclear. */
export function city(lease: Lease): string {
  const parts = (premisesVariants(lease)[0] ?? "")
    .split(",")
    .map((p) => p.trim())
    .filter((p) => p && !/^\d{5}(-\d{4})?$/.test(p));
  const part = parts[parts.length - 2] ?? "";
  return part.replace(/^.*\bin\s+/, "").replace(/^(the\s+)?city of\s+/i, "");
}

export function leaseYear(lease: Lease): string {
  return lease.original_lease_date?.slice(0, 4) ?? "";
}

const ENTITY_SUFFIX = /,\s*an?\s+[a-z ]*?\b(corporation|company|partnership)\s*$/i;

/** One entry per party: filings repeat a name in capitals or with its kind of company. */
export function parties(names: string[]): string[] {
  const found = new Map<string, string>();
  for (const raw of names) {
    const name = raw.replace(ENTITY_SUFFIX, "").trim();
    const key = name.toLowerCase().replace(/[^a-z0-9]/g, "");
    const kept = found.get(key);
    if (kept === undefined || (kept === kept.toUpperCase() && name !== name.toUpperCase())) {
      found.set(key, name);
    }
  }
  return [...found.values()];
}

export type DocumentStats = {
  total: number;
  originals: number;
  amendments: number;
  others: number; // assignments, notices, reports
  copies: number; // filings that repeat another's text
  first: string | null;
  last: string | null;
};

export function documentStats(entries: TimelineEntry[]): DocumentStats {
  const primary = entries.filter((e) => !e.duplicate_of);
  const originals = primary.filter((e) => e.doc_type === "original_lease").length;
  const amendments = primary.filter((e) => e.doc_type === "amendment").length;
  const dates = entries.flatMap((e) => (e.signed_date ? [e.signed_date] : [])).sort();
  return {
    total: entries.length,
    originals,
    amendments,
    others: primary.length - originals - amendments,
    copies: entries.length - primary.length,
    first: dates[0] ?? null,
    last: dates[dates.length - 1] ?? null,
  };
}

export function originalIsMissing(entries: TimelineEntry[]): boolean {
  return entries.length > 0 && !entries.some((e) => e.doc_type === "original_lease");
}

/** Oldest first; undated filings last. */
export function bySigningDate(entries: TimelineEntry[]): TimelineEntry[] {
  return [...entries].sort((a, b) =>
    (a.signed_date ?? "9999").localeCompare(b.signed_date ?? "9999"),
  );
}

/** The link is shown only for an https address on sec.gov. */
export function secUrl(url: string): string | null {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname;
    const onSec = host === "sec.gov" || host.endsWith(".sec.gov");
    return parsed.protocol === "https:" && onSec ? parsed.href : null;
  } catch {
    return null;
  }
}
