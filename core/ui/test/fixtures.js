/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// Summaries as GET /subjects gives them, for the web view's tests.

const HUMAN = { id: "ana@example.com", kind: "human" };
const SESSION = { id: "session/survey", kind: "session" };
const AGENT = { id: "helper", kind: "agent", sponsor: "ana@example.com" };

/** The actor kinds whose acceptances no person has looked at, as the session counts them. */
const UNREVIEWED = new Set(["session", "unknown", "agent", "policy"]);

function defaultChoice(channel) {
  switch (channel) {
    case "disposition":
      return { channel, disposition: "keep" };
    case "sizes":
      return { channel, seeds: {} };
    default:
      return { channel, method: "keep_real" };
  }
}

/**
 * A subject's summary.
 *
 * - `decided` maps a channel to the actor who accepted its current decision.
 * - `choices` maps a channel to that decision's choice, when the default won't do.
 * - `adopted`: the accepted decisions came from the starting spec.
 * - `proposals` lists open proposals' choices; `proposed` lists bare ids of more.
 * - `stale`, `questions` and `rewrittenBy` fill those lists as given.
 * - `judged` is the kind the newest verdict gives it, if any.
 * - `unresolved` overrides what the session would say, for a reason the page has no name for.
 */
export function summary(key, kind, parent, options = {}) {
  const current = {};
  const live = [];
  const unreviewed = [];
  const adopted = [];
  const proposed = [...(options.proposed ?? [])];
  let id = options.id ?? 100;
  for (const [channel, by] of Object.entries(options.decided ?? {})) {
    id += 1;
    current[channel] = id;
    const choice = options.choices?.[channel] ?? defaultChoice(channel);
    let review = UNREVIEWED.has(by.kind) ? "unreviewed" : "reviewed";
    if (options.adopted) {
      review = "adopted";
      adopted.push(id);
    } else if (review === "unreviewed") {
      unreviewed.push(id);
    }
    live.push({ id, channel, status: "accepted", choice, by, at: "2026-12-11T10:00:00+00:00", review, stale: false });
  }
  for (const choice of options.proposals ?? []) {
    id += 1;
    proposed.push(id);
    live.push({ id, channel: choice.channel, status: "proposed", choice, by: SESSION, at: "2026-12-11T11:00:00+00:00", review: null, stale: false });
  }
  const found = {
    key,
    kind,
    parent,
    version: options.version ?? 10,
    aliases: [],
    fact_count: 0,
    current,
    proposed,
    stale: options.stale ?? [],
    unreviewed,
    adopted,
    questions: options.questions ?? [],
    choosing: options.choosing ?? 0,
    inquiries: [],
    unresolved: options.unresolved ?? Boolean(proposed.length || options.stale?.length || options.questions?.length),
    judged: options.judged ?? null,
    live,
    locks: [],
  };
  if (options.source !== undefined) {
    found.source = options.source;
  }
  if (options.rewrittenBy !== undefined) {
    found.rewritten_by = options.rewrittenBy;
  }
  return found;
}

/**
 * A PostgreSQL survey of `databases` × `schemas` × `tables` tables with
 * `columns` columns each, every table kept by a person and every column
 * handled by the session, except every `every`th column, which has a proposal.
 * With the defaults that is 5,000 columns, 100 of them with a proposal, each
 * the last column (`col9`) of every fifth table.
 */
export function bigSurvey({ databases = 2, schemas = 5, tables = 50, columns = 10, every = 50 } = {}) {
  const summaries = [];
  let n = 0;
  for (let d = 0; d < databases; d += 1) {
    for (let s = 0; s < schemas; s += 1) {
      for (let t = 0; t < tables; t += 1) {
        const table = `db${d}.schema${s}.table${String(t).padStart(3, "0")}`;
        summaries.push(summary(table, "table", null, { decided: { disposition: HUMAN } }));
        for (let c = 0; c < columns; c += 1) {
          n += 1;
          const proposed = n % every === 0 ? [n] : [];
          summaries.push(summary(`${table}.col${c}`, "column", table, { decided: { handling: SESSION }, proposed, version: n }));
        }
      }
    }
  }
  return summaries;
}

export { AGENT, HUMAN, SESSION };
