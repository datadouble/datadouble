/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// What the page's source may not do, and what the built page holds.

import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { test } from "vitest";

const SOURCE = new URL("../src/", import.meta.url);
const BUILT = new URL("../../src/datadouble/survey/page/", import.meta.url);

function source() {
  return readdirSync(SOURCE, { recursive: true })
    .filter((name) => /\.tsx?$/.test(name))
    .map((name) => [name, readFileSync(new URL(name, SOURCE), "utf8")]);
}

test("the page never writes markup from strings, and loads nothing from elsewhere", () => {
  assert.ok(source().length > 20);
  for (const [name, text] of source()) {
    for (const banned of ["innerHTML", "outerHTML", "insertAdjacentHTML", "dangerouslySetInnerHTML", "document.write", "eval(", "new Function"]) {
      assert.ok(!text.includes(banned), `${name} uses ${banned}`);
    }
    // An address at a reserved example domain loads nothing; any other is another site.
    const sites = [...text.matchAll(/https?:\/\/([^/"'`\s]+)/g)].map((match) => match[1]);
    assert.deepEqual(sites.filter((host) => !/(^|\.)example\.(com|org|net)$/.test(host) && host !== "www.w3.org"), [], `${name} names another site`);
  }
});

test("no text a person reads shows a bare fact, event or decision number", () => {
  for (const [name, text] of source()) {
    // A number may sit in a tooltip, a request path or a React key.
    const shown = text.replace(/\b(title|key|aria-label)[=:]\s*\{?`[^`]*`/g, "").replace(/`[a-z]+\/\$\{[^`]*`/g, "");
    assert.doesNotMatch(shown, /`#\$\{[a-z.]*(id|seq|event|decision)\}/, name);
    assert.doesNotMatch(shown, /\b(event|fact|decision|change|question|inquiry) \$\{[a-z.]*(id|seq|event|decision)\}/, name);
  }
});

test.skipIf(!existsSync(BUILT))("the built page is flat files of the kinds the session serves, with nothing inline", () => {
  const names = readdirSync(BUILT);
  for (const name of ["index.html", "index.css", "page.js", "notices.txt"]) {
    assert.ok(names.includes(name), name);
  }
  assert.deepEqual(names.filter((name) => !/\.(html|js|css|woff2|txt)$/.test(name)), []);
  const page = readFileSync(new URL("index.html", BUILT), "utf8");
  assert.ok(!/<style| style=| on[a-z]+=|<script(?![^>]* src="ui\/)/.test(page), page);
  // Every address is relative, so the page works wherever the session is reached.
  assert.deepEqual([...page.matchAll(/(?:src|href)="([^"]*)"/g)].map((match) => match[1]).filter((path) => !path.startsWith("ui/")), []);
  assert.match(readFileSync(new URL("notices.txt", BUILT), "utf8"), /antd/);
});
