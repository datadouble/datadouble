/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { mkdirSync, writeFileSync } from "node:fs";
import { extractStyle } from "@ant-design/static-style-extract";
import { ConfigProvider } from "antd";
import { theme } from "../src/theme.ts";

// Write every Ant Design style the page can use, with its theme, as one
// stylesheet: the page's Content-Security-Policy allows no `<style>` element.

const css = extractStyle((node) => <ConfigProvider theme={theme}>{node}</ConfigProvider>)
  .replace(/<style[^>]*>/g, "")
  .replace(/<\/style>/g, "\n");
if (!css.includes(".dd")) {
  throw new Error("the extracted styles don't carry the theme's variables: check cssVar.key");
}
mkdirSync(new URL("../src/generated/", import.meta.url), { recursive: true });
writeFileSync(new URL("../src/generated/theme.css", import.meta.url), css);
