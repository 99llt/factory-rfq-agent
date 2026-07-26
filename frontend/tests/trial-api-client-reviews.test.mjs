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

test("trial adapter accepts manufacturing clarification requirement fields", async () => {
  const { mapTrialSnapshot } = await loadApiClient();
  const fields = ["drawing_unit", "weight_unit", "thread_spec"];
  const payload = {
    ...emptyBackendSnapshot,
    inquiry: {
      id: "inquiry-manufacturing-fields",
      conversation_id: "conversation-manufacturing-fields",
      source_channel: "internal_trial",
      customer_label: "测试客户",
      version: 1,
      clarification_attempts: 0,
      missing_fields: fields,
      messages: [],
      candidates: fields.map((field, index) => ({
        id: `candidate-${index}`,
        field,
        value: field === "drawing_unit" ? "mm" : field === "weight_unit" ? "g" : "M6",
        status: "candidate",
        confidence: 0.9,
        version: 1,
        conflicting_values: [],
        evidence: [],
      })),
    },
    selected_conversation_id: "conversation-manufacturing-fields",
  };

  const mapped = mapTrialSnapshot(payload);

  assert.deepEqual(mapped.inquiry.missingFields, fields);
  assert.deepEqual(
    mapped.inquiry.candidates.map((candidate) => candidate.field),
    fields,
  );
});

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
      manufacturing_analysis: {
        id: "manufacturing-001",
        case_fingerprint: "f".repeat(64),
        module_version: "manufacturing-analysis-rules-v1",
        knowledge_version: "knowledge-v1",
        created_at: "2026-07-19T10:02:00+08:00",
        core_conclusions: ["6061铝合金车削件。"],
        process_route: [{ key: "cnc_turning", label: "CNC车削", basis: "回转轮廓", evidence_refs: [reference] }],
        cost_drivers: [{ key: "machine_time", label: "车削机时", reason: "回转轮廓", impact: "high", evidence_refs: [reference] }],
        risks: [{ key: "thread", title: "螺纹风险", why_important: "影响配合", impact: "质量", handling: "量规检测", severity: "high", evidence_refs: [reference] }],
        missing_inputs: ["STEP模型"],
        customer_questions: ["请提供STEP模型。"],
        internal_reviews: ["确认特殊螺纹"],
        auto_handled: ["材料：6061-T6"],
        quote_status: "preliminary_ready",
        recommended_reply: "图纸分析已完成，请提供STEP模型。",
        evidence_refs: [reference],
        owner_action_count: 1,
        manual_work_items: [{
          key: "quote-blocker:drawing-review",
          work_type: "quote_blocker",
          title: "报价关键图纸项尚未解决",
          detail: "仍有一项真冲突。",
          priority: 100,
          owner_action_required: true,
          state: "open",
          evidence_refs: [reference],
        }],
      },
      owner_quote_workspace: {
        analysis_id: "manufacturing-001",
        conversation_id: "conversation-001",
        inquiry_id: "inquiry-001",
        case_fingerprint: "f".repeat(64),
        freshness: "fresh",
        freshness_reason: null,
        quote_status: "preliminary_ready",
        quantity: 100,
        requested_delivery: "15天",
        currency: "CNY",
        suggested_unit_price: null,
        suggested_total_price: null,
        target_margin_rate: null,
        expected_margin_rate: null,
        cost_data_completeness: "none",
        process_summary: "CNC车削 → 检验",
        delivery_impact: "15天交期需要确认产能。",
        core_conclusions: ["6061铝合金车削件。"],
        missing_inputs: ["STEP模型"],
        cost_drivers: [{
          issue_key: "quote-issue:cost",
          source_key: "machine_time",
          label: "车削机时",
          reason: "回转轮廓",
          impact: "high",
          evidence_refs: [reference],
        }],
        risks: [{
          issue_key: "quote-issue:risk",
          source_key: "thread",
          title: "螺纹风险",
          why_important: "影响配合",
          impact: "质量",
          handling: "量规检测",
          severity: "high",
          evidence_refs: [reference],
        }],
        quote_blockers: [{
          issue_key: "quote-issue:blocker",
          source_key: "drawing-review",
          title: "图纸待复核",
          detail: "仍有一项真冲突。",
          priority: 100,
          evidence_refs: [reference],
        }],
        customer_questions: [],
        internal_reviews: [],
        next_actions: [],
        recommended_reply: "请提供STEP模型。",
        technical_trace: { available: true, counts: { evidence: 1 } },
        can_send_recommended_reply: true,
        can_generate_quote: false,
        can_approve_quote: false,
      },
      active_drawing_analysis_revision: {
        id: "analysis-revision-002",
        message_id: "message-001",
        version: 2,
        recorded_at: "2026-07-19T10:01:00+08:00",
        source_task_id: "drawing-task-002",
        source_report_id: "drawing-report-002",
        supersedes_revision_id: "analysis-revision-001",
        provenance: {
          analyzer: "analyzer-v2",
          model: "vision-v2",
          prompt: "prompt-v2",
          verifier: "verifier-v2",
          policy: "policy-v2",
        },
        attachment_count: 1,
        fact_count: 0,
        review_item_count: 1,
        inherited_count: 1,
        invalidated_count: 0,
        open_review_count: 0,
        reanalysis_pending: true,
        is_active: true,
      },
      drawing_analysis_revision_history: [],
      drawing_analyses: [{
        message_id: "message-001",
        analysis_revision_id: "analysis-revision-002",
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
          relation: "scope_uncertain",
          resolution_mode: "accept_candidates",
          candidates: [{
            id: "candidate-001",
            value: "M42×4-6g",
            confidence: 0.74,
            subject_ref: "thread-feature:page-1:8",
            subject_label: "右上螺纹孔",
            subject_status: "hint",
            evidence: [{
              reference,
              attachment_id: "attachment-001",
              attachment_sha256: sha,
              page: 1,
              line: 8,
              kind: "vision_region",
              excerpt: "M42×4-6g",
              normalized_bbox: [0.7, 0.4, 0.1, 0.03],
            }],
          }, {
            id: "candidate-legacy",
            value: "M43×0.5-6H",
            confidence: 0.68,
            evidence: [],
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
  assert.equal(review.relation, "scope_uncertain");
  assert.equal(review.resolutionMode, "accept_candidates");
  assert.equal(review.candidates[0].value, "M42×4-6g");
  assert.equal(review.candidates[0].subjectRef, "thread-feature:page-1:8");
  assert.equal(review.candidates[0].subjectLabel, "右上螺纹孔");
  assert.equal(review.candidates[0].subjectStatus, "hint");
  assert.equal(review.candidates[1].subjectRef, null);
  assert.equal(review.candidates[1].subjectLabel, null);
  assert.equal(review.candidates[1].subjectStatus, "unknown");
  assert.equal(review.candidates[0].evidence[0].reference, reference);
  assert.equal(review.candidates[0].evidence[0].attachmentId, "attachment-001");
  assert.equal(review.candidates[0].evidence[0].attachmentSha256, sha);
  assert.deepEqual(review.reasonCodes, ["same_field_scope_not_proven"]);
  assert.equal(review.state, "open");
  assert.equal(review.affectsQuote, true);
  assert.equal(review.blocksQuote, true);
  assert.equal(review.currentDecision, null);
  assert.deepEqual(review.decisionHistory, []);
  assert.equal(mapped.inquiry.activeDrawingAnalysisRevision.version, 2);
  assert.equal(mapped.inquiry.activeDrawingAnalysisRevision.inheritedCount, 1);
  assert.equal(mapped.inquiry.activeDrawingAnalysisRevision.reanalysisPending, true);
  assert.equal(
    mapped.inquiry.drawingAnalyses[0].analysisRevisionId,
    "analysis-revision-002",
  );
  assert.equal(mapped.inquiry.drawingAnalyses[0].quoteEstimate, null);
  assert.equal(mapped.inquiry.manufacturingAnalysis.quoteStatus, "preliminary_ready");
  assert.equal(mapped.inquiry.manufacturingAnalysis.processRoute[0].label, "CNC车削");
  assert.equal(mapped.inquiry.manufacturingAnalysis.risks[0].handling, "量规检测");
  assert.equal(mapped.inquiry.manufacturingAnalysis.ownerActionCount, 1);
  assert.equal(mapped.inquiry.manufacturingAnalysis.manualWorkItems[0].workType, "quote_blocker");
  assert.equal(mapped.inquiry.ownerQuoteWorkspace.analysisId, "manufacturing-001");
  assert.equal(mapped.inquiry.ownerQuoteWorkspace.quantity, 100);
  assert.equal(mapped.inquiry.ownerQuoteWorkspace.costDrivers[0].label, "车削机时");
  assert.equal(mapped.inquiry.ownerQuoteWorkspace.quoteBlockers[0].priority, 100);
  assert.equal(mapped.inquiry.ownerQuoteWorkspace.canSendRecommendedReply, true);
  assert.deepEqual(
    review.candidates[0].evidence[0].normalizedBoundingBox,
    [0.7, 0.4, 0.1, 0.03],
  );
});

test("trial adapter sends an edited persisted manufacturing reply idempotently", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "https://factory.example/",
    fetch: async (input, init) => {
      calls.push({ input: String(input), init });
      return new Response(JSON.stringify(emptyBackendSnapshot), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  });

  await gateway.sendOwnerReply("owner-token", {
    commandId: "owner-reply-command-001",
    conversationId: "conversation/001",
    manufacturingAnalysisId: "manufacturing-001",
    expectedCaseFingerprint: "f".repeat(64),
    body: "请补充STEP模型。",
    ownerConfirmed: true,
  });

  assert.equal(calls[0].input, "https://factory.example/api/v1/trial/conversations/conversation%2F001/owner-replies");
  assert.equal(calls[0].init.headers["Idempotency-Key"], "owner-reply-command-001");
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    manufacturing_analysis_id: "manufacturing-001",
    expected_case_fingerprint: "f".repeat(64),
    body: "请补充STEP模型。",
    owner_confirmed: true,
  });
});

