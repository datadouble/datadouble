/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { type ReactElement, useState } from "react";
import { splitParts } from "../model/keys.ts";
import { copyHint, type Neighbour, neighbours, type Reference, type ReferenceLog } from "../model/references.ts";
import type { TreeNode } from "../model/tree.ts";
import { plural } from "../model/words.ts";
import { Empty } from "../parts/layout.tsx";
import { useStore } from "../session/store.ts";

const BOX = 220;
const HEAD = 36;
const LINE = 28;
const GAP = 24;
const REACH = 110;
/** How many tables a side draws before a "Show all" button. */
const FEW = 10;

interface Box {
  table: string;
  columns: string[];
  x: number;
  y: number;
  height: number;
}

const columnOf = (key: string, table: string): string => splitParts(key.slice(table.length + 1)).join(".");
const heightOf = (columns: string[]): number => HEAD + LINE * columns.length;

/** A neighbour's name as this table sees it: its own, its schema's too when that differs, or all of it from another database. */
export function shortName(table: string, from: string): string {
  const theirs = splitParts(table);
  const ours = splitParts(from);
  if (theirs[0] !== ours[0]) {
    return theirs.join(".");
  }
  const same = theirs.slice(0, -1).join(".") === ours.slice(0, -1).join(".");
  return same ? theirs.at(-1) ?? table : theirs.slice(-2).join(".");
}

function column(side: Neighbour[], mine: (each: Reference) => string, x: number, top: number): Box[] {
  let y = top;
  return side.map((neighbour) => {
    const columns = [...new Set(neighbour.links.map((link) => columnOf(mine(link), neighbour.table)))];
    const box = { table: neighbour.table, columns, x, y, height: heightOf(columns) };
    y += box.height + GAP;
    return box;
  });
}

function BoxView({ box, middle, name, onOpen }: { box: Box; middle: boolean; name: string; onOpen: () => void }): ReactElement {
  const cut = (text: string): string => (text.length > 30 ? `${text.slice(0, 29)}…` : text);
  const body = (
    <g transform={`translate(${box.x} ${box.y})`}>
      <title>{box.table}</title>
      <rect className={`box${middle ? " mid" : ""}`} width={BOX} height={box.height} rx="6" />
      <path className={`head${middle ? " mid" : ""}`} d={`M1 ${HEAD}V7a6 6 0 0 1 6-6H${BOX - 7}a6 6 0 0 1 6 6V${HEAD}z`} />
      <text x="12" y="23" fontWeight="500">
        {cut(name)}
      </text>
      {box.columns.map((each, index) => (
        <text key={each} x="12" y={HEAD + LINE * index + 19}>
          {cut(each)}
        </text>
      ))}
    </g>
  );
  return middle ? (
    body
  ) : (
    <a
      href="#"
      aria-label={`Open ${name}`}
      onClick={(event) => {
        event.preventDefault();
        onOpen();
      }}
    >
      {body}
    </a>
  );
}

const UNSEARCHED = "Datadouble hasn't searched every table for references the database doesn't declare.";

/** What an empty diagram means, which depends on what the survey read. */
function nothing(log: ReferenceLog, name: string): string {
  if (log.looked) {
    return `No table refers to ${name}, and it refers to none.`;
  }
  return log.declared
    ? `The database declares no foreign keys to or from ${name}. ${UNSEARCHED}`
    : "This survey holds no foreign keys yet, so the page can't tell which tables this one connects to.";
}

