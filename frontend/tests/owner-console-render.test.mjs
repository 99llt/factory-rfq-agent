import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function loadOwnerModule() {
  const componentUrl = new URL("../app/owner/trial-console.tsx", import.meta.url);
  const readableUrl = new URL("../app/drawing-readable.ts", import.meta.url);
  const readableSource = await readFile(readableUrl, "utf8");
  const readableCompiled = ts.transpileModule(readableSource, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fileURLToPath(readableUrl),
  });
  const readableModule = { exports: {} };
  const readableRequire = createRequire(readableUrl);
  new Function("require", "module", "exports", readableCompiled.outputText)(
    readableRequire,
    readableModule,
    readableModule.exports,
  );
  const quoteUrl = new URL("../app/owner/quote-assistant-workbench.tsx", import.meta.url);
  const quoteSource = await readFile(quoteUrl, "utf8");
  const quoteCompiled = ts.transpileModule(quoteSource, {
    compilerOptions: {
      esModuleInterop: true,
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fileURLToPath(quoteUrl),
  });
  const quoteModule = { exports: {} };
  const quoteRequire = createRequire(quoteUrl);
  new Function("require", "module", "exports", quoteCompiled.outputText)(
    (specifier) => specifier === "../drawing-readable" ? readableModule.exports : quoteRequire(specifier),
    quoteModule,
    quoteModule.exports,
  );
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
  const loaded = { exports: {} };
  const localRequire = createRequire(componentUrl);
  const testRequire = (specifier) => {
    if (specifier === "../drawing-readable") return readableModule.exports;
    if (specifier === "./quote-assistant-workbench") return quoteModule.exports;
    if (specifier === "./owner-usage") {
      return {
        OwnerUsagePanel: () => React.createElement("section", null, "Token 用量面板"),
      };
    }
    return localRequire(specifier);
  };
  const execute = new Function(
    "require",
    "module",
    "exports",
    "__filename",
    "__dirname",
    compiled.outputText,
  );
  execute(
    testRequire,
    loaded,
    loaded.exports,
    fileURLToPath(componentUrl),
    dirname(fileURLToPath(componentUrl)),
  );
  return loaded.exports;
}

async function loadQuoteModule() {
  const readableUrl = new URL("../app/drawing-readable.ts", import.meta.url);
  const readableSource = await readFile(readableUrl, "utf8");
  const readableCompiled = ts.transpileModule(readableSource, {
    compilerOptions: {
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fileURLToPath(readableUrl),
  });
  const readableModule = { exports: {} };
  const readableRequire = createRequire(readableUrl);
  new Function("require", "module", "exports", readableCompiled.outputText)(
    readableRequire,
    readableModule,
    readableModule.exports,
  );

  const quoteUrl = new URL("../app/owner/quote-assistant-workbench.tsx", import.meta.url);
  const quoteSource = await readFile(quoteUrl, "utf8");
  const quoteCompiled = ts.transpileModule(quoteSource, {
    compilerOptions: {
      esModuleInterop: true,
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
    fileName: fileURLToPath(quoteUrl),
  });
  const quoteModule = { exports: {} };
  const quoteRequire = createRequire(quoteUrl);
  new Function("require", "module", "exports", quoteCompiled.outputText)(
    (specifier) => specifier === "../drawing-readable" ? readableModule.exports : quoteRequire(specifier),
    quoteModule,
    quoteModule.exports,
  );
  return quoteModule.exports;
}

async function loadOwnerConsole() {
  return (await loadOwnerModule()).TrialConsole;
}

const trialGateway = new Proxy({}, {
  get() {
    return async () => { throw new Error("SSR must not call the trial gateway"); };
  },
});
const usageGateway = new Proxy({}, {
  get() {
    return async () => { throw new Error("SSR must not call the usage gateway"); };
  },
});

const emptySnapshot = {
  inquiry: null,
  inquiries: [],
  selectedConversationId: null,
  ownerTasks: [],
  runs: [],
  metrics: {
    extractionAccuracy: null,
    duplicateQuestionRate: null,
    missedHandoffRate: null,
    p95LatencyMs: null,
    estimatedCostCny: 0,
  },
  workerState: "online",
};

function snapshotWithDrawingReviews(reviewItems, ownerTasks = []) {
  return {
    ...emptySnapshot,
    selectedConversationId: "conversation-review-resolution",
    ownerTasks,
    inquiry: {
      id: "inquiry-review-resolution",
      conversationId: "conversation-review-resolution",
      sourceChannel: "internal_trial",
      customerLabel: "测试客户",
      version: 3,
      clarificationAttempts: 0,
      missingFields: [],
      messages: [],
      candidates: [],
      drawingAnalyses: [{
        messageId: "message-review-resolution",
        attachmentId: "attachment-review-resolution",
        attachmentSha256: "9".repeat(64),
        disposition: "review_required",
        facts: [],
        reviewItems,
        blockerCodes: [],
        warnings: [],
        parserVersion: "fixture-v3",
        pagesProcessed: 1,
        requiresOwnerReview: true,
        schemaVersion: 2,
      }],
    },
  };
}

test("/owner 未登录时呈现固定老板登录而不是客户输入框", async () => {
  const TrialConsole = await loadOwnerConsole();
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
  }));

  assert.match(html, /询单 Agent 老板后台/);
  assert.match(html, /老板访问密码/);
  assert.match(html, /进入老板后台/);
  assert.match(html, /RAG 知识资料管理/);
  assert.doesNotMatch(html, /模仿客户发送文字询盘|上传并分析图纸/);
});

test("老板登录后默认只呈现报价助手工作台，不再套旧后台导航", async () => {
  const TrialConsole = await loadOwnerConsole();
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialSession: { accessToken: "owner-secret-must-not-render", ownerName: "老板" },
    initialSnapshot: emptySnapshot,
  }));

  assert.match(html, /报价助手 · 老板工作台/);
  assert.match(html, /等待客户询单/);
  assert.doesNotMatch(html, /询单老板后台|询单确认|老板待办|运行记录 \/ 评价重放|Token 用量|RAG 知识资料|客户询单入口|候选要求/);
  assert.doesNotMatch(html, /owner-secret-must-not-render|模仿客户发送文字询盘/);
});

test("兼容 /usage 使用老板后台而不是第二套登录平台", async () => {
  const source = await readFile(new URL("../app/usage/page.tsx", import.meta.url), "utf8");
  assert.match(source, /OwnerApp/);
  assert.match(source, /initialView="usage"/);
  assert.doesNotMatch(source, /UsageApp/);
});

