import type {
  DrawingAnalysisReportResponse,
  DrawingIrExtractionRun,
  DrawingIrRow,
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
  return ir.observations.map((observation) => {
    const binding = bindings.get(observation.id);
    const feature = binding?.feature_id ? features.get(binding.feature_id) : undefined;
    return {
      id: observation.id,
      kind: observation.kind,
      value: observation.value,
      evidenceText: observation.evidence_text,
      evidenceReference: observation.evidence_ref,
      page: observation.page,
      regionType: observation.region_type,
      source: observation.source,
      sourceConfidence: observation.source_confidence,
      bindingConfidence: binding?.confidence ?? 0,
      bindingStatus: binding?.status ?? "unbound",
      bindingReasons: binding?.reason_codes ?? ["missing_binding"],
      featureType: feature?.feature_type ?? observation.feature_type_hint ?? "unknown",
      featureLabel: feature?.label
        ?? observation.feature_label_hint
        ?? observation.subject_hint
        ?? "未绑定特征",
      subjectHint: observation.subject_hint,
      quoteRelevant: QUOTE_RELEVANT_KINDS.has(observation.kind),
    };
  });
}

export function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}

export function drawingIrExtractionRuns(
  report: DrawingAnalysisReportResponse,
): DrawingIrExtractionRun[] {
  const ir = report.drawing_ir;
  if (!ir) return [];
  return ir.pages.flatMap((page) => [
    ...page.crops.map((crop) => ({
      id: crop.id,
      page: page.page,
      purpose: crop.purpose,
      status: crop.processing_status,
      attemptCount: crop.attempt_count,
      candidateCount: crop.candidate_count,
      failureCode: crop.failure_code,
    })),
    {
      id: `${page.attachment_id}:${page.page}:omission-audit`,
      page: page.page,
      purpose: "omission_audit",
      status: page.omission_audit_status,
      attemptCount: page.omission_audit_attempt_count,
      candidateCount: page.omission_audit_candidate_count,
      failureCode: page.omission_audit_failure_code,
    },
  ]);
}
