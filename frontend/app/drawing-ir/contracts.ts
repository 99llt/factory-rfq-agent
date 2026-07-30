export type DrawingIrMode = "legacy" | "shadow" | "active";
export type DrawingBindingStatus = "bound" | "ambiguous" | "unbound";
export type DrawingCropRetryStrategy =
  | "downscaled_after_provider_failure"
  | "rate_limit_backoff"
  | "repeat_after_empty_result";
export type DrawingExtractionStatus =
  | "planned"
  | "deferred"
  | "processed"
  | "empty"
  | "unreadable"
  | "failed";

export interface DrawingPageQuality {
  width: number;
  height: number;
  contrast: number;
  edge_density: number;
  score: number;
  status: "readable" | "degraded" | "unreadable";
  reason_codes: string[];
}

export interface DrawingPagePlan {
  attachment_id: string;
  attachment_sha256: string;
  page: number;
  quality: DrawingPageQuality;
  regions: Array<{
    id: string;
    attachment_id: string;
    page: number;
    region_type: string;
    normalized_bbox: [number, number, number, number];
    confidence: number;
    label: string;
    source: "deterministic_fallback" | "vision";
    semantic_role: "manufacturing" | "document_control" | "unknown";
    initial_region_type: string | null;
    initial_semantic_role: "manufacturing" | "document_control" | "unknown" | null;
    classification_source: "initial_layout" | "local_reread";
    classification_evidence_refs: string[];
  }>;
  whole_page_ref: string;
  crops: Array<{
    id: string;
    attachment_id: string;
    page: number;
    region_id: string;
    normalized_bbox: [number, number, number, number];
    purpose: string;
    minimum_scale: number;
    processing_method:
      | "unassigned"
      | "pdf_text"
      | "ocr"
      | "vision"
      | "vision_tiled";
    processing_status: DrawingExtractionStatus;
    attempt_count: number;
    candidate_count: number;
    failure_code: string | null;
    elapsed_ms: number | null;
    tile_index: number;
    tile_count: number;
    retry_strategy: DrawingCropRetryStrategy | null;
    source_region_ids: string[];
  }>;
  issue_codes: string[];
  retryable: boolean;
  layout_source: "deterministic_fallback" | "vision";
  layout_status: DrawingExtractionStatus;
  layout_attempt_count: number;
  layout_repair_attempt_count: number;
  layout_coverage_ratio: number;
  layout_final_coverage_ratio: number;
  layout_final_coverage_verified: boolean;
  layout_unassigned_region_count: number;
  layout_pending_region_count: number;
  layout_document_control_region_count: number;
  layout_failure_code: string | null;
  layout_evaluation: {
    status: "unverified" | "passed" | "needs_review" | "failed";
    reason_codes: string[];
    fingerprint: string;
    coverage_ratio: number;
    pending_region_count: number;
    semantic_role_conflict_count: number;
    read_task_count: number;
    suppressed_duplicate_count: number;
    schema_version: string;
  };
  omission_audit_status: DrawingExtractionStatus;
  omission_audit_attempt_count: number;
  omission_audit_candidate_count: number;
  omission_audit_failure_code: string | null;
}

export interface DrawingIrObservation {
  id: string;
  kind: string;
  value: string;
  attachment_id: string;
  page: number;
  evidence_ref: string;
  evidence_text: string;
  normalized_bbox: [number, number, number, number] | null;
  source: string;
  source_confidence: number;
  technical_status: string;
  region_id: string | null;
  region_type: string;
  subject_ref: string | null;
  subject_hint: string | null;
  feature_type_hint: string | null;
  feature_label_hint: string | null;
  binding_confidence_hint: number | null;
  evidence_refs: string[];
  sources: string[];
  extractor_version: string;
  binding_basis_hint: string | null;
  binding_evidence_bbox: [number, number, number, number] | null;
  normalized_value?: string;
  normalization_version?: string;
}

export type DrawingObservationRegionStatus =
  | "extracted"
  | "empty"
  | "excluded"
  | "failed"
  | "needs_review";

export interface DrawingIrObservationRegionOutcome {
  region_id: string;
  attachment_id: string;
  page: number;
  status: DrawingObservationRegionStatus;
  observation_ids: string[];
  crop_ids: string[];
  issue_codes: string[];
}

