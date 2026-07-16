import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadApiClient() {
  const moduleUrl = new URL("../app/api-client.ts", import.meta.url);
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

const backendSnapshot = {
  inquiry: {
    id: "inquiry-01",
    conversation_id: "conversation-01",
    source_channel: "customer_demo",
    customer_label: "测试客户",
    version: 3,
    clarification_attempts: 1,
    missing_fields: ["part_name_or_use", "requested_delivery_date"],
    messages: [
      {
        id: "message-01",
        sender: "agent",
        body: "请补充交期。",
        sent_at: "2026-07-14T10:00:00+08:00",
        agent_run_id: "run-01",
        evaluation: { verdict: "partial" },
      },
    ],
    candidates: [
      {
        id: "candidate-01",
        field: "part_name_or_use",
        value: "铝合金支架",
        status: "candidate",
        confidence: 0.91,
        version: 2,
        conflicting_values: ["安装支架"],
        evidence: [
          {
            message_id: "message-00",
            quote: "做一个铝合金支架",
            received_at: "2026-07-14T09:59:00+08:00",
          },
        ],
      },
    ],
    drawing_analyses: [
      {
        message_id: "message-00",
        attachment_id: "attachment-01",
        attachment_sha256: "a".repeat(64),
        disposition: "review_required",
        facts: [
          {
            kind: "material",
            value: "6061-T6",
            confidence: 0.93,
            evidence_ref: `drawing:${"a".repeat(64)}:page:1:line:8`,
            requires_owner_confirmation: true,
            evidence: {
              page: 1,
              line: 8,
              kind: "ocr_text",
              excerpt: "材料：6061-T6",
              normalized_bbox: [0.1, 0.2, 0.3, 0.04],
            },
          },
        ],
        blocker_codes: ["drawing_requires_owner_review"],
        warnings: ["ocr_text_requires_owner_confirmation"],
        parser_version: "universal-drawing-v1+pypdf",
        pages_processed: 2,
        requires_owner_review: true,
      },
    ],
  },
  owner_tasks: [
    {
      id: "task-01",
      kind: "manual_quote",
      title: "录入报价",
      reason: "信息已齐",
      created_at: "2026-07-14T10:01:00+08:00",
      state: "open",
      evidence_summary: "客户原话",
    },
  ],
  runs: [
    {
      id: "run-01",
      status: "completed",
      action_label: "追问交期",
      duration_ms: 1234,
      input_tokens: 100,
      output_tokens: 20,
      versions: {
        model: "deepseek-v4-pro",
        prompt: "p1",
        skills: "s1",
        rules: "r1",
        code: "c1",
      },
      nodes: [
        {
          id: "node-01",
          sequence: 1,
          node_name: "model_completed",
          node_label: "模型完成",
          business_summary: "识别候选要求",
          input_summary: "脱敏输入",
          output_summary: "结构化候选",
          duration_ms: 900,
          input_tokens: 100,
          output_tokens: 20,
          model: "deepseek-v4-pro",
          tool_name: null,
          error_code: null,
          error_message: null,
          evidence: [{ label: "客户消息", reference: "message-00", excerpt: "铝合金支架" }],
        },
      ],
    },
  ],
  metrics: {
    extraction_accuracy: 0.8,
    duplicate_question_rate: 0.1,
    missed_handoff_rate: 0,
    p95_latency_ms: 1800,
    estimated_cost_cny: 0.03,
  },
  worker_state: "online",
};

function jsonResponse(value, init = {}) {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { "content-type": "application/json" },
    ...init,
  });
}

test("owner can authenticate and load a snake_case workspace through the gateway", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return calls.length === 1
      ? jsonResponse({ access_token: "owner-token", token_type: "bearer", owner_name: "老板" }, { status: 201 })
      : jsonResponse(backendSnapshot);
  };
  const gateway = createTrialConsoleGateway({ baseUrl: "http://factory.test/", fetch });

  const session = await gateway.authenticate({ password: "correct horse" });
  const snapshot = await gateway.loadWorkspace(session.accessToken);

  assert.deepEqual(session, { accessToken: "owner-token", ownerName: "老板" });
  assert.equal(calls[0].url, "http://factory.test/api/v1/owner-sessions");
  assert.deepEqual(JSON.parse(calls[0].init.body), { password: "correct horse" });
  assert.equal(calls[1].url, "http://factory.test/api/v1/trial/workspace");
  assert.equal(calls[1].init.headers.Authorization, "Bearer owner-token");
  assert.equal(snapshot.inquiry.sourceChannel, "customer_demo");
  assert.deepEqual(snapshot.inquiry.missingFields, ["part_or_use", "delivery"]);
  assert.equal(snapshot.inquiry.candidates[0].field, "part_or_use");
  assert.equal(snapshot.inquiry.candidates[0].evidence[0].messageId, "message-00");
  assert.equal(snapshot.inquiry.drawingAnalyses[0].attachmentId, "attachment-01");
  assert.equal(snapshot.inquiry.drawingAnalyses[0].facts[0].value, "6061-T6");
  assert.match(snapshot.inquiry.drawingAnalyses[0].facts[0].evidenceReference, /^drawing:/);
  assert.equal(snapshot.inquiry.drawingAnalyses[0].facts[0].evidence.page, 1);
  assert.equal(snapshot.inquiry.drawingAnalyses[0].facts[0].evidence.excerpt, "材料：6061-T6");
  assert.deepEqual(snapshot.inquiry.drawingAnalyses[0].facts[0].evidence.normalizedBoundingBox, [0.1, 0.2, 0.3, 0.04]);
  assert.equal(snapshot.inquiry.drawingAnalyses[0].pagesProcessed, 2);
  assert.equal(snapshot.inquiry.drawingAnalyses[0].requiresOwnerReview, true);
  assert.equal(snapshot.runs[0].nodes[0].businessSummary, "识别候选要求");
  assert.equal(snapshot.metrics.p95LatencyMs, 1800);
});

