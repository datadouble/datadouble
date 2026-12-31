/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the web view reads the survey: in which order, and as of what it showed.

import assert from "node:assert/strict";
import { test } from "vitest";

import { ApiError } from "../src/api/client.ts";
import { optional, readAll, readDetails, readLog, summaryOf } from "../src/api/read.ts";

/** A fake `get` that answers from `answers` by path, one request at a time, and logs each. */
function server(answers) {
  const log = [];
  let inFlight = 0;
  const get = async (path) => {
    inFlight += 1;
    log.push({ path, overlapping: inFlight > 1 });
    await new Promise((resolve) => setTimeout(resolve, 1));
    inFlight -= 1;
    const answer = answers[path];
    if (answer instanceof ApiError) {
      throw answer;
    }
    return answer;
  };
  return { get, log };
}

test("the survey is read before the subjects, never alongside them", async () => {
  const covered = { "crm.a": { pattern: "pattern/crm.*", glob: "crm.*", disposition: "exclude", decision: 3 } };
  const { get, log } = server({ survey: { seq: 7 }, subjects: { subjects: [{ key: "crm.a" }], covered } });
  const found = await readAll(get);
  assert.deepEqual(found, { survey: { seq: 7 }, subjects: [{ key: "crm.a" }], covered });
  assert.deepEqual(log, [
    { path: "survey", overlapping: false },
    { path: "subjects", overlapping: false },
  ]);
});

test("open details are read again, following a rename and dropping what has gone", async () => {
  const { get } = server({
    "subjects/crm.a": { key: "crm.a", version: 9 },
    "subjects/crm.old": { key: "crm.new", version: 12 },
    "subjects/crm.gone": new ApiError(404, { error: "not_found", message: "no history" }),
  });
  const found = await readDetails(get, new Set(["crm.a", "crm.old", "crm.gone"]));
  assert.deepEqual(found, [
    ["crm.a", { key: "crm.a", version: 9 }],
    ["crm.old", { key: "crm.new", version: 12 }],
    ["crm.gone", null],
  ]);
  const { get: refusing } = server({ "subjects/crm.a": new ApiError(401, { error: "unauthorized" }) });
  await assert.rejects(readDetails(refusing, ["crm.a"]), (error) => error.status === 401);
});

test("an endpoint the session doesn't serve reads as null", async () => {
  const { get } = server({
    hooks: [{ hook: "hooks/mask.sql" }],
    policies: new ApiError(404, { error: "not_found" }),
    assistant: new ApiError(405, { error: "method_not_allowed" }),
    budget: new ApiError(500, { error: "internal" }),
    access: new ApiError(401, { error: "unauthorized" }),
  });
  assert.deepEqual(await optional(get, "hooks"), [{ hook: "hooks/mask.sql" }]);
  assert.equal(await optional(get, "policies"), null);
  assert.equal(await optional(get, "assistant"), null);
  await assert.rejects(optional(get, "budget"), (error) => error.status === 500);
  await assert.rejects(optional(get, "access"), (error) => error.status === 401);
  const broken = async () => {
    throw new TypeError("network down");
  };
  await assert.rejects(optional(broken, "hooks"), TypeError);
});

test("the log is read page by page, until a page brings nothing new", async () => {
  const { get, log } = server({
    "events?since=0": { events: [{ seq: 1 }, { seq: 2 }] },
    "events?since=2": { events: [{ seq: 5 }] },
    "events?since=5": { events: [] },
  });
  assert.deepEqual(await readLog(get), [{ seq: 1 }, { seq: 2 }, { seq: 5 }]);
  assert.equal(log.length, 3);
  // A page that repeats itself ends the reading too.
  const { get: stuck } = server({ "events?since=5": { events: [{ seq: 5 }] } });
  assert.deepEqual(await readLog(stuck, 5), []);
});

test("a subject's summary counts only what is still open in its details", () => {
  const detail = {
    key: "crm.a", version: 4, events: [], facts: [], decisions: [], claim: null,
    questions: [{ id: 1, status: "answered", choices: [{}, {}, {}] }, { id: 2, status: "open", choices: [{}, {}] }, { id: 3, status: "open" }],
    inquiries: [{ id: 7, status: "running" }, { id: 8, status: "ended" }],
  };
  assert.deepEqual(summaryOf(detail), { key: "crm.a", version: 4, questions: [2, 3], choosing: 2, inquiries: [7] });
});
