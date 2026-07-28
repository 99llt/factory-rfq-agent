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
  assert.equal(rows[0].bindingConfidence, 0.84);
  assert.equal(rows[0].featureLabel, "中心内螺纹");
  assert.equal(rows[0].bindingStatus, "bound");
});

test("legacy reports are represented as unavailable instead of guessed", async () => {
  const { drawingIrRows } = await loadModel();
  assert.deepEqual(drawingIrRows({ drawing_ir: null }), []);
});
