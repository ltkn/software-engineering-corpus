import test from "node:test";
import assert from "node:assert/strict";
import { QueryCache } from "../dist/queryCache.js";

test("snapshot is a copy", () => {
  const c = new QueryCache();
  c.set("a", 1);
  const s = c.snapshot();
  s[0].value = 99;
  assert.equal(c.get("a"), 1);
});