test("老板后台以可读卡片展示图纸待复核候选和证据", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = {
    ...emptySnapshot,
    selectedConversationId: "conversation-001",
    inquiry: {
      id: "inquiry-001",
      conversationId: "conversation-001",
      sourceChannel: "internal_trial",
      customerLabel: "测试客户",
      version: 1,
      clarificationAttempts: 0,
      missingFields: [],
      messages: [],
      candidates: [],
      drawingAnalyses: [{
        messageId: "message-001",
        analysisRevisionId: "analysis-revision-001",
        attachmentId: "attachment-001",
        attachmentSha256: "c".repeat(64),
        disposition: "review_required",
        facts: [],
        reviewItems: [{
          id: "drawing-review-item:thread-scope",
          reviewType: "uncertain",
          code: "drawing_fact_requires_review",
          severity: "warning",
          affectedField: "thread",
          candidates: [{
            id: "drawing-review-candidate:thread-m42",
            value: "M42×4-6g",
            confidence: 0.74,
            evidence: [{
              reference: `drawing:${"c".repeat(64)}:page:1:line:8`,
              attachmentId: "attachment-001",
              attachmentSha256: "c".repeat(64),
              page: 1,
              line: 8,
              kind: "vision_region",
              excerpt: "M42×4-6g",
              normalizedBoundingBox: [0.7, 0.4, 0.1, 0.03],
            }],
          }],
          evidenceRefs: [`drawing:${"c".repeat(64)}:page:1:line:8`],
          page: 1,
          occurrenceCount: null,
          reasonCodes: ["same_field_scope_not_proven"],
          state: "open",
          affectsQuote: true,
          blocksQuote: true,
          currentDecision: null,
          decisionHistory: [],
        }],
        blockerCodes: [],
        warnings: [],
        parserVersion: "fixture-v2",
        pagesProcessed: 1,
        requiresOwnerReview: true,
        schemaVersion: 2,
      }],
    },
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /报价助手 · 集中复核/);
  assert.match(html, /影响报价/);
  assert.match(html, /螺纹/);
  assert.match(html, /M42，螺距 4；公差 6g/);
  assert.match(html, />证据</);
  assert.doesNotMatch(html, /正在加载原图证据/);
  assert.doesNotMatch(html, /查看整页上下文/);
  assert.match(html, /置信度 74%/);
  assert.match(html, /尚无法确定这些值是否属于同一特征/);
  assert.match(html, /待核对候选：M42/);
  assert.match(html, />确认此值</);
  assert.doesNotMatch(html, /AI 建议：采用：M42/);
  assert.match(html, />修改</);
  assert.doesNotMatch(html, /unresolved_annotation|dimension text cluster/);
});

test("低置信图纸候选不伪装成 AI 采用建议", async () => {
  const TrialConsole = await loadOwnerConsole();
  const sha = "8".repeat(64);
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-low-confidence-roughness",
    reviewType: "uncertain",
    code: "drawing_fact_low_confidence",
    severity: "warning",
    affectedField: "surface_roughness",
    candidates: [{
      id: "candidate-roughness-08",
      value: "0.8",
      confidence: 0.75,
      evidence: [{
        reference: `drawing:${sha}:page:1:line:16`,
        attachmentId: "attachment-review-resolution",
        attachmentSha256: sha,
        page: 1,
        line: 16,
        kind: "vision_region",
        excerpt: "0.8",
        normalizedBoundingBox: [0.48, 0.48, 0.08, 0.05],
      }],
    }],
    evidenceRefs: [`drawing:${sha}:page:1:line:16`],
    page: 1,
    occurrenceCount: 1,
    reasonCodes: ["critical_visual_recheck_inconclusive"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /待核对候选：0\.8/);
  assert.match(html, /置信度 75%/);
  assert.match(html, />确认此值</);
  assert.doesNotMatch(html, /AI 建议：采用：0\.8|>采纳</);
});

test("scope uncertain 多候选按非互斥事实展示并提供一次性全部保留动作", async () => {
  const TrialConsole = await loadOwnerConsole();
  const sha = "7".repeat(64);
  const values = ["M42×4(P1)-6g", "2×M2.5-6H", "M43×0.5-6H"];
  const candidates = values.map((value, index) => ({
    id: `candidate-thread-${index + 1}`,
    value,
    confidence: 0.86 - index * 0.05,
    subjectRef: index === 0 ? "thread-feature:page-1:right" : null,
    subjectLabel: index === 0 ? "右侧螺纹孔" : null,
    subjectStatus: index === 0 ? "hint" : "unknown",
    evidence: [{
      reference: `drawing:${sha}:page:1:line:${index + 8}`,
      attachmentId: "attachment-thread-scope",
      attachmentSha256: sha,
      page: 1,
      line: index + 8,
      kind: "vision_region",
      excerpt: value,
      normalizedBoundingBox: [0.1 + index * 0.2, 0.3, 0.15, 0.05],
    }],
  }));
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-thread-scope",
    reviewType: "uncertain",
    code: "drawing_fact_scope_uncertain",
    severity: "blocker",
    affectedField: "thread",
    relation: "scope_uncertain",
    resolutionMode: "accept_candidates",
    candidates,
    evidenceRefs: candidates.flatMap((candidate) => candidate.evidence.map((evidence) => evidence.reference)),
    page: 1,
    occurrenceCount: 3,
    reasonCodes: ["same_field_scope_not_proven"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /全部保留/);
  for (const token of ["M42", "M2.5", "M43"]) assert.match(html, new RegExp(token.replace(".", "\\.")));
  assert.match(html, />证据</);
  assert.doesNotMatch(html, /三选一/);
  const source = await readFile(new URL("../app/owner/trial-console.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(source, /submit\("manual_value"[\s\S]{0,240}candidates\.map[\s\S]{0,160}\.join\(/);
});

test("螺纹证据页只显示三个归一化规格且不重复原始 OCR", async () => {
  const {
    compactDrawingReviewCandidates,
    drawingReviewDisplayCount,
    drawingReviewEvidenceText,
  } = await loadQuoteModule();
  const candidate = (id, value, excerpt) => ({
    id,
    value,
    confidence: 0.8,
    subjectRef: null,
    subjectLabel: null,
    subjectStatus: "unknown",
    evidence: [{
      reference: `drawing:${id}`,
      page: 1,
      line: 1,
      kind: "text",
      excerpt,
      normalizedBoundingBox: null,
    }],
  });
  const compacted = compactDrawingReviewCandidates([
    candidate("m43-a", "M43×0.5-6H/0.4×45°", "M43×0.5-6H/0.4×45°"),
    candidate("m43-b", "M43×0.5-6H/0.4×45°", "M43x0.5-6H/0.4x45°"),
    candidate("m42", "M42×4(P1)-6g", "M42×4(P1)-6g"),
    candidate("m25", "2×M2.5-6H/0.25×45°", "2xM2.5-6H/0.25x45°"),
  ], "thread");

  assert.equal(compacted.length, 3);
  assert.equal(
    drawingReviewDisplayCount({ candidates: compacted, occurrenceCount: 10 }),
    3,
  );
  const text = drawingReviewEvidenceText(compacted, "thread");
  assert.equal((text.match(/M43/g) ?? []).length, 1);
  assert.equal((text.match(/M42/g) ?? []).length, 1);
  assert.equal((text.match(/M2\.5/g) ?? []).length, 1);
  assert.doesNotMatch(text, /P11|第 1 页：|M43x|2xM2\.5/);
});

test("不影响报价的图纸技术备注保留追踪但不要求老板点击", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-traced-technical-note",
    reviewType: "uncertain",
    code: "drawing_fact_requires_review",
    severity: "warning",
    affectedField: "technical_note",
    candidates: [{
      id: "candidate-traced-technical-note",
      value: "Cover all M2,5 threads before coating.",
      confidence: 0.98,
      evidence: [],
    }],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: 1,
    reasonCodes: [],
    state: "open",
    affectsQuote: false,
    blocksQuote: false,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.doesNotMatch(html, /Cover all M2,5 threads before coating/);
  assert.match(html, /常规工艺项 <b>0<\/b> 项/);
});

test("没有报价工作区时默认页不回退展示制造分析噪声", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  snapshot.inquiry.manufacturingAnalysis = {
    id: "manufacturing-001",
    caseFingerprint: "f".repeat(64),
    moduleVersion: "manufacturing-analysis-rules-v1",
    knowledgeVersion: "knowledge-v1",
    createdAt: "2026-07-22T10:00:00+08:00",
    coreConclusions: ["该零件按6061铝合金车削件评估。"],
    processRoute: [{ key: "cnc_turning", label: "CNC车削", basis: "大直径螺纹", evidenceRefs: [] }],
    costDrivers: [{ key: "machine_time", label: "车铣机时", reason: "主要加工工时", impact: "high", evidenceRefs: [] }],
    risks: [{ key: "thread", title: "阳极后螺纹配合可能变紧", whyImportant: "膜厚改变牙型", impact: "报价与质量", handling: "确认预留量和量规", severity: "high", evidenceRefs: [] }],
    missingInputs: ["STEP模型"],
    customerQuestions: ["请提供与图纸一致的STEP模型。"],
    internalReviews: ["确认特殊螺纹定义"],
    autoHandled: ["材料：6061-T6"],
    quoteStatus: "preliminary_ready",
    recommendedReply: "图纸分析已完成，请提供与图纸一致的STEP模型。",
    evidenceRefs: [],
    ownerActionCount: 1,
    manualWorkItems: [{
      key: "quote-blocker:drawing-review",
      workType: "quote_blocker",
      title: "报价关键图纸项尚未解决",
      detail: "仍有 1 项影响报价的图纸事实需要确认。",
      priority: 100,
      ownerActionRequired: true,
      state: "open",
      evidenceRefs: [],
    }],
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /报价摘要正在生成/);
  assert.doesNotMatch(html, /建议工艺路线|主要成本驱动|阳极后螺纹配合可能变紧|推荐客户回复|报价阻塞/);
  assert.doesNotMatch(html, /CNC 车削为主（AI 推断）/);
  const source = await readFile(new URL("../app/owner/trial-console.tsx", import.meta.url), "utf8");
  assert.doesNotMatch(source, /function DrawingQuoteBrief|function dimensionDigest|function machiningGradeText/);
});