test("commands use their REST routes, snake_case payloads, and Idempotency-Key", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "http://factory.test",
    fetch: async (url, init) => {
      calls.push({ url: String(url), init });
      return String(url).endsWith("/replays")
        ? jsonResponse({
            snapshot: backendSnapshot,
            comparison: {
              baseline_version: "p1",
              replay_version: "p2",
              dimensions: [
                { label: "动作", baseline: "追问", current: "转人工", outcome: "improved" },
              ],
            },
          })
        : jsonResponse(backendSnapshot);
    },
  });

  await gateway.sendCustomerMessage("token", {
    commandId: "command-message",
    conversationId: "conversation-01",
    body: "我要询价",
    attachmentIds: ["attachment-01", "attachment-02"],
  });
  await gateway.confirmCandidate("token", {
    commandId: "command-candidate",
    inquiryId: "inquiry-01",
    candidateId: "candidate / 01",
    expectedVersion: 3,
  });
  await gateway.submitManualQuote("token", {
    commandId: "command-quote",
    inquiryId: "inquiry-01",
    expectedVersion: 4,
    amount: "1280.00",
    currency: "CNY",
    validDays: 7,
    note: "含税",
  });
  await gateway.approveQuote("token", {
    commandId: "command-review",
    inquiryId: "inquiry-01",
    taskId: "task / review",
    expectedVersion: 5,
    note: "同意",
  });
  await gateway.confirmCustomerAcceptance("token", {
    commandId: "command-accept",
    inquiryId: "inquiry-01",
    taskId: "task-accept",
    expectedVersion: 6,
  });
  await gateway.approveProduction("token", {
    commandId: "command-release",
    inquiryId: "inquiry-01",
    taskId: "task-release",
    expectedVersion: 7,
    note: "二审通过",
  });
  await gateway.evaluateResponse("token", {
    commandId: "command-evaluate",
    runId: "run-01",
    verdict: "partial",
    expectedAction: "handoff_to_owner",
    expectedFields: ["part_or_use", "delivery"],
    expectedCandidates: [
      { field: "part_or_use", value: "铝合金支架" },
      { field: "quantity", value: "100" },
    ],
    issueTags: ["missed_handoff"],
    note: "应转人工",
  });
  const replay = await gateway.replayRun("token", {
    commandId: "command-replay",
    runId: "run-01",
    mode: "dry-run",
    targetVersion: "current",
  });

  assert.deepEqual(
    calls.map((call) => new URL(call.url).pathname),
    [
      "/api/v1/trial/messages",
      "/api/v1/trial/candidates/candidate%20%2F%2001/confirm",
      "/api/v1/trial/quotes/manual",
      "/api/v1/trial/quote-reviews/task%20%2F%20review/approve",
      "/api/v1/trial/customer-acceptances/task-accept/confirm",
      "/api/v1/trial/production-reviews/task-release/approve",
      "/api/v1/trial/evaluations",
      "/api/v1/trial/replays",
    ],
  );
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    conversation_id: "conversation-01",
    body: "我要询价",
    attachment_ids: ["attachment-01", "attachment-02"],
  });
  assert.deepEqual(JSON.parse(calls[2].init.body), {
    inquiry_id: "inquiry-01",
    expected_version: 4,
    amount: "1280.00",
    currency: "CNY",
    valid_days: 7,
    note: "含税",
  });
  assert.deepEqual(JSON.parse(calls[6].init.body), {
    run_id: "run-01",
    verdict: "partial",
    expected_action: "handoff_to_owner",
    expected_fields: ["part_name_or_use", "requested_delivery_date"],
    expected_candidates: [
      ["part_name_or_use", "铝合金支架"],
      ["quantity", "100"],
    ],
    issue_tags: ["missed_handoff"],
    note: "应转人工",
  });
  assert.deepEqual(calls.map((call) => call.init.headers["Idempotency-Key"]), [
    "command-message",
    "command-candidate",
    "command-quote",
    "command-review",
    "command-accept",
    "command-release",
    "command-evaluate",
    "command-replay",
  ]);
  assert.equal(replay.comparison.baselineVersion, "p1");
  assert.equal(replay.comparison.dimensions[0].outcome, "improved");
});

