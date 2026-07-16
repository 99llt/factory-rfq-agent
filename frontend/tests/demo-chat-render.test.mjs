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
  const testRequire = (specifier) => specifier === "./demo-polling"
    ? { pollPendingDemoSession: async () => undefined }
    : localRequire(specifier);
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

test("公开演示页只呈现客户聊天、识别摘要、图纸与评价入口", async () => {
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
    "归档图纸会保留用于验证",
    "已识别要求",
    "待客户补充",
    "工厂资料缺口",
    "当前处理",
    "符合预期",
    "部分符合",
    "不符合",
    "本轮诊断",
    "安全回退",
    "模型调用",
    "2 次",
    "输出被截断",
    "模型完成",
    "模型调用失败",
  ]) assert.match(html, new RegExp(text));
  assert.doesNotMatch(html, /demo-secret-must-not-render|老板待办|运行记录|Token|raw-prompt-must-not-render|customer-text-must-not-render|reasoning-must-not-render|exception-must-not-render/);
});

test("测试询盘明确显示已进入 Worker 队列并提供老板后台入口", async () => {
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

  assert.match(html, /已进入正式询单队列/);
  assert.match(html, /询单 inquiry-1/);
  assert.match(html, /打开老板后台/);
  assert.match(html, /href="\/"/);
});