test("询单确认使用 index.html 的报价助手布局和真实待办", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  snapshot.inquiry.ownerQuoteWorkspace = {
    analysisId: "manufacturing-quote-first",
    conversationId: snapshot.inquiry.conversationId,
    inquiryId: snapshot.inquiry.id,
    caseFingerprint: "a".repeat(64),
    freshness: "fresh",
    freshnessReason: null,
    quoteStatus: "preliminary_ready",
    quantity: 100,
    requestedDelivery: "15天",
    currency: "CNY",
    suggestedUnitPrice: null,
    suggestedTotalPrice: null,
    targetMarginRate: null,
    expectedMarginRate: null,
    costDataCompleteness: "none",
    partSummary: {
      partName: "Ocular Lens Casing",
      drawingNumber: "PTV.073.320.501",
      revision: "Version 3",
      sections: [{ key: "material", title: "材料", lines: ["6061 Alloy"], suggested: false, evidenceRefs: [] },
        { key: "overall_size", title: "成品尺寸", lines: ["约 46.8 × 46.5 mm（图纸尺寸候选，待确认）"], suggested: false, evidenceRefs: [] },
        { key: "weight", title: "重量", lines: ["36.429（单位待确认）"], suggested: false, evidenceRefs: [] },
        { key: "blank", title: "预计毛坯", lines: [], suggested: true, evidenceRefs: [] },
        { key: "process", title: "工艺路线", lines: [], suggested: true, evidenceRefs: [] },
        { key: "threads", title: "关键螺纹", lines: ["M42×4(P1)-6g", "M43×0.5-6H", "2×M2.5-6H", "M42×4(P1)-6g"], suggested: false, evidenceRefs: [] },
        { key: "tolerances", title: "关键精度", lines: ["44 h9", "0.05 mm 级尺寸公差"], suggested: false, evidenceRefs: [] },
        { key: "features", title: "复杂特征", lines: [], suggested: true, evidenceRefs: [] },
        { key: "surface_requirements", title: "表面与外观", lines: ["#120 喷砂", "黑色硬质阳极氧化"], suggested: false, evidenceRefs: [] },
        { key: "special_requirements", title: "特殊要求", lines: ["锐边倒钝"], suggested: false, evidenceRefs: [] }],
    },
    processSummary: "下料 → CNC车削 → 表面处理 → 检验",
    deliveryImpact: "15天交期需确认机台与外协产能。",
    coreConclusions: [
      "6061铝合金车削件",
      "特殊螺纹影响工时",
      "阳极后需要复检",
      "外观面需要保护",
      "交期取决于外协产能",
    ],
    missingInputs: ["STEP模型", "硬质阳极膜厚"],
    costDrivers: Array.from({ length: 7 }, (_, index) => ({
      issueKey: `cost-${index + 1}`,
      sourceKey: `cost-${index + 1}`,
      label: `成本项 ${index + 1}`,
      reason: `成本原因 ${index + 1}`,
      impact: index < 2 ? "high" : "medium",
      evidenceRefs: [],
    })),
    risks: Array.from({ length: 4 }, (_, index) => ({
      issueKey: `risk-${index + 1}`,
      sourceKey: `risk-${index + 1}`,
      title: `制造风险 ${index + 1}`,
      whyImportant: `风险原因 ${index + 1}`,
      impact: "报价与质量",
      handling: `处理建议 ${index + 1}`,
      severity: index === 0 ? "high" : "medium",
      evidenceRefs: [],
    })),
    quoteBlockers: Array.from({ length: 5 }, (_, index) => ({
      issueKey: `blocker-${index + 1}`,
      sourceKey: `blocker-${index + 1}`,
      sourceKeys: index === 0 ? ["internal-engineering:thread-gauge"] : [],
      title: `报价阻塞 ${index + 1}`,
      detail: `阻塞详情 ${index + 1}`,
      priority: 100 - index,
      evidenceRefs: [],
    })),
    customerQuestions: [],
    internalReviews: [{
      issueKey: "internal-fixture-review",
      sourceKey: "internal-engineering:fixture",
      sourceKeys: ["internal-engineering:fixture"],
      title: "内部工程复核",
      detail: "确认装夹和检测能力",
      priority: 80,
      evidenceRefs: [],
    }],
    nextActions: Array.from({ length: 5 }, (_, index) => ({
      issueKey: `action-${index + 1}`,
      sourceKey: `action-${index + 1}`,
      title: `下一步行动 ${index + 1}`,
      detail: `行动说明 ${index + 1}`,
      priority: 90 - index,
      evidenceRefs: [],
    })),
    recommendedReply: "图纸已分析，请补充STEP模型。",
    technicalTrace: { available: true, counts: { evidence: 17, risks: 4 } },
    canSendRecommendedReply: true,
    canGenerateQuote: false,
    canApproveQuote: false,
  };
  snapshot.inquiry.drawingAnalyses[0].facts = [{
    kind: "material", value: "6061 Alloy", confidence: 0.98,
    evidenceReference: "drawing:material:1", requiresOwnerConfirmation: false,
    evidence: { page: 1, line: 10, kind: "text", excerpt: "6061 Alloy", normalizedBoundingBox: null },
  }, {
    kind: "part_name", value: "Ocular Lens Casing", confidence: 0.98,
    evidenceReference: "drawing:name:1", requiresOwnerConfirmation: false,
    evidence: { page: 1, line: 11, kind: "text", excerpt: "Ocular Lens Casing", normalizedBoundingBox: null },
  }, {
    kind: "drawing_number", value: "PTV.073.320.501", confidence: 0.98,
    evidenceReference: "drawing:number:1", requiresOwnerConfirmation: false,
    evidence: { page: 1, line: 12, kind: "text", excerpt: "PTV.073.320.501", normalizedBoundingBox: null },
  }];
  snapshot.inquiries = [{
    conversationId: snapshot.inquiry.conversationId,
    inquiryId: snapshot.inquiry.id,
    customerLabel: "订单甲",
    sourceChannel: "internal_trial",
    operatingMode: "internal_trial",
    status: "active",
    openedAt: "2026-07-22T08:00:00Z",
    lastActivityAt: "2026-07-22T08:30:00Z",
    lastMessagePreview: "100件，15天，材料和表面按图",
    openTaskCount: 2,
    unconfirmedCandidateCount: 1,
    hasDrawingReview: true,
    runCount: 2,
  }, {
    conversationId: "conversation-other",
    inquiryId: "inquiry-other",
    customerLabel: "订单乙",
    sourceChannel: "customer_demo",
    operatingMode: "internal_trial",
    status: "active",
    openedAt: "2026-07-22T07:00:00Z",
    lastActivityAt: "2026-07-22T07:30:00Z",
    lastMessagePreview: "另一个询盘",
    openTaskCount: 0,
    unconfirmedCandidateCount: 0,
    hasDrawingReview: false,
    runCount: 1,
  }];

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.doesNotMatch(html, /询单列表/);
  assert.match(html, /aria-label="切换询单"/);
  assert.match(html, /订单甲 · inquiry-/);
  assert.match(html, /订单乙 · inquiry-other/);
  assert.doesNotMatch(html, /100件，15天，材料和表面按图|另一个询盘/);
  assert.match(html, /报价助手 · 老板工作台/);
  assert.match(html, /建议单价/);
  assert.match(html, /总价/);
  assert.match(html, /预计毛利/);
  assert.match(html, /报价状态/);
  assert.match(html, /100 件/);
  assert.match(html, /15天/);
  assert.match(html, /待核价/);
  assert.match(html, /有可靠成本后计算/);
  assert.match(html, /PTV\.073\.320\.501/);
  assert.match(
    html,
    /<button class="qa-btn qa-primary" type="button">填写价格并发送<\/button>/,
  );
  assert.match(html, /老板录入价格后，询单 Agent 自动发给客户/);
  assert.doesNotMatch(html, /生成报价草案/);
  assert.match(html, /Ocular Lens Casing/);
  assert.match(html, /客户聊天 · 1 张图纸/);
  assert.match(html, /制造核价摘要/);
  assert.match(html, /已将图纸尺寸归并为报价依据/);
  assert.match(html, /建议工艺路线/);
  assert.match(html, /下料 → CNC车削 → 表面处理 → 检验/);
  assert.match(html, /核价基准/);
  assert.match(html, /主要成本驱动/);
  assert.match(html, /成本项 1/);
  assert.doesNotMatch(html, /成本项 6/);
  assert.match(html, /制造风险/);
  assert.match(html, /制造风险 1/);
  assert.doesNotMatch(html, /制造风险 4/);
  assert.match(html, /交期影响/);
  assert.match(html, /15天交期需确认机台与外协产能/);
  assert.match(html, /核价判断/);
  assert.match(html, /6061铝合金车削件/);
  assert.match(html, /待办清单/);
  assert.match(html, /集中复核工作台/);
  assert.match(html, /报价阻塞 1/);
  assert.match(html, /<details class="qa-card qa-facts qa-facts-collapsed">/);
  assert.match(html, /图纸识别明细（[^）]+ 项）/);
  assert.match(html, /零件事实卡/);
  assert.match(html, /约 46.8 × 46.5 mm/);
  assert.match(html, /M42，导程 4；螺距 1；公差 6g/);
  assert.match(html, /黑色硬质阳极氧化/);
  assert.doesNotMatch(html, /预计毛坯/);
  assert.doesNotMatch(html, /复杂特征/);
  assert.doesNotMatch(html, /待人工评估/);
  assert.doesNotMatch(html, /询盘关键数据|图纸已核验/);
  assert.match(html, /推荐客户回复/);
  assert.match(html, /确认已复核/);
  assert.match(html, /确认工程已复核/);
  assert.match(html, /图纸已分析，请补充STEP模型/);
  assert.match(html, />复制</);
  assert.match(html, />发送</);
  assert.match(html, /技术追溯/);
  assert.doesNotMatch(html, /询单老板后台|老板待办|运行记录 \/ 评价重放|Token 用量/);
  assert.equal((html.match(/M42，导程 4；螺距 1；公差 6g/g) ?? []).length, 1);
  assert.doesNotMatch(html, /Agent 节点日志/);
});

