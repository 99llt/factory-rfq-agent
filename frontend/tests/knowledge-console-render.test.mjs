import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function loadKnowledgeConsole() {
  const componentUrl = new URL("../app/knowledge/knowledge-console.tsx", import.meta.url);
  const source = await readFile(componentUrl, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fileURLToPath(componentUrl),
  });
  const componentModule = { exports: {} };
  const localRequire = createRequire(componentUrl);
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  execute(
    localRequire,
    componentModule,
    componentModule.exports,
    fileURLToPath(componentUrl),
    dirname(fileURLToPath(componentUrl)),
  );
  return componentModule.exports;
}

const gateway = new Proxy({}, {
  get() {
    return async () => { throw new Error("SSR must not call the knowledge gateway"); };
  },
});

test("知识网页呈现真实上传、审核和本地/云端处理边界", async () => {
  const { KnowledgeConsole } = await loadKnowledgeConsole();
  const html = renderToStaticMarkup(React.createElement(KnowledgeConsole, {
    gateway,
    initialDocuments: [],
  }));

  for (const label of [
    "知识资料",
    "上传资料",
    "审核队列",
    "问答验证",
    "本地处理",
    "DeepSeek 云端",
  ]) {
    assert.match(html, new RegExp(label));
  }
  const source = await readFile(new URL("../app/knowledge/knowledge-console.tsx", import.meta.url), "utf8");
  assert.match(source, /PDF、Word、Excel、CSV、Markdown 或纯文本/);
  assert.match(source, /工厂通用资料/);
  assert.match(source, /客户图纸、合同和单次询单附件请放到对应询单/);
  assert.doesNotMatch(html, /业务负责人|可见范围|演示数据/);
});

test("审核草稿要求老板对每个 RAG 段落和台账候选显式选择", async () => {
  const { ReviewWorkspace } = await loadKnowledgeConsole();
  const review = {
    document: {
      id: "document-01", title: "设备能力表", category: "equipment_material", notes: "", version: 1,
      status: "review_required", filename: "machines.csv", mediaType: "text/csv", sizeBytes: 100,
      sha256: "a".repeat(64), cloudAiAllowed: true, activeVersion: null,
      createdAt: "2026-07-14T12:00:00Z", updatedAt: "2026-07-14T12:00:00Z",
      fineCategories: [], chunkCount: 1, structuredFactCount: 1, warnings: [],
      embeddingModel: "BAAI/bge-small-zh-v1.5", embeddingDimensions: 512,
      factoryGenericConfirmed: false, publishedAt: null,
    },
    chunks: [{ id: "chunk-01", content: "X 行程 800 mm", source: { sheet: "设备" }, reviewStatus: "pending", reviewedContent: null, reviewAction: null, reviewedAt: null }],
    structuredFacts: [{ id: "fact-01", recordType: "machine", recordKey: "VMC-01", payload: { machine_code: "VMC-01" }, source: { sheet: "设备" }, confidence: 0.9, reviewStatus: "pending", conflictRecordId: null, reviewedPayload: null, reviewedRecordKey: null, reviewAction: null, reviewedAt: null }],
  };

  const html = renderToStaticMarkup(React.createElement(ReviewWorkspace, {
    review,
    busy: false,
    publish: async () => {},
  }));

  assert.equal((html.match(/请选择审核结果/g) ?? []).length, 2);
});

test("审核期间旧冲突消失时会恢复为普通候选", async () => {
  const { changedConflict } = await loadKnowledgeConsole();
  const error = Object.assign(new Error("conflict changed"), {
    candidateId: "fact-01",
    currentConflictRecordId: null,
  });

  assert.deepEqual(changedConflict(error), { candidateId: "fact-01", recordId: null });
});
