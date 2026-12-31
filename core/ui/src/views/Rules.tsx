/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CheckOutlined, CloseOutlined, DownOutlined, LockOutlined, RightOutlined, SearchOutlined } from "@ant-design/icons";
import { Button, Checkbox, Dropdown, Input, Tooltip } from "antd";
import { type ReactElement, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Detail, Method, StructureFact } from "../api/types.ts";
import { METHOD_GROUPS, RULED, whyNot } from "../model/handling.ts";
import { nameMatches } from "../model/keys.ts";
import { agreeWith, briefKey, decidedBy, held, mayDecide } from "../model/rows.ts";
import { ATTENTION, currentLive, newestProposal, PAGE, type TreeNode, waitingIn } from "../model/tree.ts";
import { cleared, describeChoice, describeJudged, exampleOf } from "../model/words.ts";
import { HeldWords, Status, typing, WithReason } from "../parts/common.tsx";
import { NodeIcon } from "../parts/icons.tsx";
import { agree, nameOf, reject } from "../session/actions.ts";
import { useStore } from "../session/store.ts";
import { heldFrom } from "./Notices.tsx";

/** Tables with more columns than this get a toolbar to find and settle them. */
const WIDE = 12;

export function structureOf(detail: Detail | null | undefined): StructureFact | null {
  const found = detail?.facts.findLast((record) => record.fact.fact === "structure" && !record.contradicted)?.fact;
  return found?.fact === "structure" ? found : null;
}

/** One value the rule makes: what the judge wrote for this column, or one of the rule's own kind. */
function example(node: TreeNode, detail: Detail | null): string | null {
  const choice = newestProposal(node.summary, "handling")?.choice ?? currentLive(node.summary, "handling")?.choice ?? null;
  if (choice?.channel !== "handling") {
    return null;
  }
  const written = detail?.facts.findLast((record) => record.fact.fact === "example" && !record.contradicted)?.fact;
  return choice.method === "fake" && written?.fact === "example" ? written.example : exampleOf(choice);
}

/** What the tick and the cross do on a row that waits. */
export function RowButtons({ node }: { node: TreeNode }): ReactElement | null {
  const store = useStore();
  const [busy, setBusy] = useState(false);
  const way = agreeWith(node);
  if (way === null || way.act === "open" || !mayDecide(store.roleAt(node.key))) {
    return null;
  }
  const what = way.act === "keep" ? "Real" : describeChoice(way.decision.choice);
  const proposal = way.act === "accept" && way.verb === "Accept" ? way.decision : null;
  return (
    <span className="row" style={{ gap: 4 }}>
      <Tooltip title={`${way.verb}: ${what}`}>
        <Button
          size="small"
          loading={busy}
          icon={<CheckOutlined className="ok" />}
          aria-label={`${way.verb} ${what} for ${nameOf(node)}`}
          onClick={(event) => {
            event.stopPropagation();
            setBusy(true);
            void agree(store, node).finally(() => setBusy(false));
          }}
        />
      </Tooltip>
      {proposal === null ? null : (
        <span onClick={(event) => event.stopPropagation()}>
          <WithReason key={briefKey(proposal)} title={`Reject ${what}?`} action="Reject" required onReason={(reason) => void reject(store, node, proposal, reason)}>
            <Button size="small" icon={<CloseOutlined />} aria-label={`Reject ${what} for ${nameOf(node)}`} data-reject={node.key} />
          </WithReason>
        </span>
      )}
    </span>
  );
}

/** What the copy holds, with the methods in a menu: choosing one opens the settings with it picked. */
function CopyMenu({ node, onMethod, detail }: { node: TreeNode; onMethod: (method: Method) => void; detail: Detail | null }): ReactElement {
  const store = useStore();
  const what = held(node);
  const locked = (node.summary?.locks ?? []).length > 0;
  const pathsRuled = node.children.some((child) => {
    const choice = currentLive(child.summary, "handling")?.choice;
    return choice?.channel === "handling" && RULED.has(choice.method);
  });
  if ((node.summary?.rewritten_by ?? []).length > 0 || locked || node.status === "excluded") {
    return <HeldWords held={what} />;
  }
  const nullable = structureOf(detail)?.nullable ?? null;
  const items = METHOD_GROUPS.map((group) => ({
    key: group.title,
    type: "group" as const,
    label: group.title,
    children: group.methods.map((each) => {
      const no = whyNot(each.method, { path: node.level === "path", nullable, pathsRuled, kind: structureOf(detail)?.kind ?? null });
      return { key: each.method, label: no === null ? each.label : <span title={no}>{each.label}</span>, disabled: no !== null };
    }),
  }));
  return (
    <span onClick={(event) => event.stopPropagation()}>
      <Dropdown trigger={["click"]} menu={{ items, onClick: ({ key }) => onMethod(key as Method) }}>
        <button type="button" className="menu-button" aria-label={`${nameOf(node)} in the copy: ${what.suggested ?? what.text}. ${store.decides(node.key ?? "") ? "Change it" : "Suggest a change"}`}>
          <HeldWords held={what} /> <DownOutlined style={{ fontSize: 10 }} />
        </button>
      </Dropdown>
    </span>
  );
}

