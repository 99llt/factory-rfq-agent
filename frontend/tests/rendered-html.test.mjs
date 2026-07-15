import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

async function render(path = "/") {
  const workerUrl = new URL("../dist/server/index.js", import.meta.url);
  workerUrl.searchParams.set("test", `${process.pid}-${Date.now()}`);
  const { default: worker } = await import(workerUrl.href);
  return worker.fetch(
    new Request(`http://localhost${path}`, { headers: { accept: "text/html" } }),
    { ASSETS: { fetch: async () => new Response("Not found", { status: 404 }) } },
    { waitUntil() {}, passThroughOnException() {} },
  );
}

test("server-renders the fixed-owner RFQ trial console", async () => {
  const response = await render();
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);
  const html = await response.text();
  assert.match(html, /<title>智询台 · 工厂询单客服后台<\/title>/i);
  assert.match(html, /询单 Agent 试运行/);
  assert.match(html, /FACTORY RFQ · INTERNAL TRIAL/);
  assert.match(html, /仅开放给固定老板/);
  assert.doesNotMatch(html, /RAG 知识库|工厂主数据|Manual-only/);
  assert.doesNotMatch(html, /codex-preview|Your site is taking shape|react-loading-skeleton/i);
});

test("keeps knowledge, customer files, and structured data separate", async () => {
  const source = await readFile(new URL("../app/admin-console.tsx", import.meta.url), "utf8");
  assert.match(source, /客户图纸/);
  assert.match(source, /结构化权威数据/);
  assert.match(source, /上传资料不等于立即进入 RAG/);
});

test("server-renders the no-login knowledge document workspace", async () => {
  const response = await render("/knowledge");
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.match(html, /<title>知识资料 · 智询台<\/title>/i);
  assert.match(html, /工厂知识库/);
  assert.match(html, /本地处理/);
  assert.match(html, /DeepSeek 云端/);
  assert.match(html, /上传资料/);
  assert.match(html, /老板内测 · 无需登录/);
});

test("server-renders the standalone customer inquiry demo", async () => {
  const response = await render("/demo");
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.match(html, /<title>工厂询单助手 · 客户演示<\/title>/i);
  assert.match(html, /你正在模拟客户询盘/);
  assert.match(html, /上传图纸/);
  assert.match(html, /仅上传脱敏或已获授权的测试图纸/);
  assert.match(html, /property="og:image" content="http:\/\/localhost\/og.png"/i);
  assert.doesNotMatch(html, /老板待办|运行记录|仅开放给固定老板/);
});
