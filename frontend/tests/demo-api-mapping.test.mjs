import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadDemoApi() {
  const moduleUrl = new URL("../app/demo/demo-api.ts", import.meta.url);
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
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  const localRequire = createRequire(moduleUrl);
  const testRequire = (specifier) => specifier === "./demo-pending"
    ? { fileSha256: async () => "a".repeat(64) }
    : localRequire(specifier);
  execute(
    testRequire,
    loaded,
    loaded.exports,
    fileURLToPath(moduleUrl),
    dirname(fileURLToPath(moduleUrl)),
  );
  return loaded.exports;
}

test("演示 API 只映射允许公开的节点诊断字段", async () => {
  const { createDemoGateway } = await loadDemoApi();
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({
    session_id: "session-1",
    expires_at: "2026-07-17T08:00:00+08:00",
    message_limit: 30,
    closed: false,
    messages: [{
      id: "message-1",
      sender: "agent",
      body: "已安全回退。",
      sent_at: "2026-07-16T08:00:00+08:00",
      run_id: "run-1",
      summary: null,
      attachments: [],
      feedback: null,
      diagnostics: {
        status: "fallback",
        failure_stage: "model_call",
        model_call_count: 2,
        model_mode: "standard",
        input_tokens: 480,
        output_tokens: 360,
        format_retry_used: true,
        thinking_review_used: false,
        degraded_mode: true,
        fallback_code: "model_output_truncated",
        steps: [{
          node: "model_completed",
          status: "failed",
          duration_ms: 1250,
          attempt: 2,
          error_code: "model_call_failed",
          exception: "hidden",
        }, {
          node: "skill_step_executed",
          status: "failed",
          duration_ms: 2,
          attempt: null,
          error_code: "synthetic_private_failure_detail",
        }],
        raw_prompt: "hidden",
        customer_text: "hidden",
        reasoning_content: "hidden",
        exception: "hidden",
      },
    }],
  }), { status: 200, headers: { "Content-Type": "application/json" } });

  try {
    const snapshot = await createDemoGateway("http://127.0.0.1:8010").sendMessage("token", { body: "test", attachmentIds: [] });
    assert.deepEqual(snapshot.messages[0].diagnostics, {
      status: "fallback",
      failureStage: "model_call",
      modelCallCount: 2,
      modelMode: "standard",
      inputTokens: 480,
      outputTokens: 360,
      formatRetryUsed: true,
      thinkingReviewUsed: false,
      degradedMode: true,
      fallbackCode: "model_output_truncated",
      steps: [{
        node: "model_completed",
        status: "failed",
        durationMs: 1250,
        attempt: 2,
        errorCode: "model_call_failed",
      }, {
        node: "skill_step_executed",
        status: "failed",
        durationMs: 2,
        attempt: null,
        errorCode: null,
      }],
    });
    assert.doesNotMatch(JSON.stringify(snapshot.messages[0].diagnostics), /hidden|raw_prompt|customer_text|reasoning|exception|synthetic_private/);
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("演示消息携带稳定幂等编号并映射正式链路关联状态", async () => {
  const { createDemoGateway } = await loadDemoApi();
  const previousFetch = globalThis.fetch;
  let submitted = null;
  globalThis.fetch = async (_url, init) => {
    submitted = JSON.parse(String(init.body));
    return new Response(JSON.stringify({
      session_id: "session-1",
      expires_at: "2026-07-17T08:00:00+08:00",
      message_limit: 30,
      closed: false,
      linked_conversation_id: "conversation-1",
      linked_message_id: "message-1",
      linked_inquiry_id: null,
      processing_status: "pending",
      messages: [],
    }), { status: 202, headers: { "Content-Type": "application/json" } });
  };

  try {
    const snapshot = await createDemoGateway("http://127.0.0.1:8010").sendMessage(
      "token",
      { body: "test", attachmentIds: [], clientMessageId: "client-message-1" },
    );
    assert.deepEqual(submitted, {
      body: "test",
      attachment_ids: [],
      client_message_id: "client-message-1",
    });
    assert.equal(snapshot.linkedConversationId, "conversation-1");
    assert.equal(snapshot.linkedMessageId, "message-1");
    assert.equal(snapshot.linkedInquiryId, null);
    assert.equal(snapshot.processingStatus, "pending");
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("独立演示提交包级图纸分析并只映射安全摘要", async () => {
  const { createDemoGateway } = await loadDemoApi();
  const previousFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    return new Response(JSON.stringify({
      id: "public-analysis-1",
      status: "succeeded",
      error_code: null,
      reused: false,
      attachments: [
        { attachment_id: "demo-pdf", filename: "定位块.pdf", role: "primary_drawing" },
        { attachment_id: "demo-step", filename: "定位块.step", role: "companion_model" },
      ],
      summary: {
        technical_status: "verified",
        facts: [{
          kind: "material",
          value: "6061-T6",
          confidence: 0.99,
          technical_status: "verified",
          evidence_refs: [{
            attachment_id: "demo-pdf",
            page: 1,
            ref: `drawing:${"a".repeat(64)}:page:1:region:0.1,0.2,0.3,0.04`,
            normalized_bbox: [0.1, 0.2, 0.3, 0.04],
          }],
        }],
        issues: [],
      },
      task_id: "private-task-must-not-map",
      report_id: "private-report-must-not-map",
      fingerprint: "private-fingerprint-must-not-map",
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  };

  try {
    const result = await createDemoGateway("http://127.0.0.1:8010").startDrawingAnalysis(
      "demo-token",
      {
        clientAnalysisId: "analysis-command-1",
        attachments: [
          { attachmentId: "demo-pdf", role: "primary_drawing" },
          { attachmentId: "demo-step", role: "companion_model" },
        ],
      },
    );

    assert.equal(new URL(calls[0].url).pathname, "/api/v1/demo/drawing-analyses");
    assert.deepEqual(JSON.parse(String(calls[0].init.body)), {
      client_analysis_id: "analysis-command-1",
      attachments: [
        { attachment_id: "demo-pdf", role: "primary_drawing" },
        { attachment_id: "demo-step", role: "companion_model" },
      ],
    });
    assert.equal(result.id, "public-analysis-1");
    assert.equal(result.status, "succeeded");
    assert.equal(result.attachments[0].filename, "定位块.pdf");
    assert.equal(result.summary.technicalStatus, "verified");
    assert.equal(result.summary.facts[0].evidenceRefs[0].attachmentId, "demo-pdf");
    assert.doesNotMatch(JSON.stringify(result), /private-task|private-report|fingerprint/);
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("演示 API 错误保留 HTTP 状态供轮询判断是否重试", async () => {
  const { createDemoGateway } = await loadDemoApi();
  const previousFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(
    JSON.stringify({ detail: "演示会话已失效" }),
    { status: 401, headers: { "Content-Type": "application/json" } },
  );

  try {
    await assert.rejects(
      createDemoGateway("http://127.0.0.1:8010").loadDrawingAnalysis(
        "expired-token",
        "analysis-1",
      ),
      (error) => error instanceof Error
        && error.message === "演示会话已失效"
        && error.status === 401,
    );
  } finally {
    globalThis.fetch = previousFetch;
  }
});
