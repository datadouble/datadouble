/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view's model: pure functions from the API's answers to what the
// page shows, with no DOM and no state of its own, so node's test runner can
// check them. The page (app.js) turns what they give into elements.

/** How many of a node's children the page shows before a "show more" row. */
export const PAGE = 100;

/** The kinds of node the schema tree has, outermost first. */
export const LEVELS = ["database", "schema", "table", "column", "path"];

/** Every event type the session's stream sends; EventSource needs each by name. */
export const EVENT_TYPES = [
  "fact.observed",
  "fact.contradicted",
  "fact.remapped",
  "subject.renamed",
  "decision.proposed",
  "decision.supported",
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
  "code.removed",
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

/** Events that change who may do what: the page reads `GET /me` and `GET /access` again. */
export const ACCESS_EVENTS = new Set(["role.granted", "agent.granted", "grant.revoked", "lock.placed", "lock.lifted", "budget.set"]);

/**
 * The actor kinds whose acceptances no person has looked at. A policy's are
 * reviewed: a person accepted the policy.
 */
const UNREVIEWED_KINDS = new Set(["session", "unknown", "agent"]);

// Subject keys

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

/** The kinds of subject that live outside the schema tree, each on a tab of its own. */
export const OTHER_KINDS = ["size", "pattern", "code", "policy"];

/** A size, pattern, code or policy key without its prefix: `size/qa` is `qa`. */
export function nameOf(key) {
  const slash = key.indexOf("/");
  return slash < 0 ? key : key.slice(slash + 1);
}

// Glob matching, for the name filter and for scoped roles

function globRegex(pattern) {
  let source = "";
  for (const character of pattern) {
    if (character === "*") {
      source += ".*";
    } else if (character === "?") {
      source += ".";
    } else {
      source += character.replace(/[.+^${}()|[\]\\]/g, "\\$&");
    }
  }
  return new RegExp(`^${source}$`, "i");
}

/** Where a key can be cut into a shorter key: after each dot or colon that starts a part. */
function cuts(key) {
  const found = [0];
  for (let index = 0; index < key.length; index += 1) {
    if (key[index] === "." || key[index] === ":") {
      found.push(index + 1);
    }
  }
  return found;
}

/**
 * Whether a name filter matches a key. A filter without `*` or `?` matches
 * any key that holds it; one with them must match a whole key or the end of
 * one from a part boundary, so `orders.*` finds every column of `orders`
 * and `*email*` every key with `email` in it. Case doesn't matter.
 */
export function nameMatches(filter, key) {
  const wanted = filter.trim();
  if (wanted === "") {
    return true;
  }
  if (!/[*?]/.test(wanted)) {
    return key.toLowerCase().includes(wanted.toLowerCase());
  }
  const regex = globRegex(wanted);
  return cuts(key).some((start) => regex.test(key.slice(start)));
}

/**
 * Whether a role grant's `within` entry holds a key: the key itself, anything
 * inside it, or anything inside what a glob such as `crm.leads.*` matches.
 */
export function within(entry, key) {
  const regex = globRegex(entry);
  const ends = [...cuts(key).slice(1).map((start) => start - 1), key.length];
  return ends.some((end) => regex.test(key.slice(0, end)));
}

const RANK = { contributor: 1, decider: 2, owner: 3 };

/** The caller's role at a subject: their own, or a live grant's that holds it, whichever is higher. */
export function roleAt(me, key) {
  if (me === null || me === undefined) {
    return null;
  }
  let best = me.role;
  for (const grant of me.granted?.roles ?? []) {
    if (grant.revoked !== null && grant.revoked !== undefined) {
      continue;
    }
    const holds = key === null || grant.within.length === 0 || grant.within.some((entry) => within(entry, key));
    if (holds && (RANK[grant.role] ?? 0) > (RANK[best] ?? 0)) {
      best = grant.role;
    }
  }
  return best;
}

/** Whether the caller decides at a subject (a decider's or an owner's role there). */
export function decidesAt(me, key) {
  return (RANK[roleAt(me, key)] ?? 0) >= RANK.decider;
}

// The schema tree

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
    kept: null,
    below: 0,
    status: null,
    worst: null,
    tally: {},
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
  return summary !== null && summary !== undefined && Object.hasOwn(summary.current, channel);
}

/** The choice of a node's current decision on a channel, or null. */
export function currentChoice(node, channel) {
  const summary = node?.summary ?? null;
  if (!hasCurrent(summary, channel)) {
    return null;
  }
  const id = summary.current[channel];
  return summary.live.find((brief) => brief.id === id)?.choice ?? null;
}

/** A summary's current decision on a channel, in brief, or null. */
export function currentLive(summary, channel) {
  if (!hasCurrent(summary, channel)) {
    return null;
  }
  return summary.live.find((brief) => brief.id === summary.current[channel]) ?? null;
}

/** A summary's newest open proposal, on any channel, or null. */
export function newestProposal(summary) {
  const proposals = (summary?.live ?? []).filter((brief) => brief.status === "proposed");
  return proposals.length === 0 ? null : proposals.reduce((a, b) => (b.id > a.id ? b : a));
}

function tableOf(node) {
  let found = node;
  while (found !== null && found.level !== "table") {
    found = found.parent;
  }
  return found;
}

function rewritten(node) {
  return (node.summary?.rewritten_by ?? []).length > 0;
}

/** Whether a column or JSON path waits for a handling of its own. */
function needsHandling(node) {
  if (node.level !== "column" && node.level !== "path") {
    return false;
  }
  const column = node.level === "path" ? node.parent : node;
  const table = tableOf(node);
  const disposition = table === null ? undefined : dispositionOf(table);
  if (disposition === "exclude" || disposition === "structure_only") {
    return false;
  }
  if (rewritten(node) || (node.level === "path" && rewritten(column))) {
    return false;
  }
  if (node.level === "path") {
    return !hasCurrent(column?.summary ?? null, "handling");
  }
  return !node.children.some((child) => child.level === "path");
}

/**
 * Why the session counts a node unresolved: a proposed decision, a stale one
 * or an open question about it. The session decides this (its summary's
 * `unresolved`); the page only names the reasons, and never counts anything
 * else as unresolved.
 */
