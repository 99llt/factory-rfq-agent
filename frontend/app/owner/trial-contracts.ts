/** UI-independent contract between the trial console and its backend adapter. */

export type TrialView = "conversation" | "inquiry" | "owner" | "quote" | "runs" | "usage";
export type EvaluationVerdict = "correct" | "partial" | "incorrect";
export type InquirySourceChannel = "internal_trial" | "customer_demo";
export type RequirementField =
  | "part_or_use"
  | "material"
  | "quantity"
  | "process"
  | "tolerance"
  | "surface_treatment"
  | "delivery"
  | "drawing_unit"
  | "weight_unit"
  | "thread_spec";

export interface OwnerSession {
  accessToken: string;
  ownerName: string;
}

export interface RequirementEvidence {
  messageId: string;
  quote: string;
  receivedAt: string;
  drawingReference: string | null;
}

export interface CandidateRequirement {
  id: string;
  field: RequirementField;
  value: string;
  status: "candidate" | "confirmed" | "unknown" | "conflict";
  sourceKind: "customer_message" | "drawing";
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
  sourceChannel: InquirySourceChannel;
  customerLabel: string;
  version: number;
  clarificationAttempts: number;
  missingFields: RequirementField[];
  messages: TrialMessage[];
  candidates: CandidateRequirement[];
  drawingAnalyses: StoredDrawingAnalysis[];
  activeDrawingAnalysisRevision: DrawingAnalysisRevisionSummary | null;
  drawingAnalysisRevisionHistory: DrawingAnalysisRevisionSummary[];
  manufacturingAnalysis: ManufacturingAnalysis | null;
  ownerQuoteWorkspace: OwnerQuoteWorkspace | null;
}

export type ManufacturingQuoteStatus =
  | "preliminary_ready"
  | "formal_blocked"
  | "formal_ready"
  | "manual_required";

export interface ManufacturingProcessStep {
  key: string;
  label: string;
  basis: string;
  evidenceRefs: string[];
}

export interface ManufacturingCostDriver {
  key: string;
  label: string;
  reason: string;
  impact: string;
  evidenceRefs: string[];
}

export interface ManufacturingRisk {
  key: string;
  title: string;
  whyImportant: string;
  impact: string;
  handling: string;
  severity: string;
  evidenceRefs: string[];
}

export type ManualWorkType =
  | "customer_question"
  | "internal_engineering"
  | "quick_confirm"
  | "system_retry"
  | "hidden"
  | "quote_blocker";

export interface ManualWorkItem {
  key: string;
  workType: ManualWorkType;
  title: string;
  detail: string;
  priority: number;
  ownerActionRequired: boolean;
  state: "open" | "auto_handled" | "hidden";
  evidenceRefs: string[];
}

export interface ManufacturingAnalysis {
  id: string;
  caseFingerprint: string;
  moduleVersion: string;
  knowledgeVersion: string;
  createdAt: string;
  coreConclusions: string[];
  processRoute: ManufacturingProcessStep[];
  costDrivers: ManufacturingCostDriver[];
  risks: ManufacturingRisk[];
  missingInputs: string[];
  customerQuestions: string[];
  internalReviews: string[];
  autoHandled: string[];
  quoteStatus: ManufacturingQuoteStatus;
  recommendedReply: string;
  evidenceRefs: string[];
  ownerActionCount: number;
  manualWorkItems: ManualWorkItem[];
}

export type OwnerWorkspaceFreshness = "fresh" | "recomputing" | "stale";
export type CostDataCompleteness = "none" | "partial" | "complete";

export interface OwnerQuoteIssue {
  issueKey: string;
  sourceKey: string;
  sourceKeys: string[];
  title: string;
  detail: string;
  priority: number;
  evidenceRefs: string[];
  status: "pending_send" | "waiting_customer" | null;
}

export interface OwnerQuoteCostDriver {
  issueKey: string;
  sourceKey: string;
  label: string;
  reason: string;
  impact: string;
  evidenceRefs: string[];
}

export interface OwnerQuoteRisk {
  issueKey: string;
  sourceKey: string;
  title: string;
  whyImportant: string;
  impact: string;
  handling: string;
  severity: string;
  evidenceRefs: string[];
}

export interface OwnerQuoteWorkspace {
  analysisId: string;
  conversationId: string;
  inquiryId: string | null;
  caseFingerprint: string;
  freshness: OwnerWorkspaceFreshness;
  freshnessReason: string | null;
  quoteStatus: ManufacturingQuoteStatus;
  quantity: number | null;
  requestedDelivery: string | null;
  currency: string;
  suggestedUnitPrice: number | null;
  suggestedTotalPrice: number | null;
  targetMarginRate: number | null;
  expectedMarginRate: number | null;
  costDataCompleteness: CostDataCompleteness;
  partSummary?: PartSummary | null;
  processSummary: string;
  deliveryImpact: string;
  coreConclusions: string[];
  missingInputs: string[];
  costDrivers: OwnerQuoteCostDriver[];
  risks: OwnerQuoteRisk[];
  quoteBlockers: OwnerQuoteIssue[];
  customerQuestions: OwnerQuoteIssue[];
  internalReviews: OwnerQuoteIssue[];
  nextActions: OwnerQuoteIssue[];
  recommendedReply: string;
  recommendedReplyQuestionKeys: string[];
  technicalTrace: {
    available: boolean;
    counts: Record<string, number>;
  };
  canSendRecommendedReply: boolean;
  canGenerateQuote: boolean;
  canApproveQuote: boolean;
}

