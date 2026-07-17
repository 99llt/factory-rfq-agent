import type { DemoDrawingAnalysis, DemoGateway, DemoSnapshot } from "./demo-contracts";

type PollWait = (delayMs: number) => Promise<void>;

function isProcessing(snapshot: DemoSnapshot): boolean {
  return snapshot.processingStatus === "pending" || snapshot.processingStatus === "running";
}

function waitInBrowser(delayMs: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, delayMs));
}

function isRetryablePollingError(error: unknown): boolean {
  if (typeof error !== "object" || error === null || !("status" in error)) return true;
  const status = (error as { status?: unknown }).status;
  if (status === null || status === undefined) return true;
  return typeof status === "number" && (status === 429 || status >= 500);
}

export async function pollPendingDemoSession({
  gateway,
  token,
  signal,
  onSnapshot,
  wait = waitInBrowser,
  intervalMs = 1000,
}: {
  gateway: Pick<DemoGateway, "loadSession">;
  token: string;
  signal: AbortSignal;
  onSnapshot: (snapshot: DemoSnapshot) => void;
  wait?: PollWait;
  intervalMs?: number;
}): Promise<void> {
  while (!signal.aborted) {
    await wait(intervalMs);
    if (signal.aborted) return;

    let snapshot: DemoSnapshot;
    try {
      snapshot = await gateway.loadSession(token);
    } catch (error) {
      if (!isRetryablePollingError(error)) throw error;
      // The queued inquiry still exists. Retry after a transient network/server failure.
      continue;
    }

    if (signal.aborted) return;
    onSnapshot(snapshot);
    if (!isProcessing(snapshot)) return;
  }
}

export async function pollDemoDrawingAnalysis({
  gateway,
  token,
  analysis,
  onUpdate,
  wait = waitInBrowser,
  intervalMs = 1000,
  maxAttempts = 300,
}: {
  gateway: Pick<DemoGateway, "loadDrawingAnalysis">;
  token: string;
  analysis: DemoDrawingAnalysis;
  onUpdate?: (analysis: DemoDrawingAnalysis) => void;
  wait?: PollWait;
  intervalMs?: number;
  maxAttempts?: number;
}): Promise<DemoDrawingAnalysis> {
  let current = analysis;
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (current.status === "succeeded" || current.status === "failed") return current;
    await wait(intervalMs);
    try {
      current = await gateway.loadDrawingAnalysis(token, current.id);
      onUpdate?.(current);
    } catch (error) {
      if (!isRetryablePollingError(error)) throw error;
      // A transient network/server failure must not orphan the analysis task.
    }
  }
  throw new Error("图纸分析等待超时，请稍后重试。");
}
