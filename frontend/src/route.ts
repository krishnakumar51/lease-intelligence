// Hash routing: #/ask, #/leases, #/leases/<lease id>, #/ingest, #/batch, #/about. No router library.

export const TABS = ["ask", "leases", "ingest", "batch", "about"] as const;
export type Tab = (typeof TABS)[number];
export type Route = { tab: Tab; leaseId: string };

/** Anything unknown, including no hash at all, is the Ask tab. */
export function parseHash(hash: string): Route {
  const [first = "", second = ""] = hash.replace(/^#\/?/, "").split("/");
  const tab = TABS.find((t) => t === first) ?? "ask";
  let leaseId = "";
  if (tab === "leases") {
    try {
      leaseId = decodeURIComponent(second);
    } catch {
      leaseId = ""; // a malformed escape typed into the address bar
    }
  }
  return { tab, leaseId };
}
