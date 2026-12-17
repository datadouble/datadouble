/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view's model: the tree and its statuses, the view and its filters,
// the words the page shows, the handling form, sizes, patterns, the preview,
// and how fast the tree is with thousands of columns.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as model from "../../src/datadouble/survey/ui/model.js";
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
    "crm.contacts.name": "Kept real: nobody has judged it yet",
    "crm.contacts.phone": "Kept real: nobody has judged it yet",
    // A table with no history of its own has no disposition yet.
    "crm.leads": "Kept: no disposition yet",
    // A JSON column is answered through its paths.
    "crm.leads.payload:$.city": "Kept real: nobody has judged it yet",
  });
  // An excluded table's columns copy no values.
  assert.equal(nodes.get("shop.audit.who").kept, null);
  const column = (options) =>
    model.buildTree([summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary("crm.t.c", "column", "crm.t", options)], 2).nodes.get("crm.t.c");
  assert.equal(column({ judged: "none" }).kept, "Kept real: the judge found nothing personal");
  assert.equal(column({ judged: "phone_number" }).kept, "Kept real: no handling yet, though the judge read it as phone number");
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
  assert.equal(id.kept, "Kept real: the judge found nothing personal");
  assert.deepEqual(model.rowSummary(id), { text: "keep real", by: "judge", warn: false, proposed: null, pattern: null });
  assert.deepEqual(model.rowSummary(tree.nodes.get("shop.orders")), { text: "keep", by: "default", warn: false, proposed: null, pattern: null });
  // A column the judge read as personal, that nobody decided, never looks settled.
  assert.deepEqual(model.rowSummary(tree.nodes.get("shop.reviews.body")), { text: "keep real", by: "judge read free text", warn: true, proposed: null, pattern: null });
  assert.deepEqual(model.rowActions(id, "owner").map((each) => each.action), ["confirm", "ask", "change"]);
  assert.deepEqual(model.rowActions(id, "owner")[0], { action: "confirm", icon: "✓", label: "Confirm: keep real" });
  assert.deepEqual(model.rowActions(id, "contributor").map((each) => each.action), ["ask", "change"]);
  assert.deepEqual(model.rowActions(tree.nodes.get("shop.orders"), "decider")[0], { action: "confirm", icon: "✓", label: "Confirm: keep" });
  // Each row has one status: a question outranks being unresolved.
  const view = { ...model.DEFAULT_VIEW, show: ["unresolved"] };
  const shown = model.visibleRows(tree, view, { session: 0, pulled: 0 }, new Set(["database:shop", "shop.reviews"]), new Map());
  assert.deepEqual(shown.map((row) => row.node.id), ["database:shop", "shop.reviews", "shop.reviews.rating"]);
  assert.equal(tree.nodes.get("shop.reviews.body").status, "question");
});

test("the Schema tab counts what the toggles that wait for a person count", () => {
  const tree = small();
  const counts = model.statusCounts(tree);
  assert.equal(model.tabCounts(tree, null).schema, model.ATTENTION.reduce((total, id) => total + counts[id], 0));
  assert.deepEqual(Object.keys(model.TAB_COUNT_HELP), model.TABS.map((tab) => tab.id));
  assert.equal(model.dispositionDone("keep"), "kept");
  assert.equal(model.dispositionDone("structure_only"), "kept without its rows");
  assert.equal(model.dispositionDone("exclude"), "excluded");
  assert.equal(model.dispositionDone("other_thing"), "other thing");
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
  const rows = model.visibleRows(tree, { ...model.DEFAULT_VIEW }, { session: 0, pulled: 0 }, new Set(["database:crm", "crm.live"]), new Map());
  assert.deepEqual(
    rows.map((row) => row.node.id),
    ["database:crm", "crm.live", "crm.live.f"],
  );
  // Their questions stay open: the row still offers the answer.
  assert.ok(model.rowActions(tree.nodes.get("crm.old.d"), "owner").some((action) => action.action === "answer"));
});

test("a closed table's question pill says its questions are on its columns", () => {
  const tree = model.buildTree(
    [summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary("crm.t.a", "column", "crm.t", { questions: [3] })],
    2,
  );
  assert.equal(model.tallyWords(tree.nodes.get("crm.t"), "question"), "? 1 in columns");
  assert.equal(model.tallyWords(tree.nodes.get("database:crm"), "question"), "? 1");
  const answer = model.rowActions(tree.nodes.get("crm.t.a"), "owner").find((action) => action.action === "answer");
  assert.equal(answer.icon, "? Answer");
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
  assert.equal(nodes.get("crm.contacts.name").kept, "Kept real: nobody has judged it yet");
  assert.equal(nodes.get("crm.contacts.email").kept, null);
  assert.deepEqual(model.rowSummary(nodes.get("crm.contacts.email")), { text: "rewritten by mask.sql", by: null, warn: false, proposed: null, pattern: null });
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
  assert.equal(nodes.get("crm.plain").kept, "Kept: no disposition yet");
  assert.equal(nodes.get("crm.temp_1").kept, null);
  assert.equal(model.dispositionOf(nodes.get("crm.plain")), undefined);
  assert.equal(nodes.has("crm.gone"), false);
  assert.deepEqual(model.rowSummary(nodes.get("crm.log_plain")), { text: "structure only", by: "pattern log_*", warn: false, proposed: null, pattern: "log_*" });
  assert.equal(model.describeCoverage(exclude), "Excluded by the table pattern temp_*");
  assert.equal(model.describeCoverage(structure), "Copied without rows (structure_only) by the table pattern log_*");
  assert.equal(model.describeCoverage(null), null);
  assert.equal(model.describeCoverage(undefined), null);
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
  assert.equal(model.statusInfo("stale").label, "Stale");
  assert.equal(model.statusInfo("nonsense"), null);
});

