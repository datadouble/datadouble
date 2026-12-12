/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view's model: pure functions from the API's answers to the tree the
// page shows, with no DOM and no state of its own, so node's test runner can
// check them. The page (app.js) turns the rows they give into elements.

/** How many of a node's children the page shows before a "show more" row. */
export const PAGE = 100;

/** The kinds of node the tree has, outermost first. */
export const LEVELS = ["database", "schema", "table", "column", "path"];

/** Every event type the session's stream sends; EventSource needs each by name. */
export const EVENT_TYPES = [
  "fact.observed",
  "fact.contradicted",
  "fact.remapped",
  "subject.renamed",
  "decision.proposed",
  "decision.amended",
  "decision.accepted",
  "decision.rejected",
  "decision.superseded",
  "decision.flagged_stale",
  "decision.confirmed",
  "decision.unconfirmed",
  "decision.reopened",
  "question.asked",
  "question.answered",
  "question.withdrawn",
  "code.added",
  "code.updated",
  "inquiry.asked",
  "inquiry.ended",
  "session.opened",
  "session.closed",
  "spec.rendered",
  "spec.adopted",
  "budget.set",
  "preview.viewed",
  "role.granted",
  "agent.granted",
  "grant.revoked",
  "lock.placed",
  "lock.lifted",
];

/** Events that move subjects between keys: the page reads every subject again. */
export const RESHAPING = new Set(["subject.renamed", "fact.remapped", "session.opened"]);

/** The actor kinds whose acceptances no person has looked at. */
const UNREVIEWED_KINDS = new Set(["session", "unknown", "agent"]);

/**
 * The parts of a dotted name such as `crm."order items".id`, unquoted.
 * A part in double quotes may hold dots, and a doubled quote inside it is one quote.
 */
export function splitParts(text) {
  const parts = [];
  let position = 0;
  while (position <= text.length) {
    if (text[position] === '"') {
      let piece = "";
      let end = position + 1;
      for (;;) {
        const close = text.indexOf('"', end);
        if (close < 0) {
          piece += text.slice(end);
          position = text.length;
          break;
        }
        piece += text.slice(end, close);
        if (text[close + 1] === '"') {
          piece += '"';
          end = close + 2;
          continue;
        }
        position = close + 1;
        break;
      }
      parts.push(piece);
    } else {
      const dot = text.indexOf(".", position);
      const stop = dot < 0 ? text.length : dot;
      parts.push(text.slice(position, stop));
      position = stop;
    }
    if (text[position] !== ".") {
      break;
    }
    position += 1;
  }
  return parts;
}