test("trial adapter resolves typed internal engineering work idempotently", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "https://factory.example/",
    fetch: async (input, init) => {
      calls.push({ input: String(input), init });
      return new Response(JSON.stringify(emptyBackendSnapshot), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  });

  await gateway.resolveManufacturingWork("owner-token", {
    commandId: "resolve-work-command-001",
    manufacturingAnalysisId: "manufacturing/001",
    expectedCaseFingerprint: "f".repeat(64),
    workItemKeys: ["internal-engineering:fixture", "internal-engineering:gauge"],
    note: "已确认工艺与检测能力",
  });

  assert.equal(
    calls[0].input,
    "https://factory.example/api/v1/trial/manufacturing-analyses/manufacturing%2F001/work-items/resolve",
  );
  assert.equal(calls[0].init.headers["Idempotency-Key"], "resolve-work-command-001");
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    expected_case_fingerprint: "f".repeat(64),
    work_item_keys: ["internal-engineering:fixture", "internal-engineering:gauge"],
    note: "已确认工艺与检测能力",
  });
});

test("trial adapter maps the drawing quote estimate without changing money units", async () => {
  const { mapTrialSnapshot } = await loadApiClient();
  const sha = "d".repeat(64);
  const payload = {
    ...emptyBackendSnapshot,
    inquiry: {
      id: "inquiry-quote-001",
      conversation_id: "conversation-quote-001",
      source_channel: "internal_trial",
      customer_label: "测试客户",
      version: 1,
      clarification_attempts: 0,
      missing_fields: [],
      messages: [],
      candidates: [],
      drawing_analyses: [{
        message_id: "message-quote-001",
        analysis_revision_id: "analysis-revision-quote-001",
        attachment_id: "attachment-quote-001",
        attachment_sha256: sha,
        disposition: "analyzed",
        facts: [],
        review_items: [],
        blocker_codes: [],
        warnings: [],
        parser_version: "fixture-v3",
        pages_processed: 1,
        requires_owner_review: false,
        schema_version: 3,
        quote_estimate: {
          currency: "CNY",
          quantity: 100,
          lines: [{
            key: "material",
            label: "材料费（约 0.38 kg × ¥42/kg）",
            amount_per_piece_cny: 15.96,
            amount_total_cny: null,
            source: "knowledge",
            note: null,
          }],
          suggested_min_cny: 32.5,
          suggested_max_cny: 38,
          margin_note: "已含毛利 20-30% · 未含税",
          missing_inputs: ["氧化外发价"],
          status: "draft",
        },
      }],
      active_drawing_analysis_revision: null,
      drawing_analysis_revision_history: [],
    },
    selected_conversation_id: "conversation-quote-001",
  };

  const mapped = mapTrialSnapshot(payload);

  assert.deepEqual(mapped.inquiry.drawingAnalyses[0].quoteEstimate, {
    currency: "CNY",
    quantity: 100,
    lines: [{
      key: "material",
      label: "材料费（约 0.38 kg × ¥42/kg）",
      amountPerPieceCny: 15.96,
      amountTotalCny: null,
      source: "knowledge",
      note: null,
    }],
    suggestedMinCny: 32.5,
    suggestedMaxCny: 38,
    marginNote: "已含毛利 20-30% · 未含税",
    missingInputs: ["氧化外发价"],
    status: "draft",
  });
});

