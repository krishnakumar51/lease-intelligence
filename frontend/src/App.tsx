import { useCallback, useEffect, useRef, useState } from "react";
import { AboutPage } from "./AboutPage";
import { api, Lease, Source, Status, TextSlice } from "./api";
import { AskPage, useConversation } from "./AskPage";
import { BatchPage, useBatch } from "./BatchPage";
import { IngestPage, useIngest } from "./IngestPage";
import { LeasesPage } from "./LeasesPage";
import { parseHash, Tab, TABS } from "./route";
import { SourceViewer } from "./SourceViewer";
import { badgeText } from "./status";

const TAB_LABEL: Record<Tab, string> = {
  ask: "Ask",
  leases: "Leases",
  ingest: "Ingest",
  batch: "Batch",
  about: "About",
};

type NavProps = { tab: Tab; status: Status | null; statusError: string };

export function NavBar({ tab, status, statusError }: NavProps) {
  return (
    <header className="topbar">
      <div className="topbar-inner">
        <div className="identity">
          <span className="brand">Lease Intelligence</span>
          <span className="statusbadge" role="status" title={statusError || undefined}>
            {status ? badgeText(status) : statusError ? "Status unavailable" : "Loading status…"}
          </span>
        </div>
        <nav aria-label="Main">
          {TABS.map((t) => (
            <a key={t} href={`#/${t}`} aria-current={t === tab ? "page" : undefined}>
              {TAB_LABEL[t]}
            </a>
          ))}
        </nav>
      </div>
    </header>
  );
}

function useRoute() {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const onChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return parseHash(hash);
}

type Viewing = { docId: string; slice: TextSlice | null; error: string };

export default function App() {
  const route = useRoute();
  const chat = useConversation(); // here, so that changing tabs keeps the conversation
  const [status, setStatus] = useState<Status | null>(null);
  const [statusError, setStatusError] = useState("");
  const [leases, setLeases] = useState<Lease[] | null>(null); // null: not loaded
  const [leaseError, setLeaseError] = useState("");
  const [viewing, setViewing] = useState<Viewing | null>(null);
  const wanted = useRef<Source | null>(null);

  const loadLeases = useCallback(() => {
    setLeases(null);
    setLeaseError("");
    api.leases().then(setLeases).catch((e: Error) => setLeaseError(e.message));
  }, []);

  useEffect(loadLeases, [loadLeases]);

  const loadStatus = useCallback(() => {
    api
      .status()
      .then((found) => {
        setStatus(found);
        setStatusError("");
      })
      .catch((e: Error) => {
        setStatus(null); // old numbers would look current
        setStatusError(e.message);
      });
  }, []);

  useEffect(loadStatus, [loadStatus]);

  // held here, like the conversation, so that a job or a result survives a change of tab
  const ingest = useIngest(() => {
    loadStatus();
    loadLeases();
  });
  const batch = useBatch();

  // a new tab starts at its top; the Ask tab then moves to its newest message
  useEffect(() => {
    if (route.tab !== "ask") window.scrollTo(0, 0);
  }, [route.tab]);

  function openSource(s: Source) {
    if (s.char_start == null || s.char_end == null) return;
    wanted.current = s;
    setViewing({ docId: s.doc_id, slice: null, error: "" });
    // shown only if this is still the source that was asked for last
    api
      .text(s.doc_id, s.char_start, s.char_end)
      .then((slice) => wanted.current === s && setViewing({ docId: s.doc_id, slice, error: "" }))
      .catch(
        (e: Error) =>
          wanted.current === s && setViewing({ docId: s.doc_id, slice: null, error: e.message }),
      );
  }

  function closeViewer() {
    wanted.current = null;
    setViewing(null);
  }

  return (
    <>
      <NavBar tab={route.tab} status={status} statusError={statusError} />
      <main className={`page page-${route.tab}`}>
        {route.tab === "ask" && <AskPage chat={chat} onOpen={openSource} />}
        {route.tab === "leases" && (
          <LeasesPage
            leases={leases}
            loadError={leaseError}
            selectedId={route.leaseId}
            onRetry={loadLeases}
            onOpen={openSource}
          />
        )}
        {route.tab === "ingest" && <IngestPage ingest={ingest} />}
        {route.tab === "batch" && <BatchPage batch={batch} />}
        {route.tab === "about" && <AboutPage />}
      </main>
      {viewing && <SourceViewer {...viewing} onClose={closeViewer} />}
    </>
  );
}
