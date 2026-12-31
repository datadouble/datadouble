/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The references of a size as tick boxes: what each does, why, and what it adds.

import assert from "node:assert/strict";
import { test } from "vitest";

import { clearedLines, describeChoice, describeFact, draftChoice, effectWords, followLines, referencesIn, withCleared, withFollow } from "./model.js";

const entry = (child, parent, setting, more = {}) => {
  const table = child.split(".").slice(0, -1).join(".");
  return { follow: `${parent} -> ${child}`, on_missing: `${child} -> ${parent}`, parent, child, table, setting, tie: null, reason: null, fact: null, rows: 0, bytes: 0, ...more };
};
const orders = entry("shop.orders.user_id", "shop.users", "follow", { tie: "part", reason: "A person places an order.", rows: 1200, bytes: 340_000 });
const log = entry("shop.audit_log.order_id", "shop.orders", "left_out", { tie: "record", rows: 1, bytes: 0 });
const approver = entry("shop.orders.approver_id", "shop.users", "fallback", { tie: "mention", rows: 74, bytes: 7482 });
const none = { follow: null, on_missing: null };

test("a followed reference says why and what it adds, and one left out what it would add", () => {
  const lines = followLines({ follow: [orders.follow], on_missing: {} }, [log, orders, approver], [orders.follow], []);
  assert.deepEqual(lines.map((line) => [line.label, line.on]), [["orders, by user_id", true], ["audit_log, by order_id", false]]);
  assert.deepEqual(lines[0].why, ["Part of users.", "A person places an order.", "Adds about 1,200 rows, 340 kB."]);
  assert.deepEqual(lines[1].why, ["A record about orders.", "Would add about 1 row."]);
});

test("a setting nobody estimated says nothing, and one that adds no rows says so", () => {
  assert.equal(effectWords({ ...orders, rows: null, bytes: null }), null);
  assert.equal(effectWords({ ...approver, rows: 0 }), "Copying those rows of users would add nothing.");
  assert.equal(effectWords({ ...log, rows: 5, bytes: null }), "Would add about 5 rows.");
});

test("a reference the session hasn't answered about still shows", () => {
  assert.deepEqual(followLines({ follow: ["a -> b.c"], on_missing: {} }, [], [], []), [{ edge: "a -> b.c", child: null, label: "a -> b.c", on: true, fixed: false, why: [] }]);
  assert.deepEqual(clearedLines({ follow: [], on_missing: { "b.c -> a": "drop" } }, [], []).map((line) => [line.on, line.fixed, line.why]), [[true, false, []]]);
});

test("turning a reference off keeps the others, and the first change copies those of the base size", () => {
  const items = entry("shop.items.order_id", "shop.orders", "follow");
  assert.deepEqual(withFollow({ follow: [orders.follow, items.follow], on_missing: {} }, [orders, items], [], orders.follow, false).follow, [items.follow]);
  assert.deepEqual(withFollow(none, [orders, items, log], [orders.follow, items.follow], items.follow, false).follow, [orders.follow]);
  assert.deepEqual(withFollow(none, [orders, log], [orders.follow], log.follow, true).follow, [log.follow, orders.follow].sort());
});

test("following a reference down drops its fallback, and turning one off leaves fallbacks alone", () => {
  const edges = { follow: [orders.follow], on_missing: { [log.on_missing]: "null", [approver.on_missing]: "null" } };
  assert.deepEqual(withFollow(edges, [orders, log], [], log.follow, true).on_missing, { [approver.on_missing]: "null" });
  assert.deepEqual(withFollow(edges, [orders, log], [], orders.follow, false).on_missing, edges.on_missing);
});

