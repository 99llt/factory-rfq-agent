import type {
  AgentRun,
  CandidateRequirement,
  DrawingAnalysis,
  DrawingDisposition,
  DrawingAnalysisRevisionDetail,
  DrawingAnalysisRevisionSummary,
  DrawingReviewDecision,
  DrawingReviewDecisionAction,
  EvidenceReference,
  InquirySourceChannel,
  InquirySummary,
  ManufacturingAnalysis,
  NodeObservation,
  OwnerQuoteWorkspace,
  OwnerSession,
  OwnerTask,
  QuoteEstimate,
  ReplayComparison,
  RequirementEvidence,
  RequirementField,
  ResponseEvaluation,
  StoredDrawingAnalysis,
  TrialConsoleGateway,
  TrialInquiry,
  TrialMessage,
  TrialSnapshot,
  UploadedAttachment,
} from "./trial-contracts";
import { sha256Hex } from "../sha256";

export const backendCapabilities = {
  health: "ready",
  getInquiry: "ready",
  inquiryCommands: "ready",
  uploadInquiryAttachment: "ready",
  drawingAnalysis: "ready",
  trialWorkspace: "ready",
  listInquiries: "planned",
  listWorkItems: "planned",
  knowledgeDocuments: "ready",
  factoryCatalog: "planned",
} as const;

const DEFAULT_API_BASE = "http://127.0.0.1:8000";
const configuredApiBase = process.env.NEXT_PUBLIC_FACTORY_API_URL ?? DEFAULT_API_BASE;

type Fetch = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export interface GatewayOptions {
  baseUrl?: string;
  fetch?: Fetch;
  pollIntervalMs?: number;
  pollTimeoutMs?: number;
}

interface BackendOwnerSession {
  access_token: string;
  token_type: string;
  owner_name?: string;
}

interface BackendRequirementEvidence {
  message_id: string;
  quote: string;
  received_at: string;
  drawing_evidence_ref?: string | null;
}

interface BackendCandidateRequirement {
  id: string;
  field: string;
  value: string;
  status: CandidateRequirement["status"];
  source_kind?: CandidateRequirement["sourceKind"];
  confidence: number | null;
  version: number;
  conflicting_values: string[];
  evidence: BackendRequirementEvidence[];
}

interface BackendTrialMessage {
  id: string;
  sender: TrialMessage["sender"];
  body: string;
  sent_at: string;
  agent_run_id: string | null;
  evaluation: ResponseEvaluation | null;
}

interface BackendTrialInquiry {
  id: string;
  conversation_id: string;
  source_channel: InquirySourceChannel;
  customer_label: string;
  version: number;
  clarification_attempts: number;
  missing_fields: string[];
  messages: BackendTrialMessage[];
  candidates: BackendCandidateRequirement[];
  drawing_analyses?: BackendStoredDrawingAnalysis[];
  active_drawing_analysis_revision?: BackendDrawingAnalysisRevisionSummary | null;
  drawing_analysis_revision_history?: BackendDrawingAnalysisRevisionSummary[];
  manufacturing_analysis?: BackendManufacturingAnalysis | null;
  owner_quote_workspace?: BackendOwnerQuoteWorkspace | null;
}

interface BackendManufacturingAnalysis {
  id: string;
  case_fingerprint: string;
  module_version: string;
  knowledge_version: string;
  created_at: string;
  core_conclusions: string[];
  process_route: Array<{ key: string; label: string; basis: string; evidence_refs: string[] }>;
  cost_drivers: Array<{ key: string; label: string; reason: string; impact: string; evidence_refs: string[] }>;
  risks: Array<{ key: string; title: string; why_important: string; impact: string; handling: string; severity: string; evidence_refs: string[] }>;
  missing_inputs: string[];
  customer_questions: string[];
  internal_reviews: string[];
  auto_handled: string[];
  quote_status: ManufacturingAnalysis["quoteStatus"];
  recommended_reply: string;
  evidence_refs: string[];
  owner_action_count?: number;
  manual_work_items?: Array<{
    key: string;
    work_type: ManufacturingAnalysis["manualWorkItems"][number]["workType"];
    title: string;
    detail: string;
    priority: number;
    owner_action_required: boolean;
    state: ManufacturingAnalysis["manualWorkItems"][number]["state"];
    evidence_refs: string[];
  }>;
}

interface BackendOwnerQuoteWorkspace {
  analysis_id: string;
  conversation_id: string;
  inquiry_id: string | null;
  case_fingerprint: string;
  freshness: OwnerQuoteWorkspace["freshness"];
  freshness_reason: string | null;
  quote_status: OwnerQuoteWorkspace["quoteStatus"];
  quantity: number | null;
  requested_delivery: string | null;
  currency: string;
  suggested_unit_price: number | null;
  suggested_total_price: number | null;
  target_margin_rate: number | null;
  expected_margin_rate: number | null;
  cost_data_completeness: OwnerQuoteWorkspace["costDataCompleteness"];
  process_summary: string;
  delivery_impact: string;
  core_conclusions: string[];
  missing_inputs: string[];
  cost_drivers: Array<{ issue_key: string; source_key: string; label: string; reason: string; impact: string; evidence_refs: string[] }>;
  risks: Array<{ issue_key: string; source_key: string; title: string; why_important: string; impact: string; handling: string; severity: string; evidence_refs: string[] }>;
  quote_blockers: BackendOwnerQuoteIssue[];
  customer_questions: BackendOwnerQuoteIssue[];
  internal_reviews: BackendOwnerQuoteIssue[];
  next_actions: BackendOwnerQuoteIssue[];
  recommended_reply: string;
  recommended_reply_question_keys?: string[];
  technical_trace: { available: boolean; counts: Record<string, number> };
  can_send_recommended_reply: boolean;
  can_generate_quote: boolean;
  can_approve_quote: boolean;
}

