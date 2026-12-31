/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// What the Access page grants an agent, and how it says what a grant gives.

import type { AgentGrant } from "../api/types.ts";

/** How long an agent may read real rows. A grant lasts 7 days at most. */
export const ROW_HOURS = [
  { value: 0, label: "It may not read them" },
  { value: 1, label: "For 1 hour" },
  { value: 8, label: "For 8 hours" },
  { value: 24, label: "For 1 day" },
  { value: 144, label: "For 6 days" },
];

export interface AgentForm {
  agent: string;
  accept: string;
  lock: boolean;
  within: string;
  /** How long it may read real rows; 0 for not at all. */
  hours: number;
  /** Whether the owner ticked that their organization allows it. */
  allowed: boolean;
}

export const split = (text: string): string[] => text.split(",").map((each) => each.trim()).filter(Boolean);

/** Whether the form gives a named agent something, and real rows only with the box ticked. */
export function mayGrant(form: AgentForm): boolean {
  return form.agent.trim() !== "" && (split(form.accept).length > 0 || form.lock || form.hours > 0) && (form.hours === 0 || form.allowed);
}

/** The body of `POST /grants/agents`, without its reason. */
export function agentGrant(form: AgentForm, now: Date): object {
  const within = split(form.within);
  return {
    agent: form.agent.trim(),
    accept: split(form.accept),
    lock: form.lock,
    ...(form.hours === 0 ? {} : { rows_until: new Date(now.getTime() + form.hours * 3_600_000).toISOString() }),
    ...(within.length === 0 ? {} : { within }),
  };
}

/** What an empty Within covers, said plainly when the grant gives real rows. */
export function withinHint(hours: number): string {
  return hours === 0 ? "Leave it empty for everywhere." : "Name the tables, separated by commas. Left empty, the agent may read real rows of every table.";
}

/** What a grant lets its agent do, as of `now`. */
export function describeAgentGrant(grant: AgentGrant, now: Date): string {
  const parts = [grant.accept.length > 0 ? `Accept ${grant.accept.join(", ")}` : "", grant.lock ? "lock" : ""];
  if (grant.rows_until) {
    const until = new Date(grant.rows_until);
    parts.push(until > now ? `read real rows until ${until.toLocaleString()}` : "read real rows no more, since its time ran out");
  }
  const said = parts.filter(Boolean).join("; ");
  return said === "" ? "Nothing" : said.charAt(0).toUpperCase() + said.slice(1);
}