test("backend detail is exposed as a useful typed API error", async () => {
  const { createTrialConsoleGateway, FactoryApiError } = await loadApiClient();
  const gateway = createTrialConsoleGateway({
    baseUrl: "http://factory.test",
    fetch: async () => jsonResponse({ detail: "询单版本已变化，请刷新后重试。" }, { status: 409 }),
  });

  await assert.rejects(
    () => gateway.loadWorkspace("owner-token"),
    (error) => {
      assert.ok(error instanceof FactoryApiError);
      assert.equal(error.status, 409);
      assert.equal(error.message, "询单版本已变化，请刷新后重试。");
      return true;
    },
  );
});

test("message submission waits for the independent Worker and clears its polling timer", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const empty = {
    ...backendSnapshot,
    inquiry: { ...backendSnapshot.inquiry, messages: [], candidates: [] },
    runs: [],
  };
  const queued = {
    ...empty,
    runs: [{ ...backendSnapshot.runs[0], id: "new-run", status: "running", nodes: [] }],
    worker_state: "busy",
  };
  const completed = {
    ...backendSnapshot,
    runs: [{ ...backendSnapshot.runs[0], id: "new-run", status: "completed" }],
    worker_state: "online",
  };
  const responses = [empty, queued, completed];
  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "http://factory.test",
    pollIntervalMs: 2,
    pollTimeoutMs: 100,
    fetch: async (url) => {
      calls.push(String(url));
      return jsonResponse(responses.shift());
    },
  });

  await gateway.loadWorkspace("token");
  const result = await gateway.sendCustomerMessage("token", {
    commandId: "command-message",
    conversationId: "conversation-01",
    body: "继续处理",
    attachmentIds: [],
  });
  await new Promise((resolve) => setTimeout(resolve, 8));

  assert.equal(result.runs[0].status, "completed");
  assert.equal(calls.length, 3, "polling must stop after the Worker run reaches a terminal state");
  assert.equal(new URL(calls[2]).pathname, "/api/v1/trial/workspace");
});

test("browser uploads the original drawing with SHA-256 before requesting typed analysis", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const responses = [
    {
      id: "attachment-01",
      filename: "drawing.pdf",
      media_type: "application/pdf",
      size_bytes: 5,
      sha256: "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
      storage_key: "accepted/attachment-01",
      status: "accepted",
      rejection_reason: null,
      threat: null,
    },
    {
      attachment_id: "attachment-01",
      attachment_sha256: "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
      disposition: "review_required",
      facts: [{
        kind: "material",
        value: "6061-T6",
        confidence: 0.98,
        requires_owner_confirmation: true,
        evidence: {
          attachment_id: "attachment-01",
          attachment_sha256: "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
          page: 1,
          line: 3,
          text: "材料：6061-T6",
          kind: "pdf_text",
          normalized_bbox: null,
        },
      }],
      blocker_codes: ["critical_facts_require_owner_review"],
      warnings: ["drawing_text_is_untrusted"],
      parser_version: "drawing-parser-v1",
      pages_processed: 1,
      requires_owner_review: true,
    },
  ];
  const gateway = createTrialConsoleGateway({
    baseUrl: "http://factory.test",
    fetch: async (url, init) => {
      calls.push({ url: String(url), init });
      return jsonResponse(responses.shift());
    },
  });
  const file = new File(["hello"], "drawing.pdf", { type: "application/pdf" });

  const attachment = await gateway.uploadAttachment("owner-token", {
    file,
    customerRef: "trial-customer",
  });
  const analysis = await gateway.analyzeDrawing("owner-token", {
    commandId: "drawing-analysis-01",
    attachmentId: attachment.id,
    customerRef: "trial-customer",
  });

  assert.equal(new URL(calls[0].url).pathname, "/api/v1/attachments");
  assert.equal(calls[0].init.headers.Authorization, "Bearer owner-token");
  assert.equal(
    calls[0].init.headers["X-Content-SHA256"],
    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
  );
  assert.equal(calls[0].init.headers["X-Customer-Ref"], "trial-customer");
  assert.ok(calls[0].init.body instanceof FormData);
  assert.equal(calls[0].init.body.get("file").name, "drawing.pdf");
  assert.equal(new URL(calls[1].url).pathname, "/api/v1/drawing-analyses");
  assert.equal(calls[1].init.headers["Idempotency-Key"], "drawing-analysis-01");
  assert.deepEqual(JSON.parse(calls[1].init.body), {
    attachment_id: "attachment-01",
    customer_ref: "trial-customer",
  });
  assert.equal(analysis.disposition, "review_required");
  assert.equal(analysis.facts[0].kind, "material");
  assert.equal(analysis.facts[0].page, 1);
  assert.equal(analysis.facts[0].evidenceText, "材料：6061-T6");
  assert.deepEqual(analysis.blockerCodes, ["critical_facts_require_owner_review"]);
});