test("集中复核使用 review.html 的两级复核工作台结构", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-surface-treatment",
    reviewType: "uncertain",
    code: "drawing_fact_requires_review",
    severity: "warning",
    affectedField: "surface_treatment",
    relation: "scope_uncertain",
    resolutionMode: "confirm_candidate",
    candidates: [{
      id: "candidate-hard-anodize",
      value: "黑色硬质阳极氧化",
      confidence: 0.96,
      subjectRef: null,
      subjectLabel: null,
      subjectStatus: "unknown",
      evidence: [],
    }],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: 1,
    reasonCodes: ["same_field_scope_not_proven"],
    state: "open",
    affectsQuote: false,
    blocksQuote: false,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /报价助手 · 集中复核/);
  assert.match(html, /关键工艺要求 · 集中复核/);
  assert.match(html, /影响报价/);
  assert.match(html, /常规工艺项/);
  assert.match(html, /可批量采纳/);
  assert.match(html, /黑色硬质阳极氧化/);
  assert.match(html, />证据</);
  assert.match(html, />采纳</);
  assert.match(html, />修改</);
  assert.match(html, /完成复核/);
  assert.doesNotMatch(html, /老板报价流程|手工录入测试报价|完整候选要求/);
});

test("无候选阻断项给出忽略与人工兜底而不是死按钮", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-no-facts",
    reviewType: "unsupported",
    code: "no_machining_facts_detected",
    severity: "blocker",
    affectedField: "drawing_analysis",
    relation: null,
    resolutionMode: "manual_only",
    candidates: [],
    evidenceRefs: [],
    page: null,
    occurrenceCount: null,
    reasonCodes: ["analysis_blocker_without_candidate"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /未从图纸识别到加工信息/);
  assert.match(html, />忽略误报</);
  assert.match(html, />人工兜底报价</);
  assert.doesNotMatch(html, /需要人工填写正确值/);
  assert.doesNotMatch(html, /图纸要求 · 1 项/);
});

test("流程进度条在报价与待办页可见且为报价助手风格", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "quote",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /询盘理解/);
  assert.match(html, /集中复核/);
  assert.match(html, /手工报价/);
  assert.match(html, /报价审批/);
  assert.match(html, /报价助手 · 报价与待办/);
  assert.match(html, /保存报价草案/);
  assert.doesNotMatch(html, /老板报价流程|手工录入测试报价/);
});

test("新导航在运行记录页可见", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "runs",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /报价工作台/);
  assert.match(html, /集中复核/);
  assert.match(html, /报价与待办/);
});

test("集中复核为无冲突聊天候选提供批量采纳并显示流程条", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  snapshot.inquiry.candidates = [{
    id: "candidate-material",
    field: "material",
    value: "6061铝合金",
    status: "candidate",
    confidence: 0.9,
    version: 1,
    conflictingValues: [],
    evidence: [],
  }];
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /采纳全部候选（1 项）/);
  assert.match(html, /询盘理解/);
  assert.match(html, /手工报价/);
});