interface BackendOwnerQuoteIssue {
  issue_key: string;
  source_key: string;
  source_keys?: string[];
  title: string;
  detail: string;
  priority: number;
  evidence_refs: string[];
  status?: "pending_send" | "waiting_customer" | null;
}

interface BackendDrawingAnalysisRevisionSummary {
  id: string;
  message_id: string;
  version: number;
  recorded_at: string;
  source_task_id: string | null;
  source_report_id: string | null;
  supersedes_revision_id: string | null;
  provenance: {
    analyzer: string;
    model: string;
    prompt: string;
    verifier: string;
    policy: string;
  };
  attachment_count: number;
  fact_count: number;
  review_item_count: number;
  inherited_count: number;
  invalidated_count: number;
  open_review_count: number;
  reanalysis_pending?: boolean;
  is_active: boolean;
}

interface BackendDrawingAnalysisRevisionDetail {
  revision: BackendDrawingAnalysisRevisionSummary;
  analyses: BackendStoredDrawingAnalysis[];
}

interface BackendStoredDrawingFact {
  kind: string;
  value: string;
  confidence: number;
  evidence_ref: string;
  requires_owner_confirmation: boolean;
  evidence?: {
    page: number;
    line: number | null;
    kind: string;
    excerpt: string;
    normalized_bbox: [number, number, number, number] | null;
  } | null;
}

interface BackendStoredDrawingReviewEvidence {
  reference: string;
  attachment_id?: string;
  attachment_sha256?: string;
  page: number;
  line: number | null;
  kind: string;
  excerpt: string;
  normalized_bbox: [number, number, number, number] | null;
}

interface BackendStoredDrawingReviewCandidate {
  id: string;
  value: string;
  confidence: number | null;
  subject_ref?: string | null;
  subject_label?: string | null;
  subject_status?: "unknown" | "hint" | "confirmed";
  evidence: BackendStoredDrawingReviewEvidence[];
}

interface BackendDrawingReviewAcceptedCandidate {
  candidate_id: string;
  subject_ref?: string | null;
  subject_label?: string | null;
}

interface BackendDrawingReviewDecision {
  id: string;
  command_id: string;
  action: DrawingReviewDecisionAction;
  candidate_id: string | null;
  resolved_value: string | null;
  accepted_candidates?: BackendDrawingReviewAcceptedCandidate[];
  subject_ref: string | null;
  note: string;
  decided_by: string;
  decided_at: string;
  supersedes_decision_id: string | null;
  analysis_revision_id: string | null;
  inherited_from_decision_id: string | null;
}

interface BackendStoredDrawingReviewItem {
  id: string;
  review_type: "uncertain" | "conflict" | "unsupported";
  code: string;
  severity: string;
  affected_field: string | null;
  relation?: string | null;
  resolution_mode?: "choose_one" | "accept_candidates" | "confirm_candidate" | "manual_only" | null;
  candidates: BackendStoredDrawingReviewCandidate[];
  evidence_refs: string[];
  page: number | null;
  occurrence_count: number | null;
  reason_codes?: string[];
  state?: "open" | "resolved" | "unable_to_determine";
  affects_quote?: boolean;
  blocks_quote?: boolean;
  current_decision?: BackendDrawingReviewDecision | null;
  decision_history?: BackendDrawingReviewDecision[];
}

interface BackendQuoteCostLine {
  key: string;
  label: string;
  amount_per_piece_cny: number | null;
  amount_total_cny: number | null;
  source: "knowledge" | "estimated" | "owner" | "missing";
  note: string | null;
}

interface BackendQuoteEstimate {
  currency: "CNY";
  quantity: number | null;
  lines: BackendQuoteCostLine[];
  suggested_min_cny: number | null;
  suggested_max_cny: number | null;
  margin_note: string | null;
  missing_inputs: string[];
  status: "draft" | "ready" | "blocked";
}

interface BackendPartSummarySection {
  key: string;
  title: string;
  lines?: string[];
  suggested?: boolean;
  evidence_refs?: string[];
}

interface BackendPartSummary {
  part_name?: string | null;
  drawing_number?: string | null;
  revision?: string | null;
  sections?: BackendPartSummarySection[];
}

interface BackendStoredDrawingAnalysis {
  message_id: string;
  analysis_revision_id?: string | null;
  attachment_id: string;
  attachment_sha256: string;
  disposition: DrawingDisposition;
  part_summary?: BackendPartSummary | null;
  facts: BackendStoredDrawingFact[];
  review_items?: BackendStoredDrawingReviewItem[];
  blocker_codes: string[];
  warnings?: string[];
  parser_version: string;
  pages_processed?: number;
  requires_owner_review?: boolean;
  schema_version?: number;
  quote_estimate?: BackendQuoteEstimate | null;
}

interface BackendOwnerTask {
  id: string;
  kind: OwnerTask["kind"];
  work_type?: OwnerTask["manualWorkType"];
  title: string;
  reason: string;
  created_at: string;
  state: OwnerTask["state"];
  evidence_summary: string;
}

interface BackendEvidenceReference {
  label: string;
  reference: string;
  excerpt: string | null;
}

interface BackendNodeObservation {
  id: string;
  sequence: number;
  node_name: string;
  node_label: string;
  business_summary: string;
  input_summary: string;
  output_summary: string;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  model: string | null;
  tool_name: string | null;
  error_code: string | null;
  error_message: string | null;
  evidence: BackendEvidenceReference[];
}

