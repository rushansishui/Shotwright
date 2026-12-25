import { api } from "./api";
import type { Job } from "./types";

const TERMINAL_STATES: ReadonlySet<Job["state"]> = new Set(["done", "failed", "cancelled"]);

export function isJobTerminal(state: Job["state"]): boolean {
  return TERMINAL_STATES.has(state);
}

function startPolling(
  tick: (cancelled: () => boolean) => Promise<boolean>,
  onError: (message: string) => void,
  intervalMs: number,
): () => void {
  let cancelled = false;
  let timer: number | undefined;
  const run = async () => {
    try {
      const keepGoing = await tick(() => cancelled);
      if (!cancelled && keepGoing) {
        timer = window.setTimeout(() => void run(), intervalMs);
      }
    } catch (exc) {
      if (!cancelled) onError((exc as Error).message);
    }
  };
  void run();
  return () => {
    cancelled = true;
    if (timer !== undefined) window.clearTimeout(timer);
  };
}

export function pollJob(
  job: Job,
  onUpdate: (job: Job) => void,
  onError: (message: string) => void,
  intervalMs = 800,
): () => void {
  return startPolling(
    async (cancelled) => {
      const latest = await api.job(job.id);
      if (cancelled()) return false;
      onUpdate(latest);
      return !isJobTerminal(latest.state);
    },
    onError,
    intervalMs,
  );
}

export function pollJobs(
  jobs: Job[],
  onUpdate: (jobs: Job[]) => void,
  onError: (message: string) => void,
  intervalMs = 1000,
): () => void {
  return startPolling(
    async (cancelled) => {
      const current = await Promise.all(jobs.map((item) => api.job(item.id)));
      if (cancelled()) return false;
      onUpdate(current);
      return current.some((item) => !isJobTerminal(item.state));
    },
    onError,
    intervalMs,
  );
}
