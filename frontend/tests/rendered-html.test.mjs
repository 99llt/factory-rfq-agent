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

test("server-renders the factory customer-service console", async () => {
  const response = await render();
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);
  const html = await response.text();
  assert.match(html, /<title>智询台 · 工厂询单客服后台<\/title>/i);
  assert.match(html, /内部试运行/);
  assert.match(html, /询单中心/);
  assert.match(html, /RAG 知识库/);
  assert.match(html, /工厂主数据/);
  assert.match(html, /Manual-only/);
  assert.doesNotMatch(html, /codex-preview|Your site is taking shape|react-loading-skeleton/i);
});

test("keeps knowledge, customer files, and structured data separate", async () => {
  const source = await readFile(new URL("../app/admin-console.tsx", import.meta.url), "utf8");
  assert.match(source, /客户图纸/);
  assert.match(source, /结构化权威数据/);
  assert.match(source, /上传资料不等于立即进入 RAG/);
});
