/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Cell, PreviewColumn } from "../api/types.ts";
import { KEEPS_REAL } from "./handling.ts";
import { fakeOf, methodWords, plural } from "./words.ts";

// The row preview's grid.

export type RulesMode = "none" | "spec" | "proposals";
export type ValuesMode = "synthetic" | "real";

export interface CellAt {
  row: number;
  column: number;
}

export interface ShownColumn {
  column: PreviewColumn;
  index: number;
}

export interface CellView {
  kind: "omitted" | "withheld" | "error" | "null" | "json" | "text";
  text: string;
  standIn: boolean;
  size?: string;
  badge?: string;
  json?: object;
}

/** What a column's rule does, in the page's words. The session names the rule's detail in backticks. */
export function ruleWords(column: PreviewColumn): string {
  const method: string = column.method ?? "keep_real";
  const detail = /`(.*)`/.exec(column.rule)?.[1];
  if (method === "paths") {
    return `Rules for ${detail?.replaceAll("`", "") ?? "its paths"}`;
  }
  if (detail === undefined) {
    const kept = method === "shorten" ? /\d+/.exec(column.rule)?.[0] : undefined;
    return kept === undefined ? methodWords(method) : `${methodWords(method)} (first ${plural(Number(kept), "character")})`;
  }
  const said = { fake: fakeOf(detail), scrub: detail.replaceAll("_", " ") }[method] ?? detail;
  const cut = method === "scrub" ? /then keep the first (\d+)/.exec(column.rule)?.[1] : undefined;
  return `${methodWords(method)} (${said}${cut === undefined ? "" : `, then first ${plural(Number(cut), "character")}`})`;
}

/** What the preview's note says about the two switches as they stand. */
export function previewNote(values: ValuesMode, rules: RulesMode): string {
  const which = { none: "the source's rows before any rule", spec: "the rows as decided so far", proposals: "the rows with every open suggestion accepted" }[rules];
  return values === "real" ? `These are real values: ${which}.` : `These are ${which}. A value in italic is synthetic: it stands in for a real one and has the same shape.`;
}

/** The size of a text as a short label, such as `1.2k chars`. */
export function sizeLabel(length: number): string {
  if (length < 1000) {
    return `${length} chars`;
  }
  if (length < 1000000) {
    return `${(length / 1000).toFixed(1)}k chars`;
  }
  return `${(length / 1000000).toFixed(1)}M chars`;
}

/** A value read as JSON when it is a JSON object or array, else undefined. */
export function parseJson(value: string | null | undefined): object | undefined {
  if (typeof value !== "string" || !/^\s*[[{]/.test(value)) {
    return undefined;
  }
  try {
    const parsed: unknown = JSON.parse(value);
    return parsed !== null && typeof parsed === "object" ? parsed : undefined;
  } catch {
    return undefined;
  }
}

const LONG = 80;

/**
 * How a grid cell shows its value, on one line: `empty` for a null, `{ n
 * keys }` and the first keys for a JSON document, and for long text its
 * start with its size beside it. A stand-in is marked so the page sets it in
 * italic. A cell the preview couldn't make says why.
 */
export function cellView(cell: Cell | null | undefined): CellView {
  if (cell === undefined || cell === null) {
    return { kind: "omitted", text: "too large to send", standIn: false };
  }
  if (cell.withheld !== undefined) {
    return { kind: "withheld", text: "runs in the source", standIn: false };
  }
  if (cell.error !== undefined) {
    return { kind: "error", text: `the rule failed: ${cell.error}`, standIn: false };
  }
  if (cell.value === null || cell.value === undefined) {
    return { kind: "null", text: "empty", standIn: false };
  }
  const standIn = Boolean(cell.stand_in);
  const json = parseJson(cell.value);
  if (json !== undefined) {
    const keys = Array.isArray(json) ? null : Object.keys(json);
    const badge = Array.isArray(json) ? `[ ${json.length} items ]` : `{ ${Object.keys(json).length} keys }`;
    return { kind: "json", badge, text: keys === null ? "" : keys.slice(0, 3).join(", "), standIn, json };
  }
  const line = cell.value.replace(/\s+/g, " ");
  if (cell.value.length > LONG) {
    return { kind: "text", text: line.slice(0, LONG), size: sizeLabel(cell.value.length), standIn };
  }
  return { kind: "text", text: line, standIn };
}

/** The columns the grid shows: all, or under a rule mode with "only columns that change", those a rule or a proposal changes. */
export function previewColumns(columns: PreviewColumn[], onlyChanging: boolean, rules: RulesMode): ShownColumn[] {
  if (!onlyChanging || rules === "none") {
    return columns.map((column, index) => ({ column, index }));
  }
  return columns
    .map((column, index) => ({ column, index }))
    .filter(({ column }) => (rules === "proposals" && column.proposed) || (column.method !== null && column.method !== undefined && (!KEEPS_REAL.has(column.method) || column.method === "shorten")));
}

/** The grid cell an arrow key moves to from `at`, staying inside `rows` × `columns`. */
export function moveCell(at: CellAt, key: string, rows: number, columns: number): CellAt {
  const steps: Record<string, [number, number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1], Home: [0, -columns], End: [0, columns] };
  const step = steps[key];
  if (step === undefined || rows === 0 || columns === 0) {
    return at;
  }
  return {
    row: Math.max(0, Math.min(rows - 1, at.row + step[0])),
    column: Math.max(0, Math.min(columns - 1, at.column + step[1])),
  };
}
