/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the web view reads the survey: in which order, and as of what it showed.

import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError } from "../../src/datadouble/survey/ui/api.js";
import { decisionRequest, optional, readAll, readDetails, runSteps } from "../../src/datadouble/survey/ui/sync.js";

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

test("an endpoint the session doesn't serve reads as null", async () => {
  const { get } = server({
    hooks: [{ hook: "hooks/mask.sql" }],
    code: new ApiError(404, { error: "not_found" }),
    assistant: new ApiError(405, { error: "method_not_allowed" }),
    budget: new ApiError(500, { error: "internal" }),
    access: new ApiError(401, { error: "unauthorized" }),
  });
  assert.deepEqual(await optional(get, "hooks"), [{ hook: "hooks/mask.sql" }]);
  assert.equal(await optional(get, "code"), null);
  assert.equal(await optional(get, "assistant"), null);
  await assert.rejects(optional(get, "budget"), (error) => error.status === 500);
  await assert.rejects(optional(get, "access"), (error) => error.status === 401);
  const broken = async () => {
    throw new TypeError("network down");
  };
  await assert.rejects(optional(broken, "hooks"), TypeError);
});

/** A fake `post` that answers each request in turn from `answers`, and logs each with whether another was in flight. */
function poster(answers) {
  const log = [];
  let inFlight = 0;
  const post = async (path, body) => {
    inFlight += 1;
    log.push({ path, body, overlapping: inFlight > 1 });
    await new Promise((resolve) => setTimeout(resolve, 1));
    inFlight -= 1;
    const answer = answers[log.length - 1];
    if (answer instanceof Error) {
      throw answer;
    }
    return answer;
  };
  return { post, log };
}

test("a plan's steps run one after another, each with the version the last write left", async () => {
  const steps = [
    { path: "subjects/crm.contacts.email/propose", body: { reasoning: "An email." }, version_of: "crm.contacts.email" },
    { path: "subjects/crm.contacts.email/accept", body: {}, version_of: "crm.contacts.email" },
    { path: "subjects/crm.contacts.name/propose", body: {}, version_of: "crm.contacts.name" },
    { path: "sizes", body: { name: "qa" }, version_of: null },
    { path: "patterns", body: { glob: "audit_*" } },
  ];
  const { post, log } = poster([{ version: 42 }, { version: 43 }, {}, { version: 91 }, { version: 92 }]);
  const versions = new Map([["crm.contacts.email", 41], ["crm.contacts.name", 7]]);
  const heard = [];
  const ran = await runSteps(post, steps, versions, 90, (index, outcome) => heard.push([index, outcome]));
  assert.equal(ran, true);
  assert.deepEqual(
    log.map((entry) => [entry.path, entry.body.if_version, entry.overlapping]),
    [
      ["subjects/crm.contacts.email/propose", 41, false],
      ["subjects/crm.contacts.email/accept", 42, false],
      ["subjects/crm.contacts.name/propose", 7, false],
      ["sizes", 90, false],
      ["patterns", 91, false],
    ],
  );
  assert.deepEqual(log[0].body, { reasoning: "An email.", if_version: 41 });
  assert.deepEqual(heard, [
    [0, { ok: true, answer: { version: 42 } }],
    [1, { ok: true, answer: { version: 43 } }],
    [2, { ok: true, answer: {} }],
    [3, { ok: true, answer: { version: 91 } }],
    [4, { ok: true, answer: { version: 92 } }],
  ]);
  // The caller's map is left as it was.
  assert.equal(versions.get("crm.contacts.email"), 41);
});

test("an answer without a version leaves the version as it was", async () => {
  const steps = [
    { path: "subjects/crm.a/propose", body: {}, version_of: "crm.a" },
    { path: "subjects/crm.a/accept", body: {}, version_of: "crm.a" },
    { path: "sizes", body: {}, version_of: null },
    { path: "sizes", body: {}, version_of: null },
  ];
  const { post, log } = poster([{ version: "9" }, null, null, {}]);
  assert.equal(await runSteps(post, steps, new Map([["crm.a", 5]]), 30, () => {}), true);
  assert.deepEqual(
    log.map((entry) => entry.body.if_version),
    [5, 5, 30, 30],
  );
});

test("the first failing step stops the plan", async () => {
  const refused = new ApiError(409, { error: "stale_version" });
  const steps = [
    { path: "subjects/crm.a/propose", body: {}, version_of: "crm.a" },
    { path: "subjects/crm.a/accept", body: {}, version_of: "crm.a" },
    { path: "subjects/crm.b/propose", body: {}, version_of: "crm.b" },
  ];
  const { post, log } = poster([{ version: 6 }, refused, { version: 1 }]);
  const heard = [];
  const ran = await runSteps(post, steps, new Map(), 30, (index, outcome) => heard.push([index, outcome]));
  assert.equal(ran, false);
  assert.equal(log.length, 2);
  assert.deepEqual(heard, [
    [0, { ok: true, answer: { version: 6 } }],
    [1, { ok: false, error: refused }],
  ]);
  assert.equal(await runSteps(post, [], new Map(), 30, () => assert.fail("no steps, no outcomes")), true);
});
