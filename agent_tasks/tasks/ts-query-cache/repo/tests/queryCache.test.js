import test from "node:test";
import assert from "node:assert/strict";
import { QueryCache } from "../dist/queryCache.js";

test("older response cannot overwrite a newer value", () => {
  const c = new QueryCache();
  c.set("users:1", "v1", 1);
  c.set("users:1", "v2", 2);
  c.set("users:1", "stale", 1);
  assert.equal(c.get("users:1"), "v2");
});

test("invalidate removes the key and its prefix family", () => {
  const c = new QueryCache();
  c.set("users:1", "a");
  c.set("users:2", "b");
  c.set("invoices:1", "c");
  c.invalidate("users");
  assert.equal(c.get("users:1"), undefined);
  assert.equal(c.get("users:2"), undefined);
  assert.equal(c.get("invoices:1"), "c");
});

test("same-version write replaces the value", () => {
  const c = new QueryCache();
  c.set("k", "a", 1);
  c.set("k", "b", 1);
  assert.equal(c.get("k"), "b");
});
