import assert from "node:assert/strict";
import { readdir } from "node:fs/promises";
import test from "node:test";

async function render(path = "/", host = "localhost") {
  const workerUrl = new URL("../dist/server/index.js", import.meta.url);
  workerUrl.searchParams.set("test", `${process.pid}-${Date.now()}`);
  const { default: worker } = await import(workerUrl.href);
  return worker.fetch(
    new Request(`http://${host}${path}`, { headers: { accept: "text/html", host } }),
    { ASSETS: { fetch: async () => new Response("Not found", { status: 404 }) } },
    { waitUntil() {}, passThroughOnException() {} },
  );
}

function assertStandaloneDemo(html) {
  assert.match(html, /<title>工厂询单助手 · 客户演示<\/title>/i);
  assert.match(html, /你正在模拟客户询盘/);
  assert.match(html, /上传图纸/);
  assert.match(html, /仅上传脱敏或已获授权的测试图纸/);
  assert.match(html, /property="og:image" content="http:\/\/localhost\/og.png"/i);
  assert.doesNotMatch(html, /老板待办|运行记录|仅开放给固定老板|INTERNAL TRIAL/);
  assert.doesNotMatch(html, /codex-preview|Your site is taking shape|react-loading-skeleton/i);
}

test("server-renders the standalone customer inquiry demo at the root path", async () => {
  const response = await render();
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);
  const html = await response.text();
  assertStandaloneDemo(html);
});

test("does not ship the deprecated root admin files", async () => {
  const appFiles = await readdir(new URL("../app", import.meta.url));
  assert.doesNotMatch(appFiles.join("\n"), /^(?:admin-console\.tsx|data\.ts)$/m);
});

test("server-renders the restored owner console login at /owner", async () => {
  const response = await render("/owner");
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.match(html, /<title>老板后台 \| 工厂询单 Agent<\/title>/i);
  assert.match(html, /询单 Agent 老板后台/);
  assert.match(html, /老板访问密码/);
  assert.doesNotMatch(html, /你正在模拟客户询盘/);
});

test("/usage is a compatibility entry into the same owner console", async () => {
  const response = await render("/usage");
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.match(html, /询单 Agent 老板后台/);
  assert.match(html, /老板访问密码/);
  assert.doesNotMatch(html, /进入用量后台/);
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
  assertStandaloneDemo(html);
});

test("derives the local Demo API from the browser host and configured port", async () => {
  const previous = process.env.FACTORY_DEMO_API_PORT;
  process.env.FACTORY_DEMO_API_PORT = "18010";
  try {
    const response = await render("/demo", "192.168.10.25:13010");
    const html = await response.text();
    assert.match(html, /http:\/\/192\.168\.10\.25:18010/);
    assert.doesNotMatch(html, /http:\/\/127\.0\.0\.1:18010/);
  } finally {
    if (previous === undefined) delete process.env.FACTORY_DEMO_API_PORT;
    else process.env.FACTORY_DEMO_API_PORT = previous;
  }
});
