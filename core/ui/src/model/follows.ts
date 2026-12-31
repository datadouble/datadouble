/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { ReferenceInSize, TieFact } from "../api/types.ts";
import { splitParts } from "./keys.ts";
import { tableOfColumn } from "./references.ts";
import { bytesWords, plural } from "./words.ts";

// What a size does with each reference, as tick boxes, and what each one adds or saves.

/** What a size says of its references itself. Null leaves them to the size it is built on, or to the settings file. */
export interface Edges {
  follow: string[] | null;
  on_missing: Record<string, string> | null;
}

const last = (key: string): string => splitParts(key).at(-1) ?? key;

/** What a child row is to its parent, when the survey knows: "Part of orders". */
export function tieWords(tie: TieFact["tie"], parent: string): string {
  return {
    part: `Part of ${parent}`,
    record: `A record about ${parent}`,
    mention: `Only names ${parent}`,
    none: `Not a reference to ${parent}`,
  }[tie];
}

/** About how much, or that it is nothing or not known. */
function amount(entry: ReferenceInSize): string | null {
  if (entry.rows === null) {
    return null;
  }
  const rows = Math.abs(entry.rows);
  const bytes = entry.bytes === null || entry.bytes === 0 ? "" : `, ${bytesWords(Math.abs(entry.bytes))}`;
  return rows === 0 ? "nothing" : `about ${plural(rows, "row")}${bytes}`;
}

/** What the setting does to the size: "Adds about 300 rows, 30 kB." */
export function effectWords(entry: ReferenceInSize): string | null {
  const said = amount(entry);
  if (said === null) {
    return null;
  }
  switch (entry.setting) {
    case "follow":
      return `Adds ${said}.`;
    case "fallback":
      return `Copying those rows of ${last(entry.parent)} would add ${said}.`;
    case "left_out":
      return `Would add ${said}.`;
  }
}

/** One reference of a size, as the settings list it. */
export interface Line {
  /** As the size's choice writes it. */
  edge: string;
  /** The child column, to open. Null for one the session didn't answer about. */
  child: string | null;
  label: string;
  on: boolean;
  /** Whether it is set in a size this one is built on, or in the settings file, so it can't be turned off here. */
  fixed: boolean;
  why: string[];
}

/** The same order in every browser, whatever its language, since a size saves these. */
const byCode = (a: string, b: string): number => (a < b ? -1 : 1);

const why = (entry: ReferenceInSize): string[] =>
  [entry.tie === null ? null : `${tieWords(entry.tie, last(entry.parent))}.`, entry.reason, effectWords(entry)].filter((each) => each !== null && each !== "") as string[];

/**
 * The references whose child rows a size copies or could, the followed ones first.
 * `followed` are all it follows, since the session answers for the first 60 only,
 * and `before` those it followed since the settings opened, which can be ticked again.
 */
export function followLines(edges: Edges, entries: ReferenceInSize[], followed: string[], before: string[]): Line[] {
  const lines = entries
    .filter((entry) => entry.setting !== "fallback")
    .map((entry): Line => ({ edge: entry.follow, child: entry.child, label: `${last(tableOfColumn(entry.child))}, by ${last(entry.child)}`, on: entry.setting === "follow", fixed: false, why: why(entry) }));
  const known = new Set(lines.map((line) => line.edge));
  const now = edges.follow ?? followed;
  const others = [...new Set([...now, ...before])].filter((edge) => !known.has(edge)).map((edge): Line => ({ edge, child: null, label: edge, on: now.includes(edge), fixed: false, why: [] }));
  const all = [...lines, ...others];
  return [...all.filter((line) => line.on), ...all.filter((line) => !line.on)];
}

/** The references a size clears where it lacks the row they name; `before` are those it cleared when the settings opened. */
export function clearedLines(edges: Edges, entries: ReferenceInSize[], before: string[]): Line[] {
  const answered = new Map(entries.filter((entry) => entry.setting === "fallback").map((entry) => [entry.on_missing, entry]));
  const mine = edges.on_missing ?? {};
  return [...new Set([...Object.keys(mine), ...before, ...answered.keys()])].sort(byCode).map((edge): Line => {
    const entry = answered.get(edge);
    const own = Object.hasOwn(mine, edge);
    return { edge, child: entry?.child ?? null, label: edge, on: own || entry !== undefined, fixed: !own && !before.includes(edge), why: entry === undefined ? [] : why(entry) };
  });
}

/**
 * The size with one reference followed or not. A size with none of its own
 * takes those of the size it is built on, so the first change here copies them.
 */
export function withFollow(edges: Edges, entries: ReferenceInSize[], followed: string[], edge: string, on: boolean): Edges {
  const now = edges.follow ?? followed;
  const follow = on ? [...now, edge].sort(byCode) : now.filter((each) => each !== edge);
  // A reference it follows down brings its own parent rows, so it needs no fallback.
  const up = entries.find((entry) => entry.follow === edge)?.on_missing;
  return { follow, on_missing: edges.on_missing === null ? null : Object.fromEntries(Object.entries(edges.on_missing).filter(([each]) => !on || each !== up)) };
}

/** The size with one reference cleared where it lacks the row, or bringing that row in. */
export function withCleared(edges: Edges, edge: string, on: boolean): Edges {
  const { [edge]: was, ...others } = edges.on_missing ?? {};
  return { follow: edges.follow, on_missing: on ? { ...others, [edge]: was ?? "null" } : others };
}