function ColumnRow({ node, brief, onPick, onMethod, twist }: { node: TreeNode; brief: boolean; onPick: () => void; onMethod: (method: Method) => void; twist: ReactNode }): ReactElement {
  const store = useStore();
  const key = node.key ?? "";
  const on = store.view.subject === key;
  const row = useRef<HTMLTableRowElement>(null);
  const [hovered, setHovered] = useState(false);
  const detail = store.detail(key) ?? null;
  const structure = structureOf(detail);
  const refers = detail?.facts.some((record) => record.fact.fact === "reference" && !record.contradicted && (record.fact.declared || record.fact.matched >= 0.95 * record.fact.checked)) ?? false;
  const shown = example(node, detail);
  const by = decidedBy(node);
  const locked = (node.summary?.locks ?? []).length > 0;
  useEffect(() => {
    if (on) {
      row.current?.scrollIntoView({ block: "nearest" });
    }
  }, [on]);
  const status = node.status === null ? null : <Status status={node.status} {...(node.status === "question" ? { words: (node.summary?.questions.length ?? 0) === 1 ? "1 question" : `${node.summary?.questions.length ?? 0} questions` } : {})} />;
  const buttons = hovered || on ? <RowButtons node={node} /> : null;
  const waits = buttons !== null && (hovered || on) && node.status !== null && ATTENTION.includes(node.status) && agreeWith(node)?.act !== "open" && mayDecide(store.roleAt(key)) && !locked;
  return (
    <tr
      ref={row}
      data-column={key}
      className={`pick${on ? " on" : ""}`}
      tabIndex={0}
      aria-selected={on}
      onClick={onPick}
      onKeyDown={(event) => {
        if (event.key === "Enter" && event.target === event.currentTarget) {
          onPick();
        }
      }}
      onPointerEnter={() => setHovered(true)}
      onPointerLeave={() => setHovered(false)}
      onFocus={() => setHovered(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setHovered(false);
        }
      }}
    >
      <td>
        <div className="row" style={node.level === "path" ? { paddingLeft: 24 } : {}}>
          {twist}
          <NodeIcon node={node} kind={structure?.type ?? null} refers={refers} />
          <span>
            <span className={node.level === "path" ? "code" : "strong"}>{node.name}</span>
            {brief && by !== null ? <div className="second">{by}</div> : null}
          </span>
          {locked ? <LockOutlined title="Locked" className="muted" /> : null}
        </div>
      </td>
      <td className="muted" title={structure?.type}><div className="cut" style={{ maxWidth: brief ? 140 : 90 }}>{structure?.type ?? ""}</div></td>
      {brief ? null : <td className={node.summary?.judged && !cleared(node.summary.judged) ? "" : "muted"}>{node.level === "column" && node.children.length > 0 && node.summary?.judged == null ? "In its paths" : describeJudged(node.summary?.judged ?? null, (node.summary?.empty ?? 0) > 0)}</td>}
      <td style={{ minWidth: brief ? 130 : 140 }}>
        <CopyMenu node={node} onMethod={onMethod} detail={detail} />
      </td>
      {brief ? null : <td className={shown === null ? "" : "synthetic"}>{shown === null ? null : <div className="cut" style={{ maxWidth: 130 }} title={shown}>{shown}</div>}</td>}
      {brief ? null : <td className="muted">{by}</td>}
      <td style={{ minWidth: 112 }}>{waits ? buttons : status}</td>
    </tr>
  );
}

