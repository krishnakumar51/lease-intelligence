// Following an ingest job. No React here, so that it can be run on its own.
import type { Job } from "./api";

export const POLL_MS = 2000;
const MAX_POLLS = 450; // 15 minutes
const MAX_FAILURES = 5; // replies in a row

export const finished = (job: Job) => job.state === "done" || job.state === "failed";

export function stateText(job: Job): string {
  if (job.state === "queued") return "Waiting to start";
  if (job.state === "done") return "Done";
  if (job.state === "failed") return "Failed";
  return job.step === "reading"
    ? "Reading the document and loading the graph"
    : "Downloading the filing from SEC";
}

/** Why a token cannot be sent, or "". A header carries printable ASCII only. */
export function tokenProblem(token: string): string {
  if (!token) return "Enter the admin token.";
  return /^[\x20-\x7e]+$/.test(token)
    ? ""
    : "The token has characters that cannot be sent. Paste it again.";
}

type Follow = {
  fetchJob: (id: string) => Promise<Job>;
  onUpdate: (job: Job) => void;
  wait: (ms: number) => Promise<void>;
  cancelled: () => boolean;
};

/** Poll until the job ends. Throws a plain sentence if its end cannot be learned. */
export async function followJob(first: Job, { fetchJob, onUpdate, wait, cancelled }: Follow) {
  let job = first;
  let failures = 0;
  for (let polls = 0; !finished(job); polls++) {
    if (polls >= MAX_POLLS) {
      throw new Error("The job has not finished after 15 minutes. It may still be running.");
    }
    await wait(POLL_MS);
    if (cancelled()) return;
    try {
      job = await fetchJob(job.id);
      failures = 0;
    } catch (err) {
      if ((err as { status?: number }).status === 404) {
        throw new Error(
          "The server no longer knows this job; it was probably restarted. Submit the URL again: " +
            "a filing already saved is not downloaded twice.",
        );
      }
      if (++failures >= MAX_FAILURES) {
        throw new Error(`Lost contact while waiting. ${(err as Error).message}`);
      }
      continue;
    }
    if (cancelled()) return;
    onUpdate(job);
  }
}
