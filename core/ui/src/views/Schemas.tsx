/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CheckSquareOutlined, HistoryOutlined, MenuOutlined, MessageOutlined, SettingOutlined } from "@ant-design/icons";
import { Button, Drawer, Tabs } from "antd";
import { type ReactElement, useCallback, useEffect, useState } from "react";
import type { Method } from "../api/types.ts";
import { crumbs, subjectsOf, tableOf, type TreeNode, waitingIn } from "../model/tree.ts";
import type { Panel, Tab } from "../model/view.ts";
import { bytesWords } from "../model/words.ts";
import { Empty, Grip, type Room, SidePanel, useWidth } from "../parts/layout.tsx";
import { nameOf } from "../session/actions.ts";
import { type Store, useStore } from "../session/store.ts";
import { AcceptAll } from "./AcceptAll.tsx";
import { ColumnSettings } from "./ColumnSettings.tsx";
import { Connections } from "./Connections.tsx";
import { History } from "./History.tsx";
import { Preview } from "./Preview.tsx";
import { Questions } from "./Questions.tsx";
import { Review } from "./Review.tsx";
import { Rules } from "./Rules.tsx";
import { TableSettings } from "./TableSettings.tsx";
import { Tree } from "./Tree.tsx";

const TOOLS: { id: Panel; label: string; icon: ReactElement }[] = [
  { id: "review", label: "Review", icon: <CheckSquareOutlined /> },
  { id: "questions", label: "Questions", icon: <MessageOutlined /> },
  { id: "history", label: "History", icon: <HistoryOutlined /> },
  { id: "settings", label: "Settings", icon: <SettingOutlined /> },
];

function questionsIn(table: TreeNode): number {
  return subjectsOf(table).reduce((total, node) => total + (node.summary?.questions.length ?? 0), 0);
}

function Rail({ table, onTool }: { table: TreeNode; onTool: (panel: Panel) => void }): ReactElement {
  const store = useStore();
  const counts: Partial<Record<Panel, number>> = { review: waitingIn(table), questions: questionsIn(table) };
  return (
    <nav className="rail" aria-label="Tools">
      {TOOLS.map((tool) => {
        const count = counts[tool.id] ?? 0;
        return (
          <button key={tool.id} type="button" className="tool" aria-pressed={store.view.panel === tool.id} aria-label={count > 0 ? `${tool.label}, ${count}` : tool.label} onClick={() => onTool(tool.id)}>
            {tool.icon}
            {tool.label}
            {count > 0 ? <span className="tool-count">{count > 99 ? "99+" : count}</span> : null}
          </button>
        );
      })}
    </nav>
  );
}

/** Rows, size and number of columns, from the newest finding of the table's volume. */
function TableFacts({ table }: { table: TreeNode }): ReactElement {
  const store = useStore();
  const found = store.detail(table.key ?? "")?.facts.findLast((record) => record.fact.fact === "volume" && !record.contradicted)?.fact;
  const volume = found?.fact === "volume" ? found : null;
  const facts: [string, string][] = [
    ["Rows", typeof volume?.rows === "number" ? volume.rows.toLocaleString("en-US") : "Not known"],
    ["Size", typeof volume?.bytes === "number" ? bytesWords(volume.bytes) : "Not known"],
    ["Columns", String(table.children.length)],
  ];
  return (
    <div className="facts">
      {facts.map(([name, value]) => (
        <dl key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </dl>
      ))}
    </div>
  );
}

function openTable(store: Store): { node: TreeNode; table: TreeNode } | null {
  const node = store.view.subject === null ? undefined : store.tree?.nodes.get(store.view.subject);
  const table = node === undefined ? null : tableOf(node);
  return node === undefined || table === null ? null : { node, table };
}

