import type {
  DrawingAnalysisReportResponse,
  DrawingIrExtractionRun,
  DrawingIrM2RegionResult,
  DrawingIrM3Summary,
  DrawingIrRow,
  DrawingPagePlan,
} from "./contracts";

const QUOTE_RELEVANT_KINDS = new Set([
  "material",
  "weight",
  "declared_unit",
  "general_tolerance",
  "dimensional_tolerance",
  "geometric_tolerance",
  "unresolved_annotation",
  "surface_roughness",
  "thread",
  "surface_treatment",
  "heat_treatment",
  "inspection_requirement",
  "technical_note",
  "cad_bounding_box",
  "cad_basic_feature",
  "cad_explicit_pmi",
]);

export function drawingIrRows(report: DrawingAnalysisReportResponse): DrawingIrRow[] {
  const ir = report.drawing_ir;
  if (!ir) return [];
  const bindings = new Map(ir.bindings.map((item) => [item.observation_id, item]));
  const features = new Map(ir.features.map((item) => [item.id, item]));
  const viewsByRegion = new Map((ir.views ?? []).map((item) => [item.region_id, item]));
  const attachmentHashes = new Map(
    (ir.pages ?? []).map((page) => [page.attachment_id, page.attachment_sha256]),
  );
  const m3EligibleIds = new Set(
    ir.binding_evaluation?.eligible_observation_ids
      ?? (ir.binding_evaluation
        ? ir.bindings.map((item) => item.observation_id)
        : []),
  );
  return ir.observations.map((observation) => {
    const binding = bindings.get(observation.id);
    const feature = binding?.feature_id ? features.get(binding.feature_id) : undefined;
    const view = binding?.view_region_id
      ? viewsByRegion.get(binding.view_region_id)
      : undefined;
    const bindingEvidenceReference = (
      binding?.binding_evidence_bbox
      && attachmentHashes.get(observation.attachment_id)
    )
      ? drawingRegionReference(
        attachmentHashes.get(observation.attachment_id) as string,
        observation.page,
        binding.binding_evidence_bbox,
      )
      : null;
    return {
      id: observation.id,
      kind: observation.kind,
      value: observation.value,
      normalizedValue: observation.normalized_value ?? observation.value,
      normalizationVersion: observation.normalization_version
        ?? "drawing-observation.v1",
      evidenceText: observation.evidence_text,
      evidenceReference: observation.evidence_ref,
      attachmentId: observation.attachment_id,
      page: observation.page,
      regionType: observation.region_type,
      source: observation.source,
      sourceConfidence: observation.source_confidence,
      extractorVersion: observation.extractor_version,
      bindingConfidence: binding?.confidence ?? 0,
      bindingStatus: binding?.status ?? "unbound",
      bindingReasons: binding?.reason_codes ?? ["missing_binding"],
      m3Evaluated: m3EligibleIds.has(observation.id),
      featureType: feature?.feature_type ?? observation.feature_type_hint ?? "unknown",
      featureLabel: feature?.label
        ?? observation.feature_label_hint
        ?? observation.subject_hint
        ?? "未绑定特征",
      viewRegionId: binding?.view_region_id ?? null,
      viewLabel: view?.label ?? null,
      bindingEvidenceReference,
      subjectHint: observation.subject_hint,
      quoteRelevant: QUOTE_RELEVANT_KINDS.has(observation.kind),
    };
  });
}

export function drawingIrM3Summary(
  report: DrawingAnalysisReportResponse,
): DrawingIrM3Summary {
  const evaluation = report.drawing_ir?.binding_evaluation;
  if (!evaluation) {
    return {
      available: false,
      completed: false,
      status: "not_run",
      observationCount: 0,
      boundCount: 0,
      ambiguousCount: 0,
      unboundCount: 0,
      issueCodes: [],
      fingerprint: "",
    };
  }
  return {
    available: true,
    completed: evaluation.status === "completed",
    status: evaluation.status,
    observationCount: evaluation.observation_count,
    boundCount: evaluation.bound_count,
    ambiguousCount: evaluation.ambiguous_count,
    unboundCount: evaluation.unbound_count,
    issueCodes: evaluation.issue_codes,
    fingerprint: evaluation.fingerprint,
  };
}