test("each tab counts what waits for a person there", () => {
  const tree = model.buildTree(
    [
      ...small().root.children.flatMap(function all(node) {
        return [node.summary, ...node.children.flatMap(all)].filter(Boolean);
      }),
      summary("size/qa", "size", null, { decided: { sizes: HUMAN } }),
      summary("size/dev", "size", null, { decided: { sizes: SESSION } }),
      summary("pattern/audit_*", "pattern", null, { proposals: [{ channel: "disposition", disposition: "exclude" }] }),
      summary("code/web@abc", "code", null, { stale: [4] }),
      summary("policy/pii", "policy", null, { questions: [5] }),
    ],
    2,
  );
  const survey = {
    sources: [
      { name: "crm", variables: [{ name: "CRM_URL", set: true }, { name: "CRM_PASSWORD", set: false }] },
      { name: "shop", variables: [{ name: "SHOP_URL", set: true }] },
    ],
  };
  const extra = {
    code: { coverage: { excluded_used: ["crm.old", "crm.older"] } },
    hooks: [
      { check: "writes_undeclared" },
      { check: "ok", proposals: [{ state: "open" }] },
      { check: "ok", proposals: [{ state: "replaced" }, { state: "kept" }] },
      { check: "ok", proposals: [] },
      { check: "ok" },
    ],
  };
  assert.deepEqual(model.tabCounts(tree, survey, extra), { schema: 7, sources: 1, sizes: 1, patterns: 1, code: 3, hooks: 2 });
  assert.deepEqual(model.tabCounts(model.buildTree([], 2), null), { schema: 0, sources: 0, sizes: 0, patterns: 0, code: 0, hooks: 0 });
});

// The view

test("closed nodes keep their children out of the rows", () => {
  const rows = rowsOf(small());
  assert.deepEqual(labels(rows), ["crm", "shop"]);
  assert.deepEqual(
    rows.map((row) => [row.expandable, row.open, row.hits]),
    [
      [true, false, 5],
      [true, false, 2],
    ],
  );
});

