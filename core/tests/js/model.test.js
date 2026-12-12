/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view's model: the tree, the toggles, the filters, and how fast they are.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as model from "../../src/datadouble/survey/ui/model.js";
import { HUMAN, SESSION, bigSurvey, summary } from "./fixtures.js";

const MARKS = { session: 5, pulled: 0 };

function labels(rows) {
  return rows.map((row) => (row.type === "more" ? `more ${row.shown}/${row.total}` : `${"  ".repeat(row.depth)}${row.label}`));
}

function rowsOf(tree, view = {}, open = [], shown = new Map(), marks = MARKS) {
  return model.visibleRows(tree, { ...model.DEFAULT_VIEW, ...view }, marks, new Set(open), shown);
}

test("a key's parts are split, quotes and all", () => {
  assert.deepEqual(model.splitParts("crm.contacts"), ["crm", "contacts"]);
  assert.deepEqual(model.splitParts('crm."order items".id'), ["crm", "order items", "id"]);
  assert.deepEqual(model.splitParts('"a.b"."say ""hi"""'), ["a.b", 'say "hi"']);
  assert.deepEqual(model.splitParts('"unclosed'), ["unclosed"]);
  assert.equal(model.quotePart("contacts"), "contacts");
  assert.equal(model.quotePart('say "hi"'), '"say ""hi"""');
});

