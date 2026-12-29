/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { BatchPlan, Role } from "../api/types.ts";
import { listed, plural } from "./words.ts";
import { type Filters, ORDER, statusInfo, type TreeNode } from "./tree.ts";

// Accepting what waits inside a table, schema or database at once.

export interface Ticks {
  proposals: boolean;
  unreviewed: boolean;
}

const SKIPPED: Record<string, string> = {
  question: "with an open question",
  stale: "with an outdated decision",
  no_grant: "where you don't decide",
  locked: "that a lock holds",
  decided: "where a suggestion would replace a decision",
  competing: "with more than one suggestion",
  needs_reason: "that need a reason",
  refused: "that the session would refuse",
  needs_handling: "that may hold personal data and need a choice",
};

/** What a batch leaves for the person, counted by why, with the names of the first few. */
export function leftFor(skipped: BatchPlan["skipped"]): { why: string; count: number; subjects: string[] }[] {
  const groups = new Map<string, string[]>();
  for (const skip of skipped) {
    groups.set(skip.why, [...(groups.get(skip.why) ?? []), skip.subject]);
  }
  return [...groups].map(([why, subjects]) => ({ why: SKIPPED[why] ?? why.replaceAll("_", " "), count: subjects.length, subjects: subjects.slice(0, 5) }));
}

/** Which of the tree's filters narrow a batch, as a sentence, or null when none does. */
export function narrowedBy(view: Filters, filter: string | null): string | null {
  const parts: string[] = [];
  if (filter) {
    parts.push(`names matching ${filter}`);
  }
  if (view.changed !== "all") {
    parts.push(view.changed === "session" ? "what changed since this session opened" : "what changed since the last pull");
  }
  if (view.show.length < ORDER.length) {
    parts.push(`the statuses ${listed(ORDER.filter((id) => view.show.includes(id)).map((id) => statusInfo(id).label))}`);
  }
  return parts.length === 0 ? null : `The tree's filters narrow this to ${listed(parts)}.`;
}

/** What the dialog says will happen: how many decisions, and how many keep real values. */
export function describeTotal(chosen: { count: number; keepsReal: number }): string {
  const real = chosen.keepsReal === 0 ? "None of them keeps real values." : `${plural(chosen.keepsReal, "of them keeps", "of them keep")} real values.`;
  return chosen.count === 0 ? "Nothing is ticked." : `${plural(chosen.count, "decision becomes", "decisions become")} yours. ${real}`;
}

/**
 * The scope a row's Accept… covers: a database's or schema's name, or a
 * table's key. Columns and JSON paths have none; their table's covers them.
 */
export function batchScope(node: TreeNode): string | null {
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
export function offersBatch(node: TreeNode, role: Role | null | undefined): boolean {
  if (batchScope(node) === null || role === null || role === undefined) {
    return false;
  }
  const own = node.status === "proposed" || node.status === "unreviewed" ? 1 : 0;
  return own + (node.tally.proposed ?? 0) + (node.tally.unreviewed ?? 0) > 0;
}

/**
 * What a batch would write with the boxes ticked: how many decisions, how
 * many of them keep real values, and whether the Accept button works. A
 * database scope works only once the person typed its name.
 */
export function batchChoice(plan: BatchPlan, ticks: Ticks, typed = ""): { count: number; keepsReal: number; ready: boolean } {
  const sides = [ticks.proposals ? plan.proposals : null, ticks.unreviewed ? plan.unreviewed : null].filter((side) => side !== null);
  const count = sides.reduce((total, side) => total + side.count, 0);
  const keepsReal = sides.reduce((total, side) => total + side.keeps_real, 0);
  const named = plan.confirm === null || typed.trim() === plan.confirm;
  return { count, keepsReal, ready: count > 0 && named };
}
