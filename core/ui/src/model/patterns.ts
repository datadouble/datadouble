/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Brief, MatchedTable, Summary } from "../api/types.ts";
import { globRegex, nameOf, splitParts } from "./keys.ts";
import { currentLive, newestProposal } from "./tree.ts";

// Table patterns: one choice for every table whose name matches.

export interface Pattern {
  key: string;
  glob: string;
  summary: Summary;
  decision: Brief | null;
  proposal: Brief | null;
}

/** The latest of some ISO times, which compare as text; null when there is none. */
export function latest(times: (string | null)[]): string | null {
  let found: string | null = null;
  for (const time of times) {
    if (time !== null && (found === null || time > found)) {
      found = time;
    }
  }
  return found;
}

export interface DeadGroup {
  glob: string;
  tables: string[];
  newest: string | null;
}

/** The table patterns, each with its glob, its current disposition, a proposal and its status. */
export function patternsOf(summaries: Summary[]): Pattern[] {
  return summaries
    .map((summary) => ({
      key: summary.key,
      glob: nameOf(summary.key),
      summary,
      decision: currentLive(summary, "disposition"),
      proposal: newestProposal(summary, null),
    }))
    .filter((pattern) => pattern.decision !== null || pattern.proposal !== null)
    .sort((a, b) => (a.glob < b.glob ? -1 : 1));
}

export function lastPart(table: string): string {
  return splitParts(table).at(-1) ?? table;
}

/**
 * Patterns that would exclude the tables nobody writes to any more: tables
 * with no write since `cutoff` and no use in code (`used` holds the tables
 * some code base uses), grouped by a common prefix or suffix of their names,
 * such as `audit_*` or `*_bak`. A group is offered only when every table
 * its glob matches is one of them, and only for two tables or more.
 */
export function deadPatterns(tables: MatchedTable[], used: Set<string>, cutoff: Date): DeadGroup[] {
  const dead = tables.filter((table) => table.written !== null && new Date(table.written) < cutoff && !used.has(table.table) && table.disposition !== "exclude" && table.covered === null);
  const deadNames = new Set(dead.map((table) => table.table));
  const groups = new Map<string, MatchedTable[]>();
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
  const offered: DeadGroup[] = [];
  for (const [glob, members] of groups) {
    if (members.length < 2) {
      continue;
    }
    const regex = globRegex(glob);
    const all = tables.filter((table) => regex.test(lastPart(table.table)));
    if (all.every((table) => deadNames.has(table.table))) {
      const newest = latest(members.map((table) => table.written));
      offered.push({ glob, tables: members.map((table) => table.table).sort((a, b) => a.localeCompare(b)), newest });
    }
  }
  offered.sort((a, b) => b.tables.length - a.tables.length || (a.glob < b.glob ? -1 : 1));
  // A table goes in one pattern only: the largest group that holds it.
  const taken = new Set<string>();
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
