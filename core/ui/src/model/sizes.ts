/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Brief, Core, CoreWindow, RankedTable, SizesChoice, Summary, Way } from "../api/types.ts";
import { globRegex, nameOf } from "./keys.ts";
import { lastPart } from "./patterns.ts";
import { currentLive, newestProposal } from "./tree.ts";

// The copies a pipeline makes, and the tables that set their size.

export interface Size {
  key: string;
  name: string;
  summary: Summary;
  decision: Brief | null;
  choice: SizesChoice | null;
  proposal: Brief | null;
  extendedBy: string[];
}

export interface SizedTable {
  key: string;
  rows: number | null;
  bytes: number | null;
}

/** What a size copies, as decided or else as suggested. */
export function sizeChoice(size: Size): SizesChoice {
  const proposed = size.proposal?.choice;
  return size.choice ?? (proposed?.channel === "sizes" ? proposed : { channel: "sizes", seeds: {} });
}

/** The sizes, each with its current choice, the sizes that extend it, and its status. */
export function sizesOf(summaries: Summary[]): Size[] {
  const sizes = summaries.map((summary): Size => {
    const live = currentLive(summary, "sizes");
    return {
      key: summary.key,
      name: nameOf(summary.key),
      summary,
      decision: live,
      choice: live?.choice.channel === "sizes" ? live.choice : null,
      proposal: newestProposal(summary, null),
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
export function seedsWithBase(seeds: Record<string, string>, extendsName: string | null | undefined, sizes: Size[]): Record<string, string> {
  const chain: Record<string, string>[] = [];
  const seen = new Set<string>();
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
  return Object.assign({}, ...chain.reverse(), seeds) as Record<string, string>;
}

/**
 * The name `seeds` give a table's own condition by, such as `orders` for
 * `crm.orders`, or null when they give it none of its own. The last one wins,
 * as the session takes it. Another spelling would give the table a second
 * condition, which a build refuses.
 */
export function seedNaming(seeds: Record<string, string>, table: string): string | null {
  const full = table.toLowerCase();
  const names = Object.keys(seeds).filter((name) => full === name.toLowerCase() || full.endsWith(`.${name.toLowerCase()}`));
  return names.at(-1) ?? null;
}

/** The tables a size starts from: those whose condition picks some rows, not all or none. */
export function startsFrom(seeds: Record<string, string>): string[] {
  return Object.keys(seeds).filter((table) => !/^(true|false|1\s*=\s*[01])?$/i.test((seeds[table] ?? "").trim()));
}

/** Whether two sizes start from the same tables on the same conditions, in any order. */
export function sameSeeds(one: Record<string, string>, other: Record<string, string>): boolean {
  const tables = Object.keys(one);
  return tables.length === Object.keys(other).length && tables.every((table) => Object.hasOwn(other, table) && one[table] === other[table]);
}

/** The number of days each seed's condition looks back, when they all agree, or null. */
export function windowOf(seeds: Record<string, string> | null | undefined): number | null {
  const found = new Set<number>();
  for (const condition of Object.values(seeds ?? {})) {
    for (const pattern of WINDOWS) {
      for (const match of condition.matchAll(pattern)) {
        found.add(Number(match[2]));
      }
    }
  }
  return found.size === 1 ? [...found][0]! : null;
}

/** The seeds with every interval in days rewritten to `days`, as the window setting does. */
export function withWindow(seeds: Record<string, string>, days: number): Record<string, string> {
  return Object.fromEntries(
    Object.entries(seeds).map(([table, condition]) => [table, WINDOWS.reduce((text, pattern) => text.replace(pattern, (_, before: string, _n, after: string) => `${before}${days}${after}`), condition)]),
  );
}

/** Kept tables with a volume fact and no seed in `seeds`, largest first. */
export function unseeded(tables: SizedTable[], seeds: Record<string, string> | null | undefined): SizedTable[] {
  const seeded = Object.keys(seeds ?? {}).map(globRegex);
  return tables
    .filter((table) => !seeded.some((regex) => regex.test(table.key) || regex.test(lastPart(table.key))))
    .filter((table) => table.rows !== null)
    .sort((a, b) => (b.rows ?? 0) - (a.rows ?? 0) || (a.key < b.key ? -1 : 1));
}

/** The core-table answer grouped for the Sizes tab: each ranked table, with its ways to seed. */
export function coreTables(core: Core | null): (RankedTable & { ways: Way[] })[] {
  const ways = core?.ways ?? [];
  return (core?.ranking ?? []).map((entry) => ({ ...entry, ways: ways.filter((way) => way.root === entry.table) }));
}

/**
 * A proposed seeded size moved to another window: the seeds' intervals and
 * the name's day count both change, and the old estimate no longer holds.
 */
export function rewindow(window: Pick<CoreWindow, "name" | "choice">, days: number): Pick<CoreWindow, "name" | "choice"> {
  const name = window.name.replace(/-\d+d$/, `-${days}d`);
  const choice = { ...window.choice, seeds: withWindow(window.choice.seeds ?? {}, days) };
  return { name, choice };
}

/** How a way to seed from a core table works, in a heading. */
export function describeWay(way: Way): string {
  return way.seeding === "own"
    ? `Start from ${way.root}, by its own time column ${way.column}`
    : `Start from ${way.table}, which has the most rows below it, by ${way.column}, and copy what refers to ${way.root}`;
}