export function reasonsOf(node) {
  const summary = node.summary;
  const reasons = [];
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
 * What a build does with a node nobody has decided, in words, or null when a
 * decision, a table pattern or a hook covers it, or when a question asks
 * which of the spec's rules it should have: a build uses the spec as written
 * until someone picks. A build keeps a table with
 * no disposition, and copies the real values of a column or JSON path of a
 * kept table with no handling. Such a node waits for a person to look, as an
 * unreviewed decision does, but blocks nothing.
 */
export function keptOf(node) {
  if ((node.summary?.choosing ?? 0) > 0) {
    return null;
  }
  if (node.level === "table") {
    return !hasCurrent(node.summary, "disposition") && node.covered === null ? "Kept: no disposition yet" : null;
  }
  if (!needsHandling(node) || hasCurrent(node.summary, "handling")) {
    return null;
  }
  const judged = node.summary?.judged ?? null;
  if (judged === "none") {
    return "Kept real: the judge found nothing personal";
  }
  if (judged === null) {
    return "Kept real: nobody has judged it yet";
  }
  return `Kept real: no handling yet, though the judge read it as ${judged.replaceAll("_", " ")}`;
}

/**
 * Whether a person may confirm what a build does with an undecided node in
 * one step: keep a table, or keep the real values of a column the judge
 * found nothing personal in. A column the judge read as personal, or nobody
 * judged, needs a handling chosen.
 */
export function confirmable(node) {
  return Boolean(node.kept) && (node.level === "table" || node.summary?.judged === "none");
}

/**
 * The statuses a subject can have, most urgent first. Each has a color in
 * the page's style sheet, and an icon and a word so that color is never the
 * only sign of it.
 */
export const STATUSES = [
  { id: "question", icon: "?", label: "Question", help: "Has an open question" },
  { id: "stale", icon: "⟳", label: "Stale", help: "Rests on something that changed" },
  { id: "proposed", icon: "◐", label: "Proposed", help: "Has a proposal waiting for a person" },
  { id: "unresolved", icon: "⨯", label: "Unresolved", help: "The session counts it unresolved for a reason none of the other statuses names" },
  { id: "unreviewed", icon: "◇", label: "Unreviewed", help: "Accepted by the session or an agent, or kept because nobody decided, and no person has looked" },
  { id: "accepted", icon: "✓", label: "Accepted", help: "A person accepted it" },
  { id: "adopted", icon: "≡", label: "From spec", help: "Adopted from the spec the survey started from, not yet confirmed" },
  { id: "excluded", icon: "⊘", label: "Excluded", help: "The table is left out of the copy, with whatever waits in it" },
];

const ORDER = STATUSES.map((status) => status.id);

/** The statuses that wait for a person. */
export const ATTENTION = ["question", "stale", "proposed", "unresolved", "unreviewed"];

/** A status's icon, word and help, by id. */
export function statusInfo(id) {
  return STATUSES.find((status) => status.id === id) ?? null;
}

function moreUrgent(a, b) {
  if (a === null) {
    return b;
  }
  if (b === null) {
    return a;
  }
  return ORDER.indexOf(a) <= ORDER.indexOf(b) ? a : b;
}

/**
 * A subject's status: the most urgent that applies. A table that is left
 * out, and everything in it, reads as excluded whatever waits there: no
 * build copies it, so its questions, proposals and unreviewed decisions
 * count under Excluded, and hide with it. A database or schema has no
 * status of its own.
 */
export function statusOf(node) {
  const summary = node.summary;
  const table = tableOf(node);
  if (table !== null && dispositionOf(table) === "exclude") {
    return "excluded";
  }
  if (summary !== null) {
    if (summary.questions.length > 0) {
      return "question";
    }
    if (summary.stale.length > 0) {
      return "stale";
    }
    if (summary.proposed.length > 0) {
      return "proposed";
    }
    if (summary.unresolved) {
      return "unresolved";
    }
    if (summary.unreviewed.length > 0) {
      return "unreviewed";
    }
  }
  if (node.kept !== null && node.kept !== undefined) {
    return "unreviewed";
  }
  if (summary !== null && Object.keys(summary.current).length > 0) {
    return summary.adopted.length > 0 ? "adopted" : "accepted";
  }
  if (node.level === "table" && node.covered !== null) {
    return "accepted";
  }
  if (rewritten(node)) {
    return "accepted";
  }
  return null;
}

/**
 * The schema tree of a survey's subjects, from GET /subjects' summaries.
 *
 * Tables sit under their database and, for engines with three-part names,
 * their schema; columns under their table; JSON paths under their column.
 * A table or column with no history of its own still gets a node when
 * something under it has history. Sizes, table patterns, code bases and
 * policies are not in the tree: `others` holds their summaries by kind, for
 * their own tabs. Each node knows its reasons, its status, the most urgent
 * status at or below it (`worst`), how many nodes below it have each
 * status (`tally`), how many below it the session counts unresolved
 * (`below`), and what a build does with it when nobody decided (`kept`). `covered` is GET /subjects' map from a table's key to
 * the table pattern it takes its disposition from.
 */
export function buildTree(summaries, tableParts, covered = {}) {
  const root = makeNode("root", "root", "", "");
  const nodes = new Map();
  const others = Object.fromEntries(OTHER_KINDS.map((kind) => [kind, []]));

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
    let outer = root;
    if (kind === "table") {
      const parts = splitParts(key);
      if (tableParts >= 2) {
        outer = group("database", parts.slice(0, 1), outer);
      }
      if (tableParts >= 3) {
        outer = group("schema", parts.slice(0, tableParts - 1), outer);
      }
      found = makeNode(key, "table", parts.at(-1), key);
    } else {
      const outerKey = parentKey ?? parentOf(key, kind);
      outer = subject(outerKey, kind === "column" ? "table" : "column", null);
      const tail = key.slice(outerKey.length + 1);
      found = makeNode(key, kind, kind === "column" ? splitParts(tail).join(".") : tail, key);
    }
    nodes.set(key, found);
    attach(outer, found);
    found.key = key;
    return found;
  }

  for (const summary of summaries) {
    if (summary.kind === "table" || summary.kind === "column" || summary.kind === "path") {
      subject(summary.key, summary.kind, summary.parent).summary = summary;
    } else {
      (others[summary.kind] ?? (others[summary.kind] = [])).push(summary);
    }
  }
  for (const [key, coverage] of Object.entries(covered)) {
    const table = nodes.get(key);
    if (table !== undefined) {
      table.covered = coverage;
    }
  }
  count(root);
  return { root, nodes, others };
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
  const tally = {};
  let worst = null;
  for (const child of node.children) {
    count(child);
    below += child.below + (child.unresolved ? 1 : 0);
    for (const [status, n] of Object.entries(child.tally)) {
      tally[status] = (tally[status] ?? 0) + n;
    }
    if (child.status !== null) {
      tally[child.status] = (tally[child.status] ?? 0) + 1;
    }
    worst = moreUrgent(worst, child.worst);
  }
  node.below = below;
  node.tally = tally;
  node.reasons = node.level === "root" ? [] : reasonsOf(node);
  node.unresolved = node.summary?.unresolved === true;
  node.kept = ["table", "column", "path"].includes(node.level) ? keptOf(node) : null;
  node.status = node.level === "root" || node.level === "database" || node.level === "schema" ? null : statusOf(node);
  node.worst = moreUrgent(node.status, worst);
}

/**
 * The words on a closed row's pill for what waits below it, such as `◇ 3`.
 * A table's questions are on its columns or paths, and a column's on its
 * JSON paths, not on the row itself, whose own Questions card may say none
 * are open, so its question pill says where: `? 1 in columns`, `? 1 in paths`.
 */
export function tallyWords(node, status) {
  const words = `${statusInfo(status).icon} ${node.tally[status]}`;
  const where = { table: "columns", column: "paths" }[node.level];
  return where !== undefined && status === "question" ? `${words} in ${where}` : words;
}

// The view, as the URL's hash names it

/** The tabs, in order. */
export const TABS = [
  { id: "schema", label: "Schema" },
  { id: "sources", label: "Sources" },
  { id: "sizes", label: "Sizes" },
  { id: "patterns", label: "Table patterns" },
  { id: "code", label: "Code" },
  { id: "hooks", label: "Hooks" },
];

/** The view everyone starts from: the Schema tab, showing what waits for a person. */
export const DEFAULT_VIEW = Object.freeze({
  tab: "schema",
  q: "",
  show: Object.freeze([...ATTENTION]),
  changed: "all",
  subject: null,
});

/** The "changed since" filters, by the name the URL gives them. */
export const CHANGED = {
  all: "Any time",
  session: "Changed since this session opened",
  pull: "Changed since the last pull",
};

/** The view a URL's hash names, such as `#tab=schema&q=*email*&show=proposed,stale&s=crm.contacts`. */
export function parseHash(hash) {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const tab = params.get("tab") ?? "schema";
  const changed = params.get("changed") ?? "all";
  const show = params.has("show") ? params.get("show").split(",").filter((id) => ORDER.includes(id)) : [...ATTENTION];
  return {
    tab: TABS.some((each) => each.id === tab) ? tab : "schema",
    q: params.get("q") ?? "",
    show,
    changed: Object.hasOwn(CHANGED, changed) ? changed : "all",
    subject: params.get("s"),
  };
}

/** The hash that names `view`; the default view's is empty. */
export function formatHash(view) {
  const params = new URLSearchParams();
  if (view.tab !== "schema") {
    params.set("tab", view.tab);
  }
  if (view.q !== "") {
    params.set("q", view.q);
  }
  const show = ORDER.filter((id) => view.show.includes(id));
  if (show.join(",") !== ATTENTION.join(",")) {
    params.set("show", show.join(","));
  }
  if (view.changed !== "all") {
    params.set("changed", view.changed);
  }
  if (view.subject !== null && view.subject !== undefined) {
    params.set("s", view.subject);
  }
  const text = params.toString().replaceAll("%2C", ",").replaceAll("%2A", "*");
  return text ? `#${text}` : "";
}

/**
 * Whether a node passes the view on its own, without what is below it: its
 * status is one the view shows, its key matches the name filter, and it
 * changed when the view asks. `marks` holds the survey's `session` (the
 * session.opened event) and `pulled` (the last pull's event, or 0 before any).
 */
export function passes(node, view, marks) {
  return node.status !== null && view.show.includes(node.status) && matchesView(node, view, marks);
}

/** Whether a node passes the view's name filter and "changed since" filter, whatever its status. */
export function matchesView(node, view, marks) {
  if (!nameMatches(view.q, node.key ?? node.fullName)) {
    return false;
  }
  const summary = node.summary;
  switch (view.changed) {
    case "session":
      return summary !== null && summary.version > marks.session;
    case "pull":
      return summary !== null && summary.version > marks.pulled;
    default:
      return true;
  }
}

/** Whether a node's acceptances are all unreviewed: what "Unreviewed" means for a summary. */
export function unreviewedBy(summary) {
  return summary.live.some((decision) => decision.status === "accepted" && UNREVIEWED_KINDS.has(decision.by.kind));
}

/**
 * The rows the Schema tab's list shows: each open node's children that the
 * view lets through, a page at a time, depth first. Only open nodes'
 * children are visited, so a closed table's thousands of columns cost
 * nothing until it opens. A node shows when it passes the view or something
 * below it does. While a name filter is typed, the nodes that lead to a
 * match open by themselves, so the matches are in view. `open` is a Set of
 * node ids, and `shown` a Map of node id to how many children to show.
 */
