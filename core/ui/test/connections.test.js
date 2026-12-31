/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// References between tables, worked out from the log, and policies for whole tables.

import assert from "node:assert/strict";
import { test } from "vitest";

import { createHash } from "node:crypto";
import { copyHint, describeChoice, neighbours, policyKey, policyOf, referencesIn, sha256, startsFrom, tablePolicy } from "./model.js";

const found = (seq, subject, fact) => ({ seq, type: "fact.observed", subject, fact: { fact: "reference", ...fact } });
const pairs = (events) => referencesIn(events).references.map((each) => `${each.child} > ${each.parent}${each.declared ? " declared" : ""}`);

test("a declared reference holds, and an inferred one when enough values match", () => {
  const events = [
    found(1, "shop.orders.customer_id", { parent: "shop.customers.id", declared: true, checked: 0, matched: 0 }),
    found(2, "shop.orders.vendor", { parent: "shop.vendors.id", checked: 100, matched: 95 }),
    found(3, "shop.orders.size", { parent: "shop.vendors.id", checked: 100, matched: 94 }),
    found(4, "shop.orders.none", { parent: "shop.vendors.id", checked: 0, matched: 0 }),
  ];
  assert.deepEqual(pairs(events), ["shop.orders.customer_id > shop.customers.id declared", "shop.orders.vendor > shop.vendors.id"]);
  assert.deepEqual(pairs([...events, { seq: 5, type: "fact.contradicted", fact: 2 }]), ["shop.orders.customer_id > shop.customers.id declared"]);
});

test("only a survey made with datadouble survey has looked for undeclared references", () => {
  const declared = found(2, "s.a.b_id", { parent: "s.b.id", declared: true, checked: 0, matched: 0 });
  const opened = (seq, mode) => ({ seq, type: "session.opened", mode });
  assert.equal(referencesIn([]).looked, false);
  assert.equal(referencesIn([opened(1, "refine"), declared]).looked, false);
  assert.equal(referencesIn([opened(1, "refine"), declared]).declared, true);
  // A person's decision, from the spec's virtual foreign keys, says nothing about the declared ones.
  const decided = [opened(1, "refine"), { seq: 2, type: "decision.proposed", subject: "s.a.b_id", choice: { channel: "relations", parent: "s.b.id" } }, { seq: 3, type: "decision.accepted", decision: 2 }];
  assert.deepEqual([referencesIn(decided).looked, referencesIn(decided).declared, referencesIn(decided).references.length], [false, false, 1]);
  assert.equal(referencesIn([opened(1, "survey"), declared, opened(3, "refine")]).looked, true);
});

test("a person's decision about a reference wins over what the survey found", () => {
  const events = [
    found(1, "s.a.b_id", { parent: "s.b.id", declared: true, checked: 0, matched: 0 }),
    { seq: 2, type: "decision.proposed", subject: "s.a.b_id", choice: { channel: "relations", parent: "s.c.id" } },
  ];
  assert.deepEqual(pairs(events), ["s.a.b_id > s.b.id declared"]);
  const accepted = [...events, { seq: 3, type: "decision.accepted", decision: 2 }];
  assert.deepEqual(pairs(accepted), ["s.a.b_id > s.c.id declared"]);
  assert.deepEqual(pairs([...accepted, { seq: 4, type: "decision.superseded", decision: 2 }]), ["s.a.b_id > s.b.id declared"]);
  const nothing = [events[0], { seq: 2, type: "decision.proposed", subject: "s.a.b_id", choice: { channel: "relations" } }, { seq: 3, type: "decision.accepted", decision: 2 }];
  assert.deepEqual(pairs(nothing), []);
});

