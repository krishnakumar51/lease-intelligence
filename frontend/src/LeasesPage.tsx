import { useCallback, useEffect, useState } from "react";
import { api, CurrentValue, CurrentValues, Lease, Source, TimelineEntry } from "./api";
import {
  bySigningDate,
  city,
  documentStats,
  leaseYear,
  originalIsMissing,
  parties,
  premisesVariants,
  secUrl,
  shortTenant,
} from "./leases";

const VALUE_LABEL: Record<string, string> = {
  monthly_base_rent: "Monthly base rent",
  premises_area_sqft: "Rentable area",
  expiration_date: "Expiration",
};

const ACTION_LABEL: Record<string, string> = {
  delete: "removes earlier terms",
  replace_all: "replaces earlier terms",
};

const words = (text: string) => text.replaceAll("_", " ");

/** One GET, with its error and a retry. A slow reply for an earlier lease is ignored. */
function useLoad<T>(load: () => Promise<T>) {
  const [state, setState] = useState<{ data?: T; error?: string }>({});
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    setState({});
    load()
      .then((data) => current && setState({ data }))
      .catch((e: Error) => current && setState({ error: e.message }));
    return () => {
      current = false;
    };
  }, [load, attempt]);
  return { ...state, retry: () => setAttempt((n) => n + 1) };
}

export function LoadProblem({ what, error, onRetry }: { what: string; error: string; onRetry: () => void }) {
  return (
    <div className="row" role="alert">
      <span className="error">
        Could not load {what}. {error}
      </span>
      <button type="button" onClick={onRetry}>
        Retry
      </button>
    </div>
  );
}

export function Overview({ lease, entries }: { lease: Lease; entries: TimelineEntry[] | null }) {
  const addresses = premisesVariants(lease);
  const latest = addresses[addresses.length - 1] as string | undefined;
  const stats = entries && documentStats(entries);
  return (
    <dl className="facts">
      <dt>Tenant</dt>
      <dd>{parties(lease.tenant_names).join("; ") || "Not stated"}</dd>
      <dt>Landlords named</dt>
      <dd>{parties(lease.landlord_names).join("; ") || "Not stated"}</dd>
      <dt>Property address</dt>
      <dd>
        {latest ?? "Not stated"}
        {addresses.length > 1 && (
          <details>
            <summary>Other wordings in the filings ({addresses.length - 1})</summary>
            <ul>
              {addresses.slice(0, -1).map((a) => (
                <li key={a}>{a}</li>
              ))}
            </ul>
          </details>
        )}
      </dd>
      <dt>Documents</dt>
      <dd>
        {stats
          ? [
              `${stats.total} in total`,
              `original lease: ${stats.originals || "not provided"}`,
              `amendments: ${stats.amendments}`,
              stats.others ? `other: ${stats.others}` : "",
              stats.copies ? `repeated copies: ${stats.copies}` : "",
            ]
              .filter(Boolean)
              .join(" · ")
          : `${lease.doc_ids.length} in total`}
      </dd>
      <dt>First and last signed</dt>
      <dd>{stats ? `${stats.first ?? "?"} to ${stats.last ?? "?"}` : "…"}</dd>
    </dl>
  );
}

export function MissingOriginal({ lease }: { lease: Lease }) {
  return (
    <p className="warning" role="note">
      The original lease{lease.original_lease_date ? `, dated ${lease.original_lease_date},` : ""} is
      not in the provided filings. What is known about it comes from later documents.
    </p>
  );
}

function ValueTile({ value, onOpen }: { value: CurrentValue; onOpen: (s: Source) => void }) {
  return (
    <div className="tile">
      <span className="muted">{VALUE_LABEL[value.type] ?? words(value.type)}</span>
      {value.text ? (
        <strong>{value.text}</strong>
      ) : (
        <strong className="none">
          {value.status === "conflicting" ? "Documents conflict" : "No value"}
        </strong>
      )}
      {value.note && <p className="muted">{value.note}</p>}
      {value.sources.map((s) => (
        <button
          type="button"
          key={`${s.doc_id}-${s.char_start}`}
          className="link"
          title={s.quote}
          onClick={() => onOpen(s)}
        >
          {s.doc_id}
          {s.signed_date ? `, signed ${s.signed_date}` : ""}: show quote
        </button>
      ))}
    </div>
  );
}

export function Current({ current, onOpen }: { current: CurrentValues; onOpen: (s: Source) => void }) {
  return (
    <>
      <p className="muted">
        These use today's date ({current.as_of}). Use the Ask tab for any other date.
      </p>
      {current.term_ended && (
        <p className="warning" role="note">
          The latest stated term has ended. Other values shown are the last ones the documents state,
          not terms now in force.
        </p>
      )}
      <div className="tiles">
        {current.values.map((v) => (
          <ValueTile key={v.type} value={v} onOpen={onOpen} />
        ))}
      </div>
    </>
  );
}

