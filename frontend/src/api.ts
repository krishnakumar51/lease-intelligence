// Typed client for the FastAPI backend. All network access lives here.

export type Source = {
  doc_id: string;
  quote: string;
  location: string | null;
  char_start: number | null;
  char_end: number | null;
};

export type Answer = {
  question_id: string;
  answer: string;
  as_of_date: string | null;
  values: Record<string, unknown>;
  status: "answered" | "not_found" | "conflicting";
  sources: Source[];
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
  changes: Change[];
};

export type TextSlice = {
  doc_id: string;
  url: string | null;
  before: string;
  match: string;
  after: string;
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    throw new Error(`${res.status} ${res.statusText}: ${await res.text()}`);
  }
  return (await res.json()) as T;
}

export const api = {
  ask: (question: string, asOf: string) =>
    request<Answer>("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, as_of_date: asOf || null }),
    }),
  leases: () => request<Lease[]>("/leases"),
  timeline: (leaseId: string) =>
    request<TimelineEntry[]>(`/leases/${encodeURIComponent(leaseId)}/timeline`),
  text: (docId: string, start: number, end: number) =>
    request<TextSlice>(`/documents/${encodeURIComponent(docId)}/text?start=${start}&end=${end}&context=700`),
};
