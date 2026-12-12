/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the web view reads the survey: in which order, and as of what it showed.

import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError } from "../../src/datadouble/survey/ui/api.js";
import { decisionRequest, readAll, readDetails } from "../../src/datadouble/survey/ui/sync.js";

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

test("a decision is sent with the version of the details the person read", () => {
  const read = { key: "crm.a.email", version: 41 };
  assert.deepEqual(decisionRequest(read, { id: 40 }, "reject", "Not personal."), {
    path: "decisions/40/reject",
    body: { reasoning: "Not personal.", if_version: 41 },
  });
});