export function DocumentList({ entries }: { entries: TimelineEntry[] }) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr><th>Document</th><th>Type</th><th>Title</th><th>Signed</th><th>Source</th></tr>
        </thead>
        <tbody>
          {bySigningDate(entries).map((e) => {
            const url = secUrl(e.url);
            return (
              <tr key={e.doc_id}>
                <td>{e.doc_id}</td>
                <td>
                  {words(e.doc_type)}
                  {e.duplicate_of ? ` (copy of ${e.duplicate_of})` : ""}
                </td>
                <td className="value">{e.title || "—"}</td>
                <td className="date">{e.signed_date ?? "—"}</td>
                <td>
                  {url ? (
                    <a href={url} target="_blank" rel="noreferrer" aria-label={`${e.doc_id} on sec.gov`}>
                      sec.gov
                    </a>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Timeline({ entries }: { entries: TimelineEntry[] }) {
  return (
    <ol className="timeline">
      {entries.map((e) => (
        <li key={e.doc_id}>
          <div className="row">
            <strong>
              {e.doc_id} · {e.title || words(e.doc_type)}
            </strong>
            <span className="muted">
              signed {e.signed_date ?? "?"}
              {e.effective_date ? ` · effective ${e.effective_date}` : ""}
            </span>
          </div>
          {e.summary && <p>{e.summary}</p>}
          {e.changes.length === 0 ? (
            <p className="muted">No facts extracted from this document.</p>
          ) : (
            <div className="scroll tall" tabIndex={0} role="region" aria-label={`Facts from ${e.doc_id}`}>
              <table>
                <thead>
                  <tr><th>Term</th><th>Value</th><th>From</th><th>To</th></tr>
                </thead>
                <tbody>
                  {e.changes.map((c, i) => (
                    <tr key={i} title={c.quote}>
                      <td>
                        {words(c.type)}
                        {ACTION_LABEL[c.action] && <em> ({ACTION_LABEL[c.action]})</em>}
                      </td>
                      <td className="value">{String(c.value)}</td>
                      <td className="date">{c.effective_from ?? "—"}</td>
                      <td className="date">{c.effective_to ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </li>
      ))}
    </ol>
  );
}

function LeaseDetail({ lease, onOpen }: { lease: Lease; onOpen: (s: Source) => void }) {
  const timeline = useLoad(useCallback(() => api.timeline(lease.id), [lease.id]));
  const current = useLoad(useCallback(() => api.current(lease.id), [lease.id]));
  const entries = timeline.data ?? null;
  return (
    <>
      <section className="card">
        <h2>
          {shortTenant(lease)}, {city(lease)} ({leaseYear(lease)} lease)
        </h2>
        {entries && originalIsMissing(entries) && <MissingOriginal lease={lease} />}
        <Overview lease={lease} entries={entries} />
      </section>

      <section className="card">
        <h2>Current values</h2>
        {current.data && <Current current={current.data} onOpen={onOpen} />}
        {current.error && (
          <LoadProblem what="the current values" error={current.error} onRetry={current.retry} />
        )}
        {!current.data && !current.error && <p className="muted">Loading…</p>}
      </section>

      {timeline.error && (
        <LoadProblem what="the documents" error={timeline.error} onRetry={timeline.retry} />
      )}
      {!entries && !timeline.error && <p className="muted">Loading documents…</p>}
      {entries && (
        <>
          <section className="card">
            <h2>Documents</h2>
            <DocumentList entries={entries} />
          </section>
          <section className="card">
            <h2>Timeline</h2>
            <p className="muted">The facts each document states, with the dates they run from and to.</p>
            <Timeline entries={entries} />
          </section>
        </>
      )}
    </>
  );
}

type Props = {
  leases: Lease[] | null; // null: not loaded
  loadError: string;
  selectedId: string;
  onRetry: () => void;
  onOpen: (s: Source) => void;
};

export function LeasesPage({ leases, loadError, selectedId, onRetry, onOpen }: Props) {
  const selected = leases?.find((l) => l.id === selectedId) ?? leases?.[0];
  return (
    <>
      <h1>Leases</h1>
      {leases === null && !loadError && <p className="muted">Loading leases…</p>}
      {loadError && (
        <LoadProblem
          what="the leases"
          error={`${loadError} Check that the API is running on port 8000 and can reach its graph.`}
          onRetry={onRetry}
        />
      )}
      {leases?.length === 0 && (
        <div className="row" role="alert">
          <span className="error">The graph has no leases. Run “leaseintel sync-graph”, then retry.</span>
          <button type="button" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}
      {leases && leases.length > 0 && (
        <nav className="leasetabs" aria-label="Leases">
          {leases.map((l) => (
            <a
              key={l.id}
              href={`#/leases/${encodeURIComponent(l.id)}`}
              aria-current={l === selected ? "true" : undefined}
            >
              <strong>{shortTenant(l)}</strong>
              <span>
                {city(l) || "premises unknown"} · {leaseYear(l) || "year unknown"}
              </span>
              <small>{l.doc_ids.length} documents</small>
            </a>
          ))}
        </nav>
      )}
      {selected && <LeaseDetail key={selected.id} lease={selected} onOpen={onOpen} />}
    </>
  );
}
