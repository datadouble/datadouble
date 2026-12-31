/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Coverage, Detail, Summary, Survey, SurveyEvent } from "./types.ts";
import { ApiError, type Get, subjectPath } from "./client.ts";

// How the page reads the survey, with the API's `get` passed in, so tests can
// check the order of requests without a browser.

/**
 * The survey and every subject's summary, read in that order.
 *
 * The page follows the event stream from the survey's `seq`. Reading the
 * survey first means an event written before the subjects are read is in
 * both the subjects and the stream: it is applied twice, which changes
 * nothing. Read the other way round, or at once, an event written between
 * the two answers could be in neither.
 */
export async function readAll(get: Get): Promise<{ survey: Survey; subjects: Summary[]; covered: Record<string, Coverage> }> {
  const survey = await get<Survey>("survey");
  const listed = await get<{ subjects: Summary[]; covered: Record<string, Coverage> }>("subjects");
  return { survey, subjects: listed.subjects, covered: listed.covered };
}

/**
 * The details of each subject in `keys`, as `[key, detail]` pairs. A subject
 * renamed since comes back under its new key, which `detail.key` holds; one
 * that has gone comes back as null.
 */
export async function readDetails(get: Get, keys: Iterable<string>): Promise<[string, Detail | null][]> {
  return Promise.all([...keys].map(async (key): Promise<[string, Detail | null]> => [key, await optional<Detail>(get, subjectPath(key))]));
}

/**
 * What `path` answers, or null when the session doesn't serve it (404, or 405
 * where it only takes writes), so a page can leave out what isn't there.
 */
export async function optional<T>(get: Get, path: string): Promise<T | null> {
  try {
    return await get<T>(path);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
      return null;
    }
    throw error;
  }
}

/** Every event of the log after `since`, page by page. */
export async function readLog(get: Get, since = 0): Promise<SurveyEvent[]> {
  const events: SurveyEvent[] = [];
  let after = since;
  for (;;) {
    const page = await get<{ events: SurveyEvent[] }>(`events?since=${after}`);
    const last = page.events.at(-1);
    if (last === undefined || last.seq <= after) {
      return events;
    }
    events.push(...page.events);
    after = last.seq;
  }
}

/** A subject's summary from its detail, which lists every question and inquiry where the summary has open ones. */
export function summaryOf(detail: Detail): Summary {
  const { events: _events, facts: _facts, decisions: _decisions, covered: _covered, claim: _claim, ...rest } = detail;
  const open = detail.questions.filter((question) => question.status === "open");
  return {
    ...rest,
    questions: open.map((question) => question.id),
    choosing: Math.max(0, ...open.map((question) => (question.choices ?? []).length)),
    inquiries: detail.inquiries.filter((inquiry) => inquiry.status === "running").map((inquiry) => inquiry.id),
  };
}
