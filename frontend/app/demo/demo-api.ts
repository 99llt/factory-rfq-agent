import type {
  DemoAttachment,
  DemoClientSession,
  DemoGateway,
  DemoMessage,
  DemoSnapshot,
  DemoSummary,
} from "./demo-contracts";

type Json = Record<string, unknown>;

const configuredBaseUrl = (
  process.env.NEXT_PUBLIC_FACTORY_DEMO_API_URL
  ?? ""
).replace(/\/$/, "");

if (process.env.NODE_ENV === "production" && !configuredBaseUrl) {
  throw new Error("NEXT_PUBLIC_FACTORY_DEMO_API_URL is required for a production demo build.");
}

function baseUrl(): string {
  if (configuredBaseUrl) return configuredBaseUrl;
  if (typeof window !== "undefined") return `${window.location.protocol}//${window.location.hostname}:8010`;
  return "http://127.0.0.1:8010";
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${baseUrl()}${path}`, init);
  } catch (error) {
    throw new Error(error instanceof Error ? `无法连接演示服务：${error.message}` : "无法连接演示服务");
  }
  if (!response.ok) {
    let message = `演示服务请求失败（${response.status}）`;
    try {
      const payload = await response.json() as Json;
      if (typeof payload.detail === "string") message = payload.detail;
    } catch { /* keep the stable fallback */ }
    throw new Error(message);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

const auth = (token: string): HeadersInit => ({ Authorization: `Bearer ${token}` });
const json = (value: unknown): BodyInit => JSON.stringify(value);

function mapSummary(raw: Json | null): DemoSummary | null {
  if (!raw) return null;
  return {
    recognized: ((raw.recognized as Json[] | undefined) ?? []).map((item) => ({
      field: String(item.field),
      value: String(item.value),
      status: item.status === "conflict" ? "conflict" : "candidate",
    })),
    missingCustomerFields: ((raw.missing_customer_fields as unknown[]) ?? []).map(String),
    factoryDataGaps: ((raw.factory_data_gaps as unknown[]) ?? []).map(String),
    result: String(raw.result ?? "reply"),
  };
}

function mapAttachment(raw: Json): DemoAttachment {
  const analysis = raw.analysis as Json | null;
  return {
    id: String(raw.id),
    filename: String(raw.filename),
    mediaType: String(raw.media_type),
    sizeBytes: Number(raw.size_bytes),
    sha256: String(raw.sha256),
    analysis: analysis ? {
      disposition: String(analysis.disposition),
      requiresOwnerReview: Boolean(analysis.requires_owner_review),
      facts: ((analysis.facts as Json[] | undefined) ?? []).map((fact) => ({
        kind: String(fact.kind),
        value: String(fact.value),
        requirementField: fact.requirement_field === null ? null : String(fact.requirement_field),
        confidence: Number(fact.confidence),
        evidenceRef: String(fact.evidence_ref),
      })),
      blockerCodes: ((analysis.blocker_codes as unknown[]) ?? []).map(String),
      warnings: ((analysis.warnings as unknown[]) ?? []).map(String),
      parserVersion: String(analysis.parser_version),
      pagesProcessed: Number(analysis.pages_processed),
    } : null,
  };
}

function mapMessage(raw: Json): DemoMessage {
  const feedback = raw.feedback as Json | null;
  return {
    id: String(raw.id),
    sender: raw.sender === "customer" ? "customer" : "agent",
    body: String(raw.body),
    sentAt: String(raw.sent_at),
    runId: raw.run_id === null ? null : String(raw.run_id),
    summary: mapSummary(raw.summary as Json | null),
    attachments: ((raw.attachments as Json[] | undefined) ?? []).map(mapAttachment),
    feedback: feedback ? {
      verdict: feedback.verdict === "incorrect" ? "incorrect" : feedback.verdict === "partial" ? "partial" : "correct",
      note: String(feedback.note ?? ""),
    } : null,
  };
}

function mapSnapshot(raw: Json): DemoSnapshot {
  return {
    sessionId: String(raw.session_id),
    expiresAt: String(raw.expires_at),
    messageLimit: Number(raw.message_limit),
    messages: ((raw.messages as Json[] | undefined) ?? []).map(mapMessage),
    closed: Boolean(raw.closed),
  };
}

async function fileSha256(file: File): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export const demoGateway: DemoGateway = {
  async createSession(): Promise<DemoClientSession> {
    const raw = await request<Json>("/api/v1/demo/sessions", { method: "POST" });
    return { token: String(raw.session_token), snapshot: mapSnapshot(raw.snapshot as Json) };
  },
  async loadSession(token) {
    return mapSnapshot(await request<Json>("/api/v1/demo/session", { headers: auth(token) }));
  },
  async clearSession(token) {
    await request<void>("/api/v1/demo/session", { method: "DELETE", headers: auth(token) });
  },
  async deleteAttachment(token, attachmentId) {
    await request<void>(`/api/v1/demo/attachments/${encodeURIComponent(attachmentId)}`, {
      method: "DELETE",
      headers: auth(token),
    });
  },
  async sendMessage(token, input) {
    return mapSnapshot(await request<Json>("/api/v1/demo/messages", {
      method: "POST",
      headers: { ...auth(token), "Content-Type": "application/json" },
      body: json({ body: input.body, attachment_ids: input.attachmentIds }),
    }));
  },
  async uploadAttachment(token, file) {
    const form = new FormData();
    form.append("file", file, file.name);
    return mapAttachment(await request<Json>("/api/v1/demo/attachments", {
      method: "POST",
      headers: { ...auth(token), "X-Content-SHA256": await fileSha256(file) },
      body: form,
    }));
  },
  async evaluate(token, input) {
    return mapSnapshot(await request<Json>("/api/v1/demo/feedback", {
      method: "POST",
      headers: { ...auth(token), "Content-Type": "application/json" },
      body: json({ run_id: input.runId, verdict: input.verdict, note: input.note }),
    }));
  },
};