/** A part as a key writes it: bare when it can be, otherwise quoted. */
export function quotePart(part) {
  return /^[A-Za-z0-9_$#-]+$/.test(part) ? part : `"${part.replaceAll('"', '""')}"`;
}

function makeNode(id, level, name, fullName) {
  return {
    id,
    level,
    name,
    fullName,
    key: null,
    summary: null,
    parent: null,
    children: [],
    covered: null,
    unresolved: false,
    reasons: [],
    below: 0,
  };
}

const STRENGTH = ["exclude", "structure_only", "keep"];

/**
 * A table node's disposition as a build applies it: its own accepted decision,
 * or the table pattern that covers it, whichever copies less. A build excludes
 * a table that both an exclude pattern and its own keep name.
 */
export function dispositionOf(table) {
  const own = currentChoice(table, "disposition")?.disposition;
  const pattern = table?.covered?.disposition;
  const found = [own, pattern].filter((each) => each !== undefined);
  found.sort((a, b) => STRENGTH.indexOf(a) - STRENGTH.indexOf(b));
  return found[0];
}

function hasCurrent(summary, channel) {
  return summary !== null && Object.hasOwn(summary.current, channel);
}

/** The choice of a node's current decision on a channel, or null. */
function currentChoice(node, channel) {
  const summary = node?.summary ?? null;
  if (!hasCurrent(summary, channel)) {
    return null;
  }
  const id = summary.current[channel];
  return summary.live.find((brief) => brief.id === id)?.choice ?? null;
}

/** Whether a column or JSON path waits for a handling of its own. */
function needsHandling(node) {
  if (node.level !== "column" && node.level !== "path") {
    return false;
  }
  const column = node.level === "path" ? node.parent : node;
  const table = column?.parent;
  const disposition = table?.level === "table" ? dispositionOf(table) : undefined;
  if (disposition === "exclude" || disposition === "structure_only") {
    return false;
  }
  if (node.level === "path") {
    return !hasCurrent(column?.summary ?? null, "handling");
  }
  return !node.children.some((child) => child.level === "path");
}

/**
 * Why a node is unresolved: each question about it that has no answer yet.
 *
 * - A table needs an accepted disposition: keep, structure_only or exclude,
 *   its own or a table pattern's that covers it.
 * - A column or JSON path of a kept table needs an accepted handling. A
 *   column whose JSON paths are in the tree is answered through them, and a
 *   JSON path is answered by its column's handling when it has none of its
 *   own. The columns of an excluded or structure-only table copy no values,
 *   so they need none.
 * - Any node with a proposed decision, a stale decision or an open question.
 *
 * A database or schema has no decisions of its own; it is unresolved only
 * through what is below it.
 */
export function reasonsOf(node) {
  const summary = node.summary;
  const reasons = [];
  if (node.level === "table" && !hasCurrent(summary, "disposition") && node.covered === null) {
    reasons.push("no disposition");
  }
  if (needsHandling(node) && !hasCurrent(summary, "handling")) {
    reasons.push("no handling");
  }
  if (summary !== null) {
    if (summary.proposed.length > 0) {
      reasons.push("proposed");
    }
    if (summary.stale.length > 0) {
      reasons.push("stale");
    }
    if (summary.questions.length > 0) {
      reasons.push("open question");
    }
  }
  return reasons;
}

/**
 * The tree of a survey's subjects, from GET /subjects' summaries.
 *
 * Tables sit under their database and, for engines with three-part names,
 * their schema; columns under their table; JSON paths under their column.
 * Sources, sizes, table patterns and code bases sit in a group of their own. A table or
 * column with no history of its own still gets a node when something under
 * it has history. Each node knows whether it is unresolved, and `below`
 * counts the unresolved nodes under it. `covered` is GET /subjects' map from
 * a table's key to the table pattern it takes its disposition from.
 */
export function buildTree(summaries, tableParts, covered = {}) {
  const root = makeNode("root", "root", "", "");
  const other = makeNode("group:other", "other", "Sources, sizes, table patterns and code", "Sources, sizes, table patterns and code");
  const nodes = new Map();

  function attach(parentNode, child) {
    child.parent = parentNode;
    parentNode.children.push(child);
  }

  function group(level, parts, parentNode) {
    const id = `${level}:${parts.map(quotePart).join(".")}`;
    let found = nodes.get(id);
    if (found === undefined) {
      found = makeNode(id, level, parts.at(-1), parts.map(quotePart).join("."));
      nodes.set(id, found);
      attach(parentNode, found);
    }
    return found;
  }

  function subject(key, kind, parentKey) {
    let found = nodes.get(key);
    if (found !== undefined) {
      return found;
    }
    if (kind === "table") {
      const parts = splitParts(key);
      let outer = root;
      if (tableParts >= 2) {
        outer = group("database", parts.slice(0, 1), outer);
      }
      if (tableParts >= 3) {
        outer = group("schema", parts.slice(0, tableParts - 1), outer);
      }
      found = makeNode(key, "table", parts.at(-1), key);
      nodes.set(key, found);
      attach(outer, found);
    } else if (kind === "column" || kind === "path") {
      const outerKey = parentKey ?? parentOf(key, kind);
      const outer = subject(outerKey, kind === "column" ? "table" : "column", null);
      const tail = key.slice(outerKey.length + 1);
      found = makeNode(key, kind, kind === "column" ? splitParts(tail).join(".") : tail, key);
      nodes.set(key, found);
      attach(outer, found);
    } else {
      found = makeNode(key, "other", key, key);
      nodes.set(key, found);
      attach(other, found);
    }
    found.key = key;
    return found;
  }

  for (const summary of summaries) {
    subject(summary.key, summary.kind, summary.parent).summary = summary;
  }
  for (const [key, coverage] of Object.entries(covered)) {
    const table = nodes.get(key);
    if (table !== undefined) {
      table.covered = coverage;
    }
  }
  if (other.children.length > 0) {
    root.children.unshift(other);
    other.parent = root;
  }
  count(root);
  return { root, nodes };
}

function parentOf(key, kind) {
  if (kind === "path") {
    return key.slice(0, key.indexOf(":"));
  }
  const parts = splitParts(key);
  return parts.slice(0, -1).map(quotePart).join(".");
}

function count(node) {
  let below = 0;
  for (const child of node.children) {
    count(child);
    below += child.below + (child.unresolved ? 1 : 0);
  }
  node.below = below;
  node.reasons = node.level === "root" ? [] : reasonsOf(node);
  node.unresolved = node.reasons.length > 0;
}

/** The view everyone starts from: every level shown, no filter. */
export const DEFAULT_VIEW = Object.freeze({
  databases: true,
  schemas: true,
  tables: true,
  columns: true,
  unresolved: false,
  filter: "all",
});

/** The filters the page offers, by the name the URL gives them. */
export const FILTERS = {
  all: "Everything",
  unreviewed: "Not reviewed by a person",
  session: "Changed since this session opened",
  pull: "Changed since the last pull",
};

const TOGGLES = ["databases", "schemas", "tables", "columns"];

/** The view a URL's hash names, such as `#hide=schemas,columns&unresolved=1&filter=pull`. */
export function parseHash(hash) {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const hidden = new Set((params.get("hide") ?? "").split(",").filter(Boolean));
  const filter = params.get("filter") ?? "all";
  const view = { ...DEFAULT_VIEW };
  for (const toggle of TOGGLES) {
    view[toggle] = !hidden.has(toggle);
  }
  view.unresolved = params.get("unresolved") === "1";
  view.filter = Object.hasOwn(FILTERS, filter) ? filter : "all";
  return view;
}

/** The hash that names `view`; the default view's is empty. */
export function formatHash(view) {
  const params = new URLSearchParams();
  const hidden = TOGGLES.filter((toggle) => !view[toggle]);
  if (hidden.length > 0) {
    params.set("hide", hidden.join(","));
  }
  if (view.unresolved) {
    params.set("unresolved", "1");
  }
  if (view.filter !== "all") {
    params.set("filter", view.filter);
  }
  const text = params.toString().replaceAll("%2C", ",");
  return text ? `#${text}` : "";
}

/**
 * Whether a node passes the view's filter on its own, without what is below it.
 * `marks` holds the survey's `session` (the session.opened event) and `pulled`
 * (the last pull's event, or 0 before any).
 */
export function passes(node, view, marks) {
  if (view.unresolved && !node.unresolved) {
    return false;
  }
  const summary = node.summary;
  switch (view.filter) {
    case "unreviewed":
      return summary !== null && summary.live.some((decision) => UNREVIEWED_KINDS.has(decision.by.kind));
    case "session":
      return summary !== null && summary.version > marks.session;
    case "pull":
      return summary !== null && summary.version > marks.pulled;
    default:
      return true;
  }
}

function shownLevel(view, level) {
  switch (level) {
    case "database":
      return view.databases;
    case "schema":
      return view.schemas;
    case "table":
      return view.tables;
    default:
      return true;
  }
}

/**
 * The rows the page shows: each open node's children in the view, a page at
 * a time, depth first. Only open nodes' children are visited, so a closed
 * table's thousands of columns cost nothing until it opens.
 *
 * A hidden database, schema or table level lifts what is under it into its
 * parent, named in full. Hidden columns take their JSON paths with them.
 * With a filter or "unresolved only", a node shows when it passes or
 * something below it does. `open` is a Set of node ids, and `shown` a Map of
 * node id to how many children to show.
 */
export function visibleRows(tree, view, marks, open, shown) {
  const filtering = view.unresolved || view.filter !== "all";
  const hits = new Map();

  function hitsOf(node) {
    let found = hits.get(node);
    if (found === undefined) {
      found = passes(node, view, marks) ? 1 : 0;
      for (const child of node.children) {
        found += hitsOf(child);
      }
      hits.set(node, found);
    }
    return found;
  }

  function viewChildren(node, lifted, into) {
    for (const child of node.children) {
      if (!view.columns && (child.level === "column" || child.level === "path")) {
        continue;
      }
      if (filtering && hitsOf(child) === 0) {
        continue;
      }
      if (shownLevel(view, child.level)) {
        into.push({ node: child, lifted });
      } else {
        viewChildren(child, true, into);
      }
    }
    return into;
  }

  const rows = [];
  function walk(node, depth) {
    const children = viewChildren(node, false, []);
    const limit = shown.get(node.id) ?? PAGE;
    for (const { node: child, lifted } of children.slice(0, limit)) {
      const isOpen = open.has(child.id);
      const expandable = viewChildren(child, false, []).length > 0;
      rows.push({
        type: "node",
        node: child,
        depth,
        label: lifted ? child.fullName : child.name,
        expandable,
        open: isOpen && expandable,
      });
      if (isOpen && expandable) {
        walk(child, depth + 1);
      }
    }
    if (children.length > limit) {
      rows.push({ type: "more", node, depth, shown: limit, total: children.length });
    }
  }
  walk(tree.root, 0);
  return rows;
}

/** A decision's choice in a few words. */
/**
 * The header's line about the session's judge pass, from GET /survey's
 * `judge_pass`, or null when the session runs none.
 */
export function describePass(pass) {
  if (pass === null || pass === undefined) {
    return null;
  }
  const columns = `${pass.columns_judged} of ${pass.columns} columns`;
  const tables = `${pass.judged} of ${pass.tables} tables`;
  const judge = pass.model === null ? "with no judge model, so only the detectors ran" : `with ${pass.model}`;
  const failed = pass.failed > 0 ? `, ${pass.failed} failed` : "";
  const latest = pass.errors.length > 0 ? `; latest error: ${pass.errors.at(-1)}` : "";
  const state = {
    starting: "Judge pass starting",
    running: `Judge pass running ${judge}: ${tables}, ${columns} judged${failed}`,
    "waiting for the judge": `Judge pass waiting for the judge model to come back: ${tables}, ${columns} judged${failed}`,
    done: `Judge pass done ${judge}: ${tables}, ${columns} judged${failed}`,
    stopped: `Judge pass stopped: ${tables}, ${columns} judged${failed}`,
    failed: `Judge pass failed, and tries again when the session restarts: ${tables}, ${columns} judged${failed}`,
  }[pass.state];
  return `${state}${latest}`;
}

/** Whether the page should ask the session again how far its judge pass has got. */
export function passMoving(pass) {
  return pass !== null && pass !== undefined && ["starting", "running", "waiting for the judge"].includes(pass.state);
}

export function describeChoice(choice) {
  switch (choice.channel) {
    case "disposition":
      return choice.disposition.replaceAll("_", " ");
    case "handling": {
      const method = choice.method.replaceAll("_", " ");
      if (choice.rule && typeof choice.rule.faker === "string") {
        return `${method}: ${choice.rule.faker}`;
      }
      if (choice.rule && "fixed" in choice.rule) {
        return `${method}: ${JSON.stringify(choice.rule.fixed)}`;
      }
      if (typeof choice.reason === "string") {
        return `${method}: ${choice.reason}`;
      }
      return method;
    }
    case "relations":
      return choice.parent ? `references ${choice.parent}` : "references nothing";
    case "sizes": {
      const seeds = Object.keys(choice.seeds ?? {}).length;
      const extended = choice.extends ? `, extends ${choice.extends}` : "";
      return `${seeds} seed${seeds === 1 ? "" : "s"}${extended}`;
    }
    default:
      return choice.channel;
  }
}

/** An actor as a person reads it: its id, and its kind unless it is a person. */
export function describeActor(actor) {
  if (actor.kind === "human") {
    return actor.id;
  }
  if (actor.kind === "agent") {
    return `${actor.id} (agent of ${actor.sponsor})`;
  }
  return `${actor.id} (${actor.kind})`;
}

/** An ISO time as `YYYY-MM-DD HH:MM` in UTC, short enough for a row. */
export function shortTime(iso) {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) {
    return iso;
  }
  return when.toISOString().slice(0, 16).replace("T", " ");
}

