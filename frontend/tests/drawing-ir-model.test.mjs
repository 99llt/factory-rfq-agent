import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadModel() {
  const moduleUrl = new URL("../app/drawing-ir/drawing-ir-model.ts", import.meta.url);
  const source = await readFile(moduleUrl, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fileURLToPath(moduleUrl),
  });
  const loaded = { exports: {} };
  new Function("require", "module", "exports", compiled.outputText)(
    createRequire(moduleUrl),
    loaded,
    loaded.exports,
  );
  return loaded.exports;
}

test("Drawing IR rows keep OCR confidence and feature-binding confidence separate", async () => {
  const { drawingIrRows } = await loadModel();
  const rows = drawingIrRows({
    drawing_ir: {
      schema_version: "drawing-ir.v1",
      mode: "shadow",
      report_id: "report-1",
      pages: [],
      observations: [{
        id: "observation-1",
        kind: "thread",
        value: "M11x1",
        attachment_id: "attachment-1",
        page: 1,
        evidence_ref: "drawing:abc:page:1:region:0.1,0.2,0.3,0.1",
        evidence_text: "M11x1",
        normalized_bbox: [0.1, 0.2, 0.3, 0.1],
        source: "vision",
        source_confidence: 0.96,
        technical_status: "uncertain",
        region_id: "region-1",
        region_type: "dimension_cluster",
        subject_ref: null,
        subject_hint: "中心内螺纹",
        feature_type_hint: "thread",
        feature_label_hint: "中心内螺纹",
        binding_confidence_hint: 0.84,
      }],
      features: [{
        id: "feature-1",
        feature_type: "thread",
        label: "中心内螺纹",
        attachment_id: "attachment-1",
        page: 1,
        observation_ids: ["observation-1"],
      }],
      bindings: [{
        observation_id: "observation-1",
        feature_id: "feature-1",
        confidence: 0.84,
        status: "bound",
        reason_codes: ["vision_feature_binding"],
      }],
    },
  });

  assert.equal(rows.length, 1);
  assert.equal(rows[0].sourceConfidence, 0.96);
  assert.equal(rows[0].normalizedValue, "M11x1");
  assert.equal(rows[0].normalizationVersion, "drawing-observation.v1");
  assert.equal(rows[0].bindingConfidence, 0.84);
  assert.equal(rows[0].attachmentId, "attachment-1");
  assert.equal(rows[0].featureLabel, "中心内螺纹");
  assert.equal(rows[0].bindingStatus, "bound");
});

test("M3 summary and rows expose persisted binding terminal state and evidence", async () => {
  const { drawingIrM3Summary, drawingIrRows } = await loadModel();
  const sha256 = "b".repeat(64);
  const report = {
    drawing_ir: {
      pages: [{
        attachment_id: "attachment-1",
        attachment_sha256: sha256,
        regions: [],
      }],
      observations: [{
        id: "observation-1",
        kind: "dimensional_tolerance",
        value: "Ø12.7 0/-0.1",
        normalized_value: "Ø12.7 0/-0.1",
        attachment_id: "attachment-1",
        page: 1,
        evidence_ref: `drawing:${sha256}:page:1:region:0.3,0.4,0.1,0.04`,
        evidence_text: "Ø12.7 0/-0.1",
        normalized_bbox: [0.3, 0.4, 0.1, 0.04],
        source: "vision",
        source_confidence: 0.97,
        technical_status: "verified",
        region_id: "region-dimensions",
        region_type: "dimension_cluster",
        subject_ref: null,
        subject_hint: null,
        feature_type_hint: null,
        feature_label_hint: null,
        binding_confidence_hint: null,
        evidence_refs: [],
        sources: ["vision"],
        extractor_version: "m2",
        binding_basis_hint: null,
        binding_evidence_bbox: null,
      }],
      features: [{
        id: "feature-1",
        feature_type: "bore",
        label: "中心孔",
        attachment_id: "attachment-1",
        page: 1,
        observation_ids: ["observation-1"],
      }],
      bindings: [{
        observation_id: "observation-1",
        feature_id: "feature-1",
        confidence: 0.91,
        status: "bound",
        reason_codes: ["m3_visual_binding"],
        view_region_id: "region-right-view",
        binding_evidence_bbox: [0.27, 0.31, 0.24, 0.18],
      }],
      views: [{
        id: "view-1",
        attachment_id: "attachment-1",
        page: 1,
        view_type: "drawing_view_candidate",
        label: "右视图",
        normalized_bbox: [0.2, 0.2, 0.4, 0.5],
        confidence: 0.94,
        region_id: "region-right-view",
      }],
      binding_evaluation: {
        status: "completed",
        observation_count: 1,
        bound_count: 1,
        ambiguous_count: 0,
        unbound_count: 0,
        issue_codes: [],
        fingerprint: "c".repeat(64),
        eligible_observation_ids: ["observation-1"],
      },
    },
  };

  const rows = drawingIrRows(report);
  const summary = drawingIrM3Summary(report);

  assert.equal(rows[0].viewLabel, "右视图");
  assert.equal(rows[0].m3Evaluated, true);
  assert.equal(
    rows[0].bindingEvidenceReference,
    `drawing:${sha256}:page:1:region:0.27,0.31,0.24,0.18`,
  );
  assert.equal(summary.available, true);
  assert.equal(summary.completed, true);
  assert.equal(summary.boundCount, 1);
  assert.equal(summary.unboundCount, 0);
});

