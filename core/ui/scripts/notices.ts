/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { existsSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { OUT } from "../vite.config.ts";

// Write the licence of every package whose code or font is in the built
// page, from the list of modules the bundler wrote.

interface Package {
  name: string;
  version: string;
  license?: string;
}

const modules = JSON.parse(readFileSync(join(OUT, "modules.json"), "utf8")) as string[];
const homes = new Set<string>();
for (const module of modules) {
  let home = dirname(module);
  while (home.includes("node_modules") && !(existsSync(join(home, "package.json")) && "version" in (JSON.parse(readFileSync(join(home, "package.json"), "utf8")) as object))) {
    home = dirname(home);
  }
  homes.add(home);
}
const parts: string[] = [];
for (const home of [...homes].sort()) {
  const found = JSON.parse(readFileSync(join(home, "package.json"), "utf8")) as Package;
  const file = readdirSync(home).find((name) => /^(licen[cs]e|copying)/i.test(name));
  if (file === undefined && found.license === undefined) {
    throw new Error(`${found.name} has no licence`);
  }
  parts.push(`${found.name} ${found.version}\n\n${file === undefined ? `Licensed under ${found.license}.` : readFileSync(join(home, file), "utf8").trim()}\n`);
}
writeFileSync(join(OUT, "notices.txt"), `The refine web view includes these packages.\n\n${parts.join(`\n${"-".repeat(72)}\n\n`)}`);
rmSync(join(OUT, "modules.json"));