test("集中复核把带图纸来源的要求显示为图纸提取结果", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  snapshot.inquiry.candidates = [{
    id: "candidate-drawing-material",
    field: "material",
    value: "6061 Alloy",
    status: "candidate",
    confidence: null,
    version: 1,
    conflictingValues: [],
    sourceKind: "drawing",
    evidence: [{
      messageId: "message-with-drawing",
      quote: "6061 Alloy",
      receivedAt: "2026-07-26T19:11:00+08:00",
      drawingReference: "drawing:sha:page:1:line:6",
    }],
  }];
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /图纸提取结果需要确认/);
  assert.match(html, /依据：图纸证据/);
  assert.doesNotMatch(html, /客户聊天提取结果需要确认/);
});

test("老板默认页不渲染遗留快照中的 OCR 与内部字段串", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  snapshot.inquiry.ownerQuoteWorkspace = {
    analysisId: "manufacturing-safe-copy",
    conversationId: snapshot.inquiry.conversationId,
    inquiryId: snapshot.inquiry.id,
    caseFingerprint: "b".repeat(64),
    freshness: "fresh",
    freshnessReason: null,
    quoteStatus: "manual_required",
    quantity: 100,
    requestedDelivery: "15天",
    currency: "CNY",
    suggestedUnitPrice: null,
    suggestedTotalPrice: null,
    targetMarginRate: null,
    expectedMarginRate: null,
    costDataCompleteness: "none",
    processSummary: "CNC车削",
    deliveryImpact: "交期待确认",
    coreConclusions: ["等待核价"],
    missingInputs: [],
    costDrivers: [],
    risks: [],
    quoteBlockers: [{
      issueKey: "legacy-raw-blocker",
      sourceKey: "quote-blocker:drawing-review:legacy",
      title: "报价关键图纸项待确认",
      detail: "unresolved_annotation: dimension text cluster | nominal 39.5",
      priority: 100,
      evidenceRefs: ["drawing:evidence:1"],
    }],
    customerQuestions: [],
    internalReviews: [],
    nextActions: [{
      issueKey: "legacy-raw-action",
      sourceKey: "quote-blocker:drawing-review:legacy",
      title: "报价关键图纸项待确认",
      detail: "drawing_requires_3d_model 尚无可安全采用的候选值。",
      priority: 100,
      evidenceRefs: [],
    }],
    recommendedReply: "我们正在核价。",
    technicalTrace: { available: true, counts: { evidence: 1 } },
    canSendRecommendedReply: true,
    canGenerateQuote: false,
    canApproveQuote: false,
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.doesNotMatch(html, /unresolved_annotation|dimension text cluster|drawing_requires_3d_model/);
  assert.doesNotMatch(html, /详细识别内容已放入技术追溯|报价关键图纸项待确认/);
});

test("true conflict 多候选仍要求排他选择", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-thread-conflict",
    reviewType: "conflict",
    code: "drawing_fact_conflict",
    severity: "blocker",
    affectedField: "thread",
    relation: "true_conflict",
    resolutionMode: "choose_one",
    candidates: [{
      id: "candidate-thread-m42",
      value: "M42×4-6g",
      confidence: 0.82,
      subjectRef: "thread-feature:same-hole",
      subjectLabel: "同一螺纹孔",
      subjectStatus: "confirmed",
      evidence: [],
    }, {
      id: "candidate-thread-m43",
      value: "M43×0.5-6H",
      confidence: 0.74,
      subjectRef: "thread-feature:same-hole",
      subjectLabel: "同一螺纹孔",
      subjectStatus: "confirmed",
      evidence: [],
    }],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: 2,
    reasonCodes: ["same_subject_values_are_incompatible"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /同一特征出现不能同时成立的值/);
  assert.match(html, /待核对候选：M42/);
  assert.match(html, />确认此值</);
  assert.doesNotMatch(html, /AI 建议：采用：M42/);
  assert.doesNotMatch(html, /全部保留/);
});

test("未分类 OCR 批次不会被当成 45 选 1 的老板复核题", async () => {
  const TrialConsole = await loadOwnerConsole();
  const { drawingReviewDecision } = await loadQuoteModule();
  const review = {
    id: "review-dimensions",
    reviewType: "uncertain",
    code: "drawing_fact_scope_uncertain",
    severity: "blocker",
    affectedField: "unresolved_annotation",
    relation: "scope_uncertain",
    resolutionMode: "choose_one",
    candidates: [{
      id: "candidate-dimension-1",
      value: "Ø39.5 ±0.1",
      confidence: 0.98,
      subjectRef: null,
      subjectLabel: null,
      subjectStatus: "unknown",
      evidence: [],
    }, {
      id: "candidate-dimension-2",
      value: "Ø46.8 ±0.1",
      confidence: 0.91,
      subjectRef: null,
      subjectLabel: null,
      subjectStatus: "unknown",
      evidence: [],
    }],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: 2,
    reasonCodes: ["same_field_scope_not_proven"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  };

  assert.equal(drawingReviewDecision(review), null);

  const snapshot = snapshotWithDrawingReviews([review]);
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));
  assert.doesNotMatch(html, /Ø39\.5 ±0\.1|Ø46\.8 ±0\.1|待确认尺寸标注/);
});