test("M2 region results expose one persisted terminal outcome per M1 region", async () => {
  const { drawingIrM2RegionResults } = await loadModel();
  const results = drawingIrM2RegionResults({
    drawing_ir: {
      pages: [{
        regions: [{
          id: "region-title",
          region_type: "title_block",
          label: "标题栏",
        }, {
          id: "region-view",
          region_type: "drawing_view",
          label: "主视图",
        }],
      }],
      observation_outcomes: [{
        region_id: "region-title",
        attachment_id: "attachment-1",
        page: 1,
        status: "extracted",
        observation_ids: ["observation-material"],
        crop_ids: ["crop-title"],
        issue_codes: [],
      }, {
        region_id: "region-view",
        attachment_id: "attachment-1",
        page: 1,
        status: "needs_review",
        observation_ids: [],
        crop_ids: ["crop-view"],
        issue_codes: ["crop_deferred"],
      }],
    },
  });

  assert.deepEqual(results, [{
    regionId: "region-title",
    attachmentId: "attachment-1",
    page: 1,
    regionType: "title_block",
    label: "标题栏",
    status: "extracted",
    observationCount: 1,
    cropCount: 1,
    issueCodes: [],
  }, {
    regionId: "region-view",
    attachmentId: "attachment-1",
    page: 1,
    regionType: "drawing_view",
    label: "主视图",
    status: "needs_review",
    observationCount: 0,
    cropCount: 1,
    issueCodes: ["crop_deferred"],
  }]);
});

test("legacy reports are represented as unavailable instead of guessed", async () => {
  const { drawingIrRows } = await loadModel();
  assert.deepEqual(drawingIrRows({ drawing_ir: null }), []);
});

test("M1 layout statistics distinguish scout gaps from all final pending regions", async () => {
  const { drawingIrLayoutStatistics } = await loadModel();
  const page = {
    layout_coverage_ratio: 0.54,
    layout_final_coverage_ratio: 0.71,
    layout_final_coverage_verified: true,
    layout_repair_attempt_count: 1,
    layout_unassigned_region_count: 1,
    layout_pending_region_count: 2,
    layout_document_control_region_count: 1,
    layout_evaluation: {
      status: "needs_review",
      reason_codes: ["layout_pending_regions"],
      fingerprint: "a".repeat(64),
      coverage_ratio: 0.71,
      pending_region_count: 2,
      semantic_role_conflict_count: 0,
      read_task_count: 3,
      suppressed_duplicate_count: 1,
      schema_version: "drawing-ir.v1",
    },
    regions: [{
      region_type: "unknown",
      semantic_role: "manufacturing",
    }, {
      region_type: "unknown",
      semantic_role: "unknown",
    }, {
      region_type: "unknown",
      semantic_role: "document_control",
    }, {
      region_type: "drawing_view",
      semantic_role: "manufacturing",
    }],
  };

  assert.deepEqual(drawingIrLayoutStatistics(page), {
    scoutCoverage: 0.54,
    finalCoverage: 0.71,
    finalCoverageVerified: true,
    repairAttemptCount: 1,
    scoutPendingCount: 1,
    pendingCount: 2,
    documentControlCount: 1,
    acceptanceStatus: "needs_review",
    acceptanceReasons: ["layout_pending_regions"],
    acceptanceFingerprint: "a".repeat(64),
    acceptanceCoverage: 0.71,
    acceptancePendingCount: 2,
    semanticRoleConflictCount: 0,
    readTaskCount: 3,
    suppressedDuplicateCount: 1,
    consistent: true,
  });
  assert.equal(
    drawingIrLayoutStatistics({
      ...page,
      layout_pending_region_count: 1,
    }).consistent,
    false,
  );
  assert.equal(
    drawingIrLayoutStatistics({
      ...page,
      layout_final_coverage_verified: false,
    }).consistent,
    false,
  );
});