export function Connections({ table, onOpen }: { table: TreeNode; onOpen: (key: string) => void }): ReactElement {
  const store = useStore();
  const [all, setAll] = useState<{ left: boolean; right: boolean }>({ left: false, right: false });
  const key = table.key ?? "";
  const log = store.referenceLog();
  if (log === null) {
    return <div className="scroll"><Empty>Reading the references…</Empty></div>;
  }
  const { refersTo, referredBy } = neighbours(log.references, key);
  const itself = refersTo.find((each) => each.table === key);
  const left = refersTo.filter((each) => each.table !== key);
  const right = referredBy.filter((each) => each.table !== key);
  if (left.length + right.length === 0 && itself === undefined) {
    return (
      <div className="scroll">
        <Empty>{nothing(log, table.name)}</Empty>
      </div>
    );
  }
  const shownLeft = all.left ? left : left.slice(0, FEW);
  const shownRight = all.right ? right : right.slice(0, FEW);
  const links = [...shownLeft, ...shownRight].flatMap((each) => each.links);
  const mine = [...new Set([...links, ...(itself?.links ?? [])].flatMap((link) => [...(link.childTable === key ? [link.child] : []), ...(link.parentTable === key ? [link.parent] : [])]))].map((each) => columnOf(each, key));
  const middleX = shownLeft.length > 0 ? BOX + REACH + 1 : 1;
  const lefts = column(shownLeft, (link) => link.parent, 1, 1);
  const rights = column(shownRight, (link) => link.child, middleX + BOX + REACH, 1);
  const tall = (boxes: Box[]): number => (boxes.at(-1)?.y ?? 0) + (boxes.at(-1)?.height ?? 0);
  const height = Math.max(tall(lefts), tall(rights), heightOf(mine) + 1) + 24;
  const middle: Box = { table: key, columns: mine, x: middleX, y: Math.max(1, Math.min(120, (height - heightOf(mine)) / 2)), height: heightOf(mine) };
  const width = middleX + BOX + (rights.length > 0 ? REACH + BOX : 0) + 2;
  const rowY = (box: Box, name: string): number => box.y + HEAD + LINE * box.columns.indexOf(name) + LINE / 2;
  const lines = links.map((link) => {
    const out = link.childTable === key;
    const other = (out ? lefts : rights).find((box) => box.table === (out ? link.parentTable : link.childTable))!;
    // The parent is always the left end, and the child the right one.
    const [from, to] = out ? [other, middle] : [middle, other];
    const y1 = rowY(from, columnOf(link.parent, link.parentTable));
    const y2 = rowY(to, columnOf(link.child, link.childTable));
    const x1 = from.x + BOX;
    const bend = (x1 + to.x) / 2;
    return { link, x1, y1, x2: to.x, y2, d: `M${x1} ${y1}H${bend}V${y2}H${to.x}` };
  });
  const hint = copyHint(key, left);
  const more = (side: "left" | "right", total: number): ReactElement | null =>
    total > FEW ? (
      <button type="button" className="link" onClick={() => setAll({ ...all, [side]: !all[side] })}>
        {all[side] ? `Show the first ${FEW}` : `Show all ${total}`} {side === "left" ? `tables ${table.name} refers to` : `tables that refer to ${table.name}`}
      </button>
    ) : null;
  return (
    <div className="scroll">
      <div className="pad stack">
        {hint === null ? null : <p className="card" style={{ background: "var(--panel)", alignSelf: "flex-start" }}>{hint}</p>}
        <div className="row wrap">
          {more("left", left.length)}
          {more("right", right.length)}
        </div>
        <div style={{ overflow: "auto" }}>
          <svg className="diagram" width={width} height={height} role="group" aria-label={`The tables around ${table.name}`}>
            {lines.map(({ link, x1, y1, x2, y2, d }) => (
              <g key={`${link.child}>${link.parent}`}>
                <path className={`link-line${link.declared ? "" : " dashed"}`} d={d} />
                <text className="soft" x={x1 + 6} y={y1 - 6}>
                  one
                </text>
                <text className="soft" x={x2 - 6} y={y2 - 6} textAnchor="end">
                  many
                </text>
              </g>
            ))}
            {[...lefts, ...rights].map((box) => (
              <BoxView key={`${box.x}${box.table}`} box={box} middle={false} name={shortName(box.table, key)} onOpen={() => onOpen(box.table)} />
            ))}
            <BoxView box={middle} middle name={table.name} onOpen={() => undefined} />
          </svg>
        </div>
        {itself === undefined ? null : <p>{itself.links.map((link) => `${columnOf(link.child, key)} refers to ${columnOf(link.parent, key)} in the same table`).join("; ")}.</p>}
        <p className="muted small">A solid line is a reference the database declares or a person decided. A dashed line is one the survey worked out from the values.</p>
        {log.looked ? null : <p className="muted small">{UNSEARCHED}</p>}
        <details>
          <summary>The same as a list, {plural(links.length, "reference")}</summary>
          <ul>
            {links.map((link) => (
              <li key={`${link.child}>${link.parent}`}>
                <span className="code">{link.child}</span> refers to <span className="code">{link.parent}</span>
                {link.declared ? "" : " (worked out from the values)"}
              </li>
            ))}
          </ul>
        </details>
      </div>
    </div>
  );
}