function counted(map) {
  return Object.entries(map ?? {})
    .map(([name, value]) => `${name} ${value}`)
    .join(", ");
}

/**
 * A fact as counts and shapes, the only form the session keeps.
 * An example is the judge's invention, and says so.
 */
export function describeFact(fact) {
  switch (fact.fact) {
    case "count":
      return `${fact.estimated ? "about " : ""}${fact.rows} rows${fact.condition ? ` where ${fact.condition}` : ""}`;
    case "volume":
      return [fact.rows === undefined ? null : `${fact.rows} rows`, fact.bytes === undefined ? null : `${fact.bytes} bytes`]
        .filter(Boolean)
        .join(", ") || "volume unknown";
    case "structure":
      return `${fact.type} (${fact.kind}), ${fact.nullable ? "nullable" : "not null"}`;
    case "shape": {
      const parts = [`${fact.sampled} sampled`, `${fact.nulls} null`];
      if (Object.keys(fact.classes ?? {}).length > 0) {
        parts.push(`classes: ${counted(fact.classes)}`);
      }
      if (Object.keys(fact.signals ?? {}).length > 0) {
        parts.push(`signals: ${counted(fact.signals)}`);
      }
      if (fact.prose) {
        parts.push(`${fact.prose} prose`);
      }
      return `shape: ${parts.join("; ")}`;
    }
    case "distinct":
      return `${fact.distinct} distinct of ${fact.sampled} sampled`;
    case "verdict":
      return `verdict ${fact.kind}, confidence ${fact.confidence} (${fact.agreed} of ${fact.calls} calls, ${fact.model})`;
    case "label":
      return `label ${fact.kind}: ${fact.hits} of ${fact.checked}, best score ${fact.max_score} (${fact.model})`;
    case "example":
      return `synthetic ${fact.kind} example the judge wrote: ${fact.example}`;
    case "reference":
      return `${fact.matched} of ${fact.checked} match ${fact.parent}${fact.declared ? " (declared)" : ""}`;
    case "code_use":
      return `${fact.use} in ${fact.code} ${fact.path}${fact.line ? `:${fact.line}` : ""}`;
    case "rule_trial": {
      const parts = [`changed ${fact.changed} of ${fact.tried}`];
      if (Object.keys(fact.errors ?? {}).length > 0) {
        parts.push(`errors: ${counted(fact.errors)}`);
      }
      if (Object.keys(fact.left ?? {}).length > 0) {
        parts.push(`scan still finds: ${counted(fact.left)}`);
      }
      return `rule trial: ${parts.join("; ")}`;
    }
    default:
      return JSON.stringify(fact);
  }
}

