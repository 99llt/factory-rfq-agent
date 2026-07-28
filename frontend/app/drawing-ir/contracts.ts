export type DrawingIrMode = "legacy" | "shadow" | "active";
export type DrawingBindingStatus = "bound" | "ambiguous" | "unbound";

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
  }>;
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
}

export interface DrawingIr {
  schema_version: "drawing-ir.v1";
  mode: DrawingIrMode;
  report_id: string;
  pages: DrawingPagePlan[];
  observations: DrawingIrObservation[];
  features: DrawingIrFeature[];
  bindings: DrawingIrBinding[];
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
  evidenceText: string;
  evidenceReference: string;
  page: number;
  regionType: string;
  source: string;
  sourceConfidence: number;
  bindingConfidence: number;
  bindingStatus: DrawingBindingStatus;
  bindingReasons: string[];
  featureType: string;
  featureLabel: string;
  subjectHint: string | null;
  quoteRelevant: boolean;
}
