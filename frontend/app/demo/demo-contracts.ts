export type DemoSender = "customer" | "agent";
export type DemoVerdict = "correct" | "partial" | "incorrect";

export interface DemoRecognizedRequirement {
  field: string;
  value: string;
  status: "candidate" | "conflict";
}

export interface DemoSummary {
  recognized: DemoRecognizedRequirement[];
  missingCustomerFields: string[];
  factoryDataGaps: string[];
  result: string;
}

export interface DemoDrawingFact {
  kind: string;
  value: string;
  requirementField: string | null;
  confidence: number;
  evidenceRef: string;
}

export interface DemoAttachment {
  id: string;
  filename: string;
  mediaType: string;
  sizeBytes: number;
  analysis: {
    disposition: string;
    requiresOwnerReview: boolean;
    facts: DemoDrawingFact[];
    blockerCodes: string[];
    warnings: string[];
    parserVersion: string;
    pagesProcessed: number;
  } | null;
}

export type DemoDrawingRole = "primary_drawing" | "supplementary_drawing" | "companion_model";
export type DemoDrawingTaskStatus = "queued" | "running" | "succeeded" | "failed";
export type DemoDrawingTechnicalStatus = "verified" | "uncertain" | "conflict" | "unsupported";

export interface DemoDrawingEvidenceRef {
  attachmentId: string;
  page: number;
  ref: string;
  normalizedBbox: [number, number, number, number] | null;
}

export interface DemoDrawingSummaryFact {
  kind: string;
  value: string;
  confidence: number;
  technicalStatus: DemoDrawingTechnicalStatus;
  evidenceRefs: DemoDrawingEvidenceRef[];
}

export interface DemoDrawingIssue {
  code: string;
  technicalStatus: DemoDrawingTechnicalStatus;
  severity: "info" | "warning" | "blocker";
  affectedField: string | null;
  attachmentId: string | null;
  candidateValues: string[];
  evidenceRefs: string[];
}

export interface DemoDrawingAnalysisSummary {
  technicalStatus: DemoDrawingTechnicalStatus;
  facts: DemoDrawingSummaryFact[];
  issues: DemoDrawingIssue[];
}

export interface DemoDrawingAnalysis {
  id: string;
  status: DemoDrawingTaskStatus;
  errorCode: string | null;
  reused: boolean;
  attachments: Array<{ attachmentId: string; filename: string; role: DemoDrawingRole }>;
  summary: DemoDrawingAnalysisSummary | null;
}

export interface DemoFeedback {
  verdict: DemoVerdict;
  note: string;
}

export type DemoDiagnosticStatus = "completed" | "degraded" | "fallback";
export type DemoDiagnosticStepStatus = "succeeded" | "failed" | "superseded" | "unknown";

export interface DemoDiagnosticStep {
  node: string;
  status: DemoDiagnosticStepStatus;
  durationMs: number | null;
  attempt: number | null;
  errorCode: string | null;
}

export interface DemoDiagnostics {
  status: DemoDiagnosticStatus;
  failureStage: string | null;
  modelCallCount: number;
  modelMode: string | null;
  inputTokens: number;
  outputTokens: number;
  formatRetryUsed: boolean;
  thinkingReviewUsed: boolean;
  degradedMode: boolean;
  fallbackCode: string | null;
  steps: DemoDiagnosticStep[];
}

export interface DemoMessage {
  id: string;
  sender: DemoSender;
  body: string;
  sentAt: string;
  runId: string | null;
  summary: DemoSummary | null;
  attachments: DemoAttachment[];
  drawingAnalysis: DemoDrawingAnalysis | null;
  feedback: DemoFeedback | null;
  diagnostics: DemoDiagnostics | null;
}

export interface DemoSnapshot {
  sessionId: string;
  expiresAt: string;
  messageLimit: number;
  messages: DemoMessage[];
  closed: boolean;
  linkedConversationId: string | null;
  linkedMessageId: string | null;
  linkedInquiryId: string | null;
  processingStatus: "idle" | "pending" | "running" | "completed" | "failed";
}

export interface DemoClientSession {
  token: string;
  snapshot: DemoSnapshot;
}

export interface DemoGateway {
  createSession(): Promise<DemoClientSession>;
  loadSession(token: string): Promise<DemoSnapshot>;
  clearSession(token: string): Promise<void>;
  deleteAttachment(token: string, attachmentId: string): Promise<void>;
  sendMessage(token: string, input: { body: string; attachmentIds: string[]; clientMessageId: string; drawingAnalysisId?: string | null }): Promise<DemoSnapshot>;
  uploadAttachment(token: string, file: File): Promise<DemoAttachment>;
  startDrawingAnalysis(token: string, input: { clientAnalysisId: string; attachments: Array<{ attachmentId: string; role: DemoDrawingRole }> }): Promise<DemoDrawingAnalysis>;
  loadDrawingAnalysis(token: string, analysisId: string): Promise<DemoDrawingAnalysis>;
  evaluate(token: string, input: { runId: string; verdict: DemoVerdict; note: string }): Promise<DemoSnapshot>;
}
