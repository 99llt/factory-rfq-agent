import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

async function loadApiClient() {
  const moduleUrl = new URL("../app/owner/api-client.ts", import.meta.url);
  const source = await readFile(moduleUrl, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  });
  const loaded = { exports: {} };
  const localRequire = createRequire(moduleUrl);
  new Function("require", "module", "exports", compiled.outputText)(
    (specifier) => specifier === "../sha256"
      ? { sha256Hex: async () => "unused" }
      : localRequire(specifier),
    loaded,
    loaded.exports,
  );
  return loaded.exports;
}

const emptyBackendSnapshot = {
  inquiry: null,
  inquiries: [],
  selected_conversation_id: null,
  owner_tasks: [],
  runs: [],
  metrics: {
    extraction_accuracy: null,
    duplicate_question_rate: null,
    missed_handoff_rate: null,
    p95_latency_ms: null,
    estimated_cost_cny: 0,
  },
  worker_state: "online",
};

test("trial adapter maps drawing review items without losing candidate evidence", async () => {
  const { mapTrialSnapshot } = await loadApiClient();
  const sha = "c".repeat(64);
  const reference = `drawing:${sha}:page:1:line:8`;
  const payload = {
    inquiry: {
      id: "inquiry-001",
      conversation_id: "conversation-001",
      source_channel: "internal_trial",
      customer_label: "测试客户",
      version: 1,
      clarification_attempts: 0,
      missing_fields: [],
      messages: [],
      candidates: [],
      drawing_analyses: [{
        message_id: "message-001",
        attachment_id: "attachment-001",
        attachment_sha256: sha,
        disposition: "review_required",
        facts: [],
        review_items: [{
          id: "review-001",
          review_type: "uncertain",
          code: "drawing_fact_requires_review",
          severity: "warning",
          affected_field: "thread",
          candidates: [{
            id: "candidate-001",
            value: "M42×4-6g",
            confidence: 0.74,
            evidence: [{
              reference,
              page: 1,
              line: 8,
              kind: "vision_region",
              excerpt: "M42×4-6g",
              normalized_bbox: [0.7, 0.4, 0.1, 0.03],
            }],
          }],
          evidence_refs: [reference],
          page: 1,
          occurrence_count: null,
          reason_codes: ["same_field_scope_not_proven"],
          state: "open",
          affects_quote: true,
          blocks_quote: true,
          current_decision: null,
          decision_history: [],
        }],
        blocker_codes: [],
        warnings: [],
        parser_version: "fixture-v2",
        pages_processed: 1,
        requires_owner_review: true,
        schema_version: 2,
      }],
    },
    inquiries: [],
    selected_conversation_id: "conversation-001",
    owner_tasks: [],
    runs: [],
    metrics: {
      extraction_accuracy: null,
      duplicate_question_rate: null,
      missed_handoff_rate: null,
      p95_latency_ms: null,
      estimated_cost_cny: 0,
    },
    worker_state: "online",
  };

  const mapped = mapTrialSnapshot(payload);
  const review = mapped.inquiry.drawingAnalyses[0].reviewItems[0];

  assert.equal(review.affectedField, "thread");
  assert.equal(review.candidates[0].value, "M42×4-6g");
  assert.equal(review.candidates[0].evidence[0].reference, reference);
  assert.deepEqual(review.reasonCodes, ["same_field_scope_not_proven"]);
  assert.equal(review.state, "open");
  assert.equal(review.affectsQuote, true);
  assert.equal(review.blocksQuote, true);
  assert.equal(review.currentDecision, null);
  assert.deepEqual(review.decisionHistory, []);
  assert.deepEqual(
    review.candidates[0].evidence[0].normalizedBoundingBox,
    [0.7, 0.4, 0.1, 0.03],
  );
});

