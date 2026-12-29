/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { ReactElement } from "react";
import { useRoom } from "./parts/layout.tsx";
import { useStore } from "./session/store.ts";
import { Access } from "./views/Access.tsx";
import { Changes } from "./views/Changes.tsx";
import { Patterns } from "./views/Patterns.tsx";
import { Schemas } from "./views/Schemas.tsx";
import { Code, Hooks, Sources } from "./views/Setup.tsx";
import { Sidebar, SignIn, StatusBar, Toast } from "./views/Shell.tsx";
import { Sizes } from "./views/Sizes.tsx";
import type { Room } from "./parts/layout.tsx";
import type { Area } from "./model/view.ts";

function areaView(area: Area, room: Room): ReactElement {
  switch (area) {
    case "schemas":
      return <Schemas room={room} />;
    case "patterns":
      return <Patterns />;
    case "sizes":
      return <Sizes room={room} />;
    case "sources":
      return <Sources />;
    case "code":
      return <Code />;
    case "hooks":
      return <Hooks />;
    case "access":
      return <Access />;
    case "changes":
      return <Changes />;
  }
}

export function App(): ReactElement {
  const store = useStore();
  const room = useRoom();
  if (store.signedOut !== null) {
    return <SignIn why={store.signedOut} />;
  }
  return (
    <div className="shell">
      <Sidebar folded={!room.sidebar} />
      <div className="center">
        <div className="area">{areaView(store.view.area, room)}</div>
        <StatusBar />
        <Toast />
      </div>
    </div>
  );
}
