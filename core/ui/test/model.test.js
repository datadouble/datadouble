/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view's model: the tree and its statuses, the view and its filters,
// the words the page shows, the handling form, sizes, patterns, the preview,
// and how fast the tree is with thousands of columns.

import assert from "node:assert/strict";
import { test } from "vitest";

import * as model from "./model.js";
import { AGENT, HUMAN, SESSION, bigSurvey, summary } from "./fixtures.js";

const MARKS = { session: 5, pulled: 0 };
const ALL = model.STATUSES.map((status) => status.id);

function labels(rows) {
  return rows.map((row) => (row.type === "more" ? `more ${row.shown}/${row.total}` : `${"  ".repeat(row.depth)}${row.label}`));
}

function rowsOf(tree, view = {}, open = [], shown = new Map(), marks = MARKS) {
  return model.visibleRows(tree, { ...model.DEFAULT_VIEW, ...view }, marks, new Set(open), shown);
}

const FAKE_NAME = { channel: "handling", method: "fake", rule: { faker: "name" } };

/**
 * A two-part survey with a subject of every status:
 *
 * - crm.contacts: kept by a person; email handled, name proposed, phone with nothing
 * - crm.leads: no history of its own; a JSON column with one path handled by the session
 * - shop.orders: stale, with a column that has an open question
 * - shop.audit: excluded, with a column nobody handled
 * - shop.customers: adopted from the starting spec
 * - size/qa: outside the tree
 */
