import { test } from "node:test";
import assert from "node:assert/strict";
import { nextPollDelay } from "../src/polling.js";

const base = {
  visible: true,
  focused: false,
  lastFetchedAt: 1000,
  now: 11000,
  intervalMs: 15000,
  staleMs: 60000,
};

test("a hidden tab schedules no poll", () => {
  assert.equal(nextPollDelay({ ...base, visible: false }), null);
  assert.equal(nextPollDelay({ ...base, visible: false, focused: true, now: 100000 }), null);
});

test("the delay counts from the last fetch", () => {
  assert.equal(nextPollDelay(base), 5000);
});

test("a due poll is zero, never negative", () => {
  assert.equal(nextPollDelay({ ...base, now: 20000 }), 0);
  assert.equal(nextPollDelay({ ...base, now: 99000 }), 0);
});

test("focus refetches only when the data is stale", () => {
  assert.equal(nextPollDelay({ ...base, focused: true }), 5000);
  assert.equal(nextPollDelay({ ...base, focused: true, now: 61000 }), 0);
});