test("Drawing IR extraction runs expose every crop and the omission audit", async () => {
  const { drawingIrExtractionRuns } = await loadModel();
  const runs = drawingIrExtractionRuns({
    drawing_ir: {
      pages: [{
        attachment_id: "attachment-1",
        attachment_sha256: "a".repeat(64),
        page: 1,
        whole_page_ref: `drawing:${"a".repeat(64)}:page:1`,
        crops: [{
          id: "crop-technical",
          attachment_id: "attachment-1",
          normalized_bbox: [0.1, 0.2, 0.3, 0.1],
          purpose: "technical_requirements",
          processing_method: "ocr",
          processing_status: "processed",
          attempt_count: 2,
          candidate_count: 4,
          failure_code: null,
          elapsed_ms: 1840,
          tile_index: 1,
          tile_count: 1,
          retry_strategy: "downscaled_after_provider_failure",
        }, {
          id: "crop-dimensions",
          attachment_id: "attachment-1",
          normalized_bbox: [0.2, 0.3, 0.4, 0.2],
          purpose: "dimension_cluster",
          processing_method: "vision_tiled",
          processing_status: "empty",
          attempt_count: 1,
          candidate_count: 0,
          failure_code: null,
          elapsed_ms: 920,
          tile_index: 2,
          tile_count: 3,
          retry_strategy: null,
        }],
        omission_audit_status: "processed",
        omission_audit_attempt_count: 1,
        omission_audit_candidate_count: 1,
        omission_audit_failure_code: null,
      }],
    },
  });

  assert.deepEqual(runs, [{
    id: "crop-technical",
    attachmentId: "attachment-1",
    page: 1,
    purpose: "technical_requirements",
    evidenceReference: `drawing:${"a".repeat(64)}:page:1:region:0.1,0.2,0.3,0.1`,
    method: "ocr",
    status: "processed",
    attemptCount: 2,
    candidateCount: 4,
    failureCode: null,
    elapsedMs: 1840,
    tileIndex: 1,
    tileCount: 1,
    retryStrategy: "downscaled_after_provider_failure",
  }, {
    id: "crop-dimensions",
    attachmentId: "attachment-1",
    page: 1,
    purpose: "dimension_cluster",
    evidenceReference: `drawing:${"a".repeat(64)}:page:1:region:0.2,0.3,0.4,0.2`,
    method: "vision_tiled",
    status: "empty",
    attemptCount: 1,
    candidateCount: 0,
    failureCode: null,
    elapsedMs: 920,
    tileIndex: 2,
    tileCount: 3,
    retryStrategy: null,
  }, {
    id: "attachment-1:1:omission-audit",
    attachmentId: "attachment-1",
    page: 1,
    purpose: "omission_audit",
    evidenceReference: `drawing:${"a".repeat(64)}:page:1`,
    method: "vision_audit",
    status: "processed",
    attemptCount: 1,
    candidateCount: 1,
    failureCode: null,
    elapsedMs: null,
    tileIndex: 1,
    tileCount: 1,
    retryStrategy: null,
  }]);
});