test("a fallback turned off can be turned on again, and one from elsewhere can't be changed here", () => {
  const edges = { follow: [], on_missing: { [approver.on_missing]: "drop" } };
  const off = withCleared(edges, approver.on_missing, false);
  assert.deepEqual(off.on_missing, {});
  assert.deepEqual(clearedLines(off, [], [approver.on_missing]).map((line) => [line.on, line.fixed]), [[false, false]]);
  assert.deepEqual(withCleared(off, approver.on_missing, true).on_missing, { [approver.on_missing]: "null" });
  const [elsewhere] = clearedLines(none, [approver], []);
  assert.deepEqual([elsewhere.on, elsewhere.fixed, elsewhere.child], [true, true, approver.child]);
  assert.deepEqual(elsewhere.why, ["Only names users.", "Copying those rows of users would add about 74 rows, 7.5 kB."]);
});

test("turning the last reference off says none, which isn't the same as not saying", () => {
  const last = withFollow({ follow: [orders.follow], on_missing: { [approver.on_missing]: "null" } }, [orders], [orders.follow], orders.follow, false);
  const edges = withCleared(last, approver.on_missing, false);
  assert.deepEqual(draftChoice({ extends: "", seeds: {}, ...edges }), { seeds: {}, follow: [], on_missing: {} });
  assert.deepEqual(draftChoice({ extends: "", seeds: {}, ...none }), { seeds: {} });
});

test("a size that follows more references than the session answers for keeps them all", () => {
  const many = Array.from({ length: 80 }, (_, at) => `s.a -> s.t${at}.a_id`);
  const answered = many.slice(0, 60).map((_, at) => entry(`s.t${at}.a_id`, "s.a", "follow"));
  assert.equal(withFollow(none, answered, many, many[0], false).follow.length, 79);
  assert.equal(followLines(none, answered, many, []).filter((line) => line.on).length, 80);
});

test("a reference turned off can be turned on again though the session no longer lists it", () => {
  const off = withFollow({ follow: [orders.follow], on_missing: null }, [orders], [orders.follow], orders.follow, false);
  assert.deepEqual(followLines(off, [], [], [orders.follow]).map((line) => [line.edge, line.on]), [[orders.follow, false]]);
  assert.deepEqual(withFollow(off, [], [], orders.follow, true).follow, [orders.follow]);
});

test("a size keeps its fallbacks when it is saved or described", () => {
  const on_missing = { [approver.on_missing]: "null" };
  assert.deepEqual(draftChoice({ extends: "", seeds: {}, follow: null, on_missing }), { seeds: {}, on_missing });
  assert.equal(describeChoice({ channel: "sizes", seeds: { a: "TRUE" }, on_missing }), "starts from 1 table, has a fallback for 1 reference");
});

test("a tie reads as what a row is to the other", () => {
  assert.equal(describeFact({ fact: "tie", parent: "shop.users.id", tie: "part", reason: "A person places it." }), "each row is part of shop.users.id: A person places it.");
  assert.equal(describeFact({ fact: "tie", parent: "shop.users.id", tie: "none" }), "it isn't a reference to shop.users.id");
});

test("a session has looked for references once every table it asked about is answered", () => {
  const asked = (seq, subject) => ({ seq, type: "inquiry.asked", subject, inquiry: "connections" });
  const ended = (seq, inquiry, outcome) => ({ seq, type: "inquiry.ended", inquiry, outcome });
  const looked = (...events) => referencesIn(events).looked;
  assert.equal(looked(asked(1, "s.a"), asked(2, "s.b"), ended(3, 1, "answered")), false);
  assert.equal(looked(asked(1, "s.a"), asked(2, "s.b"), ended(3, 1, "answered"), ended(4, 2, "answered")), true);
  // One that failed counts once another try at the same table is answered.
  assert.equal(looked(asked(1, "s.a"), ended(2, 1, "failed")), false);
  assert.equal(looked(asked(1, "s.a"), ended(2, 1, "failed"), asked(3, "s.a"), ended(4, 3, "answered")), true);
  assert.equal(looked({ seq: 1, type: "inquiry.asked", subject: "s.a", inquiry: "count" }, ended(2, 1, "answered")), false);
});
