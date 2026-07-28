import type {
  DrawingAnalysisReportResponse,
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