/** What a table pattern gives a table, as its detail says it, or null. */
export function describeCoverage(covered) {
  if (covered === null || covered === undefined) {
    return null;
  }
  const what = covered.disposition === "exclude" ? "Excluded" : "Copied without rows (structure_only)";
  return `${what} by the table pattern ${covered.glob} (${covered.pattern}, decision ${covered.decision})`;
}

/** One piece of evidence: another event, a place in code, or a scan finding's count. */
export function describeEvidence(item) {
  if (item.event !== undefined) {
    return `event ${item.event}`;
  }
  if (item.code !== undefined) {
    return `${item.code} ${item.path}${item.line ? `:${item.line}` : ""}`;
  }
  return `scan ${item.scan}${item.found === undefined ? "" : `, ${item.found} found`}`;
}

/**
 * What a person may do to a decision from the page, if they hold the owner's role.
 * A proposal can be accepted or rejected. An accepted decision that is stale,
 * or that only a session accepted, can be accepted again, which reviews it.
 * One adopted from a starting spec is confirmed instead.
 */
export function actionsFor(decision, owner) {
  if (!owner) {
    return [];
  }
  if (decision.status === "proposed") {
    return ["accept", "reject"];
  }
  if (decision.status !== "accepted") {
    return [];
  }
  if (decision.stale.length > 0 || decision.review === "unreviewed") {
    return ["accept"];
  }
  return decision.review === "adopted" ? ["confirm"] : [];
}

