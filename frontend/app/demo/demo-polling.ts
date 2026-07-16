import type { DemoGateway, DemoSnapshot } from "./demo-contracts";

type PollWait = (delayMs: number) => Promise<void>;

function isProcessing(snapshot: DemoSnapshot): boolean {
  return snapshot.processingStatus === "pending" || snapshot.processingStatus === "running";
}

function waitInBrowser(delayMs: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, delayMs));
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
    } catch {
      // The queued inquiry still exists. Retry after a transient network failure.
      continue;
    }

    if (signal.aborted) return;
    onSnapshot(snapshot);
    if (!isProcessing(snapshot)) return;
  }
}
