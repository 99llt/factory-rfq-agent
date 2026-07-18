import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadTsModule(moduleUrl, shims = {}) {
  const source = await readFile(moduleUrl, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    fileName: fileURLToPath(moduleUrl),
  });
  const loaded = { exports: {} };
  const baseRequire = createRequire(moduleUrl);
  const testRequire = (specifier) => shims[specifier] ?? baseRequire(specifier);
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  execute(testRequire, loaded, loaded.exports, fileURLToPath(moduleUrl), dirname(fileURLToPath(moduleUrl)));
  return loaded.exports;
}

async function loadPendingModule() {
  const sha256Module = await loadTsModule(new URL("../app/sha256.ts", import.meta.url));
  return loadTsModule(new URL("../app/demo/demo-pending.ts", import.meta.url), {
    "../sha256": sha256Module,
  });
}

function memoryStorage() {
  const values = new Map();
  return {
    getItem(key) { return values.get(key) ?? null; },
    setItem(key, value) { values.set(key, value); },
    removeItem(key) { values.delete(key); },
  };
}

test("图纸签名读取文件内容而不是只依赖文件元数据", async () => {
  const { drawingFileSignature } = await loadPendingModule();
  const metadata = { type: "application/pdf", lastModified: 1_721_174_400_000 };
  const first = new File(["%PDF-first"], "same.pdf", metadata);
  const second = new File(["%PDF-other"], "same.pdf", metadata);

  assert.equal(first.size, second.size);
  assert.notEqual(
    await drawingFileSignature([{ file: first, role: "primary_drawing" }]),
    await drawingFileSignature([{ file: second, role: "primary_drawing" }]),
  );
});

test("待处理图纸命令只恢复到创建它的 Demo 会话", async () => {
  const { clearPendingDemoSend, loadPendingDemoSend, savePendingDemoSend } = await loadPendingModule();
  const storage = memoryStorage();
  const pending = {
    clientMessageId: "message-1",
    clientAnalysisId: "drawing-message-1",
    body: "请按图评估。",
    fileSignature: "content-signature",
    attachments: [{ attachmentId: "attachment-1", role: "primary_drawing" }],
    drawingAnalysisId: "analysis-1",
  };

  savePendingDemoSend(storage, "session-1", pending);
  assert.deepEqual(loadPendingDemoSend(storage, "session-1"), pending);
  assert.equal(loadPendingDemoSend(storage, "session-2"), null);
  clearPendingDemoSend(storage);
  assert.equal(loadPendingDemoSend(storage, "session-1"), null);
});

test("只修改询盘正文会换消息幂等号但复用图纸分析", async () => {
  const { reconcilePendingDemoSend } = await loadPendingModule();
  const pending = {
    clientMessageId: "message-1",
    clientAnalysisId: "drawing-message-1",
    body: "旧正文",
    fileSignature: "drawing-signature",
    attachments: [{ attachmentId: "attachment-1", role: "primary_drawing" }],
    drawingAnalysisId: "analysis-1",
  };

  const bodyOnly = reconcilePendingDemoSend(
    pending,
    "新正文",
    "drawing-signature",
    () => "message-2",
  );
  assert.equal(bodyOnly.drawingsChanged, false);
  assert.equal(bodyOnly.pending.clientMessageId, "message-2");
  assert.equal(bodyOnly.pending.clientAnalysisId, "drawing-message-1");
  assert.equal(bodyOnly.pending.drawingAnalysisId, "analysis-1");
  assert.deepEqual(bodyOnly.pending.attachments, pending.attachments);

  const changedDrawing = reconcilePendingDemoSend(
    pending,
    "新正文",
    "different-drawing-signature",
    () => "message-3",
  );
  assert.equal(changedDrawing.drawingsChanged, true);
  assert.equal(changedDrawing.pending.clientAnalysisId, "drawing-message-3");
  assert.equal(changedDrawing.pending.drawingAnalysisId, null);
  assert.deepEqual(changedDrawing.pending.attachments, []);
});