test("trial adapter requests drawing reanalysis with revision CAS and an idempotency key", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "https://factory.example/",
    fetch: async (input, init) => {
      calls.push({ input: String(input), init });
      return new Response(JSON.stringify(emptyBackendSnapshot), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    },
  });

  await gateway.requestDrawingReanalysis("owner-token", {
    commandId: "drawing-reanalysis-command-001",
    messageId: "message/001",
    expectedAnalysisRevisionId: "analysis-revision-002",
  });

  assert.equal(calls.length, 1);
  assert.equal(
    calls[0].input,
    "https://factory.example/api/v1/trial/drawing-messages/message%2F001/reanalysis",
  );
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers.Authorization, "Bearer owner-token");
  assert.equal(
    calls[0].init.headers["Idempotency-Key"],
    "drawing-reanalysis-command-001",
  );
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    expected_analysis_revision_id: "analysis-revision-002",
  });
});

test("trial adapter fetches an authenticated immutable drawing evidence image", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const gateway = createTrialConsoleGateway({
    baseUrl: "https://factory.example/",
    fetch: async (input, init) => {
      calls.push({ input: String(input), init });
      return new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { "Content-Type": "image/png" },
      });
    },
  });

  const image = await gateway.fetchDrawingEvidenceImage("owner-token", {
    messageId: "message/001",
    analysisRevisionId: "revision:002",
    evidenceReference: "drawing:abc:page:1:bbox:0.1,0.2,0.3,0.4",
    mode: "crop",
  });

  assert.equal(image.size, 4);
  assert.equal(calls.length, 1);
  const url = new URL(calls[0].input);
  assert.equal(
    `${url.origin}${url.pathname}`,
    "https://factory.example/api/v1/trial/drawing-messages/message%2F001/revisions/revision%3A002/evidence-image",
  );
  assert.equal(
    url.searchParams.get("evidence_ref"),
    "drawing:abc:page:1:bbox:0.1,0.2,0.3,0.4",
  );
  assert.equal(url.searchParams.get("mode"), "crop");
  assert.equal(calls[0].init.headers.Authorization, "Bearer owner-token");
  assert.equal(calls[0].init.headers.Accept, "image/png");
});

