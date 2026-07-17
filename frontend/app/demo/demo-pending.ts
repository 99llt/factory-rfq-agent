import type { DemoDrawingRole } from "./demo-contracts";

const PENDING_STORAGE_KEY = "factory-rfq-demo-pending-v1";
const DRAWING_ROLES = new Set<DemoDrawingRole>([
  "primary_drawing",
  "supplementary_drawing",
  "companion_model",
]);

interface SessionStorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface PendingDemoSend {
  clientMessageId: string;
  clientAnalysisId: string;
  body: string;
  fileSignature: string;
  attachments: Array<{ attachmentId: string; role: DemoDrawingRole }>;
  drawingAnalysisId: string | null;
}

interface StoredPendingDemoSend {
  sessionId: string;
  pending: PendingDemoSend;
}

export async function fileSha256(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(
    new Uint8Array(digest),
    (byte) => byte.toString(16).padStart(2, "0"),
  ).join("");
}

export async function drawingFileSignature(
  drawings: ReadonlyArray<{ file: File; role: DemoDrawingRole }>,
): Promise<string> {
  return JSON.stringify(await Promise.all(drawings.map(async ({ file, role }) => ({
    sha256: await fileSha256(file),
    filename: file.name,
    mediaType: file.type,
    sizeBytes: file.size,
    role,
  }))));
}

export function reconcilePendingDemoSend(
  current: PendingDemoSend | null,
  body: string,
  fileSignature: string,
  idFactory: () => string,
): { pending: PendingDemoSend; drawingsChanged: boolean } {
  if (!current || current.fileSignature !== fileSignature) {
    const clientMessageId = idFactory();
    return {
      drawingsChanged: true,
      pending: {
        clientMessageId,
        clientAnalysisId: `drawing-${clientMessageId}`,
        body,
        fileSignature,
        attachments: [],
        drawingAnalysisId: null,
      },
    };
  }
  if (current.body === body) return { pending: current, drawingsChanged: false };
  return {
    drawingsChanged: false,
    pending: { ...current, clientMessageId: idFactory(), body },
  };
}

export function savePendingDemoSend(
  storage: SessionStorageLike,
  sessionId: string,
  pending: PendingDemoSend,
): void {
  storage.setItem(PENDING_STORAGE_KEY, JSON.stringify({ sessionId, pending }));
}

export function loadPendingDemoSend(
  storage: SessionStorageLike,
  sessionId: string,
): PendingDemoSend | null {
  const raw = storage.getItem(PENDING_STORAGE_KEY);
  if (!raw) return null;
  try {
    const stored = JSON.parse(raw) as unknown;
    if (!isStoredPending(stored) || stored.sessionId !== sessionId) {
      storage.removeItem(PENDING_STORAGE_KEY);
      return null;
    }
    return stored.pending;
  } catch {
    storage.removeItem(PENDING_STORAGE_KEY);
    return null;
  }
}

export function clearPendingDemoSend(storage: SessionStorageLike): void {
  storage.removeItem(PENDING_STORAGE_KEY);
}

function isStoredPending(value: unknown): value is StoredPendingDemoSend {
  if (!isRecord(value) || typeof value.sessionId !== "string") return false;
  const pending = value.pending;
  if (!isRecord(pending)) return false;
  if (
    typeof pending.clientMessageId !== "string"
    || typeof pending.clientAnalysisId !== "string"
    || typeof pending.body !== "string"
    || typeof pending.fileSignature !== "string"
    || !(typeof pending.drawingAnalysisId === "string" || pending.drawingAnalysisId === null)
    || !Array.isArray(pending.attachments)
    || pending.attachments.length < 1
    || pending.attachments.length > 3
  ) return false;
  const ids = new Set<string>();
  for (const attachment of pending.attachments) {
    if (
      !isRecord(attachment)
      || typeof attachment.attachmentId !== "string"
      || !attachment.attachmentId
      || !DRAWING_ROLES.has(attachment.role as DemoDrawingRole)
      || ids.has(attachment.attachmentId)
    ) return false;
    ids.add(attachment.attachmentId);
  }
  return true;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