test("修改复核使用页面内编辑框，不依赖运行环境的 prompt", async () => {
  const source = await readFile(
    new URL("../app/owner/quote-assistant-workbench.tsx", import.meta.url),
    "utf8",
  );

  assert.doesNotMatch(source, /\bglobalThis\.prompt\s*\(/);
  assert.match(source, /ReviewEditModal/);
});

test("客户补充与报价阻塞合并为一条，同时保留阻塞和问客户动作", async () => {
  const { quoteTodos } = await loadQuoteModule();
  const shared = {
    issueKey: "customer-input-shared",
    sourceKey: "customer-question:group",
    sourceKeys: ["customer-question:step"],
    title: "向客户确认",
    detail: "请提供与当前图纸版本一致的 STEP 模型。",
    priority: 70,
    evidenceRefs: [],
  };

  const todos = quoteTodos({
    quoteBlockers: [{
      ...shared,
      sourceKey: "quote-blocker:customer-input",
      priority: 100,
    }],
    customerQuestions: [shared],
    internalReviews: [],
    nextActions: [shared],
  });

  assert.equal(todos.length, 1);
  assert.equal(todos[0].kind, "customer");
  assert.equal(todos[0].blocksQuote, true);
});

test("折叠后的图纸阻塞仍暴露内部工程关闭键", async () => {
  const { internalWorkKeys, quoteTodos } = await loadQuoteModule();
  const todos = quoteTodos({
    quoteBlockers: [{
      issueKey: "folded-engineering",
      sourceKey: "quote-blocker:drawing-engineering-review",
      sourceKeys: ["internal-engineering:thread-gauge"],
      title: "关键工艺要求待集中复核",
      detail: "复核图纸标注并确认螺纹检测方案",
      priority: 100,
      evidenceRefs: [],
    }],
    customerQuestions: [],
    internalReviews: [],
    nextActions: [],
  });

  assert.deepEqual(
    internalWorkKeys(todos[0]),
    ["internal-engineering:thread-gauge"],
  );
});

test("legacy scope uncertain 的全局单值字段不会显示批量保留", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([{
    id: "review-material-scope",
    reviewType: "uncertain",
    code: "drawing_fact_scope_uncertain",
    severity: "blocker",
    affectedField: "material",
    candidates: [{
      id: "candidate-material-6061",
      value: "6061-T6",
      confidence: 0.82,
      evidence: [],
    }, {
      id: "candidate-material-7075",
      value: "7075-T6",
      confidence: 0.76,
      evidence: [],
    }],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: 2,
    reasonCodes: ["same_field_scope_not_proven"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.doesNotMatch(html, /三选一|全部保留/);
  assert.match(html, /待核对候选：6061-T6/);
  assert.match(html, />确认此值</);
  assert.doesNotMatch(html, /AI 建议：采用：6061-T6/);
});

test("相同不可变图纸证据只读取一次，清空会话缓存后才重新读取", async () => {
  const { createDrawingEvidenceBlobCache } = await loadOwnerModule();
  const blobs = [new Blob(["first"]), new Blob(["second"])];
  const calls = [];
  const cache = createDrawingEvidenceBlobCache(async (...input) => {
    calls.push(input);
    return blobs[calls.length - 1];
  });

  const input = ["message-001", "revision-001", "drawing:sha:page:1:line:8", "crop"];
  const first = cache.load(...input);
  const concurrent = cache.load(...input);

  assert.strictEqual(first, concurrent);
  assert.strictEqual(await first, blobs[0]);
  assert.strictEqual(await cache.load(...input), blobs[0]);
  assert.equal(calls.length, 1);

  cache.clear();
  assert.strictEqual(await cache.load(...input), blobs[1]);
  assert.equal(calls.length, 2);
});

test("集中复核默认不混入图纸分析版本和历史证据", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  const firstRevision = {
    id: "analysis-revision-001",
    messageId: "message-review-resolution",
    version: 1,
    recordedAt: "2026-07-19T09:00:00+08:00",
    sourceTaskId: null,
    sourceReportId: null,
    supersedesRevisionId: null,
    provenance: {
      analyzer: "analyzer-v1",
      model: "vision-v1",
      prompt: "prompt-v1",
      verifier: "verifier-v1",
      policy: "policy-v1",
    },
    attachmentCount: 1,
    factCount: 12,
    reviewItemCount: 4,
    inheritedCount: 0,
    invalidatedCount: 0,
    openReviewCount: 0,
    reanalysisPending: false,
    isActive: false,
    evidence: "SHOULD_NOT_RENDER_HISTORICAL_EVIDENCE",
  };
  const activeRevision = {
    ...firstRevision,
    id: "analysis-revision-002",
    version: 2,
    recordedAt: "2026-07-19T10:00:00+08:00",
    sourceTaskId: "drawing-task-002",
    sourceReportId: "drawing-report-002",
    supersedesRevisionId: firstRevision.id,
    provenance: { ...firstRevision.provenance, model: "vision-v2" },
    factCount: 14,
    reviewItemCount: 2,
    inheritedCount: 3,
    invalidatedCount: 1,
    openReviewCount: 1,
    isActive: true,
  };
  snapshot.inquiry = {
    ...snapshot.inquiry,
    activeDrawingAnalysisRevision: activeRevision,
    drawingAnalysisRevisionHistory: [firstRevision, activeRevision],
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /报价助手 · 集中复核/);
  assert.doesNotMatch(html, /第 2 次分析|自动沿用 3 项|需重新确认 1 项|分析历史（2）|只读查看此版|vision-v2|\u91cd\u65b0\u89e3\u6790\u56fe\u7eb8/);
  assert.doesNotMatch(html, /SHOULD_NOT_RENDER_HISTORICAL_EVIDENCE/);
});

test("集中复核不在默认页面展示重新解析控件", async () => {
  const TrialConsole = await loadOwnerConsole();
  const snapshot = snapshotWithDrawingReviews([]);
  snapshot.inquiry = {
    ...snapshot.inquiry,
    activeDrawingAnalysisRevision: {
      id: "analysis-revision-001",
      messageId: "message-review-resolution",
      version: 1,
      recordedAt: "2026-07-19T10:00:00+08:00",
      sourceTaskId: "drawing-task-001",
      sourceReportId: "drawing-report-001",
      supersedesRevisionId: null,
      provenance: {
        analyzer: "analyzer-v1",
        model: "vision-v1",
        prompt: "prompt-v1",
        verifier: "verifier-v1",
        policy: "policy-v1",
      },
      attachmentCount: 1,
      factCount: 12,
      reviewItemCount: 0,
      inheritedCount: 0,
      invalidatedCount: 0,
      openReviewCount: 0,
      reanalysisPending: true,
      isActive: true,
    },
    drawingAnalysisRevisionHistory: [],
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "owner" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /报价助手 · 集中复核/);
  assert.doesNotMatch(html, /\u6b63\u5728\u91cd\u65b0\u89e3\u6790|\u91cd\u65b0\u89e3\u6790\u56fe\u7eb8/);
});

test("owner inquiry upload archives drawings but leaves visual analysis to the backend worker", async () => {
  const source = await readFile(
    new URL("../app/owner/trial-console.tsx", import.meta.url),
    "utf8",
  );
  const conversationStart = source.indexOf("function Conversation(");
  const conversationEnd = source.indexOf("function DrawingReviewResolutionBanner", conversationStart);
  assert.notEqual(conversationStart, -1);
  assert.notEqual(conversationEnd, -1);
  const conversationSource = source.slice(conversationStart, conversationEnd);

  assert.match(conversationSource, /await uploadAttachment\(item\.file\)/);
  assert.doesNotMatch(conversationSource, /analyzeDrawing|DrawingAnalysisView/);
  assert.doesNotMatch(source, /analyzeDrawing=\{/);
  const apiClientSource = await readFile(
    new URL("../app/owner/api-client.ts", import.meta.url),
    "utf8",
  );
  assert.match(apiClientSource, /async analyzeDrawing\(token, input\)/);
});

test("已转人工的无法判断项不再重复进入集中复核", async () => {
  const TrialConsole = await loadOwnerConsole();
  const unable = {
    id: "review-unable-material",
    reviewType: "uncertain",
    code: "drawing_fact_low_confidence",
    severity: "warning",
    affectedField: "material",
    candidates: [],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: null,
    reasonCodes: ["critical_visual_recheck_inconclusive"],
    state: "unable_to_determine",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: {
      id: "decision-unable-material",
      commandId: "command-unable-material",
      action: "unable_to_determine",
      candidateId: null,
      resolvedValue: null,
      subjectRef: null,
      note: "图纸区域模糊",
      decidedBy: "owner-001",
      decidedAt: "2026-07-19T10:00:00+08:00",
      supersedesDecisionId: null,
    },
    decisionHistory: [],
  };
  const snapshot = snapshotWithDrawingReviews([unable], [{
    id: "manual-quote-task",
    kind: "manual_quote",
    title: "人工报价",
    reason: "资料已齐全",
    createdAt: "2026-07-19T10:01:00+08:00",
    state: "open",
    evidenceSummary: "完整询盘",
  }]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /影响报价 <b>0<\/b> 项/);
  assert.match(html, /常规 <b>0<\/b> 项/);
  assert.doesNotMatch(html, /图纸区域模糊|已自动向客户发送/);
});

test("无法判断项隐藏后仍保留开放复核项", async () => {
  const TrialConsole = await loadOwnerConsole();
  const base = {
    reviewType: "uncertain",
    code: "drawing_fact_low_confidence",
    severity: "warning",
    candidates: [],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: null,
    reasonCodes: [],
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  };
  const snapshot = snapshotWithDrawingReviews([
    { ...base, id: "review-unable-thread", affectedField: "thread", state: "unable_to_determine" },
    { ...base, id: "review-open-tolerance", affectedField: "geometric_tolerance", state: "open" },
  ]);

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /形位公差/);
  assert.match(html, /影响报价 <b>1<\/b> 项/);
  assert.doesNotMatch(html, /自动报价仍被|系统不会擅自向客户发送消息|转到人工报价/);
});

test("已裁决图纸项退出集中复核默认列表", async () => {
  const TrialConsole = await loadOwnerConsole();
  const sha = "e".repeat(64);
  const reference = `drawing:${sha}:page:2:line:12`;
  const scopedDecision = {
    id: "decision-scope",
    commandId: "decision-command-scope",
    action: "assign_scope",
    candidateId: "candidate-m42",
    resolvedValue: "M42×4-6g",
    subjectRef: "右上角螺纹孔",
    note: "先确认标注归属",
    decidedBy: "owner-001",
    decidedAt: "2026-07-19T09:55:00+08:00",
    supersedesDecisionId: null,
  };
  const decision = {
    id: "decision-001",
    commandId: "decision-command-001",
    action: "choose",
    candidateId: "candidate-m42",
    resolvedValue: "M42×4-6g",
    subjectRef: null,
    note: "已对照图纸确认",
    decidedBy: "owner-001",
    decidedAt: "2026-07-19T10:00:00+08:00",
    supersedesDecisionId: scopedDecision.id,
  };
  const snapshot = {
    ...emptySnapshot,
    selectedConversationId: "conversation-resolved",
    inquiry: {
      id: "inquiry-resolved",
      conversationId: "conversation-resolved",
      sourceChannel: "internal_trial",
      customerLabel: "测试客户",
      version: 1,
      clarificationAttempts: 0,
      missingFields: [],
      messages: [],
      candidates: [],
      drawingAnalyses: [{
        messageId: "message-resolved",
        attachmentId: "attachment-resolved",
        attachmentSha256: sha,
        disposition: "review_required",
        facts: [],
        reviewItems: [{
          id: "review-resolved",
          reviewType: "conflict",
          code: "drawing_fact_conflict",
          severity: "blocker",
          affectedField: "thread",
          candidates: [{
            id: "candidate-m42",
            value: "M42×4-6g",
            confidence: 0.91,
            evidence: [{
              reference,
              page: 2,
              line: 12,
              kind: "vision_region",
              excerpt: "M42×4-6g",
              normalizedBoundingBox: [0.7, 0.4, 0.1, 0.03],
            }],
          }],
          evidenceRefs: [reference],
          page: 2,
          occurrenceCount: 1,
          reasonCodes: ["same_subject_values_are_incompatible"],
          state: "resolved",
          affectsQuote: true,
          blocksQuote: false,
          currentDecision: decision,
          decisionHistory: [scopedDecision, decision],
        }],
        blockerCodes: [],
        warnings: [],
        parserVersion: "fixture-v3",
        pagesProcessed: 2,
        requiresOwnerReview: true,
        schemaVersion: 3,
      }],
    },
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /影响报价 <b>0<\/b> 项/);
  assert.match(html, /常规 <b>0<\/b> 项/);
  assert.doesNotMatch(html, /处理历史|右上角螺纹孔|已对照图纸确认/);
});

test("图纸裁决提交在忙碌时拒绝重复，并在失败重试时复用同一幂等命令号", async () => {
  const { createDrawingReviewSubmissionCoordinator } = await loadOwnerModule();
  const commandIds = ["command-001", "command-002", "command-003"];
  const coordinator = createDrawingReviewSubmissionCoordinator(() => commandIds.shift());
  const decision = {
    action: "choose",
    candidateId: " candidate-001 ",
    note: "  已对照图纸  ",
  };

  const first = coordinator.begin("message-001:review-001", decision);
  assert.equal(first.commandId, "command-001");
  assert.equal(first.decision.candidateId, "candidate-001");
  assert.equal(first.decision.note, "已对照图纸");
  assert.equal(coordinator.begin("message-001:review-001", decision), null);

  coordinator.finish("message-001:review-001", first.commandId, false);
  const retry = coordinator.begin("message-001:review-001", decision);
  assert.equal(retry.commandId, "command-001");

  coordinator.finish("message-001:review-001", retry.commandId, true);
  const nextDecision = coordinator.begin("message-001:review-001", decision);
  assert.equal(nextDecision.commandId, "command-002");

  coordinator.finish("message-001:review-001", nextDecision.commandId, true);
  const acceptCandidates = coordinator.begin("message-001:review-001", {
    action: "accept_candidates",
    acceptedCandidates: [{
      candidateId: " candidate-001 ",
      subjectRef: " thread-feature:1 ",
      subjectLabel: " 右上螺纹孔 ",
    }, {
      candidateId: "candidate-002",
    }],
    note: " 都要保留 ",
  });
  assert.equal(acceptCandidates.commandId, "command-003");
  assert.deepEqual(acceptCandidates.decision.acceptedCandidates, [{
    candidateId: "candidate-001",
    subjectRef: "thread-feature:1",
    subjectLabel: "右上螺纹孔",
  }, {
    candidateId: "candidate-002",
    subjectRef: null,
    subjectLabel: null,
  }]);
});

test("批量裁决只把老板确认的位置引用提交为权威 subject ref", async () => {
  const { acceptedCandidatesForDrawingReview, createDrawingReviewSubmissionCoordinator } = await loadOwnerModule();
  const acceptedCandidates = acceptedCandidatesForDrawingReview({
    candidates: [{
      id: "candidate-confirmed",
      subjectRef: "thread-feature:confirmed",
      subjectLabel: "右侧螺纹孔",
      subjectStatus: "confirmed",
    }, {
      id: "candidate-hint",
      subjectRef: "vision-hint:page-1:left",
      subjectLabel: "疑似左侧螺纹孔",
      subjectStatus: "hint",
    }, {
      id: "candidate-unknown",
      subjectRef: "vision-hint:page-1:center",
      subjectLabel: null,
      subjectStatus: "unknown",
    }],
  });
  assert.deepEqual(acceptedCandidates, [{
    candidateId: "candidate-confirmed",
    subjectRef: "thread-feature:confirmed",
    subjectLabel: "右侧螺纹孔",
  }, {
    candidateId: "candidate-hint",
    subjectRef: null,
    subjectLabel: "疑似左侧螺纹孔",
  }, {
    candidateId: "candidate-unknown",
    subjectRef: null,
    subjectLabel: null,
  }]);

  const coordinator = createDrawingReviewSubmissionCoordinator(() => "command-secure-subjects");
  const submission = coordinator.begin("message-001:review-scope", {
    action: "accept_candidates",
    acceptedCandidates,
    note: "全部保留",
  });
  assert.deepEqual(submission.decision.acceptedCandidates, acceptedCandidates);
});

test("裁决开始前发出的旧刷新结果不能覆盖裁决后的工作区", async () => {
  const { startWorkspaceAutoRefresh } = await loadOwnerModule();
  let resolveOldSnapshot;
  let calls = 0;
  let scheduledRefresh = null;
  let writeEpoch = 0;
  const applied = [];
  const oldSnapshot = { ...emptySnapshot, selectedConversationId: "old" };
  const currentSnapshot = { ...emptySnapshot, selectedConversationId: "current" };
  const gateway = {
    loadWorkspace() {
      calls += 1;
      if (calls === 1) return new Promise((resolve) => { resolveOldSnapshot = resolve; });
      return Promise.resolve(currentSnapshot);
    },
  };
  const stop = startWorkspaceAutoRefresh({
    gateway,
    token: "owner-token",
    onSnapshot: (snapshot) => applied.push(snapshot),
    onError: (error) => { throw error; },
    getWriteEpoch: () => writeEpoch,
    schedule: (callback) => {
      scheduledRefresh = callback;
      return 1;
    },
    cancel: () => {},
  });

  writeEpoch += 1;
  resolveOldSnapshot(oldSnapshot);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(applied, []);

  scheduledRefresh();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(applied, [currentSnapshot]);
  stop();
});

test("裁决进行中启动并读到旧状态的刷新也不能在裁决完成后回写", async () => {
  const { createWorkspaceWriteCoordinator, startWorkspaceAutoRefresh } = await loadOwnerModule();
  const writes = createWorkspaceWriteCoordinator();
  const operationId = writes.begin();
  let resolveOldSnapshot;
  const applied = [];
  const oldSnapshot = { ...emptySnapshot, selectedConversationId: "stale-during-write" };
  const stop = startWorkspaceAutoRefresh({
    gateway: {
      loadWorkspace: () => new Promise((resolve) => { resolveOldSnapshot = resolve; }),
    },
    token: "owner-token",
    onSnapshot: (snapshot) => applied.push(snapshot),
    onError: (error) => { throw error; },
    getWriteEpoch: () => writes.epoch,
    isWriteInFlight: () => writes.inFlight,
    schedule: () => 1,
    cancel: () => {},
  });

  assert.equal(writes.inFlight, true);
  assert.equal(writes.finish(operationId), true);
  resolveOldSnapshot(oldSnapshot);
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(applied, []);
  assert.equal(writes.inFlight, false);
  stop();
});

test("同类低置信图纸项聚合成一行，避免老板面对几十张卡片", async () => {
  const TrialConsole = await loadOwnerConsole();
  const sha = "d".repeat(64);
  const reviewItems = Array.from({ length: 8 }, (_, index) => ({
    id: `drawing-review-item:tolerance-${index}`,
    reviewType: "uncertain",
    code: "drawing_fact_low_confidence",
    severity: "warning",
    affectedField: "general_tolerance",
    candidates: [{
      id: `drawing-review-candidate:tolerance-${index}`,
      value: `±0.0${index + 1} mm`,
      confidence: 0.35 + index / 100,
      evidence: [],
    }],
    evidenceRefs: [],
    page: 1,
    occurrenceCount: 1,
    reasonCodes: ["same_field_scope_not_proven"],
    state: "open",
    affectsQuote: true,
    blocksQuote: true,
    currentDecision: null,
    decisionHistory: [],
  }));
  const snapshot = {
    ...emptySnapshot,
    selectedConversationId: "conversation-grouped",
    inquiry: {
      id: "inquiry-grouped",
      conversationId: "conversation-grouped",
      sourceChannel: "internal_trial",
      customerLabel: "测试客户",
      version: 1,
      clarificationAttempts: 0,
      missingFields: [],
      messages: [],
      candidates: [],
      drawingAnalyses: [{
        messageId: "message-grouped",
        attachmentId: "attachment-grouped",
        attachmentSha256: sha,
        disposition: "review_required",
        facts: [],
        reviewItems,
        blockerCodes: [],
        warnings: [],
        parserVersion: "fixture-v2",
        pagesProcessed: 1,
        requiresOwnerReview: true,
        schemaVersion: 2,
      }],
    },
  };

  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialView: "owner",
    initialSession: { accessToken: "owner-secret", ownerName: "老板" },
    initialSnapshot: snapshot,
  }));

  assert.match(html, /一般公差 · 8 项/);
  assert.match(html, /影响报价 <b>1<\/b> 项/);
  assert.equal((html.match(/待核对候选：±0\.08 mm/g) ?? []).length, 1);
  assert.doesNotMatch(html, /AI 建议：采用：±0\.08 mm/);
  assert.doesNotMatch(html, /tc-drawing-review-group|tc-drawing-review-secondary/);
  assert.doesNotMatch(html, /<details[^>]*tc-drawing-review-group[^>]*open/);
});