/**
 * The keys a burst of events touched, and whether the page must read every
 * subject again: when a subject moved, or the burst is too big to read one by one.
 */
export function touched(events, most = 40) {
  const keys = new Set();
  let everything = false;
  for (const event of events) {
    if (RESHAPING.has(event.type)) {
      everything = true;
    }
    if (typeof event.subject === "string") {
      keys.add(event.subject);
      // A table pattern's decision reaches every table it matches.
      if (event.subject.startsWith("pattern/")) {
        everything = true;
      }
    }
  }
  return { keys: [...keys], everything: everything || keys.size > most };
}

/**
 * What the page does after its event stream fails, given what `GET /me` then
 * says (`probe`: "ok", "unauthorized" or "unreachable") and whether the
 * session has closed. The page never leaves reconnecting to EventSource: a
 * stream ends when its sign-in dies, and reconnecting then would only fail.
 *
 * - "signed-out": the sign-in or token no longer works; stop and say so.
 * - "stop": the session closed; nothing more will come.
 * - "reconnect": open the stream again from the last event seen.
 */
export function afterStreamError(probe, closed) {
  if (probe === "unauthorized") {
    return "signed-out";
  }
  if (closed) {
    return "stop";
  }
  return "reconnect";
}

/** How long to wait before reconnecting attempt `attempt` (from 0): 1 s doubling to 30 s. */
export function retryDelay(attempt) {
  return Math.min(1000 * 2 ** attempt, 30000);
}
