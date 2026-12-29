/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Survey } from "../api/types.ts";

// The sources a session reads, and the restart help's Markdown.

export interface SourceState {
  name: string;
  variables: { name: string; set: boolean }[];
  unset: string[];
}

export type Block = { type: "h"; level: number; text: string } | { type: "p" | "code"; text: string } | ListBlock;

interface ListBlock {
  type: "ul" | "ol";
  items: string[];
}

/** Each source, with the names of its connection variables that aren't set on the server. */
export function sourcesOf(survey: Pick<Survey, "sources"> | null): SourceState[] {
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
export function markdownBlocks(text: string): Block[] {
  const blocks: Block[] = [];
  let paragraph: string[] = [];
  let list: ListBlock | null = null;
  let code: { type: "code"; text: string } | null = null;
  const flush = (): void => {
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
      blocks.push({ type: "h", level: heading[1]!.length, text: heading[2]!.trimStart() });
    } else if (item) {
      const type = /\d/.test(item[1]!) ? "ol" : "ul";
      if (paragraph.length > 0 || (list !== null && list.type !== type)) {
        flush();
      }
      list ??= { type, items: [] };
      list.items.push(item[2]!.trimStart());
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
export function inlines(text: string): { code: boolean; text: string }[] {
  return text.split(/(`[^`]*`)/).filter((piece) => piece !== "").map((piece) => (piece.startsWith("`") && piece.endsWith("`") && piece.length > 1 ? { code: true, text: piece.slice(1, -1) } : { code: false, text: piece }));
}
