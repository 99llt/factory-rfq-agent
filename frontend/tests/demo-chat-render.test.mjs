import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function loadDemoChat() {
  const componentUrl = new URL("../app/demo/demo-chat.tsx", import.meta.url);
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
  const testRequire = (specifier) => {
    if (specifier === "./demo-polling") {
      return {
        pollDemoDrawingAnalysis: async ({ analysis }) => analysis,
        pollPendingDemoSession: async () => undefined,
      };
    }
    if (specifier === "./demo-pending") {
      return {
        clearPendingDemoSend() {},
        drawingFileSignature: async () => "signature",
        loadPendingDemoSend: () => null,
        savePendingDemoSend() {},
      };
    }
    return localRequire(specifier);
  };
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  execute(
    testRequire,
    componentModule,
    componentModule.exports,
    fileURLToPath(componentUrl),
    dirname(fileURLToPath(componentUrl)),
  );
  return componentModule.exports.DemoChat;
}

const gateway = new Proxy({}, {
  get() {
    return async () => { throw new Error("SSR must not call the demo API"); };
  },
});

test("公开演示页只呈现一问一答的客户聊天与图纸识别卡", async () => {
  const DemoChat = await loadDemoChat();
  const html = renderToStaticMarkup(React.createElement(DemoChat, {
    gateway,
    initialSession: {
      token: "demo-secret-must-not-render",
      snapshot: {
        sessionId: "demo-session",
        expiresAt: "2026-07-17T08:00:00+08:00",
        messageLimit: 30,
        closed: false,
        linkedConversationId: null,
        linkedMessageId: null,
        linkedInquiryId: null,
        processingStatus: "idle",
        messages: [{
          id: "agent-message",
          sender: "agent",
          body: "已识别材料，请补充数量。",
          sentAt: "2026-07-16T08:00:00+08:00",
          runId: "run-1",
          attachments: [],
          feedback: null,
          diagnostics: {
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
            }],
            rawPrompt: "raw-prompt-must-not-render",
            customerText: "customer-text-must-not-render",
            reasoningContent: "reasoning-must-not-render",
            exception: "exception-must-not-render",
          },
          summary: {
            recognized: [{ field: "material", value: "6061-T6", status: "candidate" }],
            missingCustomerFields: ["quantity", "tolerance"],
            factoryDataGaps: ["成本与材料价格", "产能与交期"],
            result: "ask_information",
          },
        }],
      },
    },
  }));

  for (const text of [
    "工厂询单助手",
    "演示环境",
    "重新开始",
    "6061-T6 铝合金定位块",
    "上传图纸",
    "仅上传脱敏或已获授权的测试图纸",
    "归档图纸和验证记录会保留",
    "询单 Agent",
    "已识别材料，请补充数量。",
  ]) assert.match(html, new RegExp(text));
  assert.doesNotMatch(html, /demo-secret-must-not-render|老板待办|运行记录|Token|raw-prompt-must-not-render|customer-text-must-not-render|reasoning-must-not-render|exception-must-not-render/);
  assert.doesNotMatch(html, /已识别要求|待客户补充|工厂资料缺口|当前处理|符合预期|部分符合|不符合|本轮诊断|安全回退|模型调用|输出被截断/);
});

test("独立演示显示 Worker 状态但不再提供内部测试台入口", async () => {
  const DemoChat = await loadDemoChat();
  const html = renderToStaticMarkup(React.createElement(DemoChat, {
    gateway,
    initialSession: {
      token: "demo-token",
      snapshot: {
        sessionId: "demo-session",
        expiresAt: "2026-07-17T08:00:00+08:00",
        messageLimit: 30,
        closed: false,
        linkedConversationId: "conversation-1",
        linkedMessageId: "message-1",
        linkedInquiryId: "inquiry-1",
        processingStatus: "pending",
        messages: [],
      },
    },
  }));

  assert.match(html, /已进入独立演示处理队列/);
  assert.match(html, /询单 inquiry-1/);
  assert.doesNotMatch(html, /打开老板后台|同步老板后台|href="\/"/);
});

