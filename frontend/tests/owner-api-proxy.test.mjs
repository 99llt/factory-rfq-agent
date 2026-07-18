import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../app/owner-api/[...path]/route.ts", import.meta.url), "utf8");

test("public owner proxy exposes only the trial console surface", () => {
  assert.match(source, /api\/v1\/owner-sessions/);
  assert.match(source, /api\/v1\/trial\//);
  assert.match(source, /api\/v1\/owner\/model-usage/);
  assert.doesNotMatch(source, /api\/v1\/knowledge/);
  assert.doesNotMatch(source, /api\/v1\/inquiries/);
});

test("public owner proxy keeps upstream credentials on the server", () => {
  assert.match(source, /FACTORY_OWNER_UPSTREAM_TOKEN/);
  assert.match(source, /FACTORY_OWNER_UPSTREAM_PASSWORD/);
  assert.match(source, /X-Factory-Owner-Gateway/);
  assert.doesNotMatch(source, /NEXT_PUBLIC_FACTORY_OWNER/);
});