function small() {
  const audit = summary("shop.audit", "table", null, { decided: { disposition: HUMAN }, choices: { disposition: { channel: "disposition", disposition: "exclude" } } });
  return model.buildTree(
    [
      summary("crm.contacts", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.contacts.email", "column", "crm.contacts", { decided: { handling: HUMAN } }),
      summary("crm.contacts.name", "column", "crm.contacts", { proposals: [FAKE_NAME] }),
      summary("crm.contacts.phone", "column", "crm.contacts"),
      summary("crm.leads.payload:$.phone", "path", "crm.leads.payload", { decided: { handling: SESSION } }),
      summary("crm.leads.payload:$.city", "path", "crm.leads.payload"),
      summary("shop.orders", "table", null, { decided: { disposition: HUMAN }, stale: [9] }),
      summary("shop.orders.note", "column", "shop.orders", { decided: { handling: HUMAN }, questions: [3] }),
      audit,
      summary("shop.audit.who", "column", "shop.audit"),
      summary("shop.customers", "table", null, { decided: { disposition: HUMAN }, adopted: true }),
      summary("size/qa", "size", null),
    ],
    2,
  );
}

// Subject keys

test("a key's parts are split, quotes and all", () => {
  assert.deepEqual(model.splitParts("crm.contacts"), ["crm", "contacts"]);
  assert.deepEqual(model.splitParts('crm."order items".id'), ["crm", "order items", "id"]);
  assert.deepEqual(model.splitParts('"a.b"."say ""hi"""'), ["a.b", 'say "hi"']);
  assert.deepEqual(model.splitParts('"unclosed'), ["unclosed"]);
  assert.deepEqual(model.splitParts("crm"), ["crm"]);
});

test("a part is quoted only when it must be", () => {
  assert.equal(model.quotePart("contacts"), "contacts");
  assert.equal(model.quotePart("order_items$2"), "order_items$2");
  assert.equal(model.quotePart("order items"), '"order items"');
  assert.equal(model.quotePart("a.b"), '"a.b"');
  assert.equal(model.quotePart('say "hi"'), '"say ""hi"""');
  for (const parts of [["crm", "order items", "id"], ["a.b", 'say "hi"']]) {
    assert.deepEqual(model.splitParts(parts.map(model.quotePart).join(".")), parts);
  }
});

test("a size, pattern or code key's name drops its prefix", () => {
  assert.equal(model.nameOf("size/qa"), "qa");
  assert.equal(model.nameOf("pattern/audit_*"), "audit_*");
  assert.equal(model.nameOf("code/web@abc/x"), "web@abc/x");
  assert.equal(model.nameOf("plain"), "plain");
});

// Name filters and scoped roles

test("a plain name filter matches any key that holds it, in any case", () => {
  assert.equal(model.nameMatches("", "crm.contacts"), true);
  assert.equal(model.nameMatches("  ", "crm.contacts"), true);
  assert.equal(model.nameMatches("Contact", "crm.contacts.email"), true);
  assert.equal(model.nameMatches("orders", "crm.contacts.email"), false);
});

test("a glob name filter matches a whole key or its end from a part boundary", () => {
  assert.equal(model.nameMatches("orders.*", "shop.orders.id"), true);
  assert.equal(model.nameMatches("orders.*", "shop.orders"), false);
  assert.equal(model.nameMatches("orders.*", "shop.big_orders.id"), false);
  assert.equal(model.nameMatches("*email*", "crm.contacts.EMAIL_2"), true);
  assert.equal(model.nameMatches("crm.*.id", "crm.contacts.id"), true);
  assert.equal(model.nameMatches("$.cit?", "crm.leads.payload:$.city"), true);
  assert.equal(model.nameMatches("ema?l", "crm.contacts.email"), true);
  assert.equal(model.nameMatches("ema?l", "crm.contacts.emails"), false);
});

test("a grant's within entry holds a key, what is inside it, and what a glob matches", () => {
  assert.equal(model.within("crm.leads", "crm.leads"), true);
  assert.equal(model.within("crm.leads", "crm.leads.email"), true);
  assert.equal(model.within("crm.leads", "crm.leads.payload:$.city"), true);
  assert.equal(model.within("crm.leads", "crm.leadsx"), false);
  assert.equal(model.within("crm.leads", "crm"), false);
  assert.equal(model.within("crm.leads.*", "crm.leads"), false);
  assert.equal(model.within("crm.leads.*", "crm.leads.email"), true);
  assert.equal(model.within("crm.*", "crm.contacts.email"), true);
  assert.equal(model.within("shop.*", "crm.contacts"), false);
});

test("a caller's role is their own or a live grant's that holds the key, whichever is higher", () => {
  const me = {
    role: "contributor",
    granted: {
      roles: [
        { role: "decider", within: ["crm.leads.*"], revoked: null },
        { role: "owner", within: [], revoked: "2026-12-10T00:00:00+00:00" },
        { role: "contributor", within: [], revoked: null },
      ],
    },
  };
  assert.equal(model.roleAt(me, "crm.leads.email"), "decider");
  assert.equal(model.roleAt(me, "crm.leads"), "contributor");
  assert.equal(model.roleAt(me, "crm.contacts.email"), "contributor");
  // With no key, a grant anywhere counts.
  assert.equal(model.roleAt(me, null), "decider");
  assert.equal(model.roleAt({ role: "owner", granted: { roles: [{ role: "decider", within: [], revoked: null }] } }, "crm.a"), "owner");
  assert.equal(model.roleAt({ role: "contributor" }, "crm.a"), "contributor");
  assert.equal(model.roleAt(null, "crm.a"), null);
  assert.equal(model.roleAt(undefined, "crm.a"), null);
  assert.equal(model.decidesAt(me, "crm.leads.email"), true);
  assert.equal(model.decidesAt(me, "crm.contacts.email"), false);
  assert.equal(model.decidesAt({ role: "owner" }, "crm.a"), true);
  assert.equal(model.decidesAt(null, "crm.a"), false);
});

// The tree

test("the tree puts tables under databases, columns under tables and paths under columns", () => {
  const tree = small();
  const crm = tree.nodes.get("database:crm");
  assert.equal(crm.level, "database");
  assert.equal(crm.key, null);
  assert.deepEqual(
    crm.children.map((node) => node.key),
    ["crm.contacts", "crm.leads"],
  );
  assert.deepEqual(
    tree.nodes.get("crm.contacts").children.map((node) => node.name),
    ["email", "name", "phone"],
  );
  // A table and column with no history of their own still get nodes.
  const leads = tree.nodes.get("crm.leads");
  assert.equal(leads.summary, null);
  assert.equal(tree.nodes.get("crm.leads.payload").level, "column");
  assert.deepEqual(
    tree.nodes.get("crm.leads.payload").children.map((node) => [node.level, node.name]),
    [
      ["path", "$.phone"],
      ["path", "$.city"],
    ],
  );
  assert.deepEqual(model.crumbs(tree.nodes.get("crm.leads.payload:$.city")), ["crm", "leads", "payload"]);
  // Sizes and the like are not in the tree.
  assert.equal(tree.nodes.has("size/qa"), false);
  assert.deepEqual(
    tree.others.size.map((each) => each.key),
    ["size/qa"],
  );
  assert.deepEqual(tree.others.pattern, []);
});

test("a schema level appears for three-part names, quoted parts and all", () => {
  const tree = model.buildTree([summary('db.public."order items".id', "column", 'db.public."order items"', { decided: { handling: HUMAN } })], 3);
  const table = tree.nodes.get('db.public."order items"');
  assert.equal(table.name, "order items");
  assert.equal(table.parent.id, "schema:db.public");
  assert.equal(table.parent.parent.id, "database:db");
  assert.equal(tree.nodes.get('db.public."order items".id').name, "id");
});

test("a subject is unresolved when the session says so, for the session's reasons", () => {
  const { nodes } = small();
  const unresolved = [...nodes.values()].filter((node) => node.unresolved).map((node) => node.id);
  assert.deepEqual(unresolved, ["crm.contacts.name", "shop.orders", "shop.orders.note"]);
  assert.deepEqual(nodes.get("crm.contacts").reasons, []);
  assert.deepEqual(nodes.get("crm.contacts.name").reasons, ["proposed"]);
  // Nobody decided these, which blocks nothing: a build keeps them.
  assert.deepEqual(nodes.get("crm.contacts.phone").reasons, []);
  assert.deepEqual(nodes.get("crm.leads").reasons, []);
  assert.deepEqual(nodes.get("crm.leads.payload:$.city").reasons, []);
  assert.deepEqual(nodes.get("shop.orders").reasons, ["stale"]);
  assert.deepEqual(nodes.get("shop.orders.note").reasons, ["open question"]);
  assert.deepEqual(nodes.get("database:crm").reasons, []);
});

test("what a build does with a subject nobody decided is said in words", () => {
  const { nodes } = small();
  const kept = Object.fromEntries([...nodes.values()].filter((node) => node.kept !== null).map((node) => [node.id, node.kept]));
  assert.deepEqual(kept, {
    "crm.contacts.name": { judged: null },
    "crm.contacts.phone": { judged: null },
    // A table with no history of its own has no disposition yet.
    "crm.leads": { judged: null },
    // A JSON column is answered through its paths.
    "crm.leads.payload:$.city": { judged: null },
  });
  // An excluded table's columns copy no values.
  assert.equal(nodes.get("shop.audit.who").kept, null);
  const column = (options) =>
    model.buildTree([summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary("crm.t.c", "column", "crm.t", options)], 2).nodes.get("crm.t.c");
  assert.equal(model.held(column({ judged: "none" })).warning, null);
  assert.equal(model.held(column({ judged: "public_text" })).warning, null);
  assert.equal(model.held(column({ judged: "phone_number" })).warning, "judge read a phone number");
  assert.equal(model.held(column({ judged: "user_text" })).warning, "judge read text users published");
  assert.equal(model.confirmable(column({ judged: "none" })), true);
  assert.equal(model.confirmable(column({ judged: "email" })), false);
  assert.equal(model.confirmable(column({})), false);
  assert.equal(model.confirmable(column({ judged: "none", decided: { handling: HUMAN } })), false);
  assert.equal(model.confirmable(nodes.get("crm.leads")), true);
});

test("a fresh survey reads mostly unreviewed, and only what the session counts unresolved as unresolved", () => {
  // As a survey leaves a shop: tables kept by default, a few personal columns
  // handled by the survey, one question, and the rest judged nothing personal.
  const summaries = [];
  for (const table of ["shop.customers", "shop.orders", "shop.products", "shop.reviews"]) {
    summaries.push(summary(table, "table", null));
    for (const name of ["id", "created_at", "status", "total", "sku"]) {
      summaries.push(summary(`${table}.${name}`, "column", table, { judged: "none" }));
    }
  }
  summaries.push(summary("shop.customers.email", "column", "shop.customers", { judged: "email", decided: { handling: SESSION }, choices: { handling: FAKE_NAME } }));
  summaries.push(summary("shop.reviews.body", "column", "shop.reviews", { judged: "free_text", questions: [7] }));
  summaries.push(summary("shop.reviews.rating", "column", "shop.reviews", { unresolved: true }));
  const tree = model.buildTree(summaries, 2);
  const counts = model.statusCounts(tree);
  assert.deepEqual(counts, { question: 1, stale: 0, proposed: 0, unresolved: 1, unreviewed: 25, accepted: 0, adopted: 0, excluded: 0 });
  const id = tree.nodes.get("shop.orders.id");
  assert.equal(id.status, "unreviewed");
  assert.deepEqual(model.held(id), { text: "Real", suggested: null, real: true, warning: null });
  assert.deepEqual(model.agreeWith(id), { act: "keep", verb: "Confirm" });
  assert.deepEqual(model.keepChoice(id), { channel: "handling", method: "keep_real" });
  assert.deepEqual(model.keepChoice(tree.nodes.get("shop.orders")), { channel: "disposition", disposition: "keep" });
  // A column the judge read as personal, that nobody decided, never looks settled.
  assert.deepEqual(model.held(tree.nodes.get("shop.reviews.body")), { text: "Real", suggested: null, real: true, warning: "judge read free text" });
  assert.deepEqual(model.agreeWith(tree.nodes.get("shop.reviews.body")), { act: "open", panel: "questions" });
  assert.deepEqual(model.agreeWith(tree.nodes.get("shop.reviews.rating")), { act: "open", panel: "settings" });
  // Each row has one status: a question outranks being unresolved.
  const view = { ...model.DEFAULT_VIEW, show: ["unresolved"] };
  const shown = model.visibleRows(tree, view, { session: 0, pulled: 0 }, new Set(["database:shop", "shop.reviews"]), new Map());
  assert.deepEqual(shown.map((row) => row.node.id), ["database:shop", "shop.reviews", "shop.reviews.rating"]);
  assert.equal(tree.nodes.get("shop.reviews.body").status, "question");
});

test("the status toggles count only what the name and changed filters let through", () => {
  const tree = small();
  const marks = { session: 0, pulled: 0 };
  const all = model.statusCounts(tree);
  assert.deepEqual(model.statusCounts(tree, model.DEFAULT_VIEW, marks), all);
  const crm = model.statusCounts(tree, { ...model.DEFAULT_VIEW, q: "crm.contacts.*" }, marks);
  assert.deepEqual(Object.entries(crm).filter(([, n]) => n > 0), [["proposed", 1], ["unreviewed", 1], ["accepted", 1]]);
  // The counts match the rows the tree shows with every status on.
  const view = { ...model.DEFAULT_VIEW, q: "crm.contacts.*", show: model.STATUSES.map((status) => status.id) };
  const shown = model.visibleRows(tree, view, marks, new Set(["database:crm", "crm.contacts"]), new Map()).filter((row) => row.node.status !== null && model.passes(row.node, view, marks));
  assert.equal(shown.length, Object.values(crm).reduce((a, b) => a + b, 0));
  // Nothing changed since a mark past every version.
  const none = model.statusCounts(tree, { ...model.DEFAULT_VIEW, changed: "session" }, { session: 1000, pulled: 0 });
  assert.equal(Object.values(none).reduce((a, b) => a + b, 0), 0);
});

test("the status counts add up to the subjects, each counted once", () => {
  for (const tree of [small(), model.buildTree(bigSurvey({ tables: 5 }), 3)]) {
    const subjects = [...tree.nodes.values()].filter((node) => node.status !== null).length;
    const counts = model.statusCounts(tree);
    assert.equal(Object.values(counts).reduce((a, b) => a + b, 0), subjects);
  }
  // A subject with a proposal, a stale decision and a question counts once, as a question.
  const tree = model.buildTree([summary("crm.t", "table", null, { decided: { disposition: HUMAN }, proposals: [{ channel: "disposition", disposition: "exclude" }], stale: [1], questions: [2] })], 2);
  assert.deepEqual(Object.entries(model.statusCounts(tree)).filter(([, n]) => n > 0), [["question", 1]]);
});

test("each subject gets the most urgent status that applies", () => {
  const { nodes } = small();
  const statuses = Object.fromEntries([...nodes.values()].map((node) => [node.id, node.status]));
  assert.deepEqual(statuses, {
    "database:crm": null,
    "crm.contacts": "accepted",
    "crm.contacts.email": "accepted",
    "crm.contacts.name": "proposed",
    "crm.contacts.phone": "unreviewed",
    "crm.leads": "unreviewed",
    "crm.leads.payload": null,
    "crm.leads.payload:$.phone": "unreviewed",
    "crm.leads.payload:$.city": "unreviewed",
    "database:shop": null,
    "shop.orders": "stale",
    "shop.orders.note": "question",
    "shop.audit": "excluded",
    "shop.audit.who": "excluded",
    "shop.customers": "adopted",
  });
});

test("a question outranks stale, then a proposal, then unresolved, unreviewed and the rest", () => {
  const status = (options, kind = "column") => {
    const key = kind === "table" ? "crm.t" : "crm.t.c";
    const summaries = kind === "table" ? [summary(key, "table", null, options)] : [summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary(key, "column", "crm.t", options)];
    return model.buildTree(summaries, 2).nodes.get(key).status;
  };
  assert.equal(status({ proposals: [FAKE_NAME] }), "proposed");
  assert.equal(status({ proposals: [{ channel: "disposition", disposition: "keep" }] }, "table"), "proposed");
  assert.equal(status({}), "unreviewed");
  assert.equal(status({}, "table"), "unreviewed");
  assert.equal(status({ questions: [1] }), "question");
  assert.equal(status({ decided: { handling: HUMAN }, questions: [1], stale: [2], proposals: [FAKE_NAME] }), "question");
  assert.equal(status({ decided: { handling: HUMAN }, stale: [2], proposals: [FAKE_NAME] }), "stale");
  assert.equal(status({ decided: { handling: HUMAN }, unresolved: true }), "unresolved");
  assert.equal(status({ decided: { handling: SESSION }, questions: [1], stale: [2] }), "question");
  assert.equal(status({ decided: { handling: SESSION }, stale: [2] }), "stale");
  assert.equal(status({ decided: { handling: SESSION } }), "unreviewed");
  assert.equal(status({ decided: { handling: AGENT } }), "unreviewed");
  assert.equal(status({ decided: { handling: HUMAN }, adopted: true }), "adopted");
  assert.equal(status({ decided: { handling: HUMAN } }), "accepted");
});

test("an excluded table, and everything in it, reads as excluded whatever waits there", () => {
  const exclude = { disposition: { channel: "disposition", disposition: "exclude" } };
  const tree = model.buildTree(
    [
      summary("crm.old", "table", null, { decided: { disposition: HUMAN }, choices: exclude, questions: [7] }),
      summary("crm.old.a", "column", "crm.old", { decided: { handling: HUMAN } }),
      summary("crm.old.b", "column", "crm.old", { decided: { handling: SESSION } }),
      summary("crm.old.c", "column", "crm.old", { proposals: [FAKE_NAME] }),
      summary("crm.old.d", "column", "crm.old", { questions: [8] }),
      summary("crm.tmp_1", "table", null),
      summary("crm.tmp_1.e", "column", "crm.tmp_1", { decided: { handling: SESSION } }),
      summary("crm.live", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.live.f", "column", "crm.live", { questions: [9] }),
    ],
    2,
    { "crm.tmp_1": { glob: "tmp_*", disposition: "exclude" } },
  );
  assert.deepEqual(
    ["crm.old", "crm.old.a", "crm.old.b", "crm.old.c", "crm.old.d", "crm.tmp_1", "crm.tmp_1.e", "crm.live.f"].map((key) => tree.nodes.get(key).status),
    ["excluded", "excluded", "excluded", "excluded", "excluded", "excluded", "excluded", "question"],
  );
  const counts = model.statusCounts(tree);
  assert.equal(counts.excluded, 7);
  assert.equal(counts.question, 1);
  assert.equal(counts.unreviewed, 0);
  assert.equal(counts.proposed, 0);
  // With Excluded off, nothing of the excluded tables shows.
  const rows = model.visibleRows(tree, { ...model.DEFAULT_VIEW, show: model.ATTENTION }, { session: 0, pulled: 0 }, new Set(["database:crm", "crm.live"]), new Map());
  assert.deepEqual(
    rows.map((row) => row.node.id),
    ["database:crm", "crm.live", "crm.live.f"],
  );
  assert.equal(model.tableWords(tree.nodes.get("crm.old")), "Not copied");
  assert.equal(model.tableWords(tree.nodes.get("crm.live")), "1 to review");
});

test("a structure-only table's columns need no handling", () => {
  const tree = model.buildTree(
    [
      summary("crm.log", "table", null, { decided: { disposition: HUMAN }, choices: { disposition: { channel: "disposition", disposition: "structure_only" } } }),
      summary("crm.log.who", "column", "crm.log"),
      summary("crm.log.body:$.ip", "path", "crm.log.body"),
    ],
    2,
  );
  assert.deepEqual(tree.nodes.get("crm.log.who").reasons, []);
  assert.deepEqual(tree.nodes.get("crm.log.body:$.ip").reasons, []);
  assert.equal(tree.nodes.get("crm.log").status, "accepted");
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

test("a column a hook rewrites needs no handling, and its paths none either", () => {
  const hook = [{ hook: "hooks/mask.sql", label: "rewritten by mask.sql" }];
  const { nodes } = model.buildTree(
    [
      summary("crm.contacts", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.contacts.email", "column", "crm.contacts", { rewrittenBy: hook }),
      summary("crm.contacts.extra", "column", "crm.contacts", { rewrittenBy: hook }),
      summary("crm.contacts.extra:$.city", "path", "crm.contacts.extra"),
      summary("crm.contacts.name", "column", "crm.contacts", { rewrittenBy: [] }),
    ],
    2,
  );
  assert.deepEqual(nodes.get("crm.contacts.email").reasons, []);
  assert.equal(nodes.get("crm.contacts.email").status, "accepted");
  assert.deepEqual(nodes.get("crm.contacts.extra:$.city").reasons, []);
  assert.deepEqual(nodes.get("crm.contacts.name").kept, { judged: null });
  assert.equal(nodes.get("crm.contacts.email").kept, null);
  assert.deepEqual(model.held(nodes.get("crm.contacts.email")), { text: "Hook: rewritten by mask.sql", suggested: null, real: false, warning: null });
});

test("a table a pattern covers takes the pattern's disposition, the stronger of the two winning", () => {
  const exclude = { pattern: "pattern/temp_*", glob: "temp_*", disposition: "exclude", decision: 4 };
  const structure = { pattern: "pattern/log_*", glob: "log_*", disposition: "structure_only", decision: 5 };
  const own = (disposition) => ({ decided: { disposition: HUMAN }, choices: { disposition: { channel: "disposition", disposition } } });
  const { nodes } = model.buildTree(
    [
      summary("crm.temp_1.id", "column", "crm.temp_1"),
      summary("crm.temp_keep", "table", null, own("keep")),
      summary("crm.temp_keep.id", "column", "crm.temp_keep"),
      summary("crm.log_own", "table", null, own("exclude")),
      summary("crm.log_plain.id", "column", "crm.log_plain"),
      summary("crm.plain.id", "column", "crm.plain"),
    ],
    2,
    { "crm.temp_1": exclude, "crm.temp_keep": exclude, "crm.log_own": structure, "crm.log_plain": structure, "crm.gone": exclude },
  );
  assert.deepEqual(nodes.get("crm.temp_1").reasons, []);
  assert.equal(nodes.get("crm.temp_1").status, "excluded");
  assert.deepEqual(nodes.get("crm.temp_1.id").reasons, []);
  assert.equal(model.dispositionOf(nodes.get("crm.temp_1")), "exclude");
  assert.equal(model.dispositionOf(nodes.get("crm.temp_keep")), "exclude");
  assert.equal(model.dispositionOf(nodes.get("crm.log_own")), "exclude");
  assert.equal(model.dispositionOf(nodes.get("crm.log_plain")), "structure_only");
  assert.equal(nodes.get("crm.log_plain").status, "accepted");
  assert.deepEqual(nodes.get("crm.log_plain.id").reasons, []);
  assert.deepEqual(nodes.get("crm.plain").kept, { judged: null });
  assert.equal(nodes.get("crm.temp_1").kept, null);
  assert.equal(model.dispositionOf(nodes.get("crm.plain")), undefined);
  assert.equal(nodes.has("crm.gone"), false);
  assert.deepEqual([model.held(nodes.get("crm.log_plain")).text, model.decidedBy(nodes.get("crm.log_plain"))], ["Copy empty", "The pattern log_*"]);
});

test("a node counts what is below it, by status, and knows the worst of it", () => {
  const tree = small();
  const crm = tree.nodes.get("database:crm");
  assert.equal(crm.below, 1);
  assert.equal(tree.nodes.get("database:shop").below, 2);
  assert.equal(tree.root.below, 3);
  assert.equal(crm.worst, "proposed");
  assert.equal(tree.nodes.get("database:shop").worst, "question");
  assert.equal(tree.nodes.get("shop.audit").worst, "excluded");
  assert.deepEqual(tree.nodes.get("crm.contacts").tally, { accepted: 1, proposed: 1, unreviewed: 1 });
  assert.deepEqual(model.statusCounts(tree), {
    question: 1,
    stale: 1,
    proposed: 1,
    unresolved: 0,
    unreviewed: 4,
    accepted: 2,
    adopted: 1,
    excluded: 2,
  });
  assert.equal(model.statusInfo("stale").label, "Outdated");
});

// The view

test("closed nodes keep their children out of the rows", () => {
  const rows = rowsOf(small());
  assert.deepEqual(labels(rows), ["crm", "shop"]);
  assert.deepEqual(
    rows.map((row) => [row.expandable, row.open, model.waitingIn(row.node)]),
    [
      [true, false, 5],
      [true, false, 2],
    ],
  );
});

test("open nodes show the children whose status the view shows, or that lead to one", () => {
  const tree = small();
  const everything = [...tree.nodes.keys()];
  assert.deepEqual(labels(rowsOf(tree, { show: model.ATTENTION }, everything)), [
    "crm",
    "  contacts",
    "    name",
    "    phone",
    "  leads",
    "    payload",
    "      $.phone",
    "      $.city",
    "shop",
    "  orders",
    "    note",
  ]);
  assert.deepEqual(labels(rowsOf(tree, { show: ["excluded", "adopted"] }, everything)), ["shop", "  audit", "    who", "  customers"]);
  assert.deepEqual(labels(rowsOf(tree, { show: ["accepted"] }, everything)), ["crm", "  contacts", "    email"]);
  assert.deepEqual(labels(rowsOf(tree, { show: [] }, everything)), []);
  // A row whose children are all hidden can't open.
  const orders = rowsOf(tree, { show: ["stale"] }, everything);
  assert.deepEqual(labels(orders), ["shop", "  orders"]);
  assert.equal(orders[1].expandable, false);
  assert.equal(orders[1].open, false);
});

test("a name filter opens the way to its matches, and leaves a match itself closed", () => {
  const tree = small();
  assert.deepEqual(labels(rowsOf(tree, { q: "phone" })), ["crm", "  contacts", "    phone", "  leads", "    payload", "      $.phone"]);
  assert.deepEqual(labels(rowsOf(tree, { q: "*.note" })), ["shop", "  orders", "    note"]);
  assert.deepEqual(labels(rowsOf(tree, { q: "orders.*" })), ["shop", "  orders", "    note"]);
  assert.deepEqual(labels(rowsOf(tree, { q: "nothing like it" })), []);
  // crm.contacts matches and shows, so it stays closed until opened.
  const matched = rowsOf(tree, { q: "contacts", show: ALL });
  assert.deepEqual(labels(matched), ["crm", "  contacts"]);
  assert.deepEqual([matched[1].expandable, matched[1].open], [true, false]);
  assert.deepEqual(labels(rowsOf(tree, { q: "contacts", show: ALL }, ["crm.contacts"])), ["crm", "  contacts", "    email", "    name", "    phone"]);
});

test("the changed filter keeps what changed since the session opened or the last pull", () => {
  const tree = model.buildTree(
    [
      summary("crm.a", "table", null, { decided: { disposition: SESSION }, version: 3 }),
      summary("crm.b", "table", null, { decided: { disposition: SESSION }, version: 8 }),
      summary("crm.c", "table", null, { decided: { disposition: SESSION }, version: 12 }),
    ],
    2,
  );
  const open = ["database:crm"];
  assert.deepEqual(labels(rowsOf(tree, {}, open)), ["crm", "  a", "  b", "  c"]);
  assert.deepEqual(labels(rowsOf(tree, { changed: "session" }, open, new Map(), { session: 5, pulled: 0 })), ["crm", "  b", "  c"]);
  assert.deepEqual(labels(rowsOf(tree, { changed: "pull" }, open, new Map(), { session: 5, pulled: 10 })), ["crm", "  c"]);
  assert.deepEqual(labels(rowsOf(tree, { changed: "session" }, open, new Map(), { session: Infinity, pulled: 0 })), []);
});

test("a long list shows a page at a time", () => {
  const tree = model.buildTree(bigSurvey({ databases: 1, schemas: 1, tables: 1, columns: 250, every: 1000 }), 3);
  const open = ["database:db0", "schema:db0.schema0", "db0.schema0.table000"];
  const first = rowsOf(tree, { show: model.ATTENTION }, open);
  // The database's only schema shares its row.
  assert.equal(first.length, 2 + model.PAGE + 1);
  assert.deepEqual(labels(first.slice(-1)), ["more 100/250"]);
  assert.equal(first.at(-1).node.id, "db0.schema0.table000");
  const more = rowsOf(tree, { show: model.ATTENTION }, open, new Map([["db0.schema0.table000", 200]]));
  assert.equal(more.length, 2 + 200 + 1);
  const all = rowsOf(tree, { show: model.ATTENTION }, open, new Map([["db0.schema0.table000", 300]]));
  assert.equal(all.length, 2 + 250);
  assert.equal(all.at(-1).type, "node");
});

test("the view round-trips through the URL's hash", () => {
  assert.deepEqual(model.parseHash(""), model.DEFAULT_VIEW);
  assert.equal(model.formatHash(model.DEFAULT_VIEW), "");
  const plain = { ...model.DEFAULT_VIEW };
  const views = [
    { ...plain, area: "sizes" },
    { ...plain, q: "*email* x", show: ["stale", "proposed"], changed: "pull", subject: 'crm."order items".id', panel: "review" },
    { ...plain, q: "a+b&c=d", show: [], changed: "session", subject: "crm.leads.payload:$.city", tab: "preview" },
    { ...plain, show: [...model.ATTENTION] },
  ];
  for (const view of views) {
    assert.deepEqual(model.parseHash(model.formatHash(view)), view);
  }
  assert.equal(model.formatHash(views[1]), "#s=crm.%22order+items%22.id&panel=review&q=*email*+x&show=stale,proposed&changed=pull");
  // A quick choice of statuses goes by its name, and others in a fixed order.
  assert.equal(model.formatHash(views[3]), "#show=review");
  assert.equal(model.formatHash({ ...plain, show: ["proposed", "stale"] }), "#show=stale,proposed");
  assert.deepEqual(["all", "review", "done"].map((id) => model.chipOf(model.CHIPS.find((chip) => chip.id === id).show)), ["all", "review", "done"]);
  assert.equal(model.chipOf(["stale"]), null);
});

test("a hash with unknown values falls back to the defaults", () => {
  const view = model.parseHash("#tab=nowhere&area=moon&panel=odd&changed=nonsense&show=stale,bogus");
  assert.equal(view.tab, "rules");
  assert.equal(view.area, "schemas");
  assert.equal(view.panel, null);
  assert.equal(view.changed, "all");
  assert.deepEqual(view.show, ["stale"]);
  assert.equal(view.subject, null);
  // A link to an area that is gone opens the tables.
  assert.equal(model.parseHash("area=code").area, "schemas");
  assert.equal(model.parseHash("#s=..").subject, null);
  assert.equal(model.parseHash("#s=crm.contacts").subject, "crm.contacts");
});

// Rows and their actions

test("a question addressed to deciders or owners needs that role to answer", () => {
  assert.equal(model.mayAnswer({ to: null }, "contributor"), true);
  assert.equal(model.mayAnswer({}, "contributor"), true);
  assert.equal(model.mayAnswer({ to: "ana@example.com" }, "contributor"), true);
  assert.equal(model.mayAnswer({ to: "role/decider" }, "contributor"), false);
  assert.equal(model.mayAnswer({ to: "role/decider" }, "decider"), true);
  assert.equal(model.mayAnswer({ to: "role/owner" }, "decider"), false);
  assert.equal(model.mayAnswer({ to: "role/owner" }, "owner"), true);
  assert.equal(model.mayAnswer({ to: null }, null), false);
});

test("a path the spec gives two rules waits undecided, not kept real, until someone picks", () => {
  const { nodes } = model.buildTree(
    [summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary("crm.t.a", "column", "crm.t"), summary("crm.t.a:$.b[*].c", "path", "crm.t.a", { questions: [3], choosing: 2 })],
    2,
  );
  const path = nodes.get("crm.t.a:$.b[*].c");
  assert.equal(path.kept, null);
  assert.deepEqual(model.held(path), { text: "2 rules to choose from", suggested: null, real: false, warning: null });
  assert.deepEqual(model.agreeWith(path), { act: "open", panel: "questions" });
});

test("a row says what the copy holds, who decided it, and what is suggested instead", () => {
  const { nodes } = small();
  const row = (key) => {
    const node = nodes.get(key);
    return [model.held(node).text, model.held(node).suggested, model.decidedBy(node)];
  };
  assert.deepEqual(row("crm.contacts"), ["Copy with rows", null, "ana@example.com"]);
  assert.deepEqual(row("crm.contacts.email"), ["Real", null, "ana@example.com"]);
  assert.deepEqual(row("crm.contacts.name"), ["Real", "Fake (full name)", null]);
  assert.deepEqual(row("crm.leads"), ["Copy with rows", null, null]);
  assert.deepEqual(row("crm.leads.payload:$.phone"), ["Real", null, "The survey"]);
  assert.deepEqual(row("shop.customers"), ["Copy with rows", null, "The settings file"]);
  assert.deepEqual(row("shop.audit.who"), ["", null, null]);
  assert.equal(model.held(nodes.get("crm.contacts.name"), false).suggested, "Fake");
  // A suggestion that would leave it as it is has nothing to show.
  const same = model.buildTree([summary("crm.t", "table", null, { proposals: [{ channel: "disposition", disposition: "keep" }] })], 2).nodes.get("crm.t");
  assert.equal(model.held(same).suggested, null);
  // A policy for a whole table, and one that isn't.
  const by = (id) => model.decidedBy(model.buildTree([summary("crm.t.a", "column", "crm.t", { decided: { handling: { id, kind: "policy" } } })], 2).nodes.get("crm.t.a"));
  assert.equal(by("policy/table-crm-t-01234567"), "The table's policy");
  assert.equal(by("policy/staff"), "The policy staff");
  assert.deepEqual([{ ...SESSION, model: "judge" }, { id: "unknown", kind: "unknown" }, AGENT].map(model.shortActor), ["the judge", "a hand edit", "helper"]);
});

test("the tick on a waiting row accepts, confirms, or opens what a person has to look at", () => {
  const { nodes } = small();
  const act = (key) => {
    const way = model.agreeWith(nodes.get(key));
    return way && [way.act, way.verb ?? way.panel];
  };
  assert.deepEqual(act("crm.contacts.name"), ["accept", "Accept"]);
  assert.deepEqual(act("crm.leads.payload:$.phone"), ["accept", "Confirm"]);
  assert.deepEqual(act("crm.leads"), ["keep", "Confirm"]);
  assert.deepEqual(act("crm.contacts.phone"), ["open", "settings"]);
  assert.deepEqual(act("shop.orders.note"), ["open", "questions"]);
  assert.equal(act("crm.contacts.email"), null);
  const old = summary("crm.t", "table", null, { decided: { disposition: HUMAN }, stale: [101] });
  old.live[0].stale = true;
  const stale = model.agreeWith(model.buildTree([old], 2).nodes.get("crm.t"));
  assert.deepEqual([stale.act, stale.verb, stale.decision.id], ["accept", "Accept again", 101]);
  assert.deepEqual([null, "contributor", "decider", "owner"].map(model.mayDecide), [false, false, true, true]);
  assert.equal(model.tableKey(nodes.get("crm.leads.payload:$.phone")), "crm.leads");
  assert.equal(model.tableKey(undefined), null);
});

test("the newest proposal and the current decision are found among the live ones", () => {
  const found = summary("crm.a.b", "column", "crm.a", {
    decided: { handling: HUMAN },
    proposals: [FAKE_NAME, { channel: "handling", method: "hash", rule: { hash: {} } }],
  });
  assert.equal(model.newestProposal(found, null).choice.method, "hash");
  assert.equal(model.newestProposal(summary("crm.a", "table", null), null), null);
  assert.equal(model.newestProposal(null, null), null);
  assert.equal(model.currentLive(found, "handling").by, HUMAN);
  assert.equal(model.currentLive(found, "relations"), null);
  assert.equal(model.currentLive(null, "handling"), null);
});

// Words

test("choices read as a few words", () => {
  const cases = [
    [{ channel: "disposition", disposition: "structure_only" }, "Copy empty"],
    [{ channel: "handling", method: "keep_real" }, "Real"],
    [{ channel: "handling", method: "fake", rule: { faker: "email" } }, "Fake (email address)"],
    [{ channel: "handling", method: "fake", rule: { faker: "email", unique: true } }, "Fake (email address, every value different)"],
    [{ channel: "handling", method: "fixed", rule: { fixed: "0.0.0.0" } }, 'Same value ("0.0.0.0")'],
    [{ channel: "handling", method: "fixed", rule: { fixed: null } }, "Same value (null)"],
    [{ channel: "handling", method: "fixed", rule: { fixed: 0 } }, "Same value (0)"],
    [{ channel: "handling", method: "scrub", rule: { scrub: ["email", "person"] } }, "Clean text (email, person)"],
    [{ channel: "handling", method: "scrub", rule: { scrub: ["email"], shorten: { characters: 500 } } }, "Clean text (email, then first 500 characters)"],
    [{ channel: "handling", method: "shorten", rule: { shorten: { characters: 1 } } }, "Real, shortened (first 1 character)"],
    [{ channel: "handling", method: "expression", rule: { expression: "upper(name)" } }, "SQL expression (upper(name))"],
    [{ channel: "handling", method: "expression", rule: { expression: "'x'" }, where: "id > 3" }, "SQL expression ('x' where id > 3)"],
    [{ channel: "handling", method: "hash", rule: { hash: {} } }, "Hash"],
    [{ channel: "handling", method: "format_preserving", rule: { format_preserving: {} } }, "Keep the format"],
    [{ channel: "handling", method: "public_data" }, "Public data"],
    [{ channel: "relations", parent: "crm.a.id" }, "refers to crm.a.id"],
    [{ channel: "relations" }, "refers to nothing"],
    [{ channel: "sizes", seeds: { "crm.a": "id < 10" }, extends: "qa" }, "starts from 1 table, built on qa"],
    [{ channel: "sizes", seeds: { "crm.a": "true", "crm.b": "true" } }, "starts from 2 tables"],
    [{ channel: "sizes" }, "starts from 0 tables"],
    [{ channel: "sizes", seeds: { "*": "TRUE" }, follow: ["a -> b.c"] }, "starts from 1 table, follows 1 reference"],
    [{ channel: "sizes", seeds: {}, follow: ["a -> b.c", "b -> d.e"] }, "starts from 0 tables, follows 2 references"],
    [{ channel: "time", column: "created_at" }, "time column created_at"],
    [{ channel: "time" }, "no time column"],
    [{ channel: "policy", statement: "Fake every email." }, "Fake every email."],
  ];
  for (const [choice, words] of cases) {
    assert.equal(model.describeChoice(choice), words);
  }
});

test("facts read as counts and shapes", () => {
  const facts = [
    [{ fact: "count", rows: 4, condition: "x > 1", estimated: true }, "about 4 rows where x > 1"],
    [{ fact: "count", rows: 4 }, "4 rows"],
    [{ fact: "volume", rows: 3, bytes: 10 }, "3 rows, 10 bytes"],
    [{ fact: "volume", bytes: 10 }, "10 bytes"],
    [{ fact: "volume" }, "size not known"],
    [{ fact: "structure", kind: "text", type: "varchar(20)", nullable: false }, "varchar(20), required"],
    [{ fact: "structure", kind: "text", type: "text", nullable: true }, "text, can be empty"],
    [
      { fact: "shape", sampled: 10, nulls: 1, classes: { email: 9 }, signals: { email: 9, phone: 1 }, prose: 2 },
      "10 values sampled, 1 empty; the scan found email 9, phone 1",
    ],
    [{ fact: "shape", sampled: 10, nulls: 10 }, "10 values sampled, 10 empty"],
    [{ fact: "distinct", sampled: 10, distinct: 3 }, "3 different of 10 sampled"],
    [{ fact: "verdict", kind: "email", confidence: 0.9, agreed: 3, calls: 3, model: "m" }, "the judge read an email"],
    [{ fact: "label", kind: "name", checked: 5, hits: 2, max_score: 0.8, model: "m" }, "a detector found name in 2 of 5"],
    [
      { fact: "example", kind: "email", example: "a@example.com", model: "m", checked: 20, rejected: 2 },
      "synthetic example: a@example.com (checked against 20 sampled values, 2 earlier examples dropped as too close)",
    ],
    [{ fact: "reference", parent: "crm.a.id", checked: 5, matched: 5, declared: true }, "5 of 5 values match crm.a.id (declared)"],
    [{ fact: "reference", parent: "crm.a.id", checked: 5, matched: 4 }, "4 of 5 values match crm.a.id"],
    [{ fact: "reference", parent: "crm.a.id", checked: 0, matched: 0, declared: true }, "declared reference to crm.a.id"],
    [{ fact: "time", column: "at", indexed: true, named: true, newest: "2026-12-01T00:00:00Z" }, "time column at: indexed, named like a time, newest 2026-12-01"],
    [{ fact: "time", column: "at" }, "time column at: the only time column read"],
    [{ fact: "core", role: "root", rank: 1, tables: 3, rows: 900, share: 0.854 }, "Core table, 3 tables below"],
    [{ fact: "core", role: "candidate", rank: 2, tables: 1, rows: 9, share: 0.01 }, "Candidate, 1 table below"],
    [{ fact: "core", role: "lookup", referenced_by: 4, tables: 0 }, "Lookup, 0 tables below"],
    [{ fact: "core", role: "none", tables: 0 }, "Other, 0 tables below"],
    [
      { fact: "seed", seeding: "own", table: "crm.a", column: "at", days: 30, selected: 10, rows: 40, bytes: 400, estimated: true },
      "30 days of crm.a by at: about 10 rows, 40 rows in all",
    ],
    [{ fact: "seed", seeding: "child", table: "crm.b", column: "at", days: 7, selected: 1, rows: 2, bytes: 3 }, "7 days of crm.b by at: 1 row, 2 rows in all"],
    [{ fact: "code_use", code: "code/web@abc", path: "app.rb", line: 3, use: "read" }, "read in code/web@abc app.rb:3"],
    [{ fact: "code_use", code: "code/web@abc", path: "app.rb", use: "join" }, "join in code/web@abc app.rb"],
    [{ fact: "rule_trial", tried: 5, changed: 4, errors: { engine: 1 }, left: { email: 1 } }, "Changed 4 of 5 sampled values, failed: engine 1, and the scan still finds email 1."],
    [{ fact: "rule_trial", tried: 5, changed: 5 }, "Changed 5 of 5 sampled values, none failed, and the scan finds no personal data left."],
  ];
  for (const [fact, words] of facts) {
    assert.equal(model.describeFact(fact), words);
  }
});

test("an example's check says how many values it was checked against and how many it dropped", () => {
  assert.equal(model.describeCheck({}), "(checked against 0 sampled values, none dropped)");
  assert.equal(model.describeCheck({ checked: 1, rejected: 0 }), "(checked against 1 sampled value, none dropped)");
  assert.equal(model.describeCheck({ checked: 7, rejected: 1 }), "(checked against 7 sampled values, 1 earlier example dropped as too close)");
});

test("the newest live verdict is found", () => {
  const records = [
    { id: 1, contradicted: false, fact: { fact: "structure", kind: "text", type: "text", nullable: true } },
    { id: 2, contradicted: false, fact: { fact: "shape", sampled: 10, nulls: 1, signals: { email: 9 } } },
    { id: 3, contradicted: false, fact: { fact: "verdict", kind: "person", confidence: 0.5, agreed: 1, calls: 2, model: "m" } },
    { id: 7, contradicted: false, fact: { fact: "verdict", kind: "email", confidence: 0.9, agreed: 3, calls: 3, model: "m" } },
    { id: 8, contradicted: true, fact: { fact: "verdict", kind: "none", confidence: 1, agreed: 3, calls: 3, model: "m" } },
    { id: 4, contradicted: false, fact: { fact: "distinct", sampled: 10, distinct: 9 } },
    { id: 5, contradicted: false, fact: { fact: "example", kind: "email", example: "a@example.com" } },
    { id: 6, contradicted: false, fact: { fact: "reference", parent: "crm.a.id", checked: 5, matched: 5 } },
    { id: 9, contradicted: false, fact: { fact: "code_use", code: "code/web@abc", path: "app.rb", line: 3, use: "read" } },
    { id: 10, contradicted: false, fact: { fact: "code_use", code: "code/web@abc", path: "app.rb", line: 9, use: "write" } },
    { id: 11, contradicted: false, fact: { fact: "code_use", code: "code/web@abc", path: "lib.rb", use: "read" } },
    { id: 12, contradicted: true, fact: { fact: "code_use", code: "code/web@abc", path: "old.rb", use: "read" } },
  ];
  assert.equal(model.latestVerdict(records).id, 7);
  assert.equal(model.latestVerdict(records.filter((record) => record.id !== 7 && record.id !== 3)), null);
  assert.equal(model.latestVerdict([]), null);
});

test("every event reads as who did what, never as a number", () => {
  const choice = { channel: "handling", method: "fake", rule: { faker: "email" } };
  const context = model.contextOf({ decisions: [{ id: 3, choice }] });
  const fields = {
    "fact.observed": { fact: { fact: "shape", sampled: 240, nulls: 60 } },
    "subject.renamed": { old: "crm.people" },
    "decision.proposed": { choice },
    "decision.amended": { decision: 3, choice },
    "question.asked": { question: "Is it public?" },
    "question.answered": { question: 5, answer: "Yes" },
    "inquiry.ended": { inquiry: 6, outcome: "answered" },
  };
  const bare = /#\d|\b(event|fact|decision|change|question|inquiry) \d/;
  for (const type of model.EVENT_TYPES) {
    const described = model.describeEvent({ seq: 77, type, actor: HUMAN, decision: 3, ...(fields[type] ?? {}) }, context);
    assert.doesNotMatch(described.text, bare, type);
    assert.equal(described.title, "event 77");
  }
  assert.equal(model.describeEvent({ seq: 1, type: "decision.accepted", actor: SESSION, decision: 3 }, context).text, "The survey accepted Fake (email address)");
  assert.equal(model.describeEvent({ seq: 1, type: "fact.observed", actor: SESSION, fact: { fact: "shape", sampled: 240, nulls: 60 } }).text, "The survey found: 240 values sampled, 60 empty");
  assert.equal(model.describeEvent({ seq: 1, type: "decision.accepted", actor: HUMAN, decision: 99 }).text, "ana@example.com accepted a decision");
});

test("evidence, actors and times read as words", () => {
  const context = model.contextOf({
    events: [{ seq: 4, type: "decision.accepted", actor: HUMAN, decision: 3 }],
    facts: [{ id: 2, fact: { fact: "verdict", kind: "free_text", confidence: 0.62, agreed: 1, calls: 1, model: "judge" } }],
    decisions: [{ id: 3, choice: { channel: "handling", method: "fake", rule: { faker: "email" } } }],
  });
  assert.deepEqual(model.describeEvidence({ event: 4 }, context), { text: "ana@example.com accepted Fake (email address)", title: "event 4" });
  assert.deepEqual(model.describeEvidence({ event: 2 }, context), { text: "the judge read free text", title: "fact 2" });
  assert.deepEqual(model.describeEvidence({ event: 9 }), { text: "something recorded elsewhere in the survey", title: "event 9" });
  assert.equal(model.describeEvidence({ code: "code/web@abc", path: "a.rb", line: 2 }).text, "a.rb:2 in web at abc");
  assert.equal(model.describeEvidence({ code: "code/web@abc", path: "a.rb" }).text, "a.rb in web at abc");
  assert.equal(model.describeEvidence({ scan: "email", found: 3 }).text, "scan email, 3 found");
  assert.equal(model.describeEvidence({ scan: "email" }).text, "scan email");
  assert.equal(model.describeEvidence({ hook: "UPDATE t SET a = 1" }).text, "the hook statement UPDATE t SET a = 1");
  assert.equal(model.describeActor(HUMAN), "ana@example.com");
  assert.equal(model.describeActor(SESSION), "the survey");
  assert.equal(model.describeActor({ ...SESSION, model: "judge" }), "the survey's judge");
  assert.equal(model.describeActor({ id: "session/refine", kind: "session" }), "the refine session");
  assert.equal(model.describeActor({ id: "session/nightly", kind: "session" }), "the nightly session");
  assert.equal(model.describeActor(AGENT), "the agent helper acting for ana@example.com");
  assert.equal(model.describeActor({ id: "unknown", kind: "unknown" }), "someone the survey can't name, such as a hand edit to the settings file");
  assert.equal(model.shortTime("2026-12-11T10:05:30+00:00"), "2026-12-11 10:05");
  assert.equal(model.shortTime("2026-12-11T10:05:30-02:00"), "2026-12-11 12:05");
  assert.equal(model.shortTime("not a time"), "not a time");
});

test("the judge pass's progress reads as one line and a bar", () => {
  const pass = { state: "running", tables: 12, judged: 3, failed: 0, columns: 140, columns_judged: 30, model: "judge-small", skipped: 0, errors: [] };
  assert.equal(model.describePass(null), null);
  assert.equal(model.describePass(pass), "The judge is reading with judge-small: 3 of 12 tables, 30 of 140 columns");
  assert.equal(model.describePass({ ...pass, state: "starting" }), "The judge pass is starting");
  assert.equal(
    model.describePass({ ...pass, state: "done", judged: 11, failed: 1, model: null, errors: ["crm.orders: it failed"] }),
    "The judge pass is done with the detectors only, since the session has no judge model: 11 of 12 tables, 30 of 140 columns, 1 failed. Latest error: crm.orders: it failed",
  );
  assert.equal(model.describePass({ ...pass, state: "stopped" }), "The judge pass stopped: 3 of 12 tables, 30 of 140 columns");
  assert.deepEqual(model.passProgress(pass), { fraction: 0.25, word: "running" });
  assert.deepEqual(model.passProgress({ ...pass, tables: 0, judged: 0, state: "done" }), { fraction: 1, word: "done" });
  assert.deepEqual(model.passProgress({ ...pass, state: "waiting for the judge" }).word, "waiting");
  assert.equal(model.passProgress(null), null);
  assert.equal(model.passMoving(pass), true);
  assert.equal(model.passMoving({ ...pass, state: "waiting for the judge" }), true);
  assert.equal(model.passMoving({ ...pass, state: "done" }), false);
  assert.equal(model.passMoving(null), false);
});

test("a decision's actions depend on its status and review", () => {
  const proposed = { status: "proposed", stale: [], review: null };
  assert.deepEqual(model.actionsFor(proposed, true), ["accept", "reject"]);
  assert.deepEqual(model.actionsFor(proposed, false), []);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [3], review: "reviewed" }, true), ["accept"]);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [], review: "unreviewed" }, true), ["accept"]);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [], review: "reviewed" }, true), []);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [], review: "adopted" }, true), ["confirm"]);
  assert.deepEqual(model.actionsFor({ status: "accepted", stale: [3], review: "adopted" }, true), ["accept"]);
  assert.deepEqual(model.actionsFor({ status: "rejected", stale: [], review: null }, true), []);
});

