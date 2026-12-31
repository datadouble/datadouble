/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { ExclamationCircleOutlined, MoreOutlined } from "@ant-design/icons";
import { App, Button, Dropdown, Input, Segmented, Select, Tooltip } from "antd";
import { type ReactElement, useEffect, useRef, useState } from "react";
import { post } from "../api/client.ts";
import type { Disposition, SizeEstimate, SizesChoice, TableInSize } from "../api/types.ts";
import { broughtBack, type Changed, changedBytes, changedRows, compareSizes, doubt, droppedWords, reasonWords, shareWords, shortenedWords } from "../model/largest.ts";
import { DISPOSITION_WORDS, listed, plural } from "../model/words.ts";
import { Banner } from "../parts/common.tsx";
import { Empty, Sheet } from "../parts/layout.tsx";
import { choose } from "../session/actions.ts";
import { type Store, useStore } from "../session/store.ts";
import { heldFrom } from "./Notices.tsx";

/** A size being edited: which opening of the settings it is, its name, whether the survey has it, and what the form says now. */
export interface Draft {
  turn: number;
  name: string;
  saved: boolean;
  choice: Omit<SizesChoice, "channel">;
}

interface Asked {
  size?: string;
  choice?: Omit<SizesChoice, "channel">;
  limit?: number;
  /** Whether to say what each reference adds or saves. */
  references?: boolean;
}

/** An answer, or why there is none. */
type Answered = { estimate: SizeEstimate } | { problem: string };

/** How long the page waits for more typing before it asks for an estimate. */
const PAUSE = 250;
/** How often it asks again, at most, while the survey changes under the same rules. */
const APART = 5000;

/**
 * The session's estimates of what `asked` names, by the same names. They follow
 * the survey as it changes, though not every event of it: only what an estimate
 * reads, and not more than once in a while. One round of questions goes out at a time, and what
 * changed meanwhile goes in the next, so a busy survey can't hold the answers back.
 */
export function useEstimates(store: Store, asked: Record<string, Asked>): Record<string, Answered> {
  const [found, setFound] = useState<Record<string, Answered>>({});
  const text = JSON.stringify(asked);
  const { counts } = store;
  const last = useRef({ text: "", at: 0, moved: 0 });
  const next = useRef<string | null>(null);
  const busy = useRef(false);
  useEffect(() => {
    const now = Date.now();
    const typed = text !== last.current.text;
    // One change to the survey shows at once. In a run of them the wait counts from the last
    // question, so that more events can't put the next one off.
    const running = now - last.current.moved < APART;
    const wait = typed ? PAUSE : running ? Math.max(0, last.current.at + APART - now) : 0;
    if (!typed) {
      last.current.moved = now;
    }
    const timer = setTimeout(() => {
      last.current = { ...last.current, text, at: Date.now() };
      next.current = text;
      if (!busy.current) {
        busy.current = true;
        void answerAll(next, (answers) => setFound(answers)).finally(() => {
          busy.current = false;
        });
      }
    }, wait);
    return () => clearTimeout(timer);
  }, [text, counts]);
  return found;
}

/** Ask what `next` holds, and again while something newer took its place. */
async function answerAll(next: { current: string | null }, onAnswers: (answers: Record<string, Answered>) => void): Promise<void> {
  while (next.current !== null) {
    const wanted = JSON.parse(next.current) as Record<string, Asked>;
    next.current = null;
    onAnswers(Object.fromEntries(await Promise.all(Object.entries(wanted).map(async ([name, body]) => [name, await answer(body)] as const))));
  }
}

async function answer(body: Asked): Promise<Answered> {
  try {
    return { estimate: await post<SizeEstimate>("sizes/estimate", body) };
  } catch (error) {
    return { problem: error instanceof Error ? error.message : String(error) };
  }
}

const estimateOf = (answer: Answered | undefined): SizeEstimate | null => (answer !== undefined && "estimate" in answer ? answer.estimate : null);

/** A number, and what it was before the change on screen. */
function Figure({ said }: { said: Changed }): ReactElement {
  return (
    <>
      <span style={{ whiteSpace: "nowrap" }}>{said.now}</span>
      {said.was === null ? null : <div className="second" style={{ whiteSpace: "nowrap" }}>was {said.was}</div>}
    </>
  );
}

