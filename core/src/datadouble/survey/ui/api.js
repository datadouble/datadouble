/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The session's API, as the page calls it: same-origin requests with the
// browser's own credentials, at paths relative to the page, so the page works
// wherever the session is reached.

/** A request the session refused, with its status and the API's error body. */
export class ApiError extends Error {
  constructor(status, body) {
    super(body?.message ?? `the session answered ${status}`);
    this.status = status;
    this.code = body?.error ?? "unknown";
    this.body = body ?? {};
  }
}

async function answered(response) {
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    throw new ApiError(response.status, body);
  }
  return body;
}

/** GET a path relative to the page, as JSON. */
export async function get(path, fetcher = fetch) {
  const response = await fetcher(path, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
    cache: "no-store",
  });
  return answered(response);
}

/** GET a path relative to the page as text, such as the restart help's Markdown. */
export async function getText(path, fetcher = fetch) {
  const response = await fetcher(path, {
    credentials: "same-origin",
    headers: { Accept: "text/markdown, text/plain" },
    cache: "no-store",
  });
  if (!response.ok) {
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    throw new ApiError(response.status, body);
  }
  return response.text();
}

/** POST a JSON body; the session refuses a POST of any other type. */
export async function post(path, body, fetcher = fetch) {
  const response = await fetcher(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
  });
  return answered(response);
}

/** The path of a subject's endpoint; a key may hold any character, so it is encoded. */
export function subjectPath(key) {
  return `subjects/${encodeURIComponent(key)}`;
}