test("老板端把完整客户会话收进默认折叠的人工交涉台", async () => {
  const { QuoteAssistantWorkspace } = await loadQuoteModule();
  const inquiry = snapshotWithDrawingReviews([]).inquiry;
  inquiry.messages = [{
    id: "message-customer-quote",
    sender: "customer",
    body: "能做这个零件吗？",
    sentAt: "2026-07-22T09:01:00+08:00",
    agentRunId: null,
    evaluation: null,
  }, {
    id: "message-agent-ack",
    sender: "agent",
    body: "图纸已经收到，我先核对技术要求。",
    sentAt: "2026-07-22T09:02:00+08:00",
    agentRunId: "run-agent-ack",
    evaluation: null,
  }, {
    id: "message-owner-follow-up",
    sender: "owner",
    body: "可以做，我正在核价。",
    sentAt: "2026-07-22T09:03:00+08:00",
    agentRunId: null,
    evaluation: null,
  }];
  const workspace = {
    analysisId: "analysis-mini-conversation",
    conversationId: inquiry.conversationId,
    inquiryId: inquiry.id,
    caseFingerprint: "c".repeat(64),
    freshness: "fresh",
    freshnessReason: null,
    quoteStatus: "preliminary_ready",
    quantity: 100,
    requestedDelivery: "15天",
    currency: "CNY",
    suggestedUnitPrice: null,
    suggestedTotalPrice: null,
    targetMarginRate: null,
    expectedMarginRate: null,
    costDataCompleteness: "none",
    partSummary: null,
    processSummary: "等待制造分析",
    deliveryImpact: "交期待确认",
    coreConclusions: [],
    missingInputs: [],
    costDrivers: [],
    risks: [],
    quoteBlockers: [],
    customerQuestions: [{
      issueKey: "customer-question-step",
      sourceKey: "manufacturing-question-step",
      sourceKeys: ["manufacturing-question-step"],
      title: "向客户确认",
      detail: "请补充STEP模型。",
      priority: 70,
      evidenceRefs: [],
      status: "pending_send",
    }],
    internalReviews: [],
    nextActions: [],
    recommendedReply: "图纸已分析，请补充STEP模型。",
    recommendedReplyQuestionKeys: ["manufacturing-question-step"],
    technicalTrace: { available: false, counts: {} },
    canSendRecommendedReply: true,
    canGenerateQuote: false,
    canApproveQuote: false,
  };

  const html = renderToStaticMarkup(React.createElement(QuoteAssistantWorkspace, {
    inquiry,
    workspace,
    busy: false,
    error: "",
    notice: "",
    ownerName: "老板",
    inquiries: [],
    selectedConversationId: inquiry.conversationId,
    selectInquiry: () => {},
    openReview: () => {},
    openQuote: () => {},
    logout: () => {},
    sendReply: async () => true,
    resolveInternalWork: async () => true,
  }));

  assert.match(html, /<details class="qa-card qa-conversation">/);
  assert.doesNotMatch(html, /<details class="qa-card qa-conversation" open/);
  assert.match(html, /客户会话/);
  assert.match(html, /3 条消息/);
  assert.match(html, /完整交流记录/);
  assert.match(html, /能做这个零件吗？/);
  assert.match(html, /图纸已经收到，我先核对技术要求。/);
  assert.match(html, /可以做，我正在核价。/);
  assert.match(html, /客户<\/b>/);
  assert.match(html, /AI 客服<\/b>/);
  assert.match(html, /老板<\/b>/);
  assert.match(html, /老板人工回复/);
  assert.match(html, /推荐客户回复由 AI 填入/);
  assert.match(html, /发送后同步为“已询问”/);
  assert.match(html, /type="checkbox" checked=""/);
  assert.match(html, /请补充STEP模型。/);
  assert.match(html, /自由交涉请先点“另写一条”/);
  assert.match(html, />另写一条<\/button>/);
  assert.match(html, />恢复 AI 建议<\/button>/);
  assert.match(html, /图纸已分析，请补充STEP模型/);
  assert.match(html, /aria-label="人工发送"[^>]*>发送<\/button>/);
});