test("saving the rule a subject has reviews it, or turns down the proposal beside it", () => {
  const adopted = { id: 1, status: "accepted", stale: [], review: "adopted" };
  const reviewed = { id: 2, status: "accepted", stale: [], review: "reviewed" };
  const proposal = { id: 3, status: "proposed", stale: [], review: null };
  assert.deepEqual(model.keeping(adopted, proposal), { decision: adopted, action: "confirm" });
  assert.deepEqual(model.keeping(reviewed, proposal), { decision: proposal, action: "reject" });
  assert.equal(model.keeping(reviewed, null), null);
  // A proposal of the same rule in place of a hook statement is accepted, so the rule replaces it.
  const choice = { channel: "handling", method: "fixed", rule: { fixed: "0.0.0.0" } };
  const hooked = { ...proposal, choice, evidence: [{ hook: "UPDATE t SET ip = '0.0.0.0'" }] };
  assert.deepEqual(model.keeping({ ...reviewed, choice }, hooked), { decision: hooked, action: "accept" });
  assert.deepEqual(model.keeping({ ...reviewed, choice: { channel: "handling", method: "keep_real" } }, hooked), { decision: hooked, action: "reject" });
  assert.deepEqual(model.keeping({ ...reviewed, choice }, { ...proposal, choice }), { decision: { ...proposal, choice }, action: "reject" });
});

