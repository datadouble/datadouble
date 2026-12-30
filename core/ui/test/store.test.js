/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// What the store does when the session refuses, fails or answers late.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test, vi } from "vitest";

import { summary } from "./fixtures.js";

const KEY = "crm.a.b";
const SURVEY = { pipeline: "crm", seq: 9, version: 1, table_parts: 2, session: null, claims: [], sources: [] };
const HUMAN = { id: "ana", kind: "human" };

let answers;
let sent;
let Store;
let actions;

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => "" });

beforeEach(async () => {
  sent = [];
  answers = new Map();
  vi.stubGlobal("location", { hash: "", pathname: "/", search: "" });
  vi.stubGlobal("history", { replaceState: () => undefined });
  vi.stubGlobal("fetch", async (path, options) => {
    const method = options?.method ?? "GET";
    sent.push([method, path, options?.body === undefined ? undefined : JSON.parse(options.body)]);
    const answer = answers.get(`${method} ${path}`);
    return typeof answer === "function" ? answer() : answer ?? reply(404, { error: "not_found", message: "none" });
  });
  ({ Store } = await import("../src/session/store.ts"));
  actions = await import("../src/session/actions.ts");
  answers.set("GET survey", reply(200, SURVEY));
  answers.set("GET changes", reply(200, { changes: [] }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function subject(extra = {}) {
  const found = summary(KEY, "column", "crm.a", { decided: { handling: HUMAN } });
  return { ...found, facts: [], decisions: [], questions: [], events: [], ...extra };
}

async function ready() {
  const store = new Store();
  answers.set(`GET subjects/${KEY}`, reply(200, subject()));
  await store.refresh([KEY]);
  return store;
}

test("a write the session took is saved, even when the page can't read what followed", async () => {
  const store = await ready();
  answers.set("POST changes", reply(200, { event: { seq: 12, subject: KEY } }));
  answers.set(`GET subjects/${KEY}`, reply(500, null));
  vi.useFakeTimers();
  assert.equal(await store.write("changes", { subject: KEY }, KEY, "Saved it"), true);
  assert.equal(store.notice.tone, "warn");
  assert.match(store.notice.text, /^The session took it/);
  store.signedOut = "over"; // stops the retries
});

test("a refused write says so", async () => {
  const store = await ready();
  answers.set("POST changes", reply(422, { error: "refused", message: "no" }));
  assert.equal(await store.write("changes", { subject: KEY }, KEY, "Saved it"), false);
  assert.equal(store.notice.tone, "error");
});

test("public data is agreed with again for the reason it gives, and a lock holds one decision", async () => {
  const store = await ready();
  const id = store.summaryOf(KEY).current.handling;
  const decision = { id, choice: { channel: "handling", method: "public_data" } };
  const node = { key: KEY, name: "b", level: "column" };
  answers.set(`POST decisions/${id}/accept`, reply(200, { event: { seq: 14, subject: KEY } }));
  answers.set(`GET subjects/${KEY}`, reply(200, subject({ decisions: [{ ...decision, reasoning: "It is on the site" }] })));
  assert.equal(await actions.settle(store, node, decision, "accept", "b: confirmed", true), true);
  assert.equal(sent.findLast(([method]) => method === "POST")[2].reasoning, "It is on the site");
  answers.set("POST locks", reply(200, { event: { seq: 15, subject: KEY } }));
  store.tree = { nodes: new Map([[KEY, { summary: store.summaryOf(KEY) }]]) };
  assert.equal(await actions.lock(store, KEY, "settled"), true);
  const [, , body] = sent.findLast(([, path]) => path === "locks");
  assert.deepEqual([body.decision, "subject" in body], [id, false]);
});

test("only a source that can't be reached shows as down", async () => {
  const { ApiError } = await import("../src/api/client.ts");
  const store = await ready();
  store.sourceAnswered(new ApiError(503, { error: "no_source" }));
  assert.equal(store.sourceDown, false);
  store.sourceAnswered(new ApiError(503, { error: "source_unreachable" }));
  assert.equal(store.sourceDown, true);
  store.sourceAnswered();
  assert.equal(store.sourceDown, false);
});

test("an address with an old name opens the renamed column, and asks the session for no name it doesn't know", async () => {
  answers.set("GET subjects", reply(200, { subjects: [summary(KEY, "column", "crm.a")], covered: {} }));
  answers.set("GET events?since=0", reply(200, { events: [{ seq: 3, type: "subject.renamed", old: "crm.old", subject: "crm.a" }] }));
  answers.set("GET events?since=3", reply(200, { events: [] }));
  for (const [named, opened] of [["crm.old.b", KEY], ["crm.never", "crm.never"]]) {
    const store = new Store();
    store.view = { ...store.view, subject: named };
    await store.loadAll();
    assert.equal(store.view.subject, opened);
  }
  assert.deepEqual(sent.filter(([, path]) => path.startsWith("subjects/")), []);
});

test("a burst counts once when an estimate reads any of it, and not at all otherwise", async () => {
  const store = await ready();
  const live = (channel) => subject({ live: [{ id: 1, channel, status: "accepted", choice: { channel }, by: HUMAN, at: "", review: null, stale: false }] });
  answers.set(`GET subjects/${KEY}`, reply(200, live("handling")));
  await store.apply([{ seq: 10, type: "decision.proposed", subject: KEY, choice: { channel: "handling" } }]);
  await store.apply([{ seq: 11, type: "decision.accepted", subject: KEY, decision: 10 }]);
  assert.equal(store.counts, 0);
  answers.set(`GET subjects/${KEY}`, reply(200, live("relations")));
  await store.apply([{ seq: 12, type: "decision.accepted", subject: KEY, decision: 9 }, { seq: 13, type: "fact.observed", subject: KEY, fact: { fact: "shape" } }]);
  assert.equal(store.counts, 1);
  // The decision is gone once it is superseded, and it was about a reference.
  answers.set(`GET subjects/${KEY}`, reply(200, live("handling")));
  await store.apply([{ seq: 14, type: "decision.superseded", subject: KEY, decision: 9 }]);
  assert.equal(store.counts, 2);
});
