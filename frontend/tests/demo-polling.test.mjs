import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

async function loadDemoPolling() {
  const moduleUrl = new URL("../app/demo/demo-polling.ts", import.meta.url);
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

function snapshot(processingStatus, messages = []) {
  return {
    sessionId: "session-1",
    expiresAt: "2026-07-17T08:00:00+08:00",
    messageLimit: 30,
    messages,
    closed: false,
    linkedConversationId: "conversation-1",
    linkedMessageId: "message-1",
    linkedInquiryId: "inquiry-1",
    processingStatus,
  };
}

test("pending demo inquiry keeps polling until the agent reply is available", async () => {
  const { pollPendingDemoSession } = await loadDemoPolling();
  const replies = [
    snapshot("running"),
    snapshot("completed", [{ id: "agent-1", sender: "agent", body: "请补充零件用途。" }]),
  ];
  const observed = [];
  let calls = 0;

  await pollPendingDemoSession({
    gateway: {
      async loadSession() {
        calls += 1;
        return replies.shift();
      },
    },
    token: "demo-token",
    signal: new AbortController().signal,
    wait: async () => {},
    onSnapshot(next) { observed.push(next); },
  });

  assert.equal(calls, 2);
  assert.deepEqual(observed.map((item) => item.processingStatus), ["running", "completed"]);
  assert.equal(observed.at(-1).messages.at(-1).sender, "agent");
});

test("cancelled polling never applies a late response", async () => {
  const { pollPendingDemoSession } = await loadDemoPolling();
  const controller = new AbortController();
  const observed = [];
  let calls = 0;

  await pollPendingDemoSession({
    gateway: {
      async loadSession() {
        calls += 1;
        return snapshot("completed");
      },
    },
    token: "demo-token",
    signal: controller.signal,
    wait: async () => { controller.abort(); },
    onSnapshot(next) { observed.push(next); },
  });

  assert.equal(calls, 0);
  assert.deepEqual(observed, []);
});

test("drawing analysis polling waits through queued and running states", async () => {
  const { pollDemoDrawingAnalysis } = await loadDemoPolling();
  const replies = [
    { id: "analysis-1", status: "running", summary: null },
    { id: "analysis-1", status: "succeeded", summary: { technicalStatus: "verified", facts: [], issues: [] } },
  ];
  const observed = [];

  const completed = await pollDemoDrawingAnalysis({
    gateway: {
      async loadDrawingAnalysis() { return replies.shift(); },
    },
    token: "demo-token",
    analysis: { id: "analysis-1", status: "queued", summary: null },
    wait: async () => {},
    onUpdate(next) { observed.push(next.status); },
  });

  assert.deepEqual(observed, ["running", "succeeded"]);
  assert.equal(completed.status, "succeeded");
});

test("drawing analysis polling fails immediately on a permanent client error", async () => {
  const { pollDemoDrawingAnalysis } = await loadDemoPolling();
  let calls = 0;
  const expired = Object.assign(new Error("演示会话已失效"), { status: 401 });

  await assert.rejects(
    pollDemoDrawingAnalysis({
      gateway: {
        async loadDrawingAnalysis() {
          calls += 1;
          throw expired;
        },
      },
      token: "expired-token",
      analysis: { id: "analysis-1", status: "queued", summary: null },
      wait: async () => {},
    }),
    expired,
  );

  assert.equal(calls, 1);
});

test("inquiry polling fails immediately on a permanent client error", async () => {
  const { pollPendingDemoSession } = await loadDemoPolling();
  let calls = 0;
  const invalid = Object.assign(new Error("请求无效"), { status: 422 });

  await assert.rejects(
    pollPendingDemoSession({
      gateway: {
        async loadSession() {
          calls += 1;
          throw invalid;
        },
      },
      token: "demo-token",
      signal: new AbortController().signal,
      wait: async () => {},
      onSnapshot() {},
    }),
    invalid,
  );

  assert.equal(calls, 1);
});