test("a polymorphic column refers to each of its tables", () => {
  const parents = [{ parent: "s.b.id", when: "kind = 'B'" }, { parent: "s.c.id", when: "kind = 'C'" }];
  const events = [{ seq: 1, type: "decision.proposed", subject: "s.a.about_id", choice: { channel: "relations", parents } }, { seq: 2, type: "decision.accepted", decision: 1 }];
  assert.deepEqual(pairs(events), ["s.a.about_id > s.b.id declared", "s.a.about_id > s.c.id declared"]);
  const one = [{ ...events[0], choice: { channel: "relations", parent: "s.b.id", parents: [] } }, events[1]];
  assert.deepEqual(pairs(one), ["s.a.about_id > s.b.id declared"]);
  assert.equal(describeChoice({ channel: "relations", parents }), "refers to s.b.id when kind = 'B', or s.c.id when kind = 'C'");
});

test("a rename carries a table's references with it, on both sides", () => {
  const events = [found(1, "s.a.b_id", { parent: "s.b.id", declared: true, checked: 0, matched: 0 }), { seq: 2, type: "subject.renamed", subject: "s.people", old: "s.b" }, { seq: 3, type: "subject.renamed", subject: "s.z", old: "s.a" }];
  assert.deepEqual(pairs(events), ["s.z.b_id > s.people.id declared"]);
});

test("a table's neighbours are grouped by table, and the hint says what a copy brings along", () => {
  const { references } = referencesIn([
    found(1, "s.a.b_id", { parent: "s.b.id", declared: true, checked: 0, matched: 0 }),
    found(2, "s.a.b2_id", { parent: "s.b.id", declared: true, checked: 0, matched: 0 }),
    found(3, "s.c.a_id", { parent: "s.a.id", declared: true, checked: 0, matched: 0 }),
  ]);
  const { refersTo, referredBy } = neighbours(references, "s.a");
  assert.deepEqual(refersTo.map((each) => [each.table, each.links.length]), [["s.b", 2]]);
  assert.deepEqual(referredBy.map((each) => each.table), ["s.c"]);
  assert.equal(copyHint("s.a", refersTo), "Copying a row of a also copies the rows of b it refers to.");
  assert.equal(copyHint("s.b", []), null);
  const many = ["s.a", "s.b", "s.c", "s.d", "s.e", "s.f"].map((table) => ({ table, links: [] }));
  assert.match(copyHint("s.a", many), /rows of b, c, d and 2 more it refers to/);
});

test("a policy for a whole table has a name the session takes, and is found again by its selector", () => {
  const key = policyKey('Shop."Order Items With A Very Long Name That Goes On And On".x');
  assert.match(key, /^policy\/[a-z0-9][a-z0-9_-]{0,62}$/);
  assert.notEqual(policyKey("shop.a-b"), policyKey("shop.a_b"));
  assert.equal(policyKey("crm.public.lawyer"), `policy/table-crm-public-lawyer-${sha256("crm.public.lawyer").slice(0, 8)}`);
  const choice = tablePolicy("shop.vendors", "public_data", "Printed on the site");
  const policy = { key: "policy/x", status: "accepted", choice };
  assert.deepEqual(policyOf([policy], "shop.vendors"), { policy, method: "public_data" });
  assert.equal(policyOf([policy], "shop.vendor"), null);
  assert.equal(policyOf([{ ...policy, status: "superseded" }], "shop.vendors"), null);
  assert.equal(policyOf([{ ...policy, choice: { ...choice, selector: { ...choice.selector, verdicts: ["email"] } } }], "shop.vendors"), null);
  assert.equal(policyOf(null, "shop.vendors"), null);
});

test("a size starts from the tables whose condition picks some rows", () => {
  assert.deepEqual(startsFrom({ "*": "TRUE", a: "FALSE", b: "1=0", c: "id < 5" }), ["c"]);
});

test("the page's own SHA-256 agrees with Node's, at every length around a block", () => {
  for (const text of ["", "abc", "crm.public.lawyer", "é".repeat(40), ...[54, 55, 56, 57, 63, 64, 65, 119, 120, 200].map((n) => "x".repeat(n))]) {
    assert.equal(sha256(text), createHash("sha256").update(text, "utf8").digest("hex"));
  }
});
