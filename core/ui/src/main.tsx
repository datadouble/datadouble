/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { StyleProvider } from "@ant-design/cssinjs";
import { App as AntApp, ConfigProvider } from "antd";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App.tsx";
import "./generated/theme.css";
import "./page.css";
import { Store, StoreContext } from "./session/store.ts";
import { theme } from "./theme.ts";

// Ant Design writes its styles into an element outside the document: the
// page's Content-Security-Policy blocks them, and theme.css already holds
// them (docs/refine-ui.md#csp).
const nowhere = document.createElement("div");

const store = new Store();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <StyleProvider container={nowhere}>
      <ConfigProvider theme={{ ...theme, zeroRuntime: true }} button={{ autoInsertSpace: false }}>
        <AntApp style={{ height: "100%" }}>
          <StoreContext value={store}>
            <App />
          </StoreContext>
        </AntApp>
      </ConfigProvider>
    </StyleProvider>
  </StrictMode>,
);

void store.start();
