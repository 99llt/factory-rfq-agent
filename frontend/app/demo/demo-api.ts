import type {
  DemoAttachment,
  DemoClientSession,
  DemoDiagnostics,
  DemoDrawingAnalysis,
  DemoDrawingTechnicalStatus,
  DemoGateway,
  DemoMessage,
  DemoSnapshot,
  DemoSummary,
} from "./demo-contracts";
import { fileSha256 } from "./demo-pending";

type Json = Record<string, unknown>;

export class DemoApiError extends Error {
  constructor(message: string, readonly status: number | null) {
    super(message);
    this.name = "DemoApiError";
  }
}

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
    throw new DemoApiError(
      error instanceof Error ? `无法连接演示服务：${error.message}` : "无法连接演示服务",
      null,
    );
  }
  if (!response.ok) {
    let message = `演示服务请求失败（${response.status}）`;
    try {
      const payload = await response.json() as Json;
      if (typeof payload.detail === "string") message = payload.detail;
    } catch { /* keep the stable fallback */ }
    throw new DemoApiError(message, response.status);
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

function drawingTechnicalStatus(value: unknown): DemoDrawingTechnicalStatus {
  if (value === "verified" || value === "conflict" || value === "unsupported") return value;
  return "uncertain";
}

function mapDrawingAnalysis(raw: Json): DemoDrawingAnalysis {
  const summary = raw.summary as Json | null;
  const rawStatus = raw.status;
  const status = rawStatus === "running" || rawStatus === "succeeded" || rawStatus === "failed"
    ? rawStatus
    : "queued";
  return {
    id: String(raw.id),
    status,
    errorCode: nullableString(raw.error_code),
    reused: Boolean(raw.reused),
    attachments: ((raw.attachments as Json[] | undefined) ?? []).map((item) => ({
      attachmentId: String(item.attachment_id),
      filename: String(item.filename),
      role: item.role === "supplementary_drawing" || item.role === "companion_model"
        ? item.role
        : "primary_drawing",
    })),
    summary: summary ? {
      technicalStatus: drawingTechnicalStatus(summary.technical_status),
      facts: ((summary.facts as Json[] | undefined) ?? []).map((fact) => ({
        kind: String(fact.kind),
        value: String(fact.value),
        confidence: Number(fact.confidence),
        technicalStatus: drawingTechnicalStatus(fact.technical_status),
        evidenceRefs: ((fact.evidence_refs as Json[] | undefined) ?? []).map((evidence) => {
          const bbox = evidence.normalized_bbox;
          return {
            attachmentId: String(evidence.attachment_id),
            page: nonNegativeInteger(evidence.page),
            ref: String(evidence.ref),
            normalizedBbox: Array.isArray(bbox) && bbox.length === 4
              ? bbox.map(Number) as [number, number, number, number]
              : null,
          };
        }),
      })),
      issues: ((summary.issues as Json[] | undefined) ?? []).map((issue) => ({
        code: String(issue.code),
        technicalStatus: drawingTechnicalStatus(issue.technical_status),
        severity: issue.severity === "blocker" || issue.severity === "info" ? issue.severity : "warning",
        affectedField: nullableString(issue.affected_field),
        attachmentId: nullableString(issue.attachment_id),
        candidateValues: ((issue.candidate_values as unknown[]) ?? []).map(String),
        evidenceRefs: ((issue.evidence_refs as unknown[]) ?? []).map(String),
      })),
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
    drawingAnalysis: raw.drawing_analysis
      ? mapDrawingAnalysis(raw.drawing_analysis as Json)
      : null,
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
          ...(input.drawingAnalysisId ? { drawing_analysis_id: input.drawingAnalysisId } : {}),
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
    async startDrawingAnalysis(token, input) {
      return mapDrawingAnalysis(await request<Json>(baseUrl, "/api/v1/demo/drawing-analyses", {
        method: "POST",
        headers: { ...auth(token), "Content-Type": "application/json" },
        body: json({
          client_analysis_id: input.clientAnalysisId,
          attachments: input.attachments.map((item) => ({
            attachment_id: item.attachmentId,
            role: item.role,
          })),
        }),
      }));
    },
    async loadDrawingAnalysis(token, analysisId) {
      return mapDrawingAnalysis(await request<Json>(
        baseUrl,
        `/api/v1/demo/drawing-analyses/${encodeURIComponent(analysisId)}`,
        { headers: auth(token) },
      ));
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
