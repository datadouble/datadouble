/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The Access page's form for an agent's grant, and how a grant reads.

import assert from "node:assert/strict";
import { test } from "vitest";

import { ROW_HOURS, agentGrant, describeAgentGrant, mayGrant, withinHint } from "../src/model/grants.ts";

const NOW = new Date("2026-12-01T10:00:00Z");
const EMPTY = { agent: "mapper", accept: "", lock: false, within: "", hours: 0, allowed: false };

test("the form needs an agent and something to give it, and a ticked box for real rows", () => {
  assert.equal(mayGrant(EMPTY), false);
  assert.equal(mayGrant({ ...EMPTY, accept: " , " }), false);
  assert.equal(mayGrant({ ...EMPTY, lock: true }), true);
  assert.equal(mayGrant({ ...EMPTY, lock: true, agent: " " }), false);
  assert.equal(mayGrant({ ...EMPTY, hours: 1 }), false);
  assert.equal(mayGrant({ ...EMPTY, lock: true, hours: 1 }), false);
  assert.equal(mayGrant({ ...EMPTY, hours: 1, allowed: true }), true);
});

test("a grant of real rows says until when, and one without them says nothing of it", () => {
  assert.deepEqual(agentGrant({ ...EMPTY, agent: " mapper ", hours: 8, within: "crm.leads, crm.notes" }, NOW), {
    agent: "mapper",
    accept: [],
    lock: false,
    rows_until: "2026-12-01T18:00:00.000Z",
    within: ["crm.leads", "crm.notes"],
  });
  assert.deepEqual(agentGrant({ ...EMPTY, accept: "relations, time" }, NOW), { agent: "mapper", accept: ["relations", "time"], lock: false });
});

test("the choices stay under the session's limit of 7 days", () => {
  assert.ok(ROW_HOURS.every(({ value }) => value < 7 * 24));
});

test("an empty Within is said to mean every table when real rows are given", () => {
  assert.match(withinHint(1), /real rows of every table/);
  assert.doesNotMatch(withinHint(0), /real rows/);
});

test("a grant reads as what it gives now", () => {
  const grant = { id: 1, agent: "mapper", accept: [], lock: false, within: [] };
  assert.equal(describeAgentGrant({ ...grant, rows_until: null }, NOW), "Nothing");
  assert.equal(describeAgentGrant({ ...grant, accept: ["time"], lock: true }, NOW), "Accept time; lock");
  assert.match(describeAgentGrant({ ...grant, rows_until: "2026-12-01T11:00:00Z" }, NOW), /^Read real rows until /);
  assert.match(describeAgentGrant({ ...grant, rows_until: "2026-12-01T09:00:00Z" }, NOW), /no more/);
});