test("open nodes show the children whose status the view shows, or that lead to one", () => {
  const tree = small();
  const everything = [...tree.nodes.keys()];
  assert.deepEqual(labels(rowsOf(tree, {}, everything)), [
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
  const first = rowsOf(tree, {}, open);
  assert.equal(first.length, 3 + model.PAGE + 1);
  assert.deepEqual(labels(first.slice(-1)), ["more 100/250"]);
  assert.equal(first.at(-1).node.id, "db0.schema0.table000");
  const more = rowsOf(tree, {}, open, new Map([["db0.schema0.table000", 200]]));
  assert.equal(more.length, 3 + 200 + 1);
  const all = rowsOf(tree, {}, open, new Map([["db0.schema0.table000", 300]]));
  assert.equal(all.length, 3 + 250);
  assert.equal(all.at(-1).type, "node");
});

test("the view round-trips through the URL's hash", () => {
  assert.deepEqual(model.parseHash(""), { ...model.DEFAULT_VIEW, show: [...model.ATTENTION] });
  assert.equal(model.formatHash(model.DEFAULT_VIEW), "");
  const views = [
    { tab: "sizes", q: "", show: [...model.ATTENTION], changed: "all", subject: null },
    { tab: "schema", q: "*email* x", show: ["stale", "proposed"], changed: "pull", subject: 'crm."order items".id' },
    { tab: "schema", q: "a+b&c=d", show: [], changed: "session", subject: "crm.leads.payload:$.city" },
    { tab: "hooks", q: "", show: ALL, changed: "all", subject: "size/qa" },
  ];
  for (const view of views) {
    assert.deepEqual(model.parseHash(model.formatHash(view)), view);
  }
  assert.equal(model.formatHash(views[1]), "#q=*email*+x&show=stale,proposed&changed=pull&s=crm.%22order+items%22.id");
  // Statuses go in a fixed order, whatever order the view holds them in.
  assert.equal(model.formatHash({ ...views[0], tab: "schema", show: ["proposed", "stale"] }), "#show=stale,proposed");
});

test("a hash with unknown values falls back to the defaults", () => {
  const view = model.parseHash("#tab=nowhere&changed=nonsense&show=stale,bogus");
  assert.equal(view.tab, "schema");
  assert.equal(view.changed, "all");
  assert.deepEqual(view.show, ["stale"]);
  assert.equal(view.subject, null);
  assert.deepEqual(model.parseHash("tab=code").tab, "code");
});

// Rows and their actions

test("a row's actions follow the caller's role at its subject", () => {
  const { nodes } = small();
  const actions = (key, role) => model.rowActions(nodes.get(key), role).map((each) => each.action);
  assert.deepEqual(actions("crm.contacts.name", "decider"), ["accept", "reject", "change"]);
  assert.deepEqual(actions("crm.contacts.name", "owner"), ["accept", "reject", "change"]);
  assert.deepEqual(actions("crm.contacts.name", "contributor"), ["change"]);
  assert.deepEqual(actions("crm.contacts.name", null), []);
  assert.deepEqual(actions("crm.contacts.phone", "decider"), ["ask", "change"]);
  assert.deepEqual(actions("crm.contacts.phone", "contributor"), ["ask", "change"]);
  assert.deepEqual(actions("crm.contacts.phone", undefined), []);
  assert.deepEqual(actions("shop.orders.note", "decider"), ["answer", "change"]);
  assert.deepEqual(actions("shop.orders.note", "contributor"), ["answer", "change"]);
  assert.deepEqual(actions("crm.contacts.email", "decider"), ["change"]);
  assert.deepEqual(actions("database:crm", "owner"), []);
  const name = model.rowActions(nodes.get("crm.contacts.name"), "decider");
  assert.equal(name[0].label, "Accept fake: name");
  assert.equal(name[1].label, "Reject fake: name");
  assert.equal(name[2].label, "Change to something else");
  assert.equal(model.rowActions(nodes.get("crm.contacts"), "decider")[0].label, "Change disposition");
  assert.equal(model.rowActions(nodes.get("crm.contacts.email"), "decider")[0].label, "Change handling");
  assert.equal(model.rowActions(nodes.get("crm.contacts.email"), "contributor")[0].label, "Propose a different handling");
  assert.equal(model.rowActions(nodes.get("crm.contacts"), "contributor")[0].label, "Propose a different disposition");
});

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

test("a closed column's question pill says its questions are on its paths", () => {
  const tree = model.buildTree(
    [summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary("crm.t.a", "column", "crm.t"), summary("crm.t.a:$.b", "path", "crm.t.a", { questions: [3] })],
    2,
  );
  assert.equal(model.tallyWords(tree.nodes.get("crm.t.a"), "question"), "? 1 in paths");
  assert.equal(model.tallyWords(tree.nodes.get("crm.t"), "question"), "? 1 in columns");
});

test("a path the spec gives two rules waits undecided, not kept real, until someone picks", () => {
  const { nodes } = model.buildTree(
    [summary("crm.t", "table", null, { decided: { disposition: HUMAN } }), summary("crm.t.a", "column", "crm.t"), summary("crm.t.a:$.b[*].c", "path", "crm.t.a", { questions: [3], choosing: 2 })],
    2,
  );
  const path = nodes.get("crm.t.a:$.b[*].c");
  assert.equal(path.kept, null);
  assert.deepEqual(model.rowSummary(path), { text: "undecided", by: "2 rules in the spec", warn: true, proposed: null, pattern: null });
  // Nothing to confirm and nothing to ask the judge: the question offers the rules.
  assert.deepEqual(model.rowActions(path, "owner").map((action) => action.action), ["answer", "change"]);
});

test("a table a pattern decides links to the pattern, until it has a disposition of its own", () => {
  const covered = { pattern: "pattern/temp_*", glob: "temp_*", disposition: "exclude", decision: 4 };
  const { nodes } = model.buildTree(
    [summary("crm.temp_1.id", "column", "crm.temp_1"), summary("crm.temp_2", "table", null, { decided: { disposition: HUMAN } })],
    2,
    { "crm.temp_1": covered, "crm.temp_2": covered },
  );
  assert.deepEqual(model.rowActions(nodes.get("crm.temp_1"), "contributor").map((each) => each.action), ["pattern", "change"]);
  assert.deepEqual(model.rowActions(nodes.get("crm.temp_1"), "contributor")[0], { action: "pattern", icon: "→", label: "Go to the pattern temp_*" });
  assert.deepEqual(model.rowActions(nodes.get("crm.temp_2"), "contributor").map((each) => each.action), ["change"]);
});

test("a row says its current decision, and a proposal beside it", () => {
  const { nodes } = small();
  assert.deepEqual(model.rowSummary(nodes.get("crm.contacts")), { text: "keep", by: "ana@example.com", warn: false, proposed: null, pattern: null });
  assert.deepEqual(model.rowSummary(nodes.get("crm.contacts.email")), { text: "keep real", by: "ana@example.com", warn: false, proposed: null, pattern: null });
  // A proposal that would change what happens shows as an arrow.
  assert.deepEqual(model.rowSummary(nodes.get("crm.contacts.name")), { text: "keep real", by: null, warn: false, proposed: "fake: name", pattern: null });
  assert.deepEqual(model.rowSummary(nodes.get("crm.leads")), { text: "keep", by: "default", warn: false, proposed: null, pattern: null });
  assert.deepEqual(model.rowSummary(nodes.get("crm.leads.payload:$.phone")), { text: "keep real", by: "survey", warn: false, proposed: null, pattern: null });
  assert.deepEqual(model.rowSummary(nodes.get("shop.customers")), { text: "keep", by: "spec", warn: false, proposed: null, pattern: null });
  assert.deepEqual(model.rowSummary(nodes.get("shop.audit.who")), { text: "", by: null, warn: false, proposed: null, pattern: null });
  assert.deepEqual(model.rowSummary(nodes.get("database:crm")), { text: "", by: null, warn: false, proposed: null, pattern: null });
  // One that would leave it as it is only names who proposed it, and ✓ confirms it.
  const same = model.buildTree([summary("crm.t", "table", null, { proposals: [{ channel: "disposition", disposition: "keep" }] })], 2).nodes.get("crm.t");
  assert.deepEqual(model.rowSummary(same), { text: "keep", by: "survey", warn: false, proposed: null, pattern: null });
  assert.equal(model.rowActions(same, "owner")[0].label, "Confirm keep");
  assert.equal(model.shortActor({ ...SESSION, model: "judge" }), "judge");
  assert.equal(model.shortActor({ id: "unknown", kind: "unknown" }), "hand edit");
  assert.equal(model.shortActor(AGENT), "helper");
});

test("the newest proposal and the current decision are found among the live ones", () => {
  const found = summary("crm.a.b", "column", "crm.a", {
    decided: { handling: HUMAN },
    proposals: [FAKE_NAME, { channel: "handling", method: "hash", rule: { hash: {} } }],
  });
  assert.equal(model.newestProposal(found).choice.method, "hash");
  assert.equal(model.newestProposal(summary("crm.a", "table", null)), null);
  assert.equal(model.newestProposal(null), null);
  assert.equal(model.currentLive(found, "handling").by, HUMAN);
  assert.equal(model.currentLive(found, "relations"), null);
  assert.equal(model.currentLive(null, "handling"), null);
  assert.equal(model.unreviewedBy(found), false);
  assert.equal(model.unreviewedBy(summary("crm.a", "table", null, { decided: { disposition: { id: "?", kind: "unknown" } } })), true);
  // A policy's acceptance is reviewed: a person accepted the policy.
  assert.equal(model.unreviewedBy(summary("crm.a", "table", null, { decided: { disposition: { id: "policy/staff", kind: "policy" } } })), false);
});

// Words

test("choices read as a few words", () => {
  const cases = [
    [{ channel: "disposition", disposition: "structure_only" }, "structure only"],
    [{ channel: "handling", method: "keep_real" }, "keep real"],
    [{ channel: "handling", method: "fake", rule: { faker: "email" } }, "fake: email"],
    [{ channel: "handling", method: "fake", rule: { faker: "email", unique: true } }, "fake: email, unique"],
    [{ channel: "handling", method: "fixed", rule: { fixed: "0.0.0.0" } }, 'fixed: "0.0.0.0"'],
    [{ channel: "handling", method: "fixed", rule: { fixed: null } }, "fixed: null"],
    [{ channel: "handling", method: "fixed", rule: { fixed: 0 } }, "fixed: 0"],
    [{ channel: "handling", method: "scrub", rule: { scrub: ["email", "person"] } }, "scrub: email, person"],
    [{ channel: "handling", method: "expression", rule: { expression: "upper(name)" } }, "expression: upper(name)"],
    [{ channel: "handling", method: "expression", rule: { expression: "'x'" }, where: "id > 3" }, "expression: 'x' where id > 3"],
    [{ channel: "handling", method: "hash", rule: { hash: {} } }, "hash"],
    [{ channel: "handling", method: "format_preserving", rule: { format_preserving: {} } }, "format preserving"],
    [{ channel: "handling", method: "public_data" }, "public data"],
    [{ channel: "relations", parent: "crm.a.id" }, "references crm.a.id"],
    [{ channel: "relations" }, "references nothing"],
    [{ channel: "sizes", seeds: { "crm.a": "id < 10" }, extends: "qa" }, "1 seed, extends qa"],
    [{ channel: "sizes", seeds: { "crm.a": "true", "crm.b": "true" } }, "2 seeds"],
    [{ channel: "sizes" }, "0 seeds"],
    [{ channel: "sizes", seeds: { "*": "TRUE" }, follow: ["a -> b.c"] }, "1 seed, follows 1 edge down"],
    [{ channel: "sizes", seeds: {}, follow: ["a -> b.c", "b -> d.e"] }, "0 seeds, follows 2 edges down"],
    [{ channel: "time", column: "created_at" }, "time column created_at"],
    [{ channel: "time" }, "no time column"],
    [{ channel: "policy", statement: "Fake every email." }, "Fake every email."],
    [{ channel: "other" }, "other"],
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
    [{ fact: "volume" }, "volume unknown"],
    [{ fact: "structure", kind: "text", type: "varchar(20)", nullable: false }, "varchar(20) (text), not null"],
    [{ fact: "structure", kind: "text", type: "text", nullable: true }, "text (text), nullable"],
    [
      { fact: "shape", sampled: 10, nulls: 1, classes: { email: 9 }, signals: { email: 9, phone: 1 }, prose: 2 },
      "shape: 10 sampled; 1 null; classes: email 9; signals: email 9, phone 1; 2 prose",
    ],
    [{ fact: "shape", sampled: 10, nulls: 10 }, "shape: 10 sampled; 10 null"],
    [{ fact: "distinct", sampled: 10, distinct: 3 }, "3 distinct of 10 sampled"],
    [{ fact: "verdict", kind: "email", confidence: 0.9, agreed: 3, calls: 3, model: "m" }, "verdict email, confidence 0.9 (3 of 3 calls, m)"],
    [{ fact: "label", kind: "name", checked: 5, hits: 2, max_score: 0.8, model: "m" }, "label name: 2 of 5, best score 0.8 (m)"],
    [
      { fact: "example", kind: "email", example: "a@example.com", model: "m", checked: 20, rejected: 2 },
      "synthetic email example the judge wrote: a@example.com (checked against 20 sampled values, 2 earlier examples dropped as too close)",
    ],
    [{ fact: "reference", parent: "crm.a.id", checked: 5, matched: 5, declared: true }, "5 of 5 match crm.a.id (declared)"],
    [{ fact: "reference", parent: "crm.a.id", checked: 5, matched: 4 }, "4 of 5 match crm.a.id"],
    [{ fact: "reference", parent: "crm.a.id", checked: 0, matched: 0, declared: true }, "declared reference to crm.a.id"],
    [{ fact: "time", column: "at", indexed: true, named: true, newest: "2026-12-01T00:00:00Z" }, "time column at: indexed, named like a time, newest 2026-12-01"],
    [{ fact: "time", column: "at" }, "time column at: the only time column read"],
    [{ fact: "core", role: "root", rank: 1, tables: 3, rows: 900, share: 0.854 }, "core table, rank 1: 3 tables and 85% of rows descend from it"],
    [{ fact: "core", role: "candidate", rank: 2, tables: 1, rows: 9, share: 0.01 }, "core table candidate, rank 2: 1 table and 1% of rows descend from it"],
    [{ fact: "core", role: "lookup", referenced_by: 4, tables: 0 }, "lookup that 4 tables refer to: copied whole, not a core table"],
    [{ fact: "core", role: "none", tables: 0 }, "not a core table"],
    [
      { fact: "seed", seeding: "own", table: "crm.a", column: "at", days: 30, selected: 10, rows: 40, bytes: 400, estimated: true },
      "seeding crm.a on at over 30 days selects about 10 rows, 40 rows and 400 bytes in all",
    ],
    [{ fact: "seed", seeding: "child", table: "crm.b", column: "at", days: 7, selected: 1, rows: 2, bytes: 3 }, "seeding crm.b on at over 7 days selects 1 rows, 2 rows and 3 bytes in all"],
    [{ fact: "code_use", code: "code/web@abc", path: "app.rb", line: 3, use: "read" }, "read in code/web@abc app.rb:3"],
    [{ fact: "code_use", code: "code/web@abc", path: "app.rb", use: "join" }, "join in code/web@abc app.rb"],
    [{ fact: "rule_trial", tried: 5, changed: 4, errors: { engine: 1 }, left: { email: 1 } }, "rule trial: changed 4 of 5; errors: engine 1; scan still finds: email 1"],
    [{ fact: "rule_trial", tried: 5, changed: 5 }, "rule trial: changed 5 of 5; no errors; the PII scan finds nothing left"],
    [{ fact: "new_kind", rows: 1 }, '{"fact":"new_kind","rows":1}'],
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

test("fact chips show the newest live fact of each kind and how much code uses the subject", () => {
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
  assert.deepEqual(model.factChips(records), [
    { kind: "structure", text: "text nullable" },
    { kind: "shape", text: "10 sampled · 1 null · detector: email 9/10" },
    { kind: "distinct", text: "9 distinct of 10 sampled" },
    { kind: "verdict", text: "judge: email 0.9 (3/3)" },
    { kind: "code_use", text: "code: 3 uses in 2 files" },
  ]);
  assert.deepEqual(model.factChips([records[8]]), [{ kind: "code_use", text: "code: 1 use in 1 file" }]);
  assert.deepEqual(model.factChips([]), []);
  assert.equal(model.latestVerdict(records).id, 7);
  assert.equal(model.latestVerdict(records.filter((record) => record.id !== 7 && record.id !== 3)), null);
  assert.equal(model.latestVerdict([]), null);
  assert.deepEqual(model.codeUses(records), [
    {
      code: "code/web@abc",
      files: [
        { path: "app.rb", uses: [{ line: 3, use: "read" }, { line: 9, use: "write" }] },
        { path: "lib.rb", uses: [{ line: null, use: "read" }] },
      ],
    },
  ]);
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
  assert.equal(model.describeEvent({ seq: 1, type: "decision.accepted", actor: SESSION, decision: 3 }, context).text, "survey accepted fake: email");
  assert.equal(model.describeEvent({ seq: 1, type: "fact.observed", actor: SESSION, fact: { fact: "shape", sampled: 240, nulls: 60 } }).text, "survey recorded \"profile: 240 sampled, 60 null\"");
  assert.equal(model.describeEvent({ seq: 1, type: "decision.accepted", actor: HUMAN, decision: 99 }).text, "ana@example.com accepted a decision");
});

test("the page's own text shows no bare fact, event or decision numbers", async () => {
  const { readFile } = await import("node:fs/promises");
  const source = await readFile(new URL("../../src/datadouble/survey/ui/app.js", import.meta.url), "utf8");
  // A number may sit in a tooltip, a request path or a focus key, never in text a reader sees.
  const shown = source
    .split("\n")
    .map((line) => line.replace(/(title|focus|"aria-label"|tip): `[^`]*`/g, "").replace(/`[a-z]+\/\$\{[^`]*`/g, ""))
    .join("\n");
  assert.doesNotMatch(shown, /`#\$\{/);
  assert.doesNotMatch(shown, /\b(event|fact|decision|change|question|inquiry) \$\{[a-z.]*(id|seq|event|decision)\}/);
});

test("evidence, actors and times read as words", () => {
  const context = model.contextOf({
    events: [{ seq: 4, type: "decision.accepted", actor: HUMAN, decision: 3 }],
    facts: [{ id: 2, fact: { fact: "verdict", kind: "free_text", confidence: 0.62, agreed: 1, calls: 1, model: "judge" } }],
    decisions: [{ id: 3, choice: { channel: "handling", method: "fake", rule: { faker: "email" } } }],
  });
  assert.deepEqual(model.describeEvidence({ event: 4 }, context), { text: "ana@example.com accepted fake: email", title: "event 4" });
  assert.deepEqual(model.describeEvidence({ event: 2 }, context), { text: "judge read it as free text, 0.62", title: "fact 2" });
  assert.deepEqual(model.describeEvidence({ event: 9 }), { text: "something recorded elsewhere in the survey", title: "event 9" });
  assert.equal(model.describeEvidence({ code: "code/web@abc", path: "a.rb", line: 2 }).text, "code/web@abc a.rb:2");
  assert.equal(model.describeEvidence({ code: "code/web@abc", path: "a.rb" }).text, "code/web@abc a.rb");
  assert.equal(model.describeEvidence({ scan: "email", found: 3 }).text, "scan email, 3 found");
  assert.equal(model.describeEvidence({ scan: "email" }).text, "scan email");
  assert.equal(model.describeEvidence({ hook: "UPDATE t SET a = 1" }).text, "the hook statement UPDATE t SET a = 1");
  assert.equal(model.plainFact({ fact: "shape", sampled: 240, nulls: 60 }), "profile: 240 sampled, 60 null");
  assert.equal(model.plainFact({ fact: "verdict", kind: "none", confidence: 0.9 }), "judge read it as nothing personal, 0.9");
  assert.equal(model.describeActor(HUMAN), "ana@example.com");
  assert.equal(model.describeActor(SESSION), "the survey");
  assert.equal(model.describeActor({ ...SESSION, model: "judge" }), "the survey's judge");
  assert.equal(model.describeActor({ id: "session/refine", kind: "session" }), "the refine session");
  assert.equal(model.describeActor({ id: "session/nightly", kind: "session" }), "the nightly session");
  assert.equal(model.describeActor(AGENT), "the agent helper acting for ana@example.com");
  assert.equal(model.describeActor({ id: "unknown", kind: "unknown" }), "someone the survey can't name, such as a hand edit to the spec");
  assert.equal(model.shortTime("2026-12-11T10:05:30+00:00"), "2026-12-11 10:05");
  assert.equal(model.shortTime("2026-12-11T10:05:30-02:00"), "2026-12-11 12:05");
  assert.equal(model.shortTime("not a time"), "not a time");
});

test("the judge pass's progress reads as one line and a bar", () => {
  const pass = { state: "running", tables: 12, judged: 3, failed: 0, columns: 140, columns_judged: 30, model: "judge-small", skipped: 0, errors: [] };
  assert.equal(model.describePass(null), null);
  assert.equal(model.describePass(pass), "Judge pass running with judge-small: 3 of 12 tables, 30 of 140 columns judged");
  assert.equal(model.describePass({ ...pass, state: "starting" }), "Judge pass starting");
  assert.equal(
    model.describePass({ ...pass, state: "done", judged: 11, failed: 1, model: null, errors: ["crm.orders: it failed"] }),
    "Judge pass done with no judge model, so only the detectors ran: 11 of 12 tables, 30 of 140 columns judged, 1 failed; latest error: crm.orders: it failed",
  );
  assert.equal(model.describePass({ ...pass, state: "stopped" }), "Judge pass stopped: 3 of 12 tables, 30 of 140 columns judged");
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

test("a hook statement proposed as a rule says what became of it", () => {
  assert.equal(model.hookProposalState("open").label, "✦ could be a rule");
  assert.equal(model.hookProposalState("replaced").label, "✓ replaced by a rule");
  assert.equal(model.hookProposalState("kept").label, "kept in the hook");
});

test("a change in the drawer says what it did, what it replaced and what undo does", () => {
  const fake = { channel: "handling", method: "fake", rule: { faker: "email" } };
  const keep = { channel: "handling", method: "keep_real" };
  const change = (kind, extra = {}) => model.describeChange({ kind, subject: "crm.contacts.email", choice: fake, before: "accepted", replaced: null, ...extra });
  assert.deepEqual(change("change", { before: "unresolved" }), { text: "Set crm.contacts.email to fake: email", note: "" });
  assert.deepEqual(change("change", { replaced: { id: 4, choice: keep } }), { text: "Changed crm.contacts.email to fake: email", note: "was keep real" });
  assert.deepEqual(change("accept"), { text: "Accepted on crm.contacts.email: fake: email", note: "" });
  assert.deepEqual(change("reject"), { text: "Rejected on crm.contacts.email: fake: email", note: "undo puts it back as proposed" });
  assert.deepEqual(change("supersede"), { text: "Removed from crm.contacts.email: fake: email", note: "" });
  assert.deepEqual(change("confirm", { replaced: { id: 4, choice: keep } }), {
    text: "Confirmed on crm.contacts.email: fake: email",
    note: "was keep real · undo makes it read as from spec again",
  });
  assert.deepEqual(change("lock"), { text: "lock on crm.contacts.email: fake: email", note: "" });
  // A code base's change has no choice to describe.
  const code = (kind) => model.describeChange({ kind, subject: "code/app@abc123", channel: null, choice: null, before: "absent", replaced: null });
  assert.deepEqual(code("add_code"), { text: "Added code base code/app@abc123", note: "undo takes it out again, with its uses" });
  assert.deepEqual(code("remove_code"), { text: "Removed code base code/app@abc123", note: "undo puts it back at that revision, with its uses" });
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
  assert.deepEqual(model.choiceFromForm(model.formFromChoice(null, null)), { error: "Pick a handling first." });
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
  assert.match(blank("fixed", { fixedType: "number", fixed: "" }).error, /must be a number/);
  assert.match(blank("fixed", { fixedType: "number", fixed: "ten" }).error, /must be a number/);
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
  const choice = model.suggestHandling("free_text", "notes");
  assert.equal(
    model.whySuggested(verdict),
    "The judge model judge-small reads the column as free text, 88% sure; 2 of 3 calls agreed." +
      " Free text can mention anyone, so a scrub replaces the emails, phone numbers, names and addresses it finds and keeps the rest.",
  );
  const none = { id: 7, fact: { fact: "verdict", kind: "none", confidence: 1, agreed: 3, calls: 3, model: "judge-small" } };
  assert.match(model.whySuggested(none), /holds nothing personal, so its real values can be kept\.$/);
  // The judge's own reason, when it gave one, says why in place of the numbers.
  const reasoned = { id: 42, fact: { ...verdict.fact, reason: "Long notes written by staff" } };
  assert.equal(
    model.whySuggested(reasoned),
    "The judge model judge-small reads the column as free text: Long notes written by staff." +
      " Free text can mention anyone, so a scrub replaces the emails, phone numbers, names and addresses it finds and keeps the rest.",
  );
  // No internal ids, and no repeat of the choice the proposal's own line names.
  for (const each of [verdict, reasoned, none]) {
    assert.doesNotMatch(model.whySuggested(each), /fact \d|event \d|Proposed:/);
  }
  assert.match(model.whySuggested({ id: 1, fact: { ...reasoned.fact, reason: "Addresses at many domains." } }), /domains\. Free text/);
  assert.match(model.describeFact(reasoned.fact), /: Long notes written by staff$/);
  for (const kind of ["person", "email", "phone_number", "address", "national_id", "payment_card", "date_of_birth", "ip_address", "credential"]) {
    const each = { id: 1, fact: { ...verdict.fact, kind } };
    assert.doesNotMatch(model.whySuggested(each), /holds nothing personal/);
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
    table("log_one", "2024-01-01T00:00:00Z"),
    table("log_two", "2024-01-01T00:00:00Z"),
    table("orders", "2026-12-01T00:00:00Z"),
    table("never", null),
  ];
  const used = new Set(["crm.log_two"]);
  assert.deepEqual(model.deadPatterns(tables, used, cutoff), [
    { glob: "*_bak", tables: ["crm.contacts_bak", "crm.orders_bak"], newest: "2024-02-01T00:00:00Z" },
    { glob: "audit_*", tables: ["crm.audit_2019", "crm.audit_2020"], newest: "2025-03-01T00:00:00Z" },
  ]);
  // A table goes in one pattern only: the larger group takes it.
  const overlapping = [...tables, table("audit_bak", "2024-03-01T00:00:00Z")];
  assert.deepEqual(
    model.deadPatterns(overlapping, used, cutoff).map((group) => [group.glob, group.tables.length]),
    [["*_bak", 3]],
  );
  // A table a pattern already covers is not offered again.
  assert.deepEqual(model.deadPatterns([table("x_1", "2024-01-01", { covered: { glob: "x_*" } }), table("x_2", "2024-01-01")], new Set(), cutoff), []);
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
  assert.deepEqual(model.cellView(undefined), { kind: "omitted", text: "too large to send" });
  assert.deepEqual(model.cellView(null), { kind: "omitted", text: "too large to send" });
  assert.deepEqual(model.cellView({ value: null, withheld: "expression" }), { kind: "withheld", text: "expression: runs in the source", standIn: false });
  assert.deepEqual(model.cellView({ value: null, error: "bad faker" }), { kind: "error", text: "rule failed: bad faker", standIn: false });
  assert.deepEqual(model.cellView({ value: null }), { kind: "null", text: "∅ null", standIn: false });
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

test("the preview's note says what the switches show", () => {
  assert.match(model.previewNote("real", "none"), /^Real, no masking:/);
  assert.match(model.previewNote("synthetic", "none"), /^Synthetic, no masking:/);
  assert.match(model.previewNote("real", "spec"), /^Real: sampled rows with the rules as the spec stands\./);
  assert.match(model.previewNote("real", "proposals"), /with the rules with every open proposal accepted\./);
  assert.match(model.previewNote("synthetic", "spec"), /^Synthetic: sampled rows with the rules as the spec stands, on the session's server\./);
  assert.match(model.previewNote("synthetic", "proposals"), /every open proposal accepted, on the session's server\. .*italic/);
});

// The assistant's plans, budgets and claims

test("a plan step is sent with the version of the subject it names, or of the survey", () => {
  const versions = new Map([["crm.contacts.email", 41]]);
  assert.deepEqual(model.stepRequest({ path: "subjects/crm.contacts.email/propose", body: { reasoning: "PII." }, version_of: "crm.contacts.email" }, versions, 90), {
    path: "subjects/crm.contacts.email/propose",
    body: { reasoning: "PII.", if_version: 41 },
  });
  assert.deepEqual(model.stepRequest({ path: "subjects/crm.new/propose", body: {}, version_of: "crm.new" }, versions, 90).body, { if_version: 0 });
  assert.deepEqual(model.stepRequest({ path: "sizes", body: { name: "qa" }, version_of: null }, versions, 90).body, { name: "qa", if_version: 90 });
  assert.deepEqual(model.stepRequest({ path: "sizes", body: { if_version: 3 } }, versions, 90).body, { if_version: 90 });
  // The step itself is left as it was.
  const step = { path: "x", body: { a: 1 }, version_of: null };
  model.stepRequest(step, versions, 90);
  assert.deepEqual(step.body, { a: 1 });
});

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
  const [glob, globTime] = timed({ q: "db1.schema4.*" }, []);
  assert.equal(glob.length, 1 + 1 + 50 + 500);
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
  assert.equal(model.describeSupporters([ben]), "Also proposed by ben@example.com.");
  assert.equal(model.describeSupporters([ben, bot, ben]), "Also proposed by ben@example.com, the agent mapper acting for ana@example.com and ben@example.com.");
});

test("a table's time column says why the survey picked it, or who decided it", () => {
  const records = [
    { id: 1, contradicted: false, fact: { fact: "time", column: "old" } },
    { id: 3, contradicted: true, fact: { fact: "time", column: "gone" } },
    { id: 2, contradicted: false, fact: { fact: "time", column: "created_at", indexed: true } },
    { id: 4, contradicted: false, fact: { fact: "volume", rows: 1 } },
  ];
  const fact = model.timeFact(records);
  assert.equal(fact.column, "created_at");
  assert.equal(model.timeFact([]), null);
  assert.equal(model.describeTime(fact, null), "created_at, which the survey picked: indexed.");
  assert.equal(model.describeTime(fact, { choice: { channel: "time", column: "signed_up" }, by: { id: "ana" } }), "signed_up, as ana decided.");
  assert.equal(model.describeTime(null, { choice: { channel: "time" } }), "None: a person decided no column says when a row was made.");
  assert.deepEqual(model.factChips([records[2]]), [{ kind: "time", text: "time: created_at (indexed)" }]);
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
  assert.equal(model.describeWay(core.ways[0]), "Seed crm.contacts on its own time column, created_at");
  assert.equal(model.describeWay(core.ways[1]), "Seed crm.notes, its busiest child, on at, and follow crm.contacts's edges down");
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

test("a batch's preview is counted in words", () => {
  assert.equal(model.describeKind("handling/keep_real"), "keep real");
  assert.equal(model.describeKind("disposition/structure_only"), "kept without its rows");
  assert.equal(model.describeKind("relations"), "relations");
  assert.equal(model.describeKinds({ "disposition/keep": 2, "handling/null": 1 }), "2 kept, 1 null");
  assert.equal(
    model.describeSkipped([
      { subject: "a", why: "question" },
      { subject: "b", why: "question" },
      { subject: "c", why: "needs_handling" },
      { subject: "d", why: "something_new" },
    ]),
    "2 with an open question, 1 that need a handling chosen, 1 something new",
  );
  assert.equal(model.describeSkipped([]), "");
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

test("a batch's dialog says it takes only what the tree shows", () => {
  assert.equal(
    model.describeBatchView({ show: ["unreviewed", "proposed"], changed: "all" }),
    "Only what the tree shows: Proposed, Unreviewed.",
  );
  assert.equal(
    model.describeBatchView({ show: ["proposed"], changed: "pull" }, "*email*"),
    "Only what the tree shows: Proposed; changed since the last pull; matching *email*.",
  );
  assert.equal(model.describeBatchView({ show: [], changed: "session" }), "Only what the tree shows: no status; changed since this session opened.");
});

test("Changes shows a batch as one entry, and a batch in a subject's history", () => {
  const batch = (counts, filter = null) => model.describeChange({ kind: "batch", subject: "crm.public", choice: null, before: "waiting", replaced: null, batch: { accepted: 0, confirmed: 0, kept: 0, filter, ...counts } });
  assert.deepEqual(batch({ accepted: 1, confirmed: 2, kept: 3 }), {
    text: "Accepted 1 proposal, confirmed 2, kept 3 as a build does in crm.public",
    note: "undo takes back all of it",
  });
  assert.equal(batch({ accepted: 4 }, "orders*").text, "Accepted 4 proposals in crm.public (filter orders*)");
  assert.equal(batch({ confirmed: 1 }).text, "Confirmed 1 in crm.public");
  const confirm = model.describeChange({ kind: "confirm", subject: "crm.a.b", choice: { channel: "handling", method: "keep_real" }, before: "unreviewed", replaced: null });
  assert.equal(confirm.note, "undo makes it unreviewed again");
  const who = { id: "ana", kind: "human" };
  const scope = { first: 9, scope: "crm.public" };
  assert.equal(model.describeEvent({ type: "decision.confirmed", actor: who, decision: 4, batch: scope }).text, "ana confirmed a decision in a batch over crm.public");
  assert.equal(model.describeEvent({ type: "decision.accepted", actor: who, decision: 4, batch: { ...scope, filter: "ord*" } }).text, "ana accepted a decision in a batch over crm.public (filter ord*)");
  assert.equal(model.describeEvent({ type: "decision.proposed", actor: who, choice: { channel: "disposition", disposition: "keep" }, batch: scope }).text, "ana chose keep in a batch over crm.public");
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