interface BackendAgentRun {
  id: string;
  status: AgentRun["status"];
  action_label: string;
  duration_ms: number;
  input_tokens: number;
  output_tokens: number;
  versions: {
    model: string;
    prompt: string;
    skills: string;
    rules: string;
    code: string;
  };
  nodes: BackendNodeObservation[];
}

interface BackendInquirySummary {
  conversation_id: string;
  inquiry_id: string | null;
  customer_label: string;
  source_channel: TrialInquiry["sourceChannel"];
  operating_mode: string;
  status: string;
  opened_at: string | null;
  last_activity_at: string | null;
  last_message_preview: string | null;
  open_task_count: number;
  unconfirmed_candidate_count: number;
  has_drawing_review: boolean;
  run_count: number;
}

interface BackendTrialSnapshot {
  inquiry: BackendTrialInquiry | null;
  inquiries: BackendInquirySummary[];
  selected_conversation_id: string | null;
  owner_tasks: BackendOwnerTask[];
  runs: BackendAgentRun[];
  metrics: {
    extraction_accuracy: number | null;
    duplicate_question_rate: number | null;
    missed_handoff_rate: number | null;
    p95_latency_ms: number | null;
    estimated_cost_cny: number;
  };
  worker_state: TrialSnapshot["workerState"];
}

interface BackendReplayComparison {
  baseline_version: string;
  replay_version: string;
  dimensions: Array<{
    label: string;
    baseline: string;
    current: string;
    outcome: "improved" | "same" | "regressed";
  }>;
}

interface BackendReplayResult {
  snapshot: BackendTrialSnapshot;
  comparison: BackendReplayComparison;
}

interface BackendArchiveResult {
  id: string;
  filename: string;
  media_type: string;
  size_bytes: number;
  sha256: string;
}

interface BackendDrawingEvidence {
  attachment_id: string;
  attachment_sha256: string;
  page: number;
  text: string;
  kind: string;
  line: number | null;
  normalized_bbox: [number, number, number, number] | null;
}

interface BackendDrawingFact {
  kind: string;
  value: string;
  confidence: number;
  evidence: BackendDrawingEvidence;
  requires_owner_confirmation: boolean;
}

interface BackendDrawingAnalysis {
  attachment_id: string;
  attachment_sha256: string;
  disposition: DrawingDisposition;
  facts: BackendDrawingFact[];
  blocker_codes: string[];
  warnings: string[];
  parser_version: string;
  pages_processed: number;
  requires_owner_review: boolean;
}

export class FactoryApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "FactoryApiError";
  }
}

function normalizeBaseUrl(value: string): string {
  return value.replace(/\/+$/, "");
}

function detailMessage(value: unknown): string | null {
  if (typeof value === "string" && value.trim()) return value;
  if (Array.isArray(value)) {
    const messages = value
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object" && "msg" in item && typeof item.msg === "string") {
          return item.msg;
        }
        return null;
      })
      .filter((item): item is string => item !== null);
    return messages.length ? messages.join("；") : null;
  }
  if (value && typeof value === "object" && "message" in value && typeof value.message === "string") {
    return value.message;
  }
  return null;
}

async function responseError(response: Response): Promise<FactoryApiError> {
  let message: string | null = null;
  try {
    const payload: unknown = await response.json();
    if (payload && typeof payload === "object") {
      if ("detail" in payload) message = detailMessage(payload.detail);
      if (!message && "message" in payload) message = detailMessage(payload.message);
    }
  } catch {
    // An upstream proxy can return an empty or non-JSON body. The status remains useful.
  }
  return new FactoryApiError(message ?? `服务端请求失败（HTTP ${response.status}）`, response.status);
}

async function requestJson<T>(fetcher: Fetch, url: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetcher(url, { cache: "no-store", ...init });
  } catch (error) {
    const message = error instanceof Error && error.message
      ? `无法连接询单服务：${error.message}`
      : "无法连接询单服务。";
    throw new FactoryApiError(message, 0);
  }
  if (!response.ok) throw await responseError(response);
  try {
    return (await response.json()) as T;
  } catch {
    throw new FactoryApiError("询单服务返回了无法识别的数据。", 502);
  }
}

function requirementField(value: string): RequirementField {
  if (value === "part_name_or_use" || value === "part_or_use") return "part_or_use";
  if (value === "requested_delivery_date" || value === "delivery") return "delivery";
  if (
    value === "material"
    || value === "quantity"
    || value === "process"
    || value === "tolerance"
    || value === "surface_treatment"
    || value === "drawing_unit"
    || value === "weight_unit"
    || value === "thread_spec"
  ) {
    return value;
  }
  throw new FactoryApiError(`询单服务返回了未知要求字段：${value}`, 502);
}

function backendRequirementField(value: RequirementField): string {
  if (value === "part_or_use") return "part_name_or_use";
  if (value === "delivery") return "requested_delivery_date";
  return value;
}

function mapEvidence(value: BackendRequirementEvidence): RequirementEvidence {
  return {
    messageId: value.message_id,
    quote: value.quote,
    receivedAt: value.received_at,
    drawingReference: value.drawing_evidence_ref ?? null,
  };
}

function mapCandidate(value: BackendCandidateRequirement): CandidateRequirement {
  return {
    id: value.id,
    field: requirementField(value.field),
    value: value.value,
    status: value.status,
    sourceKind: value.source_kind ?? (
      value.evidence.some((item) => item.drawing_evidence_ref)
        ? "drawing"
        : "customer_message"
    ),
    confidence: value.confidence,
    version: value.version,
    conflictingValues: value.conflicting_values,
    evidence: value.evidence.map(mapEvidence),
  };
}

