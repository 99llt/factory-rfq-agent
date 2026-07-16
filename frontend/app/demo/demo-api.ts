import type {
  DemoAttachment,
  DemoClientSession,
  DemoDiagnostics,
  DemoGateway,
  DemoMessage,
  DemoSnapshot,
  DemoSummary,
} from "./demo-contracts";

type Json = Record<string, unknown>;

const nonNegativeInteger = (value: unknown): number => {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? Math.trunc(parsed) : 0;
};

const nullableNonNegativeInteger = (value: unknown): number | null => (
  value === null || value === undefined ? null : nonNegativeInteger(value)
);

const nullableString = (value: unknown): string | null => (
  typeof value === "string" && value.length > 0 ? value : null
);

const SAFE_STEP_ERROR_CODES = new Set([
  "input_policy_failed",
  "drawing_validation_failed",
  "model_call_failed",
  "response_validation_failed",
  "factory_tool_failed",
  "factory_tool_validation_failed",
  "planning_failed",
  "budget_failed",
  "policy_failed",
  "agent_step_failed",
  "verification_failed",
  "agent_loop_failed",
  "send_policy_failed",
  "agent_failed",
]);

const safeStepErrorCode = (value: unknown): string | null => (
  typeof value === "string" && SAFE_STEP_ERROR_CODES.has(value) ? value : null
);

async function request<T>(baseUrl: string, path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, init);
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

function mapDiagnostics(raw: Json | null | undefined): DemoDiagnostics | null {
  if (!raw) return null;
  const status = raw.status === "fallback" ? "fallback" : raw.status === "degraded" ? "degraded" : "completed";
  return {
    status,
    failureStage: nullableString(raw.failure_stage),
    modelCallCount: nonNegativeInteger(raw.model_call_count),
    modelMode: nullableString(raw.model_mode),
    inputTokens: nonNegativeInteger(raw.input_tokens),
    outputTokens: nonNegativeInteger(raw.output_tokens),
    formatRetryUsed: Boolean(raw.format_retry_used),
    thinkingReviewUsed: Boolean(raw.thinking_review_used),
    degradedMode: Boolean(raw.degraded_mode),
    fallbackCode: nullableString(raw.fallback_code),
    steps: ((raw.steps as Json[] | undefined) ?? []).slice(0, 64).map((step) => ({
      node: String(step.node ?? "unknown"),
      status: step.status === "succeeded" || step.status === "failed" || step.status === "superseded"
        ? step.status
        : "unknown",
      durationMs: nullableNonNegativeInteger(step.duration_ms),
      attempt: nullableNonNegativeInteger(step.attempt),
      errorCode: safeStepErrorCode(step.error_code),
    })),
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
    diagnostics: mapDiagnostics(raw.diagnostics as Json | null | undefined),
  };
}

function mapSnapshot(raw: Json): DemoSnapshot {
  const processingStatus = raw.processing_status === "pending"
    ? "pending"
    : raw.processing_status === "running"
      ? "running"
      : raw.processing_status === "failed"
        ? "failed"
        : raw.processing_status === "completed"
          ? "completed"
          : "idle";
  return {
    sessionId: String(raw.session_id),
    expiresAt: String(raw.expires_at),
    messageLimit: Number(raw.message_limit),
    messages: ((raw.messages as Json[] | undefined) ?? []).map(mapMessage),
    closed: Boolean(raw.closed),
    linkedConversationId: nullableString(raw.linked_conversation_id),
    linkedMessageId: nullableString(raw.linked_message_id),
    linkedInquiryId: nullableString(raw.linked_inquiry_id),
    processingStatus,
  };
}

async function fileSha256(file: File): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function createDemoGateway(rawBaseUrl: string): DemoGateway {
  const baseUrl = rawBaseUrl.replace(/\/$/, "");
  if (!/^https?:\/\//.test(baseUrl)) throw new Error("Demo API URL must be absolute.");
  return {
    async createSession(): Promise<DemoClientSession> {
      const raw = await request<Json>(baseUrl, "/api/v1/demo/sessions", { method: "POST" });
      return { token: String(raw.session_token), snapshot: mapSnapshot(raw.snapshot as Json) };
    },
    async loadSession(token) {
      return mapSnapshot(await request<Json>(baseUrl, "/api/v1/demo/session", { headers: auth(token) }));
    },
    async clearSession(token) {
      await request<void>(baseUrl, "/api/v1/demo/session", { method: "DELETE", headers: auth(token) });
    },
    async deleteAttachment(token, attachmentId) {
      await request<void>(baseUrl, `/api/v1/demo/attachments/${encodeURIComponent(attachmentId)}`, {
        method: "DELETE",
        headers: auth(token),
      });
    },
    async sendMessage(token, input) {
      return mapSnapshot(await request<Json>(baseUrl, "/api/v1/demo/messages", {
        method: "POST",
        headers: { ...auth(token), "Content-Type": "application/json" },
        body: json({
          body: input.body,
          attachment_ids: input.attachmentIds,
          client_message_id: input.clientMessageId,
        }),
      }));
    },
    async uploadAttachment(token, file) {
      const form = new FormData();
      form.append("file", file, file.name);
      return mapAttachment(await request<Json>(baseUrl, "/api/v1/demo/attachments", {
        method: "POST",
        headers: { ...auth(token), "X-Content-SHA256": await fileSha256(file) },
        body: form,
      }));
    },
    async evaluate(token, input) {
      return mapSnapshot(await request<Json>(baseUrl, "/api/v1/demo/feedback", {
        method: "POST",
        headers: { ...auth(token), "Content-Type": "application/json" },
        body: json({ run_id: input.runId, verdict: input.verdict, note: input.note }),
      }));
    },
  };
}
