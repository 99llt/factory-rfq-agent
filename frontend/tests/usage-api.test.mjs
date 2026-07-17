import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const completeBreakdowns = {
  unknown_input_calls: 0,
  unknown_output_calls: 0,
  unknown_text_input_calls: 0,
  unknown_image_calls: 0,
  unknown_cached_input_calls: 0,
  unknown_reasoning_calls: 0,
};

async function loadUsageApi() {
  const moduleUrl = new URL("../app/usage/usage-api.ts", import.meta.url);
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
  const execute = new Function("require", "module", "exports", "__filename", "__dirname", compiled.outputText);
  execute(
    createRequire(moduleUrl),
    loaded,
    loaded.exports,
    fileURLToPath(moduleUrl),
    dirname(fileURLToPath(moduleUrl)),
  );
  return loaded.exports;
}

const backendSummary = {
  generated_at: "2026-07-17T12:00:00Z",
  since: "2026-07-10T12:00:00Z",
  window_days: 7,
  totals: {
    ...completeBreakdowns,
    call_count: 2,
    failed_calls: 1,
    unknown_usage_calls: 0,
    input_tokens: 2800,
    output_tokens: 900,
    text_input_tokens: 300,
    image_tokens: 2500,
    cached_input_tokens: 120,
    reasoning_tokens: 200,
    total_tokens: 3700,
  },
  by_operation: [{ operation: "drawing_vision", totals: {
    ...completeBreakdowns,
    call_count: 1, failed_calls: 0, unknown_usage_calls: 0, input_tokens: 2700,
    output_tokens: 850, text_input_tokens: 200, image_tokens: 2500,
    cached_input_tokens: 0, reasoning_tokens: 200, total_tokens: 3550,
  }}],
  by_model: [{ provider: "api.moonshot.cn", model_id: "kimi-k2.6", totals: {
    ...completeBreakdowns,
    call_count: 1, failed_calls: 0, unknown_usage_calls: 0, input_tokens: 2700,
    output_tokens: 850, text_input_tokens: 200, image_tokens: 2500,
    cached_input_tokens: 0, reasoning_tokens: 200, total_tokens: 3550,
  }}],
  daily: [{ day: "2026-07-17", totals: {
    ...completeBreakdowns,
    call_count: 2, failed_calls: 1, unknown_usage_calls: 0, input_tokens: 2800,
    output_tokens: 900, text_input_tokens: 300, image_tokens: 2500,
    cached_input_tokens: 120, reasoning_tokens: 200, total_tokens: 3700,
  }}],
  recent_calls: [{
    id: "usage-001", occurred_at: "2026-07-17T11:00:00Z", operation: "drawing_vision",
    provider: "api.moonshot.cn", model_id: "kimi-k2.6", status: "succeeded",
    input_tokens: 2700, output_tokens: 850, text_input_tokens: 200, image_tokens: 2500,
    cached_input_tokens: 0, reasoning_tokens: 200, total_tokens: 3550,
    usage_reported: true, correlation_ref: "drawing:attachment-001:page:1:full",
  }],
};

test("老板登录后用 bearer token 读取并映射统一模型用量", async () => {
  const { createUsageGateway } = await loadUsageApi();
  const calls = [];
  const fetcher = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).endsWith("/api/v1/owner-sessions")) {
      return new Response(JSON.stringify({ access_token: "owner-token", token_type: "bearer" }), {
        status: 201,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(JSON.stringify(backendSummary), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  const gateway = createUsageGateway({ baseUrl: "http://127.0.0.1:8000/", fetch: fetcher });

  const token = await gateway.login("owner-password");
  const summary = await gateway.summary(token, 7);

  assert.equal(token, "owner-token");
  assert.equal(calls[1].url, "http://127.0.0.1:8000/api/v1/owner/model-usage?days=7");
  assert.equal(calls[1].init.headers.Authorization, "Bearer owner-token");
  assert.equal(summary.totals.imageTokens, 2500);
  assert.equal(summary.totals.totalTokens, 3700);
  assert.equal(summary.recentCalls[0].correlationRef, "drawing:attachment-001:page:1:full");
  assert.equal(summary.byModel[0].modelId, "kimi-k2.6");
});

test("用量接口拒绝把密码放进 URL 或持久化请求", async () => {
  const { createUsageGateway } = await loadUsageApi();
  const calls = [];
  const gateway = createUsageGateway({
    baseUrl: "http://localhost:8000",
    fetch: async (url, init = {}) => {
      calls.push({ url: String(url), init });
      return new Response(JSON.stringify({ access_token: "token", token_type: "bearer" }), {
        status: 201,
        headers: { "content-type": "application/json" },
      });
    },
  });

  await gateway.login("do-not-leak-this-password");

  assert.doesNotMatch(calls[0].url, /do-not-leak/);
  assert.equal(JSON.parse(calls[0].init.body).password, "do-not-leak-this-password");
  assert.equal(calls[0].init.method, "POST");
});
