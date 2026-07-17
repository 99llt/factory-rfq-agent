import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function loadDashboard() {
  const componentUrl = new URL("../app/usage/usage-dashboard.tsx", import.meta.url);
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
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  execute(
    createRequire(componentUrl),
    loaded,
    loaded.exports,
    fileURLToPath(componentUrl),
    dirname(fileURLToPath(componentUrl)),
  );
  return loaded.exports;
}

const totals = {
  callCount: 2, failedCalls: 1, unknownUsageCalls: 1, inputTokens: 2800,
  unknownInputCalls: 0, unknownOutputCalls: 1,
  unknownTextInputCalls: 0, unknownImageCalls: 1,
  unknownCachedInputCalls: 1, unknownReasoningCalls: 1,
  outputTokens: 900, textInputTokens: 300, imageTokens: 2500,
  cachedInputTokens: 120, reasoningTokens: 200, totalTokens: 3700,
};
const summary = {
  generatedAt: "2026-07-17T12:00:00Z",
  since: "2026-07-10T12:00:00Z",
  windowDays: 7,
  totals,
  byOperation: [
    { operation: "inquiry_text", totals: { ...totals, callCount: 1, imageTokens: 0 } },
    { operation: "drawing_vision", totals: { ...totals, callCount: 1, textInputTokens: 200 } },
  ],
  byModel: [{ provider: "api.moonshot.cn", modelId: "kimi-k2.6", totals }],
  daily: [{ day: "2026-07-17", totals }],
  recentCalls: [{
    id: "usage-001", occurredAt: "2026-07-17T11:00:00Z", operation: "drawing_vision",
    provider: "api.moonshot.cn", modelId: "kimi-k2.6", status: "succeeded",
    inputTokens: 2700, outputTokens: 850, textInputTokens: 200, imageTokens: 2500,
    cachedInputTokens: null, reasoningTokens: null, totalTokens: 3550,
    usageReported: true, correlationRef: "drawing:attachment-001:page:1:full",
  }],
};

test("老板用量页区分文本、图像、输出和未知 usage", async () => {
  const { UsageSummaryView } = await loadDashboard();
  const html = renderToStaticMarkup(React.createElement(UsageSummaryView, { summary }));

  for (const label of [
    "总 Token", "输入 Token", "输出 Token", "图像输入", "询盘文字", "图纸视觉",
    "供应商未返回用量", "kimi-k2.6", "最近模型调用", "图像 Token 已包含在输入 Token 内",
  ]) assert.match(html, new RegExp(label));
  assert.match(html, /3,700/);
  assert.match(html, /2,500/);
  assert.match(html, /未知/);
  assert.doesNotMatch(html, /api[_-]?key|reasoning_content|secret-value|raw-prompt-value/i);
});

test("未持有老板会话时只呈现密码登录，不调用网关", async () => {
  const { UsageDashboard } = await loadDashboard();
  const gateway = new Proxy({}, {
    get() { return async () => { throw new Error("SSR must not call the usage gateway"); }; },
  });
  const html = renderToStaticMarkup(React.createElement(UsageDashboard, { gateway }));

  assert.match(html, /老板登录/);
  assert.match(html, /老板访问密码/);
  assert.doesNotMatch(html, /owner-token|sessionStorage/);
});

test("老板凭据只发送到显式配置或本机 API", async () => {
  const source = await readFile(new URL("../app/owner/owner-api-base.ts", import.meta.url), "utf8");

  assert.match(source, /FACTORY_OWNER_BROWSER_API_URL/);
  assert.match(source, /http:\/\/127\.0\.0\.1/);
  assert.doesNotMatch(source, /x-forwarded-host|headers\(\)|window\.location\.host/);
});