function small() {
  return model.buildTree(
    [
      summary("code/web@abc", "code", null),
      summary("crm.contacts", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.contacts.email", "column", "crm.contacts", { decided: { handling: HUMAN } }),
      summary("crm.contacts.name", "column", "crm.contacts", { proposed: [7] }),
      summary("crm.leads.payload:$.phone", "path", "crm.leads.payload", { decided: { handling: SESSION } }),
      summary("crm.leads.payload:$.city", "path", "crm.leads.payload"),
      summary('sales."order items"', "table", null, { decided: { disposition: HUMAN }, stale: [9] }),
    ],
    2,
  );
}

test("the tree puts tables under databases, columns under tables and paths under columns", () => {
  const tree = small();
  const everything = [...tree.nodes.keys(), "group:other"].filter((id) => !id.startsWith("code/"));
  const rows = rowsOf(tree, {}, everything);
  assert.deepEqual(labels(rows), [
    "Sources, sizes, table patterns and code",
    "  code/web@abc",
    "crm",
    "  contacts",
    "    email",
    "    name",
    "  leads",
    "    payload",
    "      $.phone",
    "      $.city",
    "sales",
    "  order items",
  ]);
});

test("a schema level appears for three-part names", () => {
  const tree = model.buildTree([summary("db.public.users.id", "column", "db.public.users", { decided: { handling: HUMAN } })], 3);
  const rows = rowsOf(tree, {}, ["database:db", "schema:db.public", "db.public.users"]);
  assert.deepEqual(labels(rows), ["db", "  public", "    users", "      id"]);
  assert.deepEqual(
    rows.map((row) => row.node.level),
    ["database", "schema", "table", "column"],
  );
});

test("unresolved means a question has no answer yet", () => {
  const { nodes } = small();
  assert.deepEqual(nodes.get("crm.contacts").reasons, []);
  assert.deepEqual(nodes.get("crm.contacts.email").reasons, []);
  assert.deepEqual(nodes.get("crm.contacts.name").reasons, ["no handling", "proposed"]);
  // A table with no history of its own has no disposition yet.
  assert.deepEqual(nodes.get("crm.leads").reasons, ["no disposition"]);
  // A JSON column is answered through its paths.
  assert.deepEqual(nodes.get("crm.leads.payload").reasons, []);
  assert.deepEqual(nodes.get("crm.leads.payload:$.city").reasons, ["no handling"]);
  // A stale decision is unresolved, though it is accepted.
  assert.deepEqual(nodes.get('sales."order items"').reasons, ["stale"]);
  const question = model.buildTree([summary("size/qa", "size", null, { questions: [3] })], 2);
  assert.deepEqual(question.nodes.get("size/qa").reasons, ["open question"]);
});

test("a JSON path is answered by its column's handling", () => {
  const { nodes } = model.buildTree(
    [
      summary("crm.leads", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.leads.payload", "column", "crm.leads", { decided: { handling: HUMAN } }),
      summary("crm.leads.payload:$.city", "path", "crm.leads.payload"),
    ],
    2,
  );
  assert.deepEqual(nodes.get("crm.leads.payload").reasons, []);
  assert.deepEqual(nodes.get("crm.leads.payload:$.city").reasons, []);
});

test("the columns of an excluded or structure-only table need no handling", () => {
  function under(disposition) {
    const table = summary("crm.audit", "table", null, { decided: { disposition: HUMAN } });
    table.live[0].choice = { channel: "disposition", disposition };
    return model.buildTree(
      [table, summary("crm.audit.who", "column", "crm.audit"), summary("crm.audit.body:$.ip", "path", "crm.audit.body")],
      2,
    ).nodes;
  }
  for (const disposition of ["exclude", "structure_only"]) {
    const nodes = under(disposition);
    assert.deepEqual(nodes.get("crm.audit.who").reasons, [], disposition);
    assert.deepEqual(nodes.get("crm.audit.body:$.ip").reasons, [], disposition);
  }
  const kept = under("keep");
  assert.deepEqual(kept.get("crm.audit.who").reasons, ["no handling"]);
  assert.deepEqual(kept.get("crm.audit.body:$.ip").reasons, ["no handling"]);
});

test("a table a pattern covers takes the pattern's disposition", () => {
  const exclude = { pattern: "pattern/temp_*", glob: "temp_*", disposition: "exclude", decision: 4 };
  const structure = { pattern: "pattern/log_*", glob: "log_*", disposition: "structure_only", decision: 5 };
  const kept = summary("crm.temp_keep", "table", null, { decided: { disposition: HUMAN } });
  kept.live[0].choice = { channel: "disposition", disposition: "keep" };
  const own = summary("crm.log_own", "table", null, { decided: { disposition: HUMAN } });
  own.live[0].choice = { channel: "disposition", disposition: "exclude" };
  const { nodes } = model.buildTree(
    [
      summary("crm.temp_1.id", "column", "crm.temp_1"),
      kept,
      summary("crm.temp_keep.id", "column", "crm.temp_keep"),
      own,
      summary("crm.log_own.id", "column", "crm.log_own"),
      summary("crm.plain.id", "column", "crm.plain"),
    ],
    2,
    { "crm.temp_1": exclude, "crm.temp_keep": exclude, "crm.log_own": structure, "crm.gone": exclude },
  );
  // No disposition of its own, yet decided: no reason, and its columns need no handling.
  assert.deepEqual(nodes.get("crm.temp_1").reasons, []);
  assert.deepEqual(nodes.get("crm.temp_1.id").reasons, []);
  assert.equal(model.dispositionOf(nodes.get("crm.temp_1")), "exclude");
  // An exclude pattern beats a table's own keep, as a build applies them.
  assert.equal(model.dispositionOf(nodes.get("crm.temp_keep")), "exclude");
  assert.deepEqual(nodes.get("crm.temp_keep.id").reasons, []);
  // A table's own exclude beats a structure_only pattern.
  assert.equal(model.dispositionOf(nodes.get("crm.log_own")), "exclude");
  assert.deepEqual(nodes.get("crm.plain").reasons, ["no disposition"]);
  assert.equal(model.dispositionOf(nodes.get("crm.plain")), undefined);
  assert.equal(
    model.describeCoverage(exclude),
    "Excluded by the table pattern temp_* (pattern/temp_*, decision 4)",
  );
  assert.equal(
    model.describeCoverage(structure),
    "Copied without rows (structure_only) by the table pattern log_* (pattern/log_*, decision 5)",
  );
  assert.equal(model.describeCoverage(null), null);
  assert.equal(model.describeCoverage(undefined), null);
  assert.equal(model.touched([{ type: "decision.accepted", subject: "pattern/temp_*" }]).everything, true);
});

test("the judge pass's progress reads as one line", () => {
  const pass = { state: "running", tables: 12, judged: 3, failed: 0, columns: 140, columns_judged: 30, model: "judge-small", skipped: 0, errors: [] };
  assert.equal(model.describePass(null), null);
  assert.equal(model.describePass(undefined), null);
  assert.equal(model.describePass(pass), "Judge pass running with judge-small: 3 of 12 tables, 30 of 140 columns judged");
  assert.equal(model.describePass({ ...pass, state: "starting" }), "Judge pass starting");
  assert.equal(
    model.describePass({ ...pass, state: "done", judged: 11, failed: 1, model: null, errors: ["crm.orders: it failed"] }),
    "Judge pass done with no judge model, so only the detectors ran: 11 of 12 tables, 30 of 140 columns judged, 1 failed; latest error: crm.orders: it failed",
  );
  assert.equal(model.describePass({ ...pass, state: "stopped" }), "Judge pass stopped: 3 of 12 tables, 30 of 140 columns judged");
  assert.equal(
    model.describePass({ ...pass, state: "waiting for the judge" }),
    "Judge pass waiting for the judge model to come back: 3 of 12 tables, 30 of 140 columns judged",
  );
  assert.equal(
    model.describePass({ ...pass, state: "failed", errors: ["the pass failed"] }),
    "Judge pass failed, and tries again when the session restarts: 3 of 12 tables, 30 of 140 columns judged; latest error: the pass failed",
  );
  assert.equal(model.passMoving({ ...pass, state: "waiting for the judge" }), true);
  assert.equal(model.passMoving({ ...pass, state: "failed" }), false);
  assert.equal(model.passMoving(pass), true);
  assert.equal(model.passMoving({ ...pass, state: "starting" }), true);
  assert.equal(model.passMoving({ ...pass, state: "done" }), false);
  assert.equal(model.passMoving(null), false);
  assert.equal(model.passMoving(undefined), false);
});

test("a node counts the unresolved nodes below it", () => {
  const { root, nodes } = small();
  assert.equal(nodes.get("database:crm").below, 3);
  assert.equal(nodes.get("crm.leads").below, 1);
  assert.equal(nodes.get("database:sales").below, 1);
  assert.equal(root.below, 4);
});

test("closed nodes keep their children out of the rows", () => {
  const rows = rowsOf(small());
  assert.deepEqual(labels(rows), ["Sources, sizes, table patterns and code", "crm", "sales"]);
  assert.deepEqual(
    rows.map((row) => [row.expandable, row.open]),
    [
      [true, false],
      [true, false],
      [true, false],
    ],
  );
});

test("hiding a level lifts what is under it, named in full", () => {
  const tree = small();
  const rows = rowsOf(tree, { databases: false }, ["crm.contacts"]);
  assert.deepEqual(labels(rows), ["Sources, sizes, table patterns and code", "crm.contacts", "  email", "  name", "crm.leads", 'sales."order items"']);
  const columns = rowsOf(tree, { databases: false, tables: false });
  assert.deepEqual(labels(columns), [
    "Sources, sizes, table patterns and code",
    "crm.contacts.email",
    "crm.contacts.name",
    "crm.leads.payload",
  ]);
});

test("hiding columns hides their JSON paths too", () => {
  const rows = rowsOf(small(), { columns: false }, ["database:crm", "crm.leads"]);
  assert.deepEqual(labels(rows), ["Sources, sizes, table patterns and code", "crm", "  contacts", "  leads", "sales"]);
  assert.equal(rows[3].expandable, false);
});

test("unresolved only keeps unresolved nodes and what leads to them", () => {
  const tree = small();
  const rows = rowsOf(tree, { unresolved: true }, ["database:crm", "database:sales", "crm.contacts", "crm.leads", "crm.leads.payload"]);
  assert.deepEqual(labels(rows), ["crm", "  contacts", "    name", "  leads", "    payload", "      $.city", "sales", "  order items"]);
});

test("the filters find what no person reviewed, and what changed", () => {
  const tree = model.buildTree(
    [
      summary("crm.a", "table", null, { decided: { disposition: SESSION }, version: 3 }),
      summary("crm.b", "table", null, { decided: { disposition: HUMAN }, version: 8 }),
      summary("crm.c", "table", null, { decided: { disposition: { id: "unknown", kind: "unknown" } }, version: 12 }),
    ],
    2,
  );
  const open = ["database:crm"];
  assert.deepEqual(labels(rowsOf(tree, { filter: "unreviewed" }, open)), ["crm", "  a", "  c"]);
  assert.deepEqual(labels(rowsOf(tree, { filter: "session" }, open, new Map(), { session: 5, pulled: 0 })), ["crm", "  b", "  c"]);
  assert.deepEqual(labels(rowsOf(tree, { filter: "pull" }, open, new Map(), { session: 5, pulled: 10 })), ["crm", "  c"]);
  assert.deepEqual(labels(rowsOf(tree, { filter: "session" }, open, new Map(), { session: Infinity, pulled: 0 })), []);
});

test("a long list shows a page at a time", () => {
  const tree = model.buildTree(bigSurvey({ databases: 1, schemas: 1, tables: 1, columns: 250 }), 3);
  const open = ["database:db0", "schema:db0.schema0", "db0.schema0.table000"];
  const first = rowsOf(tree, {}, open);
  assert.equal(first.length, 3 + model.PAGE + 1);
  assert.deepEqual(labels(first.slice(-1)), ["more 100/250"]);
  const more = rowsOf(tree, {}, open, new Map([["db0.schema0.table000", 200]]));
  assert.equal(more.length, 3 + 200 + 1);
  const all = rowsOf(tree, {}, open, new Map([["db0.schema0.table000", 300]]));
  assert.equal(all.length, 3 + 250);
});

test("the view round-trips through the URL's hash", () => {
  assert.deepEqual(model.parseHash(""), model.DEFAULT_VIEW);
  assert.equal(model.formatHash(model.DEFAULT_VIEW), "");
  const view = { ...model.DEFAULT_VIEW, schemas: false, columns: false, unresolved: true, filter: "pull" };
  const hash = model.formatHash(view);
  assert.equal(hash, "#hide=schemas,columns&unresolved=1&filter=pull");
  assert.deepEqual(model.parseHash(hash), view);
  assert.equal(model.parseHash("#filter=nonsense").filter, "all");
});

test("choices, facts, evidence and actors read as words", () => {
  assert.equal(model.describeChoice({ channel: "disposition", disposition: "structure_only" }), "structure only");
  assert.equal(model.describeChoice({ channel: "handling", method: "fake", rule: { faker: "email" } }), "fake: email");
  assert.equal(model.describeChoice({ channel: "handling", method: "keep_real" }), "keep real");
  assert.equal(model.describeChoice({ channel: "handling", method: "fixed", rule: { fixed: "0.0.0.0" } }), 'fixed: "0.0.0.0"');
  assert.equal(model.describeChoice({ channel: "handling", method: "fixed", rule: { fixed: null } }), "fixed: null");
  assert.equal(
    model.describeChoice({ channel: "handling", method: "public_data", reason: "names of listed firms" }),
    "public data: names of listed firms",
  );
  assert.equal(model.describeChoice({ channel: "relations", parent: "crm.a.id" }), "references crm.a.id");
  assert.equal(model.describeChoice({ channel: "relations" }), "references nothing");
  assert.equal(model.describeChoice({ channel: "sizes", seeds: { "crm.a": "id < 10" }, extends: "qa" }), "1 seed, extends qa");
  assert.equal(model.describeChoice({ channel: "sizes" }), "0 seeds");
  assert.equal(model.describeChoice({ channel: "other" }), "other");
  const facts = [
    [{ fact: "count", rows: 4, condition: "x > 1", estimated: true }, "about 4 rows where x > 1"],
    [{ fact: "count", rows: 4 }, "4 rows"],
    [{ fact: "volume", rows: 3, bytes: 10 }, "3 rows, 10 bytes"],
    [{ fact: "volume" }, "volume unknown"],
    [{ fact: "structure", kind: "text", type: "varchar(20)", nullable: false }, "varchar(20) (text), not null"],
    [{ fact: "structure", kind: "text", type: "text", nullable: true }, "text (text), nullable"],
    [
      { fact: "shape", sampled: 10, nulls: 1, classes: { email: 9 }, signals: { email: 9 }, prose: 2 },
      "shape: 10 sampled; 1 null; classes: email 9; signals: email 9; 2 prose",
    ],
    [{ fact: "shape", sampled: 10, nulls: 10 }, "shape: 10 sampled; 10 null"],
    [{ fact: "distinct", sampled: 10, distinct: 3 }, "3 distinct of 10 sampled"],
    [{ fact: "verdict", kind: "email", confidence: 0.9, agreed: 3, calls: 3, model: "m" }, "verdict email, confidence 0.9 (3 of 3 calls, m)"],
    [{ fact: "label", kind: "name", checked: 5, hits: 2, max_score: 0.8, model: "m" }, "label name: 2 of 5, best score 0.8 (m)"],
    [{ fact: "example", kind: "email", example: "a@example.com", model: "m" }, "synthetic email example the judge wrote: a@example.com"],
    [{ fact: "reference", parent: "crm.a.id", checked: 5, matched: 5, declared: true }, "5 of 5 match crm.a.id (declared)"],
    [{ fact: "reference", parent: "crm.a.id", checked: 5, matched: 4 }, "4 of 5 match crm.a.id"],
    [{ fact: "code_use", code: "code/web@abc", path: "app.rb", line: 3, use: "read" }, "read in code/web@abc app.rb:3"],
    [{ fact: "code_use", code: "code/web@abc", path: "app.rb", use: "join" }, "join in code/web@abc app.rb"],
    [{ fact: "rule_trial", tried: 5, changed: 4, errors: { engine: 1 }, left: { email: 1 } }, "rule trial: changed 4 of 5; errors: engine 1; scan still finds: email 1"],
    [{ fact: "rule_trial", tried: 5, changed: 5 }, "rule trial: changed 5 of 5"],
    [{ fact: "new_kind", rows: 1 }, '{"fact":"new_kind","rows":1}'],
  ];
  for (const [fact, words] of facts) {
    assert.equal(model.describeFact(fact), words);
  }
  assert.equal(model.describeEvidence({ event: 4 }), "event 4");
  assert.equal(model.describeEvidence({ code: "code/web@abc", path: "a.rb", line: 2 }), "code/web@abc a.rb:2");
  assert.equal(model.describeEvidence({ code: "code/web@abc", path: "a.rb" }), "code/web@abc a.rb");
  assert.equal(model.describeEvidence({ scan: "email", found: 3 }), "scan email, 3 found");
  assert.equal(model.describeEvidence({ scan: "email" }), "scan email");
  assert.equal(model.describeActor(HUMAN), "ana@example.com");
  assert.equal(model.describeActor(SESSION), "session/survey (session)");
  assert.equal(model.describeActor({ id: "helper", kind: "agent", sponsor: "ana@example.com", model: "m" }), "helper (agent of ana@example.com)");
  assert.equal(model.shortTime("2026-12-11T10:05:30+00:00"), "2026-12-11 10:05");
  assert.equal(model.shortTime("not a time"), "not a time");
});

test("only an owner gets actions, and only where the survey allows them", () => {
  const proposed = { status: "proposed", stale: [], reviewed: false };
  assert.deepEqual(model.actionsFor(proposed, true), ["accept", "reject"]);
  assert.deepEqual(model.actionsFor(proposed, false), []);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [3], review: "reviewed" }, true), ["accept"]);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [], review: "unreviewed" }, true), ["accept"]);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [], review: "reviewed" }, true), []);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [], review: "adopted" }, true), ["confirm"]);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [3], review: "adopted" }, true), ["accept"]);
  assert.deepEqual(model.actionsFor({ status: "rejected", stale: [], review: null }, true), []);
});

