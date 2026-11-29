// Typed client for the FastAPI backend. All network access lives here.

export type Source = {
  doc_id: string;
  quote: string;
  location: string | null;
  char_start: number | null;
  char_end: number | null;
  signed_date: string | null;
};

export type FactRef = {
  type: string;
  value: string | number;
  doc_id: string;
  signed_date: string | null;
  effective_from: string | null;
  effective_to: string | null;
  quote: string;
};

export type NotFoundReason =
  | "not_found"
  | "removed_term"
  | "needs_date"
  | "multiple_companies"
  | "source_unavailable"
  | "multiple_values_same_document" // with status "conflicting"
  | "error";

export type Answer = {
  question_id: string;
  answer: string;
  as_of_date: string | null;
  resolved_as_of: string | null; // the date the facts were resolved for
  headline: string | null; // the value alone, when answered
  assumed_today: string | null; // set only when today's date was assumed
  date_warning: string | null; // why today was used although the question named another time
  inferred_date_from: string | null; // the question's words, when only a month or year was named
  values: Record<string, unknown>;
  status: "answered" | "not_found" | "conflicting";
  reason: NotFoundReason | null;
  sources: Source[];
  facts_used: FactRef[];
  superseded: FactRef[];
  closest_text: Source[]; // shown when nothing was found; not evidence
  notes: string;
  lease_id: string | null;
  error: string | null;
};

export type Lease = {
  id: string;
  tenant_names: string[];
  landlord_names: string[];
  premises_text: string;
  doc_ids: string[];
  original_lease_date: string | null;
};

export type Change = {
  type: string;
  value: string | number;
  action: "add" | "delete" | "replace_all";
  effective_from: string | null;
  effective_to: string | null;
  quote: string;
  char_start: number;
  char_end: number;
};

export type TimelineEntry = {
  doc_id: string;
  doc_type: string;
  title: string;
  signed_date: string | null;
  effective_date: string | null;
  summary: string;
  url: string;
  duplicate_of: string | null; // the primary copy, when this filing repeats its text
  changes: Change[];
};

export type CurrentValue = {
  type: string;
  status: "answered" | "not_found" | "conflicting";
  text: string | null;
  note: string;
  sources: Source[];
};

export type CurrentValues = {
  lease_id: string;
  as_of: string;
  term_ended: boolean;
  values: CurrentValue[];
};

export type TextSlice = {
  doc_id: string;
  url: string | null;
  before: string;
  match: string;
  after: string;
};

export type Status = {
  leases: number;
  documents: number;
  facts: number;
  graph_backend: string;
  last_updated: string | null;
};

export type SaidValue = { value: string | number; doc_id: string };

export type Difference = {
  type: string;
  as_of: string;
  kind: "conflicting" | "changed";
  before_status: string;
  before: SaidValue[];
  after_status: string;
  after: SaidValue[];
};

export type ChangeReport = {
  doc_id: string;
  doc_type: string;
  title: string;
  signed_date: string | null;
  effective_date: string | null;
  lease: {
    lease_id: string;
    is_new: boolean;
    linked: boolean;
    position: number;
    chain: { doc_id: string; doc_type: string; signed_date: string | null }[];
  } | null;
  notes: string[];
  warnings: string[];
  added: {
    type: string;
    facts: {
      value: string | number;
      action: "add" | "delete" | "replace_all";
      effective_from: string | null;
      effective_to: string | null;
      quote: string;
    }[];
  }[];
  rejected: { type: string; value: string; quote: string; reason: string }[] | null;
  checked: { type: string; as_of: string }[];
  conflicts: Difference[];
};

export type Job = {
  id: string;
  state: "queued" | "running" | "done" | "failed";
  step: "" | "downloading" | "reading";
  detail: string;
  doc_id: string | null;
  already_ingested: boolean;
  report: ChangeReport | null;
};

export type BatchRow = {
  row: number;
  question_id: string;
  question: string;
  as_of_text: string;
  error: string | null;
  answer: Answer;
};

export type BatchResult = { rows: BatchRow[]; jsonl: string };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null = null, // null: no reply at all
  ) {
    super(message);
  }
}

/** The server's own `detail` sentence if it sent one, else the start of what it sent. */
export function replyText(body: string): string {
  try {
    const detail = (JSON.parse(body) as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
  } catch {
    // not JSON
  }
  return body.trim().slice(0, 300);
}

// longer than the server's own 90 s limit on a question, so that its message arrives first
const DEADLINE_MS = 100_000;

async function request<T>(path: string, init?: RequestInit, deadlineMs = DEADLINE_MS): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, { ...init, signal: AbortSignal.timeout(deadlineMs) });
  } catch (err) {
    const late = (err as Error).name === "TimeoutError";
    throw new ApiError(late ? "The server did not reply in time." : "Could not reach the server.");
  }
  if (!res.ok) {
    const said = replyText(await res.text());
    throw new ApiError(
      `The server replied ${res.status} ${res.statusText}${said ? `: ${said}` : "."}`,
      res.status,
    );
  }
  return (await res.json()) as T;
}

// the server gives a whole question file 150 s
const BATCH_DEADLINE_MS = 180_000;

export const api = {
  ask: (question: string, asOf: string) =>
    request<Answer>("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, as_of_date: asOf || null }),
    }),
  status: () => request<Status>("/status"),
  // the token goes into this one header and nowhere else
  addDocument: (url: string, adminToken: string) =>
    request<Job>("/documents", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Admin-Token": adminToken },
      body: JSON.stringify({ url }),
    }),
  job: (id: string) => request<Job>(`/jobs/${encodeURIComponent(id)}`),
  batch: (csv: ArrayBuffer) =>
    request<BatchResult>(
      "/batch",
      { method: "POST", headers: { "Content-Type": "text/csv" }, body: csv },
      BATCH_DEADLINE_MS,
    ),
  leases: () => request<Lease[]>("/leases"),
  timeline: (leaseId: string) =>
    request<TimelineEntry[]>(`/leases/${encodeURIComponent(leaseId)}/timeline`),
  current: (leaseId: string) =>
    request<CurrentValues>(`/leases/${encodeURIComponent(leaseId)}/current`),
  text: (docId: string, start: number, end: number) =>
    request<TextSlice>(`/documents/${encodeURIComponent(docId)}/text?start=${start}&end=${end}&context=700`),
};
