import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("M1 page-map verification stays available when regional extraction found no facts", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.match(source, /evidenceReference:\s*page\.whole_page_ref/);
  assert.doesNotMatch(source, /const hasPreview = rows\.some/);
  assert.doesNotMatch(source, /disabled=\{busy \|\| !hasPreview\}/);
});

test("locally reclassified regions show coarse and reread provenance", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.match(source, /classification_source === "local_reread"/);
  assert.match(source, /粗扫：/);
  assert.match(source, /局部重读：/);
  assert.match(source, /classification_evidence_refs\.length/);
});