export interface DrawingAnalysisRevisionProvenance {
  analyzer: string;
  model: string;
  prompt: string;
  verifier: string;
  policy: string;
}

export interface DrawingAnalysisRevisionSummary {
  id: string;
  messageId: string;
  version: number;
  recordedAt: string;
  sourceTaskId: string | null;
  sourceReportId: string | null;
  supersedesRevisionId: string | null;
  provenance: DrawingAnalysisRevisionProvenance;
  attachmentCount: number;
  factCount: number;
  reviewItemCount: number;
  inheritedCount: number;
  invalidatedCount: number;
  openReviewCount: number;
  reanalysisPending: boolean;
  isActive: boolean;
}

export interface DrawingAnalysisRevisionDetail {
  revision: DrawingAnalysisRevisionSummary;
  analyses: StoredDrawingAnalysis[];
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
  manualWorkType: ManualWorkType;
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

export interface InquirySummary {
  conversationId: string;
  inquiryId: string | null;
  customerLabel: string;
  sourceChannel: InquirySourceChannel;
  operatingMode: string;
  status: string;
  openedAt: string | null;
  lastActivityAt: string | null;
  lastMessagePreview: string | null;
  openTaskCount: number;
  unconfirmedCandidateCount: number;
  hasDrawingReview: boolean;
  runCount: number;
}

export interface TrialSnapshot {
  inquiry: TrialInquiry | null;
  inquiries: InquirySummary[];
  selectedConversationId: string | null;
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

export interface UploadedAttachment {
  id: string;
  filename: string;
  mediaType: string;
  sizeBytes: number;
  sha256: string;
}

export type DrawingDisposition = "analyzed" | "review_required" | "unsupported" | "failed";

export interface DrawingFact {
  kind: string;
  value: string;
  confidence: number;
  page: number;
  evidenceText: string;
  evidenceKind: string;
  evidenceReference: string;
  normalizedBoundingBox: [number, number, number, number] | null;
  requiresOwnerConfirmation: boolean;
}

export interface DrawingAnalysis {
  attachmentId: string;
  attachmentSha256: string;
  disposition: DrawingDisposition;
  facts: DrawingFact[];
  blockerCodes: string[];
  warnings: string[];
  parserVersion: string;
  pagesProcessed: number;
  requiresOwnerReview: boolean;
}

/** Compact, append-only drawing result returned with a persisted inquiry snapshot. */
export interface StoredDrawingFact {
  kind: string;
  value: string;
  confidence: number;
  evidenceReference: string;
  requiresOwnerConfirmation: boolean;
  evidence: StoredDrawingEvidence | null;
}

export interface StoredDrawingEvidence {
  page: number;
  line: number | null;
  kind: string;
  excerpt: string;
  normalizedBoundingBox: [number, number, number, number] | null;
}

export interface StoredDrawingReviewEvidence extends StoredDrawingEvidence {
  reference: string;
  attachmentId: string;
  attachmentSha256: string;
}

export interface StoredDrawingReviewCandidate {
  id: string;
  value: string;
  confidence: number | null;
  subjectRef: string | null;
  subjectLabel: string | null;
  subjectStatus: "unknown" | "hint" | "confirmed";
  evidence: StoredDrawingReviewEvidence[];
}

export type DrawingReviewResolutionMode =
  | "choose_one"
  | "accept_candidates"
  | "confirm_candidate"
  | "manual_only";

export type DrawingReviewDecisionAction =
  | "choose"
  | "accept_candidates"
  | "ignore"
  | "manual_value"
  | "assign_scope"
  | "unable_to_determine";

export type DrawingReviewState = "open" | "resolved" | "unable_to_determine";

export interface DrawingReviewAcceptedCandidate {
  candidateId: string;
  subjectRef?: string | null;
  subjectLabel?: string | null;
}

export interface DrawingReviewDecision {
  id: string;
  commandId: string;
  action: DrawingReviewDecisionAction;
  candidateId: string | null;
  resolvedValue: string | null;
  acceptedCandidates: DrawingReviewAcceptedCandidate[];
  subjectRef: string | null;
  note: string;
  decidedBy: string;
  decidedAt: string;
  supersedesDecisionId: string | null;
  analysisRevisionId: string | null;
  inheritedFromDecisionId: string | null;
}

export interface DrawingReviewDecisionInput {
  commandId: string;
  messageId: string;
  reviewItemId: string;
  expectedAnalysisRevisionId: string;
  action: DrawingReviewDecisionAction;
  candidateId?: string | null;
  acceptedCandidates?: DrawingReviewAcceptedCandidate[];
  manualValue?: string | null;
  subjectRef?: string | null;
  note?: string;
}

export interface StoredDrawingReviewItem {
  id: string;
  reviewType: "uncertain" | "conflict" | "unsupported";
  code: string;
  severity: string;
  affectedField: string | null;
  relation: string | null;
  resolutionMode: DrawingReviewResolutionMode | null;
  candidates: StoredDrawingReviewCandidate[];
  evidenceRefs: string[];
  page: number | null;
  occurrenceCount: number | null;
  reasonCodes: string[];
  state: DrawingReviewState;
  affectsQuote: boolean;
  blocksQuote: boolean;
  currentDecision: DrawingReviewDecision | null;
  decisionHistory: DrawingReviewDecision[];
}

export interface QuoteCostLine {
  key: string;
  label: string;
  amountPerPieceCny: number | null;
  amountTotalCny: number | null;
  source: "knowledge" | "estimated" | "owner" | "missing";
  note: string | null;
}

export interface QuoteEstimate {
  currency: "CNY";
  quantity: number | null;
  lines: QuoteCostLine[];
  suggestedMinCny: number | null;
  suggestedMaxCny: number | null;
  marginNote: string | null;
  missingInputs: string[];
  status: "draft" | "ready" | "blocked";
}

export interface PartSummarySection {
  key: string;
  title: string;
  lines: string[];
  suggested: boolean;
  evidenceRefs: string[];
}

export interface PartSummary {
  partName: string | null;
  drawingNumber: string | null;
  revision: string | null;
  sections: PartSummarySection[];
}

export interface StoredDrawingAnalysis {
  messageId: string;
  analysisRevisionId: string | null;
  attachmentId: string;
  attachmentSha256: string;
  disposition: DrawingDisposition;
  partSummary?: PartSummary | null;
  facts: StoredDrawingFact[];
  reviewItems: StoredDrawingReviewItem[];
  blockerCodes: string[];
  warnings: string[];
  parserVersion: string;
  pagesProcessed: number;
  requiresOwnerReview: boolean;
  schemaVersion: number;
  quoteEstimate?: QuoteEstimate | null;
}

export interface TrialConsoleGateway {
  authenticate(input: { password: string }): Promise<OwnerSession>;
  loadWorkspace(token: string, conversationId?: string | null): Promise<TrialSnapshot>;
  uploadAttachment(token: string, input: { file: File; customerRef: string }): Promise<UploadedAttachment>;
  analyzeDrawing(token: string, input: { commandId: string; attachmentId: string; customerRef: string }): Promise<DrawingAnalysis>;
  sendCustomerMessage(token: string, input: { commandId: string; conversationId: string | null; body: string; attachmentIds: string[] }): Promise<TrialSnapshot>;
  sendOwnerReply(token: string, input: { commandId: string; conversationId: string; manufacturingAnalysisId: string; expectedCaseFingerprint: string; body: string; ownerConfirmed: true; manufacturingQuestionKeys: string[] }): Promise<TrialSnapshot>;
  resolveManufacturingWork(token: string, input: { commandId: string; manufacturingAnalysisId: string; expectedCaseFingerprint: string; workItemKeys: string[]; note: string }): Promise<TrialSnapshot>;
  decideDrawingReview(token: string, input: DrawingReviewDecisionInput): Promise<TrialSnapshot>;
  requestDrawingReanalysis(token: string, input: { commandId: string; messageId: string; expectedAnalysisRevisionId: string }): Promise<TrialSnapshot>;
  fetchDrawingEvidenceImage(token: string, input: { messageId: string; analysisRevisionId: string; evidenceReference: string; mode: "crop" | "page" }): Promise<Blob>;
  loadDrawingAnalysisRevision(token: string, input: { messageId: string; analysisRevisionId: string }): Promise<DrawingAnalysisRevisionDetail>;
  confirmCandidate(token: string, input: { commandId: string; inquiryId: string; candidateId: string; expectedVersion: number }): Promise<TrialSnapshot>;
  submitManualQuote(token: string, input: { commandId: string; inquiryId: string; expectedVersion: number; amount: string; currency: "CNY"; validDays: number; note: string }): Promise<TrialSnapshot>;
  approveQuote(token: string, input: { commandId: string; inquiryId: string; taskId: string; expectedVersion: number; note: string }): Promise<TrialSnapshot>;
  confirmCustomerAcceptance(token: string, input: { commandId: string; inquiryId: string; taskId: string; expectedVersion: number }): Promise<TrialSnapshot>;
  approveProduction(token: string, input: { commandId: string; inquiryId: string; taskId: string; expectedVersion: number; note: string }): Promise<TrialSnapshot>;
  evaluateResponse(token: string, input: EvaluateResponseInput): Promise<TrialSnapshot>;
  replayRun(token: string, input: { commandId: string; runId: string; mode: "dry-run"; targetVersion: "current" }): Promise<ReplayResult>;
}