test("a burst of events names the subjects to read again", () => {
  assert.deepEqual(model.touched([{ type: "decision.proposed", subject: "crm.a" }, { type: "question.asked" }]), { keys: ["crm.a"], everything: false });
  assert.equal(model.touched([{ type: "subject.renamed", subject: "crm.a" }]).everything, true);
  const many = Array.from({ length: 41 }, (_, n) => ({ type: "fact.observed", subject: `crm.t${n}` }));
  assert.equal(model.touched(many).everything, true);
  assert.equal(new Set(model.EVENT_TYPES).size, model.EVENT_TYPES.length);
});

test("a survey of 5,000 columns builds and shows fast", () => {
  const summaries = bigSurvey();
  assert.equal(summaries.filter((s) => s.kind === "column").length, 5000);
  let started = performance.now();
  const tree = model.buildTree(summaries, 3);
  const built = performance.now() - started;
  assert.equal(tree.root.below, 100);

  const timed = (view, open, shown = new Map()) => {
    const begun = performance.now();
    const rows = rowsOf(tree, view, open, shown);
    return [rows, performance.now() - begun];
  };
  const [closed, closedTime] = timed({}, []);
  assert.equal(closed.length, 2);
  // Every node open: each list still shows one page.
  const everything = [...tree.nodes.keys()];
  const [opened, openTime] = timed({}, everything);
  assert.ok(opened.length < 6000, `${opened.length} rows`);
  // Every column in one flat list: a page of it.
  const [flat, flatTime] = timed({ databases: false, schemas: false, tables: false }, []);
  assert.equal(flat.length, model.PAGE + 1);
  assert.deepEqual(labels(flat.slice(-1)), ["more 100/5000"]);
  const [unresolved, unresolvedTime] = timed({ databases: false, schemas: false, tables: false, unresolved: true }, []);
  assert.equal(unresolved.length, 100);
  assert.ok(unresolved.every((row) => row.type === "node" && row.node.unresolved));
  started = performance.now();
  for (let n = 0; n < 10; n += 1) {
    model.buildTree(summaries, 3);
  }
  const rebuild = (performance.now() - started) / 10;
  const times = { built, rebuild, closedTime, openTime, flatTime, unresolvedTime };
  for (const [name, time] of Object.entries(times)) {
    assert.ok(time < 500, `${name} took ${time} ms`);
  }
  console.log(`5,000 columns: ${JSON.stringify(Object.fromEntries(Object.entries(times).map(([k, v]) => [k, Math.round(v * 10) / 10])))} ms`);
});

test("a failed stream stops for good once the sign-in has ended", () => {
  assert.equal(model.afterStreamError("unauthorized", false), "signed-out");
  assert.equal(model.afterStreamError("unauthorized", true), "signed-out");
  assert.equal(model.afterStreamError("ok", true), "stop");
  assert.equal(model.afterStreamError("unreachable", true), "stop");
  assert.equal(model.afterStreamError("ok", false), "reconnect");
  assert.equal(model.afterStreamError("unreachable", false), "reconnect");
  assert.deepEqual([0, 1, 4, 5, 9].map(model.retryDelay), [1000, 2000, 16000, 30000, 30000]);
});
