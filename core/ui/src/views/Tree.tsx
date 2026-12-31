/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { DownOutlined, FilterOutlined, LockOutlined, RightOutlined, SearchOutlined } from "@ant-design/icons";
import { Button, Checkbox, Input, Popover, Radio } from "antd";
import { type KeyboardEvent, type ReactElement, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import type { FactRecord } from "../api/types.ts";
import { batchScope, offersBatch } from "../model/batch.ts";
import { claimOn } from "../model/words.ts";
import { held, tableWords } from "../model/rows.ts";
import { ORDER, PAGE, type Row, STATUSES, statusCounts, visibleRows, waitingIn } from "../model/tree.ts";
import { policyOf } from "../model/policy.ts";
import { CHANGED, chipOf, CHIPS } from "../model/view.ts";
import { HeldWords } from "../parts/common.tsx";
import { NodeIcon, StatusIcon } from "../parts/icons.tsx";
import { useStore } from "../session/store.ts";

function typeOf(facts: FactRecord[] | undefined): string | null {
  const found = facts?.findLast((record) => record.fact.fact === "structure" && !record.contradicted)?.fact;
  return found?.fact === "structure" ? found.type : null;
}

function Filters({ counts }: { counts: Record<string, number> }): ReactElement {
  const store = useStore();
  const { view } = store;
  const chip = chipOf(view.show);
  const boxes = (
    <div className="stack" style={{ width: 260 }}>
      <div className="stack tight">
        {STATUSES.map((status) => (
          <div key={status.id} className="row">
            <Checkbox checked={view.show.includes(status.id)} onChange={(event) => store.go({ show: ORDER.filter((id) => (id === status.id ? event.target.checked : view.show.includes(id))) })} title={status.help}>
              <span className="row">
                <StatusIcon status={status.id} />
                {status.label}
              </span>
            </Checkbox>
            <span className="grow" />
            <span className="muted small">{(counts[status.id] ?? 0).toLocaleString("en-US")}</span>
          </div>
        ))}
      </div>
      <div className="stack tight">
        <span className="strong">Changed since</span>
        <Radio.Group value={view.changed} onChange={(event) => store.go({ changed: event.target.value as keyof typeof CHANGED })} options={Object.entries(CHANGED).map(([value, label]) => ({ value, label, disabled: value === "pull" && !store.survey?.pulled }))} style={{ display: "flex", flexDirection: "column", gap: 4 }} />
      </div>
    </div>
  );
  return (
    <div className="chips" role="group" aria-label="Show">
      {CHIPS.map((each) => (
        <button key={each.id} type="button" className="chip" aria-pressed={chip === each.id} onClick={() => store.go({ show: each.show })}>
          {each.label} {each.show.reduce((total, id) => total + (counts[id] ?? 0), 0).toLocaleString("en-US")}
        </button>
      ))}
      <span className="grow" />
      <Popover trigger="click" placement="bottomRight" content={boxes}>
        <Button type="text" size="small" icon={<FilterOutlined style={chip === null || view.changed !== "all" ? { color: "var(--accent)" } : {}} />} aria-label="Filters" />
      </Popover>
    </div>
  );
}

export function Tree({ onOpen, onAcceptAll }: { onOpen: (key: string) => void; onAcceptAll: (scope: string) => void }): ReactElement {
  const store = useStore();
  const { view, tree } = store;
  const [shown, setShown] = useState<ReadonlyMap<string, number>>(new Map());
  const [at, setAt] = useState<string | null>(null);
  const [q, setQ] = useState(view.q);
  const wanted = useDeferredValue(q);
  const list = useRef<HTMLDivElement>(null);
  const revision = store.snapshot();
  useEffect(() => {
    if (wanted !== store.view.q) {
      store.go({ q: wanted });
    }
  }, [wanted, store]);
  const typed = useRef(q);
  useEffect(() => {
    typed.current = q;
  }, [q]);
  useEffect(() => {
    // An address opened with another search: the box follows it.
    if (view.q !== typed.current) {
      setQ(view.q);
    }
     
  }, [view.q]);
  const marks = store.marks();
  const rows = useMemo(() => (tree === null ? [] : visibleRows(tree, store.view, store.marks(), store.open, shown)), [tree, store, shown, revision]); // eslint-disable-line react-hooks/exhaustive-deps -- `revision` stands for everything in the store
  const counts = tree === null ? {} : statusCounts(tree, view, marks);
  const nodes = rows.filter((row) => row.type === "node");
  const current = nodes.some((row) => row.node.id === at) ? at : nodes.find((row) => row.node.key === view.subject)?.node.id ?? nodes[0]?.node.id ?? null;

  const focus = (id: string): void => {
    setAt(id);
    list.current?.querySelector<HTMLElement>(`[data-id="${CSS.escape(id)}"]`)?.focus();
  };
  const keys = (event: KeyboardEvent<HTMLDivElement>): void => {
    const index = nodes.findIndex((row) => row.node.id === current);
    const row = nodes[index];
    if (row === undefined) {
      return;
    }
    const move = (to: number): void => {
      const next = nodes[Math.max(0, Math.min(nodes.length - 1, to))];
      if (next !== undefined) {
        focus(next.node.id);
      }
    };
    switch (event.key) {
      case "ArrowDown":
        move(index + 1);
        break;
      case "ArrowUp":
        move(index - 1);
        break;
      case "Home":
        move(0);
        break;
      case "End":
        move(nodes.length - 1);
        break;
      case "ArrowRight":
        if (row.expandable && !row.open) {
          store.toggle(row.node.id);
        } else if (row.open) {
          move(index + 1);
        }
        break;
      case "ArrowLeft":
        if (row.open && store.open.has(row.node.id)) {
          store.toggle(row.node.id);
        } else {
          move(nodes.findLastIndex((each, i) => i < index && each.depth < row.depth));
        }
        break;
      case "Enter":
      case " ":
        choose(row);
        break;
      default:
        return;
    }
    event.preventDefault();
  };
  const choose = (row: Extract<Row, { type: "node" }>): void => {
    setAt(row.node.id);
    if (row.node.key === null) {
      store.toggle(row.node.id);
    } else {
      onOpen(row.node.key);
    }
  };

  return (
    <>
      <div className="tree-tools">
        <Input type="search" prefix={<SearchOutlined />} allowClear placeholder="Find a table or column" aria-label="Find a table or column, by a word or a pattern such as *email*" value={q} onChange={(event) => setQ(event.target.value)} />
        <Filters counts={counts} />
      </div>
      <div className="tree" role="tree" aria-label="Tables and columns" ref={list} onKeyDown={keys}>
        {rows.map((row) => {
          if (row.type === "more") {
            return (
              <div key={`more:${row.node.id}`} style={{ paddingLeft: 28 + row.depth * 16 }}>
                <button type="button" className="link small" onClick={() => setShown(new Map(shown).set(row.node.id, row.shown + PAGE))}>
                  Show {Math.min(PAGE, row.total - row.shown)} more of {row.total.toLocaleString("en-US")}
                </button>
              </div>
            );
          }
          const { node } = row;
          const scope = batchScope(node);
          const column = node.level === "column" || node.level === "path";
          const locked = (node.summary?.locks ?? []).length > 0;
          const claim = node.key === null || column ? null : claimOn(store.survey?.claims?.filter((each) => each.subject === node.key), node.key);
          const kind = column && node.key !== null ? typeOf(store.known(node.key)?.facts) : null;
          return (
            <div
              key={node.id}
              data-id={node.id}
              className="tree-row"
              role="treeitem"
              aria-level={row.depth + 1}
              aria-selected={node.key !== null && node.key === view.subject}
              aria-expanded={row.expandable ? row.open : undefined}
              tabIndex={node.id === current ? 0 : -1}
              style={{ paddingLeft: 8 + row.depth * 16 }}
              onClick={() => choose(row)}
              title={node.fullName}
            >
              <span
                className="twist"
                aria-hidden="true"
                onClick={(event) => {
                  if (row.expandable) {
                    event.stopPropagation();
                    store.toggle(node.id);
                  }
                }}
              >
                {row.expandable ? row.open ? <DownOutlined /> : <RightOutlined /> : null}
              </span>
              <NodeIcon node={node} kind={kind} />
              <span className="cut label">{row.label}</span>
              {kind === null ? null : <span className="muted small cut kind">{kind}</span>}
              {locked ? <LockOutlined title="Locked" className="muted" /> : null}
              {claim === null ? null : <span className="tag">claimed</span>}
              <span className="said muted cut">
                {column ? <HeldWords held={held(node, false)} warning={false} /> : node.level === "table" ? tableWords(node, node.key === null ? null : policyOf(store.policies, node.key)?.method ?? null) : waitingIn(node) > 0 ? `${waitingIn(node)} to review` : "Done"}
              </span>
              {scope !== null && store.me?.actor.kind === "human" && offersBatch(node, store.roleAt(scope)) ? (
                <button
                  type="button"
                  tabIndex={-1}
                  className="link on-hover"
                  onClick={(event) => {
                    event.stopPropagation();
                    onAcceptAll(scope);
                  }}
                >
                  Accept all…
                </button>
              ) : null}
            </div>
          );
        })}
        {rows.length === 0 && tree !== null ? (
          <div className="empty">
            {tree.nodes.size === 0 ? "The survey has no tables yet." : "Nothing matches."}
            {tree.nodes.size === 0 ? null : (
              <button type="button" className="link" onClick={() => { setQ(""); store.go({ q: "", show: ORDER, changed: "all" }); }}>
                Clear the search and filters
              </button>
            )}
          </div>
        ) : null}
      </div>
    </>
  );
}