test("a change says what it did, what it replaced and what undo does", () => {
  const fake = { channel: "handling", method: "fake", rule: { faker: "email" } };
  const keep = { channel: "handling", method: "keep_real" };
  const change = (kind, extra = {}) => model.describeChange({ kind, subject: "crm.contacts.email", choice: fake, before: "accepted", replaced: null, ...extra });
  assert.deepEqual(change("change"), { text: "Set crm.contacts.email to Fake (email address)", note: "" });
  assert.deepEqual(change("change", { replaced: { id: 4, choice: keep } }), { text: "Set crm.contacts.email to Fake (email address)", note: "It was Real" });
  assert.equal(change("accept").text, "Accepted Fake (email address) for crm.contacts.email");
  assert.equal(change("reject").text, "Rejected Fake (email address) for crm.contacts.email");
  assert.equal(change("supersede").text, "Took back Fake (email address) from crm.contacts.email");
  assert.equal(change("confirm").text, "Confirmed Fake (email address) for crm.contacts.email");
  assert.equal(change("lock").text, "Lock crm.contacts.email: Fake (email address)");
  // A policy is named by its reason and what it decides, never by its key.
  const policy = model.tablePolicy("crm.vendors", "false_alarm", "Vendors are companies");
  assert.deepEqual(change("change", { subject: "policy/table-crm-vendors-01234567", choice: policy }), {
    text: 'Made the policy "Vendors are companies", which decides False alarm on crm.vendors.*',
    note: "Undo leaves what it decided Outdated",
  });
});

// Following the session

test("a burst of events names the subjects to read again", () => {
  assert.deepEqual(model.touched([]), { keys: [], everything: false });
  assert.deepEqual(model.touched([{ type: "decision.proposed", subject: "crm.a" }, { type: "decision.accepted", subject: "crm.a" }, { type: "question.asked" }]), { keys: ["crm.a"], everything: false });
  for (const type of model.RESHAPING) {
    assert.equal(model.touched([{ type, subject: "crm.a" }]).everything, true, type);
  }
  assert.equal(model.touched([{ type: "decision.accepted", subject: "pattern/temp_*" }]).everything, true);
  assert.equal(model.touched([{ type: "decision.accepted", subject: "policy/pii" }]).everything, true);
  assert.equal(model.touched([{ type: "decision.accepted", subject: "size/qa" }]).everything, false);
  const many = (n) => Array.from({ length: n }, (_, index) => ({ type: "fact.observed", subject: `crm.t${index}` }));
  assert.equal(model.touched(many(40)).everything, false);
  assert.equal(model.touched(many(41)).everything, true);
  assert.equal(model.touched(many(5), 4).everything, true);
});