function mapMessage(value: BackendTrialMessage): TrialMessage {
  return {
    id: value.id,
    sender: value.sender,
    body: value.body,
    sentAt: value.sent_at,
    agentRunId: value.agent_run_id,
    evaluation: value.evaluation,
  };
}

function mapDrawingReviewDecision(value: BackendDrawingReviewDecision): DrawingReviewDecision {
  return {
    id: value.id,
    commandId: value.command_id,
    action: value.action,
    candidateId: value.candidate_id,
    resolvedValue: value.resolved_value,
    acceptedCandidates: (value.accepted_candidates ?? []).map((candidate) => ({
      candidateId: candidate.candidate_id,
      subjectRef: candidate.subject_ref ?? null,
      subjectLabel: candidate.subject_label ?? null,
    })),
    subjectRef: value.subject_ref,
    note: value.note,
    decidedBy: value.decided_by,
    decidedAt: value.decided_at,
    supersedesDecisionId: value.supersedes_decision_id,
    analysisRevisionId: value.analysis_revision_id,
    inheritedFromDecisionId: value.inherited_from_decision_id,
  };
}

function mapDrawingAnalysisRevisionSummary(
  value: BackendDrawingAnalysisRevisionSummary,
): DrawingAnalysisRevisionSummary {
  return {
    id: value.id,
    messageId: value.message_id,
    version: value.version,
    recordedAt: value.recorded_at,
    sourceTaskId: value.source_task_id,
    sourceReportId: value.source_report_id,
    supersedesRevisionId: value.supersedes_revision_id,
    provenance: value.provenance,
    attachmentCount: value.attachment_count,
    factCount: value.fact_count,
    reviewItemCount: value.review_item_count,
    inheritedCount: value.inherited_count,
    invalidatedCount: value.invalidated_count,
    openReviewCount: value.open_review_count,
    reanalysisPending: value.reanalysis_pending ?? false,
    isActive: value.is_active,
  };
}

function mapQuoteEstimate(value: BackendQuoteEstimate): QuoteEstimate {
  return {
    currency: value.currency,
    quantity: value.quantity,
    lines: value.lines.map((line) => ({
      key: line.key,
      label: line.label,
      amountPerPieceCny: line.amount_per_piece_cny,
      amountTotalCny: line.amount_total_cny,
      source: line.source,
      note: line.note,
    })),
    suggestedMinCny: value.suggested_min_cny,
    suggestedMaxCny: value.suggested_max_cny,
    marginNote: value.margin_note,
    missingInputs: value.missing_inputs,
    status: value.status,
  };
}

function mapStoredDrawingAnalysis(value: BackendStoredDrawingAnalysis): StoredDrawingAnalysis {
  return {
    messageId: value.message_id,
    analysisRevisionId: value.analysis_revision_id ?? null,
    attachmentId: value.attachment_id,
    attachmentSha256: value.attachment_sha256,
    disposition: value.disposition,
    partSummary: value.part_summary
      ? {
          partName: value.part_summary.part_name ?? null,
          drawingNumber: value.part_summary.drawing_number ?? null,
          revision: value.part_summary.revision ?? null,
          sections: (value.part_summary.sections ?? []).map((section) => ({
            key: section.key,
            title: section.title,
            lines: section.lines ?? [],
            suggested: section.suggested ?? false,
            evidenceRefs: section.evidence_refs ?? [],
          })),
        }
      : null,
    facts: value.facts.map((fact) => ({
      kind: fact.kind,
      value: fact.value,
      confidence: fact.confidence,
      evidenceReference: fact.evidence_ref,
      requiresOwnerConfirmation: fact.requires_owner_confirmation,
      evidence: fact.evidence ? {
        page: fact.evidence.page,
        line: fact.evidence.line,
        kind: fact.evidence.kind,
        excerpt: fact.evidence.excerpt,
        normalizedBoundingBox: fact.evidence.normalized_bbox,
      } : null,
    })),
    reviewItems: (value.review_items ?? []).map((item) => ({
      id: item.id,
      reviewType: item.review_type,
      code: item.code,
      severity: item.severity,
      affectedField: item.affected_field,
      relation: item.relation ?? null,
      resolutionMode: item.resolution_mode ?? null,
      candidates: item.candidates.map((candidate) => ({
        id: candidate.id,
        value: candidate.value,
        confidence: candidate.confidence,
        subjectRef: candidate.subject_ref ?? null,
        subjectLabel: candidate.subject_label ?? null,
        subjectStatus: candidate.subject_status ?? "unknown",
        evidence: candidate.evidence.map((evidence) => ({
          reference: evidence.reference,
          attachmentId: evidence.attachment_id ?? value.attachment_id,
          attachmentSha256: evidence.attachment_sha256 ?? value.attachment_sha256,
          page: evidence.page,
          line: evidence.line,
          kind: evidence.kind,
          excerpt: evidence.excerpt,
          normalizedBoundingBox: evidence.normalized_bbox,
        })),
      })),
      evidenceRefs: item.evidence_refs,
      page: item.page,
      occurrenceCount: item.occurrence_count,
      reasonCodes: item.reason_codes ?? [],
      state: item.state ?? "open",
      affectsQuote: item.affects_quote ?? true,
      blocksQuote: item.blocks_quote ?? (item.state !== "resolved"),
      currentDecision: item.current_decision
        ? mapDrawingReviewDecision(item.current_decision)
        : null,
      decisionHistory: (item.decision_history ?? []).map(mapDrawingReviewDecision),
    })),
    blockerCodes: value.blocker_codes,
    warnings: value.warnings ?? [],
    parserVersion: value.parser_version,
    pagesProcessed: value.pages_processed ?? 0,
    requiresOwnerReview: value.requires_owner_review ?? (
      value.disposition !== "analyzed"
      || value.blocker_codes.length > 0
      || (value.review_items?.length ?? 0) > 0
      || value.facts.some((fact) => fact.requires_owner_confirmation)
    ),
    schemaVersion: value.schema_version ?? 1,
    quoteEstimate: value.quote_estimate ? mapQuoteEstimate(value.quote_estimate) : null,
  };
}

