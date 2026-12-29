/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Me, Role } from "../api/types.ts";

/**
 * The parts of a dotted name such as `crm."order items".id`, unquoted.
 * A part in double quotes may hold dots, and a doubled quote inside it is one quote.
 */
export function splitParts(text: string): string[] {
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
export function quotePart(part: string): string {
  return /^[A-Za-z0-9_$#-]+$/.test(part) ? part : `"${part.replaceAll('"', '""')}"`;
}

/** The kinds of subject that live outside the schema tree, each on a tab of its own. */
export const OTHER_KINDS = ["size", "pattern", "code", "policy"] as const;

/** A size, pattern, code or policy key without its prefix: `size/qa` is `qa`. */
export function nameOf(key: string): string {
  const slash = key.indexOf("/");
  return slash < 0 ? key : key.slice(slash + 1);
}

export function globRegex(pattern: string): RegExp {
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
function cuts(key: string): number[] {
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
export function nameMatches(filter: string, key: string): boolean {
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
export function within(entry: string, key: string): boolean {
  const regex = globRegex(entry);
  const ends = [...cuts(key).slice(1).map((start) => start - 1), key.length];
  return ends.some((end) => regex.test(key.slice(0, end)));
}

export const RANK: Record<Role, number> = { contributor: 1, decider: 2, owner: 3 };

/** The caller's role at a subject: their own, or a live grant's that holds it, whichever is higher. */
export function roleAt(me: Me | null | undefined, key: string | null): Role | null {
  if (me === null || me === undefined) {
    return null;
  }
  let best = me.role;
  for (const grant of me.granted?.roles ?? []) {
    if (grant.revoked !== null && grant.revoked !== undefined) {
      continue;
    }
    const holds = key === null || grant.within.length === 0 || grant.within.some((entry) => within(entry, key));
    if (holds && RANK[grant.role] > RANK[best]) {
      best = grant.role;
    }
  }
  return best;
}

/** Whether the caller decides at a subject (a decider's or an owner's role there). */
export function decidesAt(me: Me | null | undefined, key: string | null): boolean {
  const role = roleAt(me, key);
  return role !== null && RANK[role] >= RANK.decider;
}
