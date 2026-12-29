/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { ThemeConfig } from "antd";

// The page's theme: docs/refine-ui.md#visual gives each value and its use.
// theme.css is generated from it (scripts/theme.tsx), so a change here needs
// a build. `cssVar.key` is fixed so the generated file and the components
// agree on it.

export const theme: ThemeConfig = {
  hashed: false,
  cssVar: { key: "dd" },
  token: {
    colorPrimary: "#1677ff",
    colorPrimaryHover: "#1668dc",
    colorPrimaryActive: "#0958d9",
    colorLink: "#1668dc",
    colorLinkHover: "#0958d9",
    colorLinkActive: "#0958d9",
    colorText: "#1f1f1f",
    colorTextSecondary: "#636363",
    colorTextTertiary: "#636363",
    colorTextPlaceholder: "#636363",
    colorBgLayout: "#f5f5f5",
    colorBorder: "#d9d9d9",
    colorBorderSecondary: "#e4e4e4",
    colorSuccess: "#237804",
    colorSuccessBg: "#f6ffed",
    colorSuccessBorder: "#b7eb8f",
    colorWarning: "#ad6800",
    colorWarningBg: "#fffbe6",
    colorWarningBorder: "#ffe58f",
    colorError: "#cf1322",
    colorErrorBg: "#fff1f0",
    colorErrorBorder: "#ffccc7",
    fontFamily: "Inter, system-ui, sans-serif",
    fontFamilyCode: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
    fontSize: 14,
    borderRadius: 6,
    controlHeight: 32,
    controlHeightSM: 24,
    motionDurationFast: "0.1s",
    motionDurationMid: "0.2s",
    motionDurationSlow: "0.3s",
  },
  components: {
    Table: { cellPaddingBlock: 9, cellPaddingInline: 12, headerBg: "#fafafa", headerSplitColor: "transparent", rowSelectedBg: "#e6f4ff", rowSelectedHoverBg: "#bae0ff" },
    Tabs: { horizontalMargin: "0", titleFontSize: 14, itemSelectedColor: "#1668dc", inkBarColor: "#1677ff" },
  },
};
