import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadKnowledgeApi() {
  const moduleUrl = new URL("../app/knowledge/knowledge-api.ts", import.meta.url);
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
  const execute = new Function(
    "require",
    "module",
    "exports",
    "__filename",
    "__dirname",
    compiled.outputText,
  );
  execute(
    createRequire(moduleUrl),
    loaded,
    loaded.exports,
    fileURLToPath(moduleUrl),
    dirname(fileURLToPath(moduleUrl)),
  );
  return loaded.exports;
}

const backendDocument = {
  id: "document-01",
  title: "设备能力表",
  category: "equipment_material",
  notes: "2026 年版本",
  version: 1,
  status: "queued",
  filename: "machines.xlsx",
  media_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  size_bytes: 2048,
  sha256: "a".repeat(64),
  cloud_ai_allowed: true,
  active_version: null,
  created_at: "2026-07-14T12:00:00Z",
  updated_at: "2026-07-14T12:00:00Z",
  fine_categories: [],
  chunk_count: 0,
  structured_fact_count: 0,
  warnings: [],
  embedding_model: null,
  embedding_dimensions: null,
  factory_generic_confirmed: false,
  published_at: null,
};

function jsonResponse(value, init = {}) {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "content-type": "application/json" },
    ...init,
  });
}

test("老板能列出资料并把真实文件上传到知识处理队列", async () => {
  const { createKnowledgeGateway } = await loadKnowledgeApi();
  const calls = [];
  const gateway = createKnowledgeGateway({
    baseUrl: "http://factory.test/",
    fetch: async (url, init) => {
      calls.push({ url: String(url), init });
      return jsonResponse(calls.length === 1 ? [backendDocument] : backendDocument, {
        status: calls.length === 1 ? 200 : 201,
      });
    },
  });

  const documents = await gateway.listDocuments();
  const file = new File(["machine,travel\nVMC-01,800"], "machines.csv", { type: "text/csv" });
  const uploaded = await gateway.uploadDocument({
    file,
    category: "equipment_material",
    title: "设备能力表",
    notes: "2026 年版本",
    cloudAiAllowed: true,
  });

  assert.equal(calls[0].url, "http://factory.test/api/v1/knowledge/documents");
  assert.equal(calls[0].init.method, "GET");
  assert.equal(documents[0].cloudAiAllowed, true);
  assert.equal(documents[0].sizeBytes, 2048);
  assert.equal(calls[1].init.method, "POST");
  assert.ok(calls[1].init.body instanceof FormData);
  assert.equal(calls[1].init.body.get("file").name, "machines.csv");
  assert.equal(calls[1].init.body.get("category"), "equipment_material");
  assert.equal(calls[1].init.body.get("title"), "设备能力表");
  assert.equal(calls[1].init.body.get("notes"), "2026 年版本");
  assert.equal(calls[1].init.body.get("cloud_ai_allowed"), "true");
  assert.equal(uploaded.status, "queued");
});

test("审核页能读取 RAG 和台账候选并提交逐条发布决定", async () => {
  const { createKnowledgeGateway } = await loadKnowledgeApi();
  const calls = [];
  const gateway = createKnowledgeGateway({
    baseUrl: "http://factory.test",
    fetch: async (url, init) => {
      calls.push({ url: String(url), init });
      if (calls.length === 1) {
        return jsonResponse({
          document: { ...backendDocument, status: "review_required", chunk_count: 1, structured_fact_count: 1 },
          chunks: [{
            id: "chunk-01",
            content: "VMC-01 的 X 行程为 800 mm。",
            source: { sheet: "设备", cell_range: "A2:B2" },
            review_status: "pending",
            reviewed_content: null,
            review_action: null,
            reviewed_at: null,
          }],
          structured_facts: [{
            id: "fact-01",
            record_type: "machine",
            record_key: "VMC-01",
            payload: { machine_code: "VMC-01", model: "V850", process: "铣削" },
            source: { sheet: "设备", cell_range: "A2:C2" },
            confidence: 0.94,
            review_status: "conflict",
            conflict_record_id: "machine-existing",
            reviewed_payload: null,
            reviewed_record_key: null,
            review_action: null,
            reviewed_at: null,
          }],
        });
      }
      return jsonResponse({ ...backendDocument, status: "published", active_version: 1 });
    },
  });

  const review = await gateway.getReview("document / 01");
  await gateway.publish("document / 01", {
    decisions: [{
      candidateId: review.structuredFacts[0].id,
      action: "replace",
      payload: review.structuredFacts[0].payload,
      conflictRecordId: review.structuredFacts[0].conflictRecordId,
    }],
    chunkDecisions: [{
      chunkId: review.chunks[0].id,
      action: "accept",
      content: "VMC-01 的 X 行程为 800 mm。",
    }],
    factoryGenericConfirmed: true,
  });

  assert.equal(new URL(calls[0].url).pathname, "/api/v1/knowledge/documents/document%20%2F%2001/review");
  assert.equal(review.chunks[0].source.cellRange, "A2:B2");
  assert.equal(review.structuredFacts[0].conflictRecordId, "machine-existing");
  assert.equal(new URL(calls[1].url).pathname, "/api/v1/knowledge/documents/document%20%2F%2001/publish");
  assert.deepEqual(JSON.parse(calls[1].init.body), {
    decisions: [{
      candidate_id: "fact-01",
      action: "replace",
      payload: { machine_code: "VMC-01", model: "V850", process: "铣削" },
      conflict_record_id: "machine-existing",
    }],
    chunk_decisions: [{
      chunk_id: "chunk-01",
      action: "accept",
      content: "VMC-01 的 X 行程为 800 mm。",
    }],
    factory_generic_confirmed: true,
  });
});

test("发布时出现新台账冲突会保留可重试所需的当前记录编号", async () => {
  const { createKnowledgeGateway, KnowledgeApiError } = await loadKnowledgeApi();
  const gateway = createKnowledgeGateway({
    baseUrl: "http://factory.test",
    fetch: async () => jsonResponse({
      detail: {
        code: "UnresolvedStructuredConflict",
        message: "Candidate fact-01 conflicts with an active structured record.",
        current_conflict_record_id: "machine-current",
        candidate_id: "fact-01",
      },
    }, { status: 409 }),
  });

  await assert.rejects(
    () => gateway.publish("document-01", {
      decisions: [{ candidateId: "fact-01", action: "accept", payload: { machine_code: "VMC-01" } }],
      chunkDecisions: [],
      factoryGenericConfirmed: true,
    }),
    (error) => {
      assert.ok(error instanceof KnowledgeApiError);
      assert.equal(error.currentConflictRecordId, "machine-current");
      assert.equal(error.candidateId, "fact-01");
      return true;
    },
  );
});
