/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// Following the session's event stream.

export type Probe = "ok" | "unauthorized" | "unreachable";

/** Every event type the session's stream sends; EventSource needs each by name. */
export const EVENT_TYPES: readonly string[] = [
  "fact.observed",
  "fact.contradicted",
  "fact.remapped",
  "subject.renamed",
  "decision.proposed",
  "decision.supported",
  "decision.amended",
  "decision.accepted",
  "decision.rejected",
  "decision.superseded",
  "decision.flagged_stale",
  "decision.confirmed",
  "decision.unconfirmed",
  "decision.reopened",
  "question.asked",
  "question.answered",
  "question.withdrawn",
  "code.added",
  "code.updated",
  "code.removed",
  "inquiry.asked",
  "inquiry.ended",
  "session.opened",
  "session.closed",
  "spec.rendered",
  "spec.adopted",
  "budget.set",
  "preview.viewed",
  "rows.read",
  "role.granted",
  "agent.granted",
  "grant.revoked",
  "lock.placed",
  "lock.lifted",
];

/** Events that move subjects between keys: the page reads every subject again. */
export const RESHAPING = new Set(["subject.renamed", "fact.remapped", "session.opened"]);

/** Events that change who may do what: the page reads `GET /me` and `GET /access` again. */
export const ACCESS_EVENTS = new Set(["role.granted", "agent.granted", "grant.revoked", "lock.placed", "lock.lifted", "budget.set"]);

/**
 * The keys a burst of events touched, and whether the page must read every
 * subject again: when a subject moved, or the burst is too big to read one by one.
 */
export function touched(events: { type: string; subject?: string | null }[], most = 40): { keys: string[]; everything: boolean } {
  const keys = new Set<string>();
  let everything = false;
  for (const event of events) {
    if (RESHAPING.has(event.type)) {
      everything = true;
    }
    if (typeof event.subject === "string") {
      keys.add(event.subject);
      // A table pattern's or a policy's decision reaches every table it matches.
      if (event.subject.startsWith("pattern/") || event.subject.startsWith("policy/")) {
        everything = true;
      }
    }
  }
  return { keys: [...keys], everything: everything || keys.size > most };
}

/** Where the log's renames took a key, whether it was renamed itself or something it is in was. */
export function renamedTo(events: readonly { type: string; subject?: string | null; old?: string }[], key: string): string {
  let now = key;
  for (const { type, subject, old } of events) {
    if (type === "subject.renamed" && subject && old !== undefined && (now === old || now.startsWith(`${old}.`) || now.startsWith(`${old}:`))) {
      now = subject + now.slice(old.length);
    }
  }
  return now;
}

/**
 * What the page does after its event stream fails, given what `GET /me` then
 * says (`probe`: "ok", "unauthorized" or "unreachable") and whether the
 * session has closed. The page never leaves reconnecting to EventSource: a
 * stream ends when its sign-in dies, and reconnecting then would only fail.
 *
 * - "signed-out": the sign-in or token no longer works; stop and say so.
 * - "stop": the session closed; nothing more will come.
 * - "reconnect": open the stream again from the last event seen.
 */
export function afterStreamError(probe: Probe, closed: boolean): "signed-out" | "stop" | "reconnect" {
  if (probe === "unauthorized") {
    return "signed-out";
  }
  if (closed) {
    return "stop";
  }
  return "reconnect";
}

/** How long to wait before reconnecting attempt `attempt` (from 0): 1 s doubling to 30 s. */
export function retryDelay(attempt: number): number {
  return Math.min(1000 * 2 ** attempt, 30000);
}