test("独立演示展示 DrawingVisionAgent 的技术状态和页码证据", async () => {
  const DemoChat = await loadDemoChat();
  const html = renderToStaticMarkup(React.createElement(DemoChat, {
    gateway,
    initialSession: {
      token: "demo-token",
      snapshot: {
        sessionId: "demo-session",
        expiresAt: "2026-07-17T08:00:00+08:00",
        messageLimit: 30,
        closed: false,
        linkedConversationId: "conversation-1",
        linkedMessageId: "message-1",
        linkedInquiryId: "inquiry-1",
        processingStatus: "completed",
        messages: [{
          id: "message-1",
          sender: "customer",
          body: "请按图评估。",
          sentAt: "2026-07-17T08:00:00+08:00",
          runId: null,
          summary: null,
          feedback: null,
          diagnostics: null,
          attachments: [{
            id: "demo-pdf",
            filename: "定位块.pdf",
            mediaType: "application/pdf",
            sizeBytes: 1024,
            analysis: null,
          }],
          drawingAnalysis: {
            id: "public-analysis",
            status: "succeeded",
            errorCode: null,
            reused: false,
            attachments: [{ attachmentId: "demo-pdf", filename: "定位块.pdf", role: "primary_drawing" }],
            summary: {
              technicalStatus: "conflict",
              facts: [{
                kind: "material",
                value: "6061-T6",
                confidence: 0.99,
                technicalStatus: "verified",
                evidenceRefs: [{
                  attachmentId: "demo-pdf",
                  page: 2,
                  ref: "attachment:demo-pdf:page:2:bbox:0.1,0.2,0.3,0.04",
                  normalizedBbox: [0.1, 0.2, 0.3, 0.04],
                }],
              }],
              issues: [{
                code: "drawing_fact_conflict",
                technicalStatus: "conflict",
                severity: "blocker",
                affectedField: "material",
                attachmentId: "demo-pdf",
                candidateValues: ["6061-T6", "7075-T6"],
                evidenceRefs: ["page:2"],
              }],
            },
          },
        }],
      },
    },
  }));

  assert.match(html, /DrawingVisionAgent/);
  assert.match(html, /存在冲突/);
  assert.match(html, /6061-T6/);
  assert.match(html, /已核验/);
  assert.match(html, /定位块.pdf · 第 2 页/);
  assert.match(html, /区域 x 10% · y 20% · 宽 30% · 高 4%/);
  assert.match(html, /材料：6061-T6 [/] 7075-T6（哪个正确？）/);
  assert.doesNotMatch(html, /task_id|report_id|fingerprint|drawing_fact_conflict|阻断项/);
});

test("即发即走后客户消息展示图纸分析中状态", async () => {
  const DemoChat = await loadDemoChat();
  const html = renderToStaticMarkup(React.createElement(DemoChat, {
    gateway,
    initialSession: {
      token: "demo-token",
      snapshot: {
        sessionId: "demo-session",
        expiresAt: "2026-07-17T08:00:00+08:00",
        messageLimit: 30,
        closed: false,
        linkedConversationId: "conversation-1",
        linkedMessageId: "message-1",
        linkedInquiryId: null,
        processingStatus: "pending",
        messages: [{
          id: "message-1",
          sender: "customer",
          body: "请按图评估。",
          sentAt: "2026-07-17T08:00:00+08:00",
          runId: null,
          summary: null,
          feedback: null,
          diagnostics: null,
          attachments: [{
            id: "demo-pdf",
            filename: "定位块.pdf",
            mediaType: "application/pdf",
            sizeBytes: 1024,
            analysis: null,
          }],
          drawingAnalysis: {
            id: "public-analysis",
            status: "running",
            errorCode: null,
            reused: false,
            attachments: [{ attachmentId: "demo-pdf", filename: "定位块.pdf", role: "primary_drawing" }],
            summary: null,
          },
        }],
      },
    },
  }));

  assert.match(html, /请按图评估。/);
  assert.match(html, /DrawingVisionAgent/);
  assert.match(html, /正在执行 PDF \/ OCR \/ 视觉 \/ STEP 核验/);
  assert.match(html, /已进入独立演示处理队列/);
});
