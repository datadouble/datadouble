/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the page reads the survey, with the API's `get` passed in, so node's
// test runner can check the order of requests without a browser.

import { ApiError, subjectPath } from "./api.js";

/**
 * The survey and every subject's summary, read in that order.
 *
 * The page follows the event stream from the survey's `seq`. Reading the
 * survey first means an event written before the subjects are read is in
 * both the subjects and the stream: it is applied twice, which changes
 * nothing. Read the other way round, or at once, an event written between
 * the two answers could be in neither.
 */
export async function readAll(get) {
  const survey = await get("survey");
  const listed = await get("subjects");
  return { survey, subjects: listed.subjects, covered: listed.covered };
}

/**
 * The details of each subject in `keys`, read again, as `[key, detail]`
 * pairs. A subject renamed since comes back under its new key, which
 * `detail.key` holds; one that has gone comes back as null.
 */
export async function readDetails(get, keys) {
  return Promise.all(
    [...keys].map(async (key) => {
      try {
        return [key, await get(subjectPath(key))];
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          return [key, null];
        }
        throw error;
      }
    }),
  );
}

/**
 * The request that accepts or rejects `decision`, as of the subject's
 * details the person read: its version is the one they decided on, so a
 * change they haven't seen gets a 409 rather than their decision.
 */
export function decisionRequest(detail, decision, action, reasoning) {
  return {
    path: `decisions/${decision.id}/${action}`,
    body: { reasoning, if_version: detail.version },
  };
}