test("trial adapter loads one immutable drawing revision on demand", async () => {
  const { createTrialConsoleGateway } = await loadApiClient();
  const calls = [];
  const revision = {
    id: "analysis-revision-001",
    message_id: "message-001",
    version: 1,
    recorded_at: "2026-07-19T09:00:00+08:00",
    source_task_id: "drawing-task-001",
    source_report_id: "drawing-report-001",
    supersedes_revision_id: null,
    provenance: {
      analyzer: "package-analysis-v1",
      model: "vision-v1",
      prompt: "prompt-v1",
      verifier: "verifier-v1",
      policy: "policy-v1",
    },
    attachment_count: 1,
    fact_count: 0,
    review_item_count: 0,
    inherited_count: 0,
    invalidated_count: 0,
    open_review_count: 0,
    reanalysis_pending: false,
    is_active: false,
  };
  const gateway = createTrialConsoleGateway({
    baseUrl: "https://factory.example/",
    fetch: async (input, init) => {
      calls.push({ input: String(input), init });
      return new Response(JSON.stringify({
        revision,
        analyses: [{
          message_id: "message-001",
          analysis_revision_id: revision.id,
          attachment_id: "attachment-001",
          attachment_sha256: "a".repeat(64),
          disposition: "analyzed",
          facts: [],
          review_items: [],
          blocker_codes: [],
          warnings: [],
          parser_version: "fixture-v1",
          pages_processed: 1,
          requires_owner_review: false,
          schema_version: 3,
        }],
        decisions: [],
        carry_forwards: [],
      }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  });

  const detail = await gateway.loadDrawingAnalysisRevision("owner-token", {
    messageId: "message/001",
    analysisRevisionId: revision.id,
  });

  assert.equal(detail.revision.id, revision.id);
  assert.equal(detail.revision.version, 1);
  assert.equal(detail.analyses[0].analysisRevisionId, revision.id);
  assert.equal(
    calls[0].input,
    "https://factory.example/api/v1/trial/drawing-messages/message%2F001/revisions/analysis-revision-001",
  );
  assert.equal(calls[0].init.headers.Authorization, "Bearer owner-token");
});

test("trial adapter maps append-only drawing review decisions and sends decision commands idempotently", async () => {
  const { createTrialConsoleGateway, mapTrialSnapshot } = await loadApiClient();
  const decision = {
    id: "decision-001",
    command_id: "drawing-decision-command-001",
    action: "accept_candidates",
    candidate_id: null,
    resolved_value: null,
    accepted_candidates: [{
      candidate_id: "candidate-001",
      subject_ref: "thread-feature:page-1:8",
      subject_label: "右上螺纹孔",
    }, {
      candidate_id: "candidate-002",
      subject_ref: null,
      subject_label: null,
    }],
    subject_ref: null,
    note: "已对照图纸确认",
    decided_by: "owner-001",
    decided_at: "2026-07-19T10:00:00+08:00",
    supersedes_decision_id: null,
    analysis_revision_id: "analysis-revision-002",
    inherited_from_decision_id: "decision-before-reanalysis",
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
      active_drawing_analysis_revision: null,
      drawing_analysis_revision_history: [],
      drawing_analyses: [{
        message_id: "message-001",
        analysis_revision_id: "analysis-revision-002",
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
    action: "accept_candidates",
    candidateId: null,
    resolvedValue: null,
    acceptedCandidates: [{
      candidateId: "candidate-001",
      subjectRef: "thread-feature:page-1:8",
      subjectLabel: "右上螺纹孔",
    }, {
      candidateId: "candidate-002",
      subjectRef: null,
      subjectLabel: null,
    }],
    subjectRef: null,
    note: "已对照图纸确认",
    decidedBy: "owner-001",
    decidedAt: "2026-07-19T10:00:00+08:00",
    supersedesDecisionId: null,
    analysisRevisionId: "analysis-revision-002",
    inheritedFromDecisionId: "decision-before-reanalysis",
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
    {
      input: {
        action: "accept_candidates",
        acceptedCandidates: [{
          candidateId: "candidate-001",
          subjectRef: "thread-feature:page-1:8",
          subjectLabel: "右上螺纹孔",
        }, {
          candidateId: "candidate-002",
        }],
      },
      body: {
        action: "accept_candidates",
        candidate_id: null,
        manual_value: null,
        subject_ref: null,
        accepted_candidates: [{
          candidate_id: "candidate-001",
          subject_ref: "thread-feature:page-1:8",
          subject_label: "右上螺纹孔",
        }, {
          candidate_id: "candidate-002",
          subject_ref: null,
          subject_label: null,
        }],
      },
    },
  ];
  for (const [index, command] of commands.entries()) {
    await gateway.decideDrawingReview("owner-token", {
      commandId: `drawing-decision-command-00${index + 2}`,
      messageId: "message-001",
      reviewItemId: "review-001",
      expectedAnalysisRevisionId: "analysis-revision-002",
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
      expected_analysis_revision_id: "analysis-revision-002",
      note: "老板复核",
      ...commands[index].body,
    });
  }
});
