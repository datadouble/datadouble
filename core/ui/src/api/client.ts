/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The session's API, as the page calls it: same-origin requests with the
// browser's own credentials, at paths relative to the page, so the page works
// wherever the session is reached.

interface ErrorBody {
  error?: string;
  message?: string;
  limit?: string;
  used?: number;
  allowed?: number;
  resets_at?: string;
}

/** A request the session refused, with its status and the API's error body. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly body: ErrorBody;

  constructor(status: number, body: ErrorBody | null) {
    super(body?.message ?? `the session answered ${status}`);
    this.status = status;
    this.code = body?.error ?? "unknown";
    this.body = body ?? {};
  }
}

/** Whether an error is the session's refusal with this code. */
export function refusedAs(error: unknown, code: string): error is ApiError {
  return error instanceof ApiError && error.code === code;
}

/**
 * A path of the session's API, relative to the page, or an error for anything
 * else. The page's address can name a subject, so a link somebody crafted must
 * not turn a read of one endpoint into a request to another place: a `..` step
 * survives `encodeURIComponent`.
 */
function endpoint(path: string): string {
  if (!/^[a-z][a-z-]*(\/[^/?#\\]+)*(\?[^#]*)?$/.test(path) || /\/(\.|%2e){1,2}(\/|\?|$)/i.test(path)) {
    throw new TypeError("that isn't a path of the session's API");
  }
  return path;
}

export type Get = <T>(path: string) => Promise<T>;

async function failure(response: Response): Promise<ApiError> {
  let body: ErrorBody | null = null;
  try {
    body = (await response.json()) as ErrorBody;
  } catch {
    // A proxy may answer with something that isn't JSON: the status has to do.
  }
  return new ApiError(response.status, body);
}

async function answered<T>(response: Response): Promise<T> {
  if (!response.ok) {
    throw await failure(response);
  }
  return (await response.json()) as T;
}

/** GET a path relative to the page, as JSON. */
export async function get<T>(path: string): Promise<T> {
  return answered<T>(await fetch(endpoint(path), { credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store" }));
}

/** GET a path relative to the page as text, such as the restart help's Markdown. */
export async function getText(path: string): Promise<string> {
  const response = await fetch(endpoint(path), { credentials: "same-origin", headers: { Accept: "text/markdown, text/plain" }, cache: "no-store" });
  if (!response.ok) {
    throw await failure(response);
  }
  return response.text();
}

/** POST a JSON body; the session refuses a POST of any other type. */
export async function post<T>(path: string, body: object): Promise<T> {
  return answered<T>(
    await fetch(endpoint(path), {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    }),
  );
}

/** The path of a subject's endpoint; a key may hold any character, so it is encoded. */
export function subjectPath(key: string): string {
  return `subjects/${encodeURIComponent(key)}`;
}
