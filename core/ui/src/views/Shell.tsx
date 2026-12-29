/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CloseOutlined, CodeOutlined, ConsoleSqlOutlined, DatabaseOutlined, FilterOutlined, LogoutOutlined, TableOutlined, TeamOutlined, UndoOutlined } from "@ant-design/icons";
import { Button, Dropdown, Tooltip } from "antd";
import { type ReactElement, useEffect, useRef, useState } from "react";
import { waiting, ATTENTION } from "../model/tree.ts";
import type { Area } from "../model/view.ts";
import { describePass, passMoving, passProgress, sentence, shortTime } from "../model/words.ts";
import { Mark, SizesIcon } from "../parts/icons.tsx";
import { type Store, useStore } from "../session/store.ts";

interface Item {
  area: Area;
  label: string;
  icon: ReactElement;
  count: number;
  help: string;
}

/** The areas a session has, each with what waits in it. A badge ignores the tree's filters. */
function groups(store: Store): { title: string; items: Item[] }[] {
  const others = (kind: string): number => (store.tree?.others[kind] ?? []).filter(waiting).length;
  const tally = store.tree?.root.tally ?? {};
  const hooks = store.hooks?.filter((hook) => hook.check === "writes_undeclared" || hook.proposals?.some((proposal) => proposal.state === "open")).length ?? 0;
  const setup: Item[] = [{ area: "sources", label: "Sources", icon: <DatabaseOutlined />, count: (store.survey?.sources ?? []).filter((source) => source.variables.some((each) => !each.set)).length, help: "with a connection variable that isn't set" }];
  if (store.code !== null || Object.keys(store.survey?.code ?? {}).length > 0) {
    setup.push({ area: "code", label: "Code", icon: <CodeOutlined />, count: others("code") + (store.code?.coverage.excluded_used.length ?? 0), help: "code bases that wait, and tables left out that some code uses" });
  }
  if (store.hooks !== null && store.hooks.length > 0) {
    setup.push({ area: "hooks", label: "Hooks", icon: <ConsoleSqlOutlined />, count: hooks, help: "that write columns they don't declare, or could be rules" });
  }
  return [
    {
      title: "Data",
      items: [
        { area: "schemas", label: "Schemas", icon: <TableOutlined />, count: ATTENTION.reduce((total, id) => total + (tally[id] ?? 0), 0), help: "tables, columns and JSON paths that wait for a person" },
        { area: "patterns", label: "Table patterns", icon: <FilterOutlined />, count: others("pattern"), help: "that wait for a person" },
        { area: "sizes", label: "Sizes", icon: <SizesIcon />, count: others("size") + (store.survey?.questions ?? []).length, help: "that wait for a person" },
      ],
    },
    { title: "Setup", items: setup },
    { title: "Manage", items: [{ area: "access", label: "Access", icon: <TeamOutlined />, count: 0, help: "" }] },
  ];
}

function NavItem({ item, folded }: { item: Item; folded: boolean }): ReactElement {
  const store = useStore();
  const on = store.view.area === item.area;
  const button = (
    <button type="button" className="nav-item" aria-current={on ? "page" : undefined} aria-label={item.count > 0 ? `${item.label}, ${item.count} ${item.help}` : item.label} onClick={() => store.go({ area: item.area })}>
      {item.icon}
      {folded ? null : <span className="cut">{item.label}</span>}
      {item.count > 0 ? (
        <span className="nav-count" title={`${item.count} ${item.help}`}>
          {item.count}
        </span>
      ) : null}
    </button>
  );
  return folded ? (
    <Tooltip title={item.count > 0 ? `${item.label}: ${item.count}` : item.label} placement="right">
      {button}
    </Tooltip>
  ) : (
    button
  );
}

export function Sidebar({ folded }: { folded: boolean }): ReactElement {
  const store = useStore();
  const undoable = store.changes.filter((change) => change.can_undo && change.actor.id === store.me?.actor.id).length;
  const who = store.me?.actor.id ?? "";
  const role = sentence(store.me?.role ?? "");
  return (
    <nav className={`sidebar${folded ? " folded" : ""}`} aria-label="Areas">
      <div className="brand">
        <Mark />
        {folded ? null : "datadouble"}
      </div>
      {folded ? null : (
        <div className="pipeline">
          <div className="strong cut" title={store.survey?.pipeline}>
            {store.survey?.pipeline}
          </div>
          <div className="muted small cut">{(store.survey?.sources ?? []).map((source) => source.name).join(", ")}</div>
        </div>
      )}
      {groups(store).map((group) => (
        <div key={group.title}>
          {folded ? <div style={{ height: 12 }} /> : <div className="nav-group">{group.title}</div>}
          {group.items.map((item) => (
            <NavItem key={item.area} item={item} folded={folded} />
          ))}
        </div>
      ))}
      <div className="spacer" />
      <NavItem folded={folded} item={{ area: "changes", label: "My changes", icon: <UndoOutlined />, count: undoable, help: "that can still be undone" }} />
      <Dropdown trigger={["click"]} placement="topLeft" menu={{ items: [{ key: "out", icon: <LogoutOutlined />, label: "Sign out", onClick: () => void store.signOut() }] }}>
        <button type="button" className="nav-item" aria-label={`${who}, ${role}. Open the account menu`} title={`${who} (${role})`}>
          <span className="tag" style={{ borderRadius: 10, padding: "0 6px", background: "var(--accent-soft)", borderColor: "transparent", color: "var(--accent)" }}>{who.charAt(0).toUpperCase()}</span>
          {folded ? null : <span className="cut">{who}</span>}
          {folded ? null : <span className="muted small">{role}</span>}
        </button>
      </Dropdown>
    </nav>
  );
}

