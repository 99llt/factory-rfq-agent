import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function loadTrialConsole() {
  const componentUrl = new URL("../app/trial-console.tsx", import.meta.url);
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
  return componentModule.exports.TrialConsole;
}

const gateway = new Proxy(
  {},
  {
    get() {
      return async () => {
        throw new Error("SSR must not call the gateway");
      };
    },
  },
);

const session = {
  accessToken: "secret-token-that-must-not-render",
  expiresAt: "2026-07-14T18:00:00+08:00",
  ownerName: "老板",
};

async function render(initialView, initialSnapshot) {
  const TrialConsole = await loadTrialConsole();
  return renderToStaticMarkup(React.createElement(TrialConsole, { gateway, initialSession: session, initialView, initialSnapshot }));
}

const metrics = {
  extractionAccuracy: null,
  duplicateQuestionRate: null,
  missedHandoffRate: null,
  p95LatencyMs: null,
  estimatedCostCny: 0,
};

test("老板可从四个入口进入内部试运行链路", async () => {
  const html = await render("conversation");

  for (const label of ["测试询盘", "询单处理", "老板待办", "运行记录"]) {
    assert.match(html, new RegExp(label));
  }
  assert.match(html, /模仿客户发送文字询盘/);
  assert.match(html, /选择客户图纸/);
  assert.match(html, /multiple=""/);
  assert.match(html, /上传并分析图纸/);
  assert.match(html, /发送到真实处理链路/);
  assert.match(html, /还没有测试询盘/);
  assert.doesNotMatch(html, /secret-token-that-must-not-render/);
});

test("询单处理保留候选值、冲突证据和老板确认边界", async () => {
  const html = await render("inquiry", {
    inquiry: {
      id: "inquiry-1",
      conversationId: "conversation-1",
      customerLabel: "测试客户",
      version: 2,
      clarificationAttempts: 3,
      missingFields: [],
      messages: [],
      candidates: [{
        id: "candidate-1",
        field: "quantity",
        value: "200",
        status: "conflict",
        confidence: 0.9,
        version: 2,
        conflictingValues: ["100", "200"],
        evidence: [{ messageId: "message-1", quote: "最终要 200 件", receivedAt: "2026-07-14" }],
      }],
    },
    ownerTasks: [],
    runs: [],
    metrics,
    workerState: "online",
  });

  assert.match(html, /候选要求/);
  assert.match(html, /冲突与版本/);
  assert.match(html, /原话证据/);
  assert.match(html, /老板确认后才写入正式要求/);
  assert.match(html, /累计澄清[^/]*3/);
  assert.match(html, /<button>确认此值为最终值<\/button>/);
});

test("询单处理在刷新后仍展示图纸事实和证据引用", async () => {
  const hash = "b".repeat(64);
  const evidenceReference = `drawing:${hash}:page:2:line:6`;
  const html = await render("inquiry", {
    inquiry: {
      id: "inquiry-drawing",
      conversationId: "conversation-drawing",
      customerLabel: "测试客户",
      version: 2,
      clarificationAttempts: 0,
      missingFields: [],
      messages: [],
      candidates: [],
      drawingAnalyses: [{
        messageId: "message-drawing",
        attachmentId: "attachment-drawing",
        attachmentSha256: hash,
        disposition: "review_required",
        facts: [{
          kind: "surface_roughness",
          value: "Ra 1.6 um",
          confidence: 0.9,
          evidenceReference,
          requiresOwnerConfirmation: true,
        }],
        blockerCodes: ["drawing_requires_owner_review"],
        parserVersion: "universal-drawing-v1+windows-media-ocr-v1",
      }],
    },
    ownerTasks: [],
    runs: [],
    metrics,
    workerState: "online",
  });

  assert.match(html, /图纸识别记录/);
  assert.match(html, /Ra 1\.6 um/);
  assert.match(html, new RegExp(evidenceReference));
  assert.match(html, /drawing_requires_owner_review/);
});

test("老板待办显示手工报价与两次独立审核", async () => {
  const html = await render("owner");

  assert.match(html, /手工录入测试报价/);
  assert.match(html, /报价一审/);
  assert.match(html, /客户接受候选/);
  assert.match(html, /生产二审/);
  assert.match(html, /未经审批不会发送价格或放行生产/);
});

test("运行记录支持逐条标注、节点诊断和无副作用重放", async () => {
  const html = await render("runs", {
    inquiry: null,
    ownerTasks: [],
    runs: [{
      id: "run-1",
      status: "completed",
      actionLabel: "追问材料",
      durationMs: 100,
      inputTokens: 20,
      outputTokens: 10,
      versions: { model: "deepseek-v4-pro", prompt: "p1", skills: "s1", rules: "r1", code: "c1" },
      nodes: [{
        id: "node-1",
        sequence: 1,
        nodeName: "model_completed",
        nodeLabel: "模型完成",
        businessSummary: "生成澄清问题",
        inputSummary: "脱敏输入",
        outputSummary: "结构化输出",
        durationMs: 80,
        inputTokens: 20,
        outputTokens: 10,
        model: "deepseek-v4-pro",
        toolName: null,
        errorCode: null,
        errorMessage: null,
        evidence: [],
      }],
    }],
    metrics,
    workerState: "online",
  });

  assert.match(html, /节点时间线/);
  assert.match(html, /业务说明/);
  assert.match(html, /技术详情/);
  assert.match(html, /Token/);
  assert.match(html, /Evidence/);
  for (const verdict of ["正确", "部分正确", "错误"]) assert.match(html, new RegExp(verdict));
  assert.match(html, /Dry-run 一键重放/);
  assert.match(html, /版本对比/);
  assert.match(html, /提取正确率/);
  assert.match(html, /重复追问率/);
  assert.match(html, /漏转人工率/);
  assert.match(html, /期望字段（逗号分隔）/);
  assert.match(html, /期望候选值（每行 field=value）/);
});
