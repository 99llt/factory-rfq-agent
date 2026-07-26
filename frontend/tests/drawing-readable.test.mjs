import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadDrawingReadable() {
  const moduleUrl = new URL("../app/drawing-readable.ts", import.meta.url);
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

test("英文表面处理和技术要求转成简明中文", async () => {
  const { readableDrawingValue } = await loadDrawingReadable();
  const value = readableDrawingValue(
    "surface_treatment",
    "Surface treatment: Visible surfaces A (3D model violet), sandblast (Sand type: #120). / Coating: hard anodized, black. S=14610 mm2. On the surfaces A contact spots are not allowed.",
  );

  assert.match(value, /A 区可见表面（3D 模型紫色区域）/);
  assert.match(value, /#120 喷砂/);
  assert.match(value, /黑色硬质阳极氧化/);
  assert.match(value, /面积约 14610 mm²/);
  assert.match(value, /A 面不允许有接触痕迹/);
  assert.doesNotMatch(value, /Visible surfaces|sandblast|hard anodized|contact spots/);
});

test("尺寸簇和螺纹 OCR 原文被整理成可读标注", async () => {
  const { readableDrawingValue } = await loadDrawingReadable();
  const dimensions = readableDrawingValue(
    "unresolved_annotation",
    "dimension text cluster | nominal 39 | sign - | deviation 0.1 / dimension text cluster | nominal 27 | sign + | deviation 0.1",
  );
  const threads = readableDrawingValue(
    "thread",
    "M42×4(P1)-6g / 2×M2,5-6H/0,25×45° / M43x0,5-6H/0,4x45°",
  );

  assert.equal(dimensions, "尺寸标注：39（-0.1）、27（+0.1）");
  assert.match(threads, /M42，导程 4；螺距 1；公差 6g/);
  assert.match(threads, /2×M2.5；公差 6H；倒角 0.25×45°/);
  assert.match(threads, /M43，螺距 0.5；公差 6H；倒角 0.4×45°/);
});

test("内部字段名显示为业务人员能理解的中文", async () => {
  const { drawingFactLabel } = await loadDrawingReadable();
  assert.equal(drawingFactLabel("technical_note"), "技术要求");
  assert.equal(drawingFactLabel("unresolved_annotation"), "待确认尺寸标注");
  assert.equal(drawingFactLabel("unknown_internal_kind"), "其他图纸信息");
});