test("trial adapter maps append-only drawing review decisions and sends decision commands idempotently", async () => {
  const { createTrialConsoleGateway, mapTrialSnapshot } = await loadApiClient();
  const decision = {
    id: "decision-001",
    command_id: "drawing-decision-command-001",
    action: "choose",
    candidate_id: "candidate-001",
    resolved_value: "7075-T6",
    subject_ref: null,
    note: "已对照图纸确认",
    decided_by: "owner-001",
    decided_at: "2026-07-19T10:00:00+08:00",
    supersedes_decision_id: null,
  };
  const snapshot = {
    ...emptyBackendSnapshot,
    inquiry: {
      id: "inquiry-001",
      conversation_id: "conversation-001",
      source_channel: "internal_trial",
      customer_label: "测试客户",
      version: 1,
      clarification_attempts: 0,
      missing_fields: [],
      messages: [],
      candidates: [],
      drawing_analyses: [{
        message_id: "message-001",
        attachment_id: "attachment-001",
        attachment_sha256: "d".repeat(64),
        disposition: "review_required",
        facts: [],
        review_items: [{
          id: "review-001",
          review_type: "conflict",
          code: "drawing_fact_conflict",
          severity: "blocker",
          affected_field: "material",
          candidates: [],
          evidence_refs: [],
          page: 1,
          occurrence_count: 2,
          reason_codes: ["document_single_value_differs"],
          state: "resolved",
          affects_quote: true,
          blocks_quote: false,
          current_decision: decision,
          decision_history: [decision],
        }],
        blocker_codes: [],
        warnings: [],
        parser_version: "fixture-v3",
        pages_processed: 1,
        requires_owner_review: true,
        schema_version: 3,
      }],
    },
    selected_conversation_id: "conversation-001",
  };
  const mappedDecision = mapTrialSnapshot(snapshot)
    .inquiry.drawingAnalyses[0].reviewItems[0].currentDecision;

  assert.deepEqual(mappedDecision, {
    id: "decision-001",
    commandId: "drawing-decision-command-001",
    action: "choose",
    candidateId: "candidate-001",
    resolvedValue: "7075-T6",
    subjectRef: null,
    note: "已对照图纸确认",
    decidedBy: "owner-001",
    decidedAt: "2026-07-19T10:00:00+08:00",
    supersedesDecisionId: null,
  });

  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "https://factory.example/",
    fetch: async (input, init) => {
      calls.push({ input: String(input), init });
      return new Response(JSON.stringify(snapshot), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  });

  const commands = [
    {
      input: { action: "choose", candidateId: "candidate-001" },
      body: { action: "choose", candidate_id: "candidate-001", manual_value: null, subject_ref: null },
    },
    {
      input: { action: "ignore" },
      body: { action: "ignore", candidate_id: null, manual_value: null, subject_ref: null },
    },
    {
      input: { action: "manual_value", manualValue: "7075-T6" },
      body: { action: "manual_value", candidate_id: null, manual_value: "7075-T6", subject_ref: null },
    },
    {
      input: { action: "assign_scope", candidateId: "candidate-001", subjectRef: "thread-hole-a" },
      body: { action: "assign_scope", candidate_id: "candidate-001", manual_value: null, subject_ref: "thread-hole-a" },
    },
    {
      input: { action: "unable_to_determine" },
      body: { action: "unable_to_determine", candidate_id: null, manual_value: null, subject_ref: null },
    },
  ];
  for (const [index, command] of commands.entries()) {
    await gateway.decideDrawingReview("owner-token", {
      commandId: `drawing-decision-command-00${index + 2}`,
      messageId: "message-001",
      reviewItemId: "review-001",
      note: "老板复核",
      ...command.input,
    });
  }

  assert.equal(calls.length, commands.length);
  for (const [index, call] of calls.entries()) {
    assert.equal(
      call.input,
      "https://factory.example/api/v1/trial/drawing-reviews/review-001/decisions",
    );
    assert.equal(call.init.method, "POST");
    assert.equal(call.init.headers.Authorization, "Bearer owner-token");
    assert.equal(call.init.headers["Idempotency-Key"], `drawing-decision-command-00${index + 2}`);
    assert.deepEqual(JSON.parse(call.init.body), {
      message_id: "message-001",
      note: "老板复核",
      ...commands[index].body,
    });
  }
});