export function drawingIrM2RegionResults(
  report: DrawingAnalysisReportResponse,
): DrawingIrM2RegionResult[] {
  const ir = report.drawing_ir;
  if (!ir) return [];
  const regions = new Map(
    ir.pages.flatMap((page) => page.regions).map((region) => [region.id, region]),
  );
  return (ir.observation_outcomes ?? []).map((outcome) => {
    const region = regions.get(outcome.region_id);
    return {
      regionId: outcome.region_id,
      attachmentId: outcome.attachment_id,
      page: outcome.page,
      regionType: region?.region_type ?? "unknown",
      label: region?.label ?? outcome.region_id,
      status: outcome.status,
      observationCount: outcome.observation_ids.length,
      cropCount: outcome.crop_ids.length,
      issueCodes: outcome.issue_codes,
    };
  });
}

export function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}

export interface DrawingIrLayoutStatistics {
  scoutCoverage: number;
  finalCoverage: number;
  finalCoverageVerified: boolean;
  repairAttemptCount: number;
  scoutPendingCount: number;
  pendingCount: number;
  documentControlCount: number;
  acceptanceStatus: DrawingPagePlan["layout_evaluation"]["status"];
  acceptanceReasons: string[];
  acceptanceFingerprint: string;
  acceptanceCoverage: number;
  acceptancePendingCount: number;
  semanticRoleConflictCount: number;
  readTaskCount: number;
  suppressedDuplicateCount: number;
  consistent: boolean;
}

export function drawingIrLayoutStatistics(
  page: DrawingPagePlan,
): DrawingIrLayoutStatistics {
  const actualPendingCount = page.regions.filter(
    (region) => region.region_type === "unknown"
      && region.semantic_role !== "document_control",
  ).length;
  const actualDocumentControlCount = page.regions.filter(
    (region) => region.semantic_role === "document_control",
  ).length;
  return {
    scoutCoverage: page.layout_coverage_ratio,
    finalCoverage: page.layout_final_coverage_ratio,
    finalCoverageVerified: page.layout_final_coverage_verified,
    repairAttemptCount: page.layout_repair_attempt_count,
    scoutPendingCount: page.layout_unassigned_region_count,
    pendingCount: page.layout_pending_region_count,
    documentControlCount: page.layout_document_control_region_count,
    acceptanceStatus: page.layout_evaluation.status,
    acceptanceReasons: page.layout_evaluation.reason_codes,
    acceptanceFingerprint: page.layout_evaluation.fingerprint,
    acceptanceCoverage: page.layout_evaluation.coverage_ratio,
    acceptancePendingCount: page.layout_evaluation.pending_region_count,
    semanticRoleConflictCount: (
      page.layout_evaluation.semantic_role_conflict_count
    ),
    readTaskCount: page.layout_evaluation.read_task_count,
    suppressedDuplicateCount: (
      page.layout_evaluation.suppressed_duplicate_count
    ),
    consistent: (
      page.layout_final_coverage_verified
      && page.layout_pending_region_count === actualPendingCount
      && page.layout_document_control_region_count === actualDocumentControlCount
      && page.layout_final_coverage_ratio >= page.layout_coverage_ratio
    ),
  };
}

export function drawingIrExtractionRuns(
  report: DrawingAnalysisReportResponse,
): DrawingIrExtractionRun[] {
  const ir = report.drawing_ir;
  if (!ir) return [];
  return ir.pages.flatMap((page) => [
    ...page.crops.map((crop) => ({
      id: crop.id,
      attachmentId: crop.attachment_id,
      page: page.page,
      purpose: crop.purpose,
      evidenceReference: drawingRegionReference(
        page.attachment_sha256,
        page.page,
        crop.normalized_bbox,
      ),
      method: crop.processing_method,
      status: crop.processing_status,
      attemptCount: crop.attempt_count,
      candidateCount: crop.candidate_count,
      failureCode: crop.failure_code,
      elapsedMs: crop.elapsed_ms,
      tileIndex: crop.tile_index,
      tileCount: crop.tile_count,
      retryStrategy: crop.retry_strategy,
    })),
    {
      id: `${page.attachment_id}:${page.page}:omission-audit`,
      attachmentId: page.attachment_id,
      page: page.page,
      purpose: "omission_audit",
      evidenceReference: page.whole_page_ref,
      method: "vision_audit",
      status: page.omission_audit_status,
      attemptCount: page.omission_audit_attempt_count,
      candidateCount: page.omission_audit_candidate_count,
      failureCode: page.omission_audit_failure_code,
      elapsedMs: null,
      tileIndex: 1,
      tileCount: 1,
      retryStrategy: null,
    },
  ]);
}

function drawingRegionReference(
  sha256: string,
  page: number,
  bbox: [number, number, number, number],
): string {
  const locator = bbox
    .map((value) => value.toFixed(6).replace(/0+$/, "").replace(/\.$/, ""))
    .join(",");
  return `drawing:${sha256}:page:${page}:region:${locator}`;
}