function Doubt({ table }: { table: TableInSize }): ReactElement | null {
  const said = doubt(table);
  return said === null ? null : (
    <Tooltip title={said.why}>
      <span className="row warn small" style={{ gap: 4, whiteSpace: "nowrap" }} tabIndex={0}>
        <ExclamationCircleOutlined />
        {said.label}
      </span>
    </Tooltip>
  );
}

/** What a table takes, what it took before the change on screen, and a mark when that is a guess. */
function Bytes({ table, was }: { table: TableInSize; was: number | null | undefined }): ReactElement {
  return (
    <>
      <Figure said={changedBytes(table.bytes, was)} />
      <div className="row" style={{ justifyContent: "flex-end" }}><Doubt table={table} /></div>
    </>
  );
}

/** Why a table is this big, the reason that gives the most first, each linked to its rule. */
function Reasons({ table, unselected, onCondition }: { table: TableInSize; unselected: string; onCondition: () => void }): ReactElement {
  const store = useStore();
  const [first, ...others] = table.reasons.map((reason) => ({ reason, words: reasonWords(reason, unselected) }));
  const link = ({ words, reason }: { words: { text: string; column: string | null }; reason: TableInSize["reasons"][number] }): ReactElement => {
    const { column, text } = words;
    if (column !== null) {
      return (
        <button key={text} type="button" className="link" title={`Open ${column}`} onClick={() => store.openSubject(column, true)}>
          {text}
        </button>
      );
    }
    return reason.why === "condition" ? (
      <button key={text} type="button" className="link" title={table.condition ?? ""} onClick={onCondition}>
        {text}
      </button>
    ) : (
      <span key={text}>{text}</span>
    );
  };
  const back = broughtBack(table);
  const dropped = droppedWords(table);
  const shortened = shortenedWords(table);
  return (
    <div className="stack tight">
      {first === undefined ? null : link(first)}
      {back === null ? null : <span className="second">{back}</span>}
      {dropped === null ? null : <span className="second">{dropped}</span>}
      {shortened === null ? null : <span className="second">{shortened}</span>}
      {others.length === 0 ? null : (
        <details className="second">
          <summary>{plural(others.length, "more reason")}</summary>
          <div className="stack tight">{others.map(link)}</div>
        </details>
      )}
    </div>
  );
}

/** The menu on a table's row: a condition in this size, or no rows in any size. */
function RowActions({ table, onCondition }: { table: TableInSize; onCondition: () => void }): ReactElement | null {
  const store = useStore();
  const { modal } = App.useApp();
  const key = table.table;
  if (table.why === "empty" || table.why === "left_out") {
    return null;
  }
  const decides = store.decides(key);
  const locked = heldFrom(store, key);
  const ask = (disposition: Disposition): void => {
    const words = DISPOSITION_WORDS[disposition];
    let reason = "";
    modal.confirm({
      title: `${words}: ${key}?`,
      okText: decides ? words : "Suggest",
      content: (
        <div className="stack tight">
          <span>This holds for every size. {disposition === "exclude" ? "The table is left out." : "The table is there, with no rows."}</span>
          {table.needs_fallback.length === 0 ? null : (
            <Banner tone="warning">
              Other tables refer to it. The copy will fail unless the settings file gives each of these references a fallback: {listed(table.needs_fallback.slice(0, 5))}
              {table.needs_fallback.length > 5 ? `, and ${table.needs_fallback.length - 5} more` : ""}.
            </Banner>
          )}
          <Input.TextArea aria-label="Reason" rows={2} placeholder="Reason (optional)" onChange={(event) => { reason = event.target.value; }} />
        </div>
      ),
      onOk: () => void choose(store, key, key, { channel: "disposition", disposition }, reason.trim()),
    });
  };
  const items = [
    { key: "condition", label: table.condition === null ? "Add a condition" : "Change its condition", onClick: onCondition },
    { key: "structure_only", label: DISPOSITION_WORDS.structure_only, disabled: locked, onClick: () => ask("structure_only") },
    { key: "exclude", label: DISPOSITION_WORDS.exclude, disabled: locked, onClick: () => ask("exclude") },
  ];
  return (
    <Dropdown trigger={["click"]} menu={{ items }}>
      <Button size="small" type="text" icon={<MoreOutlined />} aria-label={`Change ${key}`} />
    </Dropdown>
  );
}

