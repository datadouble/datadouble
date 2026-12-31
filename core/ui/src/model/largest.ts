/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { SizeEstimate, SizeReason, SizesChoice, TableInSize } from "../api/types.ts";
import { bytesWords, listed, plural } from "./words.ts";

// The largest tables of a size, in the page's words, and sizes side by side.

/** A size as the session takes it. A table whose condition nobody typed yet is left out. */
export function draftChoice(form: { extends: string; seeds: Record<string, string>; follow: string[] | null; on_missing: Record<string, string> | null }): Omit<SizesChoice, "channel"> {
  const seeds = Object.fromEntries(Object.entries(form.seeds).filter(([, condition]) => condition !== ""));
  return { seeds, ...(form.extends === "" ? {} : { extends: form.extends }), ...(form.follow === null ? {} : { follow: form.follow }), ...(form.on_missing === null ? {} : { on_missing: form.on_missing }) };
}

/** What a number is now, and what it was when that reads differently. */
export interface Changed {
  now: string;
  was: string | null;
}

/** A number of bytes, beside what it was: "4.1 GB" and "11.8 GB". One nobody knows has no words. */
export function changedBytes(now: number | null, was: number | null | undefined): Changed {
  return changed(now, was, sizeWords);
}

/** A number of rows, beside what it was. */
export function changedRows(now: number | null, was: number | null | undefined): Changed {
  return changed(now, was, (rows) => rows.toLocaleString("en-US"));
}

function changed(now: number | null, was: number | null | undefined, words: (value: number) => string): Changed {
  const said = now === null ? "Not known" : words(now);
  const before = was === null || was === undefined ? null : words(was);
  return { now: said, was: before === said ? null : before };
}

/** Bytes with one decimal under 100, since "4 GB, was 4 GB" would hide a change. */
function sizeWords(bytes: number): string {
  const [value, unit] = bytesWords(bytes).split(" ");
  const scale = { kB: 1e3, MB: 1e6, GB: 1e9, TB: 1e12 }[unit ?? ""];
  return scale === undefined || Number(value) >= 100 ? `${value} ${unit}` : `${(bytes / scale).toFixed(1)} ${unit}`;
}

/** A share of the whole: "42%", or "under 1%" for one that isn't nothing. */
export function shareWords(share: number | null): string {
  if (share === null) {
    return "";
  }
  return share > 0 && share < 0.01 ? "under 1%" : `${Math.round(share * 100)}%`;
}

/** What to say beside a number that nobody counted, or null for one that stands on counts. */
export function doubt(table: TableInSize): { label: string; why: string } | null {
  if (table.certainty === "unknown") {
    return { label: "Not known", why: "The survey has no size for this table, so no total includes it." };
  }
  if (table.certainty === "guess") {
    const why = table.basis ?? "it rests on something nobody counted";
    return { label: "Guess", why: `${why.charAt(0).toUpperCase()}${why.slice(1)}.` };
  }
  return null;
}

const short = (key: string, parts: number): string => key.split(".").slice(-parts).join(".");

/** What happens to a table that nothing selects, by the settings file's `unselected`. */
const UNSELECTED: Record<string, string> = {
  fail: "Nothing selects it, so the build stops",
  none: "Nothing selects it, so it is copied empty",
  all: "Nothing selects it, so it is copied whole",
};

/** Why a table has rows in a size, and the column to open for it when a reference is why. */
export function reasonWords(reason: SizeReason, unselected: string): { text: string; column: string | null } {
  const column = reason.child;
  switch (reason.why) {
    case "whole":
      return { text: column === null ? "Copied whole" : `Copied whole, for ${short(column, 2)}`, column };
    case "condition":
      return { text: "Its condition", column: null };
    case "child":
      return { text: `Comes with ${short(reason.parent ?? "", 1)}`, column };
    case "parent":
      return { text: `${short(column ?? "", 2)} refers to it`, column };
    case "unselected":
      return { text: UNSELECTED[unselected] ?? "Nothing selects it", column: null };
    case "empty":
      return { text: "Copy empty", column: null };
    default:
      return { text: "Don't copy", column: null };
  }
}

/** The rows a table has beyond its own condition, or null when it has none: what surprises people. */
export function broughtBack(table: TableInSize): string | null {
  const own = table.reasons.find((reason) => reason.why === "condition")?.rows;
  if (own === undefined || own === null || table.rows === null || table.rows <= own) {
    return null;
  }
  if (own === 0) {
    return `Its condition picks no rows. Other tables bring in ${table.rows.toLocaleString("en-US")}.`;
  }
  return `Its condition picks ${plural(own, "row")}. Other tables bring in ${(table.rows - own).toLocaleString("en-US")} more.`;
}

/** Why a table has fewer rows than its rules pick, or null when none are dropped. */
export function droppedWords(table: TableInSize): string | null {
  if (table.dropped.length === 0) {
    return null;
  }
  const columns = listed(table.dropped.map((column) => short(column, 1)));
  return `Rows whose ${columns} ${table.dropped.length === 1 ? "names" : "name"} a row that isn't copied are dropped.`;
}

/** What shortening does to a table's size, or null when no rule shortens its text. */
export function shortenedWords(table: TableInSize): string | null {
  const names = (columns: string[]): string => listed(columns.map((column) => short(column, 1)));
  const said = [
    ...(table.shortened.length === 0 ? [] : [`Counts ${names(table.shortened)} shortened.`]),
    ...(table.unmeasured.length === 0 ? [] : [`Counts ${names(table.unmeasured)} at full length, since the survey can't tell what shortening saves.`]),
  ];
  return said.length === 0 ? null : said.join(" ");
}

/** One table of several sizes: its place in each, in the sizes' order, or null in one that lacks it. */
export interface Compared {
  table: string;
  fullRows: number | null;
  fullBytes: number | null;
  cells: (TableInSize | null)[];
}

/** Sizes side by side: a row for each table, by the most it takes in any of them. */
export function compareSizes(estimates: readonly (SizeEstimate | null)[]): Compared[] {
  const rows = new Map<string, Compared>();
  estimates.forEach((estimate, at) => {
    for (const table of estimate?.tables ?? []) {
      let row = rows.get(table.table);
      if (row === undefined) {
        row = { table: table.table, fullRows: table.full_rows, fullBytes: table.full_bytes, cells: estimates.map(() => null) };
        rows.set(table.table, row);
      }
      row.cells[at] = table;
    }
  });
  const most = (row: Compared): number => Math.max(...row.cells.map((cell) => cell?.bytes ?? 0));
  return [...rows.values()].sort((a, b) => most(b) - most(a) || (b.fullBytes ?? 0) - (a.fullBytes ?? 0) || (a.table < b.table ? -1 : 1));
}
