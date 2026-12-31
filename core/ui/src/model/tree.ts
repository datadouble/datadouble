/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Brief, Coverage, Disposition, Summary } from "../api/types.ts";
import { nameMatches, OTHER_KINDS, quotePart, splitParts } from "./keys.ts";
import { cleared } from "./words.ts";

// The schema tree: its nodes, each node's one status, and the counts.

export type Level = "root" | "database" | "schema" | "table" | "column" | "path";
export type StatusId = "question" | "stale" | "proposed" | "unresolved" | "unreviewed" | "accepted" | "adopted" | "excluded";

export interface TreeNode {
  id: string;
  level: Level;
  name: string;
  fullName: string;
  key: string | null;
  summary: Summary | null;
  parent: TreeNode | null;
  children: TreeNode[];
  covered: Coverage | null;
  unresolved: boolean;
  reasons: string[];
  kept: Kept | null;
  below: number;
  status: StatusId | null;
  worst: StatusId | null;
  tally: Partial<Record<StatusId, number>>;
}

/** What a build does with a subject nobody decided: `judged` is what the judge read, or null before it has. */
export interface Kept {
  judged: string | null;
}

/** What a status is worked out from: a tree's node, or a size, pattern or policy on its own page. */
export type StatusSource = Pick<TreeNode, "summary" | "parent" | "covered" | "kept"> & { level: Level | "size" | "pattern" | "policy" };

export interface Tree {
  root: TreeNode;
  nodes: Map<string, TreeNode>;
  others: Record<string, Summary[]>;
}

export type Changed = "all" | "session" | "pull";

/** What narrows the tree: a name, the statuses to show, and since when it changed. */
export interface Filters {
  q: string;
  show: readonly StatusId[];
  changed: Changed;
}

/** The survey's `session` (the session.opened event) and `pulled` (the last pull's event, or 0 before any). */
export interface Marks {
  session: number;
  pulled: number;
}

const NO_MARKS: Marks = { session: 0, pulled: 0 };

/** The statuses in the page's words, most urgent first, except that a table left out is always `excluded`. */
export const STATUSES: readonly { id: StatusId; label: string; help: string }[] = [
  { id: "question", label: "Question", help: "Has an open question" },
  { id: "stale", label: "Outdated", help: "Rests on something that changed" },
  { id: "proposed", label: "Suggested", help: "Has a suggestion waiting for a person" },
  { id: "unresolved", label: "Unresolved", help: "The session counts it unresolved for a reason none of the other statuses names" },
  { id: "unreviewed", label: "Not reviewed", help: "Decided by the survey or an agent, or by nobody, and no person has looked" },
  { id: "accepted", label: "Reviewed", help: "A person decided or confirmed it" },
  { id: "adopted", label: "From the settings file", help: "Comes from the settings file the survey started from" },
  { id: "excluded", label: "Not copied", help: "The table is left out of the copy, with everything in it" },
];

export const ORDER: readonly StatusId[] = STATUSES.map((status) => status.id);

export function statusInfo(id: StatusId): { id: StatusId; label: string; help: string } {
  return STATUSES[ORDER.indexOf(id)]!;
}

/**
 * What a build does with a node nobody has decided, or null when a decision,
 * a table pattern or a hook covers it, or when a question asks which of the
 * spec's rules it should have: a build uses the spec as written until someone
 * picks. A build keeps a table with no disposition, and copies the real
 * values of a column or JSON path of a kept table with no handling. Such a
 * node waits for a person to look, but blocks nothing.
 */
export function keptOf(node: TreeNode): Kept | null {
  if ((node.summary?.choosing ?? 0) > 0) {
    return null;
  }
  if (node.level === "table") {
    return !hasCurrent(node.summary, "disposition") && node.covered === null ? { judged: null } : null;
  }
  if (!needsHandling(node) || hasCurrent(node.summary, "handling")) {
    return null;
  }
  return { judged: node.summary?.judged ?? null };
}