export function visibleRows(tree, view, marks, open, shown) {
  const hits = new Map();
  const searching = view.q.trim() !== "";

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

  const rows = [];
  function walk(node, depth) {
    const children = node.children.filter((child) => hitsOf(child) > 0);
    const limit = shown.get(node.id) ?? PAGE;
    for (const child of children.slice(0, limit)) {
      const expandable = child.children.some((each) => hitsOf(each) > 0);
      const forced = searching && expandable && !passes(child, view, marks);
      const isOpen = expandable && (open.has(child.id) || forced);
      rows.push({ type: "node", node: child, depth, label: child.name, expandable, open: isOpen, hits: hitsOf(child) });
      if (isOpen) {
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

/**
 * How many subjects in the schema tree have each status. Each has one, so
 * the counts add up to the subjects. Given a view, only the subjects its
 * name filter and "changed since" filter let through count, so the toggles
 * count what the tree would show.
 */
export function statusCounts(tree, view = null, marks = null) {
  if (view === null || (view.q.trim() === "" && view.changed === "all")) {
    return Object.fromEntries(ORDER.map((id) => [id, tree.root.tally[id] ?? 0]));
  }
  const counts = Object.fromEntries(ORDER.map((id) => [id, 0]));
  for (const node of tree.nodes.values()) {
    if (node.status !== null && matchesView(node, view, marks)) {
      counts[node.status] += 1;
    }
  }
  return counts;
}

/** Whether a summary of a size, pattern, code base or policy waits for a person. */
function waiting(summary) {
  return summary.proposed.length + summary.stale.length + summary.questions.length + summary.unreviewed.length > 0;
}

/** What each tab's count counts, for its tooltip. */
export const TAB_COUNT_HELP = {
  schema: "Tables, columns and paths waiting for a person: the Question, Stale, Proposed, Unresolved and Unreviewed counts added up",
  sources: "Sources with a connection variable that isn't set where the session runs",
  sizes: "Sizes with a proposal, a stale decision, an open question or an acceptance no person has reviewed",
  patterns: "Table patterns with a proposal, a stale decision, an open question or an acceptance no person has reviewed",
  code: "Code bases waiting for a person, and excluded tables that some code uses",
  hooks: "Hooks that write columns they don't declare, or whose statements wait as proposed rules",
};

/**
 * Each tab's count of the items waiting for a person: subjects in the tree
 * with a status that waits; sources whose connection variables aren't set;
 * sizes, patterns and code bases with a proposal, a stale decision, an open
 * question or an unreviewed acceptance; hooks that write columns they don't
 * declare, or whose statements wait as proposed rules.
 */
export function tabCounts(tree, survey, extra = {}) {
  const schema = ATTENTION.reduce((total, id) => total + (tree.root.tally[id] ?? 0), 0);
  const sources = (survey?.sources ?? []).filter((source) => source.variables.some((variable) => !variable.set)).length;
  const others = (kind) => (tree.others[kind] ?? []).filter(waiting).length;
  const coverage = extra.code?.coverage?.excluded_used?.length ?? 0;
  const hooks = (extra.hooks ?? []).filter((hook) => hook.check === "writes_undeclared" || (hook.proposals ?? []).some((proposal) => proposal.state === "open")).length;
  return {
    schema,
    sources,
    sizes: others("size"),
    patterns: others("pattern"),
    code: others("code") + coverage,
    hooks,
  };
}

// Words

/** What a disposition does to a table, as a sentence says it: kept, kept without its rows, excluded. */
export function dispositionDone(disposition) {
  return { keep: "kept", structure_only: "kept without its rows", exclude: "excluded" }[disposition] ?? disposition.replaceAll("_", " ");
}

/** A decision's choice in a few words. */
export function describeChoice(choice) {
  switch (choice.channel) {
    case "disposition":
      return choice.disposition.replaceAll("_", " ");
    case "handling": {
      const method = choice.method.replaceAll("_", " ");
      if (choice.rule && typeof choice.rule.faker === "string") {
        return `${method}: ${choice.rule.faker}${choice.rule.unique ? ", unique" : ""}`;
      }
      if (choice.rule && "fixed" in choice.rule) {
        return `${method}: ${JSON.stringify(choice.rule.fixed)}`;
      }
      if (choice.rule && Array.isArray(choice.rule.scrub)) {
        return `${method}: ${choice.rule.scrub.join(", ")}`;
      }
      if (choice.rule && typeof choice.rule.expression === "string") {
        return `${method}: ${choice.rule.expression}${choice.where ? ` where ${choice.where}` : ""}`;
      }
      return method;
    }
    case "relations":
      return choice.parent ? `references ${choice.parent}` : "references nothing";
    case "time":
      return choice.column ? `time column ${choice.column}` : "no time column";
    case "sizes": {
      const seeds = Object.keys(choice.seeds ?? {}).length;
      const extended = choice.extends ? `, extends ${choice.extends}` : "";
      const edges = (choice.follow ?? []).length;
      const followed = edges === 0 ? "" : `, follows ${edges} edge${edges === 1 ? "" : "s"} down`;
      return `${seeds} seed${seeds === 1 ? "" : "s"}${extended}${followed}`;
    }
    case "policy":
      return choice.statement;
    default:
      return choice.channel;
  }
}

/** Who an actor is, in a word or two, for a row: a person or agent by id, the survey, the session, its judge. */
export function shortActor(actor) {
  if (actor.kind === "session") {
    if (actor.model) {
      return "judge";
    }
    return actor.id.replace(/^session\//, "");
  }
  if (actor.kind === "unknown") {
    return "hand edit";
  }
  return actor.id;
}

/**
 * What a row says about its subject, one thing at a time: what a build will
 * do with it (`text`), then who said so (`by`). A decision names who last
 * accepted it, or `spec` when it came from the starting spec; a table
 * pattern names itself; a hook is its own source; a subject nobody decided
 * says what a build does anyway, by `default`, or by the `judge` when the
 * judge found nothing personal in it. One the judge read as something
 * personal says what the judge read, with `warn` set, so a column that may
 * hold personal data never looks settled. An open proposal that would change
 * that is `proposed`, shown as `text → proposed`; one that would leave it
 * as it is only names who proposed it.
 */
export function rowSummary(node) {
  const proposal = newestProposal(node.summary);
  const channel = node.level === "table" ? "disposition" : "handling";
  let text = "";
  let by = null;
  let pattern = null;
  let warn = false;
  const live = currentLive(node.summary, channel);
  const hook = node.summary?.rewritten_by?.[0];
  if (node.level !== "table" && node.level !== "column" && node.level !== "path") {
    return { text, by, warn, proposed: null, pattern };
  }
  if (live !== null) {
    text = describeChoice(live.choice);
    by = live.review === "adopted" ? "spec" : shortActor(live.by);
  } else if (node.level === "table" && node.covered) {
    text = node.covered.disposition.replaceAll("_", " ");
    by = `pattern ${node.covered.glob}`;
    pattern = node.covered.glob;
  } else if (node.level !== "table" && hook !== undefined) {
    text = hook.label;
  } else if ((node.summary?.choosing ?? 0) > 0) {
    text = "undecided";
    by = `${node.summary.choosing} rules in the spec`;
    warn = true;
  } else if (node.kept) {
    text = node.level === "table" ? "keep" : "keep real";
    const judged = node.summary?.judged ?? null;
    if (judged === "none") {
      by = "judge";
    } else if (node.level !== "table" && judged !== null) {
      by = `judge read ${judged.replaceAll("_", " ")}`;
      warn = true;
    } else {
      by = "default";
    }
  }
  let proposed = proposal === null ? null : describeChoice(proposal.choice);
  if (proposed !== null && proposed === text) {
    by = shortActor(proposal.by);
    proposed = null;
    warn = false;
  } else if (proposed !== null) {
    by = null;
    warn = false;
  }
  return { text, by, warn, proposed, pattern };
}

/**
 * The buttons on a row, for a caller with `role` at its subject (roleAt), as
 * the session's role rules allow them: anyone signed in asks inquiries,
 * answers questions and proposes; only a decider or an owner there accepts,
 * rejects and changes outright. A caller with no role gets none.
 */
export function rowActions(node, role) {
  const actions = [];
  if (role === null || role === undefined) {
    return actions;
  }
  const decides = (RANK[role] ?? 0) >= RANK.decider;
  const summary = node.summary;
  const proposal = newestProposal(summary);
  if (proposal !== null && decides) {
    const what = describeChoice(proposal.choice);
    const verb = rowSummary(node).proposed === null ? "Confirm" : "Accept";
    actions.push({ action: "accept", icon: "✓", label: `${verb} ${what}` }, { action: "reject", icon: "✕", label: `Reject ${what}` });
  }
  if ((summary?.questions ?? []).length > 0) {
    actions.push({ action: "answer", icon: "? Answer", label: "Answer the question" });
  }
  if (confirmable(node) && proposal === null && decides) {
    const what = node.level === "table" ? "keep" : "keep real";
    actions.push({ action: "confirm", icon: "✓", label: `Confirm: ${what}` });
  }
  if ((node.level === "column" || node.level === "path") && proposal === null && node.kept) {
    actions.push({ action: "ask", icon: "✦", label: "Ask the judge to propose a handling" });
  }
  if (node.level === "table" && node.covered && currentChoice(node, "disposition") === null) {
    actions.push({ action: "pattern", icon: "→", label: `Go to the pattern ${node.covered.glob}` });
  }
  if (node.key !== null) {
    const what = node.level === "table" ? "disposition" : "handling";
    const label = decides ? (proposal === null ? `Change ${what}` : "Change to something else") : `Propose a different ${what}`;
    actions.push({ action: "change", icon: "✎", label });
  }
  return actions;
}

/** Whether a caller with `role` at a question's subject may answer it: one addressed to deciders or owners needs that role. */
export function mayAnswer(question, role) {
  const needs = { "role/decider": RANK.decider, "role/owner": RANK.owner }[question.to ?? ""] ?? RANK.contributor;
  return (RANK[role] ?? 0) >= needs;
}

/** The names a subject sits inside, outermost first: database, schema and table. */
export function crumbs(node, withSource = false) {
  const names = [];
  let found = node.parent;
  while (found !== null && found.level !== "root") {
    names.unshift(found.name);
    found = found.parent;
  }
  // With several sources, the path starts with the one that holds the table, when known.
  const table = withSource ? tableOf(node) : null;
  const source = table?.summary?.source ?? null;
  return source === null ? names : [source, ...names];
}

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

/** The judge pass's progress, 0 to 1, and its state in one word, for the header's bar. */
export function passProgress(pass) {
  if (pass === null || pass === undefined) {
    return null;
  }
  const fraction = pass.tables === 0 ? 1 : pass.judged / pass.tables;
  const word = { starting: "starting", running: "running", "waiting for the judge": "waiting", done: "done", stopped: "stopped", failed: "failed" }[pass.state];
  return { fraction: Math.max(0, Math.min(1, fraction)), word };
}

/** Whether the page should ask the session again how far its judge pass has got. */
export function passMoving(pass) {
  return pass !== null && pass !== undefined && ["starting", "running", "waiting for the judge"].includes(pass.state);
}

/**
 * An actor in plain words: a person by their name, an agent with the person
 * it acts for, the survey and the refine session by what they are, and
 * someone the survey can't name, such as a hand edit to a spec, as such.
 */
export function describeActor(actor) {
  switch (actor.kind) {
    case "human":
      return actor.id;
    case "agent":
      return `the agent ${actor.id} acting for ${actor.sponsor}`;
    case "session": {
      const name = actor.id.replace(/^session\//, "");
      const what = { survey: "the survey", refine: "the refine session" }[name] ?? `the ${name} session`;
      return actor.model ? `${what}'s judge` : what;
    }
    default:
      return "someone the survey can't name, such as a hand edit to the spec";
  }
}

/** Who else proposed a decision's choice while it was open, as a sentence; null for nobody. */
export function describeSupporters(supporters) {
  if (!supporters || supporters.length === 0) {
    return null;
  }
  const names = supporters.map(describeActor);
  const listed = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
  return `Also proposed by ${listed}.`;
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
 * An example is the judge's invention, and says so, with how many sampled
 * values the session checked it against and how many examples it dropped.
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
      return `verdict ${fact.kind}, confidence ${fact.confidence} (${fact.agreed} of ${fact.calls} calls, ${fact.model})${fact.reason ? `: ${fact.reason}` : ""}`;
    case "label":
      return `label ${fact.kind}: ${fact.hits} of ${fact.checked}, best score ${fact.max_score} (${fact.model})`;
    case "example":
      return `synthetic ${fact.kind} example the judge wrote: ${fact.example} ${describeCheck(fact)}`;
    case "reference":
      if (fact.declared && fact.checked === 0) {
        return `declared reference to ${fact.parent}`;
      }
      return `${fact.matched} of ${fact.checked} match ${fact.parent}${fact.declared ? " (declared)" : ""}`;
    case "time":
      return `time column ${fact.column}: ${timeReasons(fact)}`;
    case "core":
      return describeCore(fact);
    case "seed":
      return `seeding ${fact.table} on ${fact.column} over ${fact.days} days selects ${fact.estimated ? "about " : ""}${fact.selected} rows, ${fact.rows} rows and ${fact.bytes} bytes in all`;
    case "code_use":
      return `${fact.use} in ${fact.code} ${fact.path}${fact.line ? `:${fact.line}` : ""}`;
    case "rule_trial": {
      const parts = [`changed ${fact.changed} of ${fact.tried}`];
      parts.push(Object.keys(fact.errors ?? {}).length > 0 ? `errors: ${counted(fact.errors)}` : "no errors");
      parts.push(Object.keys(fact.left ?? {}).length > 0 ? `scan still finds: ${counted(fact.left)}` : "the PII scan finds nothing left");
      return `rule trial: ${parts.join("; ")}`;
    }
    default:
      return JSON.stringify(fact);
  }
}

/** How an example was checked against the values sampled from its subject, in words. */
export function describeCheck(fact) {
  const checked = fact.checked ?? 0;
  const rejected = fact.rejected ?? 0;
  const dropped = rejected === 0 ? "none dropped" : `${rejected} earlier example${rejected === 1 ? "" : "s"} dropped as too close`;
  return `(checked against ${checked} sampled value${checked === 1 ? "" : "s"}, ${dropped})`;
}

/**
 * The facts a subject's detail shows as chips: the newest live fact of each
 * kind, in words, plus how many places in code use it.
 */
export function factChips(facts) {
  const newest = new Map();
  let uses = 0;
  const files = new Set();
  for (const record of facts) {
    if (record.contradicted) {
      continue;
    }
    const fact = record.fact;
    if (fact.fact === "code_use") {
      uses += 1;
      files.add(`${fact.code} ${fact.path}`);
      continue;
    }
    if (fact.fact === "example" || fact.fact === "reference") {
      continue;
    }
    const before = newest.get(fact.fact);
    if (before === undefined || before.id < record.id) {
      newest.set(fact.fact, record);
    }
  }
  const order = ["structure", "volume", "time", "core", "count", "shape", "distinct", "verdict", "label", "rule_trial"];
  const chips = order.filter((kind) => newest.has(kind)).map((kind) => ({ kind, text: chipText(newest.get(kind).fact) }));
  if (uses > 0) {
    chips.push({ kind: "code_use", text: `code: ${uses} use${uses === 1 ? "" : "s"} in ${files.size} file${files.size === 1 ? "" : "s"}` });
  }
  return chips;
}

function chipText(fact) {
  switch (fact.fact) {
    case "structure":
      return `${fact.type} ${fact.nullable ? "nullable" : "not null"}`;
    case "shape": {
      const signals = Object.entries(fact.signals ?? {}).map(([name, value]) => `${name} ${value}/${fact.sampled}`);
      return [`${fact.sampled} sampled · ${fact.nulls} null`, ...signals.map((each) => `detector: ${each}`)].join(" · ");
    }
    case "verdict":
      return `judge: ${fact.kind} ${fact.confidence} (${fact.agreed}/${fact.calls})`;
    case "time":
      return `time: ${fact.column} (${timeReasons(fact)})`;
    default:
      return describeFact(fact);
  }
}

/** The newest live verdict fact among a subject's facts, or null. */
export function latestVerdict(facts) {
  let found = null;
  for (const record of facts) {
    if (!record.contradicted && record.fact.fact === "verdict" && (found === null || record.id > found.id)) {
      found = record;
    }
  }
  return found;
}

/** The code_use facts of a subject, by code base and then file, each with its lines and uses. */
export function codeUses(facts) {
  const bases = new Map();
  for (const record of facts) {
    const fact = record.fact;
    if (record.contradicted || fact.fact !== "code_use") {
      continue;
    }
    const base = bases.get(fact.code) ?? new Map();
    bases.set(fact.code, base);
    const uses = base.get(fact.path) ?? [];
    base.set(fact.path, uses);
    uses.push({ line: fact.line ?? null, use: fact.use });
  }
  return [...bases].map(([code, paths]) => ({ code, files: [...paths].map(([path, uses]) => ({ path, uses })) }));
}

/** What a table pattern gives a table, as its detail says it, or null. */
export function describeCoverage(covered) {
  if (covered === null || covered === undefined) {
    return null;
  }
  const what = covered.disposition === "exclude" ? "Excluded" : "Copied without rows (structure_only)";
  return `${what} by the table pattern ${covered.glob}`;
}

/** A fact in a phrase a person reads, such as "judge read it as free text, 0.62". */
export function plainFact(fact) {
  switch (fact.fact) {
    case "verdict":
      return `judge read it as ${fact.kind === "none" ? "nothing personal" : fact.kind.replaceAll("_", " ")}, ${fact.confidence}`;
    case "shape":
      return `profile: ${fact.sampled} sampled, ${fact.nulls} null`;
    default:
      return `${fact.fact}: ${describeFact(fact)}`;
  }
}

/**
 * What the page knows about a subject's events, facts and decisions, by
 * number, from GET /subjects/{key}, so it can say what a number refers to.
 */
export function contextOf(detail) {
  return {
    events: new Map((detail?.events ?? []).map((event) => [event.seq, event])),
    facts: new Map((detail?.facts ?? []).map((fact) => [fact.id, fact])),
    decisions: new Map((detail?.decisions ?? []).map((decision) => [decision.id, decision])),
  };
}

function choiceOf(id, context) {
  const decision = context?.decisions.get(id);
  return decision ? describeChoice(decision.choice) : "a decision";
}

/**
 * An event in plain words, such as "ana accepted fake: email": who did what,
 * never the event's number, which `title` keeps for anyone tracing it.
 */
export function describeEvent(event, context = null) {
  const who = shortActor(event.actor);
  const phrase = {
    "fact.observed": () => (event.fact ? `${who} recorded "${plainFact(event.fact)}"` : `${who} recorded a fact`),
    "fact.contradicted": () => `${who} marked an older fact as no longer holding`,
    "fact.remapped": () => `${who} moved a fact to this name`,
    "subject.renamed": () => `${who} renamed it from ${event.old}`,
    "decision.proposed": () => (event.batch ? `${who} chose ${describeChoice(event.choice)}${inBatch(event)}` : `${who} proposed ${describeChoice(event.choice)}`),
    "decision.supported": () => `${who} supported ${choiceOf(event.decision, context)}`,
    "decision.amended": () => `${who} amended a proposal to ${describeChoice(event.choice)}`,
    "decision.accepted": () => `${who} accepted ${choiceOf(event.decision, context)}${inBatch(event)}`,
    "decision.rejected": () => `${who} rejected ${choiceOf(event.decision, context)}`,
    "decision.superseded": () => `${who} removed ${choiceOf(event.decision, context)}`,
    "decision.flagged_stale": () => `${who} marked ${choiceOf(event.decision, context)} stale`,
    "decision.confirmed": () => `${who} confirmed ${choiceOf(event.decision, context)}${inBatch(event)}`,
    "decision.unconfirmed": () => `${who} took back confirming ${choiceOf(event.decision, context)}`,
    "decision.reopened": () => `${who} reopened ${choiceOf(event.decision, context)}`,
    "question.asked": () => `${who} asked: ${event.question}`,
    "question.answered": () => `${who} answered: ${event.answer}`,
    "question.withdrawn": () => `${who} withdrew a question`,
    "code.added": () => `${who} added the code base`,
    "code.updated": () => `${who} read the code base again`,
    "code.removed": () => `${who} removed the code base`,
    "inquiry.asked": () => `${who} asked the session to look into it`,
    "inquiry.ended": () => `the inquiry ${event.outcome ?? "ended"}`,
  }[event.type];
  return { text: phrase ? phrase() : `${who}: ${event.type.replace(".", " ")}`, title: `event ${event.seq}` };
}

/**
 * One piece of evidence in plain words: the fact or event it points to, as
 * far as the page knows it, a place in code, or a scan finding's count. The
 * number stays in `title`, for anyone tracing it.
 */
export function describeEvidence(item, context = null) {
  if (item.event !== undefined) {
    return describeSeq(item.event, context);
  }
  if (item.code !== undefined) {
    return { text: `${item.code} ${item.path}${item.line ? `:${item.line}` : ""}`, title: "" };
  }
  if (item.hook !== undefined) {
    return { text: `the hook statement ${item.hook}`, title: "" };
  }
  return { text: `scan ${item.scan}${item.found === undefined ? "" : `, ${item.found} found`}`, title: "" };
}

/** What an event number refers to: a fact or an event of the subject, or something elsewhere. */
export function describeSeq(seq, context = null) {
  const fact = context?.facts.get(seq);
  if (fact) {
    return { text: plainFact(fact.fact), title: `fact ${seq}` };
  }
  const event = context?.events.get(seq);
  if (event) {
    return describeEvent(event, context);
  }
  return { text: "something recorded elsewhere in the survey", title: `event ${seq}` };
}

/**
 * What a person may do to a decision, if they decide at its subject. A
 * proposal can be accepted or rejected. An accepted decision that is stale,
 * or that only a session or an agent accepted, can be accepted again, which
 * reviews it. One adopted from a starting spec is confirmed instead.
 */
export function actionsFor(decision, decides) {
  if (!decides) {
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
 * What saving the rule a subject already has does, for a person who decides
 * there. If the proposal beside it gives the same rule in place of a hook
 * statement, saving accepts it, so the rule replaces the statement. If the
 * rule waits for review, saving reviews it, as "Looks right" does, and that
 * settles the proposals open beside it. If it is reviewed already, saving
 * rejects the open proposal, keeping the rule. Null when nothing waits, so
 * saving changes nothing.
 */
export function keeping(live, proposal) {
  if (proposal && citesHook(proposal) && sameChoice(proposal.choice, live.choice)) {
    return { decision: proposal, action: "accept" };
  }
  const [review] = actionsFor(live, true);
  if (review !== undefined) {
    return { decision: live, action: review };
  }
  return proposal ? { decision: proposal, action: "reject" } : null;
}

/**
 * How the Hooks tab shows a statement the session proposed as a rule: open
 * while the proposal waits on the column, replaced once the column's rule
 * cites it (writing the specs takes it out of its hook), and kept when the
 * hook still runs it as written.
 */
export function hookProposalState(state) {
  return (
    {
      open: { label: "✦ could be a rule", pill: "ai", title: "Accept the proposal on the column, or save the same rule there, and the rule replaces the statement" },
      replaced: { label: "✓ replaced by a rule", pill: "accepted", title: "Writing the specs takes the statement out of its hook" },
    }[state] ?? { label: "kept in the hook", pill: "", title: "The hook runs the statement as written" }
  );
}

/** Whether a decision cites a hook statement, which its rule replaces once accepted. */
export function citesHook(decision) {
  return (decision.evidence ?? []).some((item) => item.hook !== undefined);
}

/** A change in GET /changes, as the Changes drawer says it. */
export function describeChange(change) {
  const subject = change.subject;
  // A code base's change has no choice: it names the code base at the revision it added or removed.
  const code = {
    add_code: { text: `Added code base ${subject}`, note: "undo takes it out again, with its uses" },
    remove_code: { text: `Removed code base ${subject}`, note: "undo puts it back at that revision, with its uses" },
  }[change.kind];
  if (code !== undefined) {
    return code;
  }
  if (change.kind === "batch") {
    return describeBatchChange(change);
  }
  const what = describeChoice(change.choice);
  const verbs = {
    change: change.before === "unresolved" ? `Set ${subject} to` : `Changed ${subject} to`,
    accept: `Accepted on ${subject}:`,
    reject: `Rejected on ${subject}:`,
    supersede: `Removed from ${subject}:`,
    confirm: `Confirmed on ${subject}:`,
  };
  const was = change.replaced === null ? null : `was ${describeChoice(change.replaced.choice)}`;
  const after = {
    reject: "undo puts it back as proposed",
    confirm: change.before === "unreviewed" ? "undo makes it unreviewed again" : "undo makes it read as from spec again",
  }[change.kind];
  return { text: `${verbs[change.kind] ?? `${change.kind} on ${subject}:`} ${what}`, note: [was, after].filter(Boolean).join(" · ") };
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
      // A table pattern's or a policy's decision reaches every table it matches.
      if (event.subject.startsWith("pattern/") || event.subject.startsWith("policy/")) {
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

// Handling a column: the methods, their fields, and the choice they make

/** The handling methods, as the detail's grid offers them. */
export const METHODS = [
  { method: "keep_real", label: "Keep real", blurb: "copy as is" },
  { method: "fake", label: "Fake", blurb: "generated values" },
  { method: "hash", label: "Hash", blurb: "stable, irreversible" },
  { method: "scrub", label: "Scrub", blurb: "replace found PII" },
  { method: "null", label: "Null", blurb: "empty it" },
  { method: "fixed", label: "Fixed", blurb: "one value for every row" },
  { method: "format_preserving", label: "Format-preserving", blurb: "same shape" },
  { method: "expression", label: "Expression", blurb: "SQL, optional where" },
  { method: "false_alarm", label: "False alarm", blurb: "detector was wrong" },
  { method: "public_data", label: "Public data", blurb: "real, public, kept; reason required" },
];

/** The kinds of fake value, as the spec's `faker` names them. */
export const FAKERS = [
  "first_name",
  "last_name",
  "name",
  "email",
  "user_name",
  "phone_number",
  "street_address",
  "city",
  "postcode",
  "company",
  "ipv4",
  "url",
  "text",
  "date_of_birth",
  "national_id",
  "iban",
  "credit_card",
];

/** What `scrub` can find in text. */
export const SCRUB_KINDS = ["email", "phone_number", "credit_card", "national_id", "person", "address"];

/** The locale packs a fake can come from; none means the spec's first. */
export const LOCALES = ["", "us", "gb"];

/** The methods whose choice carries a rule, so a trial can run it on the sample. */
export const RULED = new Set(["fake", "hash", "scrub", "null", "fixed", "format_preserving", "expression"]);

/** The form's fields for a handling choice, or a blank form for `method`; a null `method` picks none. */
export function formFromChoice(choice, method = "keep_real") {
  const form = {
    method: choice?.method ?? method,
    faker: "name",
    locale: "",
    unique: false,
    length: 16,
    scrub: ["email", "phone_number"],
    luhn: false,
    fixedType: "text",
    fixed: "",
    expression: "",
    where: "",
  };
  const rule = choice?.rule ?? null;
  if (rule !== null) {
    if (typeof rule.faker === "string") {
      form.faker = rule.faker;
      form.locale = rule.locale ?? "";
      form.unique = Boolean(rule.unique);
    } else if (rule.hash !== undefined) {
      form.length = rule.hash.length ?? 16;
    } else if (Array.isArray(rule.scrub)) {
      form.scrub = [...rule.scrub];
    } else if (rule.format_preserving !== undefined) {
      form.luhn = Boolean(rule.format_preserving.luhn);
    } else if (Object.hasOwn(rule, "fixed")) {
      const value = rule.fixed;
      form.fixedType = value === null ? "null" : typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" : "text";
      form.fixed = value === null ? "" : String(value);
    } else if (typeof rule.expression === "string") {
      form.expression = rule.expression;
      form.where = choice.where ?? rule.where ?? "";
    }
  }
  return form;
}

/** The rule a form's method and fields make, or `{error}` saying what is missing. */
export function ruleFromForm(form) {
  switch (form.method) {
    case "fake": {
      const rule = { faker: form.faker };
      if (form.locale) {
        rule.locale = form.locale;
      }
      if (form.unique) {
        rule.unique = true;
      }
      return { rule };
    }
    case "hash": {
      const length = Number(form.length);
      if (!Number.isInteger(length) || length < 8 || length > 64) {
        return { error: "A hash's length is a whole number from 8 to 64." };
      }
      return { rule: { hash: length === 16 ? {} : { length } } };
    }
    case "scrub":
      return form.scrub.length === 0 ? { error: "Choose at least one kind of data to scrub." } : { rule: { scrub: [...form.scrub] } };
    case "null":
      return { rule: { null: {} } };
    case "format_preserving":
      return { rule: { format_preserving: form.luhn ? { luhn: true } : {} } };
    case "fixed":
      return fixedRule(form);
    case "expression":
      return form.expression.trim() === "" ? { error: "Write the expression, in the engine's own SQL." } : { rule: { expression: form.expression.trim() } };
    default:
      return { rule: null };
  }
}

function fixedRule(form) {
  switch (form.fixedType) {
    case "null":
      return { rule: { fixed: null } };
    case "boolean":
      return { rule: { fixed: form.fixed === "true" } };
    case "number": {
      const value = Number(form.fixed);
      if (form.fixed.trim() === "" || !Number.isFinite(value)) {
        return { error: "A fixed number must be a number." };
      }
      return { rule: { fixed: value } };
    }
    default:
      return { rule: { fixed: form.fixed } };
  }
}

/** The handling choice a form makes, or `{error}`. */
export function choiceFromForm(form) {
  if (form.method === null) {
    return { error: "Pick a handling first." };
  }
  const made = ruleFromForm(form);
  if (made.error !== undefined) {
    return made;
  }
  const choice = { channel: "handling", method: form.method };
  if (made.rule !== null) {
    choice.rule = made.rule;
  }
  if (form.method === "expression" && form.where.trim() !== "") {
    choice.where = form.where.trim();
  }
  return { choice };
}

/** Whether two choices say the same thing, whatever order their fields came in. */
export function sameChoice(a, b) {
  return canonical(a) === canonical(b);
}

function canonical(value) {
  if (Array.isArray(value)) {
    return `[${value.map(canonical).join(",")}]`;
  }
  if (value !== null && typeof value === "object") {
    return `{${Object.keys(value)
      // A setting left at its default reads the same as one left out; a fixed value never does.
      .filter((key) => value[key] !== undefined && (key === "fixed" || (value[key] !== null && value[key] !== false && !(key === "length" && value[key] === 16))))
      .sort((a, b) => a.localeCompare(b))
      .map((key) => `${key}:${canonical(value[key])}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

const NAME_HINTS = [
  [/first/i, "first_name"],
  [/last|sur/i, "last_name"],
  [/user/i, "user_name"],
  [/company|firm|employer/i, "company"],
];

const ADDRESS_HINTS = [
  [/city|town/i, "city"],
  [/zip|post/i, "postcode"],
];

/**
 * The handling the judge's verdict suggests for a column, as a survey would
 * choose it, or null when the kind needs nothing (`none`, `location`). The
 * column's name narrows a fake where it says more, such as `first_name`.
 */
export function suggestHandling(kind, name = "") {
  const fake = (faker) => ({ channel: "handling", method: "fake", rule: { faker } });
  const hinted = (hints, fallback) => fake(hints.find(([pattern]) => pattern.test(name))?.[1] ?? fallback);
  switch (kind) {
    case "person":
      return hinted(NAME_HINTS, "name");
    case "email":
      return fake("email");
    case "phone_number":
      return fake("phone_number");
    case "address":
      return hinted(ADDRESS_HINTS, "street_address");
    case "national_id":
      return fake("national_id");
    case "payment_card":
      return fake("credit_card");
    case "date_of_birth":
      return fake("date_of_birth");
    case "ip_address":
      return fake("ipv4");
    case "credential":
      return { channel: "handling", method: "hash", rule: { hash: {} } };
    case "free_text":
      return { channel: "handling", method: "scrub", rule: { scrub: ["email", "phone_number", "person", "address"] } };
    default:
      return null;
  }
}

const WHY = {
  person: "A person's name identifies them, so a made-up name takes its place.",
  email: "An email address reaches a person, so a made-up address takes its place.",
  phone_number: "A phone number reaches a person, so a made-up number takes its place.",
  address: "An address locates a person, so a made-up address takes its place.",
  national_id: "A national ID identifies a person, so a made-up ID in the same shape takes its place.",
  payment_card: "A card number is a payment secret, so a made-up card number takes its place.",
  date_of_birth: "A birth date helps identify a person, so a made-up date takes its place.",
  ip_address: "An IP address can locate a person, so a made-up address takes its place.",
  credential: "A credential must never be copied, so a hash replaces it: it keeps values distinct but can't be reversed.",
  free_text: "Free text can mention anyone, so a scrub replaces the emails, phone numbers, names and addresses it finds and keeps the rest.",
};

/**
 * Why the assistant proposes a handling, in words: the judge's verdict, in
 * its own one-sentence reason or else as how sure it was, and why that kind
 * gets that handling. It names no fact number and doesn't repeat the choice,
 * which the proposal's own line already shows.
 */
export function whySuggested(verdict) {
  const fact = verdict.fact;
  const kind = fact.kind.replaceAll("_", " ");
  // The judge's own sentence when it gave one, else how sure it was and how many calls agreed.
  // No fact or event numbers: the proposal rests on the verdict, which is where they belong.
  const read = fact.reason
    ? `The judge model ${fact.model} reads the column as ${kind}: ${fact.reason.replace(/[.!?]?$/, ".")}`
    : `The judge model ${fact.model} reads the column as ${kind}, ${Math.round(fact.confidence * 100)}% sure; ${fact.agreed} of ${fact.calls} calls agreed.`;
  const because = WHY[fact.kind] ?? "That kind holds nothing personal, so its real values can be kept.";
  return `${read} ${because}`;
}

/** The dispositions a table can take, as the detail offers them. */
export const DISPOSITIONS = [
  { disposition: "keep", label: "Keep", blurb: "copy its rows" },
  { disposition: "structure_only", label: "Structure only", blurb: "the table, no rows" },
  { disposition: "exclude", label: "Exclude", blurb: "leave it out" },
];

// Sizes and table patterns

/** The sizes, each with its current choice, the sizes that extend it, and its status. */
export function sizesOf(summaries) {
  const sizes = summaries.map((summary) => {
    const live = currentLive(summary, "sizes");
    return {
      key: summary.key,
      name: nameOf(summary.key),
      summary,
      decision: live,
      choice: live?.choice ?? null,
      proposal: newestProposal(summary),
      extendedBy: [],
    };
  });
  for (const size of sizes) {
    const extended = sizes.find((other) => other.name === size.choice?.extends);
    if (extended !== undefined) {
      extended.extendedBy.push(size.name);
    }
  }
  return sizes.filter((size) => size.choice !== null || size.proposal !== null).sort((a, b) => (a.name < b.name ? -1 : 1));
}

const WINDOWS = [
  /(INTERVAL\s+'?)(\d+)('?\s+DAYS?)/gi,
  /(DATEADD\(\s*day\s*,\s*-)(\d+)(\s*,)/gi,
];

/**
 * The seeds a size copies: its own, merged key by key over those of the size
 * it extends, and so on up the chain, as the rendered spec files merge them.
 * `seeds` and `extendsName` are the size's own; `sizes` are the survey's, as
 * sizesOf gives them. A chain that comes back on itself stops there.
 */
export function seedsWithBase(seeds, extendsName, sizes) {
  const chain = [];
  const seen = new Set();
  let name = extendsName;
  while (name && !seen.has(name)) {
    seen.add(name);
    const base = sizes.find((size) => size.name === name);
    if (base === undefined || base.choice === null) {
      break;
    }
    chain.push(base.choice.seeds ?? {});
    name = base.choice.extends;
  }
  return Object.assign({}, ...chain.reverse(), seeds);
}

/** The number of days each seed's condition looks back, when they all agree, or null. */
export function windowOf(seeds) {
  const found = new Set();
  for (const condition of Object.values(seeds ?? {})) {
    for (const pattern of WINDOWS) {
      for (const match of condition.matchAll(pattern)) {
        found.add(Number(match[2]));
      }
    }
  }
  return found.size === 1 ? [...found][0] : null;
}

/** The seeds with every interval in days rewritten to `days`, as the window setting does. */
export function withWindow(seeds, days) {
  return Object.fromEntries(
    Object.entries(seeds).map(([table, condition]) => [table, WINDOWS.reduce((text, pattern) => text.replace(pattern, (_, before, _n, after) => `${before}${days}${after}`), condition)]),
  );
}

/** The table patterns, each with its glob, its current disposition, a proposal and its status. */
export function patternsOf(summaries) {
  return summaries
    .map((summary) => ({
      key: summary.key,
      glob: nameOf(summary.key),
      summary,
      decision: currentLive(summary, "disposition"),
      proposal: newestProposal(summary),
    }))
    .filter((pattern) => pattern.decision !== null || pattern.proposal !== null)
    .sort((a, b) => (a.glob < b.glob ? -1 : 1));
}

function lastPart(table) {
  return splitParts(table).at(-1);
}

/**
 * Patterns that would exclude the tables nobody writes to any more: tables
 * with no write since `cutoff` and no use in code (`used` holds the tables
 * some code base uses), grouped by a common prefix or suffix of their names,
 * such as `audit_*` or `*_bak`. A group is offered only when every table
 * its glob matches is one of them, and only for two tables or more.
 */
export function deadPatterns(tables, used, cutoff) {
  const dead = tables.filter((table) => table.written !== null && new Date(table.written) < cutoff && !used.has(table.table) && table.disposition !== "exclude" && table.covered === null);
  const deadNames = new Set(dead.map((table) => table.table));
  const groups = new Map();
  for (const table of dead) {
    const name = lastPart(table.table);
    const pieces = name.split("_");
    if (pieces.length < 2) {
      continue;
    }
    for (const glob of [`${pieces[0]}_*`, `*_${pieces.at(-1)}`]) {
      const members = groups.get(glob) ?? [];
      members.push(table);
      groups.set(glob, members);
    }
  }
  const offered = [];
  for (const [glob, members] of groups) {
    if (members.length < 2) {
      continue;
    }
    const regex = globRegex(glob);
    const all = tables.filter((table) => regex.test(lastPart(table.table)));
    if (all.every((table) => deadNames.has(table.table))) {
      const newest = members.map((table) => table.written).sort().at(-1);
      offered.push({ glob, tables: members.map((table) => table.table).sort((a, b) => a.localeCompare(b)), newest });
    }
  }
  offered.sort((a, b) => b.tables.length - a.tables.length || (a.glob < b.glob ? -1 : 1));
  // A table goes in one pattern only: the largest group that holds it.
  const taken = new Set();
  return offered.filter((group) => {
    if (group.tables.some((table) => taken.has(table))) {
      return false;
    }
    for (const table of group.tables) {
      taken.add(table);
    }
    return true;
  });
}

/** Kept tables with a volume fact and no seed in `seeds`, largest first. */
export function unseeded(tables, seeds) {
  const seeded = Object.keys(seeds ?? {}).map(globRegex);
  return tables
    .filter((table) => !seeded.some((regex) => regex.test(table.key) || regex.test(lastPart(table.key))))
    .filter((table) => table.rows !== null)
    .sort((a, b) => b.rows - a.rows || (a.key < b.key ? -1 : 1));
}

// Sources and restart help

/** Each source, with the names of its connection variables that aren't set on the server. */
export function sourcesOf(survey) {
  return (survey?.sources ?? []).map((source) => ({
    name: source.name,
    variables: source.variables,
    unset: source.variables.filter((variable) => !variable.set).map((variable) => variable.name),
  }));
}

/**
 * Markdown, such as `--restart-help`'s file, as blocks the page builds into
 * elements itself: headings, paragraphs, lists and code blocks. Inline code
 * in backticks is kept apart, and nothing is ever read as HTML.
 */
export function markdownBlocks(text) {
  const blocks = [];
  let paragraph = [];
  let list = null;
  let code = null;
  const flush = () => {
    if (paragraph.length > 0) {
      blocks.push({ type: "p", text: paragraph.join(" ") });
      paragraph = [];
    }
    if (list !== null) {
      blocks.push(list);
      list = null;
    }
  };
  for (const line of text.split(/\r?\n/)) {
    if (code !== null) {
      if (/^```/.test(line)) {
        blocks.push(code);
        code = null;
      } else {
        code.text += `${code.text === "" ? "" : "\n"}${line}`;
      }
      continue;
    }
    if (/^```/.test(line)) {
      flush();
      code = { type: "code", text: "" };
      continue;
    }
    // One whitespace character after the marker, and the rest trimmed, so no two parts of
    // a pattern can take the same spaces: each line is read in linear time.
    const heading = /^(#{1,6})\s([\s\S]*)$/.exec(line);
    const item = /^\s*([-*]|\d+[.)])\s([\s\S]*)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ type: "h", level: heading[1].length, text: heading[2].trimStart() });
    } else if (item) {
      const type = /\d/.test(item[1]) ? "ol" : "ul";
      if (paragraph.length > 0 || (list !== null && list.type !== type)) {
        flush();
      }
      list ??= { type, items: [] };
      list.items.push(item[2].trimStart());
    } else if (line.trim() === "") {
      flush();
    } else if (list !== null && /^\s+/.test(line)) {
      list.items[list.items.length - 1] += ` ${line.trim()}`;
    } else {
      if (list !== null) {
        flush();
      }
      paragraph.push(line.trim());
    }
  }
  if (code !== null) {
    blocks.push(code);
  }
  flush();
  return blocks;
}

/** A line of Markdown as pieces of plain text and inline code. */
export function inlines(text) {
  return text.split(/(`[^`]*`)/).filter((piece) => piece !== "").map((piece) => (piece.startsWith("`") && piece.endsWith("`") && piece.length > 1 ? { code: true, text: piece.slice(1, -1) } : { code: false, text: piece }));
}

// The row preview

/** The size of a text as a short label, such as `1.2k chars`. */
export function sizeLabel(length) {
  if (length < 1000) {
    return `${length} chars`;
  }
  if (length < 1000000) {
    return `${(length / 1000).toFixed(1)}k chars`;
  }
  return `${(length / 1000000).toFixed(1)}M chars`;
}

/** A value read as JSON when it is a JSON object or array, else undefined. */
export function parseJson(value) {
  if (typeof value !== "string" || !/^\s*[[{]/.test(value)) {
    return undefined;
  }
  try {
    const parsed = JSON.parse(value);
    return parsed !== null && typeof parsed === "object" ? parsed : undefined;
  } catch {
    return undefined;
  }
}

const LONG = 80;

/**
 * How a grid cell shows its value, on one line: `∅ null` for a null, `{ n
 * keys }` and the first keys for a JSON document, and for long text its
 * start with its size beside it. A stand-in is marked so the page sets it in
 * italic. A cell the preview couldn't make says why.
 */
export function cellView(cell) {
  if (cell === undefined || cell === null) {
    return { kind: "omitted", text: "too large to send" };
  }
  if (cell.withheld !== undefined) {
    return { kind: "withheld", text: "expression: runs in the source", standIn: false };
  }
  if (cell.error !== undefined) {
    return { kind: "error", text: `rule failed: ${cell.error}`, standIn: false };
  }
  if (cell.value === null) {
    return { kind: "null", text: "∅ null", standIn: false };
  }
  const standIn = Boolean(cell.stand_in);
  const json = parseJson(cell.value);
  if (json !== undefined) {
    const keys = Array.isArray(json) ? null : Object.keys(json);
    const badge = Array.isArray(json) ? `[ ${json.length} items ]` : `{ ${keys.length} keys }`;
    return { kind: "json", badge, text: keys === null ? "" : keys.slice(0, 3).join(", "), standIn, json };
  }
  const line = cell.value.replace(/\s+/g, " ");
  if (cell.value.length > LONG) {
    return { kind: "text", text: line.slice(0, LONG), size: sizeLabel(cell.value.length), standIn };
  }
  return { kind: "text", text: line, standIn };
}

/** The columns the grid shows: all, or under a rule mode with "only columns that change", those a rule or a proposal changes. */
export function previewColumns(columns, onlyChanging, rules) {
  if (!onlyChanging || rules === "none") {
    return columns.map((column, index) => ({ column, index }));
  }
  return columns
    .map((column, index) => ({ column, index }))
    .filter(({ column }) => (rules === "proposals" && column.proposed) || !["keep_real", "public_data", "false_alarm", null, undefined].includes(column.method));
}

/** The grid cell an arrow key moves to from `at`, staying inside `rows` × `columns`. */
export function moveCell(at, key, rows, columns) {
  const steps = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1], Home: [0, -columns], End: [0, columns] };
  const step = steps[key];
  if (step === undefined || rows === 0 || columns === 0) {
    return at;
  }
  return {
    row: Math.max(0, Math.min(rows - 1, at.row + step[0])),
    column: Math.max(0, Math.min(columns - 1, at.column + step[1])),
  };
}

/** What the preview's note says about the switches as they stand. */
export function previewNote(values, rules) {
  if (rules === "none") {
    return values === "real"
      ? "Real, no masking: the source's rows exactly as they are, before any rule."
      : "Synthetic, no masking: every value is a made-up stand-in in the real value's shape, before any rule.";
  }
  const which = rules === "spec" ? "the rules as the spec stands" : "the rules with every open proposal accepted";
  return values === "real"
    ? `Real: sampled rows with ${which}. Columns that keep real values, and public data, show the real value.`
    : `Synthetic: sampled rows with ${which}, on the session's server. Values that would be real show made-up stand-ins in italic, in the same shape.`;
}

// The assistant's plans

/**
 * A plan step's request as the page sends it: its path and body, with
 * `if_version` the version of the subject the step names (`versions` maps a
 * key to its version), or the survey's for a step about the survey as a whole.
 */
export function stepRequest(step, versions, surveyVersion) {
  const key = step.version_of ?? null;
  const version = key === null ? surveyVersion : versions.get(key) ?? 0;
  return { path: step.path, body: { ...step.body, if_version: version } };
}

/** A budget's limits in words, such as `60 inquiries, 500 judge calls an hour`. */
export function describeBudget(budget) {
  if (budget === null || budget === undefined) {
    return "no limit";
  }
  const parts = [
    budget.inquiries === null || budget.inquiries === undefined ? null : `${budget.inquiries} inquiries`,
    budget.rows === null || budget.rows === undefined ? null : `${budget.rows} rows`,
    budget.judge_calls === null || budget.judge_calls === undefined ? null : `${budget.judge_calls} judge calls`,
  ].filter(Boolean);
  return parts.length === 0 ? "no limit" : `${parts.join(", ")} an hour`;
}

/** How long until a claim expires, in whole minutes from `now`. */
export function minutesLeft(expires, now) {
  return Math.max(0, Math.round((new Date(expires).getTime() - now.getTime()) / 60000));
}

/** The live claim that holds a key, on the key itself, inside it or around it, or null. */
export function claimOn(claims, key) {
  const inside = (outer, inner) => inner === outer || inner.startsWith(`${outer}.`) || inner.startsWith(`${outer}:`);
  return (claims ?? []).find((claim) => inside(claim.subject, key) || inside(key, claim.subject)) ?? null;
}


/** Why the survey took a column as its table's time column, in words. */
export function timeReasons(fact) {
  const reasons = [];
  if (fact.indexed) {
    reasons.push("indexed");
  }
  if (fact.named) {
    reasons.push("named like a time");
  }
  if (fact.newest) {
    reasons.push(`newest ${fact.newest.slice(0, 10)}`);
  }
  return reasons.length === 0 ? "the only time column read" : reasons.join(", ");
}

/** A table's place in the core-table ranking, in words. */
export function describeCore(fact) {
  const share = `${Math.round((fact.share ?? 0) * 100)}%`;
  const below = `${fact.tables} table${fact.tables === 1 ? "" : "s"} and ${share} of rows descend from it`;
  switch (fact.role) {
    case "root":
      return `core table, rank ${fact.rank}: ${below}`;
    case "candidate":
      return `core table candidate, rank ${fact.rank}: ${below}`;
    case "lookup":
      return `lookup that ${fact.referenced_by} tables refer to: copied whole, not a core table`;
    default:
      return "not a core table";
  }
}

/** How a way to seed from a core table works, in a heading. */
export function describeWay(way) {
  return way.seeding === "own"
    ? `Seed ${way.root} on its own time column, ${way.column}`
    : `Seed ${way.table}, its busiest child, on ${way.column}, and follow ${way.root}'s edges down`;
}

/** The core-table answer grouped for the Sizes tab: each ranked table, with its ways to seed. */
export function coreTables(core) {
  const ways = core?.ways ?? [];
  return (core?.ranking ?? []).map((entry) => ({ ...entry, ways: ways.filter((way) => way.root === entry.table) }));
}

/**
 * A proposed seeded size moved to another window: the seeds' intervals and
 * the name's day count both change, and the old estimate no longer holds.
 */
export function rewindow(window, days) {
  const name = window.name.replace(/-\d+d$/, `-${days}d`);
  const choice = { ...window.choice, seeds: withWindow(window.choice.seeds ?? {}, days) };
  return { name, choice };
}

/** A table's newest live time fact, or null. */
export function timeFact(facts) {
  let found = null;
  for (const record of facts) {
    if (!record.contradicted && record.fact.fact === "time" && (found === null || record.id > found.id)) {
      found = record;
    }
  }
  return found?.fact ?? null;
}

/** A table's time column and why it is the one, in words: a person's decision first, else the survey's pick. */
export function describeTime(fact, decision) {
  if (decision) {
    const column = decision.choice.column;
    return column ? `${column}, as ${decision.by?.id ?? "a person"} decided.` : `None: ${decision.by?.id ?? "a person"} decided no column says when a row was made.`;
  }
  return `${fact.column}, which the survey picked: ${timeReasons(fact)}.`;
}

// Accepting what waits inside a table, schema or database at once: a batch

/**
 * The scope a row's Accept… covers: a database's or schema's name, or a
 * table's key. Columns and JSON paths have none; their table's covers them.
 */
export function batchScope(node) {
  if (node.level === "database" || node.level === "schema") {
    return node.fullName;
  }
  return node.level === "table" ? node.key : null;
}

/**
 * Whether a row offers Accept…: a database, schema or table with something
 * at or below it that waits as a proposal or an unreviewed decision. The
 * preview says what the person may accept of it.
 */
export function offersBatch(node, role) {
  if (batchScope(node) === null || role === null || role === undefined) {
    return false;
  }
  const own = node.status === "proposed" || node.status === "unreviewed" ? 1 : 0;
  return own + (node.tally.proposed ?? 0) + (node.tally.unreviewed ?? 0) > 0;
}

/** A decision kind in words, as the preview counts them: `handling/keep_real` is "keep real". */
export function describeKind(kind) {
  const [channel, variant] = kind.split("/");
  if (variant === undefined) {
    return channel.replaceAll("_", " ");
  }
  return channel === "disposition" ? dispositionDone(variant) : variant.replaceAll("_", " ");
}

/** A side of a batch's preview, counted by kind: "2 kept, 1 null". */
export function describeKinds(kinds) {
  return Object.entries(kinds)
    .map(([kind, count]) => `${count} ${describeKind(kind)}`)
    .join(", ");
}

const SKIPPED = {
  question: "with an open question",
  stale: "stale",
  no_grant: "where you don't decide",
  locked: "that a lock holds",
  decided: "where a proposal would replace a decision",
  competing: "with competing proposals",
  needs_reason: "that need a reason to accept",
  refused: "that the session would refuse",
  needs_handling: "that need a handling chosen",
};

/** What a batch skips, counted by why: "2 with an open question, 1 stale". */
export function describeSkipped(skipped) {
  const counts = new Map();
  for (const skip of skipped) {
    counts.set(skip.why, (counts.get(skip.why) ?? 0) + 1);
  }
  return [...counts].map(([why, count]) => `${count} ${SKIPPED[why] ?? why.replaceAll("_", " ")}`).join(", ");
}

/**
 * What part of a scope a batch takes, as the view narrows the Schema tree:
 * the statuses shown, what changed since, and the name filter.
 */
export function describeBatchView(view, filter = null) {
  const shown = ORDER.filter((id) => view.show.includes(id)).map((id) => statusInfo(id).label);
  const parts = [shown.length > 0 ? shown.join(", ") : "no status"];
  if (view.changed !== "all") {
    parts.push(CHANGED[view.changed].toLowerCase());
  }
  if (filter) {
    parts.push(`matching ${filter}`);
  }
  return `Only what the tree shows: ${parts.join("; ")}.`;
}

/**
 * What a batch would write with the boxes ticked: how many decisions, how
 * many of them keep real values, and whether the Accept button works. A
 * database scope works only once the person typed its name.
 */
export function batchChoice(plan, ticks, typed = "") {
  const sides = [ticks.proposals ? plan.proposals : null, ticks.unreviewed ? plan.unreviewed : null].filter(Boolean);
  const count = sides.reduce((total, side) => total + side.count, 0);
  const keepsReal = sides.reduce((total, side) => total + side.keeps_real, 0);
  const named = plan.confirm === null || typed.trim() === plan.confirm;
  return { count, keepsReal, ready: count > 0 && named };
}

/** A batch's change in the Changes drawer: one entry, which undo takes back whole. */
function describeBatchChange(change) {
  const batch = change.batch;
  const parts = [
    batch.accepted ? `accepted ${batch.accepted} ${batch.accepted === 1 ? "proposal" : "proposals"}` : null,
    batch.confirmed ? `confirmed ${batch.confirmed}` : null,
    batch.kept ? `kept ${batch.kept} as a build does` : null,
  ].filter(Boolean);
  const done = parts.join(", ");
  const where = batch.filter ? `${change.subject} (filter ${batch.filter})` : change.subject;
  return { text: `${done.charAt(0).toUpperCase()}${done.slice(1)} in ${where}`, note: "undo takes back all of it" };
}

/** The words a subject's history adds to an event a batch wrote. */
function inBatch(event) {
  return event.batch ? ` in a batch over ${event.batch.scope}${event.batch.filter ? ` (filter ${event.batch.filter})` : ""}` : "";
}

/**
 * A refusal the session sent, put plainly for the notice: the subject the
 * person has open called "this column" (or path, or table) rather than
 * spelled out each time, a lead that says what went wrong, and the rest,
 * if any, to show on request.
 */
export function plainError(what, message, key = null, noun = "subject") {
  // Only the key itself: not a longer key it starts, such as a column of the open table.
  const escaped = key ? key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") : "";
  const exact = key ? new RegExp(escaped + String.raw`(?![\w:$\[\]]|\.[\w$*\[])`, "g") : null;
  const here = (text) => (exact ? text.replace(exact, `this ${noun}`) : text);
  const said = here(message).trim();
  const cut = said.search(/[.;] /);
  const lead = cut < 0 ? said : said.slice(0, cut);
  const more = cut < 0 ? "" : said.slice(cut + 2).trim();
  const sentence = (text) => {
    const upper = text.charAt(0).toUpperCase() + text.slice(1);
    return /[.!?]$/.test(upper) ? upper : `${upper}.`;
  };
  return { lead: `${here(what)}. ${sentence(lead)}`, more: more ? sentence(more) : "" };
}