export interface DrawingIrFeature {
  id: string;
  feature_type: string;
  label: string;
  attachment_id: string;
  page: number | null;
  observation_ids: string[];
}

export interface DrawingIrBinding {
  observation_id: string;
  feature_id: string | null;
  confidence: number;
  status: DrawingBindingStatus;
  reason_codes: string[];
  view_region_id?: string | null;
  binding_evidence_bbox?: [number, number, number, number] | null;
}

export interface DrawingIr {
  schema_version: "drawing-ir.v1";
  mode: DrawingIrMode;
  report_id: string;
  pages: DrawingPagePlan[];
  observations: DrawingIrObservation[];
  observation_outcomes?: DrawingIrObservationRegionOutcome[];
  unassigned_observation_ids?: string[];
  observation_fingerprint?: string;
  features: DrawingIrFeature[];
  bindings: DrawingIrBinding[];
  binding_evaluation?: {
    status: "not_run" | "completed" | "failed";
    observation_count: number;
    bound_count: number;
    ambiguous_count: number;
    unbound_count: number;
    issue_codes: string[];
    fingerprint: string;
    eligible_observation_ids?: string[];
  } | null;
  views: Array<{
    id: string;
    attachment_id: string;
    page: number;
    view_type: string;
    label: string;
    normalized_bbox: [number, number, number, number];
    confidence: number;
    region_id: string;
  }>;
  relations: Array<{
    id: string;
    relation_type: string;
    source_id: string;
    target_id: string;
    confidence: number;
    status: DrawingBindingStatus;
    evidence_refs: string[];
    reason_codes: string[];
    binding_evidence_bbox: [number, number, number, number] | null;
  }>;
  requirements: Array<{
    id: string;
    kind: "fact" | "rule_derived" | "inference" | "unknown";
    field: string;
    value: string;
    observation_ids: string[];
    relation_ids: string[];
    evidence_refs: string[];
  }>;
  uncertainties: Array<{
    id: string;
    code: string;
    detail: string;
    observation_ids: string[];
    relation_ids: string[];
    evidence_refs: string[];
    impacts_quote: boolean;
    retryable: boolean;
    region_ids: string[];
    required_input: string | null;
  }>;
  comparison_fingerprint: string;
}

export interface DrawingAnalysisReportResponse {
  report_id?: string;
  technical_status?: string;
  drawing_ir: DrawingIr | null;
}

export interface DrawingIrRow {
  id: string;
  kind: string;
  value: string;
  normalizedValue: string;
  normalizationVersion: string;
  evidenceText: string;
  evidenceReference: string;
  attachmentId: string;
  page: number;
  regionType: string;
  source: string;
  sourceConfidence: number;
  extractorVersion: string;
  bindingConfidence: number;
  bindingStatus: DrawingBindingStatus;
  bindingReasons: string[];
  m3Evaluated: boolean;
  featureType: string;
  featureLabel: string;
  viewRegionId: string | null;
  viewLabel: string | null;
  bindingEvidenceReference: string | null;
  subjectHint: string | null;
  quoteRelevant: boolean;
}

export interface DrawingIrM3Summary {
  available: boolean;
  completed: boolean;
  status: "not_run" | "completed" | "failed";
  observationCount: number;
  boundCount: number;
  ambiguousCount: number;
  unboundCount: number;
  issueCodes: string[];
  fingerprint: string;
}

export interface DrawingIrM2RegionResult {
  regionId: string;
  attachmentId: string;
  page: number;
  regionType: string;
  label: string;
  status: DrawingObservationRegionStatus;
  observationCount: number;
  cropCount: number;
  issueCodes: string[];
}

export interface DrawingIrExtractionRun {
  id: string;
  attachmentId: string;
  page: number;
  purpose: string;
  evidenceReference: string;
  method: string;
  status: DrawingExtractionStatus;
  attemptCount: number;
  candidateCount: number;
  failureCode: string | null;
  elapsedMs: number | null;
  tileIndex: number;
  tileCount: number;
  retryStrategy: DrawingCropRetryStrategy | null;
}
