/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

/** Where the built page goes: inside the Python package, which serves it. Git ignores it. */
export const OUT = fileURLToPath(new URL("../src/datadouble/survey/page", import.meta.url));

/** Leave out the one Ant Design module that writes a `<style>` element of its own. */
function noScrollLock(): Plugin {
  let replaced = 0;
  return {
    name: "no-scroll-lock",
    enforce: "pre",
    apply: "build",
    resolveId(source, importer) {
      if (/(^|\/)useScrollLocker(\.js)?$/.test(source) && importer?.includes("@rc-component/portal")) {
        replaced += 1;
        return fileURLToPath(new URL("./src/no-scroll-lock.ts", import.meta.url));
      }
      return null;
    },
    buildEnd(error) {
      if (error === undefined && replaced === 0) {
        this.error("@rc-component/portal no longer imports useScrollLocker: see docs/refine-ui.md#csp");
      }
    },
  };
}

/** List the packages' files in the bundle, for scripts/notices.ts. */
function listModules(): Plugin {
  return {
    name: "list-modules",
    apply: "build",
    writeBundle() {
      const files = [...this.getModuleIds()].map((id) => id.replace(/^\0/, "").replace(/\?.*$/, "")).filter((id) => id.includes("/node_modules/"));
      writeFileSync(join(OUT, "modules.json"), JSON.stringify([...new Set(files)]));
    },
  };
}

export default defineConfig({
  plugins: [noScrollLock(), react(), listModules()],
  // The session serves the page at its root and its files, by flat names, under ui/.
  experimental: {
    renderBuiltUrl: (name, { hostType }) => (hostType === "html" ? `ui/${name}` : name),
  },
  build: {
    outDir: OUT,
    emptyOutDir: true,
    modulePreload: { polyfill: false },
    assetsInlineLimit: 0,
    chunkSizeWarningLimit: 2000,
    rollupOptions: {
      output: { entryFileNames: "page.js", chunkFileNames: "page-[name].js", assetFileNames: "[name][extname]" },
    },
  },
  test: { include: ["test/**/*.test.{js,ts}"], coverage: { provider: "v8", include: ["src/model/**", "src/api/**"], reporter: ["text-summary", "lcovonly"], reportsDirectory: ".coverage" } },
});
