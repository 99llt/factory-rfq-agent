/** UI-independent contract between the trial console and its backend adapter. */

export type TrialView = "conversation" | "inquiry" | "owner" | "runs";
export type EvaluationVerdict = "correct" | "partial" | "incorrect";
export type RequirementField =
  | "part_or_use"
  | "material"
  | "quantity"
  | "tolerance"
  | "surface_treatment"
  | "delivery";

export interface OwnerSession {
  accessToken: string;
  ownerName: string;
}

export interface RequirementEvidence {
  messageId: string;
  quote: string;
  receivedAt: string;
}

export interface CandidateRequirement {
  id: string;
  field: RequirementField;
  value: string;
  status: "candidate" | "confirmed" | "unknown" | "conflict";
  confidence: number | null;
  version: number;
  conflictingValues: string[];
  evidence: RequirementEvidence[];
}

export interface ResponseEvaluation {
  verdict: EvaluationVerdict;
}

export interface TrialMessage {
  id: string;
  sender: "customer" | "agent" | "owner" | "system";
  body: string;
  sentAt: string;
  agentRunId: string | null;
  evaluation: ResponseEvaluation | null;
}

export interface TrialInquiry {
  id: string;
  conversationId: string;
  customerLabel: string;
  version: number;
  clarificationAttempts: number;
  missingFields: RequirementField[];
  messages: TrialMessage[];
  candidates: CandidateRequirement[];
}

export type OwnerTaskKind =
  | "manual_handoff"
  | "manual_quote"
  | "quote_review"
  | "customer_acceptance"
  | "production_review";

export interface OwnerTask {
  id: string;
  kind: OwnerTaskKind;
  title: string;
  reason: string;
  createdAt: string;
  state: "open" | "completed" | "cancelled";
  evidenceSummary: string;
}

export interface EvidenceReference {
  label: string;
  reference: string;
  excerpt: string | null;
}

export interface NodeObservation {
  id: string;
  sequence: number;
  nodeName: string;
  nodeLabel: string;
  businessSummary: string;
  inputSummary: string;
  outputSummary: string;
  durationMs: number;
  inputTokens: number;
  outputTokens: number;
  model: string | null;
  toolName: string | null;
  errorCode: string | null;
  errorMessage: string | null;
  evidence: EvidenceReference[];
}

export interface AgentRun {
  id: string;
  status: "queued" | "running" | "completed" | "failed" | "superseded";
  actionLabel: string;
  durationMs: number;
  inputTokens: number;
  outputTokens: number;
  versions: { model: string; prompt: string; skills: string; rules: string; code: string };
  nodes: NodeObservation[];
}

export interface EvaluationMetrics {
  extractionAccuracy: number | null;
  duplicateQuestionRate: number | null;
  missedHandoffRate: number | null;
  p95LatencyMs: number | null;
  estimatedCostCny: number;
}

export interface ReplayComparison {
  baselineVersion: string;
  replayVersion: string;
  dimensions: Array<{
    label: string;
    baseline: string;
    current: string;
    outcome: "improved" | "same" | "regressed";
  }>;
}

export interface TrialSnapshot {
  inquiry: TrialInquiry | null;
  ownerTasks: OwnerTask[];
  runs: AgentRun[];
  metrics: EvaluationMetrics;
  workerState: "online" | "busy" | "offline";
}

export interface ExpectedCandidate {
  field: RequirementField;
  value: string;
}

export interface EvaluateResponseInput {
  commandId: string;
  runId: string;
  verdict: EvaluationVerdict;
  expectedAction: string | null;
  expectedFields: RequirementField[];
  expectedCandidates: ExpectedCandidate[];
  issueTags: string[];
  note: string;
}

export interface ReplayResult {
  snapshot: TrialSnapshot;
  comparison: ReplayComparison;
}

export interface TrialConsoleGateway {
  authenticate(input: { password: string }): Promise<OwnerSession>;
  loadWorkspace(token: string): Promise<TrialSnapshot>;
  sendCustomerMessage(token: string, input: { commandId: string; conversationId: string | null; body: string }): Promise<TrialSnapshot>;
  confirmCandidate(token: string, input: { commandId: string; inquiryId: string; candidateId: string; expectedVersion: number }): Promise<TrialSnapshot>;
  submitManualQuote(token: string, input: { commandId: string; inquiryId: string; expectedVersion: number; amount: string; currency: "CNY"; validDays: number; note: string }): Promise<TrialSnapshot>;
  approveQuote(token: string, input: { commandId: string; inquiryId: string; taskId: string; expectedVersion: number; note: string }): Promise<TrialSnapshot>;
  confirmCustomerAcceptance(token: string, input: { commandId: string; inquiryId: string; taskId: string; expectedVersion: number }): Promise<TrialSnapshot>;
  approveProduction(token: string, input: { commandId: string; inquiryId: string; taskId: string; expectedVersion: number; note: string }): Promise<TrialSnapshot>;
  evaluateResponse(token: string, input: EvaluateResponseInput): Promise<TrialSnapshot>;
  replayRun(token: string, input: { commandId: string; runId: string; mode: "dry-run"; targetVersion: "current" }): Promise<ReplayResult>;
}