export function Schemas({ room }: { room: Room }): ReactElement {
  const store = useStore();
  const [treeWidth, setTreeWidth] = useWidth("tree", 264, 200, 480);
  const [panelWidth, setPanelWidth] = useWidth("panel", 360, 320, 560);
  const [drawer, setDrawer] = useState(false);
  const [wide, setWide] = useState(false);
  const [scope, setScope] = useState<string | null>(null);
  const [picked, setPicked] = useState<{ key: string; method: Method; turn: number } | null>(null);
  const { view } = store;
  const beside = room.panel;
  const open = useCallback(
    (key: string) => {
      setDrawer(false);
      setPicked(null);
      store.openSubject(key, beside);
    },
    [store, beside],
  );
  // A method picked in Rules counts only while the settings it opened are in view.
  if (picked !== null && (view.subject !== picked.key || view.panel !== "settings")) {
    setPicked(null);
  }
  const closeBatch = useCallback(() => setScope(null), []);
  const shown = openTable(store);
  const full = wide && view.tab === "preview" && shown !== null;
  const panel = full ? null : view.panel;

  useEffect(() => {
    // Escape closes a panel that covers the table.
    const keys = (event: KeyboardEvent): void => {
      if (event.key === "Escape" && !beside && store.view.panel !== null && document.querySelector(".ant-modal-wrap, .ant-popover:not(.ant-popover-hidden)") === null) {
        store.go({ panel: null });
      }
    };
    addEventListener("keydown", keys);
    return () => removeEventListener("keydown", keys);
  }, [store, beside]);

  const tree = <Tree onOpen={open} onAcceptAll={setScope} />;
  const frame = { over: !beside, width: panelWidth, onWidth: setPanelWidth, onClose: () => store.go({ panel: null }) };
  const sidePanel = (node: TreeNode, table: TreeNode): ReactElement | null => {
    switch (panel) {
      case "review":
        return (
          <SidePanel
            title="Review"
            subject={table.name}
            {...frame}
            foot={
              waitingIn(table) > 0 && store.decides(table.key ?? "") ? (
                <Button type="link" style={{ marginRight: "auto", paddingLeft: 0 }} onClick={() => setScope(table.key)}>
                  Accept all in {table.name}…
                </Button>
              ) : null
            }
          >
            <Review table={table} onOpen={(key) => store.openSubject(key, true, { panel: "review" })} />
          </SidePanel>
        );
      case "questions":
        return (
          <SidePanel title="Questions" subject={table.name} {...frame}>
            <Questions table={table} node={node} />
          </SidePanel>
        );
      case "history":
        return (
          <SidePanel title="History" subject={nameOf(node)} {...frame}>
            <History subject={node.key ?? ""} />
          </SidePanel>
        );
      case "settings": {
        const method = picked?.key === node.key ? picked : null;
        return node === table ? <TableSettings key={node.id} table={table} frame={frame} onOpen={open} /> : <ColumnSettings key={`${node.id}:${method?.turn ?? 0}`} node={node} table={table} picked={method?.method ?? null} frame={frame} />;
      }
      default:
        return null;
    }
  };
  const names = shown === null ? [] : crumbs(shown.table, (store.survey?.sources ?? []).length > 1);
  return (
    <>
      {full ? null : room.tree ? (
        <div className="tree-pane" style={{ width: treeWidth }}>
          {tree}
          <Grip label="Resize the tree" side="left" width={treeWidth} onWidth={setTreeWidth} />
        </div>
      ) : (
        <Drawer open={drawer} placement="left" size={320} title="Tables" onClose={() => setDrawer(false)} styles={{ body: { padding: 0, display: "flex", flexDirection: "column" } }}>
          {tree}
        </Drawer>
      )}
      <main className="main">
        <div className="table-head">
          <div className="row">
            {room.tree ? null : <Button type="text" icon={<MenuOutlined />} aria-label="Open the tables" onClick={() => setDrawer(true)} />}
            <h1 className="cut">
              <span className="muted" style={{ fontWeight: 400, fontSize: 14 }}>
                {names.map((name) => `${name} / `).join("")}
              </span>
              {shown === null ? "Schemas" : (
                <button type="button" className="bare" title="Show the table itself in the side panel" onClick={() => store.go({ subject: shown.table.key })}>
                  {shown.table.name}
                </button>
              )}
            </h1>
          </div>
          {shown === null ? (
            <div style={{ height: 12 }} />
          ) : (
            <Tabs
              activeKey={view.tab}
              onChange={(tab) => store.go({ tab: tab as Tab })}
              tabBarStyle={{ margin: 0 }}
              items={[
                { key: "rules", label: "Rules" },
                { key: "preview", label: "Preview" },
                { key: "connections", label: "Connections" },
              ]}
            />
          )}
        </div>
        {shown === null ? (
          <div className="scroll">
            <Empty>{view.subject === null ? "Choose a table to see what the copy will hold." : store.tree === null ? "Reading the survey…" : `The survey has nothing about ${view.subject}.`}</Empty>
          </div>
        ) : (
          <div className="area">
            <div className="main">
              <TableFacts table={shown.table} />
              {view.tab === "rules" ? (
                <Rules
                  key={shown.table.id}
                  table={shown.table}
                  brief={panel !== null && beside}
                  blocked={scope !== null}
                  onAcceptAll={() => setScope(shown.table.key)}
                  onMethod={(key, method) => {
                    store.go({ subject: key, panel: "settings" });
                    setPicked({ key, method, turn: Date.now() });
                  }}
                />
              ) : view.tab === "preview" ? (
                <Preview key={shown.table.id} table={shown.table} wide={wide} onWide={setWide} />
              ) : (
                <Connections key={shown.table.id} table={shown.table} onOpen={(key) => { store.openSubject(key, false, { tab: "connections" }); }} />
              )}
            </div>
            {sidePanel(shown.node, shown.table)}
            {full ? null : <Rail table={shown.table} onTool={(tool) => store.go({ panel: view.panel === tool ? null : tool })} />}
          </div>
        )}
      </main>
      {scope === null ? null : <AcceptAll scope={scope} onClose={closeBatch} />}
    </>
  );
}