/** Whether anything was decided since the last pull, going by the newest version of any subject. */
function pulledWords(store: Store): string {
  const pulled = store.survey?.pulled;
  if (!pulled) {
    return "Not pulled yet";
  }
  const newest = Math.max(0, ...[...(store.tree?.nodes.values() ?? [])].map((node) => node.summary?.version ?? 0), ...Object.values(store.tree?.others ?? {}).flat().map((summary) => summary.version));
  if (newest > pulled.seq) {
    return "Changed since last pull";
  }
  return Date.now() - new Date(pulled.at).getTime() < 3_600_000 ? "Pulled just now" : `Pulled ${shortTime(pulled.at)} UTC`;
}

export function StatusBar(): ReactElement {
  const store = useStore();
  const pass = store.survey?.judge_pass;
  const progress = passProgress(pass);
  const session = store.survey?.session;
  const live = { connecting: ["muted", "Connecting…"], live: ["ok", "Session live"], reconnecting: ["warn", "Reconnecting…"], lost: ["risk", store.closed ? "Session closed" : "Disconnected"] }[store.connection] as [string, string];
  return (
    <footer className="status-bar" aria-label="Session">
      <span className={live[0]} role="status">
        <span className="dot" />
        {live[1]}
      </span>
      {session ? <span title={`Opened by ${session.owner}`}>Opened {shortTime(session.at)} UTC</span> : null}
      {store.sourceDown ? (
        <span className="risk" role="status">
          <span className="dot" />
          Source not reachable
        </span>
      ) : null}
      {progress !== null && (passMoving(pass) || pass?.state === "failed") ? (
        <span title={describePass(pass) ?? ""}>
          Judge pass
          <span className="meter" role="progressbar" aria-label="Judge pass" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress.fraction * 100)}>
            <i style={{ width: `${Math.round(progress.fraction * 100)}%` }} />
          </span>
          {progress.word}
        </span>
      ) : null}
      <span title={store.survey?.pulled ? `By ${store.survey.pulled.by}` : "datadouble refine pull writes the decisions into the settings files"}>{pulledWords(store)}</span>
    </footer>
  );
}

const SHOWN_FOR = 8000;

/** What a change did, with Undo, or why something failed. It waits while the pointer or the focus is on it. */
export function Toast(): ReactElement | null {
  const store = useStore();
  const { notice } = store;
  const [held, setHeld] = useState(false);
  const [more, setMore] = useState(false);
  const shown = useRef(0);
  useEffect(() => {
    if (notice === null) {
      return;
    }
    if (shown.current !== notice.id) {
      shown.current = notice.id;
      setMore(false);
    }
    if (held || notice.tone !== "done") {
      return;
    }
    const timer = setTimeout(() => store.dismiss(), SHOWN_FOR);
    return () => clearTimeout(timer);
  }, [notice, held, store]);
  if (notice === null) {
    return null;
  }
  const undo = notice.undo;
  return (
    <div className={`toast ${notice.tone === "done" ? "" : `banner ${notice.tone === "warn" ? "warning" : "danger"}`}`} role={notice.tone === "error" ? "alert" : "status"} onPointerEnter={() => setHeld(true)} onPointerLeave={() => setHeld(false)} onFocus={() => setHeld(true)} onBlur={() => setHeld(false)}>
      <span className="stack tight">
        <span>{notice.text}</span>
        {notice.more && more ? <span className="small">{notice.more}</span> : null}
      </span>
      {notice.more && !more ? (
        <button type="button" className="link" onClick={() => setMore(true)}>
          Details
        </button>
      ) : null}
      {undo === undefined ? null : (
        <button type="button" className="link strong" onClick={() => void store.undo(undo)}>
          Undo
        </button>
      )}
      <Button type="text" size="small" icon={<CloseOutlined />} aria-label="Dismiss" onClick={() => store.dismiss()} />
    </div>
  );
}

export function SignIn({ why }: { why: string }): ReactElement {
  const [provider, setProvider] = useState(false);
  useEffect(() => {
    // The organization's sign-in, when the session has one, starts with a redirect.
    fetch("oidc/sign-in", { redirect: "manual", credentials: "same-origin" })
      .then((answer) => setProvider(answer.type === "opaqueredirect"))
      .catch(() => setProvider(false));
  }, []);
  return (
    <main className="signin stack">
      <div className="brand" style={{ padding: 0 }}>
        <Mark />
        datadouble
      </div>
      <h1>Sign in</h1>
      <p>{why}</p>
      <p>
        This page needs a token. Open the owner URL the session printed when it started, or a URL with <code>?token=</code> that the session's owner gives you. The session then keeps the token in a cookie and takes it off the address bar.
      </p>
      {provider ? (
        <p>
          <a href="oidc/sign-in">Sign in with your organization's account</a>
        </p>
      ) : null}
    </main>
  );
}