function mapDrawingAnalysisRevisionDetail(
  value: BackendDrawingAnalysisRevisionDetail,
): DrawingAnalysisRevisionDetail {
  return {
    revision: mapDrawingAnalysisRevisionSummary(value.revision),
    analyses: value.analyses.map(mapStoredDrawingAnalysis),
  };
}

function mapInquiry(value: BackendTrialInquiry): TrialInquiry {
  return {
    id: value.id,
    conversationId: value.conversation_id,
    sourceChannel: value.source_channel,
    customerLabel: value.customer_label,
    version: value.version,
    clarificationAttempts: value.clarification_attempts,
    missingFields: value.missing_fields.flatMap((field) => (
      field === "drawing_review" ? [] : [requirementField(field)]
    )),
    messages: value.messages.map(mapMessage),
    candidates: value.candidates.map(mapCandidate),
    drawingAnalyses: (value.drawing_analyses ?? []).map(mapStoredDrawingAnalysis),
    activeDrawingAnalysisRevision: value.active_drawing_analysis_revision
      ? mapDrawingAnalysisRevisionSummary(value.active_drawing_analysis_revision)
      : null,
    drawingAnalysisRevisionHistory: (
      value.drawing_analysis_revision_history ?? []
    ).map(mapDrawingAnalysisRevisionSummary),
    manufacturingAnalysis: value.manufacturing_analysis
      ? mapManufacturingAnalysis(value.manufacturing_analysis)
      : null,
    ownerQuoteWorkspace: value.owner_quote_workspace
      ? mapOwnerQuoteWorkspace(value.owner_quote_workspace)
      : null,
  };
}

function mapOwnerQuoteWorkspace(
  value: BackendOwnerQuoteWorkspace,
): OwnerQuoteWorkspace {
  const issue = (item: BackendOwnerQuoteIssue) => ({
    issueKey: item.issue_key,
    sourceKey: item.source_key,
    sourceKeys: item.source_keys ?? [],
    title: item.title,
    detail: item.detail,
    priority: item.priority,
    evidenceRefs: item.evidence_refs,
    status: item.status ?? null,
  });
  return {
    analysisId: value.analysis_id,
    conversationId: value.conversation_id,
    inquiryId: value.inquiry_id,
    caseFingerprint: value.case_fingerprint,
    freshness: value.freshness,
    freshnessReason: value.freshness_reason,
    quoteStatus: value.quote_status,
    quantity: value.quantity,
    requestedDelivery: value.requested_delivery,
    currency: value.currency,
    suggestedUnitPrice: value.suggested_unit_price,
    suggestedTotalPrice: value.suggested_total_price,
    targetMarginRate: value.target_margin_rate,
    expectedMarginRate: value.expected_margin_rate,
    costDataCompleteness: value.cost_data_completeness,
    processSummary: value.process_summary,
    deliveryImpact: value.delivery_impact,
    coreConclusions: value.core_conclusions,
    missingInputs: value.missing_inputs,
    costDrivers: value.cost_drivers.map((item) => ({
      issueKey: item.issue_key,
      sourceKey: item.source_key,
      label: item.label,
      reason: item.reason,
      impact: item.impact,
      evidenceRefs: item.evidence_refs,
    })),
    risks: value.risks.map((item) => ({
      issueKey: item.issue_key,
      sourceKey: item.source_key,
      title: item.title,
      whyImportant: item.why_important,
      impact: item.impact,
      handling: item.handling,
      severity: item.severity,
      evidenceRefs: item.evidence_refs,
    })),
    quoteBlockers: value.quote_blockers.map(issue),
    customerQuestions: value.customer_questions.map(issue),
    internalReviews: value.internal_reviews.map(issue),
    nextActions: value.next_actions.map(issue),
    recommendedReply: value.recommended_reply,
    recommendedReplyQuestionKeys: value.recommended_reply_question_keys ?? [],
    technicalTrace: value.technical_trace,
    canSendRecommendedReply: value.can_send_recommended_reply,
    canGenerateQuote: value.can_generate_quote,
    canApproveQuote: value.can_approve_quote,
  };
}

