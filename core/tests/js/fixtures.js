/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// Summaries as GET /subjects gives them, for the web view's tests.

const HUMAN = { id: "ana@example.com", kind: "human" };
const SESSION = { id: "session/survey", kind: "session" };

/** A subject's summary; `decided` maps a channel to the accepted decision's actor. */
export function summary(key, kind, parent, options = {}) {
  const current = {};
  const live = [];
  let id = options.id ?? 100;
  for (const [channel, by] of Object.entries(options.decided ?? {})) {
    id += 1;
    current[channel] = id;
    const choice = channel === "disposition" ? { channel, disposition: "keep" } : { channel, method: "keep_real" };
    live.push({ id, channel, status: "accepted", choice, by, at: "2026-12-11T10:00:00+00:00", reviewed: by.kind === "human", review: by.kind === "human" ? "reviewed" : "unreviewed", stale: false });
  }
  return {
    key,
    kind,
    parent,
    version: options.version ?? 10,
    aliases: [],
    fact_count: 0,
    current,
    proposed: options.proposed ?? [],
    stale: options.stale ?? [],
    unreviewed: [],
    adopted: [],
    questions: options.questions ?? [],
    inquiries: [],
    unresolved: Boolean(options.proposed?.length || options.stale?.length || options.questions?.length),
    live,
  };
}

/**
 * A PostgreSQL survey of `databases` × `schemas` × `tables` tables with
 * `columns` columns each, every table kept by a person and every column
 * handled by the session, except every `every`th column, which has a proposal.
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

export { HUMAN, SESSION };
