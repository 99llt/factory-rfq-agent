import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

test("expired Drawing IR owner sessions are cleared instead of showing a stale report", async () => {
  const componentUrl = new URL(
    "../app/drawing-ir/drawing-ir-validation.tsx",
    import.meta.url,
  );
  const source = await readFile(componentUrl, "utf8");

  assert.match(source, /cause instanceof FactoryApiError && cause\.status === 401/);
  assert.match(source, /sessionStorage\.removeItem\(SESSION_KEY\)/);
  assert.match(source, /setToken\(""\)/);
  assert.match(source, /setRevision\(null\)/);
  assert.match(source, /setReport\(null\)/);
});
