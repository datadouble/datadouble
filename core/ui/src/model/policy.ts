/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Policy, PolicyChoice } from "../api/types.ts";
import { sha256 } from "./sha256.ts";

// Public data or False alarm for a whole table: a policy that decides every
// column in it, and any column added later (docs/refine-ui.md#table-settings).

export type TableWide = "public_data" | "false_alarm";

/**
 * The policy key for a whole table. A policy's name has at most 63 of a-z,
 * 0-9, `_` and `-`, so the table's key is cut and simplified, and 8 digits of
 * its hash keep two long or similar keys apart.
 */
export function policyKey(table: string): string {
  return `policy/table-${table.toLowerCase().replace(/[^a-z0-9]/g, "-").slice(0, 48)}-${sha256(table).slice(0, 8)}`;
}

/** The choice that decides every column of a table one way, for the reason the person gives. */
export function tablePolicy(table: string, method: TableWide, reason: string): PolicyChoice {
  return { channel: "policy", statement: reason, selector: { subjects: [`${table}.*`] }, decides: { channel: "handling", method } };
}

/** The accepted policy that decides a whole table, found by its selector, or null. */
export function policyOf(policies: Policy[] | null, table: string): { policy: Policy; method: TableWide } | null {
  for (const policy of policies ?? []) {
    const { selector, decides } = policy.choice;
    const whole = selector.subjects?.length === 1 && selector.subjects[0] === `${table}.*` && !selector.columns?.length && !selector.verdicts?.length;
    if (policy.status === "accepted" && whole && decides.channel === "handling" && (decides.method === "public_data" || decides.method === "false_alarm")) {
      return { policy, method: decides.method };
    }
  }
  return null;
}