function mapManufacturingAnalysis(
  value: BackendManufacturingAnalysis,
): ManufacturingAnalysis {
  return {
    id: value.id,
    caseFingerprint: value.case_fingerprint,
    moduleVersion: value.module_version,
    knowledgeVersion: value.knowledge_version,
    createdAt: value.created_at,
    coreConclusions: value.core_conclusions,
    processRoute: value.process_route.map((item) => ({
      key: item.key,
      label: item.label,
      basis: item.basis,
      evidenceRefs: item.evidence_refs,
    })),
    costDrivers: value.cost_drivers.map((item) => ({
      key: item.key,
      label: item.label,
      reason: item.reason,
      impact: item.impact,
      evidenceRefs: item.evidence_refs,
    })),
    risks: value.risks.map((item) => ({
      key: item.key,
      title: item.title,
      whyImportant: item.why_important,
      impact: item.impact,
      handling: item.handling,
      severity: item.severity,
      evidenceRefs: item.evidence_refs,
    })),
    missingInputs: value.missing_inputs,
    customerQuestions: value.customer_questions,
    internalReviews: value.internal_reviews,
    autoHandled: value.auto_handled,
    quoteStatus: value.quote_status,
    recommendedReply: value.recommended_reply,
    evidenceRefs: value.evidence_refs,
    ownerActionCount: value.owner_action_count ?? 0,
    manualWorkItems: (value.manual_work_items ?? []).map((item) => ({
      key: item.key,
      workType: item.work_type,
      title: item.title,
      detail: item.detail,
      priority: item.priority,
      ownerActionRequired: item.owner_action_required,
      state: item.state,
      evidenceRefs: item.evidence_refs,
    })),
  };
}

function mapOwnerTask(value: BackendOwnerTask): OwnerTask {
  return {
    id: value.id,
    kind: value.kind,
    manualWorkType: value.work_type ?? "internal_engineering",
    title: value.title,
    reason: value.reason,
    createdAt: value.created_at,
    state: value.state,
    evidenceSummary: value.evidence_summary,
  };
}

function mapEvidenceReference(value: BackendEvidenceReference): EvidenceReference {
  return {
    label: value.label,
    reference: value.reference,
    excerpt: value.excerpt,
  };
}

function mapNode(value: BackendNodeObservation): NodeObservation {
  return {
    id: value.id,
    sequence: value.sequence,
    nodeName: value.node_name,
    nodeLabel: value.node_label,
    businessSummary: value.business_summary,
    inputSummary: value.input_summary,
    outputSummary: value.output_summary,
    durationMs: value.duration_ms,
    inputTokens: value.input_tokens,
    outputTokens: value.output_tokens,
    model: value.model,
    toolName: value.tool_name,
    errorCode: value.error_code,
    errorMessage: value.error_message,
    evidence: value.evidence.map(mapEvidenceReference),
  };
}

function mapRun(value: BackendAgentRun): AgentRun {
  return {
    id: value.id,
    status: value.status,
    actionLabel: value.action_label,
    durationMs: value.duration_ms,
    inputTokens: value.input_tokens,
    outputTokens: value.output_tokens,
    versions: value.versions,
    nodes: value.nodes.map(mapNode),
  };
}

function mapInquirySummary(value: BackendInquirySummary): InquirySummary {
  return {
    conversationId: value.conversation_id,
    inquiryId: value.inquiry_id,
    customerLabel: value.customer_label,
    sourceChannel: value.source_channel,
    operatingMode: value.operating_mode,
    status: value.status,
    openedAt: value.opened_at,
    lastActivityAt: value.last_activity_at,
    lastMessagePreview: value.last_message_preview,
    openTaskCount: value.open_task_count,
    unconfirmedCandidateCount: value.unconfirmed_candidate_count,
    hasDrawingReview: value.has_drawing_review,
    runCount: value.run_count,
  };
}

export function mapTrialSnapshot(value: BackendTrialSnapshot): TrialSnapshot {
  return {
    inquiry: value.inquiry ? mapInquiry(value.inquiry) : null,
    inquiries: (value.inquiries ?? []).map(mapInquirySummary),
    selectedConversationId: value.selected_conversation_id ?? null,
    ownerTasks: value.owner_tasks.map(mapOwnerTask),
    runs: value.runs.map(mapRun),
    metrics: {
      extractionAccuracy: value.metrics.extraction_accuracy,
      duplicateQuestionRate: value.metrics.duplicate_question_rate,
      missedHandoffRate: value.metrics.missed_handoff_rate,
      p95LatencyMs: value.metrics.p95_latency_ms,
      estimatedCostCny: value.metrics.estimated_cost_cny,
    },
    workerState: value.worker_state,
  };
}

function mapReplayComparison(value: BackendReplayComparison): ReplayComparison {
  return {
    baselineVersion: value.baseline_version,
    replayVersion: value.replay_version,
    dimensions: value.dimensions,
  };
}

function authHeaders(token: string): Record<string, string> {
  return {
    Accept: "application/json",
    Authorization: `Bearer ${token}`,
  };
}

function commandHeaders(token: string, commandId: string): Record<string, string> {
  return {
    ...authHeaders(token),
    "Content-Type": "application/json",
    "Idempotency-Key": commandId,
  };
}

function jsonBody(value: unknown): string {
  return JSON.stringify(value);
}

async function fileSha256(file: File): Promise<string> {
  try {
    return await sha256Hex(await file.arrayBuffer());
  } catch {
    throw new FactoryApiError(`无法读取“${file.name}”并计算 SHA-256。`, 0);
  }
}

function mapAttachment(value: BackendArchiveResult): UploadedAttachment {
  return {
    id: value.id,
    filename: value.filename,
    mediaType: value.media_type,
    sizeBytes: value.size_bytes,
    sha256: value.sha256,
  };
}

function mapDrawingAnalysis(value: BackendDrawingAnalysis): DrawingAnalysis {
  return {
    attachmentId: value.attachment_id,
    attachmentSha256: value.attachment_sha256,
    disposition: value.disposition,
    facts: value.facts.map((fact) => ({
      kind: fact.kind,
      value: fact.value,
      confidence: fact.confidence,
      page: fact.evidence.page,
      evidenceText: fact.evidence.text,
      evidenceKind: fact.evidence.kind,
      evidenceReference: `drawing:${fact.evidence.attachment_sha256}:page:${fact.evidence.page}:line:${fact.evidence.line ?? 1}`,
      normalizedBoundingBox: fact.evidence.normalized_bbox,
      requiresOwnerConfirmation: fact.requires_owner_confirmation,
    })),
    blockerCodes: value.blocker_codes,
    warnings: value.warnings,
    parserVersion: value.parser_version,
    pagesProcessed: value.pages_processed,
    requiresOwnerReview: value.requires_owner_review,
  };
}