test("every event type and access event is named once", () => {
  assert.equal(new Set(model.EVENT_TYPES).size, model.EVENT_TYPES.length);
  for (const type of [...model.RESHAPING, ...model.ACCESS_EVENTS]) {
    assert.ok(model.EVENT_TYPES.includes(type), type);
  }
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

// The handling form

test("every handling choice survives the form and comes back the same", () => {
  const choices = [
    { channel: "handling", method: "keep_real" },
    { channel: "handling", method: "fake", rule: { faker: "email" } },
    { channel: "handling", method: "fake", rule: { faker: "name", locale: "gb", unique: true } },
    { channel: "handling", method: "hash", rule: { hash: {} } },
    { channel: "handling", method: "hash", rule: { hash: { length: 32 } } },
    { channel: "handling", method: "scrub", rule: { scrub: ["email", "person"] } },
    { channel: "handling", method: "scrub", rule: { scrub: ["email"], shorten: { characters: 200 } } },
    { channel: "handling", method: "shorten", rule: { shorten: { characters: 200 } } },
    { channel: "handling", method: "null", rule: { null: {} } },
    { channel: "handling", method: "fixed", rule: { fixed: "n/a" } },
    { channel: "handling", method: "fixed", rule: { fixed: "" } },
    { channel: "handling", method: "fixed", rule: { fixed: 0 } },
    { channel: "handling", method: "fixed", rule: { fixed: -2.5 } },
    { channel: "handling", method: "fixed", rule: { fixed: false } },
    { channel: "handling", method: "fixed", rule: { fixed: true } },
    { channel: "handling", method: "fixed", rule: { fixed: null } },
    { channel: "handling", method: "format_preserving", rule: { format_preserving: {} } },
    { channel: "handling", method: "format_preserving", rule: { format_preserving: { luhn: true } } },
    { channel: "handling", method: "expression", rule: { expression: "upper(name)" } },
    { channel: "handling", method: "expression", rule: { expression: "'x'" }, where: "id > 3" },
    { channel: "handling", method: "public_data" },
    { channel: "handling", method: "false_alarm" },
  ];
  for (const choice of choices) {
    const form = model.formFromChoice(choice);
    const made = model.choiceFromForm(form);
    assert.deepEqual(made, { choice }, JSON.stringify(choice));
    assert.equal(model.sameChoice(made.choice, choice), true);
  }
});

test("a blank form starts from the method asked for, with sensible fields", () => {
  const form = model.formFromChoice(null, "fake");
  assert.equal(form.method, "fake");
  assert.equal(form.faker, "name");
  assert.equal(form.length, 16);
  assert.deepEqual(form.scrub, ["email", "phone_number"]);
  assert.deepEqual(model.choiceFromForm(form), { choice: { channel: "handling", method: "fake", rule: { faker: "name" } } });
  assert.equal(model.formFromChoice(undefined).method, "keep_real");
  // A subject nobody has decided opens with nothing picked, and saving asks for a pick.
  assert.equal(model.formFromChoice(null, null).method, null);
  assert.deepEqual(model.choiceFromForm(model.formFromChoice(null, null)), { error: "Choose what the copy holds first." });
  assert.deepEqual(model.choiceFromForm(model.formFromChoice(null, "hash")), { choice: { channel: "handling", method: "hash", rule: { hash: {} } } });
  // A where clause read from the rule itself is kept.
  assert.equal(model.formFromChoice({ channel: "handling", method: "expression", rule: { expression: "x", where: "id > 1" } }).where, "id > 1");
});

test("a form that is missing something says what", () => {
  const blank = (method, fields = {}) => model.choiceFromForm({ ...model.formFromChoice(null, method), ...fields });
  for (const length of [7, 65, 8.5, "", "x"]) {
    assert.match(blank("hash", { length }).error, /whole number from 8 to 64/, String(length));
  }
  assert.deepEqual(blank("hash", { length: "8" }), { choice: { channel: "handling", method: "hash", rule: { hash: { length: 8 } } } });
  assert.match(blank("scrub", { scrub: [] }).error, /at least one kind/);
  for (const characters of [0, 1.5, "", "x"]) {
    assert.match(blank("shorten", { characters }).error, /whole number, at least 1/, String(characters));
    assert.match(blank("scrub", { cut: true, characters }).error, /whole number, at least 1/, String(characters));
  }
  assert.deepEqual(blank("shorten"), { choice: { channel: "handling", method: "shorten", rule: { shorten: { characters: 500 } } } });
  // Unticked, the length says nothing.
  assert.deepEqual(blank("scrub", { characters: "" }).choice.rule, { scrub: ["email", "phone_number"] });
  assert.match(blank("fixed", { fixedType: "number", fixed: "" }).error, /isn't a number/);
  assert.match(blank("fixed", { fixedType: "number", fixed: "ten" }).error, /isn't a number/);
  assert.match(blank("expression", { expression: "  " }).error, /Write the expression/);
  // Text around an expression or a where clause is trimmed.
  assert.deepEqual(blank("expression", { expression: " upper(x) ", where: "  " }), { choice: { channel: "handling", method: "expression", rule: { expression: "upper(x)" } } });
  // Public data's reason is the decision's reasoning, which the form doesn't hold.
  assert.deepEqual(blank("public_data"), { choice: { channel: "handling", method: "public_data" } });
  assert.deepEqual(model.ruleFromForm({ method: "keep_real" }), { rule: null });
});

test("two choices are the same whatever order their fields came in, and whatever defaults they spell out", () => {
  const a = { channel: "handling", method: "fake", rule: { faker: "email", unique: true } };
  const b = { rule: { unique: true, faker: "email" }, method: "fake", channel: "handling" };
  assert.equal(model.sameChoice(a, b), true);
  assert.equal(model.sameChoice({ ...a, rule: { faker: "email", unique: false } }, { ...a, rule: { faker: "email" } }), true);
  assert.equal(model.sameChoice({ channel: "handling", method: "hash", rule: { hash: { length: 16 } } }, { channel: "handling", method: "hash", rule: { hash: {} } }), true);
  assert.equal(model.sameChoice(a, { ...a, rule: { faker: "name", unique: true } }), false);
  assert.equal(model.sameChoice({ channel: "handling", method: "hash", rule: { hash: { length: 32 } } }, { channel: "handling", method: "hash", rule: { hash: {} } }), false);
  assert.equal(model.sameChoice({ channel: "handling", method: "fixed", rule: { fixed: 0 } }, { channel: "handling", method: "fixed", rule: { fixed: "0" } }), false);
  assert.equal(model.sameChoice({ channel: "handling", method: "scrub", rule: { scrub: ["a", "b"] } }, { channel: "handling", method: "scrub", rule: { scrub: ["b", "a"] } }), false);
});

test(
  "a fixed null and a fixed false are different choices",
  () => {
    const fixed = (value) => ({ channel: "handling", method: "fixed", rule: { fixed: value } });
    assert.equal(model.sameChoice(fixed(null), fixed(false)), false);
    assert.equal(model.sameChoice(fixed(null), { channel: "handling", method: "fixed", rule: {} }), false);
  },
);

test("the path to a subject names its table's source only when asked, and only when known", () => {
  const tree = model.buildTree(
    [
      summary("crm.contacts", "table", null, { source: "billing" }),
      summary("crm.contacts.email", "column", "crm.contacts"),
      summary("crm.leads.id", "column", "crm.leads"),
    ],
    2,
  );
  const email = tree.nodes.get("crm.contacts.email");
  assert.deepEqual(model.crumbs(email), ["crm", "contacts"]);
  assert.deepEqual(model.crumbs(email, true), ["billing", "crm", "contacts"]);
  assert.deepEqual(model.crumbs(tree.nodes.get("crm.contacts"), true), ["billing", "crm"]);
  // A table whose source the session hasn't learned shows without one.
  assert.deepEqual(model.crumbs(tree.nodes.get("crm.leads.id"), true), ["crm", "leads"]);
  // A database is above every table, so it has no source of its own.
  assert.deepEqual(model.crumbs(tree.nodes.get("crm.contacts").parent, true), []);
});

test("a proposed handling says why: the judge's verdict and why that kind gets it", () => {
  const verdict = { id: 41, fact: { fact: "verdict", kind: "free_text", confidence: 0.875, agreed: 2, calls: 3, model: "judge-small" } };
  assert.equal(
    model.whySuggested(verdict).text,
    "The judge read this as free text." +
      " Free text can mention anyone, so the emails, phone numbers, names and addresses found in it are replaced.",
  );
  const noted = { id: 43, fact: { ...verdict.fact, usage: true } };
  assert.match(model.whySuggested(noted).text, /^The judge read this as free text\. It also weighed a note on how the application uses this\. /);
  // The numbers stay in the tooltip.
  assert.equal(model.whySuggested(verdict).title, "judge-small, 88% sure, 2 of 3 calls agreed");
  const none = { id: 7, fact: { fact: "verdict", kind: "none", confidence: 1, agreed: 3, calls: 3, model: "judge-small" } };
  assert.match(model.whySuggested(none).text, /^The judge found nothing personal\. It holds nothing personal, so its real values can stay\.$/);
  // The judge's own reason, when it gave one, says why in place of the numbers.
  const reasoned = { id: 42, fact: { ...verdict.fact, reason: "Long notes written by staff" } };
  assert.equal(
    model.whySuggested(reasoned).text,
    "The judge read this as free text: Long notes written by staff." +
      " Free text can mention anyone, so the emails, phone numbers, names and addresses found in it are replaced.",
  );
  // No internal ids, and no repeat of the choice the proposal's own line names.
  for (const each of [verdict, reasoned, none]) {
    assert.doesNotMatch(model.whySuggested(each).text, /fact \d|event \d|Proposed:/);
  }
  assert.match(model.whySuggested({ id: 1, fact: { ...reasoned.fact, reason: "Addresses at many domains." } }).text, /domains\. Free text/);
  assert.match(model.describeFact(reasoned.fact), /: Long notes written by staff$/);
  for (const kind of ["person", "email", "phone_number", "address", "national_id", "payment_card", "date_of_birth", "ip_address", "credential"]) {
    const each = { id: 1, fact: { ...verdict.fact, kind } };
    assert.doesNotMatch(model.whySuggested(each).text, /holds nothing personal/);
  }
});

test("a verdict suggests a handling, narrowed by the column's name", () => {
  const fake = (faker) => ({ channel: "handling", method: "fake", rule: { faker } });
  assert.deepEqual(model.suggestHandling("person"), fake("name"));
  assert.deepEqual(model.suggestHandling("person", "first_name"), fake("first_name"));
  assert.deepEqual(model.suggestHandling("person", "Surname"), fake("last_name"));
  assert.deepEqual(model.suggestHandling("person", "last_name"), fake("last_name"));
  assert.deepEqual(model.suggestHandling("person", "username"), fake("user_name"));
  assert.deepEqual(model.suggestHandling("person", "employer"), fake("company"));
  assert.deepEqual(model.suggestHandling("email", "contact"), fake("email"));
  assert.deepEqual(model.suggestHandling("phone_number"), fake("phone_number"));
  assert.deepEqual(model.suggestHandling("address"), fake("street_address"));
  assert.deepEqual(model.suggestHandling("address", "home_town"), fake("city"));
  assert.deepEqual(model.suggestHandling("address", "zip"), fake("postcode"));
  assert.deepEqual(model.suggestHandling("national_id"), fake("national_id"));
  assert.deepEqual(model.suggestHandling("payment_card"), fake("credit_card"));
  assert.deepEqual(model.suggestHandling("date_of_birth"), fake("date_of_birth"));
  assert.deepEqual(model.suggestHandling("ip_address"), fake("ipv4"));
  assert.deepEqual(model.suggestHandling("credential"), { channel: "handling", method: "hash", rule: { hash: {} } });
  assert.deepEqual(model.suggestHandling("free_text"), { channel: "handling", method: "scrub", rule: { scrub: ["email", "phone_number", "person", "address"] } });
  assert.equal(model.suggestHandling("none"), null);
  assert.equal(model.suggestHandling("location"), null);
  for (const [kind, said] of [["none", "No signs"], ["public_text", "Published text"], ["generated", "Made by software"], ["user_text", "Text users published"], ["unclear", "Can't tell"]]) {
    assert.equal(model.suggestHandling(kind), null);
    assert.equal(model.describeJudged(kind), said);
  }
  assert.equal(model.describeJudged("free_text"), "Likely free text");
  assert.equal(model.describeJudged(null), "Not read yet");
  assert.equal(model.describeJudged(null, true), "Empty");
  assert.equal(model.judgedNoun("generated"), "values software makes");
  assert.match(model.whySuggested({ fact: { fact: "verdict", kind: "unclear", confidence: 0.4, agreed: 1, calls: 1, model: "m" } }).text, /couldn't tell what this holds\. A person decides/);
  // Every suggestion is one the form can show and send back unchanged.
  for (const kind of ["person", "email", "address", "credential", "free_text"]) {
    const choice = model.suggestHandling(kind);
    assert.deepEqual(model.choiceFromForm(model.formFromChoice(choice)), { choice });
    if (choice.rule.faker !== undefined) {
      assert.ok(model.FAKERS.includes(choice.rule.faker), choice.rule.faker);
    }
  }
});

// Sizes and table patterns

test("sizes come with their choice, proposal and the sizes that extend them, by name", () => {
  const sizes = (seeds, extra = {}) => ({ decided: { sizes: HUMAN }, choices: { sizes: { channel: "sizes", seeds, ...extra } } });
  const found = model.sizesOf([
    summary("size/qa", "size", null, sizes({ "crm.contacts": "id < 100" })),
    summary("size/dev", "size", null, sizes({}, { extends: "qa" })),
    summary("size/ci", "size", null, sizes({}, { extends: "qa" })),
    summary("size/empty", "size", null),
    summary("size/new", "size", null, { proposals: [{ channel: "sizes", seeds: {} }] }),
  ]);
  assert.deepEqual(
    found.map((size) => [size.name, size.choice?.extends ?? null, size.extendedBy, size.proposal === null]),
    [
      ["ci", "qa", [], true],
      ["dev", "qa", [], true],
      ["new", null, [], false],
      ["qa", null, ["dev", "ci"], true],
    ],
  );
  assert.equal(found[3].key, "size/qa");
  assert.equal(found[3].decision.by, HUMAN);
  assert.equal(found[2].choice, null);
});

// The largest tables of a size

const inSize = (table, bytes, extra = {}) => ({
  table,
  rows: bytes === null ? null : bytes / 10,
  bytes,
  share: null,
  full_rows: 1000,
  full_bytes: 10000,
  certainty: "estimated",
  why: "whole",
  reasons: [],
  condition: null,
  basis: null,
  needs_fallback: [],
  dropped: [],
  shortened: [],
  unmeasured: [],
  ...extra,
});

test("a size being edited goes to the session without the conditions nobody typed yet", () => {
  assert.deepEqual(model.draftChoice({ extends: "", seeds: { "crm.a": "id < 9", "crm.b": "" }, follow: null, on_missing: null }), { seeds: { "crm.a": "id < 9" } });
  assert.deepEqual(model.draftChoice({ extends: "all", seeds: {}, follow: ["a -> b.c"], on_missing: null }), { seeds: {}, extends: "all", follow: ["a -> b.c"] });
});

test("a changed size says what it was, when that reads differently", () => {
  assert.deepEqual(model.changedBytes(4.1e9, 11.8e9), { now: "4.1 GB", was: "11.8 GB" });
  assert.deepEqual(model.changedBytes(4.1e9, 4.1e9 + 1), { now: "4.1 GB", was: null });
  assert.deepEqual(model.changedBytes(512, 2.5e14), { now: "512 bytes", was: "250 TB" });
  assert.deepEqual(model.changedBytes(null, 1.5e6), { now: "Not known", was: "1.5 MB" });
  assert.deepEqual(model.changedBytes(1500, undefined), { now: "1.5 kB", was: null });
  assert.deepEqual(model.changedRows(1200, null), { now: "1,200", was: null });
  assert.deepEqual(model.changedRows(1200, 91000), { now: "1,200", was: "91,000" });
});

test("a share of nearly nothing isn't 0%", () => {
  assert.deepEqual([null, 0, 0.004, 0.425, 1].map(model.shareWords), ["", "0%", "under 1%", "43%", "100%"]);
});

test("only a number that rests on something nobody counted is marked", () => {
  assert.equal(model.doubt(inSize("crm.a", 10)), null);
  assert.equal(model.doubt(inSize("crm.a", 10, { certainty: "counted" })), null);
  assert.equal(model.doubt(inSize("crm.a", null, { certainty: "unknown" })).label, "Not known");
  assert.deepEqual(model.doubt(inSize("crm.a", 10, { certainty: "guess", basis: "nobody counted 14 days" })), { label: "Guess", why: "Nobody counted 14 days." });
  assert.equal(model.doubt(inSize("crm.a", 10, { certainty: "guess" })).why, "It rests on something nobody counted.");
});

test("each reason a table has rows reads as the rule behind it", () => {
  const reason = (why, extra = {}) => ({ why, rows: 5, parent: null, child: null, ...extra });
  const edge = { parent: "crm.contacts", child: "crm.leads.contact_id" };
  const cases = [
    [reason("whole"), "fail", "Copied whole", null],
    [reason("whole", edge), "fail", "Copied whole, for leads.contact_id", edge.child],
    [reason("condition"), "fail", "Its condition", null],
    [reason("child", edge), "fail", "Comes with contacts", edge.child],
    [reason("parent", edge), "fail", "leads.contact_id refers to it", edge.child],
    [reason("unselected"), "fail", "Nothing selects it, so the build stops", null],
    [reason("unselected"), "none", "Nothing selects it, so it is copied empty", null],
    [reason("unselected"), "all", "Nothing selects it, so it is copied whole", null],
    [reason("unselected"), "other", "Nothing selects it", null],
    [reason("empty"), "fail", "Copy empty", null],
    [reason("left_out"), "fail", "Don't copy", null],
  ];
  for (const [given, unselected, text, column] of cases) {
    assert.deepEqual(model.reasonWords(given, unselected), { text, column });
  }
  assert.equal(model.reasonWords(reason("parent"), "fail").text, " refers to it");
  assert.equal(model.reasonWords(reason("child"), "fail").text, "Comes with ");
});

test("rows that a condition leaves out and a reference brings back are said", () => {
  const picks = (rows) => ({ reasons: [{ why: "condition", rows, parent: null, child: null }] });
  assert.equal(model.broughtBack(inSize("crm.a", 13000, picks(100))), "Its condition picks 100 rows. Other tables bring in 1,200 more.");
  assert.equal(model.broughtBack(inSize("crm.a", 13000, picks(0))), "Its condition picks no rows. Other tables bring in 1,300.");
  assert.equal(model.broughtBack(inSize("crm.a", 1000, picks(100))), null);
  assert.equal(model.broughtBack(inSize("crm.a", 1000, picks(null))), null);
  assert.equal(model.broughtBack(inSize("crm.a", null, picks(100))), null);
  assert.equal(model.broughtBack(inSize("crm.a", 1000)), null);
});

test("rows that a missing parent leaves out are said", () => {
  assert.equal(model.droppedWords(inSize("crm.a", 10)), null);
  assert.equal(model.droppedWords(inSize("crm.a", 10, { dropped: ["crm.a.lead_id"] })), "Rows whose lead_id names a row that isn't copied are dropped.");
  assert.equal(model.droppedWords(inSize("crm.a", 10, { dropped: ["crm.a.lead_id", "crm.a.owner_id"] })), "Rows whose lead_id and owner_id name a row that isn't copied are dropped.");
});

test("a table's condition keeps the name the size already gives it", () => {
  assert.equal(model.seedNaming({ "*": "TRUE", contacts: "id < 9" }, "crm.contacts"), "contacts");
  assert.equal(model.seedNaming({ "CRM.Contacts": "id < 9" }, "crm.contacts"), "CRM.Contacts");
  assert.equal(model.seedNaming({ contacts: "FALSE", "crm.contacts": "TRUE" }, "crm.contacts"), "crm.contacts");
  assert.equal(model.seedNaming({ "crm.*": "TRUE", tacts: "TRUE" }, "crm.contacts"), null);
});

test("only an event an estimate reads asks for it again", () => {
  const moves = (event, channels = []) => model.movesEstimate(event, new Set(channels));
  for (const fact of ["volume", "count", "shape", "structure", "reference", "core", "seed", "log"]) {
    assert.ok(moves({ type: "fact.observed", subject: "crm.a", fact: { fact } }), fact);
  }
  for (const fact of ["verdict", "label", "distinct"]) {
    assert.ok(!moves({ type: "fact.observed", subject: "crm.a.b", fact: { fact } }), fact);
  }
  assert.ok(moves({ type: "fact.contradicted", subject: "crm.a", fact: 4 }));
  assert.ok(moves({ type: "fact.observed", subject: "crm.a", fact: 4 }));
  assert.ok(moves({ type: "subject.renamed", subject: "crm.a" }));
  for (const type of ["question.asked", "inquiry.ended", "lock.placed", "decision.confirmed", "decision.flagged_stale"]) {
    assert.ok(!moves({ type, subject: "size/qa" }, ["sizes"]), type);
  }
  assert.ok(moves({ type: "decision.accepted", subject: "size/qa" }));
  assert.ok(moves({ type: "decision.superseded", subject: "pattern/tmp_*" }));
  assert.ok(moves({ type: "decision.proposed", subject: "crm.a", choice: { channel: "disposition" } }, ["handling"]));
  assert.ok(!moves({ type: "decision.proposed", subject: "crm.a.b", choice: { channel: "handling" } }, ["relations"]));
  // A rule can shorten the column's text once it is accepted.
  assert.ok(moves({ type: "decision.accepted", subject: "crm.a.b" }, ["handling"]));
  assert.ok(!moves({ type: "decision.accepted", subject: "crm.a.b" }, ["label"]));
  assert.ok(moves({ type: "decision.accepted", subject: "crm.a.b" }, ["handling", "relations"]));
  assert.ok(moves({ type: "decision.accepted", subject: "crm.a.b" }));
});

test("a table says which shortened columns its size counts", () => {
  assert.equal(model.shortenedWords(inSize("crm.a", 10)), null);
  assert.equal(model.shortenedWords(inSize("crm.a", 10, { shortened: ["crm.a.body", "crm.a.trace"] })), "Counts body and trace shortened.");
  assert.equal(
    model.shortenedWords(inSize("crm.a", 10, { shortened: ["crm.a.body"], unmeasured: ["crm.a.note"] })),
    "Counts body shortened. Counts note at full length, since the survey can't tell what shortening saves.",
  );
});

test("sizes side by side have a row a table, by the most it takes in any of them", () => {
  const first = { tables: [inSize("crm.a", 500), inSize("crm.b", 100), inSize("crm.d", null, { full_bytes: null }), inSize("crm.c", null, { full_bytes: null })] };
  const second = { tables: [inSize("crm.b", 900), inSize("crm.e", 0)] };
  const rows = model.compareSizes([first, null, second]);
  assert.deepEqual(rows.map((row) => [row.table, row.cells.map((cell) => cell?.bytes)]), [
    ["crm.b", [100, undefined, 900]],
    ["crm.a", [500, undefined, undefined]],
    ["crm.e", [undefined, undefined, 0]],
    ["crm.c", [null, undefined, undefined]],
    ["crm.d", [null, undefined, undefined]],
  ]);
  assert.deepEqual([rows[0].fullRows, rows[0].fullBytes], [1000, 10000]);
});

test("a size's window is the days every seed looks back, when they agree", () => {
  assert.equal(model.windowOf({ "crm.orders": "created_at > now() - INTERVAL '30 days'" }), 30);
  assert.equal(model.windowOf({ "crm.orders": "created_at > now() - INTERVAL 30 DAY", "crm.leads": "DATEADD(day, -30, GETDATE()) < at" }), 30);
  assert.equal(model.windowOf({ "crm.orders": "INTERVAL 30 DAY", "crm.leads": "INTERVAL 7 DAY" }), null);
  assert.equal(model.windowOf({ "crm.orders": "id < 100" }), null);
  assert.equal(model.windowOf({}), null);
  assert.equal(model.windowOf(undefined), null);
});

test("setting a window rewrites every seed's interval in days", () => {
  assert.deepEqual(model.withWindow({ "crm.orders": "created_at > now() - INTERVAL 30 DAY", "crm.leads": "id < 100" }, 7), {
    "crm.orders": "created_at > now() - INTERVAL 7 DAY",
    "crm.leads": "id < 100",
  });
  assert.deepEqual(model.withWindow({ "crm.orders": "DATEADD(day, -30, GETDATE()) < at" }, 7), { "crm.orders": "DATEADD(day, -7, GETDATE()) < at" });
});

test(
  "setting a window keeps a quoted PostgreSQL interval quoted",
  () => {
    const seeds = { "crm.orders": "created_at > now() - INTERVAL '30 days'" };
    assert.deepEqual(model.withWindow(seeds, 7), { "crm.orders": "created_at > now() - INTERVAL '7 days'" });
    assert.equal(model.windowOf(model.withWindow(seeds, 7)), 7);
  },
);

test("table patterns come with their glob, decision and proposal, by glob", () => {
  const exclude = { disposition: { channel: "disposition", disposition: "exclude" } };
  const found = model.patternsOf([
    summary("pattern/temp_*", "pattern", null, { decided: { disposition: HUMAN }, choices: exclude }),
    summary("pattern/audit_*", "pattern", null, { proposals: [{ channel: "disposition", disposition: "exclude" }] }),
    summary("pattern/gone_*", "pattern", null),
  ]);
  assert.deepEqual(
    found.map((pattern) => [pattern.glob, pattern.decision?.choice.disposition ?? null, pattern.proposal?.choice.disposition ?? null]),
    [
      ["audit_*", null, "exclude"],
      ["temp_*", "exclude", null],
    ],
  );
});

test("dead tables are offered as patterns only when the glob matches nothing alive", () => {
  const cutoff = new Date("2026-06-01T00:00:00Z");
  const table = (name, written, extra = {}) => ({ table: `crm.${name}`, written, disposition: "keep", covered: null, ...extra });
  const tables = [
    table("audit_2019", "2025-01-01T00:00:00Z"),
    table("audit_2020", "2025-03-01T00:00:00Z"),
    table("orders_bak", "2024-01-01T00:00:00Z"),
    table("contacts_bak", "2024-02-01T00:00:00Z"),
    table("contacts_old", "2024-02-01T00:00:00Z", { disposition: "exclude" }),
    table("temp_a", "2024-01-01T00:00:00Z"),
    table("temp_b", "2024-01-01T00:00:00Z"),
    table("temp_c", "2026-11-01T00:00:00Z"),
    table("orders", "2026-12-01T00:00:00Z"),
    table("never", null),
  ];
  assert.deepEqual(model.deadPatterns(tables, cutoff), [
    { glob: "*_bak", tables: ["crm.contacts_bak", "crm.orders_bak"], newest: "2024-02-01T00:00:00Z" },
    { glob: "audit_*", tables: ["crm.audit_2019", "crm.audit_2020"], newest: "2025-03-01T00:00:00Z" },
  ]);
  // A table goes in one pattern only: the larger group takes it.
  const overlapping = [...tables, table("audit_bak", "2024-03-01T00:00:00Z")];
  assert.deepEqual(
    model.deadPatterns(overlapping, cutoff).map((group) => [group.glob, group.tables.length]),
    [["*_bak", 3]],
  );
  // A table a pattern already covers is not offered again.
  assert.deepEqual(model.deadPatterns([table("x_1", "2024-01-01", { covered: { glob: "x_*" } }), table("x_2", "2024-01-01")], cutoff), []);
});

test("a size copies its own seeds over those of the sizes it extends", () => {
  const size = (name, seeds, extended) => ({ name, choice: { channel: "sizes", seeds, ...(extended ? { extends: extended } : {}) } });
  const sizes = [
    size("qa", { "crm.contacts": "id < 1000", "crm.orders": "true" }),
    size("dev", { "crm.contacts": "id < 100" }, "qa"),
    { name: "proposed", choice: null },
    size("loop", { "crm.a": "true" }, "loop"),
  ];
  // A seed for the same table replaces the base size's; the rest come through the chain.
  assert.deepEqual(model.seedsWithBase({ "crm.notes": "true" }, "dev", sizes), {
    "crm.contacts": "id < 100",
    "crm.orders": "true",
    "crm.notes": "true",
  });
  assert.deepEqual(model.seedsWithBase({ "crm.contacts": "id < 5" }, "qa", sizes), { "crm.contacts": "id < 5", "crm.orders": "true" });
  // No base, a base with no accepted decision, an unknown one, and a loop.
  assert.deepEqual(model.seedsWithBase({ a: "1" }, "", sizes), { a: "1" });
  assert.deepEqual(model.seedsWithBase({ a: "1" }, "proposed", sizes), { a: "1" });
  assert.deepEqual(model.seedsWithBase({ a: "1" }, "gone", sizes), { a: "1" });
  assert.deepEqual(model.seedsWithBase({}, "loop", sizes), { "crm.a": "true" });
  assert.deepEqual(model.seedsWithBase({}, "qa", [{ name: "qa", choice: { channel: "sizes" } }]), {});
});

test("unseeded tables are the kept ones with a volume and no seed, largest first", () => {
  const tables = [
    { key: "crm.contacts", rows: 10 },
    { key: "crm.orders", rows: 5000 },
    { key: "crm.leads", rows: 5000 },
    { key: "crm.audit_2019", rows: 900 },
    { key: "crm.unknown", rows: null },
    { key: "shop.customers", rows: 70 },
  ];
  assert.deepEqual(
    model.unseeded(tables, { "crm.contacts": "id < 10", "audit_*": "true" }).map((table) => table.key),
    ["crm.leads", "crm.orders", "shop.customers"],
  );
  assert.deepEqual(
    model.unseeded(tables, undefined).map((table) => table.key),
    ["crm.leads", "crm.orders", "crm.audit_2019", "shop.customers", "crm.contacts"],
  );
});

// Sources and restart help

test("each source lists the connection variables the server lacks", () => {
  const survey = {
    sources: [
      { name: "crm", variables: [{ name: "CRM_URL", set: true }, { name: "CRM_PASSWORD", set: false }] },
      { name: "shop", variables: [] },
    ],
  };
  assert.deepEqual(model.sourcesOf(survey), [
    { name: "crm", variables: survey.sources[0].variables, unset: ["CRM_PASSWORD"] },
    { name: "shop", variables: [], unset: [] },
  ]);
  assert.deepEqual(model.sourcesOf(null), []);
  assert.deepEqual(model.sourcesOf({}), []);
});

test("Markdown becomes headings, paragraphs, lists and code blocks, never HTML", () => {
  const text = [
    "# Restart the session",
    "",
    "Run the command below",
    "from the repo.",
    "",
    "```",
    "make restart",
    "  --now",
    "```",
    "- one",
    "  carried on",
    "- two",
    "1. first",
    "2) second",
    "After the list.",
    "### <b>Note</b>",
    "```",
    "never closed",
  ].join("\n");
  assert.deepEqual(model.markdownBlocks(text), [
    { type: "h", level: 1, text: "Restart the session" },
    { type: "p", text: "Run the command below from the repo." },
    { type: "code", text: "make restart\n  --now" },
    { type: "ul", items: ["one carried on", "two"] },
    { type: "ol", items: ["first", "second"] },
    { type: "p", text: "After the list." },
    { type: "h", level: 3, text: "<b>Note</b>" },
    { type: "code", text: "never closed" },
  ]);
  assert.deepEqual(model.markdownBlocks("a\r\nb"), [{ type: "p", text: "a b" }]);
  assert.deepEqual(model.markdownBlocks(""), []);  // Spaces after a marker are dropped, however many.
  assert.deepEqual(model.markdownBlocks("##    Spaced\n-   item"), [
    { type: "h", level: 2, text: "Spaced" },
    { type: "ul", items: ["item"] },
  ]);
});

test("Markdown reads a long run of spaces in linear time", () => {
  // Markers, long runs of whitespace and a line separator: input that makes a pattern whose
  // parts can take the same spaces try each way of splitting them.
  const spaces = " ".repeat(50_000);
  const text = [`#${spaces}\u2028x`, `-${spaces}\u2028x`, `1.${spaces}\u2028x`, `${spaces}-`, `#######${spaces}`].join("\n");
  const started = performance.now();
  const blocks = model.markdownBlocks(text);
  assert.ok(performance.now() - started < 250, "parsing took too long");
  assert.deepEqual(blocks.map((block) => block.type), ["h", "ul", "ol", "p"]);
});

test("a line of Markdown splits into plain text and inline code", () => {
  assert.deepEqual(model.inlines("Run `make restart` now"), [
    { code: false, text: "Run " },
    { code: true, text: "make restart" },
    { code: false, text: " now" },
  ]);
  assert.deepEqual(model.inlines("`a``b`"), [
    { code: true, text: "a" },
    { code: true, text: "b" },
  ]);
  assert.deepEqual(model.inlines("an ` unclosed"), [{ code: false, text: "an ` unclosed" }]);
  assert.deepEqual(model.inlines(""), []);
});

// The row preview

test("a grid cell shows its value on one line, and says why when it has none", () => {
  assert.deepEqual(model.cellView(undefined), { kind: "omitted", text: "too large to send", standIn: false });
  assert.deepEqual(model.cellView(null), { kind: "omitted", text: "too large to send", standIn: false });
  assert.deepEqual(model.cellView({ value: null, withheld: "expression" }), { kind: "withheld", text: "runs in the source", standIn: false });
  assert.deepEqual(model.cellView({ value: null, error: "bad faker" }), { kind: "error", text: "the rule failed: bad faker", standIn: false });
  assert.deepEqual(model.cellView({ value: null }), { kind: "null", text: "empty", standIn: false });
  assert.deepEqual(model.cellView({ value: "ana@example.com", stand_in: true }), { kind: "text", text: "ana@example.com", standIn: true });
  assert.deepEqual(model.cellView({ value: "two\n  lines" }), { kind: "text", text: "two lines", standIn: false });
  const long = "x".repeat(1500);
  assert.deepEqual(model.cellView({ value: long }), { kind: "text", text: "x".repeat(80), size: "1.5k chars", standIn: false });
  assert.deepEqual(model.cellView({ value: '{"a": 1, "b": 2, "c": 3, "d": 4}' }), {
    kind: "json",
    badge: "{ 4 keys }",
    text: "a, b, c",
    standIn: false,
    json: { a: 1, b: 2, c: 3, d: 4 },
  });
  assert.deepEqual(model.cellView({ value: "[1, 2]", stand_in: true }), { kind: "json", badge: "[ 2 items ]", text: "", standIn: true, json: [1, 2] });
  assert.deepEqual(model.cellView({ value: "{not json" }), { kind: "text", text: "{not json", standIn: false });
});

test("sizes and JSON values read as the preview wants them", () => {
  assert.equal(model.sizeLabel(999), "999 chars");
  assert.equal(model.sizeLabel(1000), "1.0k chars");
  assert.equal(model.sizeLabel(2500000), "2.5M chars");
  assert.deepEqual(model.parseJson(' {"a": 1}'), { a: 1 });
  assert.equal(model.parseJson("12"), undefined);
  assert.equal(model.parseJson("null"), undefined);
  assert.equal(model.parseJson(12), undefined);
  assert.equal(model.parseJson("[oops"), undefined);
});

const PREVIEW = [
  { name: "id", method: "keep_real", proposed: false },
  { name: "email", method: "fake", proposed: false },
  { name: "name", method: "keep_real", proposed: true },
  { name: "bio", method: "public_data", proposed: false },
  { name: "flag", method: "false_alarm", proposed: false },
  { name: "ssn", method: "hash", proposed: true },
];

test("the grid shows every column, or with only columns that change, those a rule changes", () => {
  const names = (only, rules) => model.previewColumns(PREVIEW, only, rules).map(({ column, index }) => `${index}:${column.name}`);
  const all = ["0:id", "1:email", "2:name", "3:bio", "4:flag", "5:ssn"];
  assert.deepEqual(names(false, "spec"), all);
  assert.deepEqual(names(true, "none"), all);
  // As the spec stands, a proposal changes nothing, so only the spec's own rules count.
  assert.deepEqual(names(true, "spec"), ["1:email", "5:ssn"]);
});

test(
  "with proposals accepted, only columns that change keeps the columns the spec's rules change",
  () => {
    const names = model.previewColumns(PREVIEW, true, "proposals").map(({ column }) => column.name);
    assert.deepEqual(names, ["email", "name", "ssn"]);
  },
);

test("arrow keys move around the grid and stop at its edges", () => {
  const at = { row: 1, column: 1 };
  assert.deepEqual(model.moveCell(at, "ArrowUp", 3, 4), { row: 0, column: 1 });
  assert.deepEqual(model.moveCell(at, "ArrowDown", 3, 4), { row: 2, column: 1 });
  assert.deepEqual(model.moveCell(at, "ArrowLeft", 3, 4), { row: 1, column: 0 });
  assert.deepEqual(model.moveCell(at, "ArrowRight", 3, 4), { row: 1, column: 2 });
  assert.deepEqual(model.moveCell(at, "Home", 3, 4), { row: 1, column: 0 });
  assert.deepEqual(model.moveCell(at, "End", 3, 4), { row: 1, column: 3 });
  assert.deepEqual(model.moveCell({ row: 0, column: 0 }, "ArrowUp", 3, 4), { row: 0, column: 0 });
  assert.deepEqual(model.moveCell({ row: 2, column: 3 }, "ArrowRight", 3, 4), { row: 2, column: 3 });
  assert.deepEqual(model.moveCell({ row: 2, column: 3 }, "ArrowDown", 3, 4), { row: 2, column: 3 });
  assert.equal(model.moveCell(at, "Enter", 3, 4), at);
  assert.equal(model.moveCell(at, "ArrowDown", 0, 4), at);
  assert.equal(model.moveCell(at, "ArrowDown", 3, 0), at);
});

test("the preview's note says what the switches show, and a column's rule reads in the page's words", () => {
  assert.equal(model.previewNote("real", "none"), "These are real values: the source's rows before any rule.");
  assert.match(model.previewNote("real", "spec"), /the rows as decided so far\.$/);
  assert.match(model.previewNote("synthetic", "proposals"), /every open suggestion accepted\. .*italic is synthetic/);
  const words = ([method, rule]) => model.ruleWords({ name: "x", method, rule });
  const said = [
    [null, "no rule", "Real"],
    ["public_data", "public data", "Public data"],
    ["fake", "faker `ipv4`", "Fake (IP address)"],
    ["fake", "faker `email`", "Fake (email address)"],
    ["scrub", "scrub `email, phone_number`", "Clean text (email, phone number)"],
    ["fixed", "fixed `a_b`", "Same value (a_b)"],
    ["format_preserving", "format_preserving", "Keep the format"],
    ["paths", "paths (`$.user.ip`, `$.user.email`)", "Rules for $.user.ip, $.user.email"],
  ];
  assert.deepEqual(said.map(words), said.map((each) => each[2]));
});

// Budgets and claims

test("a budget reads as its limits an hour", () => {
  assert.equal(model.describeBudget(null), "no limit");
  assert.equal(model.describeBudget(undefined), "no limit");
  assert.equal(model.describeBudget({}), "no limit");
  assert.equal(model.describeBudget({ inquiries: null, rows: null, judge_calls: null }), "no limit");
  assert.equal(model.describeBudget({ inquiries: 60, judge_calls: 500 }), "60 inquiries, 500 judge calls an hour");
  assert.equal(model.describeBudget({ inquiries: 0, rows: 1000, judge_calls: 5 }), "0 inquiries, 1000 rows, 5 judge calls an hour");
});

test("a claim's minutes left are whole and never negative", () => {
  const now = new Date("2026-12-12T10:00:00Z");
  assert.equal(model.minutesLeft("2026-12-12T10:30:00Z", now), 30);
  assert.equal(model.minutesLeft("2026-12-12T10:00:40Z", now), 1);
  assert.equal(model.minutesLeft("2026-12-12T10:00:20Z", now), 0);
  assert.equal(model.minutesLeft("2026-12-12T09:00:00Z", now), 0);
});

test("a claim holds its own subject and what is inside it", () => {
  const claims = [
    { subject: "crm.contacts", by: HUMAN },
    { subject: "crm.leads.payload", by: AGENT },
  ];
  assert.equal(model.claimOn(claims, "crm.contacts"), claims[0]);
  assert.equal(model.claimOn(claims, "crm.contacts.email"), claims[0]);
  assert.equal(model.claimOn(claims, "crm.leads.payload:$.city"), claims[1]);
  assert.equal(model.claimOn(claims, "crm.contactsx"), null);
  assert.equal(model.claimOn(claims, "shop.orders"), null);
  assert.equal(model.claimOn(null, "crm.contacts"), null);
  assert.equal(model.claimOn(undefined, "crm.contacts"), null);
});

test(
  "a claim on a column shows on its table too, as the session counts overlaps",
  () => {
    const claims = [{ subject: "crm.contacts.email", by: HUMAN }];
    assert.equal(model.claimOn(claims, "crm.contacts"), claims[0]);
    assert.equal(model.claimOn(claims, "crm.contacts.name"), null);
  },
);

// Speed

test("a survey of 5,000 columns builds and shows fast", () => {
  const summaries = bigSurvey();
  assert.equal(summaries.filter((s) => s.kind === "column").length, 5000);
  let started = performance.now();
  const tree = model.buildTree(summaries, 3);
  const built = performance.now() - started;
  assert.deepEqual(model.statusCounts(tree), { question: 0, stale: 0, proposed: 100, unresolved: 0, unreviewed: 4900, accepted: 500, adopted: 0, excluded: 0 });

  const timed = (view, open, shown = new Map()) => {
    const begun = performance.now();
    const rows = rowsOf(tree, view, open, shown);
    return [rows, performance.now() - begun];
  };
  const [closed, closedTime] = timed({}, []);
  assert.deepEqual(labels(closed), ["db0", "db1"]);
  // Every node open: each list still shows a page at most.
  const [opened, openTime] = timed({}, [...tree.nodes.keys()]);
  assert.equal(opened.length, 2 + 10 + 500 + 5000);
  // A filter by name opens the way to every match.
  const [found, foundTime] = timed({ q: "*.col9", show: ["proposed"] }, []);
  assert.equal(found.length, 2 + 10 + 100 + 100);
  assert.ok(found.filter((row) => row.node.level === "column").every((row) => row.node.status === "proposed" && row.label === "col9"));
  const [glob, globTime] = timed({ q: "db1.schema4.*", show: ["accepted", "unreviewed", "proposed"] }, []);
  // The tables match too, so they stay closed.
  assert.equal(glob.length, 1 + 1 + 50);
  started = performance.now();
  for (let n = 0; n < 10; n += 1) {
    model.buildTree(summaries, 3);
  }
  const rebuild = (performance.now() - started) / 10;
  const times = { built, rebuild, closedTime, openTime, foundTime, globTime };
  for (const [name, time] of Object.entries(times)) {
    assert.ok(time < 500, `${name} took ${time} ms`);
  }
  console.log(`5,000 columns: ${JSON.stringify(Object.fromEntries(Object.entries(times).map(([k, v]) => [k, Math.round(v * 10) / 10])))} ms`);
});

test("a proposal's supporters are named after its proposer", () => {
  const ben = { id: "ben@example.com", kind: "human" };
  const bot = { id: "mapper", kind: "agent", sponsor: "ana@example.com" };
  assert.equal(model.describeSupporters([]), null);
  assert.equal(model.describeSupporters(undefined), null);
  assert.equal(model.describeSupporters([ben]), "Also suggested by ben@example.com.");
  assert.equal(model.describeSupporters([ben, bot, ben]), "Also suggested by ben@example.com, the agent mapper acting for ana@example.com and ben@example.com.");
});

test("a table's time column is the newest one found", () => {
  const records = [
    { id: 1, contradicted: false, fact: { fact: "time", column: "old" } },
    { id: 3, contradicted: true, fact: { fact: "time", column: "gone" } },
    { id: 2, contradicted: false, fact: { fact: "time", column: "created_at", indexed: true } },
    { id: 4, contradicted: false, fact: { fact: "volume", rows: 1 } },
  ];
  const fact = model.timeFact(records);
  assert.equal(fact.column, "created_at");
  assert.equal(model.timeFact([]), null);
  assert.equal(model.timeReasons(fact), "indexed");
});

test("core tables group their ways to seed, and a window moves", () => {
  const window = {
    days: 30,
    name: "contacts-30d",
    choice: { extends: "all", seeds: { "crm.contacts": "created_at >= :as_of - INTERVAL '30 days'", "crm.notes": "FALSE" }, follow: ["crm.contacts -> crm.notes.contact_id"] },
  };
  const core = {
    ranking: [
      { table: "crm.contacts", role: "root", rank: 1, tables: 1, share: 0.9 },
      { table: "crm.countries", role: "lookup", referenced_by: 3, tables: 0 },
    ],
    ways: [
      { root: "crm.contacts", seeding: "own", table: "crm.contacts", column: "created_at", follow: [], windows: [window] },
      { root: "crm.contacts", seeding: "child", table: "crm.notes", column: "at", follow: [], windows: [] },
    ],
  };
  const tables = model.coreTables(core);
  assert.deepEqual(tables.map((entry) => [entry.table, entry.ways.length]), [["crm.contacts", 2], ["crm.countries", 0]]);
  assert.deepEqual(model.coreTables(null), []);
  assert.equal(model.describeWay(core.ways[0]), "Start from crm.contacts, by its own time column created_at");
  assert.equal(model.describeWay(core.ways[1]), "Start from crm.notes, which has the most rows below it, by at, and copy what refers to crm.contacts");
  assert.deepEqual(model.rewindow(window, 7), {
    name: "contacts-7d",
    choice: { extends: "all", seeds: { "crm.contacts": "created_at >= :as_of - INTERVAL '7 days'", "crm.notes": "FALSE" }, follow: ["crm.contacts -> crm.notes.contact_id"] },
  });
  assert.deepEqual(model.rewindow({ name: "x", choice: {} }, 7), { name: "x", choice: { seeds: {} } });
});

// Accept… over a table, schema or database

test("a database, schema or table row offers Accept… when something below it waits", () => {
  const tree = model.buildTree([summary("crm.public.contacts.email", "column", "crm.public.contacts", { proposals: [{ channel: "handling", method: "null" }] })], 3);
  const database = tree.root.children[0];
  const schema = database.children[0];
  const table = schema.children[0];
  const column = table.children[0];
  assert.deepEqual([database, schema, table, column].map(model.batchScope), ["crm", "crm.public", "crm.public.contacts", null]);
  assert.equal(model.offersBatch(database, "decider"), true);
  assert.equal(model.offersBatch(table, "contributor"), true);
  assert.equal(model.offersBatch(table, null), false);
  assert.equal(model.offersBatch(column, "owner"), false);
  const quiet = model.buildTree([summary("crm.public.contacts", "table", null, { decided: { disposition: HUMAN } })], 3).root.children[0];
  assert.equal(model.offersBatch(quiet, "owner"), false);
});

test("a batch says what it leaves for the person, and what it will do", () => {
  const skipped = [
    { subject: "a", why: "question" },
    { subject: "b", why: "question" },
    { subject: "c", why: "needs_handling" },
    { subject: "d", why: "something_new" },
  ];
  assert.deepEqual(model.leftFor(skipped), [
    { why: "with an open question", count: 2, subjects: ["a", "b"] },
    { why: "that may hold personal data and need a choice", count: 1, subjects: ["c"] },
    { why: "something new", count: 1, subjects: ["d"] },
  ]);
  assert.equal(model.describeTotal({ count: 0, keepsReal: 0 }), "Nothing is ticked.");
  assert.equal(model.describeTotal({ count: 1, keepsReal: 0 }), "1 decision becomes yours. None of them keeps real values.");
  assert.equal(model.describeTotal({ count: 5, keepsReal: 2 }), "5 decisions become yours. 2 of them keep real values.");
});

test("a batch's Accept works once something is ticked and a database is named", () => {
  const plan = { confirm: null, proposals: { count: 2, keeps_real: 1 }, unreviewed: { count: 3, keeps_real: 2 } };
  assert.deepEqual(model.batchChoice(plan, { proposals: true, unreviewed: true }), { count: 5, keepsReal: 3, ready: true });
  assert.deepEqual(model.batchChoice(plan, { proposals: false, unreviewed: true }), { count: 3, keepsReal: 2, ready: true });
  assert.deepEqual(model.batchChoice(plan, { proposals: false, unreviewed: false }), { count: 0, keepsReal: 0, ready: false });
  const database = { ...plan, confirm: "crm" };
  assert.equal(model.batchChoice(database, { proposals: true, unreviewed: false }, "cr").ready, false);
  assert.equal(model.batchChoice(database, { proposals: true, unreviewed: false }, " crm ").ready, true);
});

test("a batch's dialog says which of the tree's filters narrow it", () => {
  const view = (extra) => ({ ...model.DEFAULT_VIEW, ...extra });
  assert.equal(model.narrowedBy(view({}), null), null);
  assert.equal(model.narrowedBy(view({ show: ["unreviewed", "proposed"] }), null), "The tree's filters narrow this to the statuses Suggested and Not reviewed.");
  assert.equal(model.narrowedBy(view({ changed: "pull" }), "*email*"), "The tree's filters narrow this to names matching *email* and what changed since the last pull.");
  assert.match(model.narrowedBy(view({ changed: "session" }), null), /since this session opened\.$/);
});

test("Changes shows a batch as one entry, and a batch in a subject's history", () => {
  const batch = (counts, filter = null) => model.describeChange({ kind: "batch", subject: "crm.public", choice: null, before: "waiting", replaced: null, batch: { accepted: 0, confirmed: 0, kept: 0, filter, ...counts } });
  assert.deepEqual(batch({ accepted: 1, confirmed: 2, kept: 3 }), {
    text: "Accepted 1 suggestion, confirmed 2 and kept 3 as they were in crm.public",
    note: "Undo takes back all of it",
  });
  assert.equal(batch({ accepted: 4 }, "orders*").text, "Accepted 4 suggestions in crm.public (matching orders*)");
  assert.equal(batch({ confirmed: 1 }).text, "Confirmed 1 in crm.public");
  const who = { id: "ana", kind: "human" };
  const scope = { first: 9, scope: "crm.public" };
  assert.equal(model.describeEvent({ type: "decision.confirmed", actor: who, decision: 4, batch: scope }).text, "ana confirmed a decision with everything in crm.public");
  assert.equal(model.describeEvent({ type: "decision.accepted", actor: who, decision: 4, batch: { ...scope, filter: "ord*" } }).text, "ana accepted a decision with everything in crm.public");
  assert.equal(model.describeEvent({ type: "decision.proposed", actor: who, choice: { channel: "disposition", disposition: "keep" }, batch: scope }).text, "ana chose Copy with rows with everything in crm.public");
  assert.equal(model.describeEvent({ type: "decision.accepted", actor: who, decision: 4 }).text, "ana accepted a decision");
});

test("a refusal is put plainly, with the open subject named as this one", () => {
  const key = "shop.orders.meta:$.a.last_name";
  const message = `${key} already has a handling: the handling decision on ${key} from the starting spec. A person replaces it by accepting or making a change`;
  assert.deepEqual(model.plainError(`Couldn't accept fake: name on ${key}`, message, key, "path"), {
    lead: "Couldn't accept fake: name on this path. This path already has a handling: the handling decision on this path from the starting spec.",
    more: "A person replaces it by accepting or making a change.",
  });
  // A longer key that starts with the open one stays as it is.
  assert.equal(
    model.plainError("Couldn't save", "crm.contacts.email is locked; ask its locker", "crm.contacts", "table").lead,
    "Couldn't save. Crm.contacts.email is locked.",
  );
  assert.equal(model.plainError("Couldn't save", "nothing waits on crm.contacts.", "crm.contacts", "table").lead, "Couldn't save. Nothing waits on this table.");
  assert.equal(model.plainError("Couldn't save", "fake: name is not allowed here").lead, "Couldn't save. Fake: name is not allowed here.");
  assert.deepEqual(model.plainError("Couldn't save", "the session is closed."), {
    lead: "Couldn't save. The session is closed.",
    more: "",
  });
});

test("a suggestion about what the copy holds comes before one about anything else", () => {
  const node = (options) => model.buildTree([summary("crm.t", "table", null, options)], 2).nodes.get("crm.t");
  const keep = { channel: "disposition", disposition: "keep" };
  const time = { channel: "time", column: "made_at" };
  const both = node({ proposals: [keep, time] });
  assert.deepEqual(model.suggestionFor(both).choice, keep);
  assert.equal(model.newestProposal(both.summary, null).choice.channel, "time");
  assert.equal(model.held(node({ proposals: [time] })).suggested, null);
  assert.deepEqual(model.agreeWith(node({ proposals: [time] })).decision.choice, time);
});

test("a form notices a new decision or suggestion on its channel, and nothing else", () => {
  const now = (options, channels = ["handling"]) => model.standing(summary("crm.a.b", "column", "crm.a", options), channels);
  const before = now({ decided: { handling: HUMAN } });
  assert.equal(now({ decided: { handling: HUMAN } }), before);
  assert.notEqual(now({ decided: { handling: HUMAN }, id: 200 }), before);
  assert.notEqual(now({ decided: { handling: HUMAN }, proposals: [FAKE_NAME] }), before);
  assert.equal(now({ decided: { handling: HUMAN }, proposals: [{ channel: "relations", parent: "crm.c.id" }] }), before);
  assert.equal(model.standing(null, ["handling"]), "[]");
  const offered = summary("crm.a.b", "column", "crm.a", { proposals: [FAKE_NAME] });
  const brief = offered.live[0];
  const amended = { ...offered, live: [{ ...brief, choice: { channel: "handling", method: "hash", rule: { hash: {} } } }] };
  assert.notEqual(model.standing(amended, ["handling"]), model.standing(offered, ["handling"]));
  assert.notEqual(model.briefKey(amended.live[0]), model.briefKey(brief));
});

test("a column whose paths have rules takes only a choice that keeps real values", () => {
  const no = (method) => model.whyNot(method, { path: false, nullable: true, pathsRuled: true });
  assert.match(no("hash"), /rules of their own/);
  assert.equal(no("keep_real"), null);
  assert.equal(no("public_data"), null);
  // Shortening keeps real text, but it is a rule for the whole column all the same.
  assert.match(no("shorten"), /rules of their own/);
});

test("only a whole text column can be shortened", () => {
  const no = (subject) => model.whyNot("shorten", { path: false, nullable: true, ...subject });
  assert.equal(no({ kind: "text" }), null);
  assert.equal(no({}), null);
  assert.match(no({ kind: "json" }), /isn't JSON any more/);
  assert.match(no({ kind: "integer" }), /Only text/);
  assert.match(no({ kind: "text", path: true }), /whole column/);
});

// Long text

const CUT = { channel: "handling", method: "shorten", rule: { shorten: { characters: 500 } } };
const LOG = {
  fact: "log",
  rows: 2000000,
  bytes: 50000000000,
  sampled: 1000,
  share: 0.92,
  kept: 500,
  columns: [
    { column: "trace", characters: 12000, saving: 40000000000 },
    { column: "payload", characters: 9000, saving: 5000000000, documents: true },
  ],
  named: true,
  time: "happened",
  referenced_by: [],
  judged: null,
};

test("a shortened column counts as real, and its paths still wait", () => {
  const nodesWith = (handling) =>
    model.buildTree(
      [
        summary("crm.t", "table", null, { decided: { disposition: HUMAN } }),
        summary("crm.t.body", "column", "crm.t", { decided: { handling: HUMAN }, choices: { handling } }),
        summary("crm.t.body:$.name", "path", "crm.t.body", { judged: "person" }),
      ],
      2,
    ).nodes;
  const nodes = nodesWith(CUT);
  const held = model.held(nodes.get("crm.t.body"));
  assert.equal(held.real, true);
  assert.equal(held.text, "Real, shortened (first 500 characters)");
  assert.deepEqual(nodes.get("crm.t.body:$.name").kept, { judged: "person" });
  const hashed = nodesWith({ channel: "handling", method: "hash", rule: { hash: {} } });
  assert.equal(hashed.get("crm.t.body:$.name").kept, null);
});

test("one press accepts a suggestion to shorten only where the judge found nothing personal", () => {
  const way = (judged, choice) => {
    const list = [
      summary("crm.t", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.t.body", "column", "crm.t", { proposals: [choice], ...(judged === null ? {} : { judged }) }),
    ];
    return model.agreeWith(model.buildTree(list, 2).nodes.get("crm.t.body"));
  };
  const both = { channel: "handling", method: "scrub", rule: { scrub: ["email"], shorten: { characters: 500 } } };
  assert.deepEqual(way(null, CUT), { act: "open", panel: "settings" });
  assert.deepEqual(way("free_text", CUT), { act: "open", panel: "settings" });
  assert.equal(way("none", CUT).act, "accept");
  assert.equal(way("free_text", both).act, "accept");
});

test("one press never cuts a column over a rule for a path inside it, or a path that may need one", () => {
  const scrub = { channel: "handling", method: "scrub", rule: { scrub: ["email"] } };
  const real = { channel: "handling", method: "keep_real" };
  const settings = { act: "open", panel: "settings" };
  const by = (actor, choice) => ({ decided: { handling: actor }, choices: { handling: choice } });
  const way = (path) => {
    const list = [
      summary("crm.t", "table", null, { decided: { disposition: HUMAN } }),
      summary("crm.t.body", "column", "crm.t", { proposals: [CUT], judged: "none" }),
      summary("crm.t.body:$.who", "path", "crm.t.body", path),
    ];
    return model.agreeWith(model.buildTree(list, 2).nodes.get("crm.t.body"));
  };
  assert.deepEqual(way({ judged: "personal" }), settings);
  assert.deepEqual(way({ judged: "unclear" }), settings);
  assert.deepEqual(way({ judged: "none", proposals: [scrub] }), settings);
  assert.deepEqual(way({ judged: "none", ...by(HUMAN, scrub) }), settings);
  assert.equal(way({ judged: "none" }).act, "accept");
  assert.equal(way({}).act, "accept");
  // A person who looked at the path and kept it real has settled it.
  assert.equal(way({ judged: "personal", ...by(HUMAN, real) }).act, "accept");
  assert.deepEqual(way({ judged: "personal", ...by(SESSION, real) }), settings);
});

test("one press neither confirms nor accepts again a cut on a column nobody cleared", () => {
  const way = (judged, by, stale = false) => {
    const body = summary("crm.t.body", "column", "crm.t", { judged, decided: { handling: by }, choices: { handling: CUT }, stale: stale ? [101] : [] });
    body.live[0].stale = stale;
    return model.agreeWith(model.buildTree([summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), body], 2).nodes.get("crm.t.body"));
  };
  const settings = { act: "open", panel: "settings" };
  assert.deepEqual(way("personal", SESSION), settings);
  assert.equal(way("none", SESSION).verb, "Confirm");
  assert.deepEqual(way("personal", HUMAN, true), settings);
  assert.equal(way("none", HUMAN, true).verb, "Accept again");
});

test("a log's fact says why, what shortening saves, and who refers to it", () => {
  assert.equal(
    model.describeFact(LOG),
    "named like a log, happened leads an index, no table is known to refer to it, long text is 92% of 50 GB, and keeping the first 500 characters saves about 40 GB",
  );
  const referred = { ...LOG, named: false, time: null, referenced_by: ["crm.notes"], judged: true };
  assert.equal(model.logReasons(referred), "the judge read it as a log");
  assert.equal(model.logReasons({ ...referred, judged: false }), "the judge read it as something else");
  // A JSON column can't be cut, so it saves nothing.
  assert.equal(model.logSaving({ ...LOG, columns: [LOG.columns[1], { column: "x", characters: 1 }] }), 0);
  const record = (id, fact, contradicted) => ({ id, fact, contradicted });
  assert.equal(model.logFact([]), null);
  assert.equal(model.logFact([record(1, LOG), record(3, referred, 4), record(2, { ...LOG, rows: 5 })]).rows, 5);
  assert.equal(model.logFact([record(1, LOG), record(2, { ...LOG, judged: false })]), null);
});

test("the preview says which columns were only shortened, and shows them as changed", () => {
  const words = (method, rule) => model.ruleWords({ name: "x", method, rule });
  assert.equal(words("shorten", "shorten to 500 characters, not anonymized"), "Real, shortened (first 500 characters)");
  assert.equal(words("scrub", "scrub `email`, then keep the first 80 characters"), "Clean text (email, then first 80 characters)");
  const columns = [{ name: "a", method: "shorten", proposed: false }, { name: "b", method: "keep_real", proposed: false }];
  assert.deepEqual(model.previewColumns(columns, true, "spec").map(({ column }) => column.name), ["a"]);
});

test("two sizes start alike whatever order their tables are in, and the latest time is found among gaps", () => {
  assert.equal(model.sameSeeds({ a: "1", b: "2" }, { b: "2", a: "1" }), true);
  assert.equal(model.sameSeeds({ a: "1" }, { a: "2" }), false);
  assert.equal(model.sameSeeds({ a: "1" }, { a: "1", b: "2" }), false);
  assert.equal(model.latest([null, "2026-02-01", "2026-10-01", null]), "2026-10-01");
  assert.equal(model.latest([null]), null);
  assert.deepEqual(model.startsFrom({ a: " TRUE ", b: "1 = 0", c: "x > 1", d: "" }), ["c"]);
});

test("a key follows every rename of it and of what it is in", () => {
  const events = [
    { type: "subject.renamed", old: "crm.a", subject: "crm.b" },
    { type: "decision.accepted", subject: "crm.b" },
    { type: "subject.renamed", old: "crm.b.x", subject: "crm.b.y" },
  ];
  assert.equal(model.renamedTo(events, "crm.a.x"), "crm.b.y");
  assert.equal(model.renamedTo(events, "crm.a.x:$.k"), "crm.b.y:$.k");
  assert.equal(model.renamedTo(events, "crm.ab"), "crm.ab");
});
