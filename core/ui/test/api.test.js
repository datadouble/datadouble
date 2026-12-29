/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the page calls the session.

import assert from "node:assert/strict";
import { afterEach, test, vi } from "vitest";

import { ApiError, get, getText, post, refusedAs, subjectPath } from "../src/api/client.ts";

afterEach(() => vi.unstubAllGlobals());

function fetcher(status, body, text = "") {
  const calls = [];
  const fake = async (path, init) => {
    calls.push({ path, init });
    return {
      ok: status < 400,
      status,
      text: async () => text,
      json: async () => {
        if (body === undefined) {
          throw new SyntaxError("no body");
        }
        return body;
      },
    };
  };
  vi.stubGlobal("fetch", fake);
  return calls;
}

test("a read is a same-origin request at a path relative to the page", async () => {
  const calls = fetcher(200, { pipeline: "crm" });
  assert.deepEqual(await get("survey"), { pipeline: "crm" });
  assert.equal(calls[0].path, "survey");
  assert.equal(calls[0].init.credentials, "same-origin");
});

test("a text read asks for Markdown or plain text and gives the body as it came", async () => {
  const calls = fetcher(200, undefined, "# Restart\n\nRun `make restart`.\n");
  assert.equal(await getText("restart-help"), "# Restart\n\nRun `make restart`.\n");
  assert.equal(calls[0].path, "restart-help");
  assert.equal(calls[0].init.credentials, "same-origin");
  assert.equal(calls[0].init.cache, "no-store");
  assert.equal(calls[0].init.headers.Accept, "text/markdown, text/plain");
  assert.equal(calls[0].init.method, undefined);
});

test("a refused text read carries the API's error, or none when the body isn't JSON", async () => {
  fetcher(404, { error: "not_found", message: "no restart help" }, "not shown");
  await assert.rejects(getText("restart-help"), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 404);
    assert.equal(error.code, "not_found");
    assert.equal(error.message, "no restart help");
    return true;
  });
  fetcher(503, undefined, "<html>down</html>");
  await assert.rejects(getText("restart-help"), (error) => error.status === 503 && error.code === "unknown" && error.message === "the session answered 503");
});

test("every write is JSON", async () => {
  const calls = fetcher(200, { version: 9 });
  await post("decisions/12/accept", { reasoning: "Looks right.", if_version: 8 });
  const { path, init } = calls[0];
  assert.equal(path, "decisions/12/accept");
  assert.equal(init.method, "POST");
  assert.equal(init.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(init.body), { reasoning: "Looks right.", if_version: 8 });
});

test("a refusal carries the API's error code and body", async () => {
  fetcher(409, { error: "stale_version", message: "moved on", events: [{ seq: 9 }] });
  await assert.rejects(post("decisions/1/accept", {}), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 409);
    assert.equal(error.code, "stale_version");
    assert.equal(error.message, "moved on");
    assert.equal(error.body.events.length, 1);
    assert.equal(refusedAs(error, "stale_version"), true);
    assert.equal(refusedAs(error, "locked"), false);
    return true;
  });
  fetcher(502);
  await assert.rejects(get("survey"), (error) => error.code === "unknown" && error.message === "the session answered 502");
});

test("a subject's key is encoded whole into its path", () => {
  assert.equal(subjectPath('crm."a/b".c:$.x[*]'), "subjects/crm.%22a%2Fb%22.c%3A%24.x%5B*%5D");
});

test("only the session's own endpoints are asked, whatever a link names", async () => {
  const asked = [];
  globalThis.fetch = async (path) => {
    asked.push(path);
    return { ok: true, json: async () => ({}) };
  };
  for (const path of [subjectPath(".."), subjectPath("."), "subjects/%2E%2e", "../other", "/other", "//other.example/x", "https://other.example/x", "subjects/a/../../b", "subjects/", ""]) {
    await assert.rejects(get(path), TypeError, path);
  }
  assert.deepEqual(asked, []);
  for (const path of ["survey", "events?since=3", subjectPath("crm.a...b"), "changes/4/undo", "restart-help", "preview/crm.a?rules=none&sample=a%2Fb"]) {
    await get(path);
  }
  assert.equal(asked.length, 6);
});