export function createTrialConsoleGateway(options: GatewayOptions = {}): TrialConsoleGateway {
  const baseUrl = normalizeBaseUrl(options.baseUrl ?? configuredApiBase);
  const fetcher: Fetch = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  const pollIntervalMs = Math.max(1, options.pollIntervalMs ?? 1_200);
  const pollTimeoutMs = Math.max(pollIntervalMs, options.pollTimeoutMs ?? 60_000);
  const trialUrl = (path: string) => `${baseUrl}/api/v1/trial${path}`;
  let latestSnapshot: TrialSnapshot | null = null;
  const loadWorkspace = async (token: string, conversationId?: string | null): Promise<TrialSnapshot> => {
    const query = conversationId ? `?conversation_id=${encodeURIComponent(conversationId)}` : "";
    const snapshot = await requestJson<BackendTrialSnapshot>(fetcher, trialUrl(`/workspace${query}`), {
      headers: authHeaders(token),
    });
    latestSnapshot = mapTrialSnapshot(snapshot);
    return latestSnapshot;
  };
  const mutation = async (
    path: string,
    token: string,
    commandId: string,
    body: unknown,
  ): Promise<TrialSnapshot> => {
    const snapshot = await requestJson<BackendTrialSnapshot>(fetcher, trialUrl(path), {
      method: "POST",
      headers: commandHeaders(token, commandId),
      body: jsonBody(body),
    });
    latestSnapshot = mapTrialSnapshot(snapshot);
    return latestSnapshot;
  };

  const waitForWorker = (
    token: string,
    beforeRunIds: ReadonlySet<string>,
    initial: TrialSnapshot,
  ): Promise<TrialSnapshot> => {
    const isTerminal = (snapshot: TrialSnapshot) => snapshot.runs.some(
      (run) => !beforeRunIds.has(run.id) && (run.status === "completed" || run.status === "failed"),
    );
    if (isTerminal(initial)) return Promise.resolve(initial);

    return new Promise((resolve, reject) => {
      const startedAt = Date.now();
      let polling = false;
      const timer = globalThis.setInterval(() => {
        if (polling) return;
        polling = true;
        void loadWorkspace(token, initial.selectedConversationId)
          .then((snapshot) => {
            if (isTerminal(snapshot) || Date.now() - startedAt >= pollTimeoutMs) {
              globalThis.clearInterval(timer);
              resolve(snapshot);
            }
          })
          .catch((error: unknown) => {
            globalThis.clearInterval(timer);
            reject(error);
          })
          .finally(() => {
            polling = false;
          });
      }, pollIntervalMs);
    });
  };

  return {
    async authenticate(input): Promise<OwnerSession> {
      const session = await requestJson<BackendOwnerSession>(
        fetcher,
        `${baseUrl}/api/v1/owner-sessions`,
        {
          method: "POST",
          headers: { Accept: "application/json", "Content-Type": "application/json" },
          body: jsonBody({ password: input.password }),
        },
      );
      return { accessToken: session.access_token, ownerName: session.owner_name ?? "老板" };
    },

    async loadWorkspace(token, conversationId): Promise<TrialSnapshot> {
      return loadWorkspace(token, conversationId);
    },

    async uploadAttachment(token, input) {
      const digest = await fileSha256(input.file);
      const form = new FormData();
      form.append("file", input.file, input.file.name);
      const attachment = await requestJson<BackendArchiveResult>(
        fetcher,
        `${baseUrl}/api/v1/attachments`,
        {
          method: "POST",
          headers: {
            ...authHeaders(token),
            "X-Content-SHA256": digest,
            "X-Customer-Ref": input.customerRef,
          },
          body: form,
        },
      );
      return mapAttachment(attachment);
    },

    async analyzeDrawing(token, input) {
      const result = await requestJson<BackendDrawingAnalysis>(
        fetcher,
        `${baseUrl}/api/v1/drawing-analyses`,
        {
          method: "POST",
          headers: commandHeaders(token, input.commandId),
          body: jsonBody({
            attachment_id: input.attachmentId,
            customer_ref: input.customerRef,
          }),
        },
      );
      return mapDrawingAnalysis(result);
    },

    async sendCustomerMessage(token, input) {
      const beforeRunIds = new Set(latestSnapshot?.runs.map((run) => run.id) ?? []);
      const snapshot = await mutation("/messages", token, input.commandId, {
        conversation_id: input.conversationId,
        body: input.body,
        attachment_ids: input.attachmentIds,
      });
      return waitForWorker(token, beforeRunIds, snapshot).catch(() => snapshot);
    },

    sendOwnerReply(token, input) {
      return mutation(
        `/conversations/${encodeURIComponent(input.conversationId)}/owner-replies`,
        token,
        input.commandId,
        {
          manufacturing_analysis_id: input.manufacturingAnalysisId,
          expected_case_fingerprint: input.expectedCaseFingerprint,
          body: input.body,
          owner_confirmed: input.ownerConfirmed,
          manufacturing_question_keys: input.manufacturingQuestionKeys,
        },
      );
    },

    resolveManufacturingWork(token, input) {
      return mutation(
        (
          `/manufacturing-analyses/${encodeURIComponent(input.manufacturingAnalysisId)}`
          + "/work-items/resolve"
        ),
        token,
        input.commandId,
        {
          expected_case_fingerprint: input.expectedCaseFingerprint,
          work_item_keys: input.workItemKeys,
          note: input.note,
        },
      );
    },

    decideDrawingReview(token, input) {
      return mutation(
        `/drawing-reviews/${encodeURIComponent(input.reviewItemId)}/decisions`,
        token,
        input.commandId,
        {
          message_id: input.messageId,
          expected_analysis_revision_id: input.expectedAnalysisRevisionId,
          action: input.action,
          candidate_id: input.candidateId ?? null,
          manual_value: input.manualValue ?? null,
          subject_ref: input.subjectRef ?? null,
          ...(input.acceptedCandidates ? {
            accepted_candidates: input.acceptedCandidates.map((candidate) => ({
              candidate_id: candidate.candidateId,
              subject_ref: candidate.subjectRef ?? null,
              subject_label: candidate.subjectLabel ?? null,
            })),
          } : {}),
          note: input.note ?? "",
        },
      );
    },

    requestDrawingReanalysis(token, input) {
      return mutation(
        `/drawing-messages/${encodeURIComponent(input.messageId)}/reanalysis`,
        token,
        input.commandId,
        {
          expected_analysis_revision_id: input.expectedAnalysisRevisionId,
        },
      );
    },

    async fetchDrawingEvidenceImage(token, input) {
      const query = new URLSearchParams({
        evidence_ref: input.evidenceReference,
        mode: input.mode,
      });
      const response = await fetcher(
        trialUrl(
          `/drawing-messages/${encodeURIComponent(input.messageId)}`
          + `/revisions/${encodeURIComponent(input.analysisRevisionId)}`
          + `/evidence-image?${query.toString()}`,
        ),
        {
          headers: {
            Accept: "image/png",
            Authorization: `Bearer ${token}`,
          },
        },
      );
      if (!response.ok) throw await responseError(response);
      return response.blob();
    },

    async loadDrawingAnalysisRevision(token, input) {
      const value = await requestJson<BackendDrawingAnalysisRevisionDetail>(
        fetcher,
        trialUrl(
          `/drawing-messages/${encodeURIComponent(input.messageId)}`
          + `/revisions/${encodeURIComponent(input.analysisRevisionId)}`,
        ),
        { headers: authHeaders(token) },
      );
      return mapDrawingAnalysisRevisionDetail(value);
    },

    confirmCandidate(token, input) {
      return mutation(
        `/candidates/${encodeURIComponent(input.candidateId)}/confirm`,
        token,
        input.commandId,
        { inquiry_id: input.inquiryId, expected_version: input.expectedVersion },
      );
    },

    submitManualQuote(token, input) {
      return mutation("/quotes/manual", token, input.commandId, {
        inquiry_id: input.inquiryId,
        expected_version: input.expectedVersion,
        amount: input.amount,
        currency: input.currency,
        valid_days: input.validDays,
        note: input.note,
      });
    },

    approveQuote(token, input) {
      return mutation(
        `/quote-reviews/${encodeURIComponent(input.taskId)}/approve`,
        token,
        input.commandId,
        {
          inquiry_id: input.inquiryId,
          expected_version: input.expectedVersion,
          note: input.note,
        },
      );
    },

    confirmCustomerAcceptance(token, input) {
      return mutation(
        `/customer-acceptances/${encodeURIComponent(input.taskId)}/confirm`,
        token,
        input.commandId,
        { inquiry_id: input.inquiryId, expected_version: input.expectedVersion },
      );
    },

    approveProduction(token, input) {
      return mutation(
        `/production-reviews/${encodeURIComponent(input.taskId)}/approve`,
        token,
        input.commandId,
        {
          inquiry_id: input.inquiryId,
          expected_version: input.expectedVersion,
          note: input.note,
        },
      );
    },

    evaluateResponse(token, input) {
      return mutation("/evaluations", token, input.commandId, {
        run_id: input.runId,
        verdict: input.verdict,
        expected_action: input.expectedAction,
        expected_fields: input.expectedFields.map(backendRequirementField),
        expected_candidates: input.expectedCandidates.map((candidate) => [
          backendRequirementField(candidate.field),
          candidate.value,
        ]),
        issue_tags: input.issueTags,
        note: input.note,
      });
    },

    async replayRun(token, input) {
      const result = await requestJson<BackendReplayResult>(fetcher, trialUrl("/replays"), {
        method: "POST",
        headers: commandHeaders(token, input.commandId),
        body: jsonBody({
          run_id: input.runId,
          mode: input.mode,
          target_version: input.targetVersion,
        }),
      });
      return {
        snapshot: mapTrialSnapshot(result.snapshot),
        comparison: mapReplayComparison(result.comparison),
      };
    },
  };
}

export const trialConsoleGateway = createTrialConsoleGateway();

export async function fetchInquiry(inquiryId: string, bearerToken: string): Promise<unknown> {
  return requestJson<unknown>(
    (input, init) => globalThis.fetch(input, init),
    `${normalizeBaseUrl(configuredApiBase)}/api/v1/inquiries/${encodeURIComponent(inquiryId)}`,
    { headers: authHeaders(bearerToken) },
  );
}

export async function checkBackendHealth(): Promise<boolean> {
  try {
    const response = await globalThis.fetch(`${normalizeBaseUrl(configuredApiBase)}/health`, {
      cache: "no-store",
    });
    return response.ok;
  } catch {
    return false;
  }
}