function makeNode(id: string, level: Level, name: string, fullName: string): TreeNode {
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

const STRENGTH: Disposition[] = ["exclude", "structure_only", "keep"];

/**
 * A table node's disposition as a build applies it: its own accepted decision,
 * or the table pattern that covers it, whichever copies less. A build excludes
 * a table that both an exclude pattern and its own keep name.
 */
export function dispositionOf(table: TreeNode): Disposition | undefined {
  const choice = currentLive(table.summary, "disposition")?.choice;
  const own = choice?.channel === "disposition" ? choice.disposition : undefined;
  const found = [own, table.covered?.disposition].filter((each) => each !== undefined);
  found.sort((a, b) => STRENGTH.indexOf(a) - STRENGTH.indexOf(b));
  return found[0];
}

function hasCurrent(summary: Summary | null | undefined, channel: string): boolean {
  return summary !== null && summary !== undefined && Object.hasOwn(summary.current, channel);
}

/** A summary's current decision on a channel, in brief, or null. */
export function currentLive(summary: Summary | null | undefined, channel: string): Brief | null {
  if (!summary || !hasCurrent(summary, channel)) {
    return null;
  }
  return summary.live.find((brief) => brief.id === summary.current[channel]) ?? null;
}

/** A summary's newest open proposal on a channel, or on any when `channel` is null. */
export function newestProposal(summary: Summary | null | undefined, channel: string | null): Brief | null {
  const proposals = (summary?.live ?? []).filter((brief) => brief.status === "proposed" && (channel === null || brief.choice.channel === channel));
  return proposals.reduce<Brief | null>((newest, brief) => (newest === null || brief.id > newest.id ? brief : newest), null);
}

export function tableOf(node: TreeNode): TreeNode | null {
  let found: TreeNode | null = node;
  while (found !== null && found.level !== "table") {
    found = found.parent;
  }
  return found;
}

function rewritten(node: TreeNode): boolean {
  return (node.summary?.rewritten_by ?? []).length > 0;
}

/** Whether a column or JSON path waits for a handling of its own. */
function needsHandling(node: TreeNode): boolean {
  if (node.level !== "column" && node.level !== "path") {
    return false;
  }
  const column = node.level === "path" ? node.parent : node;
  const table = tableOf(node);
  const disposition = table === null ? undefined : dispositionOf(table);
  if (disposition === "exclude" || disposition === "structure_only") {
    return false;
  }
  if (rewritten(node) || (node.level === "path" && column !== null && rewritten(column))) {
    return false;
  }
  if (node.level === "path") {
    // Shortening a column says nothing about the personal data at its paths.
    const whole = currentLive(column?.summary, "handling")?.choice;
    return !hasCurrent(column?.summary, "handling") || (whole?.channel === "handling" && whole.method === "shorten");
  }
  return !node.children.some((child) => child.level === "path");
}

/**
 * Why the session counts a node unresolved: a proposed decision, a stale one
 * or an open question about it. The session decides this (its summary's
 * `unresolved`); the page only names the reasons, and never counts anything
 * else as unresolved.
 */
export function reasonsOf(node: TreeNode): string[] {
  const summary = node.summary;
  const reasons: string[] = [];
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
 * Whether a person may confirm what a build does with an undecided node in
 * one step: keep a table, or keep the real values of a column the judge
 * found nothing personal in. A column the judge read as personal, or nobody
 * judged, needs a handling chosen.
 */
export function confirmable(node: TreeNode): boolean {
  return node.kept !== null && (node.level === "table" || cleared(node.summary?.judged ?? null));
}

/** The statuses that wait for a person. */
export const ATTENTION: readonly StatusId[] = ["question", "stale", "proposed", "unresolved", "unreviewed"];

function moreUrgent(a: StatusId | null, b: StatusId | null): StatusId | null {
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
export function statusOf(node: StatusSource): StatusId | null {
  const summary = node.summary;
  const table = "children" in node ? tableOf(node as TreeNode) : null;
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
  if (node.kept !== null) {
    return "unreviewed";
  }
  if (summary !== null && Object.keys(summary.current).length > 0) {
    return summary.adopted.length > 0 ? "adopted" : "accepted";
  }
  if (node.level === "table" && node.covered !== null) {
    return "accepted";
  }
  if ((summary?.rewritten_by ?? []).length > 0) {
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
export function buildTree(summaries: Summary[], tableParts: number, covered: Record<string, Coverage> = {}): Tree {
  const root = makeNode("root", "root", "", "");
  const nodes = new Map<string, TreeNode>();
  const others: Record<string, Summary[]> = Object.fromEntries(OTHER_KINDS.map((kind) => [kind, []]));

  function attach(parentNode: TreeNode, child: TreeNode): void {
    child.parent = parentNode;
    parentNode.children.push(child);
  }

  function group(level: Level, parts: string[], parentNode: TreeNode): TreeNode {
    const id = `${level}:${parts.map(quotePart).join(".")}`;
    let found = nodes.get(id);
    if (found === undefined) {
      found = makeNode(id, level, parts.at(-1) ?? "", parts.map(quotePart).join("."));
      nodes.set(id, found);
      attach(parentNode, found);
    }
    return found;
  }

  function subject(key: string, kind: "table" | "column" | "path", parentKey: string | null): TreeNode {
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
      found = makeNode(key, "table", parts.at(-1) ?? "", key);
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

function parentOf(key: string, kind: string): string {
  if (kind === "path") {
    return key.slice(0, key.indexOf(":"));
  }
  const parts = splitParts(key);
  return parts.slice(0, -1).map(quotePart).join(".");
}

function count(node: TreeNode): void {
  let below = 0;
  const tally: Partial<Record<StatusId, number>> = {};
  let worst: StatusId | null = null;
  for (const child of node.children) {
    count(child);
    below += child.below + (child.unresolved ? 1 : 0);
    for (const [status, n] of Object.entries(child.tally) as [StatusId, number][]) {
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
 * Whether a node passes the view on its own, without what is below it: its
 * status is one the view shows, its key matches the name filter, and it
 * changed when the view asks. `marks` holds the survey's `session` (the
 * session.opened event) and `pulled` (the last pull's event, or 0 before any).
 */
export function passes(node: TreeNode, view: Filters, marks: Marks): boolean {
  return node.status !== null && view.show.includes(node.status) && matchesView(node, view, marks);
}

/** Whether a node passes the view's name filter and "changed since" filter, whatever its status. */
export function matchesView(node: TreeNode, view: Filters, marks: Marks): boolean {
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

/**
 * How many subjects in the schema tree have each status. Each has one, so
 * the counts add up to the subjects. Given a view, only the subjects its
 * name filter and "changed since" filter let through count, so the toggles
 * count what the tree would show.
 */
export function statusCounts(tree: Tree, view: Filters | null = null, marks: Marks = NO_MARKS): Record<StatusId, number> {
  if (view === null || (view.q.trim() === "" && view.changed === "all")) {
    return Object.fromEntries(ORDER.map((id) => [id, tree.root.tally[id] ?? 0])) as Record<StatusId, number>;
  }
  const counts = Object.fromEntries(ORDER.map((id) => [id, 0])) as Record<StatusId, number>;
  for (const node of tree.nodes.values()) {
    if (node.status !== null && matchesView(node, view, marks)) {
      counts[node.status] += 1;
    }
  }
  return counts;
}

/** Whether a summary of a size, pattern, code base or policy waits for a person. */
export function waiting(summary: Summary): boolean {
  return summary.proposed.length + summary.stale.length + summary.questions.length + summary.unreviewed.length > 0;
}

/** How many tables, columns and paths wait for a person, at or below a node. */
export function waitingIn(node: TreeNode): number {
  const own = node.status !== null && ATTENTION.includes(node.status) ? 1 : 0;
  return ATTENTION.reduce((total, id) => total + (node.tally[id] ?? 0), own);
}

/** The nodes of a table that a person can decide on: the table, its columns and their paths, in order. */
export function subjectsOf(table: TreeNode): TreeNode[] {
  return [table, ...table.children.flatMap((column) => [column, ...column.children])];
}

/** The subjects of a table that wait for a person, in the order Review walks them. */
export function waitingSubjects(table: TreeNode): TreeNode[] {
  return subjectsOf(table).filter((node) => node.status !== null && ATTENTION.includes(node.status));
}

/** The next table after `from` with something waiting, going round to the start, or null. */
export function nextWaitingTable(tree: Tree, from: string | null): TreeNode | null {
  const tables = [...tree.nodes.values()].filter((node) => node.level === "table");
  const at = tables.findIndex((node) => node.key === from);
  const round = [...tables.slice(at + 1), ...tables.slice(0, Math.max(0, at))];
  return round.find((node) => waitingIn(node) > 0) ?? null;
}

/** How many of a node's children the page shows before a "show more" row. */
export const PAGE = 100;

export type Row =
  | { type: "node"; node: TreeNode; depth: number; label: string; expandable: boolean; open: boolean }
  | { type: "more"; node: TreeNode; depth: number; shown: number; total: number };

/**
 * The rows the tree shows: each open node's children that the filters let
 * through, a page at a time, depth first. Only open nodes' children are
 * visited, so a closed table's thousands of columns cost nothing until it
 * opens. A node shows when it passes or something below it does. While a name
 * is typed, the nodes that lead to a match open by themselves. A level with
 * one child folds into its parent's row, so one database with one schema
 * reads `shop / public`. `open` holds the ids a person opened, and `shut`
 * those they closed; a database or schema starts open when it is the only one.
 */
export function visibleRows(tree: Tree, view: Filters, marks: Marks, open: ReadonlySet<string>, shown: ReadonlyMap<string, number>): Row[] {
  const hits = new Map<TreeNode, boolean>();
  const searching = view.q.trim() !== "";

  function hit(node: TreeNode): boolean {
    let found = hits.get(node);
    if (found === undefined) {
      found = passes(node, view, marks) || node.children.some(hit);
      hits.set(node, found);
    }
    return found;
  }

  const rows: Row[] = [];
  function walk(node: TreeNode, depth: number): void {
    const children = node.children.filter(hit);
    const limit = shown.get(node.id) ?? PAGE;
    for (const child of children.slice(0, limit)) {
      let last = child;
      const names = [child.name];
      while ((last.level === "database" || last.level === "schema") && last.children.length === 1 && last.children[0]!.level === "schema") {
        last = last.children[0]!;
        names.push(last.name);
      }
      const expandable = last.children.some(hit);
      const forced = searching && expandable && !passes(last, view, marks);
      const isOpen = expandable && (open.has(last.id) || forced);
      rows.push({ type: "node", node: last, depth, label: names.join(" / "), expandable, open: isOpen });
      if (isOpen) {
        walk(last, depth + 1);
      }
    }
    if (children.length > limit) {
      rows.push({ type: "more", node, depth, shown: limit, total: children.length });
    }
  }
  walk(tree.root, 0);
  return rows;
}

/** The names a subject sits inside, outermost first, and its source when the spec has several. */
export function crumbs(node: TreeNode, withSource = false): string[] {
  const names: string[] = [];
  let found = node.parent;
  while (found !== null && found.level !== "root") {
    names.unshift(found.name);
    found = found.parent;
  }
  const source = withSource ? tableOf(node)?.summary?.source ?? null : null;
  return source === null ? names : [source, ...names];
}

/** The nodes that lead to a subject, so the tree can open them. */
export function pathTo(node: TreeNode | undefined): string[] {
  const ids: string[] = [];
  let found = node?.parent ?? null;
  while (found !== null && found.level !== "root") {
    ids.push(found.id);
    found = found.parent;
  }
  return ids;
}
