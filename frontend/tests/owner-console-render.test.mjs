import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function loadOwnerConsole() {
  const componentUrl = new URL("../app/owner/trial-console.tsx", import.meta.url);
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
  return loaded.exports.TrialConsole;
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

test("老板登录后在同一后台看到询单、待办、运行记录、Token 和 RAG 导航", async () => {
  const TrialConsole = await loadOwnerConsole();
  const html = renderToStaticMarkup(React.createElement(TrialConsole, {
    gateway: trialGateway,
    usageGateway,
    initialSession: { accessToken: "owner-secret-must-not-render", ownerName: "老板" },
    initialSnapshot: emptySnapshot,
  }));

  for (const label of [
    "询单老板后台",
    "询单确认",
    "老板待办",
    "运行记录 / 评价重放",
    "Token 用量",
    "RAG 知识资料",
    "客户询单入口",
    "候选要求",
  ]) assert.match(html, new RegExp(label));
  assert.match(html, /href="\/knowledge"/);
  assert.match(html, /href="\/demo"/);
  assert.doesNotMatch(html, /owner-secret-must-not-render|模仿客户发送文字询盘/);
});

test("兼容 /usage 使用老板后台而不是第二套登录平台", async () => {
  const source = await readFile(new URL("../app/usage/page.tsx", import.meta.url), "utf8");
  assert.match(source, /OwnerApp/);
  assert.match(source, /initialView="usage"/);
  assert.doesNotMatch(source, /UsageApp/);
});
