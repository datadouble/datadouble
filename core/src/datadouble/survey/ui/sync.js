/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the page reads the survey, with the API's `get` passed in, so node's
// test runner can check the order of requests without a browser.

import { ApiError, subjectPath } from "./api.js";
import { stepRequest } from "./model.js";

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

/**
 * What `path` answers, or null when the session doesn't serve it (404, or 405 where it only takes writes). The
 * page reads the endpoints that later versions of the session add this
 * way, and leaves out the tab or panel that shows them when they are missing.
 */
export async function optional(get, path) {
  try {
    return await get(path);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
      return null;
    }
    throw error;
  }
}

/**
 * Run an assistant's plan, one step after another, as the signed-in person.
 * Each step is sent with the version of its subject: as `versions` has it at
 * first, then as each write leaves it, so a step after another on the same
 * subject isn't refused as stale. `onStep(index, outcome)` hears each step's
 * outcome, `{ok: true, answer}` or `{ok: false, error}`; the first failure
 * stops the plan, since later steps may rest on it.
 */
export async function runSteps(post, steps, versions, surveyVersion, onStep) {
  const known = new Map(versions);
  let survey = surveyVersion;
  for (const [index, step] of steps.entries()) {
    const request = stepRequest(step, known, survey);
    try {
      const answer = await post(request.path, request.body);
      if (step.version_of === null || step.version_of === undefined) {
        survey = answer?.version ?? survey;
      } else if (typeof answer?.version === "number") {
        known.set(step.version_of, answer.version);
      }
      onStep(index, { ok: true, answer });
    } catch (error) {
      onStep(index, { ok: false, error });
      return false;
    }
  }
  return true;
}
