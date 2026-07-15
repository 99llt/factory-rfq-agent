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
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  execute(
    localRequire,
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
        messages: [{
          id: "agent-message",
          sender: "agent",
          body: "已识别材料，请补充数量。",
          sentAt: "2026-07-16T08:00:00+08:00",
          runId: "run-1",
          attachments: [],
          feedback: null,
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
    "已识别要求",
    "待客户补充",
    "工厂资料缺口",
    "当前处理",
    "符合预期",
    "部分符合",
    "不符合",
  ]) assert.match(html, new RegExp(text));
  assert.doesNotMatch(html, /demo-secret-must-not-render|老板待办|运行记录|Token/);
});
