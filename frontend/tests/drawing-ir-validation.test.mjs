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
  assert.match(source, /initial_semantic_role/);
  assert.match(source, /制造信息/);
  assert.match(source, /角色待定/);
  assert.match(source, /classification_evidence_refs\.length/);
});

test("M1.1 page map exposes truthful final statistics and an acceptance signal", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.match(source, /粗扫覆盖/);
  assert.match(source, /降级框覆盖/);
  assert.match(source, /当前待定/);
  assert.match(source, /粗扫待定/);
  assert.match(source, /文控/);
  assert.match(source, /M1\.1 统计一致/);
  assert.match(source, /固定降级框统计一致（不代表 M1 通过）/);
  assert.match(source, /M1\.1 统计未验证，本页不能通过/);
  assert.match(source, /M1\.1 统计不一致，本页不能通过/);
  assert.match(source, /模型请求/);
  assert.doesNotMatch(source, /粗扫 \{page\.layout_attempt_count\} 次/);
});

test("M1.5 page map exposes one final verdict with actionable reasons", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.match(source, /M1 通过/);
  assert.match(source, /M1 需核对/);
  assert.match(source, /M1 失败/);
  assert.match(source, /布局覆盖低于 90%/);
  assert.match(source, /角色冲突/);
  assert.match(source, /读取任务/);
  assert.match(source, /合并重复/);
  assert.match(source, /稳定指纹/);
});

test("the single M2 completion verdict is visible without M1-owned routing", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.doesNotMatch(source, /detail_scan_required/);
  assert.match(source, /M2 已完成，等待人工验收/);
  assert.match(source, /M2 未完成：还有/);
});

test("M3 has one truthful completion verdict and per-fact binding evidence", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.match(source, /M3 已执行，等待人工验收/);
  assert.match(source, /M3 未完成/);
  assert.match(source, /旧报告没有 M3 运行结果/);
  assert.match(source, /已绑定到/);
  assert.match(source, /未绑定/);
  assert.match(source, /查看绑定证据/);
  assert.match(source, /drawingIrM3Summary/);
});
