/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// How the web view calls the session, and what its files may not do.

import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";

import { ApiError, decide, get, post, subjectPath } from "../../src/datadouble/survey/ui/api.js";

const UI = new URL("../../src/datadouble/survey/ui/", import.meta.url);

function fetcher(status, body) {
  const calls = [];
  const fake = async (path, init) => {
    calls.push({ path, init });
    return {
      ok: status < 400,
      status,
      json: async () => {
        if (body === undefined) {
          throw new SyntaxError("no body");
        }
        return body;
      },
    };
  };
  return { fake, calls };
}

test("a read is a same-origin request at a path relative to the page", async () => {
  const { fake, calls } = fetcher(200, { pipeline: "crm" });
  assert.deepEqual(await get("survey", fake), { pipeline: "crm" });
  assert.equal(calls[0].path, "survey");
  assert.equal(calls[0].init.credentials, "same-origin");
});

test("every write is JSON, with the reason and the version read", async () => {
  const { fake, calls } = fetcher(200, { version: 9 });
  await decide(12, "accept", "Looks right.", 8, fake);
  const { path, init } = calls[0];
  assert.equal(path, "decisions/12/accept");
  assert.equal(init.method, "POST");
  assert.equal(init.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(init.body), { reasoning: "Looks right.", if_version: 8 });
});

test("a refusal carries the API's error code and body", async () => {
  const { fake } = fetcher(409, { error: "stale_version", message: "moved on", events: [{ seq: 9 }] });
  await assert.rejects(post("decisions/1/accept", {}, fake), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 409);
    assert.equal(error.code, "stale_version");
    assert.equal(error.message, "moved on");
    assert.equal(error.body.events.length, 1);
    return true;
  });
  const { fake: bare } = fetcher(502);
  await assert.rejects(get("survey", bare), (error) => error.code === "unknown" && error.message === "the session answered 502");
});

test("a subject's key is encoded whole into its path", () => {
  assert.equal(subjectPath('crm."a/b".c:$.x[*]'), "subjects/crm.%22a%2Fb%22.c%3A%24.x%5B*%5D");
});

test("the web view's files never write markup from strings, and load nothing from elsewhere", () => {
  const names = readdirSync(UI);
  assert.deepEqual(names.sort(), ["api.js", "app.css", "app.js", "index.html", "model.js"]);
  for (const name of names) {
    const text = readFileSync(new URL(name, UI), "utf8");
    for (const banned of ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"]) {
      assert.ok(!text.includes(banned), `${name} uses ${banned}`);
    }
    assert.ok(!/https?:\/\//.test(text), `${name} names another site`);
  }
  const page = readFileSync(new URL("index.html", UI), "utf8");
  // No inline script or style: the Content-Security-Policy would refuse them.
  assert.equal(page.match(/<script/g).length, 1);
  assert.match(page, /<script type="module" src="ui\/app.js"><\/script>/);
  assert.ok(!/ style=|<style| on[a-z]+=/.test(page));
});