export function Rules({ table, brief, blocked, onAcceptAll, onMethod }: { table: TreeNode; brief: boolean; blocked: boolean; onAcceptAll: () => void; onMethod: (key: string, method: Method) => void }): ReactElement {
  const store = useStore();
  const [find, setFind] = useState("");
  const [only, setOnly] = useState(false);
  const [limit, setLimit] = useState(PAGE);
  const [shut, setShut] = useState<ReadonlySet<string>>(new Set());
  const revision = store.snapshot();
  const wide = table.children.length > WIDE;
  const { rows, total } = useMemo(() => {
    const fits = (node: TreeNode): boolean => nameMatches(find, node.name) && (!only || (node.status !== null && ATTENTION.includes(node.status)));
    const columns = table.children.filter((column) => fits(column) || column.children.some(fits));
    return {
      total: columns.length,
      rows: columns.slice(0, limit).flatMap((column) => [column, ...(shut.has(column.id) ? [] : column.children.filter((path) => fits(path) || (fits(column) && !only)))]),
    };
  }, [table, find, only, limit, shut, revision]); // eslint-disable-line react-hooks/exhaustive-deps -- `revision` stands for everything in the store
  const pick = useCallback((node: TreeNode) => store.go({ subject: node.key }), [store]);

  useEffect(() => {
    const keys = (event: KeyboardEvent): void => {
      if (blocked || event.repeat && (event.key === "a" || event.key === "r") || typing(event) || !["j", "k", "a", "r"].includes(event.key)) {
        return;
      }
      const at = rows.findIndex((row) => row.key === store.view.subject);
      const node = rows[at];
      if (event.key === "j" || event.key === "k") {
        const next = rows[event.key === "j" ? Math.min(rows.length - 1, at + 1) : Math.max(0, at - 1)];
        if (next !== undefined) {
          pick(next);
        }
      } else if (node !== undefined && event.key === "a") {
        if (agreeWith(node)?.act === "open" || (mayDecide(store.roleAt(node.key)) && !heldFrom(store, node.key ?? ""))) {
          void agree(store, node);
        }
      } else if (node !== undefined) {
        document.querySelector<HTMLElement>(`[data-reject="${CSS.escape(node.key ?? "")}"]`)?.click();
      }
      event.preventDefault();
    };
    addEventListener("keydown", keys);
    return () => removeEventListener("keydown", keys);
  }, [rows, store, pick, blocked]);

  return (
    <>
      {wide ? (
        <div className="toolbar">
          <Input style={{ width: 220 }} type="search" allowClear prefix={<SearchOutlined />} placeholder="Find a column" aria-label="Find a column" value={find} onChange={(event) => setFind(event.target.value)} />
          <Checkbox checked={only} onChange={(event) => setOnly(event.target.checked)}>
            Only columns to review
          </Checkbox>
          <span className="grow" />
          {waitingIn(table) > 0 && mayDecide(store.roleAt(table.key)) ? <Button disabled={find !== "" || only} title={find !== "" || only ? "It covers the whole table. Clear Find a column and Only columns to review first." : undefined} onClick={onAcceptAll}>Accept all…</Button> : null}
        </div>
      ) : null}
      <div className="scroll">
        <div className="sheet">
          <table className="grid">
            <thead>
              <tr>
                <th scope="col">Column</th>
                <th scope="col">Type</th>
                {brief ? null : <th scope="col">Personal data</th>}
                <th scope="col">In the copy</th>
                {brief ? null : <th scope="col">Example</th>}
                {brief ? null : <th scope="col">Decided by</th>}
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((node) => (
                <ColumnRow
                  key={node.id}
                  node={node}
                  brief={brief}
                  onPick={() => pick(node)}
                  onMethod={(method) => onMethod(node.key ?? "", method)}
                  twist={
                    node.children.length === 0 ? null : (
                      <button
                        type="button"
                        className="bare"
                        aria-label={shut.has(node.id) ? `Show the paths in ${node.name}` : `Hide the paths in ${node.name}`}
                        aria-expanded={!shut.has(node.id)}
                        onClick={(event) => {
                          event.stopPropagation();
                          const next = new Set(shut);
                          if (!next.delete(node.id)) {
                            next.add(node.id);
                          }
                          setShut(next);
                        }}
                      >
                        {shut.has(node.id) ? <RightOutlined style={{ fontSize: 10 }} /> : <DownOutlined style={{ fontSize: 10 }} />}
                      </button>
                    )
                  }
                />
              ))}
            </tbody>
          </table>
          {rows.length === 0 ? <div className="empty">{table.children.length === 0 ? "The survey knows no columns of this table." : "No column matches."}</div> : null}
          {total > limit ? (
            <div className="pad">
              <Button onClick={() => setLimit(limit + PAGE)}>
                Show {Math.min(PAGE, total - limit)} more of {total}
              </Button>
            </div>
          ) : null}
        </div>
      </div>
    </>
  );
}