const FIRST = 15;

/** The first rows of a long table, and a button for the rest. */
function useFirst<T>(rows: readonly T[]): [readonly T[], ReactElement | null] {
  const [all, setAll] = useState(false);
  const more =
    rows.length <= FIRST ? null : (
      <div className="pad">
        <Button size="small" onClick={() => setAll(!all)}>
          {all ? `Show the first ${FIRST}` : `Show all ${rows.length.toLocaleString("en-US")} tables`}
        </Button>
      </div>
    );
  return [all ? rows : rows.slice(0, FIRST), more];
}

function TableName({ table }: { table: string }): ReactElement {
  const store = useStore();
  return (
    <button type="button" className="link" style={{ minWidth: 150 }} onClick={() => store.openSubject(table, true)}>
      {table}
    </button>
  );
}

function OneSize({ estimate, was, onCondition }: { estimate: SizeEstimate; was: SizeEstimate | null; onCondition: (table: TableInSize) => void }): ReactElement {
  const [rows, more] = useFirst(estimate.tables);
  const before = new Map((was?.tables ?? []).map((table) => [table.table, table]));
  return (
    <>
      <div style={{ overflowX: "auto" }}>
        <table className="grid">
          <thead>
            <tr>
              <th scope="col">Table</th>
              <th scope="col" className="num">Size</th>
              <th scope="col" className="num">Share</th>
              <th scope="col" className="num">Rows</th>
              <th scope="col" className="num">On the source</th>
              <th scope="col">Why</th>
              <th scope="col">
                <span className="hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((table) => {
              const old = before.get(table.table);
              return (
                <tr key={table.table}>
                  <td className="strong"><TableName table={table.table} /></td>
                  <td className="num"><Bytes table={table} was={old?.bytes} /></td>
                  <td className="num" style={{ whiteSpace: "nowrap" }}>{shareWords(table.share)}</td>
                  <td className="num"><Figure said={changedRows(table.rows, old?.rows)} /></td>
                  <td className="num">
                    {changedBytes(table.full_bytes, null).now}
                    <div className="second">{table.full_rows === null ? "Rows not known" : plural(table.full_rows, "row")}</div>
                  </td>
                  <td><Reasons table={table} unselected={estimate.unselected} onCondition={() => onCondition(table)} /></td>
                  <td><RowActions table={table} onCondition={() => onCondition(table)} /></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {more}
    </>
  );
}

function Compare({ sizes }: { sizes: { name: string; estimate: SizeEstimate | null; was: SizeEstimate | null; problem: string | null }[] }): ReactElement {
  const [rows, more] = useFirst(compareSizes(sizes.map((size) => size.estimate)));
  const before = sizes.map((size) => new Map((size.was?.tables ?? []).map((table) => [table.table, table.bytes])));
  const full = sizes.find((size) => size.estimate !== null)?.estimate;
  return (
    <>
      <div style={{ overflowX: "auto" }}>
        <table className="grid">
          <thead>
            <tr>
              <th scope="col">Table</th>
              {sizes.map((size) => (
                <th key={size.name} scope="col" className="num">{size.name}</th>
              ))}
              <th scope="col" className="num">On the source</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">All tables</th>
              {sizes.map((size) => (
                <td key={size.name} className="num strong">
                  {size.estimate === null ? <span className="muted" title={size.problem ?? ""}>Not known</span> : <Figure said={changedBytes(size.estimate.bytes, size.was?.bytes)} />}
                </td>
              ))}
              <td className="num strong">{changedBytes(full?.full_bytes ?? null, null).now}</td>
            </tr>
            {rows.map((row) => (
              <tr key={row.table}>
                <td className="strong"><TableName table={row.table} /></td>
                {row.cells.map((cell, at) => (
                  <td key={sizes[at]?.name} className="num">
                    {cell === null ? null : (
                      <Bytes table={cell} was={before[at]?.get(row.table)} />
                    )}
                  </td>
                ))}
                <td className="num">{changedBytes(row.fullBytes, null).now}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {more}
    </>
  );
}

/** Where a size's bytes go, table by table, as the person edits its rules. */
export function Largest({ sizes, draft, onCondition }: { sizes: string[]; draft: Draft | null; onCondition: (size: string, table: TableInSize) => void }): ReactElement | null {
  const store = useStore();
  const [picked, setPicked] = useState<string | null>(null);
  const [comparing, setComparing] = useState(false);
  const kept = picked !== null && sizes.includes(picked) ? picked : sizes[0];
  const name = draft?.name ?? kept;
  const names = comparing ? sizes : sizes.filter((size) => size === name);
  const drafted = `\u0000draft ${draft?.turn}`; // No size can have this name.
  const asked: Record<string, Asked> = Object.fromEntries(names.map((size) => [size, { size }]));
  if (draft !== null) {
    asked[drafted] = { ...(draft.saved ? { size: draft.name } : {}), choice: draft.choice };
  }
  const found = useEstimates(store, asked);
  if (name === undefined) {
    return null;
  }
  const edited = found[drafted];
  const shown = draft === null ? found[name] : edited;
  const was = draft?.saved ? estimateOf(found[draft.name]) : null;
  const estimate = estimateOf(shown);
  const columns = (draft === null || draft.saved ? sizes : [...sizes, drafted]).map((size) => {
    const mine = draft !== null && (size === drafted || (draft.saved && size === draft.name));
    const said = mine ? edited : found[size];
    return { name: size === drafted ? draft?.name || "New size" : size, estimate: estimateOf(said), was: mine ? was : null, problem: said !== undefined && "problem" in said ? said.problem : null };
  });
  const total = estimate === null ? null : changedBytes(estimate.bytes, was?.bytes);
  return (
    <Sheet
      title="Largest tables"
      about={
        total === null || comparing
          ? "Estimated from what the survey counted, without asking the source."
          : `About ${total.now}${total.was === null ? "" : `, was ${total.was}`}${draft === null ? "" : ", as you edit it"}. Estimated without asking the source.`
      }
      extra={
        <>
          {comparing ? null : draft !== null ? <span className="strong">{draft.name || "New size"}</span> : <Select aria-label="Size" value={name} options={sizes.map((size) => ({ value: size }))} onChange={setPicked} style={{ minWidth: 160 }} />}
          <Segmented<string> aria-label="Show" value={comparing ? "compare" : "one"} options={[{ value: "one", label: "One size" }, { value: "compare", label: "Compare sizes" }]} onChange={(value) => setComparing(value === "compare")} />
        </>
      }
    >
      {!comparing && estimate !== null && (estimate.problems.length > 0 || estimate.unknown.length > 0) ? (
        <div className="stack pad">
          {estimate.problems.length === 0 ? null : (
            <Banner tone="warning">
              <div className="stack tight">
                <span>A build may refuse these, and they can make the estimate wrong:</span>
                {estimate.problems.slice(0, 5).map((problem) => (
                  <span key={problem}>{problem}</span>
                ))}
                {estimate.problems.length > 5 ? <span>{plural(estimate.problems.length - 5, "more problem")}</span> : null}
              </div>
            </Banner>
          )}
          {estimate.unknown.length === 0 ? null : (
            <Banner tone="warning">
              The survey has no size for {plural(estimate.unknown.length, "table")}, so the total leaves {estimate.unknown.length === 1 ? "it" : "them"} out: {listed(estimate.unknown.slice(0, 5))}
              {estimate.unknown.length > 5 ? `, and ${estimate.unknown.length - 5} more` : ""}.
            </Banner>
          )}
        </div>
      ) : null}
      {comparing ? (
        <Compare sizes={columns} />
      ) : estimate !== null ? (
        estimate.tables.length === 0 ? <Empty>The survey knows no tables yet.</Empty> : <OneSize estimate={estimate} was={was} onCondition={(table) => onCondition(name, table)} />
      ) : (
        <Empty>{shown !== undefined && "problem" in shown ? `This size can't be estimated: ${shown.problem}.` : "Estimating…"}</Empty>
      )}
    </Sheet>
  );
}
